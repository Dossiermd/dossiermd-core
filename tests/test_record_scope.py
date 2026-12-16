"""An event's record link is family-scoped at both entry points and the service."""

import datetime
import uuid

import pytest
from fastapi import HTTPException

from app import db
from app.models.schedule import EventType
from app.security.principal import Principal
from app.services.schedule import EventContent, create_event
from tests.erasure_helpers import _add_member
from tests.test_api_v1 import _auth, _ctx, _mint
from tests.test_api_v1_events_privacy import _record


async def _assert_record_scope(client, surface):
    token, family, member = await _ctx(client, f"scope-{uuid.uuid4()}@example.com")
    other_token, other_family, other_member = await _ctx(
        client, f"other-{uuid.uuid4()}@example.com"
    )
    foreign = await _record(client, other_token, other_family, other_member, private=False)
    person = (await _add_member(client, token, family, "Synthetic other person"))["id"]
    local = await _record(client, token, family, person, private=False)
    auth = _auth(token if surface == "session" else await _mint(client, token, ["events:write"]))
    url = f"/families/{family}/events" if surface == "session" else "/api/v1/events"
    body = {"member_id": member, "title": "Synthetic appointment", "scheduled_for": "2026-10-15"}
    foreign_response = await client.post(url, headers=auth, json={**body, "record_id": foreign})
    missing_response = await client.post(
        url, headers=auth, json={**body, "record_id": str(uuid.uuid4())}
    )
    assert foreign_response.status_code == missing_response.status_code == 404
    assert foreign_response.json() == missing_response.json()
    assert foreign_response.content == missing_response.content
    expected = (
        {"detail": "record not found"}
        if surface == "session"
        else {"error": {"code": "not_found", "message": "record not found"}}
    )
    assert foreign_response.json() == expected
    response = await client.post(url, headers=auth, json={**body, "record_id": local})
    assert response.status_code == 201, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["session", "v1"])
async def test_record_links_are_family_scoped(client, surface):
    await _assert_record_scope(client, surface)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["session", "v1"])
async def test_record_links_are_family_scoped_pg(pg_client, surface):
    await _assert_record_scope(pg_client, surface)


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", [False, True], ids=["missing", "foreign"])
async def test_create_service_checks_record_family(client, foreign):
    _, family, member = await _ctx(client, f"service-{uuid.uuid4()}@example.com")
    record_id = uuid.uuid4()
    if foreign:
        token, other_family, other_member = await _ctx(client, f"source-{uuid.uuid4()}@example.com")
        record_id = uuid.UUID(
            await _record(client, token, other_family, other_member, private=False)
        )
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await create_event(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                event_type=EventType.appointment,
                scheduled_for=datetime.date(2026, 10, 15),
                scheduled_time=None,
                content=EventContent(title="Synthetic appointment", notes=None, location=None),
                recurrence_interval=None,
                recurrence_unit=None,
                reminder_days_before=1,
                record_id=record_id,
                principal=Principal.worker("test"),
            )
        assert error.value.status_code == 404
        assert error.value.detail == "record not found"
