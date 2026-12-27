"""Complete summary loading: authorised facts, conservative budgets and one cipher."""

import datetime as dt
import uuid

import pytest

from app.config import get_settings
from tests.test_clinical_correctness import pack_clinical_rows, seed_clinical_readings
from tests.test_measurement_summary import _auth
from tests.test_measurement_summary import _ctx as create_context
from tests.test_measurement_summary import rclient as rclient


async def _ctx(client, label):
    return await create_context(client, f"{label.split('@')[0]}-{uuid.uuid4().hex}@example.com")


BOUNDS = {"start": "2026-10-03", "end": "2026-10-16", "tz": "Europe/London"}
AS_OF = dt.datetime(2026, 10, 16, 9, 1, tzinfo=dt.UTC)


async def seed_policy_condition(
    client, token, family, member, *, title="Condition sentinel", **fields
):
    body = {
        "member_id": str(member),
        "record_type": "condition",
        "title": title,
        "exclude_from_processing": fields.pop("private", False),
        **fields,
    }
    response = await client.post(f"/families/{family}/records", headers=_auth(token), json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def summary(client, token, family, member, **params):
    return await client.get(
        f"/families/{family}/measurements/summary",
        headers=_auth(token),
        params={"member_id": str(member), "metric_type": "blood_glucose", **BOUNDS, **params},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["rows", "chunks", "mixed"])
async def test_candidate_cap_refuses_before_any_decryption(rclient, monkeypatch, layout):
    token, fid, member = await _ctx(rclient, f"cap-{layout}@example.com")
    ids = await seed_clinical_readings(rclient, token, fid, member)
    if layout != "rows":
        await pack_clinical_rows(fid, member, ids, mixed=layout == "mixed")
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 5)
    assert (await summary(rclient, token, fid, member)).status_code == 200
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 4)

    def forbidden(*args, **kwargs):
        raise AssertionError("candidate refusal must precede value decryption")

    monkeypatch.setattr("app.services.measurement.decrypt_measurement", forbidden)
    monkeypatch.setattr("app.services.measurement.explode_chunk", forbidden)
    response = await summary(rclient, token, fid, member)
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "measurement_summary_too_large",
        "message": "Choose a shorter date range to calculate this summary.",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition,high",
    [
        ({}, 7.8),
        ({"code_system": "icd10", "code": "E10"}, 10),
        ({"code_system": "icd10", "code": "E10", "private": True}, 7.8),
        ({"code_system": "icd10", "code": "E10", "ended_on": "2026-10-15"}, 7.8),
        ({"code_system": "icd10", "code": "E10", "occurred_on": "2099-01-01"}, 7.8),
        ({"code_system": "icd10", "code": "E10", "details": {"clinical_status": "resolved"}}, 7.8),
        (
            {"code_system": "icd10", "code": "E10", "details": {"verification_status": "refuted"}},
            7.8,
        ),
        (
            {
                "code_system": "icd10",
                "code": "E10",
                "details": {"clinical_status": "active", "verification_status": "confirmed"},
            },
            10,
        ),
        ({"title": "No history of diabetes"}, 7.8),
        ({"title": "Diabetes", "record_type": "family_history"}, 7.8),
    ],
)
async def test_policy_uses_only_eligible_structured_conditions(rclient, caplog, condition, high):
    token, fid, member = await _ctx(rclient, "policy-input@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    record = (
        await seed_policy_condition(rclient, token, fid, member, **condition) if condition else None
    )
    response = await summary(rclient, token, fid, member)
    assert response.status_code == 200, response.text
    result = response.json()[0]
    assert result["complete"] is True and result["policy_version"] == 1
    # The condition (or its absence) only shapes the SUGGESTION; nothing is applied until the
    # person accepts a range (user-owned ranges).
    assert result["suggested_range"]["high"] == high
    assert result["suggested_range"]["low"] == 3.9
    assert result["resolved_range"]["label"] == "No reference"
    assert result["resolved_range"]["high"] is None
    for secret in filter(None, [record, "Condition sentinel", condition.get("code")]):
        assert secret not in response.text
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_condition_changes_are_not_cached_between_requests(rclient):
    token, fid, member = await _ctx(rclient, "policy-change@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    assert (await summary(rclient, token, fid, member)).json()[0]["suggested_range"]["high"] == 7.8
    await seed_policy_condition(rclient, token, fid, member, code_system="icd10", code="E10")
    assert (await summary(rclient, token, fid, member)).json()[0]["suggested_range"]["high"] == 10


@pytest.mark.asyncio
async def test_open_cipher_loader_charges_before_decrypt_and_never_reopens(rclient, monkeypatch):
    from app import db
    from app.models.measurement import MetricType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import measurement_summary as service
    from app.services.measurement_window import parse_measurement_window

    token, fid, member = await _ctx(rclient, "summary-cipher@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await seed_policy_condition(rclient, token, fid, member, code_system="icd10", code="E10")
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="test"
        ) as cipher:

            def forbidden(*args, **kwargs):
                raise AssertionError("nested open")

            monkeypatch.setattr(service, "open_family_cipher", forbidden)
            charges = []
            kwargs = dict(
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                custom_metric=None,
                cipher=cipher,
                window=parse_measurement_window(**BOUNDS),
                generated_at=AS_OF,
            )
            result = await service.summarise_with_cipher(session, **kwargs, charge=charges.append)
            assert charges == [5, 1]
            assert result.summaries[0].suggested_range.high == 10
            assert len(result.readings.items) == 5

            class Refused(Exception):
                pass

            def refuse(n):
                raise Refused

            monkeypatch.setattr("app.services.measurement.decrypt_measurement", forbidden)
            with pytest.raises(Refused):
                await service.summarise_with_cipher(session, **kwargs, charge=refuse)


@pytest.mark.asyncio
async def test_reader_guard_independently_bounds_candidates(rclient, monkeypatch):
    from app import db
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import measurement

    token, fid, member = await _ctx(rclient, "reader-guard@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="test"
        ) as cipher:

            def forbidden(*args, **kwargs):
                raise AssertionError("reader guard must precede decrypt")

            monkeypatch.setattr(measurement, "decrypt_measurement", forbidden)
            with pytest.raises(measurement.MeasurementReadTooLarge):
                await measurement.read_series(
                    session, family_id=uuid.UUID(fid), cipher=cipher, candidate_cap=4
                )


@pytest.mark.asyncio
async def test_private_and_foreign_conditions_are_filtered_before_decrypt(rclient, monkeypatch):
    from sqlalchemy import select

    from app import db
    from app.models.record import MedicalRecord
    from app.services import measurement_summary as service

    token, fid, member = await _ctx(rclient, "privacy-loader@example.com")
    other_token, other_fid, other_member = await _ctx(rclient, "foreign-loader@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    relative = await rclient.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Relative"}
    )
    assert relative.status_code == 201, relative.text
    for t, f, m, private in [
        (token, fid, member, True),
        (token, fid, relative.json()["id"], False),
        (other_token, other_fid, other_member, False),
    ]:
        rid = await seed_policy_condition(
            rclient, t, f, m, code_system="icd10", code="E10", private=private
        )
        async with db.SessionLocal() as session:
            row = (
                await session.execute(
                    select(MedicalRecord).where(MedicalRecord.id == uuid.UUID(rid))
                )
            ).scalar_one()
            row.details_ciphertext = b"must never decrypt"
            await session.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("ineligible condition reached policy decryption")

    monkeypatch.setattr(service, "decrypt_details", forbidden)
    response = await summary(rclient, token, fid, member)
    assert response.status_code == 200, response.text
    assert response.json()[0]["suggested_range"]["high"] == 7.8


@pytest.mark.asyncio
async def test_overlapping_chunk_budget_and_foreign_scope(rclient, monkeypatch):
    from app import db
    from app.models.measurement import MeasurementChunk, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import write_measurement_value
    from app.services.measurement_codec import ChunkSample

    token, fid, member = await _ctx(rclient, "boundary-cap@example.com")
    _, foreign, person = await _ctx(rclient, "boundary-cap-foreign@example.com")
    for family, who in [(fid, member), (foreign, person)]:
        async with db.SessionLocal() as session:
            async with open_family_cipher(
                session, uuid.UUID(family), Principal.worker("test"), reason="test"
            ) as cipher:
                base = dt.datetime(2026, 10, 2, 20, tzinfo=dt.UTC)
                samples = [ChunkSample(base + dt.timedelta(hours=i), 5, None) for i in range(5)]
                chunk = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(family),
                    member_id=uuid.UUID(who),
                    metric_type=MetricType.blood_glucose,
                    unit="mmol/L",
                    source=ObservationSource.device,
                    day=base.date(),
                    start_at=samples[0].measured_at,
                    end_at=samples[-1].measured_at,
                    count=5,
                    payload_ciphertext=b"",
                )
                write_measurement_value(cipher, chunk, samples=samples, mode="archive")
                session.add(chunk)
            await session.commit()
    # Only two samples are in the window; the entire overlapping chunk costs five.
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 5)
    response = await summary(rclient, token, fid, member)
    assert response.status_code == 200 and response.json()[0]["n"] == 2
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 4)

    def forbidden(*a, **kw):
        raise AssertionError("overlapping chunk must refuse before decrypt")

    monkeypatch.setattr("app.services.measurement.explode_chunk", forbidden)
    assert (await summary(rclient, token, fid, member)).status_code == 422
    # A count preflight is advisory; the bounded reader still guards independently.
    monkeypatch.setattr(
        "app.services.measurement_summary.measurement_candidate_count", _zero_candidates
    )
    assert (await summary(rclient, token, fid, member)).status_code == 422


async def _zero_candidates(*a, **kw):
    return 0


@pytest.mark.asyncio
async def test_storage_layouts_preserve_summary_and_original_provenance(rclient):
    from sqlalchemy import select

    from app import db
    from app.models.measurement import MeasurementChunk, MetricType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import chunk_reading_id
    from app.services.measurement_summary import summarise_with_cipher
    from app.services.measurement_window import parse_measurement_window

    token, fid, member = await _ctx(rclient, "layout-provenance@example.com")
    ids = await seed_clinical_readings(rclient, token, fid, member, source="device")

    async def load():
        async with db.SessionLocal() as session:
            async with open_family_cipher(
                session, uuid.UUID(fid), Principal.worker("test"), reason="test"
            ) as cipher:
                batch = await summarise_with_cipher(
                    session,
                    family_id=uuid.UUID(fid),
                    member_id=uuid.UUID(member),
                    metric_type=MetricType.blood_glucose,
                    custom_metric=None,
                    cipher=cipher,
                    window=parse_measurement_window(**BOUNDS),
                    generated_at=AS_OF,
                )
            last = batch.readings.items[-1][0]
            assert batch.summaries[0].latest.id == last.id
            assert batch.summaries[0].latest.measured_at == last.measured_at.replace(tzinfo=dt.UTC)
            chunks = (
                (
                    await session.execute(
                        select(MeasurementChunk).where(MeasurementChunk.family_id == uuid.UUID(fid))
                    )
                )
                .scalars()
                .all()
            )
            chunk_ids = {chunk_reading_id(c.id, 0) for c in chunks}
            for row, _ in batch.readings.items:
                assert str(row.id) in ids or row.id in chunk_ids
            projection = [
                (
                    m.measured_at.replace(tzinfo=dt.UTC),
                    v.canonical_value,
                    v.canonical_value2,
                    v.value,
                    v.value2,
                    m.original_unit,
                    m.source,
                    m.source_id,
                    m.source_app,
                    m.origin_id,
                )
                for m, v in batch.readings.items
            ]
            s = batch.summaries[0].model_dump(exclude={"latest", "verdicts", "urgency"})
            return projection, s

    rows = await load()
    await pack_clinical_rows(fid, member, ids, mixed=True)
    assert await load() == rows
    await pack_clinical_rows(fid, member, ids)
    assert await load() == rows


@pytest.mark.asyncio
async def test_custom_units_and_exclusion_only_groups_stay_distinct(rclient):
    from app import db
    from app.models.measurement import Measurement, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import MeasurementValue, write_measurement_value

    token, fid, member = await _ctx(rclient, "units-summary@example.com")
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="test"
        ) as cipher:
            for metric, unit, custom in [
                (MetricType.other, "cups", "Water intake"),
                (MetricType.other, "ml", "Water intake"),
                (MetricType.blood_glucose, "cups", None),
            ]:
                row = Measurement(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(fid),
                    member_id=uuid.UUID(member),
                    metric_type=metric,
                    custom_metric=custom,
                    unit=unit,
                    measured_at=AS_OF,
                    source=ObservationSource.manual,
                    value_ciphertext=b"",
                )
                write_measurement_value(
                    cipher, row, reading=MeasurementValue(5, None, None), mode="archive"
                )
                session.add(row)
        await session.commit()
    response = await summary(rclient, token, fid, member)
    s = response.json()[0]
    assert s["complete"] is True and s["n_total"] == 1 and s["n"] == 0
    assert s["latest"] is None and s["latest_observation_excluded"] is True
    response = await summary(rclient, token, fid, member, metric_type="other")
    assert {s["unit"] for s in response.json()} == {"cups", "ml"}
    assert all(s["daily_totals"]["days_logged"] == 1 for s in response.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["rows", "chunks", "mixed"])
async def test_sparse_urgency_uses_actual_observation_identity_in_each_layout(rclient, layout):
    token, fid, member = await _ctx(rclient, "urgent-layout@example.com")
    response = await rclient.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 2.9,
            "measured_at": AS_OF.isoformat(),
            "source": "device",
        },
    )
    assert response.status_code == 201, response.text
    row_id = response.json()["id"]
    if layout != "rows":
        await pack_clinical_rows(fid, member, [row_id])
    if layout == "mixed":
        created = await rclient.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": member,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 5,
                "measured_at": (AS_OF - dt.timedelta(minutes=2)).isoformat(),
            },
        )
        assert created.status_code == 201
    readings = (
        await rclient.get(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            params={"member_id": member, **BOUNDS},
        )
    ).json()
    s = (await summary(rclient, token, fid, member)).json()[0]
    assert s["urgency"]["observation_id"] == s["latest"]["id"] == readings[-1]["id"]
    assert dt.datetime.fromisoformat(s["urgency"]["observed_at"]) == dt.datetime.fromisoformat(
        readings[-1]["measured_at"]
    ).replace(tzinfo=dt.UTC)
    assert s["urgency"]["trigger"] == "glucose_very_low"
    assert s["glucose_estimates"] is None and s["percentages"] is None
    assert (s["latest"]["id"] == row_id) is (layout == "rows")


@pytest.mark.asyncio
async def test_mixed_collision_preserves_row_identity_and_charges_both_candidates(
    rclient, monkeypatch
):
    from app import db
    from app.models.measurement import Measurement, MetricType, ObservationSource
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.measurement import MeasurementValue, write_measurement_value

    token, fid, member = await _ctx(rclient, "row-wins-summary@example.com")
    created = await rclient.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 5,
            "measured_at": AS_OF.isoformat(),
            "source": "device",
        },
    )
    assert created.status_code == 201, created.text
    await pack_clinical_rows(fid, member, [created.json()["id"]])
    row_id = uuid.uuid4()
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="test"
        ) as cipher:
            row = Measurement(
                id=row_id,
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                unit="mmol/L",
                source=ObservationSource.device,
                measured_at=AS_OF,
                value_ciphertext=b"",
            )
            write_measurement_value(
                cipher, row, reading=MeasurementValue(2.9, None, None), mode="archive"
            )
            session.add(row)
        await session.commit()
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 2)
    response = await summary(rclient, token, fid, member)
    assert response.status_code == 200, response.text
    s = response.json()[0]
    assert s["n_total"] == s["n"] == 1 and s["mean"] == 2.9
    assert s["latest"]["id"] == s["urgency"]["observation_id"] == str(row_id)
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 1)

    def forbidden(*args, **kwargs):
        raise AssertionError("duplicate candidates must be charged before decrypt")

    monkeypatch.setattr("app.services.measurement.explode_chunk", forbidden)
    monkeypatch.setattr("app.services.measurement.decrypt_measurement", forbidden)
    assert (await summary(rclient, token, fid, member)).status_code == 422


@pytest.mark.asyncio
async def test_a_childs_blood_pressure_is_not_staged_as_an_adults(rclient):
    token, fid, adult = await _ctx(rclient, "child-bp@example.com")
    now = dt.datetime.now(dt.UTC)
    made = await rclient.post(
        f"/families/{fid}/members",
        headers=_auth(token),
        json={"display_name": "Robin", "birth_year": now.year - 6},
    )
    assert made.status_code == 201, made.text
    for person in (adult, made.json()["id"]):
        saved = await rclient.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": person,
                "metric_type": "blood_pressure",
                "value": 132,
                "value2": 84,
                "unit": "mmHg",
                "measured_at": (now - dt.timedelta(hours=1)).isoformat(),
            },
        )
        assert saved.status_code == 201, saved.text
    # One read of the whole family judges each person by their own age.
    response = await rclient.get(f"/families/{fid}/measurements/summary", headers=_auth(token))
    assert response.status_code == 200, response.text
    by_person = {s["member_id"]: s for s in response.json()}
    assert by_person[adult]["bp_below_stage1"] is not None
    assert [v["code"] for v in by_person[adult]["verdicts"]] == ["stage_1_range"]
    child = by_person[made.json()["id"]]
    assert child["bp_below_stage1"] is None and child["verdicts"] == []
    assert (child["latest"]["value"], child["latest"]["value2"]) == (132, 84)


@pytest.mark.asyncio
async def test_a_child_is_offered_no_adult_reference_range(rclient):
    token, fid, adult = await _ctx(rclient, "child-range@example.com")
    made = await rclient.post(
        f"/families/{fid}/members",
        headers=_auth(token),
        json={"display_name": "Robin", "birth_year": dt.datetime.now(dt.UTC).year - 6},
    )
    assert made.status_code == 201, made.text
    child = made.json()["id"]
    for person in (adult, child):
        await seed_clinical_readings(rclient, token, fid, person)

    async def suggestions():
        response = await rclient.get(
            f"/families/{fid}/measurements/summary",
            params={"metric_type": "blood_glucose", **BOUNDS},
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
        return {s["member_id"]: s["suggested_range"] for s in response.json()}

    offered = await suggestions()
    assert offered[adult]["label"] == "General reference"
    assert offered[child] is None
    # A target for a recorded condition is not an adult reference, so it is still offered.
    await seed_policy_condition(rclient, token, fid, child, code_system="icd10", code="E10")
    target = (await suggestions())[child]
    assert target["label"] == "Condition-based target"
    assert (target["low"], target["high"]) == (3.9, 10)
