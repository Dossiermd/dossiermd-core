"""An httpcore network backend pinned to one already-validated address.

Outbound fetches of a caller-influenced host resolve it ONCE through
``net_guard.resolve_public_url`` and connect only to that address, so a DNS answer that changes
between the check and the connection (rebinding) never reaches an internal service. The request
keeps the original host name for the ``Host`` header and for TLS (SNI and certificate checks),
because httpcore passes the URL's host to ``start_tls``; only the TCP connect is redirected.

Used by the Pwned Passwords lookup (``password_hibp``), the AI-assistant connector's client
metadata documents (``mcp_connector.clients``), and, through ``pinned_client``, the security
alert webhooks, the threat feeds and the worker's Open Food Facts and weather fetches.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore import AsyncNetworkBackend
from httpcore._backends.anyio import AnyIOBackend


class PinnedBackend(AsyncNetworkBackend):
    """Connects ``host:port`` to ``address:port`` and refuses any other destination."""

    def __init__(
        self,
        address: str,
        *,
        host: str,
        port: int = 443,
        backend: AsyncNetworkBackend | None = None,
        refusal: str = "unexpected destination",
    ) -> None:
        self.address, self.host, self.port, self.refusal = address, host, port, refusal
        self.backend = backend if backend is not None else AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if host != self.host or port != self.port:
            raise ValueError(self.refusal)
        return await self.backend.connect_tcp(
            self.address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def pinned_client(url: str, addresses: Sequence[str], **kwargs: Any) -> httpx.AsyncClient:
    """An httpx client that reaches only ``url``'s host and port, at ``addresses[0]``: the
    first address ``net_guard.validate_public_url`` (or ``resolve_public_url``) returned for it.
    Redirects stay off. Use one client per checked URL."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    transport = httpx.AsyncHTTPTransport(retries=0)
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        retries=0,
        network_backend=PinnedBackend(addresses[0], host=host, port=port),
    )
    return httpx.AsyncClient(transport=transport, follow_redirects=False, **kwargs)
