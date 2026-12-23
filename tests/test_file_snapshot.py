"""Coherent stored versions and transactional retirement of immutable photo refs."""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name

from dataclasses import FrozenInstanceError
from uuid import UUID

import pytest
from sqlalchemy import update

import app.db as db
from app.models.document import ScanStatus
from app.models.family import FamilyMember
from app.security.principal import Principal
from app.services import blob_mutation, photo
from app.services.blob_mutation import run_due_blob_deletes
from app.services.blobstore import FsBlobStore
from app.tasks import commit_and_run_followups
from tests.file_safety_helpers import (  # noqa: F401
    CORPUS,
    PHOTO_A_VERSION,
    PHOTO_B_VERSION,
    file_world,
)

pytestmark = pytest.mark.security_foundation


async def seed_photo(world):
    response = await world.client.put(
        f"/families/{world.family}/members/{world.member}/photo",
        files={"file": ("photo.png", (CORPUS / "control.png").read_bytes(), "image/png")},
        headers={"Authorization": f"Bearer {world.token}"},
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == UUID(world.member))
            .values(photo_scan_status=ScanStatus.clean, updated_at=PHOTO_A_VERSION)
        )
        await session.commit()


@pytest.mark.parametrize("ending", ["commit", "rollback", "failed_commit", "close"])
async def test_replacement_retires_old_ref_only_after_commit(
    file_world, monkeypatch, tmp_path, ending
):
    store = FsBlobStore(str(tmp_path / "blobs"))
    monkeypatch.setattr(photo, "get_blob_store", lambda: store)
    monkeypatch.setattr(photo, "blob_store_for", lambda backend: store)
    from app.services.inbound_mail import storage

    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(file_world.member))
        old_ref = member.photo_storage_ref
        old_bytes = await store.get(old_ref)
        await photo.set_member_photo(
            session,
            member,
            content_type="image/jpeg",
            data=(CORPUS / "control.jpg").read_bytes(),
            principal=Principal.worker("fixture"),
        )
        new_ref = member.photo_storage_ref
        assert old_ref != new_ref
        assert await store.get(old_ref) == old_bytes
        if ending == "commit":
            await commit_and_run_followups(session)
            await run_due_blob_deletes()
            assert not store._resolve(old_ref).exists()
        else:
            if ending == "failed_commit":

                async def fail():
                    raise RuntimeError("synthetic commit failure")

                with monkeypatch.context() as patch:
                    patch.setattr(session, "commit", fail)
                    with pytest.raises(RuntimeError, match="synthetic commit failure"):
                        await commit_and_run_followups(session)
            if ending == "close":
                await session.close()
            else:
                await session.rollback()
            await run_due_blob_deletes()
            assert await store.get(old_ref) == old_bytes


async def test_failed_replacement_upload_never_queues_the_live_ref(
    file_world, monkeypatch, tmp_path
):
    from app.services.inbound_mail import storage

    store = FsBlobStore(str(tmp_path / "failed-put"))
    monkeypatch.setattr(photo, "get_blob_store", lambda: store)
    monkeypatch.setattr(photo, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(file_world.member))
        old_ref = member.photo_storage_ref
        original = await store.get(old_ref)

        async def failed_put(ref, data):
            raise OSError("synthetic storage failure")

        monkeypatch.setattr(store, "put", failed_put)
        with pytest.raises(OSError, match="synthetic storage failure"):
            await photo.set_member_photo(
                session,
                member,
                content_type="image/jpeg",
                data=(CORPUS / "control.jpg").read_bytes(),
                principal=Principal.worker("fixture"),
            )
        await commit_and_run_followups(session)
        await run_due_blob_deletes()
        assert await store.get(old_ref) == original


@pytest.mark.parametrize("state", [ScanStatus.clean, ScanStatus.pending, ScanStatus.blocked, None])
async def test_snapshot_refreshes_stale_metadata_and_survives_expiration(file_world, state):
    from app.services.file_snapshot import (
        UnavailableFileSnapshot,
        capture_servable_file,
        decrypt_file_snapshot,
    )

    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(file_world.member))
        # A Core update leaves this identity map deliberately stale.
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == member.id)
            .values(photo_scan_status=state, updated_at=PHOTO_B_VERSION)
            .execution_options(synchronize_session=False)
        )
        kwargs = dict(family_id=UUID(file_world.family), file_id=member.id, kind="member_photo")
        if state != ScanStatus.clean:
            with pytest.raises(UnavailableFileSnapshot) as denied:
                await capture_servable_file(session, **kwargs)
            metadata = denied.value.metadata
            assert metadata.scan_status == state
            assert metadata.updated_at.replace(tzinfo=PHOTO_B_VERSION.tzinfo) == PHOTO_B_VERSION
            assert not hasattr(metadata, "ciphertext")
            return
        snapshot = await capture_servable_file(session, **kwargs)
        session.expire_all()
        served = await decrypt_file_snapshot(session, snapshot, Principal.worker("fixture"))
        assert served.data == (CORPUS / "control.png").read_bytes()
        assert served.safety.content_type == "image/png"
        assert served.etag == f'"{PHOTO_B_VERSION.timestamp()}"'
        assert served.metadata == snapshot
        with pytest.raises(FrozenInstanceError):
            snapshot.content_type = "image/svg+xml"


async def test_snapshot_foreign_family_and_unflushed_state_refuse(file_world):
    from fastapi import HTTPException

    from app.services.file_snapshot import capture_servable_file

    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as denied:
            await capture_servable_file(
                session,
                family_id=UUID(int=99),
                file_id=UUID(file_world.member),
                kind="member_photo",
            )
        assert denied.value.status_code == 404
        member = await session.get(FamilyMember, UUID(file_world.member))
        member.photo_content_type = "image/jpeg"
        with pytest.raises(RuntimeError, match="flush"):
            await capture_servable_file(
                session, family_id=UUID(file_world.family), file_id=member.id, kind="member_photo"
            )


@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("extra", [0, 1])
async def test_unknown_photo_size_keeps_ciphertext_and_plaintext_bounds(
    file_world, monkeypatch, backend, compressed, extra
):
    from app.services import file_snapshot
    from app.services.blob_codec import compress_blob
    from tests.device_transport import open_family_cipher

    store = FsBlobStore(str(file_world.tmp_path / "bounded-photos"))
    if backend == "fs":
        monkeypatch.setattr(photo, "get_blob_store", lambda: store)
        monkeypatch.setattr(photo, "blob_store_for", lambda backend: store)
        monkeypatch.setattr(file_snapshot, "blob_store_for", lambda backend: store)
    await seed_photo(file_world)
    raw = (CORPUS / "control.png").read_bytes()
    raw += b"x" * (photo.MAX_PHOTO_BYTES + extra - len(raw))
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(file_world.member))
        async with open_family_cipher(
            session, member.family_id, Principal.worker("fixture"), reason="set member photo"
        ) as cipher:
            blob = cipher.encrypt(
                compress_blob(raw) if compressed else raw,
                context=member.photo_aad("photo_ciphertext"),
            )
        if backend == "fs":
            await store.put(member.photo_storage_ref, blob)
        else:
            member.photo_ciphertext = blob
        member.photo_size_bytes = 0
        await session.commit()
    async with db.SessionLocal() as session:

        async def read():
            snapshot = await file_snapshot.capture_servable_file(
                session,
                family_id=UUID(file_world.family),
                file_id=UUID(file_world.member),
                kind="member_photo",
            )
            return await file_snapshot.decrypt_file_snapshot(
                session, snapshot, Principal.worker("fixture")
            )

        if extra:
            with pytest.raises(file_snapshot.UnavailableFileSnapshot) as refusal:
                await read()
            assert refusal.value.status_code == 404
        else:
            assert (await read()).data == raw


from tests.file_safety_races import assert_coherent_result, file_race  # noqa: E402, F401


@pytest.mark.pg_race
@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("first", ["read", "replace", "scan"])
@pytest.mark.parametrize("consumer", ["live", "archive"])
async def test_photo_snapshot_race(file_race, backend, first, consumer):
    result = await file_race.run(
        backend=backend, first=first, consumer=consumer, conditional=True, stale_identity=True
    )
    assert_coherent_result(result)


@pytest.mark.pg_race
async def test_photo_replacement_survives_worker_restart(file_race):
    result = await file_race.run(backend="fs", first="scan", consumer="live", restart=True)
    assert_coherent_result(result)


@pytest.mark.pg_race
async def test_snapshot_row_lock_releases_before_outer_family_fence(
    pg_race, monkeypatch, file_race
):
    import asyncio

    from sqlalchemy import delete, text

    from app.api.members import _lock_member_for_photo
    from app.models.family import Family
    from app.models.user import User
    from app.security.locks import acquire_family_crypto_lock
    from app.services.file_snapshot import capture_servable_file
    from tests.test_meal_crypto_preparation import seed_upload

    async with pg_race.observer() as session:
        seed, current = await seed_upload(session)
        member = await _lock_member_for_photo(session, seed.family_id, seed.member_id)
        await photo.set_member_photo(
            session,
            member,
            content_type="image/png",
            data=(CORPUS / "control.png").read_bytes(),
            principal=current.principal,
        )
        member.photo_scan_status = ScanStatus.clean
        member.updated_at = PHOTO_A_VERSION
        await commit_and_run_followups(session)
        # Pin the version after every follow-up write: the commit's own bookkeeping bumps it.
        await session.execute(
            text("UPDATE family_members SET updated_at = :v WHERE id = :i"),
            {"v": PHOTO_A_VERSION, "i": seed.member_id},
        )
        await session.commit()
    locked = pg_race.checkpoint("locked-before-copy")
    locked.start.set()
    copied, updated = asyncio.Event(), asyncio.Event()
    pids = {}
    try:

        async def reader():
            async with pg_race.participant("reader") as p:
                pids["reader"] = p.pid
                real_scalar = p.session.scalar

                async def scalar(stmt, *args, **kwargs):
                    result = await real_scalar(stmt, *args, **kwargs)
                    if getattr(stmt, "_for_update_arg", None) is not None:
                        await locked.pause()
                    return result

                monkeypatch.setattr(p.session, "scalar", scalar)
                snapshot = await capture_servable_file(
                    p.session, family_id=seed.family_id, file_id=seed.member_id, kind="member_photo"
                )
                copied.set()
                await updated.wait()
                assert snapshot.content_type == "image/png"
                assert snapshot.updated_at == PHOTO_A_VERSION
                # Reader still owns its family fence, but the row-only updater finished.
                async with pg_race.observer() as probe:
                    pids["observer"] = await probe.scalar(text("SELECT pg_backend_pid()"))
                    assert not await acquire_family_crypto_lock(probe, seed.family_id)

        async def row_only_updater():
            await locked.arrived.wait()
            async with pg_race.participant("row-only") as p:
                pids["updater"] = p.pid

                async def release_after_wait():
                    await pg_race.assert_blocked(p.pid, pids["reader"])
                    locked.release.set()

                task = asyncio.create_task(release_after_wait())
                try:
                    await p.session.execute(
                        update(FamilyMember)
                        .where(FamilyMember.id == seed.member_id)
                        .values(photo_content_type="image/jpeg")
                    )
                    await p.session.commit()
                    await copied.wait()
                    updated.set()
                    await task
                finally:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        await pg_race.run(reader, row_only_updater)
        assert len(set(pids.values())) == 3
    finally:
        locked.release.set()
        async with pg_race.observer() as cleanup:
            await cleanup.execute(delete(Family).where(Family.id == seed.family_id))
            await cleanup.execute(delete(User).where(User.id == current.user.id))
            await cleanup.commit()


async def test_missing_external_blob_has_captured_omission_metadata(
    file_world, monkeypatch, tmp_path
):
    from app.services import file_snapshot

    store = FsBlobStore(str(tmp_path / "missing"))
    monkeypatch.setattr(photo, "get_blob_store", lambda: store)
    monkeypatch.setattr(photo, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(file_snapshot, "blob_store_for", lambda backend: store)
    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(file_world.member))
        await store.delete(member.photo_storage_ref)
        with pytest.raises(file_snapshot.UnavailableFileSnapshot) as refusal:
            await file_snapshot.capture_servable_file(
                session, family_id=member.family_id, file_id=member.id, kind="member_photo"
            )
        assert refusal.value.status_code == 404
        assert refusal.value.metadata.scan_status == ScanStatus.clean
        assert refusal.value.metadata.content_type == "image/png"


@pytest.mark.parametrize("allowed", [False, True])
async def test_archive_snapshots_do_not_retain_all_ciphertext_in_identity_map(file_world, allowed):
    from sqlalchemy import inspect, select

    from app.models.document import Document
    from app.services.file_snapshot import UnavailableFileSnapshot, capture_servable_file

    for name in ("first.txt", "second.txt"):
        await file_world.store("direct", name, "text/plain", b"Synthetic original")
    async with db.SessionLocal() as session:
        if not allowed:
            await session.execute(update(Document).values(scan_status=ScanStatus.pending))
        rows = list(await session.scalars(select(Document)))
        assert len(rows) == 2
        for row in rows:
            if allowed:
                snapshot = await capture_servable_file(
                    session, family_id=row.family_id, file_id=row.id, kind="document"
                )
                assert snapshot.ciphertext
            else:
                with pytest.raises(UnavailableFileSnapshot):
                    await capture_servable_file(
                        session, family_id=row.family_id, file_id=row.id, kind="document"
                    )
            assert all("content_ciphertext" in inspect(held).unloaded for held in rows)


@pytest.mark.parametrize(
    "field,value",
    [
        ("photo_size_bytes", 1),
        ("photo_scan_status", "pending"),
        ("photo_content_type", "image/jpeg"),
        ("photo_updated_at", PHOTO_B_VERSION.isoformat()),
    ],
)
def test_race_assertion_rejects_mixed_archive_metadata(field, value):
    from types import SimpleNamespace

    raw = (CORPUS / "control.png").read_bytes()
    row = dict(
        id=str(UUID(int=25)),
        photo_path=f"photos/{UUID(int=25)}.png",
        photo_content_type="image/png",
        photo_scan_status="clean",
        photo_size_bytes=len(raw),
        photo_updated_at=PHOTO_A_VERSION.isoformat(),
        file_policy_version=1,
        preview_kind="image",
    )
    row[field] = value
    result = SimpleNamespace(
        status=200,
        data=raw,
        content_type="image/png",
        etag=None,
        archive_row=row,
        pids={1, 2, 3},
        current=(CORPUS / "control.jpg").read_bytes(),
        current_status=ScanStatus.pending,
    )
    with pytest.raises(AssertionError):
        assert_coherent_result(result)
