"""Interactive recent proof for bulk downloads and sharing; never a session credential."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas import OwnerProofRequest
from app.services.retry_errors import AUTH_RESPONSES

RecentAuthPurpose = Literal["bulk_egress", "sharing"]


class StepUpPasskeyBeginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # ``reauth`` opens a ceremony whose assertion goes inline with a
    # factor-gated change (passkey add/remove, API token, cancelling a held reset). It never
    # mints a receipt: ``POST /auth/step-up`` accepts only the receipt purposes.
    purpose: RecentAuthPurpose | Literal["reauth"]
    family_id: UUID


class StepUpRequest(StepUpPasskeyBeginRequest, OwnerProofRequest):
    purpose: RecentAuthPurpose
    current_password: str | None = Field(default=None, min_length=1, max_length=1024, repr=False)
    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    credential: dict[str, Any] | None = Field(default=None, repr=False)
    totp_code: str | None = Field(default=None, max_length=128, repr=False)

    @model_validator(mode="after")
    def proof_shape(self) -> Self:
        # A zero-knowledge account has no password to send: its OPAQUE pair
        # (``opaque_ceremony_id`` + ``opaque_ke3``) stands in for ``current_password``.
        password = self.current_password is not None or self.opaque_ceremony_id is not None
        passkey = self.passkey_handle is not None and self.credential is not None
        if password == passkey or (
            password and (self.passkey_handle is not None or self.credential is not None)
        ):
            raise ValueError("Supply a password or a complete passkey proof.")
        if self.credential is not None and len(json.dumps(self.credential).encode()) > 65536:
            raise ValueError("Passkey proof is too large.")
        return self


class StepUpOut(BaseModel):
    step_up_token: str = Field(repr=False)
    expires_at: datetime


class StepUpPasskeyBeginOut(BaseModel):
    handle: str = Field(repr=False)
    options: dict[str, Any]


class RecentAuthRequiredDetail(BaseModel):
    code: Literal["recent_auth_required"] = "recent_auth_required"
    message: Literal[
        "Confirm it's you before downloading your data.",
        "Confirm it's you before sharing your records.",
    ] = "Confirm it's you before downloading your data."
    purpose: RecentAuthPurpose = "bulk_egress"
    max_age_seconds: Literal[300] = 300


class RecentAuthRequiredResponse(BaseModel):
    detail: RecentAuthRequiredDetail


class ReauthFailedDetail(BaseModel):
    code: Literal["reauth_failed"] = "reauth_failed"
    message: Literal["Could not confirm it's you. Try again."] = (
        "Could not confirm it's you. Try again."
    )


class ReauthFailedResponse(BaseModel):
    detail: ReauthFailedDetail


BULK_RESPONSES = {
    **AUTH_RESPONSES,
    428: {
        "description": "A fresh bulk-download proof is required.",
        "model": RecentAuthRequiredResponse,
    },
}
# Declared beside each route's own errors. The proof travels as X-Step-Up-Token, as for bulk.
SHARING_RESPONSES: dict[int | str, dict[str, Any]] = {
    428: {
        "description": "A fresh sharing proof is required; repeat with X-Step-Up-Token.",
        "model": RecentAuthRequiredResponse,
    },
}
STEP_UP_RESPONSES = {
    **BULK_RESPONSES,
    200: {"description": "Proof completed without creating or refreshing a session."},
    400: {
        "description": "The supplied proof could not be confirmed.",
        "model": ReauthFailedResponse,
    },
    409: {"description": "Sign-in settings changed during proof; start again."},
    422: {"description": "Invalid proof request."},
}
