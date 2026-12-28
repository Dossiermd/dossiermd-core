"""Break-glass release gate, lost-link reissue and post-commit realtime.

- Releasing mints a password-less (possibly Tier-2) one-time URL, so only an owner/admin of
  the requesting family may trigger it; any other member's poll is a pure read.
- An owner/admin can replace a lost link: same scope, same expiry, the previous link stops
  working, no new veto window — and never once access has ended.
- Every break-glass change reaches BOTH families' realtime channels, after commit.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import app.api.breakglass as breakglass_api
import app.db as db
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import FamilyMember, Membership, Role
from app.models.report import ProfileShareLink
from app.models.schedule import Notification
from app.models.user import User
from tests.capability_client import report_content
from tests.capability_helpers import HandleStore, link_token
from tests.connection_code_support import current_for
from tests.connection_side import home_family
from tests.recording_bus import RecordingBus
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    reviewed_template,
)
from tests.test_breakglass import _add_co_member, _connect, _register, _setup

pytestmark = pytest.mark.usefixtures("enforced_mode", "patient_hsm")

# Every grantee-side emergency refusal is this one 404, whatever ended access.
REISSUE_REFUSED = "This report is unavailable."


class _Bus(RecordingBus):
    over_limit = False  # True: every rate-limit bucket reads as already exhausted

    async def eval(self, *args):
        return 11 if self.over_limit else await super().eval(*args)


@pytest.fixture
def bus(client, monkeypatch):
    b = _Bus()
    original_commit = AsyncSession.commit

    async def _commit(self):
        b.log.append(("commit",))
        return await original_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", _commit)
    app.dependency_overrides[get_redis] = lambda: b
    yield b
    app.dependency_overrides.pop(get_redis, None)


def _reset(bus: _Bus) -> None:
    bus.events.clear()
    bus.log.clear()


def _commit_before_first_publish(log: list[tuple]) -> bool:
    first = next(i for i, entry in enumerate(log) if entry[0] == "publish")
    return ("commit",) in log[:first]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _grant(client, owner_tok, owner_fid, member_id, conn_id, **terms) -> str:
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": member_id, "connection_id": conn_id, **terms},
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


async def _poll(client, token, conn_id) -> list[dict]:
    family_id = await home_family(client, token)
    r = await client.get(
        f"/connections/{conn_id}/break-glass?family_id={family_id}", headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _incoming(client, owner_tok, owner_fid) -> list[dict]:
    r = await client.get(f"/families/{owner_fid}/break-glass-requests", headers=_auth(owner_tok))
    assert r.status_code == 200, r.text
    return r.json()


async def _report_status(client, url: str) -> int:
    """Read the released link as its holder would (open, then the handle). The
    ``bus`` fixture replaces the store with a publish recorder, so the read uses its own
    handle store and puts the recorder back."""
    previous = app.dependency_overrides.get(get_redis)
    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    try:
        return (await report_content(client, link_token(url))).status_code
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


async def _released(client, tag: str, **terms):
    """Owner grants (delay 0), the grantee admin requests and polls: the released request."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(client, tag)
    grant_id = await _grant(
        client, owner_tok, owner_fid, owner_self, conn_id, **{"delay_hours": 0, **terms}
    )
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    polled = await _poll(client, grantee_tok, conn_id)
    assert polled[0]["status"] == "released" and polled[0]["url"], polled
    return {
        "owner_tok": owner_tok,
        "owner_fid": owner_fid,
        "owner_self": owner_self,
        "grantee_tok": grantee_tok,
        "grantee_fid": grantee_fid,
        "conn_id": conn_id,
        "grant_id": grant_id,
        "req_id": req_id,
        "url": polled[0]["url"],
    }


async def _reissue(client, token, conn_id, req_id):
    family_id = await home_family(client, token)
    return await client.post(
        f"/connections/{conn_id}/break-glass/{req_id}/reissue?family_id={family_id}",
        headers=_auth(token),
    )


async def _link_count() -> int:
    async with db.SessionLocal() as session:
        return (await session.execute(select(func.count(ProfileShareLink.id)))).scalar_one()


async def _tracked_link(req_id: str) -> ProfileShareLink:
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        link = await session.get(ProfileShareLink, req.released_link_id)
        assert link is not None
        return link


@pytest.mark.parametrize("operation", ["release", "reissue"])
async def test_emergency_mint_freezes_all_connected_families_before_row_locks(client, operation):
    from app.services import breakglass

    owner_tok, owner_fid, mid, grantee_tok, grantee_fid, conn_id = await _setup(
        client, f"freeze-{operation}"
    )
    grant_id = await _grant(
        client, owner_tok, owner_fid, mid, conn_id, delay_hours=0, sections=["records"]
    )
    req_id = await _request(client, grantee_tok, conn_id, mid)
    old = None
    if operation == "reissue":
        await _poll(client, grantee_tok, conn_id)
        old = await _tracked_link(req_id)
    # A third connected family must be frozen with the bridge pair, not acquired
    # later by create_report_link after the grant lock or old-link revocation.
    third_tok, third_fid, _ = await _register(client, f"third-{operation}@example.com")
    await _connect(client, owner_tok, owner_fid, third_tok, third_fid)
    expected = {uuid.UUID(fid) for fid in (owner_fid, grantee_fid, third_fid)}
    observed = []
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        grant = await session.get(BreakGlassGrant, uuid.UUID(grant_id))
        old_link = await session.get(ProfileShareLink, old.id) if old else None
        connection = await session.get(UnitConnection, uuid.UUID(conn_id))
        actor_id = connection.responded_by_user_id

        def check_first_row_lock(state):
            if getattr(state.statement, "_for_update_arg", None) is not None and not observed:
                frozen = session.info.get("login_family_locks")
                assert frozen is not None, "freeze the complete set before the grant row lock"
                assert frozen[0] is session.sync_session.get_transaction()
                assert expected <= frozen[1]
                assert not session.new and not session.dirty and not session.deleted
                observed.append(True)

        event.listen(session.sync_session, "do_orm_execute", check_first_row_lock)
        if operation == "reissue":
            out = await breakglass.reissue_sealed_release(
                session,
                req=req,
                grant=grant,
                old_link=old_link,
                current=await current_for(session, actor_id),
            )
        else:
            released = {}
            req = await breakglass.resolve_request(
                session, req=req, current=await current_for(session, actor_id), released=released
            )
            out = released[req.id]
        assert out.snapshot is not None and req.status == "released"
        await session.commit()
    assert observed
    new = await _tracked_link(req_id)
    assert new.sections == "records"
    if old:
        assert new.id != old.id and new.expires_at == old.expires_at
        async with db.SessionLocal() as session:
            assert (await session.get(ProfileShareLink, old.id)).revoked_at is not None


@pytest.mark.parametrize("operation", ["release", "reissue"])
async def test_unknown_only_emergency_scope_is_unavailable_not_a_500(client, operation):
    """A grant/link scope this server no longer knows mints nothing and never broadens."""
    from fastapi import HTTPException

    from app.services import breakglass

    owner_tok, owner_fid, mid, grantee_tok, _grantee_fid, conn_id = await _setup(
        client, f"unknown-scope-{operation}"
    )
    grant_id = await _grant(
        client, owner_tok, owner_fid, mid, conn_id, delay_hours=0, sections=["records"]
    )
    req_id = await _request(client, grantee_tok, conn_id, mid)
    old = None
    if operation == "reissue":
        await _poll(client, grantee_tok, conn_id)
        old = await _tracked_link(req_id)
    async with db.SessionLocal() as session:
        if old:
            (await session.get(ProfileShareLink, old.id)).sections = "future_domain"
        else:
            (await session.get(BreakGlassGrant, uuid.UUID(grant_id))).sections = "future_domain"
        await session.commit()
    before = await _link_count()
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        grant = await session.get(BreakGlassGrant, uuid.UUID(grant_id))
        if operation == "reissue":
            old_link = await session.get(ProfileShareLink, old.id)
            actor_id = (await session.get(UnitConnection, uuid.UUID(conn_id))).responded_by_user_id
            with pytest.raises(HTTPException) as refused:
                await breakglass.reissue_sealed_release(
                    session,
                    req=req,
                    grant=grant,
                    old_link=old_link,
                    current=await current_for(session, actor_id),
                )
            assert (refused.value.status_code, refused.value.detail) == (
                404,
                "This report is unavailable.",
            )
            await session.rollback()
        else:
            req = await breakglass.resolve_request(
                session, req=req, current=await current_for(session, req.requested_by_user_id)
            )
            assert (req.status, req.released_link_id) == ("cancelled", None)
            await session.commit()
    assert await _link_count() == before
    if old:
        async with db.SessionLocal() as session:
            assert (await session.get(ProfileShareLink, old.id)).revoked_at is None


# --- release gate ------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", "member"])
async def test_non_admin_poll_cannot_release_or_consume_link(client, role, *, mail):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, f"gate-{role}"
    )
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    await _request(client, grantee_tok, conn_id, owner_self)
    co_tok = await _add_co_member(
        client, grantee_tok, grantee_fid, f"gate-{role}-co@example.com", role, mail=mail
    )

    # A non-admin poll is a pure read: nothing releases, no URL is minted or consumed.
    polled = await _poll(client, co_tok, conn_id)
    assert [(p["status"], p["emergency"]) for p in polled] == [("pending", None)]
    assert [r["status"] for r in await _incoming(client, owner_tok, owner_fid)] == ["pending"]

    # The grantee admin's poll still releases and receives the one-time URL.
    polled = await _poll(client, grantee_tok, conn_id)
    assert polled[0]["status"] == "released" and polled[0]["url"]
    assert await _report_status(client, polled[0]["url"]) == 200


@pytest.mark.asyncio
async def test_owner_can_still_veto_after_non_admin_poll(client, *, mail):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "veto-after-poll"
    )
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    viewer_tok = await _add_co_member(
        client, grantee_tok, grantee_fid, "veto-viewer@example.com", "viewer", mail=mail
    )
    await _poll(client, viewer_tok, conn_id)

    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200 and r.json()["status"] == "vetoed", r.text
    polled = await _poll(client, grantee_tok, conn_id)
    assert [(p["status"], p["emergency"]) for p in polled] == [("vetoed", None)]


async def _activity(client, token: str, family_id: str) -> list[tuple[str, str]]:
    """Who the family's activity log names on each emergency entry, in name order (SQLite's
    timestamps tie)."""
    r = await client.get(f"/families/{family_id}/audit?actor=people", headers=_auth(token))
    assert r.status_code == 200, r.text
    return sorted(
        (row["action"], row["actor_label"])
        for row in r.json()
        if row["action"] in ("break_glass_request", "break_glass_veto", "break_glass_release")
    )


@pytest.mark.asyncio
async def test_the_owner_sees_who_asked_and_who_received_the_report(client, *, mail):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "receiver"
    )
    co_tok = await _add_co_member(
        client, grantee_tok, grantee_fid, "receiver-co@example.com", "admin", mail=mail
    )
    co_id = (await client.get("/me", headers=_auth(co_tok))).json()["id"]
    confirmed = await client.post(
        f"/families/{grantee_fid}/memberships/{co_id}/confirm-role", headers=_auth(grantee_tok)
    )
    assert confirmed.status_code == 200, confirmed.text
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    await _request(client, grantee_tok, conn_id, owner_self)

    polled = await _poll(client, co_tok, conn_id)
    assert polled[0]["url"]
    # Reading the list again hands nothing over, so it adds no entry.
    assert (await _poll(client, grantee_tok, conn_id))[0].get("url") is None
    family = "Connected family: Grantee-Receiver"
    asked = ("break_glass_request", f"{family} · grantee-receiver")
    received = ("break_glass_release", f"{family} · receiver-co")
    assert await _activity(client, owner_tok, owner_fid) == [received, asked]

    # A replaced link names whoever took it.
    assert (await _reissue(client, grantee_tok, conn_id, polled[0]["id"])).status_code == 200
    replaced = ("break_glass_release", f"{family} · grantee-receiver")
    assert await _activity(client, owner_tok, owner_fid) == [replaced, received, asked]
    # Each entry holds the link it handed over, which securing the receiver's account ends.
    async with db.SessionLocal() as session:
        links = {str(link) for link in await session.scalars(select(ProfileShareLink.id))}
        entries = await session.scalars(
            select(AuditLog.evidence_ids).where(AuditLog.action == AuditAction.break_glass_release)
        )
        assert sorted(next(id for id in entry if id in links) for entry in entries) == sorted(links)


@pytest.mark.asyncio
async def test_the_activity_log_names_who_declined_a_request(client):
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "decliner")
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    assert await _activity(client, owner_tok, owner_fid) == [
        ("break_glass_request", "Connected family: Grantee-Decliner · grantee-decliner"),
        ("break_glass_veto", "owner-decliner"),
    ]


@pytest.mark.asyncio
async def test_the_activity_log_drops_the_family_name_with_the_connection(client):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "outsider"
    )
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    await _request(client, grantee_tok, conn_id, owner_self)
    left = await client.post(
        f"/connections/{conn_id}/revoke?family_id={grantee_fid}", headers=_auth(grantee_tok)
    )
    assert left.status_code == 200, left.text

    async def labels() -> dict[str, str]:
        r = await client.get(f"/families/{owner_fid}/audit?actor=people", headers=_auth(owner_tok))
        assert r.status_code == 200, r.text
        return {row["action"]: row["actor_label"] for row in r.json()}

    shown = await labels()
    # The other family's admin ended the connection, and with it the emergency grant.
    assert shown["break_glass_request"] == "Another family · grantee-outsider"
    assert shown["break_glass_grant_revoke"] == "Another family · grantee-outsider"
    # This family's own entries stay as they were.
    assert shown["break_glass_grant"] == "owner-outsider"

    async with db.SessionLocal() as session:
        asker = uuid.UUID((await client.get("/me", headers=_auth(grantee_tok))).json()["id"])
        await session.execute(delete(User).where(User.id == asker))
        await session.commit()
    assert (await labels())["break_glass_request"] == "Another family"


# --- a link follows the admin who received it --------------------------------------------


async def _received_by_co_admin(client, tag: str, *, mail) -> dict:
    """The grantee's owner asks, a second admin's poll receives the link."""
    owner_tok, owner_fid, owner_self, asker_tok, grantee_fid, conn_id = await _setup(client, tag)
    co_tok = await _add_co_member(
        client, asker_tok, grantee_fid, f"{tag}-co@example.com", "admin", mail=mail
    )
    ids = [
        uuid.UUID((await client.get("/me", headers=_auth(tok))).json()["id"])
        for tok in (asker_tok, co_tok)
    ]
    confirmed = await client.post(
        f"/families/{grantee_fid}/memberships/{ids[1]}/confirm-role", headers=_auth(asker_tok)
    )
    assert confirmed.status_code == 200, confirmed.text
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    req_id = await _request(client, asker_tok, conn_id, owner_self)
    [polled] = await _poll(client, co_tok, conn_id)
    assert polled["url"] and await _report_status(client, polled["url"]) == 200
    return {
        "asker_tok": asker_tok,
        "co_tok": co_tok,
        "asker": ids[0],
        "receiver": ids[1],
        "grantee_fid": uuid.UUID(grantee_fid),
        "conn_id": conn_id,
        "req_id": req_id,
        "url": polled["url"],
    }


async def _set_membership(world: dict, who: str, **values) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(Membership)
            .where(
                Membership.user_id == world[who],
                Membership.family_id == world["grantee_fid"],
            )
            .values(**values)
        )
        await session.commit()


@pytest.mark.asyncio
async def test_a_link_stops_and_starts_with_its_receivers_role(client, *, mail):
    world = await _received_by_co_admin(client, "follows", mail=mail)
    for lost in ({"role": Role.member}, {"role": Role.viewer, "pending_role": Role.admin}):
        await _set_membership(world, "receiver", **lost)
        assert await _report_status(client, world["url"]) == 404, lost
        await _set_membership(world, "receiver", role=Role.admin, pending_role=None)
        assert await _report_status(client, world["url"]) == 200, lost

    async with db.SessionLocal() as session:
        await session.execute(
            delete(Membership).where(
                Membership.user_id == world["receiver"],
                Membership.family_id == world["grantee_fid"],
            )
        )
        await session.commit()
    assert await _report_status(client, world["url"]) == 404


@pytest.mark.asyncio
async def test_a_link_stops_when_its_receivers_login_is_gone(client, *, mail):
    world = await _received_by_co_admin(client, "gone", mail=mail)
    async with db.SessionLocal() as session:
        await session.execute(
            update(BreakGlassRequest)
            .where(BreakGlassRequest.id == uuid.UUID(world["req_id"]))
            .values(received_by_user_id=None)
        )
        await session.commit()
    assert await _report_status(client, world["url"]) == 404

    # Another admin can still replace it, and the new link follows them.
    replaced = await _reissue(client, world["asker_tok"], world["conn_id"], world["req_id"])
    assert replaced.status_code == 200, replaced.text
    assert await _report_status(client, replaced.json()["url"]) == 200
    await _set_membership(world, "receiver", role=Role.member)
    assert await _report_status(client, replaced.json()["url"]) == 200
    await _set_membership(world, "asker", role=Role.member)
    assert await _report_status(client, replaced.json()["url"]) == 404


@pytest.mark.asyncio
async def test_a_link_outlives_the_role_of_whoever_asked(client, *, mail):
    world = await _received_by_co_admin(client, "asker", mail=mail)
    await _set_membership(world, "asker", role=Role.member)
    assert await _report_status(client, world["url"]) == 200


@pytest.mark.asyncio
async def test_an_admin_who_may_not_receive_leaves_the_request_for_another(
    client, monkeypatch, *, mail
):
    from app.services import breakglass

    owner_tok, owner_fid, owner_self, asker_tok, grantee_fid, conn_id = await _setup(
        client, "switched-off"
    )
    co_tok = await _add_co_member(
        client, asker_tok, grantee_fid, "switched-co@example.com", "admin", mail=mail
    )
    co_id = uuid.UUID((await client.get("/me", headers=_auth(co_tok))).json()["id"])
    await client.post(
        f"/families/{grantee_fid}/memberships/{co_id}/confirm-role", headers=_auth(asker_tok)
    )
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    req_id = await _request(client, asker_tok, conn_id, owner_self)
    real = breakglass.break_glass_enabled

    async def off_for_co(session, user_id, family_id):
        return user_id != co_id and await real(session, user_id, family_id)

    monkeypatch.setattr(breakglass, "break_glass_enabled", off_for_co)
    async with db.SessionLocal() as session:
        req = await breakglass.resolve_request(
            session,
            req=await session.get(BreakGlassRequest, uuid.UUID(req_id)),
            current=await current_for(session, co_id),
        )
        assert (req.status, req.released_link_id, req.received_by_user_id) == (
            "pending",
            None,
            None,
        )
    [polled] = await _poll(client, asker_tok, conn_id)
    assert polled["status"] == "released" and polled["url"]


@pytest.mark.parametrize("operation", ["release", "reissue"])
async def test_an_ended_session_receives_no_link(client, operation):
    """Securing an account ends its sessions first. A release that was waiting for the family
    locks meanwhile must not hand the account a link."""
    from fastapi import HTTPException

    from app.services import breakglass

    owner_tok, owner_fid, mid, grantee_tok, _, conn_id = await _setup(client, f"ended-{operation}")
    grant_id = await _grant(client, owner_tok, owner_fid, mid, conn_id, delay_hours=0)
    req_id = await _request(client, grantee_tok, conn_id, mid)
    if operation == "reissue":
        await _poll(client, grantee_tok, conn_id)
    receiver = uuid.UUID((await client.get("/me", headers=_auth(grantee_tok))).json()["id"])
    before = await _link_count()
    async with db.SessionLocal() as session:
        current = await current_for(session, receiver)
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        grant = await session.get(BreakGlassGrant, uuid.UUID(grant_id))
        old = (
            await session.get(ProfileShareLink, req.released_link_id)
            if operation == "reissue"
            else None
        )
        async with db.SessionLocal() as other:
            await other.execute(
                update(User).where(User.id == receiver).values(token_version=User.token_version + 1)
            )
            await other.commit()
        with pytest.raises(HTTPException) as refused:
            if old is not None:
                await breakglass.reissue_sealed_release(
                    session, req=req, grant=grant, old_link=old, current=current
                )
            else:
                await breakglass.resolve_request(session, req=req, current=current)
        assert refused.value.status_code == 401
        await session.rollback()
    assert await _link_count() == before
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        assert req.status == ("released" if operation == "reissue" else "pending")


@pytest.mark.parametrize("write", ["create", "edit", "request", "snapshot"])
async def test_an_ended_session_writes_no_emergency_access(client, monkeypatch, write):
    """The account is secured after the request signed in and before it holds the family locks."""
    from app.services import breakglass

    owner_tok, owner_fid, mid, grantee_tok, grantee_fid, conn_id = await _setup(
        client, f"late-{write}"
    )
    grant_id = None
    if write != "create":
        grant_id = await _grant(client, owner_tok, owner_fid, mid, conn_id, delay_hours=24)
    token = grantee_tok if write == "request" else owner_tok
    login = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    module, name = {
        "create": (breakglass_api, "lock_source_egress_families"),
        "edit": (breakglass_api, "lock_grant"),
        "request": (breakglass, "_locked_grant"),
        "snapshot": (breakglass, "lock_grant"),
    }[write]
    lock = getattr(module, name)

    async def secured_before_the_lock(*args, **kwargs):
        async with db.SessionLocal() as other:
            await other.execute(
                update(User).where(User.id == login).values(token_version=User.token_version + 1)
            )
            await other.commit()
        return await lock(*args, **kwargs)

    monkeypatch.setattr(module, name, secured_before_the_lock)
    grants = f"/families/{owner_fid}/break-glass-grants"
    if write == "create":
        r = await client.post(
            grants,
            json={"member_id": mid, "connection_id": conn_id, "delay_hours": 24},
            headers=_auth(token),
        )
    elif write == "edit":
        r = await client.patch(
            f"{grants}/{grant_id}", json={"link_expires_days": 3}, headers=_auth(token)
        )
    elif write == "request":
        r = await client.post(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            json={"member_id": mid},
            headers=_auth(token),
        )
    else:
        r = await client.post(
            f"/families/{owner_fid}/breakglass/grants/{grant_id}/snapshot/prepare",
            headers=_auth(token),
        )
    assert r.status_code == 401, r.text
    async with db.SessionLocal() as session:
        rows = list(await session.scalars(select(BreakGlassGrant)))
        assert [row.link_expires_days == 3 for row in rows] == (
            [] if write == "create" else [False]
        )
        assert await session.scalar(select(func.count(BreakGlassRequest.id))) == 0


@pytest.mark.parametrize(
    ("write", "change", "refused"),
    [
        ("create", "demoted", 404),
        ("save again", "demoted", 403),
        ("edit", "demoted", 403),
        ("save again", "disconnected", 409),
    ],
)
async def test_a_grant_write_reads_the_role_and_connection_under_the_lock(
    client, monkeypatch, write, change, refused
):
    owner_tok, owner_fid, mid, _, _, conn_id = await _setup(client, f"moved-{refused}-{write[:4]}")
    grant_id = None
    if write != "create":
        grant_id = await _grant(client, owner_tok, owner_fid, mid, conn_id, delay_hours=24)
    login = uuid.UUID((await client.get("/me", headers=_auth(owner_tok))).json()["id"])
    name = "lock_source_egress_families" if write == "create" else "lock_grant"
    lock = getattr(breakglass_api, name)

    async def changed_before_the_lock(*args, **kwargs):
        async with db.SessionLocal() as other:
            await other.execute(
                update(Membership).where(Membership.user_id == login).values(role=Role.member)
                if change == "demoted"
                else update(UnitConnection)
                .where(UnitConnection.id == uuid.UUID(conn_id))
                .values(status=ConnectionStatus.revoked)
            )
            await other.commit()
        return await lock(*args, **kwargs)

    monkeypatch.setattr(breakglass_api, name, changed_before_the_lock)
    grants = f"/families/{owner_fid}/break-glass-grants"
    if write == "edit":
        r = await client.patch(
            f"{grants}/{grant_id}", json={"link_expires_days": 3}, headers=_auth(owner_tok)
        )
    else:
        r = await client.post(
            grants,
            json={
                "member_id": mid,
                "connection_id": conn_id,
                "delay_hours": 24,
                "link_expires_days": 3,
            },
            headers=_auth(owner_tok),
        )
    assert r.status_code == refused, r.text
    async with db.SessionLocal() as session:
        kept = list(await session.scalars(select(BreakGlassGrant.link_expires_days)))
        assert 3 not in kept and len(kept) == (write != "create")


# --- realtime ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_break_glass_grant_changes_reach_the_grantee_family(client, bus):
    owner_tok, owner_fid, owner_self, _, grantee_fid, conn_id = await _setup(client, "grant-rt")
    both = {(grantee_fid, "break-glass"), (owner_fid, "break-glass")}

    _reset(bus)
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    assert both <= set(bus.events), bus.events

    _reset(bus)
    r = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"active": False},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 200, r.text
    assert both <= set(bus.events), bus.events

    _reset(bus)
    r = await client.delete(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}", headers=_auth(owner_tok)
    )
    assert r.status_code == 204, r.text
    assert both <= set(bus.events), bus.events


@pytest.mark.asyncio
async def test_break_glass_request_veto_and_release_publish_after_commit_to_both_families(
    client, bus
):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "req-rt"
    )
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)

    _reset(bus)
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    assert {
        (owner_fid, "break-glass"),
        (owner_fid, "notifications"),
        (grantee_fid, "break-glass"),
    } <= set(bus.events), bus.events
    assert _commit_before_first_publish(bus.log), bus.log

    _reset(bus)
    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    assert {(owner_fid, "break-glass"), (grantee_fid, "break-glass")} <= set(bus.events)
    assert _commit_before_first_publish(bus.log), bus.log

    # Re-grant with no window (upserts the same grant) and let the grantee admin release it.
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=0)
    await _request(client, grantee_tok, conn_id, owner_self)
    _reset(bus)
    polled = await _poll(client, grantee_tok, conn_id)
    assert any(p["status"] == "released" and p.get("url") for p in polled), polled
    assert {
        (owner_fid, "break-glass"),
        (grantee_fid, "break-glass"),
        (grantee_fid, "notifications"),
    } <= set(bus.events), bus.events
    assert _commit_before_first_publish(bus.log), bus.log


@pytest.mark.asyncio
async def test_veto_stands_when_the_grant_is_deleted_right_after_it(client, bus, monkeypatch):
    """The owner deletes the grant between the veto's commit and the handler's post-commit
    read (its requests cascade away with it). The veto already stands: the handler must
    answer 200 and still tell the owner's clients, not fail with a 500."""
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "veto-race")
    grant_id = uuid.UUID(
        await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    )
    req_id = await _request(client, grantee_tok, conn_id, owner_self)

    armed = False
    real_veto = breakglass_api.veto_request

    async def _veto_then_arm(session, **kw):
        nonlocal armed
        await real_veto(session, **kw)
        armed = True

    commit = AsyncSession.commit  # the bus fixture's recording wrapper

    async def _commit_then_delete_grant(self):
        nonlocal armed
        await commit(self)
        if armed:
            armed = False
            async with db.SessionLocal() as other:
                await other.execute(delete(BreakGlassGrant).where(BreakGlassGrant.id == grant_id))
                await commit(other)

    monkeypatch.setattr(breakglass_api, "veto_request", _veto_then_arm)
    monkeypatch.setattr(AsyncSession, "commit", _commit_then_delete_grant)
    _reset(bus)
    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "vetoed"
    assert (owner_fid, "break-glass") in bus.events, bus.events
    async with db.SessionLocal() as session:
        assert await session.get(BreakGlassGrant, grant_id) is None  # the race really happened


@pytest.mark.asyncio
async def test_a_veto_that_loses_to_a_release_says_released(client, monkeypatch):
    """The link went out between the handler's read and the veto: never report it stopped."""
    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "veto-late")
    await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    real_veto = breakglass_api.veto_request

    async def _released_first(session, **kw):
        async with db.SessionLocal() as other:
            await other.execute(
                update(BreakGlassRequest)
                .where(BreakGlassRequest.id == uuid.UUID(req_id))
                .values(status="released")
            )
            await other.commit()
        await real_veto(session, **kw)

    monkeypatch.setattr(breakglass_api, "veto_request", _released_first)
    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "released"


# --- reissue -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reissue_returns_a_fresh_link_and_revokes_the_previous(client, bus):
    s = await _released(
        client, "reissue", sections=["records"], include_private=True, link_expires_days=3
    )
    assert await _report_status(client, s["url"]) == 200
    old = await _tracked_link(s["req_id"])
    # The owner WIDENS the grant after release (more sections, private still on): the link stays
    # live, and a reissue still copies the RELEASED link's scope, not the grant's current terms.
    # (A narrowing ends the link instead — see the narrowing tests below.)
    r = await client.patch(
        f"/families/{s['owner_fid']}/break-glass-grants/{s['grant_id']}",
        json={"sections": ["profile", "records", "labs"], "include_private": True},
        headers=_auth(s["owner_tok"]),
    )
    assert r.status_code == 200, r.text

    _reset(bus)
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "released"
    assert body["url"] and body["url"] != s["url"]
    assert await _report_status(client, s["url"]) == 404
    assert await _report_status(client, body["url"]) == 200

    new = await _tracked_link(s["req_id"])
    assert new.id != old.id
    assert new.expires_at == old.expires_at
    assert new.sections == old.sections
    assert new.include_tier2 == old.include_tier2 is True
    assert new.condition_ids == old.condition_ids
    assert new.window_days == old.window_days
    assert {(s["owner_fid"], "break-glass"), (s["grantee_fid"], "break-glass")} <= set(bus.events)
    assert _commit_before_first_publish(bus.log), bus.log


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", "member"])
async def test_reissue_is_owner_admin_only(client, role, *, mail):
    s = await _released(client, f"reissue-{role}")
    co_tok = await _add_co_member(
        client,
        s["grantee_tok"],
        s["grantee_fid"],
        f"reissue-{role}-co@example.com",
        role,
        mail=mail,
    )
    before = await _link_count()

    # A real request id and a random one get the same 404: the role check runs before the
    # request is looked up, so a non-admin learns nothing about which requests exist.
    for req_id in (s["req_id"], str(uuid.uuid4())):
        r = await _reissue(client, co_tok, s["conn_id"], req_id)
        assert (r.status_code, r.json()["detail"]) == (404, "connection not found"), r.text
    assert await _report_status(client, s["url"]) == 200
    assert await _link_count() == before


async def _force_ended_state(ended: str, s: dict) -> None:
    """Write the ended state straight to the DB, leaving the released link LIVE — the states a
    veto or disconnect racing a release can leave behind. The link check can't be what refuses
    these, so each case pins one of the other eligibility checks on its own."""
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(s["req_id"]))
        if ended in ("forced_vetoed", "forced_cancelled"):
            req.status = ended.removeprefix("forced_")
        elif ended == "forced_grant_off":
            (await session.get(BreakGlassGrant, req.grant_id)).active = False
        else:  # forced_disconnected
            conn = await session.get(UnitConnection, uuid.UUID(s["conn_id"]))
            conn.status = ConnectionStatus.revoked
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ended",
    [
        "grant_off",
        "disconnected",
        "link_expired",
        "still_pending",
        "vetoed",
        "forced_vetoed",
        "forced_cancelled",
        "forced_grant_off",
        "forced_disconnected",
    ],
)
async def test_reissue_is_refused_once_access_has_ended(client, ended):
    if ended in ("still_pending", "vetoed"):
        owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(
            client, f"refuse-{ended}"
        )
        await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
        req_id = await _request(client, grantee_tok, conn_id, owner_self)
        if ended == "vetoed":
            r = await client.post(
                f"/families/{owner_fid}/break-glass-requests/{req_id}/veto",
                headers=_auth(owner_tok),
            )
            assert r.status_code == 200, r.text
    else:
        s = await _released(client, f"refuse-{ended}")
        owner_tok, grantee_tok, conn_id, req_id = (
            s["owner_tok"],
            s["grantee_tok"],
            s["conn_id"],
            s["req_id"],
        )
        if ended == "grant_off":
            r = await client.patch(
                f"/families/{s['owner_fid']}/break-glass-grants/{s['grant_id']}",
                json={"active": False},
                headers=_auth(owner_tok),
            )
            assert r.status_code == 200, r.text
        elif ended == "disconnected":
            r = await client.post(
                f"/connections/{conn_id}/revoke?family_id={s['owner_fid']}",
                headers=_auth(owner_tok),
            )
            assert r.status_code == 200, r.text
        elif ended.startswith("forced_"):
            await _force_ended_state(ended, s)
            # The row still has an unexpired token, but current bridge authority
            # now closes public access too; the reissue check remains independent.
            assert await _report_status(client, s["url"]) == 404
        else:  # link_expired
            async with db.SessionLocal() as session:
                req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
                link = await session.get(ProfileShareLink, req.released_link_id)
                link.expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
                await session.commit()

    before = await _link_count()
    r = await _reissue(client, grantee_tok, conn_id, req_id)
    assert r.status_code == 404, r.text
    assert r.json() == {"detail": REISSUE_REFUSED}
    assert await _link_count() == before


@pytest.mark.asyncio
async def test_reissue_rejects_a_request_from_another_connection(client):
    # Owner O is connected to G1 (conn1) and G2 (conn2); O released a link to G2 on conn2.
    s = await _released(client, "foreign")
    g1_tok, g1_fid, g1_self = await _register(client, "grantee1-foreign@example.com")
    conn1 = await _connect(client, s["owner_tok"], s["owner_fid"], g1_tok, g1_fid)
    # And a request whose grant G1 owns (O requests access to G1's person on conn1).
    await _grant(client, g1_tok, g1_fid, g1_self, conn1, delay_hours=24)
    own_side_req = await _request(client, s["owner_tok"], conn1, g1_self)
    before = await _link_count()

    for req_id in (s["req_id"], own_side_req, str(uuid.uuid4())):
        r = await _reissue(client, g1_tok, conn1, req_id)
        assert r.status_code == 404, r.text
        assert r.json() == {"detail": REISSUE_REFUSED}
    assert await _report_status(client, s["url"]) == 200
    assert await _link_count() == before


@pytest.mark.asyncio
async def test_reissue_is_rate_limited(client, bus):
    """10 reissues per hour per user. Past the limit nothing is minted or revoked."""
    s = await _released(client, "reissue-limit")
    before = await _link_count()

    bus.over_limit = True
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    bus.over_limit = False
    assert r.status_code == 429, r.text
    assert await _link_count() == before
    assert await _report_status(client, s["url"]) == 200


# --- A narrowed grant ends the wider released link; history shows what was released ---


async def _edit_grant(client, s: dict, how: str, **terms) -> dict:
    """Change a released grant's terms the way a client does: re-saving it through the POST
    upsert (every first-party client), or a direct PATCH."""
    if how == "post":
        body = {
            "member_id": s["owner_self"],
            "connection_id": s["conn_id"],
            "delay_hours": 0,
            **terms,
        }
        r = await client.post(
            f"/families/{s['owner_fid']}/break-glass-grants",
            json=body,
            headers=_auth(s["owner_tok"]),
        )
        assert r.status_code == 201, r.text
    else:
        r = await client.patch(
            f"/families/{s['owner_fid']}/break-glass-grants/{s['grant_id']}",
            json=terms,
            headers=_auth(s["owner_tok"]),
        )
        assert r.status_code == 200, r.text
    return r.json()


async def _owner_grant(client, s: dict) -> dict:
    r = await client.get(
        f"/families/{s['owner_fid']}/break-glass-grants", headers=_auth(s["owner_tok"])
    )
    assert r.status_code == 200, r.text
    return next(g for g in r.json() if g["id"] == s["grant_id"])


async def _live_tier2_links(grant_id: str) -> int:
    async with db.SessionLocal() as session:
        return (
            await session.execute(
                select(func.count(ProfileShareLink.id))
                .join(BreakGlassRequest, BreakGlassRequest.released_link_id == ProfileShareLink.id)
                .where(
                    BreakGlassRequest.grant_id == uuid.UUID(grant_id),
                    ProfileShareLink.revoked_at.is_(None),
                    ProfileShareLink.include_tier2.is_(True),
                )
            )
        ).scalar_one()


async def _ready_bells(grantee_fid: str, req_id: str) -> int:
    async with db.SessionLocal() as session:
        return (
            await session.execute(
                select(func.count(Notification.id)).where(
                    Notification.family_id == uuid.UUID(grantee_fid),
                    Notification.kind == "break_glass",
                    Notification.source_record_id == uuid.UUID(req_id),
                )
            )
        ).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["post", "patch"])
async def test_turning_private_off_ends_the_released_private_link(client, bus, how):
    s = await _released(client, f"narrow-private-{how}", sections=["records"], include_private=True)
    old = await _tracked_link(s["req_id"])
    assert (await _owner_grant(client, s))["live_release"] == {
        "sections": ["records"],
        "include_private": True,
    }
    assert await _ready_bells(s["grantee_fid"], s["req_id"]) == 1

    _reset(bus)
    out = await _edit_grant(client, s, how, sections=["records"], include_private=False)
    assert out["live_release"] is None
    assert await _report_status(client, s["url"]) == 404
    assert await _live_tier2_links(s["grant_id"]) == 0
    assert await _ready_bells(s["grantee_fid"], s["req_id"]) == 0
    assert (s["grantee_fid"], "notifications") in bus.events, bus.events
    # The request keeps its status, as when the owner revokes a link directly; nothing re-mints.
    before = await _link_count()
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == 404 and r.json() == {"detail": REISSUE_REFUSED}, r.text
    assert await _link_count() == before
    assert await _live_tier2_links(s["grant_id"]) == 0
    async with db.SessionLocal() as session:
        assert (await session.get(BreakGlassRequest, uuid.UUID(s["req_id"]))).status == "released"
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.report_link_revoke)
            )
        ).scalars()
        # The reason is a fixed template; the ended link's id survives as audit evidence.
        assert any(str(old.id) in row.evidence_ids for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["post", "patch"])
async def test_taking_a_section_out_ends_the_link_and_a_reissue_never_brings_it_back(client, how):
    s = await _released(client, f"narrow-section-{how}", sections=["profile", "records"])
    await _edit_grant(client, s, how, sections=["profile"])
    assert await _report_status(client, s["url"]) == 404
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == 404 and r.json() == {"detail": REISSUE_REFUSED}, r.text


@pytest.mark.asyncio
async def test_all_sections_never_covers_cycle_so_it_ends_a_link_that_had_it(client):
    s = await _released(client, "narrow-cycle", sections=["records", "cycle"])
    assert (await _owner_grant(client, s))["live_release"]["sections"] == ["records", "cycle"]
    await _edit_grant(client, s, "post", sections=[])  # "all" = every section except cycle
    assert await _report_status(client, s["url"]) == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("how", "terms", "reissued"),
    [
        ("post", {"sections": ["profile", "records", "labs"], "include_private": True}, 200),
        ("patch", {"sections": ["profile", "records", "labs"]}, 200),
        # A new window makes new emergency keys, and the released copy opens only with the old.
        ("patch", {"delay_hours": 48, "link_expires_days": 1}, 404),
        ("post", {"sections": ["records"], "include_private": True, "delay_hours": 12}, 404),
        ("patch", {"include_private": True}, 200),
    ],
)
async def test_widening_or_a_window_change_keeps_the_released_link(
    client, bus, how, terms, reissued
):
    s = await _released(
        client, f"widen-{how}-{len(terms)}", sections=["records"], include_private=True
    )
    _reset(bus)
    out = await _edit_grant(client, s, how, **terms)
    assert out["live_release"] == {"sections": ["records"], "include_private": True}
    assert await _report_status(client, s["url"]) == 200
    assert (s["grantee_fid"], "notifications") not in bus.events, bus.events
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == reissued, r.text


@pytest.mark.asyncio
async def test_reissue_refuses_a_link_beyond_the_current_terms_and_leaves_it(client):
    """Defence in depth: a grant narrowed without going through the API (here a direct write)
    still never has its wider link re-minted."""
    s = await _released(client, "reissue-guard", sections=["records"], include_private=True)
    async with db.SessionLocal() as session:
        (await session.get(BreakGlassGrant, uuid.UUID(s["grant_id"]))).include_private = False
        await session.commit()
    before = await _link_count()
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == 404 and r.json() == {"detail": REISSUE_REFUSED}, r.text
    assert await _link_count() == before
    assert (await _tracked_link(s["req_id"])).revoked_at is None  # refused before retiring it


@pytest.mark.asyncio
async def test_reissue_keeps_the_real_expiry_and_its_audit_claims_no_default(client):
    s = await _released(client, "reissue-expiry", sections=["records"], link_expires_days=30)
    soon = datetime.datetime.now(datetime.UTC).replace(microsecond=0) + datetime.timedelta(hours=20)
    async with db.SessionLocal() as session:
        (
            await session.get(ProfileShareLink, (await _tracked_link(s["req_id"])).id)
        ).expires_at = soon
        await session.commit()
    r = await _reissue(client, s["grantee_tok"], s["conn_id"], s["req_id"])
    assert r.status_code == 200, r.text
    new = await _tracked_link(s["req_id"])
    assert new.expires_at.replace(tzinfo=datetime.UTC) == soon
    async with db.SessionLocal() as session:
        reasons = [
            row.reason
            for row in (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.report_link_create,
                        AuditLog.family_id == uuid.UUID(s["owner_fid"]),
                    )
                )
            ).scalars()
        ]
    assert len(reasons) == 2  # the release and the reissue
    assert all("30d" not in (reason or "") for reason in reasons), reasons


async def _request_row(client, token: str, path: str, req_id: str) -> dict:
    r = await client.get(path, headers=_auth(token))
    assert r.status_code == 200, r.text
    return next(row for row in r.json() if row["id"] == req_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_history_shows_what_was_released(client, disconnect):
    s = await _released(client, f"history-{disconnect}", sections=["records"], include_private=True)
    if disconnect:
        r = await client.post(
            f"/connections/{s['conn_id']}/revoke?family_id={s['owner_fid']}",
            headers=_auth(s["owner_tok"]),
        )
        assert r.status_code == 200, r.text
    else:  # widening keeps the link, and must not rewrite what the history says was released
        await _edit_grant(client, s, "patch", sections=["profile", "records", "labs"])
    for token, path in (
        (s["grantee_tok"], f"/connections/{s['conn_id']}/break-glass?family_id={s['grantee_fid']}"),
        (s["owner_tok"], f"/families/{s['owner_fid']}/break-glass-requests"),
    ):
        row = await _request_row(client, token, path, s["req_id"])
        assert (row["sections"], row["include_private"]) == (["records"], True)
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(s["req_id"]))
        assert (req.sections, req.include_private) == ("records", True)


@pytest.mark.asyncio
async def test_a_device_held_name_is_never_snapshotted_in_plaintext(client):
    """A device-held (tno_v3) family keeps the person's name in ``display_name_ciphertext`` and
    ``""`` at rest; only RAM may hold the decrypted name. The request snapshot is a Tier-0
    column, so it never copies that name: it stays NULL and the history reads the live value."""
    from app.services.breakglass import create_request

    owner_tok, owner_fid, owner_self, grantee_tok, _, conn_id = await _setup(client, "v3-name")
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    me = await client.get("/me", headers=_auth(grantee_tok))
    assert me.status_code == 200, me.text
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(owner_self))
        # As after hydration: the decrypted name in RAM beside the stored ciphertext.
        member.display_name = "Decrypted Name"
        member.display_name_ciphertext = b"sealed-name"
        grant = await session.get(BreakGlassGrant, uuid.UUID(grant_id))
        connection = await session.get(UnitConnection, uuid.UUID(conn_id))
        req = await create_request(
            session,
            connection=connection,
            grant=grant,
            current=await current_for(session, uuid.UUID(me.json()["id"])),
            reason=None,
        )
        assert req.member_name is None
        await session.flush()
        stored = await session.scalar(
            select(BreakGlassRequest.member_name).where(BreakGlassRequest.id == req.id)
        )
        assert stored is None
        await session.rollback()


@pytest.mark.asyncio
async def test_a_pending_request_shows_the_terms_a_release_will_use(client):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "pending-live"
    )
    grant_id = await _grant(
        client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24, sections=["records"]
    )
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    r = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"sections": ["records", "labs"]},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 200, r.text
    row = await _request_row(
        client, grantee_tok, f"/connections/{conn_id}/break-glass?family_id={grantee_fid}", req_id
    )
    assert (row["status"], row["sections"]) == ("pending", ["records", "labs"])


@pytest.mark.asyncio
async def test_a_dead_connection_s_grant_changes_publish_nothing_to_the_ex_family(client, bus):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "dead-publish"
    )
    grant_id = await _grant(client, owner_tok, owner_fid, owner_self, conn_id, delay_hours=24)
    req_id = await _request(client, grantee_tok, conn_id, owner_self)
    r = await client.post(
        f"/connections/{conn_id}/revoke?family_id={owner_fid}", headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    base = f"/families/{owner_fid}/break-glass-grants/{grant_id}"

    for method, path, body in (
        ("patch", base, {}),  # a no-op
        ("patch", base, {"active": False}),  # switch-off
        ("post", f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", None),
        ("delete", base, None),
    ):
        _reset(bus)
        kwargs = {"headers": _auth(owner_tok)}
        if body is not None:
            kwargs["json"] = body
        r = await getattr(client, method)(path, **kwargs)
        assert r.status_code in (200, 204), (method, path, r.text)
        assert all(fid != grantee_fid for fid, _ in bus.events), (method, path, bus.events)
        assert (owner_fid, "break-glass") in bus.events, (method, path, bus.events)


# --- An erasure cut retires unreleased emergency/report intents -------------

_ELAPSED = datetime.datetime(2026, 11, 1, 11, tzinfo=datetime.UTC)
_DELETING = "Paused: the person is being deleted."


@pytest.fixture
def release_clock(frozen_app_clock, monkeypatch):
    """The fixed application clock (2026-11-01T12:00Z) for release and report minting."""
    from app.api import measurement
    from app.services import breakglass, outward, report_schedule, report_share

    for module in (breakglass, outward, report_share, report_schedule):
        monkeypatch.setattr(module, "datetime", measurement.datetime)
    # The handle's lifetime is bounded by the link's expiry on the same clock.
    from app.services import capabilities

    monkeypatch.setattr(
        capabilities, "_now", lambda: measurement.datetime.datetime.now(measurement.datetime.UTC)
    )


async def _schedule(client, tok, fid, member_id) -> str:
    template = await reviewed_template(
        client, fid, {"member_id": member_id, "name": "Weekly", "sections": ["records"]}, _auth(tok)
    )
    assert template.status_code == 201, template.text
    created = await client.post(
        f"/families/{fid}/report-schedules",
        json={
            "template_id": template.json()["id"],
            "recipient_email": "gp@example.org",
            "cadence": "weekly",
        },
        headers=_auth(tok),
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _release_world(client, tag: str, scope: str, *, mail):
    """Owner unit with an erasing subject and an unaffected person, two grantee units.

    Login scope: the subject is the departing owner's own person; an admin co-member
    survives and owns the unaffected person's grant and schedule."""
    from tests.erasure_helpers import _add_member

    owner_tok, owner_fid, owner_self, g1_tok, g1_fid, conn1 = await _setup(client, tag)
    co_tok = co_id = None
    survivor_tok = owner_tok
    if scope == "login":
        co_tok = await _add_co_member(
            client, owner_tok, owner_fid, f"co-{tag}@example.com", "admin", mail=mail
        )
        co_id = (await client.get("/me", headers=_auth(co_tok))).json()["id"]
        from app.models.family import Membership, Role

        async with db.SessionLocal() as session:
            membership = await session.scalar(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(owner_fid),
                    Membership.user_id == uuid.UUID(co_id),
                )
            )
            membership.role, membership.pending_role = Role.admin, None
            await session.commit()
        survivor_tok = co_tok
        subject = owner_self
    else:
        subject = (await _add_member(client, owner_tok, owner_fid, "Subject"))["id"]
    other = (await _add_member(client, owner_tok, owner_fid, "Other"))["id"]
    g2_tok, g2_fid, _ = await _register(client, f"grantee2-{tag}@example.com")
    conn2 = await _connect(client, owner_tok, owner_fid, g2_tok, g2_fid)
    await _grant(client, owner_tok, owner_fid, subject, conn1, delay_hours=24)
    pending = await _request(client, g1_tok, conn1, subject)
    await _grant(client, survivor_tok, owner_fid, other, conn1, delay_hours=24)
    unaffected = await _request(client, g1_tok, conn1, other)
    await _grant(client, owner_tok, owner_fid, subject, conn2, delay_hours=0, include_private=True)
    released = await _request(client, g2_tok, conn2, subject)
    polled = await _poll(client, g2_tok, conn2)
    url = next(r["url"] for r in polled if r["id"] == released)
    assert url and await _report_status(client, url) == 200
    return {
        "owner_tok": owner_tok,
        "owner_fid": owner_fid,
        "g1_tok": g1_tok,
        "conn1": conn1,
        "g2_tok": g2_tok,
        "conn2": conn2,
        "co_tok": co_tok,
        "co_id": co_id,
        "subject": subject,
        "pending": pending,
        "unaffected": unaffected,
        "released": released,
        "url": url,
        "subject_schedule": await _schedule(client, owner_tok, owner_fid, subject),
        "other_schedule": await _schedule(client, survivor_tok, owner_fid, other),
        "departing_schedule": await _schedule(client, owner_tok, owner_fid, other),
    }


async def _release_cut(client, world, scope):
    from unittest.mock import AsyncMock, patch

    from app.tasks import InlineDispatcher

    with patch.object(InlineDispatcher, "wake_erasure", AsyncMock()):
        if scope == "person":
            response = await client.request(
                "DELETE",
                f"/families/{world['owner_fid']}/members/{world['subject']}",
                json={"password": "correct horse battery staple"},
                headers=_auth(world["owner_tok"]),
            )
        elif scope == "family":
            response = await client.post(
                f"/families/{world['owner_fid']}/erase",
                json={"password": "correct horse battery staple", "confirm": "DELETE"},
                headers=_auth(world["owner_tok"]),
            )
        else:
            response = await client.post(
                "/auth/close-account",
                json={
                    "confirm": True,
                    "password": "correct horse battery staple",
                    "shared_families": [
                        {
                            "family_id": world["owner_fid"],
                            "stays": "nothing",
                            "new_owner_user_id": world["co_id"],
                        }
                    ],
                },
                headers=_auth(world["owner_tok"]),
            )
    assert response.status_code == 202, response.text


async def _request_state(req_id: str) -> tuple[str, int]:
    from app.models.schedule import Notification

    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
        bells = await session.scalar(
            select(func.count(Notification.id)).where(
                Notification.kind == "break_glass",
                Notification.source_record_id == uuid.UUID(req_id),
            )
        )
        return (req.status if req else "deleted"), int(bells or 0)


async def _schedule_state(schedule_id: str) -> tuple[bool, str]:
    from app.models.report import ReportSchedule

    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        return schedule.active, schedule.last_status


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["person", "family", "login"])
async def test_cut_cancels_unreleased_emergency_and_schedule(
    client, release_clock, hsm, scope, *, mail
):
    world = await _release_world(client, f"l9cut-{scope}", scope, mail=mail)
    before_the_cut = await _schedule_state(world["departing_schedule"])
    assert before_the_cut[0] is True
    assert await _request_state(world["pending"]) == ("pending", 1)
    # The owner's review bell and the grantee's "ready" bell.
    assert (await _request_state(world["released"]))[1] == 2
    await _release_cut(client, world, scope)

    # Retired at the cut, not at the veto deadline or the withheld sweep.
    assert await _request_state(world["pending"]) == ("cancelled", 0)
    assert await _request_state(world["released"]) == ("released", 0)
    assert await _report_status(client, world["url"]) == 404
    assert await _schedule_state(world["subject_schedule"]) == (False, _DELETING)
    if scope == "family":
        assert await _request_state(world["unaffected"]) == ("cancelled", 0)
        assert (await _schedule_state(world["other_schedule"]))[0] is False
    else:
        assert await _request_state(world["unaffected"]) == ("pending", 1)
        assert (await _schedule_state(world["other_schedule"]))[0] is True
    # A departing login's own schedules already pause with its login cut (existing
    # detach semantics); other people's retained choices stay untouched.
    from app.services.units import ACCESS_PAUSED_STATUS

    assert (
        await _schedule_state(world["departing_schedule"])
        == {
            "person": before_the_cut,
            "family": (False, _DELETING),
            "login": (False, ACCESS_PAUSED_STATUS),
        }[scope]
    )
    # Repeating the retirement is harmless (idempotent, metadata only).
    from app.services.erasure.guard import cancel_subject_report_egress

    async with db.SessionLocal() as session:
        await cancel_subject_report_egress(
            session,
            family_id=uuid.UUID(world["owner_fid"]),
            member_id=None if scope == "family" else uuid.UUID(world["subject"]),
        )
        await session.commit()
    assert await _request_state(world["pending"]) == ("cancelled", 0)
    if scope == "family":
        return
    # A due lazy poll never mints for the cancelled subject; the unaffected person releases.
    async with db.SessionLocal() as session:
        for req_id in (world["pending"], world["unaffected"]):
            req = await session.get(BreakGlassRequest, uuid.UUID(req_id))
            req.veto_deadline = _ELAPSED
        await session.commit()
    hsm[0] += 86_400  # the recovery service keeps the window on a clock of its own
    before = await _link_count()
    polled = {r["id"]: r for r in await _poll(client, world["g1_tok"], world["conn1"])}
    assert (polled[world["pending"]]["status"], polled[world["pending"]]["emergency"]) == (
        "cancelled",
        None,
    )
    assert polled[world["unaffected"]]["status"] == "released"
    assert polled[world["unaffected"]]["url"]
    assert await _link_count() == before + 1


async def _release_ledger_only(world) -> None:
    """A committed open person request whose cut-time retirement never ran."""
    from app.models.erasure import ErasureRequest

    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        session.add(
            ErasureRequest(
                scope="person",
                target_family_id=uuid.UUID(world["owner_fid"]),
                target_member_id=uuid.UUID(world["subject"]),
                requested_via="owner",
                status="accepted",
                next_attempt_at=now,
                accepted_at=now,
                options={"stays": "nothing"},
            )
        )
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["before_deadline", "due", "direct", "reissue"])
async def test_lazy_release_and_reissue_refuse_pending_subject(
    client, monkeypatch, release_clock, entry, *, mail
):
    from app.services.breakglass import resolve_request
    from tests.policy_assertions import no_policy_effects

    world = await _release_world(client, f"l9lazy-{entry}", "person", mail=mail)
    await _release_ledger_only(world)
    if entry == "due":
        async with db.SessionLocal() as session:
            req = await session.get(BreakGlassRequest, uuid.UUID(world["pending"]))
            req.veto_deadline = _ELAPSED
            await session.commit()
    before = await _link_count()
    with no_policy_effects(monkeypatch) as effects:
        if entry == "reissue":
            # The released include_private link cannot be replaced for an erasing subject.
            response = await _reissue(client, world["g2_tok"], world["conn2"], world["released"])
            assert response.status_code == 404, response.text
            assert response.json()["detail"] == "This report is unavailable."
        elif entry == "direct":
            async with db.SessionLocal() as session:
                req = await session.get(BreakGlassRequest, uuid.UUID(world["pending"]))
                resolved = await resolve_request(
                    session, req=req, current=await current_for(session, req.requested_by_user_id)
                )
                assert (resolved.status, resolved.released_link_id) == ("cancelled", None)
                await session.commit()
        else:
            polled = {r["id"]: r for r in await _poll(client, world["g1_tok"], world["conn1"])}
            assert (polled[world["pending"]]["status"], polled[world["pending"]]["emergency"]) == (
                "cancelled",
                None,
            )
    effects.assert_zero()
    assert await _link_count() == before
    assert await _report_status(client, world["url"]) == 404
    if entry != "reissue":
        assert await _request_state(world["pending"]) == ("cancelled", 0)


# --- The grantee never tells an erasure from a revocation -------------

_REFUSAL_STATES = ("pending_erasure", "ledger_only", "revoked", "missing", "foreign")
# Fields that only identify a row or its own world; everything else must match.
_ROW_IDENTITY = {
    "id",
    "grant_id",
    "member_id",
    "created_at",
    "veto_deadline",
    "released_at",
    "requester_family_name",
}


async def _refusal_world(client, tag: str) -> dict:
    """One managed person granted to a grantee: a released request, then a pending one;
    plus a second grantee's released request on another connection (the foreign id)."""
    from tests.erasure_helpers import _add_member

    owner_tok, owner_fid, _ = await _register(client, f"bgref-owner-{tag}@example.com")
    subject = (await _add_member(client, owner_tok, owner_fid, "Subject"))["id"]
    g_tok, g_fid, g_self = await _register(client, f"bgref-grantee-{tag}@example.com")
    conn = await _connect(client, owner_tok, owner_fid, g_tok, g_fid)
    grant = await _grant(client, owner_tok, owner_fid, subject, conn, delay_hours=0)
    released = await _request(client, g_tok, conn, subject)
    assert any(r["id"] == released and r.get("url") for r in await _poll(client, g_tok, conn))
    r = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant}",
        json={"delay_hours": 24},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 200, r.text
    pending = await _request(client, g_tok, conn, subject)
    g2_tok, g2_fid, _ = await _register(client, f"bgref-grantee2-{tag}@example.com")
    conn2 = await _connect(client, owner_tok, owner_fid, g2_tok, g2_fid)
    await _grant(client, owner_tok, owner_fid, subject, conn2, delay_hours=0)
    foreign_req = await _request(client, g2_tok, conn2, subject)
    assert any(r["id"] == foreign_req and r.get("url") for r in await _poll(client, g2_tok, conn2))
    return {
        "owner_tok": owner_tok,
        "owner_fid": owner_fid,
        "subject": subject,
        "g_tok": g_tok,
        "g_fid": g_fid,
        "g_self": g_self,
        "conn": conn,
        "grant": grant,
        "released": released,
        "pending": pending,
        "foreign_req": foreign_req,
    }


async def _enter_refusal_state(client, world: dict, state: str) -> tuple[str, str]:
    """Put the world in ``state``; return the (member id, request id) the grantee asks for."""
    from unittest.mock import AsyncMock, patch

    from app.tasks import InlineDispatcher

    if state == "pending_erasure":
        with patch.object(InlineDispatcher, "wake_erasure", AsyncMock()):  # sweep withheld
            r = await client.request(
                "DELETE",
                f"/families/{world['owner_fid']}/members/{world['subject']}",
                json={"password": "correct horse battery staple"},
                headers=_auth(world["owner_tok"]),
            )
        assert r.status_code == 202, r.text
    elif state == "ledger_only":
        await _release_ledger_only(world)
    elif state == "revoked":
        r = await client.patch(
            f"/families/{world['owner_fid']}/break-glass-grants/{world['grant']}",
            json={"active": False},
            headers=_auth(world["owner_tok"]),
        )
        assert r.status_code == 200, r.text
    if state == "missing":
        return str(uuid.uuid4()), str(uuid.uuid4())
    if state == "foreign":
        return world["g_self"], world["foreign_req"]
    return world["subject"], world["released"]


def _normalized(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in row.items() if k not in _ROW_IDENTITY} for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", _REFUSAL_STATES)
async def test_grantee_refusals_never_tell_erasure_from_revocation(client, monkeypatch, state):
    """Request create and reissue answer byte-identically for a pending erasure (a real cut
    with the sweep withheld, or a committed ledger-only request), a switched-off grant, a
    missing id and a foreign id: every state is compared with the same fixed bytes. The poll
    and the grant list show erasure and revocation the same way: no grant offered, the
    pending request cancelled at once, no link, no bell. Create refuses through the same
    cheap path in every state: the grant lookup, never the request service."""
    from app.api import breakglass as breakglass_api

    world = await _refusal_world(client, state.replace("_", ""))
    member_id, request_id = await _enter_refusal_state(client, world, state)
    before = await _link_count()
    reached = []
    real_create = breakglass_api.create_request

    async def counted_create(*args, **kwargs):
        reached.append(state)
        return await real_create(*args, **kwargs)

    monkeypatch.setattr(breakglass_api, "create_request", counted_create)
    created = await client.post(
        f"/connections/{world['conn']}/break-glass?family_id={world['g_fid']}",
        json={"member_id": member_id},
        headers=_auth(world["g_tok"]),
    )
    reissued = await _reissue(client, world["g_tok"], world["conn"], request_id)
    expected = (404, b'{"detail":"This report is unavailable."}')
    assert (created.status_code, created.content) == expected
    assert (reissued.status_code, reissued.content) == expected
    assert reached == []
    assert await _link_count() == before
    if state in ("missing", "foreign"):
        return
    granted = await client.get(
        f"/connections/{world['conn']}/break-glass-grants?family_id={world['g_fid']}",
        headers=_auth(world["g_tok"]),
    )
    assert granted.status_code == 200, granted.text
    assert granted.json() == []
    polled = await _poll(client, world["g_tok"], world["conn"])
    row = {
        "member_name": None,  # a device-held name is never shown to the other family
        "sections": [],
        "include_private": False,
        "reason": None,
        "emergency": None,  # ADR-0061: a sealed release's key material, absent here
    }
    assert sorted(_normalized(polled), key=lambda r: r["status"]) == [
        {**row, "status": "cancelled"},
        {**row, "status": "released"},
    ]
    assert await _request_state(world["pending"]) == ("cancelled", 0)
    if state != "ledger_only":  # a ledger-only request has no cut to drop its bells
        assert (await _request_state(world["released"]))[1] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["switch_off", "delete"])
async def test_grant_switch_off_follows_the_family_freeze(client, entry):
    """The cut freezes the owner's families (advisory) before it touches
    requests, links and grants. Switching a grant off or deleting it writes the same rows, so
    it takes the same freeze first; grant -> links -> requests without it is the reverse of
    the cut's order. SQLite has no row locks: this pins the ORDER, every grant/link/request
    write running with the owner family's crypto lock held."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
    from app.security.locks import _HELD

    world = await _refusal_world(client, f"freeze{entry.replace('_', '')}")
    owner_family = uuid.UUID(world["owner_fid"])
    watched = (BreakGlassGrant, BreakGlassRequest, ProfileShareLink)
    tables = {"break_glass_grants", "break_glass_requests", "profile_share_links", "notifications"}
    held: list[bool] = []

    def on_execute(state) -> None:
        if (state.is_update or state.is_delete) and state.statement.table.name in tables:
            held.append(owner_family in state.session.info.get(_HELD, {}))

    def on_flush(session, _context, _instances) -> None:
        if any(isinstance(o, watched) for o in (*session.dirty, *session.deleted)):
            held.append(owner_family in session.info.get(_HELD, {}))

    event.listen(Session, "do_orm_execute", on_execute)
    event.listen(Session, "before_flush", on_flush)
    try:
        url = f"/families/{world['owner_fid']}/break-glass-grants/{world['grant']}"
        if entry == "switch_off":
            r = await client.patch(url, json={"active": False}, headers=_auth(world["owner_tok"]))
            assert r.status_code == 200, r.text
        else:
            r = await client.delete(url, headers=_auth(world["owner_tok"]))
            assert r.status_code == 204, r.text
    finally:
        event.remove(Session, "do_orm_execute", on_execute)
        event.remove(Session, "before_flush", on_flush)
    assert held and all(held), held
    if entry == "switch_off":
        assert await _request_state(world["pending"]) == ("cancelled", 0)
