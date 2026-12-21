"""The Compose restore runner (ADR-0072): one connection on a socket, then the fixed worker.

These start the real sidecar entrypoint as a process and drive it with the real operator side,
so the frames, the socket handover and the exec into the worker are the ones Compose runs.
"""

import asyncio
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


def _start_sidecar(socket_path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 - fixed argv
        [
            sys.executable,
            "-c",
            "import sys; from restore_runner.sidecar import main; main(sys.argv[1])",
            str(socket_path),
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
    assert 'os.execve(sys.executable, [sys.executable, "-I", "-c", _BOOT], {})' in text
