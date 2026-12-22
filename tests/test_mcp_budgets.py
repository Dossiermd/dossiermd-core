# ruff: noqa: F811
"""The patient connector's budgets, rotation, error answers and call audit.

What it pins:

- A connection's request and search budgets are keyed on its GRANT, so a refresh can
  no longer mint fresh ones; every assistant call into one family shares one closed budget;
  a refresh rotation ends the grant's earlier access tokens.
- The anonymous global buckets (OAuth and ``/api/v1/mcp``) count only FAILED lookups,
  never a working credential; OAuth's per-network buckets are separate for token, authorize
  and registration, and discovery.
- ``authorize`` never redirects an error to the client.
- One ``mcp_tool`` audit row per tool or prompt call, closed fields only.
"""

from __future__ import annotations

import datetime
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import select

import app.db as db
from app.audit.log import _FIXED_REASON_TEMPLATES
from app.mcp.registry import OUTCOMES
from app.mcp_patient import reads
from app.mcp_patient.server import PATIENT_REGISTRY
from app.models.audit import AuditAction, AuditLog
from app.models.mcp_connector import McpGrant, McpToken
from app.services import cost_admission
from app.services.mcp_connector import tokens
from tests.hub_helpers import add_reading
from tests.test_devices import _auth
from tests.test_mcp_oauth import (
    CIMD_URL,
    REDIRECT,
    WELL_KNOWN,
    _authorize,
    _authorize_params,
    _code,
    _exchange,
    _handle,
    _oauth_grant,
    _pkce,
    _refresh,
    _register_client,
)
from tests.test_mcp_tokens import _account, _live, _minted, connector_on, store  # noqa: F401

pytestmark = pytest.mark.asyncio

MCP = "/api/v1/mcp"
GLOBAL = "rl:mcp-oauth:global"


async def _rpc(client, raw: str, method: str, params: dict | None = None) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return await client.post(MCP, json=body, headers={"Authorization": f"Bearer {raw}"})


async def _call(client, raw: str, name: str, **arguments: Any) -> Any:
    return await _rpc(client, raw, "tools/call", {"name": name, "arguments": arguments})


def _exhaust(store, key: str) -> None:
    """Spend a whole closed bucket in the in-memory store, as many requests would."""
    store.values[key] = {"started": int(time.time() * 1000), "count": 10**9}


# --- Rotation and per-grant budgets ------------------------------------------------


async def test_refresh_leaves_one_live_access_token(client, store, connector_on):
    """Each rotation ends its chain's earlier access tokens: after several refreshes only the
    newest access token works, so refreshing can no longer pile up live tokens."""
    reg, fid = await _account(client, "budget-rotate@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    issued = [pair["access_token"]]
    refresh = pair["refresh_token"]
    for _ in range(4):
        reply = await _refresh(client, pair["client_id"], refresh)
        assert reply.status_code == 200, reply.text
        issued.append(reply.json()["access_token"])
        refresh = reply.json()["refresh_token"]

    assert [await _live(raw) for raw in issued] == [False] * 4 + [True]
    async with db.SessionLocal() as session:
        live = (
            await session.execute(
                select(McpToken).where(McpToken.kind == "access", McpToken.revoked_at.is_(None))
            )
        ).scalars()
        assert len(list(live)) == 1


async def test_tokens_of_one_grant_share_one_budget(client, store, connector_on, monkeypatch):
    """Two live access tokens of one grant (a re-consent issues a second without a refresh)
    draw on ONE request budget and ONE search budget, keyed on the grant."""
    reg, fid = await _account(client, "budget-grant@example.com")
    first = (await _oauth_grant(client, reg["access_token"], fid))["access_token"]
    async with db.SessionLocal() as session:
        grant = (await session.execute(select(McpGrant))).scalar_one()
        second, _, _ = await tokens.issue_pair(
            session, grant, chain_id=uuid.uuid4(), now=datetime.datetime.now(datetime.UTC)
        )
        await session.commit()
    assert await _live(first) and await _live(second)

    monkeypatch.setattr(cost_admission, "MCP_PATIENT_TOKEN_LIMIT", 3)
    for raw in (first, second, first):
        assert (await _call(client, raw, "list_people")).status_code == 200
    # The grant's three requests are spent, whichever token made them.
    refused = await _call(client, second, "list_people")
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "60")
    assert f"rl:mcp-patient:grant:{grant.id}" in store.values

    monkeypatch.setattr(cost_admission, "MCP_PATIENT_TOKEN_LIMIT", 100)
    monkeypatch.setattr(cost_admission, "MCP_PATIENT_SEARCH_LIMIT", 1)
    searched = (await _call(client, first, "search", query="asthma")).json()["result"]
    assert searched["isError"] is False
    again = (await _call(client, second, "search", query="asthma")).json()["result"]
    assert again["isError"] is True and again["structuredContent"]["code"] == "rate_limited"
    assert f"rl:mcp-patient:search:{grant.id}" in store.values


async def test_grants_of_one_family_share_the_family_budget(
    client, store, connector_on, monkeypatch
):
    """Every assistant connection into one family spends one closed family budget."""
    reg, fid = await _account(client, "budget-family@example.com")
    first = (await _minted(client, reg["access_token"], fid))["token"]
    second = (await _minted(client, reg["access_token"], fid))["token"]
    monkeypatch.setattr(cost_admission, "MCP_PATIENT_FAMILY_LIMIT", 2)

    assert (await _call(client, first, "list_people")).status_code == 200
    assert (await _call(client, second, "list_people")).status_code == 200
    refused = await _call(client, first, "list_people")
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "60")
    assert f"rl:mcp-patient:family:{fid}" in store.values


# --- Anonymous global buckets count failures only ---------------------------------------


@pytest.mark.security_foundation
async def test_only_failed_lookups_spend_the_global_budget(
    client, store, connector_on, monkeypatch
):
    """Working refreshes, codes, authorizations and revocations, from any number of networks,
    never spend the OAuth global bucket; an unknown client, code, refresh token or token to
    revoke does, and once it is spent such failures answer 429 while working credentials go
    on succeeding."""
    from app.api.v1 import oauth as oauth_api

    reg, fid = await _account(client, "budget-global@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    networks = iter(f"net-{i}" for i in range(10_000))
    monkeypatch.setattr(oauth_api, "_network", lambda _request: next(networks))

    refresh = pair["refresh_token"]
    for _ in range(5):
        reply = await _refresh(client, pair["client_id"], refresh)
        assert reply.status_code == 200, reply.text
        refresh = reply.json()["refresh_token"]
    assert GLOBAL not in store.values

    unknown_refresh = await _refresh(client, pair["client_id"], "dmr_" + "x" * 43)
    assert (unknown_refresh.status_code, unknown_refresh.json()["error"]) == (400, "invalid_grant")
    assert store.values[GLOBAL]["count"] == 1

    _exhaust(store, GLOBAL)
    _, challenge = _pkce()
    failures = (
        await _refresh(client, pair["client_id"], "dmr_" + "y" * 43),
        await _exchange(client, pair["client_id"], "not-a-code", "v" * 43),
        await _authorize(client, _authorize_params("dcr_unknown", challenge)),
        await client.post(
            "/api/v1/oauth/revoke", data={"token": "dmr_" + "z" * 43, "client_id": "dcr_x"}
        ),
    )
    for reply in failures:
        assert (reply.status_code, reply.headers["Retry-After"]) == (429, "60"), reply.text

    # Working credentials are never refused by the spent bucket.
    reply = await _refresh(client, pair["client_id"], refresh)
    assert reply.status_code == 200, reply.text
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    assert (await _exchange(client, client_id, code, verifier)).status_code == 200
    revoked = await client.post(
        "/api/v1/oauth/revoke",
        data={"token": reply.json()["refresh_token"], "client_id": pair["client_id"]},
    )
    assert revoked.status_code == 200, revoked.text


async def test_patient_global_budget_counts_only_unknown_tokens(client, store, connector_on):
    """``/api/v1/mcp``: a working token never spends the global bucket, even while it is
    spent; an unknown one does, and is refused with 429 once it is gone."""
    reg, fid = await _account(client, "budget-patient-global@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    for _ in range(3):
        assert (await _call(client, raw, "list_people")).status_code == 200
    assert "rl:mcp-patient:global" not in store.values

    unknown = await _call(client, "dmc_" + "x" * 43, "list_people")
    assert unknown.status_code == 401
    assert store.values["rl:mcp-patient:global"]["count"] == 1

    _exhaust(store, "rl:mcp-patient:global")
    assert (await _call(client, "dmc_" + "y" * 43, "list_people")).status_code == 429
    assert (await _call(client, raw, "list_people")).status_code == 200


async def _expire(raw: str) -> None:
    """Move one token's expiry into the past, as an hour (or 30 days) going by would."""
    from sqlalchemy import update

    from app.services.api_key import hash_token

    async with db.SessionLocal() as session:
        await session.execute(
            update(McpToken)
            .where(McpToken.token_hash == hash_token(raw))
            .values(expires_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1))
        )
        await session.commit()


async def test_dead_credentials_keep_their_answer_while_the_global_budget_is_spent(
    client, store, connector_on
):
    """Only a credential that matches NO row may be answered 429 by
    a spent global bucket. An expired access token keeps its 401 with WWW-Authenticate (the
    signal to refresh), and an expired or revoked refresh token keeps invalid_grant (the signal
    to sign in again), so a flood of guesses cannot strand a real client."""
    reg, fid = await _account(client, "budget-dead@example.com")
    raw = (await _minted(client, reg["access_token"], fid))["token"]
    await _expire(raw)
    _exhaust(store, "rl:mcp-patient:global")
    expired = await _call(client, raw, "list_people")
    assert expired.status_code == 401, expired.text
    assert expired.headers["www-authenticate"] == tokens.www_authenticate()
    assert expired.json()["error"] == "invalid_token"
    assert (await _call(client, "dmc_" + "x" * 43, "list_people")).status_code == 429

    expiring = await _oauth_grant(client, reg["access_token"], fid)
    revoked = await _oauth_grant(client, reg["access_token"], fid)
    await _expire(expiring["refresh_token"])
    gone = await client.post(
        "/api/v1/oauth/revoke",
        data={"token": revoked["refresh_token"], "client_id": revoked["client_id"]},
    )
    assert gone.status_code == 200, gone.text
    _exhaust(store, GLOBAL)
    for pair in (expiring, revoked):
        reply = await _refresh(client, pair["client_id"], pair["refresh_token"])
        assert (reply.status_code, reply.json()["error"]) == (400, "invalid_grant"), reply.text
    unknown = await _refresh(client, expiring["client_id"], "dmr_" + "x" * 43)
    assert (unknown.status_code, unknown.headers["Retry-After"]) == (429, "60")


@pytest.mark.security_foundation
async def test_grants_of_one_family_share_the_heavy_budget(
    client, store, connector_on, monkeypatch
):
    """``search`` and prompt renders from every connection into one
    family spend one closed family heavy budget, beside each grant's own, because one render
    opens the family key up to ~16 times."""
    reg, fid = await _account(client, "budget-heavy@example.com")
    first = (await _minted(client, reg["access_token"], fid))["token"]
    second = (await _minted(client, reg["access_token"], fid))["token"]
    member_id = (await _call(client, first, "list_people")).json()["result"]["structuredContent"][
        "people"
    ][0]["id"]
    monkeypatch.setattr(cost_admission, "MCP_PATIENT_FAMILY_HEAVY_LIMIT", 2)

    async def prompt(raw: str) -> dict:
        reply = await _rpc(
            client,
            raw,
            "prompts/get",
            {"name": "medication_check", "arguments": {"member_id": member_id}},
        )
        doc: dict = reply.json()
        return doc

    assert (await _call(client, first, "search", query="zinc")).json()["result"]["isError"] is False
    assert "result" in await prompt(second)
    # The family's two heavy calls are spent, whichever connection made them.
    refused = (await _call(client, first, "search", query="zinc")).json()["result"]
    assert refused["isError"] is True and refused["structuredContent"]["code"] == "rate_limited"
    refused_prompt = await prompt(second)
    assert refused_prompt["error"]["code"] == -32000
    assert refused_prompt["error"]["data"]["code"] == "rate_limited"
    assert f"rl:mcp-patient:family-heavy:{fid}" in store.values


async def test_discovery_never_spends_the_token_budget(client, store, connector_on, monkeypatch):
    """Discovery has its own per-network bucket: fetching it until it refuses leaves the
    token endpoint's bucket untouched, so a refresh from the same network still works."""
    reg, fid = await _account(client, "budget-discovery@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    monkeypatch.setattr(cost_admission, "MCP_OAUTH_DISCOVERY_NETWORK_LIMIT", 4)
    token_keys = {k for k in store.values if k.startswith("rl:mcp-oauth:token:")}

    for path in WELL_KNOWN:
        assert (await client.get(path)).status_code == 200, path
    refused = await client.get(WELL_KNOWN[0])
    assert (refused.status_code, refused.headers["Retry-After"]) == (429, "60")
    assert {k for k in store.values if k.startswith("rl:mcp-oauth:token:")} == token_keys
    reply = await _refresh(client, pair["client_id"], pair["refresh_token"])
    assert reply.status_code == 200, reply.text


@pytest.mark.security_foundation
async def test_state_budget_refuses_registration_and_authorize(
    client, store, connector_on, monkeypatch
):
    """Registration and authorize spend a closed global budget before they create
    a client, fetch client metadata or park a consent. Spent, both answer 429 with
    Retry-After and do none of that work, while a refresh, which never spends it, still works."""
    from app.services.mcp_connector import clients

    reg, fid = await _account(client, "budget-state@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    assert store.values["rl:mcp-oauth:state"]["count"] == 2  # one registration, one authorize
    work: list[str] = []
    real_register, real_resolve = clients.register, clients.resolve_for_authorize

    async def counted_register(*args, **kwargs):
        work.append("register")
        return await real_register(*args, **kwargs)

    async def counted_resolve(*args, **kwargs):
        work.append("resolve_client")
        return await real_resolve(*args, **kwargs)

    monkeypatch.setattr(clients, "register", counted_register)
    monkeypatch.setattr(clients, "resolve_for_authorize", counted_resolve)
    parked = {k for k in store.values if k.startswith("mcp:authz:")}

    _exhaust(store, "rl:mcp-oauth:state")
    registered = await client.post(
        "/api/v1/oauth/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "none",
        },
    )
    _, challenge = _pkce()
    cimd = await _authorize(client, _authorize_params(CIMD_URL, challenge))
    known = await _authorize(client, _authorize_params(pair["client_id"], challenge))
    for reply in (registered, cimd, known):
        assert (reply.status_code, reply.headers["Retry-After"]) == (429, "60"), reply.text
    assert work == []
    assert {k for k in store.values if k.startswith("mcp:authz:")} == parked

    refreshed = await _refresh(client, pair["client_id"], pair["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text


# --- No open redirect --------------------------------------------------------------------


async def test_authorize_error_never_redirects_to_a_registered_client(client, store, connector_on):
    """The security review's PoC: anyone can register a client with any redirect URI, so a
    malformed authorize link must not bounce the browser there. It gets our 400 page."""
    registered = await _register_client(client, redirect_uris=("https://evil.example/landing",))
    reply = await _authorize(
        client,
        {"client_id": registered["client_id"], "redirect_uri": "https://evil.example/landing"},
    )
    assert reply.status_code == 400, reply.text
    assert "location" not in reply.headers
    assert reply.json()["error"] == "unsupported_response_type"
    assert reply.headers["cache-control"] == "no-store"
    # A valid request still goes to OUR consent page (``_handle`` checks the path), never to
    # the client.
    _, challenge = _pkce()
    good = await _register_client(client)
    valid = await _authorize(client, _authorize_params(good["client_id"], challenge))
    _handle(valid)
    assert not valid.headers["location"].startswith(REDIRECT)


# --- One audit row per call --------------------------------------------------------------


def test_every_tool_and_prompt_has_closed_audit_reasons():
    names = [t.name for t in PATIENT_REGISTRY.visible_tools(frozenset({"read", "write"}))]
    names += [p.name for p in PATIENT_REGISTRY.visible_prompts(frozenset({"read", "write"}))]
    expected = {f"{name} {outcome}" for name in names for outcome in OUTCOMES}
    assert set(_FIXED_REASON_TEMPLATES[AuditAction.mcp_tool]) == expected


async def test_every_call_writes_one_closed_audit_row(client, store, connector_on):
    """Each tool or prompt call writes one ``mcp_tool`` row naming the call and its outcome,
    attributed to the login in the grant's family with the grant and the token as evidence.
    Nothing the client sent (arguments, a query) reaches the row."""
    reg, fid = await _account(client, "budget-audit@example.com")
    minted = await _minted(client, reg["access_token"], fid)
    raw = minted["token"]
    async with db.SessionLocal() as session:
        grant = (await session.execute(select(McpGrant))).scalar_one()
        token = (await session.execute(select(McpToken))).scalar_one()
    me = (await client.get("/me", headers=_auth(reg["access_token"]))).json()
    member = (await _call(client, raw, "list_people")).json()["result"]["structuredContent"]
    member_id = member["people"][0]["id"]
    await add_reading(
        client,
        reg["access_token"],
        uuid.UUID(fid),
        uuid.UUID(member_id),
        "weight",
        80.0,
        datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1),
    )

    secret = "SECRET-QUERY-TEXT"
    assert (await _call(client, raw, "search", query=secret)).status_code == 200
    refused = (await _call(client, raw, "get_labs", member_id=str(uuid.uuid4()))).json()
    assert refused["result"]["structuredContent"]["present"] is False
    bad = (
        await _call(client, raw, "get_measurement_summary", member_id=member_id, metric=secret)
    ).json()
    assert bad["result"]["isError"] is True
    prompt = await _rpc(
        client,
        raw,
        "prompts/get",
        {"name": "doctor_visit_prep", "arguments": {"member_id": member_id}},
    )
    assert "result" in prompt.json(), prompt.text
    bad_prompt = await _rpc(
        client,
        raw,
        "prompts/get",
        {"name": "doctor_visit_prep", "arguments": {"member_id": member_id, "days": secret}},
    )
    assert bad_prompt.json()["error"]["code"] == -32602
    unknown_tool = (await _call(client, raw, "no_such_tool")).json()["error"]
    assert unknown_tool == {"code": -32601, "message": "Unknown tool"}
    with pytest.MonkeyPatch.context() as patch:

        async def broken(*_args, **_kwargs):
            raise RuntimeError(secret)

        patch.setattr(reads, "data_overview", broken)
        failed = (await _call(client, raw, "list_data", member_id=member_id)).json()
    assert failed["error"] == {"code": -32603, "message": "Internal error"}

    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.action == AuditAction.mcp_tool)))
            .scalars()
            .all()
        )
    # The hidden tool answered "Unknown tool" and wrote no row.
    assert sorted(r.reason for r in rows) == sorted(
        [
            "list_people ok",
            "search ok",
            "get_labs ok",
            "get_measurement_summary refused",
            "doctor_visit_prep ok",
            "doctor_visit_prep refused",
            "list_data error",
        ]
    )
    for row in rows:
        assert row.actor_id == me["id"] and str(row.family_id) == fid
        assert set(row.evidence_ids) >= {str(grant.id), str(token.id)}
        assert secret not in (row.reason or "") and secret not in str(row.resource)
