"""The phones' "Re-import" sends a year again, each reading with ``overwrite`` and the family's keys.
It must find the stored reading wherever it came from, or the year is stored twice."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import delete, func, select, update

from app import db
from app.models.measurement import Measurement, MeasurementChunk
from tests.compaction_helpers import compact_family
from tests.test_device_precedence import ago, iso, reading
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_one_reading_per_unit import _listed, _self_in

pytestmark = pytest.mark.asyncio


async def _source(client, token, unit, member) -> str:
    r = await client.post(
        f"/families/{unit}/health-sources",
        headers=_auth(token),
        json={"member_id": member, "kind": "google_health", "label": "Phone"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _batch(client, token, unit, source_id, *rows) -> None:
    r = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={"source": "health_app", "source_id": source_id, "measurements": list(rows)},
    )
    assert r.status_code == 201, r.text


async def _source_removed(client, token, unit, source) -> None:
    r = await client.delete(f"/families/{unit}/health-sources/{source}", headers=_auth(token))
    assert r.status_code == 204, r.text


async def _from_an_archive(client, token, unit, source) -> None:
    """An archive names neither the source nor the login that sent a reading."""
    async with db.SessionLocal() as session:
        await session.execute(
            update(Measurement)
            .where(Measurement.family_id == uuid.UUID(unit))
            .values(source_id=None, written_by_user_id=None)
        )
        await session.commit()


async def _packed(client, token, unit, source) -> None:
    async with db.SessionLocal() as session:
        # A reading with a copy in another unit is never packed.
        await session.execute(delete(Measurement).where(Measurement.origin_id.is_not(None)))
        await session.commit()
        now = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=30)
        await compact_family(session, uuid.UUID(unit), now=now)
        await session.commit()
        assert await session.scalar(select(func.sum(MeasurementChunk.count))) == 30


@pytest.mark.parametrize("before", [_source_removed, _from_an_archive, _packed])
async def test_a_reimport_never_stores_a_reading_twice(client, before):
    token, a, a_self, b = await _two_units(client, f"reimport{before.__name__}@example.com")
    b_self = await _self_in(client, token, b)
    source = await _source(client, token, a, a_self)
    start = ago(300)
    rows = [
        reading(a_self, value=61, measured_at=iso(start + datetime.timedelta(minutes=n)))
        for n in range(30)
    ]
    await _batch(client, token, a, source, *rows)
    await before(client, token, a, source)
    await _batch(client, token, a, source, *[row | {"overwrite": True} for row in rows])
    assert await _listed(client, token, a, a_self) == [61] * 30
    assert await _listed(client, token, b, b_self) == [61] * 30


async def test_a_reimport_keeps_other_readings_of_the_same_moment(client):
    """A file import, another app and a typed reading are not the phone's to replace."""
    token, a, a_self, _ = await _two_units(client, "reimport-others@example.com")
    source = await _source(client, token, a, a_self)
    row = reading(a_self, value=61)
    others = [
        row | {"value": 62, "source_app": None},
        row | {"value": 63, "source_app": "Garmin"},
        row | {"value": 64, "source": "manual", "source_app": None},
    ]
    await _batch(client, token, a, None, *others)
    for value in (61, 65):
        await _batch(client, token, a, source, row | {"value": value, "overwrite": True})
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == uuid.UUID(a))
        )
    assert stored == 4
