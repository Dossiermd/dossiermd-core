"""Tests for claiming a managed person record (giving them their own login)."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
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
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


@pytest.mark.asyncio
async def test_managed_person_can_be_claimed_and_keeps_history(client, *, mail):
    owner_token, unit_id = await _ctx(client, "me@example.com")

    # Add wife as a managed person (no login) and record a condition for her.
    wife = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Wife", "relationship_label": "Wife"},
            headers=_auth(owner_token),
        )
    ).json()
    assert wife["user_id"] is None  # managed
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": wife["id"], "record_type": "condition", "title": "Migraine"},
        headers=_auth(owner_token),
    )

    # Owner invites her to claim her person record (give her login access).
    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "wife@example.com", "role": "member", "member_id": wife["id"]},
        headers=_auth(owner_token),
    )
    assert invite.status_code == 201, invite.text
    assert invite.json()["member_id"] == wife["id"]

    # She creates her login *through* the invite and claims the record in one step
    # (the one-account-one-family on-ramp; her display name comes from the managed record).
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    wife_token = resp.json()["access_token"]

    # The person is now linked to her account, and the history added while she was
    # managed is intact and visible to her.
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(wife_token))).json()
    wife_now = next(m for m in members if m["id"] == wife["id"])
    assert wife_now["user_id"] is not None
    records = (
        await client.get(
            f"/families/{unit_id}/records?member_id={wife['id']}", headers=_auth(wife_token)
        )
    ).json()
    assert any(r["title"] == "Migraine" for r in records)


@pytest.mark.asyncio
async def test_cannot_claim_an_already_claimed_person(client):
    owner_token, unit_id = await _ctx(client, "ann@example.com")
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(owner_token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]  # already has a login (the owner)

    resp = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "someone@example.com", "member_id": self_id},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_claimed_member_can_view_their_tree(client, *, mail):
    owner_token, unit_id = await _ctx(client, "bob@example.com")
    kid = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Teen", "relationship_label": "Son"},
            headers=_auth(owner_token),
        )
    ).json()
    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "teen@example.com", "member_id": kid["id"]},
        headers=_auth(owner_token),
    )
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    teen_token = resp.json()["access_token"]

    # The claimed member (not the unit owner) can still root the tree at themselves.
    tree = await client.get(f"/families/{unit_id}/tree", headers=_auth(teen_token))
    assert tree.status_code == 200
    assert tree.json()["root_member_id"] == kid["id"]
