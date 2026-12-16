"""Client version + capability signal and the minimum-version floor (ADR-0062).

Every request from web, Android and iOS carries three small headers: ``X-Client`` (the client
kind), ``X-Client-Version`` and ``X-Client-Capabilities``. They are the same for every user of
one build and carry no user, device or account data. Parsing is lenient: an absent or
unreadable value is "unknown" and is never a failure by itself, so API keys, the Home
Assistant plugin, MCP clients and curl keep working.

The floor refuses a client that STATES a known kind and a readable version below the
operator's minimum with one generic answer, 426 ``client_upgrade_required``. It is a
compatibility tool, not a security control: a client that hides its version is not refused.

Twins (same rules, pinned by ``tests/fixtures/client_signal_v1.json``):
``web/src/lib/clientSignal.ts`` ↔ Android ``data/ClientSignal.kt`` ↔ iOS
``Data/ClientSignal.swift``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from starlette._utils import get_route_path
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.config import get_settings

CLIENT_KIND_HEADER = "X-Client"
CLIENT_VERSION_HEADER = "X-Client-Version"
CLIENT_CAPABILITIES_HEADER = "X-Client-Capabilities"

CLIENT_KINDS = ("web", "android", "ios")
UPGRADE_STATUS = 426
UPGRADE_CODE = "client_upgrade_required"
UPGRADE_MESSAGE = "This version of DossierMD is no longer supported. Update to continue."
POLICY_PATH = "/client-policy"

VERSION_MAX_CHARS = 32
VERSION_MAX_PARTS = 4
VERSION_PART_MAX_DIGITS = 6
CAPABILITY_MAX_CHARS = 32
CAPABILITIES_MAX_COUNT = 32
CAPABILITIES_HEADER_MAX_CHARS = 512

Version = tuple[int, int, int, int]

_PART = re.compile(rf"[0-9]{{1,{VERSION_PART_MAX_DIGITS}}}", re.ASCII)
_CAPABILITY = re.compile(rf"[a-z0-9_]{{1,{CAPABILITY_MAX_CHARS}}}", re.ASCII)

# A floored client is still answered here: the policy it reads at start, and the probes.
_FLOOR_EXEMPT_PATHS = frozenset({POLICY_PATH, "/health", "/healthz", "/health/ready", "/readyz"})


def parse_client_version(raw: object) -> Version | None:
    """``"v1.4.2-rc1"`` → ``(1, 4, 2, 0)``; ``None`` when it cannot be read.

    Trim ASCII space/tab, refuse more than 32 characters, drop ONE leading ``v``/``V``, cut at
    the first ``-`` or ``+``, then 1 to 4 dot-separated parts of 1 to 6 ASCII digits. Missing
    parts are zero."""
    if not isinstance(raw, str):
        return None
    text = raw.strip(" \t")
    if not text or len(text) > VERSION_MAX_CHARS:
        return None
    if text[0] in "vV":
        text = text[1:]
    for mark in "-+":
        cut = text.find(mark)
        if cut != -1:
            text = text[:cut]
    parts = text.split(".")
    if len(parts) > VERSION_MAX_PARTS or not all(_PART.fullmatch(p) for p in parts):
        return None
    numbers = [int(p) for p in parts] + [0] * (VERSION_MAX_PARTS - len(parts))
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def compare_client_versions(a: Version, b: Version) -> int:
    return (a > b) - (a < b)


def parse_client_capabilities(raw: object) -> tuple[str, ...]:
    """Comma-separated lowercase tokens, in order, deduplicated; anything else is dropped."""
    if not isinstance(raw, str) or len(raw) > CAPABILITIES_HEADER_MAX_CHARS:
        return ()
    seen: list[str] = []
    for token in raw.split(","):
        token = token.strip(" \t")
        if _CAPABILITY.fullmatch(token) and token not in seen:
            seen.append(token)
            if len(seen) == CAPABILITIES_MAX_COUNT:
                break
    return tuple(seen)


@dataclass(frozen=True, slots=True)
class ClientSignal:
    """What the client said about itself. ``kind`` is ``None`` unless it is a known kind."""

    kind: str | None = None
    version: Version | None = None
    capabilities: frozenset[str] = frozenset()

    def has(self, capability: str) -> bool:
        return capability in self.capabilities


UNKNOWN_CLIENT = ClientSignal()


def parse_client_signal(headers: Any) -> ClientSignal:
    kind = (headers.get(CLIENT_KIND_HEADER) or "").strip(" \t").lower()
    return ClientSignal(
        kind=kind if kind in CLIENT_KINDS else None,
        version=parse_client_version(headers.get(CLIENT_VERSION_HEADER)),
        capabilities=frozenset(parse_client_capabilities(headers.get(CLIENT_CAPABILITIES_HEADER))),
    )


def get_client_signal(request: Request) -> ClientSignal:
    """FastAPI dependency: the request's parsed client signal (unknown when none was sent)."""
    signal = getattr(request.state, "client_signal", None)
    return signal if isinstance(signal, ClientSignal) else parse_client_signal(request.headers)


def minimum_versions() -> dict[str, str | None]:
    """The operator's floor per client kind, as configured (``None`` = no floor)."""
    settings = get_settings()
    return {
        "web": settings.min_client_version_web.strip() or None,
        "android": settings.min_client_version_android.strip() or None,
        "ios": settings.min_client_version_ios.strip() or None,
    }


def below_floor(signal: ClientSignal, floors: dict[str, str | None]) -> str | None:
    """The floor this client is under, else ``None``. Unknown kind, unreadable version, or no
    (readable) floor for the kind never refuses."""
    if signal.kind is None or signal.version is None:
        return None
    floor_text = floors.get(signal.kind)
    floor = parse_client_version(floor_text)
    if floor_text is None or floor is None or signal.version >= floor:
        return None
    return floor_text


def upgrade_required_response(minimum_version: str) -> JSONResponse:
    return JSONResponse(
        status_code=UPGRADE_STATUS,
        content={
            "detail": {
                "code": UPGRADE_CODE,
                "message": UPGRADE_MESSAGE,
                "minimum_version": minimum_version,
            }
        },
        headers={"Cache-Control": "no-store"},
    )


class ClientSignalMiddleware:
    """Parses the client signal onto ``request.state.client_signal`` and applies the floor.

    Reads three request headers and the settings; opens no session, store or body, and logs
    nothing."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        signal = parse_client_signal(request.headers)
        request.state.client_signal = signal
        if scope.get("method") != "OPTIONS" and get_route_path(scope) not in _FLOOR_EXEMPT_PATHS:
            floor = below_floor(signal, minimum_versions())
            if floor is not None:
                await upgrade_required_response(floor)(scope, receive, send)
                return
        await self.app(scope, receive, send)
