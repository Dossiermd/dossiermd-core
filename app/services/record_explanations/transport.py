"""Deployment-only, DNS-pinned JSON transport shared with the isolated AI image.

This module must not import backend packages. httpcore connects to a checked IP while
retaining its original origin, HTTP Host and verified TLS SNI. No proxies or redirects
are supported. Each operation has one connection attempt and a bounded response.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpcore
from httpcore import AsyncNetworkBackend
from httpcore._backends.anyio import AnyIOBackend

MAX_WIRE_BYTES = 262_144
TIMEOUT_SECONDS = 120.0


class DestinationUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("provider_unavailable")


@dataclass(frozen=True)
class Destination:
    url: str
    origin: str
    host: str
    port: int
    addresses: tuple[str, ...]


def origin_of(url: str, *, origin_only: bool = False) -> str:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in url
            or "#" in url
            or any(c.isspace() or ord(c) < 32 for c in url)
            or "\\" in url
            or (origin_only and parsed.path not in {"", "/"})
        ):
            raise DestinationUnavailable()
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise DestinationUnavailable()
        host = f"[{host}]" if ":" in host else host
        return f"{parsed.scheme}://{host}:{port}"
    except (ValueError, UnicodeError) as exc:
        raise DestinationUnavailable() from exc


_DEPLOYMENT_V4 = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
)
#: The AWS EC2 instance metadata service's IPv6 address (``fd00:ec2::254``) sits inside the
#: unique-local range, so it is carved out before ``fc00::/7`` counts as "internal".
CLOUD_METADATA_V6 = ipaddress.ip_network("fd00:ec2::/32")


def address_kind(value: str) -> tuple[str, str] | None:
    """Classify one resolved answer for an AI provider connection, IPv4-mapped IPv6 unwrapped.

    Returns ``(address, "internal")`` for an address inside the deployment (RFC 1918, loopback,
    IPv6 unique-local or ``::1``), ``(address, "public")`` for a globally routable one, and
    ``None`` for everything else: link-local and ``CLOUD_METADATA_V6`` (cloud metadata),
    reserved, multicast, shared, documentation and unspecified ranges. ``None`` is never
    connected to."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        internal = any(ip in network for network in _DEPLOYMENT_V4)
    elif ip in CLOUD_METADATA_V6:
        return None
    else:
        internal = ip in ipaddress.ip_network("fc00::/7") or ip == ipaddress.ip_address("::1")
    if internal:
        return str(ip), "internal"
    if (
        ip.is_global
        and not ip.is_link_local
        and not ip.is_reserved
        and not ip.is_multicast
        and not ip.is_unspecified
        and not (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    ):
        return str(ip), "public"
    return None


def _allowed_address(value: str) -> str:
    kind = address_kind(value)
    if kind is None or kind[1] != "internal":
        raise DestinationUnavailable()
    return kind[0]


async def resolve_destination(url: str, allowed_origins: str) -> Destination:
    """Resolve *all* answers under an explicit ownership assertion; fail closed."""
    try:
        origin = origin_of(url)
        allowlist = {
            origin_of(v.strip(), origin_only=True) for v in allowed_origins.split(",") if v.strip()
        }
        if origin not in allowlist:
            raise DestinationUnavailable()
        parsed = urlsplit(origin)
        if parsed.hostname is None or parsed.port is None:
            raise DestinationUnavailable()
        answers = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, parsed.port, type=socket.SOCK_STREAM
        )
        addresses = tuple(dict.fromkeys(_allowed_address(answer[4][0]) for answer in answers))
        if not addresses:
            raise DestinationUnavailable()
        return Destination(url.rstrip("/"), origin, parsed.hostname, parsed.port, addresses)
    except (OSError, ValueError) as exc:
        raise DestinationUnavailable() from exc


class _PinnedBackend(AsyncNetworkBackend):
    def __init__(self, destination: Destination) -> None:
        self.destination = destination
        self.backend = AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if host != self.destination.host or port != self.destination.port:
            raise DestinationUnavailable()
        # One connection only: no hidden retries, including fallback across DNS answers.
        return await self.backend.connect_tcp(
            self.destination.addresses[0],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


async def post_json(
    destination: Destination,
    path: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    timeout: float = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """POST once to a frozen destination; callers include DNS in their outer deadline."""
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) > MAX_WIRE_BYTES or not path.startswith("/") or "?" in path or "#" in path:
            raise DestinationUnavailable()
        request_headers: dict[str | bytes, str | bytes] = {"Content-Type": "application/json"}
        for key, value in headers.items():
            request_headers[key] = value
        async with asyncio.timeout(timeout):
            async with httpcore.AsyncConnectionPool(
                ssl_context=ssl.create_default_context(),
                retries=0,
                network_backend=_PinnedBackend(destination),
                max_connections=1,
            ) as pool:
                async with pool.stream(
                    "POST",
                    destination.url + path,
                    headers=request_headers,
                    content=body,
                    extensions={
                        "timeout": {"connect": 5.0, "read": timeout, "write": 10.0, "pool": 5.0}
                    },
                ) as response:
                    if response.status != 200:
                        raise DestinationUnavailable()
                    data = bytearray()
                    async for chunk in response.aiter_stream():
                        if len(data) + len(chunk) > MAX_WIRE_BYTES:
                            raise DestinationUnavailable()
                        data.extend(chunk)
        result = json.loads(data)
        if not isinstance(result, dict):
            raise DestinationUnavailable()
        return result
    except (
        httpcore.NetworkError,
        httpcore.ProtocolError,
        httpcore.TimeoutException,
        OSError,
        ValueError,
        TimeoutError,
    ) as exc:
        raise DestinationUnavailable() from exc
