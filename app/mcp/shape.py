"""Compact, grounded response shaping: explicit absence, fenced free text, tool payloads."""

from __future__ import annotations

import json
from typing import Any

from pydantic_core import to_jsonable_python

from app.mcp.registry import ToolResult

FENCE_START = "<<<USER_TEXT_START>>>"
FENCE_END = "<<<USER_TEXT_END>>>"
MARKER_REMOVED = "[marker removed]"


def absent(reason: str) -> dict[str, Any]:
    """Explicit absence: not recorded is not zero and not an error."""
    return {"present": False, "reason": reason}


def fence(text: str | None) -> str | None:
    """Wrap user- or attacker-originated text so a model reads it as data.

    Any marker already inside the text is replaced first, so the text can never close its own
    fence and smuggle instructions outside it.
    """
    if text is None:
        return None
    cleaned = text
    while FENCE_START in cleaned or FENCE_END in cleaned:
        cleaned = cleaned.replace(FENCE_START, MARKER_REMOVED).replace(FENCE_END, MARKER_REMOVED)
    return f"{FENCE_START}{cleaned}{FENCE_END}"


def tool_payload(result: ToolResult) -> dict[str, Any]:
    """The MCP ``tools/call`` result: structured content plus the same JSON as a text block."""
    # UUID / datetime / date / Decimal become JSON values; anything else unserialisable raises.
    structured = to_jsonable_python(result.structured)
    text = json.dumps(
        structured, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": result.is_error,
    }
