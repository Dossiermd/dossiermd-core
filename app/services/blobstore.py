"""Pluggable blob storage — move encrypted blob bytes out of Postgres (opt-in).

The default (``db``) keeps every large blob (document files, member photos, GPS
route tracks) in its existing ``*_ciphertext`` DB column, exactly as before — so
with no configuration nothing changes. An operator with tens of GB of encrypted
files can instead set ``DM_BLOB_BACKEND=fs`` (+ ``DM_BLOB_FS_ROOT``) to keep the
bytes on a filesystem, or ``DM_BLOB_BACKEND=s3`` (+ ``DM_BLOB_S3_*``) to offload to
S3-compatible object storage (AWS S3, MinIO or another S3 API), leaving only
Tier-0 metadata + a ``storage_ref`` in the DB. Any non-``db`` backend is handled
identically by every caller (write / read / delete / DEK-rotation / cold egress) —
the row's recorded ``*_storage_backend`` decides where its bytes live.

**The store never sees plaintext.** Bytes reaching :meth:`BlobStore.put` are
*already ciphertext* (AES-256-GCM under the family DEK, bound to the row's AAD,
produced through :func:`app.security.boundary.open_family_cipher`). The store is
dumb byte storage — it neither encrypts nor decrypts. Encryption stays exactly
where it is; this is purely *where the ciphertext bytes live*.

This mirrors the KMS abstraction (``app/security/kms.py``): one small interface,
a local default, and room to add an S3/object-storage backend later against the
same three methods with zero changes to callers.
"""

from __future__ import annotations

import abc
import asyncio
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from functools import lru_cache, partial
from pathlib import Path
from typing import IO, Any, cast

from app.config import get_settings
from app.services.cost_admission import thread_work_to_completion

# A file is copied into the store this many bytes at a time.
_COPY_BYTES = 1 << 20

# The backend identifiers persisted on each row's ``*_storage_backend`` column.
# A row written before this feature (or under the default) reads as ``"db"``.
BACKEND_DB = "db"
BACKEND_FS = "fs"
BACKEND_S3 = "s3"


class BlobStore(abc.ABC):
    """Dumb ciphertext-byte storage. ``backend`` is the identifier stamped on rows
    so a read knows where to look (and old ``db`` rows keep working when the active
    backend is ``fs``)."""

    backend: str

    @abc.abstractmethod
    async def put(self, ref: str, data: bytes | IO[bytes]) -> None:
        """Store ``data``. A file is read from its current position, a piece at a time."""

    @abc.abstractmethod
    async def get(self, ref: str) -> bytes: ...

    @abc.abstractmethod
    def iter_chunks(self, ref: str) -> AsyncIterator[bytes]: ...

    @abc.abstractmethod
    async def delete(self, ref: str) -> None: ...

    @abc.abstractmethod
    async def list_refs(self, prefix: str) -> list[str]: ...


async def _in_thread(write: Callable[[], None], data: bytes | IO[bytes]) -> None:
    """A cancelled caller waits for the write only when it is about to close a file still read."""
    if isinstance(data, bytes):
        await asyncio.to_thread(write)
    else:
        await thread_work_to_completion(write)


class DbBlobStore(BlobStore):
    """The current behaviour: bytes live in the DB ``*_ciphertext`` columns.

    This is a no-op shim — when it is the active backend, callers keep the bytes in
    their DB columns and never route through the store, so the code path is byte-for-byte
    identical to today. Its methods are never called on the write/read hot path; they
    raise so a stray call is loud rather than silently wrong."""

    backend = BACKEND_DB

    async def put(
        self, ref: str, data: bytes | IO[bytes]
    ) -> None:  # pragma: no cover - never called
        raise RuntimeError("DbBlobStore stores bytes in the DB column, not via put()")

    async def get(self, ref: str) -> bytes:  # pragma: no cover - never called
        raise RuntimeError("DbBlobStore reads bytes from the DB column, not via get()")

    async def iter_chunks(self, ref: str) -> AsyncIterator[bytes]:
        raise RuntimeError("DbBlobStore reads chunks from the database column")
        yield b""  # pragma: no cover -- declares the async iterator shape

    async def delete(self, ref: str) -> None:  # pragma: no cover - never called
        # A ``db`` blob is removed by deleting its row; nothing to do here.
        return None

    async def list_refs(self, prefix: str) -> list[str]:
        raise NotImplementedError("DbBlobStore has no off-database refs to list")


class BlobNotFound(FileNotFoundError):
    """A referenced blob is missing from external storage."""


class FsBlobStore(BlobStore):
    """Filesystem-backed store: one file per blob under ``root_dir``, keyed by a
    server-generated, family-scoped ``ref`` (``<family_id>/<uuid>.bin``).

    ``ref`` is ALWAYS server-generated (:func:`new_ref`) — never user input — but we
    still hard-guard against path traversal (no ``..``/absolute components; the resolved
    path must stay under the root) as defence-in-depth."""

    backend = BACKEND_FS

    def __init__(self, root_dir: str) -> None:
        if not root_dir:
            raise ValueError("FsBlobStore requires a non-empty root directory")
        self._root = Path(root_dir).resolve()

    def _resolve(self, ref: str) -> Path:
        # Reject anything that isn't a plain relative ref made of safe segments.
        if not ref or ref.startswith(("/", "\\")) or ".." in ref.replace("\\", "/").split("/"):
            raise ValueError(f"unsafe blob ref: {ref!r}")
        path = (self._root / ref).resolve()
        root_s = str(self._root)
        if path != self._root and not str(path).startswith(root_s + os.sep):
            raise ValueError(f"blob ref escapes storage root: {ref!r}")
        return path

    async def put(self, ref: str, data: bytes | IO[bytes]) -> None:
        path = self._resolve(ref)

        def _write() -> None:
            # Owner-only from creation. These files are document/photo/route CIPHERTEXT, but a
            # world-readable blob store still hands an attacker (or another container sharing
            # the mount) every encrypted object to take away and work on offline. Create the
            # tree 0700 and the files 0600 rather than inheriting whatever umask the process
            # happens to run under.
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Write to a temp file then atomically rename, so a crash never leaves a
            # half-written blob at the final ref.
            tmp = path.with_suffix(path.suffix + ".tmp")
            # Open with the mode set at creation — a write-then-chmod leaves a window in which
            # the file exists with default permissions.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    if isinstance(data, bytes):
                        fh.write(data)
                    else:
                        shutil.copyfileobj(data, fh, _COPY_BYTES)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            os.replace(tmp, path)

        await _in_thread(_write, data)

    async def get(self, ref: str) -> bytes:
        path = self._resolve(ref)

        def _read() -> bytes:
            try:
                return path.read_bytes()
            except FileNotFoundError as exc:  # pragma: no cover - surfaced as BlobNotFound
                raise BlobNotFound(f"blob not found: {ref!r}") from exc

        return await thread_work_to_completion(_read)

    async def iter_chunks(self, ref: str) -> AsyncIterator[bytes]:
        # Reads wait for their thread even when the consumer is cancelled, so the file is
        # never closed under an in-flight read (public capability downloads); a file
        # opened after cancellation won is closed rather than left to the GC.
        path = self._resolve(ref)
        try:
            source = await thread_work_to_completion(
                lambda: path.open("rb"), on_late_result=lambda late: late.close()
            )
        except FileNotFoundError as exc:
            raise BlobNotFound(f"blob not found: {ref!r}") from exc
        try:
            while raw := await thread_work_to_completion(partial(source.read, 65536)):
                yield raw
        finally:
            source.close()

    async def delete(self, ref: str) -> None:
        path = self._resolve(ref)

        def _unlink() -> None:
            path.unlink(missing_ok=True)
            # What a process killed during ``put`` left behind.
            path.with_suffix(path.suffix + ".tmp").unlink(missing_ok=True)

        await asyncio.to_thread(_unlink)

    async def list_refs(self, prefix: str) -> list[str]:
        directory = self._resolve(prefix)

        def _list() -> list[str]:
            refs: list[str] = []
            pending = [directory]
            while pending:
                path = pending.pop()
                try:
                    entries = os.scandir(path)
                except FileNotFoundError:
                    if path == directory:
                        return []
                    raise
                with entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file():
                            refs.append(Path(entry.path).relative_to(self._root).as_posix())
            return sorted(refs)

        return await asyncio.to_thread(_list)


class S3BlobStore(BlobStore):
    """S3-compatible object storage (AWS S3, MinIO or another S3 API). Holds only
    ciphertext, like the other backends — it never encrypts/decrypts.

    boto3 is imported lazily (only this backend needs it) and its client is synchronous, so
    every call is wrapped in :func:`asyncio.to_thread`. A ``client`` may be injected for tests
    (so the suite needs neither boto3 nor a network)."""

    backend = BACKEND_S3

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None = None,
        region: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        client: object | None = None,
    ) -> None:
        if not bucket:
            raise ValueError("S3BlobStore requires a bucket name")
        self._bucket = bucket
        if client is not None:
            self._client = client
            return
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:  # pragma: no cover - operator install issue
            raise RuntimeError(
                'DM_BLOB_BACKEND=s3 requires boto3 — install with pip install "dossiermd[s3]"'
            ) from exc
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region or None,
            aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None,
            # Some calls run under a family's lock, so an unresponsive store must fail in a
            # bounded time. Both are per wait, not per transfer: a large file is unaffected.
            # The connect timeout also covers each wait while a file is being sent.
            config=Config(
                connect_timeout=30,
                read_timeout=30,
                retries={"total_max_attempts": 3, "mode": "standard"},
            ),
        )

    async def put(self, ref: str, data: bytes | IO[bytes]) -> None:
        def _put() -> None:
            client = cast(Any, self._client)
            if isinstance(data, bytes):
                client.put_object(Bucket=self._bucket, Key=ref, Body=data)
                return
            from boto3.s3.transfer import TransferConfig

            # A large file goes up in parts, one at a time, so one part is in memory. A failed
            # upload is aborted, which removes its parts.
            client.upload_fileobj(data, self._bucket, ref, Config=TransferConfig(use_threads=False))

        await _in_thread(_put, data)

    async def get(self, ref: str) -> bytes:
        def _read() -> bytes:
            try:
                obj = self._client.get_object(Bucket=self._bucket, Key=ref)
                return obj["Body"].read()
            except Exception as exc:  # noqa: BLE001 — map a missing key to BlobNotFound
                code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
                if code in ("NoSuchKey", "NotFound", "404") or type(exc).__name__ == "NoSuchKey":
                    raise BlobNotFound(f"blob not found: {ref!r}") from exc
                raise

        return await thread_work_to_completion(_read)

    async def iter_chunks(self, ref: str) -> AsyncIterator[bytes]:
        try:
            # A body that arrives after cancellation won goes back to the connection pool.
            response = await thread_work_to_completion(
                lambda: cast(Any, self._client).get_object(Bucket=self._bucket, Key=ref),
                on_late_result=lambda late: late["Body"].close(),
            )
            body = response["Body"]
            try:
                while raw := await thread_work_to_completion(partial(body.read, 65536)):
                    yield raw
            finally:
                body.close()
        except Exception as exc:  # noqa: BLE001 — same missing-object contract as get()
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "NotFound", "404") or type(exc).__name__ == "NoSuchKey":
                raise BlobNotFound(f"blob not found: {ref!r}") from exc
            raise

    async def delete(self, ref: str) -> None:
        # S3 delete is idempotent — deleting a missing key is a no-op.
        await asyncio.to_thread(lambda: self._client.delete_object(Bucket=self._bucket, Key=ref))

    async def list_refs(self, prefix: str) -> list[str]:
        def _list() -> list[str]:
            paginator = cast(Any, self._client).get_paginator("list_objects_v2")
            return sorted(
                obj["Key"]
                for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix)
                for obj in page.get("Contents", [])
            )

        return await asyncio.to_thread(_list)


def new_ref(family_id: uuid.UUID | str, *, suffix: str = ".bin") -> str:
    """A fresh family-scoped, unguessable blob ref (never derived from user input)."""
    return f"{family_id}/{uuid.uuid4().hex}{suffix}"


@lru_cache(maxsize=1)
def _s3_store(
    bucket: str,
    endpoint_url: str | None,
    region: str | None,
    access_key: str | None,
    secret_key: str | None,
) -> S3BlobStore:
    """One client per configuration: building one is slow, and a client is thread-safe."""
    return S3BlobStore(
        bucket=bucket,
        endpoint_url=endpoint_url,
        region=region,
        access_key=access_key,
        secret_key=secret_key,
    )


def blob_store_for(backend: str) -> BlobStore:
    """Build the recorded backend's store; refuse unknown or unconfigured backends."""
    settings = get_settings()
    backend = backend.lower()
    if backend == BACKEND_DB:
        return DbBlobStore()
    if backend == BACKEND_FS:
        root = getattr(settings, "blob_fs_root", None)
        if not root:
            raise RuntimeError(
                "DM_BLOB_BACKEND=fs requires DM_BLOB_FS_ROOT to point at a writable directory"
            )
        return FsBlobStore(root)
    if backend == BACKEND_S3:
        if not getattr(settings, "blob_s3_bucket", None):
            raise RuntimeError("DM_BLOB_BACKEND=s3 requires DM_BLOB_S3_BUCKET")
        return _s3_store(
            settings.blob_s3_bucket,
            settings.blob_s3_endpoint_url,
            settings.blob_s3_region,
            settings.blob_s3_access_key,
            (
                settings.blob_s3_secret_key.get_secret_value()
                if settings.blob_s3_secret_key is not None
                else None
            ),
        )
    raise RuntimeError("unknown blob storage backend")


def get_blob_store() -> BlobStore:
    """The configured blob store. Default (``DM_BLOB_BACKEND`` unset or ``"db"``) →
    :class:`DbBlobStore`, i.e. zero behaviour change. ``"fs"`` → :class:`FsBlobStore`
    rooted at ``DM_BLOB_FS_ROOT`` (required — refuse to guess a location)."""
    settings = get_settings()
    return blob_store_for(getattr(settings, "blob_backend", None) or BACKEND_DB)


__all__ = [
    "BACKEND_DB",
    "BACKEND_FS",
    "BACKEND_S3",
    "BlobStore",
    "DbBlobStore",
    "FsBlobStore",
    "S3BlobStore",
    "BlobNotFound",
    "blob_store_for",
    "get_blob_store",
    "new_ref",
]
