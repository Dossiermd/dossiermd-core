"""Threat feeds: pull-only, off by default, and the last good payload survives a bad fetch."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_network

from app import db
from app.config import get_settings
from app.services.bounded_http import read_bounded_body
from app.services.net_guard import _public_address, validate_public_url
from app.services.pinned_http import pinned_client
from app.services.secops import state, threat_ranges
from app.services.secops.constants import FEED_MAX_BYTES, FEED_MAX_ENTRIES, FEED_TIMEOUT_S

logger = logging.getLogger(__name__)

# threat_ranges.load has no breadth check, so this parser is the only limit on who gets tagged.
# The real DROP list is IPv4 only, its widest entry a /12, and it covers 0.35% of IPv4.
_WIDEST_PREFIX = {4: 10, 6: 32}
# Per-entry limits cannot stop many small entries adding up. IPv6 needs no share of its own:
# FEED_MAX_ENTRIES /32s are smaller than a single /16.
_MAX_IPV4_SHARE = 0.05
_NON_PUBLIC = tuple(
    ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/3",
        "::/8",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)


@dataclass(frozen=True)
class FeedSpec:
    url: str
    parser: Callable[[str], list[str]]
    licence: str
    empty_trailer: str | None = None


def _canonical(token: str, *, hosts_only: bool) -> IPv4Network | IPv6Network | None:
    if "%" in token or (hosts_only and "/" in token):
        return None
    try:
        network = ip_network(token)
        if isinstance(network, IPv6Network) and network.network_address.ipv4_mapped is not None:
            # ::ffff:0:0/96 is all of IPv4, so its breadth only shows once unmapped.
            mapped = network.network_address.ipv4_mapped
            network = ip_network(f"{mapped}/{network.prefixlen - 96}")
        if network.prefixlen < _WIDEST_PREFIX[network.version]:
            return None
        # The endpoints miss a wide public entry that holds a small private range.
        if network.num_addresses > 1 and any(network.overlaps(b) for b in _NON_PUBLIC):
            return None
        _public_address(str(network.network_address))
        _public_address(str(network.broadcast_address))
    except ValueError:
        return None
    return network


def _parse(text: str, *, comment: str, hosts_only: bool) -> list[str]:
    entries: dict[str, IPv4Network | IPv6Network] = {}
    for line in text.splitlines():
        token = line.partition(comment)[0].strip()
        network = _canonical(token, hosts_only=hosts_only) if token else None
        if network is not None:
            entries[str(network)] = network
    if len(entries) > FEED_MAX_ENTRIES:
        raise ValueError("feed exceeds the entry cap")
    covered = sum(n.num_addresses for n in entries.values() if n.version == 4)
    if covered > _MAX_IPV4_SHARE * 2**32:
        raise ValueError("feed covers too much of IPv4")
    return list(entries)


def parse_feodo(text: str) -> list[str]:
    return _parse(text, comment="#", hosts_only=True)


def parse_drop(text: str) -> list[str]:
    return _parse(text, comment=";", hosts_only=False)


def parse_tor(text: str) -> list[str]:
    return _parse(text, comment="#", hosts_only=True)


FEEDS: Mapping[str, FeedSpec] = {
    "feodo": FeedSpec(
        "https://feodotracker.abuse.ch/downloads/ipblocklist.txt",
        parse_feodo,
        "CC0: free for any use, commercial included (https://abuse.ch/terms-of-use/)",
        empty_trailer="# END 0 entries",
    ),
    "drop": FeedSpec(
        "https://www.spamhaus.org/drop/drop.txt",
        parse_drop,
        "Spamhaus DROP terms: free, no licence to the data, no use of the Spamhaus name"
        " in commercial material (https://www.spamhaus.org/drop/terms/)",
    ),
    "tor": FeedSpec(
        "https://check.torproject.org/torbulkexitlist",
        parse_tor,
        "Tor Project public exit list; Tor Metrics publishes the exit lists under CC0"
        " (https://metrics.torproject.org/)",
    ),
}


async def _fetch(url: str) -> bytes:
    # httpx's timeout is per read, so a body dripped one byte at a time would never trip it.
    async with asyncio.timeout(FEED_TIMEOUT_S):
        addresses = await asyncio.to_thread(validate_public_url, url)
        async with (
            pinned_client(
                url,
                addresses,
                timeout=FEED_TIMEOUT_S,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code != 200:
                raise ValueError("feed answered with a status other than 200")
            return await read_bounded_body(response, limit=FEED_MAX_BYTES)


def _is_verified_empty(text: str, trailer: str | None) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines) and lines[-1] == trailer and all(line.startswith("#") for line in lines)


async def _refresh(name: str, spec: FeedSpec, now: datetime.datetime) -> int:
    body = await _fetch(spec.url)
    text = body.decode("utf-8", "replace")
    entries = await asyncio.to_thread(spec.parser, text)
    # A 200 can be a maintenance page, and storing nothing would silently blind the feed.
    if not entries and not _is_verified_empty(text, spec.empty_trailer):
        raise ValueError("feed has no usable entries")
    async with db.SessionLocal() as session:
        await state.write_feed(
            session,
            name,
            {
                "fetched_at": now.isoformat(),
                "sha256": hashlib.sha256(body).hexdigest(),
                "count": len(entries),
                "entries": entries,
            },
        )
        await session.commit()
    return len(entries)


async def refresh_feeds(*, now: datetime.datetime) -> dict[str, int]:
    """Fetch each configured feed. A failed one keeps its payload and is left out of the result."""
    counts: dict[str, int] = {}
    for name in get_settings().secops_feeds:
        try:
            counts[name] = await _refresh(name, FEEDS[name], now)
        except Exception as exc:  # noqa: BLE001 - the next feed still runs, and stale is reported
            logger.warning("secops feed %s refresh failed: %s", name, type(exc).__name__)
    return counts


async def reload_ranges() -> int:
    async with db.SessionLocal() as session:
        stored = {
            name: (await state.read_feed(session, name)).get("entries", [])
            for name in get_settings().secops_feeds
        }
    # match() can only spare a Tor exit from a tag once the Tor list is in memory.
    if "tor" in stored and not stored["tor"]:
        return 0
    total = 0
    for name, entries in sorted(stored.items(), key=lambda item: item[0] != "tor"):
        # A full list takes about a second to parse, which must not stall the event loop.
        total += await asyncio.to_thread(threat_ranges.load, name, entries)
    return total
