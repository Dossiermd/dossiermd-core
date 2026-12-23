"""Operator WebAuthn ceremonies with mandatory user verification.

Operator credentials, challenges and enrollment capabilities live in their own tables
(``app/models/admin_security.py``) and use the trusted console RP/origin passed in by
the caller (``ceremony_config``: trusted installation configuration), never request headers
and never the patient passkey service or its rows.

Password KDF and WebAuthn signature checks run OUTSIDE locks and only produce immutable
proofs; authority is granted by the finalizers, which recheck everything under
context -> operator -> challenge -> capability/credential locks. ``complete_operator_signin``
is the ONLY operator session issuer.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, cast, get_args
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, or_, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.audit.log import record_audit
from app.config import get_settings
from app.extensions import extension_step_up_purposes
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.auth_session import AuthSession, BrowserAuthContext
from app.schemas.admin_auth import AdminChallengeOut
from app.security.browser_transport import session_error
from app.security.passwords import verify_password_async
from app.services import sessions as core
from app.services.admin_sessions import (
    lock_operator,
    record_operator_notice_locked,
    revoke_operator_sessions_locked,
    validate_operator_assurance_locked,
)

CAPABILITY_SECONDS = 600
# How long a phone signs in with its key alone after its last password proof (ADR-0084).
PHONE_PASSWORD_AGE = timedelta(days=30)
PHONE_PASSWORD_REQUIRED = "operator_password_required"  # noqa: S105 - refusal code
CHALLENGE_SECONDS = 300
MAX_FAILED_ATTEMPTS = 5
CREDENTIAL_LIMIT = 32 * 1024
FIELD_LIMIT = 16 * 1024
# admin_webauthn_credentials.credential_id is VARCHAR(512) holding the canonical base64url ID.
CREDENTIAL_ID_LIMIT = 512
PRUNE_AFTER = timedelta(hours=24)
RP_NAME = "DossierMD operator console"

_CAPABILITY_PREFIX = b"dossiermd/operator-enrollment/v1\0"
_FINGERPRINT_PREFIX = b"dossiermd/operator-password/v1\0"
_BINARY_FIELDS = frozenset(
    {
        "id",
        "rawId",
        "clientDataJSON",
        "authenticatorData",
        "signature",
        "userHandle",
        "attestationObject",
    }
)
_BASE64URL = re.compile(r"[A-Za-z0-9_-]*")
_DEFAULT_PORTS = {"https": 443, "http": 80}
# Same shape as the console login's placeholder: an unknown email still pays one KDF.
_PLACEHOLDER_HASH = "$argon2id$v=19$m=65536,t=3,p=4$" + "A" * 22 + "$" + "A" * 43

CeremonyPurpose = Literal[
    "signin", "enrollment", "step_up", "passkey_add", "phone_add", "phone_signin"
]
_REGISTRATIONS = frozenset({"enrollment", "passkey_add", "phone_add"})
_Transient = (
    type[AdminWebauthnChallenge] | type[AdminEnrollmentCapability] | type[AdminStepUpReceipt]
)


def hash_enrollment_capability(raw: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(_CAPABILITY_PREFIX + raw.encode()).hexdigest()


def _fingerprint(password_hash: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(_FINGERPRINT_PREFIX + password_hash.encode()).hexdigest()


def _invalid() -> HTTPException:
    return session_error(400, "operator_factor_invalid")


@dataclass(frozen=True)
class VerifiedOperatorPassword:
    """Captured before the KDF; holds no password or hash."""

    admin_id: UUID
    token_version: int
    fingerprint: str = field(repr=False)


@dataclass(frozen=True)
class VerifiedOperatorFactor:
    """A verified UV ceremony. Grants nothing until a locked finalizer rechecks it."""

    admin_id: UUID
    challenge_id: UUID
    context_id: UUID
    context_epoch: int
    token_version: int
    purpose: CeremonyPurpose
    verified_at: datetime
    source_sign_count: int
    resulting_sign_count: int
    credential_row_id: UUID | None = None
    # A phone's key answered it, not a passkey.
    by_phone: bool = False
    capability_id: UUID | None = None
    credential_id: str | None = field(default=None, repr=False)
    public_key: bytes = field(default=b"", repr=False)


def _check_ceremony_config(rp_id: str, origin: str) -> None:
    """Trusted configuration only: exact host RP, canonical origin, HTTPS or loopback HTTP."""
    parts = urlsplit(origin)
    host = parts.hostname
    try:
        port = parts.port
    except ValueError:  # non-numeric or outside 0-65535
        raise ValueError("operator ceremony configuration is invalid") from None
    # The browser's own origin serialization, which clientDataJSON carries: lowercase scheme
    # and host, no userinfo, path, query or fragment, and no explicit default port.
    canonical = f"{parts.scheme}://{host}" + ("" if port is None else f":{port}")
    if (
        not rp_id
        or host != rp_id
        or origin != canonical
        or port in (0, _DEFAULT_PORTS.get(parts.scheme, 0))
        or not (parts.scheme == "https" or (parts.scheme == "http" and host == "localhost"))
    ):
        raise ValueError("operator ceremony configuration is invalid")


def ceremony_config() -> tuple[str, str]:
    """The operator RP ID and origin from trusted installation configuration.

    ``Settings.operator_console()`` derives both from the configured console origin and
    refuses anything untrusted; an unusable configuration is a fixed, retryable 503 before
    any account lookup, KDF or ceremony work. Never derived from Host/Origin headers.
    """
    try:
        console = get_settings().operator_console()
        _check_ceremony_config(console.rp_id, console.origin)
    except ValueError:
        raise session_error(503, "operator_signin_unavailable", 5) from None
    return console.rp_id, console.origin


def _bounded_credential(credential: object) -> dict[str, Any]:
    """Bound the JSON object and every binary field before any verifier allocation."""
    if not isinstance(credential, dict):
        raise _invalid()
    try:
        size = len(json.dumps(credential, separators=(",", ":")).encode())
    except (TypeError, ValueError, RecursionError):
        raise _invalid() from None
    if size > CREDENTIAL_LIMIT:
        raise _invalid()
    members = 0

    def walk(node: object, depth: int) -> None:
        nonlocal members
        if depth > 8:
            raise _invalid()
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        members += len(node)
        if members > 64:
            raise _invalid()
        for key, value in node.items():
            if key in _BINARY_FIELDS and not (key == "userHandle" and value is None):
                if (
                    not isinstance(value, str)
                    or len(value) > 21846
                    or _BASE64URL.fullmatch(value) is None
                    or len(value) % 4 == 1
                ):
                    raise _invalid()
                decoded = base64url_to_bytes(value)
                if len(decoded) > FIELD_LIMIT or bytes_to_base64url(decoded) != value:
                    raise _invalid()
            walk(value, depth + 1)

    walk(credential, 0)
    # ``id`` is canonical base64url here, so its length is the stored column's length: a
    # longer one can name no stored factor and could never be inserted.
    presented = credential.get("id")
    if isinstance(presented, str) and len(presented) > CREDENTIAL_ID_LIMIT:
        raise _invalid()
    return credential


def _signin_context_refusal(context: BrowserAuthContext) -> HTTPException | None:
    """Sign-in ends in ``core.create_session``, which accepts only a reserved context, so
    refuse any other state up front with its codes. Enrollment creates no session and
    accepts any live state: its freshness is the context epoch captured in the challenge and
    rechecked under the context lock at completion, plus the one-use CLI capability."""
    if context.state == "active":
        return session_error(409, "signin_already_completed")
    if context.state != "reserved":
        return session_error(409, "auth_context_superseded")
    return None


async def _lock_context(
    session: AsyncSession, binding: core.BrowserBinding, now: datetime, *, signin: bool
) -> BrowserAuthContext:
    try:
        row = await core._lock_browser(session, binding, "admin", completion=True)
    except core._Refused as refused:
        raise session_error(refused.failure.status, refused.failure.code) from None
    if row is None or core._utc(row.expires_at) <= now:
        raise session_error(409, "auth_context_superseded")
    if signin and (refusal := _signin_context_refusal(row)) is not None:
        raise refusal
    return row


async def _lock_capability(
    session: AsyncSession, *, admin: AdminUser, raw: str | None, kind: str, now: datetime
) -> AdminEnrollmentCapability:
    if not isinstance(raw, str) or core._decode_random(raw) is None:
        raise _invalid()
    row = (
        await session.execute(
            select(AdminEnrollmentCapability)
            .where(AdminEnrollmentCapability.secret_hash == hash_enrollment_capability(raw))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or row.kind != kind or not _capability_live(row, admin=admin, now=now):
        raise _invalid()
    return row


def _capability_live(
    row: AdminEnrollmentCapability, *, admin: AdminUser | None, now: datetime
) -> bool:
    return (
        (admin is None or row.admin_user_id == admin.id)
        and row.consumed_at is None
        and row.revoked_at is None
        and core._utc(row.expires_at) > now
        and (admin is None or row.token_version == admin.token_version)
        and row.deployment_epoch == get_settings().auth_deployment_epoch
    )


async def prove_operator_password(
    session: AsyncSession, *, email: str, password: str
) -> VerifiedOperatorPassword | None:
    """Unlocked capture, then the KDF with no transaction open; ``None`` on any refusal."""
    core._require_clean(session)
    admin = (
        await session.execute(select(AdminUser).where(AdminUser.email == email.strip().lower()))
    ).scalar_one_or_none()
    stored = admin.password_hash if admin is not None else _PLACEHOLDER_HASH
    captured = (
        VerifiedOperatorPassword(admin.id, admin.token_version, _fingerprint(admin.password_hash))
        if admin is not None and admin.is_active
        else None
    )
    await session.rollback()
    verified = await verify_password_async(password, stored)
    return captured if verified else None


def _proves(proof: VerifiedOperatorPassword, admin: AdminUser) -> bool:
    """A password proof against the locked row's current password and version."""
    return (
        proof.admin_id == admin.id
        and proof.token_version == admin.token_version
        and proof.fingerprint == _fingerprint(admin.password_hash)
    )


def phone_password_recent(
    credential: AdminWebauthnCredential, admin: AdminUser, now: datetime
) -> bool:
    """The phone's last password proof is recent and names the current password."""
    return (
        credential.password_proved_at is not None
        and core._utc(credential.password_proved_at) + PHONE_PASSWORD_AGE > now
        and credential.password_fingerprint == _fingerprint(admin.password_hash)
    )


async def prove_phone_password(
    session: AsyncSession, *, proof: VerifiedOperatorFactor, password: str, now: datetime
) -> VerifiedOperatorPassword:
    """The password that goes with a phone's signature. Run only after the signature verified,
    so nobody without the phone can guess here; a wrong one counts as a failed attempt."""
    email = await session.scalar(select(AdminUser.email).where(AdminUser.id == proof.admin_id))
    await session.rollback()
    proven = (
        await prove_operator_password(session, email=email, password=password)
        if email is not None
        else None
    )
    if proven is None or proven.admin_id != proof.admin_id:
        await _record_failure(session, proof.challenge_id, now)
        raise HTTPException(
            400,
            {
                "code": "current_password_invalid",
                "field": "password",
                "message": "The password is not right.",
            },
        )
    return proven


async def issue_enrollment_locked(session: AsyncSession, *, admin: AdminUser, now: datetime) -> str:
    """One-use CLI enrollment capability for a factorless, locked, active operator.

    Revokes the operator's earlier capabilities, challenges and sessions first. The raw
    value is returned once (``repr`` suppressed); only its digest is stored.
    """
    now = core._utc(now)
    has_factor = await session.scalar(
        select(AdminWebauthnCredential.id).where(AdminWebauthnCredential.admin_user_id == admin.id)
    )
    if not admin.is_active or has_factor is not None:
        raise ValueError("operator_enrollment_unavailable")
    await revoke_operator_sessions_locked(
        session, admin=admin, now=now, reason="enrollment_issued", bump_version=False
    )
    raw = core._SecretString(secrets.token_urlsafe(32))
    session.add(
        AdminEnrollmentCapability(
            admin_user_id=admin.id,
            secret_hash=hash_enrollment_capability(raw),
            token_version=admin.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            created_at=now,
            expires_at=now + timedelta(seconds=CAPABILITY_SECONDS),
        )
    )
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="operator-cli",
        action=AuditAction.admin_enrollment_issue,
        resource=str(admin.id),
    )
    await session.flush()
    return raw


async def _begin(
    session: AsyncSession,
    *,
    purpose: CeremonyPurpose,
    binding: core.BrowserBinding,
    password_proof: VerifiedOperatorPassword,
    capability: str | None,
    rp_id: str,
    origin: str,
    now: datetime,
    upgraded_hash: str | None = None,
) -> AdminChallengeOut:
    _check_ceremony_config(rp_id, origin)
    core._require_clean(session)
    now = core._utc(now)
    try:
        context = await _lock_context(session, binding, now, signin=purpose == "signin")
        admin = await lock_operator(session, password_proof.admin_id)
        if (
            admin is None
            or not admin.is_active
            or admin.token_version != password_proof.token_version
            or _fingerprint(admin.password_hash) != password_proof.fingerprint
        ):
            raise _invalid()
        if upgraded_hash is not None:
            # Same password, current KDF parameters (hashed before any lock). The challenge
            # captures the new fingerprint, so the finalizer's recheck stays exact.
            admin.password_hash = upgraded_hash
        credentials = list(
            (
                await session.scalars(
                    select(AdminWebauthnCredential).where(
                        AdminWebauthnCredential.admin_user_id == admin.id
                    )
                )
            ).all()
        )
        # A newer ceremony supersedes this operator's pending one for the same purpose.
        await session.execute(
            delete(AdminWebauthnChallenge).where(
                AdminWebauthnChallenge.admin_user_id == admin.id,
                AdminWebauthnChallenge.purpose == purpose,
                AdminWebauthnChallenge.consumed_at.is_(None),
            )
        )
        challenge = secrets.token_bytes(32)
        capability_id = None
        options: Any
        if purpose in ("enrollment", "phone_add"):
            # The first passkey of a factorless operator, or a phone beside a passkey.
            if bool(credentials) != (purpose == "phone_add"):
                raise _invalid()
            capability_id = (
                await _lock_capability(
                    session,
                    admin=admin,
                    raw=capability,
                    kind="phone" if purpose == "phone_add" else "enrollment",
                    now=now,
                )
            ).id
            options = generate_registration_options(
                rp_id=rp_id,
                rp_name=RP_NAME,
                user_id=admin.id.bytes,
                user_name=admin.email,
                user_display_name=admin.display_name,
                challenge=challenge,
                timeout=CHALLENGE_SECONDS * 1000,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.PREFERRED,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
            )
        else:
            credentials = [row for row in credentials if row.kind == "passkey"]
            if not credentials:
                raise _invalid()
            options = generate_authentication_options(
                rp_id=rp_id,
                challenge=challenge,
                timeout=CHALLENGE_SECONDS * 1000,
                allow_credentials=[
                    PublicKeyCredentialDescriptor(id=base64url_to_bytes(row.credential_id))
                    for row in credentials
                ],
                user_verification=UserVerificationRequirement.REQUIRED,
            )
        row = AdminWebauthnChallenge(
            id=uuid4(),
            admin_user_id=admin.id,
            purpose=purpose,
            challenge=challenge,
            token_version=admin.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            browser_context_id=context.id,
            context_epoch=context.epoch,
            rp_id=rp_id,
            origin=origin,
            password_fingerprint=_fingerprint(admin.password_hash),
            capability_id=capability_id,
            failed_attempts=0,
            created_at=now,
            expires_at=now + timedelta(seconds=CHALLENGE_SECONDS),
        )
        session.add(row)
        await session.commit()
        return AdminChallengeOut(
            challenge_id=row.id,
            options=json.loads(options_to_json(options)),
            expires_at=row.expires_at,
        )
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def begin_operator_enrollment(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    admin_id: UUID,
    capability: str,
    password_proof: VerifiedOperatorPassword,
    rp_id: str,
    origin: str,
    now: datetime,
) -> AdminChallengeOut:
    """Password proof plus a live CLI capability -> one registration challenge (commits)."""
    if password_proof.admin_id != admin_id:
        raise _invalid()
    return await _begin(
        session,
        purpose="enrollment",
        binding=binding,
        password_proof=password_proof,
        capability=capability,
        rp_id=rp_id,
        origin=origin,
        now=now,
    )


async def begin_operator_signin(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    password_proof: VerifiedOperatorPassword,
    rp_id: str,
    origin: str,
    now: datetime,
    upgraded_hash: str | None = None,
) -> AdminChallengeOut:
    """Password proof for an enrolled operator -> one UV assertion challenge (commits).

    ``upgraded_hash``: the same password re-hashed with current parameters (computed by the
    caller before any lock), stored under the operator lock with the challenge."""
    return await _begin(
        session,
        purpose="signin",
        binding=binding,
        password_proof=password_proof,
        capability=None,
        rp_id=rp_id,
        origin=origin,
        now=now,
        upgraded_hash=upgraded_hash,
    )


async def _session_credential(
    session: AsyncSession, session_id: UUID | None
) -> AdminWebauthnCredential | None:
    """The credential that opened an operator session."""
    return (
        await session.execute(
            select(AdminWebauthnCredential)
            .join(
                AdminSessionAssurance,
                AdminSessionAssurance.credential_id == AdminWebauthnCredential.id,
            )
            .where(AdminSessionAssurance.session_id == session_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _may_answer(
    session: AsyncSession, challenge: AdminWebauthnChallenge, credential: AdminWebauthnCredential
) -> bool:
    """Which kind of credential a challenge accepts. A phone answers only its own sign-in and
    the step-ups of a session it opened; everything else takes a passkey. Checked before the
    verifier and again by the finalizers under their locks."""
    if challenge.purpose == "phone_signin":
        return credential.kind == "phone" and credential.id == challenge.credential_id
    if challenge.purpose == "step_up":
        opened_by = await _session_credential(session, challenge.session_id)
        if opened_by is None:
            return False
        if opened_by.kind == "phone":
            return credential.id == opened_by.id
    return credential.kind == "passkey"


async def _record_failure(session: AsyncSession, challenge_id: UUID, now: datetime) -> None:
    try:
        row = (
            await session.execute(
                select(AdminWebauthnChallenge)
                .where(AdminWebauthnChallenge.id == challenge_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is not None and row.consumed_at is None:
            row.failed_attempts = min(row.failed_attempts + 1, MAX_FAILED_ATTEMPTS)
            if row.failed_attempts >= MAX_FAILED_ATTEMPTS:
                row.consumed_at = now  # retired: no further attempt can use it
        await session.commit()
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def is_phone_signin(session: AsyncSession, challenge_id: UUID) -> bool:
    """Which of the two sign-ins a challenge belongs to; the verifier checks everything else."""
    purpose = await session.scalar(
        select(AdminWebauthnChallenge.purpose).where(AdminWebauthnChallenge.id == challenge_id)
    )
    await session.rollback()
    return purpose == "phone_signin"


async def verify_operator_factor(
    session: AsyncSession,
    *,
    challenge_id: UUID,
    credential: dict[str, object],
    purpose: str,
    rp_id: str,
    origin: str,
    now: datetime,
) -> VerifiedOperatorFactor:
    """Verify a UV ceremony outside locks. A failure counts toward the challenge's five
    attempts and creates no authority; success returns a proof for the locked finalizer."""
    _check_ceremony_config(rp_id, origin)
    if purpose not in get_args(CeremonyPurpose):
        raise ValueError("unsupported operator ceremony")
    core._require_clean(session)
    now = core._utc(now)
    _bounded_credential(credential)
    try:
        row = await session.get(AdminWebauthnChallenge, challenge_id, populate_existing=True)
        if (
            row is None
            or row.purpose != purpose
            or row.consumed_at is not None
            or core._utc(row.expires_at) <= now
            or row.failed_attempts >= MAX_FAILED_ATTEMPTS
            or row.rp_id != rp_id
            or row.origin != origin
            or row.deployment_epoch != get_settings().auth_deployment_epoch
        ):
            await session.rollback()
            raise _invalid()
        stored = None
        capability_id = None
        if purpose in ("enrollment", "phone_add"):
            capability = (
                await session.get(
                    AdminEnrollmentCapability, row.capability_id, populate_existing=True
                )
                if row.capability_id is not None
                else None
            )
            if (
                capability is None
                or not _capability_live(capability, admin=None, now=now)
                or capability.admin_user_id != row.admin_user_id
            ):
                # A missing or spent capability never reaches the registration verifier.
                await session.rollback()
                raise _invalid()
            capability_id = capability.id
        else:
            # Unlocked precheck before any verifier call; the issuer rechecks under lock.
            context = await session.get(
                BrowserAuthContext, row.browser_context_id, populate_existing=True
            )
            refusal = (
                session_error(409, "auth_context_superseded")
                if context is None
                or context.epoch != row.context_epoch
                or core._utc(context.expires_at) <= now
                else _signin_context_refusal(context)
                if purpose in ("signin", "phone_signin")
                # Step-up and adding a passkey run on the caller's own live (active) context.
                else None
                if context.state == "active"
                else session_error(409, "auth_context_superseded")
            )
            if refusal is not None:
                await session.rollback()
                raise refusal
            if purpose != "passkey_add":
                stored = (
                    await session.execute(
                        select(AdminWebauthnCredential).where(
                            AdminWebauthnCredential.admin_user_id == row.admin_user_id,
                            AdminWebauthnCredential.credential_id == credential.get("id"),
                        )
                    )
                ).scalar_one_or_none()
                if stored is not None and not await _may_answer(session, row, stored):
                    stored = None
        captured = (
            row.id,
            row.admin_user_id,
            row.browser_context_id,
            row.context_epoch,
            row.token_version,
            bytes(row.challenge),
            stored is not None and stored.kind == "phone",
        )
        # Plain values only: the rollback below expires every ORM row.
        key = (stored.id, bytes(stored.public_key), stored.sign_count) if stored else None
        await session.rollback()
    except HTTPException:
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None
    (
        row_id,
        admin_id,
        context_id,
        context_epoch,
        token_version,
        expected,
        by_phone,
    ) = captured
    ceremony = cast(CeremonyPurpose, purpose)
    try:
        if purpose in _REGISTRATIONS:
            registered = verify_registration_response(
                credential=credential,
                expected_challenge=expected,
                expected_rp_id=rp_id,
                expected_origin=origin,
                require_user_verification=True,
            )
            # The verifier does not tie the attested ID to ``rawId``; the stored ID must be
            # the bounded one presented, or a long attested ID fails the insert as a 503.
            if bytes_to_base64url(registered.credential_id) != credential.get("id"):
                raise ValueError("attested credential ID differs from the presented ID")
            return VerifiedOperatorFactor(
                admin_id=admin_id,
                challenge_id=row_id,
                context_id=context_id,
                context_epoch=context_epoch,
                token_version=token_version,
                purpose=ceremony,
                verified_at=now,
                source_sign_count=0,
                resulting_sign_count=registered.sign_count,
                capability_id=capability_id,
                credential_id=bytes_to_base64url(registered.credential_id),
                public_key=registered.credential_public_key,
            )
        if key is None:
            raise ValueError("unknown operator credential")
        stored_id, public_key, sign_count = key
        asserted = verify_authentication_response(
            credential=credential,
            expected_challenge=expected,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=public_key,
            credential_current_sign_count=sign_count,
            require_user_verification=True,
        )
        return VerifiedOperatorFactor(
            admin_id=admin_id,
            challenge_id=row_id,
            context_id=context_id,
            context_epoch=context_epoch,
            token_version=token_version,
            purpose=ceremony,
            verified_at=now,
            source_sign_count=sign_count,
            resulting_sign_count=asserted.new_sign_count,
            credential_row_id=stored_id,
            by_phone=by_phone,
        )
    except (WebAuthnException, ValueError, TypeError, KeyError, IndexError):
        await _record_failure(session, row_id, now)
        raise _invalid() from None


async def complete_operator_enrollment_locked(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    proof: VerifiedOperatorFactor,
    now: datetime,
) -> None:
    """Insert the UV credential and consume challenge + capability in the caller's
    transaction (the caller commits). Advances ``token_version`` and revokes every
    existing operator session; it never creates a session or token."""
    if proof.purpose != "enrollment" or proof.credential_id is None:
        raise ValueError("not an enrollment proof")
    now = core._utc(now)
    context = await _lock_context(session, binding, now, signin=False)
    if context.id != proof.context_id or context.epoch != proof.context_epoch:
        raise session_error(409, "auth_context_superseded")
    admin = await lock_operator(session, proof.admin_id)
    if admin is None or not admin.is_active or admin.token_version != proof.token_version:
        raise _invalid()
    epoch = get_settings().auth_deployment_epoch
    challenge = (
        await session.execute(
            select(AdminWebauthnChallenge)
            .where(AdminWebauthnChallenge.id == proof.challenge_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        challenge is None
        or challenge.admin_user_id != admin.id
        or challenge.purpose != "enrollment"
        or challenge.consumed_at is not None
        or core._utc(challenge.expires_at) <= now
        or challenge.failed_attempts >= MAX_FAILED_ATTEMPTS
        or challenge.browser_context_id != context.id
        or challenge.context_epoch != context.epoch
        or challenge.token_version != admin.token_version
        or challenge.deployment_epoch != epoch
        or challenge.password_fingerprint != _fingerprint(admin.password_hash)
        or challenge.capability_id != proof.capability_id
    ):
        raise _invalid()
    capability = (
        await session.execute(
            select(AdminEnrollmentCapability)
            .where(AdminEnrollmentCapability.id == challenge.capability_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if capability is None or not _capability_live(capability, admin=admin, now=now):
        raise _invalid()
    clash = await session.scalar(
        select(AdminWebauthnCredential.id).where(
            or_(
                AdminWebauthnCredential.admin_user_id == admin.id,
                AdminWebauthnCredential.credential_id == proof.credential_id,
            )
        )
    )
    if clash is not None:
        raise _invalid()
    session.add(
        AdminWebauthnCredential(
            admin_user_id=admin.id,
            credential_id=proof.credential_id,
            public_key=proof.public_key,
            sign_count=proof.resulting_sign_count,
            created_at=now,
        )
    )
    challenge.consumed_at = now
    capability.consumed_at = now
    await session.flush()
    await revoke_operator_sessions_locked(
        session, admin=admin, now=now, reason="factor_enrolled", bump_version=True
    )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(admin.id),
        action=AuditAction.admin_factor_enroll,
        resource=str(admin.id),
    )
    await session.flush()


async def prune_operator_security_state(
    session: AsyncSession, *, now: datetime, limit: int = 500
) -> int:
    """Delete at most ``limit`` challenges/capabilities/receipts expired over 24 hours.

    Locks each owning operator (ascending UUID) before deleting and rechecks expiry under
    that lock. Never touches credentials, notices, audit rows or the bootstrap marker.
    Commits one bounded batch and returns its row count.
    """
    core._require_clean(session)
    cutoff = core._utc(now) - PRUNE_AFTER
    models: tuple[_Transient, ...] = (
        AdminWebauthnChallenge,
        AdminEnrollmentCapability,
        AdminStepUpReceipt,
    )
    targets: list[tuple[_Transient, UUID, UUID]] = []
    for model in models:
        remaining = limit - len(targets)
        if remaining <= 0:
            break
        rows = await session.execute(
            select(model.id, model.admin_user_id)
            .where(model.expires_at < cutoff)
            .order_by(model.expires_at, model.id)
            .limit(remaining)
        )
        targets.extend((model, row.id, row.admin_user_id) for row in rows)
    if not targets:
        await session.rollback()
        return 0
    admins = sorted({admin_id for _, _, admin_id in targets}, key=str)
    await session.execute(
        select(AdminUser.id)
        .where(AdminUser.id.in_(admins))
        .order_by(AdminUser.id)
        .with_for_update(key_share=True)
    )
    deleted = 0
    for model in models:
        ids = [row_id for kind, row_id, _ in targets if kind is model]
        if ids:
            result = await session.execute(
                delete(model).where(
                    model.id.in_(ids),
                    model.expires_at < cutoff,
                )
            )
            deleted += int(result.rowcount) if isinstance(result, CursorResult) else 0
    await session.commit()
    return deleted


async def complete_operator_signin(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    proof: VerifiedOperatorFactor,
    now: datetime,
    password_proof: VerifiedOperatorPassword | None = None,
) -> core.SessionOutcome:
    """The ONLY operator session issuer: a verified UV assertion -> one browser session.

    A phone (``phone_signin``) needs its password proven against the CURRENT hash: with this
    request (``password_proof``), or by an earlier proof that is still recent.

    Commit-owning, on a clean session. Under context -> operator -> challenge -> credential
    locks it rechecks that the proof was minted on the caller's OWN reserved context and
    epoch, that the operator, password and version are unchanged, consumes the challenge,
    advances the signature counter and issues through the core's flush-only
    ``create_session_locked`` (which keeps the reserved-context check), with the UV
    assurance row, sign-in notice and audit in the same commit. A refusal rolls back
    everything: no cookie, token, counter change or challenge consumption.
    """
    if proof.purpose not in ("signin", "phone_signin") or proof.credential_row_id is None:
        raise ValueError("not a sign-in proof")
    core._require_clean(session)
    now = core._utc(now)
    policy = core.session_policy(get_settings(), "admin")
    try:
        async with session.begin_nested():
            with session.no_autoflush:
                context = await core.lock_session_context(
                    session, browser=binding, realm="admin", purpose="signin", now=now
                )
                if (
                    context is None
                    or context.id != proof.context_id
                    or context.epoch != proof.context_epoch
                ):
                    raise core.SessionRefusal(409, "auth_context_superseded")
                admin = await lock_operator(session, proof.admin_id)
                if (
                    admin is None
                    or not admin.is_active
                    or admin.token_version != proof.token_version
                ):
                    raise core.SessionRefusal(401, "revoked")
                challenge = (
                    await session.execute(
                        select(AdminWebauthnChallenge)
                        .where(AdminWebauthnChallenge.id == proof.challenge_id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if (
                    challenge is None
                    or challenge.admin_user_id != admin.id
                    or challenge.purpose != proof.purpose
                    or challenge.consumed_at is not None
                    or core._utc(challenge.expires_at) <= now
                    or challenge.failed_attempts >= MAX_FAILED_ATTEMPTS
                    or challenge.browser_context_id != context.id
                    or challenge.context_epoch != context.epoch
                    or challenge.token_version != admin.token_version
                    or challenge.deployment_epoch != get_settings().auth_deployment_epoch
                    or (
                        proof.purpose == "signin"
                        and challenge.password_fingerprint != _fingerprint(admin.password_hash)
                    )
                ):
                    raise core.SessionRefusal(400, "operator_factor_invalid")
                credential = (
                    await session.execute(
                        select(AdminWebauthnCredential)
                        .where(AdminWebauthnCredential.id == proof.credential_row_id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                # The counter the verifier checked must still be current: a concurrent
                # assertion that moved it first wins, and this proof is stale.
                if (
                    credential is None
                    or credential.admin_user_id != admin.id
                    or credential.sign_count != proof.source_sign_count
                    or not await _may_answer(session, challenge, credential)
                ):
                    raise core.SessionRefusal(400, "operator_factor_invalid")
                if credential.kind == "phone":
                    if password_proof is not None and _proves(password_proof, admin):
                        credential.password_fingerprint = password_proof.fingerprint
                        credential.password_proved_at = now
                    elif not phone_password_recent(credential, admin, now):
                        raise core.SessionRefusal(400, PHONE_PASSWORD_REQUIRED)
                challenge.consumed_at = now
                credential.sign_count = proof.resulting_sign_count
                credential.last_used_at = now
                result = await core.create_session_locked(
                    session,
                    principal=admin,
                    device_id=None,
                    context=context,
                    policy=policy,
                    now=now,
                    authenticated_at=proof.verified_at,
                )
                session.add(
                    AdminSessionAssurance(
                        session_id=result.session_id,
                        admin_user_id=admin.id,
                        credential_id=credential.id,
                        token_version=admin.token_version,
                        uv_verified_at=proof.verified_at,
                    )
                )
                admin.last_login_at = now
                # A phone opens a session at every unlock; a notice for each would bury the rest.
                # The audit row below is written either way.
                if proof.purpose == "signin" or password_proof is not None:
                    await record_operator_notice_locked(
                        session,
                        admin_id=admin.id,
                        session_id=result.session_id,
                        kind="signin",
                        event_key=f"signin:{result.session_id}",
                        now=now,
                    )
                await record_audit(
                    session,
                    actor_type=ActorType.admin,
                    actor_id=str(admin.id),
                    action=AuditAction.admin_login,
                )
                await session.flush()
                await session.commit()
                return core.SessionOutcome(result, None)
    except core.SessionRefusal as refusal:
        return await core._rollback_refusal(session, refusal.failure)
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        return await core._rollback_unavailable(session)


# --- Fresh purpose-bound step-up -----------------------------------
# A privileged mutation needs a receipt minted by a NEW UV assertion on the operator's own
# live session and browser context, for exactly one purpose and target. The receipt is
# random, stored hashed, single-use and expires no later than min(now + 300 s, the chain's
# idle and absolute expiry). The mutation consumes it under the actor's lock in the SAME
# transaction as its effect. A receipt never raises role.

STEP_UP_SECONDS = 300
INSTANCE_TARGET = "instance"
STEP_UP_MIN_ROLE: dict[str, AdminRole] = {
    "operator_manage": AdminRole.super_admin,
    "operator_factor_reset": AdminRole.super_admin,
    "retention_change": AdminRole.super_admin,
    "audit_prune": AdminRole.super_admin,
    "destructive": AdminRole.admin,
    "security_response": AdminRole.admin,
    # Irreversible patient erasure, never a deactivation receipt.
    "patient_erase": AdminRole.super_admin,
    # Self-service on the operator's OWN account, so every role; ``_own_target`` holds the target
    # to that account (app/services/admin_account.py).
    "own_password": AdminRole.support,
    "own_passkey_add": AdminRole.support,
    "own_passkey_remove": AdminRole.support,
    "own_phone_add": AdminRole.support,
}
# An extension's own purposes (``Extension.step_up_purposes``).
STEP_UP_MIN_ROLE.update(
    {p: AdminRole(role) for p, role in extension_step_up_purposes(STEP_UP_MIN_ROLE).items()}
)
# A phone session may have been opened without a password. Its key alone confirms these; it can't
# confirm the second set at all (they add or remove ways in); anything else, an extension's
# purposes included, takes the operator's password too. ``destructive`` is not here: it also covers
# where the assistant sends health data and who owns a family.
PHONE_KEY_PURPOSES = frozenset({"security_response", "own_password"})
PHONE_REFUSED_PURPOSES = frozenset({"own_passkey_add", "own_passkey_remove", "own_phone_add"})
STEP_UP_HEADER = "X-Operator-Step-Up"
_RECEIPT_PREFIX = b"dossiermd/operator-step-up/v1\0"


def hash_step_up_receipt(raw: str) -> str:
    __tracebackhide__ = True
    return hashlib.sha256(_RECEIPT_PREFIX + raw.encode()).hexdigest()


def step_up_required() -> HTTPException:
    """The fixed refusal for a missing, wrong, spent or expired receipt (never a 401)."""
    return HTTPException(403, "operator_step_up_required")


def step_up_target(target: UUID | str) -> str:
    """Canonical receipt target: ``instance`` or a lowercase UUID string."""
    if target == INSTANCE_TARGET:
        return INSTANCE_TARGET
    return str(target if isinstance(target, UUID) else UUID(str(target)))


def _role_allows(admin: AdminUser, purpose: str) -> bool:
    minimum = STEP_UP_MIN_ROLE.get(purpose)
    return minimum is not None and ADMIN_ROLE_RANK[admin.role] >= ADMIN_ROLE_RANK[minimum]


def _own_target(
    actor: AdminUser, purpose: str, target: str, credentials: list[AdminWebauthnCredential]
) -> bool:
    """Self-service purposes name the operator's own account, or one of its own passkeys while
    another remains to confirm with and keep. Other purposes check their target on use."""
    if purpose in ("own_password", "own_passkey_add", "own_phone_add"):
        return target == str(actor.id)
    if purpose == "own_passkey_remove":
        return may_remove(credentials, target)
    return True


def may_remove(credentials: list[AdminWebauthnCredential], target: UUID | str) -> bool:
    """A phone can always go. A passkey only while another passkey remains: a phone can't sign
    in to the web console, so it never counts as the one that is left."""
    passkeys = {str(row.id) for row in credentials if row.kind == "passkey"}
    phones = {str(row.id) for row in credentials if row.kind == "phone"}
    return str(target) in phones or (len(passkeys) > 1 and str(target) in passkeys)


def phone_step_up_needs_password(purpose: str) -> bool:
    return purpose not in PHONE_KEY_PURPOSES


async def _lock_actor_chain(
    session: AsyncSession, *, admin_id: UUID, session_id: UUID | None, now: datetime
) -> tuple[AdminUser, AuthSession]:
    """Operator, then its own chain, both fresh under lock; the chain must still be live and
    UV-assured (a fixed 401 ``revoked`` otherwise: the session itself is gone)."""
    actor = await lock_operator(session, admin_id)
    chain = (
        (
            await session.execute(
                select(AuthSession)
                .where(AuthSession.id == session_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if session_id is not None
        else None
    )
    if (
        actor is None
        or chain is None
        or core._utc(chain.idle_expires_at) <= now
        or core._utc(chain.absolute_expires_at) <= now
    ):
        raise session_error(401, "revoked")
    await validate_operator_assurance_locked(session, chain=chain, admin=actor, now=now)
    return actor, chain


async def begin_operator_step_up(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    binding: core.BrowserBinding,
    purpose: str,
    target: str,
    rp_id: str,
    origin: str,
    now: datetime,
) -> AdminChallengeOut:
    """One UV assertion challenge bound to the caller's live session, context, purpose and
    target (commits). An insufficient role, or a self-service target that is not the
    caller's own, gets no challenge at all. Removing a passkey is confirmed with another one,
    which proves the operator can still sign in without it."""
    _check_ceremony_config(rp_id, origin)
    core._require_clean(session)
    now = core._utc(now)
    try:
        target = step_up_target(target)
    except ValueError:
        raise step_up_required() from None
    try:
        context = await _lock_context(session, binding, now, signin=False)
        actor, chain = await _lock_actor_chain(
            session, admin_id=admin_id, session_id=session_id, now=now
        )
        if (
            context.state != "active"
            or chain.browser_context_id != context.id
            or chain.browser_epoch != context.epoch
        ):
            raise session_error(409, "auth_context_superseded")
        if not _role_allows(actor, purpose):
            raise step_up_required()
        credentials = list(
            (
                await session.scalars(
                    select(AdminWebauthnCredential).where(
                        AdminWebauthnCredential.admin_user_id == actor.id
                    )
                )
            ).all()
        )
        if not credentials:
            raise session_error(401, "revoked")
        if not _own_target(actor, purpose, target, credentials):
            raise step_up_required()
        opened_by = await _session_credential(session, chain.id)
        by_phone = opened_by is not None and opened_by.kind == "phone"
        if by_phone and purpose in PHONE_REFUSED_PURPOSES:
            raise step_up_required()
        if opened_by is not None and by_phone:
            credentials = [row for row in credentials if row.id == opened_by.id]
        else:
            credentials = [row for row in credentials if row.kind == "passkey"]
        await session.execute(
            delete(AdminWebauthnChallenge).where(
                AdminWebauthnChallenge.admin_user_id == actor.id,
                AdminWebauthnChallenge.purpose == "step_up",
                AdminWebauthnChallenge.consumed_at.is_(None),
            )
        )
        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=rp_id,
            challenge=challenge,
            timeout=CHALLENGE_SECONDS * 1000,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(row.credential_id))
                for row in credentials
                if purpose != "own_passkey_remove" or str(row.id) != target
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        row = AdminWebauthnChallenge(
            id=uuid4(),
            admin_user_id=actor.id,
            purpose="step_up",
            challenge=challenge,
            token_version=actor.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            browser_context_id=context.id,
            context_epoch=context.epoch,
            rp_id=rp_id,
            origin=origin,
            password_fingerprint=None,
            capability_id=None,
            session_id=chain.id,
            step_up_purpose=purpose,
            step_up_target=target,
            failed_attempts=0,
            created_at=now,
            expires_at=min(
                now + timedelta(seconds=CHALLENGE_SECONDS),
                core._utc(chain.idle_expires_at),
                core._utc(chain.absolute_expires_at),
            ),
        )
        session.add(row)
        await session.commit()
        return AdminChallengeOut(
            challenge_id=row.id,
            options=json.loads(options_to_json(options)),
            expires_at=row.expires_at,
            password_required=by_phone and phone_step_up_needs_password(purpose),
        )
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def complete_operator_step_up(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    binding: core.BrowserBinding,
    proof: VerifiedOperatorFactor,
    now: datetime,
    password_proof: VerifiedOperatorPassword | None = None,
) -> tuple[str, AdminStepUpReceipt]:
    """Lock context -> operator -> chain -> challenge -> credential, recheck the proof's own
    session/context/purpose/target/version, consume the challenge, advance the counter and
    mint ONE hashed receipt (commits). Returns the raw receipt once, with its row."""
    if proof.purpose != "step_up" or proof.credential_row_id is None:
        raise ValueError("not a step-up proof")
    core._require_clean(session)
    now = core._utc(now)
    try:
        context = await _lock_context(session, binding, now, signin=False)
        if context.id != proof.context_id or context.epoch != proof.context_epoch:
            raise session_error(409, "auth_context_superseded")
        actor, chain = await _lock_actor_chain(
            session, admin_id=admin_id, session_id=session_id, now=now
        )
        challenge = (
            await session.execute(
                select(AdminWebauthnChallenge)
                .where(AdminWebauthnChallenge.id == proof.challenge_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            challenge is None
            or proof.admin_id != actor.id
            or challenge.admin_user_id != actor.id
            or challenge.purpose != "step_up"
            or challenge.session_id != chain.id
            or challenge.consumed_at is not None
            or core._utc(challenge.expires_at) <= now
            or challenge.failed_attempts >= MAX_FAILED_ATTEMPTS
            or challenge.browser_context_id != context.id
            or challenge.context_epoch != context.epoch
            or chain.browser_context_id != context.id
            or chain.browser_epoch != context.epoch
            or challenge.token_version != actor.token_version
            or challenge.deployment_epoch != get_settings().auth_deployment_epoch
            or challenge.step_up_purpose is None
            or challenge.step_up_target is None
            or not _role_allows(actor, challenge.step_up_purpose)
        ):
            raise _invalid()
        credential = (
            await session.execute(
                select(AdminWebauthnCredential)
                .where(AdminWebauthnCredential.id == proof.credential_row_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            credential is None
            or credential.admin_user_id != actor.id
            or credential.sign_count != proof.source_sign_count
            or not await _may_answer(session, challenge, credential)
            # The passkey being removed can't confirm its own removal.
            or (
                challenge.step_up_purpose == "own_passkey_remove"
                and challenge.step_up_target == str(credential.id)
            )
        ):
            raise _invalid()
        if credential.kind == "phone":
            if challenge.step_up_purpose in PHONE_REFUSED_PURPOSES:
                raise _invalid()
            if phone_step_up_needs_password(challenge.step_up_purpose) and not (
                password_proof is not None and _proves(password_proof, actor)
            ):
                raise session_error(400, PHONE_PASSWORD_REQUIRED)
        challenge.consumed_at = now
        credential.sign_count = proof.resulting_sign_count
        credential.last_used_at = now
        raw = secrets.token_urlsafe(32)
        receipt = AdminStepUpReceipt(
            id=uuid4(),
            secret_hash=hash_step_up_receipt(raw),
            admin_user_id=actor.id,
            session_id=chain.id,
            browser_context_id=context.id,
            context_epoch=context.epoch,
            token_version=actor.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            purpose=challenge.step_up_purpose,
            target=challenge.step_up_target,
            verified_at=proof.verified_at,
            expires_at=min(
                now + timedelta(seconds=STEP_UP_SECONDS),
                core._utc(chain.idle_expires_at),
                core._utc(chain.absolute_expires_at),
            ),
        )
        session.add(receipt)
        await session.flush()
        await session.commit()
        return raw, receipt
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def consume_operator_step_up_locked(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    receipt: str | None,
    purpose: str,
    target: UUID | str,
    now: datetime,
) -> AdminUser:
    """Recheck the actor's live UV session, role and ONE matching unspent receipt under
    lock and mark it consumed in the caller's transaction (the caller commits it WITH the
    mutation). Any mismatch is 403 ``operator_step_up_required`` with no write; a revoked
    session is 401. Returns the freshly locked actor row."""
    now = core._utc(now)
    try:
        canonical = step_up_target(target)
    except ValueError:
        raise step_up_required() from None
    actor, chain = await _lock_actor_chain(
        session, admin_id=admin_id, session_id=session_id, now=now
    )
    if not _role_allows(actor, purpose):
        raise step_up_required()
    if not isinstance(receipt, str) or core._decode_random(receipt) is None:
        raise step_up_required()
    row = (
        await session.execute(
            select(AdminStepUpReceipt)
            .where(AdminStepUpReceipt.secret_hash == hash_step_up_receipt(receipt))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        row is None
        or row.admin_user_id != actor.id
        or row.session_id != chain.id
        or row.purpose != purpose
        or row.target != canonical
        or row.consumed_at is not None
        or core._utc(row.expires_at) <= now
        or row.token_version != actor.token_version
        or row.deployment_epoch != get_settings().auth_deployment_epoch
        or row.browser_context_id != chain.browser_context_id
        or row.context_epoch != chain.browser_epoch
    ):
        raise step_up_required()
    row.consumed_at = now
    await session.flush()
    return actor


async def lock_operators_sorted(session: AsyncSession, ids: list[UUID]) -> dict[UUID, AdminUser]:
    """Two-account actions lock both operators in UUID order before any recheck."""
    rows: dict[UUID, AdminUser] = {}
    for admin_id in sorted(set(ids), key=str):
        row = await lock_operator(session, admin_id)
        if row is not None:
            rows[admin_id] = row
    return rows


async def reset_operator_factor_online_locked(
    session: AsyncSession, *, actor_id: UUID, target: AdminUser, now: datetime
) -> None:
    """Another super_admin's online reset (no capability is minted here: the target
    re-enrolls only with a deliberate CLI capability). Deletes the target's passkeys and
    revokes every chain, pending proof and capability with one version bump."""
    if target.id == actor_id:
        raise HTTPException(403, "operator_step_up_required")
    await session.execute(
        delete(AdminWebauthnCredential).where(AdminWebauthnCredential.admin_user_id == target.id)
    )
    await revoke_operator_sessions_locked(
        session, admin=target, now=now, reason="factor_reset", bump_version=True
    )
    await record_operator_notice_locked(
        session,
        admin_id=target.id,
        session_id=None,
        kind="factor_reset",
        event_key=f"factor_reset:{uuid4()}",
        now=now,
    )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(actor_id),
        action=AuditAction.admin_account_update,
        resource=str(target.id),
        reason="online_factor_reset",
    )
