"""A deleted row's stored file goes after the commit, never under the family's lock.

A store that hangs used to hold the lock (and every other write of the family) for as long as
its client waited, once per document of a collection."""

from __future__ import annotations

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import get_settings
from app.models.document import Document, DocumentCollection, DocumentType
from app.models.exercise import WorkoutSession
from app.models.nutrition import MealPhoto
from app.services import blob_mutation
from app.services.blob_mutation import drain_scheduled_settlements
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


class _HangingDelete:
    def __init__(self, monkeypatch):
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        real = FsBlobStore.delete

        async def delete(store, ref):
            self.entered.set()
            await self.release.wait()
            await real(store, ref)

        monkeypatch.setattr(FsBlobStore, "delete", delete)


async def test_a_hanging_store_does_not_hold_the_delete_or_the_next_write(
    client, blob_root, monkeypatch
):
    token, family, member = await _ctx(client, "blob-hang@example.com")
    ref = f"{family}/hang.bin"
    document = await _add_document(family, member, ref)
    monkeypatch.setattr(blob_mutation, "_SETTLE_WAIT_S", 0.05)
    store = _HangingDelete(monkeypatch)
    async with asyncio.timeout(20):
        gone = await client.delete(f"/families/{family}/documents/{document}", headers=_auth(token))
        assert gone.status_code == 204, gone.text
        assert store.entered.is_set()
        added = await client.post(
            f"/families/{family}/records",
            json={"member_id": member, "record_type": "condition", "title": "Asthma"},
            headers=_auth(token),
        )
    assert added.status_code == 201, added.text
    assert (blob_root / ref).exists()
    store.release.set()
    await drain_scheduled_settlements()
    assert not (blob_root / ref).exists()


@pytest.mark.pg
@pytest.mark.parametrize("kind", ["document", "collection"])
async def test_the_family_lock_is_free_while_the_store_deletes(
    pg_client, blob_root, monkeypatch, kind
):
    from app.security.locks import acquire_family_crypto_lock

    token, family, member = await _ctx(pg_client, f"blob-lock-{uuid.uuid4().hex}@example.com")
    if kind == "document":
        path = f"documents/{await _add_document(family, member, f'{family}/lock.bin')}"
    else:
        path = f"collections/{await _add_collection(family, member, 3)}?delete_documents=true"
    store = _HangingDelete(monkeypatch)
    deleting = asyncio.create_task(
        pg_client.delete(f"/families/{family}/{path}", headers=_auth(token))
    )
    try:
        async with asyncio.timeout(20):
            await store.entered.wait()
            async with db.SessionLocal() as session:
                await acquire_family_crypto_lock(session, uuid.UUID(family), blocking=True)
                assert not await session.scalar(
                    select(func.count(Document.id)).where(Document.family_id == uuid.UUID(family))
                )
    finally:
        store.release.set()
        response = await deleting
        await drain_scheduled_settlements()
    assert response.status_code == 204, response.text


async def test_a_large_collection_leaves_no_file_behind(client, blob_root, monkeypatch):
    token, family, member = await _ctx(client, "blob-many@example.com")
    collection = await _add_collection(family, member, 300)
    deleted = []

    async def delete(_store, ref):
        deleted.append(ref)

    monkeypatch.setattr(FsBlobStore, "delete", delete)
    gone = await client.delete(
        f"/families/{family}/collections/{collection}?delete_documents=true", headers=_auth(token)
    )
    assert gone.status_code == 204, gone.text
    await drain_scheduled_settlements()
    assert sorted(deleted) == sorted(f"{family}/{n}.bin" for n in range(300))


async def test_a_store_that_is_down_never_keeps_the_rows(client, blob_root, monkeypatch, caplog):
    token, family, member = await _ctx(client, "blob-down@example.com")
    collection = await _add_collection(family, member, 6)
    tried = []

    async def delete(_store, ref):
        tried.append(ref)
        raise OSError("store is down")

    monkeypatch.setattr(FsBlobStore, "delete", delete)
    monkeypatch.setattr(blob_mutation, "_RETRY_PAUSES_S", (0.0,))
    gone = await client.delete(
        f"/families/{family}/collections/{collection}?delete_documents=true", headers=_auth(token)
    )
    assert gone.status_code == 204, gone.text
    await drain_scheduled_settlements()
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count(Document.id))) == 0
    assert len(tried) == blob_mutation._STORE_DOWN_AFTER * 2
    # Every file left behind is named, so an operator can find it.
    for n in range(6):
        assert f"fs:{family}/{n}.bin" in caplog.text


async def test_a_short_outage_leaves_no_file_behind(monkeypatch, caplog):
    monkeypatch.setattr(blob_mutation, "_RETRY_PAUSES_S", (0.0,))
    tried, deleted = [], []

    class Store:
        backend = "s3"

        async def delete(self, ref):
            tried.append(ref)
            if len(tried) <= blob_mutation._STORE_DOWN_AFTER:
                raise OSError("store is down")
            deleted.append(ref)

    store = Store()
    await blob_mutation._delete_all([(store, str(n)) for n in range(8)])
    assert sorted(deleted) == [str(n) for n in range(8)]
    assert "could not delete" not in caplog.text


class _RefusingStore:
    backend = "s3"

    def __init__(self, refused):
        self.refused, self.deleted = refused, []

    async def delete(self, ref):
        if ref in self.refused:
            raise OSError("access denied")
        self.deleted.append(ref)


async def test_files_that_never_go_do_not_keep_the_others(monkeypatch, caplog):
    monkeypatch.setattr(blob_mutation, "_RETRY_PAUSES_S", (0.0,))
    store = _RefusingStore({"0", "1", "2"})
    await blob_mutation._delete_all([(store, str(n)) for n in range(8)])
    assert store.deleted == ["3", "4", "5", "6", "7"]
    assert caplog.text.count("could not delete") == 3


async def test_a_refused_delete_does_not_hold_the_request_for_the_retries(caplog):
    session = AsyncSession(info={blob_mutation._RELEASED: [(_RefusingStore({"0"}), "0")]})
    async with asyncio.timeout(2):  # the first pause alone is longer
        await blob_mutation.settle_blob_writes(session)
    assert "could not delete" not in caplog.text
    await drain_scheduled_settlements(timeout=0.05)
    assert "s3:0" in caplog.text


async def test_a_stopping_server_names_the_new_files_it_did_not_check(monkeypatch, caplog):
    async def waiting(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(blob_mutation, "grant_session_rls_family", waiting)
    store, column = _RefusingStore(set()), Document.storage_ref
    staged = [((store, str(n)), blob_mutation._Staged((), uuid.uuid4(), column)) for n in range(3)]
    blob_mutation._spawn(blob_mutation._delete_unreferenced(staged))
    await drain_scheduled_settlements(timeout=0.05)
    for n in range(3):
        assert f"s3:{n} may be unreferenced" in caplog.text


async def test_a_delete_with_an_unknown_outcome_names_its_file(
    client, blob_root, monkeypatch, caplog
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
    assert f"fs:{ref} may be unreferenced" in caplog.text


async def test_a_store_that_is_down_does_not_stop_another_stores_deletes(monkeypatch):
    monkeypatch.setattr(blob_mutation, "_RETRY_PAUSES_S", ())
    deleted = []

    class Store:
        def __init__(self, backend):
            self.backend = backend

        async def delete(self, ref):
            if self.backend == "s3":
                raise OSError("store is down")
            deleted.append(ref)

    s3, fs = Store("s3"), Store("fs")
    await blob_mutation._delete_all([*((s3, f"old{n}") for n in range(4)), (fs, "a"), (fs, "b")])
    assert deleted == ["a", "b"]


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
    await drain_scheduled_settlements()
    assert (blob_root / ref).exists() is not commits


async def test_a_stopping_server_names_the_files_it_leaves(client, blob_root, monkeypatch, caplog):
    token, family, member = await _ctx(client, "blob-stop@example.com")
    collection = await _add_collection(family, member, 3)
    monkeypatch.setattr(blob_mutation, "_SETTLE_WAIT_S", 0.05)
    _HangingDelete(monkeypatch)
    gone = await client.delete(
        f"/families/{family}/collections/{collection}?delete_documents=true", headers=_auth(token)
    )
    assert gone.status_code == 204, gone.text
    await drain_scheduled_settlements(timeout=0.05)
    for n in range(3):
        assert f"fs:{family}/{n}.bin" in caplog.text


async def test_a_backend_no_longer_configured_does_not_keep_the_row(
    client, blob_root, monkeypatch, caplog
):
    from app.services.meal_photo import prune_orphan_meal_photos

    monkeypatch.setattr(blob_mutation, "_RETRY_PAUSES_S", ())
    _, family, member = await _ctx(client, "blob-gone-backend@example.com")
    async with db.SessionLocal() as session:
        session.add_all(
            MealPhoto(
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                logged_on=datetime.date(2026, 10, 4),
                image_storage_backend=backend,
                image_storage_ref=f"{family}/{backend}.bin",
            )
            for backend in ("s3", "fs")
        )
        await session.commit()
        assert await prune_orphan_meal_photos(session, older_than_hours=-1) == 2
        await session.rollback()
        await drain_scheduled_settlements()
        # The rows still name both files: nothing may call them unreferenced.
        assert "s3.bin" not in caplog.text
        assert await prune_orphan_meal_photos(session, older_than_hours=-1) == 2
        await session.commit()
        assert not await session.scalar(select(func.count(MealPhoto.id)))
    await drain_scheduled_settlements()
    assert f"s3:{family}/s3.bin" in caplog.text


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
