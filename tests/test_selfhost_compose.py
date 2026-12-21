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
ONE_SHOT = {"migrate", "ollama-pull"}


def test_only_the_edge_publishes_ports() -> None:
    published = {name for name, service in SERVICES.items() if service.get("ports")}
    assert published == {"edge"}
    assert SERVICES["edge"]["ports"] == [
        "${DM_EDGE_BIND:-0.0.0.0}:80:80",
        "${DM_EDGE_BIND:-0.0.0.0}:443:443",
    ]


def test_every_long_running_service_comes_back_after_a_reboot() -> None:
    for name, service in SERVICES.items():
        if name not in ONE_SHOT:
            assert service.get("restart") == "unless-stopped", name


@pytest.mark.parametrize("name", ["api", "worker", "migrate", "kms", "parser-runner", "edge"])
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
    ],
)
def test_every_built_image_can_be_a_published_one(name: str, variable: str) -> None:
    service = SERVICES[name]
    assert service["image"].startswith(f"${{{variable}:-dossiermd/")
    assert service["build"]


def test_pulled_images_are_pinned_by_digest() -> None:
    for name, service in SERVICES.items():
        if "build" not in service:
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
    from arq.constants import default_queue_name, health_check_key_suffix

    from app.worker.main import WorkerSettings

    test = " ".join(SERVICES["worker"]["healthcheck"]["test"])
    assert f"'{default_queue_name}{health_check_key_suffix}'" in test
    assert not hasattr(WorkerSettings, "queue_name")
    # arq lets the key expire one second after the interval: a stopped worker turns unhealthy
    # within a minute, while a running one always has it.
    assert WorkerSettings.health_check_interval == 60
