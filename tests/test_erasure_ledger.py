from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import stat
import threading
import uuid
import zipfile

import pytest

from tests.ledger_index_cases import ConditionalS3Client
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import restore_in_scope
from tests.test_scaling_blobstore import _FakeS3Client


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    return tmp_path


async def _recover():
    """A refused startup committed the ledger verification fence: recover the way
    the worker and ``reapply-erasures`` do, and return the replay summary."""
    from app.services.erasure.ledger_index import LEDGER_VERIFICATION_SENTINEL
    from app.services.erasure.restore import recovery_scope, resume_restore_replays

    summaries = {}
    async with recovery_scope():
        await resume_restore_replays(summaries=summaries)
    return summaries[LEDGER_VERIFICATION_SENTINEL]


async def _adopt_database_history():
    """Request rows inserted directly (no mirror, no outbox effect) beside an empty ledger
    are what a lost ledger looks like: adopt them the operator's way."""
    from app.services.erasure.ledger_index import verify_until_settled

    assert (await verify_until_settled(initialize=True)).complete


def _legacy(ledger_dir):
    return sorted((ledger_dir / "erasure-ledger").glob("*.json"))


async def _rebind_index_cache():
    """Forget the database-local index cache (as a fresh database would)."""
    from sqlalchemy import text

    import app.db as _db

    async with _db.SessionLocal() as session:
        await session.execute(text("DELETE FROM erasure_ledger_checkpoints"))
        await session.execute(text("DELETE FROM erasure_ledger_entries"))
        await session.commit()


async def _request(session):
    from app.models.erasure import ErasureRequest

    now = datetime.datetime.now(datetime.UTC)
    req = ErasureRequest(
        scope="family",
        target_family_id=uuid.uuid4(),
        requested_via="self",
        next_attempt_at=now,
        accepted_at=now,
    )
    session.add(req)
    await session.flush()
    return req


@pytest.mark.parametrize("scope", ["family", "person", "login"])
def test_ledger_entry_contains_only_ids_scope_and_acceptance_timestamp(scope):
    from app.models.erasure import ErasureRequest
    from app.services.erasure.ledger import ledger_entry

    request_id, family_id, member_id, user_id = (uuid.uuid4() for _ in range(4))
    accepted_at = datetime.datetime(2026, 10, 4, 10, tzinfo=datetime.UTC)
    req = ErasureRequest(
        id=request_id,
        scope=scope,
        target_family_id=family_id if scope != "login" else None,
        target_member_id=member_id if scope == "person" else None,
        target_user_id=user_id if scope != "family" else None,
        requested_by=uuid.uuid4(),
        requested_via="self",
        options={"stays": "nothing"},
        accepted_at=accepted_at,
        next_attempt_at=accepted_at,
    )
    assert ledger_entry(req) == {
        "request_id": str(request_id),
        "scope": scope,
        "target_family_id": str(family_id) if scope != "login" else None,
        "target_member_id": str(member_id) if scope == "person" else None,
        "target_user_id": str(user_id) if scope != "family" else None,
        "accepted_at": "2026-10-04T10:00:00+00:00",
        **({"stays": "nothing"} if scope == "person" else {}),
    }


@pytest.mark.asyncio
async def test_mirror_round_trip_in_ledger_dir(client, ledger_dir):
    from app.services.erasure.ledger import read_mirror, write_mirror

    entry = {
        "request_id": str(uuid.uuid4()),
        "scope": "family",
        "target_family_id": str(uuid.uuid4()),
        "target_member_id": None,
        "target_user_id": None,
        "accepted_at": "2026-10-04T10:00:00+00:00",
    }
    await write_mirror(entry)
    await write_mirror(entry)  # idempotent overwrite
    assert await read_mirror() == [entry]
    assert len(_legacy(ledger_dir)) == 1  # the index pages live under their own prefix


@pytest.mark.asyncio
async def test_read_mirror_ignores_unfinished_fs_atomic_writes(client, ledger_dir):
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.ledger import read_mirror, write_mirror

    entry = {
        "request_id": str(uuid.uuid4()),
        "scope": "family",
        "target_family_id": str(uuid.uuid4()),
        "target_member_id": None,
        "target_user_id": None,
        "accepted_at": "2026-10-04T10:00:00+00:00",
    }
    await write_mirror(entry)
    store = FsBlobStore(str(ledger_dir))
    await store.put(f"erasure-ledger/{entry['request_id']}.json.tmp", b"{")
    assert await read_mirror() == [entry]


@pytest.mark.asyncio
async def test_missing_from_db_lists_mirror_only_entries(client, ledger_dir):
    import app.db as _db
    from app.services.erasure.ledger import missing_from_db, write_mirror

    rid = str(uuid.uuid4())
    await write_mirror(
        {
            "request_id": rid,
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
    )
    async with _db.SessionLocal() as session:
        missing = await missing_from_db(session)
    assert [m["request_id"] for m in missing] == [rid]


@pytest.mark.asyncio
async def test_missing_from_db_ignores_known_requests_not_matching_targets(client, ledger_dir):
    import app.db as _db
    from app.services.erasure.ledger import missing_from_db, write_mirror

    async with _db.SessionLocal() as session:
        req = await _request(session)
        entry = {
            "request_id": str(req.id),
            "scope": "family",
            "target_family_id": str(req.target_family_id),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": req.accepted_at.isoformat(),
        }
        await session.commit()
    await write_mirror(entry)
    missing_entry = {**entry, "request_id": str(uuid.uuid4())}
    await write_mirror(missing_entry)
    async with _db.SessionLocal() as session:
        assert await missing_from_db(session) == [missing_entry]


@pytest.mark.asyncio
async def test_empty_mirror_and_database_reconciliation(client, ledger_dir):
    import app.db as _db
    from app.services.erasure.ledger import missing_from_db, read_mirror

    assert await read_mirror() == []
    async with _db.SessionLocal() as session:
        assert await missing_from_db(session) == []


@pytest.mark.asyncio
async def test_reapply_preserves_history_for_an_already_deleted_login(client, ledger_dir):
    import app.db as db
    from app.models.erasure import ErasureRequest
    from app.services.erasure.ledger import reapply_erasures, write_mirror

    request_id, user_id = uuid.uuid4(), uuid.uuid4()
    await write_mirror(
        {
            "request_id": str(request_id),
            "scope": "login",
            "target_family_id": None,
            "target_member_id": None,
            "target_user_id": str(user_id),
            "accepted_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
    )
    assert (await reapply_erasures()).inserted == 1
    async with db.SessionLocal() as session:
        history = await session.get(ErasureRequest, request_id)
        assert history is not None and history.status == "completed"
        assert history.target_user_id == user_id
    assert (await reapply_erasures()).inserted == 0


@pytest.mark.asyncio
async def test_fs_blob_backend_uses_blob_store_prefix(client, tmp_path, monkeypatch):
    from app.config import get_settings
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import ledger

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(ledger, "get_blob_store", lambda: store)
    rid = uuid.uuid4()
    entry = {
        "request_id": str(rid),
        "scope": "login",
        "target_family_id": None,
        "target_member_id": None,
        "target_user_id": str(uuid.uuid4()),
        "accepted_at": "2026-10-04T10:00:00+00:00",
    }
    await ledger.write_mirror(entry)
    assert await store.list_refs(ledger.LEDGER_PREFIX) == [f"erasure-ledger/{rid}.json"]
    assert await ledger.read_mirror() == [entry]


@pytest.mark.asyncio
async def test_mirror_follows_current_fs_backend_configuration(client, tmp_path, monkeypatch):
    from app.config import get_settings
    from app.services.erasure import ledger

    def entry(rid):
        return {
            "request_id": str(rid),
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": "2026-10-04T10:00:00+00:00",
        }

    fallback, current = uuid.uuid4(), uuid.uuid4()
    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "db")
    monkeypatch.setattr(settings, "erasure_ledger_dir", str(tmp_path / "fallback"))
    await ledger.write_mirror(entry(fallback))
    # A different store is a different ledger: switching storage needs its own history.
    await _rebind_index_cache()
    monkeypatch.setattr(settings, "blob_backend", "fs")
    monkeypatch.setattr(settings, "blob_fs_root", str(tmp_path / "blobs"))
    await ledger.write_mirror(entry(current))
    assert [e["request_id"] for e in await ledger.read_mirror()] == [str(current)]
    assert (tmp_path / "blobs" / "erasure-ledger" / f"{current}.json").is_file()
    assert (tmp_path / "fallback" / "erasure-ledger" / f"{fallback}.json").is_file()


@pytest.mark.asyncio
async def test_fs_list_refs_walks_only_prefix_files_and_sorts(tmp_path):
    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path))
    assert await store.list_refs("erasure-ledger/") == []
    for ref in ("erasure-ledger/z.json", "erasure-ledger/nested/a.json", "other/b.json"):
        await store.put(ref, b"{}")
    (tmp_path / "erasure-ledger" / "empty").mkdir()
    assert await store.list_refs("erasure-ledger/") == [
        "erasure-ledger/nested/a.json",
        "erasure-ledger/z.json",
    ]


@pytest.mark.asyncio
async def test_fs_list_refs_rejects_existing_file_as_prefix(tmp_path):
    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path))
    await store.put("erasure-ledger", b"{}")
    with pytest.raises(NotADirectoryError):
        await store.list_refs("erasure-ledger/")


@pytest.mark.asyncio
async def test_missing_from_db_propagates_unreadable_ledger_directory(
    client, ledger_dir, monkeypatch
):
    import app.db as _db
    from app.services.erasure.ledger import missing_from_db, write_mirror

    entry = {
        "request_id": str(uuid.uuid4()),
        "scope": "family",
        "target_family_id": str(uuid.uuid4()),
        "target_member_id": None,
        "target_user_id": None,
        "accepted_at": "2026-10-04T10:00:00+00:00",
    }
    await write_mirror(entry)
    async with _db.SessionLocal() as session:
        assert await missing_from_db(session) == [entry]

    directory = ledger_dir / "erasure-ledger"
    original_mode = stat.S_IMODE(directory.stat().st_mode)
    real_scandir = os.scandir

    def denied_scandir(path):
        if os.fspath(path) == str(directory):
            raise PermissionError("ledger enumeration denied")
        return real_scandir(path)

    try:
        directory.chmod(original_mode & ~(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH))
        with monkeypatch.context() as patch:
            if os.geteuid() == 0:
                patch.setattr(os, "scandir", denied_scandir)
            async with _db.SessionLocal() as session:
                with pytest.raises(PermissionError):
                    await missing_from_db(session)
    finally:
        directory.chmod(original_mode)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [PermissionError, OSError, FileNotFoundError])
async def test_read_mirror_propagates_nested_enumeration_errors(
    ledger_dir, monkeypatch, error_type
):
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.ledger import read_mirror

    await FsBlobStore(str(ledger_dir)).put("erasure-ledger/nested/completed.json", b"{}")
    directory = ledger_dir / "erasure-ledger" / "nested"
    real_scandir = os.scandir

    def failed_scandir(path):
        if os.fspath(path) == str(directory):
            raise error_type("ledger enumeration failed")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failed_scandir)
    with pytest.raises(error_type):
        await read_mirror()


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["../escape", "/absolute", "..\\escape"])
async def test_fs_list_refs_rejects_path_traversal(tmp_path, prefix):
    from app.services.blobstore import FsBlobStore

    with pytest.raises(ValueError):
        await FsBlobStore(str(tmp_path)).list_refs(prefix)


class _PaginatedS3Client(_FakeS3Client):
    def __init__(self):
        super().__init__()
        self.event_loop_thread = threading.get_ident()

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        assert threading.get_ident() != self.event_loop_thread
        return self

    def paginate(self, *, Bucket, Prefix):  # noqa: N803
        assert Bucket == "ledger-bucket"
        assert Prefix == "erasure-ledger/"
        assert threading.get_ident() != self.event_loop_thread
        yield {}  # Empty pages have no Contents key.
        for bucket, key in sorted(self.objects, reverse=True):
            if bucket == Bucket and key.startswith(Prefix):
                yield {"Contents": [{"Key": key}]}


@pytest.mark.asyncio
async def test_s3_list_refs_paginates_prefix_and_sorts_off_event_loop():
    from app.services.blobstore import S3BlobStore

    client = _PaginatedS3Client()
    store = S3BlobStore(bucket="ledger-bucket", client=client)
    assert await store.list_refs("erasure-ledger/") == []
    for ref in ("erasure-ledger/z.json", "erasure-ledger/a.json", "other/b.json"):
        await store.put(ref, b"{}")
    client.put_object(Bucket="other-bucket", Key="erasure-ledger/wrong.json", Body=b"{}")
    assert await store.list_refs("erasure-ledger/") == [
        "erasure-ledger/a.json",
        "erasure-ledger/z.json",
    ]


@pytest.mark.asyncio
async def test_s3_mirror_round_trip(client, monkeypatch):
    from app.config import get_settings
    from app.services.blobstore import S3BlobStore
    from app.services.erasure import ledger

    class _Listing(ConditionalS3Client):
        def get_paginator(self, operation):
            return self

        def paginate(self, *, Bucket, Prefix):  # noqa: N803
            yield self.list_objects_v2(Prefix=Prefix)

    s3 = _Listing()
    store = S3BlobStore(bucket="ledger-bucket", client=s3)
    monkeypatch.setattr(get_settings(), "blob_backend", "s3")
    monkeypatch.setattr(ledger, "get_blob_store", lambda: store)
    entry = {
        "request_id": str(uuid.uuid4()),
        "scope": "family",
        "target_family_id": str(uuid.uuid4()),
        "target_member_id": None,
        "target_user_id": None,
        "accepted_at": "2026-10-04T10:00:00+00:00",
    }
    await ledger.write_mirror(entry)
    await ledger.write_mirror(entry)
    assert await ledger.read_mirror() == [entry]
    assert [k for k in s3.objects if k.startswith("erasure-ledger/")] == [
        f"erasure-ledger/{entry['request_id']}.json"
    ]
    assert "erasure-ledger-index/pages/00000000000000000001.json" in s3.objects
    assert "erasure-ledger-index/pages/00000000000000000002.json" not in s3.objects


@pytest.mark.asyncio
async def test_db_list_refs_is_unsupported():
    from app.services.blobstore import DbBlobStore

    with pytest.raises(NotImplementedError):
        await DbBlobStore().list_refs("erasure-ledger/")


@pytest.mark.asyncio
async def test_real_ledger_mirror_side_effect_writes_object(client, ledger_dir):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox
    from app.services.erasure.ledger import read_mirror

    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(session, req.id, "ledger_mirror", {})
        await session.commit()
        request_id, effect_id, family_id = req.id, effect.id, req.target_family_id
    assert await outbox.run_due_side_effects() == 1
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is not None
        assert row.attempts == 0 and row.last_error is None
        assert row.payload == {}
        req = await session.get(type(req), request_id)
        expected = {
            "request_id": str(request_id),
            "scope": "family",
            "target_family_id": str(family_id),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": req.accepted_at.isoformat(),
        }
    assert await read_mirror() == [expected]
    path = ledger_dir / "erasure-ledger" / f"{request_id}.json"
    assert json.loads(path.read_bytes()) == expected
    assert await outbox.run_due_side_effects() == 0


@pytest.mark.asyncio
async def test_reapply_reerases_a_restored_family_and_is_idempotent(
    client, ledger_dir, monkeypatch
):
    from sqlalchemy import delete, func, select

    from app import db
    from app.backup.archive import restore_backup_zip
    from app.models.audit import AuditAction, AuditLog
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.models.family import Family, FamilyMember
    from app.models.family_key import FamilyKey
    from app.models.record import MedicalRecord
    from app.security.principal import Principal
    from app.services.erasure import guard
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.ledger import ReapplySummary, read_mirror, reapply_erasures
    from tests.erasure_helpers import _backup_then_erase

    unit_id, zip_bytes, code = await _backup_then_erase(client, "reapply@example.com")
    family_id = uuid.UUID(unit_id)
    entries = await read_mirror()
    assert len(entries) == 1 and entries[0]["target_family_id"] == unit_id
    entry = entries[0]
    async with db.SessionLocal() as session:
        assert await session.get(Family, family_id) is None
        await session.execute(delete(ErasureSideEffect))
        await session.execute(delete(ErasureRequest))
        await session.commit()

    async def no_family_erasure(session, family_id):
        return None

    # Simulate an older database restore, without disabling the real restore guard permanently.
    with monkeypatch.context() as patch:
        patch.setattr(guard, "find_family_erasure", no_family_erasure)
        async with db.SessionLocal() as session:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
                assert (
                    await restore_in_scope(
                        restore_backup_zip, session, archive, code, Principal.worker("restore")
                    )
                    == family_id
                )
            await session.commit()
    # Ordinary sessions refuse while the restored generation is pending; the
    # restored rows are observed through a plain session, and replay runs as recovery.
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.services.erasure.restore import RestoreReplayPendingError, recovery_scope
    from tests.restore_helpers import replay_restored

    with pytest.raises(RestoreReplayPendingError):
        async with db.SessionLocal() as session:
            await session.get(Family, family_id)
    async with async_sessionmaker(db.SessionLocal.kw["bind"])() as session:
        assert await session.get(Family, family_id) is not None
        assert (
            await session.execute(select(FamilyKey).where(FamilyKey.family_id == family_id))
        ).scalar_one() is not None
        assert (
            await session.execute(
                select(func.count())
                .select_from(MedicalRecord)
                .where(MedicalRecord.family_id == family_id)
            )
        ).scalar_one() == 1

    async with recovery_scope():
        summary = await reapply_erasures()
    assert summary == ReapplySummary(1, 1, 0, 0)
    assert await replay_restored() == 1
    assert await run_due_erasures() == 0  # Reapply already completed the sweep synchronously.
    async with db.SessionLocal() as session:
        for model in (Family, FamilyKey, FamilyMember, MedicalRecord):
            column = model.id if model is Family else model.family_id
            assert (
                await session.execute(
                    select(func.count()).select_from(model).where(column == family_id)
                )
            ).scalar_one() == 0
        history = await session.get(ErasureRequest, uuid.UUID(entry["request_id"]))
        assert history.status == "completed" and history.requested_via == "reapply"
        assert history.requested_by is None and history.options == {}
        assert history.accepted_at.replace(tzinfo=datetime.UTC) == datetime.datetime.fromisoformat(
            entry["accepted_at"]
        ).replace(tzinfo=datetime.UTC)
        assert history.completed_at == history.accepted_at
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        assert len(requests) == 2
        replay = next(req for req in requests if req.id != history.id)
        assert replay.status == "completed" and replay.requested_via == "reapply"
        assert replay.target_family_id == family_id and replay.requested_by is None
        audits = list(
            (
                await session.execute(select(AuditLog).where(AuditLog.resource == str(replay.id)))
            ).scalars()
        )
        assert {row.action for row in audits} == {
            AuditAction.erasure_accept,
            AuditAction.erasure_complete,
        }
        assert all(row.actor_id == "reapply" for row in audits)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)
    async with db.SessionLocal() as session:
        assert (
            await session.execute(select(func.count()).select_from(ErasureRequest))
        ).scalar_one() == 2


@pytest.mark.asyncio
async def test_reapply_does_not_recut_database_history_without_a_restore(client, ledger_dir):
    from sqlalchemy import select

    from app import db
    from app.models.family import Family
    from app.services.erasure.ledger import ReapplySummary, reapply_erasures

    async with db.SessionLocal() as session:
        req = await _request(session)
        req.status = "completed"
        req.completed_at = req.accepted_at
        session.add(Family(id=req.target_family_id, name="Restored"))
        await session.commit()
        family_id = req.target_family_id
    await _adopt_database_history()
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)
    async with db.SessionLocal() as session:
        assert (
            await session.execute(select(Family.id).where(Family.id == family_id))
        ).scalar_one_or_none() == family_id
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)


@pytest.mark.asyncio
async def test_reapply_drains_more_than_one_engine_batch_and_deduplicates_targets(
    client, ledger_dir
):
    from sqlalchemy import delete, func, select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family
    from app.services.erasure.ledger import (
        ReapplySummary,
        ledger_entry,
        reapply_erasures,
        write_mirror,
    )

    async with db.SessionLocal() as session:
        family_ids = set()
        for _ in range(21):
            req = await _request(session)
            req.status, req.completed_at = "completed", req.accepted_at
            session.add(Family(id=req.target_family_id, name="Restored"))
            family_ids.add(req.target_family_id)
            await write_mirror(ledger_entry(req))
        duplicate = await _request(session)
        duplicate.status, duplicate.completed_at = "completed", duplicate.accepted_at
        duplicate.target_family_id = req.target_family_id
        await write_mirror(ledger_entry(duplicate))
        await session.execute(delete(ErasureRequest))
        await session.commit()
    assert await reapply_erasures() == ReapplySummary(22, 21, 0, 0)
    async with db.SessionLocal() as session:
        assert (
            await session.execute(select(Family.id).where(Family.id.in_(family_ids)))
        ).scalars().all() == []
        assert (
            await session.execute(
                select(func.count())
                .select_from(ErasureRequest)
                .where(
                    ErasureRequest.requested_via == "reapply", ErasureRequest.status == "completed"
                )
            )
        ).scalar_one() == 43


@pytest.mark.asyncio
async def test_reapply_continues_after_a_batch_with_no_completions(client, ledger_dir, monkeypatch):
    from sqlalchemy import delete, select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family
    from app.services.erasure import engine
    from app.services.erasure.ledger import ledger_entry, reapply_erasures, write_mirror

    async with db.SessionLocal() as session:
        for _ in range(21):
            req = await _request(session)
            req.status, req.completed_at = "completed", req.accepted_at
            session.add(Family(id=req.target_family_id, name="Restored"))
            await write_mirror(ledger_entry(req))
        await session.execute(delete(ErasureRequest))
        await session.commit()
        last_family_id = req.target_family_id
    execute = engine.execute_request

    async def fail_first_batch(session, req):
        if req.target_family_id != last_family_id:
            raise OSError("temporary sweep failure")
        return await execute(session, req)

    monkeypatch.setattr(engine, "execute_request", fail_first_batch)
    assert (await reapply_erasures()).families == 21
    async with db.SessionLocal() as session:
        assert await session.get(Family, last_family_id) is None
        statuses = list(
            (
                await session.execute(
                    select(ErasureRequest.status).where(ErasureRequest.requested_via == "reapply")
                )
            ).scalars()
        )
        assert statuses.count("completed") == 22 and statuses.count("retrying") == 20


@pytest.mark.asyncio
@pytest.mark.parametrize("scope,shared", [("person", True), ("login", False), ("login", True)])
async def test_reapply_reerases_restored_person_and_login_and_is_idempotent(
    client, ledger_dir, caplog, scope, shared, *, mail
):
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family, FamilyMember, Membership
    from app.models.record import MedicalRecord
    from app.models.user import User
    from app.services.erasure.ledger import (
        ReapplySummary,
        missing_from_db,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _add_co_member, _add_record, _auth, _ctx

    # An older DB contains the target again, but none of its erasure history.
    owner_token, family_id = await _ctx(client, "restored-owner@example.com")
    fid = uuid.UUID(family_id)
    if shared:
        token = await _add_co_member(
            client, owner_token, family_id, "restored-subject@example.com", mail=mail
        )
        uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        async with db.SessionLocal() as session:
            member = FamilyMember(family_id=fid, user_id=uid, display_name="Subject")
            session.add(member)
            await session.flush()
            mid = member.id
            await session.commit()
    else:
        uid = uuid.UUID((await client.get("/me", headers=_auth(owner_token))).json()["id"])
        async with db.SessionLocal() as session:
            mid = (
                await session.execute(
                    select(FamilyMember.id).where(
                        FamilyMember.family_id == fid, FamilyMember.user_id == uid
                    )
                )
            ).scalar_one()
    record = await _add_record(client, owner_token, family_id, str(mid), "Restored condition")
    rid, request_id = uuid.UUID(record["id"]), uuid.uuid4()
    await write_mirror(
        {
            "request_id": str(request_id),
            "scope": scope,
            "target_family_id": family_id if scope == "person" else None,
            "target_member_id": str(mid) if scope == "person" else None,
            "target_user_id": str(uid),
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )
    with pytest.raises(RuntimeError, match="reapply-erasures"):
        await startup_guard(production=True)
    caplog.clear()
    summary = await _recover()
    assert summary == ReapplySummary(1, 0, int(scope == "person"), int(scope == "login"))
    assert "unhandled" not in caplog.text
    assert "restored-subject@example.com" not in caplog.text
    async with db.SessionLocal() as session:
        assert await missing_from_db(session) == []
        history = await session.get(ErasureRequest, request_id)
        assert history.status == "completed" and history.requested_by is None
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        assert all(req.status == "completed" and req.requested_by is None for req in requests)
        replay = next(req for req in requests if req.id != request_id and req.scope == scope)
        assert replay.requested_via == "reapply"
        assert replay.target_user_id == uid
        if scope == "person":
            assert replay.options == {"stays": "nothing"}
        assert (await session.get(User, uid) is None) == (scope == "login")
        assert (await session.get(Family, fid) is not None) == shared
        retains_person = scope == "login" and shared
        member = await session.get(FamilyMember, mid)
        assert (member is not None) == retains_person
        assert (await session.get(MedicalRecord, rid) is not None) == retains_person
        if member is not None:
            assert member.user_id is None
        assert (
            await session.execute(
                select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
            )
        ).first() is None
        if scope == "login" and not shared:
            assert any(req.scope == "family" and req.parent_id == replay.id for req in requests)
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [("login", "family"), ("family", "login")])
async def test_reapply_coalesces_login_and_family_mirrors_in_either_order(
    client, ledger_dir, scopes
):
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family
    from app.models.user import User
    from app.services.erasure.ledger import (
        ReapplySummary,
        missing_from_db,
        read_mirror,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _auth, _ctx

    token, family_id = await _ctx(client, "overlapping-replay@example.com")
    fid = uuid.UUID(family_id)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    mirror_ids = {uuid.UUID(int=1), uuid.UUID(int=2)}
    for position, scope in enumerate(scopes, start=1):
        await write_mirror(
            {
                "request_id": str(uuid.UUID(int=position)),
                "scope": scope,
                "target_family_id": family_id if scope == "family" else None,
                "target_member_id": None,
                "target_user_id": str(uid) if scope == "login" else None,
                "accepted_at": "2026-10-04T00:00:00+00:00",
            }
        )
    assert tuple(entry["scope"] for entry in await read_mirror()) == scopes
    with pytest.raises(RuntimeError, match="reapply-erasures"):
        await startup_guard(production=True)

    assert await _recover() == ReapplySummary(2, int(scopes[0] == "family"), 0, 1)
    async with db.SessionLocal() as session:
        assert await session.get(Family, fid) is None
        assert await session.get(User, uid) is None
        assert await missing_from_db(session) == []
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        request_ids = {req.id for req in requests}
        assert mirror_ids <= request_ids
        assert all(req.status == "completed" for req in requests)
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)
    async with db.SessionLocal() as session:
        assert set((await session.execute(select(ErasureRequest.id))).scalars()) == request_ids
    await startup_guard(production=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person", "login"])
@pytest.mark.parametrize("via", ["self", "owner", "operator", "reapply"])
async def test_reapply_waits_for_previous_cut_unless_it_is_reapply(
    client, ledger_dir, scope, via, *, mail
):
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family, FamilyMember
    from app.models.user import User
    from app.services.erasure.cut import cut_family, cut_login, cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.ledger import (
        ReapplySummary,
        missing_from_db,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _add_co_member, _auth, _ctx

    token, family_id = await _ctx(client, "previous-cut@example.com")
    fid = uuid.UUID(family_id)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    if scope == "login":
        await _add_co_member(client, token, family_id, "remaining-member@example.com", mail=mail)
    async with db.SessionLocal() as session:
        mid = (
            await session.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid))
        ).scalar_one()
        if scope == "family":
            cut = await cut_family(session, fid, requested_by=uid, via=via, actor_id=str(uid))
            open_request = cut.request
        elif scope == "person":
            open_request = await cut_person(
                session,
                fid,
                member_id=mid,
                stays="nothing",
                new_owner_user_id=None,
                via=via,
                actor_id=str(uid),
            )
        else:
            open_request, _, _ = await cut_login(
                session,
                await session.get(User, uid),
                shared={},
                sole_family_ids=set(),
                via=via,
                actor_id=str(uid),
            )
        open_id = open_request.id
        if via != "reapply":
            open_request.status = "stuck"
        await session.commit()
    mirror_id = uuid.uuid4()
    await write_mirror(
        {
            "request_id": str(mirror_id),
            "scope": scope,
            "target_family_id": family_id if scope != "login" else None,
            "target_member_id": str(mid) if scope == "person" else None,
            # Person identity is its member id, even if login metadata differs.
            "target_user_id": str(uid) if scope == "login" else None,
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )

    summary = await asyncio.wait_for(reapply_erasures(), timeout=10)
    ownerless = [fid] if scope == "person" else []
    if via != "reapply":
        # Ordinary open requests own their target; replay creates no competing cut.
        await startup_guard(production=True)
        assert summary == ReapplySummary(1, 0, 0, 0, ownerless_families=ownerless)
        async with db.SessionLocal() as session:
            requests = list((await session.execute(select(ErasureRequest))).scalars())
            assert {req.id for req in requests} == {open_id, mirror_id}
            assert await session.get(Family, fid) is not None
            assert await session.get(FamilyMember, mid) is not None
            assert await session.get(User, uid) is not None
            previous = await session.get(ErasureRequest, open_id)
            assert previous.status == "stuck"
            previous.status = "retrying"
            previous.next_attempt_at = datetime.datetime.now(datetime.UTC)
            await session.commit()
        now = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=2)
        assert await run_due_erasures(now=now, limit=1) == 1
        assert await run_due_erasures(now=now) == 0
        replay_id = open_id
    else:
        assert summary == ReapplySummary(1, 0, 0, 0, ownerless_families=ownerless)
        replay_id = open_id
    async with db.SessionLocal() as session:
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        request_ids = {req.id for req in requests}
        assert request_ids == {open_id, mirror_id, replay_id}
        assert all(req.status == "completed" for req in requests)
        assert (await session.get(Family, fid) is None) == (scope == "family")
        assert (await session.get(FamilyMember, mid) is None) == (scope != "login")
        assert (await session.get(User, uid) is None) == (scope == "login")
        assert await missing_from_db(session) == []
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0, ownerless_families=ownerless)
    async with db.SessionLocal() as session:
        assert set((await session.execute(select(ErasureRequest.id))).scalars()) == request_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["owner", "reapply"])
async def test_reapply_preserves_hereditary_choice_and_coalesces_open_replay(
    client, ledger_dir, via
):
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.ledger import (
        ReapplySummary,
        ledger_entry,
        missing_from_db,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _add_member, _auth, _ctx

    token, family_id = await _ctx(client, "hereditary-replay@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    person = await _add_member(client, token, family_id, "Relative")
    mid = uuid.UUID(person["id"])
    response = await client.post(
        f"/families/{family_id}/records",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "record_type": "condition",
            "title": "Hereditary condition",
            "is_hereditary": True,
        },
    )
    assert response.status_code == 201, response.text
    rid = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        previous = await cut_person(
            session,
            uuid.UUID(family_id),
            member_id=mid,
            stays="placeholder_hereditary",
            new_owner_user_id=None,
            via=via,
            actor_id=uid,
        )
        previous_id = previous.id
        previous.next_attempt_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        entry = ledger_entry(previous)
        entry["request_id"] = str(uuid.uuid4())
        await session.commit()
    await write_mirror(entry)

    assert await reapply_erasures() == ReapplySummary(1, 0, 0, 0)
    if via == "reapply":
        with pytest.raises(RuntimeError, match="unfinished reapply"):
            await startup_guard(production=True)
    else:
        await startup_guard(production=True)
    async with db.SessionLocal() as session:
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        assert len(requests) == 2
        assert await session.get(FamilyMember, mid) is not None
        assert await session.get(MedicalRecord, rid) is not None
        previous = await session.get(ErasureRequest, previous_id)
        previous.next_attempt_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now, limit=1) == 1
    async with db.SessionLocal() as session:
        assert await session.get(FamilyMember, mid) is not None
        assert await session.get(MedicalRecord, rid) is not None
        assert await missing_from_db(session) == []
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        request_ids = {req.id for req in requests}
        assert len(request_ids) == 2 and all(req.status == "completed" for req in requests)
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)
    async with db.SessionLocal() as session:
        assert set((await session.execute(select(ErasureRequest.id))).scalars()) == request_ids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("open_stays", "mirror_stays", "replays"),
    [
        ("placeholder_hereditary", "nothing", True),
        ("placeholder_hereditary", "placeholder", True),
        ("placeholder", "placeholder_hereditary", False),
    ],
)
async def test_reapply_follows_weaker_open_person_request_with_stronger_history(
    client, ledger_dir, open_stays, mirror_stays, replays
):
    """A restored DB's weaker open request must not swallow a stronger erasure."""
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.ledger import (
        ReapplySummary,
        ledger_entry,
        missing_from_db,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _add_member, _auth, _ctx

    token, family_id = await _ctx(client, "stronger-history@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    mid = uuid.UUID((await _add_member(client, token, family_id, "Relative"))["id"])
    response = await client.post(
        f"/families/{family_id}/records",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "record_type": "condition",
            "title": "Hereditary condition",
            "is_hereditary": True,
        },
    )
    assert response.status_code == 201, response.text
    rid = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        previous = await cut_person(
            session,
            uuid.UUID(family_id),
            member_id=mid,
            stays=open_stays,
            new_owner_user_id=None,
            via="owner",
            actor_id=uid,
        )
        previous_id = previous.id
        previous.next_attempt_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        entry = ledger_entry(previous)
        await session.commit()
    # The live timeline later erased the same person differently; the restored DB lost it.
    entry.update(request_id=str(uuid.uuid4()), stays=mirror_stays)
    await write_mirror(entry)

    assert await reapply_erasures() == ReapplySummary(1, 0, int(replays), 0)
    if replays:
        with pytest.raises(RuntimeError, match="unfinished reapply"):
            await startup_guard(production=True)
    else:
        await startup_guard(production=True)
    async with db.SessionLocal() as session:
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        assert len(requests) == 2 + int(replays)
        history_ids = {previous_id, uuid.UUID(entry["request_id"])}
        replay = [req for req in requests if req.id not in history_ids]
        if replays:
            # The replay waits for the open request instead of racing it.
            assert [(req.options, req.status) for req in replay] == [
                ({"stays": mirror_stays}, "accepted")
            ]
        assert await session.get(MedicalRecord, rid) is not None
        previous = await session.get(ErasureRequest, previous_id)
        previous.next_attempt_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now, limit=1) == 1
    if replays:
        assert await run_due_erasures(now=now + datetime.timedelta(minutes=2)) == 1
    async with db.SessionLocal() as session:
        # The outcome is the stronger of the two choices.
        strongest = mirror_stays if replays else open_stays
        assert (await session.get(FamilyMember, mid) is None) == (strongest == "nothing")
        assert (await session.get(MedicalRecord, rid) is None) == (
            strongest != "placeholder_hereditary"
        )
        assert await missing_from_db(session) == []
        requests = list((await session.execute(select(ErasureRequest))).scalars())
        assert all(req.status == "completed" for req in requests)
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person", "login"])
async def test_reapply_cut_failure_rolls_back_history_and_keeps_guard_refusing(
    client, ledger_dir, monkeypatch, scope
):
    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.models.family import Family, FamilyMember, Membership
    from app.models.user import User
    from app.services.erasure import cut, login
    from app.services.erasure.ledger import (
        ReapplySummary,
        missing_from_db,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from tests.erasure_helpers import _auth, _ctx

    token, family_id = await _ctx(client, "rollback-reapply@example.com")
    fid = uuid.UUID(family_id)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        mid = (
            await session.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid))
        ).scalar_one()
    request_id = uuid.uuid4()
    entry = {
        "request_id": str(request_id),
        "scope": scope,
        "target_family_id": family_id if scope != "login" else None,
        "target_member_id": str(mid) if scope == "person" else None,
        "target_user_id": str(uid) if scope != "family" else None,
        "accepted_at": "2026-10-04T00:00:00+00:00",
    }
    await write_mirror(entry)
    cut_module = login if scope == "login" else cut
    real_cut = getattr(cut_module, f"cut_{scope}")

    async def cut_then_fail(session, *args, **kwargs):
        # The history is visible in this transaction, but a late failure must
        # roll back it and the whole access cut, including login children.
        history = await session.get(ErasureRequest, request_id)
        assert history is not None and history.status == "completed"
        await real_cut(session, *args, **kwargs)
        raise OSError("temporary cut failure")

    with monkeypatch.context() as patch:
        patch.setattr(cut_module, f"cut_{scope}", cut_then_fail)
        with pytest.raises(OSError, match="temporary cut failure"):
            await reapply_erasures()
    async with db.SessionLocal() as session:
        assert await missing_from_db(session) == [entry]
        assert (await session.execute(select(ErasureRequest))).scalars().all() == []
        assert (await session.execute(select(ErasureSideEffect))).scalars().all() == []
        family = await session.get(Family, fid)
        assert family is not None and family.erasure_requested_at is None
        member = await session.get(FamilyMember, mid)
        assert member.user_id == uid and member.erasure_requested_at is None
        user = await session.get(User, uid)
        assert user.is_active and user.token_version == 0
        assert (await session.execute(select(Membership))).scalars().one().user_id == uid
    with pytest.raises(RuntimeError, match="reapply-erasures"):
        await startup_guard(production=True)
    assert await _recover() == ReapplySummary(
        1,
        int(scope == "family"),
        int(scope == "person"),
        int(scope == "login"),
        ownerless_families=[fid] if scope == "person" else [],
    )
    async with db.SessionLocal() as session:
        assert await missing_from_db(session) == []
        assert (await session.get(Family, fid) is None) == (scope != "person")
        assert await session.get(FamilyMember, mid) is None
        assert (await session.get(User, uid) is None) == (scope == "login")
    await startup_guard(production=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["accepted", "running", "retrying", "stuck"])
async def test_startup_guard_refuses_unfinished_reapply(client, ledger_dir, caplog, status):
    from app import db
    from app.models.erasure import ErasureRequest
    from app.services.erasure.ledger import missing_from_db, startup_guard

    async with db.SessionLocal() as session:
        replay = await _request(session)
        replay.requested_via, replay.status = "reapply", status
        replay_id = replay.id
        await session.commit()
        assert await missing_from_db(session) == []
    await _adopt_database_history()
    with pytest.raises(RuntimeError, match="reapply-erasures") as exc:
        await startup_guard(production=True)
    assert "1 unfinished reapply requests" in str(exc.value)
    await startup_guard(production=False)
    assert str(exc.value) in caplog.text
    async with db.SessionLocal() as session:
        replay = await session.get(ErasureRequest, replay_id)
        replay.status, replay.completed_at = "completed", datetime.datetime.now(datetime.UTC)
        await session.commit()
    caplog.clear()
    await startup_guard(production=True)
    await startup_guard(production=False)
    assert not caplog.records


@pytest.mark.asyncio
async def test_reapply_recovers_stuck_replay_on_second_run(client, ledger_dir, monkeypatch):
    from sqlalchemy import delete, select

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family
    from app.services.erasure import engine
    from app.services.erasure.ledger import (
        ReapplySummary,
        ledger_entry,
        reapply_erasures,
        startup_guard,
        write_mirror,
    )
    from app.services.erasure.outbox import STUCK_AFTER_ATTEMPTS

    async with db.SessionLocal() as session:
        history = await _request(session)
        history.status, history.completed_at = "completed", history.accepted_at
        family_id = history.target_family_id
        session.add(Family(id=family_id, name="Restored"))
        await write_mirror(ledger_entry(history))
        await session.execute(delete(ErasureRequest))
        await session.commit()
    execute = engine.execute_request

    async def fail_at_attempt_limit(session, req):
        req.attempts = STUCK_AFTER_ATTEMPTS - 1
        await session.commit()
        raise OSError("temporary sweep failure")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "execute_request", fail_at_attempt_limit)
        assert await reapply_erasures() == ReapplySummary(1, 1, 0, 0)
    async with db.SessionLocal() as session:
        replay = (
            await session.execute(
                select(ErasureRequest).where(
                    ErasureRequest.requested_via == "reapply", ErasureRequest.status == "stuck"
                )
            )
        ).scalar_one()
        replay_id = replay.id
        assert replay.status == "stuck" and replay.attempts == STUCK_AFTER_ATTEMPTS
        assert await session.get(Family, family_id) is not None

    async def verify_recovered_then_execute(session, req):
        assert req.id == replay_id and req.attempts == 0
        assert req.next_attempt_at.replace(tzinfo=datetime.UTC) <= datetime.datetime.now(
            datetime.UTC
        )
        return await execute(session, req)

    monkeypatch.setattr(engine, "execute_request", verify_recovered_then_execute)
    assert await reapply_erasures() == ReapplySummary(0, 1, 0, 0)
    async with db.SessionLocal() as session:
        replay = await session.get(ErasureRequest, replay_id)
        assert replay.status == "completed" and replay.completed_at is not None
        assert replay.attempts == 0 and replay.last_error is None
        assert await session.get(Family, family_id) is None
        assert len((await session.execute(select(ErasureRequest))).scalars().all()) == 2
    await startup_guard(production=True)
    assert await reapply_erasures() == ReapplySummary(0, 0, 0, 0)


@pytest.mark.asyncio
async def test_startup_guard_refuses_in_production(client, ledger_dir, caplog):
    from app.services.erasure.ledger import startup_guard, write_mirror

    await write_mirror(
        {
            "request_id": str(uuid.uuid4()),
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )
    from app.services.erasure.ledger import LEDGER_INCOMPLETE_STARTUP, RESTORE_INCOMPLETE_STARTUP

    with pytest.raises(RuntimeError) as exc:
        await startup_guard(production=True)
    assert str(exc.value) == LEDGER_INCOMPLETE_STARTUP
    # Missing history fails closed in EVERY environment, and the refusal fenced
    # serving: the next start refuses on the fence itself until recovery finishes.
    with pytest.raises(RuntimeError) as exc:
        await startup_guard(production=False)
    assert str(exc.value) == RESTORE_INCOMPLETE_STARTUP
    assert (await _recover()).inserted == 1
    caplog.clear()
    await startup_guard(production=True)
    await startup_guard(production=False)
    assert not caplog.records


@pytest.mark.asyncio
async def test_api_lifespan_checks_erasure_history_before_serving(client, ledger_dir, monkeypatch):
    from app import main
    from app.config import get_settings
    from app.services.erasure.ledger import write_mirror

    settings = get_settings().model_copy(
        update={"environment": "production", "auto_create_schema": False}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(type(settings), "validate_for_production", lambda _: None)
    monkeypatch.setattr(main, "_verify_master_key_loadable", lambda _: None)
    await write_mirror(
        {
            "request_id": str(uuid.uuid4()),
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )
    with pytest.raises(RuntimeError, match="reapply-erasures"):
        async with main.lifespan(main.app):
            pytest.fail("production served a database missing erasure history")


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_worker_startup_replays_missing_history_and_fails_closed_without_phi(
    client, ledger_dir, monkeypatch, caplog, fails
):
    from unittest.mock import AsyncMock

    import app.db as _db
    from app.models.erasure import ErasureRequest
    from app.services.erasure import ledger
    from app.worker.main import on_startup

    request_id = uuid.uuid4()
    await ledger.write_mirror(
        {
            "request_id": str(request_id),
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )
    if fails:
        monkeypatch.setattr(
            ledger, "reapply_erasures", AsyncMock(side_effect=RuntimeError("private@example.com"))
        )
        with pytest.raises(RuntimeError) as exc:
            await on_startup({})
        assert "private@example.com" not in str(exc.value)
        assert "private@example.com" not in caplog.text
        assert "RuntimeError" in caplog.text
        return
    await on_startup({})
    async with _db.SessionLocal() as session:
        history = await session.get(ErasureRequest, request_id)
        assert history is not None and history.requested_via == "reapply"


def test_cli_reapply_command_prints_scope_summary(monkeypatch, capsys):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from app import cli
    from app.services.erasure import ledger, restore

    reapply = AsyncMock(return_value=ledger.ReapplySummary(1, 2, 3, 4, unhandled=5))
    monkeypatch.setattr(ledger, "reapply_erasures", reapply)

    @asynccontextmanager
    async def no_database_scope(**kwargs):
        yield None

    # This unit test has no database: the recovery scope and resume are stubbed.
    monkeypatch.setattr(restore, "recovery_scope", no_database_scope)
    monkeypatch.setattr(restore, "resume_restore_replays", AsyncMock(return_value=0))
    monkeypatch.setattr(restore, "incomplete_restore_count", AsyncMock(return_value=0))
    cli.main(["reapply-erasures"])
    reapply.assert_awaited_once_with()
    assert json.loads(capsys.readouterr().out) == {
        "inserted": 1,
        "families": 2,
        "persons": 3,
        "logins": 4,
        "unhandled": 5,
        "ownerless_families": [],
    }


@pytest.mark.asyncio
async def test_cli_restore_reapplies_after_successful_commit(
    client, ledger_dir, tmp_path, monkeypatch, capsys, mail
):
    # The export notice is mailed on GET /backup; keep it out of captured stdout.
    from sqlalchemy import select

    from app import cli, db
    from app.models.family import Family
    from app.services.erasure import ledger
    from app.services.erasure.sweep import sweep_family
    from tests.erasure_helpers import _auth, _register

    reg = await _register(client, "cli-restore-reapply@example.com")
    token = reg["access_token"]
    family_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    backup = await client.get(
        f"/families/{family_id}/backup",
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert backup.status_code == 200
    path = tmp_path / "backup.zip"
    path.write_bytes(backup.content)
    async with db.SessionLocal() as session:
        await sweep_family(session, uuid.UUID(family_id))
        await session.commit()
    calls = []

    async def reapply(*, restored_family_id):
        assert restored_family_id == uuid.UUID(family_id)
        async with db.SessionLocal() as session:
            assert (
                await session.execute(select(Family.id).where(Family.id == uuid.UUID(family_id)))
            ).scalar_one() == uuid.UUID(family_id)
        calls.append("reapply")
        return ledger.ReapplySummary(0, 0, 0, 0)

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(ledger, "reapply_erasures", reapply)
    args = cli.build_parser().parse_args(
        ["restore", "--in", str(path), "--recovery-code", reg["recovery_code"]]
    )
    await cli._restore(args)
    assert calls == ["reapply"]
    captured = capsys.readouterr()
    assert f"restored family {family_id}" in captured.err
    assert f"claim-link --family {family_id}" in captured.err
    assert json.loads(captured.out) == {
        "inserted": 0,
        "families": 0,
        "persons": 0,
        "logins": 0,
        "unhandled": 0,
        "ownerless_families": [],
    }


@pytest.mark.parametrize("scope", ["person", "login"])
async def test_reapply_reports_ownerless_family_with_only_pending_invitee(
    client, ledger_dir, scope, caplog, *, mail
):
    from sqlalchemy import select

    from app import db
    from app.models.family import FamilyMember, Membership, Role
    from app.services.erasure.ledger import reapply_erasures, write_mirror
    from tests.test_privileged_joins import _pending

    owner, family_id, _, me = await _pending(client, "admin", mail=mail)
    uid = (await client.get("/me", headers={"Authorization": f"Bearer {owner}"})).json()["id"]
    async with db.SessionLocal() as session:
        mid = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.user_id == uuid.UUID(uid))
        )
    await write_mirror(
        {
            "request_id": str(uuid.uuid4()),
            "scope": scope,
            "target_family_id": family_id if scope == "person" else None,
            "target_member_id": str(mid) if scope == "person" else None,
            "target_user_id": uid,
            "accepted_at": "2026-10-04T00:00:00+00:00",
            **({"stays": "everything"} if scope == "person" else {}),
        }
    )
    summary = await reapply_erasures()
    assert summary.ownerless_families == [uuid.UUID(family_id)]
    assert f"Erasure replay left family {family_id} without an owner" in caplog.text
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert membership.role == Role.viewer
        assert membership.pending_role == Role.admin
    assert (await reapply_erasures()).ownerless_families == [uuid.UUID(family_id)]


pytestmark = pytest.mark.usefixtures("host_restore_runner")
