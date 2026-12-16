"""Provider unit inventory and parser -> persisted-original compatibility gate.

Sources swept: health_import's seven parsers; oauth_health's Oura/Withings/
Polar/Strava/Fitbit/Dexcom mappers; libreview; HealthConnectManager.kt,
HealthKitManager.swift (including HK's export spelling); demo generator/personas.
CSV/Garmin/Apple also accept user/vendor unit text: registry aliases and custom
units are covered, rather than pretending their open vocabulary is finite.
"""

import datetime
import json
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.measurement import Measurement, MetricType
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services import health_import as hi
from app.services import oauth_health as oh
from app.services.measurement_import import commit_import, plan_import
from app.services.measurement_units import (
    MEASUREMENT_REGISTRY,
    measurement_ingest_unit,
    prepare_measurement_value,
)
from tests.edition import hosted, hosted_cases
from tests.test_health_import import (
    APPLE_XML,
    DEXCOM_CSV,
    GARMIN_WEIGHT_CSV,
    GFIT_CSV,
    LIBRE_CSV,
    _fitbit_zip,
)
from tests.test_measurement_import_service import _limits, _stage
from tests.test_measurement_validation import _auth, _ctx


def _provider_samples(provider):
    if provider in ("health_connect", "healthkit", "librelinkup", "demo"):
        # Captured from the first-party senders' unit literals, after THEIR numeric
        # conversions. In particular custom HRV/VO2 remain custom on these clients.
        native = [
            ("heart_rate", 60, "bpm", None),
            ("weight", 70, "kg", None),
            ("height", 170, "cm", None),
            ("blood_pressure", 120, "mmHg", None),
            ("oxygen_saturation", 98, "%", None),
            ("temperature", 37, "°C", None),
            ("respiratory_rate", 12, "/min", None),
            ("blood_glucose", 5, "mmol/L", None),
            ("steps", 1000, "steps", None),
            ("other", 60, "bpm", "resting_heart_rate"),
            ("other", 40, "ms", "hrv" if provider == "health_connect" else "hrv_sdnn"),
            ("other", 20, "%", "body_fat"),
            ("other", 40, "mL/kg/min", "vo2max"),
            ("other", 2, "km", "distance"),
            ("other", 2100, "kcal", "calories_burned"),
            ("other", 500, "kcal", "active_calories"),
            ("other", 2, "L", "hydration"),
            ("other", 3, "floors", "floors"),
        ]
        if provider == "health_connect":
            native += [
                ("other", 1500, "kcal/day", "bmr"),
                ("other", 8, "h", "sleep"),
                ("other", 30, "min", "exercise"),
            ]
        if provider == "librelinkup":
            native = [("blood_glucose", 90.091, "mg/dL", None)]
        if provider == "demo":
            # The demo generator is the hosted extension's: in PROVIDERS only when loaded.
            native = hosted_cases("demo_samples").demo_native_samples()
        return [
            hi.ImportedSample(
                MetricType(m),
                v,
                80 if m == "blood_pressure" else None,
                u,
                datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC) + datetime.timedelta(minutes=i),
                c,
                None,
            )
            for i, (m, v, u, c) in enumerate(native)
        ]
    if provider in hi.IMPORTERS:
        files = {
            "csv": b"metric,value,unit,date\nweight,100,lbs,2024-03-01\n",
            "apple_health": APPLE_XML.replace(
                b"</HealthData>",
                (
                    '<Record type="HKQuantityTypeIdentifierVO2Max" unit="mL/min·kg" '
                    'startDate="2024-03-02 07:04:00 +0000" value="40"/>'
                    '<Record type="HKQuantityTypeIdentifierVO2Max" unit="ml/kg*min" '
                    'startDate="2024-03-02 07:05:00 +0000" value="41"/>'
                    "</HealthData>"
                ).encode(),
            ),
            "google_fit": GFIT_CSV,
            "libreview": LIBRE_CSV,
            "dexcom": DEXCOM_CSV,
            "fitbit": _fitbit_zip(
                {
                    "weight.json": b'[{"weight":80,"bmi":24,"date":"03/01/24","time":"08:00:00"}]',
                    "resting_heart_rate.json": b'[{"dateTime":"03/01/24","value":{"value":58}}]',
                    "steps.json": b'[{"dateTime":"03/01/24","value":"1000"}]',
                }
            ),
            "garmin": GARMIN_WEIGHT_CSV,
        }
        return hi.IMPORTERS[provider](files[provider])[0]
    if provider == "oura":
        return (
            oh.map_oura_heartrate({"data": [{"bpm": 60, "timestamp": "2024-03-01T07:30:00Z"}]})
            + oh.map_oura_activity({"data": [{"day": "2024-03-01", "steps": 9034}]})
            + oh.map_oura_spo2(
                {"data": [{"day": "2024-03-01", "spo2_percentage": {"average": 98}}]}
            )
            + oh.map_oura_sleep(
                {
                    "data": [
                        {
                            "day": "2024-03-01",
                            "type": "long_sleep",
                            "average_hrv": 40,
                            "lowest_heart_rate": 55,
                            "average_breath": 12,
                        }
                    ]
                }
            )
            + oh.map_oura_vo2max({"data": [{"day": "2024-03-01", "vo2_max": 40}]})
            + oh.map_oura_readiness(
                {"data": [{"day": "2024-03-01", "temperature_deviation": -0.2}]}
            )
        )
    if provider == "withings":
        values = {
            1: 80,
            4: 178,
            11: 60,
            54: 98,
            71: 37,
            10: 120,
            9: 80,
            6: 20,
            5: 60,
            8: 20,
            76: 55,
            77: 40,
            88: 3,
            91: 6,
            123: 40,
        }
        return oh.map_withings(
            {
                "body": {
                    "measuregrps": [
                        {
                            "date": 1709280000,
                            "measures": [
                                {"type": t, "value": v, "unit": -2 if t == 4 else 0}
                                for t, v in values.items()
                            ],
                        }
                    ]
                }
            }
        )
    if provider == "fitbit_oauth":
        day = "2024-03-01"
        return (
            oh.map_fitbit_weight(
                {"weight": [{"date": day, "time": "08:00:00", "weight": 80, "bmi": 24}]}
            )
            + oh.map_fitbit_steps({"activities-steps": [{"dateTime": day, "value": "9034"}]})
            + oh.map_fitbit_rhr(
                {"activities-heart": [{"dateTime": day, "value": {"restingHeartRate": 58}}]}
            )
            + oh.map_fitbit_hrv({"hrv": [{"dateTime": day, "value": {"dailyRmssd": 40}}]})
            + oh.map_fitbit_spo2([{"dateTime": day, "value": {"avg": 98}}])
            + oh.map_fitbit_breathing({"br": [{"dateTime": day, "value": {"breathingRate": 12}}]})
            + oh.map_fitbit_calories({"activities-calories": [{"dateTime": day, "value": "2100"}]})
            + oh.map_fitbit_vo2max({"cardioScore": [{"dateTime": day, "value": {"vo2Max": "40"}}]})
        )
    if provider == "dexcom_oauth":
        return oh.map_dexcom(
            {
                "records": [
                    {"systemTime": "2024-03-01T08:00:00", "value": 101, "unit": "mg/dL"},
                    {"systemTime": "2024-03-01T08:05:00", "value": 5.6, "unit": "mmol/L"},
                ]
            }
        )
    if provider == "polar":
        return (
            oh.map_polar_continuous_hr(
                {
                    "date": "2024-03-01",
                    "heart_rate_samples": [{"sample_time": "08:00:00", "heart_rate": 60}],
                }
            )
            + oh.map_polar_spo2(
                [
                    {
                        "test_status": "SPO2_TEST_PASSED",
                        "test_time": 1709280000,
                        "blood_oxygen_percent": 98,
                        "heart_rate_variability_ms": 40,
                    }
                ]
            )
            + oh.map_polar_body_temperature(
                [
                    {
                        "measurement_type": "TM_CORE_TEMPERATURE",
                        "start_time": "2024-03-01T08:00:00Z",
                        "samples": [{"temperature_celsius": 37}],
                    }
                ]
            )
            + oh.map_polar_sleep_skin_temperature(
                [
                    {
                        "sleep_date": "2024-03-01",
                        "sleep_time_skin_temperature_celsius": 33,
                        "deviation_from_baseline_celsius": -0.2,
                    }
                ]
            )
        )
    # Strava emits ExerciseSession drafts, not measurements: see inventory assertion.
    raise AssertionError(provider)


PROVIDERS = [
    *hi.IMPORTERS,
    "oura",
    "withings",
    "polar",
    "fitbit_oauth",
    "dexcom_oauth",
    "health_connect",
    "healthkit",
    "librelinkup",
    *(["demo"] if hosted() else []),
]


def test_every_ingress_unit_maps_without_losing_a_legacy_supported_sample():
    # All closed registries, including open-file-parser aliases. Values chosen in
    # the middle of the canonical bounds, converted back into each input unit.
    for metric, definition in MEASUREMENT_REGISTRY.items():
        canonical = (definition.bounds.hard_min + definition.bounds.hard_max) / 2
        for raw, unit in definition.aliases.items():
            affine = definition.scale_offset[unit]
            value = (canonical - affine.offset) / affine.scale
            prepared = prepare_measurement_value(
                metric, value, None, measurement_ingest_unit(metric, raw)
            )
            assert prepared.canonical_value == pytest.approx(canonical), (metric, raw)
    for provider in PROVIDERS:
        samples = _provider_samples(provider)
        assert samples, provider
        plan = plan_import(samples, existing=set(), max_rows=1000)
        assert not plan.rejected, (provider, plan.rejected)
        assert len(plan.staged) == len(samples), provider
    # Additional literal vocabulary: HC/HK custom labels, demo custom series,
    # Apple export alternatives (kg body mass, cm/m height, energy, water, distance).
    for metric, value, raw in [
        (MetricType.vo2max, 40, "mL/min·kg"),
        (MetricType.vo2max, 40, "ml/kg*min"),
        (MetricType.heart_rate, 60, "/min"),
        (MetricType.resting_heart_rate, 60, "count/min"),
        (MetricType.respiratory_rate, 12, "count/min"),
        (MetricType.steps, 1000, "count"),
        (MetricType.bmi, 24, "count"),
        *[
            (MetricType.other, 1, u)
            for u in (
                "%",
                "kg",
                "m/s",
                "°C",
                "km",
                "m",
                "ml",
                "mL",
                "L",
                "count",
                "/10",
                "/5",
                "kcal",
                "bpm",
                "ms",
                "mL/kg/min",
                "kcal/day",
                "floors",
                "h",
                "min",
            )
        ],
    ]:
        prepare_measurement_value(metric, value, None, measurement_ingest_unit(metric, raw))
    # Strava's connector emits workout fields, never ImportedSample units. Keep
    # its heart-rate/distance/energy interpretation outside measurement ingestion.
    workout = oh.map_strava_workout(
        {
            "id": 1,
            "start_date": "2024-03-01T08:00:00Z",
            "elapsed_time": 60,
            "distance": 1000,
            "average_heartrate": 120,
            "kilojoules": 10,
        }
    )
    assert workout.distance_m == 1000 and workout.avg_hr == 120 and workout.calories is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("entry", ["commit", "batch"])
async def test_provider_parser_commit_and_batch_keep_every_original(client, provider, entry):
    token, family, member = await _ctx(client, f"{provider}-{entry}@example.com")
    samples = _provider_samples(provider)
    # Pin the fixture count as well as the saved count: a mapper dropping a
    # supported provider stream must not make the test's expected result shrink.
    expected_counts = {
        "csv": 1,
        "apple_health": 7,
        "google_fit": 8,
        "libreview": 2,
        "dexcom": 2,
        "fitbit": 4,
        "garmin": 5,
        "oura": 8,
        "withings": 14,
        "polar": 6,
        "fitbit_oauth": 9,
        "dexcom_oauth": 2,
        "health_connect": 21,
        "healthkit": 18,
        "librelinkup": 1,
        "demo": 27,
    }
    assert len(samples) == expected_counts[provider]
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    if entry == "batch":
        response = await client.post(
            f"/families/{family}/measurements/batch?report_rejections=true",
            headers=_auth(token),
            json={
                "source": "health_app",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": s.metric_type.value,
                        "value": s.value,
                        "value2": s.value2,
                        "unit": s.unit,
                        "custom_metric": s.custom_metric,
                        "measured_at": s.measured_at.isoformat(),
                    }
                    for s in samples
                ],
            },
        )
        assert response.status_code == 201, response.text
        assert len(response.json()["measurements"]) == len(samples), response.text
        assert response.json()["skipped_invalid"] == 0, response.text
    else:
        uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        now = datetime.datetime.now(datetime.UTC)
        async with db.SessionLocal() as session:
            preview = await _stage(session, fid, mid, uid, samples, [], _limits(), now)
            assert preview.staged == len(samples)
            await session.commit()
            result = await commit_import(
                session,
                run_id=preview.run_id,
                family_id=fid,
                principal=Principal.user(str(uid)),
                acting_user_id=uid,
                now=now,
            )
            assert result.created == len(samples)
            await session.commit()
    async with db.SessionLocal() as session:
        rows = list(await session.scalars(select(Measurement).where(Measurement.family_id == fid)))
        assert len(rows) == len(samples)
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="originals corpus"
        ) as cipher:
            originals = []
            for row in rows:
                pair = json.loads(
                    cipher.decrypt_str(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )
                originals.append(
                    (
                        row.metric_type.value,
                        row.custom_metric,
                        pair["value"],
                        pair["value2"],
                        row.unit,
                        row.original_unit,
                    )
                )
            # Older storage expectations, independent of the normalizer under test.
            expected = [
                (
                    s.metric_type.value,
                    s.custom_metric,
                    s.value,
                    s.value2,
                    "lb"
                    if s.unit == "lbs"
                    else s.unit
                    if s.unit is not None
                    else {MetricType.weight: "kg", MetricType.bmi: "kg/m²"}[s.metric_type],
                    s.unit.strip() if s.unit else None,
                )
                for s in samples
            ]
            assert sorted(originals, key=repr) == sorted(expected, key=repr)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["legacy", "staged"])
async def test_padded_and_overlong_csv_units_are_row_local(client, entry):
    await _assert_csv_unit_lengths(client, entry)


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["legacy", "staged"])
async def test_pg_padded_and_overlong_csv_units_are_row_local(pg_client, entry):
    # PostgreSQL enforces VARCHAR lengths; SQLite alone cannot prove no abort.
    await _assert_csv_unit_lengths(pg_client, entry)


async def _assert_csv_unit_lengths(client, entry):
    token, family, member = await _ctx(client, f"unit-length-{uuid.uuid4().hex}@example.com")
    padded = " " * 17 + "kg" + " " * 17
    data = (
        f"metric,value,unit,date\nweight,70,{padded},2024-03-01\ncustom,1,{'x' * 21},2024-03-02\n"
    )
    if entry == "legacy":
        response = await client.post(
            f"/families/{family}/measurements/import",
            headers=_auth(token),
            data={"format": "csv", "member_id": member},
            files={"file": ("units.csv", data.encode(), "text/csv")},
        )
        assert response.status_code == 201, response.text
        assert response.json()["created"] == 1
        assert len(response.json()["rejected"]) == 1
    else:
        samples, errors = hi.parse_csv(data.encode())
        assert not errors
        fid, mid = uuid.UUID(family), uuid.UUID(member)
        uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        now = datetime.datetime.now(datetime.UTC)
        async with db.SessionLocal() as session:
            preview = await _stage(session, fid, mid, uid, samples, [], _limits(), now)
            assert preview.staged == 1 and len(preview.rejected) == 1
            await session.commit()
            receipt = await commit_import(
                session,
                run_id=preview.run_id,
                family_id=fid,
                principal=Principal.user(str(uid)),
                acting_user_id=uid,
                now=now,
            )
            assert receipt.created == 1
            await session.commit()
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )
        assert len(rows) == 1
        assert rows[0].unit == rows[0].original_unit == "kg"


@pytest.mark.asyncio
async def test_batch_overlong_unit_is_counted_and_valid_sibling_is_saved(client):
    token, family, member = await _ctx(client, "batch-unit-lengths@example.com")
    response = await client.post(
        f"/families/{family}/measurements/batch?report_rejections=true",
        headers=_auth(token),
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": "other",
                    "custom_metric": "length",
                    "value": 1,
                    "unit": "x" * n,
                }
                for n in (20, 21)
            ],
        },
    )
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert len(receipt["measurements"]) == 1
    assert receipt["measurements"][0]["unit"] == "x" * 20
    assert receipt["skipped_invalid"] == len(receipt["rejected"]) == 1
    assert receipt["rejected"][0]["index"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["legacy", "staged", "batch"])
async def test_legacy_respiratory_rate_aliases_keep_old_stored_unit(client, entry):
    token, family, member = await _ctx(client, f"respiratory-alias-{entry}@example.com")
    csv = b"metric,value,unit,date\nrespiratory_rate,12,bpm,2024-03-01\nrespiratory_rate,13,beats/min,2024-03-02\nrespiratory_rate,14,beats per minute,2024-03-03\n"
    samples, errors = hi.parse_csv(csv)
    assert not errors and len(samples) == 3
    if entry == "legacy":
        response = await client.post(
            f"/families/{family}/measurements/import",
            headers=_auth(token),
            data={"format": "csv", "member_id": member},
            files={"file": ("respiratory.csv", csv, "text/csv")},
        )
        assert response.status_code == 201, response.text
        assert response.json()["created"] == 3 and response.json()["rejected"] == []
    elif entry == "batch":
        response = await client.post(
            f"/families/{family}/measurements/batch",
            headers=_auth(token),
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": "respiratory_rate",
                        "value": s.value,
                        "unit": s.unit,
                        "measured_at": s.measured_at.isoformat(),
                    }
                    for s in samples
                ],
            },
        )
        assert response.status_code == 201, response.text
        assert len(response.json()) == 3
    else:
        fid, mid = uuid.UUID(family), uuid.UUID(member)
        uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        now = datetime.datetime.now(datetime.UTC)
        async with db.SessionLocal() as session:
            preview = await _stage(session, fid, mid, uid, samples, [], _limits(), now)
            assert preview.staged == 3 and preview.rejected == []
            await session.commit()
            receipt = await commit_import(
                session,
                run_id=preview.run_id,
                family_id=fid,
                principal=Principal.user(str(uid)),
                acting_user_id=uid,
                now=now,
            )
            assert receipt.created == 3
            await session.commit()
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement)
                .where(Measurement.family_id == uuid.UUID(family))
                .order_by(Measurement.measured_at)
            )
        )
        assert [(r.unit, r.original_unit, r.canonical_unit, r.canonical_status) for r in rows] == [
            ("bpm", spelling, "/min", "ready")
            for spelling in ("bpm", "beats/min", "beats per minute")
        ]
