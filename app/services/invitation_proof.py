"""Invitation-bound inbox proof. Callers own transactions and commit before sending mail."""

from __future__ import annotations

# Separate from domain crypto locks and KDF leases; no waiting work queue.
import asyncio
import hashlib
import hmac
import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import HTTPException
from sqlalchemy import String, cast, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, AsyncTransaction

from app.config import get_settings
from app.models.email_challenge import EmailChallenge
from app.models.family import Invitation, InvitationStatus
from app.models.user import User
from app.schemas import normalize_email
from app.services import email_verification as ev
from app.services.admission_observer import record
from app.services.cost_admission import STORE_DEADLINE_SECONDS, _busy, _release_lease, _unavailable
from app.services.email import (
    MailIntent,
    MailReservation,
    MailResult,
    capability_link,
    reserve_email,
    send_email,
    spawn_email,
)
from app.services.invitations import live_previous_token
from app.services.ratelimit import auth_store_transaction
from app.services.share_link import hash_token

logger = logging.getLogger("dossiermd.invitation_proof")


def _string_keys(value: Any) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON binding keys must be strings")
            _string_keys(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            _string_keys(nested)


def _email(value: str) -> str:
    return normalize_email(value)


def credential_commitment(challenge_id: uuid.UUID, binding: dict[str, Any], password: str) -> str:
    """Keyed, challenge-specific commitment; never a reusable login password hash."""
    key = hmac.new(
        get_settings().jwt_secret.get_secret_value().encode(),
        b"dossiermd/invitation-credential/v1",
        hashlib.sha256,
    ).digest()
    _string_keys(binding)
    encoded = json.dumps(
        binding, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()
    message = (
        challenge_id.bytes + len(encoded).to_bytes(4, "big") + encoded + password.encode("utf-8")
    )
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _offer_binding(invitation: Invitation) -> dict[str, Any]:
    return {
        "version": 1,
        "invite_id": str(invitation.id),
        "family_id": str(invitation.family_id),
        "kind": invitation.kind,
        "member_id": str(invitation.member_id) if invitation.member_id is not None else None,
        "email": invitation.email,
        "inviter_user_id": (
            str(invitation.invited_by_user_id)
            if invitation.invited_by_user_id is not None
            else None
        ),
        "token_hash": invitation.token,
        "role": invitation.role.value,
        "moveout_retention": invitation.moveout_retention,
        "moveout_connect": invitation.moveout_connect,
    }


def offer_matches(payload: dict[str, Any], invitation: Invitation) -> bool:
    """The proof still binds this exact offer. Its link hash may be the one a resend replaced,
    for as long as that link itself stands."""
    offer = _offer_binding(invitation)
    token_hash = offer.pop("token_hash")
    bound = payload.get("token_hash")
    return all(payload.get(key) == value for key, value in offer.items()) and (
        bound == token_hash or (bound is not None and bound == live_previous_token(invitation))
    )


async def issue_invite_challenge(
    session: AsyncSession,
    invitation: Invitation,
    *,
    password: str | None,
    registration: dict[str, Any] | None,
    user: User | None = None,
    admission_deadline: float | None = None,
    offer_hash: str | None = None,
) -> ev.IssuedChallenge:
    """Stage one invite proof without looking up an account or hashing a login password.
    ``offer_hash`` names the link the invitee opened, which may be the one a resend replaced:
    the proof stands exactly as long as that link does."""
    binding = _offer_binding(invitation)
    if offer_hash is not None:
        binding["token_hash"] = offer_hash
    if invitation.kind not in ("join", "graduation"):
        raise ValueError("unsupported invitation kind")
    if user is None:
        if password is None or registration is None:
            raise ValueError("password and registration are required")
        binding = {
            **binding,
            "mode": "create",
            **{
                key: registration[key]
                for key in (
                    "display_name",
                    "country",
                    "acceptance",
                    "submitted_at",
                )
            },
        }
    else:
        if _email(user.email) != _email(binding["email"]):
            raise ValueError("current email must match the invitation")
        binding = {
            **binding,
            "mode": "existing",
            "user_id": str(user.id),
            "token_version": user.token_version,
        }
    # Reserve before issuance re-arms the working proof. Delivery reuses this one charge.
    async with auth_store_transaction(deadline=admission_deadline):
        reservation = await reserve_email(
            MailIntent(
                "invitation",
                invitation.email,
                f"invite-proof:{uuid.uuid4()}",
                invitation.invited_by_user_id,
                invitation.family_id,
                recipient_requested=True,
            )
        )
    issued = await ev.issue_challenge(
        session,
        purpose=(
            ev.ChallengePurpose.invite
            if invitation.kind == "join"
            else ev.ChallengePurpose.invite_graduate
        ),
        email=binding["email"],
        user_id=user.id if user is not None else None,
        payload=binding,
        invite_id=invitation.id,
        reservation=reservation,
    )
    if user is None and password is not None:
        issued.challenge.payload = {
            **binding,
            "credential_commitment": credential_commitment(
                issued.challenge.id,
                binding,
                password,
            ),
        }
    await session.flush()
    return issued


async def pending_invite_challenge_id(
    session: AsyncSession, invitation: Invitation, *, user: User | None = None
) -> uuid.UUID:
    """Keep the delivered code usable in the form when a uniform start is suppressed."""
    ch = await session.scalar(
        select(EmailChallenge)
        .where(
            EmailChallenge.purpose.in_(ev._INVITE_PURPOSES),
            EmailChallenge.payload["invite_id"].as_string() == str(invitation.id),
            EmailChallenge.consumed_at.is_(None),
            EmailChallenge.expires_at > ev._now(),
        )
        .order_by(EmailChallenge.created_at.desc())
        .limit(1)
    )
    if ch is not None:
        payload = ch.payload or {}
        if (
            ch.email == invitation.email
            and offer_matches(payload, invitation)
            and payload.get("mode") == ("create" if user is None else "existing")
            and ch.user_id == (user.id if user is not None else None)
        ):
            return ch.id
    return uuid.uuid4()


def _expire(ch: EmailChallenge) -> None:
    ch.expires_at = ev._now()
    ch.payload = None


@dataclass(frozen=True)
class InviteProofReference:
    """What an opened proof-link capability may retain: ids, hashes and the bound mode.

    It proves the inbox only together with the final checker under the completion locks;
    holding it is never a KDF, password, consumption or account-existence result."""

    invitation_id: uuid.UUID
    family_id: uuid.UUID
    invitation_token_hash: str
    challenge_id: uuid.UUID
    proof_hash: str
    mode: Literal["create", "existing"]
    expires_at: datetime


async def lookup_invite_proof_reference(
    session: AsyncSession, *, proof_hash: str
) -> InviteProofReference | None:
    """Bounded, nonconsuming lookup of a mailed proof by its unique link hash.

    The invitation is derived from the challenge's stored payload, never from a caller
    hint, and the full offer binding and current invitation policy must still hold.
    """
    from app.services.invitations import require_inviter_access

    ch = await session.scalar(
        select(EmailChallenge)
        .where(
            ev.has_link(proof_hash),
            EmailChallenge.purpose.in_(ev._INVITE_PURPOSES),
        )
        .execution_options(populate_existing=True)
    )
    if (
        ch is None
        or not ev.is_live(ch)
        or not ev.link_matches(ch, proof_hash)
        or ch.attempts >= ev.MAX_CODE_ATTEMPTS
    ):
        return None
    payload = ch.payload
    if (
        not isinstance(payload, dict)
        or type(payload.get("version")) is not int
        or payload.get("version") != 1
        or payload.get("mode") not in ("create", "existing")
        or not isinstance(payload.get("invite_id"), str)
    ):
        return None
    try:
        invitation_id = uuid.UUID(payload["invite_id"])
    except ValueError:
        return None
    invitation = await session.scalar(
        select(Invitation)
        .where(Invitation.id == invitation_id)
        .execution_options(populate_existing=True)
    )
    if invitation is None:
        return None
    if (
        not offer_matches(payload, invitation)
        or ch.email != invitation.email
        or invitation.kind not in ("join", "graduation")
        or ch.purpose != ("invite" if invitation.kind == "join" else "invite_graduate")
        or invitation.status != InvitationStatus.pending
        or ev._utc(invitation.expires_at) <= ev._now()
    ):
        return None
    try:
        await require_inviter_access(session, invitation, lock=False)
    except HTTPException:
        return None
    return InviteProofReference(
        invitation_id=invitation.id,
        family_id=invitation.family_id,
        invitation_token_hash=payload["token_hash"],
        challenge_id=ch.id,
        proof_hash=proof_hash,
        mode=payload["mode"],
        expires_at=min(ev._utc(ch.expires_at), ev._utc(invitation.expires_at)),
    )


def check_invite_proof(
    ch: EmailChallenge,
    invitation: Invitation,
    *,
    password: str | None,
    user: User | None,
    code: str | None,
    proof_token: str | None,
) -> bool:
    """Legacy raw-proof wrapper: hash the presented link proof once, then delegate."""
    return check_invite_proof_reference(
        ch,
        invitation,
        password=password,
        user=user,
        code=code,
        proof_hash=hash_token(proof_token) if proof_token is not None else None,
    )


def check_invite_proof_reference(
    ch: EmailChallenge,
    invitation: Invitation,
    *,
    password: str | None,
    user: User | None,
    code: str | None,
    proof_hash: str | None,
) -> bool:
    """Check a locked row without consuming it. Caller commits misses/expiry on refusal.

    Domain authority is revalidated by the completion transaction; this checks the entire
    offered binding and current ceremony credentials again, never a caller's proof boolean.
    ``proof_hash`` comes only from a hashed body proof or an internally resolved proof
    reference, and is compared with the locked row (``email_verification.link_matches``).
    """
    if ch.purpose not in ev._INVITE_PURPOSES or not ev.is_live(ch):
        return False
    if ch.attempts >= ev.MAX_CODE_ATTEMPTS:
        return False
    payload = ch.payload
    offer = _offer_binding(invitation)
    if (
        not isinstance(payload, dict)
        or type(payload.get("version")) is not int
        or payload.get("version") != 1
        or not offer.keys() <= payload.keys()
        or payload.get("mode") not in ("create", "existing")
    ):
        _expire(ch)
        return False
    if payload["mode"] == "create":
        required = {
            "credential_commitment",
            "display_name",
            "country",
            "acceptance",
            "submitted_at",
        }
    else:
        required = {"user_id", "token_version"}
    if not required <= payload.keys():
        _expire(ch)
        return False
    purpose = "invite" if invitation.kind == "join" else "invite_graduate"
    if ch.purpose != purpose:
        return False
    if (
        not offer_matches(payload, invitation)
        or ch.email != offer["email"]
        or invitation.kind not in ("join", "graduation")
        or invitation.status != InvitationStatus.pending
        or ev._utc(invitation.expires_at) <= ev._now()
    ):
        _expire(ch)
        return False
    if (code is None) == (proof_hash is None):
        ev._count_miss(ch)
        return False
    if code is not None:
        if not ev.check_code(ch, code):
            return False
    elif proof_hash is not None and not ev.link_matches(ch, proof_hash):
        ev._count_miss(ch)
        return False
    if payload["mode"] == "create":
        commitment = payload["credential_commitment"]
        binding = {key: value for key, value in payload.items() if key != "credential_commitment"}
        credentials_match = (
            user is None
            and ch.user_id is None
            and password is not None
            and isinstance(commitment, str)
            and hmac.compare_digest(
                commitment.encode(),
                credential_commitment(ch.id, binding, password).encode(),
            )
        )
    else:
        credentials_match = (
            user is not None
            and ch.user_id == user.id
            and payload["user_id"] == str(user.id)
            and payload["token_version"] == user.token_version
            and _email(user.email) == _email(offer["email"])
        )
    if not credentials_match:
        ev._count_miss(ch)
    return credentials_match


async def expire_pending_invite_proofs(session: AsyncSession, *, batch: int = 500) -> int:
    """Cutover only: expire at most 500 rows; caller commits/repeats with ingress stopped."""
    if not 1 <= batch <= 500:
        raise ValueError("batch must be between 1 and 500")
    now = ev._now()
    ids = list(
        await session.scalars(
            select(EmailChallenge.id)
            .where(
                EmailChallenge.purpose.in_(ev._INVITE_PURPOSES),
                EmailChallenge.consumed_at.is_(None),
                or_(
                    EmailChallenge.expires_at > now,
                    # JSON None is stored as JSON null; SQL IS NOT NULL would never finish.
                    cast(EmailChallenge.payload, String) != "null",
                ),
            )
            .order_by(EmailChallenge.id)
            .limit(batch)
            .with_for_update(skip_locked=True)
        )
    )
    if ids:
        await session.execute(
            update(EmailChallenge)
            .where(EmailChallenge.id.in_(ids))
            .values(expires_at=now, payload=None)
        )
    return len(ids)


async def _deliver_invite_proof_mail(
    *,
    email: str,
    subject: str,
    text: str,
    inviter_user_id: uuid.UUID,
    family_id: uuid.UUID,
    event_id: str,
    reservation: MailReservation | None = None,
) -> MailResult:
    """Budgeted as recipient-requested invitation mail of the inviting family, so other
    accounts' invitations to the same address cannot use it up; one event per issued proof."""
    return await send_email(
        MailIntent(
            "invitation", email, event_id, inviter_user_id, family_id, recipient_requested=True
        ),
        subject,
        text,
        reservation=reservation,
    )


def invite_proof_link(issued: ev.IssuedChallenge) -> str:
    """The proof token alone is the authority; challenge id and mode are navigation hints
    that the server re-derives from the stored proof. No raw offer rides this mail.
    (The fragment reader has shipped, so there is no release flag.)"""
    ch = issued.challenge
    hints = urlencode({"challenge_id": str(ch.id), "mode": (ch.payload or {})["mode"]})
    return f"{capability_link('invite', issued.link_token)}&{hints}"


def spawn_invite_proof_mail(
    issued: ev.IssuedChallenge,
    *,
    inviter_user_id: uuid.UUID,
    family_id: uuid.UUID,
) -> None:
    """Caller has committed. Build the link now; the spawned coroutine owns no ORM state."""
    ch = issued.challenge
    reservation = issued.reservation
    if reservation is None:
        raise ValueError("invite proof mail requires a reservation")
    link = invite_proof_link(issued)
    payload = ch.payload or {}
    if payload.get("mode") == "existing":
        credential_line = "Sign in to the account that requested this code before you confirm.\n"
    elif "opaque_user_id" in payload:
        # A password-never-sent ceremony lives in the browser tab that started it: the code is
        # entered there, and no password is asked for again.
        credential_line = "Enter the code in the browser tab where you started.\n"
    else:
        credential_line = "When you confirm, enter the password you chose for this invitation.\n"
    subject = f"Your DossierMD code: {issued.code}"
    link_lines = f"Or open this link, then confirm:\n{link}\n" if link is not None else ""
    text = (
        f"Enter this code to {ev._PURPOSE_LINE[ch.purpose]}: {issued.code}\n\n"
        f"{link_lines}{credential_line}\n"
        + ("The code and link expire" if link is not None else "The code expires")
        + " in 30 minutes. If this wasn't you, you can ignore this email."
    )
    spawn_email(
        ev.retiring_previous(
            issued,
            _deliver_invite_proof_mail(
                email=ch.email,
                subject=subject,
                text=text,
                inviter_user_id=inviter_user_id,
                family_id=family_id,
                event_id=reservation.intent.dedupe_id,
                reservation=reservation,
            ),
        ),
        label="invitation-proof",
    )


_GRADUATION_SLOTS = threading.BoundedSemaphore(2)
_GRADUATION_LEASE: ContextVar[tuple[AsyncConnection, AsyncTransaction] | None] = ContextVar(
    "invitation_graduation_lease", default=None
)


async def check_graduation_lease() -> None:
    lease = _GRADUATION_LEASE.get()
    if lease is None:  # SQLite functional tests and the separately admitted final-core races.
        return
    connection, transaction = lease
    try:
        async with asyncio.timeout(STORE_DEADLINE_SECONDS):
            if connection.invalidated or not transaction.is_active:
                raise ConnectionError("Graduation lease lost")
            await connection.execute(text("SELECT 1"))
    except Exception:
        raise _unavailable() from None


def invitation_engine(session: AsyncSession) -> AsyncEngine:
    bind = session.bind
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    if not isinstance(engine, AsyncEngine):
        raise _unavailable()
    return engine


@asynccontextmanager
async def invitation_graduation_slot(
    engine: AsyncEngine, family_id: uuid.UUID
) -> AsyncIterator[None]:
    connection = None
    transaction = None
    slot = False
    token = None
    try:
        if engine.dialect.name != "sqlite":
            try:
                async with asyncio.timeout(STORE_DEADLINE_SECONDS):
                    connection = await engine.connect()
                    transaction = await connection.begin()
                    admitted = await connection.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_invite_graduation:{family_id}"},
                    )
            except Exception:
                record("invitation.graduation.family")
                raise _unavailable() from None
            record("invitation.graduation.family")
            if not admitted:
                raise _busy()
        slot = _GRADUATION_SLOTS.acquire(blocking=False)
        record("invitation.graduation.process")
        if not slot:
            raise _busy()
        token = _GRADUATION_LEASE.set(
            (connection, transaction)
            if connection is not None and transaction is not None
            else None
        )
        yield
    finally:
        if token is not None:
            _GRADUATION_LEASE.reset(token)
        try:
            if connection is not None:
                try:
                    await _release_lease(connection, transaction)
                except Exception as exc:
                    # Completion checks the lease before committing. Cleanup must never
                    # replace a durable result or the original refusal with another error.
                    logger.warning("Graduation lease release failed (%s)", type(exc).__name__)
        finally:
            if slot:
                _GRADUATION_SLOTS.release()
