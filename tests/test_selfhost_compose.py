"""The production Compose file, compose.selfhost.yml, keeps a server install locked down.

Only the edge publishes ports; the API publishes none; the parser sidecar has no way out and
runs unprivileged; the master key stays in the kms container; every image can be swapped for
a published one; and production values in this file win over whatever .env says.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "compose.selfhost.yml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(TEXT)
SERVICES = COMPOSE["services"]
NETWORKS = COMPOSE["networks"]
ONE_SHOT = {"migrate", "ollama-pull", "restore", "restore-runner"}


def test_only_the_edge_publishes_ports() -> None:
    published = {name for name, service in SERVICES.items() if service.get("ports")}
    assert published == {"edge"}
    assert SERVICES["edge"]["ports"] == [
        "${DM_EDGE_BIND:-0.0.0.0}:80:80",
        "${DM_EDGE_BIND:-0.0.0.0}:443:443",
        "${DM_ADMIN_BIND:-127.0.0.1}:7402:7402",
    ]


@pytest.mark.parametrize(
    ("file", "service"), [("compose.selfhost.yml", "edge"), ("compose.quickstart.yml", "server")]
)
def test_the_operator_console_is_off_the_public_ports(file: str, service: str) -> None:
    """The console is served only on its own port, and that port opens on this server alone
    unless the operator names an address in DM_ADMIN_BIND."""
    compose = yaml.safe_load((ROOT / file).read_text(encoding="utf-8"))
    edge = compose["services"][service]
    assert [p for p in edge["ports"] if "127.0.0.1" in p] == [
        "${DM_ADMIN_BIND:-127.0.0.1}:7402:7402"
    ]
    app = compose.get("x-app-env") or edge["environment"]
    host = r"\$\{DM_ADMIN_HOST(:\?[^}]*)?\}"
    assert re.fullmatch(host + ":7402", edge["environment"]["DM_ADMIN_ADDRESS"])
    # Every address the API builds for the console carries the port, or sign-in is refused.
    named = {k: v for k, v in app.items() if "DM_ADMIN_HOST" in str(v)}
    assert set(named) - {"DM_ADMIN_ADDRESS"} == {
        "DM_AUTH_ADMIN_ISSUER",
        "DM_BROWSER_ADMIN_ORIGINS",
        "DM_ADMIN_CONSOLE_ORIGIN",
        "DM_CORS_ORIGINS",
    }
    for name, value in named.items():
        assert re.search(host + ":7402", value), name


def test_every_long_running_service_comes_back_after_a_reboot() -> None:
    for name, service in SERVICES.items():
        if name not in ONE_SHOT:
            assert service.get("restart") == "unless-stopped", name


@pytest.mark.parametrize(
    "name", ["api", "worker", "migrate", "kms", "parser-runner", "edge", "restore-runner"]
)
def test_the_built_containers_are_hardened(name: str) -> None:
    service = SERVICES[name]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("privileged")
    assert service.get("cap_add", []) in ([], ["NET_BIND_SERVICE"])


def test_the_parser_sidecar_has_no_way_out() -> None:
    sidecar = SERVICES["parser-runner"]
    assert sidecar["networks"] == ["parser_internal"]
    assert NETWORKS["parser_internal"]["internal"] is True
    members = {
        name for name, s in SERVICES.items() if "parser_internal" in (s.get("networks") or [])
    }
    assert members == {"parser-runner", "api", "worker"}
    assert sidecar["build"]["target"] == "sidecar"
    assert sidecar["pids_limit"] and sidecar["mem_limit"]
    # The sidecar receives its own token and nothing else from .env.
    assert "env_file" not in sidecar
    assert set(sidecar["environment"]) == {"DM_PARSER_RUNNER_TOKEN"}


def test_the_parser_sidecar_runs_the_process_runtime_as_a_non_root_user() -> None:
    dockerfile = (ROOT / "deploy/parser-runner/Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM runtime AS sidecar$", dockerfile, re.M)
    runtime = dockerfile.split(" AS runtime", 1)[1].split("\nFROM ", 1)[0]
    sidecar = dockerfile.split(" AS sidecar", 1)[1].split("\nFROM ", 1)[0]
    assert re.search(r"^USER 10001:10001$", runtime, re.M)
    assert "USER" not in sidecar
    assert "ENV DM_PARSER_RUNTIME=process" in sidecar


def test_the_restore_runner_has_no_network_and_no_secrets() -> None:
    runner = SERVICES["restore-runner"]
    assert runner["network_mode"] == "none"
    assert "networks" not in runner
    assert "env_file" not in runner and "environment" not in runner
    assert runner["pids_limit"] and runner["mem_limit"]
    # The per-restore container's caps: one CPU, no swap, no shared IPC.
    assert runner["cpus"] == 1
    assert runner["memswap_limit"] == runner["mem_limit"]
    assert runner["ipc"] == "none"
    assert "init" not in runner, "the sidecar must be the first process, so its exit ends the job"
    assert runner["profiles"] == ["restore"]
    # The socket volume is the one thing it shares, and only with the restore job.
    assert runner["volumes"] == ["restore-socket:/run/dossiermd-restore-runner"]
    sharers = {
        name
        for name, s in SERVICES.items()
        if any(str(v).startswith("restore-socket:") for v in s.get("volumes") or [])
    }
    assert sharers == {"restore-runner", "restore"}
    socket_volume = COMPOSE["volumes"]["restore-socket"]["driver_opts"]
    assert socket_volume["type"] == "tmpfs"
    assert "uid=10001" in socket_volume["o"] and "mode=0700" in socket_volume["o"]


def test_the_restore_job_uses_the_runner_and_never_starts_on_its_own() -> None:
    job = SERVICES["restore"]
    assert job["extends"] == "worker"
    assert job["profiles"] == ["restore"]
    assert job["restart"] == "no"
    assert job["entrypoint"] == ["python", "-m", "app.cli", "restore"]
    assert job["environment"]["DM_RESTORE_RUNNER_SOCKET"] == (
        "/run/dossiermd-restore-runner/runner.sock"
    )
    assert "${DM_RESTORE_DIR:-./restore}:/restore:ro" in job["volumes"]
    # The spool is an unnamed volume, removed with the job, never left holding a backup.
    assert "/var/lib/dossiermd/restore" in job["volumes"]
    assert job["depends_on"]["restore-runner"]["condition"] == "service_started"


def test_the_api_and_worker_reach_the_sidecar() -> None:
    env = COMPOSE["x-app-env"]
    assert env["DM_PARSER_RUNNER_URL"] == "http://parser-runner:8004"
    assert env["DM_PARSER_SANDBOX"] == "true"


def test_production_values_are_fixed_in_the_file() -> None:
    env = COMPOSE["x-app-env"]
    assert env["DM_ENVIRONMENT"] == "production"
    assert env["DM_SESSION_MODE"] == "enforce"
    assert env["DM_TNO_MODE"] == "enforce"
    assert env["DM_AUTO_CREATE_SCHEMA"] == "false"
    assert env["DM_BROWSER_COOKIE_MODE"] == "secure"
    assert env["DM_AUTH_REGION"] == "home"
    assert env["DM_WEBAUTHN_RP_ID"] == "${DM_APP_HOST}"


@pytest.mark.parametrize("name", ["api", "worker", "migrate"])
def test_app_containers_never_hold_the_master_key(name: str) -> None:
    env = SERVICES[name]["environment"]
    assert env["DM_MASTER_KEY"] == ""
    assert env["DM_KMS_WORKER_TOKEN"] == "" or name == "worker"
    assert env["DM_KMS_BACKEND"] == "service"


def test_only_the_kms_container_receives_the_master_key() -> None:
    holders = {
        name
        for name, service in SERVICES.items()
        if (service.get("environment") or {}).get("DM_MASTER_KEY", "") != ""
    }
    assert holders == {"kms"}


def test_no_secret_has_a_published_fallback() -> None:
    published = re.compile(r"\$\{DM_[A-Z_]*(TOKEN|SEED|SECRET|KEY|PASSWORD):-[^}]+\}")
    assert not published.findall(TEXT)


@pytest.mark.parametrize(
    ("name", "variable"),
    [
        ("api", "DM_IMAGE_API"),
        ("worker", "DM_IMAGE_API"),
        ("migrate", "DM_IMAGE_API"),
        ("edge", "DM_IMAGE_EDGE"),
        ("kms", "DM_IMAGE_KMS"),
        ("parser-runner", "DM_IMAGE_PARSER_SIDECAR"),
        ("recovery-hsm", "DM_IMAGE_RECOVERY_HSM"),
        ("ai", "DM_IMAGE_AI"),
        ("restore-runner", "DM_IMAGE_RESTORE_RUNNER"),
    ],
)
def test_every_built_image_can_be_a_published_one(name: str, variable: str) -> None:
    service = SERVICES[name]
    assert service["image"].startswith(f"${{{variable}:-dossiermd/")
    assert service["build"]


def test_pulled_images_are_pinned_by_digest() -> None:
    for name, service in SERVICES.items():
        if "build" not in service and "extends" not in service:
            assert "@sha256:" in service["image"], name


def test_every_tmpfs_is_noexec() -> None:
    for name, service in SERVICES.items():
        for mount in service.get("tmpfs") or []:
            assert {"noexec", "nosuid", "nodev"} <= set(mount.split(":", 1)[1].split(",")), name


def test_the_api_starts_only_after_the_migrations() -> None:
    assert SERVICES["api"]["depends_on"]["migrate"]["condition"] == (
        "service_completed_successfully"
    )


def test_every_service_rotates_its_log() -> None:
    for name, service in SERVICES.items():
        assert service.get("logging") == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "5"},
        }, name


def test_every_long_running_service_reports_its_health() -> None:
    # The clamav image brings its own health check; freshclam has nothing to answer with.
    for name, service in SERVICES.items():
        if name in ONE_SHOT or name in {"clamav", "clamav-update"}:
            continue
        assert service.get("healthcheck", {}).get("test"), name


def test_the_worker_health_check_reads_the_key_the_worker_refreshes() -> None:
    from app.worker.main import (
        WORKER_HEARTBEAT_KEY,
        WORKER_HEARTBEAT_SECONDS,
        WORKER_HEARTBEAT_TTL_SECONDS,
    )

    check = SERVICES["worker"]["healthcheck"]
    prefix = WORKER_HEARTBEAT_KEY.removesuffix("{host}")
    assert f"'{prefix}' + socket.gethostname()" in " ".join(check["test"])
    # A key that outlives several beats: one slow write never reads as down.
    assert WORKER_HEARTBEAT_TTL_SECONDS >= 4 * WORKER_HEARTBEAT_SECONDS
