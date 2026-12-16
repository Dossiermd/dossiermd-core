"""The OAuth 2.1 authorization server for the patient MCP endpoint: ``/api/v1/oauth/*``.

Anonymous realm: hosted assistants (claude.ai, ChatGPT) call these server to server, and the browser
follows ``authorize``. Every route runs its closed per-network budget before any lookup (token
and revoke share one, authorize and registration another, so sign-in traffic never starves
refresh); the closed global budget is charged only after a FAILED client, code, refresh token
or verifier lookup. Registration and authorize, which create state or fetch a
client's metadata, also spend a separate closed global budget before that work.
While the ``mcp_connector`` flag is off everywhere, register, authorize and token answer 404
(revoke always works). Answers are RFC 6749 / 7591 JSON with
``Cache-Control: no-store``, built here rather than through the v1 error envelope, and the
token endpoint returns a plain ``JSONResponse`` with no response model. ``authorize`` never
redirects an error to the client.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.state import get_v1_redis
from app.db import get_session
from app.services.bounded_http import decode_strict_json
from app.services.cost_admission import (
    admit_mcp_oauth_authorize_network,
    admit_mcp_oauth_global,
    admit_mcp_oauth_state_global,
    admit_mcp_oauth_token_network,
)
from app.services.mcp_connector import clients, oauth, tokens
from app.services.ratelimit import client_identity, network_bucket

router = APIRouter(prefix="/oauth", tags=["v1-oauth"], include_in_schema=False)

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _json(
    status: int, body: Mapping[str, object], headers: dict[str, str] | None = None
) -> Response:
    return JSONResponse(body, status_code=status, headers={**_NO_STORE, **(headers or {})})


def _store() -> Any:
    """The main app's Redis (the mounted sub-app has no state of its own)."""
    return get_v1_redis()  # type: ignore[no-untyped-call]


async def _admitted(admission: Awaitable[None]) -> Response | None:
    """A missing store is the OAuth ``temporarily_unavailable`` with the code
    ``security_store_unavailable``; a spent budget stays the v1 429 (``Retry-After``)."""
    try:
        await admission
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return _unavailable()
    return None


def _network(request: Request) -> str | None:
    return network_bucket(client_identity(request))


async def admit_token_network(request: Request) -> Response | None:
    """The token and revoke endpoints' per-network budget, before any lookup."""
    return await _admitted(admit_mcp_oauth_token_network(_store(), _network(request)))


async def admit_authorize_network(request: Request) -> Response | None:
    """The authorize and registration endpoints' per-network budget, before any lookup."""
    return await _admitted(admit_mcp_oauth_authorize_network(_store(), _network(request)))


async def admit_state_global() -> Response | None:
    """The instance-wide budget on work that creates state (a registered client, a client
    metadata fetch, a parked consent), charged before that work. Separate from
    the failure-only global budget, so it never touches refresh."""
    return await _admitted(admit_mcp_oauth_state_global(_store()))


async def failed_lookup() -> Response | None:
    """A client, code, refresh token or verifier did not check out: charge the global budget. Never
    called for a lookup that succeeded."""
    return await _admitted(admit_mcp_oauth_global(_store()))


def _unavailable() -> Response:
    return _json(
        503,
        {
            "error": "temporarily_unavailable",
            "error_description": "AI assistant connections are temporarily unavailable.",
            "code": "security_store_unavailable",
        },
        {"Retry-After": "5"},
    )


async def _require_available(session: AsyncSession) -> None:
    if not await tokens.mcp_connector_available(session):
        raise HTTPException(404, "Not Found")


@router.post("/register")
async def register_client(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """RFC 7591 dynamic registration of a public client."""
    refused = await admit_authorize_network(request)
    if refused is not None:
        return refused
    await _require_available(session)
    try:
        doc = decode_strict_json(await request.body())
    except ValueError:
        return _json(
            400,
            {"error": "invalid_client_metadata", "error_description": "the body must be JSON"},
        )
    # Before the client row is created.
    refused = await admit_state_global()
    if refused is not None:
        return refused
    try:
        row = await clients.register(session, doc)
    except clients.ClientMetadataError as exc:
        return _json(400, {"error": exc.error, "error_description": exc.description})
    body = clients.registration_response(row)
    # Committed before the answer: a client id that leaves must exist.
    await session.commit()
    return _json(201, body)


@router.get("/authorize")
async def authorize(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """Validate the request, park it, and send the browser to the web consent page. An error
    is always this JSON page, never a redirect to the client: any internet client
    can register a redirect URI, so following it on error would be an open redirector."""
    refused = await admit_authorize_network(request)
    if refused is not None:
        return refused
    await _require_available(session)
    # Before any client metadata fetch or consent park: every authorize that gets as far
    # as work does one or the other.
    refused = await admit_state_global()
    if refused is not None:
        return refused
    params = {key: request.query_params.getlist(key) for key in request.query_params}
    try:
        handle = await oauth.authorize(session, _store(), params, now=datetime.now(UTC))
    except oauth.OAuthError as exc:
        # An unauthenticated request that failed changes nothing: a CIMD document fetched on
        # the way (a renamed client, new redirect URIs) is not stored.
        await session.rollback()
        if exc.failed_lookup:
            refused = await failed_lookup()
            if refused is not None:
                return refused
        retry = {"Retry-After": "5"} if exc.status == 503 else None
        return _json(exc.status, exc.body(), retry)
    except HTTPException as exc:
        if exc.status_code == 503:
            return _unavailable()
        raise
    # Committed before the redirect leaves, as token and registration do.
    await session.commit()
    consent = oauth.with_query(tokens.public_origin() + "/connect/authorize", {"request": handle})
    return RedirectResponse(consent, status_code=302, headers=_NO_STORE)


@router.post("/token")
async def token(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """The code exchange and refresh. A plain ``JSONResponse``: a token-bearing response model
    would be read as a session issuer by the route policy, and these are not sessions."""
    refused = await admit_token_network(request)
    if refused is not None:
        return refused
    await _require_available(session)
    form = await _form(request)
    if form is None:
        return _json(400, {"error": "invalid_request", "error_description": "send a form body"})
    now = datetime.now(UTC)
    try:
        grant_type = form.get("grant_type") or []
        if grant_type == ["authorization_code"]:
            body = await oauth.exchange_code(session, _store(), form, now=now)
        elif grant_type == ["refresh_token"]:
            body = await oauth.refresh(session, form, now=now)
        else:
            raise oauth.OAuthError(
                "unsupported_grant_type", "grant_type must be authorization_code or refresh_token"
            )
    except oauth.OAuthError as exc:
        # Committed before the answer: a reused refresh token's revocation must stick.
        await session.commit()
        if exc.failed_lookup:
            refused = await failed_lookup()
            if refused is not None:
                return refused
        return _json(exc.status, exc.body())
    except HTTPException as exc:
        if exc.status_code == 503:
            return _unavailable()
        raise
    # Committed before the answer: tokens that leave must exist, and a rotated refresh token
    # must be spent before its replacement is handed out.
    await session.commit()
    return _json(200, body)


@router.post("/revoke")
async def revoke(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """RFC 7009 token revocation. Always 200, so it says nothing about a token it does not know.
    Works whether or not the flag is on: ending access is never gated."""
    refused = await admit_token_network(request)
    if refused is not None:
        return refused
    form = await _form(request)
    if form is None:
        return _json(400, {"error": "invalid_request", "error_description": "send a form body"})
    try:
        found = await oauth.revoke(session, form, now=datetime.now(UTC))
    except oauth.OAuthError as exc:
        return _json(exc.status, exc.body())
    await session.commit()
    if not found:
        refused = await failed_lookup()
        if refused is not None:
            return refused
    return _json(200, {})


async def _form(request: Request) -> dict[str, list[str]] | None:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return None
    try:
        form = await request.form(max_files=0, max_fields=32)
    except Exception:  # noqa: BLE001 - a malformed body is the client's invalid_request
        return None
    out: dict[str, list[str]] = {}
    for key, value in form.multi_items():
        if not isinstance(value, str):
            return None
        out.setdefault(key, []).append(value)
    return out
