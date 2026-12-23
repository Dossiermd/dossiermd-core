"""Operator session assurance, revocation and security notices.

All functions run inside the caller's transaction; the caller commits. The caller holds
the operator row lock before calling; these never take a browser-context lock afterwards.
A browser-context lock, when one is taken, comes BEFORE the operator lock:
``complete_operator_enrollment_locked`` (``admin_factors.py``) locks the caller's browser
context (``_lock_context``) and only then the operator (``lock_operator``). The passkey-add
finalizer (``admin_account.py``) does the same, with the caller's own chain before the challenge.
Lock order: [browser context] -> operator (``FOR NO KEY UPDATE``, held by the caller) ->
the challenge and then capability row a finalizer locks
(``complete_operator_enrollment_locked``) -> admin sessions (UUID order) -> their refresh
credentials -> the operator's agent keys; the assurance/receipt/challenge/capability deletes
and updates come last.
"""

from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import operator_agents
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminSecurityNotice,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminUser
from app.models.auth_session import AuthSession
from app.security.browser_transport import session_error
from app.services import sessions as core

NOTICE_KINDS = frozenset(
    {
        "signin",
        "refresh_reuse",
        "factor_reset",
        "role_change",
        "password_change",
        "passkey_added",
        "passkey_removed",
        "phone_added",
    }
)
_EVENT_KEY = re.compile(r"[a-z_]{1,32}:[0-9a-f-]{36}")


async def lock_operator(session: AsyncSession, admin_id: UUID) -> AdminUser | None:
    """Fresh operator row under the session core's admin lock strength (FOR NO KEY UPDATE)."""
    return (
        await session.execute(
            select(AdminUser)
            .where(AdminUser.id == admin_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def revoke_operator_sessions_locked(
    session: AsyncSession, *, admin: AdminUser, now: datetime, reason: str, bump_version: bool
) -> None:
    """Revoke every admin chain plus pending operator proofs; the account is already locked.

    ``bump_version`` advances ``token_version`` exactly once (credential, role, activation or
    factor changes). Targeted logout/reuse stays chain-scoped in the session core.
    """
    __tracebackhide__ = True
    now = core._utc(now)
    chains = list(
        (
            await session.scalars(
                select(AuthSession)
                .where(AuthSession.realm == "admin", AuthSession.admin_user_id == admin.id)
                .order_by(AuthSession.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    await core._revoke_chains_locked(session, chains, now, reason)
    # Agent keys derive from these chains: an extension that issues them
    # ends them now rather than at their next use, so the console never lists a dead key as
    # live. After the chains, the admin -> chain -> key order an agent's act tool takes its
    # share locks in.
    for agent in operator_agents():
        await agent.on_operator_sessions_revoked(
            session, admin.id, now, "admin_changed" if bump_version else "session_ended"
        )
    await session.execute(
        delete(AdminSessionAssurance).where(AdminSessionAssurance.admin_user_id == admin.id)
    )
    await session.execute(
        delete(AdminStepUpReceipt).where(
            AdminStepUpReceipt.admin_user_id == admin.id, AdminStepUpReceipt.consumed_at.is_(None)
        )
    )
    await session.execute(
        delete(AdminWebauthnChallenge).where(
            AdminWebauthnChallenge.admin_user_id == admin.id,
            AdminWebauthnChallenge.consumed_at.is_(None),
        )
    )
    await session.execute(
        update(AdminEnrollmentCapability)
        .where(
            AdminEnrollmentCapability.admin_user_id == admin.id,
            AdminEnrollmentCapability.consumed_at.is_(None),
            AdminEnrollmentCapability.revoked_at.is_(None),
        )
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    if bump_version:
        admin.token_version += 1
    await session.flush()


async def validate_operator_assurance_locked(
    session: AsyncSession, *, chain: AuthSession, admin: AdminUser, now: datetime
) -> AdminSessionAssurance:
    """Fresh UV assurance for a locked admin chain; refusal is a fixed 401 ``revoked``."""
    __tracebackhide__ = True
    assurance = (
        await session.execute(
            select(AdminSessionAssurance)
            .where(AdminSessionAssurance.session_id == chain.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    credential = (
        await session.get(AdminWebauthnCredential, assurance.credential_id, populate_existing=True)
        if assurance is not None
        else None
    )
    if (
        assurance is None
        or credential is None
        or chain.realm != "admin"
        or chain.revoked_at is not None
        or chain.admin_user_id != admin.id
        or assurance.admin_user_id != admin.id
        or credential.admin_user_id != admin.id
        or not admin.is_active
        or assurance.token_version != admin.token_version
        or chain.token_version != admin.token_version
        or core._utc(assurance.uv_verified_at) > core._utc(now)
    ):
        raise session_error(401, "revoked")
    return assurance


async def record_operator_notice_locked(
    session: AsyncSession,
    *,
    admin_id: UUID,
    session_id: UUID | None,
    kind: str,
    event_key: str,
    now: datetime,
) -> None:
    """Durable, idempotent in-console notice; mail (budgeted) is sent only after commit."""
    if kind not in NOTICE_KINDS or _EVENT_KEY.fullmatch(event_key) is None:
        raise ValueError("invalid operator notice")
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    await session.execute(
        insert(AdminSecurityNotice)
        .values(
            id=uuid4(),
            admin_user_id=admin_id,
            session_id=session_id,
            event_key=event_key,
            kind=kind,
            created_at=core._utc(now),
        )
        .on_conflict_do_nothing(index_elements=[AdminSecurityNotice.event_key])
    )


RESTORE_INVALIDATION_BATCH = 100


async def _holds_transient_authority(session: AsyncSession, admin_id: UUID) -> bool:
    checks = (
        select(AuthSession.id).where(
            AuthSession.realm == "admin",
            AuthSession.admin_user_id == admin_id,
            AuthSession.revoked_at.is_(None),
        ),
        select(AdminStepUpReceipt.id).where(
            AdminStepUpReceipt.admin_user_id == admin_id, AdminStepUpReceipt.consumed_at.is_(None)
        ),
        select(AdminWebauthnChallenge.id).where(
            AdminWebauthnChallenge.admin_user_id == admin_id,
            AdminWebauthnChallenge.consumed_at.is_(None),
        ),
        select(AdminEnrollmentCapability.id).where(
            AdminEnrollmentCapability.admin_user_id == admin_id,
            AdminEnrollmentCapability.consumed_at.is_(None),
            AdminEnrollmentCapability.revoked_at.is_(None),
        ),
        select(AdminWebauthnCredential.id).where(
            AdminWebauthnCredential.admin_user_id == admin_id,
            AdminWebauthnCredential.kind == "phone",
        ),
    )
    for check in checks:
        if await session.scalar(check.limit(1)) is not None:
            return True
    return False


async def invalidate_restored_operator_auth_locked(session: AsyncSession, *, now: datetime) -> int:
    """After a whole-database restore: revoke every still-live operator
    chain, receipt, challenge and enrollment capability, and unpair every phone (a restored row
    may be a lost phone that was removed since, and a phone signs in without the password).
    Operators in UUID keyset batches
    of 100, each under its own lock; one commit and one fixed audit row per batch. Enrolled
    public credentials and the bootstrap marker are kept. Idempotent: a rerun finds
    nothing live and returns 0. Never called from per-family restore or API startup."""
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction

    core._require_clean(session)
    now = core._utc(now)
    total = 0
    after: UUID | None = None
    while True:
        query = select(AdminUser.id).order_by(AdminUser.id).limit(RESTORE_INVALIDATION_BATCH)
        if after is not None:
            query = query.where(AdminUser.id > after)
        ids = list((await session.scalars(query)).all())
        if not ids:
            await session.rollback()
            return total
        after = ids[-1]
        invalidated = 0
        for admin_id in ids:
            admin = await lock_operator(session, admin_id)
            if admin is None or not await _holds_transient_authority(session, admin_id):
                continue
            await revoke_operator_sessions_locked(
                session, admin=admin, now=now, reason="restore_invalidated", bump_version=False
            )
            await session.execute(
                delete(AdminWebauthnCredential).where(
                    AdminWebauthnCredential.admin_user_id == admin_id,
                    AdminWebauthnCredential.kind == "phone",
                )
            )
            invalidated += 1
        if invalidated:
            await record_audit(
                session,
                actor_type=ActorType.system,
                actor_id="operator-cli",
                action=AuditAction.admin_account_update,
                resource=f"restore-invalidation:{invalidated}",
                reason="restored_operator_auth_invalidated",
            )
        await session.commit()
        total += invalidated
