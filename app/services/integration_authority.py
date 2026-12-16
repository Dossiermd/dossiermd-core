"""Metadata-only, current authority for a stored connector actor."""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.integration import Integration
from app.models.user import User
from app.services.erasure.guard import pending_erasure_predicate
from app.services.feature_flags import POLICY_DENIED

RECONNECT_MESSAGE = "Reconnect this connection to continue syncing."


async def family_actor_allowed(
    session: AsyncSession, *, user_id: uuid.UUID | None, family_id: uuid.UUID, write: bool
) -> bool:
    if user_id is None:
        return False
    roles = (Role.owner, Role.admin, Role.member) if write else tuple(Role)
    with session.no_autoflush:
        return (
            await session.scalar(
                select(Membership.id)
                .join(User, User.id == Membership.user_id)
                .join(Family, Family.id == Membership.family_id)
                .where(
                    Membership.user_id == user_id,
                    Membership.family_id == family_id,
                    Membership.role.in_(roles),
                    User.is_active.is_(True),
                    Family.erasure_requested_at.is_(None),
                    ~select(ErasureRequest.id)
                    .where(
                        ErasureRequest.completed_at.is_(None),
                        or_(
                            (ErasureRequest.scope == "login")
                            & (ErasureRequest.target_user_id == user_id),
                            (ErasureRequest.scope == "family")
                            & (ErasureRequest.target_family_id == family_id),
                        ),
                    )
                    .exists(),
                )
            )
            is not None
        )


async def subject_live(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    user_id: uuid.UUID | None = None,
) -> bool:
    # The one L9 pending-erasure definition (app/services/erasure/guard.py).
    query = select(FamilyMember.id).where(
        FamilyMember.id == member_id,
        FamilyMember.family_id == family_id,
        ~pending_erasure_predicate(family_id=family_id, member_id=member_id),
    )
    if user_id is not None:
        query = query.where(FamilyMember.user_id == user_id)
    with session.no_autoflush:
        return await session.scalar(query) is not None


async def current_integration_actor(
    session: AsyncSession, integration: Integration, *, allow_policy_paused: bool = False
) -> uuid.UUID | None:
    with session.no_autoflush:
        row = (
            await session.execute(
                select(
                    Integration.connected_by_user_id,
                    Integration.family_id,
                    Integration.member_id,
                    Integration.status,
                    Integration.last_error,
                    Integration.provider,
                ).where(Integration.id == integration.id)
            )
        ).one_or_none()
    if row is None or row.connected_by_user_id is None:
        return None
    if row.status == "disabled" and not (allow_policy_paused and row.last_error == POLICY_DENIED):
        return None
    # A stale in-flight pull cannot adopt a new reconnect's actor.
    actor = row.connected_by_user_id
    if actor != integration.connected_by_user_id:
        return None
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
    from app.services.integration_registry import flag_key

    if not (
        await evaluate_target_policy(
            session,
            PolicyActor(actor),
            row.family_id,
            flag_key(row.provider),
            PolicyAction("execute", "integration"),
        )
    ).allowed:
        return None
    if not await subject_live(session, family_id=row.family_id, member_id=row.member_id):
        return None
    return actor


async def lock_integration_actor(
    session: AsyncSession, integration: Integration, *, resume_policy_pause: bool = False
) -> uuid.UUID | None:
    """Freeze families before the grant row; never let a stale pull adopt a reconnect.

    Only an explicit, reauthorized Sync request may resume a policy-paused grant.
    Actorless/restored grants still require reconnect; workers never opt into resume.
    """
    from app.services.profile_sync import lock_profile_families

    iid, family_id, member_id = integration.id, integration.family_id, integration.member_id
    expected_actor, expected_credentials = (
        integration.connected_by_user_id,
        integration.credentials_ciphertext,
    )
    with session.no_autoflush:
        locking_actor = (
            await session.scalar(select(User.id).where(User.id == expected_actor))
            if expected_actor is not None
            else None
        )
    try:
        await lock_profile_families(
            session, source_family_ids={family_id}, acting_user_id=locking_actor
        )
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        # The login disappeared while waiting. The source family is already locked;
        # only a now-unattributed grant may be disabled below, never authorized.
    row = await session.scalar(
        select(Integration)
        .where(Integration.id == iid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.family_id != family_id or row.member_id != member_id:
        return None
    if (
        row.connected_by_user_id != expected_actor
        or row.credentials_ciphertext != expected_credentials
    ):
        if row.connected_by_user_id is None and row.credentials_ciphertext == expected_credentials:
            row.status = "disabled"
            row.last_error = POLICY_DENIED
        return None
    actor = await current_integration_actor(session, row, allow_policy_paused=resume_policy_pause)
    if actor is None:
        row.status = "disabled"
        row.last_error = POLICY_DENIED
    elif resume_policy_pause and row.status == "disabled":
        row.status = "active"
        row.last_error = None
        await session.flush()
    return actor
