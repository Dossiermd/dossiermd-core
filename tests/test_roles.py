"""Per-action role enforcement: viewers are read-only, members write, admins manage."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup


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
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    """Invite someone into the unit with a role and have them join; return their token.

    Under the one-account-one-family model, co-membership is reached by a brand-new
    account via register-and-accept (an existing account joining a second family is a 409),
    so the invitee is created *through* the invite rather than registered first.
    """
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
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_viewer_is_read_only(client, *, mail):
    owner, unit, self_id = await _ctx(client, "ownerv@example.com")
    viewer = await _add_co_member(client, owner, unit, "viewer@example.com", "viewer", mail=mail)

    body = {"member_id": self_id, "record_type": "condition", "title": "Asthma"}
    # Viewer can read…
    assert (await client.get(f"/families/{unit}/records", headers=_auth(viewer))).status_code == 200
    # …but cannot write.
    blocked = await client.post(f"/families/{unit}/records", json=body, headers=_auth(viewer))
    assert blocked.status_code == 403
    # The owner can.
    assert (
        await client.post(f"/families/{unit}/records", json=body, headers=_auth(owner))
    ).status_code == 201


@pytest.mark.asyncio
async def test_member_can_write_but_not_admin_actions(client, *, mail):
    owner, unit, _ = await _ctx(client, "ownerm@example.com")
    member = await _add_co_member(client, owner, unit, "member@example.com", "member", mail=mail)

    # A member can add data…
    created = await client.post(
        f"/families/{unit}/members", json={"display_name": "Grandpa"}, headers=_auth(member)
    )
    assert created.status_code == 201
    grandpa = created.json()["id"]

    # …but destructive person-deletion is admin-only.
    blocked = await client.delete(f"/families/{unit}/members/{grandpa}", headers=_auth(member))
    assert blocked.status_code == 403
    # Owner (admin tier) can — but only after re-authenticating, like leave: a
    # session alone, or a wrong password, deletes nobody.
    path = f"/families/{unit}/members/{grandpa}"
    unproved = {
        "code": "opaque_proof_required",
        "message": "Confirm your password to continue.",
    }
    for body, detail in (
        (None, unproved),
        ({"password": "not the password"}, "current password is incorrect"),
    ):
        refused = await client.request("DELETE", path, json=body, headers=_auth(owner))
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == detail
        assert (await client.get(path, headers=_auth(owner))).status_code == 200
    deleted = await client.request(
        "DELETE", path, json={"password": "correct horse battery staple"}, headers=_auth(owner)
    )
    assert deleted.status_code == 202, deleted.text
    assert deleted.json()["request_id"]
    assert (
        await client.get(f"/families/{unit}/members/{grandpa}", headers=_auth(owner))
    ).status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_upload_or_share(client, *, mail):
    owner, unit, self_id = await _ctx(client, "ownerd@example.com")
    viewer = await _add_co_member(client, owner, unit, "viewer2@example.com", "viewer", mail=mail)
    up = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("x.txt", b"hello", "text/plain")},
        headers=_auth(viewer),
    )
    assert up.status_code == 403
