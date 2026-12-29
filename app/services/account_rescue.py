"""Mailed "this wasn't me" links that take an account back.

A link is proof of an inbox, nothing more. ``email_change`` restores the old address and
secures the account; ``new_device`` restores the address it was mailed to (the earliest live
``email_change`` link after it recorded it) when that changed since, and secures it;
``reset_hold`` only cancels a waiting reset. Securing signs everyone out, kills the known
password and drops the login's recovery-phrase holds, then a normal reset link is mailed to
the (restored) address. That reset keeps its hold rule, so a rescue never bypasses it.

One transaction, in the shared order: families → account → devices → sessions → credentials
→ the link → PATs → passkeys. The KDF runs before any lock; Redis and mail after the commit.
A redeemed link retires every link issued after it: a takeover can chain a second email
change, and the link for that hop lands in the attacker's mailbox. Older links stay live, so
the attacker can't use theirs to kill the owner's.
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, status
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.account_rescue import AccountRescueLink
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction
from app.models.family import Membership
from app.models.family_key import FamilyKey
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.schemas import AccountRescueOut, RescueSharesEndedOut
from app.security.passwords import hash_password_async
from app.security.principal import Principal
from app.services import auth_links
from app.services import email_verification as ev
from app.services import sessions as core
from app.services.api_key import lock_credential_user, revoke_all_for_user
from app.services.email import (
    MailIntent,
    MailReservation,
    reserve_email,
    spawn_email,
    web_base_url,
)
from app.services.factors import clear_factor
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.ratelimit import (
    auth_admit,
    auth_finish,
    auth_store_transaction,
    client_identity,
    require_auth_admission,
    security_store_unavailable,
)
from app.services.recovery_hold_cancels import send_hold_ends
from app.services.share_link import hash_token

logger = logging.getLogger("dossiermd.account_rescue")

RESCUE_TTL_HOURS = 72
# Copy twin of the /secure-account page (web only: the link opens in a browser everywhere).
RESCUE_INVALID = (
    "This link is no longer valid. If you're worried, sign in and review Settings → Security."
)
RESCUE_EMAIL_TAKEN = "That address is in use by another account. Contact support."
# The ``account_rescued`` audit reason when the secure steps removed a passkey or TOTP: the
# reset that follows is then held (``password_reset_hold.needs_reset_hold``).
RESCUE_FACTOR_REMOVED = "factor_removed"
_SWEEP_PURPOSES = ("email_change", "new_device")
_TOKEN_MAX = 128

RescuePurpose = Literal["email_change", "new_device", "reset_hold"]


RESCUE_HOLD_REASON = "account_rescued"


def _rescue_invalid() -> HTTPException:
    return HTTPException(
        status.HTTP_400_BAD_REQUEST, {"code": "rescue_invalid", "message": RESCUE_INVALID}
    )


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def issue_rescue_link(
    session: AsyncSession, user: User, purpose: RescuePurpose, restore_email: str | None = None
) -> AccountRescueLink:
    """Stage one link that nobody can open yet: its token is made when the mail that carries
    it leaves (``renew_rescue_token``). Caller commits."""
    now = datetime.now(UTC)
    link = AccountRescueLink(
        user_id=user.id,
        purpose=purpose,
        token_hash=hash_token(secrets.token_urlsafe(32)),
        restore_email=restore_email,
        expires_at=now + timedelta(hours=RESCUE_TTL_HOURS),
        created_at=now,
    )
    session.add(link)
    await session.flush()
    return link


async def renew_rescue_token(session: AsyncSession, link_id: UUID) -> str | None:
    """A new raw token for a live link, for the one mail about to leave; the token before it
    stops working. The link's hours start again, because the mail names them. None when the link
    was spent or has expired. Caller commits."""
    token, now = secrets.token_urlsafe(32), datetime.now(UTC)
    result = await session.execute(
        update(AccountRescueLink)
        .where(
            AccountRescueLink.id == link_id,
            AccountRescueLink.consumed_at.is_(None),
            AccountRescueLink.expires_at > now,
        )
        .values(token_hash=hash_token(token), expires_at=now + timedelta(hours=RESCUE_TTL_HOURS))
    )
    return token if result.rowcount else None  # type: ignore[attr-defined]


def rescue_url(token: str) -> str:
    """A fragment, never a query string: it stays out of server logs and Referer headers."""
    return f"{web_base_url()}/secure-account#token={token}"


async def email_reserved(session: AsyncSession, email: str, *, holder: UUID | None = None) -> bool:
    """True while a live ``email_change`` link can still put this address back. ``holder`` is
    the account asking: an address is reserved for its old owner, who may simply return to it."""
    stmt = select(AccountRescueLink.id).where(
        AccountRescueLink.restore_email == email,
        AccountRescueLink.purpose == "email_change",
        AccountRescueLink.consumed_at.is_(None),
        AccountRescueLink.expires_at > datetime.now(UTC),
    )
    if holder is not None:
        stmt = stmt.where(AccountRescueLink.user_id != holder)
    return await session.scalar(stmt.limit(1)) is not None


async def secure_account_locked(
    session: AsyncSession,
    user: User,
    *,
    password_hash: str,
    now: datetime,
    since: datetime,
    locked: core.LockedUserSessions | None,
) -> bool:
    """The login's family set, account, session state, PATs and passkeys are locked. Everyone
    is signed out and the known password dies. ``since`` is when the earliest live alert link
    was mailed: a passkey, TOTP or recovery phrase set up at or
    after it may be the attacker's and goes; one that predates it stays, whatever its age, so
    an inbox reader can't strip a factor the owner already had. True when a factor went: the
    reset that follows is then held. Flush only."""
    from app.services.units import clear_recovery_holder

    await core.revoke_user_sessions_locked(
        session, user=user, now=now, reason="rescue", locked=locked
    )
    await revoke_all_for_user(
        session, user.id, principal=Principal.user(str(user.id)), reason="account rescue"
    )
    user.password_hash = password_hash
    if user.opaque_record is not None:
        user.opaque_cred_version = (user.opaque_cred_version or 1) + 1
        user.opaque_record = os.urandom(158)
    removed = await session.execute(
        delete(WebauthnCredential).where(
            WebauthnCredential.user_id == user.id, WebauthnCredential.created_at >= since
        )
    )
    factor_removed = bool(removed.rowcount)  # type: ignore[attr-defined]
    if (
        user.totp_enabled
        and user.totp_enabled_at is not None
        and _utc(user.totp_enabled_at) >= since
    ):
        clear_factor(user)
        factor_removed = True
    # A staged zero-knowledge reset (or a released-escrow grant) dies with its hold, and the
    # recovery-service holds behind them are queued to end after the commit (durably: the
    # minute cron resends them should the service be down).
    from app.services.password_reset_hold import cancel_hold

    await cancel_hold(session, user.id, reason=RESCUE_HOLD_REASON)
    # Membership families are in the set ``lock_user_inbound_families`` froze; only an owner
    # membership lets a holder recover, so no other family matters. A phrase reissued (or a
    # family made) since the alert may be the attacker's; ``updated_at`` also moves on a key
    # rewrap, which only clears more.
    held = await session.scalars(
        select(FamilyKey.family_id)
        .join(Membership, Membership.family_id == FamilyKey.family_id)
        .where(
            Membership.user_id == user.id,
            FamilyKey.recovery_holder_user_id == user.id,
            FamilyKey.updated_at >= since,
        )
        .order_by(FamilyKey.family_id)
    )
    for family_id in list(held):
        await clear_recovery_holder(session, family_id, user.id, notify_holder=True)
    # A pending change's mailed link needs no session, so it must not outlive the rescue.
    await ev.discard_user_challenges(session, user.id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.account_rescued,
        reason=RESCUE_FACTOR_REMOVED if factor_removed else None,
    )
    return factor_removed


async def _sweep_since(session: AsyncSession, link: AccountRescueLink, now: datetime) -> datetime:
    """The earliest live alert link at or before the redeemed one. Every live link proves the
    same inbox, so this gives a rescue no reach its holder lacks; a later email change can't
    shield a passkey the attacker added after their sign-in alert."""
    earliest = await session.scalar(
        select(func.min(AccountRescueLink.created_at)).where(
            AccountRescueLink.user_id == link.user_id,
            AccountRescueLink.purpose.in_(_SWEEP_PURPOSES),
            AccountRescueLink.consumed_at.is_(None),
            AccountRescueLink.expires_at > now,
            AccountRescueLink.created_at <= link.created_at,
        )
    )
    return _utc(earliest if earliest is not None else link.created_at)


async def _admit(redis: Any, request: Request) -> None:
    async with auth_store_transaction():
        reservation = require_auth_admission(
            await auth_admit(redis, purpose="rescue", identity=client_identity(request))
        )
        if not await auth_finish(redis, reservation, outcome="passed"):
            raise security_store_unavailable()


async def _live_link(session: AsyncSession, token: str) -> AccountRescueLink | None:
    # A real link is short ASCII; the check keeps a lone surrogate from reaching ``encode``.
    if not token.isascii() or len(token) > _TOKEN_MAX:
        return None
    link = await session.scalar(
        select(AccountRescueLink)
        .where(AccountRescueLink.token_hash == hash_token(token))
        .execution_options(populate_existing=True)
    )
    if link is None or link.consumed_at is not None or _utc(link.expires_at) <= datetime.now(UTC):
        return None
    return link


async def _locked_link(session: AsyncSession, link_id: UUID, now: datetime) -> AccountRescueLink:
    link = await session.scalar(
        select(AccountRescueLink)
        .where(AccountRescueLink.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None or link.consumed_at is not None or _utc(link.expires_at) <= now:
        raise _rescue_invalid()
    return link


async def _cancel_held_reset(
    session: AsyncSession, redis: Any, link_id: UUID, user_id: UUID
) -> AccountRescueOut:
    """The hold only: the secure steps don't run. With no hold left the reset already applied
    or was cancelled, so saying "your password hasn't changed" could be false: the link is dead."""
    from app.services.password_reset_hold import CANCELLED_BY_LINK, cancel_hold, recovery_released

    await session.rollback()
    now = datetime.now(UTC)
    try:
        user = await lock_credential_user(session, user_id)
        link = await _locked_link(session, link_id, now)
        released = recovery_released(user)
        # ``cancel_hold`` queues, in this transaction, the end of each recovery-service hold
        # it lets go of: the one the api hold names, and the one a released escrow's staged
        # grant came from; never "every hold of this login".
        if not await cancel_hold(session, user_id, reason=CANCELLED_BY_LINK):
            raise _rescue_invalid()
        link.consumed_at = now  # validated and spent first: a replay finds it consumed
        await session.commit()
    except HTTPException as exc:
        await session.rollback()
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            raise _rescue_invalid() from None
        raise
    # After the commit, with no transaction or lock held. Should this fail, the cancelled
    # api rows already stop a release, and the minute cron sends the queued cancel until
    # the recovery service acknowledges it (so it stops mailing the owner).
    await send_hold_ends(session, user_id=user_id)
    with contextlib.suppress(Exception):  # realtime is best-effort
        await publish_user_change(redis, user_id, "profile")
    return AccountRescueOut(outcome="keys_released" if released else "reset_cancelled")


async def _send_reset_link(redis: Any, session: AsyncSession, user_id: UUID) -> None:
    """Best effort, after the commit: a normal reset link through the ordinary issuer. A mail
    budget refusal leaves the page's advice standing: "Forgot password" issues another."""
    from app.services.password_reset import deliver_reset_mail

    user = await session.get(User, user_id, populate_existing=True)
    if user is None:
        return
    epoch, email = auth_links.auth_credential_epoch(user), user.email
    reservation: MailReservation | None = None
    with contextlib.suppress(HTTPException):
        async with auth_store_transaction():
            reservation = await reserve_email(MailIntent("access", email, uuid4().hex))
    if reservation is not None:
        spawn_email(
            deliver_reset_mail(redis, user_id=user_id, epoch=epoch, reservation=reservation),
            label="password-reset",
        )


async def _secure(
    session: AsyncSession, redis: Any, link_id: UUID, user_id: UUID, password_hash: str
) -> AccountRescueOut:
    """Restore the address the link was mailed to, then the secure steps, in one transaction."""
    await session.rollback()
    now = datetime.now(UTC)
    family_ids: list[UUID] = []
    try:
        await lock_user_inbound_families(session, user_id)
        user = await lock_credential_user(session, user_id)
        if user.is_demo:
            raise _rescue_invalid()
        prior_epoch, prior_email = auth_links.auth_credential_epoch(user), user.email
        locked = None
        locked = await core.lock_user_session_state_locked(session, user=user)
        link = await _locked_link(session, link_id, now)
        for model in (PersonalAccessToken, WebauthnCredential):
            await session.execute(
                select(model.id)
                .where(model.user_id == user_id)
                .order_by(model.id)
                .with_for_update()
            )
        # A device link proves the inbox the account had when it was mailed. The earliest live
        # change after it recorded that address; a later one holds an attacker's own hop.
        source: AccountRescueLink | None = link
        if link.purpose != "email_change":
            source = await session.scalar(
                select(AccountRescueLink)
                .where(
                    AccountRescueLink.user_id == user_id,
                    AccountRescueLink.id != link.id,
                    AccountRescueLink.purpose == "email_change",
                    AccountRescueLink.consumed_at.is_(None),
                    AccountRescueLink.expires_at > now,
                    AccountRescueLink.created_at >= link.created_at,
                )
                .order_by(AccountRescueLink.created_at, AccountRescueLink.id)
                .limit(1)
            )
        restored = source is not None
        if source is not None:
            restore_email = str(source.restore_email)
            if await session.scalar(
                select(User.id).where(User.email == restore_email, User.id != user_id)
            ):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {"code": "rescue_email_taken", "message": RESCUE_EMAIL_TAKEN},
                )
            family_ids = await ev.clear_pending_elevations(session, user_id)
            # Sealed emergency grants name this login's address; they need new keys now.
            from app.services.breakglass import mark_creator_grants_for_rekey

            await mark_creator_grants_for_rekey(session, user_id)
            # So do the 72-hour recovery copies this owner sealed.
            from app.api.opaque_auth import mark_owner_escrow_stale

            await mark_owner_escrow_stale(session, user_id)
            user.email = restore_email
            user.email_verified_at = now
        since = await _sweep_since(session, link, now)
        await secure_account_locked(
            session,
            user,
            password_hash=password_hash,
            now=now,
            since=since,
            locked=locked,
        )
        link.consumed_at = now
        await session.execute(
            update(AccountRescueLink)
            .where(
                AccountRescueLink.user_id == user_id,
                AccountRescueLink.consumed_at.is_(None),
                AccountRescueLink.created_at >= link.created_at,
            )
            .values(consumed_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    except IntegrityError:
        # The unique address constraint lost a race ``email_reserved`` should have prevented.
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "rescue_email_taken", "message": RESCUE_EMAIL_TAKEN}
        ) from None
    except LookupError:
        await session.rollback()
        raise _rescue_invalid() from None
    except HTTPException as exc:
        await session.rollback()
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            raise _rescue_invalid() from None
        raise
    await auth_links.invalidate_auth_links(redis, email=prior_email, credential_epoch=prior_epoch)
    # The link is spent, so nothing after the commit may stop the rescue halfway: the reset
    # link and the end of every outward share still run when the recovery service is down.
    # The api rows that let a hold release are gone, and the queued ends are retried.
    await send_hold_ends(session, user_id=user_id)
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    try:
        await get_recovery_hsm_client().cancel_user_holds(user_id, reason=RESCUE_HOLD_REASON)
    except Exception:  # noqa: BLE001 - best effort, see above
        logger.warning("account_rescue.cancel_user_holds_failed user_id=%s", user_id)
    with contextlib.suppress(Exception):  # realtime is best-effort
        for family_id in family_ids:
            await publish_change(redis, family_id, "memberships")
        await publish_user_change(redis, user_id, "profile")
    await _send_reset_link(redis, session, user_id)
    ended = await _end_outward_shares(redis, user_id, since)
    return AccountRescueOut(
        outcome="email_restored" if restored else "account_secured", shares_ended=ended
    )


async def _end_outward_shares(redis: Any, user_id: UUID, since: datetime) -> RescueSharesEndedOut:
    """After the commit, end what this login handed outward since the
    alert: links, codes, invitations, schedules, claim and emergency grants (the operator
    response's own sweep, narrowed to ``since``), then its pending connection requests. Each
    family or grant is its own transaction behind its family locks; nothing here undoes the
    secure steps, and a step that fails is reported, not raised."""
    from app.services.secops.actors import Actor
    from app.services.secops.response import end_planted

    actor = Actor(ActorType.user, str(user_id), None, "rescue")
    planted = await end_planted(
        user_id, actor=actor, alert_id=None, now=datetime.now(UTC), since=since
    )
    requests, failed = await _cancel_connection_requests(redis, user_id, since)
    joined, connected, uncounted = await _count_left_in_place(user_id, since)
    return RescueSharesEndedOut(
        document_links=planted.document_links,
        report_links=planted.report_links,
        intake_links=planted.intake_links,
        connection_codes=planted.connection_codes,
        connection_requests=requests,
        claim_grants=planted.claim_grants,
        invitations=planted.invitations,
        schedules_paused=planted.schedules_paused,
        emergency_grants=planted.emergency_grants,
        members_joined=joined,
        connections_made=connected,
        incomplete=planted.failed or failed or uncounted,
    )


async def _count_left_in_place(user_id: UUID, since: datetime) -> tuple[int, int, bool]:
    """What the rescue leaves for the owner to review, counted.
    A login that accepted this login's invitation, or a connection it made or accepted, may be a
    real relative's, so removing either is the owner's call. Returns (joined, connected, failed)."""
    from app import db
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.family import Invitation, InvitationStatus

    try:
        async with db.SessionLocal() as session:
            joined = await session.scalar(
                select(func.count())
                .select_from(Invitation)
                .where(
                    Invitation.invited_by_user_id == user_id,
                    Invitation.status == InvitationStatus.accepted,
                    Invitation.created_at >= since,
                )
            )
            connected = await session.scalar(
                select(func.count())
                .select_from(UnitConnection)
                .where(
                    UnitConnection.status == ConnectionStatus.accepted,
                    or_(
                        and_(
                            UnitConnection.requested_by_user_id == user_id,
                            UnitConnection.created_at >= since,
                        ),
                        and_(
                            UnitConnection.responded_by_user_id == user_id,
                            UnitConnection.updated_at >= since,
                        ),
                    ),
                )
            )
    except Exception:  # noqa: BLE001 - reported like a failed sweep step
        return 0, 0, True
    return joined or 0, connected or 0, False


async def _cancel_connection_requests(
    redis: Any, user_id: UUID, since: datetime
) -> tuple[int, bool]:
    """A request this login sent since the alert that the other family has not answered. An
    accepted connection is left: the other family holds it, and ending it is the owner's call."""
    from app import db
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.services.connection_authority import lock_connection_sides, sever_connection_links

    try:
        async with db.SessionLocal() as session:
            ids = list(
                await session.scalars(
                    select(UnitConnection.id).where(
                        UnitConnection.requested_by_user_id == user_id,
                        UnitConnection.status == ConnectionStatus.pending,
                        UnitConnection.created_at >= since,
                    )
                )
            )
    except Exception:  # noqa: BLE001 - reported like a failed sweep step
        return 0, True
    cancelled, failed = 0, False
    for connection_id in ids:
        try:
            async with db.SessionLocal() as session:
                conn = await lock_connection_sides(session, connection_id)
                if conn.status != ConnectionStatus.pending or conn.requested_by_user_id != user_id:
                    continue
                conn.status = ConnectionStatus.revoked
                await sever_connection_links(session, conn)
                await record_audit(
                    session,
                    actor_type=ActorType.user,
                    actor_id=str(user_id),
                    action=AuditAction.connection_revoke,
                    family_id=conn.requester_family_id,
                    resource=str(conn.id),
                    reason="revoked",
                )
                await session.commit()
                sides = (conn.requester_family_id, conn.addressee_family_id)
        except Exception:  # noqa: BLE001 - one request's failure leaves the rest ended
            failed = True
            continue
        cancelled += 1
        with contextlib.suppress(Exception):  # realtime is best-effort
            for family_id in sides:
                for resource in ("connections", "notifications"):
                    await publish_change(redis, family_id, resource)
    return cancelled, failed


async def redeem_rescue_link(
    session: AsyncSession, redis: Any, request: Request, token: str
) -> AccountRescueOut:
    """``POST /auth/rescue``: admission precedes the lookup; a live link precedes the KDF."""
    await _admit(redis, request)
    link = await _live_link(session, token)
    if link is None:
        raise _rescue_invalid()
    link_id, user_id = link.id, link.user_id
    if link.purpose == "reset_hold":
        return await _cancel_held_reset(session, redis, link_id, user_id)
    password_hash = await hash_password_async(secrets.token_urlsafe(32))
    return await _secure(session, redis, link_id, user_id, password_hash)
