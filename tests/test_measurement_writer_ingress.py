"""The canonical measurement writer guards every live ingress.

Real-path conformance only — nothing here patches the writer or its evaluator. Each live
chain is driven with non-finite values in either lane, an incompatible unit, a converted
hard-bound overrun and a BP secondary overrun, plus positive controls (finite custom
values, provider aliases, genuine soft-bound outliers). Rejected observations never
persist; documented per-item ingest still keeps its valid siblings.
"""

from __future__ import annotations

import datetime
import json
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType
from app.security.principal import Principal
from app.services.connector_ingest import persist_pulled_samples
from app.services.health_import import ImportedSample
from app.services.measurement import MeasurementValue, create_measurement
from app.services.measurement_units import MeasurementRefusal
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_api_v1 import _ctx as _v1_ctx
from tests.test_api_v1 import _mint
from tests.test_measurement_validation import _auth, _ctx
from tests.test_oauth_sync import _creator_user_id, _make_integration
from tests.test_oauth_sync import _register as _oauth_register

pytestmark = pytest.mark.asyncio

AT = "2026-10-16T12:00:00Z"
NONFINITE = ["NaN", "Infinity", "-Infinity", "1e309"]
# (metric, value, value2, unit, expected code)
INVALID = [
    ("weight", 651.0, None, "kg", "measurement_value_out_of_bounds"),
    ("weight", 1500.0, None, "lb", "measurement_value_out_of_bounds"),  # converted overrun
    ("weight", 70.0, None, "cups", "measurement_unit_unsupported"),
    ("blood_pressure", 120.0, 400.0, "mmHg", "measurement_value_out_of_bounds"),  # value2
]


async def _count(family: str) -> int:
    async with db.SessionLocal() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == uuid.UUID(family))
            )
            or 0
        )


def _raw(member: str, metric: str, value: str, value2: str = "null", unit: str = "kg") -> str:
    return (
        f'{{"member_id": "{member}", "metric_type": "{metric}", "value": {value}, '
        f'"value2": {value2}, "unit": "{unit}", "measured_at": "{AT}"}}'
    )


def _json_headers(token: str) -> dict[str, str]:
    return {**_auth(token), "Content-Type": "application/json"}


# --- UI single create, raw PATCH, v1 create ---------------------------------------------


@pytest.mark.security_foundation
@pytest.mark.parametrize("lane", ["value", "value2"])
@pytest.mark.parametrize("literal", NONFINITE)
async def test_ui_and_v1_create_refuse_nonfinite_in_either_lane(client, lane, literal):
    token, family, member = await _v1_ctx(client, f"l20-nf-{uuid.uuid4().hex[:8]}@example.com")
    pat = await _mint(client, token, ["write"])
    value, value2 = (literal, "80") if lane == "value" else ("120", literal)
    body = _raw(member, "blood_pressure", value, value2, "mmHg")
    ui = await client.post(
        f"/families/{family}/measurements", content=body, headers=_json_headers(token)
    )
    v1 = await client.post("/api/v1/measurements", content=body, headers=_json_headers(pat))
    assert ui.status_code == 422, ui.text
    assert v1.status_code == 422, v1.text
    assert "error" in v1.json()
    assert await _count(family) == 0


@pytest.mark.security_foundation
@pytest.mark.parametrize(("metric", "value", "value2", "unit", "code"), INVALID)
async def test_ui_and_v1_create_refuse_registry_violations(
    client, metric, value, value2, unit, code
):
    token, family, member = await _v1_ctx(client, f"l20-inv-{uuid.uuid4().hex[:8]}@example.com")
    pat = await _mint(client, token, ["write"])
    body = {"member_id": member, "metric_type": metric, "value": value, "unit": unit}
    if value2 is not None:
        body["value2"] = value2
    ui = await client.post(f"/families/{family}/measurements", json=body, headers=_auth(token))
    assert ui.status_code == 422, ui.text
    assert ui.json()["detail"]["code"] == code
    v1 = await client.post("/api/v1/measurements", json=body, headers=_auth(pat))
    assert v1.status_code == 422, v1.text
    assert code in v1.text
    assert await _count(family) == 0


async def test_positive_controls_are_not_clamped_or_refused(client):
    token, family, member = await _ctx(client, "l20-positive@example.com")
    for body in (
        {
            "metric_type": "other",
            "custom_metric": "synthetic score",
            "value": 9_999_999.5,
            "unit": "pts",
        },
        {"metric_type": "weight", "value": 649.0, "unit": "kg"},  # soft outlier, inside hard
        {"metric_type": "temperature", "value": 35.2, "unit": "°C"},
        {"metric_type": "weight", "value": 70.0},  # default unit
    ):
        r = await client.post(
            f"/families/{family}/measurements",
            json={"member_id": member, "measured_at": AT, **body},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
        assert r.json()["value"] == body["value"]
    assert await _count(family) == 4


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "patch",
    [
        {"value": 651.0},
        {"unit": "cups"},
        {"unit": "lb", "value": 1500.0},
    ],
)
async def test_raw_patch_refusal_keeps_the_original_bytes(client, patch):
    token, family, member = await _ctx(client, f"l20-patch-{uuid.uuid4().hex[:8]}@example.com")
    created = await client.post(
        f"/families/{family}/measurements",
        json={"member_id": member, "metric_type": "weight", "value": 70, "unit": "kg"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    mid = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        before = await session.get(Measurement, mid)
        original = (before.value_ciphertext, before.unit, before.canonical_value_ciphertext)
    response = await client.patch(
        f"/families/{family}/measurements/{mid}", json=patch, headers=_auth(token)
    )
    assert response.status_code == 422, response.text
    async with db.SessionLocal() as session:
        after = await session.get(Measurement, mid)
        assert (after.value_ciphertext, after.unit, after.canonical_value_ciphertext) == original


async def test_unit_only_patch_of_a_bp_pair_rechecks_the_retained_secondary(client):
    token, family, member = await _ctx(client, "l20-bp-unit@example.com")
    created = await client.post(
        f"/families/{family}/measurements",
        json={
            "member_id": member,
            "metric_type": "blood_pressure",
            "value": 120,
            "value2": 80,
            "unit": "mmHg",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    response = await client.patch(
        f"/families/{family}/measurements/{created.json()['id']}",
        json={"unit": "kPa"},
        headers=_auth(token),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] in {
        "measurement_unit_unsupported",
        "measurement_value_out_of_bounds",
    }


# --- direct service ---------------------------------------------------------------------


@pytest.mark.security_foundation
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), 651.0])
async def test_direct_service_refuses_and_inserts_nothing(client, value):
    _, family, member = await _ctx(client, f"l20-direct-{uuid.uuid4().hex[:8]}@example.com")
    async with db.SessionLocal() as session:
        with pytest.raises(MeasurementRefusal) as caught:
            await create_measurement(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC),
                reading=MeasurementValue(value, None, None),
                principal=Principal.worker("l20"),
            )
        assert caught.value.detail["code"] == "measurement_value_out_of_bounds"
        await session.commit()
    assert await _count(family) == 0


# --- device batch (counted receipt and legacy array) ------------------------------------


@pytest.mark.security_foundation
@pytest.mark.parametrize("invalid", [651.0, "NaN", "Infinity"])
async def test_counted_batch_keeps_valid_siblings_and_indexes_the_invalid_last_item(
    client, invalid
):
    token, family, member = await _ctx(client, f"l20-batch-{uuid.uuid4().hex[:8]}@example.com")

    def item(value, minute):
        return (
            f'{{"member_id": "{member}", "metric_type": "weight", "value": {value}, '
            f'"unit": "kg", "measured_at": "2026-10-16T12:{minute:02d}:00Z"}}'
        )

    body = (
        '{"source": "device", "measurements": ['
        + ", ".join([item(70, 1), item(80, 2), item(invalid, 3)])
        + "]}"
    )
    counted = await client.post(
        f"/families/{family}/measurements/batch?report_skipped_cloud=true",
        content=body,
        headers=_json_headers(token),
    )
    assert counted.status_code == 201, counted.text
    receipt = counted.json()
    assert len(receipt["measurements"]) == 2
    assert receipt["skipped_invalid"] == 1
    assert receipt["skipped_cloud"] == 0
    assert [r["index"] for r in receipt["rejected"]] == [2]
    assert receipt["rejected"][0]["detail"]["code"] == "measurement_value_out_of_bounds"
    assert receipt["rejected"][0]["detail"]["field"] == "value"
    assert sorted(r["value"] for r in receipt["measurements"]) == [70, 80]
    assert await _count(family) == 2
    legacy = await client.post(
        f"/families/{family}/measurements/batch",
        content=body.replace("12:0", "13:0"),
        headers=_json_headers(token),
    )
    assert legacy.status_code == 201, legacy.text
    assert sorted(r["value"] for r in legacy.json()) == [70, 80]
    assert await _count(family) == 4


# --- voice ------------------------------------------------------------------------------


@pytest.mark.security_foundation
@pytest.mark.parametrize("value", [651, 1e309])
async def test_voice_apply_and_batch_refuse_and_roll_back(client, value):
    token, family, member = await _ctx(client, f"l20-voice-{uuid.uuid4().hex[:8]}@example.com")
    good = {
        "kind": "measurement",
        "member_id": member,
        "metric_type": "weight",
        "value": 81,
        "unit": "kg",
    }
    bad = {**good, "value": value}
    single = await client.post(
        f"/families/{family}/voice-intent/apply",
        content=json.dumps(bad).replace("Infinity", "1e309"),
        headers=_json_headers(token),
    )
    assert single.status_code == 422, single.text
    batch = await client.post(
        f"/families/{family}/voice-intent/apply-batch",
        content=json.dumps({"actions": [good, bad]}).replace("Infinity", "1e309"),
        headers=_json_headers(token),
    )
    assert batch.status_code == 422, batch.text
    assert await _count(family) == 0  # the valid earlier action rolled back too


# --- connector persistence --------------------------------------------------------------


def _sample(at, value, metric=MetricType.weight, unit="kg", value2=None):
    return ImportedSample(metric, value, value2, unit, at, None, None)


async def _persist(integration_id, samples):
    async with db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        counts = await persist_pulled_samples(
            session,
            integration=integration,
            principal=Principal.worker("l20-connector"),
            provider=integration.provider,
            samples=samples,
        )
        await session.commit()
        return counts


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "invalid",
    [
        (651.0, "kg", None),
        (float("nan"), "kg", None),
        (float("inf"), "kg", None),
        (float("-inf"), "kg", None),
        (70.0, "cups", None),
    ],
)
async def test_invalid_last_observation_skips_only_itself(client, invalid):
    token, family, member = await _oauth_register(
        client, f"l20-conn-{uuid.uuid4().hex[:8]}@example.com"
    )
    integration_id = await _make_integration(
        family, member, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(family)
    )
    base = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=3)
    value, unit, value2 = invalid
    counts = await _persist(
        integration_id,
        [
            _sample(base, 70.0),
            _sample(base + datetime.timedelta(minutes=1), 80.0),
            _sample(base + datetime.timedelta(minutes=2), value, unit=unit, value2=value2),
        ],
    )
    assert (counts.created, counts.updated, counts.unchanged, counts.skipped, counts.refused) == (
        2,
        0,
        0,
        1,
        0,
    )
    assert await _count(family) == 2
