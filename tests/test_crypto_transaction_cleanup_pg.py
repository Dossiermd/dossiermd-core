"""Real rollback/worker lifecycle receipts; these require disposable PostgreSQL."""

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from tests.crypto_write_cases import (
    PRINCIPAL,
    assert_cells_current,
    seed_crypto_family,
    write_record,
)
from tests.key_change_helpers import change_family_keys

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("failure", ["cancel", "failed_flush"])
async def test_failed_writer_releases_family_lock_and_leaves_no_partial_rows(pg_race, failure):
    async with pg_race.observer() as session:
        seed = await seed_crypto_family(session)
        controls = await write_record(session, seed)
        await session.commit()
    held = asyncio.Event()
    release = asyncio.Event()
    entered = asyncio.Event()
    leases = []
    cells = []
    async with (
        pg_race.participant("failed-writer") as holder,
        pg_race.participant("cleanup-waiter") as waiter,
    ):

        async def write_then_fail():
            try:
                cells.extend(await write_record(holder.session, seed))
                await holder.session.flush()
                async with open_family_cipher(
                    holder.session, seed.family_id, PRINCIPAL, reason="cleanup live lease"
                ) as cipher:
                    leases.append(cipher)
                    held.set()
                    await release.wait()
                    row = await holder.session.get(MedicalRecord, cells[0].row_id)
                    row.title_ciphertext = None
                    await holder.session.flush()  # Actual NOT NULL failure, after target DML.
            except BaseException:
                await holder.session.rollback()
                raise

        async def wait_for_lock():
            await held.wait()
            entered.set()
            async with open_family_cipher(
                waiter.session, seed.family_id, PRINCIPAL, reason="cleanup waiter"
            ):
                await waiter.session.commit()

        writer = asyncio.create_task(write_then_fail())
        waiting = asyncio.create_task(wait_for_lock())
        try:
            async with asyncio.timeout(pg_race.watchdog_seconds):
                await held.wait()
                await entered.wait()
                await pg_race.assert_blocked(waiter.pid, holder.pid)
                if failure == "cancel":
                    writer.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await writer
                else:
                    release.set()
                    with pytest.raises(IntegrityError):
                        await writer
                await waiting
        finally:
            release.set()
            for task in (writer, waiting):
                if not task.done():
                    task.cancel()
            await asyncio.gather(writer, waiting, return_exceptions=True)
        assert leases and not any(leases[0]._dek)
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            leases[0].encrypt_str("synthetic")
        async with pg_race.observer() as observer:
            await assert_cells_current(observer, seed.family_id, controls)
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(MedicalRecord)
                    .where(MedicalRecord.id.in_({cell.row_id for cell in cells}))
                )
                == 0
            )


WORKER = """
import asyncio, os, sys, uuid
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.models.record import RecordType
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.records import create_record

async def main():
    engine = create_async_engine(os.environ['DM_TEST_DATABASE_URL'])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            family_id, member_id = map(uuid.UUID, sys.argv[1:3])
            row = await create_record(
                session, family_id=family_id, member_id=member_id,
                record_type=RecordType.note, title='Synthetic restarted worker',
                body='Synthetic durable worker body',
                principal=Principal.worker('crypto-write-process'),
            )
            async with open_family_cipher(
                session, family_id, Principal.worker('crypto-write-process'),
                reason='worker generation receipt',
            ) as cipher:
                version = cipher.key_version
            pid = await session.scalar(text('SELECT pg_backend_pid()'))
            await session.commit()
            print(f'committed {row.id} {version} {pid}', flush=True)
            await asyncio.Event().wait()
    finally:
        await engine.dispose()

print('ready', flush=True)
if sys.stdin.readline() != 'write\\n':
    raise SystemExit('expected write command')
asyncio.run(main())
"""


async def test_committed_worker_terminate_rotate_restart_opens_current_lease(pg_race):
    async with pg_race.observer() as session:
        seed = await seed_crypto_family(session)
        await session.commit()
    rows = []
    for expected_version in (1, 2):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            WORKER,
            str(seed.family_id),
            str(seed.member_id),
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            assert await asyncio.wait_for(process.stdout.readline(), 60) == b"ready\n"
            if expected_version == 2:
                # The replacement process is alive before rotation, but its next
                # actual write must open a fresh generation rather than cache a DEK.
                async with pg_race.observer() as session:
                    await change_family_keys(session, seed.family_id, PRINCIPAL)
                    await session.commit()

            async def write(worker=process, version=expected_version):
                worker.stdin.write(b"write\n")
                await worker.stdin.drain()
                receipt = (await worker.stdout.readline()).decode().split()
                assert receipt[0] == "committed"
                rows.append(uuid.UUID(receipt[1]))
                assert int(receipt[2]) == version
                assert int(receipt[3]) > 0

            await pg_race.run(write)
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 60)
            except (TimeoutError, asyncio.CancelledError):
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
        assert process.returncode is not None
    async with pg_race.observer() as observer:
        stored = (
            await observer.scalars(select(MedicalRecord).where(MedicalRecord.id.in_(rows)))
        ).all()
        assert len(stored) == 2
        async with open_family_cipher(
            observer, seed.family_id, PRINCIPAL, reason="restart current-key proof", for_write=False
        ) as cipher:
            assert cipher.key_version == 2
            for row in stored:
                assert cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                ) == ("Synthetic restarted worker")
                assert cipher.decrypt_str(
                    row.body_ciphertext, context=row.aad_context("body_ciphertext")
                ) == ("Synthetic durable worker body")
