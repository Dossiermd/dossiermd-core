"""HTTP shape of the restore/replay fence.

The guarded session hook raises typed errors; this module is their one wire mapping:

- authenticated replay refusal: JSON 503 ``restore_replay_pending``, ``Retry-After: 5``;
- bounded capacity/try-lock refusal: JSON 503 ``restore_gate_busy``, ``Retry-After: 1``;
- public capability paths: the generic link 404, never replay state or a family id
  (the anonymous ``POST /capabilities/open`` answers its own uniform ``capability_unavailable``;
  the retired ``/shared/*`` token URLs keep the link 404). Every other ``/capabilities/*`` route
  acts with an already opened handle — often in a signed-in session — and gets the ordinary
  retryable 503, so a browser keeps its handle and the person's input instead of reading a
  final "this link is unavailable".

Both authenticated refusals are 503 on purpose: every client already
treats a 5xx as "unreachable", which keeps the session, the offline vault and the offline
queue. All are ``no-store``; none is a 401/403, so no client ends a session over recovery.
Only the fence's own errors map here — an ordinary pool timeout elsewhere keeps its
existing behaviour. Registered as exception handlers on the patient app and the /api/v1
sub-app, and as a pure ASGI wrapper for refusals raised by middleware before routing.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.erasure.restore import (
    RESTORE_GATE_BUSY_MESSAGE,
    RESTORE_REPLAY_MESSAGE,
    RestoreGateBusyError,
    RestoreReplayPendingError,
)
from app.services.share_link import LINK_UNAVAILABLE

RESTORE_REFUSALS: tuple[type[BaseException], ...] = (
    RestoreReplayPendingError,
    RestoreGateBusyError,
)


def _public_capability(path: str) -> bool:
    return path.startswith("/shared/") and not path.startswith("/shared/contact")


def restore_refusal_response(path: str, exc: BaseException) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if path.rstrip("/") == "/capabilities/open":
        return JSONResponse(
            {"detail": {"code": "capability_unavailable"}}, status_code=404, headers=headers
        )
    if _public_capability(path):
        return JSONResponse({"detail": LINK_UNAVAILABLE}, status_code=404, headers=headers)
    if isinstance(exc, RestoreReplayPendingError):
        code, message, retry = exc.code, RESTORE_REPLAY_MESSAGE, exc.retry_after_seconds
    else:
        code, message = RestoreGateBusyError.code, RESTORE_GATE_BUSY_MESSAGE
        retry = RestoreGateBusyError.retry_after_seconds
    headers["Retry-After"] = str(retry)
    body: dict[str, Any] = (
        {"error": {"code": code, "message": message}}
        if path.startswith("/api/v1/")
        else {"detail": {"code": code, "message": message}}
    )
    return JSONResponse(body, status_code=503, headers=headers)


async def restore_refusal_handler(request: Request, exc: Exception) -> JSONResponse:
    return restore_refusal_response(request.url.path, exc)


class RestoreGateMiddleware:
    """Maps a refusal raised before the response started (e.g. by a middleware's own
    session). Opens no database session itself; after headers it re-raises. It sits
    outside SecurityHeadersMiddleware, so it stamps the same baseline headers itself."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except RESTORE_REFUSALS as exc:
            if started:
                raise
            from app.main import _stamp_security_headers

            path = scope.get("path", "")
            response = restore_refusal_response(path, exc)
            _stamp_security_headers(response.headers, path, status_code=response.status_code)
            await response(scope, receive, send)
