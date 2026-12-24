"""Cross-unit member-link endpoints: propose, confirm, remove, list.

A link is the identity bridge between two connected units' people. It needs an
accepted ``UnitConnection``; admin (owner/admin) of the relevant side is required
to propose, confirm, or remove.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Collection, Mapping

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    user_can_write,
    user_is_admin,
    user_is_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.exercise import WorkoutRoutine
from app.models.family import FamilyMember
from app.models.member_link import ACTIVE_LINK_STATUSES, LinkStatus, MemberLink
from app.models.schedule import Notification
from app.realtime import publish_change
from app.schemas import (
    LinkCandidateOut,
    MemberLinkConfirm,
    MemberLinkOut,
    MemberLinkPropose,
    RoutineCopy,
    RoutineOut,
)
from app.services.connection_authority import lock_connection_sides, require_bridge_admin
from app.services.exercise import create_routine
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.integration_authority import family_actor_allowed
from app.services.members import family_names, get_member, require_member_present

router = APIRouter(tags=["links"])


async def _publish_links(redis, conn: UnitConnection, *, notify: uuid.UUID | None = None) -> None:
    """Tell both units' channels their links changed (live UI), and optionally
    nudge `notify`'s notifications channel. Also refreshes `members`/`tree` so the
    "Linked" badge and connected tree update live when a link is confirmed/removed."""
    for fid in (conn.requester_family_id, conn.addressee_family_id):
        await publish_change(redis, fid, "links")
        await publish_change(redis, fid, "members")
        await publish_change(redis, fid, "tree")
    if notify is not None:
        await publish_change(redis, notify, "notifications")


async def _clear_link_notification(
    session: AsyncSession, link_id: uuid.UUID, family_id: uuid.UUID
) -> None:
    """Mark the pending 'link_request' notification (if any) for this link read."""
    rows = (
        await session.execute(
            select(Notification).where(
                Notification.family_id == family_id,
                Notification.source_record_id == link_id,
                Notification.kind == "link_request",
                Notification.read_at.is_(None),
            )
        )
    ).scalars()
    for n in rows:
        n.read_at = datetime.datetime.now(tz=datetime.UTC)


async def _accepted_connection(session: AsyncSession, connection_id: uuid.UUID) -> UnitConnection:
    conn = await session.get(UnitConnection, connection_id)
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    if conn.status != ConnectionStatus.accepted:
        raise HTTPException(status.HTTP_409_CONFLICT, "connection is not accepted")
    return conn


async def _member_in(
    session: AsyncSession, member_id: uuid.UUID, family_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id, detail="member not found in that unit")
    return member


async def _own_names(
    session: AsyncSession, user_id: uuid.UUID, links: Collection[MemberLink]
) -> dict[uuid.UUID, str]:
    """The names on the caller's own side of these links. The other family's sealed names stay
    closed: a request carries one family's key."""
    sides: dict[uuid.UUID, set[uuid.UUID]] = {}
    for link in links:
        sides.setdefault(link.a_family_id, set()).add(link.a_member_id)
        sides.setdefault(link.b_family_id, set()).update(
            m for m in (link.b_member_id, link.suggested_b_member_id) if m
        )
    names: dict[uuid.UUID, str] = {}
    for family_id, member_ids in sides.items():
        if member_ids and await user_is_member(session, user_id, family_id):
            names |= await family_names(session, family_id, member_ids)
    return names


async def _link_out(
    session: AsyncSession, link: MemberLink, names: Mapping[uuid.UUID, str]
) -> MemberLinkOut:
    """``names`` are the caller's own family's (:func:`_own_names`)."""
    a = await session.get(FamilyMember, link.a_member_id)
    b = await session.get(FamilyMember, link.b_member_id) if link.b_member_id else None
    sug = (
        await session.get(FamilyMember, link.suggested_b_member_id)
        if link.suggested_b_member_id
        else None
    )
    return MemberLinkOut(
        id=link.id,
        connection_id=link.connection_id,
        status=link.status,
        a_family_id=link.a_family_id,
        a_member_id=link.a_member_id,
        a_member_name=names.get(a.id, a.display_name) if a else "(unknown)",
        b_family_id=link.b_family_id,
        b_member_id=link.b_member_id,
        b_member_name=names.get(b.id, b.display_name) if b else None,
        suggested_member_id=sug.id if sug else None,
        suggested_member_name=names.get(sug.id, sug.display_name) if sug else None,
    )


async def _active_links_for(session: AsyncSession, connection_id: uuid.UUID) -> list[MemberLink]:
    return list(
        (
            await session.execute(
                select(MemberLink).where(
                    MemberLink.connection_id == connection_id,
                    MemberLink.status.in_(ACTIVE_LINK_STATUSES),
                )
            )
        ).scalars()
    )


@router.post(
    "/connections/{connection_id}/links",
    response_model=MemberLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def propose_link(
    connection_id: uuid.UUID,
    req: MemberLinkPropose,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    conn = await lock_connection_sides(session, connection_id)
    member = await session.get(FamilyMember, req.member_id)
    if member is None or not conn.involves(member.family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "member is not in either connected unit")
    # The proposer must administer the unit that owns the offered member.
    await require_bridge_admin(session, current.user.id, member.family_id)
    await _accepted_connection(session, connection_id)
    member = await get_member(session, member.family_id, req.member_id)

    a_family = member.family_id
    b_family = conn.other_family(a_family)
    for link in await _active_links_for(session, connection_id):
        if req.member_id in (link.a_member_id, link.b_member_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "member already has an active link here")

    # Optional: the proposer's suggested counterpart in the other unit (must be a
    # member there). It only pre-fills the confirmer's choice — it never confirms.
    # The other family's person: a Tier-0 existence check, since its names may sit under a
    # key only that family's devices hold (ADR-0061).
    if req.suggested_member_id is not None:
        await require_member_present(
            session,
            b_family,
            req.suggested_member_id,
            detail="suggested person is not in the connected unit",
        )

    link = MemberLink(
        connection_id=connection_id,
        a_family_id=a_family,
        a_member_id=req.member_id,
        b_family_id=b_family,
        suggested_b_member_id=req.suggested_member_id,
        status=LinkStatus.pending,
    )
    session.add(link)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.link_propose,
        family_id=a_family,
        resource=str(link.id),
    )
    # Notify the other unit so it appears in their bell + Connections page live.
    b_self = (
        (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == b_family)
                .order_by(FamilyMember.is_self.desc())
            )
        )
        .scalars()
        .first()
    )
    if b_self is not None:
        session.add(
            Notification(
                family_id=b_family,
                member_id=b_self.id,
                kind="link_request",
                source_record_id=link.id,
                due_on=datetime.date.today(),
            )
        )
    out = await _link_out(session, link, await _own_names(session, current.user.id, [link]))
    await session.commit()
    await _publish_links(redis, conn, notify=b_family)
    return out


@router.post("/links/{link_id}/confirm", response_model=MemberLinkOut)
async def confirm_link(
    link_id: uuid.UUID,
    req: MemberLinkConfirm,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    link = await session.get(MemberLink, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    conn = await lock_connection_sides(session, link.connection_id)
    link = await session.scalar(
        select(MemberLink)
        .where(MemberLink.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None:
        raise HTTPException(404, "link not found")
    # Prove the local confirmer before revealing the ceremony state.
    await require_bridge_admin(session, current.user.id, link.b_family_id)
    if link.status != LinkStatus.pending:
        raise HTTPException(status.HTTP_409_CONFLICT, f"link is {link.status.value}")
    # The underlying connection must still be accepted — never confirm a link onto a connection
    # that was revoked/rejected after the link was proposed (it would be a confirmed-but-dead
    # link the tree/propagation ignore). Revoke already removes such links; this is the guard
    # against any race that leaves a pending link on a non-accepted connection.
    await _accepted_connection(session, link.connection_id)
    # The proposer's person belongs to the other family: check it exists from Tier-0 columns
    # only (its names may sit under a key only that family's devices hold; ADR-0061).
    await require_member_present(
        session, link.a_family_id, link.a_member_id, detail="member not found in that unit"
    )
    await _member_in(session, req.member_id, link.b_family_id)

    for other in await _active_links_for(session, link.connection_id):
        if other.id != link.id and req.member_id in (other.a_member_id, other.b_member_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "member already has an active link here")

    link.b_member_id = req.member_id
    link.confirmed_by_user_id = current.user.id
    link.status = LinkStatus.confirmed
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.link_confirm,
        family_id=link.b_family_id,
        resource=str(link.id),
        reason="confirmed",
    )
    await _clear_link_notification(session, link.id, link.b_family_id)
    # Tell the proposer (a_family) their proposed link was confirmed.
    a_self = (
        (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == link.a_family_id)
                .order_by(FamilyMember.is_self.desc())
            )
        )
        .scalars()
        .first()
    )
    if a_self is not None:
        session.add(
            Notification(
                family_id=link.a_family_id,
                member_id=a_self.id,
                kind="link_confirmed",
                source_record_id=link.id,
                due_on=datetime.date.today(),
            )
        )
    out = await _link_out(session, link, await _own_names(session, current.user.id, [link]))
    conn = await session.get(UnitConnection, link.connection_id)
    await session.commit()
    if conn:
        await _publish_links(redis, conn, notify=link.b_family_id)
        await publish_change(redis, link.a_family_id, "notifications")
    return out


@router.post("/links/{link_id}/remove", response_model=MemberLinkOut)
async def remove_link(
    link_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    """Either side's admin may sever the identity link."""
    link = await session.get(MemberLink, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    conn = await lock_connection_sides(session, link.connection_id)
    link = await session.scalar(
        select(MemberLink)
        .where(MemberLink.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None:
        raise HTTPException(404, "link not found")
    admin_a = await user_is_admin(
        session, current.user.id, link.a_family_id
    ) and await family_actor_allowed(
        session, user_id=current.user.id, family_id=link.a_family_id, write=True
    )
    admin_b = await user_is_admin(
        session, current.user.id, link.b_family_id
    ) and await family_actor_allowed(
        session, user_id=current.user.id, family_id=link.b_family_id, write=True
    )
    if not (admin_a or admin_b):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    if link.status not in ACTIVE_LINK_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, f"link is {link.status.value}")
    link.status = LinkStatus.removed
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.link_remove,
        family_id=link.a_family_id if admin_a else link.b_family_id,
        resource=str(link.id),
    )
    await _clear_link_notification(session, link.id, link.b_family_id)
    out = await _link_out(session, link, await _own_names(session, current.user.id, [link]))
    conn = await session.get(UnitConnection, link.connection_id)
    await session.commit()
    if conn:
        await _publish_links(redis, conn, notify=link.b_family_id)
    return out


@router.get("/connections/{connection_id}/links", response_model=list[MemberLinkOut])
async def list_links(
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[MemberLinkOut]:
    conn = await session.get(UnitConnection, connection_id)
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    member_of_either = await user_is_member(
        session, current.user.id, conn.requester_family_id
    ) or await user_is_member(session, current.user.id, conn.addressee_family_id)
    if not member_of_either:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of either unit")
    if conn.status != ConnectionStatus.accepted:
        raise HTTPException(409, "connection is not accepted")
    links = list(
        (
            await session.execute(
                select(MemberLink).where(MemberLink.connection_id == connection_id)
            )
        ).scalars()
    )
    # Pre-load every referenced member in ONE query so each _link_out's up-to-3 session.get
    # calls are identity-map hits, not round-trips per link (N+1 on a heavily-linked pair).
    member_ids = set()
    for link in links:
        member_ids.add(link.a_member_id)
        if link.b_member_id:
            member_ids.add(link.b_member_id)
        if link.suggested_b_member_id:
            member_ids.add(link.suggested_b_member_id)
    if member_ids:
        await session.execute(select(FamilyMember).where(FamilyMember.id.in_(member_ids)))
    names = await _own_names(session, current.user.id, links)
    return [await _link_out(session, link, names) for link in links]


@router.get(
    "/connections/{connection_id}/candidate-members",
    response_model=list[LinkCandidateOut],
)
async def list_candidate_members(
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[FamilyMember]:
    """The *other* connected unit's members (Tier-0 only) so an owner/admin can pick who to
    link. Owner/admin only — proposing and confirming a link need that role, so nobody else
    needs the roster. Disclosed to users before a request is sent or accepted
    (ConnectionScopeNotice)."""
    conn = await _accepted_connection(session, connection_id)
    admin_requester = await user_is_admin(session, current.user.id, conn.requester_family_id)
    admin_addressee = await user_is_admin(session, current.user.id, conn.addressee_family_id)
    if not (admin_requester or admin_addressee):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "requires owner/admin on your unit")
    # The unit whose roster we expose is the other side, taken from the connection row
    # (mirrors revoke_connection) — never from caller input.
    other_family = conn.addressee_family_id if admin_requester else conn.requester_family_id
    rows = await session.execute(
        select(FamilyMember)
        .where(FamilyMember.family_id == other_family)
        .order_by(FamilyMember.is_self.desc(), FamilyMember.display_name.asc())
    )
    return list(rows.scalars())


async def _connection_sides(
    session: AsyncSession, connection_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[UnitConnection, uuid.UUID, uuid.UUID]:
    """Resolve an accepted connection + (my_family, other_family) for the caller, or 403/409."""
    conn = await _accepted_connection(session, connection_id)
    in_requester = await user_is_member(session, user_id, conn.requester_family_id)
    in_addressee = await user_is_member(session, user_id, conn.addressee_family_id)
    if not (in_requester or in_addressee):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of either unit")
    my_family = conn.requester_family_id if in_requester else conn.addressee_family_id
    other_family = conn.addressee_family_id if in_requester else conn.requester_family_id
    return conn, my_family, other_family


@router.get("/connections/{connection_id}/shared-routines", response_model=list[RoutineOut])
async def list_shared_routines(
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[RoutineOut]:
    """The *other* connected unit's routines that they've opted to share (Tier-0), so the
    caller can copy one into their own family."""
    _, _my, other_family = await _connection_sides(session, connection_id, current.user.id)
    rows = await session.execute(
        select(WorkoutRoutine)
        .where(WorkoutRoutine.family_id == other_family, WorkoutRoutine.shared.is_(True))
        .order_by(WorkoutRoutine.name)
    )
    return [RoutineOut.model_validate(r, from_attributes=True) for r in rows.scalars()]


@router.post(
    "/connections/{connection_id}/copy-routine",
    response_description="Original create result or previously committed acknowledgement",
    response_model=RoutineOut,
    status_code=status.HTTP_201_CREATED,
)
async def copy_shared_routine(
    connection_id: uuid.UUID,
    req: RoutineCopy,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> RoutineOut:
    """Copy a connected unit's shared routine into the caller's family (a fresh, owned copy)."""
    await lock_connection_sides(session, connection_id)
    _, my_family, other_family = await _connection_sides(session, connection_id, current.user.id)
    # This creates a routine in the caller's family, so a read-only viewer can't do it
    # (same rule require_family_member enforces on the /families/{id} routes).
    if not await user_can_write(session, current.user.id, my_family):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "read-only access — needs member role or higher"
        )
    await require_target_policy(
        session, PolicyActor(current.user_id), my_family, "exercise", PolicyAction("write")
    )
    src = await session.get(WorkoutRoutine, req.routine_id)
    if src is None or src.family_id != other_family or not src.shared:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "shared routine not found")
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("routine_copy", my_family),
        resource=WorkoutRoutine,
    )
    if isinstance(reservation, Replayed):
        routine = await session.get(WorkoutRoutine, reservation.resource_id, populate_existing=True)
        if routine is None or routine.family_id != my_family:
            raise HTTPException(404, "routine not found")
        return RoutineOut.model_validate(routine, from_attributes=True)
    routine = await create_routine(
        session,
        my_family,
        {
            "name": src.name,
            "activity_type": src.activity_type,
            "notes": src.notes,
            "exercises": src.exercises or [],
            "member_id": None,
            "shared": False,
        },
    )
    if reservation is not None:
        reservation.resource_id = routine.id
    await session.commit()
    await publish_change(redis, my_family, "routines")
    return RoutineOut.model_validate(routine, from_attributes=True)
