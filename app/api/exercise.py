"""Exercise endpoints: workout diary (encrypted session→exercise→set), exercise
catalog search, weekly goals."""

from __future__ import annotations

import datetime
import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.uploads import read_capped, reject_oversized_body, scan_uploads_if_warm
from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.exercise import ExerciseCatalogItem, WorkoutPlan, WorkoutRoutine, WorkoutSession
from app.models.family import FamilyMember
from app.realtime import publish_change
from app.schemas import (
    ExerciseCatalogCreate,
    ExerciseCatalogItemOut,
    IdempotentReplayOut,
    ParserErrorOut,
    RoutineCreate,
    RoutineOut,
    RoutineUpdate,
    WorkoutGoalOut,
    WorkoutGoalUpdate,
    WorkoutPlanCreate,
    WorkoutPlanOut,
    WorkoutRouteOut,
    WorkoutSessionCreate,
    WorkoutSessionOut,
    WorkoutSessionUpdate,
)
from app.schemas.quota import QuotaRefusalOut, quota_responses
from app.schemas.read_budgets import CATALOGUE_RESPONSES, HISTORY_RESPONSES
from app.security.locks import acquire_family_crypto_lock
from app.services.catalogue_budget import CATALOGUE_SCOPE_HEADER, catalogue_scope
from app.services.connector_activity import connector_identity, remember_deleted
from app.services.device_precedence import (
    CLOUD_PRECEDENCE_DETAIL,
    WORKOUTS_KIND,
    upload_is_cloud_covered,
)
from app.services.exercise import (
    create_catalog_item,
    create_routine,
    create_workout_plan,
    create_workout_session,
    delete_route_blob,
    get_or_create_goal,
    get_routine,
    get_workout_plan,
    get_workout_route,
    get_workout_session,
    import_route_session,
    list_routines,
    list_workout_plans,
    list_workout_sessions,
    read_workout_session,
    replace_workout_session,
    search_catalog,
)
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    set_next_cursor,
)
from app.services.idempotency import (
    Replayed,
    form_endpoint,
    queue_endpoint,
    reserve,
    reserve_idempotent,
)
from app.services.malware import MalwareScanner, get_scanner
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.parser_algorithms import parse_route_isolated, route_reservation
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT
from app.services.upload_authority import recheck_session_upload_authority, release_upload_authority
from parser_runner.contract import ParserCode, ParserFailure

router = APIRouter(prefix="/families/{family_id}", tags=["exercise"])


async def _require_family_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id)
    return member


def _catalog_out(item: ExerciseCatalogItem, is_custom: bool) -> ExerciseCatalogItemOut:
    return ExerciseCatalogItemOut(
        id=item.id,
        name=item.name,
        measurement_type=item.measurement_type,
        category=item.category,
        primary_muscles=item.primary_muscles or [],
        secondary_muscles=item.secondary_muscles or [],
        equipment=item.equipment,
        mechanic=item.mechanic,
        force=item.force,
        met=item.met,
        default_unit=item.default_unit,
        is_distance_based=item.is_distance_based,
        verified=item.verified,
        is_custom=is_custom,
    )


# --- catalog -------------------------------------------------------------


@router.get(
    "/exercise-catalog", response_model=list[ExerciseCatalogItemOut], responses=CATALOGUE_RESPONSES
)
async def catalog(
    family_id: uuid.UUID,
    response: Response,
    q: str = Query(default=""),
    category: str | None = Query(default=None),
    equipment: str | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ExerciseCatalogItemOut]:
    rows = await search_catalog(session, family_id, q, category=category, equipment=equipment)
    response.headers[CATALOGUE_SCOPE_HEADER] = catalogue_scope(q)
    return [_catalog_out(item, is_custom) for item, is_custom in rows]


@router.post(
    "/exercise-catalog",
    response_description="Original create result or previously committed acknowledgement",
    response_model=ExerciseCatalogItemOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_exercise(
    family_id: uuid.UUID,
    request: Request,
    req: ExerciseCatalogCreate,
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
) -> ExerciseCatalogItemOut:
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("exercise_catalog", family_id),
        resource=ExerciseCatalogItem,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(
            ExerciseCatalogItem, reservation.resource_id, populate_existing=True
        )
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "exercise catalog not found")
        result = _catalog_out(row, True)
        await session.commit()
        return result
    item = await create_catalog_item(session, family_id, req.model_dump())
    if reservation is not None:
        reservation.resource_id = item.id
    await session.commit()
    return _catalog_out(item, True)


# --- workout sessions ----------------------------------------------------


@router.get(
    "/workout-sessions", response_model=list[WorkoutSessionOut], responses=HISTORY_RESPONSES
)
async def get_sessions(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.date | None = Query(default=None),
    end: datetime.date | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[WorkoutSessionOut]:
    # No default window on purpose: the "previous set" auto-fill needs the last session
    # of an exercise regardless of age. Clients page with cursor= until they find it.
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    page = await list_workout_sessions(
        session, family_id, member_id, start, end, current.principal, limit=limit, cursor=cursor
    )
    set_next_cursor(response, page)
    return [WorkoutSessionOut.model_validate(r) for r in page.items]


@router.post(
    "/workout-sessions",
    response_description="Original create result or previously committed acknowledgement",
    response_model=WorkoutSessionOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
    responses=quota_responses("storage_limit_reached"),
)
async def log_workout(
    family_id: uuid.UUID,
    req: WorkoutSessionCreate,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_member),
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
) -> WorkoutSessionOut | JSONResponse:
    # Family-scoped and body-free.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("workout", family_id),
        subject={WorkoutSession.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await _require_family_member(session, family_id, req.member_id)
    # Same ordering as log_sleep: after the reservation, so a replay answers with its receipt.
    if await upload_is_cloud_covered(
        session,
        family_id=family_id,
        member_id=req.member_id,
        source=req.source,
        source_app=req.source_app,
        kind=WORKOUTS_KIND,
        at=req.started_at or req.performed_on,
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CLOUD_PRECEDENCE_DETAIL)
    if req.external_id is not None:
        # The lock makes two syncs of one workout take turns, so the second finds the first.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        if await session.scalar(
            select(WorkoutSession.id).where(
                WorkoutSession.member_id == req.member_id,
                WorkoutSession.source == req.source,
                WorkoutSession.external_id == req.external_id,
            )
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, "this workout is already stored")
    out = await create_workout_session(
        session, family_id=family_id, data=req.model_dump(), principal=current.principal
    )
    if reservation is not None:
        reservation.resource_id = out["id"]
    await session.commit()
    await publish_change(redis, family_id, "workouts")
    return WorkoutSessionOut.model_validate(out)


@router.put(
    "/workout-sessions/{session_id}",
    response_model=WorkoutSessionOut,
    responses=quota_responses("storage_limit_reached"),
)
async def update_workout(
    family_id: uuid.UUID,
    session_id: uuid.UUID,
    req: WorkoutSessionUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> WorkoutSessionOut:
    await _require_family_member(session, family_id, req.member_id)
    ws = await get_workout_session(session, family_id, session_id)
    if ws is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "workout not found")
    out = await replace_workout_session(
        session, family_id=family_id, ws=ws, data=req.model_dump(), principal=current.principal
    )
    await session.commit()
    await publish_change(redis, family_id, "workouts")
    return WorkoutSessionOut.model_validate(out)


async def _require_route_feature(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> None:
    await require_target_policy(
        session, PolicyActor(current.user_id), family_id, "exercise", PolicyAction("write")
    )


@router.post(
    "/workout-sessions/import",
    response_description="Original create result or previously committed acknowledgement",
    response_model=WorkoutSessionOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"model": ParserErrorOut, "description": "Route processing request refused."},
        413: {
            "model": ParserErrorOut | QuotaRefusalOut,
            "description": (
                "Route processing limit exceeded, or the family storage limit "
                "(storage_limit_reached)."
            ),
        },
        422: {"description": "No usable route, invalid form or malware detected."},
        503: {"model": ParserErrorOut, "description": "Retryable route processing refusal."},
    },
)
async def import_workout_route(
    family_id: uuid.UUID,
    request: Request,
    member_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> WorkoutSessionOut:
    """Import a GPS route file (GPX, TCX or FIT) as a cardio workout — distance/elevation/moving-
    time/breaks are computed server-side; the coordinates are stored Tier-1 encrypted. No
    external geo calls."""
    await _require_family_member(session, family_id, member_id)
    await _require_route_feature(session, family_id, current)
    authority = await release_upload_authority(
        session, request, current, family_id=family_id, member_id=member_id
    )
    async with route_reservation(family_id) as reservation:
        max_bytes = reservation.header.limits.input_file_bytes
        try:
            reject_oversized_body(request, max_bytes)
            content = await read_capped(file, max_bytes)
        except HTTPException as exc:
            if exc.status_code == 413:
                raise ParserFailure(ParserCode.input_limit_exceeded) from None
            raise
        if not content:
            raise ParserFailure(ParserCode.invalid_request)
        # Preserve warm scanning before decoding; scanner rejections retain their audit.
        await scan_uploads_if_warm(
            scanner, [(file.filename or "route", content)], session, family_id, authority.user_id
        )
        parsed = await parse_route_isolated(content, family_id=family_id, reservation=reservation)
    if parsed is None or not parsed.get("points"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "no route found (expected a GPX, TCX or FIT file)"
        )
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    current = await recheck_session_upload_authority(session, authority)
    await _require_route_feature(session, family_id, current)
    # A retry after a lost answer replays the imported workout as stored —
    # never a second session or route blob, and never the incoming parse. After the scan, the
    # parse and the family lock; before the write.
    receipt = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("route_import", family_id),
        resource=WorkoutSession,
        subject={WorkoutSession.member_id: member_id},
    )
    if isinstance(receipt, Replayed):
        stored = await get_workout_session(session, family_id, receipt.resource_id)
        if stored is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "workout not found")
        replayed = await read_workout_session(session, family_id, stored, current.principal)
        await session.commit()
        return WorkoutSessionOut.model_validate(replayed)
    out = await import_route_session(
        session,
        family_id=family_id,
        member_id=member_id,
        parsed=parsed,
        principal=current.principal,
    )
    if receipt is not None:
        receipt.resource_id = out["id"]
    await session.commit()
    await publish_change(redis, family_id, "workouts")
    return WorkoutSessionOut.model_validate(out)


@router.get("/workout-sessions/{session_id}/route", response_model=WorkoutRouteOut)
async def get_workout_session_route(
    family_id: uuid.UUID,
    session_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> WorkoutRouteOut:
    """The decrypted GPS track (lazy — never in the session list). Audited via the boundary."""
    ws = await get_workout_session(session, family_id, session_id)
    if ws is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "workout not found")
    data = await get_workout_route(session, family_id, ws, current.principal)
    await session.commit()
    return WorkoutRouteOut.model_validate(data)


@router.delete("/workout-sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workout(
    family_id: uuid.UUID,
    session_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    # A sync writes under this lock, so it cannot bring the workout back meanwhile.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    ws = await get_workout_session(session, family_id, session_id)
    if ws is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "workout not found")
    await remember_deleted(session, connector_identity(ws))
    delete_route_blob(session, ws)
    await session.delete(ws)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.workout_delete,
        family_id=family_id,
        resource=str(session_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "workouts")


# --- routines (reusable templates) ---------------------------------------


@router.get("/workout-routines", response_model=list[RoutineOut])
async def get_routines(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[RoutineOut]:
    return [
        RoutineOut.model_validate(r, from_attributes=True)
        for r in await list_routines(session, family_id)
    ]


@router.post(
    "/workout-routines",
    response_description="Original create result or previously committed acknowledgement",
    response_model=RoutineOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_routine(
    family_id: uuid.UUID,
    request: Request,
    req: RoutineCreate,
    current: CurrentUser = Depends(require_locked_family_member),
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
    if req.member_id is not None:
        await _require_family_member(session, family_id, req.member_id)
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("routine", family_id),
        resource=WorkoutRoutine,
        subject={WorkoutRoutine.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(WorkoutRoutine, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "routine not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        result = RoutineOut.model_validate(row, from_attributes=True)
        await session.commit()
        return result
    # Store exercises as JSON-safe dicts (uuid → str).
    data = req.model_dump(mode="json")
    data["member_id"] = req.member_id
    routine = await create_routine(session, family_id, data)
    if reservation is not None:
        reservation.resource_id = routine.id
    await session.commit()
    await publish_change(redis, family_id, "routines")
    return RoutineOut.model_validate(routine, from_attributes=True)


@router.patch("/workout-routines/{routine_id}", response_model=RoutineOut)
async def update_routine(
    family_id: uuid.UUID,
    routine_id: uuid.UUID,
    req: RoutineUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> RoutineOut:
    """Update a routine's share flag (and optional rename) without re-sending exercises."""
    routine = await get_routine(session, family_id, routine_id)
    if routine is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "routine not found")
    if req.shared is not None:
        routine.shared = req.shared
    if req.name is not None:
        routine.name = req.name
    await session.commit()
    await publish_change(redis, family_id, "routines")
    return RoutineOut.model_validate(routine, from_attributes=True)


@router.delete("/workout-routines/{routine_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_routine(
    family_id: uuid.UUID,
    routine_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    routine = await get_routine(session, family_id, routine_id)
    if routine is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "routine not found")
    await session.delete(routine)
    await session.commit()
    await publish_change(redis, family_id, "routines")


# --- training plans (multi-day programs) ----------------------------------


@router.get("/workout-plans", response_model=list[WorkoutPlanOut])
async def get_plans(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[WorkoutPlanOut]:
    return [
        WorkoutPlanOut.model_validate(p, from_attributes=True)
        for p in await list_workout_plans(session, family_id)
    ]


@router.post(
    "/workout-plans",
    response_description="Original create result or previously committed acknowledgement",
    response_model=WorkoutPlanOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_plan(
    family_id: uuid.UUID,
    request: Request,
    req: WorkoutPlanCreate,
    current: CurrentUser = Depends(require_locked_family_member),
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
) -> WorkoutPlanOut:
    if req.member_id is not None:
        await _require_family_member(session, family_id, req.member_id)
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("workout_plan", family_id),
        resource=WorkoutPlan,
        subject={WorkoutPlan.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(WorkoutPlan, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "workout plan not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        result = WorkoutPlanOut.model_validate(row, from_attributes=True)
        await session.commit()
        return result
    data = req.model_dump(mode="json")
    data["member_id"] = req.member_id
    plan = await create_workout_plan(session, family_id, data)
    if reservation is not None:
        reservation.resource_id = plan.id
    await session.commit()
    await publish_change(redis, family_id, "plans")
    return WorkoutPlanOut.model_validate(plan, from_attributes=True)


@router.delete("/workout-plans/{plan_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_plan(
    family_id: uuid.UUID,
    plan_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    plan = await get_workout_plan(session, family_id, plan_id)
    if plan is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "plan not found")
    await session.delete(plan)
    await session.commit()
    await publish_change(redis, family_id, "plans")


# --- goal ----------------------------------------------------------------


@router.get("/workout-goal", response_model=WorkoutGoalOut)
async def get_goal(
    family_id: uuid.UUID,
    member_id: uuid.UUID = Query(...),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> WorkoutGoalOut:
    await _require_family_member(session, family_id, member_id)
    goal = await get_or_create_goal(session, family_id, member_id)
    await session.commit()
    return WorkoutGoalOut.model_validate(goal)


@router.put("/workout-goal", response_model=WorkoutGoalOut)
async def set_goal(
    family_id: uuid.UUID,
    req: WorkoutGoalUpdate,
    member_id: uuid.UUID = Query(...),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> WorkoutGoalOut:
    await _require_family_member(session, family_id, member_id)
    goal = await get_or_create_goal(session, family_id, member_id)
    goal.weekly_sessions_target = req.weekly_sessions_target
    goal.weekly_active_minutes_target = req.weekly_active_minutes_target
    goal.weekly_sets_target = req.weekly_sets_target
    goal.weekly_distance_m_target = req.weekly_distance_m_target
    goal.max_hr_override = req.max_hr_override
    goal.resting_hr = req.resting_hr
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.workout_goal_update,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return WorkoutGoalOut.model_validate(goal)
