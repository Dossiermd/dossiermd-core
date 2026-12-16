"""Intake admission refusals.

Fixed codes and sentences only: a refusal never carries a count, person, title or any
submitted value. An exhausted, expired, revoked or otherwise unusable link is NOT one of
these — it answers the ordinary public "unavailable" 404, exactly like an unknown token.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from app.schemas import RegimenDoseInvalidDetail

INTAKE_PENDING_LIMIT_MESSAGE = (
    "This questionnaire cannot be submitted yet. Ask the sender to review pending "
    "questionnaires, then try again."
)
INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE = (
    "This saved questionnaire cannot be applied. Review it and add its details manually."
)


class IntakeAdmissionDetail(BaseModel):
    code: Literal["intake_pending_limit", "intake_answers_unprocessable"]
    message: str


class IntakeAdmissionErrorOut(BaseModel):
    detail: IntakeAdmissionDetail


class IntakeApplyValidationResponse(BaseModel):
    """422 from apply: an invalid medication dose, an unappliable saved questionnaire, or a
    request validation list."""

    detail: RegimenDoseInvalidDetail | IntakeAdmissionDetail | list[dict[str, Any]]


INTAKE_PENDING_LIMIT_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {
        "model": IntakeAdmissionErrorOut,
        "description": (
            "The family already has 100 questionnaires waiting for review "
            "(intake_pending_limit). Nothing was stored and the link was not charged."
        ),
    }
}

INTAKE_UNPROCESSABLE_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": IntakeApplyValidationResponse,
        "description": (
            "A saved questionnaire is too large or malformed to apply without losing data "
            "(intake_answers_unprocessable); it stays pending and readable. Request "
            "validation errors and invalid medication doses also use 422."
        ),
    }
}
