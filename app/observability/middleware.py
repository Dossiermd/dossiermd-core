"""HTTP request metrics middleware.

Records, for every request: a total count, a per-status-class count, a 5xx count, an
overall latency histogram, and a per-route (template, not raw path — so IDs don't explode
cardinality) latency histogram + count. Feeds the process `METRICS` registry. Best-effort
and exception-safe: it records a 500 + latency even when the handler raises, then re-raises.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from contextvars import Token
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.routing import BaseRoute, Match, Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability.metrics import METRICS
from app.observability.recent_errors import Failure, describe, note_error

# Only these method labels are recorded; anything else collapses to "OTHER" so an attacker
# can't grow the counter dict unboundedly by sending arbitrary HTTP method tokens (the
# middleware runs before any per-route auth/rate-limit).
_KNOWN_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_UNMATCHED = "<unmatched>"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _query_shape(scope: Scope) -> dict[str, bool | str]:
    pairs = parse_qsl(
        scope.get("query_string", b"").decode("utf-8", errors="replace"), keep_blank_values=True
    )
    names = {name for name, _ in pairs}
    points = [value for name, value in pairs if name == "max_points"]
    return {
        "has_member_id": "member_id" in names,
        "has_start": "start" in names,
        "has_end": "end" in names,
        "max_points": "absent" if not points else "1000" if points == ["1000"] else "other",
    }


def _content_type(headers: list[tuple[bytes, bytes]]) -> str:
    value = next((v for k, v in headers if k.lower() == b"content-type"), None)
    if value is None:
        return "missing"
    media = value.split(b";", 1)[0].strip().lower()
    if media == b"application/json" or media.endswith(b"+json"):
        return "json"
    return "html" if media == b"text/html" else "other"


def _status_class(code: int) -> str:
    return f"{code // 100}xx"


def _route_template(request: Request) -> str:
    """The matched route's path template (e.g. /families/{family_id}/notifications) so
    per-route metrics stay low-cardinality; falls back to '<unmatched>' for 404s."""
    route = request.scope.get("route")
    if not isinstance(route, Route):
        return _UNMATCHED
    prefix = request.scope.get("access_mount_template", "")
    return (prefix if isinstance(prefix, str) else "") + route.path


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = time.perf_counter()
        method = request.method
        try:
            response: Response = await call_next(request)
            status_code = response.status_code
        except Exception:
            # The handler raised — FastAPI's error handling will turn this into a 500.
            # Record it so a spike of unhandled errors is visible, then re-raise.
            elapsed_ms = (time.perf_counter() - start) * 1000
            _record(method, 500, _route_template(request), elapsed_ms)
            raise
        elapsed_ms = (time.perf_counter() - start) * 1000
        _record(method, status_code, _route_template(request), elapsed_ms)
        return response


def _record(method: str, status_code: int, route: str, elapsed_ms: float) -> None:
    cls = _status_class(status_code)
    label = method if method in _KNOWN_METHODS else "OTHER"
    METRICS.incr("http_requests_total")
    METRICS.incr(f"http_requests|{cls}")
    METRICS.incr(f"http_method|{label}")
    if status_code >= 500:
        METRICS.incr("http_5xx_total")
    METRICS.observe("http_request_ms", elapsed_ms)
    METRICS.observe(f"route_ms|{route}", elapsed_ms)
    METRICS.incr(f"route_total|{route}")


def _note_secops_fault(exc: Exception) -> None:
    """The secops wrappers end here: a sensor must never fail the request it watches."""
    import logging

    from app.observability.private_logging import exception_class

    logging.getLogger("dossiermd.errors").error(
        "secops sensor failed error=%s", exception_class(exc)
    )
    try:
        from app.services.secops.collector import note_fault

        note_fault()
    except Exception:  # noqa: BLE001, S110 - the fault may be this very import, and the log has it
        pass


def _secops_bind(scope: Scope) -> Token[Scope | None] | None:
    from app.config import get_settings

    if not get_settings().secops_enabled:
        return None
    try:
        from app.services.ratelimit import client_identity
        from app.services.secops.collector import bind_scope

        # Before any mount replaces scope["app"]: the proxy peers live on the root app's state, and
        # the observation is cached on the scope for every later reader.
        client_identity(Request(scope))
        return bind_scope(scope)
    except Exception as exc:  # noqa: BLE001
        _note_secops_fault(exc)
        return None


def _secops_observe(scope: Scope, method: str, template: str, status: int) -> None:
    try:
        from app.services.secops import RouteClass, SignalKind, emit
        from app.services.secops.route_class import classify_probe, classify_route

        route_class = classify_route(method, template)
        if status == 429:
            emit(SignalKind.RATE_LIMIT_TRIPPED, route_class=route_class)
        if template == _UNMATCHED:
            probe = classify_probe(scope["path"])
            if probe is not None:
                emit(SignalKind.PROBE_UNMATCHED, attrs={"probe_class": probe})
        elif status == 404 and route_class is RouteClass.public_link:
            emit(SignalKind.LINK_PROBE)
    except Exception as exc:  # noqa: BLE001
        _note_secops_fault(exc)


def _is_disconnect(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return all(_is_disconnect(inner) for inner in exc.exceptions)
    return isinstance(exc, ClientDisconnect)


class AccessLogMiddleware:
    """URL-free outer ASGI boundary, including error responses and streamed bodies."""

    def __init__(self, app: ASGIApp, *, routes: Sequence[BaseRoute] = ()) -> None:
        self.app = app
        self.mount_routes = routes

    @staticmethod
    def _mount_template(scope: Scope, routes: Sequence[BaseRoute]) -> str:
        for route in routes:
            if isinstance(route, Mount):
                match, child = route.matches(scope)
                if match == Match.FULL:
                    return route.path + AccessLogMiddleware._mount_template(
                        {**scope, **child}, route.routes
                    )
        return ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        import json
        import logging
        from uuid import uuid4

        scope["access_mount_template"] = self._mount_template(scope, self.mount_routes)
        started = time.perf_counter()
        started_at = _utc_now()
        status = 500
        content_type = "missing"
        response_started = False
        request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        scope["state"]["started_at"] = started_at
        root_app = scope.get("app")  # a mount replaces it
        failure: Failure | None = None
        hung_up = False
        secops_token = _secops_bind(scope)

        async def capture(message: Message) -> None:
            nonlocal status, response_started, content_type
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"
                ]
                content_type = _content_type(headers)
                message = {
                    **message,
                    "headers": [*headers, (b"x-request-id", request_id.encode("ascii"))],
                }
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except Exception as exc:  # noqa: BLE001 — error middleware already answered
            # Starlette rethrows after its generic response. Do not hand an exception
            # containing a URL/body to Uvicorn's traceback logger.
            from app.observability.private_logging import exception_class, exception_frames

            failure = describe(exc)
            hung_up = _is_disconnect(exc)
            logging.getLogger("dossiermd.errors").error(
                "request failed request_id=%s error=%s frames=%s",
                request_id,
                exception_class(exc),
                exception_frames(exc),
            )
            if not response_started:
                await capture(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"cache-control", b"no-store"),
                        ],
                    }
                )
                await capture(
                    {"type": "http.response.body", "body": b'{"detail":"Internal Server Error"}'}
                )
        finally:
            method = scope.get("method", "")
            template = _route_template(Request(scope))
            logging.getLogger("dossiermd.access").info(
                json.dumps(
                    {
                        "method": method if method in _KNOWN_METHODS else "OTHER",
                        "route_template": template,
                        "status": status,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                        "request_id": request_id,
                        "started_at_utc": started_at.isoformat(timespec="milliseconds").replace(
                            "+00:00", "Z"
                        ),
                        "finished_at_utc": _utc_now()
                        .isoformat(timespec="milliseconds")
                        .replace("+00:00", "Z"),
                        "content_type": content_type,
                        "query_shape": _query_shape(scope),
                    }
                )
            )
            if secops_token is not None:
                from app.services.secops.collector import unbind_scope

                _secops_observe(scope, method, template, status)
                unbind_scope(secops_token)
        # A person who hung up and a network the operator blocked are not the server's errors.
        if response_started and status >= 500 and not hung_up and not scope["state"].get("blocked"):
            state = getattr(root_app, "state", None)
            await note_error(
                getattr(state, "redis", None),
                method=method if method in _KNOWN_METHODS else "OTHER",
                route=template,
                status=status,
                request_id=request_id,
                endpoint=scope.get("endpoint"),
                failure=failure or scope["state"].get("failure"),
            )
