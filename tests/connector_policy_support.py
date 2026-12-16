"""Explicit configured-provider metadata for existing connector execution controls."""

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.services.oauth_health import PROVIDERS


@pytest.fixture(autouse=True)
def configured_connectors(monkeypatch):
    settings = get_settings()
    for provider in PROVIDERS:
        monkeypatch.setattr(settings, f"{provider}_client_id", "synthetic-client")
        monkeypatch.setattr(settings, f"{provider}_client_secret", SecretStr("synthetic-secret"))
