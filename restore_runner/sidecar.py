"""The Compose restore runner (ADR-0072): serve one connection to a fresh worker, then end.

Runs as the container's first process, in a container with no network, no capabilities, a
read-only root, a non-root user and memory, CPU and process caps. It listens on a Unix socket
in a small tmpfs volume that only it and the operator's one-shot restore job mount, accepts
exactly ONE connection, and starts the fixed inventory worker (restore_runner/worker.py) with
that connection as its stdin and stdout and an empty environment. It never reads the socket
itself.

It returns as soon as the worker exits, the operator closes its end, or the wall-time budget
runs out. Because it is the container's first process, its exit makes the kernel kill every
other process in the container, so a worker that a hostile backup took over cannot outlive its
job, keep a listener for the next restore, or block one.
"""

import ctypes
import os
import select
import socket
import subprocess
import sys
import time
from pathlib import Path

SOCKET = "/run/dossiermd-restore-runner/runner.sock"
# RestoreProfile.wall_seconds in app/backup/runner.py, plus room for the operator's cleanup.
WALL_SECONDS = 1810
# The directory that holds the restore_runner package: /runner in the image.
_ROOT = str(Path(__file__).resolve().parents[1])
_BOOT = (
    f"import sys; sys.path.insert(0, {_ROOT!r}); "
    "from restore_runner.worker import main; raise SystemExit(main())"
)


def _peer_closed(connection: socket.socket) -> bool:
    poller = select.poll()
    poller.register(connection, select.POLLRDHUP)
    return any(
        events & (select.POLLRDHUP | select.POLLHUP | select.POLLERR)
        for _, events in poller.poll(0)
    )


def main(socket_path: str = SOCKET, wall_seconds: float = WALL_SECONDS) -> int:
    # Linux PR_SET_DUMPABLE 0: the worker runs as the same user, and must not be able to
    # attach to this process and keep it, and so the container, alive.
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:
        return 1
    path = Path(socket_path)
    # A socket left by an earlier run that was killed: nobody is listening on it.
    path.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    # Owner only: the operator container runs as the same non-root user.
    previous = os.umask(0o177)
    try:
        server.bind(socket_path)
    finally:
        os.umask(previous)
    server.listen(1)
    connection, _ = server.accept()
    server.close()
    path.unlink(missing_ok=True)
    worker = subprocess.Popen(  # noqa: S603 - fixed argv, no shell, empty environment
        [sys.executable, "-I", "-c", _BOOT],
        stdin=connection.fileno(),
        stdout=connection.fileno(),
        stderr=subprocess.DEVNULL,
        env={},
        close_fds=True,
    )
    deadline = time.monotonic() + wall_seconds
    try:
        while time.monotonic() < deadline:
            code = worker.poll()
            if code is not None:
                return code
            if _peer_closed(connection):
                return 1
            time.sleep(0.2)
        return 1
    finally:
        connection.close()
        if worker.poll() is None:
            worker.kill()


if __name__ == "__main__":
    raise SystemExit(main())
