"""The supply derivation, `app/services/supply.py`.

Pure functions, no database: on hand from the ledger and the intakes, recorded amounts,
what may be removed, and the projection with the ruling's status order.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path

import pytest

from app.schemas import DoseSchedule
from app.services import supply
from app.services.supply import Event, Intake, SupplySettings

TODAY = dt.date(2026, 11, 13)  # a Friday
T = dt.datetime(2026, 11, 13, 10, 0, tzinfo=dt.UTC)
MINUTE = dt.timedelta(minutes=1)
HOUR = dt.timedelta(hours=1)
DAY = dt.timedelta(days=1)
FIXTURE = Path(__file__).parent / "fixtures" / "medication_supply_v1.json"

TABLET = SupplySettings(unit="tablet", per_dose=1.0, pack_size=30.0, warn_days=7, warn_left=5.0)


def ev(kind: str, quantity: float, at: dt.datetime, unit: str = "tablet") -> Event:
    return Event(id=uuid.uuid4(), kind=kind, quantity=quantity, recorded_at=at, unit=unit)


def intake(created_at: dt.datetime, taken_on: dt.date = TODAY, dose: str | None = None) -> Intake:
    return Intake(created_at=created_at, taken_on=taken_on, dose_text=dose)


def on_hand(events, intakes, settings=TABLET, count_day=TODAY, dose=None, dose_unit=None):
    return supply.on_hand(
        settings, events, intakes, count_day=count_day, dose=dose, dose_unit=dose_unit
    )


def removable(events):
    """``removable_ids`` with the latest count's units read, as GET and DELETE decide it."""
    count = supply.latest_count(events)
    unit_change = count is not None and supply.changes_unit(events, count)
    return supply.removable_ids(events, unit_change=unit_change)


def S(**kw) -> DoseSchedule:
    kw.setdefault("anchor_date", dt.date(2026, 9, 7))
    kw.setdefault("slots", [{"time": None, "label": None}])
    return DoseSchedule(**kw)


DAILY = S(pattern="daily")


def project(on_hand, *, settings=TABLET, schedule=DAILY, **kw):
    args = {
        "schedule": schedule,
        "today": TODAY,
        "doses_today": 0,
        "active": True,
        "course_complete": False,
        "is_course": False,
        "started_on": None,
        "ended_on": None,
        "last_count": None,
        "last_refill": None,
    }
    args.update(kw)
    return supply.project(settings, on_hand, **args)


# --- the units constant mirrors the copy fixture -----------------------------------------


def test_units_match_the_copy_fixture():
    fixture = json.loads(FIXTURE.read_text())
    assert list(supply.SUPPLY_UNITS) == fixture["unit_order"]
    assert {u: list(labels) for u, labels in supply.SUPPLY_UNIT_LABELS.items()} == fixture["units"]


def test_every_supply_out_field_is_required_in_the_contract():
    # The server always sends every field (`Projection`, field for field); a default would make
    # one optional in openapi.json and in every client's generated type.
    from app.schemas import SupplyOut

    schema = SupplyOut.model_json_schema(mode="serialization")
    assert set(schema["required"]) == set(SupplyOut.model_fields)


# --- settings ----------------------------------------------------------------------------


def test_settings_from_payload():
    assert supply.settings_from_payload(None) is None
    assert supply.settings_from_payload(
        {"unit": "ml", "per_dose": 2.5, "pack_size": 100.0, "warn_days": 3, "warn_left": 10.0}
    ) == SupplySettings(unit="ml", per_dose=2.5, pack_size=100.0, warn_days=3, warn_left=10.0)
    # Missing keys take the defaults; warn_left defaults to 5 × per_dose.
    assert supply.settings_from_payload({"unit": "puff", "per_dose": 2}) == SupplySettings(
        unit="puff", per_dose=2.0, pack_size=None, warn_days=7, warn_left=10.0
    )
    assert supply.settings_from_payload({}) == SupplySettings(
        unit="dose", per_dose=1.0, pack_size=None, warn_days=7, warn_left=5.0
    )


# --- recorded amounts --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1000 mg", (1000.0, "mg")),
        ("250 mg (half dose)", (250.0, "mg")),
        ("2 tablets", (2.0, "tablets")),
        ("0,5 ml", (0.5, "ml")),
        ("half dose", None),
        ("2 × half dose", None),
        ("1e3 mg", None),
        ("-1 mg", None),
        ("0 mg", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_recorded_amount(text, expected):
    assert supply.parse_recorded_amount(text) == expected


@pytest.mark.parametrize(
    ("dose_text", "use"),
    [
        (None, 1),
        ("1000 mg", 2),
        ("250 mg (half dose)", 0.5),
        ("2 tablets", 2),
        ("1 tablet", 1),
        ("5 ml", 1),
        ("half dose", 1),
    ],
)
def test_intake_use(dose_text, use):
    i = intake(T, dose=dose_text)
    assert supply.intake_use(i, 1.0, "tablet", 500.0, "mg") == use


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A non-zero 1-3 digit integer part, a separator, exactly three digits.
        ("1,000 mg", None),
        ("1.000 mg", None),
        ("12,500 mg", None),
        ("+1,000 mg", None),
        ("0,125 mg", (0.125, "mg")),
        ("0.125 mg", (0.125, "mg")),
        ("2,5 mg", (2.5, "mg")),
        ("12.25 mg", (12.25, "mg")),
        ("1000 mg", (1000.0, "mg")),
        ("1,0005 mg", (1.0005, "mg")),
        ("1234,500 mg", (1234.5, "mg")),
    ],
)
def test_parse_recorded_amount_ambiguous_separator(text, expected):
    assert supply.parse_recorded_amount(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The unit ends only where no Unicode letter or digit follows.
        ("1 gélule", None),
        ("2 cápsulas", None),
        ("2 comprimés", None),
        ("1 ge\u0301lule", None),  # decomposed: "e" + COMBINING ACUTE ACCENT
        ("500 µg", (500.0, "µg")),  # MICRO SIGN
        ("500 μg", (500.0, "μg")),  # GREEK SMALL LETTER MU
        ("5 ml, after food", (5.0, "ml")),
    ],
)
def test_parse_recorded_amount_unicode_unit_boundary(text, expected):
    assert supply.parse_recorded_amount(text) == expected


def test_intake_use_ambiguous_separator_counts_one_usual_dose():
    assert supply.intake_use(intake(T, dose="1,000 mg"), 1.0, "tablet", 1000.0, "mg") == 1


def test_intake_use_without_a_regimen_dose_counts_one_usual_dose():
    assert supply.intake_use(intake(T, dose="1000 mg"), 1.0, "tablet", None, "mg") == 1


def test_intake_use_compares_units_case_insensitively():
    assert supply.intake_use(intake(T, dose="1000 MG"), 1.0, "tablet", 500.0, " mg ") == 2
    assert supply.intake_use(intake(T, dose="3 Tablets"), 1.0, "tablet", 500.0, "mg") == 3


# --- on hand ------------------------------------------------------------------------


def test_dose_logged_before_count_is_not_subtracted():
    assert on_hand([ev("count", 30, T)], [intake(T - MINUTE)]) == 30


def test_backfill_before_count_day_is_not_subtracted():
    assert on_hand([ev("count", 30, T)], [intake(T + HOUR, TODAY - DAY)]) == 30


def test_late_same_day_arrival_is_subtracted():
    assert on_hand([ev("count", 30, T)], [intake(T + HOUR, TODAY)]) == 29


def test_offline_replay_after_count_subtracts():
    # A dose taken before the count on another device, replayed after it: the server's
    # created_at is what counts, never the client's taken_at.
    assert on_hand([ev("count", 30, T)], [intake(T + 3 * HOUR, TODAY)]) == 29


def test_a_dose_taken_after_the_count_counts_whatever_its_day():
    # Counted and taken on the 12th in Los Angeles; after a move the count reads as the 13th.
    moved = Intake(T + HOUR, TODAY - DAY, None, taken_at=T + HOUR)
    assert on_hand([ev("count", 30, T)], [moved]) == 29
    # One taken before the count and sent after it with an earlier day was already counted.
    late = Intake(T + HOUR, TODAY - DAY, None, taken_at=T - HOUR)
    assert on_hand([ev("count", 30, T)], [late]) == 30


def test_refills_after_count_add_and_before_do_not():
    events = [ev("refill", 90, T - DAY), ev("count", 30, T), ev("refill", 60, T + DAY)]
    assert on_hand(events, []) == 90


def test_deleted_latest_count_falls_back_to_previous():
    t1, t2 = T - 2 * DAY, T
    first, second = ev("count", 30, t1), ev("count", 10, t2)
    intakes = [intake(t1 + HOUR, (t1 + HOUR).date())]
    assert on_hand([first, second], intakes, count_day=t2.date()) == 10
    assert on_hand([first], intakes, count_day=t1.date()) == 29


def test_deleted_intake_after_count_restores_it():
    count = ev("count", 30, T)
    assert on_hand([count], [intake(T + HOUR), intake(T + 2 * HOUR)]) == 28
    assert on_hand([count], [intake(T + 2 * HOUR)]) == 29


def test_dose_size_change_charges_each_intake_at_its_own_size():
    t0, t1, t2, t3 = T, T + HOUR, T + 2 * HOUR, T + 3 * HOUR
    events = [ev("dose_size", 1, t0), ev("count", 30, t0), ev("dose_size", 2, t2)]
    assert on_hand(events, [intake(t1), intake(t3)]) == 27
    assert on_hand(events[::-1], [intake(t3), intake(t1)]) == 27  # ledger order, not list order
    # Deleting the dose logged before the change gives back 1, not 2.
    assert on_hand(events, [intake(t3)]) == 28


def test_recorded_amounts_scale_the_dose_size_in_force():
    events = [ev("dose_size", 2, T), ev("count", 30, T)]
    intakes = [intake(T + HOUR, dose="1000 mg"), intake(T + 2 * HOUR, dose="half dose")]
    # 2 × (1000 / 500) + one usual dose of 2.
    assert on_hand(events, intakes, dose=500.0, dose_unit="mg") == 24


def test_counted_usual_doses_subtract_exactly_what_listed_ones_would():
    """The list read COUNTS the doses with no recorded dose per dose size in force
    (``usual_doses``) instead of listing them. Over random ledgers that gives the same number,
    to the last bit, as listing them, and as the plain ``fsum`` of every use."""
    import math
    import random
    from collections import Counter

    rng = random.Random(20261116)  # noqa: S311 (test vectors, not cryptography)
    counted = T - 2 * DAY
    for _ in range(300):
        sizes = [
            ev("dose_size", round(rng.uniform(0.001, 5), 3), counted + i * 6 * HOUR)
            for i in range(rng.randint(1, 4))
        ]
        refills = [
            ev("refill", round(rng.uniform(0.001, 100), 3), counted + rng.randint(1, 2880) * MINUTE)
            for _ in range(rng.randint(0, 3))
        ]
        events = [ev("count", round(rng.uniform(0, 1000), 3), counted), *sizes, *refills]
        doses = [intake(counted + rng.randint(0, 2880) * MINUTE) for _ in range(rng.randint(0, 60))]
        # The doses in D (one recorded at the count's instant is not), at the size in force.
        size_of = [
            supply.per_dose_at(events, i.created_at, TABLET.per_dose)
            for i in doses
            if i.created_at > counted
        ]
        listed = on_hand(events, doses, count_day=counted.date())
        counted_doses = supply.on_hand(
            TABLET,
            events,
            [],
            count_day=counted.date(),
            dose=None,
            dose_unit=None,
            usual_doses=list(Counter(size_of).items()),
        )
        plain = math.fsum(
            [events[0].quantity, *(e.quantity for e in refills), *(-u for u in size_of)]
        )
        assert listed == counted_doses == round(max(0.0, plain), 3)


def test_on_hand_floors_at_zero_and_needs_a_count():
    assert on_hand([ev("count", 1, T)], [intake(T + HOUR), intake(T + 2 * HOUR)]) == 0
    assert on_hand([ev("refill", 30, T)], []) is None
    assert on_hand([], []) is None


def test_intake_recorded_at_the_count_instant_is_not_subtracted():
    assert on_hand([ev("count", 30, T)], [intake(T)]) == 30


def test_refill_recorded_at_the_count_instant_is_neither_added_nor_removable():
    count, refill = ev("count", 30, T), ev("refill", 10, T)
    assert (on_hand([count, refill], []), removable([count, refill])) == (
        30,
        {count.id},
    )


def test_rebase_is_a_count():
    events = [ev("count", 5, T - DAY), ev("rebase", 23, T)]
    assert on_hand(events, [intake(T + HOUR)]) == 22


def test_per_dose_at_falls_back_to_the_earliest_dose_size():
    events = [ev("dose_size", 2, T), ev("dose_size", 3, T + DAY)]
    assert supply.per_dose_at(events, T - DAY, 1.0) == 2
    assert supply.per_dose_at(events, T + HOUR, 1.0) == 2
    assert supply.per_dose_at(events, T + DAY, 1.0) == 3
    assert supply.per_dose_at(events[::-1], T + HOUR, 1.0) == 2  # any order
    assert supply.per_dose_at([], T, 1.5) == 1.5
    # Same instant: the later id is in force.
    low = Event(id=uuid.UUID(int=1), kind="dose_size", quantity=4, recorded_at=T, unit="tablet")
    high = Event(id=uuid.UUID(int=2), kind="dose_size", quantity=5, recorded_at=T, unit="tablet")
    assert supply.per_dose_at([high, low], T, 1.0) == 5


def test_latest_count_breaks_ties_by_id():
    low, high = uuid.UUID(int=1), uuid.UUID(int=2)
    a = Event(id=high, kind="count", quantity=3, recorded_at=T, unit="tablet")
    b = Event(id=low, kind="rebase", quantity=4, recorded_at=T, unit="tablet")
    assert supply.latest_count([a, b, ev("refill", 9, T + DAY)]) == a
    assert supply.latest_count([ev("refill", 9, T)]) is None


def test_removable_ids():
    old_count, old_refill = ev("count", 30, T - 3 * DAY), ev("refill", 30, T - 2 * DAY)
    count, refill = ev("count", 12, T - DAY), ev("refill", 30, T)
    dose_size = ev("dose_size", 1, T + HOUR)
    events = [ev("dose_size", 1, T - 4 * DAY), old_count, old_refill, count, refill, dose_size]
    assert removable(events) == {count.id, refill.id}
    # A rebase is never removable; refills after it are.
    rebase, later = ev("rebase", 23, T + DAY), ev("refill", 30, T + 2 * DAY)
    assert removable([*events, rebase, later]) == {later.id}


# --- A unit change is a locked boundary ----------------------------------------


def test_a_count_that_changed_the_unit_is_not_removable():
    """Removing it would make the tablet count before it current again, read as millilitres."""
    events = [ev("dose_size", 1, T - DAY), ev("count", 30, T - DAY), ev("refill", 30, T - HOUR)]
    changed = ev("count", 100, T, unit="ml")
    assert removable([*events, changed]) == set()
    assert supply.changes_unit([*events, changed], changed)


def test_a_same_unit_latest_count_stays_removable():
    recount = ev("count", 12, T)
    events = [ev("dose_size", 1, T - DAY), ev("count", 30, T - DAY), recount]
    assert removable(events) == {recount.id}
    # The first count ever has nothing before it, so it changed nothing.
    first = ev("count", 30, T)
    assert removable([ev("dose_size", 1, T), first]) == {first.id}


def test_a_refill_after_a_unit_change_count_is_removable():
    changed, refill = ev("count", 100, T, unit="ml"), ev("refill", 50, T + HOUR, unit="ml")
    assert removable([ev("count", 30, T - DAY), changed, refill]) == {refill.id}


def test_a_later_same_unit_count_after_a_unit_change_is_removable_and_back_is_locked():
    changed = ev("count", 100, T, unit="ml")
    recount = ev("count", 80, T + DAY, unit="ml")
    events = [ev("count", 30, T - DAY), changed, recount]
    assert removable(events) == {recount.id}  # removing it leaves the ml count
    back = ev("count", 20, T + 2 * DAY)  # millilitres back to tablets
    assert removable([*events, back]) == set()


def test_a_unit_change_is_judged_against_the_entry_before_its_own_write():
    """A unit change that also sets a new dose size writes both entries at one instant, and
    their order is the ids'. Whichever sorts first, the count is compared with the entry
    recorded before that write, so the new dose size never hides the change."""
    before = ev("count", 30, T - DAY)
    for size_id, count_id in ((1, 2), (2, 1)):
        size = Event(uuid.UUID(int=size_id), "dose_size", 5, T, "ml")
        count = Event(uuid.UUID(int=count_id), "count", 100, T, "ml")
        assert removable([before, size, count]) == set()


def test_a_refill_written_late_under_an_earlier_instant_does_not_unlock_a_unit_change():
    """Each entry is stamped with its transaction's START, so commit order and ledger
    order can disagree: a refill begun before a unit change but written after it carries the new
    unit at an earlier instant, and becomes the entry before the change. The count that removing
    the change would make current is still in the old unit, so the change stays locked."""
    old = ev("count", 30, T - DAY)
    late_refill = ev("refill", 10, T, unit="ml")  # began at T, written after the change
    changed = ev("count", 200, T + MINUTE, unit="ml")  # began a minute later, committed first
    events = [old, late_refill, changed]
    assert supply.changes_unit(events, changed)
    assert removable(events) == set()


def test_a_count_written_late_in_the_new_unit_leaves_the_later_count_removable():
    """Removing the later count makes the late one current, and it is in the same unit."""
    late = ev("count", 25, T, unit="ml")
    changed = ev("count", 200, T + MINUTE, unit="ml")
    assert removable([ev("count", 30, T - DAY), late, changed]) == {changed.id}


def test_the_count_before_at_the_same_instant_decides_too():
    """Two counts at one instant (two transactions begun together) sort by id; the earlier one in
    ledger order is what removing the later would make current."""
    tablets = Event(uuid.UUID(int=1), "count", 30, T, "tablet")
    millilitres = Event(uuid.UUID(int=2), "count", 200, T, "ml")
    assert removable([tablets, millilitres]) == set()
    assert removable([tablets, Event(uuid.UUID(int=2), "count", 20, T, "tablet")]) == {
        uuid.UUID(int=2)
    }


def test_without_its_units_the_latest_count_stays_locked():
    """A caller that did not read the units passes ``unit_change=True``: the latest count is then
    kept (fail closed), and every other entry is decided on its Tier-0 columns alone."""
    count, refill = ev("count", 12, T), ev("refill", 5, T + HOUR)
    events = [ev("count", 30, T - DAY), count, refill]
    assert supply.removable_ids(events, unit_change=True) == {refill.id}
    assert supply.removable_ids(events, unit_change=False) == {count.id, refill.id}


# --- projection ---------------------------------------------------------------------


def test_project_daily():
    p = project(10)
    assert (p.runs_out_on, p.enough_until, p.days_left, p.status) == (
        dt.date(2026, 11, 23),
        dt.date(2026, 11, 22),
        10,
        "ok",
    )
    assert (p.on_hand, p.as_needed, p.beyond_horizon, p.as_of) == (10, False, False, TODAY)


def test_project_daily_low():
    p = project(7)
    assert (p.days_left, p.status) == (7, "low")


def test_project_twice_daily_part_taken():
    two = S(pattern="daily", slots=[{"time": "08:00"}, {"time": "20:00"}])
    p = project(5, schedule=two, doses_today=1)
    assert (p.runs_out_on, p.days_left, p.status) == (dt.date(2026, 11, 16), 3, "low")


def test_project_weekdays():
    mwf = S(pattern="weekdays", weekdays=[0, 2, 4])
    p = project(3, schedule=mwf)
    assert (p.runs_out_on, p.days_left) == (dt.date(2026, 11, 20), 7)


def test_project_cycle():
    # 21 days on, 7 off (a contraceptive pill), on day 18 of its cycle: today and the next 3
    # days are on, the 7 off days use nothing, and the 2 left cover the first 2 days back on.
    pill = S(pattern="cycle", cycle_on=21, cycle_off=7, anchor_date=dt.date(2026, 10, 27))
    p = project(6, schedule=pill)
    assert (p.runs_out_on, p.enough_until, p.days_left, p.status) == (
        dt.date(2026, 11, 26),
        dt.date(2026, 11, 25),
        13,
        "ok",
    )
    # Run out on the last day on: the off week is never needed, so it is not a day short.
    assert project(4, schedule=pill).runs_out_on == dt.date(2026, 11, 24)


def test_project_as_needed():
    p = project(4, schedule=S(pattern="as_needed", slots=[]))
    assert (p.status, p.runs_out_on, p.as_needed) == ("low", None, True)
    assert project(6, schedule=S(pattern="as_needed", slots=[])).status == "ok"


def test_project_course_covered():
    p = project(10, is_course=True, ended_on=dt.date(2026, 11, 15))
    assert (p.status, p.runs_out_on, p.beyond_horizon) == ("enough", None, False)


def test_project_course_short():
    p = project(3, is_course=True, ended_on=dt.date(2026, 11, 30))
    assert (p.runs_out_on, p.status) == (dt.date(2026, 11, 16), "low")


def test_project_beyond_horizon():
    p = project(1000)
    assert (p.beyond_horizon, p.runs_out_on, p.days_left, p.status) == (True, None, None, "ok")


def test_project_course_beyond_horizon_is_enough():
    # A course that never runs out is "enough", never beyond_horizon.
    p = project(1000, is_course=True, ended_on=TODAY + 400 * DAY)
    assert (p.status, p.beyond_horizon, p.runs_out_on) == ("enough", False, None)


def test_project_course_ending_at_horizon_is_enough():
    p = project(1000, is_course=True, ended_on=TODAY + 365 * DAY)
    assert (p.status, p.beyond_horizon, p.runs_out_on) == ("enough", False, None)


def test_project_not_started():
    p = project(3, started_on=dt.date(2026, 11, 20))
    assert p.runs_out_on == dt.date(2026, 11, 23)


def test_project_fractional_per_dose():
    half = SupplySettings(unit="ml", per_dose=0.5, pack_size=None, warn_days=7, warn_left=2.5)
    assert project(2, settings=half).runs_out_on == dt.date(2026, 11, 17)


def test_project_counts_in_exact_thousandths():
    # 0.3 - 0.1 - 0.1 in floats is just under 0.1, which would run out a day early.
    tenth = SupplySettings(unit="ml", per_dose=0.1, pack_size=None, warn_days=7, warn_left=0.5)
    assert project(0.3, settings=tenth).runs_out_on == dt.date(2026, 11, 16)


def test_project_out():
    assert project(0.4).status == "out"


def test_project_paused():
    assert project(10, active=False).status == "paused"
    assert project(10, course_complete=True).status == "paused"


def test_project_status_precedence():
    as_needed = S(pattern="as_needed", slots=[])
    assert project(0, active=False).status == "paused"  # paused beats out
    assert project(0.4, schedule=as_needed).status == "out"  # out beats as-needed
    # A course ending today with today's dose taken would be covered; out still wins.
    assert project(0, is_course=True, ended_on=TODAY, doses_today=1).status == "out"


def test_project_doses_today_beyond_expected_needs_nothing_today():
    # Three logged against one expected: today needs 0, never a negative need.
    assert project(1, doses_today=3).runs_out_on == TODAY + 2 * DAY


def test_project_needs_count():
    p = project(None, active=False)
    assert (p.status, p.on_hand, p.runs_out_on, p.days_left) == ("needs_count", None, None, None)


def test_project_carries_settings_and_ledger_instants():
    count, refill = ev("count", 30, T - DAY), ev("refill", 30, T)
    p = project(10, last_count=count, last_refill=refill)
    assert (p.unit, p.per_dose, p.pack_size, p.warn_days, p.warn_left) == (
        "tablet",
        1.0,
        30.0,
        7,
        5.0,
    )
    assert (p.counted_at, p.last_refill_at) == (count.recorded_at, refill.recorded_at)
