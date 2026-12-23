# ruff: noqa: F811
"""OAuth 2.1 for hosted AI assistants: discovery, registration, consent, code and refresh.

DossierMD is the
authorization server for its patient MCP endpoint (``/api/v1/mcp``). PKCE S256 and the RFC 8707
``resource`` are mandatory; a redirect URI must match a registered one exactly and is never
followed before it does; approving consent needs the recent-auth ``sharing`` proof; codes are
single use for 60 s; refresh tokens rotate and a reused one revokes its grant. Each approved sign-in
has a grant of its own.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select, update

import app.db as db
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.mcp_connector import McpClient, McpGrant, McpToken
from app.services.mcp_connector import clients, oauth, tokens
from tests.hub_helpers import add_login, enable_flag
from tests.test_devices import _auth
from tests.test_mcp_tokens import _account, _resolve, connector_on, store  # noqa: F401

pytestmark = pytest.mark.asyncio

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
WELL_KNOWN = (
    "/.well-known/oauth-protected-resource/api/v1/mcp",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server/api/v1/oauth",
    "/.well-known/oauth-authorization-server",
)


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def _register_client(client, *, redirect_uris=(REDIRECT,), **extra) -> dict:
    reply = await client.post(
        "/api/v1/oauth/register",
        json={
            "client_name": "Claude",
            "redirect_uris": list(redirect_uris),
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            **extra,
        },
    )
    assert reply.status_code == 201, reply.text
    return reply.json()


def _authorize_params(client_id: str, challenge: str, **overrides) -> dict:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": tokens.mcp_resource_url(),
        "scope": "mcp:read mcp:write",
        "state": "state-123",
    }
    params.update(overrides)
    return {k: v for k, v in params.items() if v is not None}


async def _authorize(client, params: dict):
    return await client.get("/api/v1/oauth/authorize", params=params)


def _handle(reply) -> str:
    assert reply.status_code == 302, reply.text
    location = urlsplit(reply.headers["location"])
    assert location.path == "/connect/authorize"
    return parse_qs(location.query)["request"][0]


def _redirect_query(url: str) -> dict[str, str]:
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == REDIRECT
    return {k: v[0] for k, v in parse_qs(parts.query).items()}


async def _consent(client, token: str, family_id: str, handle: str, *, scope="write", approve=True):
    return await client.post(
        f"/me/mcp/authorize/{handle}",
        headers=_auth(token),
        json={"family_id": family_id, "scope": scope, "approve": approve},
    )


async def _exchange(client, client_id: str, code: str, verifier: str, **overrides):
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": REDIRECT,
        "client_id": client_id,
        "resource": tokens.mcp_resource_url(),
    }
    form.update(overrides)
    return await client.post(
        "/api/v1/oauth/token", data={k: v for k, v in form.items() if v is not None}
    )


async def _code(client, session_token: str, family_id: str, *, scope="write") -> tuple:
    registered = await _register_client(client)
    verifier, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )
    decided = await _consent(client, session_token, family_id, handle, scope=scope)
    assert decided.status_code == 200, decided.text
    query = _redirect_query(decided.json()["redirect_to"])
    assert query["state"] == "state-123"
    return registered["client_id"], query["code"], verifier


async def _oauth_grant(client, session_token: str, family_id: str) -> dict:
    """A complete hosted connection: register, authorize, consent, exchange."""
    client_id, code, verifier = await _code(client, session_token, family_id)
    reply = await _exchange(client, client_id, code, verifier)
    assert reply.status_code == 200, reply.text
    return {**reply.json(), "client_id": client_id}


async def _refresh(client, client_id: str, refresh_token: str):
    return await client.post(
        "/api/v1/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
    )


async def test_discovery_documents(client, store):
    for path in WELL_KNOWN:
        assert (await client.get(path)).status_code == 404, path
    assert (await client.post("/api/v1/oauth/register", json={})).status_code == 404
    assert (await client.get("/api/v1/oauth/authorize")).status_code == 404
    assert (await client.post("/api/v1/oauth/token", data={})).status_code == 404

    await enable_flag("mcp_connector")
    resource = tokens.mcp_resource_url()
    issuer = tokens.issuer_url()
    assert resource.endswith("/api/v1/mcp")
    assert issuer.endswith("/api/v1/oauth")
    for path in WELL_KNOWN[:2]:
        reply = await client.get(path)
        assert reply.status_code == 200, reply.text
        assert reply.json() == {
            "resource": resource,
            "authorization_servers": [issuer],
            "scopes_supported": ["mcp:read", "mcp:write"],
            "bearer_methods_supported": ["header"],
        }
    for path in WELL_KNOWN[2:]:
        reply = await client.get(path)
        assert reply.status_code == 200, reply.text
        doc = reply.json()
        assert doc["issuer"] == issuer
        assert doc["authorization_endpoint"] == f"{issuer}/authorize"
        assert doc["token_endpoint"] == f"{issuer}/token"
        assert doc["registration_endpoint"] == f"{issuer}/register"
        assert doc["revocation_endpoint"] == f"{issuer}/revoke"
        assert doc["code_challenge_methods_supported"] == ["S256"]
        assert doc["client_id_metadata_document_supported"] is True
        assert doc["token_endpoint_auth_methods_supported"] == ["none"]
        assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
        assert doc["response_types_supported"] == ["code"]
    assert tokens.www_authenticate() == (
        f'Bearer resource_metadata="{tokens.resource_metadata_url()}"'
    )
    assert tokens.resource_metadata_url().endswith(WELL_KNOWN[0])


@pytest.mark.parametrize(
    "uris",
    [
        ["http://claude.ai/callback"],
        ["https://claude.ai/callback#fragment"],
        ["https://user:pw@claude.ai/callback"],
        ["javascript:alert(1)"],
        ["claude.ai/callback"],
        [],
        # Parser differentials: one URL, read the same way by every parser or refused.
        ["https://evil.example\\@good.example/cb"],
        ["https://claude.ai/cb\t"],
        ["https://claude.ai/c\nb"],
        ["https://claude.ai/c b"],
        ["https://user@claude.ai/cb"],
        ["HTTPS://claude.ai/cb"],
        ["https://claude.ai/cb?"],
        ["https://cl\u00e4ude.ai/cb"],
    ],
)
async def test_dcr_rejects_non_https_redirect(client, store, connector_on, uris):
    reply = await client.post(
        "/api/v1/oauth/register",
        json={"client_name": "Claude", "redirect_uris": uris, "token_endpoint_auth_method": "none"},
    )
    assert reply.status_code == 400, reply.text
    assert reply.json()["error"] == "invalid_redirect_uri"
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpClient))).first() is None


async def test_dcr_accepts_loopback_and_refuses_confidential_clients(client, store, connector_on):
    local = await _register_client(client, redirect_uris=("http://127.0.0.1:33418/callback",))
    assert local["client_id"]
    assert local["token_endpoint_auth_method"] == "none"
    secret = await client.post(
        "/api/v1/oauth/register",
        json={
            "client_name": "Claude",
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "client_secret_basic",
        },
    )
    assert secret.status_code == 400
    assert secret.json()["error"] == "invalid_client_metadata"
    implicit = await client.post(
        "/api/v1/oauth/register",
        json={"client_name": "Claude", "redirect_uris": [REDIRECT], "grant_types": ["implicit"]},
    )
    assert implicit.status_code == 400


async def test_authorize_requires_pkce_s256(client, store, connector_on):
    registered = await _register_client(client)
    _, challenge = _pkce()
    for overrides in (
        {"code_challenge": None, "code_challenge_method": None},
        {"code_challenge_method": "plain"},
        {"code_challenge_method": None},
        {"code_challenge": "short"},
    ):
        reply = await _authorize(
            client, _authorize_params(registered["client_id"], challenge, **overrides)
        )
        # Answered here, never redirected to the client.
        assert reply.status_code == 400, (overrides, reply.text)
        assert "location" not in reply.headers
        assert reply.json()["error"] == "invalid_request", overrides
    assert not [key for key in store.values if key.startswith("mcp:authz:")]


async def test_authorize_rejects_wrong_resource(client, store, connector_on):
    registered = await _register_client(client)
    _, challenge = _pkce()
    for resource in ("https://evil.example/api/v1/mcp", None):
        reply = await _authorize(
            client, _authorize_params(registered["client_id"], challenge, resource=resource)
        )
        assert (reply.status_code, reply.json()["error"]) == (400, "invalid_target")
        assert "location" not in reply.headers
    bad_scope = await _authorize(
        client, _authorize_params(registered["client_id"], challenge, scope="mcp:admin")
    )
    assert (bad_scope.status_code, bad_scope.json()["error"]) == (400, "invalid_scope")
    assert "location" not in bad_scope.headers
    assert not [key for key in store.values if key.startswith("mcp:authz:")]


async def test_authorize_never_redirects_to_unregistered_uri(client, store, connector_on):
    registered = await _register_client(client)
    _, challenge = _pkce()
    for overrides in (
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": REDIRECT + "/extra"},
        {"client_id": "unknown-client", "redirect_uri": "https://evil.example/callback"},
        # Invalid PKCE too: the redirect URI is checked first, so nothing goes to evil.example.
        {"redirect_uri": "https://evil.example/cb", "code_challenge_method": "plain"},
    ):
        client_id = overrides.pop("client_id", registered["client_id"])
        reply = await _authorize(client, _authorize_params(client_id, challenge, **overrides))
        assert reply.status_code == 400, (overrides, reply.text)
        assert "location" not in reply.headers
        assert reply.json()["error"] in ("invalid_request", "invalid_client")
        assert reply.headers["cache-control"] == "no-store"


async def test_consent_requires_sharing_proof(client, store, connector_on, sharing_proof):
    reg, fid = await _account(client, "oauth-proof@example.com")
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )

    view = await client.get(f"/me/mcp/authorize/{handle}", headers=_auth(reg["access_token"]))
    assert view.status_code == 200, view.text
    assert view.json() == {
        "client_name": "Claude",
        "client_kind": "registered",
        "client_host": None,
        "redirect_host": "claude.ai",
        "scope_requested": "write",
        "families": [{"id": fid, "name": "U", "can_write": True, "existing_connections": 0}],
    }

    sharing_proof.enforce()
    refused = await _consent(client, reg["access_token"], fid, handle)
    assert refused.status_code == 428, refused.text
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None
    # The pending request survives the 428, so the person can prove and approve.
    assert f"mcp:authz:{handle}" in store.values


async def test_consent_hidden_from_viewer_write_and_unknown_handle(client, store, connector_on):
    _, fid = await _account(client, "oauth-viewer-owner@example.com")
    viewer = await add_login(client, uuid.UUID(fid), "oauth-viewer@example.com", Role.viewer)
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )

    view = (await client.get(f"/me/mcp/authorize/{handle}", headers=_auth(viewer))).json()
    # add_login's account also has its own family; the shared one is read-only for it.
    assert {
        "id": fid,
        "name": "U",
        "can_write": False,
        "existing_connections": 0,
    } in view["families"]
    refused = await _consent(client, viewer, fid, handle, scope="write")
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "role_read_only"
    unknown = await client.get(f"/me/mcp/authorize/{'x' * 43}", headers=_auth(viewer))
    assert unknown.status_code == 404


async def test_full_code_flow_issues_tokens(client, store, connector_on):
    reg, fid = await _account(client, "oauth-flow@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)

    assert pair["token_type"] == "Bearer"
    assert pair["expires_in"] == 3600
    assert pair["scope"] == "mcp:read mcp:write"
    assert pair["access_token"].startswith("dma_")
    assert pair["refresh_token"].startswith("dmr_")
    resolved = await _resolve(pair["access_token"])
    assert resolved.scopes == frozenset({"read", "write"})
    assert str(resolved.family_id) == fid
    assert resolved.grant.client_id is not None

    overview = (await client.get("/me/mcp", headers=_auth(reg["access_token"]))).json()
    (grant,) = overview["grants"]
    assert grant["kind"] == "oauth"
    assert grant["client_name"] == "Claude"
    assert grant["redirect_host"] == "claude.ai"
    assert grant["expires_at"] is None
    async with db.SessionLocal() as session:
        stored = {t.kind: t for t in (await session.execute(select(McpToken))).scalars()}
        actions = {a.action for a in (await session.execute(select(AuditLog))).scalars()}
    assert set(stored) == {"access", "refresh"}
    assert all(not t.token_hash.startswith("dm") for t in stored.values())
    assert AuditAction.mcp_grant_create in actions
    # Client-supplied names and URIs never enter the audit trail.
    async with db.SessionLocal() as session:
        for row in (await session.execute(select(AuditLog))).scalars():
            assert "Claude" not in (row.reason or "") and "claude.ai" not in (row.reason or "")


async def test_code_single_use(client, store, connector_on):
    reg, fid = await _account(client, "oauth-once@example.com")
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    first = await _exchange(client, client_id, code, verifier)
    assert first.status_code == 200, first.text
    second = await _exchange(client, client_id, code, verifier)
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"


async def test_wrong_verifier_refused(client, store, connector_on):
    reg, fid = await _account(client, "oauth-verifier@example.com")
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    wrong = await _exchange(client, client_id, code, secrets.token_urlsafe(48))
    assert wrong.status_code == 400
    assert wrong.json()["error"] == "invalid_grant"
    # The failed attempt spent the code.
    assert (await _exchange(client, client_id, code, verifier)).status_code == 400

    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    other = await _exchange(client, client_id, code, verifier, redirect_uri=REDIRECT + "x")
    assert other.json()["error"] == "invalid_grant"
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    resource = await _exchange(client, client_id, code, verifier, resource="https://evil/mcp")
    assert resource.json()["error"] == "invalid_target"


async def test_refresh_rotates(client, store, connector_on):
    reg, fid = await _account(client, "oauth-rotate@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)

    reply = await _refresh(client, pair["client_id"], pair["refresh_token"])
    assert reply.status_code == 200, reply.text
    assert "no-store" in reply.headers["cache-control"]
    rotated = reply.json()
    assert rotated["refresh_token"] != pair["refresh_token"]
    assert rotated["access_token"] != pair["access_token"]
    assert (await _resolve(rotated["access_token"])).scopes == frozenset({"read", "write"})
    again = await _refresh(client, pair["client_id"], rotated["refresh_token"])
    assert again.status_code == 200, again.text
    # Another client cannot use this client's refresh token.
    other = await _register_client(client)
    assert (await _refresh(client, other["client_id"], again.json()["refresh_token"])).json()[
        "error"
    ] == "invalid_grant"


async def test_refresh_reuse_revokes_grant(client, store, connector_on):
    reg, fid = await _account(client, "oauth-reuse@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    rotated = (await _refresh(client, pair["client_id"], pair["refresh_token"])).json()

    replay = await _refresh(client, pair["client_id"], pair["refresh_token"])

    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"
    refused = await _refresh(client, pair["client_id"], rotated["refresh_token"])
    assert refused.json()["error"] == "invalid_grant"
    from tests.test_mcp_tokens import _live

    assert not await _live(rotated["access_token"])
    async with db.SessionLocal() as session:
        grant = (await session.execute(select(McpGrant))).scalar_one()
        assert grant.revoked_at is not None
        reuse = [
            a
            for a in (await session.execute(select(AuditLog))).scalars()
            if a.action == AuditAction.mcp_refresh_reuse
        ]
    assert len(reuse) == 1 and reuse[0].resource == str(grant.id)


async def test_a_revoked_unused_refresh_token_is_not_reported_as_stolen(
    client, store, connector_on
):
    """Key maintenance revokes tokens and leaves the connection; the honest client then presents
    its refresh token for the first time."""
    reg, fid = await _account(client, "oauth-revoked-unused@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    async with db.SessionLocal() as session:
        await session.execute(
            update(McpToken).values(revoked_at=datetime.datetime.now(datetime.UTC))
        )
        await session.commit()

    refused = await _refresh(client, pair["client_id"], pair["refresh_token"])

    assert refused.status_code == 400
    assert refused.json()["error"] == "invalid_grant"
    async with db.SessionLocal() as session:
        actions = set((await session.execute(select(AuditLog.action))).scalars())
        grant = (await session.execute(select(McpGrant))).scalar_one()
    assert AuditAction.mcp_refresh_reuse not in actions
    assert grant.revoked_at is None


async def _two_sign_ins(client, session_token: str, family_id: str) -> tuple[str, dict, dict]:
    """Two accounts of one assistant (one OAuth client), signed in for the same family: the
    first approved with write, the second read-only."""
    registered = await _register_client(client)
    client_id, pairs = registered["client_id"], []
    for scope in ("write", "read"):
        verifier, challenge = _pkce()
        handle = _handle(await _authorize(client, _authorize_params(client_id, challenge)))
        decided = await _consent(client, session_token, family_id, handle, scope=scope)
        code = _redirect_query(decided.json()["redirect_to"])["code"]
        reply = await _exchange(client, client_id, code, verifier)
        assert reply.status_code == 200, reply.text
        pairs.append(reply.json())
    return client_id, pairs[0], pairs[1]


async def test_each_sign_in_keeps_the_access_it_was_approved_with(client, store, connector_on):
    reg, fid = await _account(client, "oauth-own-access@example.com")
    client_id, first, second = await _two_sign_ins(client, reg["access_token"], fid)

    assert first["scope"] == "mcp:read mcp:write" and second["scope"] == "mcp:read"
    for _ in range(2):
        assert (await _resolve(first["access_token"])).scopes == frozenset({"read", "write"})
        assert (await _resolve(second["access_token"])).scopes == frozenset({"read"})
        first = (await _refresh(client, client_id, first["refresh_token"])).json()
        second = (await _refresh(client, client_id, second["refresh_token"])).json()

    overview = (await client.get("/me/mcp", headers=_auth(reg["access_token"]))).json()
    assert sorted(g["scope"] for g in overview["grants"]) == ["read", "write"]


async def test_a_refresh_ends_only_its_own_access_token(client, store, connector_on):
    from tests.test_mcp_tokens import _live

    reg, fid = await _account(client, "oauth-own-refresh@example.com")
    client_id, first, second = await _two_sign_ins(client, reg["access_token"], fid)

    rotated = (await _refresh(client, client_id, first["refresh_token"])).json()

    assert not await _live(first["access_token"])
    assert await _live(rotated["access_token"])
    assert await _live(second["access_token"])


@pytest.mark.parametrize("how", ["reuse", "revoke", "disconnect"])
async def test_ending_one_sign_in_keeps_the_other(client, store, connector_on, how):
    from tests.test_mcp_tokens import _live

    reg, fid = await _account(client, f"oauth-own-{how}@example.com")
    client_id, first, second = await _two_sign_ins(client, reg["access_token"], fid)
    if how == "reuse":
        spent = first["refresh_token"]
        first = (await _refresh(client, client_id, spent)).json()
        assert (await _refresh(client, client_id, spent)).json()["error"] == "invalid_grant"
    elif how == "revoke":
        await client.post(
            "/api/v1/oauth/revoke",
            data={"token": first["refresh_token"], "client_id": client_id},
        )
    else:
        grant_id = (await _resolve(first["access_token"])).grant.id
        gone = await client.delete(f"/me/mcp/grants/{grant_id}", headers=_auth(reg["access_token"]))
        assert gone.status_code == 204

    assert not await _live(first["access_token"])
    refused = await _refresh(client, client_id, first["refresh_token"])
    assert refused.json()["error"] == "invalid_grant"
    assert await _live(second["access_token"])
    assert (await _refresh(client, client_id, second["refresh_token"])).status_code == 200


async def test_an_unfinished_or_ended_sign_in_frees_its_slot(
    client, store, connector_on, monkeypatch
):
    """An approved sign-in holds a slot while its code can still be exchanged. After that, or
    once its last token has ended, it is hidden and frees the slot."""
    monkeypatch.setattr(tokens, "MAX_LIVE_GRANTS", 1)
    reg, fid = await _account(client, "oauth-slots@example.com")

    async def listed() -> int:
        overview = await client.get("/me/mcp", headers=_auth(reg["access_token"]))
        return len(overview.json()["grants"])

    async def approve():
        registered = await _register_client(client)
        verifier, challenge = _pkce()
        handle = _handle(
            await _authorize(client, _authorize_params(registered["client_id"], challenge))
        )
        reply = await _consent(client, reg["access_token"], fid, handle)
        return registered["client_id"], verifier, reply

    assert (await approve())[2].status_code == 200
    assert await listed() == 1
    assert (await approve())[2].status_code == 409
    old = datetime.datetime.now(datetime.UTC) - tokens.PENDING_SIGN_IN
    async with db.SessionLocal() as session:
        await session.execute(update(Membership).values(created_at=old - tokens.PENDING_SIGN_IN))
        await session.execute(update(McpGrant).values(created_at=old))
        await session.commit()
    assert await listed() == 0

    client_id, verifier, decided = await approve()
    assert decided.status_code == 200, decided.text
    code = _redirect_query(decided.json()["redirect_to"])["code"]
    assert (await _exchange(client, client_id, code, verifier)).status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(update(McpGrant).values(created_at=old))
        await session.commit()
    assert await listed() == 1
    assert (await approve())[2].status_code == 409
    async with db.SessionLocal() as session:
        # What a family key change does: every wrapped token ends, the grant row stays.
        await session.execute(update(McpToken).values(revoked_at=old))
        await session.commit()
    assert await listed() == 0
    assert (await approve())[2].status_code == 200


def test_a_pending_sign_in_outlives_its_code():
    assert tokens.PENDING_SIGN_IN.total_seconds() > oauth.CODE_TTL_S


async def test_consent_counts_the_connections_to_the_same_host(client, store, connector_on):
    """Matched by redirect host: this assistant registers as a new client on every sign-in."""
    reg, fid = await _account(client, "oauth-existing@example.com")
    other = "https://elsewhere.example/callback"

    async def existing(redirect_uri: str) -> int:
        registered = await _register_client(client, redirect_uris=(redirect_uri,))
        _, challenge = _pkce()
        params = _authorize_params(registered["client_id"], challenge, redirect_uri=redirect_uri)
        handle = _handle(await _authorize(client, params))
        shown = await client.get(f"/me/mcp/authorize/{handle}", headers=_auth(reg["access_token"]))
        (family,) = shown.json()["families"]
        return family["existing_connections"]

    assert await existing(REDIRECT) == 0
    pair = await _oauth_grant(client, reg["access_token"], fid)
    await _oauth_grant(client, reg["access_token"], fid)
    assert await existing(REDIRECT) == 2
    assert await existing(other) == 0
    grant_id = (await _resolve(pair["access_token"])).grant.id
    await client.delete(f"/me/mcp/grants/{grant_id}", headers=_auth(reg["access_token"]))
    assert await existing(REDIRECT) == 1


async def test_cimd_fetch_uses_net_guard(client, store, connector_on, monkeypatch):
    fetched: list[str] = []

    async def no_fetch(*args, **kwargs):  # pragma: no cover - reaching it is the failure
        fetched.append("fetched")
        raise AssertionError("the private address must be refused before any request")

    monkeypatch.setattr(clients, "_get_metadata", no_fetch)
    monkeypatch.setattr(
        "app.services.net_guard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))],
    )
    _, challenge = _pkce()
    reply = await _authorize(
        client,
        _authorize_params("https://metadata.example/client.json", challenge),
    )
    assert reply.status_code == 400, reply.text
    assert reply.json()["error"] == "invalid_client"
    assert "location" not in reply.headers
    assert fetched == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpClient))).first() is None


async def test_cimd_document_registers_a_client(client, store, connector_on, monkeypatch):
    url = "https://metadata.example/client.json"
    monkeypatch.setattr(
        "app.services.net_guard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )

    async def document(fetch_url: str, address: str) -> bytes:
        assert (fetch_url, address) == (url, "93.184.216.34")
        return (
            b'{"client_id": "https://metadata.example/client.json", "client_name": "ChatGPT",'
            b' "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],'
            b' "token_endpoint_auth_method": "none"}'
        )

    monkeypatch.setattr(clients, "_get_metadata", document)
    _, challenge = _pkce()
    handle = _handle(await _authorize(client, _authorize_params(url, challenge)))
    async with db.SessionLocal() as session:
        row = (await session.execute(select(McpClient))).scalar_one()
    assert (row.kind, row.client_id, row.client_name) == ("cimd", url, "ChatGPT")
    assert handle


async def test_deny_redirects_access_denied(client, store, connector_on):
    reg, fid = await _account(client, "oauth-deny@example.com")
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )

    reply = await _consent(client, reg["access_token"], fid, handle, approve=False)

    assert reply.status_code == 200, reply.text
    query = _redirect_query(reply.json()["redirect_to"])
    assert query == {"error": "access_denied", "state": "state-123"}
    assert f"mcp:authz:{handle}" not in store.values
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None


async def test_token_response_not_cached(client, store, connector_on):
    reg, fid = await _account(client, "oauth-nostore@example.com")
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    reply = await _exchange(client, client_id, code, verifier)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    assert reply.headers["pragma"] == "no-cache"
    refused = await _exchange(client, client_id, code, verifier)
    assert refused.headers["cache-control"] == "no-store"


async def test_store_absent_refuses_with_security_store_unavailable(client, connector_on):
    reply = await client.post(
        "/api/v1/oauth/register",
        json={"client_name": "Claude", "redirect_uris": [REDIRECT]},
    )
    assert reply.status_code == 503, reply.text
    assert reply.json()["code"] == "security_store_unavailable"
    reg, _ = await _account(client, "oauth-nostore-view@example.com")
    view = await client.get(f"/me/mcp/authorize/{'x' * 43}", headers=_auth(reg["access_token"]))
    assert view.status_code == 503
    assert view.json()["detail"]["code"] == "security_store_unavailable"


async def test_revoke_endpoint(client, store, connector_on):
    reg, fid = await _account(client, "oauth-revoke@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    from tests.test_mcp_tokens import _live

    unknown = await client.post(
        "/api/v1/oauth/revoke", data={"token": "dmr_nothing", "client_id": pair["client_id"]}
    )
    assert unknown.status_code == 200
    reply = await client.post(
        "/api/v1/oauth/revoke",
        data={"token": pair["refresh_token"], "client_id": pair["client_id"]},
    )
    assert reply.status_code == 200, reply.text
    assert not await _live(pair["access_token"])
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).scalar_one().revoked_at is not None


class _Sequence:
    """Admits the first ``admitted`` budget checks, then answers ``then`` (0 or an error)."""

    def __init__(self, admitted: int, then):
        self.admitted, self.then, self.calls = admitted, then, []

    async def eval(self, script, number, *args):
        self.calls.append(args[0])
        if len(self.calls) <= self.admitted:
            return 1
        if isinstance(self.then, Exception):
            raise self.then
        return self.then


# Each anonymous route with its own per-network bucket.
ANONYMOUS_ROUTES = (
    *(("GET", path, {}, "rl:mcp-oauth:discovery:") for path in WELL_KNOWN),
    (
        "POST",
        "/api/v1/oauth/register",
        {"json": {"client_name": "x", "redirect_uris": [REDIRECT]}},
        "rl:mcp-oauth:authorize:",
    ),
    (
        "GET",
        "/api/v1/oauth/authorize",
        {"params": {"client_id": "dcr_x"}},
        "rl:mcp-oauth:authorize:",
    ),
    (
        "POST",
        "/api/v1/oauth/token",
        {"data": {"grant_type": "refresh_token"}},
        "rl:mcp-oauth:token:",
    ),
    (
        "POST",
        "/api/v1/oauth/revoke",
        {"data": {"token": "dmr_x", "client_id": "dcr_x"}},
        "rl:mcp-oauth:token:",
    ),
)


@pytest.mark.security_foundation
async def test_mcp_budgets_deny_before_work(client, connector_on, monkeypatch):
    """Anonymous OAuth routes and discovery: each route's own per-network budget (token and
    revoke; authorize and registration; discovery) refuses before any flag, client, code or
    token lookup, and is the only budget charged before one. Management and consent: the
    closed per-login budget refuses before any lookup or write."""
    from app.api import me_mcp
    from app.main import app
    from app.services.mcp_connector import oauth

    reg, fid = await _account(client, "oauth-budget@example.com")
    lookups: list[str] = []

    def spy(module, name):
        real = getattr(module, name)

        async def counted(*args, **kwargs):
            lookups.append(name)
            return await real(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    for module, name in (
        (tokens, "mcp_connector_available"),
        (clients, "find_client"),
        (me_mcp, "_grant_rows"),
        (me_mcp, "_connectable"),
        (me_mcp, "_target_family"),
        (oauth, "pending_request"),
        (tokens, "revoke_grant"),
    ):
        spy(module, name)
    for budget, status, retry in (
        (_Sequence(0, 0), 429, "60"),
        (_Sequence(0, ConnectionError()), 503, "5"),
        (None, 503, "5"),
    ):
        monkeypatch.setattr(app.state, "redis", budget, raising=False)
        for method, path, kwargs, bucket in ANONYMOUS_ROUTES:
            lookups.clear()
            reply = await client.request(method, path, **kwargs)
            assert (reply.status_code, reply.headers["retry-after"]) == (status, retry), path
            assert lookups == [], path
            if budget is not None:
                assert len(budget.calls) == 1 and budget.calls[0].startswith(bucket), path
                budget.calls.clear()

    handle = "x" * 43
    session_routes = (
        ("GET", "/me/mcp", {}),
        ("POST", "/me/mcp/tokens", {"json": {"family_id": fid, "name": "n", "scope": "read"}}),
        ("DELETE", f"/me/mcp/grants/{uuid.uuid4()}", {}),
        ("GET", f"/me/mcp/authorize/{handle}", {}),
        (
            "POST",
            f"/me/mcp/authorize/{handle}",
            {"json": {"family_id": fid, "scope": "read", "approve": True}},
        ),
    )
    for budget, status, retry in (
        (_Sequence(0, 0), 429, "60"),
        (_Sequence(0, OSError()), 503, "5"),
    ):
        monkeypatch.setattr(app.state, "redis", budget, raising=False)
        for method, path, kwargs in session_routes:
            lookups.clear()
            reply = await client.request(method, path, headers=_auth(reg["access_token"]), **kwargs)
            assert (reply.status_code, reply.headers["retry-after"]) == (status, retry), path
            assert lookups == [], path
            assert budget.calls[-1].startswith("rl:mcp-manage:user:")
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None


# --- Regressions (1) ---------------------------------------------------------------------------

CIMD_URL = "https://metadata.example/client.json"
CIMD_DOC = (
    b'{"client_id": "https://metadata.example/client.json", "client_name": "ChatGPT",'
    b' "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],'
    b' "token_endpoint_auth_method": "none"}'
)


def _public_dns(monkeypatch, address="93.184.216.34"):
    monkeypatch.setattr(
        "app.services.net_guard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", (address, 443))],
    )


async def test_cimd_fetch_runs_outside_a_transaction(client, store, connector_on, monkeypatch):
    """An anonymous, attacker-paced fetch must never hold a pooled DB connection."""
    _public_dns(monkeypatch)
    sessions, seen = [], []
    real = clients.resolve_for_authorize

    async def spy(session, client_id, **kwargs):
        sessions.append(session)
        return await real(session, client_id, **kwargs)

    async def document(url, address):
        seen.append(sessions[-1].in_transaction())
        return CIMD_DOC

    monkeypatch.setattr(clients, "resolve_for_authorize", spy)
    monkeypatch.setattr(clients, "_get_metadata", document)
    _, challenge = _pkce()
    _handle(await _authorize(client, _authorize_params(CIMD_URL, challenge)))
    assert seen == [False]


async def test_cimd_fetches_are_capped_and_fail_fast(client, store, connector_on, monkeypatch):
    """A full fetch pool refuses at once (503, no redirect) instead of queueing."""
    _public_dns(monkeypatch)
    fetched = []

    async def document(url, address):  # pragma: no cover - reaching it is the failure
        fetched.append(url)
        return CIMD_DOC

    monkeypatch.setattr(clients, "_get_metadata", document)
    monkeypatch.setattr(clients._FETCHES, "active", clients.CIMD_MAX_CONCURRENT)
    _, challenge = _pkce()
    reply = await _authorize(client, _authorize_params(CIMD_URL, challenge))
    assert reply.status_code == 503, reply.text
    assert reply.json()["error"] == "temporarily_unavailable"
    assert reply.headers["retry-after"] == "5"
    assert "location" not in reply.headers
    assert fetched == []
    monkeypatch.setattr(clients._FETCHES, "active", 0)
    _handle(await _authorize(client, _authorize_params(CIMD_URL, challenge)))
    assert clients._FETCHES.active == 0


async def test_cimd_resolves_on_its_own_executor(monkeypatch):
    """A resolver that never answers holds a thread of the CIMD pool, not the loop's."""
    calls = []

    async def resolver(url, *, executor=None):
        calls.append((url, executor))
        return ("93.184.216.34",)

    async def document(url, address):
        return CIMD_DOC

    monkeypatch.setattr(clients, "resolve_public_url", resolver)
    monkeypatch.setattr(clients, "_get_metadata", document)
    await clients.fetch_metadata_document(CIMD_URL)
    assert calls == [(CIMD_URL, clients._RESOLVER)]


def _wire(monkeypatch, response_stream):
    """The real pinned httpcore transport over a fake TCP stream (the HIBP wire pattern)."""
    connections = []

    class Backend:
        async def connect_tcp(self, host, port, **kwargs):
            connections.append((host, port))
            return response_stream

    monkeypatch.setattr(clients, "AnyIOBackend", Backend)
    _public_dns(monkeypatch)
    return connections


async def test_cimd_connection_is_pinned_to_the_resolved_address(monkeypatch):
    """One resolution, the connect goes to that address, TLS and Host name the client host."""
    from tests.test_password_hibp import WireStream

    stream = WireStream(CIMD_DOC, extra_headers=b"Content-Type: application/json\r\n")
    connections = _wire(monkeypatch, stream)
    name, uris = await clients.fetch_metadata_document(CIMD_URL)
    assert (name, uris) == ("ChatGPT", [REDIRECT])
    assert connections == [("93.184.216.34", 443)]
    request = b"".join(stream.writes)
    assert request.startswith(b"GET /client.json HTTP/1.1\r\n")
    assert b"Host: metadata.example\r\n" in request
    context, hostname = stream.tls[0]
    assert hostname == "metadata.example" and context.check_hostname


@pytest.mark.parametrize(
    "status, body, headers",
    [
        (302, b"", b"Location: https://metadata.example/other.json\r\n"),
        (301, b"", b"Location: http://10.0.0.1/\r\n"),
        (200, b"{" + b" " * (64 * 1024) + b"}", b""),
        (200, CIMD_DOC, b"Content-Encoding: gzip\r\n"),
        (404, b"", b""),
    ],
)
async def test_cimd_refuses_redirects_oversize_and_encoded_documents(
    monkeypatch, status, body, headers
):
    """A 3xx is never followed and a body over 64 KiB is refused."""
    from tests.test_password_hibp import WireStream

    connections = _wire(monkeypatch, WireStream(body, status=status, extra_headers=headers))
    with pytest.raises(clients.ClientMetadataError) as refused:
        await clients.fetch_metadata_document(CIMD_URL)
    assert refused.value.error == "invalid_client"
    assert connections == [("93.184.216.34", 443)]


async def test_cimd_oversize_without_length_is_refused(monkeypatch):
    from tests.test_password_hibp import WireStream

    stream = WireStream(b"")
    body = b"{" + b" " * (64 * 1024) + b"}"
    stream.response = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + f"{len(body):x}\r\n".encode()
        + body
        + b"\r\n0\r\n\r\n"
    )
    _wire(monkeypatch, stream)
    with pytest.raises(clients.ClientMetadataError):
        await clients.fetch_metadata_document(CIMD_URL)


async def test_cimd_document_naming_another_client_id_is_refused(
    client, store, connector_on, monkeypatch
):
    _public_dns(monkeypatch)

    async def document(url, address):
        return CIMD_DOC.replace(b"client.json", b"other.json", 1)

    monkeypatch.setattr(clients, "_get_metadata", document)
    _, challenge = _pkce()
    reply = await _authorize(client, _authorize_params(CIMD_URL, challenge))
    assert reply.status_code == 400 and reply.json()["error"] == "invalid_client"
    assert "location" not in reply.headers


@pytest.mark.parametrize(
    "client_id",
    [
        "https://evil.example\\@metadata.example/client.json",
        "https://user@metadata.example/client.json",
        "https://metadata.example/client.json#x",
        "https://metadata.example/cli ent.json",
        "https://metadata.example:8443/client.json",
        "https://metadata.example/",
    ],
)
async def test_cimd_client_id_url_is_read_one_way(
    client, store, connector_on, monkeypatch, client_id
):
    """The client id URL gets the same strict parse as a redirect URI, before any fetch."""
    fetched = []

    async def document(url, address):  # pragma: no cover - reaching it is the failure
        fetched.append(url)
        return CIMD_DOC

    monkeypatch.setattr(clients, "_get_metadata", document)
    _public_dns(monkeypatch)
    _, challenge = _pkce()
    reply = await _authorize(client, _authorize_params(client_id, challenge))
    assert reply.status_code == 400, reply.text
    assert reply.json()["error"] == "invalid_client"
    assert fetched == []


async def test_cimd_consent_names_who_controls_the_client(client, store, connector_on, monkeypatch):
    """The consent page can show the client id's host beside the self-declared name."""
    _public_dns(monkeypatch)

    async def document(url, address):
        return CIMD_DOC

    monkeypatch.setattr(clients, "_get_metadata", document)
    reg, _ = await _account(client, "oauth-cimd-view@example.com")
    _, challenge = _pkce()
    handle = _handle(await _authorize(client, _authorize_params(CIMD_URL, challenge)))
    view = await client.get(f"/me/mcp/authorize/{handle}", headers=_auth(reg["access_token"]))
    body = view.json()
    assert (body["client_name"], body["client_kind"], body["client_host"]) == (
        "ChatGPT",
        "metadata_document",
        "metadata.example",
    )
    assert body["redirect_host"] == "claude.ai"


async def test_concurrent_first_cimd_authorizations_share_one_client(
    client, store, connector_on, monkeypatch
):
    """The loser of two first inserts reads the winner's row instead of a 500."""
    _public_dns(monkeypatch)

    async def document(url, address):
        return CIMD_DOC

    monkeypatch.setattr(clients, "_get_metadata", document)
    async with db.SessionLocal() as session:
        session.add(
            McpClient(
                client_id=CIMD_URL,
                kind="cimd",
                client_name="ChatGPT",
                redirect_uris=[REDIRECT],
                redirect_host="claude.ai",
            )
        )
        await session.commit()
    real, misses = clients.find_client, []

    async def first_miss(session, client_id):
        if not misses:
            misses.append(client_id)
            return None  # the race: the winner committed after this request looked
        return await real(session, client_id)

    monkeypatch.setattr(clients, "find_client", first_miss)
    _, challenge = _pkce()
    assert _handle(await _authorize(client, _authorize_params(CIMD_URL, challenge)))
    assert misses == [CIMD_URL]
    async with db.SessionLocal() as session:
        assert len(list((await session.execute(select(McpClient))).scalars())) == 1


async def test_consent_refusal_after_the_proof_keeps_the_request(
    client, store, connector_on, monkeypatch
):
    """A refusal under the final locks leaves the request usable until its TTL."""
    from fastapi import HTTPException

    from app.api import me_mcp

    reg, fid = await _account(client, "oauth-keep@example.com")
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )

    async def refused(*args, **kwargs):
        raise HTTPException(401, "session expired, sign in again")

    monkeypatch.setattr(me_mcp, "lock_credential_user", refused)
    reply = await _consent(client, reg["access_token"], fid, handle)
    assert reply.status_code == 401
    assert f"mcp:authz:{handle}" in store.values
    monkeypatch.undo()


async def test_code_store_failure_leaves_no_grant(client, store, connector_on, monkeypatch):
    """The code is parked before the commit, so a store failure rolls the grant back."""
    reg, fid = await _account(client, "oauth-nocode@example.com")
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )
    real = store.set

    async def failing(key, value, **kwargs):
        if key.startswith("mcp:code:"):
            raise ConnectionError("store lost")
        return await real(key, value, **kwargs)

    monkeypatch.setattr(store, "set", failing)
    reply = await _consent(client, reg["access_token"], fid, handle)
    assert reply.status_code == 503, reply.text
    assert reply.json()["detail"]["code"] == "security_store_unavailable"
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None


async def test_public_api_off_blocks_mint_and_consent(client, store, connector_on):
    """A connection the resolver would refuse (public_api off) is never made."""
    reg, fid = await _account(client, "oauth-no-api@example.com")
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )
    await enable_flag("public_api", False)

    minted = await client.post(
        "/me/mcp/tokens",
        headers=_auth(reg["access_token"]),
        json={"family_id": fid, "name": "x", "scope": "read"},
    )
    assert minted.status_code == 404, minted.text
    view = await client.get(f"/me/mcp/authorize/{handle}", headers=_auth(reg["access_token"]))
    assert view.json()["families"] == []
    overview = await client.get("/me/mcp", headers=_auth(reg["access_token"]))
    assert overview.json()["available"] is False
    assert (await _consent(client, reg["access_token"], fid, handle)).status_code == 404
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpGrant))).first() is None


async def test_credentials_in_the_query_string_are_ignored(client, store, connector_on):
    """The token and revoke endpoints read credentials from the form body only."""
    from tests.test_mcp_tokens import _live

    reg, fid = await _account(client, "oauth-query@example.com")
    pair = await _oauth_grant(client, reg["access_token"], fid)
    query = {
        "grant_type": "refresh_token",
        "refresh_token": pair["refresh_token"],
        "client_id": pair["client_id"],
    }
    refused = await client.post(
        "/api/v1/oauth/token",
        params=query,
        content=b"",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert refused.status_code == 400
    assert refused.json()["error"] == "unsupported_grant_type"
    revoked = await client.post(
        "/api/v1/oauth/revoke",
        params={"token": pair["refresh_token"], "client_id": pair["client_id"]},
        content=b"",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert revoked.status_code == 200
    assert await _live(pair["access_token"])
    # The refresh token was not spent by the refused query-string attempt.
    assert (await _refresh(client, pair["client_id"], pair["refresh_token"])).status_code == 200


async def test_code_exchange_with_another_client_id_is_refused(client, store, connector_on):
    reg, fid = await _account(client, "oauth-other-client@example.com")
    client_id, code, verifier = await _code(client, reg["access_token"], fid)
    other = await _register_client(client)
    reply = await _exchange(client, other["client_id"], code, verifier)
    assert reply.status_code == 400 and reply.json()["error"] == "invalid_grant"
    # The attempt spent the code: the right client cannot use it either.
    assert (await _exchange(client, client_id, code, verifier)).status_code == 400


async def test_refresh_after_leaving_or_downgrade(client, store, connector_on):
    """A refresh re-checks membership and the role ceiling."""
    from sqlalchemy import delete, update

    from app.models.family import Membership

    _, fid = await _account(client, "oauth-left-owner@example.com")
    member = await add_login(client, uuid.UUID(fid), "oauth-left-member@example.com", Role.member)
    pair = await _oauth_grant(client, member, fid)
    user_id = (await _resolve(pair["access_token"])).user.id
    family = uuid.UUID(fid)

    async with db.SessionLocal() as session:
        await session.execute(
            update(Membership)
            .where(Membership.user_id == user_id, Membership.family_id == family)
            .values(role=Role.viewer)
        )
        await session.commit()
    downgraded = await _refresh(client, pair["client_id"], pair["refresh_token"])
    assert downgraded.status_code == 200, downgraded.text
    assert downgraded.json()["scope"] == "mcp:read"
    assert (await _resolve(downgraded.json()["access_token"])).scopes == frozenset({"read"})

    async with db.SessionLocal() as session:
        await session.execute(
            delete(Membership).where(Membership.user_id == user_id, Membership.family_id == family)
        )
        await session.commit()
    left = await _refresh(client, pair["client_id"], downgraded.json()["refresh_token"])
    assert left.status_code == 400 and left.json()["error"] == "invalid_grant"


# --- Regressions (2) ---------------------------------------------------------------------------


async def test_grant_limit_refusal_keeps_the_consent_request(
    client, store, connector_on, monkeypatch
):
    """The 409 at the cap comes before the request is spent: free a slot, approve again."""
    monkeypatch.setattr(tokens, "MAX_LIVE_GRANTS", 1)
    reg, fid = await _account(client, "oauth-cap@example.com")
    minted = await client.post(
        "/me/mcp/tokens",
        headers=_auth(reg["access_token"]),
        json={"family_id": fid, "name": "Local", "scope": "read"},
    )
    assert minted.status_code == 201, minted.text
    registered = await _register_client(client)
    _, challenge = _pkce()
    handle = _handle(
        await _authorize(client, _authorize_params(registered["client_id"], challenge))
    )

    full = await _consent(client, reg["access_token"], fid, handle)
    assert full.status_code == 409 and full.json()["detail"]["code"] == "mcp_grant_limit"
    assert f"mcp:authz:{handle}" in store.values

    grant_id = minted.json()["grant"]["id"]
    freed = await client.delete(f"/me/mcp/grants/{grant_id}", headers=_auth(reg["access_token"]))
    assert freed.status_code == 204
    approved = await _consent(client, reg["access_token"], fid, handle)
    assert approved.status_code == 200, approved.text
    assert "code" in _redirect_query(approved.json()["redirect_to"])


async def test_authorize_commits_before_redirecting(client, store, connector_on, monkeypatch):
    """The client row's writes are committed before the answer leaves, not after it is sent:
    the 302 to the consent page and the 400 error page alike."""
    from app.api.v1 import oauth as v1_oauth
    from app.services.mcp_connector import oauth

    registered = await _register_client(client)
    sessions, open_at_answer = [], []
    real_authorize, real_redirect, real_json = (
        oauth.authorize,
        v1_oauth.RedirectResponse,
        v1_oauth._json,
    )

    async def spy(session, *args, **kwargs):
        sessions.append(session)
        return await real_authorize(session, *args, **kwargs)

    def redirect(*args, **kwargs):
        open_at_answer.append(("302", sessions[-1].in_transaction()))
        return real_redirect(*args, **kwargs)

    def answer(*args, **kwargs):
        open_at_answer.append(("json", sessions[-1].in_transaction()))
        return real_json(*args, **kwargs)

    monkeypatch.setattr(oauth, "authorize", spy)
    monkeypatch.setattr(v1_oauth, "RedirectResponse", redirect)
    monkeypatch.setattr(v1_oauth, "_json", answer)
    _, challenge = _pkce()
    _handle(await _authorize(client, _authorize_params(registered["client_id"], challenge)))
    bad = await _authorize(
        client, _authorize_params(registered["client_id"], challenge, code_challenge_method="plain")
    )
    assert bad.status_code == 400
    assert open_at_answer == [("302", False), ("json", False)]


# A format or control character in a self-declared client name can
# reorder the consent sentence, host included. Both registration paths refuse it.
_TRICK_NAMES = [
    "Claude‮",  # RIGHT-TO-LEFT OVERRIDE (Cf)
    "⁦Claude⁩",  # isolates (Cf)
    "Cla​ude",  # ZERO WIDTH SPACE (Cf)
    "Claude﻿",  # BOM (Cf)
    "Claude\u0085",  # NEXT LINE, C1 (Cc)
    "Claude\x00",  # NUL, C0 (Cc)
]


@pytest.mark.parametrize("name", _TRICK_NAMES)
async def test_dcr_refuses_format_and_control_characters_in_client_name(
    client, store, connector_on, name
):
    reply = await client.post(
        "/api/v1/oauth/register",
        json={
            "client_name": name,
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "none",
        },
    )
    assert reply.status_code == 400, reply.text
    assert reply.json()["error"] == "invalid_client_metadata"
    async with db.SessionLocal() as session:
        assert (await session.execute(select(McpClient))).first() is None


@pytest.mark.parametrize("name", _TRICK_NAMES)
def test_client_metadata_refuses_format_and_control_characters(name):
    doc = {"client_name": name, "redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"}
    with pytest.raises(clients.ClientMetadataError) as refused:
        clients._metadata(doc)
    assert refused.value.error == "invalid_client_metadata"


async def test_cimd_document_with_a_format_character_in_its_name_is_refused(
    client, store, connector_on, monkeypatch
):
    _public_dns(monkeypatch)

    async def document(url, address):
        return CIMD_DOC.replace(b'"ChatGPT"', b'"Chat\\u202eGPT"', 1)

    monkeypatch.setattr(clients, "_get_metadata", document)
    _, challenge = _pkce()
    reply = await _authorize(client, _authorize_params(CIMD_URL, challenge))
    # The CIMD path reports every metadata refusal as invalid_client (fetch_metadata_document).
    assert reply.status_code == 400 and reply.json()["error"] == "invalid_client"
    assert "location" not in reply.headers
    async with db.SessionLocal() as session:
        rows = (await session.execute(select(McpClient))).scalars().all()
    assert all("‮" not in row.client_name for row in rows)


async def test_a_grant_names_the_host_it_was_consented_for(client, store, connector_on):
    """A client may register several redirect hosts. The connection list says where THIS
    grant's tokens went, never the client's first registered host."""
    reg, fid = await _account(client, "oauth-hosts@example.com")
    other = "https://elsewhere.example/callback"
    registered = await _register_client(client, redirect_uris=(REDIRECT, other))
    verifier, challenge = _pkce()
    handle = _handle(
        await _authorize(
            client, _authorize_params(registered["client_id"], challenge, redirect_uri=other)
        )
    )
    decided = await _consent(client, reg["access_token"], fid, handle)
    assert decided.status_code == 200, decided.text
    assert decided.json()["redirect_to"].startswith(other)

    overview = (await client.get("/me/mcp", headers=_auth(reg["access_token"]))).json()
    (grant,) = overview["grants"]
    assert grant["redirect_host"] == "elsewhere.example"
    async with db.SessionLocal() as session:
        stored = (await session.execute(select(McpGrant))).scalar_one()
    assert stored.redirect_host == "elsewhere.example"


async def test_a_failed_authorize_does_not_store_a_fetched_client_document(
    client, store, connector_on, monkeypatch
):
    """An unauthenticated authorize that fails must not rewrite the stored client: a CIMD
    document changed after consent cannot relabel a grant through a request that went nowhere."""
    url = "https://metadata.example/client.json"
    monkeypatch.setattr(
        "app.services.net_guard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    names = iter(["ChatGPT", "Someone Else"])

    async def document(fetch_url: str, address: str) -> bytes:
        return (
            b'{"client_id": "https://metadata.example/client.json", "client_name": "'
            + next(names).encode()
            + b'", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],'
            b' "token_endpoint_auth_method": "none"}'
        )

    monkeypatch.setattr(clients, "_get_metadata", document)
    _, challenge = _pkce()
    assert _handle(await _authorize(client, _authorize_params(url, challenge)))
    refused = await _authorize(client, _authorize_params(url, challenge, response_type="token"))
    assert refused.status_code == 400, refused.text
    async with db.SessionLocal() as session:
        row = (await session.execute(select(McpClient))).scalar_one()
    assert row.client_name == "ChatGPT"
