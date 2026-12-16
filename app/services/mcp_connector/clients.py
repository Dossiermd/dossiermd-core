"""OAuth clients of the patient MCP: dynamic registration (RFC 7591) and client ID metadata
documents (CIMD), the two ways claude.ai and ChatGPT identify themselves.

Every client is public
(``token_endpoint_auth_method: none``): PKCE S256 is what binds a code to the client that asked
for it. Redirect URIs are ``https`` (any host), or ``http`` on a loopback address for local
clients; never a fragment, userinfo, or another scheme, and every URL must read the same way to
every parser (``strict_url``). A CIMD client id is an ``https`` URL whose host is resolved once
through ``net_guard.resolve_public_url`` (every answer public) and whose document is fetched over
a connection pinned to that address, with redirects off, a 64 KiB cap, a 5 s deadline for the
whole fetch, at most ``CIMD_MAX_CONCURRENT`` at a time, and no database transaction open.
"""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
import ssl
import unicodedata
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

import httpcore
from httpcore._backends.anyio import AnyIOBackend
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mcp_connector import McpClient
from app.services.bounded_http import decode_strict_json
from app.services.net_guard import resolve_public_url
from app.services.pinned_http import PinnedBackend

MAX_REDIRECT_URIS = 10
MAX_URI_LENGTH = 2000
MAX_CLIENT_ID_LENGTH = 255
MAX_NAME_LENGTH = 120
CIMD_MAX_BYTES = 64 * 1024
CIMD_TIMEOUT_S = 5.0
# Metadata documents fetched at once in this process; past it, authorize refuses at once.
CIMD_MAX_CONCURRENT = 8
_GRANT_TYPES = frozenset({"authorization_code", "refresh_token"})


class ClientMetadataError(ValueError):
    """An RFC 7591 refusal: ``error`` is the registration error code."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


class MetadataFetchBusy(Exception):
    """Every metadata-fetch slot is in use; the caller answers temporarily_unavailable."""


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def strict_url(value: object, *, error: str, what: str) -> SplitResult:
    """One reading of a URL that every parser agrees on, or ``ClientMetadataError(error)``.

    Printable ASCII only (no control characters, no whitespace, and no backslash, which WHATWG
    parsers read as ``/``), no user info (no ``@`` in the authority), no fragment, a host, a
    valid port, and the URI rebuilt from its ``urlsplit`` parts must equal the input exactly, so
    the host checked here is the host a browser or an HTTP client will use."""
    if not isinstance(value, str) or not value or len(value) > MAX_URI_LENGTH:
        raise ClientMetadataError(error, f"{what} is missing or too long")
    if any(not 0x21 <= ord(ch) <= 0x7E or ch == "\\" for ch in value):
        raise ClientMetadataError(error, f"{what} has a character that is not allowed")
    try:
        parts = urlsplit(value)
        _ = parts.port  # a malformed or out-of-range port raises here
    except ValueError:
        raise ClientMetadataError(error, f"{what} is not a URL") from None
    if (
        not parts.hostname
        or "@" in parts.netloc
        or "#" in value
        or parts.fragment
        or urlunsplit(parts) != value
    ):
        raise ClientMetadataError(error, f"{what} needs a host and no fragment or user info")
    return parts


def redirect_host(uri: str) -> str:
    """The host of an already validated redirect URI, read through the same strict parse."""
    host = strict_url(uri, error="invalid_redirect_uri", what="redirect URI").hostname
    return (host or "").lower()


def check_redirect_uri(uri: object) -> str:
    """The URI unchanged, or ``ClientMetadataError("invalid_redirect_uri")``."""
    parts = strict_url(uri, error="invalid_redirect_uri", what="redirect URI")
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" or (parts.scheme == "http" and _loopback(host)):
        return parts.geturl()
    raise ClientMetadataError(
        "invalid_redirect_uri", "redirect URI must be https, or http on a loopback address"
    )


def _metadata(doc: Mapping[str, Any]) -> tuple[str, list[str]]:
    """``(client_name, redirect_uris)`` from registration metadata, or ``ClientMetadataError``."""
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS:
        raise ClientMetadataError("invalid_redirect_uri", "one to ten redirect URIs are required")
    checked = [check_redirect_uri(uri) for uri in uris]
    method = doc.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise ClientMetadataError(
            "invalid_client_metadata", "only public clients (token_endpoint_auth_method none)"
        )
    grants = doc.get("grant_types", ["authorization_code"])
    if (
        not isinstance(grants, list)
        or not grants
        or not all(isinstance(g, str) for g in grants)
        or not set(grants) <= _GRANT_TYPES
    ):
        raise ClientMetadataError(
            "invalid_client_metadata", "grant_types may be authorization_code and refresh_token"
        )
    responses = doc.get("response_types", ["code"])
    if not isinstance(responses, list) or responses != ["code"]:
        raise ClientMetadataError("invalid_client_metadata", "response_types must be [code]")
    name = doc.get("client_name")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME_LENGTH:
        raise ClientMetadataError("invalid_client_metadata", "client_name of 1 to 120 characters")
    # Control (Cc: C0, DEL, C1) and format (Cf: bidi overrides/isolates, zero-width,
    # BOM) characters are refused. A format character can reorder how the consent page reads,
    # including the redirect host, which is the only trustworthy thing on it.
    if any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in name):
        raise ClientMetadataError(
            "invalid_client_metadata", "client_name has control or format characters"
        )
    return name.strip(), list(dict.fromkeys(checked))


def registration_response(row: McpClient) -> dict[str, Any]:
    return {
        "client_id": row.client_id,
        "client_name": row.client_name,
        "redirect_uris": list(row.redirect_uris),
        "grant_types": sorted(_GRANT_TYPES),
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "client_id_issued_at": int(row.created_at.timestamp()) if row.created_at else None,
    }


async def register(session: AsyncSession, doc: object) -> McpClient:
    """Store a dynamically registered public client (RFC 7591)."""
    if not isinstance(doc, dict):
        raise ClientMetadataError("invalid_client_metadata", "the body must be a JSON object")
    name, uris = _metadata(doc)
    row = McpClient(
        client_id="dcr_" + secrets.token_urlsafe(24),
        kind="dcr",
        client_name=name,
        redirect_uris=uris,
        redirect_host=redirect_host(uris[0]),
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


def is_metadata_url(client_id: str) -> bool:
    return client_id.startswith("https://")


def client_host(row: McpClient) -> str | None:
    """Who controls a metadata-document client: the host of its client id URL. A registered
    client's id is opaque, so it has none."""
    if row.kind != "cimd":
        return None
    parts = strict_url(row.client_id, error="invalid_client", what="client id")
    return (parts.hostname or "").lower()


def _check_metadata_url(url: str) -> str:
    """The host of a usable client id URL: https on the default port, with a path."""
    if len(url) > MAX_CLIENT_ID_LENGTH:
        raise ClientMetadataError("invalid_client", "client id URL is too long")
    parts = strict_url(url, error="invalid_client", what="client id")
    if parts.scheme != "https" or parts.path in ("", "/") or parts.port not in (None, 443):
        raise ClientMetadataError(
            "invalid_client", "client id must be an https URL with a path on port 443"
        )
    return (parts.hostname or "").lower()


@dataclass
class _Slots:
    """Concurrent metadata fetches in this process. Full means refuse now, never queue."""

    active: int = 0


_FETCHES = _Slots()
# Resolution runs on its own small pool: a resolver that never answers holds one of these
# threads past the deadline, never a thread of the event loop's default executor.
_RESOLVER = ThreadPoolExecutor(max_workers=CIMD_MAX_CONCURRENT, thread_name_prefix="mcp-cimd")


async def _get_metadata(url: str, address: str) -> bytes:
    """One GET of a metadata document over a connection pinned to ``address`` (TLS still
    verifies the URL's host name): no redirects (any 3xx is refused), identity encoding, at
    most 64 KiB."""
    host = urlsplit(url).hostname or ""
    async with (
        httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            retries=0,
            max_connections=1,
            network_backend=PinnedBackend(
                address,
                host=host,
                backend=AnyIOBackend(),
                refusal="unexpected client metadata destination",
            ),
        ) as pool,
        pool.stream(
            "GET",
            url,
            headers={"Host": host, "Accept": "application/json", "Accept-Encoding": "identity"},
        ) as response,
    ):
        if response.status != 200:
            raise ClientMetadataError("invalid_client", "client metadata document unavailable")
        for key, value in response.headers:
            name = key.lower()
            if name == b"content-encoding" and value.strip().lower() not in (b"", b"identity"):
                raise ClientMetadataError("invalid_client", "client metadata is encoded")
            if name == b"content-length" and (
                not value.strip().isdigit() or int(value) > CIMD_MAX_BYTES
            ):
                raise ClientMetadataError("invalid_client", "client metadata is too large")
        body = bytearray()
        async for chunk in response.aiter_stream():
            if len(body) + len(chunk) > CIMD_MAX_BYTES:
                raise ClientMetadataError("invalid_client", "client metadata is too large")
            body.extend(chunk)
        return bytes(body)


async def fetch_metadata_document(url: str) -> tuple[str, list[str]]:
    """Fetch and check a CIMD document. The host is resolved ONCE, every answer must be public,
    and the connection is pinned to that address, so nothing can rebind between the check and
    the connect. One 5 s deadline covers resolution, connect, TLS and the body."""
    _check_metadata_url(url)
    if _FETCHES.active >= CIMD_MAX_CONCURRENT:
        raise MetadataFetchBusy
    _FETCHES.active += 1
    try:
        async with asyncio.timeout(CIMD_TIMEOUT_S):
            addresses = await resolve_public_url(url, executor=_RESOLVER)
            raw = await _get_metadata(url, addresses[0])
    except ClientMetadataError:
        raise
    except (
        ValueError,
        OSError,
        TimeoutError,
        httpcore.NetworkError,
        httpcore.ProtocolError,
        httpcore.TimeoutException,
        httpcore.UnsupportedProtocol,
    ):
        raise ClientMetadataError(
            "invalid_client", "client metadata document unavailable"
        ) from None
    finally:
        _FETCHES.active -= 1
    try:
        doc = decode_strict_json(raw)
    except ValueError:
        raise ClientMetadataError("invalid_client", "client metadata is not JSON") from None
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        raise ClientMetadataError("invalid_client", "client metadata names another client id")
    try:
        return _metadata(doc)
    except ClientMetadataError as exc:
        raise ClientMetadataError("invalid_client", exc.description) from None


async def find_client(session: AsyncSession, client_id: str) -> McpClient | None:
    if not client_id or len(client_id) > MAX_CLIENT_ID_LENGTH:
        return None
    return (
        await session.execute(
            select(McpClient)
            .where(McpClient.client_id == client_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _metadata_client(session: AsyncSession, client_id: str) -> McpClient:
    """The CIMD client row, inserted on first sight. Two first authorizations racing each other
    both insert; the loser's savepoint rolls back and it reads the winner's row."""
    row = await find_client(session, client_id)
    if row is not None:
        return row
    try:
        async with session.begin_nested():
            row = McpClient(
                client_id=client_id, kind="cimd", client_name="", redirect_uris=[], redirect_host=""
            )
            session.add(row)
            await session.flush()
        return row
    except IntegrityError:
        found = await find_client(session, client_id)
        if found is None:
            raise
        return found


async def resolve_for_authorize(
    session: AsyncSession, client_id: str, *, now: datetime
) -> McpClient | None:
    """The client an authorization request names. A registered id is looked up; an https URL
    is a CIMD client whose document is fetched fresh on every authorization, so its redirect
    URIs are the document's current ones. ``None`` (or ``ClientMetadataError`` for a document
    that cannot be used) means the request must not redirect anywhere.

    The caller's transaction ends BEFORE the fetch: an anonymous, attacker-paced outbound request
    must never hold a pooled database connection."""
    if is_metadata_url(client_id):
        _check_metadata_url(client_id)
        if session.in_transaction():
            await session.commit()
        name, uris = await fetch_metadata_document(client_id)
        row = await _metadata_client(session, client_id)
        if row.kind != "cimd":
            return None
        row.client_name, row.redirect_uris = name, uris
        row.redirect_host = redirect_host(uris[0])
    else:
        registered = await find_client(session, client_id)
        if registered is None or registered.kind != "dcr":
            return None
        row = registered
    row.last_used_at = now
    await session.flush()
    return row
