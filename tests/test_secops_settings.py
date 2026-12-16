"""DM_SECOPS_* settings: off by default, strict at construction, safe at the production gate."""

import os
import secrets
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.auth_settings import AUTH_SETTINGS

_REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("DM_"):
            monkeypatch.delenv(name)


def production_settings(**overrides):
    return Settings(
        _env_file=None,
        **{
            **AUTH_SETTINGS,
            "environment": "production",
            "client_ip_mode": "direct",
            "jwt_secret": secrets.token_urlsafe(48),
            "kms_backend": "service",
            "tno_mode": "enforce",
            "kms_service_url": "http://kms:8002",
            "kms_service_token": secrets.token_urlsafe(48),
            "master_key": "",
            "auto_create_schema": False,
            "web_base_url": "https://app.example.com",
            "email_backend": "smtp",
            "smtp_host": "smtp.internal",
            "webauthn_rp_id": "example.com",
            "webauthn_origins": "https://app.example.com",
        }
        | overrides,
    )


def test_secops_defaults_are_off():
    settings = Settings(_env_file=None)
    assert settings.secops_enabled is False
    assert settings.secops_feeds == []
    assert settings.secops_alert_emails == []
    assert settings.secops_webhook_url.get_secret_value() == ""
    assert settings.secops_webhook_secret.get_secret_value() == ""
    assert settings.secops_heartbeat_url.get_secret_value() == ""
    assert settings.secops_backup_role == ""
    assert settings.secops_backup_window == ""
    assert settings.secops_db_expected_apps == []


def test_comma_lists_split_and_casefold(monkeypatch):
    monkeypatch.setenv("DM_SECOPS_ALERT_EMAILS", "A@x.test, b@x.test")
    monkeypatch.setenv("DM_SECOPS_FEEDS", "feodo,tor")
    monkeypatch.setenv("DM_SECOPS_DB_EXPECTED_APPS", "dossiermd-api, psql,")
    settings = Settings(_env_file=None)
    assert settings.secops_alert_emails == ["a@x.test", "b@x.test"]
    assert settings.secops_feeds == ["feodo", "tor"]
    assert settings.secops_db_expected_apps == ["dossiermd-api", "psql"]


def test_a_list_of_emails_is_casefolded_too():
    assert Settings(_env_file=None, secops_alert_emails=["A@X.test"]).secops_alert_emails == [
        "a@x.test"
    ]


def test_a_tagged_alert_address_on_a_subdomain_is_accepted(monkeypatch):
    monkeypatch.setenv("DM_SECOPS_ALERT_EMAILS", "ops+alerts@sec.x.test,oncall@localhost")
    assert Settings(_env_file=None).secops_alert_emails == [
        "ops+alerts@sec.x.test",
        "oncall@localhost",
    ]


@pytest.mark.parametrize(
    "raw",
    [
        '["Ops@x.test"]',
        "ops@x.test;sec@x.test, not-an-email",
        "not-an-email",
        "@x.test",
        "ops@",
        "ops@x@x.test",
        "ops@x.test sec@x.test",
        "Ops <ops@x.test>",
        "'ops@x.test'",
        '"ops@x.test"',
        "(ops@x.test)",
        "ops@x.test\nbcc:sec@x.test",
    ],
)
def test_a_malformed_alert_email_is_refused_without_echoing_it(monkeypatch, raw):
    monkeypatch.setenv("DM_SECOPS_ALERT_EMAILS", raw)
    with pytest.raises(ValidationError, match="DM_SECOPS_ALERT_EMAILS") as refused:
        Settings(_env_file=None)
    message = str(refused.value).casefold()
    assert raw.casefold() not in message
    assert "x.test" not in message


def test_a_malformed_alert_email_in_a_list_is_refused():
    with pytest.raises(ValidationError, match="DM_SECOPS_ALERT_EMAILS"):
        Settings(_env_file=None, secops_alert_emails=["ops@x.test", ""])


@pytest.mark.parametrize("name", ["DM_SECOPS_ALERT_EMAILS", "DM_SECOPS_FEEDS"])
def test_a_blank_list_env_is_empty(monkeypatch, name):
    monkeypatch.setenv(name, "")
    settings = Settings(_env_file=None)
    assert settings.secops_alert_emails == []
    assert settings.secops_feeds == []


def test_every_feed_name_is_accepted():
    settings = Settings(_env_file=None, secops_feeds=["feodo", "drop", "tor"])
    assert settings.secops_feeds == ["feodo", "drop", "tor"]


def test_tag_feeds_need_tor(monkeypatch):
    for value in ("drop", "feodo", "feodo,drop"):
        monkeypatch.setenv("DM_SECOPS_FEEDS", value)
        with pytest.raises(ValidationError, match="DM_SECOPS_FEEDS needs tor"):
            Settings(_env_file=None)

    for value, feeds in (("tor", ["tor"]), ("tor,drop", ["tor", "drop"]), ("", [])):
        monkeypatch.setenv("DM_SECOPS_FEEDS", value)
        assert Settings(_env_file=None).secops_feeds == feeds


def test_unknown_feed_is_refused():
    with pytest.raises(ValidationError, match="DM_SECOPS_FEEDS"):
        Settings(_env_file=None, secops_feeds=["nope"])


def test_an_unknown_feed_in_the_env_is_refused(monkeypatch):
    monkeypatch.setenv("DM_SECOPS_FEEDS", "feodo,nope")
    with pytest.raises(ValidationError, match="DM_SECOPS_FEEDS"):
        Settings(_env_file=None)


@pytest.mark.parametrize("window", ["", "01:00-03:30", "23:00-01:15", "00:00-23:59"])
def test_backup_window_shape(window):
    assert Settings(_env_file=None, secops_backup_window=window).secops_backup_window == window


@pytest.mark.parametrize(
    "window",
    ["1am", "01:00", "1:00-3:30", "24:00-01:00", "01:60-02:00", "01:00-03:30x", "٠١:٠٠-٠٣:٣٠"],
)
def test_a_malformed_backup_window_is_refused(window):
    with pytest.raises(ValidationError, match="DM_SECOPS_BACKUP_WINDOW"):
        Settings(_env_file=None, secops_backup_window=window)


def test_production_refuses_webhook_without_secret():
    settings = production_settings(secops_webhook_url="https://hooks.example.test/secops")
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_SECRET"):
        settings.validate_for_production()


def test_staging_refuses_webhook_without_secret():
    settings = production_settings(
        environment="staging", secops_webhook_url="https://hooks.example.test/secops"
    )
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_SECRET"):
        settings.validate_for_production()


def test_production_refuses_a_webhook_secret_under_32_bytes():
    settings = production_settings(
        secops_webhook_url="https://hooks.example.test/secops", secops_webhook_secret="s" * 31
    )
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_SECRET"):
        settings.validate_for_production()


@pytest.mark.parametrize("secret", [" " * 32, "\t" * 32, " " * 31 + "s"])
def test_production_refuses_a_blank_webhook_secret(secret):
    settings = production_settings(
        secops_webhook_url="https://hooks.example.test/secops", secops_webhook_secret=secret
    )
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_SECRET"):
        settings.validate_for_production()


_BROKEN_HTTPS_URLS = [
    "https://",
    "https:///ping",
    "https://u:p@h.test/x",
    "https://u@h.test/x",
    "https://@h.test/x",
    "https://[h.test/x",
    "https://h.test:99999/x",
    "https://h.test:port/x",
    "https://h.test:0/x",
]


@pytest.mark.parametrize("url", _BROKEN_HTTPS_URLS)
def test_production_refuses_a_webhook_url_that_can_never_work(url):
    settings = production_settings(secops_webhook_url=url, secops_webhook_secret="s" * 32)
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_URL") as refused:
        settings.validate_for_production()
    assert "h.test" not in str(refused.value)


@pytest.mark.parametrize("url", _BROKEN_HTTPS_URLS)
def test_production_refuses_a_heartbeat_url_that_can_never_work(url):
    settings = production_settings(secops_heartbeat_url=url)
    with pytest.raises(RuntimeError, match="DM_SECOPS_HEARTBEAT_URL") as refused:
        settings.validate_for_production()
    assert "h.test" not in str(refused.value)


def test_production_accepts_a_url_with_a_port_and_a_query():
    production_settings(
        secops_webhook_url="https://hooks.example.test:8443/secops?channel=a",
        secops_webhook_secret="s" * 32,
        secops_heartbeat_url="HTTPS://hc.example.test:8443/ping",
    ).validate_for_production()


def test_production_refuses_a_plaintext_webhook():
    settings = production_settings(
        secops_webhook_url="http://hooks.example.test/secops", secops_webhook_secret="s" * 32
    )
    with pytest.raises(RuntimeError, match="DM_SECOPS_WEBHOOK_URL"):
        settings.validate_for_production()


def test_production_refuses_a_plaintext_heartbeat():
    settings = production_settings(secops_heartbeat_url="http://hc.example.test/ping")
    with pytest.raises(RuntimeError, match="DM_SECOPS_HEARTBEAT_URL"):
        settings.validate_for_production()


def test_production_accepts_a_signed_https_webhook_and_heartbeat():
    production_settings(
        secops_webhook_url="https://hooks.example.test/secops",
        secops_webhook_secret="s" * 32,
        secops_heartbeat_url="https://hc.example.test/ping",
    ).validate_for_production()


def test_production_accepts_no_off_host_delivery():
    production_settings().validate_for_production()


def test_only_the_development_env_file_turns_secops_on():
    example, dev = _REPO / ".env.example", _REPO / ".env.dev.example"
    assert Settings(_env_file=str(example)).secops_enabled is False
    assert Settings(_env_file=(str(example), str(dev))).secops_enabled is True
    assert "SECOPS" not in (_REPO / "docker-compose.yml").read_text()


def test_every_secops_setting_is_documented_for_self_hosters():
    example = (_REPO / ".env.example").read_text()
    names = [name for name in Settings.model_fields if name.startswith("secops_")]
    assert len(names) == 9
    for name in names:
        # Commented out: a self-hoster who copies the file gets the off state.
        assert f"# DM_{name.upper()}=" in example
        assert f"\nDM_{name.upper()}=" not in example


def test_capability_urls_never_appear_in_repr() -> None:
    settings = Settings(
        secops_webhook_url="https://hooks.example.test/T/B/sentinel-webhook-7f3a",
        secops_heartbeat_url="https://hc.example.test/ping/sentinel-heartbeat-7f3a",
    )
    assert "sentinel-webhook-7f3a" not in repr(settings)
    assert "sentinel-heartbeat-7f3a" not in repr(settings)
