"""Copy a shared routine from a connected family member (opt-in share + copy)."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    return conn["id"]


async def _make_routine(client, token, unit, name="Push", shared=False) -> dict:
    r = await client.post(
        f"/families/{unit}/workout-routines",
        json={
            "name": name,
            "shared": shared,
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [{"set_type": "working", "weight": 60, "reps": 5}],
                }
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_share_and_copy_routine(client):
    a_token, a_unit = await _ctx(client, "share-a@example.com")
    b_token, b_unit = await _ctx(client, "share-b@example.com")
    conn = await _connect(client, a_token, a_unit, b_token, b_unit)

    # A has two routines: one shared, one private.
    shared = await _make_routine(client, a_token, a_unit, "A Push", shared=True)
    await _make_routine(client, a_token, a_unit, "A Secret", shared=False)

    # B sees only the shared one over the connection.
    listed = await client.get(
        f"/connections/{conn}/shared-routines?family_id={b_unit}", headers=_auth(b_token)
    )
    assert listed.status_code == 200, listed.text
    names = [r["name"] for r in listed.json()]
    assert names == ["A Push"]

    # B copies it into their own family.
    copied = await client.post(
        f"/connections/{conn}/copy-routine?family_id={b_unit}",
        json={"routine_id": shared["id"]},
        headers=_auth(b_token),
    )
    assert copied.status_code == 201, copied.text
    assert copied.json()["name"] == "A Push"
    assert copied.json()["shared"] is False  # the copy is private by default

    b_routines = (
        await client.get(f"/families/{b_unit}/workout-routines", headers=_auth(b_token))
    ).json()
    assert any(r["name"] == "A Push" for r in b_routines)
    # The exercise template came across.
    pushed = next(r for r in b_routines if r["name"] == "A Push")
    assert pushed["exercises"][0]["name"] == "Bench Press"


@pytest.mark.asyncio
async def test_cannot_copy_unshared_or_unconnected(client):
    a_token, a_unit = await _ctx(client, "share-c@example.com")
    b_token, b_unit = await _ctx(client, "share-d@example.com")
    conn = await _connect(client, a_token, a_unit, b_token, b_unit)
    private = await _make_routine(client, a_token, a_unit, "A Private", shared=False)

    # Not shared → not visible, not copyable.
    listed = await client.get(
        f"/connections/{conn}/shared-routines?family_id={b_unit}", headers=_auth(b_token)
    )
    assert listed.json() == []
    resp = await client.post(
        f"/connections/{conn}/copy-routine?family_id={b_unit}",
        json={"routine_id": private["id"]},
        headers=_auth(b_token),
    )
    assert resp.status_code == 404

    # A third unit with no connection can't reach the endpoint.
    c_token, c_unit = await _ctx(client, "share-e@example.com")
    resp = await client.get(
        f"/connections/{conn}/shared-routines?family_id={c_unit}", headers=_auth(c_token)
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_toggle_routine_shared(client):
    token, unit = await _ctx(client, "toggle@example.com")
    routine = await _make_routine(client, token, unit, "R", shared=False)
    patched = await client.patch(
        f"/families/{unit}/workout-routines/{routine['id']}",
        json={"shared": True},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["shared"] is True
