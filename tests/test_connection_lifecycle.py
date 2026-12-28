"""Regression tests for the connect → disconnect → reconnect lifecycle bugs.

A verified audit of the connection state machine surfaced that revoking a connection left its
MemberLinks (and their bell notifications) dangling on the now-dead connection: orphaned
"confirmed" links that silently contributed nothing, a stale `link_request` that deep-linked to
a revoked connection, and a `confirm_link` that never re-checked the connection status (so a
pending link could be confirmed onto a severed connection). These lock in the fix: revoke now
severs the links + clears their notifications, and confirm rejects a non-accepted connection.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.member_link import LinkStatus, MemberLink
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
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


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


async def _own_family(client, token) -> str:
    return (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]


async def _propose(client, a_token, conn_id, member_id) -> dict:
    fid = await _own_family(client, a_token)
    return (
        await client.post(
            f"/families/{fid}/connections/{conn_id}/links",
            json={"member_id": member_id},
            headers=_auth(a_token),
        )
    ).json()


async def _confirm(client, b_token, link_id, member_id):
    fid = await _own_family(client, b_token)
    return await client.post(
        f"/families/{fid}/links/{link_id}/confirm",
        json={"member_id": member_id},
        headers=_auth(b_token),
    )


async def _notif_kinds(client, token, unit_id) -> list[str]:
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    return [n["kind"] for n in notifs]


async def _assert_removed_link(client, token, conn_id, link_id):
    # A revoked connection exposes no person names, including its historical links.
    fid = await _own_family(client, token)
    response = await client.get(
        f"/families/{fid}/connections/{conn_id}/links", headers=_auth(token)
    )
    assert response.status_code == 409, response.text
    assert response.json() == {"detail": "connection is not accepted"}
    async with db.SessionLocal() as session:
        links = list(
            await session.scalars(
                select(MemberLink).where(MemberLink.connection_id == uuid.UUID(conn_id))
            )
        )
        assert [(str(link.id), link.status) for link in links] == [(link_id, LinkStatus.removed)]


@pytest.mark.asyncio
async def test_revoke_severs_confirmed_link_and_clears_confirmation_notification(client):
    a_token, a_unit, _a_self = await _ctx(client, "sever-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "sever-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = await _propose(client, a_token, conn_id, brother)
    assert (await _confirm(client, b_token, link["id"], b_self)).status_code == 200

    # Confirmation dropped a link_confirmed notification on the proposer (A).
    assert "link_confirmed" in await _notif_kinds(client, a_token, a_unit)

    # Disconnect.
    rev = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}", headers=_auth(a_token)
    )
    assert rev.status_code == 200 and rev.json()["status"] == "revoked"

    # The confirmed link is now REMOVED (not left dangling as confirmed), kept as history.
    await _assert_removed_link(client, a_token, conn_id, link["id"])
    # And the now-meaningless confirmation notification is gone from A's bell.
    assert "link_confirmed" not in await _notif_kinds(client, a_token, a_unit)


@pytest.mark.asyncio
async def test_revoke_clears_pending_link_request_and_blocks_confirm(client):
    a_token, a_unit, _a_self = await _ctx(client, "pending-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "pending-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = await _propose(client, a_token, conn_id, brother)
    assert link["status"] == "pending"

    # Before disconnect: B has an unread link_request deep-linking to the connection.
    b_notifs = (
        await client.get(f"/families/{b_unit}/notifications", headers=_auth(b_token))
    ).json()
    lr = [n for n in b_notifs if n["kind"] == "link_request"]
    assert len(lr) == 1 and lr[0]["connection_id"] == conn_id

    # Disconnect (from the other side, to prove either side's revoke cleans up).
    assert (
        await client.post(
            f"/connections/{conn_id}/revoke?family_id={b_unit}", headers=_auth(b_token)
        )
    ).status_code == 200

    # The stale link_request is GONE from B's bell (no deep-link to a dead connection).
    assert "link_request" not in await _notif_kinds(client, b_token, b_unit)
    # The pending link is removed…
    await _assert_removed_link(client, a_token, conn_id, link["id"])
    # …so it can no longer be confirmed onto the severed connection.
    resp = await _confirm(client, b_token, link["id"], b_self)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_confirm_rejected_on_revoked_connection_gate(client):
    """Defense-in-depth: even if a pending link somehow survives on a non-accepted connection,
    confirm_link must reject it (not create a confirmed-but-dead link). We force that state
    directly (revoke normally removes the link) and assert the connection-status guard fires."""
    a_token, a_unit, _a_self = await _ctx(client, "gate-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "gate-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = await _propose(client, a_token, conn_id, brother)
    await client.post(f"/connections/{conn_id}/revoke?family_id={a_unit}", headers=_auth(a_token))

    # Simulate a pending link lingering on the revoked connection (revoke set it to removed).
    async with db.SessionLocal() as s:
        ml = await s.get(MemberLink, uuid.UUID(link["id"]))
        ml.status = LinkStatus.pending
        await s.commit()

    resp = await _confirm(client, b_token, link["id"], b_self)
    assert resp.status_code == 409
    assert "not accepted" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_reconnect_has_no_orphan_links_and_allows_fresh_link(client):
    a_token, a_unit, _a_self = await _ctx(client, "recon-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "recon-b@example.com")

    # First connection + confirmed link, then disconnect.
    conn1 = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link1 = await _propose(client, a_token, conn1, brother)
    assert (await _confirm(client, b_token, link1["id"], b_self)).status_code == 200
    await client.post(f"/connections/{conn1}/revoke?family_id={a_unit}", headers=_auth(a_token))

    # Reconnect mints a BRAND-NEW connection (the old revoked row stays as history).
    conn2 = await _connect(client, a_token, a_unit, b_token, b_unit)
    assert conn2 != conn1

    # The new connection carries NO links — the old (removed) link stays on the old connection.
    assert (
        await client.get(f"/families/{a_unit}/connections/{conn2}/links", headers=_auth(a_token))
    ).json() == []
    await _assert_removed_link(client, a_token, conn1, link1["id"])

    # A fresh link can be proposed + confirmed on the new connection (the old one doesn't block).
    link2 = await _propose(client, a_token, conn2, brother)
    assert link2["status"] == "pending"
    confirmed = await _confirm(client, b_token, link2["id"], b_self)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed"


async def _request(client, a_token, a_unit, b_unit) -> str:
    resp = await client.post(
        f"/units/{a_unit}/connections", json={"target_family_id": b_unit}, headers=_auth(a_token)
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _status(client, token, unit_id, conn_id) -> str:
    rows = (await client.get(f"/units/{unit_id}/connections", headers=_auth(token))).json()
    return next(r["status"] for r in rows if r["id"] == conn_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("action,status", [("reject", "rejected"), ("revoke", "revoked")])
async def test_reject_and_revoke_remove_the_connection_request_notification(client, action, status):
    a_token, a_unit, _ = await _ctx(client, "bell-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "bell-b@example.com")
    c_token, c_unit, _ = await _ctx(client, "bell-c@example.com")
    conn_id = await _request(client, a_token, a_unit, b_unit)
    await _request(client, c_token, c_unit, b_unit)
    assert (await _notif_kinds(client, b_token, b_unit)).count("connection_request") == 2

    token = b_token if action == "reject" else a_token
    acting = f"?family_id={a_unit}" if action == "revoke" else ""
    resp = await client.post(f"/connections/{conn_id}/{action}{acting}", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    assert await _status(client, a_token, a_unit, conn_id) == status
    # Only the answered request leaves the bell.
    assert (await _notif_kinds(client, b_token, b_unit)).count("connection_request") == 1


@pytest.mark.asyncio
async def test_revoke_with_a_stale_expected_status_changes_nothing(client):
    a_token, a_unit, _ = await _ctx(client, "stale-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "stale-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    link = await _propose(client, a_token, conn_id, await _member(client, a_token, a_unit, "Bro"))
    assert (await _confirm(client, b_token, link["id"], b_self)).status_code == 200

    # A cancels the request it still sees as pending, after B accepted it.
    changed = {
        "detail": {
            "code": "connection_changed",
            "message": "This connection changed. Review it again.",
        }
    }
    for mode in ("remove", "preserve"):
        stale = await client.post(
            f"/connections/{conn_id}/revoke?family_id={a_unit}&expected_status=pending&mode={mode}&revoke_shares=true",
            headers=_auth(a_token),
        )
        assert (stale.status_code, stale.json()) == (409, changed)
    assert await _status(client, a_token, a_unit, conn_id) == "accepted"
    links = (
        await client.get(f"/families/{a_unit}/connections/{conn_id}/links", headers=_auth(a_token))
    ).json()
    assert [row["status"] for row in links] == ["confirmed"]

    # Someone in neither family still can't tell that the connection exists.
    c_token, _, _ = await _ctx(client, "stale-c@example.com")
    url = f"/connections/{conn_id}/revoke?family_id={a_unit}&expected_status=pending"
    assert (await client.post(url, headers=_auth(c_token))).status_code == 404

    done = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&expected_status=accepted",
        headers=_auth(a_token),
    )
    assert (done.status_code, done.json()["status"]) == (200, "revoked")
    # Ended connections and answered requests refuse with the same code.
    again = await client.post(
        f"/connections/{conn_id}/revoke?family_id={b_unit}&expected_status=accepted",
        headers=_auth(b_token),
    )
    late = await client.post(f"/connections/{conn_id}/reject", headers=_auth(b_token))
    for resp in (again, late):
        assert (resp.status_code, resp.json()) == (409, changed)


@pytest.mark.asyncio
async def test_revoke_with_expected_status_cancels_a_pending_request(client):
    a_token, a_unit, _ = await _ctx(client, "cancel-a@example.com")
    _, b_unit, _ = await _ctx(client, "cancel-b@example.com")
    conn_id = await _request(client, a_token, a_unit, b_unit)
    url = f"/connections/{conn_id}/revoke?family_id={a_unit}&expected_status="
    assert (await client.post(url + "accepted", headers=_auth(a_token))).status_code == 409
    assert await _status(client, a_token, a_unit, conn_id) == "pending"
    assert (await client.post(url + "pending", headers=_auth(a_token))).status_code == 200
    assert (await client.post(url + "rejected", headers=_auth(a_token))).status_code == 422
