"""Prepare orphaned-login recovery material before erasure acquires any locks."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import FamilyMember, Membership
from app.models.user import User
from app.security import recovery
from app.security.boundary import recovery_preparation_engine, require_recovery_preparation_phase
from app.security.locks import acquire_family_crypto_locks
from app.services.inbound_mail.retention import _user_family_ids, lock_user_inbound_families

_SCOPE = "erasure_reprovision_preparation"


@dataclass
class ErasurePreparation:
    families: set[uuid.UUID]
    materials: dict[uuid.UUID, recovery.PreparedRecoveryWrap]

    def for_user(self, user_id: uuid.UUID) -> recovery.PreparedRecoveryWrap:
        try:
            return self.materials[user_id]
        except KeyError:
            from app.services.erasure.cut import MembershipChangedError

            raise MembershipChangedError from None


async def _candidate_users(
    session: AsyncSession, families: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    with session.no_autoflush:
        return set(
            await session.scalars(
                select(Membership.user_id)
                .where(Membership.family_id.in_(families))
                .union(
                    select(FamilyMember.user_id).where(
                        FamilyMember.family_id.in_(families), FamilyMember.user_id.is_not(None)
                    )
                )
            )
        )


@asynccontextmanager
async def prepare_erasure(
    session: AsyncSession,
    *,
    family_ids: Collection[uuid.UUID] = (),
    user_id: uuid.UUID | None = None,
    closing_login: bool = False,
) -> AsyncIterator[ErasurePreparation]:
    """Discover once, prepare, lock the complete set, then fence before any cut.

    Nested cuts reuse their adapter's preparation. Its owner closes both used and
    unused material on success, refusal, rollback or cancellation.
    """
    existing = session.info.get(_SCOPE)
    if existing is not None:
        if not set(family_ids) <= existing.families:
            from app.services.erasure.cut import MembershipChangedError

            raise MembershipChangedError
        yield existing
        return
    if not closing_login:
        require_recovery_preparation_phase(session)
    families = set(family_ids) | await _user_family_ids(session, user_id)
    candidates = await _candidate_users(session, families)
    preparation = ErasurePreparation(families, {})
    try:
        # A login cut deactivates its only possible orphan before child cuts.
        for candidate in sorted(candidates) if not closing_login else ():
            preparation.materials[candidate] = await recovery.prepare_recovery_wrap(
                uuid.uuid4(), family_engine=recovery_preparation_engine(session)
            )
        complete = families | {material.family_id for material in preparation.materials.values()}
        if user_id is None:
            await acquire_family_crypto_locks(session, complete)
        else:
            await lock_user_inbound_families(session, user_id, additional_family_ids=complete)
        if (
            await _candidate_users(session, families) != candidates
            or not await _user_family_ids(session, user_id) <= families
        ):
            from app.services.erasure.cut import MembershipChangedError

            raise MembershipChangedError
        # Freeze candidates before testing whether detachment leaves them orphaned;
        # unit creation/join serializes on the same login row.
        if candidates and not closing_login:
            await session.execute(
                select(User)
                .where(User.id.in_(candidates))
                .order_by(User.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        session.info[_SCOPE] = preparation
        yield preparation
    finally:
        if session.info.get(_SCOPE) is preparation:
            session.info.pop(_SCOPE, None)
        for material in preparation.materials.values():
            material.close()
