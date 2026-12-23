"""SSRF guard for operator-supplied import URLs.

The admin bulk-import endpoints fetch a URL server-side. Even though they're
site-admin-only, we validate the target is a public http(s) address (and the
callers disable redirect-following) so a URL can't be aimed at internal services,
cloud metadata (169.254.169.254), or loopback. Residual: DNS rebinding between
this check and the fetch — bounded by also disabling redirects at the call site.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import socket
from concurrent.futures import Executor
from urllib.parse import urlparse

from app.security import exec_guard
from app.services.record_explanations.transport import CLOUD_METADATA_V6


def _public_address(raw: str) -> str:
    ip = ipaddress.ip_address(raw)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    ):
        raise ValueError(f"import URL resolves to a non-public address ({ip}) — blocked")
    return str(ip)


async def resolve_public_url(url: str, *, executor: Executor | None = None) -> tuple[str, ...]:
    """Resolve once; callers pin connections to these validated public addresses.

    A blocking ``getaddrinfo`` outlives any ``asyncio.timeout`` around it (a thread cannot be
    cancelled). A caller resolving attacker-chosen names passes its own small ``executor``, so
    a resolver that never answers ties up only that pool, never the loop's default executor."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("public URL must have an http(s) host")
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    exec_guard.declare_host(host)
    loop = asyncio.get_running_loop()
    try:
        if executor is None:
            infos = await loop.getaddrinfo(
                host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
            )
        else:
            infos = await loop.run_in_executor(
                executor,
                functools.partial(
                    socket.getaddrinfo,
                    host,
                    port,
                    type=socket.SOCK_STREAM,
                    proto=socket.IPPROTO_TCP,
                ),
            )
    except OSError:
        exec_guard.withdraw_host(host)
        raise ValueError("cannot resolve public host") from None
    except BaseException:  # a cancelled or idna-failing lookup is not left declared either
        exec_guard.withdraw_host(host)
        raise
    try:
        addresses = tuple(dict.fromkeys(_public_address(str(info[4][0])) for info in infos))
    except ValueError:
        exec_guard.withdraw_host(host)
        raise
    if not addresses:
        raise ValueError("public host has no addresses")
    return addresses


def validate_public_url(url: str) -> tuple[str, ...]:
    """Raise ValueError unless ``url`` is an http(s) URL whose host resolves only to
    public, routable addresses (no private/loopback/link-local/reserved/metadata).

    Returns the checked addresses, so a caller can connect to exactly those."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("only http:// or https:// URLs may be imported")
    host = parsed.hostname
    if not host:
        raise ValueError("import URL has no host")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    exec_guard.declare_host(host)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        exec_guard.withdraw_host(host)
        raise ValueError(f"cannot resolve import host: {host}") from exc
    except BaseException:
        exec_guard.withdraw_host(host)
        raise
    try:
        addresses = tuple(dict.fromkeys(_public_address(str(info[4][0])) for info in infos))
    except ValueError:
        exec_guard.withdraw_host(host)
        raise
    if not addresses:
        exec_guard.withdraw_host(host)
        raise ValueError(f"cannot resolve import host: {host}")
    return addresses


async def resolve_private_service_url(
    url: str, *, allow_loopback: bool = False, allow_http: bool = False
) -> tuple[str, ...]:
    """Separate fixed-service policy; never use this for caller-supplied fetches.

    ``allow_http`` accepts plain HTTP to a private address: a sidecar on an internal Docker
    network on the same machine (ADR-0068). A service on another host needs HTTPS."""
    parsed = urlparse(url)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.scheme not in ("http", "https")
    ):
        raise ValueError("invalid private service origin")
    try:
        try:
            addresses = (str(ipaddress.ip_address(parsed.hostname)),)
        except ValueError:
            infos = await asyncio.get_running_loop().getaddrinfo(
                parsed.hostname,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
                proto=socket.IPPROTO_TCP,
            )
            addresses = tuple(dict.fromkeys(str(info[4][0]) for info in infos))
        if not addresses:
            raise ValueError
        private = (
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
            ipaddress.ip_network("fc00::/7"),
        )
        for raw in addresses:
            ip = ipaddress.ip_address(raw)
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if allow_loopback and ip.is_loopback:
                continue
            if ip in CLOUD_METADATA_V6:
                raise ValueError
            if (parsed.scheme != "https" and not allow_http) or not any(
                ip in network for network in private
            ):
                raise ValueError
    except (OSError, ValueError):
        raise ValueError("invalid private service address") from None
    return addresses
