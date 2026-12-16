"""Record deletion preserves the privacy of retained linked calendar events."""

import uuid

import pytest
from pydantic import TypeAdapter

from app import db
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.schemas.hubs import HubWindow, Tile
from app.services.hubs.resolve import resolve_tiles
from app.services.records import delete_record
from tests.hub_helpers import resolve_ctx
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_api_v1_events_privacy import _event, _record


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [True, False])
async def test_deleted_record_events_keep_privacy_in_pat_and_hub_egress(client, private):
    token, family, member = await _ctx(client, f"delete-record-{private}@example.com")
    record = await _record(client, token, family, member, private=private)
    event = await _event(
        client,
        token,
        family,
        member,
        title="Synthetic retained appointment",
        days=1,
        record=record,
    )
    history = await _event(
        client,
        token,
        family,
        member,
        title="Synthetic historical appointment",
        days=-1,
        record=record,
    )
    deleted = await client.delete(f"/families/{family}/records/{record}", headers=_auth(token))
    assert deleted.status_code == 204, deleted.text
    pat = await _mint(client, token, ["events:read"])
    response = await client.get("/api/v1/events", headers=_auth(pat))
    assert response.status_code == 200, response.text
    expected = set() if private else {event["id"], history["id"]}
    assert {e["id"] for e in response.json()} == expected
    tiles = TypeAdapter(list[Tile]).validate_python([{"id": "a", "kind": "appointments"}])
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(member), mode="egress") as context:
        hub = await resolve_tiles(context, tiles, HubWindow(preset="30d"))
    assert {str(e.id) for e in hub.tiles[0].events} == (set() if private else {event["id"]})
    response = await client.get(f"/families/{family}/events", headers=_auth(token))
    assert response.status_code == 200, response.text
    assert {e["id"] for e in response.json()} == {event["id"], history["id"]}
    assert all(e["record_id"] is None for e in response.json())
    assert all(e["exclude_from_processing"] is private for e in response.json())


@pytest.mark.asyncio
async def test_private_record_delete_and_event_marker_roll_back_together(client):
    token, family, member = await _ctx(client, "delete-record-rollback@example.com")
    record = await _record(client, token, family, member, private=True)
    event = await _event(
        client,
        token,
        family,
        member,
        title="Synthetic retained appointment",
        days=1,
        record=record,
    )
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, uuid.UUID(record))
        await delete_record(session, row)
        await session.flush()
        linked = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        assert linked.record_id is None
        assert linked.exclude_from_processing
        await session.rollback()
    async with db.SessionLocal() as session:
        assert await session.get(MedicalRecord, uuid.UUID(record)) is not None
        linked = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        assert linked.record_id == uuid.UUID(record)
        assert not linked.exclude_from_processing
