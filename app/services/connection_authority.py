"""Transaction-owned bridge consent."""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Collection

from fastapi import HTTPException
from sqlalchemy import String, and_, cast, delete, func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.deps import note_foreign_refusal, user_is_admin
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Role
from app.models.member_link import ACTIVE_LINK_STATUSES, LinkStatus, MemberLink
from app.models.schedule import Notification
from app.security.locks import acquire_family_crypto_lock
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.integration_authority import family_actor_allowed
from app.services.link_names import forget_link_names, seal_link_name

# The `family_id` query parameter of the routes that act over a connection.
ACTING_FAMILY = (
    "The family you act for: one side of the connection, where you have the role this needs. "
    "Any other family is a 404."
)


def connection_of(family_id: uuid.UUID) -> ColumnElement[bool]:
    """The connections ``family_id`` still has. One with a family that asked to be deleted counts
    as gone already, though its row stays until the deletion runs."""
    return and_(
        or_(
            UnitConnection.requester_family_id == family_id,
            UnitConnection.addressee_family_id == family_id,
        ),
        ~select(Family.id)
        .where(
            Family.id.in_((UnitConnection.requester_family_id, UnitConnection.addressee_family_id)),
            Family.id != family_id,
            Family.erasure_requested_at.is_not(None),
        )
        .exists(),
    )


async def lock_connection_families(
    session: AsyncSession, family_ids: Collection[uuid.UUID]
) -> None:
    try:
        for family_id in sorted(set(family_ids)):
            await acquire_family_crypto_lock(session, family_id, blocking=True)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise HTTPException(409, "Connection is busy. Please try again.") from None
        raise


async def lock_connection_sides(
    session: AsyncSession, connection_id: uuid.UUID, *, lock_family_rows: bool = False
) -> UnitConnection:
    sides = (
        await session.execute(
            select(UnitConnection.requester_family_id, UnitConnection.addressee_family_id).where(
                UnitConnection.id == connection_id
            )
        )
    ).one_or_none()
    if sides is None:
        raise HTTPException(404, "connection not found")
    try:
        await lock_connection_families(session, sides)
        if lock_family_rows:
            # The binding order is family crypto locks -> families rows -> target rows: a
            # caller that will admit capacity (preserve) takes both families rows here,
            # sorted, BEFORE the unit_connections row.
            from app.services.quota import lock_family

            for family_id in sorted(set(sides)):
                await lock_family(session, family_id)
        conn = await session.scalar(
            select(UnitConnection)
            .where(UnitConnection.id == connection_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise HTTPException(409, "Connection is busy. Please try again.") from None
        raise
    if conn is None:
        raise HTTPException(404, "connection not found")
    if {conn.requester_family_id, conn.addressee_family_id} != set(sides):
        raise HTTPException(409, "Connection changed. Please try again.")
    unavailable = await session.scalar(
        select(Family.id)
        .where(
            Family.id.in_(sides),
            or_(
                Family.erasure_requested_at.is_not(None),
                select(ErasureRequest.id)
                .where(
                    ErasureRequest.scope == "family",
                    ErasureRequest.target_family_id == Family.id,
                    ErasureRequest.completed_at.is_(None),
                )
                .exists(),
            ),
        )
        .limit(1)
    )
    if unavailable is not None:
        raise HTTPException(404, "connection not found")
    return conn


async def require_bridge_admin(
    session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID
) -> None:
    if not await user_is_admin(session, user_id, family_id) or not await family_actor_allowed(
        session, user_id=user_id, family_id=family_id, write=True
    ):
        raise HTTPException(404, "connection not found")


async def require_connection_side(
    session: AsyncSession,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    connection_id: uuid.UUID,
    role: Role,
) -> UnitConnection:
    """The connection, for a caller acting for ``family_id`` with at least ``role`` there.

    One person can belong to both sides, so the family is named by the caller, never guessed.
    Every refusal is the same 404. Before a write, call it ahead of the locks, so a stranger
    can't hold them, and again under them, since the role may have gone."""
    if not await family_actor_allowed(
        session, user_id=user_id, family_id=family_id, write=role is not Role.viewer
    ) or (role is Role.admin and not await user_is_admin(session, user_id, family_id)):
        await note_foreign_refusal(session, user_id, family_id)
        raise HTTPException(404, "connection not found")
    conn = await session.scalar(
        select(UnitConnection).where(UnitConnection.id == connection_id, connection_of(family_id))
    )
    if conn is None:
        raise HTTPException(404, "connection not found")
    return conn


async def notify_bridge(
    session: AsyncSession, family_id: uuid.UUID, *, kind: str, resource_id: uuid.UUID
) -> None:
    member = await session.scalar(
        select(FamilyMember)
        .where(FamilyMember.family_id == family_id)
        .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
        .limit(1)
    )
    if member is not None:
        session.add(
            Notification(
                family_id=family_id,
                member_id=member.id,
                kind=kind,
                source_record_id=resource_id,
                due_on=datetime.datetime.now(datetime.UTC).date(),
            )
        )


async def request_bridge(
    session: AsyncSession,
    *,
    requester_family_id: uuid.UUID,
    addressee_family_id: uuid.UUID,
    proposer_user_id: uuid.UUID,
    proposer_member_id: uuid.UUID,
    suggested_member_id: uuid.UUID,
    proposer_member_name: str,
) -> tuple[UnitConnection, MemberLink]:
    """The caller owns family locks, commit and publication; neither absent side is signed."""
    await lock_user_inbound_families(
        session, None, additional_family_ids=(requester_family_id, addressee_family_id)
    )
    await require_bridge_admin(session, proposer_user_id, requester_family_id)
    for mid, fid in (
        (proposer_member_id, requester_family_id),
        (suggested_member_id, addressee_family_id),
    ):
        member = await session.get(FamilyMember, mid, populate_existing=True)
        if member is None or member.family_id != fid or member.erasure_requested_at is not None:
            raise HTTPException(409, "Connection request unavailable. Please try again.")
    conn = UnitConnection(
        requester_family_id=requester_family_id,
        addressee_family_id=addressee_family_id,
        requested_by_user_id=proposer_user_id,
        status=ConnectionStatus.pending,
    )
    session.add(conn)
    await session.flush()
    link = MemberLink(
        id=uuid.uuid4(),
        connection_id=conn.id,
        a_family_id=requester_family_id,
        a_member_id=proposer_member_id,
        b_family_id=addressee_family_id,
        suggested_b_member_id=suggested_member_id,
        status=LinkStatus.pending,
    )
    proposed = await session.get(FamilyMember, proposer_member_id)
    if proposed is not None:
        # Without a name (the other family has too much unread) the link can only be dismissed
        # and offered again; that never stops a move.
        await seal_link_name(session, link, proposed, proposer_member_name)
    session.add(link)
    await session.flush()
    for action, resource in (
        (AuditAction.connection_request, conn.id),
        (AuditAction.link_propose, link.id),
    ):
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(proposer_user_id),
            action=action,
            family_id=requester_family_id,
            resource=str(resource),
        )
    await notify_bridge(
        session, addressee_family_id, kind="connection_request", resource_id=conn.id
    )
    await notify_bridge(session, addressee_family_id, kind="link_request", resource_id=link.id)
    return conn, link


async def sever_connection_links(session: AsyncSession, conn: UnitConnection) -> int:
    # A request that ended has nothing left to answer, so it leaves the bell.
    await session.execute(
        delete(Notification).where(
            Notification.source_record_id == conn.id,
            Notification.kind == "connection_request",
        )
    )
    links = list(
        await session.scalars(
            select(MemberLink)
            .where(MemberLink.connection_id == conn.id, MemberLink.status.in_(ACTIVE_LINK_STATUSES))
            .execution_options(populate_existing=True)
        )
    )
    for link in links:
        link.status = LinkStatus.removed
        forget_link_names(link)
    if links:
        await session.execute(
            delete(Notification).where(
                Notification.source_record_id.in_([link.id for link in links]),
                Notification.kind.in_(("link_request", "link_confirmed")),
            )
        )
    return len(links)


def _unproved(
    model: type[UnitConnection] | type[MemberLink],
    *,
    actor: InstrumentedAttribute[uuid.UUID | None],
    family: InstrumentedAttribute[uuid.UUID],
    action: AuditAction,
    reason: str | None,
) -> ColumnElement[bool]:
    # UUID storage differs on SQLite; compare normalised UUID strings on both engines.
    resource_match = func.replace(AuditLog.resource, "-", "") == func.replace(
        cast(model.id, String), "-", ""
    )
    valid = and_(
        AuditLog.actor_type == ActorType.user,
        func.replace(AuditLog.actor_id, "-", "") == func.replace(cast(actor, String), "-", ""),
        AuditLog.family_id == family,
        AuditLog.created_at >= model.created_at,
        AuditLog.reason == reason
        if reason
        else or_(AuditLog.reason.is_(None), AuditLog.reason == "", AuditLog.reason == "confirmed"),
    )
    events = select(AuditLog.id).where(resource_match, AuditLog.action == action).correlate(model)
    return or_(
        actor.is_(None),
        ~events.where(valid).exists(),
        events.where(~func.coalesce(valid, False)).exists(),
    )


def unproved_connections() -> ColumnElement[bool]:
    return and_(
        UnitConnection.status == ConnectionStatus.accepted,
        _unproved(
            UnitConnection,
            actor=UnitConnection.responded_by_user_id,
            family=UnitConnection.addressee_family_id,
            action=AuditAction.connection_respond,
            reason="accepted",
        ),
    )


def unproved_links() -> ColumnElement[bool]:
    accepted = (
        select(UnitConnection.id)
        .where(
            UnitConnection.id == MemberLink.connection_id,
            UnitConnection.status == ConnectionStatus.accepted,
        )
        .exists()
    )
    return and_(
        MemberLink.status.in_(ACTIVE_LINK_STATUSES),
        or_(
            # Pending suggestions on pending connections have never granted authority.
            and_(
                MemberLink.status == LinkStatus.confirmed,
                or_(
                    MemberLink.b_member_id.is_(None),
                    ~accepted,
                    _unproved(
                        MemberLink,
                        actor=MemberLink.confirmed_by_user_id,
                        family=MemberLink.b_family_id,
                        action=AuditAction.link_confirm,
                        reason=None,
                    ),
                ),
            ),
            select(UnitConnection.id)
            .where(
                UnitConnection.id == MemberLink.connection_id,
                UnitConnection.status.in_((ConnectionStatus.revoked, ConnectionStatus.rejected)),
            )
            .exists(),
        ),
    )
