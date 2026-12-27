"""Two writes of one reading at the same moment store it once (raw rows and packed samples).

Each path looks for the stored reading and then writes, so only a lock held across both keeps a
second request from missing the first one's row. The in-memory lane has no locks to prove it.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select, update

from app import db
from app.models.family import FamilyMember
from app.models.measurement import Measurement, MeasurementChunk
from app.services.measurement_compaction import compact_family
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_connector_ingest import put, sample
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_oauth_sync import _creator_user_id, _make_integration
from tests.test_pg_compaction import _auth, _now, _old_day, _seed_day

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]

WRITERS = 6


def _email(stem: str) -> str:
    return f"{stem}-{uuid.uuid4().hex[:10]}@example.com"


async def _stored(unit: str) -> tuple[int, int]:
    """(raw rows, packed samples)"""
    async with db.SessionLocal() as session:
        rows = await session.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == uuid.UUID(unit))
        )
        packed = await session.scalar(
            select(func.coalesce(func.sum(MeasurementChunk.count), 0)).where(
                MeasurementChunk.family_id == uuid.UUID(unit)
            )
        )
    return int(rows or 0), int(packed or 0)


def _batch(member: str, n: int, **changes) -> dict:
    return {
        "source": "device",
        "measurements": [
            {
                "member_id": member,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 6.5,
                "measured_at": f"{_old_day()}T06:{5 * i:02d}:00Z",
                "overwrite": True,
            }
            | changes
            for i in range(n)
        ],
    }


async def _together(client, token, *requests) -> None:
    answers = await asyncio.gather(
        *(client.post(path, headers=_auth(token), json=body) for path, body in requests)
    )
    # A refused request ("busy") is a safe outcome; two stored readings are not.
    assert {a.status_code for a in answers} <= {200, 201, 409, 503}, [a.text for a in answers]
    assert any(a.status_code in (200, 201) for a in answers)


async def test_identical_overwrites_at_once_store_each_reading_once(pg_client):
    token, a, a_self, b = await _two_units(pg_client, _email("same-batch"))
    path = f"/families/{a}/measurements/batch"
    await _together(pg_client, token, *[(path, _batch(a_self, 5))] * WRITERS)
    assert await _stored(a) == (5, 0)
    assert await _stored(b) == (5, 0)
    # Two apps that each recorded the same instant both stay.
    await _together(
        pg_client,
        token,
        *[(path, _batch(a_self, 5, source_app=app)) for app in ("Oura", "Fitbit")] * 2,
    )
    assert await _stored(a) == (15, 0)
    assert await _stored(b) == (15, 0)


async def test_identical_single_saves_at_once_store_one_reading(pg_client):
    token, a, a_self, b = await _two_units(pg_client, _email("same-single"))
    [body] = _batch(a_self, 1)["measurements"]
    path = f"/families/{a}/measurements"
    await _together(pg_client, token, *[(path, body)] * WRITERS)
    assert (await _stored(a), await _stored(b)) == ((1, 0), (1, 0))


async def test_overwrites_at_once_replace_a_packed_reading_once(pg_client):
    token, a, a_self, _ = await _two_units(pg_client, _email("same-packed"))
    async with db.SessionLocal() as session:
        # Mirrored readings never pack, so this person is not in the other unit yet.
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id != uuid.UUID(a_self))
            .where(FamilyMember.user_id == await _creator_user_id(a))
            .values(user_id=None)
        )
        await session.commit()
    await _seed_day(pg_client, token, a, a_self, _old_day())
    async with db.SessionLocal() as session:
        await compact_family(session, uuid.UUID(a), mode="on", now=_now())
        await session.commit()
    assert await _stored(a) == (0, 30)
    path = f"/families/{a}/measurements/batch"
    await _together(pg_client, token, *[(path, _batch(a_self, 5))] * WRITERS)
    rows, packed = await _stored(a)
    assert (rows, packed) == (5, 25)


async def test_history_syncs_and_saves_at_once_copy_each_reading_once(pg_client):
    token, a, a_self, b = await _two_units(pg_client, _email("same-mirror"))
    async with db.SessionLocal() as session:
        self_in_b = await session.scalar(
            select(FamilyMember).where(
                FamilyMember.family_id == uuid.UUID(b), FamilyMember.user_id.is_not(None)
            )
        )
        user_id, self_in_b.user_id = self_in_b.user_id, None
        await session.commit()
    path = f"/families/{a}/measurements/batch"
    await _together(pg_client, token, (path, _batch(a_self, 5)))
    assert await _stored(b) == (0, 0)
    async with db.SessionLocal() as session:
        (await session.get(FamilyMember, self_in_b.id)).user_id = user_id
        await session.commit()
    sync = (f"/families/{a}/profile-sync", {})
    await _together(pg_client, token, *[sync] * 3, *[(path, _batch(a_self, 5))] * 3)
    assert (await _stored(a), await _stored(b)) == ((5, 0), (5, 0))


async def test_cloud_syncs_at_once_store_and_copy_each_reading_once(pg_client):
    token, a, a_self, b = await _two_units(pg_client, _email("same-cloud"))
    row_id = await _make_integration(
        a,
        a_self,
        {"access_token": "AT"},
        "dexcom",
        connected_by_user_id=await _creator_user_id(a),
    )
    readings = [sample(_now().replace(minute=i), 60 + i) for i in range(5)]
    results = await asyncio.gather(
        *(put(row_id, readings) for _ in range(4)), return_exceptions=True
    )
    assert any(not isinstance(result, BaseException) for result in results), results
    assert (await _stored(a), await _stored(b)) == ((5, 0), (5, 0))
