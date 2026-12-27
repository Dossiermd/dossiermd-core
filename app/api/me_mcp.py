"""Settings → AI assistants, and the OAuth consent page's two calls.

Session-authenticated (the patient's own login). Minting a connector token and approving a
hosted assistant are outward shares: both need the recent-auth ``sharing`` proof for the family
(``require_sharing_auth``). A viewer may connect read-only; asking for write is 403
``role_read_only``. The ``mcp_connector`` flag is checked for the target family on every mint
and consent; revoking always works.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis, user_can_write
from app.models.family import Family, Membership
from app.models.mcp_connector import McpClient, McpGrant
from app.schemas.mcp_connector import (
    McpAuthorizeDecision,
    McpAuthorizeFamilyOut,
    McpAuthorizeRedirectOut,
    McpAuthorizeRequestOut,
    McpGrantOut,
    McpOverviewOut,
    McpTokenCreate,
    McpTokenCreatedOut,
)
from app.schemas.recent_auth import SHARING_RESPONSES
from app.services.api_key import lock_credential_user, require_keys_to_wrap
from app.services.cost_admission import admit_mcp_manage
from app.services.device_hold import require_settled_device
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.idempotency import Replayed, form_endpoint, receipt_for, reserve
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.mcp_connector import clients, oauth, tokens
from app.services.recent_auth import require_sharing_auth
from app.services.retry_errors import AUTH_RESPONSES

router = APIRouter(prefix="/me/mcp", tags=["mcp"], responses=AUTH_RESPONSES)

_MINT = PolicyAction("mint", "token")
# The resolver requires both on every call; mint and consent check the same pair.
_FEATURES = ("public_api", tokens.FLAG)
_NO_STORE = {"Cache-Control": "no-store"}


def _role_read_only() -> HTTPException:
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        {
            "code": "role_read_only",
            "message": "Your role in this family can connect an assistant read-only.",
        },
    )


async def _families(session: AsyncSession, user_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    rows = (
        await session.execute(
            select(Family.id, Family.name)
            .join(Membership, Membership.family_id == Family.id)
            .where(Membership.user_id == user_id)
            .order_by(Membership.created_at.asc(), Membership.id.asc())
        )
    ).all()
    return [(row.id, row.name) for row in rows]


async def _connectable(session: AsyncSession, user_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    """The login's families where the connector may be used now (flag, plan, live access)."""
    out = []
    for family_id, name in await _families(session, user_id):
        allowed = True
        for feature in _FEATURES:
            decision = await evaluate_target_policy(
                session, PolicyActor(user_id), family_id, feature, _MINT
            )
            allowed = allowed and decision.allowed
        if allowed:
            out.append((family_id, name))
    return out


async def _target_family(session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID) -> None:
    """404 unless the login is a member of the family and both policies every call is checked
    against (``public_api`` and ``mcp_connector``, as ``tokens.resolve`` does) allow it, so a
    connection is never made that could not be used."""
    member = await session.scalar(
        select(Membership.id).where(
            Membership.user_id == user_id, Membership.family_id == family_id
        )
    )
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    for feature in _FEATURES:
        await require_target_policy(session, PolicyActor(user_id), family_id, feature, _MINT)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


async def _freeze(session: AsyncSession, current: CurrentUser, family_id: uuid.UUID) -> None:
    """Family-first locks, a fresh policy check and the credential lock (which the PAT-rule sweep
    also takes, so a revocation can never miss a grant created alongside it)."""
    try:
        await lock_user_inbound_families(
            session, current.user_id, additional_family_ids={family_id}
        )
    except LookupError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "session expired, sign in again"
        ) from None
    await _target_family(session, current.user_id, family_id)
    await lock_credential_user(session, current.user_id, token_version=current.token_version)


async def _grant_rows(session: AsyncSession, user_id: uuid.UUID) -> list[McpGrantOut]:
    until = {grant.id: at for grant, at in await tokens.live_grants(session, user_id)}
    rows = (
        await session.execute(
            select(McpGrant, Family.name, McpClient)
            .join(Family, Family.id == McpGrant.family_id)
            .outerjoin(McpClient, McpClient.id == McpGrant.client_id)
            .where(McpGrant.id.in_(until))
            .order_by(McpGrant.created_at.desc(), McpGrant.id)
        )
    ).all()
    out = []
    for grant, family_name, client in rows:
        out.append(
            McpGrantOut(
                id=grant.id,
                family_id=grant.family_id,
                family_name=family_name,
                name=grant.name,
                client_name=client.client_name if client is not None else None,
                redirect_host=grant.redirect_host,
                scope="write" if grant.scope == "write" else "read",
                kind="connector" if client is None else "oauth",
                created_at=grant.created_at,
                last_used_at=grant.last_used_at,
                expires_at=until[grant.id] if client is None else None,
            )
        )
    return out


@router.get("", response_model=McpOverviewOut)
async def mcp_overview(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> McpOverviewOut:
    """The endpoint URL to paste into an assistant, and this login's live connections."""
    await admit_mcp_manage(redis, current.user_id)
    return McpOverviewOut(
        endpoint_url=tokens.mcp_resource_url(),
        grants=await _grant_rows(session, current.user_id),
        available=bool(await _connectable(session, current.user_id)),
    )


@router.post(
    "/tokens",
    response_model=McpTokenCreatedOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "role_read_only"},
        404: {"description": "Feature not available"},
        409: {"description": "mcp_grant_limit"},
        **SHARING_RESPONSES,
    },
)
async def create_mcp_token(
    req: McpTokenCreate,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key. The token is shown once and never stored, so the same "
            "key makes a new token and ends the connection the earlier try made."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> McpTokenCreatedOut:
    """Mint a connector token (``dmc_…``) for a local assistant. Shown once."""
    # Stamped by the access middleware, before sign-in or a database wait can hold the request.
    arrived: datetime = request.state.started_at
    await admit_mcp_manage(redis, current.user_id)
    await _target_family(session, current.user_id, req.family_id)
    if req.scope == "write" and not await user_can_write(session, current.user_id, req.family_id):
        raise _role_read_only()
    await require_settled_device(session, current)
    await require_keys_to_wrap(session, req.family_id)
    await require_sharing_auth(request, current, session, redis, req.family_id)
    await _freeze(session, current, req.family_id)
    if req.scope == "write" and not await user_can_write(session, current.user_id, req.family_id):
        raise _role_read_only()
    # A retry after a lost answer: only the first token's hash is stored, so it cannot be shown
    # again. The retry replaces it, before the connection limit is counted, and one try or ten
    # leave one live connection. ``reserve`` can expire what the request loaded.
    user_id, principal = current.user_id, current.principal
    endpoint = form_endpoint("mcp_token", req.family_id)
    receipt = await reserve(session, request, user_id, endpoint)
    if isinstance(receipt, Replayed):
        assert idempotency_key is not None  # noqa: S101 - the header the receipt was found by
        receipt = await receipt_for(session, idempotency_key.strip(), user_id, endpoint)
        assert receipt is not None  # noqa: S101 - under the login's lock
        if _aware(receipt.created_at) > arrived:
            # A stalled earlier try, overtaken by the retry whose token the person now holds.
            raise HTTPException(status.HTTP_409_CONFLICT, "a newer request made this token")
        lost = await session.scalar(
            select(McpGrant)
            .where(McpGrant.id == receipt.resource_id, McpGrant.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if lost is not None and lost.revoked_at is None:
            await tokens.revoke_grant(session, lost, principal=principal, now=datetime.now(UTC))
    grant, _, raw = await tokens.mint_connector(
        session,
        user_id=user_id,
        family_id=req.family_id,
        name=req.name,
        scope=req.scope,
        expires_in=req.expires_in,
        principal=principal,
        now=datetime.now(UTC),
    )
    if receipt is not None:
        receipt.resource_id = grant.id
        receipt.created_at = arrived  # which try holds the token
    await session.commit()
    (out,) = [row for row in await _grant_rows(session, user_id) if row.id == grant.id]
    response.headers.update(_NO_STORE)
    return McpTokenCreatedOut(grant=out, token=raw)


@router.delete(
    "/grants/{grant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "Connection not found"}},
)
async def revoke_mcp_grant(
    grant_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """End one connection and every token it issued. Always available, flag or not."""
    await admit_mcp_manage(redis, current.user_id)
    grant = (
        await session.execute(
            select(McpGrant)
            .where(McpGrant.id == grant_id, McpGrant.user_id == current.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if grant is None or grant.revoked_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    await tokens.revoke_grant(session, grant, principal=current.principal, now=datetime.now(UTC))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/authorize/{handle}",
    response_model=McpAuthorizeRequestOut,
    responses={404: {"description": "Authorization request not found"}},
)
async def view_mcp_authorization(
    handle: str,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> McpAuthorizeRequestOut:
    """What the consent page shows: who is asking, where the data goes, and the families this
    login can connect."""
    await admit_mcp_manage(redis, current.user_id)
    pending, client = await oauth.pending_request(session, redis, handle)
    host = clients.redirect_host(pending.redirect_uri)
    connected = Counter(
        grant.family_id
        for grant, _ in await tokens.live_grants(session, current.user_id)
        if grant.redirect_host == host
    )
    families = [
        McpAuthorizeFamilyOut(
            id=family_id,
            name=name,
            can_write=await user_can_write(session, current.user_id, family_id),
            existing_connections=connected[family_id],
        )
        for family_id, name in await _connectable(session, current.user_id)
    ]
    return McpAuthorizeRequestOut(
        client_name=client.client_name,
        client_kind="metadata_document" if client.kind == "cimd" else "registered",
        client_host=clients.client_host(client),
        redirect_host=host,
        scope_requested="write" if pending.scope == "write" else "read",
        families=families,
    )


@router.post(
    "/authorize/{handle}",
    response_model=McpAuthorizeRedirectOut,
    responses={
        403: {"description": "role_read_only"},
        404: {"description": "Authorization request not found or feature not available"},
        422: {"description": "scope_exceeds_request"},
        **SHARING_RESPONSES,
    },
)
async def decide_mcp_authorization(
    handle: str,
    decision: McpAuthorizeDecision,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> McpAuthorizeRedirectOut:
    """Approve or deny a hosted assistant. Approve answers the client redirect with a single-use
    code; deny answers it with ``error=access_denied``. Either way the request is spent."""
    await admit_mcp_manage(redis, current.user_id)
    response.headers.update(_NO_STORE)
    pending, _ = await oauth.pending_request(session, redis, handle)
    if not decision.approve:
        spent = await oauth.consume_request(redis, handle)
        return McpAuthorizeRedirectOut(redirect_to=oauth.denied_redirect(spent))
    await _target_family(session, current.user_id, decision.family_id)
    if decision.scope == "write" and pending.scope != "write":
        raise HTTPException(
            422,
            {"code": "scope_exceeds_request", "message": "The assistant asked for read only."},
        )
    if decision.scope == "write" and not await user_can_write(
        session, current.user_id, decision.family_id
    ):
        raise _role_read_only()
    await require_settled_device(session, current)
    await require_keys_to_wrap(session, decision.family_id)
    await require_sharing_auth(request, current, session, redis, decision.family_id)
    await _freeze(session, current, decision.family_id)
    scope = decision.scope
    if scope == "write" and not await user_can_write(session, current.user_id, decision.family_id):
        raise _role_read_only()
    await oauth.check_approval(session, pending, user_id=current.user_id)
    # Spent only now: a refusal above (401/403/404/409/428) leaves the request usable until its
    # TTL. The store call is bounded (1 s) while the family and credential locks are held.
    spent = await oauth.consume_request(redis, handle)
    redirect_to = await oauth.approve(
        session,
        redis,
        spent,
        user_id=current.user_id,
        family_id=decision.family_id,
        scope=scope,
        principal=current.principal,
        now=datetime.now(UTC),
    )
    return McpAuthorizeRedirectOut(redirect_to=redirect_to)
