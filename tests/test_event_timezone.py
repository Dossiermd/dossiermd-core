"""The zone a calendar event's clock time is in: read back on every event, set by the forms, and
the day a self-log reminder lives by. A 21:00 Los Angeles reading reminder shows at 21:00 there
and survives UTC midnight; a reminder with no zone keeps the UTC day."""

from __future__ import annotations

import datetime

import pytest

from tests.test_timed_reminders import DAY, LA, LONDON, SYDNEY, _at, _ctx


async def _reminder(client, h, unit, me, day, **over):
    body = {
        "member_id": me,
        "event_type": "measurement",
        "metric_type": "weight",
        "title": "Weigh in",
        "scheduled_for": day.isoformat(),
        "scheduled_time": "21:00",
        "timezone": LA,
        "recurrence_interval": 1,
        "recurrence_unit": "day",
        "reminder_days_before": 0,
        **over,
    }
    r = await client.post(f"/families/{unit}/events", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def _event(client, h, unit, event_id):
    rows = (await client.get(f"/families/{unit}/events", headers=h)).json()
    return next(e for e in rows if e["id"] == event_id)


async def _bell(client, h, unit, monkeypatch, now):
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    r = await client.get(f"/families/{unit}/notifications", headers=h)
    assert r.status_code == 200, r.text
    return [n["due_on"] for n in r.json() if n["event_type"] == "measurement"]


async def _weigh(client, h, unit, me, at: datetime.datetime):
    r = await client.post(
        f"/families/{unit}/measurements",
        json={
            "member_id": me,
            "metric_type": "weight",
            "value": 70,
            "unit": "kg",
            "measured_at": at.isoformat(),
        },
        headers=h,
    )
    assert r.status_code == 201, r.text


def _day() -> datetime.date:
    """Far enough back that readings around its evening are in the past in every zone."""
    return datetime.datetime.now(datetime.UTC).date() - 3 * DAY


@pytest.mark.asyncio
async def test_the_zone_is_stored_returned_kept_and_cleared(client):
    h, unit, me = await _ctx(client, "zone-crud@example.com")
    made = await _reminder(client, h, unit, me, _day() + 9 * DAY)
    url = f"/families/{unit}/events/{made['id']}"
    assert made["timezone"] == LA
    assert (await _event(client, h, unit, made["id"]))["timezone"] == LA

    # An edit that says nothing about the zone never replaces it.
    r = await client.patch(url, json={"scheduled_time": "20:00"}, headers=h)
    assert (r.json()["scheduled_time"], r.json()["timezone"]) == ("20:00", LA)
    r = await client.patch(url, json={"timezone": LONDON}, headers=h)
    assert r.json()["timezone"] == LONDON
    r = await client.patch(url, json={"timezone": None}, headers=h)
    assert r.json()["timezone"] is None


@pytest.mark.asyncio
async def test_an_unknown_zone_is_refused(client):
    h, unit, me = await _ctx(client, "zone-bad@example.com")
    made = await _reminder(client, h, unit, me, _day() + 9 * DAY)
    for bad in ("Mars/Olympus", "", "../etc/passwd"):
        r = await client.patch(
            f"/families/{unit}/events/{made['id']}", json={"timezone": bad}, headers=h
        )
        assert r.status_code == 422, bad
        r = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": me,
                "title": "x",
                "scheduled_for": _day().isoformat(),
                "timezone": bad,
            },
            headers=h,
        )
        assert r.status_code == 422, bad


@pytest.mark.asyncio
async def test_a_reading_reminder_shows_at_its_local_time_and_survives_utc_midnight(
    client, tick_reminders, monkeypatch
):
    h, unit, me = await _ctx(client, "zone-la@example.com")
    d = _day()
    made = await _reminder(client, h, unit, me, d)

    await tick_reminders(now=_at(d, "12:00", LA))
    assert await _bell(client, h, unit, monkeypatch, _at(d, "20:59", LA)) == []
    shown = _at(d, "21:01", LA)
    assert shown.date() == d + DAY  # already tomorrow in UTC
    await tick_reminders(now=shown)
    assert await _bell(client, h, unit, monkeypatch, shown) == [d.isoformat()]
    assert (await _event(client, h, unit, made["id"]))["scheduled_for"] == d.isoformat()

    await tick_reminders(now=_at(d + DAY, "00:30", LA))
    moved = await _event(client, h, unit, made["id"])
    assert moved["scheduled_for"] == (d + DAY).isoformat()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tz", "at_day", "hhmm", "done"),
    [
        (LA, 0, "20:30", True),  # the next day in UTC, this evening in Los Angeles
        (LA, -1, "20:30", False),  # this day in UTC, last night in Los Angeles
        (SYDNEY, 0, "07:00", True),  # still yesterday in UTC
        (SYDNEY, 1, "07:00", False),  # this day in UTC, tomorrow in Sydney
    ],
)
async def test_a_reading_answers_its_own_local_day(
    client, tick_reminders, monkeypatch, tz, at_day, hhmm, done
):
    h, unit, me = await _ctx(client, "zone-done@example.com")
    d = _day()
    await _reminder(client, h, unit, me, d, timezone=tz)
    await tick_reminders(now=_at(d, "12:00", tz))
    await _weigh(client, h, unit, me, _at(d + at_day * DAY, hhmm, tz))
    shown = await _bell(client, h, unit, monkeypatch, _at(d, "21:01", tz))
    assert shown == ([] if done else [d.isoformat()])


@pytest.mark.asyncio
async def test_a_reminder_without_a_zone_keeps_the_utc_day(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "zone-none@example.com")
    d = _day()
    await _reminder(client, h, unit, me, d, timezone=None)
    morning = _at(d, "06:00", "UTC")
    await tick_reminders(now=morning)
    assert await _bell(client, h, unit, monkeypatch, morning) == [d.isoformat()]
    await _weigh(client, h, unit, me, _at(d - DAY, "23:59", "UTC"))
    assert await _bell(client, h, unit, monkeypatch, morning) == [d.isoformat()]
    await _weigh(client, h, unit, me, _at(d, "00:00", "UTC"))
    assert await _bell(client, h, unit, monkeypatch, morning) == []


@pytest.mark.asyncio
async def test_an_untimed_reminder_with_a_zone_lasts_its_local_day(
    client, tick_reminders, monkeypatch
):
    h, unit, me = await _ctx(client, "zone-untimed@example.com")
    d = _day()
    await _reminder(client, h, unit, me, d, scheduled_time=None)
    evening = _at(d, "20:00", LA)
    await tick_reminders(now=_at(d, "12:00", LA))
    await tick_reminders(now=evening)
    import app.db as _db
    from app.services.schedule import expire_stale_reminder_notifications

    async with _db.SessionLocal() as session:
        import uuid

        await expire_stale_reminder_notifications(
            session, uuid.UUID(unit), evening.date(), now=evening
        )
        await session.commit()
    assert await _bell(client, h, unit, monkeypatch, evening) == [d.isoformat()]


@pytest.mark.asyncio
async def test_answering_in_the_evening_keeps_the_next_local_day(client, monkeypatch):
    h, unit, me = await _ctx(client, "zone-resolve@example.com")
    d = _day()
    made = await _reminder(client, h, unit, me, d)
    now = _at(d, "21:05", LA)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    r = await client.post(
        f"/families/{unit}/events/{made['id']}/resolve",
        json={"status": "completed", "scheduled_for": d.isoformat()},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["scheduled_for"] == (d + DAY).isoformat()

    # A one-off visit is attended on the day it was there, not the UTC one.
    visit = await _reminder(
        client,
        h,
        unit,
        me,
        d,
        event_type="appointment",
        metric_type=None,
        recurrence_interval=None,
        recurrence_unit=None,
    )
    r = await client.post(
        f"/families/{unit}/events/{visit['id']}/resolve",
        json={"status": "completed", "scheduled_for": d.isoformat()},
        headers=h,
    )
    assert r.json()["completed_on"] == d.isoformat()
