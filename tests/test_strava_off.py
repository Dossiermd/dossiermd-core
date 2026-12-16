"""Strava is switched off in code.

Strava's API limits are app-wide (1,000 reads/day) and an app needs Strava's review to
connect more than ten athletes, so the connector is unavailable: no client offers it, no
one can connect it, and no existing connection syncs. The connector code stays so it can
be switched back on. These tests pin every arm of "off" regardless of any operator flag row.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

import app.services.oauth_health as oh
from app.models.integration import Integration
from app.models.user import User
from app.services.integration_registry import get_integration, integration_enabled_for
from tests.test_admin_integrations import _auth, _patient
from tests.test_oauth_sync import _creator_user_id


def test_strava_is_registered_but_unavailable() -> None:
    strava = get_integration("strava")
    assert strava is not None
    assert strava.available is False


@pytest.mark.asyncio
async def test_an_enabled_flag_row_cannot_offer_strava(client, monkeypatch):
    monkeypatch.setattr(
        oh, "_credentials", lambda p: ("id", "secret") if p == "strava" else (None, None)
    )
    token, uid, unit_id, self_id = await _patient(client, "strava-off@example.com")
    # A flag created before the switch-off says Strava is on for everyone.
    import app.db as _appdb
    from app.models.feature_flag import FeatureFlag

    async with _appdb.SessionLocal() as session:
        session.add(FeatureFlag(key="integration_strava", default_enabled=True, rules={}))
        await session.commit()

    flags = (
        await client.get("/feature-flags", params={"family_id": unit_id}, headers=_auth(token))
    ).json()
    assert flags["integration_strava"] is False

    async with _appdb.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(uid))
        assert user is not None
        assert (
            await integration_enabled_for(session, "strava", user, family_id=uuid.UUID(unit_id))
            is False
        )

    authorize = await client.get(
        f"/families/{unit_id}/integrations/oauth/strava/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert authorize.status_code == 404, authorize.text
    complete = await client.post(
        f"/families/{unit_id}/integrations/oauth/strava/complete",
        json={"member_id": self_id, "code": "c", "state": "s"},
        headers=_auth(token),
    )
    assert complete.status_code == 404, complete.text


async def _strava_row(unit: str, member: str) -> uuid.UUID:
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        row = Integration(
            connected_by_user_id=await _creator_user_id(uuid.UUID(unit), session=session),
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="strava",
            status="active",
            credentials_ciphertext=b"strava-off-test-fixture",
        )
        session.add(row)
        await session.commit()
        return row.id


@pytest.mark.asyncio
async def test_an_existing_strava_connection_never_syncs(client, monkeypatch):
    import app.db as _appdb
    from app.api import integrations as api
    from app.worker import main as worker

    token, _uid, unit_id, self_id = await _patient(client, "strava-nosync@example.com")
    row_id = await _strava_row(unit_id, self_id)
    sync = AsyncMock(return_value=0)
    monkeypatch.setattr(worker, "SessionLocal", _appdb.SessionLocal)
    monkeypatch.setattr(worker, "provider_enabled", lambda provider: True)
    monkeypatch.setattr(worker, "sync_integration", sync)
    monkeypatch.setattr(api, "sync_integration", sync)

    assert await worker.sync_one_integration({}, str(row_id)) == 0
    manual = await client.post(
        f"/families/{unit_id}/integrations/{row_id}/sync", headers=_auth(token)
    )
    assert manual.status_code == 409, manual.text
    assert sync.await_count == 0

    # The connection can still be removed; workouts already imported are separate rows.
    removed = await client.delete(
        f"/families/{unit_id}/integrations/{row_id}", headers=_auth(token)
    )
    assert removed.status_code == 204, removed.text


async def test_retirement_takes_family_lock_before_grant_row(client, monkeypatch):
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app import db
    from app.worker import main as worker
    from tests.test_oauth_sync import _make_integration

    _, _, unit, member = await _patient(client, "strava-lock-order@example.com")
    await _make_integration(
        unit,
        member,
        {"access_token": "Synthetic token"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    observed = []

    def check(state):
        if getattr(state.statement, "_for_update_arg", None) is None:
            return
        if any(d.get("entity") is Integration for d in state.statement.column_descriptions):
            assert uuid.UUID(unit) in state.session.info.get("family_crypto_locks", {})
            observed.append(True)

    event.listen(Session, "do_orm_execute", check)
    try:
        assert await worker.retire_switched_off_integrations({}) == 1
    finally:
        event.remove(Session, "do_orm_execute", check)
    assert observed


@pytest.mark.asyncio
async def test_connecting_strava_is_404_even_without_server_credentials(client, monkeypatch):
    """The switched-off gate runs before the credentials check, so a server
    without Strava keys answers 404 (looks absent), never 403 (which ends a mobile session)."""
    monkeypatch.setattr(oh, "_credentials", lambda p: (None, None))
    token, _uid, unit_id, self_id = await _patient(client, "strava-nocreds@example.com")
    authorize = await client.get(
        f"/families/{unit_id}/integrations/oauth/strava/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert authorize.status_code == 404, authorize.text
    complete = await client.post(
        f"/families/{unit_id}/integrations/oauth/strava/complete",
        json={"member_id": self_id, "code": "c", "state": "s"},
        headers=_auth(token),
    )
    assert complete.status_code == 404, complete.text


@pytest.mark.asyncio
async def test_a_restored_active_strava_row_still_reads_as_stopped(client):
    """A backup restored after that migration brings the row back `active`;
    every client must still see it stopped, with no sync offered."""
    token, _uid, unit_id, self_id = await _patient(client, "strava-restored@example.com")
    await _strava_row(unit_id, self_id)
    rows = (await client.get(f"/families/{unit_id}/integrations", headers=_auth(token))).json()
    (row,) = [r for r in rows if r["provider"] == "strava"]
    assert row["status"] == oh.STATUS_DISCONTINUED
    assert row["last_error"] == oh.STRAVA_DISCONTINUED_MESSAGE
    assert row["beta"] is False


async def test_direct_dispatch_refuses_strava_before_opening_credentials(client, monkeypatch):
    import app.db as db
    from app.security.principal import Principal
    from app.services.integrations import sync_integration

    _, _, unit, member = await _patient(client, "strava-direct@example.com")
    iid = await _strava_row(unit, member)
    decrypt = AsyncMock(side_effect=AssertionError("must not decrypt"))
    network = AsyncMock(side_effect=AssertionError("must not request"))
    monkeypatch.setattr(oh, "_load_bundle", decrypt)
    monkeypatch.setattr(oh, "fetch_readings", network)
    async with db.SessionLocal() as session:
        assert (
            await sync_integration(
                session, await session.get(Integration, iid), Principal.worker("test")
            )
            == 0
        )
    decrypt.assert_not_awaited()
    network.assert_not_awaited()


async def test_switched_off_tokens_are_wiped_once_without_touching_other_providers(
    client, monkeypatch
):
    import app.db as db
    from app.security.principal import Principal
    from app.worker import main as worker
    from tests.test_oauth_sync import _make_integration

    _, _, unit, member = await _patient(client, "strava-wipe@example.com")
    live = {"access_token": "AT", "refresh_token": "RT"}
    iid = await _make_integration(
        unit, member, live, "strava", connected_by_user_id=await _creator_user_id(unit)
    )
    other = await _make_integration(
        unit, member, live, "oura", connected_by_user_id=await _creator_user_id(unit)
    )
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.retire_switched_off_integrations({}) == 1
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == "discontinued"
        assert await oh._load_bundle(session, row, Principal.worker("test")) == {}
        wiped = row.credentials_ciphertext
        assert (
            await oh._load_bundle(
                session, await session.get(Integration, other), Principal.worker("test")
            )
            == live
        )
    cipher = AsyncMock(side_effect=AssertionError("already wiped: no cipher open"))
    monkeypatch.setattr(oh, "open_family_cipher", cipher)
    assert await worker.retire_switched_off_integrations({}) == 0
    async with db.SessionLocal() as session:
        assert (await session.get(Integration, iid)).credentials_ciphertext == wiped
    cipher.assert_not_called()


# --- An operator with their own Strava app can lift the code switch -----------------


def _strava_credentials(monkeypatch, *, configured: bool) -> None:
    monkeypatch.setattr(
        oh,
        "_credentials",
        lambda p: ("id", "secret") if configured and p == "strava" else (None, None),
    )


def _lift(monkeypatch, keys: list[str]) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "enable_switched_off_connectors", keys)


def test_the_setting_parses_a_comma_list() -> None:
    from app.config import Settings

    settings = Settings(enable_switched_off_connectors=" Strava, ,polar ")
    assert settings.enable_switched_off_connectors == ["strava", "polar"]
    assert Settings().enable_switched_off_connectors == []


@pytest.mark.parametrize(
    ("listed", "configured", "off"),
    [
        (False, True, True),  # default: credentials alone change nothing
        (True, False, True),  # listed without credentials stays off
        (True, True, False),  # listed with credentials is lifted
    ],
)
def test_the_switch_lifts_only_when_listed_and_configured(monkeypatch, listed, configured, off):
    from app.services.integration_registry import is_available, is_switched_off

    _strava_credentials(monkeypatch, configured=configured)
    _lift(monkeypatch, ["strava"] if listed else [])
    strava = get_integration("strava")
    assert strava is not None
    assert is_switched_off("strava") is off
    assert is_available(strava) is not off
    # Listing a connector that was never switched off changes nothing.
    polar = get_integration("polar")
    assert polar is not None
    assert is_switched_off("polar") is False


@pytest.mark.asyncio
async def test_a_lifted_strava_is_offered_and_connects(client, monkeypatch):
    _strava_credentials(monkeypatch, configured=True)
    _lift(monkeypatch, ["strava"])
    token, _uid, unit_id, self_id = await _patient(client, "strava-lifted@example.com")

    flags = (
        await client.get("/feature-flags", params={"family_id": unit_id}, headers=_auth(token))
    ).json()
    assert flags["integration_strava"] is True

    authorize = await client.get(
        f"/families/{unit_id}/integrations/oauth/strava/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert authorize.status_code == 200, authorize.text
    assert authorize.json()["authorize_url"].startswith("https://www.strava.com/")

    # A connection made now syncs and carries the registry's Beta label.
    row_id = await _strava_row(unit_id, self_id)
    rows = (await client.get(f"/families/{unit_id}/integrations", headers=_auth(token))).json()
    (row,) = [r for r in rows if r["id"] == str(row_id)]
    assert row["status"] == "active"
    assert row["beta"] is True


@pytest.mark.asyncio
async def test_a_lifted_strava_is_not_retired_by_the_daily_sweep(client, monkeypatch):
    import app.db as db
    from app.worker import main as worker

    _strava_credentials(monkeypatch, configured=True)
    _lift(monkeypatch, ["strava"])
    _, _, unit_id, self_id = await _patient(client, "strava-lifted-sweep@example.com")
    await _strava_row(unit_id, self_id)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.retire_switched_off_integrations({}) == 0


@pytest.mark.asyncio
async def test_the_setting_without_credentials_keeps_strava_off(client, monkeypatch):
    _strava_credentials(monkeypatch, configured=False)
    _lift(monkeypatch, ["strava"])
    token, _uid, unit_id, self_id = await _patient(client, "strava-lift-nocreds@example.com")
    flags = (
        await client.get("/feature-flags", params={"family_id": unit_id}, headers=_auth(token))
    ).json()
    assert flags["integration_strava"] is False
    authorize = await client.get(
        f"/families/{unit_id}/integrations/oauth/strava/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert authorize.status_code == 404, authorize.text
