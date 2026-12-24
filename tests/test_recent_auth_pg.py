# ruff: noqa: F811
"""Real PostgreSQL snapshots/cut fences; no SQLite lock claims."""

import asyncio
import json
import re
import uuid
from dataclasses import replace

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app import db
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.export_job import ExportJob
from app.models.family import Membership, Role
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security import totp
from app.security.locks import acquire_family_crypto_lock
from app.services import export_jobs, recent_auth
from app.services.api_key import lock_credential_user
from tests.device_transport import DeviceTransport
from tests.recent_auth_cases import actor_for, add_passkey, assertion, mint_receipt
from tests.test_recent_auth_admission import real_recent_auth_redis  # noqa: F401

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.pg_race,
    pytest.mark.foundation_redis,
    pytest.mark.security_foundation,
]


# The rows whose change takes a login's access away.
AUTHORITY = re.compile(
    r"(UPDATE|DELETE FROM) (users|memberships|user_devices|export_jobs)\b", re.IGNORECASE
)


def same_devices(client, asgi) -> AsyncClient:
    """Another connection of the devices ``client`` signed in with, through ``asgi``."""
    transport = DeviceTransport(app=asgi)
    transport.logins = client._transport.logins
    return AsyncClient(transport=transport, base_url="http://test")


async def actors(client):
    owner = await actor_for(client)
    actor = await actor_for(client)
    async with db.SessionLocal() as session:
        session.add(
            Membership(family_id=uuid.UUID(owner.family_id), user_id=actor.user_id, role=Role.admin)
        )
        await session.commit()
    return owner, replace(actor, family_id=owner.family_id)


async def pending_factor_secret(client, actor) -> str:
    """Begin a second-factor enrolment: stores a PENDING secret only, which changes no authority."""
    response = await client.post(
        "/auth/2fa/setup", headers=actor.headers, json={"current_password": actor.password}
    )
    assert response.status_code == 200, response.text
    return response.json()["secret"]


async def cut_access(client, owner, actor, cut, *, job_id=None, pending_secret=None):
    if cut == "membership_cut":
        response = await client.delete(
            f"/families/{actor.family_id}/memberships/{actor.user_id}", headers=owner.headers
        )
        assert response.status_code == 204, response.text
    elif cut == "role_downgrade":
        response = await client.patch(
            f"/families/{actor.family_id}/memberships/{actor.user_id}",
            headers=owner.headers,
            json={"role": "member"},
        )
        assert response.status_code == 200, response.text
    elif cut == "device_revoke":
        response = await client.post(f"/me/devices/{actor.device_id}/revoke", headers=actor.headers)
        assert response.status_code == 204, response.text
    elif cut == "factor_change":
        # Setup only stores a PENDING secret and changes no authority; enabling does. A race
        # passes the secret in, so the cut's only commit is the one that changes authority.
        from tests.test_twofa import _code

        secret = pending_secret or await pending_factor_secret(client, actor)
        response = await client.post(
            "/auth/2fa/enable",
            headers=actor.headers,
            json={"current_password": actor.password, "code": _code(secret)},
        )
        assert response.status_code == 200, response.text
    elif cut == "credential_change":
        response = await client.post(
            "/auth/change-password",
            headers=actor.headers,
            json={
                "current_password": actor.password,
                "new_password": "replacement horse battery stable forest",
            },
        )
        assert response.status_code == 200, response.text
    elif cut == "family_erasure":
        response = await client.post(
            f"/families/{actor.family_id}/erase",
            headers=owner.headers,
            json={"password": owner.password, "confirm": "DELETE"},
        )
        assert response.status_code == 202, response.text
    elif cut == "login_erasure":
        response = await client.post(
            "/auth/close-account",
            headers=actor.headers,
            json={"password": actor.password, "confirm": True},
        )
        assert response.status_code == 202, response.text
    elif cut == "job_owner_change":
        async with db.SessionLocal() as session:
            job = await session.get(ExportJob, job_id, with_for_update=True)
            job.requested_by = owner.user_id
            await session.commit()
    else:
        raise AssertionError(cut)


@pytest.fixture
async def download_cut_race(pg_client, pg_race, real_recent_auth_redis, monkeypatch, tmp_path):
    from contextvars import ContextVar
    from types import SimpleNamespace

    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api import data
    from app.services.blobstore import DbBlobStore, FsBlobStore

    async def run(cut, ordering, variant, backend):
        owner, actor = await actors(pg_client)
        store = DbBlobStore() if backend == "db" else FsBlobStore(str(tmp_path))
        monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
        headers = await mint_receipt(pg_client, actor)
        job_id = None
        if variant in {"archive", "backup"}:
            prepared = await pg_client.post(
                f"/families/{actor.family_id}/exports", headers=headers, json={"kind": variant}
            )
            assert prepared.status_code == 202 and prepared.json()["status"] == "ready", (
                prepared.text
            )
            job_id = uuid.UUID(prepared.json()["id"])
            path = f"/families/{actor.family_id}/exports/{job_id}/download"
        else:
            suffix = "backup" if variant == "sync_backup" else "measurements/export.csv"
            path = f"/families/{actor.family_id}/{suffix}"
        cutting = ContextVar("download_cut", default=False)
        downloading = ContextVar("downloading", default=False)
        cut_ready, release, admission_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        pids, events, reads, projections, selects = {}, [], [], [], []
        cut_written: list[str] = []
        commit = AsyncSession.commit

        async def held_commit(session):
            # Proving the password commits a step of its own first; hold the one that cuts.
            if cutting.get() and ordering == "cut_lock_first" and not cut_ready.is_set():
                await session.flush()
            if cut_written and not cut_ready.is_set():
                pids["cut"] = await session.scalar(text("SELECT pg_backend_pid()"))
                cut_ready.set()
                await release.wait()
            await commit(session)

        monkeypatch.setattr(AsyncSession, "commit", held_commit)

        pending = await pending_factor_secret(pg_client, actor) if cut == "factor_change" else None

        async def cut_request():
            token = cutting.set(True)
            try:
                await cut_access(
                    pg_client, owner, actor, cut, job_id=job_id, pending_secret=pending
                )
            finally:
                cutting.reset(token)

        cut_task = None
        original = recent_auth.require_recent_auth

        async def lookup(*args, **kwargs):
            nonlocal cut_task
            if ordering == "cut_lock_first":
                cut_task = asyncio.create_task(cut_request())
                await cut_ready.wait()
            grant = await original(*args, **kwargs)
            if ordering == "receipt_reply_first":
                await cut_request()
            return grant

        monkeypatch.setattr(recent_auth, "require_recent_auth", lookup)
        lock = recent_auth.lock_egress_binding

        async def admission(session, *args, **kwargs):
            pids["admission"] = await session.scalar(text("SELECT pg_backend_pid()"))
            admission_ready.set()
            return await lock(session, *args, **kwargs)

        monkeypatch.setattr(recent_auth, "lock_egress_binding", admission)
        load = data.load_artifact

        async def read(*args, **kwargs):
            reads.append(True)
            return await load(*args, **kwargs)

        monkeypatch.setattr(data, "load_artifact", read)

        def sql(connection, cursor, statement, parameters, context, executemany):
            if (
                downloading.get()
                and not cutting.get()
                and statement.lstrip().upper().startswith("SELECT")
            ):
                selects.append(statement)
                if "export_jobs.artifact_bytes" in statement:
                    projections.append(statement)
            if cutting.get() and ordering == "cut_lock_first" and AUTHORITY.match(statement):
                cut_written.append(statement)

        request_engine = db.SessionLocal.kw["bind"].sync_engine
        event.listen(request_engine, "before_cursor_execute", sql)

        async def recording(scope, receive, send):
            async def capture(message):
                events.append(dict(message))
                await send(message)

            await app(scope, receive, capture)

        response = None

        async def download():
            nonlocal response
            token = downloading.set(True)
            try:
                async with same_devices(pg_client, recording) as client:
                    response = await client.get(path, headers=headers)
            finally:
                downloading.reset(token)

        async def witness():
            await admission_ready.wait()
            await pg_race.assert_blocked(pids["admission"], pids["cut"])
            release.set()
            await cut_task

        try:
            if ordering == "cut_lock_first":
                await pg_race.run(download, witness)
            else:
                await download()
        finally:
            release.set()
            event.remove(request_engine, "before_cursor_execute", sql)
            if cut_task is not None and not cut_task.done():
                cut_task.cancel()
                await asyncio.gather(cut_task, return_exceptions=True)
        assert selects, "SQL observer missed every SELECT from the download request"
        async with pg_race.observer() as observer:
            audits = list(
                await observer.scalars(
                    select(AuditLog.id).where(
                        AuditLog.family_id == uuid.UUID(actor.family_id),
                        AuditLog.action == AuditAction.bulk_egress_download,
                    )
                )
            )
            if cut == "membership_cut":
                assert (
                    await observer.scalar(
                        select(Membership).where(
                            Membership.family_id == uuid.UUID(actor.family_id),
                            Membership.user_id == actor.user_id,
                        )
                    )
                    is None
                )
            elif cut == "job_owner_change":
                assert (await observer.get(ExportJob, job_id)).requested_by == owner.user_id
            elif cut == "credential_change":
                assert (await observer.get(User, actor.user_id)).token_version > 0
            elif cut == "factor_change":
                assert (await observer.get(User, actor.user_id)).totp_enabled
            elif cut == "device_revoke":
                from app.models.device import UserDevice

                assert (await observer.get(UserDevice, actor.device_id)).revoked_at is not None
        return SimpleNamespace(
            status=response.status_code,
            events=events,
            artifact_reads=reads,
            artifact_projections=projections,
            download_audits=audits,
        )

    return run


@pytest.mark.parametrize("ordering", ["receipt_reply_first", "cut_lock_first"])
@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize(
    "variant,cut,expected_status",
    [
        (variant, cut, code)
        for variant in ("archive", "backup", "sync_backup", "csv")
        for cut, code in (
            ("membership_cut", 403),
            ("device_revoke", 401),
            ("credential_change", 401),
            # A first 2FA enable now ends every session (token_version bump), so the
            # credential-user lock refuses before the receipt's fingerprint check. The
            # fingerprint-only 428 stays covered by test_recent_auth.py.
            ("factor_change", 401),
            ("job_owner_change", 404),
        )
        if cut != "job_owner_change" or variant == "archive"
    ],
)
async def test_download_rechecks_authority_after_redis(
    download_cut_race, cut, expected_status, ordering, variant, backend
):
    result = await download_cut_race(cut, ordering, variant, backend)
    assert result.status == expected_status
    assert (
        not result.artifact_reads and not result.artifact_projections and not result.download_audits
    )
    starts = [event for event in result.events if event["type"] == "http.response.start"]
    assert [event["status"] for event in starts] == [expected_status]
    assert all(b"content-disposition" not in dict(event["headers"]) for event in starts)
    assert all(not event.get("body", b"").startswith(b"PK") for event in result.events)


@pytest.mark.parametrize(
    "cut",
    [
        "membership_cut",
        "role_downgrade",
        "device_revoke",
        "credential_change",
        "factor_change",
        "login_erasure",
        "family_erasure",
    ],
)
async def test_real_backup_mid_build_cut_never_becomes_ready(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, cut
):
    from app.backup import archive
    from app.tasks import InlineDispatcher

    owner, actor = await actors(pg_client)

    async def queued(*args, **kwargs):
        pass

    monkeypatch.setattr(InlineDispatcher, "run_export", queued)
    headers = await mint_receipt(pg_client, actor)
    result = await pg_client.post(
        f"/families/{actor.family_id}/exports", headers=headers, json={"kind": "backup"}
    )
    assert result.status_code == 202 and result.json()["status"] == "pending", result.text
    job_id = uuid.UUID(result.json()["id"])
    original = archive._family_and_key

    async def snapshot(session, *args, **kwargs):
        result = await original(session, *args, **kwargs)
        assert await session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        await cut_access(pg_client, owner, actor, cut)
        return result

    monkeypatch.setattr(archive, "_family_and_key", snapshot)
    spools = []
    builder = export_jobs.create_backup_archive

    async def build(*args, **kwargs):
        spool, filename = await builder(*args, **kwargs)
        spools.append(spool)
        return spool, filename

    monkeypatch.setattr(export_jobs, "create_backup_archive", build)
    stores = []
    store = export_jobs.store_artifact

    async def storing(*args, **kwargs):
        stores.append(True)
        return await store(*args, **kwargs)

    monkeypatch.setattr(export_jobs, "store_artifact", storing)
    async with db.SessionLocal() as session:
        # The separate authority factory must never inherit the builder's snapshot.
        await asyncio.wait_for(export_jobs.run_export_job(session, job_id), 15)
    assert spools and all(s.closed for s in spools)
    assert not stores
    async with pg_race.observer() as observer:
        job = await observer.get(ExportJob, job_id)
        assert job is None or (
            job.status == "failed" and job.error == "export_authorization_changed"
        )
        assert await observer.scalar(
            select(AuditLog.id).where(
                AuditLog.family_id == uuid.UUID(actor.family_id),
                AuditLog.action == AuditAction.backup_create,
            )
        )


@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("ordering", ["cut_first", "finalization_first"])
async def test_backup_finalization_serializes_with_cut(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, tmp_path, backend, ordering
):
    from contextvars import ContextVar

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.blobstore import DbBlobStore, FsBlobStore
    from app.tasks import InlineDispatcher

    owner, actor = await actors(pg_client)

    async def queued(*args, **kwargs):
        pass

    monkeypatch.setattr(InlineDispatcher, "run_export", queued)
    store = DbBlobStore() if backend == "db" else FsBlobStore(str(tmp_path))
    monkeypatch.setattr(export_jobs, "get_blob_store", lambda: store)
    headers = await mint_receipt(pg_client, actor)
    response = await pg_client.post(
        f"/families/{actor.family_id}/exports", headers=headers, json={"kind": "backup"}
    )
    assert response.status_code == 202, response.text
    job_id = uuid.UUID(response.json()["id"])
    cutting = ContextVar("cutting", default=False)
    cut_ready, cut_release, final_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}
    original_commit = AsyncSession.commit

    async def commit(session):
        if cutting.get() and ordering == "cut_first" and not cut_ready.is_set():
            await session.flush()
            pids["cut"] = await session.scalar(text("SELECT pg_backend_pid()"))
            cut_ready.set()
            await cut_release.wait()
        await original_commit(session)

    monkeypatch.setattr(AsyncSession, "commit", commit)
    original_lock = recent_auth.lock_egress_binding
    checks = 0

    async def check(session, *args, **kwargs):
        nonlocal checks
        checks += 1
        assert await session.scalar(text("SHOW transaction_isolation")) == "read committed"
        if checks == 2:
            pids["final"] = await session.scalar(text("SELECT pg_backend_pid()"))
            final_ready.set()
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(recent_auth, "lock_egress_binding", check)
    cut_task = None

    async def cut():
        token = cutting.set(True)
        try:
            await cut_access(pg_client, owner, actor, "membership_cut")
        finally:
            cutting.reset(token)

    builder = export_jobs.create_backup_archive

    async def build(*args, **kwargs):
        nonlocal cut_task
        result = await builder(*args, **kwargs)
        if ordering == "cut_first":
            cut_task = asyncio.create_task(cut())
            await cut_ready.wait()
        return result

    monkeypatch.setattr(export_jobs, "create_backup_archive", build)
    original_store = export_jobs.store_artifact
    stores = []

    async def storing(session, *args):
        nonlocal cut_task
        stores.append(True)
        if ordering == "finalization_first":
            from app.security import locks

            lock = locks.acquire_family_crypto_lock

            async def cut_lock(session, *args, **kwargs):
                if cutting.get():
                    pids["cut"] = await session.scalar(text("SELECT pg_backend_pid()"))
                    cut_ready.set()
                return await lock(session, *args, **kwargs)

            monkeypatch.setattr(locks, "acquire_family_crypto_lock", cut_lock)
            # The route dependency imported this canonical lock directly.
            import app.deps

            monkeypatch.setattr(app.deps, "acquire_family_crypto_lock", cut_lock)
            cut_task = asyncio.create_task(cut())
            await cut_ready.wait()
            await pg_race.assert_blocked(pids["cut"], pids["final"])
        return await original_store(session, *args)

    monkeypatch.setattr(export_jobs, "store_artifact", storing)

    async def worker():
        async with db.SessionLocal() as session:
            await export_jobs.run_export_job(session, job_id)

    async def witness():
        if ordering == "cut_first":
            await cut_ready.wait()
            await final_ready.wait()
            await pg_race.assert_blocked(pids["final"], pids["cut"])
            cut_release.set()
        else:
            await cut_ready.wait()
        await cut_task

    try:
        await pg_race.run(worker, witness)
    finally:
        cut_release.set()
        if cut_task is not None and not cut_task.done():
            cut_task.cancel()
            await asyncio.gather(cut_task, return_exceptions=True)
    async with pg_race.observer() as observer:
        job = await observer.get(ExportJob, job_id)
        assert job.status == ("failed" if ordering == "cut_first" else "ready")
        if ordering == "cut_first":
            assert not stores and job.error == "export_authorization_changed"
            assert job.artifact_ref is None and job.byte_size is None
    downloaded = await pg_client.get(
        f"/families/{actor.family_id}/exports/{job_id}/download", headers=headers
    )
    assert downloaded.status_code == 404
    assert downloaded.json() == {"detail": "feature not available"}
    assert "content-disposition" not in downloaded.headers


@pytest.mark.parametrize(
    "cut", ["epoch", "factor", "recovery", "passkey_counter", "passkey_delete"]
)
async def test_proof_finalization_rechecks_after_cut_lock(
    pg_client, pg_race, real_auth_redis, monkeypatch, cut
):
    from app import db
    from app.api.auth import _enc_totp

    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    actor = await actor_for(pg_client)
    credential = await add_passkey(actor)
    secret = totp.generate_secret()
    code = "pg-bulk-recovery"
    async with db.SessionLocal() as session:
        user = await session.get(User, actor.user_id)
        user.totp_enabled = True
        user.totp_secret = await _enc_totp(secret, user.id)
        user.totp_recovery = json.dumps([totp.hash_recovery_code(code)])
        await session.commit()
    payload = {"purpose": "bulk_egress", "family_id": actor.family_id, "totp_code": code}
    if cut.startswith("passkey"):
        begin = await pg_client.post(
            "/auth/step-up/passkey/begin",
            headers=actor.headers,
            json={"purpose": "bulk_egress", "family_id": actor.family_id},
        )
        assert begin.status_code == 200, begin.text
        b = begin.json()
        payload.update(passkey_handle=b["handle"], credential=assertion(credential, b["options"]))
    else:
        payload["current_password"] = actor.password
    checkpoint = pg_race.checkpoint("proof-cut")
    checkpoint.start.set()
    pids = {}
    waiter_ready = asyncio.Event()
    original = recent_auth.proof_authority

    async def final_authority(session, *args):
        pids["waiter"] = await session.scalar(text("SELECT pg_backend_pid()"))
        waiter_ready.set()
        return await original(session, *args)

    monkeypatch.setattr(recent_auth, "proof_authority", final_authority)

    async def change():
        async with pg_race.participant("credential-cut") as p:
            pids["holder"] = p.pid
            await acquire_family_crypto_lock(p.session, uuid.UUID(actor.family_id), blocking=True)
            user = await lock_credential_user(p.session, actor.user_id)
            if cut == "epoch":
                user.token_version += 1
            if cut == "factor":
                user.totp_secret = await _enc_totp(totp.generate_secret(), user.id)
            if cut == "recovery":
                user.totp_recovery = "[]"
            if cut.startswith("passkey"):
                cred = await p.session.get(WebauthnCredential, credential.id)
                if cut == "passkey_counter":
                    cred.sign_count = 7
                else:
                    await p.session.delete(cred)
            await p.session.flush()
            await checkpoint.pause()
            await p.session.commit()

    async def prove():
        await checkpoint.arrived.wait()
        response = await pg_client.post("/auth/step-up", headers=actor.headers, json=payload)
        assert response.status_code == (401 if cut == "epoch" else 409), response.text
        assert "step_up_token" not in response.json()

    async def witness():
        await checkpoint.arrived.wait()
        await waiter_ready.wait()
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        checkpoint.release.set()

    await pg_race.run(change, prove, witness)
    async with pg_race.observer() as session:
        assert not list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.actor_id == str(actor.user_id),
                    AuditLog.action == AuditAction.recent_auth,
                )
            )
        )
        user = await session.get(User, actor.user_id)
        if cut != "recovery":
            assert totp.hash_recovery_code(code) in json.loads(user.totp_recovery)
        if cut == "passkey_counter":
            assert (await session.get(WebauthnCredential, credential.id)).sign_count == 7


@pytest.mark.parametrize("variant", ["sync_backup", "csv", "archive", "backup"])
async def test_publication_lock_wins_through_first_body(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, variant
):
    import io
    import zipfile
    from contextvars import ContextVar

    from app import deps
    from app.security import locks

    owner, actor = await actors(pg_client)
    headers = await mint_receipt(pg_client, actor)
    if variant in {"archive", "backup"}:
        result = await pg_client.post(
            f"/families/{actor.family_id}/exports", headers=headers, json={"kind": variant}
        )
        assert result.status_code == 202 and result.json()["status"] == "ready", result.text
        path = f"/families/{actor.family_id}/exports/{result.json()['id']}/download"
    else:
        path = f"/families/{actor.family_id}/" + (
            "backup" if variant == "sync_backup" else "measurements/export.csv"
        )
    cutting = ContextVar("publication_cut", default=False)
    pids, events = {}, []
    started, release = asyncio.Event(), asyncio.Event()
    check = recent_auth.lock_egress_binding
    checks = 0

    async def checked(session, *args, **kwargs):
        nonlocal checks
        checks += 1
        result = await check(session, *args, **kwargs)
        if checks == 2:
            pids["publication"] = await session.scalar(text("SELECT pg_backend_pid()"))
        return result

    monkeypatch.setattr(recent_auth, "lock_egress_binding", checked)
    lock = locks.acquire_family_crypto_lock

    async def cut_lock(session, *args, **kwargs):
        if cutting.get():
            pids["cut"] = await session.scalar(text("SELECT pg_backend_pid()"))
            started.set()
        return await lock(session, *args, **kwargs)

    monkeypatch.setattr(locks, "acquire_family_crypto_lock", cut_lock)
    monkeypatch.setattr(deps, "acquire_family_crypto_lock", cut_lock)
    cut_task = None

    async def cut():
        token = cutting.set(True)
        try:
            await cut_access(pg_client, owner, actor, "membership_cut")
        finally:
            cutting.reset(token)

    async def recording(scope, receive, send):
        async def capture(message):
            nonlocal cut_task
            events.append(dict(message))
            if message["type"] == "http.response.body" and message.get("body") and cut_task is None:
                cut_task = asyncio.create_task(cut())
                await release.wait()
            await send(message)

        await app(scope, receive, capture)

    async def download():
        async with same_devices(pg_client, recording) as client:
            response = await client.get(path, headers=headers)
        assert response.status_code == 200
        if variant != "csv":
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                assert archive.testzip() is None
        else:
            assert response.content.startswith(b"measured_at,metric,value,")

    async def witness():
        await started.wait()
        await pg_race.assert_blocked(pids["cut"], pids["publication"])
        release.set()
        await cut_task

    try:
        await pg_race.run(download, witness)
    finally:
        release.set()
        if cut_task is not None and not cut_task.done():
            cut_task.cancel()
            await asyncio.gather(cut_task, return_exceptions=True)
    assert [e["status"] for e in events if e["type"] == "http.response.start"] == [200]
    async with pg_race.observer() as observer:
        assert (
            await observer.scalar(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(actor.family_id),
                    Membership.user_id == actor.user_id,
                )
            )
            is None
        )
        assert await observer.scalar(
            select(AuditLog.id).where(
                AuditLog.family_id == uuid.UUID(actor.family_id),
                AuditLog.action == AuditAction.bulk_egress_download,
            )
        )


@pytest.mark.parametrize("variant", ["backup", "csv"])
@pytest.mark.parametrize(
    # The first 2FA enable bumps token_version, so the publication recheck answers 401.
    "cut,expected",
    [("membership_cut", 403), ("device_revoke", 401), ("factor_change", 401)],
)
async def test_sync_mid_build_cut_refuses_before_attachment(
    pg_client, pg_race, real_recent_auth_redis, monkeypatch, variant, cut, expected
):
    from app.api import data, measurement

    owner, actor = await actors(pg_client)
    headers = await mint_receipt(pg_client, actor)
    module, name = (
        (data, "create_backup_archive")
        if variant == "backup"
        else (measurement, "build_measurements_csv")
    )
    builder = getattr(module, name)
    spools, events = [], []

    async def build(session, *args, **kwargs):
        result = await builder(session, *args, **kwargs)
        spools.append(result[0] if variant == "backup" else result)
        # Commit the successful real builder's audit before a separately committed cut.
        await session.commit()
        await cut_access(pg_client, owner, actor, cut)
        return result

    monkeypatch.setattr(module, name, build)

    async def recording(scope, receive, send):
        async def capture(message):
            events.append(dict(message))
            await send(message)

        await app(scope, receive, capture)

    async with same_devices(pg_client, recording) as client:
        suffix = "backup" if variant == "backup" else "measurements/export.csv"
        response = await client.get(f"/families/{actor.family_id}/{suffix}", headers=headers)
    assert response.status_code == expected
    assert spools and all(spool.closed for spool in spools)
    starts = [e for e in events if e["type"] == "http.response.start"]
    assert [e["status"] for e in starts] == [expected]
    assert all(b"content-disposition" not in dict(e["headers"]) for e in starts)
    async with pg_race.observer() as observer:
        assert not await observer.scalar(
            select(AuditLog.id).where(
                AuditLog.family_id == uuid.UUID(actor.family_id),
                AuditLog.action == AuditAction.bulk_egress_download,
            )
        )
