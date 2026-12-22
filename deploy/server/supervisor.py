#!/usr/local/bin/python
"""Run the quick-start server: the key service, the migrations, the API, the worker and Caddy
in one container (ADR-0071), each as its own user with only the settings it needs.

Starts as root, which it needs only to switch users. In order: the key service, then the
migrations, the API, the worker and the edge, each started once the one before it is ready.
When any of them stops, it stops the rest and exits, so Compose restarts the container.

With arguments it runs the operator CLI instead, as the API's user with the API's settings:
``docker compose exec server dossiermd-server bootstrap-owner``.

The key service is the only process given the master key and the key-service seed; it runs as
its own user, so the others cannot read its memory or environment. Standard library only.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Mapping

#: The users the image creates (Dockerfile, target ``server``).
APP_USER = "appuser"
KMS_USER = "kms"
EDGE_USER = "edge"

# compose.quickstart.yml maps "kms" and "api" to this container, as the full setup names them.
# Executable but unreadable for appuser (Dockerfile): the API and the worker started from it are
# not dumpable, so neither can read the other's /proc/<pid>/environ or memory.
SEALED_PYTHON = "/opt/venv/bin/python-sealed"
KMS_URL = "http://127.0.0.1:8002/health"
API_URL = "http://127.0.0.1:8000/readyz"

#: Settings only the key service receives, as in compose.selfhost.yml's kms service.
KMS_ONLY = (
    "DM_MASTER_KEY",
    "DM_KHS_SEED",
    "DM_KMS_WORKER_TOKEN",
    "DM_KMS_RATE_LIMIT_PER_MIN",
    "DM_KMS_API_SPREAD_ALERT",
    "DM_KMS_API_SPREAD_LIMIT",
    "DM_KMS_SPREAD_WINDOW_SECONDS",
    "DM_KMS_CANARY_FAMILIES",
)
KMS_SETTINGS = (
    *KMS_ONLY,
    "DM_KMS_SERVICE_TOKEN",
    "DM_KMS_PROBE_TOKEN",
    "DM_ENVIRONMENT",
    "DM_TNO_MODE",
)
EDGE_SETTINGS = ("DM_APP_ADDRESS", "DM_ADMIN_ADDRESS", "DM_EDGE_GLOBAL_OPTIONS")
#: What every process keeps from the container's environment.
BASE = ("PATH", "LANG", "PYTHONUNBUFFERED", "TZ")


def _pick(env: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    return {name: env[name] for name in names if name in env}


def kms_env(env: Mapping[str, str]) -> dict[str, str]:
    """The key service: its own settings and nothing else from .env."""
    return {**_pick(env, BASE), **_pick(env, KMS_SETTINGS), "HOME": "/home/kms"}


def edge_env(env: Mapping[str, str]) -> dict[str, str]:
    """Caddy: the two site addresses and its options. It never sees a secret."""
    return {
        **_pick(env, BASE),
        **_pick(env, EDGE_SETTINGS),
        "HOME": "/home/edge",
        # No admin endpoint: the API shares this loopback (deploy/edge/Caddyfile).
        "DM_EDGE_ADMIN": "off",
        "XDG_DATA_HOME": "/data",
        "XDG_CONFIG_HOME": "/config",
    }


def app_env(env: Mapping[str, str], role: str) -> dict[str, str]:
    """The API, the worker or the migrations: every setting but the key service's own, and the
    key-service token for that role, as compose.selfhost.yml gives them."""
    scoped = {name: value for name, value in env.items() if name not in KMS_ONLY}
    scoped.update(dict.fromkeys(KMS_ONLY, ""))
    scoped["HOME"] = "/home/appuser"
    if role == "api":
        scoped["DM_DB_ROLE"] = "api"
    elif role == "worker":
        scoped["DM_DB_ROLE"] = "worker"
        scoped["DM_KMS_SERVICE_TOKEN"] = env.get("DM_KMS_WORKER_TOKEN", "")
        scoped["DM_KMS_PROBE_TOKEN"] = ""
        # The worker takes no requests from a proxy.
        scoped["DM_CLIENT_IP_MODE"] = "unverified_proxy"
        scoped["DM_TRUSTED_PROXY_PEERS"] = ""
    elif role == "migrate":
        scoped["DM_KMS_SERVICE_TOKEN"] = ""
        scoped["DM_KMS_PROBE_TOKEN"] = ""
    else:
        raise ValueError(role)
    return scoped


def commands() -> dict[str, list[str]]:
    workers = os.environ.get("DM_API_WORKERS", "2")
    return {
        "kms": [
            "/opt/kms-venv/bin/uvicorn",
            "kms.main:app",
            "--app-dir",
            "/opt/kms",
            "--no-access-log",
            "--no-proxy-headers",
            "--host",
            "127.0.0.1",
            "--port",
            "8002",
            "--workers",
            "1",
        ],
        "migrate": ["python", "-m", "app.cli", "migrate"],
        "api": [
            SEALED_PYTHON,
            "-m",
            "uvicorn",
            "app.main:app",
            "--no-access-log",
            "--no-server-header",
            "--no-proxy-headers",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--workers",
            workers,
        ],
        "worker": [SEALED_PYTHON, "-m", "arq", "app.worker.main.WorkerSettings"],
        "edge": ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
    }


def _start(argv: list[str], user: str, env: dict[str, str], cwd: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 - fixed argv from commands(), no shell
        argv, user=user, group=user, extra_groups=[], env=env, cwd=cwd
    )


def _wait_ready(url: str, child: subprocess.Popen[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise SystemExit(f"{url} stopped while starting")
        try:
            urllib.request.urlopen(url, timeout=3).close()  # noqa: S310 - fixed loopback URLs
            return
        except OSError:
            time.sleep(1)
    raise SystemExit(f"{url} was not ready after {timeout:.0f} s")


def _wait_listening(port: int, child: subprocess.Popen[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise SystemExit(f"port {port} stopped while starting")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=3).close()
            return
        except OSError:
            time.sleep(0.2)
    raise SystemExit(f"nothing listened on port {port} after {timeout:.0f} s")


def cli_command(args: list[str], env: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """An operator command with the API's settings, or with ``exec`` any program with none of
    them: the files an operator command writes are private to the API's user, and root in this
    container may not read them."""
    if args[0] == "exec":
        return args[1:], {**_pick(env, BASE), "HOME": "/home/appuser"}
    return ["/usr/local/bin/python", "-m", "app.cli", *args], app_env(env, "api")


def cli(args: list[str]) -> int:
    """Run one command as the API's user."""
    argv, env = cli_command(args, os.environ)
    return subprocess.run(  # noqa: S603 - the operator's own command, no shell
        argv,
        user=APP_USER,
        group=APP_USER,
        extra_groups=[],
        env=env,
        cwd="/srv",
        check=False,
    ).returncode


def main() -> int:
    env = dict(os.environ)
    argv = commands()
    running: list[subprocess.Popen[bytes]] = []

    def stop(*_: object) -> None:
        for child in reversed(running):
            if child.poll() is None:
                child.terminate()
        for child in reversed(running):
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()

    def on_signal(signum: int, _frame: object) -> None:
        stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        # The edge first: once Caddy holds 80, 443 and 7402, no other user in the container can
        # bind them (the container lets every user bind ports from 80 up).
        edge = _start(argv["edge"], EDGE_USER, edge_env(env), "/")
        running.append(edge)
        _wait_listening(80, edge, 60)
        _wait_listening(443, edge, 60)
        _wait_listening(7402, edge, 60)
        kms = _start(argv["kms"], KMS_USER, kms_env(env), "/opt/kms")
        running.append(kms)
        _wait_ready(KMS_URL, kms, 60)
        if subprocess.run(  # noqa: S603 - fixed argv from commands(), no shell
            argv["migrate"],
            user=APP_USER,
            group=APP_USER,
            extra_groups=[],
            env=app_env(env, "migrate"),
            cwd="/srv",
            check=False,
        ).returncode:
            raise SystemExit("the migrations failed")
        api = _start(argv["api"], APP_USER, app_env(env, "api"), "/srv")
        running.append(api)
        _wait_ready(API_URL, api, 180)
        running.append(_start(argv["worker"], APP_USER, app_env(env, "worker"), "/srv"))
        # The first process to stop takes the rest with it. As PID 1 this also reaps any
        # orphan handed to it, which is not one of ours.
        names = dict(zip((c.pid for c in running), ("edge", "kms", "api", "worker"), strict=True))
        while (pid := os.wait()[0]) not in names:
            pass
        name = names[pid]
        print(f"dossiermd-server: {name} stopped; stopping the rest", file=sys.stderr)
        return 1
    finally:
        stop()


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]) if sys.argv[1:] else main())
