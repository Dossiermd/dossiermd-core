"""Final-review regressions for source deletion, periods, infusions and local dates."""

import datetime
import uuid

import pytest
from sqlalchemy import event, update

from app import db
from app.models.schedule import CalendarEvent
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement, SupplementSpan
from tests.event_helpers import resolve_body
from tests.recent_auth_cases import proof_headers
from tests.test_api_v1 import _auth, _ctx
from tests.test_bulk_delete_privacy import _assert_visibility, _linked_source
from tests.test_departure_history import _rewrite_periods
from tests.test_regimen_history import _clock, _stored_spans, _three_periods
from tests.test_schedule import _enable_treatments_for_family
from tests.test_treatment import (
    TODAY,
    _client_course_body,
    _day,
    _events,
    _make,
    _resolved_infusion_date,
    _web_edit_body,
)
from tests.test_treatment import treatment_clock as treatment_clock


async def _assert_delete(client, source, private):
    token, family, member = await _ctx(client, f"delete-{uuid.uuid4()}@example.com")
    resource, linked = await _linked_source(client, token, family, member, member, source, private)
    other_token, other_family, other_member = await _ctx(
        client, f"other-{uuid.uuid4()}@example.com"
    )
    _, foreign = await _linked_source(
        client, other_token, other_family, other_member, other_member, source, False
    )
    # A legacy foreign link must not let this family's marker UPDATE touch that row.
    key = "record_id" if source == "record" else "document_id"
    async with db.SessionLocal() as session:
        stored = await session.get(CalendarEvent, uuid.UUID(foreign))
        setattr(stored, key, uuid.UUID(resource))
        await session.commit()
    updates = []
    engine = db.SessionLocal.kw["bind"].sync_engine

    def capture(connection, cursor, statement, parameters, context, executemany):
        text = statement.lstrip().lower()
        # A title sealed for the family is filed under its key by the first request that has it.
        if text.startswith("update calendar_events") and "title_ciphertext" not in text:
            updates.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        path = "records" if source == "record" else "documents"
        response = await client.delete(
            f"/families/{family}/{path}/{resource}", headers=_auth(token)
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 204, response.text
    # A private document is retired first (retire_source_egress latches its linked events) and
    # then preserve_linked_event_privacy marks the locked cohort: two set-based statements, never
    # one per event. A record has only the second.
    assert len(updates) == int(private) * (2 if source == "document" else 1)
    if private:
        # Observe the database statement: no per-event correlated source lookup.
        assert "SELECT" not in updates[0].upper()
        assert "calendar_events.family_id" in updates[0]
        if engine.dialect.name == "postgresql":
            # The marker UPDATE is the LAST statement (a document's retirement runs first, on IN).
            assert "ANY" in updates[-1]
    await _assert_visibility(client, token, family, member, linked, private)
    async with db.SessionLocal() as session:
        stored = await session.get(CalendarEvent, uuid.UUID(foreign))
        assert stored.exclude_from_processing is False


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("private", [False, True], ids=["public", "private"])
async def test_delete_updates_only_private_sources_in_the_locked_family(client, source, private):
    await _assert_delete(client, source, private)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("private", [False, True], ids=["public", "private"])
async def test_delete_updates_only_private_sources_in_the_locked_family_pg(
    pg_client, source, private
):
    await _assert_delete(pg_client, source, private)


REACTIVATIONS = [
    {},
    {"started_on": "2026-10-22"},
    {"ended_on": None},
    {"started_on": "2026-10-22", "ended_on": None},
    {"started_on": "2026-10-22", "ended_on": "2026-10-29", "is_course": True},
]


async def _assert_reactivation(client, monkeypatch, fields):
    token, _, sid, url, _ = await _three_periods(
        client, monkeypatch, f"tied-resume-{uuid.uuid4()}@example.com"
    )
    _clock(monkeypatch, "2026-10-20")
    # An explicit null leaves the end unset, so the tied periods stay unclear.
    paused = await client.patch(url, headers=_auth(token), json={"active": False, "ended_on": None})
    assert paused.status_code == 200, paused.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(SupplementSpan)
            .where(SupplementSpan.supplement_id == uuid.UUID(sid))
            .values(created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    before = await _stored_spans(sid)
    refused = await client.patch(
        url, headers=_auth(token), json={"started_on": None, "notes": "Must not be saved"}
    )
    assert refused.status_code == 409, refused.text
    assert await _stored_spans(sid) == before
    async with db.SessionLocal() as session:
        assert (await session.get(Supplement, uuid.UUID(sid))).active is False
    _clock(monkeypatch, "2026-10-21")
    resumed = await client.patch(url, headers=_auth(token), json={"active": True, **fields})
    assert resumed.status_code == 200, resumed.text
    after = await _stored_spans(sid)
    assert {key: after[key] for key in before} == before
    assert len(after) == len(before) + 1
    [new] = [dates for key, dates in after.items() if key not in before]
    assert new == (fields.get("started_on", "2026-10-21"), fields.get("ended_on"))
    assert resumed.json()["active"] is True
    assert resumed.json()["ended_on"] == fields.get("ended_on")
    if fields.get("ended_on") is not None:
        cleared = await client.patch(url, headers=_auth(token), json={"ended_on": None})
        assert cleared.status_code == 200, cleared.text
        after = await _stored_spans(sid)
        assert {key: after[key] for key in before} == before
        assert len(after) == len(before) + 1
    assert sum(end is None for _, end in after.values()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", REACTIVATIONS)
async def test_reactivate_tied_paused_history_opens_only_a_new_period(client, monkeypatch, fields):
    await _assert_reactivation(client, monkeypatch, fields)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("fields", REACTIVATIONS)
async def test_reactivate_tied_paused_history_opens_only_a_new_period_pg(
    pg_client, monkeypatch, fields
):
    await _assert_reactivation(pg_client, monkeypatch, fields)


async def _assert_legacy_reactivation(client, monkeypatch, fields):
    token, family, member = await _ctx(client, f"old-period-{uuid.uuid4()}@example.com")
    _clock(monkeypatch, "2026-01-01")
    created = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic legacy regimen", "started_on": "2026-01-01"},
    )
    assert created.status_code == 201, created.text
    _clock(monkeypatch, "2026-03-01")
    paused = await client.patch(
        f"/families/{family}/supplements/{created.json()['id']}",
        headers=_auth(token),
        json={"active": False, "is_course": True, "ended_on": "2026-03-01"},
    )
    assert paused.status_code == 200, paused.text
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    # Archives written before period history existed carry only the summary dates.
    blob = _rewrite_periods(archive.content, lambda row: row.update(spans=[]))
    token, destination, _ = await _ctx(client, f"old-dest-{uuid.uuid4()}@example.com")
    imported = await client.post(
        f"/families/{destination}/archive/import",
        headers=_auth(token),
        files={"file": ("legacy.zip", blob, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    supplements = await client.get(
        f"/families/{destination}/supplements",
        headers=_auth(token),
        params={"include_inactive": True},
    )
    assert supplements.status_code == 200, supplements.text
    [supp] = supplements.json()
    assert supp["spans"] == []
    _clock(monkeypatch, "2026-10-21")
    resumed = await client.patch(
        f"/families/{destination}/supplements/{supp['id']}",
        headers=_auth(token),
        json={"active": True, **fields},
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["spans"] == [
        {"started_on": "2026-01-01", "ended_on": "2026-03-01"},
        {"started_on": fields.get("started_on", "2026-10-21"), "ended_on": None},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{}, {"started_on": "2026-10-22", "ended_on": None}])
async def test_reactivation_keeps_legacy_summary_only_history(client, monkeypatch, fields):
    await _assert_legacy_reactivation(client, monkeypatch, fields)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{}, {"started_on": "2026-10-22", "ended_on": None}])
async def test_reactivation_keeps_legacy_summary_only_history_pg(pg_client, monkeypatch, fields):
    await _assert_legacy_reactivation(pg_client, monkeypatch, fields)


async def _assert_delayed_infusions(client, monkeypatch, tick_reminders, days, full_body):
    token, family, member = await _ctx(client, f"shift-course-{uuid.uuid4()}@example.com")
    await _enable_treatments_for_family(family)
    cycle = await _make(
        client, token, family, member, started_on=_day(0), cycle_length_days=7, cycles_planned=3
    )
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    [original] = await _events(client, token, family)
    body = (
        _web_edit_body(original, scheduled_for=_day(days))
        if full_body
        else {"scheduled_for": _day(days)}
    )
    moved = await client.patch(
        f"/families/{family}/events/{original['id']}", headers=_auth(token), json=body
    )
    assert moved.status_code == 200, moved.text
    end = _day(14 + max(days, 0))
    assert moved.json()["recurrence_count"] == 3
    assert moved.json()["recurrence_until"] == end
    # Unchanged course schedule values carried by client forms must preserve the move.
    for change in (
        {"notes": "Synthetic correction"},
        {"regimen": "Synthetic revised name"},
        {"exclude_from_processing": True},
    ):
        edited = await client.patch(
            f"/families/{family}/treatment-cycles/{cycle['id']}",
            headers=_auth(token),
            json=_client_course_body(cycle, **change),
        )
        assert edited.status_code == 200, edited.text
        cycle = edited.json()
        [stored] = await _events(client, token, family)
        assert stored["scheduled_for"] == _day(days)
        assert stored["recurrence_count"] == 3
        assert stored["recurrence_until"] == end
    for index in range(3):
        offset = days + 7 * index
        now = datetime.datetime.combine(
            TODAY + datetime.timedelta(days=offset), datetime.time(12), tzinfo=datetime.UTC
        )
        monkeypatch.setattr("app.api.schedule._today", lambda instant=now: instant.date())
        monkeypatch.setattr("app.api.schedule._now", lambda instant=now: instant)
        [live] = [e for e in await _events(client, token, family) if e["status"] == "scheduled"]
        assert live["scheduled_for"] == _day(offset)
        assert live["recurrence_count"] == 3 - index
        assert live["recurrence_until"] == end
        await tick_reminders(now)
        notifications = await client.get(f"/families/{family}/notifications", headers=_auth(token))
        assert live["id"] in {n["event_id"] for n in notifications.json()}
        resolved = await client.post(
            f"/families/{family}/events/{live['id']}/resolve",
            headers=_auth(token),
            json=await resolve_body(live["id"]),
        )
        assert resolved.status_code == 200, resolved.text
    events = await _events(client, token, family)
    assert len(events) == 3
    assert all(e["status"] == "completed" for e in events)


@pytest.mark.asyncio
@pytest.mark.usefixtures("treatment_clock")
@pytest.mark.parametrize("days,full_body", [(2, True), (2, False), (10, True), (-2, False)])
async def test_infusion_move_preserves_every_remaining_reminder(
    client, monkeypatch, tick_reminders, days, full_body
):
    await _assert_delayed_infusions(client, monkeypatch, tick_reminders, days, full_body)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.usefixtures("treatment_clock")
@pytest.mark.parametrize("days,full_body", [(2, True), (2, False), (10, True), (-2, False)])
async def test_infusion_move_preserves_every_remaining_reminder_pg(
    pg_client, monkeypatch, tick_reminders, days, full_body
):
    await _assert_delayed_infusions(pg_client, monkeypatch, tick_reminders, days, full_body)


async def _assert_move_conflict(client, days):
    token, family, member = await _ctx(client, f"collision-{uuid.uuid4()}@example.com")
    await _enable_treatments_for_family(family)
    cycle = await _make(
        client, token, family, member, started_on=_day(0), cycle_length_days=7, cycles_planned=3
    )
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    await _resolved_infusion_date(client, token, family, member, cycle["id"], 9)
    before = await _events(client, token, family)
    [live] = [e for e in before if e["status"] == "scheduled"]
    response = await client.patch(
        f"/families/{family}/events/{live['id']}",
        headers=_auth(token),
        json={"scheduled_for": _day(days), "notes": "Must not be saved"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "This date would skip remaining infusion reminders. Choose another date."
    )
    assert await _events(client, token, family) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [2, -5])
@pytest.mark.usefixtures("treatment_clock")
async def test_infusion_move_cannot_silently_drop_dates_that_overlap_history(client, days):
    await _assert_move_conflict(client, days)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("days", [2, -5])
@pytest.mark.usefixtures("treatment_clock")
async def test_infusion_move_cannot_silently_drop_dates_that_overlap_history_pg(pg_client, days):
    await _assert_move_conflict(pg_client, days)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["lab-create", "lab-edit", "pregnancy"])
@pytest.mark.parametrize("days", [1, 2])
async def test_local_date_today_accepts_only_one_day_of_slack(client, path, days):
    token, family, member = await _ctx(client, f"local-date-{uuid.uuid4()}@example.com")
    today = datetime.date.today()
    value = (today + datetime.timedelta(days=days)).isoformat()
    if path == "pregnancy":
        response = await client.post(
            f"/families/{family}/pregnancies",
            headers=_auth(token),
            json={"member_id": member, "last_period_date": value},
        )
        key = "last_period_date"
    else:
        body = {
            "member_id": member,
            "panel_type": "custom",
            "panel_name": "Synthetic panel",
            "collected_on": value if path == "lab-create" else today.isoformat(),
            "results": [],
        }
        response = await client.post(
            f"/families/{family}/lab-panels", headers=_auth(token), json=body
        )
        if path == "lab-edit":
            assert response.status_code == 201, response.text
            response = await client.patch(
                f"/families/{family}/lab-panels/{response.json()['id']}",
                headers=_auth(token),
                json={"collected_on": value},
            )
        key = "collected_on"
    expected = (200 if path == "lab-edit" else 201) if days == 1 else 422
    assert response.status_code == expected, response.text
    if days == 1:
        assert response.json()[key] == value
    else:
        assert "cannot be in the future" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [1, 2])
async def test_voice_sleep_accepts_only_one_day_of_local_date_slack(client, days):
    token, family, member = await _ctx(client, f"voice-date-{uuid.uuid4()}@example.com")
    value = datetime.date.today() + datetime.timedelta(days=days)
    response = await client.post(
        f"/families/{family}/voice-intent/apply",
        headers=_auth(token),
        json={
            "kind": "sleep",
            "member_id": member,
            "duration_min": 420,
            "night_of": value.isoformat(),
        },
    )
    assert response.status_code == (200 if days == 1 else 422), response.text
    if days == 1:
        async with db.SessionLocal() as session:
            entry = await session.get(SleepEntry, uuid.UUID(response.json()["created_id"]))
            assert entry.night_of == value
    else:
        assert response.json()["detail"] == "that night is out of range"


async def _assert_treatment_recurrence_is_server_owned(client, monkeypatch, outcome, delay):
    token, family, member = await _ctx(client, f"owned-series-{uuid.uuid4()}@example.com")
    await _enable_treatments_for_family(family)
    cycle = await _make(
        client, token, family, member, started_on=_day(0), cycle_length_days=7, cycles_planned=3
    )
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle['id']}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    [live] = await _events(client, token, family)
    if delay:
        moved = await client.patch(
            f"/families/{family}/events/{live['id']}",
            headers=_auth(token),
            json=_web_edit_body(live, scheduled_for=_day(delay)),
        )
        assert moved.status_code == 200, moved.text
        live = moved.json()
        assert live["recurrence_until"] == _day(14 + delay)
    if outcome != "scheduled":
        for index in range(3):
            day = TODAY + datetime.timedelta(days=delay + 7 * index)
            monkeypatch.setattr("app.api.schedule._today", lambda on=day: on)
            resolved = await client.post(
                f"/families/{family}/events/{live['id']}/resolve",
                headers=_auth(token),
                json=await resolve_body(live["id"], outcome if index == 2 else "completed"),
            )
            assert resolved.status_code == 200, resolved.text
            live = resolved.json()
        assert live["status"] == outcome
        assert not [e for e in await _events(client, token, family) if e["status"] == "scheduled"]
    fields = (
        "recurrence_interval",
        "recurrence_unit",
        "recurrence_weekdays",
        "recurrence_until",
        "recurrence_count",
    )
    stored = {field: live[field] for field in fields}
    url = f"/families/{family}/events/{live['id']}"
    # The actual editor's on-date payload sends the requested end and clears the count.
    body = _web_edit_body(live, recurrence_until=_day(100), notes="Synthetic history correction")
    assert body["recurrence_count"] is None
    edited = await client.patch(url, headers=_auth(token), json=body)
    assert edited.status_code == 200, edited.text
    assert edited.json()["notes"] == "Synthetic history correction"
    reopened = await client.patch(url, headers=_auth(token), json={"status": "scheduled"})
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["recurrence_count"] == (3 if outcome == "scheduled" else 1)
    assert reopened.json()["recurrence_until"] == _day(14 + delay)
    assert {field: edited.json()[field] for field in fields} == stored
    assert {field: reopened.json()[field] for field in fields} == stored
    # All five fields are server-owned, including edits that change the interval/unit.
    changed = await client.patch(
        url,
        headers=_auth(token),
        json=_web_edit_body(
            reopened.json(),
            status=outcome,
            recurrence_interval=1,
            recurrence_unit="week",
            recurrence_weekdays="0,2",
            recurrence_until=_day(100),
        ),
    )
    assert changed.status_code == 200, changed.text
    assert {field: changed.json()[field] for field in fields} == stored
    reopened = await client.patch(
        url,
        headers=_auth(token),
        json=_web_edit_body(changed.json(), status="scheduled", recurrence_until=_day(100)),
    )
    assert reopened.status_code == 200, reopened.text
    assert {field: reopened.json()[field] for field in fields} == stored
    final = await client.post(
        f"{url}/resolve", json=await resolve_body(url.rsplit("/", 1)[1]), headers=_auth(token)
    )
    assert final.status_code == 200, final.text
    if outcome == "scheduled":
        assert final.json()["scheduled_for"] == _day(delay + 7)
        assert final.json()["recurrence_count"] == 2
        assert final.json()["recurrence_until"] == _day(delay + 14)
    else:
        assert final.json()["status"] == "completed"
        assert not [e for e in await _events(client, token, family) if e["status"] == "scheduled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["scheduled", "completed", "cancelled", "missed"])
@pytest.mark.parametrize("delay", [0, 2], ids=["course-grid", "shifted-series"])
@pytest.mark.usefixtures("treatment_clock")
async def test_linked_infusion_edits_cannot_replace_the_server_recurrence(
    client, monkeypatch, outcome, delay
):
    await _assert_treatment_recurrence_is_server_owned(client, monkeypatch, outcome, delay)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["scheduled", "completed", "cancelled", "missed"])
@pytest.mark.parametrize("delay", [0, 2], ids=["course-grid", "shifted-series"])
@pytest.mark.usefixtures("treatment_clock")
async def test_linked_infusion_edits_cannot_replace_the_server_recurrence_pg(
    pg_client, monkeypatch, outcome, delay
):
    await _assert_treatment_recurrence_is_server_owned(pg_client, monkeypatch, outcome, delay)
