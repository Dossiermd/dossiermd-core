"""When a reminder is due (`EventOut.reminder_due_at` / `reminder_due_on`) and the order events
are listed in: one server answer for every client, and the same one the reminder tick uses."""

from __future__ import annotations

import datetime

import pytest

from tests.test_event_timezone import _event, _reminder
from tests.test_timed_reminders import DAY, LA, LONDON, _ctx

WINTER = datetime.date(2031, 1, 15)


def _utc(iso: str) -> datetime.datetime:
    at = datetime.datetime.fromisoformat(iso)
    return at.replace(tzinfo=at.tzinfo or datetime.UTC).astimezone(datetime.UTC)


async def _due(client, h, unit, me, day=WINTER, **over):
    made = await _reminder(client, h, unit, me, day, **over)
    assert await _event(client, h, unit, made["id"]) == made
    return _utc(made["reminder_due_at"]).isoformat(), made["reminder_due_on"]


@pytest.mark.asyncio
async def test_due_is_the_clock_time_on_the_day_or_midnight_before_it(client):
    h, unit, me = await _ctx(client, "due-basic@example.com")
    assert await _due(client, h, unit, me) == ("2031-01-16T05:00:00+00:00", "2031-01-15")
    # Any time today: midnight where the event is.
    assert await _due(client, h, unit, me, scheduled_time=None) == (
        "2031-01-15T08:00:00+00:00",
        "2031-01-15",
    )
    # Days before: the clock time belongs to the event, not to its reminder.
    assert await _due(client, h, unit, me, reminder_days_before=7, event_type="appointment") == (
        "2031-01-08T08:00:00+00:00",
        "2031-01-08",
    )


@pytest.mark.asyncio
async def test_due_across_clock_changes(client):
    h, unit, me = await _ctx(client, "due-dst@example.com")
    # 01:30 does not exist on 30 March 2031 in London, and happens twice on 26 October.
    for day, expected in (
        (datetime.date(2031, 3, 30), "2031-03-30T01:30:00+00:00"),
        (datetime.date(2031, 10, 26), "2031-10-26T00:30:00+00:00"),
    ):
        due, _ = await _due(client, h, unit, me, day, scheduled_time="01:30", timezone=LONDON)
        assert due == expected


@pytest.mark.asyncio
async def test_a_time_without_a_zone_uses_the_account_then_the_device_then_utc(client):
    h, unit, me = await _ctx(client, "due-zoneless@example.com")
    made = await _reminder(client, h, unit, me, WINTER, timezone=None)
    url = f"/families/{unit}/events"

    async def due(params=None):
        r = await client.get(url, params=params, headers=h)
        assert r.status_code == 200, r.text
        row = next(e for e in r.json() if e["id"] == made["id"])
        assert row["timezone"] is None  # the guess is never stored
        return _utc(row["reminder_due_at"]).isoformat()

    await client.patch("/me", json={"timezone": None}, headers=h)
    assert await due() == "2031-01-15T21:00:00+00:00"
    assert await due({"viewer_tz": LA}) == "2031-01-16T05:00:00+00:00"
    r = await client.patch("/me", json={"timezone": "Asia/Tokyo"}, headers=h)
    assert r.status_code == 200, r.text
    assert await due({"viewer_tz": LA}) == "2031-01-15T12:00:00+00:00"


@pytest.mark.asyncio
async def test_a_device_zone_the_server_does_not_know_never_blocks_the_list(client):
    h, unit, me = await _ctx(client, "due-odd-zone@example.com")
    await _reminder(client, h, unit, me, WINTER, timezone=None)
    await client.patch("/me", json={"timezone": None}, headers=h)
    r = await client.get(f"/families/{unit}/events", params={"viewer_tz": "GMT+05:30"}, headers=h)
    assert r.status_code == 200, r.text
    assert _utc(r.json()[0]["reminder_due_at"]).isoformat() == "2031-01-15T21:00:00+00:00"


@pytest.mark.asyncio
async def test_a_date_at_the_edge_of_the_calendar_never_blocks_the_list(client):
    h, unit, me = await _ctx(client, "due-edge@example.com")
    for day, before in ((datetime.date.max, 0), (datetime.date.min, 7)):
        made = await _reminder(
            client, h, unit, me, day, recurrence_interval=None, reminder_days_before=before
        )
        assert (made["reminder_due_at"], made["reminder_due_on"]) == (None, None)
    r = await client.get(f"/families/{unit}/events", headers=h)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_a_resolved_event_has_no_due_reminder(client):
    h, unit, me = await _ctx(client, "due-resolved@example.com")
    made = await _reminder(client, h, unit, me, WINTER, recurrence_interval=None)
    url = f"/families/{unit}/events/{made['id']}"
    r = await client.patch(url, json={"status": "cancelled"}, headers=h)
    assert r.status_code == 200, r.text
    assert (r.json()["reminder_due_at"], r.json()["reminder_due_on"]) == (None, None)


@pytest.mark.asyncio
async def test_events_list_by_day_then_time_with_untimed_last(client):
    h, unit, me = await _ctx(client, "due-order@example.com")
    ids = {}
    for name, day, time in (
        ("untimed", WINTER, None),
        ("late", WINTER, "20:00"),
        ("next day", WINTER + DAY, "07:00"),
        ("early", WINTER, "09:00"),
        ("before", WINTER - DAY, None),
    ):
        made = await _reminder(client, h, unit, me, day, scheduled_time=time)
        ids[made["id"]] = name
    order = ["before", "early", "late", "untimed", "next day"]
    url = f"/families/{unit}/events"

    async def listed(**params):
        rows = (await client.get(url, params=params, headers=h)).json()
        return [ids[e["id"]] for e in rows if e["id"] in ids]

    assert await listed() == order
    # The newest N are cut on the same order, so a tie on the day is never cut at random.
    for n in range(1, 5):
        assert await listed(limit=n) == order[-n:]
