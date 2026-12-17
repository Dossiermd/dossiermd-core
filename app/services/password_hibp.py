"""Fixed-origin, optional Pwned Passwords range lookup; no candidate logging/cache."""

from __future__ import annotations

import asyncio
import hashlib
import re
import ssl

import httpcore
from httpcore._backends.anyio import AnyIOBackend

from app.config import get_settings
from app.services.net_guard import resolve_public_url
from app.services.pinned_http import PinnedBackend

_HOST = "api.pwnedpasswords.com"
_ORIGIN = f"https://{_HOST}"
_MAX_BYTES = 1024 * 1024


async def _request_range(prefix: str) -> bytes:
    if re.fullmatch(r"[0-9A-F]{5}", prefix) is None:
        raise ValueError("invalid password range prefix")
    # This single deadline includes resolution, connection, TLS and the entire body.
    async with asyncio.timeout(2.0):
        addresses = await resolve_public_url(_ORIGIN)
        async with httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            retries=0,
            max_connections=1,
            network_backend=PinnedBackend(
                addresses[0],
                host=_HOST,
                backend=AnyIOBackend(),
                refusal="unexpected password lookup destination",
            ),
        ) as pool:
            async with pool.stream(
                "GET",
                f"{_ORIGIN}/range/{prefix}",
                headers={
                    "Host": _HOST,
                    "Add-Padding": "true",
                    "Accept-Encoding": "identity",
                },
            ) as response:
                if response.status != 200:
                    raise ValueError("password lookup unavailable")
                for key, value in response.headers:
                    if key.lower() == b"content-encoding" and value.lower() != b"identity":
                        raise ValueError("encoded password lookup response")
                    if key.lower() == b"content-length" and int(value) > _MAX_BYTES:
                        raise ValueError("oversize password lookup response")
                body = bytearray()
                async for chunk in response.aiter_stream():
                    if len(body) + len(chunk) > _MAX_BYTES:
                        raise ValueError("oversize password lookup response")
                    body.extend(chunk)
                return bytes(body)


async def lookup_pwned_password(candidate: str) -> bool | None:
    if get_settings().deployment_kind == "hosted":
        return None
    # Semgrep: the breached-password range API is keyed by SHA-1; not used for security.
    # nosemgrep: insecure-hash-algorithm-sha1
    digest = hashlib.sha1(candidate.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    try:
        body = await _request_range(digest[:5])
        rows = body.decode("ascii").removesuffix("\n").split("\n")
        if not rows:
            return None
        hit = False
        for row in rows:
            row = row.removesuffix("\r")
            if re.fullmatch(r"[0-9A-F]{35}:[0-9]+", row) is None:
                return None
            suffix, count = row.split(":")
            if suffix == digest[5:] and int(count) > 0:
                hit = True
        return hit
    except (
        OSError,
        TimeoutError,
        ValueError,
        httpcore.NetworkError,
        httpcore.ProtocolError,
        httpcore.TimeoutException,
    ):
        return None
