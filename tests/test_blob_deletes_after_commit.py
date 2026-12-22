"""A deleted row's stored file is queued with the deletion and deleted by the worker.

The request used to call the store itself: one that hangs held the family's lock (and every other
write of the family), and one that is down could leave the file behind for good."""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.exc import OperationalError

from app import db
from app.config import get_settings
from app.models.blob_delete import BlobDelete
from app.models.document import Document, DocumentCollection, DocumentType
from app.models.exercise import WorkoutSession
from app.models.nutrition import MealPhoto
from app.services import blob_mutation
from app.services.blob_mutation import defer_blob_delete, run_due_blob_deletes
from app.services.blobstore import FsBlobStore
from tests.test_idempotency import _auth, _ctx

pytestmark = pytest.mark.asyncio


@pytest.fixture
def blob_root(tmp_path, monkeypatch):
    root = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(root))
    return root


def _document(family, member, ref, collection_id=None):
    return Document(
        family_id=uuid.UUID(family),
        member_id=uuid.UUID(member),
        collection_id=collection_id,
        filename="test.txt",
        content_type="text/plain",
        size_bytes=1,
        document_type=DocumentType.letter,
        content_ciphertext=b"",
        storage_backend="fs",
        storage_ref=ref,
    )


async def _add_document(family, member, ref):
    await FsBlobStore(get_settings().blob_fs_root).put(ref, b"sealed")
    async with db.SessionLocal() as session:
        row = _document(family, member, ref)
        session.add(row)
        await session.commit()
        return row.id


async def _add_collection(family, member, size):
    async with db.SessionLocal() as session:
        collection = DocumentCollection(
            family_id=uuid.UUID(family), member_id=uuid.UUID(member), name="Scans"
        )
        session.add(collection)
        await session.flush()
        session.add_all(
            _document(family, member, f"{family}/{n}.bin", collection.id) for n in range(size)
        )
        await session.commit()
        return collection.id


async def _queued():
    async with db.SessionLocal() as session:
        return set(await session.scalars(select(BlobDelete.ref)))


async def _queue(*files):
    async with db.SessionLocal() as session:
        for backend, ref in files:
            defer_blob_delete(session, backend=backend, ref=ref)
        await session.commit()


def _later(**by):
    return datetime.datetime.now(datetime.UTC) + datetime.timedelta(**by)


class _Store:
    """Every backend's store: refuses the refs it is told to, and records the rest."""

    def __init__(self, monkeypatch, refused=()):
        self.refused, self.tried, self.deleted = set(refused), [], []
        monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: self)

    async def delete(self, ref):
        self.tried.append(ref)
        if ref in self.refused:
            raise OSError("access denied")
        self.deleted.append(ref)


@pytest.mark.pg
@pytest.mark.parametrize("kind", ["document", "collection"])
async def test_a_delete_never_calls_the_store(pg_client, blob_root, monkeypatch, kind):
    """The request ends, and the family's lock is free, however slow the store is."""
    from app.security.locks import acquire_family_crypto_lock

    async def hang(_store, _ref):
        await asyncio.Event().wait()

    monkeypatch.setattr(FsBlobStore, "delete", hang)
    token, family, member = await _ctx(pg_client, f"blob-lock-{uuid.uuid4().hex}@example.com")
    if kind == "document":
        path, files = f"documents/{await _add_document(family, member, f'{family}/0.bin')}", 1
    else:
        collection = await _add_collection(family, member, 3)
        path, files = f"collections/{collection}?delete_documents=true", 3
    async with asyncio.timeout(20):
        gone = await pg_client.delete(f"/families/{family}/{path}", headers=_auth(token))
        assert gone.status_code == 204, gone.text
        async with db.SessionLocal() as session:
            await acquire_family_crypto_lock(session, uuid.UUID(family), blocking=True)
            assert not await session.scalar(
                select(func.count(Document.id)).where(Document.family_id == uuid.UUID(family))
            )
    assert {ref for ref in await _queued() if ref.startswith(family)} == {
        f"{family}/{n}.bin" for n in range(files)
    }
    async with db.SessionLocal() as session:  # this database outlives the test
        await session.execute(delete(BlobDelete).where(BlobDelete.ref.startswith(family)))
        await session.commit()


async def test_a_large_collection_leaves_no_file_behind(client, blob_root, monkeypatch):
    token, family, member = await _ctx(client, "blob-many@example.com")
    collection = await _add_collection(family, member, 300)
    store = _Store(monkeypatch)
    gone = await client.delete(
        f"/families/{family}/collections/{collection}?delete_documents=true", headers=_auth(token)
    )
    assert gone.status_code == 204, gone.text
    assert await run_due_blob_deletes() == 300
    assert sorted(store.deleted) == sorted(f"{family}/{n}.bin" for n in range(300))
    assert await _queued() == set()


async def test_an_outage_only_delays_the_deletes(client, monkeypatch):
    files = [str(n) for n in range(8)]
    await _queue(*(("s3", ref) for ref in files))
    store = _Store(monkeypatch, refused=files)
    assert await run_due_blob_deletes() == 0
    assert len(store.tried) == blob_mutation._STORE_DOWN_AFTER
    assert await _queued() == set(files)
    store.refused.clear()
    assert await run_due_blob_deletes() == 0  # not due yet
    assert await run_due_blob_deletes(now=_later(hours=1)) == 8
    assert sorted(store.deleted) == files
    assert await _queued() == set()


async def test_a_worker_that_stops_during_a_delete_does_it_again(client, monkeypatch):
    await _queue(("s3", "a"), ("s3", "b"))
    store = _Store(monkeypatch)
    real, entered = store.delete, asyncio.Event()

    async def hang(ref):
        await real(ref)
        entered.set()
        await asyncio.Event().wait()

    store.delete = hang
    stopped = asyncio.create_task(run_due_blob_deletes())
    await entered.wait()
    stopped.cancel()
    await asyncio.gather(stopped, return_exceptions=True)
    assert await _queued() == {"a", "b"}
    store.delete = real
    assert await run_due_blob_deletes() == 0  # still claimed
    assert await run_due_blob_deletes(now=_later(minutes=6)) == 2
    assert set(store.deleted) == {"a", "b"}


async def test_files_that_never_go_do_not_keep_the_others(client, monkeypatch, caplog):
    await _queue(*(("s3", f"stuck{n}") for n in range(3)))
    store = _Store(monkeypatch, refused={"stuck0", "stuck1", "stuck2"})
    assert await run_due_blob_deletes() == 0
    assert {r.levelno for r in caplog.records if "could not delete" in r.message} == {
        logging.WARNING
    }
    await _queue(("s3", "a"), ("s3", "b"))
    async with db.SessionLocal() as session:
        await session.execute(update(BlobDelete).values(created_at=_later(days=-2)))
        await session.commit()
    caplog.clear()
    assert await run_due_blob_deletes(now=_later(hours=1)) == 2
    assert store.deleted == ["a", "b"]
    assert await _queued() == {"stuck0", "stuck1", "stuck2"}
    # Still there a day after its row went: an error, naming the file.
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert sorted(m.split()[6] for m in errors) == ["s3:stuck0", "s3:stuck1", "s3:stuck2"]


async def test_a_backend_no_longer_configured_keeps_its_files_queued(client, blob_root):
    """Neither the deleted row nor another backend's files wait for it."""
    from app.services.meal_photo import prune_orphan_meal_photos

    _, family, member = await _ctx(client, "blob-gone-backend@example.com")
    async with db.SessionLocal() as session:
        session.add_all(
            MealPhoto(
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                logged_on=datetime.date(2026, 10, 4),
                image_storage_backend=backend,
                image_storage_ref=f"{family}/{backend}{n}.bin",
            )
            for backend in ("s3", "fs")
            for n in range(4)
        )
        await session.commit()
        assert await prune_orphan_meal_photos(session, older_than_hours=-1) == 8
        await session.commit()
        assert not await session.scalar(select(func.count(MealPhoto.id)))
    assert await run_due_blob_deletes() == 4
    assert await _queued() == {f"{family}/s3{n}.bin" for n in range(4)}


async def test_a_delete_whose_commit_answer_is_lost_still_deletes_the_file(
    client, blob_root, monkeypatch
):
    token, family, member = await _ctx(client, "blob-unknown-delete@example.com")
    ref = f"{family}/unknown.bin"
    document = await _add_document(family, member, ref)
    defer, commit, armed = blob_mutation.defer_blob_delete, RootTransaction._do_commit, []

    def arming(*args, **kwargs):
        defer(*args, **kwargs)
        armed.append(True)

    def losing_commit(self):
        commit(self)
        if armed:
            armed.clear()
            raise OperationalError("COMMIT", {}, ConnectionError("connection is closed"))

    monkeypatch.setattr(blob_mutation, "defer_blob_delete", arming)
    monkeypatch.setattr(RootTransaction, "_do_commit", losing_commit)
    gone = await client.delete(f"/families/{family}/documents/{document}", headers=_auth(token))
    assert gone.status_code == 500
    assert await run_due_blob_deletes() == 1
    assert not (blob_root / ref).exists()


async def test_erasing_the_family_keeps_a_queued_delete():
    """The sweep takes every table with a family_id; the queue must not be one of them."""
    from app.services.erasure.sweep import erase_tables

    assert BlobDelete.__table__ not in erase_tables()


@pytest.mark.pg
async def test_two_workers_never_take_the_same_file(pg_client, monkeypatch):
    prefix = uuid.uuid4().hex
    await _queue(*(("s3", f"{prefix}/{n}") for n in range(250)))
    store = _Store(monkeypatch)
    await asyncio.gather(run_due_blob_deletes(), run_due_blob_deletes())
    mine = [ref for ref in store.tried if ref.startswith(prefix)]
    assert len(mine) == len(set(mine)) == 250
    assert not {ref for ref in await _queued() if ref.startswith(prefix)}


@pytest.mark.parametrize("kind", ["document", "route", "meal_photo"])
@pytest.mark.parametrize("commits", [True, False])
async def test_the_file_follows_the_transaction_that_deletes_its_row(
    client, blob_root, kind, commits
):
    """Also with another backend active now: the row's own backend holds the file."""
    from app.security.principal import Principal
    from app.services.documents import delete_document
    from app.services.exercise import delete_route_blob
    from app.services.meal_photo import delete_meal_photo

    _, family, member = await _ctx(client, "blob-follows@example.com")
    ref = f"{family}/{kind}.bin"
    await FsBlobStore(str(blob_root)).put(ref, b"sealed")
    owner = {"family_id": uuid.UUID(family), "member_id": uuid.UUID(member)}
    day = datetime.date(2026, 10, 4)
    row = {
        "document": lambda: _document(family, member, ref),
        "route": lambda: WorkoutSession(
            **owner, performed_on=day, route_storage_backend="fs", route_storage_ref=ref
        ),
        "meal_photo": lambda: MealPhoto(
            **owner, logged_on=day, image_storage_backend="fs", image_storage_ref=ref
        ),
    }[kind]()
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
    get_settings().blob_backend = "db"  # restored by the fixture
    async with db.SessionLocal() as session:
        row = await session.get(type(row), row.id)
        if kind == "document":
            await delete_document(session, row)
        elif kind == "route":
            delete_route_blob(session, row)
            await session.delete(row)
        else:
            await delete_meal_photo(session, row, Principal.worker("test"))
        await session.flush()
        assert (blob_root / ref).exists()
        await (session.commit() if commits else session.rollback())
    await run_due_blob_deletes()
    assert (blob_root / ref).exists() is not commits


def _client_config(monkeypatch):
    import boto3

    from app.services.blobstore import S3BlobStore

    made = {}
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: made.update(kwargs))
    S3BlobStore(bucket="synthetic")
    return made["config"]


async def test_the_s3_client_gives_up_in_a_bounded_time(monkeypatch):
    pytest.importorskip("boto3")
    config = _client_config(monkeypatch)
    assert (config.connect_timeout, config.read_timeout) == (30, 30)
    assert config.retries["total_max_attempts"] == 3
