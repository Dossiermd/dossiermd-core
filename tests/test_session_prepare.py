"""Installed-client HTTP shapes and the dormant policy/access bridge."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app import db
from app.config import get_settings
from app.models.auth_session import AuthSession, RefreshCredential
from app.security import tokens
from app.services import sessions
from tests.account_acceptance import valid_acceptance
from tests.test_session_tokens import sign


@pytest.fixture(autouse=True)
def forbid_opaque_issuance(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("prepare HTTP must not create an opaque session")

    monkeypatch.setattr(sessions, "create_session", forbidden)


def historical(raw, kind):
    data = tokens.decode_token(raw, expected_type=kind)
    for claim in ("iss", "aud", "av", "realm", "sid", "did", "de"):
        data.pop(claim, None)
    return sign(get_settings(), data)


async def test_old_access_and_refresh_body_keep_working(client):
    result = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "prepare@example.com",
            "password": "correct horse battery staple",
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
        headers={"Host": "attacker.invalid", "X-Device-Id": "prepare-device-0001"},
    )
    assert result.status_code == 201
    pair = result.json()
    for kind in ("access", "refresh"):
        new = tokens.decode_token(pair[f"{kind}_token"], expected_type=kind)
        assert new["did"] and new["de"] == 0
    access = historical(pair["access_token"], "access")
    assert (
        await client.get("/me", headers={"Authorization": f"Bearer {access}"})
    ).status_code == 200
    result = await client.post(
        "/auth/refresh", json={"refresh_token": historical(pair["refresh_token"], "refresh")}
    )
    assert result.status_code == 200
    assert set(result.json()) == {"access_token", "refresh_token", "token_type"}
    for kind in ("access", "refresh"):
        data = tokens.decode_token(result.json()[f"{kind}_token"], expected_type=kind)
        assert data["iss"] == get_settings().auth_user_issuer
        assert "sid" not in data and "aud" not in data
    assert not result.cookies
    async with db.SessionLocal() as session:
        for model in (AuthSession, RefreshCredential):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("claim,bad", [("iss", "https://app.us.example.org"), ("de", True)])
async def test_wrong_regional_or_malformed_refresh_never_touches_device(
    client, monkeypatch, claim, bad
):
    from app.services import security_alerts

    response = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "untouched@example.com",
            "password": "correct horse battery staple",
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
        headers={"X-Device-Id": "untouched-device-0001"},
    )
    assert response.status_code == 201
    data = tokens.decode_token(response.json()["refresh_token"], expected_type="refresh")
    data[claim] = bad

    async def forbidden(*args, **kwargs):
        raise AssertionError("invalid refresh must not stamp its device")

    monkeypatch.setattr(security_alerts, "touch_device_on_refresh", forbidden)
    result = await client.post("/auth/refresh", json={"refresh_token": sign(get_settings(), data)})
    assert result.status_code == 401
    assert result.json()["detail"]["code"] == "invalid"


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
        ("refresh_token_ttl_seconds", 0),
    ],
)
def test_production_refuses_unsafe_auth_configuration(token_settings, environment, field, bad):
    from app.config import Settings

    values = token_settings.model_dump() | dict(
        environment=environment,
        session_mode="enforce",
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


def test_production_requires_explicit_namespace_and_aware_legacy_deadline():
    from app.config import Settings

    with pytest.raises(RuntimeError, match="DM_AUTH_"):
        Settings(_env_file=None, environment="production").validate_for_production()
    for deadline in ("not-a-date", "2026-10-01T00:00:00"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, legacy_refresh_until=deadline)
    assert Settings(_env_file=None).legacy_refresh_until is None
    assert Settings(
        _env_file=None,
        legacy_issuance_cutoff="2019-12-15T00:00:00Z",
        legacy_refresh_until="2020-01-01T00:00:00Z",
    ).legacy_refresh_until
    # A deadline without its cutoff is a partial window.
    with pytest.raises(ValueError, match="requires DM_LEGACY_ISSUANCE_CUTOFF"):
        Settings(_env_file=None, legacy_refresh_until="2020-01-01T00:00:00Z")
