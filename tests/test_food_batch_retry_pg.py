"""Food-batch atomicity and contention through the real ASGI endpoint and PG sessions."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from contextvars import ContextVar

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import nutrition as endpoint
from app.db import get_session
from app.main import app
from app.models.idempotency import IdempotencyKey
from app.models.nutrition import FoodEntry, Meal, MealPhoto
from app.services.idempotency import Replayed
from tests.test_food_estimate import _upload_photo
from tests.test_idempotency import _ctx, _idem
from tests.test_nutrition import _batch

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


async def _saved(session, family, key, photo):
    rows = list(
        (await session.scalars(select(FoodEntry).where(FoodEntry.family_id == family))).all()
    )
    receipts = list(
        (
            await session.scalars(
                select(IdempotencyKey).where(
                    IdempotencyKey.key == key,
                    IdempotencyKey.endpoint == f"food_entry_batch:{family.hex}",
                )
            )
        ).all()
    )
    stored_photo = await session.get(MealPhoto, uuid.UUID(photo))
    return rows, receipts, (stored_photo.logged_on, stored_photo.meal)


async def test_food_batch_same_key_commits_once(pg_race, pg_client, monkeypatch):
    token, family, member = await _ctx(pg_client, f"w2b-batch-race-{uuid.uuid4().hex}@example.com")
    uploaded = await _upload_photo(
        pg_client, token, family, member, day="2026-10-15", meal="breakfast"
    )
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()["id"]
    key = "w2b-food-batch-race"
    body = {**_batch(member), "meal_photo_id": photo}
    request_session: ContextVar[AsyncSession] = ContextVar("food_batch_session")
    original_dependency = app.dependency_overrides[get_session]
    pids = {}
    barrier, reserved, release = asyncio.Barrier(2), asyncio.Event(), asyncio.Event()
    winner_pid = None
    lock, reserve = endpoint.require_locked_family_access, endpoint.reserve

    async def participant_session():
        session = request_session.get()
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    async def synchronized_lock(*args, **kwargs):
        # Both finish preparation before either takes the family lock / absent-receipt lookup.
        await barrier.wait()
        return await lock(*args, **kwargs)

    async def held_reservation(session, *args, **kwargs):
        nonlocal winner_pid
        receipt = await reserve(session, *args, **kwargs)
        if receipt is not None and not isinstance(receipt, Replayed):
            winner_pid = pids[session]
            reserved.set()
            await release.wait()
        return receipt

    published = []

    async def publish(redis, family_id, topic):
        published.append((family_id, topic))

    async def post(label):
        async with pg_race.participant(label) as participant:
            pids[participant.session] = participant.pid
            context = request_session.set(participant.session)
            try:
                return await pg_client.post(
                    f"/families/{family}/food-entries/batch", json=body, headers=_idem(token, key)
                )
            finally:
                request_session.reset(context)

    async def witness():
        await reserved.wait()
        loser_pid = next(pid for pid in pids.values() if pid != winner_pid)
        await pg_race.assert_blocked(loser_pid, winner_pid)
        release.set()

    monkeypatch.setattr(endpoint, "require_locked_family_access", synchronized_lock)
    monkeypatch.setattr(endpoint, "reserve", held_reservation)
    monkeypatch.setattr(endpoint, "publish_change", publish)
    app.dependency_overrides[get_session] = participant_session
    try:
        first, second, _ = await pg_race.run(lambda: post("first"), lambda: post("second"), witness)
    finally:
        app.dependency_overrides[get_session] = original_dependency
    assert sorted(r.status_code for r in (first, second)) == [200, 201]
    replay = next(r for r in (first, second) if r.status_code == 200)
    created = next(r for r in (first, second) if r.status_code == 201)
    assert replay.json() == {"id": member, "idempotent_replay": True}
    assert {r["member_id"] for r in created.json()} == {member}
    async with pg_race.observer() as session:
        rows, receipts, position = await _saved(session, uuid.UUID(family), key, photo)
        assert len(rows) == 2 and len(receipts) == 1
        assert {str(row.id) for row in rows} == {row["id"] for row in created.json()}
        assert receipts[0].resource_id == uuid.UUID(member)
        assert position == (datetime.date(2026, 10, 16), Meal.lunch)
    assert published == [(uuid.UUID(family), "nutrition")]


@pytest.mark.parametrize("boundary", ["flush", "commit"])
async def test_food_batch_rollback_releases_same_key(pg_race, pg_client, monkeypatch, boundary):
    token, family, member = await _ctx(
        pg_client, f"w2b-batch-rollback-{uuid.uuid4().hex}@example.com"
    )
    uploaded = await _upload_photo(
        pg_client, token, family, member, day="2026-10-15", meal="breakfast"
    )
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()["id"]
    key = f"w2b-batch-rollback-{boundary}"
    body = {**_batch(member), "meal_photo_id": photo}
    create = endpoint.create_food_entries_bulk
    inserted = []
    published = []

    async def fail_commit():
        raise RuntimeError("injected final batch commit failure")

    async def fail_after_flush(session, **kwargs):
        rows = await create(session, **kwargs)
        inserted.extend(row.id for row in rows)
        if boundary == "flush":
            raise RuntimeError("injected failure after real batch flush")
        monkeypatch.setattr(session, "commit", fail_commit)
        return rows

    async def publish(redis, family_id, topic):
        published.append(topic)

    monkeypatch.setattr(endpoint, "publish_change", publish)
    monkeypatch.setattr(endpoint, "create_food_entries_bulk", fail_after_flush)
    url = f"/families/{family}/food-entries/batch"
    failed = await pg_client.post(url, json=body, headers=_idem(token, key))
    assert failed.status_code == 500, failed.text
    assert len(inserted) == 2
    async with pg_race.observer() as session:
        assert await _saved(session, uuid.UUID(family), key, photo) == (
            [],
            [],
            (datetime.date(2026, 10, 15), Meal.breakfast),
        )
    assert published == []
    monkeypatch.setattr(endpoint, "create_food_entries_bulk", create)
    retry = await pg_client.post(url, json=body, headers=_idem(token, key))
    assert retry.status_code == 201, retry.text
    async with pg_race.observer() as session:
        rows, receipts, position = await _saved(session, uuid.UUID(family), key, photo)
        assert len(rows) == 2 and len(receipts) == 1
        assert receipts[0].resource_id == uuid.UUID(member)
        assert position == (datetime.date(2026, 10, 16), Meal.lunch)
    assert published == ["nutrition"]
