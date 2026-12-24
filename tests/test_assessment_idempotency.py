"""A lost assessment response must replay the same encrypted result, not create another."""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as db
from app.main import app
from app.models.assessment import Assessment
from tests.device_transport import DeviceTransport
from tests.test_assessments import _auth, _ctx


def _body(member_id: str) -> dict:
    return {
        "member_id": member_id,
        "questionnaire_key": "mrc",
        "taken_on": "2026-10-13",
        "answers": {"q1": 2},
        "notes": "Synthetic questionnaire note",
    }


async def _rows(family_id: str) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(Assessment)
            .where(Assessment.family_id == uuid.UUID(family_id))
        )


class LostResponse(httpx.AsyncBaseTransport):
    def __init__(self, client):
        self.inner = DeviceTransport(app=app)
        self.inner.logins = client._transport.logins
        self.first: dict | None = None

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if self.first is None:
            await response.aread()
            assert response.status_code == 201, response.text
            self.first = response.json()
            raise httpx.ReadError("Synthetic response loss after commit", request=request)
        return response

    async def aclose(self):
        await self.inner.aclose()


async def _lost_response_replay(client):
    token, family_id, member_id = await _ctx(
        client, f"assessment-replay-{uuid.uuid4().hex}@example.com"
    )
    url = f"/families/{family_id}/assessments"
    headers = {**_auth(token), "Idempotency-Key": "assessment-lost-response-0001"}
    transport = LostResponse(client)
    async with httpx.AsyncClient(transport=transport, base_url=client.base_url) as lossy:
        with pytest.raises(httpx.ReadError, match="after commit"):
            await lossy.post(url, json=_body(member_id), headers=headers)
        assert await _rows(family_id) == 1
        replay = await lossy.post(url, json=_body(member_id), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == transport.first
    assert await _rows(family_id) == 1
    # A new take is a new key, even when its answers happen to be identical.
    fresh = await client.post(
        url,
        json=_body(member_id),
        headers={**_auth(token), "Idempotency-Key": "assessment-new-take-0002"},
    )
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["id"] != replay.json()["id"]
    assert await _rows(family_id) == 2


async def test_lost_assessment_response_replays_one_row_on_sqlite(client):
    await _lost_response_replay(client)


@pytest.mark.pg
async def test_lost_assessment_response_replays_one_row_on_postgres(pg_client):
    await _lost_response_replay(pg_client)


async def test_refused_assessment_does_not_spend_its_key(client):
    token, family_id, member_id = await _ctx(client, "assessment-refused@example.com")
    url = f"/families/{family_id}/assessments"
    headers = {**_auth(token), "Idempotency-Key": "assessment-refused-key-0001"}
    refused = await client.post(
        url, json={**_body(member_id), "answers": {"q1": 99}}, headers=headers
    )
    assert refused.status_code == 422
    created = await client.post(url, json=_body(member_id), headers=headers)
    assert created.status_code == 201, created.text
    assert await _rows(family_id) == 1


async def test_unkeyed_assessment_create_remains_compatible(client):
    token, family_id, member_id = await _ctx(client, "assessment-unkeyed@example.com")
    url = f"/families/{family_id}/assessments"
    for _ in range(2):
        response = await client.post(url, json=_body(member_id), headers=_auth(token))
        assert response.status_code == 201, response.text
    assert await _rows(family_id) == 2


@pytest.mark.pg
async def test_concurrent_assessment_replay_reselects_after_expiry(pg_client, monkeypatch):
    import app.services.idempotency as idempotency

    token, family_id, member_id = await _ctx(
        pg_client, f"assessment-race-{uuid.uuid4().hex}@example.com"
    )
    url = f"/families/{family_id}/assessments"
    headers = {**_auth(token), "Idempotency-Key": "assessment-race-key-0001"}
    lookup = idempotency._receipt
    both_checked = asyncio.Event()
    checked = 0
    expired = 0
    expire_all = AsyncSession.expire_all

    def count_expiry(session):
        nonlocal expired
        expired += 1
        expire_all(session)

    async def concurrent_lookup(*args, **kwargs):
        nonlocal checked
        receipt = await lookup(*args, **kwargs)
        if receipt is None:
            checked += 1
            if checked == 2:
                both_checked.set()
            await asyncio.wait_for(both_checked.wait(), timeout=10)
        return receipt

    monkeypatch.setattr(idempotency, "_receipt", concurrent_lookup)
    monkeypatch.setattr(AsyncSession, "expire_all", count_expiry)
    first, replay = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=_body(member_id), headers=headers),
            pg_client.post(url, json=_body(member_id), headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == replay.status_code == 201, (first.text, replay.text)
    assert first.json() == replay.json()
    assert await _rows(family_id) == 1
    assert expired == 1, "The losing reservation must exercise the expire_all replay path"
