"""Treatment cycle writes — the one creation path (API + demo seed + archive import) —
and the infusion-reminder lifecycle.

The regimen name is Tier-1 (see app/models/treatment.py) and must never reach
notification text.

**The reminder anchor maths lives HERE, not in the clients.** It used to be composed
client-side (each of web/Android/iOS building a `POST /events` body), and all three
anchored the series at day 1 of *cycle 1* — so a patient four months into FOLFOX got a
recurring series starting in the past and a calendar full of red OVERDUE treatment days.
The schedule is Tier-0, so the server can compute this without a key; putting it here
gives one definition of when a chemo patient is told to turn up, and lets the link,
the idempotency and the cancel-on-stop rules be enforced rather than hoped for.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification, RecurrenceUnit
from app.models.treatment import TreatmentCycle
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.schedule import (
    MAX_RECURRENCE_COUNT,
    EventContent,
    create_event,
    next_occurrence_date,
    update_reminder_timing,
)

# The reminder's title. Deliberately generic and reused verbatim: the regimen name is
# Tier-1 and must never reach a lock screen. The clients render the real name from the
# decrypted cycle when the user opens the app.
REMINDER_TITLE = "Treatment day"
REMINDER_DAYS_BEFORE = 1

# A treatment is "live" — and therefore worth being reminded about — only while active.
LIVE_STATUSES = frozenset({"active"})


def treatment_payload(regimen: str, notes: str | None) -> dict:
    data: dict = {"regimen": regimen}
    if notes:
        data["notes"] = notes
    return data


async def create_treatment_cycle(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    started_on: datetime.date,
    cycle_length_days: int,
    cycles_planned: int | None,
    status: str,
    regimen: str,
    notes: str | None = None,
    exclude_from_processing: bool | None = None,
    principal: Principal,
) -> TreatmentCycle:
    from app.services.private_egress import creation_private

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    cycle = TreatmentCycle(
        family_id=family_id,
        member_id=member_id,
        started_on=started_on,
        cycle_length_days=cycle_length_days,
        cycles_planned=cycles_planned,
        status=status,
        exclude_from_processing=await creation_private(
            session, family_id=family_id, explicit=exclude_from_processing, member_id=member_id
        ),
        payload_ciphertext=b"",
    )
    session.add(cycle)
    await session.flush()
    data = treatment_payload(regimen, notes)
    async with open_family_cipher(
        session, family_id, principal, reason="create treatment cycle"
    ) as cipher:
        cycle.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data),
            context=cycle.aad_context("payload_ciphertext"),
            private=bool(cycle.exclude_from_processing),
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.treatment_create,
        family_id=family_id,
        resource=str(cycle.id),
    )
    return cycle


# ---------------------------------------------------------------- cycle arithmetic


def cycle_start_date(cycle: TreatmentCycle, number: int) -> datetime.date:
    """Day 1 of the given (1-based) cycle. Mirrors the clients' `cycleStartDate` twin."""
    return cycle.started_on + datetime.timedelta(days=(number - 1) * cycle.cycle_length_days)


def current_cycle_number(cycle: TreatmentCycle, today: datetime.date) -> int:
    """Which (1-based) cycle `today` falls in. 1 before the course begins."""
    elapsed = (today - cycle.started_on).days
    if elapsed < 0:
        return 1
    return elapsed // cycle.cycle_length_days + 1


def cycle_position(cycle: TreatmentCycle, today: datetime.date) -> tuple[int, int]:
    """The (cycle, day) pair the person is on — the "C9D5" of a regimen, clamped to the
    planned course.

    Mirrors the clients' `cycleStatus`. It lives server-side because the assistant snapshot
    needs it, and the schedule is Tier-0 — answering "where am I in the course" costs no key.
    """
    length = max(1, cycle.cycle_length_days)
    elapsed = (today - cycle.started_on).days
    if elapsed < 0:
        return 1, 1
    number = elapsed // length + 1
    day = elapsed % length + 1
    if cycle.cycles_planned is not None and number > cycle.cycles_planned:
        return cycle.cycles_planned, length
    return number, day


class NextInfusion:
    """The next infusion day and how much of the course is still ahead of it."""

    __slots__ = ("on", "cycle", "remaining", "until")

    def __init__(
        self,
        on: datetime.date,
        cycle: int,
        remaining: int | None,
        until: datetime.date | None,
    ) -> None:
        self.on = on
        self.cycle = cycle
        self.remaining = remaining
        self.until = until


def next_infusion(cycle: TreatmentCycle, today: datetime.date) -> NextInfusion | None:
    """The next infusion day on or after `today`, or None when the planned course is over.

    The old client-side version always answered "day 1
    of cycle 1", which for any regimen already under way is a date in the past — the
    calendar then rendered it as an overdue treatment the patient had supposedly missed.

    Today itself counts when today IS an infusion day, so arming reminders on the morning
    of a treatment still nudges for it.
    """
    elapsed = (today - cycle.started_on).days
    if elapsed < 0:
        number = 1  # the course has not begun; its real first day is still ahead
    else:
        number = current_cycle_number(cycle, today)
        if (today - cycle_start_date(cycle, number)).days != 0:
            number += 1  # past this cycle's infusion day → the next one

    planned = cycle.cycles_planned
    if planned is not None and number > planned:
        return None

    remaining = None if planned is None else planned - number + 1
    until = None if planned is None else cycle_start_date(cycle, planned)
    return NextInfusion(cycle_start_date(cycle, number), number, remaining, until)


# ---------------------------------------------------------------- reminder lifecycle


async def next_unresolved_infusion(
    session: AsyncSession,
    cycle: TreatmentCycle,
    today: datetime.date,
    *,
    candidate: CalendarEvent | None = None,
    exclude_event_id: uuid.UUID | None = None,
    rescheduling: bool = False,
    series_until: datetime.date | None = None,
) -> NextInfusion | None:
    """Choose/count unresolved dates within the grid or a stored shifted series end.

    Automatic arm/sync starts on the course grid. Roll/reopen supplies the event's
    recurrence instead; an explicit reopen excludes its own outcome from history.
    An existing scheduled infusion can be delayed beyond the planned end or edited overdue.
    """
    planned_end = (
        cycle_start_date(cycle, cycle.cycles_planned) if cycle.cycles_planned is not None else None
    )
    # Rolling inherits a server-owned end. Calendar edits supply the stored/shifted
    # bound separately, so an arbitrary requested end cannot extend a finite course.
    if candidate is not None:
        bound = series_until if exclude_event_id is not None else candidate.recurrence_until
        if bound is not None:
            planned_end = max(planned_end, bound) if planned_end is not None else bound
    if not rescheduling and planned_end is not None and today > planned_end:
        return None
    if candidate is None:
        upcoming = next_infusion(cycle, today)
        if upcoming is None:
            return None
        candidate = CalendarEvent(
            scheduled_for=upcoming.on,
            recurrence_interval=cycle.cycle_length_days,
            recurrence_unit=RecurrenceUnit.day,
            recurrence_count=upcoming.remaining,
            recurrence_until=upcoming.until,
        )
    ends = [on for on in (planned_end, candidate.recurrence_until) if on is not None]
    until = min(ends) if ends else None
    if rescheduling and until is not None:
        until = max(until, candidate.scheduled_for)
    count_cap = candidate.recurrence_count
    # The remaining-count cap counts unresolved dates, not steps past resolved history.
    series = CalendarEvent(
        scheduled_for=candidate.scheduled_for,
        recurrence_interval=candidate.recurrence_interval,
        recurrence_unit=candidate.recurrence_unit,
        recurrence_weekdays=candidate.recurrence_weekdays,
        recurrence_until=until,
        recurrence_count=None,
    )
    query = select(CalendarEvent.scheduled_for).where(
        CalendarEvent.family_id == cycle.family_id,
        CalendarEvent.treatment_cycle_id == cycle.id,
        CalendarEvent.status.in_(
            (EventStatus.completed, EventStatus.cancelled, EventStatus.missed)
        ),
        CalendarEvent.scheduled_for >= series.scheduled_for,
    )
    if until is not None:
        query = query.where(CalendarEvent.scheduled_for <= until)
    if exclude_event_id is not None:
        query = query.where(CalendarEvent.id != exclude_event_id)
    resolved = set((await session.execute(query)).scalars())
    first = None
    remaining = 0
    for _ in range(MAX_RECURRENCE_COUNT + len(resolved) + 1):
        if until is not None and series.scheduled_for > until:
            break
        if series.scheduled_for not in resolved:
            if first is None:
                first = series.scheduled_for
            remaining += 1
            if remaining > MAX_RECURRENCE_COUNT:
                # The end date governs a longer series; never emit an invalid count.
                return NextInfusion(first, current_cycle_number(cycle, first), None, until)
            if until is None and count_cap is None:
                return NextInfusion(first, current_cycle_number(cycle, first), None, None)
            if count_cap is not None and remaining >= count_cap:
                break
        if until is not None and series.scheduled_for >= until:
            break
        next_date = next_occurrence_date(series)
        if next_date is None:
            break
        series.scheduled_for = next_date
    if first is None:
        return None
    return NextInfusion(first, current_cycle_number(cycle, first), remaining, until)


async def find_reminder(session: AsyncSession, cycle_id: uuid.UUID) -> CalendarEvent | None:
    """The one live infusion series, locked before its notifications can change."""
    return (
        await session.execute(
            select(CalendarEvent)
            .where(
                CalendarEvent.treatment_cycle_id == cycle_id,
                CalendarEvent.status == EventStatus.scheduled,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def clear_reminders(session: AsyncSession, cycle: TreatmentCycle) -> bool:
    """Remove the scheduled infusion series and all its reminder notifications.
    Returns whether stored reminder notifications were removed. Resolved events keep their links.

    Called when a treatment is completed, stopped, paused or deleted — reminders once
    survived all four, so a patient who had stopped treatment kept being told
    to turn up with no way to work out why.
    """
    await acquire_family_crypto_lock(session, cycle.family_id, blocking=True)
    event = await find_reminder(session, cycle.id)
    occurrences = select(CalendarEvent.id).where(
        CalendarEvent.family_id == cycle.family_id,
        CalendarEvent.treatment_cycle_id == cycle.id,
    )
    cleared = await session.execute(
        delete(Notification).where(
            Notification.family_id == cycle.family_id,
            Notification.kind == "reminder",
            Notification.event_id.in_(occurrences),
        )
    )
    notifications_changed = cast(CursorResult[Any], cleared).rowcount > 0
    if event is not None:
        await session.delete(event)
        await session.flush()
    return notifications_changed


async def sync_reminders(
    session: AsyncSession,
    cycle: TreatmentCycle,
    *,
    principal: Principal,
    today: datetime.date | None = None,
) -> tuple[CalendarEvent | None, bool]:
    """Bring the infusion series in line with the cycle as it now stands.

    Idempotent by construction: there is at most one scheduled event per cycle (a partial
    unique index enforces it), so re-arming refreshes that row rather than forking a second
    series. Returns the event and whether existing reminders need refreshing. The event
    is None when the cycle should not have one — which
    includes a paused/stopped/completed treatment and a course whose last planned cycle
    has already passed.
    """
    today = today or datetime.datetime.now(tz=datetime.UTC).date()
    await acquire_family_crypto_lock(session, cycle.family_id, blocking=True)
    if not cycle.reminders_armed or cycle.status not in LIVE_STATUSES:
        return None, await clear_reminders(session, cycle)

    upcoming = await next_unresolved_infusion(session, cycle, today)
    if upcoming is None:
        return None, await clear_reminders(session, cycle)

    existing = await find_reminder(session, cycle.id)
    if existing is not None:
        notifications_changed = await update_reminder_timing(
            session,
            existing,
            scheduled_for=upcoming.on,
            scheduled_time=existing.scheduled_time,
            timezone=existing.timezone,
            reminder_days_before=existing.reminder_days_before,
        )
        existing.status = EventStatus.scheduled
        existing.recurrence_interval = cycle.cycle_length_days
        existing.recurrence_unit = RecurrenceUnit.day
        existing.recurrence_count = upcoming.remaining
        existing.recurrence_until = upcoming.until
        if cycle.exclude_from_processing:
            # The flag, not only the key slot: egress filters and the next occurrence read it.
            existing.exclude_from_processing = True
            async with open_family_cipher(
                session, cycle.family_id, principal, reason="sync private treatment reminder"
            ) as cipher:
                pt_title = cipher.decrypt_str(
                    existing.title_ciphertext, context=existing.aad_context("title_ciphertext")
                )
                existing.title_ciphertext = cipher.encrypt_str(
                    pt_title, context=existing.aad_context("title_ciphertext"), private=True
                )
                if existing.notes_ciphertext:
                    pt_notes = cipher.decrypt_str(
                        existing.notes_ciphertext, context=existing.aad_context("notes_ciphertext")
                    )
                    existing.notes_ciphertext = cipher.encrypt_str(
                        pt_notes, context=existing.aad_context("notes_ciphertext"), private=True
                    )
                if existing.location_ciphertext:
                    pt_loc = cipher.decrypt_str(
                        existing.location_ciphertext,
                        context=existing.aad_context("location_ciphertext"),
                    )
                    existing.location_ciphertext = cipher.encrypt_str(
                        pt_loc, context=existing.aad_context("location_ciphertext"), private=True
                    )
        await session.flush()
        return existing, notifications_changed

    event = await create_event(
        session,
        family_id=cycle.family_id,
        member_id=cycle.member_id,
        event_type=EventType.treatment,
        scheduled_for=upcoming.on,
        scheduled_time=None,
        content=EventContent(title=REMINDER_TITLE, notes=None, location=None),
        recurrence_interval=cycle.cycle_length_days,
        recurrence_unit=RecurrenceUnit.day,
        recurrence_weekdays=None,
        recurrence_until=upcoming.until,
        recurrence_count=upcoming.remaining,
        reminder_days_before=REMINDER_DAYS_BEFORE,
        record_id=None,
        principal=principal,
    )
    event.treatment_cycle_id = cycle.id
    if cycle.exclude_from_processing:
        event.exclude_from_processing = True
        async with open_family_cipher(
            session, cycle.family_id, principal, reason="create private treatment reminder"
        ) as cipher:
            event.title_ciphertext = cipher.encrypt_str(
                REMINDER_TITLE, context=event.aad_context("title_ciphertext"), private=True
            )
    await session.flush()
    return event, False
