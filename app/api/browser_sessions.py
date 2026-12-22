"""Patient and operator HTTP adapters for browser sessions."""

import contextlib
from datetime import datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.deps import get_redis
from app.models import AuthSession, User
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    BrowserContextBegin,
    BrowserContextOut,
    BrowserContextRead,
    BrowserContextRequest,
    BrowserLegacyExchangeRequest,
    BrowserLogoutRequest,
    BrowserRefreshRequest,
    BrowserSessionOut,
)
from app.security.browser_transport import (
    clear_refresh_cookie,
    complete_browser_session,
    context_epoch,
    context_secret,
    cookie_names,
    require_browser_binding,
    select_session_transport,
    session_error,
    set_context_cookie,
)
from app.security.tokens import TokenRealm
from app.services import browser_sessions as contexts
from app.services import sessions as core
from app.services.ratelimit import browser_auth_admission, client_identity

router = APIRouter(tags=["browser-sessions"])


def patient_refresh_guard(request: Request) -> None:
    select_session_transport(request, realm="user", issuing=True)


def admin_refresh_guard(request: Request) -> None:
    select_session_transport(request, realm="admin", issuing=True)


def patient_context_guard(request: Request) -> None:
    if select_session_transport(request, realm="user", issuing=False) != "browser":
        raise session_error(400, "browser_transport_required")


def admin_context_guard(request: Request) -> None:
    if select_session_transport(request, realm="admin", issuing=False) != "browser":
        raise session_error(400, "browser_transport_required")


async def _context(
    req: BrowserContextRead | BrowserContextBegin,
    request: Request,
    response: Response,
    session: AsyncSession,
    redis: Any,
    realm: TokenRealm,
) -> BrowserContextOut:
    if req.action == "begin_signin" and context_epoch(request) != req.expected_epoch:
        raise session_error(409, "auth_context_superseded")
    await browser_auth_admission(request, redis, realm=realm)
    secret = context_secret(request, realm=realm)
    now = contexts._now()
    if req.action == "read":
        result = await contexts.read_context(session, secret=secret, realm=realm, now=now)
    else:
        result = await contexts.begin_signin(
            session,
            secret=secret or "",
            realm=realm,
            expected_epoch=req.expected_epoch,
            operation_id=req.operation_id,
            now=now,
        )
    if result.set_cookie:
        set_context_cookie(request, response, realm=realm, secret=cast(str, result.secret))
    return BrowserContextOut(context_id=result.context_id, epoch=result.epoch)


@router.post(
    "/auth/browser-context",
    response_model=BrowserContextOut,
    response_description="Current non-authorising browser context.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_context_guard)],
)
async def patient_browser_context(
    req: BrowserContextRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> BrowserContextOut:
    return await _context(req, request, response, session, redis, "user")


@router.post(
    "/admin/auth/browser-context",
    response_model=BrowserContextOut,
    response_description="Current non-authorising operator context.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(admin_context_guard)],
)
async def admin_browser_context(
    req: BrowserContextRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> BrowserContextOut:
    return await _context(req, request, response, session, redis, "admin")


async def _binding(
    request: Request, session: AsyncSession, realm: TokenRealm, now: datetime
) -> core.BrowserBinding:
    captured = await contexts.capture_binding(
        session,
        secret=context_secret(request, realm=realm),
        realm=realm,
        epoch=context_epoch(request),
        now=now,
    )
    request.state.browser_context_id = captured.context_id
    return require_browser_binding(request, realm=realm)


async def _write_reuse_notice(session: AsyncSession, chain: AuthSession, now: datetime) -> None:
    from app.services.security_alerts import SessionNoticeUnavailable, notify_refresh_reuse

    if chain.realm == "admin":
        # Operator sink: a durable, idempotent in-console notice, never a patient
        # notification. The caller marks the chain only after this flush succeeds.
        from app.services.admin_sessions import record_operator_notice_locked

        if chain.admin_user_id is None:
            raise SessionNoticeUnavailable
        await record_operator_notice_locked(
            session,
            admin_id=chain.admin_user_id,
            session_id=chain.id,
            kind="refresh_reuse",
            event_key=f"refresh_reuse:{chain.id}",
            now=now,
        )
        return
    await notify_refresh_reuse(session, chain, now)


async def _session_response(
    request: Request,
    response: Response,
    session: AsyncSession,
    realm: TokenRealm,
    outcome: core.SessionOutcome,
    now: datetime,
) -> BrowserSessionOut:
    if outcome.failure:
        raise session_error(
            outcome.failure.status, outcome.failure.code, outcome.failure.retry_after
        )
    row = cast(
        AuthSession,
        await session.get(
            AuthSession, cast(core.SessionResult, outcome.result).session_id, populate_existing=True
        ),
    )
    access = core.access_for_session(row, now=now)
    return complete_browser_session(
        request, response, realm=realm, outcome=outcome, access_token=access, now=now
    )


async def _touch_refresh_device(
    session: AsyncSession, request: Request, outcome: core.SessionOutcome
) -> None:
    """The native refresh's advisory touch, for the sensor only: off, this adds no write."""
    from app.services import security_alerts

    if outcome.failure or not get_settings().secops_enabled:
        return
    try:
        row = await session.get(AuthSession, cast(core.SessionResult, outcome.result).session_id)
        if row is None or row.device_id is None:
            return
        if await session.scalar(select(User.is_demo).where(User.id == row.user_id)):
            return
        await security_alerts.touch_device_on_refresh(
            session,
            row.device_id,
            identity=client_identity(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        await session.commit()
    except Exception:  # noqa: BLE001 - advisory: nothing may cost the committed rotation its cookie
        with contextlib.suppress(Exception):
            await session.rollback()


async def browser_refresh(
    req: Any,
    request: Request,
    response: Response,
    session: AsyncSession,
    redis: Any,
    realm: TokenRealm,
) -> BrowserSessionOut:
    if not isinstance(req, BrowserRefreshRequest):
        raise session_error(400, "ambiguous_credentials")
    await browser_auth_admission(request, redis, realm=realm)
    now = contexts._now()
    binding = await _binding(request, session, realm, now)
    presented = request.cookies.get(cookie_names(get_settings(), realm)[0], "")
    outcome = await core.rotate(
        session,
        presented=presented,
        request_id=req.request_id,
        realm=realm,
        transport="browser",
        browser=binding,
        policy=core.session_policy(get_settings(), realm),
        now=now,
        write_reuse_notice=_write_reuse_notice,
        change_id=req.change_id,
    )
    if realm == "user":
        await _touch_refresh_device(session, request, outcome)
    return await _session_response(request, response, session, realm, outcome, now)


async def browser_logout(
    req: BrowserLogoutRequest | None,
    request: Request,
    response: Response,
    session: AsyncSession,
    redis: Any,
    realm: TokenRealm,
) -> None:
    if not isinstance(req, BrowserLogoutRequest):
        raise session_error(400, "invalid_logout")
    if context_epoch(request) != req.target_epoch:
        raise session_error(409, "auth_context_superseded")
    await browser_auth_admission(request, redis, realm=realm)
    result = await contexts.logout_context(
        session,
        secret=context_secret(request, realm=realm),
        realm=realm,
        context_id=req.context_id,
        target_epoch=req.target_epoch,
        operation_id=req.operation_id,
        now=contexts._now(),
    )
    if result.clear_refresh:
        clear_refresh_cookie(request, response, realm=realm)


@router.post(
    "/admin/auth/logout",
    status_code=204,
    response_description="Operator context logout acknowledged.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(admin_context_guard)],
)
async def admin_browser_logout(
    req: BrowserLogoutRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    await browser_logout(req, request, response, session, redis, "admin")


@router.post(
    "/auth/legacy-exchange",
    response_model=BrowserSessionOut,
    response_description="Migrated browser session; refresh authority is cookie-only.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_context_guard)],
)
async def patient_legacy_exchange(
    req: BrowserLegacyExchangeRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> BrowserSessionOut:
    from app.services.legacy_sessions import exchange_legacy

    await browser_auth_admission(request, redis, realm="user")
    now = contexts._now()
    binding = await _binding(request, session, "user", now)
    outcome = await exchange_legacy(
        session,
        presented=req.legacy_refresh_token,
        request_id=req.request_id,
        realm="user",
        transport="browser",
        browser=binding,
        policy=core.session_policy(get_settings(), "user"),
        now=now,
    )
    return await _session_response(request, response, session, "user", outcome, now)
