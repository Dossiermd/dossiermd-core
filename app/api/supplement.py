"""Supplements API: regimen CRUD, intake logging, adherence review, catalog."""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_member,
    user_can_write,
)
from app.localization import is_valid_timezone
from app.models.audit import ActorType, AuditAction
from app.models.supplement import Supplement, SupplementCatalogItem, SupplementIntake
from app.realtime import publish_change
from app.schemas import (
    IdempotentReplayOut,
    RegimenClassInvalidResponse,
    RegimenConflictResponse,
    StockEventIn,
    StockEventOut,
    SupplementCatalogCreate,
    SupplementCatalogItemOut,
    SupplementCreate,
    SupplementIntakeCreate,
    SupplementIntakeOut,
    SupplementOut,
    SupplementUpdate,
    SupplyConflictResponse,
    ValidationErrorResponse,
)
from app.schemas.read_budgets import CATALOGUE_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.services.catalogue_budget import CATALOGUE_SCOPE_HEADER, catalogue_scope
from app.services.cost_admission import admit_supply_stock
from app.services.idempotency import (
    Replayed,
    form_endpoint,
    queue_endpoint,
    reserve,
    reserve_idempotent,
)
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.supplement import (
    CurrentPeriodConflict,
    RegimenClassInvalid,
    RegimenDatesReversed,
    RegimenDoseInvalid,
    RegimenDuplicateReviewRequired,
    RegimenIntentChanged,
    ScheduleLabelTimeConflict,
    account_day,
    assert_create_replay,
    create_catalog_item,
    create_supplement,
    intake_day,
    list_supplements,
    log_intake,
    schedule_rejected,
    search_catalog,
    update_supplement,
)
from app.services.supply import (
    clear_supply_alerts,
    delete_stock_event,
    items_to_alert,
    list_stock_events,
    raise_supply_alerts,
    record_stock_event,
)
from app.tasks import SUPPLY_PRINCIPAL

router = APIRouter(prefix="/families/{family_id}", tags=["supplements"])


def _today() -> datetime.date:
    return datetime.date.today()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def get_supplement(
    session: AsyncSession, family_id: uuid.UUID, supp_id: uuid.UUID
) -> Supplement:
    supp = await session.scalar(
        select(Supplement)
        .where(Supplement.id == supp_id, Supplement.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if supp is None or supp.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "supplement not found")
    return supp


async def _find_out(
    session: AsyncSession,
    family_id: uuid.UUID,
    supp_id: uuid.UUID,
    principal,
    *,
    now: datetime.datetime | None = None,
    account_tz: str | None = None,
) -> SupplementOut:
    at = now or _now()
    outs = await list_supplements(
        session,
        family_id,
        None,
        True,
        principal,
        account_day(account_tz, at),
        now=at,
        account_tz=account_tz,
    )
    match = next((o for o in outs if o.id == supp_id), None)
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "supplement not found")
    return match


async def _alert_low_supply(
    session: AsyncSession,
    redis,
    family_id: uuid.UUID,
    current: CurrentUser,
    items: list[SupplementOut],
) -> None:
    """Raise the refill alerts a regimen read shows are missing, with the keys it carries. Only
    for a login that may write to the family, and the read never fails on it. Ends the caller's
    transaction."""
    now = _now()
    due = await items_to_alert(session, family_id, items, now)
    if (
        not due
        or current.user.is_demo
        or not await user_can_write(session, current.user_id, family_id)
    ):
        return
    await session.commit()  # lets go of the read's lock on the family
    try:
        created = await raise_supply_alerts(session, family_id, due, now, SUPPLY_PRINCIPAL)
    except Exception as exc:  # noqa: BLE001 -- the list is read; a later read checks again
        await session.rollback()
        logging.getLogger("mm.supply").warning(
            "refill alerts not checked family=%s error=%s", family_id, type(exc).__name__
        )
        return
    if created:
        await publish_change(redis, family_id, "notifications")


# --- regimen -------------------------------------------------------------


@router.get("/supplements", response_model=list[SupplementOut])
async def get_supplements(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    kind: str | None = Query(default=None),  # "supplement" | "medication"
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[SupplementOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    out = await list_supplements(
        session,
        family_id,
        member_id,
        include_inactive,
        current.principal,
        account_day(current.user.timezone, _now()),
        kind=kind,
        now=_now(),
        read_only=True,
        account_tz=current.user.timezone,
    )
    await _alert_low_supply(session, redis, family_id, current, out)
    return out


@router.post(
    "/supplements",
    response_description="Original create result or previously committed acknowledgement",
    response_model=SupplementOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "model": RegimenConflictResponse,
            "description": "Regimen requires review or intent changed",
        },
        422: {
            "model": RegimenClassInvalidResponse,
            "description": "Invalid regimen class, dose, schedule timing or request",
        },
    },
)
async def add_supplement(
    family_id: uuid.UUID,
    req: SupplementCreate,
    request: Request,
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
    redis=Depends(get_redis),
) -> SupplementOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    at = _now()
    if not await user_can_write(session, current.user_id, family_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "write access required")
    await get_member(session, family_id, req.member_id)
    # A form's retry after a lost response answers with the medication the first
    # attempt created — and its reminders — instead of a second of each.
    reservation = await reserve(
        session, request, current.user_id, form_endpoint("supplement", family_id)
    )
    if isinstance(reservation, Replayed):
        supp = await get_supplement(session, family_id, reservation.resource_id)
        await get_member(session, family_id, supp.member_id)
        out = await _find_out(
            session, family_id, supp.id, current.principal, now=at, account_tz=current.user.timezone
        )
        try:
            await assert_create_replay(session, supp=supp, req=req, principal=current.principal)
        except RegimenIntentChanged as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from None
        return out
    try:
        supp = await create_supplement(
            session,
            family_id=family_id,
            req=req,
            principal=current.principal,
            today=account_day(current.user.timezone, at),
            now=at,
            account_tz=current.user.timezone,
            disclosure="direct",
        )
    except RegimenDuplicateReviewRequired as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from None
    except RegimenClassInvalid:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, {"code": "regimen_class_invalid"}
        ) from None
    except RegimenDoseInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except RegimenDatesReversed as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    except ScheduleLabelTimeConflict as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except ValidationError as exc:
        raise schedule_rejected(exc) from None
    if reservation is not None:
        reservation.resource_id = supp.id
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    if (supp.schedule or {}).get("remind"):
        await publish_change(redis, family_id, "events")
    return await _find_out(
        session, family_id, supp.id, current.principal, now=at, account_tz=current.user.timezone
    )


@router.patch(
    "/supplements/{supplement_id}",
    response_model=SupplementOut,
    responses={
        409: {
            "model": RegimenConflictResponse,
            "description": "Regimen requires review or intent changed",
        },
        422: {
            "model": RegimenClassInvalidResponse,
            "description": "Invalid regimen class, dose, schedule timing or request",
        },
    },
)
async def edit_supplement(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    req: SupplementUpdate,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque key; the same key answers with the item as it now stands and "
            "changes nothing within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> SupplementOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Read before reserve: a lost PostgreSQL reservation expires every loaded object.
    principal, account_tz, at = current.principal, current.user.timezone, _now()
    if not await user_can_write(session, current.user_id, family_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "write access required")
    supp = await get_supplement(session, family_id, supplement_id)
    await get_member(session, family_id, supp.member_id)
    fields = req.model_dump(exclude_unset=True)
    # The edit's on-hand number is a COUNT: re-sent after a dose, it would cancel that dose. A
    # keyed retry (a lost reply) answers with the item as it stands and writes nothing; the
    # receipt names the item, so a key reused on another item is a 409.
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("supplement_edit", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        if reservation.resource_id != supplement_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key reused for another item")
        return await _find_out(
            session, family_id, supplement_id, principal, now=at, account_tz=account_tz
        )
    try:
        await update_supplement(
            session,
            supp=supp,
            fields=fields,
            principal=principal,
            today=account_day(account_tz, at),
            now=at,
            account_tz=account_tz,
            disclosure="direct",
        )
    except RegimenDuplicateReviewRequired as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from None
    except CurrentPeriodConflict as exc:
        # A 422 like the edit's other refusals: a client reads one as "nothing was saved", where a
        # 409 may answer for an earlier attempt under the same key.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    except RegimenClassInvalid:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, {"code": "regimen_class_invalid"}
        ) from None
    except RegimenDoseInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except RegimenDatesReversed as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    except ScheduleLabelTimeConflict as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except ValidationError as exc:
        raise schedule_rejected(exc) from None
    tracks_supply = supp.tracks_supply
    if reservation is not None:
        reservation.resource_id = supplement_id
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    # Anything that can rebuild, clear or retitle its reminder events.
    touches_events = {
        "schedule",
        "reminder_times",
        "frequency",
        "started_on",
        "ended_on",
        "is_course",
        "name",
        "exclude_from_processing",
    }
    if touches_events & fields.keys() or fields.get("active") is not None:
        await publish_change(redis, family_id, "events")
    # A privacy flip, a supply change or a tracked item's deactivation can remove bell rows
    # (its supply alerts).
    if (
        fields.get("exclude_from_processing") is not None
        or "supply" in fields
        or (fields.get("active") is False and tracks_supply)
    ):
        await publish_change(redis, family_id, "notifications")
    return await _find_out(
        session, family_id, supplement_id, principal, now=at, account_tz=account_tz
    )


@router.delete("/supplements/{supplement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_supplement(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    supp = await get_supplement(session, family_id, supplement_id)
    from app.services.supplement import delete_supplement as delete_source_supplement

    tracks_supply = supp.tracks_supply
    await delete_source_supplement(session, supp)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.supplement_delete,
        family_id=family_id,
        resource=str(supplement_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    await publish_change(redis, family_id, "events")
    if tracks_supply:
        await publish_change(redis, family_id, "notifications")  # its supply alerts went too


# --- supply stock ---------
#
# Each route charges the family's closed budget once the caller is authorized and before the
# item lookup, any lock or any decrypt. Every write clears the item's open supply alerts (the
# situation changed, so the next low starts a fresh episode) and refreshes the bell.


@router.get("/supplements/{supplement_id}/stock", response_model=list[StockEventOut])
async def list_supply_stock(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[StockEventOut]:
    """The item's stock history, newest first, at most 100 entries. ``removable`` is exactly what
    DELETE accepts. Kept after tracking stops."""
    await admit_supply_stock(redis, family_id)
    supp = await get_supplement(session, family_id, supplement_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="read supply history", for_write=False
    ) as cipher:
        return await list_stock_events(
            session, supp=supp, cipher=cipher, principal=current.principal
        )


@router.post(
    "/supplements/{supplement_id}/stock",
    response_description="The item after the entry, or as it now stands for a replayed key",
    response_model=SupplementOut,
    responses={
        409: {
            "model": SupplyConflictResponse,
            "description": "Supply tracking is off, the unit has changed, "
            "or the key was used for another item",
        },
        422: {"model": ValidationErrorResponse, "description": "Invalid stock entry"},
    },
)
async def record_supply_stock(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    req: StockEventIn,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque key; the same key answers with the item as it now stands and "
            "records nothing within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> SupplementOut:
    """A refill (adds to what is on hand) or a count (what is on hand now); 409
    ``supply_not_tracked`` while tracking is off, ``supply_unit_changed`` when the item is no
    longer counted in ``expected_unit``."""
    await admit_supply_stock(redis, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Read before reserve: a lost PostgreSQL reservation expires every loaded object.
    principal, account_tz, at = current.principal, current.user.timezone, _now()
    if not await user_can_write(session, current.user_id, family_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "write access required")
    supp = await get_supplement(session, family_id, supplement_id)
    await get_member(session, family_id, supp.member_id)
    # Two taps on Refilled, or a retry after a lost response, record ONE entry: the replay
    # answers with the item as it stands. The receipt names the item, so a key reused on
    # another item is a 409, never that item's answer.
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("supply_stock", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        if reservation.resource_id != supplement_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key reused for another item")
        return await _find_out(
            session, family_id, supplement_id, principal, now=at, account_tz=account_tz
        )
    async with open_family_cipher(session, family_id, principal, reason="record supply") as cipher:
        await record_stock_event(
            session,
            supp=supp,
            kind=req.kind,
            quantity=req.quantity,
            principal=principal,
            cipher=cipher,
            expected_unit=req.expected_unit,
        )
    await clear_supply_alerts(session, family_id, supplement_id)
    if reservation is not None:
        reservation.resource_id = supplement_id
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    await publish_change(redis, family_id, "notifications")
    return await _find_out(
        session, family_id, supplement_id, principal, now=at, account_tz=account_tz
    )


@router.delete(
    "/supplements/{supplement_id}/stock/{event_id}",
    response_model=SupplementOut,
    responses={
        409: {"model": SupplyConflictResponse, "description": "The entry can't be removed"},
        422: {"model": ValidationErrorResponse, "description": "Invalid item or entry id"},
    },
)
async def delete_supply_stock(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    event_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> SupplementOut:
    """Remove the latest count (unless it changed the unit), or a refill recorded
    after it; any other entry is 409 ``supply_event_locked``, and an entry that is not this
    item's is 404."""
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await admit_supply_stock(redis, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    at = _now()
    if not await user_can_write(session, current.user_id, family_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "write access required")
    supp = await get_supplement(session, family_id, supplement_id)
    await get_member(session, family_id, supp.member_id)
    # Opens the family's write boundary itself, and only to remove the latest count.
    await delete_stock_event(session, supp=supp, event_id=event_id, principal=current.principal)
    await clear_supply_alerts(session, family_id, supplement_id)
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    await publish_change(redis, family_id, "notifications")
    return await _find_out(
        session,
        family_id,
        supplement_id,
        current.principal,
        now=at,
        account_tz=current.user.timezone,
    )


# --- intake log ----------------------------------------------------------


@router.post(
    "/supplements/{supplement_id}/log",
    response_description="Original create result or previously committed acknowledgement",
    response_model=SupplementIntakeOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_supplement(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID,
    req: SupplementIntakeCreate,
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
) -> SupplementIntakeOut:
    # Offline-replay dedup, reserved before the create so the
    # receipt commits with the intake: a replay racing a still-running original waits on
    # the key instead of finding no receipt and logging the dose twice.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("supplement_intake", family_id),
        subject={SupplementIntake.supplement_id: supplement_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation  # type: ignore[return-value]
    supp = await get_supplement(session, family_id, supplement_id)
    # No `taken_on`: a one-tap log, an offline replay or a widget drain.
    taken_on = req.taken_on or intake_day(
        supp, req.taken_at, now=_now(), account_tz=current.user.timezone
    )
    intake = await log_intake(
        session,
        supp=supp,
        taken_on=taken_on,
        source=req.source,
        principal=current.principal,
        taken_at=req.taken_at,
        dose=req.dose,
        reminder_time=req.reminder_time if req.reminder_on in (None, taken_on) else None,
    )
    if reservation is not None:
        reservation.resource_id = intake.id
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    # Logging a dose can satisfy a supplement reminder for the day (decoupled model),
    # so refresh the bell on other devices.
    await publish_change(redis, family_id, "notifications")
    out = SupplementIntakeOut.model_validate(intake)
    out.dose = (req.dose or "").strip() or None  # echo the (just-stored) override
    return out


@router.get("/supplement-intakes", response_model=list[SupplementIntakeOut])
async def get_intakes(
    family_id: uuid.UUID,
    supplement_id: uuid.UUID | None = Query(default=None),
    member_id: uuid.UUID | None = Query(default=None),
    start: datetime.date | None = Query(
        default=None,
        description="Only intakes on/after this date (default: the last 366 days — "
        "the heatmap's widest window).",
    ),
    end: datetime.date | None = Query(default=None),
    limit: int | None = Query(
        default=None, ge=1, le=100000, description="Cap DB rows (most-recent N)."
    ),
    day_timezone: str | None = Query(
        default=None,
        max_length=64,
        description="IANA zone of the account day. With explicit start and end, a "
        "timestamped intake matches by its instant between local midnight on start and local "
        "midnight after end; a date-only intake by taken_on. Without it, taken_on decides.",
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[SupplementIntakeOut]:
    # Default window: the last year (the heatmap max) so the list stays bounded as
    # history grows. An explicit start overrides.
    if day_timezone is not None and (
        start is None or end is None or end < start or not is_valid_timezone(day_timezone)
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {
                "code": "intake_day_window_invalid",
                "message": "An account-day read needs start, end and a valid time zone.",
            },
        )
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if start is None:
        start = _today() - datetime.timedelta(days=366)
    stmt = select(SupplementIntake).where(SupplementIntake.family_id == family_id)
    if supplement_id is not None:
        stmt = stmt.where(SupplementIntake.supplement_id == supplement_id)
    if member_id is not None:
        stmt = stmt.where(SupplementIntake.member_id == member_id)
    if day_timezone is not None and end is not None:
        # Never prefilter by taken_on: an old row may pair a remote taken_on with this instant.
        zone = ZoneInfo(day_timezone)
        lower = datetime.datetime.combine(start, datetime.time(), tzinfo=zone)
        upper = datetime.datetime.combine(
            end + datetime.timedelta(days=1), datetime.time(), tzinfo=zone
        )
        stmt = stmt.where(
            or_(
                and_(
                    SupplementIntake.taken_at.is_not(None),
                    SupplementIntake.taken_at >= lower.astimezone(datetime.UTC),
                    SupplementIntake.taken_at < upper.astimezone(datetime.UTC),
                ),
                and_(
                    SupplementIntake.taken_at.is_(None),
                    SupplementIntake.taken_on >= start,
                    SupplementIntake.taken_on <= end,
                ),
            )
        )
    else:
        stmt = stmt.where(SupplementIntake.taken_on >= start)
        if end is not None:
            stmt = stmt.where(SupplementIntake.taken_on <= end)
    # Choose the newest timed doses within the boundary day BEFORE applying the cap.
    # Date-only entries retain their day but follow its timed entries; equal timestamps
    # use a stable key so increasing the limit cannot reshuffle the already loaded prefix.
    stmt = stmt.order_by(
        SupplementIntake.taken_on.desc(),
        SupplementIntake.taken_at.desc().nulls_last(),
        SupplementIntake.id.asc(),
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = list((await session.execute(stmt)).scalars())
    out = [SupplementIntakeOut.model_validate(r) for r in rows]
    # Decrypt any per-dose overrides (open the boundary once, only if present).
    overridden = [(o, r) for o, r in zip(out, rows, strict=True) if r.dose_ciphertext]
    if overridden:
        async with open_family_cipher(
            session, family_id, current.principal, reason="read supplement doses", for_write=False
        ) as cipher:
            # AES-GCM releases the GIL — decrypt the batch off the event loop.
            def _apply_doses() -> None:
                for o, r in overridden:
                    try:
                        o.dose = cipher.decrypt(
                            r.dose_ciphertext, context=r.aad_context("dose_ciphertext")
                        ).decode()
                    except PrivateSlotUnavailableError:
                        if cipher.has_private_key:
                            raise  # a private dose while its key is locked stays unshown

            await asyncio.to_thread(_apply_doses)
    return out


@router.delete("/supplement-intakes/{intake_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_intake(
    family_id: uuid.UUID,
    intake_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    intake = await session.get(SupplementIntake, intake_id)
    if intake is None or intake.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "intake not found")
    await session.delete(intake)
    await session.commit()
    await publish_change(redis, family_id, "supplements")
    # Removing a dose can re-open a supplement reminder for the day.
    await publish_change(redis, family_id, "notifications")


# --- catalog -------------------------------------------------------------


@router.get(
    "/supplement-catalog",
    response_model=list[SupplementCatalogItemOut],
    responses=CATALOGUE_RESPONSES,
)
async def catalog(
    family_id: uuid.UUID,
    response: Response,
    q: str = Query(default=""),
    kind: str | None = Query(default=None),  # "supplement" | "medication"
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[SupplementCatalogItemOut]:
    rows = await search_catalog(session, family_id, q, kind=kind)
    response.headers[CATALOGUE_SCOPE_HEADER] = catalogue_scope(q)
    return [
        SupplementCatalogItemOut(
            id=item.id,
            kind=item.kind,
            name=item.name,
            default_dose=item.default_dose,
            default_unit=item.default_unit,
            form=item.form,
            category=item.category,
            unii=item.unii,
            source=item.source,
            is_custom=is_custom,
        )
        for item, is_custom in rows
    ]


@router.post(
    "/supplement-catalog",
    response_description="Original create result or previously committed acknowledgement",
    response_model=SupplementCatalogItemOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_food(
    family_id: uuid.UUID,
    request: Request,
    req: SupplementCatalogCreate,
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
) -> SupplementCatalogItemOut:
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("supp_catalog", family_id),
        resource=SupplementCatalogItem,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(
            SupplementCatalogItem, reservation.resource_id, populate_existing=True
        )
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "supp catalog not found")
        result = SupplementCatalogItemOut(
            id=row.id,
            kind=row.kind,
            name=row.name,
            default_dose=row.default_dose,
            default_unit=row.default_unit,
            form=row.form,
            category=row.category,
            unii=row.unii,
            source=row.source,
            is_custom=True,
        )
        await session.commit()
        return result
    fields = req.model_dump()
    fields["source"] = "custom"  # a family's own catalog entry (never a seed/import)
    item = await create_catalog_item(session, family_id, fields)
    if reservation is not None:
        reservation.resource_id = item.id
    await session.commit()
    return SupplementCatalogItemOut(
        id=item.id,
        kind=item.kind,
        name=item.name,
        default_dose=item.default_dose,
        default_unit=item.default_unit,
        form=item.form,
        category=item.category,
        unii=item.unii,
        source=item.source,
        is_custom=True,
    )
