"""Medication supply: how much is on hand, and when it runs out.

This is the ONE definition: the list endpoint and the refill alerts both call it, and no
client re-derives a quantity (clients only format what the server sends), so it is not a twin.

The derivation is pure functions (no I/O, no crypto) over plain values. The database layer at
the end of the module reads and writes the ledger with a cipher its caller opened
through the audited boundary, and decrypts only what the derivation needs.
"""

from __future__ import annotations

import bisect
import dataclasses
import datetime
import json
import math
import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from operator import attrgetter
from typing import Any, Protocol, cast

from fastapi import HTTPException
from fastapi import status as http_status
from sqlalchemy import ColumnElement, Select, and_, case, delete, func, literal, or_, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, load_only

from app.audit.log import AUDIT_FIXED_REASON, record_audit
from app.localization import is_valid_timezone
from app.models.audit import AuditAction
from app.models.family import FamilyMember, Membership, Role
from app.models.schedule import Notification
from app.models.supplement import Supplement, SupplementIntake, SupplementStockEvent
from app.models.user import User
from app.schemas import DoseSchedule, StockEventOut, SupplementOut, SupplyIn, SupplyOut
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.principal import Principal
from app.services.dose_schedule import due_at, expected_doses, local_today

# What a supply is counted in, in the order clients list them, with each unit's singular and
# plural label. A copy of "unit_order"/"units" in tests/fixtures/medication_supply_v1.json
# (the clients' copy twin), pinned to it by tests/test_supply.py.
SUPPLY_UNIT_LABELS: dict[str, tuple[str, str]] = {
    "tablet": ("tablet", "tablets"),
    "capsule": ("capsule", "capsules"),
    "softgel": ("softgel", "softgels"),
    "gummy": ("gummy", "gummies"),
    "ml": ("ml", "ml"),
    "drop": ("drop", "drops"),
    "puff": ("puff", "puffs"),
    "patch": ("patch", "patches"),
    "injection": ("injection", "injections"),
    "sachet": ("sachet", "sachets"),
    "scoop": ("scoop", "scoops"),
    "dose": ("dose", "doses"),
}
SUPPLY_UNITS: tuple[str, ...] = tuple(SUPPLY_UNIT_LABELS)

# Defaults for settings a stored payload lacks. warn_left is WARN_LEFT_DOSES usual
# doses. The default unit for a new item comes from its form; "dose" is the fallback.
DEFAULT_UNIT = "dose"
DEFAULT_PER_DOSE = 1.0
DEFAULT_WARN_DAYS = 7
WARN_LEFT_DOSES = 5
# The projection walks today plus this many days.
HORIZON_DAYS = 365
# Ledger kinds that set the quantity absolutely; anything before the latest one is history.
COUNT_KINDS = ("count", "rebase")


@dataclass(frozen=True)
class SupplySettings:
    unit: str
    per_dose: float
    pack_size: float | None
    warn_days: int
    warn_left: float


class LedgerEntry(Protocol):
    """What ledger ORDER reads: an ``Event``, or a stored row read without decrypting it."""

    @property
    def id(self) -> uuid.UUID: ...

    @property
    def kind(self) -> str: ...

    @property
    def recorded_at(self) -> datetime.datetime: ...


class UnitEntry(LedgerEntry, Protocol):
    """A ledger entry with the supply unit in force when it was written."""

    @property
    def unit(self) -> str: ...


@dataclass(frozen=True)
class Event:
    """One decrypted ledger row. ``recorded_at`` is the server instant; ``unit`` is the supply
    unit it was recorded in."""

    id: uuid.UUID
    kind: str
    quantity: float
    recorded_at: datetime.datetime
    unit: str


@dataclass(frozen=True)
class Intake:
    """One logged dose: the server's ``created_at``, the day it is dated to, the decrypted
    recorded dose (None = as prescribed) and when it was taken, if known."""

    created_at: datetime.datetime
    taken_on: datetime.date
    dose_text: str | None
    taken_at: datetime.datetime | None = None


@dataclass(frozen=True)
class Projection:
    """What the API's ``SupplyOut`` carries, field for field."""

    unit: str
    per_dose: float
    pack_size: float | None
    warn_days: int
    warn_left: float
    on_hand: float | None
    status: str
    as_needed: bool
    runs_out_on: datetime.date | None
    enough_until: datetime.date | None
    days_left: int | None
    beyond_horizon: bool
    counted_at: datetime.datetime | None
    last_refill_at: datetime.datetime | None
    as_of: datetime.date


def settings_from_payload(raw: dict[str, Any] | None) -> SupplySettings | None:
    """The settings stored as the payload's ``supply`` key; a missing key takes its default."""
    if raw is None:
        return None

    def get(key: str, default: Any) -> Any:
        value = raw.get(key)
        return default if value is None else value

    per_dose = float(get("per_dose", DEFAULT_PER_DOSE))
    pack_size = raw.get("pack_size")
    return SupplySettings(
        unit=str(get("unit", DEFAULT_UNIT)),
        per_dose=per_dose,
        pack_size=None if pack_size is None else float(pack_size),
        warn_days=int(get("warn_days", DEFAULT_WARN_DAYS)),
        warn_left=float(get("warn_left", WARN_LEFT_DOSES * per_dose)),
    )


# A leading "<number> <unit>". The number is the strict decimal grammar of the clients'
# parseNumber twin (web/src/lib/utils.ts): an optional sign, ASCII digits and ONE "." or ","
# (a decimal separator, never grouping), no exponent. The unit is one run of ASCII letters or
# µ/μ, and it ends only where no Unicode letter, digit or combining accent follows:
# otherwise "1e3 mg" would read as 1 "e", and "1 gélule" as 1 "g".
_RECORDED_AMOUNT = re.compile(
    r"([+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+))\s*([A-Za-zµμ]+)(?![^\W_]|[\u0300-\u036f])"
)
# A non-zero integer part of 1-3 digits, a separator and exactly three digits
# ("1,000", "12.500") may be a thousands separator or a decimal point. Read as a decimal it
# would make the use tiny and the alert late, so it reads as one usual dose instead.
_AMBIGUOUS_SEPARATOR = re.compile(r"[+-]?([0-9]{1,3})[.,][0-9]{3}")


def parse_recorded_amount(text: str | None) -> tuple[float, str] | None:
    """The amount and unit a recorded dose starts with, e.g. ``"250 mg (half dose)"`` →
    ``(250.0, "mg")``. None when the text does not start that way, the separator is ambiguous
    (``"1,000 mg"``), or the amount is not a finite number above 0."""
    if not text:
        return None
    match = _RECORDED_AMOUNT.match(text.strip())
    if match is None:
        return None
    ambiguous = _AMBIGUOUS_SEPARATOR.fullmatch(match[1])
    if ambiguous is not None and int(ambiguous[1]) != 0:
        return None
    amount = float(match[1].replace(",", "."))
    if not math.isfinite(amount) or amount <= 0:
        return None
    return amount, match[2]


def intake_use(
    i: Intake, per_dose: float, supply_unit: str, dose: float | None, dose_unit: str | None
) -> float:
    """Supply units one logged dose used. ``per_dose`` is the dose size in force when
    the server recorded it; ``dose``/``dose_unit`` are the regimen's. A recorded amount in the
    regimen's unit scales the usual dose (a larger dose counts in full, a half as a half); one
    in the supply unit counts directly; anything else counts as one usual dose."""
    parsed = parse_recorded_amount(i.dose_text)
    if parsed is None:
        return per_dose
    amount, unit = parsed
    unit = unit.casefold()
    if dose is not None and dose > 0 and dose_unit and unit == dose_unit.strip().casefold():
        return per_dose * amount / dose
    labels = SUPPLY_UNIT_LABELS.get(supply_unit, (supply_unit,))
    if unit in {label.casefold() for label in labels}:
        return amount
    return per_dose


def _ledger_order(e: LedgerEntry) -> tuple[datetime.datetime, uuid.UUID]:
    return e.recorded_at, e.id


def latest_count[E: LedgerEntry](events: Sequence[E]) -> E | None:
    """The latest ``count`` or ``rebase`` by (``recorded_at``, ``id``), or None."""
    return max((e for e in events if e.kind in COUNT_KINDS), key=_ledger_order, default=None)


def after_count(
    created_at: datetime.datetime,
    taken_on: datetime.date,
    counted_at: datetime.datetime,
    count_day: datetime.date,
    taken_at: datetime.datetime | None,
) -> bool:
    """Whether a logged dose is in ``D`` (the doses counted against the latest count): the
    server recorded it after the count, and it is not dated before the count's day. One taken
    after the count is in ``D`` whatever its date: after a move to another time zone the count's
    day is read in the new zone, and the dose keeps its old one."""
    return created_at > counted_at and (
        taken_on >= count_day or (taken_at is not None and taken_at >= counted_at)
    )


def _dose_sizes(events: Sequence[Event]) -> list[Event]:
    """The ``dose_size`` events in ledger order."""
    return sorted((e for e in events if e.kind == "dose_size"), key=_ledger_order)


def _size_in_force(sizes: Sequence[Event], t: datetime.datetime, fallback: float) -> float:
    # ``sizes`` is in ledger order, so the last one recorded at or before ``t`` is just left of
    # the bisection point; with none that early, the earliest one applies.
    if not sizes:
        return fallback
    i = bisect.bisect_right(sizes, t, key=attrgetter("recorded_at"))
    return sizes[max(i - 1, 0)].quantity


def per_dose_at(events: Sequence[Event], t: datetime.datetime, fallback: float) -> float:
    """The dose size in force at ``t``: the latest ``dose_size`` recorded at or before it, else
    the earliest one, else ``fallback`` (the current setting). ``events`` may be in any order."""
    return _size_in_force(_dose_sizes(events), t, fallback)


def on_hand(
    settings: SupplySettings,
    events: Sequence[Event],
    intakes: Sequence[Intake],
    *,
    count_day: datetime.date,
    dose: float | None,
    dose_unit: str | None,
    usual_doses: Sequence[tuple[float, int]] = (),
) -> float | None:
    """The latest count, plus the refills after it, less the doses after it, floored at 0
    and rounded to 3 decimals; None when there is no count. A dose is subtracted only if the
    server recorded it after the count (server clocks only) AND it is not dated before
    ``count_day``, the count's day on the item's day basis, or was taken after the count. So a
    dose the count already saw is never subtracted, while a late arrival dated on the count's
    own day is: that errs towards less on hand, so an alert comes early, never late.

    ``usual_doses`` are doses the caller already knows are in ``D`` and carry no recorded dose,
    counted rather than listed (``supply_by_supplement`` counts them in SQL): ``(size, n)`` is
    n doses each recorded while ``size`` was the dose size in force, so each uses exactly that.
    The sum is exact, so n counted doses subtract exactly what n listed ones would."""
    count = latest_count(events)
    if count is None:
        return None
    since = count.recorded_at
    refills = [e.quantity for e in events if e.kind == "refill" and e.recorded_at > since]
    sizes = _dose_sizes(events)
    used = [
        intake_use(
            i,
            _size_in_force(sizes, i.created_at, settings.per_dose),
            settings.unit,
            dose,
            dose_unit,
        )
        for i in intakes
        if after_count(i.created_at, i.taken_on, since, count_day, i.taken_at)
    ]
    # Exact rational arithmetic, rounded to a float once: the same correctly rounded sum
    # ``math.fsum`` gives over the listed terms, with a counted bracket's n uses as one term.
    total = (
        Fraction(count.quantity)
        + sum(map(Fraction, refills), Fraction())
        - sum(map(Fraction, used), Fraction())
        - sum((Fraction(size) * n for size, n in usual_doses), Fraction())
    )
    return round(max(0.0, float(total)), 3)


def changes_unit(events: Sequence[UnitEntry], count: UnitEntry) -> bool:
    """Whether ``count`` is a unit boundary, so removing it could bring back a number
    in another unit. Two entries decide, and either one with another unit locks it:

    - The latest entry recorded at an EARLIER INSTANT: the entry the count followed. An earlier
      instant, not merely an earlier place in ledger order, because one write's entries share an
      instant (a unit change that also sets a new dose size writes both) and their order is the
      ids', so the new dose size must not hide the change.
    - The count or rebase before it in ledger order: the one removing it would make current.
      Each entry carries its transaction's START instant, so a refill begun before
      a unit change but written after it carries the new unit at an earlier instant; the first
      rule alone would then miss the change.

    Resuming tracking in another unit compares with the entries from before it stopped."""
    before = max(
        (e for e in events if e.recorded_at < count.recorded_at), key=_ledger_order, default=None
    )
    previous = max(
        (e for e in events if e.kind in COUNT_KINDS and _ledger_order(e) < _ledger_order(count)),
        key=_ledger_order,
        default=None,
    )
    return any(e is not None and e.unit != count.unit for e in (before, previous))


def removable_ids(events: Sequence[LedgerEntry], *, unit_change: bool) -> set[uuid.UUID]:
    """The events a person may remove: the latest ``count`` and the refills after it (every
    refill when no count is left). An event a later count or rebase superseded can't change
    the number, and ``dose_size``/``rebase`` are written by the server, so none of those is.
    Nor is the latest count when ``unit_change`` says it is a unit boundary (``changes_unit``):
    removing it would make a count in another unit current.

    Everything but the latest count is decided on Tier-0 columns alone. A caller that did not
    read the units passes ``unit_change=True``, which keeps the latest count (fail closed)."""
    count = latest_count(events)
    ids = {
        e.id
        for e in events
        if e.kind == "refill" and (count is None or e.recorded_at > count.recorded_at)
    }
    if count is not None and count.kind == "count" and not unit_change:
        ids.add(count.id)
    return ids


def _milli(x: float) -> int:
    # Quantities are stored to 3 decimals, so the walk counts exactly in thousandths.
    return round(x * 1000)


def _walk(
    on_hand: float,
    per_dose: float,
    schedule: DoseSchedule,
    *,
    today: datetime.date,
    doses_today: int,
    started_on: datetime.date | None,
    end: datetime.date | None,
) -> datetime.date | None:
    """The first day whose doses can't all be taken; None when the walk reaches the
    horizon or passes ``end`` first."""
    available, unit_need = _milli(on_hand), _milli(per_dose)
    for offset in range(HORIZON_DAYS + 1):
        day = today + datetime.timedelta(days=offset)
        if end is not None and day > end:
            return None
        before_start = started_on is not None and day < started_on
        doses = 0 if before_start else expected_doses(schedule, day) or 0
        if offset == 0:
            doses = max(0, doses - doses_today)
        need = doses * unit_need
        if available < need:
            return day
        available -= need
    return None


def project(
    settings: SupplySettings,
    on_hand: float | None,
    *,
    schedule: DoseSchedule,
    today: datetime.date,
    doses_today: int,
    active: bool,
    course_complete: bool,
    is_course: bool,
    started_on: datetime.date | None,
    ended_on: datetime.date | None,
    last_count: LedgerEntry | None,
    last_refill: LedgerEntry | None,
) -> Projection:
    """The projection on the item's day ``today``. Status, first match wins: ``needs_count``
    (no count), ``paused`` (inactive or a completed course), ``out`` (less than one dose),
    as-needed ``low``/``ok`` against ``warn_left``, ``enough`` (a course that never runs out,
    even when it ends beyond the horizon), then ``low``/``ok`` against ``warn_days``.
    Only an ongoing item is ever ``beyond_horizon``."""
    as_needed = schedule.pattern == "as_needed"
    runs_out_on: datetime.date | None = None
    covered = beyond_horizon = False
    if on_hand is not None and active and not course_complete and not as_needed:
        runs_out_on = _walk(
            on_hand,
            settings.per_dose,
            schedule,
            today=today,
            doses_today=doses_today,
            started_on=started_on,
            end=ended_on if is_course else None,
        )
        covered = runs_out_on is None and is_course
        beyond_horizon = runs_out_on is None and not is_course
    days_left = None if runs_out_on is None else (runs_out_on - today).days

    if on_hand is None:
        status = "needs_count"
    elif not active or course_complete:
        status = "paused"
    elif on_hand < settings.per_dose:
        status = "out"
    elif as_needed:
        status = "low" if on_hand <= settings.warn_left else "ok"
    elif covered:
        status = "enough"
    elif days_left is not None and days_left <= settings.warn_days:
        status = "low"
    else:
        status = "ok"

    return Projection(
        unit=settings.unit,
        per_dose=settings.per_dose,
        pack_size=settings.pack_size,
        warn_days=settings.warn_days,
        warn_left=settings.warn_left,
        on_hand=on_hand,
        status=status,
        as_needed=as_needed,
        runs_out_on=runs_out_on,
        enough_until=None if runs_out_on is None else runs_out_on - datetime.timedelta(days=1),
        days_left=days_left,
        beyond_horizon=beyond_horizon,
        counted_at=None if last_count is None else last_count.recorded_at,
        last_refill_at=None if last_refill is None else last_refill.recorded_at,
        as_of=today,
    )


# --- the database layer -------------------------------------------------------

# Notification kinds for the refill alerts. No text is stored; ``source_record_id`` is the
# regimen item.
SUPPLY_ALERT_KINDS = ("supply_low", "supply_out")

SUPPLY_COUNT_REQUIRED = {
    "code": "supply_count_required",
    "message": "Enter how many you have now.",
}
SUPPLY_NOT_TRACKED = {
    "code": "supply_not_tracked",
    "message": "Supply tracking is off for this item.",
}
SUPPLY_EVENT_LOCKED = {
    "code": "supply_event_locked",
    "message": "That entry can't be removed. Count what you have instead.",
}


def _q(x: float) -> float:
    """A stored quantity: 3 decimals of meaning (plan Global Constraints)."""
    return round(float(x), 3)


def _utc(at: datetime.datetime) -> datetime.datetime:
    # SQLite hands a stored instant back naive (it is UTC); PostgreSQL hands back an aware one.
    return at.replace(tzinfo=datetime.UTC) if at.tzinfo is None else at.astimezone(datetime.UTC)


def count_day_zone(schedule: DoseSchedule, account_tz: str | None) -> str | None:
    """The zone a count's day is read in (``day_of(C)``): the schedule's own zone, else the
    caller's account zone (the day a zoneless schedule is counted on); None reads the UTC
    date."""
    if schedule.tz:
        return schedule.tz
    return account_tz if account_tz and is_valid_timezone(account_tz) else None


@dataclass(frozen=True)
class _Stored:
    """One ledger row as stored: its Tier-0 columns (``recorded_at`` as a UTC instant) and the
    row, whose quantity is decrypted only where the derivation needs it."""

    id: uuid.UUID
    kind: str
    recorded_at: datetime.datetime
    row: SupplementStockEvent


async def _ledgers(
    session: AsyncSession,
    family_ids: Collection[uuid.UUID],
    supplement_ids: Collection[uuid.UUID],
) -> dict[uuid.UUID, list[_Stored]]:
    """Every ledger row of these items, in one query, grouped by item."""
    rows = await session.scalars(
        select(SupplementStockEvent)
        .where(
            SupplementStockEvent.family_id.in_(family_ids),
            SupplementStockEvent.supplement_id.in_(supplement_ids),
        )
        # A row cached before a key rotation must not keep its old ciphertext.
        .execution_options(populate_existing=True)
    )
    grouped: dict[uuid.UUID, list[_Stored]] = {}
    for e in rows:
        grouped.setdefault(e.supplement_id, []).append(
            _Stored(e.id, e.kind, _utc(e.recorded_at), e)
        )
    return grouped


def _read_entry(cipher: FamilyCipher, row: SupplementStockEvent) -> tuple[float, str | None]:
    """A ledger row's quantity and the unit it was recorded in (one Tier-1 JSON
    object, ``{"quantity", "unit"}``). A row written before the unit was stored holds a bare
    number (dev and demo databases, and backups taken then) and has no unit: None, which the
    caller reads as the item's current unit."""
    stored = json.loads(
        cipher.decrypt_str(row.quantity_ciphertext, context=row.aad_context("quantity_ciphertext"))
    )
    if isinstance(stored, dict):
        return float(stored["quantity"]), str(stored["unit"])
    return float(stored), None


def unit_now(payload: Mapping[str, Any]) -> str:
    """An item's supply unit now, from its decrypted payload: what a ledger row stored without a
    unit reads as. ``DEFAULT_UNIT`` while tracking is off (the settings are cleared)."""
    settings = settings_from_payload(payload.get("supply"))
    return DEFAULT_UNIT if settings is None else settings.unit


# One microsecond, the resolution of every stored instant.
_MICROSECOND = datetime.timedelta(microseconds=1)


def _size_index(sizes: Sequence[LedgerEntry]) -> ColumnElement[int]:
    """SQL: which of ``sizes`` (one item's dose sizes, in ledger order) was in force when a dose
    was recorded, as ``per_dose_at`` decides it: the number of sizes after the first recorded at
    or before the dose's ``created_at``, so 0 before the second size (the earliest applies even
    to a dose before it). "At or before" is "after the instant less one microsecond", which also
    holds where SQLite compares a second-resolution default against a microsecond bound."""
    index: ColumnElement[int] = literal(0)
    for e in sizes[1:]:
        index = index + case(
            (SupplementIntake.created_at > e.recorded_at - _MICROSECOND, 1), else_=0
        )
    return index


def _regimen_dose(payload: Mapping[str, Any]) -> tuple[float | None, str | None]:
    """The regimen's dose and unit as ``intake_use`` scales a recorded amount by them: a finite
    number and a string, else None. A payload a hand-edited archive wrote (``"dose": "500"``)
    must not fail every regimen read of the family (``"500" > 0``), nor ``true`` scale a
    recorded "250 mg" into 250 usual doses."""
    dose, unit = payload.get("dose"), payload.get("dose_unit")
    number = (
        float(dose)
        if isinstance(dose, (int, float)) and not isinstance(dose, bool) and math.isfinite(dose)
        else None
    )
    return number, unit if isinstance(unit, str) else None


def _dose_text(cipher: FamilyCipher, intake: SupplementIntake) -> str | None:
    if intake.dose_ciphertext is None:
        return None
    return cipher.decrypt(
        intake.dose_ciphertext, context=intake.aad_context("dose_ciphertext")
    ).decode()


async def supply_by_supplement(
    session: AsyncSession,
    cipher: FamilyCipher,
    rows: Sequence[tuple[Supplement, dict[str, Any]]],
    *,
    schedules: Mapping[uuid.UUID, DoseSchedule],
    days: Mapping[uuid.UUID, datetime.date],
    count_days_zone: Mapping[uuid.UUID, str | None],
    doses_today: Mapping[uuid.UUID, int],
    course_complete: Mapping[uuid.UUID, bool],
) -> dict[uuid.UUID, SupplyOut]:
    """The supply of every tracked item among ``rows`` (item, decrypted payload), keyed by item;
    an untracked item has no entry. The mappings are per item: its effective schedule, its
    schedule day, the zone its counts are dated in (``count_day_zone``), today's logged doses
    and whether it is a completed course.

    Batched, never per row, and never per dose: one query for every ledger row of the
    tracked items, one aggregate COUNT of the doses in each item's ``D`` that carry no recorded
    dose (grouped by the dose size in force when each was recorded), and one read of the few
    doses in ``D`` that do carry one. Only the latest count, the refills after it and the dose
    sizes are decrypted, and a recorded dose only for an intake in ``D``. So the cost does not
    grow with the doses logged as prescribed since the latest count, which only a count resets
    (a refill does not)."""
    tracked: dict[uuid.UUID, tuple[Supplement, dict[str, Any], SupplySettings]] = {}
    for supp, payload in rows:
        settings = settings_from_payload(payload.get("supply"))
        if supp.tracks_supply and settings is not None:
            tracked[supp.id] = (supp, payload, settings)
    if not tracked:
        return {}
    ledgers = await _ledgers(session, {s.family_id for s, _, _ in tracked.values()}, tracked)
    counts = {sid: latest_count(ledgers.get(sid, [])) for sid in tracked}
    # Each counted item's D, known before any dose is read: recorded after its latest
    # count and not dated before the count's day. And its dose sizes, in ledger order.
    windows = {
        sid: (c.recorded_at, local_today(count_days_zone[sid], c.recorded_at))
        for sid, c in counts.items()
        if c is not None
    }
    sizes_of = {
        sid: sorted((e for e in ledgers.get(sid, []) if e.kind == "dose_size"), key=_ledger_order)
        for sid in windows
    }
    usual_of: dict[uuid.UUID, dict[int, int]] = {}
    dosed_of: dict[uuid.UUID, list[SupplementIntake]] = {}
    if windows:
        in_d = or_(
            *(
                and_(
                    SupplementIntake.supplement_id == sid,
                    SupplementIntake.created_at > counted_at,
                    or_(
                        SupplementIntake.taken_on >= count_day,
                        SupplementIntake.taken_at >= counted_at,
                    ),
                )
                for sid, (counted_at, count_day) in windows.items()
            )
        )
        # The doses taken as prescribed, counted per (item, dose size in force), never read.
        plain = (
            select(
                SupplementIntake.supplement_id.label("sid"),
                case(
                    *(
                        (SupplementIntake.supplement_id == sid, _size_index(sizes_of[sid]))
                        for sid in windows
                    ),
                    else_=0,
                ).label("size"),
            )
            .where(SupplementIntake.dose_ciphertext.is_(None), in_d)
            .subquery()
        )
        for sid, size, n in await session.execute(
            select(plain.c.sid, plain.c.size, func.count()).group_by(plain.c.sid, plain.c.size)
        ):
            usual_of.setdefault(sid, {})[int(size)] = int(n)
        # The doses with a recorded dose: only those rows, only the columns the derivation
        # reads. A row cached before a key rotation must not keep its old ciphertext.
        for intake in await session.scalars(
            select(SupplementIntake)
            .options(
                load_only(
                    SupplementIntake.supplement_id,
                    SupplementIntake.created_at,
                    SupplementIntake.taken_on,
                    SupplementIntake.taken_at,
                    SupplementIntake.dose_ciphertext,
                )
            )
            .where(SupplementIntake.dose_ciphertext.is_not(None), in_d)
            .execution_options(populate_existing=True)
        ):
            dosed_of.setdefault(intake.supplement_id, []).append(intake)

    out: dict[uuid.UUID, SupplyOut] = {}
    for sid, (supp, payload, settings) in tracked.items():
        ledger, count = ledgers.get(sid, []), counts[sid]
        quantity = None
        if count is not None:
            count_day = windows[sid][1]
            events = []
            unreadable = False
            for e in ledger:
                if (
                    e is count
                    or e.kind == "dose_size"
                    or (e.kind == "refill" and e.recorded_at > count.recorded_at)
                ):
                    try:
                        amount, unit = _read_entry(cipher, e.row)
                    except PrivateSlotUnavailableError:
                        if cipher._dk_private is None:
                            unreadable = True
                            break
                        raise
                    events.append(Event(e.id, e.kind, amount, e.recorded_at, unit or settings.unit))
            if unreadable:
                continue
            amount_of = {e.id: e.quantity for e in events}
            sizes = [amount_of[e.id] for e in sizes_of[sid]]
            dose, dose_unit = _regimen_dose(payload)
            intakes_list = []
            for i in dosed_of.get(sid, []):
                try:
                    intakes_list.append(
                        Intake(
                            _utc(i.created_at),
                            i.taken_on,
                            _dose_text(cipher, i),
                            _utc(i.taken_at) if i.taken_at else None,
                        )
                    )
                except PrivateSlotUnavailableError:
                    if cipher._dk_private is None:
                        unreadable = True
                        break
                    raise
            if unreadable:
                continue
            quantity = on_hand(
                settings,
                events,
                intakes_list,
                count_day=count_day,
                dose=dose,
                dose_unit=dose_unit,
                # Bracket k is the k-th dose size (the earliest before the first; the setting
                # when there is none), exactly as ``per_dose_at`` charges a listed dose.
                usual_doses=[
                    (sizes[k] if sizes else settings.per_dose, n)
                    for k, n in usual_of.get(sid, {}).items()
                ],
            )
        projection = project(
            settings,
            quantity,
            schedule=schedules[sid],
            today=days[sid],
            doses_today=doses_today[sid],
            active=supp.active,
            course_complete=course_complete[sid],
            is_course=supp.is_course,
            started_on=supp.started_on,
            ended_on=supp.ended_on,
            last_count=count,
            last_refill=max(
                (e for e in ledger if e.kind == "refill"), key=_ledger_order, default=None
            ),
        )
        out[sid] = SupplyOut(**dataclasses.asdict(projection))
    return out


async def _database_now(session: AsyncSession) -> datetime.datetime:
    """The database clock, which also stamps ``SupplementIntake.created_at``: a count
    and the doses logged after it must be ordered on ONE clock, or an app clock running ahead
    would hide the doses logged in that gap (an alert that comes late). On PostgreSQL this is
    the transaction's start, as an intake's is."""
    return _utc((await session.execute(select(func.now()))).scalar_one())


async def _write_event(
    session: AsyncSession,
    supp: Supplement,
    kind: str,
    quantity: float,
    cipher: FamilyCipher,
    recorded_at: datetime.datetime,
    *,
    unit: str,
) -> SupplementStockEvent:
    """Append one ledger row, its quantity and the supply ``unit`` in force
    encrypted together under ``supplement_stock_event:<id>``. The caller holds the family's
    write lock and cipher, and passes ``_database_now``."""
    event = SupplementStockEvent(
        family_id=supp.family_id,
        supplement_id=supp.id,
        member_id=supp.member_id,
        kind=kind,
        recorded_at=recorded_at,
        quantity_ciphertext=b"",
    )
    session.add(event)
    await session.flush()
    event.quantity_ciphertext = cipher.encrypt_str(
        json.dumps({"quantity": _q(quantity), "unit": unit}),
        context=event.aad_context("quantity_ciphertext"),
        private=bool(supp.exclude_from_processing),
    )
    return event


def check_supply(supply: SupplyIn, stored: SupplySettings | None) -> None:
    """422 ``supply_count_required`` when a settings write needs a count it lacks: to start
    tracking (``stored`` None) or to change the unit."""
    if supply.on_hand is None and (stored is None or supply.unit != stored.unit):
        raise HTTPException(http_status.HTTP_422_UNPROCESSABLE_CONTENT, SUPPLY_COUNT_REQUIRED)


async def apply_supply_settings(
    session: AsyncSession,
    *,
    supp: Supplement,
    payload: dict[str, Any],
    supply: SupplyIn | None,
    explicit_null: bool,
    cipher: FamilyCipher,
) -> bool:
    """Apply a create/update's ``supply`` to the decrypted ``payload`` and the item's
    ``tracks_supply``; the caller re-encrypts the payload and audits the write. Returns whether
    the item's open supply alerts must be cleared (something changed).

    - ``None`` and not ``explicit_null`` (omitted): nothing.
    - explicit null: tracking stops; the ledger is kept as history.
    - an object while untracked: tracking starts, which needs ``on_hand``.
    - an object while tracked: it replaces every stored setting; a ``unit`` change
      needs ``on_hand``.

    A null or omitted setting takes its default: ``warn_days`` 7, ``warn_left`` 5 × ``per_dose``,
    and ``pack_size`` the first count when tracking starts (none for 0), else none.

    Starting or changing ``per_dose`` writes a ``dose_size`` event; ``on_hand`` writes a
    ``count`` at the same instant, read once from the database clock. Both carry
    the new unit, so a count that changed it is never removable."""
    if supply is None:
        if not explicit_null:
            return False
        payload.pop("supply", None)
        supp.tracks_supply = False
        return True
    stored = settings_from_payload(payload.get("supply")) if supp.tracks_supply else None
    check_supply(supply, stored)
    per_dose = _q(supply.per_dose)
    if supply.pack_size is not None:
        pack_size: float | None = _q(supply.pack_size)
    elif stored is None:
        pack_size = _q(supply.on_hand or 0) or None
    else:
        pack_size = None
    warn_left = WARN_LEFT_DOSES * per_dose if supply.warn_left is None else supply.warn_left
    settings = {
        "unit": supply.unit,
        "per_dose": per_dose,
        "pack_size": pack_size,
        "warn_days": supply.warn_days,
        "warn_left": _q(warn_left),
    }
    payload["supply"] = settings
    supp.tracks_supply = True
    writes = [("dose_size", per_dose)] if stored is None or per_dose != stored.per_dose else []
    if supply.on_hand is not None:
        writes.append(("count", supply.on_hand))
    if writes:
        recorded_at = await _database_now(session)
        for kind, quantity in writes:
            await _write_event(session, supp, kind, quantity, cipher, recorded_at, unit=supply.unit)
    return stored != settings_from_payload(settings) or supply.on_hand is not None


async def record_stock_event(
    session: AsyncSession,
    *,
    supp: Supplement,
    kind: str,
    quantity: float,
    principal: Principal,
    cipher: FamilyCipher,
) -> SupplementStockEvent:
    """A person's ``refill`` or ``count`` in the item's current unit,
    stamped by the database clock; 409 ``supply_not_tracked`` while tracking is
    off. ``cipher`` is the family's write cipher. Clearing the item's alerts is the caller's."""
    from app.security.locks import acquire_family_crypto_lock
    from app.services.supplement import decrypt_payload

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    # The item as it stands under the lock, as update_supplement and log_intake read it: a row
    # the caller loaded earlier may predate a key rotation (its payload no longer decrypts) or
    # a stop (tracking off). Flush first so a payload written in this transaction survives.
    await session.flush([supp])
    await session.refresh(supp)
    if not supp.tracks_supply:
        raise HTTPException(http_status.HTTP_409_CONFLICT, SUPPLY_NOT_TRACKED)
    event = await _write_event(
        session,
        supp,
        kind,
        quantity,
        cipher,
        await _database_now(session),
        unit=unit_now(decrypt_payload(cipher, supp)),
    )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_update,
        family_id=supp.family_id,
        resource=str(supp.id),
    )
    return event


@dataclass(frozen=True)
class _Entry:
    """A ledger entry's Tier-0 columns and its decrypted unit: what ``removable_ids`` reads."""

    id: uuid.UUID
    kind: str
    recorded_at: datetime.datetime
    unit: str


def _item_ledger(supp: Supplement, *columns: Any) -> Select[Any]:
    """A select over one item's ledger rows only (family and item filtered)."""
    return select(*columns).where(
        SupplementStockEvent.family_id == supp.family_id,
        SupplementStockEvent.supplement_id == supp.id,
    )


# Ledger order (``_ledger_order``), newest first.
_NEWEST_FIRST = (SupplementStockEvent.recorded_at.desc(), SupplementStockEvent.id.desc())


async def _first(session: AsyncSession, query: Select[Any]) -> _Stored | None:
    # A row cached before a key rotation must not keep its old ciphertext.
    e = await session.scalar(query.limit(1).execution_options(populate_existing=True))
    return None if e is None else _Stored(e.id, e.kind, _utc(e.recorded_at), e)


def _newest_first(supp: Supplement) -> Select[Any]:
    return _item_ledger(supp, SupplementStockEvent).order_by(*_NEWEST_FIRST)


async def _latest_count_row(session: AsyncSession, supp: Supplement) -> _Stored | None:
    """The item's latest ``count`` or ``rebase`` (``latest_count``): one bounded read."""
    return await _first(
        session, _newest_first(supp).where(SupplementStockEvent.kind.in_(COUNT_KINDS))
    )


def _decrypt_entries(
    cipher: FamilyCipher, supp: Supplement, entries: Sequence[_Stored]
) -> dict[uuid.UUID, tuple[float, str]]:
    """Each entry's quantity and unit, each entry decrypted once. A row stored without a unit
    reads as the item's current unit; the item's payload is decrypted only when there is one."""
    from app.services.supplement import decrypt_payload

    read = {e.id: _read_entry(cipher, e.row) for e in {e.id: e for e in entries}.values()}
    current = (
        unit_now(decrypt_payload(cipher, supp))
        if any(unit is None for _, unit in read.values())
        else DEFAULT_UNIT
    )
    return {eid: (quantity, unit or current) for eid, (quantity, unit) in read.items()}


async def _latest_count_changes_unit(
    session: AsyncSession,
    supp: Supplement,
    latest: _Stored,
    cipher: FamilyCipher,
    known: Mapping[uuid.UUID, tuple[float, str]] | None = None,
) -> bool:
    """``changes_unit`` for the item's latest count, the one entry whose removability needs units.
    Two more bounded reads, the entry recorded before it and the count or rebase
    before it, and only those three entries decrypted, less any already ``known``. A row stored
    without a unit reads as the item's current unit (``_decrypt_entries``): never as a match for
    any unit."""
    at = latest.row.recorded_at
    before = await _first(session, _newest_first(supp).where(SupplementStockEvent.recorded_at < at))
    previous = await _first(
        session,
        _newest_first(supp).where(
            SupplementStockEvent.kind.in_(COUNT_KINDS),
            or_(
                SupplementStockEvent.recorded_at < at,
                and_(SupplementStockEvent.recorded_at == at, SupplementStockEvent.id < latest.id),
            ),
        ),
    )
    rows = [e for e in (latest, before, previous) if e is not None]
    known = known or {}
    read = {**known, **_decrypt_entries(cipher, supp, [e for e in rows if e.id not in known])}
    entries = [_Entry(e.id, e.kind, e.recorded_at, read[e.id][1]) for e in rows]
    return changes_unit(entries, entries[0])


async def delete_stock_event(
    session: AsyncSession, *, supp: Supplement, event_id: uuid.UUID, principal: Principal
) -> None:
    """Remove the latest ``count``, unless it changed the unit, or a ``refill``
    recorded after it (``removable_ids``): 404 for an entry that is not this item's, 409
    ``supply_event_locked`` for any other entry.

    Tier-0 decides every entry but the latest count, from two bounded reads (the entry, and the
    latest count or rebase) with no key unwrapped. Only when the entry IS the latest count does
    this open the family's write boundary (audited) for ``_latest_count_changes_unit``: two more
    bounded reads, and three entries decrypted, plus the item's payload when one of them was
    stored without a unit. ``removable_ids`` over those decides the entry exactly as over the
    whole ledger."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    target = await _first(
        session, _item_ledger(supp, SupplementStockEvent).where(SupplementStockEvent.id == event_id)
    )
    if target is None:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "stock entry not found")
    latest = await _latest_count_row(session, supp)
    # Units decide only the latest count's own removal; unread, they keep it (fail closed).
    unit_change = True
    if latest is not None and latest.kind == "count" and latest.id == event_id:
        async with open_family_cipher(
            session, supp.family_id, principal, reason="remove supply entry"
        ) as cipher:
            unit_change = await _latest_count_changes_unit(session, supp, latest, cipher)
    entries = [target, *([latest] if latest else [])]
    if event_id not in removable_ids(entries, unit_change=unit_change):
        raise HTTPException(http_status.HTTP_409_CONFLICT, SUPPLY_EVENT_LOCKED)
    await session.execute(
        delete(SupplementStockEvent).where(
            SupplementStockEvent.family_id == supp.family_id,
            SupplementStockEvent.supplement_id == supp.id,
            SupplementStockEvent.id == event_id,
        )
    )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_update,
        family_id=supp.family_id,
        resource=str(supp.id),
    )


async def list_stock_events(
    session: AsyncSession,
    *,
    supp: Supplement,
    cipher: FamilyCipher,
    principal: Principal,
    limit: int = 100,
) -> list[StockEventOut]:
    """The ``limit`` newest ledger entries, newest first, each in the unit it was recorded in. Two
    bounded reads and only the shown entries decrypted, plus the item's
    payload when one of them was stored without a unit. When the latest count is shown, its
    removability also needs ``_latest_count_changes_unit``: two more reads, and the entry before
    it and the count before it decrypted when they are not shown.

    ``removable`` is exactly what ``delete_stock_event`` would accept: the same
    ``removable_ids`` and ``_latest_count_changes_unit`` give the whole-ledger answer for each
    shown entry."""
    rows = await session.scalars(
        _newest_first(supp)
        .limit(limit)
        # A row cached before a key rotation must not keep its old ciphertext.
        .execution_options(populate_existing=True)
    )
    shown = [_Stored(e.id, e.kind, _utc(e.recorded_at), e) for e in rows]
    latest = await _latest_count_row(session, supp)
    read = _decrypt_entries(cipher, supp, shown)
    # Units decide only the latest count's own removal; unread, they keep it (fail closed).
    unit_change = True
    if latest is not None and latest.kind == "count" and latest.id in read:
        unit_change = await _latest_count_changes_unit(session, supp, latest, cipher, read)
    removable = removable_ids([*shown, *([latest] if latest else [])], unit_change=unit_change)
    out = [
        StockEventOut(
            id=e.id,
            kind=e.kind,
            quantity=read[e.id][0],
            unit=read[e.id][1],
            recorded_at=e.recorded_at,
            removable=e.id in removable,
        )
        for e in shown
    ]
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_read,
        family_id=supp.family_id,
        resource=str(supp.id),
    )
    return out


async def clear_supply_alerts(
    session: AsyncSession, family_id: uuid.UUID, supplement_id: uuid.UUID
) -> int:
    """Delete the item's supply alerts, read or not (the next low starts a fresh
    episode). Called on every supply-settings change, stop, privacy flip to private,
    deactivation and delete. Scoped to the item's family too: ``source_record_id`` has no
    foreign key, so the item id alone is not a family boundary."""
    result = await session.execute(
        delete(Notification).where(
            Notification.family_id == family_id,
            Notification.kind.in_(SUPPLY_ALERT_KINDS),
            Notification.source_record_id == supplement_id,
        )
    )
    return cast(CursorResult[Any], result).rowcount


# --- refill alerts -------------------------------------------------------------------

# A refill alert is visible from 09:00 until 21:00 on its item's day basis; one raised
# outside those hours waits for the next 09:00 there, so a phone never buzzes overnight.
ALERT_VISIBLE_FROM = "09:00"
ALERT_VISIBLE_UNTIL = "21:00"


def alert_due_at(zone: str | None, now: datetime.datetime) -> datetime.datetime:
    """When a refill alert raised at ``now`` becomes visible (``Notification.due_at``): ``now``
    itself from 09:00 until before 21:00 local in ``zone`` (UTC when None or unknown), else the
    next 09:00 there. DST-safe (``dose_schedule.due_at``); a UTC instant."""
    now = _utc(now)
    day, tz = local_today(zone, now), zone or "UTC"
    opens = due_at(day, ALERT_VISIBLE_FROM, tz)
    if now < opens:
        return opens
    if now < due_at(day, ALERT_VISIBLE_UNTIL, tz):
        return now
    return due_at(day + datetime.timedelta(days=1), ALERT_VISIBLE_FROM, tz)


def _usable_zone(tz: str | None) -> str | None:
    return tz if tz and is_valid_timezone(tz) else None


async def _owner_zone(session: AsyncSession, family_id: uuid.UUID) -> str | None:
    """The family owner's account zone: the earliest owner's that is a known IANA zone."""
    zones = await session.scalars(
        select(User.timezone)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.family_id == family_id,
            Membership.role == Role.owner,
            User.timezone.is_not(None),
        )
        .order_by(Membership.created_at, Membership.id)
    )
    return next((tz for tz in zones if _usable_zone(tz)), None)


async def _alerted(
    session: AsyncSession, family_id: uuid.UUID, statuses: Mapping[uuid.UUID, str]
) -> set[uuid.UUID]:
    """The items among ``statuses`` (item to ``low``/``out``) that already had their alert this
    supply episode: one of that kind, read or not, or a ``supply_out``, which also blocks a later
    ``supply_low``."""
    rows = await session.execute(
        select(Notification.source_record_id, Notification.kind).where(
            Notification.family_id == family_id,
            Notification.kind.in_(SUPPLY_ALERT_KINDS),
            Notification.source_record_id.in_(list(statuses)),
        )
    )
    return {
        sid
        for sid, kind in rows
        if sid is not None and kind in ("supply_out", f"supply_{statuses[sid]}")
    }


# How long an item the list calls low or out is left alone after a check raised nothing for it
# (its person's day differs from the reader's, say), so a reader's every list does not check it
# again. Short, because a dose logged meanwhile can make the item low on its own day too. Per
# process: item and status to the next check.
_ALERT_RECHECK = datetime.timedelta(minutes=1)
_recheck_at: dict[tuple[uuid.UUID, str], datetime.datetime] = {}
# The list is already read when the check runs, so it gives way to a writer of the family rather
# than hold the answer back. A later read checks again.
_ALERT_LOCK_WAIT_MS = 500


async def items_to_alert(
    session: AsyncSession,
    family_id: uuid.UUID,
    items: Sequence[SupplementOut],
    now: datetime.datetime,
) -> dict[uuid.UUID, str]:
    """The listed items (to ``low`` or ``out``) that may need an alert raised: not private, not
    alerted this episode and not checked in the last minute. No query unless one is low."""
    statuses = {
        i.id: i.supply.status
        for i in items
        if i.supply is not None
        and i.supply.status in ("low", "out")
        and not i.exclude_from_processing
        and _recheck_at.get((i.id, i.supply.status), now) <= now
    }
    if not statuses:
        return {}
    alerted = await _alerted(session, family_id, statuses)
    return {sid: status for sid, status in statuses.items() if sid not in alerted}


async def raise_supply_alerts(
    session: AsyncSession,
    family_id: uuid.UUID,
    due: Mapping[uuid.UUID, str],
    now: datetime.datetime,
    principal: Principal,
) -> list[Notification]:
    """``find_supply_alerts`` for a request whose list showed the ``due`` items, committed.

    No job holds the keys of a family whose keys live on its devices, so the alerts are judged
    while a member reads the regimen, with the keys that request carries. The list is only the
    hint: it was read in the reader's time zone and in a transaction that has ended.

    Call it in a fresh transaction; it raises when the family stays busy. One request per family
    checks at a time, and another that comes meanwhile leaves it to that one. That takes a lock of
    its own: the family's exclusive lock would wait for, or give way to, every other read of the
    family."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text(f"SET LOCAL lock_timeout = {_ALERT_LOCK_WAIT_MS}"))
        if not await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"dm_supply_alerts:{family_id}"},
        ):
            return []
    created = await find_supply_alerts(session, family_id, now, principal)
    await session.flush()
    # Only an item the check found nothing wrong with waits. One that has its alert must not: a
    # small refill deletes the alert, and the next read raises a new one.
    alerted = await _alerted(session, family_id, due)
    await session.commit()
    for key in [key for key, at in _recheck_at.items() if at <= now]:
        del _recheck_at[key]
    _recheck_at.update(
        {item: now + _ALERT_RECHECK for item in due.items() if item[0] not in alerted}
    )
    return created


async def find_supply_alerts(
    session: AsyncSession,
    family_id: uuid.UUID,
    now: datetime.datetime,
    principal: Principal,
) -> list[Notification]:
    """Raise ``supply_low`` / ``supply_out`` for the family's tracked items that are low or
    out on their own day at ``now``. Returns the notifications added (the caller commits).

    - Candidates come from ONE Tier-0 query: active, tracked, a living person, eligible for
      processing (``source_predicate`` drops a "Keep private" item) and not a completed course.
      A family without one returns before any key is unwrapped.
    - Each item's day (and the day its counts are dated in) is its schedule's zone; a zoneless
      schedule reads its person's login zone, else the family owner's, else UTC.
    - One alert per kind per item per supply episode: any alert of that kind for
      the item, read or not, blocks another, and a ``supply_out`` also blocks a later
      ``supply_low`` (deleting a dose can lift an item from out to low). Every stock write and
      supply-settings change deletes the item's alerts, so the next low starts afresh. A new
      ``supply_out`` removes the item's UNREAD ``supply_low``.
    - Family-shared (no ``user_id``) and textless: ``source_record_id`` is the item. Visible at
      ``alert_due_at`` (civil hours on the item's day basis), dated its local day."""
    from app.security.locks import acquire_family_crypto_read_lock
    from app.services.private_egress import source_predicate
    from app.services.supplement import course_complete, decrypt_payload, regimen_schedules

    now = _utc(now)
    # The family's read snapshot comes first (no key, no KMS): a stock write, settings change
    # or privacy flip takes the writer lock to clear alerts, so it waits for this scan's commit
    # and then clears whatever it raised; nothing is raised from a read older than it.
    await acquire_family_crypto_read_lock(session, family_id)
    candidates = (
        await session.execute(
            select(Supplement, User.timezone)
            .options(defer(Supplement.payload_ciphertext))
            .join(FamilyMember, FamilyMember.id == Supplement.member_id)
            .outerjoin(User, User.id == FamilyMember.user_id)
            .where(
                Supplement.family_id == family_id,
                Supplement.active.is_(True),
                Supplement.tracks_supply.is_(True),
                FamilyMember.is_deceased.is_(False),
                source_predicate("supplements", family_id=family_id),
                # Every zone's date is at most a day behind UTC's, so this only pre-filters
                # completed courses; each is judged on its own day below.
                or_(
                    Supplement.is_course.is_(False),
                    Supplement.ended_on.is_(None),
                    Supplement.ended_on >= now.date() - datetime.timedelta(days=1),
                ),
            )
        )
    ).all()
    if not candidates:
        return []
    schedules, _, _, _ = await regimen_schedules(session, [s for s, _ in candidates], now.date())
    owner_zone: str | None = None
    owner_read = False
    zone_of: dict[uuid.UUID, str | None] = {}
    day_of: dict[uuid.UUID, datetime.date] = {}
    live: list[Supplement] = []
    for supp, login_zone in candidates:
        fallback = _usable_zone(login_zone)
        if fallback is None and not schedules[supp.id].tz and not owner_read:
            owner_zone, owner_read = await _owner_zone(session, family_id), True
        zone = count_day_zone(schedules[supp.id], fallback or owner_zone)
        day = local_today(zone, now)
        if course_complete(supp, day):
            continue
        zone_of[supp.id], day_of[supp.id] = zone, day
        live.append(supp)
    if not live:
        return []
    # Today's logged doses on each item's own day: the count SupplementOut.doses_today carries.
    doses_today = dict.fromkeys(day_of, 0)
    for sid, taken_on, n in (
        await session.execute(
            select(SupplementIntake.supplement_id, SupplementIntake.taken_on, func.count())
            .where(
                SupplementIntake.family_id == family_id,
                SupplementIntake.supplement_id.in_(list(day_of)),
                SupplementIntake.taken_on.in_(list(set(day_of.values()))),
            )
            .group_by(SupplementIntake.supplement_id, SupplementIntake.taken_on)
        )
    ).all():
        if taken_on == day_of[sid]:
            doses_today[sid] = n

    async with open_family_cipher(
        session, family_id, principal, reason=AUDIT_FIXED_REASON, for_write=False
    ) as cipher:
        # The candidates were read without their payload; load it now that it is needed. The
        # privacy predicate is applied again, so an item that turned private (or whose person or
        # family is now pending erasure) since the candidate read is never decrypted, whatever
        # lock its change took; one deleted meanwhile simply drops out too.
        loaded = await session.scalars(
            select(Supplement)
            .where(
                Supplement.family_id == family_id,
                Supplement.id.in_(list(day_of)),
                source_predicate("supplements", family_id=family_id),
            )
            .execution_options(populate_existing=True)
        )
        present = {s.id for s in loaded}
        live = [s for s in live if s.id in present]
        supply = await supply_by_supplement(
            session,
            cipher,
            [(s, decrypt_payload(cipher, s)) for s in live],
            schedules=schedules,
            days=day_of,
            count_days_zone=zone_of,
            doses_today=doses_today,
            course_complete=dict.fromkeys(day_of, False),
        )
    alerting = {sid: out.status for sid, out in supply.items() if out.status in ("low", "out")}
    if not alerting:
        return []
    alerted = await _alerted(session, family_id, alerting)
    member_of = {s.id: s.member_id for s in live}
    created: list[Notification] = []
    for sid, status in alerting.items():
        if sid in alerted:
            continue
        alert = Notification(
            family_id=family_id,
            kind="supply_out" if status == "out" else "supply_low",
            member_id=member_of[sid],
            source_record_id=sid,
            due_on=day_of[sid],
            due_at=alert_due_at(zone_of[sid], now),
        )
        session.add(alert)
        created.append(alert)
    replaced = [a.source_record_id for a in created if a.kind == "supply_out"]
    if replaced:
        await session.execute(
            delete(Notification).where(
                Notification.family_id == family_id,
                Notification.kind == "supply_low",
                Notification.source_record_id.in_(replaced),
                Notification.read_at.is_(None),
            )
        )
    if created:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.reminder_create,
            family_id=family_id,
            reason=AUDIT_FIXED_REASON,
        )
    return created
