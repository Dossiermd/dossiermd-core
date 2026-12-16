"""Quota, family-creation and person-churn refusals.

Fixed codes and sentences only: a refusal never carries a count, family/user id, file name
or any payload value. None of these is a JSON 401/403, so no client treats one as the end
of a session. Client twins: web ``src/lib/quotaMessages.ts`` ↔ Android ``ui/QuotaMessages.kt``
↔ iOS ``UI/QuotaMessages.swift`` (exact status/code pairs).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

QuotaCode = Literal[
    "member_limit_reached",
    "user_limit_reached",
    "storage_limit_reached",
    "family_already_exists",
    "person_creation_limit",
]

QUOTA_MESSAGES: dict[str, str] = {
    "member_limit_reached": (
        "This family has reached its person limit. Remove a person you no longer track, "
        "or ask your operator to raise the limit."
    ),
    "user_limit_reached": (
        "This family has reached its login limit. Ask your operator to raise the limit."
    ),
    "storage_limit_reached": (
        "This family has reached its storage limit. Free up space or ask your operator "
        "to raise the limit."
    ),
    "family_already_exists": (
        "This account already belongs to a family. To join or manage a different household, "
        "use a separate login."
    ),
    "person_creation_limit": "You have reached today's limit of 20 new people.",
}

QUOTA_STATUS: dict[str, int] = {
    "member_limit_reached": 409,
    "user_limit_reached": 409,
    "storage_limit_reached": 413,
    "family_already_exists": 409,
    "person_creation_limit": 429,
}


class QuotaRefusalDetail(BaseModel):
    code: QuotaCode
    message: str


class QuotaRefusalOut(BaseModel):
    detail: QuotaRefusalDetail


class QuotaConflictOut(BaseModel):
    """409 on routes that already documented another conflict: a quota refusal or the
    route's existing detail (a string or another typed detail)."""

    detail: QuotaRefusalDetail | str | dict[str, Any]


def quota_responses(
    *codes: QuotaCode, conflicts: tuple[int, ...] = ()
) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` entries (fixed descriptions) for the given refusals.

    ``conflicts`` names statuses the route already uses for another refusal: those
    document the union :class:`QuotaConflictOut` instead."""
    out: dict[int | str, dict[str, Any]] = {}
    for code in codes:
        status = QUOTA_STATUS[code]
        description = {
            409: "Family capacity reached or family already exists",
            413: "Family storage limit reached",
            429: "Daily new-person limit reached; Retry-After gives the seconds to UTC midnight",
        }[status]
        model = QuotaConflictOut if status in conflicts else QuotaRefusalOut
        out[status] = {"model": model, "description": description}
    return out
