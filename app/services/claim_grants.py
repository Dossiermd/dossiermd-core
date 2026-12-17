"""Direct claims require independent permission; invitation inbox proof stays separate."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.claim_grant import ClaimGrant
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.member_link import LinkStatus, MemberLink
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.services.account_acceptance import is_underage
from app.services.dose_schedule import local_today
from app.services.erasure.guard import pending_login_erasure
from app.services.journal import PERSON_RESERVED, journal_claim_blocked
from app.services.share_link import hash_token

CLAIM_UNAVAILABLE = {
    "code": "claim_unavailable",
    "message": (
        "This claim permission is missing or no longer available. "
        "Ask a family owner or admin for a new code."
    ),
}
PERSON_HAS_LOGIN = {
    "code": "person_has_login",
    "message": "This person already has their own login.",
}


def _now() -> datetime:
    return datetime.now(UTC)


def unavailable() -> HTTPException:
    return HTTPException(409, CLAIM_UNAVAILABLE)


def require_claim_age(member: FamilyMember, *, tz: str | None) -> None:
    if (member.birth_date is None and member.birth_year is None) or is_underage(
        member, local_today(tz, _now())
    ):
        raise unavailable()


async def revoke_claim_grants_after_age_change(
    session: AsyncSession,
    member: FamilyMember,
    previous_age: tuple[date | None, int | None],
) -> None:
    """Call under the family lock after demographics validation, before commit."""
    if previous_age != (member.birth_date, member.birth_year):
        await revoke_person_claim_grants(session, family_id=member.family_id, member_id=member.id)


async def lock_claim_actors(
    session: AsyncSession, *, family_id: uuid.UUID, user_ids: set[uuid.UUID]
) -> tuple[dict[uuid.UUID, User], dict[uuid.UUID, Membership]]:
    """Family lock first; serialize credentials in one stable order, then memberships."""
    users = list(
        (
            await session.scalars(
                select(User)
                .where(User.id.in_(user_ids))
                .order_by(User.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    memberships = list(
        (
            await session.scalars(
                select(Membership)
                .where(Membership.family_id == family_id, Membership.user_id.in_(user_ids))
                .order_by(Membership.user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    for user in users:
        if (
            not user.is_active
            or user.email_verified_at is None
            or await session.scalar(select(pending_login_erasure(user.id)))
        ):
            raise unavailable()
    if len(users) != len(user_ids):
        raise unavailable()
    return {u.id: u for u in users}, {m.user_id: m for m in memberships}


async def lock_claim_target(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, *, allow_owned: bool = False
) -> FamilyMember:
    family = await session.get(Family, family_id, populate_existing=True)
    if family is None or family.erasure_requested_at is not None:
        raise HTTPException(404, "person not found in this family")
    target = await session.scalar(
        select(FamilyMember)
        .where(FamilyMember.id == member_id, FamilyMember.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None or target.erasure_requested_at is not None:
        raise HTTPException(404, "person not found in this family")
    if target.user_id is not None and not allow_owned:
        raise HTTPException(409, PERSON_HAS_LOGIN)
    return target


async def require_unlinked_claim(
    session: AsyncSession, target: FamilyMember, claimant_id: uuid.UUID
) -> None:
    if await session.scalar(
        select(MemberLink.id)
        .where(
            MemberLink.status == LinkStatus.confirmed,
            or_(MemberLink.a_member_id == target.id, MemberLink.b_member_id == target.id),
        )
        .limit(1)
    ):
        raise HTTPException(409, "person_linked: this person's record lives in the connected unit.")
    if await journal_claim_blocked(session, target, claimant_id):
        raise HTTPException(409, PERSON_RESERVED)


async def mint_claim_grant(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    issuer: User,
    claimant_user_id: uuid.UUID,
) -> tuple[ClaimGrant, str]:
    issuer_id, version = issuer.id, issuer.token_version
    with session.no_autoflush:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        users, memberships = await lock_claim_actors(
            session, family_id=family_id, user_ids={issuer_id, claimant_user_id}
        )
        if users[issuer_id].token_version != version:
            raise HTTPException(401, "session expired, sign in again")
        if issuer_id not in memberships or memberships[issuer_id].role not in (
            Role.owner,
            Role.admin,
        ):
            raise HTTPException(403, "requires owner/admin role")
        target = await lock_claim_target(session, family_id, member_id)
        if (
            issuer_id == claimant_user_id
            or claimant_user_id not in memberships
            or memberships[claimant_user_id].role == Role.viewer
        ):
            raise unavailable()
        require_claim_age(target, tz=users[claimant_user_id].timezone)
        await require_unlinked_claim(session, target, claimant_user_id)
        token = secrets.token_urlsafe(32)
        grant = ClaimGrant(
            family_id=family_id,
            member_id=member_id,
            issuer_user_id=issuer_id,
            claimant_user_id=claimant_user_id,
            token_hash=hash_token(token),
            expires_at=_now() + timedelta(hours=24),
        )
        session.add(grant)
    await session.flush()
    return grant, token


async def lock_claim_grant(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    claimant: User,
    token: str | None,
) -> ClaimGrant:
    claimant_id, version = claimant.id, claimant.token_version
    with session.no_autoflush:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Read only the issuer id before ordering the credential locks; no authority cached here.
        predicate = (
            ClaimGrant.token_hash == hash_token(token or ""),
            ClaimGrant.family_id == family_id,
            ClaimGrant.member_id == member_id,
            ClaimGrant.claimant_user_id == claimant_id,
        )
        issuer_id = await session.scalar(select(ClaimGrant.issuer_user_id).where(*predicate))
        users, memberships = await lock_claim_actors(
            session,
            family_id=family_id,
            user_ids={claimant_id, issuer_id} if issuer_id else {claimant_id},
        )
        if users[claimant_id].token_version != version:
            raise HTTPException(401, "session expired, sign in again")
        await lock_claim_target(session, family_id, member_id)
        if (
            not token
            or not issuer_id
            or issuer_id == claimant_id
            or claimant_id not in memberships
            or memberships[claimant_id].role == Role.viewer
            or issuer_id not in memberships
            or memberships[issuer_id].role not in (Role.owner, Role.admin)
        ):
            raise unavailable()
        # Reserve every current placeholder before the grant row, even for direct service calls.
        await session.scalars(
            select(FamilyMember)
            .where(
                FamilyMember.family_id == family_id,
                FamilyMember.user_id == claimant_id,
            )
            .order_by(FamilyMember.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        grant = await session.scalar(
            select(ClaimGrant)
            .where(*predicate)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            grant is None
            or grant.consumed_at is not None
            or grant.revoked_at is not None
            or grant.expires_at.replace(tzinfo=UTC) <= _now()
        ):
            raise unavailable()
        return grant


async def revoke_person_claim_grants(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID
) -> int:
    result = await session.scalars(
        update(ClaimGrant)
        .where(
            ClaimGrant.family_id == family_id,
            ClaimGrant.member_id == member_id,
            ClaimGrant.consumed_at.is_(None),
            ClaimGrant.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
        .returning(ClaimGrant.id)
    )
    # nosemgrep: len-all-count -- counts the rows an UPDATE ... RETURNING changed
    return len(result.all())
