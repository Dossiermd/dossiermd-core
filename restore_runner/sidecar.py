"""The Compose restore runner (ADR-0072): serve one connection, then become the worker.

Runs in a container with no network, no capabilities, a read-only root, a non-root user and
memory and process caps. It listens on a Unix socket in a volume that only it and the
operator's one-shot restore container mount, accepts exactly ONE connection, and replaces
itself with the fixed inventory worker (restore_runner/worker.py), whose stdin and stdout are
that connection. It never reads the socket itself, and the worker starts with an empty
environment. When the job ends the process, and so the container, exits.
"""

import os
import socket
import sys
from pathlib import Path

SOCKET = "/run/dossiermd-restore-runner/runner.sock"
# The directory that holds the restore_runner package: /runner in the image.
_ROOT = str(Path(__file__).resolve().parents[1])
_BOOT = (
    f"import sys; sys.path.insert(0, {_ROOT!r}); "
    "from restore_runner.worker import main; raise SystemExit(main())"
)


def main(socket_path: str = SOCKET) -> None:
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
    os.dup2(connection.fileno(), 0)
    os.dup2(connection.fileno(), 1)
    connection.close()
    os.execve(sys.executable, [sys.executable, "-I", "-c", _BOOT], {})  # noqa: S606 - fixed argv


if __name__ == "__main__":
    main()
