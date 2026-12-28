"""Unit-connection endpoints: request, accept/reject, revoke, list.

Connections are the edges of the family health tree — two-sided consent between
sovereign units. Admin (owner/admin) role is required to request, respond, or
revoke on behalf of a unit.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    note_foreign_refusal,
    user_is_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.connection import (
    ACTIVE_CONNECTION_STATUSES,
    ConnectionStatus,
    UnitConnection,
)
from app.models.family import Family, FamilyMember
from app.models.quota import PERSON_CREATION_DAILY_LIMIT
from app.models.relationship import MemberRelationship
from app.models.schedule import Notification
from app.realtime import publish_change
from app.schemas import (
    ConnectionCodeError,
    ConnectionCodeIssued,
    ConnectionCodeStatus,
    ConnectionCreate,
    ConnectionOut,
    ConnectionRevokeOut,
)
from app.schemas.quota import quota_responses
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.boundary import open_public_family_cipher
from app.services.breakglass import sever_emergency_access
from app.services.connection_authority import (
    lock_connection_families,
    lock_connection_sides,
    require_bridge_admin,
    sever_connection_links,
)
from app.services.connection_codes import (
    connection_code_status,
    invalid_connection_code,
    lock_connection_code_target,
    lock_legacy_connection_target,
    mint_connection_code,
    refuse_demo_target,
    resolve_connection_code,
    revoke_connection_code,
)
from app.services.family_live import publish_each, tree_families
from app.services.family_tree import (
    assemble_connected_tree,
    own_person,
    visible_logical_ids,
)
from app.services.life_dates import drop_impossible_life_dates
from app.services.quota import admit_person_creation, admit_quota
from app.services.ratelimit import connection_admit
from app.services.recent_auth import require_sharing_auth
from app.services.retry_errors import AUTH_RESPONSES
from app.services.sharing import revoke_outgoing_shares
from app.services.tree import EdgeGuard, edge_key, edge_strength, edges_that_fit

router = APIRouter(tags=["connections"])


async def _publish_both(redis, conn: UnitConnection) -> None:
    """Notify both units' channels so each side's connections list updates live
    (best-effort; a publish failure never breaks the request)."""
    for fid in (conn.requester_family_id, conn.addressee_family_id):
        await publish_change(redis, fid, "connections")


async def _notify_family(
    session: AsyncSession, family_id: uuid.UUID, *, kind: str, source_record_id: uuid.UUID
) -> None:
    """Drop a notification on a unit's self member (so it surfaces in the bell)."""
    self_member = (
        (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == family_id)
                .order_by(FamilyMember.is_self.desc())
            )
        )
        .scalars()
        .first()
    )
    if self_member is not None:
        session.add(
            Notification(
                family_id=family_id,
                member_id=self_member.id,
                kind=kind,
                source_record_id=source_record_id,
                due_on=datetime.date.today(),
            )
        )


async def _view(
    session: AsyncSession, conn: UnitConnection, perspective_family_id: uuid.UUID
) -> ConnectionOut:
    other_id = conn.other_family(perspective_family_id)
    other = await session.get(Family, other_id)
    return ConnectionOut(
        id=conn.id,
        status=conn.status,
        direction="outgoing" if conn.requester_family_id == perspective_family_id else "incoming",
        other_family_id=other_id,
        other_family_name=other.name if other else "(unknown)",
        relationship_label=conn.relationship_label,
        created_at=conn.created_at,
    )


async def _require_admin(session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID) -> None:
    try:
        await require_bridge_admin(session, user_id, family_id)
    except HTTPException:
        await note_foreign_refusal(session, user_id, family_id)
        raise


def _connection_changed() -> HTTPException:
    """The connection is no longer in the state the caller acted on. The code tells it apart
    from the other 409s on these routes (a busy lock, a quota refusal)."""
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": "connection_changed", "message": "This connection changed. Review it again."},
    )


async def _load(session: AsyncSession, connection_id: uuid.UUID) -> UnitConnection:
    conn = await session.get(UnitConnection, connection_id)
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    return conn


@router.get(
    "/units/{family_id}/connection-code",
    response_model=ConnectionCodeStatus,
    responses=AUTH_RESPONSES,
)
async def get_connection_code(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ConnectionCodeStatus:
    await _require_admin(session, current.user_id, family_id)
    await connection_admit(redis, purpose="read", user_id=current.user_id)
    return await connection_code_status(session, family_id=family_id, user_id=current.user_id)


@router.post(
    "/units/{family_id}/connection-code",
    response_model=ConnectionCodeIssued,
    status_code=201,
    responses={**AUTH_RESPONSES, **SHARING_RESPONSES},
)
async def create_connection_code(
    family_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ConnectionCodeIssued:
    await _require_admin(session, current.user_id, family_id)
    await require_sharing_auth(request, current, session, redis, family_id)
    await connection_admit(redis, purpose="mint", user_id=current.user_id, family_id=family_id)
    issued = await mint_connection_code(session, family_id=family_id, current=current)
    await session.commit()
    return issued


@router.delete("/units/{family_id}/connection-code", status_code=204, responses=AUTH_RESPONSES)
async def delete_connection_code(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    await _require_admin(session, current.user_id, family_id)
    await connection_admit(redis, purpose="revoke", user_id=current.user_id)
    await revoke_connection_code(session, family_id=family_id, current=current)
    await session.commit()


@router.post(
    "/units/{family_id}/connections",
    response_model=ConnectionOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        **AUTH_RESPONSES,
        **SHARING_RESPONSES,
        404: {
            "model": ConnectionCodeError,
            "description": "Connection code is invalid or unavailable.",
        },
        410: {
            "model": ConnectionCodeError,
            "description": "A connection code is required; update the client.",
        },
    },
)
async def request_connection(
    family_id: uuid.UUID,
    req: ConnectionCreate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ConnectionOut:
    await _require_admin(session, current.user.id, family_id)
    await require_sharing_auth(request, current, session, redis, family_id)
    await connection_admit(redis, purpose="resolve", user_id=current.user_id, family_id=family_id)
    if req.connection_code is not None:
        candidate = await resolve_connection_code(session, raw=req.connection_code)
        target_id = candidate.family_id
    else:
        # The UUID selector, kept for installed clients. No invalid-code fallback.
        target_id = cast(uuid.UUID, req.target_family_id)  # validated exclusive selector
        target = await session.get(Family, target_id)
        if target is None or target.erasure_requested_at is not None:
            raise invalid_connection_code()
    await refuse_demo_target(session, target_id)
    await connection_admit(redis, purpose="notify", family_id=target_id)
    await lock_connection_families(session, (family_id, target_id))
    await _require_admin(session, current.user_id, family_id)
    if req.connection_code is not None:
        target_id = await lock_connection_code_target(
            session, source_family_id=family_id, current=current, candidate=candidate
        )
    else:
        target_id = await lock_legacy_connection_target(
            session, source_family_id=family_id, target_family_id=target_id, current=current
        )
    if target_id == family_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot connect a unit to itself")

    # Block a duplicate in either direction while one is pending/accepted. Both
    # endpoints must be the two units in the pair (order-independent).
    pair = (family_id, target_id)
    duplicate = (
        await session.execute(
            select(UnitConnection.id).where(
                UnitConnection.status.in_(ACTIVE_CONNECTION_STATUSES),
                UnitConnection.requester_family_id.in_(pair),
                UnitConnection.addressee_family_id.in_(pair),
            )
        )
    ).first()
    if duplicate is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "a connection already exists between these units"
        )

    conn = UnitConnection(
        requester_family_id=family_id,
        addressee_family_id=target_id,
        requested_by_user_id=current.user.id,
        relationship_label=req.relationship_label,
        status=ConnectionStatus.pending,
    )
    session.add(conn)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.connection_request,
        family_id=family_id,
        resource=str(conn.id),
    )
    # Pop a notification on the addressee so the request surfaces live in their bell
    # (e.g. right after they're paired via QR), not only in their connections list.
    await _notify_family(session, target_id, kind="connection_request", source_record_id=conn.id)
    view = await _view(session, conn, family_id)
    await session.commit()
    await _publish_both(redis, conn)
    await publish_change(redis, target_id, "notifications")
    return view


@router.get("/units/{family_id}/connections", response_model=list[ConnectionOut])
async def list_connections(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ConnectionOut]:
    # Any member may view connections; only mutations require admin.
    if not await user_is_member(session, current.user.id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this unit")
    rows = (
        (
            await session.execute(
                select(UnitConnection).where(
                    or_(
                        UnitConnection.requester_family_id == family_id,
                        UnitConnection.addressee_family_id == family_id,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    # Pre-load every "other" family in ONE query so each _view's session.get is an
    # identity-map hit, not a round-trip per connection (N+1 on a well-connected unit).
    other_ids = {c.other_family(family_id) for c in rows}
    if other_ids:
        await session.execute(select(Family).where(Family.id.in_(other_ids)))
    return [await _view(session, c, family_id) for c in rows]


async def _require_addressee_admin(
    session: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID
) -> uuid.UUID:
    """The family asked, checked before its locks are taken so a stranger can't hold them."""
    addressee_id = await session.scalar(
        select(UnitConnection.addressee_family_id).where(UnitConnection.id == connection_id)
    )
    if addressee_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    await _require_admin(session, user_id, addressee_id)
    return addressee_id


@router.post(
    "/connections/{connection_id}/accept",
    response_model=ConnectionOut,
    responses=SHARING_RESPONSES,
)
async def accept_connection(
    connection_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ConnectionOut:
    # The proof waits on Redis, so it comes before the family locks. Accepting shares as much as
    # requesting does: gating only the request would let a stolen session send one and accept it.
    addressee_id = await _require_addressee_admin(session, current.user.id, connection_id)
    await require_sharing_auth(request, current, session, redis, addressee_id)
    conn = await lock_connection_sides(session, connection_id)
    # Only the addressee unit can accept.
    await _require_admin(session, current.user.id, conn.addressee_family_id)
    if conn.status != ConnectionStatus.pending:
        raise _connection_changed()
    conn.status = ConnectionStatus.accepted
    conn.responded_by_user_id = current.user.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.connection_respond,
        family_id=conn.addressee_family_id,
        resource=str(conn.id),
        reason="accepted",
    )
    # Tell the requester (who's been waiting) that their request was accepted.
    await _notify_family(
        session, conn.requester_family_id, kind="connection_accepted", source_record_id=conn.id
    )
    view = await _view(session, conn, conn.addressee_family_id)
    await session.commit()
    await _publish_both(redis, conn)
    await publish_change(redis, conn.requester_family_id, "notifications")
    return view


@router.post("/connections/{connection_id}/reject", response_model=ConnectionOut)
async def reject_connection(
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ConnectionOut:
    await _require_addressee_admin(session, current.user.id, connection_id)
    conn = await lock_connection_sides(session, connection_id)
    await _require_admin(session, current.user.id, conn.addressee_family_id)
    if conn.status != ConnectionStatus.pending:
        raise _connection_changed()
    conn.status = ConnectionStatus.rejected
    conn.responded_by_user_id = current.user.id
    await sever_connection_links(session, conn)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.connection_respond,
        family_id=conn.addressee_family_id,
        resource=str(conn.id),
        reason="rejected",
    )
    view = await _view(session, conn, conn.addressee_family_id)
    await session.commit()
    await _publish_both(redis, conn)
    for fid in (conn.requester_family_id, conn.addressee_family_id):
        for resource in ("links", "notifications"):
            await publish_change(redis, fid, resource)
    return view


async def _preserve_other_unit_members(
    session: AsyncSession,
    *,
    perspective: uuid.UUID,
    other_family: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID,
) -> tuple[int, int]:
    """Before disconnecting, copy the other unit's people who appear in MY combined
    tree (and the genetic edges among them) into MY unit as **managed** members, so
    the family tree/history survives. Copies only Tier-0 data (names/demographics/
    relationships, with their half/adoptive flags) about people my unit could already
    see; the other unit's encrypted health data I was never shared stays inaccessible.

    Someone my tree still shows without this connection (through another linked family) is
    not copied: they would appear twice. A relationship of theirs that only this connection
    showed can't be kept then, because both ends must be in my unit.

    Names: my own family's custody decides how a copy's name is stored, sealed to its public
    vault key when names are device-held. The other family's device-held names can't be read
    here, so those copies get a stand-in name to change.

    Returns how many people were copied and how many relationships were lost.
    """
    root = await own_person(session, perspective, actor_user_id) or (
        (  # an admin with no person of their own here
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == perspective)
                .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
            )
        )
        .scalars()
        .first()
    )
    if root is None:
        return 0, 0
    tree = await assemble_connected_tree(session, perspective, root.id, load_first=other_family)
    after = await assemble_connected_tree(
        session, perspective, root.id, without_connection=connection_id
    )
    shown_after = visible_logical_ids(after)
    still_shown = {
        tree.logical_of[mid]
        for mid, logical in after.logical_of.items()
        if logical in shown_after and mid in tree.logical_of
    }

    # logical person id -> a member id IN MY unit (existing, or a fresh copy).
    logical_to_member: dict[uuid.UUID, uuid.UUID] = {}
    for mid, m in tree.members.items():
        if m.family_id == perspective:
            logical_to_member[tree.logical_of[mid]] = mid

    # The whole copy set first: only deduplicated logical people NOT already represented
    # here spend a seat. Admitted ONCE (family seats + the caller's daily new-person
    # allowance) before anything changes, so a refusal leaves the connection, its links,
    # shares and emergency access exactly as they were; "remove" stays available.
    to_copy: list[tuple[uuid.UUID, FamilyMember]] = []
    visible = visible_logical_ids(tree)
    for logical in visible:
        if logical in logical_to_member:
            continue  # already represented in my unit
        if logical in still_shown:
            continue
        rep = next(
            (
                m
                for mid, m in tree.members.items()
                if tree.logical_of[mid] == logical
                and m.family_id == other_family
                and m.erasure_requested_at is None  # they asked for this person to be deleted
            ),
            None,
        )
        if rep is None:
            continue  # only in some third unit — not this disconnect's to preserve
        to_copy.append((logical, rep))
    await admit_quota(session, perspective, members=len(to_copy))
    # A household larger than the daily allowance takes a whole unused day of it, so it can be
    # kept and one login still can't multiply people by reconnecting.
    await admit_person_creation(
        session,
        actor_user_id=actor_user_id,
        incoming=min(len(to_copy), PERSON_CREATION_DAILY_LIMIT),
    )

    stand_in = f"Relative from {tree.units.get(other_family, '')}"[:200]
    for logical, rep in to_copy:
        name = rep.display_name or stand_in
        dates = {
            "birth_year": rep.birth_year,
            "birth_date": None,
            "is_deceased": rep.is_deceased,
            "deceased_on": None,
            "deceased_on_approximate": False,
        }
        drop_impossible_life_dates(dates)
        copy = FamilyMember(
            family_id=perspective,
            display_name="",
            sex=rep.sex,
            **dates,
        )
        session.add(copy)
        await session.flush()
        # One batch for the whole household: it belongs to no single person.
        async with open_public_family_cipher(session, perspective) as cipher:
            copy.display_name_ciphertext = cipher.encrypt_str(
                name, context=copy.aad_context("display_name_ciphertext")
            )
        logical_to_member[logical] = copy.id

    # Recreate the edges that go with the connection among the now-all-local people. My own
    # edge wins; where the other households disagree, the strongest edge wins, as in the tree
    # shown. One of my people counts as my own record of them: another household's record that
    # was joined to it only through this connection is someone else from now on.
    mine_after = {
        after.logical_of[m.id] for m in after.members.values() if m.family_id == perspective
    }
    after_to_tree = {
        logical: tree.logical_of[mid]
        for mid, logical in after.logical_of.items()
        if logical in shown_after
        and mid in tree.logical_of
        and (logical in mine_after or tree.logical_of[mid] not in logical_to_member)
    }
    stays: dict[Any, tuple[bool, bool]] = {}  # what still shows -> its strongest version
    for edge in after.relationships:
        a, b = (after_to_tree.get(end) for end in (edge.from_member_id, edge.to_member_id))
        if a and b:
            key = edge_key(edge._replace(from_member_id=a, to_member_id=b))
            stays[key] = max(stays.get(key, (False, False)), edge_strength(edge))
    mine = list(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == perspective)
            )
        ).scalars()
    )
    known = {edge_key(r) for r in mine}
    offered = []
    lost = set()
    for edge in tree.relationships:
        ends = (edge.from_member_id, edge.to_member_id)
        key = edge_key(edge)
        if not visible.issuperset(ends) or (key in stays and edge_strength(edge) <= stays[key]):
            continue
        a, b = (logical_to_member.get(end) for end in ends)
        if not a or not b:
            # Lost, whole or down to a weaker version, only if both people are still in the tree.
            if still_shown.union(logical_to_member).issuperset(ends):
                lost.add(key)
            continue
        if a == b:
            continue
        rel = MemberRelationship(
            family_id=perspective,
            from_member_id=a,
            to_member_id=b,
            relation_type=edge.relation_type,
            half=edge.half,
            biological=edge.biological,
        )
        if edge_key(rel) in known:
            lost.add(key)  # stronger than my own version, which stays
        else:
            offered.append(rel)
    kept, contradicted = edges_that_fit(offered, EdgeGuard(mine))
    session.add_all(kept)
    return len(to_copy), len(lost) + contradicted


@router.post(
    "/connections/{connection_id}/revoke",
    response_model=ConnectionRevokeOut,
    responses=quota_responses("member_limit_reached", "person_creation_limit", conflicts=(409,)),
)
async def revoke_connection(
    connection_id: uuid.UUID,
    family_id: uuid.UUID = Query(
        description="The family you act for: one side of the connection, where you are an owner "
        "or admin. Its tree keeps the people, and its shared records are the ones taken back. "
        "Any other family is a 404.",
    ),
    mode: str = Query(
        default="remove",
        pattern="^(preserve|remove)$",
        description="'preserve': first copy the other unit's people (and their tree "
        "edges) into my unit as managed members, so the tree survives; then sever. "
        "Accepted connections only: a request that was never accepted has no shared tree, "
        "so preserve copies nobody and simply cancels it. "
        "'remove' (default): just sever. Independent of revoke_shares.",
    ),
    revoke_shares: bool = Query(
        default=False,
        description="True: also permanently revoke every record YOUR unit shared with the "
        "other unit (outgoing only). Records the other unit shared with you are never "
        "touched here; only their owner can revoke them. False (default): leave shared "
        "copies in place. Works with either mode.",
    ),
    expected_status: Literal["pending", "accepted"] | None = Query(
        default=None,
        description="The status the caller saw when it asked. If the connection has another "
        "status by now, the answer is 409 `connection_changed` and nothing changes, so "
        "cancelling a request can't end a connection that was just accepted.",
    ),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ConnectionRevokeOut:
    """Either side may revoke a pending or accepted connection, acting for ``family_id``.

    ``mode='preserve'`` keeps the other family's people as managed members in your
    own tree before severing (so you don't lose the family history); ``'remove'``
    just disconnects. ``relationships_not_kept`` counts the family links that could not be
    kept with them. ``revoke_shares`` (independent of ``mode``) additionally takes back
    every record YOUR unit shared with the other unit; records they shared with you stay
    until their owner revokes them.

    Emergency access always ends: every break-glass grant between the two units is switched
    off, pending requests are cancelled and already-released emergency report links are
    revoked — in both directions.
    """
    # One person can administer both sides, so the acting family is never guessed. It is checked
    # before the locks, so a stranger can't hold them, and again under them: the role may have gone.
    await _require_admin(session, current.user.id, family_id)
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
    conn = await lock_connection_sides(session, connection_id, lock_family_rows=mode == "preserve")
    await _require_admin(session, current.user.id, family_id)
    if conn.status not in ACTIVE_CONNECTION_STATUSES or (
        expected_status is not None and conn.status.value != expected_status
    ):
        raise _connection_changed()

    # Preserve BEFORE severing — assemble_connected_tree only traverses accepted
    # connections, so the other unit must still be linked when we copy. A request that was
    # never accepted shared nothing, so revoking it only cancels it: copying here would keep
    # people who reach this tree through some third unit, not through this connection.
    preserve = mode == "preserve" and conn.status == ConnectionStatus.accepted
    preserved = not_kept = 0
    if preserve:
        preserved, not_kept = await _preserve_other_unit_members(
            session,
            perspective=family_id,
            other_family=conn.other_family(family_id),
            connection_id=conn.id,
            actor_user_id=current.user.id,
        )

    trees = await tree_families(session, family_id)  # before the links are cut
    conn.status = ConnectionStatus.revoked
    # Sever the connection's identity links + clear their stale notifications so nothing
    # dangles on the dead connection (runs AFTER preserve, which needs the links intact).
    await sever_connection_links(session, conn)
    # Tree retention and record revocation are independent choices; a unit can only take
    # back what IT shared (outgoing), never what the other unit shared with it.
    shares = 0
    if revoke_shares:
        shares = await revoke_outgoing_shares(
            session,
            owner_family_id=family_id,
            recipient_family_id=conn.other_family(family_id),
            principal=current.principal,
        )
    # Always, both directions: a released emergency link is a password-less (possibly
    # Tier-2) capability that must not outlive the relationship it was granted over.
    emergency = await sever_emergency_access(
        session,
        family_a=conn.requester_family_id,
        family_b=conn.addressee_family_id,
        actor_user_id=current.user.id,
    )
    # Every consequence, counts only (no names).
    reason = "revoked"
    if preserve:
        reason += f"; preserved {preserved} people"
    if revoke_shares:
        reason += f"; revoked {shares} outgoing share(s)"
    if emergency:
        reason += f"; ended {emergency} emergency grant(s)"
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.connection_revoke,
        family_id=family_id,
        resource=str(conn.id),
        reason=reason,
    )
    view = await _view(session, conn, family_id)
    revoked = ConnectionRevokeOut(**view.model_dump(), relationships_not_kept=not_kept)
    await session.commit()
    await _publish_both(redis, conn)
    # After commit, unconditionally: a disconnect changes BOTH units' links, members (severed
    # links clear each side's "Linked · X"; preserve also adds managed members to the revoking
    # unit), bell, shares and emergency access, and the other unit's open views must drop what
    # they can no longer see. The connected tree changes for every family linked to either.
    for fid in (conn.requester_family_id, conn.addressee_family_id):
        for resource in ("links", "members", "notifications", "shares", "break-glass"):
            await publish_change(redis, fid, resource)
    await publish_each(redis, trees | {conn.requester_family_id, conn.addressee_family_id}, "tree")
    if preserve:
        await publish_change(redis, family_id, "relationships")
    return revoked
