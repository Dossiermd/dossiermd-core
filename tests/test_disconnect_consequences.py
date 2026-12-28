"""Disconnect consequences.

- ``revoke_shares`` takes back only what the CALLER's unit shared (outgoing); records the
  other unit shared with it stay until their owner revokes them — in either mode.
- Disconnect always ends emergency access between the pair, in both directions: grants
  switched off, pending requests cancelled, released report links revoked.
- After commit, both families get a realtime hint for every view the disconnect changed.
- The audit reason records every consequence, counts only.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as db
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.schedule import Notification
from tests.account_acceptance import valid_acceptance
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.connection_side import home_family
from tests.record_share_helpers import read_share, share_with
from tests.recording_bus import RecordingBus
from tests.test_breakglass import _setup

pytestmark = pytest.mark.usefixtures("patient_hsm")


@pytest.fixture
def bus(client, monkeypatch):
    b = RecordingBus()
    original_commit = AsyncSession.commit

    async def _commit(self):
        b.log.append(("commit",))
        return await original_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", _commit)
    app.dependency_overrides[get_redis] = lambda: b
    yield b
    app.dependency_overrides.pop(get_redis, None)


def _commit_before_first_publish(log: list[tuple]) -> bool:
    first = next(i for i, entry in enumerate(log) if entry[0] == "publish")
    return ("commit",) in log[:first]


# --- helpers copied from tests/test_closure.py -----------------------------------------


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
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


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


async def _share(client, a_token, a_unit, a_self, b_unit) -> str:
    rec = await client.post(
        f"/families/{a_unit}/records",
        json={"member_id": a_self, "record_type": "condition", "title": "Coeliac disease"},
        headers=_auth(a_token),
    )
    shared = await share_with(rec.json()["id"], b_unit)
    assert shared.status_code == 201, shared.text
    return shared.json()["id"]


async def _can_read(client, b_token, b_unit, shared_id) -> bool:
    resp = await read_share(b_unit, shared_id)
    return resp.status_code == 200


# --- link setup copied from tests/test_connected_tree.py (returns the connection id) ---


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _relate(client, token, unit_id, frm, to, t) -> None:
    r = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _connect_and_link(client, a_token, a_unit, a_member, b_token, b_unit, b_member) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    link = (
        await client.post(
            f"/families/{a_unit}/connections/{conn['id']}/links",
            json={"member_id": a_member},
            headers=_auth(a_token),
        )
    ).json()
    confirm = await client.post(
        f"/families/{b_unit}/links/{link['id']}/confirm",
        json={"member_id": b_member},
        headers=_auth(b_token),
    )
    assert confirm.status_code == 200, confirm.text
    return conn["id"]


async def _linked_families(client, tag: str):
    """A (Ann + her Dad) linked to B (Bob, who IS Ann's Dad, + Bob's own father): a
    disconnect with mode=preserve copies Bob's father into A."""
    a_token, a_unit, ann = await _ctx(client, f"ann-{tag}@example.com")
    b_token, b_unit, bob = await _ctx(client, f"bob-{tag}@example.com")
    dad = await _member(client, a_token, a_unit, "Dad")
    await _relate(client, a_token, a_unit, dad, ann, "parent")
    grandpa = await _member(client, b_token, b_unit, "Grandpa")
    await _relate(client, b_token, b_unit, grandpa, bob, "parent")
    conn_id = await _connect_and_link(client, a_token, a_unit, dad, b_token, b_unit, bob)
    return a_token, a_unit, ann, b_token, b_unit, bob, conn_id


# --- break-glass helpers -----------------------------------------------------------------


async def _self_id(client, token, unit_id) -> str:
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return next(m for m in members if m["is_self"])["id"]


async def _grant(client, owner_tok, owner_fid, member_id, conn_id, delay_hours: int) -> str:
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": member_id, "connection_id": conn_id, "delay_hours": delay_hours},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _request(client, grantee_tok, conn_id, member_id) -> str:
    family_id = await home_family(client, grantee_tok)
    r = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={family_id}",
        json={"member_id": member_id},
        headers=_auth(grantee_tok),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _released_url(client, owner_tok, owner_fid, member_id, conn_id, grantee_tok) -> str:
    """A delay-0 grant, requested and resolved by the grantee admin: the released report URL."""
    family_id = await home_family(client, grantee_tok)
    await _grant(client, owner_tok, owner_fid, member_id, conn_id, delay_hours=0)
    await _request(client, grantee_tok, conn_id, member_id)
    polled = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={family_id}", headers=_auth(grantee_tok)
        )
    ).json()
    url = polled[0]["url"]
    assert polled[0]["status"] == "released" and url, polled
    return url


async def _report_status(client, url: str) -> int:
    return (await report_content(client, link_token(url))).status_code


async def _grants(client, token, unit_id) -> list[dict]:
    r = await client.get(f"/families/{unit_id}/break-glass-grants", headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()


# --- tests -------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["requester", "addressee"])
async def test_revoke_shares_revokes_only_the_callers_outgoing_shares(client, side):
    a_token, a_unit, a_self = await _ctx(client, f"ada-{side}@example.com")
    b_token, b_unit, b_self = await _ctx(client, f"bo-{side}@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)  # A is the requester
    a_to_b = await _share(client, a_token, a_unit, a_self, b_unit)
    b_to_a = await _share(client, b_token, b_unit, b_self, a_unit)

    if side == "requester":
        caller, outgoing, incoming = (a_token, a_unit), a_to_b, b_to_a
        other = (b_token, b_unit)
    else:
        caller, outgoing, incoming = (b_token, b_unit), b_to_a, a_to_b
        other = (a_token, a_unit)

    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={caller[1]}&mode=remove&revoke_shares=true",
        headers=_auth(caller[0]),
    )
    assert r.status_code == 200, r.text
    # The caller took back what it shared...
    assert await _can_read(client, other[0], other[1], outgoing) is False
    # ...but what the other unit shared with the caller is not the caller's to revoke.
    assert await _can_read(client, caller[0], caller[1], incoming) is True


@pytest.mark.asyncio
async def test_preserve_mode_can_also_revoke_outgoing_shares(client):
    a_token, a_unit, ann, b_token, b_unit, bob, conn_id = await _linked_families(client, "pres")
    a_to_b = await _share(client, a_token, a_unit, ann, b_unit)
    b_to_a = await _share(client, b_token, b_unit, bob, a_unit)
    before = len((await client.get(f"/families/{a_unit}/members", headers=_auth(a_token))).json())

    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&mode=preserve&revoke_shares=true",
        headers=_auth(a_token),
    )
    assert r.status_code == 200, r.text
    after = len((await client.get(f"/families/{a_unit}/members", headers=_auth(a_token))).json())
    assert after > before  # the tree survived: Bob's father was copied in
    assert await _can_read(client, b_token, b_unit, a_to_b) is False
    assert await _can_read(client, a_token, a_unit, b_to_a) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["preserve", "remove"])
async def test_disconnect_revokes_released_emergency_links_in_both_directions(client, mode):
    a_tok, a_fid, a_self, b_tok, b_fid, conn_id = await _setup(client, f"sever-{mode}")
    b_self = await _self_id(client, b_tok, b_fid)
    a_url = await _released_url(client, a_tok, a_fid, a_self, conn_id, b_tok)  # A grants B
    b_url = await _released_url(client, b_tok, b_fid, b_self, conn_id, a_tok)  # B grants A
    assert await _report_status(client, a_url) == 200
    assert await _report_status(client, b_url) == 200

    # Disconnect WITHOUT revoking shares: emergency access still ends, both ways.
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_fid}&mode={mode}", headers=_auth(a_tok)
    )
    assert r.status_code == 200, r.text
    assert await _report_status(client, a_url) == 404
    assert await _report_status(client, b_url) == 404
    assert [g["active"] for g in await _grants(client, a_tok, a_fid)] == [False]
    assert [g["active"] for g in await _grants(client, b_tok, b_fid)] == [False]


async def _break_glass_notifications(req_id: str) -> int:
    async with db.SessionLocal() as session:
        rows = await session.execute(
            select(Notification.id).where(
                Notification.kind == "break_glass",
                Notification.source_record_id == uuid.UUID(req_id),
            )
        )
        return len(rows.all())


@pytest.mark.asyncio
async def test_disconnect_cancels_pending_emergency_requests(client):
    a_tok, a_fid, a_self, b_tok, b_fid, conn_id = await _setup(client, "pending")
    grant_id = await _grant(client, a_tok, a_fid, a_self, conn_id, delay_hours=24)
    req_id = await _request(client, b_tok, conn_id, a_self)
    assert await _break_glass_notifications(req_id) == 1  # the owner's veto entry

    # The GRANTEE side disconnects; the owner's veto card must not keep a live request.
    r = await client.post(f"/connections/{conn_id}/revoke?family_id={b_fid}", headers=_auth(b_tok))
    assert r.status_code == 200, r.text
    incoming = (
        await client.get(f"/families/{a_fid}/break-glass-requests", headers=_auth(a_tok))
    ).json()
    assert [req["status"] for req in incoming] == ["cancelled"]
    assert [g["active"] for g in await _grants(client, a_tok, a_fid)] == [False]
    # The bell entry would deep-link to an emergency panel that no longer exists.
    assert await _break_glass_notifications(req_id) == 0
    # The OWNER family's audit trail records what the other family's disconnect ended.
    async with db.SessionLocal() as session:
        reasons = (
            (
                await session.execute(
                    select(AuditLog.reason).where(
                        AuditLog.action == AuditAction.break_glass_grant_revoke,
                        AuditLog.family_id == uuid.UUID(a_fid),
                        AuditLog.resource == grant_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert reasons == ["Action recorded."]


@pytest.mark.asyncio
async def test_disconnect_leaves_other_connections_emergency_access_intact(client):
    """Guard (passes before the fix): severance is scoped to the disconnected pair."""
    o_tok, o_fid, o_self, g1_tok, _, conn1 = await _setup(client, "scope")
    g2_tok, g2_fid, _ = await _ctx(client, "grantee2-scope@example.com")
    conn2 = await _connect(client, o_tok, o_fid, g2_tok, g2_fid)
    await _released_url(client, o_tok, o_fid, o_self, conn1, g1_tok)
    url2 = await _released_url(client, o_tok, o_fid, o_self, conn2, g2_tok)

    r = await client.post(f"/connections/{conn1}/revoke?family_id={o_fid}", headers=_auth(o_tok))
    assert r.status_code == 200, r.text
    assert await _report_status(client, url2) == 200
    by_conn = {g["connection_id"]: g["active"] for g in await _grants(client, o_tok, o_fid)}
    assert by_conn[conn2] is True


@pytest.mark.asyncio
async def test_disconnect_publishes_cross_family_resources_to_both_families(client, bus):
    a_token, a_unit, a_self = await _ctx(client, "pub-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "pub-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)  # no identity links
    await _share(client, a_token, a_unit, a_self, b_unit)

    bus.events.clear()
    bus.log.clear()
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&mode=remove&revoke_shares=true",
        headers=_auth(a_token),
    )
    assert r.status_code == 200, r.text
    expected = {"connections", "links", "tree", "notifications", "shares", "break-glass"}
    for fid in (a_unit, b_unit):
        published = {resource for family, resource in bus.events if family == fid}
        assert expected <= published, (fid, published)
    assert _commit_before_first_publish(bus.log), bus.log


@pytest.mark.asyncio
async def test_keeping_people_publishes_my_own_relationships(client, bus):
    a_token, a_unit, _, _, b_unit, _, conn_id = await _linked_families(client, "pub-rel")
    bus.events.clear()
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&mode=preserve", headers=_auth(a_token)
    )
    assert r.status_code == 200, r.text
    assert (a_unit, "relationships") in bus.events
    assert (b_unit, "relationships") not in bus.events


@pytest.mark.asyncio
async def test_disconnect_audit_reason_records_every_consequence(client):
    a_token, a_unit, ann, b_token, b_unit, _, conn_id = await _linked_families(client, "audit")
    await _share(client, a_token, a_unit, ann, b_unit)
    await _released_url(client, a_token, a_unit, ann, conn_id, b_token)

    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&mode=preserve&revoke_shares=true",
        headers=_auth(a_token),
    )
    assert r.status_code == 200, r.text
    async with db.SessionLocal() as session:
        reason = (
            await session.execute(
                select(AuditLog.reason).where(
                    AuditLog.action == AuditAction.connection_revoke,
                    AuditLog.resource == conn_id,
                )
            )
        ).scalar_one()
    assert reason == "Action recorded."
    for name in ("ann-audit", "bob-audit", "Dad", "Grandpa", "unit"):
        assert name.lower() not in reason.lower()


@pytest.mark.asyncio
async def test_preserve_locks_families_rows_before_the_connection_row(client):
    """Preserve admits seats on the families row, so it takes BOTH
    families rows (sorted) before the unit_connections row — the binding lock order."""
    from sqlalchemy import event

    a_token, a_unit, _ = await _ctx(client, "pres-order-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "pres-order-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    order: list[str] = []
    engine = db.SessionLocal.kw["bind"].sync_engine

    def record(_conn, _cursor, statement, *_args):
        head = statement.lstrip().split("\n", 1)[0]
        if head.startswith("SELECT families.id") and "WHERE families.id =" in statement:
            order.append("families")
        elif head.startswith("SELECT unit_connections.") and "unit_connections.status" in head:
            # the full (locked) row read, not the unlocked sides discovery
            order.append("connection")

    event.listen(engine, "before_cursor_execute", record)
    try:
        r = await client.post(
            f"/connections/{conn_id}/revoke?family_id={a_unit}&mode=preserve",
            headers=_auth(a_token),
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert r.status_code == 200, r.text
    assert "connection" in order and order.index("connection") > order.index("families")
    assert order[: order.index("connection")].count("families") >= 2


# --- the acting family -------------------------------------------------------------------


async def _add_login(client, token: str, unit_id: str, role: Role) -> None:
    """Give this login a role in another family too."""
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uuid.UUID(user_id), family_id=uuid.UUID(unit_id), role=role))
        await session.commit()


async def _names(client, token: str, unit_id: str) -> set[str]:
    rows = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return {m["display_name"] for m in rows}


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["requester", "addressee"])
async def test_an_admin_of_both_families_disconnects_for_the_family_they_name(client, bus, side):
    a_token, a_unit, ann, b_token, b_unit, bob, conn_id = await _linked_families(client, side)
    await _add_login(client, b_token, a_unit, Role.admin)  # Bob administers both
    a_to_b = await _share(client, a_token, a_unit, ann, b_unit)
    b_to_a = await _share(client, b_token, b_unit, bob, a_unit)
    people = {fid: await _names(client, b_token, fid) for fid in (a_unit, b_unit)}
    # The other side's person joins the acting family's tree, under the stand-in name.
    acting, other, whose, taken_back, stays = (
        (a_unit, b_unit, "bob", (b_unit, a_to_b), (a_unit, b_to_a))
        if side == "requester"
        else (b_unit, a_unit, "ann", (a_unit, b_to_a), (b_unit, a_to_b))
    )
    bus.events.clear()

    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={acting}&mode=preserve&revoke_shares=true",
        headers=_auth(b_token),
    )

    assert r.status_code == 200, r.text
    assert (r.json()["direction"], r.json()["other_family_id"]) == (
        "outgoing" if side == "requester" else "incoming",
        other,
    )
    assert await _names(client, b_token, acting) == people[acting] | {
        f"Relative from {whose}-{side}'s unit"
    }
    assert await _names(client, b_token, other) == people[other]
    assert await _can_read(client, b_token, *taken_back) is False
    assert await _can_read(client, b_token, *stays) is True
    assert (acting, "relationships") in bus.events
    assert (other, "relationships") not in bus.events
    async with db.SessionLocal() as session:
        audited = await session.scalars(
            select(AuditLog.family_id).where(
                AuditLog.action == AuditAction.connection_revoke, AuditLog.resource == conn_id
            )
        )
        assert [str(fid) for fid in audited] == [acting]


@pytest.mark.asyncio
async def test_acting_for_a_family_you_cannot_act_for_is_a_plain_404(client, monkeypatch):
    a_token, a_unit, _ = await _ctx(client, "act-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "act-b@example.com")
    c_token, c_unit, _ = await _ctx(client, "act-c@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    await _add_login(client, a_token, c_unit, Role.admin)
    await _add_login(client, c_token, a_unit, Role.member)
    await _add_login(client, c_token, b_unit, Role.viewer)

    async def locked(*_args, **_kwargs):
        raise AssertionError("a refused caller must not take the families' locks")

    refusals = []
    with monkeypatch.context() as patched:
        patched.setattr("app.api.connections.lock_connection_sides", locked)
        for token, family_id, connection_id in (
            (a_token, c_unit, conn_id),  # administers it, but it isn't a side
            (a_token, b_unit, conn_id),  # the other side, where A is nobody
            (c_token, a_unit, conn_id),  # a member of one side
            (c_token, b_unit, conn_id),  # a viewer of the other
            (c_token, c_unit, conn_id),  # an outsider
            (a_token, a_unit, uuid.uuid4()),  # no such connection
        ):
            refusals.append(
                await client.post(
                    f"/connections/{connection_id}/revoke?family_id={family_id}"
                    "&mode=preserve&revoke_shares=true",
                    headers=_auth(token),
                )
            )
    assert {(r.status_code, r.text) for r in refusals} == {
        (404, '{"detail":"connection not found"}')
    }
    # Never guessed either.
    unnamed = await client.post(f"/connections/{conn_id}/revoke", headers=_auth(a_token))
    assert unnamed.status_code == 422, unnamed.text
    rows = (await client.get(f"/units/{a_unit}/connections", headers=_auth(a_token))).json()
    assert [row["status"] for row in rows] == ["accepted"]


@pytest.mark.asyncio
async def test_a_stranger_cannot_hold_the_families_locks_by_declining(client, monkeypatch):
    a_token, a_unit, _ = await _ctx(client, "decline-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "decline-b@example.com")
    c_token, _, _ = await _ctx(client, "decline-c@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)

    async def locked(*_args, **_kwargs):
        raise AssertionError("a refused caller must not take the families' locks")

    monkeypatch.setattr("app.api.connections.lock_connection_sides", locked)
    # An outsider, the family that asked, and a connection that doesn't exist.
    for token, connection_id in ((c_token, conn_id), (a_token, conn_id), (a_token, uuid.uuid4())):
        r = await client.post(f"/connections/{connection_id}/reject", headers=_auth(token))
        assert (r.status_code, r.text) == (404, '{"detail":"connection not found"}')


@pytest.mark.asyncio
async def test_a_role_lost_while_waiting_for_the_locks_refuses(client, monkeypatch):
    from app.api import connections

    a_token, a_unit, _ = await _ctx(client, "lost-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "lost-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    real = connections.lock_connection_sides

    async def demoted_meanwhile(session, *args, **kwargs):
        membership = await session.scalar(
            select(Membership).where(Membership.family_id == uuid.UUID(a_unit))
        )
        membership.role = Role.viewer
        await session.flush()
        return await real(session, *args, **kwargs)

    monkeypatch.setattr(connections, "lock_connection_sides", demoted_meanwhile)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}", headers=_auth(a_token)
    )
    assert r.status_code == 404, r.text
