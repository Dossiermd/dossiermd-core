"""Canonical-only private rollups; public original-value readers stay unchanged."""

import datetime
import json
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
    ObservationSource,
)
from app.security.boundary import open_family_cipher
from app.services import measurement as svc
from app.services.measurement import (
    MeasurementValue,
    _aggregate,
    _rollup_payload_usable,
    _RollupSample,
    rollup_stats,
)
from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL
from app.services.measurement_codec import ChunkSample
from tests.test_rollup_coverage import _auth, _ctx
from tests.test_rollup_coverage import rclient as rclient

AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


@pytest.mark.parametrize("unit,value", [("mg/dL", 180.182), ("mmol/L", 10.0)])
@pytest.mark.parametrize("storage", ["row", "chunk"])
async def test_hub_partial_boundaries_match_canonical_interior(rclient, unit, value, storage):
    from app.services.hubs.context import ResolveContext
    from app.services.hubs.series import window_buckets
    from app.services.hubs.windows import Win

    _, family, member = await _ctx(rclient, f"hub-boundary-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    start = AT.replace(hour=12, minute=30)
    end = start + datetime.timedelta(days=30)
    times = [start + datetime.timedelta(minutes=15), start + datetime.timedelta(hours=1), end]
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="hub fixture") as c:
            keys = set()
            for at in times:
                if storage == "row":
                    row = Measurement(
                        id=uuid.uuid4(),
                        family_id=fid,
                        member_id=mid,
                        metric_type=MetricType.blood_glucose,
                        unit=unit,
                        source=ObservationSource.device,
                        measured_at=at,
                        value_ciphertext=b"",
                    )
                    svc.write_measurement_value(c, row, reading=MeasurementValue(value, None, None))
                else:
                    row = MeasurementChunk(
                        id=uuid.uuid4(),
                        family_id=fid,
                        member_id=mid,
                        metric_type=MetricType.blood_glucose,
                        unit=unit,
                        source=ObservationSource.device,
                        day=at.date(),
                        start_at=at,
                        end_at=at,
                        count=1,
                        payload_ciphertext=b"",
                    )
                    svc.write_measurement_value(c, row, samples=[ChunkSample(at, value, None)])
                s.add(row)
                keys.add((mid, MetricType.blood_glucose, None, at.date()))
            await s.flush()
            await svc._refresh_rollups(
                s, family_id=fid, cipher=c, keys=keys, principal=REPAIR_PRINCIPAL
            )
            context = ResolveContext(
                session=s,
                family_id=fid,
                member_id=mid,
                cipher=c,
                principal=REPAIR_PRINCIPAL,
                **hub_context_args(),
            )
            buckets, mixed = await window_buckets(
                context, MetricType.blood_glucose, None, "hour", Win(start, end)
            )
            assert len(buckets) == 3
            assert [b.mean for b in buckets] == pytest.approx([10, 10, 10])
            assert {b.unit for b in buckets} == {"mmol/L"}
            assert mixed is False
            charged = context.budget.used
            assert await window_buckets(
                context, MetricType.blood_glucose, None, "hour", Win(start, end)
            ) == (buckets, False)
            assert context.budget.used == charged


@pytest.mark.parametrize("case", ["unconvertible", "cross-set-custom"])
async def test_hub_boundary_cannot_hide_incompatible_samples(rclient, case):
    from app.services.hubs.context import ResolveContext
    from app.services.hubs.series import window_buckets
    from app.services.hubs.windows import Win

    _, family, member = await _ctx(rclient, f"boundary-mixed-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    start = AT.replace(hour=12, minute=30)
    metric = MetricType.blood_glucose if case == "unconvertible" else MetricType.other
    custom = None if case == "unconvertible" else "custom drink"
    units = ["cups", "mmol/L"] if case == "unconvertible" else ["cups", "scoops"]
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, REPAIR_PRINCIPAL, reason="mixed boundary fixture"
        ) as c:
            for i, unit in enumerate(units):
                at = start + datetime.timedelta(minutes=15, hours=i)
                row = Measurement(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=mid,
                    metric_type=metric,
                    custom_metric=custom,
                    unit=unit,
                    source=ObservationSource.device,
                    measured_at=at,
                    value_ciphertext=b"",
                )
                svc.write_measurement_value(
                    c, row, reading=MeasurementValue(5, None, None), mode="archive"
                )
                s.add(row)
            await s.flush()
            await svc._refresh_rollups(
                s,
                family_id=fid,
                cipher=c,
                keys={(mid, metric, custom, AT.date())},
                principal=REPAIR_PRINCIPAL,
            )
            context = ResolveContext(
                session=s,
                family_id=fid,
                member_id=mid,
                cipher=c,
                principal=REPAIR_PRINCIPAL,
                **hub_context_args(),
            )
            end = start + datetime.timedelta(days=30)
            buckets, mixed = await window_buckets(context, metric, custom, "hour", Win(start, end))
            if case == "unconvertible":
                # Canonical units supersede the earlier fail-closed rule: an unconvertible boundary
                # sample is excluded from calculations and counted, never spliced in.
                assert mixed is False
                assert len(buckets) == 1 and buckets[0].unit == "mmol/L"
                assert context.memo[("window_excluded", metric, custom, start, end)] == 1
            else:
                assert mixed is True


@pytest.mark.parametrize("hour,inside", [(1, False), (13, True)])
async def test_hub_checks_only_buckets_inside_window(rclient, hour, inside):
    from app.services.hubs.context import ResolveContext
    from app.services.hubs.series import window_buckets
    from app.services.hubs.windows import Win

    _, family, member = await _ctx(rclient, f"hub-trim-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="hub trim fixture") as c:
            row = MeasurementDailyRollup(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                day=AT.date(),
                grain="hour",
                hour=hour,
                payload_ciphertext=b"",
            )
            excluded = _aggregate([sample(None, None, status="unconvertible", entered="cups")])
            row.payload_ciphertext = c.encrypt_str(
                json.dumps(excluded), context=row.aad_context("payload_ciphertext")
            )
            s.add(row)
            await s.flush()
            context = ResolveContext(
                session=s,
                family_id=fid,
                member_id=mid,
                cipher=c,
                principal=REPAIR_PRINCIPAL,
                **hub_context_args(),
            )
            win = Win(
                AT.replace(hour=12, minute=30),
                AT + datetime.timedelta(days=30, hours=12, minutes=30),
            )
            # An all-excluded bucket is counted inside the window (never an
            # error) and ignored outside it; a wider window still reads the same cached day.
            metric = MetricType.blood_glucose
            assert await window_buckets(context, metric, None, "hour", win) == ([], False)
            excluded = context.memo[("window_excluded", metric, None, win.start, win.end)]
            assert excluded == (1 if inside else 0)
            wider = Win(AT, win.end)
            assert await window_buckets(context, metric, None, "hour", wider) == ([], False)
            assert context.memo[("window_excluded", metric, None, wider.start, wider.end)] == 1


@pytest.mark.parametrize("hour,unavailable", [(1, False), (13, True)])
async def test_hub_rejects_a_corrupt_bucket_only_inside_the_window(rclient, hour, unavailable):
    """A bucket outside the window is never decrypted; an unusable one inside it fails closed."""
    from app.services.hubs.context import ResolveContext, TileError
    from app.services.hubs.series import window_buckets
    from app.services.hubs.windows import Win

    _, family, member = await _ctx(rclient, f"hub-corrupt-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="hub corrupt fixture") as c:
            row = MeasurementDailyRollup(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                day=AT.date(),
                grain="hour",
                hour=hour,
                payload_ciphertext=b"",
            )
            corrupt = {**_aggregate([sample(5.0)]), "v": 2}
            row.payload_ciphertext = c.encrypt_str(
                json.dumps(corrupt), context=row.aad_context("payload_ciphertext")
            )
            s.add(row)
            await s.flush()
            context = ResolveContext(
                session=s,
                family_id=fid,
                member_id=mid,
                cipher=c,
                principal=REPAIR_PRINCIPAL,
                **hub_context_args(),
            )
            win = Win(
                AT.replace(hour=12, minute=30),
                AT + datetime.timedelta(days=30, hours=12, minutes=30),
            )
            metric = MetricType.blood_glucose
            if unavailable:
                with pytest.raises(TileError, match="unavailable:internal_error"):
                    await window_buckets(context, metric, None, "hour", win)
            else:
                assert await window_buckets(context, metric, None, "hour", win) == ([], False)
            # A wider window must still validate the same day's cached payload.
            with pytest.raises(TileError, match="unavailable:internal_error"):
                await window_buckets(context, metric, None, "hour", Win(AT, win.end))


def sample(v, unit="mmol/L", *, i=0, status="ready", entered=None, value2=None):
    return _RollupSample(
        at_us=svc._utc_us(AT) + i,
        value=v,
        value2=value2,
        unit=unit,
        source="device",
        input_unit=entered or unit,
        original_unit=entered or unit,
        status=status,
    )


def test_v3_canonical_histogram_does_not_multiply_input_scales():
    values = [3.9, 5.0, 7.0, 10.0, 12.0]
    entered = ["mmol/L", "mg/dL", "mmol/L", "mg/dL", "mmol/L"]
    samples = [
        sample(v, i=i, entered=u) for i, (v, u) in enumerate(zip(values, entered, strict=True))
    ]
    samples.append(sample(None, None, i=6, entered="cups", status="unconvertible"))
    p = _aggregate(samples)
    assert (p["v"], p["count"], p["n_total"], p["excluded_unconvertible"]) == (4, 5, 6, 1)
    assert p["units"] == {"mmol/L": 5}
    assert p["input_units"] == {"mmol/L": 3, "mg/dL": 2, "cups": 1}
    assert p["sum"] == pytest.approx(37.9)
    assert rollup_stats(p)["mean"] == pytest.approx(7.58)
    assert (p["min"], p["max"]) == (3.9, 12)
    assert _rollup_payload_usable(p)
    assert not _rollup_payload_usable({**p, "v": 2})


def test_exclusion_only_bucket_has_no_statistic():
    p = _aggregate([sample(None, None, entered="cups", status="unconvertible")])
    assert (p["count"], p["n_total"], p["excluded_unconvertible"]) == (0, 1, 1)
    assert p["units"] == {}
    for key in ("sum", "min", "max", "first", "last", "m2", "sum2", "min_at", "max_at"):
        assert p[key] is None
    assert rollup_stats(p)["mean"] is None
    assert _rollup_payload_usable(p)


def test_custom_unit_subseries_never_share_arithmetic():
    p = _aggregate([sample(2, "cups", status="custom"), sample(3, "scoops", status="custom")])
    assert p["count"] == p["n_total"] == 2
    assert p["unavailable_reason"] == "mixed_custom_units"
    assert p["sum"] is None and rollup_stats(p)["mean"] is None
    assert {u: (a["count"], a["sum"]) for u, a in p["custom_subseries"].items()} == {
        "cups": (1, 2),
        "scoops": (1, 3),
    }
    assert _rollup_payload_usable(p)
    single = _aggregate([sample(2, "cups", status="custom"), sample(3, "cups", status="custom")])
    assert single["sum"] == 5 and rollup_stats(single)["mean"] == 2.5
    assert single["status"] == "custom"
    assert _rollup_payload_usable(single)


def test_reducer_does_not_clamp_negative_fractional_values():
    p = _aggregate([sample(-0.25), sample(0.125)])
    assert (p["min"], p["max"], p["sum"]) == (-0.25, 0.125, -0.125)


def test_provenance_changes_never_change_arithmetic_or_identity():
    samples = [sample(5 + i / 1_000_000, i=i) for i in range(3)]
    a = _aggregate(samples)
    b = _aggregate(
        [replace(s, input_unit="mg/dL", original_unit="entered spelling") for s in samples]
    )
    assert {k: v for k, v in a.items() if k not in ("input_units", "original_units")} == {
        k: v for k, v in b.items() if k not in ("input_units", "original_units")
    }
    assert a["m2"] == pytest.approx(2e-12, rel=1e-8)
    assert "original_unit" not in __import__("inspect").signature(svc._dedup_key).parameters


@pytest.mark.parametrize(
    "metric,unit,values,paired,want,want2",
    [
        (MetricType.temperature, "°F", [86, 98.6], [None, None], [30, 37], []),
        (MetricType.blood_pressure, "kPa", [16, 12], [10, None], [120.00992, 90.00744], [75.0062]),
        (MetricType.inr, "", [2.5, 2.6], [None, None], [2.5, 2.6], []),
        (MetricType.steps, "steps", [0, 0.125], [None, None], [0, 0.125], []),
    ],
)
def test_private_adapter_converts_observations_before_reduction(
    metric, unit, values, paired, want, want2
):
    from app.security.envelope import FamilyCipher

    cipher = FamilyCipher(str(uuid.uuid4()), bytearray(b"x" * 32))
    target = Measurement(metric_type=metric, unit=unit, source=ObservationSource.device)
    converted = [
        svc._canonical_rollup_sample(cipher, target, ChunkSample(AT, v, v2))
        for v, v2 in zip(values, paired, strict=True)
    ]
    p = _aggregate(converted)
    assert p["sum"] == pytest.approx(sum(want))
    assert (p["min"], p["max"]) == pytest.approx((min(want), max(want)))
    if want2:
        assert p["value2"]["count"] == len(want2)
        assert p["value2"]["sum"] == pytest.approx(sum(want2))
    assert p["units"] == {converted[0].unit: 2}
    cipher.close()


def hub_context_args():
    from zoneinfo import ZoneInfo

    from app.services.hubs.context import DecryptBudget

    return dict(
        tz=ZoneInfo("UTC"), now=AT, mode="app", journal_readable=False, budget=DecryptBudget(100)
    )


async def primary_snapshot(fid):
    async with db.SessionLocal() as s:
        return [
            (
                await s.execute(
                    select(model.__table__).where(model.family_id == fid).order_by(model.id)
                )
            ).all()
            for model in (Measurement, MeasurementChunk)
        ]


async def payloads(fid):
    async with db.SessionLocal() as s:
        rows = list(
            await s.scalars(
                select(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == fid)
            )
        )
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="rollup test") as c:
            return {
                (r.day, r.grain, r.hour): json.loads(
                    c.decrypt_str(r.payload_ciphertext, context=r.aad_context("payload_ciphertext"))
                )
                for r in rows
            }


@pytest.mark.parametrize(
    "storage", ["current-rows", "pending-rows", "v1-chunks", "v2-chunks", "invalidated-chunks"]
)
async def test_clinical_fixture_matches_inband_and_full_rebuild(rclient, storage):
    _, family, member = await _ctx(rclient, f"rollup-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    readings = json.loads(
        (Path(__file__).parent / "fixtures/clinical_correctness.json").read_text()
    )["readings"]
    keys = set()
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="rollup fixture") as c:
            for reading in readings:
                at = datetime.datetime.fromisoformat(reading["measured_at"]).astimezone(
                    datetime.UTC
                )
                if "chunks" in storage:
                    row = MeasurementChunk(
                        id=uuid.uuid4(),
                        family_id=fid,
                        member_id=mid,
                        metric_type=MetricType.blood_glucose,
                        unit=reading["unit"],
                        source=ObservationSource.device,
                        day=svc._rollup_day(at),
                        start_at=at,
                        end_at=at,
                        count=1,
                        payload_ciphertext=b"",
                    )
                    svc.write_measurement_value(
                        c, row, samples=[ChunkSample(at, reading["value"], None)], mode="archive"
                    )
                    if storage == "v1-chunks":
                        import zstandard

                        doc = {"fmt": 1, "t0": svc._utc_us(at), "dt": [], "v": [reading["value"]]}
                        row.payload_ciphertext = c.encrypt(
                            zstandard.ZstdCompressor().compress(json.dumps(doc).encode()),
                            context=row.aad_context("payload_ciphertext"),
                        )
                        row.canonical_version = None
                    elif storage == "invalidated-chunks":
                        row.canonical_version = 0
                        invalid = replace(
                            svc.decode_chunk(c, row)[0],
                            canonical_value=None,
                            canonical_value2=None,
                            canonical_unit=None,
                            canonical_status="unconvertible",
                        )
                        row.payload_ciphertext = c.encrypt(
                            svc.pack_samples([invalid]),
                            context=row.aad_context("payload_ciphertext"),
                        )
                else:
                    row = Measurement(
                        id=uuid.uuid4(),
                        family_id=fid,
                        member_id=mid,
                        metric_type=MetricType.blood_glucose,
                        unit=reading["unit"],
                        source=ObservationSource.device,
                        measured_at=at,
                        value_ciphertext=b"",
                    )
                    svc.write_measurement_value(
                        c,
                        row,
                        reading=MeasurementValue(reading["value"], None, None),
                        mode="archive",
                    )
                    if storage == "pending-rows":
                        row.canonical_status, row.canonical_version = "pending", None
                        row.canonical_value_ciphertext, row.canonical_unit = None, None
                s.add(row)
                keys.add((mid, MetricType.blood_glucose, None, svc._rollup_day(at)))
            await s.flush()
            await svc._refresh_rollups(
                s, family_id=fid, cipher=c, keys=keys, principal=REPAIR_PRINCIPAL
            )
        await s.commit()
    originals = await primary_snapshot(fid)
    before = await payloads(fid)
    day = next(p for (_, g, _), p in before.items() if g == "day")
    assert (day["count"], day["n_total"]) == (5, 5)
    assert day["sum"] == pytest.approx(37.9)
    assert rollup_stats(day)["mean"] == pytest.approx(7.58)
    hours = [p for (_, g, _), p in before.items() if g == "hour"]
    assert sum(p["count"] for p in hours) == day["count"]
    assert sum(p["sum"] for p in hours) == pytest.approx(day["sum"])
    mean = rollup_stats(day)["mean"]
    assert sum(
        p["m2"] + p["count"] * (rollup_stats(p)["mean"] - mean) ** 2 for p in hours
    ) == pytest.approx(day["m2"])
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL)
    assert await payloads(fid) == before
    assert await primary_snapshot(fid) == originals


async def test_row_wins_before_canonical_inclusion_and_microseconds_remain_distinct(rclient):
    _, family, member = await _ctx(rclient, "v3-row-wins@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="rollup fixture") as c:
            chunk = MeasurementChunk(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                unit="mg/dL",
                source=ObservationSource.device,
                day=AT.date(),
                start_at=AT,
                end_at=AT,
                count=1,
                payload_ciphertext=b"",
            )
            # A terminal unconvertible winning row must suppress a ready chunk at the same identity.
            svc.write_measurement_value(
                c,
                chunk,
                samples=[
                    ChunkSample(
                        AT,
                        90.091,
                        None,
                        canonical_value=5,
                        canonical_unit="mmol/L",
                        canonical_status="ready",
                        canonical_version=1,
                    )
                ],
                mode="archive",
            )
            row = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                unit="mg/dL",
                source=ObservationSource.device,
                measured_at=AT,
                value_ciphertext=b"",
            )
            svc.write_measurement_value(
                c, row, reading=MeasurementValue(90.091, None, None), mode="archive"
            )
            row.canonical_status = "unconvertible"
            row.canonical_value_ciphertext = row.canonical_unit = None
            other = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                unit="mmol/L",
                source=ObservationSource.device,
                measured_at=AT + datetime.timedelta(microseconds=1),
                value_ciphertext=b"",
            )
            svc.write_measurement_value(c, other, reading=MeasurementValue(12, None, None))
            s.add_all([chunk, row, other])
            await s.flush()
            await svc._refresh_rollups(
                s,
                family_id=fid,
                cipher=c,
                keys={(mid, MetricType.blood_glucose, None, AT.date())},
                principal=REPAIR_PRINCIPAL,
            )
        await s.commit()
    for p in (await payloads(fid)).values():
        assert (p["count"], p["n_total"], p["excluded_unconvertible"]) == (1, 2, 1)
        assert p["sum"] == 12
        assert p["max_at"].endswith(".000001+00:00")


@pytest.mark.parametrize("kind", ["excluded", "custom", "v2"])
async def test_numeric_consumers_refuse_unrepresentable_buckets(rclient, kind):
    from app.services.hubs.context import ResolveContext, TileError
    from app.services.hubs.series import read_buckets

    token, family, member = await _ctx(rclient, f"v3-guard-{kind}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    valid = _aggregate([sample(5)])
    bad = (
        _aggregate([sample(None, None, status="unconvertible", entered="cups")])
        if kind == "excluded"
        else _aggregate([sample(2, "cups", status="custom"), sample(3, "scoops", status="custom")])
        if kind == "custom"
        else {**valid, "v": 2}
    )
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="guard fixture") as c:
            for i, p in enumerate([valid, bad]):
                r = MeasurementDailyRollup(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.blood_glucose,
                    day=AT.date() + datetime.timedelta(days=i),
                    grain="day",
                    hour=-1,
                    payload_ciphertext=b"",
                )
                r.payload_ciphertext = c.encrypt_str(
                    json.dumps(p), context=r.aad_context("payload_ciphertext")
                )
                s.add(r)
        await s.commit()
    response = await rclient.get(
        f"/families/{family}/measurements/daily",
        headers=_auth(token),
        params={"member_id": member, "start": "2026-01-01", "end": "2026-01-02"},
    )
    assert response.status_code == 200, response.text
    if kind == "v2":
        assert response.json()["coverage"]["complete"] is False
        assert [p["mean"] for p in response.json()["days"]] == [5]
    elif kind == "custom":
        # One numeric row per custom scale, never a unitless null row.
        assert [(p["unit"], p["mean"]) for p in response.json()["days"]] == [
            ("mmol/L", 5),
            ("cups", 2),
            ("scoops", 3),
        ]
    else:
        assert [p["mean"] for p in response.json()["days"]] == [5, None]
        assert response.json()["days"][-1]["unavailable_reason"] == (
            "no_convertible_values" if kind == "excluded" else "mixed_custom_units"
        )
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="hub guard") as c:
            ctx = ResolveContext(
                session=s,
                family_id=fid,
                member_id=mid,
                principal=REPAIR_PRINCIPAL,
                cipher=c,
                **hub_context_args(),
            )
            if kind == "excluded":
                buckets, mixed = await read_buckets(
                    ctx,
                    MetricType.blood_glucose,
                    None,
                    "day",
                    AT.date(),
                    AT.date() + datetime.timedelta(days=1),
                )
                assert [b.mean for b in buckets] == [5] and not mixed
                return
            if kind == "custom":
                buckets, mixed = await read_buckets(
                    ctx,
                    MetricType.blood_glucose,
                    None,
                    "day",
                    AT.date(),
                    AT.date() + datetime.timedelta(days=1),
                )
                assert mixed is True
                assert [(b.unit, b.mean) for b in buckets] == [
                    ("mmol/L", 5),
                    ("cups", 2),
                    ("scoops", 3),
                ]
                return
            with pytest.raises(TileError) as refused:
                await read_buckets(
                    ctx,
                    MetricType.blood_glucose,
                    None,
                    "day",
                    AT.date(),
                    AT.date() + datetime.timedelta(days=1),
                )
            assert refused.value.status == "unavailable"
            assert refused.value.reason == ("internal_error" if kind == "v2" else None)
            assert not ctx.memo[("buckets", MetricType.blood_glucose, None, "day")]


def test_empty_and_missing_unit_histograms_share_the_empty_key():
    p = _aggregate(
        [
            replace(sample(2, "", status="custom"), input_unit=None, original_unit=None),
            sample(3, "", status="custom"),
        ]
    )
    assert p["units"] == p["input_units"] == p["original_units"] == {"": 2}
    assert p["sum"] == 5


async def test_exclusion_only_hours_are_rebuilt_and_coverage_is_processed(rclient):
    token, family, member = await _ctx(rclient, "v3-all-excluded@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="excluded fixture") as c:
            row = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.blood_glucose,
                unit="cups",
                source=ObservationSource.device,
                measured_at=AT,
                value_ciphertext=b"",
            )
            svc.write_measurement_value(
                c, row, reading=MeasurementValue(4, None, None), mode="archive"
            )
            s.add(row)
        await svc.mark_rollups_stale(s, fid)
        await s.commit()
    async with db.SessionLocal() as s:
        await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL)
    got = await payloads(fid)
    assert len(got) == 2
    for p in got.values():
        assert (p["count"], p["n_total"], p["excluded_unconvertible"]) == (0, 1, 1)
        assert p["sum"] is None and p["min_at"] is None
    async with db.SessionLocal() as s:
        assert (await svc.rollup_coverage(s, fid))["complete"] is True
    response = await rclient.get(
        f"/families/{family}/measurements/daily",
        headers=_auth(token),
        params={"member_id": member, "start": "2026-01-01", "end": "2026-01-01"},
    )
    assert response.status_code == 200
    assert response.json()["coverage"]["complete"]
    assert len(response.json()["days"]) == 1
    assert response.json()["days"][0]["mean"] is None
    assert response.json()["days"][0]["excluded_unconvertible"] == 1
    assert response.json()["days"][0]["unavailable_reason"] == "no_convertible_values"
