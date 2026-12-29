# ruff: noqa: F811 — pytest discovers explicitly imported fixtures.
"""Async export/backup/import jobs. In tests the InlineDispatcher runs the job synchronously,
so a POST returns a job that's already `ready` and immediately downloadable — exercising the whole
worker flow (build → store artifact → status) without a worker."""

from __future__ import annotations

import datetime
import io
import json
import re
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import undefer

import app.db as db
from app.config import get_settings
from app.models.archive_import import ArchiveImportRecord
from app.models.export_job import ExportJob
from app.models.family import Family, FamilyMember
from app.models.feature_flag import FeatureFlag
from app.models.record import MedicalRecord
from app.models.user import User
from app.security.kms import KMSBusy
from app.security.worker_ticket import WorkerTicketError
from app.services import export_jobs
from app.services.archive_import import (
    ArchiveTooLarge,
    InvalidPeriodArchive,
    UnsupportedArchive,
    compute_archive_fingerprint,
)
from app.services.blobstore import BlobNotFound, FsBlobStore, S3BlobStore
from tests.account_acceptance import valid_acceptance
from tests.archive_helpers import archive_manifest
from tests.recent_auth_cases import clock, egress_actor, proof_headers, receipt_store  # noqa: F401
from tests.test_scaling_blobstore import _FakeS3Client


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _seed_record(client, token, unit_id, self_id, title):
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": title,
            "occurred_on": "2026-01-01",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _allow_archive_import(family_id):
    async with db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "archive_import"))
        if flag is None:
            flag = FeatureFlag(key="archive_import")
            session.add(flag)
        flag.default_enabled = False
        flag.rules = {"allow": {"families": [str(family_id)]}}
        await session.commit()


@pytest.mark.asyncio
async def test_async_archive_export_ready_and_downloadable(client):
    token, unit_id, self_id = await _ctx(client, "exp@example.com")
    await _seed_record(client, token, unit_id, self_id, "Asthma")

    r = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "archive"
    # Inline dispatcher already finished it.
    assert job["status"] == "ready", job
    assert job["byte_size"] > 0

    # It shows up in the list.
    listed = (await client.get(f"/families/{unit_id}/exports", headers=_auth(token))).json()
    assert any(j["id"] == job["id"] for j in listed)

    # And downloads as a real ZIP.
    dl = await client.get(
        f"/families/{unit_id}/exports/{job['id']}/download",
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(dl.content)) as z:
        assert "manifest.json" in z.namelist()


@pytest.mark.asyncio
async def test_async_backup_export_ready(client):
    token, unit_id, self_id = await _ctx(client, "bkp@example.com")
    r = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_async_import_roundtrip(client):
    # Export from one unit, import into a second — the async path both ways.
    t1, u1, s1 = await _ctx(client, "src@example.com")
    await _seed_record(client, t1, u1, s1, "Migraine")
    exp = await client.post(
        f"/families/{u1}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(t1), u1),
    )
    job = exp.json()
    dl = await client.get(
        f"/families/{u1}/exports/{job['id']}/download",
        headers=await proof_headers(client, _auth(t1), u1),
    )
    archive_bytes = dl.content

    t2, u2, _ = await _ctx(client, "dst@example.com")
    await _allow_archive_import(u2)
    imp = await client.post(
        f"/families/{u2}/exports/import",
        files={"file": ("archive.zip", archive_bytes, "application/zip")},
        headers=_auth(t2),
    )
    assert imp.status_code == 202, imp.text
    ijob = imp.json()
    assert ijob["kind"] == "import"
    assert ijob["status"] == "ready", ijob
    # `result` stays the flat counts map the mobile clients decode as Map<String,Int>.
    assert (ijob["result"] or {}).get("records", 0) >= 1
    # What the import created rides alongside it, for the "which of these is you?" step.
    assert ijob["created_member_ids"] == [ijob["suggested_self_member_id"]]
    members2 = (await client.get(f"/families/{u2}/members", headers=_auth(t2))).json()
    suggested = next(m for m in members2 if m["id"] == ijob["suggested_self_member_id"])
    assert suggested["user_id"] is None  # imported as a managed person; claiming is explicit


@pytest.mark.asyncio
async def test_delete_export_job(client):
    token, unit_id, _ = await _ctx(client, "del@example.com")
    r = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "backup"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    job_id = r.json()["id"]
    d = await client.delete(f"/families/{unit_id}/exports/{job_id}", headers=_auth(token))
    assert d.status_code == 204, d.text
    gone = await client.get(f"/families/{unit_id}/exports/{job_id}/download", headers=_auth(token))
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_ready_archive_readme_gives_operator_guidance_with_http_import_off(
    client, egress_actor, receipt_store, monkeypatch
):
    from app.config import get_settings
    from tests.recent_auth_cases import mint_receipt

    actor = egress_actor
    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    await _seed_record(client, actor.token, actor.family_id, actor.self_id, "Fictional note")
    headers = await mint_receipt(client, actor)
    prepared = await client.post(
        f"/families/{actor.family_id}/exports", headers=headers, json={"kind": "archive"}
    )
    assert prepared.status_code == 202
    assert prepared.json()["status"] == "ready"
    response = await client.get(
        f"/families/{actor.family_id}/exports/{prepared.json()['id']}/download", headers=headers
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        readme = archive.read("README.md").decode()
        assert "Settings → Your data → Import archive" not in readme
        assert "This archive opens offline." in readme
        assert "dossiermd import-archive --family <id> --in this.zip" in readme
        assert "Archive merge is additive and is not encrypted-backup restore." in readme
        assert "index.html" in archive.namelist()


def _utc(value):
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value


async def _stored_job(session, job_id):
    return await session.get(ExportJob, job_id, options=[undefer(ExportJob.artifact_bytes)])


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("blob_state", ["present", "missing", "transient_failure"])
async def test_pruner_retains_failed_ref_and_clears_both_stores(
    client, monkeypatch, tmp_path, blob_state
):
    _, family_id, _ = await _ctx(client, "cleanup-stores@example.com")
    now = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)
    expiry = now - datetime.timedelta(seconds=1)
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    async with db.SessionLocal() as session:
        blob_job = ExportJob(
            family_id=uuid.UUID(family_id), kind="archive", status="ready", expires_at=expiry
        )
        db_job = ExportJob(
            family_id=uuid.UUID(family_id),
            kind="archive",
            status="ready",
            expires_at=expiry,
            storage_backend="db",
            artifact_bytes=b"synthetic DB archive",
        )
        session.add_all([blob_job, db_job])
        await session.flush()
        await export_jobs.store_artifact(session, blob_job, io.BytesIO(b"synthetic blob archive"))
        await session.commit()
        blob_id, db_id, old_ref = blob_job.id, db_job.id, blob_job.artifact_ref
    assert old_ref is not None
    sealed = await store.get(old_ref)  # stored as ciphertext
    assert b"synthetic" not in sealed
    real_delete = store.delete
    if blob_state == "missing":
        await real_delete(old_ref)
    attempts = 0

    async def delete_with_one_failure(ref):
        nonlocal attempts
        attempts += 1
        if blob_state == "transient_failure" and attempts == 1:
            raise OSError("synthetic storage outage")
        await real_delete(ref)

    monkeypatch.setattr(store, "delete", delete_with_one_failure)
    async with db.SessionLocal() as session:
        assert await export_jobs.prune_expired_exports(session, now=now) == (
            1 if blob_state == "transient_failure" else 2
        )
    async with db.SessionLocal() as session:
        db_job = await _stored_job(session, db_id)
        assert (db_job.status, db_job.artifact_ref, db_job.artifact_bytes) == (
            "expired",
            None,
            None,
        )
        blob_job = await _stored_job(session, blob_id)
        if blob_state == "transient_failure":
            assert (blob_job.status, blob_job.artifact_ref, blob_job.artifact_bytes) == (
                "ready",
                old_ref,
                None,
            )
            assert _utc(blob_job.expires_at) == expiry
            assert await store.get(old_ref) == sealed
    async with db.SessionLocal() as session:
        assert await export_jobs.prune_expired_exports(session, now=now) == (
            1 if blob_state == "transient_failure" else 0
        )
    async with db.SessionLocal() as session:
        for job_id in (blob_id, db_id):
            job = await _stored_job(session, job_id)
            assert (job.status, job.artifact_ref, job.artifact_bytes) == ("expired", None, None)
    assert not (tmp_path / old_ref).exists()
    with pytest.raises(BlobNotFound):
        await store.get(old_ref)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [BlobNotFound, PermissionError, TimeoutError, OSError])
async def test_delete_artifact_only_missing_is_success(monkeypatch, tmp_path, caplog, error_type):
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    ref = "synthetic-sensitive-ref/archive.zip"
    sentinel = b"synthetic legacy mixed-storage bytes"
    job = ExportJob(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        kind="archive",
        storage_backend="fs",
        artifact_ref=ref,
        artifact_bytes=sentinel,
    )

    async def failed_delete(ref):
        raise error_type("synthetic-sensitive-storage-message")

    monkeypatch.setattr(store, "delete", failed_delete)
    result = await export_jobs.delete_artifact(job)
    if error_type is BlobNotFound:
        assert result is True
        assert (job.artifact_ref, job.artifact_bytes) == (None, None)
    else:
        assert result is False
        assert (job.artifact_ref, job.artifact_bytes) == (ref, sentinel)
        assert str(job.id) in caplog.text and "backend=fs" in caplog.text
    for secret in (ref, sentinel.decode(), "synthetic-sensitive-storage-message"):
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_delete_db_artifact_never_calls_blob_storage(monkeypatch):
    def forbidden_store():
        pytest.fail("DB cleanup must not access blob storage")

    monkeypatch.setattr(export_jobs, "get_blob_store", forbidden_store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=forbidden_store: _f())
    job = ExportJob(storage_backend="db", artifact_bytes=b"DB payload", artifact_ref="legacy-ref")
    assert await export_jobs.delete_artifact(job) is True
    assert (job.artifact_ref, job.artifact_bytes) == (None, None)


@pytest.mark.asyncio
async def test_s3_artifact_delete_failure_retains_fields_until_real_retry(monkeypatch):
    client = _FakeS3Client()
    store = S3BlobStore(bucket="synthetic-artifacts", client=client)
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    ref = "synthetic/archive.zip"
    await store.put(ref, b"synthetic S3 artifact")
    job = ExportJob(
        id=uuid.uuid4(), storage_backend="s3", artifact_ref=ref, artifact_bytes=b"legacy DB bytes"
    )
    real_delete = client.delete_object
    attempts = 0

    def fail_once(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("synthetic S3 outage")
        real_delete(**kwargs)

    monkeypatch.setattr(client, "delete_object", fail_once)
    assert await export_jobs.delete_artifact(job) is False
    assert (job.artifact_ref, job.artifact_bytes) == (ref, b"legacy DB bytes")
    assert await store.get(ref) == b"synthetic S3 artifact"
    assert await export_jobs.delete_artifact(job) is True
    assert (job.artifact_ref, job.artifact_bytes) == (None, None)
    assert not client.objects
    with pytest.raises(BlobNotFound):
        await store.get(ref)


async def _ready_fs_archive(client, monkeypatch, tmp_path, email):
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    token, family_id, _ = await _ctx(client, email)
    response = await client.post(
        f"/families/{family_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "ready", response.text
    job_id = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        ref = job.artifact_ref
    assert ref is not None
    return token, family_id, job_id, store, ref


@pytest.mark.asyncio
async def test_download_succeeds_while_blob_delete_fails(client, monkeypatch, tmp_path):
    token, family_id, job_id, store, ref = await _ready_fs_archive(
        client, monkeypatch, tmp_path, "download-cleanup@example.com"
    )
    sealed = await store.get(ref)  # stored as ciphertext
    attempts = 0

    async def failed_delete(ref):
        nonlocal attempts
        attempts += 1
        raise OSError("storage unavailable")

    monkeypatch.setattr(store, "delete", failed_delete)
    path = f"/families/{family_id}/exports/{job_id}/download"
    for _ in range(2):
        response = await client.get(
            path, headers=await proof_headers(client, _auth(token), family_id)
        )
        assert response.status_code == 200, response.text
        assert response.content != sealed
        assert "no-store" in response.headers["cache-control"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as zipped:
            assert "manifest.json" in zipped.namelist()
    assert attempts == 0
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.artifact_ref, job.artifact_bytes) == ("ready", ref, None)
    assert await store.get(ref) == sealed
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_explicit_delete_preserves_row_on_storage_failure(
    client, monkeypatch, tmp_path, caplog
):
    from app.worker import main as worker

    token, family_id, job_id, store, ref = await _ready_fs_archive(
        client, monkeypatch, tmp_path, "explicit-cleanup@example.com"
    )
    sentinel = b"synthetic-sensitive-artifact-sentinel"
    await store.put(ref, sentinel)
    original_delete = store.delete
    attempts = 0

    async def fail_once(ref):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("synthetic-sensitive-storage-message")
        await original_delete(ref)

    monkeypatch.setattr(store, "delete", fail_once)
    path = f"/families/{family_id}/exports/{job_id}"
    response = await client.delete(path, headers=_auth(token))
    assert response.status_code == 503, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "artifact_cleanup_deferred"}
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.artifact_ref, job.artifact_bytes) == ("ready", ref, None)
        assert _utc(job.expires_at) < datetime.datetime.now(datetime.UTC)
    assert await store.get(ref) == sentinel
    assert attempts == 1
    for secret in (ref, sentinel.decode(), "synthetic-sensitive-storage-message"):
        assert secret not in response.text
        assert secret not in caplog.text
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.prune_export_jobs_job({}) == 1
    assert attempts == 2
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.artifact_ref, job.artifact_bytes) == ("expired", None, None)
    assert not (tmp_path / ref).exists()
    with pytest.raises(BlobNotFound):
        await store.get(ref)
    listed = await client.get(f"/families/{family_id}/exports", headers=_auth(token))
    assert [job["id"] for job in listed.json()] == [str(job_id)]
    response = await client.delete(path, headers=_auth(token))
    assert response.status_code == 204 and response.content == b""
    async with db.SessionLocal() as session:
        assert await session.get(ExportJob, job_id) is None
    listed = await client.get(f"/families/{family_id}/exports", headers=_auth(token))
    assert listed.json() == []
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_explicit_delete_already_missing_object_succeeds(client, monkeypatch, tmp_path):
    token, family_id, job_id, store, ref = await _ready_fs_archive(
        client, monkeypatch, tmp_path, "missing-cleanup@example.com"
    )
    await store.delete(ref)
    response = await client.delete(f"/families/{family_id}/exports/{job_id}", headers=_auth(token))
    assert response.status_code == 204 and response.content == b""
    async with db.SessionLocal() as session:
        assert await session.get(ExportJob, job_id) is None


@pytest.mark.asyncio
async def test_import_source_delete_failure_does_not_replay(client, monkeypatch, tmp_path):
    from app.worker import main as worker

    token, family_id, member_id = await _ctx(client, "import-cleanup-source@example.com")
    await _seed_record(client, token, family_id, member_id, "Synthetic import record")
    response = await client.post(
        f"/families/{family_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(token), family_id),
    )
    job_id = response.json()["id"]
    response = await client.get(
        f"/families/{family_id}/exports/{job_id}/download",
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert response.status_code == 200, response.text
    archive = response.content
    token, family_id, _ = await _ctx(client, "import-cleanup-target@example.com")
    await _allow_archive_import(family_id)
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    real_delete = store.delete
    attempts = []

    async def fail_once(ref):
        attempts.append(ref)
        if len(attempts) == 1:
            raise OSError("synthetic source cleanup outage")
        await real_delete(ref)

    monkeypatch.setattr(store, "delete", fail_once)
    response = await client.post(
        f"/families/{family_id}/exports/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token),
    )
    assert response.status_code == 202, response.text
    result = response.json()
    assert result["status"] == "ready", result
    assert result["result"]["records"] == 1
    assert result["created_member_ids"] == [result["suggested_self_member_id"]]
    job_id = uuid.UUID(result["id"])
    fingerprint = await compute_archive_fingerprint(io.BytesIO(archive))
    family = uuid.UUID(family_id)

    async def saved_state():
        async with db.SessionLocal() as session:
            job = await _stored_job(session, job_id)
            counts = tuple(
                [
                    await session.scalar(
                        select(func.count()).select_from(model).where(model.family_id == family)
                    )
                    for model in (FamilyMember, MedicalRecord, ArchiveImportRecord)
                ]
            )
            receipt = await session.scalar(
                select(ArchiveImportRecord).where(
                    ArchiveImportRecord.family_id == family,
                    ArchiveImportRecord.fingerprint == fingerprint,
                )
            )
            assert receipt is not None
            return job, counts, (receipt.id, receipt.fingerprint)

    job, counts, receipt = await saved_state()
    ref = job.artifact_ref
    assert ref == attempts[0]
    assert job.artifact_bytes is None and _utc(job.expires_at) < datetime.datetime.now(datetime.UTC)
    assert job.source_fingerprint == fingerprint and job.error is None
    sealed = await store.get(ref)  # the source waits as ciphertext
    assert sealed and not sealed.startswith(b"PK")
    completion = (job.result, job.created_member_ids, job.suggested_self_member_id)
    import_calls = 0
    original_import = export_jobs.apply_portable_import

    async def observed_import(*args, **kwargs):
        nonlocal import_calls
        import_calls += 1
        return await original_import(*args, **kwargs)

    monkeypatch.setattr(export_jobs, "apply_portable_import", observed_import)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    await worker.build_export_job({}, str(job_id))
    from app.tasks import InlineDispatcher, commit_and_run_followups

    async with db.SessionLocal() as session:
        await InlineDispatcher().run_export(session, job_id)
        await commit_and_run_followups(session)
    assert import_calls == 0
    assert (await saved_state())[1:] == (counts, receipt)
    assert await worker.prune_export_jobs_job({}) == 1
    job, new_counts, new_receipt = await saved_state()
    assert job.status == "ready" and job.error is None
    assert (job.artifact_ref, job.artifact_bytes, job.expires_at) == (None, None, None)
    assert (job.result, job.created_member_ids, job.suggested_self_member_id) == completion
    assert job.source_fingerprint == fingerprint
    assert (new_counts, new_receipt) == (counts, receipt)
    assert import_calls == 0
    assert not (tmp_path / ref).exists()
    with pytest.raises(BlobNotFound):
        await store.get(ref)
    assert await worker.prune_export_jobs_job({}) == 0
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_pruner_reaches_later_db_artifact_after_full_batch_of_storage_failures(
    client, monkeypatch, tmp_path
):
    _, family_id, _ = await _ctx(client, "cleanup-starvation@example.com")
    family = uuid.UUID(family_id)
    now = datetime.datetime.now(datetime.UTC)
    expiry = now - datetime.timedelta(days=1)
    untouched = now - datetime.timedelta(days=2)
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    refs = []
    async with db.SessionLocal() as session:
        for index in range(200):
            ref = f"{family}/blocked-{index:03d}.zip"
            refs.append(ref)
            await store.put(ref, b"synthetic retained blob")
            session.add(
                ExportJob(
                    id=uuid.UUID(int=index + 1),
                    family_id=family,
                    kind="archive",
                    status="ready",
                    storage_backend="fs",
                    artifact_ref=ref,
                    artifact_bytes=b"legacy retained bytes",
                    expires_at=expiry,
                    created_at=untouched,
                    updated_at=untouched,
                )
            )
        await session.flush()
        later_id = uuid.UUID(int=201)
        session.add(
            ExportJob(
                id=later_id,
                family_id=family,
                kind="archive",
                status="ready",
                storage_backend="db",
                artifact_bytes=b"later DB artifact",
                expires_at=expiry,
                created_at=untouched,
                updated_at=untouched + datetime.timedelta(seconds=1),
            )
        )
        await session.commit()
    attempts = []
    real_delete = store.delete

    async def storage_unavailable(ref):
        attempts.append(ref)
        raise OSError("synthetic storage outage")

    monkeypatch.setattr(store, "delete", storage_unavailable)
    async with db.SessionLocal() as session:
        assert await export_jobs.prune_expired_exports(session, now=now) == 0
    assert len(attempts) == 200 and set(attempts) == set(refs)
    async with db.SessionLocal() as session:
        assert (
            await export_jobs.prune_expired_exports(
                session, now=now + datetime.timedelta(seconds=1)
            )
            == 1
        )
    assert len(attempts) == 399  # The 200-row bound includes the newly reached DB artifact.
    async with db.SessionLocal() as session:
        db_job = await _stored_job(session, later_id)
        assert (db_job.status, db_job.artifact_ref, db_job.artifact_bytes) == (
            "expired",
            None,
            None,
        )
        for index, ref in enumerate(refs):
            job = await _stored_job(session, uuid.UUID(int=index + 1))
            assert (job.status, job.artifact_ref, job.artifact_bytes) == (
                "ready",
                ref,
                b"legacy retained bytes",
            )
            assert _utc(job.expires_at) == expiry
            assert _utc(job.updated_at) >= now
            assert await store.get(ref) == b"synthetic retained blob"
    # Once storage recovers, every retained object remains reachable for real deletion.
    monkeypatch.setattr(store, "delete", real_delete)
    async with db.SessionLocal() as session:
        assert (
            await export_jobs.prune_expired_exports(
                session, now=now + datetime.timedelta(seconds=2)
            )
            == 200
        )
    async with db.SessionLocal() as session:
        assert (
            await export_jobs.prune_expired_exports(
                session, now=now + datetime.timedelta(seconds=3)
            )
            == 0
        )
        for index, ref in enumerate(refs):
            job = await _stored_job(session, uuid.UUID(int=index + 1))
            assert (job.status, job.artifact_ref, job.artifact_bytes) == ("expired", None, None)
            assert not (tmp_path / ref).exists()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_archive_downloads_encode_producer_names_only(client):
    """Every archive download carries one ASCII, RFC 5987 Content-Disposition
    with the producer's own name; a hostile family name or forged job metadata never
    chooses the download name, its suffix or a second header."""
    import re

    from sqlalchemy import update

    from app.models.family import Family
    from tests.test_output_encoding import assert_safe_disposition

    token, unit_id, self_id = await _ctx(client, "enc-headers@example.com")
    await _seed_record(client, token, unit_id, self_id, "Asthma")
    crlf = chr(13) + chr(10)
    async with db.SessionLocal() as session:
        await session.execute(
            update(Family)
            .where(Family.id == uuid.UUID(unit_id))
            .values(name=f'Rivera "x"{crlf}X-Test: 1 <b>' + chr(0x60A3))
        )
        await session.commit()
    produced = re.compile(r"dossiermd-(archive|backup)-[A-Za-z0-9._-]+\.zip(\.enc)?")

    def check(response, kind: str) -> str:
        assert response.status_code == 200, response.text
        assert "x-test" not in response.headers
        value = response.headers["content-disposition"]
        name = value.split('filename="', 1)[1].split('"', 1)[0]
        assert produced.fullmatch(name) and f"-{kind}-" in name
        assert_safe_disposition(value, name)
        assert response.headers["cache-control"] == "no-store"
        return name

    proof = await proof_headers(client, _auth(token), unit_id)
    immediate = await client.get(f"/families/{unit_id}/archive", headers=proof)
    archive_name = check(immediate, "archive")
    wrapped = await client.get(
        f"/families/{unit_id}/archive",
        headers={
            **await proof_headers(client, _auth(token), unit_id),
            "X-Archive-Passphrase": "correct-horse-battery",
        },
    )
    assert check(wrapped, "archive") == archive_name + ".enc"
    backup = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert check(backup, "backup").startswith(f"dossiermd-backup-{unit_id}-")

    job = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert job.status_code == 202, job.text
    job_id = job.json()["id"]

    async def download():
        return await client.get(
            f"/families/{unit_id}/exports/{job_id}/download",
            headers=await proof_headers(client, _auth(token), unit_id),
        )

    ready = await download()
    assert check(ready, "archive") == archive_name
    body = ready.content
    for forged in (
        f'evil"{crlf}X-Test: 1.html',
        "dossiermd-archive-" + chr(0x60A3) + ".zip",
        "dossiermd-archive-x.html",
        "../dossiermd-archive-x.zip",
    ):
        async with db.SessionLocal() as session:
            await session.execute(
                update(ExportJob).where(ExportJob.id == uuid.UUID(job_id)).values(filename=forged)
            )
            await session.commit()
        response = await download()
        assert response.status_code == 200, response.text
        assert response.content == body
        assert_safe_disposition(response.headers["content-disposition"], "dossiermd-archive.zip")
        assert "x-test" not in response.headers


# --- A build refused by ZIP admission ----------------------------------------


@pytest.fixture
def full_zip_slots(monkeypatch):
    import threading

    from app.services import zip_build

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(zip_build, "_ZIP_SLOTS", slots)
    assert slots.acquire(blocking=False)  # the process is full
    return slots


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_a_busy_build_stays_pending_then_runs_on_its_next_attempt(
    client, full_zip_slots, kind
):
    token, unit_id, _self_id = await _ctx(client, f"zip-busy-{kind}@example.com")
    posted = await client.post(
        f"/families/{unit_id}/exports",
        json={"kind": kind},
        headers=await proof_headers(client, _auth(token), unit_id),
    )
    assert posted.status_code == 202, posted.text
    job = posted.json()
    # Inline dispatch has no retry loop: the busy job fails with the fixed copy.
    assert job["status"] == "failed", job
    assert job["error"] == export_jobs.BUILD_BUSY_ERROR
    assert job["byte_size"] is None
    job_id = uuid.UUID(job["id"])

    async def stored() -> ExportJob:
        async with db.SessionLocal() as session:
            return await session.scalar(
                select(ExportJob)
                .where(ExportJob.id == job_id)
                .options(undefer(ExportJob.artifact_bytes))
            )

    row = await stored()
    assert row.artifact_ref is None and row.artifact_bytes is None
    async with db.SessionLocal() as session:
        # The worker path: the same job id, back in the queue.
        pending = await session.get(ExportJob, job_id)
        pending.status, pending.error = "pending", None
        await session.commit()
    async with db.SessionLocal() as session:
        with pytest.raises(export_jobs.ExportBuildBusy):
            await export_jobs.run_export_job(session, job_id)
    row = await stored()
    assert (row.status, row.error, row.artifact_ref, row.artifact_bytes) == (
        "pending",
        export_jobs.BUILD_BUSY_ERROR,
        None,
        None,
    )
    full_zip_slots.release()  # capacity returns; the next attempt rechecks authority and builds
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id)
    row = await stored()
    assert row.status == "ready" and row.byte_size


@pytest.mark.asyncio
async def test_the_worker_retries_a_busy_build_twice_then_fails_with_fixed_copy(monkeypatch):
    from arq.worker import Retry

    from app.worker import main as worker

    failed: list[uuid.UUID] = []

    async def busy(session, job_id, **_kwargs):
        raise export_jobs.ExportBuildBusy()

    async def mark_failed(session, job_id):
        failed.append(job_id)

    monkeypatch.setattr(worker, "run_export_job", busy)
    monkeypatch.setattr(worker, "mark_export_busy_failed", mark_failed)
    job_id = uuid.uuid4()
    for attempt in (1, 2):
        with pytest.raises(Retry) as retry:
            await worker.build_export_job({"job_try": attempt}, str(job_id))
        assert retry.value.defer_score == 60_000
    assert failed == []
    assert await worker.build_export_job({"job_try": 3}, str(job_id)) == 0
    assert failed == [job_id]
    registered = next(
        f for f in worker.WorkerSettings.functions if getattr(f, "name", None) == "build_export_job"
    )
    assert registered.max_tries == export_jobs.EXPORT_BUILD_TRIES == 3


@pytest.mark.asyncio
async def test_an_unexpected_import_failure_stores_a_fixed_code_not_exception_text(
    client, monkeypatch, caplog
):
    # `error` is a Tier-0 column every family member can list. The exception text
    # belongs in the worker log only, never in the stored row.
    marker = "SYNTHETIC-EXCEPTION-TEXT Alex migraine 2026-01-01"
    token, family_id, _ = await _ctx(client, "import-failure-code@example.com")
    await _allow_archive_import(family_id)
    me = (await client.get("/me", headers=_auth(token))).json()

    async def explode(*_args, **_kwargs):
        raise RuntimeError(marker)

    monkeypatch.setattr(export_jobs, "prepare_portable_import", explode)
    async with db.SessionLocal() as session:
        job = await export_jobs.create_export_job(
            session,
            family_id=uuid.UUID(family_id),
            requested_by=uuid.UUID(me["id"]),
            kind="import",
            source=io.BytesIO(b"synthetic-source"),
        )
        job_id = job.id
        await session.commit()
    with caplog.at_level("ERROR", logger=export_jobs.logger.name):
        async with db.SessionLocal() as session:
            await export_jobs.run_export_job(session, job_id)
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, job_id)
        assert stored is not None
        assert (stored.status, stored.error) == ("failed", "export_failed")
        assert all(marker not in str(value) for value in vars(stored).values())
    listed = await client.get(f"/families/{family_id}/exports", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert marker not in listed.text
    row = next(j for j in listed.json() if j["id"] == str(job_id))
    assert row["error"] == "export_failed"
    # The worker log keeps the detail for the operator.
    assert any(marker in (r.exc_text or "") for r in caplog.records)


async def _queue_import(client, token: str, family_id: str, source: bytes) -> uuid.UUID:
    me = (await client.get("/me", headers=_auth(token))).json()
    async with db.SessionLocal() as session:
        job = await export_jobs.create_export_job(
            session,
            family_id=uuid.UUID(family_id),
            requested_by=uuid.UUID(me["id"]),
            kind="import",
            source=io.BytesIO(source),
        )
        job_id = job.id
        await session.commit()
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id)
    return job_id


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


_MANIFEST = json.dumps(archive_manifest())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "code"),
    [
        (b"Alex's notes, not a zip", "archive_invalid"),
        (_zip({"data/members.json": "[]"}), "archive_invalid"),
        (_zip({"manifest.json": _MANIFEST, "data/members.json": "{Alex"}), "archive_invalid"),
        (
            _zip({"manifest.json": '{"format": "someone.else.export", "schema_version": 1}'}),
            "archive_unsupported",
        ),
        *(
            (
                _zip({"manifest.json": json.dumps(archive_manifest(schema_version=version))}),
                "archive_unsupported",
            )
            for version in (5, 999)
        ),
    ],
    ids=["not-a-zip", "no-manifest", "bad-json", "foreign-format", "older-schema", "newer-schema"],
)
async def test_a_bad_or_unsupported_archive_stores_its_own_code(client, source, code):
    # A user-correctable import failure is its own fixed code, never exception text.
    token, family_id, _ = await _ctx(client, f"import-{uuid.uuid4().hex[:8]}@example.com")
    await _allow_archive_import(family_id)
    job_id = await _queue_import(client, token, family_id, source)
    listed = await client.get(f"/families/{family_id}/exports", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    row = next(j for j in listed.json() if j["id"] == str(job_id))
    assert (row["status"], row["error"]) == ("failed", code)
    assert "Alex" not in listed.text


@pytest.mark.asyncio
async def test_an_archive_over_the_size_limit_stores_its_own_code(client, monkeypatch):
    token, family_id, _ = await _ctx(client, "import-too-large@example.com")
    await _allow_archive_import(family_id)
    source = _zip({"manifest.json": _MANIFEST, "documents/scan.pdf": "x" * 70_000})
    monkeypatch.setattr(get_settings(), "max_archive_mb", 1 / 16)  # 64 KiB a file
    job_id = await _queue_import(client, token, family_id, source)
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, job_id)
        assert (stored.status, stored.error) == ("failed", "archive_too_large")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_an_export_too_large_to_store_says_so(client, monkeypatch, kind):
    token, family_id, _ = await _ctx(client, f"export-too-large-{kind}@example.com")
    monkeypatch.setattr(export_jobs, "MAX_DB_ARTIFACT_BYTES", 16)
    posted = await client.post(
        f"/families/{family_id}/exports",
        json={"kind": kind},
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert posted.status_code == 202, posted.text
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, uuid.UUID(posted.json()["id"]))
        assert (stored.status, stored.error) == ("failed", "export_too_large")
        assert stored.artifact_bytes is None


@pytest.mark.asyncio
async def test_an_import_over_the_person_limit_stores_the_quota_code(client):
    # The capacity refusal raised inside apply_portable_import keeps its quota code.
    t1, u1, s1 = await _ctx(client, "quota-src@example.com")
    await _seed_record(client, t1, u1, s1, "Migraine")
    exp = await client.post(
        f"/families/{u1}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(t1), u1),
    )
    dl = await client.get(
        f"/families/{u1}/exports/{exp.json()['id']}/download",
        headers=await proof_headers(client, _auth(t1), u1),
    )
    assert dl.status_code == 200, dl.text

    token, family_id, _ = await _ctx(client, "quota-dst@example.com")
    await _allow_archive_import(family_id)
    async with db.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(family_id))
        family.member_seats = 1  # the self person already fills it
        await session.commit()
    job_id = await _queue_import(client, token, family_id, dl.content)
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, job_id)
        assert (stored.status, stored.error) == ("failed", "member_limit_reached")
    members = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()
    assert len(members) == 1  # the refusal rolled the whole import back


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "step"),
    [("import", "prepare_portable_import"), ("backup", "create_backup_archive")],
)
async def test_a_job_queued_twice_runs_once(client, monkeypatch, kind, step):
    """A lost Redis answer can leave a job queued AND running inline. The second run leaves
    the live one alone; only a worker retry takes over a job that is already running."""
    token, family_id, _ = await _ctx(client, f"twice-{kind}@example.com")
    if kind == "import":
        await _allow_archive_import(family_id)
    steps: list[str] = []

    async def another_run_starts(*_args, **_kwargs):
        steps.append("work")
        if len(steps) == 1:
            async with db.SessionLocal() as other:
                job_id = await other.scalar(select(ExportJob.id))
                await export_jobs.run_export_job(other, job_id)
                steps.append(await other.scalar(select(ExportJob.status)))
                if kind == "import":
                    await export_jobs.run_export_job(other, job_id, resume=True)
        raise RuntimeError("stop here")

    monkeypatch.setattr(export_jobs, step, another_run_starts)
    if kind == "import":
        await _queue_import(client, token, family_id, b"synthetic-source")
        assert steps == ["work", "running", "work"]
    else:
        posted = await client.post(
            f"/families/{family_id}/exports",
            json={"kind": kind},
            headers=await proof_headers(client, _auth(token), family_id),
        )
        assert posted.status_code == 202, posted.text
        assert steps == ["work", "running"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "after"), [("pending", "failed"), ("running", "running")])
async def test_a_busy_run_never_fails_a_job_another_run_has_claimed(client, status, after):
    _, family_id, _ = await _ctx(client, f"busy-{status}@example.com")
    async with db.SessionLocal() as session:
        job = ExportJob(family_id=uuid.UUID(family_id), kind="backup", status=status)
        session.add(job)
        await session.commit()
        await export_jobs.mark_export_busy_failed(session, job.id)
        assert (await _stored_job(session, job.id)).status == after


@pytest.mark.asyncio
async def test_a_run_that_cannot_open_its_ticket_leaves_the_job_unclaimed(client):
    """The inline fallback may lack the worker's key; the queued copy must still find the job."""
    token, family_id, _ = await _ctx(client, "no-ticket-key@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    async with db.SessionLocal() as session:
        job = await export_jobs.create_export_job(
            session,
            family_id=uuid.UUID(family_id),
            requested_by=uuid.UUID(me["id"]),
            kind="import",
            source=io.BytesIO(b"synthetic-source"),
        )
        job_id = job.id
        await session.commit()
    async with db.SessionLocal() as session:
        with pytest.raises(WorkerTicketError):
            await export_jobs.run_export_job(session, job_id, worker_ticket="not-a-ticket")
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, job_id)
        assert stored.status == "pending"


@pytest.mark.asyncio
async def test_a_key_service_refusal_during_an_import_stores_kms_busy(client, monkeypatch):
    # The seam in run_export_job, not the import-failure helper, turns a
    # KMSBusy into the fixed ``kms_busy`` (tests/test_kms_callers.py guards where it lives).
    token, family_id, _ = await _ctx(client, "import-kms-busy@example.com")
    await _allow_archive_import(family_id)

    async def busy(*_args, **_kwargs):
        raise KMSBusy(30)

    monkeypatch.setattr(export_jobs, "prepare_portable_import", busy)
    job_id = await _queue_import(client, token, family_id, b"synthetic-source")
    async with db.SessionLocal() as session:
        stored = await _stored_job(session, job_id)
        assert (stored.status, stored.error) == ("failed", "kms_busy")


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (HTTPException(409, {"code": "member_limit_reached"}), "member_limit_reached"),
        (HTTPException(413, {"code": "storage_limit_reached"}), "storage_limit_reached"),
        (HTTPException(429, {"code": "person_creation_limit"}), "person_creation_limit"),
        # Only an exact status + code pair, and only the refusals an import can raise.
        (HTTPException(409, {"code": "storage_limit_reached"}), "export_failed"),
        (HTTPException(409, {"code": "user_limit_reached"}), "export_failed"),
        (HTTPException(422, {"code": "invalid_onset_age"}), "archive_invalid"),
        (HTTPException(422, "Alex"), "export_failed"),
        (ValueError("Alex's archive is missing manifest.json"), "archive_invalid"),
        (zipfile.BadZipFile("Bad CRC-32 for 'documents/Alex/scan.pdf'"), "archive_invalid"),
        (InvalidPeriodArchive(), "archive_invalid"),
        (UnsupportedArchive("unsupported archive format 'x'"), "archive_unsupported"),
        (ArchiveTooLarge(), "archive_too_large"),
        (export_jobs.ImportSourceGone(), "archive_source_gone"),
        (RuntimeError("Alex"), "export_failed"),
    ],
)
def test_import_failure_codes(exc, code):
    assert export_jobs._import_failure_code(exc) == code


def test_the_build_busy_error_is_the_admission_code():
    # Stored as the code, never the English sentence it used to be.
    assert export_jobs.BUILD_BUSY_ERROR == "zip_busy"


_ROOT = Path(__file__).resolve().parents[1]
_ERROR_WRITER = re.compile(r"(?:\.error|(?<![\w.])error)\s*=(?!=)\s*(.*)")


def test_every_export_job_error_writer_is_reviewed():
    """A tripwire: every place in app/ that may write ``export_jobs.error``. A new writer must
    store a fixed code that exportJobErrorMessage maps on web/Android/iOS, never
    exception text, then be listed here."""
    writers = []
    for path in sorted((_ROOT / "app").rglob("*.py")):
        text = path.read_text()
        if "export_jobs" not in text and "ExportJob" not in text:
            continue
        for line in text.splitlines():
            match = _ERROR_WRITER.search(line)
            if match and not line.lstrip().startswith(("#", '"')):
                writers.append((path.relative_to(_ROOT).as_posix(), match.group(1)))
    assert writers == [
        # A DEK rotation fails a waiting import: SOURCE_GONE_ERROR = archive_source_gone.
        ("app/security/rotation.py", '"failed", SOURCE_GONE_ERROR'),
        ("app/services/export_jobs.py", "BUILD_BUSY_ERROR"),
        # POLICY_DENIED / kms_busy, else _import_failure_code: quota / archive codes / export_failed
        ("app/services/export_jobs.py", "("),
        ("app/services/export_jobs.py", '"export_failed"'),  # end_stale_exports
        ("app/services/export_jobs.py", "BUILD_BUSY_ERROR"),
        ("app/services/export_jobs.py", "("),  # export_authorization_changed / POLICY_DENIED
        ("app/services/recovery/registry.py", "RECOVERY_CANCELLED, expires_at=past),"),
        ("app/services/recovery/registry.py", '"failed",'),  # a family_key_changes row, no job
    ]


# --- A job whose process stopped, and whose jobs a member sees ------------------


async def _job_silent_for(family_id: str, minutes: int, **values) -> uuid.UUID:
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        job = ExportJob(
            family_id=uuid.UUID(family_id),
            updated_at=now - datetime.timedelta(minutes=minutes),
            **{"status": "running", **values},
        )
        session.add(job)
        await session.commit()
        return job.id


@pytest.mark.asyncio
async def test_a_running_job_whose_process_stopped_is_ended_and_its_source_deleted(
    client, monkeypatch, tmp_path
):
    from app.worker import main as worker

    _, family_id, _ = await _ctx(client, "stale-jobs@example.com")
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda _backend: store)
    await store.put("source.zip.enc", b"sealed upload")
    stale_file = await _job_silent_for(
        family_id, 16, kind="import", storage_backend="fs", artifact_ref="source.zip.enc"
    )
    stale_db = await _job_silent_for(family_id, 16, kind="import", artifact_bytes=b"sealed")
    stale_archive = await _job_silent_for(family_id, 16, kind="archive")
    alive = await _job_silent_for(family_id, 14, kind="import", artifact_bytes=b"in use")

    published = []

    async def publish(_redis, family, resource):
        published.append((str(family), resource))

    monkeypatch.setattr(export_jobs, "publish_change", publish)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.end_stale_exports_job({"redis": object()}) == 3
    async with db.SessionLocal() as session:
        for job_id in (stale_file, stale_db, stale_archive):
            job = await _stored_job(session, job_id)
            assert (job.status, job.error) == ("failed", "export_failed")
            assert (job.artifact_ref, job.artifact_bytes) == (None, None)
        job = await _stored_job(session, alive)
        assert (job.status, job.artifact_bytes) == ("running", b"in use")
    with pytest.raises(BlobNotFound):
        await store.get("source.zip.enc")
    assert published == [(family_id, "exports")]
    assert await worker.end_stale_exports_job({"redis": object()}) == 0


@pytest.mark.asyncio
async def test_a_pending_job_the_queue_lost_is_ended_and_its_source_deleted(client):
    _, family_id, _ = await _ctx(client, "lost-jobs@example.com")
    now = datetime.datetime.now(datetime.UTC)
    lost, queued = [
        await _job_silent_for(
            family_id,
            60 * hours,
            kind="import",
            status="pending",
            created_at=now - datetime.timedelta(hours=hours),
            artifact_bytes=b"sealed",
        )
        for hours in (26, 24)
    ]
    async with db.SessionLocal() as session:
        assert await export_jobs.end_stale_exports(session, now=now) == 1
        job = await _stored_job(session, lost)
        assert (job.status, job.error, job.artifact_bytes) == ("failed", "export_failed", None)
        job = await _stored_job(session, queued)
        assert (job.status, job.artifact_bytes) == ("pending", b"sealed")
        # A late copy from a queue finds the job ended.
        await export_jobs.run_export_job(session, lost)
        assert (await _stored_job(session, lost)).status == "failed"


@pytest.mark.asyncio
async def test_an_ended_import_keeps_its_source_reference_until_cleanup_works(client, monkeypatch):
    _, family_id, _ = await _ctx(client, "stale-cleanup@example.com")
    job_id = await _job_silent_for(
        family_id, 16, kind="import", storage_backend="fs", artifact_ref="source.zip.enc"
    )

    class Broken:
        async def delete(self, _ref):
            raise OSError("synthetic outage")

    monkeypatch.setattr(export_jobs, "blob_store_for", lambda _backend: Broken())
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        assert await export_jobs.end_stale_exports(session, now=now) == 1
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.artifact_ref) == ("failed", "source.zip.enc")
        assert _utc(job.expires_at) < now + datetime.timedelta(seconds=5)  # the prune retries it


@pytest.mark.asyncio
async def test_stale_jobs_are_ended_before_their_files_are_deleted(client, monkeypatch):
    """A slow file store must not keep the rows locked, or the clients waiting."""
    _, family_id, _ = await _ctx(client, "stale-slow-store@example.com")
    job_ids = [
        await _job_silent_for(
            family_id, 16, kind="import", storage_backend="fs", artifact_ref=f"{name}.zip.enc"
        )
        for name in ("first", "second")
    ]
    seen = []

    class Slow:
        async def delete(self, _ref):
            assert not sweep.in_transaction()
            async with db.SessionLocal() as other:
                if not seen:
                    jobs = [await other.get(ExportJob, job_id) for job_id in job_ids]
                    seen.extend(job.status for job in jobs)
                    for job in jobs:  # The person clears the list while the files are going.
                        await other.delete(job)
                    await other.commit()

    monkeypatch.setattr(export_jobs, "blob_store_for", lambda _backend: Slow())
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as sweep:
        assert await export_jobs.end_stale_exports(sweep, now=now) == 2
    assert seen == ["failed", "failed"]


@pytest.mark.asyncio
async def test_a_running_job_records_a_sign_of_life(client, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    _, family_id, _ = await _ctx(client, "alive-job@example.com")
    job_id = await _job_silent_for(family_id, 16, kind="archive")
    waits, beaten = [], asyncio.Event()

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:  # The first beat is stored, and no query is running.
            beaten.set()
            await asyncio.Event().wait()

    fake = SimpleNamespace(create_task=asyncio.create_task, sleep=sleep)
    monkeypatch.setattr(export_jobs, "asyncio", fake)
    with export_jobs._sign_of_life(job_id):
        await asyncio.wait_for(beaten.wait(), 30)
    assert waits == [60, 60]
    async with db.SessionLocal() as session:
        now = datetime.datetime.now(datetime.UTC)
        assert await export_jobs.end_stale_exports(session, now=now) == 0
        assert (await session.get(ExportJob, job_id)).status == "running"


@pytest.mark.asyncio
async def test_the_sign_of_life_runs_only_while_the_job_does(client, monkeypatch):
    import contextlib

    token, family_id, _ = await _ctx(client, "alive-wiring@example.com")
    await _allow_archive_import(family_id)
    alive, seen = set(), []

    @contextlib.contextmanager
    def sign_of_life(job_id):
        alive.add(job_id)
        yield
        alive.discard(job_id)

    async def prepare(*_args, **_kwargs):
        seen.append(set(alive))
        raise ValueError("synthetic")

    monkeypatch.setattr(export_jobs, "_sign_of_life", sign_of_life)
    monkeypatch.setattr(export_jobs, "prepare_portable_import", prepare)
    job_id = await _queue_import(client, token, family_id, b"synthetic-source")
    assert seen == [{job_id}] and alive == set()


@pytest.mark.asyncio
async def test_an_import_ended_as_stale_never_lands_afterwards(client, monkeypatch):
    """A paused process that comes back finds its job ended. The person may have started the
    import again, so the late one must not add the same people a second time."""
    t1, u1, s1 = await _ctx(client, "late-source@example.com")
    await _seed_record(client, t1, u1, s1, "Synthetic record")
    built = await client.post(
        f"/families/{u1}/exports",
        json={"kind": "archive"},
        headers=await proof_headers(client, _auth(t1), u1),
    )
    archive = await client.get(
        f"/families/{u1}/exports/{built.json()['id']}/download",
        headers=await proof_headers(client, _auth(t1), u1),
    )
    assert archive.status_code == 200, archive.text
    token, family_id, _ = await _ctx(client, "late-target@example.com")
    await _allow_archive_import(family_id)
    real_prepare = export_jobs.prepare_portable_import

    async def ended_meanwhile(*args, **kwargs):
        prepared = await real_prepare(*args, **kwargs)
        async with db.SessionLocal() as session:
            later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=16)
            assert await export_jobs.end_stale_exports(session, now=later) == 1
        return prepared

    monkeypatch.setattr(export_jobs, "prepare_portable_import", ended_meanwhile)
    job_id = await _queue_import(client, token, family_id, archive.content)
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.error, job.result) == ("failed", "export_failed", None)
        family = uuid.UUID(family_id)
        for model, expected in ((FamilyMember, 1), (MedicalRecord, 0), (ArchiveImportRecord, 0)):
            assert expected == await session.scalar(
                select(func.count()).select_from(model).where(model.family_id == family)
            )


@pytest.mark.asyncio
async def test_a_second_run_never_fails_an_import_that_already_finished(client, monkeypatch):
    token, family_id, _ = await _ctx(client, "overlapping-runs@example.com")
    await _allow_archive_import(family_id)

    async def finished_meanwhile(*_args, **_kwargs):
        async with db.SessionLocal() as session:
            (await session.scalars(select(ExportJob))).one().status = "ready"
            await session.commit()
        raise ValueError("synthetic")

    monkeypatch.setattr(export_jobs, "prepare_portable_import", finished_meanwhile)
    job_id = await _queue_import(client, token, family_id, b"synthetic-source")
    async with db.SessionLocal() as session:
        job = await _stored_job(session, job_id)
        assert (job.status, job.error) == ("ready", None)


@pytest.mark.asyncio
async def test_a_members_own_archive_stays_listed_behind_50_newer_jobs_of_others(client):
    token, family_id, _ = await _ctx(client, "own-archive@example.com")
    _, other_family, _ = await _ctx(client, "other-archives@example.com")
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        mine, other = [
            await session.scalar(select(User.id).where(User.email == email))
            for email in ("own-archive@example.com", "other-archives@example.com")
        ]
        own = ExportJob(
            family_id=uuid.UUID(family_id), requested_by=mine, kind="archive", status="ready"
        )
        own.created_at = now - datetime.timedelta(hours=1)
        backup = ExportJob(
            family_id=uuid.UUID(family_id), requested_by=mine, kind="backup", status="ready"
        )
        backup.created_at = now - datetime.timedelta(hours=2)
        newer = [
            ExportJob(
                family_id=uuid.UUID(family_id),
                requested_by=other if index % 2 else None,
                kind="archive",
                status="ready",
                created_at=now,
            )
            for index in range(50)
        ]
        session.add_all([own, backup, *newer])
        await session.commit()
        expected = [str(own.id), str(backup.id)]
    listed = await client.get(f"/families/{family_id}/exports", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert [job["id"] for job in listed.json()] == expected
    async with db.SessionLocal() as session:
        # 50 backups a non-admin may not see don't hide the archive either.
        for job in await session.scalars(select(ExportJob).where(ExportJob.created_at == now)):
            job.kind = "backup"
        await session.commit()
        jobs = await export_jobs.list_export_jobs(
            session, uuid.UUID(family_id), user_id=mine, is_admin=False
        )
        assert [str(job.id) for job in jobs] == expected[:1]
