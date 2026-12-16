# app/services/inbound_mail/senders.py
"""Email in — trusted senders.

Mail from a CONFIRMED trusted sender that also passes our own DKIM check is processed
straight away; anything else waits in the Inbox, unread, until the login accepts it.

* ``own`` — an address the login says is theirs. Confirmed by a single-use link (token
  stored hashed, 24 h) so "linked address" means proven. At most CONFIRM_EMAILS_PER_DAY
  confirmation emails per login per day, so nobody can use us to mail arbitrary addresses.
  The login's own VERIFIED email is confirmed at once: verifying it already proved the inbox.
* ``accepted`` — added from the Inbox ("Always accept from this sender"), e.g. a lab portal
  that an auto-forward rule relays. No link (nobody can click one in the lab's mailbox);
  trust rests on the secret address + DKIM.
"""

from __future__ import annotations

import datetime
import logging
import secrets
import uuid
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.inbound_mail import TrustedSender, TrustedSenderOrigin
from app.models.user import User
from app.schemas import NormalizedEmail
from app.security.principal import Principal
from app.services.email import MailIntent, capability_link, send_email, spawn_email
from app.services.inbound_mail.constants import (
    CONFIRM_EMAILS_PER_DAY,
    CONFIRM_TTL_HOURS,
    MAX_TRUSTED_SENDERS,
)
from app.services.ratelimit import rate_limit
from app.services.share_link import hash_token

logger = logging.getLogger("mm.inbound_mail")

CONFIRM_SUBJECT = "Confirm your address for DossierMD email in"


class SenderConflict(Exception):
    """The address is already on the login's list."""


class SenderLimit(Exception):
    """The login already has MAX_TRUSTED_SENDERS entries."""


def confirm_email_text(link: str) -> str:
    return (
        "Someone (hopefully you) asked DossierMD to accept forwarded email from this address.\n\n"
        "Confirm it here — the link works for 24 hours:\n"
        f"{link}\n\n"
        "If this wasn't you, ignore this email and nothing will change."
    )


def normalize_address(address: str) -> str:
    try:
        return str(TypeAdapter(NormalizedEmail).validate_python(address))
    except ValidationError:
        # Never expose validation input or a DB driver exception with header text.
        raise HTTPException(422, "Invalid sender address") from None


def confirm_link(token: str) -> str:
    return capability_link("sender_confirmation", token)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def _get(session: AsyncSession, user_id: uuid.UUID, address: str) -> TrustedSender | None:
    return (
        await session.execute(
            select(TrustedSender).where(
                TrustedSender.user_id == user_id, TrustedSender.address == address
            )
        )
    ).scalar_one_or_none()


async def _count(session: AsyncSession, user_id: uuid.UUID) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(TrustedSender)
                .where(TrustedSender.user_id == user_id)
            )
        ).scalar_one()
    )


async def list_senders(session: AsyncSession, user_id: uuid.UUID) -> list[TrustedSender]:
    return list(
        (
            await session.execute(
                select(TrustedSender)
                .where(TrustedSender.user_id == user_id)
                .order_by(TrustedSender.created_at, TrustedSender.address)
            )
        ).scalars()
    )


async def confirmed_addresses(session: AsyncSession, user_id: uuid.UUID) -> set[str]:
    return {
        a
        for (a,) in (
            await session.execute(
                select(TrustedSender.address).where(
                    TrustedSender.user_id == user_id, TrustedSender.confirmed_at.isnot(None)
                )
            )
        ).all()
    }


async def _audit(
    session: AsyncSession,
    principal: Principal,
    action: AuditAction,
    row: TrustedSender,
    reason: str,
) -> None:
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=action,
        resource=str(row.id),
        reason=reason,
    )


async def add_own_sender(
    session: AsyncSession, redis: Any, *, user: User, address: str, principal: Principal
) -> TrustedSender:
    """Add a pending ``own`` sender and prepare its confirmation email. The caller must
    commit, then call ``send_pending_confirmations``. Raises SenderConflict,
    SenderLimit, or HTTP 429 (before anything is written) past the daily email cap."""
    address = normalize_address(address)
    from app.services.inbound_mail.addresses import lock_address_owner
    from app.services.inbound_mail.gate import inbound_eligibility, require_eligibility

    _, binding = await lock_address_owner(session, user.id)
    if binding is None:
        raise HTTPException(409, "inbound_processor_consent_required")
    require_eligibility(
        await inbound_eligibility(
            session, user_id=user.id, family_id=binding.family_id, address_id=binding.id
        )
    )
    # Serialize additions per login so duplicate checks and the cap hold on PostgreSQL.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    if await _get(session, user.id, address) is not None:
        raise SenderConflict()
    if await _count(session, user.id) >= MAX_TRUSTED_SENDERS:
        raise SenderLimit()
    # Not ``trusted_email``: with verification off that vouches for every address, proven or not.
    if user.email_verified_at is not None and address == normalize_address(user.email):
        row = TrustedSender(
            user_id=user.id, address=address, origin=TrustedSenderOrigin.own, confirmed_at=_now()
        )
        session.add(row)
        await session.flush()
        await _audit(session, principal, AuditAction.trusted_sender_added, row, "own")
        await _audit(
            session, principal, AuditAction.trusted_sender_confirmed, row, "verified_login_email"
        )
        return row
    await rate_limit(
        redis, f"inbound:confirm:{user.id}", limit=CONFIRM_EMAILS_PER_DAY, window_seconds=86_400
    )
    token = secrets.token_urlsafe(32)
    link = confirm_link(token)
    row = TrustedSender(
        user_id=user.id,
        address=address,
        origin=TrustedSenderOrigin.own,
        confirm_token_hash=hash_token(token),
        confirm_expires_at=_now() + datetime.timedelta(hours=CONFIRM_TTL_HOURS),
    )
    session.add(row)
    await session.flush()
    await _audit(session, principal, AuditAction.trusted_sender_added, row, "own")
    session.info.setdefault("inbound_sender_confirmations", []).append(
        (address, link, user.id, row.id)
    )
    return row


def send_pending_confirmations(session: AsyncSession) -> None:
    """After commit only: start delivery without holding the request or its DB transaction."""
    for address, link, user_id, event_id in session.info.pop("inbound_sender_confirmations", []):
        spawn_email(
            _send_confirmation(address, link, user_id=user_id, event_id=event_id),
            label="trusted-sender confirmation email",
        )


async def _send_confirmation(
    address: str, link: str, *, user_id: object | None = None, event_id: object | None = None
) -> None:
    try:
        await send_email(
            MailIntent("ordinary", address, str(event_id or uuid4()), user_id, None),
            subject=CONFIRM_SUBJECT,
            text=confirm_email_text(link),
        )
    except Exception:  # noqa: BLE001 - best-effort; never log an exception carrying mail content
        logger.warning("could not send a trusted-sender confirmation email")


async def add_accepted_sender(
    session: AsyncSession, *, user_id: uuid.UUID, address: str, principal: Principal
) -> TrustedSender:
    """Trust a sender straight from the Inbox. Confirms a pending entry for the same address."""
    address = normalize_address(address)
    await session.execute(select(User.id).where(User.id == user_id).with_for_update())
    row = await _get(session, user_id, address)
    if row is not None:
        if row.confirmed_at is None:
            row.confirmed_at = _now()
            row.confirm_token_hash = None
            row.confirm_expires_at = None
            await _audit(session, principal, AuditAction.trusted_sender_confirmed, row, "accepted")
        return row
    if await _count(session, user_id) >= MAX_TRUSTED_SENDERS:
        raise SenderLimit()
    row = TrustedSender(
        user_id=user_id,
        address=address,
        origin=TrustedSenderOrigin.accepted,
        confirmed_at=_now(),
    )
    session.add(row)
    await session.flush()
    await _audit(session, principal, AuditAction.trusted_sender_added, row, "accepted")
    return row


async def remove_sender(
    session: AsyncSession, *, user_id: uuid.UUID, sender_id: uuid.UUID, principal: Principal
) -> None:
    row = (
        await session.execute(
            select(TrustedSender).where(
                TrustedSender.id == sender_id, TrustedSender.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise LookupError("sender not found")
    await _audit(session, principal, AuditAction.trusted_sender_removed, row, row.origin.value)
    await session.delete(row)
    await session.flush()


async def pending_confirmation(session: AsyncSession, token_hash: str) -> TrustedSender | None:
    """Read-only: the unconfirmed, unexpired sender a confirmation hash names. Opening a
    capability changes nothing; only the explicit confirmation's UPDATE consumes it."""
    return await session.scalar(
        select(TrustedSender).where(
            TrustedSender.confirm_token_hash == token_hash,
            TrustedSender.confirmed_at.is_(None),
            TrustedSender.confirm_expires_at > _now(),
        )
    )


async def confirm_sender_by_hash(
    session: AsyncSession, token_hash: str, *, sender_id: uuid.UUID | None = None
) -> bool:
    """One atomic conditional UPDATE: the row must still hold this hash, unconfirmed and
    unexpired. A capability handle also pins the row id it opened."""
    now = _now()
    pinned = (TrustedSender.id == sender_id,) if sender_id is not None else ()
    sender_id = (
        await session.execute(
            update(TrustedSender)
            .where(
                *pinned,
                TrustedSender.confirm_token_hash == token_hash,
                TrustedSender.confirmed_at.is_(None),
                TrustedSender.confirm_expires_at > now,
            )
            .values(confirmed_at=now, confirm_token_hash=None, confirm_expires_at=None)
            .returning(TrustedSender.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    if sender_id is None:
        return False
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="confirm-link",
        action=AuditAction.trusted_sender_confirmed,
        resource=str(sender_id),
        reason="own",
    )
    return True


async def seed_login_email(
    session: AsyncSession, redis: Any, *, user: User, principal: Principal
) -> None:
    """On enable: put the login email on the list as an ``own`` sender — confirmed when the login
    verified it, else pending a link (a verification-off login email was never proven). Never
    fails the enable — a full list or the daily cap just skips."""
    from fastapi import HTTPException

    if await _get(session, user.id, normalize_address(user.email)) is not None:
        return
    try:
        await add_own_sender(session, redis, user=user, address=user.email, principal=principal)
    except (SenderConflict, SenderLimit, HTTPException):
        return
