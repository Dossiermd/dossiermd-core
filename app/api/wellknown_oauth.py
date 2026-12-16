"""OAuth discovery for the patient MCP endpoint, served at the ROOT (never under ``/api``).

RFC 9728 protected resource metadata at ``/.well-known/oauth-protected-resource/api/v1/mcp`` (the
path-insertion form a 401's ``resource_metadata`` names) and RFC 8414 authorization server
metadata at ``/.well-known/oauth-authorization-server/api/v1/oauth`` (issuer
``<origin>/api/v1/oauth``), each with the bare root form beside it for clients that look there
first. The edge routes ``/.well-known/oauth-*`` here without stripping. Anonymous: the closed
per-network discovery budget runs first; while the ``mcp_connector`` flag is off everywhere
every document answers 404.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import get_redis
from app.services.cost_admission import admit_mcp_oauth_discovery_network
from app.services.mcp_connector import tokens
from app.services.ratelimit import client_identity, network_bucket

router = APIRouter(include_in_schema=False)


async def _admitted(request: Request, session: AsyncSession, redis: Any) -> None:
    # Discovery's own per-network bucket, so a flood of metadata fetches never
    # spends the token endpoint's; there is no lookup here, so no global bucket either.
    await admit_mcp_oauth_discovery_network(redis, network_bucket(client_identity(request)))
    if not await tokens.mcp_connector_available(session):
        raise HTTPException(404, "Not Found")


def _doc(body: dict[str, Any]) -> Response:
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.get("/.well-known/oauth-protected-resource/api/v1/mcp")
@router.get("/.well-known/oauth-protected-resource")
async def protected_resource_metadata(
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    await _admitted(request, session, redis)
    return _doc(
        {
            "resource": tokens.mcp_resource_url(),
            "authorization_servers": [tokens.issuer_url()],
            "scopes_supported": list(tokens.SCOPES_SUPPORTED),
            "bearer_methods_supported": ["header"],
        }
    )


@router.get("/.well-known/oauth-authorization-server/api/v1/oauth")
@router.get("/.well-known/oauth-authorization-server")
async def authorization_server_metadata(
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    await _admitted(request, session, redis)
    issuer = tokens.issuer_url()
    return _doc(
        {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "registration_endpoint": f"{issuer}/register",
            "revocation_endpoint": f"{issuer}/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": list(tokens.SCOPES_SUPPORTED),
            "client_id_metadata_document_supported": True,
        }
    )
