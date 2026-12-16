"""Storage for the append-only erasure ledger index.

Layout under the ledger store (``ledger_store()``), beside the legacy one-object-per-request
``erasure-ledger/<id>.json`` mirror, which is still written and never deleted:

- ``erasure-ledger-index/identity.json`` — the ledger's UUID, created put-if-absent once;
- ``erasure-ledger-index/pages/<20-digit sequence>.json`` — immutable pages of complete
  ledger entries, created put-if-absent only and never overwritten;
- ``erasure-ledger-index/head.json`` — the newest published page's sequence and hash, moved
  forward only by compare-and-swap.

The filesystem store links a fully written temporary file into place (an existing page or
identity is never replaced) and serialises head swaps with an interprocess ``flock`` plus a
byte comparison. The S3 store uses conditional writes (``If-None-Match: *`` / ``If-Match``
on the returned ETag); a provider that refuses them is an unavailable index, never a
fallback to an unconditional write. Every call runs off the event loop under a deadline.
Pages are addressed by sequence: the tail is found by probing forward, never by listing.
The only listing is the bounded legacy pager used by the one-shot conversion.
"""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import errno
import hashlib
import logging
import os
import time
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger("dossiermd.erasure.ledger_index")

INDEX_PREFIX = "erasure-ledger-index/"
IDENTITY_REF = f"{INDEX_PREFIX}identity.json"
HEAD_REF = f"{INDEX_PREFIX}head.json"
PROBE_PREFIX = f"{INDEX_PREFIX}probe/"
LEGACY_PREFIX = "erasure-ledger/"
# One store call never waits longer than this, whatever budget remains.
STORE_CALL_SECONDS = 1.0
_T = TypeVar("_T")


class LedgerHistoryIncomplete(RuntimeError):
    """Missing, gapped, mismatched or rolled-back erasure history. Fixed, source-free text."""

    def __init__(self) -> None:
        super().__init__("erasure ledger history is incomplete")


class LedgerIndexUnavailable(RuntimeError):
    """The index store, a deadline or a required conditional write is unavailable."""

    def __init__(self) -> None:
        super().__init__("erasure ledger index is unavailable")


def page_ref(sequence: int) -> str:
    return f"{INDEX_PREFIX}pages/{sequence:020d}.json"


@dataclasses.dataclass(frozen=True)
class VersionedHead:
    """The head's exact bytes and its opaque storage version (FS: content hash; S3: ETag)."""

    data: bytes
    token: str


@dataclasses.dataclass(frozen=True)
class RefPage:
    refs: tuple[str, ...]
    next_cursor: str | None


class LedgerIndexStore(abc.ABC):
    """Narrow conditional-write store for the index. ``calls`` counts operations by kind
    (tests assert that startup never lists)."""

    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()

    async def _run(self, kind: str, fn: Callable[[], _T], timeout: float) -> _T:
        self.calls[kind] += 1
        try:
            async with asyncio.timeout(max(0.001, min(STORE_CALL_SECONDS, timeout))):
                return await asyncio.to_thread(fn)
        except (LedgerHistoryIncomplete, LedgerIndexUnavailable):
            raise
        except Exception:  # noqa: BLE001 - any store/deadline failure is a closed index
            raise LedgerIndexUnavailable() from None

    @abc.abstractmethod
    async def read_identity(self, *, timeout: float = STORE_CALL_SECONDS) -> bytes | None: ...

    @abc.abstractmethod
    async def create_identity(self, data: bytes, *, timeout: float = STORE_CALL_SECONDS) -> bool:
        """Create the identity only when absent; False when one already exists."""

    @abc.abstractmethod
    async def read_head(self, *, timeout: float = STORE_CALL_SECONDS) -> VersionedHead | None: ...

    @abc.abstractmethod
    async def read_page(
        self, sequence: int, *, timeout: float = STORE_CALL_SECONDS
    ) -> bytes | None: ...

    @abc.abstractmethod
    async def put_page_if_absent(
        self, sequence: int, data: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        """Create an immutable page; False (and nothing written) when it already exists."""

    @abc.abstractmethod
    async def compare_exchange_head(
        self, expected_token: str | None, value: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        """Replace the head only if its version is still ``expected_token`` (None: absent)."""

    @abc.abstractmethod
    async def legacy_page(
        self, after: str | None, limit: int = 500, *, timeout: float = STORE_CALL_SECONDS
    ) -> RefPage:
        """Up to ``limit`` legacy ``erasure-ledger/*.json`` refs sorted after ``after``."""

    @abc.abstractmethod
    async def read_legacy(self, ref: str, *, timeout: float = STORE_CALL_SECONDS) -> bytes: ...

    @abc.abstractmethod
    def _create_ref(self, ref: str, data: bytes) -> bool:
        """Synchronous put-if-absent of one ref (the same primitive pages use)."""

    @abc.abstractmethod
    def _delete_ref(self, ref: str) -> None: ...

    async def probe_conditional_writes(self, *, timeout: float = STORE_CALL_SECONDS) -> None:
        """Startup self-test: put-if-absent one fresh probe key twice. The first must
        succeed and the second must be refused, or this store cannot keep pages immutable
        or the head compare-and-swap honest: :class:`LedgerIndexUnavailable` (closed). The
        probe key is removed again (best effort; nothing reads ``probe/``)."""
        ref = f"{PROBE_PREFIX}{uuid.uuid4().hex}.json"
        try:
            first = await self._run("put", lambda: self._create_ref(ref, b"probe-1"), timeout)
            second = await self._run("put", lambda: self._create_ref(ref, b"probe-2"), timeout)
        finally:
            try:
                await self._run("delete", lambda: self._delete_ref(ref), timeout)
            except LedgerIndexUnavailable:
                logger.warning("erasure ledger index probe cleanup failed")
        if not first or second:
            raise LedgerIndexUnavailable()


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class FsLedgerIndexStore(LedgerIndexStore):
    def __init__(self, root: str | Path) -> None:
        super().__init__()
        self._root = Path(root).resolve()

    def _path(self, ref: str) -> Path:
        return self._root / ref

    @staticmethod
    def _read(path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def _write_temp(self, final: Path, data: bytes) -> Path:
        final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = final.parent / f".{final.name}.{uuid.uuid4().hex}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return tmp

    def _create(self, ref: str, data: bytes) -> bool:
        final = self._path(ref)
        tmp = self._write_temp(final, data)
        try:
            # link() never replaces an existing name: an existing page/identity stays.
            os.link(tmp, final)
        except FileExistsError:
            return False
        finally:
            tmp.unlink(missing_ok=True)
        _fsync_dir(final.parent)
        return True

    def _create_ref(self, ref: str, data: bytes) -> bool:
        return self._create(ref, data)

    def _delete_ref(self, ref: str) -> None:
        self._path(ref).unlink(missing_ok=True)

    async def read_identity(self, *, timeout: float = STORE_CALL_SECONDS) -> bytes | None:
        return await self._run("get", lambda: self._read(self._path(IDENTITY_REF)), timeout)

    async def create_identity(self, data: bytes, *, timeout: float = STORE_CALL_SECONDS) -> bool:
        return await self._run("put", lambda: self._create(IDENTITY_REF, data), timeout)

    async def read_head(self, *, timeout: float = STORE_CALL_SECONDS) -> VersionedHead | None:
        def _head() -> VersionedHead | None:
            data = self._read(self._path(HEAD_REF))
            if data is None:
                return None
            return VersionedHead(data, hashlib.sha256(data).hexdigest())

        return await self._run("get", _head, timeout)

    async def read_page(
        self, sequence: int, *, timeout: float = STORE_CALL_SECONDS
    ) -> bytes | None:
        return await self._run("get", lambda: self._read(self._path(page_ref(sequence))), timeout)

    async def put_page_if_absent(
        self, sequence: int, data: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        return await self._run("put", lambda: self._create(page_ref(sequence), data), timeout)

    async def compare_exchange_head(
        self, expected_token: str | None, value: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        import fcntl

        deadline = time.monotonic() + max(0.001, min(STORE_CALL_SECONDS, timeout))

        def _cas() -> bool:
            head = self._path(HEAD_REF)
            head.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock_fd = os.open(head.parent / "head.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError as exc:
                        if exc.errno not in (errno.EAGAIN, errno.EACCES):
                            raise
                        if time.monotonic() >= deadline:
                            raise TimeoutError from None
                        time.sleep(0.005)
                current = self._read(head)
                token = None if current is None else hashlib.sha256(current).hexdigest()
                if token != expected_token:
                    return False
                tmp = self._write_temp(head, value)
                try:
                    os.replace(tmp, head)
                finally:
                    tmp.unlink(missing_ok=True)
                _fsync_dir(head.parent)
                return True
            finally:
                os.close(lock_fd)  # closing the descriptor releases the flock

        return await self._run("cas", _cas, timeout)

    async def legacy_page(
        self, after: str | None, limit: int = 500, *, timeout: float = STORE_CALL_SECONDS
    ) -> RefPage:
        import heapq

        def _page() -> RefPage:
            directory = self._path(LEGACY_PREFIX)
            names: list[str] = []
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if not entry.name.endswith(".json") or not entry.is_file():
                            continue
                        ref = f"{LEGACY_PREFIX}{entry.name}"
                        if after is None or ref > after:
                            names.append(ref)
            except FileNotFoundError:
                return RefPage((), None)
            chosen = heapq.nsmallest(limit + 1, names)
            more = len(chosen) > limit
            refs = tuple(chosen[:limit])
            return RefPage(refs, refs[-1] if more and refs else None)

        # The one-shot conversion pager: a long scan gets the conversion's own deadline.
        self.calls["list"] += 1
        try:
            async with asyncio.timeout(max(0.001, timeout)):
                return await asyncio.to_thread(_page)
        except Exception:  # noqa: BLE001 - closed index
            raise LedgerIndexUnavailable() from None

    async def read_legacy(self, ref: str, *, timeout: float = STORE_CALL_SECONDS) -> bytes:
        def _get() -> bytes:
            data = self._read(self._path(ref))
            if data is None:
                raise LedgerHistoryIncomplete()
            return data

        return await self._run("get", _get, timeout)


def _s3_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error", {})
        code = error.get("Code", "") if isinstance(error, dict) else ""
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return str(code or status or "")
    return type(exc).__name__


_MISSING = {"NoSuchKey", "NotFound", "404"}
_PRECONDITION = {"PreconditionFailed", "412", "ConditionalRequestConflict", "409"}


class S3LedgerIndexStore(LedgerIndexStore):
    """Conditional writes only. A provider that ignores or refuses ``If-None-Match`` /
    ``If-Match`` must not be used (owner gate: provider proof); a refusal is closed."""

    def __init__(self, *, client: Any, bucket: str) -> None:
        super().__init__()
        self._client = client
        self._bucket = bucket

    def _get(self, key: str) -> tuple[bytes, str] | None:
        try:
            obj = self._client.get_object(Bucket=self._bucket, Key=key)
        except Exception as exc:  # noqa: BLE001 - only a missing key is "absent"
            if _s3_code(exc) in _MISSING or type(exc).__name__ == "NoSuchKey":
                return None
            raise
        return obj["Body"].read(), str(obj.get("ETag", ""))

    def _put_etag(self, key: str, data: bytes, **condition: str) -> str | None:
        """The new ETag, or None when the condition was refused."""
        try:
            response = self._client.put_object(Bucket=self._bucket, Key=key, Body=data, **condition)
        except Exception as exc:  # noqa: BLE001 - a lost condition is None; else closed
            if _s3_code(exc) in _PRECONDITION:
                return None
            raise
        if not isinstance(response, dict) or not response.get("ETag"):
            # Without a version token the head can never be swapped safely.
            raise LedgerIndexUnavailable()
        return str(response["ETag"])

    def _put(self, key: str, data: bytes, **condition: str) -> bool:
        return self._put_etag(key, data, **condition) is not None

    async def probe_conditional_writes(self, *, timeout: float = STORE_CALL_SECONDS) -> None:
        """The put-if-absent probe, then the head's compare-and-swap: on a fresh probe key a
        PUT with a WRONG ``If-Match`` ETag must be refused and the real ETag accepted. A
        provider that ignores ``If-Match`` would let two appenders overwrite each other's
        head, so anything else is :class:`LedgerIndexUnavailable` (closed)."""
        await super().probe_conditional_writes(timeout=timeout)
        ref = f"{PROBE_PREFIX}{uuid.uuid4().hex}.json"

        def _cas_probe() -> bool:
            created = self._put_etag(ref, b"probe-1", IfNoneMatch="*")
            if created is None:
                return False
            wrong = '"' + uuid.uuid4().hex + '"'
            if self._put_etag(ref, b"probe-2", IfMatch=wrong) is not None:
                return False
            return self._put_etag(ref, b"probe-3", IfMatch=created) is not None

        try:
            honoured = await self._run("cas", _cas_probe, timeout)
        finally:
            try:
                await self._run("delete", lambda: self._delete_ref(ref), timeout)
            except LedgerIndexUnavailable:
                logger.warning("erasure ledger index probe cleanup failed")
        if not honoured:
            raise LedgerIndexUnavailable()

    def _create_ref(self, ref: str, data: bytes) -> bool:
        return self._put(ref, data, IfNoneMatch="*")

    def _delete_ref(self, ref: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=ref)

    async def read_identity(self, *, timeout: float = STORE_CALL_SECONDS) -> bytes | None:
        def _read() -> bytes | None:
            got = self._get(IDENTITY_REF)
            return None if got is None else got[0]

        return await self._run("get", _read, timeout)

    async def create_identity(self, data: bytes, *, timeout: float = STORE_CALL_SECONDS) -> bool:
        return await self._run(
            "put", lambda: self._put(IDENTITY_REF, data, IfNoneMatch="*"), timeout
        )

    async def read_head(self, *, timeout: float = STORE_CALL_SECONDS) -> VersionedHead | None:
        def _read() -> VersionedHead | None:
            got = self._get(HEAD_REF)
            if got is None:
                return None
            if not got[1]:
                raise LedgerIndexUnavailable()
            return VersionedHead(*got)

        return await self._run("get", _read, timeout)

    async def read_page(
        self, sequence: int, *, timeout: float = STORE_CALL_SECONDS
    ) -> bytes | None:
        def _read() -> bytes | None:
            got = self._get(page_ref(sequence))
            return None if got is None else got[0]

        return await self._run("get", _read, timeout)

    async def put_page_if_absent(
        self, sequence: int, data: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        return await self._run(
            "put", lambda: self._put(page_ref(sequence), data, IfNoneMatch="*"), timeout
        )

    async def compare_exchange_head(
        self, expected_token: str | None, value: bytes, *, timeout: float = STORE_CALL_SECONDS
    ) -> bool:
        condition = {"IfNoneMatch": "*"} if expected_token is None else {"IfMatch": expected_token}
        return await self._run("cas", lambda: self._put(HEAD_REF, value, **condition), timeout)

    async def legacy_page(
        self, after: str | None, limit: int = 500, *, timeout: float = STORE_CALL_SECONDS
    ) -> RefPage:
        def _page() -> RefPage:
            kwargs: dict[str, Any] = {
                "Bucket": self._bucket,
                "Prefix": LEGACY_PREFIX,
                "MaxKeys": limit,
            }
            if after is not None:
                kwargs["StartAfter"] = after
            response = self._client.list_objects_v2(**kwargs)
            keys = [str(obj["Key"]) for obj in response.get("Contents", [])]
            refs = tuple(sorted(k for k in keys if k.endswith(".json")))
            last = max(keys) if keys else None
            return RefPage(refs, last if response.get("IsTruncated") and last else None)

        return await self._run("list", _page, timeout)

    async def read_legacy(self, ref: str, *, timeout: float = STORE_CALL_SECONDS) -> bytes:
        def _read() -> bytes:
            got = self._get(ref)
            if got is None:
                raise LedgerHistoryIncomplete()
            return got[0]

        return await self._run("get", _read, timeout)


def ledger_index_store() -> LedgerIndexStore:
    """The index store over the same storage as the legacy mirror (``ledger_store()``)."""
    from app.services.blobstore import FsBlobStore, S3BlobStore
    from app.services.erasure.ledger import ledger_store

    store = ledger_store()
    if isinstance(store, FsBlobStore):
        return FsLedgerIndexStore(store._root)
    if isinstance(store, S3BlobStore):
        return S3LedgerIndexStore(client=store._client, bucket=store._bucket)
    raise LedgerIndexUnavailable()
