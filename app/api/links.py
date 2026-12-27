"""Cross-unit member-link endpoints: propose, confirm, remove, list.

A link is the identity bridge between two connected units' people. It needs an
accepted ``UnitConnection``; admin (owner/admin) of the relevant side is required
to propose, confirm, or remove. Every link route names the family the caller acts for: one
person can administer both sides, and the apps send a family's keys only on its own paths.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connections import _require_admin
from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    require_family_access,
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
    MemberLinkConfirm,
    MemberLinkOut,
    MemberLinkPropose,
    RoutineCopy,
    RoutineOut,
)
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_read_lock
from app.security.tno_metadata import open_tno_grant_cipher
from app.services.connection_authority import lock_connection_sides
from app.services.exercise import create_routine
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.link_names import forget_link_names, open_link_name, seal_link_name, shown_name
from app.services.members import family_names, get_member, require_member_present
from app.services.ratelimit import connection_admit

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


async def _require_side(
    session: AsyncSession, connection_id: uuid.UUID, family_id: uuid.UUID
) -> None:
    """404 unless ``family_id`` is a side of the connection. Takes no lock."""
    side = await session.scalar(
        select(UnitConnection.id).where(
            UnitConnection.id == connection_id,
            or_(
                UnitConnection.requester_family_id == family_id,
                UnitConnection.addressee_family_id == family_id,
            ),
        )
    )
    if side is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")


async def _lock_link(
    session: AsyncSession, link_id: uuid.UUID, family_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[UnitConnection, MemberLink]:
    """The link, for an admin of ``family_id``, one of its sides. The caller has checked the role
    already, so a stranger can't hold the families' locks; it is checked again under them."""
    connection_id = await session.scalar(
        select(MemberLink.connection_id).where(
            MemberLink.id == link_id,
            or_(MemberLink.a_family_id == family_id, MemberLink.b_family_id == family_id),
        )
    )
    if connection_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    conn = await lock_connection_sides(session, connection_id)
    await _require_admin(session, user_id, family_id)
    link = await session.scalar(
        select(MemberLink)
        .where(MemberLink.id == link_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    return conn, link


async def _links_out(
    session: AsyncSession,
    links: list[MemberLink],
    family_id: uuid.UUID,
    *,
    is_admin: bool,
    work_done: bool = False,
) -> list[MemberLinkOut]:
    """The links as ``family_id`` may see them: its own people by name, and the other family's
    by the name sealed for it. A locked device gets the links without names. ``work_done`` is
    for a change already made, which a label must never fail."""
    own_ids: set[uuid.UUID] = set()
    other_ids: set[uuid.UUID] = set()
    for link in links:
        for fid, mid in (
            (link.a_family_id, link.a_member_id),
            (link.b_family_id, link.b_member_id),
            (link.b_family_id, link.suggested_b_member_id),
        ):
            if mid is not None:
                (own_ids if fid == family_id else other_ids).add(mid)
    names = await family_names(session, family_id, own_ids, work_done=work_done)
    others = {
        m.id: m
        for m in await session.scalars(
            select(FamilyMember).where(
                FamilyMember.id.in_(other_ids),
                # Their family asked for this person to be deleted.
                FamilyMember.erasure_requested_at.is_(None),
            )
        )
    }
    cipher: FamilyCipher | None = None
    if any(m.display_name_ciphertext for m in others.values()):
        try:
            cipher = await open_tno_grant_cipher(session, family_id)
        except HTTPException as exc:
            locked = isinstance(exc.detail, dict) and exc.detail.get("code") == "vault_locked"
            if not (work_done or locked):
                raise

    def out(link: MemberLink) -> MemberLinkOut:
        mine_is_a = link.a_family_id == family_id
        # The other family's person in an unanswered offer is for those who may answer it, and in
        # a removed link for nobody.
        shown = link.status == LinkStatus.confirmed or (
            is_admin and link.status == LinkStatus.pending
        )
        other_id = link.b_member_id if mine_is_a else link.a_member_id
        other = others.get(other_id) if other_id and shown else None
        other_name = None
        try:
            other_name = open_link_name(cipher, link, other)
        except HTTPException:
            if not work_done:
                raise
        b_name = names.get(link.b_member_id) if link.b_member_id else None
        suggested = None if mine_is_a else link.suggested_b_member_id
        return MemberLinkOut(
            id=link.id,
            connection_id=link.connection_id,
            status=link.status,
            a_family_id=link.a_family_id,
            a_member_id=link.a_member_id,
            a_member_name=names.get(link.a_member_id) if mine_is_a else other_name,
            a_member_birth_year=(
                other.birth_year
                if other is not None and not mine_is_a and link.status == LinkStatus.pending
                else None
            ),
            b_family_id=link.b_family_id,
            b_member_id=link.b_member_id,
            b_member_name=other_name if mine_is_a else b_name,
            suggested_member_id=suggested,
            suggested_member_name=names.get(suggested) if suggested else None,
        )

    try:
        return [out(link) for link in links]
    finally:
        if cipher is not None:
            cipher.close()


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
    "/families/{family_id}/connections/{connection_id}/links",
    response_model=MemberLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def propose_link(
    family_id: uuid.UUID,
    connection_id: uuid.UUID,
    req: MemberLinkPropose,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    """Offer one of this family's people to the connected family, which says who that is among
    its own. The person's name is sealed for the other family, whose apps show it."""
    await _require_admin(session, current.user.id, family_id)
    await _require_side(session, connection_id, family_id)
    await connection_admit(redis, purpose="link_offer", family_id=family_id)
    conn = await lock_connection_sides(session, connection_id)
    await _require_admin(session, current.user.id, family_id)
    await _accepted_connection(session, connection_id)
    b_family = conn.other_family(family_id)
    member = await get_member(session, family_id, req.member_id)
    for other in await _active_links_for(session, connection_id):
        if req.member_id in (other.a_member_id, other.b_member_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "member already has an active link here")
    if not shown_name(member.display_name):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Give this person a name before you link them."
        )

    link = MemberLink(
        id=uuid.uuid4(),
        connection_id=connection_id,
        a_family_id=family_id,
        a_member_id=req.member_id,
        b_family_id=b_family,
        status=LinkStatus.pending,
    )
    if not await seal_link_name(session, link, member, member.display_name):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The other family needs to open DossierMD before you can link more people. "
            "Try again after they have.",
        )
    session.add(link)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.link_propose,
        family_id=family_id,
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
    [out] = await _links_out(session, [link], family_id, is_admin=True, work_done=True)
    await session.commit()
    await _publish_links(redis, conn, notify=b_family)
    return out


@router.post("/families/{family_id}/links/{link_id}/confirm", response_model=MemberLinkOut)
async def confirm_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    req: MemberLinkConfirm,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    """Say which of this family's people the other family offered. Refused when the offered
    person's name can't be read: nobody should confirm someone they can't name."""
    await _require_admin(session, current.user.id, family_id)
    await connection_admit(redis, purpose="link_answer", user_id=current.user_id)
    conn, link = await _lock_link(session, link_id, family_id, current.user.id)
    if link.b_family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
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
    member = await get_member(
        session, family_id, req.member_id, detail="member not found in that unit"
    )
    offered = await session.get(FamilyMember, link.a_member_id)
    cipher = (
        await open_tno_grant_cipher(session, family_id)
        if link.a_name_ciphertext is not None
        else None
    )
    try:
        offered_name = open_link_name(cipher, link, offered)
    finally:
        if cipher is not None:
            cipher.close()
    if offered_name is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "We can't show who this is, so it can't be confirmed. Dismiss it and ask the other "
            "family to send it again.",
        )

    for other in await _active_links_for(session, link.connection_id):
        if other.id != link.id and req.member_id in (other.a_member_id, other.b_member_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "member already has an active link here")

    # With no room for the name the link still stands: the other family sees a stand-in.
    await seal_link_name(session, link, member, member.display_name)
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
    [out] = await _links_out(session, [link], family_id, is_admin=True, work_done=True)
    await session.commit()
    await _publish_links(redis, conn, notify=link.b_family_id)
    await publish_change(redis, link.a_family_id, "notifications")
    return out


@router.post("/families/{family_id}/links/{link_id}/remove", response_model=MemberLinkOut)
async def remove_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MemberLinkOut:
    """Either side's admin may sever the identity link."""
    await _require_admin(session, current.user.id, family_id)
    await connection_admit(redis, purpose="link_answer", user_id=current.user_id)
    conn, link = await _lock_link(session, link_id, family_id, current.user.id)
    if link.status not in ACTIVE_LINK_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, f"link is {link.status.value}")
    link.status = LinkStatus.removed
    forget_link_names(link)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.link_remove,
        family_id=family_id,
        resource=str(link.id),
    )
    await _clear_link_notification(session, link.id, link.b_family_id)
    [out] = await _links_out(session, [link], family_id, is_admin=True, work_done=True)
    await session.commit()
    await _publish_links(redis, conn, notify=link.b_family_id)
    return out


@router.get(
    "/families/{family_id}/connections/{connection_id}/links",
    response_model=list[MemberLinkOut],
)
async def list_links(
    family_id: uuid.UUID,
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[MemberLinkOut]:
    """The people linked over this connection, as this family may see them."""
    await connection_admit(redis, purpose="links_read", user_id=current.user_id)
    await _require_side(session, connection_id, family_id)
    await _accepted_connection(session, connection_id)
    # Held before the links are read: a device that folds one-way writes meanwhile would seal a
    # name again and leave the copy read here without its key.
    await acquire_family_crypto_read_lock(session, family_id)
    links = list(
        await session.scalars(select(MemberLink).where(MemberLink.connection_id == connection_id))
    )
    return await _links_out(
        session,
        links,
        family_id,
        is_admin=await user_is_admin(session, current.user.id, family_id),
    )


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
