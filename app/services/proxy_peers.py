"""Explicit internal proxy peers, with bounded DNS refresh and monotonic expiry."""

from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from collections.abc import Awaitable, Callable
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    collapse_addresses,
    ip_address,
    ip_network,
)

logger = logging.getLogger(__name__)

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_SERVICE_NAME = re.compile(rf"(?:{_LABEL}|(?:{_LABEL}\.)+internal)", re.IGNORECASE)
_PROHIBITED = tuple(
    ip_network(value)
    for value in (
        "0.0.0.0/0",
        "::/0",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "fc00::/7",
        "fd7a:115c:a1e0::/48",
        "fe80::/10",
    )
)
_REFRESH_SECONDS = 30.0
_EXPIRE_SECONDS = 60.0
_DNS_TIMEOUT_SECONDS = 3.0


def _canonical_ip(value: str) -> IPv4Address | IPv6Address | None:
    """Parse one address, without ports/scopes/lists; normalize mapped IPv4."""
    if not value or any(char in value for char in ("%", ",", "[", "]")):
        return None
    try:
        address = ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def parse_peer_specs(
    specs: list[str],
) -> tuple[list[IPv4Network | IPv6Network], list[str]]:
    """Validate operator input once for both Settings and the peer resolver."""
    networks: list[IPv4Network | IPv6Network] = []
    names: list[str] = []
    for spec in specs:
        if spec.startswith("service:"):
            name = spec[len("service:") :]
            if len(name) > 253 or not _SERVICE_NAME.fullmatch(name):
                raise ValueError("Proxy services must be DNS labels or names ending in .internal.")
            names.append(name.lower())
            continue
        if not spec or any(char in spec for char in ("%", "*", ",", "[", "]")):
            raise ValueError("Proxy peers must be IPs, canonical CIDRs or internal services.")
        try:
            network = ip_network(spec, strict=True)
        except ValueError:
            raise ValueError(
                "Proxy peers must be IPs, canonical CIDRs or internal services."
            ) from None
        if isinstance(network, IPv6Network) and network.network_address.ipv4_mapped is not None:
            network = ip_network(f"{network.network_address.ipv4_mapped}/{network.prefixlen - 96}")
        networks.append(network)
    collapsed: list[IPv4Network | IPv6Network] = [
        *collapse_addresses(n for n in networks if isinstance(n, IPv4Network)),
        *collapse_addresses(n for n in networks if isinstance(n, IPv6Network)),
    ]
    if any(
        blocked.version == network.version
        and network.prefixlen <= blocked.prefixlen
        and blocked.network_address in network
        for network in collapsed
        for blocked in _PROHIBITED
    ):
        raise ValueError("Proxy peers must not cover a whole private, tailnet or default range.")
    return collapsed, list(dict.fromkeys(names))


async def _resolve_service(name: str) -> set[str]:
    answers = await asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM)
    return {str(answer[4][0]) for answer in answers}


class ProxyPeerSet:
    def __init__(
        self,
        specs: list[str],
        *,
        resolve: Callable[[str], Awaitable[set[str]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._networks, self._names = parse_peer_specs(specs)
        self._resolve = resolve or _resolve_service
        self._clock = clock
        self._resolved: dict[str, tuple[set[IPv4Address | IPv6Address], float]] = {}

    def contains(self, ip: IPv4Address | IPv6Address) -> bool:
        if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if any(ip.version == network.version and ip in network for network in self._networks):
            return True
        now = self._clock()
        return any(
            now - last_success < _EXPIRE_SECONDS and ip in addresses
            for addresses, last_success in self._resolved.values()
        )

    async def _refresh_name(self, name: str) -> None:
        try:
            async with asyncio.timeout(_DNS_TIMEOUT_SECONDS):
                answers = await self._resolve(name)
            addresses: set[IPv4Address | IPv6Address] = set()
            for answer in answers:
                address = _canonical_ip(answer)
                if address is None:
                    raise ValueError("Invalid DNS address")
                addresses.add(address)
        except Exception as exc:  # noqa: BLE001 — retain only until the last success expires
            logger.warning("Proxy peer resolution failed (%s)", type(exc).__name__)
            return
        self._resolved[name] = (addresses, self._clock())

    async def refresh(self) -> None:
        await asyncio.gather(*(self._refresh_name(name) for name in self._names))

    async def run(self) -> None:
        while True:
            await asyncio.sleep(_REFRESH_SECONDS)
            await self.refresh()
