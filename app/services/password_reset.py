"""One locked, single-use password-reset transaction that issues no session.

Enforce only. ``/auth/request-reset`` stores a hash-indexed ``PasswordResetAuthority`` for
each mailed link. Two adapters consume it through the same production function,
``confirm_reset_reference``:

* the direct ``/auth/reset-password`` route, after it decodes the strict JWT, looks the
  row up by the token's SHA-256 and compares every claim with the stored reference;
* the capability handle, which carries only a ``ResetCapabilityReference`` and
  never reconstructs the token.

Order: global admission (once per HTTP action) → read-only reference check → password
screening and KDF → end the read transaction → account → devices → sessions → refresh
credentials → legacy exchanges → reset row → PATs → passkeys (each table in ascending id
order) → recheck every binding against the freshly locked account → apply → one commit.
No SQL authority lock spans Redis, KDF or SMTP, and no context lock is taken: an anonymous
reset neither uses nor replaces a browser context. A refusal under the lock rolls back
everything and only then renders 400 ``reset_invalid``.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.family import Membership
from app.models.mcp_connector import McpGrant, McpToken
from app.models.passkey import WebauthnCredential
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.security.passwords import hash_password_async
from app.security.tokens import create_token, decode_token
from app.services import auth_links
from app.services import ratelimit as admission
from app.services import sessions as core
from app.services.api_key import lock_credential_user
from app.services.email import MailReservation, reset_link, send_email
from app.services.password_reset_hold import (
    HeldReset,
    apply_reset_locked,
    email_fingerprint,
    needs_reset_hold,
    notify_hold_placed,
    password_fingerprint,
    place_hold_locked,
)
from app.services.password_screening import check_new_password, screen_new_password
from app.services.ratelimit import auth_store_transaction, client_identity, network_guess_admit
from app.services.secops import SignalKind, emit

# TWIN copy: web/src/lib/authMessages.ts RESET_INVALID ↔ Android ui/AuthMessages.kt ↔
# iOS UI/AuthMessages.swift, pinned by tests/fixtures/auth_messages_v1.json.
RESET_INVALID = "This reset link is no longer valid. Request a new one."

_RECEIPT = "_dossiermd_reset_admission"
_ADMITTED = object()


class ResetInvalid(Exception):
    """The reset authority is gone or changed; nothing was or may be applied."""


@dataclass(frozen=True)
class ResetCapabilityReference:
    """The live authority of one mailed reset link. Redacted: no token, address,
    password, request or ciphertext; the hash and fingerprints never print."""

    reference_id: UUID
    user_id: UUID
    token_hash: str = field(repr=False)
    token_version: int = field(repr=False)
    email_fingerprint: str = field(repr=False)
    password_fingerprint: str = field(repr=False)
    jti: str = field(repr=False)
    issuer: str = field(repr=False)
    audience: str = field(repr=False)
    deployment_epoch: UUID = field(repr=False)
    issued_at: datetime = field(repr=False)
    expires_at: datetime = field(repr=False)


@dataclass(frozen=True)
class PreparedReset:
    reference: ResetCapabilityReference
    password_hash: str = field(repr=False)


def reset_token_hash(token: str) -> str:
    """The index a reset link is stored under: the full SHA-256 of the raw token."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def reset_invalid() -> HTTPException:
    return HTTPException(
        status.HTTP_400_BAD_REQUEST, {"code": "reset_invalid", "message": RESET_INVALID}
    )


def _enforced() -> bool:
    return get_settings().session_mode == "enforce"


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _hex64(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def _reference(row: PasswordResetAuthority) -> ResetCapabilityReference:
    return ResetCapabilityReference(
        reference_id=row.id,
        user_id=row.user_id,
        token_hash=row.token_hash,
        token_version=row.token_version,
        email_fingerprint=row.email_fingerprint,
        password_fingerprint=row.password_fingerprint,
        jti=row.jti,
        issuer=row.issuer,
        audience=row.audience,
        deployment_epoch=row.deployment_epoch,
        issued_at=_utc(row.issued_at),
        expires_at=_utc(row.expires_at),
    )


def _namespace_current(reference: ResetCapabilityReference) -> bool:
    settings = get_settings()
    return (
        reference.issuer == settings.auth_user_issuer
        and reference.audience == settings.auth_user_audience
        and reference.deployment_epoch == settings.auth_deployment_epoch
    )


def _claims(reference: ResetCapabilityReference) -> dict[str, Any]:
    return {
        "tv": reference.token_version,
        "exp": int(reference.expires_at.timestamp()),
        "em": reference.email_fingerprint,
        "pwf": reference.password_fingerprint,
        "jti": reference.jti,
    }


def _reset_claims_match(payload: dict[str, Any], user: User, now: datetime) -> bool:
    version, expiry = payload.get("tv"), payload.get("exp")
    email, fingerprint, operation = payload.get("em"), payload.get("pwf"), payload.get("jti")
    if type(version) is not int or version != user.token_version:
        return False
    if type(expiry) not in (int, float) or (
        isinstance(expiry, float) and not math.isfinite(expiry)
    ):
        return False
    if not all(isinstance(value, str) and value for value in (email, fingerprint, operation)):
        return False
    current_email = hashlib.sha256(user.email.strip().lower().encode()).hexdigest()
    current_password = password_fingerprint(user)
    return (
        cast(float, expiry) > now.timestamp()
        and email == current_email
        and fingerprint == current_password
    )


def _live(reference: ResetCapabilityReference, user: User | None, now: datetime) -> bool:
    return (
        user is not None
        and user.id == reference.user_id
        and user.is_active
        and not user.is_demo
        and _namespace_current(reference)
        and _reset_claims_match(_claims(reference), user, now)
    )


async def _live_reference(
    session: AsyncSession, condition: Any, now: datetime
) -> ResetCapabilityReference | None:
    found = (
        await session.execute(
            select(PasswordResetAuthority, User)
            .join(User, User.id == PasswordResetAuthority.user_id)
            .where(condition, PasswordResetAuthority.consumed_at.is_(None))
            .execution_options(populate_existing=True)
        )
    ).first()
    if found is None:
        return None
    row, user = found
    reference = _reference(row)
    if not now < reference.expires_at or not _live(reference, user, now):
        return None
    return reference


async def lookup_reset_authority(
    session: AsyncSession, *, token_hash: str
) -> ResetCapabilityReference | None:
    """One unique-hash lookup joined to the current account; no lock, KDF, write or
    consumption. Unknown hashes allocate nothing. Enforce only."""
    if not _enforced() or not _hex64(token_hash):
        return None
    return await _live_reference(
        session, PasswordResetAuthority.token_hash == token_hash, datetime.now(UTC)
    )


async def resolve_reset_reference(
    session: AsyncSession, *, reference_id: UUID
) -> ResetCapabilityReference | None:
    """The same live checks by primary key. A caller holding an earlier reference must
    compare the whole record (hash and every binding), not just the id."""
    if not _enforced() or not isinstance(reference_id, UUID):
        return None
    return await _live_reference(
        session, PasswordResetAuthority.id == reference_id, datetime.now(UTC)
    )


async def record_reset_authority(
    session: AsyncSession, *, user: User, token: str, claims: dict[str, Any]
) -> PasswordResetAuthority:
    """Insert the hash-indexed authority for a link just minted from ``user``'s one
    account read. The caller holds the account lock and commits; flush only."""
    settings = get_settings()
    row = PasswordResetAuthority(
        token_hash=reset_token_hash(token),
        user_id=user.id,
        token_version=claims["tv"],
        email_fingerprint=claims["em"],
        password_fingerprint=claims["pwf"],
        jti=claims["jti"],
        issuer=settings.auth_user_issuer,
        audience=settings.auth_user_audience,
        deployment_epoch=settings.auth_deployment_epoch,
        issued_at=datetime.fromtimestamp(claims["iat"], UTC),
        expires_at=datetime.fromtimestamp(claims["exp"], UTC),
    )
    session.add(row)
    await session.flush()
    return row


def claims_match_reference(payload: dict[str, Any], reference: ResetCapabilityReference) -> bool:
    """The direct link's decoded claims equal the stored reference exactly."""
    return (
        payload.get("sub") == str(reference.user_id)
        and payload.get("tv") == reference.token_version
        and type(payload.get("tv")) is int
        and payload.get("em") == reference.email_fingerprint
        and payload.get("pwf") == reference.password_fingerprint
        and payload.get("jti") == reference.jti
        and payload.get("iss") == reference.issuer
        and payload.get("aud") == reference.audience
        and payload.get("av") == str(reference.deployment_epoch)
        and payload.get("iat") == int(reference.issued_at.timestamp())
        and payload.get("exp") == int(reference.expires_at.timestamp())
    )


async def admit_reset_request(redis: Any, request: Request) -> None:
    """The fixed global pre-work gate, spent once per HTTP action. The receipt lives on
    this request's own state and is set only after real admission; no header, body or
    flag can supply it. Not a second limiter."""
    if getattr(request.state, _RECEIPT, None) is _ADMITTED:
        return
    async with auth_store_transaction():
        await admission._admit_global(redis)
    setattr(request.state, _RECEIPT, _ADMITTED)


async def reject_reset_proof(redis: Any, request: Request) -> NoReturn:
    """A missing, expired or changed proof spends ordinary guessing admission, then 400."""
    await network_guess_admit(redis, purpose="reset_password", identity=client_identity(request))
    raise reset_invalid()


async def prepare_reset_confirmation(
    session: AsyncSession,
    redis: Any,
    request: Request,
    *,
    reference: ResetCapabilityReference,
    new_password: str,
) -> PreparedReset:
    """Admission, a lock-free recheck, then screening and KDF. No write, no consumption.
    A live proof skips the ordinary guessing bucket; never the global or work bounds."""
    if get_settings().tno_mode == "enforce":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses zero-knowledge OPAQUE authentication.",
            },
        )
    await admit_reset_request(redis, request)
    current = await resolve_reset_reference(session, reference_id=reference.reference_id)
    if current is None or current != reference:
        await reject_reset_proof(redis, request)
    user = await session.get(User, reference.user_id)
    if user is None:
        await reject_reset_proof(redis, request)
    if user.opaque_record is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses zero-knowledge OPAQUE authentication.",
            },
        )
    await screen_new_password(
        new_password, email=user.email, display_name=user.display_name, field="new_password"
    )
    return PreparedReset(reference, await hash_password_async(new_password))


async def consume_reset_reference_locked(
    session: AsyncSession,
    *,
    user: User,
    locked_sessions: core.LockedUserSessions,
    prepared: PreparedReset,
    now: datetime,
) -> HeldReset | None:
    """The account and its session state are locked. Lock the reset row, then the PATs,
    then the passkeys; recheck every binding against the fresh account before any write;
    apply the password, inbox proof, one-bump session cut, PAT revocation, passkey removal,
    audit and consumption together. Flush only. ``ResetInvalid`` changes nothing.

    An inbox-only proof (a passkey and no TOTP) spends the link and only places the hold,
    which is returned. With TOTP, password + TOTP still gates sign-in, so removing every
    passkey at once stays safe."""
    reference = prepared.reference
    if locked_sessions.user_id != user.id or reference.user_id != user.id:
        raise ResetInvalid
    if get_settings().tno_mode == "enforce" or user.opaque_record is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses zero-knowledge OPAQUE authentication.",
            },
        )
    with session.no_autoflush:
        row = (
            await session.execute(
                select(PasswordResetAuthority)
                .where(PasswordResetAuthority.id == reference.reference_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        # PATs, then the AI-assistant grants and their tokens (the PAT rule;
        # revoke_all_for_user sweeps them in this order), then passkeys.
        for model in (PersonalAccessToken, McpGrant):
            await session.execute(
                select(model.id)
                .where(model.user_id == user.id)
                .order_by(model.id)
                .with_for_update()
            )
        await session.execute(
            select(McpToken.id)
            .where(McpToken.grant_id.in_(select(McpGrant.id).where(McpGrant.user_id == user.id)))
            .order_by(McpToken.id)
            .with_for_update()
        )
        await session.execute(
            select(WebauthnCredential.id)
            .where(WebauthnCredential.user_id == user.id)
            .order_by(WebauthnCredential.id)
            .with_for_update()
        )
    if (
        row is None
        or row.consumed_at is not None
        or _reference(row) != reference
        or not now < reference.expires_at
        or not _live(reference, user, now)
    ):
        raise ResetInvalid
    held = None
    if await needs_reset_hold(session, user):
        held = await place_hold_locked(session, user, password_hash=prepared.password_hash, now=now)
    else:
        await apply_reset_locked(
            session, user, password_hash=prepared.password_hash, now=now, locked=locked_sessions
        )
    row.consumed_at = now
    await session.flush()
    return held


async def confirm_reset_reference(
    session: AsyncSession,
    redis: Any,
    request: Request,
    *,
    reference: ResetCapabilityReference,
    new_password: str,
) -> HeldReset | None:
    """The capability path's exact orchestration and the direct route's final step: preflight, end
    the read transaction, lock, consume, commit once. Issues no session, token, device or
    cookie. Stale authority rolls back first and only then raises 400 ``reset_invalid``.
    A held reset comes back for the caller's 202; everything else applied at once."""
    if session.new or session.dirty or session.deleted:
        raise RuntimeError("reset confirmation needs a clean caller session")
    prepared = await prepare_reset_confirmation(
        session, redis, request, reference=reference, new_password=new_password
    )
    await session.rollback()
    now = datetime.now(UTC)
    try:
        try:
            user = await lock_credential_user(session, reference.user_id)
        except HTTPException:
            raise ResetInvalid from None
        prior_epoch = auth_links.auth_credential_epoch(user)
        was_unverified = user.email_verified_at is None
        email = user.email
        locked = await core.lock_user_session_state_locked(session, user=user)
        # The fresh locked address/name may differ from the preflight read (422, no change).
        check_new_password(
            new_password, email=user.email, display_name=user.display_name, field="new_password"
        )
        held = await consume_reset_reference_locked(
            session, user=user, locked_sessions=locked, prepared=prepared, now=now
        )
        await session.commit()
    except ResetInvalid:
        await session.rollback()
        raise reset_invalid() from None
    except BaseException:
        await session.rollback()
        raise
    if held is not None:
        await notify_hold_placed(session, redis, user_id=reference.user_id, held=held)
        return held
    # A held reset completes when the worker releases it (password_reset_hold._release_one).
    emit(SignalKind.RESET_COMPLETED, request=request, user_id=reference.user_id)
    await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=prior_epoch)
    if was_unverified:
        family_ids = list(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == reference.user_id)
            )
        )
        for family_id in family_ids:
            await publish_change(redis, family_id, "memberships")
        await publish_user_change(redis, reference.user_id, "profile")
    return None


async def deliver_reset_mail(
    redis: Any, *, user_id: UUID, epoch: str, reservation: MailReservation
) -> None:
    """The one reset-link issuer, spawned after the request or rescue that asked for it.

    Account-specific Redis and row-lock work must not delay a uniform response, so this owns
    a fresh session, never the caller's closing one. ``epoch`` is the account's credential
    epoch as the caller saw it; any later change voids the mail."""
    from app.db import SessionLocal

    async with SessionLocal() as mail_session:
        user = await mail_session.get(User, user_id)
        if (
            user is None
            or not user.is_active
            or user.is_demo
            or auth_links.auth_credential_epoch(user) != epoch
        ):
            return
        token = create_token(
            str(user.id),
            "reset",
            token_version=user.token_version,
            jti=uuid4().hex,
            mail_ref=True,
            pwf=password_fingerprint(user),
            em=email_fingerprint(user.email),
        )
        async with auth_store_transaction():
            reference = await auth_links.record_reset_mail(
                redis,
                user=user,
                token=token,
                auth_expires_at=int(decode_token(token, expected_type="reset")["exp"]),
            )
        if reference is None:
            return
        # No Redis call while the credential fence is held.
        try:
            user = await lock_credential_user(mail_session, user_id)
        except HTTPException as exc:
            if exc.status_code == 401:
                return
            raise
        if not user.is_active or user.is_demo or auth_links.auth_credential_epoch(user) != epoch:
            return
        if _enforced():
            # Enforce: the link's authority is this hash-indexed row, minted from the
            # same account read and inserted under the account lock before any mail.
            await record_reset_authority(
                mail_session,
                user=user,
                token=token,
                claims=decode_token(token, expected_type="reset"),
            )
        await mail_session.commit()
    await send_email(
        reservation.intent,
        reservation=reservation,
        subject="Reset your DossierMD password",
        text=(
            "We received a request to reset your DossierMD password.\n\nOpen this link to "
            f"choose a new one (valid for 30 minutes):\n{reset_link(token)}\n\n"
            "If you didn't request this, you can ignore this email — "
            "your password stays the same."
        ),
    )
