"""Self-host Compose limits what a compromised api/worker gets.

These pin the shipped docker-compose.yml: the master key lives only in the kms container, api
and worker carry different key-service tokens, and the three containers run with a read-only
root filesystem, no capabilities and no privilege gain.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_TEXT = (_ROOT / "docker-compose.yml").read_text()
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
SERVICES = COMPOSE["services"]


@pytest.mark.parametrize("name", ["api", "worker", "kms"])
def test_crypto_containers_are_hardened(name):
    service = SERVICES[name]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("privileged")
    assert not service.get("cap_add")


@pytest.mark.parametrize("name", ["ollama", "ollama-pull"])
def test_the_model_containers_hold_no_capabilities(name):
    # The model host reads decrypted record excerpts.
    service = SERVICES[name]
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("cap_add")


@pytest.mark.parametrize("name", ["db", "redis"])
def test_the_data_containers_gain_no_privileges(name):
    assert "no-new-privileges:true" in SERVICES[name]["security_opt"]


@pytest.mark.parametrize("name", ["api", "worker"])
def test_app_containers_never_hold_the_master_key(name):
    env = SERVICES[name]["environment"]
    # environment: overrides env_file, and .env carries the key for the kms container.
    assert env["DM_MASTER_KEY"] == ""
    assert env["DM_KMS_WORKER_TOKEN"] == ""
    assert env["DM_KMS_BACKEND"] == "service"
    assert SERVICES[name]["depends_on"]["kms"]["condition"] == "service_healthy"
    # A vault or local install runs no kms container, and must still start.
    assert SERVICES[name]["depends_on"]["kms"]["required"] is False


def test_the_worker_starts_only_after_the_api_has_migrated_the_database():
    # The api answers /readyz only once its start-up, migrations included, has finished.
    assert "/readyz" in str(SERVICES["api"]["healthcheck"]["test"])
    assert SERVICES["worker"]["depends_on"]["api"] == {"condition": "service_healthy"}


@pytest.mark.parametrize("name", ["api", "worker"])
def test_app_containers_hold_none_of_the_key_services_settings(name):
    """.env feeds every container, and an api RCE reads /proc/self/environ: without a blank here,
    following the docs hands it the canary list and the thresholds."""
    env = SERVICES[name]["environment"]
    # DM_ENVIRONMENT is shared deployment identity, not a key-service secret; the api alone
    # holds the readiness-probe credential.
    shared = {"DM_KMS_SERVICE_TOKEN", "DM_ENVIRONMENT", "DM_TNO_MODE"}
    if name == "api":
        shared.add("DM_KMS_PROBE_TOKEN")
    settings = set(SERVICES["kms"]["environment"]) - shared
    assert {"DM_KMS_CANARY_FAMILIES", "DM_KMS_SPREAD_WINDOW_SECONDS"} <= settings
    for key in settings:
        assert env[key] == "", key


def test_the_spread_window_reaches_the_key_service():
    assert (
        SERVICES["kms"]["environment"]["DM_KMS_SPREAD_WINDOW_SECONDS"]
        == "${DM_KMS_SPREAD_WINDOW_SECONDS:-600}"
    )
    assert "\nDM_KMS_SPREAD_WINDOW_SECONDS=600\n" in (_ROOT / ".env.example").read_text()


@pytest.mark.parametrize(
    "name, mode",
    # The api has no default: .env must choose, or production refuses to start.
    [("api", None), ("worker", "unverified_proxy")],
)
def test_the_key_custody_block_left_the_auth_and_client_ip_settings_alone(name, mode):
    env = SERVICES[name]["environment"]
    assert env.get("DM_CLIENT_IP_MODE") == mode
    assert COMPOSE["x-auth-env"].items() <= env.items()


def test_api_and_worker_present_different_tokens():
    api = SERVICES["api"]["environment"]["DM_KMS_SERVICE_TOKEN"]
    worker = SERVICES["worker"]["environment"]["DM_KMS_SERVICE_TOKEN"]
    assert api.startswith("${DM_KMS_SERVICE_TOKEN:?")
    assert worker.startswith("${DM_KMS_WORKER_TOKEN:?")
    kms = SERVICES["kms"]["environment"]
    assert kms["DM_KMS_SERVICE_TOKEN"] == api
    assert kms["DM_KMS_WORKER_TOKEN"] == worker


def test_no_secret_has_a_published_fallback():
    """Compose ships no default for a token, seed or key: anything in this file is public.
    The key-service tokens are required (`${VAR:?}`, written by scripts/make_env.py) and the
    optional recovery service stays off until the operator sets its own token and seed."""
    published = re.compile(r"\$\{DM_[A-Z_]*(TOKEN|SEED|SECRET|KEY):-[^}]+\}")
    assert not published.findall(COMPOSE_TEXT)
    assert "dev-only" not in COMPOSE_TEXT
    hsm = SERVICES["recovery-hsm"]["environment"]
    assert hsm["DM_RECOVERY_HSM_SEED"] == "${DM_RECOVERY_HSM_SEED:-}"
    assert hsm["DM_RECOVERY_HSM_TOKEN"] == "${DM_RECOVERY_HSM_TOKEN:-}"


def test_only_the_kms_container_receives_the_master_key():
    holders = {
        name
        for name, service in SERVICES.items()
        if "DM_MASTER_KEY" in (service.get("environment") or {})
        and service["environment"]["DM_MASTER_KEY"] != ""
    }
    assert holders == {"kms"}


@pytest.mark.parametrize("name", ["api", "worker"])
def test_scratch_space_is_disk_backed(name):
    """Bulk imports and archive spools exceed RAM caps; /tmp must be a volume, not tmpfs."""
    assert any(volume.endswith(":/tmp") for volume in SERVICES[name]["volumes"])


def test_development_ports_are_published_on_this_computer_only():
    published = {
        name: service["ports"] for name, service in SERVICES.items() if service.get("ports")
    }
    assert set(published) == {"api", "web", "admin", "edge"}
    for name, ports in published.items():
        assert all(str(port).startswith("127.0.0.1:") for port in ports), name


@pytest.mark.parametrize("name", ["web", "admin"])
def test_dev_servers_install_the_lock_file_without_scripts_or_capabilities(name):
    service = SERVICES[name]
    assert "npm ci --ignore-scripts " in service["command"]
    assert "npm install" not in service["command"]
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]


@pytest.mark.parametrize("name", ["web", "admin"])
def test_dev_servers_run_the_node_image_the_edge_builds_with(name):
    """One digest-pinned Node 24 for the dev servers and the built apps, never an end-of-life Node."""
    dockerfile = (_ROOT / "Dockerfile").read_text()
    build_image = re.search(r"^FROM (node:\S+) AS apps$", dockerfile, re.MULTILINE).group(1)
    assert build_image.startswith("node:24-alpine@sha256:")
    assert SERVICES[name]["image"] == build_image
