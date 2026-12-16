"""Where a request came from, for its audit rows.

A pure ASGI middleware observes the address and a bounded client label once per request and
keeps them in a ContextVar that ``record_audit`` reads. It sits on the main app, so the mounted
``/api/v1`` sub-app runs inside it. Nothing here touches the network or a database. Rows written
outside a request (the worker, the CLI) find the empty default and leave both columns null.

Never store a raw user-agent: ``derive_label`` reduces it to a short fixed vocabulary.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

AUDIT_IP_MAX = 64
AUDIT_CLIENT_MAX = 120
_UNKNOWN_CLIENT = "Unknown device"


@dataclass(frozen=True)
class AuditRequestContext:
    ip: str | None = None
    client: str | None = None


_NO_REQUEST = AuditRequestContext()
_context: ContextVar[AuditRequestContext | None] = ContextVar("audit_request_context", default=None)


def audit_request_context() -> AuditRequestContext:
    return _context.get() or _NO_REQUEST


def set_audit_request_context(context: AuditRequestContext) -> Token[AuditRequestContext | None]:
    return _context.set(context)


def _observe(scope: Scope) -> AuditRequestContext:
    # Lazy: both modules reach record_audit through their own imports.
    from app.services.ratelimit import client_identity
    from app.services.security_alerts import _PLATFORMS, derive_label

    request = Request(scope)
    platform = request.headers.get("x-client", "").strip().lower()
    label = derive_label(
        device_name="",
        platform=platform if platform in _PLATFORMS else None,
        user_agent=request.headers.get("user-agent", ""),
    )
    identity = client_identity(request)
    return AuditRequestContext(
        ip=identity.ip[:AUDIT_IP_MAX] if identity.verified and identity.ip else None,
        client=label[:AUDIT_CLIENT_MAX] if label != _UNKNOWN_CLIENT else None,
    )


class AuditContextMiddleware:
    """Pure ASGI, so the value stays in the task that runs the route."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = set_audit_request_context(_observe(scope))
        try:
            await self.app(scope, receive, send)
        finally:
            _context.reset(token)
