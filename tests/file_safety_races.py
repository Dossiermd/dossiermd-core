"""Real PG participants for photo copy, replacement and scanner revision fencing."""

import asyncio
import json
import os
import zipfile
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID

import pytest_asyncio
from sqlalchemy import delete, select, text
from sqlalchemy.orm import undefer
from starlette.requests import Request

from app.api.members import _lock_member_for_photo, get_member_photo
from app.config import get_settings
from app.export.portable import build_portable_archive
from app.models.blob_delete import BlobDelete
from app.models.document import ScanStatus
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.user import User
from app.services import file_snapshot, photo
from app.services.blobstore import FsBlobStore
from app.services.file_scan import (
    ScanVerdict,
    apply_scan_verdict,
    read_scan_snapshot,
)
from app.tasks import InlineDispatcher, commit_and_run_followups
from tests.file_safety_helpers import (
    ARCHIVE_CREATED_AT,
    CORPUS,
    PHOTO_A_VERSION,
    PHOTO_B_VERSION,
    fixed_file_environment,
)
from tests.test_meal_crypto_preparation import seed_upload


@dataclass
class RaceResult:
    status: int
    data: bytes
    content_type: str | None
    etag: str | None
    archive_row: dict | None
    pids: set[int]
    current: bytes
    current_status: ScanStatus


def assert_coherent_result(result):
    assert len(result.pids) >= 3
    if result.status == 200:
        assert result.data == (CORPUS / "control.png").read_bytes()
        assert result.content_type == "image/png"
    elif result.status == 304:
        assert result.data == b""
        assert result.etag == f'"{PHOTO_A_VERSION.timestamp()}"'
    else:
        assert result.status in (409, 410)
        assert result.data == b""
    assert result.current == (CORPUS / "control.jpg").read_bytes()
    assert result.current_status == ScanStatus.pending
    if result.archive_row is not None:
        row = result.archive_row
        approved = result.status == 200
        raw = (CORPUS / ("control.png" if approved else "control.jpg")).read_bytes()
        expected = (
            f"photos/{row['id']}.png" if approved else None,
            "image/png" if approved else "image/jpeg",
            "clean" if approved else "pending",
            len(raw),
            (PHOTO_A_VERSION if approved else PHOTO_B_VERSION).isoformat(),
            "image" if approved else "unsupported",
            1,
        )
        assert (
            tuple(
                row[key]
                for key in (
                    "photo_path",
                    "photo_content_type",
                    "photo_scan_status",
                    "photo_size_bytes",
                    "photo_updated_at",
                    "preview_kind",
                    "file_policy_version",
                )
            )
            == expected
        )


@pytest_asyncio.fixture
async def file_race(pg_race, monkeypatch, tmp_path):
    from app.services.blob_codec import decompress_blob
    from app.services.inbound_mail import storage
    from tests.device_transport import open_family_cipher

    class Runner:
        async def run(
            self,
            *,
            backend,
            first,
            consumer,
            conditional=False,
            stale_identity=False,
            restart=False,
        ):
            store = FsBlobStore(str(tmp_path / "photo-race"))
            if backend == "fs":
                monkeypatch.setattr(photo, "get_blob_store", lambda: store)
                monkeypatch.setattr(storage, "get_blob_store", lambda: store)
                # Reads open the store the row names, not the configured default.
                for module in (photo, file_snapshot, storage):
                    monkeypatch.setattr(module, "blob_store_for", lambda backend: store)
            monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-scanner")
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
                member.photo_scan_status = (
                    ScanStatus.pending if first == "scan" else ScanStatus.clean
                )
                member.updated_at = PHOTO_A_VERSION
                await commit_and_run_followups(session)
                old_ref = member.photo_storage_ref
            checkpoint = pg_race.checkpoint("copied")
            checkpoint.start.set()
            replaced = asyncio.Event()
            reader_started = asyncio.Event()
            pids = {}
            real_capture = file_snapshot.capture_servable_file

            async def reader():
                from fastapi import HTTPException

                async with pg_race.participant("reader") as participant:
                    session = participant.session
                    pids["reader"] = participant.pid
                    if stale_identity:
                        from app.models.family import FamilyMember

                        await session.get(FamilyMember, seed.member_id)
                    reader_started.set()
                    if first != "read":
                        await replaced.wait()
                    # Pause after the real locked select and before ciphertext copying.
                    real_scalar = session.scalar

                    async def scalar(statement, *args, **kwargs):
                        value = await real_scalar(statement, *args, **kwargs)
                        if (
                            first == "read"
                            and getattr(statement, "_for_update_arg", None) is not None
                        ):
                            await checkpoint.pause()
                        return value

                    monkeypatch.setattr(session, "scalar", scalar)
                    if consumer == "archive":
                        # The real producer owns a fresh read session. Pause its capture
                        # while the outer crypto fence still protects the staged old bytes.
                        async def capture(reading, **kwargs):
                            if first == "read" and kwargs["kind"] == "member_photo":
                                pids["reader"] = await reading.scalar(
                                    text("SELECT pg_backend_pid()")
                                )
                                original_scalar = reading.scalar

                                async def paused_scalar(statement, *args, **kw):
                                    value = await original_scalar(statement, *args, **kw)
                                    if getattr(statement, "_for_update_arg", None) is not None:
                                        await checkpoint.pause()
                                    return value

                                monkeypatch.setattr(reading, "scalar", paused_scalar)
                            return await real_capture(reading, **kwargs)

                        monkeypatch.setattr(file_snapshot, "capture_servable_file", capture)
                        try:
                            spool, _ = await build_portable_archive(
                                session, seed.family_id, current.principal, now=ARCHIVE_CREATED_AT
                            )
                        except HTTPException as exc:
                            assert exc.status_code == 409
                            return 409, b"", None, None, None
                        with zipfile.ZipFile(spool) as archive:
                            row = next(
                                m
                                for m in json.loads(archive.read("data/members.json"))
                                if m["id"] == str(seed.member_id)
                            )
                            data = archive.read(row["photo_path"]) if row["photo_path"] else b""
                        spool.close()
                        return (200 if data else 409, data, row["photo_content_type"], None, row)
                    headers = (
                        [(b"if-none-match", f'"{PHOTO_A_VERSION.timestamp()}"'.encode())]
                        if conditional
                        else []
                    )
                    try:
                        response = await get_member_photo(
                            Request({"type": "http", "headers": headers}),
                            seed.family_id,
                            seed.member_id,
                            current,
                            session,
                        )
                    except HTTPException as exc:
                        await session.rollback()
                        return exc.status_code, b"", None, None, None
                    return (
                        response.status_code,
                        response.body,
                        response.headers.get("content-type"),
                        response.headers.get("etag"),
                        None,
                    )

            async def replace():
                await reader_started.wait()
                if first == "read":
                    await checkpoint.arrived.wait()
                async with pg_race.participant("writer") as participant:
                    pids["writer"] = participant.pid
                    async with pg_race.observer() as observation:
                        pids["observer"] = await observation.scalar(text("SELECT pg_backend_pid()"))
                    if first == "read":
                        # Observer drives release after proving the actual advisory wait.
                        async def release():
                            await pg_race.assert_blocked(participant.pid, pids["reader"])
                            if old_ref:
                                assert store._resolve(old_ref).exists()
                            checkpoint.release.set()

                        release_task = asyncio.create_task(release())
                    try:
                        member = await _lock_member_for_photo(
                            participant.session, seed.family_id, seed.member_id
                        )
                        await photo.set_member_photo(
                            participant.session,
                            member,
                            content_type="image/jpeg",
                            data=(CORPUS / "control.jpg").read_bytes(),
                            principal=current.principal,
                        )
                        member.updated_at = PHOTO_B_VERSION
                        await commit_and_run_followups(participant.session)
                        if first == "read":
                            await release_task
                    finally:
                        if first == "read":
                            if not release_task.done():
                                release_task.cancel()
                            await asyncio.gather(release_task, return_exceptions=True)
                    if old_ref:
                        assert await participant.session.scalar(
                            select(BlobDelete.id).where(BlobDelete.ref == old_ref)
                        )
                    replaced.set()

            try:
                scan = None
                if first == "scan":
                    async with pg_race.observer() as scanning:
                        scan = await read_scan_snapshot(scanning, "member_photo", seed.member_id)
                result, _ = await pg_race.run(reader, replace)
                if scan is not None:
                    async with pg_race.observer() as scanning:
                        assert (
                            await apply_scan_verdict(
                                scanning, scan, ScanVerdict("clean"), dispatcher=InlineDispatcher()
                            )
                            == "gone"
                        )
                async with pg_race.observer() as observer:
                    from app.models.family import FamilyMember

                    member = await observer.scalar(
                        select(FamilyMember)
                        .where(FamilyMember.id == seed.member_id)
                        .options(undefer(FamilyMember.photo_ciphertext))
                    )
                    blob = await photo.load_photo_ciphertext(observer, member)
                    async with open_family_cipher(
                        observer,
                        seed.family_id,
                        current.principal,
                        reason="read member photo",
                        for_write=False,
                    ) as cipher:
                        plain = decompress_blob(
                            cipher.decrypt(blob, context=member.photo_aad("photo_ciphertext"))
                        )
                    status = member.photo_scan_status
                if restart:
                    async with pg_race.observer() as restarted:
                        latest = await read_scan_snapshot(restarted, "member_photo", seed.member_id)
                        assert decompress_blob(latest.compressed) == plain
                        assert (
                            await apply_scan_verdict(
                                restarted,
                                latest,
                                ScanVerdict("clean"),
                                dispatcher=InlineDispatcher(),
                            )
                            == "clean"
                        )
                    async with pg_race.observer() as committed:
                        snapshot = await file_snapshot.capture_servable_file(
                            committed,
                            family_id=seed.family_id,
                            file_id=seed.member_id,
                            kind="member_photo",
                        )
                        served = await file_snapshot.decrypt_file_snapshot(
                            committed, snapshot, current.principal
                        )
                        assert snapshot.scan_status is ScanStatus.clean
                        assert snapshot.content_type == "image/jpeg"
                        assert served.data == plain
                return RaceResult(*result, set(pids.values()), plain, status)
            finally:
                checkpoint.release.set()
                async with pg_race.observer() as cleanup:
                    await cleanup.execute(delete(Family).where(Family.id == seed.family_id))
                    # family_keys has no FK to families, and this runner reuses fixed ids.
                    await cleanup.execute(
                        delete(FamilyKey).where(FamilyKey.family_id == seed.family_id)
                    )
                    await cleanup.execute(delete(User).where(User.id == current.user.id))
                    await cleanup.commit()

    from tests import crypto_write_cases, test_meal_crypto_preparation

    # Fixed within the test, distinct between tests: the PG lane's database is shared and its
    # audit rows outlive a test, so a sequence restarting at one value collides with its
    # predecessor's leftovers.
    base = int.from_bytes(os.urandom(12), "big") << 32
    with fixed_file_environment(monkeypatch, base=base) as ids:

        def fixed_id():
            return UUID(int=next(ids))

        monkeypatch.setattr(crypto_write_cases, "uuid4", fixed_id)
        monkeypatch.setattr(test_meal_crypto_preparation, "uuid", SimpleNamespace(uuid4=fixed_id))
        yield Runner()
