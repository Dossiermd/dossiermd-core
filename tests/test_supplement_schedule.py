"""The dose schedule through the supplements API: storage, legacy-write protection, reminder
events per pattern, and schedule-aware due/adherence/doneness."""

from __future__ import annotations

import datetime
import json
import time
import uuid

import pytest
from sqlalchemy import select

from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement, SupplementIntake, SupplementSpan
from app.services import dose_schedule as ds
from app.services.supplement import compute_adherence, satisfied_supplement_days
from tests.account_acceptance import valid_acceptance


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


async def _ctx(client, email: str):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Med",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit, me


async def _events(sid: str) -> list[CalendarEvent]:
    """The supplement's scheduled reminder events, read straight from the test DB."""
    import app.db as _db

    async with _db.SessionLocal() as session:
        rows = await session.execute(
            select(CalendarEvent)
            .where(
                CalendarEvent.supplement_id == uuid.UUID(sid),
                CalendarEvent.status == EventStatus.scheduled,
            )
            .order_by(CalendarEvent.scheduled_for, CalendarEvent.scheduled_time)
        )
        return list(rows.scalars())


async def _create(client, unit: str, h: dict, body: dict) -> dict:
    r = await client.post(f"/families/{unit}/supplements", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def _patch(client, unit: str, h: dict, sid: str, body: dict) -> dict:
    r = await client.patch(f"/families/{unit}/supplements/{sid}", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_create_with_schedule_normalises_and_arms_reminders(client):
    token, unit, me = await _ctx(client, "sched-create@example.com")
    h = _auth(token)
    today = datetime.date.today()
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Methotrexate",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [4, 0, 2],
                "slots": [{"time": "20:00"}, {"time": "08:00", "label": "with_breakfast"}],
                "remind": True,
                "tz": "Europe/London",
            },
        },
    )
    s = body["schedule"]
    assert s["weekdays"] == [0, 2, 4]
    assert [x["time"] for x in s["slots"]] == ["08:00", "20:00"]
    assert s["anchor_date"] == body["started_on"] == today.isoformat()
    assert body["frequency"] == "custom"
    assert body["target_per_day"] == 2
    # Due today by the schedule's own day, which the UTC date trails at night.
    london_today = ds.local_today("Europe/London", datetime.datetime.now(datetime.UTC))
    assert body["due_today"] == (london_today.weekday() in (0, 2, 4))
    assert sorted(body["reminder_times"]) == ["08:00", "20:00"]

    events = await _events(body["id"])
    assert len(events) == 2
    # Reminders start on the first Mon/Wed/Fri on or after the item's local "today".
    start = max(today, london_today)
    first = next(
        start + datetime.timedelta(days=i)
        for i in range(7)
        if (start + datetime.timedelta(days=i)).weekday() in (0, 2, 4)
    )
    for ev in events:
        assert ev.event_type == EventType.supplement
        assert ev.recurrence_unit is not None and ev.recurrence_unit.value == "week"
        assert ev.recurrence_weekdays == "0,2,4"
        assert ev.timezone == "Europe/London"
        assert ev.scheduled_for == first
    assert sorted(ev.scheduled_time for ev in events) == ["08:00", "20:00"]


@pytest.mark.asyncio
async def test_create_legacy_frequency_builds_schedule(client):
    token, unit, me = await _ctx(client, "sched-legacy@example.com")
    h = _auth(token)
    today = datetime.date.today()
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Metformin",
            "frequency": "twice_daily",
            "reminder_times": ["09:00", "21:00"],
        },
    )
    assert body["schedule"] == {
        "pattern": "daily",
        "every": 1,
        "weekdays": [],
        "month_day": None,
        "cycle_on": None,
        "cycle_off": None,
        "anchor_date": today.isoformat(),
        "slots": [{"time": "09:00", "label": None}, {"time": "21:00", "label": None}],
        "remind": True,
        "tz": None,
    }
    assert body["frequency"] == "twice_daily"
    assert body["target_per_day"] == 2
    events = await _events(body["id"])
    assert sorted(ev.scheduled_time for ev in events) == ["09:00", "21:00"]
    assert all(ev.timezone is None for ev in events)  # legacy writes stay day-granular


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"schedule": {"pattern": "weekdays", "weekdays": [], "slots": [{"time": "08:00"}]}},
        {"schedule": {"pattern": "daily", "slots": [{"time": "08:00"}, {"time": "08:00"}]}},
        {"schedule": {"pattern": "interval", "every": 1, "slots": [{"time": "08:00"}]}},
        {"schedule": {"pattern": "monthly", "month_day": 29, "slots": [{"time": "08:00"}]}},
        {"schedule": {"pattern": "daily", "slots": [{"time": "08:00"}], "tz": "Mars/Base"}},
        {"frequency": "custom"},
        {"frequency": "bogus"},
    ],
    ids=[
        "empty-weekdays",
        "duplicate-times",
        "interval-every-1",
        "month-day-29",
        "unknown-tz",
        "custom-without-schedule",
        "bogus-frequency",
    ],
)
async def test_invalid_schedule_is_422(client, extra):
    token, unit, me = await _ctx(client, f"sched-422-{uuid.uuid4().hex[:8]}@example.com")
    r = await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Thing", **extra},
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_malformed_legacy_reminder_time_is_422_not_500(client):
    # reminder_times is a bare list[str] on the wire; a legacy value that cannot become a
    # dose slot must be the client's 422, never a server error (create AND edit).
    token, unit, me = await _ctx(client, "sched-badtime@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Thing", "frequency": "daily", "reminder_times": ["9am"]},
        headers=h,
    )
    assert r.status_code == 422, r.text
    sid = (await _create(client, unit, h, {"member_id": me, "name": "Thing"}))["id"]
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}", json={"reminder_times": ["25:00"]}, headers=h
    )
    assert r.status_code == 422, r.text
    # A frequency change (legacy rule 2) too: legacy_schedule skips a malformed STORED time,
    # but one a client sends is rejected, never silently dropped along with its reminder.
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}",
        json={"frequency": "twice_daily", "reminder_times": ["9:00", "21:00"]},
        headers=h,
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_legacy_patch_does_not_clobber_rich_schedule(client):
    token, unit, me = await _ctx(client, "sched-clobber@example.com")
    h = _auth(token)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Capecitabine",
            "schedule": {
                "pattern": "cycle",
                "cycle_on": 21,
                "cycle_off": 7,
                "slots": [{"time": "20:00"}],
                "remind": True,
                "tz": "UTC",
            },
        },
    )
    sid = body["id"]
    before = json.dumps(body["schedule"], sort_keys=True)
    ids = {ev.id for ev in await _events(sid)}
    assert len(ids) == 21

    # An old client re-sends the derived frequency and the same reminder times on every edit.
    out = await _patch(
        client,
        unit,
        h,
        sid,
        {
            "frequency": "custom",
            "reminder_times": ["20:00"],
            "name": "Renamed",
            "reminder_days_before": 0,
        },
    )
    assert json.dumps(out["schedule"], sort_keys=True) == before
    assert {ev.id for ev in await _events(sid)} == ids  # no rebuild
    # ...but the kept reminders follow the rename.
    listed = (await client.get(f"/families/{unit}/events", headers=h)).json()
    assert {e["title"] for e in listed if uuid.UUID(e["id"]) in ids} == {"Take Renamed"}

    out = await _patch(client, unit, h, sid, {"name": "Only name"})
    assert json.dumps(out["schedule"], sort_keys=True) == before
    assert {ev.id for ev in await _events(sid)} == ids

    # Old clients re-send the name on every save: an unchanged name re-encrypts nothing.
    titles = {ev.id: ev.title_ciphertext for ev in await _events(sid)}
    await _patch(client, unit, h, sid, {"name": "Only name", "frequency": "custom"})
    assert {ev.id: ev.title_ciphertext for ev in await _events(sid)} == titles


@pytest.mark.asyncio
async def test_legacy_patch_rules(client):
    token, unit, me = await _ctx(client, "sched-rules@example.com")
    h = _auth(token)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": "Vitamin D",
                "schedule": {
                    "pattern": "daily",
                    "slots": [{"time": "08:00", "label": "morning"}],
                    "remind": True,
                    "tz": "America/Denver",
                },
            },
        )
    )["id"]

    out = await _patch(client, unit, h, sid, {"reminder_times": ["07:00"]})
    assert out["schedule"]["slots"] == [{"time": "07:00", "label": None}]  # label dropped
    assert out["schedule"]["remind"] is True
    events = await _events(sid)
    assert [(ev.scheduled_time, ev.timezone) for ev in events] == [("07:00", "America/Denver")]

    out = await _patch(client, unit, h, sid, {"reminder_times": []})
    assert out["schedule"]["remind"] is False
    assert out["schedule"]["slots"] == [{"time": "07:00", "label": None}]  # slots unchanged
    assert await _events(sid) == []

    out = await _patch(client, unit, h, sid, {"frequency": "twice_daily"})
    s = out["schedule"]
    assert s["pattern"] == "daily"
    assert len(s["slots"]) == 2
    assert s["tz"] == "America/Denver"
    # A frequency-only change never switches reminders back on behind the user's back.
    assert s["remind"] is False
    assert out["frequency"] == "twice_daily"
    assert await _events(sid) == []


@pytest.mark.asyncio
async def test_patch_schedule_rebuilds_reminders(client):
    token, unit, me = await _ctx(client, "sched-rebuild@example.com")
    h = _auth(token)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": "Iron",
                "frequency": "daily",
                "reminder_times": ["09:00"],
            },
        )
    )["id"]
    old = {ev.id for ev in await _events(sid)}
    assert len(old) == 1

    out = await _patch(
        client,
        unit,
        h,
        sid,
        {
            "schedule": {
                "pattern": "interval",
                "every": 3,
                "slots": [{"time": "08:00"}],
                "remind": True,
                "tz": "UTC",
            }
        },
    )
    assert out["frequency"] == "custom"
    events = await _events(sid)
    assert len(events) == 1
    ev = events[0]
    assert ev.id not in old
    assert ev.recurrence_unit is not None and ev.recurrence_unit.value == "day"
    assert ev.recurrence_interval == 3
    assert ev.scheduled_time == "08:00"
    assert ev.timezone == "UTC"


@pytest.mark.asyncio
async def test_cycle_creates_one_event_per_on_day_and_stops_with_course(client):
    token, unit, me = await _ctx(client, "sched-cycle@example.com")
    h = _auth(token)
    today = datetime.date.today()
    cycle = {
        "pattern": "cycle",
        "cycle_on": 21,
        "cycle_off": 7,
        "slots": [{"time": "08:00"}, {"time": "20:00"}],
        "remind": True,
    }
    until = today + datetime.timedelta(days=40)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "kind": "medication",
                "name": "Course",
                "is_course": True,
                "ended_on": until.isoformat(),
                "schedule": cycle,
            },
        )
    )["id"]
    events = await _events(sid)
    assert len(events) == 42
    assert all(ev.recurrence_interval == 28 for ev in events)
    assert all(ev.recurrence_until == until for ev in events)
    assert {ev.scheduled_for for ev in events} == {
        today + datetime.timedelta(days=i) for i in range(21)
    }

    # A course that ends before a phase's first day never arms that phase (it would
    # otherwise nudge once after the course is over).
    short_end = today + datetime.timedelta(days=5)
    short = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "kind": "medication",
                "name": "Short course",
                "is_course": True,
                "ended_on": short_end.isoformat(),
                "schedule": {**cycle, "slots": [{"time": "08:00"}]},
            },
        )
    )["id"]
    short_events = await _events(short)
    assert len(short_events) == 6
    assert max(ev.scheduled_for for ev in short_events) == short_end


@pytest.mark.asyncio
async def test_due_today_and_adherence_are_schedule_aware(client):
    token, unit, me = await _ctx(client, "sched-due@example.com")
    h = _auth(token)
    today = datetime.date.today()
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Weekly shot",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [(today.weekday() + 1) % 7],  # tomorrow only
                "slots": [{"time": "09:00"}],
            },
        },
    )
    assert body["due_today"] is False
    assert body["taken_today"] is False
    assert body["target_per_day"] == 1

    supp = Supplement(
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        kind="supplement",
        active=True,
        frequency="custom",
        started_on=today - datetime.timedelta(days=27),
        ended_on=None,
        schedule={
            "pattern": "weekdays",
            "weekdays": [today.weekday()],
            "slots": [{"time": "09:00"}],
        },
        payload_ciphertext=b"",
    )
    # 28 active days hold exactly four of today's weekday.
    assert compute_adherence(supp, {today: 2}, today, spans=()) == pytest.approx(0.5)
    # 14 hold only two: below the minimum-history floor, so no figure yet.
    supp.started_on = today - datetime.timedelta(days=13)
    assert compute_adherence(supp, {today: 1}, today, spans=()) is None


@pytest.mark.asyncio
async def test_satisfied_days_need_every_slot(client):
    import app.db as _db

    token, unit, me = await _ctx(client, "sched-satisfied@example.com")
    h = _auth(token)
    today = datetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Twice on dose days",
            # Today's weekday only, twice: it derives "custom", so a target keyed on the
            # frequency string would read 1 and pass on the first dose.
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [today.weekday()],
                "slots": [{"time": "08:00"}, {"time": "20:00"}],
            },
        },
    )
    assert body["frequency"] == "custom"
    sid = body["id"]
    pair = (uuid.UUID(sid), today)
    off_day = (uuid.UUID(sid), yesterday)

    r = await client.post(f"/families/{unit}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    async with _db.SessionLocal() as session:
        assert await satisfied_supplement_days(session, {pair}) == set()

    r = await client.post(f"/families/{unit}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    async with _db.SessionLocal() as session:
        assert await satisfied_supplement_days(session, {pair}) == {pair}

    # A day the schedule expects nothing: any one dose satisfies it.
    async with _db.SessionLocal() as session:
        assert await satisfied_supplement_days(session, {off_day}) == set()
    r = await client.post(
        f"/families/{unit}/supplements/{sid}/log",
        json={"taken_on": yesterday.isoformat()},
        headers=h,
    )
    assert r.status_code == 201, r.text
    async with _db.SessionLocal() as session:
        assert await satisfied_supplement_days(session, {off_day}) == {off_day}


@pytest.mark.asyncio
async def test_reactivation_rearms_reminders(client):
    token, unit, me = await _ctx(client, "sched-react@example.com")
    h = _auth(token)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": "Statin",
                "schedule": {
                    "pattern": "daily",
                    "slots": [{"time": "08:00"}],
                    "remind": True,
                    "tz": "Europe/London",
                },
            },
        )
    )["id"]
    assert len(await _events(sid)) == 1

    await _patch(client, unit, h, sid, {"active": False})
    assert await _events(sid) == []

    out = await _patch(client, unit, h, sid, {"active": True})
    assert out["reminder_times"] == ["08:00"]
    events = await _events(sid)
    assert [(ev.scheduled_time, ev.timezone) for ev in events] == [("08:00", "Europe/London")]


@pytest.mark.asyncio
async def test_moving_a_schedule_to_another_zone_moves_its_reminders(client):
    token, unit, me = await _ctx(client, "sched-move@example.com")
    h = _auth(token)
    schedule = {
        "pattern": "daily",
        "slots": [{"time": "18:00"}],
        "remind": True,
        "tz": "Australia/Sydney",
    }
    row = await _create(client, unit, h, {"member_id": me, "name": "Statin", "schedule": schedule})
    out = await _patch(
        client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": "Europe/London"}}
    )
    assert out["schedule"] == {**row["schedule"], "tz": "Europe/London"}
    events = await _events(row["id"])
    assert [(ev.scheduled_time, ev.timezone) for ev in events] == [("18:00", "Europe/London")]


AKL, LAX = "Pacific/Auckland", "America/Los_Angeles"
# 09-07 (a Monday) 09:30 in Auckland is 09-06 14:30 in Los Angeles.
MONDAY_AKL = datetime.datetime(2026, 9, 6, 21, 30, tzinfo=datetime.UTC)
HOUR = datetime.timedelta(hours=1)


async def _dose_then_move(
    client, monkeypatch, email, old, new, *, at, logs, ended_on=None, **schedule
):
    """Log a dose per entry of ``logs`` at ``at``, move the schedule from ``old`` to ``new`` an
    hour later, and return (the item as listed, its doses' days)."""
    import app.db as _db

    _freeze_at(monkeypatch, at)
    token, unit, me = await _ctx(client, email)
    h = _auth(token)
    schedule = {"pattern": "daily", "slots": [{"time": "08:00"}], "remind": True} | schedule
    row = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Statin",
            "started_on": "2026-09-01",
            "ended_on": ended_on,
            "is_course": ended_on is not None,
            "schedule": {**schedule, "tz": old},
        },
    )
    for body in logs:
        body = {"taken_at": at.isoformat(), **body}
        r = await client.post(f"/families/{unit}/supplements/{row['id']}/log", json=body, headers=h)
        assert r.status_code == 201, r.text
    _freeze_at(monkeypatch, at + HOUR)
    await _patch(client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": new}})
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    async with _db.SessionLocal() as session:
        doses = await session.scalars(
            select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(row["id"]))
        )
        days = sorted(str(d.taken_on) for d in doses)
    return next(s for s in listed if s["id"] == row["id"]), days


ZRH, LON, DXB = "Europe/Zurich", "Europe/London", "Asia/Dubai"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old", "new", "slot", "at", "day", "taken_today"),
    [
        # Monday morning in Auckland is Sunday afternoon in Los Angeles: Sunday's dose.
        (AKL, LAX, "08:00", MONDAY_AKL, "2026-09-06", True),
        (LAX, AKL, "08:00", MONDAY_AKL, "2026-09-07", True),
        # 22:05 in Zurich is past midnight in Dubai, whose next 22:00 must still ask.
        (ZRH, DXB, "22:00", datetime.datetime(2026, 9, 8, 20, 5), "2026-09-08", False),
        # 07:00 in London is 23:00 the evening before in Los Angeles, eight hours early for 07:00.
        (LON, LAX, "07:00", datetime.datetime(2026, 9, 8, 6, 0), "2026-09-08", True),
    ],
)
async def test_a_move_files_a_dose_on_the_day_of_its_nearest_dose_time(
    client, monkeypatch, old, new, slot, at, day, taken_today
):
    out, days = await _dose_then_move(
        client,
        monkeypatch,
        "move-nearest@example.com",
        old,
        new,
        at=at.replace(tzinfo=datetime.UTC),
        logs=[{}],
        slots=[{"time": slot}],
    )
    assert (days, out["taken_today"]) == ([day], taken_today)


@pytest.mark.asyncio
async def test_a_move_keeps_a_finished_courses_last_dose_inside_it(client, monkeypatch):
    _, days = await _dose_then_move(
        client,
        monkeypatch,
        "move-course@example.com",
        LAX,
        AKL,
        at=MONDAY_AKL,
        logs=[{}],
        ended_on="2026-09-06",
    )
    assert days == ["2026-09-06"]


@pytest.mark.asyncio
async def test_a_weekly_dose_keeps_its_day_when_the_new_one_is_no_dose_day(client, monkeypatch):
    """Monday's dose, now taken on a Sunday, still covers Monday: nobody is asked twice."""
    _, days = await _dose_then_move(
        client,
        monkeypatch,
        "move-weekly@example.com",
        AKL,
        LAX,
        at=MONDAY_AKL,
        logs=[{}],
        pattern="weekdays",
        weekdays=[0],
    )
    assert days == ["2026-09-07"]


@pytest.mark.asyncio
async def test_a_dose_with_a_chosen_date_keeps_it_after_a_move(client, monkeypatch):
    _, days = await _dose_then_move(
        client,
        monkeypatch,
        "move-chosen@example.com",
        AKL,
        LAX,
        at=MONDAY_AKL,
        logs=[{"taken_on": "2026-09-05"}],
    )
    assert days == ["2026-09-05"]


@pytest.mark.asyncio
async def test_a_move_keeps_a_dose_inside_a_restarted_period(client, monkeypatch):
    """Paused on the 5th and restarted on the 7th: the 6th expects nothing, so it can't get it."""
    import app.db as _db

    _freeze_at(monkeypatch, MONDAY_AKL)
    token, unit, me = await _ctx(client, "move-restarted@example.com")
    h = _auth(token)
    schedule = {"pattern": "daily", "slots": [{"time": "08:00"}], "remind": False, "tz": AKL}
    body = {"member_id": me, "name": "Statin", "started_on": "2026-09-01", "schedule": schedule}
    row = await _create(client, unit, h, body)
    async with _db.SessionLocal() as session:
        sid = uuid.UUID(row["id"])
        span = await session.scalar(
            select(SupplementSpan).where(SupplementSpan.supplement_id == sid)
        )
        span.ended_on = datetime.date(2026, 9, 5)
        session.add(
            SupplementSpan(
                supplement_id=sid,
                family_id=span.family_id,
                member_id=span.member_id,
                started_on=datetime.date(2026, 9, 7),
            )
        )
        await session.commit()
    r = await client.post(
        f"/families/{unit}/supplements/{row['id']}/log",
        json={"taken_at": MONDAY_AKL.isoformat()},
        headers=h,
    )
    assert r.json()["taken_on"] == "2026-09-07"
    await _patch(client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": LAX}})
    async with _db.SessionLocal() as session:
        assert await session.scalar(
            select(SupplementIntake.taken_on).where(SupplementIntake.supplement_id == sid)
        ) == datetime.date(2026, 9, 7)


async def _reminded_doses_then_move(client, monkeypatch, email, old, new, slots, doses, now):
    """Doses that each answered a reminder, as ``(slot, UTC time taken)``, then a move at ``now``.
    Returns each dose's (day, the time of the reminder it still answers)."""
    import app.db as _db

    _freeze_at(monkeypatch, now)
    monkeypatch.setattr(
        "app.services.supplement._reminder_start",
        lambda s, _start, _today: ds.local_today(s.tz, now),
    )
    token, unit, me = await _ctx(client, email)
    h = _auth(token)
    schedule = {
        "pattern": "daily",
        "slots": [{"time": t} for t in slots],
        "remind": True,
        "tz": old,
    }
    body = {"member_id": me, "name": "Statin", "started_on": "2026-09-01", "schedule": schedule}
    row = await _create(client, unit, h, body)
    sid = uuid.UUID(row["id"])
    event_of = {ev.scheduled_time: ev.id for ev in await _events(row["id"])}
    async with _db.SessionLocal() as session:
        for slot, at in doses:
            day = ds.local_today(old, at)
            session.add(
                SupplementIntake(
                    family_id=uuid.UUID(unit),
                    supplement_id=sid,
                    member_id=uuid.UUID(me),
                    taken_on=day,
                    taken_at=at,
                    reminder_event_id=event_of[slot],
                    reminder_on=day,
                )
            )
        await session.commit()
    await _patch(client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": new}})
    time_of = {ev.id: ev.scheduled_time for ev in await _events(row["id"])}
    async with _db.SessionLocal() as session:
        rows = await session.scalars(
            select(SupplementIntake)
            .where(SupplementIntake.supplement_id == sid)
            .order_by(SupplementIntake.taken_at)
        )
        return [(str(d.taken_on), time_of.get(d.reminder_event_id)) for d in rows]


@pytest.mark.asyncio
async def test_a_move_west_after_days_of_reminder_doses_saves(client, monkeypatch):
    """The 6th's dose moves to the 5th, whose own dose is older than two days and stays."""
    day = 24 * HOUR
    got = await _reminded_doses_then_move(
        client,
        monkeypatch,
        "move-days@example.com",
        AKL,
        LAX,
        ["08:00"],
        [("08:00", MONDAY_AKL - n * day - (n == 2) * HOUR) for n in (2, 1, 0)],
        MONDAY_AKL,
    )
    assert [on for on, _ in got] == ["2026-09-05", "2026-09-05", "2026-09-06"]


@pytest.mark.asyncio
async def test_an_evening_dose_that_becomes_the_morning_one_leaves_the_evening_to_ask(
    client, monkeypatch
):
    """20:00 in Zurich is 03:00 the next day in Tokyo, closest to 08:00 there."""
    at = datetime.datetime(2026, 9, 7, 18, 0, tzinfo=datetime.UTC)
    got = await _reminded_doses_then_move(
        client,
        monkeypatch,
        "move-evening@example.com",
        ZRH,
        "Asia/Tokyo",
        ["08:00", "20:00"],
        [("20:00", at)],
        at + HOUR,
    )
    assert got == [("2026-09-08", None)]


@pytest.mark.asyncio
async def test_doses_of_two_days_can_land_on_one_day_after_a_move(client, monkeypatch):
    """Both doses named the same reminder, which can have only one dose a day."""
    import app.db as _db

    _freeze_at(monkeypatch, MONDAY_AKL)
    token, unit, me = await _ctx(client, "move-merge@example.com")
    h = _auth(token)
    row = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Statin",
            "started_on": "2026-09-01",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "20:00"}],
                "remind": True,
                "tz": AKL,
            },
        },
    )
    (event,) = await _events(row["id"])
    late = MONDAY_AKL - 11 * HOUR  # 22:30 on the 6th in Auckland, 03:30 on the 6th in LA
    async with _db.SessionLocal() as session:
        for at, day in ((late, 6), (MONDAY_AKL, 7)):
            session.add(
                SupplementIntake(
                    family_id=uuid.UUID(unit),
                    supplement_id=uuid.UUID(row["id"]),
                    member_id=uuid.UUID(me),
                    taken_on=datetime.date(2026, 9, day),
                    taken_at=at,
                    reminder_event_id=event.id,
                    reminder_on=datetime.date(2026, 9, day),
                )
            )
        await session.commit()
    await _patch(client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": LAX}})
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    assert next(s for s in listed if s["id"] == row["id"])["doses_today"] == 2


@pytest.mark.asyncio
async def test_a_dose_ticked_off_in_the_calendar_moves_with_its_reminder(client, monkeypatch):
    """It has no time of its own, and still answers the 14:00 reminder, not the skipped 08:00."""
    import app.db as _db

    at = datetime.datetime(2026, 9, 7, 2, 5, tzinfo=datetime.UTC)  # 14:05, Monday, in Auckland
    _freeze_at(monkeypatch, at)
    monkeypatch.setattr(
        "app.services.supplement._reminder_start",
        lambda s, _start, _today: ds.local_today(s.tz, at),
    )
    token, unit, me = await _ctx(client, "move-calendar@example.com")
    h = _auth(token)
    schedule = {
        "pattern": "daily",
        "slots": [{"time": "08:00"}, {"time": "14:00"}],
        "remind": True,
        "tz": AKL,
    }
    row = await _create(
        client,
        unit,
        h,
        {"member_id": me, "name": "Statin", "started_on": "2026-09-01", "schedule": schedule},
    )
    event = (await _events(row["id"]))[1]
    assert event.scheduled_time == "14:00"
    monday = datetime.date(2026, 9, 7)
    async with _db.SessionLocal() as session:
        session.add(
            SupplementIntake(
                family_id=uuid.UUID(unit),
                supplement_id=uuid.UUID(row["id"]),
                member_id=uuid.UUID(me),
                taken_on=monday,
                created_at=at,
                reminder_event_id=event.id,
                reminder_on=monday,
            )
        )
        await session.commit()
    await _patch(client, unit, h, row["id"], {"schedule": {**row["schedule"], "tz": LAX}})
    moved = {ev.id: ev.scheduled_time for ev in await _events(row["id"])}
    async with _db.SessionLocal() as session:
        dose = await session.scalar(
            select(SupplementIntake).where(SupplementIntake.supplement_id == uuid.UUID(row["id"]))
        )
    sunday = datetime.date(2026, 9, 6)
    assert (dose.taken_on, dose.reminder_on) == (sunday, sunday)
    assert moved[dose.reminder_event_id] == "14:00"


@pytest.mark.asyncio
async def test_a_weekly_row_without_a_start_date_is_sent_with_its_weekday(client):
    """Every reader gets the day the item was added, so none has to guess the weekday."""
    import app.db as _db

    token, unit, me = await _ctx(client, "sched-undated@example.com")
    async with _db.SessionLocal() as session:
        supp = Supplement(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(me),
            kind="supplement",
            active=True,
            frequency="weekly",
            started_on=None,
            schedule=None,
            payload_ciphertext=b"",
            created_at=datetime.datetime(2026, 9, 8, 12, tzinfo=datetime.UTC),  # a Tuesday
        )
        session.add(supp)
        await session.commit()
        sid = str(supp.id)
    listed = (await client.get(f"/families/{unit}/supplements", headers=_auth(token))).json()
    row = next(s for s in listed if s["id"] == sid)
    assert (row["schedule"]["weekdays"], row["schedule"]["anchor_date"]) == ([1], "2026-09-08")


@pytest.mark.asyncio
async def test_list_exposes_schedule_for_legacy_rows(client):
    import app.db as _db

    token, unit, me = await _ctx(client, "sched-legacyrow@example.com")
    h = _auth(token)
    today = datetime.date.today()
    saturday = today + datetime.timedelta(days=(5 - today.weekday()) % 7)
    started = saturday - datetime.timedelta(days=4)  # a Tuesday: the weekday must come
    # from the reminder event, not from the start date.
    async with _db.SessionLocal() as session:
        supp = Supplement(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(me),
            kind="supplement",
            active=True,
            frequency="weekly",
            started_on=started,
            schedule=None,
            payload_ciphertext=b"",
        )
        session.add(supp)
        await session.flush()
        session.add(
            CalendarEvent(
                family_id=supp.family_id,
                member_id=supp.member_id,
                event_type=EventType.supplement,
                supplement_id=supp.id,
                scheduled_for=saturday,
                scheduled_time="10:00",
                status=EventStatus.scheduled,
                title_ciphertext=b"",
            )
        )
        await session.commit()
        sid = str(supp.id)

    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    row = next(s for s in listed if s["id"] == sid)
    assert row["schedule"]["pattern"] == "weekdays"
    assert row["schedule"]["weekdays"] == [5]
    assert row["schedule"]["slots"] == [{"time": "10:00", "label": None}]
    assert row["frequency"] == "weekly"
    assert row["target_per_day"] == 1


async def _insert_legacy_row(
    unit: str, me: str, *, frequency: str, started_on: datetime.date, events: list[tuple]
) -> str:
    """A pre-0156 row (``schedule`` NULL) with scheduled reminder events ``(day, time)``."""
    import app.db as _db

    async with _db.SessionLocal() as session:
        supp = Supplement(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(me),
            kind="supplement",
            active=True,
            frequency=frequency,
            started_on=started_on,
            schedule=None,
            payload_ciphertext=b"",
        )
        session.add(supp)
        await session.flush()
        for day, time in events:
            session.add(
                CalendarEvent(
                    family_id=supp.family_id,
                    member_id=supp.member_id,
                    event_type=EventType.supplement,
                    supplement_id=supp.id,
                    scheduled_for=day,
                    scheduled_time=time,
                    status=EventStatus.scheduled,
                    title_ciphertext=b"",
                )
            )
        await session.commit()
        return str(supp.id)


@pytest.mark.asyncio
async def test_legacy_row_adherence_uses_the_listed_schedule(client):
    # A pre-0156 weekly row takes its weekday from its reminder event. Adherence must use that
    # same schedule, not re-derive one from the start date's weekday.
    token, unit, me = await _ctx(client, "sched-legacy-adh@example.com")
    today = datetime.date.today()
    tomorrow = today + datetime.timedelta(days=1)
    sid = await _insert_legacy_row(
        unit, me, frequency="weekly", started_on=today, events=[(tomorrow, "10:00")]
    )
    listed = (await client.get(f"/families/{unit}/supplements", headers=_auth(token))).json()
    row = next(s for s in listed if s["id"] == sid)
    assert row["schedule"]["weekdays"] == [tomorrow.weekday()]
    assert row["due_today"] is False
    assert row["adherence_30d"] is None  # no dose expected yet (today isn't its weekday)


@pytest.mark.asyncio
async def test_malformed_stored_reminder_time_does_not_break_the_list(client):
    # The old API stored reminder_times unvalidated ("9:00" fits VARCHAR(5)). Such a time can't
    # be a dose slot; it is skipped, never a 500 for the whole family's list.
    token, unit, me = await _ctx(client, "sched-legacy-bad@example.com")
    h = _auth(token)
    today = datetime.date.today()
    sid = await _insert_legacy_row(
        unit, me, frequency="daily", started_on=today, events=[(today, "9:00"), (today, "20:00")]
    )
    r = await client.get(f"/families/{unit}/supplements", headers=h)
    assert r.status_code == 200, r.text
    row = next(s for s in r.json() if s["id"] == sid)
    assert row["schedule"]["slots"] == [{"time": "20:00", "label": None}]
    assert row["reminder_times"] == ["20:00"]
    # An old client re-sends what it was shown: an edit, not an error.
    out = await _patch(
        client, unit, h, sid, {"notes": "x", "frequency": "daily", "reminder_times": ["20:00"]}
    )
    assert out["schedule"]["slots"] == [{"time": "20:00", "label": None}]


@pytest.mark.asyncio
async def test_intake_answer_with_custom_frequency_applies_as_needed(client):
    # "custom" only summarises a richer schedule, and an intake answer carries none. An intake
    # (answers aren't validated against the catalog options) must not turn it into a 500.
    token, unit, me = await _ctx(client, "sched-intake@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/members/{me}/intake-submissions",
        json={"answers": {"medications": [{"name": "Mystery", "frequency": "custom"}]}},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "applied"
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    med = next(s for s in listed if s["name"] == "Mystery")
    assert med["frequency"] == "as_needed"
    assert med["schedule"]["pattern"] == "as_needed"


@pytest.mark.asyncio
async def test_course_end_change_moves_the_reminder_end(client):
    token, unit, me = await _ctx(client, "sched-course-end@example.com")
    h = _auth(token)
    today = datetime.date.today()
    end = today + datetime.timedelta(days=10)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "kind": "medication",
                "name": "Antibiotic",
                "is_course": True,
                "ended_on": end.isoformat(),
                "schedule": {
                    "pattern": "daily",
                    "slots": [{"time": "08:00"}, {"time": "20:00"}],
                    "remind": True,
                },
            },
        )
    )["id"]
    assert {ev.recurrence_until for ev in await _events(sid)} == {end}

    # The schedule is unchanged (an old client re-sends it), only the course end moves.
    later = today + datetime.timedelta(days=20)
    await _patch(
        client,
        unit,
        h,
        sid,
        {
            "ended_on": later.isoformat(),
            "frequency": "twice_daily",
            "reminder_times": ["08:00", "20:00"],
        },
    )
    events = await _events(sid)
    assert len(events) == 2
    assert {ev.recurrence_until for ev in events} == {later}

    # Ongoing now: the reminders no longer stop.
    await _patch(client, unit, h, sid, {"is_course": False})
    events = await _events(sid)
    assert len(events) == 2
    assert {ev.recurrence_until for ev in events} == {None}


@pytest.mark.asyncio
async def test_legacy_times_keep_labels_where_index_and_time_match(client):
    token, unit, me = await _ctx(client, "sched-labels@example.com")
    h = _auth(token)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": "Metformin",
                "schedule": {
                    "pattern": "daily",
                    "slots": [
                        {"time": "08:00", "label": "with_breakfast"},
                        {"time": "18:30", "label": "with_dinner"},
                    ],
                    "remind": True,
                },
            },
        )
    )["id"]
    out = await _patch(client, unit, h, sid, {"reminder_times": ["07:00", "18:30"]})
    assert out["schedule"]["slots"] == [
        {"time": "07:00", "label": None},  # time moved: its label no longer applies
        {"time": "18:30", "label": "with_dinner"},  # same index, same time: kept
    ]


@pytest.mark.asyncio
async def test_old_client_times_keep_the_dose_count(client):
    # A twice-daily item with ONE reminder time: an old client re-sends "twice_daily" with a
    # new single time. The frequency it sent says two doses, so the item stays twice a day.
    token, unit, me = await _ctx(client, "sched-count@example.com")
    h = _auth(token)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Twice",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "08:00"}, {"label": "bedtime"}],
                "remind": True,
            },
        },
    )
    assert body["frequency"] == "twice_daily"
    out = await _patch(
        client,
        unit,
        h,
        body["id"],
        {"frequency": "twice_daily", "reminder_times": ["09:00"]},
    )
    assert out["schedule"]["slots"] == [
        {"time": "09:00", "label": None},
        {"time": None, "label": "bedtime"},
    ]
    assert out["frequency"] == "twice_daily"
    assert out["target_per_day"] == 2
    assert [ev.scheduled_time for ev in await _events(body["id"])] == ["09:00"]


@pytest.mark.asyncio
async def test_reminder_times_without_a_frequency_keep_the_dose_count(client):
    # Times alone say WHEN to remind, not how many doses a day: with no frequency in the request
    # the current one still stands, so fewer times than doses pad with untimed slots.
    token, unit, me = await _ctx(client, "sched-count-times@example.com")
    h = _auth(token)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Twice",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "08:00"}, {"label": "bedtime"}],
                "remind": True,
            },
        },
    )
    out = await _patch(client, unit, h, body["id"], {"reminder_times": ["09:00"]})
    assert out["schedule"]["slots"] == [
        {"time": "09:00", "label": None},
        {"time": None, "label": "bedtime"},
    ]
    assert (out["frequency"], out["target_per_day"]) == ("twice_daily", 2)
    assert [ev.scheduled_time for ev in await _events(body["id"])] == ["09:00"]


@pytest.mark.asyncio
async def test_old_client_edit_of_a_custom_item_keeps_its_reminders(client):
    # An old app shows no time pickers for a frequency it doesn't know, so an edit
    # of a `custom` item re-sends `reminder_times: []` beside it. Read as "reminders off", that
    # silently disarmed a chemo cycle's reminders. A `custom` request's times say nothing.
    token, unit, me = await _ctx(client, "sched-custom-old@example.com")
    h = _auth(token)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Capecitabine",
            "schedule": {
                "pattern": "cycle",
                "cycle_on": 21,
                "cycle_off": 7,
                "slots": [{"time": "20:00"}],
                "remind": True,
                "tz": "UTC",
            },
        },
    )
    sid = body["id"]
    ids = {ev.id for ev in await _events(sid)}
    assert len(ids) == 21

    out = await _patch(
        client, unit, h, sid, {"frequency": "custom", "reminder_times": [], "name": "x"}
    )
    assert out["schedule"] == body["schedule"]
    assert out["reminder_times"] == ["20:00"]
    assert {ev.id for ev in await _events(sid)} == ids

    # Other times beside `custom` are ignored the same way: only a `schedule` changes them.
    out = await _patch(client, unit, h, sid, {"frequency": "custom", "reminder_times": ["07:00"]})
    assert out["schedule"] == body["schedule"]
    assert {ev.id for ev in await _events(sid)} == ids


@pytest.mark.asyncio
async def test_old_client_edit_of_a_paused_item_keeps_its_reminders(client):
    # A paused item has no reminder events, so an old client is shown reminder_times [] and
    # re-sends it on save. That says nothing about reminders: reactivating still re-arms.
    token, unit, me = await _ctx(client, "sched-paused@example.com")
    h = _auth(token)
    sid = (
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": "Statin",
                "schedule": {"pattern": "daily", "slots": [{"time": "08:00"}], "remind": True},
            },
        )
    )["id"]
    await _patch(client, unit, h, sid, {"active": False})
    out = await _patch(
        client, unit, h, sid, {"name": "Statin 20", "frequency": "daily", "reminder_times": []}
    )
    assert out["schedule"]["remind"] is True
    await _patch(client, unit, h, sid, {"active": True})
    assert [ev.scheduled_time for ev in await _events(sid)] == ["08:00"]

    # Reactivating from the old client's form (the same empty list alongside) re-arms too.
    await _patch(client, unit, h, sid, {"active": False})
    await _patch(client, unit, h, sid, {"active": True, "frequency": "daily", "reminder_times": []})
    assert [ev.scheduled_time for ev in await _events(sid)] == ["08:00"]


@pytest.mark.asyncio
async def test_inactive_item_reports_its_schedule_times(client):
    # A paused item has no reminder events, but its schedule still reminds. Its Out reports the
    # schedule's timed slots, so an old client echoes them back (not the [] that reads as
    # "reminders off") and reactivating re-arms. Active items keep the event-derived list.
    token, unit, me = await _ctx(client, "sched-inactive-times@example.com")
    h = _auth(token)
    daily = {"pattern": "daily", "slots": [{"time": "20:00"}, {"time": "08:00"}]}
    sid = (
        await _create(
            client,
            unit,
            h,
            {"member_id": me, "name": "Statin", "schedule": {**daily, "remind": True}},
        )
    )["id"]
    quiet = (await _create(client, unit, h, {"member_id": me, "name": "Quiet", "schedule": daily}))[
        "id"
    ]
    paused = await _patch(client, unit, h, sid, {"active": False})
    assert await _events(sid) == []
    assert paused["reminder_times"] == ["08:00", "20:00"]
    assert (await _patch(client, unit, h, quiet, {"active": False}))["reminder_times"] == []
    listed = (
        await client.get(
            f"/families/{unit}/supplements", params={"include_inactive": "true"}, headers=h
        )
    ).json()
    assert {s["id"]: s["reminder_times"] for s in listed} == {
        sid: ["08:00", "20:00"],
        quiet: [],
    }

    # An old client re-saves the paused item with what it was shown.
    out = await _patch(
        client,
        unit,
        h,
        sid,
        {
            "name": "x",
            "frequency": paused["frequency"],
            "reminder_times": paused["reminder_times"],
        },
    )
    assert out["schedule"]["remind"] is True
    assert await _events(sid) == []  # still paused: nothing armed yet
    # One that cached the old empty list says nothing about reminders either.
    out = await _patch(client, unit, h, sid, {"reminder_times": [], "name": "x"})
    assert out["schedule"]["remind"] is True

    out = await _patch(client, unit, h, sid, {"active": True})
    assert sorted(ev.scheduled_time for ev in await _events(sid)) == ["08:00", "20:00"]
    assert out["reminder_times"] == ["08:00", "20:00"]


@pytest.mark.asyncio
async def test_resaving_the_same_schedule_keeps_reminders(client):
    # A new client sends `schedule` on every save; an unchanged one must not delete and
    # recreate every reminder (that also drops their notifications).
    token, unit, me = await _ctx(client, "sched-resave@example.com")
    h = _auth(token)
    body = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Methotrexate",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [0, 2, 4],
                "slots": [{"time": "08:00"}],
                "remind": True,
                "tz": "UTC",
            },
        },
    )
    ids = {ev.id for ev in await _events(body["id"])}
    assert len(ids) == 1
    out = await _patch(
        client, unit, h, body["id"], {"name": "Methotrexate", "schedule": body["schedule"]}
    )
    assert out["schedule"] == body["schedule"]
    assert {ev.id for ev in await _events(body["id"])} == ids
    # Equal once normalised and anchored counts as unchanged too: no anchor (the server fills
    # the same one), days out of order and repeated, a field the pattern doesn't use.
    same = {
        "pattern": "weekdays",
        "weekdays": [4, 0, 2, 0],
        "month_day": 5,
        "slots": [{"time": "08:00"}],
        "remind": True,
        "tz": "UTC",
    }
    out = await _patch(client, unit, h, body["id"], {"schedule": same})
    assert out["schedule"] == body["schedule"]
    assert {ev.id for ev in await _events(body["id"])} == ids


@pytest.mark.asyncio
async def test_events_published_when_reminders_change(client, monkeypatch):
    import app.api.supplement as supplement_api

    published: list[str] = []
    real_publish = supplement_api.publish_change

    async def _capture(redis, family_id, resource):
        published.append(resource)
        await real_publish(redis, family_id, resource)

    monkeypatch.setattr(supplement_api, "publish_change", _capture)
    token, unit, me = await _ctx(client, "sched-publish@example.com")
    h = _auth(token)
    daily = {"pattern": "daily", "slots": [{"time": "08:00"}]}

    await _create(client, unit, h, {"member_id": me, "name": "Quiet", "schedule": daily})
    assert published == ["supplements"]  # no reminders: the calendar has nothing new
    published.clear()
    sid = (
        await _create(
            client,
            unit,
            h,
            {"member_id": me, "name": "Loud", "schedule": {**daily, "remind": True}},
        )
    )["id"]
    assert published == ["supplements", "events"]
    published.clear()

    await _patch(client, unit, h, sid, {"notes": "with water"})
    assert published == ["supplements"]
    published.clear()

    later = (datetime.date.today() + datetime.timedelta(days=9)).isoformat()
    for body in (
        {"schedule": {**daily, "slots": [{"time": "09:00"}], "remind": True}},
        {"reminder_times": ["10:00"]},
        {"frequency": "twice_daily"},
        {"is_course": True, "ended_on": later},
        {"active": False},
        {"active": True},
    ):
        await _patch(client, unit, h, sid, body)
        assert published == ["supplements", "events"], body
        published.clear()


@pytest.mark.asyncio
async def test_assistant_and_report_describe_the_schedule(client):
    import app.db as _db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    token, unit, me = await _ctx(client, "sched-describe@example.com")
    h = _auth(token)
    user_id = (await client.get("/me", headers=h)).json()["id"]
    await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Methotrexate",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [0, 2, 4],
                "slots": [{"time": "08:00"}],
            },
        },
    )

    r = await client.get(
        f"/families/{unit}/members/{me}/report", params={"sections": "supplements"}, headers=h
    )
    assert r.status_code == 200, r.text
    med = next(s for s in r.json()["supplements"] if s["name"] == "Methotrexate")
    assert med["frequency"] == "Mon, Wed, Fri · 08:00"

    async with _db.SessionLocal() as session:
        chunks = await gather_structured_context(
            session,
            uuid.UUID(unit),
            Principal.user(user_id),
            user_id=uuid.UUID(user_id),
            member_id=uuid.UUID(me),
        )
    assert "Methotrexate (Mon, Wed, Fri · 08:00)" in "\n".join(c.text for c in chunks)


async def _regimen_snapshot(client, token: str, unit: str, sid: str):
    """The record-explanation source snapshot of one regimen, as the explainer loads it."""
    import app.db as _db
    from app.schemas.record_explanations import SourceRef
    from app.security.principal import Principal
    from app.services.record_explanations.sources import load_source

    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with _db.SessionLocal() as session:
        return await load_source(
            session,
            uuid.UUID(unit),
            SourceRef(kind="supplement", id=uuid.UUID(sid)),
            Principal.user(user_id),
            user_id=uuid.UUID(user_id),
        )


@pytest.mark.asyncio
async def test_regimen_explanation_reads_the_schedule(client):
    # "custom" alone says nothing about when a dose is taken. The explanation's evidence must
    # carry the schedule itself, and a schedule edit must change the source revision, or a saved
    # explanation of the OLD schedule keeps reading as current.
    token, unit, me = await _ctx(client, "sched-explain@example.com")
    h = _auth(token)
    created = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Methotrexate",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [0, 2, 4],
                "slots": [{"time": "08:00"}],
            },
        },
    )
    snap = await _regimen_snapshot(client, token, unit, created["id"])
    assert snap.canonical["frequency"] == "custom"
    assert snap.canonical["schedule"] == created["schedule"]
    assert '"weekdays": [0, 2, 4]' in "\n".join(b.text for b in snap.blocks)

    # Still "custom" afterwards: only the schedule tells the two revisions apart.
    await _patch(
        client,
        unit,
        h,
        created["id"],
        {"schedule": {"pattern": "weekdays", "weekdays": [1, 3], "slots": [{"time": "08:00"}]}},
    )
    changed = await _regimen_snapshot(client, token, unit, created["id"])
    assert changed.canonical["frequency"] == "custom"
    assert changed.canonical["schedule"]["weekdays"] == [1, 3]
    assert changed.revision != snap.revision


@pytest.mark.asyncio
async def test_regimen_explanation_frequency_matches_the_listed_row(client):
    # 0156 backfills a schedule but leaves `frequency` as stored, so a "daily" item with two
    # reminder times reads as two slots while its column still says "daily". The
    # explanation must see the frequency the app shows, derived from the same schedule, never a
    # pair that contradicts itself.
    import app.db as _db

    token, unit, me = await _ctx(client, "sched-explain-drift@example.com")
    h = _auth(token)
    created = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "name": "Vitamin D",
            "frequency": "twice_daily",
            "reminder_times": ["08:00", "20:00"],
        },
    )
    async with _db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(created["id"]))
        assert supp is not None
        supp.frequency = "daily"  # what the backfill leaves behind
        await session.commit()
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    row = next(s for s in listed if s["id"] == created["id"])
    assert row["frequency"] == "twice_daily"
    snap = await _regimen_snapshot(client, token, unit, created["id"])
    assert snap.canonical["frequency"] == row["frequency"]
    assert snap.canonical["schedule"] == row["schedule"]


# --- timing reconciliation -------------------------

_TIMING_DETAIL = {
    "code": "schedule_label_time_conflict",
    "message": "Check timing: ‘At night’ is saved with 08:00.",
    "slot_index": 0,
    "label": "night",
    "time": "08:00",
    "default_time": "21:00",
}


def _freeze(monkeypatch) -> None:
    import app.api.supplement as api

    monkeypatch.setattr(api, "_today", lambda: datetime.date(2026, 9, 7))
    monkeypatch.setattr(
        api, "_now", lambda: datetime.datetime(2026, 9, 7, 12, 0, tzinfo=datetime.UTC)
    )


async def _seed_legacy_timing(client, unit: str, h: dict, me: str) -> dict:
    """A regimen stored with 'At night' at 08:00 — written straight into the DB, as an older
    editor could leave it; the API no longer creates one."""
    import app.db as _db

    created = await _create(
        client,
        unit,
        h,
        {
            "member_id": me,
            "kind": "medication",
            "name": "Test medicine",
            "dose": 2.5,
            "dose_unit": "mg",
            "started_on": "2026-09-07",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "21:00", "label": "night"}],
                "remind": True,
                "tz": "Europe/London",
            },
        },
    )
    async with _db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(created["id"]))
        assert supp is not None
        supp.schedule = {**supp.schedule, "slots": [{"time": "08:00", "label": "night"}]}
        events = await session.execute(
            select(CalendarEvent).where(CalendarEvent.supplement_id == supp.id)
        )
        for ev in events.scalars():
            ev.scheduled_time = "08:00"
        await session.commit()
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    return next(s for s in listed if s["id"] == created["id"])


async def _stored(sid: str) -> tuple[dict, str]:
    import app.db as _db

    async with _db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        assert supp is not None
        return supp.schedule, supp.frequency


@pytest.mark.asyncio
async def test_unrelated_edits_keep_a_stored_timing_conflict(client, monkeypatch):
    _freeze(monkeypatch)
    token, unit, me = await _ctx(client, "timing-t6@example.com")
    h = _auth(token)
    row = await _seed_legacy_timing(client, unit, h, me)
    sid = row["id"]
    stored = await _stored(sid)
    assert stored[0]["slots"] == [{"time": "08:00", "label": "night"}]
    assert stored[0]["tz"] == "Europe/London"
    ids = {ev.id for ev in await _events(sid)}
    assert len(ids) == 1
    for body in (
        {"dose": 3, "dose_unit": "mg"},
        {"name": "Renamed medicine"},
        {"exclude_from_processing": True},
        {"name": "Renamed medicine", "schedule": row["schedule"]},  # full echo
        {"frequency": "custom", "reminder_times": []},  # old client, custom
        {"frequency": "daily", "reminder_times": ["08:00"]},  # unchanged derived echo
    ):
        out = await _patch(client, unit, h, sid, body)
        assert out["schedule"] == row["schedule"], body
        assert await _stored(sid) == stored, body
        events = await _events(sid)
        assert {ev.id for ev in events} == ids, body
        assert [ev.scheduled_time for ev in events] == ["08:00"], body
        assert [ev.timezone for ev in events] == ["Europe/London"], body
    # Paused, an old client re-sends reminder_times [] on every save: no change either.
    await _patch(client, unit, h, sid, {"active": False})
    out = await _patch(client, unit, h, sid, {"frequency": "daily", "reminder_times": []})
    assert out["schedule"]["slots"] == [{"time": "08:00", "label": "night"}]
    assert out["schedule"]["remind"] is True


@pytest.mark.asyncio
async def test_changed_schedule_keeping_the_conflict_is_a_typed_422(client, monkeypatch):
    _freeze(monkeypatch)
    token, unit, me = await _ctx(client, "timing-t7@example.com")
    h = _auth(token)
    row = await _seed_legacy_timing(client, unit, h, me)
    sid = row["id"]
    stored = await _stored(sid)
    ids = {ev.id for ev in await _events(sid)}
    for change in (
        {"remind": False},
        {"anchor_date": "2026-09-08"},
        {"pattern": "weekdays", "weekdays": [0]},
    ):
        r = await client.patch(
            f"/families/{unit}/supplements/{sid}",
            json={"name": "Changed", "dose": 9, "schedule": {**row["schedule"], **change}},
            headers=h,
        )
        assert r.status_code == 422, r.text
        assert r.json() == {"detail": _TIMING_DETAIL}
        assert "Test medicine" not in r.text and "Changed" not in r.text
        # Nothing written: schedule, name, dose and reminders as they were.
        assert await _stored(sid) == stored
        assert {ev.id for ev in await _events(sid)} == ids
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    same = next(s for s in listed if s["id"] == sid)
    assert (same["name"], same["dose"]) == ("Test medicine", 2.5)
    # An explicit reconciliation is an ordinary successful PATCH.
    out = await _patch(
        client,
        unit,
        h,
        sid,
        {"schedule": {**row["schedule"], "slots": [{"time": "08:00", "label": None}]}},
    )
    assert out["schedule"]["slots"] == [{"time": "08:00", "label": None}]
    assert out["schedule"]["tz"] == "Europe/London"


@pytest.mark.asyncio
async def test_new_create_with_a_timing_conflict_writes_nothing(client, monkeypatch):
    _freeze(monkeypatch)
    token, unit, me = await _ctx(client, "timing-create@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "kind": "medication",
            "name": "Test medicine",
            "dose": 2.5,
            "dose_unit": "mg",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "08:00", "label": "night"}, {"time": "12:00"}],
                "remind": True,
                "tz": "Europe/London",
            },
        },
        headers={**h, "Idempotency-Key": "timing-create-1"},
    )
    assert r.status_code == 422, r.text
    assert r.json() == {"detail": _TIMING_DETAIL}
    listed = (
        await client.get(f"/families/{unit}/supplements?include_inactive=true", headers=h)
    ).json()
    assert listed == []
    import app.db as _db

    async with _db.SessionLocal() as session:
        events = await session.execute(
            select(CalendarEvent).where(CalendarEvent.family_id == uuid.UUID(unit))
        )
        assert [ev for ev in events.scalars() if ev.supplement_id is not None] == []


@pytest.mark.asyncio
async def test_timing_conflict_on_a_foreign_family_item_stays_404(client, monkeypatch):
    _freeze(monkeypatch)
    token, unit, me = await _ctx(client, "timing-owner@example.com")
    h = _auth(token)
    row = await _seed_legacy_timing(client, unit, h, me)
    other, other_unit, _ = await _ctx(client, "timing-other@example.com")
    r = await client.patch(
        f"/families/{other_unit}/supplements/{row['id']}",
        json={"schedule": {**row["schedule"], "remind": False}},
        headers=_auth(other),
    )
    assert r.status_code == 404, r.text


# --- history availability -----------------------------


@pytest.mark.asyncio
async def test_list_explains_why_there_is_no_adherence_figure_yet(client, monkeypatch):
    """The list carries `adherence_availability` beside `adherence_30d`, from the same schedule
    day and 30-day window: daily waits 3 days, weekly 15, monthly never gets there, an
    as-needed item has none."""
    _freeze(monkeypatch)
    token, unit, me = await _ctx(client, "history-availability@example.com")
    h = _auth(token)
    schedules = {
        "Daily": {"pattern": "daily", "slots": [{"time": "08:00"}], "tz": "Europe/London"},
        "Weekly": {
            "pattern": "weekdays",
            "weekdays": [0],
            "slots": [{"time": "08:00"}],
            "tz": "Europe/London",
        },
        "Monthly": {
            "pattern": "monthly",
            "month_day": 7,
            "slots": [{"time": "08:00"}],
            "tz": "Europe/London",
        },
        "Prn": {"pattern": "as_needed", "tz": "Europe/London"},
    }
    for name, schedule in schedules.items():
        await _create(
            client,
            unit,
            h,
            {"member_id": me, "name": name, "started_on": "2026-09-07", "schedule": schedule},
        )
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    by_name = {s["name"]: s for s in listed}
    assert by_name["Daily"]["adherence_availability"] == {
        "status": "waiting",
        "minimum_days": 3,
        "available_on": "2026-09-10",
    }
    assert by_name["Weekly"]["adherence_availability"] == {
        "status": "waiting",
        "minimum_days": 15,
        "available_on": "2026-09-22",
    }
    assert by_name["Monthly"]["adherence_availability"] == {
        "status": "too_sparse",
        "minimum_days": None,
        "available_on": None,
    }
    assert by_name["Prn"]["adherence_availability"] is None
    assert all(s["adherence_30d"] is None for s in listed)


@pytest.mark.asyncio
async def test_availability_uses_the_schedule_day_like_the_ratio(client, monkeypatch):
    """The metadata uses the same `schedule_today` day as `adherence_30d`: at 20:00Z on 09-08 a
    Kathmandu schedule is on 09-09 (its fourth day: available, scored 0.0 with no doses logged),
    while a zoneless (legacy) one is on the server's 09-08 (its third day's dose is still due, so
    it waits for 09-09)."""
    import app.api.supplement as api

    monkeypatch.setattr(api, "_today", lambda: datetime.date(2026, 9, 8))
    monkeypatch.setattr(
        api, "_now", lambda: datetime.datetime(2026, 9, 8, 20, 0, tzinfo=datetime.UTC)
    )
    token, unit, me = await _ctx(client, "history-kathmandu@example.com")
    h = _auth(token)
    for name, tz in (("Kathmandu", "Asia/Kathmandu"), ("Legacy", None)):
        await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": name,
                "started_on": "2026-09-06",
                "schedule": {"pattern": "daily", "slots": [{"time": "08:00"}], "tz": tz},
            },
        )
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    by_name = {s["name"]: s for s in listed}
    assert by_name["Kathmandu"]["adherence_availability"]["status"] == "available"
    assert by_name["Kathmandu"]["adherence_30d"] == 0.0
    assert by_name["Legacy"]["adherence_availability"] == {
        "status": "waiting",
        "minimum_days": 3,
        "available_on": "2026-09-09",
    }
    assert by_name["Legacy"]["adherence_30d"] is None


# --- zoneless schedules on the caller's account day ("Dose logged but not shown") ----


def _freeze_at(monkeypatch, at: datetime.datetime) -> None:
    import app.api.supplement as api

    monkeypatch.setattr(api, "_today", lambda: at.date())
    monkeypatch.setattr(api, "_now", lambda: at)


async def _legacy_regimen(client, email: str, account_tz: str | None):
    token, unit, me = await _ctx(client, email)
    h = _auth(token)
    if account_tz is not None:
        r = await client.patch("/me", headers=h, json={"timezone": account_tz})
        assert r.status_code == 200, r.text
    body = await _create(
        client,
        unit,
        h,
        {"member_id": me, "name": "Old vitamin", "frequency": "daily", "started_on": "2026-09-01"},
    )
    assert body["schedule"]["tz"] is None
    return h, unit, body["id"]


@pytest.mark.asyncio
async def test_zoneless_one_tap_dose_is_dated_on_the_account_day(client, monkeypatch):
    """20:00Z on 09-07 is already 09-08 in Auckland. The apps count a zoneless schedule on the
    viewer's account day, so a one-tap dose filed under the server's 09-07 dropped out of
    today on every client. It is dated, and counted, on the account day now."""
    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC))
    h, unit, sid = await _legacy_regimen(client, "zoneless-akl@example.com", "Pacific/Auckland")
    r = await client.post(f"/families/{unit}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code in (200, 201), r.text
    assert r.json()["taken_on"] == "2026-09-08"
    row = next(
        s
        for s in (await client.get(f"/families/{unit}/supplements", headers=h)).json()
        if s["id"] == sid
    )
    assert row["doses_today"] == 1
    assert row["taken_today"] is True


@pytest.mark.asyncio
async def test_zoneless_replayed_dose_is_dated_on_the_account_day_of_its_capture(
    client, monkeypatch
):
    """An offline replay sends only taken_at: it files under that instant's account day."""
    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC))
    h, unit, sid = await _legacy_regimen(client, "zoneless-replay@example.com", "Pacific/Auckland")
    r = await client.post(
        f"/families/{unit}/supplements/{sid}/log",
        json={"taken_at": "2026-09-07T19:30:00Z"},
        headers=h,
    )
    assert r.status_code in (200, 201), r.text
    assert r.json()["taken_on"] == "2026-09-08"


@pytest.mark.asyncio
async def test_zoneless_dose_is_on_the_utc_day_without_an_account_zone(client, monkeypatch):
    """No account zone: the clients use the device's day, which the server cannot know."""
    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC))
    h, unit, sid = await _legacy_regimen(client, "zoneless-none@example.com", None)
    r = await client.post(f"/families/{unit}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code in (200, 201), r.text
    assert r.json()["taken_on"] == "2026-09-07"


def test_account_day_falls_back_without_a_valid_zone():
    from app.services.supplement import account_day

    at = datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC)
    utc_day = datetime.date(2026, 9, 7)
    assert account_day("Pacific/Auckland", at) == datetime.date(2026, 9, 8)
    assert account_day("America/Los_Angeles", at) == datetime.date(2026, 9, 7)
    assert account_day(None, at) == utc_day
    assert account_day("Not/AZone", at) == utc_day
    assert account_day("Pacific/Auckland", at.replace(tzinfo=None)) == datetime.date(2026, 9, 8)


@pytest.fixture
def auckland_server_clock(monkeypatch):
    """A self-hosted server whose own clock is not on UTC."""
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.asyncio
async def test_no_account_zone_reads_the_utc_day_on_a_non_utc_server(client, auckland_server_clock):
    """The day a zoneless item is on and the day its count is dated in are both UTC's when the
    account has no zone, whatever the server's own clock says (09-08 here)."""
    import app.api.supplement as api
    from app.schemas import DoseSchedule
    from app.services.dose_schedule import local_today
    from app.services.supplement import account_day
    from app.services.supply import count_day_zone

    at = datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC)
    assert at.astimezone().date() == datetime.date(2026, 9, 8)
    legacy = DoseSchedule(pattern="daily", slots=[{"time": "08:00", "label": None}])
    assert account_day(None, at) == local_today(count_day_zone(legacy, None), at)
    assert account_day(None, at) == datetime.date(2026, 9, 7)

    h, unit, sid = await _legacy_regimen(client, "zoneless-utc@example.com", None)
    with pytest.MonkeyPatch.context() as clock:
        clock.setattr(api, "_now", lambda: at)
        r = await client.post(f"/families/{unit}/supplements/{sid}/log", json={}, headers=h)
        # An item added now starts on the same day, so its first dose is never before it.
        me = (await client.get(f"/families/{unit}/members", headers=h)).json()[0]["id"]
        added = await _create(client, unit, h, {"member_id": me, "name": "Iron"})
    assert r.status_code == 201, r.text
    assert r.json()["taken_on"] == "2026-09-07"
    assert added["started_on"] == "2026-09-07"


@pytest.mark.asyncio
@pytest.mark.parametrize("schedule_tz", [None, "America/Los_Angeles"])
async def test_an_item_added_or_resumed_in_the_evening_starts_on_its_dose_day(
    client, monkeypatch, schedule_tz
):
    """02:00Z on 09-08 is still the evening of 09-07 in Los Angeles: the item's start, the
    stop, the resumed period and the dose logged after it all carry 09-07. An item with its
    own zone follows that zone even when the account is already on 09-08."""
    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 8, 2, 0, tzinfo=datetime.UTC))
    account_tz = "Pacific/Auckland" if schedule_tz else "America/Los_Angeles"
    token, unit, me = await _ctx(client, f"evening-{bool(schedule_tz)}@example.com")
    h = _auth(token)
    r = await client.patch("/me", headers=h, json={"timezone": account_tz})
    assert r.status_code == 200, r.text
    body = {"member_id": me, "name": "Iron"}
    if schedule_tz:
        body["schedule"] = {
            "pattern": "daily",
            "slots": [{"time": "20:00", "label": None}],
            "tz": schedule_tz,
        }
    added = await _create(client, unit, h, body)
    assert added["started_on"] == "2026-09-07"
    await _patch(client, unit, h, added["id"], {"active": False})
    resumed = await _patch(client, unit, h, added["id"], {"active": True})
    r = await client.post(f"/families/{unit}/supplements/{added['id']}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["taken_on"] == "2026-09-07"
    assert resumed["spans"]
    days = {d for s in resumed["spans"] for d in (s["started_on"], s["ended_on"]) if d}
    assert days == {"2026-09-07"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("at", "account_tz", "ends", "live"),
    [
        # 18:00 on 09-07 in Los Angeles: a course ending that day is still running.
        ((2026, 9, 8, 1), "America/Los_Angeles", "2026-09-07", True),
        # 08:00 on 09-08 in Auckland: a course that ended on 09-07 is over.
        ((2026, 9, 7, 20), "Pacific/Auckland", "2026-09-07", False),
    ],
)
async def test_a_duplicate_course_is_judged_on_the_account_day(
    client, monkeypatch, at, account_tz, ends, live
):
    _freeze_at(monkeypatch, datetime.datetime(*at, tzinfo=datetime.UTC))
    token, unit, me = await _ctx(client, f"course-day-{live}@example.com")
    h = _auth(token)
    r = await client.patch("/me", headers=h, json={"timezone": account_tz})
    assert r.status_code == 200, r.text
    course = {"member_id": me, "name": "Iron", "is_course": True}
    await _create(client, unit, h, {**course, "started_on": "2026-09-01", "ended_on": ends})
    r = await client.post(
        f"/families/{unit}/supplements", headers=h, json={"member_id": me, "name": "Iron"}
    )
    assert r.status_code == (409 if live else 201), r.text


@pytest.mark.asyncio
async def test_reminder_times_sent_without_a_zone_are_in_the_account_zone(client, monkeypatch):
    """Without one the reminder worker is on the UTC date, so a weekly item added in the
    evening west of UTC lost its first reminder."""
    import app.db as db
    from app.models.schedule import CalendarEvent

    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 8, 1, tzinfo=datetime.UTC))
    token, unit, me = await _ctx(client, "zoneless-times@example.com")
    h = _auth(token)
    r = await client.patch("/me", headers=h, json={"timezone": "America/Los_Angeles"})
    assert r.status_code == 200, r.text
    added = await _create(
        client,
        unit,
        h,
        {"member_id": me, "name": "Iron", "frequency": "weekly", "reminder_times": ["21:00"]},
    )
    assert added["started_on"] == "2026-09-07"
    assert added["schedule"]["tz"] == "America/Los_Angeles"
    async with db.SessionLocal() as session:
        zones = await session.scalars(
            select(CalendarEvent.timezone).where(
                CalendarEvent.supplement_id == uuid.UUID(added["id"])
            )
        )
        assert zones.all() == ["America/Los_Angeles"]


@pytest.mark.asyncio
async def test_an_edit_without_a_zone_keeps_its_reminders_in_the_persons_zone(client, monkeypatch):
    """Reminders switched on by an edit are in the account's zone, and an edit that echoes the
    schedule as first sent (no zone) keeps the item's own zone, even after the account moves."""
    import app.db as db
    from app.models.schedule import CalendarEvent

    async def reminders(sid: str) -> list[tuple]:
        async with db.SessionLocal() as session:
            rows = await session.execute(
                select(CalendarEvent.id, CalendarEvent.timezone, CalendarEvent.scheduled_for).where(
                    CalendarEvent.supplement_id == uuid.UUID(sid)
                )
            )
            return [tuple(r) for r in rows]

    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 8, 1, tzinfo=datetime.UTC))
    token, unit, me = await _ctx(client, "zoneless-edit@example.com")
    h = _auth(token)
    zone = "America/Los_Angeles"
    r = await client.patch("/me", headers=h, json={"timezone": zone})
    assert r.status_code == 200, r.text
    added = await _create(client, unit, h, {"member_id": me, "name": "Iron", "frequency": "weekly"})
    assert added["schedule"]["tz"] is None
    edited = await _patch(client, unit, h, added["id"], {"reminder_times": ["21:00"]})
    assert edited["schedule"]["tz"] == zone
    assert [r[1] for r in await reminders(added["id"])] == [zone]

    sent = {"pattern": "daily", "slots": [{"time": "21:00", "label": None}], "remind": True}
    item = await _create(client, unit, h, {"member_id": me, "name": "Zinc", "schedule": sent})
    before = await reminders(item["id"])
    r = await client.patch("/me", headers=h, json={"timezone": "Pacific/Auckland"})
    assert r.status_code == 200, r.text
    echoed = await _patch(client, unit, h, item["id"], {"name": "Zinc 2", "schedule": sent})
    assert echoed["schedule"] == item["schedule"]
    assert echoed["schedule"]["tz"] == zone
    assert await reminders(item["id"]) == before


@pytest.mark.asyncio
async def test_a_resumed_item_anchors_its_new_schedule_on_the_day_it_resumes(client, monkeypatch):
    _freeze_at(monkeypatch, datetime.datetime(2026, 9, 8, 2, tzinfo=datetime.UTC))
    token, unit, me = await _ctx(client, "resume-anchor@example.com")
    h = _auth(token)
    r = await client.patch("/me", headers=h, json={"timezone": "Pacific/Auckland"})
    assert r.status_code == 200, r.text
    added = await _create(client, unit, h, {"member_id": me, "name": "Iron"})
    await _patch(client, unit, h, added["id"], {"active": False, "started_on": None})
    schedule = {"pattern": "interval", "every": 2, "slots": [{"time": "20:00"}]}
    resumed = await _patch(
        client,
        unit,
        h,
        added["id"],
        {"active": True, "schedule": {**schedule, "tz": "America/Los_Angeles"}},
    )
    assert resumed["started_on"] == resumed["schedule"]["anchor_date"] == "2026-09-07"


@pytest.mark.asyncio
async def test_a_back_dated_new_item_ignores_a_course_that_has_ended(client):
    """Voice starts a new item on the spoken day, up to 30 days back. A course is judged as
    live or ended at the real time, so one that ended since does not refuse the item."""
    import app.db as db
    from app.schemas import SupplementCreate
    from app.security.principal import Principal
    from app.services.supplement import create_supplement

    token, unit, me = await _ctx(client, "back-dated@example.com")
    today = datetime.datetime.now(datetime.UTC).date()
    spoken = today - datetime.timedelta(days=10)
    await _create(
        client,
        unit,
        _auth(token),
        {
            "member_id": me,
            "name": "Course",
            "is_course": True,
            "started_on": (today - datetime.timedelta(days=20)).isoformat(),
            "ended_on": (today - datetime.timedelta(days=5)).isoformat(),
            "exclude_from_processing": True,
        },
    )
    async with db.SessionLocal() as session:
        supp = await create_supplement(
            session,
            family_id=uuid.UUID(unit),
            req=SupplementCreate(member_id=uuid.UUID(me), name="Vitamin D", started_on=spoken),
            principal=Principal.worker("test"),
            today=today,
        )
        assert supp.started_on == spoken


async def _dose_day(client, monkeypatch, email: str, slots: list[dict], **pattern):
    """An item with ``slots`` today, all of whose reminders have fallen due. Returns the item's
    path, the headers, its reminder events by clock time and a reader of the times still listed."""
    import app.db as _db
    from app.models.schedule import Notification

    token, unit, me = await _ctx(client, email)
    h = _auth(token)
    day = datetime.date.today()
    now = datetime.datetime.combine(day, datetime.time(21), tzinfo=datetime.UTC)
    monkeypatch.setattr("app.api.schedule._today", lambda: day)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    schedule = {"pattern": "daily", "slots": slots, "remind": True, "tz": "UTC", **pattern}
    body = await _create(
        client, unit, h, {"member_id": me, "name": "Metformin", "schedule": schedule}
    )
    events = {
        e.scheduled_time: str(e.id) for e in await _events(body["id"]) if e.scheduled_for == day
    }
    async with _db.SessionLocal() as session:
        for clock, event_id in events.items():
            due = datetime.datetime.combine(day, datetime.time.fromisoformat(clock), datetime.UTC)
            session.add(
                Notification(
                    family_id=uuid.UUID(unit),
                    member_id=uuid.UUID(me),
                    event_id=uuid.UUID(event_id),
                    due_on=day,
                    due_at=due,
                )
            )
        await session.commit()

    async def listed() -> list[str]:
        r = await client.get(f"/families/{unit}/notifications", headers=h)
        assert r.status_code == 200, r.text
        return sorted(n["scheduled_time"] for n in r.json() if n["kind"] == "reminder")

    return f"/families/{unit}", body["id"], h, events, listed


@pytest.mark.asyncio
async def test_each_logged_dose_takes_the_days_earliest_reminder_off_the_feed(client, monkeypatch):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "dose-feed@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    assert await listed() == ["08:00", "20:00"]
    r = await client.post(f"{base}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert await listed() == ["20:00"]
    r = await client.delete(f"{base}/supplement-intakes/{r.json()['id']}", headers=h)
    assert r.status_code == 204, r.text
    assert await listed() == ["08:00", "20:00"]  # logged by mistake: it reminds again
    for _ in range(2):
        r = await client.post(f"{base}/supplements/{sid}/log", json={}, headers=h)
        assert r.status_code == 201, r.text
    assert await listed() == []


@pytest.mark.asyncio
async def test_a_dose_logged_from_a_reminder_covers_that_reminder(client, monkeypatch):
    base, sid, h, events, listed = await _dose_day(
        client,
        monkeypatch,
        "dose-feed-tied@example.com",
        [{"time": "08:00"}, {"time": "14:00"}, {"time": "20:00"}],
    )
    day = datetime.date.today().isoformat()
    r = await client.post(
        f"{base}/events/{events['14:00']}/resolve",
        json={"status": "completed", "scheduled_for": day},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert await listed() == ["08:00", "20:00"]
    r = await client.post(f"{base}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert await listed() == ["20:00"]


@pytest.mark.asyncio
async def test_a_dose_may_be_the_slot_that_has_no_reminder(client, monkeypatch):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "dose-feed-untimed@example.com", [{"time": "08:00"}, {}]
    )
    r = await client.post(f"{base}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert await listed() == ["08:00"]


@pytest.mark.asyncio
async def test_a_reminder_not_listed_yet_still_counts_as_the_earlier_one(client, monkeypatch):
    """The morning reminder's row is gone (its tick was missed): the morning dose must not be
    taken for the evening one."""
    import app.db as _db
    from app.models.schedule import Notification

    base, sid, h, events, listed = await _dose_day(
        client, monkeypatch, "dose-feed-gap@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    async with _db.SessionLocal() as session:
        row = await session.scalar(
            select(Notification).where(Notification.event_id == uuid.UUID(events["08:00"]))
        )
        await session.delete(row)
        await session.commit()
    r = await client.post(f"{base}/supplements/{sid}/log", json={}, headers=h)
    assert r.status_code == 201, r.text
    assert await listed() == ["20:00"]


@pytest.mark.asyncio
async def test_a_dose_that_names_its_reminder_covers_that_one_once(client, monkeypatch):
    base, sid, h, events, listed = await _dose_day(
        client, monkeypatch, "dose-feed-named@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    day = datetime.date.today().isoformat()

    async def log(**body) -> str:
        r = await client.post(
            f"{base}/supplements/{sid}/log", json={"taken_on": day, **body}, headers=h
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    # The evening one is answered and the missed morning one stays.
    evening = await log(reminder_time="20:00")
    assert await listed() == ["08:00"]
    # Marking it done in the calendar as well is the same dose.
    r = await client.post(
        f"{base}/events/{events['20:00']}/resolve",
        json={"status": "completed", "scheduled_for": day},
        headers=h,
    )
    assert r.status_code == 200, r.text
    r = await client.get(f"{base}/supplement-intakes", params={"supplement_id": sid}, headers=h)
    assert [i["id"] for i in r.json()] == [evening]
    # A second dose for the same reminder, or for one that is gone, is still logged.
    await log(reminder_time="20:00")
    assert await listed() == []
    await log(reminder_time="11:11")
    r = await client.get(f"{base}/supplements", headers=h)
    assert r.json()[0]["answered_times"] == ["20:00"]


@pytest.mark.asyncio
async def test_a_dose_for_another_days_reminder_does_not_cover_todays(client, monkeypatch):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "dose-other-day@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    day = datetime.date.today()
    yesterday = (day - datetime.timedelta(days=1)).isoformat()
    r = await client.post(
        f"{base}/supplements/{sid}/log",
        json={"taken_on": day.isoformat(), "reminder_time": "20:00", "reminder_on": yesterday},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert await listed() == ["20:00"]


@pytest.mark.asyncio
async def test_a_dose_on_a_cycle_covers_todays_reminder_not_another_on_days(client, monkeypatch):
    """A cycle keeps one event per on-day, all at the same clock time."""
    base, sid, h, events, listed = await _dose_day(
        client,
        monkeypatch,
        "dose-cycle@example.com",
        [{"time": "08:00"}, {"time": "20:00"}],
        pattern="cycle",
        cycle_on=21,
        cycle_off=7,
    )
    day = datetime.date.today().isoformat()
    r = await client.post(
        f"{base}/supplements/{sid}/log",
        json={"taken_on": day, "reminder_time": "20:00", "reminder_on": day},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert await listed() == ["08:00"]
    import app.db as _db
    from app.models.supplement import SupplementIntake

    intake_id = r.json()["id"]
    async with _db.SessionLocal() as session:
        intake = await session.get(SupplementIntake, uuid.UUID(intake_id))
        assert str(intake.reminder_event_id) == events["20:00"]
    # Another on-day's reminder moved to 06:00 is not one of today's.
    r = await client.delete(f"{base}/supplement-intakes/{intake_id}", headers=h)
    assert r.status_code == 204, r.text
    other = next(e for e in await _events(sid) if e.scheduled_for != datetime.date.today())
    r = await client.patch(f"{base}/events/{other.id}", json={"scheduled_time": "06:00"}, headers=h)
    assert r.status_code == 200, r.text
    r = await client.post(f"{base}/supplements/{sid}/log", json={"taken_on": day}, headers=h)
    assert r.status_code == 201, r.text
    assert await listed() == ["20:00"]


@pytest.mark.asyncio
async def test_a_schedule_edit_keeps_which_reminder_a_dose_answered(client, monkeypatch):
    slots = [{"time": "08:00"}, {"time": "14:00"}, {"time": "20:00"}]
    base, sid, h, _, _ = await _dose_day(client, monkeypatch, "dose-edit@example.com", slots)
    day = datetime.date.today().isoformat()
    r = await client.post(
        f"{base}/supplements/{sid}/log",
        json={"taken_on": day, "reminder_time": "14:00", "reminder_on": day},
        headers=h,
    )
    assert r.status_code == 201, r.text
    # First another slot's time changes, then the answered one's own, past the other.
    for clocks, answered in (
        (["08:00", "14:00", "21:00"], "14:00"),
        (["08:00", "21:00", "22:00"], "22:00"),
    ):
        schedule = {"pattern": "daily", "slots": [{"time": t} for t in clocks], "tz": "UTC"}
        edited = await _patch(
            client, base.rsplit("/", 1)[1], h, sid, {"schedule": {**schedule, "remind": True}}
        )
        assert edited["reminder_times"] == clocks
        assert edited["answered_times"] == [answered]


@pytest.mark.asyncio
async def test_completing_a_reminder_moved_later_the_same_day_logs_a_new_dose(client, monkeypatch):
    base, sid, h, events, listed = await _dose_day(
        client, monkeypatch, "dose-moved@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    day = datetime.date.today().isoformat()
    r = await client.post(
        f"{base}/supplements/{sid}/log",
        json={"taken_on": day, "reminder_time": "08:00", "reminder_on": day},
        headers=h,
    )
    assert r.status_code == 201, r.text
    url = f"{base}/events/{events['08:00']}"
    r = await client.patch(url, json={"scheduled_time": "14:00"}, headers=h)
    assert r.status_code == 200, r.text
    r = await client.get(f"{base}/supplements", headers=h)
    assert r.json()[0]["answered_times"] == ["14:00"]
    assert await listed() == ["20:00"]
    r = await client.post(
        f"{url}/resolve", json={"status": "completed", "scheduled_for": day}, headers=h
    )
    assert r.status_code == 200, r.text
    r = await client.get(f"{base}/supplement-intakes", params={"supplement_id": sid}, headers=h)
    assert len(r.json()) == 2
