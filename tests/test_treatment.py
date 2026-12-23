"""Treatment cycles — the regression suite.

Every test here pins a defect that was *reproduced in the running app*, so the shapes
matter more than the coverage:

* Infusion reminders were anchored at day 1 of **cycle 1**, so a mid-course regimen
  produced a series in the past and the calendar told a chemo patient they had missed
  treatments. The anchor must be the next cycle boundary on/after today.
* The "add reminders" control had no idempotency — a double tap made two identical
  recurring series. Arming twice must be a no-op.
* Nothing linked the calendar event back to its cycle, so deleting/completing a
  treatment left its reminders firing forever with no way to remove them.
* A treatment allows a 365-day cycle but the recurrence bound stopped at 120, so the
  control hard-failed (422 → a generic toast) for six-monthly and annual regimens.
* Unbounded + unordered listing, no start-date sanity bound, unthrottled writes.
* The regimen name is "a diagnosis in a word" and had no Tier-2 opt-out.

The reminder *anchor maths lives on the server* (`app/services/treatment.py`) rather than in
each client: it is Tier-0, so there is no reason for three clients to hold three copies of a
rule that decides when a chemo patient is told to turn up.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body
from tests.window_counter import CountsInWindow

TODAY = datetime.datetime.now(datetime.UTC).date()
pytestmark = pytest.mark.usefixtures("treatment_clock")


@pytest.fixture
def treatment_clock(monkeypatch):
    # Parametrized payloads capture TODAY during collection. Keep requests and worker
    # ticks on that same UTC day even when the full suite crosses midnight.
    now = datetime.datetime.combine(TODAY, datetime.time(12), datetime.UTC)
    monkeypatch.setattr("app.api.treatment._today", lambda: now.date())
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.worker.main._now", lambda: now)
    return now


@pytest.fixture
def tick_reminders(tick_reminders, treatment_clock):
    async def tick(now=None):
        await tick_reminders(now if now is not None else treatment_clock)

    return tick


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str = "treat@example.com"):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    from tests.test_schedule import _enable_treatments_for_family

    await _enable_treatments_for_family(unit)
    return token, unit, self_id


def _day(offset: int) -> str:
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


async def _make(client, token, unit, member, **over):
    body = {
        "member_id": member,
        "started_on": _day(-116),  # mid-course
        "cycle_length_days": 14,
        "cycles_planned": 12,
        "status": "active",
        "regimen": "FOLFOX (mFOLFOX6)",
    }
    body.update(over)
    r = await client.post(f"/families/{unit}/treatment-cycles", json=body, headers=_auth(token))
    assert r.status_code == 201, r.text
    return r.json()


async def _events(client, token, unit):
    r = await client.get(f"/families/{unit}/events?start=1900-01-01", headers=_auth(token))
    assert r.status_code == 200, r.text
    return [e for e in r.json() if e["event_type"] == "treatment"]


def _web_edit_body(event, **changes):
    # AddEventDialog uses the on-date end mode when an until date is present.
    body = {
        field: event[field]
        for field in (
            "event_type",
            "metric_type",
            "custom_metric",
            "title",
            "scheduled_for",
            "scheduled_time",
            "reminder_days_before",
            "recurrence_interval",
            "recurrence_unit",
            "recurrence_weekdays",
            "recurrence_until",
            "recurrence_count",
            "notes",
            "location",
        )
    }
    if body["recurrence_until"] is not None:
        body["recurrence_count"] = None
    body.update(changes)
    return body


@pytest.mark.parametrize("change", [{"notes": "Synthetic correction"}, {"scheduled_time": "09:30"}])
async def test_overdue_final_infusion_accepts_web_edit(client, monkeypatch, change):
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, f"overdue-infusion-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycles_planned=1)
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    [event] = await _events(client, token, unit)
    monkeypatch.setattr("app.api.schedule._today", lambda: TODAY + datetime.timedelta(days=1))
    updated = await client.patch(
        f"/families/{unit}/events/{event['id']}",
        json=_web_edit_body(event, **change),
        headers=_auth(token),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["scheduled_for"] == _day(0)
    assert updated.json()["recurrence_count"] == 1
    assert updated.json()["recurrence_until"] == _day(0)
    assert all(updated.json()[key] == value for key, value in change.items())


@pytest.mark.parametrize("interval", [1, 7, 14])
@pytest.mark.parametrize("editing_day", [0, 1])
async def test_scheduled_final_infusion_can_be_delayed_past_planned_end(
    client, monkeypatch, interval, editing_day
):
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, f"delayed-infusion-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=interval, cycles_planned=1
    )
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    [event] = await _events(client, token, unit)
    monkeypatch.setattr(
        "app.api.schedule._today", lambda: TODAY + datetime.timedelta(days=editing_day)
    )
    delayed = await client.patch(
        f"/families/{unit}/events/{event['id']}",
        json=_web_edit_body(event, scheduled_for=_day(3)),
        headers=_auth(token),
    )
    assert delayed.status_code == 200, delayed.text
    assert delayed.json()["scheduled_for"] == _day(3)
    assert delayed.json()["recurrence_count"] == 1
    assert delayed.json()["recurrence_until"] == _day(3)
    assert len(await _events(client, token, unit)) == 1


async def test_unchanged_web_schedule_does_not_validate_as_reopen(client, monkeypatch):
    import app.db as db
    from app.models.schedule import CalendarEvent
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client)
    await _enable_treatments_for_family(unit)
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycles_planned=1)
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(armed.json()["reminders_event_id"]))
        event.recurrence_count = None  # An until-only series, matching the web end mode.
        await session.commit()
    [event] = await _events(client, token, unit)
    monkeypatch.setattr("app.api.schedule._today", lambda: TODAY + datetime.timedelta(days=1))

    async def no_reopen_check(*args, **kwargs):
        raise AssertionError("unchanged schedule values must not run the reopen guard")

    monkeypatch.setattr("app.api.schedule.next_unresolved_infusion", no_reopen_check)
    edited = await client.patch(
        f"/families/{unit}/events/{event['id']}",
        json=_web_edit_body(event, notes="Synthetic overdue correction", scheduled_time="10:30"),
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["recurrence_count"] is None
    assert edited.json()["recurrence_until"] == _day(0)


@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
async def test_scheduled_infusion_web_move_rejects_resolved_date(client, outcome):
    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, f"resolved-infusion-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycles_planned=3)
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    [event] = await _events(client, token, unit)
    await _resolved_infusion_date(client, token, unit, me, cycle["id"], 14)
    async with db.SessionLocal() as session:
        history = await session.scalar(
            select(CalendarEvent).where(
                CalendarEvent.treatment_cycle_id == uuid.UUID(cycle["id"]),
                CalendarEvent.status == EventStatus.completed,
            )
        )
        history.status = EventStatus(outcome)
        await session.commit()
    changed = await client.patch(
        f"/families/{unit}/events/{event['id']}",
        json=_web_edit_body(event, scheduled_for=_day(14)),
        headers=_auth(token),
    )
    assert changed.status_code == 409, changed.text
    assert changed.json()["detail"] == (
        "An infusion on this date is already completed, cancelled or missed. Choose another date."
    )
    assert next(e for e in await _events(client, token, unit) if e["id"] == event["id"]) == event


@pytest.mark.pg
async def test_scheduled_infusion_edits_on_postgres(pg_client, monkeypatch):
    await test_overdue_final_infusion_accepts_web_edit(
        pg_client, monkeypatch, {"scheduled_time": "09:30"}
    )
    await test_scheduled_final_infusion_can_be_delayed_past_planned_end(
        pg_client, monkeypatch, 14, 1
    )
    await test_scheduled_infusion_web_move_rejects_resolved_date(pg_client, "completed")


def _client_course_body(cycle, **changes):
    # TreatmentsPage's body also carries the unchanged schedule and lifecycle values.
    body = {
        field: cycle[field]
        for field in (
            "member_id",
            "regimen",
            "started_on",
            "cycle_length_days",
            "cycles_planned",
            "status",
            "notes",
            "exclude_from_processing",
        )
    }
    body["notes"] = body["notes"] or ""
    body.update(changes)
    return body


async def _moved_course(client, token, unit, me, *, planned=3):
    from tests.test_schedule import _enable_treatments_for_family

    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=7, cycles_planned=planned
    )
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    moved = await client.patch(
        f"/families/{unit}/events/{event_id}",
        json={"scheduled_for": _day(3), "reminder_days_before": 7},
        headers=_auth(token),
    )
    assert moved.status_code == 200, moved.text
    return cycle, moved.json()


async def _notification_snapshot(event_id):
    import app.db as db
    from app.models.schedule import Notification

    async with db.SessionLocal() as session:
        reminder = (
            await session.scalars(
                select(Notification).where(
                    Notification.event_id == uuid.UUID(event_id), Notification.kind == "reminder"
                )
            )
        ).one()
        return {
            column.key: getattr(reminder, column.key) for column in Notification.__table__.columns
        }


@pytest.mark.parametrize(
    "planned,edit_day,field",
    [(3, 0, "notes")]
    + [(1, day, field) for day in (0, 1) for field in ("notes", "regimen", "privacy", "unchanged")],
)
async def test_full_course_edit_keeps_calendar_move_and_reminder(
    client, monkeypatch, tick_reminders, planned, edit_day, field
):
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )

    token, unit, me = await _ctx(client, f"preserve-course-{uuid.uuid4().hex}@example.com")
    cycle, event = await _moved_course(client, token, unit, me, planned=planned)
    now = datetime.datetime.combine(
        TODAY + datetime.timedelta(days=edit_day), datetime.time(12), datetime.UTC
    )
    await tick_reminders(now)
    before = await _notification_snapshot(event["id"])
    monkeypatch.setattr("app.api.treatment._today", lambda: now.date())
    bus = _capture_reminder_changes(monkeypatch)
    changes = (
        {"exclude_from_processing": True}
        if field == "privacy"
        else {field: "Synthetic course correction"}
        if field != "unchanged"
        else {}
    )
    saved = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json=_client_course_body(cycle, **changes),
        headers=_auth(token),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["reminders_event_id"] == event["id"]
    assert all(saved.json()[key] == value for key, value in changes.items())
    # A private course makes its events read as private on widgets and the watch.
    private = changes.get("exclude_from_processing", False)
    assert await _events(client, token, unit) == [
        {**event, "exclude_from_processing": private, "effective_private": private}
    ]
    assert await _notification_snapshot(event["id"]) == before
    assert (unit, "notifications") not in bus.events
    assert _committed_before_first_publish(bus.log)
    await tick_reminders(now)
    await tick_reminders(now)
    assert await _notification_snapshot(event["id"]) == before


@pytest.mark.parametrize("planned,edit_day", [(3, 0), (1, 1)])
async def test_repeated_arm_keeps_calendar_move_and_reminder(
    client, monkeypatch, tick_reminders, planned, edit_day
):
    from tests.test_family_realtime import _capture_reminder_changes

    token, unit, me = await _ctx(client, f"preserve-rearm-{uuid.uuid4().hex}@example.com")
    cycle, event = await _moved_course(client, token, unit, me, planned=planned)
    now = datetime.datetime.combine(
        TODAY + datetime.timedelta(days=edit_day), datetime.time(12), datetime.UTC
    )
    await tick_reminders(now)
    before = await _notification_snapshot(event["id"])
    monkeypatch.setattr("app.api.treatment._today", lambda: now.date())
    bus = _capture_reminder_changes(monkeypatch)
    for _ in range(2):
        armed = await client.post(
            f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
        )
        assert armed.status_code == 200, armed.text
        assert armed.json()["reminders_event_id"] == event["id"]
        assert await _events(client, token, unit) == [event]
        assert await _notification_snapshot(event["id"]) == before
        assert (unit, "notifications") not in bus.events
        await tick_reminders(now)
    assert await _notification_snapshot(event["id"]) == before


@pytest.mark.parametrize(
    "planned,change,want_day,want_count,want_end",
    [
        (3, {"started_on": _day(1)}, 1, 3, 15),
        (3, {"cycle_length_days": 8}, 0, 3, 16),
        (3, {"cycles_planned": None}, 0, None, None),
        (None, {"cycles_planned": 3}, 0, 3, 14),
    ],
)
async def test_full_course_schedule_change_reanchors_calendar_move(
    client, tick_reminders, planned, change, want_day, want_count, want_end
):
    token, unit, me = await _ctx(client)
    cycle, event = await _moved_course(client, token, unit, me, planned=planned)
    await tick_reminders()
    before = await _notification_snapshot(event["id"])
    saved = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json=_client_course_body(cycle, **change),
        headers=_auth(token),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["reminders_event_id"] == event["id"]
    [after] = await _events(client, token, unit)
    assert after["scheduled_for"] == _day(want_day)
    assert after["recurrence_count"] == want_count
    assert after["recurrence_until"] == (_day(want_end) if want_end is not None else None)
    await tick_reminders()
    reminder = await _notification_snapshot(event["id"])
    assert reminder["id"] != before["id"]


@pytest.mark.parametrize("status", ["paused", "stopped", "completed"])
async def test_full_course_lifecycle_change_clears_and_rearms(client, tick_reminders, status):
    import app.db as db
    from app.models.schedule import Notification

    token, unit, me = await _ctx(client)
    cycle, event = await _moved_course(client, token, unit, me)
    await tick_reminders()
    paused = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json=_client_course_body(cycle, status=status),
        headers=_auth(token),
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["reminders_event_id"] is None
    assert not await _events(client, token, unit)
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(Notification.id).where(Notification.event_id == uuid.UUID(event["id"]))
            )
            is None
        )
    resumed = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json=_client_course_body(paused.json(), status="active"),
        headers=_auth(token),
    )
    assert resumed.status_code == 200, resumed.text
    [after] = await _events(client, token, unit)
    assert resumed.json()["reminders_event_id"] == after["id"] != event["id"]
    assert after["scheduled_for"] == _day(0)
    assert after["recurrence_count"] == 3
    await tick_reminders()
    await _notification_snapshot(after["id"])


async def test_course_privacy_flip_keeps_move_and_changes_pat_and_hub_egress(
    client, tick_reminders
):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx
    from tests.test_api_v1 import _mint

    token, unit, me = await _ctx(client)
    cycle, event = await _moved_course(client, token, unit, me)
    await tick_reminders()
    before = await _notification_snapshot(event["id"])
    pat = await _mint(client, token, ["events:read"])
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    for private in (True, False):
        saved = await client.patch(
            f"/families/{unit}/treatment-cycles/{cycle['id']}",
            json=_client_course_body(cycle, exclude_from_processing=private),
            headers=_auth(token),
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["reminders_event_id"] == event["id"]
        cycle = saved.json()
        expected = set() if private else {event["id"]}
        public = await client.get("/api/v1/events", headers=_auth(pat))
        assert public.status_code == 200, public.text
        assert {e["id"] for e in public.json()} == expected
        async with resolve_ctx(uuid.UUID(unit), uuid.UUID(me), mode="egress") as context:
            hub = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
        assert {str(e.id) for e in hub.tiles[0].events} == expected
        assert await _events(client, token, unit) == [
            {**event, "exclude_from_processing": private, "effective_private": private}
        ]
        assert await _notification_snapshot(event["id"]) == before


async def test_disarm_then_arm_reanchors_moved_course(client, tick_reminders):
    token, unit, me = await _ctx(client)
    cycle, event = await _moved_course(client, token, unit, me)
    await tick_reminders()
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders"
    disarmed = await client.delete(url, headers=_auth(token))
    assert disarmed.status_code == 204, disarmed.text
    assert not await _events(client, token, unit)
    armed = await client.post(url, headers=_auth(token))
    assert armed.status_code == 201, armed.text
    [after] = await _events(client, token, unit)
    assert armed.json()["reminders_event_id"] == after["id"] != event["id"]
    assert after["scheduled_for"] == _day(0)
    assert after["recurrence_count"] == 3
    await tick_reminders()
    await _notification_snapshot(after["id"])


@pytest.mark.pg
async def test_course_edit_and_rearm_preserve_calendar_move_on_postgres(
    pg_client, monkeypatch, tick_reminders
):
    with monkeypatch.context() as patches:
        await test_full_course_edit_keeps_calendar_move_and_reminder(
            pg_client, patches, tick_reminders, 1, 1, "notes"
        )
    with monkeypatch.context() as patches:
        await test_repeated_arm_keeps_calendar_move_and_reminder(
            pg_client, patches, tick_reminders, 1, 1
        )


# --------------------------------------------------------------------------- reminder anchor


async def test_reminders_anchor_at_the_next_cycle_not_the_first(client):
    """A regimen 116 days into 14-day cycles must schedule the NEXT infusion, not
    re-open the one from four months ago."""
    token, unit, me = await _ctx(client)
    cycle = await _make(client, token, unit, me)

    r = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert r.status_code == 201, r.text

    events = await _events(client, token, unit)
    assert len(events) == 1
    anchored = datetime.date.fromisoformat(events[0]["scheduled_for"])
    assert anchored >= TODAY, "a reminder in the past renders as OVERDUE"
    # 116 days in = cycle 9 day 5, so the next cycle (10) starts on day 9*14 = 126.
    assert anchored == TODAY - datetime.timedelta(days=116) + datetime.timedelta(days=9 * 14)


async def test_reminders_for_a_future_regimen_keep_their_true_start(client):
    """A regimen that has not begun still anchors on its real first day."""
    token, unit, me = await _ctx(client, "future@example.com")
    cycle = await _make(client, token, unit, me, started_on=_day(30))

    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    events = await _events(client, token, unit)
    assert events[0]["scheduled_for"] == _day(30)


async def test_reminder_series_still_ends_at_the_planned_last_cycle(client):
    """Dropping the elapsed cycles must not extend the course: the series has to stop where
    the planned course stops."""
    token, unit, me = await _ctx(client, "endsat@example.com")
    cycle = await _make(client, token, unit, me)  # 12 cycles, 8 elapsed

    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    event = (await _events(client, token, unit))[0]
    # Cycles 10, 11, 12 remain.
    assert event["recurrence_count"] == 3
    start = TODAY - datetime.timedelta(days=116)
    assert event["recurrence_until"] == (start + datetime.timedelta(days=11 * 14)).isoformat()


async def test_open_ended_regimen_gets_an_open_ended_series(client):
    token, unit, me = await _ctx(client, "openended@example.com")
    cycle = await _make(client, token, unit, me, cycles_planned=None)

    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    event = (await _events(client, token, unit))[0]
    assert event["recurrence_count"] is None
    assert event["recurrence_until"] is None


async def test_a_finished_course_cannot_be_armed(client):
    """Past the last planned cycle there is no next infusion to remind about."""
    token, unit, me = await _ctx(client, "finished@example.com")
    cycle = await _make(client, token, unit, me, started_on=_day(-400), cycles_planned=4)

    r = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert r.status_code == 409
    assert not await _events(client, token, unit)


# --------------------------------------------------------------------------- idempotent reminders


async def test_arming_reminders_twice_is_idempotent(client):
    """The audit produced two identical series (and doubled calendar entries) with two
    clicks of the same button."""
    token, unit, me = await _ctx(client, "idem@example.com")
    cycle = await _make(client, token, unit, me)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders"

    first = await client.post(url, headers=_auth(token))
    second = await client.post(url, headers=_auth(token))
    assert first.status_code == 201
    assert second.status_code == 200, "re-arming is a no-op, not a second series"
    assert first.json()["reminders_event_id"] == second.json()["reminders_event_id"]
    assert len(await _events(client, token, unit)) == 1


@pytest.mark.parametrize("operation", ["rearm", "patch"])
@pytest.mark.parametrize("outcome", [None, "completed", "cancelled", "missed"])
async def test_sync_keeps_one_reminder_and_skips_resolved_today(
    client, monkeypatch, operation, outcome
):
    import app.db as db
    import app.worker.main as worker
    from app.models.schedule import Notification
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, "sync-reminder@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=1, cycles_planned=3
    )
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    await worker.tick_reminders({})
    if outcome:
        resolved = await client.post(
            f"/families/{unit}/events/{event_id}/resolve",
            json=await resolve_body(event_id, outcome),
            headers=_auth(token),
        )
        assert resolved.status_code == 200, resolved.text
        event_id = resolved.json()["id"]
        await worker.tick_reminders({})

    async def reminders():
        async with db.SessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Notification).where(
                            Notification.family_id == uuid.UUID(unit),
                            Notification.kind == "reminder",
                        )
                    )
                ).scalars()
            )

    [before] = await reminders()
    bus = _capture_reminder_changes(monkeypatch)
    for _ in range(2):
        bus.events.clear()
        bus.log.clear()
        result = (
            await client.post(f"{url}/reminders", headers=_auth(token))
            if operation == "rearm"
            else await client.patch(url, json={"notes": "Synthetic note"}, headers=_auth(token))
        )
        assert result.status_code == 200, result.text
        assert result.json()["reminders_event_id"] == event_id
        assert (unit, "notifications") not in bus.events
        assert _committed_before_first_publish(bus.log)
        [event] = [e for e in await _events(client, token, unit) if e["status"] == "scheduled"]
        assert event["scheduled_for"] == _day(1 if outcome else 0)
        assert event["recurrence_count"] == (2 if outcome else 3)
        await worker.tick_reminders({})
        [after] = await reminders()
        assert after.id == before.id
        assert str(after.event_id) == event_id


async def test_changed_treatment_anchor_retires_old_reminder(client, monkeypatch):
    import app.db as db
    import app.worker.main as worker
    from app.models.schedule import Notification
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )

    token, unit, me = await _ctx(client, "move-treatment@example.com")
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycle_length_days=1)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    event_id = uuid.UUID(armed.json()["reminders_event_id"])
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    await worker.tick_reminders({})
    async with db.SessionLocal() as session:
        before = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
    bus = _capture_reminder_changes(monkeypatch)
    patched = await client.patch(url, json={"started_on": _day(1)}, headers=_auth(token))
    assert patched.status_code == 200, patched.text
    assert (unit, "notifications") in bus.events
    assert _committed_before_first_publish(bus.log)
    await worker.tick_reminders({})
    await worker.tick_reminders({})
    async with db.SessionLocal() as session:
        [after] = (
            (await session.execute(select(Notification).where(Notification.event_id == event_id)))
            .scalars()
            .all()
        )
        assert after.id != before.id
        assert after.due_on == TODAY + datetime.timedelta(days=1)


async def test_rearm_after_resolving_last_infusion_has_no_upcoming_day(client):
    token, unit, me = await _ctx(client, "resolved-last@example.com")
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycles_planned=1)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    completed = await client.post(
        f"/families/{unit}/events/{armed.json()['reminders_event_id']}/resolve",
        json=await resolve_body(armed.json()["reminders_event_id"]),
        headers=_auth(token),
    )
    assert completed.status_code == 200, completed.text
    rearmed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert rearmed.status_code == 409, rearmed.text
    assert not [e for e in await _events(client, token, unit) if e["status"] == "scheduled"]


async def test_sync_counts_and_skips_a_resolved_future_infusion(client):
    token, unit, me = await _ctx(client, "resolved-future@example.com")
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=1, cycles_planned=3
    )
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    first_id = armed.json()["reminders_event_id"]
    moved = await client.patch(
        f"/families/{unit}/events/{first_id}", json={"scheduled_for": _day(1)}, headers=_auth(token)
    )
    assert moved.status_code == 200, moved.text
    resolved = await client.post(
        f"/families/{unit}/events/{first_id}/resolve",
        json=await resolve_body(first_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    disarmed = await client.delete(f"{url}/reminders", headers=_auth(token))
    assert disarmed.status_code == 204, disarmed.text
    rearmed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert rearmed.status_code == 201, rearmed.text
    [event] = [e for e in await _events(client, token, unit) if e["status"] == "scheduled"]
    assert event["scheduled_for"] == _day(0)
    assert event["recurrence_count"] == 2  # today and day 3; tomorrow is already done
    next_event = await client.post(
        f"/families/{unit}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"]),
        headers=_auth(token),
    )
    assert next_event.status_code == 200, next_event.text
    assert next_event.json()["scheduled_for"] == _day(2)
    assert next_event.json()["recurrence_count"] == 1


@pytest.mark.pg
async def test_treatment_reanchor_keeps_completed_history_on_postgres(pg_client, monkeypatch):
    await test_sync_keeps_one_reminder_and_skips_resolved_today(
        pg_client, monkeypatch, "rearm", "completed"
    )


async def _resolved_infusion_date(client, token, unit, member, cycle_id, offset):
    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus

    response = await client.post(
        f"/families/{unit}/events",
        headers=_auth(token),
        json={"member_id": member, "title": "Synthetic history", "scheduled_for": _day(offset)},
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(response.json()["id"]))
        event.status = EventStatus.completed
        event.treatment_cycle_id = uuid.UUID(cycle_id)
        await session.commit()


# Four planned infusions: after resolving the moved first day, these are the dates
# still reachable by its own recurrence. A later move shifts the original series end.
_MOVED_SUCCESSORS = [
    (1, 0, [1, 2, 3]),
    (1, 1, [2, 3, 4]),
    (1, -1, [0, 1, 2]),
    (7, 0, [7, 14, 21]),
    (7, 1, [8, 15, 22]),
    (7, -1, [6, 13, 20]),
    (14, 0, [14, 28, 42]),
    (14, 1, [15, 29, 43]),
    (14, -1, [13, 27, 41]),
]


@pytest.mark.parametrize("interval,move,successors", _MOVED_SUCCESSORS)
@pytest.mark.parametrize("history", ["none", "candidate", "grid"])
async def test_moved_infusion_roll_dates_and_counts(client, interval, move, successors, history):
    token, unit, me = await _ctx(client, f"moved-roll-{uuid.uuid4().hex}@example.com")
    from tests.test_schedule import _enable_treatments_for_family

    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=interval, cycles_planned=4
    )
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    moved = await client.patch(
        f"/families/{unit}/events/{event_id}",
        json={"scheduled_for": _day(move)},
        headers=_auth(token),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["recurrence_count"] == len(successors) + 1
    until = _day(3 * interval + max(0, move))
    assert moved.json()["recurrence_until"] == until
    resolved_offset = (
        successors[0] if history == "candidate" else interval if history == "grid" else None
    )
    if resolved_offset is not None:
        await _resolved_infusion_date(client, token, unit, me, cycle["id"], resolved_offset)
    expected = [offset for offset in successors if offset != resolved_offset]
    # Moving a daily occurrence before the course starts leaves day 3 available under
    # the unchanged planned end. The count cap limits unresolved dates, not skipped steps.
    if interval == 1 and move == -1 and history != "none":
        expected = [1, 2, 3] if history == "candidate" else [0, 2, 3]
    for index, offset in enumerate(expected):
        resolved = await client.post(
            f"/families/{unit}/events/{event_id}/resolve",
            json=await resolve_body(event_id),
            headers=_auth(token),
        )
        assert resolved.status_code == 200, resolved.text
        event = resolved.json()
        assert event["status"] == "scheduled"
        assert event["scheduled_for"] == _day(offset)
        assert event["recurrence_count"] == len(expected) - index
        assert event["recurrence_until"] == until
        event_id = event["id"]
    final = await client.post(
        f"/families/{unit}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=_auth(token),
    )
    assert final.status_code == 200, final.text
    assert final.json()["status"] == "completed"
    assert not [e for e in await _events(client, token, unit) if e["status"] == "scheduled"]


async def test_three_infusion_course_moved_off_boundary_keeps_middle_and_final(client):
    token, unit, me = await _ctx(client, f"three-moved-{uuid.uuid4().hex}@example.com")
    from tests.test_schedule import _enable_treatments_for_family

    await _enable_treatments_for_family(unit)
    cycle = await _make(client, token, unit, me, started_on=_day(0), cycles_planned=3)
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    event_id = armed.json()["reminders_event_id"]
    moved = await client.patch(
        f"/families/{unit}/events/{event_id}", json={"scheduled_for": _day(1)}, headers=_auth(token)
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["recurrence_count"] == 3
    resolved = await client.post(
        f"/families/{unit}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["scheduled_for"] == _day(15)
    assert resolved.json()["recurrence_count"] == 2
    assert resolved.json()["recurrence_until"] == _day(29)
    final = await client.post(
        f"/families/{unit}/events/{resolved.json()['id']}/resolve",
        json=await resolve_body(resolved.json()["id"]),
        headers=_auth(token),
    )
    assert final.status_code == 200, final.text
    assert final.json()["scheduled_for"] == _day(29)
    assert final.json()["recurrence_count"] == 1
    assert final.json()["recurrence_until"] == _day(29)


@pytest.mark.pg
async def test_moved_infusion_roll_on_postgres(pg_client):
    await test_moved_infusion_roll_dates_and_counts(pg_client, 14, 1, [15, 29, 43], "candidate")


@pytest.mark.parametrize(
    "interval,move,want_on,want_count",
    [
        (1, 0, 0, 3),
        (1, 1, 0, 3),
        (1, -1, 1, 3),
        (7, 0, 0, 3),
        (7, 1, 0, 4),
        (7, -1, 0, 4),
        (14, 0, 0, 3),
        (14, 1, 0, 4),
        (14, -1, 0, 4),
    ],
)
async def test_automatic_infusion_paths_share_history_counts(
    client, interval, move, want_on, want_count
):
    import app.db as db
    from app.models.treatment import TreatmentCycle
    from app.security.principal import Principal
    from app.services.treatment import sync_reminders
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, f"automatic-count-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=interval, cycles_planned=4
    )
    await _resolved_infusion_date(client, token, unit, me, cycle["id"], interval + move)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    for operation in ("arm", "rearm", "patch"):
        response = (
            await client.patch(url, headers=_auth(token), json={"notes": "Synthetic note"})
            if operation == "patch"
            else await client.post(f"{url}/reminders", headers=_auth(token))
        )
        assert response.status_code == (201 if operation == "arm" else 200), response.text
        event_id = response.json()["reminders_event_id"]
        [event] = [e for e in await _events(client, token, unit) if e["status"] == "scheduled"]
        assert event["scheduled_for"] == _day(want_on)
        assert event["recurrence_count"] == want_count
        assert event["recurrence_until"] == _day(3 * interval)
    async with db.SessionLocal() as session:
        stored = await session.get(TreatmentCycle, uuid.UUID(cycle["id"]))
        event, changed = await sync_reminders(
            session, stored, principal=Principal.worker("regression"), today=TODAY
        )
        assert event is not None
        assert str(event.id) == event_id
        assert event.scheduled_for == TODAY + datetime.timedelta(days=want_on)
        assert event.recurrence_count == want_count
        assert event.recurrence_until == TODAY + datetime.timedelta(days=3 * interval)
        assert changed is False
        await session.commit()


@pytest.mark.parametrize(
    "days,count,prefix,want_count",
    [
        (998, None, 0, 999),
        (999, None, 0, 1000),
        (1000, None, 0, None),
        (None, None, 0, None),
        (None, None, 3, None),
        (None, 1000, 3, 1000),
    ],
)
async def test_infusion_walk_bounds_counting_and_resolved_prefix(
    db_session, monkeypatch, days, count, prefix, want_count
):
    import app.services.treatment as treatment
    from app.models.schedule import CalendarEvent, EventStatus, EventType, RecurrenceUnit
    from app.models.treatment import TreatmentCycle
    from tests.test_scaling_schedule import _seed_family

    family, member = await _seed_family(db_session)
    cycle = TreatmentCycle(
        family_id=family,
        member_id=member,
        started_on=TODAY,
        cycle_length_days=1,
        cycles_planned=None,
        status="active",
        payload_ciphertext=b"",
    )
    db_session.add(cycle)
    await db_session.flush()
    for offset in range(prefix):
        db_session.add(
            CalendarEvent(
                family_id=family,
                member_id=member,
                treatment_cycle_id=cycle.id,
                event_type=EventType.treatment,
                status=EventStatus.completed,
                scheduled_for=TODAY + datetime.timedelta(days=offset),
                title_ciphertext=b"",
            )
        )
    await db_session.flush()
    until = datetime.date.max if days is None else TODAY + datetime.timedelta(days=days)
    candidate = CalendarEvent(
        scheduled_for=TODAY,
        recurrence_interval=1,
        recurrence_unit=RecurrenceUnit.day,
        recurrence_count=count,
        recurrence_until=until,
    )
    steps = 0
    next_date = treatment.next_occurrence_date

    def bounded_next(event):
        nonlocal steps
        steps += 1
        assert steps <= 1000 + prefix, "infusion walk exceeded the schema bound plus history"
        return next_date(event)

    monkeypatch.setattr(treatment, "next_occurrence_date", bounded_next)
    upcoming = await treatment.next_unresolved_infusion(
        db_session, cycle, TODAY, candidate=candidate
    )
    assert upcoming is not None
    assert upcoming.on == TODAY + datetime.timedelta(days=prefix)
    assert upcoming.until == until
    assert upcoming.remaining == want_count


@pytest.mark.parametrize("operation", ["edit", "reopen", "roll"])
async def test_far_future_infusion_end_is_bounded_on_every_event_path(
    client, monkeypatch, operation
):
    import app.db as db
    import app.services.treatment as treatment
    from app.models.schedule import CalendarEvent, EventStatus
    from tests.test_schedule import _enable_treatments_for_family

    token, unit, me = await _ctx(client, f"far-infusion-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(unit)
    cycle = await _make(
        client, token, unit, me, started_on=_day(0), cycle_length_days=1, cycles_planned=None
    )
    armed = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    if operation != "edit":
        async with db.SessionLocal() as session:
            event = await session.get(CalendarEvent, uuid.UUID(event_id))
            event.recurrence_until = datetime.date.max
            if operation == "reopen":
                event.status = EventStatus.completed
            await session.commit()
    steps = 0
    next_date = treatment.next_occurrence_date

    def bounded_next(event):
        nonlocal steps
        steps += 1
        assert steps <= 1000, "far-future event path performed an unbounded recurrence walk"
        return next_date(event)

    monkeypatch.setattr(treatment, "next_occurrence_date", bounded_next)
    url = f"/families/{unit}/events/{event_id}"
    response = (
        await client.post(f"{url}/resolve", json=await resolve_body(event_id), headers=_auth(token))
        if operation == "roll"
        else await client.patch(
            url,
            headers=_auth(token),
            json={"status": "scheduled"}
            if operation == "reopen"
            else {"recurrence_until": "9999-12-31", "recurrence_count": None},
        )
    )
    assert response.status_code == 200, response.text
    assert response.json()["recurrence_count"] is None
    assert response.json()["recurrence_until"] == (None if operation == "edit" else "9999-12-31")
    if operation == "edit":
        assert steps == 0  # Client recurrence edits are ignored, without walking their horizon.
    assert response.json()["scheduled_for"] == _day(1 if operation == "roll" else 0)


@pytest.mark.pg
async def test_far_future_infusion_end_on_postgres(pg_client, monkeypatch):
    await test_far_future_infusion_end_is_bounded_on_every_event_path(
        pg_client, monkeypatch, "roll"
    )


async def test_cycle_reports_its_reminder_state(client):
    """The client needs to render "Reminders on" — it cannot derive that locally."""
    token, unit, me = await _ctx(client, "state@example.com")
    cycle = await _make(client, token, unit, me)
    listed = (await client.get(f"/families/{unit}/treatment-cycles", headers=_auth(token))).json()
    assert listed[0]["reminders_event_id"] is None

    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    listed = (await client.get(f"/families/{unit}/treatment-cycles", headers=_auth(token))).json()
    assert listed[0]["reminders_event_id"] is not None


# --------------------------------------------------------------------------- event link


async def test_deleting_a_cycle_removes_its_reminders(client):
    """The audit deleted a treatment and both reminder series kept firing."""
    token, unit, me = await _ctx(client, "cascade@example.com")
    cycle = await _make(client, token, unit, me)
    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert len(await _events(client, token, unit)) == 1

    r = await client.delete(
        f"/families/{unit}/treatment-cycles/{cycle['id']}", headers=_auth(token)
    )
    assert r.status_code == 204
    assert not await _events(client, token, unit)


@pytest.mark.parametrize("finished", ["completed", "stopped"])
async def test_finishing_a_treatment_cancels_its_reminders(client, finished):
    token, unit, me = await _ctx(client, f"{finished}@example.com")
    cycle = await _make(client, token, unit, me)
    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )

    r = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json={"status": finished},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["reminders_event_id"] is None
    assert not await _events(client, token, unit)


async def test_pausing_suspends_and_resuming_rearms(client):
    token, unit, me = await _ctx(client, "paused@example.com")
    cycle = await _make(client, token, unit, me)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    await client.post(f"{url}/reminders", headers=_auth(token))

    paused = await client.patch(url, json={"status": "paused"}, headers=_auth(token))
    assert paused.json()["reminders_event_id"] is None
    assert not await _events(client, token, unit)

    resumed = await client.patch(url, json={"status": "active"}, headers=_auth(token))
    assert resumed.json()["reminders_event_id"] is not None
    events = await _events(client, token, unit)
    assert len(events) == 1
    assert datetime.date.fromisoformat(events[0]["scheduled_for"]) >= TODAY


async def test_reminders_can_be_removed_explicitly(client):
    """The bell must be a toggle — the audit could arm but never disarm."""
    token, unit, me = await _ctx(client, "disarm@example.com")
    cycle = await _make(client, token, unit, me)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders"
    await client.post(url, headers=_auth(token))

    r = await client.delete(url, headers=_auth(token))
    assert r.status_code == 204
    assert not await _events(client, token, unit)
    # Disarming an unarmed cycle is not an error.
    assert (await client.delete(url, headers=_auth(token))).status_code == 204


async def test_rescheduling_a_cycle_moves_its_reminders(client):
    """Editing the schedule must move the live series, not leave it on the old dates."""
    token, unit, me = await _ctx(client, "reschedule@example.com")
    cycle = await _make(client, token, unit, me)
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    await client.post(f"{url}/reminders", headers=_auth(token))
    before = (await _events(client, token, unit))[0]["scheduled_for"]

    # 30, not 21: at 116 days elapsed a 21-day cycle happens to land the next infusion on
    # the same date as a 14-day one, which would make this test pass for the wrong reason.
    await client.patch(url, json={"cycle_length_days": 30}, headers=_auth(token))
    after = (await _events(client, token, unit))[0]
    assert after["scheduled_for"] != before
    assert after["recurrence_interval"] == 30


# --------------------------------------------------------------------------- long cycles


@pytest.mark.parametrize("length", [180, 365])
async def test_long_cycles_can_be_reminded(client, length):
    """Six-monthly denosumab and annual zoledronic acid are ordinary regimens. The
    recurrence bound used to stop at 120 days and the user saw only "Could not create the
    reminders."."""
    token, unit, me = await _ctx(client, f"long{length}@example.com")
    cycle = await _make(
        client, token, unit, me, cycle_length_days=length, cycles_planned=4, started_on=_day(-10)
    )
    r = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert r.status_code == 201, r.text
    assert (await _events(client, token, unit))[0]["recurrence_interval"] == length


# --------------------------------------------------------------------------- tenancy


async def test_reminders_are_family_scoped(client):
    """Arming reminders must not become a new way to reach another family's cycle."""
    token_a, unit_a, me_a = await _ctx(client, "victim@example.com")
    cycle = await _make(client, token_a, unit_a, me_a)
    token_b, unit_b, _ = await _ctx(client, "attacker@example.com")

    via_own = await client.post(
        f"/families/{unit_b}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token_b)
    )
    assert via_own.status_code == 404
    via_theirs = await client.post(
        f"/families/{unit_a}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token_b)
    )
    assert via_theirs.status_code == 404
    assert via_theirs.json() == {"detail": "feature not available"}
    assert not await _events(client, token_a, unit_a)


async def test_reminders_require_write_access(client, monkeypatch):
    """A viewer is read-only: arming a reminder is a write."""
    from app import deps

    token, unit, me = await _ctx(client, "viewer@example.com")
    cycle = await _make(client, token, unit, me)

    async def _no_write(session, user_id, family_id):
        return False

    monkeypatch.setattr(deps, "user_can_write", _no_write)
    r = await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert r.status_code == 403


# --------------------------------------------------------------------------- listing


async def test_list_is_paginated_and_puts_active_first(client):
    """45 rows came back unbounded, ordered so a stopped regimen outranked the active
    one."""
    token, unit, me = await _ctx(client, "paging@example.com")
    for i in range(6):
        await _make(
            client, token, unit, me, regimen=f"old-{i}", status="stopped", started_on=_day(-10)
        )
    await _make(client, token, unit, me, regimen="current", started_on=_day(-400))

    page = (
        await client.get(f"/families/{unit}/treatment-cycles?limit=3", headers=_auth(token))
    ).json()
    assert len(page) == 3
    assert page[0]["regimen"] == "current", "the active regimen must never be buried"

    rest = (
        await client.get(
            f"/families/{unit}/treatment-cycles?limit=3&offset=3", headers=_auth(token)
        )
    ).json()
    assert len(rest) == 3
    assert {r["id"] for r in page}.isdisjoint({r["id"] for r in rest})


async def test_list_ordering_is_stable(client):
    """Rows sharing a start date must not shuffle between calls."""
    token, unit, me = await _ctx(client, "stable@example.com")
    for i in range(8):
        await _make(client, token, unit, me, regimen=f"same-{i}", started_on=_day(-5))
    url = f"/families/{unit}/treatment-cycles"
    first = [r["id"] for r in (await client.get(url, headers=_auth(token))).json()]
    second = [r["id"] for r in (await client.get(url, headers=_auth(token))).json()]
    assert first == second


async def test_a_family_cannot_hoard_unbounded_cycles(client, monkeypatch):
    """Every list read decrypts every row, so the table needs a ceiling."""
    from app.api import treatment as treatment_api

    monkeypatch.setattr(treatment_api, "MAX_CYCLES_PER_FAMILY", 3)
    token, unit, me = await _ctx(client, "cap@example.com")
    for i in range(3):
        await _make(client, token, unit, me, regimen=f"r{i}")

    r = await client.post(
        f"/families/{unit}/treatment-cycles",
        json={
            "member_id": me,
            "started_on": _day(0),
            "cycle_length_days": 14,
            "status": "active",
            "regimen": "one too many",
        },
        headers=_auth(token),
    )
    assert r.status_code == 409


# --------------------------------------------------------------------------- start-date bound


@pytest.mark.parametrize("bad", ["0001-01-01", "9999-12-31", "1899-12-31"])
async def test_start_date_is_bounded(client, bad):
    """0001-01-01 was accepted and rendered as C739853D1."""
    token, unit, me = await _ctx(client, f"date{bad[:4]}@example.com")
    r = await client.post(
        f"/families/{unit}/treatment-cycles",
        json={
            "member_id": me,
            "started_on": bad,
            "cycle_length_days": 14,
            "status": "active",
            "regimen": "out of range",
        },
        headers=_auth(token),
    )
    assert r.status_code == 422


async def test_a_sensible_future_start_is_still_allowed(client):
    """Scheduling a course that begins next month is ordinary, not an error."""
    token, unit, me = await _ctx(client, "soon@example.com")
    await _make(client, token, unit, me, started_on=_day(60))


# --------------------------------------------------------------------------- write throttle


async def test_writes_are_rate_limited(client, monkeypatch):
    """40 back-to-back creates all returned 201. Every row costs a key unwrap."""
    import time

    from app.deps import get_redis
    from app.main import app
    from app.services import ratelimit

    class FrozenWindow:
        """The limiter's clock only. 70 creates on a loaded runner crossed a fixed-window
        boundary, split the count over two buckets and never saw a 429."""

        def __getattr__(self, name):
            return getattr(time, name)

        def time(self):
            return 1_800_000_000.0

    monkeypatch.setattr(ratelimit, "time", FrozenWindow())

    class FakeRedis(CountsInWindow):
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}
            self.expiries: dict[str, int] = {}

        async def incr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
            if key not in self.counts or (nx and key in self.expiries):
                return False
            self.expiries[key] = seconds
            return True

    fake = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: fake
    try:
        token, unit, me = await _ctx(client, "throttle@example.com")
        statuses = []
        for i in range(70):
            r = await client.post(
                f"/families/{unit}/treatment-cycles",
                json={
                    "member_id": me,
                    "started_on": _day(0),
                    "cycle_length_days": 14,
                    "status": "active",
                    "regimen": f"burst-{i}",
                },
                headers=_auth(token),
            )
            statuses.append(r.status_code)
            if r.status_code == 429:
                break
        assert 429 in statuses, "treatment writes must go through the shared rate limiter"
    finally:
        app.dependency_overrides.pop(get_redis, None)


# --------------------------------------------------------------------------- privacy


async def test_regimen_can_be_kept_private(client):
    """The regimen name is a diagnosis in a word — it needs the same Tier-2 opt-out
    that genetics and supplements already have, in place BEFORE any egress uses it."""
    token, unit, me = await _ctx(client, "private@example.com")
    cycle = await _make(client, token, unit, me)
    assert cycle["exclude_from_processing"] is False

    r = await client.patch(
        f"/families/{unit}/treatment-cycles/{cycle['id']}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["exclude_from_processing"] is True

    listed = (await client.get(f"/families/{unit}/treatment-cycles", headers=_auth(token))).json()
    assert listed[0]["exclude_from_processing"] is True


async def test_private_regimens_are_kept_out_of_reports(client):
    """The owner still sees it; a shared report never does."""
    from app.models.treatment import TreatmentCycle
    from app.services.report_share import collect_treatments

    token, unit, me = await _ctx(client, "reportfilter@example.com")
    await _make(client, token, unit, me, regimen="shared-ok")
    private = await _make(client, token, unit, me, regimen="kept-private")
    await client.patch(
        f"/families/{unit}/treatment-cycles/{private['id']}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )

    import app.db as _db
    from app.security.principal import Principal

    async with _db.SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(TreatmentCycle).where(TreatmentCycle.family_id == uuid.UUID(unit))
                )
            ).scalars()
        )
        assert len(rows) == 2
        shared = await collect_treatments(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(me),
            principal=Principal.user(rows[0].family_id),
        )
    names = {t.regimen for t in shared}
    assert "shared-ok" in names
    assert "kept-private" not in names, "a Tier-2 regimen must never leave the family"


# --------------------------------------------------------------------------- audit trail


async def test_reminder_text_never_carries_the_regimen(client):
    """The whole point of Tier-1: a lock-screen notification must not name the drug."""
    token, unit, me = await _ctx(client, "leak@example.com")
    cycle = await _make(client, token, unit, me, regimen="R-CHOP")
    await client.post(
        f"/families/{unit}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    event = (await _events(client, token, unit))[0]
    assert "R-CHOP" not in event["title"]
    assert "R-CHOP" not in (event["notes"] or "")

    audit = (await client.get(f"/families/{unit}/audit", headers=_auth(token))).json()
    rows = audit["items"] if isinstance(audit, dict) else audit
    assert not any("R-CHOP" in str(row) for row in rows)


# --------------------------------------------------------------------------- assistant snapshot


async def _snapshot(unit: str, member: str) -> str:
    """The assistant's structured snapshot for one person, flattened to text."""
    import app.db as _db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    async with _db.SessionLocal() as session:
        chunks = await gather_structured_context(
            session,
            family_id=uuid.UUID(unit),
            principal=Principal.user(str(uuid.uuid4())),
            user_id=uuid.uuid4(),
            member_id=uuid.UUID(member),
        )
    return " ".join(c.text for c in chunks)


async def test_the_assistant_can_see_an_active_treatment(client):
    """The question "what am I on?" was unanswerable — treatments were in no agent path at all.

    The snapshot reads Tier-1 through the audited boundary, which is exactly why it has to
    respect the same "Keep private" opt-out the physician report does.
    """
    token, unit, me = await _ctx(client, "assistant@example.com")
    await _make(client, token, unit, me, regimen="FOLFOX (mFOLFOX6)")

    blob = await _snapshot(unit, me)
    assert "FOLFOX" in blob, "the assistant cannot answer about a regimen it never sees"
    # It must carry WHERE in the course the person is, not just the name — that is the
    # question people actually ask.
    assert "C9" in blob


async def test_a_private_treatment_is_invisible_to_the_assistant(client):
    """The Tier-2 opt-out holds on the agent path exactly as it holds on the report."""
    token, unit, me = await _ctx(client, "assistantpriv@example.com")
    await _make(client, token, unit, me, regimen="SHAREABLE-REGIMEN")
    private = await _make(client, token, unit, me, regimen="SECRET-REGIMEN")
    await client.patch(
        f"/families/{unit}/treatment-cycles/{private['id']}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )

    blob = await _snapshot(unit, me)
    assert "SHAREABLE-REGIMEN" in blob
    assert "SECRET-REGIMEN" not in blob, "a Tier-2 regimen must never reach an agent"


async def test_a_finished_treatment_is_not_reported_as_current(client):
    """A stopped course is history, not "what you are on" — saying otherwise would have the
    assistant tell someone they are still on chemo."""
    token, unit, me = await _ctx(client, "assistantdone@example.com")
    await _make(client, token, unit, me, regimen="STOPPED-REGIMEN", status="stopped")

    assert "STOPPED-REGIMEN" not in await _snapshot(unit, me)


async def _event_flags(unit: str) -> dict[str, bool]:
    import app.db as db
    from app.models.schedule import CalendarEvent

    async with db.SessionLocal() as session:
        rows = await session.execute(
            select(CalendarEvent.id, CalendarEvent.exclude_from_processing).where(
                CalendarEvent.family_id == uuid.UUID(unit)
            )
        )
        return {str(event_id): flag for event_id, flag in rows}


@pytest.mark.parametrize("private_at", ["create", "edit"])
async def test_a_private_course_reminder_stays_private_as_it_rolls_forward(client, private_at):
    """The reminder of a "Keep private" course carries the flag itself, so resolving it
    builds the next occurrence private too, and making the course public again releases it."""
    token, unit, me = await _ctx(client, f"private-roll-{private_at}@example.com")
    cycle = await _make(
        client,
        token,
        unit,
        me,
        started_on=_day(0),
        cycle_length_days=1,
        cycles_planned=3,
        exclude_from_processing=private_at == "create",
    )
    url = f"/families/{unit}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    first = armed.json()["reminders_event_id"]
    if private_at == "edit":
        saved = await client.patch(
            url, json={"exclude_from_processing": True}, headers=_auth(token)
        )
        assert saved.status_code == 200, saved.text
    assert await _event_flags(unit) == {first: True}

    resolved = await client.post(
        f"/families/{unit}/events/{first}/resolve",
        json=await resolve_body(first),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    following = resolved.json()["id"]
    assert following != first
    assert await _event_flags(unit) == {first: True, following: True}

    saved = await client.patch(url, json={"exclude_from_processing": False}, headers=_auth(token))
    assert saved.status_code == 200, saved.text
    assert await _event_flags(unit) == {first: False, following: False}
