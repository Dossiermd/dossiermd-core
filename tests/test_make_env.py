"""scripts/make_env.py: the public one-step .env, with every required secret generated."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("make_env", ROOT / "scripts/make_env.py")
assert _spec and _spec.loader
make_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_env)

SECRETS = (
    "DM_MASTER_KEY",
    "DM_JWT_SECRET",
    "DM_POSTGRES_PASSWORD",
    "DM_KMS_SERVICE_TOKEN",
    "DM_KMS_WORKER_TOKEN",
    "DM_KMS_PROBE_TOKEN",
    "DM_AI_SERVICE_TOKEN",
    "DM_PARSER_RUNNER_TOKEN",
)


def test_every_required_secret_is_filled_from_the_real_template() -> None:
    out = make_env.configured((ROOT / ".env.example").read_text(encoding="utf-8"))
    values = dict(
        line.split("=", 1) for line in out.splitlines() if line.split("=", 1)[0] in SECRETS
    )
    assert set(values) == set(SECRETS)
    assert all(len(v) >= 40 for v in values.values())
    assert len(set(values.values())) == len(SECRETS)


def test_a_missing_placeholder_is_refused() -> None:
    with pytest.raises(ValueError, match="DM_KMS_SERVICE_TOKEN= is missing"):
        make_env.configured("\nDM_MASTER_KEY=\nDM_JWT_SECRET=\n")


def _values(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and line[0] != "#")


def test_the_default_is_a_production_env_the_start_up_checks_run_on() -> None:
    """A self-hoster running the script on a server gets production settings: the start-up
    checks run, instead of returning early in development and accepting everything."""
    values = _values(make_env.production(make_env.configured(_EXAMPLE)))
    assert values["DM_ENVIRONMENT"] == "production"
    assert values["DM_AUTO_CREATE_SCHEMA"] == "false"
    assert values["DM_BROWSER_COOKIE_MODE"] == "secure"
    # Each installation gets its own deployment epoch, never the development one.
    assert values["DM_AUTH_DEPLOYMENT_EPOCH"] != "00000000-0000-0000-0000-000000000001"
    # The client-address profile is a choice production makes the operator take.
    assert "DM_CLIENT_IP_MODE" not in values


def test_main_writes_production_by_default_and_development_with_dev(tmp_path, monkeypatch):
    monkeypatch.setattr(make_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(_EXAMPLE, encoding="utf-8")
    assert make_env.main([]) == 0
    assert _values((tmp_path / ".env").read_text())["DM_ENVIRONMENT"] == "production"
    assert (tmp_path / ".env").stat().st_mode & 0o077 == 0
    (tmp_path / ".env").unlink()
    assert make_env.main(["--dev"]) == 0
    assert _values((tmp_path / ".env").read_text())["DM_ENVIRONMENT"] == "development"
    assert make_env.main(["--dev"]) == 1  # never overwrites
    assert make_env.main(["--prod"]) == 2


def test_compose_has_no_client_ip_default() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "DM_CLIENT_IP_MODE:-direct" not in compose
    assert "\nDM_CLIENT_IP_MODE=direct" not in _EXAMPLE


_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")


def test_public_setup_text_names_the_script_not_a_make_target():
    for path in (
        ".env.example",
        "devdocs/src/components/playground/config/ConfigLab.tsx",
        "devdocs/src/components/playground/config/generator.ts",
    ):
        assert "make .env" not in (ROOT / path).read_text(encoding="utf-8"), path
