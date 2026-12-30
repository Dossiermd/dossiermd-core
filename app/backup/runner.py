"""Operator-only streamed admission. No sandbox.py or in-process fallback.

Container identity, cgroup accounting, userns and cleanup reuse the document runner's
ContainerRuntime primitives. The document upload/result limits do not apply.
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import io
import json
import logging
import os
import stat
import struct
import sys
import tempfile
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from app.backup.inventory import RowLines, read_bounded_json, table_member
from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget
from app.backup.validation import (
    BackupAdmission,
    ValidatedBackup,
    read_envelope,
    restore_descriptor,
)
from parser_runner.contract import ParserFailure
from parser_runner.runtime import _ENV, DOCKER, ContainerRuntime
from restore_runner.protocol import OPERATION, frame

logger = logging.getLogger("dossiermd.restore")


@dataclass(frozen=True)
class RestoreProfile:
    wall_seconds: int = 1800
    cpu_seconds: int = 900
    memory_bytes: int = 2_147_483_648
    temporary_bytes: int = 268_435_456
    frame_bytes: int = 1_048_576
    spool_bytes: int = 10_737_418_240
    pids: int = 32
    native_threads: int = 1


class RestoreSpool:
    def __init__(self, handle: BinaryIO, path: Path, capacity: int):
        self.handle, self.path, self.capacity = handle, path, capacity
        self.used = 0
        self.sealed = False

    @classmethod
    def reserve(cls, max_bytes: int, *, directory: Path | None = None) -> RestoreSpool:
        path = directory or Path(
            os.environ.get("DM_RESTORE_SPOOL_DIR", "/var/lib/dossiermd/restore")
        )
        handle = None
        name = None
        try:
            if not 0 < max_bytes <= RestoreProfile().spool_bytes:
                raise BackupValidationError("input_limit_exceeded")
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise BackupValidationError("runner_unavailable")
            fd, name = tempfile.mkstemp(prefix="restore-", dir=path)
            handle = os.fdopen(fd, "w+b", buffering=0)
            os.posix_fallocate(fd, 0, max_bytes)
            return cls(handle, Path(name), max_bytes)
        except BaseException as exc:
            if handle is not None:
                handle.close()
            if name is not None:
                Path(name).unlink(missing_ok=True)
            if isinstance(exc, (OSError, AttributeError)):
                raise BackupValidationError("runner_unavailable") from None
            raise

    def write(self, raw: bytes) -> tuple[int, int]:
        if self.sealed or len(raw) > self.capacity - self.used:
            raise BackupValidationError("input_limit_exceeded")
        start = self.used
        if self.handle.write(raw) != len(raw):
            raise BackupValidationError("runner_unavailable")
        self.used += len(raw)
        return start, len(raw)

    def seal(self) -> None:
        self.handle.flush()
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        if os.fstat(fd).st_ino != os.fstat(self.handle.fileno()).st_ino:
            os.close(fd)
            raise BackupValidationError()
        self.handle.close()
        self.handle = os.fdopen(fd, "rb", buffering=0)
        self.sealed = True

    def close(self) -> None:
        self.handle.close()
        self.path.unlink(missing_ok=True)

    def __enter__(self) -> RestoreSpool:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class _Extent(io.RawIOBase):
    def __init__(self, spool: RestoreSpool, offset: int, size: int):
        self.spool, self.offset, self.size, self.position = spool, offset, size, 0

    def read(self, size: int = -1) -> bytes:
        amount = self.size - self.position if size < 0 else min(size, self.size - self.position)
        raw = os.pread(self.spool.handle.fileno(), amount, self.offset + self.position)
        if len(raw) != amount:
            raise BackupValidationError()
        self.position += amount
        return raw


class _Blobs(Mapping[str, BinaryIO]):
    def __init__(self, spool: RestoreSpool, extents: dict[str, tuple[int, int]]):
        self.spool, self.extents = spool, extents

    def __getitem__(self, key: str) -> BinaryIO:
        return _Extent(self.spool, *self.extents[key])  # type: ignore[return-value]

    def __iter__(self) -> Iterator[str]:
        return iter(self.extents)

    def __len__(self) -> int:
        return len(self.extents)


@dataclass(frozen=True)
class ValidatedInventoryResult:
    backup: ValidatedBackup
    extents: dict[str, tuple[int, int]]


@dataclass
class PreparedRestore:
    backup: ValidatedBackup
    spool: RestoreSpool
    extents: dict[str, tuple[int, int]]
    runner: OperatorRestoreRunner | SocketRestoreRunner

    @property
    def blobs(self) -> Mapping[str, BinaryIO]:
        return _Blobs(self.spool, self.extents)

    async def __aenter__(self) -> PreparedRestore:
        return self

    async def __aexit__(self, *args: Any) -> None:
        try:
            self.backup.index.close()
            self.spool.close()
        finally:
            await self.runner.close()


def _identity(source: BinaryIO) -> tuple[Any, ...]:
    try:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise BackupValidationError()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except (io.UnsupportedOperation, AttributeError):
        source.seek(0, 2)
        return id(source), source.tell()


@dataclass
class _Member:
    name: str
    table: str | None
    offset: int
    declared: int
    budget: DecodeBudget
    lines: RowLines
    digest: Any = field(default_factory=hashlib.sha256)


async def receive_inventory(
    source: BinaryIO,
    sink: RestoreSpool,
    receive: Callable[[], Awaitable[tuple[bytes, bytes]]],
    send: Callable[[bytes, bytes], Awaitable[None]],
) -> ValidatedInventoryResult:
    limits = BackupLimits()
    identity = _identity(source)
    source.seek(0, 2)
    size = source.tell()
    manifest = bytearray()
    aggregate = DecodeBudget(limits.max_decoded_bytes)
    digest = hashlib.sha256()
    extents: dict[str, tuple[int, int]] = {}
    current: _Member | None = None
    envelope: dict[str, Any] | None = None
    admission: BackupAdmission | None = None
    # The tables that have rows, in the order they must come; then the files the rows name.
    tables: deque[str] = deque()

    def read(table: str) -> Iterator[dict[str, Any]]:
        lines = RowLines(limits)
        offset, left = extents.get(table_member(table), (0, 0))
        while left:
            raw = os.pread(sink.handle.fileno(), min(65536, left), offset)
            if not raw:
                raise BackupValidationError()
            offset, left = offset + len(raw), left - len(raw)
            yield from lines.feed(raw)

    try:
        while True:
            kind, raw = await receive()
            if len(raw) + 1 > limits.max_frame_bytes:
                raise BackupValidationError("input_limit_exceeded")
            if kind == b"R":
                if len(raw) != 16:
                    raise BackupValidationError()
                offset, count = struct.unpack("!QQ", raw)
                if not 0 < count <= 65536 or offset > size or count > size - offset:
                    raise BackupValidationError()
                source.seek(offset)
                chunk = source.read(count)
                if len(chunk) != count:
                    raise BackupValidationError()
                await send(b"D", chunk)
            elif kind == b"M":
                if envelope is not None or not raw:
                    raise BackupValidationError()
                if len(manifest) + len(raw) > limits.max_manifest_bytes:
                    raise BackupValidationError("input_limit_exceeded")
                aggregate.consume(len(raw))
                manifest += raw
                digest.update(raw)
            elif kind in {b"B", b"F"}:
                if not manifest or current is not None:
                    raise BackupValidationError()
                if envelope is None or admission is None:
                    envelope = read_bounded_json(
                        [bytes(manifest)],
                        max_bytes=limits.max_manifest_bytes,
                        max_depth=limits.max_json_depth,
                    )
                    family_id, counts, _ = read_envelope(envelope)
                    admission = BackupAdmission(family_id, limits, directory=sink.path.parent)
                    tables.extend(table for table in admission.counts if counts[table])
                control = read_bounded_json([raw], max_bytes=4096, max_depth=4)
                if kind == b"F":
                    if (
                        set(control) != {"sha256", "members"}
                        or control["sha256"] != digest.hexdigest()
                        or type(control["members"]) is not int
                        or control["members"] != len(extents)
                        or tables
                    ):
                        raise BackupValidationError()
                    backup = admission.finish(envelope, read)
                    files = {name: extents[name] for name in extents.keys() & backup.files}
                    if len(files) != len(backup.files) or _identity(source) != identity:
                        raise BackupValidationError()
                    await send(b"A", b"")
                    return ValidatedInventoryResult(backup, files)
                if set(control) != {"name", "size"}:
                    raise BackupValidationError()
                name, declared = control["name"], control["size"]
                table = tables.popleft() if tables else None
                if (
                    not isinstance(name, str)
                    or name in extents
                    or (
                        name != table_member(table)
                        if table is not None
                        else name not in admission.files
                    )
                    or type(declared) is not int
                    or declared < 1
                ):
                    raise BackupValidationError()
                # Every file is named by an admitted row, and those are counted.
                cap = limits.max_member_bytes if table is None else limits.max_decoded_bytes
                if declared > cap:
                    raise BackupValidationError("input_limit_exceeded")
                current = _Member(
                    name, table, sink.used, declared, DecodeBudget(cap), RowLines(limits)
                )
            elif kind == b"D":
                if current is None or admission is None or not raw:
                    raise BackupValidationError()
                aggregate.consume(len(raw))
                current.budget.consume(len(raw))
                sink.write(raw)
                current.digest.update(raw)
                digest.update(raw)
                if current.table is not None:
                    for row in current.lines.feed(raw):
                        admission.add(current.table, row)
            elif kind == b"E":
                if (
                    current is None
                    or len(raw) != 32
                    or current.digest.digest() != raw
                    or current.budget.used != current.declared
                ):
                    raise BackupValidationError()
                current.lines.finish()
                extents[current.name] = current.offset, current.budget.used
                current = None
            elif kind == b"X":
                raise BackupValidationError(
                    raw.decode("ascii")
                    if raw in {b"invalid_backup", b"input_limit_exceeded"}
                    else "runner_unavailable"
                )
            else:
                raise BackupValidationError()

    except BaseException:
        if admission is not None:
            admission.index.close()
        raise


class _RestoreRuntime(ContainerRuntime):
    """Same parser-runner isolation implementation, fixed operator profile and namespace."""

    def __init__(self, image: str, lock_path: str):
        super().__init__(image, lock_path=lock_path)
        self.cpu_limit_usec = 899_000_000
        # Per docker command. Cleanup as a whole stays bounded by run()'s 5 s timeout; 1 s per
        # command turned a correct refusal into runner_unavailable when one cleanup command of a
        # spool-heavy case ran long on a busy CI runner (runtime.py:133).
        self.command_timeout_seconds = 5
        self.owner = "dossiermd-restore-v1"
        self.prefix = "dm-restore-"

    def create_arguments(self, job_id: uuid.UUID) -> tuple[str, ...]:
        # Docker has no `as` ulimit type (`docker create` refuses it). The 2 GiB address-space
        # bound is the worker's own setrlimit(RLIMIT_AS) in restore_runner/worker.py main(),
        # beside the cgroup's --memory=2g/--memory-swap=2g from the shared profile.
        return (*super().create_arguments(job_id)[:-1], "--ulimit=cpu=900", self.image)


class OperatorRestoreRunner:
    profile = RestoreProfile()

    def __init__(self, *, image: str | None = None, directory: Path | None = None):
        self.directory = directory or Path(
            os.environ.get("DM_RESTORE_SPOOL_DIR", "/var/lib/dossiermd/restore")
        )
        try:
            self.runtime = _RestoreRuntime(
                image if image is not None else os.environ.get("DM_RESTORE_RUNNER_IMAGE", ""),
                "/run/dossiermd-restore/controller.lock",
            )
        except ParserFailure:
            raise BackupValidationError("runner_unavailable") from None
        self.job_id = uuid.uuid4()
        self._closed = False
        self._cleanup_deadline: float | None = None

    async def acquire(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise BackupValidationError("runner_unavailable")
        if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:
            raise BackupValidationError("runner_unavailable")
        try:
            await self.runtime.recover()
        except ParserFailure as exc:
            raise BackupValidationError(
                "runner_busy" if exc.code == "parser_busy" else "runner_unavailable"
            ) from None

    async def run(self, source: BinaryIO, sink: RestoreSpool) -> ValidatedInventoryResult:
        state = self.runtime._job_state(self.job_id)
        tasks = []
        try:
            # Linux PR_SET_DUMPABLE: the operator retains keys, the child never does.
            if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:
                raise BackupValidationError("runner_unavailable")
            if not self.runtime.ready:
                raise BackupValidationError("runner_unavailable")
            state.used = True
            creation = asyncio.create_task(
                self.runtime._command(*self.runtime.create_arguments(self.job_id))
            )
            try:
                cid = await asyncio.shield(creation)
            except asyncio.CancelledError:
                cid = await creation
                state.container_id = cid.decode().strip()
                raise
            state.container_id = cid.decode().strip()
            if len(state.container_id) != 64 or any(
                c not in "0123456789abcdef" for c in state.container_id
            ):
                raise BackupValidationError("runner_unavailable")
            state.process = await asyncio.create_subprocess_exec(
                DOCKER,
                "start",
                "--attach",
                "--interactive",
                state.container_id,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=_ENV,
                close_fds=True,
            )
            proc = state.process
            await self.runtime._verify_started(state)

            if proc.stdin is None or proc.stdout is None:
                raise BackupValidationError("runner_unavailable")
            stdin, stdout = proc.stdin, proc.stdout

            async def receive() -> tuple[bytes, bytes]:
                raw = await stdout.readexactly(4)
                length = struct.unpack("!I", raw)[0]
                if not 1 <= length <= self.profile.frame_bytes:
                    raise BackupValidationError("input_limit_exceeded")
                data = await stdout.readexactly(length)
                return data[:1], data[1:]

            async def send(kind: bytes, raw: bytes) -> None:
                stdin.write(frame(kind, raw))
                await stdin.drain()

            source.seek(0, 2)
            descriptor = restore_descriptor()
            await send(
                b"J",
                json.dumps(
                    {"operation": OPERATION, "size": source.tell(), "descriptor": descriptor},
                    separators=(",", ":"),
                ).encode(),
            )
            transport = asyncio.create_task(receive_inventory(source, sink, receive, send))
            watch = asyncio.create_task(self.runtime._watch(state))
            tasks = [transport, watch]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if watch in done:
                await watch
                raise BackupValidationError("runner_unavailable")
            result = await transport
            stdin.close()
            if await stdout.read(1) or await proc.wait():
                raise BackupValidationError("runner_unavailable")
            return result
        except BackupValidationError:
            raise
        except (ParserFailure, OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
            raise BackupValidationError("runner_unavailable") from None
        finally:
            original_failure = sys.exception()
            self._cleanup_deadline = time.monotonic() + 5
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

            async def drain() -> None:
                # A refusal can come while the child is still sending. The engine can't kill a
                # container whose output nobody reads, so read on until it is gone.
                if state.process is not None and state.process.stdout is not None:
                    while await state.process.stdout.read(65536):
                        pass

            async def cancel() -> None:
                draining = asyncio.create_task(drain())
                try:
                    async with asyncio.timeout(5):
                        await self.runtime.cancel(self.job_id)
                except (ParserFailure, OSError, TimeoutError):
                    logger.error(
                        "restore runner cleanup did not finish; container %s%s (id %s) may remain",
                        self.runtime.prefix,
                        self.job_id,
                        state.container_id,
                    )
                    raise
                finally:
                    draining.cancel()
                    await asyncio.gather(draining, return_exceptions=True)

            cleanup = asyncio.create_task(cancel())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                try:
                    await cleanup
                except (ParserFailure, OSError, TimeoutError):
                    pass
                raise
            except (ParserFailure, OSError, TimeoutError):
                # A refusal of the file is the answer, whatever became of its container.
                if isinstance(original_failure, (asyncio.CancelledError, BackupValidationError)):
                    raise original_failure from None
                raise BackupValidationError("runner_unavailable") from None

    async def close(self) -> None:
        if self._closed:
            return
        try:
            # Child cleanup finishes before PreparedRestore is returned. A long
            # successful apply keeps the controller lock, not a live child; its
            # later descriptor release must not expire on the old kill budget.
            cleaned = all(state.cleanup_confirmed for state in self.runtime.jobs.values())
            remaining = (
                5
                if cleaned or self._cleanup_deadline is None
                else self._cleanup_deadline - time.monotonic()
            )
            if remaining <= 0:
                raise BackupValidationError("runner_unavailable")
            async with asyncio.timeout(remaining):
                await self.runtime.close()
        except (ParserFailure, OSError, TimeoutError):
            raise BackupValidationError("runner_unavailable") from None
        finally:
            self.runtime.ready = False
            if self.runtime._controller is not None:
                self.runtime._controller.close()
                self.runtime._controller = None
            self._closed = True


class SocketRestoreRunner:
    """The Compose restore runner (ADR-0072): no container engine, no privileged container.

    The `restore-runner` service is a locked-down container with no network that accepts ONE
    connection on a Unix socket in a volume only it and the operator container mount, then
    becomes the fixed inventory worker with that socket as its stdin and stdout. The frames are
    the same as the container runtime's; only the transport differs. The container exits when
    the job ends, so every restore starts a fresh one.
    """

    profile = RestoreProfile()
    connect_seconds = 30

    def __init__(self, *, path: str | None = None, directory: Path | None = None):
        self.path = path if path is not None else os.environ.get("DM_RESTORE_RUNNER_SOCKET", "")
        self.directory = directory or Path(
            os.environ.get("DM_RESTORE_SPOOL_DIR", "/var/lib/dossiermd/restore")
        )
        self._writer: asyncio.StreamWriter | None = None

    async def acquire(self) -> None:
        if not self.path:
            raise BackupValidationError("runner_unavailable")
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = self.directory.lstat()
        except OSError:
            raise BackupValidationError("runner_unavailable") from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise BackupValidationError("runner_unavailable")
        # Linux PR_SET_DUMPABLE: the operator retains keys, the runner never does.
        if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:
            raise BackupValidationError("runner_unavailable")

    async def _connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        # The runner container may still be starting: wait for its socket, bounded.
        deadline = time.monotonic() + self.connect_seconds
        while True:
            try:
                return await asyncio.open_unix_connection(self.path)
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise BackupValidationError("runner_unavailable") from None
                await asyncio.sleep(0.25)

    async def run(self, source: BinaryIO, sink: RestoreSpool) -> ValidatedInventoryResult:
        try:
            reader, writer = await self._connect()
            self._writer = writer

            async def receive() -> tuple[bytes, bytes]:
                raw = await reader.readexactly(4)
                length = struct.unpack("!I", raw)[0]
                if not 1 <= length <= self.profile.frame_bytes:
                    raise BackupValidationError("input_limit_exceeded")
                data = await reader.readexactly(length)
                return data[:1], data[1:]

            async def send(kind: bytes, raw: bytes) -> None:
                writer.write(frame(kind, raw))
                await writer.drain()

            source.seek(0, 2)
            descriptor = restore_descriptor()
            await send(
                b"J",
                json.dumps(
                    {"operation": OPERATION, "size": source.tell(), "descriptor": descriptor},
                    separators=(",", ":"),
                ).encode(),
            )
            result = await receive_inventory(source, sink, receive, send)
            # The worker exits once it has the acknowledgement: anything more is a failure.
            if await reader.read(1):
                raise BackupValidationError("runner_unavailable")
            return result
        except BackupValidationError:
            raise
        except (OSError, ValueError, asyncio.IncompleteReadError):
            raise BackupValidationError("runner_unavailable") from None
        finally:
            await self.close()

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


async def prepare_backup_restore(
    src: BinaryIO, *, runner: OperatorRestoreRunner | SocketRestoreRunner | None = None
) -> PreparedRestore:
    if runner is None:
        runner = (
            SocketRestoreRunner()
            if os.environ.get("DM_RESTORE_RUNNER_SOCKET")
            else OperatorRestoreRunner()
        )
    spool = None
    try:
        async with asyncio.timeout(runner.profile.wall_seconds):
            if hasattr(runner, "acquire"):
                await runner.acquire()
            spool = RestoreSpool.reserve(runner.profile.spool_bytes, directory=runner.directory)
            result = await runner.run(src, spool)
            spool.seal()
            return PreparedRestore(result.backup, spool, result.extents, runner)
    except BaseException as failure:
        try:
            if spool is not None:
                spool.close()
        finally:
            try:
                await runner.close()
            except BackupValidationError:
                if isinstance(failure, (asyncio.CancelledError, BackupValidationError)):
                    raise failure from None
                raise
        raise
