"""One fresh child process per job, inside the broker's own locked-down container (ADR-0068).

The single-machine alternative to ``ContainerRuntime``: no container engine, no privileged
container. The container this runs in supplies the outer boundary (no outside network, no
capabilities, a read-only root, a non-root user, process and memory caps); each job is a new
``app.services.sandbox_worker`` process with the same resource limits, an empty environment
and a private scratch directory. When a job ends, every process outside the broker's own
session and the running jobs' sessions is killed, so a job cannot leave a process behind for
the next one. That sweep is turned on only in the sidecar, where the container holds nothing
but its init, the broker and the jobs.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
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


def unavailable() -> ParserFailure:
    return ParserFailure(ParserCode.parser_unavailable)


# What a job sees. Nothing from the broker's environment, the runner token included.
_ENV = {
    "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "HOME": "/nonexistent",
    "OMP_NUM_THREADS": "1",
    "ORT_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def _session_of(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # pid (comm) state ppid pgrp session ...; comm can hold spaces and parentheses.
    fields = stat.rsplit(")", 1)[1].split()
    return int(fields[3])


@dataclass
class ProcessJob:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    process: asyncio.subprocess.Process | None = None
    scratch: Path | None = None
    cancelled: bool = False
    used: bool = False
    cleanup_confirmed: bool = False
    started: float | None = None
    measurements: dict[str, object] = field(default_factory=dict)


class ProcessRuntime:
    def __init__(
        self,
        *,
        worker_root: str = "/srv",
        scratch_root: str = "/tmp/parser-jobs",  # noqa: S108 -- the container's private tmpfs
        sweep: bool = False,
    ):
        self.worker_root = worker_root
        self.scratch_root = Path(scratch_root)
        self.python = sys.executable
        self.jobs: dict[UUID, ProcessJob] = {}
        self.ready = False
        self._session = os.getsid(0)
        self.sweeps = sweep

    async def recover(self) -> None:
        self.ready = False
        # The broker never runs a parser as root.
        if os.geteuid() == 0 or os.getegid() == 0:
            raise unavailable()
        shutil.rmtree(self.scratch_root, ignore_errors=True)
        self.scratch_root.mkdir(mode=0o700, parents=True)
        self._sweep()
        self.ready = True

    @staticmethod
    def _candidates() -> list[int]:
        return [int(entry.name) for entry in Path("/proc").iterdir() if entry.name.isdigit()]

    def _sweep(self) -> None:
        """Kill every process outside the broker's session and the running jobs' sessions."""
        if not self.sweeps:
            return
        keep = {self._session}
        for job in self.jobs.values():
            if job.process is not None and job.process.returncode is None:
                keep.add(job.process.pid)
        for pid in self._candidates():
            session = _session_of(pid)
            if session is None or session in keep or pid == os.getpid():
                continue
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _job(self, job_id: UUID) -> ProcessJob:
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
        job = ProcessJob()
        self.jobs[job_id] = job
        return job

    async def execute(
        self, header: JobHeader, parts: tuple[UploadPart, ...], *, job_id: UUID
    ) -> AsyncIterator[bytes]:
        if not self.ready or not isinstance(job_id, UUID):
            raise unavailable()
        job = self._job(job_id)
        job.started = job.started or time.monotonic()
        tasks: list[asyncio.Task[None]] = []
        try:
            async with asyncio.timeout(header.limits.wall_seconds):
                async with job.lock:
                    if job.used or job.cancelled:
                        raise unavailable()
                    job.used = True
                    job.scratch = self.scratch_root / str(job_id)
                    job.scratch.mkdir(mode=0o700)
                    # start_new_session: the job and everything it starts share one session,
                    # which cancel() kills as a group and _sweep() recognises.
                    job.process = await asyncio.create_subprocess_exec(
                        self.python,
                        "-m",
                        "app.services.sandbox_worker",
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env={**_ENV, "TMPDIR": str(job.scratch)},
                        cwd=self.worker_root,
                        close_fds=True,
                        start_new_session=True,
                    )
                proc = job.process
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
                    job.measurements["stderr_bytes"] = count

                tasks = [asyncio.create_task(upload()), asyncio.create_task(discard())]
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
                    job.measurements["wire_bytes"] = total
                    yield raw
                code = await proc.wait()
                if code:
                    # RLIMIT_CPU stops a job that used its CPU budget with SIGXCPU, then SIGKILL.
                    if code in (-signal.SIGXCPU, -signal.SIGKILL) and not job.cancelled:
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
        job = self._job(job_id)
        async with job.lock:
            job.cancelled = True
            if job.cleanup_confirmed:
                return
            try:
                proc = job.process
                if proc is not None:
                    if proc.returncode is None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    await proc.wait()
                if job.scratch is not None:
                    shutil.rmtree(job.scratch, ignore_errors=True)
                    if job.scratch.exists():
                        raise unavailable()
                self._sweep()
                job.cleanup_confirmed = True
                job.measurements["cleanup"] = True
                if job.started is not None:
                    job.measurements["wall_seconds"] = time.monotonic() - job.started
            except BaseException:
                self.ready = False
                raise

    async def close(self) -> None:
        self.ready = False
        for job_id in tuple(self.jobs):
            await self.cancel(job_id)
