"""Transport/spool refusals happen before any recovery material is prepared."""

import io
import os
import struct
from dataclasses import replace

import pytest

from app.backup.limits import BackupValidationError
from app.backup.runner import (
    OperatorRestoreRunner,
    RestoreProfile,
    RestoreSpool,
    prepare_backup_restore,
)
from restore_runner.protocol import frame, read_frame, write_frame


@pytest.mark.parametrize("length", [1048575, 1048576, 1048577])
def test_frame_bound_checked_before_payload_allocation(length):
    stream = io.BytesIO(struct.pack("!I", length) + b"M" + b"x" * (length - 1))
    if length <= 1048576:
        kind, data = read_frame(stream)
        assert kind == b"M" and len(data) == length - 1
    else:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            read_frame(stream)
        assert stream.tell() == 4


def test_spool_reserves_real_blocks_and_never_writes_past_reservation(tmp_path):
    with RestoreSpool.reserve(8192, directory=tmp_path / "operator") as spool:
        assert os.stat(spool.path).st_mode & 0o777 == 0o600
        assert os.stat(spool.path.parent).st_mode & 0o777 == 0o700
        assert os.stat(spool.path).st_blocks * 512 >= 8192
        spool.write(b"x" * 8192)
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            spool.write(b"x")
        path = spool.path
    assert not path.exists()


def test_spool_unsupported_reservation_fails_before_launch(tmp_path, monkeypatch):
    def unavailable(*args):
        raise OSError("synthetic allocation failure")

    monkeypatch.setattr(os, "posix_fallocate", unavailable)
    with pytest.raises(BackupValidationError):
        RestoreSpool.reserve(8192, directory=tmp_path)
    assert not list(tmp_path.glob("restore-*"))


@pytest.mark.parametrize(
    "image",
    ["python:latest", "python:sha256:abc", "sha256:" + "a" * 63, "x@sha256:" + "G" * 64, ""],
)
def test_runner_refuses_mutable_or_invalid_image(image):
    with pytest.raises(BackupValidationError):
        OperatorRestoreRunner(image=image)


def test_restore_create_arguments_use_only_ulimit_types_docker_accepts():
    """`docker create --ulimit=as=...` fails ("invalid ulimit type: as"), which made every
    real restore launch report runner_unavailable. The address-space bound lives in the worker."""
    import re
    import uuid
    from pathlib import Path

    from app.backup.runner import _RestoreRuntime

    docker_types = {
        "core", "cpu", "data", "fsize", "locks", "memlock", "msgqueue", "nice", "nofile",
        "nproc", "rss", "rtprio", "rttime", "sigpending", "stack",
    }  # fmt: skip
    arguments = _RestoreRuntime("sha256:" + "a" * 64, "/nonexistent/lock").create_arguments(
        uuid.UUID(int=1)
    )
    ulimits = [a for a in arguments if a.startswith("--ulimit=")]
    assert "--ulimit=cpu=300" in ulimits
    assert {a.removeprefix("--ulimit=").split("=")[0] for a in ulimits} <= docker_types
    assert arguments[-1] == "sha256:" + "a" * 64
    worker = (Path(__file__).resolve().parents[1] / "restore_runner" / "worker.py").read_text()
    assert re.search(r"setrlimit\(resource\.RLIMIT_AS, \(2147483648, 2147483648\)\)", worker)


def test_restore_profile_does_not_inherit_document_limits():
    profile = RestoreProfile()
    assert (
        profile.wall_seconds,
        profile.cpu_seconds,
        profile.memory_bytes,
        profile.temporary_bytes,
        profile.spool_bytes,
        profile.pids,
        profile.native_threads,
    ) == (600, 300, 2147483648, 268435456, 10737418240, 32, 1)


class FramesRunner:
    """Deliberately hostile peer; production parent state machine remains real."""

    profile = replace(RestoreProfile(), spool_bytes=8192)

    def __init__(self, raw, directory):
        self.raw, self.directory = raw, directory
        self.closed = False

    async def run(self, source, sink):
        from app.backup.runner import receive_inventory

        async def receive():
            return read_frame(self.raw)

        async def send(kind, payload):
            pass

        return await receive_inventory(source, sink, receive, send, descriptor={})

    async def close(self):
        self.closed = True


@pytest.mark.parametrize(
    "frames",
    [
        [(b"Q", b"")],
        [(b"D", b"premature")],
        [(b"F", b"{}")],
        [(b"B", b'{"name":"../secret","size":1}')],
        [(b"X", b"invalid_backup")],
    ],
)
async def test_hostile_child_cleanup_before_parent_validation(tmp_path, frames):
    raw = io.BytesIO()
    for kind, payload in frames:
        write_frame(raw, kind, payload)
    raw.seek(0)
    runner = FramesRunner(raw, tmp_path)
    with pytest.raises(BackupValidationError):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert runner.closed
    assert not list(tmp_path.glob("restore-*"))


def test_workflow_stages_immutable_operator_image_before_strict_gate():
    from pathlib import Path

    text = Path(".github/workflows/backend-pg-security.yml").read_text()
    assert text.index("restore_runner/Dockerfile") < text.index(
        "Required security foundation tests"
    )
    assert "--iidfile" in text and "DM_TEST_RESTORE_RUNNER_IMAGE=" in text


def test_workflow_builds_every_image_before_the_bridgeless_engine_starts():
    # `dockerd --bridge=none` deletes the host's docker0 (moby daemon_unix.go
    # removeDefaultBridgeInterface), which the runner daemon's `docker build` needs: a build after
    # the engine starts fails "adding interface veth... to bridge docker0 failed: Device does not
    # exist". The engine only loads tarballs saved beforehand.
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load(Path(".github/workflows/backend-pg-security.yml").read_text())
    job = next(j for j in workflow["jobs"].values() if "steps" in j)
    steps = job["steps"]
    runs = [step.get("run", "") for step in steps]
    engine = next(
        i for i, run in enumerate(runs) if "sudo dockerd" in run and "--bridge=none" in run
    )
    builds = [i for i, run in enumerate(runs) if "docker build" in run]
    assert len(builds) == 2 and max(builds) < engine
    loads = [i for i, run in enumerate(runs) if "docker.sock load" in run]
    assert loads and min(loads) > engine
    assert not any("docker build" in run for run in runs[engine:])


async def test_cancellation_closes_spool_and_reraises(tmp_path):
    import asyncio

    entered = asyncio.Event()

    class Parked(FramesRunner):
        async def run(self, source, sink):
            entered.set()
            await asyncio.Event().wait()

    runner = Parked(io.BytesIO(), tmp_path)
    operation = asyncio.create_task(prepare_backup_restore(io.BytesIO(b"{}"), runner=runner))
    await entered.wait()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert runner.closed and not list(tmp_path.glob("restore-*"))


async def test_source_range_is_checked_before_read(tmp_path):
    from app.backup.runner import receive_inventory

    class NoRead(io.BytesIO):
        def read(self, size=-1):
            raise AssertionError("unvalidated range was read")

    async def receive():
        return b"R", struct.pack("!QQ", 1, 1048576)

    async def send(*args):
        raise AssertionError("unvalidated range was served")

    with RestoreSpool.reserve(8192, directory=tmp_path / "operator") as sink:
        with pytest.raises(BackupValidationError):
            await receive_inventory(NoRead(b"{}"), sink, receive, send, descriptor={})


async def test_run_lock_precedes_spool_reservation(tmp_path, monkeypatch):
    class Busy(FramesRunner):
        async def acquire(self):
            raise BackupValidationError("runner_busy")

        async def run(self, *args):
            raise AssertionError("busy runner launched")

    def reserve(*args, **kwargs):
        raise AssertionError("busy restore reserved disk")

    monkeypatch.setattr(RestoreSpool, "reserve", reserve)
    runner = Busy(io.BytesIO(), tmp_path)
    with pytest.raises(BackupValidationError, match="runner_busy"):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert runner.closed


async def test_missing_runtime_never_falls_back_to_in_process_parser(tmp_path):
    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    with pytest.raises(BackupValidationError, match="runner_unavailable"):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert not list((tmp_path / "operator").glob("restore-*"))


async def test_engine_create_timeout_cannot_escape_typed_failure(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    runner.runtime.ready = True
    monkeypatch.setattr(runner.runtime, "_command", AsyncMock(side_effect=TimeoutError()))
    with RestoreSpool.reserve(8192, directory=tmp_path / "operator") as spool:
        with pytest.raises(BackupValidationError, match="runner_unavailable"):
            await runner.run(io.BytesIO(b"{}"), spool)


async def test_cleanup_failure_releases_controller_and_is_typed(tmp_path, monkeypatch):
    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    controller = (tmp_path / "controller").open("w")
    runner.runtime._controller = controller
    runner.runtime._job_state(runner.job_id).used = True
    try:
        with pytest.raises(BackupValidationError, match="runner_unavailable"):
            await runner.close()
        assert controller.closed
    finally:
        controller.close()


async def test_wall_timeout_cleans_reserved_spool(tmp_path):
    import asyncio

    class Timed(FramesRunner):
        profile = replace(RestoreProfile(), spool_bytes=8192, wall_seconds=0.01)

        async def run(self, source, sink):
            await asyncio.Event().wait()

    runner = Timed(io.BytesIO(), tmp_path)
    with pytest.raises(TimeoutError):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert runner.closed and not list(tmp_path.glob("restore-*"))


async def test_spool_overflow_during_child_manifest_cleans_reservation(tmp_path):
    raw = io.BytesIO()
    write_frame(raw, b"M", b"x" * 8193)
    raw.seek(0)
    runner = FramesRunner(raw, tmp_path)
    with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert runner.closed and not list(tmp_path.glob("restore-*"))


async def test_cancellation_is_preserved_when_engine_cleanup_also_fails(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from parser_runner.contract import ParserCode, ParserFailure

    entered = asyncio.Event()

    class Output:
        async def readexactly(self, size):
            entered.set()
            await asyncio.Event().wait()

    class Input:
        def write(self, raw):
            pass

        async def drain(self):
            pass

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    runner.runtime.ready = True
    monkeypatch.setattr(runner.runtime, "_command", AsyncMock(return_value=b"a" * 64))
    monkeypatch.setattr(runner.runtime, "_verify_started", AsyncMock())
    monkeypatch.setattr(
        runner.runtime,
        "cancel",
        AsyncMock(side_effect=ParserFailure(ParserCode.parser_unavailable)),
    )
    monkeypatch.setattr(
        asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=SimpleNamespace(stdin=Input(), stdout=Output())),
    )
    with RestoreSpool.reserve(8192, directory=tmp_path / "operator") as spool:
        task = asyncio.create_task(runner.run(io.BytesIO(b"{}"), spool))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_a_refusal_survives_a_cleanup_that_times_out(tmp_path, monkeypatch, caplog):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    output = asyncio.StreamReader()
    output.feed_data(frame(b"X", b"input_limit_exceeded"))

    class Input:
        def write(self, raw):
            pass

        async def drain(self):
            pass

    async def stalled(*args):
        await asyncio.Event().wait()

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    runner.profile = replace(RestoreProfile(), spool_bytes=8192)

    async def recover():
        runner.runtime.ready = True

    monkeypatch.setattr(runner.runtime, "recover", recover)
    monkeypatch.setattr(runner.runtime, "_command", AsyncMock(return_value=b"a" * 64))
    monkeypatch.setattr(runner.runtime, "_verify_started", AsyncMock())
    monkeypatch.setattr(runner.runtime, "_watch", stalled)
    monkeypatch.setattr(runner.runtime, "_inspect", stalled)
    monkeypatch.setattr(
        asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=SimpleNamespace(stdin=Input(), stdout=output)),
    )
    # Through both cleanups: the one after the run and the one that closes the runner.
    with pytest.raises(BackupValidationError) as refusal:
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert refusal.value.code == "input_limit_exceeded"
    assert f"dm-restore-{runner.job_id} (id {'a' * 64}) may remain" in caplog.text
    assert not list((tmp_path / "operator").glob("restore-*"))


async def test_runtime_rejects_gid_mapping_to_operator_group(tmp_path, monkeypatch):
    from pathlib import Path
    from unittest.mock import AsyncMock

    from parser_runner.contract import ParserFailure

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    runtime = runner.runtime
    runtime._verified_image_id = "sha256:" + "a" * 64
    monkeypatch.setattr(
        runtime,
        "_inspect",
        AsyncMock(
            return_value={
                "State": {"Running": True, "Pid": 123},
                "Image": runtime._verified_image_id,
            }
        ),
    )
    monkeypatch.setattr(runtime, "verify_inspection", lambda row: None)
    monkeypatch.setattr(runtime, "_cgroup", lambda pid: tmp_path)
    monkeypatch.setattr(
        runtime,
        "_measure",
        lambda state: state.measurements.update(memory_max=2147483648, pids_max=32),
    )
    original_read = Path.read_text

    def read(path, *args, **kwargs):
        if str(path) == "/proc/123/uid_map":
            return "0 231072 65536\n"
        if str(path) == "/proc/123/gid_map":
            return f"10001 {os.getgid()} 1\n"
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    state = runtime._job_state(runner.job_id)
    state.container_id = "a" * 64
    with pytest.raises(ParserFailure):
        await runtime._verify_started(state)


@pytest.mark.parametrize(
    "tables", [None, {"documents": [0]}, {"documents": [{"content_path": []}]}]
)
async def test_malformed_child_manifest_is_typed_before_parent_field_access(tmp_path, tables):
    import json

    raw = io.BytesIO()
    write_frame(raw, b"M", json.dumps({"format": "dossiermd.backup.v2", "tables": tables}).encode())
    write_frame(raw, b"F", b"{}")
    raw.seek(0)
    runner = FramesRunner(raw, tmp_path)
    with pytest.raises(BackupValidationError):
        await prepare_backup_restore(io.BytesIO(b"{}"), runner=runner)
    assert runner.closed and not list(tmp_path.glob("restore-*"))


async def test_completed_child_cleanup_does_not_expire_during_atomic_apply(tmp_path):
    import time

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    state = runner.runtime._job_state(runner.job_id)
    state.cleanup_confirmed = True
    runner._cleanup_deadline = time.monotonic() - 1
    controller = (tmp_path / "controller").open("w")
    runner.runtime._controller = controller
    try:
        await runner.close()
        assert controller.closed
    finally:
        controller.close()


async def test_startup_can_remove_never_started_container_after_lost_create_ack(
    tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock

    runner = OperatorRestoreRunner(image="sha256:" + "a" * 64, directory=tmp_path / "operator")
    state = runner.runtime._job_state(runner.job_id)
    state.used, state.container_id = True, "a" * 64
    monkeypatch.setattr(
        runner.runtime,
        "_inspect",
        AsyncMock(return_value={"State": {"Running": False, "Status": "created"}}),
    )
    commands = []

    async def command(*args):
        commands.append(args)
        if args[0] == "wait":
            raise AssertionError("never-started container cannot terminate")
        return b""

    monkeypatch.setattr(runner.runtime, "_command", command)
    await runner.runtime.cancel(runner.job_id)
    assert commands == [("rm", "a" * 64)]
    assert state.cleanup_confirmed
