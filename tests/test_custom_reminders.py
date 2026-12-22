"""A custom reminder is an ``other`` event marked ``is_reminder``: a living schedule like the
self-logging reminders, never counted or listed as an appointment."""

from __future__ import annotations

import datetime

import pytest

from tests.test_event_timezone import _event, _reminder
from tests.test_timed_reminders import DAY, LONDON, _at, _ctx


async def _custom(client, h, unit, me, day, **over):
    return await _reminder(
        client,
        h,
        unit,
        me,
        day,
        **{
            "event_type": "other",
            "is_reminder": True,
            "metric_type": None,
            "title": "Do the stretches",
            "timezone": LONDON,
            **over,
        },
    )


def _today() -> datetime.date:
    return datetime.datetime.now(datetime.UTC).date()


@pytest.mark.asyncio
async def test_only_an_other_event_can_be_marked_and_types_are_reminders_by_themselves(client):
    h, unit, me = await _ctx(client, "custom-mark@example.com")
    day = _today() + 9 * DAY
    assert (await _custom(client, h, unit, me, day))["is_reminder"] is True
    assert (await _custom(client, h, unit, me, day, is_reminder=False))["is_reminder"] is False
    assert (await _custom(client, h, unit, me, day, event_type="appointment"))[
        "is_reminder"
    ] is False
    assert (await _reminder(client, h, unit, me, day))["is_reminder"] is True


@pytest.mark.asyncio
async def test_an_edit_keeps_the_mark_until_the_type_changes(client):
    h, unit, me = await _ctx(client, "custom-edit@example.com")
    made = await _custom(client, h, unit, me, _today() + 9 * DAY)
    url = f"/families/{unit}/events/{made['id']}"

    async def patch(**body):
        r = await client.patch(url, json=body, headers=h)
        assert r.status_code == 200, r.text
        return r.json()["is_reminder"]

    assert await patch(title="Stretch") is True
    assert await patch(event_type="appointment") is False
    assert await patch(event_type="other") is False
    assert await patch(is_reminder=True) is True
    assert (await client.patch(url, json={"is_reminder": None}, headers=h)).status_code == 422


@pytest.mark.asyncio
async def test_a_missed_day_rolls_on_and_reminds_again(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "custom-roll@example.com")
    day = _today() - 3 * DAY
    made = await _custom(client, h, unit, me, day, scheduled_time="20:00")

    async def bell(now):
        monkeypatch.setattr("app.api.schedule._now", lambda: now)
        monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
        r = await client.get(f"/families/{unit}/notifications", headers=h)
        assert r.status_code == 200, r.text
        return [n["due_on"] for n in r.json() if n["event_id"] == made["id"]]

    evening = _at(day, "20:05", LONDON)
    await tick_reminders(evening)
    assert await bell(evening) == [day.isoformat()]
    # Unanswered, and before the worker's next pass: yesterday's nudge is gone.
    morning = _at(day + DAY, "09:00", LONDON)
    assert await bell(morning) == []
    await tick_reminders(morning)
    assert (await _event(client, h, unit, made["id"]))["scheduled_for"] == (day + DAY).isoformat()
    evening += DAY
    await tick_reminders(evening)
    assert await bell(evening) == [(day + DAY).isoformat()]


@pytest.mark.asyncio
async def test_done_moves_the_one_row_to_the_next_day(client):
    h, unit, me = await _ctx(client, "custom-done@example.com")
    made = await _custom(client, h, unit, me, _today())
    r = await client.post(
        f"/families/{unit}/events/{made['id']}/resolve",
        json={"status": "completed", "scheduled_for": made["scheduled_for"]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] == made["id"]
    assert r.json()["is_reminder"] is True
    assert r.json()["scheduled_for"] == (_today() + DAY).isoformat()
    assert len((await client.get(f"/families/{unit}/events", headers=h)).json()) == 1


async def _bell(client, h, unit, monkeypatch, now):
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    r = await client.get(f"/families/{unit}/notifications", headers=h)
    assert r.status_code == 200, r.text
    return [n["due_on"] for n in r.json()]


@pytest.mark.asyncio
async def test_done_clears_the_days_nudge(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "custom-bell@example.com")
    day = _today() + DAY
    made = await _custom(client, h, unit, me, day, scheduled_time="09:00")
    now = _at(day, "09:05", LONDON)
    await tick_reminders(now)
    assert await _bell(client, h, unit, monkeypatch, now) == [day.isoformat()]
    r = await client.post(
        f"/families/{unit}/events/{made['id']}/resolve",
        json={"status": "completed", "scheduled_for": day.isoformat()},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert await _bell(client, h, unit, monkeypatch, now) == []


@pytest.mark.asyncio
async def test_a_one_off_stays_until_it_is_answered(client, tick_reminders, monkeypatch):
    h, unit, me = await _ctx(client, "custom-one-off@example.com")
    day = _today() + DAY
    once = {"recurrence_interval": None, "recurrence_unit": None, "scheduled_time": "09:00"}
    await _custom(client, h, unit, me, day, **once)
    await tick_reminders(_at(day, "09:05", LONDON))
    later = _at(day + 3 * DAY, "09:00", LONDON)
    await tick_reminders(later)
    assert await _bell(client, h, unit, monkeypatch, later) == [day.isoformat()]


@pytest.mark.asyncio
async def test_a_whole_day_reminder_belongs_to_the_accounts_day(client, tick_reminders):
    h, unit, me = await _ctx(client, "custom-zone@example.com")
    zone = "America/Los_Angeles"
    assert (await client.patch("/me", json={"timezone": zone}, headers=h)).status_code == 200
    day = _today() + DAY
    made = await _custom(client, h, unit, me, day, scheduled_time=None, timezone=None)
    assert made["timezone"] == zone
    # Already tomorrow in UTC, still the reminder's own afternoon.
    await tick_reminders(_at(day, "16:05", zone))
    assert (await _event(client, h, unit, made["id"]))["scheduled_for"] == day.isoformat()
    timed = await _custom(client, h, unit, me, day, scheduled_time="09:00", timezone=None)
    assert timed["timezone"] is None


@pytest.mark.asyncio
async def test_a_custom_appointment_counts_as_one_and_a_custom_reminder_does_not(client):
    h, unit, me = await _ctx(client, "custom-count@example.com")

    async def upcoming():
        r = await client.get(f"/families/{unit}/caregiver/overview", headers=h)
        assert r.status_code == 200, r.text
        return r.json()

    await _custom(client, h, unit, me, _today() + DAY)
    row = next(p for p in (await upcoming())["members"] if p["member_id"] == me)
    assert (row["upcoming_events"], row["appointments_tracked"]) == (0, 0)
    await _custom(client, h, unit, me, _today() + DAY, is_reminder=False)
    row = next(p for p in (await upcoming())["members"] if p["member_id"] == me)
    assert (row["upcoming_events"], row["appointments_tracked"]) == (1, 1)
