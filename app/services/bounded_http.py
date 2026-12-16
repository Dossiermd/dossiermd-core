"""Bounded identity-encoded JSON responses."""

from __future__ import annotations

import json

import httpx

_MAX_JSON_BYTES = 1024 * 1024
_JSON_READ_CHUNK_BYTES = 64 * 1024
# Provider DATA reads (a 28-date Polar biosensing window, an Oura heart-rate page) pass this
# explicitly; the 1 MiB default above stays for registration/control bodies.
DATA_MAX_BYTES = 16 * 1024 * 1024


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def decode_strict_json(raw: bytes | bytearray) -> object:
    """``json.loads`` that rejects duplicate keys. Raises the json/ValueError family."""
    return json.loads(raw, object_pairs_hook=_unique_json_object)


class BoundedBodyError(RuntimeError):
    """A response body could not be read within the identity-encoded 1 MiB contract."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


async def read_bounded_body(response: httpx.Response, *, limit: int = _MAX_JSON_BYTES) -> bytes:
    """Read at most ``limit`` bytes of an identity-encoded streamed response.

    Shared by every outbound JSON client that must not be made to buffer an unbounded or
    compressed body (the Polar registration and data reads in ``oauth_health``).
    Codes: ``unsupported_encoding`` / ``malformed_headers`` / ``too_large``.
    """
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise BoundedBodyError("unsupported_encoding")

    declared_length = response.headers.get("Content-Length")
    if declared_length is not None:
        try:
            length = int(declared_length)
        except ValueError:
            raise BoundedBodyError("malformed_headers") from None
        if length < 0:
            raise BoundedBodyError("malformed_headers")
        if length > limit:
            raise BoundedBodyError("too_large")

    raw = bytearray()
    if response.is_stream_consumed:
        # In-memory transports (httpx.MockTransport in tests) arrive pre-buffered.
        if len(response.content) > limit:
            raise BoundedBodyError("too_large")
        raw.extend(response.content)
    else:
        chunk_size = min(_JSON_READ_CHUNK_BYTES, limit + 1)
        async for chunk in response.aiter_raw(chunk_size=chunk_size):
            if len(raw) + len(chunk) > limit:
                raise BoundedBodyError("too_large")
            raw.extend(chunk)
    return bytes(raw)
