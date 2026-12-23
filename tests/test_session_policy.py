"""Session deadlines, and the auth configuration production refuses."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.models.auth_session import AuthSession
from app.security import tokens
from app.services import sessions


@pytest.mark.parametrize("realm", ["user", "admin"])
def test_policy_and_access_cap_use_realm_and_original_deadlines(token_settings, monkeypatch, realm):
    monkeypatch.setattr(sessions, "get_settings", lambda: token_settings)
    policy = sessions.session_policy(token_settings, realm)
    assert (policy.region, policy.deployment_epoch) == ("eu", token_settings.auth_deployment_epoch)
    assert policy.access_seconds == (900 if realm == "user" else 300)
    assert policy.idle_seconds == (2592000 if realm == "user" else 1800)
    assert policy.absolute_seconds == (7776000 if realm == "user" else 28800)
    now = datetime.now(UTC).replace(microsecond=0)
    row = AuthSession(
        id=uuid4(),
        realm=realm,
        user_id=uuid4() if realm == "user" else None,
        admin_user_id=uuid4() if realm == "admin" else None,
        device_id=uuid4() if realm == "user" else None,
        device_epoch=3 if realm == "user" else None,
        token_version=4,
        issuer=policy.issuer,
        audience=policy.audience,
        deployment_epoch=policy.deployment_epoch,
        revoked_at=None,
        idle_expires_at=now + timedelta(seconds=1000),
        absolute_expires_at=now + timedelta(seconds=2000),
    )
    for idle, absolute, expected in [
        (1000, 2000, policy.access_seconds),
        (10, 20, 10),
        (20, 10, 10),
    ]:
        row.idle_expires_at = now + timedelta(seconds=idle)
        row.absolute_expires_at = now + timedelta(seconds=absolute)
        data = tokens.decode_token(
            sessions.access_for_session(row, now=now), expected_type="access", expected_realm=realm
        )
        assert data["exp"] == int(now.timestamp()) + expected
        assert data["sid"] == str(row.id) and data["tv"] == 4
    for attr, bad in [
        ("revoked_at", now),
        ("deployment_epoch", uuid4()),
        ("issuer", "foreign"),
        ("audience", "foreign"),
        ("idle_expires_at", now),
        ("absolute_expires_at", now),
    ]:
        old = getattr(row, attr)
        setattr(row, attr, bad)
        with pytest.raises(ValueError):
            sessions.access_for_session(row, now=now)
        setattr(row, attr, old)


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize(
    "field,bad",
    [
        ("auth_region", "development"),
        ("auth_region", "*"),
        ("auth_deployment_epoch", "00000000-0000-0000-0000-000000000001"),
        ("auth_deployment_epoch", "00000000-0000-0000-0000-000000000000"),
        ("auth_user_issuer", "http://example.test"),
        ("auth_admin_issuer", "https://user:pass@example.test"),
        ("auth_user_issuer", "https://example.test/?query=1"),
        ("auth_user_issuer", "https://example.test/#fragment"),
        ("auth_user_issuer", "https://*.example.test"),
        ("auth_user_issuer", "https://@example.test"),
        ("auth_user_audience", "dossiermd:development:user"),
        ("auth_admin_audience", "dossiermd:development:admin"),
        ("auth_user_audience", "*"),
        ("auth_admin_audience", "dossiermd:eu:user"),
        ("session_idle_ttl_seconds", 0),
        ("session_absolute_ttl_seconds", -1),
        ("admin_access_token_ttl_seconds", 0),
        ("admin_session_idle_ttl_seconds", 0),
        ("admin_session_absolute_ttl_seconds", 1),
        # The operator ceilings.
        ("admin_access_token_ttl_seconds", 301),
        ("admin_session_idle_ttl_seconds", 1801),
        ("admin_session_absolute_ttl_seconds", 28801),
        ("access_token_ttl_seconds", 901),
    ],
)
def test_production_refuses_unsafe_auth_configuration(token_settings, environment, field, bad):
    from app.config import Settings

    values = token_settings.model_dump() | dict(
        environment=environment,
        signup_mode="invite",
        database_url="postgresql+asyncpg://dossiermd:test-db-password@db:5432/dossiermd",
        client_ip_mode="direct",
        browser_user_origins=["https://app.eu.example.org"],
        browser_admin_origins=["https://admin.eu.example.org"],
        admin_console_origin="https://admin.eu.example.org",
        cors_origins=["https://app.eu.example.org", "https://admin.eu.example.org"],
        email_backend="smtp",
        smtp_host="smtp.example.test",
        kms_backend="service",
        kms_service_token="t" * 40,
        tno_mode="enforce",
        master_key="",
        auto_create_schema=False,
        web_base_url="https://app.example.test",
        webauthn_rp_id="example.test",
        webauthn_origins="https://app.example.test",
    )
    Settings(_env_file=None, **values).validate_for_production()
    values[field] = bad
    with pytest.raises((ValueError, RuntimeError)):
        Settings(_env_file=None, **values).validate_for_production()


def test_production_requires_explicit_namespace():
    from app.config import Settings

    with pytest.raises(RuntimeError, match="DM_AUTH_"):
        Settings(_env_file=None, environment="production").validate_for_production()
