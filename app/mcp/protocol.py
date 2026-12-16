"""JSON-RPC 2.0 framing for the stateless MCP subset (no SSE, no sessions, no batches)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

# The first entry is advertised; either is accepted. An unknown request advertises the first.
PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-06-18", "2025-03-26")

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MAX_BODY_BYTES = 262_144

SERVER_VERSION = "1.0.0"


class JsonRpcError(Exception):
    """A JSON-RPC error destined for the client. ``message`` must never echo request data."""

    def __init__(self, code: int, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class BodyTooLarge(JsonRpcError):
    """The request body exceeded ``MAX_BODY_BYTES`` (HTTP 413)."""

    def __init__(self) -> None:
        super().__init__(INVALID_REQUEST, "Request body too large")


@dataclass(frozen=True)
class JsonRpcRequest:
    method: str
    params: dict[str, Any]
    id: str | int | None
    is_notification: bool


def parse_request(body: bytes) -> JsonRpcRequest:
    """Parse one JSON-RPC request or notification; raise ``JsonRpcError`` on anything else."""
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        raise JsonRpcError(PARSE_ERROR, "Parse error") from None
    if isinstance(doc, list):
        raise JsonRpcError(INVALID_REQUEST, "Batch requests are not supported")
    if not isinstance(doc, dict) or doc.get("jsonrpc") != "2.0":
        raise JsonRpcError(INVALID_REQUEST, "Invalid request")
    method = doc.get("method")
    if not isinstance(method, str) or not method:
        raise JsonRpcError(INVALID_REQUEST, "Invalid request")
    params = doc.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise JsonRpcError(INVALID_PARAMS, "Invalid params")
    is_notification = "id" not in doc
    rid = doc.get("id")
    if not is_notification and (isinstance(rid, bool) or not isinstance(rid, str | int)):
        raise JsonRpcError(INVALID_REQUEST, "Invalid request")
    return JsonRpcRequest(method=method, params=params, id=rid, is_notification=is_notification)


def negotiate_version(requested: object) -> str:
    if isinstance(requested, str) and requested in PROTOCOL_VERSIONS:
        return requested
    return PROTOCOL_VERSIONS[0]


def result_response(rid: str | int | None, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def error_response(rid: str | int | None, err: JsonRpcError) -> dict[str, Any]:
    error: dict[str, Any] = {"code": err.code, "message": err.message}
    if err.data is not None:
        error["data"] = err.data
    return {"jsonrpc": "2.0", "id": rid, "error": error}
