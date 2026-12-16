"""Admin-console integrations page: enable/disable + all/subset/country targeting, backed by
the feature-flag engine, and the gate it applies to the patient connect endpoints."""

from __future__ import annotations

import uuid

import pytest

import app.services.oauth_health as oh
from app.models.admin_user import AdminRole, AdminUser
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from app.security.passwords import hash_password
from app.services.integration_registry import get_integration, integration_enabled_for
from tests.account_acceptance import valid_acceptance


async def _stepped(client, token: str) -> dict[str, str]:
    """An operator bearer plus a fresh step-up: changing who gets a connector needs one."""
    from tests.operator_cases import step_up_headers

    return {**_auth(token), **(await step_up_headers(client, token, "destructive", "instance"))}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


_TEST_ADMIN_PW = "supersecretpw123"  # test-fixture credential, not a real secret


def test_polar_is_shipped_but_not_offered_by_default() -> None:
    polar = get_integration("polar")
    withings = get_integration("withings")
    whoop = get_integration("whoop")
    assert polar is not None and polar.available is True and polar.offer_default is False
    assert withings is not None and withings.offer_default is True
    assert whoop is not None and whoop.available is False and whoop.offer_default is False


async def _seed_admin(email: str = "ops@example.com", password: str | None = None) -> None:
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        session.add(
            AdminUser(
                email=email,
                password_hash=hash_password(password or _TEST_ADMIN_PW),
                display_name="ops",
                role=AdminRole.super_admin,
            )
        )
        await session.commit()


async def _admin_login(client, email: str = "ops@example.com", pw: str = _TEST_ADMIN_PW) -> str:
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email=email, password=pw)


async def _patient(client, email: str) -> tuple[str, str, str, str]:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, me["id"], unit_id, self_id


@pytest.mark.asyncio
async def test_admin_integrations_list_shape(client):
    await _seed_admin()
    admin = await _admin_login(client)
    rows = (await client.get("/admin/integrations", headers=_auth(admin))).json()
    by_key = {r["key"]: r for r in rows}
    # Real connectors are listed + available; planned ones (WHOOP) are listed but not available.
    assert "withings" in by_key and by_key["withings"]["available"] is True
    assert by_key["withings"]["flag_key"] == "integration_withings"
    assert by_key["libreview"]["category"] == "cgm"
    # LibreView live sync is offered on the phone apps ONLY: the pull runs on the device, from the
    # user's own IP, and the LibreView password is sealed in the device keystore. Web deliberately
    # offers no connect path (see tests/test_libreview_client_policy.py), so "web" must not appear
    # here — this list is what the operator console tells an admin the integration supports.
    assert by_key["libreview"]["platforms"] == ["android", "ios"]
    assert by_key["whoop"]["available"] is False
    # Polar ships, but stays unoffered until an operator explicitly enables it.
    assert by_key["polar"]["available"] is True
    assert by_key["polar"]["default_enabled"] is False
    # Samsung Health rides the Health Connect bridge — a first-class, available, Android platform
    # integration alongside health_connect.
    assert by_key["samsung_health"]["available"] is True
    assert by_key["samsung_health"]["category"] == "platform"
    assert by_key["samsung_health"]["platforms"] == ["android"]
    assert by_key["samsung_health"]["flag_key"] == "integration_samsung_health"
    # Not any admin write yet — a fresh available integration defaults enabled.
    assert by_key["withings"]["default_enabled"] is True
    assert by_key["strava"]["switched_off"] is True
    assert by_key["withings"]["switched_off"] is False


async def test_switched_off_integration_cannot_be_enabled_or_targeted(client):
    await _seed_admin()
    token = await _admin_login(client)
    for changes in ({"default_enabled": True}, {"rules": {"allow": {"countries": ["GB"]}}}):
        response = await client.put(
            "/admin/integrations/strava", headers=_auth(token), json=changes
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "integration_switched_off"
        assert response.json()["detail"]["message"]


@pytest.mark.asyncio
async def test_missing_polar_flag_is_off_for_backend_and_patient_map(client, monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda _: ("id", "secret"))
    token, uid, unit_id, _self_id = await _patient(client, "polar-default@example.com")

    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(uid))
        assert user is not None
        assert (
            await integration_enabled_for(session, "polar", user, family_id=uuid.UUID(unit_id))
            is False
        )
        # Configured shipped defaults work; a planned provider remains unavailable.
        assert (
            await integration_enabled_for(session, "withings", user, family_id=uuid.UUID(unit_id))
            is True
        )
        assert (
            await integration_enabled_for(session, "whoop", user, family_id=uuid.UUID(unit_id))
            is False
        )

    flags = (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()
    assert flags["integration_polar"] is False
    assert flags["integration_withings"] is True
    assert flags["integration_whoop"] is False


@pytest.mark.asyncio
async def test_polar_create_and_explicit_targeting_preserve_operator_choice(client, monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda _: ("id", "secret"))
    token, uid, _unit_id, _self_id = await _patient(client, "polar-target@example.com")
    await _seed_admin()
    admin = await _admin_login(client)

    created = await client.put(
        "/admin/integrations/polar",
        json={
            "rules": {
                "allow": {"users": [uid], "families": [], "countries": []},
                "deny": {"users": [], "families": [], "countries": []},
            }
        },
        headers=await _stepped(client, admin),
    )
    assert created.status_code == 200, created.text
    assert created.json()["default_enabled"] is False
    assert created.json()["rules"]["allow"]["users"] == [uid]
    assert (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()["integration_polar"] is True

    explicitly_enabled = await client.put(
        "/admin/integrations/polar",
        json={"default_enabled": True},
        headers=await _stepped(client, admin),
    )
    assert explicitly_enabled.status_code == 200, explicitly_enabled.text
    assert explicitly_enabled.json()["default_enabled"] is True
    assert explicitly_enabled.json()["rules"]["allow"]["users"] == [uid]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["withings", "oura", "fitbit", "dexcom", "polar"])
@pytest.mark.parametrize("row", ["missing", "on", "allow"])
async def test_unconfigured_offered_integration_flag_is_off(client, monkeypatch, key, row):
    from app.config import get_settings

    monkeypatch.setattr(oh, "_credentials", lambda _: (None, None))
    monkeypatch.setattr(get_settings(), "libreview_enabled", False)
    token, uid, _unit, _self = await _patient(client, "unconfigured-flag@example.com")
    if row != "missing":
        import app.db as _appdb

        async with _appdb.SessionLocal() as session:
            session.add(
                FeatureFlag(
                    key=f"integration_{key}",
                    default_enabled=row == "on",
                    rules={"allow": {"users": [uid]}} if row == "allow" else {},
                )
            )
            await session.commit()
    response = await client.get(
        "/feature-flags",
        params={
            "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
        },
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()[f"integration_{key}"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "missing_value", "server_configured"),
    [
        ("withings", None, True),
        ("polar", False, True),
        ("libreview", None, True),
        ("health_connect", None, True),
        ("samsung_health", None, True),
        ("file_import", None, True),
        ("apple_health", None, True),
        ("whoop", None, True),
        ("garmin", None, True),
        pytest.param("libreview", None, False, id="libreview-hosted"),
        pytest.param("health_connect", None, False, id="health-connect-hosted"),
        pytest.param("samsung_health", None, False, id="samsung-health-hosted"),
        pytest.param("file_import", None, False, id="file-import-hosted"),
    ],
)
@pytest.mark.parametrize("row", ["missing", "on", "off"])
async def test_integration_flags_preserve_targeting_outside_unconfigured_oauth(
    client, monkeypatch, key, missing_value, server_configured, row
):
    from app.config import get_settings

    monkeypatch.setattr(
        oh, "_credentials", lambda _: ("id", "secret") if server_configured else (None, None)
    )
    monkeypatch.setattr(get_settings(), "libreview_enabled", server_configured)
    token, _uid, _unit, _self = await _patient(client, "configured-flag@example.com")
    if row != "missing":
        import app.db as _appdb

        async with _appdb.SessionLocal() as session:
            session.add(FeatureFlag(key=f"integration_{key}", default_enabled=row == "on"))
            await session.commit()
    response = await client.get(
        "/feature-flags",
        params={
            "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
        },
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    flags = response.json()
    definition = get_integration(key)
    assert definition is not None
    expected = definition.offer_default if row == "missing" else row == "on"
    if not definition.available or definition.switched_off:
        expected = False
    assert flags[f"integration_{key}"] is expected


@pytest.mark.asyncio
async def test_admin_integrations_have_no_runtime_decoration(client, monkeypatch):
    await _seed_admin()
    admin = await _admin_login(client)
    monkeypatch.setattr(
        oh,
        "_credentials",
        lambda provider: ("id", "secret") if provider == "polar" else (None, None),
    )
    listed = await client.get("/admin/integrations", headers=_auth(admin))
    assert listed.status_code == 200, listed.text
    by_key = {row["key"]: row for row in listed.json()}
    assert by_key["polar"]["configured"] is True
    assert by_key["polar"]["default_enabled"] is False
    assert all("sidecar" not in row for row in listed.json())
    updated = await client.put(
        "/admin/integrations/polar",
        headers=await _stepped(client, admin),
        json={"default_enabled": True},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["configured"] is True
    assert updated.json()["default_enabled"] is True
    assert "sidecar" not in updated.json()


@pytest.mark.asyncio
async def test_disabling_an_integration_blocks_the_connect_endpoint(client, monkeypatch):
    # dexcom is "configured" on this server (creds present) so the only remaining gate is the flag.
    monkeypatch.setattr(
        oh, "_credentials", lambda p: ("id", "secret") if p == "dexcom" else (None, None)
    )
    token, _uid, unit_id, self_id = await _patient(client, "dex@example.com")
    await _seed_admin()
    admin = await _admin_login(client)

    # Enabled by default → the OAuth authorize starts.
    ok = await client.get(
        f"/families/{unit_id}/integrations/oauth/dexcom/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert ok.status_code == 200, ok.text

    # Operator disables the integration for everyone.
    upd = await client.put(
        "/admin/integrations/dexcom",
        json={"default_enabled": False},
        headers=await _stepped(client, admin),
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["default_enabled"] is False

    # The patient can no longer start the connect (404 — looks absent), and their flag map agrees.
    blocked = await client.get(
        f"/families/{unit_id}/integrations/oauth/dexcom/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert blocked.status_code == 404, blocked.text
    flags = (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()
    assert flags["integration_dexcom"] is False


@pytest.mark.asyncio
async def test_integration_targeting_denies_one_user_only(client, monkeypatch):
    monkeypatch.setattr(
        oh, "_credentials", lambda p: ("id", "secret") if p == "dexcom" else (None, None)
    )
    token_a, uid_a, unit_a, self_a = await _patient(client, "deny-me@example.com")
    token_b, _uid_b, unit_b, self_b = await _patient(client, "keep-me@example.com")
    await _seed_admin()
    admin = await _admin_login(client)

    # Deny exactly user A (default stays on for everyone else).
    upd = await client.put(
        "/admin/integrations/dexcom",
        json={
            "rules": {
                "allow": {"users": [], "families": [], "countries": []},
                "deny": {"users": [uid_a], "families": [], "countries": []},
            }
        },
        headers=await _stepped(client, admin),
    )
    assert upd.status_code == 200, upd.text

    denied = await client.get(
        f"/families/{unit_a}/integrations/oauth/dexcom/authorize",
        params={"member_id": self_a},
        headers=_auth(token_a),
    )
    assert denied.status_code == 404, denied.text
    allowed = await client.get(
        f"/families/{unit_b}/integrations/oauth/dexcom/authorize",
        params={"member_id": self_b},
        headers=_auth(token_b),
    )
    assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
async def test_set_integration_unknown_key_404(client):
    await _seed_admin()
    admin = await _admin_login(client)
    r = await client.put(
        "/admin/integrations/not_a_real_one",
        json={"default_enabled": False},
        headers=_auth(admin),
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_patient_cannot_reach_admin_integrations(client):
    token, _uid, _unit, _self = await _patient(client, "nosy@example.com")
    r = await client.get("/admin/integrations", headers=_auth(token))
    assert r.status_code in (401, 403), r.text


@pytest.mark.asyncio
async def test_admin_beta_survives_list_and_targeting_update(client):
    from app.services.integration_registry import INTEGRATIONS

    await _seed_admin()
    token = await _admin_login(client)
    response = await client.get("/admin/integrations", headers=_auth(token))
    assert response.status_code == 200, response.text
    assert {row["key"]: row["beta"] for row in response.json()} == {
        defn.key: defn.beta for defn in INTEGRATIONS
    }
    changed = await client.put(
        "/admin/integrations/polar",
        headers=await _stepped(client, token),
        json={"default_enabled": False},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["beta"] is True
    assert changed.json()["default_enabled"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_server_pull", [False, True])
async def test_libreview_phone_path_needs_no_server_config(client, monkeypatch, legacy_server_pull):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "libreview_enabled", legacy_server_pull)
    token, _uid, _unit, _self = await _patient(client, "libre-phone@example.com")
    before = (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()
    await _seed_admin()
    admin = await _admin_login(client)
    response = await client.get("/admin/integrations", headers=_auth(admin))
    assert response.status_code == 200, response.text
    libre = next(row for row in response.json() if row["key"] == "libreview")
    assert libre["available"] is True
    assert libre["configured"] is True
    assert libre["provider"] is None
    assert libre["platforms"] == ["android", "ios"]
    after = (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()
    assert before.get("integration_libreview", True) is True
    assert after["integration_libreview"] is True
    updated = await client.put(
        "/admin/integrations/libreview",
        json={"default_enabled": False},
        headers=await _stepped(client, admin),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["configured"] is True
    assert (
        await client.get(
            "/feature-flags",
            params={
                "family_id": (await client.get("/me", headers=_auth(token))).json()["units"][0][
                    "id"
                ]
            },
            headers=_auth(token),
        )
    ).json()["integration_libreview"] is False
