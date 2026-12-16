"""Bounded connector persistence on a real Postgres (asyncpg's 32,767 bind-parameter ceiling)."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.measurement import Measurement
from app.services import connector_ingest
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_connector_ingest import put, sample
from tests.test_oauth_sync import _creator_user_id, _make_integration, _register

pytestmark = pytest.mark.pg

# One unbatched strict lookup over this many instants exceeds asyncpg's bind ceiling.
SAMPLES = 33_500


async def test_a_full_window_persists_in_bounded_batches(pg_client, monkeypatch):
    _, unit, member = await _register(pg_client, f"bounded-{uuid.uuid4().hex[:10]}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "dexcom",
        connected_by_user_id=await _creator_user_id(unit),
    )
    sizes: list[int] = []
    strict_existing = connector_ingest._strict_existing

    async def spy(session, **kwargs):
        sizes.append(len(kwargs["samples"]))
        return await strict_existing(session, **kwargs)

    monkeypatch.setattr(connector_ingest, "_strict_existing", spy)
    start = datetime.datetime.now(datetime.UTC).replace(second=0, microsecond=0)
    start -= datetime.timedelta(minutes=SAMPLES)
    samples = [sample(start + datetime.timedelta(minutes=i), 60 + i % 40) for i in range(SAMPLES)]

    first = await put(integration_id, samples)
    assert (first.created, first.refused) == (SAMPLES, 0)
    batch = connector_ingest.PERSIST_BATCH
    assert sizes == [batch] * (SAMPLES // batch) + [SAMPLES % batch]
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.member_id == uuid.UUID(member))
        )
    assert stored == SAMPLES

    replay = await put(integration_id, samples)
    assert (replay.created, replay.updated, replay.unchanged, replay.refused) == (0, 0, SAMPLES, 0)
