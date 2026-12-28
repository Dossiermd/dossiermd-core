"""The authority behind each mailed password-reset link, and the mail itself.

``/auth/request-reset`` stores a hash-indexed ``PasswordResetAuthority`` for each mailed link.
The OPAQUE reset (``app.api.opaque_auth``) looks it up by the token's hash, rechecks every
binding against the current account and consumes the row under the account lock. A
``ResetCapabilityReference`` never reconstructs the token.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.user import User
from app.security.tokens import create_token, decode_token
from app.services import auth_links
from app.services.api_key import lock_credential_user
from app.services.email import MailReservation, reset_link, send_email
from app.services.password_reset_hold import (
    email_fingerprint,
    password_fingerprint,
)
from app.services.ratelimit import auth_store_transaction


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


def reset_token_hash(token: str) -> str:
    """The index a reset link is stored under: the full SHA-256 of the raw token."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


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
    consumption. Unknown hashes allocate nothing."""
    if not _hex64(token_hash):
        return None
    return await _live_reference(
        session, PasswordResetAuthority.token_hash == token_hash, datetime.now(UTC)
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
        # The link's authority is this hash-indexed row, minted from the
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
