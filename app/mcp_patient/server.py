"""The patient AI-assistant connector's MCP endpoint: ``POST /api/v1/mcp`` (GET/DELETE 405).

Only a connector token (``dmc_``) or an OAuth access token (``dma_``) works here, and neither works
anywhere else. In order: a browser Origin other than the patient web app's is refused; the
closed per-network budget runs before the bearer is looked up; the token resolves
(``tokens.resolve``: a policy refusal, including the connector switched off for the family,
keeps its 404, every other failure is the one 401 ``invalid_token`` with ``WWW-Authenticate``,
and only such a failure spends the closed global budget); the closed per-grant budget runs
(one bucket for every token of the grant), then the closed per-family budget across every
assistant into that family; the request commits the grant's ``last_used_at`` so no grant
row lock is held while a tool runs. Every tool is scoped to the grant's ONE family: the read
tools (``reads.py``, ``search.py``) for any grant, the preview -> confirm write tools
(``writes.py``) only for a write grant whose login can still write there. Each tool or prompt
call writes one ``mcp_tool`` audit row (``audit_call``); each underlying service call
writes its own audit row as well.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.state import get_v1_redis
from app.audit.log import AuditDetails, activate_key_unwrap_aggregation, record_audit
from app.config import get_settings
from app.db import get_session
from app.mcp.http import (
    NO_STORE,
    add_mcp_routes,
    app_origins,
    mcp_endpoint,
    normalize_origin,
    origin_refusal,
)
from app.mcp.registry import Registry, ResolvedCredential, ToolContext
from app.mcp_patient import reads, search, writes
from app.mcp_patient.prompts import PATIENT_INSTRUCTIONS, PROMPTS
from app.models.audit import ActorType, AuditAction
from app.security.grant_context import note_token_owner
from app.services.cost_admission import (
    admit_mcp_patient,
    admit_mcp_patient_family,
    admit_mcp_patient_global,
    admit_mcp_patient_network,
)
from app.services.mcp_connector import tokens
from app.services.ratelimit import client_identity, network_bucket
from app.tasks import commit_and_run_followups

router = APIRouter(tags=["v1-mcp"])

PATH = "/mcp"
_CREDENTIAL = "mcp_patient_credential"


def allowed_origins() -> set[str]:
    """The patient web app's origins (the browser user origins CORS admits for the SPA, and
    the configured app origin); hosted assistants and local clients send no Origin."""
    found = {normalize_origin(o) for o in get_settings().browser_user_origins}
    return {o for o in found if o} | app_origins()


async def audit_call(ctx: ToolContext, name: str, outcome: str) -> None:
    """One ``mcp_tool`` row per tool or prompt call: the registry's name and the
    outcome, attributed to the login in the grant's family, with the grant and the token as
    evidence. Never an argument or anything else the client sent."""
    reason = f"{name} {outcome}"
    await record_audit(
        ctx.session,
        actor_type=ActorType.user,
        actor_id=str(ctx.extra["user_id"]),
        action=AuditAction.mcp_tool,
        family_id=ctx.extra["family_id"],
        reason=reason,
        details=AuditDetails(related_ids=(ctx.extra["grant_id"], ctx.credential_id)),
    )


PATIENT_REGISTRY = Registry(
    "dossiermd",
    PATIENT_INSTRUCTIONS,
    (*reads.TOOLS, *search.TOOLS, *writes.TOOLS),
    PROMPTS,
    on_outcome=audit_call,
)


def _store() -> Any:
    """The main app's Redis (the mounted sub-app has no state of its own)."""
    return get_v1_redis()  # type: ignore[no-untyped-call]


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


async def resolve_patient(request: Request, session: AsyncSession) -> ResolvedCredential:
    """The live connector or access token behind the request, or the resolver's refusal."""
    resolved = await tokens.resolve(session, _bearer(request), now=datetime.now(UTC))
    # Keyed on the grant, not the token row: refreshing mints a new access
    # token, and must not mint a new budget with it.
    await admit_mcp_patient(_store(), resolved.grant.id)
    # Every assistant call into the family, all grants together, before any tool.
    await admit_mcp_patient_family(_store(), resolved.family_id)
    credential = ResolvedCredential(
        credential_id=resolved.token_id,
        scopes=resolved.scopes,
        extra=MappingProxyType(
            {
                "user": resolved.user,
                "user_id": resolved.user.id,
                "family_id": resolved.family_id,
                "grant_id": resolved.grant.id,
            }
        ),
    )
    # The grant's last_used_at; also ends the row lock that write took before any tool runs.
    await session.commit()
    # As for an API token (app/deps.py): one key-use log entry per call, kept when the tool
    # refuses, under the owner's name.
    activate_key_unwrap_aggregation(session)
    note_token_owner(resolved.user.id)
    return credential


async def _resolved(request: Request, _: AsyncSession) -> ResolvedCredential:
    credential: ResolvedCredential = getattr(request.state, _CREDENTIAL)
    return credential


_ENDPOINT = mcp_endpoint(
    _resolved,
    PATIENT_REGISTRY,
    realm="patient",
    allowed_origins=allowed_origins,
    get_redis=lambda _request: _store(),
    # The write tools' realtime publish follows the commit made through the routes' own seam.
    commit=commit_and_run_followups,
)


def _invalid_token(exc: HTTPException) -> Response:
    """RFC 6750's 401 in OAuth's own error shape, not the v1 envelope, so a hosted assistant
    reads ``WWW-Authenticate`` and starts its sign-in."""
    return JSONResponse(
        {"error": "invalid_token", "error_description": "invalid, expired or revoked token"},
        status_code=401,
        headers={**(exc.headers or {}), **NO_STORE},
    )


async def patient_mcp(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    refused = origin_refusal(request, allowed_origins)
    if refused is not None:
        return refused
    redis = _store()
    await admit_mcp_patient_network(redis, network_bucket(client_identity(request)))
    try:
        setattr(request.state, _CREDENTIAL, await resolve_patient(request, session))
    except HTTPException as exc:
        if exc.status_code == 401:
            # Only a bearer that matched no token row spends the global bucket:
            # a working token never does, and a matched but expired or revoked one keeps
            # its 401 with WWW-Authenticate, so a flood of guesses cannot stop a real client
            # from learning to refresh.
            if not getattr(exc, "matched", True):
                await admit_mcp_patient_global(redis)
            return _invalid_token(exc)
        raise
    return await _ENDPOINT(request, session)


add_mcp_routes(router, PATH, patient_mcp, include_in_schema=False)
