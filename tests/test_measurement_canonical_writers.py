"""Production entry points retain originals and use the canonical payload writer."""

import datetime
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from app.models.measurement import Measurement, MetricType
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.measurement import MeasurementValue, create_measurement
from app.services.measurement_units import MeasurementRefusal
from tests.quota_cases import legacy_create_unit
from tests.test_measurement_validation import _auth, _ctx


@pytest.mark.asyncio
async def test_mixed_fixture_single_and_batch_store_both_representations(client):
    token, family, member = await _ctx(client, "canonical-writers@example.com")
    fixture = json.loads(Path("tests/fixtures/clinical_correctness.json").read_text())
    for source in ("manual", "device"):
        payloads = [
            {
                "member_id": member,
                "metric_type": "blood_glucose",
                "source": source,
                "value": r["value"],
                "unit": r["unit"],
                "measured_at": r["measured_at"],
            }
            for r in fixture["readings"]
        ]
        if source == "manual":
            for p in payloads:
                response = await client.post(
                    f"/families/{family}/measurements", json=p, headers=_auth(token)
                )
                assert response.status_code == 201, response.text
        else:
            response = await client.post(
                f"/families/{family}/measurements/batch",
                json={"source": source, "measurements": payloads},
                headers=_auth(token),
            )
            assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )
        assert len(rows) == 10
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="canonical test"
        ) as cipher:
            canonical = []
            for m in rows:
                assert (m.canonical_status, m.canonical_version, m.canonical_unit) == (
                    "ready",
                    1,
                    "mmol/L",
                )
                raw = json.loads(
                    cipher.decrypt_str(
                        m.value_ciphertext, context=m.aad_context("value_ciphertext")
                    )
                )
                cv = json.loads(
                    cipher.decrypt_str(
                        m.canonical_value_ciphertext,
                        context=m.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                canonical.append(cv["value"])
                original = next(r for r in fixture["readings"] if r["value"] == raw["value"])
                assert m.unit == original["unit"]
            assert sorted(canonical) == pytest.approx(sorted([3.9, 5, 7, 10, 12] * 2))
            assert sum(canonical) / len(canonical) == pytest.approx(7.58)


@pytest.mark.asyncio
async def test_direct_service_refusal_leaves_no_insert(client):
    _, family, member = await _ctx(client, "canonical-refusal@example.com")
    async with db.SessionLocal() as session:
        with pytest.raises(MeasurementRefusal):
            await create_measurement(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                metric_type=MetricType.weight,
                unit="cups",
                measured_at=datetime.datetime.now(datetime.UTC),
                reading=MeasurementValue(70, None, None),
                principal=Principal.worker("test"),
            )
        await session.commit()
        assert not list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )


@pytest.mark.asyncio
async def test_machine_batch_maps_before_preflight_and_keeps_raw_unit(client):
    token, family, member = await _ctx(client, "canonical-provider@example.com")
    samples = [
        ("steps", 9034, "count"),
        ("heart_rate", 60, "count/min"),
        ("resting_heart_rate", 58, "/min"),
    ]
    response = await client.post(
        f"/families/{family}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": metric,
                    "value": v,
                    "unit": u,
                    "measured_at": "2026-09-10T12:00:00Z",
                }
                for metric, v, u in samples
            ],
        },
    )
    assert response.status_code == 201, response.text
    assert len(response.json()) == 3
    assert [r["unit"] for r in response.json()] == [s[2] for s in samples]
    strict = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "heart_rate",
            "value": 60,
            "unit": "/min",
            "measured_at": "2026-09-10T12:00:00Z",
        },
    )
    assert strict.status_code == 422


@pytest.mark.asyncio
async def test_real_profile_mirrors_recompute_target_aad_and_keep_historical_refusals(client):
    from cryptography.exceptions import InvalidTag
    from sqlalchemy import delete

    from app.models.family import Membership
    from app.services.profile_sync import backfill_user_measurements

    token, family, member = await _ctx(client, "canonical-mirror@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    response = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "value": 90.091,
            "unit": "mg/dL",
        },
    )
    assert response.status_code == 201, response.text
    primary_id = uuid.UUID(response.json()["id"])
    second = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Mirror unit", "password": "correct horse battery staple"},
    )
    assert second.status_code == 201, second.text
    target = uuid.UUID(second.json()["id"])
    async with db.SessionLocal() as session:
        historical = await create_measurement(
            session,
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            metric_type=MetricType.weight,
            unit="cups",
            measured_at=datetime.datetime.now(datetime.UTC),
            reading=MeasurementValue(70, None, "history"),
            principal=Principal.worker("test"),
            write_mode="archive",
        )
        historical_id = historical.id
        # The backfill freezes the family set first, and that refuses a session with pending work.
        await session.commit()
        assert await backfill_user_measurements(session, uid, Principal.user(str(uid))) == 2
        await session.commit()
        assert await backfill_user_measurements(session, uid, Principal.user(str(uid))) == 0
        mirrored = list(
            await session.scalars(select(Measurement).where(Measurement.family_id == target))
        )
        assert len(mirrored) == 2
        async with open_family_cipher(
            session, target, Principal.worker("test"), reason="mirror canonical test"
        ) as cipher:
            ready = next(m for m in mirrored if m.origin_id == primary_id)
            assert (
                ready.canonical_status == "ready"
                and ready.canonical_version == 1
                and ready.unit == "mg/dL"
            )
            assert json.loads(
                cipher.decrypt_str(
                    ready.value_ciphertext, context=ready.aad_context("value_ciphertext")
                )
            ) == {"value": 90.091, "value2": None}
            assert json.loads(
                cipher.decrypt_str(
                    ready.canonical_value_ciphertext,
                    context=ready.canonical_aad_context("canonical_value_ciphertext"),
                )
            ) == {"value": 5, "value2": None}
            primary = await session.get(Measurement, primary_id)
            with pytest.raises(InvalidTag):
                cipher.decrypt(
                    primary.canonical_value_ciphertext,
                    context=primary.canonical_aad_context("canonical_value_ciphertext"),
                )
            old = next(m for m in mirrored if m.origin_id == historical_id)
            assert (
                old.unit == "cups"
                and old.canonical_status == "unconvertible"
                and old.canonical_version == 1
            )
            assert json.loads(
                cipher.decrypt_str(
                    old.value_ciphertext, context=old.aad_context("value_ciphertext")
                )
            ) == {"value": 70, "value2": None}
        await session.execute(
            delete(Membership).where(Membership.family_id == target, Membership.user_id == uid)
        )
        await session.commit()
    response = await client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "value": 180.182,
            "unit": "mg/dL",
        },
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        assert (
            len(
                list(
                    await session.scalars(
                        select(Measurement).where(Measurement.family_id == target)
                    )
                )
            )
            == 2
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "packed,source", [(False, "health_app"), (False, "manual"), (True, "health_app")]
)
@pytest.mark.parametrize(
    "metric,raw_unit,value,canonical_unit",
    [("heart_rate", "count/min", 60, "bpm"), ("steps", "count", 9034, "steps")],
)
async def test_notes_patch_retains_inherited_provider_unit(
    client, packed, source, metric, raw_unit, value, canonical_unit
):
    from tests.test_measurement_compaction import _compact, _day

    token, family, member = await _ctx(
        client, f"provider-edit-{metric}-{packed}-{source}@example.com"
    )
    day = _day(120)
    response = await client.post(
        f"/families/{family}/measurements/batch",
        headers=_auth(token),
        json={
            "source": source,
            "measurements": [
                {
                    "member_id": member,
                    "metric_type": metric,
                    "unit": raw_unit,
                    "value": value,
                    "measured_at": f"{day.isoformat()}T06:{i:02d}:00Z",
                }
                for i in range(30)
            ],
        },
    )
    assert response.status_code == 201, response.text
    if packed:
        stats = await _compact(family)
        assert stats.rows_packed == 30
        readings = await client.get(
            f"/families/{family}/measurements",
            headers=_auth(token),
            params={"member_id": member, "start": "1900-01-01"},
        )
        mid = readings.json()[0]["id"]
    else:
        mid = response.json()[0]["id"]
    edited = await client.patch(
        f"/families/{family}/measurements/{mid}",
        headers=_auth(token),
        json={"notes": "provider note"},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["unit"] == raw_unit and edited.json()["value"] == value
    async with db.SessionLocal() as session:
        row = await session.get(Measurement, uuid.UUID(edited.json()["id"]))
        assert (
            row.canonical_status == "ready"
            and row.canonical_version == 1
            and row.canonical_unit == canonical_unit
        )
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="provider patch test"
        ) as cipher:
            assert json.loads(
                cipher.decrypt_str(
                    row.canonical_value_ciphertext,
                    context=row.canonical_aad_context("canonical_value_ciphertext"),
                )
            ) == {"value": value, "value2": None}
    # Existing edit forms send the unit even when it is unchanged.
    unchanged = await client.patch(
        f"/families/{family}/measurements/{edited.json()['id']}",
        headers=_auth(token),
        json={"unit": raw_unit, "notes": "second note"},
    )
    assert unchanged.status_code == 200, unchanged.text
    changed_unit = "/min" if metric == "heart_rate" else "total"
    changed = await client.patch(
        f"/families/{family}/measurements/{edited.json()['id']}",
        headers=_auth(token),
        json={"unit": changed_unit},
    )
    assert changed.status_code == 422


@pytest.mark.asyncio
async def test_legacy_file_import_uses_provider_lookup_before_core(client):
    token, family, member = await _ctx(client, "legacy-apple-canonical@example.com")
    xml = b"""<?xml version="1.0"?><HealthData>
      <Record type="HKQuantityTypeIdentifierStepCount" value="9034" unit="count" startDate="2026-09-10 12:00:00 +0000"/>
      <Record type="HKQuantityTypeIdentifierRestingHeartRate" value="58" unit="count/min" startDate="2026-09-10 12:01:00 +0000"/>
    </HealthData>"""
    response = await client.post(
        f"/families/{family}/measurements/import",
        headers=_auth(token),
        data={"member_id": member, "fmt": "apple_health"},
        files={"file": ("export.xml", xml, "application/xml")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created"] == 2 and response.json()["rejected"] == []
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )
        assert len(rows) == 2
        assert {r.unit for r in rows} == {"count", "count/min"}
        assert all(r.canonical_status == "ready" and r.canonical_version == 1 for r in rows)


@pytest.mark.asyncio
async def test_patch_moving_measured_at_compares_stored_and_edited_times(client):
    """The stored time reads back naive on SQLite and the edited one is aware; retiring sealed
    copies takes the earlier of the two, which must not raise a naive/aware TypeError."""
    from tests.test_measurement_validation import _log

    token, family, member = await _ctx(client, "move-measured-at@example.com")
    created = await _log(client, token, family, member)
    assert created.status_code == 201, created.text
    moved = await client.patch(
        f"/families/{family}/measurements/{created.json()['id']}",
        headers=_auth(token),
        json={"measured_at": "2026-01-02T08:30:00Z"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["measured_at"].startswith("2026-01-02T08:30:00")
