"""Sibling frontend/scanner/model containers cannot reach DB or Redis."""

from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "file,allowed",
    [
        ("docker-compose.yml", {"api", "worker", "db", "redis"}),
    ],
)
def test_only_database_clients_join_internal_data_network(file, allowed):
    compose = yaml.safe_load((_ROOT / file).read_text())
    assert compose["networks"]["data_internal"]["internal"] is True
    joined = {
        name
        for name, service in compose["services"].items()
        if "data_internal" in service.get("networks", ["default"])
    }
    assert joined == allowed
    for name in ("db", "redis"):
        service = compose["services"][name]
        assert service["networks"] == ["data_internal"]
        assert not service.get("ports")


@pytest.mark.parametrize("file", ["docker-compose.yml", "compose.selfhost.yml"])
def test_the_model_and_key_networks_have_no_route_out(file):
    networks = yaml.safe_load((_ROOT / file).read_text())["networks"]
    assert networks["ai_internal"]["internal"] is True
    assert networks["kms_internal"]["internal"] is True


def test_self_host_services_keep_their_api_model_and_egress_connections():
    services = yaml.safe_load((_ROOT / "docker-compose.yml").read_text())["services"]
    for name in ("api", "worker"):
        assert set(services[name]["networks"]) == {
            "default",
            "ai_internal",
            "data_internal",
            "kms_internal",
            "recovery_hsm_internal",
            "scan_internal",
        }
    assert services["kms"]["networks"] == ["kms_internal"]
    for name in ("ai", "ollama"):
        assert services[name]["networks"] == ["ai_internal"]
    for name in ("admin", "clamav-update"):
        assert services[name].get("networks", ["default"]) == ["default"]
    # clamd reads decrypted files: no route out, and only api and worker reach it.
    assert services["clamav"]["networks"] == ["scan_internal"]
    # The web server reaches the recovery service only to forward its public cancel/veto
    # routes; it never joins the network the api uses to start or release holds.
    assert services["web"]["networks"] == ["default", "recovery_cancel_internal"]


def test_recovery_service_is_reachable_only_through_its_own_networks():
    compose = yaml.safe_load((_ROOT / "docker-compose.yml").read_text())
    recovery = compose["services"]["recovery-hsm"]
    assert set(recovery["networks"]) == {
        "recovery_hsm_internal",
        "recovery_cancel_internal",
        "recovery_hsm_egress",
    }
    assert not recovery.get("ports")  # never published on the host
    networks = compose["networks"]
    assert networks["recovery_hsm_internal"]["internal"] is True
    assert networks["recovery_cancel_internal"]["internal"] is True
    # Only the mail path leaves the host, and nothing else joins it.
    joined_egress = {
        name
        for name, service in compose["services"].items()
        if "recovery_hsm_egress" in service.get("networks", [])
    }
    assert joined_egress == {"recovery-hsm"}
    joined_control = {
        name
        for name, service in compose["services"].items()
        if "recovery_hsm_internal" in service.get("networks", [])
    }
    assert joined_control == {"recovery-hsm", "api", "worker"}


def test_the_scanner_has_no_route_out_and_its_updater_sees_no_file():
    compose = yaml.safe_load((_ROOT / "docker-compose.yml").read_text())
    services = compose["services"]
    assert compose["networks"]["scan_internal"]["internal"] is True
    joined = {n for n, s in services.items() if "scan_internal" in s.get("networks", [])}
    assert joined == {"clamav", "api", "worker"}
    scanner, updater = services["clamav"], services["clamav-update"]
    assert scanner["image"] == updater["image"]
    assert scanner["profiles"] == updater["profiles"] == ["scan"]
    # The scanner updates nothing itself; the updater is the only one with a way out.
    assert scanner["environment"]["CLAMAV_NO_FRESHCLAMD"] == "true"
    assert scanner["cap_drop"] == ["ALL"]
    assert set(scanner["cap_add"]) == {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"}
    assert updater["user"] == "100:101"
    assert updater["read_only"] is True and updater["cap_drop"] == ["ALL"]
    assert "cap_add" not in updater
    for service in (scanner, updater):
        assert service["security_opt"] == ["no-new-privileges:true"]
        assert service["volumes"] == ["clamav_db:/var/lib/clamav"]
    assert "freshclam" in updater["command"][0] and "--daemon" in updater["command"][0]


def test_every_tmpfs_is_mounted_noexec_nosuid_nodev():
    services = yaml.safe_load((_ROOT / "docker-compose.yml").read_text())["services"]
    mounts = [m for s in services.values() for m in s.get("tmpfs", [])]
    assert mounts
    for mount in mounts:
        options = set(mount.split(":", 1)[1].split(","))
        assert {"noexec", "nosuid", "nodev"} <= options, mount
