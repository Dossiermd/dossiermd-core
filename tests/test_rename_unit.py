"""Tests for renaming a family unit."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Original name",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _unit_id(client, token: str) -> str:
    return (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]


@pytest.mark.asyncio
async def test_owner_can_rename_unit(client):
    token = await _register(client, "ren@example.com")
    unit_id = await _unit_id(client, token)

    resp = await client.patch(
        f"/units/{unit_id}", json={"name": "The Marshalls"}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "The Marshalls"

    # Reflected everywhere units are listed.
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["units"][0]["name"] == "The Marshalls"


@pytest.mark.asyncio
async def test_blank_name_rejected(client):
    token = await _register(client, "ban@example.com")
    unit_id = await _unit_id(client, token)
    resp = await client.patch(f"/units/{unit_id}", json={"name": ""}, headers=_auth(token))
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_non_admin_cannot_rename(client):
    owner_token = await _register(client, "owner@example.com")
    unit_id = await _unit_id(client, owner_token)
    outsider_token = await _register(client, "outsider@example.com")
    resp = await client.patch(
        f"/units/{unit_id}", json={"name": "Hijacked"}, headers=_auth(outsider_token)
    )
    assert resp.status_code == 403
