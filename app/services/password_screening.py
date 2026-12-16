"""One structured refusal boundary for every patient credential writer."""

from typing import Literal

from fastapi import HTTPException

from app.config import get_settings
from app.observability.metrics import METRICS
from app.security.password_policy import PasswordPolicyError, validate_new_password
from app.services.password_hibp import lookup_pwned_password

PASSWORD_PREDICTABLE_MESSAGE = (
    "Choose a less predictable password. Avoid common passwords, your name, "  # noqa: S105 — guidance
    "your email address and DossierMD."
)
PASSWORD_LENGTH_MESSAGE = "Use 12 to 256 characters."  # noqa: S105 — fixed public guidance
PASSWORD_HINT = (
    "Use at least 12 characters. Several unrelated words work well. "  # noqa: S105 — public guidance
    "Avoid common passwords and personal details."
)


def check_new_password(
    candidate: str, *, email: str, display_name: str, field: Literal["password", "new_password"]
) -> None:
    try:
        validate_new_password(candidate, email=email, display_name=display_name)
    except PasswordPolicyError as exc:
        raise HTTPException(
            422,
            {
                "code": exc.code,
                "field": field,
                "message": PASSWORD_LENGTH_MESSAGE
                if exc.code == "password_length"
                else PASSWORD_PREDICTABLE_MESSAGE,
            },
        ) from None


async def screen_new_password(
    candidate: str, *, email: str, display_name: str, field: Literal["password", "new_password"]
) -> None:
    check_new_password(candidate, email=email, display_name=display_name, field=field)
    settings = get_settings()
    if not settings.password_hibp_enabled or settings.deployment_kind == "hosted":
        return
    result = await lookup_pwned_password(candidate)
    if result is True:
        raise HTTPException(
            422,
            {
                "code": "password_too_common",
                "field": field,
                "message": PASSWORD_PREDICTABLE_MESSAGE,
            },
        )
    if result is None:
        METRICS.incr("password_hibp_unavailable")
