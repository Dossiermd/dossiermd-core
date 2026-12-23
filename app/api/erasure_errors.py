"""Shared HTTP errors for explicit family-departure choices."""

from fastapi import HTTPException, status

from app.services.erasure.cut import SharedChoiceError


def shared_choice_http_error(error: SharedChoiceError) -> HTTPException:
    code, detail = {
        "sole_login": (status.HTTP_409_CONFLICT, "sole_login"),
        "new_owner_required": (status.HTTP_422_UNPROCESSABLE_ENTITY, "new_owner_required"),
        "invalid_successor": (
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "new owner must be another family membership",
        ),
        "successor_unverified": (
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "That person needs to verify their email address before they can become an owner.",
        ),
        "owner_only": (status.HTTP_403_FORBIDDEN, "only an owner can grant ownership"),
        "no_owner_left": (status.HTTP_409_CONFLICT, "no_owner_left"),
        "erasure_pending": (status.HTTP_409_CONFLICT, "erasure_pending"),
    }[error.code]
    return HTTPException(code, detail)
