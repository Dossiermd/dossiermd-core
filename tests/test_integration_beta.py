from dataclasses import replace
from uuid import uuid4

import pytest

import app.api.admin as admin_api
from app.api.integrations import _out
from app.models.integration import Integration
from app.services import integration_registry as registry

BETA_KEYS = {"withings", "dexcom", "oura", "fitbit", "strava", "polar"}


def test_registry_beta_membership_and_safe_default():
    assert {d.key for d in registry.INTEGRATIONS if d.beta} == BETA_KEYS
    assert registry.IntegrationDef("example", "Example", "platform", "Example", ()).beta is False
    for defn in registry.INTEGRATIONS:
        assert defn.beta is (defn.key in BETA_KEYS)
    assert registry.get_integration("libreview").beta is False
    assert registry.get_integration("polar").offer_default is False


@pytest.mark.parametrize("provider", [d.key for d in registry.INTEGRATIONS] + ["unknown"])
@pytest.mark.parametrize("status", ["active", "error", "disabled"])
def test_patient_projection_uses_registry_not_connection_state(provider, status):
    row = Integration(
        id=uuid4(),
        family_id=uuid4(),
        member_id=uuid4(),
        provider=provider,
        status=status,
        region=None,
        last_synced_at=None,
        last_error=None,
        reading_count=0,
    )
    body = _out(row, "Jane").model_dump(mode="json")
    assert body["beta"] is (provider in BETA_KEYS and not registry.is_switched_off(provider))
    # A switched-off connector (Strava) reads as stopped whatever its stored status.
    assert body["status"] == ("discontinued" if provider == "strava" else status)
    assert "credentials_ciphertext" not in body


@pytest.mark.parametrize("defn", registry.INTEGRATIONS, ids=lambda d: d.key)
def test_admin_projection_uses_registry_even_without_config(defn, monkeypatch):
    monkeypatch.setattr(admin_api, "integration_configured", lambda d: False)
    body = admin_api._integration_out(defn, None).model_dump(mode="json")
    assert body["beta"] is (defn.key in BETA_KEYS)
    assert body["configured"] is False
    assert body["default_enabled"] is defn.offer_default


def test_validation_flip_changes_existing_grant_on_next_projection(monkeypatch):
    defn = registry.get_integration("withings")
    assert defn is not None
    row = Integration(
        id=uuid4(),
        family_id=uuid4(),
        member_id=uuid4(),
        provider="withings",
        status="active",
        reading_count=7,
    )
    assert _out(row, None).beta is True
    validated = replace(defn, beta=False)
    monkeypatch.setitem(registry._BY_KEY, "withings", validated)
    monkeypatch.setattr(admin_api, "integration_configured", lambda d: False)
    assert _out(row, None).beta is False
    assert admin_api._integration_out(validated, None).beta is False


def test_oura_registry_description_names_imported_main_nights_and_workouts():
    entry = registry.get_integration("oura")
    assert entry is not None
    assert "Main-night sleep with stages and workouts" in entry.description
    assert entry.beta is True
    assert entry.platforms == ("web", "android")
    assert entry.provider == "oura"
    assert entry.available is True
    assert entry.offer_default is True
