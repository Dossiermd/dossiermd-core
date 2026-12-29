"""A new file stays exactly when the row naming it was committed.

It is queued for deletion in a commit of its own before it is written, and taken off the queue
in the caller's transaction. So a rollback, a crash and a commit that never landed all leave the
queue row behind, and a commit whose answer was lost does not. These need PostgreSQL: SQLite's
one test connection cannot commit apart."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime
import io
import json
import threading
import uuid
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import get_settings
from app.models.blob_delete import BlobDelete
from app.models.document import Document
from app.models.exercise import WorkoutSession
from app.models.family import FamilyMember
from app.models.nutrition import MealPhoto
from app.services import blob_mutation, blobstore
from app.services.blob_mutation import run_due_blob_deletes, stage_blob, stage_blobs
from app.services.blobstore import FsBlobStore
from tests.recent_auth_cases import proof_headers
from tests.test_food_estimate import _upload_photo
from tests.test_idempotency import _auth, _ctx
from tests.test_portable import _import_file, _lab_and_workout_archive, _rewrite_dataset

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


async def _archive_with_every_kind_of_file(client, email):
    """A document, a photo of a person, a meal photo and a workout route."""
    token, unit, _, blob = await _lab_and_workout_archive(client, email)
    member = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()[0]["id"]
    photo = await client.put(
        f"/families/{unit}/members/{member}/photo",
        files={"file": ("photo.png", _PNG, "image/png")},
        headers=_auth(token),
    )
    assert photo.status_code == 200, photo.text
    document = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": member, "document_type": "other"},
        files={"file": ("letter.txt", b"a letter " * 50, "text/plain")},
        headers=_auth(token),
    )
    assert document.status_code == 201, document.text
    meal = await _upload_photo(client, token, unit, member)
    assert meal.status_code == 201, meal.text
    food = await client.post(
        f"/families/{unit}/food-entries",
        json={
            "member_id": member,
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "name": "Soup",
            "nutrients": {},
            "meal_photo_id": meal.json()["id"],
        },
        headers=_auth(token),
    )
    assert food.status_code == 201, food.text
    blob = await _export(client, token, unit)

    def add_route(rows):
        rows[0]["route"] = [{"lat": 51.5 + i / 1000, "lng": -0.1} for i in range(20)]
        return rows

    return _rewrite_dataset(blob, "workouts", add_route)


async def _export(client, token, unit):
    answer = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert answer.status_code == 200, answer.text
    return answer.content


def _contents(blob):
    """The bytes of every file in an archive, and its workout routes."""
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        files = [
            archive.read(name)
            for name in archive.namelist()
            if name.startswith(("documents/", "photos/", "meal-photos/"))
        ]
        routes = [row["route"] for row in json.loads(archive.read("data/workouts.json"))]
    return sorted(files), routes


async def _stored_files(unit):
    """Backend, ref and column value of each imported file."""
    family = uuid.UUID(unit)
    async with db.SessionLocal() as session:
        rows = [
            (await session.execute(select(*columns).where(table.family_id == family, had))).all()
            for table, had, columns in (
                (
                    Document,
                    Document.file_available,
                    (Document.storage_backend, Document.storage_ref, Document.content_ciphertext),
                ),
                (
                    FamilyMember,
                    FamilyMember.has_photo,
                    (
                        FamilyMember.photo_storage_backend,
                        FamilyMember.photo_storage_ref,
                        FamilyMember.photo_ciphertext,
                    ),
                ),
                (
                    MealPhoto,
                    MealPhoto.image_size_bytes > 0,
                    (
                        MealPhoto.image_storage_backend,
                        MealPhoto.image_storage_ref,
                        MealPhoto.image_ciphertext,
                    ),
                ),
                (
                    WorkoutSession,
                    WorkoutSession.has_route,
                    (
                        WorkoutSession.route_storage_backend,
                        WorkoutSession.route_storage_ref,
                        WorkoutSession.route_ciphertext,
                    ),
                ),
            )
        ]
    assert [len(found) for found in rows] == [1, 1, 1, 1]
    return [tuple(found[0]) for found in rows]


@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_an_import_stores_files_on_the_configured_backend(
    client, blob_root, monkeypatch, backend
):
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    blob = await _archive_with_every_kind_of_file(client, "import-files-src@example.com")
    monkeypatch.setattr(get_settings(), "blob_backend", backend)
    monkeypatch.setattr("app.export.portable._FILE_BATCH", 3)  # one full batch and a rest
    token, unit, _ = await _ctx(client, "import-files-dst@example.com")
    imported = await _import_file(client, token, unit, blob)
    assert imported.status_code == 200, imported.text
    stored = await _stored_files(unit)
    assert {where for where, _, _ in stored} == {backend}
    if backend == "fs":
        assert {ref.rsplit("/", 1)[-1] for _, ref, _ in stored} == _files(blob_root)
        assert not any(column for _, _, column in stored)
    else:
        assert not any(ref for _, ref, _ in stored) and all(column for _, _, column in stored)
        assert not _files(blob_root)
    assert _contents(await _export(client, token, unit)) == _contents(blob)


@pytest.mark.pg
async def test_a_failed_import_leaves_no_files(pg_client, blob_root, monkeypatch):
    monkeypatch.setattr("app.api.data._require_archive_import_enabled", AsyncMock())
    tag = uuid.uuid4().hex
    blob = await _archive_with_every_kind_of_file(pg_client, f"import-fail-src-{tag}@example.com")
    before = _files(blob_root)
    token, unit, _ = await _ctx(pg_client, f"import-fail-dst-{tag}@example.com")
    commit, failed = AsyncSession.commit, []

    async def failing_commit(self):
        if len(_files(blob_root) - before) == 4 and not failed:
            failed.append(True)
            raise OperationalError("COMMIT", {}, ConnectionError("connection is closed"))
        await commit(self)

    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    refused = await _import_file(pg_client, token, unit, blob)
    assert refused.status_code == 500 and failed
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == before


async def test_an_archive_that_names_one_file_twice_is_refused(client, blob_root):
    blob = await _archive_with_every_kind_of_file(client, "import-twice-src@example.com")
    token, unit, _ = await _ctx(client, "import-twice-dst@example.com")
    before = _files(blob_root)
    refused = await _import_file(
        client,
        token,
        unit,
        _rewrite_dataset(blob, "documents", lambda rows: [*rows, rows[0] | {"id": "other"}]),
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "archive names one file in more than one place"
    assert _files(blob_root) == before


@pytest.mark.pg
@pytest.mark.parametrize("fails", [False, True])
async def test_files_stored_together_are_all_kept_or_all_removed(
    pg_client, blob_root, monkeypatch, fails
):
    refs = [f"{uuid.uuid4().hex}.bin" for _ in range(20)]
    put, now, most, holds = FsBlobStore.put, 0, 0, []
    queue = blob_mutation._queue_apart

    async def counted_put(self, ref, data):
        nonlocal now, most
        now += 1
        most = max(most, now)
        await put(self, ref, data)
        now -= 1
        if fails and ref == refs[3]:
            raise OSError("connection reset")

    async def counted_queue(session, rows):
        holds.append(len(rows))
        await queue(session, rows)

    monkeypatch.setattr(FsBlobStore, "put", counted_put)
    monkeypatch.setattr(blob_mutation, "_queue_apart", counted_queue)
    async with db.SessionLocal() as session:
        with pytest.raises(OSError) if fails else contextlib.nullcontext():
            await stage_blobs(
                session, store=FsBlobStore(str(blob_root)), files=dict.fromkeys(refs, b"new")
            )
        assert now == 0  # no write is still under way
        await session.commit()
    assert holds == [20] and 1 < most <= 3
    written = _files(blob_root)
    assert len(written) < 10 if fails else written == set(refs)  # it stops at the first failure
    await run_due_blob_deletes(now=_later(hours=2))
    assert _files(blob_root) == (set() if fails else set(refs))
