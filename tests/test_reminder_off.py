"""Any reminder can be off: it sends nothing and leaves the day's plan, and the row is kept."""

from __future__ import annotations

import pytest

from tests.test_custom_reminders import _bell, _custom, _today
from tests.test_event_timezone import _reminder
from tests.test_timed_reminders import DAY, LONDON, _at, _ctx


async def _switch(client, h, unit, event_id, on):
    r = await client.patch(f"/families/{unit}/events/{event_id}", json={"remind": on}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["remind"] is on


async def _titles(client, h, unit, **params):
    r = await client.get(f"/families/{unit}/events", params=params, headers=h)
    assert r.status_code == 200, r.text
    return {e["title"]: e["remind"] for e in r.json()}


@pytest.mark.asyncio
async def test_off_takes_the_notice_down_and_on_reminds_again(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "off-bell@example.com")
    day = _today() + DAY
    made = await _custom(client, h, unit, me, day, scheduled_time="09:00")
    assert made["remind"] is True
    now = _at(day, "09:05", LONDON)
    await tick_reminders(now)
    assert await _bell(client, h, unit, monkeypatch, now) == [day.isoformat()]

    await _switch(client, h, unit, made["id"], False)
    await tick_reminders(now)
    assert await _bell(client, h, unit, monkeypatch, now) == []

    # Off for days, the row keeps up, so turning it on reminds for the day it is.
    later = now + 3 * DAY
    await tick_reminders(later)
    await _switch(client, h, unit, made["id"], True)
    await tick_reminders(later)
    assert await _bell(client, h, unit, monkeypatch, later) == [(day + 3 * DAY).isoformat()]


@pytest.mark.asyncio
async def test_an_off_reminder_is_listed_only_on_request_and_a_visit_always(client):
    h, unit, me = await _ctx(client, "off-list@example.com")
    day = _today() + DAY
    reading = await _reminder(client, h, unit, me, day, title="Weigh in")
    visit = await _reminder(
        client, h, unit, me, day, event_type="appointment", metric_type=None, title="Dentist"
    )
    for event in (reading, visit):
        await _switch(client, h, unit, event["id"], False)
    assert await _titles(client, h, unit) == {"Dentist": False}
    assert await _titles(client, h, unit, include_off=True) == {"Weigh in": False, "Dentist": False}
    # An edit that says nothing about it leaves it off.
    url = f"/families/{unit}/events/{reading['id']}"
    r = await client.patch(url, json={"scheduled_time": "10:00"}, headers=h)
    assert r.json()["remind"] is False
    assert (await client.patch(url, json={"remind": None}, headers=h)).status_code == 422


@pytest.mark.asyncio
async def test_a_dose_reminder_is_switched_on_its_schedule(client):
    h, unit, me = await _ctx(client, "off-dose@example.com")
    r = await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Vitamin D", "reminder_times": ["08:00"]},
        headers=h,
    )
    assert r.status_code == 201, r.text
    events = (await client.get(f"/families/{unit}/events", headers=h)).json()
    r = await client.patch(
        f"/families/{unit}/events/{events[0]['id']}", json={"remind": False}, headers=h
    )
    assert r.status_code == 422
    assert "dose schedule" in r.json()["detail"]


@pytest.mark.asyncio
async def test_an_event_can_be_added_with_its_reminder_off(client):
    """What moving an off appointment to another day does."""
    h, unit, me = await _ctx(client, "off-create@example.com")
    made = await _custom(client, h, unit, me, _today() + DAY, remind=False)
    assert made["remind"] is False
    assert await _titles(client, h, unit) == {}


@pytest.mark.asyncio
async def test_a_past_reminder_that_is_off_is_not_past_due(client):
    h, unit, me = await _ctx(client, "off-quality@example.com")
    made = await _custom(
        client, h, unit, me, _today() - 3 * DAY, recurrence_interval=None, recurrence_unit=None
    )

    async def past_due():
        return (await client.get(f"/families/{unit}/data-quality", headers=h)).json()[
            "overdue_events"
        ]

    assert await past_due() == 1
    await _switch(client, h, unit, made["id"], False)
    assert await past_due() == 0
