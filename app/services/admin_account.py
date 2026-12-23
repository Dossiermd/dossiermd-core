"""An operator's changes to their OWN console account: password and passkeys.

Every change is confirmed by a fresh one-use step-up receipt (``admin_factors``), writes a
security notice and an audit row with its effect, and never reaches another operator's rows.
A new password or a removed passkey ends every session of the operator, the current one
included; adding a passkey ends none. Losing the only passkey stays a CLI recovery.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import generate_registration_options, options_to_json
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.audit.log import record_audit
from app.config import get_settings
from app.models.admin_security import (
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminUser
from app.models.audit import ActorType, AuditAction
from app.schemas.admin_auth import AdminChallengeOut
from app.security.browser_transport import session_error
from app.security.passwords import hash_password_async
from app.services import admin_factors
from app.services import sessions as core
from app.services.admin_sessions import (
    record_operator_notice_locked,
    revoke_operator_sessions_locked,
)

MAX_PASSKEYS = 10


@asynccontextmanager
async def _transaction(session: AsyncSession) -> AsyncIterator[None]:
    """One commit, or a rollback with the refusal (503 when the database is unavailable)."""
    try:
        yield
        await session.commit()
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None


async def _record_change(
    session: AsyncSession, actor: AdminUser, *, notice: str, reason: str, now: datetime
) -> None:
    await record_operator_notice_locked(
        session,
        admin_id=actor.id,
        session_id=None,
        kind=notice,
        event_key=f"{notice}:{uuid4()}",
        now=now,
    )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(actor.id),
        action=AuditAction.admin_account_update,
        resource=str(actor.id),
        reason=reason,
    )


async def list_passkeys(session: AsyncSession, admin_id: UUID) -> list[AdminWebauthnCredential]:
    return list(
        (
            await session.scalars(
                select(AdminWebauthnCredential)
                .where(AdminWebauthnCredential.admin_user_id == admin_id)
                .order_by(AdminWebauthnCredential.created_at, AdminWebauthnCredential.id)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


async def change_password(
    session: AsyncSession,
    *,
    admin_id: UUID,
    email: str,
    session_id: UUID | None,
    receipt: str | None,
    current_password: str,
    new_password: str,
    now: datetime,
) -> bool:
    """Store a new password and end every session; ``False`` when the current one is wrong.

    The receipt is spent in its own commit BEFORE the KDF, so without a fresh passkey
    confirmation there is no password check at all, and each confirmation buys one guess."""
    core._require_clean(session)
    async with _transaction(session):
        await admin_factors.consume_operator_step_up_locked(
            session,
            admin_id=admin_id,
            session_id=session_id,
            receipt=receipt,
            purpose="own_password",
            target=admin_id,
            now=now,
        )
    proof = await admin_factors.prove_operator_password(
        session, email=email, password=current_password
    )
    if proof is None or proof.admin_id != admin_id:
        return False
    new_hash = await hash_password_async(new_password)
    async with _transaction(session):
        actor, _ = await admin_factors._lock_actor_chain(
            session, admin_id=admin_id, session_id=session_id, now=now
        )
        # The proven password must still be the stored one: a concurrent change wins.
        if (
            actor.token_version != proof.token_version
            or admin_factors._fingerprint(actor.password_hash) != proof.fingerprint
        ):
            raise HTTPException(
                409,
                {
                    "code": "operator_account_changed",
                    "message": "Your account changed while this was saving. Try again.",
                },
            )
        actor.password_hash = new_hash
        await revoke_operator_sessions_locked(
            session, admin=actor, now=now, reason="password_changed", bump_version=True
        )
        await _record_change(
            session, actor, notice="password_change", reason="own_password_change", now=now
        )
    return True


async def begin_passkey_add(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    binding: core.BrowserBinding,
    receipt: str | None,
    rp_id: str,
    origin: str,
    now: datetime,
) -> AdminChallengeOut:
    """Spend the receipt for one registration challenge bound to this session and context. The
    challenge expires with the receipt, so the confirmation is never stretched."""
    core._require_clean(session)
    async with _transaction(session):
        context = await admin_factors._lock_context(session, binding, now, signin=False)
        actor = await admin_factors.consume_operator_step_up_locked(
            session,
            admin_id=admin_id,
            session_id=session_id,
            receipt=receipt,
            purpose="own_passkey_add",
            target=admin_id,
            now=now,
        )
        spent = (
            await session.execute(
                select(AdminStepUpReceipt).where(
                    AdminStepUpReceipt.secret_hash
                    == admin_factors.hash_step_up_receipt(receipt or "")
                )
            )
        ).scalar_one()
        # The receipt was checked against the session's context; this request must come from it.
        if spent.browser_context_id != context.id or spent.context_epoch != context.epoch:
            raise session_error(409, "auth_context_superseded")
        existing = await list_passkeys(session, actor.id)
        _require_room(existing)
        await session.execute(
            delete(AdminWebauthnChallenge).where(
                AdminWebauthnChallenge.admin_user_id == actor.id,
                AdminWebauthnChallenge.purpose == "passkey_add",
                AdminWebauthnChallenge.consumed_at.is_(None),
            )
        )
        options = generate_registration_options(
            rp_id=rp_id,
            rp_name=admin_factors.RP_NAME,
            user_id=actor.id.bytes,
            user_name=actor.email,
            user_display_name=actor.display_name,
            challenge=secrets.token_bytes(32),
            timeout=admin_factors.CHALLENGE_SECONDS * 1000,
            # The same user ID on every passkey: without this list an authenticator that
            # already holds one would silently replace it.
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(row.credential_id))
                for row in existing
            ],
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
        )
        row = AdminWebauthnChallenge(
            id=uuid4(),
            admin_user_id=actor.id,
            purpose="passkey_add",
            challenge=options.challenge,
            token_version=actor.token_version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            browser_context_id=context.id,
            context_epoch=context.epoch,
            rp_id=rp_id,
            origin=origin,
            session_id=session_id,
            failed_attempts=0,
            created_at=now,
            expires_at=spent.expires_at,
        )
        session.add(row)
        out = AdminChallengeOut(
            challenge_id=row.id,
            options=json.loads(options_to_json(options)),
            expires_at=core._utc(row.expires_at),
        )
    return out


def _require_room(existing: list[AdminWebauthnCredential]) -> None:
    if sum(row.kind == "passkey" for row in existing) >= MAX_PASSKEYS:
        raise HTTPException(
            409,
            {
                "code": "operator_passkey_limit",
                "message": f"You can keep {MAX_PASSKEYS} passkeys. Remove one to add another.",
            },
        )


async def complete_passkey_add(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    binding: core.BrowserBinding,
    proof: admin_factors.VerifiedOperatorFactor,
    label: str,
    now: datetime,
) -> AdminWebauthnCredential:
    """Recheck the ceremony under context -> operator -> chain -> challenge and store the new
    passkey. Existing sessions stay signed in."""
    if proof.purpose != "passkey_add" or proof.credential_id is None:
        raise ValueError("not a passkey-add proof")
    core._require_clean(session)
    async with _transaction(session):
        context = await admin_factors._lock_context(session, binding, now, signin=False)
        if context.id != proof.context_id or context.epoch != proof.context_epoch:
            raise session_error(409, "auth_context_superseded")
        actor, chain = await admin_factors._lock_actor_chain(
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
            or challenge.purpose != "passkey_add"
            or challenge.session_id != chain.id
            or challenge.consumed_at is not None
            or core._utc(challenge.expires_at) <= now
            or challenge.failed_attempts >= admin_factors.MAX_FAILED_ATTEMPTS
            or challenge.browser_context_id != context.id
            or challenge.context_epoch != context.epoch
            or chain.browser_context_id != context.id
            or chain.browser_epoch != context.epoch
            or challenge.token_version != actor.token_version
            or challenge.deployment_epoch != get_settings().auth_deployment_epoch
        ):
            raise admin_factors._invalid()
        _require_room(await list_passkeys(session, actor.id))
        clash = await session.scalar(
            select(AdminWebauthnCredential.id).where(
                AdminWebauthnCredential.credential_id == proof.credential_id
            )
        )
        if clash is not None:
            raise admin_factors._invalid()
        added = AdminWebauthnCredential(
            id=uuid4(),
            admin_user_id=actor.id,
            label=label,
            credential_id=proof.credential_id,
            public_key=proof.public_key,
            sign_count=proof.resulting_sign_count,
            created_at=now,
        )
        session.add(added)
        challenge.consumed_at = now
        await session.flush()
        await _record_change(
            session, actor, notice="passkey_added", reason="own_passkey_add", now=now
        )
    return added


async def remove_passkey(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    receipt: str | None,
    passkey_id: UUID,
    now: datetime,
) -> str:
    """Remove a phone or one of several passkeys, confirmed with a passkey that stays, and end
    every session. Returns the kind that was removed."""
    core._require_clean(session)
    async with _transaction(session):
        actor = await admin_factors.consume_operator_step_up_locked(
            session,
            admin_id=admin_id,
            session_id=session_id,
            receipt=receipt,
            purpose="own_passkey_remove",
            target=passkey_id,
            now=now,
        )
        # The operator lock serialises removals, and each one voids the others' receipts, so
        # the last passkey is never reachable here; the check keeps that true on its own.
        existing = await list_passkeys(session, actor.id)
        if not admin_factors.may_remove(existing, passkey_id):
            raise admin_factors.step_up_required()
        kind = next(row.kind for row in existing if row.id == passkey_id)
        await revoke_operator_sessions_locked(
            session, admin=actor, now=now, reason="passkey_removed", bump_version=True
        )
        await session.execute(
            delete(AdminWebauthnCredential).where(
                AdminWebauthnCredential.id == passkey_id,
                AdminWebauthnCredential.admin_user_id == actor.id,
            )
        )
        await _record_change(
            session, actor, notice="passkey_removed", reason="own_passkey_remove", now=now
        )
    return kind
