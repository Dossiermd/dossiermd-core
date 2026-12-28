"""Family audit regressions.

- Disconnect switches every emergency grant between the pair off. While its connection is no
  longer accepted the grant is frozen: the owner can switch it off but not back on, and cannot
  change its terms (the ex-family's request history renders the live grant). The other family
  must not be able to list a dead connection's grants either: that would show them the person's
  name and the grant's terms again after the relationship ended.
- Disconnect severs the connection's identity links, which clears ``linked_unit_name`` in BOTH
  families. Both families must be told (``members``) after commit, in either mode, or the
  "Linked · X" badges and "+N connected" stay stale.
- Revoking a connection that was never accepted just cancels the request: "keep their people"
  copies nobody, even when the other family's people reach this tree through a third family.

Every non-guard test here failed before its fix.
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
from app.models.breakglass import BreakGlassGrant
from tests.connection_side import home_family
from tests.recording_bus import RecordingBus
from tests.test_breakglass import _setup
from tests.test_connected_tree_scope import _three_households
from tests.test_disconnect_consequences import (
    _auth,
    _grant,
    _grants,
    _linked_families,
    _request,
)

FROZEN_MSG = "this connection has ended — emergency access can only be switched off"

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


async def _available(client, token: str, conn_id: str) -> list[dict]:
    family_id = await home_family(client, token)
    r = await client.get(
        f"/connections/{conn_id}/break-glass-grants?family_id={family_id}", headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _patch_grant(client, owner_tok: str, owner_fid: str, grant_id: str, body: dict):
    return await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json=body,
        headers=_auth(owner_tok),
    )


async def _set_active(client, owner_tok: str, owner_fid: str, grant_id: str, active: bool):
    return await _patch_grant(client, owner_tok, owner_fid, grant_id, {"active": active})


async def _history(client, token: str, conn_id: str) -> list[tuple]:
    """The grantee's own request history, as the fields that show the grant's terms."""
    family_id = await home_family(client, token)
    r = await client.get(
        f"/connections/{conn_id}/break-glass?family_id={family_id}", headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    return [(q["member_name"], q["sections"], q["include_private"], q["status"]) for q in r.json()]


# --- break-glass grants after disconnect ----------------------------------------------


@pytest.mark.asyncio
async def test_owner_cannot_switch_a_grant_back_on_after_disconnect(client):
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "reon")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={owner_fid}", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text

    resp = await _set_active(client, owner_tok, owner_fid, grant_id, True)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == FROZEN_MSG
    assert [g["active"] for g in await _grants(client, owner_tok, owner_fid)] == [False]
    # The ex-family sees nothing about the person or the grant's terms.
    assert await _available(client, grantee_tok, conn_id) == []


@pytest.mark.asyncio
async def test_a_dead_connections_grants_are_not_listed_to_the_other_family(client):
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "deadlist")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={owner_fid}", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    # An active grant left on the dead connection by any other path (a row written before
    # the disconnect backfill, a future writer that forgets the check): the list is the
    # boundary, so it must not rely on every writer keeping grants switched off.
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(grant_id))
        grant.active = True
        await session.commit()

    assert await _available(client, grantee_tok, conn_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        {"sections": ["profile"], "include_private": True},
        {"delay_hours": 1},
        {"link_expires_days": 3},
    ],
    ids=["terms", "delay", "expiry"],
)
async def test_a_dead_connections_grant_terms_are_frozen(client, edit):
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "frozen")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    await _request(client, grantee_tok, conn_id, owner_self)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={owner_fid}", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    grants_before = await _grants(client, owner_tok, owner_fid)
    history_before = await _history(client, grantee_tok, conn_id)
    assert history_before and history_before[0][1:3] == ([], False), history_before

    resp = await _patch_grant(client, owner_tok, owner_fid, grant_id, edit)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == FROZEN_MSG
    assert await _grants(client, owner_tok, owner_fid) == grants_before
    # The ex-family's own request history still shows the terms as they were at disconnect.
    assert await _history(client, grantee_tok, conn_id) == history_before


@pytest.mark.asyncio
async def test_a_dead_connections_grant_can_still_be_switched_off(client):
    """Guard (passes before the fix): the freeze never blocks cutting access."""
    owner_tok, owner_fid, owner_self, _, _, conn_id = await _setup(client, "deadoff")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={owner_fid}", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text

    off = await _set_active(client, owner_tok, owner_fid, grant_id, False)

    assert off.status_code == 200 and off.json()["active"] is False, off.text


@pytest.mark.asyncio
async def test_a_live_grant_can_still_be_switched_off_and_on(client):
    """Guard (passes before the fix): the refusal is only for a connection that has ended."""
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "toggle")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)

    off = await _set_active(client, owner_tok, owner_fid, grant_id, False)
    assert off.status_code == 200 and off.json()["active"] is False, off.text
    assert await _available(client, grantee_tok, conn_id) == []
    on = await _set_active(client, owner_tok, owner_fid, grant_id, True)
    assert on.status_code == 200 and on.json()["active"] is True, on.text
    assert [g["id"] for g in await _available(client, grantee_tok, conn_id)] == [grant_id]


# --- disconnect tells both families their linked people changed ---------------------------


async def _linked_names(client, token: str, unit_id: str) -> dict[str, str | None]:
    r = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert r.status_code == 200, r.text
    return {m["id"]: m.get("linked_unit_name") for m in r.json()}


def _first_index(log: list[tuple], entry: tuple) -> int:
    return next(i for i, e in enumerate(log) if e == entry)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["preserve", "remove"])
async def test_disconnect_publishes_members_to_both_families(client, bus, mode):
    a_tok, a_unit, _ann, b_tok, b_unit, bob, conn_id = await _linked_families(client, f"mem-{mode}")
    a_dad = next(
        mid for mid, name in (await _linked_names(client, a_tok, a_unit)).items() if name
    )  # A's "Dad" is linked to B's Bob
    assert (await _linked_names(client, b_tok, b_unit))[bob] is not None

    bus.events.clear()
    bus.log.clear()
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={a_unit}&mode={mode}", headers=_auth(a_tok)
    )
    assert r.status_code == 200, r.text

    # The disconnect changed both families' member rows as the clients read them...
    assert (await _linked_names(client, a_tok, a_unit))[a_dad] is None
    assert (await _linked_names(client, b_tok, b_unit))[bob] is None
    # ...so both are told, and only after the change is committed.
    commit = _first_index(bus.log, ("commit",))
    for fid in (a_unit, b_unit):
        assert (fid, "members") in bus.events, (fid, bus.events)
        assert _first_index(bus.log, ("publish", fid, "members")) > commit, bus.log


# --- cancelling a connection request is not a disconnect ----------------------------------


@pytest.mark.asyncio
async def test_revoking_a_pending_request_with_keep_copies_nobody(client):
    """A–B and B–C are connected and identity-linked, so C's blood relatives of Ann already
    reach A's tree through B. A then asks C to connect and cancels before C answers, with
    mode=preserve (what the Sharing overview's disconnect dialog sent by default). Nothing was
    ever shared over a request, so nothing is copied: the request is simply cancelled."""
    s = await _three_households(client, "pendkeep")
    req = await client.post(
        f"/units/{s.a_unit}/connections",
        json={"target_family_id": s.c_unit},
        headers=_auth(s.a_token),
    )
    assert req.status_code == 201, req.text
    conn_id = req.json()["id"]
    assert req.json()["status"] == "pending"
    before = await client.get(f"/families/{s.a_unit}/members", headers=_auth(s.a_token))
    names_before = sorted(m["display_name"] for m in before.json())

    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={s.a_unit}&mode=preserve",
        headers=_auth(s.a_token),
    )

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "revoked"
    after = await client.get(f"/families/{s.a_unit}/members", headers=_auth(s.a_token))
    assert sorted(m["display_name"] for m in after.json()) == names_before
    # The request is gone: off the Sharing overview, and it can't be revoked twice.
    overview = await client.get(f"/families/{s.a_unit}/shares/overview", headers=_auth(s.a_token))
    assert overview.status_code == 200, overview.text
    assert conn_id not in {i["id"] for i in overview.json()["items"]}
    again = await client.post(
        f"/connections/{conn_id}/revoke?family_id={s.a_unit}", headers=_auth(s.a_token)
    )
    assert again.status_code == 409, again.text
    # The audit trail doesn't claim people were kept.
    async with db.SessionLocal() as session:
        reason = (
            await session.execute(
                select(AuditLog.reason).where(
                    AuditLog.action == AuditAction.connection_revoke,
                    AuditLog.resource == conn_id,
                )
            )
        ).scalar_one()
    assert "preserved" not in reason, reason
