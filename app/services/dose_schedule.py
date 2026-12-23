"""Dose schedules — the Tier-0 "when do I take this" model behind supplements & medications.

FIVE-WAY TWIN: web/src/lib/doseSchedule.ts (also the offline viewer's copy), Android
ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift. One fixture table is pinned by
tests/test_dose_schedule.py, web/src/lib/doseSchedule.test.ts, TwinLogicTest.kt and
TwinLogicTests.swift — change them together. Pure functions: no I/O, no crypto.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.models.schedule import RecurrenceUnit
from app.schemas import DOSE_CYCLE_REMINDER_CAP, DOSE_MAX_SLOTS, DoseSchedule, DoseSlot

# value -> (display label, default clock time the editors apply when the label is picked)
SLOT_LABELS: dict[str, tuple[str, str]] = {
    "wake": ("On waking", "07:00"),
    "morning": ("In the morning", "08:00"),
    "before_breakfast": ("Before breakfast", "07:30"),
    "with_breakfast": ("With breakfast", "08:00"),
    "after_breakfast": ("After breakfast", "08:30"),
    "noon": ("At noon", "12:00"),
    "before_lunch": ("Before lunch", "12:00"),
    "with_lunch": ("With lunch", "12:30"),
    "after_lunch": ("After lunch", "13:00"),
    "afternoon": ("In the afternoon", "15:00"),
    "evening": ("In the evening", "18:00"),
    "before_dinner": ("Before dinner", "18:00"),
    "with_dinner": ("With dinner", "18:30"),
    "after_dinner": ("After dinner", "19:00"),
    "night": ("At night", "21:00"),
    "bedtime": ("At bedtime", "22:00"),
}
# The limits DoseSchedule validates against (owned by app.schemas, re-exported here).
MAX_SLOTS = DOSE_MAX_SLOTS
CYCLE_REMINDER_CAP = DOSE_CYCLE_REMINDER_CAP
_WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_LEGACY_SLOTS = {"daily": 1, "twice_daily": 2, "thrice_daily": 3}


def _monday(d: datetime.date) -> datetime.date:
    return d - datetime.timedelta(days=d.weekday())


def _anchor(s: DoseSchedule, fallback: datetime.date) -> datetime.date:
    return s.anchor_date or fallback


def is_dose_day(s: DoseSchedule, day: datetime.date) -> bool:
    """Whether ``day`` is a dose day. Python's ``%`` is already a floor-mod for a positive
    divisor; the TS/Kotlin/Swift twins must use an explicit floorMod for days before the anchor."""
    a = _anchor(s, day)
    match s.pattern:
        case "as_needed":
            return False
        case "daily":
            return True
        case "weekdays":
            weeks = (_monday(day) - _monday(a)).days // 7
            return day.weekday() in s.weekdays and weeks % s.every == 0
        case "interval":
            return (day - a).days % s.every == 0
        case "monthly":
            months = (day.year * 12 + day.month) - (a.year * 12 + a.month)
            return day.day == s.month_day and months % s.every == 0
        case "cycle":
            on, off = s.cycle_on or 1, s.cycle_off or 0
            return (day - a).days % (on + off) < on
    return False


def expected_doses(s: DoseSchedule, day: datetime.date) -> int | None:
    """Doses expected on ``day``: None for as-needed (nothing to be adherent to), else the slot
    count on a dose day and 0 otherwise. Active spans/course bounds are the caller's concern."""
    if s.pattern == "as_needed":
        return None
    return len(s.slots) if is_dose_day(s, day) else 0


def is_clock_time(t: str | None) -> TypeGuard[str]:
    """Whether ``t`` can be a dose slot's time. The old API stored ``reminder_times``
    unvalidated, so a malformed one ("9:00") is skipped wherever stored times are read into a
    schedule rather than failing the whole read (the 0156 backfill skips it the same way)."""
    if not t:
        return False
    try:
        DoseSlot(time=t)
    except ValidationError:
        return False
    return True


def legacy_schedule(
    frequency: str, anchor_date: datetime.date, reminder_times: list[str] | None = None
) -> DoseSchedule:
    """The schedule a pre-schedule row means (``frequency`` + reminder clock-times). One slot
    per distinct reminder time when there are more times than the frequency implies, so no
    reminder is lost; a time that can't be a slot's is skipped, so no caller can fail on a
    stored one. ``custom`` is not a legacy value: like any unknown frequency it maps to
    ``as_needed``, so callers must never pass it (it says nothing about the schedule)."""
    if frequency in _LEGACY_SLOTS or frequency == "weekly":
        uniq = list(dict.fromkeys(t for t in (reminder_times or []) if is_clock_time(t)))
        n = max(_LEGACY_SLOTS.get(frequency, 1), len(uniq))
        slots = [DoseSlot(time=uniq[i] if i < len(uniq) else None) for i in range(n)]
        if frequency == "weekly":
            return DoseSchedule(
                pattern="weekdays",
                weekdays=[anchor_date.weekday()],
                every=1,
                anchor_date=anchor_date,
                slots=slots,
                remind=bool(uniq),
            )
        return DoseSchedule(
            pattern="daily", anchor_date=anchor_date, slots=slots, remind=bool(uniq)
        )
    return DoseSchedule(pattern="as_needed", anchor_date=anchor_date)


def derived_frequency(s: DoseSchedule) -> str:
    """The coarse legacy ``frequency`` a schedule summarises to (``custom`` when richer)."""
    n = len(s.slots)
    if s.pattern == "as_needed":
        return "as_needed"
    every_day = s.pattern == "daily" or (
        s.pattern == "weekdays" and s.every == 1 and s.weekdays == [0, 1, 2, 3, 4, 5, 6]
    )
    if every_day and n in (1, 2, 3):
        return ("daily", "twice_daily", "thrice_daily")[n - 1]
    if s.pattern == "weekdays" and s.every == 1 and len(s.weekdays) == 1 and n == 1:
        return "weekly"
    return "custom"


def _join_and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _cadence(s: DoseSchedule) -> str:
    if s.pattern == "weekdays":
        names = ", ".join(_WEEKDAY_SHORT[d] for d in s.weekdays)
        if s.every == 1:
            if s.weekdays == [0, 1, 2, 3, 4, 5, 6]:
                return "Every day"
            if s.weekdays == [0, 1, 2, 3, 4]:
                return "Weekdays"
            if s.weekdays == [5, 6]:
                return "Weekends"
            return names
        return f"Every {s.every} weeks on {names}"
    if s.pattern == "interval":
        return "Every other day" if s.every == 2 else f"Every {s.every} days"
    if s.pattern == "monthly":
        if s.every == 1:
            return f"Monthly on day {s.month_day}"
        return f"Every {s.every} months on day {s.month_day}"
    if s.pattern == "cycle":
        return f"{s.cycle_on} days on, {s.cycle_off} off"
    return "Every day"


def describe_schedule(s: DoseSchedule, fmt_time: Callable[[str], str] | None = None) -> str:
    """One plain-language line, e.g. "Mon, Wed, Fri · 08:00"."""
    if s.pattern == "as_needed":
        return "As needed"
    fmt = fmt_time or (lambda t: t)
    items: list[str] = []
    for slot in s.slots:
        if slot.label:
            text = SLOT_LABELS[slot.label][0]
            text = text[0].lower() + text[1:]
            items.append(f"{text} ({fmt(slot.time)})" if slot.time else text)
        elif slot.time:
            items.append(fmt(slot.time))
    n = len(s.slots)
    count = "once a day" if n == 1 else "twice a day" if n == 2 else f"{n} times a day"
    out = _cadence(s)
    if n > 1 or not items:
        out += f" · {count}"
    if items:
        out += f" · {_join_and(items)}"
    return out


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def evenly_spaced_times(start: str, every_hours: int, end: str) -> list[str]:
    """Clock times from ``start`` every ``every_hours`` while <= ``end`` (same day, no wrap),
    at most ``MAX_SLOTS`` — the editor's "Every N hours" helper."""
    step = max(1, int(every_hours)) * 60
    out: list[str] = []
    t, stop = _minutes(start), _minutes(end)
    while t <= stop and t < 24 * 60 and len(out) < MAX_SLOTS:
        out.append(f"{t // 60:02d}:{t % 60:02d}")
        t += step
    return out


TIMING_CONFLICT_CODE = "schedule_label_time_conflict"


def timing_conflicts(s: DoseSchedule) -> list[dict[str, Any]]:
    """Labelled slots whose clock time is not the label's default ("At night" at 08:00).

    TWIN: web/src/lib/doseSchedule.ts ``timingConflicts``, Android/iOS ``timingConflicts``.
    Derived, never stored. An untimed labelled slot is not a conflict. ``slot_index``
    is the slot's position in ``s.slots`` (the normalised order: timed ascending)."""
    out: list[dict[str, Any]] = []
    for i, x in enumerate(s.slots):
        if x.label is None or x.time is None or x.label not in SLOT_LABELS:
            continue  # an unknown label has no default to disagree with (twins skip it too)
        default = SLOT_LABELS[x.label][1]
        if x.time != default:
            out.append({"slot_index": i, "label": x.label, "time": x.time, "default_time": default})
    return out


def timing_warning(label: str, time: str) -> str:
    """The exact review sentence, e.g.
    "Check timing: ‘At night’ is saved with 08:00." TWIN: ``timingWarning`` on every client."""
    return f"Check timing: ‘{SLOT_LABELS[label][0]}’ is saved with {time}."


class ScheduleLabelTimeConflict(ValueError):
    """A new or changed schedule still pairs a label with another time. ``detail`` is the
    typed 422 body: code, the warning sentence and the first conflict — never a name,
    amount or request echo."""

    def __init__(self, conflict: dict[str, Any]) -> None:
        self.detail: dict[str, Any] = {
            "code": TIMING_CONFLICT_CODE,
            "message": timing_warning(conflict["label"], conflict["time"]),
            **conflict,
        }
        super().__init__(self.detail["message"])


def require_consistent_timing(s: DoseSchedule) -> None:
    """Raise ``ScheduleLabelTimeConflict`` for the first label/time conflict in ``s``. Only
    for schedules being written: stored, imported and restored schedules are never checked."""
    conflicts = timing_conflicts(s)
    if conflicts:
        raise ScheduleLabelTimeConflict(conflicts[0])


# --- schedule-aware history availability -----------------
# TWIN: web/src/lib/doseSchedule.ts `adherenceAvailability`/`historyWindow`, Android
# ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift; AVAILABILITY_VECTORS are byte-identical in
# tests/test_dose_schedule.py ↔ doseSchedule.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.

#: The adherence floors — the same 3 active days / 3 expected doses as
#: ``app.services.supplement._MIN_ACTIVE_DAYS`` / ``_MIN_EXPECTED_DOSES`` (pinned equal by a test).
AVAILABILITY_MIN_ACTIVE_DAYS = 3
AVAILABILITY_MIN_EXPECTED_DOSES = 3
#: The live scoring window (``supplement._ADHERENCE_WINDOW``) and the projection bound.
AVAILABILITY_WINDOW_DAYS = 30
AVAILABILITY_HORIZON_DAYS = 400


def history_window(
    s: DoseSchedule,
    started_on: datetime.date | None,
    ended_on: datetime.date | None,
    window_start: datetime.date | None,
    window_end: datetime.date,
    counts: Callable[[datetime.date], bool] = lambda day: True,
) -> dict[str, int]:
    """Active calendar days and expected doses inside ``[window_start, window_end]``, bounded
    inclusively by the regimen's own start and end (the same bounds ``compute_adherence``
    uses) and by ``counts``. Zero days when the bounds don't meet or the start is unknown."""
    if started_on is None:
        return {"days": 0, "expected": 0}
    lo = max(started_on, window_start) if window_start else started_on
    hi = min(ended_on, window_end) if ended_on else window_end
    if hi < lo:
        return {"days": 0, "expected": 0}
    days = [lo + datetime.timedelta(days=i) for i in range((hi - lo).days + 1)]
    days = [day for day in days if counts(day)]
    return {"days": len(days), "expected": sum(expected_doses(s, day) or 0 for day in days)}


def _enough(window: dict[str, int]) -> bool:
    return (
        window["days"] >= AVAILABILITY_MIN_ACTIVE_DAYS
        and window["expected"] >= AVAILABILITY_MIN_EXPECTED_DOSES
    )


def adherence_availability(
    s: DoseSchedule,
    started_on: datetime.date | None,
    ended_on: datetime.date | None,
    as_of: datetime.date,
    window_start: datetime.date | None,
    counts: Callable[[datetime.date], bool] = lambda day: True,
) -> dict[str, Any] | None:
    """Whether an adherence figure can exist for this regimen, and if not, when.

    None for as-needed. ``start_unknown`` without a start date (never inferred from intakes).
    ``available`` when the supplied window (live: the last 30 days; an archive: its own span)
    already clears the 3-day / 3-dose floors — checked first, so an old regimen is never
    refused for a start beyond the projection horizon. Otherwise rolling 30-day windows are
    projected forward through at most 400 days, capped by the course end: the first day
    whose window clears the floors without that day's own doses (they may still be due) gives
    ``waiting`` with that day as ``available_on`` and ``minimum_days`` = the days of history it
    takes (not days remaining). None gives ``too_sparse`` (a monthly or yearly
    schedule never reaches 3 doses in 30 days). ``counts`` says which projected days are scored
    (server only: pauses and days under an older schedule are not)."""
    if s.pattern == "as_needed":
        return None
    if started_on is None:
        return {"status": "start_unknown"}
    if _enough(history_window(s, started_on, ended_on, window_start, as_of, counts)):
        return {"status": "available"}
    last = as_of + datetime.timedelta(days=AVAILABILITY_HORIZON_DAYS)
    if ended_on is not None:
        last = min(last, ended_on)
    first = as_of + datetime.timedelta(days=1)
    if last < first:
        return {"status": "too_sparse"}
    # Prefix sums of expected doses from the earliest day any projected window can reach.
    base = max(started_on, first - datetime.timedelta(days=AVAILABILITY_WINDOW_DAYS - 1))
    span = (last - base).days + 1
    if span <= 0:
        return {"status": "too_sparse"}
    # One day past the last, so the day after a course's final dose can be promised too.
    scored, prefix = [0], [0]
    for i in range(span + 1):
        on = base + datetime.timedelta(days=i)
        counted = on <= last and counts(on)
        scored.append(scored[-1] + counted)
        prefix.append(prefix[-1] + ((expected_doses(s, on) or 0) if counted else 0))
    day = first
    while day <= last + datetime.timedelta(days=1):
        lo = max(started_on, day - datetime.timedelta(days=AVAILABILITY_WINDOW_DAYS - 1))
        if lo <= day:
            at, before = (day - base).days, (lo - base).days
            # The day itself is active, but its own doses may still be due.
            if (
                scored[at + 1] - scored[before] >= AVAILABILITY_MIN_ACTIVE_DAYS
                and prefix[at] - prefix[before] >= AVAILABILITY_MIN_EXPECTED_DOSES
            ):
                needs_day = scored[at] - scored[before] < AVAILABILITY_MIN_ACTIVE_DAYS
                # Counted from the start of the run of scored days the window begins in: days
                # before a pause that the window has left behind are no part of the wait.
                run = before
                while scored[run + 1] == scored[run]:
                    run += 1
                while run > 0 and scored[run] > scored[run - 1]:
                    run -= 1
                return {
                    "status": "waiting",
                    "minimum_days": scored[at + needs_day] - scored[run],
                    "available_on": day.isoformat(),
                }
        day += datetime.timedelta(days=1)
    return {"status": "too_sparse"}


def first_dose_day_on_or_after(
    s: DoseSchedule, day: datetime.date, *, horizon: int = 400
) -> datetime.date | None:
    """The first dose day >= ``day`` within ``horizon`` days (None for as-needed)."""
    for i in range(horizon + 1):
        d = day + datetime.timedelta(days=i)
        if is_dose_day(s, d):
            return d
    return None


def _zone(tz: str | None) -> datetime.tzinfo:
    """``tz`` as a tzinfo; UTC when unset or unknown, so a stored zone that tzdata later
    drops never stops the reminder cron (``local_today`` and ``due_at`` agree on it)."""
    try:
        return ZoneInfo(tz) if tz else datetime.UTC
    except Exception:  # noqa: BLE001 - a stored zone that tzdata no longer knows
        return datetime.UTC


def local_today(tz: str | None, now: datetime.datetime) -> datetime.date:
    """``now``'s calendar date in ``tz`` (UTC when unset or unknown)."""
    return now.astimezone(_zone(tz)).date()


def due_at(day: datetime.date, hhmm: str, tz: str | None) -> datetime.datetime:
    """``day`` at ``hhmm`` wall-clock in ``tz`` (UTC when unset or unknown), as a UTC instant.
    Non-existent/ambiguous DST times resolve with fold=0 (the pre-transition offset)."""
    h, m = hhmm.split(":")
    local = datetime.datetime.combine(day, datetime.time(int(h), int(m)), tzinfo=_zone(tz))
    return local.astimezone(datetime.UTC)


def next_due(
    s: DoseSchedule,
    started_on: datetime.date | None,
    ended_on: datetime.date | None,
    at: datetime.datetime,
    handled_today: int,
    legacy_zone: str,
    handled_on: datetime.date | None,
) -> dict[str, Any]:
    """TWIN: web/src/lib/doseSchedule.ts, Android ui/DoseSchedule.kt, iOS UI/DoseSchedule.swift.

    Bounded civil-day search; handled counts consume capacity, never attribute an intake
    to a reminder slot. The count must name this exact civil day; unknown/mismatched days
    withhold predictions. Timed comparisons use due_at's explicit fold=0 semantics.
    """
    if s.pattern == "as_needed":
        return {"state": "as_needed"}
    zone = s.tz if s.tz is not None else legacy_zone
    today = local_today(zone, at)
    if handled_on != today:
        return {"state": "none"}
    first = max(today, started_on or today)
    slots = sorted(s.slots, key=lambda slot: (slot.time is None, slot.time or ""))
    for i in range(400):
        day = first + datetime.timedelta(days=i)
        if ended_on and day > ended_on:
            return {"state": "finished"}
        if started_on and day < started_on:
            continue
        if not expected_doses(s, day):
            continue
        remaining = slots[max(0, handled_today) if day == today else 0 :]
        # Consume normalized capacity first, then compare resolved instants (DST can reorder them).
        remaining = sorted(
            remaining,
            key=lambda slot: (slot.time is None, due_at(day, slot.time, zone) if slot.time else at),
        )
        for slot in remaining:
            if slot.time is None or due_at(day, slot.time, zone) >= at:
                return {"state": "scheduled", "on": day.isoformat(), "time": slot.time}
    return {"state": "none"}


@dataclass(frozen=True)
class ReminderEventSpec:
    """One recurring reminder event to create: first date, clock time and recurrence."""

    scheduled_for: datetime.date
    time: str
    interval: int
    unit: RecurrenceUnit
    weekdays: str | None


def reminder_event_specs(s: DoseSchedule, today: datetime.date) -> list[ReminderEventSpec]:
    """One recurring calendar event per timed slot. A cycle becomes ``cycle_on``
    events per slot, event i starting on the first day >= today in phase i and repeating every
    on+off days — so every client's existing recurrence expansion draws it correctly."""
    times = [x.time for x in s.slots if x.time]
    if not s.remind or s.pattern == "as_needed" or not times:
        return []
    if s.pattern == "cycle":
        on, off = s.cycle_on or 1, s.cycle_off or 0
        period = on + off
        a = _anchor(s, today)
        out: list[ReminderEventSpec] = []
        for i in range(on):
            first = today + datetime.timedelta(days=(i - (today - a).days) % period)
            out += [ReminderEventSpec(first, t, period, RecurrenceUnit.day, None) for t in times]
        return out
    first_day = first_dose_day_on_or_after(s, today)
    if first_day is None:
        return []
    interval, unit, weekdays = 1, RecurrenceUnit.day, None
    if s.pattern == "weekdays":
        interval, unit = s.every, RecurrenceUnit.week
        weekdays = ",".join(str(d) for d in s.weekdays)
    elif s.pattern == "interval":
        interval = s.every
    elif s.pattern == "monthly":
        interval, unit = s.every, RecurrenceUnit.month
    return [ReminderEventSpec(first_day, t, interval, unit, weekdays) for t in times]


def with_anchor(s: DoseSchedule, anchor: datetime.date) -> DoseSchedule:
    """``s`` with its anchor filled when missing (the server always stores one)."""
    if s.anchor_date is not None:
        return s
    return s.model_copy(update={"anchor_date": anchor})


def effective_schedule(
    supp: Any,
    *,
    reminder_times: list[str] | None = None,
    first_event_day: datetime.date | None = None,
    today: datetime.date | None = None,
) -> DoseSchedule:
    """The schedule a Supplement row means: its stored (validated) schedule, else the legacy
    derivation from ``frequency`` (+ reminder times; a weekly item's weekday comes from its
    reminder event when known). Never raises — unreadable stored JSON falls back to legacy."""
    created = getattr(supp, "created_at", None)
    fallback = (
        supp.started_on or (created.date() if created else None) or today or datetime.date.today()
    )
    if supp.schedule:
        try:
            return with_anchor(DoseSchedule.model_validate(supp.schedule), fallback)
        except ValidationError:
            pass
    anchor = first_event_day if (supp.frequency == "weekly" and first_event_day) else fallback
    return legacy_schedule(supp.frequency, anchor, reminder_times)


def archived_schedule(
    raw: Any, frequency: str, anchor: datetime.date
) -> tuple[DoseSchedule, Literal["zone_dropped", "unreadable"] | None]:
    """An archived item's schedule and what importing it lost. A zone this server doesn't know
    is dropped alone, since two installs can hold different tzdata. A schedule that still can't
    be read becomes what ``frequency`` means, or as needed when that says nothing (``custom``)."""
    if raw:
        for tz in ({}, {"tz": None}):
            try:
                schedule = DoseSchedule.model_validate({**raw, **tz})
            except (ValidationError, TypeError):
                continue
            return with_anchor(schedule, anchor), "zone_dropped" if tz else None
    if frequency == "custom":
        return DoseSchedule(pattern="as_needed", anchor_date=anchor), "unreadable"
    return legacy_schedule(frequency, anchor), "unreadable" if raw else None


# --- bounded account-day planned count ------------------------------------
# TWIN: web/src/lib/doseSchedule.ts `plannedDoses`, Android ui/DoseSchedule.kt, iOS
# UI/DoseSchedule.swift. planned_cases in tests/fixtures/nutrient_interpretation.json are run by
# tests/test_dose_schedule.py ↔ doseSchedule.test.ts ↔ NutrientInterpretationTest.kt ↔
# NutrientInterpretationTests.swift. Recurrence stays in expected_doses; this only selects the
# known bounds and the account day.
#
# The ORM ``Supplement`` row carries neither its spans nor its reminder times, so both are
# REQUIRED keyword arguments: pass the row's ``SupplementSpan`` rows (``[]`` only when it has
# none) and its reminder clock times, as ``SupplementOut`` exposes them. Nothing here reads them
# off ``row``, so an ORM row cannot silently drop a recorded gap.


def planned_on_schedule_day(
    row: Any,
    day: datetime.date,
    *,
    spans: Sequence[Any],
    reminder_times: list[str],
) -> int | None:
    """Doses the schedule plans on its own civil ``day``: 0 outside the recorded spans or the
    legacy start/end, None when the bounds are unknown (an inactive row with an open end)."""
    if row.ended_on is not None and day > row.ended_on:
        return 0
    if spans:
        span = next(
            (s for s in spans if s.started_on <= day and (s.ended_on is None or day <= s.ended_on)),
            None,
        )
        if span is None:
            return 0
        if not row.active and span.ended_on is None:
            return None
    else:
        if row.started_on is None:
            return None
        if day < row.started_on:
            return 0
        if not row.active and row.ended_on is None:
            return None
    return expected_doses(effective_schedule(row, reminder_times=reminder_times, today=day), day)


def planned_doses(
    row: Any,
    account_day: datetime.date,
    account_zone: str,
    *,
    spans: Sequence[Any],
    reminder_times: list[str],
) -> int | None:
    """Doses planned on ``account_day`` in the account zone. Timed slots resolve with ``due_at``
    in the schedule's zone (else the account zone) and land on their account-zone day; untimed
    and legacy slots keep their calendar date. None for as needed or unknown bounds.
    ``row`` needs ``schedule``, ``frequency``, ``started_on``, ``ended_on`` and ``active``."""
    schedule = effective_schedule(row, reminder_times=reminder_times, today=account_day)
    if schedule.pattern == "as_needed":
        return None
    zone = schedule.tz if schedule.tz is not None else account_zone
    count = 0
    for offset in range(-2, 3):
        on = account_day + datetime.timedelta(days=offset)
        expected = planned_on_schedule_day(row, on, spans=spans, reminder_times=reminder_times)
        if expected == 0:
            continue
        for slot in schedule.slots:
            day = (
                on if slot.time is None else local_today(account_zone, due_at(on, slot.time, zone))
            )
            if day != account_day:
                continue
            if expected is None:
                return None
            count += 1
    return count
