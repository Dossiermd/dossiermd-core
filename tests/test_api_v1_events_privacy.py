"""PAT calendar egress filters linked private resources before reading their content."""

import datetime
import uuid

import pytest

from app.api import schedule as schedule_api
from tests.event_helpers import resolve_body
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_schedule import _enable_treatments_for_family


def _date(days: int) -> str:
    return (datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=days)).isoformat()


async def _regimen(client, token, family, member, *, private):
    response = await client.post(
        f"/families/{family}/supplements",
        json={
            "member_id": member,
            "name": "Private medication" if private else "Public medication",
            "kind": "medication",
            "frequency": "daily",
            "reminder_times": ["08:00"],
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _record(client, token, family, member, *, private, title=None):
    response = await client.post(
        f"/families/{family}/records",
        json={
            "member_id": member,
            "record_type": "condition",
            "title": title or ("Private condition" if private else "Public condition"),
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _event(client, token, family, member, *, title, days, record=None):
    response = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "title": title,
            "scheduled_for": _date(days),
            "record_id": record,
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["supplement", "medication"])
async def test_pat_excludes_private_regimen_events_but_session_keeps_links(client, event_type):
    token, family, member = await _ctx(client, f"pat-private-{event_type}@example.com")
    private = await _regimen(client, token, family, member, private=True)
    public = await _regimen(client, token, family, member, private=False)
    if event_type == "medication":
        edited = await client.patch(
            f"/families/{family}/events/{private['reminder_event_id']}",
            json={"event_type": event_type},
            headers=_auth(token),
        )
        assert edited.status_code == 200, edited.text
    pat = await _mint(client, token, ["events:read", "supplements:read"])
    regimens = await client.get("/api/v1/supplements", headers=_auth(pat))
    assert regimens.status_code == 200, regimens.text
    assert {r["id"] for r in regimens.json()} == {public["id"]}

    events = await client.get("/api/v1/events", headers=_auth(pat))
    assert events.status_code == 200, events.text
    assert {e["id"] for e in events.json()} == {public["reminder_event_id"]}
    assert events.json()[0]["supplement_id"] is None
    assert private["id"] not in events.text
    assert "Private medication" not in events.text

    session_events = await client.get(f"/families/{family}/events", headers=_auth(token))
    by_id = {e["id"]: e for e in session_events.json()}
    assert by_id[private["reminder_event_id"]]["supplement_id"] == private["id"]
    assert by_id[private["reminder_event_id"]]["event_type"] == event_type
    assert by_id[public["reminder_event_id"]]["supplement_id"] == public["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_treatment_link_is_session_only_even_after_type_edit(client, private):
    import app.db as db
    from app.models.schedule import CalendarEvent, EventStatus
    from app.schemas import EventOut
    from app.services.hubs.glance import egress_event

    token, family, member = await _ctx(client, f"pat-treatment-link-{private}@example.com")
    await _enable_treatments_for_family(family)
    created = await client.post(
        f"/families/{family}/treatment-cycles",
        json={
            "member_id": member,
            "started_on": _date(0),
            "cycle_length_days": 7,
            "cycles_planned": 3,
            "regimen": "Synthetic treatment",
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    cycle_id = created.json()["id"]
    armed = await client.post(
        f"/families/{family}/treatment-cycles/{cycle_id}/reminders", headers=_auth(token)
    )
    assert armed.status_code == 201, armed.text
    event_id = armed.json()["reminders_event_id"]
    edited = await client.patch(
        f"/families/{family}/events/{event_id}",
        json={"event_type": "medication"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["treatment_cycle_id"] == cycle_id
    assert egress_event(EventOut.model_validate(edited.json())).treatment_cycle_id is None
    session_events = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert session_events.status_code == 200, session_events.text
    assert session_events.json()[0]["treatment_cycle_id"] == cycle_id

    pat = await _mint(client, token, ["events:read", "events:write"])
    public_events = await client.get("/api/v1/events", headers=_auth(pat))
    assert public_events.status_code == 200, public_events.text
    assert {e["id"] for e in public_events.json()} == (set() if private else {event_id})
    for event in public_events.json():
        assert event["treatment_cycle_id"] is None
        assert event["supplement_id"] is None
    assert cycle_id not in public_events.text

    # A create replay reads the stored row, which may have gained a link since creation.
    headers = {**_auth(pat), "Idempotency-Key": f"treatment-link-replay-{private}"}
    body = {"member_id": member, "title": "Visit", "scheduled_for": _date(2)}
    history = await client.post("/api/v1/events", json=body, headers=headers)
    assert history.status_code == 201, history.text
    assert history.json()["treatment_cycle_id"] is None
    async with db.SessionLocal() as session:
        stored = await session.get(CalendarEvent, uuid.UUID(history.json()["id"]))
        stored.status = EventStatus.completed
        stored.treatment_cycle_id = uuid.UUID(cycle_id)
        await session.commit()
    replay = await client.post("/api/v1/events", json=body, headers=headers)
    assert replay.status_code == (404 if private else 201), replay.text
    if not private:
        assert replay.json()["treatment_cycle_id"] is None
        assert replay.json()["supplement_id"] is None
    assert cycle_id not in replay.text


@pytest.mark.asyncio
async def test_pat_excludes_a_reminder_linked_to_another_familys_public_regimen(client):
    """Keep the family-scoped public-regimen check in the shared predicates."""
    import uuid

    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent

    token, family, member = await _ctx(client, "pat-event-foreign@example.com")
    other_token, other_family, other_member = await _ctx(client, "pat-regimen-foreign@example.com")
    regimen = await _regimen(client, other_token, other_family, other_member, private=False)
    event = await _event(client, token, family, member, title="Visit", days=1)
    async with SessionLocal() as session:
        stored = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        stored.supplement_id = uuid.UUID(regimen["id"])
        await session.commit()
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert response.json() == []


@pytest.mark.asyncio
async def test_pat_filters_private_links_before_limit_and_decryption(client, monkeypatch):
    token, family, member = await _ctx(client, "pat-event-limit@example.com")
    visible = [
        await _event(client, token, family, member, title="First visit", days=1),
        await _event(client, token, family, member, title="Second visit", days=2),
    ]
    record = await _record(client, token, family, member, private=True)
    hidden = await _event(
        client, token, family, member, title="Private record visit", days=20, record=record
    )
    regimen = await _regimen(client, token, family, member, private=True)
    edited = await client.patch(
        f"/families/{family}/events/{regimen['reminder_event_id']}",
        json={"event_type": "medication", "scheduled_for": _date(30)},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    pat = await _mint(client, token, ["events:read", "records:read"])
    records = await client.get("/api/v1/records", headers=_auth(pat))
    assert records.status_code == 200, records.text
    assert records.json() == []
    decrypted = []
    original = schedule_api.decrypt_event

    def capture(cipher, event):
        decrypted.append(str(event.id))
        return original(cipher, event)

    monkeypatch.setattr(schedule_api, "decrypt_event", capture)
    response = await client.get("/api/v1/events", params={"limit": 2}, headers=_auth(pat))
    assert response.status_code == 200, response.text
    assert [e["id"] for e in response.json()] == [e["id"] for e in visible]
    assert decrypted == [e["id"] for e in visible]
    assert hidden["id"] not in response.text
    assert "Private record visit" not in response.text
    assert record not in response.text


@pytest.mark.asyncio
async def test_pat_create_refuses_a_private_record_link_without_creating_event(client):
    token, family, member = await _ctx(client, "pat-event-create-private@example.com")
    record = await _record(client, token, family, member, private=True)
    pat = await _mint(client, token, ["events:write"])
    response = await client.post(
        "/api/v1/events",
        json={
            "member_id": member,
            "title": "Visit",
            "scheduled_for": _date(2),
            "record_id": record,
        },
        headers=_auth(pat),
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["message"] == "record not found"
    session_events = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert session_events.json() == []


@pytest.mark.asyncio
async def test_pat_create_replay_cannot_decrypt_a_record_that_became_private(client, monkeypatch):
    token, family, member = await _ctx(client, "pat-event-private-replay@example.com")
    record = await _record(client, token, family, member, private=False)
    pat = await _mint(client, token, ["events:write"])
    headers = {**_auth(pat), "Idempotency-Key": "event-private-replay-001"}
    body = {"member_id": member, "title": "Original visit", "scheduled_for": _date(2)}
    created = await client.post(
        "/api/v1/events", json={**body, "record_id": record}, headers=headers
    )
    assert created.status_code == 201, created.text
    assert created.json()["supplement_id"] is None
    changed = await client.patch(
        f"/families/{family}/records/{record}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    decrypted = []
    original = schedule_api.decrypt_event

    def capture(cipher, event):
        decrypted.append(str(event.id))
        return original(cipher, event)

    monkeypatch.setattr(schedule_api, "decrypt_event", capture)
    # Omitting the link from the retry must not bypass the stored event's privacy.
    response = await client.post("/api/v1/events", json=body, headers=headers)
    assert response.status_code == 404, response.text
    assert "Original visit" not in response.text
    assert decrypted == []


@pytest.mark.asyncio
async def test_pat_create_cannot_attach_a_supplement_id(client):
    token, family, member = await _ctx(client, "pat-event-no-regimen-create@example.com")
    regimen = await _regimen(client, token, family, member, private=True)
    pat = await _mint(client, token, ["events:write"])
    response = await client.post(
        "/api/v1/events",
        json={
            "member_id": member,
            "title": "Visit",
            "scheduled_for": _date(2),
            "supplement_id": regimen["id"],
        },
        headers=_auth(pat),
    )
    assert response.status_code == 201, response.text
    assert response.json()["supplement_id"] is None
    assert regimen["id"] not in response.text


async def _assert_recurring_private_link(client, link, outcome):
    import app.db as db
    from app.models.schedule import CalendarEvent

    token, family, member = await _ctx(client, f"pat-recurring-{link}-{outcome}@example.com")
    title = f"Private {link} visit"
    if link == "document_id":
        uploaded = await client.post(
            f"/families/{family}/documents",
            files={"file": ("private.txt", b"Synthetic private document", "text/plain")},
            data={"member_id": member, "exclude_from_processing": "true"},
            headers=_auth(token),
        )
        assert uploaded.status_code == 201, uploaded.text
        resource_id = uploaded.json()[0]["id"]
        event = await _event(client, token, family, member, title=title, days=0)
        patched = await client.patch(
            f"/families/{family}/events/{event['id']}",
            json={"recurrence_interval": 1, "recurrence_unit": "week", "recurrence_count": 3},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
        async with db.SessionLocal() as session:
            stored = await session.get(CalendarEvent, uuid.UUID(event["id"]))
            stored.document_id = uuid.UUID(resource_id)
            await session.commit()
    else:
        await _enable_treatments_for_family(family)
        cycle = await client.post(
            f"/families/{family}/treatment-cycles",
            json={
                "member_id": member,
                "started_on": _date(0),
                "cycle_length_days": 7,
                "cycles_planned": 3,
                "regimen": "Synthetic private regimen",
                "exclude_from_processing": True,
            },
            headers=_auth(token),
        )
        assert cycle.status_code == 201, cycle.text
        resource_id = cycle.json()["id"]
        armed = await client.post(
            f"/families/{family}/treatment-cycles/{resource_id}/reminders", headers=_auth(token)
        )
        assert armed.status_code == 201, armed.text
        event = {"id": armed.json()["reminders_event_id"]}
        patched = await client.patch(
            f"/families/{family}/events/{event['id']}",
            json={"title": title},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text

    visible = await _event(client, token, family, member, title="Public visit", days=1)
    pat = await _mint(client, token, ["events:read"])
    before = await client.get("/api/v1/events", headers=_auth(pat))
    assert before.status_code == 200, before.text
    assert {e["id"] for e in before.json()} == {visible["id"]}

    resolved = await client.post(
        f"/families/{family}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"], outcome),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    spawned = resolved.json()
    assert spawned["id"] != event["id"]
    assert spawned["status"] == "scheduled"
    assert spawned["recurrence_count"] == 2
    after = await client.get("/api/v1/events", headers=_auth(pat))
    assert after.status_code == 200, after.text
    assert {e["id"] for e in after.json()} == {visible["id"]}
    assert title not in after.text
    async with db.SessionLocal() as session:
        for event_id in (event["id"], spawned["id"]):
            stored = await session.get(CalendarEvent, uuid.UUID(event_id))
            assert getattr(stored, link) == uuid.UUID(resource_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["document_id", "treatment_cycle_id"])
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "missed"])
async def test_pat_keeps_recurring_private_links_hidden(client, link, outcome):
    await _assert_recurring_private_link(client, link, outcome)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_pat_keeps_recurring_private_treatment_hidden_on_postgres(pg_client):
    await _assert_recurring_private_link(pg_client, "treatment_cycle_id", "completed")


@pytest.mark.asyncio
async def test_pat_cannot_opt_into_session_search(client, monkeypatch):
    import app.services.supplement as supplement_service
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    for target in [case.own_id, case.public_id]:
        response = await client.patch(
            f"/families/{case.family}/supplements/{target}",
            headers=_auth(case.token),
            json={"reminder_times": ["08:00"]},
        )
        assert response.status_code == 200
    own_search = await case.search(client, include=True)
    assert own_search.status_code == 200
    assert case.own_id in {hit["id"] for hit in own_search.json()["hits"]}
    pat = await _mint(client, case.token, ["supplements:read", "events:read"])
    original_supplement = supplement_service.decrypt_payload
    original_event = schedule_api.decrypt_event
    decrypted = []

    def public_supplement_only(cipher, row):
        assert str(row.id) not in {case.own_id, case.other_id}
        decrypted.append(str(row.id))
        return original_supplement(cipher, row)

    def public_event_only(cipher, row):
        assert str(row.supplement_id) not in {case.own_id, case.other_id}
        return original_event(cipher, row)

    monkeypatch.setattr(supplement_service, "decrypt_payload", public_supplement_only)
    monkeypatch.setattr(schedule_api, "decrypt_event", public_event_only)
    refused = await case.search(client, token=pat, include=True)
    assert refused.status_code == 401
    assert decrypted == []
    for path in ["supplements", "events"]:
        response = await client.get(
            f"/api/v1/{path}", headers=_auth(pat), params={"include_own_private_regimen": "true"}
        )
        assert response.status_code == 200, response.text
        assert "Zinnia sentinel self" not in response.text
        assert "Zinnia sentinel other" not in response.text
        assert "Zinnia sentinel public" in response.text
    assert case.public_id in decrypted


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["medication", "supplement"])
async def test_named_search_never_enriches_pat_or_ha_contract(client, monkeypatch, kind):
    from tests.regimen_search_cases import (
        assert_private_absent,
        forbid_private_decrypt,
        make_egress_case,
    )

    case = await make_egress_case(client, kind=kind)
    pat = await _mint(client, case.token, ["events:read", "supplements:read"])
    attempts = forbid_private_decrypt(monkeypatch, case)
    # These are the same v1 endpoints consumed by Home Assistant.
    for endpoint in ("supplements", "events"):
        response = await client.get(f"/api/v1/{endpoint}", headers=_auth(pat))
        assert response.status_code == 200, response.text
        assert "Zinnia sentinel public" in response.text
        assert_private_absent(response.text)
        assert case.own_id not in response.text
        if endpoint == "events":
            assert all(row["supplement_id"] is None for row in response.json())
    assert attempts == []


@pytest.mark.asyncio
async def test_session_events_carry_the_effective_private_flag(client):
    """Glanceable surfaces (widgets, the watch) need one server-side answer for "is this event
    private": its own marker OR a private linked record, supplement, treatment or document."""
    from sqlalchemy import update

    from app import db
    from app.models.schedule import CalendarEvent

    token, family, member = await _ctx(client, "i03-effective-private@example.com")
    private_record = await _record(client, token, family, member, private=True)
    public_record = await _record(client, token, family, member, private=False)
    linked = await _event(
        client, token, family, member, title="PrEP follow-up", days=3, record=private_record
    )
    public = await _event(
        client, token, family, member, title="Check-up", days=4, record=public_record
    )
    marked = await _event(client, token, family, member, title="Marked", days=5)
    regimen = await _regimen(client, token, family, member, private=True)
    async with db.SessionLocal() as session:
        await session.execute(
            update(CalendarEvent)
            .where(CalendarEvent.id == uuid.UUID(marked["id"]))
            .values(exclude_from_processing=True)
        )
        await session.commit()

    assert linked["effective_private"] is True  # the create response says so too
    assert public["effective_private"] is False
    listed = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    flags = {e["id"]: e["effective_private"] for e in listed.json()}
    assert flags[linked["id"]] is True
    assert flags[public["id"]] is False
    assert flags[marked["id"]] is True
    assert flags[regimen["reminder_event_id"]] is True
    edited = await client.patch(
        f"/families/{family}/events/{public['id']}", json={"title": "Moved"}, headers=_auth(token)
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["effective_private"] is False
    # Making the linked record private flips its event on the next read.
    flipped = await client.patch(
        f"/families/{family}/records/{public_record}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert flipped.status_code == 200, flipped.text
    listed = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert {e["id"]: e["effective_private"] for e in listed.json()}[public["id"]] is True
