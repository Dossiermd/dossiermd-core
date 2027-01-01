"""Calendar endpoints: scheduled events + reminder notifications.

Events carry encrypted titles/notes/location; listing decrypts through the
audited boundary. ``GET /notifications`` lazily generates any due reminders (so
they appear as soon as the user opens the app) and the cron worker pushes them to
already-open clients. Changes publish real-time events so other sessions refetch.
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import Field
from sqlalchemy import ColumnElement, and_, delete, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_member
from app.localization import is_valid_timezone
from app.models.audit import ActorType, AuditAction
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.measurement import MetricType
from app.models.member_link import MemberLink
from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification
from app.models.share import SharedRecord, ShareStatus
from app.models.supplement import Supplement, SupplementIntake
from app.models.treatment import TreatmentCycle
from app.realtime import publish_change
from app.schemas import EventCreate as SharedEventCreate
from app.schemas import (
    EventOut,
    EventResolve,
    EventUpdate,
    NextDueOut,
    NotificationOut,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import blind_if_strict, hydrate_member_display_names, is_blinded
from app.services import questionnaire_catalog as qcatalog
from app.services.assessment import satisfied_assessment_days
from app.services.checkin import satisfied_checkin_days
from app.services.cycle import satisfied_cycle_days
from app.services.dose_schedule import effective_schedule
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.journal import satisfied_journal_days
from app.services.measurement import require_keys_to_replace, satisfied_measurement_days
from app.services.members import get_member
from app.services.password_reset_hold import hold_kind
from app.services.private_egress import source_predicate
from app.services.schedule import (
    SELF_LOG_REMINDER_TYPES,
    EventContent,
    _encrypt_into,
    canonical_event_content,
    create_event,
    decrypt_event,
    effective_private,
    event_local_day,
    has_reminder_notifications,
    is_late_dose,
    is_reminder_event,
    is_stale_handover_nudge,
    lock_event,
    off_reminder_sql,
    public_event_filters,
    questionnaire_dormant,
    recurs_from,
    reminder_due,
    reminder_series_name,
    resolve_event,
    roll_reminder_forward,
    update_reminder_timing,
    validate_record_link,
)
from app.services.sleep import satisfied_sleep_days
from app.services.supplement import (
    account_day,
    course_complete,
    covered_dose_reminders,
    decrypt_payload,
    log_intake,
    satisfied_supplement_days,
    schedule_today,
)
from app.services.supply import SUPPLY_ALERT_KINDS
from app.services.treatment import LIVE_STATUSES, find_reminder, next_unresolved_infusion

router = APIRouter(prefix="/families/{family_id}", tags=["schedule"])

# Default lookback for GET /events when the caller gives no start/end/limit: all future
# events plus roughly the last year. Explicit params override (start=1900-01-01 is the
# "everything" escape hatch), so the endpoint stays bounded on years-old calendars.
_EVENTS_DEFAULT_LOOKBACK_DAYS = 366

# GET /notifications stays O(bounded): only look back this far and return at most this
# many rows (most recent first). Structural expiry in the worker tick
# (``expire_stale_reminder_notifications``) prunes the stale reminder rows behind this
# window so the table itself stays small too.
_NOTIFICATIONS_LOOKBACK_DAYS = 30
_NOTIFICATIONS_LIMIT = 200


class EventCreate(SharedEventCreate):
    """What the apps send. The public API can't add an event with its reminder off."""

    remind: bool | None = Field(
        default=None, description="False adds the event with its reminder off."
    )


def _today() -> datetime.date:
    return datetime.datetime.now(tz=datetime.UTC).date()


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _effective_private_expr() -> ColumnElement[bool]:
    """True when the event's own marker or a linked source is private: the
    negation of the one filter PAT/hub egress applies, so the two can never disagree."""
    return not_(and_(*public_event_filters()))


def _out(
    event: CalendarEvent,
    content: EventContent,
    effective_private: bool = False,
    *,
    zone: str | None,
) -> EventOut:
    """``zone`` reads the clock time of an event that has none of its own."""
    due_at, due_on = (
        reminder_due(event, zone) if event.status == EventStatus.scheduled else (None, None)
    )
    return EventOut(
        id=event.id,
        member_id=event.member_id,
        record_id=event.record_id,
        supplement_id=event.supplement_id,
        treatment_cycle_id=event.treatment_cycle_id,
        exclude_from_processing=event.exclude_from_processing,
        effective_private=effective_private,
        event_type=event.event_type,
        is_reminder=is_reminder_event(event),
        remind=event.schedule_active,
        scheduled_for=event.scheduled_for,
        scheduled_time=event.scheduled_time,
        timezone=event.timezone,
        status=event.status,
        completed_on=event.completed_on,
        recurrence_interval=event.recurrence_interval,
        recurrence_unit=event.recurrence_unit,
        recurrence_weekdays=event.recurrence_weekdays,
        recurrence_until=event.recurrence_until,
        recurrence_count=event.recurrence_count,
        reminder_days_before=event.reminder_days_before,
        title=content.title,
        notes=content.notes,
        location=content.location,
        metric_type=event.metric_type,
        custom_metric=event.custom_metric,
        questionnaire_key=event.questionnaire_key,
        screening_key=(content.screening_key if event.event_type == EventType.screening else None),
        document_id=event.document_id,
        external_uid_hash=event.external_uid_hash,
        reminder_due_at=due_at,
        reminder_due_on=due_on,
        created_at=event.created_at,
    )


async def _get_event(
    session: AsyncSession, family_id: uuid.UUID, event_id: uuid.UUID
) -> CalendarEvent:
    event = await session.get(CalendarEvent, event_id)
    if event is None or event.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    return event


async def _read_event(
    session: AsyncSession,
    family_id: uuid.UUID,
    event_id: uuid.UUID,
    principal: Principal,
    *,
    exclude_private: bool = False,
    zone: str | None,
) -> EventOut:
    """One event as it stands now, decrypted through the boundary and audited as a read —
    what a create or resolve retry answers with."""
    if exclude_private:
        event = (
            await session.execute(
                select(CalendarEvent)
                .where(
                    CalendarEvent.id == event_id,
                    CalendarEvent.family_id == family_id,
                    *public_event_filters(),
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if event is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    else:
        event = await _get_event(session, family_id, event_id)
        # reserve may leave a pre-commit identity-map row loaded or expire it.
        await session.refresh(event)
    async with open_family_cipher(session, family_id, principal, reason="read event") as cipher:
        content = decrypt_event(cipher, event)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.event_read,
        family_id=family_id,
        resource=str(event.id),
    )
    return _out(event, content, await effective_private(session, event), zone=zone)


# User-scoped security bell rows: the alert kinds plus the projected account notices
# (app/services/auth_security_notices.BELL_KINDS). Clients compose the fixed copy.
_FAMILY_NOTICE_KINDS = ("key_change", "emergency_key_change", "emergency_changed")
_SECURITY_KINDS = (
    "security",
    "security_api_token",
    "security_reset_hold",
    "security_export",
    "share_used",
    "sharing_policy",
    "session_reuse",
    "twofa_enable",
    "twofa_disable",
    "twofa_reissue",
)


@router.post(
    "/events",
    response_description="Original create result or previously committed acknowledgement",
    response_model=EventOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_calendar_event(
    family_id: uuid.UUID,
    req: EventCreate,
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
) -> EventOut:
    return await _create_calendar_event(
        family_id, req, request, current, session, redis, remind=req.remind is not False
    )


async def _create_calendar_event(
    family_id: uuid.UUID,
    req: SharedEventCreate,
    request: Request,
    current: CurrentUser,
    session: AsyncSession,
    redis: Any,
    *,
    exclude_private: bool = False,
    remind: bool = True,
) -> EventOut:
    # Read before the reservation: losing it may expire the loaded user.
    zone = current.user.timezone
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await get_member(session, family_id, req.member_id)
    if req.recurrence_interval and req.recurrence_unit is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "recurrence_unit is required for repeats")

    # A form's retry after a lost response answers with the event the first attempt
    # created instead of adding a second one, which would also remind twice.
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("event", family_id),
        resource=CalendarEvent,
        subject={CalendarEvent.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        return await _read_event(
            session,
            family_id,
            reservation.resource_id,
            current.principal,
            exclude_private=exclude_private,
            zone=zone,
        )

    await validate_record_link(session, family_id, req.record_id, exclude_private=exclude_private)

    if req.event_type == EventType.assessment:
        questionnaire = qcatalog.get(req.questionnaire_key or "")
        if questionnaire is not None and not questionnaire.available_for_new:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "This questionnaire isn't available for new assessments.",
            )

    content = EventContent(
        title=req.title,
        notes=req.notes,
        location=req.location,
        screening_key=req.screening_key,
    )
    event = await create_event(
        session,
        family_id=family_id,
        member_id=req.member_id,
        event_type=req.event_type,
        scheduled_for=req.scheduled_for,
        scheduled_time=req.scheduled_time,
        # A reminder for a whole day belongs to the account's day, not the UTC one.
        timezone=req.timezone
        or (
            zone
            if not req.scheduled_time
            and (req.is_reminder or req.event_type in SELF_LOG_REMINDER_TYPES)
            else None
        ),
        content=content,
        recurrence_interval=req.recurrence_interval,
        recurrence_unit=req.recurrence_unit,
        recurrence_weekdays=req.recurrence_weekdays,
        recurrence_until=req.recurrence_until,
        recurrence_count=req.recurrence_count,
        is_reminder=bool(req.is_reminder),
        remind=remind,
        reminder_days_before=req.reminder_days_before,
        record_id=req.record_id,
        metric_type=req.metric_type,
        custom_metric=req.custom_metric,
        questionnaire_key=req.questionnaire_key,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = event.id
    await session.commit()
    await publish_change(redis, family_id, "events")
    return _out(event, content, await effective_private(session, event), zone=zone)


@router.get("/events", response_model=list[EventOut])
async def list_calendar_events(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    event_status: EventStatus | None = Query(default=None, alias="status"),
    start: datetime.date | None = Query(default=None, description="Events on/after this date."),
    end: datetime.date | None = Query(default=None, description="Events on/before this date."),
    limit: int | None = Query(default=None, ge=1, le=2000, description="Most recent N events."),
    viewer_tz: str | None = Query(
        default=None,
        max_length=64,
        description="The device's IANA timezone, used for `reminder_due_at` when neither the "
        "event nor the account has one. A name the server doesn't know is ignored.",
    ),
    include_off: bool = Query(
        default=False, description="Also list the reminders that are turned off (`remind` false)."
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[EventOut]:
    return await read_calendar_events(
        family_id=family_id,
        member_id=member_id,
        event_status=event_status,
        start=start,
        end=end,
        limit=limit,
        current=current,
        session=session,
        viewer_tz=viewer_tz,
        include_off=include_off,
    )


async def read_calendar_events(
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    event_status: EventStatus | None,
    start: datetime.date | None,
    end: datetime.date | None,
    limit: int | None,
    current: CurrentUser,
    session: AsyncSession,
    exclude_private: bool = False,
    viewer_tz: str | None = None,
    include_off: bool = False,
) -> list[EventOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    # The privacy flag rides the same query as correlated EXISTS clauses: no per-event read.
    stmt = select(CalendarEvent, _effective_private_expr()).where(
        CalendarEvent.family_id == family_id
    )
    if exclude_private:
        stmt = stmt.where(source_predicate("calendar_events", family_id=family_id))
    if member_id is not None:
        stmt = stmt.where(CalendarEvent.member_id == member_id)
    if event_status is not None:
        stmt = stmt.where(CalendarEvent.status == event_status)
    if not include_off:
        stmt = stmt.where(~off_reminder_sql())
    if start is None and end is None and limit is None:
        # Bounded default: all future events + ~the last year, so listing (and the
        # decrypt loop below) doesn't grow forever with calendar history.
        stmt = stmt.where(
            CalendarEvent.scheduled_for
            >= _today() - datetime.timedelta(days=_EVENTS_DEFAULT_LOOKBACK_DAYS)
        )
    if start is not None:
        stmt = stmt.where(CalendarEvent.scheduled_for >= start)
    if end is not None:
        stmt = stmt.where(CalendarEvent.scheduled_for <= end)
    if limit is not None:
        # Most recent N: take them descending in SQL, then restore ascending order.
        stmt = stmt.order_by(
            CalendarEvent.scheduled_for.desc(),
            CalendarEvent.scheduled_time.desc().nulls_first(),
            CalendarEvent.id.desc(),
        ).limit(limit)
    else:
        stmt = stmt.order_by(
            CalendarEvent.scheduled_for,
            CalendarEvent.scheduled_time.asc().nulls_last(),
            CalendarEvent.id,
        )
    rows = list((await session.execute(stmt)).tuples())
    private = {event.id: bool(flag) for event, flag in rows}
    events = [event for event, _ in rows]
    if limit is not None:
        events.reverse()  # response stays ascending
    zone = current.user.timezone
    if not zone and viewer_tz and is_valid_timezone(viewer_tz):
        zone = viewer_tz

    out: list[EventOut] = []
    if events:
        async with open_family_cipher(
            session, family_id, current.principal, reason="list events", for_write=False
        ) as cipher:
            for e in events:
                try:
                    out.append(_out(e, decrypt_event(cipher, e), private[e.id], zone=zone))
                except PrivateSlotUnavailableError:
                    if cipher._dk_private is None:
                        continue
                    raise
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.event_read,
            family_id=family_id,
            reason=f"listed {len(out)} events",
        )
    return out


@router.patch("/events/{event_id}", response_model=EventOut)
async def update_calendar_event(
    family_id: uuid.UUID,
    event_id: uuid.UUID,
    req: EventUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> EventOut:
    # Read only after the lock: an edit must serialize with a privacy flip.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    event = await _get_event(session, family_id, event_id)
    locked = await lock_event(session, event_id)
    if locked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    event = locked
    data = req.model_dump(exclude_unset=True)
    if "remind" in data and (event.supplement_id or event.treatment_cycle_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "This reminder belongs to a dose schedule or a treatment. Turn it on or off there.",
        )
    if event.treatment_cycle_id is not None:
        # The server owns linked recurrence for every outcome. Full editor bodies
        # can echo an arbitrary end and a null count; neither may become trusted state.
        for field in (
            "recurrence_interval",
            "recurrence_unit",
            "recurrence_weekdays",
            "recurrence_until",
            "recurrence_count",
        ):
            data.pop(field, None)
    upcoming = None
    current_infusion = None
    reopening = (
        event.status != EventStatus.scheduled and data.get("status") == EventStatus.scheduled
    )
    recurrence_changed = any(
        field in data and data[field] != getattr(event, field)
        for field in (
            "scheduled_for",
            "recurrence_interval",
            "recurrence_unit",
            "recurrence_weekdays",
            "recurrence_until",
            "recurrence_count",
        )
    )
    if (
        event.treatment_cycle_id is not None
        and data.get("status", event.status) == EventStatus.scheduled
        and (reopening or recurrence_changed)
    ):
        cycle = await session.get(TreatmentCycle, event.treatment_cycle_id)
        if (
            cycle is not None
            and cycle.family_id == family_id
            and (not reopening or (cycle.reminders_armed and cycle.status in LIVE_STATUSES))
        ):
            candidate = CalendarEvent(
                scheduled_for=data.get("scheduled_for", event.scheduled_for),
                recurrence_interval=data.get("recurrence_interval", event.recurrence_interval),
                recurrence_unit=data.get("recurrence_unit", event.recurrence_unit),
                recurrence_weekdays=data.get("recurrence_weekdays", event.recurrence_weekdays),
                recurrence_until=data.get("recurrence_until", event.recurrence_until),
                recurrence_count=data.get("recurrence_count", event.recurrence_count),
            )
            series_until = event.recurrence_until
            if not reopening and candidate.scheduled_for != event.scheduled_for:
                current_infusion = await next_unresolved_infusion(
                    session,
                    cycle,
                    _today(),
                    candidate=event,
                    exclude_event_id=event.id,
                    rescheduling=True,
                    series_until=event.recurrence_until,
                )
                if current_infusion is not None:
                    candidate.recurrence_count = current_infusion.remaining
                    series_until = current_infusion.until
                    delay = max(0, (candidate.scheduled_for - event.scheduled_for).days)
                    if series_until is not None:
                        # A date-only move shifts the remaining course, capped at the
                        # last representable date. Earlier moves keep the old end.
                        series_until += datetime.timedelta(
                            days=min(delay, (datetime.date.max - series_until).days)
                        )
                        candidate.recurrence_until = series_until
            upcoming = await next_unresolved_infusion(
                session,
                cycle,
                _today(),
                candidate=candidate,
                exclude_event_id=event.id,
                rescheduling=not reopening,
                series_until=series_until,
            )
        if upcoming is None or upcoming.on != data.get("scheduled_for", event.scheduled_for):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                (
                    "This treatment has no upcoming reminders. "
                    "Check its status and reminder settings in Treatment cycles."
                    if reopening
                    else "An infusion on this date is already completed, cancelled or missed. "
                    "Choose another date."
                ),
            )
        if (
            current_infusion is not None
            and current_infusion.remaining is not None
            and upcoming.remaining != current_infusion.remaining
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This date would skip remaining infusion reminders. Choose another date.",
            )
        if reopening:
            reminder = await find_reminder(session, event.treatment_cycle_id)
            if reminder is not None and reminder.id != event.id:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "This treatment already has a scheduled reminder."
                )
    new_day = data.get("scheduled_for", event.scheduled_for)
    new_time = data.get("scheduled_time", event.scheduled_time)
    if event.supplement_id is not None and (
        reopening or (new_day, new_time) != (event.scheduled_for, event.scheduled_time)
    ):
        # Put back on (or moved within) a day it already has a dose for: completing it then logs a
        # new dose. The earlier one still covers this reminder, not another of the day's.
        await session.execute(
            update(SupplementIntake)
            .where(
                SupplementIntake.family_id == family_id,
                SupplementIntake.reminder_event_id == event.id,
                SupplementIntake.reminder_on == new_day,
            )
            .values(reminder_on=None)
        )
    new_type = data.get("event_type", event.event_type)
    type_changes = new_type != event.event_type
    notifications_changed = await update_reminder_timing(
        session,
        event,
        scheduled_for=data.get("scheduled_for", event.scheduled_for),
        scheduled_time=data.get("scheduled_time", event.scheduled_time),
        timezone=data.get("timezone", event.timezone),
        reminder_days_before=data.get("reminder_days_before", event.reminder_days_before),
        remind=data.get("remind"),
        status=data.get("status", event.status),
    )
    # Tier-0 fields update directly.
    for field in (
        "event_type",
        "recurrence_interval",
        "recurrence_unit",
        "recurrence_weekdays",
        "recurrence_until",
        "recurrence_count",
        "metric_type",
    ):
        if field in data:
            setattr(event, field, data[field])
    event.is_reminder = event.event_type == EventType.other and data.get(
        "is_reminder", event.is_reminder
    )
    if upcoming is not None:
        event.recurrence_count = upcoming.remaining
        event.recurrence_until = upcoming.until
    eff_priv = await effective_private(session, event)
    async with open_family_cipher(
        session, family_id, current.principal, reason="update event"
    ) as cipher:
        current_content = decrypt_event(cipher, event)
        raw_qk = data.get("questionnaire_key", event.questionnaire_key)
        if new_type == EventType.assessment and (
            type_changes or raw_qk != event.questionnaire_key or data.get("remind")
        ):
            questionnaire = qcatalog.get(raw_qk or "")
            if questionnaire is not None and not questionnaire.available_for_new:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "This questionnaire isn't available for new assessments.",
                )
        # custom_metric only means something on an 'other' reminder — clear it when the
        # metric moves off "other" so a stale name can't mis-key satisfied-day matching.
        raw_cm = (
            data.get("custom_metric", event.custom_metric)
            if event.metric_type == MetricType.other
            else None
        )
        if raw_cm and raw_cm != event.custom_metric:
            raw_cm = await reminder_series_name(
                session, family_id, event.member_id, raw_cm, current.principal, editing=True
            )
        # Names go on the row only once blinded, so a self-keyed family's never reach it plain.
        event.questionnaire_key = (
            blind_if_strict(cipher, "questionnaire_key", raw_qk) if raw_qk else None
        )
        event.custom_metric = blind_if_strict(cipher, "custom_metric", raw_cm) if raw_cm else None
        new_content = await canonical_event_content(
            session,
            cipher,
            event,
            EventContent(
                title=data.get("title", current_content.title),
                notes=data.get("notes", current_content.notes),
                location=data.get("location", current_content.location),
                screening_key=data.get("screening_key", current_content.screening_key),
            ),
        )
        _encrypt_into(
            cipher,
            event,
            new_content,
            private=eff_priv,
            raw_custom_metric=None if is_blinded(raw_cm) else raw_cm,
            raw_questionnaire_key=None if is_blinded(raw_qk) else raw_qk,
        )
        if cipher.strict_versioned:
            await session.flush()
            if raw_qk is not None and is_blinded(event.questionnaire_key):
                set_committed_value(event, "questionnaire_key", raw_qk)
            if raw_cm is not None and is_blinded(event.custom_metric):
                set_committed_value(event, "custom_metric", raw_cm)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.event_update,
        family_id=family_id,
        resource=str(event.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(
        event, new_content, await effective_private(session, event), zone=current.user.timezone
    )


#: How far back a living reminder's passed occurrence can still be resolved (a late "taken").
LATE_RESOLVE_DAYS = 30

#: The clients show this sentence for the ``event_moved`` code (tests/fixtures/event_moved_v1.json).
EVENT_MOVED = "This event has moved to another date, so nothing was saved. Refresh to see it."


def _occurrence_resolvable(event: CalendarEvent, asked: datetime.date, *, is_living: bool) -> bool:
    """Whether a resolve of the occurrence dated ``asked`` can apply to the row as it stands.
    Each occurrence of an appointment series is its own row, so only its own date fits; a
    living reminder's single row may already have moved past one of its dates.

    The row keeps no list of the dates it was on, so its recurrence and its creation decide.
    An unanswered date someone moved it to by hand, off that recurrence, is refused: storing no
    dose is safer than storing one for a day the reminder was never on."""
    if asked == event.scheduled_for:
        return True
    oldest = max(
        _today() - datetime.timedelta(days=LATE_RESOLVE_DAYS),
        # A day of slack here and below: the date is the person's, the server's is UTC.
        event.created_at.date() - datetime.timedelta(days=1),
    )
    # Someone may have moved the row ahead: the dates it skipped are still to come, not past.
    newest = _today() + datetime.timedelta(days=1)
    return (
        is_living
        and oldest <= asked <= newest
        and asked < event.scheduled_for
        and recurs_from(event, asked)
    )


async def _resolve(
    family_id: uuid.UUID,
    event_id: uuid.UUID,
    req: EventResolve,
    current: CurrentUser,
    session: AsyncSession,
    redis,
    request: Request,
) -> EventOut:
    new_status = req.status
    # Read before the reservation: losing it may expire the loaded user.
    zone = current.user.timezone
    # The occurrence the client saw. The row may have moved since: another resolve, the
    # worker's roll of an overdue reminder, or an edit.
    occurrence_day = req.scheduled_for
    event = await _get_event(session, family_id, event_id)
    # Lock before reserve, so a keyed loser sees the winner's receipt.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    locked = await lock_event(session, event_id)
    if locked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    event = locked
    # A retry after a lost response answers with what the first attempt
    # returned, as it stands now, and resolves nothing. Without the key, the occurrence date
    # and the dose's own record of it (``reminder_event_id``, ``reminder_on``) tell a repeat
    # from a new resolve, so it can never log or silence the next occurrence.
    #
    # *Recurring* reminders (supplement doses, measurement readings, custom ones) are a
    # living schedule, never "consumed": completing a supplement reminder logs a dose for
    # its occurrence day, then any outcome rolls the single row forward so the nudge
    # re-appears next occurrence (no spawned per-day rows, no cross-day completion).
    # Explicitly resolving the last occurrence records its outcome instead of rolling.
    # Per-day doneness is computed from the logged data elsewhere. One-off events (and
    # appointments/tests) fall through to the normal resolve path that spawns/marks done.
    is_living = is_reminder_event(event) and event.recurrence_interval is not None
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("event_resolve", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        # A lost savepoint reservation may expire every pre-reserve object.
        await session.refresh(event)
        # The receipt is keyed per unit, not per event, so it names the row it answered for.
        # A different row is a legitimate replay only for a resolved one-off series, whose
        # answer was its spawned next occurrence. A living reminder answers with itself, and
        # a still-open event was never resolved by this key — replaying there would answer
        # with another event's row and leave this one (and its dose) unresolved.
        if reservation.resource_id != event_id:
            if is_living or event.status == EventStatus.scheduled:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "Idempotency-Key reused for another event"
                )
        return await _read_event(
            session,
            family_id,
            reservation.resource_id,
            current.principal,
            zone=zone,
        )
    is_open = event.status == EventStatus.scheduled and event.scheduled_for == occurrence_day
    # A day this reminder already logged a dose for is a repeat, even if the row has moved in a
    # way its recurrence no longer explains.
    earlier_dose = (
        await session.scalar(
            select(SupplementIntake).where(
                SupplementIntake.family_id == family_id,
                SupplementIntake.reminder_event_id == event.id,
                SupplementIntake.reminder_on == occurrence_day,
            )
        )
        if is_living
        else None
    )
    if earlier_dose is None and not _occurrence_resolvable(
        event, occurrence_day, is_living=is_living
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "event_moved", "message": EVENT_MOVED},
        )
    skipped_dose: SupplementIntake | None = None
    if (
        earlier_dose is not None
        and earlier_dose.status == "skipped"
        and new_status == EventStatus.completed
    ):
        # Skipped before, taken after all: `log_intake` below makes the skipped one a taken one.
        skipped_dose, earlier_dose = earlier_dose, None
    # The day it is where the event happens; the UTC day for one without a zone.
    event_day = event_local_day(event.timezone, _today(), _now())
    notifications_changed = is_open and await has_reminder_notifications(session, event)
    is_supplement = event.event_type == EventType.supplement and event.supplement_id is not None
    if is_living:
        if is_supplement and new_status == EventStatus.completed:
            # A late answer adds nothing to a day whose doses are all taken, wherever they
            # were logged. While one is still unrecorded it is taken at its word: a dose logged
            # from the medication names no slot, so it can't be matched to this one.
            day_met = not is_open and bool(
                await satisfied_supplement_days(
                    session, {(event.supplement_id, occurrence_day)}, taken_only=True
                )
            )
            supp = await session.get(Supplement, event.supplement_id)
            if supp is not None and earlier_dose is None and not day_met:
                await log_intake(
                    session,
                    supp=supp,
                    taken_on=occurrence_day,
                    source="reminder",
                    principal=current.principal,
                    reminder_event_id=event.id,
                )
                # A dose can satisfy another slot; the reader keys it by supplement/day.
                notifications_changed = (
                    notifications_changed
                    or (
                        await session.scalar(
                            select(Notification.id)
                            .join(CalendarEvent, Notification.event_id == CalendarEvent.id)
                            .where(
                                Notification.family_id == family_id,
                                Notification.kind == "reminder",
                                Notification.due_on == occurrence_day,
                                CalendarEvent.event_type == EventType.supplement,
                                CalendarEvent.supplement_id == supp.id,
                            )
                            .limit(1)
                        )
                    )
                    is not None
                )
            elif skipped_dose is not None:
                # The day already has all its taken doses, so the skip was wrong and adds nothing.
                await session.delete(skipped_dose)
            if (
                not is_open
                and event.scheduled_for == occurrence_day
                and event.status != EventStatus.completed
            ):
                # The last occurrence was recorded as missed or cancelled, then taken.
                event.status = EventStatus.completed
                event.completed_on = event_day
        # An occurrence the row has already left, or whose outcome is recorded, rolls nothing.
        if is_open:
            if not roll_reminder_forward(
                event, max(occurrence_day + datetime.timedelta(days=1), event_day)
            ):
                event.status = new_status
                event.completed_on = event_day if new_status == EventStatus.completed else None
            await record_audit(
                session,
                actor_type=current.principal.actor_type,
                actor_id=current.principal.actor_id,
                action=AuditAction.event_update,
                family_id=family_id,
                resource=str(event.id),
                reason=new_status.value,
            )
        if event.event_type == EventType.other:
            # Nothing logged will hide a custom reminder's answered day, so its nudge goes now.
            await session.execute(
                delete(Notification).where(
                    Notification.family_id == family_id,
                    Notification.event_id == event.id,
                    Notification.kind == "reminder",
                    Notification.due_on == occurrence_day,
                )
            )
        result = event
    else:
        result = (
            await resolve_event(
                session, event, current.principal, status=new_status, today=event_day
            )
            or event
        )
    if reservation is not None:
        reservation.resource_id = result.id
    eff_priv = await effective_private(session, result)
    async with open_family_cipher(
        session, family_id, current.principal, reason="read event after resolve"
    ) as cipher:
        content = decrypt_event(cipher, result)
        if is_living and result.supplement_id is not None:
            canonical = await canonical_event_content(session, cipher, result, content)
            if canonical.title != content.title:
                _encrypt_into(cipher, result, canonical, private=eff_priv)
            content = canonical
    await session.commit()
    await publish_change(redis, family_id, "events")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    if is_supplement:
        await publish_change(redis, family_id, "supplements")
    return _out(result, content, await effective_private(session, result), zone=zone)


@router.post(
    "/events/{event_id}/resolve",
    response_description="Original create result or previously committed acknowledgement",
    response_model=EventOut,
)
async def resolve_calendar_event(
    family_id: uuid.UUID,
    event_id: uuid.UUID,
    req: EventResolve,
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
) -> EventOut:
    """Resolve the occurrence dated ``scheduled_for`` as attended, cancelled, or missed. If it
    recurs, the next occurrence is returned (the series rolls forward either way). An
    occurrence is resolved once; 409 when the event is no longer on, or past, that date."""
    if req.status == EventStatus.scheduled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot resolve to 'scheduled'")
    return await _resolve(family_id, event_id, req, current, session, redis, request)


@router.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_calendar_event(
    family_id: uuid.UUID,
    event_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    event = await _get_event(session, family_id, event_id)
    notifications_changed = await has_reminder_notifications(session, event)
    # A supplement reminder's "set" state rides the supplements resource, not events — publish
    # it too so the Supplements page/other devices reflect the removed reminder live.
    was_supplement = event.event_type == EventType.supplement
    await session.delete(event)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.event_delete,
        family_id=family_id,
        resource=str(event_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "events")
    if was_supplement:
        await publish_change(redis, family_id, "supplements")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")


@router.get("/notifications", response_model=list[NotificationOut])
async def list_notifications(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[NotificationOut]:
    today = _today()
    # READ-ONLY endpoint. Rolling overdue reminders forward + generating due ones takes
    # write locks on calendar_events, so it's done by the worker (the `tick_reminders`
    # cron, every few minutes), NEVER on this high-frequency GET — that lock-taking on a
    # hot read path is what piled up and drained the connection pool, hanging login. Here
    # we only read existing notifications and suppress satisfied/past self-log reminders.

    # Acknowledged (read) notifications drop out of the bell 24h after being read —
    # unread ones always stay. Keeps the alert list current without manual clearing.
    now = _now()
    ack_cutoff = now - datetime.timedelta(hours=24)
    notifications = list(
        (
            await session.execute(
                select(Notification)
                .where(
                    Notification.family_id == family_id,
                    # Bounded read: nothing older than the lookback surfaces (the worker
                    # tick expires stale reminder rows; older non-reminder rows age out
                    # of the bell here even before cleanup runs).
                    Notification.due_on
                    >= today - datetime.timedelta(days=_NOTIFICATIONS_LOOKBACK_DAYS),
                    or_(Notification.read_at.is_(None), Notification.read_at >= ack_cutoff),
                    # Snoozed reminders stay hidden until their snooze time passes.
                    or_(
                        Notification.snoozed_until.is_(None),
                        Notification.snoozed_until <= now,
                    ),
                    # A timed reminder stays hidden until its slot's clock time.
                    or_(Notification.due_at.is_(None), Notification.due_at <= now),
                    # User-scoped rows (kind=support — "an operator replied to YOUR
                    # ticket") surface only to their owner, never to co-members.
                    or_(
                        Notification.user_id.is_(None),
                        Notification.user_id == current.user.id,
                    ),
                )
                # Most recent first + LIMIT keeps the endpoint O(bounded); the response
                # is re-sorted ascending below (out.sort), as before.
                .order_by(Notification.due_on.desc())
                .limit(_NOTIFICATIONS_LIMIT)
            )
        ).scalars()
    )
    if not notifications:
        await session.commit()
        return []

    reminders = [n for n in notifications if n.kind == "reminder" and n.event_id]
    alerts = [n for n in notifications if n.kind == "family_history"]
    link_requests = [n for n in notifications if n.kind == "link_request"]
    teen_handover = [n for n in notifications if n.kind == "teen_handover"]
    moved_out = [n for n in notifications if n.kind == "moved_out"]
    link_confirmed = [n for n in notifications if n.kind == "link_confirmed"]
    connection_accepted = [n for n in notifications if n.kind == "connection_accepted"]
    connection_request = [n for n in notifications if n.kind == "connection_request"]
    break_glass = [n for n in notifications if n.kind == "break_glass"]
    support_replies = [n for n in notifications if n.kind == "support"]
    adherence_drops = [n for n in notifications if n.kind == "adherence_drop"]
    supply_alerts = [n for n in notifications if n.kind in SUPPLY_ALERT_KINDS]
    security_alerts = [n for n in notifications if n.kind in _SECURITY_KINDS]
    key_changes = [n for n in notifications if n.kind in _FAMILY_NOTICE_KINDS]
    file_blocked = [n for n in notifications if n.kind == "file_blocked"]
    inbox_items = [n for n in notifications if n.kind in ("inbox", "inbox_held")]

    member_rows = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    if member_rows:
        with contextlib.suppress(HTTPException):
            await hydrate_member_display_names(session, family_id, member_rows)
    members = {m.id: m.display_name for m in member_rows}
    # Privacy of grief: reminders about a deceased member never surface (covers
    # notifications generated before they were marked deceased) — see _surfacing_reminders.
    deceased = {m.id for m in member_rows if m.is_deceased}
    # A handover nudge goes stale the moment the teen dies or claims a login —
    # drop existing rows at read time (generation only guards new ones). So does one sent
    # before they reached the account age: that handover is refused.
    claimed = {m.id for m in member_rows if m.user_id is not None}
    by_id = {m.id: m for m in member_rows}
    teen_handover = [
        n
        for n in teen_handover
        if n.member_id not in deceased
        and n.member_id not in claimed
        and not (n.member_id in by_id and is_stale_handover_nudge(by_id[n.member_id], n.due_on))
    ]
    adherence_drops = [n for n in adherence_drops if n.member_id not in deceased]
    supply_live = await _surfacing_supply_alerts(
        session,
        family_id,
        supply_alerts,
        deceased=deceased,
        account_tz=current.user.timezone,
        now=now,
    )
    name = lambda mid: members.get(mid, "Unknown")  # noqa: E731

    out: list[NotificationOut] = []

    # Family-history nudges carry no encrypted content; just flag whether the
    # triggering condition was also shared (so the client can deep-link to it).
    if alerts:
        src_ids = {n.source_record_id for n in alerts if n.source_record_id}
        shared_src: set[uuid.UUID] = set()
        if src_ids:
            shared_src = set(
                (
                    await session.execute(
                        select(SharedRecord.source_record_id).where(
                            SharedRecord.recipient_family_id == family_id,
                            SharedRecord.source_record_id.in_(src_ids),
                            SharedRecord.status == ShareStatus.active,
                        )
                    )
                )
                .scalars()
                .all()
            )
        for n in alerts:
            out.append(
                NotificationOut(
                    id=n.id,
                    kind="family_history",
                    member_id=n.member_id,
                    member_name=name(n.member_id),
                    due_on=n.due_on,
                    read=n.read_at is not None,
                    shared=n.source_record_id in shared_src,
                )
            )

    # One-time "give this teen their own login" nudges — the client composes the
    # copy and deep-links to the person page (the claim flow keeps their history).
    for n in teen_handover:
        out.append(
            NotificationOut(
                id=n.id,
                kind="teen_handover",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
            )
        )

    # "X moved out into their own family" — so co-members learn the person is now managed
    # here (and, under a placeholder retention, that their data left with them). No text
    # stored; the client composes the copy and deep-links to the person.
    for n in moved_out:
        out.append(
            NotificationOut(
                id=n.id,
                kind="moved_out",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
            )
        )

    # Break-glass — the owner side ("emergency access requested — review/veto in Connections")
    # and the grantee side ("emergency access granted"). No sensitive text; the client composes
    # the message and deep-links to Connections. Kept generic on purpose.
    for n in break_glass:
        out.append(
            NotificationOut(
                id=n.id,
                kind="break_glass",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
            )
        )

    # Adherence-drop nudges — a caregiver-facing "X's <supplement> is being missed lately".
    # source_record_id IS the supplement id, surfaced as supplement_id so the client can name
    # the regimen and deep-link to it. No text stored; the client composes the copy.
    for n in adherence_drops:
        out.append(
            NotificationOut(
                id=n.id,
                kind="adherence_drop",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                supplement_id=n.source_record_id,
            )
        )

    # Support replies — user-scoped (the list filter already hid them from co-members).
    # No text stored; the client composes the copy and deep-links to the ticket.
    for n in support_replies:
        out.append(
            NotificationOut(
                id=n.id,
                kind="support",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                ticket_id=n.source_record_id,
            )
        )

    # "The family's keys were changed", here or in a family that has emergency access to this
    # one (whose new safety code must be confirmed). The client composes the copy.
    for n in key_changes:
        out.append(
            NotificationOut(
                id=n.id,
                kind=n.kind,
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
            )
        )

    # Security alerts — user-scoped like support (the list filter already hid them
    # from co-members). No text stored; clients compose the copy and destination.
    held = (
        await hold_kind(session, current.user)
        if any(n.kind == "security_reset_hold" for n in security_alerts)
        else None
    )
    for n in security_alerts:
        out.append(
            NotificationOut(
                id=n.id,
                kind=n.kind,
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                reset_hold_kind=held if n.kind == "security_reset_hold" else None,
            )
        )

    # "A file didn't pass the security check and was removed" — family-scoped; no text
    # stored, the client composes the copy.
    blocked_ids = {n.source_record_id for n in file_blocked if n.source_record_id}
    blocked_docs = (
        set(
            (
                await session.execute(
                    select(Document.id).where(
                        Document.id.in_(blocked_ids), Document.family_id == family_id
                    )
                )
            ).scalars()
        )
        if blocked_ids
        else set()
    )
    for n in file_blocked:
        out.append(
            NotificationOut(
                id=n.id,
                kind="file_blocked",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                document_id=n.source_record_id if n.source_record_id in blocked_docs else None,
            )
        )

    # Caller-owned forwarded mail; the existing user_id filter hides it from co-members.
    for n in inbox_items:
        out.append(
            NotificationOut(
                id=n.id,
                kind=n.kind,
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                inbound_message_id=n.source_record_id,
            )
        )

    # Cross-family member-link requests — deep-link to that connection's review.
    # source_record_id is the proposed MemberLink id; resolve it to its connection.
    if link_requests:
        link_ids = {n.source_record_id for n in link_requests if n.source_record_id}
        links = {
            ml.id: ml
            for ml in (
                await session.execute(select(MemberLink).where(MemberLink.id.in_(link_ids)))
            ).scalars()
        }
        for n in link_requests:
            ml = links.get(n.source_record_id) if n.source_record_id else None
            out.append(
                NotificationOut(
                    id=n.id,
                    kind="link_request",
                    member_id=n.member_id,
                    member_name=name(n.member_id),
                    due_on=n.due_on,
                    read=n.read_at is not None,
                    connection_id=ml.connection_id if ml else None,
                    link_id=ml.id if ml else None,
                )
            )

    # "Your link was confirmed" — source_record_id is the MemberLink; resolve its
    # connection so the bell can deep-link to the connection review page.
    if link_confirmed:
        ids = {n.source_record_id for n in link_confirmed if n.source_record_id}
        links = {
            ml.id: ml
            for ml in (
                await session.execute(select(MemberLink).where(MemberLink.id.in_(ids)))
            ).scalars()
        }
        for n in link_confirmed:
            ml = links.get(n.source_record_id) if n.source_record_id else None
            out.append(
                NotificationOut(
                    id=n.id,
                    kind="link_confirmed",
                    member_id=n.member_id,
                    member_name=name(n.member_id),
                    due_on=n.due_on,
                    read=n.read_at is not None,
                    connection_id=ml.connection_id if ml else None,
                    link_id=ml.id if ml else None,
                )
            )

    # "Your connection was accepted" — source_record_id IS the connection id.
    for n in connection_accepted:
        out.append(
            NotificationOut(
                id=n.id,
                kind="connection_accepted",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                connection_id=n.source_record_id,
            )
        )

    # "A family wants to connect" — source_record_id IS the (pending) connection id, so
    # the bell can deep-link to the connection to accept/reject.
    for n in connection_request:
        out.append(
            NotificationOut(
                id=n.id,
                kind="connection_request",
                member_id=n.member_id,
                member_name=name(n.member_id),
                due_on=n.due_on,
                read=n.read_at is not None,
                connection_id=n.source_record_id,
            )
        )

    # Reminders need the (encrypted) event title — open the boundary only if any surface.
    live = (
        await _surfacing_reminders(
            session, family_id, reminders, deceased=deceased, today=today, now=now
        )
        if reminders
        else []
    )
    # Refill alerts store no text either: the regimen's name rides the same boundary open.
    if live or supply_live:
        async with open_family_cipher(
            session,
            family_id,
            current.principal,
            reason="read reminders and refill alerts",
            for_write=False,
        ) as cipher:
            for n, item in supply_live:
                try:
                    supply_title = decrypt_payload(cipher, item).get("name")
                except PrivateSlotUnavailableError:
                    if cipher.has_private_key:
                        raise
                    continue  # a private item while its key is locked: no alert to show
                out.append(
                    NotificationOut(
                        id=n.id,
                        kind=n.kind,
                        member_id=n.member_id,
                        member_name=name(n.member_id),
                        due_on=n.due_on,
                        read=n.read_at is not None,
                        supplement_id=n.source_record_id,
                        title=supply_title,
                        regimen_kind=item.kind,
                    )
                )
            for n, event in live:
                try:
                    content = decrypt_event(cipher, event)
                except PrivateSlotUnavailableError:
                    if cipher.has_private_key:
                        raise
                    continue
                # Readable now, on a family that seals it; a name nothing can restore is unknown.
                if event.event_type == EventType.assessment and (
                    is_blinded(event.questionnaire_key)
                    or questionnaire_dormant(event.questionnaire_key)
                ):
                    continue
                out.append(
                    NotificationOut(
                        id=n.id,
                        kind="reminder",
                        event_id=n.event_id,
                        member_id=n.member_id,
                        member_name=name(n.member_id),
                        event_type=event.event_type,
                        metric_type=event.metric_type,
                        custom_metric=event.custom_metric,
                        supplement_id=event.supplement_id,
                        questionnaire_key=event.questionnaire_key,
                        record_id=event.record_id,
                        title=content.title,
                        # A dose's event may have rolled on to the next day already.
                        scheduled_for=n.due_on
                        if event.event_type == EventType.supplement
                        else event.scheduled_for,
                        scheduled_time=event.scheduled_time,
                        due_on=n.due_on,
                        read=n.read_at is not None,
                    )
                )

    out.sort(key=lambda o: o.due_on)
    await session.commit()  # persists the key_unwrap audit row from reading reminders
    return out


async def _surfacing_reminders(
    session: AsyncSession,
    family_id: uuid.UUID,
    reminders: list[Notification],
    *,
    deceased: set[uuid.UUID],
    today: datetime.date,
    now: datetime.datetime,
) -> list[tuple[Notification, CalendarEvent]]:
    """The reminder rows the bell may show, each with its event — shared by the bell and
    ``next-due`` so the two can never disagree. Drops a deceased member's reminders (privacy
    of grief), a deactivated/deleted supplement's, and a decoupled self-logging nudge whose
    day is past or already covered by the logged data, and any resolved event's reminder.
    Assessment reminders with non-null unknown/unavailable questionnaire keys
    stay dormant; key-less reminders keep their
    legacy behaviour. An event with a timezone judges "past" by its local date,
    so a 21:00 Los Angeles dose survives UTC midnight. A timed dose shows for
    ``DOSE_LATE_GRACE`` after its time even when its day has ended meanwhile.
    Plain Tier-0 reads: no decryption, no cipher."""
    reminders = [n for n in reminders if n.member_id not in deceased]
    if not reminders:
        return []
    ev_ids = {n.event_id for n in reminders}
    events = {
        e.id: e
        for e in (
            await session.execute(
                select(CalendarEvent).where(
                    CalendarEvent.id.in_(ev_ids), CalendarEvent.status == EventStatus.scheduled
                )
            )
        ).scalars()
    }
    # Decoupled self-logging reminders are "done" for a day once the logged data
    # covers it — suppress those, and never nag for a past day. Each logged dose covers
    # one of the day's reminders; a measurement day once any reading of that metric
    # exists. Plain Tier-0 counts, no decryption.
    dose_reminders = [
        (ev, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None
        and ev.event_type == EventType.supplement
        and ev.supplement_id is not None
    ]
    # A reading's day is judged in the reminder's own zone, so keep the zones apart.
    meas_by_zone: dict[
        str | None, set[tuple[uuid.UUID, MetricType, str | None, datetime.date]]
    ] = {}
    for n in reminders:
        ev = events.get(n.event_id)
        if ev is not None and ev.event_type == EventType.measurement and ev.metric_type is not None:
            meas_by_zone.setdefault(ev.timezone, set()).add(
                (ev.member_id, ev.metric_type, ev.custom_metric, n.due_on)
            )
    sleep_pairs = {
        (ev.member_id, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None and ev.event_type == EventType.sleep
    }
    journal_pairs = {
        (ev.member_id, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None and ev.event_type == EventType.journal
    }
    cycle_pairs = {
        (ev.member_id, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None and ev.event_type == EventType.cycle
    }
    checkin_pairs = {
        (ev.member_id, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None and ev.event_type == EventType.checkin
    }
    assessment_triples = {
        (ev.member_id, ev.questionnaire_key, n.due_on)
        for n in reminders
        if (ev := events.get(n.event_id)) is not None
        and ev.event_type == EventType.assessment
        and ev.questionnaire_key is not None
    }
    covered_doses = await covered_dose_reminders(session, dose_reminders)
    satisfied_meas = {
        zone: await satisfied_measurement_days(session, quads, family_id=family_id, tz=zone)
        for zone, quads in meas_by_zone.items()
    }
    satisfied_sleep = await satisfied_sleep_days(session, sleep_pairs)
    satisfied_journal = await satisfied_journal_days(session, journal_pairs)
    satisfied_cycle = await satisfied_cycle_days(session, cycle_pairs)
    satisfied_assessment = await satisfied_assessment_days(session, assessment_triples)
    satisfied_checkin = await satisfied_checkin_days(session, checkin_pairs)
    # A supplement reminder for a deactivated/deleted supplement must not nudge
    # (its event may linger from before reminders were cleared on deactivation).
    supp_ids = {ev.supplement_id for ev, _ in dose_reminders}
    active_supp_ids: set[uuid.UUID] = set()
    if supp_ids:
        active_supp_ids = set(
            (
                await session.execute(
                    select(Supplement.id).where(
                        Supplement.id.in_(supp_ids), Supplement.active.is_(True)
                    )
                )
            ).scalars()
        )
    live: list[tuple[Notification, CalendarEvent]] = []
    for n in reminders:
        event = events.get(n.event_id)
        if event is None:
            continue
        past = n.due_on < event_local_day(event.timezone, today, now)
        if event.event_type == EventType.supplement and event.supplement_id is not None:
            if event.supplement_id not in active_supp_ids:
                continue  # deactivated/deleted supplement — no reminder
            over = past and not is_late_dose(n, now)
            if over or (event.id, n.due_on) in covered_doses:
                continue
        if event.event_type == EventType.measurement and event.metric_type is not None:
            meas_key = (event.member_id, event.metric_type, event.custom_metric, n.due_on)
            if past or meas_key in satisfied_meas[event.timezone]:
                continue
        if event.event_type == EventType.sleep:
            if past or (event.member_id, n.due_on) in satisfied_sleep:
                continue
        if event.event_type == EventType.journal:
            if past or (event.member_id, n.due_on) in satisfied_journal:
                continue
        if event.event_type == EventType.cycle:
            if past or (event.member_id, n.due_on) in satisfied_cycle:
                continue
        if event.event_type == EventType.checkin:
            if past or (event.member_id, n.due_on) in satisfied_checkin:
                continue
        if event.event_type == EventType.assessment and event.questionnaire_key is not None:
            if questionnaire_dormant(event.questionnaire_key):
                continue
            asmt_key = (event.member_id, event.questionnaire_key, n.due_on)
            if past or asmt_key in satisfied_assessment:
                continue
        if event.is_reminder and event.recurrence_interval is not None and past:
            continue
        live.append((n, event))
    return live


async def _surfacing_supply_alerts(
    session: AsyncSession,
    family_id: uuid.UUID,
    alerts: list[Notification],
    *,
    deceased: set[uuid.UUID],
    account_tz: str | None,
    now: datetime.datetime,
) -> list[tuple[Notification, Supplement]]:
    """The refill alerts the bell may show, each with its item — shared by the bell and
    ``next-due`` so the two can never disagree. They surface only while their item still has a
    supply to alert on: tracked, active, not a completed course (paused, never alerted) and not
    private, for a living person. Deleting an item or a stock write clears its alerts already;
    this covers a row raised before the item changed, or a course that ended since. A course is
    judged on its schedule's own day, like the regimen list and the alert scan."""
    ids = {n.source_record_id for n in alerts if n.source_record_id}
    if not ids:
        return []
    regimen_day = account_day(account_tz, now)
    items = {
        s.id: s
        for s in (
            await session.execute(
                select(Supplement)
                .where(Supplement.family_id == family_id, Supplement.id.in_(ids))
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    live: list[tuple[Notification, Supplement]] = []
    for n in alerts:
        item = items.get(n.source_record_id) if n.source_record_id else None
        if (
            item is not None
            and item.active
            and item.tracks_supply
            and not course_complete(
                item,
                schedule_today(effective_schedule(item, today=regimen_day), now, regimen_day),
            )
            and not item.exclude_from_processing
            and n.member_id not in deceased
        ):
            live.append((n, item))
    return live


@router.get("/notifications/next-due", response_model=NextDueOut)
async def next_due_notification(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> NextDueOut:
    """The earliest instant a timed reminder or held refill alert the bell would show falls due
    (null when none) — the Android poller arms a one-shot wake for it. Same scoping as the bell
    and the same suppression (inactive supplement, satisfied day, deceased member, non-null
    unknown/unavailable questionnaire key, a refill alert whose item no longer has a supply to
    alert on). A snoozed one counts from the end of its snooze. Key-less assessment reminders keep
    their legacy behaviour. Tier-0 only, so the cipher stays shut, and a sealed questionnaire key is
    taken for an available one: at worst the phone wakes for a reminder the bell then
    leaves out."""
    now = _now()
    upcoming = list(
        (
            await session.execute(
                select(Notification)
                .where(
                    Notification.family_id == family_id,
                    or_(
                        and_(Notification.kind == "reminder", Notification.event_id.isnot(None)),
                        Notification.kind.in_(SUPPLY_ALERT_KINDS),
                    ),
                    or_(Notification.due_at > now, Notification.snoozed_until > now),
                    Notification.read_at.is_(None),
                    or_(
                        Notification.user_id.is_(None),
                        Notification.user_id == current.user.id,
                    ),
                )
                .order_by(Notification.due_at)
                .limit(_NOTIFICATIONS_LIMIT)
            )
        ).scalars()
    )
    if not upcoming:
        return NextDueOut()
    deceased = set(
        (
            await session.execute(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == family_id, FamilyMember.is_deceased.is_(True)
                )
            )
        ).scalars()
    )
    reminders = await _surfacing_reminders(
        session,
        family_id,
        [n for n in upcoming if n.kind == "reminder"],
        deceased=deceased,
        today=_today(),
        now=now,
    )
    alerts = await _surfacing_supply_alerts(
        session,
        family_id,
        [n for n in upcoming if n.kind in SUPPLY_ALERT_KINDS],
        deceased=deceased,
        account_tz=current.user.timezone,
        now=now,
    )
    live = [n for n, _ in reminders] + [n for n, _ in alerts]
    # SQLite hands timestamptz back naive.
    shows_at = (
        max(at if at.tzinfo else at.replace(tzinfo=datetime.UTC) for at in times)
        for n in live
        if (times := [at for at in (n.due_at, n.snoozed_until) if at is not None])
    )
    return NextDueOut(next_due_at=min(shows_at, default=None))


@router.post("/notifications/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notification_read(
    family_id: uuid.UUID,
    notification_id: uuid.UUID,
    # Deliberate exception to the "writes need member role" convention: Notification
    # rows are family-shared (a single read_at; any member's ack already hides the row
    # for everyone), and a read-only viewer must be able to acknowledge their own bell.
    # No health data is touched.
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> None:
    n = await session.get(Notification, notification_id)
    if n is None or n.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "notification not found")
    # User-scoped rows (kind=support) aren't shared bell state — only the owner acks them.
    if n.user_id is not None and n.user_id != current.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "notification not found")
    if n.read_at is None:
        n.read_at = datetime.datetime.now(tz=datetime.UTC)


@router.post("/notifications/{notification_id}/snooze", status_code=status.HTTP_204_NO_CONTENT)
async def snooze_notification(
    family_id: uuid.UUID,
    notification_id: uuid.UUID,
    minutes: int = Query(default=60, ge=1, le=10080, description="Hide for this many minutes."),
    # Deliberate exception, same as /read above: viewers may snooze the shared bell.
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Snooze a reminder: hide it from the bell for `minutes`, then it re-surfaces.
    Also clears any read mark so it counts as unread again when it returns."""
    n = await session.get(Notification, notification_id)
    if n is None or n.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "notification not found")
    # User-scoped rows (kind=support) aren't shared bell state — only the owner snoozes them.
    if n.user_id is not None and n.user_id != current.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "notification not found")
    n.snoozed_until = _now() + datetime.timedelta(minutes=minutes)
    n.read_at = None
    await session.commit()
    await publish_change(redis, family_id, "notifications")
