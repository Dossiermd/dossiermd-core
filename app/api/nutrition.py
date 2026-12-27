"""Nutrition endpoints: food diary (encrypted), catalog search, daily goals."""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_access,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.nutrition import (
    NUTRIENTS,
    FoodCatalogItem,
    FoodEntry,
    Meal,
    MealPhoto,
    MealPreset,
)
from app.realtime import publish_change
from app.schemas import (
    FoodCatalogCreate,
    FoodCatalogItemOut,
    FoodEntryBatch,
    FoodEntryBatchReplayOut,
    FoodEntryCreate,
    FoodEntryOut,
    IdempotentReplayOut,
    MealPresetCreate,
    MealPresetLog,
    MealPresetOut,
    Nutrients,
    NutrientSourceOut,
    NutritionGoalOut,
    NutritionGoalUpdate,
)
from app.schemas.read_budgets import CATALOGUE_RESPONSES, HISTORY_RESPONSES
from app.services.catalogue_budget import CATALOGUE_SCOPE_HEADER, catalogue_scope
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
from app.services.meal_photo import delete_meal_photo_if_orphaned, is_meal_photo_confirmed
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.nutrition import (
    create_catalog_item,
    create_food_entries_bulk,
    create_food_entry,
    create_meal_preset,
    get_or_create_goal,
    list_food_entries,
    list_meal_presets,
    log_preset,
    lookup_barcode,
    nutrient_sources,
    search_catalog,
)
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["nutrition"])


async def _require_family_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    """404 unless the member exists AND belongs to this family — prevents a foreign
    member_id (cross-tenant IDOR) from reaching member-scoped resources."""
    member = await get_member(session, family_id, member_id)
    return member


def _catalog_out(item: FoodCatalogItem, is_custom: bool) -> FoodCatalogItemOut:
    return FoodCatalogItemOut(
        id=item.id,
        name=item.name,
        brand=item.brand,
        serving_qty=item.serving_qty,
        serving_unit=item.serving_unit,
        verified=item.verified,
        is_custom=is_custom,
        source=item.source,
        **{k: getattr(item, k) for k in NUTRIENTS},
    )


async def _require_meal_photo(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    photo_id: uuid.UUID | None,
) -> MealPhoto | None:
    """404 unless the photo exists AND belongs to this family AND to this member.

    Family-scoping alone is not enough: within one family it would let member A's diary row
    reference member B's plate, which then leaks through the per-member archive slice and is
    silently stripped by a move-out purge of B.
    """
    if photo_id is None:
        return None
    photo = await session.get(MealPhoto, photo_id)
    if photo is None or photo.family_id != family_id or photo.member_id != member_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "meal photo not found")
    return photo


def _entry_out(entry: FoodEntry, payload: dict) -> FoodEntryOut:
    nutr = payload.get("nutrients", {})
    return FoodEntryOut(
        id=entry.id,
        member_id=entry.member_id,
        logged_on=entry.logged_on,
        meal=entry.meal.value if isinstance(entry.meal, Meal) else str(entry.meal),
        name=payload.get("name", "Food"),
        brand=payload.get("brand"),
        quantity=payload.get("quantity", 1),
        serving_unit=payload.get("serving_unit", "serving"),
        nutrients=Nutrients(**{k: nutr.get(k, 0) for k in NUTRIENTS}),
        source=entry.source,
        confidence=entry.confidence,
        meal_photo_id=entry.meal_photo_id,
    )


def _preset_out(p: MealPreset) -> MealPresetOut:
    return MealPresetOut(
        id=p.id,
        name=p.name,
        meal=p.meal.value if isinstance(p.meal, Meal) else str(p.meal),
        items=p.items,
        member_id=p.member_id,
        nutrients=Nutrients(**{k: (p.nutrients or {}).get(k, 0) for k in NUTRIENTS}),
    )


# --- food diary ----------------------------------------------------------


@router.get("/food-entries", response_model=list[FoodEntryOut], responses=HISTORY_RESPONSES)
async def get_food_entries(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.date | None = Query(default=None),
    end: datetime.date | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[FoodEntryOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    page = await list_food_entries(
        session, family_id, member_id, start, end, current.principal, limit=limit, cursor=cursor
    )
    set_next_cursor(response, page)
    return [_entry_out(e, p) for e, p in page.items]


@router.post(
    "/food-entries",
    response_description="Original create result or previously committed acknowledgement",
    response_model=FoodEntryOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_food(
    family_id: uuid.UUID,
    req: FoodEntryCreate,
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
) -> FoodEntryOut | JSONResponse:
    # Offline-replay dedup: the receipt commits with the row or not at all.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("food_entry", family_id),
        subject={FoodEntry.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    await _require_family_member(session, family_id, req.member_id)
    try:
        meal = Meal(req.meal)
    except ValueError:
        meal = Meal.snack
    payload = {
        "name": req.name,
        "brand": req.brand,
        "quantity": req.quantity,
        "serving_unit": req.serving_unit,
        "nutrients": req.nutrients.model_dump(),
    }
    photo = await _require_meal_photo(session, family_id, req.member_id, req.meal_photo_id)
    try:
        entry = await create_food_entry(
            session,
            family_id=family_id,
            member_id=req.member_id,
            logged_on=req.logged_on,
            meal=meal,
            payload=payload,
            principal=current.principal,
            source=req.source,
            confidence=req.confidence,
            meal_photo_id=photo.id if photo is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "nutrition")
    return _entry_out(entry, payload)


@router.post(
    "/food-entries/batch",
    response_model=list[FoodEntryOut],
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {
            "model": FoodEntryBatchReplayOut,
            "description": "Acknowledgement of the original keyed batch for this member",
        },
        201: {"description": "Created food entries"},
    },
)
async def log_food_batch(
    family_id: uuid.UUID,
    req: FoodEntryBatch,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Optional create key; invalid keys are ignored. Retry the same key "
        "to acknowledge the original batch within the seven-day retention window.",
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[FoodEntryOut] | JSONResponse:
    """Confirm several diary rows at once — what an estimate's confirm card saves.

    One boundary open, one flush, one realtime publish for the whole plate.
    """
    drafts = [
        {
            "name": item.name,
            "brand": item.brand,
            "quantity": item.quantity,
            "serving_unit": item.serving_unit,
            "nutrients": item.nutrients.model_dump(),
            "source": item.source,
            "confidence": item.confidence,
        }
        for item in req.entries
    ]
    try:
        meal = Meal(req.meal)
    except ValueError:
        meal = Meal.snack
    # Prepare above; then freeze authority and re-read subject/photo before any mutation.
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    await require_target_policy(
        session, PolicyActor(current.user_id), family_id, "nutrition", PolicyAction("write")
    )
    await _require_family_member(session, family_id, req.member_id)
    photo = await _require_meal_photo(session, family_id, req.member_id, req.meal_photo_id)
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("food_entry_batch", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        if reservation.resource_id != req.member_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "idempotency key used for another member")
        return JSONResponse(
            FoodEntryBatchReplayOut(id=req.member_id, idempotent_replay=True).model_dump(
                mode="json"
            ),
            status_code=status.HTTP_200_OK,
        )
    if photo is not None and (photo.logged_on != req.logged_on or photo.meal != meal):
        # The day/meal selector sits OUTSIDE the estimate card on every client, so a user can
        # change it between uploading the plate and confirming the rows — and refusing that
        # left them with no way forward but "Back", which throws the whole estimate away.
        # An unconfirmed photo has no meaning of its own (nothing else reads its day/meal),
        # so it follows the rows it exists to back. A photo that ALREADY backs entries does
        # not: re-pointing it would move one plate onto a second day.
        if await is_meal_photo_confirmed(session, photo.id):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "the meal photo belongs to a different day or meal",
            )
        photo.logged_on = req.logged_on
        photo.meal = meal
    try:
        rows = await create_food_entries_bulk(
            session,
            family_id=family_id,
            member_id=req.member_id,
            logged_on=req.logged_on,
            meal=meal,
            drafts=drafts,
            principal=current.principal,
            meal_photo_id=photo.id if photo is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if reservation is not None:
        reservation.resource_id = req.member_id
    await session.commit()
    await publish_change(redis, family_id, "nutrition")
    return [_entry_out(row, draft) for row, draft in zip(rows, drafts, strict=True)]


@router.delete("/food-entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_food(
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    entry = await session.get(FoodEntry, entry_id)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "entry not found")
    orphan_candidate = entry.meal_photo_id
    await session.delete(entry)
    if orphan_candidate is not None:
        # The FK is SET NULL, so nothing else reclaims a photo whose last row just went.
        await session.flush()
        await delete_meal_photo_if_orphaned(session, orphan_candidate, current.principal)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.food_delete,
        family_id=family_id,
        resource=str(entry_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "nutrition")


# --- catalog -------------------------------------------------------------


@router.get("/food-catalog", response_model=list[FoodCatalogItemOut], responses=CATALOGUE_RESPONSES)
async def catalog(
    family_id: uuid.UUID,
    response: Response,
    q: str = Query(default=""),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[FoodCatalogItemOut]:
    rows = await search_catalog(session, family_id, q)
    response.headers[CATALOGUE_SCOPE_HEADER] = catalogue_scope(q)
    return [_catalog_out(item, is_custom) for item, is_custom in rows]


# Declared before any `/food-catalog/{item_id}` route (none exists today, but a literal
# path segment must win over a future path-param route or it gets captured as an id).
@router.get("/food-catalog/sources", response_model=list[NutrientSourceOut])
async def nutrient_source_foods(
    family_id: uuid.UUID,
    nutrient: str = Query(...),
    limit: int = Query(default=5, ge=1, le=10),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[NutrientSourceOut]:
    """Foods commonly high in one nutrient — reference information, not a recommendation.

    Empty until an operator runs `python -m app.cli import-usda`; the clients hide the
    section when it returns nothing.
    """
    try:
        rows = await nutrient_sources(session, nutrient, limit)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return [
        NutrientSourceOut(
            name=item.name,
            per_100g=getattr(item, nutrient) or 0.0,
        )
        for item in rows
    ]


@router.get("/food-barcode/{barcode}", response_model=FoodCatalogItemOut)
async def food_barcode(
    family_id: uuid.UUID,
    barcode: str,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> FoodCatalogItemOut:
    """Look up a food by product barcode (from a scan) — served entirely from the local
    catalog (OFF/USDA imports), so no external API call. 404 if the barcode isn't loaded."""
    found = await lookup_barcode(session, family_id, barcode)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "barcode not found in the food catalog")
    item, is_custom = found
    return _catalog_out(item, is_custom)


@router.post(
    "/food-catalog",
    response_description="Original create result or previously committed acknowledgement",
    response_model=FoodCatalogItemOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_food(
    family_id: uuid.UUID,
    request: Request,
    req: FoodCatalogCreate,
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
) -> FoodCatalogItemOut:
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("food_catalog", family_id),
        resource=FoodCatalogItem,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(FoodCatalogItem, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "food catalog not found")
        result = _catalog_out(row, True)
        await session.commit()
        return result
    item = await create_catalog_item(session, family_id, req.model_dump())
    if reservation is not None:
        reservation.resource_id = item.id
    await session.commit()
    return _catalog_out(item, True)


# --- goals ---------------------------------------------------------------


@router.get("/nutrition-goal", response_model=NutritionGoalOut)
async def get_goal(
    family_id: uuid.UUID,
    member_id: uuid.UUID = Query(...),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> NutritionGoalOut:
    await _require_family_member(session, family_id, member_id)
    goal = await get_or_create_goal(session, family_id, member_id)
    await session.commit()
    return NutritionGoalOut.model_validate(goal)


@router.put("/nutrition-goal", response_model=NutritionGoalOut)
async def set_goal(
    family_id: uuid.UUID,
    req: NutritionGoalUpdate,
    member_id: uuid.UUID = Query(...),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> NutritionGoalOut:
    await _require_family_member(session, family_id, member_id)
    goal = await get_or_create_goal(session, family_id, member_id)
    goal.calorie_target = req.calorie_target
    goal.protein_g = req.protein_g
    goal.carbs_g = req.carbs_g
    goal.fat_g = req.fat_g
    goal.water_target_ml = req.water_target_ml
    goal.dri_preset = req.dri_preset
    goal.nutrient_targets = req.nutrient_targets
    # Meals only change when the field is sent (so a targets-only save never wipes them);
    # empty resets to the client default.
    if "meals" in req.model_fields_set:
        cleaned = [m.strip()[:40] for m in (req.meals or []) if m and m.strip()]
        goal.meals = cleaned[:12] or None
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.nutrition_goal_update,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return NutritionGoalOut.model_validate(goal)


# --- meal presets (reusable meals with set macros) -----------------------


async def _get_preset(
    session: AsyncSession, family_id: uuid.UUID, preset_id: uuid.UUID
) -> MealPreset:
    preset = await session.get(MealPreset, preset_id)
    if preset is None or preset.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "meal preset not found")
    return preset


@router.get("/meal-presets", response_model=list[MealPresetOut])
async def get_meal_presets(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MealPresetOut]:
    return [_preset_out(p) for p in await list_meal_presets(session, family_id)]


@router.post(
    "/meal-presets",
    response_description="Original create result or previously committed acknowledgement",
    response_model=MealPresetOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_meal_preset(
    family_id: uuid.UUID,
    request: Request,
    req: MealPresetCreate,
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
) -> MealPresetOut:
    if req.member_id is not None:
        await _require_family_member(session, family_id, req.member_id)
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("meal_preset", family_id),
        resource=MealPreset,
        subject={MealPreset.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(MealPreset, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "meal preset not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        result = _preset_out(row)
        await session.commit()
        return result
    try:
        meal = Meal(req.meal)
    except ValueError:
        meal = Meal.snack
    preset = await create_meal_preset(
        session,
        family_id=family_id,
        member_id=req.member_id,
        name=req.name,
        meal=meal,
        items=req.items,
        nutrients=req.nutrients.model_dump(),
    )
    if reservation is not None:
        reservation.resource_id = preset.id
    await session.commit()
    await publish_change(redis, family_id, "nutrition")
    return _preset_out(preset)


@router.delete("/meal-presets/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_meal_preset(
    family_id: uuid.UUID,
    preset_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    preset = await _get_preset(session, family_id, preset_id)
    await session.delete(preset)
    await session.commit()
    await publish_change(redis, family_id, "nutrition")


@router.post(
    "/meal-presets/{preset_id}/log",
    response_description="Original create result or previously committed acknowledgement",
    response_model=FoodEntryOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_meal_preset(
    family_id: uuid.UUID,
    preset_id: uuid.UUID,
    req: MealPresetLog,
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
) -> FoodEntryOut | JSONResponse:
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("meal_preset_log", family_id),
        subject={FoodEntry.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    preset = await _get_preset(session, family_id, preset_id)
    await _require_family_member(session, family_id, req.member_id)
    meal = None
    if req.meal:
        try:
            meal = Meal(req.meal)
        except ValueError:
            meal = None
    entry = await log_preset(
        session,
        preset=preset,
        member_id=req.member_id,
        logged_on=req.logged_on,
        meal=meal,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = entry.id
    await session.commit()
    await publish_change(redis, family_id, "nutrition")
    payload = {
        "name": preset.name,
        "brand": None,
        "quantity": 1,
        "serving_unit": "meal",
        "nutrients": {k: (preset.nutrients or {}).get(k, 0) for k in NUTRIENTS},
    }
    return _entry_out(entry, payload)
