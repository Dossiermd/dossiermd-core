"""Real writer/compactor commit boundaries; PostgreSQL supplies contention evidence."""

import asyncio
import sys

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import undefer

from app.models.audit import AuditAction, AuditLog
from app.models.family_key import FamilyKey
from app.models.measurement import Measurement, MeasurementChunk
from app.models.record import MedicalRecord
from app.security import locks
from tests.crypto_measurement_cases import prepare_raw
from tests.crypto_write_cases import (
    WRITE_CASES,
    WRITE_COMMIT_OUTCOME,
    assert_cells_current,
    seed_crypto_family,
    write_record,
    writer_ordering_observer,
)

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]
COMPACTOR = next(case for case in WRITE_CASES if case.name == "compaction")


async def _count(session, model, family_id):
    return await session.scalar(
        select(func.count()).select_from(model).where(model.family_id == family_id)
    )


async def _writer_compactor_race(harness, monkeypatch, *, first, outcome):
    async with harness.observer() as setup:
        seed = await seed_crypto_family(setup)
        await prepare_raw(setup, seed)
        await setup.commit()
    held, waiting = harness.checkpoint("commit-boundary"), harness.checkpoint("waiter")
    held.start.set()
    waiting.start.set()
    failed_try_lock, compactor_done = asyncio.Event(), asyncio.Event()
    writer_cells, compacted_cells = [], []
    blocking_edge_seen = False
    parked = False
    real_lock = locks.acquire_family_crypto_lock
    try:
        async with (
            harness.participant("writer") as writer,
            harness.participant("compactor") as compactor,
        ):
            participants = {"writer": writer, "compactor": compactor}
            holder = participants[first]
            waiter = participants["compactor" if first == "writer" else "writer"]
            cached = []
            for participant in (writer, compactor):
                cached.append(
                    await participant.session.scalar(
                        select(FamilyKey).where(FamilyKey.family_id == seed.family_id)
                    )
                )
                cached.extend(
                    await participant.session.scalars(
                        select(Measurement)
                        .where(Measurement.family_id == seed.family_id)
                        .options(undefer("*"))
                    )
                )
            assert cached

            async def gate_lock(session, family_id, **kwargs):
                if (
                    session is waiter.session
                    and family_id == seed.family_id
                    and family_id not in session.info.get("family_crypto_locks", {})
                ):
                    waiting.arrived.set()
                acquired = await real_lock(session, family_id, **kwargs)
                if not acquired and session is compactor.session and family_id == seed.family_id:
                    failed_try_lock.set()
                return acquired

            for module in list(sys.modules.values()):
                if module is not None and getattr(module, "__name__", "").startswith("app."):
                    for name, value in list(vars(module).items()):
                        if value is real_lock:
                            monkeypatch.setattr(module, name, gate_lock)

            async def pause_at_commit(session, model):
                nonlocal parked
                assert session is holder.session and not parked
                assert seed.family_id in session.info["family_crypto_locks"]
                await session.flush()
                assert await _count(session, model, seed.family_id) == 1
                # The real service has left its cipher scope, but its target DML
                # and family transaction lock remain until commit/rollback below.
                assert not session.info.get("family_crypto_leases")
                parked = True
                await held.pause()

            original_compactor_commit = compactor.session.commit

            async def compactor_commit():
                if (
                    first == "compactor"
                    and not parked
                    and seed.family_id in compactor.session.info.get("family_crypto_locks", {})
                ):
                    await pause_at_commit(compactor.session, MeasurementChunk)
                await original_compactor_commit()

            monkeypatch.setattr(compactor.session, "commit", compactor_commit)

            async def run_writer():
                nonlocal writer_cells
                if first != "writer":
                    await held.arrived.wait()
                with writer_ordering_observer(writer.session, seed):
                    writer_cells = await write_record(writer.session, seed)
                    if first == "writer":
                        await pause_at_commit(writer.session, MedicalRecord)
                    await getattr(writer.session, outcome if first == "writer" else "commit")()

            async def run_compactor():
                nonlocal compacted_cells
                if first != "compactor":
                    await held.arrived.wait()
                token = WRITE_COMMIT_OUTCOME.set(outcome if first == "compactor" else "commit")
                try:
                    with writer_ordering_observer(compactor.session, seed):
                        # This invokes compact_family, including its real group
                        # transaction and target-DML commit-failure injection.
                        compacted_cells = await COMPACTOR.run(compactor.session, seed)
                finally:
                    WRITE_COMMIT_OUTCOME.reset(token)
                    compactor_done.set()

            async def witness():
                nonlocal blocking_edge_seen
                await held.arrived.wait()
                await waiting.arrived.wait()
                if first == "compactor":
                    await harness.assert_blocked(writer.pid, compactor.pid)
                    blocking_edge_seen = True
                else:
                    # A real failed pg_try_advisory_xact_lock causes the complete
                    # compactor to skip; it never becomes a blocking waiter.
                    await failed_try_lock.wait()
                    await compactor_done.wait()
                    assert compacted_cells == []
                held.release.set()

            await harness.run(run_writer, run_compactor, witness)
            assert parked
            assert blocking_edge_seen is (first == "compactor")
            async with harness.observer() as observer:
                observer_pid = await observer.scalar(text("SELECT pg_backend_pid()"))
                assert len({writer.pid, compactor.pid, observer_pid}) == 3
                compacted = first == "compactor" and outcome == "commit"
                wrote_record = first != "writer" or outcome == "commit"
                assert await _count(observer, Measurement, seed.family_id) == (
                    0 if compacted else 24
                )
                assert await _count(observer, MeasurementChunk, seed.family_id) == int(compacted)
                assert await _count(observer, MedicalRecord, seed.family_id) == int(wrote_record)
                expected = [
                    cell for cell in seed.controls if not compacted or cell.model is not Measurement
                ]
                if compacted:
                    expected.extend(compacted_cells)
                if wrote_record:
                    expected.extend(writer_cells)
                await assert_cells_current(observer, seed.family_id, expected)
                for action, count in (
                    (AuditAction.key_unwrap, int(first == "compactor")),
                    (AuditAction.measurement_compact, int(first == "writer" or compacted)),
                ):
                    assert (
                        await observer.scalar(
                            select(func.count())
                            .select_from(AuditLog)
                            .where(
                                AuditLog.family_id == seed.family_id,
                                AuditLog.actor_id == "measurement-compaction",
                                AuditLog.action == action,
                            )
                        )
                        == count
                    )
    finally:
        held.release.set()


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_writer_waits_for_compactor_commit_boundary(pg_race, monkeypatch, outcome):
    await _writer_compactor_race(pg_race, monkeypatch, first="compactor", outcome=outcome)


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_compactor_skips_writer_commit_boundary(pg_race, monkeypatch, outcome):
    await _writer_compactor_race(pg_race, monkeypatch, first="writer", outcome=outcome)
