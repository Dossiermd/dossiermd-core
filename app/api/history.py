"""Sharing policy + the aggregated family-history view.

``family-history`` is the clinical payoff: a unit's incoming hereditary shares,
decrypted, with provenance and (where computable) the degree of relatedness — so
a clinician treating someone can see "paternal uncle has condition X, shared on
<date>." Reading it decrypts each share through the boundary and is audited.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    refresh_current_user,
    require_family_access,
    require_family_admin,
)
from app.models.audit import AuditAction
from app.models.family import FamilyMember, Membership, Role
from app.models.policy import SharingPolicy
from app.models.schedule import Notification
from app.models.share import SharedRecord, ShareStatus
from app.realtime import publish_change
from app.schemas import (
    FamilyHistoryEntry,
    FamilyHistoryResponse,
    SharingPolicyOut,
    SharingPolicyUpdate,
)
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.locks import acquire_family_crypto_lock
from app.services.family_tree import AssembledTree, assemble_connected_tree
from app.services.members import get_member
from app.services.propagation import get_or_create_policy
from app.services.recent_auth import recent_auth_required, require_sharing_auth
from app.services.record_onset import payload_onset_fields
from app.services.sharing import read_shared, shared_record_date_fields

router = APIRouter(prefix="/families/{family_id}", tags=["family-history"])


def _relatedness_known(tree: AssembledTree, logical_id: uuid.UUID | None) -> bool:
    """Is the source person's relatedness to the root KNOWN? Yes when they have a blood
    degree, or when a recorded relationship path reaches them in a COMPLETE tree — then a
    missing degree means "not a close blood relative". Unknown otherwise: not in the tree
    (unlinked share), loaded but nobody recorded how they're related, or a tree cut at the
    linked-family budget, where the unloaded part might hold a blood path."""
    return logical_id is not None and (
        logical_id in tree.degrees or (not tree.truncated and logical_id in tree.generations)
    )


@router.get("/sharing-policy", response_model=SharingPolicyOut)
async def get_policy(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SharingPolicy:
    return await get_or_create_policy(session, family_id)


# What a family without a stored policy row runs under (``SharingPolicy`` column defaults).
_DEFAULT_POLICY = {"enabled": True, "only_hereditary": True, "max_degree": 1}


def _widens(current: dict[str, Any], changes: dict[str, Any]) -> bool:
    """Does this change send more records, or send them further? Turning
    auto-share on, clearing hereditary-only and raising the degree all do; anything else,
    including resending the stored values, narrows or keeps the reach."""
    return (
        (changes.get("enabled") is True and not current["enabled"])
        or (changes.get("only_hereditary") is False and current["only_hereditary"])
        or ("max_degree" in changes and changes["max_degree"] > current["max_degree"])
    )


def _audit_value(value: bool | int) -> str:
    return str(value) if type(value) is int else "on" if value else "off"


async def _notify_owners(session: AsyncSession, family_id: uuid.UUID, policy_id: uuid.UUID) -> None:
    """A bell row for each owner login, user-scoped like the security notices: clients compose
    the fixed copy ("Automatic family sharing now reaches further"). One unread row each."""
    owners = list(
        await session.scalars(
            select(Membership.user_id).where(
                Membership.family_id == family_id, Membership.role == Role.owner
            )
        )
    )
    if not owners:
        return
    await session.execute(
        delete(Notification).where(
            Notification.family_id == family_id,
            Notification.kind == "sharing_policy",
            Notification.read_at.is_(None),
        )
    )
    people = list(
        await session.scalars(
            select(FamilyMember)
            .where(FamilyMember.family_id == family_id)
            .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
        )
    )
    today = datetime.datetime.now(datetime.UTC).date()
    for user_id in owners:
        person = next((p for p in people if p.user_id == user_id), people[0] if people else None)
        if person is not None:
            session.add(
                Notification(
                    family_id=family_id,
                    kind="sharing_policy",
                    user_id=user_id,
                    member_id=person.id,
                    source_record_id=policy_id,
                    due_on=today,
                )
            )


@router.put("/sharing-policy", response_model=SharingPolicyOut, responses=SHARING_RESPONSES)
async def update_policy(
    family_id: uuid.UUID,
    req: SharingPolicyUpdate,
    request: Request,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SharingPolicy:
    changes = req.model_dump(exclude_unset=True)
    stored = await session.scalar(select(SharingPolicy).where(SharingPolicy.family_id == family_id))
    before = (
        _DEFAULT_POLICY
        if stored is None
        else {key: getattr(stored, key) for key in _DEFAULT_POLICY}
    )
    # Widening the policy hands future records outward as surely as one record share, so it
    # needs the same proof. Waits on Redis, so it precedes the lock.
    sharing_proved = False
    if _widens(before, changes):
        await require_sharing_auth(request, current, session, redis, family_id)
        sharing_proved = True
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_family_admin(family_id, current, session)
    policy = await get_or_create_policy(session, family_id)
    await session.refresh(policy)
    widened = _widens({key: getattr(policy, key) for key in _DEFAULT_POLICY}, changes)
    if widened and not sharing_proved:
        raise recent_auth_required("sharing")  # changed since the unlocked look
    for field, value in changes.items():
        old = getattr(policy, field)
        if old == value:
            continue
        setattr(policy, field, value)
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=str(current.user_id),
            action=AuditAction.sharing_policy_update,
            family_id=family_id,
            resource=str(policy.id),
            reason=f"{field}: {_audit_value(old)} -> {_audit_value(value)}",
        )
    if widened:
        await _notify_owners(session, family_id, policy.id)
    await session.commit()
    await session.refresh(policy)
    if widened:
        await publish_change(redis, family_id, "notifications")
    return policy


@router.get("/family-history", response_model=FamilyHistoryResponse)
async def family_history(
    family_id: uuid.UUID,
    root_member_id: uuid.UUID | None = Query(
        default=None,
        description=(
            "Whose perspective degrees are counted from; defaults to the caller's own person."
        ),
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> FamilyHistoryResponse:
    # Check the requested root against the PATH family before any share is read, decrypted
    # or audited. A foreign id and a nonexistent one get the same 404 (no existence oracle).
    root_member: FamilyMember | None = None
    if root_member_id is not None:
        root_member = await get_member(
            session, family_id, root_member_id, detail="root member not in this unit"
        )

    shares = list(
        (
            await session.execute(
                select(SharedRecord).where(
                    SharedRecord.recipient_family_id == family_id,
                    SharedRecord.status == ShareStatus.active,
                )
            )
        ).scalars()
    )

    # A connected tree from the chosen person (default: the caller's own person record)
    # lets us label degrees.
    if root_member is None:
        mine = list(
            (
                await session.execute(
                    select(FamilyMember).where(
                        FamilyMember.family_id == family_id,
                        FamilyMember.user_id == current.user.id,
                    )
                )
            ).scalars()
        )
        root_member = next((m for m in mine if m.is_self), None) or (mine[0] if mine else None)
    tree = None
    if root_member is not None:
        tree = await assemble_connected_tree(session, family_id, root_member.id)

    entries: list[FamilyHistoryEntry] = []
    from app.services.private_egress import lock_source_egress_families

    await lock_source_egress_families(
        session,
        family_id=family_id,
        sources=(),
        source_family_ids=frozenset(s.owner_family_id for s in shares),
        shared=True,
    )
    for shared in shares:
        try:
            payload = await read_shared(session, shared, current.principal)
        except PermissionError:
            continue
        if not payload.get("is_hereditary"):
            continue  # family history surfaces hereditary conditions
        degree = None
        linked_member_id = None
        relatedness_known = False
        if tree is not None and shared.source_member_id in tree.logical_of:
            logical = tree.logical_of[shared.source_member_id]
            degree = tree.degrees.get(logical)
            relatedness_known = _relatedness_known(tree, logical)
            # The viewing unit's own member for this logical person (if linked here),
            # so the client can open a profile it actually has access to.
            linked_member_id = next(
                (
                    mid
                    for mid, m in tree.members.items()
                    if m.family_id == family_id and tree.logical_of.get(mid) == logical
                ),
                None,
            )
        provenance = payload.get("provenance", {})
        entries.append(
            FamilyHistoryEntry(
                shared_id=shared.id,
                owner_family_id=shared.owner_family_id,
                owner_family_name=provenance.get("owner_family_name"),
                source_member_id=shared.source_member_id,
                source_member_name=provenance.get("source_member_name"),
                linked_member_id=linked_member_id,
                degree=degree,
                relatedness_known=relatedness_known,
                record_type=payload["record_type"],
                title=payload["title"],
                body=payload["body"],
                # Day / year / unknown; a pre-precision share reads its actual day.
                **shared_record_date_fields(payload),
                **payload_onset_fields(payload),
                inheritance_pattern=payload["inheritance_pattern"],
                shared_at=provenance.get("shared_at", ""),
            )
        )
    return FamilyHistoryResponse(entries=entries)
