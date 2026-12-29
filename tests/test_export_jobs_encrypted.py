# ruff: noqa: F811 — pytest discovers explicitly imported fixtures.
"""A finished export, and an uploaded archive waiting to be imported, are stored
as ciphertext under the family's own key and decrypted only on download or import."""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import tracemalloc
import uuid
import zipfile
from unittest.mock import AsyncMock

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import undefer

import app.db as db
from app.models.export_job import ExportJob
from app.security.principal import Principal
from app.services import blob_mutation, export_jobs
from app.services.blobstore import BlobNotFound, FsBlobStore
from tests.device_transport import _family_devices
from tests.key_change_helpers import change_family_keys
from tests.recent_auth_cases import clock, egress_actor, proof_headers, receipt_store  # noqa: F401
from tests.test_export_jobs import _allow_archive_import, _auth, _ctx, _seed_record

TEST = Principal.worker("test")


def _use_fs(monkeypatch, root) -> FsBlobStore:
    store = FsBlobStore(str(root))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    return store


async def _prepare(client, token, family_id, kind="archive") -> uuid.UUID:
    response = await client.post(
        f"/families/{family_id}/exports",
        json={"kind": kind},
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "ready", response.text
    return uuid.UUID(response.json()["id"])


async def _download(client, token, family_id, job_id):
    return await client.get(
        f"/families/{family_id}/exports/{job_id}/download",
        headers=await proof_headers(client, _auth(token), family_id),
    )


async def _stored(job_id) -> tuple[ExportJob, bytes]:
    """The job row and the bytes exactly as they sit in the database or the file store."""
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id, options=[undefer(ExportJob.artifact_bytes)])
        with await export_jobs.load_artifact(job) as stored:
            return job, stored.read()


async def _decrypt(job: ExportJob, stored: bytes) -> bytes:
    with await export_jobs.open_artifact(job, io.BytesIO(stored)) as opened:
        return opened.read()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_a_finished_export_is_stored_as_ciphertext(
    client, monkeypatch, tmp_path, backend, kind
):
    if backend == "fs":
        _use_fs(monkeypatch, tmp_path)
    token, family_id, self_id = await _ctx(client, f"sealed-{backend}-{kind}@example.com")
    await _seed_record(client, token, family_id, self_id, "Asthma")
    job_id = await _prepare(client, token, family_id, kind)

    downloaded = await _download(client, token, family_id, job_id)
    assert downloaded.status_code == 200, downloaded.text
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
        assert "manifest.json" in archive.namelist()

    job, stored = await _stored(job_id)
    assert (job.artifact_ref is not None) == (backend == "fs")
    assert job.byte_size == len(downloaded.content)
    if kind == "backup":
        # A backup is stored as built: every field in it is still sealed with the family's key.
        with zipfile.ZipFile(io.BytesIO(stored)) as archive:
            assert not any(b"Asthma" in archive.read(name) for name in archive.namelist())
        assert stored == downloaded.content
        return
    assert stored != downloaded.content
    assert not stored.startswith(b"PK")
    assert b"manifest.json" not in stored
    assert await _decrypt(job, stored) == downloaded.content


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_an_import_source_waits_as_ciphertext(client, monkeypatch, tmp_path, backend):
    if backend == "fs":
        _use_fs(monkeypatch, tmp_path)
    _, family_id, _ = await _ctx(client, f"sealed-source-{backend}@example.com")
    source = b"PK\x03\x04 a synthetic uploaded archive"
    async with db.SessionLocal() as session:
        job = await export_jobs.create_export_job(
            session,
            family_id=uuid.UUID(family_id),
            requested_by=None,
            kind="import",
            source=io.BytesIO(source),
        )
        await session.commit()
        job_id = job.id

    job, stored = await _stored(job_id)
    assert stored != source and not stored.startswith(b"PK") and b"synthetic" not in stored
    assert await _decrypt(job, stored) == source
    assert await _decrypt(job, stored) == source


@pytest.mark.asyncio
async def test_a_sealed_artifact_does_not_open_under_another_job(client):
    token, family_id, _ = await _ctx(client, "sealed-aad@example.com")
    first, stored = await _stored(await _prepare(client, token, family_id))
    second, _ = await _stored(await _prepare(client, token, family_id))
    with pytest.raises(InvalidTag):
        await _decrypt(second, stored)
    assert await _decrypt(first, stored)


@pytest.mark.asyncio
async def test_a_stored_export_that_no_longer_opens_is_refused_not_served(client):
    token, family_id, _ = await _ctx(client, "sealed-tamper@example.com")
    job_id = await _prepare(client, token, family_id)
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id, options=[undefer(ExportJob.artifact_bytes)])
        job.artifact_bytes = job.artifact_bytes[:-1] + bytes([job.artifact_bytes[-1] ^ 1])
        await session.commit()
    refused = await _download(client, token, family_id, job_id)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "export is unavailable"
    assert "no-store" in refused.headers["cache-control"]


@pytest.mark.asyncio
async def test_a_stored_export_whose_file_is_missing_is_refused(client, monkeypatch, tmp_path):
    store = _use_fs(monkeypatch, tmp_path)
    token, family_id, _ = await _ctx(client, "sealed-missing@example.com")
    job_id = await _prepare(client, token, family_id)
    await store.delete((await _stored(job_id))[0].artifact_ref)
    refused = await _download(client, token, family_id, job_id)
    assert (refused.status_code, refused.json()["detail"]) == (409, "export is unavailable")


@pytest.mark.asyncio
async def test_erasing_a_family_leaves_its_waiting_export_unreadable(client, monkeypatch, tmp_path):
    from app.services.erasure.cut import cut_family

    store = _use_fs(monkeypatch, tmp_path)
    token, family_id, self_id = await _ctx(client, "sealed-erase@example.com")
    await _seed_record(client, token, family_id, self_id, "Asthma")
    job_id = await _prepare(client, token, family_id)
    job, _ = await _stored(job_id)
    ref = job.artifact_ref
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    async with db.SessionLocal() as session:
        # The cut only: the worker's sweep, which deletes the file, has not run yet.
        await cut_family(
            session, job.family_id, requested_by=user_id, via="owner", actor_id=str(user_id)
        )
        await session.commit()

    left = await store.get(ref)
    assert left and not left.startswith(b"PK") and b"manifest.json" not in left
    assert not zipfile.is_zipfile(io.BytesIO(left))
    monkeypatch.delitem(_family_devices, job.family_id)  # only the family's devices hold its key
    with pytest.raises(HTTPException) as refused:
        await _decrypt(job, left)
    assert refused.value.detail["code"] == "vault_locked"


async def _rotate(family_id, purge=True):
    from app.security import rotation

    async with db.SessionLocal() as session:
        await change_family_keys(session, family_id, TEST)
        await session.commit()
        if purge:  # what a key change does right after its commit
            await rotation.purge_rotation_blobs(session)


async def _waiting_import(family_id, status="pending") -> uuid.UUID:
    async with db.SessionLocal() as session:
        job = await export_jobs.create_export_job(
            session,
            family_id=family_id,
            requested_by=None,
            kind="import",
            source=io.BytesIO(b"PK\x03\x04 waiting"),
        )
        job.status = status
        await session.commit()
        return job.id


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_rotating_the_family_key_retires_stored_exports(
    client, monkeypatch, tmp_path, backend
):
    store = _use_fs(monkeypatch, tmp_path) if backend == "fs" else None
    token, family_id, _ = await _ctx(client, f"sealed-rotate-{backend}@example.com")
    ready_id = await _prepare(client, token, family_id)
    ready, _ = await _stored(ready_id)
    waiting_id = await _waiting_import(ready.family_id)
    waiting, _ = await _stored(waiting_id)

    await _rotate(ready.family_id, purge=False)

    # Not downloadable from the commit on, on either backend.
    refused = await _download(client, token, family_id, ready_id)
    assert (refused.status_code, refused.json()["detail"]) == (409, "export is expired")
    job, _ = await _stored(waiting_id)
    assert (job.status, job.error) == ("failed", export_jobs.SOURCE_GONE_ERROR)
    if store is None:
        for job_id in (ready_id, waiting_id):
            assert (await _stored(job_id))[1] == b""
        assert (await _stored(ready_id))[0].status == "expired"
        return
    # A file keeps its ref until it is really deleted, so a failed delete strands nothing:
    # the command's post-commit purge deletes it, and the pruner's cron retries after that.
    assert (await _stored(ready_id))[0].artifact_ref == ready.artifact_ref
    from app.security import rotation

    async with db.SessionLocal() as session:
        await rotation.purge_rotation_blobs(session)
    for job_id, ref in ((ready_id, ready.artifact_ref), (waiting_id, waiting.artifact_ref)):
        job, stored = await _stored(job_id)
        assert (job.artifact_ref, stored) == (None, b"")
        with pytest.raises(BlobNotFound):
            await store.get(ref)
    assert (await _stored(ready_id))[0].status == "expired"


def _now():
    import datetime

    return datetime.datetime.now(datetime.UTC)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_an_import_already_running_when_the_key_rotates_fails_with_fixed_copy(
    client, monkeypatch, tmp_path, backend
):
    """Rotation leaves a running import to its worker. A worker that had not read the source
    yet finds it gone (db) or sealed under the old key (file store): one fixed message, the
    source removed, never exception text and never a second state written under it."""
    store = _use_fs(monkeypatch, tmp_path) if backend == "fs" else None
    _, family_id, _ = await _ctx(client, f"rotate-running-{backend}@example.com")
    await _allow_archive_import(family_id)
    async with db.SessionLocal() as session:
        from app.models.family import Membership

        owner = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == uuid.UUID(family_id))
        )
    job_id = await _waiting_import(uuid.UUID(family_id), status="running")
    async with db.SessionLocal() as session:
        (await session.get(ExportJob, job_id)).requested_by = owner
        await session.commit()
    before, _ = await _stored(job_id)

    if store is not None:
        from app.security import rotation

        monkeypatch.setattr(rotation, "blob_store_for", lambda backend: store)
    await _rotate(uuid.UUID(family_id))
    async with db.SessionLocal() as session:
        row = await session.get(ExportJob, job_id)
        assert (row.status, row.artifact_ref) == ("running", before.artifact_ref)
    if store is not None:
        # The old-key file went with the rotation; it does not wait for the worker.
        with pytest.raises(BlobNotFound):
            await store.get(before.artifact_ref)
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id, resume=True)

    job, stored = await _stored(job_id)
    assert (job.status, job.error) == ("failed", export_jobs.SOURCE_GONE_ERROR)
    assert (job.artifact_ref, stored) == (None, b"")
    if store is not None:
        with pytest.raises(BlobNotFound):
            await store.get(before.artifact_ref)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_a_failed_import_does_not_keep_its_uploaded_source(
    client, monkeypatch, tmp_path, backend
):
    store = _use_fs(monkeypatch, tmp_path) if backend == "fs" else None
    token, family_id, _ = await _ctx(client, f"failed-source-{backend}@example.com")
    await _allow_archive_import(family_id)
    refs = []
    seal = export_jobs.store_artifact

    async def sealing(session, job, *args, **kwargs):
        await seal(session, job, *args, **kwargs)
        refs.append(job.artifact_ref)

    monkeypatch.setattr(export_jobs, "store_artifact", sealing)
    response = await client.post(
        f"/families/{family_id}/exports/import",
        files={"file": ("archive.zip", _unusable_archive(), "application/zip")},
        headers=_auth(token),
    )
    assert response.status_code == 202 and response.json()["status"] == "failed", response.text
    job, stored = await _stored(uuid.UUID(response.json()["id"]))
    assert (job.artifact_ref, stored) == (None, b"")
    if store is not None:
        with pytest.raises(BlobNotFound):
            await store.get(refs[0])


@pytest.mark.asyncio
async def test_the_pruner_removes_a_failed_import_source_that_has_no_expiry(client):
    """Before sources were deleted on failure, a failed import kept its readable upload with
    no expiry, so no prune ever reached it."""
    _, family_id, _ = await _ctx(client, "legacy-failed@example.com")
    async with db.SessionLocal() as session:
        failed = ExportJob(
            family_id=uuid.UUID(family_id),
            kind="import",
            status="failed",
            storage_backend="db",
            artifact_bytes=b"PK\x03\x04 readable upload",
        )
        pending = ExportJob(
            family_id=uuid.UUID(family_id),
            kind="import",
            status="pending",
            storage_backend="db",
            artifact_bytes=b"PK\x03\x04 still waiting",
        )
        session.add_all([failed, pending])
        await session.commit()
        failed_id, pending_id = failed.id, pending.id
    async with db.SessionLocal() as session:
        assert await export_jobs.prune_expired_exports(session, now=_now()) == 1
    job, stored = await _stored(failed_id)
    assert (job.status, stored) == ("failed", b"")
    assert (await _stored(pending_id))[1] == b"PK\x03\x04 still waiting"


@pytest.mark.asyncio
async def test_an_upload_too_large_to_seal_is_refused_before_anything_is_stored(
    client, monkeypatch, tmp_path
):
    _use_fs(monkeypatch, tmp_path)
    token, family_id, _ = await _ctx(client, "too-large@example.com")
    await _allow_archive_import(family_id)
    monkeypatch.setattr(export_jobs, "MAX_ARTIFACT_BYTES", 16)
    response = await client.post(
        f"/families/{family_id}/exports/import",
        files={"file": ("archive.zip", _unusable_archive(), "application/zip")},
        headers=_auth(token),
    )
    assert response.status_code == 413, response.text
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(ExportJob))).first() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ready", "build_fails", "store_fails", "import_fails"])
async def test_a_job_leaves_no_temporary_file_behind(client, monkeypatch, tmp_path, outcome):
    """Every temporary file a job opens is closed when the job ends, pass or fail. They are
    anonymous files (no name on disk), so closing one is what removes it."""
    from app.export import portable

    token, family_id, self_id = await _ctx(client, f"tmp-{outcome}@example.com")
    await _seed_record(client, token, family_id, self_id, "Asthma")
    if outcome == "import_fails":
        await _allow_archive_import(family_id)
        # A real archive, so the importer gets as far as spooling its files.
        real_archive = (
            await _download(client, token, family_id, await _prepare(client, token, family_id))
        ).content

        async def failing_apply(*args, **kwargs):
            raise RuntimeError("synthetic import failure")

        monkeypatch.setattr(export_jobs, "apply_portable_import", failing_apply)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    opened = []
    spooled = tempfile.SpooledTemporaryFile
    for name in ("SpooledTemporaryFile", "TemporaryFile"):
        real = getattr(tempfile, name)

        def tracking(*args, _real=real, **kwargs):
            handle = _real(*args, **kwargs)
            if isinstance(handle, spooled):
                handle.rollover()  # onto the disk, as a large archive would be
            opened.append(handle)
            return handle

        monkeypatch.setattr(tempfile, name, tracking)

    async def failing_store(*args, **kwargs):
        raise OSError("synthetic storage failure")

    def failing_viewer(*args, **kwargs):
        raise RuntimeError("synthetic build failure")

    if outcome == "build_fails":
        monkeypatch.setattr(portable, "iter_viewer_payload", failing_viewer)
    if outcome == "store_fails":
        monkeypatch.setattr(export_jobs, "store_artifact", failing_store)

    if outcome == "import_fails":
        response = await client.post(
            f"/families/{family_id}/exports/import",
            files={"file": ("archive.zip", real_archive, "application/zip")},
            headers=_auth(token),
        )
    else:
        response = await client.post(
            f"/families/{family_id}/exports",
            json={"kind": "archive"},
            headers=await proof_headers(client, _auth(token), family_id),
        )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == ("ready" if outcome == "ready" else "failed")
    # More than the request's own upload spool: the job's spools are observed too.
    assert len(opened) > 1, "the job opened no temporary file: the test observes nothing"
    assert [handle for handle in opened if not handle.closed] == []
    assert os.listdir(scratch) == []


def _unusable_archive() -> bytes:
    """A real ZIP with files to spool, whose manifest the importer refuses."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", '{"format": "not-an-archive"}')
        archive.writestr("documents/a.bin", os.urandom(4096))
    return buffer.getvalue()


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_export_download_admission(pg_client, monkeypatch):
    """The reviewed row's evidence: the real script on real Redis, through the real route."""
    from redis.asyncio import Redis

    import app.api.data as data_api
    from app.deps import get_redis
    from app.main import app

    token, family_id, _ = await _ctx(pg_client, f"dl-adm-{uuid.uuid4().hex}@example.com")
    job_id = await _prepare(pg_client, token, family_id, "backup")
    key = f"rl:export-download:family:{family_id}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            assert (await _download(pg_client, token, family_id, job_id)).status_code == 200
            assert await redis.hget(key, "count") == b"1"
            await redis.hset(key, "count", 120)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("bytes opened after admission refused")

            monkeypatch.setattr(data_api, "_ready_artifact_response", forbidden)
            refused = await _download(pg_client, token, family_id, job_id)
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.asyncio
async def test_a_failed_prune_after_rotation_does_not_raise(monkeypatch):
    """Review finding: the prune runs after the rotation committed, before the CLI prints the new
    recovery phrase. A failure there must not raise (the nightly prune retries)."""
    from app.security import rotation

    async def broken(*_args, **_kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(export_jobs, "prune_expired_exports", broken)
    async with db.SessionLocal() as session:
        assert await rotation.purge_rotation_blobs(session) == 0


# The merge with zero-standing-key custody: a tno_v3 family's archive or import source
# is sealed to its vault public key, never under a key the server would need to hold; its
# encrypted backup is stored as built (ciphertext and Tier-0 the database already holds), and
# each opens through open_artifact.
async def _tno_artifact(fid, uid, kind: str, data: bytes, store) -> ExportJob:
    async with db.SessionLocal() as session:
        job = ExportJob(family_id=fid, requested_by=uid, kind=kind, status="running")
        session.add(job)
        await session.flush()
        await export_jobs.store_artifact(session, job, io.BytesIO(data))
        await session.commit()
        return job


def _tno_bundle(fid, dk_std, dk_priv, vault_kp, vault_priv_kp):
    from app.security.vault_grant import VaultKeyBundle

    return VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
        priv_vault_seed=bytearray(vault_kp.seed),
        priv_vault_private_seed=bytearray(vault_priv_kp.seed),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("kind", ["archive", "import"])
async def test_a_tno_family_artifact_is_sealed_to_its_vault_key_and_opens(
    client, monkeypatch, tmp_path, backend, kind
):
    from app.security.grant_context import with_vault_bundle
    from tests.test_tno_grants_and_lazy_batches import _seed_tno_family

    store = _use_fs(monkeypatch, tmp_path) if backend == "fs" else None
    uid, fid, _mid, _tv, dk_std, dk_priv, vault_kp, vault_priv_kp = await _seed_tno_family(
        email=f"tno-artifact-{kind}-{backend}@example.com"
    )
    data = b"PK\x03\x04 a tno archive"
    job = await _tno_artifact(fid, uid, kind, data, store)
    job, stored = await _stored(job.id)
    assert data not in stored and not stored.startswith(b"PK")
    if backend == "fs":
        assert job.artifact_ref.endswith(".zip.enc")
    with with_vault_bundle(_tno_bundle(fid, dk_std, dk_priv, vault_kp, vault_priv_kp)):
        assert await _decrypt(job, stored) == data


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_a_tno_family_backup_is_stored_as_built_and_opens_without_a_key(
    client, monkeypatch, tmp_path, backend
):
    from tests.test_tno_grants_and_lazy_batches import _seed_tno_family

    store = _use_fs(monkeypatch, tmp_path) if backend == "fs" else None
    uid, fid, *_ = await _seed_tno_family(email=f"tno-backup-{backend}@example.com")
    data = b"PK\x03\x04 an encrypted backup"
    job = await _tno_artifact(fid, uid, "backup", data, store)
    job, stored = await _stored(job.id)
    assert stored == data
    if backend == "fs":
        assert job.artifact_ref.endswith(".zip") and not job.artifact_ref.endswith(".zip.enc")
    assert await _decrypt(job, stored) == data  # no vault bundle in reach


@pytest.mark.asyncio
@pytest.mark.parametrize(("backend", "refused"), [("db", True), ("fs", False)])
async def test_an_upload_over_the_database_limit_is_refused_only_on_the_database_store(
    client, monkeypatch, tmp_path, backend, refused
):
    """``pg_dump`` writes these bytes in hexadecimal, and the whole row must stay under 1 GiB as
    text (tried on PostgreSQL 16: 511 MiB dumps and restores, 512 MiB fails the dump), so the
    database store takes less than the others."""
    token, family_id, _ = await _ctx(client, f"db-limit-{backend}@example.com")
    await _allow_archive_import(family_id)
    if backend == "fs":
        _use_fs(monkeypatch, tmp_path)
    assert export_jobs.MAX_DB_ARTIFACT_BYTES == 2**29 - 2**20
    assert export_jobs.max_artifact_bytes() == (2**29 - 2**20 if refused else 2**31 - 1)
    monkeypatch.setattr(export_jobs, "MAX_DB_ARTIFACT_BYTES", 16)
    response = await client.post(
        f"/families/{family_id}/exports/import",
        files={"file": ("archive.zip", _unusable_archive(), "application/zip")},
        headers=_auth(token),
    )
    assert response.status_code == (413 if refused else 202), response.text
    async with db.SessionLocal() as session:
        stored = (await session.scalars(select(ExportJob))).first()
        assert (stored is None) is refused


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_a_large_artifact_is_stored_and_served_in_pieces(client, monkeypatch, tmp_path, kind):
    """200 MB through the file store and back, a few MiB of it in memory at a time."""
    from app.api import data
    from app.security.grant_context import with_vault_bundle
    from tests.test_tno_grants_and_lazy_batches import _seed_tno_family

    _use_fs(monkeypatch, tmp_path)
    uid, fid, _mid, _tv, dk_std, dk_priv, vault_kp, vault_priv_kp = await _seed_tno_family(
        email=f"large-artifact-{kind}@example.com"
    )
    size = 200 * 10**6
    expected, served = hashlib.sha256(), hashlib.sha256()
    monkeypatch.setattr(data, "require_archive_release", AsyncMock())
    with (tmp_path / "built").open("w+b") as built:
        for _ in range(size // 10**6):
            piece = os.urandom(10**6)
            expected.update(piece)
            built.write(piece)
        del piece
        tracemalloc.start()
        try:
            async with db.SessionLocal() as session:
                job = ExportJob(family_id=fid, requested_by=uid, kind=kind, status="ready")
                session.add(job)
                await session.flush()
                await export_jobs.store_artifact(session, job, built)
                job.viewer_context = {**(job.viewer_context or {}), "_file_policy_version": 1}
                await session.commit()
                with with_vault_bundle(_tno_bundle(fid, dk_std, dk_priv, vault_kp, vault_priv_kp)):
                    answer = await data._ready_artifact_response(session, job, None)
                async for chunk in answer.body_iterator:
                    served.update(chunk)
                await answer.background()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert answer.headers["content-length"] == str(size)
    assert served.digest() == expected.digest()
    assert peak < 16 * 2**20


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["altered", "cut_short", "missing"])
async def test_a_damaged_artifact_is_refused_before_any_byte(client, monkeypatch, tmp_path, damage):
    store = _use_fs(monkeypatch, tmp_path)
    token, family_id, _ = await _ctx(client, f"damaged-{damage}@example.com")
    job_id = await _prepare(client, token, family_id)
    job, _ = await _stored(job_id)
    path = store._resolve(job.artifact_ref)
    raw = path.read_bytes()
    if damage == "missing":
        path.unlink()
    else:
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]) if damage == "altered" else raw[:-100])
    refused = await _download(client, token, family_id, job_id)
    assert (refused.status_code, refused.json()["detail"]) == (409, "export is unavailable")


@pytest.mark.asyncio
async def test_storing_again_uses_a_new_key(client, monkeypatch):
    from tests.test_tno_grants_and_lazy_batches import _seed_tno_family

    uid, fid, *_ = await _seed_tno_family(email="artifact-again@example.com")
    async with db.SessionLocal() as session:
        job = ExportJob(family_id=fid, requested_by=uid, kind="archive", status="running")
        session.add(job)
        await session.flush()
        keys = []
        seal = export_jobs.seal_stream

        def sealing(key, *args, **kwargs):
            keys.append(bytes(key))
            return seal(key, *args, **kwargs)

        monkeypatch.setattr(export_jobs, "seal_stream", sealing)
        for _ in range(2):
            await export_jobs.store_artifact(session, job, io.BytesIO(b"PK same archive"))
    assert len(set(keys)) == 2
