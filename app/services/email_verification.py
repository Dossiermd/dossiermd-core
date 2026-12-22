"""Account email verification: challenges, codes, links and the trusted-address rule.

A challenge proves
control of an inbox for one purpose: a pending signup (no User exists yet), a change of
sign-in address, re-verifying the current one, or an invitation bound to its offer and
credentials. Codes are stored as an HMAC keyed off the JWT secret, so a DB-only leak cannot
brute-force 10^6 codes offline. Link tokens are stored as SHA-256. Callers commit; mail is
spawned only after that commit.
"""

from __future__ import annotations

import datetime as dt
import enum
import hashlib
import hmac
import secrets
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import ColumnElement, CursorResult, and_, case, delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as appdb
from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction
from app.models.email_challenge import EmailChallenge
from app.models.family import Membership
from app.models.user import User
from app.security.passwords import verify_password_async
from app.services.email import (
    MailIntent,
    MailReservation,
    MailResult,
    reserve_email,
    send_email,
    spawn_email,
    verify_email_link,
    web_base_url,
)
from app.services.share_link import hash_token

EMAIL_CHALLENGE_TTL = dt.timedelta(minutes=30)
RESEND_WINDOW = dt.timedelta(hours=24)
MAX_CODE_ATTEMPTS = 5
CODE_LENGTH = 6
CODE_INVALID = {"code": "code_invalid", "message": "That code is wrong or has expired."}

EmailStatus = Literal["verified", "unverified", "unchecked"]


class ChallengePurpose(str, enum.Enum):
    signup = "signup"
    change = "change"
    verify = "verify"
    invite = "invite"
    invite_graduate = "invite_graduate"


_USER_PURPOSES = (ChallengePurpose.change.value, ChallengePurpose.verify.value)
_INVITE_PURPOSES = (ChallengePurpose.invite.value, ChallengePurpose.invite_graduate.value)


@dataclass(frozen=True)
class IssuedChallenge:
    challenge: EmailChallenge
    code: str
    link_token: str
    reservation: MailReservation | None = None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _utc(value: dt.datetime) -> dt.datetime:
    # SQLite hands back naive datetimes; every value we write is UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=dt.UTC)


def verification_enabled() -> bool:
    return get_settings().email_verification


def trusted_email(user: User) -> str | None:
    """The user's address if we may rely on it belonging to them, else None.

    Use for anything that trusts the ADDRESS as identity: superuser promotion, invite
    matching, digests, and future breach/step-up mail. Do NOT gate security tripwires on it
    (new-device alert, email-changed notices, recovery-reset notice, family-deleted notice) or
    password reset: they warn the current holder, and withholding them only helps an attacker.
    With verification off, every address is trusted, so off-switch installs keep today's
    behaviour.
    """
    if not verification_enabled() or user.email_verified_at is not None:
        return user.email
    return None


def email_status(user: User) -> EmailStatus:
    if user.email_verified_at is not None:
        return "verified"
    return "unverified" if verification_enabled() else "unchecked"


async def clear_pending_elevations(session: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Caller freezes all family locks and the user row before this ordered roster lock.
    Clear roles before mutating User; caller commits and publishes to these families."""
    memberships = list(
        await session.scalars(
            select(Membership)
            .where(Membership.user_id == user_id)
            .order_by(Membership.family_id, Membership.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for membership in memberships:
        if membership.pending_role is not None:
            membership.pending_role = None
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(user_id),
                action=AuditAction.membership_role_change,
                family_id=membership.family_id,
                resource=str(user_id),
                reason="pending role cleared on email change",
            )
    return [membership.family_id for membership in memberships]


def normalize_code(raw: str) -> str:
    """Keep only ASCII digits: digit ranges agree across languages; whitespace does not. TWIN:
    web lib/emailVerification.ts normalizeCode ↔ Android ui/EmailVerification.kt ↔ iOS
    UI/EmailVerification.swift."""
    return "".join(ch for ch in raw if "0" <= ch <= "9")


def _code_key() -> bytes:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dossiermd/email-code/v1"
    ).derive(secret)


def code_hmac(challenge_id: uuid.UUID, code: str) -> str:
    return hmac.new(_code_key(), f"{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _previous_live(ch: EmailChallenge) -> bool:
    return ch.previous_expires_at is not None and _utc(ch.previous_expires_at) > _now()


def _arm(ch: EmailChallenge, reservation: MailReservation | None = None) -> IssuedChallenge:
    """Give the row a fresh code and link. A code that still works stays valid as the previous
    one until the new mail is accepted (``retiring_previous``), and no later than its own expiry.
    An already kept previous code wins over an unconfirmed current one, so at most two are ever
    valid. Both share one attempt count, so a resend never buys more guesses at the old code."""
    if ch.expires_at is None or not is_live(ch):
        ch.previous_code_hmac = ch.previous_link_hash = ch.previous_expires_at = None
        ch.attempts = 0
    elif not _previous_live(ch):
        ch.previous_code_hmac = ch.code_hmac
        ch.previous_link_hash = ch.link_hash
        ch.previous_expires_at = ch.expires_at
    code = f"{secrets.randbelow(10**CODE_LENGTH):0{CODE_LENGTH}d}"
    token = secrets.token_urlsafe(32)
    ch.code_hmac = code_hmac(ch.id, code)
    ch.link_hash = hash_token(token)
    ch.expires_at = _now() + EMAIL_CHALLENGE_TTL
    return IssuedChallenge(challenge=ch, code=code, link_token=token, reservation=reservation)


def is_live(ch: EmailChallenge) -> bool:
    return ch.consumed_at is None and _utc(ch.expires_at) > _now()


def is_resendable(ch: EmailChallenge) -> bool:
    return ch.consumed_at is None and _utc(ch.created_at) > _now() - RESEND_WINDOW


async def _lock_scope(session: AsyncSession, key: str) -> None:
    """Serialize challenge issuance per signup address, user or invitation for the rest of
    this transaction, so two concurrent requests cannot both "delete nothing, then
    insert" and leave two live challenges. Postgres only: SQLite (the test DB) already
    serializes writers."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key}
        )


type _Scope = tuple[ColumnElement[bool], ...]


async def _lock_rearmable(
    session: AsyncSession,
    scope: _Scope,
    purpose: ChallengePurpose,
    email: str,
    user_id: uuid.UUID | None,
) -> EmailChallenge | None:
    """The live challenge in ``scope`` whose code went to this exact inbox, for this purpose and
    this login (none for a new account). A code never carries over to anything else."""
    return cast(
        EmailChallenge | None,
        await session.scalar(
            select(EmailChallenge)
            .where(
                *scope,
                EmailChallenge.purpose == purpose.value,
                EmailChallenge.email == email,
                EmailChallenge.user_id == user_id,
                EmailChallenge.expires_at > _now(),
            )
            .order_by(EmailChallenge.created_at.desc())
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        ),
    )


def _except(ch: EmailChallenge | None) -> _Scope:
    return () if ch is None else (EmailChallenge.id != ch.id,)


async def issue_challenge(
    session: AsyncSession,
    *,
    purpose: ChallengePurpose,
    email: str,
    user_id: uuid.UUID | None = None,
    reservation: MailReservation | None = None,
    payload: dict[str, Any] | None = None,
    invite_id: uuid.UUID | None = None,
) -> IssuedChallenge:
    """Create a challenge, deleting the unconsumed one it supersedes (at most one per signup
    address, and one change-or-verify per user). A live one for the same purpose, inbox and
    login is re-armed instead: it takes this start's payload, and the code already in that inbox
    keeps working until the new one is delivered. The code only proves the inbox; the payload
    decides whose credentials finish. Invitation purposes expire and clear
    superseded proofs per invitation ID, across both invitation purposes; their caller reserves
    invitation mail before issuance and passes that reservation through delivery."""
    if reservation is None and purpose.value not in _INVITE_PURPOSES:
        reservation = await reserve_email(MailIntent("verification", email, str(uuid4()), user_id))
    if purpose.value in _INVITE_PURPOSES:
        if invite_id is None:
            raise ValueError("invite_id is required for invitation challenges")
        await _lock_scope(session, f"email-challenge:invite:{invite_id}")
        scope: _Scope = (
            EmailChallenge.purpose.in_(_INVITE_PURPOSES),
            EmailChallenge.payload["invite_id"].as_string() == str(invite_id),
            EmailChallenge.consumed_at.is_(None),
        )
        ch = await _lock_rearmable(session, scope, purpose, email, user_id)
        await session.execute(
            update(EmailChallenge)
            .where(*scope, *_except(ch))
            .values(expires_at=_now(), payload=None)
        )
        payload = {**(payload or {}), "invite_id": str(invite_id)}
    else:
        key = (
            f"email-challenge:signup:{email}"
            if purpose is ChallengePurpose.signup
            else f"email-challenge:user:{user_id}"
        )
        await _lock_scope(session, key)
        if purpose is ChallengePurpose.signup:
            scope = (
                EmailChallenge.purpose == purpose.value,
                EmailChallenge.email == email,
                EmailChallenge.consumed_at.is_(None),
            )
        else:
            scope = (
                EmailChallenge.user_id == user_id,
                EmailChallenge.purpose.in_(_USER_PURPOSES),
                EmailChallenge.consumed_at.is_(None),
            )
        ch = await _lock_rearmable(session, scope, purpose, email, user_id)
        await session.execute(delete(EmailChallenge).where(*scope, *_except(ch)))
    if ch is None:
        ch = EmailChallenge(id=uuid.uuid4(), purpose=purpose.value, email=email, user_id=user_id)
    ch.payload = payload
    ch.created_at = _now()
    issued = _arm(ch, reservation)
    session.add(ch)
    await session.flush()
    return issued


async def discard_user_challenges(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Delete a user's unconsumed change/verify challenges. Caller commits."""
    await session.execute(
        delete(EmailChallenge).where(
            EmailChallenge.user_id == user_id,
            EmailChallenge.purpose.in_(_USER_PURPOSES),
            EmailChallenge.consumed_at.is_(None),
        )
    )


def rotate_challenge(
    ch: EmailChallenge, reservation: MailReservation | None = None
) -> IssuedChallenge:
    """Resend: fresh code and link on the same row (payload kept). The old code and link stop
    working once the new mail is accepted; see ``_arm``."""
    return _arm(ch, reservation)


async def pending_signup(
    session: AsyncSession, email: str, *, lock: bool = True
) -> EmailChallenge | None:
    stmt = (
        select(EmailChallenge)
        .where(
            EmailChallenge.purpose == ChallengePurpose.signup.value,
            EmailChallenge.email == email,
            EmailChallenge.consumed_at.is_(None),
        )
        .order_by(EmailChallenge.created_at.desc())
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalars().first()


async def pending_for_user(session: AsyncSession, user_id: uuid.UUID) -> EmailChallenge | None:
    stmt = (
        select(EmailChallenge)
        .where(
            EmailChallenge.user_id == user_id,
            EmailChallenge.purpose.in_(_USER_PURPOSES),
            EmailChallenge.consumed_at.is_(None),
        )
        .order_by(EmailChallenge.created_at.desc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalars().first()


def _count_miss(ch: EmailChallenge) -> None:
    ch.attempts += 1
    if ch.attempts >= MAX_CODE_ATTEMPTS:
        ch.expires_at = _now()


def code_matches(ch: EmailChallenge, raw_code: str) -> bool:
    """The current code, or the previous one while it still stands. Not a liveness check."""
    presented = code_hmac(ch.id, normalize_code(raw_code))
    return hmac.compare_digest(ch.code_hmac, presented) or (
        ch.previous_code_hmac is not None
        and _previous_live(ch)
        and hmac.compare_digest(ch.previous_code_hmac, presented)
    )


def link_matches(ch: EmailChallenge, link_hash: str) -> bool:
    """``code_matches`` for a mailed link's hash."""
    return hmac.compare_digest(ch.link_hash, link_hash) or (
        ch.previous_link_hash is not None
        and _previous_live(ch)
        and hmac.compare_digest(ch.previous_link_hash, link_hash)
    )


def has_link(link_hash: str) -> ColumnElement[bool]:
    """Finds the row by either link; the caller still checks ``link_matches``."""
    return or_(
        EmailChallenge.link_hash == link_hash, EmailChallenge.previous_link_hash == link_hash
    )


def retiring_previous(
    issued: IssuedChallenge, send: Coroutine[Any, Any, MailResult]
) -> Coroutine[Any, Any, MailResult]:
    """Wrap the send so the previous code and link stop working once the relay has accepted the
    new ones. A failed or uncertain send changes nothing: the old code keeps its own expiry.
    Captures plain values now; the coroutine owns no ORM state."""
    ch = issued.challenge
    challenge_id, new_code, carried = ch.id, ch.code_hmac, ch.attempts
    new_expiry = ch.expires_at
    replaces = ch.previous_code_hmac is not None

    async def deliver() -> MailResult:
        result = await send
        if result == "sent" and replaces:
            async with appdb.SessionLocal() as session:
                await session.execute(
                    update(EmailChallenge)
                    .where(EmailChallenge.id == challenge_id, EmailChallenge.code_hmac == new_code)
                    .values(
                        previous_code_hmac=None,
                        previous_link_hash=None,
                        previous_expires_at=None,
                        # Drop only the misses that came before this code existed.
                        attempts=EmailChallenge.attempts - carried,
                        # Those misses may have burned the row while the mail was in flight.
                        expires_at=case(
                            (
                                and_(
                                    EmailChallenge.attempts >= MAX_CODE_ATTEMPTS,
                                    EmailChallenge.attempts - carried < MAX_CODE_ATTEMPTS,
                                ),
                                new_expiry,
                            ),
                            else_=EmailChallenge.expires_at,
                        ),
                    )
                )
                await session.commit()
        return result

    return deliver()


def check_code(ch: EmailChallenge, raw_code: str) -> bool:
    """True when `raw_code` matches a LIVE challenge. A miss counts toward MAX_CODE_ATTEMPTS
    and the last allowed miss expires the challenge (resend revives it). Caller commits
    either way, so the attempt count survives the refusal."""
    if not is_live(ch):
        return False
    if code_matches(ch, raw_code):
        return True
    _count_miss(ch)
    return False


def apply_signup_password_result(ch: EmailChallenge, verified: bool) -> bool:
    """Apply a captured password proof only to the refreshed, still-live challenge."""
    if not is_live(ch):
        return False
    if verified:
        return True
    _count_miss(ch)
    return False


async def check_signup_password(ch: EmailChallenge, password: str) -> bool:
    if not is_live(ch):
        return False
    payload = cast(dict[str, Any], ch.payload)
    verified = await verify_password_async(password, payload["password_hash"])
    return apply_signup_password_result(ch, verified)


async def challenge_for_link(
    session: AsyncSession, raw_token: str, *, lock: bool = True
) -> EmailChallenge | None:
    return await challenge_for_link_hash(session, hash_token(raw_token), lock=lock)


async def challenge_for_link_hash(
    session: AsyncSession, link_hash: str, *, lock: bool = True
) -> EmailChallenge | None:
    """The live challenge this link hash opens. A resend rotates the hash, so a capability
    handle opened before it stops naming the challenge once the new mail is accepted."""
    stmt = (
        select(EmailChallenge).where(has_link(link_hash)).execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    ch = (await session.execute(stmt)).scalars().first()
    return ch if ch is not None and is_live(ch) and link_matches(ch, link_hash) else None


def consume(ch: EmailChallenge) -> None:
    ch.consumed_at = _now()
    ch.payload = None


async def pending_email_for(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    stmt = (
        select(EmailChallenge)
        .where(
            EmailChallenge.user_id == user_id,
            EmailChallenge.purpose == ChallengePurpose.change.value,
            EmailChallenge.consumed_at.is_(None),
        )
        .order_by(EmailChallenge.created_at.desc())
    )
    ch = (await session.execute(stmt)).scalars().first()
    return ch.email if ch is not None and is_resendable(ch) else None


_PURPOSE_LINE = {
    ChallengePurpose.signup.value: "finish creating your DossierMD account",
    ChallengePurpose.change.value: "confirm your new DossierMD sign-in email",
    ChallengePurpose.verify.value: "verify your DossierMD email address",
    ChallengePurpose.invite.value: "confirm your DossierMD invitation",
    ChallengePurpose.invite_graduate.value: (
        "confirm your invitation to create your own DossierMD account"
    ),
}


def is_opaque_signup(ch: EmailChallenge) -> bool:
    """A password-never-sent sign-up (``/auth/opaque/register/start``): the server holds no
    password to ask for, and only the browser or app that started it can finish it."""
    return ch.purpose == ChallengePurpose.signup.value and "opaque_ceremony" in (ch.payload or {})


def spawn_code_mail(issued: IssuedChallenge) -> None:
    ch = issued.challenge
    password_line = (
        "If you use the link, you'll be asked for the password you chose when you signed up.\n"
        if ch.purpose == ChallengePurpose.signup.value
        else ""
    )
    text = (
        f"Enter this code to {_PURPOSE_LINE[ch.purpose]}: {issued.code}\n\nOr open this "
        f"link:\n{verify_email_link(issued.link_token)}\n{password_line}\n"
        "The code and link "
        f"expire in 30 minutes. If this wasn't you, you can ignore this email."
    )
    if is_opaque_signup(ch):
        # The mailed link asks for a sign-up password this flow never sent, so it could not
        # finish the account: the code alone, entered where the sign-up began.
        text = (
            f"Enter this code to {_PURPOSE_LINE[ch.purpose]}: {issued.code}\n\n"
            "Enter it in the browser or app where you started signing up.\n\n"
            "The code expires in 30 minutes. If this wasn't you, you can ignore this email."
        )
    spawn_email(
        retiring_previous(
            issued,
            send_email(
                issued.reservation.intent
                if issued.reservation
                else MailIntent("verification", ch.email, ch.link_hash, ch.user_id),
                reservation=issued.reservation,
                subject=f"Your DossierMD code: {issued.code}",
                text=text,
            ),
        ),
        label="verification",
    )


def spawn_already_registered_mail(to: str, *, reservation: MailReservation | None = None) -> None:
    base = web_base_url()
    spawn_email(
        send_email(
            reservation.intent if reservation else MailIntent("verification", to, str(uuid4())),
            reservation=reservation,
            subject="You already have a DossierMD account",
            text=(
                f"Someone — probably you — tried to create a DossierMD account with this address. "
                f"You already have one.\n\nSign in: {base}/login\nForgot your password? {base}"
                f"/forgot\n\nIf this wasn't you, you can ignore this email."
            ),
        ),
        label="verification",
    )


def spawn_change_target_taken_mail(to: str, *, reservation: MailReservation | None = None) -> None:
    spawn_email(
        send_email(
            reservation.intent if reservation else MailIntent("verification", to, str(uuid4())),
            reservation=reservation,
            subject="DossierMD sign-in email request",
            text=(
                "Someone asked to move a different DossierMD account to this address. This address "
                "already has an account, so nothing was changed.\n\nIf this wasn't you, you can "
                "ignore this email."
            ),
        ),
        label="verification",
    )


async def prune_email_challenges(session: AsyncSession, *, now: dt.datetime | None = None) -> int:
    """Delete consumed rows and rows dead for over a day. Caller commits."""
    cutoff = (now or _now()) - RESEND_WINDOW
    result = await session.execute(
        delete(EmailChallenge).where(
            or_(EmailChallenge.consumed_at.is_not(None), EmailChallenge.expires_at < cutoff)
        )
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)
