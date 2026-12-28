"""GET /connections/{id}/candidate-members is owner/admin only, least privilege.

The roster exists so an owner/admin can pick who to propose or confirm an identity link with —
the only roles that can do either — so a viewer or member of either side must not read the
other household's people through it.
"""

from __future__ import annotations

import ipaddress
import uuid

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup

_CANDIDATE_KEYS = {"id", "display_name", "sex", "birth_year", "is_deceased", "is_self"}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    # One household per network address: the hourly sign-up limit counts addresses.
    client._transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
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
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _member(client, token: str, unit_id: str, name: str) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _request(client, a_token, a_unit, b_unit) -> str:
    conn = await client.post(
        f"/units/{a_unit}/connections",
        json={"target_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert conn.status_code == 201, conn.text
    return conn.json()["id"]


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn_id = await _request(client, a_token, a_unit, b_unit)
    await client.post(f"/connections/{conn_id}/accept", headers=_auth(b_token))
    return conn_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    """Invite a co-member with a role via register-and-accept; return their token."""
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": role},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    if role in ("owner", "admin"):
        uid = (await client.get("/me", headers=_auth(token))).json()["id"]
        confirmed = await client.post(
            f"/families/{unit_id}/memberships/{uid}/confirm-role", headers=_auth(owner_token)
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["role"] == role
        assert confirmed.json()["pending_role"] is None
    return token


async def _candidates(client, token: str, conn_id: str):
    return await client.get(f"/connections/{conn_id}/candidate-members", headers=_auth(token))


async def _roster_ids(client, token: str, unit_id: str) -> set[str]:
    members = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    return {m["id"] for m in members.json()}


@pytest.mark.asyncio
async def test_candidate_members_is_owner_admin_only(client, *, mail):
    a_token, a_unit, _ = await _ctx(client, "cand-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "cand-b@example.com")
    await _member(client, a_token, a_unit, "Zed")
    await _member(client, a_token, a_unit, "Aaron")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    viewer_tok = await _add_co_member(
        client, b_token, b_unit, "cand-viewer@example.com", "viewer", mail=mail
    )
    member_tok = await _add_co_member(
        client, b_token, b_unit, "cand-member@example.com", "member", mail=mail
    )
    # A non-admin on the REQUESTER side too, so both halves of the owner/admin check are pinned.
    a_viewer_tok = await _add_co_member(
        client, a_token, a_unit, "cand-a-viewer@example.com", "viewer", mail=mail
    )

    # Neither a viewer nor a member can propose or confirm a link, so neither needs the roster.
    for token in (viewer_tok, member_tok, a_viewer_tok):
        r = await _candidates(client, token, conn_id)
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == "requires owner/admin on your unit"

    # B's owner sees exactly A's people (self first), lean Tier-0 fields only.
    r = await _candidates(client, b_token, conn_id)
    assert r.status_code == 200, r.text
    rows = r.json()
    # Their names stay empty here: only the family's own key opens them.
    assert len(rows) == 3
    assert rows[0]["is_self"] is True
    assert {row["id"] for row in rows} == await _roster_ids(client, a_token, a_unit)
    for row in rows:
        assert set(row) == _CANDIDATE_KEYS

    # Someone in neither family is refused.
    outsider_tok, _, _ = await _ctx(client, "cand-outsider@example.com")
    r = await _candidates(client, outsider_tok, conn_id)
    assert r.status_code == 403, r.text

    # A request that hasn't been accepted exposes no roster to either side.
    c_token, c_unit, _ = await _ctx(client, "cand-c@example.com")
    pending_id = await _request(client, a_token, a_unit, c_unit)
    for token in (a_token, c_token):
        r = await _candidates(client, token, pending_id)
        assert r.status_code == 409, r.text


@pytest.mark.asyncio
async def test_candidate_members_admin_of_either_side_sees_the_other_roster(client, *, mail):
    """Guard: the roster is always the OTHER side's, whichever side the admin sits on."""
    a_token, a_unit, _ = await _ctx(client, "cand2-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "cand2-b@example.com")
    await _member(client, b_token, b_unit, "Bea")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    b_admin_tok = await _add_co_member(
        client, b_token, b_unit, "cand2-admin@example.com", "admin", mail=mail
    )

    # Requester side's owner sees the addressee's people.
    r = await _candidates(client, a_token, conn_id)
    assert r.status_code == 200, r.text
    assert {row["id"] for row in r.json()} == await _roster_ids(client, b_token, b_unit)

    # Addressee side's admin (not only its owner) sees the requester's people.
    r = await _candidates(client, b_admin_tok, conn_id)
    assert r.status_code == 200, r.text
    assert {row["id"] for row in r.json()} == await _roster_ids(client, a_token, a_unit)
