"""What the API hands to a SEPARATE worker process for a family whose keys live on devices.

The other suites run both in one process, where the process's own ticket memory and grant epoch
hide a missing hand-over: a scanned document was then never read, a background archive always
failed, and a job without keys was retried as a key service outage."""

from __future__ import annotations

import io
import time
import uuid
import zipfile

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _appdb
from app.config import get_settings
from app.models.ai_job import AiJob
from app.models.document import Document, DocumentType, ParseStatus, ScanStatus
from app.models.export_job import ExportJob
from app.security import worker_ticket as wt
from app.security.grant_context import (
    EPOCH_STORE,
    GrantRequestContext,
    _grant_ctx,
    vault_locked_exception,
    with_vault_bundle,
)
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services import export_jobs
from app.services.ai_queue import KIND_PARSE_DOCUMENT, STATUS_FAILED, process_next_ai_job
from app.services.documents import UploadedFile, store_documents
from app.services.file_scan import scan_stored_file
from app.tasks import ArqDispatcher
from tests.session_cases import issue_access
from tests.test_auth_step_up import MemoryRedis
from tests.test_export_jobs import _allow_archive_import
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading

pytestmark = pytest.mark.asyncio


class _Pool(MemoryRedis):
    async def enqueue_job(self, *_args, **_kwargs):
        return None


class _Clean:
    async def verdict(self, _data: bytes, _filename: str) -> str:
        return "clean"


async def _scanned_in_another_process(redis: _Pool, *, lose_ticket: bool = False):
    """Upload in a request, then scan as a worker that shares only Redis with it."""
    wt.reset_worker_tickets_for_tests()
    uid, fid, mid, _tv, dk_std, dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email=f"handover-{uuid.uuid4().hex}@example.com"
    )
    dispatcher = ArqDispatcher(redis)
    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
    )
    async with _appdb.SessionLocal() as session:
        with with_vault_bundle(bundle):
            _grant_ctx.get().redis = redis
            (doc,) = await store_documents(
                session,
                family_id=fid,
                member_id=mid,
                files=[UploadedFile("letter.txt", "text/plain", b"Clinic letter")],
                document_type=DocumentType.other,
                document_date=None,
                exclude_from_processing=False,
                principal=Principal.user(str(uid)),
                scan_status=ScanStatus.pending,
            )
            await dispatcher.scan_file(session, "document", doc.id, scanner=_Clean())
            scan_ticket = wt._LOCAL_SCAN_TICKETS[f"scan_ticket:document:{doc.id}"][1]
            await session.commit()
            doc_id = doc.id
    wt._LOCAL_SCAN_TICKETS.clear()  # the worker is another process
    if lose_ticket:
        await redis.delete(f"parse_ticket:{doc_id}")
    async with _appdb.SessionLocal() as session:
        out = await scan_stored_file(
            session,
            "document",
            doc_id,
            scanner=_Clean(),
            dispatcher=dispatcher,
            redis=redis,
            worker_ticket=scan_ticket,
        )
    assert out == "clean"
    return fid, doc_id


async def test_the_parse_job_queued_after_a_scan_carries_the_uploads_ticket(client):
    redis = _Pool()
    fid, doc_id = await _scanned_in_another_process(redis)
    async with _appdb.SessionLocal() as session:
        job = await session.scalar(select(AiJob).where(AiJob.family_id == fid))
    # Before the fix: no ticket, so the job could never store the text.
    _tid, _exp, bundle = wt.open_vault_ticket(
        job.payload["_worker_ticket"],
        expected_purpose=KIND_PARSE_DOCUMENT,
        expected_family_id=fid,
        expected_resource_id=doc_id,
    )
    assert bundle.dk_private is None
    bundle.zeroize()
    assert f"parse_ticket:{doc_id}" not in redis.values  # taken once


async def test_a_document_whose_keys_are_gone_says_so_and_can_be_read_again(client):
    redis = _Pool()
    fid, doc_id = await _scanned_in_another_process(redis, lose_ticket=True)
    assert await process_next_ai_job(_appdb.SessionLocal, redis=redis)
    async with _appdb.SessionLocal() as session:
        job = await session.scalar(select(AiJob).where(AiJob.family_id == fid))
        doc = await session.get(Document, doc_id)
    assert (job.status, job.error) == (STATUS_FAILED, "vault_locked")
    assert doc.parse_status is ParseStatus.failed


async def test_a_scan_verdict_survives_a_redis_outage(client):
    class Broken(_Pool):
        async def get(self, key):
            if key.startswith("parse_ticket:"):
                raise ConnectionError("redis is away")
            return await super().get(key)

    _fid, doc_id = await _scanned_in_another_process(Broken())
    async with _appdb.SessionLocal() as session:
        doc = await session.get(Document, doc_id)
    assert doc.scan_status is ScanStatus.clean


async def test_a_worker_without_a_grant_epoch_still_reports_a_locked_vault(monkeypatch):
    EPOCH_STORE.reset_for_tests()
    monkeypatch.setattr(get_settings(), "kms_backend", "service")
    refused = vault_locked_exception(family_id=uuid.uuid4())
    assert (refused.status_code, refused.detail["code"]) == (428, "vault_locked")

    # A request needs the epoch to unlock, so there it stays a key service outage.
    token = _grant_ctx.set(GrantRequestContext(method="GET", path="/x"))
    try:
        with pytest.raises(HTTPException) as caught:
            vault_locked_exception()
    finally:
        _grant_ctx.reset(token)
    assert caught.value.status_code == 503


@pytest.mark.parametrize("path", ["exports", "exports/import", "exports/{job}/download"])
async def test_a_background_archive_asks_for_the_private_key_up_front(client, path):
    """Ordering, importing and downloading: a 428 the device answers, never a failed job or a
    server error."""
    uid, fid, mid, _tv, dk_std, dk_priv, vkp, _vpkp = await _seed_tno_family(
        email=f"handover-{uuid.uuid4().hex}@example.com"
    )
    await _allow_archive_import(fid)
    async with _appdb.SessionLocal() as session:
        job = ExportJob(family_id=fid, requested_by=uid, kind="archive", status="ready")
        session.add(job)
        await session.commit()
        url = f"/families/{fid}/{path.format(job=job.id)}"
    method, body = {
        "exports": ("POST", {"json": {"kind": "archive"}}),
        "exports/import": ("POST", {"files": {"file": ("a.zip", b"no", "application/zip")}}),
        "exports/{job}/download": ("GET", {}),
    }[path]
    token = await issue_access(uid)

    async def send(*, standard: bool, private: bool, seed: bool = False) -> tuple[int, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if standard:
            headers["X-Vault-Grant"] = seal_vault_grant(
                epoch=EPOCH_STORE.current_epoch(),
                bundle=VaultKeyBundle(
                    family_id=fid,
                    key_epoch=1,
                    dk_standard=bytearray(dk_std),
                    dk_private=bytearray(dk_priv) if private else None,
                    priv_vault_seed=bytearray(vkp.seed) if seed else None,
                ),
                bearer_token=token,
                method=method,
                path=url,
                timestamp=int(time.time()),
            )
        response = await client.request(method, url, headers=headers, **body)
        detail = response.json()["detail"]
        return response.status_code, detail["code"] if isinstance(detail, dict) else detail

    assert await send(standard=False, private=False) == (428, "vault_locked")
    assert await send(standard=True, private=False) == (428, "vault_private_key_required")
    # With both keys it goes on to the route's next check.
    status, code = await send(standard=True, private=True)
    assert not code.startswith("vault_") and status < 500, (status, code)

    # A reading stored without keys waits: a job that reads entries needs the seed that opens it.
    stored = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert stored.status_code == 201, stored.text
    status, code = await send(standard=True, private=True)
    if path.endswith("download"):
        assert not code.startswith("vault_") and status < 500, (status, code)
    else:
        assert (status, code) == (428, "vault_pending_batches")
        status, code = await send(standard=True, private=True, seed=True)
        assert not code.startswith("vault_") and status < 500, (status, code)
    async with _appdb.SessionLocal() as session:
        jobs = await session.scalars(select(ExportJob.id).where(ExportJob.family_id == fid))
        assert len(jobs.all()) == 1


async def test_a_background_archive_holds_the_readings_that_waited_for_keys(client, monkeypatch):
    """The worker merges them with the seed its order carried."""
    uid, fid, mid, _tv, dk_std, dk_priv, vkp, _vpkp = await _seed_tno_family(
        email=f"handover-{uuid.uuid4().hex}@example.com"
    )
    stored = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {await issue_access(uid)}", **MARKER},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert stored.status_code == 201, stored.text
    async with _appdb.SessionLocal() as session:
        job = ExportJob(family_id=fid, requested_by=uid, kind="archive", status="pending")
        session.add(job)
        await session.commit()
        job_id = job.id

    async def ordered(session, _job_id):  # the order's proof is tested in test_export_recent_auth
        return await session.get(ExportJob, job_id, populate_existing=True)

    built = {}

    async def keep(_session, _job, data):
        built["archive"] = data

    monkeypatch.setattr(export_jobs, "require_export_execution", ordered)
    monkeypatch.setattr(export_jobs, "store_artifact", keep)
    ticket = wt.seal_vault_ticket(
        VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
            priv_vault_seed=bytearray(vkp.seed),
        ),
        purpose="export",
        resource_id=job_id,
        allow_private=True,
    )
    async with _appdb.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id, worker_ticket=ticket)
    async with _appdb.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert (job.status, job.error) == ("ready", None)
    with zipfile.ZipFile(io.BytesIO(built["archive"])) as archive:
        assert '"value": 68.0' in archive.read("data/measurements.json").decode()
