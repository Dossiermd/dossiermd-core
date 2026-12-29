"""Break-glass emergency access endpoints.

Two sides, split by realm of trust:
- The **owner** (data holder) manages standing grants and vetoes/monitors requests
  under ``/families/{fid}/break-glass-*`` (owner/admin only).
- The **grantee** (a connected family) works under ``/connections/{cid}/break-glass``:
  any member of that connection's other side may READ request status; only an
  owner/admin invokes a grant, resolves it (receiving the one-time link), and can reissue
  a lost link (same scope and expiry; the previous link stops working). They name the family
  they act for (``family_id``), since one person can belong to both sides.

Nothing releases without a pre-existing active grant and an elapsed veto window; the
release itself lives in app/services/breakglass.py. Realtime hints go out only AFTER
commit, to both the owner and the grantee family (targets taken from DB rows).
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    refresh_current_user,
    require_family_access,
    require_family_admin,
    require_family_member,
    user_is_admin,
)
from app.models.audit import AuditAction
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember, Role
from app.models.report import ProfileShareLink
from app.realtime import publish_change
from app.schemas import (
    REPORT_SECTIONS,
    BreakGlassGrantCreate,
    BreakGlassGrantOut,
    BreakGlassGrantUpdate,
    BreakGlassLiveReleaseOut,
    BreakGlassRequestCreate,
    BreakGlassRequestOut,
    EmergencyContactKeyOut,
    EmergencyKeys,
    EmergencyReleaseOut,
)
from app.schemas.recent_auth import SHARING_RESPONSES
from app.services.breakglass import (
    active_grant_for,
    apply_emergency_keys,
    break_glass_enabled,
    clear_emergency_keys,
    create_request,
    emergency_unavailable,
    end_links_beyond_terms,
    is_sealed_grant,
    live_released_links,
    lock_grant,
    reissue_sealed_release,
    resolve_request,
    retire_grant_blobs,
    retire_grant_requests,
    retire_grant_snapshot,
    revoke_grant_links,
    veto_request,
)
from app.services.connection_authority import (
    ACTING_FAMILY,
    connection_of,
    require_bridge_admin,
    require_connection_side,
)
from app.services.erasure.guard import pending_erasure_predicate
from app.services.members import (
    family_names,
    get_member,
    readable_name,
    require_member_present,
)
from app.services.outward import outward_error
from app.services.private_egress import lock_source_egress_families
from app.services.ratelimit import rate_limit
from app.services.recent_auth import recent_auth_required, require_sharing_auth
from app.services.report_share import REPORT_UNAVAILABLE, link_sections

router = APIRouter(tags=["break-glass"])

_NO_NAMES: Mapping[uuid.UUID, str] = {}

# Only the covered login may add their own "Keep private" records to a grant.
PRIVATE_SUBJECT_ONLY = {
    "code": "include_private_subject_only",
    "message": "Only the person this covers can include their private records.",
}


# Emergency keys (standard or private) are set only by the login that created the
# grant; the code keeps its original name, which clients already map.
PRIVATE_KEYS_CREATOR_ONLY = {
    "code": "private_keys_creator_only",
    "message": "Only the person who set up this emergency access can renew its keys.",
}


async def _require_break_glass(
    session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID, *, write: bool = True
) -> None:
    """The operator's ``break_glass`` switch, enforced on the server."""
    if not await break_glass_enabled(session, user_id, family_id, write=write):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")


async def _own_member_ids(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> set[uuid.UUID]:
    return set(
        (
            await session.execute(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == family_id, FamilyMember.user_id == user_id
                )
            )
        ).scalars()
    )


async def _admin_or_subject(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, user_id: uuid.UUID
) -> bool:
    """An owner/admin, or the login whose own person a grant covers."""
    if await user_is_admin(session, user_id, family_id):
        return True
    return member_id in await _own_member_ids(session, family_id, user_id)


async def _private_needs_subject(
    session: AsyncSession, member_id: uuid.UUID, user_id: uuid.UUID
) -> bool:
    """Whether turning on ``include_private`` here needs the covered login itself. Reads the
    person fresh, so a recheck under the grant lock sees a claim made meanwhile."""
    member = await session.get(FamilyMember, member_id, populate_existing=True)
    return member is not None and member.user_id is not None and member.user_id != user_id


def _sections_csv(sections: list[str]) -> str:
    chosen = {s for s in sections if s in REPORT_SECTIONS}
    return ",".join(s for s in REPORT_SECTIONS if s in chosen)


def _literal_sections(grant: BreakGlassGrant) -> list[str]:
    """The sections AS STORED — an empty list means "all" and must stay empty so the clients
    render the "all sections" label. (Release-time expansion of empty→all happens in
    app/services/breakglass.py at release, not here.)"""
    return [s for s in (grant.sections or "").split(",") if s]


def _changes_more_than_switch_off(grant: BreakGlassGrant, changes: dict[str, Any]) -> bool:
    """Whether a PATCH does anything but switch the grant off: that reaches as far as creating
    one, so it needs the sharing proof. A resent unchanged value is no change."""
    stored = {
        "sections": grant.sections or "",
        "delay_hours": grant.delay_hours,
        "include_private": grant.include_private,
        "link_expires_days": grant.link_expires_days,
        "active": grant.active,
    }
    for key, value in changes.items():
        # A new key epoch for the same terms widens nothing: the owner's device sends one in
        # the background after a release.
        if value is None or key == "emergency_keys" or (key == "active" and value is False):
            continue
        if (_sections_csv(value) if key == "sections" else value) != stored[key]:
            return True
    return False


async def _connection(
    session: AsyncSession, family_id: uuid.UUID, connection_id: uuid.UUID
) -> UnitConnection | None:
    """The family's connection, unless the other family is being deleted. Read fresh, so a
    second look under the locks sees what changed meanwhile."""
    return await session.scalar(
        select(UnitConnection)
        .where(UnitConnection.id == connection_id, connection_of(family_id))
        .execution_options(populate_existing=True)
    )


async def _member_name(session: AsyncSession, member_id: uuid.UUID) -> str | None:
    m = await session.get(FamilyMember, member_id)
    return readable_name(m) if m else None


async def _family_name(session: AsyncSession, family_id: uuid.UUID) -> str | None:
    f = await session.get(Family, family_id)
    return f.name if f and f.erasure_requested_at is None else None


async def _live_release(
    session: AsyncSession, grant: BreakGlassGrant
) -> BreakGlassLiveReleaseOut | None:
    """What the grant's live released link(s) carry, so the owner's grant dialog can warn before
    a save that would end them. The union of their scopes; ``[]`` when any scope is one
    this server no longer knows (any change of terms ends that link)."""
    links = [link for _, link in await live_released_links(session, grant.id)]
    if not links:
        return None
    scopes = [link_sections(link) for link in links]
    sections = (
        []
        if any(not scope for scope in scopes)
        else [s for s in REPORT_SECTIONS if any(s in scope for scope in scopes)]
    )
    return BreakGlassLiveReleaseOut(
        sections=sections, include_private=any(link.include_tier2 for link in links)
    )


async def _grant_out(
    session: AsyncSession,
    grant: BreakGlassGrant,
    *,
    caller_id: uuid.UUID,
    owner_side: bool = True,
    names: Mapping[uuid.UUID, str] = _NO_NAMES,
) -> BreakGlassGrantOut:
    """``owner_side=False`` for the grantee's list: the sealed approval is the owner family's
    own record and never leaves it. ``names`` are the owner family's own (:func:`family_names`);
    the grantee gets a name only when it isn't sealed. ``can_set_keys`` says only whether the
    CALLER created the grant (the one login that may send its emergency keys), never who did."""
    from app.models.outward import EmergencySnapshot
    from app.security.outward_seal import b64u

    conn = await session.get(UnitConnection, grant.connection_id)
    other = conn.other_family(grant.family_id) if conn else None
    snapshot = await session.get(EmergencySnapshot, grant.id)
    return BreakGlassGrantOut(
        id=grant.id,
        member_id=grant.member_id,
        member_name=names.get(grant.member_id) or await _member_name(session, grant.member_id),
        connection_id=grant.connection_id,
        other_family_name=await _family_name(session, other) if other else None,
        sections=_literal_sections(grant),  # empty = all (kept empty for the client label)
        delay_hours=grant.delay_hours,
        include_private=grant.include_private,
        link_expires_days=grant.link_expires_days,
        active=grant.active,
        created_at=grant.created_at,
        live_release=await _live_release(session, grant) if owner_side else None,
        key_epoch=grant.key_epoch,
        rekey_required=grant.active
        and (
            not is_sealed_grant(grant)
            or grant.epoch_released
            # No creator: nobody's address matches the sealed share, so it cannot release.
            or grant.created_by_user_id is None
        ),
        snapshot_as_of=snapshot.as_of
        if snapshot is not None and snapshot.epoch == grant.key_epoch
        else None,
        sealed_approval=b64u(grant.sealed_approval)
        if owner_side and grant.sealed_approval is not None
        else None,
        can_set_keys=owner_side
        and grant.created_by_user_id is not None
        and grant.created_by_user_id == caller_id,
    )


async def _require_emergency_keys(
    session: AsyncSession,
    grant: BreakGlassGrant,
    keys: EmergencyKeys | None,
    *,
    grantee_family_id: uuid.UUID,
    needed: bool,
    new: bool = False,
) -> None:
    """A grant carries device-made emergency keys. ``needed``: the edit invalidates the current keys
    (reactivation, a changed delay or private scope) or there are none yet. A NEW grant
    takes none: the keys bind the grant's id, so the device sets them once it exists (until
    then the grant reads ``rekey_required`` and a release carries no copy)."""
    if not grant.active:
        return
    if new:
        if keys is not None:
            raise outward_error(
                status.HTTP_409_CONFLICT,
                "grant_not_created",
                "Create the emergency access first, then set its keys.",
            )
        return
    if keys is None:
        if needed or not is_sealed_grant(grant):
            raise outward_error(
                status.HTTP_409_CONFLICT,
                "emergency_keys_required",
                "Update the app to set up emergency access for this family.",
            )
        return
    await apply_emergency_keys(
        session,
        grant,
        epoch=keys.epoch,
        wrapped_share_a=keys.wrapped_share_a,
        wrapped_share_b=keys.wrapped_share_b,
        wrapped_emergency_key=keys.wrapped_emergency_key,
        approval=keys.approval,
        grantee_family_id=grantee_family_id,
    )


async def _request_out(
    session: AsyncSession,
    req: BreakGlassRequest,
    *,
    emergency: EmergencyReleaseOut | None = None,
    grantee_view: bool = False,
    names: Mapping[uuid.UUID, str] = _NO_NAMES,
) -> BreakGlassRequestOut:
    """A request as its history shows it. A pending request shows the grant's live terms
    (what a release will use); any other shows the terms snapshotted on the request — what was
    released, or what was asked for. The grantee sees the person's name as it was when they
    asked, so a later rename never reaches them; the owner sees their own person's live name,
    from ``names``."""
    grant = await session.get(BreakGlassGrant, req.grant_id)
    requester_family = None
    if grant is not None:
        conn = await session.get(UnitConnection, grant.connection_id)
        if conn is not None:
            requester_family = await _family_name(session, conn.other_family(grant.family_id))
    if req.status != "pending" and req.sections is not None:
        sections = [s for s in req.sections.split(",") if s]
        include_private = bool(req.include_private)
    else:
        sections = _literal_sections(grant) if grant else []
        include_private = grant.include_private if grant else False
    if grantee_view and req.member_name is not None:
        member_name: str | None = req.member_name
    else:
        member_name = (
            names.get(grant.member_id) or await _member_name(session, grant.member_id)
            if grant
            else None
        )
    return BreakGlassRequestOut(
        id=req.id,
        grant_id=req.grant_id,
        member_id=grant.member_id if grant else req.family_id,
        member_name=member_name,
        requester_family_name=requester_family,
        sections=sections,
        include_private=include_private,
        status=req.status,
        reason=req.reason,
        veto_deadline=req.veto_deadline,
        released_at=req.released_at,
        created_at=req.created_at,
        emergency=emergency,
    )


# --------------------------------------------------------------------------------------
# Owner side — manage standing grants + veto/monitor requests.
# --------------------------------------------------------------------------------------


@router.get("/families/{family_id}/break-glass-grants", response_model=list[BreakGlassGrantOut])
async def list_grants(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[BreakGlassGrantOut]:
    """Owner/admin: every grant. Anyone else: only grants that cover their own person."""
    query = select(BreakGlassGrant).where(
        BreakGlassGrant.family_id == family_id,
        BreakGlassGrant.connection_id.in_(
            select(UnitConnection.id).where(connection_of(family_id))
        ),
    )
    if not await user_is_admin(session, current.user.id, family_id):
        query = query.where(
            BreakGlassGrant.member_id.in_(
                await _own_member_ids(session, family_id, current.user.id)
            )
        )
    rows = list(
        (await session.execute(query.order_by(BreakGlassGrant.created_at.desc()))).scalars()
    )
    names = await family_names(session, family_id, {g.member_id for g in rows})
    return [await _grant_out(session, g, caller_id=current.user_id, names=names) for g in rows]


CONTACT_KEY_UNAVAILABLE = {
    "code": "contact_key_unavailable",
    "message": "The other family can't receive emergency access yet.",
}


@router.get(
    "/families/{family_id}/break-glass-contacts/{connection_id}/key",
    response_model=EmergencyContactKeyOut,
    responses={
        404: {"description": "Not found: no accepted connection of this family."},
        409: {
            "description": (
                "contact_key_unavailable (the other family holds no verified vault key)."
            )
        },
    },
)
async def get_emergency_contact_key(
    family_id: uuid.UUID,
    connection_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> EmergencyContactKeyOut:
    """Owner/admin, for a grant's create or rekey (ADR-0061): the other family's vault
    public key on an accepted connection, after the server's authenticity check. Nothing
    else about that family is returned.

    Trust: ``pub_vault_owner_sig`` is passed through but unchecked, since
    no route gives the contact owner's signing key. A device makes keys only against settings
    a person approved: on a save the person can compare the contact's safety code (computed
    from this key) out of band, and an automatic rekey requires this key's SHA-256 and family
    to match the grant's sealed approval (ADR-0061)."""
    from app.models.family_key import FamilyKey
    from app.security.boundary import verify_pub_vault_mac
    from app.security.envelope import SLOT_STANDARD
    from app.security.outward_seal import b64u
    from app.services.cost_admission import admit_contact_key

    await admit_contact_key(redis, current.user_id)
    await _require_break_glass(session, current.user_id, family_id, write=False)
    conn = await _connection(session, family_id, connection_id)
    if conn is None or conn.status != ConnectionStatus.accepted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    contact_id = conn.other_family(family_id)
    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == contact_id))
    if fk is None or fk.pub_vault is None:
        raise HTTPException(status.HTTP_409_CONFLICT, CONTACT_KEY_UNAVAILABLE)
    try:
        await verify_pub_vault_mac(
            contact_id,
            key_epoch=fk.key_epoch,
            slot=SLOT_STANDARD,
            pub_vault=fk.pub_vault,
            stored_sig=fk.pub_vault_sig,
        )
    except PermissionError:
        raise HTTPException(status.HTTP_409_CONFLICT, CONTACT_KEY_UNAVAILABLE) from None
    sig = fk.pub_vault_sig
    return EmergencyContactKeyOut(
        family_id=contact_id,
        key_epoch=fk.key_epoch,
        pub_vault=b64u(bytes(fk.pub_vault)),
        pub_vault_owner_sig=b64u(bytes(sig[:64])) if sig and len(sig) >= 96 else None,
    )


@router.post(
    "/families/{family_id}/break-glass-grants",
    response_model=BreakGlassGrantOut,
    status_code=status.HTTP_201_CREATED,
    responses=SHARING_RESPONSES,
)
async def create_grant(
    family_id: uuid.UUID,
    req: BreakGlassGrantCreate,
    request: Request,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> BreakGlassGrantOut:
    await _require_break_glass(session, current.user.id, family_id)
    await get_member(session, family_id, req.member_id, named=False)
    conn = await _connection(session, family_id, req.connection_id)
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    if conn.status != ConnectionStatus.accepted:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "connection is not active")
    # One grant per (member, connection) — updating re-uses the same row.
    same_grant = select(BreakGlassGrant).where(
        BreakGlassGrant.family_id == family_id,
        BreakGlassGrant.member_id == req.member_id,
        BreakGlassGrant.connection_id == req.connection_id,
    )
    existing = await session.scalar(same_grant)
    if (
        req.include_private
        and not (existing is not None and existing.include_private)
        and await _private_needs_subject(session, req.member_id, current.user.id)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_SUBJECT_ONLY)
    await require_sharing_auth(request, current, session, redis, family_id)
    # A disconnect or a deletion of either side waits for these locks or has finished, and the
    # caller may have lost their role: look again.
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await require_bridge_admin(session, current.user_id, family_id)
    await get_member(session, family_id, req.member_id, named=False)
    conn = await _connection(session, family_id, req.connection_id)
    if conn is None or conn.status != ConnectionStatus.accepted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    existing = await session.scalar(same_grant)
    if existing is not None:
        # Recheck the subject-only rule against the row as it stands under the cut's lock
        # order: the covered person may have switched private data off since the first read.
        existing, locked_conn = await lock_grant(session, existing.id)
        if (
            existing is None
            or locked_conn is None
            or locked_conn.status != ConnectionStatus.accepted
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, "This changed meanwhile. Try again.")
        if req.emergency_keys is not None and existing.created_by_user_id != current.user_id:
            # The same creator-only rule as PATCH: this route re-uses the row,
            # so another admin's keys would replace the creator's epoch and approval.
            raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_KEYS_CREATOR_ONLY)
    await require_family_admin(family_id, await refresh_current_user(session, current), session)
    if (
        req.include_private
        and not (existing is not None and existing.include_private)
        and await _private_needs_subject(session, req.member_id, current.user_id)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_SUBJECT_ONLY)
    grant = existing or BreakGlassGrant(
        family_id=family_id,
        member_id=req.member_id,
        connection_id=req.connection_id,
        created_by_user_id=current.user_id,
    )
    unchanged = existing is not None and (
        existing.active
        and existing.delay_hours == req.delay_hours
        and existing.include_private == req.include_private
    )
    rescoped = existing is not None and existing.sections != _sections_csv(req.sections)
    # Every client edits a grant by re-saving it here, so this is where a narrowing lands.
    terms_changed = existing is not None and (
        (existing.sections or "") != _sections_csv(req.sections)
        or existing.include_private != req.include_private
    )
    grant.sections = _sections_csv(req.sections)
    grant.delay_hours = req.delay_hours
    grant.include_private = req.include_private
    grant.link_expires_days = req.link_expires_days
    grant.active = True
    if existing is None:
        session.add(grant)
    await session.flush()
    await _require_emergency_keys(
        session,
        grant,
        req.emergency_keys,
        grantee_family_id=conn.other_family(family_id),
        needed=not unchanged,
        new=existing is None,
    )
    if rescoped and req.emergency_keys is None:
        await retire_grant_snapshot(session, grant, reason="emergency scope changed")
    # Rule A: a released link beyond the new terms ends now, under the grant lock.
    ended = (
        await end_links_beyond_terms(session, grant, principal=current.principal)
        if terms_changed
        else 0
    )
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=str(current.user_id),
        action=AuditAction.break_glass_grant,
        family_id=family_id,
        resource=str(req.member_id),
        reason=f"private={'yes' if req.include_private else 'no'}, {req.delay_hours}h window",
        details=AuditDetails(related_ids=(grant.id,)),
    )
    await session.commit()
    for fid in (family_id, conn.other_family(family_id)):
        await publish_change(redis, fid, "break-glass")
        if ended:
            await publish_change(redis, fid, "notifications")  # the ended link's bells
    names = await family_names(session, family_id, {grant.member_id}, work_done=True)
    return await _grant_out(session, grant, caller_id=current.user_id, names=names)


@router.patch(
    "/families/{family_id}/break-glass-grants/{grant_id}",
    response_model=BreakGlassGrantOut,
    responses=SHARING_RESPONSES,
)
async def update_grant(
    family_id: uuid.UUID,
    grant_id: uuid.UUID,
    req: BreakGlassGrantUpdate,
    request: Request,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> BreakGlassGrantOut:
    grant = await session.get(BreakGlassGrant, grant_id)
    if grant is None or grant.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    changes = req.model_dump(exclude_unset=True)
    if _changes_more_than_switch_off(grant, changes):
        # Switching off stays possible with the feature off; nothing else does.
        await _require_break_glass(session, current.user.id, family_id)
    if (
        changes.get("include_private")
        and not grant.include_private
        and await _private_needs_subject(session, grant.member_id, current.user.id)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_SUBJECT_ONLY)
    # Anything but switching off can widen the grant as far as creating one, so it needs the
    # same proof. Waits on Redis, so it precedes the lock.
    sharing_proved = False
    if _changes_more_than_switch_off(grant, changes):
        await require_sharing_auth(request, current, session, redis, family_id)
        sharing_proved = True
    # The cut's order: family freeze, then the grant row, then its links and requests.
    grant, conn = await lock_grant(session, grant_id)
    if grant is None or conn is None or grant.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    await require_family_admin(family_id, await refresh_current_user(session, current), session)
    if not sharing_proved and _changes_more_than_switch_off(grant, changes):
        raise recent_auth_required("sharing")  # changed since the unlocked look
    if (
        changes.get("include_private")
        and not grant.include_private
        and await _private_needs_subject(session, grant.member_id, current.user_id)
    ):
        # The covered person may have switched it off since the unlocked look.
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_SUBJECT_ONLY)
    # Disconnect, or the deletion of the other family, switched this grant off. From then on the
    # grant is frozen: switching it back on, or changing its terms, would show the ex-family the
    # person and the new terms again (their request history renders the live grant). Switching
    # it off is still allowed.
    edits = {k for k, v in changes.items() if v is not None} - {"active"}
    if changes.get("active") or edits:
        await require_bridge_admin(session, current.user_id, family_id)
        if (
            conn.status != ConnectionStatus.accepted
            or await _connection(session, family_id, conn.id) is None
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "this connection has ended — emergency access can only be switched off",
            )
        await get_member(session, family_id, grant.member_id, named=False)  # not being deleted
    if req.emergency_keys is not None:
        await _require_break_glass(session, current.user_id, family_id)
        if grant.created_by_user_id != current.user_id:
            # Every grant's keys come from its creator's device: a private
            # grant's K_emergency is sealed under the DK_Private only that device holds for it,
            # and a standard grant's new epoch must not be replaced by another admin's. A grant
            # whose creator has gone (NULL) is never rekeyed; it is switched off and recreated.
            raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_KEYS_CREATOR_ONLY)
    was_active = grant.active
    before = (grant.sections, grant.delay_hours, grant.include_private)
    terms_changed = (
        changes.get("sections") is not None
        and _sections_csv(changes["sections"]) != (grant.sections or "")
    ) or (
        changes.get("include_private") is not None
        and changes["include_private"] != grant.include_private
    )
    if "sections" in changes and changes["sections"] is not None:
        grant.sections = _sections_csv(changes["sections"])
    if "delay_hours" in changes and changes["delay_hours"] is not None:
        grant.delay_hours = changes["delay_hours"]
    if "include_private" in changes and changes["include_private"] is not None:
        grant.include_private = changes["include_private"]
    if "link_expires_days" in changes and changes["link_expires_days"] is not None:
        grant.link_expires_days = changes["link_expires_days"]
    if "active" in changes and changes["active"] is not None:
        grant.active = changes["active"]
        # Deactivating cuts access — also revoke any already-released (password-less, possibly
        # Tier-2) emergency link, not just block new requests, and retire its requests now,
        # exactly as an erasure cut does (the grantee never tells the two apart).
        if not grant.active:
            clear_emergency_keys(grant)
            await revoke_grant_links(session, grant.id)
            await retire_grant_blobs(session, grant, reason="emergency access switched off")
            await retire_grant_requests(session, grant.id)
    if grant.active:
        # The HSM frame binds the delay and the key's slot binds the private scope, so either
        # change (or switching back on) needs a new key epoch from the owner's device.
        await _require_emergency_keys(
            session,
            grant,
            req.emergency_keys,
            grantee_family_id=conn.other_family(family_id),
            needed=not was_active
            or before[1] != grant.delay_hours
            or before[2] != grant.include_private,
        )
        if before[0] != grant.sections and req.emergency_keys is None:
            await retire_grant_snapshot(session, grant, reason="emergency scope changed")
    # Rule A: a narrowed grant ends a released link that goes beyond its new terms.
    ended = (
        await end_links_beyond_terms(session, grant, principal=current.principal)
        if terms_changed and grant.active
        else 0
    )
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=str(current.user_id),  # plain value: the freeze may restart the transaction
        action=AuditAction.break_glass_grant,
        family_id=family_id,
        resource=str(grant.member_id),
        details=AuditDetails(related_ids=(grant.id,)),
    )
    await session.commit()
    # A dead connection's ex-family hears nothing about this grant any more; the owner's
    # own clients still refresh.
    targets = [family_id]
    if conn.status == ConnectionStatus.accepted:
        targets.append(conn.other_family(family_id))
    for fid in targets:
        await publish_change(redis, fid, "break-glass")
        if changes.get("active") is False or ended:
            await publish_change(redis, fid, "notifications")  # retired request bells
    names = await family_names(session, family_id, {grant.member_id}, work_done=True)
    return await _grant_out(session, grant, caller_id=current.user_id, names=names)


@router.delete(
    "/families/{family_id}/break-glass-grants/{grant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_grant(
    family_id: uuid.UUID,
    grant_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Owner/admin, or the login the grant covers, withdraws it."""
    grant = await session.get(BreakGlassGrant, grant_id)
    if (
        grant is None
        or grant.family_id != family_id
        or not await _admin_or_subject(session, family_id, grant.member_id, current.user.id)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    # The cut's order: family freeze, then the grant row, then its links and requests. The
    # grantee family is found through the connection — loaded here, before the grant goes.
    grant, conn = await lock_grant(session, grant_id)
    if grant is None or conn is None or grant.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    await refresh_current_user(session, current)
    if not await _admin_or_subject(session, family_id, grant.member_id, current.user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    # The person, only where someone else set the grant up: securing this login lists it then.
    others = (grant.member_id,) if grant.created_by_user_id != current.user_id else ()
    # Revoke any already-released emergency link BEFORE the request rows cascade away with the
    # grant — otherwise a password-less Tier-2 report stays openable after the owner cut access.
    await revoke_grant_links(session, grant.id)
    await retire_grant_blobs(session, grant, reason="emergency access deleted")
    await session.delete(grant)
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=str(current.user_id),  # plain value: the freeze may restart the transaction
        action=AuditAction.break_glass_grant_revoke,
        family_id=family_id,
        resource=str(grant_id),
        details=AuditDetails(related_ids=others),
    )
    await session.commit()
    # Nothing to the ex-family of a dead connection.
    targets = [family_id]
    if conn.status == ConnectionStatus.accepted:
        targets.append(conn.other_family(family_id))
    for fid in targets:
        await publish_change(redis, fid, "break-glass")


@router.get("/families/{family_id}/break-glass-requests", response_model=list[BreakGlassRequestOut])
async def list_incoming_requests(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[BreakGlassRequestOut]:
    # Read-only: the owner sees stored status and can veto a still-pending request right up
    # until the grantee actually retrieves it (more owner-protective). The owner poll must NOT
    # mint the link — the release (and its one-time token) belongs solely to the grantee's own
    # resolve, so the token can never be minted-and-discarded here. A non-admin sees only
    # requests about their own person.
    query = (
        select(BreakGlassRequest)
        .join(BreakGlassGrant, BreakGlassGrant.id == BreakGlassRequest.grant_id)
        .where(
            BreakGlassRequest.family_id == family_id,
            BreakGlassGrant.connection_id.in_(
                select(UnitConnection.id).where(connection_of(family_id))
            ),
        )
    )
    if not await user_is_admin(session, current.user.id, family_id):
        query = query.where(
            BreakGlassGrant.member_id.in_(
                await _own_member_ids(session, family_id, current.user.id)
            )
        )
    rows = list(
        (await session.execute(query.order_by(BreakGlassRequest.created_at.desc()))).scalars()
    )
    subjects = await session.scalars(
        select(BreakGlassGrant.member_id).where(
            BreakGlassGrant.id.in_({r.grant_id for r in rows}),
        )
    )
    names = await family_names(session, family_id, set(subjects))
    return [await _request_out(session, r, names=names) for r in rows]


@router.post(
    "/families/{family_id}/break-glass-requests/{request_id}/veto",
    response_model=BreakGlassRequestOut,
)
async def veto(
    family_id: uuid.UUID,
    request_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> BreakGlassRequestOut:
    """Owner/admin, or the login the request is about, stops it."""
    req = await session.get(BreakGlassRequest, request_id)
    subject_grant = await session.get(BreakGlassGrant, req.grant_id) if req is not None else None
    if (
        req is None
        or req.family_id != family_id
        or not (
            await user_is_admin(session, current.user.id, family_id)
            or (
                subject_grant is not None
                and subject_grant.member_id
                in await _own_member_ids(session, family_id, current.user.id)
            )
        )
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "request not found")
    await veto_request(session, req=req, actor_user_id=current.user.id)
    await session.commit()
    # Read after commit, so the owner may have deleted the grant meanwhile: the veto still
    # stands — only the grantee hint (found through the grant's connection) is skipped.
    await publish_change(redis, req.family_id, "break-glass")
    grant = await session.get(BreakGlassGrant, req.grant_id)
    conn = await session.get(UnitConnection, grant.connection_id) if grant else None
    if conn is not None and conn.status == ConnectionStatus.accepted:  # not an ex-family
        await publish_change(redis, conn.other_family(req.family_id), "break-glass")
    subjects = {grant.member_id} if grant else set()
    names = await family_names(session, family_id, subjects, work_done=True)
    return await _request_out(session, req, names=names)


# --------------------------------------------------------------------------------------
# Grantee side — invoke a grant and resolve it.
# --------------------------------------------------------------------------------------


@router.get(
    "/connections/{connection_id}/break-glass-grants",
    response_model=list[BreakGlassGrantOut],
)
async def list_available_grants(
    connection_id: uuid.UUID,
    family_id: uuid.UUID = Query(description=ACTING_FAMILY),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[BreakGlassGrantOut]:
    """Grantee-facing: the active grants the OTHER side has made to this connection — i.e.
    which people the caller may request emergency access to. The owner chose to grant these,
    so exposing the (Tier-0) member name + terms to the grantee is intended."""
    conn = await require_connection_side(
        session, current.user_id, family_id, connection_id, role=Role.viewer
    )
    # The grants were made over THIS relationship: once it is no longer accepted, the
    # ex-family sees none of them, whatever a grant's own switch says.
    if conn.status != ConnectionStatus.accepted:
        return []
    owner_family = conn.other_family(family_id)
    rows = list(
        (
            await session.execute(
                select(BreakGlassGrant)
                .where(
                    BreakGlassGrant.family_id == owner_family,
                    BreakGlassGrant.connection_id == connection_id,
                    BreakGlassGrant.active.is_(True),
                    # An erasing person's grant disappears like a switched-off one.
                    ~pending_erasure_predicate(
                        family_id=owner_family, member_id=BreakGlassGrant.member_id
                    ),
                )
                .order_by(BreakGlassGrant.created_at.desc())
            )
        ).scalars()
    )
    return [await _grant_out(session, g, caller_id=current.user_id, owner_side=False) for g in rows]


@router.post(
    "/connections/{connection_id}/break-glass",
    response_model=BreakGlassRequestOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_break_glass(
    connection_id: uuid.UUID,
    req: BreakGlassRequestCreate,
    family_id: uuid.UUID = Query(description=ACTING_FAMILY),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> BreakGlassRequestOut:
    # Invoking break-glass is a consequential connection action (it can release another
    # family's private data), so — like accept/reject/revoke — it's owner/admin only, not any
    # member. A read-only viewer must not be able to trigger a release.
    conn = await require_connection_side(
        session, current.user_id, family_id, connection_id, role=Role.admin
    )
    await _require_break_glass(session, current.user.id, family_id)
    if conn.status != ConnectionStatus.accepted:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "connection is not active")
    owner_family = conn.other_family(family_id)
    # An unknown, foreign, erasing or ungranted person gets the one emergency refusal.
    # Tier-0 only: the caller can't (and needn't) read the other family's names.
    await require_member_present(session, owner_family, req.member_id, detail=REPORT_UNAVAILABLE)
    grant = await active_grant_for(
        session,
        owner_family_id=owner_family,
        connection_id=connection_id,
        member_id=req.member_id,
    )
    if grant is None or not await break_glass_enabled(
        session, grant.created_by_user_id, owner_family
    ):
        # The owner never pre-authorised this (or withdrew it, or the owner's side has the
        # feature off) — break-glass can't be self-granted.
        raise emergency_unavailable()
    created = await create_request(
        session,
        connection=conn,
        grant=grant,
        current=current,
        reason=req.reason,
    )
    await session.commit()
    await publish_change(redis, grant.family_id, "break-glass")
    await publish_change(redis, grant.family_id, "notifications")  # the owner's veto entry
    await publish_change(redis, family_id, "break-glass")
    return await _request_out(session, created, grantee_view=True)


@router.get("/connections/{connection_id}/break-glass", response_model=list[BreakGlassRequestOut])
async def list_outgoing_requests(
    connection_id: uuid.UUID,
    family_id: uuid.UUID = Query(description=ACTING_FAMILY),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[BreakGlassRequestOut]:
    conn = await require_connection_side(
        session, current.user_id, family_id, connection_id, role=Role.viewer
    )
    # The poll is also the release: with the feature off it neither releases nor lists.
    # Any member may read it, so the switch is checked as a read here.
    await _require_break_glass(session, current.user.id, family_id, write=False)
    owner_family = conn.other_family(family_id)
    # Requests this connection has made (grants owned by the OTHER side, via this connection).
    grant_ids = list(
        (
            await session.execute(
                select(BreakGlassGrant.id).where(
                    BreakGlassGrant.family_id == owner_family,
                    BreakGlassGrant.connection_id == connection_id,
                )
            )
        ).scalars()
    )
    if not grant_ids:
        return []
    rows = list(
        (
            await session.execute(
                select(BreakGlassRequest)
                .where(BreakGlassRequest.grant_id.in_(grant_ids))
                .order_by(BreakGlassRequest.created_at.desc())
            )
        ).scalars()
    )
    out: list[BreakGlassRequestOut] = []
    sealed: dict[uuid.UUID, EmergencyReleaseOut] = {}
    # Releasing hands over a (possibly Tier-2) one-time link and ends the owner's veto
    # window — the same authority as invoking the grant (owner/admin). Any other member's poll
    # is a pure read: nothing resolves or commits, and a due request stays vetoable.
    if await user_is_admin(session, current.user.id, family_id):
        for req in rows:
            await resolve_request(session, req=req, current=current, released=sealed)
        await session.commit()
        if sealed:
            await publish_change(redis, owner_family, "break-glass")
            await publish_change(redis, family_id, "break-glass")
            await publish_change(redis, family_id, "notifications")  # "link ready" entry
    for req in rows:
        # The link's token is only available the moment it is minted; afterwards the grantee
        # re-opens the report from the link they already received.
        out.append(
            await _request_out(session, req, emergency=sealed.get(req.id), grantee_view=True)
        )
    return out


@router.post(
    "/connections/{connection_id}/break-glass/{request_id}/reissue",
    response_model=BreakGlassRequestOut,
    responses=SHARING_RESPONSES,
)
async def reissue_break_glass_link(
    connection_id: uuid.UUID,
    request_id: uuid.UUID,
    request: Request,
    family_id: uuid.UUID = Query(description=ACTING_FAMILY),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> BreakGlassRequestOut:
    """Replace a lost emergency link. The one-time URL is returned once; if that response was
    lost, an owner/admin of the requesting family gets a fresh link here — same scope and same
    expiry as the released one (never wider, never longer), no new veto window — and the
    previous link stops working. Every refusal after the caller's own role check is one 404,
    "This report is unavailable.": an unknown or foreign request, an ended connection, a
    switched-off grant, a request never released, a revoked or expired link, or a person
    being deleted all read the same (an erasure is never told apart from a revocation)."""
    # Checked before the request is even loaded, so a non-admin learns nothing about it.
    conn = await require_connection_side(
        session, current.user_id, family_id, connection_id, role=Role.admin
    )
    await _require_break_glass(session, current.user.id, family_id)
    await rate_limit(
        redis, f"break-glass-reissue:user:{current.user.id}", limit=10, window_seconds=3600
    )
    owner_family = conn.other_family(family_id)
    req = await session.get(BreakGlassRequest, request_id)
    grant = await session.get(BreakGlassGrant, req.grant_id) if req is not None else None
    # Bound to a grant the OTHER side owns on THIS connection — any other id reads as absent.
    if (
        req is None
        or grant is None
        or grant.connection_id != connection_id
        or grant.family_id != owner_family
    ):
        raise emergency_unavailable()
    link = (
        await session.get(ProfileShareLink, req.released_link_id)
        if req.released_link_id is not None
        else None
    )
    expires = None
    if link is not None:  # a naive expires_at (the SQLite lane) is UTC
        expires = link.expires_at.replace(tzinfo=link.expires_at.tzinfo or datetime.UTC)
    if not (
        conn.status == ConnectionStatus.accepted
        and grant.active
        and await break_glass_enabled(session, grant.created_by_user_id, owner_family)
        and req.status == "released"
        and link is not None
        and link.revoked_at is None
        and expires is not None
        and expires > datetime.datetime.now(datetime.UTC)
    ):
        raise emergency_unavailable()
    await require_sharing_auth(request, current, session, redis, family_id)
    emergency = await reissue_sealed_release(
        session, req=req, grant=grant, old_link=link, current=current
    )
    await session.commit()
    for fid in (owner_family, family_id):
        await publish_change(redis, fid, "break-glass")
    return await _request_out(session, req, emergency=emergency, grantee_view=True)
