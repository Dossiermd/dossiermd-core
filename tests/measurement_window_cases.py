"""Literal measurement windows, seeded through the production writer in either store."""

import datetime
import itertools
import json
import uuid
from pathlib import Path

import pytest_asyncio
from sqlalchemy import select

from app import db
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MeasurementRollupState,
    MetricType,
    ObservationSource,
)
from app.security.principal import Principal
from app.services.measurement import MeasurementValue, create_measurement, explode_chunk
from app.services.measurement_compaction import compact_family
from tests.device_transport import open_family_cipher

VECTORS = json.loads((Path(__file__).parent / "fixtures/measurement_windows_v1.json").read_text())
CASES = list(itertools.product(VECTORS, ("rows", "chunks")))


def as_utc(stamp):
    value = datetime.datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


async def seed_window_case(client, vector, storage, *, outside_value=25):
    start, end = as_utc(vector["start"]), as_utc(vector["end"])
    us = datetime.timedelta(microseconds=1)
    expected = sorted(
        [start, end - us]
        + [start + datetime.timedelta(minutes=i) for i in range(1, 25)]
        + [end - datetime.timedelta(minutes=i) for i in range(1, 25)]
    )
    samples = [(start - us, outside_value), (start, 25), (end - us, 25), (end, outside_value)]
    samples += [(at, 5) for at in expected if at not in (start, end - us)]
    return await _seed_samples(client, vector, storage, samples, expected)


async def seed_chunk_pagination_case(client, newest_in_window):
    # Kathmandu, 16 October: the newer UTC-day chunk is mostly AFTER 18:15Z.
    vector = VECTORS[2]
    start, end = as_utc(vector["start"]), as_utc(vector["end"])
    older = [start + datetime.timedelta(minutes=i) for i in range(25)]
    newer = [end - datetime.timedelta(minutes=i) for i in range(1, newest_in_window + 1)]
    outside = [end + datetime.timedelta(minutes=i) for i in range(1, 25)]
    expected = sorted(older + newer)
    samples = [(at, 5) for at in expected + outside]
    c = await _seed_samples(client, vector, "chunks", samples, expected)
    assert c["chunk_counts"] == [25, newest_in_window + 24]
    return c


async def _seed_samples(client, vector, storage, samples, expected):
    from tests.test_measurements import _ctx

    token, family, member = await _ctx(client, f"window-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    start, end = as_utc(vector["start"]), as_utc(vector["end"])
    chunk_counts = []
    async with db.SessionLocal() as session:
        conn = await session.connection()
        if conn.dialect.name == "sqlite":
            for table in (MeasurementChunk, MeasurementDailyRollup, MeasurementRollupState):
                await conn.run_sync(lambda c, t=table: t.__table__.create(c, checkfirst=True))
        principal = Principal.worker("test")
        async with open_family_cipher(session, fid, principal, reason="seed window") as cipher:
            for at, value in samples:
                row = await create_measurement(
                    session,
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.blood_glucose,
                    unit="mmol/L",
                    measured_at=at,
                    reading=MeasurementValue(value=value, value2=None, notes=None),
                    source=ObservationSource.device,
                    principal=principal,
                    cipher=cipher,
                )
                # Fixed vectors must also be older than the compactor's settle cutoff.
                row.created_at = end
        await session.commit()
        if storage == "chunks":
            await compact_family(session, fid, mode="on", now=end + datetime.timedelta(days=120))
            await session.commit()
            chunks = list(
                await session.scalars(
                    select(MeasurementChunk)
                    .where(MeasurementChunk.family_id == fid)
                    .order_by(MeasurementChunk.end_at)
                )
            )
            chunk_counts = [chunk.count for chunk in chunks]
            packed = set()
            async with open_family_cipher(
                session, fid, principal, reason="check packed edges"
            ) as cipher:
                for chunk in chunks:
                    await session.refresh(chunk, ["payload_ciphertext"])
                    packed.update(
                        as_utc(row.measured_at) for row, _ in explode_chunk(cipher, chunk)
                    )
            raw = {
                as_utc(at)
                for at in await session.scalars(
                    select(Measurement.measured_at).where(Measurement.family_id == fid)
                )
            }
            assert {expected[0], expected[-1]} <= packed
            assert not ({expected[0], expected[-1]} & raw)
    return dict(
        token=token,
        family=family,
        member=member,
        start=start,
        end=end,
        date=vector["date"],
        tz=vector["tz"],
        expected=expected,
        storage=storage,
        chunk_counts=chunk_counts,
    )


@pytest_asyncio.fixture(params=CASES, ids=[v["tz"] + "-" + v["date"] + "-" + s for v, s in CASES])
async def window_case(client, request):
    return await seed_window_case(client, *request.param)
