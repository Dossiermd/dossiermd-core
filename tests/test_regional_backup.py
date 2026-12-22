"""Regional backups, capture half: synthetic data, a filesystem or fake
S3 bucket, and a fake snapshot source. The real PostgreSQL 16 capture is
tests/test_regional_backup_pg.py."""

from __future__ import annotations

import base64
import contextlib
import datetime
import io
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from app.backup import regional
from app.backup.regional_crypto import decrypt_stream, open_key
from app.config import Settings, get_settings
from app.extensions import decoys
from app.services.blobstore import FsBlobStore, S3BlobStore

NOW = datetime.datetime(2026, 11, 17, 2, 0, tzinfo=datetime.UTC)
DUMP = b"PGDMP synthetic dump Alex Synthetic diagnosis sentinel" * 1000
FILE_SENTINEL = b"Synthetic Title Sentinel"
_KEYS: dict[int, rsa.RSAPrivateKey] = {}


def _private(bits: int = 3072) -> rsa.RSAPrivateKey:
    if bits not in _KEYS:
        _KEYS[bits] = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return _KEYS[bits]


def _public_pem(bits: int = 3072) -> str:
    return (
        _private(bits)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


def _private_pem() -> bytes:
    return _private().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture
def enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "regional_backup_bucket", "backups")
    monkeypatch.setattr(settings, "regional_backup_access_key", "AK")
    monkeypatch.setattr(settings, "regional_backup_secret_key", SecretStr("SK"))
    monkeypatch.setattr(settings, "regional_backup_custody_public_key", _public_pem())
    monkeypatch.setattr(settings, "backup_max_days", 35)
    return settings


class FakeSource:
    def __init__(self, refs: list[tuple[str, str]], *, created_at=NOW, held=True, dump=DUMP):
        self.refs, self.created_at, self.held, self.dump = refs, created_at, held, dump

    @contextlib.asynccontextmanager
    async def lock(self):
        yield self.held

    async def snapshot_and_dump(self, consume):
        import asyncio

        result = await asyncio.to_thread(consume, io.BytesIO(self.dump))
        return regional.Snapshot(self.created_at, "0368_head", sorted(self.refs)), result


@pytest.fixture
def world(tmp_path):
    """A filesystem blob store with three files (and one erasure ledger object) plus an empty
    filesystem bucket."""
    store = FsBlobStore(str(tmp_path / "blobs"))
    files = {}
    family = uuid.uuid4()
    for _ in range(3):
        ref = f"{family}/{uuid.uuid4().hex}.bin"
        files[ref] = os.urandom(64) + FILE_SENTINEL
        path = Path(store._resolve(ref))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[ref])
    ledger = f"erasure-ledger/{uuid.uuid4()}.json"
    path = Path(store._resolve(ledger))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"request_id": "x"}')
    files[ledger] = b'{"request_id": "x"}'
    bucket = regional.FsBucket(str(tmp_path / "bucket"))
    return {"store": store, "files": files, "bucket": bucket, "root": tmp_path / "bucket"}


async def _run(world, source=None, *, now=NOW, stores=None):
    refs = [(ref, "fs") for ref in world["files"] if not ref.startswith("erasure-ledger")]
    return await regional.run_regional_backup(
        source=source or FakeSource(refs, created_at=now),
        bucket=world["bucket"],
        stores=stores or {"fs": world["store"], regional.LEDGER: world["store"]},
        now=now,
    )


def _manifest(bucket: regional.FsBucket, set_id: str) -> tuple[dict, list[dict], list[str]]:
    with bucket.reader(regional.manifest_key(set_id)) as src:
        raw = src.read()
    whole = json.loads(raw)  # the streamed layout is still one JSON document
    copy = io.BytesIO(raw)
    entries = list(regional.manifest_blobs(copy))
    assert entries == whole["blobs"]
    header = regional.manifest_header(io.BytesIO(raw))
    return header, entries, whole["missing"]


def _decrypt(bucket, key: str, sealed: str) -> bytes:
    data_key = open_key(_private_pem(), base64.b64decode(sealed))
    out = io.BytesIO()
    with bucket.reader(key) as src:
        decrypt_stream(src, out, key=data_key, context=key.encode())
    return out.getvalue()


# --------------------------------------------------------------------------- settings


def test_disabled_until_bucket_credentials_and_custody_key_are_all_set(monkeypatch):
    settings = Settings()
    assert not settings.regional_backup_enabled()
    full = Settings(
        regional_backup_bucket="b",
        regional_backup_access_key="a",
        regional_backup_secret_key="s",
        regional_backup_custody_public_key=_public_pem(),
    )
    assert full.regional_backup_enabled()
    for blank in (
        "regional_backup_bucket",
        "regional_backup_access_key",
        "regional_backup_secret_key",
        "regional_backup_custody_public_key",
    ):
        values = {
            "regional_backup_bucket": "b",
            "regional_backup_access_key": "a",
            "regional_backup_secret_key": "s",
            "regional_backup_custody_public_key": _public_pem(),
            blank: "",
        }
        assert not Settings(**values).regional_backup_enabled(), blank


_FULL = {
    "regional_backup_bucket": "b",
    "regional_backup_access_key": "a",
    "regional_backup_secret_key": "s",
}


@pytest.mark.parametrize("bad", ["not a key", "PRIVATE", "SHORT"])
def test_a_bad_or_short_custody_key_disables_backups_with_one_error(bad, caplog):
    """A malformed value never fails Settings() (it would crash-loop the worker): backups are
    off, one error line names the setting, and the value is never echoed."""
    value = {
        "not a key": "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----",
        "PRIVATE": _private_pem().decode(),
        "SHORT": _public_pem(2048),
    }[bad]
    caplog.set_level(logging.ERROR, "dossiermd.config")
    settings = Settings(**_FULL, regional_backup_custody_public_key=value)
    assert not settings.regional_backup_enabled()
    errors = [r for r in caplog.records if r.name == "dossiermd.config"]
    assert len(errors) == 1
    assert "DM_REGIONAL_BACKUP_CUSTODY_PUBLIC_KEY" in errors[0].getMessage()
    assert "BEGIN" not in caplog.text and "AAAA" not in caplog.text


def test_a_custody_key_with_escaped_newlines_is_accepted():
    escaped = _public_pem().replace("\n", "\\n")
    assert Settings(
        regional_backup_custody_public_key=escaped
    ).regional_backup_custody_public_key == (_public_pem().strip())


@pytest.mark.parametrize("bad", ["http://hc.example/ping", "https://u:p@hc.example/ping"])
def test_a_heartbeat_that_is_not_plain_https_disables_backups(bad, caplog):
    caplog.set_level(logging.ERROR, "dossiermd.config")
    settings = Settings(
        **_FULL, regional_backup_custody_public_key=_public_pem(), regional_backup_heartbeat_url=bad
    )
    assert not settings.regional_backup_enabled()
    assert settings.regional_backup_heartbeat_url.get_secret_value() == ""
    assert "DM_REGIONAL_BACKUP_HEARTBEAT_URL" in caplog.text
    assert "hc.example" not in caplog.text and "u:p" not in caplog.text


def test_a_plain_https_heartbeat_is_kept():
    ok = Settings(
        **_FULL,
        regional_backup_custody_public_key=_public_pem(),
        regional_backup_heartbeat_url="https://hc.example/ping",
    )
    assert ok.regional_backup_enabled()
    assert ok.regional_backup_heartbeat_url.get_secret_value() == "https://hc.example/ping"


def test_production_needs_none_of_it():
    """Nothing about regional backups is required to boot."""
    source = Path(__file__).resolve().parents[1] / "app/config.py"
    body = source.read_text().split("def validate_for_production", 1)[1]
    assert "regional_backup" not in body


async def test_disabled_is_a_logged_no_op(world, caplog):
    caplog.set_level(logging.INFO, "dossiermd.backup.regional")
    assert await _run(world) is None
    assert "regional backups not configured" in caplog.text
    assert not world["root"].exists()


# --------------------------------------------------------------------------- capture


async def test_a_capture_writes_an_encrypted_verified_set(world, enabled):
    summary = await _run(world)
    assert summary is not None and summary["blobs"] == 4 and summary["new"] == 4
    header, entries, missing = _manifest(world["bucket"], summary["set_id"])
    assert missing == []
    assert header["counts"] == {"blobs": 4, "new": 4, "reused": 0, "missing": 0}
    assert header["alembic_revision"] == "0368_head"
    assert header["created_at"] == NOW.isoformat()
    assert header["expires_at"] == (NOW + datetime.timedelta(days=35)).isoformat()
    dump = header["dump"]
    assert dump["object"] == f"sets/{summary['set_id']}/db.dump.enc"
    assert _decrypt(world["bucket"], dump["object"], dump["sealed_key"]) == DUMP
    assert world["bucket"].size(dump["object"]) == dump["size"]
    for entry in entries:
        assert entry["object"] == f"blobs/{entry['ref']}/{entry['version']}.enc"
        assert (
            _decrypt(world["bucket"], entry["object"], entry["sealed_key"])
            == world["files"][entry["ref"]]
        )
    assert [e["ref"] for e in entries] == sorted(world["files"])
    # The ledger object rides as a file too.
    assert any(e["ref"].startswith("erasure-ledger/") for e in entries)


async def test_nothing_in_the_bucket_is_plaintext_and_the_manifest_holds_no_phi(world, enabled):
    summary = await _run(world)
    header, entries, _missing = _manifest(world["bucket"], summary["set_id"])
    assert set(header) == {
        "alembic_revision",
        "counts",
        "created_at",
        "dump",
        "expires_at",
        "format",
        "set_id",
    }
    assert set(header["dump"]) == {"object", "sealed_key", "sha256", "size"}
    assert all(set(e) == {"object", "ref", "sealed_key", "version"} for e in entries)
    for path in world["root"].rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert FILE_SENTINEL not in data and b"Alex Synthetic" not in data, path


async def test_a_second_capture_copies_nothing_unchanged_and_a_changed_file_gets_a_new_object(
    world, enabled
):
    first = await _run(world)
    objects = sorted(k for k, _ in world["bucket"].listing("blobs/"))
    second = await _run(world, now=NOW + datetime.timedelta(days=1))
    assert (second["new"], second["reused"]) == (0, 4)
    assert sorted(k for k, _ in world["bucket"].listing("blobs/")) == objects
    _h1, before, _m = _manifest(world["bucket"], first["set_id"])
    _h2, after, _m = _manifest(world["bucket"], second["set_id"])
    assert before == after  # same objects and the same sealed keys

    changed = sorted(r for r in world["files"] if not r.startswith("erasure"))[0]
    Path(world["store"]._resolve(changed)).write_bytes(b"rewrapped" + FILE_SENTINEL)
    third = await _run(world, now=NOW + datetime.timedelta(days=2))
    assert (third["new"], third["reused"]) == (1, 3)
    _h3, entries, _m = _manifest(world["bucket"], third["set_id"])
    entry = next(e for e in entries if e["ref"] == changed)
    assert entry["object"] not in objects
    assert _decrypt(world["bucket"], entry["object"], entry["sealed_key"]) == (
        b"rewrapped" + FILE_SENTINEL
    )
    # The old version stays while an unexpired set still names it.
    assert len(list(world["bucket"].listing("blobs/"))) == len(objects) + 1


async def test_a_missing_file_is_recorded_and_never_fails_the_set(world, enabled, caplog):
    gone = sorted(r for r in world["files"] if not r.startswith("erasure"))[0]
    Path(world["store"]._resolve(gone)).unlink()
    summary = await _run(world)
    header, entries, missing = _manifest(world["bucket"], summary["set_id"])
    assert missing == [gone]
    assert header["counts"]["missing"] == 1 and header["counts"]["blobs"] == 3
    assert gone not in {e["ref"] for e in entries}


async def test_a_missing_file_a_row_still_names_is_logged_by_id(world, enabled, caplog, client):
    """The unexplained-missing check reads the rows as they are now (ids only in the log)."""
    from app import db
    from app.models.family import Family, FamilyMember

    gone = sorted(r for r in world["files"] if not r.startswith("erasure"))[0]
    Path(world["store"]._resolve(gone)).unlink()
    async with db.SessionLocal() as session:
        family = Family(name="Synthetic", storage_quota_bytes=0)
        session.add(family)
        await session.flush()
        session.add(
            FamilyMember(
                family_id=family.id,
                display_name="Synthetic Person",
                photo_storage_backend="fs",
                photo_storage_ref=gone,
                has_photo=True,
            )
        )
        await session.commit()
    source = FakeSource([(r, "fs") for r in world["files"] if not r.startswith("erasure")])
    source.engine = db.SessionLocal.kw["bind"]
    caplog.set_level(logging.WARNING, "dossiermd.backup.regional")
    await _run(world, source)
    assert f"1 referenced files missing from storage: {gone}" in caplog.text
    assert "Synthetic Person" not in caplog.text


async def test_the_inventory_reads_every_reviewed_file_column(client):
    from app import db
    from app.models.family import Family, FamilyMember

    refs = {}
    async with db.SessionLocal() as session:
        family = Family(name="Synthetic", storage_quota_bytes=0)
        session.add(family)
        await session.flush()
        for backend in ("fs", "s3", "db"):
            ref = f"{family.id}/{uuid.uuid4().hex}.bin"
            refs[backend] = ref
            session.add(
                FamilyMember(
                    family_id=family.id,
                    display_name="Synthetic Person",
                    photo_storage_backend=backend,
                    photo_storage_ref=ref,
                    has_photo=True,
                )
            )
        await session.commit()
    async with db.SessionLocal.kw["bind"].connect() as conn:
        found = await regional.inventory(conn)
    assert (refs["fs"], "fs") in found and (refs["s3"], "s3") in found
    assert refs["db"] not in {ref for ref, _ in found}
    assert found == sorted(found)


async def test_a_busy_lock_skips_the_run(world, enabled, caplog):
    refs = [(r, "fs") for r in world["files"] if not r.startswith("erasure")]
    caplog.set_level(logging.WARNING, "dossiermd.backup.regional")
    assert await _run(world, FakeSource(refs, held=False)) is None
    assert "holds the lock" in caplog.text
    assert not world["root"].exists()


async def test_a_failed_capture_writes_no_manifest_still_expires_and_never_pings(
    world, enabled, monkeypatch
):
    old = await _run(world, now=NOW - datetime.timedelta(days=40))
    newer = await _run(world, now=NOW - datetime.timedelta(days=6))
    assert regional.manifest_key(old["set_id"]) in {k for k, _ in world["bucket"].listing("")}
    pinged = []

    async def ping(url):
        pinged.append(url)

    monkeypatch.setattr(enabled, "regional_backup_heartbeat_url", SecretStr("https://hc.example/x"))
    monkeypatch.setattr(regional, "_heartbeat", ping)

    class Broken(FakeSource):
        async def snapshot_and_dump(self, consume):
            raise regional.RegionalBackupError("pg_dump_failed")

    with pytest.raises(regional.RegionalBackupError, match="pg_dump_failed"):
        await _run(world, Broken([]))
    assert pinged == []
    keys = {k for k, _ in world["bucket"].listing("sets/")}
    assert regional.manifest_key(old["set_id"]) not in keys  # expired by the same job
    assert regional.manifest_key(newer["set_id"]) in keys


async def test_the_heartbeat_follows_a_verified_set(world, enabled, monkeypatch):
    pinged = []

    async def ping(url):
        pinged.append(url)

    monkeypatch.setattr(enabled, "regional_backup_heartbeat_url", SecretStr("https://hc.example/x"))
    monkeypatch.setattr(regional, "_heartbeat", ping)
    await _run(world)
    assert pinged == ["https://hc.example/x"]


@pytest.mark.parametrize("trouble", ["expiry_raises", "unreadable_manifest"])
async def test_no_heartbeat_when_expiry_did_not_finish(world, enabled, monkeypatch, trouble):
    """A verified set is not enough: the retention limit must have been enforced too, or the
    missing ping is how the owner learns expiry is stuck."""
    pinged = []

    async def ping(url):
        pinged.append(url)

    monkeypatch.setattr(enabled, "regional_backup_heartbeat_url", SecretStr("https://hc.example/x"))
    monkeypatch.setattr(regional, "_heartbeat", ping)
    if trouble == "expiry_raises":

        def broken(bucket, now):
            raise OSError("bucket listing failed")

        monkeypatch.setattr(regional, "expire", broken)
    else:
        with world["bucket"].writer(regional.manifest_key(str(uuid.uuid4()))) as out:
            out.write(b"not a manifest")
    assert await _run(world) is not None  # the set itself was captured and verified
    assert pinged == []


async def test_the_heartbeat_goes_through_net_guard_and_a_refusal_is_only_logged(caplog):
    """A heartbeat URL resolving to a private address is refused by net_guard, never fetched."""
    caplog.set_level(logging.WARNING)
    await regional._heartbeat("https://127.0.0.1/ping")
    assert "regional backup heartbeat not delivered" in caplog.text


# --------------------------------------------------------------------------- expiry


def _age(root: Path, set_id: str, hours: float) -> None:
    stamp = (NOW - datetime.timedelta(hours=hours)).timestamp()
    for path in (root / "sets" / set_id).iterdir():
        os.utime(path, (stamp, stamp))


async def test_expiry_removes_old_sets_and_unreferenced_files_but_never_the_newest(world, enabled):
    oldest = await _run(world, now=NOW - datetime.timedelta(days=50))
    changed = sorted(r for r in world["files"] if not r.startswith("erasure"))[0]
    Path(world["store"]._resolve(changed)).write_bytes(b"v2")
    middle = await _run(world, now=NOW - datetime.timedelta(days=40))
    _h, old_entries, _m = _manifest(world["bucket"], oldest["set_id"])
    stale = next(e["object"] for e in old_entries if e["ref"] == changed)

    removed = regional.expire(world["bucket"], NOW)
    assert removed == {"sets_removed": 1, "blobs_removed": 1, "unreadable_manifests": 0}
    keys = {k for k, _ in world["bucket"].listing("")}
    assert not any(k.startswith(f"sets/{oldest['set_id']}/") for k in keys)
    assert regional.manifest_key(middle["set_id"]) in keys  # expired but the newest
    assert stale not in keys
    _h, kept, _m = _manifest(world["bucket"], middle["set_id"])
    assert {e["object"] for e in kept} <= keys


async def test_an_incomplete_set_goes_after_24_hours(world, enabled):
    done = await _run(world)
    young, old = str(uuid.uuid4()), str(uuid.uuid4())
    for set_id in (young, old):
        with world["bucket"].writer(regional.dump_key(set_id)) as out:
            out.write(b"partial set")
    _age(world["root"], old, 25)
    _age(world["root"], young, 23)
    regional.expire(world["bucket"], NOW)
    keys = {k for k, _ in world["bucket"].listing("sets/")}
    assert regional.dump_key(old) not in keys
    assert regional.dump_key(young) in keys
    assert regional.manifest_key(done["set_id"]) in keys


async def test_an_unreadable_manifest_stops_the_file_sweep(world, enabled):
    await _run(world)
    bad = str(uuid.uuid4())
    with world["bucket"].writer(regional.manifest_key(bad)) as out:
        out.write(b"not a manifest")
    with world["bucket"].writer("blobs/orphan/v.enc") as out:
        out.write(b"x")
    removed = regional.expire(world["bucket"], NOW)
    assert removed["blobs_removed"] == 0 and removed["unreadable_manifests"] == 1
    assert world["bucket"].size("blobs/orphan/v.enc") == 1


def test_the_bucket_refuses_traversal(tmp_path):
    bucket = regional.FsBucket(str(tmp_path))
    for key in ("../x", "/abs", "a/../../b", "a\\b", ""):
        with pytest.raises(regional.RegionalBackupError):
            bucket.size(key)


# --------------------------------------------------------------------------- S3 paths


class FakeS3:
    """Enough of boto3's S3 client for the bucket and the source store."""

    class Error(Exception):
        def __init__(self, code: str) -> None:
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: dict[str, list[bytes]] = {}
        self.calls: list[str] = []

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        self.calls.append("put")
        self.objects[Key] = bytes(Body)

    def create_multipart_upload(self, Bucket, Key):  # noqa: N803
        upload = uuid.uuid4().hex
        self.uploads[upload] = []
        return {"UploadId": upload}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):  # noqa: N803
        self.calls.append("part")
        self.uploads[UploadId].append(Body)
        return {"ETag": f'"{PartNumber}"'}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):  # noqa: N803
        assert len(MultipartUpload["Parts"]) == len(self.uploads[UploadId])
        self.objects[Key] = b"".join(self.uploads.pop(UploadId))

    def abort_multipart_upload(self, Bucket, Key, UploadId):  # noqa: N803
        self.calls.append("abort")
        self.uploads.pop(UploadId)

    def get_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise self.Error("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise self.Error("404")
        return {"ContentLength": len(self.objects[Key])}

    def delete_objects(self, Bucket, Delete):  # noqa: N803
        for item in Delete["Objects"]:
            self.objects.pop(item["Key"], None)
        return {}

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        outer = self

        class Pages:
            def paginate(self, Bucket, Prefix=""):  # noqa: N803
                import hashlib

                yield {
                    "Contents": [
                        {
                            "Key": key,
                            "ETag": f'"{hashlib.md5(body, usedforsecurity=False).hexdigest()}"',
                            "LastModified": NOW,
                        }
                        for key, body in sorted(outer.objects.items())
                        if key.startswith(Prefix)
                    ]
                }

        return Pages()


def test_the_s3_writer_streams_parts_and_aborts_on_failure(monkeypatch):
    monkeypatch.setattr(regional, "PART_SIZE", 10)
    client = FakeS3()
    bucket = regional.S3Bucket(client, "b")
    with bucket.writer("big") as out:
        out.write(b"x" * 25)
    assert client.objects["big"] == b"x" * 25 and client.calls == ["part", "part", "part"]
    with bucket.writer("small") as out:
        out.write(b"tiny")
    assert client.objects["small"] == b"tiny"
    with pytest.raises(RuntimeError), bucket.writer("broken") as out:
        out.write(b"y" * 15)
        raise RuntimeError("boom")
    assert "broken" not in client.objects and client.calls[-1] == "abort"
    assert bucket.size("missing") is None


async def test_an_s3_source_is_versioned_by_etag_from_one_listing(enabled, monkeypatch):
    source_client, backup_client = FakeS3(), FakeS3()
    store = S3BlobStore(bucket="phi", client=source_client)
    family = uuid.uuid4()
    refs = [f"{family}/{uuid.uuid4().hex}.bin" for _ in range(2)]
    for ref in refs:
        source_client.objects[ref] = os.urandom(32)
    source_client.objects["erasure-ledger/r.json"] = b"{}"
    bucket = regional.S3Bucket(backup_client, "backups")
    summary = await regional.run_regional_backup(
        source=FakeSource([(r, "s3") for r in refs]),
        bucket=bucket,
        stores={"s3": store, regional.LEDGER: store},
        now=NOW,
    )
    assert summary["blobs"] == 3
    import hashlib

    for ref in refs:
        version = hashlib.md5(source_client.objects[ref], usedforsecurity=False).hexdigest()
        assert regional.blob_key(ref, version) in backup_client.objects
    again = await regional.run_regional_backup(
        source=FakeSource([(r, "s3") for r in refs]),
        bucket=bucket,
        stores={"s3": store, regional.LEDGER: store},
        now=NOW + datetime.timedelta(days=1),
    )
    assert (again["new"], again["reused"]) == (0, 3)


async def test_a_row_on_an_unconfigured_backend_fails_the_capture(world, enabled):
    with pytest.raises(regional.RegionalBackupError, match="blob_backend_unconfigured"):
        await _run(
            world,
            FakeSource([("x/y.bin", "s3")]),
            stores={"fs": world["store"]},
        )


# --------------------------------------------------------------------------- wiring


def test_the_dump_launch_is_the_one_the_exec_guard_expects(monkeypatch):
    from app.security import exec_guard

    source = regional.PgSource(
        engine=None,  # type: ignore[arg-type]
        database_url="postgresql+asyncpg://u:secret@db.example.internal:5432/dossiermd",
        db_ssl="require",
    )
    launched = {}

    class Proc:
        stdout = io.BytesIO(b"PGDMP")

        def __init__(self, argv, env, stdout, stderr):
            launched.update(argv=argv, env=env)

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(regional.subprocess, "Popen", Proc)
    assert source._dump("00000003-0000001B-1", lambda s: s.read()) == b"PGDMP"
    argv, env = launched["argv"], launched["env"]
    assert exec_guard.is_expected(argv[0], argv)
    assert "secret" not in " ".join(argv)
    assert env["PGSSLMODE"] == "require" and env["PGPASSWORD"] == "secret"
    assert env["PGHOST"] == "db.example.internal" and env["PGPORT"] == "5432"
    assert env["LD_LIBRARY_PATH"] == regional.PG_LIB
    assert tuple(argv[1:-1]) == exec_guard.pg_dump_flags()
    registered = decoys()
    if registered is not None:  # never reads the decoy table an extension registers
        assert f"--exclude-table-data={registered.table}" in argv


def test_a_failed_pg_dump_fails_by_code(monkeypatch):
    source = regional.PgSource(engine=None, database_url="postgresql://u:p@h/d")  # type: ignore[arg-type]

    class Proc:
        stdout = io.BytesIO(b"")

        def __init__(self, argv, env, stdout, stderr):
            stderr.write(b"pg_dump: error: connection failed")

        def wait(self, timeout):
            return 1

    monkeypatch.setattr(regional.subprocess, "Popen", Proc)
    with pytest.raises(regional.RegionalBackupError, match="pg_dump_failed"):
        source._dump("1-2-3", lambda s: s.read())


def test_the_nightly_cron_is_registered_once_with_its_own_long_timeout():
    from app.worker import main as worker

    jobs = [j for j in worker.WorkerSettings.cron_jobs if j.coroutine.__name__ == "regional_backup"]
    assert len(jobs) == 1
    job = jobs[0]
    assert (job.hour, job.minute, job.max_tries) == (2, 0, 1)
    assert job.timeout_s == worker.REGIONAL_BACKUP_SECONDS >= 6 * 3600


async def test_rotate_dek_refuses_while_a_capture_holds_the_lock(monkeypatch):
    from app import cli
    from app.security import locks, rotation

    @contextlib.asynccontextmanager
    async def busy(_bind: Any):
        yield False

    called = []
    monkeypatch.setattr(locks, "backup_capture_lock", busy)
    monkeypatch.setattr(rotation, "rotate_family_dek", lambda *a, **k: called.append(a))
    with pytest.raises(SystemExit, match="regional backup capture is running"):
        await cli._rotate_dek(
            cli.build_parser().parse_args(["rotate-dek", "--family", str(uuid.uuid4())])
        )
    assert called == []


# --------------------------------------------------------------------------- deployment

_REPO = Path(__file__).resolve().parents[1]
_BACKUP_VARS = (
    "regional_backup_bucket",
    "regional_backup_access_key",
    "regional_backup_secret_key",
    "regional_backup_custody_public_key",
    "regional_backup_heartbeat_url",
)
_BACKUP_SECRETS = {
    "DM_REGIONAL_BACKUP_ACCESS_KEY",
    "DM_REGIONAL_BACKUP_SECRET_KEY",
    "DM_REGIONAL_BACKUP_HEARTBEAT_URL",
}


def test_the_image_ships_the_pinned_postgresql_16_client_and_asserts_its_version():
    dockerfile = (_REPO / "Dockerfile").read_text()
    compose = (_REPO / "docker-compose.yml").read_text()
    pinned = "pgvector/pgvector:pg16-bookworm@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f"
    assert f"FROM {pinned} AS pg16-client" in dockerfile
    assert pinned in compose  # the same image the database runs
    assert "COPY --from=pg16-client /opt/pg16 /opt/pg16" in dockerfile
    assert "pg_dump --version | grep -q '^pg_dump (PostgreSQL) 16\\.'" in dockerfile
    assert regional.PG_DUMP == "/opt/pg16/bin/pg_dump" and regional.PG_LIB == "/opt/pg16/lib"
