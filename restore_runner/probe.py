"""Runtime-test-only probe; the operator adapter never selects this operation."""

import json
import os
import resource
import socket
from pathlib import Path


def probe(config, send):
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())

    def denied(path):
        try:
            with open(path, "rb") as source:
                source.read(1)
        except OSError:
            return True
        return False

    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=0.1):
            network_denied = False
    except OSError:
        network_denied = True
    try:
        Path("/root-write-probe").write_bytes(b"x")
        read_only = False
    except OSError:
        read_only = True
    parent = config["parent_pid"]
    temporary = os.statvfs("/tmp")  # noqa: S108 -- fixed capped private job tmpfs
    result = {
        "network_denied": network_denied,
        "parent_secrets_unreadable": denied(f"/proc/{parent}/environ")
        and denied(f"/proc/{parent}/mem"),
        "host_mounts_absent": all(
            not Path(path).exists()
            for path in [
                "/host",
                "/srv/.env",
                "/var/run/docker.sock",
                "/run/dossiermd-parser-engine",
            ]
        ),
        "read_only_root": read_only,
        "capabilities_empty": int(status["CapEff"].strip(), 16) == 0,
        "no_new_privileges": status["NoNewPrivs"].strip() == "1",
        "address_space_limit": resource.getrlimit(resource.RLIMIT_AS)[0],
        "temporary_bytes": temporary.f_blocks * temporary.f_frsize,
        "native_threads": os.environ.get("OMP_NUM_THREADS"),
        "pid": os.getpid(),
    }
    send(b"P", json.dumps(result).encode())
    mode = config.get("mode", "park")
    blocked = False
    if mode == "memory":
        try:
            bytearray(2147483648)
        except MemoryError:
            blocked = True
    elif mode == "temporary":
        try:
            with open("/tmp/limit-probe", "wb") as output:  # noqa: S108 -- test private tmpfs
                for _ in range(4097):
                    output.write(b"x" * 65536)
        except OSError:
            blocked = True
    elif mode == "pids":
        try:
            for _ in range(33):
                if os.fork() == 0:
                    import signal

                    signal.pause()
        except OSError:
            blocked = True
    elif mode == "threads":
        import threading

        event = threading.Event()
        try:
            for _ in range(33):
                threading.Thread(target=event.wait, daemon=True).start()
        except RuntimeError:
            blocked = True
    if mode in {"memory", "temporary", "pids", "threads"}:
        send(b"T", json.dumps({"blocked": blocked}).encode())
    # Leave a descendant for cancellation and aggregate CPU accounting.
    if config.get("fork"):
        if os.fork() == 0:
            while True:
                pass
    if mode == "cpu":
        while True:
            pass
    import signal

    signal.pause()
