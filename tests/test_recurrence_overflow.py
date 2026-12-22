"""The last representable calendar date ends a recurrence instead of raising."""

import datetime
import uuid

import pytest

from app import db
from app.models.schedule import CalendarEvent, RecurrenceUnit
from app.services.schedule import add_interval, next_occurrence_date
from tests.event_helpers import resolve_body
from tests.test_schedule import _auth, _ctx


@pytest.mark.parametrize("unit", list(RecurrenceUnit))
def test_date_max_has_no_successor(unit):
    assert add_interval(datetime.date.max, 1, unit) is None
    event = CalendarEvent(
        scheduled_for=datetime.date.max,
        recurrence_interval=1,
        recurrence_unit=unit,
        recurrence_count=2,
        recurrence_until=datetime.date.max,
    )
    assert next_occurrence_date(event) is None


@pytest.mark.parametrize("weekdays", ["0", "6"])
def test_date_max_weekday_recurrence_has_no_successor(weekdays):
    event = CalendarEvent(
        scheduled_for=datetime.date.max,
        recurrence_interval=1,
        recurrence_unit=RecurrenceUnit.week,
        recurrence_weekdays=weekdays,
        recurrence_count=2,
    )
    assert next_occurrence_date(event) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", list(RecurrenceUnit))
async def test_resolve_at_date_max_finishes_without_spawning(client, unit):
    token, family, member = await _ctx(client, f"resolve-max-{unit.value}@example.com")
    response = await client.post(
        f"/families/{family}/events",
        headers=_auth(token),
        json={
            "member_id": member,
            "title": "Synthetic final visit",
            "scheduled_for": "9999-12-31",
            "recurrence_interval": 1,
            "recurrence_unit": unit.value,
            "recurrence_count": 2,
        },
    )
    assert response.status_code == 201, response.text
    event_id = response.json()["id"]
    response = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        headers=_auth(token),
        json=await resolve_body(event_id),
    )
    assert response.status_code == 200, response.text
    assert response.json()["id"] == event_id
    assert response.json()["status"] == "completed"
    events = await client.get(
        f"/families/{family}/events",
        headers=_auth(token),
        params={"end": "9999-12-31"},
    )
    assert events.status_code == 200, events.text
    assert len(events.json()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", list(RecurrenceUnit))
async def test_tick_skips_an_overflowing_successor_and_keeps_date_max_idle(
    client, monkeypatch, unit
):
    from app.services import schedule
    from app.worker import main as worker

    token, family, member = await _ctx(client, f"tick-max-{unit.value}@example.com")
    for day in ["9999-12-28", "9999-12-31"]:
        response = await client.post(
            f"/families/{family}/events",
            headers=_auth(token),
            json={
                "member_id": member,
                "title": "Synthetic final reminder",
                "scheduled_for": day,
                "event_type": "measurement",
                "metric_type": "weight",
                "recurrence_interval": 4,
                "recurrence_unit": unit.value,
                "recurrence_count": 2,
                "recurrence_until": "9999-12-31",
            },
        )
        assert response.status_code == 201, response.text
        async with db.SessionLocal() as session:
            event = await session.get(CalendarEvent, uuid.UUID(response.json()["id"]))
            event.reminder_generated = True
            await session.commit()
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(
        worker, "_now", lambda: datetime.datetime(9999, 12, 29, tzinfo=datetime.UTC)
    )
    # Isolate recurrence overflow from the separate scan-horizon arithmetic at this clock.
    monkeypatch.setattr(schedule, "REMINDER_SCAN_HORIZON_DAYS", 0)
    assert await worker.tick_reminders({}) == 0
    assert await worker.tick_reminders({}) == 0
