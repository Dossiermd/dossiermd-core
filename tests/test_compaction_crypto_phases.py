"""Two real compactor group transactions use separate, current audited leases."""

import datetime
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.audit import AuditAction, AuditLog
from app.models.family_key import FamilyKey
from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security import recovery
from app.security.locks import acquire_family_crypto_lock
from app.security.rotation import rotate_family_dek
from app.services import measurement_compaction as compaction
from app.services.measurement import MeasurementDraft, MeasurementValue, create_measurements_bulk
from app.services.measurement_codec import ChunkSample, pack_samples
from tests.crypto_write_cases import (
    PRINCIPAL,
    TAKEN_AT,
    EncryptedCell,
    assert_cells_current,
    seed_crypto_family,
    writer_ordering_observer,
)

pytestmark = pytest.mark.security_foundation

NOW = datetime.datetime(2026, 5, 15, 12, tzinfo=datetime.UTC)
DAYS = (TAKEN_AT.date(), TAKEN_AT.date() + datetime.timedelta(days=1))


def _samples(day):
    start = datetime.datetime.combine(day, datetime.time(12), tzinfo=datetime.UTC)
    return [
        ChunkSample(
            start + datetime.timedelta(minutes=5 * index),
            70.0,
            None,
            canonical_value=70.0,
            canonical_unit="kg",
            canonical_status="ready",
            canonical_version=1,
            original_unit="kg",
        )
        for index in range(24)
    ]


async def _seed_two_groups(session):
    seed = await seed_crypto_family(session)
    rows = await create_measurements_bulk(
        session,
        family_id=seed.family_id,
        principal=PRINCIPAL,
        drafts=[
            MeasurementDraft(
                member_id=seed.member_id,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=sample.measured_at,
                reading=MeasurementValue(70.0, None, None),
                source=ObservationSource.device,
            )
            for day in DAYS
            for sample in _samples(day)
        ],
        reason="synthetic two-group compaction source",
    )
    for row in rows:
        row.created_at = datetime.datetime(2026, 1, 18, 12, tzinfo=datetime.UTC)
    await session.commit()
    return seed


async def _cache_source(session, seed):
    rows = list(
        await session.scalars(
            select(Measurement).where(Measurement.family_id == seed.family_id).options(undefer("*"))
        )
    )
    key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
    assert len(rows) == 48
    return rows, key


async def _assert_result(session, seed, mode):
    assert (
        await session.scalar(
            select(FamilyKey.key_version).where(FamilyKey.family_id == seed.family_id)
        )
        == 2
    )
    rows = list(
        await session.scalars(select(Measurement).where(Measurement.family_id == seed.family_id))
    )
    chunks = list(
        await session.scalars(
            select(MeasurementChunk).where(MeasurementChunk.family_id == seed.family_id)
        )
    )
    assert (len(rows), len(chunks)) == ((0, 2) if mode == "on" else (48, 0))
    cells = [
        EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70.0, "value2": null}',
        )
        for row in rows
    ] + [
        EncryptedCell(
            MeasurementChunk,
            chunk.id,
            "payload_ciphertext",
            chunk.aad_context("payload_ciphertext"),
            pack_samples(_samples(chunk.day)),
        )
        for chunk in chunks
    ]
    await assert_cells_current(session, seed.family_id, cells)
    for action, expected in ((AuditAction.key_unwrap, 2), (AuditAction.measurement_compact, 1)):
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == seed.family_id,
                    AuditLog.actor_id == "measurement-compaction",
                    AuditLog.action == action,
                )
            )
            == expected
        )


@pytest.mark.parametrize("mode", ["on", "shadow"])
async def test_compactor_gets_fresh_lease_after_each_group(db_session, monkeypatch, mode):
    seed = await _seed_two_groups(db_session)
    cached = await _cache_source(db_session, seed)
    real_boundary, real_group = compaction.open_family_cipher, compaction._compact_group
    leases = []
    groups = []

    @asynccontextmanager
    async def observe_boundary(session, family_id, principal, **kwargs):
        async with real_boundary(session, family_id, principal, **kwargs) as cipher:
            leases.append(cipher)
            yield cipher

    async def rotate_between_groups(session, **kwargs):
        if groups:
            assert not session.in_transaction()
            assert not session.info.get("family_crypto_locks")
            with pytest.raises(RuntimeError, match="cipher is no longer active"):
                leases[0].encrypt_str("synthetic stale lease")
            async with AsyncSession(db_session.bind, expire_on_commit=False) as rotation:
                await rotate_family_dek(rotation, seed.family_id, PRINCIPAL)
                await rotation.commit()
        result = await real_group(session, **kwargs)
        groups.append(kwargs["group"].day)
        return result

    monkeypatch.setattr(compaction, "open_family_cipher", observe_boundary)
    monkeypatch.setattr(compaction, "_compact_group", rotate_between_groups)
    with writer_ordering_observer(db_session, seed):
        stats = await compaction.compact_family(db_session, seed.family_id, mode=mode, now=NOW)
    assert cached and groups == list(DAYS)
    assert stats.rows_packed == 48 and stats.chunks_written == 2
    assert [cipher.key_version for cipher in leases] == [1, 2]
    for cipher in leases:
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            cipher.encrypt_str("synthetic expired lease")
    await _assert_result(db_session, seed, mode)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("mode", ["on", "shadow"])
async def test_compactor_pg_audit_and_rotation_between_groups(pg_race, monkeypatch, mode):
    async with pg_race.observer() as seed_session:
        seed = await _seed_two_groups(seed_session)
    material = await recovery.prepare_recovery_wrap(seed.family_id, family_engine=pg_race.engine)
    between = pg_race.checkpoint("between-groups")
    between.start.set()
    real_boundary, real_group = compaction.open_family_cipher, compaction._compact_group
    leases, groups, audit_pids = [], [], []
    try:
        async with (
            pg_race.participant("compactor") as worker,
            pg_race.participant("rotation") as rotation,
        ):
            cached = await _cache_source(worker.session, seed)

            @asynccontextmanager
            async def observe_boundary(session, family_id, principal, **kwargs):
                if session is not worker.session:
                    async with real_boundary(session, family_id, principal, **kwargs) as cipher:
                        yield cipher
                    return
                audit = kwargs["audit_session"]
                audit_pid = await audit.scalar(text("SELECT pg_backend_pid()"))
                assert audit_pid not in {worker.pid, rotation.pid}
                async with real_boundary(session, family_id, principal, **kwargs) as cipher:
                    leases.append(cipher)
                    audit_pids.append(audit_pid)
                    assert not audit.in_transaction()
                    assert family_id in session.info["family_crypto_locks"]
                    # The unwrap audit is durable on its independent connection while
                    # the group still holds the family's actual advisory lock.
                    async with pg_race.observer() as observer:
                        assert (
                            await observer.scalar(
                                text("SELECT pg_blocking_pids(:pid)"), {"pid": worker.pid}
                            )
                            == []
                        )
                        assert await observer.scalar(
                            select(func.count())
                            .select_from(AuditLog)
                            .where(
                                AuditLog.family_id == seed.family_id,
                                AuditLog.actor_id == "measurement-compaction",
                                AuditLog.action == AuditAction.key_unwrap,
                            )
                        ) == len(leases)
                    yield cipher

            async def pause_between_groups(session, **kwargs):
                if groups:
                    assert not session.in_transaction()
                    assert not session.info.get("family_crypto_locks")
                    with pytest.raises(RuntimeError, match="cipher is no longer active"):
                        leases[0].encrypt_str("synthetic stale lease")
                    await between.pause()
                result = await real_group(session, **kwargs)
                groups.append(kwargs["group"].day)
                return result

            monkeypatch.setattr(compaction, "open_family_cipher", observe_boundary)
            monkeypatch.setattr(compaction, "_compact_group", pause_between_groups)

            async def run_compactor():
                with writer_ordering_observer(worker.session, seed):
                    stats = await compaction.compact_family(
                        worker.session, seed.family_id, mode=mode, now=NOW
                    )
                assert stats.rows_packed == 48 and stats.chunks_written == 2

            async def rotate_in_gap():
                await between.arrived.wait()
                # A real try-lock witnesses release after group 1, independent of
                # Python session flags; rotation rewrites its committed chunk/rows.
                assert await acquire_family_crypto_lock(rotation.session, seed.family_id)
                await rotate_family_dek(
                    rotation.session, seed.family_id, PRINCIPAL, prepared=material
                )
                await rotation.session.commit()
                between.release.set()

            try:
                await pg_race.run(run_compactor, rotate_in_gap)
            finally:
                between.release.set()
            assert cached and groups == list(DAYS) and len(audit_pids) == 2
            assert [cipher.key_version for cipher in leases] == [1, 2]
            async with pg_race.observer() as observer:
                await _assert_result(observer, seed, mode)
    finally:
        material.close()
