"""Realtime hints for cross-family record sharing.

A record share (manual or the worker's hereditary auto-share) changes what ANOTHER family can
read, so both families' open Family history / Sharing views must be told — and only after the
change is committed, or a client could refetch the pre-commit state and stay stale.
"""

from __future__ import annotations

import datetime
import json

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body
from tests.window_counter import CountsInWindow


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _Bus(CountsInWindow):
    """Fake Redis: records every realtime publish (and, via _track_commits, every commit)."""

    def __init__(self):
        self.events, self.log = [], []

    async def publish(self, channel, payload):
        d = json.loads(payload)
        self.events.append((d["family_id"], d["resource"]))
        self.log.append(("publish", d["family_id"], d["resource"]))

    async def incr(self, *_a, **_k):
        return 1

    async def expire(self, *_a, **_k):
        return True

    def __getattr__(self, _name):
        async def _noop(*_a, **_k):
            return None

        return _noop


def _track_commits(monkeypatch, bus: _Bus) -> None:
    original = AsyncSession.commit

    async def _commit(self):
        bus.log.append(("commit",))
        await original(self)

    monkeypatch.setattr(AsyncSession, "commit", _commit)


def _committed_before_first_publish(log: list[tuple]) -> bool:
    first = next((i for i, entry in enumerate(log) if entry[0] == "publish"), None)
    return first is not None and ("commit",) in log[:first]


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    return conn["id"]


async def _link_units(client, a_token, a_unit, a_member, b_token, b_unit, b_member) -> None:
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    link = (
        await client.post(
            f"/connections/{conn_id}/links",
            json={"member_id": a_member},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(
        f"/links/{link['id']}/confirm", json={"member_id": b_member}, headers=_auth(b_token)
    )


async def _log_hereditary(client, token, unit_id, member_id) -> str:
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Familial hypercholesterolaemia",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_record_share_create_and_revoke_publish_shares_to_both_families(client, monkeypatch):
    from app.deps import get_redis
    from app.main import app

    a_token, a_unit, a_self = await _ctx(client, "rt-share-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "rt-share-b@example.com")
    await _connect(client, a_token, a_unit, b_token, b_unit)
    rec = await client.post(
        f"/families/{a_unit}/records",
        json={"member_id": a_self, "record_type": "condition", "title": "Coeliac disease"},
        headers=_auth(a_token),
    )
    assert rec.status_code == 201, rec.text

    bus = _Bus()
    _track_commits(monkeypatch, bus)
    app.dependency_overrides[get_redis] = lambda: bus
    try:
        bus.events.clear()
        bus.log.clear()
        shared = await client.post(
            f"/families/{a_unit}/records/{rec.json()['id']}/shares",
            json={"recipient_family_id": b_unit},
            headers=_auth(a_token),
        )
        assert shared.status_code == 201, shared.text
        assert (a_unit, "shares") in bus.events
        assert (b_unit, "shares") in bus.events
        assert _committed_before_first_publish(bus.log), bus.log

        bus.events.clear()
        bus.log.clear()
        revoked = await client.post(
            f"/families/{a_unit}/shares/{shared.json()['id']}/revoke", headers=_auth(a_token)
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "revoked"
        assert (a_unit, "shares") in bus.events
        assert (b_unit, "shares") in bus.events
        assert _committed_before_first_publish(bus.log), bus.log

        # Revoking an already-revoked share changes nothing, so it tells nobody anything.
        bus.events.clear()
        bus.log.clear()
        again = await client.post(
            f"/families/{a_unit}/shares/{shared.json()['id']}/revoke", headers=_auth(a_token)
        )
        assert again.status_code == 200, again.text
        assert bus.events == []
    finally:
        app.dependency_overrides.pop(get_redis, None)


def _capture_reminder_changes(monkeypatch):
    from app.deps import get_redis
    from app.main import app

    bus = _Bus()
    _track_commits(monkeypatch, bus)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: bus)
    return bus


async def _bell_event_ids(client, token, family):
    response = await client.get(f"/families/{family}/notifications", headers=_auth(token))
    assert response.status_code == 200, response.text
    return {n["event_id"] for n in response.json() if n["kind"] == "reminder"}


async def _self_log_reminder(client, token, family, member, event_type, *, day=None, key=None):
    response = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "event_type": event_type,
            "title": "Synthetic daily reminder",
            "scheduled_for": day or datetime.datetime.now(datetime.UTC).date().isoformat(),
            "reminder_days_before": 1,
            "recurrence_interval": 1,
            "recurrence_unit": "day",
            **({"questionnaire_key": key} if key else {}),
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _assessment_body(member, day):
    from app.services import questionnaire_catalog as qcatalog

    return {
        "member_id": member,
        "questionnaire_key": "phq9",
        "taken_on": day,
        "answers": {q.id: 0 for q in qcatalog.get("phq9").questions},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["journal", "cycle", "cycle_patch", "intimacy", "assessment"])
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_day_log_writes_publish_reminder_satisfaction(
    client, monkeypatch, tick_reminders, write, has_reminder
):
    token, family, member = await _ctx(client, "rt-day-log@example.com")
    day = datetime.datetime.now(datetime.UTC).date().isoformat()
    event_type = "cycle" if write in {"cycle", "cycle_patch", "intimacy"} else write
    event_id = await _self_log_reminder(
        client, token, family, member, event_type, key="phq9" if write == "assessment" else None
    )
    if has_reminder:
        await tick_reminders()
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())
    if write == "journal":
        method, path = "PUT", "journal-entries"
        body = {"member_id": member, "entry_date": day, "mood": 3}
    elif write == "assessment":
        method, path = "POST", "assessments"
        body = _assessment_body(member, day)
    else:
        method = "PATCH" if write == "cycle_patch" else "POST"
        path = "intimacy-log" if write == "intimacy" else "cycle-logs"
        body = {"member_id": member, "logged_on": day}
        body.update({"sexual_activity": "protected"} if write == "intimacy" else {"flow": "light"})
    headers = _auth(token)
    if write in {"journal", "cycle", "intimacy"}:
        headers["Idempotency-Key"] = "synthetic-day-log"
    bus = _capture_reminder_changes(monkeypatch)
    response = await client.request(
        method, f"/families/{family}/{path}", json=body, headers=headers
    )
    assert response.status_code in {200, 201}, response.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == set()

    # A receipt replay tells nobody; another save/take of an already satisfied day
    # may change its domain but must not invalidate the bell.
    for repeated_headers in (headers, _auth(token)):
        bus.events.clear()
        repeated_body = body
        if write in {"journal", "cycle"} and "Idempotency-Key" not in repeated_headers:
            # A whole-day save replaces only the version it read.
            repeated_body = {**body, "expected_updated_at": response.json()["updated_at"]}
        repeated = await client.request(
            method, f"/families/{family}/{path}", json=repeated_body, headers=repeated_headers
        )
        assert repeated.status_code in {200, 201}, repeated.text
        assert (family, "notifications") not in bus.events
        if "Idempotency-Key" in repeated_headers:
            assert bus.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["journal", "cycle", "assessment"])
@pytest.mark.parametrize("mismatch", ["member", "day", "type", "family"])
async def test_day_log_writes_do_not_publish_unrelated_reminders(
    client, monkeypatch, tick_reminders, event_type, mismatch
):
    token, family, member = await _ctx(client, "rt-unrelated-log@example.com")
    day = datetime.datetime.now(datetime.UTC).date()
    event_token, event_family, event_member = token, family, member
    if mismatch == "member":
        event_member = await _member(client, token, family, "Synthetic other person")
    elif mismatch == "family":
        event_token, event_family, event_member = await _ctx(client, "rt-other-log@example.com")
    event_id = await _self_log_reminder(
        client,
        event_token,
        event_family,
        event_member,
        "sleep" if mismatch == "type" else event_type,
        day=(day + datetime.timedelta(days=1)).isoformat() if mismatch == "day" else None,
        key="phq9" if event_type == "assessment" and mismatch != "type" else None,
    )
    await tick_reminders()
    assert event_id in await _bell_event_ids(client, event_token, event_family)
    bus = _capture_reminder_changes(monkeypatch)
    if event_type == "journal":
        response = await client.put(
            f"/families/{family}/journal-entries",
            json={"member_id": member, "entry_date": day.isoformat(), "mood": 3},
            headers=_auth(token),
        )
    else:
        response = await client.post(
            f"/families/{family}/{'cycle-logs' if event_type == 'cycle' else 'assessments'}",
            json=(
                {"member_id": member, "logged_on": day.isoformat(), "flow": "light"}
                if event_type == "cycle"
                else _assessment_body(member, day.isoformat())
            ),
            headers=_auth(token),
        )
    assert response.status_code in {200, 201}, response.text
    assert not any(resource == "notifications" for _, resource in bus.events)
    assert event_id in await _bell_event_ids(client, event_token, event_family)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_reminder", [False, True])
@pytest.mark.parametrize("domain", ["journal", "cycle", "assessment"])
async def test_day_log_deletes_publish_restored_reminder(
    client, monkeypatch, tick_reminders, domain, has_reminder
):
    token, family, member = await _ctx(client, "rt-delete-day-log@example.com")
    day = datetime.datetime.now(datetime.UTC).date().isoformat()
    event_id = await _self_log_reminder(
        client, token, family, member, domain, key="phq9" if domain == "assessment" else None
    )
    if has_reminder:
        await tick_reminders()
    if domain == "journal":
        path = "journal-entries"
        logged = await client.put(
            f"/families/{family}/{path}",
            json={"member_id": member, "entry_date": day, "mood": 3},
            headers=_auth(token),
        )
    else:
        path = "cycle-logs" if domain == "cycle" else "assessments"
        logged = await client.post(
            f"/families/{family}/{path}",
            json=(
                {"member_id": member, "logged_on": day, "flow": "light"}
                if domain == "cycle"
                else _assessment_body(member, day)
            ),
            headers=_auth(token),
        )
    assert logged.status_code in {200, 201}, logged.text
    assert await _bell_event_ids(client, token, family) == set()
    bus = _capture_reminder_changes(monkeypatch)
    response = await client.delete(
        f"/families/{family}/{path}/{logged.json()['id']}", headers=_auth(token)
    )
    assert response.status_code == 204, response.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())

    bus.events.clear()
    repeated = await client.delete(
        f"/families/{family}/{path}/{logged.json()['id']}", headers=_auth(token)
    )
    assert repeated.status_code == 404, repeated.text
    assert bus.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reminder_day", ["old", "new", "none"])
async def test_assessment_date_edits_publish_both_satisfaction_days(
    client, monkeypatch, tick_reminders, reminder_day
):
    token, family, member = await _ctx(client, "rt-assessment-date@example.com")
    today = datetime.datetime.now(datetime.UTC).date()
    tomorrow = today + datetime.timedelta(days=1)
    event_id = await _self_log_reminder(
        client,
        token,
        family,
        member,
        "assessment",
        day=(tomorrow if reminder_day == "new" else today).isoformat(),
        key="phq9",
    )
    if reminder_day != "none":
        await tick_reminders()
    created = await client.post(
        f"/families/{family}/assessments",
        json=_assessment_body(member, today.isoformat()),
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    url = f"/families/{family}/assessments/{created.json()['id']}"
    assert await _bell_event_ids(client, token, family) == (
        {event_id} if reminder_day == "new" else set()
    )
    bus = _capture_reminder_changes(monkeypatch)
    for body in ({}, {"taken_on": today.isoformat()}, {"notes": "Synthetic correction"}):
        bus.events.clear()
        edited = await client.patch(url, json=body, headers=_auth(token))
        assert edited.status_code == 200, edited.text
        assert (family, "notifications") not in bus.events
        if not body:
            assert bus.events == []
    bus.events.clear()
    bus.log.clear()
    moved = await client.patch(url, json={"taken_on": tomorrow.isoformat()}, headers=_auth(token))
    assert moved.status_code == 200, moved.text
    assert ((family, "notifications") in bus.events) == (reminder_day != "none")
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == (
        {event_id} if reminder_day == "old" else set()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "gad7"])
async def test_assessment_writes_do_not_publish_other_questionnaires(
    client, monkeypatch, tick_reminders, key
):
    token, family, member = await _ctx(client, "rt-assessment-key@example.com")
    event_id = await _self_log_reminder(client, token, family, member, "assessment", key=key)
    await tick_reminders()
    assert event_id in await _bell_event_ids(client, token, family)
    bus = _capture_reminder_changes(monkeypatch)
    response = await client.post(
        f"/families/{family}/assessments",
        json=_assessment_body(member, datetime.datetime.now(datetime.UTC).date().isoformat()),
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    assert (family, "notifications") not in bus.events
    bus.events.clear()
    deleted = await client.delete(
        f"/families/{family}/assessments/{response.json()['id']}", headers=_auth(token)
    )
    assert deleted.status_code == 204, deleted.text
    assert (family, "notifications") not in bus.events
    assert event_id in await _bell_event_ids(client, token, family)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_calendar_delete_publishes_removed_reminder(
    client, monkeypatch, tick_reminders, has_reminder
):
    token, family, member = await _ctx(client, "rt-delete-event@example.com")
    event_id = await _self_log_reminder(client, token, family, member, "journal")
    if has_reminder:
        await tick_reminders()
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())
    bus = _capture_reminder_changes(monkeypatch)
    response = await client.delete(f"/families/{family}/events/{event_id}", headers=_auth(token))
    assert response.status_code == 204, response.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == set()
    bus.events.clear()
    repeated = await client.delete(f"/families/{family}/events/{event_id}", headers=_auth(token))
    assert repeated.status_code == 404, repeated.text
    assert bus.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("recurring", [False, True])
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_calendar_status_changes_publish_reminder_visibility(
    client, monkeypatch, tick_reminders, outcome, recurring, has_reminder
):
    token, family, member = await _ctx(client, "rt-calendar-status@example.com")
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": "Synthetic appointment",
            "scheduled_for": datetime.date.today().isoformat(),
            "reminder_days_before": 0,
            **({"recurrence_interval": 1, "recurrence_unit": "week"} if recurring else {}),
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]
    if has_reminder:
        await tick_reminders()
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())
    bus = _capture_reminder_changes(monkeypatch)
    resolved = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        json=await resolve_body(event_id, outcome),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == set()

    bus.events.clear()
    corrected = await client.post(
        f"/families/{family}/events/{event_id}/resolve",
        json=await resolve_body(event_id, "missed" if outcome == "completed" else "completed"),
        headers=_auth(token),
    )
    assert corrected.status_code == 200, corrected.text
    assert (family, "notifications") not in bus.events
    assert await _bell_event_ids(client, token, family) == set()

    bus.events.clear()
    bus.log.clear()
    reopened = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "scheduled"},
        headers=_auth(token),
    )
    assert reopened.status_code == 200, reopened.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert _committed_before_first_publish(bus.log)
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())

    for body in ({"status": "scheduled"}, {"notes": "Synthetic notes"}):
        bus.events.clear()
        edited = await client.patch(
            f"/families/{family}/events/{event_id}", json=body, headers=_auth(token)
        )
        assert edited.status_code == 200, edited.text
        assert (family, "notifications") not in bus.events

    bus.events.clear()
    hidden = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "cancelled"},
        headers=_auth(token),
    )
    assert hidden.status_code == 200, hidden.text
    assert ((family, "notifications") in bus.events) == has_reminder
    assert await _bell_event_ids(client, token, family) == set()
    bus.events.clear()
    edited = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"status": "missed"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert (family, "notifications") not in bus.events


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["count", "until"])
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_final_living_resolve_publishes_only_a_reminder_change(
    client, monkeypatch, tick_reminders, ending, outcome, has_reminder
):
    token, family, member = await _ctx(client, "rt-final-reminder@example.com")
    day = datetime.date.today().isoformat()
    created = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "event_type": "measurement",
            "metric_type": "weight",
            "title": "Synthetic final reminder",
            "scheduled_for": day,
            "reminder_days_before": 0,
            "recurrence_interval": 1,
            "recurrence_unit": "day",
            **({"recurrence_count": 1} if ending == "count" else {"recurrence_until": day}),
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]
    if has_reminder:
        await tick_reminders()
    assert await _bell_event_ids(client, token, family) == ({event_id} if has_reminder else set())
    bus = _capture_reminder_changes(monkeypatch)
    for attempt in range(2):
        bus.events.clear()
        bus.log.clear()
        resolved = await client.post(
            f"/families/{family}/events/{event_id}/resolve",
            json=await resolve_body(event_id, outcome),
            headers=_auth(token),
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["status"] == outcome
        assert ((family, "notifications") in bus.events) == (has_reminder and attempt == 0)
        assert _committed_before_first_publish(bus.log)
        assert await _bell_event_ids(client, token, family) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["rolling", "count", "until"])
@pytest.mark.parametrize("peer_reminder", ["today", "tomorrow", "none"])
async def test_calendar_intake_publishes_other_dose_reminder_changes(
    client, monkeypatch, tick_reminders, ending, peer_reminder
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus, Notification
    from app.services.schedule import expire_stale_reminder_notifications

    token, family, member = await _ctx(client, "rt-dose-slots@example.com")
    now = datetime.datetime.now(datetime.UTC)
    day = now.date()
    created = await client.post(
        f"/families/{family}/supplements",
        json={
            "member_id": member,
            "name": "Synthetic medication",
            "frequency": "twice_daily",
            "reminder_times": ["08:00", "20:00"],
            "reminder_days_before": 0,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supplement_id = created.json()["id"]
    listed = await client.get(f"/families/{family}/events", headers=_auth(token))
    events = sorted(listed.json(), key=lambda e: e["scheduled_time"])
    assert len(events) == 2
    event_id, peer_id = (e["id"] for e in events)
    if ending != "rolling":
        patched = await client.patch(
            f"/families/{family}/events/{event_id}",
            json={f"recurrence_{ending}": 1 if ending == "count" else day.isoformat()},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
    if peer_reminder == "tomorrow":
        patched = await client.patch(
            f"/families/{family}/events/{peer_id}",
            json={
                "scheduled_for": (day + datetime.timedelta(days=1)).isoformat(),
                "reminder_days_before": 1,
            },
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
    await tick_reminders(now=now)
    first_dose = await client.post(
        f"/families/{family}/supplements/{supplement_id}/log",
        json={"taken_on": day.isoformat()},
        headers=_auth(token),
    )
    assert first_dose.status_code == 201, first_dose.text
    assert await _bell_event_ids(client, token, family) == {event_id, peer_id}
    async with db.SessionLocal() as session:
        notes = (await session.execute(select(Notification))).scalars().all()
        assert len(notes) == 2
        for note in notes:
            if str(note.event_id) == event_id or peer_reminder == "none":
                note.read_at = now - datetime.timedelta(hours=25)
        await session.flush()
        expired = await expire_stale_reminder_notifications(
            session, uuid.UUID(family), day, now=now
        )
        assert expired == (2 if peer_reminder == "none" else 1)
        await session.commit()
    remaining = {peer_id} if peer_reminder != "none" else set()
    assert await _bell_event_ids(client, token, family) == remaining
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert event.status == EventStatus.scheduled
        assert event.reminder_generated
        assert (
            await session.scalar(select(Notification.id).where(Notification.event_id == event.id))
            is None
        )

    bus = _capture_reminder_changes(monkeypatch)
    headers = {**_auth(token), "Idempotency-Key": "calendar-dose-slots-0001"}
    url = f"/families/{family}/events/{event_id}/resolve"
    body = await resolve_body(event_id)
    resolved = await client.post(url, json=body, headers=headers)
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == ("scheduled" if ending == "rolling" else "completed")
    after = {peer_id} if peer_reminder == "tomorrow" else set()
    assert await _bell_event_ids(client, token, family) == after
    expected_resources = ["events"]
    if peer_reminder == "today":
        expected_resources.append("notifications")
    expected_resources.append("supplements")
    assert bus.events == [(family, resource) for resource in expected_resources]
    assert _committed_before_first_publish(bus.log)

    for retry_headers in [headers] + ([_auth(token)] if ending != "rolling" else []):
        bus.events.clear()
        retry = await client.post(url, json=body, headers=retry_headers)
        assert retry.status_code == 200, retry.text
        assert retry.json() == resolved.json()
        assert (family, "notifications") not in bus.events
    intakes = await client.get(
        f"/families/{family}/supplement-intakes",
        params={"supplement_id": supplement_id},
        headers=_auth(token),
    )
    assert intakes.status_code == 200, intakes.text
    assert [i["taken_on"] for i in intakes.json()] == [day.isoformat()] * 2
    assert await _bell_event_ids(client, token, family) == after


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action",
    ["disarm", "paused", "stopped", "completed", "sync_disarmed", "course_end", "delete", "rearm"],
)
@pytest.mark.parametrize("has_reminder", [False, True])
async def test_treatment_reminder_changes_publish_to_other_bells(
    client, monkeypatch, tick_reminders, action, has_reminder
):
    import uuid

    import app.db as db
    from app.models.treatment import TreatmentCycle
    from tests.test_schedule import _enable_treatments_for_family
    from tests.test_treatment import _make

    token, family, member = await _ctx(client, "rt-treatment-reminder@example.com")
    await _enable_treatments_for_family(family)
    cycle = await _make(client, token, family, member, started_on=datetime.date.today().isoformat())
    url = f"/families/{family}/treatment-cycles/{cycle['id']}"
    armed = await client.post(f"{url}/reminders", headers=_auth(token))
    assert armed.status_code == 201, armed.text
    original_id = armed.json()["reminders_event_id"]
    if has_reminder:
        await tick_reminders()
    resolved = await client.post(
        f"/families/{family}/events/{original_id}/resolve",
        json=await resolve_body(original_id),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    current_id = resolved.json()["id"]
    assert current_id != original_id
    # Make the successor's reminder due now, so cleanup changes an actually visible bell.
    patched = await client.patch(
        f"/families/{family}/events/{current_id}",
        json={"reminder_days_before": 14},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    if has_reminder:
        await tick_reminders()
    assert await _bell_event_ids(client, token, family) == ({current_id} if has_reminder else set())
    if action == "sync_disarmed":
        async with db.SessionLocal() as session:
            stored = await session.get(TreatmentCycle, uuid.UUID(cycle["id"]))
            stored.reminders_armed = False
            await session.commit()
    bus = _capture_reminder_changes(monkeypatch)
    for attempt in range(1 if action == "delete" else 2):
        bus.events.clear()
        bus.log.clear()
        if action == "disarm":
            response = await client.delete(f"{url}/reminders", headers=_auth(token))
        elif action == "delete":
            response = await client.delete(url, headers=_auth(token))
        elif action == "rearm":
            response = await client.post(f"{url}/reminders", headers=_auth(token))
        else:
            body = (
                {
                    "cycles_planned": 1,
                    "started_on": (datetime.date.today() - datetime.timedelta(days=30)).isoformat(),
                }
                if action == "course_end"
                else {"cycle_length_days": 15}
                if action == "sync_disarmed"
                else {"status": action}
            )
            response = await client.patch(url, json=body, headers=_auth(token))
        assert response.status_code in {200, 204}, response.text
        assert ((family, "notifications") in bus.events) == (
            has_reminder and attempt == 0 and action != "rearm"
        )
        assert _committed_before_first_publish(bus.log)
        assert await _bell_event_ids(client, token, family) == (
            {current_id} if action == "rearm" and has_reminder else set()
        )


@pytest.mark.pg
@pytest.mark.asyncio
async def test_treatment_reminder_publication_on_postgres(pg_client, monkeypatch, tick_reminders):
    await test_treatment_reminder_changes_publish_to_other_bells(
        pg_client, monkeypatch, tick_reminders, "disarm", True
    )


@pytest.mark.asyncio
async def test_worker_propagation_publishes_shares_and_nudge_after_commit(client, monkeypatch):
    import app.db as appdb
    import app.worker.main as worker
    from app.deps import get_dispatcher
    from app.main import app

    a_token, a_unit, amy = await _ctx(client, "rt-amy@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "rt-bob@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Bob (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    amy_user_id = (await client.get("/me", headers=_auth(a_token))).json()["id"]

    # Enqueue-style dispatcher: the record POST leaves the fan-out to the worker job below.
    class _NoopDispatcher:
        async def propagate(self, *_a, **_k):
            return None

    previous = app.dependency_overrides.get(get_dispatcher)
    app.dependency_overrides[get_dispatcher] = lambda: _NoopDispatcher()
    try:
        record_id = await _log_hereditary(client, a_token, a_unit, amy)
    finally:
        app.dependency_overrides[get_dispatcher] = previous
    incoming = await client.get(f"/families/{b_unit}/shares/incoming", headers=_auth(b_token))
    assert incoming.json() == []

    bus = _Bus()
    monkeypatch.setattr(worker, "SessionLocal", appdb.SessionLocal)
    _track_commits(monkeypatch, bus)
    created = await worker.propagate_record_job(
        {"redis": bus, "job_try": 1}, a_unit, record_id, amy_user_id
    )

    assert created == 1
    assert {(b_unit, "shares"), (a_unit, "shares"), (b_unit, "notifications")} <= set(bus.events), (
        bus.events
    )
    assert _committed_before_first_publish(bus.log), bus.log


@pytest.mark.asyncio
async def test_link_confirm_and_remove_publish_links_and_tree_to_both_families(client):
    """Guard: pins _publish_links reaching BOTH families."""
    from app.deps import get_redis
    from app.main import app

    a_token, a_unit, _ = await _ctx(client, "rt-link-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "rt-link-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")

    bus = _Bus()
    app.dependency_overrides[get_redis] = lambda: bus
    try:
        link = await client.post(
            f"/connections/{conn_id}/links", json={"member_id": brother}, headers=_auth(a_token)
        )
        assert link.status_code == 201, link.text

        bus.events.clear()
        confirmed = await client.post(
            f"/links/{link.json()['id']}/confirm",
            json={"member_id": b_self},
            headers=_auth(b_token),
        )
        assert confirmed.status_code == 200, confirmed.text
        for fid in (a_unit, b_unit):
            assert (fid, "links") in bus.events
            assert (fid, "tree") in bus.events

        bus.events.clear()
        removed = await client.post(f"/links/{link.json()['id']}/remove", headers=_auth(a_token))
        assert removed.status_code == 200, removed.text
        for fid in (a_unit, b_unit):
            assert (fid, "links") in bus.events
            assert (fid, "tree") in bus.events
    finally:
        app.dependency_overrides.pop(get_redis, None)
