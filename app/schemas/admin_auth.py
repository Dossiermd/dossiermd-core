"""Operator ceremony DTOs. Bounded: the 32 KiB operator body cap runs before JSON
parsing, and the factor services bound every WebAuthn byte field again before verifying."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.extensions import extension_step_up_purposes
from app.schemas import NormalizedEmail

ENROLLMENT_REQUIRED_MESSAGE = (
    "Add your operator passkey. Use the one-time enrollment code from the operator CLI."
)


class AdminChallengeOut(BaseModel):
    """A single-use operator WebAuthn challenge, 300 seconds at most."""

    model_config = ConfigDict(frozen=True)

    challenge_id: UUID
    options: dict[str, Any]
    expires_at: datetime
    # A phone must send the operator's password with its answer.
    password_required: bool = False


class AdminFactorRequiredOut(BaseModel):
    """Password accepted for an enrolled operator: a UV assertion is still required."""

    next: Literal["factor"] = "factor"
    challenge_id: UUID
    options: dict[str, Any]
    expires_at: datetime


class AdminEnrollmentRequiredOut(BaseModel):
    """Password accepted for an operator with no passkey: no session, no token."""

    next: Literal["enrollment"] = "enrollment"
    message: str = ENROLLMENT_REQUIRED_MESSAGE


AdminSigninChallengeOut = Annotated[
    AdminFactorRequiredOut | AdminEnrollmentRequiredOut, Field(discriminator="next")
]


class AdminFactorCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_id: UUID
    credential: dict[str, Any]


class AdminFactorAnswerRequest(AdminFactorCompleteRequest):
    """An assertion. ``password`` goes only with a phone's answer, when its challenge asked."""

    password: str | None = Field(default=None, min_length=1, max_length=1024)


class AdminPasswordChangeRequest(BaseModel):
    """The new password's length and strength are the password policy's (422 with its text)."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


def _passkey_label(value: str) -> str:
    value = value.strip()
    # Not ``isprintable``: that refuses a no-break space and the joiner inside many emoji.
    if not value or any(unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in value):
        raise ValueError("enter a name without line breaks or control characters")
    return value


class AdminPasskeyCompleteRequest(AdminFactorCompleteRequest):
    label: Annotated[str, Field(max_length=64), AfterValidator(_passkey_label)]


class AdminPasskeyOut(BaseModel):
    """One of the operator's own passkeys or phones; never its credential ID or public key."""

    id: UUID
    kind: Literal["passkey", "phone"]
    label: str
    created_at: datetime
    last_used_at: datetime | None


class AdminEnrollmentOptionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: NormalizedEmail
    password: str = Field(min_length=1, max_length=1024)
    # The one-use CLI capability: 32 random bytes, unpadded base64url.
    enrollment_capability: str = Field(min_length=43, max_length=43)


class AdminPhoneCodeOut(BaseModel):
    """A one-use pairing code for the operator app, returned once. The console shows it as a QR
    code; it works only together with the operator's password."""

    code: str
    expires_at: datetime


class AdminPhonePairOptionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: NormalizedEmail
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=43, max_length=43)


class AdminPhoneSigninRequest(BaseModel):
    """The paired phone names its own key: 32 random bytes, unpadded base64url."""

    model_config = ConfigDict(extra="forbid")

    credential_id: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class AdminSecurityNoticeOut(BaseModel):
    """One of the operator's own security notices: fixed kind and time, no PHI."""

    id: UUID
    kind: Literal[
        "signin",
        "refresh_reuse",
        "factor_reset",
        "role_change",
        "password_change",
        "passkey_added",
        "passkey_removed",
        "phone_added",
    ]
    created_at: datetime


_CORE_STEP_UP_PURPOSES = (
    "operator_manage",
    "operator_factor_reset",
    "retention_change",
    "audit_prune",
    "destructive",
    "security_response",
    "patient_erase",
    "own_password",
    "own_passkey_add",
    "own_passkey_remove",
    "own_phone_add",
)
ACCEPTED_STEP_UP_PURPOSES = frozenset(
    (
        *_CORE_STEP_UP_PURPOSES,
        *extension_step_up_purposes(dict.fromkeys(_CORE_STEP_UP_PURPOSES)),
    )
)


def _known_step_up_purpose(value: str) -> str:
    if value not in ACCEPTED_STEP_UP_PURPOSES:
        raise ValueError("unknown step-up purpose")
    return value


# The core's purposes, then an extension's own (``Extension.step_up_purposes``). A string on
# the wire, checked here: the contract is the same whichever extension is loaded.
OperatorStepUpPurpose = Annotated[str, AfterValidator(_known_step_up_purpose)]


class AdminStepUpOptionsRequest(BaseModel):
    """A fresh UV assertion for ONE purpose and ONE target (a UUID, or "instance")."""

    model_config = ConfigDict(extra="forbid")

    purpose: OperatorStepUpPurpose
    target: str = Field(min_length=8, max_length=36, pattern=r"^(instance|[0-9a-f-]{36})$")


class AdminStepUpOut(BaseModel):
    """A one-use step-up receipt, returned once. Send it as ``X-Operator-Step-Up`` on the
    one mutation it names; it expires at ``expires_at`` (300 s at most)."""

    receipt: str
    purpose: OperatorStepUpPurpose
    target: str
    expires_at: datetime
