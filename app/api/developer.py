"""Control plane for the public developer API: mint/list/revoke personal access
tokens and view their usage. Session-authenticated (the
normal user login) — distinct from the PAT-authenticated /api/v1 data plane this
manages. A user must be signed into the app to create or revoke a key.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    prepare_reauth,
    reauth_passkey,
    recheck_owner_session,
    recheck_reauth,
)
from app.audit.log import AuditDetails, record_audit
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis, get_redis_degraded, user_can_write
from app.models.api_key import ApiUsageDaily, PersonalAccessToken
from app.models.audit import AuditAction
from app.models.family import Membership
from app.realtime import publish_change
from app.schemas import ApiScopeOut, ApiTokenCreate, ApiTokenOut, ApiUsageOut, ApiUsagePoint
from app.services import auth_links, security_alerts
from app.services.api_key import (
    lock_credential_user,
    mint_token,
    require_keys_to_wrap,
    revoke_all_for_user,
    revoke_token,
    today_live_usage,
)
from app.services.api_scopes import API_SCOPES, expand_scopes
from app.services.device_hold import require_settled_device
from app.services.email_outbox import queue_email
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.retry_errors import AUTH_RESPONSES, SECURITY_HOLD_RESPONSES

router = APIRouter(prefix="/me/api-tokens", tags=["developer"], responses=AUTH_RESPONSES)


@router.get("/scopes", response_model=list[ApiScopeOut])
async def list_api_scopes(
    current: CurrentUser = Depends(get_current_user),
) -> list[ApiScopeOut]:
    """The scope catalog for the mint UI — served from the ONE registry
    (app/services/api_scopes.py) so clients render the picker generically and a new
    resource's scope appears everywhere without client changes."""
    return [ApiScopeOut(key=key, description=desc) for key, desc in API_SCOPES]


def _out(row: PersonalAccessToken, *, raw: str | None = None) -> ApiTokenOut:
    return ApiTokenOut(
        id=row.id,
        name=row.name,
        family_id=row.family_id,
        scopes=list(row.scopes or []),
        read_only=row.read_only,
        last_four=row.last_four,
        token=raw,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        last_used_at=row.last_used_at,
        created_at=row.created_at,
    )


async def _get_own_token(
    session: AsyncSession, current: CurrentUser, token_id: uuid.UUID
) -> PersonalAccessToken:
    row = await session.get(PersonalAccessToken, token_id)
    if row is None or row.user_id != current.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API token not found")
    return row


@router.post(
    "",
    response_model=ApiTokenOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        **SECURITY_HOLD_RESPONSES,
        404: {"description": "Feature not available"},
        422: {"description": "Validation Error"},
    },
)
async def create_api_token(
    req: ApiTokenCreate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> ApiTokenOut:
    """Mint a personal access token for the caller's own account. Defaults to the
    caller's earliest-created family membership when ``family_id`` is omitted — the common
    "one account, one family" case."""
    if req.family_id is not None:
        member_of = (
            await session.execute(
                select(Membership.family_id).where(
                    Membership.user_id == current.user_id, Membership.family_id == req.family_id
                )
            )
        ).scalar_one_or_none()
        if member_of is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
        family_id = req.family_id
    else:
        family_id = (
            await session.execute(
                select(Membership.family_id)
                .where(Membership.user_id == current.user_id)
                .order_by(Membership.created_at.asc(), Membership.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if family_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "you don't belong to any family yet")

    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        "public_api",
        PolicyAction("mint", "token"),
    )
    await require_settled_device(session, current)
    if not req.write_only:
        await require_keys_to_wrap(session, family_id)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "pat_mint",
        req.totp_code,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    # Family-first locking protects membership selection and the immutable session snapshot.
    try:
        await lock_user_inbound_families(
            session, current.user_id, additional_family_ids={family_id}
        )
    except LookupError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "session expired, sign in again"
        ) from None
    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        "public_api",
        PolicyAction("mint", "token"),
    )
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    await recheck_owner_session(session, current, proof)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_reauth(session, user, proof)

    can_write = await user_can_write(session, current.user_id, family_id)
    scopes = expand_scopes(req.scopes)
    row, raw = await mint_token(
        session,
        user_id=current.user_id,
        family_id=family_id,
        name=req.name,
        requested_scopes=scopes,
        read_only=req.read_only,
        expires_in=req.expires_in,
        owner_can_write=can_write,
        principal=current.principal,
        write_only=bool(req.write_only),
    )
    notify_family = await security_alerts.notify_api_token_created(session, user, row.id)
    await queue_email(session, "api_token_created", user_id=user.id, to=user.email)
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    if notify_family is not None:
        await publish_change(redis, notify_family, "notifications")
    return _out(row, raw=raw)


@router.get("", response_model=list[ApiTokenOut])
async def list_api_tokens(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[ApiTokenOut]:
    rows = list(
        (
            await session.execute(
                select(PersonalAccessToken)
                .where(PersonalAccessToken.user_id == current.user_id)
                .order_by(PersonalAccessToken.created_at.desc())
            )
        ).scalars()
    )
    return [_out(r) for r in rows]


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_all_api_tokens(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    count = await revoke_all_for_user(
        session, current.user_id, principal=current.principal, reason="user revoked all API tokens"
    )
    if not count:
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=current.principal.actor_id,
            action=AuditAction.api_token_revoke,
            details=AuditDetails(count=0),
        )
    await session.commit()


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_token(
    token_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    row = await _get_own_token(session, current, token_id)
    if row.revoked_at is None:
        await revoke_token(session, row, principal=current.principal)
        await session.commit()


@router.get("/{token_id}/usage", response_model=ApiUsageOut)
async def get_api_token_usage(
    token_id: uuid.UUID,
    days: int = 30,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ApiUsageOut:
    """30/90-day usage series for the Developer page — durable rollups (the
    nightly cron), plus today's live Redis counters merged in so the chart shows
    today's traffic before tonight's rollup runs."""
    row = await _get_own_token(session, current, token_id)
    days = max(1, min(days, 90))
    since = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=days)
    rollups = list(
        (
            await session.execute(
                select(ApiUsageDaily)
                .where(ApiUsageDaily.key_id == row.id, ApiUsageDaily.day >= since)
                .order_by(ApiUsageDaily.day.asc())
            )
        ).scalars()
    )
    points = [ApiUsagePoint(day=r.day, requests=r.requests, errors=r.errors) for r in rollups]
    today = datetime.datetime.now(tz=datetime.UTC).date()
    if not points or points[-1].day != today:
        live_req, live_err = await today_live_usage(redis, row.id)
        if live_req:
            points.append(ApiUsagePoint(day=today, requests=live_req, errors=live_err))
    return ApiUsageOut(key_id=row.id, points=points)
