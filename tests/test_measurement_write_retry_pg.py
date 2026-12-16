"""Real endpoint/transaction receipt evidence; only disposable, migrated PG is allowed."""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar

import pytest
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import measurement as endpoint
from app.db import get_session
from app.main import app
from app.models.idempotency import IdempotencyKey
from app.models.measurement import Measurement
from tests.test_idempotency import _auth, _ctx, _idem

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


def _body(member: str) -> dict:
    return dict(
        member_id=member,
        metric_type="weight",
        unit="kg",
        value=72.5,
        measured_at="2026-10-16T08:15:00Z",
        notes="Fictional seated reading",
    )


async def _saved(session, family, user, key):
    readings = list(
        (await session.scalars(select(Measurement).where(Measurement.family_id == family))).all()
    )
    receipts = list(
        (
            await session.scalars(
                select(IdempotencyKey).where(
                    IdempotencyKey.user_id == user, IdempotencyKey.key == key
                )
            )
        ).all()
    )
    return readings, receipts


async def test_measurement_same_key_contention_commits_once(pg_race, pg_client, monkeypatch):
    token, family, member = await _ctx(pg_client, f"w2a-race-{uuid.uuid4().hex}@example.com")
    family_id = uuid.UUID(family)
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    key = "w2a-measurement-race-0001"
    session_for_request: ContextVar[AsyncSession] = ContextVar("measurement_race_session")
    original_dependency = app.dependency_overrides[get_session]

    async def participant_session():
        session = session_for_request.get()
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    reserve = endpoint.reserve_idempotent
    reserved = asyncio.Event()
    release = asyncio.Event()
    pids = {}
    winner_pid = None

    async def hold_real_reservation(session, *args, **kwargs):
        nonlocal winner_pid
        reservation = await reserve(session, *args, **kwargs)
        if reservation is not None and not isinstance(reservation, JSONResponse):
            winner_pid = pids[session]
            reserved.set()
            await release.wait()
        return reservation

    publish_calls = []

    async def published(redis, family_id, topic):
        publish_calls.append((family_id, topic))

    monkeypatch.setattr(endpoint, "reserve_idempotent", hold_real_reservation)
    monkeypatch.setattr(endpoint, "publish_change", published)
    app.dependency_overrides[get_session] = participant_session

    async def post(label):
        async with pg_race.participant(label) as participant:
            pids[participant.session] = participant.pid
            context = session_for_request.set(participant.session)
            try:
                return await pg_client.post(
                    f"/families/{family}/measurements",
                    json=_body(member),
                    headers=_idem(token, key),
                )
            finally:
                session_for_request.reset(context)

    async def witness():
        await reserved.wait()
        assert len(set(pids.values())) == 2
        loser_pid = next(pid for pid in pids.values() if pid != winner_pid)
        await pg_race.assert_blocked(loser_pid, winner_pid)
        release.set()

    try:
        first, second, _ = await pg_race.run(lambda: post("first"), lambda: post("second"), witness)
    finally:
        app.dependency_overrides[get_session] = original_dependency

    responses = [first, second]
    assert sorted(r.status_code for r in responses) == [201, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum(r.json().get("idempotent_replay") is True for r in responses) == 1
    async with pg_race.observer() as session:
        saved_readings, saved_receipts = await _saved(session, family_id, user_id, key)
        assert len(saved_readings) == len(saved_receipts) == 1
        assert saved_receipts[0].resource_id == saved_readings[0].id
        assert str(saved_readings[0].id) == first.json()["id"]
    assert publish_calls.count((family_id, "measurements")) == 1
    assert publish_calls.count((family_id, "notifications")) == 1


async def test_measurement_receipt_rollback_releases_retry(pg_race, pg_client, monkeypatch):
    token, family, member = await _ctx(pg_client, f"w2a-rollback-{uuid.uuid4().hex}@example.com")
    family_id = uuid.UUID(family)
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    key = "w2a-measurement-rollback-0001"
    create = endpoint.create_measurement
    flushed_id = None

    async def fail_after_flush(*args, **kwargs):
        nonlocal flushed_id
        flushed_id = (await create(*args, **kwargs)).id
        raise RuntimeError("injected failure after measurement flush")

    monkeypatch.setattr(endpoint, "create_measurement", fail_after_flush)
    url = f"/families/{family}/measurements"
    # The outer access middleware consumes the exception after sending the JSON 500.
    failed = await pg_client.post(url, json=_body(member), headers=_idem(token, key))
    assert failed.status_code == 500, failed.text
    assert failed.json() == {"detail": "Internal Server Error"}
    assert flushed_id is not None, "failure must occur after the real writer flushes"
    async with pg_race.observer() as session:
        assert await _saved(session, family_id, user_id, key) == ([], [])
    monkeypatch.setattr(endpoint, "create_measurement", create)
    retry = await pg_client.post(url, json=_body(member), headers=_idem(token, key))
    assert retry.status_code == 201, retry.text
    assert "idempotent_replay" not in retry.json()
    async with pg_race.observer() as session:
        readings, receipts = await _saved(session, family_id, user_id, key)
        assert len(readings) == len(receipts) == 1
        assert receipts[0].resource_id == readings[0].id == uuid.UUID(retry.json()["id"])
