"""Object storage for encrypted blobs (app/services/blobstore.py).

Covers the pluggable, opt-in blob backend wired into documents, member photos, and
workout routes:
  (a) default ("db") backend — bytes stay in the DB column, byte-for-byte unchanged;
  (b) "fs" backend — ciphertext lands as a file, the DB column is empty, download
      returns the exact original bytes, delete removes the file;
  (c) a legacy "db" row still downloads while the active backend is "fs" (per-row
      backend decides — backward compatibility);
  (d) member photos + workout routes count toward the storage quota.

The stored bytes are ALREADY ciphertext (encrypted through the crypto boundary before
they reach the store) — these tests assert the store never changes what round-trips.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import tracemalloc
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app import db
from app.models.document import Document
from app.models.exercise import WorkoutSession
from app.models.family import FamilyMember
from app.services.blob_mutation import run_due_blob_deletes
from app.services.blobstore import (
    BACKEND_DB,
    BACKEND_FS,
    BlobNotFound,
    DbBlobStore,
    FsBlobStore,
    new_ref,
)
from tests.account_acceptance import valid_acceptance
from tests.restore_helpers import restore_in_scope

# A valid 1x1 transparent PNG (same as test_photos).
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII="
)

DOC_BYTES = b"this is a private medical letter with lots of content" * 20


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _upload_doc(client, token, unit_id, self_id, *, data=DOC_BYTES):
    up = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("letter.txt", data, "text/plain")},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    return up.json()[0]["id"]


def _use_fs_everywhere(monkeypatch, tmp_path):
    """Point every wired service at ONE FsBlobStore rooted in tmp_path (the service modules
    bind get_blob_store at import, so patch each module's name)."""
    store = FsBlobStore(str(tmp_path))
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))
    for mod in ("app.services.documents", "app.services.photo", "app.services.exercise"):
        monkeypatch.setattr(f"{mod}.get_blob_store", lambda store=store: store)
    return store


# --- FsBlobStore unit behaviour ------------------------------------------------


@pytest.mark.asyncio
async def test_fsblobstore_stores_a_file_from_its_position(tmp_path):
    store, ref = FsBlobStore(str(tmp_path)), new_ref(uuid.uuid4())
    source = io.BytesIO(b"skipped" + b"x" * 3_000_000)
    source.seek(7)
    await store.put(ref, source)
    assert await store.get(ref) == b"x" * 3_000_000
    with pytest.raises(BlobNotFound):
        _ = [chunk async for chunk in store.iter_chunks(new_ref(uuid.uuid4()))]


@pytest.mark.asyncio
async def test_fsblobstore_put_get_delete(tmp_path):
    store = FsBlobStore(str(tmp_path))
    ref = new_ref(uuid.uuid4())
    assert "/" in ref and ref.endswith(".bin")
    await store.put(ref, b"\x00\x01ciphertext-bytes\xff")
    assert (tmp_path / ref).is_file()
    assert await store.get(ref) == b"\x00\x01ciphertext-bytes\xff"
    await store.delete(ref)
    assert not (tmp_path / ref).exists()
    await store.delete(ref)  # idempotent (missing_ok)
    with pytest.raises(BlobNotFound):
        await store.get(ref)


@pytest.mark.asyncio
async def test_deleting_a_file_removes_what_a_killed_write_left(tmp_path):
    store = FsBlobStore(str(tmp_path))
    ref = new_ref(uuid.uuid4())
    await store.put(ref, b"sealed")
    (tmp_path / f"{ref}.tmp").write_bytes(b"sea")
    await store.delete(ref)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.asyncio
async def test_fsblobstore_rejects_path_traversal(tmp_path):
    store = FsBlobStore(str(tmp_path))
    for bad in ("../escape.bin", "a/../../etc/passwd", "/abs/path.bin", "..\\win.bin"):
        with pytest.raises(ValueError):
            await store.put(bad, b"x")


def test_dbblobstore_is_the_default_backend():
    assert DbBlobStore().backend == BACKEND_DB


# --- (a) default DB backend: unchanged round-trip ------------------------------


@pytest.mark.asyncio
async def test_document_db_backend_roundtrip(client):
    token, unit_id, self_id = await _ctx(client, "dbdoc@example.com")
    doc_id = await _upload_doc(client, token, unit_id, self_id)

    # Download returns the exact original bytes.
    got = await client.get(f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token))
    assert got.status_code == 200
    assert got.content == DOC_BYTES

    # The row keeps its ciphertext in the DB column; backend recorded as "db"; no external ref.
    async with db.SessionLocal() as s:
        doc = await s.get(Document, uuid.UUID(doc_id))
        assert doc.storage_backend == BACKEND_DB
        assert doc.storage_ref is None
        blob = (
            await s.execute(
                select(Document.content_ciphertext).where(Document.id == uuid.UUID(doc_id))
            )
        ).scalar_one()
        assert blob and blob != DOC_BYTES  # present + encrypted (not plaintext)


# --- (b) fs backend: bytes as a file, empty column, exact round-trip, delete ---


@pytest.mark.asyncio
async def test_document_fs_backend_roundtrip(client, tmp_path, monkeypatch):
    store = _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id = await _ctx(client, "fsdoc@example.com")
    doc_id = await _upload_doc(client, token, unit_id, self_id)

    # The (encrypted) bytes are on the filesystem; the DB column is empty.
    async with db.SessionLocal() as s:
        doc = await s.get(Document, uuid.UUID(doc_id))
        assert doc.storage_backend == BACKEND_FS
        assert doc.storage_ref and (tmp_path / doc.storage_ref).is_file()
        assert doc.storage_ref.startswith(f"{unit_id}/")  # family-scoped
        col = (
            await s.execute(
                select(Document.content_ciphertext).where(Document.id == uuid.UUID(doc_id))
            )
        ).scalar_one()
        assert col == b""  # nothing in the DB column
        ref = doc.storage_ref

    # The file holds ciphertext, not plaintext.
    assert (tmp_path / ref).read_bytes() != DOC_BYTES

    # Download decrypts the fs blob → exact original bytes.
    got = await client.get(f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token))
    assert got.status_code == 200
    assert got.content == DOC_BYTES

    # Deleting the document removes the fs blob.
    gone = await client.delete(f"/families/{unit_id}/documents/{doc_id}", headers=_auth(token))
    assert gone.status_code == 204
    await run_due_blob_deletes()
    assert not (tmp_path / ref).exists()
    _ = store  # keep the shared instance referenced


# --- (c) legacy DB row reads under the fs backend ------------------------------


@pytest.mark.asyncio
async def test_legacy_db_document_downloads_under_fs_backend(client, tmp_path, monkeypatch):
    # Upload with the DEFAULT (db) backend — bytes go to the column.
    token, unit_id, self_id = await _ctx(client, "legacy@example.com")
    doc_id = await _upload_doc(client, token, unit_id, self_id)
    async with db.SessionLocal() as s:
        assert (await s.get(Document, uuid.UUID(doc_id))).storage_backend == BACKEND_DB

    # Now flip the active backend to fs. The legacy row's OWN backend is still "db",
    # so it must keep reading from the column (no store lookup for a missing ref).
    _use_fs_everywhere(monkeypatch, tmp_path)
    got = await client.get(f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token))
    assert got.status_code == 200
    assert got.content == DOC_BYTES


# --- photo on the fs backend ---------------------------------------------------


@pytest.mark.asyncio
async def test_photo_fs_backend_roundtrip_and_delete(client, tmp_path, monkeypatch):
    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id = await _ctx(client, "fsphoto@example.com")

    up = await client.put(
        f"/families/{unit_id}/members/{self_id}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=_auth(token),
    )
    assert up.status_code == 200, up.text

    async with db.SessionLocal() as s:
        m = await s.get(FamilyMember, uuid.UUID(self_id))
        assert m.photo_storage_backend == BACKEND_FS
        assert m.photo_storage_ref and (tmp_path / m.photo_storage_ref).is_file()
        assert m.photo_size_bytes == len(PNG)
        col = (
            await s.execute(
                select(FamilyMember.photo_ciphertext).where(FamilyMember.id == uuid.UUID(self_id))
            )
        ).scalar_one()
        assert col is None  # empty column under fs
        ref = m.photo_storage_ref

    # Round-trips to the exact bytes.
    got = await client.get(f"/families/{unit_id}/members/{self_id}/photo", headers=_auth(token))
    assert got.status_code == 200 and got.content == PNG

    # Delete via the API clears the fs blob (clear_member_photo is in the service we own).
    rm = await client.delete(f"/families/{unit_id}/members/{self_id}/photo", headers=_auth(token))
    assert rm.status_code == 204
    await run_due_blob_deletes()
    assert not (tmp_path / ref).exists()


# --- route on the fs backend ---------------------------------------------------

ROUTE = [
    {"lat": 51.5, "lng": -0.10, "ele": 10, "t": 0},
    {"lat": 51.501, "lng": -0.10, "ele": 12, "t": 60},
    {"lat": 51.502, "lng": -0.10, "ele": 11, "t": 120},
]


@pytest.mark.asyncio
async def test_route_fs_backend_roundtrip(client, tmp_path, monkeypatch):
    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id = await _ctx(client, "fsroute@example.com")
    created = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": "2026-01-01",
            "activity_type": "running",
            "route": ROUTE,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert created.json()["has_route"] is True

    async with db.SessionLocal() as s:
        ws = await s.get(WorkoutSession, uuid.UUID(sid))
        assert ws.route_storage_backend == BACKEND_FS
        assert ws.route_storage_ref and (tmp_path / ws.route_storage_ref).is_file()
        assert ws.route_size_bytes > 0

    # Lazy route fetch decrypts the fs blob back to the points.
    got = await client.get(
        f"/families/{unit_id}/workout-sessions/{sid}/route", headers=_auth(token)
    )
    assert got.status_code == 200
    pts = got.json()["points"]
    assert len(pts) == 3 and pts[0]["lat"] == 51.5


# --- (d) quota counts photos + routes -----------------------------------------


async def _usage(client, token, unit_id) -> dict:
    return (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()


@pytest.mark.asyncio
async def test_quota_counts_photo_and_route(client):
    # Default (db) backend — metering must work regardless of backend.
    token, unit_id, self_id = await _ctx(client, "quota@example.com")
    assert (await _usage(client, token, unit_id))["storage_used_bytes"] == 0

    # A profile photo counts its plaintext size.
    await client.put(
        f"/families/{unit_id}/members/{self_id}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=_auth(token),
    )
    after_photo = (await _usage(client, token, unit_id))["storage_used_bytes"]
    assert after_photo == len(PNG)

    # A workout route adds more.
    await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": "2026-01-02",
            "activity_type": "running",
            "route": ROUTE,
        },
        headers=_auth(token),
    )
    after_route = (await _usage(client, token, unit_id))["storage_used_bytes"]
    assert after_route > after_photo


@pytest.mark.asyncio
async def test_photo_counts_against_storage_quota(client):
    """ensure_storage must count the existing photo, not just documents."""
    token, unit_id, self_id = await _ctx(client, "quotaenf@example.com")
    await client.put(
        f"/families/{unit_id}/members/{self_id}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=_auth(token),
    )
    # Set the quota to just above the photo: a further document upload must be blocked.
    async with db.SessionLocal() as s:
        from app.models.family import Family

        fam = await s.get(Family, uuid.UUID(unit_id))
        fam.storage_quota_bytes = len(PNG) + 3
        await s.commit()

    blocked = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("x.txt", b"more than three bytes here", "text/plain")},
        headers=_auth(token),
    )
    assert blocked.status_code == 413


# --- (e) fs-offloaded blobs survive the cold egress paths (backup / portable archive) ---


@pytest.mark.asyncio
async def test_fs_document_bytes_survive_portable_archive_and_backup(client, tmp_path, monkeypatch):
    """Under the fs backend, a document's bytes must still ride the portable archive AND
    the encrypted backup — the egress paths read the blob backend-aware, so an offloaded
    document is never silently omitted (the dangerous-if-missed case)."""
    import zipfile

    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id = await _ctx(client, "fsegress@example.com")
    doc_id = await _upload_doc(client, token, unit_id, self_id)

    from app.backup.archive import create_backup_archive
    from app.export.portable import build_portable_archive
    from app.security.principal import Principal

    principal = Principal.user((await client.get("/me", headers=_auth(token))).json()["id"])
    fam_uuid = uuid.UUID(unit_id)

    # Portable archive: the raw (decrypted) document file is present with its bytes.
    async with db.SessionLocal() as s:
        spool, _name = await build_portable_archive(s, fam_uuid, principal)
    try:
        spool.seek(0)
        with zipfile.ZipFile(spool) as zf:
            doc_entries = [
                n for n in zf.namelist() if n.startswith("documents/") and doc_id[:8] in n
            ]
            assert doc_entries, f"document missing from portable archive: {zf.namelist()}"
            assert zf.read(doc_entries[0]) == DOC_BYTES
    finally:
        spool.close()

    # Encrypted backup (v2 zip): the ciphertext member is present and non-empty.
    async with db.SessionLocal() as s:
        bspool, _bname = await create_backup_archive(s, fam_uuid, principal)
    try:
        bspool.seek(0)
        with zipfile.ZipFile(bspool) as zf:
            bin_member = f"documents/{doc_id}.bin"
            assert bin_member in zf.namelist(), f"backup missing doc blob: {zf.namelist()}"
            assert len(zf.read(bin_member)) > 0
    finally:
        bspool.close()


async def _register(client, email: str):
    """Register a unit AND capture the recovery phrase (needed to restore a backup)."""
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert reg.status_code == 201, reg.text
    token, recovery = reg.json()["access_token"], reg.json()["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id, recovery


@pytest.mark.asyncio
async def test_fs_photo_survives_portable_archive_and_backup_restore(
    client, db_session, tmp_path, monkeypatch
):
    """Under the fs backend, a member PHOTO must ride the portable archive (decrypted photos/
    entry) AND the encrypted backup — round-tripping when restored onto a FRESH instance (the
    inlined ciphertext restores as a valid db-backed row). The dangerous-if-missed case: an
    fs-offloaded photo silently dumping empty."""
    import zipfile

    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id, recovery = await _register(client, "fsphotoegress@example.com")

    up = await client.put(
        f"/families/{unit_id}/members/{self_id}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=_auth(token),
    )
    assert up.status_code == 200, up.text

    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.export.portable import build_portable_archive
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    principal = Principal.user((await client.get("/me", headers=_auth(token))).json()["id"])
    fam_uuid = uuid.UUID(unit_id)

    # Portable archive: the decrypted photo is present under photos/ with the exact bytes.
    async with db.SessionLocal() as s:
        spool, _name = await build_portable_archive(s, fam_uuid, principal)
    try:
        spool.seek(0)
        with zipfile.ZipFile(spool) as zf:
            photo_entries = [n for n in zf.namelist() if n.startswith("photos/")]
            assert photo_entries, f"photo missing from portable archive: {zf.namelist()}"
            assert zf.read(photo_entries[0]) == PNG
    finally:
        spool.close()

    # Encrypted backup: the member row carries the inlined photo ciphertext (non-empty).
    async with db.SessionLocal() as s:
        bspool, _bname = await create_backup_archive(s, fam_uuid, principal)
        await s.commit()
    blob = bspool.read()
    bspool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        member_row = next(r for r in manifest["tables"]["family_members"] if r["id"] == self_id)
        assert member_row["photo_ciphertext"], "photo ciphertext missing from backup manifest"

    # Restore onto a FRESH instance and confirm the photo decrypts back to the exact bytes.
    restored = await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    assert str(restored) == unit_id
    member = (
        await db_session.execute(
            select(FamilyMember)
            .where(FamilyMember.id == uuid.UUID(self_id))
            .options(undefer(FamilyMember.photo_ciphertext))
        )
    ).scalar_one()
    # The inlined blob restores as a valid db-backed row (no fs ref on the fresh instance).
    assert member.photo_storage_backend == BACKEND_DB
    assert member.photo_storage_ref is None
    async with open_family_cipher(
        db_session, fam_uuid, Principal.worker("verify"), reason="restore-verify"
    ) as cipher:
        assert (
            cipher.decrypt(member.photo_ciphertext, context=member.photo_aad("photo_ciphertext"))
            == PNG
        )


@pytest.mark.asyncio
async def test_fs_route_survives_portable_archive(client, tmp_path, monkeypatch):
    """Under the fs backend, a workout ROUTE's points must ride the portable archive (the export
    reads the offloaded track backend-aware, not the empty DB column)."""
    import zipfile

    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id, _ = await _register(client, "fsrouteegress@example.com")
    created = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": "2026-01-03",
            "activity_type": "running",
            "route": ROUTE,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text

    from app.export.portable import build_portable_archive
    from app.security.principal import Principal

    principal = Principal.user((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as s:
        spool, _name = await build_portable_archive(s, uuid.UUID(unit_id), principal)
    try:
        spool.seek(0)
        with zipfile.ZipFile(spool) as zf:
            workouts = json.loads(zf.read("data/workouts.json"))
        assert len(workouts) == 1
        pts = workouts[0]["route"]
        assert pts and len(pts) == 3 and pts[0]["lat"] == 51.5
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_fs_delete_removes_files_via_api(client, tmp_path, monkeypatch):
    """Deleting a document / workout session through the API must remove its fs blob (no orphan
    disk leak). Exercises the API delete paths, not just the service helpers."""
    _use_fs_everywhere(monkeypatch, tmp_path)
    token, unit_id, self_id, _ = await _register(client, "fsdelete@example.com")

    doc_id = await _upload_doc(client, token, unit_id, self_id)
    created = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": "2026-01-04",
            "activity_type": "running",
            "route": ROUTE,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]

    async with db.SessionLocal() as s:
        doc_ref = (await s.get(Document, uuid.UUID(doc_id))).storage_ref
        route_ref = (await s.get(WorkoutSession, uuid.UUID(sid))).route_storage_ref
    assert doc_ref and (tmp_path / doc_ref).is_file()
    assert route_ref and (tmp_path / route_ref).is_file()

    rm_doc = await client.delete(f"/families/{unit_id}/documents/{doc_id}", headers=_auth(token))
    assert rm_doc.status_code == 204
    rm_ws = await client.delete(f"/families/{unit_id}/workout-sessions/{sid}", headers=_auth(token))
    assert rm_ws.status_code == 204

    await run_due_blob_deletes()
    assert not (tmp_path / doc_ref).exists()
    assert not (tmp_path / route_ref).exists()


# --- S3-compatible backend (AWS S3 / MinIO / any S3-compatible store) ------------------------


class _FakeS3ClientError(Exception):
    def __init__(self, code: str) -> None:
        self.response = {"Error": {"Code": code}}
        super().__init__(code)


class _FakeS3Client:
    """A tiny in-memory stand-in for boto3's S3 client (no network, no boto3)."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> None:  # noqa: N803
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803
        if (Bucket, Key) not in self.objects:
            raise _FakeS3ClientError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, Bucket: str, Key: str) -> None:  # noqa: N803
        self.objects.pop((Bucket, Key), None)


@pytest.mark.asyncio
async def test_s3_blob_store_roundtrip():
    from app.services.blobstore import BACKEND_S3, BlobNotFound, S3BlobStore

    client = _FakeS3Client()
    store = S3BlobStore(bucket="mybucket", client=client)
    assert store.backend == BACKEND_S3
    ref = "fam-1/deadbeef.bin"
    await store.put(ref, b"ciphertext-bytes")
    assert client.objects[("mybucket", ref)] == b"ciphertext-bytes"  # only ciphertext stored
    assert await store.get(ref) == b"ciphertext-bytes"
    await store.delete(ref)
    with pytest.raises(BlobNotFound):
        await store.get(ref)


async def test_s3_sends_a_large_file_without_holding_it(tmp_path, monkeypatch):
    """The real client against a bucket on this machine."""
    boto3 = pytest.importorskip("boto3")
    from app.services.blobstore import S3BlobStore

    received = hashlib.sha256()

    class Bucket(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_PUT(self):  # noqa: N802
            left = int(self.headers["Content-Length"])
            while left:
                piece = self.rfile.read(min(left, 1 << 16))
                received.update(piece)
                left -= len(piece)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args): ...

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Bucket)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        store = S3BlobStore(
            bucket="mybucket",
            client=boto3.client(
                "s3",
                endpoint_url=f"http://127.0.0.1:{server.server_port}",
                region_name="eu-west-1",
                aws_access_key_id="k",
                aws_secret_access_key="s",  # noqa: S106
            ),
        )
        await store.put("fam/first.bin", b"")  # the client's own set-up is not measured
        sent = hashlib.sha256()
        with (tmp_path / "large").open("w+b") as large:
            for _ in range(100):
                piece = os.urandom(10**6)
                sent.update(piece)
                large.write(piece)
            large.seek(0)
            received = hashlib.sha256()
            tracemalloc.start()
            try:
                await store.put("fam/large.zip.enc", large)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
    finally:
        server.shutdown()
        server.server_close()
    assert received.digest() == sent.digest()
    assert peak < 8 * 2**20


@pytest.mark.parametrize("reader", ["get", "iter_chunks"])
@pytest.mark.parametrize("code", ["NoSuchKey", "NotFound", "404", "AccessDenied", "SlowDown"])
async def test_s3_readers_translate_only_missing_objects(reader, code):
    from app.services.blobstore import S3BlobStore

    class MissingClient:
        def get_object(self, **kwargs):
            raise _FakeS3ClientError(code)

    store = S3BlobStore(bucket="synthetic", client=MissingClient())
    error = BlobNotFound if code in {"NoSuchKey", "NotFound", "404"} else _FakeS3ClientError
    with pytest.raises(error):
        if reader == "get":
            await store.get("family/missing.bin")
        else:
            _ = [chunk async for chunk in store.iter_chunks("family/missing.bin")]


def test_get_blob_store_selects_s3(monkeypatch):
    from app.config import get_settings
    from app.services import blobstore

    created: dict = {}

    class _Stub(blobstore.BlobStore):
        backend = "s3"

        def __init__(self, **kw):
            created.update(kw)

        async def put(self, ref, data): ...
        async def get(self, ref): ...
        async def iter_chunks(self, ref):
            yield b""

        async def delete(self, ref): ...

        async def list_refs(self, prefix):
            return []

    monkeypatch.setattr(blobstore, "S3BlobStore", _Stub)
    monkeypatch.setattr(blobstore, "_s3_store", blobstore._s3_store.__wrapped__)
    s = get_settings()
    monkeypatch.setattr(s, "blob_backend", "s3", raising=False)
    monkeypatch.setattr(s, "blob_s3_bucket", "mybucket", raising=False)
    monkeypatch.setattr(
        s, "blob_s3_endpoint_url", "https://nyc3.storage.example.net", raising=False
    )
    store = blobstore.get_blob_store()
    assert store.backend == "s3"
    assert created["bucket"] == "mybucket"
    assert created["endpoint_url"] == "https://nyc3.storage.example.net"
    # No bucket → refuse to guess.
    monkeypatch.setattr(s, "blob_s3_bucket", None, raising=False)
    with pytest.raises(RuntimeError):
        blobstore.get_blob_store()


pytestmark = pytest.mark.usefixtures("host_restore_runner")


async def test_fs_chunk_reader_never_closes_the_file_under_an_in_flight_read(tmp_path, monkeypatch):
    """A cancelled public download used to leave ``iter_chunks`` while its
    ``asyncio.to_thread`` read still ran, closing the file under that read. The read now
    completes before the cancellation propagates and the file closes."""
    import asyncio
    import threading
    from pathlib import Path

    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path))
    ref = f"{uuid.uuid4()}/{uuid.uuid4()}.bin"
    await store.put(ref, b"x" * 200_000)
    started, finish = threading.Event(), threading.Event()
    events: list[str] = []

    class SlowFile(io.BytesIO):
        def read(self, size=-1):  # type: ignore[no-untyped-def]
            started.set()
            assert finish.wait(10)
            events.append("read-done")
            return super().read(size)

        def close(self):  # type: ignore[no-untyped-def]
            events.append("closed")
            super().close()

    real_open = Path.open

    def slow_open(self, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        if mode == "rb" and str(self).endswith(".bin"):
            return SlowFile(real_open(self, "rb").read())
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", slow_open)

    async def consume():
        async for _ in store.iter_chunks(ref):
            pass

    task = asyncio.create_task(consume())
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert events == []  # still reading: not closed underneath it
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["read-done", "closed"]


async def test_s3_chunk_reader_closes_a_body_that_arrives_after_cancellation():
    """S3 ``get_object`` returns a pooled streaming body. When the consumer is cancelled
    while ``get_object`` is in flight, the body that arrives late is closed, not left
    holding the connection until garbage collection. No network: a stub client."""
    import asyncio
    import threading

    from app.services.blobstore import S3BlobStore

    started, finish = threading.Event(), threading.Event()
    events: list[str] = []

    class Body(io.BytesIO):
        def close(self):  # type: ignore[no-untyped-def]
            events.append("body-closed")
            super().close()

    class Client:
        def get_object(self, *, Bucket, Key):  # type: ignore[no-untyped-def]  # noqa: N803
            started.set()
            assert finish.wait(10)
            events.append("got")
            return {"Body": Body(b"ciphertext")}

    store = S3BlobStore(bucket="b", client=Client())

    async def consume():
        async for _ in store.iter_chunks("f/x.bin"):
            events.append("chunk")

    task = asyncio.create_task(consume())
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["got", "body-closed"]
