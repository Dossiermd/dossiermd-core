"""Unreadable measurement history is unavailable per tile, including shared reports."""

import datetime
import json
import logging
import uuid

import pytest
import zstandard

import app.db as db
from app.models.measurement import MeasurementChunk, MetricType, ObservationSource
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.measurement_codec import ChunkSample, pack_samples
from tests.hub_helpers import (
    GENERAL_BP,
    accept_range,
    add_reading,
    ctx,
    enable_flag,
    hub_data,
    stat_tile,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)
from tests.test_hub_share import fetch_shared, make_hub, mint


@pytest.mark.asyncio
async def test_value2_tiles_project_secondary_share_and_not_the_paired_share(client):
    token, fid, member = await ctx(client, "hub-secondary-summary@example.com")
    await accept_range(client, token, fid, member, "blood_pressure", "mmHg", **GENERAL_BP)
    t = datetime.datetime(2026, 10, 16, 8, tzinfo=datetime.UTC)
    pairs = [(130, 70), (110, 70), (85, 55), (118, 95), (110, 75), (110, None)]
    for i, (v, v2) in enumerate(pairs):
        await add_reading(
            client,
            token,
            fid,
            member,
            "blood_pressure",
            v,
            t + datetime.timedelta(minutes=i),
            value2=v2,
            unit="mmHg",
        )
    tiles = [stat_tile("paired-share", "blood_pressure", "in_range_pct")]
    for stat in ("in_range_pct", "mean", "count", "latest", "min", "max"):
        tiles.append(
            stat_tile(
                f"dia-{stat}",
                "blood_pressure",
                stat,
                ref={"domain": "measurement", "key": "blood_pressure", "field": "value2"},
            )
        )
    results = await hub_data(
        client,
        token,
        fid,
        member,
        tiles,
        window={"start": "2026-10-03", "end": "2026-10-16"},
        tz="Asia/Kathmandu",
    )
    assert results["paired-share"]["stat"]["value"] == 40
    assert results["dia-in_range_pct"]["stat"]["value"] == 60
    assert results["dia-in_range_pct"]["stat"]["n"] == 5
    assert results["dia-mean"]["stat"]["value"] == 73
    assert results["dia-count"]["stat"]["value"] == 5
    assert results["dia-min"]["stat"]["value"] == 55
    assert results["dia-max"]["stat"]["value"] == 95
    assert results["dia-latest"]["status"] == "unavailable"
    assert results["dia-latest"]["reason"] == "missing_pair"
    assert results["dia-latest"]["stat"] is None
    s = results["dia-in_range_pct"]["measurement_summary"]
    assert s["value2"]["trend"]["delta"] == 5 and s["percentages"]["within"] == 40


@pytest.mark.asyncio
async def test_rich_glucose_uses_complete_policy_in_app_and_refuses_long_windows(client):
    from tests.test_clinical_correctness import seed_clinical_readings
    from tests.test_measurement_summary_loader import seed_policy_condition

    token, fid, member = await ctx(client, "hub-glucose-policy@example.com")
    await seed_clinical_readings(client, token, fid, str(member))
    await seed_policy_condition(client, token, fid, member, code_system="icd10", code="E10")
    await accept_range(client, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    tiles = [{"id": "g", "kind": "glucose"}, stat_tile("share", "blood_glucose", "in_range_pct")]
    results = await hub_data(
        client,
        token,
        fid,
        member,
        tiles,
        window={"start": "2026-10-03", "end": "2026-10-16"},
        tz="Europe/London",
    )
    s = results["g"]["glucose_summary"]
    assert results["g"]["status"] == "ok" and s["complete"] is True
    assert s["resolved_range"]["high"] == 10 and s["mean"] == pytest.approx(7.58)
    assert results["share"]["stat"]["value"] == s["percentages"]["within"]
    long = await hub_data(
        client, token, fid, member, tiles, window={"start": "2026-01-01", "end": "2026-10-16"}
    )
    for tile in long.values():
        assert (tile["status"], tile["reason"]) == ("unavailable", "window_too_long")
        assert tile["glucose_summary"] is None and tile["stat"] is None


@pytest.mark.usefixtures("enforced_mode")  # The share mint is reviewed
@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["app", "share"])
@pytest.mark.parametrize("version", [1, 2])
async def test_corrupt_chunk_leaves_no_partial_tile_data(client, caplog, surface, version):
    token, fid, member = await ctx(client, f"hub-corrupt-{surface}-{version}@example.com")
    now = datetime.datetime.now(datetime.UTC)
    await add_reading(client, token, fid, member, "weight", 72, now, unit="kg")
    await add_reading(client, token, fid, member, "blood_glucose", 5, now, unit="mmol/L")
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="test"
        ) as cipher:
            for days_ago in (3, 2):
                at = now - datetime.timedelta(days=days_ago)
                payload = pack_samples([ChunkSample(at, 70, None)])
                if days_ago == 2:
                    doc = json.loads(zstandard.ZstdDecompressor().decompress(payload))
                    doc["fmt"] = version
                    del doc["cv" if version == 2 else "v"]
                    payload = zstandard.ZstdCompressor().compress(json.dumps(doc).encode())
                chunk = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=member,
                    metric_type=MetricType.weight,
                    source=ObservationSource.device,
                    unit="kg",
                    day=at.date(),
                    start_at=at,
                    end_at=at,
                    count=1,
                    payload_ciphertext=b"",
                )
                chunk.payload_ciphertext = cipher.encrypt(
                    payload, context=chunk.aad_context("payload_ciphertext")
                )
                session.add(chunk)
                if days_ago == 2:
                    corrupt_id = chunk.id
        await session.commit()
    tiles = [
        {"id": "bad-chart", "kind": "chart", "ref": {"domain": "measurement", "key": "weight"}},
        stat_tile("bad-stat", "weight", "mean"),
        stat_tile("healthy", "blood_glucose"),
        {"id": "note", "kind": "note", "text": "Bring the meter"},
    ]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        if surface == "app":
            results = await hub_data(client, token, fid, member, tiles, window={"preset": "7d"})
        else:
            await enable_flag("hub_builder")
            hub = await make_hub(client, token, fid, member, tiles)
            response = await mint(client, token, fid, member, hub["id"], window_days=7)
            assert response.status_code == 201, response.text
            link = response.json()
            response = await fetch_shared(client, link["token"], link["password"])
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            assert response.json()["hub"]["unavailable"] is False
            results = {tile["tile_id"]: tile for tile in response.json()["hub"]["data"]["tiles"]}
    for key in ("bad-chart", "bad-stat"):
        result = results[key]
        assert result["status"] == "unavailable"
        assert result["series"] is None and result["stat"] is None
    assert results["healthy"]["status"] == "ok"
    assert results["healthy"]["stat"]["value"] == 5
    assert results["note"]["status"] == "ok"
    logs = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("app.services.measurement") or record.name == "dossiermd.hubs"
    ]
    assert logs and set(logs) == {f"measurement_data_unreadable chunk={corrupt_id}"}


@pytest.mark.asyncio
@pytest.mark.parametrize("vector_index", [1, 2])
@pytest.mark.parametrize("storage", ["rows", "chunks"])
async def test_partial_utc_bucket_excludes_outside_sentinel(client, vector_index, storage):
    from app.services.hubs.series import window_buckets
    from app.services.hubs.windows import Win
    from tests.hub_helpers import resolve_ctx
    from tests.measurement_window_cases import VECTORS, seed_window_case

    c = await seed_window_case(client, VECTORS[vector_index], storage, outside_value=40)
    fid = uuid.UUID(c["family"])
    async with resolve_ctx(fid, uuid.UUID(c["member"]), tz=c["tz"]) as context:
        buckets, mixed = await window_buckets(
            context,
            MetricType.blood_glucose,
            None,
            "day",
            Win(c["start"], c["end"] - datetime.timedelta(microseconds=1)),
        )
    assert not mixed
    assert sum(b.count for b in buckets) == 50
    assert sum(b.total for b in buckets) / 50 == pytest.approx(5.8)
    assert min(b.lo for b in buckets) == 5
    assert max(b.hi for b in buckets) == 25


@pytest.mark.asyncio
async def test_stat_latest_retains_resolved_range_category(client):
    token, fid, member = await ctx(client, "hub-stat-category@example.com")
    await accept_range(client, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    await add_reading(
        client,
        token,
        fid,
        member,
        "blood_glucose",
        5,
        datetime.datetime(2026, 10, 16, 8, tzinfo=datetime.UTC),
        unit="mmol/L",
    )
    result = await hub_data(
        client,
        token,
        fid,
        member,
        [stat_tile("latest", "blood_glucose")],
        window={"start": "2026-10-03", "end": "2026-10-16"},
    )
    assert result["latest"]["stat"]["in_range"] == "normal"


@pytest.mark.asyncio
async def test_stat_latest_has_no_category_without_a_personal_range(client):
    token, fid, member = await ctx(client, "hub-stat-no-range@example.com")
    await add_reading(
        client,
        token,
        fid,
        member,
        "blood_glucose",
        5,
        datetime.datetime(2026, 10, 16, 8, tzinfo=datetime.UTC),
        unit="mmol/L",
    )
    result = await hub_data(
        client,
        token,
        fid,
        member,
        [stat_tile("latest", "blood_glucose"), stat_tile("share", "blood_glucose", "in_range_pct")],
        window={"start": "2026-10-03", "end": "2026-10-16"},
    )
    assert result["latest"]["stat"]["in_range"] is None
    assert (result["share"]["status"], result["share"]["reason"]) == (
        "unavailable",
        "no_reference_band",
    )


@pytest.mark.asyncio
async def test_sparse_mean_tile_does_not_create_a_window_verdict(client):
    token, fid, member = await ctx(client, "hub-sparse-mean@example.com")
    await add_reading(
        client,
        token,
        fid,
        member,
        "blood_glucose",
        5,
        datetime.datetime(2026, 10, 16, 8, tzinfo=datetime.UTC),
        unit="mmol/L",
    )
    results = await hub_data(
        client,
        token,
        fid,
        member,
        [stat_tile("mean", "blood_glucose", "mean")],
        window={"start": "2026-10-03", "end": "2026-10-16"},
    )
    assert results["mean"]["stat"]["value"] == 5
    assert results["mean"]["stat"]["in_range"] is None
    assert not any(
        v["basis"] == "window_mean" for v in results["mean"]["measurement_summary"]["verdicts"]
    )
