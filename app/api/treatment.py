"""Treatment cycle endpoints (chemo / biologics / infusions).

Tier-0 is the schedule; the regimen name + notes are Tier-1. The current cycle/day
("C3D8") is computed CLIENT-SIDE from the Tier-0 schedule so it works offline and in the
archive viewer — but **the infusion-reminder schedule is computed HERE**
(`app/services/treatment.py`). The clients used to build the reminder's `POST /events`
body themselves and all three got it wrong the same way; the schedule is Tier-0, so
there is no reason for three copies of the rule that decides when a chemo patient is
told to turn up.
"""

from __future__ import annotations

import datetime
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    OFFSET_MAX,
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
)
from app.models.audit import ActorType, AuditAction
from app.models.schedule import CalendarEvent, EventStatus
from app.models.treatment import TreatmentCycle
from app.realtime import publish_change
from app.schemas import (
    TreatmentCycleCreate,
    TreatmentCycleOut,
    TreatmentCycleUpdate,
    TreatmentStatus,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.services.feature_flags import PolicyAction
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.ratelimit import rate_limit
from app.services.treatment import (
    LIVE_STATUSES,
    clear_reminders,
    create_treatment_cycle,
    find_reminder,
    next_unresolved_infusion,
    sync_reminders,
    treatment_payload,
)


def _today() -> datetime.date:
    return datetime.datetime.now(tz=datetime.UTC).date()


router = APIRouter(
    prefix="/families/{family_id}",
    tags=["treatment"],
    # Held back from launch (see KNOWN_FLAGS). Router-level, so every route in this
    # module is gated — a new endpoint here cannot forget it.
    dependencies=[Depends(require_flag("treatments"))],
)

# Every list read decrypts every row it returns, so the table needs a ceiling as well as
# a page size. 500 regimens is far beyond any real course history; hitting it means a
# script, not a patient.
MAX_CYCLES_PER_FAMILY = 500
DEFAULT_PAGE_LIMIT = 200

# A patient edits their regimen a handful of times a day. Each write costs a DEK unwrap
# plus an AES-GCM encrypt; without a limit 40 back-to-back creates all succeed.
_WRITE_LIMIT_PER_HOUR = 60


async def _throttle(redis, user_id: uuid.UUID) -> None:
    await rate_limit(
        redis, f"treatment:user:{user_id}", limit=_WRITE_LIMIT_PER_HOUR, window_seconds=3600
    )


def _out(
    c: TreatmentCycle, data: dict, reminders_event_id: uuid.UUID | None = None
) -> TreatmentCycleOut:
    return TreatmentCycleOut(
        id=c.id,
        member_id=c.member_id,
        started_on=c.started_on,
        cycle_length_days=c.cycle_length_days,
        cycles_planned=c.cycles_planned,
        status=TreatmentStatus(c.status),
        regimen=data.get("regimen", ""),
        notes=data.get("notes"),
        exclude_from_processing=c.exclude_from_processing,
        reminders_event_id=reminders_event_id,
        created_at=c.created_at,
    )


def _decrypt(cipher: FamilyCipher, c: TreatmentCycle) -> dict:
    return json.loads(
        cipher.decrypt_str(c.payload_ciphertext, context=c.aad_context("payload_ciphertext"))
    )


async def _get_cycle(
    session: AsyncSession, family_id: uuid.UUID, cycle_id: uuid.UUID
) -> TreatmentCycle:
    cycle = await session.get(TreatmentCycle, cycle_id, populate_existing=True)
    if cycle is None or cycle.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "treatment cycle not found")
    return cycle


@router.get("/treatment-cycles", response_model=list[TreatmentCycleOut])
async def list_cycles(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=OFFSET_MAX),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[TreatmentCycleOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(TreatmentCycle).where(TreatmentCycle.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(TreatmentCycle.member_id == member_id)
    # Active first: otherwise a regimen stopped years ago can outrank the one the person is
    # actually on. `id` is the stable tiebreak — ordering by start date
    # alone let rows sharing a date shuffle between calls.
    rows = list(
        (
            await session.execute(
                stmt.order_by(
                    (TreatmentCycle.status != TreatmentStatus.active.value),
                    TreatmentCycle.started_on.desc(),
                    TreatmentCycle.id.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    if not rows:
        return []
    armed = {
        e.treatment_cycle_id: e.id
        for e in (
            await session.execute(
                select(CalendarEvent).where(
                    CalendarEvent.treatment_cycle_id.in_([r.id for r in rows]),
                    CalendarEvent.status == EventStatus.scheduled,
                )
            )
        ).scalars()
    }
    out: list[TreatmentCycleOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read treatment cycles", for_write=False
    ) as cipher:
        for c in rows:
            try:
                out.append(_out(c, _decrypt(cipher, c), armed.get(c.id)))
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.treatment_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/treatment-cycles",
    response_description="Original create result or previously committed acknowledgement",
    response_model=TreatmentCycleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_cycle(
    family_id: uuid.UUID,
    req: TreatmentCycleCreate,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("treatments", action=PolicyAction("write"))),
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
) -> TreatmentCycleOut:
    await _throttle(redis, current.user.id)
    await get_member(session, family_id, req.member_id)
    # A form's retry after a lost response answers with the course the first attempt
    # created. Looked up BEFORE the ceiling below: that attempt may have taken the unit's last
    # slot, and its retry would otherwise be refused for the course it is asking about.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("treatment_cycle", family_id),
        resource=TreatmentCycle,
        subject={TreatmentCycle.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        replayed = await _get_cycle(session, family_id, reservation.resource_id)
        async with open_family_cipher(
            session, family_id, current.principal, reason="read treatment cycle"
        ) as cipher:
            data = _decrypt(cipher, replayed)
        reminder = await find_reminder(session, replayed.id)
        return _out(replayed, data, reminder.id if reminder else None)
    existing = (
        await session.execute(
            select(func.count())
            .select_from(TreatmentCycle)
            .where(TreatmentCycle.family_id == family_id)
        )
    ).scalar_one()
    if existing >= MAX_CYCLES_PER_FAMILY:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"a family can track at most {MAX_CYCLES_PER_FAMILY} treatment cycles",
        )
    cycle = await create_treatment_cycle(
        session,
        family_id=family_id,
        member_id=req.member_id,
        started_on=req.started_on,
        cycle_length_days=req.cycle_length_days,
        cycles_planned=req.cycles_planned,
        status=req.status.value,
        regimen=req.regimen,
        notes=req.notes,
        exclude_from_processing=(
            req.exclude_from_processing
            if "exclude_from_processing" in req.model_fields_set
            else None
        ),
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = cycle.id
    await session.commit()
    await publish_change(redis, family_id, "treatments")
    return _out(cycle, treatment_payload(req.regimen, req.notes))


@router.patch("/treatment-cycles/{cycle_id}", response_model=TreatmentCycleOut)
async def update_cycle(
    family_id: uuid.UUID,
    cycle_id: uuid.UUID,
    req: TreatmentCycleUpdate,
    _flag: CurrentUser = Depends(require_flag("treatments", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> TreatmentCycleOut:
    await _throttle(redis, current.user.id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    cycle = await _get_cycle(session, family_id, cycle_id)
    changes = req.model_dump(exclude_unset=True)
    schedule_changed = any(
        field in changes
        and (changes[field] is not None or field == "cycles_planned")
        and changes[field] != getattr(cycle, field)
        for field in ("started_on", "cycle_length_days", "cycles_planned", "status")
    )
    if "started_on" in changes and changes["started_on"] is not None:
        cycle.started_on = changes["started_on"]
    if "cycle_length_days" in changes and changes["cycle_length_days"] is not None:
        cycle.cycle_length_days = changes["cycle_length_days"]
    if "cycles_planned" in changes:
        cycle.cycles_planned = changes["cycles_planned"]
    if "status" in changes and changes["status"]:
        cycle.status = TreatmentStatus(changes["status"]).value
    prev_private = bool(cycle.exclude_from_processing)
    if "exclude_from_processing" in changes and changes["exclude_from_processing"] is not None:
        cycle.exclude_from_processing = changes["exclude_from_processing"]
    privacy_changed = bool(cycle.exclude_from_processing) != prev_private
    async with open_family_cipher(
        session, family_id, current.principal, reason="update treatment cycle"
    ) as cipher:
        data = _decrypt(cipher, cycle)
        if "regimen" in changes and changes["regimen"]:
            data["regimen"] = changes["regimen"]
        if "notes" in changes:
            if changes["notes"]:
                data["notes"] = changes["notes"]
            else:
                data.pop("notes", None)
        cycle.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data),
            context=cycle.aad_context("payload_ciphertext"),
            private=bool(cycle.exclude_from_processing),
        )
        if privacy_changed:
            linked_events = (
                await session.execute(
                    select(CalendarEvent).where(
                        CalendarEvent.family_id == family_id,
                        CalendarEvent.treatment_cycle_id == cycle.id,
                    )
                )
            ).scalars()
            for ev in linked_events:
                # A linked event private only through the cycle follows it both ways; one that
                # was private before the cycle was stays private.
                own_private = ev.exclude_from_processing and not prev_private
                ev_priv = bool(cycle.exclude_from_processing or own_private)
                ev.exclude_from_processing = ev_priv
                pt_title = cipher.decrypt_str(
                    ev.title_ciphertext, context=ev.aad_context("title_ciphertext")
                )
                ev.title_ciphertext = cipher.encrypt_str(
                    pt_title, context=ev.aad_context("title_ciphertext"), private=ev_priv
                )
                if ev.notes_ciphertext:
                    pt_notes = cipher.decrypt_str(
                        ev.notes_ciphertext, context=ev.aad_context("notes_ciphertext")
                    )
                    ev.notes_ciphertext = cipher.encrypt_str(
                        pt_notes, context=ev.aad_context("notes_ciphertext"), private=ev_priv
                    )
                if ev.location_ciphertext:
                    pt_loc = cipher.decrypt_str(
                        ev.location_ciphertext, context=ev.aad_context("location_ciphertext")
                    )
                    ev.location_ciphertext = cipher.encrypt_str(
                        pt_loc, context=ev.aad_context("location_ciphertext"), private=ev_priv
                    )
    # Content/privacy edits preserve calendar moves; only changed course values re-anchor.
    notifications_changed = False
    if schedule_changed:
        event, notifications_changed = await sync_reminders(
            session, cycle, principal=current.principal, today=_today()
        )
    else:
        event = await find_reminder(session, cycle.id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.treatment_update,
        family_id=family_id,
        resource=str(cycle.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "treatments")
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(cycle, data, event.id if event else None)


@router.delete("/treatment-cycles/{cycle_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cycle(
    family_id: uuid.UUID,
    cycle_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("treatments", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    cycle = await _get_cycle(session, family_id, cycle_id)
    # The FK cascades, but deleting explicitly keeps the behaviour true on SQLite lanes
    # where the cascade depends on PRAGMA foreign_keys, and makes the intent obvious:
    # a deleted treatment must stop nudging.
    notifications_changed = await clear_reminders(session, cycle)
    await session.delete(cycle)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.treatment_delete,
        family_id=family_id,
        resource=str(cycle_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "treatments")
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")


# ------------------------------------------------------------------ reminders


@router.post("/treatment-cycles/{cycle_id}/reminders", response_model=TreatmentCycleOut)
async def arm_reminders(
    family_id: uuid.UUID,
    cycle_id: uuid.UUID,
    response: Response,
    _flag: CurrentUser = Depends(require_flag("treatments", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> TreatmentCycleOut:
    """Arm infusion-day reminders for this cycle.

    Idempotent: arming an already-armed cycle preserves the existing series and answers
    200 instead of forking a second one (two taps would otherwise produce two identical
    recurring series and double every calendar entry).
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    cycle = await _get_cycle(session, family_id, cycle_id)
    event = await find_reminder(session, cycle.id)
    already = event is not None
    needs_sync = not cycle.reminders_armed or not already
    # New arming needs an upcoming day. An active, already-armed series preserves
    # calendar moves, including a delayed final infusion past the original planned end.
    if cycle.status not in LIVE_STATUSES or (
        needs_sync and await next_unresolved_infusion(session, cycle, _today()) is None
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this treatment has no upcoming infusion day to remind about",
        )
    cycle.reminders_armed = True
    notifications_changed = False
    if needs_sync:
        event, notifications_changed = await sync_reminders(
            session, cycle, principal=current.principal, today=_today()
        )
    if event is None:  # unreachable — the guard above already ruled this out
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this treatment has no upcoming infusion day to remind about",
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.treatment_update,
        family_id=family_id,
        resource=str(cycle.id),
    )
    async with open_family_cipher(
        session, family_id, current.principal, reason="read treatment cycle"
    ) as cipher:
        data = _decrypt(cipher, cycle)
    await session.commit()
    await publish_change(redis, family_id, "treatments")
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    response.status_code = status.HTTP_200_OK if already else status.HTTP_201_CREATED
    return _out(cycle, data, event.id)


@router.delete("/treatment-cycles/{cycle_id}/reminders", status_code=status.HTTP_204_NO_CONTENT)
async def disarm_reminders(
    family_id: uuid.UUID,
    cycle_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("treatments", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Turn infusion reminders off. Disarming an unarmed cycle is not an error."""
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    cycle = await _get_cycle(session, family_id, cycle_id)
    cycle.reminders_armed = False
    notifications_changed = await clear_reminders(session, cycle)
    await session.commit()
    await publish_change(redis, family_id, "treatments")
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
