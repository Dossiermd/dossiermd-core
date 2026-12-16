"""The preview -> confirm handshake, shared by both realms.

A preview returns a token: an HMAC over the realm, the credential id, the tool, the canonical
normalised entry, the idempotency key and an expiry. ``confirm: true`` must present it and the
server re-normalises the arguments; any difference (value, member, time, key, credential) or a
stale token refuses the write. Stateless: no Redis, no table.

Entries must be JSON primitives (``canonical_json`` rejects anything else, and NaN/Infinity).
``5`` and ``5.0`` canonicalise differently, so a client that changes number spelling between
preview and confirm is refused; realms should normalise numbers before issuing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from datetime import datetime
from typing import Any, Literal

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings
from app.mcp.registry import ToolRefused

PREVIEW_TTL_SECONDS = 600

# The same format ``app/services/idempotency.py`` accepts (the core cannot import services).
_IDEM_KEY_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_MAC_RE = re.compile(r"[0-9a-f]{64}")


class PreviewRefused(ToolRefused):
    """A confirm that must not write. ``code`` is one of the three refusal codes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)


def canonical_json(entry: Any) -> str:
    """Sorted keys, no whitespace; floats via ``repr`` (which ``json`` already uses)."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False)


class PreviewSigner:
    def __init__(self, key: bytes, realm: str) -> None:
        self._key = key
        self._realm = realm

    def _mac(
        self, credential_id: uuid.UUID, tool: str, entry: dict[str, Any], idem: str, exp: int
    ) -> str:
        # ``tool`` and ``idem`` sit beside the free-form entry, so a ``|`` in either could shift
        # field boundaries. The key format excludes it; refuse it in the tool name rather than
        # escape it.
        if "|" in tool:
            raise ValueError("tool may not contain '|'")
        if not _IDEM_KEY_RE.fullmatch(idem):
            raise ValueError("idempotency key must match ^[A-Za-z0-9_-]{8,64}$")
        message = "|".join(
            (self._realm, str(credential_id), tool, canonical_json(entry), idem, str(exp))
        )
        return hmac.new(self._key, message.encode(), hashlib.sha256).hexdigest()

    def issue(
        self,
        credential_id: uuid.UUID,
        tool: str,
        entry: dict[str, Any],
        idempotency_key: str,
        now: datetime,
    ) -> str:
        exp = int(now.timestamp()) + PREVIEW_TTL_SECONDS
        return f"{exp}.{self._mac(credential_id, tool, entry, idempotency_key, exp)}"

    def verify(
        self,
        token: str | None,
        credential_id: uuid.UUID,
        tool: str,
        entry: dict[str, Any],
        idempotency_key: str,
        now: datetime,
    ) -> None:
        if not token:
            raise PreviewRefused("preview_required")
        exp_text, _, mac = token.partition(".")
        try:
            exp = int(exp_text)
            expected = self._mac(credential_id, tool, entry, idempotency_key, exp)
        except ValueError:  # malformed expiry, a '|' in the tool, or a bad idempotency key
            raise PreviewRefused("preview_mismatch") from None
        # Only a well-formed digest is compared (compare_digest refuses non-ASCII ``str``).
        if not _MAC_RE.fullmatch(mac) or not hmac.compare_digest(mac, expected):
            raise PreviewRefused("preview_mismatch")
        if now.timestamp() > exp:
            raise PreviewRefused("preview_expired")


def preview_signer_for(realm: Literal["operator", "patient"]) -> PreviewSigner:
    """A signer keyed by HKDF-SHA256 over ``DM_JWT_SECRET``, purpose-separated per realm."""
    if realm not in ("operator", "patient"):
        raise ValueError(f"unknown MCP realm: {realm!r}")
    secret = get_settings().jwt_secret.get_secret_value().encode()
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=f"mcp-preview:{realm}".encode()
    ).derive(secret)
    return PreviewSigner(key, realm)
