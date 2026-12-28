"""Nightly regional backups: the capture half.

The worker dumps the whole database and copies every stored file into a private bucket in the
region, encrypted so that only the owner's offline custody key can read it back. Serving is never
paused: one ``REPEATABLE READ READ ONLY`` connection exports its snapshot, ``pg_dump --snapshot``
dumps from it, and the same connection lists the file references (``BLOB_COLUMNS``, the erasure
sweep's reviewed registry) as of that snapshot. The ``(7400, 5)`` session lock, held for the whole
run, keeps two captures apart and keeps a change of a family's keys (which replaces file refs and
deletes the old files) from running underneath one.

Bucket layout (``FORMAT`` 1)::

    sets/<set_id>/db.dump.enc       the custom-format dump, encrypted
    sets/<set_id>/manifest.json     written LAST; a set without one is incomplete
    blobs/<ref>/<version>.enc       one stored file at one version, shared by every set naming it

``version`` is the source object's ETag (S3, quotes stripped) or SHA-256 (filesystem store), so an
unchanged file is never copied twice and a rewritten one gets a new object. ``erasure-ledger/``
and ``erasure-ledger-index/`` objects ride as files too. Every object is
``regional_crypto``-framed under its own random 32-byte data key with its bucket key as the
context, and every data key is sealed to the custody public key. The worker holds nothing that
decrypts a backup. The manifest is plaintext and carries ids, counts and hashes only — no PHI.
See :func:`write_manifest` for its exact shape.
"""

from __future__ import annotations

import abc
import asyncio
import base64
import contextlib
import dataclasses
import datetime
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import IO, Any, BinaryIO, Protocol, TypeVar, cast

from sqlalchemy import bindparam, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.backup.regional_crypto import (
    RegionalCryptoError,
    decrypt_stream,
    encrypt_stream,
    seal_key,
)
from app.config import Settings, get_settings
from app.security import exec_guard
from app.security.locks import backup_capture_lock
from app.services.blobstore import BlobStore, FsBlobStore, S3BlobStore

logger = logging.getLogger("dossiermd.backup.regional")

FORMAT = 1
# The PostgreSQL 16 client tools the image ships (Dockerfile ``pg16-client`` stage).
PG_DUMP = exec_guard.PG_DUMP
PG_LIB = "/opt/pg16/lib"
PART_SIZE = 16 * 1024 * 1024  # S3 multipart part (≥ 5 MiB); 10,000 parts ≈ 160 GB per object
INCOMPLETE_TTL = datetime.timedelta(hours=24)
LEDGER = "ledger"  # the internal backend label of erasure-ledger refs
LEDGER_PREFIXES = ("erasure-ledger/", "erasure-ledger-index/")
_VERSION = re.compile(r"\A[0-9A-Za-z-]{1,100}\Z")
_STDERR_TAIL = 300
_T = TypeVar("_T")


class RegionalBackupError(RuntimeError):
    """A fixed-code failure: never a DSN, key, secret or row data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def dump_key(set_id: str) -> str:
    return f"sets/{set_id}/db.dump.enc"


def manifest_key(set_id: str) -> str:
    return f"sets/{set_id}/manifest.json"


def blob_key(ref: str, version: str) -> str:
    return f"blobs/{ref}/{version}.enc"


# --------------------------------------------------------------------------- bucket


class Bucket(abc.ABC):
    """The backup bucket. Synchronous: callers run it off the event loop."""

    @abc.abstractmethod
    def writer(self, key: str) -> contextlib.AbstractContextManager[BinaryIO]:
        """Stream an object in; it exists only if the block exits cleanly."""

    @abc.abstractmethod
    def reader(self, key: str) -> contextlib.AbstractContextManager[BinaryIO]: ...

    @abc.abstractmethod
    def size(self, key: str) -> int | None:
        """The stored size (a HEAD), or None when absent."""

    @abc.abstractmethod
    def listing(self, prefix: str) -> Iterator[tuple[str, datetime.datetime]]:
        """(key, last modified) under ``prefix``."""

    @abc.abstractmethod
    def delete(self, keys: list[str]) -> None: ...


class _S3Writer(io.RawIOBase):
    """Buffers one part at a time; a small object is a single PUT."""

    def __init__(self, client: Any, bucket: str, key: str) -> None:
        self._client, self._bucket, self._key = client, bucket, key
        self._buffer = bytearray()
        self._parts: list[dict[str, Any]] = []
        self._upload: str | None = None

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        self._buffer += data
        while len(self._buffer) >= PART_SIZE:
            self._part(bytes(self._buffer[:PART_SIZE]))
            del self._buffer[:PART_SIZE]
        return len(data)

    def _part(self, body: bytes) -> None:
        if self._upload is None:
            self._upload = self._client.create_multipart_upload(Bucket=self._bucket, Key=self._key)[
                "UploadId"
            ]
        number = len(self._parts) + 1
        answer = self._client.upload_part(
            Bucket=self._bucket, Key=self._key, UploadId=self._upload, PartNumber=number, Body=body
        )
        self._parts.append({"ETag": answer["ETag"], "PartNumber": number})

    def commit(self) -> None:
        if self._upload is None:
            self._client.put_object(Bucket=self._bucket, Key=self._key, Body=bytes(self._buffer))
            return
        if self._buffer:
            self._part(bytes(self._buffer))
        self._client.complete_multipart_upload(
            Bucket=self._bucket,
            Key=self._key,
            UploadId=self._upload,
            MultipartUpload={"Parts": self._parts},
        )

    def abort(self) -> None:
        if self._upload is not None:
            try:
                self._client.abort_multipart_upload(
                    Bucket=self._bucket, Key=self._key, UploadId=self._upload
                )
            except Exception as exc:  # noqa: BLE001 - a stale part upload is only storage
                logger.warning("regional backup: multipart abort failed (%s)", type(exc).__name__)


def _missing(exc: Exception) -> bool:
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    return code in ("404", "NoSuchKey", "NotFound")


class S3Bucket(Bucket):
    def __init__(self, client: Any, bucket: str) -> None:
        self._client, self._bucket = client, bucket

    @classmethod
    def from_settings(cls, settings: Settings) -> S3Bucket:
        import boto3
        from botocore.config import Config

        client = boto3.client(
            "s3",
            endpoint_url=settings.regional_backup_endpoint_url or None,
            region_name=settings.regional_backup_region or None,
            aws_access_key_id=settings.regional_backup_access_key,
            aws_secret_access_key=settings.regional_backup_secret_key.get_secret_value(),
            config=Config(connect_timeout=10, read_timeout=120, retries={"max_attempts": 5}),
        )
        return cls(client, settings.regional_backup_bucket)

    @contextlib.contextmanager
    def writer(self, key: str) -> Iterator[BinaryIO]:
        out = _S3Writer(self._client, self._bucket, key)
        try:
            yield cast(BinaryIO, out)
        except BaseException:
            out.abort()
            raise
        out.commit()

    @contextlib.contextmanager
    def reader(self, key: str) -> Iterator[BinaryIO]:
        body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"]
        try:
            yield cast(BinaryIO, body)
        finally:
            body.close()

    def size(self, key: str) -> int | None:
        try:
            return int(self._client.head_object(Bucket=self._bucket, Key=key)["ContentLength"])
        except Exception as exc:
            if _missing(exc):
                return None
            raise

    def listing(self, prefix: str) -> Iterator[tuple[str, datetime.datetime]]:
        pages = self._client.get_paginator("list_objects_v2")
        for page in pages.paginate(Bucket=self._bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                yield item["Key"], item["LastModified"]

    def delete(self, keys: list[str]) -> None:
        for start in range(0, len(keys), 1000):
            batch = [{"Key": key} for key in keys[start : start + 1000]]
            answer = self._client.delete_objects(
                Bucket=self._bucket, Delete={"Objects": batch, "Quiet": True}
            )
            if answer.get("Errors"):
                raise RegionalBackupError("bucket_delete_refused")


class FsBucket(Bucket):
    """A directory standing in for the bucket (tests, drills). ``*.partial`` is upload residue."""

    def __init__(self, root: str) -> None:
        self._root = Path(root)

    def _path(self, key: str) -> Path:
        parts = key.split("/")
        if not key or key.startswith("/") or "\\" in key or "\x00" in key or ".." in parts:
            raise RegionalBackupError("bucket_key_invalid")
        return self._root / key

    @contextlib.contextmanager
    def writer(self, key: str) -> Iterator[BinaryIO]:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        try:
            with open(partial, "wb") as out:
                yield cast(BinaryIO, out)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        os.replace(partial, target)

    @contextlib.contextmanager
    def reader(self, key: str) -> Iterator[BinaryIO]:
        with open(self._path(key), "rb") as src:
            yield cast(BinaryIO, src)

    def size(self, key: str) -> int | None:
        try:
            return self._path(key).stat().st_size
        except FileNotFoundError:
            return None

    def listing(self, prefix: str) -> Iterator[tuple[str, datetime.datetime]]:
        for path in sorted(self._root.rglob("*")):
            key = path.relative_to(self._root).as_posix()
            if path.is_file() and key.startswith(prefix) and not key.endswith(".partial"):
                yield key, datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.UTC)

    def delete(self, keys: list[str]) -> None:
        for key in keys:
            self._path(key).unlink(missing_ok=True)


# --------------------------------------------------------------------------- manifest


def write_manifest(
    out: IO[bytes], header: Mapping[str, Any], blob_lines: IO[bytes], missing: list[str]
) -> None:
    """One JSON object, laid out so a reader can stream it line by line::

        {"alembic_revision": …, "counts": {…}, "created_at": …, "dump": {…}, …,
        "blobs": [
        {"object": "blobs/<ref>/<version>.enc", "ref": …, "sealed_key": …, "version": …},
        …
        ],
        "missing": ["<ref>", …]}

    Header keys are sorted; blob entries are sorted by ``ref`` (byte order)."""
    head = json.dumps(dict(header), sort_keys=True, separators=(", ", ": "))
    out.write(head[:-1].encode() + b',\n"blobs": [\n')
    first = True
    for line in blob_lines:
        line = line.rstrip(b"\n")
        out.write(line if first else b",\n" + line)
        first = False
    out.write(b'\n],\n"missing": ' + json.dumps(missing).encode() + b"}\n")


_HEADER_MAX = 1 << 20


def _parse_header(line: bytes) -> dict[str, Any]:
    if not line.endswith(b",\n"):
        raise RegionalBackupError("manifest_invalid")
    try:
        header = json.loads(line[:-2] + b"}")
    except ValueError:
        raise RegionalBackupError("manifest_invalid") from None
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise RegionalBackupError("manifest_invalid")
    return header


def manifest_header(src: BinaryIO) -> dict[str, Any]:
    """The header of a manifest, reading only its first line from any stream."""
    buffer = b""
    while b"\n" not in buffer:
        chunk = src.read(65536)
        if not chunk or len(buffer) > _HEADER_MAX:
            raise RegionalBackupError("manifest_invalid")
        buffer += chunk
    return _parse_header(buffer.split(b"\n", 1)[0] + b"\n")


def manifest_blobs(src: IO[bytes]) -> Iterator[dict[str, Any]]:
    """The blob entries of a manifest FILE, in order, without loading the whole document."""
    _parse_header(src.readline(_HEADER_MAX))
    if src.readline() != b'"blobs": [\n':
        raise RegionalBackupError("manifest_invalid")
    for line in src:
        if line.startswith(b"],"):
            return
        line = line.rstrip(b",\n")
        if line:
            yield json.loads(line)
    raise RegionalBackupError("manifest_invalid")


# --------------------------------------------------------------------------- source


@dataclasses.dataclass(frozen=True)
class Snapshot:
    created_at: datetime.datetime
    alembic_revision: str
    refs: list[tuple[str, str]]  # (ref, backend), sorted, one per ref


class Source(Protocol):
    def lock(self) -> contextlib.AbstractAsyncContextManager[bool]: ...

    async def snapshot_and_dump(self, consume: Callable[[BinaryIO], _T]) -> tuple[Snapshot, _T]: ...


async def inventory(conn: AsyncConnection) -> list[tuple[str, str]]:
    """Every off-database file the rows reference, through the erasure sweep's reviewed
    ``BLOB_COLUMNS`` registry (its drift test covers every ``*storage_ref``/``artifact_ref``)."""
    from app.services.erasure.sweep import BLOB_COLUMNS

    refs: dict[str, str] = {}
    for table, backend_col, ref_col in BLOB_COLUMNS:
        rows = await conn.execute(
            # Semgrep: table and column names come from the BLOB_COLUMNS constant.
            # nosemgrep: avoid-sqlalchemy-text
            text(
                f"SELECT {ref_col}, {backend_col} FROM {table} "  # noqa: S608 - reviewed constants
                f"WHERE {ref_col} IS NOT NULL AND {backend_col} IN ('fs', 's3')"
            )
        )
        for ref, backend in rows:
            refs[str(ref)] = str(backend)
    return sorted(refs.items())


def pg_env(database_url: str, db_ssl: str, *, appname: str) -> dict[str, str]:
    """The environment of a PostgreSQL 16 client child: connection by ``PG*`` variables, the
    password never on argv, the private ``PG_LIB`` for the child only."""
    url = make_url(database_url)
    env = {
        "PATH": "/usr/bin:/bin",
        "LD_LIBRARY_PATH": PG_LIB,
        "PGHOST": url.host or "",
        "PGPORT": str(url.port or 5432),
        "PGDATABASE": url.database or "",
        "PGUSER": url.username or "",
        "PGPASSWORD": url.password or "",
        "PGCONNECT_TIMEOUT": "10",
        # An expected name for the database sensors (app/services/secops/db_sensors.py).
        "PGAPPNAME": appname,
        "PGGSSENCMODE": "disable",
    }
    if db_ssl:
        env["PGSSLMODE"] = db_ssl
        if db_ssl in ("verify-ca", "verify-full"):
            env["PGSSLROOTCERT"] = "system"
    return env


class PgSource:
    """The real source: PostgreSQL 16 through ``pg_dump --snapshot``."""

    def __init__(self, engine: AsyncEngine, database_url: str, db_ssl: str = "") -> None:
        self.engine, self._url, self._ssl = engine, database_url, db_ssl

    def lock(self) -> contextlib.AbstractAsyncContextManager[bool]:
        return backup_capture_lock(self.engine)

    async def snapshot_and_dump(self, consume: Callable[[BinaryIO], _T]) -> tuple[Snapshot, _T]:
        async with self.engine.connect() as raw:
            conn = await raw.execution_options(
                isolation_level="REPEATABLE READ", postgresql_readonly=True
            )
            async with conn.begin():
                # The transaction idles while pg_dump runs; the process-wide idle reaper must
                # not end it (and the exported snapshot with it).
                await conn.execute(text("SET LOCAL idle_in_transaction_session_timeout = 0"))
                snapshot_id = str(await conn.scalar(text("SELECT pg_export_snapshot()")))
                if not exec_guard.PG_SNAPSHOT_ID.fullmatch(snapshot_id):
                    raise RegionalBackupError("snapshot_invalid")
                created_at = await conn.scalar(text("SELECT now()"))
                revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
                refs = await inventory(conn)
                result = await asyncio.to_thread(self._dump, snapshot_id, consume)
        return Snapshot(created_at, str(revision), refs), result

    def _env(self) -> dict[str, str]:
        return pg_env(self._url, self._ssl, appname="dm-worker")

    def _dump(self, snapshot_id: str, consume: Callable[[BinaryIO], _T]) -> _T:
        argv = [PG_DUMP, *exec_guard.pg_dump_flags(), f"--snapshot={snapshot_id}"]
        with tempfile.TemporaryFile() as stderr:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, absolute path, no shell
                argv, env=self._env(), stdout=subprocess.PIPE, stderr=stderr
            )
            try:
                result = consume(cast(BinaryIO, proc.stdout))
                cast(BinaryIO, proc.stdout).close()
                status = proc.wait(timeout=600)
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            if status != 0:
                stderr.seek(0)
                # pg_dump's own messages: connection and object names, never row data.
                tail = stderr.read()[-_STDERR_TAIL:].decode(errors="replace").strip()
                logger.error("regional backup: pg_dump exited %s: %s", status, tail)
                raise RegionalBackupError("pg_dump_failed")
        return result


# --------------------------------------------------------------------------- capture


class _HashingReader:
    def __init__(self, src: BinaryIO) -> None:
        self._src, self.digest, self.size = src, hashlib.sha256(), 0

    def read(self, n: int = -1) -> bytes:
        data = self._src.read(n)
        self.digest.update(data)
        self.size += len(data)
        return data


class _Discard:
    def write(self, data: bytes) -> int:
        return len(data)


def _put_encrypted(bucket: Bucket, key: str, src: BinaryIO, data_key: bytes) -> tuple[int, str]:
    """Encrypt ``src`` into ``key``: (ciphertext bytes, ciphertext SHA-256)."""
    with bucket.writer(key) as out:
        return encrypt_stream(src, out, key=data_key, context=key.encode())


def _verify(bucket: Bucket, key: str, data_key: bytes, size: int, sha256: str) -> None:
    """Read the object back, authenticate every frame and match the bytes written."""
    try:
        with bucket.reader(key) as src:
            reader = _HashingReader(src)
            decrypt_stream(
                cast(BinaryIO, reader),
                cast(BinaryIO, _Discard()),
                key=data_key,
                context=key.encode(),
            )
    except RegionalCryptoError:
        raise RegionalBackupError("readback_failed") from None
    if reader.size != size or reader.digest.hexdigest() != sha256:
        raise RegionalBackupError("readback_failed")


def _sealed(custody_pem: bytes, data_key: bytes) -> str:
    return base64.b64encode(seal_key(custody_pem, data_key)).decode()


def _version(etag: str) -> str:
    value = etag.strip('"')
    return value if _VERSION.match(value) else hashlib.sha256(value.encode()).hexdigest()


def _s3_versions(store: S3BlobStore, wanted: set[str]) -> dict[str, str]:
    """ETags for ``wanted`` from one bucket listing (no per-object HEAD)."""
    client: Any = store._client
    prefix = os.path.commonprefix(sorted(wanted))
    found: dict[str, str] = {}
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=store._bucket, Prefix=prefix
    ):
        for item in page.get("Contents", []):
            if item["Key"] in wanted:
                found[item["Key"]] = _version(item["ETag"])
    return found


def _fs_version(store: FsBlobStore, ref: str) -> str | None:
    try:
        with open(store._resolve(ref), "rb") as src:
            return hashlib.file_digest(src, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def _open_source(store: BlobStore, ref: str) -> BinaryIO | None:
    if isinstance(store, FsBlobStore):
        try:
            return open(store._resolve(ref), "rb")  # noqa: SIM115 - the caller closes it
        except FileNotFoundError:
            return None
    if isinstance(store, S3BlobStore):
        client: Any = store._client
        try:
            return cast(BinaryIO, client.get_object(Bucket=store._bucket, Key=ref)["Body"])
        except Exception as exc:
            if _missing(exc):
                return None
            raise
    raise RegionalBackupError("blob_backend_unsupported")


@dataclasses.dataclass
class _Copied:
    count: int = 0
    new: int = 0
    reused: int = 0
    missing: list[str] = dataclasses.field(default_factory=list)


def _newest_manifest(bucket: Bucket) -> tuple[str, dict[str, Any]] | None:
    newest: tuple[str, dict[str, Any]] | None = None
    for key, _modified in bucket.listing("sets/"):
        if not key.endswith("/manifest.json"):
            continue
        try:
            with bucket.reader(key) as src:
                header = manifest_header(src)
        except RegionalBackupError:
            logger.warning("regional backup: unreadable manifest %s", key)
            continue
        if newest is None or header["created_at"] > newest[1]["created_at"]:
            newest = (key, header)
    return newest


def _copy_blobs(
    bucket: Bucket,
    refs: list[tuple[str, str]],
    stores: Mapping[str, BlobStore],
    custody_pem: bytes,
    spool: IO[bytes],
    pinned: Mapping[str, bytes] | None = None,
) -> _Copied:
    """Write one manifest entry per present ref into ``spool``, copying only what the newest
    manifest does not already hold at the same version; HEAD every new object. A ``pinned``
    ref is copied from the bytes read earlier (versioned by their SHA-256), not from the store."""
    pinned = pinned or {}
    s3_versions: dict[str, str] = {}
    for backend, store in stores.items():
        if isinstance(store, S3BlobStore):
            wanted = {ref for ref, b in refs if b == backend}
            if wanted:
                s3_versions.update(_s3_versions(store, wanted))
    previous = tempfile.TemporaryFile()
    newest = _newest_manifest(bucket)
    if newest is not None:
        with bucket.reader(newest[0]) as src:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                previous.write(chunk)
    previous.seek(0)
    copied, written = _Copied(), []
    with previous:
        prior = manifest_blobs(previous) if newest is not None else iter(())
        entry = next(prior, None)
        for ref, backend in refs:
            source_store = stores.get(backend)
            if source_store is None:
                raise RegionalBackupError("blob_backend_unconfigured")
            if ref in pinned:
                version: str | None = hashlib.sha256(pinned[ref]).hexdigest()
            elif isinstance(source_store, S3BlobStore):
                version = s3_versions.get(ref)
            else:
                version = _fs_version(cast(FsBlobStore, source_store), ref)
            while entry is not None and entry["ref"] < ref:
                entry = next(prior, None)
            if version is None:
                copied.missing.append(ref)
                continue
            if entry is not None and entry["ref"] == ref and entry["version"] == version:
                line = {k: entry[k] for k in ("object", "ref", "sealed_key", "version")}
                copied.reused += 1
            else:
                source = (
                    cast(BinaryIO, io.BytesIO(pinned[ref]))
                    if ref in pinned
                    else _open_source(source_store, ref)
                )
                if source is None:
                    copied.missing.append(ref)
                    continue
                key, data_key = blob_key(ref, version), os.urandom(32)
                with contextlib.closing(source):
                    size, _digest = _put_encrypted(bucket, key, source, data_key)
                written.append((key, size))
                line = {
                    "object": key,
                    "ref": ref,
                    "sealed_key": _sealed(custody_pem, data_key),
                    "version": version,
                }
                copied.new += 1
            if copied.count:
                spool.write(b"\n")
            spool.write(json.dumps(line, sort_keys=True).encode())
            copied.count += 1
    for key, size in written:
        if bucket.size(key) != size:
            raise RegionalBackupError("blob_object_missing")
    return copied


async def _pinned_index(store: BlobStore) -> dict[str, bytes]:
    """The ledger index's identity and head, read BEFORE its pages are listed. The head moves
    forward by compare-and-swap while pages are only added, so a set never holds a head ahead
    of its pages (an older head is fine: a reader probes forward)."""
    from app.services.blobstore import BlobNotFound
    from app.services.erasure.ledger_index_store import HEAD_REF, IDENTITY_REF

    pinned: dict[str, bytes] = {}
    for ref in (IDENTITY_REF, HEAD_REF):
        try:
            pinned[ref] = await store.get(ref)
        except BlobNotFound:
            pass
    return pinned


async def _ledger_refs(store: BlobStore) -> list[str]:
    refs: list[str] = []
    for prefix in LEDGER_PREFIXES:
        refs += [ref for ref in await store.list_refs(prefix) if not ref.endswith(".tmp")]
    return refs


async def _capture_set(
    source: Source,
    bucket: Bucket,
    stores: Mapping[str, BlobStore],
    *,
    custody_pem: bytes,
    max_days: int,
) -> dict[str, Any]:
    started = time.monotonic()
    set_id = str(uuid.uuid4())
    dump = dump_key(set_id)
    data_key = os.urandom(32)

    def consume(stream: BinaryIO) -> tuple[int, str]:
        return _put_encrypted(bucket, dump, stream, data_key)

    snapshot, (dump_size, dump_sha) = await source.snapshot_and_dump(consume)
    await asyncio.to_thread(_verify, bucket, dump, data_key, dump_size, dump_sha)
    refs = dict(snapshot.refs)
    pinned: dict[str, bytes] = {}
    if LEDGER in stores:
        pinned = await _pinned_index(stores[LEDGER])
        for ref in [*pinned, *await _ledger_refs(stores[LEDGER])]:
            refs.setdefault(ref, LEDGER)
    with tempfile.TemporaryFile() as spool:
        copied = await asyncio.to_thread(
            _copy_blobs, bucket, sorted(refs.items()), stores, custody_pem, spool, pinned
        )
        created = snapshot.created_at.astimezone(datetime.UTC)
        header: dict[str, Any] = {
            "format": FORMAT,
            "set_id": set_id,
            "created_at": created.isoformat(),
            "expires_at": (created + datetime.timedelta(days=max_days)).isoformat(),
            "alembic_revision": snapshot.alembic_revision,
            "dump": {
                "object": dump,
                "size": dump_size,
                "sha256": dump_sha,
                "sealed_key": _sealed(custody_pem, data_key),
            },
            "counts": {
                "blobs": copied.count,
                "new": copied.new,
                "reused": copied.reused,
                "missing": len(copied.missing),
            },
        }

        def publish() -> None:
            spool.seek(0)
            with bucket.writer(manifest_key(set_id)) as out:
                write_manifest(out, header, spool, copied.missing)

        await asyncio.to_thread(publish)
    summary = {
        "set_id": set_id,
        **header["counts"],
        "dump_bytes": dump_size,
        "seconds": round(time.monotonic() - started),
    }
    logger.info("regional backup set verified: %s", json.dumps(summary, sort_keys=True))
    if copied.missing:
        await _report_missing(source, copied.missing)
    return summary


async def _report_missing(source: Source, missing: list[str]) -> None:
    """A file gone since the snapshot is normal when its row went too (an erasure, a replaced
    document). One a row still names is not: log it (ids only)."""
    engine: AsyncEngine | None = getattr(source, "engine", None)
    if engine is None:
        return
    from app.services.erasure.sweep import BLOB_COLUMNS

    unexplained: set[str] = {ref for ref in missing if ref.startswith(LEDGER_PREFIXES)}
    async with engine.connect() as conn:
        for start in range(0, len(missing), 500):
            batch = missing[start : start + 500]
            for table, _backend, ref_col in BLOB_COLUMNS:
                rows = await conn.execute(
                    # Semgrep: table and column names come from the BLOB_COLUMNS constant; refs are
                    # bound.
                    # nosemgrep: avoid-sqlalchemy-text
                    text(
                        f"SELECT {ref_col} FROM {table} WHERE {ref_col} IN :refs"  # noqa: S608
                    ).bindparams(bindparam("refs", expanding=True)),
                    {"refs": batch},
                )
                unexplained.update(str(ref) for (ref,) in rows)
    if unexplained:
        logger.warning(
            "regional backup: %d referenced files missing from storage: %s",
            len(unexplained),
            ", ".join(sorted(unexplained)[:50]),
        )


# --------------------------------------------------------------------------- expiry


def expire(bucket: Bucket, now: datetime.datetime) -> dict[str, int]:
    """Delete expired sets (never the newest verified one) and manifest-less set prefixes
    older than 24 h, then every ``blobs/`` object no remaining manifest names."""
    keys: dict[str, list[str]] = {}
    modified: dict[str, datetime.datetime] = {}
    for key, at in bucket.listing("sets/"):
        set_id = key.split("/")[1] if key.count("/") >= 2 else ""
        if set_id:
            keys.setdefault(set_id, []).append(key)
            modified[set_id] = max(modified.get(set_id, at), at)
    headers: dict[str, dict[str, Any]] = {}
    unreadable = 0
    for set_id, members in keys.items():
        if manifest_key(set_id) in members:
            try:
                with bucket.reader(manifest_key(set_id)) as src:
                    headers[set_id] = manifest_header(src)
            except RegionalBackupError:
                unreadable += 1
                logger.warning("regional backup: unreadable manifest in set %s", set_id)
    newest = max(headers, key=lambda s: headers[s]["created_at"], default=None)
    removed_sets = 0
    for set_id, members in keys.items():
        if set_id in headers:
            if set_id == newest:
                continue
            if datetime.datetime.fromisoformat(headers[set_id]["expires_at"]) > now:
                continue
            del headers[set_id]
            # The manifest first: a half-deleted set is then merely incomplete.
            bucket.delete([manifest_key(set_id)])
        elif manifest_key(set_id) in members or modified[set_id] > now - INCOMPLETE_TTL:
            continue  # an unreadable manifest is kept; a young incomplete set may be running
        bucket.delete(sorted(k for k in members if k != manifest_key(set_id)))
        removed_sets += 1
    if unreadable:
        # Its references are unknown, so no file can be proven unreferenced.
        return {
            "sets_removed": removed_sets,
            "blobs_removed": 0,
            "unreadable_manifests": unreadable,
        }
    referenced: set[str] = set()
    for set_id in headers:
        with tempfile.TemporaryFile() as copy:
            with bucket.reader(manifest_key(set_id)) as src:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    copy.write(chunk)
            copy.seek(0)
            referenced.update(entry["object"] for entry in manifest_blobs(copy))
    orphans = [key for key, _at in bucket.listing("blobs/") if key not in referenced]
    bucket.delete(orphans)
    return {"sets_removed": removed_sets, "blobs_removed": len(orphans), "unreadable_manifests": 0}


# --------------------------------------------------------------------------- the job


def _source_stores() -> dict[str, BlobStore]:
    from app.services.blobstore import blob_store_for
    from app.services.erasure.ledger import ledger_store

    stores: dict[str, BlobStore] = {LEDGER: ledger_store()}
    for backend in ("fs", "s3"):
        try:
            stores[backend] = blob_store_for(backend)
        except RuntimeError:
            pass  # unconfigured: a row naming it fails the capture by code
    return stores


async def _heartbeat(url: str) -> None:
    from app.services.secops.notify import post_off_host

    # net_guard-validated, redirects off, bounded; the URL itself is never logged.
    if not await post_off_host(url):
        logger.warning("regional backup heartbeat not delivered")


async def run_regional_backup(
    *,
    source: Source | None = None,
    bucket: Bucket | None = None,
    stores: Mapping[str, BlobStore] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any] | None:
    """Capture one verified set, expire old ones, then ping the heartbeat. None when skipped."""
    settings = get_settings()
    if not settings.regional_backup_enabled():
        logger.info("regional backups not configured")
        return None
    if source is None:
        import app.db as _db

        if _db.engine.dialect.name != "postgresql":
            logger.warning("regional backups need PostgreSQL; skipped")
            return None
        source = PgSource(_db.engine, settings.database_url, settings.db_ssl)
    bucket = bucket if bucket is not None else S3Bucket.from_settings(settings)
    stores = stores if stores is not None else _source_stores()
    now = now or datetime.datetime.now(datetime.UTC)
    async with source.lock() as held:
        if not held:
            logger.warning(
                "regional backup skipped: a capture or a family key change holds the lock"
            )
            return None
        failure: BaseException | None = None
        summary: dict[str, Any] | None = None
        try:
            summary = await _capture_set(
                source,
                bucket,
                stores,
                custody_pem=settings.regional_backup_custody_public_key.encode(),
                max_days=settings.backup_max_days,
            )
        except Exception as exc:  # noqa: BLE001 - expiry still runs; re-raised below
            failure = exc
            code = exc.code if isinstance(exc, RegionalBackupError) else type(exc).__name__
            logger.error("regional backup capture failed (%s)", code)
        # Expiry runs even after a failed capture: the retention limit binds regardless.
        expired_cleanly = False
        try:
            removed = await asyncio.to_thread(expire, bucket, now)
            logger.info("regional backup expiry: %s", json.dumps(removed, sort_keys=True))
            expired_cleanly = not removed["unreadable_manifests"]
        except Exception as exc:  # noqa: BLE001 - logged by class; the set itself stands
            logger.error("regional backup expiry failed (%s)", type(exc).__name__)
    if failure is not None:
        raise failure
    url = settings.regional_backup_heartbeat_url.get_secret_value()
    # No ping unless the retention limit was enforced too, so a stuck expiry alerts.
    if url and expired_cleanly:
        await _heartbeat(url)
    return summary


__all__ = [
    "FORMAT",
    "Bucket",
    "FsBucket",
    "PgSource",
    "RegionalBackupError",
    "S3Bucket",
    "Snapshot",
    "blob_key",
    "dump_key",
    "expire",
    "inventory",
    "manifest_blobs",
    "manifest_header",
    "manifest_key",
    "run_regional_backup",
    "write_manifest",
]
