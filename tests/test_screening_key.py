"""An event counts as a screening only when the person said which one it is."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest
from pydantic import TypeAdapter

import app.db as db
from app.models.schedule import CalendarEvent
from app.schemas.hubs import HubWindow, Tile
from app.services.hubs.resolve import resolve_tiles
from app.services.hubs.screening import SCREENINGS
from tests.event_helpers import resolve_body
from tests.hub_helpers import resolve_ctx
from tests.recent_auth_cases import proof_headers
from tests.test_schedule import _auth, _ctx, _date

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "screening_events_v1.json").read_text())[
    "events"
]


async def _create(client, token, family, member, **fields):
    created = await client.post(
        f"/families/{family}/events",
        json={"member_id": member, "scheduled_for": _date(0), "title": "Visit", **fields},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    return created.json()


@pytest.mark.asyncio
async def test_only_a_chosen_screening_counts(client):
    token, family, member = await _ctx(client, "screening-vectors@example.com")
    for case in FIXTURE:
        fields = {k: case[k] for k in ("event_type", "title", "screening_key")}
        await _create(client, token, family, member, **fields)
    tiles = TypeAdapter(list[Tile]).validate_python(
        [{"id": key, "kind": "screening", "keys": [key]} for key in SCREENINGS]
    )
    async with resolve_ctx(uuid.UUID(family), uuid.UUID(member), mode="archive") as c:
        out = await resolve_tiles(c, tiles, HubWindow(preset="30d"))
    counted = {(tile.tile_id, e.title) for tile in out.tiles for e in tile.events}
    assert counted == {(key, case["title"]) for case in FIXTURE for key in case["counts_for"]}


@pytest.mark.asyncio
async def test_the_choice_is_editable_and_only_a_screening_keeps_it(client):
    token, family, member = await _ctx(client, "screening-edit@example.com")
    event = await _create(
        client, token, family, member, event_type="screening", screening_key="mammogram"
    )
    assert event["screening_key"] == "mammogram"
    url = f"/families/{family}/events/{event['id']}"

    async def patch(**body):
        r = await client.patch(url, json=body, headers=_auth(token))
        assert r.status_code == 200, r.text
        listed = (await client.get(f"/families/{family}/events", headers=_auth(token))).json()
        assert listed[0]["screening_key"] == r.json()["screening_key"]
        assert listed[0]["title"] == r.json()["title"]
        return r.json()["screening_key"]

    assert await patch(title="Renamed") == "mammogram"
    assert await patch(screening_key="eye_test") == "eye_test"
    assert await patch(screening_key=None) is None
    assert await patch(screening_key="eye_test") == "eye_test"
    # Another type drops it for good.
    assert await patch(event_type="appointment") is None
    assert await patch(event_type="screening") is None

    visit = await _create(
        client, token, family, member, event_type="appointment", screening_key="mammogram"
    )
    assert visit["screening_key"] is None


@pytest.mark.asyncio
async def test_an_unknown_screening_is_refused(client):
    token, family, member = await _ctx(client, "screening-unknown@example.com")
    refused = await client.post(
        f"/families/{family}/events",
        json={
            "member_id": member,
            "scheduled_for": _date(0),
            "title": "Visit",
            "event_type": "screening",
            "screening_key": "not_a_screening",
        },
        headers=_auth(token),
    )
    assert refused.status_code == 422


@pytest.mark.asyncio
async def test_the_next_occurrence_and_an_archive_copy_keep_the_choice(client):
    token, family, member = await _ctx(client, "screening-carry@example.com")
    event = await _create(
        client,
        token,
        family,
        member,
        event_type="screening",
        screening_key="bowel_screening",
        recurrence_interval=2,
        recurrence_unit="year",
    )
    done = await client.post(
        f"/families/{family}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"]),
        headers=_auth(token),
    )
    assert done.status_code == 200, done.text
    assert done.json()["id"] != event["id"]
    assert done.json()["screening_key"] == "bowel_screening"

    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        rows = json.loads(z.read("data/events.json"))
    assert [r["screening_key"] for r in rows] == ["bowel_screening"] * 2
    token2, family2, _ = await _ctx(client, "screening-carry-copy@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    copies = (await client.get(f"/families/{family2}/events", headers=_auth(token2))).json()
    assert [e["screening_key"] for e in copies] == ["bowel_screening"] * 2


@pytest.mark.asyncio
async def test_the_server_stores_the_choice_only_sealed(client):
    token, family, member = await _ctx(client, "screening-sealed@example.com")
    event = await _create(
        client, token, family, member, event_type="screening", screening_key="psa_discussion"
    )
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        assert row is not None
        stored = {c.key: getattr(row, c.key) for c in CalendarEvent.__table__.columns}
    assert "psa_discussion" not in repr(stored)
    assert row.scheduled_for == datetime.date.fromisoformat(event["scheduled_for"])
