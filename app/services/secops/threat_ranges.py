"""Threat-feed ranges in memory. A match yields a tag, never the address."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_network
from typing import NamedTuple

from app.services.proxy_peers import _canonical_ip

_TOR = "tor"
_TAG_FEEDS = ("feodo", "drop")


class _Spans(NamedTuple):
    starts: list[int]
    ends: list[int]


# feed -> IP version -> spans. A reload publishes a whole new entry, so readers need no lock.
_FEEDS: dict[str, dict[int, _Spans]] = {}


def _merge(spans: list[tuple[int, int]]) -> _Spans:
    # CIDRs nest, and bisect sees only the nearest start, which would hide an outer range.
    starts: list[int] = []
    ends: list[int] = []
    for start, end in sorted(spans):
        if ends and start <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)
    return _Spans(starts, ends)


def _listed(feed: str, address: IPv4Address | IPv6Address) -> bool:
    ranges = _FEEDS.get(feed)
    if ranges is None:
        return False
    spans = ranges[address.version]
    value = int(address)
    index = bisect_right(spans.starts, value) - 1
    return index >= 0 and value <= spans.ends[index]


def load(feed: str, cidrs: Iterable[str]) -> int:
    spans: dict[int, list[tuple[int, int]]] = {4: [], 6: []}
    accepted = 0
    for cidr in cidrs:
        try:
            network = ip_network(cidr, strict=False)
        except ValueError:
            continue
        # match() unmaps the address, so a mapped entry left in the IPv6 table is unreachable.
        if isinstance(network, IPv6Network) and network.network_address.ipv4_mapped is not None:
            network = ip_network(f"{network.network_address.ipv4_mapped}/{network.prefixlen - 96}")
        spans[network.version].append(
            (int(network.network_address), int(network.broadcast_address))
        )
        accepted += 1
    _FEEDS[feed] = {version: _merge(found) for version, found in spans.items()}
    return accepted


def match(ip: str | None) -> tuple[str | None, bool]:
    address = _canonical_ip(ip) if ip else None
    if address is None:
        return None, False
    # A Tor exit gets no tag even when a threat feed lists it: the user behind it is protected.
    if _listed(_TOR, address):
        return None, True
    return next((feed for feed in _TAG_FEEDS if _listed(feed, address)), None), False


def clear() -> None:
    _FEEDS.clear()
