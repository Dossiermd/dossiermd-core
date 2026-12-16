"""Host checks of race orchestration; SQLite supplies no PostgreSQL lock evidence."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family_key import FamilyKey
from app.security.rotation import rotate_family_dek
from tests.crypto_write_cases import (
    PRINCIPAL,
    WRITE_CASES,
    assert_cells_current,
    run_write_rotation_race,
    seed_crypto_family,
    write_record,
)
from tests.pg_races import PgRaceHarness, RaceParticipant

pytestmark = pytest.mark.security_foundation


async def test_cancelled_rewrap_finish_restores_unrelated_family_master(db_session):
    seed = await seed_crypto_family(db_session)
    controls = await write_record(db_session, seed)
    await db_session.commit()
    committed, release = asyncio.Event(), asyncio.Event()

    class PausedCommitSession(AsyncSession):
        async def commit(self):
            await super().commit()
            committed.set()
            await release.wait()

    class CancelFinishHarness(PgRaceHarness):
        @asynccontextmanager
        async def observer(self):
            async with AsyncSession(db_session.bind, expire_on_commit=False) as session:
                yield session

        @asynccontextmanager
        async def participant(self, name):
            model = PausedCommitSession if name == "rotation" else AsyncSession
            async with model(db_session.bind, expire_on_commit=False) as session:
                yield RaceParticipant(session, 1 if name == "writer" else 2)

        async def run(self, *participants):
            holder = asyncio.create_task(participants[1]())
            self.checkpoint("holder").release.set()
            try:
                async with asyncio.timeout(self.watchdog_seconds):
                    await committed.wait()
                    holder.cancel()
                    release.set()
                    await holder
            finally:
                release.set()
                holder.cancel()
                await asyncio.gather(holder, return_exceptions=True)

    case = next(case for case in WRITE_CASES if case.name == "record")
    with pytest.raises(asyncio.CancelledError):
        await run_write_rotation_race(
            CancelFinishHarness(None),
            case,
            first="rotation",
            outcome="commit",
            operation="rewrap",
            cleanup_seed=True,
        )
    await assert_cells_current(db_session, seed.family_id, controls)


@pytest.mark.parametrize("first", ["writer", "rotation"])
@pytest.mark.parametrize("operation", ["rotation", "rewrap"])
async def test_lazily_imported_rag_writer_uses_each_races_lock_observer(
    db_session, monkeypatch, first, operation
):
    import importlib
    import sys

    import app.rag

    # A module first imported while the runner patches lock aliases must not retain
    # that race's gate when the next race installs its own observer.
    monkeypatch.delitem(sys.modules, "app.rag.indexer", raising=False)
    monkeypatch.delattr(app.rag, "indexer", raising=False)

    class RendezvousReached(Exception):
        pass

    class HostHarness(PgRaceHarness):
        @asynccontextmanager
        async def observer(self):
            async with AsyncSession(db_session.bind, expire_on_commit=False) as session:
                yield session

        @asynccontextmanager
        async def participant(self, name):
            async with AsyncSession(db_session.bind, expire_on_commit=False) as session:
                yield RaceParticipant(session, 1 if name == "writer" else 2)

        async def run(self, *participants):
            importlib.import_module("app.rag.indexer")
            raise RendezvousReached

    case = next(case for case in WRITE_CASES if case.name == "rag-index")
    with pytest.raises(RendezvousReached):
        await run_write_rotation_race(
            HostHarness(None), case, first="writer", outcome="commit", operation=operation
        )

    class ObserveHarness(HostHarness):
        async def run(self, *participants):
            tasks = []
            try:
                if first == "rotation":
                    tasks.append(asyncio.create_task(participants[1]()))
                    await self.checkpoint("holder").arrived.wait()
                writer = asyncio.create_task(participants[0]())
                tasks.append(writer)
                checkpoint = self.checkpoint("holder" if first == "writer" else "waiter")
                arrived = asyncio.create_task(checkpoint.arrived.wait())
                tasks.append(arrived)
                async with asyncio.timeout(self.watchdog_seconds):
                    await asyncio.wait([writer, arrived], return_when=asyncio.FIRST_COMPLETED)
                if writer.done():
                    await writer
                assert checkpoint.arrived.is_set(), "RAG's real lock missed this race's observer"
                # Only observer routing is tested here, never PostgreSQL contention.
                raise RendezvousReached
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    with pytest.raises(RendezvousReached):
        await run_write_rotation_race(
            ObserveHarness(None), case, first=first, outcome="commit", operation=operation
        )


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_rag_cells_require_rotation_cache_invalidation(db_session, outcome):
    seed = await seed_crypto_family(db_session)
    controls = await write_record(db_session, seed)
    await db_session.commit()
    case = next(case for case in WRITE_CASES if case.name == "rag-index")
    cells = await case.run(db_session, seed)
    assert len(cells) == 2  # Both mandatory ciphertext columns, one synthetic source.
    await db_session.commit()
    await assert_cells_current(db_session, seed.family_id, controls + cells)
    await db_session.commit()

    await rotate_family_dek(db_session, seed.family_id, PRINCIPAL)
    await getattr(db_session, outcome)()
    await assert_cells_current(
        db_session, seed.family_id, controls + cells, rag_chunks_dropped=outcome == "commit"
    )
    if outcome == "commit":
        # Absence is permitted only by the explicit post-rotation expectation.
        with pytest.raises(AssertionError, match="missing encrypted cell"):
            await assert_cells_current(db_session, seed.family_id, cells)
    else:
        # A rolled-back purge must not be mistaken for committed invalidation.
        with pytest.raises(AssertionError, match="RAG cache survived"):
            await assert_cells_current(db_session, seed.family_id, cells, rag_chunks_dropped=True)


@pytest.mark.parametrize("damage", ["missing", "null"])
async def test_rag_invalidation_never_excuses_damaged_source_cells(db_session, damage):
    from app.models.record import MedicalRecord

    seed = await seed_crypto_family(db_session)
    cells = await write_record(db_session, seed)
    await db_session.commit()
    if damage == "missing":
        await db_session.execute(delete(MedicalRecord).where(MedicalRecord.id == cells[0].row_id))
    else:
        await db_session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == cells[0].row_id)
            .values(body_ciphertext=None)
        )
    await db_session.commit()
    with pytest.raises(AssertionError, match="missing encrypted cell|NULL ciphertext"):
        await assert_cells_current(db_session, seed.family_id, cells, rag_chunks_dropped=True)


@pytest.mark.parametrize("operation", ["rotation", "rewrap"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_rotation_first_stages_holder_before_rendezvous_watchdog(
    db_session, operation, outcome
):
    class RendezvousReached(Exception):
        pass

    class StagingHarness(PgRaceHarness):
        @asynccontextmanager
        async def observer(self):
            async with AsyncSession(db_session.bind, expire_on_commit=False) as session:
                yield session

        @asynccontextmanager
        async def participant(self, name):
            async with AsyncSession(db_session.bind, expire_on_commit=False) as session:
                if name == "rotation":
                    self.rotation = session
                yield RaceParticipant(session, 1 if name == "writer" else 2)

        async def assert_blocked(self, waiter_pid, holder_pid):
            # Only the PostgreSQL observer seam is replaced. The actual witness,
            # checkpoint and transaction finish run below, with no writer/lock claim.
            assert (waiter_pid, holder_pid) == (1, 2)
            assert self.rotation.in_transaction()
            assert not self.checkpoint("holder").release.is_set()

        async def run(self, *participants):
            # Staging must have completed without ending the holder's transaction.
            # This real key mutation is the work the old five-second timer included.
            assert self.rotation.in_transaction()
            keys = list(await self.rotation.scalars(select(FamilyKey)))
            assert len(keys) == 1
            key = keys[0]
            if operation == "rotation":
                assert key.key_version == 2
            else:
                from app.security.kms import get_kms

                with pytest.raises(InvalidTag):  # The old KMS cannot unwrap the staged new wrap.
                    get_kms().unwrap(key.wrapped_dek, aad=f"family:{key.family_id}".encode())
            assert key.family_id in self.rotation.info["family_crypto_locks"]
            assert not self.checkpoint("holder").release.is_set()
            holder = asyncio.create_task(participants[1]())
            try:
                async with asyncio.timeout(self.watchdog_seconds):
                    await self.checkpoint("holder").arrived.wait()
                    assert not holder.done()
                    self.checkpoint("waiter").arrived.set()
                    await participants[2]()  # Actual witness observes before release.
                    await holder  # Actual commit/rollback and retired-lease assertion.
                    assert not self.rotation.in_transaction()
                    assert "family_crypto_locks" not in self.rotation.info
            finally:
                holder.cancel()
                await asyncio.gather(holder, return_exceptions=True)
            raise RendezvousReached

    # No PostgreSQL engine/admission or backend-pid query in this host staging check.
    harness = StagingHarness(None)
    case = next(case for case in WRITE_CASES if case.name == "food-bulk")
    with pytest.raises(RendezvousReached):
        await run_write_rotation_race(
            harness, case, first="rotation", outcome=outcome, operation=operation
        )
