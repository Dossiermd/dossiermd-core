"""Explicit fictional installation namespace for otherwise-secure Settings fixtures."""

from uuid import UUID

import pytest

from app.config import Settings
from app.security import tokens

AUTH_SETTINGS = dict(
    auth_deployment_epoch="a7b64058-6de2-46cd-983e-918f2af00b97",
    auth_region="test-installation",
    browser_user_origins=["https://app.example.com"],
    browser_admin_origins=["https://admin.example.com"],
    admin_console_origin="https://admin.example.com",
    cors_origins=["https://app.example.com", "https://admin.example.com"],
    auth_user_issuer="https://app.example.com",
    auth_admin_issuer="https://admin.example.com",
    auth_user_audience="dossiermd:test-installation:user",
    auth_admin_audience="dossiermd:test-installation:admin",
    session_mode="enforce",
    # Production refuses the development database password.
    database_url="postgresql+asyncpg://dossiermd:test-db-password@db:5432/dossiermd",
    # The test env switches verification off; production refuses that with open sign-up.
    signup_mode="invite",
)


EPOCHS = {
    "eu": UUID("3a52aaf6-a354-407e-9bc5-f6df06501851"),
    "us": UUID("75abc290-11bf-445d-b6b0-e77327cbdc78"),
}


@pytest.fixture
def token_settings(monkeypatch):
    settings = Settings(
        _env_file=None,
        jwt_secret="fictional-common-regional-test-signing-key-32-bytes",
        session_mode="prepare",
        auth_region="eu",
        auth_deployment_epoch=EPOCHS["eu"],
        auth_user_issuer="https://app.eu.example.org",
        auth_admin_issuer="https://admin.eu.example.org",
        auth_user_audience="dossiermd:eu:user",
        auth_admin_audience="dossiermd:eu:admin",
    )
    monkeypatch.setattr(tokens, "get_settings", lambda: settings)
    return settings
