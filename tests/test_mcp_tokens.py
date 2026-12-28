"""AI-assistant connector tokens (``dmc_``): minting, the credential resolver and revocation.

A patient mints a connector token in Settings → AI assistants under the recent-auth ``sharing``
proof; it works only on the patient MCP endpoint (``tokens.resolve``), never on ``/api/v1`` or
a session route, and a personal access token never works there. It follows the PAT rule:
every account-security event that revokes PATs revokes it too, and sign-out-everywhere keeps it.
"""

from __future__ import annotations

import datetime
import inspect
import uuid

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import delete, event, select, update

import app.db as db
from app.deps import get_redis
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.mcp_connector import McpGrant, McpToken
from app.models.user import User
from app.services.api_key import hash_token
from app.services.mcp_connector import tokens
from tests.capability_client import reset_password
from tests.hub_helpers import add_login, enable_flag
from tests.test_auth_step_up import MemoryRedis, _factor
from tests.test_devices import PASSWORD, _auth, _register
from tests.test_reset_enforcement import _release

pytestmark = pytest.mark.asyncio

NEW_PASSWORD = "another strong password 1"


class McpStore(MemoryRedis):
    """The functional store plus ``getdel`` (Redis 6.2+), which single-use handles need."""

    async def getdel(self, key):
        value = self.values.get(key)
        await self.delete(key)
        return value


@pytest.fixture
def store(client, monkeypatch):
    """One in-memory Redis for the root app and the mounted /api/v1 (which reads the main
    app's state, app/api/v1/state.py)."""
    cache = McpStore()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    yield cache
    monkeypatch.setattr(app.state, "redis", None, raising=False)


@pytest.fixture
async def connector_on():
    await enable_flag("mcp_connector")


async def _account(client, email: str) -> tuple[dict, str]:
    reg = await _register(client, email)
    me = (await client.get("/me", headers=_auth(reg["access_token"]))).json()
    return reg, me["units"][0]["id"]


async def _mint(client, token: str, family_id: str, *, scope="read", key=None, **extra):
    return await client.post(
        "/me/mcp/tokens",
        headers=_auth(token) | ({"Idempotency-Key": key} if key else {}),
        json={"family_id": family_id, "name": "Claude Desktop", "scope": scope, **extra},
    )


async def _minted(client, token: str, family_id: str, *, scope="read") -> dict:
    reply = await _mint(client, token, family_id, scope=scope)
    assert reply.status_code == 201, reply.text
    return reply.json()


async def _resolve(raw: str):
    async with db.SessionLocal() as session:
        resolved = await tokens.resolve(session, raw, now=datetime.datetime.now(datetime.UTC))
        await session.commit()
        return resolved


async def _refused(raw: str) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        await _resolve(raw)
    return caught.value


async def _live(raw: str) -> bool:
    try:
        await _resolve(raw)
    except HTTPException as exc:
        assert exc.status_code in (401, 404), exc.detail
        return False
    return True


async def test_mint_requires_sharing_proof(client, connector_on, sharing_proof):
    reg, fid = await _account(client, "mcp-proof@example.com")
    sharing_proof.enforce()

    reply = await _mint(client, reg["access_token"], fid)

    assert reply.status_code == 428, reply.text
    assert reply.json()["detail"]["purpose"] == "sharing"
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None
        assert (await session.execute(select(McpToken))).first() is None


async def test_a_retried_mint_replaces_the_token_whose_answer_was_lost(client, connector_on):
    """The raw token is shown once, so a retry cannot repeat it: it ends the first connection
    and answers with a working token, and only one live connection is ever left."""
    reg, fid = await _account(client, "mcp-mint-retry@example.com")
    session_token = reg["access_token"]
    unrelated = await _minted(client, session_token, fid)

    first = (await _mint(client, session_token, fid, key="mint-try-0001")).json()
    # The form was edited before the second try; the third repeats it.
    second = (await _mint(client, session_token, fid, key="mint-try-0001", scope="write")).json()
    third = (await _mint(client, session_token, fid, key="mint-try-0001", scope="write")).json()

    assert len({first["token"], second["token"], third["token"]}) == 3
    assert not await _live(first["token"])
    assert not await _live(second["token"])
    assert await _live(third["token"])
    assert await _live(unrelated["token"])
    assert third["grant"]["scope"] == "write"
    overview = (await client.get("/me/mcp", headers=_auth(session_token))).json()
    assert {g["id"] for g in overview["grants"]} == {unrelated["grant"]["id"], third["grant"]["id"]}

    # A new form is a new connection.
    other = await _mint(client, session_token, fid, key="mint-try-0002")
    assert other.status_code == 201 and await _live(third["token"])


async def test_a_retried_mint_fits_at_the_connection_limit(client, connector_on, monkeypatch):
    reg, fid = await _account(client, "mcp-mint-cap@example.com")
    monkeypatch.setattr(tokens, "MAX_LIVE_GRANTS", 1)
    first = await _mint(client, reg["access_token"], fid, key="mint-cap-0001")
    assert first.status_code == 201, first.text

    again = await _mint(client, reg["access_token"], fid, key="mint-cap-0001")
    assert again.status_code == 201, again.text
    assert await _live(again.json()["token"]) and not await _live(first.json()["token"])
    refused = await _mint(client, reg["access_token"], fid, key="mint-cap-0002")
    assert refused.status_code == 409


async def test_a_stalled_first_mint_never_ends_the_retrys_token(client, connector_on, monkeypatch):
    """The first request stalls, the person tries again and copies that token. When the first
    one finally runs, it must not replace the token in use."""
    reg, fid = await _account(client, "mcp-mint-stall@example.com")
    retried: list = []
    current = app.dependency_overrides.get(get_redis, get_redis)

    async def stalls_once(request: Request):
        # Before the handler: a slow sign-in check or a wait for a database connection.
        monkeypatch.setitem(app.dependency_overrides, get_redis, current)
        retried.append(await _mint(client, reg["access_token"], fid, key="mint-stall-01"))
        return current(request) if inspect.signature(current).parameters else current()

    monkeypatch.setitem(app.dependency_overrides, get_redis, stalls_once)
    stalled = await _mint(client, reg["access_token"], fid, key="mint-stall-01")

    assert retried[0].status_code == 201 and stalled.status_code == 409, stalled.text
    assert await _live(retried[0].json()["token"])


async def test_a_mint_key_is_the_logins_own(client, connector_on):
    """Another login's key names nothing here: it never ends their connection."""
    reg, fid = await _account(client, "mcp-mint-own-a@example.com")
    other, other_fid = await _account(client, "mcp-mint-own-b@example.com")
    mine = (await _mint(client, reg["access_token"], fid, key="mint-shared-01")).json()
    theirs = await _mint(client, other["access_token"], other_fid, key="mint-shared-01")
    assert theirs.status_code == 201, theirs.text
    assert await _live(mine["token"]) and await _live(theirs.json()["token"])


async def test_mint_hidden_when_flag_off(client):
    reg, fid = await _account(client, "mcp-off@example.com")

    reply = await _mint(client, reg["access_token"], fid)

    assert reply.status_code == 404, reply.text
    overview = await client.get("/me/mcp", headers=_auth(reg["access_token"]))
    assert overview.status_code == 200, overview.text
    assert overview.json()["available"] is False
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None


async def test_viewer_cannot_mint_write(client, connector_on):
    _, fid = await _account(client, "mcp-owner@example.com")
    viewer = await add_login(client, uuid.UUID(fid), "mcp-viewer@example.com", Role.viewer)

    refused = await _mint(client, viewer, fid, scope="write")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "role_read_only"

    allowed = await _minted(client, viewer, fid, scope="read")
    assert allowed["grant"]["scope"] == "read"
    resolved = await _resolve(allowed["token"])
    assert resolved.scopes == frozenset({"read"})


async def test_token_shown_once_and_hashed(client, connector_on):
    reg, fid = await _account(client, "mcp-hashed@example.com")

    created = await _mint(client, reg["access_token"], fid, scope="write")
    assert created.status_code == 201, created.text
    assert "no-store" in created.headers["cache-control"]
    body = created.json()
    raw = body["token"]
    assert raw.startswith("dmc_")
    assert body["grant"]["kind"] == "connector"
    assert body["grant"]["scope"] == "write"
    assert body["grant"]["family_id"] == fid
    assert body["grant"]["expires_at"] is not None

    async with db.SessionLocal() as session:
        row = (await session.execute(select(McpToken))).scalar_one()
        assert row.token_hash == hash_token(raw)
        assert row.kind == "connector"
        assert row.last_four == raw[-4:]
        # 90 days by default.
        expires = row.expires_at.replace(tzinfo=datetime.UTC)
        left = expires - datetime.datetime.now(datetime.UTC)
        assert datetime.timedelta(days=89) < left <= datetime.timedelta(days=90)
        audits = {a.action for a in (await session.execute(select(AuditLog))).scalars()}
    assert {AuditAction.mcp_token_create, AuditAction.mcp_grant_create} <= audits

    # The list never shows the raw value again.
    overview = await client.get("/me/mcp", headers=_auth(reg["access_token"]))
    assert overview.status_code == 200
    assert raw not in overview.text
    assert overview.json()["available"] is True
    assert overview.json()["endpoint_url"] == tokens.mcp_resource_url()
    (grant,) = overview.json()["grants"]
    assert grant["id"] == body["grant"]["id"]

    resolved = await _resolve(raw)
    assert resolved.scopes == frozenset({"read", "write"})
    assert str(resolved.family_id) == fid
    assert resolved.user.email == "mcp-hashed@example.com"


async def test_mcp_tokens_refused_on_rest_and_pat_refused_on_mcp(client, connector_on):
    reg, fid = await _account(client, "mcp-surface@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]

    # A connector token is not a PAT and not a session.
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 401
    assert (await client.get("/me", headers=_auth(raw))).status_code == 401
    for prefix in ("dma_", "dmr_"):
        forged = prefix + raw[4:]
        assert (await client.get("/api/v1/whoami", headers=_auth(forged))).status_code == 401

    pat = await client.post(
        "/me/api-tokens",
        headers=_auth(reg["access_token"]),
        json={"name": "integration", "current_password": PASSWORD},
    )
    assert pat.status_code == 201, pat.text
    pat_raw = pat.json()["token"]
    assert (await client.get("/api/v1/whoami", headers=_auth(pat_raw))).status_code == 200

    refused = await _refused(pat_raw)
    assert refused.status_code == 401
    assert refused.detail["code"] == "invalid_token"
    assert refused.headers["WWW-Authenticate"] == tokens.www_authenticate()
    # A refresh token never authenticates a call either.
    assert (await _refused("dmr_" + raw[4:])).status_code == 401
    assert (await _refused("")).status_code == 401


@pytest.mark.parametrize("event", ["change-password", "reset-password", "recover-account"])
async def test_password_change_revokes_mcp_grants(client, connector_on, event):
    email = f"mcp-pw-{event}@example.com"
    reg, fid = await _account(client, email)
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    assert await _live(raw)

    if event == "change-password":
        reply = await client.post(
            "/auth/change-password",
            headers=_auth(reg["access_token"]),
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
        assert reply.status_code == 200, reply.text
    else:
        if event == "reset-password":
            _, reset_token = await _factor(email, "none")
            reply = await reset_password(client, reset_token, NEW_PASSWORD)
            assert reply.status_code == 202, reply.text
            assert await _live(raw)  # the new password waits its 72 hours first
            assert await _release() == 1
        else:
            reply = await client.post(
                "/auth/recover-account",
                json={
                    "new_password": NEW_PASSWORD,
                    "email": email,
                    "recovery_code": reg["recovery_code"],
                },
            )
            assert reply.status_code == 204, reply.text

    assert not await _live(raw)
    async with db.SessionLocal() as session:
        grant = (await session.execute(select(McpGrant))).scalar_one()
        token = (await session.execute(select(McpToken))).scalar_one()
        assert grant.revoked_at is not None and token.revoked_at is not None
        revoked = [
            a
            for a in (await session.execute(select(AuditLog))).scalars()
            if a.action == AuditAction.mcp_grant_revoke
        ]
    assert [a.reason for a in revoked] == ["revoked all 1 assistant connections"]


async def test_secure_account_revokes_mcp_grants_and_tokens(client, connector_on, store):
    from tests.test_mcp_oauth import _oauth_grant
    from tests.test_secops_response import _secure

    reg, fid = await _account(client, "mcp-secured@example.com")
    connector = (await _minted(client, reg["access_token"], fid, scope="write"))["token"]
    pair = await _oauth_grant(client, reg["access_token"], fid)
    assert await _live(connector)
    assert await _live(pair["access_token"])
    user_id = (await _resolve(connector)).user.id

    await _secure(user_id)

    assert not await _live(connector)
    assert not await _live(pair["access_token"])
    refreshed = await client.post(
        "/api/v1/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": pair["refresh_token"],
            "client_id": pair["client_id"],
        },
    )
    assert refreshed.status_code == 400, refreshed.text
    assert refreshed.json()["error"] == "invalid_grant"
    async with db.SessionLocal() as session:
        grants = list((await session.execute(select(McpGrant))).scalars())
        rows = list((await session.execute(select(McpToken))).scalars())
    assert len(grants) == 2 and all(g.revoked_at is not None for g in grants)
    assert rows and all(t.revoked_at is not None for t in rows)


async def test_sign_out_everywhere_keeps_connector_tokens(client, connector_on):
    reg, fid = await _account(client, "mcp-signout@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]

    reply = await client.post("/me/devices/revoke-all", headers=_auth(reg["access_token"]))
    assert reply.status_code == 204, reply.text

    assert (await client.get("/me", headers=_auth(reg["access_token"]))).status_code == 401
    assert await _live(raw)
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).scalar_one().revoked_at is None


async def test_left_family_token_goes_inert(client, connector_on):
    _, fid = await _account(client, "mcp-left-owner@example.com")
    member = await add_login(client, uuid.UUID(fid), "mcp-left-member@example.com", Role.member)
    raw = (await _minted(client, member, fid, scope="write"))["token"]
    resolved = await _resolve(raw)
    assert resolved.scopes == frozenset({"read", "write"})

    async with db.SessionLocal() as session:
        await session.execute(
            update(Membership)
            .where(Membership.user_id == resolved.user.id)
            .values(role=Role.viewer)
        )
        await session.commit()
    # A role downgrade downscopes on the next call.
    assert (await _resolve(raw)).scopes == frozenset({"read"})

    async with db.SessionLocal() as session:
        await session.execute(delete(Membership).where(Membership.user_id == resolved.user.id))
        await session.commit()
    refused = await _refused(raw)
    assert refused.status_code == 401


async def test_rejoined_family_keeps_old_tokens_dead(client, connector_on):
    """Leaving deletes the membership; a rejoin makes a new, newer one, and a grant made
    before the departure never comes back to life."""
    _, fid = await _account(client, "mcp-rejoin-owner@example.com")
    member = await add_login(client, uuid.UUID(fid), "mcp-rejoin-member@example.com", Role.member)
    raw = (await _minted(client, member, fid, scope="write"))["token"]
    resolved = await _resolve(raw)
    family = uuid.UUID(fid)
    async with db.SessionLocal() as session:
        # Time passes between minting and the departure (SQLite stamps whole seconds).
        await session.execute(
            update(McpGrant).values(
                created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=5)
            )
        )
        await session.execute(
            delete(Membership).where(
                Membership.user_id == resolved.user.id, Membership.family_id == family
            )
        )
        await session.commit()
    assert (await _refused(raw)).status_code == 401
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=resolved.user.id, family_id=family, role=Role.member))
        await session.commit()

    assert (await _refused(raw)).status_code == 401
    overview = (await client.get("/me/mcp", headers=_auth(member))).json()
    assert overview["grants"] == []
    # A connection made after rejoining works.
    fresh = (await _minted(client, member, fid))["token"]
    assert await _live(fresh)


async def test_demo_user_refused(client, connector_on):
    reg, fid = await _account(client, "mcp-demo@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.email == "mcp-demo@example.com").values(is_demo=True)
        )
        await session.commit()

    assert (await _refused(raw)).status_code == 401
    # The demo session cannot mint either (the session choke point refuses demo writes).
    reply = await _mint(client, reg["access_token"], fid)
    assert reply.status_code == 403, reply.text


async def test_revoke_grant_kills_tokens(client, connector_on):
    reg, fid = await _account(client, "mcp-revoke@example.com")
    other, other_fid = await _account(client, "mcp-revoke-other@example.com")
    created = await _minted(client, reg["access_token"], fid)
    kept = await _minted(client, reg["access_token"], fid)
    grant_id = created["grant"]["id"]

    # Another login cannot see or revoke it.
    foreign = await client.delete(
        f"/me/mcp/grants/{grant_id}", headers=_auth(other["access_token"])
    )
    assert foreign.status_code == 404
    assert await _live(created["token"])

    reply = await client.delete(f"/me/mcp/grants/{grant_id}", headers=_auth(reg["access_token"]))
    assert reply.status_code == 204, reply.text
    assert not await _live(created["token"])
    assert await _live(kept["token"])
    again = await client.delete(f"/me/mcp/grants/{grant_id}", headers=_auth(reg["access_token"]))
    assert again.status_code == 404

    overview = (await client.get("/me/mcp", headers=_auth(reg["access_token"]))).json()
    assert [g["id"] for g in overview["grants"]] == [kept["grant"]["id"]]
    async with db.SessionLocal() as session:
        actions = [a.action for a in (await session.execute(select(AuditLog))).scalars()]
    assert AuditAction.mcp_grant_revoke in actions


async def test_expired_token_refused_and_last_used_throttled(client, connector_on):
    reg, fid = await _account(client, "mcp-expired@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        await tokens.resolve(session, raw, now=now)
        await session.commit()
        first = (await session.execute(select(McpGrant))).scalar_one().last_used_at
        await tokens.resolve(session, raw, now=now + datetime.timedelta(minutes=1))
        await session.commit()
        grant = (await session.execute(select(McpGrant))).scalar_one()
        await session.refresh(grant)
        assert grant.last_used_at == first
        await tokens.resolve(session, raw, now=now + datetime.timedelta(minutes=6))
        await session.commit()
        await session.refresh(grant)
        assert grant.last_used_at != first

        await session.execute(
            update(McpToken).values(expires_at=now - datetime.timedelta(seconds=1))
        )
        await session.commit()
    assert (await _refused(raw)).status_code == 401


async def test_reserve_key_shares_the_reserve_body(client):
    from app.models.idempotency import IdempotencyKey
    from app.services import idempotency

    reg, fid = await _account(client, "mcp-reserve@example.com")
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id))).scalar_one()
        endpoint = idempotency.queue_endpoint("mcp_measurement", uuid.UUID(fid))
        first = await idempotency.reserve_key(session, user_id, endpoint, "mcp-key-0001")
        assert isinstance(first, IdempotencyKey)
        await session.commit()
        replay = await idempotency.reserve_key(session, user_id, endpoint, "mcp-key-0001")
        assert isinstance(replay, idempotency.Replayed)
        assert replay.resource_id == first.resource_id
        other = idempotency.queue_endpoint("mcp_event", uuid.UUID(fid))
        with pytest.raises(HTTPException) as reused:
            await idempotency.reserve_key(session, user_id, other, "mcp-key-0001")
        assert reused.value.status_code == 409
        with pytest.raises(ValueError):
            await idempotency.reserve_key(session, user_id, endpoint, "bad key!")
    assert {"mcp_measurement", "mcp_dose", "mcp_event"} <= idempotency.QUEUE_KINDS


async def test_pat_bulk_revoke_counts_both_and_keeps_others(client, connector_on):
    """``DELETE /me/api-tokens`` is an explicit bulk revoke: the PAT rule ends MCP grants too."""
    reg, fid = await _account(client, "mcp-bulk@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    other, other_fid = await _account(client, "mcp-bulk-other@example.com")
    kept = (await _minted(client, other["access_token"], other_fid))["token"]

    reply = await client.delete("/me/api-tokens", headers=_auth(reg["access_token"]))
    assert reply.status_code == 204, reply.text

    assert not await _live(raw)
    assert await _live(kept)
    async with db.SessionLocal() as session:
        assert (await session.execute(select(PersonalAccessToken))).first() is None
        token = (
            await session.execute(select(McpToken).where(McpToken.token_hash == hash_token(raw)))
        ).scalar_one()
        assert token.revoked_at is not None


async def test_outlived_grants_do_not_hold_cap_slots(client, connector_on, monkeypatch):
    """Grants from a membership the login has since left are dead and hidden, so they must
    not count against MAX_LIVE_GRANTS (they could never be freed)."""
    monkeypatch.setattr(tokens, "MAX_LIVE_GRANTS", 2)
    reg, fid = await _account(client, "mcp-cap@example.com")
    for _ in range(2):
        await _minted(client, reg["access_token"], fid)
    full = await _mint(client, reg["access_token"], fid)
    assert full.status_code == 409 and full.json()["detail"]["code"] == "mcp_grant_limit"

    family = uuid.UUID(fid)
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id))).scalar_one()
        await session.execute(
            update(McpGrant).values(
                created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=5)
            )
        )
        await session.execute(
            delete(Membership).where(Membership.user_id == user_id, Membership.family_id == family)
        )
        session.add(Membership(user_id=user_id, family_id=family, role=Role.owner))
        await session.commit()
        assert await tokens.live_grants(session, user_id) == []

    assert (await _mint(client, reg["access_token"], fid)).status_code == 201


async def test_ended_connector_grants_do_not_hold_cap_slots(client, connector_on, monkeypatch):
    """A connector grant whose one token has expired is hidden in Settings, so it must not
    count against MAX_LIVE_GRANTS either (the login could never free that slot)."""
    monkeypatch.setattr(tokens, "MAX_LIVE_GRANTS", 2)
    reg, fid = await _account(client, "mcp-cap-ended@example.com")
    first = await _minted(client, reg["access_token"], fid)
    await _minted(client, reg["access_token"], fid)
    full = await _mint(client, reg["access_token"], fid)
    assert full.status_code == 409 and full.json()["detail"]["code"] == "mcp_grant_limit"

    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id))).scalar_one()
        await session.execute(
            update(McpToken)
            .where(McpToken.token_hash == hash_token(first["token"]))
            .values(expires_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1))
        )
        await session.commit()
        assert len(await tokens.live_grants(session, user_id)) == 1

    listed = (await client.get("/me/mcp", headers=_auth(reg["access_token"]))).json()
    assert len(listed["grants"]) == 1
    assert (await _mint(client, reg["access_token"], fid)).status_code == 201


async def test_ended_sign_ins_add_no_queries_to_the_live_count(client, connector_on):
    """Ended sign-ins stay until retention deletes them and hold no slot, so a login can gather
    many: finding the live ones must not cost a query for each."""
    reg, fid = await _account(client, "mcp-many-ended@example.com")
    await _minted(client, reg["access_token"], fid)
    statements: list[str] = []

    def seen(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id))).scalar_one()
        session.add_all(
            McpGrant(user_id=user_id, family_id=uuid.UUID(fid), name="Ended", scope="read")
            for _ in range(30)
        )
        await session.flush()
        engine = session.get_bind()
        event.listen(engine, "before_cursor_execute", seen)
        try:
            assert len(await tokens.live_grants(session, user_id)) == 1
        finally:
            event.remove(engine, "before_cursor_execute", seen)
    assert len(statements) == 1
