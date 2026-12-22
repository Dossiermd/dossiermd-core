"""The parser broker's single-machine runtime (ADR-0068): one fresh child process per job.

These run the real ``app.services.sandbox_worker`` as a child of the test process, so they need
no container engine. The container the sidecar runs in is checked in
tests/test_selfhost_compose.py.
"""

from __future__ import annotations

import asyncio
import io
import os
import signal
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from PIL import Image

from parser_runner.contract import (
    STRIP_MAX_PIXELS,
    FrameReader,
    JobHeader,
    ParserCode,
    ParserFailure,
    UploadPart,
    read_result,
)
from parser_runner.file_previews import StrippedImage, strip_header
from parser_runner.process_runtime import ProcessRuntime

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")


@pytest.fixture(autouse=True)
def _not_root(monkeypatch):
    # The sidecar runs as uid 10001; a test container may run as root.
    monkeypatch.setattr(os, "geteuid", lambda: 10001)
    monkeypatch.setattr(os, "getegid", lambda: 10001)


async def _runtime(tmp_path: Path) -> ProcessRuntime:
    runtime = ProcessRuntime(worker_root=str(ROOT), scratch_root=str(tmp_path / "jobs"))
    await runtime.recover()
    return runtime


async def _extract(runtime: ProcessRuntime, data: bytes, job_id: UUID | None = None):
    header = JobHeader(family_id=UUID(int=1))
    parts = (UploadPart(data, "text/plain", "source.txt"),)
    stream = runtime.execute(header, parts, job_id=job_id or uuid4())
    return await read_result(FrameReader(stream), header)


async def test_a_job_parses_in_a_child_and_leaves_nothing_behind(tmp_path):
    runtime = await _runtime(tmp_path)
    result = await _extract(runtime, b"Exact synthetic clinical report")
    assert result.text == "Exact synthetic clinical report"
    job = next(iter(runtime.jobs.values()))
    assert job.cleanup_confirmed and job.process.returncode == 0
    assert list((tmp_path / "jobs").iterdir()) == []
    await runtime.close()


async def test_the_largest_photo_fits_the_job_limits(tmp_path):
    """A photo at the pixel ceiling, rotated, is cleaned inside the child's 2 GiB of memory."""
    width = 8192
    height = STRIP_MAX_PIXELS // width
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(buffer, format="JPEG", exif=exif)
    header = strip_header(UUID(int=1), "jpeg")
    parts = (UploadPart(buffer.getvalue(), "application/octet-stream", "image.bin"),)
    runtime = await _runtime(tmp_path)
    stream = runtime.execute(header, parts, job_id=uuid4())
    (result,) = await read_result(FrameReader(stream), header)
    assert isinstance(result, StrippedImage)
    assert (result.width, result.height) == (height, width)
    await runtime.close()


async def test_the_child_sees_none_of_the_broker_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DM_PARSER_RUNNER_TOKEN", "x" * 40)
    runtime = await _runtime(tmp_path)
    seen = {}
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        seen.update(kwargs)
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    await _extract(runtime, b"report")
    assert not any(key.startswith("DM_") for key in seen["env"])
    assert seen["start_new_session"] and seen["close_fds"]
    assert seen["env"]["TMPDIR"].startswith(str(tmp_path / "jobs"))
    await runtime.close()


async def test_a_job_that_is_used_twice_is_refused(tmp_path):
    runtime = await _runtime(tmp_path)
    job_id = uuid4()
    await _extract(runtime, b"one", job_id)
    with pytest.raises(ParserFailure) as refused:
        await _extract(runtime, b"two", job_id)
    assert refused.value.code == ParserCode.parser_unavailable
    await runtime.close()


async def test_a_stray_process_does_not_outlive_its_job(tmp_path):
    # A process that left its job's session (as a parser exploit would, with setsid) is
    # killed when the job's cleanup sweeps the container.
    runtime = await _runtime(tmp_path)
    stray = subprocess.Popen(["sleep", "60"], start_new_session=True)  # noqa: S607 -- test fixture
    bystander = subprocess.Popen(["sleep", "60"])  # noqa: S607 -- in the broker's own session
    # Look only at these two, as if they were the container.
    runtime.sweeps = True
    runtime._candidates = lambda: [stray.pid, bystander.pid, os.getpid()]
    try:
        await _extract(runtime, b"report")
        assert stray.wait(timeout=5) == -signal.SIGKILL
        assert bystander.poll() is None
    finally:
        for process in (stray, bystander):
            if process.poll() is None:
                process.kill()
    await runtime.close()


def _live_in_group(pgid: int) -> list[int]:
    """Processes of the group that still run; a killed orphan may linger as a zombie."""
    live = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(fields[2]) == pgid and fields[0] != "Z":
                live.append(int(entry.name))
    return live


async def test_cancel_kills_the_whole_job_session(tmp_path, monkeypatch):
    runtime = await _runtime(tmp_path)
    job_id = uuid4()
    real = asyncio.create_subprocess_exec

    async def hang(*args, **kwargs):
        # A parser that never answers, and leaves a child of its own.
        return await real("sh", "-c", "sleep 60 & sleep 60", **{**kwargs, "cwd": None})

    monkeypatch.setattr(asyncio, "create_subprocess_exec", hang)
    header = JobHeader(family_id=UUID(int=1))
    stream = runtime.execute(header, (UploadPart(b"x", "text/plain", "a.txt"),), job_id=job_id)
    reader = asyncio.create_task(anext(stream))
    while runtime.jobs.get(job_id) is None or runtime.jobs[job_id].process is None:
        await asyncio.sleep(0.01)
    pid = runtime.jobs[job_id].process.pid
    await runtime.cancel(job_id)
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)
    await stream.aclose()
    assert _live_in_group(pid) == []
    assert runtime.jobs[job_id].cleanup_confirmed
    await runtime.close()


async def test_the_runtime_refuses_to_run_as_root(tmp_path, monkeypatch):
    runtime = ProcessRuntime(worker_root=str(ROOT), scratch_root=str(tmp_path / "jobs"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert not runtime.sweeps
    with pytest.raises(ParserFailure):
        await runtime.recover()
    assert not runtime.ready


def test_the_broker_picks_the_runtime_from_the_environment(monkeypatch):
    from parser_runner.main import create_app

    monkeypatch.setenv("DM_PARSER_RUNTIME", "process")
    app = create_app(token="t" * 40)
    assert isinstance(app.state.runtime, ProcessRuntime)
    assert app.state.runtime.sweeps
