"""Timed reminder delivery: a schedule that carries a timezone gets its
reminders at the slot's wall-clock time in that zone — generated on the event's LOCAL day,
hidden from the bell until ``due_at``, never rolled or judged "past" by the UTC date, and
published to open clients the tick after they fall due. Legacy (timezone-less) events keep the
day-granular path unchanged. Every ``now`` is injected, so the suite runs the same at any hour
across UTC+10, UTC+0/+1 and UTC-7."""

from __future__ import annotations

import datetime
import json
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.schedule import CalendarEvent, EventStatus, Notification
from app.services.schedule import (
    expire_stale_reminder_notifications,
    families_with_newly_due_reminders,
    families_with_reminder_work,
)
from tests.account_acceptance import valid_acceptance

LONDON = "Europe/London"
LA = "America/Los_Angeles"
SYDNEY = "Australia/Sydney"
DAY = datetime.timedelta(days=1)


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


def _at(day: datetime.date, hhmm: str, tz: str) -> datetime.datetime:
    """``day`` at ``hhmm`` wall-clock in ``tz``, as a UTC instant."""
    h, m = (int(x) for x in hhmm.split(":"))
    local = datetime.datetime.combine(day, datetime.time(h, m), tzinfo=ZoneInfo(tz))
    return local.astimezone(datetime.UTC)


def _utc(dt: datetime.datetime | None) -> datetime.datetime | None:
    """SQLite hands timestamptz back naive (always stored as UTC); Postgres aware."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=datetime.UTC)


async def _ctx(client, email: str):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Timed",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return _auth(token), unit, me


async def _events(sid: str) -> list[CalendarEvent]:
    import app.db as _db

    async with _db.SessionLocal() as session:
        rows = await session.execute(
            select(CalendarEvent)
            .where(
                CalendarEvent.supplement_id == uuid.UUID(sid),
                CalendarEvent.status == EventStatus.scheduled,
            )
            .order_by(CalendarEvent.scheduled_time)
        )
        return list(rows.scalars())


async def _notes(sid: str) -> list[tuple[Notification, CalendarEvent]]:
    """The supplement's reminder notifications (with their event), oldest day first."""
    import app.db as _db

    async with _db.SessionLocal() as session:
        rows = await session.execute(
            select(Notification, CalendarEvent)
            .join(CalendarEvent, Notification.event_id == CalendarEvent.id)
            .where(CalendarEvent.supplement_id == uuid.UUID(sid))
            .order_by(Notification.due_on, CalendarEvent.scheduled_time)
        )
        return [(n, e) for n, e in rows.all()]


async def _scheduled(client, h, unit, me, tz, times=("08:00", "21:00"), started_on=None):
    """A daily item with a reminder per time in ``tz``; returns (id, D) where D is the day
    its reminder events were armed for (the first dose day on/after local today)."""
    body = {
        "member_id": me,
        "name": "Vitamin D",
        "schedule": {
            "pattern": "daily",
            "slots": [{"time": t} for t in times],
            "remind": True,
            "tz": tz,
        },
    }
    if started_on is not None:
        body["started_on"] = started_on.isoformat()
    r = await client.post(f"/families/{unit}/supplements", json=body, headers=h)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    events = await _events(sid)
    assert [e.scheduled_time for e in events] == list(times)
    assert {e.timezone for e in events} == {tz}
    days = {e.scheduled_for for e in events}
    assert len(days) == 1
    return sid, days.pop()


async def _bell(client, h, unit, monkeypatch, now: datetime.datetime) -> list[dict]:
    """The supplement reminder rows the bell shows at ``now``."""
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    r = await client.get(f"/families/{unit}/notifications", headers=h)
    assert r.status_code == 200, r.text
    return [n for n in r.json() if n["kind"] == "reminder" and n["supplement_id"]]


def _times(rows: list[dict]) -> list[str]:
    return sorted(r["scheduled_time"] for r in rows)


async def _next_due(client, h, unit, monkeypatch, now: datetime.datetime):
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    r = await client.get(f"/families/{unit}/notifications/next-due", headers=h)
    assert r.status_code == 200, r.text
    raw = r.json()["next_due_at"]
    return None if raw is None else _utc(datetime.datetime.fromisoformat(raw))


async def _log(client, h, unit, sid, day: datetime.date) -> None:
    r = await client.post(
        f"/families/{unit}/supplements/{sid}/log", json={"taken_on": day.isoformat()}, headers=h
    )
    assert r.status_code == 201, r.text


def _supplements_clock(monkeypatch, now: datetime.datetime) -> None:
    """Run the supplements API at ``now``, its server date being ``now``'s UTC date (the
    container's clock is UTC)."""
    monkeypatch.setattr("app.api.supplement._now", lambda: now)
    monkeypatch.setattr("app.api.supplement._today", lambda: now.date())


async def _log_at(client, h, unit, sid, monkeypatch, now: datetime.datetime, body: dict) -> dict:
    """Log a dose at ``now`` the way the one-tap paths do (no ``taken_on``); returns the intake."""
    _supplements_clock(monkeypatch, now)
    r = await client.post(f"/families/{unit}/supplements/{sid}/log", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def _listed(client, h, unit, sid, monkeypatch, now: datetime.datetime) -> dict:
    """The item's row in the supplements list at ``now``."""
    _supplements_clock(monkeypatch, now)
    r = await client.get(f"/families/{unit}/supplements", headers=h)
    assert r.status_code == 200, r.text
    return next(s for s in r.json() if s["id"] == sid)


class _Bus:
    """Fake Redis for the worker tick: records every realtime publish as (family, resource)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def publish(self, _channel, payload) -> None:
        d = json.loads(payload)
        self.events.append((d["family_id"], d["resource"]))


async def _worker_tick(monkeypatch, now: datetime.datetime) -> tuple[int, list[tuple[str, str]]]:
    """Run the REAL ``app.worker.main.tick_reminders`` cron at ``now``; returns its count of
    created reminders and the realtime publishes it made, in order."""
    import app.db as _db
    import app.worker.main as worker

    bus = _Bus()
    monkeypatch.setattr(worker, "SessionLocal", _db.SessionLocal)
    monkeypatch.setattr(worker, "_now", lambda: now)
    created = await worker.tick_reminders({"redis": bus})
    return created, bus.events


@pytest.mark.asyncio
async def test_slot_hidden_until_its_local_time(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "timed-london@example.com")
    sid, d = await _scheduled(client, h, unit, me, LONDON)

    await tick_reminders(now=_at(d, "07:00", LONDON))
    notes = await _notes(sid)
    assert [(n.due_on, _utc(n.due_at)) for n, _ in notes] == [
        (d, _at(d, "08:00", LONDON)),
        (d, _at(d, "21:00", LONDON)),
    ]

    assert _times(await _bell(client, h, unit, monkeypatch, _at(d, "07:59", LONDON))) == []
    assert _times(await _bell(client, h, unit, monkeypatch, _at(d, "08:01", LONDON))) == ["08:00"]
    assert "21:00" in _times(await _bell(client, h, unit, monkeypatch, _at(d, "21:01", LONDON)))


@pytest.mark.asyncio
async def test_la_evening_slot_survives_utc_midnight(client, tick_reminders, monkeypatch):
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-la@example.com")
    sid, d = await _scheduled(client, h, unit, me, LA)
    fid = uuid.UUID(unit)

    # 20:00 in Los Angeles is already 03:00Z the next day — the UTC day has turned, the
    # patient's has not.
    evening = _at(d, "20:00", LA)
    assert evening.date() == d + DAY
    await tick_reminders(now=evening)
    async with _db.SessionLocal() as session:
        await expire_stale_reminder_notifications(session, fid, evening.date(), now=evening)
        await session.commit()

    assert {e.scheduled_for for e in await _events(sid)} == {d}  # not rolled
    notes = await _notes(sid)
    assert [(n.due_on, _utc(n.due_at)) for n, _ in notes] == [
        (d, _at(d, "08:00", LA)),
        (d, _at(d, "21:00", LA)),
    ]  # not expired

    rows = await _bell(client, h, unit, monkeypatch, _at(d, "21:05", LA))
    assert "21:00" in _times(rows)
    assert {r["due_on"] for r in rows} == {d.isoformat()}

    # Local midnight passes: now the day really is over, so the series moves on.
    await tick_reminders(now=_at(d + DAY, "00:30", LA))
    assert {e.scheduled_for for e in await _events(sid)} == {d + DAY}


@pytest.mark.asyncio
async def test_sydney_morning_slot_generated_before_it_is_due(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "timed-sydney@example.com")
    sid, d = await _scheduled(client, h, unit, me, SYDNEY)

    # 00:30 in Sydney is still the previous UTC day — generation must look a day ahead.
    early = _at(d, "00:30", SYDNEY)
    assert early.date() == d - DAY
    await tick_reminders(now=early)

    morning = [n for n, e in await _notes(sid) if e.scheduled_time == "08:00"]
    assert [(n.due_on, _utc(n.due_at)) for n in morning] == [(d, _at(d, "08:00", SYDNEY))]
    assert "08:00" in _times(await _bell(client, h, unit, monkeypatch, _at(d, "08:01", SYDNEY)))

    # The next local midnight comes while UTC is still on D: the series rolls then.
    turned = _at(d + DAY, "00:30", SYDNEY)
    assert turned.date() == d
    await tick_reminders(now=turned)
    assert {e.scheduled_for for e in await _events(sid)} == {d + DAY}


@pytest.mark.asyncio
async def test_satisfied_slot_stays_hidden(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "timed-satisfied@example.com")
    sid, d = await _scheduled(client, h, unit, me, LONDON)
    await tick_reminders(now=_at(d, "07:00", LONDON))

    await _log(client, h, unit, sid, d)
    await _log(client, h, unit, sid, d)

    assert _times(await _bell(client, h, unit, monkeypatch, _at(d, "21:30", LONDON))) == []


@pytest.mark.asyncio
async def test_next_due_endpoint(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "timed-nextdue@example.com")
    sid, d = await _scheduled(client, h, unit, me, LONDON)
    await tick_reminders(now=_at(d, "07:00", LONDON))

    assert await _next_due(client, h, unit, monkeypatch, _at(d, "07:00", LONDON)) == _at(
        d, "08:00", LONDON
    )
    assert await _next_due(client, h, unit, monkeypatch, _at(d, "08:30", LONDON)) == _at(
        d, "21:00", LONDON
    )

    # The day's doses are logged: nothing left for the bell to show, so no wake is needed.
    await _log(client, h, unit, sid, d)
    await _log(client, h, unit, sid, d)
    assert await _next_due(client, h, unit, monkeypatch, _at(d, "08:30", LONDON)) is None


@pytest.mark.asyncio
async def test_legacy_events_keep_day_granular_delivery(client, tick_reminders):
    h, unit, me = await _ctx(client, "timed-legacy@example.com")
    r = await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Iron", "frequency": "daily", "reminder_times": ["09:00"]},
        headers=h,
    )
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert [e.timezone for e in await _events(sid)] == [None]

    await tick_reminders()
    assert [n.due_at for n, _ in await _notes(sid)] == [None]
    bell = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert [n["scheduled_time"] for n in bell if n["supplement_id"] == sid] == ["09:00"]


@pytest.mark.asyncio
async def test_dst_transition_day_generates(client, tick_reminders):
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-dst@example.com")
    sid, _ = await _scheduled(client, h, unit, me, LONDON, times=("01:30",))
    event_id = (await _events(sid))[0].id

    # 01:30 does not exist on 2026-03-29 (clocks go forward) and happens twice on 2026-10-25.
    # Both resolve with fold=0, the offset in force BEFORE the change: GMT in March, BST in
    # October. Concrete instants, so a change to the fold handling cannot move both sides.
    expected = {
        datetime.date(2026, 3, 29): datetime.datetime(2026, 3, 29, 1, 30, tzinfo=datetime.UTC),
        datetime.date(2026, 10, 25): datetime.datetime(2026, 10, 25, 0, 30, tzinfo=datetime.UTC),
    }
    for day, instant in expected.items():
        async with _db.SessionLocal() as session:
            ev = await session.get(CalendarEvent, event_id)
            ev.scheduled_for = day
            ev.reminder_generated = False
            await session.commit()
        await tick_reminders(now=_at(day, "00:30", LONDON))
        mine = [n for n, _ in await _notes(sid) if n.due_on == day]
        assert [_utc(n.due_at) for n in mine] == [instant]


@pytest.mark.asyncio
async def test_newly_due_families_detected(client, tick_reminders):
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-newly@example.com")
    _, d = await _scheduled(client, h, unit, me, LONDON)
    await tick_reminders(now=_at(d, "07:00", LONDON))

    async with _db.SessionLocal() as session:
        assert uuid.UUID(unit) in await families_with_newly_due_reminders(
            session, since=_at(d, "07:55", LONDON), now=_at(d, "08:05", LONDON)
        )
        assert uuid.UUID(unit) not in await families_with_newly_due_reminders(
            session, since=_at(d, "08:05", LONDON), now=_at(d, "08:10", LONDON)
        )


@pytest.mark.asyncio
async def test_worker_tick_announces_a_reminder_the_tick_after_it_falls_due(
    client, tick_reminders, monkeypatch
):
    """The bell hides a timed dose until ``due_at``, so the cron must tell open clients when one
    falls due, or the 08:00 dose appears only at the client's next poll. The cron fires every
    5 minutes: a dose due 5 minutes ago is this tick's to announce, one due 10 minutes ago was
    the previous tick's. Nothing is created or rolled here, so the publish can only come from
    the newly-due step."""
    h, unit, me = await _ctx(client, "timed-worker-publish@example.com")
    _, d = await _scheduled(client, h, unit, me, LONDON)
    await tick_reminders(now=_at(d, "07:00", LONDON))  # D's two reminders exist, none due yet

    assert await _worker_tick(monkeypatch, _at(d, "08:05", LONDON)) == (
        0,
        [(unit, "notifications")],
    )
    assert await _worker_tick(monkeypatch, _at(d, "08:10", LONDON)) == (0, [])


@pytest.mark.asyncio
async def test_worker_tick_runs_every_step_at_its_one_now(client, tick_reminders, monkeypatch):
    """The cron reads the clock once and hands that instant to the pre-filter, the roll, the
    generation and the expiry. Pinned at a Sydney midnight ten days out, far from the real
    clock, so any step that fell back to the real "now" would visibly do nothing."""
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-worker-now@example.com")
    sid, d = await _scheduled(client, h, unit, me, SYDNEY)
    f = d + 10 * DAY
    await tick_reminders(now=_at(f, "07:00", SYDNEY))  # rolled to F; F's two reminders made
    turned = _at(f + DAY, "00:30", SYDNEY)
    assert turned.date() == f  # still F in UTC: only the zone's clock says the day is over
    evening = next(n for n, e in await _notes(sid) if e.scheduled_time == "21:00")
    async with _db.SessionLocal() as session:
        row = await session.get(Notification, evening.id)
        row.read_at = turned - datetime.timedelta(hours=25)  # acknowledged over a day before
        await session.commit()

    assert await _worker_tick(monkeypatch, turned) == (
        2,
        [(unit, "events"), (unit, "notifications")],
    )
    assert {e.scheduled_for for e in await _events(sid)} == {f + DAY}  # pre-filter + roll
    assert [(n.due_on, _utc(n.due_at)) for n, _ in await _notes(sid)] == [
        (f, _at(f, "08:00", SYDNEY)),  # unread, and F is not yet stale by the UTC day
        (f + DAY, _at(f + DAY, "08:00", SYDNEY)),  # generated by the zone's day
        (f + DAY, _at(f + DAY, "21:00", SYDNEY)),
    ]  # F's 21:00 is gone: expired as acknowledged more than 24 h before the tick's now


@pytest.mark.asyncio
async def test_unknown_zone_degrades_to_legacy_delivery(client, tick_reminders):
    """A stored zone tzdata no longer knows must never raise in the tick — the event
    falls back to the legacy path (UTC day, no due_at, visible from its day)."""
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-unknownzone@example.com")
    sid, _ = await _scheduled(client, h, unit, me, LONDON, times=("09:00",))
    now = datetime.datetime.now(tz=datetime.UTC)
    today = now.date()
    async with _db.SessionLocal() as session:
        ev = await session.get(CalendarEvent, (await _events(sid))[0].id)
        ev.timezone = "Mars/Olympus_Mons"
        ev.scheduled_for = today - DAY  # overdue by the UTC day
        ev.reminder_generated = True
        await session.commit()

    await tick_reminders(now=now)

    assert {e.scheduled_for for e in await _events(sid)} == {today}
    assert [(n.due_on, n.due_at) for n, _ in await _notes(sid)] == [(today, None)]
    bell = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert [n["scheduled_time"] for n in bell if n["supplement_id"] == sid] == ["09:00"]


@pytest.mark.asyncio
async def test_prefilter_flags_a_timed_family_only_when_its_local_day_turns(client, tick_reminders):
    """The tick's instance-wide pre-filter keeps idle families free: a timed reminder that is
    up to date for its own zone is no work, even though its date equals (or trails) the UTC
    one; the moment its local day turns — a day AHEAD of UTC in Sydney — it is."""
    import app.db as _db

    h, unit, me = await _ctx(client, "timed-prefilter@example.com")
    _, d = await _scheduled(client, h, unit, me, SYDNEY)
    fid = uuid.UUID(unit)
    await tick_reminders(now=_at(d, "07:00", SYDNEY))  # generated for D, nothing left to do

    async with _db.SessionLocal() as session:
        midday = _at(d, "12:00", SYDNEY)
        assert fid not in await families_with_reminder_work(session, midday.date(), now=midday)
        # 00:30 on D+1 in Sydney is still D in UTC: the event must roll, a day "early".
        turned = _at(d + DAY, "00:30", SYDNEY)
        assert turned.date() == d
        assert fid in await families_with_reminder_work(session, turned.date(), now=turned)


# --- one day basis: the schedule's own day -------------------------------------


@pytest.mark.asyncio
async def test_one_tap_dose_in_la_is_dated_by_the_schedules_day(
    client, tick_reminders, monkeypatch
):
    """A dose logged with no ``taken_on`` (the bell's "Taken as prescribed", a stack card's "Log
    dose") belongs to the schedule's own day — the day its reminder is keyed on. At 21:05 in Los
    Angeles the UTC date has already turned: dating the dose by it left D's reminder up after
    the dose and satisfied D+1's in advance, so the patient was reminded every other day."""
    h, unit, me = await _ctx(client, "dayof-la@example.com")
    # Started a few days back so the adherence floors (3 active days, 3 expected doses)
    # let a figure through — the window's END is what this test pins.
    week_ago = datetime.date.today() - datetime.timedelta(days=5)
    sid, d = await _scheduled(client, h, unit, me, LA, times=("21:00",), started_on=week_ago)
    await tick_reminders(now=_at(d, "20:00", LA))

    taken = _at(d, "21:05", LA)
    assert taken.date() == d + DAY  # the server's date is already tomorrow
    intake = await _log_at(client, h, unit, sid, monkeypatch, taken, {})
    assert intake["taken_on"] == d.isoformat()

    later = _at(d, "21:10", LA)
    assert _times(await _bell(client, h, unit, monkeypatch, later)) == []
    row = await _listed(client, h, unit, sid, monkeypatch, later)
    started = datetime.date.fromisoformat(row["started_on"])
    assert (row["due_today"], row["doses_today"], row["taken_today"]) == (True, 1, True)
    # The 30-day window ends on the same day: no dose is owed yet for tomorrow.
    assert row["adherence_30d"] == pytest.approx(1 / ((d - started).days + 1))

    # D+1's dose is still owed: its reminder shows at 21:01, and the stack reads 0 of 1.
    await tick_reminders(now=_at(d + DAY, "00:30", LA))
    next_evening = _at(d + DAY, "21:01", LA)
    rows = await _bell(client, h, unit, monkeypatch, next_evening)
    assert [(r["due_on"], r["scheduled_time"]) for r in rows] == [((d + DAY).isoformat(), "21:00")]
    row = await _listed(client, h, unit, sid, monkeypatch, next_evening)
    assert (row["doses_today"], row["taken_today"]) == (0, False)
    # Still due that evening, so not missed yet: the figure is unchanged.
    assert row["adherence_30d"] == pytest.approx(1 / ((d - started).days + 1))


@pytest.mark.asyncio
async def test_one_tap_dose_in_sydney_clears_that_mornings_reminder(
    client, tick_reminders, monkeypatch
):
    """The mirror case: at 08:05 in Sydney the UTC date is still yesterday. A dose logged then
    (Android's notification "Taken": a source and the capture time, no ``taken_on``) must clear
    the 08:00 reminder it answers, or the reminder stays up and invites a second dose."""
    h, unit, me = await _ctx(client, "dayof-sydney@example.com")
    sid, d = await _scheduled(client, h, unit, me, SYDNEY, times=("08:00",))
    await tick_reminders(now=_at(d, "07:00", SYDNEY))

    taken = _at(d, "08:05", SYDNEY)
    assert taken.date() == d - DAY  # the server's date is still yesterday
    body = {"source": "manual", "taken_at": taken.isoformat()}
    intake = await _log_at(client, h, unit, sid, monkeypatch, taken, body)
    assert intake["taken_on"] == d.isoformat()
    assert _times(await _bell(client, h, unit, monkeypatch, _at(d, "08:10", SYDNEY))) == []


@pytest.mark.asyncio
async def test_a_sent_taken_at_dates_the_dose_in_the_schedules_zone(client, monkeypatch):
    """A queued offline log reaches the server later, carrying the capture time: the dose
    belongs to the day it was taken on in the schedule's zone, not the day it arrived."""
    h, unit, me = await _ctx(client, "dayof-takenat@example.com")
    sid, d = await _scheduled(client, h, unit, me, LA, times=("21:00",))
    taken = _at(d, "21:05", LA)  # D in Los Angeles, D+1 in UTC
    body = {"source": "manual", "taken_at": taken.isoformat()}
    intake = await _log_at(client, h, unit, sid, monkeypatch, _at(d + DAY, "08:00", LA), body)
    assert intake["taken_on"] == d.isoformat()


@pytest.mark.asyncio
async def test_due_today_is_judged_on_the_schedules_day(client, monkeypatch):
    """A Monday-only dose in Sydney is due on Monday morning there, while the UTC date is still
    Sunday — and not on Tuesday morning there, while UTC is still on Monday."""
    h, unit, me = await _ctx(client, "dayof-due@example.com")
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "kind": "medication",
            "name": "Methotrexate",
            "schedule": {
                "pattern": "weekdays",
                "weekdays": [0],
                "slots": [{"time": "08:00"}],
                "remind": True,
                "tz": SYDNEY,
            },
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    monday = datetime.date(2026, 9, 28)
    assert monday.weekday() == 0

    monday_morning = _at(monday, "07:00", SYDNEY)
    assert monday_morning.date() == monday - DAY
    row = await _listed(client, h, unit, sid, monkeypatch, monday_morning)
    assert (row["due_today"], row["doses_today"], row["taken_today"]) == (True, 0, False)

    tuesday_morning = _at(monday + DAY, "07:00", SYDNEY)
    assert tuesday_morning.date() == monday
    assert (await _listed(client, h, unit, sid, monkeypatch, tuesday_morning))["due_today"] is False


@pytest.mark.asyncio
async def test_a_legacy_item_keeps_the_server_date(client, monkeypatch):
    """A schedule with no timezone keeps its day-granular, server-date basis: its reminders are
    keyed on the server's date, so its doses are dated and counted by it too. A sent capture
    time (an offline replay, a widget drain) is read on that same server basis: the dose files
    under the server date it was TAKEN on, never the one it arrived on."""
    h, unit, me = await _ctx(client, "dayof-legacy@example.com")
    r = await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Iron", "frequency": "daily", "reminder_times": ["21:00"]},
        headers=h,
    )
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert r.json()["schedule"]["tz"] is None

    now = _at(datetime.date.today(), "21:05", LA)
    server_day = now.date()
    intake = await _log_at(client, h, unit, sid, monkeypatch, now, {})
    assert intake["taken_on"] == server_day.isoformat()
    captured = now - DAY  # replayed a day late
    body = {"source": "manual", "taken_at": captured.isoformat()}
    intake = await _log_at(client, h, unit, sid, monkeypatch, now, body)
    assert intake["taken_on"] == captured.astimezone().date().isoformat()
    assert intake["taken_on"] != server_day.isoformat()
    row = await _listed(client, h, unit, sid, monkeypatch, now)
    assert (row["due_today"], row["doses_today"], row["taken_today"]) == (True, 1, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("tz", [LA, SYDNEY])
async def test_a_dose_just_before_midnight_still_shows_after_it(client, monkeypatch, tz):
    """An alarm for a 23:59 dose may only run once the day has ended. The reminder is still in the
    feed then, for the day it was due, until two hours after its time."""
    h, unit, me = await _ctx(client, f"midnight-{tz[-3:].lower()}@example.com")
    sid, day = await _scheduled(client, h, unit, me, tz, times=("08:00", "23:59"))
    await _worker_tick(monkeypatch, _at(day, "07:00", tz))
    await _worker_tick(monkeypatch, _at(day + DAY, "00:01", tz))
    assert {e.scheduled_for for e in await _events(sid)} == {day + DAY}  # both rolled on

    rows = await _bell(client, h, unit, monkeypatch, _at(day + DAY, "00:05", tz))
    # The 08:00 dose is long past, and the new day's doses are not due yet.
    assert [(r["due_on"], r["scheduled_for"], r["scheduled_time"]) for r in rows] == [
        (day.isoformat(), day.isoformat(), "23:59")
    ]
    assert await _bell(client, h, unit, monkeypatch, _at(day + DAY, "01:58", tz))
    assert await _bell(client, h, unit, monkeypatch, _at(day + DAY, "01:59", tz)) == []


@pytest.mark.asyncio
async def test_a_late_dose_filed_on_its_own_day_clears_its_reminder(client, monkeypatch):
    h, unit, me = await _ctx(client, "midnight-taken@example.com")
    sid, day = await _scheduled(client, h, unit, me, LONDON, times=("23:59",))
    await _worker_tick(monkeypatch, _at(day, "07:00", LONDON))
    late = _at(day + DAY, "00:05", LONDON)
    await _worker_tick(monkeypatch, late)
    assert len(await _bell(client, h, unit, monkeypatch, late)) == 1
    await _log_at(client, h, unit, sid, monkeypatch, late, {"taken_on": day.isoformat()})
    assert await _bell(client, h, unit, monkeypatch, late) == []
    # The new day's own dose is untouched.
    assert (await _listed(client, h, unit, sid, monkeypatch, late))["doses_today"] == 0
    assert len(await _bell(client, h, unit, monkeypatch, _at(day + DAY, "23:59", LONDON))) == 1


@pytest.mark.asyncio
async def test_a_late_dose_snoozed_past_its_limit_comes_back(client, monkeypatch):
    h, unit, me = await _ctx(client, "midnight-snooze@example.com")
    _sid, day = await _scheduled(client, h, unit, me, LONDON, times=("23:59",))
    await _worker_tick(monkeypatch, _at(day, "07:00", LONDON))
    now = _at(day + DAY, "01:05", LONDON)
    await _worker_tick(monkeypatch, now)
    [row] = await _bell(client, h, unit, monkeypatch, now)
    r = await client.post(
        f"/families/{unit}/notifications/{row['id']}/snooze", params={"minutes": 60}, headers=h
    )
    assert r.status_code < 300, r.text
    assert await _bell(client, h, unit, monkeypatch, now) == []
    assert len(await _bell(client, h, unit, monkeypatch, _at(day + DAY, "02:06", LONDON))) == 1
    assert await _bell(client, h, unit, monkeypatch, _at(day + DAY, "04:06", LONDON)) == []


@pytest.mark.asyncio
async def test_the_phone_wakes_when_a_snooze_ends(client, monkeypatch):
    """Without the snoozed row in next-due, "Remind me in an hour" came back only on the phone's
    next routine poll, hours later."""
    h, unit, me = await _ctx(client, "snooze-wake@example.com")
    _sid, day = await _scheduled(client, h, unit, me, LONDON, times=("08:00", "20:00"))
    await _worker_tick(monkeypatch, _at(day, "07:00", LONDON))
    now = _at(day, "08:05", LONDON)
    [row] = await _bell(client, h, unit, monkeypatch, now)
    assert await _next_due(client, h, unit, monkeypatch, now) == _at(day, "20:00", LONDON)
    r = await client.post(
        f"/families/{unit}/notifications/{row['id']}/snooze", params={"minutes": 60}, headers=h
    )
    assert r.status_code < 300, r.text
    assert await _next_due(client, h, unit, monkeypatch, now) == _at(day, "09:05", LONDON)
    # Once it is back, the evening dose is next again.
    back = _at(day, "09:06", LONDON)
    assert await _next_due(client, h, unit, monkeypatch, back) == _at(day, "20:00", LONDON)
