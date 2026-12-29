"""Explicit HTTP upload fixtures; the local parser transport is not OS isolation proof."""

from __future__ import annotations

import asyncio
import datetime
import io
import struct
import uuid
import zipfile
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

import httpx
import pytest_asyncio
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.ai_job import AiJob
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.document import Document, DocumentCollection
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.idempotency import IdempotencyKey
from app.models.user import User
from app.services.sessions import revoke_device_chains
from tests.test_api_v1 import PASSWORD, _ctx, _mint

FIXED_NOW = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
_upload_request: ContextVar[object | None] = ContextVar("upload_request", default=None)


def zip_bytes(files: dict[str, bytes], *, codec=zipfile.ZIP_DEFLATED) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=codec) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2026, 10, 16, 12, 0, 0))
            info.compress_type = codec
            archive.writestr(info, data)
    return output.getvalue()


def archive_part(data: bytes) -> tuple[str, bytes, str]:
    return "synthetic.zip", data, "application/zip"


def bad_crc_zip() -> bytes:
    raw = bytearray(zip_bytes({"synthetic.txt": b"original"}, codec=zipfile.ZIP_STORED))
    start = 30 + struct.unpack_from("<H", raw, 26)[0] + struct.unpack_from("<H", raw, 28)[0]
    raw[start] ^= 1
    return bytes(raw)


def unsupported_zip() -> bytes:
    raw = bytearray(zip_bytes({"synthetic.txt": b"original"}))
    struct.pack_into("<H", raw, 8, 99)
    central = raw.index(b"PK\x01\x02")
    struct.pack_into("<H", raw, central + 10, 99)
    return bytes(raw)


def encrypted_zip(password: str = "correct") -> bytes:
    import pyzipper

    output = io.BytesIO()
    with pyzipper.AESZipFile(
        output, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as archive:
        archive.setpassword(password.encode())
        info = archive.zipinfo_cls("synthetic.txt", (2026, 10, 16, 12, 0, 0))
        info.compress_type = pyzipper.ZIP_DEFLATED
        archive.writestr(info, b"synthetic clinical text")
    return output.getvalue()


class UploadHarness:
    def __init__(self, client, sessions, monkeypatch):
        from app.config import get_settings

        self.client, self.sessions, self.monkeypatch = client, sessions, monkeypatch
        self.settings = get_settings()
        self.effects = {"store": 0, "scan": 0, "parse": 0}
        self.jobs: list[tuple] = []
        self.pending: list[QueuedUpload] = []

    async def setup(self):
        from app.api import documents as documents_api
        from app.deps import get_dispatcher
        from app.main import app
        from app.security.tokens import decode_token
        from app.tasks import ArqDispatcher

        self.email = f"upload-{uuid.uuid4().hex}@example.com"
        self.token, family, member = await _ctx(self.client, self.email)
        self.pat = await _mint(self.client, self.token, ["documents:read", "documents:write"])
        logged_in = await self.client.post(
            "/auth/login",
            json={"email": self.email, "password": PASSWORD},
            headers={"X-Device-Id": "upload-harness-device"},
        )
        assert logged_in.status_code == 200, logged_in.text
        self.token = logged_in.json()["access_token"]
        claims = decode_token(self.token, expected_type="access")
        self.family_id, self.member_id = uuid.UUID(family), uuid.UUID(member)
        self.user_id, self.device_id = uuid.UUID(claims["sub"]), uuid.UUID(claims["did"])
        self.session_id = uuid.UUID(claims["sid"])
        async with self.sessions() as session:
            from app.services.api_key import hash_token

            self.pat_id = await session.scalar(
                select(PersonalAccessToken.id).where(
                    PersonalAccessToken.token_hash == hash_token(self.pat)
                )
            )

        original_store = documents_api.store_documents

        async def store(*args, **kwargs):
            self.effects["store"] += 1
            return await original_store(*args, **kwargs)

        harness = self

        class Pool:
            async def enqueue_job(self, name, *args, **kwargs):
                harness.jobs.append((name, args))
                if name == "scan_file_job":
                    harness.effects["scan"] += 1
                elif name == "ai_queue_wake":
                    harness.effects["parse"] += 1

        dispatcher = ArqDispatcher(Pool())
        app.dependency_overrides[get_dispatcher] = lambda: dispatcher
        self.monkeypatch.setattr(app.state, "dispatcher", dispatcher, raising=False)
        self.monkeypatch.setattr(documents_api, "store_documents", store)

    def headers(self, entry="session"):
        return {"Authorization": "Bearer " + (self.pat if entry == "pat" else self.token)}

    async def upload(self, part, *, entry="session", password=None):
        data = {"member_id": str(self.member_id)}
        if password is not None:
            data["password"] = password
        path = "/api/v1/documents" if entry == "pat" else f"/families/{self.family_id}/documents"
        if entry.startswith("health_"):
            path = f"/families/{self.family_id}/measurements/import" + (
                "/preview" if entry == "health_preview" else ""
            )
            if entry == "health_legacy" and getattr(self, "health_source_id", None):
                data["source_id"] = str(self.health_source_id)
        if entry == "route":
            path = f"/families/{self.family_id}/workout-sessions/import"
        return await self.client.post(
            path,
            headers={**self.headers(entry), "Idempotency-Key": uuid.uuid4().hex},
            data=data,
            files={"file": part},
        )

    async def collection(self, parts):
        return await self.client.post(
            f"/families/{self.family_id}/collections",
            headers=self.headers(),
            data={"member_id": str(self.member_id), "name": "synthetic study"},
            files=[("files", part) for part in parts],
        )

    async def stored_snapshot(self):
        """Upload-domain state only, read independently of request identity maps. A refused
        upload keeps its ``key_unwrap`` entry, so those are left out
        (``test_upload_that_ends_early_keeps_its_key_use_entry``)."""
        async with self.sessions() as session:
            documents = tuple(
                (
                    await session.execute(
                        select(
                            Document.id,
                            Document.storage_backend,
                            Document.storage_ref,
                            Document.content_ciphertext,
                            Document.scan_status,
                            Document.parse_status,
                        )
                        .where(Document.family_id == self.family_id)
                        .order_by(Document.id)
                    )
                ).all()
            )
            collections = tuple(
                (
                    await session.execute(
                        select(DocumentCollection.id).where(
                            DocumentCollection.family_id == self.family_id
                        )
                    )
                ).scalars()
            )
            jobs = tuple(
                (
                    await session.execute(select(AiJob.id).where(AiJob.family_id == self.family_id))
                ).scalars()
            )
            receipts = tuple(
                (
                    await session.execute(
                        select(IdempotencyKey.id).where(IdempotencyKey.user_id == self.user_id)
                    )
                ).scalars()
            )
            audits = tuple(
                (
                    await session.execute(
                        select(AuditLog.id, AuditLog.action)
                        .where(
                            AuditLog.family_id == self.family_id,
                            AuditLog.action != AuditAction.key_unwrap,
                        )
                        .order_by(AuditLog.id)
                    )
                ).all()
            )
        refs = ()
        if self.settings.blob_backend == "fs":
            root = Path(self.settings.blob_fs_root)
            refs = tuple(
                sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())
            )
        return documents, collections, jobs, receipts, audits, refs, tuple(self.jobs)

    def effect_counts(self):
        return self.effects.copy()

    async def revoke_authority(self, entry, change):
        async with self.sessions() as session:
            if change == "token_version":
                await session.execute(
                    update(User).where(User.id == self.user_id).values(token_version=1)
                )
            elif change in {"user_inactive", "user_demo"}:
                values = {"is_active": False} if change == "user_inactive" else {"is_demo": True}
                await session.execute(update(User).where(User.id == self.user_id).values(**values))
            elif change == "device_revoked":
                await session.execute(
                    update(UserDevice)
                    .where(UserDevice.id == self.device_id)
                    .values(revoked_at=FIXED_NOW)
                )
            elif change == "device_signed_out_and_in":
                await revoke_device_chains(
                    session,
                    user_id=self.user_id,
                    device_id=self.device_id,
                    now=datetime.datetime.now(datetime.UTC),
                    reason="device_revoked",
                )
                await session.execute(
                    update(UserDevice)
                    .where(UserDevice.id == self.device_id)
                    .values(revoked_at=None)
                )
            elif change == "role_downgraded":
                await session.execute(
                    update(Membership)
                    .where(
                        Membership.family_id == self.family_id, Membership.user_id == self.user_id
                    )
                    .values(role=Role.viewer)
                )
            elif change == "membership_removed":
                await session.execute(
                    delete(Membership).where(
                        Membership.family_id == self.family_id, Membership.user_id == self.user_id
                    )
                )
            elif change == "member_removed":
                await session.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == self.member_id)
                    .values(erasure_requested_at=FIXED_NOW)
                )
            elif change == "member_deleted":
                await session.execute(delete(FamilyMember).where(FamilyMember.id == self.member_id))
            elif change == "member_family_changed":
                other = Family(name="synthetic destination")
                session.add(other)
                await session.flush()
                await session.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == self.member_id)
                    .values(family_id=other.id)
                )
            elif change in {"pat_family_changed", "pat_owner_changed"}:
                if change == "pat_family_changed":
                    replacement = Family(name="synthetic replacement binding")
                    session.add(replacement)
                    await session.flush()
                    values = {"family_id": replacement.id}
                else:
                    replacement = User(
                        email=f"replacement-{uuid.uuid4().hex}@example.com",
                        password_hash="unused synthetic hash",
                        display_name="synthetic replacement owner",
                    )
                    session.add(replacement)
                    await session.flush()
                    values = {"user_id": replacement.id}
                await session.execute(
                    update(PersonalAccessToken)
                    .where(PersonalAccessToken.id == self.pat_id)
                    .values(**values)
                )
            else:
                changes = {
                    "pat_revoked": {"revoked_at": FIXED_NOW},
                    "pat_expired": {"expires_at": FIXED_NOW},
                    "scope_removed": {"scopes": ["documents:read"]},
                    "read_only": {"read_only": True},
                }
                await session.execute(
                    update(PersonalAccessToken)
                    .where(PersonalAccessToken.id == self.pat_id)
                    .values(**changes[change])
                )
            await session.commit()


class QueuedUpload:
    def __init__(self, harness, blocker):
        self.harness, self.blocker = harness, blocker
        self.balance = 0
        self.session = None
        self.read_calls = 0
        self.task = None
        self.storage_lock_requested = asyncio.Event()
        self.storage_pid = None
        self.parser_jobs_at_storage = None

    @property
    def connection_balance(self):
        return self.balance

    @property
    def session_in_transaction(self):
        assert self.session is not None, "upload did not use the attributed request session"
        return self.session.in_transaction()

    async def finish(self):
        await self.blocker.close()
        try:
            async with asyncio.timeout(5):
                return await self.task
        finally:
            await self.cancel()

    async def cancel(self):
        await self.blocker.close()
        if self.task is not None:
            if not self.task.done():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


class PgUploadHarness(UploadHarness):
    async def queue_upload(self, entry):
        blocker = await self.broker.state.scheduler.reserve(self.family_id)
        pending = QueuedUpload(self, blocker)
        self.pending.append(pending)
        self.queue_arrived.clear()

        async def run():
            token = _upload_request.set(pending)
            try:
                part = ("synthetic.txt", b"synthetic clinical text", "text/plain")
                if entry.startswith("health_"):
                    part = ("opaque", b"metric,value,date\nweight,80,2026-10-16\n", "text/csv")
                if entry == "route":
                    from tests.test_workout_route import _GPX

                    part = ("opaque.bin", _GPX, "application/octet-stream")
                return await (
                    self.collection([part])
                    if entry == "collection"
                    else self.upload(part, entry=entry)
                )
            finally:
                _upload_request.reset(token)

        pending.task = asyncio.create_task(run())
        arrived = asyncio.create_task(self.queue_arrived.wait())
        try:
            async with asyncio.timeout(5):
                done, _ = await asyncio.wait(
                    (pending.task, arrived), return_when=asyncio.FIRST_COMPLETED
                )
                assert arrived in done, (
                    "HTTP upload completed without entering the real broker queue"
                )
        except BaseException:
            await pending.cancel()
            raise
        finally:
            arrived.cancel()
            await asyncio.gather(arrived, return_exceptions=True)
        return pending

    async def unrelated_request(self):
        async with asyncio.timeout(5):
            return await self.client.get("/me", headers=self.headers())


@pytest_asyncio.fixture
async def upload_harness(client, monkeypatch):
    import app.db as db

    harness = UploadHarness(client, db.SessionLocal, monkeypatch)
    await harness.setup()
    yield harness


@pytest_asyncio.fixture
async def pg_upload_harness(pg_race, monkeypatch, memory_auth_policy):
    engine = create_async_engine(pg_race.engine.url, pool_size=1, max_overflow=0, pool_timeout=5)
    requests = async_sessionmaker(engine, expire_on_commit=False)
    observers = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    try:
        async with _queued_upload_harness(requests, observers, monkeypatch, pg_race) as harness:
            yield harness
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def sqlite_queued_upload_harness(client, monkeypatch):
    import app.db as db

    async with _queued_upload_harness(db.SessionLocal, db.SessionLocal, monkeypatch) as harness:
        yield harness


@asynccontextmanager
async def _queued_upload_harness(requests, observers, monkeypatch, pg_race=None):
    import app.db as db
    from app.api import documents as document_api
    from app.api import exercise as exercise_api
    from app.api.v1 import api_v1
    from app.db import get_session
    from app.main import app
    from app.models.feature_flag import FeatureFlag
    from app.services import parser_client
    from parser_runner.main import create_app
    from parser_runner.scheduler import Scheduler
    from tests.conftest import _client_transport
    from tests.parser_runner_helpers import LocalContractRuntime

    engine = requests.kw["bind"]
    active_sessions = observers
    arrived = asyncio.Event()

    class ObservedScheduler(Scheduler):
        def _drain(self):
            super()._drain()
            if self.snapshot().pending:
                arrived.set()

    broker = create_app(runtime=LocalContractRuntime(), token="t" * 32)
    broker.state.scheduler = ObservedScheduler()
    parser = parser_client.ParserClient(
        "http://parser-unit", "t" * 32, transport=httpx.ASGITransport(app=broker)
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: parser)
    monkeypatch.setattr(db, "SessionLocal", observers)
    original_overrides = app.dependency_overrides.copy()
    original_v1_overrides = api_v1.dependency_overrides.copy()

    async def override():
        async with active_sessions() as session:
            pending = _upload_request.get()
            if pending is not None:
                pending.session = session
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    def checkout(connection, record, proxy):
        pending = _upload_request.get()
        record.info["upload_owner"] = pending
        if pending is not None:
            pending.balance += 1

    def checkin(connection, record):
        pending = record.info.pop("upload_owner", None)
        if pending is not None:
            pending.balance -= 1

    event.listen(engine.sync_engine, "checkout", checkout)
    event.listen(engine.sync_engine, "checkin", checkin)
    original_read = document_api._read_capped
    original_lock = document_api.lock_source_egress_families

    async def read(*args, **kwargs):
        pending = _upload_request.get()
        if pending is not None:
            pending.read_calls += 1
        return await original_read(*args, **kwargs)

    monkeypatch.setattr(document_api, "_read_capped", read)
    monkeypatch.setattr(exercise_api, "read_capped", read)

    async def lock(session, *args, **kwargs):
        pending = _upload_request.get()
        if pending is not None:
            pending.storage_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            pending.parser_jobs_at_storage = broker.state.scheduler.snapshot().active
            pending.storage_lock_requested.set()
        return await original_lock(session, *args, **kwargs)

    monkeypatch.setattr(document_api, "lock_source_egress_families", lock)
    app.dependency_overrides[get_session] = override
    api_v1.dependency_overrides[get_session] = override
    harness = None
    flag_prepared = False
    original_flag = None
    try:
        async with broker.router.lifespan_context(broker):
            async with httpx.AsyncClient(
                transport=_client_transport(), base_url="http://test"
            ) as client:
                harness = PgUploadHarness(client, observers, monkeypatch)
                harness.broker, harness.queue_arrived, harness.pg_race = broker, arrived, pg_race
                await harness.setup()
                # PG scenarios share persistent operator settings. Each queued-upload
                # scenario starts enabled and restores any flag mutation on teardown.
                async with observers() as session:
                    flag = await session.scalar(
                        select(FeatureFlag).where(FeatureFlag.key == "integration_file_import")
                    )
                    if flag is None:
                        session.add(
                            FeatureFlag(
                                key="integration_file_import", default_enabled=True, rules={}
                            )
                        )
                    else:
                        original_flag = (flag.default_enabled, flag.rules)
                        flag.default_enabled, flag.rules = True, {}
                    await session.commit()
                    flag_prepared = True
                active_sessions = requests
                try:
                    yield harness
                finally:
                    for pending in harness.pending:
                        await pending.cancel()
    finally:
        if harness is not None:
            for pending in harness.pending:
                await pending.cancel()
        if flag_prepared:
            async with observers() as session:
                flag = await session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "integration_file_import")
                )
                if original_flag is None:
                    await session.delete(flag)
                else:
                    flag.default_enabled, flag.rules = original_flag
                await session.commit()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        api_v1.dependency_overrides.clear()
        api_v1.dependency_overrides.update(original_v1_overrides)
        event.remove(engine.sync_engine, "checkout", checkout)
        event.remove(engine.sync_engine, "checkin", checkin)
