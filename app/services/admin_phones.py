"""The operator app's phones: pairing one, and signing in with its key (ADR-0084).

A phone holds a private key that its owner's fingerprint unlocks. The server keeps the public
half as an ``AdminWebauthnCredential`` of kind "phone" and checks it with the same ceremonies as a
passkey (``admin_factors``), which also decide what a phone may answer and when it needs the
password as well. The server can't tell where the key is kept or that a fingerprint was read: it
trusts the app the operator installed and paired.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import generate_authentication_options, options_to_json
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

from app.config import get_settings
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.schemas.admin_auth import AdminChallengeOut, AdminPhoneCodeOut
from app.security.browser_transport import session_error
from app.services import admin_factors
from app.services import sessions as core
from app.services.admin_account import _record_change, _transaction, list_passkeys
from app.services.admin_sessions import lock_operator

MAX_PHONES = 5
# The app makes its credential ID from 32 random bytes; sign-in starts from that ID alone.
CREDENTIAL_ID_BYTES = 32


def _require_room(existing: list[AdminWebauthnCredential]) -> None:
    if sum(row.kind == "phone" for row in existing) >= MAX_PHONES:
        raise HTTPException(
            409,
            {
                "code": "operator_phone_limit",
                "message": f"You can pair {MAX_PHONES} phones. Remove one to add another.",
            },
        )


async def issue_phone_code(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    receipt: str | None,
    now: datetime,
) -> AdminPhoneCodeOut:
    """Spend an ``own_phone_add`` receipt for one pairing code. A newer code replaces the last."""
    core._require_clean(session)
    async with _transaction(session):
        actor = await admin_factors.consume_operator_step_up_locked(
            session,
            admin_id=admin_id,
            session_id=session_id,
            receipt=receipt,
            purpose="own_phone_add",
            target=admin_id,
            now=now,
        )
        _require_room(await list_passkeys(session, actor.id))
        await session.execute(
            update(AdminEnrollmentCapability)
            .where(
                AdminEnrollmentCapability.admin_user_id == actor.id,
                AdminEnrollmentCapability.consumed_at.is_(None),
                AdminEnrollmentCapability.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        raw = core._SecretString(secrets.token_urlsafe(32))
        expires_at = now + timedelta(seconds=admin_factors.CAPABILITY_SECONDS)
        session.add(
            AdminEnrollmentCapability(
                admin_user_id=actor.id,
                kind="phone",
                secret_hash=admin_factors.hash_enrollment_capability(raw),
                token_version=actor.token_version,
                deployment_epoch=get_settings().auth_deployment_epoch,
                created_at=now,
                expires_at=expires_at,
            )
        )
    return AdminPhoneCodeOut(code=raw, expires_at=expires_at)


async def begin_phone_pairing(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    password_proof: admin_factors.VerifiedOperatorPassword,
    code: str,
    rp_id: str,
    origin: str,
    now: datetime,
) -> AdminChallengeOut:
    """Password proof plus a live pairing code -> one registration challenge (commits)."""
    return await admin_factors._begin(
        session,
        purpose="phone_add",
        binding=binding,
        password_proof=password_proof,
        capability=code,
        rp_id=rp_id,
        origin=origin,
        now=now,
    )


async def complete_phone_pairing(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    proof: admin_factors.VerifiedOperatorFactor,
    label: str,
    now: datetime,
) -> tuple[AdminWebauthnCredential, str]:
    """Recheck the ceremony under context -> operator -> challenge -> code and store the phone.
    Sessions stay signed in, and none is created: the phone then signs in with its key. Returns
    the phone and the operator's address, for the mail."""
    if proof.purpose != "phone_add" or proof.credential_id is None:
        raise ValueError("not a phone pairing proof")
    core._require_clean(session)
    async with _transaction(session):
        context = await admin_factors._lock_context(session, binding, now, signin=False)
        if context.id != proof.context_id or context.epoch != proof.context_epoch:
            raise session_error(409, "auth_context_superseded")
        admin = await lock_operator(session, proof.admin_id)
        if admin is None or not admin.is_active or admin.token_version != proof.token_version:
            raise admin_factors._invalid()
        challenge = (
            await session.execute(
                select(AdminWebauthnChallenge)
                .where(AdminWebauthnChallenge.id == proof.challenge_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        fingerprint = admin_factors._fingerprint(admin.password_hash)
        if (
            challenge is None
            or challenge.admin_user_id != admin.id
            or challenge.purpose != "phone_add"
            or challenge.consumed_at is not None
            or core._utc(challenge.expires_at) <= now
            or challenge.failed_attempts >= admin_factors.MAX_FAILED_ATTEMPTS
            or challenge.browser_context_id != context.id
            or challenge.context_epoch != context.epoch
            or challenge.token_version != admin.token_version
            or challenge.deployment_epoch != get_settings().auth_deployment_epoch
            or challenge.password_fingerprint != fingerprint
            or challenge.capability_id != proof.capability_id
            or len(base64url_to_bytes(proof.credential_id)) != CREDENTIAL_ID_BYTES
        ):
            raise admin_factors._invalid()
        code = (
            await session.execute(
                select(AdminEnrollmentCapability)
                .where(AdminEnrollmentCapability.id == challenge.capability_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            code is None
            or code.kind != "phone"
            or not admin_factors._capability_live(code, admin=admin, now=now)
        ):
            raise admin_factors._invalid()
        _require_room(await list_passkeys(session, admin.id))
        clash = await session.scalar(
            select(AdminWebauthnCredential.id).where(
                AdminWebauthnCredential.credential_id == proof.credential_id
            )
        )
        if clash is not None:
            raise admin_factors._invalid()
        phone = AdminWebauthnCredential(
            id=uuid4(),
            admin_user_id=admin.id,
            kind="phone",
            label=label,
            credential_id=proof.credential_id,
            public_key=proof.public_key,
            sign_count=proof.resulting_sign_count,
            password_fingerprint=fingerprint,
            password_proved_at=core._utc(challenge.created_at),
            created_at=now,
        )
        session.add(phone)
        challenge.consumed_at = now
        code.consumed_at = now
        await session.flush()
        await _record_change(session, admin, notice="phone_added", reason="own_phone_add", now=now)
        email = admin.email
    return phone, email


async def begin_phone_signin(
    session: AsyncSession,
    *,
    binding: core.BrowserBinding,
    credential_id: str,
    rp_id: str,
    origin: str,
    now: datetime,
) -> AdminChallengeOut:
    """One challenge that only this phone can answer (commits). It says whether the password must
    come with the answer. An unknown, removed or deactivated phone gets the same refusal."""
    admin_factors._check_ceremony_config(rp_id, origin)
    core._require_clean(session)
    async with _transaction(session):
        context = await admin_factors._lock_context(session, binding, now, signin=True)
        known = (
            await session.execute(
                select(AdminWebauthnCredential.id, AdminWebauthnCredential.admin_user_id).where(
                    AdminWebauthnCredential.credential_id == credential_id,
                    AdminWebauthnCredential.kind == "phone",
                )
            )
        ).one_or_none()
        admin = await lock_operator(session, known.admin_user_id) if known else None
        # Read again under the operator's lock: a removal may have finished in between.
        phone = (
            await session.get(AdminWebauthnCredential, known.id, populate_existing=True)
            if known
            else None
        )
        if admin is None or not admin.is_active or phone is None:
            raise admin_factors._invalid()
        await session.execute(
            delete(AdminWebauthnChallenge).where(
                AdminWebauthnChallenge.credential_id == phone.id,
                AdminWebauthnChallenge.consumed_at.is_(None),
            )
        )
        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=rp_id,
            challenge=challenge,
            timeout=admin_factors.CHALLENGE_SECONDS * 1000,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(phone.credential_id))
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        row = AdminWebauthnChallenge(
            id=uuid4(),
            admin_user_id=admin.id,
            purpose="phone_signin",
            credential_id=phone.id,
            challenge=challenge,
            token_version=admin.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            browser_context_id=context.id,
            context_epoch=context.epoch,
            rp_id=rp_id,
            origin=origin,
            failed_attempts=0,
            created_at=now,
            expires_at=now + timedelta(seconds=admin_factors.CHALLENGE_SECONDS),
        )
        session.add(row)
        out = AdminChallengeOut(
            challenge_id=row.id,
            options=json.loads(options_to_json(options)),
            expires_at=row.expires_at,
            password_required=not admin_factors.phone_password_recent(phone, admin, now),
        )
    return out
