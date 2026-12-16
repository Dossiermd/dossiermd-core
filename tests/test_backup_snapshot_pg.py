"""Snapshot/key coherence; holder staged before the observed-edge watchdog."""

import base64
import json
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.backup.archive import create_backup_archive
from app.models.family_key import FamilyKey
from app.security import recovery
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.security.locks import acquire_family_crypto_lock
from app.security.rotation import rotate_family_dek
from tests.crypto_write_cases import PRINCIPAL
from tests.test_backup_restore_pg import prepare_case

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("snapshot_before_commit", [True, False])
async def test_backup_refreshes_cached_key_and_rows_in_one_snapshot(
    pg_race, snapshot_before_commit
):
    import asyncio

    seed, cells, _, _, _ = await prepare_case(pg_race, "v2", remove_source=False)
    with await recovery.prepare_recovery_wrap(seed.family_id) as prepared:
        async with AsyncSession(pg_race.engine, expire_on_commit=False) as cached:
            old_key = await cached.scalar(
                select(FamilyKey).where(FamilyKey.family_id == seed.family_id)
            )
            # Strong references retain the stale pre-snapshot identity-map entries.
            old_rows = [await cached.get(cell.model, cell.row_id) for cell in cells]
            await cached.commit()
            async with (
                pg_race.participant("staged-rotation") as holder,
                pg_race.participant("lock-waiter") as waiter,
            ):
                new_phrase = await rotate_family_dek(
                    holder.session, seed.family_id, PRINCIPAL, prepared=prepared
                )
                assert old_key.key_version == 1 and old_rows
                spool = None
                if snapshot_before_commit:
                    spool, _ = await create_backup_archive(cached, seed.family_id, PRINCIPAL)
                    await cached.commit()
                release = asyncio.Event()

                async def finish_holder():
                    await release.wait()
                    await holder.session.commit()

                async def wait_for_key():
                    await acquire_family_crypto_lock(waiter.session, seed.family_id, blocking=True)
                    await waiter.session.commit()

                async def witness():
                    await pg_race.assert_blocked(waiter.pid, holder.pid)
                    release.set()

                # Actual rotation is already staged; release requires a real PG edge.
                await pg_race.run(finish_holder, wait_for_key, witness)
                if not snapshot_before_commit:
                    spool, _ = await create_backup_archive(cached, seed.family_id, PRINCIPAL)
                    await cached.commit()
            try:
                with zipfile.ZipFile(spool) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    key = manifest["key"]
                    dek = recovery.unwrap_dek(
                        base64.b64decode(key["recovery_wrapped_dek"]),
                        seed.phrase if snapshot_before_commit else new_phrase,
                        base64.b64decode(key["recovery_salt"]),
                        seed.family_id,
                    )
                    cipher = FamilyCipher(str(seed.family_id), bytearray(dek))
                    try:
                        for cell in cells:
                            if cell.model.__tablename__ == "documents":
                                value = archive.read(f"documents/{cell.row_id}.bin")
                            else:
                                row = next(
                                    row
                                    for row in manifest["tables"][cell.model.__tablename__]
                                    if row["id"] == str(cell.row_id)
                                )
                                value = base64.b64decode(row[cell.column])
                            assert (
                                cipher.decrypt(value, context=cell.context)
                                == cell.expected_plaintext
                            )
                    finally:
                        cipher.close()
            finally:
                if spool is not None:
                    spool.close()


@pytest.mark.parametrize("snapshot_before_commit", [True, False])
async def test_backup_snapshot_has_exactly_one_copy_across_compaction(
    pg_race, snapshot_before_commit
):
    import asyncio
    import datetime

    from app.services.measurement_codec import unpack_samples
    from app.services.measurement_compaction import (
        CompactionStats,
        _candidate_groups,
        _compact_group,
        _cutoffs,
    )
    from tests.crypto_measurement_cases import prepare_raw

    seed, _, _, _, _ = await prepare_case(pg_race, "v2", remove_source=False)
    async with pg_race.observer() as source:
        await prepare_raw(source, seed)
        await source.commit()
    now = datetime.datetime(2026, 5, 15, 12, tzinfo=datetime.UTC)
    async with AsyncSession(pg_race.engine, expire_on_commit=False) as cached:
        key = await cached.scalar(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
        await cached.commit()
        async with (
            pg_race.participant("staged-compaction") as holder,
            pg_race.participant("compaction-lock-waiter") as waiter,
        ):
            watermark, settle = _cutoffs(now)
            groups = await _candidate_groups(holder.session, seed.family_id, watermark, settle, 10)
            assert len(groups) == 1
            stats = CompactionStats()
            assert await _compact_group(
                holder.session,
                family_id=seed.family_id,
                group=groups[0],
                watermark=watermark,
                settle=settle,
                stats=stats,
            )
            assert stats.rows_packed == 24
            spool = None
            if snapshot_before_commit:
                spool, _ = await create_backup_archive(cached, seed.family_id, PRINCIPAL)
                await cached.commit()
            release = asyncio.Event()

            async def finish_holder():
                await release.wait()
                await holder.session.commit()

            async def wait_for_key():
                await acquire_family_crypto_lock(waiter.session, seed.family_id, blocking=True)
                await waiter.session.commit()

            async def witness():
                await pg_race.assert_blocked(waiter.pid, holder.pid)
                release.set()

            await pg_race.run(finish_holder, wait_for_key, witness)
            if not snapshot_before_commit:
                spool, _ = await create_backup_archive(cached, seed.family_id, PRINCIPAL)
                await cached.commit()
        try:
            with zipfile.ZipFile(spool) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            envelope = manifest["key"]
            dek = recovery.unwrap_dek(
                base64.b64decode(envelope["recovery_wrapped_dek"]),
                seed.phrase,
                base64.b64decode(envelope["recovery_salt"]),
                seed.family_id,
            )
            cipher = FamilyCipher(str(seed.family_id), bytearray(dek))
            try:
                tables = manifest["tables"]
                packed = sum(
                    len(
                        unpack_samples(
                            cipher.decrypt(
                                base64.b64decode(row["payload_ciphertext"]),
                                context=field_aad(
                                    "measurement_chunk", row["id"], "payload_ciphertext"
                                ),
                            )
                        )
                    )
                    for row in tables["measurement_chunks"]
                )
                assert (len(tables["measurements"]), packed) == (
                    (24, 0) if snapshot_before_commit else (0, 24)
                )
                assert key is not None
            finally:
                cipher.close()
        finally:
            if spool is not None:
                spool.close()
