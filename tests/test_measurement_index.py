"""`GET /families/{id}/measurements/index`: what the Measurements and person pages take from a
person's 90 days, without opening every reading of a dense series.

The pages used to work these out from the whole window, so the measure of the short read is that
each comes out the same from it.
"""

from __future__ import annotations

import datetime
import os
import random
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete

from app import db
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MetricType,
    ObservationSource,
    promoted_metric_for,
)
from app.services import measurement as svc
from app.services import measurement_index as index_service
from app.services.measurement import MeasurementValue, _utc_us, measurement_computation, read_series
from app.services.measurement_codec import ChunkSample
from tests.device_transport import open_family_cipher
from tests.measurement_helpers import ROLLUP_PRINCIPAL
from tests.test_measurements_latest_family_route import _auth, _log, _reading, _signup

UTC = datetime.UTC
BODY = {"weight", "height", "waist", "hip"}


def _facts(readings) -> dict:
    """Everything the two pages derive, written the way they derive it (ascending input)."""

    def series(m) -> str:
        promoted = promoted_metric_for(m.custom_metric)
        if m.metric_type != MetricType.other:
            return m.metric_type.value
        return promoted.value if promoted else f"other:{m.custom_metric}"

    picker: list[str] = []
    newest = None
    recent: dict[str, list] = {}
    in_unit: dict[tuple, object] = {}
    for m, _ in readings:
        key = series(m)
        if key not in picker:
            picker.append(key)
        if newest is None or _utc_us(m.measured_at) > _utc_us(newest.measured_at):
            newest = m
        recent.setdefault(key, []).append(m)
        held = in_unit.get((key, m.unit))
        if held is None or _utc_us(m.measured_at) > _utc_us(held.measured_at):
            in_unit[(key, m.unit)] = m
    return {
        "picker": picker,
        "names": {m.custom_metric for m, _ in readings if m.custom_metric},
        "default": newest and series(newest),
        "recent": {
            key: [m.id for m in sorted(ms, key=lambda m: _utc_us(m.measured_at), reverse=True)[:8]]
            for key, ms in recent.items()
        },
        "more": {key: len(ms) > 8 for key, ms in recent.items()},
        "latest": {key: m.id for key, m in in_unit.items()},
        "needs review": sum(
            m.metric_type.value in BODY and measurement_computation(m, value) is None
            for m, value in readings
        ),
    }


async def _store(family: str, rows: list[dict], chunks: list[dict]) -> None:
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, ROLLUP_PRINCIPAL, reason="index fixture") as c:
            for row in rows:
                name = row.pop("name", None)
                value = row.pop("value")
                m = Measurement(id=uuid.uuid4(), family_id=fid, value_ciphertext=b"", **row)
                if name:
                    m._raw_custom_metric = name
                svc.write_measurement_value(
                    c, m, reading=MeasurementValue(value, None, None), mode="archive"
                )
                s.add(m)
            for chunk in chunks:
                samples = chunk.pop("samples")
                m = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=fid,
                    day=samples[0].measured_at.date(),
                    start_at=samples[0].measured_at,
                    end_at=samples[-1].measured_at,
                    count=len(samples),
                    payload_ciphertext=b"",
                    **chunk,
                )
                svc.write_measurement_value(c, m, samples=samples, mode="archive")
                s.add(m)
        await s.commit()


def _history(rng: random.Random, member: uuid.UUID, start: datetime.datetime):
    """Rows and packed days that overlap, tie and duplicate each other, across the window's edge."""
    base = start.replace(hour=0, minute=0, second=0, microsecond=0)
    rows: list[dict] = []
    chunks: list[dict] = []
    kinds = [
        (MetricType.blood_glucose, None, ["mmol/L", "mg/dL"]),
        (MetricType.steps, None, ["count"]),
        (MetricType.weight, None, ["kg", "lb", "cups"]),
        (MetricType.waist, None, ["cm", "cups"]),
        (MetricType.hrv, None, ["ms"]),
        (MetricType.other, "hrv", ["ms"]),
        (MetricType.other, "Water", ["ml", "cups", None]),
        (MetricType.other, "h1:" + "a" * 32, ["ml"]),
        (MetricType.other, "h1:v3blind", ["ml"]),
    ]
    for metric, custom, units in rng.sample(kinds, rng.randint(3, len(kinds))):
        for _ in range(rng.randint(1, 6)):
            day = base + datetime.timedelta(days=rng.choice([0, 0, rng.randint(0, 88)]))
            common = {
                "member_id": member,
                "metric_type": metric,
                "custom_metric": custom,
                "unit": rng.choice(units),
                "source": ObservationSource.device,
                "source_app": rng.choice([None, "A", "B"]),
            }
            times = sorted(
                day + datetime.timedelta(minutes=30 * n)
                for n in rng.sample(range(48), rng.randint(1, 30))
            )
            blinded = (custom or "").startswith("h1:")
            packed = custom != "h1:v3blind" and rng.random() < 0.6
            names = [rng.choice(["Mood", "mood"]) if blinded else None for _ in times]
            if packed:
                chunks.append(
                    {
                        **common,
                        "samples": [
                            ChunkSample(at, 5.0, None, custom_metric=name)
                            for at, name in zip(times, names, strict=True)
                        ],
                    }
                )
            for at, name in zip(times, names, strict=True):
                # Beside a packed day, some rows hold the same reading: the row wins.
                if not packed or rng.random() < 0.2:
                    rows.append({**common, "measured_at": at, "value": 6.0, "name": name})
    return rows, chunks


async def _both_reads(monkeypatch, family: str, member: str, start: datetime.datetime):
    monkeypatch.setattr(index_service, "COMPLETE_READINGS", 0)
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        part = await index_service.measurement_index(s, fid, mid, ROLLUP_PRINCIPAL, start=start)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, ROLLUP_PRINCIPAL, reason="whole window") as c:
            whole = await read_series(s, family_id=fid, cipher=c, member_id=mid, start=start)
    return part, whole.items


async def _compare_histories(client, monkeypatch, seeds) -> None:
    start = datetime.datetime.now(tz=UTC) - datetime.timedelta(days=90)
    _, family, member = await _signup(client, f"index-{uuid.uuid4().hex}@example.com")
    for seed in seeds:
        rng = random.Random(seed)  # noqa: S311 - repeatable test data
        async with db.SessionLocal() as s:
            for model in (Measurement, MeasurementChunk):
                await s.execute(delete(model).where(model.family_id == uuid.UUID(family)))
            await s.commit()
        await _store(family, *_history(rng, uuid.UUID(member), start))
        part, whole = await _both_reads(monkeypatch, family, member, start)
        assert _facts(part.readings) == _facts(whole), f"seed {seed}"
        assert part.readings == index_service._part_of(whole), f"seed {seed}"
        assert part.complete is (not whole)


@pytest.mark.asyncio
async def test_the_pages_see_the_same_as_from_the_whole_window(client, monkeypatch):
    await _compare_histories(client, monkeypatch, range(40))


@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_the_pages_see_the_same_on_postgres(pg_client, monkeypatch):
    await _compare_histories(pg_client, monkeypatch, range(100, 110))


@pytest.mark.asyncio
async def test_a_dense_series_is_not_opened_in_full(client, monkeypatch):
    token, family, member = await _signup(client, "dense@example.com")
    now = datetime.datetime.now(tz=UTC)
    common = {
        "member_id": uuid.UUID(member),
        "metric_type": MetricType.blood_glucose,
        "unit": "mmol/L",
        "source": ObservationSource.device,
    }
    days = [now - datetime.timedelta(days=d) for d in range(3, 60)]
    await _store(
        family,
        [
            {**common, "measured_at": now - datetime.timedelta(minutes=5 * n), "value": 5.0}
            for n in range(300)
        ],
        [
            {
                **common,
                "samples": [
                    ChunkSample(day + datetime.timedelta(minutes=5 * n), 5.0, None)
                    for n in range(100)
                ],
            }
            for day in days
        ],
    )
    opened = {"rows": 0, "chunks": 0}

    def counting(name, real):
        def call(*args):
            opened[name] += 1
            return real(*args)

        return call

    monkeypatch.setattr(
        index_service, "decrypt_measurement", counting("rows", svc.decrypt_measurement)
    )
    monkeypatch.setattr(index_service, "explode_chunk", counting("chunks", svc.explode_chunk))

    answer = await client.get(
        f"/families/{family}/measurements/index", params={"member_id": member}, headers=_auth(token)
    )

    assert answer.status_code == 200, answer.text
    assert answer.json()["complete"] is False
    assert len(answer.json()["readings"]) == 10  # the newest nine, and the first
    assert opened == {"rows": 10, "chunks": 1}


@pytest.mark.asyncio
async def test_a_small_window_comes_back_whole(client):
    token, family, member = await _signup(client, "sparse@example.com")
    now = datetime.datetime.now(tz=UTC)
    await _log(
        client,
        token,
        family,
        [
            _reading(member, "weight", 70 + n, "kg", now - datetime.timedelta(days=n))
            for n in range(12)
        ]
        + [_reading(member, "weight", 60, "kg", now - datetime.timedelta(days=100))],
    )
    params = {"member_id": member}
    index = await client.get(
        f"/families/{family}/measurements/index", params=params, headers=_auth(token)
    )
    listed = await client.get(
        f"/families/{family}/measurements", params=params, headers=_auth(token)
    )
    assert index.status_code == 200, index.text
    assert index.json() == {"complete": True, "readings": listed.json()}
    assert len(listed.json()) == 12


@pytest.mark.asyncio
async def test_another_family_is_refused_and_a_foreign_person_is_empty(client):
    """Invariant 2: a member-scoped read checks the path family (IDOR)."""
    token, family, _ = await _signup(client, "mine@example.com")
    other_token, other_family, other_member = await _signup(client, "theirs@example.com")
    at = datetime.datetime.now(tz=UTC)
    await _log(client, other_token, other_family, [_reading(other_member, "weight", 99, "kg", at)])
    params = {"member_id": other_member}
    foreign_member = await client.get(
        f"/families/{family}/measurements/index", params=params, headers=_auth(token)
    )
    foreign_family = await client.get(
        f"/families/{other_family}/measurements/index", params=params, headers=_auth(token)
    )
    unnamed = await client.get(f"/families/{family}/measurements/index", headers=_auth(token))
    assert foreign_member.status_code == 200, foreign_member.text
    assert foreign_member.json() == {"complete": True, "readings": []}
    assert foreign_family.status_code == 403, foreign_family.text
    assert unnamed.status_code == 422, unnamed.text


@pytest.mark.asyncio
async def test_the_short_read_keeps_the_raw_read_limit(client, monkeypatch):
    token, family, member = await _signup(client, "limit@example.com")
    now = datetime.datetime.now(tz=UTC)
    await _log(
        client,
        token,
        family,
        [_reading(member, "weight", 70, "kg", now - datetime.timedelta(days=n)) for n in range(12)],
    )
    monkeypatch.setattr(index_service, "COMPLETE_READINGS", 0)
    monkeypatch.setattr(index_service, "RAW_READING_CAP", 11)
    refused = await client.get(
        f"/families/{family}/measurements/index", params={"member_id": member}, headers=_auth(token)
    )
    assert refused.status_code == 422, refused.text

    # Too many rows are refused before any is ranked, though a dense series opens only a few.
    ranked = AsyncMock()
    monkeypatch.setattr(index_service, "_read_part", ranked)
    refused = await client.get(
        f"/families/{family}/measurements/index", params={"member_id": member}, headers=_auth(token)
    )
    assert refused.status_code == 422, refused.text
    ranked.assert_not_awaited()
    assert refused.json()["detail"]["code"] == "raw_window_too_large"


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_measurement_index_admission(pg_client, monkeypatch):
    """The reviewed row's evidence: the real script on real Redis, through the real route."""
    from redis.asyncio import Redis

    import app.api.measurement as measurement_api
    from app.deps import get_redis
    from app.main import app

    token, family, member = await _signup(pg_client, f"index-{uuid.uuid4().hex}@example.com")
    path = f"/families/{family}/measurements/index"
    params = {"member_id": member}
    key = f"rl:measurements-index:family:{family}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await pg_client.get(path, params=params, headers=_auth(token))
            assert first.status_code == 200, first.text
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 120)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            monkeypatch.setattr(measurement_api, "get_member", forbidden)
            monkeypatch.setattr(measurement_api, "measurement_index", forbidden)
            refused = await pg_client.get(path, params=params, headers=_auth(token))
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


def test_the_route_has_its_own_closed_family_budget():
    from app.config import Settings
    from scripts.limiter_policy import limiter_registry

    budget = limiter_registry(Settings())["measurements.index.family"]
    assert (budget.key_source, budget.ceiling, budget.window_seconds, budget.outage_mode) == (
        "family",
        120,
        60,
        "closed",
    )
    [ref] = budget.enforcement
    assert ref.regression_node == (
        "tests/test_measurement_index.py::test_measurement_index_admission"
    )
