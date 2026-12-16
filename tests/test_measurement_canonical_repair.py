"""Bounded canonical repair preserves originals, checkpoints and failed-access audits."""

import asyncio
import datetime
import json
import os
import uuid
from contextlib import asynccontextmanager

import pytest
import zstandard
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import undefer

from app import db
from app.audit.log import AUDIT_FIXED_REASON, AUDIT_FORMAT_VERSION
from app.models.audit import AuditAction, AuditLog
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import (
    HealthDataSource,
    Measurement,
    MeasurementChunk,
    MeasurementRollupState,
    MetricType,
    ObservationSource,
)
from app.security.boundary import open_family_cipher
from app.services import measurement_canonical_repair as repair
from app.services.measurement import (
    MeasurementValue,
    _chunk_samples,
    chunk_reading_id,
    write_measurement_value,
)
from app.services.measurement_codec import ChunkSample
from tests.test_measurement_validation import _auth, _ctx

AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


async def seed_legacy(fid, mid, n=501, *, ids=None, unit="mg/dL"):
    ids = sorted(ids if ids is not None else (uuid.uuid4() for _ in range(n)))
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, repair.REPAIR_PRINCIPAL, reason="repair fixture"
        ) as c:
            for i, rid in enumerate(ids):
                m = Measurement(
                    id=rid,
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.blood_glucose,
                    unit=unit,
                    measured_at=AT + datetime.timedelta(minutes=i),
                    created_at=AT + datetime.timedelta(days=1),
                    source=ObservationSource.manual,
                    canonical_status="pending",
                    value_ciphertext=b"",
                )
                m.value_ciphertext = c.encrypt_str(
                    json.dumps({"value": 90.091, "value2": None}),
                    context=m.aad_context("value_ciphertext"),
                )
                s.add(m)
        await s.commit()
    return ids


async def state_for(s, fid, key=repair.REPAIR_KEY):
    return await s.scalar(
        select(ClinicalDataRepairState).where(
            ClinicalDataRepairState.family_id == fid, ClinicalDataRepairState.repair_key == key
        )
    )


async def batch(fid, **kwargs):
    async with db.SessionLocal() as s:
        return await repair.repair_measurement_canonical_batch(
            s, fid, repair.REPAIR_PRINCIPAL, **kwargs
        )


async def test_legacy_repair_and_compaction_preserve_canonical_samples(client):
    from app.services.measurement_compaction import compact_family
    from tests.test_pg_compaction import _now

    _, family, member = await _ctx(client, "repair-then-pack@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), 30)
    assert (await batch(fid)).processed == 30
    async with db.SessionLocal() as s:
        await s.execute(
            update(Measurement)
            .where(Measurement.id.in_(ids))
            .values(source=ObservationSource.device)
        )
        await s.commit()
        assert (await compact_family(s, fid, mode="on", now=_now())).rows_packed == 30
        await s.commit()
    async with db.SessionLocal() as s:
        chunk = await s.scalar(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == fid)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        )
        assert chunk.canonical_version == 1
        async with open_family_cipher(s, fid, repair.REPAIR_PRINCIPAL, reason="verify") as cipher:
            samples = _chunk_samples(cipher, chunk)
        assert len(samples) == 30
        assert [sample.value for sample in samples] == [90.091] * 30
        assert [sample.canonical_value for sample in samples] == [5.0] * 30


async def assert_persisted_row_repair_preserves_columns(client, status, current):
    _, family, member = await _ctx(client, f"repair-columns-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    rid, origin_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with db.SessionLocal() as s:
        s.add(HealthDataSource(id=source_id, family_id=fid, member_id=mid, label="fixture"))
        async with open_family_cipher(
            s, fid, repair.REPAIR_PRINCIPAL, reason="repair fixture"
        ) as c:
            origin = Measurement(
                id=origin_id,
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=AT,
                value_ciphertext=b"",
            )
            write_measurement_value(c, origin, reading=MeasurementValue(70, None, None))
            s.add(origin)
            await s.flush()
            row = Measurement(
                id=rid,
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.other if status == "custom" else MetricType.blood_glucose,
                custom_metric="fixture metric" if status == "custom" else None,
                unit="mg/dL" if status == "ready" else "cups",
                original_unit="entered spelling",
                measured_at=AT + datetime.timedelta(microseconds=123456),
                source=ObservationSource.health_app,
                source_id=source_id,
                source_app="fixture app",
                origin_id=origin_id,
                value_ciphertext=b"",
                created_at=datetime.datetime(2019, 1, 1, 0, 0, 0, 123456, tzinfo=datetime.UTC),
                updated_at=datetime.datetime(2020, 1, 1, 0, 0, 0, 654321, tzinfo=datetime.UTC),
            )
            write_measurement_value(
                c, row, reading=MeasurementValue(90.091, 7.5, "fixture note"), mode="archive"
            )
            assert row.canonical_status == status
            if not current:
                row.canonical_value_ciphertext = row.canonical_unit = row.canonical_version = None
                row.canonical_status = "pending"
            s.add(row)
        await s.commit()
    # Core column reads in separate sessions cannot reuse the writer's in-memory state.
    stmt = select(*Measurement.__table__.columns).where(Measurement.id == rid)
    async with db.SessionLocal() as s:
        before = dict((await s.execute(stmt)).mappings().one())
    if current:
        async with db.SessionLocal() as s:
            async with open_family_cipher(
                s, fid, repair.REPAIR_PRINCIPAL, reason="repair assertion"
            ) as c:
                write_measurement_value(c, await s.get(Measurement, rid), mode="repair")
            await s.commit()
    result = await batch(fid)
    assert result.processed == int(not current)
    async with db.SessionLocal() as s:
        after = dict((await s.execute(stmt)).mappings().one())
    canonical_columns = {
        "canonical_value_ciphertext",
        "canonical_unit",
        "canonical_status",
        "canonical_version",
    }
    assert {k: v for k, v in after.items() if k not in canonical_columns} == {
        k: v for k, v in before.items() if k not in canonical_columns
    }
    assert (after["canonical_status"], after["canonical_version"]) == (status, 1)
    if current:
        assert after == before
    elif status == "ready":
        assert after["canonical_value_ciphertext"] is not None


@pytest.mark.parametrize("status", ["ready", "custom", "unconvertible"])
@pytest.mark.parametrize("current", [False, True], ids=["repair", "current-noop"])
async def test_repair_preserves_every_persisted_noncanonical_column(client, status, current):
    await assert_persisted_row_repair_preserves_columns(client, status, current)


@pytest.mark.pg
@pytest.mark.skipif(not os.environ.get("DM_TEST_DATABASE_URL"), reason="DM_TEST_DATABASE_URL unset")
@pytest.mark.parametrize("status", ["ready", "custom", "unconvertible"])
@pytest.mark.parametrize("current", [False, True], ids=["repair", "current-noop"])
async def test_pg_repair_preserves_every_persisted_noncanonical_column(pg_client, status, current):
    await assert_persisted_row_repair_preserves_columns(pg_client, status, current)


@pytest.mark.parametrize("size", [1, 500])
async def test_batch_cursor_and_data_commit_together(client, size):
    _, family, member = await _ctx(client, "repair-batch@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, size + 1)
    result = await batch(fid, batch_size=size)
    assert result.processed == result.ready == size and result.chunks == 0
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        assert state.cursor == ids[size - 1] and state.processed_count == size
        assert (await s.get(Measurement, ids[size - 1])).canonical_status == "ready"
        assert (await s.get(Measurement, ids[size])).canonical_status == "pending"
        rollup = await s.scalar(
            select(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
        )
        assert rollup.version == 0
        assert await repair.canonical_repair_counts(s, fid) == {
            "pending_rows": 1,
            "pending_chunks": 0,
            "processed": size,
            "ready": size,
            "unconvertible": 0,
            "custom": 0,
        }


@pytest.mark.parametrize("size", [0, 501])
async def test_invalid_batch_size_persists_nothing(client, size):
    _, family, _ = await _ctx(client, "repair-size@example.com")
    fid = uuid.UUID(family)
    with pytest.raises(ValueError):
        await batch(fid, batch_size=size)
    async with db.SessionLocal() as s:
        assert await state_for(s, fid) is None


async def test_final_scan_finds_lower_uuid_and_forged_complete(client):
    _, family, member = await _ctx(client, "repair-cursor@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 1)
    await batch(fid, batch_size=1)
    low = uuid.UUID(int=1)
    assert low < ids[0]
    await seed_legacy(fid, mid, ids=[low])
    for _ in range(6):
        result = await batch(fid, batch_size=1)
        async with db.SessionLocal() as s:
            status = (await s.get(Measurement, low)).canonical_status
        if result.phase == "rollups":
            assert status == "ready"
            break
    else:
        pytest.fail("primary repair did not reach rollups")
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        state.phase = "complete"
        state.cursor = ids[0]
        row = await s.get(Measurement, low)
        row.canonical_status, row.canonical_version = "pending", None
        await s.commit()
    async with db.SessionLocal() as s:
        assert fid in await repair.canonical_repair_candidates(s)
    assert (await batch(fid, batch_size=1)).processed == 1


async def test_other_family_and_sleep_state_untouched(client):
    _, family, member = await _ctx(client, "repair-isolation@example.com")
    _, other, other_member = await _ctx(client, "repair-other@example.com")
    fid, mid, other = uuid.UUID(family), uuid.UUID(member), uuid.UUID(other)
    await seed_legacy(fid, mid, 1)
    other_ids = await seed_legacy(other, uuid.UUID(other_member), 1)
    async with db.SessionLocal() as s:
        s.add(
            ClinicalDataRepairState(
                family_id=fid, repair_key="sleep_semantics_v1", phase="paused", processed_count=7
            )
        )
        await s.commit()
    await batch(fid)
    async with db.SessionLocal() as s:
        assert (await state_for(s, fid, "sleep_semantics_v1")).processed_count == 7
        assert (await s.get(Measurement, other_ids[0])).canonical_status == "pending"
        assert await state_for(s, other) is None


async def test_discovery_rejects_a_row_pointing_at_another_familys_member(client):
    _, family, _ = await _ctx(client, "repair-wrong-owner@example.com")
    _, _, foreign_member = await _ctx(client, "repair-foreign-member@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(foreign_member), 1)
    async with db.SessionLocal() as s:
        assert fid not in await repair.canonical_repair_candidates(s)
        assert (await repair.canonical_repair_counts(s, fid))["pending_rows"] == 0


@pytest.mark.parametrize(
    "failure", ["raw", "canonical", "malformed", "injected", "database", "cancelled"]
)
async def test_failed_batch_rolls_back_data_and_retains_private_audit(
    client, monkeypatch, caplog, failure
):
    _, family, member = await _ctx(client, "repair-failure@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), 2)
    async with db.SessionLocal() as s:
        second = await s.get(Measurement, ids[1])
        if failure == "raw":
            second.value_ciphertext = b"corrupt"
        elif failure == "canonical":
            second.canonical_value_ciphertext = b"corrupt"
        elif failure == "malformed":
            async with open_family_cipher(
                s, fid, repair.REPAIR_PRINCIPAL, reason="repair fixture"
            ) as c:
                second.value_ciphertext = c.encrypt_str(
                    "[]", context=second.aad_context("value_ciphertext")
                )
        await s.execute(delete(AuditLog).where(AuditLog.family_id == fid))
        await s.commit()
    original = repair.write_measurement_value

    def inject(cipher, target, **kwargs):
        if target.id == ids[1] and failure in ("injected", "database", "cancelled"):
            if failure == "cancelled":
                raise asyncio.CancelledError()
            if failure == "database":
                raise IntegrityError(
                    "data work", {}, RuntimeError("secret medical note 90.091 mg/dL")
                )
            raise RuntimeError("secret medical note 90.091 mg/dL")
        return original(cipher, target, **kwargs)

    monkeypatch.setattr(repair, "write_measurement_value", inject)
    if failure in ("injected", "database"):
        with pytest.raises(RuntimeError, match="^measurement_canonical_repair_failed$"):
            await batch(fid)
    elif failure == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await batch(fid)
    else:
        assert (await batch(fid)).phase == "paused"
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        assert state.cursor is None and state.processed_count == 0
        assert (await s.get(Measurement, ids[0])).canonical_status == "pending"
        audits = list((await s.scalars(select(AuditLog).where(AuditLog.family_id == fid))).all())
        assert {a.action for a in audits} == {
            AuditAction.key_unwrap,
            AuditAction.measurement_canonical_repair,
        }
        assert all(a.actor_id == "measurement-canonical-backfill" for a in audits)
        failed = next(a for a in audits if a.action == AuditAction.measurement_canonical_repair)
        assert failed.resource is None
        assert failed.evidence_ids == [str(ids[1])]
        assert failed.reason == AUDIT_FIXED_REASON
        assert failed.format_version == AUDIT_FORMAT_VERSION
        text = " ".join(str((a.resource, a.reason)) for a in audits) + caplog.text
        for secret in ("90.091", "mg/dL", "medical note", "corrupt", "[]"):
            assert secret not in text
    if failure in ("raw", "canonical", "malformed"):
        async with db.SessionLocal() as s:
            assert fid not in await repair.canonical_repair_candidates(s)
        assert (await batch(fid)).phase == "paused"
        assert (await batch(fid, resume_paused=True)).phase == "paused"


@pytest.mark.parametrize("skip", ["family_erasure", "member_erasure", "key", "missing"])
async def test_missing_or_erasing_family_never_opens_boundary_or_creates_state(
    client, monkeypatch, skip
):
    _, family, member = await _ctx(client, "repair-skip@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as s:
        if skip == "family_erasure":
            (await s.get(Family, fid)).erasure_requested_at = AT
        elif skip == "member_erasure":
            (await s.get(FamilyMember, mid)).erasure_requested_at = AT
        elif skip == "key":
            await s.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        await s.commit()
    if skip == "missing":
        fid = uuid.uuid4()

    def unexpected(*args, **kwargs):
        raise AssertionError("ineligible family opened a boundary")

    monkeypatch.setattr(repair, "open_family_cipher", unexpected)
    assert (await batch(fid)).missing
    async with db.SessionLocal() as s:
        assert await state_for(s, fid) is None
        assert fid not in await repair.canonical_repair_candidates(s)


async def test_terminal_unsupported_does_not_retry_and_discovery_is_tier_zero(client, monkeypatch):
    _, family, member = await _ctx(client, "repair-terminal@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1, unit="cups")
    assert (await batch(fid)).unconvertible == 1
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        state.phase = "complete"
        rollup = await s.scalar(
            select(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
        )
        rollup.version = repair.ROLLUP_PAYLOAD_VERSION
        await s.commit()

    def unexpected(*args, **kwargs):
        raise AssertionError("discovery decrypted data")

    monkeypatch.setattr(repair, "open_family_cipher", unexpected)
    async with db.SessionLocal() as s:
        assert fid not in await repair.canonical_repair_candidates(s)
        assert (await repair.canonical_repair_counts(s, fid))["pending_rows"] == 0


async def test_empty_idle_families_are_not_candidates(client):
    _, family, _ = await _ctx(client, "repair-empty@example.com")
    async with db.SessionLocal() as s:
        assert uuid.UUID(family) not in await repair.canonical_repair_candidates(s)


async def seed_chunks(
    fid, mid, *, header=None, fmt=2, metric=MetricType.blood_glucose, unit="mg/dL", n=2
):
    ids = sorted(uuid.uuid4() for _ in range(n))
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, repair.REPAIR_PRINCIPAL, reason="repair fixture"
        ) as c:
            for cid in ids:
                chunk = MeasurementChunk(
                    id=cid,
                    family_id=fid,
                    member_id=mid,
                    metric_type=metric,
                    unit=unit,
                    custom_metric="Custom" if metric == MetricType.other else None,
                    original_unit="MG/DL" if unit == "mg/dL" else unit,
                    source=ObservationSource.device,
                    source_app="fixture app",
                    day=AT.date(),
                    start_at=AT,
                    end_at=AT + datetime.timedelta(microseconds=1),
                    count=2,
                    payload_ciphertext=b"",
                )
                if fmt == 1:
                    payload = {
                        "fmt": 1,
                        "t0": int(AT.timestamp() * 1_000_000),
                        "dt": [1],
                        "v": [90.091, 180.182],
                        "v2": [None, 7.5],
                    }
                    chunk.payload_ciphertext = c.encrypt(
                        zstandard.ZstdCompressor().compress(json.dumps(payload).encode()),
                        context=chunk.aad_context("payload_ciphertext"),
                    )
                else:
                    values = [
                        ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 1, "MG/DL"),
                        ChunkSample(chunk.end_at, 180.182, 7.5, original_unit="mg/dl"),
                    ]
                    if unit != "mg/dL":
                        values = [
                            ChunkSample(v.measured_at, v.value, v.value2, original_unit=unit)
                            for v in values
                        ]
                    write_measurement_value(c, chunk, samples=values, mode="preserve")
                chunk.canonical_version = header
                s.add(chunk)
        state = await state_for(s, fid)
        if state is None:
            s.add(
                ClinicalDataRepairState(
                    family_id=fid, repair_key=repair.REPAIR_KEY, phase="chunks", registry_version=1
                )
            )
        else:
            state.phase, state.cursor = "chunks", None
        await s.commit()
    return ids


@pytest.mark.parametrize("fmt,header,repaired", [(1, None, 2), (2, None, 1), (2, 0, 2)])
async def test_one_chunk_replacement_preserves_originals_and_old_ids_are_404(
    client, fmt, header, repaired
):
    token, family, member = await _ctx(client, "repair-chunk@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    row_ids = await seed_legacy(fid, mid, 1)
    ids = await seed_chunks(fid, mid, fmt=fmt, header=header)
    result = await batch(fid)
    assert result.chunks == 1 and result.processed == result.ready == repaired
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        assert state.cursor == ids[0] and state.processed_count == repaired
        assert (await s.get(Measurement, row_ids[0])).canonical_status == "pending"
        chunks = list(
            (
                await s.scalars(
                    select(MeasurementChunk)
                    .where(MeasurementChunk.family_id == fid)
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                )
            ).all()
        )
        assert len(chunks) == 2 and ids[0] not in {c.id for c in chunks}
        assert (await s.get(MeasurementChunk, ids[1])).canonical_version == header
        new = next(c for c in chunks if c.id != ids[1])
        async with open_family_cipher(
            s, fid, repair.REPAIR_PRINCIPAL, reason="repair assertion"
        ) as c:
            out = _chunk_samples(c, new)
        assert new.canonical_version == 1 and new.count == 2
        assert [v.value for v in out] == [90.091, 180.182]
        assert [v.value2 for v in out] == [None, 7.5]
        assert [v.canonical_value for v in out] == pytest.approx([5, 10])
        assert out[1].canonical_value2 == pytest.approx(7.5 / 18.0182)
        assert [v.original_unit for v in out] == (
            ["MG/DL", "MG/DL"] if fmt == 1 else ["MG/DL", "mg/dl"]
        )
        assert (out[1].measured_at - out[0].measured_at).total_seconds() == 0.000001
        assert new.source_app == "fixture app"
    old_id = chunk_reading_id(ids[0], 0)
    for method, kwargs in ((client.patch, {"json": {"value": 99}}), (client.delete, {})):
        response = await method(
            f"/families/{fid}/measurements/{old_id}", headers=_auth(token), **kwargs
        )
        assert response.status_code == 404


@pytest.mark.parametrize(
    "metric,unit,status",
    [(MetricType.other, "cups", "custom"), (MetricType.blood_glucose, "cups", "unconvertible")],
)
async def test_chunk_classification_is_terminal_without_invented_pair(client, metric, unit, status):
    _, family, member = await _ctx(client, "repair-chunk-terminal@example.com")
    fid = uuid.UUID(family)
    await seed_chunks(fid, uuid.UUID(member), metric=metric, unit=unit, n=1)
    result = await batch(fid)
    assert result.processed == 2 and getattr(result, status) == 2
    async with db.SessionLocal() as s:
        chunk = await s.scalar(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == fid)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        )
        async with open_family_cipher(
            s, fid, repair.REPAIR_PRINCIPAL, reason="repair assertion"
        ) as c:
            values = _chunk_samples(c, chunk)
        assert all(
            v.canonical_status == status
            and v.canonical_value is None
            and v.canonical_value2 is None
            for v in values
        )
    assert (await batch(fid)).processed == 0


@pytest.mark.parametrize("failure", ["corrupt", "verification"])
async def test_chunk_failure_preserves_source_checkpoint_and_audits(client, monkeypatch, failure):
    _, family, member = await _ctx(client, "repair-chunk-failure@example.com")
    fid = uuid.UUID(family)
    ids = await seed_chunks(fid, uuid.UUID(member), n=1)
    async with db.SessionLocal() as s:
        if failure == "corrupt":
            chunk = await s.get(MeasurementChunk, ids[0])
            chunk.payload_ciphertext = b"corrupt"
        await s.execute(delete(AuditLog).where(AuditLog.family_id == fid))
        await s.commit()
    if failure == "verification":
        original = repair.rewrite_chunk

        async def bad_rewrite(*args, **kwargs):
            new = await original(*args, **kwargs)
            new.count += 1
            return new

        monkeypatch.setattr(repair, "rewrite_chunk", bad_rewrite)
    assert (await batch(fid)).phase == "paused"
    async with db.SessionLocal() as s:
        assert (
            list(
                await s.scalars(
                    select(MeasurementChunk.id).where(MeasurementChunk.family_id == fid)
                )
            )
            == ids
        )
        state = await state_for(s, fid)
        assert state.cursor is None and state.processed_count == 0
        actions = list(await s.scalars(select(AuditLog.action).where(AuditLog.family_id == fid)))
        assert set(actions) == {AuditAction.key_unwrap, AuditAction.measurement_canonical_repair}
        failed = await s.scalar(
            select(AuditLog).where(
                AuditLog.family_id == fid,
                AuditLog.action == AuditAction.measurement_canonical_repair,
            )
        )
        assert failed.resource is None
        assert failed.evidence_ids == [str(ids[0])]
        assert failed.reason == AUDIT_FIXED_REASON
        assert failed.format_version == AUDIT_FORMAT_VERSION


@pytest.mark.parametrize("rollback_fails", [False, True])
async def test_commit_failure_never_claims_or_advances_a_batch(client, monkeypatch, rollback_fails):
    _, family, member = await _ctx(client, "repair-commit@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        rollback = s.rollback

        async def fail_commit():
            raise OperationalError("commit", {}, RuntimeError("secret"))

        monkeypatch.setattr(s, "commit", fail_commit)
        if rollback_fails:

            async def fail_rollback():
                await rollback()
                raise OperationalError("rollback", {}, RuntimeError("rollback secret"))

            monkeypatch.setattr(s, "rollback", fail_rollback)
        with pytest.raises(RuntimeError, match="^measurement_canonical_repair_failed$"):
            await repair.repair_measurement_canonical_batch(s, fid, repair.REPAIR_PRINCIPAL)
    async with db.SessionLocal() as s:
        assert await state_for(s, fid) is None
        assert (await s.get(Measurement, ids[0])).canonical_status == "pending"


@pytest.mark.parametrize("cancel", [False, True])
async def test_boundary_closes_before_any_batch_commit(client, monkeypatch, cancel):
    _, family, member = await _ctx(client, "repair-cipher-close@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1)
    boundary = repair.open_family_cipher
    closed = []

    @asynccontextmanager
    async def capture(*args, **kwargs):
        async with boundary(*args, **kwargs) as c:
            try:
                yield c
            finally:
                closed.append(c)

    monkeypatch.setattr(repair, "open_family_cipher", capture)
    if cancel:

        def cancelled(*args, **kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(repair, "write_measurement_value", cancelled)
    async with db.SessionLocal() as s:
        commit = s.commit

        async def checked_commit():
            assert len(closed) == 1 and not any(closed[0]._dek)
            await commit()

        monkeypatch.setattr(s, "commit", checked_commit)
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await repair.repair_measurement_canonical_batch(s, fid, repair.REPAIR_PRINCIPAL)
        else:
            assert (
                await repair.repair_measurement_canonical_batch(s, fid, repair.REPAIR_PRINCIPAL)
            ).processed == 1


async def test_busy_try_lock_persists_nothing(client, monkeypatch):
    _, family, member = await _ctx(client, "repair-busy@example.com")
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), 1)

    async def busy(session, family_id, *, blocking):
        assert family_id == fid and not blocking
        return False

    monkeypatch.setattr(repair, "acquire_family_crypto_lock", busy)
    result = await batch(fid)
    assert result.busy and result.phase == "pending" and result.processed == 0
    async with db.SessionLocal() as s:
        assert await state_for(s, fid) is None
        assert (await s.get(Measurement, ids[0])).canonical_status == "pending"


async def test_chunk_cursor_wraps_and_current_chunk_is_untouched(client):
    _, family, member = await _ctx(client, "repair-chunk-cursor@example.com")
    fid = uuid.UUID(family)
    ids = await seed_chunks(fid, uuid.UUID(member), n=1)
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        state.cursor = uuid.UUID(int=(1 << 128) - 1)
        await s.commit()
    assert (await batch(fid)).processed == 0
    assert (await batch(fid)).chunks == 1
    async with db.SessionLocal() as s:
        current = await s.scalar(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == fid)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        )
        cid, blob = current.id, current.payload_ciphertext
        assert cid != ids[0]
    assert (await batch(fid)).chunks == 0
    async with db.SessionLocal() as s:
        current = await s.scalar(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == fid)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        )
        assert (current.id, current.payload_ciphertext, current.canonical_version) == (cid, blob, 1)


async def test_discovery_pages_noncurrent_versions_and_missing_rollup_coverage(client):
    families = []
    for i, version in enumerate((None, 0, 99)):
        _, family, member = await _ctx(client, f"repair-discovery-{i}@example.com")
        fid = uuid.UUID(family)
        families.append(fid)
        ids = await seed_legacy(fid, uuid.UUID(member), 1)
        async with db.SessionLocal() as s:
            row = await s.get(Measurement, ids[0])
            row.canonical_status, row.canonical_version = "ready", version
            s.add(
                ClinicalDataRepairState(
                    family_id=fid,
                    repair_key=repair.REPAIR_KEY,
                    phase="complete",
                    registry_version=1,
                )
            )
            await s.commit()
    async with db.SessionLocal() as s:
        first = await repair.canonical_repair_candidates(s, limit=2)
        rest = await repair.canonical_repair_candidates(s, after=first[-1], limit=2)
        assert first + rest == sorted(families)
    for fid in families:
        assert (await batch(fid)).processed == 1
        async with db.SessionLocal() as s:
            (await state_for(s, fid)).phase = "complete"
            await s.execute(
                delete(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
            )
            await s.commit()
        async with db.SessionLocal() as s:
            assert fid in await repair.canonical_repair_candidates(s)


@pytest.mark.parametrize("phase", ["rows", "chunks", "rollups", "complete"])
async def test_phase_exit_scans_again_after_a_late_pending_observation(client, monkeypatch, phase):
    _, family, member = await _ctx(client, "repair-final-scan@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    if phase != "chunks":
        ids = await seed_legacy(fid, mid, 1)
        await batch(fid)
        model, changes = Measurement, {"canonical_status": "pending", "canonical_version": None}
    else:
        await seed_chunks(fid, mid, n=1)
        await batch(fid)
        async with db.SessionLocal() as s:
            ids = list(
                await s.scalars(
                    select(MeasurementChunk.id).where(MeasurementChunk.family_id == fid)
                )
            )
        model, changes = MeasurementChunk, {"canonical_version": 0}
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        state.phase, state.cursor = phase, uuid.UUID(int=(1 << 128) - 1)
        if phase in ("rollups", "complete"):
            rollup = await s.scalar(
                select(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
            )
            rollup.version = repair.ROLLUP_PAYLOAD_VERSION
        await s.commit()
    async with db.SessionLocal() as s:
        scalar = s.scalar
        inserted = False

        async def introduce_pending(statement, *args, **kwargs):
            nonlocal inserted
            result = await scalar(statement, *args, **kwargs)
            sql = str(statement)
            if not inserted and sql.startswith("SELECT EXISTS") and model.__tablename__ in sql:
                await s.execute(update(model).where(model.id == ids[0]).values(**changes))
                inserted = True
            return result

        monkeypatch.setattr(s, "scalar", introduce_pending)
        result = await repair.repair_measurement_canonical_batch(s, fid, repair.REPAIR_PRINCIPAL)
        assert inserted and result.processed == 0
        assert result.phase == ("chunks" if phase == "chunks" else "rows")
    assert (await batch(fid)).processed == (2 if phase == "chunks" else 1)
