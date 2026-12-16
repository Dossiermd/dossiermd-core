"""Synced onboarding progress on the user account (PATCH /me merge semantics)."""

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
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_onboarding_starts_empty(client):
    token = await _register(client, "onb-empty@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["onboarding"] == {}


@pytest.mark.asyncio
async def test_onboarding_merges_keys_never_replaces(client):
    token = await _register(client, "onb-merge@example.com")

    async def state() -> dict:
        return (await client.get("/me", headers=_auth(token))).json()["onboarding"]

    # Complete the welcome wizard.
    await client.patch("/me", json={"onboarding": {"welcome": "done"}}, headers=_auth(token))
    assert await state() == {"welcome": "done"}

    # A later page marking itself skipped MERGES — it must not wipe "welcome".
    await client.patch("/me", json={"onboarding": {"nutrition": "skipped"}}, headers=_auth(token))
    assert await state() == {"welcome": "done", "nutrition": "skipped"}

    # A key can be updated in place (skipped → done) without touching the others.
    await client.patch("/me", json={"onboarding": {"nutrition": "done"}}, headers=_auth(token))
    assert await state() == {"welcome": "done", "nutrition": "done"}

    # An unrelated profile edit leaves onboarding intact.
    await client.patch("/me", json={"display_name": "Onb"}, headers=_auth(token))
    assert await state() == {"welcome": "done", "nutrition": "done"}


@pytest.mark.asyncio
async def test_onboarding_rejects_bad_values(client):
    token = await _register(client, "onb-bad@example.com")
    # Only "done"/"skipped" are stored; other values are ignored (not persisted).
    await client.patch(
        "/me",
        json={"onboarding": {"records": "done", "bogus": "maybe"}},
        headers=_auth(token),
    )
    state = (await client.get("/me", headers=_auth(token))).json()["onboarding"]
    assert state == {"records": "done"}


@pytest.mark.asyncio
async def test_goals_default_empty_and_replace(client):
    token = await _register(client, "onb-goals@example.com")

    async def goals() -> list[str]:
        return (await client.get("/me", headers=_auth(token))).json()["goals"]

    assert await goals() == []
    # Closed set, deduped, fixed order; the unknown id is dropped.
    r = await client.patch(
        "/me", json={"goals": ["family", "condition", "family", "bogus"]}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert r.json()["goals"] == ["condition", "family"]
    assert await goals() == ["condition", "family"]
    # A patch without goals leaves them alone.
    await client.patch("/me", json={"display_name": "Goals"}, headers=_auth(token))
    assert await goals() == ["condition", "family"]
    # The list is replaced whole, and [] clears it.
    await client.patch("/me", json={"goals": ["everyday", "documents"]}, headers=_auth(token))
    assert await goals() == ["documents", "everyday"]
    await client.patch("/me", json={"goals": []}, headers=_auth(token))
    assert await goals() == []


@pytest.mark.asyncio
async def test_goals_rejects_non_list(client):
    token = await _register(client, "onb-goals-bad@example.com")
    r = await client.patch("/me", json={"goals": "family"}, headers=_auth(token))
    assert r.status_code == 422
