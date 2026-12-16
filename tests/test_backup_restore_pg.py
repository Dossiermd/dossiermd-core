"""PostgreSQL restore atomicity, with real blocking edges and fresh readback."""

import asyncio
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import delete, event, select

from app.backup.archive import (
    apply_validated_backup,
    create_backup,
    create_backup_archive,
    restore_backup_archive,
)
from app.backup.validation import BackupValidationError, normalize_backup
from app.models.document import Document, DocumentCollection, DocumentType, RecordDocumentLink
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.integration import Integration
from app.models.record import MedicalRecord
from app.security import recovery
from app.security.boundary import open_family_cipher
from tests.crypto_write_cases import PRINCIPAL, EncryptedCell, seed_crypto_family, write_record
from tests.restore_helpers import restore_in_scope

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


async def prepare_case(harness, version, *, remove_source=True):
    async with harness.observer() as session:
        seed = await seed_crypto_family(session)
        cells = await write_record(session, seed)
        doc = Document(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            filename="synthetic.txt",
            content_type="text/plain",
            size_bytes=18,
            document_type=DocumentType.other,
            content_ciphertext=b"",
        )
        integration = Integration(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            provider="oura",
            reading_count=17,
            credentials_ciphertext=b"",
        )
        async with open_family_cipher(
            session, seed.family_id, PRINCIPAL, reason="seed document"
        ) as cipher:
            doc.content_ciphertext = cipher.encrypt(
                b"synthetic document", context=doc.aad_context("content_ciphertext")
            )
            integration.credentials_ciphertext = cipher.encrypt_str(
                '{"access_token":"synthetic-original-grant"}',
                context=integration.aad_context("credentials_ciphertext"),
            )
        collection = DocumentCollection(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            name="Synthetic collection",
        )
        session.add_all([doc, collection, integration])
        await session.flush()
        session.add_all(
            [
                RecordDocumentLink(
                    family_id=seed.family_id, record_id=cells[0].row_id, document_id=doc.id
                ),
                RecordDocumentLink(
                    family_id=seed.family_id, record_id=cells[0].row_id, collection_id=collection.id
                ),
            ]
        )
        cells.append(
            EncryptedCell(
                Document,
                doc.id,
                "content_ciphertext",
                doc.aad_context("content_ciphertext"),
                b"synthetic document",
            )
        )
        await session.commit()
        if version == "v1":
            manifest = await create_backup(session, seed.family_id, PRINCIPAL)
            encoded, blobs = json.dumps(manifest).encode(), {}
            # The historical v1 writer carried only record title/body; concept
            # and details first travelled in v2. Pin the actual legacy contract.
            cells = [
                cell
                for cell in cells
                if cell.model is Document or cell.column in {"title_ciphertext", "body_ciphertext"}
            ]
        else:
            spool, _ = await create_backup_archive(session, seed.family_id, PRINCIPAL)
            encoded = spool.read()
            spool.close()
            with zipfile.ZipFile(io.BytesIO(encoded)) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                blobs = {
                    name: archive.read(name)
                    for name in archive.namelist()
                    if name != "manifest.json"
                }
        await session.commit()
        if remove_source:
            await session.execute(delete(FamilyKey).where(FamilyKey.family_id == seed.family_id))
            await session.execute(delete(Family).where(Family.id == seed.family_id))
            await session.commit()
    return seed, cells, normalize_backup(manifest, member_names=frozenset(blobs)), blobs, encoded


async def assert_recovered(harness, seed, cells, backup, *, preserve_link_ids=True, restored=True):
    async with harness.observer() as observer:
        keys = list(
            await observer.scalars(select(FamilyKey).where(FamilyKey.family_id == seed.family_id))
        )
        assert len(keys) == 1
        async with open_family_cipher(
            observer, seed.family_id, PRINCIPAL, reason="verify restored", for_write=False
        ) as cipher:
            for cell in cells:
                value = await observer.scalar(
                    select(getattr(cell.model, cell.column)).where(cell.model.id == cell.row_id)
                )
                assert value is not None
                assert cipher.decrypt(value, context=cell.context) == cell.expected_plaintext
            for table in backup.tables:
                if table.model is Integration:
                    for admitted in table.rows:
                        integration = await observer.get(Integration, admitted["id"])
                        assert integration is not None
                        assert integration.status == ("disabled" if restored else "active")
                        assert integration.reading_count == 17
                        bundle = json.loads(
                            cipher.decrypt_str(
                                integration.credentials_ciphertext,
                                context=integration.aad_context("credentials_ciphertext"),
                            )
                        )
                        assert bundle == (
                            {} if restored else {"access_token": "synthetic-original-grant"}
                        )
        for table in backup.tables:
            if table.model is RecordDocumentLink:
                for admitted in table.rows:
                    link = await observer.scalar(
                        select(RecordDocumentLink).where(
                            RecordDocumentLink.family_id == seed.family_id,
                            RecordDocumentLink.record_id == admitted["record_id"],
                            RecordDocumentLink.document_id == admitted.get("document_id"),
                            RecordDocumentLink.collection_id == admitted.get("collection_id"),
                        )
                    )
                    assert link is not None
                    if preserve_link_ids:
                        assert link.id == admitted["id"]
                    assert link.record_id == admitted["record_id"]
                    assert link.document_id == admitted.get("document_id")
                    assert link.collection_id == admitted.get("collection_id")


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_two_restores_serialize_atomically(pg_race, version, outcome):
    seed, cells, backup, blobs, _ = await prepare_case(pg_race, version)
    # All KDF work and holder traversal precede the unchanged rendezvous watchdog.
    with (
        await recovery.prepare_recovery_unwrap(
            seed.family_id, seed.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
        ) as first_key,
        await recovery.prepare_recovery_unwrap(
            seed.family_id, seed.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
        ) as second_key,
    ):
        async with (
            pg_race.participant("restore-holder") as holder,
            pg_race.participant("restore-waiter") as waiter,
        ):
            await restore_in_scope(
                apply_validated_backup,
                holder.session,
                backup,
                {n: io.BytesIO(b) for n, b in blobs.items()},
                first_key,
                PRINCIPAL,
            )
            release, waiting = asyncio.Event(), asyncio.Event()
            observed = []

            async def finish_holder():
                await release.wait()
                await getattr(holder.session, outcome)()

            async def restore_waiter():
                waiting.set()
                if outcome == "commit":
                    with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
                        await restore_in_scope(
                            apply_validated_backup,
                            waiter.session,
                            backup,
                            {n: io.BytesIO(b) for n, b in blobs.items()},
                            second_key,
                            PRINCIPAL,
                        )
                else:
                    await restore_in_scope(
                        apply_validated_backup,
                        waiter.session,
                        backup,
                        {n: io.BytesIO(b) for n, b in blobs.items()},
                        second_key,
                        PRINCIPAL,
                    )
                await waiter.session.commit()

            async def witness():
                await waiting.wait()
                await pg_race.assert_blocked(waiter.pid, holder.pid)
                async with pg_race.observer() as observer:
                    from sqlalchemy import text

                    observed.append(await observer.scalar(text("SELECT pg_backend_pid()")))
                release.set()

            await pg_race.run(finish_holder, restore_waiter, witness)
            assert len({holder.pid, waiter.pid, *observed}) == 3
    await assert_recovered(pg_race, seed, cells, backup, preserve_link_ids=version == "v2")


@pytest.mark.parametrize("version", ["v1", "v2"])
async def test_late_restore_failure_preserves_caller_and_no_partial_graph(
    pg_race, version, tmp_path, monkeypatch
):
    seed, _, backup, blobs, _ = await prepare_case(pg_race, version)
    marker = uuid.uuid4()
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))
    # The erasure ledger now lives in this blob store: pair it with the database.
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from tests.ledger_index_cases import reindex_shared_history

    await reindex_shared_history(async_sessionmaker(pg_race.engine, expire_on_commit=False))
    before_blobs = set(tmp_path.rglob("*"))
    with await recovery.prepare_recovery_unwrap(
        seed.family_id, seed.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
    ) as prepared:
        async with pg_race.participant("late-restore") as participant:
            session = participant.session
            session.add(Family(id=marker, name="Unrelated caller work"))
            await session.flush()
            flushed = []

            def fail(sync_session, _ctx, _instances):
                if any(isinstance(row, Document) for row in sync_session.new):
                    assert (
                        sync_session.scalar(
                            select(MedicalRecord.id).where(
                                MedicalRecord.family_id == seed.family_id
                            )
                        )
                        is not None
                    )
                    flushed.append(True)
                    raise RuntimeError("synthetic late failure")

            event.listen(session.sync_session, "before_flush", fail)
            try:
                with pytest.raises(RuntimeError, match="synthetic late failure"):
                    await restore_in_scope(
                        apply_validated_backup,
                        session,
                        backup,
                        {n: io.BytesIO(b) for n, b in blobs.items()},
                        prepared,
                        PRINCIPAL,
                    )
            finally:
                event.remove(session.sync_session, "before_flush", fail)
            assert flushed == [True]
            assert session.is_active and seed.family_id in session.info["family_crypto_locks"]
            await session.commit()
    async with pg_race.observer() as observer:
        assert await observer.get(Family, marker) is not None
        assert await observer.get(Family, seed.family_id) is None
        assert (
            await observer.scalar(select(FamilyKey.id).where(FamilyKey.family_id == seed.family_id))
            is None
        )
        for table in backup.tables:
            ids = [row["id"] for row in table.rows]
            assert (
                list(await observer.scalars(select(table.model.id).where(table.model.id.in_(ids))))
                == []
            )
    assert set(tmp_path.rglob("*")) == before_blobs


@pytest.mark.parametrize("version", ["v1", "v2"])
async def test_existing_family_restore_refuses_before_reconstruction(pg_race, version, monkeypatch):
    seed, cells, backup, _, encoded = await prepare_case(pg_race, version, remove_source=False)
    from unittest.mock import Mock

    unwrap = Mock(side_effect=AssertionError("existing-family unwrap"))
    monkeypatch.setattr(recovery, "unwrap_dek_prepared", unwrap)
    async with pg_race.participant("existing-family") as participant:
        with pytest.raises(BackupValidationError, match="^restore_unavailable$"):
            await restore_in_scope(
                restore_backup_archive, participant.session, encoded, seed.phrase, PRINCIPAL
            )
        await participant.session.commit()
    unwrap.assert_not_called()
    await assert_recovered(
        pg_race, seed, cells, backup, preserve_link_ids=version == "v2", restored=False
    )


async def run_parked_restore_kdf(harness, monkeypatch, operation, change):
    """The public restore wrapper performs its real KDF without family/target locks."""
    import datetime

    from app.models.erasure import ErasureRequest
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure import restore as restore_gate
    from app.services.erasure.guard import ErasedFamilyError
    from tests.crypto_kdf_cases import observations
    from tests.test_lifecycle_crypto_preparation_pg import KdfCheckpoint, _parked

    # This case proves the KDF holds no locks, not the 1 s admission bound (tests/
    # test_restore_replay.py pins that at 0.05 s). Late in a hosted shard the event loop
    # stalled ~3 s during the control connect ("restore gate connect refused (TimeoutError,
    # 4.32s)"), so the bound answered busy before the case started.
    monkeypatch.setattr(restore_gate, "RESTORE_GATE_ADMISSION_SECONDS", 30.0)
    seed, cells, backup, _, encoded = await prepare_case(harness, operation[-2:])
    observed = observations.get()
    checkpoint = KdfCheckpoint(monkeypatch, "recovery")
    async with harness.participant("restore-kdf") as participant:

        async def restore():
            result = await restore_in_scope(
                restore_backup_archive, participant.session, encoded, seed.phrase, PRINCIPAL
            )
            await participant.session.commit()
            return result

        task = checkpoint.start(restore())
        async with _parked(task, checkpoint):
            async with harness.observer() as probe:
                available = await acquire_family_crypto_lock(probe, seed.family_id)
                assert available
                observed.crypto_probes.append(available)
                # A new-family restore has no existing target row to lock. Prove
                # NOWAIT can inspect both absent family and key while KDF is parked.
                for model, column in ((Family, Family.id), (FamilyKey, FamilyKey.family_id)):
                    absent = (
                        await probe.scalar(
                            select(model.id)
                            .where(column == seed.family_id)
                            .with_for_update(nowait=True)
                        )
                        is None
                    )
                    assert absent
                    observed.target_probes.append(absent)
                await probe.rollback()
            async with harness.observer() as competitor:
                await acquire_family_crypto_lock(competitor, seed.family_id, blocking=True)
                if change == "destination_created":
                    competitor.add(Family(id=seed.family_id, name="Concurrent destination"))
                elif change == "erasure_accepted":
                    now = datetime.datetime.now(datetime.UTC)
                    competitor.add(
                        ErasureRequest(
                            scope="family",
                            target_family_id=seed.family_id,
                            requested_via="operator",
                            accepted_at=now,
                            next_attempt_at=now,
                        )
                    )
                await competitor.commit()
            checkpoint.release.set()
            if change == "unchanged":
                assert await task == seed.family_id
            else:
                with pytest.raises(
                    ErasedFamilyError if change == "erasure_accepted" else BackupValidationError
                ):
                    await task
                await participant.session.rollback()
    checkpoint.assert_closed()
    if change == "unchanged":
        await assert_recovered(
            harness, seed, cells, backup, preserve_link_ids=operation.endswith("v2")
        )
        observed.readable_cells += len(cells)
    else:
        async with harness.observer() as observer:
            assert (
                await observer.scalar(
                    select(FamilyKey.id).where(FamilyKey.family_id == seed.family_id)
                )
                is None
            )
            assert (
                await observer.scalar(
                    select(MedicalRecord.id).where(MedicalRecord.family_id == seed.family_id)
                )
                is None
            )
        observed.expected_key_removals.append(True)
    observed.authority_outcomes.append((change != "unchanged", change == "unchanged"))


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_staged_restore_serializes_with_dek_rotation(pg_race, version, outcome):
    from app.security.rotation import rotate_family_dek

    seed, cells, backup, blobs, _ = await prepare_case(pg_race, version)
    with (
        await recovery.prepare_recovery_unwrap(
            seed.family_id, seed.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
        ) as restored_key,
        await recovery.prepare_recovery_wrap(seed.family_id) as rotation_key,
    ):
        async with (
            pg_race.participant("restore-holder") as holder,
            pg_race.participant("rotation-waiter") as waiter,
        ):
            await restore_in_scope(
                apply_validated_backup,
                holder.session,
                backup,
                {n: io.BytesIO(b) for n, b in blobs.items()},
                restored_key,
                PRINCIPAL,
            )
            release, waiting = asyncio.Event(), asyncio.Event()
            observed = []

            async def finish_restore():
                await release.wait()
                await getattr(holder.session, outcome)()

            async def rotate():
                waiting.set()
                if outcome == "commit":
                    await rotate_family_dek(
                        waiter.session, seed.family_id, PRINCIPAL, prepared=rotation_key
                    )
                else:
                    with pytest.raises(LookupError):
                        await rotate_family_dek(
                            waiter.session, seed.family_id, PRINCIPAL, prepared=rotation_key
                        )
                await waiter.session.commit()

            async def witness():
                await waiting.wait()
                await pg_race.assert_blocked(waiter.pid, holder.pid)
                async with pg_race.observer() as observer:
                    from sqlalchemy import text

                    observed.append(await observer.scalar(text("SELECT pg_backend_pid()")))
                release.set()

            await pg_race.run(finish_restore, rotate, witness)
            assert len({holder.pid, waiter.pid, *observed}) == 3
    if outcome == "commit":
        await assert_recovered(pg_race, seed, cells, backup, preserve_link_ids=version == "v2")
        async with pg_race.observer() as observer:
            key = await observer.scalar(
                select(FamilyKey).where(FamilyKey.family_id == seed.family_id)
            )
            assert key.key_version == 2
    else:
        async with pg_race.observer() as observer:
            assert await observer.get(Family, seed.family_id) is None
            assert (
                await observer.scalar(
                    select(FamilyKey.id).where(FamilyKey.family_id == seed.family_id)
                )
                is None
            )


pytestmark = [
    *([pytestmark] if not isinstance(pytestmark, list) else pytestmark),
    pytest.mark.usefixtures("host_restore_runner"),
]
