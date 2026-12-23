"""scripts/make_env.py: the public one-step .env, with every required secret generated."""

from __future__ import annotations

import importlib.util
import os
import re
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
    """The env file as Compose reads it: a single-quoted value is taken literally."""
    pairs = (line.split("=", 1) for line in text.splitlines() if "=" in line and line[0] != "#")
    return {k: v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v for k, v in pairs}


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
    monkeypatch.setenv("DM_SMTP_PASSWORD", "smtp-pass-123")
    monkeypatch.setattr(make_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(_EXAMPLE, encoding="utf-8")
    assert make_env.main(FLAGS, interactive=False) == 0
    assert _values((tmp_path / ".env").read_text())["DM_ENVIRONMENT"] == "production"
    assert (tmp_path / ".env").stat().st_mode & 0o077 == 0
    (tmp_path / ".env").unlink()
    assert make_env.main(["--dev"]) == 0
    assert _values((tmp_path / ".env").read_text())["DM_ENVIRONMENT"] == "development"
    assert make_env.main(["--dev"]) == 1  # never overwrites
    (tmp_path / ".env").unlink()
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


FLAGS = [
    "--app-host",
    "app.example.org",
    "--admin-host",
    "admin.example.org",
    "--controller",
    "The Marshall family",
    "--private-address",
    "192.168.1.20",
    "--smtp-host",
    "smtp.example.org",
    "--smtp-user",
    "mailer",
    "--email-from",
    "dossiermd@example.org",
]


def _write(tmp_path, monkeypatch, flags, interactive=False):
    monkeypatch.setattr(make_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(_EXAMPLE, encoding="utf-8")
    return make_env.main(flags, interactive=interactive)


def _compose_env(dotenv: dict[str, str]) -> dict[str, str]:
    """What the api container sees: .env, then compose.selfhost.yml's own values over it,
    interpolated the way Compose does (${A}, ${A-d}, ${A:-d}, ${A:?msg})."""
    import yaml

    fixed = yaml.safe_load((ROOT / "compose.selfhost.yml").read_text())["x-app-env"]

    def interpolate(value: str) -> str:
        def one(match: re.Match[str]) -> str:
            name, op, arg = match.group(1), match.group(2) or "", match.group(3) or ""
            got = dotenv.get(name, "")
            if op == ":?":
                assert got, f"Compose would refuse: {arg}"
            if op in {":-", "-"} and not got:
                return arg
            return got

        return re.sub(r"\$\{(\w+)(:\?|:-|-)?([^}]*)\}", one, value)

    return dotenv | {k: interpolate(str(v)) for k, v in fixed.items()}


@pytest.mark.parametrize("email", ["smtp", "none"])
def test_the_written_file_passes_the_production_checks(tmp_path, monkeypatch, email):
    from app.config import Settings

    flags = FLAGS if email == "smtp" else [*FLAGS[:8], "--no-email"]
    monkeypatch.setenv("DM_SMTP_PASSWORD", "smtp-pass-123")
    assert _write(tmp_path, monkeypatch, flags) == 0
    env = _compose_env(_values((tmp_path / ".env").read_text()))
    for name in [k for k in os.environ if k.startswith("DM_")]:
        monkeypatch.delenv(name)
    for name, value in env.items():
        if name.startswith("DM_"):
            monkeypatch.setenv(name, value)
    settings = Settings(_env_file=None)
    settings.validate_for_production()
    assert settings.account_policy_controller == "The Marshall family"
    assert env["COMPOSE_FILE"] == "compose.selfhost.yml"
    if email == "none":
        assert env["DM_SIGNUP_MODE"] == "invite"
    else:
        assert env["DM_SMTP_PASSWORD"] == "smtp-pass-123"


def test_a_second_run_leaves_the_first_file_alone(tmp_path, monkeypatch, capsys):
    assert _write(tmp_path, monkeypatch, [*FLAGS[:8], "--no-email"]) == 0
    first = (tmp_path / ".env").read_bytes()
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    assert _write(tmp_path, monkeypatch, [*FLAGS[:8], "--no-email"]) == 1
    assert (tmp_path / ".env").read_bytes() == first
    assert "already exists; nothing written" in capsys.readouterr().err


def test_no_secret_is_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DM_SMTP_PASSWORD", "smtp-pass-123")
    monkeypatch.setattr(make_env, "send_test_email", lambda settings, to: None)
    assert _write(tmp_path, monkeypatch, [*FLAGS, "--test-email", "me@example.org"]) == 0
    out = capsys.readouterr()
    printed = out.out + out.err
    values = _values((tmp_path / ".env").read_text())
    for name in (*SECRETS, "DM_SMTP_PASSWORD", "DM_AUTH_DEPLOYMENT_EPOCH"):
        assert values[name] not in printed, name
    assert "Sent a test email to me@example.org." in printed
    assert "bootstrap-owner" in printed


def test_without_a_terminal_a_missing_answer_is_named(tmp_path, monkeypatch, capsys):
    assert _write(tmp_path, monkeypatch, ["--app-host", "app.example.org"]) == 2
    err = capsys.readouterr().err
    assert "--admin-host is required" in err
    assert "--controller is required" in err
    assert "--private-address (or --internet" in err
    assert "--smtp-host (or --no-email) is required" in err
    assert not (tmp_path / ".env").exists()


def test_the_server_is_private_unless_the_internet_is_chosen(tmp_path, monkeypatch, capsys):
    base = [*FLAGS[:6], "--no-email"]
    for address in ("", "0.0.0.0", "203.0.113.7", "::", "home", "100.128.0.1"):  # noqa: S104
        assert _write(tmp_path, monkeypatch, [*base, "--private-address", address]) == 2, address
        assert not (tmp_path / ".env").exists()
    both = [*base, "--private-address", "10.0.0.5", "--internet"]
    assert _write(tmp_path, monkeypatch, both) == 2

    assert _write(tmp_path, monkeypatch, [*base, "--private-address", "100.64.0.9"]) == 0
    values = _values((tmp_path / ".env").read_text())
    assert values["DM_EDGE_BIND"] == "100.64.0.9"
    assert "DM_ADMIN_BIND" not in values  # the operator console stays on 127.0.0.1
    assert values["DM_EDGE_GLOBAL_OPTIONS"] == "local_certs"
    assert "strongly advise against" not in capsys.readouterr().out

    (tmp_path / ".env").unlink()
    assert _write(tmp_path, monkeypatch, [*base, "--internet"]) == 0
    values = _values((tmp_path / ".env").read_text())
    assert not {"DM_EDGE_BIND", "DM_ADMIN_BIND", "DM_EDGE_GLOBAL_OPTIONS"} & values.keys()
    assert "strongly advise against" in capsys.readouterr().out


def test_bad_answers_are_refused(tmp_path, monkeypatch, capsys):
    flags = ["--app-host", "https://app", "--admin-host", "https://app", "--controller", "x"]
    assert _write(tmp_path, monkeypatch, [*flags, "--no-email", "--terms-url", "http://t"]) == 2
    err = capsys.readouterr().err
    assert "--app-host must be a host name" in err
    assert "--app-host and --admin-host must differ" in err
    assert "--terms-url must start with https://" in err


def test_a_terminal_is_asked_for_what_is_missing(tmp_path, monkeypatch):
    replies = iter(
        ["app.example.org", "", "192.168.1.20", "Us", "https://example.org/terms", "", ""]
    )
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))
    assert _write(tmp_path, monkeypatch, [], interactive=True) == 0
    values = _values((tmp_path / ".env").read_text())
    assert values["DM_ADMIN_HOST"] == "admin.example.org"  # the offered default
    assert values["DM_ACCOUNT_TERMS_URL"] == "https://example.org/terms"
    assert values["DM_SIGNUP_MODE"] == "invite"  # no SMTP server given


def test_a_failed_test_email_names_only_the_error(monkeypatch):
    class Refusing:
        def __init__(self, *a, **k):
            raise ConnectionRefusedError("smtp-pass-123")

    monkeypatch.setattr(make_env.smtplib, "SMTP", Refusing)
    settings = {
        "DM_EMAIL_FROM": "a@example.org",
        "DM_SMTP_HOST": "smtp.example.org",
        "DM_SMTP_PORT": "587",
        "DM_SMTP_USE_TLS": "true",
        "DM_SMTP_USERNAME": "u",
        "DM_SMTP_PASSWORD": "smtp-pass-123",
    }
    assert make_env.send_test_email(settings, "me@example.org") == "ConnectionRefusedError"


def test_set_value_replaces_uncomments_or_appends():
    text = "A=1\n# B=2\n"
    text = make_env.set_value(text, "A", "x")
    text = make_env.set_value(text, "B", "y")
    text = make_env.set_value(text, "C", "z")
    assert text == "A=x\nB=y\nC=z\n"


def test_values_compose_would_change_are_quoted(tmp_path, monkeypatch):
    monkeypatch.setenv("DM_SMTP_PASSWORD", "pa$$w0rd #1")
    flags = [*FLAGS, "--controller", "Clinic #2 $HOME"]
    assert _write(tmp_path, monkeypatch, flags) == 0
    text = (tmp_path / ".env").read_text()
    assert "\nDM_SMTP_PASSWORD='pa$$w0rd #1'\n" in text
    assert "\nDM_ACCOUNT_POLICY_CONTROLLER='Clinic #2 $HOME'\n" in text
    assert "\nDM_APP_HOST=app.example.org\n" in text


def test_host_names_are_written_in_lower_case(tmp_path, monkeypatch):
    flags = ["--app-host", "App.Example.org", "--admin-host", "APP.example.org", "--internet"]
    assert _write(tmp_path, monkeypatch, [*flags, "--controller", "x", "--no-email"]) == 2
    flags[3] = "Admin.Example.org"
    assert _write(tmp_path, monkeypatch, [*flags, "--controller", "x", "--no-email"]) == 0
    values = _values((tmp_path / ".env").read_text())
    assert (values["DM_APP_HOST"], values["DM_ADMIN_HOST"]) == (
        "app.example.org",
        "admin.example.org",
    )


def test_a_user_without_a_password_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DM_SMTP_PASSWORD", raising=False)
    assert _write(tmp_path, monkeypatch, FLAGS) == 2
    assert "set DM_SMTP_PASSWORD" in capsys.readouterr().err


def test_an_answer_with_a_quote_is_refused(tmp_path, monkeypatch, capsys):
    assert _write(tmp_path, monkeypatch, [*FLAGS, "--controller", "O'Neill", "--no-email"]) == 2
    assert "single quote" in capsys.readouterr().err


def test_the_test_email_connects_the_way_the_server_does(monkeypatch):
    calls = []

    class Smtp:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, *, context):
            calls.append(("starttls", context.verify_mode == make_env.ssl.CERT_REQUIRED))

        def login(self, user, password):
            calls.append(("login", user))

        def send_message(self, message):
            calls.append(("send", message["To"]))

    monkeypatch.setattr(make_env.smtplib, "SMTP", Smtp)
    settings = {
        "DM_EMAIL_FROM": "a@example.org",
        "DM_SMTP_HOST": "smtp.example.org",
        "DM_SMTP_PORT": "465",
        "DM_SMTP_USE_TLS": "true",
        "DM_SMTP_USERNAME": "u",
        "DM_SMTP_PASSWORD": "p",
    }
    assert make_env.send_test_email(settings, "me@example.org") is None
    assert calls == [
        ("connect", "smtp.example.org", 465),
        ("starttls", True),
        ("login", "u"),
        ("send", "me@example.org"),
    ]
