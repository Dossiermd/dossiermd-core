"""ZIP build admission and a bounded off-loop ZIP sink.

Every archive, backup and collection ZIP build reserves ONE build slot:

* a known family's distributed lease first — a PostgreSQL advisory transaction lock
  ``dm_zip:<family>`` on its own connection, never the family crypto lock — so a flood of
  one family's builds is refused at its lease and can never occupy a second process slot;
* then one of two process slots, each owning admission to a dedicated two-worker ZIP
  executor (never the KDF executor, never the default executor).

Refusal is immediate and retryable: ``zip_busy`` (503, Retry-After 1) when the family or
the process is already building, ``security_store_unavailable`` (503, Retry-After 5) when the
lease store cannot answer. There is no local fallback and no waiting queue.

:class:`AsyncZipWriter` keeps database, decryption and rendering on the event loop and sends
only bounded bytes and pure ZIP operations to the slot's worker, one submission at a time,
each at most 1 MiB. A cancelled caller waits for its running ZIP thread before the slot and
lease are released. Streaming a finished artifact to the client holds no build slot.
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
import zipfile
from collections.abc import AsyncIterator, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import IO, BinaryIO
from uuid import UUID

import anyio
import anyio.lowlevel
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, AsyncTransaction

from app.services import cost_admission
from app.services.admission_observer import record
from app.services.output_encoding import ZipNames

#: One submission's maximum payload: a ZIP thread never receives more than this at once.
ZIP_CHUNK = 1024 * 1024
ZIP_PROCESS_SLOTS = 2

_ZIP_SLOTS = threading.BoundedSemaphore(ZIP_PROCESS_SLOTS)
_ZIP_EXECUTOR = ThreadPoolExecutor(max_workers=ZIP_PROCESS_SLOTS, thread_name_prefix="zip-build")


def zip_busy() -> HTTPException:
    return HTTPException(
        503,
        {"code": "zip_busy", "message": "Building files is busy. Try again in 1 second."},
        headers={"Retry-After": "1"},
    )


async def _zip_thread_work[T](operation: Callable[[], T]) -> T:
    """Run one pure operation on the ZIP executor. A cancelled caller waits for the thread
    to finish (so the slot is released only after the work stops) and then re-raises."""
    future = asyncio.get_running_loop().run_in_executor(_ZIP_EXECUTOR, operation)
    cancelled: BaseException | None = None
    while True:
        try:
            with anyio.CancelScope(shield=True):
                await asyncio.wait({future})
        except asyncio.CancelledError as exc:
            cancelled = exc
            if not future.done():
                continue
        break
    if cancelled is not None:
        raise cancelled
    await anyio.lowlevel.checkpoint_if_cancelled()
    return future.result()


class ZipBuildSlot:
    """An admitted build: one family lease (when known) plus one process slot."""

    def __init__(
        self,
        family_id: UUID,
        connection: AsyncConnection | None,
        transaction: AsyncTransaction | None,
    ) -> None:
        self.family_id = family_id
        self._connection = connection
        self._transaction = transaction
        self._submission = asyncio.Lock()
        self.live = True

    async def run[T](self, operation: Callable[[], T]) -> T:
        """A PURE bounded operation on this slot's ZIP worker, one at a time per slot."""
        if not self.live:
            raise RuntimeError("ZIP build slot is no longer admitted")
        async with self._submission:
            return await _zip_thread_work(operation)

    async def read_all(self, source: IO[bytes]) -> bytes:
        """A finished spool's bytes for the existing single-buffer artifact store, read in
        bounded 1 MiB pure submissions; the slot stays held until the caller stores it."""
        await self.run(lambda: source.seek(0))
        pieces: list[bytes] = []
        while piece := await self.run(lambda: source.read(ZIP_CHUNK)):
            pieces.append(piece)
        return b"".join(pieces)

    def require(self, family_id: UUID) -> None:
        """A supplied slot must be live and belong to this family (never caller-selectable)."""
        if not self.live or family_id != self.family_id:
            raise RuntimeError("ZIP build slot does not belong to this build")

    async def confirm(self) -> None:
        """Probe the lease before an artifact is returned; a lost lease withholds it."""
        if self._connection is None:
            return
        try:
            async with asyncio.timeout(cost_admission.STORE_DEADLINE_SECONDS):
                if (
                    self._connection.invalidated
                    or self._transaction is None
                    or not self._transaction.is_active
                ):
                    raise ConnectionError("ZIP family lease lost")
                await self._connection.execute(text("SELECT 1"))
        except Exception:
            raise cost_admission._unavailable() from None


@asynccontextmanager
async def zip_build_slot(
    family_id: UUID, *, family_engine: AsyncEngine | None
) -> AsyncIterator[ZipBuildSlot]:
    """Family lease first (PostgreSQL only), then a process slot; both are released once,
    after any running ZIP thread has finished."""
    if family_engine is not None and family_engine.dialect.name != "postgresql":
        raise ValueError("Known-family ZIP admission requires a PostgreSQL engine")
    connection: AsyncConnection | None = None
    transaction: AsyncTransaction | None = None
    slot_taken = False
    try:
        if family_engine is not None:
            try:
                async with asyncio.timeout(cost_admission.STORE_DEADLINE_SECONDS):
                    connection = await family_engine.connect()
                    transaction = await connection.begin()
                    admitted = await connection.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_zip:{family_id}"},
                    )
            except Exception:
                record("zip.family")
                raise cost_admission._unavailable() from None
            record("zip.family")
            if not admitted:
                raise zip_busy()
        slot_taken = _ZIP_SLOTS.acquire(blocking=False)
        record("zip.process")
        if not slot_taken:
            raise zip_busy()
        slot = ZipBuildSlot(family_id, connection, transaction)
        try:
            yield slot
        finally:
            slot.live = False
    finally:
        try:
            if connection is not None:
                # Shielded: under anyio's level-triggered cancellation the rollback would
                # otherwise raise CancelledError and leave dm_zip:<family> held until GC.
                # The release's own one-second store deadlines bound this.
                with anyio.CancelScope(shield=True), suppress(HTTPException):
                    # The build already finished or failed; release loss never replaces it.
                    await cost_admission._release_lease(connection, transaction)
        finally:
            if slot_taken:
                _ZIP_SLOTS.release()


@asynccontextmanager
async def build_entrance(
    session: AsyncSession, family_id: UUID, build_slot: ZipBuildSlot | None
) -> AsyncIterator[ZipBuildSlot]:
    """Every builder's entrance: a caller's admitted slot (same family, still live), else a
    fresh reservation — so the CLI, move-out and job paths cannot skip admission."""
    if build_slot is not None:
        build_slot.require(family_id)
        yield build_slot
        return
    engine = cost_admission.family_kdf_engine(session)
    async with zip_build_slot(family_id, family_engine=engine) as slot:
        yield slot


def _pieces(data: bytes | str) -> Iterable[bytes]:
    encoded = data.encode() if isinstance(data, str) else data
    view = memoryview(encoded)
    if not view:
        return [b""]
    return (bytes(view[start : start + ZIP_CHUNK]) for start in range(0, len(view), ZIP_CHUNK))


class AsyncZipWriter:
    """The patient-data ZIP writer for admitted builds: ``ZipEntries``' name rules on the
    loop, every ZipFile open/write/close/spool operation on the slot's ZIP worker."""

    def __init__(
        self,
        slot: ZipBuildSlot,
        *,
        spool: IO[bytes] | None = None,
        spool_limit: int = 16 * 1024 * 1024,
        allow_zip64: bool = True,
    ) -> None:
        self._slot = slot
        self._spool: IO[bytes] = (
            spool if spool is not None else tempfile.SpooledTemporaryFile(max_size=spool_limit)
        )
        self._allow_zip64 = allow_zip64
        self._zip: zipfile.ZipFile | None = None
        self._names = ZipNames()
        self.max_submission = 0

    async def _archive(self) -> zipfile.ZipFile:
        if self._zip is None:
            spool, zip64 = self._spool, self._allow_zip64
            self._zip = await self._slot.run(
                lambda: zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED, allowZip64=zip64)
            )
        return self._zip

    async def _member(
        self, path: str, chunks: Iterable[bytes], force_zip64: bool, *, stored: bool = False
    ) -> None:
        archive = await self._archive()
        # Set on the archive, not on a ZipInfo: opening by name also gives the member its date.
        archive.compression = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
        member = await self._slot.run(lambda: archive.open(path, "w", force_zip64=force_zip64))
        # zipfile records the member when it closes, even on error: the name is taken now.
        self._names.add(path)
        try:
            for chunk in chunks:
                for piece in _pieces(chunk):
                    self.max_submission = max(self.max_submission, len(piece))
                    await self._slot.run(partial(member.write, piece))
        finally:
            await self._slot.run(member.close)

    async def write_path(
        self, path: str, data: bytes | str, *, force_zip64: bool = False, stored: bool = False
    ) -> str:
        """``stored`` writes the member uncompressed."""
        self._names.check_path(path)
        await self._member(
            path,
            [data.encode() if isinstance(data, str) else data],
            force_zip64,
            stored=stored,
        )
        return path

    async def write_flat(self, name: str, data: bytes | str) -> str:
        entry = self._names.allocate_flat(name)
        await self._member(entry, [data.encode() if isinstance(data, str) else data], False)
        return entry

    async def copy_from(
        self, path: str, source: IO[bytes], offset: int, size: int, *, force_zip64: bool = False
    ) -> str:
        """Copy ``size`` bytes at ``offset`` of a local spool into one member; each 1 MiB
        read+write pair is one pure submission (no disk read on the loop)."""
        self._names.check_path(path)
        archive = await self._archive()
        member = await self._slot.run(lambda: archive.open(path, "w", force_zip64=force_zip64))
        self._names.add(path)
        try:
            await self._slot.run(lambda: source.seek(offset))
            remaining = size
            while remaining:
                step = min(ZIP_CHUNK, remaining)
                self.max_submission = max(self.max_submission, step)

                def copy(step: int = step) -> int:
                    chunk = source.read(step)
                    member.write(chunk)
                    return len(chunk)

                copied = await self._slot.run(copy)
                if copied == 0:
                    raise EOFError("source spool ended early")
                remaining -= copied
        finally:
            await self._slot.run(member.close)
        return path

    async def read_range(self, source: IO[bytes], offset: int, size: int) -> bytes:
        """Read a staged range off-loop in bounded submissions (preview batches)."""
        await self._slot.run(lambda: source.seek(offset))
        pieces: list[bytes] = []
        remaining = size
        while remaining:
            step = min(ZIP_CHUNK, remaining)
            self.max_submission = max(self.max_submission, step)
            piece = await self._slot.run(partial(source.read, step))
            if not piece:
                raise EOFError("source spool ended early")
            pieces.append(piece)
            remaining -= len(piece)
        return b"".join(pieces)

    def namelist(self) -> list[str]:
        return [] if self._zip is None else self._zip.namelist()

    async def finish(self) -> BinaryIO:
        archive = await self._archive()
        spool = self._spool
        await self._slot.run(archive.close)
        await self._slot.run(lambda: spool.seek(0))
        return spool  # type: ignore[return-value]

    async def abort(self) -> None:
        try:
            if self._zip is not None:
                archive = self._zip
                with suppress(Exception):
                    await self._slot.run(archive.close)
        finally:
            # A cancelled close still drops the spool (its disk file) exactly once.
            with suppress(Exception):
                self._spool.close()
