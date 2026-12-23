"""The fixed refusal of a raw reset token in enforce mode.

There a mailed reset link is opened into a header handle (``app/api/capabilities.py``), and a
token in the body of ``POST /auth/reset-password`` is refused before the body is parsed. The
refusal is a constant: it says nothing about whether the token was ever valid.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel

LEGACY_LINK_RETIRED_CODE = "legacy_link_retired"
LEGACY_LINK_RETIRED_MESSAGE = "This link format has expired. Ask for a new link."


class LegacyLinkRetiredDetail(BaseModel):
    code: Literal["legacy_link_retired"]
    message: Literal["This link format has expired. Ask for a new link."]


class LegacyLinkRetiredResponse(BaseModel):
    """A retired link format: ask the sender for a new link. Nothing was looked up."""

    detail: LegacyLinkRetiredDetail


RETIRED_RESPONSES: dict[int | str, dict[str, Any]] = {
    410: {
        "model": LegacyLinkRetiredResponse,
        "description": "Legacy capability link format retired",
    }
}


def legacy_link_retired_error() -> HTTPException:
    return HTTPException(
        410,
        {"code": LEGACY_LINK_RETIRED_CODE, "message": LEGACY_LINK_RETIRED_MESSAGE},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
