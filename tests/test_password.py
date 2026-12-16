"""Tests for changing the signed-in user's password."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str, password: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": password,
            "display_name": "User",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_change_password_then_login_with_new(client):
    token = await _register(client, "p@example.com", "old password value")
    resp = await client.post(
        "/auth/change-password",
        json={"current_password": "old password value", "new_password": "brand new password!"},
        headers=_auth(token),
    )
    # The change answers with the new pair so this device stays signed in.
    assert resp.status_code == 200
    assert "access_token" in resp.json()

    # Old password no longer works; new one does.
    bad = await client.post(
        "/auth/login", json={"email": "p@example.com", "password": "old password value"}
    )
    assert bad.status_code == 401
    good = await client.post(
        "/auth/login", json={"email": "p@example.com", "password": "brand new password!"}
    )
    assert good.status_code == 200


@pytest.mark.asyncio
async def test_wrong_current_password_rejected(client):
    token = await _register(client, "q@example.com", "correct horse battery")
    resp = await client.post(
        "/auth/change-password",
        json={"current_password": "not my password", "new_password": "another good password"},
        headers=_auth(token),
    )
    assert resp.status_code == 400
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
    rejected = await client.post(
        "/auth/login", json={"email": "q@example.com", "password": "another good password"}
    )
    assert rejected.status_code == 401
    unchanged = await client.post(
        "/auth/login", json={"email": "q@example.com", "password": "correct horse battery"}
    )
    assert unchanged.status_code == 200


@pytest.mark.asyncio
async def test_new_password_min_length_enforced(client):
    token = await _register(client, "r@example.com", "correct horse battery")
    resp = await client.post(
        "/auth/change-password",
        json={"current_password": "correct horse battery", "new_password": "short"},
        headers=_auth(token),
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_change_password_requires_auth(client):
    resp = await client.post(
        "/auth/change-password",
        json={"current_password": "x", "new_password": "a long enough password"},
    )
    assert resp.status_code == 401
