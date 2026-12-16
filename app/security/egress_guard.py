"""Outbound network egress telemetry/logging guard for ``api`` and ``worker``.

IMPORTANT — defence-in-depth logging/telemetry ONLY:
This module runs inside the Python interpreter (PEP 578 audit hook + ``socket.getaddrinfo``
wrapper) and is **NOT** a hard security boundary against an attacker with RCE in the same
process (who can unhook or invoke syscalls directly). Real outbound traffic enforcement MUST
live at the network layer (Docker ``internal: true`` networks, VPC/cloud firewall rules, or
an egress proxy).

*Loopback / RFC1918 / link-local VPC addresses* (Postgres, Redis, KHS, parser runner,
``recovery-hsm``, ``clamd``, MinIO) and the hosts on the one outside-host list
(``app/security/outbound_hosts.py``: billing, the wearable connectors' APIs, configured storage,
mail and AI hosts) are permitted; unexpected
external hosts or raw public IPs are logged (``mode="log"``) or refused with
``PermissionError`` before ``socket.connect`` completes (``mode="enforce"``).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import sys
import threading
import time
from typing import Any, Literal
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

INTERNAL_CONTAINER_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "db",
        "postgres",
        "redis",
        "kms",
        "khs",
        "ai",
        "recovery-hsm",
        "recovery_hsm",
        "api",
        "worker",
        "clamav",
        "parser-broker",
    }
)

_APPROVED_IP_TTL_SECONDS = 300.0
_APPROVED_IPS_MAX = 2048

_installed = False
_mode: Literal["off", "log", "enforce"] = "off"
_allowed_hosts: frozenset[str] = frozenset()
_approved_ips: dict[str, float] = {}
_approved_ips_lock = threading.Lock()
_tls = threading.local()
_orig_getaddrinfo = socket.getaddrinfo


_VPC_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
)


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    clean = host.strip().strip("[]").split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr


def _is_private_or_loopback_ip(host: str) -> bool:
    addr = _parse_ip(host)
    if addr is None:
        return False
    if addr.is_loopback or addr.is_link_local:
        return True
    return any(addr in net for net in _VPC_NETWORKS)


def _extra_hosts_from_env() -> set[str]:
    out: set[str] = set()
    raw_env = os.getenv("DM_EGRESS_EXTRA_HOSTS", "")
    for item in raw_env.split(","):
        cleaned = item.strip().lower().rstrip(".")
        if cleaned:
            out.add(cleaned)
    return out


def _prune_approved_ips_locked(now: float) -> None:
    for ip, exp in list(_approved_ips.items()):
        if exp <= now:
            _approved_ips.pop(ip, None)
    while len(_approved_ips) > _APPROVED_IPS_MAX:
        _approved_ips.pop(next(iter(_approved_ips)), None)


def _record_approved_ip(raw_ip: str) -> None:
    addr = _parse_ip(raw_ip)
    if addr is None:
        return
    canonical = str(addr)
    now = time.monotonic()
    with _approved_ips_lock:
        _approved_ips[canonical] = now + _APPROVED_IP_TTL_SECONDS
        _prune_approved_ips_locked(now)


def _is_approved_ip(canonical_ip: str) -> bool:
    now = time.monotonic()
    with _approved_ips_lock:
        exp = _approved_ips.get(canonical_ip)
        if exp is None:
            return False
        if exp <= now:
            _approved_ips.pop(canonical_ip, None)
            return False
        return True


def configured_allowed_hosts() -> frozenset[str]:
    """The one list of outside hosts (``app/security/outbound_hosts.py``: the fixed services and
    every host this install's settings name, ``DM_EGRESS_ALLOWED_HOSTS`` included), less AWS's
    shared S3 endpoints (``shared_storage_hosts``: a path-style request through one reaches any
    bucket), plus ``DM_EGRESS_EXTRA_HOSTS``. The tripwire in ``exec_guard`` reads the same list."""
    from app.config import get_settings
    from app.security.outbound_hosts import allowed_hosts, shared_storage_hosts

    def key(host: str) -> str:
        return host.strip().lower().rstrip(".")

    settings = get_settings()
    shared = {key(host) for host in shared_storage_hosts(settings)}
    hosts = {key(host) for host in allowed_hosts(settings)} - shared
    return frozenset(hosts) | frozenset(_extra_hosts_from_env())


def is_allowed_egress_host(host: str, *, allowed_hosts: frozenset[str] | None = None) -> bool:
    """True when ``host`` is a local/VPC address, approved container name, or allowlisted host."""
    norm = host.strip().lower().rstrip(".")
    if not norm:
        return False
    extra = _extra_hosts_from_env()
    if norm in INTERNAL_CONTAINER_HOSTS or norm in extra:
        return True
    if _is_private_or_loopback_ip(norm):
        return True
    addr = _parse_ip(norm)
    if addr is not None:
        # Raw public IP literal -> allowed only if resolved from an allowlisted hostname within TTL
        # or explicitly listed in allowed_hosts / DM_EGRESS_EXTRA_HOSTS.
        canonical_ip = str(addr)
        if _is_approved_ip(canonical_ip):
            return True
        active = (
            (allowed_hosts | extra) if allowed_hosts is not None else configured_allowed_hosts()
        )
        return norm.strip("[]") in active or canonical_ip in active
    active = (allowed_hosts | extra) if allowed_hosts is not None else configured_allowed_hosts()
    if norm in active:
        return True
    return any(
        norm.endswith("." + domain.lstrip("*.")) for domain in active if domain.startswith("*.")
    )


def check_egress_url(
    url: str,
    *,
    mode: Literal["off", "log", "enforce"] | None = None,
    allowed_hosts: frozenset[str] | None = None,
) -> None:
    """Validate an outbound URL against the egress allowlist."""
    from app.config import get_settings

    eff_mode = mode if mode is not None else get_settings().egress_allowlist_mode
    if eff_mode == "off":
        return
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if is_allowed_egress_host(host, allowed_hosts=allowed_hosts):
        return
    logger.error("security.unexpected_egress host=%s mode=%s", host[:120], eff_mode)
    if eff_mode == "enforce":
        raise PermissionError(f"outbound egress blocked by allowlist: {host}")


def _record_addrinfo_results(results: Any) -> None:
    if not isinstance(results, list):
        return
    for entry in results:
        if isinstance(entry, tuple) and len(entry) >= 5:
            sockaddr = entry[4]
            if isinstance(sockaddr, tuple) and len(sockaddr) >= 1 and isinstance(sockaddr[0], str):
                _record_approved_ip(sockaddr[0])


def _guarded_getaddrinfo(
    host: str | bytes | None,
    port: str | bytes | int | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> list[tuple[Any, ...]]:
    if _mode != "off" and host is not None and not getattr(_tls, "in_getaddrinfo", False):
        host_str = host.decode("utf-8", errors="replace") if isinstance(host, bytes) else str(host)
        allowed = bool(host_str) and is_allowed_egress_host(host_str, allowed_hosts=_allowed_hosts)
        if host_str and not allowed:
            logger.error(
                "security.unexpected_egress event=socket.getaddrinfo host=%s", host_str[:120]
            )
            if _mode == "enforce":
                raise PermissionError(f"outbound socket.getaddrinfo blocked: {host_str}")
        _tls.in_getaddrinfo = True
        try:
            res = _orig_getaddrinfo(host, port, family, type, proto, flags)
        finally:
            _tls.in_getaddrinfo = False
        if allowed:
            _record_addrinfo_results(res)
        return res
    return _orig_getaddrinfo(host, port, family, type, proto, flags)


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if _mode == "off":
        return
    if event == "socket.getaddrinfo" and len(args) >= 1:
        if getattr(_tls, "in_getaddrinfo", False):
            return
        raw_host = args[0]
        if raw_host is None:
            return
        host = (
            raw_host.decode("utf-8", errors="replace")
            if isinstance(raw_host, bytes)
            else str(raw_host)
        )
        if not host:
            return
        if not is_allowed_egress_host(host, allowed_hosts=_allowed_hosts):
            logger.error("security.unexpected_egress event=socket.getaddrinfo host=%s", host[:120])
            if _mode == "enforce":
                raise PermissionError(f"outbound socket.getaddrinfo blocked: {host}")
            return
        try:
            ipaddress.ip_address(host.strip().strip("[]").split("%", 1)[0])
        except ValueError:
            _tls.in_getaddrinfo = True
            try:
                port = args[1] if len(args) >= 2 else None
                fam = int(args[2]) if len(args) >= 3 and isinstance(args[2], int) else 0
                typ = int(args[3]) if len(args) >= 4 and isinstance(args[3], int) else 0
                proto = int(args[4]) if len(args) >= 5 and isinstance(args[4], int) else 0
                res = socket.getaddrinfo(host, port, fam, typ, proto)
                _record_addrinfo_results(res)
            except Exception:  # noqa: BLE001, S110
                pass
            finally:
                _tls.in_getaddrinfo = False
        return
    if event in ("socket.connect", "socket.sendto") and len(args) >= 2:
        addr = args[1]
        if isinstance(addr, tuple) and len(addr) >= 2 and isinstance(addr[0], (str, bytes)):
            host = (
                addr[0].decode("utf-8", errors="replace") if isinstance(addr[0], bytes) else addr[0]
            )
            if not is_allowed_egress_host(host, allowed_hosts=_allowed_hosts):
                logger.error("security.unexpected_egress event=%s host=%s", event, host[:120])
                if _mode == "enforce":
                    raise PermissionError(f"outbound {event} blocked: {host}")


def install(mode: Literal["off", "log", "enforce"] | None = None) -> None:
    """Configure and (once) attach the PEP 578 outbound egress guard."""
    global _installed, _mode, _allowed_hosts, _orig_getaddrinfo
    from app.config import get_settings

    _mode = mode if mode is not None else get_settings().egress_allowlist_mode
    if _mode == "off":
        return
    _allowed_hosts = configured_allowed_hosts()
    if socket.getaddrinfo is not _guarded_getaddrinfo:
        _orig_getaddrinfo = socket.getaddrinfo
        socket.getaddrinfo = _guarded_getaddrinfo
    if not _installed:
        sys.addaudithook(_audit_hook)
        _installed = True
