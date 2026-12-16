"""Critical paths: identity & family graph — auth, session/devices, account, units,
members + tree, connections, links.

One happy path per feature (deep edge cases live in the per-feature test_*.py).
"""

from __future__ import annotations

import pytest

from tests.integration.helpers import PASSWORD, add_member, auth, register


@pytest.mark.asyncio
async def test_register_login_refresh_logout(client):
    """auth.py: the account lifecycle — register → login → refresh → logout."""
    ctx = await register(client, "identity-auth@example.com")
    # /me works with the freshly-minted token.
    assert (await client.get("/me", headers=ctx.h)).status_code == 200

    login = await client.post(
        "/auth/login", json={"email": "identity-auth@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    tokens = login.json()
    assert tokens["access_token"]

    refreshed = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"]

    # Logout is best-effort/204 (device-less session in this harness).
    assert (
        await client.post("/auth/logout", headers=auth(tokens["access_token"]))
    ).status_code == 204


@pytest.mark.asyncio
async def test_change_password_invalidates_old_sessions(client):
    """auth.py: changing the password bumps token_version → old token 401s; the caller gets a
    fresh pair that works."""
    ctx = await register(client, "identity-pw@example.com")
    r = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "a new strong passphrase 123"},
        headers=ctx.h,
    )
    assert r.status_code == 200, r.text
    pair = r.json()
    assert (await client.get("/me", headers=ctx.h)).status_code == 401
    assert (
        await client.post("/auth/refresh", json={"refresh_token": ctx.refresh})
    ).status_code == 401
    assert (await client.get("/me", headers=auth(pair["access_token"]))).status_code == 200
    refreshed = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text


@pytest.mark.asyncio
async def test_devices_list_and_revoke(client):
    """devices.py: a login registers a device; it lists and revokes."""
    email = "identity-dev@example.com"
    await register(client, email)
    login = await client.post(
        "/auth/login",
        json={"email": email, "password": PASSWORD},
        headers={"X-Device-Id": "integ-device-0001", "X-Device-Name": "Test phone"},
    )
    tok = login.json()["access_token"]
    devices = (await client.get("/me/devices", headers=auth(tok))).json()
    assert any(d["current"] for d in devices)
    dev_id = next(d["id"] for d in devices if d["current"])
    assert (await client.post(f"/me/devices/{dev_id}/revoke", headers=auth(tok))).status_code == 204


@pytest.mark.asyncio
async def test_me_profile_update_and_flags(client):
    """users.py: PATCH /me updates the profile; feature flags resolve."""
    ctx = await register(client)
    r = await client.patch("/me", json={"display_name": "Renamed"}, headers=ctx.h)
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Renamed"
    flags = await client.get("/feature-flags", headers=ctx.h)
    assert flags.status_code == 200 and isinstance(flags.json(), dict)


@pytest.mark.asyncio
async def test_unit_rename(client):
    """units.py: an owner renames their family."""
    ctx = await register(client)
    r = await client.patch(f"/units/{ctx.family_id}", json={"name": "Renamed unit"}, headers=ctx.h)
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed unit"


@pytest.mark.asyncio
async def test_member_create_and_tree(client):
    """members.py: add a parent → the tree returns ≥2 people with a derived relation."""
    ctx = await register(client)
    parent = await add_member(client, ctx, "Parent", sex="male")
    # Relate the parent to self (parent edge: from=parent, to=child).
    rel = await client.post(
        f"/families/{ctx.family_id}/relationships",
        json={
            "from_member_id": parent,
            "to_member_id": ctx.self_member_id,
            "relation_type": "parent",
        },
        headers=ctx.h,
    )
    assert rel.status_code == 201, rel.text
    tree = await client.get(f"/families/{ctx.family_id}/tree", headers=ctx.h)
    assert tree.status_code == 200, tree.text
    body = tree.json()
    assert len(body["nodes"]) >= 2 and len(body["edges"]) >= 1


@pytest.mark.asyncio
async def test_connection_request_between_two_units(client):
    """connections.py: unit A requests a two-sided connection to unit B; B accepts."""
    a = await register(client, "conn-a@example.com")
    b = await register(client, "conn-b@example.com")
    req = await client.post(
        f"/units/{a.family_id}/connections",
        json={"target_family_id": b.family_id},
        headers=a.h,
    )
    assert req.status_code == 201, req.text
    conn_id = req.json()["id"]
    accept = await client.post(f"/connections/{conn_id}/accept", headers=b.h)
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "accepted"
