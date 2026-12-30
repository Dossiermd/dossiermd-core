"""Calendar/schedule logic: events, recurrence, and reminder generation.

Encryption goes through the audited crypto boundary (titles/notes/location are
Tier-1). Recurrence advances by a fixed interval; completing a recurring event
spawns the next occurrence (re-encrypting its content under the new row's AAD).
Reminders are generated idempotently once an event enters its reminder window.
"""

from __future__ import annotations

import asyncio
import calendar as _calendar
import contextlib
import datetime
import json
import uuid
from collections.abc import AsyncIterator, Collection
from dataclasses import dataclass, replace
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, status
from sqlalchemy import Date, Row, and_, case, delete, exists, func, literal, or_, select, tuple_
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.measurement import MetricType
from app.models.record import MedicalRecord
from app.models.schedule import (
    CalendarEvent,
    EventStatus,
    EventType,
    Notification,
    RecurrenceUnit,
    ReminderWorkCursor,
)
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.realtime import REMINDERS_RESPELLED
from app.schemas import MINIMUM_ACCOUNT_AGE
from app.security.boundary import family_cipher_scope
from app.security.envelope import SLOT_PRIVATE, FamilyCipher, LockedPrivateEpochError
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import blind_if_strict, is_blinded
from app.services import questionnaire_catalog as qcatalog
from app.services.account_acceptance import is_underage
from app.services.dose_schedule import due_at, local_today
from app.services.hubs.screening import SCREENINGS
from app.services.read_budgets import REMINDER_BATCH_SIZE

# Existing EventCreate/EventUpdate count bound and living-reminder walk guard.
MAX_RECURRENCE_COUNT = 1000


#: What makes an event private besides its own flag: a link to a private source.
_PRIVATE_SOURCES = (
    (MedicalRecord, CalendarEvent.record_id),
    (Supplement, CalendarEvent.supplement_id),
    (TreatmentCycle, CalendarEvent.treatment_cycle_id),
    (Document, CalendarEvent.document_id),
)


def public_event_filters() -> list[ColumnElement[bool]]:
    """Filter private events and links before decryption or a list cap."""
    return [CalendarEvent.exclude_from_processing.is_(False)] + [
        or_(
            key.is_(None),
            select(model.id)
            .where(
                model.id == key,
                model.family_id == CalendarEvent.family_id,
                model.exclude_from_processing.is_(False),
            )
            .exists(),
        )
        for model, key in _PRIVATE_SOURCES
    ]


async def effective_private(session: AsyncSession, event: CalendarEvent) -> bool:
    """The negation of ``public_event_filters`` for one event, which need not be stored yet.
    Its text is sealed under the private key when this is true."""
    if event.exclude_from_processing:
        return True
    for model, key in _PRIVATE_SOURCES:
        source_id = getattr(event, key.key)
        if source_id is not None and not await session.scalar(
            select(model.id).where(
                model.id == source_id,
                model.family_id == event.family_id,
                model.exclude_from_processing.is_(False),
            )
        ):
            return True
    return False


def add_interval(d: datetime.date, n: int, unit: RecurrenceUnit) -> datetime.date | None:
    """Advance and clamp the day, or return None beyond the representable date range."""
    if unit == RecurrenceUnit.day:
        try:
            return d + datetime.timedelta(days=n)
        except OverflowError:
            return None
    if unit == RecurrenceUnit.week:
        try:
            return d + datetime.timedelta(weeks=n)
        except OverflowError:
            return None
    if unit == RecurrenceUnit.month:
        total = d.month - 1 + n
        year = d.year + total // 12
        if not datetime.MINYEAR <= year <= datetime.MAXYEAR:
            return None
        month = total % 12 + 1
        day = min(d.day, _calendar.monthrange(year, month)[1])
        return datetime.date(year, month, day)
    # year
    year = d.year + n
    if not datetime.MINYEAR <= year <= datetime.MAXYEAR:
        return None
    day = min(d.day, _calendar.monthrange(year, d.month)[1])
    return datetime.date(year, d.month, day)


def _parse_weekdays(csv: str | None) -> list[int]:
    if not csv:
        return []
    return sorted({int(x) for x in csv.split(",") if x.strip() != "" and 0 <= int(x) <= 6})


def next_occurrence_date(event: CalendarEvent | Row[Any]) -> datetime.date | None:
    """The next date this recurring event should fall on, or None if the series
    has ended (past ``recurrence_until`` or count exhausted). Honours specific weekdays
    for weekly recurrence; otherwise advances by the plain interval."""
    interval = event.recurrence_interval
    unit = event.recurrence_unit
    if not interval or unit is None:
        return None
    if event.recurrence_count is not None and event.recurrence_count <= 1:
        return None
    cur: datetime.date = event.scheduled_for
    weekdays = _parse_weekdays(event.recurrence_weekdays) if unit == RecurrenceUnit.week else []

    if weekdays:
        cw = cur.weekday()
        later = [d for d in weekdays if d > cw]
        try:
            if later:
                nxt = cur + datetime.timedelta(days=later[0] - cw)
            else:
                # Past this week's selected days → jump <interval> weeks to the first one.
                monday = cur - datetime.timedelta(days=cw)
                nxt = monday + datetime.timedelta(weeks=interval, days=weekdays[0])
        except OverflowError:
            return None
    else:
        nxt = add_interval(cur, interval, unit)

    if nxt is None or (event.recurrence_until and nxt > event.recurrence_until):
        return None
    return nxt


def recurs_from(event: CalendarEvent | Row[Any], day: datetime.date) -> bool:
    """Whether ``day`` is an earlier date of the recurrence that has reached the event's
    ``scheduled_for``. Any count or end date is ignored: the row has already got there."""
    interval, unit = event.recurrence_interval, event.recurrence_unit
    if not interval or unit is None:
        return False
    weekdays = _parse_weekdays(event.recurrence_weekdays) if unit == RecurrenceUnit.week else []
    if weekdays:
        monday = day - datetime.timedelta(days=day.weekday())
        now_monday = event.scheduled_for - datetime.timedelta(days=event.scheduled_for.weekday())
        return day.weekday() in weekdays and (now_monday - monday).days // 7 % interval == 0
    if unit in (RecurrenceUnit.day, RecurrenceUnit.week):
        step = interval * (7 if unit == RecurrenceUnit.week else 1)
        return (event.scheduled_for - day).days % step == 0
    # Months and years clamp to the shorter month at each step, so walk them.
    cur: datetime.date | None = day
    for _ in range(MAX_RECURRENCE_COUNT):
        if cur is None or cur >= event.scheduled_for:
            break
        cur = add_interval(cur, interval, unit)
    return cur == event.scheduled_for


def roll_reminder_forward(event: CalendarEvent, min_next: datetime.date) -> bool:
    """Advance a recurring reminder's single row forward (in place — no spawned
    occurrence rows) until ``scheduled_for >= min_next`` or the series ends. Resets
    ``reminder_generated`` each time the date moves so a fresh notification can fire for
    the new occurrence. Returns True if it moved. This is the "living schedule" model for
    **self-logging** reminders (supplement doses, measurement readings): they are never
    "consumed" by logging the thing they nudge — their per-day doneness is computed from
    the logged data instead (see ``advance_due_reminders`` + the per-type satisfied-day
    helpers). Distinct from the spawn-the-next-occurrence model that one-off recurring
    events (appointments/tests) still use via ``resolve_event``."""
    moved = False
    guard = 0
    while event.scheduled_for < min_next and guard < MAX_RECURRENCE_COUNT:
        nxt = next_occurrence_date(event)
        if nxt is None:
            break
        event.scheduled_for = nxt
        if event.recurrence_count is not None:
            event.recurrence_count -= 1
        event.reminder_generated = False
        moved = True
        guard += 1
    return moved


def _known_zone(tz: str | None) -> bool:
    """Whether tzdata knows ``tz``. A zone it has since dropped degrades that event to the
    legacy day-granular path rather than raising in the tick."""
    if not tz:
        return False
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def event_local_day(tz: str | None, today: datetime.date, now: datetime.datetime) -> datetime.date:
    """The "today" a reminder event lives by: its zone's date at ``now`` when it carries a
    known timezone (a timed schedule), else the caller's UTC ``today`` (legacy events)."""
    return local_today(tz, now) if _known_zone(tz) else today


def reminder_due(
    event: CalendarEvent, fallback_zone: str | None
) -> tuple[datetime.datetime | None, datetime.date | None]:
    """When ``event``'s reminder is due, as an instant and its civil day: its clock time on the
    day itself, else local midnight (an untimed reminder, or one given days before). Read in the
    event's own zone, else ``fallback_zone``, else UTC. A malformed stored time counts as none.
    A date at the very edge of the calendar, whose instant no clock can hold, is never due."""
    zone = event.timezone or fallback_zone
    clock = event.scheduled_time if event.reminder_days_before == 0 else None
    try:
        day = event.scheduled_for - datetime.timedelta(days=event.reminder_days_before)
        try:
            return due_at(day, clock or "00:00", zone), day
        except ValueError:
            return due_at(day, "00:00", zone), day
    except OverflowError:
        return None, None


def _due_instant(event: CalendarEvent, zone: str | None) -> datetime.datetime | None:
    """When a reminder for ``event`` becomes visible: its slot's wall-clock time in its zone,
    for a same-day timed reminder; None (visible from its day) otherwise."""
    if zone is None or not event.scheduled_time or event.reminder_days_before != 0:
        return None
    return reminder_due(event, zone)[0]


#: How long after its time a timed dose reminder still shows once its day has ended. A phone may
#: only wake up to an hour late, so a 23:59 dose is often first read the next day. TWIN: Android
#: notify/DoseAlarms.kt ``DOSE_LATE_MS``.
DOSE_LATE_GRACE = datetime.timedelta(hours=2)


def is_late_dose(note: Notification, now: datetime.datetime) -> bool:
    """Whether a timed dose reminder may still show although its day has ended. A snooze counts
    from when it ends, so a snoozed dose always comes back."""
    if note.due_at is None:
        return False
    # SQLite hands timestamptz back naive.
    since = [
        at if at.tzinfo else at.replace(tzinfo=datetime.UTC)
        for at in (note.due_at, note.snoozed_until)
        if at is not None
    ]
    return now - max(since) < DOSE_LATE_GRACE


def reminder_local_day_sql(
    zone_column: Any, today: datetime.date, now: datetime.datetime
) -> ColumnElement[datetime.date]:
    """SQL for each event's own "today" (``event_local_day``) WITHOUT a database timezone call or
    a DISTINCT scan of stored zones: every pinned IANA zone's local date at ``now``
    is computed here, grouped by date (at most three groups at one instant) and emitted as a
    bounded CASE. NULL zones use ``today`` (legacy UTC day); a stored name outside the pinned
    set over-approximates with ``today + 1`` so it is never missed (the exact Python check
    on the selected row still decides)."""
    from app.localization import _iana_timezones

    groups: dict[datetime.date, list[str]] = {}
    for name in sorted(_iana_timezones()):
        if _known_zone(name):
            groups.setdefault(local_today(name, now), []).append(name)
    return case(
        (zone_column.is_(None), literal(today, Date())),
        *((zone_column.in_(names), literal(day, Date())) for day, names in sorted(groups.items())),
        else_=literal(today + datetime.timedelta(days=1), Date()),
    )


def _overdue_roll_predicate(today: datetime.date, now: datetime.datetime) -> ColumnElement[bool]:
    """A recurring reminder whose date is behind its own "today". Cheap portable bounds;
    ``next_occurrence_date`` makes the exact until-date check (month clamping, weekday
    selection) on the selected rows before rolling."""
    return and_(
        CalendarEvent.scheduled_for < reminder_local_day_sql(CalendarEvent.timezone, today, now),
        CalendarEvent.recurrence_unit.isnot(None),
        or_(CalendarEvent.recurrence_count.is_(None), CalendarEvent.recurrence_count > 1),
        or_(
            CalendarEvent.recurrence_until.is_(None),
            CalendarEvent.scheduled_for < CalendarEvent.recurrence_until,
        ),
    )


def _living_member_sql() -> ColumnElement[bool]:
    """Privacy of grief, in SQL before LIMIT/locks: no reminder work for a deceased person.
    The row is skipped, not consumed, so un-marking deceased restores it on the next pass."""
    return ~exists().where(
        FamilyMember.id == CalendarEvent.member_id, FamilyMember.is_deceased.is_(True)
    )


async def advance_due_reminders(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    *,
    now: datetime.datetime | None = None,
) -> bool:
    """Roll overdue recurring self-logging reminders forward — ONE bounded batch.
    Kept for its callers; the worker calls ``process_reminder_batch`` directly. Returns True
    if any row moved (so the caller can publish a realtime ``events`` change)."""
    batch = await process_reminder_batch(
        session,
        family_id,
        today,
        Principal.worker("reminders"),
        now=now or datetime.datetime.now(tz=datetime.UTC),
        phase="roll",
    )
    return batch.advanced


#: Age window for the record-handover nudge: from the birthday a managed person may hold
#: their own login (the account minimum age) their family is nudged once to give them one.
#: Earlier, every handover the nudge offers is refused. The claim flow
#: (Invitation.member_id -> accepting an invitation) keeps their whole history.
TEEN_HANDOVER_MIN_AGE = MINIMUM_ACCOUNT_AGE
TEEN_HANDOVER_MAX_AGE = MINIMUM_ACCOUNT_AGE + 2  # exclusive


def is_stale_handover_nudge(member: FamilyMember, due_on: datetime.date) -> bool:
    """A nudge dated before the person reached the account age (the old 16–17 window)
    offered a handover that is refused — never shown, never counted as already sent."""
    return is_underage(member, due_on)


async def generate_teen_handover_nudges(
    session: AsyncSession, family_id: uuid.UUID, today: datetime.date, principal: Principal
) -> list[Notification]:
    """Create one ``teen_handover`` notification per managed person who has reached the
    account age (no login, ``TEEN_HANDOVER_MIN_AGE`` ≤ age < ``TEEN_HANDOVER_MAX_AGE``, not
    deceased). Deduped forever on any current-era row of that kind for the member — the
    nudge is a one-time product moment, not a recurring nag. Stale rows (dated before the
    person was of age) are deleted. The notification stores no text; clients compose the
    copy."""
    members = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.user_id.is_(None),
                    FamilyMember.is_deceased.is_(False),
                )
            )
        ).scalars()
    )

    if not members:
        return []
    by_id = {m.id: m for m in members}
    existing = (
        await session.execute(
            select(Notification.id, Notification.member_id, Notification.due_on).where(
                Notification.family_id == family_id,
                Notification.kind == "teen_handover",
                Notification.member_id.in_(list(by_id)),
            )
        )
    ).all()
    # A nudge from before the person was of age offered a handover that is refused. The read
    # path hides it, so delete it rather than leave it unread forever (the digest counts it).
    stale = {nid for nid, mid, due_on in existing if is_stale_handover_nudge(by_id[mid], due_on)}
    if stale:
        await session.execute(delete(Notification).where(Notification.id.in_(stale)))
    already = {mid for nid, mid, _ in existing if nid not in stale}

    # Judged on the day BEFORE ``today`` (a UTC date): the person is then of age in every
    # timezone, so an inviter behind UTC acting on the fresh nudge is never refused — the
    # invite and the claim judge the birthday on the actor's own calendar day.
    of_age_everywhere = today - datetime.timedelta(days=1)

    def age_of(m: FamilyMember) -> int | None:
        day = of_age_everywhere
        if m.birth_date:
            years = day.year - m.birth_date.year
            if (day.month, day.day) < (m.birth_date.month, m.birth_date.day):
                years -= 1
            return years
        if m.birth_year:
            return day.year - m.birth_year
        return None

    teens = [
        m
        for m in members
        if (a := age_of(m)) is not None
        and TEEN_HANDOVER_MIN_AGE <= a < TEEN_HANDOVER_MAX_AGE
        # Both stored fields must allow it, exactly as the claim will judge it.
        and not is_underage(m, of_age_everywhere)
    ]
    created: list[Notification] = []
    for m in teens:
        if m.id in already:
            continue
        n = Notification(family_id=family_id, kind="teen_handover", member_id=m.id, due_on=today)
        session.add(n)
        created.append(n)
    if created:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.reminder_create,
            family_id=family_id,
            reason=f"{len(created)} teen-handover nudges",
        )
    return created


async def silence_member_reminders(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> int:
    """Cancel a member's scheduled recurring reminders (measurement / supplement /
    sleep / cycle nudges, custom ones). Called when a member is marked deceased —
    the supplement-deactivate pattern: reminders stop (calendar + notifications),
    while history and one-off appointments stay untouched. Returns how many
    events were cancelled."""
    events = list(
        (
            await session.execute(
                select(CalendarEvent).where(
                    CalendarEvent.family_id == family_id,
                    CalendarEvent.member_id == member_id,
                    reminder_event_sql(),
                    CalendarEvent.status == EventStatus.scheduled,
                    CalendarEvent.recurrence_interval.isnot(None),
                )
            )
        ).scalars()
    )
    for ev in events:
        ev.status = EventStatus.cancelled
    return len(events)


#: Event types that are "self-logging" recurring nudges (decoupled, living-schedule
#: model) — kept in one place so the cron, lazy gen, and ``_resolve`` agree. Each has a
#: per-domain ``satisfied_*_days`` helper that decides when a day's nudge is "done".
SELF_LOG_REMINDER_TYPES: tuple[EventType, ...] = (
    EventType.measurement,
    EventType.supplement,
    EventType.sleep,
    EventType.cycle,
    EventType.assessment,
    EventType.checkin,
    EventType.journal,
)


def is_reminder_event(event: CalendarEvent) -> bool:
    """A reminder rather than an appointment: a self-logging type, or an ``other`` event the
    person made as a custom reminder. When it repeats it is a living schedule."""
    return event.event_type in SELF_LOG_REMINDER_TYPES or event.is_reminder


def reminder_event_sql() -> ColumnElement[bool]:
    """``is_reminder_event`` in SQL."""
    return or_(
        CalendarEvent.event_type.in_(SELF_LOG_REMINDER_TYPES), CalendarEvent.is_reminder.is_(True)
    )


def off_reminder_sql() -> ColumnElement[bool]:
    """A reminder that is turned off: no plan for its day. An appointment stays one, since only
    its notice is off."""
    return and_(
        CalendarEvent.schedule_active.is_(False),
        CalendarEvent.status == EventStatus.scheduled,
        reminder_event_sql(),
    )


def lapsing_reminder_sql() -> ColumnElement[bool]:
    """Reminders whose unanswered day is over once it passes. A one-off custom reminder has no
    next day to move to, so it stays open until someone answers it."""
    return or_(
        CalendarEvent.event_type.in_(SELF_LOG_REMINDER_TYPES),
        and_(CalendarEvent.is_reminder.is_(True), CalendarEvent.recurrence_interval.isnot(None)),
    )


@dataclass
class EventContent:
    title: str
    notes: str | None
    location: str | None
    # For event_type=screening: which screening (hubs/screening.py), chosen by the person. It names
    # what is being checked, so it is sealed with the title and never a column.
    screening_key: str | None = None


async def canonical_event_content(
    session: AsyncSession, cipher: FamilyCipher, event: CalendarEvent, content: EventContent
) -> EventContent:
    """A linked reminder's title always comes from its current, family-scoped regimen."""
    if event.supplement_id is None:
        return content
    from app.services.supplement import decrypt_payload, reminder_title

    supp = (
        await session.execute(
            select(Supplement)
            .where(Supplement.id == event.supplement_id, Supplement.family_id == event.family_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    name = (
        ""
        if supp.exclude_from_processing
        else decrypt_payload(cipher, supp).get("name", "Supplement")
    )
    return replace(content, title=reminder_title(supp, name))


async def validate_record_link(
    session: AsyncSession,
    family_id: uuid.UUID,
    record_id: uuid.UUID | None,
    *,
    exclude_private: bool = False,
) -> None:
    if record_id is None:
        return
    query = select(MedicalRecord.id).where(
        MedicalRecord.id == record_id, MedicalRecord.family_id == family_id
    )
    if exclude_private:
        query = query.where(MedicalRecord.exclude_from_processing.is_(False))
    if await session.scalar(query) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "record not found")


async def create_event(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    event_type: EventType,
    scheduled_for: datetime.date,
    scheduled_time: str | None,
    timezone: str | None = None,
    content: EventContent,
    recurrence_interval: int | None,
    recurrence_unit: RecurrenceUnit | None,
    reminder_days_before: int,
    record_id: uuid.UUID | None,
    metric_type: MetricType | None = None,
    custom_metric: str | None = None,
    supplement_id: uuid.UUID | None = None,
    questionnaire_key: str | None = None,
    recurrence_weekdays: str | None = None,
    recurrence_until: datetime.date | None = None,
    recurrence_count: int | None = None,
    is_reminder: bool = False,
    remind: bool = True,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> CalendarEvent:
    """``cipher``: the family's open cipher when the caller holds one for its unit of work
    (Inbox filing), else one is opened here."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await validate_record_link(session, family_id, record_id)
    raw_cm = custom_metric if metric_type == MetricType.other else None
    if raw_cm:
        raw_cm = await reminder_series_name(session, family_id, member_id, raw_cm, principal)
    raw_qk = questionnaire_key if event_type == EventType.assessment else None
    sched_active = True
    if event_type == EventType.assessment and raw_qk is not None:
        q_item = qcatalog.get(raw_qk)
        sched_active = bool(q_item is not None and q_item.available_for_new)
    event = CalendarEvent(
        family_id=family_id,
        member_id=member_id,
        record_id=record_id,
        event_type=event_type,
        is_reminder=is_reminder and event_type == EventType.other,
        scheduled_for=scheduled_for,
        scheduled_time=scheduled_time,
        timezone=timezone,
        status=EventStatus.scheduled,
        recurrence_interval=recurrence_interval,
        recurrence_unit=recurrence_unit,
        recurrence_weekdays=recurrence_weekdays if recurrence_interval else None,
        recurrence_until=recurrence_until if recurrence_interval else None,
        recurrence_count=recurrence_count if recurrence_interval else None,
        reminder_days_before=reminder_days_before,
        metric_type=metric_type,
        custom_metric=raw_cm,
        supplement_id=supplement_id,
        questionnaire_key=raw_qk,
        schedule_active=sched_active and remind,
        title_ciphertext=b"",
        # Set up front (the AAD binds to it): the row is added only once its keys are blinded
        # and its text sealed, so a self-keyed family's first INSERT carries no plaintext.
        id=uuid.uuid4(),
    )
    async with family_cipher_scope(
        session, family_id, principal, reason="create event", cipher=cipher
    ) as cipher:
        if cipher.strict_versioned:
            if raw_cm is not None:
                event.custom_metric = blind_if_strict(cipher, "custom_metric", raw_cm)
            if raw_qk is not None:
                event.questionnaire_key = blind_if_strict(cipher, "questionnaire_key", raw_qk)
        content = await canonical_event_content(session, cipher, event, content)
        _encrypt_into(
            cipher,
            event,
            content,
            private=await effective_private(session, event),
            raw_custom_metric=raw_cm,
            raw_questionnaire_key=raw_qk,
        )
        session.add(event)
        await session.flush()
        if cipher.strict_versioned:
            if raw_cm is not None:
                set_committed_value(event, "custom_metric", raw_cm)
            if raw_qk is not None:
                set_committed_value(event, "questionnaire_key", raw_qk)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.event_create,
        family_id=family_id,
        resource=str(event.id),
    )
    return event


TNO_EVENT_META_PREFIX = "\x00tno:"


def _encrypt_into(
    cipher: FamilyCipher,
    event: CalendarEvent,
    content: EventContent,
    *,
    private: bool,
    raw_custom_metric: str | None = None,
    raw_questionnaire_key: str | None = None,
) -> None:
    """``private`` is the event's ``effective_private``, never its own flag alone."""
    cipher.assert_usable(for_write=True)
    if cipher.family_id != str(event.family_id):
        raise PermissionError("cipher belongs to another family")
    title_payload = content.title
    # An edit passes no names: decrypt_event left them readable on the event. Without them the
    # row would keep an index token that nothing can name.
    if raw_custom_metric is None and not is_blinded(event.custom_metric):
        raw_custom_metric = event.custom_metric
    if raw_questionnaire_key is None and not is_blinded(event.questionnaire_key):
        raw_questionnaire_key = event.questionnaire_key
    # Only a screening event is one: a change of type drops the choice.
    is_screening = event.event_type == EventType.screening and content.screening_key in SCREENINGS
    screening_key = content.screening_key if is_screening else None
    if screening_key or (cipher.strict_versioned and (raw_custom_metric or raw_questionnaire_key)):
        title_payload = TNO_EVENT_META_PREFIX + json.dumps(
            {
                "t": content.title,
                "cm": raw_custom_metric,
                "qk": raw_questionnaire_key,
                "sk": screening_key,
            }
        )
    event.title_ciphertext = cipher.encrypt_str(
        title_payload, context=event.aad_context("title_ciphertext"), private=private
    )
    event.notes_ciphertext = (
        cipher.encrypt_str(
            content.notes, context=event.aad_context("notes_ciphertext"), private=private
        )
        if content.notes
        else None
    )
    event.location_ciphertext = (
        cipher.encrypt_str(
            content.location, context=event.aad_context("location_ciphertext"), private=private
        )
        if content.location
        else None
    )


async def reminder_series_name(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    name: str,
    principal: Principal,
    *,
    editing: bool = False,
) -> str:
    """The series name to store on a reminder. The bell matches it to readings whatever the case,
    but on a ``tno_v3`` family it only has their indexes, one per spelling, so there the reminder
    takes the spelling its readings already have, and a new one also that of other reminders. An
    edit may correct a spelling that only reminders have."""
    from app.services.measurement import custom_metric_names, stored_spelling

    names = await custom_metric_names(
        session, family_id, member_id, principal, reminders=not editing
    )
    return stored_spelling(names, name)


async def open_series_reminders(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_ids: Collection[uuid.UUID],
) -> list[tuple[CalendarEvent, EventContent, str]]:
    """These people's open reminders for a custom series, with the name of the series. Private ones
    are left out: an ordinary request doesn't carry the key that opens them."""
    events = list(
        await session.scalars(
            select(CalendarEvent)
            .where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.member_id.in_(member_ids),
                CalendarEvent.metric_type == MetricType.other,
                CalendarEvent.custom_metric.is_not(None),
                CalendarEvent.status == EventStatus.scheduled,
                *public_event_filters(),
                # One whose source is public again can still be sealed as private.
                func.substr(CalendarEvent.title_ciphertext, 2, 1) != bytes([SLOT_PRIVATE]),
            )
            # The caller may seal them again: as ``lock_event``, from the row as it stands now.
            .order_by(CalendarEvent.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )

    def _read() -> list[tuple[CalendarEvent, EventContent, str]]:
        found = []
        for event in events:
            with contextlib.suppress(InvalidTag, ValueError, KeyError):
                content = decrypt_event(cipher, event)
                if event.custom_metric and not is_blinded(event.custom_metric):
                    found.append((event, content, event.custom_metric))
        return found

    return await asyncio.to_thread(_read)


async def reseal_record_events(
    session: AsyncSession, cipher: FamilyCipher, record: MedicalRecord
) -> None:
    """Move the events of a record that became public to the key they are now read with."""
    for event in await session.scalars(
        select(CalendarEvent).where(
            CalendarEvent.family_id == record.family_id, CalendarEvent.record_id == record.id
        )
    ):
        private = await effective_private(session, event)
        # Text under a private key lost in a recovery stays as it is.
        with contextlib.suppress(LockedPrivateEpochError):
            _encrypt_into(cipher, event, decrypt_event(cipher, event), private=private)


async def respell_reminder(
    session: AsyncSession,
    cipher: FamilyCipher,
    event: CalendarEvent,
    content: EventContent,
    name: str,
) -> None:
    """Give a public reminder of a ``tno_v3`` family another spelling of its series name."""
    event.custom_metric = blind_if_strict(cipher, "custom_metric", name)
    _encrypt_into(cipher, event, content, private=False, raw_custom_metric=name)
    await session.flush()
    set_committed_value(event, "custom_metric", name)
    session.info[REMINDERS_RESPELLED] = True


def decrypt_event(cipher: FamilyCipher, event: CalendarEvent) -> EventContent:
    raw_title = cipher.decrypt_str(
        event.title_ciphertext, context=event.aad_context("title_ciphertext")
    )
    screening_key = None
    if raw_title.startswith(TNO_EVENT_META_PREFIX):
        meta = json.loads(raw_title[len(TNO_EVENT_META_PREFIX) :])
        title = str(meta.get("t", ""))
        screening_key = meta.get("sk")
        if meta.get("cm") is not None:
            set_committed_value(event, "custom_metric", str(meta["cm"]))
        if meta.get("qk") is not None:
            set_committed_value(event, "questionnaire_key", str(meta["qk"]))
    else:
        title = raw_title
        if (
            cipher.strict_versioned
            and event.questionnaire_key
            and event.questionnaire_key.startswith("h1:")
        ):
            for k in qcatalog.CATALOG:
                if blind_if_strict(cipher, "questionnaire_key", k) == event.questionnaire_key:
                    set_committed_value(event, "questionnaire_key", k)
                    break
    return EventContent(
        title=title,
        notes=cipher.decrypt_str(
            event.notes_ciphertext, context=event.aad_context("notes_ciphertext")
        )
        if event.notes_ciphertext
        else None,
        location=cipher.decrypt_str(
            event.location_ciphertext, context=event.aad_context("location_ciphertext")
        )
        if event.location_ciphertext
        else None,
        screening_key=screening_key,
    )


async def has_reminder_notifications(session: AsyncSession, event: CalendarEvent) -> bool:
    """Whether changing this event can affect an existing reminder."""
    return (
        await session.scalar(
            select(Notification.id)
            .where(
                Notification.family_id == event.family_id,
                Notification.event_id == event.id,
                Notification.kind == "reminder",
            )
            .limit(1)
        )
    ) is not None


async def has_self_log_reminder_notifications(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    event_type: EventType,
    days: set[datetime.date],
    *,
    questionnaire_key: str | None = None,
) -> bool:
    """Match the bell's satisfaction keys: person/day, plus questionnaire for assessments.

    Use the notification's due_on, not the living event's rolled-forward date. Hidden
    reminders may cause a spare refresh; there is no need to load/decrypt the bell here.
    """
    stmt = (
        select(Notification.id)
        .join(CalendarEvent, CalendarEvent.id == Notification.event_id)
        .where(
            Notification.family_id == family_id,
            Notification.kind == "reminder",
            Notification.due_on.in_(days),
            CalendarEvent.family_id == family_id,
            CalendarEvent.member_id == member_id,
            CalendarEvent.event_type == event_type,
        )
        .limit(1)
    )
    if event_type == EventType.assessment:
        if questionnaire_key is None:
            stmt = stmt.where(CalendarEvent.questionnaire_key.is_(None))
        else:
            from app.security.tno_metadata import index_lookup_values

            keys = await index_lookup_values(
                session, family_id, "questionnaire_key", questionnaire_key
            )
            stmt = stmt.where(CalendarEvent.questionnaire_key.in_(keys))
    return await session.scalar(stmt) is not None


async def update_reminder_timing(
    session: AsyncSession,
    event: CalendarEvent,
    *,
    scheduled_for: datetime.date,
    scheduled_time: str | None,
    timezone: str | None,
    reminder_days_before: int,
    remind: bool | None = None,
    status: EventStatus | None = None,
) -> bool:
    """Change timing, or turn the reminder on or off (``remind``), under the caller's
    family → event locks; retire obsolete reminders.

    Returns whether reminders were deleted or visibility changed, for publication after
    commit. Reopening reuses unchanged reminders; moved reminders are retired first.
    """
    schedule_active = event.schedule_active if remind is None else remind
    timing = (scheduled_for, scheduled_time, timezone, reminder_days_before, schedule_active)
    timing_changed = timing != (
        event.scheduled_for,
        event.scheduled_time,
        event.timezone,
        event.reminder_days_before,
        event.schedule_active,
    )
    next_status = status if status is not None else event.status
    if not timing_changed and next_status == event.status:
        return False
    was_scheduled = event.status == EventStatus.scheduled
    will_be_scheduled = next_status == EventStatus.scheduled
    notifications_changed = False
    if timing_changed and (was_scheduled or will_be_scheduled):
        result = await session.execute(
            delete(Notification).where(
                Notification.family_id == event.family_id,
                Notification.event_id == event.id,
                Notification.kind == "reminder",
            )
        )
        notifications_changed = cast(CursorResult[Any], result).rowcount > 0
        event.reminder_generated = False
    elif was_scheduled != will_be_scheduled:
        notifications_changed = await has_reminder_notifications(session, event)
        if will_be_scheduled and not notifications_changed:
            event.reminder_generated = False
    (
        event.scheduled_for,
        event.scheduled_time,
        event.timezone,
        event.reminder_days_before,
        event.schedule_active,
    ) = timing
    event.status = next_status
    return notifications_changed


async def lock_event(session: AsyncSession, event_id: uuid.UUID) -> CalendarEvent | None:
    """The event row under ``SELECT … FOR UPDATE``, as it stands once the lock is held
    (None if it has been deleted meanwhile).

    ``populate_existing`` is what makes the lock mean anything: the caller has normally
    loaded the row already (its 404 check), and without it the ORM hands back that copy
    UNCHANGED — the lock is taken, but the decision is made on the state read before the
    wait, so a resolve that landed in between is invisible and gets repeated."""
    return (
        await session.execute(
            select(CalendarEvent)
            .where(CalendarEvent.id == event_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def _next_occurrence(event: CalendarEvent, next_date: datetime.date) -> CalendarEvent:
    """Build a fresh occurrence from the series metadata; content gets its new AAD below."""
    return CalendarEvent(
        family_id=event.family_id,
        member_id=event.member_id,
        record_id=event.record_id,
        supplement_id=event.supplement_id,
        document_id=event.document_id,
        treatment_cycle_id=event.treatment_cycle_id,
        exclude_from_processing=event.exclude_from_processing,
        event_type=event.event_type,
        is_reminder=event.is_reminder,
        scheduled_for=next_date,
        scheduled_time=event.scheduled_time,
        timezone=event.timezone,
        status=EventStatus.scheduled,
        recurrence_interval=event.recurrence_interval,
        recurrence_unit=event.recurrence_unit,
        recurrence_weekdays=event.recurrence_weekdays,
        recurrence_until=event.recurrence_until,
        recurrence_count=(
            event.recurrence_count - 1 if event.recurrence_count is not None else None
        ),
        reminder_days_before=event.reminder_days_before,
        metric_type=event.metric_type,
        custom_metric=event.custom_metric,
        questionnaire_key=event.questionnaire_key,
        schedule_active=event.schedule_active,
        external_uid_hash=event.external_uid_hash,
        title_ciphertext=b"",
    )


async def resolve_event(
    session: AsyncSession,
    event: CalendarEvent,
    principal: Principal,
    *,
    status: EventStatus,
    today: datetime.date,
    cipher: FamilyCipher | None = None,
    ends_series: bool = False,
) -> CalendarEvent | None:
    """Resolve a scheduled event (attended/completed, cancelled, or missed). If it
    recurs, the next occurrence is created and returned regardless of outcome — a
    cancelled or missed occurrence still rolls the series forward. ``cipher`` is the
    caller's open family cipher, reused for the next occurrence. ``ends_series``: this was
    the last one."""
    await acquire_family_crypto_lock(session, event.family_id, blocking=True)
    # Lock the row so concurrent resolves (a double-tap, or offline-replay + a manual tap)
    # serialize, and record whether THIS call is the first resolution. The next occurrence is
    # then spawned exactly once — never twice for two racing requests, and not again when an
    # outcome is later corrected (missed → attended), which previously forked the series.
    locked = await lock_event(session, event.id)
    if locked is None:
        return None
    event = locked
    first_resolution = event.status == EventStatus.scheduled

    if event.status != status:
        event.status = status
        # ``completed_on`` is the attended date; cancel/miss leave it null. A repeat of the same
        # outcome keeps it: a row still on screen the next day must not move the date.
        event.completed_on = today if status == EventStatus.completed else None

    next_event: CalendarEvent | None = None
    # The series rolls forward unless an end condition is hit: count exhausted
    # (this was the last) or the next date would fall past recurrence_until.
    next_date = next_occurrence_date(event) if first_resolution and not ends_series else None
    if next_date is not None:
        next_event = _next_occurrence(event, next_date)
    if next_event is not None and event.treatment_cycle_id is not None:
        # Sync's remaining count excludes resolved dates, so rolling must skip them too.
        from app.services.treatment import next_unresolved_infusion

        cycle = await session.get(TreatmentCycle, event.treatment_cycle_id)
        if cycle is not None:
            upcoming = await next_unresolved_infusion(
                session, cycle, next_event.scheduled_for, candidate=next_event
            )
            if upcoming is None:
                next_event = None
            else:
                next_event.scheduled_for = upcoming.on
                next_event.recurrence_count = upcoming.remaining
                next_event.recurrence_until = upcoming.until
    if next_event is not None:
        session.add(next_event)
        await session.flush()
    if next_event is not None or event.supplement_id is not None:
        # The next occurrence copies the flag and every link, so one answer serves both rows.
        private = await effective_private(session, event)
        # Canonicalize linked reminders even when a legacy title is being carried forward.
        async with family_cipher_scope(
            session, event.family_id, principal, reason="schedule next occurrence", cipher=cipher
        ) as cipher:
            content = await canonical_event_content(
                session, cipher, event, decrypt_event(cipher, event)
            )
            rcm = event.custom_metric if not is_blinded(event.custom_metric) else None
            rqk = event.questionnaire_key if not is_blinded(event.questionnaire_key) else None
            if event.supplement_id is not None:
                _encrypt_into(
                    cipher,
                    event,
                    content,
                    private=private,
                    raw_custom_metric=rcm,
                    raw_questionnaire_key=rqk,
                )
            if next_event is not None:
                _encrypt_into(
                    cipher,
                    next_event,
                    content,
                    private=private,
                    raw_custom_metric=rcm,
                    raw_questionnaire_key=rqk,
                )
                if cipher.strict_versioned:
                    if rcm is not None:
                        set_committed_value(next_event, "custom_metric", rcm)
                    if rqk is not None:
                        set_committed_value(next_event, "questionnaire_key", rqk)

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.event_update,
        family_id=event.family_id,
        resource=str(event.id),
        reason=status.value,
    )
    return next_event


#: How far ahead (days) the reminder-window SQL scan looks by default. Events further out
#: are only loaded when their own ``reminder_days_before`` exceeds this (rare; capped at
#: 365 by the schema) — so the every-few-minutes scan never loads and row-locks every
#: future event with ``reminder_generated=False``.
REMINDER_SCAN_HORIZON_DAYS = 60


def _reminder_window_sql(today: datetime.date):
    """SQL predicate: this scheduled event *could* be inside its reminder window. A
    portable over-approximation of ``scheduled_for - reminder_days_before <= today``
    (date−integer arithmetic isn't portable across PG/SQLite); the exact per-row check
    in Python still decides."""
    return or_(
        CalendarEvent.scheduled_for <= today + datetime.timedelta(days=REMINDER_SCAN_HORIZON_DAYS),
        CalendarEvent.reminder_days_before > REMINDER_SCAN_HORIZON_DAYS,
    )


def questionnaire_dormant(key: str | None) -> bool:
    """Whether a reminder's questionnaire can't be taken now. A sealed name says nothing until
    ``decrypt_event`` has restored it."""
    if key is None or is_blinded(key):
        return False
    questionnaire = qcatalog.get(key)
    return questionnaire is None or not questionnaire.available_for_new


def _assessment_reminder_available_sql() -> ColumnElement[bool]:
    """Exclude dormant keyed assessment reminders before loading/locking, using the live catalog."""
    available_keys = [key for key, q in qcatalog.CATALOG.items() if q.available_for_new]
    return and_(
        CalendarEvent.schedule_active.is_(True),
        or_(
            CalendarEvent.event_type != EventType.assessment,
            CalendarEvent.questionnaire_key.is_(None),
            CalendarEvent.questionnaire_key.like("h1:%"),
            CalendarEvent.questionnaire_key.in_(available_keys),
        ),
    )


def _stale_reminder_sql(today: datetime.date, ack_cutoff: datetime.datetime) -> tuple:
    """Conditions (over a Notification ⋈ CalendarEvent join) matching reminder rows the
    read path can never surface again: a self-log reminder for a past day (suppressed as
    ``due_on < today``), any reminder acknowledged more than 24h ago, or a resolved event's
    reminder. Deleting them preserves visibility. Shared by
    ``expire_stale_reminder_notifications`` and the tick's
    instance-wide pre-filter so the two always agree. Unread non-reminder notifications
    (family_history, link_request, …) never match — they must not be auto-deleted. A reminder
    with a timezone is judged by its zone's date, which can trail the UTC one by a day, so it
    gets a one-day grace: a 21:00 Los Angeles dose survives UTC midnight."""
    return (
        Notification.kind == "reminder",
        or_(
            and_(
                lapsing_reminder_sql(),
                or_(
                    and_(CalendarEvent.timezone.is_(None), Notification.due_on < today),
                    and_(
                        CalendarEvent.timezone.isnot(None),
                        Notification.due_on < today - datetime.timedelta(days=1),
                    ),
                ),
            ),
            Notification.read_at < ack_cutoff,
            CalendarEvent.status != EventStatus.scheduled,
        ),
    )


async def expire_stale_reminder_notifications(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    *,
    now: datetime.datetime | None = None,
    batch_size: int = 500,
    max_batches: int = 10,
) -> int:
    """Structural expiry: delete reminder notifications that are already invisible (see
    ``_stale_reminder_sql``) so the table — and the read path's per-day IN-lists — stay
    bounded instead of growing with every rolled-forward daily nudge. Bounded batches so
    a tick never turns into one giant DELETE; leftovers go next tick. Caller holds the
    family crypto lock (taken before event-row locks) through selection/delete and commit,
    so a calendar PATCH cannot reopen an event between the eligibility check and deletion."""
    now_dt = now or datetime.datetime.now(tz=datetime.UTC)
    ack_cutoff = now_dt - datetime.timedelta(hours=24)
    deleted = 0
    for _ in range(max_batches):
        ids = list(
            (
                await session.execute(
                    select(Notification.id)
                    .join(CalendarEvent, Notification.event_id == CalendarEvent.id)
                    .where(
                        Notification.family_id == family_id,
                        *_stale_reminder_sql(today, ack_cutoff),
                    )
                    .limit(batch_size)
                )
            ).scalars()
        )
        if not ids:
            break
        await session.execute(delete(Notification).where(Notification.id.in_(ids)))
        deleted += len(ids)
        if len(ids) < batch_size:
            break
    return deleted


async def families_with_reminder_work(
    session: AsyncSession, today: datetime.date, now: datetime.datetime | None = None
) -> set[uuid.UUID]:
    """Compatibility wrapper over ``iter_reminder_family_batches`` (tests and tools). The
    worker iterates the batches itself and never holds the whole set."""
    out: set[uuid.UUID] = set()
    async for batch in iter_reminder_family_batches(
        session, today=today, now=now or datetime.datetime.now(tz=datetime.UTC)
    ):
        out.update(batch)
    return out


async def families_with_newly_due_reminders(
    session: AsyncSession, since: datetime.datetime, now: datetime.datetime
) -> set[uuid.UUID]:
    """The families holding an unread timed reminder — or a refill alert held for civil hours
    (``supply.alert_due_at``) — that fell due in ``(since, now]``: the tick publishes a
    ``notifications`` change to them, so an open bell shows the 08:00 dose at 08:00 and an
    overnight refill alert at 09:00 rather than at its next poll. Rides
    ``ix_notifications_due_at``."""
    from app.services.supply import SUPPLY_ALERT_KINDS

    rows = await session.execute(
        select(Notification.family_id)
        .where(
            Notification.kind.in_(("reminder", *SUPPLY_ALERT_KINDS)),
            Notification.due_at > since,
            Notification.due_at <= now,
            Notification.read_at.is_(None),
        )
        .distinct()
    )
    return set(rows.scalars())


async def generate_due_reminders(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    principal: Principal,
    *,
    now: datetime.datetime | None = None,
) -> list[Notification]:
    """Create reminders for scheduled events now inside their reminder window — ONE bounded
    batch (see ``process_reminder_batch``). Idempotent: an event gets at most one
    reminder (``reminder_generated``). A timed event is judged by its zone's date at ``now``
    and its same-day reminder carries ``due_at``."""
    created: list[Notification] = []
    await process_reminder_batch(
        session,
        family_id,
        today,
        principal,
        now=now or datetime.datetime.now(tz=datetime.UTC),
        phase="generate",
        created_out=created,
    )
    return created


@dataclass(frozen=True)
class ReminderBatch:
    processed: int
    generated_ids: tuple[uuid.UUID, ...]
    advanced: bool
    may_have_more: bool


#: Metadata the automatic roll/generation reads. Title/notes/location ciphertext never load.
_REMINDER_METADATA = (
    CalendarEvent.id,
    CalendarEvent.family_id,
    CalendarEvent.member_id,
    CalendarEvent.event_type,
    CalendarEvent.is_reminder,
    CalendarEvent.status,
    CalendarEvent.scheduled_for,
    CalendarEvent.scheduled_time,
    CalendarEvent.timezone,
    CalendarEvent.reminder_days_before,
    CalendarEvent.reminder_generated,
    CalendarEvent.questionnaire_key,
    CalendarEvent.schedule_active,
    CalendarEvent.recurrence_interval,
    CalendarEvent.recurrence_unit,
    CalendarEvent.recurrence_weekdays,
    CalendarEvent.recurrence_until,
    CalendarEvent.recurrence_count,
)


def _roll_scope() -> tuple[ColumnElement[bool], ...]:
    return (
        reminder_event_sql(),
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.recurrence_interval.isnot(None),
    )


def _generate_scope(today: datetime.date) -> tuple[ColumnElement[bool], ...]:
    return (
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.reminder_generated.is_(False),
        _assessment_reminder_available_sql(),
        # Date-window pre-filter: far-future events are never loaded or locked. One day
        # further out, since a timed event's local date can lead UTC's.
        _reminder_window_sql(today + datetime.timedelta(days=1)),
    )


async def _lock_cursor(
    session: AsyncSession, family_id: uuid.UUID, phase: str
) -> ReminderWorkCursor:
    cursor = await session.get(ReminderWorkCursor, (family_id, phase), with_for_update=True)
    if cursor is None:
        # Two workers can race to create it: the loser's insert conflicts inside its own
        # savepoint, then it reads (and locks) the winner's row instead of failing the tick.
        try:
            async with session.begin_nested():
                session.add(ReminderWorkCursor(family_id=family_id, phase=phase))
        except IntegrityError:
            pass
        cursor = await session.get(
            ReminderWorkCursor, (family_id, phase), with_for_update=True, populate_existing=True
        )
    if cursor is None:  # pragma: no cover - the family was deleted under us
        raise LookupError("family not found")
    return cursor


async def process_reminder_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    principal: Principal,
    *,
    now: datetime.datetime,
    phase: Literal["roll", "generate"],
    created_out: list[Notification] | None = None,
) -> ReminderBatch:
    """One bounded reminder step for one family.

    Selects at most ``REMINDER_BATCH_SIZE`` matching events in immutable ``id`` order after
    the phase's cursor — metadata columns only, deceased people excluded in SQL, SKIP LOCKED
    — and commits nothing itself: the caller commits event changes, notifications and the
    cursor together. A short batch resets the cursor, so every pass wraps and a row skipped
    while locked (or inserted behind the cursor) is revisited next pass.

    ``generate`` normalises within the batch: a selected self-log recurrence is rolled to
    its own local day BEFORE its window is tested, so a notification is only ever dated for
    the occurrence it is actually about, whatever the roll phase has reached."""
    cursor = await _lock_cursor(session, family_id, phase)
    scope: tuple[ColumnElement[bool], ...]
    if phase == "roll":
        scope = (*_roll_scope(), _overdue_roll_predicate(today, now))
    else:
        scope = _generate_scope(today)
    stmt = (
        select(CalendarEvent)
        .options(load_only(*_REMINDER_METADATA, raiseload=True))
        .where(CalendarEvent.family_id == family_id, _living_member_sql(), *scope)
        .order_by(CalendarEvent.id)
        .limit(REMINDER_BATCH_SIZE)
        .with_for_update(skip_locked=True)
    )
    if cursor.last_event_id is not None:
        stmt = stmt.where(CalendarEvent.id > cursor.last_event_id)
    events = list((await session.execute(stmt)).scalars())
    may_have_more = len(events) == REMINDER_BATCH_SIZE
    cursor.last_event_id = events[-1].id if may_have_more else None
    cursor.updated_at = now

    advanced = False
    created: list[Notification] = []
    for event in events:
        self_log = is_reminder_event(event) and bool(event.recurrence_interval)
        local = event_local_day(event.timezone, today, now)
        if (phase == "roll" or self_log) and roll_reminder_forward(event, local):
            advanced = True
        if phase == "roll" or event.reminder_generated:
            continue
        if not event.schedule_active:
            continue
        if event.event_type == EventType.assessment and questionnaire_dormant(
            event.questionnaire_key
        ):
            continue  # retain the dormant schedule without consuming its reminder
        if self_log and event.scheduled_for < local and next_occurrence_date(event) is not None:
            # The roll's guard stopped short of today while the series continues: never
            # nudge for that stale occurrence; a later batch resumes rolling.
            continue
        zone = event.timezone if _known_zone(event.timezone) else None
        window_start = event.scheduled_for - datetime.timedelta(days=event.reminder_days_before)
        if window_start <= event_local_day(zone, today, now):
            notification = Notification(
                id=uuid.uuid4(),
                family_id=family_id,
                event_id=event.id,
                member_id=event.member_id,
                due_on=event.scheduled_for,
                due_at=_due_instant(event, zone),
            )
            session.add(notification)
            event.reminder_generated = True
            created.append(notification)
    if created:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.reminder_create,
            family_id=family_id,
            reason=f"{len(created)} reminders",
        )
    if created_out is not None:
        created_out.extend(created)
    await session.flush()
    return ReminderBatch(
        processed=len(events),
        generated_ids=tuple(n.id for n in created),
        advanced=advanced,
        may_have_more=may_have_more,
    )


async def iter_reminder_family_batches(
    session: AsyncSession,
    *,
    today: datetime.date,
    now: datetime.datetime,
    batch_size: int = REMINDER_BATCH_SIZE,
) -> AsyncIterator[tuple[uuid.UUID, ...]]:
    """Families with reminder work, in stable ``family_id`` keyset batches (never one whole
    set): an overdue roll candidate, a generation candidate, or stale notifications to
    expire. Until-bounded roll candidates are recurrence TUPLES (no event load) read in pages
    of at most 500 and checked with the roll's own next-date calculation, so an ended
    series never dispatches an idle family; the scan stops at the batch's cutoff."""
    ack_cutoff = now - datetime.timedelta(hours=24)
    roll_bounds = (
        _living_member_sql(),
        *_roll_scope(),
        _overdue_roll_predicate(today, now),
    )
    after: uuid.UUID | None = None
    while True:
        event_after = (CalendarEvent.family_id > after,) if after is not None else ()
        note_after = (Notification.family_id > after,) if after is not None else ()
        union = (
            select(CalendarEvent.family_id.label("family_id"))
            .where(*roll_bounds, CalendarEvent.recurrence_until.is_(None), *event_after)
            .union(
                select(CalendarEvent.family_id.label("family_id")).where(
                    _living_member_sql(), *_generate_scope(today), *event_after
                ),
                select(Notification.family_id.label("family_id"))
                .join(CalendarEvent, Notification.event_id == CalendarEvent.id)
                .where(*_stale_reminder_sql(today, ack_cutoff), *note_after),
            )
            .subquery()
        )
        found = list(
            (
                await session.execute(
                    select(union.c.family_id).order_by(union.c.family_id).limit(batch_size)
                )
            ).scalars()
        )
        upper = found[-1] if len(found) == batch_size else None
        bounded: list[uuid.UUID] = []
        page_after: tuple[uuid.UUID, uuid.UUID] | None = None
        while True:
            page_stmt = select(
                CalendarEvent.family_id,
                CalendarEvent.id,
                CalendarEvent.scheduled_for,
                CalendarEvent.recurrence_interval,
                CalendarEvent.recurrence_unit,
                CalendarEvent.recurrence_weekdays,
                CalendarEvent.recurrence_until,
                CalendarEvent.recurrence_count,
            ).where(*roll_bounds, CalendarEvent.recurrence_until.isnot(None), *event_after)
            if upper is not None:
                page_stmt = page_stmt.where(CalendarEvent.family_id <= upper)
            if page_after is not None:
                page_stmt = page_stmt.where(
                    tuple_(CalendarEvent.family_id, CalendarEvent.id) > tuple_(*page_after)
                )
            page = (
                await session.execute(
                    page_stmt.order_by(CalendarEvent.family_id, CalendarEvent.id).limit(
                        REMINDER_BATCH_SIZE
                    )
                )
            ).all()
            for row in page:
                if next_occurrence_date(row) is not None and (
                    not bounded or bounded[-1] != row.family_id
                ):
                    bounded.append(row.family_id)
            if len(page) < REMINDER_BATCH_SIZE:
                break
            page_after = (page[-1].family_id, page[-1].id)
            if len(bounded) >= batch_size:
                break  # enough families; anything past them waits for the next batch
        if len(bounded) >= batch_size:
            cutoff = bounded[batch_size - 1]
            upper = cutoff if upper is None or cutoff < upper else upper
        merged = sorted(set(found) | set(bounded))
        if upper is not None:
            merged = [fid for fid in merged if fid <= upper]
        batch = tuple(merged[:batch_size])
        if batch:
            yield batch
        if upper is None and len(batch) < batch_size:
            return
        if not batch:
            return
        after = batch[-1]
