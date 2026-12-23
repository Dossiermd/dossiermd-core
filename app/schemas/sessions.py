"""Future rotating-session contracts; prepare routes retain their existing JWT pairs."""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, RootModel, StrictInt
from pydantic.json_schema import models_json_schema


def _canonical_request_id(value: str) -> str:
    decoded = base64.urlsafe_b64decode(value + "=")
    if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).decode().rstrip("=") != value:
        raise ValueError("request_id must be canonical base64url for 32 bytes")
    return value


RequestId = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9_-]{43}$"), AfterValidator(_canonical_request_id)
]


class SessionRefusalDetail(BaseModel):
    """Machine-readable refusal emitted by session_refused."""

    code: str = Field(description="Session refusal code used by installed clients.")
    message: str = Field(description="User-facing session refusal message.")


class SessionRefusalOut(BaseModel):
    detail: SessionRefusalDetail = Field(description="Structured session refusal.")


class NativeSessionOut(BaseModel):
    """Native session result; refresh is opaque and stored only by the native adapter."""

    transport: Literal["native"] = Field(default="native", description="Native bearer transport.")
    access_token: str = Field(description="Short-lived bearer access JWT.", repr=False)
    refresh_token: str = Field(
        description="Opaque refresh credential for native secure storage.", repr=False
    )
    token_type: Literal["bearer"] = Field(
        default="bearer", description="Access authorization scheme."
    )
    session_id: UUID = Field(
        description="Identifier of this login's rotating session chain.", repr=False
    )
    refresh_generation: int = Field(
        ge=0,
        description="Current refresh generation within this session chain.",
        json_schema_extra={"format": "int64"},
    )
    session_expires_at: datetime = Field(description="Immutable absolute expiry of this login.")
    idle_expires_at: datetime = Field(
        description="Current idle expiry, capped by the absolute expiry."
    )


class BrowserSessionOut(BaseModel):
    """Browser session result; refresh authority is delivered only by the cookie adapter."""

    transport: Literal["browser"] = Field(
        default="browser", description="Browser cookie refresh transport."
    )
    access_token: str = Field(description="Short-lived bearer access JWT.", repr=False)
    token_type: Literal["bearer"] = Field(
        default="bearer", description="Access authorization scheme."
    )
    session_id: UUID = Field(
        description="Identifier of this login's rotating session chain.", repr=False
    )
    refresh_generation: int = Field(
        ge=0,
        description="Current refresh generation within this session chain.",
        json_schema_extra={"format": "int64"},
    )
    session_expires_at: datetime = Field(description="Immutable absolute expiry of this login.")
    idle_expires_at: datetime = Field(
        description="Current idle expiry, capped by the absolute expiry."
    )


CHANGE_ID_SENT = (
    "Fresh random ID of this attempt, stored by the client before it sends the change. "
    "A refresh carrying it recovers the new session if this answer is lost."
)
CHANGE_ID_RECOVERS = (
    "ID of a session-replacing change whose answer this client never got, once the client has "
    "given that request up. Returns the session that change issued; if the change has not "
    "committed, it never will."
)


class NativeRefreshRequest(BaseModel):
    """One persisted native refresh flight."""

    refresh_token: str = Field(
        description="Opaque refresh credential presented by the native adapter.", repr=False
    )
    request_id: RequestId = Field(
        description="Persisted operation ID: canonical unpadded base64url of 32 random bytes.",
        repr=False,
    )
    change_id: RequestId | None = Field(default=None, description=CHANGE_ID_RECOVERS, repr=False)


class BrowserRefreshRequest(BaseModel):
    """One persisted browser refresh flight; never carries a refresh credential."""

    model_config = ConfigDict(extra="forbid")
    request_id: RequestId = Field(
        description="Persisted operation ID: canonical unpadded base64url of 32 random bytes.",
        repr=False,
    )
    change_id: RequestId | None = Field(default=None, description=CHANGE_ID_RECOVERS, repr=False)


Epoch = Annotated[StrictInt, Field(ge=0, json_schema_extra={"format": "int64"})]


class BrowserContextRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["read"] = Field(description="Read or initialise the browser context.")


class BrowserContextBegin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["begin_signin"] = Field(description="Reserve a new sign-in epoch.")
    expected_epoch: Epoch = Field(description="Last observed context epoch.")
    operation_id: RequestId = Field(
        description="Durable non-secret sign-in operation ID.", repr=False
    )


BrowserContextRequest = Annotated[
    BrowserContextRead | BrowserContextBegin, Field(discriminator="action")
]


class BrowserContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context_id: UUID = Field(description="Non-authorising context identifier.")
    epoch: Epoch = Field(description="Current context fence.")


class BrowserLogoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context_id: UUID = Field(description="Context being signed out.")
    target_epoch: Epoch = Field(description="Last epoch this logout may retire.")
    operation_id: RequestId = Field(
        description="Durable non-secret logout operation ID.", repr=False
    )


class NativeLogoutRequest(BaseModel):
    """Native sign-out of the calling install. The refresh credential alone suffices, even a
    consumed ancestor or after access expiry; it grants revocation only."""

    model_config = ConfigDict(extra="forbid")
    refresh_token: str | None = Field(
        default=None,
        description="This install's current or earlier refresh credential.",
        repr=False,
    )


class BrowserLegacyExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    legacy_refresh_token: str = Field(
        description="Historical signed patient refresh token.", repr=False
    )
    request_id: RequestId = Field(
        description="Durable non-secret migration operation ID.", repr=False
    )


class SessionErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(description="Stable session refusal code.")
    message: str = Field(description="Fixed user-facing refusal message.")


class SessionErrorOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    detail: SessionErrorDetail = Field(description="Structured session refusal.")


SessionOut = Annotated[NativeSessionOut | BrowserSessionOut, Field(discriminator="transport")]


class TwofaChallengeOut(BaseModel):
    totp_required: Literal[True] = Field(default=True, description="A second factor is required.")
    challenge: str = Field(description="Short-lived factor challenge, never a session.", repr=False)


class PasskeyFactorChallengeOut(BaseModel):
    passkey_required: Literal[True] = Field(default=True, description="A passkey is required.")
    challenge: str = Field(description="Short-lived factor challenge, never a session.", repr=False)


class PasskeyFactorBeginRequest(BaseModel):
    challenge: str = Field(repr=False)


class PasskeyFactorOptionsOut(BaseModel):
    handle: str = Field(repr=False)
    options: dict[str, Any]


class PasskeyFactorCompleteRequest(BaseModel):
    challenge: str = Field(repr=False)
    handle: str = Field(repr=False)
    credential: dict[str, Any] = Field(repr=False)


class BrowserRegisterResponse(BrowserSessionOut):
    recovery_code: str = Field(
        description="One-time recovery phrase; initiating tab only.", repr=False
    )
    recovery_message: str = Field(description="Instructions for keeping the recovery phrase.")


class NativeRegisterResponse(NativeSessionOut):
    recovery_code: str = Field(description="One-time recovery phrase.", repr=False)
    recovery_message: str = Field(description="Instructions for keeping the recovery phrase.")


class BrowserInvitationAcceptedOut(BrowserSessionOut):
    kind: Literal["accepted"] = Field(
        default="accepted", description="Existing-account invitation accepted."
    )


class NativeInvitationAcceptedOut(NativeSessionOut):
    kind: Literal["accepted"] = Field(
        default="accepted", description="Existing-account invitation accepted."
    )


class BrowserInvitationGraduatedOut(BrowserRegisterResponse):
    kind: Literal["graduated"] = Field(
        default="graduated", description="New account created from invitation."
    )


class NativeInvitationGraduatedOut(NativeRegisterResponse):
    kind: Literal["graduated"] = Field(
        default="graduated", description="New account created from invitation."
    )


class NativeInvitationVerifiedOut(
    RootModel[
        Annotated[
            NativeInvitationAcceptedOut | NativeInvitationGraduatedOut, Field(discriminator="kind")
        ]
    ]
):
    pass


class BrowserInvitationVerifiedOut(
    RootModel[
        Annotated[
            BrowserInvitationAcceptedOut | BrowserInvitationGraduatedOut,
            Field(discriminator="kind"),
        ]
    ]
):
    pass


class SessionInvitationVerifiedOut(
    RootModel[
        Annotated[
            NativeInvitationVerifiedOut | BrowserInvitationVerifiedOut,
            Field(discriminator="transport"),
        ]
    ]
):
    pass


class EmailNonIssuingOut(BaseModel):
    purpose: Literal["change", "verify"] = Field(
        description="Address confirmation only; no session."
    )
    email: str = Field(description="Confirmed email address.")


class BrowserSignupLinkOut(BrowserRegisterResponse):
    purpose: Literal["signup"] = Field(default="signup", description="Signup link completed.")
    email: str = Field(description="Confirmed email address.")


class NativeSignupLinkOut(NativeRegisterResponse):
    purpose: Literal["signup"] = Field(default="signup", description="Signup link completed.")
    email: str = Field(description="Confirmed email address.")


class LegacySessionErrorOut(BaseModel):
    """Prepare's fixed string refusals remain a valid compatibility branch."""

    detail: str = Field(description="Existing native prepare refusal message.")


class SessionValidationItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    loc: list[str | int] = Field(description="Invalid request field location.")
    msg: str = Field(description="Request validation message.")
    type: str = Field(description="Validation error type.")


class LegacySessionValidationOut(BaseModel):
    detail: list[SessionValidationItem] = Field(
        description="Existing native prepare validation errors, with inputs removed."
    )


SESSION_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {
        "model": (
            SessionErrorOut | LegacySessionValidationOut
            if code == 422
            else SessionErrorOut | LegacySessionErrorOut
            if code in (400, 401, 403)
            else SessionErrorOut
        ),
        "description": description,
    }
    for code, description in (
        (400, "Invalid browser transport, credentials or CSRF barrier."),
        (401, "Refresh authority invalid, revoked, device revoked or expired."),
        (403, "Existing authentication or demo write policy refused the request."),
        (409, "Context or acknowledged refresh operation superseded."),
        (422, "Request validation failed."),
        (426, "Reload the browser to use the supported session transport."),
        (429, "Admission limit reached; retry after the indicated interval."),
        (503, "Session or admission service unavailable; retry after the indicated interval."),
    )
}


def register_session_schemas(schema: dict[str, Any]) -> None:
    """Merge dormant DTOs into the real app contract without adding issuing routes."""
    _, generated = models_json_schema(
        [
            (model, "validation")
            for model in (
                NativeSessionOut,
                BrowserSessionOut,
                BrowserContextRead,
                BrowserContextBegin,
                BrowserContextOut,
                BrowserLogoutRequest,
                BrowserLegacyExchangeRequest,
                SessionErrorOut,
                TwofaChallengeOut,
                BrowserRegisterResponse,
                NativeRegisterResponse,
                SessionInvitationVerifiedOut,
                BrowserSignupLinkOut,
                NativeSignupLinkOut,
                EmailNonIssuingOut,
            )
        ],
        ref_template="#/components/schemas/{model}",
    )
    definitions = generated["$defs"]
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    for name, definition in definitions.items():
        if name in schemas and schemas[name] != definition:
            raise ValueError(f"Conflicting session schema: {name}")
    schemas.update(definitions)
