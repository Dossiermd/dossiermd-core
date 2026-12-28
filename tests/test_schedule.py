"""End-to-end tests for the treatment/test calendar and reminders."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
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
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["date", "time", "lead", "notes", "unchanged"])
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_patch_retires_only_changed_reminder_timing(
    client, monkeypatch, tick_reminders, change, has_reminder
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, Notification
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )

    token, family, member = await _ctx(client, "move-reminder@example.com")
    day = datetime.date(2026, 10, 13)
    now = datetime.datetime(2026, 10, 13, 22, tzinfo=datetime.UTC)
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": day.isoformat(),
            "scheduled_time": "08:00",
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    # Timezone is stored by email-in/supplements; EventUpdate has no timezone field.
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.timezone = "Europe/London"
        await session.commit()

    async def reminders():
        async with db.SessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Notification).where(Notification.event_id == event_id)
                    )
                ).scalars()
            )

    if has_reminder:
        await tick_reminders(now)
    before = await reminders()
    assert len(before) == int(has_reminder)
    changes = {
        "date": {"scheduled_for": "2026-10-14"},
        "time": {"scheduled_time": "10:00"},
        "lead": {"reminder_days_before": 1},
        "notes": {"notes": "Synthetic note"},
        "unchanged": {"scheduled_for": day.isoformat(), "scheduled_time": "08:00"},
    }
    timing_changed = change in {"date", "time", "lead"}
    bus = _capture_reminder_changes(monkeypatch)
    patched = await client.patch(
        f"/families/{family}/events/{event_id}", json=changes[change], headers=_auth(token)
    )
    assert patched.status_code == 200, patched.text
    assert ((family, "notifications") in bus.events) == (has_reminder and timing_changed)
    assert _committed_before_first_publish(bus.log)
    assert len(await reminders()) == int(has_reminder and not timing_changed)
    await tick_reminders(now + datetime.timedelta(days=1))
    await tick_reminders(now + datetime.timedelta(days=1))
    [after] = await reminders()
    assert after.due_on == (datetime.date(2026, 10, 14) if change == "date" else day)
    expected_due = (
        None
        if change == "lead"
        else datetime.datetime(
            2026,
            10,
            14 if change == "date" else 13,
            9 if change == "time" else 7,
            tzinfo=datetime.UTC,
        )
    )
    assert (after.due_at.replace(tzinfo=datetime.UTC) if after.due_at else None) == expected_due
    if has_reminder:
        assert (after.id != before[0].id) == timing_changed


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("change", ["date", "time", "timezone", "lead", "unchanged"])
async def test_reopen_and_move_retires_old_timing_once(
    client, monkeypatch, tick_reminders, outcome, change
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, Notification
    from tests.test_family_realtime import (
        _capture_reminder_changes,
        _committed_before_first_publish,
    )

    token, family, member = await _ctx(client, "reopen-move@example.com")
    created = await client.post(
        f"/families/{family}/events",
        headers=_auth(token),
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": "2026-10-13",
            "scheduled_time": "08:00",
            "reminder_days_before": 0,
        },
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.timezone = "Europe/London"
        await session.commit()
    now = datetime.datetime(2026, 10, 13, 22, tzinfo=datetime.UTC)

    async def reminders():
        async with db.SessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Notification).where(Notification.event_id == event_id)
                    )
                ).scalars()
            )

    await tick_reminders(now)
    [before] = await reminders()
    resolved = await client.patch(
        f"/families/{family}/events/{event_id}", json={"status": outcome}, headers=_auth(token)
    )
    assert resolved.status_code == 200, resolved.text
    changes = {
        "date": {"scheduled_for": "2026-10-14"},
        "time": {"scheduled_time": "10:00"},
        "timezone": {},
        "lead": {"reminder_days_before": 1},
        "unchanged": {},
    }
    if change == "timezone":
        import app.api.schedule as schedule_api

        update = schedule_api.update_reminder_timing

        async def update_timezone(session, event, **timing):
            # EventUpdate has no zone field; supply that input at the helper boundary
            # while retaining the real PATCH transaction, helper and publication.
            return await update(session, event, **{**timing, "timezone": "UTC"})

        monkeypatch.setattr(schedule_api, "update_reminder_timing", update_timezone)
    bus = _capture_reminder_changes(monkeypatch)
    reopened = await client.patch(
        f"/families/{family}/events/{event_id}",
        headers=_auth(token),
        json={"status": "scheduled", **changes[change]},
    )
    assert reopened.status_code == 200, reopened.text
    assert bus.events.count((family, "notifications")) == 1
    assert _committed_before_first_publish(bus.log)
    assert len(await reminders()) == int(change == "unchanged")
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event.reminder_generated == (change == "unchanged")
    await tick_reminders(now + datetime.timedelta(days=1))
    await tick_reminders(now + datetime.timedelta(days=1))
    [after] = await reminders()
    assert after.due_on == datetime.date(2026, 10, 14 if change == "date" else 13)
    expected = (
        None
        if change == "lead"
        else datetime.datetime(
            2026,
            10,
            14 if change == "date" else 13,
            9 if change == "time" else 8 if change == "timezone" else 7,
            tzinfo=datetime.UTC,
        )
    )
    assert (after.due_at.replace(tzinfo=datetime.UTC) if after.due_at else None) == expected
    assert (after.id != before.id) == (change != "unchanged")


@pytest.mark.asyncio
async def test_helper_reopens_and_changes_timezone_once(client, tick_reminders):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus, Notification
    from app.security.locks import acquire_family_crypto_lock
    from app.services.schedule import lock_event, update_reminder_timing

    token, family, member = await _ctx(client, "reopen-zone@example.com")
    response = await client.post(
        f"/families/{family}/events",
        headers=_auth(token),
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": "2026-10-13",
            "scheduled_time": "08:00",
            "reminder_days_before": 0,
        },
    )
    assert response.status_code == 201, response.text
    event_id = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.timezone = "Europe/London"
        await session.commit()
    now = datetime.datetime(2026, 10, 13, 22, tzinfo=datetime.UTC)
    await tick_reminders(now)
    async with db.SessionLocal() as session:
        before = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
    resolved = await client.patch(
        f"/families/{family}/events/{event_id}", json={"status": "completed"}, headers=_auth(token)
    )
    assert resolved.status_code == 200, resolved.text
    # EventUpdate has no writable timezone: exercise the real shared helper directly.
    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, uuid.UUID(family), blocking=True)
        event = await lock_event(session, event_id)
        changed = await update_reminder_timing(
            session,
            event,
            scheduled_for=event.scheduled_for,
            scheduled_time=event.scheduled_time,
            timezone="UTC",
            reminder_days_before=0,
            status=EventStatus.scheduled,
        )
        assert changed is True  # the caller must publish notifications after this commit
        assert event.status == EventStatus.scheduled
        assert event.reminder_generated is False
        assert (
            await session.scalar(select(Notification.id).where(Notification.event_id == event_id))
            is None
        )
        await session.commit()
    await tick_reminders(now)
    await tick_reminders(now)
    async with db.SessionLocal() as session:
        after = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
        assert after.id != before.id
        assert after.due_at.replace(tzinfo=datetime.UTC) == datetime.datetime(
            2026, 10, 13, 8, tzinfo=datetime.UTC
        )


@pytest.mark.pg
@pytest.mark.asyncio
async def test_reopen_and_move_retirement_on_postgres(pg_client, monkeypatch, tick_reminders):
    await test_reopen_and_move_retires_old_timing_once(
        pg_client, monkeypatch, tick_reminders, "completed", "date"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("via_patch", [False, True])
@pytest.mark.parametrize("expire_before_reopen", [False, True])
async def test_resolved_reminder_expires_and_reopen_generates_once(
    client, monkeypatch, outcome, via_patch, expire_before_reopen
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    import app.worker.main as worker
    from app.models.schedule import CalendarEvent, Notification
    from app.services.digest import digest_counts
    from app.services.schedule import families_with_reminder_work

    token, family, member = await _ctx(client, "resolved-reminder@example.com")
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": _date(3),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    family_id = uuid.UUID(family)
    url = f"/families/{family}/events/{event_id}"
    assert await worker.tick_reminders({}) == 1
    async with db.SessionLocal() as session:
        original = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
        assert original.read_at is None
        original_id = original.id

    resolved = await (
        client.patch(url, json={"status": outcome}, headers=_auth(token))
        if via_patch
        else client.post(
            f"{url}/resolve", json=await resolve_body(event_id, outcome), headers=_auth(token)
        )
    )
    assert resolved.status_code == 200, resolved.text
    if expire_before_reopen:
        async with db.SessionLocal() as session:
            assert family_id in await families_with_reminder_work(session, datetime.date.today())
        assert await worker.tick_reminders({}) == 0
        async with db.SessionLocal() as session:
            assert (
                await session.execute(select(Notification).where(Notification.event_id == event_id))
            ).scalars().all() == []
            counts = await digest_counts(session, family_id, datetime.date.today())
            assert counts.unread == 0

    reopened = await client.patch(url, json={"status": "scheduled"}, headers=_auth(token))
    assert reopened.status_code == 200, reopened.text
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event.reminder_generated is (not expire_before_reopen)
    assert await worker.tick_reminders({}) == int(expire_before_reopen)
    assert await worker.tick_reminders({}) == 0
    async with db.SessionLocal() as session:
        reminder = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
        assert (reminder.id != original_id) is expire_before_reopen
        assert (await digest_counts(session, family_id, datetime.date.today())).unread == 1


@pytest.mark.asyncio
async def test_create_and_list_event(client):
    token, unit_id, self_id = await _ctx(client, "cal@example.com")
    r = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "screening",
            "title": "Diabetic eye screening",
            "scheduled_for": _date(30),
            "reminder_days_before": 14,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["title"] == "Diabetic eye screening"

    events = (await client.get(f"/families/{unit_id}/events", headers=_auth(token))).json()
    assert len(events) == 1
    assert events[0]["title"] == "Diabetic eye screening"  # decrypted on read


@pytest.mark.asyncio
async def test_spawned_timed_event_preserves_zone_and_reminder_instant(client):
    import uuid

    import app.db as db
    from app.models.schedule import CalendarEvent
    from app.security.principal import Principal
    from app.services.schedule import generate_due_reminders

    token, family, member = await _ctx(client, "spawned-zone@example.com")
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Timed visit",
            "notes": "Synthetic visit notes",
            "location": "Synthetic clinic",
            "scheduled_for": "2026-03-07",
            "scheduled_time": "08:15",
            "recurrence_interval": 1,
            "recurrence_unit": "day",
            "recurrence_count": 3,
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    original_id = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        original = await session.get(CalendarEvent, original_id)
        original.timezone = "America/Los_Angeles"
        original.reminder_generated = True
        await session.commit()
    resolved = await client.post(
        f"/families/{family}/events/{original_id}/resolve",
        json=await resolve_body(original_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    spawned = resolved.json()
    assert spawned["id"] != str(original_id)
    assert spawned["scheduled_for"] == "2026-03-08"
    assert spawned["scheduled_time"] == "08:15"
    assert spawned["recurrence_count"] == 2
    for field in ("title", "notes", "location"):
        assert spawned[field] == created.json()[field]
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(spawned["id"]))
        assert event.timezone == "America/Los_Angeles"
        assert event.completed_on is None
        assert event.reminder_generated is False
        original = await session.get(CalendarEvent, original_id)
        assert event.title_ciphertext != original.title_ciphertext
        # The next day crosses US daylight saving: 08:15 PDT is 15:15 UTC.
        now = datetime.datetime(2026, 3, 8, 15, 14, tzinfo=datetime.UTC)
        notifications = await generate_due_reminders(
            session, uuid.UUID(family), now.date(), Principal.worker("reminders"), now=now
        )
        note = next(n for n in notifications if n.event_id == event.id)
        assert note.due_at == datetime.datetime(2026, 3, 8, 15, 15, tzinfo=datetime.UTC)


@pytest.mark.parametrize("remaining", [None, 3])
def test_next_occurrence_column_inventory_and_living_roll(remaining):
    import uuid

    from app.models.measurement import MetricType
    from app.models.schedule import CalendarEvent, EventStatus, EventType, RecurrenceUnit
    from app.services.schedule import _next_occurrence, roll_reminder_forward

    series = {
        "family_id": uuid.uuid4(),
        "member_id": uuid.uuid4(),
        "record_id": uuid.uuid4(),
        "supplement_id": uuid.uuid4(),
        "document_id": uuid.uuid4(),
        "treatment_cycle_id": uuid.uuid4(),
        "exclude_from_processing": True,
        "event_type": EventType.assessment,
        "is_reminder": True,
        "metric_type": MetricType.other,
        "custom_metric": "synthetic-series",
        "questionnaire_key": "phq9",
        "scheduled_time": "08:15",
        "timezone": "America/Los_Angeles",
        "recurrence_interval": 1,
        "recurrence_unit": RecurrenceUnit.week,
        "recurrence_weekdays": "0,2",
        "recurrence_until": datetime.date(2026, 2, 1),
        "reminder_days_before": 2,
        "external_uid_hash": "a" * 64,
        # Whether the series' reminders are generated at all (off for a questionnaire that is
        # no longer offered): a property of the series, so the next occurrence keeps it. Set
        # to the non-default here to prove it is carried, not re-defaulted.
        "schedule_active": False,
    }
    per_occurrence = {
        "id",
        "created_at",
        "updated_at",
        "status",
        "completed_on",
        "reminder_generated",
    }
    advanced = {"scheduled_for", "recurrence_count"}
    reencrypted = {"title_ciphertext", "notes_ciphertext", "location_ciphertext"}
    columns = set(CalendarEvent.__table__.columns.keys())
    # Every new column needs an explicit inheritance/state/content decision here.
    assert columns == set(series) | per_occurrence | advanced | reencrypted
    original = CalendarEvent(
        **series,
        id=uuid.uuid4(),
        created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        updated_at=datetime.datetime(2026, 1, 5, tzinfo=datetime.UTC),
        scheduled_for=datetime.date(2026, 1, 5),
        recurrence_count=remaining,
        status=EventStatus.completed,
        completed_on=datetime.date(2026, 1, 5),
        reminder_generated=True,
        title_ciphertext=b"synthetic title ciphertext",
        notes_ciphertext=b"synthetic notes ciphertext",
        location_ciphertext=b"synthetic location ciphertext",
    )
    spawned = _next_occurrence(original, datetime.date(2026, 1, 7))
    for field, value in series.items():
        assert getattr(spawned, field) == value, field
    assert spawned.scheduled_for == datetime.date(2026, 1, 7)
    assert spawned.recurrence_count == (2 if remaining is not None else None)
    assert spawned.status == EventStatus.scheduled
    for field in per_occurrence - {"status", "reminder_generated"}:
        assert getattr(spawned, field) is None, field
    assert not spawned.reminder_generated
    assert spawned.title_ciphertext == b""
    assert spawned.notes_ciphertext is None
    assert spawned.location_ciphertext is None

    original.status = EventStatus.scheduled
    original.completed_on = None
    before_roll = {field: getattr(original, field) for field in columns}
    assert roll_reminder_forward(original, datetime.date(2026, 1, 7))
    assert original.scheduled_for == datetime.date(2026, 1, 7)
    assert original.recurrence_count == (2 if remaining is not None else None)
    assert original.reminder_generated is False
    for field in columns - advanced - {"reminder_generated"}:
        assert getattr(original, field) == before_roll[field], field


async def _enable_treatments_for_family(family):
    from sqlalchemy import select

    import app.db as db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        flag = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "treatments"))
        ).scalar_one_or_none()
        if flag is None:
            flag = FeatureFlag(key="treatments", default_enabled=False, rules={})
            session.add(flag)
        rules = dict(flag.rules or {})
        allow = dict(rules.get("allow") or {})
        allow["families"] = [*(allow.get("families") or []), family]
        rules["allow"] = allow
        flag.rules = rules
        await session.commit()


async def _assert_spawned_treatment_lifecycle(client, finish):
    import uuid

    from sqlalchemy.exc import IntegrityError

    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus, EventType

    token, family, member = await _ctx(client, f"spawned-treatment-{finish}@example.com")
    await _enable_treatments_for_family(family)
    created = await client.post(
        f"/families/{family}/treatment-cycles",
        json={
            "member_id": member,
            "started_on": _date(0),
            "cycle_length_days": 7,
            "cycles_planned": 3,
            "regimen": "Synthetic regimen",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    cycle_id = created.json()["id"]
    url = f"/families/{family}/treatment-cycles/{cycle_id}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    original_id = armed.json()["reminders_event_id"]
    resolved = await client.post(
        f"/families/{family}/events/{original_id}/resolve",
        json=await resolve_body(original_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    spawned_id = resolved.json()["id"]
    assert spawned_id != original_id
    listed = await client.get(f"/families/{family}/treatment-cycles", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["reminders_event_id"] == spawned_id
    reopened = await client.patch(
        f"/families/{family}/events/{original_id}",
        json={"status": "scheduled", "notes": "Must not be written"},
        headers=_auth(token),
    )
    assert reopened.status_code == 409, reopened.text
    events = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert events.status_code == 200, events.text
    history = next(e for e in events.json() if e["id"] == original_id)
    assert history["status"] == "completed"
    assert history["notes"] is None
    rearmed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert rearmed.status_code == 200, rearmed.text
    assert rearmed.json()["reminders_event_id"] == spawned_id

    async with db.SessionLocal() as session:
        # Resolved history may share the link, but a second scheduled series may not.
        with pytest.raises(IntegrityError):
            session.add(
                CalendarEvent(
                    family_id=uuid.UUID(family),
                    member_id=uuid.UUID(member),
                    treatment_cycle_id=uuid.UUID(cycle_id),
                    event_type=EventType.treatment,
                    status=EventStatus.scheduled,
                    scheduled_for=datetime.date.today(),
                    title_ciphertext=b"",
                )
            )
            await session.flush()
        await session.rollback()

    if finish == "disarm":
        finished = await client.delete(f"{url}/reminders", headers=_auth(token))
        assert finished.status_code == 204, finished.text
    else:
        finished = await client.patch(url, json={"status": finish}, headers=_auth(token))
        assert finished.status_code == 200, finished.text
        assert finished.json()["reminders_event_id"] is None
    async with db.SessionLocal() as session:
        assert await session.get(CalendarEvent, uuid.UUID(spawned_id)) is None
        history = await session.get(CalendarEvent, uuid.UUID(original_id))
        assert history.treatment_cycle_id == uuid.UUID(cycle_id)
        assert history.status == EventStatus.completed
    listed = await client.get(f"/families/{family}/treatment-cycles", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["reminders_event_id"] is None
    deleted = await client.delete(url, headers=_auth(token))
    assert deleted.status_code == 204, deleted.text
    async with db.SessionLocal() as session:
        assert await session.get(CalendarEvent, uuid.UUID(original_id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["disarm", "paused", "completed", "stopped"])
async def test_spawned_treatment_keeps_one_live_reminder_and_linked_history(client, finish):
    await _assert_spawned_treatment_lifecycle(client, finish)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_spawned_treatment_keeps_one_live_reminder_on_postgres(pg_client):
    await _assert_spawned_treatment_lifecycle(pg_client, "disarm")


async def _resolved_treatment_with_notification(client, tick_reminders, label, last_occurrence):
    token, family, member = await _ctx(client, f"review-treatment-{label}@example.com")
    await _enable_treatments_for_family(family)
    created = await client.post(
        f"/families/{family}/treatment-cycles",
        json={
            "member_id": member,
            "started_on": _date(0),
            "cycle_length_days": 7,
            "cycles_planned": 1 if last_occurrence else 3,
            "regimen": "Synthetic regimen",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    cycle_url = f"/families/{family}/treatment-cycles/{created.json()['id']}"
    armed = await client.post(f"{cycle_url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    await tick_reminders()
    bell = await client.get(f"/families/{family}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    assert any(n["event_id"] == event_id for n in bell.json())
    resolved = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert (resolved.json()["id"] == event_id) == last_occurrence
    return token, family, cycle_url, event_id


async def _disable_treatment(client, token, cycle_url, action):
    if action == "disarm":
        response = await client.delete(f"{cycle_url}/reminders", headers=_auth(token))
        assert response.status_code == 204, response.text
    elif action == "sync_disarmed":
        import uuid

        import app.db as db
        from app.models.treatment import TreatmentCycle

        # Old disabled cycles may retain notifications but no scheduled occurrence.
        async with db.SessionLocal() as session:
            cycle = await session.get(TreatmentCycle, uuid.UUID(cycle_url.rsplit("/", 1)[1]))
            cycle.reminders_armed = False
            await session.commit()
        response = await client.patch(
            cycle_url, json={"cycle_length_days": 8}, headers=_auth(token)
        )
        assert response.status_code == 200, response.text
    else:
        response = await client.patch(cycle_url, json={"status": action}, headers=_auth(token))
        assert response.status_code == 200, response.text


async def _assert_disabled_treatment_history(client, tick_reminders, action, last_occurrence):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, Notification

    token, family, cycle_url, event_id = await _resolved_treatment_with_notification(
        client, tick_reminders, f"cleanup-{action}-{last_occurrence}", last_occurrence
    )
    await _disable_treatment(client, token, cycle_url, action)
    bell = await client.get(f"/families/{family}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    assert not any(n["event_id"] == event_id for n in bell.json())
    async with db.SessionLocal() as session:
        history = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert history.status.value == "completed"
        assert history.treatment_cycle_id == uuid.UUID(cycle_url.rsplit("/", 1)[1])
        # Reader suppression alone must not conceal a missing lifecycle cleanup.
        assert (
            await session.execute(
                select(Notification.id)
                .join(CalendarEvent, Notification.event_id == CalendarEvent.id)
                .where(
                    CalendarEvent.treatment_cycle_id == history.treatment_cycle_id,
                    Notification.kind == "reminder",
                )
            )
        ).all() == []
    before = await _event(client, token, family, event_id)
    reopened = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "scheduled", "scheduled_for": _date(0), "notes": "Must not be written"},
        headers=_auth(token),
    )
    assert reopened.status_code == 409, reopened.text
    assert await _event(client, token, family, event_id) == before
    await tick_reminders()
    bell = await client.get(f"/families/{family}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    assert not any(n["event_id"] == event_id for n in bell.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disarm", "paused", "stopped", "completed", "sync_disarmed"])
@pytest.mark.parametrize("last_occurrence", [False, True])
async def test_disabled_treatment_clears_historical_notifications(
    client, tick_reminders, action, last_occurrence
):
    await _assert_disabled_treatment_history(client, tick_reminders, action, last_occurrence)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disarm", "paused", "stopped", "completed"])
async def test_disabled_treatment_history_on_postgres(pg_client, tick_reminders, action):
    await _assert_disabled_treatment_history(pg_client, tick_reminders, action, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disarm", "paused", "stopped", "completed"])
async def test_reopening_disabled_treatment_history_is_rejected(client, tick_reminders, action):
    token, family, cycle_url, event_id = await _resolved_treatment_with_notification(
        client, tick_reminders, f"reopen-{action}", False
    )
    await _disable_treatment(client, token, cycle_url, action)
    before = await _event(client, token, family, event_id)
    response = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "scheduled", "scheduled_for": _date(0), "notes": "Must not be written"},
        headers=_auth(token),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "This treatment has no upcoming reminders. Check its status and reminder settings in Treatment cycles."
    )
    assert await _event(client, token, family, event_id) == before
    await tick_reminders()
    bell = await client.get(f"/families/{family}/notifications", headers=_auth(token))
    assert not any(n["event_id"] == event_id for n in bell.json())


@pytest.mark.asyncio
async def test_reopening_history_after_last_infusion_is_rejected(
    client, tick_reminders, monkeypatch
):
    token, family, _, event_id = await _resolved_treatment_with_notification(
        client, tick_reminders, "reopen-ended", True
    )
    tomorrow = datetime.date.today() + datetime.timedelta(days=1)
    monkeypatch.setattr("app.api.schedule._today", lambda: tomorrow)
    before = await _event(client, token, family, event_id)
    response = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "scheduled", "scheduled_for": tomorrow.isoformat()},
        headers=_auth(token),
    )
    assert response.status_code == 409, response.text
    assert await _event(client, token, family, event_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("expire", [False, True])
async def test_explicit_reopen_of_final_infusion_excludes_its_history(
    client, tick_reminders, monkeypatch, outcome, expire
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    import app.worker.main as worker
    from app.models.schedule import Notification
    from tests.test_treatment import _make

    token, family, member = await _ctx(client, f"reopen-final-{uuid.uuid4().hex}@example.com")
    await _enable_treatments_for_family(family)
    cycle = await _make(client, token, family, member, started_on=_date(0), cycles_planned=1)
    url = f"/families/{family}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    await tick_reminders()
    resolved = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        json=await resolve_body(event_id, outcome),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    if expire:
        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
        await worker.tick_reminders({})
    # Automatic arm still refuses a resolved final day; explicit correction may reopen it.
    auto = await client.post(f"{url}/reminders", headers=_auth(token))
    assert auto.status_code == 409, auto.text
    reopened = await client.patch(
        f"/families/{family}/events/{event_id}", json={"status": "scheduled"}, headers=_auth(token)
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["scheduled_for"] == _date(0)
    assert reopened.json()["recurrence_count"] == 1
    assert reopened.json()["recurrence_until"] == _date(0)
    await tick_reminders()
    await tick_reminders()
    async with db.SessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(Notification).where(Notification.event_id == uuid.UUID(event_id))
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1


@pytest.mark.pg
@pytest.mark.asyncio
async def test_explicit_final_infusion_reopen_on_postgres(pg_client, tick_reminders, monkeypatch):
    await test_explicit_reopen_of_final_infusion_excludes_its_history(
        pg_client, tick_reminders, monkeypatch, "cancelled", True
    )


@pytest.mark.asyncio
async def test_explicit_reopen_cannot_move_final_infusion_past_planned_end(client, tick_reminders):
    token, family, _, event_id = await _resolved_treatment_with_notification(
        client, tick_reminders, "reopen-moved-ended", True
    )
    before = await _event(client, token, family, event_id)
    response = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "scheduled", "scheduled_for": _date(1)},
        headers=_auth(token),
    )
    assert response.status_code == 409, response.text
    assert await _event(client, token, family, event_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["appointment", "treatment", "sleep"])
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("hour", [7, 9])
async def test_resolved_events_never_surface_reminders(
    client, tick_reminders, monkeypatch, event_type, outcome, hour
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, Notification

    token, family, member = await _ctx(
        client, f"resolved-bell-{event_type}-{outcome}-{hour}@example.com"
    )
    day = datetime.date.today()
    due_at = datetime.datetime.combine(day, datetime.time(8), tzinfo=datetime.UTC)
    now = datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: day)
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "event_type": event_type,
            "title": "Synthetic event",
            "scheduled_for": day.isoformat(),
            "scheduled_time": "08:00",
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.timezone = "UTC"
        await session.commit()
    await tick_reminders(now=now)
    url = f"/families/{family}/notifications"
    bell = await client.get(url, headers=_auth(token))
    assert any(n["event_id"] == str(event_id) for n in bell.json()) == (hour > 8)
    next_due = await client.get(f"{url}/next-due", headers=_auth(token))
    assert next_due.json()["next_due_at"] == (
        due_at.isoformat().replace("+00:00", "Z") if hour < 8 else None
    )
    resolved = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        json=await resolve_body(event_id, outcome),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == outcome
    bell = await client.get(url, headers=_auth(token))
    assert not any(n["event_id"] == str(event_id) for n in bell.json())
    next_due = await client.get(f"{url}/next-due", headers=_auth(token))
    assert next_due.json() == {"next_due_at": None}
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.reminder_generated = False
        await session.commit()
    await tick_reminders(now=now)
    async with db.SessionLocal() as session:
        notes = (
            (await session.execute(select(Notification).where(Notification.event_id == event_id)))
            .scalars()
            .all()
        )
        assert len(notes) == 1  # The existing historical row remains, but no new one is generated.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["title", "event_type", "scheduled_for", "reminder_days_before", "status"]
)
async def test_event_patch_rejects_required_null_without_writing(client, field):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    token, unit_id, self_id = await _ctx(client, f"null-{field}@example.com")
    created = await client.post(
        f"/families/{unit_id}/events",
        json={"member_id": self_id, "title": "Visit", "scheduled_for": _date(2)},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    before = created.json()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as request_client:
        patched = await request_client.patch(
            f"/families/{unit_id}/events/{before['id']}",
            json={field: None, "notes": "Must not be written"},
            headers=_auth(token),
        )
    assert patched.status_code == 422, patched.text
    assert any(error["loc"] == ["body", field] for error in patched.json()["detail"])
    listed = await client.get(f"/families/{unit_id}/events", headers=_auth(token))
    assert listed.json() == [before]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        "notes",
        "location",
        "scheduled_time",
        "recurrence_interval",
        "recurrence_unit",
        "recurrence_weekdays",
        "recurrence_until",
        "recurrence_count",
        "metric_type",
        "custom_metric",
        "questionnaire_key",
    ],
)
async def test_event_patch_still_clears_nullable_fields(client, field):
    token, unit_id, self_id = await _ctx(client, f"clear-{field}@example.com")
    created = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "title": "Log",
            "event_type": "assessment" if field == "questionnaire_key" else "measurement",
            "scheduled_for": _date(2),
            "scheduled_time": "08:00",
            "notes": "Note",
            "location": "Home",
            "recurrence_interval": 1,
            "recurrence_unit": "week",
            "recurrence_weekdays": "0,2,4",
            "recurrence_until": _date(60),
            "recurrence_count": 5,
            "metric_type": "other",
            "custom_metric": "hydration",
            "questionnaire_key": "phq9",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event = created.json()
    assert event[field] is not None
    patched = await client.patch(
        f"/families/{unit_id}/events/{event['id']}", json={field: None}, headers=_auth(token)
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()[field] is None
    listed = await client.get(f"/families/{unit_id}/events", headers=_auth(token))
    assert listed.json()[0][field] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["until", "count"])
async def test_ended_reminder_keeps_calendar_row_without_bell_or_next_due(
    client, tick_reminders, end
):
    token, unit_id, self_id = await _ctx(client, f"ended-{end}@example.com")
    body = {
        "member_id": self_id,
        "title": "Log weight",
        "event_type": "measurement",
        "metric_type": "weight",
        "scheduled_for": _date(-1),
        "recurrence_interval": 1,
        "recurrence_unit": "day",
        "reminder_days_before": 0,
    }
    body[f"recurrence_{end}"] = _date(-1) if end == "until" else 1
    created = await client.post(f"/families/{unit_id}/events", json=body, headers=_auth(token))
    assert created.status_code == 201, created.text
    await tick_reminders()
    await tick_reminders()
    events = await client.get(f"/families/{unit_id}/events", headers=_auth(token))
    assert events.json() == [created.json()]
    bell = await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
    assert all(n["event_id"] != created.json()["id"] for n in bell.json())
    next_due = await client.get(f"/families/{unit_id}/notifications/next-due", headers=_auth(token))
    assert next_due.json() == {"next_due_at": None}


@pytest.mark.asyncio
async def test_resolve_event_cancelled_and_missed(client):
    token, unit_id, self_id = await _ctx(client, "resolve@example.com")

    async def _make(title: str) -> str:
        r = await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "appointment",
                "title": title,
                "scheduled_for": _date(-2),  # in the past
            },
            headers=_auth(token),
        )
        return r.json()["id"]

    cancelled_id = await _make("GP visit")
    res = await client.post(
        f"/families/{unit_id}/events/{cancelled_id}/resolve",
        json=await resolve_body(cancelled_id, "cancelled"),
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "cancelled"
    assert res.json()["completed_on"] is None  # not attended

    missed_id = await _make("Blood test")
    res = await client.post(
        f"/families/{unit_id}/events/{missed_id}/resolve",
        json=await resolve_body(missed_id, "missed"),
        headers=_auth(token),
    )
    assert res.status_code == 200 and res.json()["status"] == "missed"

    # Can't resolve back to scheduled.
    bad = await client.post(
        f"/families/{unit_id}/events/{missed_id}/resolve",
        json=await resolve_body(missed_id, "scheduled"),
        headers=_auth(token),
    )
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_recurrence_specific_weekdays(client):
    token, unit_id, self_id = await _ctx(client, "weekdays@example.com")
    # Monday 2024-01-01; repeat weekly on Mon/Wed/Fri (0,2,4).
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "medication",
                "title": "Dialysis",
                "scheduled_for": "2024-01-01",  # Monday
                "recurrence_interval": 1,
                "recurrence_unit": "week",
                "recurrence_weekdays": "0,2,4",
            },
            headers=_auth(token),
        )
    ).json()
    res = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"]),
        headers=_auth(token),
    )
    # Next selected weekday after Monday is Wednesday (2024-01-03).
    assert res.json()["scheduled_for"] == "2024-01-03"


@pytest.mark.asyncio
async def test_recurrence_until_ends_series(client):
    token, unit_id, self_id = await _ctx(client, "until@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "medication",
                "title": "Antibiotics",
                "scheduled_for": _date(-1),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
                "recurrence_until": _date(-1),  # nothing after today-1
            },
            headers=_auth(token),
        )
    ).json()
    res = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"]),
        headers=_auth(token),
    )
    # Next day would be past 'until' → no new occurrence; the same event returns done.
    assert res.json()["id"] == created["id"]
    assert res.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_recurrence_count_ends_series(client):
    token, unit_id, self_id = await _ctx(client, "count@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "medication",
                "title": "Two doses",
                "scheduled_for": _date(-1),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
                "recurrence_count": 2,  # this one + one more
            },
            headers=_auth(token),
        )
    ).json()
    # First completion spawns the 2nd (count now 1).
    second = (
        await client.post(
            f"/families/{unit_id}/events/{created['id']}/resolve",
            json=await resolve_body(created["id"]),
            headers=_auth(token),
        )
    ).json()
    assert second["id"] != created["id"]
    assert second["recurrence_count"] == 1
    # Completing the last one does not spawn another.
    last = (
        await client.post(
            f"/families/{unit_id}/events/{second['id']}/resolve",
            json=await resolve_body(second["id"]),
            headers=_auth(token),
        )
    ).json()
    assert last["id"] == second["id"] and last["status"] == "completed"


@pytest.mark.asyncio
async def test_recurring_event_rolls_forward_when_missed(client):
    token, unit_id, self_id = await _ctx(client, "recmiss@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "medication",
                "title": "Weekly injection",
                "scheduled_for": _date(-1),
                "recurrence_interval": 1,
                "recurrence_unit": "week",
            },
            headers=_auth(token),
        )
    ).json()
    res = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"], "missed"),
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    nxt = res.json()
    # Missing an occurrence still rolls the series forward to next week.
    assert nxt["id"] != created["id"]
    assert nxt["status"] == "scheduled"
    this = datetime.date.fromisoformat(created["scheduled_for"])
    assert datetime.date.fromisoformat(nxt["scheduled_for"]) == this + datetime.timedelta(days=7)


@pytest.mark.asyncio
async def test_a_repeated_completion_keeps_the_attended_date(client):
    """A row still on screen the next day sends "Mark done" again, without the first key."""
    import uuid

    from app import db
    from app.models import CalendarEvent

    token, unit_id, self_id = await _ctx(client, "attended@example.com")
    created = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "appointment",
            "title": "GP visit",
            "scheduled_for": _date(-2),
        },
        headers=_auth(token),
    )
    event_id = created.json()["id"]
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    first = await client.post(url, json=await resolve_body(event_id), headers=_auth(token))
    assert first.json()["completed_on"] == _date(0)

    attended = datetime.date.fromisoformat(_date(-1))
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        event.completed_on = attended
        await session.commit()
    again = await client.post(url, json=await resolve_body(event_id), headers=_auth(token))
    assert again.status_code == 200, again.text
    assert again.json()["completed_on"] == attended.isoformat()

    # A changed outcome still changes the date.
    missed = await client.post(
        url, json=await resolve_body(event_id, "missed"), headers=_auth(token)
    )
    assert missed.json()["completed_on"] is None


@pytest.mark.asyncio
async def test_recurring_event_spawns_next_on_complete(client):
    token, unit_id, self_id = await _ctx(client, "rec@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "screening",
                "title": "Annual eye test",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "year",
            },
            headers=_auth(token),
        )
    ).json()

    done = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"]),
        headers=_auth(token),
    )
    assert done.status_code == 200
    nxt = done.json()
    # A fresh occurrence one year later, scheduled again.
    assert nxt["id"] != created["id"]
    assert nxt["status"] == "scheduled"
    assert nxt["title"] == "Annual eye test"  # re-encrypted under the new row
    this_year = datetime.date.fromisoformat(created["scheduled_for"])
    assert datetime.date.fromisoformat(nxt["scheduled_for"]).year == this_year.year + 1


@pytest.mark.asyncio
async def test_resolving_recurring_event_twice_spawns_only_one_next(client):
    """A double-tap / re-resolve of a recurring event must NOT fork the series into two
    parallel next occurrences (the spawn happens only on the FIRST resolution)."""
    token, unit_id, self_id = await _ctx(client, "dbl@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "screening",
                "title": "Annual eye test",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "year",
            },
            headers=_auth(token),
        )
    ).json()

    first = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"]),
        headers=_auth(token),
    )
    assert first.status_code == 200

    async def _count() -> int:
        rows = (await client.get(f"/families/{unit_id}/events", headers=_auth(token))).json()
        return len(rows)

    after_first = await _count()  # original (completed) + one spawned next
    # Re-resolve the SAME original event with a different outcome — status may update, but no
    # SECOND next occurrence may be spawned.
    again = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"], "missed"),
        headers=_auth(token),
    )
    assert again.status_code == 200
    assert await _count() == after_first  # no extra occurrence


@pytest.mark.asyncio
async def test_reminder_generated_when_within_window(client, tick_reminders):
    token, unit_id, self_id = await _ctx(client, "rem@example.com")
    # Due in 3 days with a 7-day reminder window -> a reminder should generate now.
    await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "vaccination",
            "title": "MMR booster",
            "scheduled_for": _date(3),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert len(notifs) == 1
    assert notifs[0]["title"] == "MMR booster"
    assert notifs[0]["read"] is False

    # Mark read.
    read = await client.post(
        f"/families/{unit_id}/notifications/{notifs[0]['id']}/read", headers=_auth(token)
    )
    assert read.status_code == 204
    after = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert after[0]["read"] is True
    assert len(after) == 1  # idempotent — not regenerated


@pytest.mark.asyncio
async def test_snooze_hides_reminder_until_later(client, tick_reminders):
    token, unit_id, self_id = await _ctx(client, "snooze@example.com")
    await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "vaccination",
            "title": "Flu shot",
            "scheduled_for": _date(2),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    nid = notifs[0]["id"]

    # Snooze for 1 hour → it disappears from the bell.
    snz = await client.post(
        f"/families/{unit_id}/notifications/{nid}/snooze?minutes=60", headers=_auth(token)
    )
    assert snz.status_code == 204
    hidden = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert all(n["id"] != nid for n in hidden)


@pytest.mark.asyncio
async def test_far_future_event_has_no_reminder_yet(client):
    token, unit_id, self_id = await _ctx(client, "future@example.com")
    await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "review",
            "title": "5-year review",
            "scheduled_for": _date(400),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert notifs == []


@pytest.mark.asyncio
async def test_reschedule_rearms_reminder(client, tick_reminders):
    token, unit_id, self_id = await _ctx(client, "resc@example.com")
    ev = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "test",
                "title": "Blood test",
                "scheduled_for": _date(2),
                "reminder_days_before": 7,
            },
            headers=_auth(token),
        )
    ).json()
    # Generate the reminder (worker tick, run explicitly in tests).
    await tick_reminders()
    assert (
        len((await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json())
        == 1
    )
    # Reschedule far out -> reminder re-arms (no new reminder yet).
    patched = await client.patch(
        f"/families/{unit_id}/events/{ev['id']}",
        json={"scheduled_for": _date(300), "title": "Blood test (rescheduled)"},
        headers=_auth(token),
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Blood test (rescheduled)"


@pytest.mark.asyncio
async def test_deceased_member_reminders_silenced(client, tick_reminders):
    """Privacy of grief: no reminder notifications for a deceased member, and marking
    someone deceased cancels their recurring self-log reminders (so calendars stop
    projecting future nudges)."""
    token, unit_id, _self_id = await _ctx(client, "legacy@example.com")
    r = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Grandpa", "birth_year": 1941},
        headers=_auth(token),
    )
    grandpa = r.json()["id"]

    # A one-off appointment inside its reminder window + a recurring measurement nudge.
    await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": grandpa,
            "event_type": "appointment",
            "title": "Cardiology review",
            "scheduled_for": _date(3),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    r = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": grandpa,
            "event_type": "measurement",
            "title": "Blood pressure",
            "metric_type": "blood_pressure",
            "scheduled_for": _date(1),
            "reminder_days_before": 0,
            "recurrence_interval": 1,
            "recurrence_unit": "day",
        },
        headers=_auth(token),
    )
    recurring_id = r.json()["id"]

    # Mark deceased BEFORE any reminder generates.
    patched = await client.patch(
        f"/families/{unit_id}/members/{grandpa}",
        json={"is_deceased": True, "deceased_on": "2025-11-02"},
        headers=_auth(token),
    )
    assert patched.status_code == 200

    # The recurring self-log reminder is cancelled by the transition…
    events = (await client.get(f"/families/{unit_id}/events", headers=_auth(token))).json()
    recurring = next(e for e in events if e["id"] == recurring_id)
    assert recurring["status"] == "cancelled"

    # …and generation skips the deceased member entirely (the appointment reminder
    # would otherwise be inside its window).
    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert notifs == []


@pytest.mark.asyncio
async def test_teen_handover_nudge(client, tick_reminders):
    """A managed person who has just reached the account age triggers exactly ONE
    teen_handover nudge; 16–17-year-olds (whose handover every path refuses), younger
    children and older adults don't."""
    import datetime as _dt

    token, unit_id, _self_id = await _ctx(client, "handover@example.com")
    today = _dt.datetime.now(_dt.UTC).date()

    async def add(name: str, **fields):
        r = await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": name, **fields},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    # Born Jan 1, 19 years back: 18 or 19 (inside the window) whatever today is, judged on
    # yesterday as the nudge is, and Jan 1 keeps Feb 29 out of the arithmetic.
    adult = await add("Sam", birth_date=_dt.date(today.year - 19, 1, 1).isoformat())
    await add("Nia", birth_year=today.year - 16)  # old window — no nudge any more
    await add("Kit", birth_date=(today - _dt.timedelta(days=17 * 365)).isoformat())
    await add("Ivy", birth_year=today.year - 7)  # too young
    await add("Arthur", birth_year=today.year - 77)  # adult long since — no nudge

    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    nudges = [n for n in notifs if n["kind"] == "teen_handover"]
    assert [n["member_id"] for n in nudges] == [adult]

    # Idempotent: another tick doesn't duplicate — even after the first is read.
    await client.post(
        f"/families/{unit_id}/notifications/{nudges[0]['id']}/read", headers=_auth(token)
    )
    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert len([n for n in notifs if n["kind"] == "teen_handover"]) == 1


@pytest.mark.asyncio
async def test_teen_handover_nudge_sent_before_adulthood_is_stale(client, tick_reminders):
    """A nudge from the old 16–17 window offered a handover that is now refused: it is
    deleted (not left unread forever for the digest to count), and it doesn't stop the real
    nudge at 18."""
    import datetime as _dt
    import uuid as _uuid

    import app.db as _db
    from app.models.schedule import Notification

    token, unit_id, _self_id = await _ctx(client, "stale-handover@example.com")
    today = _dt.datetime.now(_dt.UTC).date()

    async def add(name: str, born: _dt.date) -> str:
        r = await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": name, "birth_date": born.isoformat()},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    minor_born = _dt.date(today.year - 17, 1, 1)
    adult_born = _dt.date(today.year - 19, 1, 1)
    minor = await add("Kit", minor_born)
    adult = await add("Sam", adult_born)
    async with _db.SessionLocal() as session:
        # Each row dated mid-way through the person's 16th year — the old window.
        for mid, born in ((minor, minor_born), (adult, adult_born)):
            session.add(
                Notification(
                    family_id=_uuid.UUID(unit_id),
                    kind="teen_handover",
                    member_id=_uuid.UUID(mid),
                    due_on=_dt.date(born.year + 16, 6, 1),
                )
            )
        await session.commit()

    await tick_reminders()
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    nudges = [n for n in notifs if n["kind"] == "teen_handover"]
    assert [n["member_id"] for n in nudges] == [adult]
    assert nudges[0]["due_on"] == today.isoformat()
    async with _db.SessionLocal() as session:
        from sqlalchemy import select

        rows = (
            await session.execute(
                select(Notification.member_id, Notification.due_on).where(
                    Notification.kind == "teen_handover"
                )
            )
        ).all()
    assert rows == [(_uuid.UUID(adult), today)]


@pytest.mark.asyncio
async def test_teen_handover_nudge_waits_until_they_are_of_age_everywhere(client, tick_reminders):
    """The nudge is generated on a UTC date, but the invite it prompts judges the birthday on
    the inviter's own day: on the 18th birthday (UTC) an inviter in Los Angeles is still on
    the day before. So it fires the day after, when every timezone agrees."""
    import datetime as _dt
    import uuid as _uuid

    from sqlalchemy import select

    import app.db as _db
    from app.models.schedule import Notification

    token, unit_id, _self_id = await _ctx(client, "of-age@example.com")
    r = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Robin", "birth_date": "2008-10-04"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    async def nudged() -> list[_dt.date]:
        async with _db.SessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(Notification.due_on).where(
                            Notification.family_id == _uuid.UUID(unit_id),
                            Notification.kind == "teen_handover",
                        )
                    )
                ).scalars()
            )

    await tick_reminders(_dt.datetime(2026, 10, 4, 5, 10, tzinfo=_dt.UTC))
    assert await nudged() == []
    await tick_reminders(_dt.datetime(2026, 10, 5, 5, 10, tzinfo=_dt.UTC))
    assert await nudged() == [_dt.date(2026, 10, 5)]


@pytest.mark.asyncio
async def test_custom_metric_reminder_not_satisfied_by_other_custom(client, tick_reminders):
    """A reminder that names a custom series is satisfied ONLY by that series —
    logging water must not clear an INR reminder (ledgered custom-metric bug)."""
    token, unit_id, self_id = await _ctx(client, "quench@example.com")
    r = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "measurement",
            "title": "Check INR",
            "metric_type": "other",
            "custom_metric": "inr",
            "scheduled_for": _date(0),
            "reminder_days_before": 0,
            "recurrence_interval": 1,
            "recurrence_unit": "day",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    await tick_reminders()

    async def reminder_titles():
        notifs = (
            await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
        ).json()
        return [n["title"] for n in notifs if n["kind"] == "reminder"]

    assert "Check INR" in await reminder_titles()

    # Logging a DIFFERENT custom series (water) must not satisfy it…
    await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "hydration",
            "unit": "ml",
            "value": 250,
        },
        headers=_auth(token),
    )
    assert "Check INR" in await reminder_titles()

    # …while logging the named series does.
    await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "inr",
            "value": 2.4,
        },
        headers=_auth(token),
    )
    assert "Check INR" not in await reminder_titles()


@pytest.mark.asyncio
async def test_event_custom_metric_patchable(client):
    """custom_metric can be set/renamed/cleared via PATCH, and clears automatically
    when the metric moves off 'other' (stale names must not mis-key satisfaction)."""
    token, unit_id, self_id = await _ctx(client, "patchcm@example.com")
    r = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "measurement",
            "title": "Track it",
            "metric_type": "other",
            "custom_metric": "hydration",
            "scheduled_for": _date(0),
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    ev = r.json()
    assert ev["custom_metric"] == "hydration"

    r = await client.patch(
        f"/families/{unit_id}/events/{ev['id']}",
        json={"custom_metric": "inr"},
        headers=_auth(token),
    )
    assert r.json()["custom_metric"] == "inr"

    r = await client.patch(
        f"/families/{unit_id}/events/{ev['id']}",
        json={"metric_type": "weight"},
        headers=_auth(token),
    )
    assert r.json()["custom_metric"] is None


# --- Idempotency-Key on event creates and resolves ---
#
# A create or a resolve can commit and still lose its response (a read timeout, a TLS drop, a
# client deadline shorter than the server's work), and the client retries. Without a key the
# retry of a create is a second event. The retry of a LIVING reminder's resolve is worse: the
# first attempt already rolled the row forward, so the retry resolves the NEXT occurrence — a
# supplement intake dated tomorrow (which silences tomorrow's reminder) and a roll to the day
# after.


def _idem(token: str, key: str) -> dict[str, str]:
    return {**_auth(token), "Idempotency-Key": key}


async def _event(client, token: str, unit_id: str, event_id: str) -> dict:
    events = (
        await client.get(
            f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
        )
    ).json()
    return next(e for e in events if e["id"] == event_id)


async def _supplement_reminder(
    client, token: str, unit_id: str, member_id: str, name: str = "Levothyroxine"
) -> tuple[str, str]:
    """A daily medication with one reminder: (supplement id, its living reminder's event id).
    Pass a distinct `name` for a second one: the duplicate review refuses a second
    active regimen item with the same name."""
    r = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": member_id,
            "name": name,
            "kind": "medication",
            "frequency": "daily",
            "reminder_times": ["08:00"],
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["reminder_event_id"], r.text
    return r.json()["id"], r.json()["reminder_event_id"]


async def _intake_days(client, token: str, unit_id: str, supplement_id: str) -> list[str]:
    r = await client.get(
        f"/families/{unit_id}/supplement-intakes",
        params={"supplement_id": supplement_id},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    return sorted(i["taken_on"] for i in r.json())


@pytest.mark.asyncio
async def test_resolving_a_living_supplement_reminder_twice_logs_one_intake_on_the_original_day(
    client,
):
    token, unit_id, self_id = await _ctx(client, "living-resolve@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = datetime.date.fromisoformat(
        (await _event(client, token, unit_id, event_id))["scheduled_for"]
    )
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    headers = _idem(token, "living-resolve-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    # The response to that first attempt is lost; the client sends the same request again.
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()

    assert await _intake_days(client, token, unit_id, supplement_id) == [day.isoformat()]
    rolled = (await _event(client, token, unit_id, event_id))["scheduled_for"]
    assert rolled == (day + datetime.timedelta(days=1)).isoformat()  # one roll-forward, not two


@pytest.mark.asyncio
@pytest.mark.parametrize("expire_replay", [False, True])
async def test_living_replay_refreshes_the_post_roll_occurrence(client, monkeypatch, expire_replay):
    """A pre-reservation identity-map row must not answer with the pre-roll date,
    whether reserve expires it (the expire_all path) or leaves it loaded."""
    from sqlalchemy.orm.attributes import set_committed_value

    import app.api.schedule as schedule_api
    from app.services.idempotency import Replayed

    token, unit_id, self_id = await _ctx(client, f"living-stale-{expire_replay}@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = datetime.date.fromisoformat(
        (await _event(client, token, unit_id, event_id))["scheduled_for"]
    )
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    headers = _idem(token, "living-stale-replay-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    next_day = (day + datetime.timedelta(days=1)).isoformat()
    assert first.json()["scheduled_for"] == next_day
    get_event = schedule_api._get_event
    reserve = schedule_api.reserve
    reads = 0

    async def stale_initial_read(session, fid, eid):
        nonlocal reads
        event = await get_event(session, fid, eid)
        reads += 1
        if reads == 1:
            set_committed_value(event, "scheduled_for", day)
        return event

    async def expire_on_replay(session, *args, **kwargs):
        result = await reserve(session, *args, **kwargs)
        if expire_replay and isinstance(result, Replayed):
            session.expire_all()
        return result

    monkeypatch.setattr(schedule_api, "_get_event", stale_initial_read)
    monkeypatch.setattr(schedule_api, "reserve", expire_on_replay)
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert retry.json()["scheduled_for"] == next_day
    assert await _intake_days(client, token, unit_id, supplement_id) == [day.isoformat()]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["create", "series"])
async def test_calendar_replays_survive_expired_pre_reservation_objects(
    client, monkeypatch, operation
):
    import app.api.schedule as schedule_api
    from app.services.idempotency import Replayed

    token, unit_id, self_id = await _ctx(client, f"expired-{operation}@example.com")
    if operation == "series":
        event_id = await _one_off_series(client, token, unit_id, self_id)
        url = f"/families/{unit_id}/events/{event_id}/resolve"
        body = await resolve_body(event_id)
    else:
        url = f"/families/{unit_id}/events"
        body = {"member_id": self_id, "title": "Visit", "scheduled_for": _date(1)}
    headers = _idem(token, f"expired-{operation}-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == (200 if operation == "series" else 201), first.text
    reserve = schedule_api.reserve

    async def expire_on_replay(session, *args, **kwargs):
        result = await reserve(session, *args, **kwargs)
        if isinstance(result, Replayed):
            session.expire_all()
        return result

    monkeypatch.setattr(schedule_api, "reserve", expire_on_replay)
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == first.status_code, retry.text
    assert retry.json() == first.json()


@pytest.mark.asyncio
async def test_a_living_measurement_reminder_retry_rolls_forward_once(client):
    token, unit_id, self_id = await _ctx(client, "living-measure@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "measurement",
                "metric_type": "weight",
                "title": "Weigh in",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
                "reminder_days_before": 0,
            },
            headers=_auth(token),
        )
    ).json()
    url = f"/families/{unit_id}/events/{created['id']}/resolve"
    headers = _idem(token, "living-measure-resolve-0001")

    body = await resolve_body(created["id"], "missed")
    first = await client.post(url, json=body, headers=headers)
    retry = await client.post(url, json=body, headers=headers)
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert retry.json() == first.json()
    assert (await _event(client, token, unit_id, created["id"]))["scheduled_for"] == _date(1)


@pytest.mark.asyncio
async def test_a_resolve_key_reused_on_another_living_reminder_is_refused(client):
    """The resolve receipt names the event it answered for; the key is not bound to the path.
    A client that reuses one key on a second reminder must be refused, not answered with the
    first reminder's row while the second reminder's dose goes unlogged."""
    token, unit_id, self_id = await _ctx(client, "living-key-reuse@example.com")
    supp_a, event_a = await _supplement_reminder(client, token, unit_id, self_id)
    supp_b, event_b = await _supplement_reminder(client, token, unit_id, self_id, "Metformin")
    headers = _idem(token, "living-key-reuse-0001")

    first = await client.post(
        f"/families/{unit_id}/events/{event_a}/resolve",
        json=await resolve_body(event_a),
        headers=headers,
    )
    assert first.status_code == 200, first.text
    reused = await client.post(
        f"/families/{unit_id}/events/{event_b}/resolve",
        json=await resolve_body(event_b),
        headers=headers,
    )
    assert reused.status_code == 409, reused.text

    assert len(await _intake_days(client, token, unit_id, supp_a)) == 1
    assert await _intake_days(client, token, unit_id, supp_b) == []


async def _move(client, token: str, unit_id: str, event_id: str, day: str, **extra) -> None:
    r = await client.patch(
        f"/families/{unit_id}/events/{event_id}",
        json={"scheduled_for": day, **extra},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_repeating_taken_without_a_key_logs_one_dose_and_keeps_the_next_reminder(
    client, tick_reminders
):
    """The first answer was lost and the client kept no key. The request names the day it
    answered for, so the repeat neither logs tomorrow's dose nor silences tomorrow."""
    token, unit_id, self_id = await _ctx(client, "keyless-repeat@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = (await _event(client, token, unit_id, event_id))["scheduled_for"]
    next_day = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)

    first = await client.post(url, json=body, headers=_auth(token))
    assert first.status_code == 200, first.text
    await tick_reminders(
        now=datetime.datetime.combine(
            datetime.date.fromisoformat(next_day), datetime.time(9), tzinfo=datetime.UTC
        )
    )

    async def bell() -> list[tuple[str, str]]:
        r = await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))
        return [(n["id"], n["due_on"]) for n in r.json() if n["event_id"] == event_id]

    next_notice = await bell()
    for status in ("completed", "missed", "cancelled"):
        again = await client.post(url, json={**body, "status": status}, headers=_auth(token))
        assert again.status_code == 200, again.text
        assert again.json()["scheduled_for"] == next_day
        assert again.json()["status"] == "scheduled"
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]
    assert await bell() == next_notice


@pytest.mark.asyncio
async def test_a_late_taken_logs_the_day_it_was_for_once(client):
    """The worker rolled an unanswered reminder on, or the person said "missed" first."""
    token, unit_id, self_id = await _ctx(client, "late-taken@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id, "missed")
    day = body["scheduled_for"]
    missed = await client.post(url, json=body, headers=_auth(token))
    assert missed.status_code == 200, missed.text
    assert await _intake_days(client, token, unit_id, supplement_id) == []

    for _ in range(2):
        late = await client.post(url, json={**body, "status": "completed"}, headers=_auth(token))
        assert late.status_code == 200, late.text
        assert late.json() == missed.json()
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [False, True])
async def test_a_late_taken_adds_nothing_to_a_day_logged_elsewhere(client, final):
    """The dose was logged from the medication itself, so the reminder holds no record of it."""
    token, unit_id, self_id = await _ctx(client, f"logged-elsewhere-{final}@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    body = await resolve_body(event_id)
    day = body["scheduled_for"]
    if final:
        await _move(client, token, unit_id, event_id, day, recurrence_count=1)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    missed = await client.post(url, json={**body, "status": "missed"}, headers=_auth(token))
    assert missed.status_code == 200, missed.text
    logged = await client.post(
        f"/families/{unit_id}/supplements/{supplement_id}/log",
        json={"taken_on": day},
        headers=_auth(token),
    )
    assert logged.status_code == 201, logged.text

    late = await client.post(url, json=body, headers=_auth(token))
    assert late.status_code == 200, late.text
    assert late.json()["status"] == ("completed" if final else "scheduled")
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]


@pytest.mark.asyncio
async def test_a_final_reminder_marked_missed_can_still_be_taken_once(client):
    token, unit_id, self_id = await _ctx(client, "final-late@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    body = await resolve_body(event_id)
    await _move(client, token, unit_id, event_id, body["scheduled_for"], recurrence_count=1)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    missed = await client.post(url, json={**body, "status": "missed"}, headers=_auth(token))
    assert missed.json()["status"] == "missed"
    for _ in range(2):
        taken = await client.post(url, json=body, headers=_auth(token))
        assert taken.status_code == 200, taken.text
        assert taken.json()["status"] == "completed"
    assert await _intake_days(client, token, unit_id, supplement_id) == [body["scheduled_for"]]


@pytest.mark.asyncio
async def test_a_reminder_moved_back_to_a_logged_day_logs_a_new_dose(client):
    """Moving the reminder back is a deliberate edit, so its next "taken" is a second dose;
    the first stays in the history."""
    from sqlalchemy import select

    import app.db as _db
    from app.models.supplement import SupplementIntake

    token, unit_id, self_id = await _ctx(client, "moved-back@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    body = await resolve_body(event_id)
    day = body["scheduled_for"]
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    assert (await client.post(url, json=body, headers=_auth(token))).status_code == 200
    await _move(client, token, unit_id, event_id, day)

    again = await client.post(url, json=body, headers=_auth(token))
    assert again.status_code == 200, again.text
    assert await _intake_days(client, token, unit_id, supplement_id) == [day, day]
    async with _db.SessionLocal() as session:
        origins = (await session.scalars(select(SupplementIntake.reminder_on))).all()
    assert sorted(origins, key=str) == [datetime.date.fromisoformat(day), None]


@pytest.mark.asyncio
async def test_two_reminders_on_one_day_each_log_their_own_dose(client):
    token, unit_id, self_id = await _ctx(client, "two-slots@example.com")
    r = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "name": "Metformin",
            "kind": "medication",
            "frequency": "twice_daily",
            "reminder_times": ["08:00", "20:00"],
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    listed = await client.get(
        f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
    )
    events = [e for e in listed.json() if e["supplement_id"] == r.json()["id"]]
    assert len(events) == 2
    for event in events:
        for _ in range(2):
            done = await client.post(
                f"/families/{unit_id}/events/{event['id']}/resolve",
                json={"status": "completed", "scheduled_for": event["scheduled_for"]},
                headers=_auth(token),
            )
            assert done.status_code == 200, done.text
    assert await _intake_days(client, token, unit_id, r.json()["id"]) == [
        e["scheduled_for"] for e in events
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offset", "age_days", "accepted"),
    [(1, 90, False), (-30, 90, True), (-31, 90, False), (-5, 4, True), (-6, 4, False)],
)
async def test_a_reminder_only_answers_for_a_recent_past_day(client, offset, age_days, accepted):
    """A day the reminder has not reached, or one long past, is refused before anything is
    stored, so the same key still works once the client has the right day."""
    import uuid

    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, unit_id, self_id = await _ctx(client, f"day-bound-{offset}-{age_days}@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    await _move(client, token, unit_id, event_id, _date(0))
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        event.created_at -= datetime.timedelta(days=age_days)
        await session.commit()
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    headers = _idem(token, "day-bound-key-0001")
    r = await client.post(
        url, json={"status": "completed", "scheduled_for": _date(offset)}, headers=headers
    )
    assert r.status_code == (200 if accepted else 409), r.text
    assert await _intake_days(client, token, unit_id, supplement_id) == (
        [_date(offset)] if accepted else []
    )
    assert (await _event(client, token, unit_id, event_id))["scheduled_for"] == _date(0)
    if not accepted:
        ok = await client.post(url, json=await resolve_body(event_id), headers=headers)
        assert ok.status_code == 200, ok.text
        assert await _intake_days(client, token, unit_id, supplement_id) == [_date(0)]


@pytest.mark.parametrize(
    ("unit", "interval", "weekdays", "current", "asked", "expected"),
    [
        ("day", 1, None, "2026-12-21", "2026-12-02", True),
        ("day", 3, None, "2026-12-21", "2026-12-15", True),
        ("day", 3, None, "2026-12-21", "2026-12-16", False),
        ("week", 1, None, "2026-12-21", "2026-12-14", True),
        ("week", 1, None, "2026-12-21", "2026-12-16", False),
        ("week", 1, "0,3", "2026-12-21", "2026-12-17", True),
        ("week", 1, "0,3", "2026-12-21", "2026-12-16", False),
        ("week", 2, "0,3", "2026-12-21", "2026-12-10", True),
        ("week", 2, "0,3", "2026-12-21", "2026-12-17", False),
        ("day", 1, None, "9999-12-01", "2026-12-16", True),
        ("month", 1, None, "9999-12-16", "2026-12-16", False),  # beyond the bounded walk
        ("year", 1, None, "2027-01-05", "2026-01-05", True),
        ("month", 1, None, "2026-02-28", "2026-01-31", True),
        ("month", 1, None, "2026-02-28", "2026-02-10", False),
    ],
)
def test_only_the_dates_a_reminder_fell_on_count_as_earlier_ones(
    unit, interval, weekdays, current, asked, expected
):
    from app.models.schedule import CalendarEvent, RecurrenceUnit
    from app.services.schedule import recurs_from

    event = CalendarEvent(
        scheduled_for=datetime.date.fromisoformat(current),
        recurrence_unit=RecurrenceUnit(unit),
        recurrence_interval=interval,
        recurrence_weekdays=weekdays,
        recurrence_count=1,
    )
    assert recurs_from(event, datetime.date.fromisoformat(asked)) is expected


@pytest.mark.asyncio
async def test_a_day_skipped_by_moving_the_reminder_ahead_logs_nothing(client):
    token, unit_id, self_id = await _ctx(client, "moved-ahead@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    await _move(client, token, unit_id, event_id, _date(14))
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    r = await client.post(
        url, json={"status": "completed", "scheduled_for": _date(3)}, headers=_auth(token)
    )
    assert r.status_code == 409, r.text
    assert await _intake_days(client, token, unit_id, supplement_id) == []


@pytest.mark.asyncio
async def test_a_repeat_for_a_hand_moved_day_answers_again(client):
    """The person moved one occurrence off its weekday and took the dose, but the answer was
    lost. The recurrence does not explain that day; the logged dose does."""
    token, unit_id, self_id = await _ctx(client, "hand-moved@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    today = datetime.date.fromisoformat(_date(0))
    await _move(
        client,
        token,
        unit_id,
        event_id,
        _date(0),
        recurrence_unit="week",
        recurrence_interval=1,
        recurrence_weekdays=str((today.weekday() + 2) % 7),
    )
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = {"status": "completed", "scheduled_for": _date(0)}
    first = await client.post(url, json=body, headers=_auth(token))
    assert first.status_code == 200, first.text
    again = await client.post(url, json=body, headers=_auth(token))
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert await _intake_days(client, token, unit_id, supplement_id) == [_date(0)]


@pytest.mark.asyncio
async def test_a_day_the_reminder_never_fell_on_logs_nothing(client):
    token, unit_id, self_id = await _ctx(client, "never-due@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    await _move(
        client, token, unit_id, event_id, _date(0), recurrence_unit="week", recurrence_interval=1
    )
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    r = await client.post(
        url, json={"status": "completed", "scheduled_for": _date(-3)}, headers=_auth(token)
    )
    assert r.status_code == 409, r.text
    assert await _intake_days(client, token, unit_id, supplement_id) == []


@pytest.mark.asyncio
async def test_an_appointment_moved_since_it_was_read_is_not_resolved(client):
    token, unit_id, self_id = await _ctx(client, "moved-visit@example.com")
    event_id = await _one_off_series(client, token, unit_id, self_id)
    body = await resolve_body(event_id)
    await _move(client, token, unit_id, event_id, _date(3))
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    refused = await client.post(url, json=body, headers=_auth(token))
    # The answer every client recognises (web, Android and iOS read the same file).
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "event_moved_v1.json").read_text("utf-8")
    )
    assert (refused.status_code, refused.json()["detail"]) == (fixture["status"], fixture["detail"])
    listed = await client.get(
        f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
    )
    assert [(e["id"], e["status"]) for e in listed.json()] == [(event_id, "scheduled")]


@pytest.mark.asyncio
async def test_a_keyed_replay_answers_even_after_the_event_moved(client):
    token, unit_id, self_id = await _ctx(client, "replay-moved@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    body = await resolve_body(event_id)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    headers = _idem(token, "replay-moved-0001")
    assert (await client.post(url, json=body, headers=headers)).status_code == 200
    earlier = datetime.date.fromisoformat(body["scheduled_for"]) - datetime.timedelta(days=2)
    await _move(client, token, unit_id, event_id, earlier.isoformat())
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["scheduled_for"] == earlier.isoformat()
    assert await _intake_days(client, token, unit_id, supplement_id) == [body["scheduled_for"]]


@pytest.mark.asyncio
async def test_a_resolve_must_name_its_day(client):
    token, unit_id, self_id = await _ctx(client, "no-day@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    url = f"/families/{unit_id}/events/{event_id}"
    r = await client.post(f"{url}/resolve", json={"status": "completed"}, headers=_auth(token))
    assert r.status_code == 422, r.text
    gone = await client.post(f"{url}/complete", headers=_auth(token))
    assert gone.status_code in (404, 405)
    assert await _intake_days(client, token, unit_id, supplement_id) == []


async def _one_off_series(client, token: str, unit_id: str, member_id: str) -> str:
    resp = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": member_id,
            "event_type": "appointment",
            "title": "Weekly physio",
            "scheduled_for": _date(0),
            "recurrence_interval": 1,
            "recurrence_unit": "week",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_a_one_off_series_retry_that_read_the_event_before_the_first_committed_replays(
    client, monkeypatch
):
    """The retry can read the path event while the first attempt is still running (on
    Postgres a plain SELECT is not blocked by its row lock), so it sees the event still
    scheduled. By the time its reservation finds the first attempt's receipt, which names
    the spawned next occurrence, that read is stale: the retry must replay with the next
    occurrence, not refuse its own key as reused for another event. The stale read is
    simulated by resetting the loaded status without touching the database."""
    from sqlalchemy.orm.attributes import set_committed_value

    import app.api.schedule as schedule_api
    from app.models.schedule import EventStatus

    token, unit_id, self_id = await _ctx(client, "oneoff-stale-retry@example.com")
    event_id = await _one_off_series(client, token, unit_id, self_id)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    headers = _idem(token, "oneoff-stale-retry-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["id"] != event_id

    get_event = schedule_api._get_event
    reads = 0

    async def read_before_the_first_attempt_committed(session, family_id, eid):
        nonlocal reads
        event = await get_event(session, family_id, eid)
        reads += 1
        if reads == 1:
            set_committed_value(event, "status", EventStatus.scheduled)
        return event

    monkeypatch.setattr(schedule_api, "_get_event", read_before_the_first_attempt_committed)
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()


@pytest.mark.asyncio
async def test_a_one_off_series_resolve_retry_answers_with_the_next_occurrence(client):
    """The first attempt answered with the spawned next occurrence; the retry must answer the
    same, not the original (now completed) event — and spawn nothing."""
    token, unit_id, self_id = await _ctx(client, "oneoff-retry@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "screening",
                "title": "Annual eye test",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "year",
            },
            headers=_auth(token),
        )
    ).json()
    url = f"/families/{unit_id}/events/{created['id']}/resolve"
    body = await resolve_body(created["id"])
    headers = _idem(token, "oneoff-complete-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["id"] != created["id"]  # the spawned next occurrence
    count = len(
        (
            await client.get(
                f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
            )
        ).json()
    )

    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    events = (
        await client.get(
            f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
        )
    ).json()
    assert len(events) == count


@pytest.mark.asyncio
async def test_an_event_create_retry_returns_the_same_event_and_adds_none(client):
    token, unit_id, self_id = await _ctx(client, "event-create-retry@example.com")
    url = f"/families/{unit_id}/events"
    body = {
        "member_id": self_id,
        "event_type": "appointment",
        "title": "GP review",
        "location": "Surgery",
        "scheduled_for": _date(7),
    }
    headers = _idem(token, "event-create-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    assert retry.json() == first.json()  # decrypted title/location, same id

    events = (await client.get(url, headers=_auth(token))).json()
    assert [e["id"] for e in events] == [first.json()["id"]]


def _land_concurrently(monkeypatch, event_id: str, **values) -> None:
    """Make another request's resolve land between this request's read of the event and its
    write: after ``_get_event`` loads the row, the row changes in the database while the
    in-memory copy stays as read — what an overlapping request sees in the window before it
    takes the row lock (an abandoned attempt still running when its retry arrives, a
    double-tap from a client that sends no key)."""
    import uuid

    from sqlalchemy import update

    import app.api.schedule as schedule_api
    from app.models.schedule import CalendarEvent

    original = schedule_api._get_event
    landed = False

    async def get_event_then_land(session, family_id, eid):
        nonlocal landed
        event = await original(session, family_id, eid)
        if not landed and eid == uuid.UUID(event_id):
            landed = True
            await session.execute(
                update(CalendarEvent)
                .where(CalendarEvent.id == eid)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
        return event

    monkeypatch.setattr(schedule_api, "_get_event", get_event_then_land)


@pytest.mark.asyncio
async def test_a_resolve_that_waited_while_the_reminder_moved_logs_its_own_day(client, monkeypatch):
    """The row moved on (the worker's roll, an edit) between the read and the lock. The dose
    belongs to the day the person answered for, and the series must not roll again."""
    token, unit_id, self_id = await _ctx(client, "living-overlap@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = datetime.date.fromisoformat(
        (await _event(client, token, unit_id, event_id))["scheduled_for"]
    )
    next_day = (day + datetime.timedelta(days=1)).isoformat()
    _land_concurrently(monkeypatch, event_id, scheduled_for=day + datetime.timedelta(days=1))

    res = await client.post(
        f"/families/{unit_id}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    assert res.json()["scheduled_for"] == next_day  # the current state, not a second roll

    assert await _intake_days(client, token, unit_id, supplement_id) == [day.isoformat()]
    assert (await _event(client, token, unit_id, event_id))["scheduled_for"] == next_day


@pytest.mark.asyncio
@pytest.mark.parametrize("distinct_keys", [False, True])
async def test_living_resolve_snapshots_occurrence_before_waiting_for_family_lock(
    client, monkeypatch, distinct_keys
):
    """A completion committed during the family-lock wait must not change the
    waiting request's intended occurrence. PostgreSQL tests prove the actual wait."""
    import app.api.schedule as schedule_api

    token, unit_id, self_id = await _ctx(client, f"family-wait-{distinct_keys}@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = (await _event(client, token, unit_id, event_id))["scheduled_for"]
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    first_headers = _idem(token, "family-wait-first-0001") if distinct_keys else _auth(token)
    second_headers = _idem(token, "family-wait-second-0001") if distinct_keys else _auth(token)
    lock = schedule_api.acquire_family_crypto_lock
    landed = False
    first = None

    async def complete_during_lock_wait(session, family_id, *, blocking=False):
        nonlocal landed, first
        if not landed:
            landed = True
            first = await client.post(url, json=body, headers=first_headers)
            assert first.status_code == 200, first.text
        return await lock(session, family_id, blocking=blocking)

    monkeypatch.setattr(schedule_api, "acquire_family_crypto_lock", complete_during_lock_wait)
    second = await client.post(url, json=body, headers=second_headers)
    assert second.status_code == 200, second.text
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]
    assert second.json() == first.json()
    assert (
        second.json()["scheduled_for"]
        == (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["count", "until"])
@pytest.mark.parametrize("distinct_keys", [False, True])
async def test_overlapping_final_reminder_completions_log_one_intake(
    client, monkeypatch, end, distinct_keys
):
    """Land a real first completion after the second read, before its lock. The final
    date cannot move, so the locked resolution state must prevent another intake."""
    import uuid

    import app.api.schedule as schedule_api

    token, unit_id, self_id = await _ctx(client, f"final-{end}-{distinct_keys}@example.com")
    supplement_id, event_id = await _supplement_reminder(client, token, unit_id, self_id)
    day = (await _event(client, token, unit_id, event_id))["scheduled_for"]
    patched = await client.patch(
        f"/families/{unit_id}/events/{event_id}",
        json={f"recurrence_{end}": 1 if end == "count" else day},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    first_headers = _idem(token, "final-first-0001") if distinct_keys else _auth(token)
    second_headers = _idem(token, "final-second-0001") if distinct_keys else _auth(token)
    get_event = schedule_api._get_event
    first = None
    landed = False

    async def read_then_complete(session, family_id, eid):
        nonlocal first, landed
        event = await get_event(session, family_id, eid)
        if not landed and eid == uuid.UUID(event_id):
            landed = True
            first = await client.post(url, json=body, headers=first_headers)
            assert first.status_code == 200, first.text
        return event

    monkeypatch.setattr(schedule_api, "_get_event", read_then_complete)
    second = await client.post(url, json=body, headers=second_headers)
    assert second.status_code == 200, second.text
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]
    assert first.json() == second.json()
    assert second.json()["scheduled_for"] == day
    assert second.json()["status"] == "completed"
    assert second.json()["completed_on"] == _date(0)
    retry = await client.post(url, json=body, headers=_auth(token))
    assert retry.status_code == 200, retry.text
    assert retry.json() == second.json()
    assert await _intake_days(client, token, unit_id, supplement_id) == [day]


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["count", "until"])
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("hour", [7, 9])
async def test_explicit_final_reminder_outcome_hides_bell_and_next_due(
    client, monkeypatch, end, outcome, hour
):
    import uuid

    import app.db as _db
    from app.models.schedule import CalendarEvent, Notification

    token, unit_id, self_id = await _ctx(client, f"final-view-{end}-{outcome}-{hour}@example.com")
    day = datetime.datetime.now(datetime.UTC).date()
    now = datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)
    due_at = datetime.datetime.combine(day, datetime.time(8), tzinfo=datetime.UTC)
    monkeypatch.setattr("app.api.schedule._today", lambda: day)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    created = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "title": "Log weight",
            "event_type": "measurement",
            "metric_type": "weight",
            "scheduled_for": day.isoformat(),
            "scheduled_time": "08:00",
            "reminder_days_before": 0,
            "recurrence_interval": 1,
            "recurrence_unit": "day",
            f"recurrence_{end}": 1 if end == "count" else day.isoformat(),
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        event.timezone = "UTC"
        event.reminder_generated = True
        session.add(
            Notification(
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(self_id),
                event_id=event.id,
                due_on=day,
                due_at=due_at,
            )
        )
        await session.commit()
    bell_url = f"/families/{unit_id}/notifications"
    bell = await client.get(bell_url, headers=_auth(token))
    assert [n["event_id"] for n in bell.json() if n["kind"] == "reminder"] == (
        [] if hour < 8 else [event_id]
    )
    next_due = await client.get(f"{bell_url}/next-due", headers=_auth(token))
    assert next_due.json()["next_due_at"] == (
        due_at.isoformat().replace("+00:00", "Z") if hour < 8 else None
    )

    resolved = await client.post(
        f"/families/{unit_id}/events/{event_id}/resolve",
        json=await resolve_body(event_id, outcome),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == outcome
    assert resolved.json()["scheduled_for"] == day.isoformat()
    assert resolved.json()["completed_on"] == (day.isoformat() if outcome == "completed" else None)
    assert await _event(client, token, unit_id, event_id) == resolved.json()
    bell = await client.get(bell_url, headers=_auth(token))
    assert all(n["event_id"] != event_id for n in bell.json())
    next_due = await client.get(f"{bell_url}/next-due", headers=_auth(token))
    assert next_due.json() == {"next_due_at": None}
    retry = await client.post(
        f"/families/{unit_id}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=_auth(token),
    )
    assert retry.status_code == 200, retry.text
    assert retry.json() == resolved.json()


@pytest.mark.asyncio
async def test_an_overlapping_resolve_of_a_series_spawns_no_second_occurrence(client, monkeypatch):
    """The one-off path locks the row to decide whether this is the FIRST resolution; the
    decision has to be made on the row as locked, not on the copy read before the lock."""
    from app.models.schedule import EventStatus

    token, unit_id, self_id = await _ctx(client, "series-overlap@example.com")
    created = (
        await client.post(
            f"/families/{unit_id}/events",
            json={
                "member_id": self_id,
                "event_type": "screening",
                "title": "Annual eye test",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "year",
            },
            headers=_auth(token),
        )
    ).json()
    _land_concurrently(monkeypatch, created["id"], status=EventStatus.completed)

    res = await client.post(
        f"/families/{unit_id}/events/{created['id']}/resolve",
        json=await resolve_body(created["id"]),
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    events = (
        await client.get(
            f"/families/{unit_id}/events", params={"start": "2000-01-01"}, headers=_auth(token)
        )
    ).json()
    assert [e["id"] for e in events] == [created["id"]]  # no next occurrence spawned


# --- Postgres lane: the same races with real row locks -------------------------------------


@pytest.mark.pg
@pytest.mark.asyncio
async def test_tick_progresses_between_queued_finite_calendar_patches(pg_client, monkeypatch):
    """A tick joins the family waiter queue behind earlier PATCHes and ahead of later
    ones, while an uncontended family's reminder is generated before any holder commits.
    The roll and generation phases are separate transactions, so the generation
    phase queues again behind the later PATCHes that queued during the roll."""
    import asyncio
    import uuid

    from sqlalchemy import select, text

    import app.api.schedule as schedule_api
    import app.db as db
    import app.worker.main as worker
    from app.models.schedule import Notification

    token, family, member = await _ctx(pg_client, f"tick-contention-{uuid.uuid4().hex}@example.com")
    _, due_id = await _supplement_reminder(pg_client, token, family, member)
    future = await pg_client.post(
        f"/families/{family}/events",
        json={"member_id": member, "title": "Synthetic future visit", "scheduled_for": _date(365)},
        headers=_auth(token),
    )
    assert future.status_code == 201, future.text
    other_token, other_family, other_member = await _ctx(
        pg_client, f"tick-uncontended-{uuid.uuid4().hex}@example.com"
    )
    other = await pg_client.post(
        f"/families/{other_family}/events",
        json={"member_id": other_member, "title": "Synthetic visit", "scheduled_for": _date(0)},
        headers=_auth(other_token),
    )
    assert other.status_code == 201, other.text
    family_id, other_id = uuid.UUID(family), uuid.UUID(other_family)
    batches = worker.iter_reminder_family_batches

    async def just_these_families(*args, **kwargs):
        async for batch in batches(*args, **kwargs):
            if selected := [fid for fid in (family_id, other_id) if fid in batch]:
                yield selected

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker, "iter_reminder_family_batches", just_these_families)
    lock = schedule_api.acquire_family_crypto_lock
    release = [asyncio.Event() for _ in range(4)]
    acquired = [asyncio.Event() for _ in range(4)]
    patch_pids = []
    worker_wait_pids = []

    async def finite_patch_lock(session, fid, *, blocking=False):
        index = len(patch_pids)
        patch_pids.append(await session.scalar(text("SELECT pg_backend_pid()")))
        result = await lock(session, fid, blocking=blocking)
        acquired[index].set()
        await asyncio.wait_for(release[index].wait(), timeout=10)
        return result

    async def observe_worker_lock(session, fid, *, blocking=False):
        if fid == family_id and blocking:
            worker_wait_pids.append(await session.scalar(text("SELECT pg_backend_pid()")))
        return await lock(session, fid, blocking=blocking)

    async def queued(observer, pid):
        return pid is not None and await observer.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                "WHERE locktype = 'advisory' AND pid = :pid AND NOT granted)"
            ),
            {"pid": pid},
        )

    monkeypatch.setattr(schedule_api, "acquire_family_crypto_lock", finite_patch_lock)
    monkeypatch.setattr(worker, "acquire_family_crypto_lock", observe_worker_lock)
    patches = []
    ticking = None
    url = f"/families/{family}/events/{future.json()['id']}"

    def patch(index):
        task = asyncio.create_task(
            pg_client.patch(url, json={"notes": f"Synthetic note {index}"}, headers=_auth(token))
        )
        patches.append(task)

    try:
        patch(0)
        await asyncio.wait_for(acquired[0].wait(), timeout=10)
        patch(1)
        async with db.SessionLocal() as observer, asyncio.timeout(10):
            while len(patch_pids) < 2 or not await queued(observer, patch_pids[1]):
                await asyncio.sleep(0.01)
        ticking = asyncio.create_task(worker.tick_reminders({}))
        async with db.SessionLocal() as observer, asyncio.timeout(10):
            while not ticking.done() and not (
                worker_wait_pids and await queued(observer, worker_wait_pids[0])
            ):
                await asyncio.sleep(0.01)
            # The busy family was deliberately first, but must not delay the other one.
            assert (
                await observer.scalar(
                    select(Notification.id).where(
                        Notification.event_id == uuid.UUID(other.json()["id"])
                    )
                )
            ) is not None
        for index in (2, 3):
            patch(index)
            async with db.SessionLocal() as observer, asyncio.timeout(10):
                while len(patch_pids) <= index or not await queued(observer, patch_pids[index]):
                    await asyncio.sleep(0.01)
        # Two finite PATCH transactions hand the held lock over without a free gap.
        for index in (0, 1):
            release[index].set()
            response = await asyncio.wait_for(patches[index], timeout=10)
            assert response.status_code == 200, response.text
        # The roll phase took the lock ahead of PATCH 2 and 3; only then does the generation
        # phase queue again — behind them, since they joined the queue during the roll.
        async with db.SessionLocal() as observer, asyncio.timeout(10):
            while not ticking.done() and not (
                len(worker_wait_pids) == 2 and await queued(observer, worker_wait_pids[1])
            ):
                await asyncio.sleep(0.01)
        assert acquired[2].is_set() and not acquired[3].is_set()
        for index in (2, 3):
            release[index].set()
            response = await asyncio.wait_for(patches[index], timeout=10)
            assert response.status_code == 200, response.text
        assert await asyncio.wait_for(ticking, timeout=10) == 2
        async with db.SessionLocal() as session:
            rows = (
                (
                    await session.execute(
                        select(Notification.event_id).where(
                            Notification.event_id.in_(
                                [uuid.UUID(due_id), uuid.UUID(other.json()["id"])]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert sorted(rows) == sorted([uuid.UUID(due_id), uuid.UUID(other.json()["id"])])
    finally:
        for gate in release:
            gate.set()
        responses = await asyncio.wait_for(asyncio.gather(*patches), timeout=10)
        if ticking is not None:
            await asyncio.wait_for(ticking, timeout=10)
    for response in responses:
        assert response.status_code == 200, response.text


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["calendar", "treatment"])
async def test_reminder_move_locks_event_before_retirement(pg_client, monkeypatch, source):
    import asyncio
    import uuid

    from sqlalchemy import select
    from sqlalchemy.exc import DBAPIError

    import app.api.schedule as schedule_api
    import app.db as db
    import app.services.treatment as treatment_service
    import app.worker.main as worker
    from app.models.schedule import CalendarEvent, Notification
    from tests.test_treatment import _make

    token, family, member = await _ctx(pg_client, f"move-lock-{uuid.uuid4().hex}@example.com")
    if source == "treatment":
        await _enable_treatments_for_family(family)
        cycle = await _make(
            pg_client,
            token,
            family,
            member,
            started_on=datetime.date.today().isoformat(),
            cycle_length_days=1,
        )
        url = f"/families/{family}/treatment-cycles/{cycle['id']}"
        armed = await pg_client.post(f"{url}/reminders", headers=_auth(token))
        assert armed.status_code == 201, armed.text
        event_id = uuid.UUID(armed.json()["reminders_event_id"])
        body = {"started_on": _date(1)}
        caller = treatment_service
    else:
        created = await pg_client.post(
            f"/families/{family}/events",
            headers=_auth(token),
            json={"member_id": member, "title": "Synthetic appointment", "scheduled_for": _date(0)},
        )
        assert created.status_code == 201, created.text
        event_id = uuid.UUID(created.json()["id"])
        url = f"/families/{family}/events/{event_id}"
        body = {"scheduled_for": _date(1)}
        caller = schedule_api
    family_id = uuid.UUID(family)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    batches = worker.iter_reminder_family_batches

    async def just_this_family(*args, **kwargs):
        async for batch in batches(*args, **kwargs):
            if family_id in batch:
                yield [family_id]

    monkeypatch.setattr(worker, "iter_reminder_family_batches", just_this_family)
    assert await worker.tick_reminders({}) == 1
    changed = asyncio.Event()
    release = asyncio.Event()
    update = caller.update_reminder_timing

    async def pause_after_retirement(session, event, **timing):
        deleted = await update(session, event, **timing)
        assert deleted
        changed.set()
        await asyncio.wait_for(release.wait(), timeout=10)
        return deleted

    monkeypatch.setattr(caller, "update_reminder_timing", pause_after_retirement)
    moving = asyncio.create_task(pg_client.patch(url, json=body, headers=_auth(token)))
    try:
        await asyncio.wait_for(changed.wait(), timeout=10)
        async with db.SessionLocal() as observer:
            with pytest.raises(DBAPIError) as locked:
                await observer.execute(
                    select(CalendarEvent)
                    .where(CalendarEvent.id == event_id)
                    .with_for_update(nowait=True)
                )
            assert getattr(locked.value.orig, "sqlstate", None) == "55P03"
        assert await asyncio.wait_for(worker.tick_reminders({}), timeout=10) == 0
    finally:
        release.set()
        patched = await asyncio.wait_for(moving, timeout=10)
    assert patched.status_code == 200, patched.text
    assert await worker.tick_reminders({}) == 1
    assert await worker.tick_reminders({}) == 0
    async with db.SessionLocal() as session:
        [reminder] = (
            (await session.execute(select(Notification).where(Notification.event_id == event_id)))
            .scalars()
            .all()
        )
        assert reminder.due_on == datetime.date.today() + datetime.timedelta(days=1)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_tick_expiry_overlapping_reopen_keeps_exactly_one_reminder(
    pg_client, monkeypatch, caplog
):
    """Pause reopen after it sees the unread reminder but before its status commits;
    expiry must not remove the row it is reusing while that family lock is held."""
    import asyncio
    import uuid

    from sqlalchemy import select

    import app.db as db
    import app.services.schedule as schedule_service
    import app.worker.main as worker
    from app.models.schedule import CalendarEvent, Notification

    token, family, member = await _ctx(
        pg_client, f"expiry-reopen-race-{uuid.uuid4().hex}@example.com"
    )
    created = await pg_client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": _date(3),
            "reminder_days_before": 7,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    family_id = uuid.UUID(family)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    batches = worker.iter_reminder_family_batches

    async def only_this_family(*args, **kwargs):
        # The additive PG fixture retains other tests' families; keep this tick scoped.
        async for batch in batches(*args, **kwargs):
            if family_id in batch:
                yield [family_id]

    monkeypatch.setattr(worker, "iter_reminder_family_batches", only_this_family)
    assert await worker.tick_reminders({}) == 1
    async with db.SessionLocal() as session:
        original = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
        assert original.read_at is None
        original_id = original.id
    url = f"/families/{family}/events/{event_id}"
    resolved = await pg_client.post(
        f"{url}/resolve", json=await resolve_body(event_id), headers=_auth(token)
    )
    assert resolved.status_code == 200, resolved.text
    reminder_seen = asyncio.Event()
    allow_reopen = asyncio.Event()
    has_reminders = schedule_service.has_reminder_notifications

    async def pause_after_reminder_check(session, event):
        remains = await has_reminders(session, event)
        if event.id == event_id:
            assert remains is True
            reminder_seen.set()
            await asyncio.wait_for(allow_reopen.wait(), timeout=10)
        return remains

    monkeypatch.setattr(schedule_service, "has_reminder_notifications", pause_after_reminder_check)
    reopening = asyncio.create_task(
        pg_client.patch(url, json={"status": "scheduled"}, headers=_auth(token))
    )
    timeouts_before = worker.METRICS.snapshot()["counters"].get("reminder_lock_timeouts", 0)
    try:
        await asyncio.wait_for(reminder_seen.wait(), timeout=10)
        # PATCH retains the lock longer than the tick's bounded wait. The timeout must
        # roll back, leave the reused reminder intact, and be visible to operators.
        with caplog.at_level("WARNING", logger="mm.worker"):
            assert await asyncio.wait_for(worker.tick_reminders({}), timeout=10) == 0
    finally:
        allow_reopen.set()
        reopened = await asyncio.wait_for(reopening, timeout=10)
    assert reopened.status_code == 200, reopened.text
    assert (
        worker.METRICS.snapshot()["counters"].get("reminder_lock_timeouts", 0)
        == timeouts_before + 1
    )
    assert any(
        record.levelname == "WARNING"
        and str(family_id) in record.getMessage()
        and "timed out" in record.getMessage()
        for record in caplog.records
    )
    assert await worker.tick_reminders({}) == 0
    assert await worker.tick_reminders({}) == 0
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event.status.value == "scheduled"
        assert event.reminder_generated is True
        reminder = (
            await session.execute(select(Notification).where(Notification.event_id == event_id))
        ).scalar_one()
        assert reminder.id == original_id


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_same_key_living_resolves_log_one_intake(pg_client, monkeypatch):
    """Both attempts read the occurrence before locking; the loser waits on that row,
    then replays the winner's receipt with the post-roll date and no second intake."""
    import asyncio
    import uuid

    import app.api.schedule as schedule_api

    token, unit_id, self_id = await _ctx(pg_client, f"living-race-{uuid.uuid4().hex}@example.com")
    supplement_id, event_id = await _supplement_reminder(pg_client, token, unit_id, self_id)
    day = datetime.date.fromisoformat(
        (await _event(pg_client, token, unit_id, event_id))["scheduled_for"]
    )
    get_event = schedule_api._get_event
    both_read = asyncio.Event()
    reads = 0

    async def concurrent_initial_read(*args, **kwargs):
        nonlocal reads
        event = await get_event(*args, **kwargs)
        reads += 1
        if reads <= 2:
            if reads == 2:
                both_read.set()
            await asyncio.wait_for(both_read.wait(), timeout=10)
        return event

    monkeypatch.setattr(schedule_api, "_get_event", concurrent_initial_read)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    headers = _idem(token, "living-race-0001")
    first, retry = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=headers),
            pg_client.post(url, json=body, headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    assert first.json()["scheduled_for"] == (day + datetime.timedelta(days=1)).isoformat()
    assert await _intake_days(pg_client, token, unit_id, supplement_id) == [day.isoformat()]
    rolled = (await _event(pg_client, token, unit_id, event_id))["scheduled_for"]
    assert rolled == (day + datetime.timedelta(days=1)).isoformat()


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("end", [None, "count", "until"])
@pytest.mark.parametrize("distinct_keys", [False, True])
async def test_overlapping_keyless_living_resolves_log_one_intake(
    pg_client, monkeypatch, end, distinct_keys
):
    """Both requests read before either holds the row; keyless or with different keys,
    the second sees the locked row already advanced or terminal and repeats nothing."""
    import asyncio
    import uuid

    import app.api.schedule as schedule_api

    token, unit_id, self_id = await _ctx(
        pg_client, f"living-overlap-{uuid.uuid4().hex}@example.com"
    )
    supplement_id, event_id = await _supplement_reminder(pg_client, token, unit_id, self_id)
    day = datetime.date.fromisoformat(
        (await _event(pg_client, token, unit_id, event_id))["scheduled_for"]
    )
    if end is not None:
        patched = await pg_client.patch(
            f"/families/{unit_id}/events/{event_id}",
            json={f"recurrence_{end}": 1 if end == "count" else day.isoformat()},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
    lock = schedule_api.acquire_family_crypto_lock
    both_read = asyncio.Event()
    arrived = 0

    async def lock_after_both_have_read(session, fid, *, blocking=False):
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            both_read.set()
        await asyncio.wait_for(both_read.wait(), timeout=10)
        return await lock(session, fid, blocking=blocking)

    monkeypatch.setattr(schedule_api, "acquire_family_crypto_lock", lock_after_both_have_read)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    a_headers = _idem(token, "overlap-first-0001") if distinct_keys else _auth(token)
    b_headers = _idem(token, "overlap-second-0001") if distinct_keys else _auth(token)
    a, b = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=a_headers),
            pg_client.post(url, json=body, headers=b_headers),
        ),
        timeout=20,
    )
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert await _intake_days(pg_client, token, unit_id, supplement_id) == [day.isoformat()]
    rolled = (await _event(pg_client, token, unit_id, event_id))["scheduled_for"]
    assert rolled == (day if end else day + datetime.timedelta(days=1)).isoformat()
    assert a.json() == b.json()
    assert a.json()["status"] == ("completed" if end else "scheduled")


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_same_key_one_off_series_completes_answer_the_next_occurrence(
    pg_client, monkeypatch
):
    """Both attempts read the path event as scheduled before either reserves. The loser's
    row lock waits for the winner's commit and its receipt names the spawned next
    occurrence: it must replay that, not refuse the key as reused for another event."""
    import asyncio
    import uuid

    import app.api.schedule as schedule_api

    token, unit_id, self_id = await _ctx(pg_client, f"oneoff-race-{uuid.uuid4().hex}@example.com")
    event_id = await _one_off_series(pg_client, token, unit_id, self_id)
    get_event = schedule_api._get_event
    both_read = asyncio.Event()
    reads = 0

    async def concurrent_initial_read(*args, **kwargs):
        nonlocal reads
        event = await get_event(*args, **kwargs)
        reads += 1
        if reads <= 2:
            if reads == 2:
                both_read.set()
            await asyncio.wait_for(both_read.wait(), timeout=10)
        return event

    monkeypatch.setattr(schedule_api, "_get_event", concurrent_initial_read)
    url = f"/families/{unit_id}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    headers = _idem(token, "oneoff-race-0001")
    first, retry = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=headers),
            pg_client.post(url, json=body, headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    assert first.json()["id"] != event_id
