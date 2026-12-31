"""The dose-schedule twin. The FIXTURES table is pinned identically in
web/src/lib/doseSchedule.test.ts, Android TwinLogicTest.kt and iOS TwinLogicTests.swift —
change all four together."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest
from pydantic import ValidationError

from app.models.schedule import RecurrenceUnit
from app.schemas import (
    SUPPLEMENT_FREQUENCIES,
    DoseSchedule,
    SlotLabel,
    SupplementCreate,
    SupplementFrequency,
    SupplementUpdate,
)
from app.services import dose_schedule as ds

A = dt.date(2026, 9, 7)  # a Monday


def S(**kw):
    kw.setdefault("anchor_date", A)
    return DoseSchedule(**kw)


def slot(t=None, label=None):
    return {"time": t, "label": label}


FIXTURES = [
    (
        "F1",
        S(pattern="daily", slots=[slot("08:00"), slot("20:00")]),
        [("2026-09-07", True, 2), ("2026-09-10", True, 2)],
        "Every day · twice a day · 08:00 and 20:00",
        "twice_daily",
    ),
    (
        "F2",
        S(pattern="weekdays", weekdays=[0, 2, 4], slots=[slot("08:00")]),
        [
            ("2026-09-07", True, 1),
            ("2026-09-08", False, 0),
            ("2026-09-09", True, 1),
            ("2026-09-13", False, 0),
        ],
        "Mon, Wed, Fri · 08:00",
        "custom",
    ),
    (
        "F3",
        S(pattern="weekdays", weekdays=[0], every=2, slots=[slot("08:00", "with_breakfast")]),
        [
            ("2026-09-07", True, 1),
            ("2026-09-14", False, 0),
            ("2026-09-21", True, 1),
            ("2026-08-31", False, 0),
            ("2026-08-24", True, 1),
        ],
        "Every 2 weeks on Mon · with breakfast (08:00)",
        "custom",
    ),
    (
        "F4",
        S(pattern="interval", every=3, slots=[slot()]),
        [
            ("2026-09-07", True, 1),
            ("2026-09-08", False, 0),
            ("2026-09-10", True, 1),
            ("2026-09-04", True, 1),
            ("2026-09-05", False, 0),
        ],
        "Every 3 days · once a day",
        "custom",
    ),
    (
        "F5",
        S(pattern="interval", every=2, slots=[slot("22:00", "bedtime")]),
        [("2026-09-08", False, 0), ("2026-09-09", True, 1)],
        "Every other day · at bedtime (22:00)",
        "custom",
    ),
    (
        "F6",
        S(pattern="monthly", month_day=15, every=2, slots=[slot("09:00")]),
        [
            ("2026-09-15", True, 1),
            ("2026-10-15", False, 0),
            ("2026-11-15", True, 1),
            ("2026-11-14", False, 0),
            ("2026-07-15", True, 1),
            ("2026-08-15", False, 0),
        ],
        "Every 2 months on day 15 · 09:00",
        "custom",
    ),
    (
        "F7",
        S(pattern="monthly", month_day=1, slots=[slot("09:00")]),
        [("2026-10-01", True, 1), ("2026-10-02", False, 0)],
        "Monthly on day 1 · 09:00",
        "custom",
    ),
    (
        "F8",
        S(pattern="cycle", cycle_on=21, cycle_off=7, slots=[slot("20:00")]),
        [
            ("2026-09-07", True, 1),
            ("2026-09-27", True, 1),
            ("2026-09-28", False, 0),
            ("2026-10-04", False, 0),
            ("2026-10-05", True, 1),
            ("2026-09-06", False, 0),
            ("2026-08-17", True, 1),
        ],
        "21 days on, 7 off · 20:00",
        "custom",
    ),
    ("F9", S(pattern="as_needed"), [("2026-09-07", False, None)], "As needed", "as_needed"),
    (
        "F10",
        S(
            pattern="weekdays",
            weekdays=[0, 1, 2, 3, 4],
            slots=[slot("07:30", "before_breakfast"), slot("13:00"), slot(None, "bedtime")],
        ),
        [("2026-09-11", True, 3), ("2026-09-12", False, 0)],
        "Weekdays · 3 times a day · before breakfast (07:30), 13:00 and at bedtime",
        "custom",
    ),
    (
        "F11",
        S(pattern="weekdays", weekdays=[0, 1, 2, 3, 4, 5, 6], slots=[slot("08:00")]),
        [("2026-09-12", True, 1)],
        "Every day · 08:00",
        "daily",
    ),
    (
        "F12",
        S(pattern="weekdays", weekdays=[5, 6], slots=[slot("10:00")]),
        [("2026-09-12", True, 1), ("2026-09-11", False, 0)],
        "Weekends · 10:00",
        "custom",
    ),
    (
        "F13",
        S(
            pattern="daily",
            slots=[
                slot("08:00", "with_breakfast"),
                slot("12:30", "with_lunch"),
                slot("18:30", "with_dinner"),
            ],
        ),
        [("2026-09-07", True, 3)],
        "Every day · 3 times a day · with breakfast (08:00), with lunch (12:30) and with dinner (18:30)",
        "thrice_daily",
    ),
    (
        "F14",
        S(pattern="daily", slots=[slot()]),
        [("2026-09-07", True, 1)],
        "Every day · once a day",
        "daily",
    ),
    (
        "F15",
        S(pattern="weekdays", weekdays=[3], slots=[slot("09:00")]),
        [("2026-09-10", True, 1), ("2026-09-11", False, 0)],
        "Thu · 09:00",
        "weekly",
    ),
]


@pytest.mark.parametrize("fid,sched,days,desc,freq", FIXTURES, ids=[f[0] for f in FIXTURES])
def test_twin_fixture_table(fid, sched, days, desc, freq):
    for iso, dose_day, expected in days:
        d = dt.date.fromisoformat(iso)
        assert ds.is_dose_day(sched, d) is dose_day, (fid, iso)
        assert ds.expected_doses(sched, d) == expected, (fid, iso)
    assert ds.describe_schedule(sched) == desc
    assert ds.derived_frequency(sched) == freq


def test_describe_uses_the_time_formatter():
    s = S(pattern="daily", slots=[slot("08:00"), slot("20:00", "bedtime")])
    assert ds.describe_schedule(s, lambda t: f"<{t}>") == (
        "Every day · twice a day · <08:00> and at bedtime (<20:00>)"
    )


def test_legacy_schedule_rows():
    s = ds.legacy_schedule("twice_daily", A, ["09:00", "21:00"])
    assert (s.pattern, [x.time for x in s.slots], s.remind, s.tz) == (
        "daily",
        ["09:00", "21:00"],
        True,
        None,
    )
    s = ds.legacy_schedule("weekly", dt.date(2026, 9, 10), [])
    assert (s.pattern, s.weekdays, s.every, [x.time for x in s.slots], s.remind) == (
        "weekdays",
        [3],
        1,
        [None],
        False,
    )
    s = ds.legacy_schedule("thrice_daily", A, [])
    assert (s.pattern, len(s.slots), s.remind) == ("daily", 3, False)
    for f in ("as_needed", "bogus"):
        s = ds.legacy_schedule(f, A, [])
        assert (s.pattern, s.slots, s.remind) == ("as_needed", [], False)
    # A legacy twice-daily with ONE reminder time keeps two doses and reminds at the one time.
    s = ds.legacy_schedule("twice_daily", A, ["09:00"])
    assert [x.time for x in s.slots] == ["09:00", None] and s.remind is True
    # More distinct reminder times than the frequency implies: one slot per time, so no
    # reminder is lost (slots = max(frequency count, distinct times)). Duplicates collapse.
    s = ds.legacy_schedule("daily", A, ["08:00", "20:00", "08:00"])
    assert ([x.time for x in s.slots], s.remind) == (["08:00", "20:00"], True)
    assert ds.derived_frequency(s) == "twice_daily"
    s = ds.legacy_schedule("weekly", dt.date(2026, 9, 10), ["08:00", "20:00"])
    assert (s.weekdays, [x.time for x in s.slots]) == ([3], ["08:00", "20:00"])
    assert ds.derived_frequency(s) == "custom"
    # Pinned with these exact rows in the web, Android and iOS twins too.
    s = ds.legacy_schedule("daily", A, ["08:00", "20:00"])
    assert (s.pattern, [x.time for x in s.slots], s.remind) == ("daily", ["08:00", "20:00"], True)
    assert ds.derived_frequency(s) == "twice_daily"
    s = ds.legacy_schedule("weekly", dt.date(2026, 9, 10), ["09:00", "21:00"])
    assert (s.pattern, s.weekdays, [x.time for x in s.slots], s.remind) == (
        "weekdays",
        [3],
        ["09:00", "21:00"],
        True,
    )
    assert ds.derived_frequency(s) == "custom"


def test_legacy_schedule_skips_malformed_times():
    # The old API stored reminder times unvalidated ("9:00" fits the column). Whatever passes
    # stored times in, one that can't be a dose slot is skipped rather than failing the read.
    assert [ds.is_clock_time(t) for t in ("08:00", "9:00", "0٨:0٠", "", None)] == [
        True,
        False,
        False,
        False,
        False,
    ]
    s = ds.legacy_schedule("twice_daily", A, ["9:00", "21:00"])
    assert ([x.time for x in s.slots], s.remind) == (["21:00", None], True)
    s = ds.legacy_schedule("daily", A, ["9am", "0٨:0٠", "25:00"])
    assert ([x.time for x in s.slots], s.remind) == ([None], False)
    s = ds.legacy_schedule("weekly", dt.date(2026, 9, 10), ["9:00"])
    assert (s.weekdays, [x.time for x in s.slots], s.remind) == ([3], [None], False)


def test_evenly_spaced_times():
    assert ds.evenly_spaced_times("06:00", 8, "23:59") == ["06:00", "14:00", "22:00"]
    assert ds.evenly_spaced_times("08:00", 4, "20:00") == ["08:00", "12:00", "16:00", "20:00"]
    assert ds.evenly_spaced_times("08:00", 1, "23:59") == [f"{h:02d}:00" for h in range(8, 20)]


@pytest.mark.parametrize(
    "kw",
    [
        {"pattern": "weekdays", "weekdays": [], "slots": [slot("08:00")]},
        {"pattern": "weekdays", "weekdays": [7], "slots": [slot("08:00")]},
        {"pattern": "weekdays", "weekdays": [0], "every": 53, "slots": [slot("08:00")]},
        {"pattern": "interval", "every": 1, "slots": [slot("08:00")]},
        {"pattern": "monthly", "month_day": 29, "slots": [slot("08:00")]},
        {"pattern": "monthly", "month_day": None, "slots": [slot("08:00")]},
        {"pattern": "monthly", "month_day": 1, "every": 13, "slots": [slot("08:00")]},
        {"pattern": "cycle", "cycle_on": 21, "cycle_off": None, "slots": [slot("08:00")]},
        {"pattern": "cycle", "cycle_on": 91, "cycle_off": 7, "slots": [slot("08:00")]},
        {"pattern": "daily", "slots": []},
        {"pattern": "daily", "slots": [slot("08:00"), slot("08:00")]},
        {"pattern": "daily", "slots": [slot("8:00")]},
        {"pattern": "daily", "slots": [slot("24:00")]},
        # Only ASCII digits: the clients' parsers are ASCII-only, and int() would accept these.
        {"pattern": "daily", "slots": [slot("0٨:0٠")]},  # Arabic-Indic digits
        {"pattern": "daily", "slots": [slot("0８:0０")]},  # full-width digits
        # Range checks for the fields a pattern uses (they live in the validator, not Field).
        {"pattern": "weekdays", "weekdays": [0], "every": 0, "slots": [slot("08:00")]},
        {"pattern": "interval", "every": 367, "slots": [slot("08:00")]},
        {"pattern": "monthly", "month_day": 0, "slots": [slot("08:00")]},
        {"pattern": "monthly", "month_day": 1, "every": 0, "slots": [slot("08:00")]},
        {"pattern": "cycle", "cycle_on": 0, "cycle_off": 7, "slots": [slot("08:00")]},
        {"pattern": "cycle", "cycle_on": 21, "cycle_off": 91, "slots": [slot("08:00")]},
        {"pattern": "daily", "slots": [slot("08:00", "brunch")]},
        {"pattern": "daily", "slots": [slot(f"{h:02d}:00") for h in range(13)]},
        {"pattern": "daily", "slots": [slot("08:00")], "tz": "Mars/Olympus_Mons"},
        {
            "pattern": "cycle",
            "cycle_on": 90,
            "cycle_off": 7,
            "remind": True,
            "tz": "UTC",
            "slots": [slot(f"{h:02d}:00") for h in range(8, 13)],
        },  # 90 × 5 = 450 > 400
    ],
)
def test_invalid_schedules_are_rejected(kw):
    with pytest.raises(ValidationError):
        DoseSchedule(**kw)


def test_normalisation():
    s = DoseSchedule(
        pattern="weekdays",
        weekdays=[4, 0, 4],
        every=1,
        slots=[slot(None, "bedtime"), slot("20:00"), slot("08:00")],
        remind=True,
        tz="Europe/London",
        month_day=3,
        cycle_on=2,
        cycle_off=2,
    )
    assert s.weekdays == [0, 4]
    assert [x.time for x in s.slots] == ["08:00", "20:00", None]  # timed ascending, untimed after
    assert (s.month_day, s.cycle_on, s.cycle_off) == (None, None, None)
    d = DoseSchedule(pattern="daily", every=5, weekdays=[1], slots=[slot("08:00")])
    assert (d.every, d.weekdays) == (1, [])
    n = DoseSchedule(pattern="as_needed", slots=[slot("08:00")], remind=True)
    assert (n.slots, n.remind) == ([], False)
    u = DoseSchedule(pattern="daily", slots=[slot()], remind=True)
    assert u.remind is False  # nothing to remind at
    assert (
        DoseSchedule(pattern="daily", slots=[slot("08:00")], tz="Europe/Kiev").tz == "Europe/Kiev"
    )  # alias kept
    # Fields the pattern doesn't use are normalised away, never range-checked.
    x = DoseSchedule(
        pattern="daily", every=400, month_day=31, cycle_on=91, cycle_off=0, slots=[slot("08:00")]
    )
    assert (x.every, x.month_day, x.cycle_on, x.cycle_off) == (1, None, None, None)


def test_reminder_event_specs_per_pattern():
    today = dt.date(2026, 9, 8)  # Tuesday
    daily = S(pattern="daily", slots=[slot("08:00"), slot("20:00")], remind=True, tz="UTC")
    specs = ds.reminder_event_specs(daily, today)
    assert [(x.scheduled_for, x.time, x.interval, x.unit, x.weekdays) for x in specs] == [
        (today, "08:00", 1, RecurrenceUnit.day, None),
        (today, "20:00", 1, RecurrenceUnit.day, None),
    ]
    mwf = S(pattern="weekdays", weekdays=[0, 2, 4], slots=[slot("08:00")], remind=True, tz="UTC")
    (x,) = ds.reminder_event_specs(mwf, today)
    assert (x.scheduled_for, x.interval, x.unit, x.weekdays) == (
        dt.date(2026, 9, 9),
        1,
        RecurrenceUnit.week,
        "0,2,4",
    )
    fortnight = S(
        pattern="weekdays", weekdays=[0], every=2, slots=[slot("08:00")], remind=True, tz="UTC"
    )
    (x,) = ds.reminder_event_specs(fortnight, today)
    assert (x.scheduled_for, x.interval, x.unit) == (dt.date(2026, 9, 21), 2, RecurrenceUnit.week)
    every3 = S(pattern="interval", every=3, slots=[slot("08:00")], remind=True, tz="UTC")
    (x,) = ds.reminder_event_specs(every3, today)
    assert (x.scheduled_for, x.interval, x.unit) == (dt.date(2026, 9, 10), 3, RecurrenceUnit.day)
    monthly = S(
        pattern="monthly", month_day=15, every=2, slots=[slot("09:00")], remind=True, tz="UTC"
    )
    (x,) = ds.reminder_event_specs(monthly, today)
    assert (x.scheduled_for, x.interval, x.unit) == (dt.date(2026, 9, 15), 2, RecurrenceUnit.month)
    cycle = S(
        pattern="cycle", cycle_on=21, cycle_off=7, slots=[slot("20:00")], remind=True, tz="UTC"
    )
    specs = ds.reminder_event_specs(cycle, today)
    assert len(specs) == 21 and {(x.interval, x.unit) for x in specs} == {(28, RecurrenceUnit.day)}
    firsts = sorted(x.scheduled_for for x in specs)
    assert firsts[0] == today and dt.date(2026, 9, 27) in firsts and dt.date(2026, 10, 5) in firsts
    assert dt.date(2026, 9, 28) not in firsts  # an off day never starts a series
    assert (
        ds.reminder_event_specs(S(pattern="daily", slots=[slot("08:00")]), today) == []
    )  # remind off
    assert ds.reminder_event_specs(S(pattern="as_needed"), today) == []


def test_local_today_and_due_at():
    now = dt.datetime(2026, 9, 26, 22, 0, tzinfo=dt.UTC)
    assert ds.local_today("Australia/Sydney", now) == dt.date(2026, 9, 27)
    assert ds.local_today(
        "America/Los_Angeles", dt.datetime(2026, 9, 27, 3, 0, tzinfo=dt.UTC)
    ) == dt.date(2026, 9, 26)
    assert ds.local_today(None, now) == dt.date(2026, 9, 26)
    assert ds.due_at(dt.date(2026, 9, 26), "08:00", "Europe/London") == dt.datetime(
        2026, 9, 26, 7, 0, tzinfo=dt.UTC
    )


def test_unknown_zone_falls_back_to_utc_everywhere():
    # A stored zone that tzdata later drops must not stop the reminder cron: both helpers
    # read it as UTC, so "today" and the due instant stay in the same zone.
    late = dt.datetime(2026, 9, 26, 23, 30, tzinfo=dt.UTC)
    assert ds.local_today("Mars/Olympus_Mons", late) == dt.date(2026, 9, 26)
    assert ds.due_at(dt.date(2026, 9, 26), "08:00", "Mars/Olympus_Mons") == dt.datetime(
        2026, 9, 26, 8, 0, tzinfo=dt.UTC
    )


def test_dst_transition_slot_due_at():
    # 01:30 does not exist in London on 2026-03-29 (clocks go 01:00 -> 02:00): no crash,
    # resolved with the pre-transition offset (fold=0).
    assert ds.due_at(dt.date(2026, 3, 29), "01:30", "Europe/London") == dt.datetime(
        2026, 3, 29, 1, 30, tzinfo=dt.UTC
    )
    # 01:30 happens twice on 2026-10-25: the first (BST) occurrence wins.
    assert ds.due_at(dt.date(2026, 10, 25), "01:30", "Europe/London") == dt.datetime(
        2026, 10, 25, 0, 30, tzinfo=dt.UTC
    )


def test_effective_schedule_prefers_stored_then_legacy():
    stored = S(pattern="weekdays", weekdays=[2], slots=[slot("08:00")]).model_dump(mode="json")
    supp = SimpleNamespace(schedule=stored, frequency="daily", started_on=A, created_at=None)
    assert ds.effective_schedule(supp).weekdays == [2]
    legacy = SimpleNamespace(
        schedule=None, frequency="weekly", started_on=dt.date(2026, 9, 10), created_at=None
    )
    assert ds.effective_schedule(legacy).weekdays == [3]
    assert ds.effective_schedule(legacy, first_event_day=dt.date(2026, 9, 12)).weekdays == [5]
    broken = SimpleNamespace(
        schedule={"pattern": "nonsense"}, frequency="daily", started_on=A, created_at=None
    )
    assert ds.effective_schedule(broken).pattern == "daily"  # unreadable stored JSON never 500s
    assert ds.effective_schedule(legacy).anchor_date is not None


def test_effective_schedule_fills_a_missing_stored_anchor():
    # Without an anchor, is_dose_day uses the day itself, so every day of an every-3-days
    # schedule would be a dose day. The stored schedule gets the row's start date.
    stored = {"pattern": "interval", "every": 3, "slots": [{"time": "08:00"}]}
    supp = SimpleNamespace(schedule=stored, frequency="custom", started_on=A, created_at=None)
    eff = ds.effective_schedule(supp)
    assert eff.anchor_date == A
    assert [ds.is_dose_day(eff, A + dt.timedelta(days=i)) for i in range(5)] == [
        True,
        False,
        False,
        True,
        False,
    ]
    # No start date: the creation date, then the caller's today.
    created = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC)
    supp = SimpleNamespace(schedule=stored, frequency="custom", started_on=None, created_at=created)
    assert ds.effective_schedule(supp).anchor_date == dt.date(2026, 9, 1)
    supp = SimpleNamespace(schedule=stored, frequency="custom", started_on=None, created_at=None)
    assert ds.effective_schedule(supp, today=A).anchor_date == A
    # An anchor that is already stored is kept.
    kept = dict(stored, anchor_date="2026-09-02")
    supp = SimpleNamespace(schedule=kept, frequency="custom", started_on=A, created_at=None)
    assert ds.effective_schedule(supp).anchor_date == dt.date(2026, 9, 2)


def test_slot_label_defaults_match_the_spec_table():
    # The SlotLabel table, verbatim: value -> (label, default clock time).
    assert ds.SLOT_LABELS == {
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
    assert set(ds.SLOT_LABELS) == set(get_args(SlotLabel))


def test_schema_and_service_share_one_set_of_limits():
    assert get_args(SupplementFrequency) == SUPPLEMENT_FREQUENCIES
    assert (ds.MAX_SLOTS, ds.CYCLE_REMINDER_CAP) == (12, 400)
    DoseSchedule(pattern="daily", slots=[slot(f"{h:02d}:00") for h in range(ds.MAX_SLOTS)])
    # The cycle cap is inclusive: 80 on-days x 5 times = 400 reminders is allowed, 81 x 5 is not.
    five = [slot(f"{h:02d}:00") for h in range(8, 13)]
    ok = DoseSchedule(pattern="cycle", cycle_on=80, cycle_off=7, remind=True, tz="UTC", slots=five)
    assert ok.remind is True and ok.cycle_on * len(ok.slots) == ds.CYCLE_REMINDER_CAP
    with pytest.raises(ValidationError):
        DoseSchedule(pattern="cycle", cycle_on=81, cycle_off=7, remind=True, tz="UTC", slots=five)


def test_first_dose_day_on_or_after():
    fortnight = S(pattern="weekdays", weekdays=[0], every=2, slots=[slot("08:00")])
    assert ds.first_dose_day_on_or_after(fortnight, dt.date(2026, 9, 8)) == dt.date(2026, 9, 21)
    assert ds.first_dose_day_on_or_after(S(pattern="as_needed"), A) is None
    # Nothing within the horizon: None, never a date past it.
    yearly = S(pattern="interval", every=366, slots=[slot("08:00")])
    assert ds.first_dose_day_on_or_after(yearly, A + dt.timedelta(days=1), horizon=30) is None


def test_supplement_write_frequency_contract():
    # Frequency is one of six values, and "custom" alone is meaningless on create.
    mid = uuid.uuid4()
    for bad in ("custom", "hourly"):
        with pytest.raises(ValidationError):
            SupplementCreate(member_id=mid, name="Vitamin D", frequency=bad)
    daily = S(pattern="daily", slots=[slot("08:00")])
    assert SupplementCreate(member_id=mid, name="Vitamin D", frequency="custom", schedule=daily)
    # An edit may echo the derived "custom" back without a schedule (legacy clients do).
    assert SupplementUpdate(frequency="custom").schedule is None
    with pytest.raises(ValidationError):
        SupplementUpdate(frequency="hourly")


# Byte-identical NEXT_DUE_VECTORS in doseSchedule.test.ts, TwinLogicTest.kt, TwinLogicTests.swift.
NEXT_DUE_VECTORS = r"""[
{"id":"N1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N1-end","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-13","at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-07"},
{"id":"N2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0,2,4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-09","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"N3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":null},"handled_on":"2026-09-07"},
{"id":"N3-handled","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":null},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"20:00"},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N5","schedule":{"pattern":"interval","every":366,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2027-09-08","at":"2026-09-08T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2027-09-08","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"01:30"},"due_at":"2026-03-29T01:30:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-second","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-26","time":"01:30"},"due_at":"2026-10-26T01:30:00Z","handled_on":"2026-10-25"},
{"id":"Z2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Asia/Kathmandu"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T02:15:00Z","handled_on":"2026-09-07"},
{"id":"Z2-unknown","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Unknown/Zone"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:15:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T08:00:00Z","handled_on":"2026-09-07"},
{"id":"equality","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"legacy-zone","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":null},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"future-start","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-15","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-21","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"ended","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-07","at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-08"},
{"id":"PRN","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"as_needed"},"handled_on":"2026-09-08"},
{"id":"future-course","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2028-01-03","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring-instant-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-spring-capacity-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-equality","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-after-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:45:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"02:00"},"due_at":"2026-10-25T02:00:00Z","handled_on":"2026-10-25"},
{"id":"legacy-server-next-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}},
{"id":"legacy-unknown-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":null,"expected":{"state":"none"}},
{"id":"legacy-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-wrong-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}}
]"""


@pytest.mark.parametrize("vector", json.loads(NEXT_DUE_VECTORS), ids=lambda v: v["id"])
def test_next_due_vectors(vector):
    v = vector
    # A stored zone may become unknown after validation (tzdata changes).
    schedule = DoseSchedule.model_validate({**v["schedule"], "tz": "UTC"}).model_copy(
        update={"tz": v["schedule"]["tz"]}
    )
    handled_on = v["handled_on"]
    result = ds.next_due(
        schedule,
        dt.date.fromisoformat(v["started_on"]),
        dt.date.fromisoformat(v["ended_on"]) if v["ended_on"] else None,
        dt.datetime.fromisoformat(v["at"]),
        v["handled_today"],
        v["legacy_zone"],
        dt.date.fromisoformat(handled_on) if handled_on else None,
    )
    assert result == v["expected"]
    if "due_at" in v:
        assert ds.due_at(
            dt.date.fromisoformat(result["on"]), result["time"], schedule.tz or v["legacy_zone"]
        ) == dt.datetime.fromisoformat(v["due_at"])


def test_next_due_search_is_bounded(monkeypatch):
    visited = []
    monkeypatch.setattr(ds, "expected_doses", lambda s, day: visited.append(day) or 0)
    assert ds.next_due(
        S(pattern="daily", slots=[slot()]),
        A,
        None,
        dt.datetime(2026, 9, 7, tzinfo=dt.UTC),
        0,
        "UTC",
        A,
    ) == {"state": "none"}
    assert len(visited) == 400


def test_next_due_vectors_remain_byte_identical():
    root = Path(__file__).resolve().parents[1]
    for path in (
        "web/src/lib/doseSchedule.test.ts",
        "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        "ios/DossierMDTests/TwinLogicTests.swift",
    ):
        assert NEXT_DUE_VECTORS in (root / path).read_text(), path


# Timing reconciliation. Byte-identical TIMING_VECTORS
# in web/src/lib/doseSchedule.test.ts, TwinLogicTest.kt and TwinLogicTests.swift: the editor
# operations run there; Python has no editor, so it checks each resulting slot list's
# conflicts (the server's write decision) and the exact warning sentence.
TIMING_VECTORS = """[
{"id":"T1","slots":[{"time":"08:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T2","slots":[{"time":"09:15","label":"with_breakfast"}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T3","slots":[{"time":"22:00","label":"bedtime"}],"remind":false,"op":"label","index":0,"value":null,"expected":{"slots":[{"time":"22:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4","slots":[{"time":"21:00","label":"night"}],"remind":false,"op":"time","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Check timing: ‘At night’ is saved with 08:00.","announcement":null}},
{"id":"T4-time-only","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4-label-time","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T5","slots":[{"time":"08:00","label":null},{"time":"21:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"21:00","label":null}],"remind":false,"conflicts":[],"problem":"Each time can only be used once.","announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T5-precedence","slots":[{"time":"08:00","label":"night"},{"time":"09:00","label":null}],"remind":false,"op":"time","index":1,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"},{"time":"08:00","label":null}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T8","slots":[{"time":null,"label":"with_breakfast"},{"time":null,"label":"with_breakfast"}],"remind":false,"op":"remind","index":0,"value":true,"expected":{"slots":[{"time":"08:00","label":"with_breakfast"},{"time":"08:00","label":"with_breakfast"}],"remind":true,"conflicts":[],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T9-use-default","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T9-keep-time","slots":[{"time":"08:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"U1","slots":[{"time":"21:00","label":"dawn"}],"remind":false,"op":"time","index":0,"value":"21:00","expected":{"slots":[{"time":"21:00","label":"dawn"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"R1","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":0}},
{"id":"R2","slots":[{"time":"12:00","label":null},{"time":"08:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":1}},
{"id":"R3","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"09:00","expected":{"target":null}},
{"id":"R4","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":2,"value":"08:00","expected":{"target":null}}
]"""


@pytest.mark.parametrize(
    "vector",
    [v for v in json.loads(TIMING_VECTORS) if "slots" in v["expected"]],
    ids=lambda v: v["id"],
)
def test_timing_vectors_conflicts(vector):
    expected = vector["expected"]
    after = SimpleNamespace(slots=[SimpleNamespace(**x) for x in expected["slots"]])
    assert ds.timing_conflicts(after) == expected["conflicts"]
    problem = expected["problem"]
    if expected["conflicts"] and problem and problem.startswith("Check timing"):
        first = expected["conflicts"][0]
        assert ds.timing_warning(first["label"], first["time"]) == problem


def test_timing_vectors_remain_byte_identical():
    root = Path(__file__).resolve().parents[1]
    for path in (
        "web/src/lib/doseSchedule.test.ts",
        "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        "ios/DossierMDTests/TwinLogicTests.swift",
    ):
        assert TIMING_VECTORS in (root / path).read_text(), path


def test_untimed_labelled_slot_is_not_a_conflict():
    # A label-only slot stays readable and describable; only a labelled TIME conflicts.
    s = S(pattern="daily", slots=[slot(None, "bedtime")])
    assert ds.timing_conflicts(s) == []
    ds.require_consistent_timing(s)


def test_unchanged_legacy_schedule_is_not_a_changed_write():
    from app.services.supplement import apply_schedule_write

    current = S(pattern="daily", slots=[slot("08:00", "night")], remind=True, tz="Europe/London")
    supp = SimpleNamespace(started_on=A)
    now = dt.datetime(2026, 9, 7, 12, tzinfo=dt.UTC)
    # Unrelated edits and a full echo leave the stored contradiction alone.
    assert apply_schedule_write(supp, {"name": "Renamed"}, current, now, A) is None
    echo = apply_schedule_write(
        supp, {"schedule": current.model_dump(mode="json")}, current, now, A
    )
    assert echo == current
    # An old client's `custom` + [] and an unchanged derived frequency/time echo.
    custom = {"frequency": "custom", "reminder_times": []}
    assert apply_schedule_write(supp, custom, current, now, A) is None
    derived = {"frequency": "daily", "reminder_times": ["08:00"]}
    assert apply_schedule_write(supp, derived, current, now, A) is None
    # An unchanged schedule without a zone is not a change just because the account has one.
    zoneless = current.model_copy(update={"tz": None})
    body = {"schedule": zoneless.model_dump(mode="json")}
    assert apply_schedule_write(supp, body, zoneless, now, A, "Pacific/Auckland") == zoneless
    # An explicit change that keeps the mismatch must reconcile.
    detail = {
        "code": "schedule_label_time_conflict",
        "message": "Check timing: ‘At night’ is saved with 08:00.",
        "slot_index": 0,
        "label": "night",
        "time": "08:00",
        "default_time": "21:00",
    }
    for change in (
        {"anchor_date": "2026-09-08"},
        {"pattern": "weekdays", "weekdays": [0]},
    ):
        body = {**current.model_dump(mode="json"), **change}
        with pytest.raises(ds.ScheduleLabelTimeConflict) as exc:
            apply_schedule_write(supp, {"schedule": body}, current, now, A)
        assert exc.value.detail == detail
    # Turning its reminders off is accepted: it couldn't be stopped otherwise.
    off = current.model_copy(update={"remind": False})
    body = {"schedule": off.model_dump(mode="json")}
    assert apply_schedule_write(supp, body, current, now, A) == off
    # Either explicit reconciliation is accepted.
    for slots in ([slot("21:00", "night")], [slot("08:00")]):
        body = {**current.model_dump(mode="json"), "slots": slots}
        assert apply_schedule_write(supp, {"schedule": body}, current, now, A) is not None
    # An old client changing the reminder times keeps a label whose index and time still
    # match, so a retained mismatch refuses there too.
    with pytest.raises(ds.ScheduleLabelTimeConflict):
        apply_schedule_write(supp, {"reminder_times": ["08:00", "12:00"]}, current, now, A)


# Schedule-aware history availability (vectors H1–H7).
# Byte-identical AVAILABILITY_VECTORS in web/src/lib/doseSchedule.test.ts, TwinLogicTest.kt
# and TwinLogicTests.swift. `window` is history_window over [window_start, as_of].
AVAILABILITY_VECTORS = """[
{"id":"H1-1","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H1-2","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":2}},
{"id":"H1-3","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"14:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":3}},
{"id":"H2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":1,"expected":1}},
{"id":"H2-day15","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-21","window_start":"2026-08-23","expected":{"status":"available"},"window":{"days":15,"expected":3}},
{"id":"H3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-08","ended_on":null,"as_of":"2026-09-08","window_start":"2026-08-10","expected":{"status":"waiting","minimum_days":21,"available_on":"2026-09-29"},"window":{"days":1,"expected":0}},
{"id":"H4-monthly","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H4-yearly","schedule":{"pattern":"monthly","every":12,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H5-unknown-start","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":null,"ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"start_unknown"},"window":{"days":0,"expected":0}},
{"id":"H5-prn","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":null,"window":{"days":1,"expected":0}},
{"id":"H5-course","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H6-archive","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2024-01-01","expected":{"status":"available"},"window":{"days":1004,"expected":33}},
{"id":"H6-live","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2026-09-01","expected":{"status":"too_sparse"},"window":{"days":30,"expected":1}},
{"id":"H7","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-14","window_start":"2026-09-07","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":8,"expected":2}},
{"id":"H8-start-after-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-20","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-20","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}},
{"id":"H10-window-slides","schedule":{"pattern":"cycle","every":1,"weekdays":[],"month_day":null,"cycle_on":2,"cycle_off":27,"anchor_date":"2026-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"as_of":"2026-01-10","window_start":"2025-12-12","expected":{"status":"too_sparse"},"window":{"days":10,"expected":2}},
{"id":"H11-course-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-09","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H9-start-beyond-400","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2028-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}}
]"""


def _date(v):
    return dt.date.fromisoformat(v) if v else None


@pytest.mark.parametrize("v", json.loads(AVAILABILITY_VECTORS), ids=lambda v: v["id"])
def test_availability_vectors(v):
    schedule = DoseSchedule.model_validate(v["schedule"])
    args = (schedule, _date(v["started_on"]), _date(v["ended_on"]))
    as_of, window_start = _date(v["as_of"]), _date(v["window_start"])
    assert ds.adherence_availability(*args, as_of, window_start) == v["expected"]
    assert ds.history_window(*args, window_start, as_of) == v["window"]


def test_weekly_history_is_fifteen_total_days():
    schedule = S(pattern="weekdays", weekdays=[0], slots=[slot("08:00")])
    assert ds.adherence_availability(schedule, A, None, A, A - dt.timedelta(days=29)) == {
        "status": "waiting",
        "minimum_days": 15,
        "available_on": "2026-09-22",
    }


def test_availability_vectors_remain_byte_identical():
    root = Path(__file__).resolve().parents[1]
    for path in (
        "web/src/lib/doseSchedule.test.ts",
        "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        "ios/DossierMDTests/TwinLogicTests.swift",
    ):
        assert AVAILABILITY_VECTORS in (root / path).read_text(), path


def test_availability_floors_match_the_scoring_floors():
    from app.services import supplement as sv

    assert ds.AVAILABILITY_MIN_ACTIVE_DAYS == sv._MIN_ACTIVE_DAYS
    assert ds.AVAILABILITY_MIN_EXPECTED_DOSES == sv._MIN_EXPECTED_DOSES
    assert ds.AVAILABILITY_WINDOW_DAYS == sv._ADHERENCE_WINDOW


def test_availability_projection_is_bounded(monkeypatch):
    # Actual window first, then at most 400 projected days (plus the 29 days a window reaches back).
    visited = []
    real = ds.expected_doses
    monkeypatch.setattr(ds, "expected_doses", lambda s, day: visited.append(day) or real(s, day))
    schedule = S(pattern="monthly", month_day=7, slots=[slot("08:00")])
    assert ds.adherence_availability(schedule, A, None, A, A - dt.timedelta(days=29)) == {
        "status": "too_sparse"
    }
    assert len(visited) <= 1 + 400 + 29


def test_compute_adherence_floors_unchanged():
    # Pinned so availability never contradicts the ratio it explains.
    from app.services.supplement import compute_adherence

    daily = S(pattern="daily", slots=[slot("08:00")])
    supp = SimpleNamespace(
        started_on=A, ended_on=None, schedule=None, frequency="daily", schedule_from=None
    )
    many = {A: 5, A + dt.timedelta(days=1): 5}
    assert compute_adherence(supp, many, A, spans=(), schedule=daily) is None
    assert compute_adherence(supp, many, A + dt.timedelta(days=1), spans=(), schedule=daily) is None
    # The third day: its own dose is still due, so it is not in the count until it is taken.
    assert compute_adherence(supp, {}, A + dt.timedelta(days=2), spans=(), schedule=daily) is None
    assert compute_adherence(supp, {}, A + dt.timedelta(days=3), spans=(), schedule=daily) == 0.0
    weekly = S(pattern="weekdays", weekdays=[0], slots=[slot("08:00")])
    assert compute_adherence(supp, {}, A + dt.timedelta(days=15), spans=(), schedule=weekly) == 0.0
    assert compute_adherence(supp, {}, A + dt.timedelta(days=14), spans=(), schedule=weekly) is None
    for day in (A + dt.timedelta(days=2), A + dt.timedelta(days=14)):
        schedule = daily if day == A + dt.timedelta(days=2) else weekly
        assert ds.adherence_availability(schedule, A, None, day, day - dt.timedelta(days=29)) == {
            "status": "available"
        }


# The bounded account-day planned count. The same planned_cases are run by
# web doseSchedule.test.ts, NutrientInterpretationTest.kt and NutrientInterpretationTests.swift.
PLANNED_CASES = json.loads(
    Path("tests/fixtures/nutrient_interpretation.json").read_text(encoding="utf-8")
)["planned_cases"]


def _planned_args(row):
    """An ORM-shaped row (no spans/reminder_times attributes) plus the explicit arguments."""
    spans = [
        SimpleNamespace(started_on=_date(s["started_on"]), ended_on=_date(s["ended_on"]))
        for s in row["spans"] or []
    ]
    orm_like = SimpleNamespace(
        schedule=row["schedule"],
        frequency=row["frequency"],
        started_on=_date(row["started_on"]),
        ended_on=_date(row["ended_on"]),
        active=row["active"],
        created_at=None,
    )
    return orm_like, {"spans": spans, "reminder_times": row["reminder_times"]}


@pytest.mark.parametrize("case", PLANNED_CASES, ids=lambda case: case["id"])
def test_planned_doses_vectors(case):
    row, kwargs = _planned_args(case["row"])
    assert ds.planned_doses(row, _date(case["day"]), case["zone"], **kwargs) == case["expected"]


def test_planned_doses_requires_explicit_spans():
    # The ORM Supplement row has no `spans`: a caller must pass them, so a recorded gap is never
    # skipped by reading a missing attribute.
    row, _ = _planned_args(next(c for c in PLANNED_CASES if c["id"] == "P05")["row"])
    with pytest.raises(TypeError):
        ds.planned_doses(row, dt.date(2026, 10, 10), "Europe/London")  # type: ignore[call-arg]
