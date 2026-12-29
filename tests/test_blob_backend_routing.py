"""A stored blob is read and deleted on the backend its row recorded, never the active one:
switching DM_BLOB_BACKEND must not break reads of older files or orphan their deletes."""

from types import SimpleNamespace

import pytest

import app.db as db
from app.services import blob_mutation, documents, exercise, export_jobs, meal_photo, photo
from app.services.blob_mutation import run_due_blob_deletes
from app.services.inbound_mail import storage as inbound_storage


class _Store:
    def __init__(self, calls, backend):
        self.calls, self.backend = calls, backend

    async def get(self, ref):
        self.calls.append(("get", self.backend, ref))
        return b"ciphertext"

    async def iter_chunks(self, ref):
        yield await self.get(ref)

    async def delete(self, ref):
        self.calls.append(("delete", self.backend, ref))


@pytest.fixture
def calls(monkeypatch):
    seen: list[tuple[str, str, str]] = []

    def active():
        raise AssertionError("the active backend must not decide where an old blob lives")

    for module in (documents, exercise, export_jobs, inbound_storage, meal_photo, photo):
        monkeypatch.setattr(module, "get_blob_store", active)
        monkeypatch.setattr(module, "blob_store_for", lambda backend: _Store(seen, backend))
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: _Store(seen, backend))
    return seen


async def test_documents_read_and_delete_on_their_recorded_backend(client, calls):
    doc = SimpleNamespace(file_available=True, storage_backend="fs", storage_ref="fam/doc")
    assert await documents.load_document_blob(None, doc) == b"ciphertext"
    async with db.SessionLocal() as session:
        await session.begin()
        documents.delete_document_blob(session, doc)
        assert calls == [("get", "fs", "fam/doc")]  # never before the commit
        await session.commit()
    await run_due_blob_deletes()
    assert calls == [("get", "fs", "fam/doc"), ("delete", "fs", "fam/doc")]


async def test_member_photos_read_on_their_recorded_backend(calls):
    member = SimpleNamespace(photo_storage_backend="s3", photo_storage_ref="fam/photo")
    assert await photo.load_photo_ciphertext(None, member) == b"ciphertext"
    assert calls == [("get", "s3", "fam/photo")]


async def test_export_artifacts_read_and_delete_on_their_recorded_backend(calls):
    job = SimpleNamespace(id="job", storage_backend="s3", artifact_ref="fam/export")
    with await export_jobs.load_artifact(job) as stored:
        assert stored.read() == b"ciphertext"
    await export_jobs.delete_artifact(job)
    assert calls == [("get", "s3", "fam/export"), ("delete", "s3", "fam/export")]


@pytest.mark.parametrize(
    ("load", "prefix"),
    [
        (inbound_storage.load_raw_ciphertext, "raw"),
        (exercise.load_route_ciphertext, "route"),
        (meal_photo.load_meal_photo_ciphertext, "image"),
    ],
)
async def test_emails_routes_and_meal_photos_read_on_their_recorded_backend(calls, load, prefix):
    row = SimpleNamespace(
        **{f"{prefix}_storage_backend": "fs", f"{prefix}_storage_ref": "fam/file"}
    )
    assert await load(None, row) == b"ciphertext"
    assert calls == [("get", "fs", "fam/file")]
