"""Every server computation shares the authenticated canonical projection."""

import datetime
import os

import pytest

from app.models.measurement import MetricType
from app.services.measurement import (
    MeasurementValue,
    decrypt_measurement,
    measurement_computation,
    write_measurement_value,
)
from app.services.measurement_policy import PolicyContext, resolve_measurement_policy
from app.services.measurement_summary import (
    SummaryReading,
    SummarySeriesKey,
    reduce_measurement_summary,
)
from app.services.measurement_units import canonical_unit
from app.services.measurement_window import MeasurementWindow
from tests.test_measurement_canonical_storage import AT, cipher, row


def canonical_summary(rows, zone="UTC"):
    head = rows[0][0]
    key = SummarySeriesKey(
        head.member_id, head.metric_type, head.custom_metric, canonical_unit(head.metric_type)
    )
    readings = []
    for m, r in rows:
        p = measurement_computation(m, r)
        readings.append(
            SummaryReading(
                m.id,
                m.measured_at.replace(tzinfo=datetime.UTC),
                p.value if p else None,
                p.value2 if p else None,
            )
        )
    return reduce_measurement_summary(
        readings,
        key=key,
        policy=resolve_measurement_policy(
            key.metric_type, key.unit, None, PolicyContext(), custom_metric=key.custom_metric
        ),
        window=MeasurementWindow(None, None, zone, False),
        generated_at=AT,
        complete=True,
        hist_bins=4,
        agp_slots=48,
    ).model_dump()


def checked(metric, unit, value, value2=None):
    m = row(metric, unit)
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(value, value2, None), mode="archive")
    return m, decrypt_measurement(c, m)


@pytest.mark.parametrize("zone", ["Europe/London", "Asia/Kathmandu"])
@pytest.mark.parametrize(
    "metric,items,mean,unit",
    [
        (
            MetricType.blood_glucose,
            [("mg/dL", 90.091, None), ("mmol/L", 5, None), ("cups", 999, None)],
            5,
            "mmol/L",
        ),
        (
            MetricType.temperature,
            [("°F", 98.6, None), ("°C", 37, None), ("cups", 9, None)],
            37,
            "°C",
        ),
        (MetricType.inr, [("", 1.2, None), (None, 1.2, None), ("cups", 9, None)], 1.2, ""),
        (
            MetricType.blood_pressure,
            [("kPa", 16, 10), ("mmHg", 120.00992, None), ("cups", 9, None)],
            120.00992,
            "mmHg",
        ),
    ],
)
def test_summary_projects_before_every_reducer(zone, metric, items, mean, unit):
    rows = [checked(metric, *item) for item in items for _ in range(3)]
    # Include a naive SQLite timestamp and DST-day vectors; both mean UTC here.
    for i, (m, _) in enumerate(rows):
        m.measured_at = datetime.datetime(2026, 10, 25, 0, 30) + datetime.timedelta(
            hours=i // 3, minutes=i % 3
        )
    s = canonical_summary(rows, zone)
    assert s["mean"] == pytest.approx(mean)
    assert (s["n"], s["n_total"], s["excluded_unconvertible"], s["unit"]) == (6, 9, 3, unit)
    assert {v["hour"]: v["n"] for v in s["by_hour"]} == (
        {1: 6} if zone == "Europe/London" else {6: 3, 7: 3}
    )
    assert [(v["slot"], v["n"]) for v in s["profile"]] == (
        [(3, 6)] if zone == "Europe/London" else [(12, 3), (14, 3)]
    )
    if metric == MetricType.blood_pressure:
        assert s["value2"]["n"] == 3 and s["value2"]["mean"] == pytest.approx(75.0062)


def test_all_excluded_has_null_statistics_and_no_profile():
    s = canonical_summary([checked(MetricType.blood_glucose, "cups", 99)])
    assert s["n"] == 0 and s["n_total"] == s["excluded_unconvertible"] == 1
    assert s["unavailable_reason"] == "no_convertible_values"
    for key in ("mean", "min", "max", "first", "last", "sd", "sd_population"):
        assert s[key] is None
    for key in ("histogram", "profile", "bands", "by_hour", "by_weekday"):
        assert s[key] == []


async def seed_archival(
    family, member, *, metric=MetricType.blood_glucose, unit="cups", value=99, custom=None, at=AT
):
    import uuid

    from app import db
    from app.models.measurement import Measurement, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    async with db.SessionLocal() as session:
        m = Measurement(
            id=uuid.uuid4(),
            family_id=uuid.UUID(str(family)),
            member_id=uuid.UUID(str(member)),
            metric_type=metric,
            custom_metric=custom,
            unit=unit,
            measured_at=at,
            source=ObservationSource.manual,
            value_ciphertext=b"",
        )
        async with open_family_cipher(
            session, m.family_id, Principal.worker("test"), reason="archive fixture"
        ) as c:
            write_measurement_value(
                c, m, reading=MeasurementValue(value, None, None), mode="archive"
            )
        session.add(m)
        await session.commit()
        return m.id


@pytest.mark.asyncio
async def test_excluded_summary_and_outlier_preserve_originals(client):
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "excluded-read@example.com")
    await seed_archival(fid, member)
    bounds = {"start": "2026-10-02T00:00:00Z", "end": "2026-10-04T00:00:00Z", "member_id": member}
    response = await client.get(
        f"/families/{fid}/measurements/summary", headers=_auth(token), params=bounds
    )
    assert response.status_code == 200, response.text
    s = response.json()[0]
    assert (
        s["n"],
        s["n_total"],
        s["excluded_unconvertible"],
        s["mean"],
        s["unavailable_reason"],
    ) == (0, 1, 1, None, "no_convertible_values")
    response = await client.get(
        f"/families/{fid}/measurements/outliers", headers=_auth(token), params=bounds
    )
    assert response.status_code == 200, response.text
    assert response.json()[0]["reason"] == "Unit needs review — excluded from calculations"
    assert (response.json()[0]["value"], response.json()[0]["unit"]) == (99, "cups")


@pytest.mark.asyncio
async def test_custom_units_are_separate_summary_axes(client):
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "custom-axes@example.com")
    for unit, value in [("cups", 2), ("scoops", 8), ("", 3)]:
        await seed_archival(
            fid, member, metric=MetricType.other, unit=unit, value=value, custom="Scoops"
        )
    response = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={
            "member_id": member,
            "metric_type": "other",
            "custom_metric": "Scoops",
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert response.status_code == 200, response.text
    assert {(s["unit"], s["mean"], s["n"]) for s in response.json()} == {
        ("cups", 2, 1),
        ("scoops", 8, 1),
        ("", 3, 1),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("first_unit", [None, "", "scoops"])
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("grain", ["hour", "day"])
async def test_hub_bucket_units_cover_the_selected_window(client, first_unit, warm, grain):
    from app import db
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.context import TileError
    from app.services.hubs.series import load_measurement, read_buckets
    from app.services.hubs.windows import Win
    from app.services.measurement import backfill_rollups
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL
    from tests.hub_helpers import ctx, resolve_ctx

    _, fid, member = await ctx(client, "bucket-unit-window@example.com")
    first = AT.date()
    last = first + datetime.timedelta(days=1)
    for at, unit, value in [(AT, first_unit, 2), (AT + datetime.timedelta(days=1), "cups", 100)]:
        await seed_archival(
            fid, member, metric=MetricType.other, custom="Scoops", at=at, unit=unit, value=value
        )
    async with db.SessionLocal() as session:
        await backfill_rollups(session, fid, REPAIR_PRINCIPAL)
    async with resolve_ctx(fid, member) as context:
        if warm:
            for day in (first, last):
                _, mixed = await read_buckets(context, MetricType.other, "Scoops", grain, day, day)
                assert mixed is False
        buckets, mixed = await read_buckets(context, MetricType.other, "Scoops", grain, first, last)
        assert [b.mean for b in buckets] == [2, 100]
        assert mixed is True
        # Reading a wider window must not poison either single-unit day in the cache.
        for day in (first, last):
            _, mixed = await read_buckets(context, MetricType.other, "Scoops", grain, day, day)
            assert mixed is False
        with pytest.raises(TileError) as error:
            await load_measurement(
                context,
                SeriesRef(domain="measurement", key="other:Scoops"),
                Win(
                    datetime.datetime.combine(first, datetime.time.min, tzinfo=datetime.UTC),
                    datetime.datetime.combine(last, datetime.time.max, tzinfo=datetime.UTC),
                    preset="all",
                ),
            )
        assert (error.value.status, error.value.reason) == ("unavailable", None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edge_unit,cached_mixed,expected", [("", False, True), ("cups", True, False)]
)
async def test_hub_bucket_units_include_only_selected_boundary_slices(
    monkeypatch, edge_unit, cached_mixed, expected
):
    from types import SimpleNamespace

    from app.services.hubs import series
    from app.services.hubs.windows import Win

    start = datetime.datetime(2026, 10, 3, 12, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=2)
    interior = series.Bucket(
        start + datetime.timedelta(days=1), 1, 100, 100, 100, 100, 0, None, None, None, None, "cups"
    )

    async def cached(*args, **kwargs):  # read_buckets takes window=
        return [interior], cached_mixed

    async def raw(context, metric, custom, left, right):
        return [series.Reading(left, 2, unit=edge_unit)] if left == start else []

    monkeypatch.setattr(series, "read_buckets", cached)
    monkeypatch.setattr(series, "read_raw", raw)
    _, mixed = await series.window_buckets(
        SimpleNamespace(memo={}), MetricType.other, "Scoops", "day", Win(start, end)
    )
    assert mixed is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("stat", ["mean", "min", "max", "latest"])
@pytest.mark.parametrize(
    "metric,custom,first_unit,last_unit,first_value,last_value,compatible,unit",
    [
        (MetricType.other, "Scoops", None, "cups", 2, 100, False, "cups"),
        (MetricType.other, "Scoops", "", "cups", 2, 100, False, "cups"),
        (MetricType.other, "Scoops", "scoops", "cups", 2, 100, False, "cups"),
        (MetricType.other, "Scoops", "cups", "cups", 2, 100, True, "cups"),
        (MetricType.other, "Scoops", None, "", 2, 100, True, None),
        (MetricType.blood_glucose, None, None, "mmol/L", 2, 7, True, "mmol/L"),
        (MetricType.blood_glucose, None, "mg/dL", "", 90.091, 7, True, "mmol/L"),
    ],
)
async def test_hub_period_deltas_require_compatible_units(
    client, stat, metric, custom, first_unit, last_unit, first_value, last_value, compatible, unit
):
    from tests.hub_helpers import ctx, hub_data, stat_tile

    token, fid, member = await ctx(client, "period-unit-delta@example.com")
    # Five unitless 2s before the window, then five 100 cups inside it.
    for first_day, reading_unit, value in [
        (datetime.datetime(2026, 9, 27, 12, tzinfo=datetime.UTC), first_unit, first_value),
        (datetime.datetime(2026, 10, 4, 12, tzinfo=datetime.UTC), last_unit, last_value),
    ]:
        for i in range(5):
            await seed_archival(
                fid,
                member,
                metric=metric,
                custom=custom,
                unit=reading_unit,
                value=value,
                at=first_day + datetime.timedelta(days=i),
            )
    key = f"other:{custom}" if custom else metric.value
    tiles = [stat_tile("stat", key, stat, compare="previous_period")]
    if stat != "latest":  # Compare tiles support aggregate stats, not latest.
        tiles.append(
            {
                "id": "compare",
                "kind": "compare",
                "refs": [{"domain": "measurement", "key": key}],
                "stat": stat,
            }
        )
    result = await hub_data(
        client,
        token,
        fid,
        member,
        tiles,
        window={"start": "2026-10-03", "end": "2026-10-09"},
    )
    if not compatible:
        for tile in result.values():
            assert (tile["status"], tile["reason"]) == ("unavailable", None)
            assert tile["stat"] is None and tile["compare"] is None
        return
    expected_previous = 5 if first_unit == "mg/dL" else first_value
    assert result["stat"]["status"] == "ok"
    data = result["stat"]["stat"]
    assert (data["previous_n"], data["n"], data["unit"] or None) == (5, 5, unit)
    assert (data["previous"], data["value"], data["delta"]) == pytest.approx(
        (expected_previous, last_value, last_value - expected_previous)
    )
    if stat != "latest":
        assert result["compare"]["status"] == "ok"
        compared = result["compare"]["compare"]["rows"][0]
        assert (compared["a_n"], compared["b_n"], compared["unit"], compared["withheld"]) == (
            5,
            5,
            unit,
            False,
        )
        assert compared["delta"] == pytest.approx(last_value - expected_previous)


@pytest.mark.asyncio
async def test_hub_stat_previous_period_rejects_incompatible_lab_units(client):
    from tests.hub_helpers import ctx, hub_data
    from tests.test_hub_analysis import seed_labs

    token, fid, member = await ctx(client, "lab-period-units@example.com")
    await seed_labs(
        fid,
        member,
        "vitamin_x",
        [(n, 2, "ng/mL") for n in range(20, 25)] + [(n, 100, "nmol/L") for n in range(1, 6)],
    )
    out = await hub_data(
        client,
        token,
        fid,
        member,
        [
            {
                "id": "stat",
                "kind": "stat",
                "ref": {"domain": "lab", "key": "vitamin_x"},
                "stat": "mean",
                "compare": "previous_period",
            }
        ],
        window={"preset": "14d"},
    )
    assert (out["stat"]["status"], out["stat"]["reason"], out["stat"]["stat"]) == (
        "unavailable",
        None,
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("grain", ["hour", "day"])
@pytest.mark.parametrize("edge", ["start", "end"])
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("outside_minutes", [5, 65])
async def test_hub_stored_mixed_boundary_bucket_is_trimmed_before_unit_check(
    client, grain, edge, warm, outside_minutes
):
    from app import db
    from app.services.hubs.context import TileError
    from app.services.hubs.series import read_buckets, window_buckets
    from app.services.hubs.windows import Win
    from app.services.measurement import backfill_rollups
    from app.services.measurement_canonical_repair import REPAIR_PRINCIPAL
    from tests.hub_helpers import ctx, resolve_ctx

    _, fid, member = await ctx(client, "stored-boundary-units@example.com")
    start = datetime.datetime(2026, 10, 3, 12, 5, tzinfo=datetime.UTC)
    end = datetime.datetime(2026, 10, 5, 12, 5, tzinfo=datetime.UTC)
    offset = datetime.timedelta(minutes=outside_minutes)
    outside = start - offset if edge == "start" else end + offset
    inside = [
        start + datetime.timedelta(minutes=5),
        start + datetime.timedelta(days=1, minutes=25),
        end - datetime.timedelta(minutes=5),
    ]
    for at, reading_unit, value in [(outside, "scoops", 999)] + [(at, "cups", 2) for at in inside]:
        await seed_archival(
            fid,
            member,
            metric=MetricType.other,
            custom="Scoops",
            at=at,
            unit=reading_unit,
            value=value,
        )
    async with db.SessionLocal() as session:
        await backfill_rollups(session, fid, REPAIR_PRINCIPAL)
    async with resolve_ctx(fid, member) as context:
        if warm:
            # Warm through the real reader, retaining the incompatible unit metadata.
            _, mixed = await read_buckets(
                context, MetricType.other, "Scoops", grain, start.date(), end.date()
            )
            assert mixed is True
        buckets, mixed = await window_buckets(
            context, MetricType.other, "Scoops", grain, Win(start, end)
        )
        assert mixed is False
        assert [(b.unit, b.count, b.mean, b.lo, b.hi) for b in buckets] == [
            ("cups", 1, 2, 2, 2)
        ] * 3
        # The same cached rollups still reject the mixture when it is retained.
        retained = Win(start - datetime.timedelta(hours=2), end + datetime.timedelta(hours=2))
        _, mixed = await window_buckets(context, MetricType.other, "Scoops", grain, retained)
        assert mixed is True
        from app.schemas.hubs import SeriesRef
        from app.services.hubs.series import load_measurement

        with pytest.raises(TileError) as error:
            await load_measurement(
                context, SeriesRef(domain="measurement", key="other:Scoops"), retained
            )
        assert (error.value.status, error.value.reason) == ("unavailable", None)


@pytest.mark.asyncio
async def test_hub_raw_glucose_and_latest_exclusion(client):
    from tests.hub_helpers import add_reading, add_supplement, ctx, hub_data, stat_tile

    token, fid, member = await ctx(client, "canonical-hub@example.com")
    now = datetime.datetime.now(datetime.UTC)
    await add_supplement(client, token, fid, member, "PRIVATE_CANARY", private=True)
    await add_reading(
        client,
        token,
        fid,
        member,
        "blood_glucose",
        90.091,
        now - datetime.timedelta(minutes=2),
        unit="mg/dL",
    )
    await add_reading(
        client,
        token,
        fid,
        member,
        "blood_glucose",
        5,
        now - datetime.timedelta(minutes=1),
        unit="mmol/L",
    )
    await seed_archival(fid, member, at=now)
    data = await hub_data(
        client,
        token,
        fid,
        member,
        [
            stat_tile("latest", "blood_glucose", "latest"),
            stat_tile("mean", "blood_glucose", "mean"),
            {
                "id": "compare",
                "kind": "compare",
                "refs": [{"domain": "measurement", "key": "blood_glucose"}],
                "stat": "mean",
            },
            {
                "id": "chart",
                "kind": "chart",
                "ref": {"domain": "measurement", "key": "blood_glucose"},
            },
        ],
        window={"preset": "7d"},
    )
    assert data["latest"]["status"] == "unavailable"
    assert data["latest"]["detail"]["excluded"] == 1
    assert data["mean"]["stat"]["value"] == 5
    assert data["compare"]["detail"]["excluded"] == 1
    assert data["chart"]["series"]["series"][0]["excluded"] == 1
    assert {p["v"] for p in data["chart"]["series"]["series"][0]["points"]} == {5}
    assert "PRIVATE_CANARY" not in str(data)


@pytest.mark.asyncio
async def test_summary_cap_is_typed_instead_of_partial_success(client, monkeypatch):
    from app.services.measurement import SeriesResult
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "canonical-cap@example.com")
    await seed_archival(fid, member)

    async def capped(*args, **kwargs):
        return SeriesResult([], exploded_truncated=1)

    monkeypatch.setattr("app.services.measurement_summary.read_series", capped)
    response = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={
            "member_id": member,
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "measurement_summary_too_large",
        "message": "Choose a shorter date range to calculate this summary.",
    }


@pytest.mark.asyncio
async def test_rag_chunk_only_latest_is_canonical_and_private_sources_are_absent(
    client, monkeypatch
):
    import uuid
    from types import SimpleNamespace

    from app import db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal
    from tests.hub_helpers import add_supplement
    from tests.test_clinical_correctness import FIXTURE, pack_clinical_rows, seed_clinical_readings
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "canonical-rag@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    ids = await seed_clinical_readings(client, token, fid, member)
    await pack_clinical_rows(fid, member, ids)
    # The assistant's provenance gate (private egress) cites admitted measurement ROWS and
    # packed chunks are not a processing source, so the snapshot needs one live row of another
    # series; the glucose series itself stays chunk-only.
    live = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "heart_rate",
            "value": 61,
            "unit": "bpm",
            "measured_at": FIXTURE["as_of"],
        },
    )
    assert live.status_code == 201, live.text
    await add_supplement(
        client, token, uuid.UUID(fid), uuid.UUID(member), "PRIVATE_CANARY", private=True
    )

    class Fixed(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(FIXTURE["as_of"]).astimezone(tz)

    proxy = SimpleNamespace(
        **{name: getattr(datetime, name) for name in dir(datetime) if not name.startswith("__")}
    )
    proxy.datetime = Fixed
    monkeypatch.setattr("app.services.measurement.datetime", proxy)
    async with db.SessionLocal() as session:
        chunks = await gather_structured_context(
            session,
            uuid.UUID(fid),
            Principal.worker("test"),
            user_id=uuid.UUID(uid),
            member_id=uuid.UUID(member),
        )
    text = " ".join(c.text for c in chunks)
    assert "blood_glucose 12" in text and "mmol/L" in text
    assert "PRIVATE_CANARY" not in text


@pytest.mark.pg
@pytest.mark.skipif(
    not os.environ.get("DM_TEST_DATABASE_URL"), reason="DM_TEST_DATABASE_URL is not configured"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["rows", "pending", "chunks", "mixed"])
async def test_pg_canonical_readers_keep_the_five_observations(pg_client, layout):
    import uuid

    from tests.test_clinical_correctness import (
        CLINICAL_BOUNDS,
        pack_clinical_rows,
        seed_clinical_readings,
    )
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(pg_client, f"canonical-pg-{uuid.uuid4().hex[:10]}@example.com")
    ids = await seed_clinical_readings(pg_client, token, fid, member)
    if layout != "rows":
        await pack_clinical_rows(
            fid, member, ids, pending=layout == "pending", mixed=layout == "mixed"
        )
    r = await pg_client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={"member_id": member, "metric_type": "blood_glucose", **CLINICAL_BOUNDS},
    )
    assert r.status_code == 200, r.text
    assert r.json()[0]["mean"] == pytest.approx(7.58)
    assert (r.json()[0]["n"], r.json()[0]["n_total"]) == (5, 5)


@pytest.mark.asyncio
async def test_trigger_daily_means_use_canonical_inputs_and_count_exclusions(client, monkeypatch):
    import uuid

    from app import db
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import triggers
    from app.services.condition_pack_catalog import SRC_MEASUREMENT, ConditionPack, Feature
    from tests.test_measurement_summary import _ctx

    token, fid, member = await _ctx(client, "canonical-trigger@example.com")
    for unit, value in [("mg/dL", 90.091), ("mmol/L", 5), ("cups", 999)]:
        await seed_archival(fid, member, unit=unit, value=value)
    pack = ConditionPack(
        "fixture",
        "Fixture",
        (),
        (),
        (
            Feature(
                "glucose", "Glucose", SRC_MEASUREMENT, "continuous", "high", metric="blood_glucose"
            ),
        ),
    )
    seen = {}

    def analyze(pack, attacks, series, window):
        seen.update(series)
        return {"status": "locked", "findings": []}

    monkeypatch.setattr(triggers, "analyze_pack", analyze)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="trigger fixture"
        ) as c:
            result = await triggers.compute_triggers(
                session, uuid.UUID(fid), uuid.UUID(member), c, pack, start=AT.date(), end=AT.date()
            )
    assert seen["glucose"] == {AT.date(): 5}
    assert result["measurement_excluded_unconvertible"] == 1


def test_dimensionless_threshold_unit_is_declared_by_an_empty_string():
    from app.services.measurement_summary import canonical_thresholds

    assert canonical_thresholds(MetricType.inr, [2, 3], "") == [2, 3]


@pytest.mark.asyncio
async def test_hub_latest_cumulative_cannot_replace_excluded_newest(client):
    from tests.hub_helpers import add_reading, ctx, hub_data, stat_tile

    token, fid, member = await ctx(client, "steps-latest-unavailable@example.com")
    now = datetime.datetime.now(datetime.UTC)
    await add_reading(
        client, token, fid, member, "steps", 10, now - datetime.timedelta(minutes=1), unit="steps"
    )
    await seed_archival(fid, member, metric=MetricType.steps, at=now)
    out = await hub_data(
        client,
        token,
        fid,
        member,
        [stat_tile("latest", "steps", "latest")],
        window={"preset": "7d"},
    )
    assert out["latest"]["status"] == "unavailable"
    assert out["latest"]["detail"]["excluded"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric,unit,value", [(MetricType.steps, "steps", 10), (MetricType.blood_glucose, "mmol/L", 5)]
)
async def test_latest_exclusions_are_scoped_to_the_cached_interval(client, metric, unit, value):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.glance import compute_stat
    from app.services.hubs.series import read_raw
    from app.services.hubs.windows import Win
    from tests.hub_helpers import add_reading, ctx, resolve_ctx

    token, fid, member = await ctx(client, "latest-interval@example.com")
    now = datetime.datetime.now(datetime.UTC)
    await add_reading(
        client, token, fid, member, metric.value, value, now - datetime.timedelta(days=5), unit=unit
    )
    await seed_archival(fid, member, metric=metric, at=now)
    async with resolve_ctx(fid, member) as context:
        start = now - datetime.timedelta(days=7)
        await read_raw(context, metric, None, start, now)
        result = await compute_stat(
            context,
            SeriesRef(domain="measurement", key=metric.value),
            "latest",
            Win(start, now - datetime.timedelta(days=4)),
        )
    assert result.value == value


@pytest.mark.asyncio
async def test_bucket_exclusions_are_not_counted_twice_after_a_raw_cache_read(monkeypatch):
    from types import SimpleNamespace

    from app.services.hubs import series
    from app.services.hubs.windows import Win

    start = datetime.datetime(2026, 10, 3, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=1) - datetime.timedelta(microseconds=1)
    metric = MetricType.blood_glucose
    context = SimpleNamespace(
        memo={
            ("excluded", metric, None): [start + datetime.timedelta(hours=12)],
            ("bucket_excluded", metric, None, "day"): {(start.date(), -1): 1},
        }
    )

    async def cached(*args, **kwargs):  # read_buckets takes window=
        return [], False

    monkeypatch.setattr(series, "read_buckets", cached)
    await series.window_buckets(context, metric, None, "day", Win(start, end))
    assert context.memo[("window_excluded", metric, None, start, end)] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("secondary", [False, True])
async def test_outlier_conversion_does_not_add_unspecified_secondary_policy(client, secondary):
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "paired-outlier@example.com")
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_pressure",
            "unit": "kPa",
            "value": 16,
            "value2": 12,
            "measured_at": AT.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    body = {
        "member_id": member,
        "metric_type": "blood_pressure",
        "unit": "mmHg",
        "low": 100,
        "high": 140,
    }
    if secondary:
        body["value2_high"] = 80
    response = await client.put(f"/families/{fid}/metric-ranges", headers=_auth(token), json=body)
    assert response.status_code == 200, response.text
    response = await client.get(
        f"/families/{fid}/measurements/outliers",
        headers=_auth(token),
        params={
            "member_id": member,
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert response.status_code == 200, response.text
    assert len(response.json()) == int(secondary)
    if secondary:
        assert response.json()[0]["canonical_value2"] == pytest.approx(90.00744)
        assert response.json()[0]["value2"] == 12


@pytest.mark.asyncio
async def test_canonical_reads_do_not_cross_family_or_person_scope(client):
    import uuid

    from app import db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "canonical-scope-a@example.com")
    _, foreign_fid, foreign_member = await _ctx(client, "canonical-scope-b@example.com")
    await seed_archival(foreign_fid, foreign_member, value=991)
    params = {
        "member_id": foreign_member,
        "start": "2026-10-02T00:00:00Z",
        "end": "2026-10-04T00:00:00Z",
    }
    for suffix in ("", "/summary", "/outliers"):
        denied = await client.get(
            f"/families/{foreign_fid}/measurements{suffix}", headers=_auth(token), params=params
        )
        assert denied.status_code == 403, denied.text
        empty = await client.get(
            f"/families/{fid}/measurements{suffix}", headers=_auth(token), params=params
        )
        assert empty.status_code == 200 and empty.json() == []
    denied = await client.get(
        f"/families/{fid}/members/{foreign_member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "window_days": 14},
    )
    assert denied.status_code == 404, denied.text
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        facts = await gather_structured_context(
            session,
            uuid.UUID(fid),
            Principal.worker("test"),
            user_id=uuid.UUID(uid),
            member_id=uuid.UUID(foreign_member),
        )
    assert facts == []


@pytest.mark.asyncio
async def test_daily_rows_keep_each_custom_scale_of_a_mixed_day(client):
    """500 ml and 0.5 l of water on one day: one numeric row per scale, never one unitless row."""
    import uuid

    from app import db
    from app.models.measurement import MeasurementDailyRollup, MeasurementRollupState
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "mixed-custom-daily@example.com")
    async with db.SessionLocal() as session:
        conn = await session.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await conn.run_sync(lambda c: MeasurementRollupState.__table__.create(c, checkfirst=True))
        await session.commit()
    for i, (unit, value) in enumerate([("ml", 500), ("l", 0.5), ("ml", 250)]):
        await seed_archival(
            fid,
            member,
            metric=MetricType.other,
            custom="hydration",
            unit=unit,
            value=value,
            at=AT + datetime.timedelta(hours=i),
        )
    async with db.SessionLocal() as session:
        await backfill_rollups(session, uuid.UUID(fid), Principal.worker("test"))
    response = await client.get(
        f"/families/{fid}/measurements/daily",
        headers=_auth(token),
        params={
            "member_id": member,
            "metric_type": "other",
            "custom_metric": "hydration",
            "start": "2026-10-03",
            "end": "2026-10-03",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["coverage"]["complete"] is True
    days = response.json()["days"]
    assert [(d["unit"], d["count"], d["total"], d["mean"]) for d in days] == [
        ("l", 1, 0.5, 0.5),
        ("ml", 2, 750, 375),
    ]
    assert all(not d["mixed_units"] and d["unavailable_reason"] is None for d in days)
    assert sum(d["n_total"] for d in days) == 3


def test_dense_decimation_keeps_every_excluded_original():
    import uuid

    from app.services.measurement import _downsample_per_series
    from tests.test_measurement_canonical_storage import row as storage_row

    readings = []
    member = uuid.uuid4()
    for i in range(40):
        unit, value = ("cups", 999) if i % 8 == 0 else ("mmol/L", 5 + i / 10)
        m = storage_row(unit=unit)
        m.member_id = member
        m.measured_at = AT + datetime.timedelta(minutes=i)
        c = cipher(m)
        mode = "archive" if unit == "cups" else "interactive"
        write_measurement_value(c, m, reading=MeasurementValue(value, None, None), mode=mode)
        readings.append((m, decrypt_measurement(c, m)))
    excluded = {m.id for m, v in readings if measurement_computation(m, v) is None}
    assert len(excluded) == 5
    sampled = _downsample_per_series(readings, 10)
    assert excluded <= {m.id for m, _ in sampled}
    assert len(sampled) < len(readings)
    assert [m.measured_at for m, _ in sampled] == sorted(m.measured_at for m, _ in sampled)
    # A wholly unconvertible dense series keeps its originals for the review state.
    only_excluded = [(m, v) for m, v in readings if m.id in excluded]
    assert _downsample_per_series(only_excluded, 2) == only_excluded


@pytest.mark.asyncio
async def test_outlier_with_an_unconvertible_range_unit_is_listed_for_review(client):
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, member = await _ctx(client, "range-unit-outlier@example.com")
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 72,
            "measured_at": AT.isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    response = await client.put(
        f"/families/{fid}/metric-ranges",
        headers=_auth(token),
        json={"member_id": member, "metric_type": "heart_rate", "unit": "cups", "high": 1},
    )
    assert response.status_code == 200, response.text
    response = await client.get(
        f"/families/{fid}/measurements/outliers",
        headers=_auth(token),
        params={
            "member_id": member,
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert response.status_code == 200, response.text
    assert [(o["value"], o["reason"]) for o in response.json()] == [
        (72, "Unit needs review — your range can't be compared with this reading")
    ]


@pytest.mark.asyncio
async def test_family_wide_summary_names_each_member(client):
    from tests.test_measurement_summary import _auth, _ctx

    token, fid, self_id = await _ctx(client, "family-summary-members@example.com")
    created = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Partner"}
    )
    assert created.status_code in (200, 201), created.text
    partner = created.json()["id"]
    for who, kg in ((self_id, 70), (partner, 90)):
        response = await client.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": who,
                "metric_type": "weight",
                "unit": "kg",
                "value": kg,
                "measured_at": AT.isoformat(),
            },
        )
        assert response.status_code == 201, response.text
    response = await client.get(
        f"/families/{fid}/measurements/summary",
        headers=_auth(token),
        params={
            "metric_type": "weight",
            "start": "2026-10-02T00:00:00Z",
            "end": "2026-10-04T00:00:00Z",
        },
    )
    assert response.status_code == 200, response.text
    assert sorted((s["member_id"], s["mean"]) for s in response.json()) == sorted(
        [(self_id, 70), (partner, 90)]
    )
