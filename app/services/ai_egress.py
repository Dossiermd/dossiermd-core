"""Shared fail-closed classification for AI hosts receiving decrypted data."""

from __future__ import annotations

import asyncio
import socket
import time
import urllib.parse
from dataclasses import dataclass

import httpx

from app.security import exec_guard
from app.services.record_explanations.transport import address_kind

#: Cached verdicts per base URL, as ``{base_url: (expires_at, EgressVerdict)}``.
#: Resolution is blocking DNS, so it is worth caching — but NOT forever: the entry is keyed on
#: the URL, so ``reset_egress_cache`` (an operator editing the provider) almost always changes
#: the key rather than invalidating this, and it only clears the ONE worker that served the
#: admin write. What that leaves is a host whose DNS moves from a private address to a public
#: one under an unchanged URL — after which a stale "internal" verdict would let context egress
#: without the external-AI check or consent. A TTL bounds that to one minute; the guard still
#: fails closed on every resolution it does make.
_EGRESS_TTL_SECONDS = 60.0
_EGRESS_CACHE: dict[str, tuple[float, EgressVerdict]] = {}


@dataclass(frozen=True)
class EgressVerdict:
    """Where a provider URL resolved and what that means. ``addresses`` are the checked
    answers, internal or public: the caller pins the connection to them, so a host whose DNS
    changes after the check cannot carry data elsewhere. An external verdict with no addresses
    is BLOCKED: the host did not resolve, or one of its answers is never a provider (cloud
    metadata, link-local, reserved), and nothing may be sent there."""

    external: bool
    addresses: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        return not self.addresses


def reset_egress_cache() -> None:
    """Called when an operator changes the AI provider."""
    _EGRESS_CACHE.clear()


def _is_external_host(base_url: str) -> bool:
    """True when ``base_url`` resolves anywhere outside the deployment. **Fails closed.**"""
    return _classify(base_url).external


def _classify(base_url: str) -> EgressVerdict:
    """Resolve ``base_url`` once and classify every answer. **Fails closed.**

    Never ``validate_public_url``'s refusal read as "internal": that fails OPEN, because an
    unresolvable host (hardened API, split-horizon DNS) or a host with one private A-record
    alongside a public one would be classified internal and context would egress with
    external AI disabled. Here, anything we cannot prove is entirely private counts as
    external.
    """
    external = EgressVerdict(external=True)
    if not base_url:
        return external  # unknown target ⇒ treat as egress
    try:
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return external
    if not host:
        return external
    # The operator's own choice of provider. Only this lookup is exempt from the tripwire: the
    # api never connects there itself, so nothing stays declared.
    exec_guard.declare_host(host)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return external  # cannot resolve ⇒ cannot prove it is internal
    finally:
        exec_guard.withdraw_host(host)
    kinds = [address_kind(str(info[4][0])) for info in infos]
    if not kinds or any(kind is None for kind in kinds):
        # One answer outside both the deployment and the public internet (metadata,
        # link-local, reserved, IPv4-mapped forms of those) blocks the whole host.
        return external
    addresses = tuple(dict.fromkeys(kind[0] for kind in kinds if kind is not None))
    # EVERY address must be inside the deployment for this to count as in-deployment.
    internal = all(kind is not None and kind[1] == "internal" for kind in kinds)
    return EgressVerdict(external=not internal, addresses=addresses)


async def egress_verdict(base_url: str) -> EgressVerdict:
    """Resolve off the event loop and reuse the verdict for at most one minute."""
    cached = _EGRESS_CACHE.get(base_url)
    if cached is None or cached[0] <= time.monotonic():
        verdict = await asyncio.to_thread(_classify, base_url)
        _EGRESS_CACHE[base_url] = (time.monotonic() + _EGRESS_TTL_SECONDS, verdict)
    return _EGRESS_CACHE[base_url][1]


async def is_external_host(base_url: str) -> bool:
    return (await egress_verdict(base_url)).external


def validate_ai_base_url(base_url: str) -> str:
    """Validate an optional provider URL without echoing credentials in the error."""
    value = base_url.strip()
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not any(char.isspace() or ord(char) < 32 for char in value)
        )
        _ = parsed.port  # Reject malformed or out-of-range ports too.
        if parsed.hostname:
            parsed.hostname.encode("idna")
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Use an http or https URL with a hostname and no username or password.")
    return value


def ai_service_headers() -> dict[str, str]:
    """The bearer the ai sidecar requires on every call but ``/health``
    (``DM_AI_SERVICE_TOKEN``). Sent only to the sidecar's own origin, never to another AI
    service URL."""
    from app.config import get_settings

    token = get_settings().ai_service_token.get_secret_value()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _same_origin(a: str, b: str) -> bool:
    try:
        x, y = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
        return bool(x.hostname) and (x.scheme, x.hostname, x.port) == (
            y.scheme,
            y.hostname,
            y.port,
        )
    except ValueError:
        return False


async def ai_service_client(timeout: float) -> httpx.AsyncClient | None:
    """A client for the ai sidecar (``DM_AI_SERVICE_URL``) that reaches only the address the
    egress check resolved, or None when nothing may be sent: the URL is unusable, the host
    does not resolve or has an answer that is never a provider, or it is outside the
    deployment while external AI is off. Decrypted text goes through it, so a DNS answer that
    changes after the check (rebinding) must not carry that text elsewhere."""
    from app.config import get_settings

    return await ai_client_for(get_settings().ai_service_url, timeout)


async def ai_client_for(url: str, timeout: float) -> httpx.AsyncClient | None:
    """``ai_service_client`` for an AI service URL other than the configured sidecar's (an
    embedder built with its own base URL): the same check, and the same pinning."""
    from app.config import get_settings
    from app.services.pinned_http import pinned_client

    settings = get_settings()
    try:
        service_url = validate_ai_base_url(url)
    except ValueError:
        return None
    if not service_url:
        return None
    verdict = await egress_verdict(service_url)
    if verdict.blocked or (verdict.external and not settings.ai_external_enabled):
        return None
    headers = ai_service_headers() if _same_origin(service_url, settings.ai_service_url) else {}
    return pinned_client(service_url, verdict.addresses, timeout=timeout, headers=headers)
