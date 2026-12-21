"""The Compose restore runner (ADR-0072): one connection on a socket, then the fixed worker.

These start the real sidecar entrypoint as a process and drive it with the real operator side,
so the frames, the socket handover and the exec into the worker are the ones Compose runs.
"""

import asyncio
import socket
import stat
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from app.backup.limits import BackupValidationError
from app.backup.runner import RestoreProfile, SocketRestoreRunner, prepare_backup_restore
from tests.restore_runtime_cases import large_flat_json, large_zip

ROOT = Path(__file__).resolve().parents[1]


class SmallSpoolRunner(SocketRestoreRunner):
    profile = replace(RestoreProfile(), spool_bytes=64 * 1024 * 1024)
    connect_seconds = 10


def _start_sidecar(socket_path: Path, wall_seconds: float = 60) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 - fixed argv
        [
            sys.executable,
            "-c",
            "import sys; from restore_runner.sidecar import main; "
            "raise SystemExit(main(sys.argv[1], float(sys.argv[2])))",
            str(socket_path),
            str(wall_seconds),
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


async def _socket_appears(path: Path) -> None:
    async with asyncio.timeout(10):
        while not path.exists():
            await asyncio.sleep(0.05)


@pytest.fixture
def sidecar(tmp_path):
    path = tmp_path / "socket" / "runner.sock"
    path.parent.mkdir(mode=0o700)
    process = _start_sidecar(path)
    yield path, process
    process.kill()
    process.wait()


async def test_a_backup_is_checked_through_the_sidecar(sidecar, tmp_path):
    path, process = sidecar
    await _socket_appears(path)
    # Owner only: the operator container runs as the same non-root user.
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    runner = SmallSpoolRunner(path=str(path), directory=tmp_path / "spool")
    with large_zip((4096,)) as source:
        async with await prepare_backup_restore(source, runner=runner) as prepared:
            assert str(prepared.backup.family_id) == "00000000-0000-0000-0000-0000000dbba0"
            assert len(prepared.blobs) == 1
    # One connection only: the sidecar took it, removed its socket and has exited.
    assert process.wait(timeout=10) == 0
    assert not path.exists()


async def test_a_hostile_backup_is_refused_by_the_sidecar(sidecar, tmp_path):
    path, process = sidecar
    runner = SmallSpoolRunner(path=str(path), directory=tmp_path / "spool")
    with large_flat_json() as source:
        with pytest.raises(BackupValidationError) as refused:
            await prepare_backup_restore(source, runner=runner)
    assert refused.value.code in {"invalid_backup", "input_limit_exceeded"}
    assert process.wait(timeout=10) == 1
    assert not list((tmp_path / "spool").glob("restore-*"))


async def test_no_runner_listening_is_unavailable_not_unchecked(tmp_path):
    runner = SmallSpoolRunner(path=str(tmp_path / "absent.sock"), directory=tmp_path / "spool")
    runner.connect_seconds = 0
    with large_zip((16,)) as source:
        with pytest.raises(BackupValidationError, match="^runner_unavailable$"):
            await prepare_backup_restore(source, runner=runner)


async def test_the_socket_runtime_is_chosen_by_its_setting(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_RESTORE_RUNNER_SOCKET", str(tmp_path / "absent.sock"))
    monkeypatch.setattr(SocketRestoreRunner, "connect_seconds", 0)
    monkeypatch.setenv("DM_RESTORE_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setattr(
        "app.backup.runner.OperatorRestoreRunner",
        lambda **_: pytest.fail("the container runtime was chosen"),
    )
    with large_zip((16,)) as source:
        with pytest.raises(BackupValidationError, match="^runner_unavailable$"):
            await prepare_backup_restore(source, runner=SmallSpoolRunner())


def test_the_worker_starts_with_an_empty_environment():
    text = (ROOT / "restore_runner/sidecar.py").read_text(encoding="utf-8")
    assert "env={}," in text and "close_fds=True" in text


def _worker_pids(sidecar: subprocess.Popen[bytes]) -> set[int]:
    children = Path(f"/proc/{sidecar.pid}/task/{sidecar.pid}/children")
    return {int(pid) for pid in children.read_text().split()} if children.exists() else set()


async def test_the_job_ends_when_the_operator_hangs_up(tmp_path):
    """A worker that never finishes (as a taken-over one might) dies with the operator's end."""
    path = tmp_path / "runner.sock"
    process = _start_sidecar(path)
    try:
        await _socket_appears(path)
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.connect(str(path))
        async with asyncio.timeout(10):
            while not _worker_pids(process):
                await asyncio.sleep(0.05)
        workers = _worker_pids(process)
        connection.close()
        assert process.wait(timeout=10) != 0
        for pid in workers:
            assert (
                not Path(f"/proc/{pid}").exists()
                or "Z" in Path(f"/proc/{pid}/stat").read_text().split(")")[1].split()[0]
            )
    finally:
        process.kill()
        process.wait()


async def test_the_job_ends_at_its_time_budget(tmp_path):
    path = tmp_path / "runner.sock"
    process = _start_sidecar(path, wall_seconds=1)
    try:
        await _socket_appears(path)
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.connect(str(path))
        try:
            assert process.wait(timeout=10) == 1
        finally:
            connection.close()
    finally:
        process.kill()
        process.wait()
