"""HTTP-only session adapter. Authority and commits belong to the session core."""

import math
import re
from datetime import datetime
from ipaddress import ip_address
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Request, Response

from app.config import Settings, get_settings
from app.schemas.sessions import BrowserSessionOut, NativeSessionOut
from app.security.tokens import TokenRealm
from app.services.sessions import (
    BrowserBinding,
    SessionOutcome,
    SessionResult,
    _decode_random,
    _utc,
)

CONTEXT_MAX_AGE = 7_776_000
_SECURITY_HEADERS = (
    "origin",
    "x-session-transport",
    "x-dossiermd-csrf",
    "x-auth-context-epoch",
    "authorization",
    "cookie",
)


def session_error(status: int, code: str, retry_after: int | None = None) -> HTTPException:
    message = (
        "Sign in again to continue."
        if status == 401
        else "Try signing in again."
        if status == 409
        else "Sign-in checks are temporarily unavailable. Try again shortly."
        if status >= 429
        else "The sign-in request could not be accepted."
    )
    return HTTPException(
        status,
        {"code": code, "message": message},
        headers={"Retry-After": str(retry_after)} if retry_after is not None else None,
    )


def _unique_headers(request: Request) -> None:
    for name in _SECURITY_HEADERS:
        if len(request.headers.getlist(name)) > 1:
            raise session_error(400, "ambiguous_credentials")


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host or "").is_loopback
    except ValueError:
        return False


def cookie_names(settings: Settings, realm: TokenRealm) -> tuple[str, str]:
    prefix = "dossier-dev" if settings.browser_cookie_mode == "loopback" else "__Host-dossier"
    if realm == "admin":
        prefix += "-admin"
    return f"{prefix}-refresh", f"{prefix}-context"


def require_browser_origin(request: Request, *, realm: TokenRealm) -> None:
    _unique_headers(request)
    settings = get_settings()
    if (
        request.headers.get("origin") not in getattr(settings, f"browser_{realm}_origins")
        or request.headers.get("x-dossiermd-csrf") != "1"
    ):
        raise session_error(400, "csrf_failed")
    if settings.browser_cookie_mode == "loopback" and (
        settings.environment.lower() != "development" or not _loopback(request.url.hostname)
    ):
        raise session_error(400, "csrf_failed")


def select_session_transport(
    request: Request, *, realm: TokenRealm, issuing: bool, replacement: bool = False
) -> Literal["native", "browser"]:
    _unique_headers(request)
    transport = request.headers.get("x-session-transport", "native")
    if transport not in ("native", "browser"):
        raise session_error(400, "invalid_transport")
    settings = get_settings()
    if transport == "browser":
        require_browser_origin(request, realm=realm)
        if "x-auth-context-epoch" in request.headers:
            context_epoch(request)
        if request.headers.get("authorization") is not None and not replacement:
            raise session_error(400, "ambiguous_credentials")
        if settings.session_mode != "enforce":
            raise session_error(503, "session_not_enabled", 5)
        return "browser"
    if (
        issuing
        and settings.session_mode == "enforce"
        and (
            "origin" in request.headers
            or any(name.startswith("sec-fetch-") for name in request.headers)
        )
    ):
        raise session_error(426, "client_upgrade_required")
    return "native"


def context_epoch(request: Request) -> int:
    _unique_headers(request)
    value = request.headers.get("x-auth-context-epoch", "")
    if re.fullmatch(r"0|[1-9][0-9]{0,18}", value) is None or int(value) > 2**63 - 1:
        raise session_error(400, "invalid_context_epoch")
    return int(value)


def context_secret(request: Request, *, realm: TokenRealm) -> str | None:
    require_browser_origin(request, realm=realm)
    return request.cookies.get(cookie_names(get_settings(), realm)[1])


def require_browser_binding(request: Request, *, realm: TokenRealm) -> BrowserBinding:
    # The cookie carries only a secret. The row's id is resolved before taking account locks.
    # HTTP adapters resolve it via capture_binding; this function also accepts its captured id.
    secret = context_secret(request, realm=realm)
    epoch = context_epoch(request)
    if secret is None or _decode_random(secret) is None:
        raise session_error(409, "auth_context_superseded")
    context_id = getattr(request.state, "browser_context_id", None)
    if not isinstance(context_id, UUID):
        raise session_error(409, "auth_context_superseded")
    return BrowserBinding(context_id, epoch, secret)


def set_context_cookie(
    request: Request, response: Response, *, realm: TokenRealm, secret: str
) -> None:
    require_browser_origin(request, realm=realm)
    settings = get_settings()
    response.set_cookie(
        cookie_names(settings, realm)[1],
        secret,
        max_age=CONTEXT_MAX_AGE,
        secure=settings.browser_cookie_mode == "secure",
        httponly=True,
        samesite="strict",
        path="/",
    )


def clear_refresh_cookie(request: Request, response: Response, *, realm: TokenRealm) -> None:
    require_browser_origin(request, realm=realm)
    settings = get_settings()
    response.delete_cookie(
        cookie_names(settings, realm)[0],
        secure=settings.browser_cookie_mode == "secure",
        httponly=True,
        samesite="strict",
        path="/",
    )


def complete_browser_session(
    request: Request,
    response: Response,
    *,
    realm: TokenRealm,
    outcome: SessionOutcome,
    access_token: str,
    now: datetime,
) -> BrowserSessionOut:
    __tracebackhide__ = True
    require_browser_origin(request, realm=realm)
    if outcome.failure is not None:
        failure = outcome.failure
        raise session_error(failure.status, failure.code, failure.retry_after)
    result = outcome.result
    if result is None:
        raise ValueError("successful session outcome required")
    remaining = math.floor(
        (
            min(_utc(result.idle_expires_at), _utc(result.absolute_expires_at)) - _utc(now)
        ).total_seconds()
    )
    if remaining <= 0:
        raise session_error(401, "refresh_expired")
    settings = get_settings()
    response.set_cookie(
        cookie_names(settings, realm)[0],
        result.refresh_token,
        max_age=remaining,
        secure=settings.browser_cookie_mode == "secure",
        httponly=True,
        samesite="strict",
        path="/",
    )
    return BrowserSessionOut(
        access_token=access_token,
        session_id=result.session_id,
        refresh_generation=result.generation,
        session_expires_at=result.absolute_expires_at,
        idle_expires_at=result.idle_expires_at,
    )


def serialize_session(
    request: Request,
    response: Response,
    *,
    result: SessionResult,
    access_token: str,
    realm: TokenRealm,
    now: datetime,
) -> NativeSessionOut | BrowserSessionOut:
    """Render one committed session for its transport. Native never inspects cookies; the
    browser branch is the existing cookie serializer, so refresh never reaches JSON."""
    __tracebackhide__ = True
    if request.headers.get("x-session-transport", "native") == "browser":
        return complete_browser_session(
            request,
            response,
            realm=realm,
            outcome=SessionOutcome(result, None),
            access_token=access_token,
            now=now,
        )
    deadline = min(_utc(result.idle_expires_at), _utc(result.absolute_expires_at))
    if math.floor((deadline - _utc(now)).total_seconds()) <= 0:
        raise session_error(401, "refresh_expired")
    return NativeSessionOut(
        access_token=access_token,
        refresh_token=result.refresh_token,
        session_id=result.session_id,
        refresh_generation=result.generation,
        session_expires_at=result.absolute_expires_at,
        idle_expires_at=result.idle_expires_at,
    )


def patient_issuer_guard(request: Request) -> None:
    # Every patient issuer has its enforce tail: the transport checks run
    # before the body and any work; enforce itself is only ever installation configuration.
    select_session_transport(request, realm="user", issuing=True)


def patient_replacement_guard(request: Request) -> None:
    select_session_transport(request, realm="user", issuing=True, replacement=True)


def admin_issuer_guard(request: Request) -> None:
    # Operator ceremonies are browser-only (exact Origin, CSRF header, context) and,
    # through that transport, enforce-only; there is no native or password-only issuer.
    if select_session_transport(request, realm="admin", issuing=True) != "browser":
        raise session_error(400, "browser_transport_required")
