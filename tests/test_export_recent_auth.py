# ruff: noqa: F811
"""Bulk proof gates stop work and byte projection, including asynchronous alternatives."""

import io
import uuid
import zipfile
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select

from app import db
from app.api import data, measurement
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.export_job import ExportJob
from app.models.family import Membership, Role
from app.services import export_jobs
from tests.edition import HOSTED_SOURCE
from tests.recent_auth_cases import (  # noqa: F401
    actor_for,
    clock,
    egress_actor,
    mint_receipt,
    receipt_store,
)
from tests.test_recent_auth_compatibility import CASES, exercise, target
from tests.test_twofa import _code

pytestmark = pytest.mark.asyncio


@pytest.fixture
def egress_work_spies(monkeypatch):
    spies = []
    for module, names in [
        (
            data,
            [
                "export_family",
                "create_backup_archive",
                "build_portable_archive",
                "effective_viewer_context",
                "load_artifact",
                "create_export_job",
            ],
        ),
        (measurement, ["build_measurements_csv"]),
        (export_jobs, ["store_artifact"]),
    ]:
        for name in names:
            spy = AsyncMock(side_effect=AssertionError("egress work before admission"))
            monkeypatch.setattr(module, name, spy)
            spies.append(spy)
    return spies


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("proof", ["missing", "malformed", "expired", "wrong_user", "query"])
async def test_every_bulk_adapter_refuses_before_work(
    client, egress_actor, receipt_store, clock, monkeypatch, case, proof
):
    headers = await mint_receipt(client, egress_actor)
    method, path, extra, body = await target(client, egress_actor, headers, case)
    if proof == "wrong_user":
        other = await actor_for(client)
        wrong = await mint_receipt(client, other)
        headers["X-Step-Up-Token"] = wrong["X-Step-Up-Token"]
    if proof == "expired":
        clock.advance(301)
    if proof == "malformed":
        headers["X-Step-Up-Token"] = "invalid"
    if proof == "query":
        path += ("&" if "?" in path else "?") + "step_up_token=" + headers["X-Step-Up-Token"]
    if proof in {"missing", "query"}:
        del headers["X-Step-Up-Token"]
    spies = egress_work_spies.__wrapped__(monkeypatch)
    projections = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if (
            statement.lstrip().upper().startswith("SELECT")
            and "export_jobs.artifact_bytes" in statement
        ):
            projections.append(statement)

    event.listen(db.SessionLocal.kw["bind"].sync_engine, "before_cursor_execute", observe)
    try:
        response = await client.request(method, path, headers={**headers, **extra}, json=body)
    finally:
        event.remove(db.SessionLocal.kw["bind"].sync_engine, "before_cursor_execute", observe)
    assert response.status_code == 428, response.text
    assert response.json() == {
        "detail": {
            "code": "recent_auth_required",
            "message": "Confirm it's you before downloading your data.",
            "purpose": "bulk_egress",
            "max_age_seconds": 300,
        }
    }
    assert "content-disposition" not in response.headers
    assert not projections
    for spy in spies:
        spy.assert_not_called()


async def test_totp_enable_invalidates_existing_receipt(
    client, egress_actor, receipt_store, monkeypatch
):
    # /2fa/setup only mints a PENDING secret and writes no
    # enabled factor, so the receipt survives it; /2fa/enable promotes the secret and is
    # the auth-state change that retires the receipt.
    headers = await mint_receipt(client, egress_actor)
    setup = await client.post(
        "/auth/2fa/setup",
        headers=egress_actor.headers,
        json={"current_password": egress_actor.password},
    )
    assert setup.status_code == 200, setup.text
    still_valid = await client.get(f"/families/{egress_actor.family_id}/archive", headers=headers)
    assert still_valid.status_code == 200, still_valid.text
    enabled = await client.post(
        "/auth/2fa/enable",
        headers=egress_actor.headers,
        json={"current_password": egress_actor.password, "code": _code(setup.json()["secret"])},
    )
    assert enabled.status_code == 200, enabled.text
    # The enable also ended the session; on its fresh pair the receipt is still refused.
    headers["Authorization"] = "Bearer " + enabled.json()["session"]["access_token"]
    spies = egress_work_spies.__wrapped__(monkeypatch)
    response = await client.get(f"/families/{egress_actor.family_id}/archive", headers=headers)
    assert response.status_code == 428
    for spy in spies:
        spy.assert_not_called()


@pytest.mark.parametrize("case", ["archive", "download_archive"])
async def test_receipt_store_outage_fails_closed(client, egress_actor, receipt_store, case):
    headers = await mint_receipt(client, egress_actor)
    method, path, extra, body = await target(client, egress_actor, headers, case)
    app.dependency_overrides[get_redis] = lambda: None
    response = await client.request(method, path, headers={**headers, **extra}, json=body)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "security_store_unavailable"
    assert response.headers["Retry-After"] == "5"
    assert "content-disposition" not in response.headers


@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_long_preparation_needs_new_proof_only_at_download(
    client, egress_actor, receipt_store, clock, monkeypatch, kind
):
    real = getattr(
        export_jobs, "build_portable_archive" if kind == "archive" else "create_backup_archive"
    )

    async def slow(*args, **kwargs):
        result = await real(*args, **kwargs)
        clock.advance(301)
        return result

    monkeypatch.setattr(
        export_jobs,
        "build_portable_archive" if kind == "archive" else "create_backup_archive",
        slow,
    )
    headers = await mint_receipt(client, egress_actor)
    result = await client.post(
        f"/families/{egress_actor.family_id}/exports", headers=headers, json={"kind": kind}
    )
    assert result.status_code == 202, result.text
    assert result.json()["status"] == "ready", result.text
    path = f"/families/{egress_actor.family_id}/exports/{result.json()['id']}/download"
    assert (await client.get(path, headers=headers)).status_code == 428
    fresh = await mint_receipt(client, egress_actor)
    downloaded = await client.get(path, headers=fresh)
    assert downloaded.status_code == 200
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
        assert "manifest.json" in archive.namelist()


@pytest.mark.parametrize("kind", ["archive", "backup"])
@pytest.mark.parametrize("state", ["pending", "running", "ready"])
async def test_historical_jobs_never_gain_execution_authority(
    client, egress_actor, receipt_store, monkeypatch, kind, state
):
    async with db.SessionLocal() as session:
        job = ExportJob(
            family_id=uuid.UUID(egress_actor.family_id),
            requested_by=egress_actor.user_id,
            kind=kind,
            status=state,
            viewer_context={
                # A ready archive is released only when stamped with the current
                # file policy (older ones answer 409; pinned in tests/test_file_egress.py).
                "_file_policy_version": 1,
                "_authorization": {
                    "version": 2,
                    "intake_answers": True,
                    "requester_id": str(egress_actor.user_id),
                    "family_id": egress_actor.family_id,
                },
            }
            if kind == "archive" and state == "ready"
            else None,
        )
        session.add(job)
        await session.flush()
        if state == "ready":
            await export_jobs.store_artifact(
                session, job, io.BytesIO(b"PK\x03\x04 synthetic-old-ready-copy")
            )
        await session.commit()
        job_id = job.id
    if state == "ready":
        path = f"/families/{egress_actor.family_id}/exports/{job_id}/download"
        assert (await client.get(path, headers=egress_actor.headers)).status_code == 428
        response = await client.get(path, headers=await mint_receipt(client, egress_actor))
        assert (
            response.status_code == 200
            and response.content == b"PK\x03\x04 synthetic-old-ready-copy"
        )
    else:
        spies = egress_work_spies.__wrapped__(monkeypatch)
        async with db.SessionLocal() as session:
            await export_jobs.run_export_job(session, job_id, resume=state == "running")
        async with db.SessionLocal() as observer:
            job = await observer.get(ExportJob, job_id)
            assert job.status == "failed"
            assert job.error == "export_authorization_changed"
            assert job.artifact_ref is None and job.byte_size is None
        for spy in spies:
            spy.assert_not_called()


async def test_job_ownership_precedes_receipt_and_artifact_loading(
    client, egress_actor, receipt_store, monkeypatch
):
    headers = await mint_receipt(client, egress_actor)
    _, responses = await exercise(client, egress_actor, headers, "download_archive")
    path = str(responses[-1].request.url)
    other = await actor_for(client)
    async with db.SessionLocal() as session:
        session.add(
            Membership(
                family_id=uuid.UUID(egress_actor.family_id), user_id=other.user_id, role=Role.admin
            )
        )
        await session.commit()
    read = AsyncMock(side_effect=AssertionError("foreign artifact read"))
    monkeypatch.setattr(data, "load_artifact", read)
    assert (await client.get(path, headers=other.headers)).status_code == 404
    assert (
        await client.get(
            path.replace(egress_actor.family_id, other.family_id), headers=other.headers
        )
    ).status_code == 404
    read.assert_not_called()


async def test_admitted_download_audit_is_durable_and_references_proof(
    client, egress_actor, receipt_store
):
    headers = await mint_receipt(client, egress_actor)
    response = await client.get(f"/families/{egress_actor.family_id}/backup", headers=headers)
    assert response.status_code == 200
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.family_id == uuid.UUID(egress_actor.family_id))
            )
        )
    proof = next(row for row in rows if row.action == AuditAction.recent_auth)
    downloads = [row for row in rows if row.action == AuditAction.bulk_egress_download]
    assert len(downloads) == 1
    assert str(proof.id) in downloads[0].evidence_ids
    assert headers["X-Step-Up-Token"] not in repr(downloads[0].__dict__)


@pytest.mark.parametrize("kind", ["backup", "measurement_csv"])
@pytest.mark.parametrize("cut", ["factor", "membership", "expiry"])
async def test_synchronous_publication_rechecks_and_closes_spool(
    client, egress_actor, receipt_store, clock, monkeypatch, kind, cut
):
    from app.models.user import User

    module, name = (
        (data, "create_backup_archive")
        if kind == "backup"
        else (measurement, "build_measurements_csv")
    )
    real = getattr(module, name)
    spools = []

    async def building(*args, **kwargs):
        result = await real(*args, **kwargs)
        spool = result[0] if kind == "backup" else result
        spools.append(spool)
        if cut == "expiry":
            clock.advance(301)
        else:
            # Sequential mid-build cut. PostgreSQL tests separately prove snapshot/lock races.
            await args[0].commit()
            async with db.SessionLocal() as mutation:
                if cut == "factor":
                    user = await mutation.get(User, egress_actor.user_id)
                    user.totp_recovery = '["replacement-hash"]'
                else:
                    member = await mutation.scalar(
                        select(Membership).where(
                            Membership.user_id == egress_actor.user_id,
                            Membership.family_id == uuid.UUID(egress_actor.family_id),
                        )
                    )
                    await mutation.delete(member)
                await mutation.commit()
        return result

    monkeypatch.setattr(module, name, building)
    headers = await mint_receipt(client, egress_actor)
    suffix = "backup" if kind == "backup" else "measurements/export.csv"
    response = await client.get(f"/families/{egress_actor.family_id}/{suffix}", headers=headers)
    assert response.status_code == {"factor": 428, "membership": 403, "expiry": 200}[cut]
    assert all(s.closed for s in spools)
    if cut != "expiry":
        assert "content-disposition" not in response.headers
        async with db.SessionLocal() as session:
            assert not list(
                await session.scalars(
                    select(AuditLog.id).where(
                        AuditLog.family_id == uuid.UUID(egress_actor.family_id),
                        AuditLog.action == AuditAction.bulk_egress_download,
                    )
                )
            )


async def test_external_put_failure_removes_unpublished_artifact(
    client, egress_actor, receipt_store, monkeypatch, tmp_path
):
    from app.services.blobstore import FsBlobStore

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    original = store.put

    async def interrupted(ref, content):
        await original(ref, content)
        raise RuntimeError("synthetic put reply failure")

    monkeypatch.setattr(store, "put", interrupted)
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    response = await client.post(
        f"/families/{egress_actor.family_id}/exports",
        headers=await mint_receipt(client, egress_actor),
        json={"kind": "backup"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "failed"
    assert not [p for p in blob_root.rglob("*") if p.is_file()]


async def test_external_artifact_is_removed_when_ready_commit_fails(
    client, egress_actor, receipt_store, monkeypatch, tmp_path
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.blobstore import FsBlobStore

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    commit = AsyncSession.commit
    attempted = []

    async def interrupted(session):
        for job in session.dirty:
            if isinstance(job, ExportJob) and job.status == "ready":
                assert job.artifact_ref is not None
                assert await store.get(job.artifact_ref)
                attempted.append(job.id)
                raise OSError("synthetic ready-commit failure")
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", interrupted)
    response = await client.post(
        f"/families/{egress_actor.family_id}/exports",
        headers=await mint_receipt(client, egress_actor),
        json={"kind": "backup"},
    )
    assert response.status_code == 202, response.text
    assert attempted == [uuid.UUID(response.json()["id"])]
    assert response.json()["status"] == "failed"
    assert response.json()["error"] == "export_failed"
    assert not [p for p in blob_root.rglob("*") if p.is_file()]
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, attempted[0])
        assert job.artifact_ref is None and job.byte_size is None


@pytest.mark.parametrize("kind", ["archive", "backup"])
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_ready_artifact_survives_lost_commit_acknowledgement(
    client, egress_actor, receipt_store, monkeypatch, tmp_path, kind, backend
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.blobstore import DbBlobStore, FsBlobStore

    store = DbBlobStore() if backend == "db" else FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    commit = AsyncSession.commit
    attempted = []

    async def interrupted(session):
        ready = [
            job.id for job in session.dirty if isinstance(job, ExportJob) and job.status == "ready"
        ]
        await commit(session)
        if ready:
            attempted.extend(ready)
            raise OSError("synthetic lost ready-commit acknowledgement")

    monkeypatch.setattr(AsyncSession, "commit", interrupted)
    headers = await mint_receipt(client, egress_actor)
    response = await client.post(
        f"/families/{egress_actor.family_id}/exports", headers=headers, json={"kind": kind}
    )
    assert response.status_code == 202, response.text
    job_id = uuid.UUID(response.json()["id"])
    assert attempted == [job_id]
    assert response.json()["status"] == "ready"
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert job.status == "ready" and job.error is None
        if backend == "fs":
            assert job.artifact_ref is not None
            # Stored sealed: the plaintext size plus the envelope. A backup is sealed already.
            sealing = len(await store.get(job.artifact_ref)) - job.byte_size
            assert sealing > 0 if kind == "archive" else sealing == 0
    downloaded = await client.get(
        f"/families/{egress_actor.family_id}/exports/{job_id}/download", headers=headers
    )
    assert downloaded.status_code == 200
    assert len(downloaded.content) == response.json()["byte_size"]
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
        assert archive.testzip() is None
        assert "manifest.json" in archive.namelist()


async def test_worker_cannot_publish_under_replaced_job_authority(
    client, egress_actor, receipt_store, monkeypatch
):
    from app.models.user import User
    from app.services.recent_auth import credential_fingerprint

    other = await actor_for(client)
    async with db.SessionLocal() as session:
        session.add(
            Membership(
                family_id=uuid.UUID(egress_actor.family_id), user_id=other.user_id, role=Role.admin
            )
        )
        await session.commit()
    original = export_jobs.create_backup_archive

    async def changed(session, *args, **kwargs):
        result = await original(session, *args, **kwargs)
        await session.commit()
        async with db.SessionLocal() as mutation:
            job = await mutation.scalar(
                select(ExportJob).where(ExportJob.family_id == uuid.UUID(egress_actor.family_id))
            )
            job.requested_by = other.user_id
            job.request_device_id = other.device_id
            job.request_credential_fingerprint = await credential_fingerprint(
                mutation, await mutation.get(User, other.user_id)
            )
            await mutation.commit()
        return result

    monkeypatch.setattr(export_jobs, "create_backup_archive", changed)
    response = await client.post(
        f"/families/{egress_actor.family_id}/exports",
        headers=await mint_receipt(client, egress_actor),
        json={"kind": "backup"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "failed"
    assert response.json()["error"] == "export_authorization_changed"


async def test_external_cleanup_failure_still_marks_job_failed(
    client, egress_actor, receipt_store, monkeypatch, tmp_path
):
    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path))
    put = store.put

    async def failed_put(ref, content):
        await put(ref, content)
        raise OSError("synthetic storage outage")

    async def failed_delete(ref):
        raise OSError("synthetic storage outage")

    monkeypatch.setattr(store, "put", failed_put)
    monkeypatch.setattr(store, "delete", failed_delete)
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    monkeypatch.setattr(export_jobs, "blob_store_for", lambda backend, _f=lambda: store: _f())
    response = await client.post(
        f"/families/{egress_actor.family_id}/exports",
        headers=await mint_receipt(client, egress_actor),
        json={"kind": "backup"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "failed"
    assert response.json()["error"] == "export_failed"
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, uuid.UUID(response.json()["id"]))
        assert job.artifact_ref is None and job.byte_size is None


async def test_blocked_first_body_is_bounded_and_closes_spool(
    client, egress_actor, receipt_store, monkeypatch
):
    import asyncio

    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from app.services import recent_auth

    monkeypatch.setattr(recent_auth, "_FIRST_BODY_TIMEOUT_S", 0.1, raising=False)
    headers = await mint_receipt(client, egress_actor)
    spools = []
    real = data.create_backup_archive

    async def build(*args, **kwargs):
        result = await real(*args, **kwargs)
        spools.append(result[0])
        return result

    monkeypatch.setattr(data, "create_backup_archive", build)
    blocked = asyncio.Event()

    async def stalled_app(scope, receive, send):
        async def stalled_send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                blocked.set()
                await asyncio.Event().wait()
            await send(message)

        await app(scope, receive, stalled_send)

    async with AsyncClient(
        transport=ASGITransport(app=stalled_app), base_url="http://test"
    ) as browser:
        task = asyncio.create_task(
            browser.get(f"/families/{egress_actor.family_id}/backup", headers=headers)
        )
        try:
            await asyncio.wait_for(blocked.wait(), 20)
            done, _ = await asyncio.wait([task], timeout=1)
            assert task in done, "a stalled first send retained authority locks without a deadline"
            assert task.exception() is not None
            assert spools and all(spool.closed for spool in spools)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("kind", ["backup", "archive", "measurement_csv", "wrapped_archive"])
async def test_unpublished_spool_closes_on_commit_or_wrap_failure(
    client, egress_actor, receipt_store, monkeypatch, kind
):
    from sqlalchemy.ext.asyncio import AsyncSession

    headers = await mint_receipt(client, egress_actor)
    module, name = (
        (measurement, "build_measurements_csv")
        if kind == "measurement_csv"
        else (data, "create_backup_archive" if kind == "backup" else "build_portable_archive")
    )
    real = getattr(module, name)
    spools = []
    built = False

    async def building(*args, **kwargs):
        nonlocal built
        result = await real(*args, **kwargs)
        spools.append(result if kind == "measurement_csv" else result[0])
        built = True
        return result

    monkeypatch.setattr(module, name, building)
    commit = AsyncSession.commit

    async def broken_commit(session):
        if built and kind != "wrapped_archive":
            raise OSError("synthetic build-audit commit failure")
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", broken_commit)

    def broken_wrap(source, target, prepared):
        spools.append(target)
        raise OSError("synthetic wrapping failure")

    # The admitted export path streams through the prepared-key core.
    monkeypatch.setattr(data.archive_crypto, "wrap_stream_prepared", broken_wrap)
    suffix = (
        "measurements/export.csv"
        if kind == "measurement_csv"
        else "archive"
        if kind == "wrapped_archive"
        else kind
    )
    if kind == "wrapped_archive":
        headers["X-Archive-Passphrase"] = "synthetic-archive-phrase"
    monkeypatch.setattr(client._transport, "raise_app_exceptions", False)
    result = await client.get(f"/families/{egress_actor.family_id}/{suffix}", headers=headers)
    assert result.status_code == 500, result.text
    assert spools and all(spool.closed for spool in spools)


async def test_bulk_receipt_does_not_authorize_account_or_pat_mutation(
    client, egress_actor, receipt_store
):
    headers = await mint_receipt(client, egress_actor)
    closure = await client.post("/auth/close-account", headers=headers, json={"confirm": True})
    assert closure.status_code == 400
    pat = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "synthetic", "scopes": ["measurements:read"]},
    )
    assert pat.status_code in {400, 422}
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200


async def test_same_receipt_reuses_only_the_bulk_allowlist(client, egress_actor, receipt_store):
    headers = await mint_receipt(client, egress_actor)
    for case in ["json", "fhir", "archive", "backup", "measurement_csv", "prepare_archive"]:
        await exercise(client, egress_actor, headers, case)


async def test_bulk_guard_adapter_inventory_is_closed():
    import ast
    from pathlib import Path

    callers = set()
    for file in (Path("app/api/data.py"), Path("app/api/measurement.py")):
        for fn in ast.parse(file.read_text()).body:
            if isinstance(fn, ast.AsyncFunctionDef) and any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "admit_bulk_egress"
                for node in ast.walk(fn)
            ):
                callers.add(fn.name)
    assert callers == {
        "export_data",
        "download_backup",
        "download_archive",
        "request_export",
        "download_export",
        "export_measurements_csv",
    }


async def test_no_api_handler_builds_a_bulk_download_without_the_check():
    """A bulk download cannot skip the fresh sign-in check. The inventory
    above pins who calls the guard in two files; this matches builder names in the source of
    every API and MCP module, so a new handler that calls one directly fails here until it is
    admitted. It is a name match: a builder reached through a service wrapper, an alias or a
    new builder name is not caught."""
    import ast
    from pathlib import Path

    builders = {
        "export_family",
        "create_backup_archive",
        "build_portable_archive",
        "build_measurements_csv",
        "load_artifact",
        "create_export_job",
    }
    # An import job is uploaded bytes going in, not a download: it holds no export to guard.
    exempt = {"request_import"}
    unguarded, seen = [], set()
    surfaces = ("app/api", "app/mcp", "app/mcp_patient") + (
        (HOSTED_SOURCE,) if HOSTED_SOURCE else ()
    )
    for file in sorted(f for root in surfaces for f in Path(root).rglob("*.py")):
        functions = {
            fn.name: {
                node.func.id if isinstance(node.func, ast.Name) else node.func.attr
                for node in ast.walk(fn)
                if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
            }
            for fn in ast.parse(file.read_text()).body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        # A helper that builds is as good as its callers: each of them must hold the check.
        helpers = {
            name
            for name, called in functions.items()
            if called & builders and "admit_bulk_egress" not in called and name not in exempt
        }
        for name, called in functions.items():
            if called & builders:
                seen.add(name)
            if name in helpers:
                callers = [n for n, c in functions.items() if name in c and n != name]
                if not callers or any(
                    "admit_bulk_egress" not in functions[caller] for caller in callers
                ):
                    unguarded.append(f"{file.name}:{name}")
    assert not unguarded
    # The walk found the real builders, so a rename cannot empty it silently.
    assert seen == {
        "export_data",
        "download_backup",
        "download_archive",
        "_ready_artifact_response",
        "export_measurements_csv",
        "request_export",
        "request_import",
    }


async def test_first_send_deadline_ends_before_authority_commit(
    client, egress_actor, receipt_store, monkeypatch
):
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services import recent_auth

    monkeypatch.setattr(recent_auth, "_FIRST_BODY_TIMEOUT_S", 0.1)
    headers = await mint_receipt(client, egress_actor)
    check = recent_auth.lock_egress_binding
    checks = 0

    async def checked(session, *args, **kwargs):
        nonlocal checks
        checks += 1
        result = await check(session, *args, **kwargs)
        if checks == 2:
            session.info["hold_publication_commit"] = True
        return result

    monkeypatch.setattr(recent_auth, "lock_egress_binding", checked)
    commit = AsyncSession.commit

    async def held_commit(session):
        if session.info.get("hold_publication_commit"):
            release = asyncio.Event()
            timer = asyncio.get_running_loop().call_later(0.2, release.set)
            try:
                await release.wait()
            finally:
                timer.cancel()
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", held_commit)
    result = await client.get(f"/families/{egress_actor.family_id}/backup", headers=headers)
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert archive.testzip() is None
