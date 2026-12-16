"""JSON-only ARQ wire format, shared by API pools and workers. No pickle fallback."""

from __future__ import annotations

import json
from typing import Any


def serialize_job(data: dict[str, Any]) -> bytes:
    # ARQ also sends results through this codec, including exception objects on failure.
    # Preserve failure status without storing exception messages (which may contain PHI).
    if isinstance(data.get("r"), BaseException):
        data = {**data, "r": {"error": type(data["r"]).__name__}}
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")


def deserialize_job(data: bytes) -> dict[str, Any]:
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise ValueError("ARQ payload must be a JSON object")
    return payload
