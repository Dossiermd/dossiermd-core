"""Retired capability-link formats answer one fixed 410.

Capability transport moved every mailed or copied capability to a URL fragment exchanged for a
header
handle (``app/api/capabilities.py``). The former transports — a token in the URL path or
query, a raw token in a request body, and the browser's compound invitation envelope —
are retired here. Each refusal is a constant: it reads no authority, touches no store,
looks nothing up, redirects nowhere and says nothing about whether the old link was ever
valid, so it cannot disclose account existence or health data.

* :func:`legacy_link_retired` — the one response, used as the whole body of every
  retired route (``app/api/public.py``, ``units.py``, ``auth_email.py``,
  ``inbound_senders.py``, and any an extension registers). The route-policy validator
  recognises exactly that shape.
* :func:`reject_legacy_body_authority` — a dependency for SHARED routes whose modern
  request is handle-based: the presence of a retired body key (never its value) refuses
  before authentication, admission or schema validation.
* :func:`is_retired_open_envelope` — structural recognition of the former compound
  invitation envelope at ``POST /capabilities/open``; never resolved.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel
from starlette._utils import get_route_path
from starlette.responses import JSONResponse

from app.extensions import extension_retired_links

LEGACY_LINK_RETIRED_CODE = "legacy_link_retired"
LEGACY_LINK_RETIRED_MESSAGE = "This link format has expired. Ask for a new link."
LEGACY_RETIRED_DESCRIPTION = "Legacy capability link format retired"
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# The compound envelope's keys exactly as the older browser client built them
# (web/src/lib/capabilityTransport.ts inviteFromFragment).
_ENVELOPE_KEYS = frozenset({"invite_token", "proof_token", "challenge_id", "mode"})
_ENVELOPE_REQUIRED = frozenset({"invite_token", "proof_token", "challenge_id"})
_ENVELOPE_MAX_BYTES = 4096
# The former raw-body authority fields: the invitation offer, the mailed sign-in token and the
# invitation link proof. A handle header replaced each of them.
RETIRED_BODY_KEYS = frozenset({"token", "invite_token", "proof_token"})


class LegacyLinkRetiredDetail(BaseModel):
    code: Literal["legacy_link_retired"]
    message: Literal["This link format has expired. Ask for a new link."]


class LegacyLinkRetiredResponse(BaseModel):
    """A retired link format: ask the sender for a new link. Nothing was looked up."""

    detail: LegacyLinkRetiredDetail


RETIRED_RESPONSES: dict[int | str, dict[str, Any]] = {
    410: {"model": LegacyLinkRetiredResponse, "description": LEGACY_RETIRED_DESCRIPTION}
}


def retired_path(*names: str) -> dict[str, Any]:
    """OpenAPI for a retired route's ignored path placeholders. They are documented but not
    declared as handler parameters, so nothing parses or validates them (and the operation
    documents no 422)."""
    return {
        "parameters": [
            {
                "name": name,
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
                "description": "Ignored: the retired link format is refused whatever it holds.",
            }
            for name in names
        ]
    }


def legacy_link_retired() -> JSONResponse:
    return JSONResponse(
        status_code=410,
        content={
            "detail": {
                "code": "legacy_link_retired",
                "message": "This link format has expired. Ask for a new link.",
            }
        },
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def legacy_link_retired_error() -> HTTPException:
    """The same refusal raised from a dependency on a shared route."""
    return HTTPException(
        410,
        {"code": LEGACY_LINK_RETIRED_CODE, "message": LEGACY_LINK_RETIRED_MESSAGE},
        headers=_HEADERS,
    )


async def reject_legacy_body_authority(request: Request) -> None:
    """Refuse a JSON object carrying a retired authority key at its top level.

    A dependency on the SHARED routes whose modern request is handle-based (no modern body
    there has any of ``RETIRED_BODY_KEYS``). Only key PRESENCE is inspected: a null, empty
    or wrong-typed value is still the old transport, and values are never read into
    authority. Unparseable bodies pass through to the route's own sanitized 422. The public
    body cap has already bounded the read."""
    raw = await request.body()
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        return
    if isinstance(body, dict) and RETIRED_BODY_KEYS & body.keys():
        raise legacy_link_retired_error()


def is_retired_open_envelope(token: object) -> bool:
    """True for the former compound invitation envelope, a strictly keyed JSON object in
    the open request's ``token``. Syntax only: no hash, lookup or binding check."""
    if not isinstance(token, str) or not token.startswith("{"):
        return False
    try:
        if len(token.encode("utf-8")) > _ENVELOPE_MAX_BYTES:
            return False
        envelope = json.loads(token)
    except (UnicodeEncodeError, ValueError):
        return False
    return (
        isinstance(envelope, dict)
        and _ENVELOPE_REQUIRED <= envelope.keys() <= _ENVELOPE_KEYS
        and all(isinstance(value, str) for value in envelope.values())
    )


# --- the routing guard -------------------------------------------------------------------
#
# The retired operations, exactly as registered (canonical path; each also has an explicit
# trailing-slash alias), with those an extension registers (``Extension.retired_links``).
# Pinned against the route-policy terminal rows by tests/test_capability_retirement.py.
_EXTENSION_RETIRED, _EXTENSION_LIVE = extension_retired_links()
RETIRED_OPERATIONS: frozenset[tuple[str, str]] = (
    frozenset(
        {
            ("GET", "/invitations/lookup"),
            ("POST", "/invitations/accept"),
            ("POST", "/auth/email/verify-link"),
            ("POST", "/inbound/confirm-sender"),
            ("GET", "/shared/report/{token}/meta"),
            ("GET", "/shared/report/{token}"),
            ("GET", "/shared/intake/{token}/meta"),
            ("GET", "/shared/intake/{token}"),
            ("POST", "/shared/intake/{token}"),
            ("GET", "/shared/{token}/meta"),
            ("GET", "/shared/{token}"),
        }
    )
    | _EXTENSION_RETIRED
)
# Live routes a retired template also matches once normalised: they keep their own answer.
_LIVE_EXACT = _EXTENSION_LIVE


def _template_pattern(template: str) -> re.Pattern[str]:
    parts = [
        "[^/]+" if segment.startswith("{") else re.escape(segment)
        for segment in template.strip("/").split("/")
    ]
    return re.compile("/" + "/".join(parts), re.IGNORECASE)


_RETIRED_PATTERNS = tuple(
    (method, template, _template_pattern(template)) for method, template in RETIRED_OPERATIONS
)
_CANONICAL = {
    (method, template): re.compile(_template_pattern(template).pattern)
    for method, template in RETIRED_OPERATIONS
}


def normalise_path(path: str) -> str:
    """Collapse repeated slashes, resolve ``.``/``..`` segments and drop trailing slashes.
    ``%2F`` has already been decoded into ``/`` in the ASGI path."""
    segments: list[str] = []
    for segment in path.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    return "/" + "/".join(segments)


def retired_operation(method: str, path: str) -> bool:
    """True when ``path``, in ANY slash/dot/case/trailing-newline spelling and for ANY
    method, names a retired capability operation — except the exact canonical GET
    spelling, which the router hands to its terminal handler (FastAPI registers no HEAD
    route, so HEAD is answered here too). Retired POSTs are always answered here, before
    any body is read. A trailing newline is stripped first: Starlette's ``$`` matches
    before a final ``\n`` (as GeneratedDocsDenialMiddleware also handles)."""
    normal = normalise_path(path.removesuffix("\n"))
    if normal in _LIVE_EXACT:
        return False
    for retired_method, template, pattern in _RETIRED_PATTERNS:
        if not pattern.fullmatch(normal):
            continue
        canonical = path == normal and _CANONICAL[(retired_method, template)].fullmatch(path)
        if canonical and retired_method == "GET" and method == "GET":
            continue
        return True
    return False


class RetiredLinkMiddleware:
    """Answers the fixed 410 for every non-canonical spelling of a retired
    capability operation, before routing. Starlette's ``redirect_slashes`` strips EVERY
    trailing slash and would 307 ``/shared/<token>//`` — old token in ``Location`` — to the
    tombstone; a method or case variant would 405/404 instead of the one refusal. Retired
    POSTs are answered here too, so the public body cap never buffers their body. Reads
    nothing but the method and path; opens no session, store or body."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # The ROUTED path (root_path stripped), exactly what the router matches — behind a proxy
        # prefix the raw path would never match and redirect_slashes would 307 the old token.
        if scope["type"] == "http" and retired_operation(
            scope.get("method", ""), get_route_path(scope)
        ):
            await legacy_link_retired()(scope, receive, send)
            return
        await self.app(scope, receive, send)
