"""A new file stays exactly when the row naming it was committed.

It is queued for deletion in a commit of its own before it is written, and taken off the queue
in the caller's transaction. So a rollback, a crash and a commit that never landed all leave the
queue row behind, and a commit whose answer was lost does not. These need PostgreSQL: SQLite's
one test connection cannot commit apart."""

from __future__ import annotations

import ast
import asyncio
import datetime
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.exc import OperationalError

from app import db
from app.config import get_settings
from app.models.blob_delete import BlobDelete
from app.services import blobstore
from app.services.blob_mutation import run_due_blob_deletes, stage_blob
from app.services.blobstore import FsBlobStore
from tests.test_idempotency import _auth, _ctx

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def blob_root(tmp_path, monkeypatch):
    root = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(root))
    return root


def _files(root) -> set[str]:
    return {p.name for p in root.rglob("*.bin")}


def _later(**by):
    return datetime.datetime.now(datetime.UTC) + datetime.timedelta(**by)


async def _queued(ref):
    async with db.SessionLocal() as session:
        return len((await session.scalars(select(BlobDelete).where(BlobDelete.ref == ref))).all())


async def _stage(session, root, ref, data=b"new"):
    return await stage_blob(session, store=FsBlobStore(str(root)), ref=ref, data=data)


@pytest.mark.pg
@pytest.mark.parametrize("ending", ["commit", "rollback", "savepoint", "close"])
async def test_only_a_commit_keeps_a_new_file(pg_client, blob_root, ending):
    ref = f"{uuid.uuid4().hex}.bin"
    async with db.SessionLocal() as session:
        if ending == "savepoint":
            with pytest.raises(RuntimeError, match="refused"):
                async with session.begin_nested():
                    await _stage(session, blob_root, ref)
                    raise RuntimeError("refused")
            await session.commit()
        else:
            await _stage(session, blob_root, ref)
            if ending != "close":
                await getattr(session, ending)()
    kept = ending == "commit"
    assert await _queued(ref) == (0 if kept else 1)
    await run_due_blob_deletes()  # not yet: a write may still be under way
    assert _files(blob_root) == {ref}
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == ({ref} if kept else set())
    assert await _queued(ref) == 0


@pytest.mark.pg
@pytest.mark.parametrize("lands", [True, False])
async def test_a_commit_whose_answer_is_lost(pg_client, blob_root, monkeypatch, lands):
    """The upload answers 500 either way; the file stays only if its row is there."""
    token, family, member = await _ctx(pg_client, f"blob-lost-{uuid.uuid4().hex}@example.com")
    put, commit, armed, lost = FsBlobStore.put, RootTransaction._do_commit, [], []

    async def arming_put(self, ref, data):
        await put(self, ref, data)
        armed.append(ref)

    def losing_commit(self):
        if not armed or lost:
            return commit(self)
        lost.append(True)
        if lands:
            commit(self)
        else:
            self._connection_rollback_impl()
        raise OperationalError("COMMIT", {}, ConnectionError("connection is closed"))

    monkeypatch.setattr(FsBlobStore, "put", arming_put)
    monkeypatch.setattr(RootTransaction, "_do_commit", losing_commit)
    path = f"/families/{family}/members/{member}/photo"
    sent = await pg_client.put(
        path, files={"file": ("photo.png", _PNG, "image/png")}, headers=_auth(token)
    )
    assert sent.status_code == 500 and lost
    await run_due_blob_deletes(now=_later(hours=2))
    assert len(_files(blob_root)) == (1 if lands else 0)
    read = await pg_client.get(path, headers=_auth(token))
    assert read.status_code == (200 if lands else 404), read.text


@pytest.mark.pg
async def test_a_failed_write_is_cleaned_up_too(pg_client, blob_root, monkeypatch):
    """The store may have the file although the write raised."""
    ref, put = f"{uuid.uuid4().hex}.bin", FsBlobStore.put

    async def lost_answer(self, ref, data):
        await put(self, ref, data)
        raise OSError("connection reset")

    monkeypatch.setattr(FsBlobStore, "put", lost_answer)
    async with db.SessionLocal() as session:
        with pytest.raises(OSError, match="connection reset"):
            await _stage(session, blob_root, ref)
        await session.commit()
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == set() and await _queued(ref) == 0


@pytest.mark.pg
async def test_a_write_that_ends_after_its_request_was_cancelled(pg_client, blob_root, monkeypatch):
    """Cancelling the request does not stop the thread that writes the file."""
    ref = f"{uuid.uuid4().hex}.bin"
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    replace = blobstore.os.replace

    def blocked_replace(src, dst):
        started.set()
        assert release.wait(10)
        replace(src, dst)
        finished.set()

    async def upload():
        async with db.SessionLocal() as session:
            await _stage(session, blob_root, ref)

    monkeypatch.setattr(blobstore.os, "replace", blocked_replace)
    request = asyncio.create_task(upload())
    try:
        assert await asyncio.to_thread(started.wait, 10)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    finally:
        release.set()
    assert await asyncio.to_thread(finished.wait, 10)
    assert _files(blob_root) == {ref}
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == set() and await _queued(ref) == 0


@pytest.mark.pg
async def test_the_worker_leaves_a_file_whose_transaction_is_open(pg_client, blob_root):
    ref = f"{uuid.uuid4().hex}.bin"
    async with db.SessionLocal() as session:
        await _stage(session, blob_root, ref)
        await run_due_blob_deletes(now=_later(hours=2))
        assert _files(blob_root) == {ref}
        await session.commit()
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == {ref}


@pytest.mark.pg
@pytest.mark.parametrize("worker", ["claimed", "finished"])
async def test_a_write_slower_than_its_hold_is_refused(pg_client, blob_root, monkeypatch, worker):
    """The worker took the file for abandoned, so no row may name it, and what the slow write
    left behind goes as well."""
    ref, put = f"{uuid.uuid4().hex}.bin", FsBlobStore.put

    async def slow_put(self, ref, data):
        if worker == "finished":
            await run_due_blob_deletes(now=_later(hours=2))
        else:
            async with db.SessionLocal() as other:
                await other.execute(
                    update(BlobDelete)
                    .where(BlobDelete.ref == ref)
                    .values(next_attempt_at=_later(hours=2))
                )
                await other.commit()
        await put(self, ref, data)

    monkeypatch.setattr(FsBlobStore, "put", slow_put)
    async with db.SessionLocal() as session:
        with pytest.raises(TimeoutError):
            await _stage(session, blob_root, ref)
        await session.rollback()
    await run_due_blob_deletes(now=_later(hours=3))
    assert _files(blob_root) == set() and await _queued(ref) == 0


def test_every_new_file_is_staged():
    """A direct ``put`` leaves its file behind when the transaction does not commit."""
    reviewed = {
        "app/services/blob_mutation.py",  # stage_blob
        "app/services/outward.py",  # its own lease and sweep, on fixed names
        "app/services/erasure/ledger.py",  # the erasure ledger, committed before its request
        "app/backup/regional_restore.py",  # restores into an empty store
        "app/selfhost_cli.py",  # writes and deletes one probe
    }
    root = Path(__file__).resolve().parents[1]
    found = set()
    for path in (root / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "put"
                and "store" in ast.unparse(node.func.value)
            ):
                found.add(path.relative_to(root).as_posix())
    assert found == reviewed
