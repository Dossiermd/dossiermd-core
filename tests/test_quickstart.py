"""The quick start (ADR-0071): compose.quickstart.yml and the supervisor of its one app container.

Three containers: the server, Postgres and Redis. Only the server publishes ports; it may only
switch users; the key service alone gets the master key; each other part gets what the full
setup's container for it gets; the written .env passes the production checks; and the server
image runs what the full setup's edge and kms images run.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load((ROOT / "compose.quickstart.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
FULL = yaml.safe_load((ROOT / "compose.selfhost.yml").read_text(encoding="utf-8"))

_spec = importlib.util.spec_from_file_location("supervisor", ROOT / "deploy/server/supervisor.py")
assert _spec and _spec.loader
supervisor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(supervisor)

ENV = {
    "PATH": "/opt/venv/bin:/usr/bin",
    "DM_MASTER_KEY": "master",
    "DM_KHS_SEED": "seed",
    "DM_KMS_SERVICE_TOKEN": "api-token",
    "DM_KMS_WORKER_TOKEN": "worker-token",
    "DM_KMS_PROBE_TOKEN": "probe-token",
    "DM_KMS_RATE_LIMIT_PER_MIN": "6000",
    "DM_JWT_SECRET": "jwt",
    "DM_ENVIRONMENT": "production",
    "DM_TNO_MODE": "enforce",
    "DM_APP_ADDRESS": "app.example.org",
    "DM_ADMIN_ADDRESS": "admin.example.org:7402",
    "DM_CLIENT_IP_MODE": "caddy",
    "DM_TRUSTED_PROXY_PEERS": "127.0.0.1/32",
}


def test_three_containers_by_default() -> None:
    default = {name for name, s in SERVICES.items() if not s.get("profiles")}
    assert default == {"server", "db", "redis"}
    assert SERVICES["parser-runner"]["profiles"] == ["documents"]
    assert SERVICES["restore-runner"]["profiles"] == ["restore"]


def test_only_the_server_publishes_ports() -> None:
    assert {name for name, s in SERVICES.items() if s.get("ports")} == {"server"}
    assert SERVICES["server"]["ports"] == FULL["services"]["edge"]["ports"]


def test_the_data_services_are_the_full_setups() -> None:
    for name in ("db", "redis", "parser-runner"):
        assert SERVICES[name]["extends"] == {"file": "compose.selfhost.yml", "service": name}


def test_the_server_may_only_switch_users_and_stop_them() -> None:
    server = SERVICES["server"]
    assert server["read_only"] is True
    assert server["cap_drop"] == ["ALL"]
    assert server["cap_add"] == ["SETUID", "SETGID", "KILL"]
    assert "no-new-privileges:true" in server["security_opt"]
    assert not server.get("privileged")
    assert "env_file" in server and server["build"]["target"] == "server"


def test_the_production_values_match_the_full_setup() -> None:
    fixed = SERVICES["server"]["environment"]
    for name, value in FULL["x-app-env"].items():
        if (
            name
            in {
                "DM_TRUSTED_PROXY_PEERS",  # Caddy is in the same container
                "DM_PARSER_SANDBOX",  # documents are an opt-in profile
                "DM_RECOVERY_HSM_URL",  # recovery and AI need the full setup
                "DM_RECOVERY_HSM_TOKEN",
                "DM_AI_SERVICE_URL",
                "DM_AI_SERVICE_TOKEN",
                "DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS",
                "DM_EMBEDDING_BACKEND",
            }
            or name in supervisor.KMS_ONLY
        ):
            continue
        assert fixed[name] == value, name
    assert fixed["DM_KMS_SERVICE_URL"] == "http://kms:8002"
    assert fixed["DM_TRUSTED_PROXY_PEERS"] == "127.0.0.1/32"


def test_only_the_key_service_gets_the_master_key() -> None:
    kms = supervisor.kms_env(ENV)
    assert kms["DM_MASTER_KEY"] == "master" and kms["DM_KHS_SEED"] == "seed"
    assert "DM_JWT_SECRET" not in kms
    for role in ("api", "worker", "migrate"):
        app = supervisor.app_env(ENV, role)
        for name in supervisor.KMS_ONLY:
            assert app[name] == "", (role, name)
        assert app["DM_JWT_SECRET"] == "jwt"
    edge = supervisor.edge_env(ENV)
    assert not [
        name
        for name in edge
        if name.startswith("DM_")
        and name not in ("DM_APP_ADDRESS", "DM_ADMIN_ADDRESS", "DM_EDGE_ADMIN")
    ]


@pytest.mark.parametrize(
    ("role", "service_token", "probe_token"),
    [("api", "api-token", "probe-token"), ("worker", "worker-token", ""), ("migrate", "", "")],
)
def test_each_part_gets_its_own_key_service_token(role, service_token, probe_token) -> None:
    """As compose.selfhost.yml's api, worker and migrate services get them."""
    app = supervisor.app_env(ENV, role)
    assert app["DM_KMS_SERVICE_TOKEN"] == service_token
    assert app["DM_KMS_PROBE_TOKEN"] == probe_token


def test_the_worker_takes_no_proxy_requests() -> None:
    worker = supervisor.app_env(ENV, "worker")
    assert worker["DM_CLIENT_IP_MODE"] == "unverified_proxy"
    assert worker["DM_TRUSTED_PROXY_PEERS"] == ""


def test_caddy_has_no_admin_api() -> None:
    # The API shares the server's loopback; Caddy's admin endpoint would let it swap the config.
    caddyfile = (ROOT / "deploy" / "edge" / "Caddyfile").read_text()
    assert re.search(r"^\{\n(?:\t#[^\n]*\n)*\tadmin \{\$DM_EDGE_ADMIN:", caddyfile, re.M)
    assert supervisor.edge_env({**ENV, "DM_EDGE_ADMIN": "localhost:2019"})["DM_EDGE_ADMIN"] == "off"


def test_the_api_and_the_worker_cannot_read_each_other() -> None:
    # Both are appuser; an unreadable interpreter makes each non-dumpable, which keeps the
    # worker's key-service token out of the API's reach (and the other way round).
    argv = supervisor.commands()
    assert argv["api"][0] == argv["worker"][0] == supervisor.SEALED_PYTHON
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert f"install -m 0111 /usr/local/bin/python3.14 {supervisor.SEALED_PYTHON}" in dockerfile


def test_operator_commands_and_the_files_they_write() -> None:
    argv, env = supervisor.cli_command(["doctor", "--json"], ENV)
    # The app's packages are in the virtual environment, not beside the system interpreter.
    assert argv == ["/opt/venv/bin/python", "-m", "app.cli", "doctor", "--json"]
    assert env == supervisor.app_env(ENV, "api")
    # The files are private to the API's user, so root cannot read them without this. The
    # program needs no setting, so it gets none: the worker, the same user, could read them.
    argv, env = supervisor.cli_command(["exec", "cat", "x.zip"], ENV)
    assert argv == ["cat", "x.zip"]
    assert not [name for name in env if name.startswith("DM_")]


def test_the_parts_listen_on_loopback_only() -> None:
    argv = supervisor.commands()
    for name in ("kms", "api"):
        assert argv[name][argv[name].index("--host") + 1] == "127.0.0.1"


def test_the_written_env_passes_the_production_checks(tmp_path, monkeypatch) -> None:
    from app.config import Settings
    from tests.test_make_env import _EXAMPLE, FLAGS, _values, make_env

    monkeypatch.setattr(make_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(_EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("DM_SMTP_PASSWORD", "smtp-pass-123")
    assert make_env.main([*FLAGS, "--quick-start"], interactive=False) == 0
    dotenv = _values((tmp_path / ".env").read_text())
    assert dotenv["COMPOSE_FILE"] == "compose.quickstart.yml"

    def interpolate(value: str) -> str:
        def one(match: re.Match[str]) -> str:
            name, op, arg = match.group(1), match.group(2) or "", match.group(3) or ""
            got = dotenv.get(name, "")
            if op == ":?":
                assert got, f"Compose would refuse: {arg}"
            return arg if op in {":-", "-"} and not got else got

        return re.sub(r"\$\{(\w+)(:\?|:-|-)?([^}]*)\}", one, value)

    container = dotenv | {
        k: interpolate(str(v)) for k, v in SERVICES["server"]["environment"].items()
    }
    # No parser runs without the `documents` profile, so parsing starts switched off.
    assert container["DM_PARSER_SANDBOX"] == "false"
    api = supervisor.app_env(container, "api")
    for name in [k for k in __import__("os").environ if k.startswith("DM_")]:
        monkeypatch.delenv(name)
    for name, value in api.items():
        if name.startswith("DM_"):
            monkeypatch.setenv(name, value)
    Settings(_env_file=None).validate_for_production()


def test_the_server_runs_the_edge_image_the_full_setup_runs() -> None:
    """The server takes Caddy, the built apps and the Caddyfile from the edge target itself."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    server = dockerfile.split(" AS server\n", 1)[1].split("\nFROM ", 1)[0]
    for path in ("/usr/bin/caddy", "/srv/web", "/srv/admin", "/etc/caddy"):
        assert f"COPY --from=edge {path} {path}" in server, path
    assert FULL["services"]["edge"]["build"]["target"] == "edge"


def test_the_server_runs_the_key_service_files_the_kms_image_runs() -> None:
    kms = (ROOT / "kms/Dockerfile").read_text(encoding="utf-8")
    copied = re.findall(r"^COPY (kms/\S+(?: kms/\S+)*) \./kms/$", kms, re.MULTILINE)
    files = sorted(f for group in copied for f in group.split())
    line = re.search(r"^COPY (kms/.*) /opt/kms/kms/$", (ROOT / "Dockerfile").read_text(), re.M)
    assert line and sorted(line.group(1).split()) == files


def test_restore_runs_in_the_full_setups_runner() -> None:
    """A quick-start restore checks the backup in compose.selfhost.yml's locked-down runner
    (ADR-0072), reached over the same socket volume, never inside the server."""
    assert SERVICES["restore-runner"]["extends"] == {
        "file": "compose.selfhost.yml",
        "service": "restore-runner",
    }
    env = SERVICES["server"]["environment"]
    full_job = FULL["services"]["restore"]["environment"]
    assert env["DM_RESTORE_RUNNER_SOCKET"] == full_job["DM_RESTORE_RUNNER_SOCKET"]
    assert env["DM_RESTORE_SPOOL_DIR"] == full_job["DM_RESTORE_SPOOL_DIR"]
    mounts = SERVICES["server"]["volumes"]
    assert "restore-socket:/run/dossiermd-restore-runner" in mounts
    assert "${DM_RESTORE_DIR:-./restore}:/restore:ro" in mounts
    assert COMPOSE["volumes"]["restore-socket"] == FULL["volumes"]["restore-socket"]


def test_every_service_rotates_its_log() -> None:
    # db, redis and parser-runner take theirs from compose.selfhost.yml through `extends`.
    rotation = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "5"}}
    assert SERVICES["server"]["logging"] == rotation
    for name, service in SERVICES.items():
        if name != "server":
            assert FULL["services"][service["extends"]["service"]]["logging"] == rotation, name


def test_the_server_health_check_reads_the_api_and_the_worker() -> None:
    from app.worker.main import WORKER_HEARTBEAT_KEY

    check = " ".join(SERVICES["server"]["healthcheck"]["test"])
    assert supervisor.API_URL in check
    prefix = WORKER_HEARTBEAT_KEY.split("{")[0]
    assert f"'{prefix}' + socket.gethostname()" in check
