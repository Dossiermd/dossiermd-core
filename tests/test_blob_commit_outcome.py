"""A new file survives a COMMIT whose acknowledgement was lost.

``blob_mutation`` deletes a staged file when its transaction rolls back. A commit that raised
is not a rollback: the server may have committed before the connection dropped, and the saved
row then points at the file. Only a row known not to exist lets the file go."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.engine.base import RootTransaction
from sqlalchemy.exc import OperationalError

from app import db
from app.config import get_settings
from app.models.family import FamilyMember
from app.services import blob_mutation
from app.services.blob_mutation import drain_scheduled_settlements
from app.services.blobstore import FsBlobStore
from tests.test_idempotency import _auth, _ctx

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def blob_root(tmp_path, monkeypatch):
    root = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(root))
    return root


def _files(root) -> list:
    return [p for p in root.rglob("*") if p.is_file()]


def _lose_the_commit_after_staging(monkeypatch, *, lands: bool) -> list[bool]:
    """The first root COMMIT after a file is stored raises like a dropped connection, with
    (``lands``) or without the server having committed."""
    armed: list[bool] = []
    lost: list[bool] = []
    put, commit = FsBlobStore.put, RootTransaction._do_commit

    async def arming_put(self, ref, data):
        await put(self, ref, data)
        armed.append(True)

    def losing_commit(self):
        if not armed or lost:
            return commit(self)
        lost.append(True)
        if lands:
            commit(self)
        raise OperationalError("COMMIT", {}, ConnectionError("connection is closed"))

    monkeypatch.setattr(FsBlobStore, "put", arming_put)
    monkeypatch.setattr(RootTransaction, "_do_commit", losing_commit)
    return lost


async def _upload(client, token, family, member):
    return await client.put(
        f"/families/{family}/members/{member}/photo",
        files={"file": ("photo.png", _PNG, "image/png")},
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_a_commit_that_landed_but_raised_keeps_the_file(client, blob_root, monkeypatch):
    token, family, member = await _ctx(client, "blob-landed@example.com")
    lost = _lose_the_commit_after_staging(monkeypatch, lands=True)
    assert (await _upload(client, token, family, member)).status_code == 500
    await drain_scheduled_settlements()
    assert lost
    assert len(_files(blob_root)) == 1
    read = await client.get(f"/families/{family}/members/{member}/photo", headers=_auth(token))
    assert read.status_code == 200, read.text
    assert read.content == _PNG


@pytest.mark.asyncio
async def test_a_failed_commit_that_did_not_land_removes_the_file(client, blob_root, monkeypatch):
    token, family, member = await _ctx(client, "blob-not-landed@example.com")
    lost = _lose_the_commit_after_staging(monkeypatch, lands=False)
    assert (await _upload(client, token, family, member)).status_code == 500
    await drain_scheduled_settlements()
    assert lost
    assert _files(blob_root) == []


@pytest.mark.asyncio
async def test_an_outcome_nobody_can_check_keeps_the_file(client, blob_root, monkeypatch):
    token, family, member = await _ctx(client, "blob-unknown@example.com")
    _lose_the_commit_after_staging(monkeypatch, lands=False)

    async def unreachable(*args, **kwargs):
        raise OperationalError("SELECT", {}, ConnectionError("still down"))

    monkeypatch.setattr(blob_mutation, "acquire_family_crypto_lock", unreachable)
    assert (await _upload(client, token, family, member)).status_code == 500
    await drain_scheduled_settlements()
    assert len(_files(blob_root)) == 1


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("lands", [True, False])
async def test_the_check_waits_for_a_commit_still_running_on_the_server(pg_client, tmp_path, lands):
    """The connection can drop while the server is still committing: a read at that moment
    finds no row. The check queues behind the writer's family lock, so it sees the outcome."""
    from app.security.locks import acquire_family_crypto_lock

    _, family, member = await _ctx(pg_client, f"blob-inflight-{uuid.uuid4().hex}@example.com")
    family_id = uuid.UUID(family)
    store = FsBlobStore(str(tmp_path))
    async with db.SessionLocal() as writer:
        await acquire_family_crypto_lock(writer, family_id, blocking=True)
        ref = await blob_mutation.stage_blob(
            writer,
            store=store,
            ref=f"{family}/inflight.bin",
            data=b"new",
            family_id=family_id,
            column=FamilyMember.photo_storage_ref,
        )
        row = await writer.get(FamilyMember, uuid.UUID(member))
        row.photo_storage_ref = ref
        await writer.flush()
        staged = list(writer.info[blob_mutation._STAGED].items())
        check = asyncio.create_task(blob_mutation._delete_unreferenced(staged))
        await asyncio.sleep(0.5)
        assert not check.done()
        assert len(_files(tmp_path)) == 1
        if lands:
            await writer.commit()
        else:
            await writer.rollback()
        await asyncio.wait_for(check, timeout=10)
    await drain_scheduled_settlements()
    assert len(_files(tmp_path)) == (1 if lands else 0)
