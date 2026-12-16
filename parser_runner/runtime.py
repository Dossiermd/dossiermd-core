"""Fresh digest-verified, userns-remapped containers on dedicated Linux compute.

Only this broker host can reach its local engine. API/worker hosts have no socket.
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

from parser_runner.contract import (
    JobHeader,
    ParserCode,
    ParserFailure,
    UploadPart,
    encode_parts,
    frame,
    header_metadata,
    wire_limit,
)

OWNER = "dossiermd-parser-v1"
OWNER_LABEL = "com.dossiermd.parser.owner"
JOB_LABEL = "com.dossiermd.parser.job"
CGROUP_ROOT = Path("/sys/fs/cgroup")
DOCKER = "/usr/bin/docker"
_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "HOME": "/nonexistent",
    "DOCKER_HOST": "unix:///run/dossiermd-parser-engine/docker.sock",
}


def unavailable() -> ParserFailure:
    return ParserFailure(ParserCode.parser_unavailable)


def _cgroup_populated(path: Path) -> bool:
    """Whether a job's cgroup still holds processes. A cgroup the engine has removed (or is
    removing: ENOENT/ENODEV) holds none, since a populated cgroup cannot be removed; any
    other read error is still a failure."""
    try:
        text = (path / "cgroup.events").read_text()
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENODEV):
            return False
        raise
    events = dict(line.split() for line in text.splitlines())
    return events.get("populated") != "0"


@dataclass
class JobState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    container_id: str | None = None
    cgroup_path: Path | None = None
    cancelled: bool = False
    used: bool = False
    process: asyncio.subprocess.Process | None = None
    cleanup_confirmed: bool = False
    started: float | None = None
    measurements: dict[str, Any] = field(default_factory=dict)


class ContainerRuntime:
    def __init__(self, image: str, *, lock_path: str = "/run/dossiermd-parser/controller.lock"):
        if not re.fullmatch(
            r"(?:sha256:[0-9a-f]{64}|[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64})", image
        ):
            raise unavailable()
        self.image, self.lock_path = image, lock_path
        self.owner = OWNER
        self.prefix = "dm-parser-"
        self.cpu_limit_usec = 60_000_000
        self.command_timeout_seconds = 15
        self.jobs: dict[UUID, JobState] = {}
        self.ready = False
        self._verified_image_id = None
        self._controller: TextIO | None = None

    def create_arguments(self, job_id: UUID) -> tuple[str, ...]:
        return (
            "create",
            "--pull=never",
            "--name=" + self.prefix + str(job_id),
            "--label=" + OWNER_LABEL + "=" + self.owner,
            "--label=" + JOB_LABEL + "=" + str(job_id),
            "--network=none",
            "--user=10001:10001",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=2g",
            "--memory-swap=2g",
            "--pids-limit=32",
            "--cpus=1",
            "--ulimit=core=0",
            "--ipc=none",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=268435456,mode=1777",
            "--env=PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
            "--env=LANG=C.UTF-8",
            "--env=OMP_NUM_THREADS=1",
            "--env=ORT_NUM_THREADS=1",
            "--env=OPENBLAS_NUM_THREADS=1",
            "--env=MKL_NUM_THREADS=1",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            "--interactive",
            self.image,
        )

    async def _command(self, *args: str) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            DOCKER,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_ENV,
            close_fds=True,
        )
        try:
            async with asyncio.timeout(self.command_timeout_seconds):
                if proc.stdout is None:
                    raise unavailable()
                result = bytearray()
                while raw := await proc.stdout.read(65536):
                    if len(result) + len(raw) > 1024**2:
                        raise unavailable()
                    result.extend(raw)
                if await proc.wait():
                    raise unavailable()
                return bytes(result)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def _inspect(self, container_id: str) -> dict[str, Any]:
        try:
            row: dict[str, Any] = json.loads(await self._command("inspect", container_id))[0]
            return row
        except (ValueError, IndexError, KeyError, TypeError):
            raise unavailable() from None

    async def recover(self) -> None:
        self.ready = False
        try:
            self._controller = open(self.lock_path, "a")
            fcntl.flock(self._controller.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = json.loads(await self._command("info", "--format", "{{json .}}"))
            if (
                info.get("CgroupVersion") != "2"
                or not any("userns" in s for s in info.get("SecurityOptions", ()))
                or not any("seccomp" in s for s in info.get("SecurityOptions", ()))
                or not {"cpu", "memory", "pids"}
                <= set((CGROUP_ROOT / "cgroup.controllers").read_text().split())
            ):
                raise unavailable()
            image = json.loads(await self._command("image", "inspect", self.image))[0]
            if self.image.startswith("sha256:"):
                if image["Id"] != self.image:
                    raise unavailable()
            elif self.image not in image.get("RepoDigests", ()):
                raise unavailable()
            self._verified_image_id = image["Id"]
            ids = (
                (
                    await self._command(
                        "ps", "-aq", "--filter", "label=" + OWNER_LABEL + "=" + self.owner
                    )
                )
                .decode()
                .split()
            )
            for cid in ids:
                row = await self._inspect(cid)
                labels = row.get("Config", {}).get("Labels", {})
                job_id = UUID(labels[JOB_LABEL])
                if job_id in self.jobs:
                    raise unavailable()
                state = self.jobs.setdefault(job_id, JobState(container_id=cid, used=True))
                if row["State"].get("Running"):
                    state.cgroup_path = self._cgroup(row["State"]["Pid"])
                await self.cancel(job_id)
            self.ready = True
        except BlockingIOError:
            raise ParserFailure(ParserCode.parser_busy) from None
        except (OSError, ValueError, KeyError, TypeError):
            raise unavailable() from None
        except BaseException:
            raise

    @staticmethod
    def _cgroup(pid: int) -> Path:
        text = Path(f"/proc/{pid}/cgroup").read_text()
        entries = [line[3:] for line in text.splitlines() if line.startswith("0::")]
        if len(entries) != 1 or entries[0] == "/":
            raise unavailable()
        path = (CGROUP_ROOT / entries[0].lstrip("/")).resolve()
        if not path.is_relative_to(CGROUP_ROOT) or not path.is_dir():
            raise unavailable()
        return path

    def _measure(self, state: JobState) -> None:
        path = state.cgroup_path
        if path is None or not path.exists():
            return
        try:
            cpu = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
            sample = dict(
                cpu_usage_usec=int(cpu["usage_usec"]),
                memory_peak=int((path / "memory.peak").read_text()),
                memory_max=int((path / "memory.max").read_text()),
                pids_max=int((path / "pids.max").read_text()),
            )
        except OSError as exc:
            # A container that has just exited is being torn down: reads racing the removal
            # of its cgroup fail with ENOENT or ENODEV. The last complete sample stands (a
            # job that is gone cannot use more CPU); any other error is still a failure.
            if exc.errno not in (errno.ENOENT, errno.ENODEV):
                raise
            return
        state.measurements.update(sample)

    async def _watch(self, state: JobState) -> None:
        while True:
            self._measure(state)
            if state.measurements.get("cpu_usage_usec", 0) >= self.cpu_limit_usec:
                # The reader may already be waiting for process exit after EOF.
                # Enforce CPU here rather than relying on another stdout read.
                if state.container_id is None:
                    raise unavailable()
                await self._command("kill", "--signal=KILL", state.container_id)
                raise ParserFailure(ParserCode.input_limit_exceeded)
            await asyncio.sleep(0.1)

    @staticmethod
    def verify_inspection(row: dict[str, Any]) -> None:
        config, host = row.get("Config", {}), row.get("HostConfig", {})
        required = {
            "NetworkMode": "none",
            "PidMode": "",
            "Privileged": False,
            "ReadonlyRootfs": True,
            "Memory": 2 * 1024**3,
            "MemorySwap": 2 * 1024**3,
            "PidsLimit": 32,
            "NanoCpus": 1000000000,
            "IpcMode": "none",
        }
        tmpfs = host.get("Tmpfs", {})
        if (
            config.get("User") != "10001:10001"
            or any(host.get(key) != value for key, value in required.items())
            or host.get("Binds")
            or host.get("VolumesFrom")
            or set(host.get("CapDrop", ())) != {"ALL"}
            or not any(
                option in ("no-new-privileges", "no-new-privileges:true")
                for option in host.get("SecurityOpt", ())
            )
            or any("unconfined" in option for option in host.get("SecurityOpt", ()))
            or set(tmpfs) != {"/tmp"}  # noqa: S108 -- fixed private capped job tmpfs
            or set(tmpfs["/tmp"].split(","))  # noqa: S108 -- inspect the fixed private mount
            != {"rw", "noexec", "nosuid", "nodev", "size=268435456", "mode=1777"}
            or any(
                m.get("Type") != "tmpfs" or m.get("Destination") != "/tmp"  # noqa: S108 -- no other writable mount
                for m in row.get("Mounts", ())
            )
            or any(
                item.startswith(("DM_", "AWS_", "VAULT_", "POSTGRES_", "PGPASSWORD="))
                for item in config.get("Env", ())
            )
        ):
            raise unavailable()

    async def _verify_started(self, state: JobState) -> None:
        if state.container_id is None:
            raise unavailable()
        for _ in range(100):
            row = await self._inspect(state.container_id)
            if row["State"].get("Running"):
                break
            if row["State"].get("Status") in ("exited", "dead"):
                raise unavailable()
            await asyncio.sleep(0.01)
        else:
            raise unavailable()
        self.verify_inspection(row)
        if row.get("Image") != self._verified_image_id:
            raise unavailable()
        pid = row["State"]["Pid"]
        state.cgroup_path = self._cgroup(pid)
        mapping = Path(f"/proc/{pid}/uid_map").read_text().splitlines()
        ranges = [tuple(map(int, line.split())) for line in mapping]
        uid = next(
            (
                host + 10001 - inner
                for inner, host, count in ranges
                if inner <= 10001 < inner + count
            ),
            None,
        )
        if uid in (None, 0, os.getuid(), 10001):
            raise unavailable()
        gid_ranges = [
            tuple(map(int, line.split()))
            for line in Path(f"/proc/{pid}/gid_map").read_text().splitlines()
        ]
        gid = next(
            (
                host + 10001 - inner
                for inner, host, count in gid_ranges
                if inner <= 10001 < inner + count
            ),
            None,
        )
        if gid in (None, 0, os.getgid(), 10001):
            raise unavailable()
        state.measurements["job_host_gid"] = gid
        # Verify actual host mapping; never infer isolation from container UID alone.
        state.measurements["job_host_uid"] = uid
        self._measure(state)
        if (
            state.measurements.get("memory_max") != 2 * 1024**3
            or state.measurements.get("pids_max") != 32
        ):
            raise unavailable()

    def _job_state(self, job_id: UUID) -> JobState:
        if job_id in self.jobs:
            return self.jobs[job_id]
        if len(self.jobs) >= 1024:
            for old_id, old in tuple(self.jobs.items()):
                if old.cleanup_confirmed:
                    self.jobs.pop(old_id)
                    break
            else:
                self.ready = False
                raise unavailable()
        state = JobState()
        self.jobs[job_id] = state
        return state

    async def execute(
        self, header: JobHeader, parts: tuple[UploadPart, ...], *, job_id: UUID
    ) -> AsyncIterator[bytes]:
        if not self.ready or not isinstance(job_id, UUID):
            raise unavailable()
        state = self._job_state(job_id)
        state.started = state.started or time.monotonic()
        tasks = []
        try:
            async with asyncio.timeout(header.limits.wall_seconds):
                async with state.lock:
                    if state.used or state.cancelled:
                        raise unavailable()
                    state.used = True
                    # Shield creation: cancellation must learn the late container ID.
                    creation = asyncio.create_task(self._command(*self.create_arguments(job_id)))
                    try:
                        cid = await asyncio.shield(creation)
                    except asyncio.CancelledError:
                        cid = await creation
                        state.container_id = cid.decode().strip()
                        raise
                    state.container_id = cid.decode().strip()
                    if not re.fullmatch("[0-9a-f]{64}", state.container_id):
                        raise unavailable()
                    state.process = await asyncio.create_subprocess_exec(
                        DOCKER,
                        "start",
                        "--attach",
                        "--interactive",
                        state.container_id,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=_ENV,
                        close_fds=True,
                    )
                proc = state.process
                await self._verify_started(state)

                if proc.stdin is None or proc.stdout is None or proc.stderr is None:
                    raise unavailable()
                stdin, stdout, stderr = proc.stdin, proc.stdout, proc.stderr

                async def upload() -> None:
                    stdin.write(frame(header_metadata(header)))
                    await stdin.drain()
                    for chunk in encode_parts(header, parts):
                        stdin.write(chunk)
                        await stdin.drain()
                    stdin.close()

                async def discard() -> None:
                    # Count only up to the cap. Never retain or log parser stderr.
                    count = 0
                    while raw := await stderr.read(65536):
                        count = min(65536, count + len(raw))
                    state.measurements["stderr_bytes"] = count

                tasks = [
                    asyncio.create_task(upload()),
                    asyncio.create_task(discard()),
                    asyncio.create_task(self._watch(state)),
                ]
                total = 0
                while True:
                    read = asyncio.create_task(stdout.read(65536))
                    while not read.done():
                        done, _ = await asyncio.wait(
                            (read, *tasks), return_when=asyncio.FIRST_COMPLETED
                        )
                        for task in done:
                            if task is not read and task.exception() is not None:
                                read.cancel()
                                await asyncio.gather(read, return_exceptions=True)
                                error = task.exception()
                                if error is not None:
                                    raise error
                        tasks = [t for t in tasks if not t.done()]
                    raw = read.result()
                    if not raw:
                        break
                    total += len(raw)
                    if total > wire_limit(header):
                        raise ParserFailure(ParserCode.input_limit_exceeded)
                    state.measurements["wire_bytes"] = total
                    yield raw
                if await proc.wait():
                    # The CPU watcher records its sample BEFORE it kills the container, and the
                    # kill closes stdout: the reader can see that EOF and the non-zero exit before
                    # the watcher task has raised. A job that used its CPU budget was stopped for
                    # it, not lost.
                    if state.measurements.get("cpu_usage_usec", 0) >= self.cpu_limit_usec:
                        raise ParserFailure(ParserCode.input_limit_exceeded)
                    raise unavailable()
        except (OSError, ValueError, TimeoutError, BrokenPipeError):
            raise unavailable() from None
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            cleanup = asyncio.create_task(self.cancel(job_id))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise

    async def cancel(self, job_id: UUID) -> None:
        state = self._job_state(job_id)
        async with state.lock:
            state.cancelled = True
            if state.cleanup_confirmed:
                return
            try:
                if state.used and state.container_id is None:
                    # A lost create acknowledgement may leave a labelled engine
                    # object. Only restart recovery can establish its cleanup.
                    raise unavailable()
                if state.container_id:
                    row = await self._inspect(state.container_id)
                    if row["State"].get("Running"):
                        if state.cgroup_path is None:
                            state.cgroup_path = self._cgroup(row["State"]["Pid"])
                        self._measure(state)
                        try:
                            await self._command("kill", "--signal=KILL", state.container_id)
                        except ParserFailure:
                            # The job can exit between the inspect and the kill, and the
                            # engine then refuses the kill. Only a job still running is a
                            # failed kill; the populated check below still applies.
                            if (await self._inspect(state.container_id))["State"].get("Running"):
                                raise
                    if row["State"].get("Status") != "created":
                        await self._command("wait", state.container_id)
                    self._measure(state)
                    if state.cgroup_path is not None and _cgroup_populated(state.cgroup_path):
                        raise unavailable()
                    if state.process is not None:
                        if state.process.returncode is None:
                            state.process.kill()
                        await state.process.wait()
                    await self._command("rm", state.container_id)
                state.cleanup_confirmed = True
                state.measurements["cleanup"] = True
                # Recorded where cleanup is confirmed, not in execute()'s finally: a broker deadline
                # cancels the job directly while that generator may still be suspended (held_pipe).
                if state.started is not None:
                    state.measurements["wall_seconds"] = time.monotonic() - state.started
            except BaseException:
                self.ready = False
                raise

    async def close(self) -> None:
        self.ready = False
        for job_id in tuple(self.jobs):
            await self.cancel(job_id)
        if self._controller is not None:
            self._controller.close()
            self._controller = None
