"""Endpoints about the currently authenticated user."""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import admit_authenticated
from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.audit import SECURITY_ACTIVITY_PREDICATE, ActorType, AuditAction, AuditLog
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.realtime import publish_change, publish_user_change
from app.schemas import ONBOARDING_GOALS, MeResponse, ProfileUpdate, SecurityActivityOut, UnitOut
from app.security.tno_metadata import is_tno_v3_family
from app.services import email_verification as ev
from app.services.email import email_delivery_configured
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    require_target_policy,
    resolve_target_flags,
)
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.passkeys import has_passkey
from app.services.password_reset_hold import hold_kind, hold_release_at
from app.services.ratelimit import auth_finish, security_store_unavailable

router = APIRouter(tags=["users"])


async def _me_response(current: CurrentUser, session: AsyncSession) -> MeResponse:
    rows = (
        await session.execute(
            select(
                Family,
                Membership.role,
                Membership.pending_role,
                and_(
                    FamilyKey.id.is_not(None),
                    FamilyKey.recovery_holder_user_id.is_(None),
                ),
            )
            .join(Membership, Membership.family_id == Family.id)
            .outerjoin(FamilyKey, FamilyKey.family_id == Family.id)
            .where(Membership.user_id == current.user.id)
        )
    ).all()
    return MeResponse(
        id=current.user.id,
        email=current.user.email,
        email_status=ev.email_status(current.user),
        pending_email=await ev.pending_email_for(session, current.user.id),
        reset_hold_release_at=await hold_release_at(session, current.user.id),
        reset_hold_kind=await hold_kind(session, current.user),
        mfa_enrolled=current.user.totp_enabled or await has_passkey(session, current.user.id),
        email_configured=email_delivery_configured(),
        display_name=current.user.display_name,
        is_superuser=current.user.is_superuser,
        is_demo=current.user.is_demo,
        country=current.user.country,
        timezone=current.user.timezone,
        date_style=current.user.date_style,
        time_style=current.user.time_style,
        temperature_unit=current.user.temperature_unit,
        unit_system=current.user.unit_system,
        location_cell=current.user.location_cell,
        hidden_features=current.user.hidden_features or [],
        favorite_hubs=current.user.favorite_hubs or [],
        onboarding=current.user.onboarding or {},
        goals=current.user.goals or [],
        disclaimer_acknowledged_at=current.user.disclaimer_acknowledged_at,
        units=[
            UnitOut(
                id=f.id,
                name=f.name,
                is_personal=f.is_personal,
                role=role,
                pending_role=pending_role,
            )
            for f, role, pending_role, _ in rows
        ],
        recovery_phrase_needed=[]
        if current.user.is_demo
        else [f.id for f, role, _, unheld in rows if role == Role.owner and unheld],
    )


@router.get("/me", response_model=MeResponse)
async def me(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> MeResponse:
    return await _me_response(current, session)


@router.patch("/me", response_model=MeResponse)
async def update_me(
    req: ProfileUpdate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeResponse:
    """Self-service profile edits: display name and self-declared country (the latter
    drives geolocation-based feature-flag targeting — no IP inspection)."""
    renamed_family_ids: list[uuid.UUID] = []
    if req.display_name is not None and req.display_name.strip():
        new_name = req.display_name.strip()
        if new_name != current.user.display_name:
            current.user.display_name = new_name
            # Renaming the ACCOUNT renames the person: every FamilyMember row this login
            # owns (their "self" in each co-owned unit) follows, so the tree/people pages
            # and the Settings profile never disagree about who you are. Families that hold
            # their own keys are the exception (below).
            selves = (
                await session.execute(
                    select(FamilyMember).where(FamilyMember.user_id == current.user.id)
                )
            ).scalars()
            for m in selves:
                if await is_tno_v3_family(session, m.family_id):
                    # A family that holds its own keys keeps the name only as ciphertext, and
                    # this request carries no key for it: the client renames that person
                    # through the member edit, which does. Never write the name in clear.
                    continue
                m.display_name = new_name
                renamed_family_ids.append(m.family_id)
                await record_audit(
                    session,
                    actor_type=ActorType.user,
                    actor_id=str(current.user.id),
                    action=AuditAction.member_update,
                    family_id=m.family_id,
                    resource=str(m.id),
                    reason="renamed via profile settings",
                )
    # country is normalised in the schema; "" → None clears it. Distinguish "not sent"
    # from "cleared" by checking the field was provided.
    if "country" in req.model_fields_set:
        current.user.country = req.country
    if "timezone" in req.model_fields_set:
        current.user.timezone = (req.timezone or "").strip() or None
    if "date_style" in req.model_fields_set:
        current.user.date_style = req.date_style
    if "time_style" in req.model_fields_set:
        current.user.time_style = req.time_style
    if "temperature_unit" in req.model_fields_set:
        current.user.temperature_unit = req.temperature_unit
    if "unit_system" in req.model_fields_set:
        current.user.unit_system = req.unit_system
    if "location_cell" in req.model_fields_set:
        current.user.location_cell = (req.location_cell or "").strip() or None
    if req.hidden_features is not None:
        # Replace wholesale; dedup (preserve order) and cap as light defence against bloat.
        # Unknown keys are harmless — they simply never match a feature on the clients.
        deduped = list(dict.fromkeys(str(k) for k in req.hidden_features))
        current.user.hidden_features = deduped[:100]
    if req.favorite_hubs is not None:
        # Starred condition hubs (record ids), same replace/dedup/cap treatment. A stale
        # id (deleted record) is harmless — the clients drop ids they can't resolve.
        current.user.favorite_hubs = list(dict.fromkeys(str(k) for k in req.favorite_hubs))[:50]
    if req.onboarding is not None:
        # Merge the provided keys into the existing progress (never replace the whole dict,
        # so one page marking itself done/skipped can't wipe another's state). Only "done" /
        # "skipped" are meaningful; ignore other values. Capped as light defence against bloat.
        merged = dict(current.user.onboarding or {})
        for k, v in req.onboarding.items():
            if v in ("done", "skipped"):
                merged[str(k)[:40]] = v
        current.user.onboarding = dict(list(merged.items())[:100])
    if req.goals is not None:
        # Replace wholesale. Closed set, deduped, in the fixed registry order, so a newer
        # client's unknown id (or a repeat) is dropped rather than stored.
        wanted = set(req.goals)
        current.user.goals = [g for g in ONBOARDING_GOALS if g in wanted]
    # One-time medical-advice acknowledgment. Only ever sets (never clears), and only the
    # first time, so re-sending keeps the original timestamp.
    if req.acknowledge_disclaimer and current.user.disclaimer_acknowledged_at is None:
        current.user.disclaimer_acknowledged_at = datetime.datetime.now(tz=datetime.UTC)
    await session.commit()
    # Nudge this user's OTHER open devices to refetch /me (unit system, timezone, temp unit, …).
    await publish_user_change(redis, current.user.id, "profile")
    # A rename touched FamilyMember rows — refresh co-members' people/tree views live.
    for fid in dict.fromkeys(renamed_family_ids):
        await publish_change(redis, fid, "members")
        await publish_change(redis, fid, "tree")
    return await _me_response(current, session)


def security_activity_statement(
    user_id: uuid.UUID, *, limit: int, cursor: tuple[datetime.datetime, uuid.UUID] | None
) -> Select[Any]:
    """Newest first through ``ix_audit_logs_actor_security``. Filtered on ``actor_id`` alone: a
    worker-written row about this login (a reset hold released or cancelled) carries the login's
    id with ``actor_type=worker``, and ids from other actor types never collide with it."""
    statement = select(
        AuditLog.id, AuditLog.created_at, AuditLog.action, AuditLog.ip, AuditLog.client
    ).where(AuditLog.actor_id == str(user_id), SECURITY_ACTIVITY_PREDICATE)
    if cursor is not None:
        at, row_id = cursor
        statement = statement.where(
            or_(AuditLog.created_at < at, and_(AuditLog.created_at == at, AuditLog.id < row_id))
        )
    return statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)


@router.get("/me/security-activity", response_model=list[SecurityActivityOut])
async def security_activity(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    before: uuid.UUID | None = Query(default=None, description="The last id of the previous page."),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> list[SecurityActivityOut]:
    """The caller's own sign-in and security history."""
    reservation = await admit_authenticated(redis, current, request, "security_read")
    if not await auth_finish(redis, reservation, outcome="passed"):
        raise security_store_unavailable()
    # Every demo visitor is this one login: its rows carry other visitors' addresses and devices.
    if current.user.is_demo:
        return []
    cursor = None
    if before is not None:
        at = await session.scalar(
            select(AuditLog.created_at).where(
                AuditLog.id == before,
                AuditLog.actor_id == str(current.user_id),
                SECURITY_ACTIVITY_PREDICATE,
            )
        )
        if at is None:  # pruned or someone else's: nothing past it, and no hint which
            return []
        cursor = (at, before)
    rows = await session.execute(
        security_activity_statement(current.user_id, limit=limit, cursor=cursor)
    )
    return [
        SecurityActivityOut(id=row_id, at=at, action=action.value, ip=ip, client=client)
        for row_id, at, action, ip, client in rows
    ]


@router.get(
    "/feature-flags",
    response_model=dict[str, bool],
    responses={
        404: {"description": "Feature not available"},
        422: {"description": "Validation Error"},
    },
)
async def feature_flags(
    family_id: uuid.UUID | None = None,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    """Complete availability for the selected family; no selection grants no family features."""
    if family_id is not None:
        # A read: freeze the family set SHARED, so the map still serializes with a membership
        # cut but Home's other reads of this family don't queue behind it.
        await lock_user_inbound_families(
            session, current.user_id, additional_family_ids={family_id}, shared=True
        )
        await require_target_policy(
            session, PolicyActor(current.user_id), family_id, None, PolicyAction("read")
        )
    return await resolve_target_flags(session, user_id=current.user_id, family_id=family_id)
