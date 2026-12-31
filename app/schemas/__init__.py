"""Pydantic request/response models."""

from __future__ import annotations

import base64
import datetime
import enum
import json
import unicodedata
import uuid
from typing import Annotated, Any, Literal, Self, cast, get_args

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from app.schemas.measurement_reference import (
    MeasurementBatchRejectionOut,
    MeasurementValidationErrorOut,
)
from app.schemas.measurement_summary import SeriesSummaryOut
from app.schemas.measurement_window import MeasurementWindowOut
from app.schemas.sessions import CHANGE_ID_SENT, RequestId
from app.schemas.sessions import BrowserContextBegin as BrowserContextBegin
from app.schemas.sessions import BrowserContextOut as BrowserContextOut
from app.schemas.sessions import BrowserContextRead as BrowserContextRead
from app.schemas.sessions import BrowserLogoutRequest as BrowserLogoutRequest
from app.schemas.sessions import (
    BrowserRefreshRequest as BrowserRefreshRequest,
)
from app.schemas.sessions import BrowserRegisterResponse as BrowserRegisterResponse
from app.schemas.sessions import (
    BrowserSessionOut as BrowserSessionOut,
)
from app.schemas.sessions import (
    NativeRefreshRequest as NativeRefreshRequest,
)
from app.schemas.sessions import NativeRegisterResponse as NativeRegisterResponse
from app.schemas.sessions import (
    NativeSessionOut as NativeSessionOut,
)
from app.schemas.sessions import SessionErrorDetail as SessionErrorDetail
from app.schemas.sessions import SessionErrorOut as SessionErrorOut
from app.schemas.sessions import SessionOut as SessionOut
from app.schemas.sessions import TwofaChallengeOut as TwofaChallengeOut
from app.services.clinical_text import PROTOCOL_TEXT_MAX, ClinicalText
from app.services.hubs.screening import SCREENINGS
from parser_runner.clinical_types import RoutePoint as RoutePoint


# Email normalised to lowercase (the local part too) so register/login/reset/invite
# all agree on identity — EmailStr only lowercases the domain. Use for INPUT schemas
# that look up or create accounts.
def normalize_email(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip()).lower()


NormalizedEmail = Annotated[EmailStr, AfterValidator(normalize_email)]


def _require_http_url(v: str) -> str:
    """Reject non-http(s) URLs so a stored value can't become a javascript:/data:
    URL that executes when rendered into an <a href>."""
    t = v.strip()
    if t and not (t.lower().startswith("http://") or t.lower().startswith("https://")):
        raise ValueError("must be an http:// or https:// URL")
    return t


# A user-supplied URL constrained to http/https (for fields rendered as links).
SafeHttpUrl = Annotated[str, AfterValidator(_require_http_url)]

# A decimal in a REQUEST: a JSON number, whole or not, never text ("6.2") or true/false, so a
# client that sends what was typed is refused instead of stored. Response models keep ``float``.
RequestNumber = Annotated[float, Field(strict=True)]

from app.localization import is_valid_country, is_valid_timezone
from app.models.admin_user import AdminRole
from app.models.connection import ConnectionStatus
from app.models.document import DocumentType, ParseStatus, ScanStatus
from app.models.family import BiologicalSex, InvitationStatus, JournalVisibility, Role
from app.models.lab import ResultFlag
from app.models.measurement import MetricType, ObservationSource, SourceKind
from app.models.member_link import LinkStatus
from app.models.nutrition import FoodEntrySource
from app.models.record import InheritancePattern, RecordType
from app.models.relationship import RelationType
from app.models.schedule import EventStatus, EventType, RecurrenceUnit
from app.models.share import ShareStatus


def _require_country(v: str) -> str:
    """A REQUIRED ISO-3166 alpha-2 code, normalised to upper case.

    ``ProfileUpdate.country`` is the optional twin of this (where "" means "clear it");
    account creation demands a real code, so an empty value is a validation error here.
    """
    code = (v or "").strip().upper()
    if not is_valid_country(code):
        raise ValueError("unknown country code")
    return code


# A required, validated ISO-3166 alpha-2 country code. Use on INPUT schemas that must
# know where someone is — account creation and the availability policy.
CountryCode = Annotated[str, AfterValidator(_require_country)]


#: The one age threshold for holding a patient login. Every age statement, refusal and the
#: teen-handover nudge derive from it — never write the number into copy.
MINIMUM_ACCOUNT_AGE = 18

# The closed set of goals a user can tick at the end of the welcome wizard, in the fixed
# order they are stored and shown (`User.goals`). Twin: the clients' onboarding goal registry.
ONBOARDING_GOALS = ("condition", "family", "documents", "everyday")


def _require_non_null[T](value: T | None) -> T:
    # Defaults stay None for omitted PATCH fields; validators run only on sent values.
    if value is None:
        raise ValueError("This field cannot be null. Omit it to leave it unchanged.")
    return value


class ValidationErrorResponse(BaseModel):
    """JSON errors from service validation or request-field validation."""

    detail: str | list[MeasurementValidationErrorOut]


class CloudPrecedenceOut(BaseModel):
    code: Literal["cloud_precedence"]
    message: str


class CloudPrecedenceResponse(BaseModel):
    detail: CloudPrecedenceOut


class IdempotencyConflictResponse(BaseModel):
    detail: Literal["idempotency key already used for a different request"]


class AccountPolicyOut(BaseModel):
    """The account-creation policy shown before any new patient login is created."""

    model_config = ConfigDict(frozen=True)

    minimum_age: int
    terms_version: str
    privacy_version: str
    health_consent_version: str
    age_statement: str
    terms_statement: str
    health_consent_statement: str
    # Null when the operator has set no document: sign-up then shows no link.
    terms_url: str | None
    privacy_url: str | None
    # Null while anyone may sign up. Otherwise the sentence a sign-up form shows instead of
    # its fields: the server creates no account outside an invitation (DM_SIGNUP_MODE=invite).
    signup_closed_message: str | None = None


class AccountAcceptanceRequest(BaseModel):
    """Explicit confirmations of the policy displayed to a new account holder."""

    age_confirmed: StrictBool
    terms_accepted: StrictBool
    health_data_consent: StrictBool
    terms_version: str
    privacy_version: str
    health_consent_version: str
    # The signer's own IANA zone, so a stored birth date is judged on THEIR calendar day
    # (an 18th birthday in Auckland starts while UTC is still on the day before). Optional:
    # absent or unknown falls back to UTC.
    timezone: str | None = Field(
        default=None, max_length=64, description="IANA timezone, e.g. 'Europe/London'."
    )

    @field_validator("age_confirmed", "terms_accepted", "health_data_consent")
    @classmethod
    def require_confirmation(cls, value: bool, info: ValidationInfo) -> bool:
        if not value:
            messages = {
                "age_confirmed": (
                    f"You must confirm that you are {MINIMUM_ACCOUNT_AGE} or older "
                    "to create an account."
                ),
                "terms_accepted": "You must accept the Terms and acknowledge the Privacy Policy.",
                "health_data_consent": "You must explicitly consent to health data processing.",
            }
            raise ValueError(messages[cast(str, info.field_name)])
        return value


class ValidationIssue(BaseModel):
    loc: list[str | int]
    msg: str
    type: str
    ctx: dict[str, Any] | None = None


def canonical_owner_secret(value: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except (ValueError, TypeError):
        raise ValueError("Invalid proof format") from None
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise ValueError("Invalid proof format")
    return value


def normalize_signin_code(value: str) -> str:
    # Whole-input ASCII Crockford alphabet; no confusable substitutions.
    if not value.isascii():
        raise ValueError("Invalid sign-in code")
    code = value.upper().replace(" ", "").replace("-", "")
    if len(code) != 26 or any(c not in "0123456789ABCDEFGHJKMNPQRSTVWXYZ" for c in code):
        raise ValueError("Invalid sign-in code")
    if code[0] not in "01234567":
        raise ValueError("Invalid sign-in code")
    return code


OwnerSecret = Annotated[
    str, Field(min_length=43, max_length=43), AfterValidator(canonical_owner_secret)
]


class OwnerAdmissionRequest(BaseModel):
    """The grant a mailed sign-in code was exchanged for, with the nonce that asked for it. It
    replaces the account's wait, never the password or the second factor. Both or neither."""

    preauth_nonce: OwnerSecret | None = Field(default=None, repr=False)
    attempt_grant: OwnerSecret | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def paired_owner_admission(self):
        if (self.preauth_nonce is None) != (self.attempt_grant is None):
            raise ValueError("Supply both owner proof fields")
        return self


class OwnerProofRequest(OwnerAdmissionRequest):
    # Zero-knowledge accounts prove the current password without sending it: the ceremony
    # from ``POST /auth/opaque/reauth/start`` and its KE3, in place of the password field
    # (send that field empty or omit it). Both fields or neither.
    opaque_ceremony_id: str | None = Field(
        default=None, min_length=16, max_length=64, pattern=r"^[A-Za-z0-9]+$", repr=False
    )
    opaque_ke3: str | None = Field(default=None, min_length=43, max_length=44, repr=False)

    @model_validator(mode="after")
    def paired_owner_proof(self):
        if (self.opaque_ceremony_id is None) != (self.opaque_ke3 is None):
            raise ValueError("Supply both OPAQUE proof fields")
        return self


class PasskeyReauthRequest(OwnerProofRequest):
    """A passkey assertion that rides a re-auth body (``POST /auth/step-up/passkey/begin``,
    purpose ``reauth``). On an account whose only second factor is a passkey, the routes that
    reveal a recovery phrase or erase data require it with the password, as a TOTP code is
    required on a TOTP account: a fresh phrase resets the password and deletes every
    passkey. Both fields or neither; an empty handle is refused."""

    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    passkey_assertion: dict[str, Any] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def paired_passkey_proof(self):
        if (self.passkey_handle is None) != (self.passkey_assertion is None):
            raise ValueError("Supply both passkey proof fields")
        if (
            self.passkey_assertion is not None
            and len(json.dumps(self.passkey_assertion).encode()) > 65536
        ):
            raise ValueError("Passkey proof is too large.")
        return self


class SigninLinkRequest(BaseModel):
    email: NormalizedEmail


class SigninLinkExchangeRequest(BaseModel):
    """The pasted sign-in code. A mailed link opens through ``POST /capabilities/open``
    and ``/capabilities/signin/exchange``."""

    email: NormalizedEmail
    code: str = Field(min_length=1, max_length=64, repr=False)
    preauth_nonce: OwnerSecret = Field(repr=False)
    stage: Literal["primary", "reauth"]

    @model_validator(mode="after")
    def one_alias(self):
        self.code = normalize_signin_code(self.code)
        return self


class AttemptGrantOut(BaseModel):
    attempt_grant: OwnerSecret = Field(repr=False)
    expires_in: Literal[300] = 300


class TwoFASetupRequest(OwnerProofRequest):
    """Needs the current password. A setup writes only a pending secret, valid for ten minutes."""

    current_password: str | None = Field(default=None, repr=False)
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)


class TwoFASetupResponse(BaseModel):
    secret: str  # base32, to type into an authenticator if QR can't be scanned
    uri: str  # otpauth:// provisioning URI (render as QR)


class TwoFACodeRequest(OwnerProofRequest):
    current_password: str | None = Field(default=None, repr=False)
    # A 6-digit TOTP, or a recovery code (128-bit → 35 chars incl. dashes; legacy 9-char
    # codes still accepted).
    code: str = Field(min_length=4, max_length=64)
    change_id: RequestId | None = Field(default=None, description=CHANGE_ID_SENT, repr=False)


class TwoFAEnableRequest(TwoFACodeRequest):
    current_password: str


class PasskeyRegisterBeginRequest(OwnerProofRequest):
    current_password: str
    totp_code: str | None = Field(default=None, min_length=4, max_length=64)
    # On an account whose second factor is a passkey, a user-verifying
    # assertion from ``POST /auth/step-up/passkey/begin`` (purpose ``reauth``) goes with the
    # password, as a TOTP code does on a TOTP account. Both fields or neither.
    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    passkey_assertion: dict[str, Any] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def paired_passkey_proof(self):
        if (self.passkey_handle is None) != (self.passkey_assertion is None):
            raise ValueError("Supply both passkey proof fields")
        if (
            self.passkey_assertion is not None
            and len(json.dumps(self.passkey_assertion).encode()) > 65536
        ):
            raise ValueError("Passkey proof is too large.")
        return self


class KeysReleasedOut(BaseModel):
    family_id: uuid.UUID
    released_at: datetime.datetime
    # This login can open all of the family's keys, as the key change needs. One that came back
    # through a 72-hour recovery has no private keys.
    can_change: bool


class ResetHoldCancelOut(BaseModel):
    """``keys_released``: a 72-hour recovery had already given its device the family keys, so
    this cancel stopped only the reset they were for."""

    keys_released: bool


class ResetHoldCancelRequest(OwnerProofRequest):
    """Cancelling a held reset needs a proof older than the hold: the
    current password, or a passkey added before the reset was requested."""

    current_password: str | None = Field(default=None, min_length=1, max_length=1024, repr=False)
    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    passkey_assertion: dict[str, Any] | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def one_proof(self):
        passkey = self.passkey_handle is not None and self.passkey_assertion is not None
        if (self.passkey_handle is None) != (self.passkey_assertion is None):
            raise ValueError("Supply both passkey proof fields")
        if self.opaque_ceremony_id is not None:
            if self.current_password is not None or passkey:
                raise ValueError("Supply a password or a passkey proof.")
        elif (self.current_password is not None) == passkey:
            raise ValueError("Supply a password or a passkey proof.")
        if (
            self.passkey_assertion is not None
            and len(json.dumps(self.passkey_assertion).encode()) > 65536
        ):
            raise ValueError("Passkey proof is too large.")
        return self


class TwoFAEnableResponse(BaseModel):
    recovery_codes: list[str]  # shown once — store somewhere safe
    recovery_generation: uuid.UUID
    session: SessionOut | None = Field(
        default=None,
        description=(
            "The caller's replacement session; publish it before showing the codes. Always "
            "sent: the change retired every earlier session."
        ),
    )


class TwoFADisableResponse(BaseModel):
    session: SessionOut = Field(
        description="The caller's replacement session; every earlier session was retired."
    )


class TwoFARecoveryAcknowledgeRequest(BaseModel):
    recovery_generation: uuid.UUID
    saved: Literal[True]

    @field_validator("saved", mode="before")
    @classmethod
    def saved_is_true(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("saved must be true")
        return value


class RecoveryCodesReplacedError(BaseModel):
    detail: Literal["recovery_codes_replaced"]


class TwoFAVerifyRequest(OwnerProofRequest):
    challenge: str
    code: str = Field(min_length=4, max_length=64)  # TOTP or recovery code (see TwoFACodeRequest)


class TwoFAStatus(BaseModel):
    enabled: bool
    recovery_acknowledged: bool
    recovery_codes_remaining: int
    # The confirm prompt offers a passkey only to an account that has one.
    has_passkey: bool


class DeviceOut(BaseModel):
    """A signed-in device (session) on the Settings → Security devices list.

    ``current`` marks the device the presented token belongs to; ``last_ip`` is the
    address seen at the last token issuance (not per-request), shown so an unfamiliar
    entry is recognisable."""

    id: uuid.UUID
    label: str
    platform: str | None = None
    created_at: datetime.datetime
    last_seen_at: datetime.datetime
    last_ip: str | None = None
    ip_source: Literal["direct", "caddy", "app_platform", "unavailable"] | None = None
    os_name: str | None = None
    browser_name: str | None = None
    current: bool = False


class SSETicket(BaseModel):
    """A one-use, opaque credential for opening the SSE event stream once — see
    ``POST /events/ticket`` and ``GET /events?ticket=``. 43 base64url characters (32 random
    bytes); the server stores only its hash and admits it once within 60 seconds."""

    ticket: str = Field(repr=False, min_length=43, max_length=43, pattern="^[A-Za-z0-9_-]{43}$")


RECOVERY_MESSAGE = (
    "Save this recovery phrase somewhere safe. It is your last-resort key: it restores "
    "your family's data from a backup or onto a new server, and unlocks your account if "
    "you ever lose access to BOTH your password and your email. (A forgotten password "
    "alone is recovered by email reset — no data lost.) We cannot show this phrase again "
    "or recover it for you."
)


class VerificationSentOut(BaseModel):
    """A code + link was sent IF the request can proceed. Deliberately identical whether or
    not the address already has an account: no existence oracle."""

    status: Literal["verification_sent"] = "verification_sent"


class ChangeEmailStartOut(VerificationSentOut):
    pending_email: EmailStr


class ResendSignupRequest(BaseModel):
    email: NormalizedEmail


class ConfirmEmailRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class RefreshRequest(BaseModel):
    refresh_token: str


class OpaqueRebindRequest(BaseModel):
    """The login record rebuilt on the device under the NEW address, for an account whose
    password is never sent: the address is part of what the record proves, so it changes
    with it. Built from the current password and the next-version OPRF evaluation that
    ``POST /auth/opaque/reauth/start`` returns when it is sent a ``blinded_element``. The key
    pair stays; its private keys (and the journal key) are wrapped again under the new
    password-derived key, as in a password change."""

    model_config = ConfigDict(extra="forbid")

    cred_version: int = Field(ge=2)
    opaque_record: str = Field(max_length=300)
    wrapped_user_keys: str = Field(max_length=200)
    wrapped_vk_journal: str | None = Field(default=None, max_length=200)


class ChangeEmailRequest(PasskeyReauthRequest):
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)
    new_email: NormalizedEmail
    current_password: str
    # Required on an account whose password is never sent (else 409 opaque_rebind_required).
    opaque_rebind: OpaqueRebindRequest | None = None

    @model_validator(mode="before")
    @classmethod
    def rebind_names_the_stored_address(cls, data: Any) -> Any:
        # The rebound record is built for the address as sent, trimmed and lowercased; one
        # that normalising would change could never sign in again, so it is refused here.
        if isinstance(data, dict) and data.get("opaque_rebind") is not None:
            raw = data.get("new_email")
            if isinstance(raw, str):
                try:
                    stored = TypeAdapter(NormalizedEmail).validate_python(raw)
                except ValidationError:
                    return data  # the field's own error says what is wrong
                if stored != raw.strip().lower():
                    raise ValueError(f"Type the new address as it will be saved: {stored}")
        return data


class RequestResetRequest(BaseModel):
    email: NormalizedEmail
    prior_mail_token: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)
    prior_signin_code: str | None = Field(default=None, min_length=1, max_length=64, repr=False)

    @model_validator(mode="after")
    def one_evidence_alias(self):
        if self.prior_mail_token is not None and self.prior_signin_code is not None:
            raise ValueError("Supply only one prior mail proof")
        if self.prior_mail_token is not None and len(self.prior_mail_token.encode()) > 4096:
            raise ValueError("Prior mail proof is too large")
        return self


class AccountRescueRequest(BaseModel):
    token: str = Field(repr=False)


class RescueSharesEndedOut(BaseModel):
    """What a rescue ended that the account handed outward since the alert link was mailed: counts
    only, never a name, address or record."""

    document_links: int = 0
    report_links: int = 0
    intake_links: int = 0
    connection_codes: int = 0
    connection_requests: int = 0
    claim_grants: int = 0
    invitations: int = 0
    schedules_paused: int = 0
    emergency_grants: int = 0
    emergency_requests: int = 0
    # Left in place for the owner to review (a real relative may have joined): logins that joined
    # through invitations this login sent since the alert, and connections it requested or
    # accepted since then that are now accepted.
    members_joined: int = 0
    connections_made: int = 0
    # True when a step could not finish: some of them may still work.
    incomplete: bool = False


class AccountRescueOut(BaseModel):
    outcome: Literal["email_restored", "account_secured", "reset_cancelled", "keys_released"]
    # ``keys_released``: a reset was cancelled, but its recovery had already released the keys.
    # Absent for these two: that link only cancels a waiting reset.
    shares_ended: RescueSharesEndedOut | None = None


_ACCEPT_NO_OWNER = (
    "Confirms leaving the family without an owner, when nobody left can become one. "
    "Without it that departure is refused with 409 `no_owner_left`."
)


class SharedFamilyChoice(BaseModel):
    family_id: uuid.UUID
    stays: Literal["everything", "placeholder", "placeholder_hereditary", "nothing"]
    new_owner_user_id: uuid.UUID | None = None
    accept_no_owner: bool = Field(default=False, description=_ACCEPT_NO_OWNER)


class OwnerCandidate(BaseModel):
    user_id: uuid.UUID
    display_name: str
    pending_role: Role | None = None


class ClosePreviewFamily(BaseModel):
    family_id: uuid.UUID
    name: str
    members: int
    records: int
    documents: int


class ClosePreviewShared(BaseModel):
    family_id: uuid.UUID
    name: str
    is_last_owner: bool
    # The caller is the only active owner and nobody left can take over yet.
    left_without_owner: bool = False
    candidates: list[OwnerCandidate]


class ClosePreviewOut(BaseModel):
    erase: list[ClosePreviewFamily]
    shared: list[ClosePreviewShared]


class CloseAccountRequest(PasskeyReauthRequest):
    confirm: bool = Field(description="Must be true to proceed.")
    shared_data: Literal["revoke", "keep"] = Field(
        default="revoke",
        description="'revoke': take back everything you shared with relatives. "
        "'keep': leave already-shared copies in place for them.",
    )
    shared_families: list[SharedFamilyChoice] | None = None
    # Missing choices retain everything for older clients, but never skip reauthentication.
    password: str | None = Field(
        default=None,
        description=(
            "Required for every account closure; omitted credentials return password_required."
        ),
    )
    totp_code: str | None = Field(default=None)


class CloseAccountErrorOut(BaseModel):
    detail: str


class CloseAccountMembershipChanged(BaseModel):
    code: Literal["membership_changed"]
    message: Literal["Your families changed while closing. Please try again."]


class CloseAccountConflictOut(BaseModel):
    detail: (
        CloseAccountMembershipChanged
        | Literal[
            "reauthentication_required: confirm this action again",
            "erasure already requested",
            "no_owner_left",
        ]
    )


class CloseAccountValidationErrorOut(BaseModel):
    detail: str | list[dict[str, Any]]


class CloseAccountResponse(BaseModel):
    closed: bool
    shared_data: Literal["revoke", "keep"]
    shares_revoked: int
    families_erased: int = 0
    request_id: uuid.UUID


class FamilyErasePreviewOut(BaseModel):
    """Tier-0 counts only — what a whole-family erase would remove."""

    members: int
    logins_affected: int
    records: int
    documents: int
    shares_revoked: int


class FamilyEraseRequest(PasskeyReauthRequest):
    password: str
    totp_code: str | None = Field(default=None)
    confirm: str = Field(
        description="Must be the literal string 'DELETE' — a deliberate typed confirmation, "
        "not a checkbox, for an action that cannot be undone. A mismatch is a 400, "
        "not a validation error, so the client can show it inline."
    )


class FamilyEraseOut(BaseModel):
    erased: Literal[True] = True
    request_id: uuid.UUID
    # Set when the erasing owner had no other family left afterwards: a fresh, empty
    # personal unit was created for them in the same transaction (K20 "no family-less
    # accounts") — the client can switch straight to it without a re-login. Its
    # recovery phrase is NOT surfaced here; Settings → Security → reissue covers it.
    new_family_id: uuid.UUID | None = Field(default=None)


class ErasureAcceptedOut(BaseModel):
    request_id: uuid.UUID


class ErasureRequestOut(BaseModel):
    id: uuid.UUID
    scope: Literal["family", "person", "login"]
    status: Literal["accepted", "running", "retrying", "completed", "stuck"]
    accepted_at: datetime.datetime
    completed_at: datetime.datetime | None


class LeaveFamilyRequest(PasskeyReauthRequest):
    stays: Literal["everything", "placeholder", "placeholder_hereditary", "nothing"]
    take_copy: bool = False
    new_owner_user_id: uuid.UUID | None = None
    accept_no_owner: bool = Field(default=False, description=_ACCEPT_NO_OWNER)
    password: str
    totp_code: str | None = None


class MemberDeleteRequest(PasskeyReauthRequest):
    """Re-auth for deleting a person: the same fields as leave."""

    password: str | None = Field(default=None, repr=False)
    totp_code: str | None = Field(default=None, repr=False)


class LeaveFamilyOut(BaseModel):
    request_id: uuid.UUID | None
    copy_family_id: uuid.UUID | None = None
    recovery_code: str | None = None
    new_family_id: uuid.UUID | None = None


class RecoveryNotice(BaseModel):
    recovery_code: str
    recovery_message: str = (
        "Save this recovery phrase somewhere safe. It is your last-resort key for restoring "
        "this unit's data from a backup or onto a new server. We cannot show it again."
    )


class RecoveryReissueRequest(PasskeyReauthRequest):
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)
    """Re-auth for reissuing a unit's recovery phrase: the caller's current password."""

    password: str


class RecoveryReissueOut(BaseModel):
    """Returned once — the fresh recovery phrase. The previous phrase is invalid."""

    recovery_phrase: str


class RecoveryWrapOut(BaseModel):
    """A family's recovery wrap (base64url), for checking a phrase on the device, with the
    family's published vault key (base64url) the opened bundle must match."""

    recovery_wrapped: str
    pub_vault: str | None = None


class UnitCreate(PasskeyReauthRequest):
    name: str = Field(
        min_length=1, max_length=200, description="e.g. 'The Marshalls' or 'Mum & Dad'."
    )
    # A new unit reveals its recovery phrase, a password-reset credential for the caller,
    # so creating one needs the same re-auth as leave.
    password: str | None = Field(default=None, repr=False)
    totp_code: str | None = Field(default=None, repr=False)


class TaxonomySystem(str, enum.Enum):
    icd10 = "icd10"
    snomed = "snomed"
    loinc = "loinc"
    none = "none"


class NutritionUnits(str, enum.Enum):
    metric = "metric"
    imperial = "imperial"


class UnitUpdate(BaseModel):
    """Update a unit's settings. All fields optional; only provided ones change."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    preferred_taxonomy: TaxonomySystem | None = None
    default_private: bool | None = None
    nutrition_units: NutritionUnits | None = None
    hide_past_reminders: bool | None = None
    caregiver_digest_enabled: bool | None = None
    digest_email_enabled: bool | None = None


class UnitOut(BaseModel):
    """A family unit as seen by a member, including that member's role."""

    id: uuid.UUID
    name: str
    is_personal: bool
    role: Role
    pending_role: Role | None = None


class AuditErrorOut(BaseModel):
    detail: str


class AuditValidationErrorOut(BaseModel):
    detail: list[ValidationIssue]


class AuditEntryOut(BaseModel):
    """Safe audit projection: UUID resource and server-owned reason; actor label is realm-scoped."""

    id: uuid.UUID
    created_at: datetime.datetime
    actor_type: str  # user | admin | worker | system
    actor_label: str  # authorized family attribution; generic account class in operator feeds
    action: str
    resource: str | None
    reason: str | None


class ExportRequest(BaseModel):
    """Ask for an async export build. Import uses a multipart upload, not this."""

    kind: Literal["archive", "backup"]


class ArchiveImportResult(BaseModel):
    """What a portable-archive import produced. ``suggested_self_member_id`` is the imported
    person the archive marked as its exporter's own "self" (when exactly one) — the client
    offers it as "is this you?" and confirms via POST .../members/{id}/claim-self. Everyone is
    imported as a managed person; nothing is claimed automatically."""

    counts: dict[str, int]
    created_member_ids: list[uuid.UUID] = []
    suggested_self_member_id: uuid.UUID | None = None


class ExportJobOut(BaseModel):
    """An async archive/backup/import job's status (see app/models/export_job.py)."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: str  # archive | backup | import
    status: str  # pending | running | ready | failed | expired
    filename: str | None = None
    byte_size: int | None = None
    # Import counts, flat {resource: n} — mobile clients decode it as a plain map, so the
    # import's other results ride alongside it rather than nesting inside it.
    result: dict[str, Any] | None = None
    suggested_self_member_id: uuid.UUID | None = None
    created_member_ids: list[uuid.UUID] | None = None
    error: str | None = None
    created_at: datetime.datetime
    expires_at: datetime.datetime | None = None


class PlanFeatureOut(BaseModel):
    key: str
    label: str


class UsagePlanSummaryOut(BaseModel):
    mode: Literal["early_access", "self_hosted", "billing"]
    display_name: str
    included_features: list[PlanFeatureOut]
    excluded_features: list[PlanFeatureOut]
    upgrade_available: bool
    manage_available: bool


class UploadLimitsOut(BaseModel):
    """What the server accepts in one document or scan upload."""

    file_bytes: int
    total_bytes: int  # every file of one scan/folder upload together
    files: int


class UsageOut(BaseModel):
    """A unit's quota usage and coding preference (Settings → plan & usage)."""

    members_used: int
    member_seats: int | None  # None == unlimited
    users_used: int = 0  # login accounts (memberships) in this unit
    user_seats: int | None = None  # None == unlimited
    storage_used_bytes: int
    storage_quota_bytes: int | None  # None == unlimited
    upload_limits: UploadLimitsOut
    preferred_taxonomy: TaxonomySystem
    default_private: bool = False
    nutrition_units: NutritionUnits = NutritionUnits.metric
    hide_past_reminders: bool = True
    caregiver_digest_enabled: bool = False
    digest_email_enabled: bool = False
    # Whether importing a whole archive back into a unit is available to THIS caller: the
    # composed value of the instance master switch (``DM_ARCHIVE_IMPORT_ENABLED``, off by
    # default at launch) AND the ``archive_import`` operator flag resolved for this user
    # (app/services/archive_import.py). Clients hide the "Import an archive" UI when false;
    # export/download is unaffected.
    archive_import_enabled: bool = False
    plan_summary: UsagePlanSummaryOut | None = None
    # --- Billing summary — populated only when the instance has
    # billing enabled (hosted SaaS); self-host always sees the defaults below.
    billing_enabled: bool = False
    plan: str | None = None  # "free"|"personal"|"family" (legacy "premium"); None = billing off
    plan_status: str | None = None  # none|trialing|active|past_due|canceled|…
    trial_ends_at: datetime.datetime | None = None
    current_period_end: datetime.datetime | None = None
    cancel_at_period_end: bool = False


class UnitCreated(UnitOut, RecoveryNotice):
    """Returned when a new unit is created — carries the one-time recovery code."""


class MoveOutRequest(PasskeyReauthRequest):
    """Move a grown/claimed login member out into their own new family, with their data."""

    # The new family's recovery phrase is shown to the caller, so moving out needs the same
    # re-auth as leave.
    password: str | None = Field(default=None, repr=False)
    totp_code: str | None = Field(default=None, repr=False)

    create_connection: bool = Field(
        default=True,
        description="Send a pending connection request and person suggestion between the old "
        "and new family. The other family must accept and confirm before sharing starts.",
    )
    retention: Literal["full_copy", "placeholder", "placeholder_hereditary"] = Field(
        default="full_copy",
        description="What the OLD family keeps. 'full_copy' (default) leaves their whole "
        "history behind as well as moving it; 'placeholder' leaves only the person "
        "(demographics, photo, relationships) and removes their medical data from the old "
        "family; 'placeholder_hereditary' is the same but keeps records flagged hereditary, "
        "so the family's genetic history survives. Omitted by older clients = full_copy.",
    )


class MoveOutResult(BaseModel):
    """The outcome of a generational move-out. ``recovery_phrase`` is shown ONCE.

    The old-family purge is asynchronous; its counts live on the erasure request.
    """

    new_family_id: uuid.UUID
    recovery_phrase: str
    connection_id: uuid.UUID | None = None
    imported_counts: dict[str, int] | None = None
    purged_counts: dict[str, int] = Field(default_factory=dict)


TemperatureUnit = Literal["c", "f"]
UnitSystem = Literal["metric", "imperial"]
DateStyle = Literal["auto", "dmy", "mdy", "ymd", "long"]
TimeStyle = Literal["auto", "h12", "h24"]


class ClientMinimumVersions(BaseModel):
    """The lowest supported version per client kind; null = no floor (ADR-0062)."""

    web: str | None = None
    android: str | None = None
    ios: str | None = None


class ClientPolicyOut(BaseModel):
    """Public (pre-auth) client policy: the operator's minimum versions, nothing else. It
    states what a client must be, never what the server is."""

    minimum_versions: ClientMinimumVersions


class InstanceInfoOut(BaseModel):
    """Public (pre-auth) instance info — EXACTLY this, nothing more, ever. It is an
    unauthenticated recon surface; never grow it with config/version details. True only
    when demo mode is enabled AND seeded."""

    demo_enabled: bool


class CountryAvailabilityCheckOut(BaseModel):
    """Public (pre-auth) answer to "can someone in this country sign up?".

    Deliberately NOT hung off ``/instance-info`` — that endpoint's docstring forbids
    growing it. This one answers a single caller-supplied country so the signup form can
    say so before the user fills the rest of it, and it publishes nothing an operator
    hasn't already chosen to state publicly. ``message`` is null when available.
    """

    country: str
    available: bool
    message: str | None = None


class MeResponse(BaseModel):
    id: uuid.UUID
    email: EmailStr
    # email_status: verified | unverified (verification on, not yet proven: show Verify) |
    # unchecked (verification off on this server: show nothing).
    email_status: Literal["verified", "unverified", "unchecked"]
    pending_email: EmailStr | None = None
    # When a held password reset takes effect; None with no hold waiting.
    reset_hold_release_at: datetime.datetime | None = None
    # What is waiting (``password_reset_hold.hold_kind``): "reset" (a new password at
    # ``reset_hold_release_at``), "recovery" (a 72-hour recovery that releases the family keys to
    # the device that asked, at ``reset_hold_release_at``), "recovery_ready" (that recovery has
    # released and its device can set a new password now; no release time). None: nothing.
    reset_hold_kind: Literal["reset", "recovery", "recovery_ready"] | None = None
    # TOTP on, or any passkey: false offers the second-factor prompt.
    mfa_enrolled: bool = False
    # Families the caller owns whose recovery phrase nobody holds: until an owner makes a new one
    # (``POST /units/{id}/recovery-phrase``) no phrase can reset a forgotten password there.
    recovery_phrase_needed: list[uuid.UUID] = []
    # Families the caller owns whose current keys a 72-hour recovery gave to a device: until an
    # owner changes the keys (``POST /families/{id}/key-change``) that device can keep a copy.
    keys_released: list[KeysReleasedOut] = []
    # Whether this instance really sends email (SMTP configured) rather than printing it to the
    # console. Lets a client say "we'll email" only where that is true, instead of hedging.
    email_configured: bool = True
    display_name: str
    is_superuser: bool = False
    is_demo: bool = False  # the shared read-only demo account
    country: str | None = None  # self-declared ISO-3166 alpha-2 (geo flag targeting)
    timezone: str | None = None  # preferred IANA timezone (account default for display)
    date_style: DateStyle | None = None  # null = legacy Automatic
    time_style: TimeStyle | None = None  # independently selected clock; null = Automatic
    temperature_unit: TemperatureUnit | None = None  # "c"|"f"; null = default °C
    # Preferred measurement unit system for logging body measurements; null = metric.
    unit_system: UnitSystem | None = None
    # Coarse weather location cell ("lat,lon" rounded ~0.5°) for the trigger-finder's
    # barometric-pressure feature; null = no weather. Never a precise home coordinate.
    location_cell: str | None = None
    # Feature keys the user hid from their own nav (personal preference, synced across
    # devices). The client shows a feature iff its operator flag is on AND its key is
    # not in this list; hiding never gates the backend.
    hidden_features: list[str] = []
    # Starred condition hubs (MedicalRecord ids) — the nav's per-user quick-access list,
    # synced across devices like hidden_features. Stale ids are dropped client-side.
    favorite_hubs: list[str] = []
    # First-run onboarding progress, synced across devices: {key: "done"|"skipped"} for the
    # app-level "welcome" wizard and per-page setup flows. Absent key = not started.
    onboarding: dict[str, str] = {}
    # What the user said they want from the app (welcome-wizard goal gate): a subset of
    # ONBOARDING_GOALS in that fixed order. Distinct from `onboarding` (done/skipped keys).
    goals: list[str] = []
    # When the user acknowledged the one-time "informational only, not medical advice" notice.
    # Null = not yet acknowledged → clients show a one-time blocking notice.
    disclaimer_acknowledged_at: datetime.datetime | None = None
    units: list[UnitOut]


class SecurityActivityOut(BaseModel):
    """One line of the caller's own account activity. ``ip`` and ``client`` are their own data
    here; the family and operator audit projections never carry them."""

    id: uuid.UUID
    at: datetime.datetime
    action: str
    ip: str | None = None
    client: str | None = None


class ProfileUpdate(BaseModel):
    """Patient self-service profile edits (Settings → profile)."""

    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    country: str | None = Field(
        default=None,
        max_length=2,
        description="ISO-3166 alpha-2, e.g. 'DE'. Empty string clears it.",
    )
    timezone: str | None = Field(
        default=None,
        max_length=64,
        description="IANA timezone, e.g. 'Europe/London'. Empty string clears it.",
    )
    temperature_unit: TemperatureUnit | None = Field(
        default=None, description="Preferred temperature unit: 'c' or 'f'."
    )
    date_style: DateStyle | None = None
    time_style: TimeStyle | None = None
    unit_system: UnitSystem | None = Field(
        default=None, description="Preferred measurement unit system: 'metric' or 'imperial'."
    )
    location_cell: str | None = Field(
        default=None,
        max_length=32,
        description="Coarse weather cell 'lat,lon' (rounded ~0.5°). Empty string clears it.",
    )
    hidden_features: list[str] | None = Field(
        default=None,
        description="Feature keys the user wants hidden from their own nav. Replaces the "
        "whole list; [] un-hides everything. Personal preference — does not gate the backend.",
    )
    favorite_hubs: list[str] | None = Field(
        default=None,
        description="Starred condition-hub record ids (the nav's quick-access list). "
        "Replaces the whole list; [] unstars everything.",
    )
    onboarding: dict[str, str] | None = Field(
        default=None,
        description="First-run onboarding progress to MERGE (not replace): "
        "{key: 'done'|'skipped'} for the 'welcome' wizard and per-page setup flows. "
        "Only merges the provided keys; other keys are left untouched.",
    )
    goals: list[str] | None = Field(
        default=None,
        description="What the user wants from the app: a subset of "
        "'condition', 'family', 'documents', 'everyday'. Replaces the whole list; [] clears "
        "it. Unknown ids are dropped; the result is deduped in that fixed order.",
    )
    acknowledge_disclaimer: bool | None = Field(
        default=None,
        description="Set true to record that the user accepted the one-time "
        "'informational only, not medical advice' notice (stamps the server time).",
    )

    @field_validator("country")
    @classmethod
    def _norm_country(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().upper()
        if not v:
            return None  # "" clears
        if not is_valid_country(v):
            raise ValueError("unknown country code")
        return v

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None  # "" clears
        if not is_valid_timezone(v):
            raise ValueError("unknown timezone")
        return v


class AdminStats(BaseModel):
    users: int
    active_users: int
    superusers: int
    admins: int = 0  # site-operator accounts (admin_users realm)
    feature_flags: int = 0
    members: int
    records: int
    documents: int
    storage_bytes: int
    measurements: int
    lab_panels: int
    events: int
    connections: int
    shares: int
    audit_events: int


class AdminApiUsagePoint(BaseModel):
    day: datetime.date
    requests: int
    errors: int


class AdminApiUsageOut(BaseModel):
    """Instance-wide public-API usage — backend hook for
    the operator console's API panel."""

    active_tokens: int
    points: list[AdminApiUsagePoint]


class AdminUserOut(BaseModel):
    id: uuid.UUID
    email: EmailStr
    display_name: str
    is_active: bool
    erasure_pending: bool
    email_verified: bool = False
    is_superuser: bool
    created_at: datetime.datetime


class FoodSourceStatusOut(BaseModel):
    """Admin-panel view of an external food-DB import/sync (Open Food Facts / USDA)."""

    model_config = ConfigDict(from_attributes=True)
    source: str
    status: str  # idle | running | ok | error
    schedule: str | None = None
    running_progress: int = 0
    total_items: int = 0  # live count currently in the catalog for this source
    last_import_at: datetime.datetime | None = None
    last_import_seen: int = 0
    last_import_imported: int = 0
    last_import_skipped: int = 0
    last_delta_at: datetime.datetime | None = None
    last_delta_imported: int = 0
    last_error: str | None = None
    # Release tracking (app/services/catalog_releases.py): the release the last import loaded,
    # the newest one published, and whether that is newer. The daily check fills these.
    imported_release: str | None = None
    latest_release: str | None = None
    latest_release_url: str | None = None  # loadable from the Import box, when known
    release_checked_at: datetime.datetime | None = None
    release_check_error: str | None = None
    update_available: bool = False


class FoodImportRequest(BaseModel):
    """Trigger a bulk food-DB import from the admin panel."""

    # URL or server file path to the dump. OFF defaults to the configured dump URL.
    ref: str | None = Field(default=None, max_length=1000)
    max_items: int | None = Field(default=None, ge=1)  # cap (e.g. a quick partial load)
    require_nutrition: bool = True


class CodeSourceStatusOut(BaseModel):
    """Admin-panel view of a medical-code import (ICD-10-CM / SNOMED CT)."""

    model_config = ConfigDict(from_attributes=True)
    source: str  # icd10 | snomed
    status: str  # idle | running | ok | error
    schedule: str | None = None
    running_progress: int = 0
    total_items: int = 0  # live count currently in medical_codes for this system
    last_import_at: datetime.datetime | None = None
    last_import_seen: int = 0
    last_import_imported: int = 0
    last_import_skipped: int = 0
    last_error: str | None = None
    # Release tracking (app/services/catalog_releases.py): the release the last import loaded,
    # the newest one published, and whether that is newer. The daily check fills these.
    imported_release: str | None = None
    latest_release: str | None = None
    latest_release_url: str | None = None  # loadable from the Import box, when known
    release_checked_at: datetime.datetime | None = None
    release_check_error: str | None = None
    update_available: bool = False


class CodeImportRequest(BaseModel):
    """Trigger a bulk medical-code import from the admin panel."""

    # URL or server file path to the code dump (ICD-10-CM codes .txt / SNOMED RF2
    # Description .txt, optionally .gz). ICD-10 may fall back to the configured URL.
    ref: str | None = Field(default=None, max_length=1000)
    max_items: int | None = Field(default=None, ge=1)


class SupplementSourceStatusOut(BaseModel):
    """Admin-panel view of the NIH DSLD supplement-database import."""

    model_config = ConfigDict(from_attributes=True)
    source: str  # "dsld"
    status: str  # idle | running | ok | error
    schedule: str | None = None
    running_progress: int = 0
    total_items: int = 0  # live count currently in the catalog for this source
    last_import_at: datetime.datetime | None = None
    last_import_seen: int = 0
    last_import_imported: int = 0
    last_import_skipped: int = 0
    last_error: str | None = None


class SupplementImportRequest(BaseModel):
    """Trigger a bulk DSLD supplement import from the admin panel."""

    # URL or server file path to the DSLD dump (.json/.jsonl[.gz]/.zip). No default —
    # the operator obtains the dump from ODS (licence not clearly posted).
    ref: str | None = Field(default=None, max_length=1000)
    max_items: int | None = Field(default=None, ge=1)


class AdminUserUpdate(BaseModel):
    # Patient-login activation only. Site-admin is a separate realm now (admin_users),
    # so is_superuser is no longer granted from the console.
    is_active: bool | None = None


# --- Admin console realm (admin_users) + feature flags ---------------------------


class AdminLoginRequest(BaseModel):
    email: NormalizedEmail
    password: str


class AdminAccountOut(BaseModel):
    """A site-operator account (the admin console's own user directory)."""

    id: uuid.UUID
    email: EmailStr
    display_name: str
    role: AdminRole
    is_active: bool
    last_login_at: datetime.datetime | None = None
    created_at: datetime.datetime


class AdminAccountCreate(BaseModel):
    email: NormalizedEmail
    password: str = Field(min_length=12, max_length=256, description="12 to 256 characters.")
    # Non-empty: it is the WebAuthn user display name an operator passkey is enrolled with.
    display_name: str = Field(min_length=1, max_length=200)
    role: AdminRole = AdminRole.admin


class AdminAccountUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    role: AdminRole | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)


class FlagTargets(BaseModel):
    """One side (allow or deny) of a flag's targeting — a union across dimensions.

    Deliberately LENIENT about country codes, because this is also the READ shape: the
    console's flag list rebuilds stored rules through ``FeatureFlagRules.model_validate``
    (``app/api/admin.py``), so rejecting a bad code here would turn a flag saved before
    validation existed into a 500 on the list endpoint. Writes go through
    ``FlagTargetsIn`` below, which is strict.
    """

    users: list[uuid.UUID] = Field(default_factory=list)
    families: list[uuid.UUID] = Field(default_factory=list)
    countries: list[str] = Field(
        default_factory=list, description="ISO-3166 alpha-2 codes, e.g. ['DE', 'FR']."
    )

    @field_validator("countries")
    @classmethod
    def _upper_countries(cls, v: list[str]) -> list[str]:
        return [c.strip().upper() for c in v if c.strip()]


class FlagTargetsIn(FlagTargets):
    """Write-side targeting: an unknown country code is a loud 422.

    Without this an operator can save ``allow.countries: ["ZZ"]`` and get a rule that
    silently never matches — the same mistake the country-availability policy already
    refuses (``_require_country``). Overrides ``_upper_countries`` by method name, so the
    lenient parent validator does not also run.
    """

    @field_validator("countries")
    @classmethod
    def _upper_countries(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for raw in v:
            code = raw.strip().upper()
            if not code:
                continue
            if not is_valid_country(code):
                raise ValueError(f"unknown country code: {raw.strip()!r}")
            if code not in out:
                out.append(code)
        return out


class FeatureFlagRules(BaseModel):
    """deny wins over allow; a non-empty allow side means allowlist-only (see model)."""

    allow: FlagTargets = Field(default_factory=FlagTargets)
    deny: FlagTargets = Field(default_factory=FlagTargets)


class FeatureFlagRulesIn(FeatureFlagRules):
    """The write shape of :class:`FeatureFlagRules` — validates country codes."""

    allow: FlagTargetsIn = Field(default_factory=FlagTargetsIn)
    deny: FlagTargetsIn = Field(default_factory=FlagTargetsIn)


class FeatureFlagOut(BaseModel):
    id: uuid.UUID
    key: str
    description: str
    default_enabled: bool
    rules: FeatureFlagRules
    updated_by: str | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime


class FeatureFlagCreate(BaseModel):
    key: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-z0-9_]+$",
        description="Stable slug the clients/backend gate on, e.g. 'exercise'.",
    )
    description: str = Field(default="", max_length=500)
    default_enabled: bool = False
    rules: FeatureFlagRulesIn = Field(default_factory=FeatureFlagRulesIn)


class FeatureFlagUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    default_enabled: bool | None = None
    rules: FeatureFlagRulesIn | None = None


class IntegrationAdminOut(BaseModel):
    """One health integration in the admin console — its registry metadata joined with the
    ``integration_<key>`` feature flag that gates it (all/subset/country targeting)."""

    key: str
    label: str
    category: str  # wearable | cgm | platform | import
    description: str
    platforms: list[str]
    provider: str | None = None
    beta: bool  # registry validation status (IntegrationDef.beta), never stored
    available: bool  # False = planned or switched off (see switched_off)
    switched_off: bool  # shipped connector disabled in code; targeting cannot enable it
    configured: bool  # operator's server-side prerequisites present (OAuth creds / env)
    flag_key: str
    default_enabled: bool
    rules: FeatureFlagRules
    updated_by: str | None = None
    updated_at: datetime.datetime | None = None


class IntegrationAdminUpdate(BaseModel):
    """Enable/disable + targeting for one integration — writes the underlying feature flag."""

    default_enabled: bool | None = None
    rules: FeatureFlagRulesIn | None = None


class OperatorAssigneeOut(BaseModel):
    """An operator console account that work can be assigned to."""

    id: uuid.UUID
    display_name: str


# --- voice assistant (spoken quick-entry: parse → confirm → apply) ----------------

VoiceIntentKind = Literal[
    "supplement",
    "measurement",
    "water",
    "sleep",
    "dose",
    "journal",
    "symptom",
    "food",
    "exercise",
    "unknown",
]
# Why nothing was proposed, when that was deliberate: "negated" (I didn't take it / haven't yet),
# "question" (did I take it?), "generic" (took my meds — which one?), "unavailable" (that
# feature is switched off, or the journal is someone else's). The card SAYS the summary.
VoiceRefusal = Literal["negated", "question", "generic", "unavailable"]


class VoiceIntentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    member_id: uuid.UUID | None = None  # default: the caller's own person
    # The speech engine's other hypotheses (n-best), best first after ``text``. The server
    # parses each and keeps the most useful one — but never drops a negation ``text`` heard.
    alternatives: list[str] = Field(default_factory=list, max_length=5)
    # The IANA zone "yesterday"/"this morning" mean in: the account zone, else the device's.
    tz: str | None = Field(default=None, max_length=64)

    @field_validator("alternatives")
    @classmethod
    def _cap_alternatives(cls, v: list[str]) -> list[str]:
        from app.services.parser_limits import VOICE_BYTES, admit_text
        from parser_runner.contract import ParserFailure

        retained: list[str] = []
        for a in v:
            if not a.strip():
                continue
            if len(retained) == 4:
                break
            try:
                admit_text(a, VOICE_BYTES)
            except ParserFailure:
                raise ValueError("Voice hypothesis exceeds its byte budget.") from None
            # The endpoint validates raw numbers before applying the 500-character cap.
            retained.append(a)
        return retained


class VoiceIntentCandidate(BaseModel):
    supplement_id: uuid.UUID
    name: str
    # This item's dose text for a partial/explicit dose ("1000 IU (half dose)") — per
    # candidate, because half of one "vitamin D" is not half of another. None = usual dose.
    intake_dose: str | None = None


class VoiceFoodItem(BaseModel):
    """One food the utterance named, matched against the family presets + catalog (Tier-0).
    ``nutrients`` null = not found — the card asks the user to fix or drop it."""

    name: str = Field(min_length=1, max_length=160)
    raw_text: str = Field(default="", max_length=300)
    quantity: float = Field(default=1.0, gt=0, le=10000)
    serving_unit: str | None = Field(default=None, max_length=40)
    nutrients: dict[str, float | None] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    matched_catalog_id: uuid.UUID | None = None


class VoiceAction(BaseModel):
    """One PROPOSED action. An utterance can hold several ("took my vitamin D and magnesium")."""

    kind: VoiceIntentKind
    confidence: float
    summary: str  # plain-language confirm-card line
    reason: VoiceRefusal | None = None  # set only on kind="unknown"
    member_id: uuid.UUID
    member_name: str
    # When it happened (aware). None = now. Sleep uses night_of.
    occurred_at: datetime.datetime | None = None
    # supplement / medication intake
    supplement_id: uuid.UUID | None = None
    supplement_name: str | None = None
    candidates: list[VoiceIntentCandidate] = []  # >1 when a spoken name matched ambiguously
    intake_dose: str | None = None  # supplement only; None = usual dose
    spoken_count: int | None = None  # supplement only; never multiplies intakes
    # measurement / water (water = metric_type other + custom_metric "hydration" + ml)
    metric_type: MetricType | None = None
    custom_metric: str | None = None
    value: float | None = None
    value2: float | None = None
    unit: str | None = None
    # sleep / exercise
    duration_min: int | None = None
    night_of: datetime.date | None = None
    # dose
    dose_kind: str | None = None
    dose_name: str | None = None
    dose_amount: float | None = None
    dose_unit: str | None = None
    # journal (mood 1-5, the journal's own scale)
    mood: int | None = None
    journal_tags: list[str] = []
    journal_text: str | None = None
    # symptom (an Episode: kind is the episode vocabulary, severity 0-10)
    symptom_kind: str | None = None
    severity: int | None = None
    ongoing: bool | None = None
    # food
    meal: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    food_items: list[VoiceFoodItem] = []
    # exercise (activity_type is the workout vocabulary; distance in metres)
    activity_type: str | None = None
    distance_m: float | None = None


class VoiceIntentOut(VoiceAction):
    """A parsed utterance — every PROPOSED action in ``actions``, in spoken order. The
    top-level action fields mirror ``actions[0]`` so a client that predates multi-action
    cards keeps working. Nothing is written by producing this; the client renders a confirm
    card and posts (possibly edited) actions to ``.../voice-intent/apply-batch``."""

    transcript: str  # the hypothesis the actions were parsed from (may be an alternative)
    tier: Literal["grammar", "llm"] = "grammar"  # which parser produced it (transparency)
    actions: list[VoiceAction] = []


class VoiceFoodItemIn(BaseModel):
    """A confirmed food line — re-validated through ``FoodEntryItem`` on apply."""

    name: str = Field(min_length=1, max_length=160)
    quantity: RequestNumber = Field(default=1.0, gt=0, le=10000)
    serving_unit: str | None = Field(default=None, max_length=40)
    nutrients: dict[str, RequestNumber | None]
    confidence: RequestNumber | None = Field(default=None, ge=0, le=1)


class VoiceApplyRequest(BaseModel):
    """The confirmed (possibly user-edited) action to write. Re-validated server-side —
    ownership, enum, and bounds are never trusted from the client."""

    @model_validator(mode="before")
    @classmethod
    def _reject_canonical_fields(cls, value: object) -> object:
        from app.schemas.measurement_reference import reject_measurement_canonical_fields

        return reject_measurement_canonical_fields(value)

    kind: VoiceIntentKind
    member_id: uuid.UUID
    supplement_id: uuid.UUID | None = None
    # When supplement_id is null but a name is given, apply creates (or reuses) that regimen
    # item and logs the first intake — so you can voice-log something you never pre-added.
    supplement_name: str | None = Field(default=None, max_length=160)
    intake_dose: str | None = Field(default=None, max_length=120)  # supplement only
    metric_type: MetricType | None = None
    custom_metric: str | None = Field(default=None, max_length=60)
    value: RequestNumber | None = None
    value2: RequestNumber | None = None
    unit: str | None = Field(default=None, max_length=20)
    duration_min: int | None = Field(default=None, ge=0, le=24 * 60)
    night_of: datetime.date | None = None
    dose_kind: str | None = Field(default=None, max_length=20)
    dose_name: str | None = Field(default=None, max_length=120)
    # The same rule as ``DoseLogCreate.amount``.
    dose_amount: RequestNumber | None = Field(default=None, gt=0, allow_inf_nan=False)
    dose_unit: str | None = Field(default=None, max_length=20)
    taken_on: datetime.date | None = None
    notes: str | None = Field(default=None, max_length=500)
    # When it happened. Rejected if in the future or more than 30 days back.
    occurred_at: datetime.datetime | None = None
    # The IANA zone whose calendar day a food/journal/workout entry belongs to (the account
    # zone, else the device's) — the UTC date is the wrong day for half the world at night.
    tz: str | None = Field(default=None, max_length=64)
    mood: int | None = Field(default=None, ge=1, le=5)
    journal_tags: list[ClinicalText] = Field(default_factory=list, max_length=10)
    journal_text: str | None = Field(default=None, max_length=2000)
    # Client-sealed diary prose (same 0x04 form as ``JournalEntryUpsert.encrypted_text``). The
    # server cannot append to sealed prose, so the client sends the day's WHOLE sealed text and,
    # because that replaces the day's prose, the `updated_at` of the entry it was built on (null:
    # no entry was saved). A mismatch is 409 `journal_entry_conflict`. Two notes for one day in a
    # batch both name the version saved before the batch.
    encrypted_text: str | None = Field(default=None, max_length=24_000)
    journal_expected_updated_at: datetime.datetime | None = None
    symptom_kind: str | None = Field(default=None, max_length=40)
    severity: int | None = Field(default=None, ge=0, le=10)
    ongoing: bool | None = None
    meal: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    food_items: list[VoiceFoodItemIn] = Field(default_factory=list, max_length=20)
    activity_type: str | None = Field(default=None, max_length=32)
    distance_m: RequestNumber | None = Field(default=None, ge=0, le=1_000_000)


class VoiceApplyOut(BaseModel):
    kind: str
    summary: str
    resource: str  # the realtime resource the client should treat as changed
    created_id: uuid.UUID | None = None
    # Every row this action created (a food line per item), so the client can offer Undo
    # through each resource's own DELETE. Empty for a journal merge — that isn't undoable.
    created_ids: list[uuid.UUID] = []


class VoiceApplyBatch(BaseModel):
    """Several confirmed actions, written in ONE transaction (all or nothing)."""

    @model_validator(mode="before")
    @classmethod
    def _reject_canonical_fields(cls, value: object) -> object:
        from app.schemas.measurement_reference import reject_measurement_canonical_fields

        return reject_measurement_canonical_fields(value)

    actions: list[VoiceApplyRequest] = Field(min_length=1, max_length=10)


class VoiceApplyBatchOut(BaseModel):
    results: list[VoiceApplyOut]
    # True when this Idempotency-Key was already applied: nothing was written again and
    # ``results`` is empty — the client treats it as the success it already was.
    idempotent_replay: bool = False


class VoiceTranscribeOut(BaseModel):
    text: str


class InvitationCreate(BaseModel):
    email: NormalizedEmail
    role: Role = Role.member
    member_id: uuid.UUID | None = Field(
        default=None,
        description="If set, accepting also claims this managed person record (give them login).",
    )
    name: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Name for a brand-new invitee. When given (and no member_id), a managed person is "
            "created with this name and tied to the invite — so the invitee inherits it and isn't "
            "asked to set a name on accept."
        ),
    )


class GraduationInviteCreate(BaseModel):
    """Invite a MANAGED person (no login) to set up their own independent account and
    take their health record with them. Accepting runs a move-out into a fresh family —
    the opposite of ``InvitationCreate``'s "give them a login in THIS family"."""

    email: NormalizedEmail
    retention: Literal["full_copy", "placeholder", "placeholder_hereditary"] = Field(
        default="full_copy",
        description="What THIS family keeps once they graduate — see MoveOutRequest.retention.",
    )
    create_connection: bool = Field(
        default=True,
        description="Send a pending connection request and person suggestion. The other family "
        "must accept the request and separately confirm the person before sharing starts.",
    )


# What happened to the invite email in THIS response. "sent" = an SMTP relay ACCEPTED the
# message (never proof the invitee received it). "not_configured" = this server sends no email
# (console backend, or smtp with no host): nothing left the server. "failed" = the send raised
# (details stay out of the response; the server log records only the exception class).
# None = no outcome to report: no send happened in this response (a list, a keyed replay),
# or the relay had not answered within EMAIL_WAIT_S — the send carries on in the background
# and the client's copy just points at the link (the response never waits on SMTP).
EmailDelivery = Literal["sent", "not_configured", "failed"]


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    family_id: uuid.UUID
    email: EmailStr
    role: Role
    status: InvitationStatus
    member_id: uuid.UUID | None
    # "join" (become a co-member here) | "graduation" (leave with your own account).
    kind: str = "join"
    created_at: datetime.datetime
    expires_at: datetime.datetime
    # The RAW capability token, returned to the inviter to hand to the invitee — but ONLY on
    # create/resend (shown once). At rest only its SHA-256 hash is stored (like every other
    # capability token — see share_link.hash_token), so a DB leak yields no working links; the
    # raw can't be recovered, so list/lookup responses leave this null. Re-send to get a fresh
    # link. Whether an email also went out is reported in email_delivery.
    token: str | None = None
    # Graduation create/resend only, and shown once: the link's own key (`&gk=` in the link). The
    # server keeps no copy, and no email carries it.
    link_key: str | None = None
    # Set only on the create / graduation-invite / resend responses (and None there when the
    # relay had not answered in time); None on lists and replays.
    email_delivery: EmailDelivery | None = None


class InvitationAcceptStartRequest(BaseModel):
    """Empty: the X-Capability-Handle header carries the opened invitation offer."""


class InvitationProofSentOut(VerificationSentOut):
    challenge_id: uuid.UUID


class InvitationLookup(BaseModel):
    """Public (token-gated) preview of an invite, for the accept page."""

    valid: bool
    role: Role | None = None
    email: EmailStr | None = None
    family_id: uuid.UUID | None = None
    family_name: str | None = None
    # "join" | "graduation" — the accept page branches on it. Public, but reveals nothing
    # sensitive: which of the two offers the token names.
    kind: str = "join"
    # The name the invitee will be given (from the managed person the invite claims),
    # if any — the accept page hides the name field and shows this instead.
    invited_name: str | None = None
    # Graduation invites only: accepting sends a pending connection request and person
    # suggestion. Sharing needs separate connection acceptance and person confirmation.
    # The accept page must disclose that before the invitee accepts.
    keep_connected: bool = False
    # The link must also carry its key (`&gk=`). The accept page says so when it doesn't.
    needs_key: bool = False


# --- Capability transport ------------------------------------------------------------
#
# Mailed links carry their bearer token in the URL FRAGMENT; the browser captures and clears
# it before any other request, then exchanges it here for a short-lived handle sent only in
# the ``X-Capability-Handle`` header. The handle store keeps only hashes and typed ids.
# ``reset`` joins this set with the hash-indexed reset authority.
CapabilityPurpose = Literal[
    "invite",
    "verify_email",
    "reset",
    "signin",
    "intake",
    "report",
    "document",
    "support",
    "gift",
    "sender_confirmation",
]
CAPABILITY_TOKEN_MAX_BYTES = 4096


class CapabilityOpenRequest(BaseModel):
    """Exchange (never consume) one mailed capability for a ten-minute handle."""

    model_config = ConfigDict(extra="forbid")
    purpose: CapabilityPurpose
    token: StrictStr = Field(
        min_length=1,
        max_length=CAPABILITY_TOKEN_MAX_BYTES,
        repr=False,
        description="The fragment token; at most 4,096 UTF-8 bytes.",
    )

    @field_validator("token")
    @classmethod
    def utf8_bound(cls, value: str) -> str:
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("token must be valid UTF-8") from None
        if size > CAPABILITY_TOKEN_MAX_BYTES:
            raise ValueError("token exceeds 4096 UTF-8 bytes")
        return value


class CapabilityOpenOut(BaseModel):
    # 43-character base64url of 32 random bytes; memory-only on every client.
    handle: str = Field(repr=False)
    # min(10 minutes, the original authority's expiry); never extended by use.
    expires_at: datetime.datetime


class CapabilityUnavailableDetail(BaseModel):
    code: Literal["capability_unavailable"]


class CapabilityUnavailableOut(BaseModel):
    """One refusal for unknown, expired, revoked, consumed or wrong-purpose authority."""

    detail: CapabilityUnavailableDetail


class CapabilityEmptyRequest(BaseModel):
    """An action whose only authority is the handle header."""

    model_config = ConfigDict(extra="forbid")


class CapabilitySealedDocumentRequest(BaseModel):
    """Which file of a sealed collection (0 for a single document)."""

    model_config = ConfigDict(extra="forbid")
    index: int = Field(default=0, ge=0, le=10_000)


class CapabilitySigninExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preauth_nonce: OwnerSecret = Field(repr=False)
    stage: Literal["primary", "reauth"]


class CapabilityInvitationAcceptRequest(BaseModel):
    """An offer handle needs the challenge and the emailed code; a proof handle supplies
    both (an optional ``challenge_id`` hint must match it)."""

    model_config = ConfigDict(extra="forbid")
    challenge_id: uuid.UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def proof_shape(self) -> CapabilityInvitationAcceptRequest:
        if self.code is not None and self.challenge_id is None:
            raise ValueError("challenge_id is required")
        return self


class MembershipOut(BaseModel):
    """A login with access to a family, and its role — for the Users page."""

    user_id: uuid.UUID
    email: EmailStr
    display_name: str
    email_status: Literal["verified", "unverified", "unchecked"]
    role: Role
    pending_role: Role | None = None
    is_self: bool = False  # the requesting user's own membership
    member_id: uuid.UUID | None = None  # this login's FamilyMember (their profile), if any


class MembershipUpdate(BaseModel):
    role: Role


class ConnectionCodeStatus(BaseModel):
    exists: bool
    expires_at: datetime.datetime | None = None
    revoked_at: datetime.datetime | None = None


class ConnectionCodeIssued(BaseModel):
    code: str
    expires_at: datetime.datetime


class ConnectionCodeErrorDetail(BaseModel):
    code: Literal["connection_code_invalid", "connection_code_required"]
    message: str


class ConnectionCodeError(BaseModel):
    detail: ConnectionCodeErrorDetail


class ConnectionCreate(BaseModel):
    # The UUID selector, kept for installed clients.
    target_family_id: uuid.UUID | None = Field(
        default=None,
        deprecated=True,
        description=(
            "Legacy target selector kept for installed clients; use connection_code instead."
        ),
    )
    connection_code: str | None = None
    relationship_label: str | None = Field(
        default=None, max_length=100, description="Human hint, e.g. 'My parents'."
    )

    @model_validator(mode="before")
    @classmethod
    def exclusive_selector(cls, value: Any) -> Any:
        if isinstance(value, dict):
            if "connection_code" in value and "target_family_id" in value:
                from fastapi import HTTPException

                from app.services.connection_codes import UPGRADE_MESSAGE

                raise HTTPException(
                    410, {"code": "connection_code_required", "message": UPGRADE_MESSAGE}
                )
            if ("connection_code" not in value and "target_family_id" not in value) or value.get(
                "connection_code", value.get("target_family_id")
            ) is None:
                raise ValueError("a connection selector is required")
        return value


class ConnectionOut(BaseModel):
    """A connection as seen from a particular unit's perspective."""

    id: uuid.UUID
    status: ConnectionStatus
    direction: str  # 'outgoing' (we requested) | 'incoming' (we were asked)
    other_family_id: uuid.UUID
    other_family_name: str
    relationship_label: str | None
    created_at: datetime.datetime


class ConnectionRevokeOut(ConnectionOut):
    """A connection just ended, with what keeping the other unit's people could not keep."""

    relationships_not_kept: int = Field(
        description="Family links that keeping the other unit's people had to leave out, between "
        "people who are still in the tree: someone in the link stays through another connected "
        "unit, or the unit's own record of the link differs. 0 when nobody was asked to be kept."
    )


class MemberLinkPropose(BaseModel):
    member_id: uuid.UUID = Field(
        description="One of YOUR unit's members, to be linked to a person in the connected unit."
    )


class MemberLinkConfirm(BaseModel):
    member_id: uuid.UUID = Field(
        description="One of YOUR unit's members — the same person the other unit proposed."
    )


class MemberLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    connection_id: uuid.UUID
    status: LinkStatus
    a_family_id: uuid.UUID
    a_member_id: uuid.UUID
    # Null when the reading family can't read the name: show a stand-in, never a blank. A pending
    # link names the other family's person to owners and admins only.
    a_member_name: str | None = None
    # Beside the name while the link is pending, so two people of one name can be told apart.
    a_member_birth_year: int | None = None
    b_family_id: uuid.UUID
    b_member_id: uuid.UUID | None
    b_member_name: str | None = None
    # Set when a move-out offered the link: which of the confirmer's people it is about. Only
    # the confirming family sees it.
    suggested_member_id: uuid.UUID | None = None
    suggested_member_name: str | None = None


class NewMemberRelationship(BaseModel):
    """Relate the person being created (POST /members) to someone already in the unit, in
    the SAME transaction as the create — a failure leaves no half-created, unlinked person."""

    other_member_id: uuid.UUID = Field(description="An existing person in this unit.")
    relation_type: RelationType
    new_is_parent: bool = Field(
        default=True,
        description=(
            "'parent' edges only: True = the NEW person is other_member_id's parent; "
            "False = the new person is their child. Ignored for sibling/partner."
        ),
    )
    link_shared_parents: bool = True
    half: bool = False  # sibling edges only (as RelationshipCreate.half)
    biological: bool = True  # parent/sibling only; a partner edge is always stored True


class FamilyMemberCreate(BaseModel):
    display_name: str = Field(max_length=200)
    relationship_label: str | None = Field(default=None, max_length=100)
    sex: BiologicalSex | None = None
    birth_year: int | None = Field(default=None, ge=1850, le=2200)
    # Full date of birth (optional) — enables age-in-months precision for pediatric growth
    # charts. birth_year stays for relatives where only the year is known.
    birth_date: datetime.date | None = None
    is_deceased: bool = False
    deceased_on: datetime.date | None = None
    deceased_on_approximate: bool = False
    blood_type: str | None = Field(default=None, max_length=8)
    # Write-only: when a person is recorded as deceased, an optional cause of death is
    # captured inline and stored as a hereditary condition record (not a member column).
    # Ignored unless the person is deceased. See app/api/members.py.
    cause_of_death: str | None = Field(default=None, max_length=200)
    cause_of_death_hereditary: bool = True
    relationship: NewMemberRelationship | None = None


class ClaimGrantCreate(PasskeyReauthRequest):
    claimant_user_id: uuid.UUID
    current_password: str | None = Field(default=None, max_length=1024)
    totp_code: str | None = Field(default=None, max_length=128)


class ClaimGrantOut(BaseModel):
    id: uuid.UUID
    token: str
    expires_at: datetime.datetime


class ClaimSelfRequest(BaseModel):
    grant_token: str | None = Field(default=None, max_length=128)


class FamilyMemberUpdate(BaseModel):
    """All fields optional; only provided fields are changed."""

    display_name: str | None = Field(default=None, max_length=200)
    relationship_label: str | None = Field(default=None, max_length=100)
    sex: BiologicalSex | None = None
    birth_year: int | None = Field(default=None, ge=1850, le=2200)
    birth_date: datetime.date | None = None
    is_deceased: bool | None = None
    deceased_on: datetime.date | None = None
    deceased_on_approximate: bool | None = None
    blood_type: str | None = Field(default=None, max_length=8)
    sleep_target_min: int | None = Field(
        default=None,
        description="Preferred nightly sleep in minutes, 240-840. 0 clears it back to the "
        "8-hour default (Android's Gson omits nulls, so 0 is the clear signal).",
    )
    # Write-only (not a member column): on the transition to deceased, an optional cause
    # of death is stored as a hereditary condition record. See app/api/members.py.
    cause_of_death: str | None = Field(default=None, max_length=200)
    cause_of_death_hereditary: bool = True

    @field_validator("display_name", "is_deceased", "deceased_on_approximate")
    @classmethod
    def _required_fields_not_null(cls, value: str | bool | None) -> str | bool:
        return _require_non_null(value)

    @field_validator("sleep_target_min")
    @classmethod
    def _sleep_target_in_range(cls, v: int | None) -> int | None:
        if v is not None and v != 0 and not 240 <= v <= 840:
            raise ValueError("sleep_target_min must be 0 (clear) or between 240 and 840 minutes")
        return v

    @field_validator("blood_type")
    @classmethod
    def _blank_blood_type_clears(cls, v: str | None) -> str | None:
        # Android's Gson omits null fields from the PATCH body, so the client sends
        # "" to clear; normalise it to NULL here for both clients.
        return v.strip() or None if isinstance(v, str) else v


class FamilyMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    display_name: str
    relationship_label: str | None
    sex: BiologicalSex | None
    birth_year: int | None
    birth_date: datetime.date | None = None
    is_deceased: bool
    deceased_on: datetime.date | None = None
    deceased_on_approximate: bool = False
    blood_type: str | None = None
    # Preferred nightly sleep in minutes (240-840); null = the 8-hour default.
    sleep_target_min: int | None = None
    is_self: bool
    # Set when this person has their own login (claimed). Null = managed person.
    user_id: uuid.UUID | None
    # Who may read this person's journal — "private" (default) or "family".
    # Only the author may change it.
    journal_visibility: JournalVisibility = JournalVisibility.private
    # True when this person's journal was written under a login that is no longer linked to
    # them (removed, moved out, account closed or deleted, or a different login now linked):
    # NOBODY may open it in the app. Derived from FamilyMember.journal_sealed; the author's
    # user id itself is never exposed.
    journal_sealed: bool = False
    has_photo: bool = False
    # None when there is no photo; otherwise the photo's malware-scan state.
    photo_scan_status: ScanStatus | None = None
    # Name of the connected unit this person is identity-linked to (confirmed
    # MemberLink), if any — lets the UI mark them "Linked" instead of "Managed".
    linked_unit_name: str | None = None


class RelationshipCreate(BaseModel):
    from_member_id: uuid.UUID = Field(description="For 'parent', this is the parent.")
    to_member_id: uuid.UUID = Field(description="For 'parent', this is the child.")
    relation_type: RelationType
    note: str | None = Field(default=None, max_length=200)
    # When True (default), maintain shared parentage: a new sibling edge links both
    # siblings to each other's parents, and a new parent edge links that parent to
    # the child's existing siblings. The extra edges are ordinary, individually
    # removable parent edges (see services/tree.py).
    link_shared_parents: bool = True
    # Sibling edges: mark a half-/step-sibling. Stored on the edge so propagation
    # *permanently* skips them — not just at creation (a parent added later won't
    # reach them either). Ignored for non-sibling edges.
    half: bool = False
    # Is this a genetic link? False = adoptive/step/social (parent or sibling edge):
    # shown in the tree but excluded from degree-of-relatedness and hereditary reach.
    biological: bool = True


class RelationshipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    from_member_id: uuid.UUID
    to_member_id: uuid.UUID
    relation_type: RelationType
    note: str | None
    half: bool = False  # sibling edges: a half-/step-sibling
    biological: bool = True  # False = adoptive/step/social (non-genetic)


class TreeNode(FamilyMemberOut):
    # Degree of relatedness from the perspective root (0 == the root themselves);
    # None means present in the unit but not genetically connected to the root.
    degree: int | None
    # Generation relative to the root (0 == root's level; -1 parents; +1 children).
    # Drives the generational rows in the tree graph. None == not connected.
    generation: int | None = None
    # Kinship label relative to the root, derived from the edges + sex (e.g.
    # "Father", "Daughter", "Father-in-law"). None when no relation can be derived;
    # the client then falls back to the stored relationship_label, then the degree.
    relation: str | None = None


class HereditaryRiskItem(BaseModel):
    """A hereditary condition present in one of a person's blood relatives — what they
    may be predisposed to. Shown on the person's profile."""

    title: str
    # The record's catalogue code, so clients can group two titles of one condition. Null when
    # uncoded and on the physician report, which needs only the title.
    code_system: str | None = None
    code: str | None = None
    relative_id: uuid.UUID
    # Null on the physician report — a third-party relative's name is dropped on egress
    # (data minimisation). Present in the authenticated owner view.
    relative_name: str | None = None
    relation: str | None = None  # kinship label relative to the person (e.g. "Father")
    degree: int | None = None
    inheritance_pattern: str | None = None
    # Null only from a pre-precision payload (read it from occurred_on).
    date_precision: Literal["day", "year", "unknown"] | None = None
    occurred_on: datetime.date | None = None
    occurred_year: int | None = None
    occurred_on_approximate: bool = False  # the record's date is a best guess, not exact
    # Age at onset; older payloads carry none and read unknown.
    onset_age_years: int | None = None
    onset_age_precision: Literal["years", "approximate", "unknown"] = "unknown"


class TreeEdge(BaseModel):
    from_member_id: uuid.UUID
    to_member_id: uuid.UUID
    relation_type: RelationType


class TreeResponse(BaseModel):
    root_member_id: uuid.UUID
    nodes: list[TreeNode]
    edges: list[TreeEdge]


class TreeRepresentation(BaseModel):
    """One unit's record of a logical person (a person can appear in many units)."""

    family_id: uuid.UUID
    member_id: uuid.UUID
    is_self: bool
    # Whether this per-unit record has a profile photo (Tier-0), so the connected-tree
    # graph can show the real avatar for a person who lives in the viewer's own unit.
    has_photo: bool = False


class ConnectedTreeNode(BaseModel):
    logical_id: uuid.UUID
    # Null for another family's person whose name only that family can read: clients say which
    # family they belong to instead.
    display_name: str | None
    sex: BiologicalSex | None
    birth_year: int | None
    is_deceased: bool
    degree: int | None
    # Generation relative to the root (0 == root's level; -1 parents; +1 children).
    # Drives the connected-tree graph's generational rows. None == not connected.
    generation: int | None = None
    # Kinship relative to the root, derived from the merged edges + sex (e.g.
    # "Sister-in-law" for a connected relative's spouse). None = not derivable.
    relation: str | None = None
    representations: list[TreeRepresentation]


class ConnectedTreeEdge(BaseModel):
    from_logical_id: uuid.UUID
    to_logical_id: uuid.UUID
    relation_type: RelationType


class ConnectedUnitRef(BaseModel):
    family_id: uuid.UUID
    name: str


class ConnectedTreeResponse(BaseModel):
    root_logical_id: uuid.UUID
    # Only the root household and households the root household is ITSELF identity-linked
    # with (a confirmed MemberLink over an accepted connection). Farther households are never
    # named, and a node's `representations` list only rows in these households: a blood
    # relative who lives only in a farther household has representations == [] (a family id
    # is withheld for farther households); clients
    # badge such a person "another family".
    units: list[ConnectedUnitRef]
    nodes: list[ConnectedTreeNode]
    edges: list[ConnectedTreeEdge]
    # True when the traversal stopped at max_units with more linked households reachable — the
    # tree is partial and clients must say so. Never a count of what was left out.
    truncated: bool = False


class SharedRecordSummary(BaseModel):
    """Tier-0 metadata about a share, without decrypting the content."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    owner_family_id: uuid.UUID
    recipient_family_id: uuid.UUID
    source_member_id: uuid.UUID
    status: ShareStatus
    created_at: datetime.datetime


class ShareOverviewItem(BaseModel):
    """One active outbound share/grant, for the central "Sharing & access" dashboard.

    `kind` tells the client which revoke endpoint to call with `id`:
    document_link → DELETE /document-share-links/{id}; report_link →
    DELETE /report-links/{id}; connection → POST /connections/{id}/revoke
    (a pending request the other unit sent → POST /connections/{id}/reject);
    record_share → POST /shares/{id}/revoke. All fields are Tier-0 (no decryption)."""

    kind: Literal["document_link", "report_link", "connection", "record_share"]
    id: uuid.UUID
    title: str  # filename / person / other unit name
    subtitle: str | None = None  # human description of what's shared
    # active = live; expired = past its expiry; revoked = manually revoked. Expired/revoked
    # links are history (shown in a collapsed "Past shares" accordion, clearable).
    status: Literal["active", "expired", "revoked"] = "active"
    created_at: datetime.datetime
    expires_at: datetime.datetime | None = None
    access_count: int | None = None
    last_accessed_at: datetime.datetime | None = None
    # True if this link carries a one-time password (extra factor beyond the token).
    password_protected: bool = False
    # report_link only: a legacy link whose stored sections need the owner's review.
    review_required: bool = False
    # Whether THIS caller may revoke it: a document_link/report_link by its creator or
    # an owner/admin; a connection/record_share by an owner/admin, as their revoke routes require.
    can_revoke: bool = True


class ReportScheduleOverviewItem(BaseModel):
    """An active or review-paused report schedule; paused with PATCH /report-schedules/{id}.

    Kept separate from share items so cached clients retain their known kind set.
    All fields are Tier-0 (no decryption)."""

    id: uuid.UUID
    title: str  # person name
    created_at: datetime.datetime
    password_protected: bool = False
    created_by_name: str | None = None
    member_id: uuid.UUID
    cadence: str
    recipient_email: str
    # A migration pause never hides a schedule, so the row says which state it is in.
    template_id: uuid.UUID
    active: bool
    last_status: str = ""


class SharesOverview(BaseModel):
    items: list[ShareOverviewItem]
    report_schedules: list[ReportScheduleOverviewItem] = Field(default_factory=list)


class SearchHit(BaseModel):
    """One global-search result. `kind` + `member_id` route the client to the right
    page (person / document / record). Record titles are matched after decryption
    through the audited boundary; members/documents match Tier-0 metadata only."""

    kind: Literal[
        "member",
        "document",
        "collection",
        "record",
        "lab_panel",
        "supplement",
        "food",
        "workout",
        "event",
        "measurement",
        "care_provider",
    ]
    id: uuid.UUID
    title: str
    subtitle: str | None = None
    member_id: uuid.UUID | None = None
    regimen_kind: Literal["supplement", "medication"] | None = None


class SearchResults(BaseModel):
    query: str
    hits: list[SearchHit]
    truncated: bool = False  # True if record scanning hit its bound (refine the query)


class SharingPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    family_id: uuid.UUID
    enabled: bool
    max_degree: int
    only_hereditary: bool
    receive_history_alerts: bool


class SharingPolicyUpdate(BaseModel):
    enabled: bool | None = None
    max_degree: int | None = Field(default=None, ge=1, le=10)
    only_hereditary: bool | None = None
    receive_history_alerts: bool | None = None

    @field_validator("enabled", "max_degree", "only_hereditary", "receive_history_alerts")
    @classmethod
    def _required_fields_not_null(cls, value: bool | int | None) -> bool | int:
        return _require_non_null(value)


class FamilyHistoryEntry(BaseModel):
    """A hereditary condition shared by a relative, with provenance for clinicians."""

    shared_id: uuid.UUID
    owner_family_id: uuid.UUID
    owner_family_name: str | None
    source_member_id: uuid.UUID
    source_member_name: str | None
    # The viewing unit's own member for this person, when identity-linked (so the UI
    # can deep-link to a profile it can actually open); null when not linked here.
    linked_member_id: uuid.UUID | None = None
    # Degree of relatedness from the ROOT person (root_member_id; default the caller's own
    # person) when it can be computed; None otherwise — see relatedness_known.
    degree: int | None
    # True when the source person's relatedness to the root is KNOWN: they have a blood degree
    # (<= DEFAULT_MAX_DEGREE), or — in a complete tree (not cut at the linked-family budget) —
    # a recorded relationship path reaches them, so a None degree means "not a close blood
    # relative" (in-law, step, or beyond the degree cap). False = relatedness unknown
    # (unlinked share, removed link, nobody recorded how they're related, or a truncated
    # tree) — never "unrelated".
    relatedness_known: bool = False
    record_type: RecordType
    title: str
    body: str | None
    # Day / year / unknown. Shares made before precision existed carry none and
    # read day/unknown from occurred_on.
    date_precision: Literal["day", "year", "unknown"] | None = None
    occurred_on: datetime.date | None
    occurred_year: int | None = None
    # The owner marked the onset date as approximate. Shares made before this field existed
    # carry no flag and read False.
    occurred_on_approximate: bool = False
    inheritance_pattern: InheritancePattern | None
    shared_at: str
    # Age at onset; older payloads carry none and read unknown.
    onset_age_years: int | None = None
    onset_age_precision: Literal["years", "approximate", "unknown"] = "unknown"


class FamilyHistoryResponse(BaseModel):
    entries: list[FamilyHistoryEntry]


class DocumentOut(BaseModel):
    """Tier-0 document metadata (no file bytes)."""

    id: uuid.UUID
    member_id: uuid.UUID
    collection_id: uuid.UUID | None = None
    filename: str
    display_name: str | None = None
    content_type: str
    size_bytes: int
    document_type: DocumentType
    document_date: datetime.date | None
    exclude_from_processing: bool
    parse_status: ParseStatus
    scan_status: ScanStatus
    file_available: bool = Field(
        default=True,
        description=(
            "False when an archive import carried this document without its original file. "
            "Metadata and links stay usable; the bytes can never be opened or downloaded."
        ),
    )
    extracted_count: int = 0  # candidate readings the parser found (review via /extract)
    # When those readings were reviewed; null = still waiting (a re-parse clears it).
    extraction_reviewed_at: datetime.datetime | None = None
    extraction_review_method: Literal["explicit", "legacy_unknown"] | None = Field(
        default=None,
        description="Explicit acknowledgement or a historical mark with unknown intent.",
    )
    extraction_review_version: int | None = Field(
        default=None, description="The document content_version opened for review."
    )
    created_at: datetime.datetime
    linked_record_ids: list[uuid.UUID] = []
    # User-applied folder tags (Tier-0 metadata, like the filename).
    tags: list[str] = []


class DocumentUpdate(BaseModel):
    """Edit document metadata. Only provided fields change; a JSON null clears the
    custom name or document date."""

    document_date: datetime.date | None = None
    document_type: DocumentType | None = None
    # A friendly label, independent of the original file name; null clears it.
    display_name: str | None = Field(default=None, min_length=1, max_length=400)
    # Replace the folder tags wholesale ([] clears). Normalised server-side (trimmed,
    # deduped case-insensitively, capped at 20 tags of 40 chars).
    tags: list[ClinicalText] | None = None
    # true acknowledges the opened version; false reopens review without changing results.
    extraction_reviewed: bool | None = None
    review_version: int | None = Field(
        default=None,
        ge=1,
        strict=True,
        description="Opened content_version; required for completion.",
    )

    @field_validator("document_type")
    @classmethod
    def _required_fields_not_null(cls, value: DocumentType | None) -> DocumentType:
        return _require_non_null(value)

    @field_validator("display_name", mode="before")
    @classmethod
    def validate_display_name(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        import unicodedata

        from app.services.documents import safe_header_filename

        if (
            "/" in value
            or safe_header_filename(value) != value
            or any(unicodedata.category(c) in {"Cc", "Cf"} for c in value)
        ):
            raise ValueError("Use a name without slashes, quotes or control characters.")
        value = value.strip()
        if not value:
            raise ValueError("Enter a document name.")
        return value


class CollectionOut(BaseModel):
    """A document collection (e.g. a scan study) and its file count."""

    id: uuid.UUID
    member_id: uuid.UUID
    name: str
    document_type: DocumentType
    collection_date: datetime.date | None
    document_count: int
    size_bytes: int = 0
    created_at: datetime.datetime
    # Records (conditions) this whole collection is linked to (collection-level
    # RecordDocumentLink) — uniform with DocumentOut.linked_record_ids.
    linked_record_ids: list[uuid.UUID] = []


class CollectionDetailOut(CollectionOut):
    documents: list[DocumentOut] = []


class RecordDocumentsOut(BaseModel):
    """Everything linked to one record, metadata only: directly linked documents and whole
    collections (a collection's own slices are not repeated here unless directly linked)."""

    documents: list[DocumentOut] = Field(default_factory=list)
    collections: list[CollectionOut] = Field(default_factory=list)


class DocumentLinkCreate(BaseModel):
    record_id: uuid.UUID


# --- device-sealed outward sharing (ADR-0061) ---------------------------------------
# Binary values travel as unpadded base64url (RFC 4648 §5). The server stores what the
# device sealed and never holds the link key, the password or a key that opens a copy.


def _b64u_field(length: int | None = None, *, max_length: int = 4096) -> Any:
    """A strict unpadded base64url string decoding to ``length`` bytes (or at most
    ``max_length``). Returns the decoded bytes."""

    def check(value: Any) -> bytes:
        from app.security.outward_seal import b64u_decode

        if not isinstance(value, str) or not value or len(value) > max_length * 2:
            raise PydanticCustomError("b64u", "expected unpadded base64url")
        try:
            raw = b64u_decode(value)
        except ValueError:
            raise PydanticCustomError("b64u", "expected unpadded base64url") from None
        if (length is not None and len(raw) != length) or len(raw) > max_length:
            raise PydanticCustomError("b64u_length", "unexpected length")
        return raw

    return check


_B64U_SCHEMA = {"type": "string", "format": "base64url"}
B64uSalt = Annotated[bytes, BeforeValidator(_b64u_field(16)), WithJsonSchema(_B64U_SCHEMA)]
B64uVerifier = Annotated[bytes, BeforeValidator(_b64u_field(32)), WithJsonSchema(_B64U_SCHEMA)]
B64uBlob = Annotated[
    bytes, BeforeValidator(_b64u_field(max_length=4096)), WithJsonSchema(_B64U_SCHEMA)
]
B64uApproval = Annotated[
    bytes, BeforeValidator(_b64u_field(max_length=1024)), WithJsonSchema(_B64U_SCHEMA)
]


class OutwardKdfOut(BaseModel):
    """The public password parameters of a sealed link or scheduled run (no secret)."""

    salt: str
    params: str


class SealedLinkActivate(BaseModel):
    """Activate a sealed link after its upload. A password-protected link sends the auth
    salt and verifier it derived on the device (both or neither). No email fields: a sealed
    link is shared by Copy or the share sheet only."""

    model_config = ConfigDict(extra="forbid")
    auth_salt: B64uSalt | None = None
    auth_verifier: B64uVerifier | None = None

    @model_validator(mode="after")
    def _pair(self) -> SealedLinkActivate:
        if (self.auth_salt is None) != (self.auth_verifier is None):
            raise ValueError("auth_salt and auth_verifier go together")
        return self


class SealedLinkCreated(BaseModel):
    """The activated link. The raw token is returned once. ``url`` is the public page with
    the token in its fragment (``{web}/report#token=…`` or ``{web}/share#token=…``) and no
    key: the client appends ``&k={b64u(k_link)}`` and never builds the origin itself."""

    link_id: uuid.UUID
    token: str
    url: str
    expires_at: datetime.datetime
    as_of: datetime.datetime


class SealedDocumentLinkPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_in_days: int = Field(default=14, ge=1, le=365)
    # Whether the device will add a password layer (envelope flags 3 instead of 1).
    password: bool = True


class OutwardPendingSchedule(BaseModel):
    schedule_id: uuid.UUID
    run_for: datetime.datetime
    reason: Literal["not_prepared", "stale", "cleared", "rekey_required"]


class OutwardPendingEmergency(BaseModel):
    grant_id: uuid.UUID
    reason: Literal["not_prepared", "stale", "cleared", "rekey_required"]


class OutwardPendingOut(BaseModel):
    """Sealed work this caller's role and keys can do now."""

    schedules: list[OutwardPendingSchedule] = Field(default_factory=list)
    emergency: list[OutwardPendingEmergency] = Field(default_factory=list)


class SealedScheduleKeys(BaseModel):
    """A sealed schedule's device-made password material: the per-schedule
    Argon2id salt and parameters, the verifier SHA-256(auth), and pw_root sealed under
    DK_Standard (slot 0x01). The password itself never reaches the server."""

    model_config = ConfigDict(extra="forbid")
    kdf_salt: B64uSalt
    kdf_params: Literal["argon2id-19456-2-1"] = "argon2id-19456-2-1"
    auth_verifier: B64uVerifier
    wrapped_schedule_key: B64uBlob


class EmergencyKeys(BaseModel):
    """One emergency key epoch from the owner's device."""

    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=1, le=2**31 - 1)
    wrapped_share_a: B64uBlob
    wrapped_share_b: B64uBlob
    wrapped_emergency_key: B64uBlob
    # The grant settings the person approved, sealed on the device under the same family key.
    # Stored as sent; the server never opens it.
    approval: B64uApproval


class EmergencySnapshotActivate(BaseModel):
    """Activate an uploaded emergency snapshot: the blob the prepare reserved and the key
    epoch the device sealed it under (409 ``emergency_rekey_required`` when that epoch is no
    longer the grant's open one)."""

    model_config = ConfigDict(extra="forbid")
    blob_id: uuid.UUID
    epoch: int = Field(ge=1, le=2**31 - 1)


class EmergencySnapshotLink(BaseModel):
    token: str
    # ``{web}/report#token=…`` with no key: the device appends ``&k={b64u(K_emergency)}``.
    url: str
    as_of: datetime.datetime
    expires_at: datetime.datetime


class EmergencyContactKeyOut(BaseModel):
    """The contact family's vault public key, for the owner's device to wrap Share A to:
    nothing else about that family. ``pub_vault_owner_sig`` is the contact
    owner's Ed25519 signature over ``dm-pv-sig-v3|{family_id}|{key_epoch}|1|`` + key, when
    one was recorded; the server has already checked its own authenticity tag. No route
    serves the contact owner's signing key, so a device cannot check that signature. Instead
    a device makes keys only against a grant a person approved: on a save,
    the person compares the contact family's safety code out of band; on an automatic rekey,
    the key's SHA-256 must match the grant's sealed approval."""

    family_id: uuid.UUID
    key_epoch: int
    pub_vault: str
    pub_vault_owner_sig: str | None = None


class EmergencyReleaseOut(BaseModel):
    """What the grantee's device needs to open a released emergency copy: Share A as sealed
    by the owner, Share B rewrapped to the grantee's vault key, and the copy's token. The
    server never holds both shares at once. A grant whose keys the owner's device has not
    set yet releases with no epoch, no shares and no snapshot: the grantee is told there is
    no emergency copy rather than left guessing."""

    request_id: uuid.UUID
    # The owner family, part of K_emergency's derivation info.
    owner_family_id: uuid.UUID
    epoch: int | None = None
    wrapped_share_a: str | None = None
    wrapped_share_b_release: str | None = None
    snapshot: EmergencySnapshotLink | None = None


class ShareLinkOut(BaseModel):
    id: uuid.UUID
    # Whether this link requires a password at the viewer.
    password_protected: bool = False
    expires_at: datetime.datetime
    created_at: datetime.datetime
    last_accessed_at: datetime.datetime | None
    access_count: int
    # Whether THIS caller may revoke the link: its creator, or an owner/admin.
    can_revoke: bool = True


class ShareLinkMeta(BaseModel):
    """Public, no-PHI metadata for a share link — lets the viewer page show a gate
    before pulling the file. The file's name rides inside the sealed copy."""

    kind: str  # "document" | "collection"
    requires_password: bool = False
    expires_at: datetime.datetime
    # The bytes (ADR-0061) come from POST /capabilities/document/sealed and open only with the
    # link key in the URL fragment (and the password when protected).
    as_of: datetime.datetime | None = None
    kdf: OutwardKdfOut | None = None
    needs_link_key: bool = False
    # A collection: how many files (index 0..files-1 on the sealed route).
    files: int | None = None


# --- physician profile-report share links -------------------------------

# The selectable parts of a person's profile a report link can expose.
REPORT_SECTIONS = (
    "profile",
    "records",
    "measurements",
    "labs",
    "hereditary",
    "supplements",
    "treatments",
    "lifestyle",
    "nutrition",
    "exercise",
    "sleep",
    "assessments",
    "documents",
    "cycle",
    "triggers",
)

# The doctor-v1 section policy. Twins: web/src/lib/report.ts ↔ Android ui/ReportSections.kt
# ↔ iOS UI/ReportSections.swift, pinned by tests/fixtures/report_sections_doctor_v1.json.
REPORT_SECTION_LABELS: dict[str, str] = {
    "profile": "Profile & demographics",
    "records": "Conditions & records",
    "measurements": "Measurements",
    "labs": "Lab / test results",
    "hereditary": "Hereditary risk",
    "supplements": "Supplements",
    "treatments": "Treatment cycles",
    "lifestyle": "Lifestyle / social history",
    "nutrition": "Food diary",
    "exercise": "Exercise",
    "sleep": "Sleep",
    "assessments": "Assessment scores",
    "documents": "Documents",
    "cycle": "Menstrual cycle",
    "triggers": "Trigger patterns",
}
# What a report holds when the caller does not choose: no relatives, no sensitive domain.
SAFE_REPORT_SECTIONS = (
    "profile",
    "records",
    "measurements",
    "labs",
    "supplements",
    "treatments",
    "lifestyle",
    "exercise",
    "sleep",
    "documents",
)
# Off until ticked. Hereditary describes relatives; the sensitive domains (food diary, every
# questionnaire incl. mental-health scores, menstrual cycle, trigger patterns) are among the most
# exposed categories the product holds (reproductive privacy, Washington's MHMDA).
OPTIONAL_REPORT_SECTIONS = ("hereditary",)
SENSITIVE_REPORT_SECTIONS = ("nutrition", "assessments", "cycle", "triggers")
# Every section a report must be asked for EXPLICITLY.
DEFAULT_OFF_REPORT_SECTIONS = tuple(s for s in REPORT_SECTIONS if s not in SAFE_REPORT_SECTIONS)

_SELECTION_MESSAGES = {
    "report_sections_empty": "Choose at least one section to include.",
    "report_section_unknown": "One of these report sections is not recognised.",
    "report_sections_hub_only": "A hub link shares only its hub. Leave the sections empty.",
    "report_sections_null": "Leave out sections for the default choice, or list the sections.",
}


class ReportSelectionError(ValueError):
    """A new report selection the server refuses; ``code`` is the machine code clients read."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(_SELECTION_MESSAGES[code])


def validate_report_selection(
    sections: list[str] | None, *, hub_ref: str | None = None
) -> list[str]:
    """The one rule for NEW report input.

    Omitted (None) → the safe defaults; ``[]`` → ``report_sections_empty``; an unknown key →
    ``report_section_unknown``; duplicates collapse into canonical order. A hub link is
    hub-only: omitted or ``[]`` resolves to ``[]`` and any ordinary section is refused.
    Stored rows never come through here (``app/services/report_sections.py``)."""
    if hub_ref is not None:
        if sections:
            raise ReportSelectionError("report_sections_hub_only")
        return []
    if sections is None:
        return list(SAFE_REPORT_SECTIONS)
    if not sections:
        raise ReportSelectionError("report_sections_empty")
    if any(s not in REPORT_SECTIONS for s in sections):
        raise ReportSelectionError("report_section_unknown")
    chosen = set(sections)
    return [s for s in REPORT_SECTIONS if s in chosen]


class ReportSelectionErrorDetail(BaseModel):
    code: Literal[
        "report_sections_empty",
        "report_section_unknown",
        "report_sections_null",
        "report_sections_hub_only",
    ]
    message: str


class ReportSelectionErrorResponse(BaseModel):
    """A typed 422 for a refused report selection outside request-body validation."""

    detail: ReportSelectionErrorDetail


def _reject_null_sections(value: Any) -> Any:
    if value is None:
        raise PydanticCustomError(
            "report_sections_null", _SELECTION_MESSAGES["report_sections_null"]
        )
    return value


def _reject_null_member(value: Any) -> Any:
    if value is None:
        raise ValueError("member_id may be omitted, not null")
    return value


def _validated_sections(sections: list[str] | None, hub_ref: str | None) -> list[str] | None:
    """Model-level adapter: keeps omission (None) distinct and emits the machine code."""
    if sections is None and hub_ref is None:
        return None
    try:
        chosen = validate_report_selection(sections, hub_ref=hub_ref)
    except ReportSelectionError as exc:
        raise PydanticCustomError(exc.code, str(exc)) from None
    return None if sections is None else chosen


# Cadences for scheduled report emails (app/services/report_schedule.py).
REPORT_CADENCES = ("weekly", "fortnightly", "monthly")


# A review receipt is at most this long (never a URL, never stored).
REPORT_REVIEW_TOKEN_MAX = 4096
REPORT_LINK_LABEL_MAX = 80


class ReportPreviewRequest(BaseModel):
    """The scope a review previews; the same fields a link mint must repeat exactly."""

    # Optional: share a hub (UUID or virtual "r:<record>:<n>" id — never a condition key).
    # A hub link is HUB-ONLY: the report carries only its header + `hub`.
    # `window_days=None` on a hub link means the hub's own default window (incl. all-time).
    hub_ref: str | None = Field(default=None, min_length=1, max_length=80)
    # Omitted = the safe default sections. [], null and unknown keys are refused (422); a hub
    # link takes no ordinary section.
    sections: list[str] | SkipJsonSchema[None] = Field(
        default=None,
        description="Omit for the safe default sections. Never empty; hub links send none.",
    )
    # Optional: scope the report to specific condition records — only those conditions
    # and their linked documents are included (more granular / private). Empty = all.
    condition_ids: list[uuid.UUID] = Field(default_factory=list)
    expires_in_days: int = Field(default=14, ge=1, le=365)
    # Lookback window for the diary-style sections (nutrition/exercise/sleep). None =
    # each section's own default (see app/services/report_share.py).
    window_days: int | None = Field(default=None, ge=7, le=365)

    _sections_not_null = field_validator("sections", mode="before")(_reject_null_sections)

    @model_validator(mode="after")
    def _selection(self) -> ReportPreviewRequest:
        if (chosen := _validated_sections(self.sections, self.hub_ref)) is not None:
            self.sections = chosen  # only a caller-set list; omission stays unset
        return self


def _link_label(value: str | None) -> str | None:
    """Trim, then 1–80 characters with no control characters."""
    if value is None:
        return None
    label = value.strip()
    if not label or len(label) > REPORT_LINK_LABEL_MAX:
        raise ValueError("label must be 1-80 characters")
    if any(unicodedata.category(ch).startswith("C") for ch in label):
        raise ValueError("label must not contain control characters")
    return label


class ReportShareLinkOut(BaseModel):
    hub_ref: str | None = None
    id: uuid.UUID
    password_protected: bool = False
    sections: list[str]
    member_id: uuid.UUID
    expires_at: datetime.datetime
    created_at: datetime.datetime
    revoked_at: datetime.datetime | None = None
    last_accessed_at: datetime.datetime | None = None
    access_count: int
    # Server-owned provenance: "doctor-v1" only after a review; null for every older link.
    selection_policy_version: str | None = None
    label: str | None = None
    # A legacy link whose stored sections include an optional, sensitive or unknown key.
    review_required: bool = False
    # Whether THIS caller may revoke the link: its creator, or an owner/admin.
    can_revoke: bool = True


class ReportShareMeta(BaseModel):
    """Public, no-PHI metadata for a report link (gate before fetching the report)."""

    requires_password: bool = False
    expires_at: datetime.datetime
    # The sealed copy (ADR-0061) is fetched from POST /capabilities/report/sealed and opened in
    # the browser with the fragment key and/or the password (KDF parameters here).
    as_of: datetime.datetime | None = None
    kdf: OutwardKdfOut | None = None
    needs_link_key: bool = False


class ReportLinkPrepare(ReportPreviewRequest):
    """Today's mint body for a device-sealed doctor link. ``password`` says
    whether the device adds a password layer; the password never reaches the server."""

    password: bool = True
    review_token: str | None = Field(default=None, min_length=1, max_length=REPORT_REVIEW_TOKEN_MAX)
    label: str | None = Field(default=None, max_length=200)

    _label = field_validator("label")(_link_label)


class OutwardPrepared(BaseModel):
    """A reserved sealed copy: seal ``report`` (or the file bytes) on the device, PUT the
    envelope to each blob, then activate. The lease on the blob lasts ten minutes. The device
    checks ``purpose``, ``member_id`` and the owning ids against what it asked for before it
    seals anything."""

    purpose: Literal["report", "document", "schedule", "emergency"]
    # The person the copy is about (a collection: the collection's person).
    member_id: uuid.UUID | None = None
    link_id: uuid.UUID | None = None
    schedule_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    grant_id: uuid.UUID | None = None
    blob_id: uuid.UUID
    # A collection: one blob per file, in the collection's order (``blob_id`` is the first).
    blob_ids: list[uuid.UUID] = Field(default_factory=list)
    # A document or collection: the file each blob in ``blob_ids`` seals, in the same order.
    document_ids: list[uuid.UUID] = Field(default_factory=list)
    as_of: datetime.datetime
    expires_at: datetime.datetime
    report: ReportOut | None = None
    # Schedule and emergency copies: the key epoch and the wrapped key the device unwraps
    # with its family key (unpadded base64url); null for links.
    epoch: int | None = None
    wrapped_key: str | None = None


# --- saved report templates + schedules ----------------------------------
# A template is a SAVED report definition (person + sections + window) for one-click
# re-printing from the Reports builder; a schedule re-sends a template's report link
# by email on a cadence. Both are Tier-0 (like MealPreset/WorkoutRoutine templates):
# the definition reveals which domains are tracked, never their content.


class ReportTemplateCreate(BaseModel):
    member_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    # Omitted = the safe defaults, stored explicitly. [], null and unknown keys are refused.
    sections: list[str] | SkipJsonSchema[None] = Field(
        default=None, description="Omit for the safe default sections. Never empty."
    )
    window_days: int | None = Field(default=None, ge=7, le=365)
    # A receipt for exactly this person/sections/window (no conditions, no hub) marks the
    # definition reviewed; without one it is saved unreviewed and cannot be scheduled.
    review_token: str | None = Field(default=None, min_length=1, max_length=REPORT_REVIEW_TOKEN_MAX)

    _sections_not_null = field_validator("sections", mode="before")(_reject_null_sections)

    @model_validator(mode="after")
    def _selection(self) -> ReportTemplateCreate:
        if (chosen := _validated_sections(self.sections, None)) is not None:
            self.sections = chosen  # only a caller-set list; omission stays unset
        return self


class ReportTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    # Omitted keeps the stored sections. [], null and unknown keys are refused (422).
    sections: list[str] | SkipJsonSchema[None] = Field(
        default=None, description="Omit to keep the sections. Never empty."
    )
    # Explicit null clears the window back to the per-section defaults.
    window_days: int | None = Field(default=None, ge=7, le=365)
    # Move the definition to another person in this family (validated like create).
    member_id: uuid.UUID | SkipJsonSchema[None] = None
    # As on create: reviews the definition as edited. Any actual scope change pauses every
    # schedule on it; a review never resumes one.
    review_token: str | None = Field(default=None, min_length=1, max_length=REPORT_REVIEW_TOKEN_MAX)

    _sections_not_null = field_validator("sections", mode="before")(_reject_null_sections)
    _member_not_null = field_validator("member_id", mode="before")(_reject_null_member)

    @model_validator(mode="after")
    def _selection(self) -> ReportTemplateUpdate:
        if (chosen := _validated_sections(self.sections, None)) is not None:
            self.sections = chosen  # only a caller-set list; omission stays unset
        return self


class ReportTemplateOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    name: str
    sections: list[str]
    window_days: int | None = None
    created_at: datetime.datetime
    # Server-owned provenance: "doctor-v1" after a review, "legacy-safe-v1" for an older
    # safe-only definition, null otherwise.
    selection_policy_version: str | None = None


class ReportScheduleCreate(BaseModel):
    template_id: uuid.UUID
    # Where the (password-protected, time-boxed) report LINK is sent — the report
    # itself never rides the email.
    recipient_email: NormalizedEmail
    cadence: Literal["weekly", "fortnightly", "monthly"]

    @model_validator(mode="before")
    @classmethod
    def _no_keys_on_create(cls, data: Any) -> Any:
        # A device-sealed schedule's key is bound to the schedule id (ADR-0061), which a
        # create does not have yet: a tno_v3 schedule is created password-required and its
        # keys arrive on the update.
        if isinstance(data, dict) and "sealed_keys" in data:
            raise PydanticCustomError(
                "sealed_keys_on_update",
                "Set a sealed schedule's password with an update, after it is created.",
            )
        return data


class ReportScheduleUpdate(BaseModel):
    recipient_email: NormalizedEmail | None = None
    cadence: Literal["weekly", "fortnightly", "monthly"] | None = None
    active: bool | None = None
    # A new device-made password for a sealed schedule (also how a reseal_required one
    # is reactivated). Clears any prepared run.
    sealed_keys: SealedScheduleKeys | None = None


class ReportScheduleOut(BaseModel):
    id: uuid.UUID
    template_id: uuid.UUID
    member_id: uuid.UUID  # resolved from the template, for display
    template_name: str
    recipient_email: str
    cadence: str
    active: bool
    password_set: bool
    next_run_at: datetime.datetime
    last_run_at: datetime.datetime | None = None
    last_status: str = ""
    created_at: datetime.datetime
    # The "as of" time of its prepared run (if any).
    prepared_as_of: datetime.datetime | None = None


class ReportRecordItem(BaseModel):
    record_type: str
    title: str
    body: str | None = None
    date_precision: Literal["day", "year", "unknown"] | None = None
    occurred_on: datetime.date | None = None
    occurred_year: int | None = None
    ended_on: datetime.date | None = None
    occurred_on_approximate: bool = False
    is_hereditary: bool = False
    # Decrypted type-specific detail (Tier-1): allergy {reaction, severity}, medication
    # {dose, dose_unit, frequency, route, prescriber}. Lets a clinician see reaction/severity
    # and prescription specifics rather than just a title.
    details: dict | None = None


class ReportMeasurementItem(BaseModel):
    original_unit: str | None = None
    canonical_value: float | None = None
    canonical_value2: float | None = None
    canonical_unit: str | None = None
    canonical_status: str | None = None
    canonical_version: int | None = None
    metric_type: str
    custom_metric: str | None = None
    unit: str | None = None
    measured_at: datetime.datetime
    # Nullable: a reading's decrypted value can legitimately be absent/non-numeric — the
    # report skips those rather than failing to assemble the whole report.
    value: float | None = None
    value2: float | None = None
    # False: another source supplies that day's steps, calories or other per-day total
    # (ADR-0076), so a chart that adds the readings up must leave this one out.
    counted_in_day_total: bool = True


# Where a lab result's reference range came from: printed on the report, typed by the person,
# or our catalogue suggestion accepted unchanged. None = no range, or a result saved before
# sources were recorded (unknown, never guessed). Stored in the Tier-1 result payload.
LabRefSource = Literal["report", "user", "suggested"]


class ReportLabResultItem(BaseModel):
    analyte: str
    value: float | None = None
    # Qualitative result (e.g. "Negative"/"Positive") when there's no numeric value.
    value_text: str | None = None
    unit: str | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    # A "suggested" range is ours, not the lab's — the report must say so.
    ref_source: LabRefSource | None = None
    flag: str | None = None


class ReportLabPanelItem(BaseModel):
    panel_type: str
    panel_name: str
    collected_on: datetime.date
    fasting: bool = False
    results: list[ReportLabResultItem] = Field(default_factory=list)


class ReportTreatmentItem(BaseModel):
    """A cycle-based regimen as it appears in a physician report.

    The regimen name is the most sensitive string the report can carry — it IS a
    diagnosis — so a cycle flagged `exclude_from_processing` is filtered out upstream and
    never reaches this model. Where the person is in the course is included because it is
    the first thing a clinician asks.
    """

    regimen: str
    status: str
    started_on: datetime.date
    cycle_length_days: int
    cycles_planned: int | None = None
    current_cycle: int | None = None
    notes: str | None = None


class ReportSupplementItem(BaseModel):
    name: str
    brand: str | None = None
    dose: str | None = None
    dose_unit: str | None = None
    form: str | None = None
    frequency: str | None = None
    intake_timing: str | None = None
    # "supplement" | "medication" — so the client renders real medications (with route +
    # prescriber) in a distinct "Current medications" section, not lumped under Supplements.
    kind: str = "supplement"
    route: str | None = None
    prescriber: str | None = None


class ReportDocumentItem(BaseModel):
    filename: str
    display_name: str | None = None
    document_type: str
    document_date: datetime.date | None = None
    size_bytes: int


class ReportProfile(BaseModel):
    name: str
    sex: str | None = None
    birth_year: int | None = None
    is_deceased: bool = False
    deceased_on: datetime.date | None = None
    deceased_on_approximate: bool = False
    blood_type: str | None = None


class ReportCycleSummary(BaseModel):
    """A clinician-facing menstrual-cycle summary (computed from logged days)."""

    logged_days: int
    last_period_start: datetime.date | None = None
    avg_cycle_length: int | None = None
    avg_period_length: int | None = None
    regularity: str | None = None  # "regular" | "irregular" | None (too little data)
    recent_period_starts: list[datetime.date] = Field(default_factory=list)
    recent_symptoms: list[str] = Field(default_factory=list)


class ReportTriggerFinding(BaseModel):
    """One trigger/pattern-finder association in a report (presentation-shaped subset of
    ``TriggerFindingOut`` — the clinician sees the effect size + tier, not the raw stats)."""

    feature: str
    label: str
    tier: str  # strong | possible | none | insufficient
    odds_ratio: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    direction: str
    # Interrupted-time-series (med-change) shape: outcome mean before vs after the change.
    before: float | None = None
    after: float | None = None
    delta: float | None = None


class ReportTriggerPack(BaseModel):
    """One condition pack's trigger analysis in a report (locked packs included so the
    clinician sees how many more attacks are needed to unlock patterns)."""

    pack: str
    label: str
    status: str  # locked | ready
    # "case_crossover" (odds-ratio findings) | "interrupted_time_series" (before/after).
    mode: str = "case_crossover"
    attacks_logged: int
    attacks_needed: int
    window_days: int
    disclaimer: str
    findings: list[ReportTriggerFinding] = Field(default_factory=list)
    change_label: str | None = None  # ITS: the change analysed (e.g. "Sertraline 50→100 mg")
    # Metrics ("steps", "other:mood") left out: too many readings to open in one read.
    features_unavailable: list[str] = Field(default_factory=list)


class ReportFoodItem(BaseModel):
    """One diary entry within a report day (name + the headline macros)."""

    meal: str
    name: str
    calories: float | None = None
    protein_g: float | None = None
    carbs_g: float | None = None
    fat_g: float | None = None
    # How the row's numbers were arrived at. A clinician reading AI-estimated calories as
    # logged data is exactly the framing risk to avoid, so the
    # marker travels with the row rather than stopping at the patient's own screen.
    source: FoodEntrySource = FoodEntrySource.manual
    estimated: bool = False


class NutrientUpperReferenceOut(BaseModel):
    """One NIH/FNB reference upper-limit row (app/services/nutrient_interpretation.py)."""

    key: str
    amount: float | None = None
    unit: str
    min_age: int
    max_age: int | None = None
    population: Literal["general_adult"]
    source: Literal["NIH/FNB"]
    source_url: str
    scope: Literal["all_sources", "supplements", "preformed", "synthetic"]
    form: str | None = None
    availability: Literal["established", "not_established", "form_required"]
    version: str


class UpperLimitAssessmentOut(BaseModel):
    status: Literal["above", "within", "not_established", "not_assessable"]
    amount: float | None = None
    reference: NutrientUpperReferenceOut | None = None
    basis: Literal["recorded", "planned", "food_only"]
    reason: Literal[
        "above",
        "within",
        "no_reference",
        "form_unknown",
        "person_unknown",
        "intake_incomplete",
        "source_scope_missing",
    ]


class FoodNutrientDayOut(BaseModel):
    day: datetime.date
    # Unrounded food totals for the day, before any display rounding or chart decimation.
    nutrients: dict[str, float] = Field(default_factory=dict)
    assessments: dict[str, UpperLimitAssessmentOut] = Field(default_factory=dict)


class FoodNutrientInterpretationOut(BaseModel):
    """Recorded FOOD only: supplement intake is never added. The server's population is always
    unknown (assessments say person_unknown); clients compare the same day values locally only
    after an explicit general-adult choice. Twins: web/Android/iOS report and hub renderers."""

    basis: Literal["food_only"] = "food_only"
    reference_version: str
    references: list[NutrientUpperReferenceOut] = Field(default_factory=list)
    days: list[FoodNutrientDayOut] = Field(default_factory=list)
    # False when a day's food payload could not be read: never a complete zero.
    complete: bool = True


class ReportNutritionDay(BaseModel):
    day: datetime.date
    entries: list[ReportFoodItem] = Field(default_factory=list)
    total_calories: float | None = None
    total_protein_g: float | None = None
    total_carbs_g: float | None = None
    total_fat_g: float | None = None
    # Share of THIS day's calories that came from an estimate (0-1), so a reader can weigh
    # the day's totals without inspecting every row.
    estimated_share: float = 0.0
    # This day's full food nutrient totals and reference metadata (food only).
    nutrient_interpretation: FoodNutrientInterpretationOut | None = None


class ReportWorkoutExerciseItem(BaseModel):
    name: str
    # Compact per-set lines ("60 kg × 8", "5.2 km in 28:30") — display-ready, so the
    # three clients can't drift on volume math for a printed handout.
    sets: list[str] = Field(default_factory=list)


class ReportWorkoutItem(BaseModel):
    performed_on: datetime.date
    activity_type: str
    title: str | None = None
    duration_minutes: int | None = None
    duration_seconds: float | None = Field(
        default=None,
        description=(
            "Exact workout duration in seconds; null when unavailable. "
            "Prefer over legacy integer duration_minutes, including when zero."
        ),
    )
    distance_km: float | None = None
    exercises: list[ReportWorkoutExerciseItem] = Field(default_factory=list)


SleepDurationBasis = Literal["device", "reported", "unknown"]


class ReportSleepNight(BaseModel):
    night_of: datetime.date
    duration_min: float | None = None
    duration_basis: SleepDurationBasis = "unknown"
    in_bed_min: float | None = None
    legacy_duration_min: float | None = None
    quality: int | None = None
    awakenings: int | None = None


class ReportSleepSummary(BaseModel):
    nights_logged: int
    eligible_nights: int = 0
    avg_in_bed_min: float | None = None
    in_bed_nights: int = 0
    avg_duration_min: float | None = None
    avg_quality: float | None = None
    nights: list[ReportSleepNight] = Field(default_factory=list)


class ReportAssessmentItem(BaseModel):
    questionnaire_key: str
    label: str
    taken_on: datetime.date
    score: int
    max_score: int
    severity: str | None = None
    interpretation: str | None = None


class ReportImmunizationItem(BaseModel):
    """A structured vaccine dose (the Immunization model — the register the
    Immunisations page maintains), distinct from record_type=immunization free-text
    records; the report's Immunisations block shows both."""

    vaccine_code: str
    dose_number: int | None = None
    given_on: datetime.date | None = None
    provider: str | None = None
    lot: str | None = None


class ReportLifestyle(BaseModel):
    """Social-history block for the physician report — smoking + alcohol status only.
    DELIBERATELY excludes the drug-use fields and all free-text notes: those never
    leave through any report/share egress (per-share opt-in is a possible future,
    never a default)."""

    smoking_status: str | None = None
    smoking_quit_date: datetime.date | None = None
    smoke_free_days: int | None = None
    cigarettes_per_day: float | None = None
    smoking_years: float | None = None
    alcohol_units_per_week: float | None = None


class RenderPreferencesOut(BaseModel):
    """Resolved presentation snapshot, independent of the reader's account."""

    version: Literal[1] = 1
    country: str | None
    date_style: DateStyle
    time_style: TimeStyle
    date_order: Literal["dmy", "mdy", "ymd"]
    hour_cycle: Literal["h12", "h24"]
    timezone: str


class ReportOut(BaseModel):
    """The decrypted, read-only report a physician sees via a share link."""

    measurement_excluded_unconvertible: int = 0
    measurement_unavailable_reason: str | None = None

    member_name: str
    generated_at: datetime.datetime
    expires_at: datetime.datetime
    sections: list[str]
    window_days: int | None = None
    measurement_window: MeasurementWindowOut | None = None
    profile: ReportProfile | None = None
    records: list[ReportRecordItem] = Field(default_factory=list)
    measurements: list[ReportMeasurementItem] = Field(default_factory=list)
    measurement_summaries: list[SeriesSummaryOut] = Field(default_factory=list)
    # False when `measurements` holds BMI readings of someone under 18, whose BMI is never read
    # against the adult bands. Sent even when the profile section, and so the age, is off; a
    # report with no BMI reading says nothing about the person's age here.
    adult_bmi_bands: bool = True
    labs: list[ReportLabPanelItem] = Field(default_factory=list)
    immunizations: list[ReportImmunizationItem] = Field(default_factory=list)
    hereditary: list[HereditaryRiskItem] = Field(default_factory=list)
    supplements: list[ReportSupplementItem] = Field(default_factory=list)
    treatments: list[ReportTreatmentItem] = Field(default_factory=list)
    lifestyle: ReportLifestyle | None = None
    nutrition: list[ReportNutritionDay] = Field(default_factory=list)
    exercise: list[ReportWorkoutItem] = Field(default_factory=list)
    sleep: ReportSleepSummary | None = None
    assessments: list[ReportAssessmentItem] = Field(default_factory=list)
    documents: list[ReportDocumentItem] = Field(default_factory=list)
    cycle: ReportCycleSummary | None = None
    triggers: list[ReportTriggerPack] = Field(default_factory=list)
    # One plain sentence naming AI involvement, shown above the food diary. Empty unless the
    # window actually contains model-estimated rows — the EU AI Act Art. 50 disclosure
    # has to reach whoever READS the numbers, not just whoever
    # entered them.
    nutrition_note: str = ""
    # A shared hub (egress mode). Imported lazily to avoid a schemas↔hubs cycle.
    hub: HubShareOut | None = None


class ReportPreviewOut(BaseModel):
    """What the doctor will see, plus a ten-minute receipt that only a link mint
    or template review of exactly this scope accepts. The receipt is not a session or a link."""

    report: ReportOut
    review_token: str
    review_expires_at: datetime.datetime


class ReportReviewErrorDetail(BaseModel):
    code: Literal["report_review_required", "report_changed"]
    message: str


class ReportReviewErrorResponse(BaseModel):
    """409: the mint/template needs a (new) review. Nothing was created or sent."""

    detail: ReportReviewErrorDetail


# A day-unit recurrence may span a whole year, because cycle-based treatments legitimately
# do: six-monthly denosumab, annual zoledronic acid. The old flat cap of 120 made the
# Treatments "add infusion reminders" control 422 for exactly those regimens.
# Coarser units keep the tighter cap — 366 months would be a 30-year series.
_MAX_RECURRENCE_INTERVAL_DAYS = 366
_MAX_RECURRENCE_INTERVAL_OTHER = 120


def _event_timezone(value: str | None) -> str | None:
    if value is not None and not is_valid_timezone(value):
        raise ValueError("unknown timezone")
    return value


# The zone an event's ``scheduled_time`` is a wall clock in.
EventTimezone = Annotated[str | None, AfterValidator(_event_timezone)]
_EVENT_TIMEZONE_NOTE = (
    "IANA timezone `scheduled_time` is in, e.g. 'Europe/London'. Null: no stored zone, so a "
    "reminder is delivered by day, not at its time."
)


_EVENT_SCREENING_KEY_NOTE = (
    "For event_type 'screening': which screening of the catalog it is. Only an event with this "
    "set counts on the Screening page. Ignored for other types."
)


def _known_screening(value: str | None) -> str | None:
    if value is not None and value not in SCREENINGS:
        raise ValueError("unknown screening")
    return value


ScreeningKey = Annotated[str | None, AfterValidator(_known_screening)]

_EVENT_IS_REMINDER_NOTE = (
    "For event_type 'other': a custom reminder, not an appointment. Ignored for other types."
)
_EVENT_REMIND_NOTE = "Whether this event's reminder is on. Off keeps the event and sends nothing."


def _check_recurrence_interval(interval: int | None, unit: RecurrenceUnit | None) -> None:
    if interval is None:
        return
    cap = (
        _MAX_RECURRENCE_INTERVAL_DAYS
        if unit == RecurrenceUnit.day
        else _MAX_RECURRENCE_INTERVAL_OTHER
    )
    if interval > cap:
        raise ValueError(
            f"recurrence_interval must be at most {cap} for {(unit or RecurrenceUnit.day).value}"
        )


class EventCreate(BaseModel):
    member_id: uuid.UUID
    event_type: EventType = EventType.appointment
    scheduled_for: datetime.date
    scheduled_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    timezone: EventTimezone = Field(default=None, max_length=64, description=_EVENT_TIMEZONE_NOTE)
    title: ClinicalText
    notes: ClinicalText | None = None
    location: ClinicalText | None = None
    recurrence_interval: int | None = Field(default=None, ge=1, le=366)
    recurrence_unit: RecurrenceUnit | None = None
    recurrence_weekdays: str | None = Field(default=None, pattern=r"^[0-6](,[0-6])*$")
    recurrence_until: datetime.date | None = None
    recurrence_count: int | None = Field(default=None, ge=1, le=1000)
    reminder_days_before: int = Field(default=7, ge=0, le=365)
    record_id: uuid.UUID | None = None
    metric_type: MetricType | None = None
    custom_metric: str | None = Field(default=None, max_length=60)
    # For event_type=assessment: which questionnaire this reminder re-takes (catalog key).
    questionnaire_key: str | None = Field(default=None, max_length=40)
    screening_key: ScreeningKey = Field(default=None, description=_EVENT_SCREENING_KEY_NOTE)
    is_reminder: bool | None = Field(default=None, description=_EVENT_IS_REMINDER_NOTE)

    @model_validator(mode="after")
    def _bound_recurrence(self) -> EventCreate:
        _check_recurrence_interval(self.recurrence_interval, self.recurrence_unit)
        return self


class EventUpdate(BaseModel):
    event_type: EventType | None = None
    scheduled_for: datetime.date | None = None
    scheduled_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    timezone: EventTimezone = Field(default=None, max_length=64, description=_EVENT_TIMEZONE_NOTE)
    title: ClinicalText | None = None
    notes: ClinicalText | None = None
    location: ClinicalText | None = None
    recurrence_interval: int | None = Field(default=None, ge=1, le=366)
    recurrence_unit: RecurrenceUnit | None = None
    recurrence_weekdays: str | None = Field(default=None, pattern=r"^[0-6](,[0-6])*$")
    recurrence_until: datetime.date | None = None
    recurrence_count: int | None = Field(default=None, ge=1, le=1000)
    reminder_days_before: int | None = Field(default=None, ge=0, le=365)
    status: EventStatus | None = None
    metric_type: MetricType | None = None
    custom_metric: str | None = Field(default=None, max_length=60)
    questionnaire_key: str | None = Field(default=None, max_length=40)
    screening_key: ScreeningKey = Field(default=None, description=_EVENT_SCREENING_KEY_NOTE)
    is_reminder: bool | None = Field(default=None, description=_EVENT_IS_REMINDER_NOTE)
    remind: bool | None = Field(default=None, description=_EVENT_REMIND_NOTE)

    @field_validator(
        "event_type",
        "scheduled_for",
        "title",
        "reminder_days_before",
        "status",
        "is_reminder",
        "remind",
    )
    @classmethod
    def _required_fields_not_null(
        cls, value: EventType | EventStatus | datetime.date | str | int | None
    ) -> EventType | EventStatus | datetime.date | str | int:
        return _require_non_null(value)

    @model_validator(mode="after")
    def _bound_recurrence(self) -> EventUpdate:
        _check_recurrence_interval(self.recurrence_interval, self.recurrence_unit)
        return self


class EventResolve(BaseModel):
    """Resolve a scheduled event to a final outcome (attended/cancelled/missed)."""

    status: EventStatus
    # The date of the occurrence the person saw: a repeating reminder's row moves on.
    scheduled_for: datetime.date


class EventOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    record_id: uuid.UUID | None
    supplement_id: uuid.UUID | None = Field(default=None, json_schema_extra={"readOnly": True})
    treatment_cycle_id: uuid.UUID | None = Field(default=None, json_schema_extra={"readOnly": True})
    exclude_from_processing: bool = Field(default=False, json_schema_extra={"readOnly": True})
    # Its own marker OR a private linked record/supplement/treatment/document: glanceable
    # surfaces (widgets, watch) show a neutral title when true.
    effective_private: bool = Field(default=False, json_schema_extra={"readOnly": True})
    event_type: EventType
    is_reminder: bool = Field(
        default=False,
        description="A reminder (a self-logging type or a custom one), not an appointment.",
    )
    remind: bool = Field(default=True, description=_EVENT_REMIND_NOTE)
    scheduled_for: datetime.date
    scheduled_time: str | None
    timezone: str | None = Field(default=None, description=_EVENT_TIMEZONE_NOTE)
    status: EventStatus
    completed_on: datetime.date | None
    recurrence_interval: int | None
    recurrence_unit: RecurrenceUnit | None
    recurrence_weekdays: str | None = None
    recurrence_until: datetime.date | None = None
    recurrence_count: int | None = None
    reminder_days_before: int
    title: str
    notes: str | None
    location: str | None
    metric_type: MetricType | None
    custom_metric: str | None = None
    questionnaire_key: str | None = None
    screening_key: str | None = Field(default=None, description=_EVENT_SCREENING_KEY_NOTE)
    # Email-in document link and opaque ICS UID hash (Tier-0).
    document_id: uuid.UUID | None = None
    external_uid_hash: str | None = None
    # When this event's reminder is due; null once the event is resolved. The day is civil, in the
    # event's zone, else the account's, else ``viewer_tz``, else UTC.
    reminder_due_at: datetime.datetime | None = Field(
        default=None, json_schema_extra={"readOnly": True}
    )
    reminder_due_on: datetime.date | None = Field(
        default=None, json_schema_extra={"readOnly": True}
    )
    created_at: datetime.datetime


class EpisodeCreate(BaseModel):
    """A bounded symptom event (attack/flare). The kind is deliberately part of the
    ENCRYPTED payload — an episode kind is a diagnosis, so it never rides Tier-0."""

    member_id: uuid.UUID
    started_at: datetime.datetime
    ended_at: datetime.datetime | None = None  # NULL = ongoing
    kind: str = Field(max_length=40)  # migraine | asthma_attack | ibd_flare | … | custom
    severity: int | None = Field(default=None, ge=0, le=10)
    notes: str | None = Field(default=None, max_length=4000)
    # Per-kind extras (aura "yes", trigger tags, …) — open string map, like record details.
    fields: dict[ClinicalText, ClinicalText] | None = None


class EpisodeUpdate(BaseModel):
    """Partial update — most commonly ending an ongoing episode."""

    started_at: datetime.datetime | None = None
    ended_at: datetime.datetime | None = None
    kind: str | None = Field(default=None, max_length=40)
    severity: int | None = Field(default=None, ge=0, le=10)
    notes: str | None = Field(default=None, max_length=4000)
    fields: dict[ClinicalText, ClinicalText] | None = None


class EpisodeOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    started_at: datetime.datetime
    ended_at: datetime.datetime | None
    kind: str
    severity: int | None = None
    notes: str | None = None
    fields: dict[str, str] | None = None


def _blank_uuid_to_none(v: object) -> object:
    """Android's Gson omits null fields from a PATCH body, so a client that wants to
    CLEAR a typed nullable id/date sends "" instead. Normalise a blank string to NULL
    *before* uuid/date parsing (which would otherwise 422 on "") — mirrors the
    `""`-clears convention the string fields already rely on."""
    return None if isinstance(v, str) and not v.strip() else v


CareProviderRole = Literal["care_provider", "emergency_contact"]


class InvalidEmergencyContactDetail(BaseModel):
    code: Literal["invalid_emergency_contact"]
    message: Literal["Choose a person and enter a name and phone number for an emergency contact."]


class CareProviderValidationErrorOut(BaseModel):
    detail: InvalidEmergencyContactDetail | str | list[ValidationIssue]


def _trim_contact_relationship(value: object) -> object:
    return value.strip() or None if isinstance(value, str) else value


class CareProviderCreate(BaseModel):
    """A care-team entry (doctor/clinic/pharmacy/dentist). EVERYTHING identifying is
    Tier-1 — a provider's *specialty* is a condition-class discriminator, so name,
    specialty and contact details all ride the encrypted payload; grouping/filtering
    happens client-side over the decrypted list."""

    member_id: uuid.UUID | None = None  # NULL = serves the whole family (GP, pharmacy)
    name: str = Field(max_length=200)
    specialty: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=4000)
    # Conditions this provider treats (optional context; Tier-0 join rows).
    record_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    roles: list[CareProviderRole] = Field(default_factory=lambda: ["care_provider"])
    contact_relationship: str | None = Field(default=None, max_length=100)

    _norm_member = field_validator("member_id", mode="before")(_blank_uuid_to_none)
    _norm_relationship = field_validator("contact_relationship", mode="before")(
        _trim_contact_relationship
    )


class CareProviderUpdate(BaseModel):
    member_id: uuid.UUID | None = None
    name: str | None = Field(default=None, max_length=200)
    specialty: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=4000)
    # Replace-set when present ([] clears — the reminder_times convention).
    record_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    # exclude_unset preserves omission; explicit null is invalid, [] clears.
    roles: list[CareProviderRole] = Field(default_factory=list)
    contact_relationship: str | None = Field(default=None, max_length=100)

    _norm_member = field_validator("member_id", mode="before")(_blank_uuid_to_none)
    _norm_relationship = field_validator("contact_relationship", mode="before")(
        _trim_contact_relationship
    )


class CareProviderOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID | None
    name: str
    specialty: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    notes: str | None = None
    record_ids: list[uuid.UUID] = Field(default_factory=list)
    roles: list[CareProviderRole] = Field(default_factory=lambda: ["care_provider"])
    contact_relationship: str | None = None
    created_at: datetime.datetime


class InsurancePolicyCreate(BaseModel):
    """An insurance/cover policy. Tier-0 is only the renewal date (drives the
    renewal countdown without a key); insurer/policy numbers + the financial figures
    (deductible/out-of-pocket max/premium) that power the tracker are Tier-1."""

    member_id: uuid.UUID | None = None  # NULL = family-wide policy
    renewal_date: datetime.date | None = None
    insurer: str = Field(min_length=1, max_length=200)
    policy_number: str | None = Field(default=None, max_length=100)
    member_number: str | None = Field(default=None, max_length=100)
    coverage_notes: str | None = Field(default=None, max_length=4000)
    # Enhanced (Tier-1) — optional; feed the Overview deductible/out-of-pocket tracker.
    plan_name: str | None = Field(default=None, max_length=200)
    group_number: str | None = Field(default=None, max_length=100)
    coverage_type: str | None = Field(default=None, max_length=30)  # medical/dental/vision/…
    premium: RequestNumber | None = None
    deductible: RequestNumber | None = None
    out_of_pocket_max: RequestNumber | None = None
    currency: str | None = Field(default=None, max_length=8)

    _norm_nullable = field_validator("member_id", "renewal_date", mode="before")(
        _blank_uuid_to_none
    )


class InsurancePolicyUpdate(BaseModel):
    member_id: uuid.UUID | None = None
    renewal_date: datetime.date | None = None
    insurer: str | None = Field(default=None, min_length=1, max_length=200)
    policy_number: str | None = Field(default=None, max_length=100)
    member_number: str | None = Field(default=None, max_length=100)
    coverage_notes: str | None = Field(default=None, max_length=4000)
    plan_name: str | None = Field(default=None, max_length=200)
    group_number: str | None = Field(default=None, max_length=100)
    coverage_type: str | None = Field(default=None, max_length=30)
    premium: RequestNumber | None = None
    deductible: RequestNumber | None = None
    out_of_pocket_max: RequestNumber | None = None
    currency: str | None = Field(default=None, max_length=8)

    _norm_nullable = field_validator("member_id", "renewal_date", mode="before")(
        _blank_uuid_to_none
    )


class InsurancePolicyOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID | None
    renewal_date: datetime.date | None
    insurer: str
    policy_number: str | None = None
    member_number: str | None = None
    coverage_notes: str | None = None
    plan_name: str | None = None
    group_number: str | None = None
    coverage_type: str | None = None
    premium: float | None = None
    deductible: float | None = None
    out_of_pocket_max: float | None = None
    currency: str | None = None
    created_at: datetime.datetime


# --- insurance claims (a claim made against a policy) ------------------------


class InsuranceClaimCreate(BaseModel):
    """A claim against a policy. Tier-0: dates/status + the links; Tier-1: amounts,
    provider, claim number, notes."""

    member_id: uuid.UUID | None = None
    policy_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None  # attached EOB / claim form
    service_date: datetime.date | None = None
    status: str = Field(default="submitted", max_length=30)
    provider: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    claim_number: str | None = Field(default=None, max_length=100)
    billed_amount: RequestNumber | None = None
    allowed_amount: RequestNumber | None = None
    insurer_paid: RequestNumber | None = None
    patient_owes: RequestNumber | None = None
    currency: str | None = Field(default=None, max_length=8)
    notes: str | None = Field(default=None, max_length=4000)

    _norm_nullable = field_validator(
        "member_id", "policy_id", "document_id", "service_date", mode="before"
    )(_blank_uuid_to_none)


class InsuranceClaimUpdate(BaseModel):
    member_id: uuid.UUID | None = None
    policy_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    service_date: datetime.date | None = None
    status: str | None = Field(default=None, max_length=30)
    provider: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    claim_number: str | None = Field(default=None, max_length=100)
    billed_amount: RequestNumber | None = None
    allowed_amount: RequestNumber | None = None
    insurer_paid: RequestNumber | None = None
    patient_owes: RequestNumber | None = None
    currency: str | None = Field(default=None, max_length=8)
    notes: str | None = Field(default=None, max_length=4000)

    _norm_nullable = field_validator(
        "member_id", "policy_id", "document_id", "service_date", mode="before"
    )(_blank_uuid_to_none)


class InsuranceClaimOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID | None
    policy_id: uuid.UUID | None
    document_id: uuid.UUID | None
    service_date: datetime.date | None
    status: str
    provider: str | None = None
    description: str | None = None
    claim_number: str | None = None
    billed_amount: float | None = None
    allowed_amount: float | None = None
    insurer_paid: float | None = None
    patient_owes: float | None = None
    currency: str | None = None
    notes: str | None = None
    created_at: datetime.datetime


# --- out-of-pocket medical expenses -----------------------------------------


class MedicalExpenseCreate(BaseModel):
    """An out-of-pocket medical cost. Tier-0: date/category/reimbursable + the links;
    Tier-1: the amount, who it was paid to, any reimbursed amount, notes."""

    member_id: uuid.UUID | None = None
    policy_id: uuid.UUID | None = None
    claim_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None  # attached receipt
    expense_date: datetime.date
    category: str = Field(default="other", max_length=30)
    reimbursable: bool = False
    amount: RequestNumber = Field(ge=0)
    currency: str | None = Field(default=None, max_length=8)
    paid_to: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=4000)
    reimbursed_amount: RequestNumber | None = None

    _norm_nullable = field_validator(
        "member_id", "policy_id", "claim_id", "document_id", mode="before"
    )(_blank_uuid_to_none)


class MedicalExpenseUpdate(BaseModel):
    member_id: uuid.UUID | None = None
    policy_id: uuid.UUID | None = None
    claim_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    expense_date: datetime.date | None = None
    category: str | None = Field(default=None, max_length=30)
    reimbursable: bool | None = None
    amount: RequestNumber | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=8)
    paid_to: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=4000)
    reimbursed_amount: RequestNumber | None = None

    _norm_nullable = field_validator(
        "member_id", "policy_id", "claim_id", "document_id", mode="before"
    )(_blank_uuid_to_none)


class MedicalExpenseOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID | None
    policy_id: uuid.UUID | None
    claim_id: uuid.UUID | None
    document_id: uuid.UUID | None
    expense_date: datetime.date
    category: str
    reimbursable: bool
    amount: float
    currency: str | None = None
    paid_to: str | None = None
    description: str | None = None
    notes: str | None = None
    reimbursed_amount: float | None = None
    created_at: datetime.datetime


class NewbornLogCreate(BaseModel):
    """One newborn-care entry (feed/pump/nappy). Mirrors PregnancyLog: Tier-0 =
    kind + interval timing; the details (side, volume, nappy type) are Tier-1."""

    member_id: uuid.UUID  # the BABY the entry is about
    kind: str = Field(max_length=20)  # nursing | bottle | pump | diaper
    started_at: datetime.datetime
    ended_at: datetime.datetime | None = None  # NULL = ongoing (a running nursing timer)
    side: str | None = Field(default=None, max_length=10)  # left | right | both
    volume_ml: RequestNumber | None = Field(default=None, ge=0, le=2000)
    diaper: str | None = Field(default=None, max_length=10)  # wet | dirty | both
    notes: str | None = Field(default=None, max_length=2000)


class NewbornLogUpdate(BaseModel):
    """Partial update — most commonly ending a running nursing timer."""

    started_at: datetime.datetime | None = None
    ended_at: datetime.datetime | None = None
    side: str | None = Field(default=None, max_length=10)
    volume_ml: RequestNumber | None = Field(default=None, ge=0, le=2000)
    diaper: str | None = Field(default=None, max_length=10)
    notes: str | None = Field(default=None, max_length=2000)


class NewbornLogOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    kind: str
    started_at: datetime.datetime
    ended_at: datetime.datetime | None
    side: str | None = None
    volume_ml: float | None = None
    diaper: str | None = None
    notes: str | None = None


class BreakGlassGrantCreate(BaseModel):
    """A standing emergency-access pre-authorisation to a connected family. All operational
    config — no health data. `include_private` (Tier-2 opt-in) defaults False."""

    member_id: uuid.UUID
    connection_id: uuid.UUID
    sections: list[str] = Field(default_factory=list)  # subset of REPORT_SECTIONS; empty = all
    delay_hours: int = Field(default=24, ge=0, le=168)  # veto window (0–7 days)
    include_private: bool = False
    link_expires_days: int = Field(default=7, ge=1, le=365)
    # A device-held (tno_v3) family: the first emergency key epoch.
    emergency_keys: EmergencyKeys | None = None


class BreakGlassGrantUpdate(BaseModel):
    sections: list[str] | None = None
    delay_hours: int | None = Field(default=None, ge=0, le=168)
    include_private: bool | None = None
    link_expires_days: int | None = Field(default=None, ge=1, le=365)
    active: bool | None = None
    # A new emergency key epoch (after a release, or a changed private scope).
    emergency_keys: EmergencyKeys | None = None


class BreakGlassLiveReleaseOut(BaseModel):
    """What an emergency link already released under a grant, and still open, carries.
    Saving a grant whose new terms leave out a section here, or turn private items off while
    ``include_private`` is true, ends that link; the owner's grant dialog asks first. ``sections``
    is the union over every live link, in canonical order; ``[]`` means a released scope this
    server no longer knows, which any change of sections or private items ends."""

    sections: list[str]
    include_private: bool


class BreakGlassGrantOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    member_name: str | None = None
    connection_id: uuid.UUID
    other_family_name: str | None = None  # the grantee family (Tier-0)
    sections: list[str]
    delay_hours: int
    include_private: bool
    link_expires_days: int
    active: bool
    created_at: datetime.datetime
    # Device-sealed emergency copy (tno_v3): the key epoch, whether a new one is needed
    # (none yet, or the current one was released), and the snapshot's "as of" time.
    key_epoch: int = 0
    rekey_required: bool = False
    snapshot_as_of: datetime.datetime | None = None
    # The owner family's sealed approval of these settings (b64u), checked by its devices
    # before they make new emergency keys. Null on the grantee side and when none is stored.
    sealed_approval: str | None = None
    # True only when the CALLER created this grant: the one login that may send its emergency
    # keys (others get 403 ``private_keys_creator_only``). Always false on the grantee side.
    can_set_keys: bool = False
    # Set on the owner family's reads only, while a released link is live.
    live_release: BreakGlassLiveReleaseOut | None = None


class BreakGlassRequestCreate(BaseModel):
    member_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=300)


class BreakGlassRequestOut(BaseModel):
    id: uuid.UUID
    grant_id: uuid.UUID
    member_id: uuid.UUID
    member_name: str | None = None
    requester_family_name: str | None = None
    sections: list[str] = Field(default_factory=list)
    include_private: bool = False
    status: str
    reason: str | None = None
    veto_deadline: datetime.datetime
    released_at: datetime.datetime | None = None
    created_at: datetime.datetime
    # The release (ADR-0061): the wrapped shares and the sealed copy's token, returned to the
    # grantee once, on the resolve that releases (or reissues) it.
    emergency: EmergencyReleaseOut | None = None


class TreatmentStatus(str, enum.Enum):
    """The one definition of a treatment's lifecycle.

    It used to be spelled out four times — a set in `app/api/treatment.py` plus a literal
    array in each of web/Android/iOS — which is three chances to drift. Shipping it as an
    enum puts it in `openapi.json`, so the clients generate from it and the twin drift
    tests can assert the four lists still match."""

    active = "active"
    completed = "completed"
    paused = "paused"
    stopped = "stopped"


# A treatment cannot have started before modern oncology records, and scheduling one more
# than a couple of years out is a typo, not a plan. Without these the audit stored
# `0001-01-01` and the row rendered as "C739853D1".
TREATMENT_MIN_START = datetime.date(1900, 1, 1)
TREATMENT_MAX_START_YEARS_AHEAD = 2


def _validate_treatment_start(value: datetime.date) -> datetime.date:
    horizon = datetime.date.today() + datetime.timedelta(days=366 * TREATMENT_MAX_START_YEARS_AHEAD)
    if value < TREATMENT_MIN_START or value > horizon:
        raise ValueError(
            f"started_on must be between {TREATMENT_MIN_START.isoformat()} and "
            f"{horizon.isoformat()}"
        )
    return value


TreatmentStartDate = Annotated[datetime.date, AfterValidator(_validate_treatment_start)]


class TreatmentCycleCreate(BaseModel):
    """A cycle-based treatment regimen (chemo/biologics). The schedule is Tier-0 (so the
    current cycle/day computes client-side); the regimen name — a diagnosis in a word — is
    Tier-1 and never reaches notification text."""

    member_id: uuid.UUID
    started_on: TreatmentStartDate
    cycle_length_days: int = Field(ge=1, le=365)
    cycles_planned: int | None = Field(default=None, ge=1, le=99)
    status: TreatmentStatus = TreatmentStatus.active
    regimen: str = Field(min_length=1, max_length=120)  # e.g. FOLFOX, R-CHOP, Humira
    notes: str | None = Field(default=None, max_length=4000)
    # Tier-2 "Keep private" — see app/models/treatment.py.
    exclude_from_processing: bool = False


class TreatmentCycleUpdate(BaseModel):
    started_on: TreatmentStartDate | None = None
    cycle_length_days: int | None = Field(default=None, ge=1, le=365)
    cycles_planned: int | None = Field(default=None, ge=1, le=99)
    status: TreatmentStatus | None = None
    regimen: str | None = Field(default=None, min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    exclude_from_processing: bool | None = None


class TreatmentCycleOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    started_on: datetime.date
    cycle_length_days: int
    cycles_planned: int | None
    status: TreatmentStatus
    regimen: str
    notes: str | None = None
    exclude_from_processing: bool = False
    # The infusion-day reminder series armed for this cycle, if any. The client cannot
    # derive this locally, and it is what makes the bell a toggle instead of a button that
    # silently forks a new series on every press.
    reminders_event_id: uuid.UUID | None = None
    created_at: datetime.datetime


class GeneticVariantCreate(BaseModel):
    """A structured genetics result. The most identifying data class in the app, so
    everything clinical is Tier-1; only member/date/the Tier-2 flag are plaintext.
    Variant data defaults to `exclude_from_processing=True` (Tier-2) — no agent path
    reads it unless the user explicitly opts a row in."""

    member_id: uuid.UUID
    tested_on: datetime.date | None = None
    gene: str = Field(min_length=1, max_length=40)  # e.g. BRCA1, HFE, MTHFR
    variant: str | None = Field(default=None, max_length=200)  # HGVS / rsID / c./p. notation
    zygosity: str | None = Field(default=None, max_length=40)  # heterozygous | homozygous | …
    classification: str | None = Field(default=None, max_length=60)  # ACMG 5-tier (free text)
    condition: str | None = Field(default=None, max_length=200)  # associated condition
    lab: str | None = Field(default=None, max_length=200)  # testing lab / product
    notes: str | None = Field(default=None, max_length=4000)
    exclude_from_processing: bool = True


class GeneticVariantUpdate(BaseModel):
    tested_on: datetime.date | None = None
    gene: str | None = Field(default=None, min_length=1, max_length=40)
    variant: str | None = Field(default=None, max_length=200)
    zygosity: str | None = Field(default=None, max_length=40)
    classification: str | None = Field(default=None, max_length=60)
    condition: str | None = Field(default=None, max_length=200)
    lab: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)
    exclude_from_processing: bool | None = None


class GeneticVariantOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    tested_on: datetime.date | None
    exclude_from_processing: bool
    gene: str
    variant: str | None = None
    zygosity: str | None = None
    classification: str | None = None
    condition: str | None = None
    lab: str | None = None
    notes: str | None = None
    created_at: datetime.datetime


class DomainFreshness(BaseModel):
    """Per-domain activity summary — Tier-0 counts + most-recent date only."""

    count: int
    last: datetime.date | None = None


class MemberDataQuality(BaseModel):
    member_id: uuid.UUID
    is_deceased: bool = False
    missing_demographics: list[str]  # subset of ["sex", "birth_year"]
    # Stored before today's checks: subset of ["impossible_dates", "ancestry_loop"].
    problems: list[str]
    domains: dict[str, DomainFreshness]


class DataQualityOut(BaseModel):
    """The data-quality console payload. Built WITHOUT any boundary open —
    everything here is Tier-0 metadata (see app/api/data_quality.py)."""

    members: list[MemberDataQuality]
    documents_pending: int
    documents_failed: int
    documents_skipped: int
    overdue_events: int


# Only the patient AI-assistant connector stamps the
# ``assistant`` provenance, server-side. Every client-supplied ``source`` refuses it, so no
# app, PAT or device sync can pass its own entries off as the assistant's (or the reverse).
# The connector validates with this context key set; a request body never carries a context.
ASSISTANT_SOURCE_CONTEXT = "mcp_assistant_write"


def _refuse_assistant_source(value: Any, info: ValidationInfo) -> Any:
    raw = getattr(value, "value", value)
    if (
        isinstance(raw, str)
        and raw.strip().casefold() == ObservationSource.assistant.value
        and not (info.context and info.context.get(ASSISTANT_SOURCE_CONTEXT))
    ):
        raise ValueError("source 'assistant' is set only by the AI assistant connector")
    return value


ClientObservationSource = Annotated[ObservationSource, AfterValidator(_refuse_assistant_source)]
ClientSourceText = Annotated[str, AfterValidator(_refuse_assistant_source)]


class MeasurementCreate(BaseModel):
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None = Field(
        default=None, max_length=60, description="Canonical name when metric_type is 'other'."
    )
    unit: str | None = Field(default=None, max_length=20)
    measured_at: datetime.datetime | None = None  # optional — defaults to now
    value: RequestNumber
    value2: RequestNumber | None = None  # e.g. diastolic for blood_pressure
    notes: ClinicalText | None = None
    source: ClientObservationSource = ObservationSource.manual
    # Per-reading originating app under the integration (Health Connect writer, etc.), as a
    # friendly label. Tier-0. Set by the mobile sync per row; null otherwise.
    source_app: str | None = Field(default=None, max_length=120)
    document_id: uuid.UUID | None = Field(
        default=None,
        description="The document this reading was read from: one of the same person's. "
        "A document that no longer exists is not linked. Batch uploads ignore it.",
    )
    total_day: datetime.date | None = Field(
        default=None,
        description="The calendar day a running total (such as steps) counts, in the sender's "
        "time zone. With `overwrite`, it also replaces the total the same writer stored for that "
        "day at another time. Only batch uploads use it.",
    )
    # On re-import, replace any existing reading at the same (member, metric, time) instead
    # of adding a duplicate — used by the document-review flow.
    overwrite: bool = False

    @model_validator(mode="before")
    @classmethod
    def _reject_canonical_fields(cls, value: object) -> object:
        from app.schemas.measurement_reference import reject_measurement_canonical_fields

        return reject_measurement_canonical_fields(value)

    @field_validator("measured_at")
    @classmethod
    def _not_in_future(cls, v: datetime.datetime | None) -> datetime.datetime | None:
        """A reading can't be taken in the future. Allow a small grace for client/
        device clock skew; covers both the single and batch ingest endpoints."""
        if v is None:
            return v
        candidate = v if v.tzinfo is not None else v.replace(tzinfo=datetime.UTC)
        now = datetime.datetime.now(tz=datetime.UTC)
        if candidate > now + datetime.timedelta(minutes=5):
            raise ValueError("measured_at cannot be in the future")
        return v

    @model_validator(mode="after")
    def _total_day_holds_the_reading(self) -> MeasurementCreate:
        """No time zone puts a reading more than one calendar day from its UTC date."""
        if self.total_day is not None:
            at = self.measured_at or datetime.datetime.now(tz=datetime.UTC)
            utc_day = (at.astimezone(datetime.UTC) if at.tzinfo else at).date()
            if abs((utc_day - self.total_day).days) > 1:
                raise ValueError("measured_at is not on total_day")
        return self

    @model_validator(mode="after")
    def _canonicalise_and_bound(self, info: ValidationInfo) -> MeasurementCreate:
        """Preflight supported units and hard bounds on measurement requests.

        Single create, each `/batch` item and v1 adapters use this model. Machine
        batches supply an internal context for provider spelling lookup; raw unit
        text is retained. The shared encrypted writer independently enforces policy.

        Only HARD bounds are enforced. The soft band is advisory and is published on
        ``/measurement-bounds`` for clients to confirm against — a real fever or
        hypertensive crisis must stay loggable.
        """
        from pydantic_core import PydanticCustomError

        from app.services.measurement_units import (
            MeasurementRefusal,
            measurement_ingest_unit,
            prepare_measurement_value,
        )

        try:
            unit = (
                measurement_ingest_unit(self.metric_type, self.unit)
                if info.context and info.context.get("measurement_ingest")
                else self.unit
            )
            prepare_measurement_value(self.metric_type, self.value, self.value2, unit)
        except MeasurementRefusal as refusal:
            raise PydanticCustomError(
                refusal.detail["code"],
                "Measurement entry refused",
                {"measurement_refusal": refusal.detail},
            ) from None
        return self


class MeasurementUpdate(BaseModel):
    """Edit one reading (tabular CRUD). Only fields explicitly sent change; sending `value2`
    or `notes` as null clears them (resolved via exclude_unset).

    Bounds and unit canonicalisation can't be applied here — the metric isn't in the payload,
    so the endpoint re-checks against the stored row's metric (see ``update_measurement``).
    """

    value: RequestNumber | None = None
    value2: RequestNumber | None = None
    # Same cap as MeasurementCreate: the column is String(20), and an over-long edit was a
    # Postgres truncation 500 rather than a 422.
    unit: str | None = Field(default=None, max_length=20)
    measured_at: datetime.datetime | None = None
    notes: ClinicalText | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_canonical_fields(cls, value: object) -> object:
        from app.schemas.measurement_reference import reject_measurement_canonical_fields

        return reject_measurement_canonical_fields(value)

    @field_validator("measured_at")
    @classmethod
    def _not_in_future(cls, v: datetime.datetime | None) -> datetime.datetime | None:
        """Editing must honour the same no-future rule the create path does — the web edit
        dialog had no `max` on its input and could back-date a reading forwards."""
        if v is None:
            return v
        candidate = v if v.tzinfo is not None else v.replace(tzinfo=datetime.UTC)
        if candidate > datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(minutes=5):
            raise ValueError("measured_at cannot be in the future")
        return v

    @model_validator(mode="after")
    def _value_not_explicitly_null(self) -> MeasurementUpdate:
        """`value` defaults to None to mean "unchanged", but a reading MUST have a value: an
        explicit ``{"value": null}`` used to slip past the update path into the aggregation
        code and raise, returning a 500 (which carries no CORS headers, so the SPA read it as
        "offline"). Reject it as a 422 instead. Distinguished from "unset" via the
        fields that were actually provided."""
        if "value" in self.model_fields_set and self.value is None:
            raise ValueError("value cannot be null — omit it to leave the reading unchanged")
        return self


class IdempotentReplayOut(BaseModel):
    """Body-free acknowledgement of an already committed queue write."""

    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    idempotent_replay: Literal[True]


class MeasurementCreateReplayOut(IdempotentReplayOut):
    """Body-free acknowledgement of the original keyed measurement create."""

    id: uuid.UUID
    idempotent_replay: Literal[True]


class MeasurementOut(BaseModel):
    original_unit: str | None = None
    id: uuid.UUID
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None
    measured_at: datetime.datetime
    value: float
    value2: float | None
    notes: str | None
    source: ObservationSource
    # The registered source this reading came through, if any, with its friendly
    # label ("Android · Health Connect", a CSV's name, …) for per-row provenance.
    # Null for manually entered readings — clients fall back to the `source` label.
    source_id: uuid.UUID | None = None
    source_label: str | None = None
    # The originating app under the integration ("Fitbit", "Samsung Health", …), when the
    # sync captured it — the sub-provider half of the source display. Null otherwise.
    source_app: str | None = None
    document_id: uuid.UUID | None = Field(
        default=None,
        description="The document this reading was read from. Personal access tokens get null "
        "when that document is private.",
    )

    # Nullable seam only: the reader hydrates these through the shared row/chunk reader.
    canonical_value: float | None = Field(
        default=None,
        description="Server-derived primary value; null when not supplied by this reader.",
    )
    canonical_value2: float | None = Field(
        default=None,
        description="Server-derived secondary value; null if absent or not supplied.",
    )
    canonical_unit: str | None = Field(
        default=None,
        description="Canonical unit; empty for unitless metrics, null if not supplied.",
    )
    canonical_status: Literal["pending", "ready", "unconvertible", "custom"] | None = Field(
        default=None,
        description="Server conversion state; null when not supplied by this reader.",
    )
    canonical_version: int | None = Field(
        default=None,
        description="Unit registry version used for canonical data; null if not supplied.",
    )


class MeasurementIndexOut(BaseModel):
    """Which series a person has, from the last 90 days."""

    complete: bool = Field(description="Whether `readings` holds every reading of the 90 days.")
    readings: list[MeasurementOut] = Field(
        description="Ascending by time. When not complete: the first and the newest nine readings "
        "of every series, the newest in each unit, and every weight, height, waist or hip "
        "reading left out of calculations."
    )


class MetricRangeUpsert(BaseModel):
    """Set (create or replace) one person's reference range for a metric. Omitting all
    of low/high/target is rejected — to revert to the built-in default, DELETE the row."""

    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None = Field(default=None, max_length=60)
    unit: str | None = Field(default=None, max_length=20)
    low: RequestNumber | None = None
    high: RequestNumber | None = None
    target: RequestNumber | None = None
    # The band for a paired metric's SECOND value (blood-pressure diastolic) — see
    # MetricRange.value2_low.
    value2_low: RequestNumber | None = None
    value2_high: RequestNumber | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> MetricRangeUpsert:
        if (
            self.low is None
            and self.high is None
            and self.target is None
            and self.value2_low is None
            and self.value2_high is None
        ):
            raise ValueError("set at least one of low/high/target (or delete to use the default)")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("low must be ≤ high")
        if (
            self.value2_low is not None
            and self.value2_high is not None
            and self.value2_low > self.value2_high
        ):
            raise ValueError("diastolic low must be ≤ diastolic high")
        return self


class MetricRangeFavorite(BaseModel):
    """Toggle whether a metric series is pinned into the person's sparklines. Separate from
    MetricRangeUpsert so starring never wipes a custom band nor trips the at-least-one-band rule."""

    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None = Field(default=None, max_length=60)
    favorite: bool


class MetricRangeOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None
    low: float | None
    high: float | None
    target: float | None
    value2_low: float | None = None
    value2_high: float | None = None
    favorite: bool = False


class DoseLogCreate(BaseModel):
    """Log an ad-hoc dose (insulin units, a painkiller, …)."""

    member_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    # Blank means the usual dose, never zero.
    amount: RequestNumber | None = Field(default=None, gt=0, allow_inf_nan=False)
    unit: str | None = Field(default=None, max_length=20)
    kind: str = Field(default="other", max_length=20)  # insulin | medication | other
    notes: str | None = Field(default=None, max_length=1000)
    taken_at: datetime.datetime | None = None  # defaults to now
    source: ClientObservationSource = ObservationSource.manual


class DoseLogOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    taken_at: datetime.datetime
    kind: str
    source: ObservationSource
    name: str
    amount: float | None
    unit: str | None
    notes: str | None


# --- clinical assessments (standardized questionnaires: PHQ-9, GAD-7, …) ---
# The catalog definitions (Tier-0 reference) are served for the clients to render;
# scoring is authoritative server-side. See app/services/questionnaire_catalog.py.


class QuestionnaireOptionOut(BaseModel):
    label: str
    value: int


class QuestionnaireQuestionOut(BaseModel):
    id: str
    text: str
    options: list[QuestionnaireOptionOut]
    # "options" (pick one) or "count" (bounded integer answer, value = score).
    input: str = "options"
    count_min: int = 0
    count_max: int = 0


class QuestionnaireBandOut(BaseModel):
    min: int
    max: int
    label: str
    severity: str  # none | low | moderate | high | severe
    advice: str | None = None


class QuestionnaireItemFlagOut(BaseModel):
    """A per-item rule that fires regardless of the total score (e.g. PHQ-9 item 9).
    ``crisis`` additionally attaches the region's crisis resources."""

    question_id: str
    min_value: int
    severity: str  # none | low | moderate | high | severe
    label: str
    advice: str
    crisis: bool = False


class QuestionnaireDefOut(BaseModel):
    available_for_new: bool = True
    key: str
    name: str
    short_name: str
    category: str
    description: str
    instructions: str
    sex: str | None = None
    min_age: int | None = None
    max_age: int | None = None
    higher_is_worse: bool = True
    disclaimer: str
    citation: str
    attribution: str | None = None
    max_score: int
    questions: list[QuestionnaireQuestionOut]
    item_flags: list[QuestionnaireItemFlagOut] = []
    bands: list[QuestionnaireBandOut]


class CrisisLineOut(BaseModel):
    name: str
    number: str
    hours: str
    sms: str | None = None
    url: str | None = None


class CrisisResourcesOut(BaseModel):
    """Where to actually get help, for the caller's account country. Always actionable —
    ``lines`` may be empty for an unseeded country, but ``fallback_url`` never is."""

    country: str | None = None  # the matched ISO-3166 alpha-2, null when unmatched
    lines: list[CrisisLineOut] = []
    fallback_url: str
    emergency_hint: str


class QuestionnaireCatalogOut(BaseModel):
    questionnaires: list[QuestionnaireDefOut]
    crisis_resources: CrisisResourcesOut


class AssessmentCreate(BaseModel):
    """Record a completed questionnaire. The server validates ``answers`` against the
    catalog, computes the score + severity, and stores them encrypted."""

    member_id: uuid.UUID
    questionnaire_key: str = Field(max_length=40)
    taken_on: datetime.date
    answers: dict[str, int]  # {question_id: chosen option value}
    notes: str | None = Field(default=None, max_length=2000)
    recorded_at: AwareDatetime | None = Field(
        default=None,
        description=(
            "Only when putting a deleted assessment back: its original `created_at`, so it keeps "
            "its place among the results of its day. Leave it out for a new one. A time in the "
            "future counts as now."
        ),
    )

    @field_validator("recorded_at")
    @classmethod
    def _plausible_recorded_at(cls, value: datetime.datetime | None) -> datetime.datetime | None:
        if value is not None and not 1900 <= value.year < 9999:
            raise ValueError("recorded_at is out of range")
        return value


class AssessmentUpdate(BaseModel):
    """Correct a recorded take's *context* — when it was taken, and any note.

    The ANSWERS are deliberately not editable: they were scored and banded at write time,
    so changing them would silently rewrite a clinical result. A different set of answers is
    a different take. Omitted fields are left alone; `notes: null` clears the note.
    """

    taken_on: datetime.date | None = None
    notes: str | None = Field(default=None, max_length=2000)


class AssessmentFlagOut(BaseModel):
    """An item-level rule this take tripped. Rendered above the band advice, and with
    crisis resources when ``crisis`` is set."""

    question_id: str
    severity: str
    label: str
    advice: str
    crisis: bool = False


class AssessmentOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    questionnaire_key: str
    taken_on: datetime.date
    score: int
    max_score: int
    interpretation: str | None  # band label, e.g. "Moderate depression"
    # The severity the clients render: the band's, RAISED by any fired item flag and never
    # lowered (see questionnaire_catalog.severity_with_flags). A PHQ-9 scoring 3/27 with
    # item 9 endorsed is "high" here while `band_severity` stays "none".
    severity: str | None  # none | low | moderate | high | severe
    band_severity: str | None = None  # the un-escalated band severity, for transparency
    flags: list[AssessmentFlagOut] = []
    answers: dict[str, int]
    notes: str | None
    created_at: datetime.datetime


class MeasurementAnnotationCreate(BaseModel):
    """A dated note marker on a metric's chart."""

    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None = Field(default=None, max_length=60)
    at: datetime.datetime
    note: str = Field(min_length=1, max_length=1000)


class MeasurementAnnotationOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    at: datetime.datetime
    note: str


class ExtractedMeasurement(BaseModel):
    """A candidate measurement the parser found in a document (review before saving)."""

    metric_type: MetricType
    value: float
    value2: float | None = None
    unit: str | None = None
    label: str  # the matched snippet (the exact text the value was read from)
    context: str = ""  # the surrounding line, so the reviewer sees where it came from
    measured_at: str | None = None  # ISO datetime detected on the reading's line, if any
    # Aggregate qualifier ("mean"/"min"/"max"/…) when the line is a summary statistic,
    # not a point-in-time reading — clients badge it and default the row to excluded.
    qualifier: str | None = None
    # Provenance from the two-reader parse (app/services/extract_llm.py). "regex" is today's
    # deterministic pass, "llm" the optional second reader, "both" when they agreed. Clients
    # badge the source, sort `conflict` rows first, and default LLM-only rows to excluded.
    source: str = "regex"
    confidence: float = 1.0
    conflict: str | None = None


class DocumentExtractOut(BaseModel):
    member_id: uuid.UUID
    text_preview: str
    candidates: list[ExtractedMeasurement] = []
    extraction_review_version: int | None = Field(
        default=None,
        description="content_version of the stored parse snapshot used by this preview.",
    )


class ExtractedLabResult(BaseModel):
    """A candidate lab analyte the parser found in a report (review before saving as a panel)."""

    analyte: str  # a lab_catalog key
    analyte_label: str
    # Null when the report prints the result only as a limit: then `value_text` ("< 0.5") holds it
    # and `ref_text` its printed range, and the review starts from a text result.
    value: float | None
    value_text: str | None = None
    unit: str | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str | None = None
    # The report's own marker beside the value ("H", "LL", …). Null when none could be read.
    report_flag: ResultFlag | None = None
    # The report prints a range or marker the parser could not read safely: leave the range
    # blank for the reviewer instead of filling in a suggested one.
    range_unread: bool = False
    label: str = ""  # the raw analyte name as printed
    context: str = ""  # the surrounding line
    # Same two-reader provenance as ExtractedMeasurement.
    source: str = "regex"
    confidence: float = 1.0
    conflict: str | None = None


class DocumentLabExtractOut(BaseModel):
    member_id: uuid.UUID
    text_preview: str
    panel_type_guess: str = "custom"  # best-matching panel template, for prefilling the form
    collected_on: str | None = None  # the report/collection date, if detected
    candidates: list[ExtractedLabResult] = []
    extraction_review_version: int | None = Field(
        default=None,
        description="content_version of the stored parse snapshot used by this preview.",
    )


def _refuse_text_reading(row: dict[str, Any]) -> dict[str, Any]:
    for name in ("value", "value2"):
        if isinstance(row.get(name), str | bool):
            raise PydanticCustomError("float_type", f"{name} must be a number")
    return row


class MeasurementBatch(BaseModel):
    """Bulk ingest — the seam for device/wearable/health-platform sync.

    ``measurements`` are RAW dicts (not pre-validated ``MeasurementCreate``) so the
    endpoint can validate each reading individually and **skip** the bad ones rather than
    rejecting the entire sync with a 422 — a single odd reading (e.g. a future timestamp
    from device clock skew) must never block a whole device sync. See the batch endpoint.

    A value sent as text is the exception: it is a fault in the sender, not one odd reading, and
    a skipped row is easy to miss, so it refuses the batch before anything is stored."""

    source: ClientObservationSource = ObservationSource.device
    # Optional registered HealthDataSource this batch came from (the mobile
    # companion passes the source it registered); its sync stats are bumped.
    source_id: uuid.UUID | None = None
    keep_stored: bool = Field(
        default=False,
        description="Leave out readings without `overwrite` that are already stored, whoever sent "
        "them, instead of adding them again. Needs the family's keys.",
    )
    # Empty only with a source: a sync that brought no readings (a phone that shares only
    # sleep) still records itself against it.
    measurements: list[Annotated[dict[str, Any], AfterValidator(_refuse_text_reading)]] = Field(
        max_length=2000
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_canonical_fields(cls, value: object) -> object:
        from app.schemas.measurement_reference import reject_measurement_canonical_fields

        return reject_measurement_canonical_fields(value)

    @model_validator(mode="after")
    def _empty_needs_a_source(self) -> MeasurementBatch:
        if not self.measurements and self.source_id is None:
            raise ValueError("measurements must not be empty without a source_id")
        return self


class MeasurementBatchOut(BaseModel):
    """The counted batch receipt (``?report_skipped_cloud=true``): what was filed, and how
    many valid rows a connected cloud account's precedence dropped."""

    measurements: list[MeasurementOut]
    skipped_cloud: int = Field(default=0, ge=0)
    skipped_invalid: int = Field(default=0, ge=0)
    skipped_stored: int = Field(
        default=0,
        ge=0,
        description="Rows left out because the reading is already stored, and either the batch "
        "asked to keep stored readings or an overwrite carried no family keys to replace it with.",
    )
    rejected: list[MeasurementBatchRejectionOut] = Field(default_factory=list)


class SleepStage(BaseModel):
    """One hypnogram segment. `stage` ∈ awake/rem/light/deep/out_of_bed; times ISO."""

    stage: str
    start: datetime.datetime
    end: datetime.datetime


class SleepStageIn(SleepStage):
    """A NEW hypnogram segment: the stage must be one the readers understand. Output keeps the
    permissive ``SleepStage`` so an old unknown stage still reads and exports."""

    stage: Literal["awake", "rem", "light", "deep", "out_of_bed"]  # type: ignore[assignment]


# --- lifestyle / social history ---------------------------------------------------
SMOKING_STATUSES = ("never", "former", "current")


class SocialHistoryUpdate(BaseModel):
    """Full-replace PUT of a person's social history (a null clears that field).
    ``drug_use_notes`` is the most sensitive field in the product: encrypted like
    everything else AND never included in any report/share egress."""

    smoking_status: Literal["never", "former", "current"] | None = None
    smoking_quit_date: datetime.date | None = None
    cigarettes_per_day: RequestNumber | None = Field(default=None, ge=0, le=200)
    smoking_years: RequestNumber | None = Field(default=None, ge=0, le=100)
    alcohol_units_per_week: RequestNumber | None = Field(default=None, ge=0, le=500)
    alcohol_notes: str | None = Field(default=None, max_length=1000)
    drug_use_notes: str | None = Field(default=None, max_length=4000)


class SocialHistoryOut(SocialHistoryUpdate):
    # Read back as stored: only requests refuse text.
    cigarettes_per_day: float | None = Field(default=None, ge=0, le=200)
    smoking_years: float | None = Field(default=None, ge=0, le=100)
    alcohol_units_per_week: float | None = Field(default=None, ge=0, le=500)
    member_id: uuid.UUID
    updated_at: datetime.datetime | None = None


class WeightGoalUpdate(BaseModel):
    """A body-weight goal (adults only — children get growth percentiles). The chart's
    target line stays MetricRange.target; clients keep the two in sync on save."""

    target_value: RequestNumber = Field(gt=0, le=1100)
    unit: Literal["kg", "lb"] = "kg"
    start_value: RequestNumber | None = Field(default=None, gt=0, le=1100)
    start_date: datetime.date | None = None
    target_date: datetime.date | None = None
    active: bool = True


class WeightGoalOut(WeightGoalUpdate):
    # Read back as stored: only requests refuse text.
    target_value: float = Field(gt=0, le=1100)
    start_value: float | None = Field(default=None, gt=0, le=1100)
    member_id: uuid.UUID
    updated_at: datetime.datetime | None = None


class JournalEntryUpsert(BaseModel):
    """Upsert the (person, day) journal entry — one per day, saved in place. Journal
    entries are private: never in reports, shares, or the assistant index."""

    member_id: uuid.UUID
    entry_date: datetime.date
    # Text is optional so a mood-only / tags-only entry can be logged (Daylio-style);
    # the endpoint rejects a wholly empty entry (no text, mood, tags, or conditions).
    text: ClinicalText = Field(default="", max_length=10_000)
    # TNO v3 Slot 0x04 client-only diary prose (base64url `0x04 || nonce || AES-GCM`);
    # when supplied on a claimed journal, server stores `text=""` and never sees prose.
    encrypted_text: str | None = Field(default=None, max_length=24_000)
    mood: int | None = Field(default=None, ge=1, le=5)  # 1 rough – 5 great
    tags: list[ClinicalText] = Field(default_factory=list)
    # Linked condition/record ids (kept INSIDE the encrypted payload, never a cleartext
    # join — the association is as sensitive as the entry). Validated against the member's
    # own records on write.
    record_ids: list[uuid.UUID] = Field(default_factory=list)
    # The `updated_at` of the saved entry this write replaces, as the client read it. Null (or
    # absent) means no entry was saved: the write may create the day but never replace one. A
    # mismatch is 409 `journal_entry_conflict`, so a stale save can't erase newer text.
    expected_updated_at: datetime.datetime | None = None
    # The person agreed to replace a saved entry that can't be opened (`unreadable: "damaged"`).
    # Without it, and always for a locked entry, such a write is 409 `journal_entry_unreadable`.
    replace_unreadable: bool = False


class JournalEntryOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    entry_date: datetime.date
    text: str
    encrypted_text: str | None = None
    author_user_id: uuid.UUID | None = None
    mood: int | None = None
    tags: list[str] = []
    record_ids: list[uuid.UUID] = []
    # The revision a save sends back as `expected_updated_at`. Null only when unknown (an archive).
    updated_at: datetime.datetime | None
    # Set when a saved entry is there but can't be opened; every content field is then empty.
    # `damaged`: it never will be, so it may be replaced on purpose. `locked`: its key isn't
    # available here, so it must not be replaced.
    unreadable: Literal["damaged", "locked"] | None = None


class JournalVisibilityUpdate(BaseModel):
    """Change who may READ a person's journal. Author-only — deliberately its own
    endpoint rather than a field on the general member PATCH (which admins may call),
    so the author-only guard is impossible to miss."""

    journal_visibility: JournalVisibility


class JournalVisibilityOut(BaseModel):
    member_id: uuid.UUID
    journal_visibility: JournalVisibility


class JournalWordsItem(BaseModel):
    """One entry's words in their other form: exactly one of the two fields."""

    id: uuid.UUID
    expected_updated_at: datetime.datetime
    # A sealed entry can hold up to 16 KiB, which the server could not see when it was saved.
    text: ClinicalText | None = Field(default=None, min_length=1)
    encrypted_text: str | None = Field(default=None, min_length=1, max_length=24_000)

    @model_validator(mode="after")
    def _one_form(self) -> JournalWordsItem:
        if (self.text is None) == (self.encrypted_text is None):
            raise ValueError("send either text or encrypted_text")
        return self


class JournalWordsUpdate(BaseModel):
    """The author's device saves the words of its own entries again: plain while the journal is
    shared with the family, sealed while it is private."""

    entries: list[JournalWordsItem] = Field(min_length=1, max_length=25)


class JournalWordsOut(BaseModel):
    # Entries left as they were: changed since they were read, or already in that form.
    skipped_ids: list[uuid.UUID]


class SleepDataUnreadableOut(BaseModel):
    code: Literal["sleep_data_unreadable"]


class SleepDataUnreadableResponse(BaseModel):
    detail: SleepDataUnreadableOut


class SleepNightConflictOut(BaseModel):
    message: str
    entry_id: uuid.UUID
    night_of: datetime.date


class SleepNightConflictResponse(BaseModel):
    detail: SleepNightConflictOut


class SleepEntryCreate(BaseModel):
    member_id: uuid.UUID
    night_of: datetime.date  # the date you woke up
    # Undo of a synced night that was moved: its ``SleepEntryOut.synced_night_of``.
    synced_night_of: datetime.date | None = None
    sleep_start: datetime.datetime | None = None
    sleep_end: datetime.datetime | None = None
    duration_min: RequestNumber | None = Field(default=None, gt=0, le=1440, allow_inf_nan=False)
    duration_basis: SleepDurationBasis | None = None
    quality: int | None = Field(default=None, ge=1, le=5)  # perceived, 1 poor – 5 great
    awakenings: int | None = Field(default=None, ge=0, le=100)
    nocturia: int | None = Field(default=None, ge=0, le=100)  # times up to urinate
    latency_min: RequestNumber | None = Field(default=None, ge=0, le=1440)  # time to fall asleep
    # Bounded like JournalEntryUpsert.text: this blob is decrypted on EVERY list call
    # inside the default 366-night window, so an unbounded journal is a read-path cost.
    journal: ClinicalText | None = Field(default=None, max_length=10_000)
    # Minutes east of UTC that the clock times were ENTERED in, so a night logged abroad
    # still reads back as the bedtime that was typed. UTC-12..UTC+14 covers every real zone.
    tz_offset_min: int | None = Field(default=None, ge=-720, le=840)
    stages: list[SleepStageIn] | None = Field(
        default=None, max_length=2_000
    )  # per-stage segments (Health Connect)
    source: ClientObservationSource = ObservationSource.manual
    source_app: str | None = Field(default=None, max_length=120)


class SleepEntryUpdate(BaseModel):
    """Partial edit of a logged night (PATCH). An unset key is left alone; an explicit
    ``null`` clears that field. ``member_id`` is deliberately absent — moving a night to a
    different person isn't an edit. Cross-field rules are applied to the MERGED night in
    ``app.services.sleep.resolve_duration``, not per-field, so patching one end of the
    sleep window is still checked against the other end as stored."""

    night_of: datetime.date | None = None
    sleep_start: datetime.datetime | None = None
    sleep_end: datetime.datetime | None = None
    duration_min: RequestNumber | None = Field(default=None, gt=0, le=1440, allow_inf_nan=False)
    duration_basis: SleepDurationBasis | None = None
    quality: int | None = Field(default=None, ge=1, le=5)
    awakenings: int | None = Field(default=None, ge=0, le=100)
    nocturia: int | None = Field(default=None, ge=0, le=100)
    latency_min: RequestNumber | None = Field(default=None, ge=0, le=1440)
    journal: ClinicalText | None = Field(default=None, max_length=10_000)
    tz_offset_min: int | None = Field(default=None, ge=-720, le=840)
    stages: list[SleepStageIn] | None = Field(default=None, max_length=2_000)
    source: ClientObservationSource | None = None


class SleepEntryOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    night_of: datetime.date
    # The vendor's own date of a synced night the person moved to another one, else null.
    synced_night_of: datetime.date | None = None
    source: ObservationSource
    source_app: str | None = Field(default=None, max_length=120)
    sleep_start: datetime.datetime | None
    sleep_end: datetime.datetime | None
    duration_min: float | None
    duration_basis: SleepDurationBasis = "unknown"
    in_bed_min: float | None = None
    legacy_duration_min: float | None = None
    quality: int | None
    awakenings: int | None
    nocturia: int | None
    latency_min: float | None
    journal: str | None
    tz_offset_min: int | None = None
    stages: list[SleepStage] | None = None


# Menstrual cycle: a day's log (flow + symptoms + mood + note). flow None = no bleeding that
# day; cycle/period length + predictions are derived client-side from these entries.
CycleFlow = Literal["spotting", "light", "medium", "heavy"]
# Fertility-awareness fields (TTC + ovulation confirmation): an LH (ovulation) test result,
# cervical-mucus quality (Billings ladder), and whether sex happened (and was protected).
LHTest = Literal["positive", "negative"]
CervicalMucus = Literal["dry", "sticky", "creamy", "eggwhite", "watery"]
SexualActivity = Literal["none", "protected", "unprotected"]


def _reject_future_log_date(value: datetime.date) -> datetime.date:
    """A logged day may not be in the future — a future-dated flow entry forges a phantom period
    start and corrupts every derived average. Compared against the SERVER's date with one day of
    slack, because a user in UTC+13 is legitimately a calendar day ahead of it; two days ahead is
    not a timezone, it's a mistake."""
    if value > datetime.date.today() + datetime.timedelta(days=1):
        raise ValueError("logged_on cannot be in the future")
    return value


class CycleLogCreate(BaseModel):
    member_id: uuid.UUID
    logged_on: datetime.date
    _no_future = field_validator("logged_on")(_reject_future_log_date)
    flow: CycleFlow | None = None
    symptoms: list[Annotated[str, Field(max_length=60)]] = Field(
        default_factory=list, max_length=40
    )
    mood: str | None = Field(default=None, max_length=40)
    notes: ClinicalText | None = None
    # Basal body temperature for the morning (the unit is the client's body-temp preference;
    # bounded to a sane oral-BBT range so a stray °F entry is rejected).
    bbt: RequestNumber | None = Field(default=None, ge=33.0, le=39.0)
    lh_test: LHTest | None = None
    cervical_mucus: CervicalMucus | None = None
    sexual_activity: SexualActivity | None = None
    # Tier-0 "Keep private" — this day is withheld from every egress path.
    exclude_from_processing: bool = False
    # The `updated_at` of the saved day this whole-day write replaces, as the client read it.
    # Null (or absent) means no day was saved: the write may create the day but never replace
    # one. A mismatch is 409 `cycle_day_conflict`, so a stale capture can't erase a newer day.
    expected_updated_at: datetime.datetime | None = None
    # The person agreed to replace a saved day that is damaged (`unreadable: "damaged"`). Without
    # it such a write is 409 `cycle_day_unreadable`.
    replace_unreadable: bool = False


class IntimacyLogCreate(BaseModel):
    """Standalone sexual-activity log — no period/fertility fields, so intercourse can be logged
    without any menstrual-cycle context. Merges into the day's cycle entry."""

    member_id: uuid.UUID
    logged_on: datetime.date
    _no_future = field_validator("logged_on")(_reject_future_log_date)
    sexual_activity: SexualActivity | None = None


class CycleLogPatch(BaseModel):
    """A PARTIAL update to one day. Only the fields actually sent are written — the POST upsert
    is a whole-day replace, so a partial writer using it would silently null everything it
    omitted. An explicitly-sent null clears that one field."""

    member_id: uuid.UUID
    logged_on: datetime.date
    _no_future = field_validator("logged_on")(_reject_future_log_date)
    flow: CycleFlow | None = None
    symptoms: list[Annotated[str, Field(max_length=60)]] | None = Field(default=None, max_length=40)
    mood: str | None = Field(default=None, max_length=40)
    notes: ClinicalText | None = None
    bbt: RequestNumber | None = Field(default=None, ge=33.0, le=39.0)
    lh_test: LHTest | None = None
    cervical_mucus: CervicalMucus | None = None
    sexual_activity: SexualActivity | None = None
    exclude_from_processing: bool | None = None
    # Optional. When sent, checked like CycleLogCreate's (null: no day was saved); when left
    # out, the merge rewrites only the fields it sends.
    expected_updated_at: datetime.datetime | None = None


class CyclePreferencePatch(BaseModel):
    """Partial update of the declared cycle/period length. Unlike PUT — which is a whole-object
    replace where NULL clears an override — an unsent field here is left untouched."""

    expected_cycle_length: int | None = Field(default=None, ge=15, le=90)
    expected_period_length: int | None = Field(default=None, ge=1, le=15)
    suppresses_ovulation: bool | None = None

    @field_validator("suppresses_ovulation")
    @classmethod
    def _required_fields_not_null(cls, value: bool | None) -> bool:
        return _require_non_null(value)


class CycleLogOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    logged_on: datetime.date
    flow: CycleFlow | None = None
    symptoms: list[str] = []
    mood: str | None = None
    notes: str | None = None
    bbt: float | None = None
    lh_test: LHTest | None = None
    cervical_mucus: CervicalMucus | None = None
    sexual_activity: SexualActivity | None = None
    exclude_from_processing: bool = False
    # The day's revision: send it back as `expected_updated_at` to replace this day. The live
    # API always sends one; an archive's copy carries none (the offline viewer only reads).
    updated_at: datetime.datetime | None
    # The day can't be opened, so nothing else about it is known: `damaged` never will be, and may
    # be replaced or deleted on purpose; `locked` lacks its key here and may open later.
    unreadable: Literal["damaged", "locked"] | None = None


class CyclePreferenceUpdate(BaseModel):
    # NULL clears the override (fall back to measured averages / client default).
    expected_cycle_length: int | None = Field(default=None, ge=15, le=90)
    expected_period_length: int | None = Field(default=None, ge=1, le=15)
    # User-declared ovulation-suppressing contraception — pauses the fertile window.
    suppresses_ovulation: bool = False


class CyclePreferenceOut(BaseModel):
    member_id: uuid.UUID
    expected_cycle_length: int | None = None
    expected_period_length: int | None = None
    suppresses_ovulation: bool = False
    model_config = ConfigDict(from_attributes=True)


# --- Daily check-in + trigger/pattern-finder --------------------------------


class DailyCheckinCreate(BaseModel):
    member_id: uuid.UUID
    logged_on: datetime.date
    stress: int | None = Field(default=None, ge=1, le=5)
    # Boolean toggles keyed by a pack's checkin_field keys (alcohol, skipped_meals, …).
    toggles: dict[str, bool] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=2000)


class DailyCheckinOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    logged_on: datetime.date
    stress: int | None = None
    toggles: dict[str, bool] = {}
    notes: str | None = None


class TriggerFindingOut(BaseModel):
    feature: str
    label: str
    direction: str
    tier: str  # strong | possible | none | insufficient
    # Case-crossover fields (analysis_mode="case_crossover").
    odds_ratio: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    p_value: float | None = None
    n_case_exposed: int = 0
    n_attacks_with_data: int = 0
    # Interrupted-time-series fields (analysis_mode="interrupted_time_series"): the outcome's
    # mean before vs after the change and the difference.
    before: float | None = None
    after: float | None = None
    delta: float | None = None


class StandTestReading(BaseModel):
    minute: int = Field(ge=0, le=60)
    hr: int = Field(ge=20, le=300)


class StandTestCreate(BaseModel):
    member_id: uuid.UUID
    taken_at: datetime.datetime
    supine_hr: int = Field(ge=20, le=300)
    readings: list[StandTestReading] = Field(default_factory=list, max_length=60)
    symptoms: list[ClinicalText] = Field(default_factory=list, max_length=30)
    salt: bool = False  # salt-loaded before the test
    fluids: bool = False  # well-hydrated before the test
    notes: str | None = Field(default=None, max_length=2000)


class StandTestOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    taken_at: datetime.datetime
    supine_hr: int | None = None
    readings: list[StandTestReading] = []
    symptoms: list[str] = []
    salt: bool = False
    fluids: bool = False
    notes: str | None = None
    # Derived (client + server agree): standing-HR rise over supine.
    peak_delta: int | None = None
    sustained_delta: int | None = None


class OrthostaticTrendPoint(BaseModel):
    date: datetime.date
    peak_delta: float


class OrthostaticSummaryOut(BaseModel):
    count: int
    threshold: int  # bpm rise that "meets" the POTS criterion (adult 30)
    avg_peak_delta: float | None = None
    max_peak_delta: float | None = None
    latest_peak_delta: float | None = None
    pct_meeting_threshold: float | None = None
    trend: list[OrthostaticTrendPoint] = []


class TriggerAnalysisOut(BaseModel):
    measurement_excluded_unconvertible: int = 0
    pack: str
    status: str  # locked | ready
    # "case_crossover" (findings carry odds ratios) | "interrupted_time_series" (before/after).
    mode: str = "case_crossover"
    attacks_logged: int
    attacks_needed: int
    window_days: int
    findings: list[TriggerFindingOut] = []
    # Metrics ("steps", "other:mood") left out: too many readings to open in one read.
    features_unavailable: list[str] = Field(default_factory=list)
    # ITS only: the change point analysed + a short label (e.g. "Sertraline 50→100 mg").
    change_at: datetime.date | None = None
    change_label: str | None = None


# --- Pregnancy tracking ------------------------------------------------------
PregnancyLogKind = Literal["kick_session", "contraction"]


# A human pregnancy runs ~280 days from LMP. These bounds reject typos that would otherwise
# render "week 104 of 40" — generous enough for a late registration or a post-dates entry.
MAX_GESTATION_DAYS = 320
MAX_EDD_AHEAD_DAYS = 300


class PregnancyCreate(BaseModel):
    member_id: uuid.UUID
    # Either an estimated due date or a last-period date (LMP) — the client derives the
    # other (EDD = LMP + 280 days).
    due_date: datetime.date | None = None
    last_period_date: datetime.date | None = None
    started_on: datetime.date | None = None  # defaults to today server-side
    notes: ClinicalText | None = None
    exclude_from_processing: bool | None = Field(
        default=None,
        description="Keep private. Omitted: the family's 'Private by default' setting.",
    )

    @model_validator(mode="after")
    def _check_dates(self) -> PregnancyCreate:
        if self.due_date is None and self.last_period_date is None:
            raise ValueError("supply either due_date or last_period_date")
        today = datetime.date.today()
        lmp = self.last_period_date
        if lmp is not None:
            # One day of slack: a user in UTC+13 can be a calendar day ahead of the server.
            if lmp > today + datetime.timedelta(days=1):
                raise ValueError("last_period_date cannot be in the future")
            if (today - lmp).days > MAX_GESTATION_DAYS:
                raise ValueError("last_period_date is too far in the past to be a pregnancy")
        edd = self.due_date
        if edd is not None and (edd - today).days > MAX_EDD_AHEAD_DAYS:
            raise ValueError("due_date is too far in the future to be a pregnancy")
        return self


class PregnancyUpdate(BaseModel):
    due_date: datetime.date | None = None
    last_period_date: datetime.date | None = None
    active: bool | None = None
    ended_on: datetime.date | None = None
    notes: ClinicalText | None = None
    exclude_from_processing: bool | None = None

    @field_validator("active", "exclude_from_processing")
    @classmethod
    def _required_fields_not_null(cls, value: bool | None) -> bool:
        return _require_non_null(value)


class PregnancyOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    due_date: datetime.date | None = None
    last_period_date: datetime.date | None = None
    started_on: datetime.date
    active: bool = True
    ended_on: datetime.date | None = None
    notes: str | None = None
    exclude_from_processing: bool = False


class PregnancyLogCreate(BaseModel):
    pregnancy_id: uuid.UUID
    kind: PregnancyLogKind
    started_at: datetime.datetime
    ended_at: datetime.datetime | None = None
    count: int | None = Field(default=None, ge=0, le=1000)  # kicks felt this session
    intensity: int | None = Field(default=None, ge=1, le=5)  # contraction intensity 1–5
    notes: ClinicalText | None = None


class PregnancyLogOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    pregnancy_id: uuid.UUID
    kind: PregnancyLogKind
    started_at: datetime.datetime
    ended_at: datetime.datetime | None = None
    count: int | None = None
    intensity: int | None = None
    notes: str | None = None


# --- Immunisations -----------------------------------------------------------
class ImmunizationCreate(BaseModel):
    member_id: uuid.UUID
    vaccine_code: str = Field(min_length=1, max_length=40)
    dose_number: int | None = Field(default=None, ge=1, le=20)
    given_on: datetime.date | None = None
    # Tier-1 details:
    # Product name as the clients' catalog spells it ("Rotarix"): some brands need fewer doses.
    brand: str | None = Field(default=None, max_length=40)
    lot: ClinicalText | None = None
    provider: ClinicalText | None = None
    site: ClinicalText | None = None  # injection site, e.g. "left deltoid"
    notes: ClinicalText | None = None


class ImmunizationOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    vaccine_code: str
    dose_number: int | None = None
    given_on: datetime.date | None = None
    brand: str | None = None
    lot: str | None = None
    provider: str | None = None
    site: str | None = None
    notes: str | None = None


class Nutrients(BaseModel):
    calories: float = 0
    protein_g: float = 0
    carbs_g: float = 0
    fat_g: float = 0
    saturated_fat_g: float = 0
    fiber_g: float = 0
    sugar_g: float = 0
    sodium_mg: float = 0
    cholesterol_mg: float = 0
    potassium_mg: float = 0
    # micronutrients (vitamins + minerals)
    vitamin_a_ug: float = 0
    vitamin_c_mg: float = 0
    vitamin_d_iu: float = 0
    vitamin_b12_ug: float = 0
    folate_ug: float = 0
    iron_mg: float = 0
    calcium_mg: float = 0
    magnesium_mg: float = 0
    zinc_mg: float = 0


def _refuse_text_nutrients(value: object) -> object:
    if isinstance(value, dict) and any(
        isinstance(value.get(name), str | bool) for name in Nutrients.model_fields
    ):
        raise PydanticCustomError("float_type", "Nutrient amounts must be numbers")
    return value


# ``Nutrients`` in a request. The model itself also reads back what is stored.
RequestNutrients = Annotated[Nutrients, BeforeValidator(_refuse_text_nutrients)]


class FoodCatalogItemOut(Nutrients):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    brand: str | None = None
    serving_qty: float = 1
    serving_unit: str = "serving"
    verified: bool = False
    is_custom: bool = False  # belongs to this family (vs a global/common food)
    # Where the row came from: custom | seed | off (Open Food Facts) | usda. Public product
    # provenance — it drives the clients' Open Food Facts attribution.
    source: str = "custom"


class FoodCatalogCreate(Nutrients):
    name: str = Field(min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    serving_qty: RequestNumber = Field(default=1, gt=0)
    serving_unit: str = Field(default="serving", max_length=40)

    @model_validator(mode="before")
    @classmethod
    def _nutrients_are_numbers(cls, value: object) -> object:
        return _refuse_text_nutrients(value)


class FoodEntryCreate(BaseModel):
    member_id: uuid.UUID
    logged_on: datetime.date
    meal: str = Field(
        default="snack", max_length=PROTOCOL_TEXT_MAX
    )  # breakfast | lunch | dinner | snack
    name: str = Field(min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    quantity: RequestNumber = Field(default=1, gt=0)  # number of servings
    serving_unit: str = Field(default="serving", max_length=40)
    # Nutrients for the eaten amount (already × quantity).
    nutrients: RequestNutrients
    # How these numbers were arrived at. The SERVER cannot infer this — catalog picks,
    # barcode scans, re-logs and custom entries all post an identical body — so the client
    # sends it and the server only re-validates enum membership + the confidence rule.
    source: FoodEntrySource = FoodEntrySource.manual
    confidence: RequestNumber | None = Field(default=None, ge=0, le=1)
    meal_photo_id: uuid.UUID | None = None


class FoodEntryOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    logged_on: datetime.date
    meal: str
    name: str
    brand: str | None = None
    quantity: float = 1
    serving_unit: str = "serving"
    nutrients: Nutrients
    source: FoodEntrySource = FoodEntrySource.manual
    confidence: float | None = None
    meal_photo_id: uuid.UUID | None = None


class FoodEntryItem(BaseModel):
    """One row of a batch confirm — FoodEntryCreate minus the batch-level fields.

    ``source``/``confidence`` are per ROW, not per batch: one photo can contain an item the
    catalog matched exactly and another the model guessed.
    """

    name: str = Field(min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    quantity: RequestNumber = Field(default=1, gt=0)
    serving_unit: str = Field(default="serving", max_length=40)
    nutrients: RequestNutrients
    source: FoodEntrySource = FoodEntrySource.manual
    confidence: RequestNumber | None = Field(default=None, ge=0, le=1)


class FoodEntryBatch(BaseModel):
    """Confirm several diary rows at once (what an estimate produces).

    A wrapper, not a bare list: every multi-row write in this API bounds its list, and the
    batch-level fields (member/day/meal/photo) are stated once.
    """

    member_id: uuid.UUID
    logged_on: datetime.date
    meal: str = Field(default="snack", max_length=PROTOCOL_TEXT_MAX)
    meal_photo_id: uuid.UUID | None = None
    entries: list[FoodEntryItem] = Field(min_length=1, max_length=50)


class FoodEntryBatchReplayOut(IdempotentReplayOut):
    """Body-free acknowledgement; id is the original batch's member, never a food row."""


class MealPhotoOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    logged_on: datetime.date
    meal: str
    content_type: str = "image/jpeg"
    size_bytes: int = 0


class FoodEstimateRequest(BaseModel):
    """Ask for a PROPOSAL. Exactly one of ``description`` / ``meal_photo_id`` is required."""

    member_id: uuid.UUID
    description: str | None = Field(default=None, max_length=1000)
    meal_photo_id: uuid.UUID | None = None


class EstimatedItemOut(BaseModel):
    """A proposed row. ``nutrients is None`` ⇒ we could not resolve it and the user must
    say what it was; ``raw_text`` is what we heard, so the client can ask about it."""

    name: str
    quantity: float = 1
    serving_unit: str = "serving"
    nutrients: Nutrients | None = None
    confidence: float | None = None
    source: FoodEntrySource
    raw_text: str = ""


class FoodEstimateOut(BaseModel):
    meal_photo_id: uuid.UUID | None = None
    items: list[EstimatedItemOut] = Field(default_factory=list)
    # Present when a generative model produced these numbers — the EU AI Act Art. 50
    # disclosure the clients must render. Empty for the pure offline parser, which is not
    # an AI model and must not claim to be.
    ai_disclosure: str = ""


class FoodEstimateStatusOut(BaseModel):
    """What this deployment can actually do — so clients hide the camera rather than
    offering it and failing after an upload."""

    text: bool = True  # the offline parser always works
    photo: bool = False  # only with a vision-capable model configured
    provider: str = ""
    external: bool = False
    provider_host: str | None = None  # registrable hostname only, never the full URL
    consent_required: bool = False
    consent_granted: bool = False


class MealPresetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    meal: str = Field(
        default="snack", max_length=PROTOCOL_TEXT_MAX
    )  # default meal slot when logged
    items: str | None = Field(default=None, max_length=500)  # what's in it (memory aid)
    member_id: uuid.UUID | None = None  # who created it (optional)
    nutrients: RequestNutrients


class MealPresetOut(BaseModel):
    id: uuid.UUID
    name: str
    meal: str
    items: str | None = None
    member_id: uuid.UUID | None = None
    nutrients: Nutrients


class MealPresetLog(BaseModel):
    """Log a preset to the diary. ``meal`` defaults to the preset's own meal slot."""

    member_id: uuid.UUID
    logged_on: datetime.date
    meal: str | None = Field(default=None, max_length=PROTOCOL_TEXT_MAX)


class NutritionGoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    member_id: uuid.UUID
    calorie_target: int
    protein_g: int
    carbs_g: int
    fat_g: int
    water_target_ml: int = 2000
    dri_preset: str = ""
    nutrient_targets: dict[str, float] = Field(default_factory=dict)
    # Custom meal slots (null = the client's default meals). Ordered list of names.
    meals: list[str] | None = None


class NutritionGoalUpdate(BaseModel):
    calorie_target: int = Field(ge=0, le=20000)
    protein_g: int = Field(ge=0, le=2000)
    carbs_g: int = Field(ge=0, le=2000)
    fat_g: int = Field(ge=0, le=2000)
    water_target_ml: int = Field(default=2000, ge=0, le=20000)
    # DRI preset id ("" = derive from country) + per-nutrient overrides.
    dri_preset: str = Field(default="", max_length=20)
    nutrient_targets: dict[str, RequestNumber] = Field(default_factory=dict)
    # Custom meal slots. Omit to leave unchanged; [] resets to the default meals.
    meals: list[ClinicalText] | None = None


class NutrientSourceOut(BaseModel):
    """One food that is a rich source of a nutrient, per 100 g."""

    name: str
    per_100g: float
    # No `unit`: the caller knows the nutrient it asked for and both clients already carry a
    # NUTRIENT_UNITS map. A backend copy would be a fourth table to keep in sync.


# --- exercise / workouts -------------------------------------------------


class ExerciseCatalogItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    measurement_type: str = "weight_reps"
    category: str = "strength"
    primary_muscles: list[str] = Field(default_factory=list)
    secondary_muscles: list[str] = Field(default_factory=list)
    equipment: str | None = None
    mechanic: str | None = None
    force: str | None = None
    met: float = 3.5
    default_unit: str | None = None
    is_distance_based: bool = False
    verified: bool = False
    is_custom: bool = False  # belongs to this family (vs a global/seeded exercise)


class ExerciseCatalogCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    measurement_type: str = Field(default="weight_reps", max_length=PROTOCOL_TEXT_MAX)
    category: str = Field(default="strength", max_length=40)
    equipment: str | None = Field(default=None, max_length=32)
    met: RequestNumber = Field(default=3.5, ge=0, le=30)
    default_unit: str | None = Field(default=None, max_length=12)
    is_distance_based: bool = False
    primary_muscles: list[ClinicalText] = Field(default_factory=list)


class WorkoutSetIn(BaseModel):
    set_type: str = Field(
        default="working", max_length=PROTOCOL_TEXT_MAX
    )  # warmup | working | drop | failure | amrap
    completed: bool = True
    weight: RequestNumber | None = Field(default=None, ge=0, le=10000)
    reps: int | None = Field(default=None, ge=0, le=10000)
    distance_m: RequestNumber | None = Field(default=None, ge=0)
    duration_seconds: int | None = Field(default=None, ge=0)
    rpe: RequestNumber | None = Field(default=None, ge=0, le=10)
    rir: int | None = Field(default=None, ge=0, le=20)
    note: str | None = Field(default=None, max_length=300)


class WorkoutSetOut(WorkoutSetIn):
    # Read back as stored: only requests refuse text.
    weight: float | None = Field(default=None, ge=0, le=10000)
    distance_m: float | None = Field(default=None, ge=0)
    rpe: float | None = Field(default=None, ge=0, le=10)
    id: uuid.UUID


class WorkoutExerciseIn(BaseModel):
    catalog_item_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=160)
    measurement_type: str = Field(default="weight_reps", max_length=PROTOCOL_TEXT_MAX)
    superset_group: int | None = None
    rest_seconds: int | None = Field(default=None, ge=0, le=3600)
    note: str | None = Field(default=None, max_length=500)
    # Capped: each set is one encrypt + one INSERT inside the session's open crypto boundary,
    # so an unbounded list is a cheap-request → heavy-work lever (100 >> any real set count).
    sets: list[WorkoutSetIn] = Field(default_factory=list, max_length=100)


class WorkoutExerciseOut(BaseModel):
    id: uuid.UUID
    catalog_item_id: uuid.UUID | None = None
    name: str
    measurement_type: str = "weight_reps"
    superset_group: int | None = None
    rest_seconds: int | None = None
    note: str | None = None
    sets: list[WorkoutSetOut] = Field(default_factory=list)


class WorkoutRouteOut(BaseModel):
    """The decrypted GPS track for a session — lazy-loaded (never in the session list)."""

    points: list[RoutePoint] = Field(default_factory=list)


class WorkoutSessionUpdate(BaseModel):
    member_id: uuid.UUID
    performed_on: datetime.date
    activity_type: str = Field(default="strength_training", max_length=PROTOCOL_TEXT_MAX)
    status: str = Field(default="completed", max_length=PROTOCOL_TEXT_MAX)
    started_at: datetime.datetime | None = None
    ended_at: datetime.datetime | None = None
    source: ClientSourceText = Field(default="manual", max_length=PROTOCOL_TEXT_MAX)
    source_app: str | None = Field(default=None, max_length=120)
    title: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    # Attended-class metadata (Tier-1, only meaningful for classes-family activity types).
    class_name: str | None = Field(default=None, max_length=160)
    studio: str | None = Field(default=None, max_length=160)
    instructor: str | None = Field(default=None, max_length=160)
    # Retrospective session duration in minutes (Tier-1 payload). Live sessions carry
    # started_at/ended_at instead — the clients' duration twin prefers those.
    duration_min: RequestNumber | None = Field(default=None, ge=0, le=1440)
    # Capped for the same reason as WorkoutSetIn.sets — one encrypt + INSERT per exercise.
    exercises: list[WorkoutExerciseIn] = Field(default_factory=list, max_length=100)
    # Optional GPS track (running/cycling/walking). The server computes the Tier-0 summary
    # (distance/elevation/moving-time/breaks) and stores the points Tier-1 encrypted.
    route: list[RoutePoint] | None = Field(default=None, max_length=100000)


class WorkoutSessionCreate(WorkoutSessionUpdate):
    # What a phone's health store says about the workout as a whole, and its ID there. Create
    # only: an edit does not send them, and keeps what is stored.
    distance_m: RequestNumber | None = Field(default=None, ge=0, le=1_000_000)
    calories: RequestNumber | None = Field(default=None, ge=0, le=100_000)
    external_id: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def _health_store_only(self) -> WorkoutSessionCreate:
        given = (self.distance_m, self.calories, self.external_id)
        if self.source != "health_app" and any(v is not None for v in given):
            raise ValueError("distance_m, calories and external_id need source health_app")
        return self


class WorkoutSessionOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    performed_on: datetime.date
    activity_type: str
    status: str
    started_at: datetime.datetime | None = None
    ended_at: datetime.datetime | None = None
    source: str = "manual"
    source_app: str | None = Field(default=None, max_length=120)
    external_id: str | None = None
    elapsed_seconds: int | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    calories: float | None = None
    tz_offset_min: int | None = None
    position: int = 0
    title: str | None = None
    notes: str | None = None
    class_name: str | None = None
    studio: str | None = None
    instructor: str | None = None
    duration_min: float | None = None
    exercises: list[WorkoutExerciseOut] = Field(default_factory=list)
    # Tier-0 route summary (safe without a key) — the full track is at .../route.
    has_route: bool = False
    total_distance_m: float | None = None
    elevation_gain_m: float | None = None
    elevation_loss_m: float | None = None
    moving_seconds: int | None = None
    break_count: int | None = None


class RoutineSet(BaseModel):
    """A planned set in a routine — the numbers are *targets* (no completion)."""

    set_type: str = Field(default="working", max_length=PROTOCOL_TEXT_MAX)
    weight: RequestNumber | None = Field(default=None, ge=0, le=10000)
    reps: int | None = Field(default=None, ge=0, le=10000)
    distance_m: RequestNumber | None = Field(default=None, ge=0)
    duration_seconds: int | None = Field(default=None, ge=0)


class RoutineExercise(BaseModel):
    catalog_item_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=160)
    measurement_type: str = Field(default="weight_reps", max_length=PROTOCOL_TEXT_MAX)
    superset_group: int | None = None
    rest_seconds: int | None = Field(default=None, ge=0, le=3600)
    sets: list[RoutineSet] = Field(default_factory=list)


class RoutineSetOut(RoutineSet):
    # Read back as stored: only requests refuse text.
    weight: float | None = None
    distance_m: float | None = None


class RoutineExerciseOut(RoutineExercise):
    sets: list[RoutineSetOut] = Field(default_factory=list)  # type: ignore[assignment]


class RoutineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    activity_type: str = Field(default="strength_training", max_length=PROTOCOL_TEXT_MAX)
    member_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)
    exercises: list[RoutineExercise] = Field(default_factory=list)
    shared: bool = False


class RoutineUpdate(BaseModel):
    """Toggle a routine's share-with-connections flag (and optional rename)."""

    shared: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)


class RoutineCopy(BaseModel):
    """Copy a connected unit's shared routine into the caller's family."""

    routine_id: uuid.UUID


class RoutineOut(BaseModel):
    id: uuid.UUID
    name: str
    activity_type: str = "strength_training"
    member_id: uuid.UUID | None = None
    notes: str | None = None
    exercises: list[RoutineExerciseOut] = Field(default_factory=list)
    shared: bool = False


class WorkoutPlanDay(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    routine_id: uuid.UUID | None = None


class WorkoutPlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    member_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)
    days: list[WorkoutPlanDay] = Field(default_factory=list)


class WorkoutPlanOut(BaseModel):
    id: uuid.UUID
    name: str
    member_id: uuid.UUID | None = None
    notes: str | None = None
    days: list[WorkoutPlanDay] = Field(default_factory=list)


class WorkoutGoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    member_id: uuid.UUID
    weekly_sessions_target: int = 3
    weekly_active_minutes_target: int = 150
    weekly_sets_target: int | None = None
    weekly_distance_m_target: int | None = None
    max_hr_override: int | None = None
    resting_hr: int | None = None


class WorkoutGoalUpdate(BaseModel):
    weekly_sessions_target: int = Field(default=3, ge=0, le=21)
    weekly_active_minutes_target: int = Field(default=150, ge=0, le=10080)
    weekly_sets_target: int | None = Field(default=None, ge=0, le=1000)
    weekly_distance_m_target: int | None = Field(default=None, ge=0, le=10_000_000)
    max_hr_override: int | None = Field(default=None, ge=0, le=260)
    resting_hr: int | None = Field(default=None, ge=0, le=200)


# --- supplements ---------------------------------------------------------

# Derived from the schedule since the dose-schedule change; "custom" = anything richer than the
# five legacy values. Legacy writes may still send the first five (never "custom" alone).
SupplementFrequency = Literal[
    "daily", "twice_daily", "thrice_daily", "weekly", "as_needed", "custom"
]
SUPPLEMENT_FREQUENCIES: tuple[str, ...] = get_args(SupplementFrequency)
# "When" is a time-of-day label (a dropdown on the client); free text still accepted.
SUPPLEMENT_TIMES_OF_DAY = ("morning", "noon", "afternoon", "evening", "night", "bedtime")
# Intake instructions (replaces the old yes/no "with food") — shared with medications.
INTAKE_TIMINGS = (
    "no_preference",
    "with_food",
    "empty_stomach",
    "before_food",
    "after_food",
    "with_water",
)
# A supplement's ingredient class — a lightweight structured facet so non-micronutrient
# items (Nattokinase -> enzyme, fish oil -> fatty_acid, a probiotic strain -> probiotic)
# aren't just free text. Tier-0 (a class reveals nothing on its own). The client label/tone
# map + name-based auto-derivation is a twin: web/src/lib/supplements.ts (classifySupplement)
# <-> Android ui/SupplementsScreen.kt. Same vocabulary as the catalog's `category` column.
SUPPLEMENT_CLASSES = (
    "vitamin",
    "mineral",
    "botanical",
    "enzyme",
    "probiotic",
    "amino_acid",
    "fatty_acid",
    "protein",
    "other",
)
# ↔ web supplements.ts ↔ Android/iOS SupplementsScreen; medication classes are never inferred.
MEDICATION_CLASS_LABELS = {
    "analgesic": "Pain relief",
    "nsaid": "Anti-inflammatory medicine",
    "antiplatelet": "Antiplatelet",
    "antibiotic": "Antibiotic",
    "ace_inhibitor": "ACE inhibitor",
    "arb": "Angiotensin receptor blocker",
    "calcium_channel_blocker": "Calcium channel blocker",
    "beta_blocker": "Beta blocker",
    "statin": "Statin",
    "antidiabetic": "Diabetes medicine",
    "insulin": "Insulin",
    "thyroid": "Thyroid medicine",
    "ppi": "Proton pump inhibitor",
    "h2_antagonist": "H2 blocker",
    "bronchodilator": "Bronchodilator",
    "corticosteroid": "Corticosteroid",
    "leukotriene_antagonist": "Leukotriene blocker",
    "antihistamine": "Antihistamine",
    "ssri": "SSRI antidepressant",
    "antidepressant": "Antidepressant",
    "anticonvulsant": "Anticonvulsant",
    "benzodiazepine": "Benzodiazepine",
    "anticoagulant": "Anticoagulant",
    "diuretic": "Diuretic",
    "supplement_rx": "Prescribed vitamin or mineral",
    "other": "Other medicine",
}


class RegimenClassInvalidDetail(BaseModel):
    code: Literal["regimen_class_invalid"]


class RegimenDoseInvalidDetail(BaseModel):
    code: Literal["regimen_dose_invalid"]
    message: Literal["Enter an amount and unit, or choose Dose not known."]


class ScheduleLabelTimeConflictDetail(BaseModel):
    """A new or changed dose schedule pairs a slot label with another clock time. ``message``
    is the exact review sentence; ``default_time`` is the label's own time, the proposed
    reconciliation. ``slot_index`` is zero-based in the schedule's normalised slot order."""

    code: Literal["schedule_label_time_conflict"]
    message: str
    slot_index: int
    label: str
    time: str
    default_time: str


class RegimenClassInvalidResponse(BaseModel):
    detail: (
        RegimenClassInvalidDetail
        | RegimenDoseInvalidDetail
        | ScheduleLabelTimeConflictDetail
        | str
        | list[ValidationIssue]
    )


class RegimenDuplicateCandidate(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    kind: str
    name: str
    dose: float | None = None
    dose_unit: str | None = None
    is_course: bool
    started_on: datetime.date | None = None
    ended_on: datetime.date | None = None


class RegimenDuplicateReviewDetail(BaseModel):
    code: Literal["regimen_duplicate_review_required", "regimen_duplicate_review_changed"]
    message: str
    member_id: uuid.UUID
    kind: str
    candidates: list[RegimenDuplicateCandidate]
    review_version: str | None = None


class RegimenIntentChangedDetail(BaseModel):
    code: Literal["regimen_intent_changed"]
    resource_id: uuid.UUID
    member_id: uuid.UUID


class RegimenConflictResponse(BaseModel):
    detail: RegimenDuplicateReviewDetail | RegimenIntentChangedDetail | str


class IntakeRegimenConflictResponse(BaseModel):
    detail: RegimenDuplicateReviewDetail | str


class IntakeRegimenValidationResponse(BaseModel):
    detail: RegimenDoseInvalidDetail | list[dict[str, Any]]


SlotLabel = Literal[
    "wake",
    "morning",
    "before_breakfast",
    "with_breakfast",
    "after_breakfast",
    "noon",
    "before_lunch",
    "with_lunch",
    "after_lunch",
    "afternoon",
    "evening",
    "before_dinner",
    "with_dinner",
    "after_dinner",
    "night",
    "bedtime",
]
DosePattern = Literal["daily", "weekdays", "interval", "monthly", "cycle", "as_needed"]
# ASCII digits only: pydantic-core's `\d` is Unicode-aware, the clients' parsers are not.
_HHMM = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
# Owned here and re-exported by app/services/dose_schedule.py (which imports this module).
DOSE_MAX_SLOTS = 12
# Each on-day of a cycle is its own reminder event, per timed slot.
DOSE_CYCLE_REMINDER_CAP = 400


class DoseSlot(BaseModel):
    """One dose time in a schedule. Tier-0: a clock time and a routine/meal label reveal no
    more than the reminder time already did. ``time`` null = "any time"."""

    time: str | None = Field(default=None, pattern=_HHMM)
    label: SlotLabel | None = None


class DoseSchedule(BaseModel):
    """When a regimen item is taken. Tier-0 so reminders and adherence run
    without a key. TWIN: app/services/dose_schedule.py <-> web/src/lib/doseSchedule.ts <->
    Android ui/DoseSchedule.kt <-> iOS UI/DoseSchedule.swift."""

    pattern: DosePattern
    # every/month_day/cycle_on/cycle_off are range-checked in _normalise, only for the pattern
    # that uses them: a field the pattern ignores is normalised away, never rejected.
    every: int = 1
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    month_day: int | None = None
    cycle_on: int | None = None
    cycle_off: int | None = None
    anchor_date: datetime.date | None = None
    slots: list[DoseSlot] = Field(default_factory=list, max_length=DOSE_MAX_SLOTS)
    remind: bool = False
    tz: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _normalise(self) -> DoseSchedule:
        p = self.pattern
        if p == "weekdays":
            if not self.weekdays or any(d < 0 or d > 6 for d in self.weekdays):
                raise ValueError("weekdays must be a non-empty subset of 0-6 (Mon=0)")
            if not 1 <= self.every <= 52:
                raise ValueError("a weekly schedule repeats every 1 to 52 weeks")
            self.weekdays = sorted(set(self.weekdays))
        else:
            self.weekdays = []
        if p == "interval":
            if not 2 <= self.every <= 366:
                raise ValueError("an interval schedule repeats every 2 to 366 days")
        elif p == "monthly":
            if self.month_day is None or not 1 <= self.month_day <= 28:
                raise ValueError("a monthly schedule needs month_day (1-28)")
            if not 1 <= self.every <= 12:
                raise ValueError("a monthly schedule repeats every 1 to 12 months")
        elif p != "weekdays":
            self.every = 1
        if p != "monthly":
            self.month_day = None
        if p == "cycle":
            if not (
                self.cycle_on is not None
                and self.cycle_off is not None
                and 1 <= self.cycle_on <= 90
                and 1 <= self.cycle_off <= 90
            ):
                raise ValueError("a cycle needs cycle_on and cycle_off (1-90 days each)")
        else:
            self.cycle_on = self.cycle_off = None
        if p == "as_needed":
            self.slots = []
            self.remind = False
        elif not self.slots:
            raise ValueError("a scheduled item needs at least one dose time")
        times = [s.time for s in self.slots if s.time]
        if len(times) != len(set(times)):
            raise ValueError("dose times must be unique")
        if self.tz is not None and not is_valid_timezone(self.tz):
            raise ValueError("unknown timezone")
        timed = sorted((s for s in self.slots if s.time), key=lambda s: s.time or "")
        self.slots = timed + [s for s in self.slots if not s.time]
        if not timed:
            self.remind = False
        if (
            p == "cycle"
            and self.remind
            and (self.cycle_on or 0) * len(timed) > DOSE_CYCLE_REMINDER_CAP
        ):
            raise ValueError(
                "too many reminders for this cycle: use fewer times or turn reminders off"
            )
        return self


# Medication supply. The order is the clients' list order (app/services/supply.py SUPPLY_UNITS,
# pinned to
# tests/fixtures/medication_supply_v1.json).
SupplyUnit = Literal[
    "tablet",
    "capsule",
    "softgel",
    "gummy",
    "ml",
    "drop",
    "puff",
    "patch",
    "injection",
    "sachet",
    "scoop",
    "dose",
]
SupplyStatus = Literal["ok", "low", "out", "enough", "paused", "needs_count"]


class SupplyIn(BaseModel):
    """A regimen item's supply settings on create/update. ``on_hand`` records a count: required
    to start tracking or to change the unit (422 ``supply_count_required``); clients send it
    only when the person changed the number. An omitted ``warn_left`` is 5 × ``per_dose``."""

    unit: SupplyUnit
    per_dose: RequestNumber = Field(gt=0, le=1000, allow_inf_nan=False)
    pack_size: RequestNumber | None = Field(default=None, gt=0, le=100000, allow_inf_nan=False)
    warn_days: int = Field(default=7, ge=0, le=90)
    warn_left: RequestNumber | None = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    on_hand: RequestNumber | None = Field(default=None, ge=0, le=100000, allow_inf_nan=False)

    @field_validator("per_dose", "pack_size")
    @classmethod
    def _survives_rounding(cls, value: float | None) -> float | None:
        # Quantities are stored to 3 decimals: one that rounds to nothing would be stored as 0.
        if value is not None and round(value, 3) <= 0:
            raise ValueError("must be at least 0.001")
        return value


class SupplyOut(BaseModel):
    """The server's supply projection (``app/services/supply.py`` ``Projection``, field for
    field). Clients only format it. ``on_hand`` is null only for ``needs_count``."""

    unit: str
    per_dose: float
    pack_size: float | None
    warn_days: int
    warn_left: float
    on_hand: float | None
    status: SupplyStatus
    as_needed: bool
    runs_out_on: datetime.date | None
    enough_until: datetime.date | None
    days_left: int | None
    beyond_horizon: bool
    counted_at: datetime.datetime | None
    last_refill_at: datetime.datetime | None
    as_of: datetime.date


class StockEventIn(BaseModel):
    kind: Literal["refill", "count"]
    quantity: RequestNumber = Field(ge=0, le=100000, allow_inf_nan=False)
    # The unit the person was shown while typing; 409 ``supply_unit_changed`` when the item is
    # counted in another one by now. Left out, the quantity is taken in the item's current unit.
    expected_unit: SupplyUnit | None = None

    @model_validator(mode="after")
    def _refill_adds_something(self) -> StockEventIn:
        if self.kind == "refill" and round(self.quantity, 3) <= 0:
            raise ValueError("a refill must add more than 0")
        return self


class StockEventOut(BaseModel):
    id: uuid.UUID
    kind: Literal["count", "refill", "dose_size", "rebase"]
    quantity: float
    # The supply unit in force when the entry was written, which may differ from
    # the item's unit now: render the row in this one, never the item's.
    unit: str
    recorded_at: datetime.datetime
    # Exactly what DELETE would accept: the latest count unless it changed the unit, or a
    # refill recorded after it.
    removable: bool


class SupplyErrorDetail(BaseModel):
    """A stock write refused for the item's state: tracking is off, the unit has changed, or
    the entry can't be removed. ``message`` is the fixed sentence the clients show."""

    code: Literal["supply_not_tracked", "supply_event_locked", "supply_unit_changed"]
    message: str
    # With ``supply_unit_changed``: the unit the item is counted in now.
    unit: SupplyUnit | None = None


class SupplyConflictResponse(BaseModel):
    # A plain string: an Idempotency-Key already used for another item or request.
    detail: SupplyErrorDetail | str


class SupplementCreate(BaseModel):
    confirm_duplicate: bool = False
    review_version: str | None = Field(default=None, max_length=4096)
    member_id: uuid.UUID
    kind: str = Field(default="supplement", max_length=20)  # supplement | medication
    name: str = Field(min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    dose: RequestNumber | None = None
    dose_unit: str | None = Field(default=None, max_length=20)  # IU, mg, mcg, capsule…
    form: str | None = Field(default=None, max_length=30)
    timing: str | None = Field(default=None, max_length=30)  # when: morning/noon/evening/night…
    intake_timing: str | None = Field(default=None, max_length=20)  # with_food/empty_stomach/…
    # Medication-specific (encrypted in the payload, like dose): how it's taken + who prescribed.
    route: str | None = Field(default=None, max_length=40)  # oral, topical, injection, inhaled…
    prescriber: str | None = Field(default=None, max_length=120)
    source_url: SafeHttpUrl | None = Field(
        default=None, max_length=500
    )  # product/source link (http/https)
    notes: str | None = Field(default=None, max_length=1000)
    # Optional storage instructions (e.g. "Keep refrigerated", "Store below 25°C, dry").
    storage: str | None = Field(default=None, max_length=200)
    # Optional nutrient contributions per dose-day (nutrient key -> amount), so a
    # multivitamin/Vit-D/etc. feeds the unified nutrient totals. Default empty.
    nutrients: dict[str, RequestNumber] = Field(default_factory=dict)
    # --- Structured identity (optional; free text always works) ---
    # Kind-specific class. Supplements derive from the name; medications default to other.
    supplement_class: str | None = Field(default=None, max_length=30)
    # FDA UNII — a canonical substance code (e.g. Nattokinase = H81695M5OP). The code +
    # display are Tier-1 (as revealing as the name) and ride in the encrypted payload; the
    # *system* ('unii') is derived Tier-0 so "which supplements are coded" is queryable.
    unii_code: str | None = Field(default=None, max_length=20)
    unii_display: str | None = Field(default=None, max_length=160)
    # "Keep private" — exclude from reports, the caregiver digest, and the assistant. The
    # sensible default for sexual/reproductive-health meds; clients prefill it from the unit's
    # default_private setting.
    exclude_from_processing: bool = False
    frequency: SupplementFrequency = "daily"
    # When present, `frequency` and `reminder_times` in the same request are ignored.
    schedule: DoseSchedule | None = None
    # A finite course (antibiotics) vs an ongoing regimen (blood pressure). For a course,
    # `ended_on` is the planned last day and reminders stop then.
    is_course: bool = False
    started_on: datetime.date | None = None
    ended_on: datetime.date | None = None
    # Each "HH:MM" becomes its own recurring reminder (so twice-daily can nudge twice).
    reminder_times: list[Annotated[str, Field(max_length=PROTOCOL_TEXT_MAX)]] = Field(
        default_factory=list, max_length=6
    )
    reminder_days_before: int = Field(default=0, ge=0, le=30)
    # Supply tracking (Tier-1 settings plus a first count); omitted = not tracked.
    supply: SupplyIn | None = None
    # Also keep the name, dose, form and class in the family's own catalogue, for next time.
    # Ignored for a private item: the catalogue is the whole family's.
    save_to_catalog: bool = False

    @model_validator(mode="after")
    def _custom_needs_schedule(self) -> SupplementCreate:
        if self.frequency == "custom" and self.schedule is None:
            raise ValueError("frequency 'custom' needs a schedule")
        return self


class SupplementUpdate(BaseModel):
    confirm_duplicate: bool = False
    review_version: str | None = Field(default=None, max_length=4096)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    dose: RequestNumber | None = None
    dose_unit: str | None = Field(default=None, max_length=20)
    form: str | None = Field(default=None, max_length=30)
    timing: str | None = Field(default=None, max_length=30)
    intake_timing: str | None = Field(default=None, max_length=20)
    route: str | None = Field(default=None, max_length=40)
    prescriber: str | None = Field(default=None, max_length=120)
    source_url: SafeHttpUrl | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    storage: str | None = Field(default=None, max_length=200)
    nutrients: dict[str, RequestNumber] | None = None
    supplement_class: str | None = Field(default=None, max_length=30)
    unii_code: str | None = Field(default=None, max_length=20)
    unii_display: str | None = Field(default=None, max_length=160)
    exclude_from_processing: bool | None = None
    # Not rejected when "custom" arrives without a schedule: legacy clients echo the derived
    # value back, and the service treats an unchanged "custom" as a no-op.
    frequency: SupplementFrequency | None = None
    # When present, `frequency` and `reminder_times` in the same request are ignored.
    schedule: DoseSchedule | None = None
    is_course: bool | None = None
    active: bool | None = None
    started_on: datetime.date | None = None
    ended_on: datetime.date | None = None
    # When provided (incl. []), the supplement's reminders are replaced wholesale.
    reminder_times: list[Annotated[str, Field(max_length=PROTOCOL_TEXT_MAX)]] | None = Field(
        default=None, max_length=6
    )
    reminder_days_before: int = Field(default=0, ge=0, le=30)
    # Omitted = unchanged; explicit null = stop tracking (the ledger is kept); an object
    # replaces the settings.
    supply: SupplyIn | None = None

    @field_validator("name", "frequency", "is_course", "active", "exclude_from_processing")
    @classmethod
    def _non_null_required_fields(cls, value: Any) -> Any:
        return _require_non_null(value)


class SupplementSpanOut(BaseModel):
    """One contiguous period this item was being taken. Tier-0."""

    started_on: datetime.date
    ended_on: datetime.date | None = None


class AdherenceAvailabilityOut(BaseModel):
    """Whether a regimen's adherence figure can exist yet.

    ``available``: the scoring window clears 3 active days and 3 expected doses.
    ``waiting``: it will on ``available_on``, after ``minimum_days`` total active days.
    ``start_unknown``: no start date to count from. ``too_sparse``: fewer than 3 doses are
    expected in any 30-day scoring window (monthly, yearly, a short course)."""

    status: Literal["available", "waiting", "start_unknown", "too_sparse"]
    minimum_days: int | None = None
    available_on: datetime.date | None = None


class SupplementOutBase(BaseModel):
    # Every SupplementOut field except `supply`: the public /api/v1 response (which never carries
    # supply) subclasses this, so its contract stays supply-free.
    id: uuid.UUID
    member_id: uuid.UUID
    kind: str = "supplement"
    active: bool
    frequency: str
    # The effective schedule: the stored one, else derived from a legacy row's frequency.
    schedule: DoseSchedule
    is_course: bool = False
    # Derived: a course whose planned end has passed (finished). days_remaining = days
    # left in an active course (0 = ends today), null for ongoing meds / non-courses.
    course_complete: bool = False
    days_remaining: int | None = None
    started_on: datetime.date | None
    ended_on: datetime.date | None
    name: str
    brand: str | None = None
    dose: float | None = None
    dose_unit: str | None = None
    form: str | None = None
    timing: str | None = None  # when: morning/noon/evening/night…
    intake_timing: str | None = None  # with_food/empty_stomach/before_food/after_food/with_water
    route: str | None = None  # medication route (oral/topical/injection/…)
    prescriber: str | None = None
    source_url: str | None = None
    notes: str | None = None
    storage: str | None = None
    nutrients: dict[str, float] = Field(default_factory=dict)
    # Structured identity. supplement_class is always populated (stored override, else
    # derived from the name server-side). code_system is 'unii' when a UNII is set; the
    # code/display come from the encrypted payload.
    supplement_class: str | None = None
    code_system: str | None = None  # 'unii' when coded, else null
    unii_code: str | None = None
    unii_display: str | None = None
    # "Keep private": excluded from reports, caregiver digest, and the assistant.
    exclude_from_processing: bool = False
    # Every recorded period, oldest first. `started_on`/`ended_on` above describe only the
    # CURRENT period (reactivation clears the end date); this is the full history and is what
    # the measurement-chart regimen overlay draws. Empty for rows that never had a start date.
    spans: list[SupplementSpanOut] = Field(default_factory=list)
    # Derived (Tier-0). taken_today = today's target met; doses_today = #logged today;
    # target_per_day = doses per dose day (len(slots)); null for as_needed.
    # due_today = today is a dose day. adherence_30d = doses taken / doses expected over the
    # days the supplement was active in the last 30 (schedule-aware; compute_adherence names the
    # days left out). Its NULL means TWO
    # different things and a client must never collapse them: as_needed (no schedule to be
    # adherent to) OR a scheduled regimen with too little history to score yet
    # (compute_adherence's _MIN_ACTIVE_DAYS / _MIN_EXPECTED_DOSES). A medication added today
    # reads as the second, and labelling it "As needed" is a false claim about the regimen.
    taken_today: bool = False
    doses_today: int = 0
    # Today's doses marked as skipped: not in `doses_today`, and no longer asked for.
    skipped_today: int = 0
    target_per_day: int | None = None
    due_today: bool = False
    adherence_30d: float | None = None
    # Why there is no figure yet, and when there will be (dose_schedule
    # .adherence_availability over the same schedule day and 30-day window as adherence_30d).
    # Null for as_needed. Derived Tier-0; old clients and cached responses omit it.
    adherence_availability: AdherenceAvailabilityOut | None = None
    # The reminder clock-times currently set (distinct scheduled_time of its reminders),
    # so the edit form can prefill; reminder_event_id is the earliest reminder (if any).
    reminder_times: list[str] = Field(default_factory=list)
    reminder_event_id: uuid.UUID | None = None


class SupplementOut(SupplementOutBase):
    # How much is left and when it runs out; null when supply tracking is off.
    supply: SupplyOut | None = None
    # The first day the current schedule set the doses; null = since the start. Adherence leaves
    # earlier days out, because an older schedule set their doses.
    schedule_from: datetime.date | None = None
    # The clock time of today's reminder that each dose in ``doses_today`` or
    # ``skipped_today`` answers.
    answered_times: list[str] = Field(default_factory=list)
    # From yesterday to six days ahead, the days whose reminders are not at ``reminder_times``: a
    # day without any, or a cycle's on-day whose reminder was moved. Other days use
    # ``reminder_times``.
    reminder_times_by_day: dict[datetime.date, list[str]] = Field(default_factory=dict)


class SupplementIntakeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    supplement_id: uuid.UUID
    member_id: uuid.UUID
    taken_on: datetime.date
    taken_at: datetime.datetime | None = None
    # A skipped dose was not taken: it answers its reminder and counts as missed in adherence.
    status: Literal["taken", "skipped"] = "taken"
    source: str = "manual"
    # The actual dose taken when it differed from the regimen (decrypted); else null.
    dose: str | None = None


def _plausible_dose_time(value: datetime.datetime) -> datetime.datetime:
    # Some clients send year 1 for "unset": filed there, the dose would never count as taken.
    if not 1900 <= value.year < 9999:
        raise ValueError("taken_at is out of range; leave it out for now")
    return value


# Zoned: the clients can place a time without a zone on no day, so its dose never counts.
DoseTime = Annotated[AwareDatetime, AfterValidator(_plausible_dose_time)]


class SupplementIntakeCreate(BaseModel):
    # Default: the schedule's local day for a timed item, else the server date.
    taken_on: datetime.date | None = None
    # `skipped`: the dose was deliberately not taken; it has no `dose`.
    status: Literal["taken", "skipped"] = "taken"
    source: ClientSourceText = Field(default="manual", max_length=PROTOCOL_TEXT_MAX)
    # Optional overrides for "taken with different parameters" (e.g. from a reminder).
    taken_at: DoseTime | None = None  # actual time taken
    dose: str | None = Field(default=None, max_length=120)  # actual dose if it differed
    # The reminder this dose answers: its clock time ("HH:MM") and its day, by default the day the
    # dose is filed on. That reminder then stops, instead of the day's earliest. One that doesn't
    # exist, or is for another day than the dose, is ignored.
    reminder_time: str | None = Field(default=None, max_length=PROTOCOL_TEXT_MAX)
    reminder_on: datetime.date | None = None

    @model_validator(mode="after")
    def _a_skipped_dose_has_no_amount(self) -> Self:
        if self.status == "skipped" and (self.dose or "").strip():
            raise ValueError("a skipped dose has no amount")
        return self


class SupplementCatalogItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: str = "supplement"
    name: str
    default_dose: float | None = None
    default_unit: str | None = None
    form: str | None = None
    category: str | None = None  # ingredient class — same vocabulary as SUPPLEMENT_CLASSES
    unii: str | None = None  # FDA UNII substance code (seeded / DSLD-imported), if known
    source: str = "seed"  # seed | custom | dsld — provenance of this catalog row
    is_custom: bool = False


class IntegrationOut(BaseModel):
    """A configured integration — never includes credentials."""

    id: uuid.UUID
    provider: str
    beta: bool
    member_id: uuid.UUID
    member_name: str | None = None
    status: str
    region: str | None = None
    last_synced_at: datetime.datetime | None = None
    last_error: str | None = None
    reading_count: int = 0

    # Scope-optional endpoints this grant could not read on its last complete pull
    # (e.g. ["workout"] for an Oura consent given before workouts were requested).
    unavailable: list[str] = Field(default_factory=list)


class OAuthAuthorizeOut(BaseModel):
    """Where to send the user to authorize an OAuth health connector. The state is a
    short-lived signed token tying the eventual callback to this request."""

    provider: str
    authorize_url: str


class OAuthComplete(BaseModel):
    """The code the provider redirected back to the web SPA, posted here to finish
    connecting. ``state`` is validated against the signed value from /authorize."""

    member_id: uuid.UUID
    code: str = Field(min_length=1, max_length=4000)
    state: str = Field(min_length=1, max_length=4000)


class HealthSourceCreate(BaseModel):
    member_id: uuid.UUID
    kind: SourceKind = SourceKind.other
    label: str = Field(min_length=1, max_length=120)
    external_id: str | None = Field(default=None, max_length=200)


class HealthSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    member_id: uuid.UUID
    kind: SourceKind
    label: str
    external_id: str | None
    last_synced_at: datetime.datetime | None
    reading_count: int


class ImportRejection(BaseModel):
    """One reading the import declined, and why — so "N imported" stops being the whole story."""

    metric: str | None = None
    value: float | None = None
    unit: str | None = None
    measured_at: datetime.datetime | None = None
    reason: str


class ImportIssue(BaseModel):
    row: int | None = Field(default=None, ge=1)
    column: Literal["Value", "Blood pressure", "Date/time", "Metric"] | None = None
    code: Literal[
        "not_number",
        "missing_value",
        "invalid_date",
        "invalid_bp",
        "unsupported_row",
        "unreadable_file",
    ]
    value: str | None = Field(default=None, max_length=80)
    message: str = Field(max_length=240)


class MeasurementImportResult(BaseModel):
    """What an import actually did.

    It used to report only `created` + a count of unparseable rows, so a file containing an
    impossible weight, a nonsense unit and an unknown metric came back as a flat
    "7 imported." — the user had no way to know anything had been coerced or dropped.

    `skipped` counts ROWS THE PARSER COULD NOT READ. It used to be `len(errors)`, which
    now gains a message for duplicates and one for rejected rows and so reported
    1-2 regardless of file size; `duplicates` and `rejected` own those outcomes now.
    """

    created: int
    skipped: int  # rows the parser could not read (see health_import.count_failed_rows)
    errors: list[str] = []  # first N messages, summary lines first, for the user to fix
    issues: list[ImportIssue] | None = Field(default=None, max_length=25)
    # Rows dropped because they already existed (re-uploading the same export).
    duplicates: int = 0
    # Rows refused as physiologically impossible, itemised.
    rejected: list[ImportRejection] = []
    # Units folded onto their canonical spelling ("Kilogrammes" → "kg"), as {from: to}.
    normalised_units: dict[str, str] = {}


class ImportLimits(BaseModel):
    """Server-owned ceilings, echoed to every client so no client hardcodes a promise.

    Both row caps travel in the payload rather than into three copies of a
    string, so moving a ceiling does not leave stale copy on web, Android and iOS.
    """

    max_import_rows: int  # app.api.measurement.MAX_IMPORT_ROWS - readings written per commit
    max_parse_rows: int  # app.services.health_import.MAX_PARSE_ROWS - readings read per file
    max_upload_mb: int  # Settings.max_upload_mb - the body cap the upload is rejected at


class ImportSeriesSummary(BaseModel):
    """One metric series inside a staged import: how many, over what range, in what unit.

    The unit is the CANONICAL one (post `normalise_unit`), so a lb/kg mis-parse is visible
    before commit rather than after. Preview-only: these are decrypted values,
    never persisted as Tier-0 columns (the "NEVER add value aggregates" rule on
    app/models/measurement.py).
    """

    metric_type: MetricType
    custom_metric: str | None = None
    label: str  # human series label, built server-side
    unit: str | None = None
    count: int
    min_value: float
    max_value: float
    min_value2: float | None = None
    max_value2: float | None = None
    value2_count: int | None = None
    first_at: datetime.datetime
    last_at: datetime.datetime


class ImportPreviewOut(BaseModel):
    """A dry run: what committing this file WOULD do. Nothing has been written yet.

    Returned by POST /families/{family_id}/measurements/import/preview, which stages the
    parsed samples on an ImportRun in `pending`. `rejected` and `normalised_units` reuse the
    vocabulary established on MeasurementImportResult; `warnings` carries the whole-file
    messages and `errors` the row-level ones, so a file with 25+ bad rows can no longer bury
    the "only the first N readings" notice.
    """

    run_id: uuid.UUID
    member_id: uuid.UUID
    format: str  # the IMPORTERS key actually parsed with
    detection: Literal["certain", "ask", "unknown"]  # server-side only; no client twin
    filename: str
    # --- figures: the row is New / Already there / Unreadable / In file ---
    rows: int  # recognised readings this run considered
    staged: int  # would be written on commit  (NOT `created` - see R2)
    duplicates: int  # already present for this member
    skipped: int  # rows the parser could not read
    truncated: int  # recognised NEW readings dropped by max_import_rows
    rejected: list[ImportRejection] = []  # refused as implausible, itemised
    normalised_units: dict[str, str] = {}  # {"Kilogrammes": "kg"}
    span_start: datetime.datetime | None = None
    span_end: datetime.datetime | None = None
    series: list[ImportSeriesSummary] = []
    warnings: list[str] = []  # whole-file messages (truncation, "very large export", ...)
    errors: list[str] = []  # row-level messages, first 25
    issues: list[ImportIssue] | None = Field(default=None, max_length=25)
    limits: ImportLimits
    expires_at: datetime.datetime  # after this the staged run is pruned


class ImportRunOut(BaseModel):
    """One row of import history: Tier-0 only, listable without opening the crypto boundary.

    Carries `created` (actually written) and `rejected_count` (an integer), never `staged`
    and never the itemised `rejected` list - those live on the preview and inside the run's
    encrypted payload.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    member_id: uuid.UUID
    format: str
    filename: str
    status: Literal["pending", "completed", "failed"]
    rows: int
    created: int  # actually written  (NOT `staged` - see R2)
    duplicates: int
    skipped: int
    truncated: int
    rejected_count: int
    source_id: uuid.UUID | None = None
    created_at: datetime.datetime
    completed_at: datetime.datetime | None = None


class ImportRunListOut(BaseModel):
    """The history list plus the ceilings, so the Import data page can paint its hero copy
    ("up to 25 MB", "up to 20,000 readings per file") without a second round trip and
    without a fourth endpoint (three endpoints, not six)."""

    runs: list[ImportRunOut] = []
    limits: ImportLimits


def _validate_collection_date(v: datetime.date) -> datetime.date:
    """A sample cannot have been collected in the future, and 1900 is well before any living
    person's bloodwork. Unbounded, a single 2099-dated panel hijacks the whole Labs page: the
    verdict band reads "LATEST RESULTS · 12/31/2099" and the trend chart's X axis spans 73
    years. `phenoage_for_member` already filters `collected_on <= today`, so without this the
    two disagree about whether future results exist. Shared by create and update so the rule
    can't drift between them."""
    # One day of slack: a user in UTC+13 can be a calendar day ahead of the server.
    if v > datetime.date.today() + datetime.timedelta(days=1):
        raise ValueError("collected_on cannot be in the future")
    if v < datetime.date(1900, 1, 1):
        raise ValueError("collected_on is implausibly early")
    return v


class LabResultIn(BaseModel):
    # Every free-text field is BOUNDED. These are Tier-1 (encrypted) blobs with no other size
    # gate: unbounded, a single 200-result panel could store arbitrarily many megabytes, and
    # `PanelBlock` renders `notes` into a table cell — a long one blew the Labs page out to a
    # 1.8-million-pixel horizontal scroll. `analyte` is Tier-0 and slug-shaped by contract, so
    # it is pattern-checked too (it also keys the trend series).
    model_config = ConfigDict(allow_inf_nan=False)

    analyte: str = Field(
        min_length=1,
        max_length=60,
        pattern=r"^[a-z0-9_]+$",
        description="Catalog key (e.g. 'hba1c') or a custom slug.",
    )
    value: RequestNumber | None = None
    value_text: str | None = Field(default=None, max_length=200)  # qualitative, e.g. "Negative"
    unit: str | None = Field(default=None, max_length=30)
    ref_low: RequestNumber | None = None
    ref_high: RequestNumber | None = None
    ref_text: str | None = Field(default=None, max_length=200)  # free-text reference
    # Stored only while the row carries a range (ref_low, ref_high or a non-blank ref_text).
    ref_source: LabRefSource | None = None
    # The report's own flag, recorded by the person; omitted = computed from the range.
    flag: ResultFlag | None = None
    notes: str | None = Field(default=None, max_length=2000)


class LabResultOut(BaseModel):
    id: uuid.UUID
    analyte: str
    value: float | None
    value_text: str | None
    unit: str | None
    ref_low: float | None
    ref_high: float | None
    ref_text: str | None
    ref_source: LabRefSource | None = None
    # The flag to show: the recorded report flag when there is one, else the range comparison.
    flag: ResultFlag
    # The flag the person recorded from the report (null = not marked), so an editor re-opens
    # with it and an edit can send it back. Distinct from `flag`, which is always resolved.
    report_flag: ResultFlag | None = None
    notes: str | None


class LabPanelCreate(BaseModel):
    member_id: uuid.UUID
    panel_type: str = Field(
        min_length=1,
        max_length=60,
        pattern=r"^[a-z0-9_]+$",
        description="Catalog key (e.g. 'lipid') or 'custom'.",
    )
    panel_name: str = Field(min_length=1, max_length=200)
    collected_on: datetime.date
    fasting: bool = False
    source: ClientObservationSource = ObservationSource.lab_import
    document_id: uuid.UUID | None = None
    lab_name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)
    exclude_from_processing: bool | None = Field(
        default=None,
        description="Keep private: exclude this panel from reports, share links, the "
        "portable archive, the caregiver overview, /api/v1 and the assistant. Omitted: the "
        "family's 'Private by default' setting.",
    )
    results: list[LabResultIn] = Field(default_factory=list, max_length=200)

    @field_validator("collected_on")
    @classmethod
    def _sane_collection_date(cls, v: datetime.date) -> datetime.date:
        return _validate_collection_date(v)

    @field_validator("results")
    @classmethod
    def _no_duplicate_analytes(cls, v: list[LabResultIn]) -> list[LabResultIn]:
        """One analyte appears at most once per panel. Two rows for the same analyte in one
        draw make `latestPerAnalyte` pick "current" and "previous" from the SAME panel, so the
        UI reports a result as improving/worsening against itself."""
        seen = {r.analyte for r in v}
        if len(seen) != len(v):
            raise ValueError("each analyte may appear only once per panel")
        return v


class LabPanelUpdate(BaseModel):
    """Edit a recorded panel. `member_id` is absent on purpose — a panel can't change person.

    Results are replaced WHOLESALE (a panel is edited as one unit, like a workout session):
    partial per-result patching would need stable client-side result ids and buys nothing,
    since the editor already holds every row. Until this existed the only way to fix a typo
    was to delete the panel and retype every analyte.
    """

    panel_type: str | None = Field(
        default=None, min_length=1, max_length=60, pattern=r"^[a-z0-9_]+$"
    )
    panel_name: str | None = Field(default=None, min_length=1, max_length=200)
    collected_on: datetime.date | None = None
    fasting: bool | None = None
    source: ClientObservationSource | None = None
    document_id: uuid.UUID | None = None
    lab_name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)
    exclude_from_processing: bool | None = None
    results: list[LabResultIn] | None = Field(default=None, max_length=200)

    @field_validator(
        "panel_type", "panel_name", "collected_on", "fasting", "source", "exclude_from_processing"
    )
    @classmethod
    def _non_null_required_fields(cls, value: Any) -> Any:
        return _require_non_null(value)

    @field_validator("collected_on")
    @classmethod
    def _sane_collection_date(cls, v: datetime.date | None) -> datetime.date | None:
        return None if v is None else _validate_collection_date(v)

    @field_validator("results")
    @classmethod
    def _no_duplicate_analytes(cls, v: list[LabResultIn] | None) -> list[LabResultIn] | None:
        if v is not None and len({r.analyte for r in v}) != len(v):
            raise ValueError("each analyte may appear only once per panel")
        return v


class LabPanelOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    document_id: uuid.UUID | None
    panel_type: str
    panel_name: str
    collected_on: datetime.date
    fasting: bool
    source: ObservationSource
    lab_name: str | None
    notes: str | None
    exclude_from_processing: bool = False
    results: list[LabResultOut]
    created_at: datetime.datetime


class LabTrendPoint(BaseModel):
    # The RESULT id: the identity of a point across trend pages. panel_id is only
    # the association — two analytes of one panel share it.
    id: uuid.UUID
    panel_id: uuid.UUID
    collected_on: datetime.date
    value: float | None
    unit: str | None
    ref_low: float | None
    ref_high: float | None
    ref_source: LabRefSource | None = None
    flag: ResultFlag


class PhenoAgeContributorOut(BaseModel):
    """One marker's contribution, so the estimate always shows its inputs."""

    key: str
    label: str
    value: float
    unit: str
    direction: str
    effect_years: float
    detail: str


class PhenoAgeOut(BaseModel):
    """Biological age (Levine 2018 PhenoAge) from the member's recent bloodwork.

    A population mortality-risk model, NOT a diagnostic — the clients must say so. Absent
    entirely (404) when any of the nine markers is missing or the person has no birth date;
    the model is never computed from imputed inputs.
    """

    phenotypic_age: float
    chronological_age: float
    age_delta: float
    headline: str
    contributors: list[PhenoAgeContributorOut]


class CaregiverMemberRow(BaseModel):
    """One person's health pulse in the caregiver overview. All counts are Tier-0-derived
    except the lab-flag counts (decrypted through one boundary open server-side)."""

    member_id: uuid.UUID
    member_name: str
    is_self: bool = False
    overdue_reminders: int = 0  # past-due, still-scheduled appointments/tests
    upcoming_events: int = 0  # scheduled appointments in the next window
    abnormal_labs_recent: int = 0  # low/high/abnormal + critical results in the lab window
    critical_labs_recent: int = 0  # critical_low/critical_high only
    # Non-private lab RESULTS collected in the same lab window — the denominator for
    # abnormal_labs_recent (0 == no labs on record in the window, not "all normal").
    labs_recent: int = 0
    # This person's appointments, scheduled or completed, any date — 0 == none on record at all.
    appointments_tracked: int = 0
    # The newest non-private lab result and attended appointment, whatever their age. Null says
    # nothing to show, not that none exist: a private one is never hinted at.
    last_lab_on: datetime.date | None = None
    last_appointment_on: datetime.date | None = None
    supplements_tracked: int = 0  # active supplements/meds with a measurable schedule
    supplements_assessed: int = Field(default=0, ge=0)
    supplements_unassessed: int = Field(default=0, ge=0)
    supplements_behind: int = 0  # of those, how many are below the adherence target
    supplement_adherence: float | None = None  # worst-case (min) recent adherence, 0..1
    # The days that figure covers: the overview's window, or 28 for a regimen too sparse for it.
    supplement_adherence_window_days: int | None = Field(default=None, gt=0)


class CaregiverOverviewOut(BaseModel):
    members: list[CaregiverMemberRow] = Field(default_factory=list)
    generated_on: datetime.date
    adherence_window_days: int = Field(default=14, gt=0)


class NotificationOut(BaseModel):
    id: uuid.UUID
    kind: str = "reminder"  # reminder | family_history | adherence_drop | …
    member_id: uuid.UUID
    member_name: str
    due_on: datetime.date
    read: bool
    # Reminder-only fields (absent for family-history alerts).
    event_id: uuid.UUID | None = None
    event_type: EventType | None = None
    # For measurement reminders (event_type=measurement): which metric to log, so a
    # tapped reminder can open the logging form pre-filled for that person + metric.
    metric_type: MetricType | None = None
    custom_metric: str | None = None
    # For supplement reminders (event_type=supplement): the regimen item, so the
    # notification can show its dose and offer "taken as prescribed / adjust".
    supplement_id: uuid.UUID | None = None
    # For assessment reminders (event_type=assessment): which questionnaire to re-take,
    # so a tapped reminder opens the take-assessment flow for that instrument + person.
    questionnaire_key: str | None = None
    # For check-in reminders (event_type=checkin): the linked condition, so a tapped
    # reminder opens that condition hub's daily check-in (its pack picks the toggle fields).
    record_id: uuid.UUID | None = None
    title: str | None = None
    scheduled_for: datetime.date | None = None
    scheduled_time: str | None = None
    # Family-history-only: True when the condition was also shared (details live
    # in the recipient's Family History); the message stays generic regardless.
    shared: bool = False
    # link_request / link_confirmed / connection_accepted: identifies the
    # connection (and, for links, the proposed link) so the notification can
    # deep-link straight to that connection's review page.
    connection_id: uuid.UUID | None = None
    link_id: uuid.UUID | None = None
    # support: an operator replied to YOUR ticket (user-scoped — co-members never see
    # it). Deep-links to /support?ticket=<ticket_id>.
    ticket_id: uuid.UUID | None = None
    # inbox / inbox_held: caller-owned mail; deep-links to /inbox/<id>.
    inbound_message_id: uuid.UUID | None = None
    # file_blocked: the blocked document (None for a member photo); deep-links to it.
    document_id: uuid.UUID | None = None
    # supply_low / supply_out: "medication" | "supplement", beside supplement_id.
    regimen_kind: str | None = None
    # security_reset_hold: what is waiting now, as in ``MeResponse.reset_hold_kind``, so a phone's
    # system notification can name it without reading /me.
    reset_hold_kind: Literal["reset", "recovery", "recovery_ready"] | None = None


class NextDueOut(BaseModel):
    """Earliest upcoming timed reminder or held refill alert the bell would show once due —
    the Android poller arms a one-shot wake for it."""

    next_due_at: datetime.datetime | None = None


# Catalogue carriers ↔ web lib/types.ts, Android data/ApiModels.kt,
# iOS Data/ApiModelsClinical.swift (ConditionConceptOut / ConditionCatalogOut).
class ConditionConceptOut(BaseModel):
    label: str
    icd10: str
    snomed: str
    loinc: str
    category: str


class ConditionCatalogOut(BaseModel):
    concepts: list[ConditionConceptOut]


# A record date is exactly a day, a year, or unknown. Twins: web lib/records.ts,
# Android ui/Records.kt, iOS UI/Records.swift.
DatePrecision = Literal["day", "year", "unknown"]


# Age at onset in completed years. Twins: web lib/recordOnset.ts, Android
# ui/RecordOnset.kt, iOS UI/RecordOnset.swift; server rules app/services/record_onset.py.
OnsetPrecision = Literal["years", "approximate", "unknown"]


class RecordCreate(BaseModel):
    member_id: uuid.UUID
    record_type: RecordType
    # Omitted: derived from occurred_on (day, else unknown). "year" sends occurred_year and a
    # null occurred_on; "unknown" sends neither and approximate false.
    date_precision: DatePrecision | None = None
    occurred_on: datetime.date | None = None  # start / occurred-on date
    occurred_year: StrictInt | None = Field(default=None, ge=1, le=9999)
    occurred_on_approximate: bool = False  # date (day or year) is a best guess, not exact
    ended_on: datetime.date | None = None  # end date (e.g. end of a medication course)
    title: ClinicalText
    body: ClinicalText | None = None
    exclude_from_processing: bool = False
    is_hereditary: bool = False
    inheritance_pattern: InheritancePattern | None = None
    # Optional coded concept (medical taxonomy). Free text still works without it.
    code_system: TaxonomySystem | None = None
    code: str | None = Field(default=None, max_length=40)
    code_display: str | None = Field(default=None, max_length=200)
    # Structured, type-specific fields (medication dose/frequency/route/prescriber,
    # allergy/intolerance reaction/severity, …). Encrypted at rest.
    details: dict[ClinicalText, ClinicalText] | None = None
    # Age at onset (encrypted inside details): a whole age 0-130 with "years" (exact) or
    # "approximate", or null with "unknown". Invalid shapes are 422 `invalid_onset_age`.
    onset_age_years: StrictInt | None = Field(default=None, ge=0, le=130)
    onset_age_precision: OnsetPrecision = "unknown"


class RecordUpdate(BaseModel):
    """Partial update of a record. Only provided fields change.

    Coding: omit all three of ``code_system``/``code``/``code_display`` to keep the saved
    code, send all three null to clear it, or all three set to replace it; renaming a coded
    record needs one of those (422 ``record_coding_choice_required``). Dates: a full editor
    sends ``date_precision`` with all its fields; touching the date of a year-precision record
    without ``date_precision`` is a 409 ``record_precision_upgrade_required``."""

    record_type: RecordType | None = None
    date_precision: DatePrecision | None = None
    occurred_on: datetime.date | None = None
    occurred_year: StrictInt | None = Field(default=None, ge=1, le=9999)
    occurred_on_approximate: bool | None = None
    ended_on: datetime.date | None = None
    title: ClinicalText | None = None
    body: ClinicalText | None = None
    exclude_from_processing: bool | None = None
    is_hereditary: bool | None = None
    inheritance_pattern: InheritancePattern | None = None
    code_system: TaxonomySystem | None = None
    code: str | None = Field(default=None, max_length=40)
    code_display: str | None = Field(default=None, max_length=200)
    # Replaces ordinary details only; an established onset survives it. Change or clear the
    # onset with the typed fields (clear: null age + "unknown").
    details: dict[ClinicalText, ClinicalText] | None = None
    onset_age_years: StrictInt | None = Field(default=None, ge=0, le=130)
    onset_age_precision: OnsetPrecision | None = None

    @field_validator(
        "record_type",
        "occurred_on_approximate",
        "title",
        "exclude_from_processing",
        "is_hereditary",
    )
    @classmethod
    def _required_fields_not_null(
        cls, value: RecordType | bool | str | None
    ) -> RecordType | bool | str:
        return _require_non_null(value)


class ConditionExistsDetail(BaseModel):
    code: Literal["condition_exists"] = "condition_exists"
    message: str
    record_id: uuid.UUID = Field(description="The active condition this one duplicates.")


class ConditionExistsOut(BaseModel):
    detail: ConditionExistsDetail


class RecordErrorDetail(BaseModel):
    code: Literal[
        "invalid_record_date",
        "invalid_record_coding",
        "invalid_record_title",
        "invalid_record_import",
        "record_coding_choice_required",
        "record_precision_upgrade_required",
        "invalid_onset_age",
    ]
    message: str


class RecordErrorOut(BaseModel):
    """A record write refused before anything changed; the message never echoes values."""

    detail: RecordErrorDetail


class FamilyBusyOut(BaseModel):
    """409 from the family write lock (`FamilyBusy`): retry after `Retry-After`."""

    detail: Literal["Your family is busy. Please try again."] = (
        "Your family is busy. Please try again."
    )


class RecordOut(BaseModel):
    """Decrypted view of a record (only returned to authorized users)."""

    id: uuid.UUID
    member_id: uuid.UUID
    record_type: RecordType
    date_precision: DatePrecision
    occurred_on: datetime.date | None
    occurred_year: int | None = None
    occurred_on_approximate: bool = False
    ended_on: datetime.date | None = None
    title: str
    body: str | None
    exclude_from_processing: bool
    is_hereditary: bool
    inheritance_pattern: InheritancePattern | None
    code_system: TaxonomySystem | None = None
    code: str | None = None
    code_display: str | None = None
    details: dict[str, str] | None = None
    # Derived from the reserved detail keys; missing or malformed reads unknown.
    onset_age_years: int | None = None
    onset_age_precision: OnsetPrecision = "unknown"


# --- Health-history intake -----------------------------------------------------------
#
# The intake CATALOG is Tier-0 reference content the clients render generically (see
# app/services/intake_catalog.py). Groups have a `kind`: "fields" (flat questions),
# "conditions" (checklist by body system), or "list" (repeatable entries).


class IntakeOption(BaseModel):
    value: str
    label: str


class IntakeField(BaseModel):
    id: str
    group: str
    kind: str  # choice | multi | text | date | number | bool | concept
    label: str
    options: list[IntakeOption] = Field(default_factory=list)
    # For kind="concept": which curated catalog category to search ("Condition"/"Allergy").
    concept_category: str | None = None
    optional: bool = True


class IntakeConcept(BaseModel):
    label: str
    icd10: str = ""
    snomed: str = ""


class IntakeConditionSystem(BaseModel):
    key: str
    label: str
    items: list[IntakeConcept] = Field(default_factory=list)


class IntakeGroup(BaseModel):
    key: str
    label: str
    description: str = ""
    kind: str  # fields | conditions | list
    questions: list[IntakeField] = Field(default_factory=list)  # kind="fields"
    by_system: list[IntakeConditionSystem] = Field(default_factory=list)  # kind="conditions"
    entry_fields: list[IntakeField] = Field(default_factory=list)  # kind="list" (repeatable)
    # Optional embedded scored screeners, referenced by questionnaire_catalog key.
    screeners: list[str] = Field(default_factory=list)


class IntakeCatalogOut(BaseModel):
    version: int
    groups: list[IntakeGroup]


# --- intake answers (submitted by the wizard or the public filler) ---
# Every list + string is bounded, so the validated model is also a logical size cap on
# the unauthenticated write path (on top of the raw-body byte cap in app/api/public.py).


class IntakeDemographics(BaseModel):
    sex: str | None = Field(default=None, max_length=20)
    birth_date: datetime.date | None = None
    birth_year: int | None = Field(default=None, ge=1850, le=2200)
    blood_type: str | None = Field(default=None, max_length=8)


class IntakeConditionAnswer(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    display: str | None = Field(default=None, max_length=200)
    # One of the listed systems (or none/null = uncoded); anything else is refused.
    code_system: TaxonomySystem | None = None
    code: str | None = Field(default=None, max_length=40)


class IntakeMedicationAnswer(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    dose: RequestNumber | None = Field(default=None, ge=0)
    dose_unit: str | None = Field(default=None, max_length=20)
    frequency: str | None = Field(default=None, max_length=20)
    route: str | None = Field(default=None, max_length=40)


class IntakeAllergyAnswer(BaseModel):
    type: str | None = Field(default=None, max_length=20)  # allergy | intolerance
    substance: str = Field(min_length=1, max_length=200)
    reaction: str | None = Field(default=None, max_length=200)
    severity: str | None = Field(default=None, max_length=30)
    code_system: TaxonomySystem | None = None
    code: str | None = Field(default=None, max_length=40)


class IntakeProcedureAnswer(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    year: int | None = Field(default=None, ge=1850, le=2200)
    facility: str | None = Field(default=None, max_length=200)


class IntakeFamilyHistoryAnswer(BaseModel):
    condition: str = Field(min_length=1, max_length=200)
    relative: str | None = Field(default=None, max_length=60)
    hereditary: bool = False
    inheritance_pattern: str | None = Field(default=None, max_length=40)
    code_system: TaxonomySystem | None = None
    code: str | None = Field(default=None, max_length=40)


class IntakeImmunizationAnswer(BaseModel):
    vaccine: str = Field(min_length=1, max_length=160)
    date: datetime.date | None = None


class IntakeLifestyle(BaseModel):
    smoking: str | None = Field(default=None, max_length=40)
    alcohol: str | None = Field(default=None, max_length=40)
    exercise: str | None = Field(default=None, max_length=40)


class IntakeScreenerAnswer(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    # {question_id: chosen value}. Bounded by the surrounding list cap + body byte cap;
    # validated against the questionnaire catalog when scored (server-side).
    answers: dict[str, int] = Field(default_factory=dict)


class IntakeAnswers(BaseModel):
    demographics: IntakeDemographics | None = None
    conditions: list[IntakeConditionAnswer] = Field(default_factory=list, max_length=200)
    medications: list[IntakeMedicationAnswer] = Field(default_factory=list, max_length=100)
    allergies: list[IntakeAllergyAnswer] = Field(default_factory=list, max_length=100)
    procedures: list[IntakeProcedureAnswer] = Field(default_factory=list, max_length=100)
    family_history: list[IntakeFamilyHistoryAnswer] = Field(default_factory=list, max_length=200)
    immunizations: list[IntakeImmunizationAnswer] = Field(default_factory=list, max_length=100)
    lifestyle: IntakeLifestyle | None = None
    screeners: list[IntakeScreenerAnswer] = Field(default_factory=list, max_length=20)


class IntakeSubmissionCreate(BaseModel):
    answers: IntakeAnswers


class IntakeSubmissionOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    status: str  # pending | applied | rejected
    source: str  # local | link | invite
    created_at: datetime.datetime
    applied_at: datetime.datetime | None = None
    # Per-domain counts for the review UI (how many of each were submitted).
    summary: dict[str, int] = Field(default_factory=dict)
    # Decrypted answers, for review before applying (PHI — returned only to an
    # authenticated family member on the review endpoints, never on any public path).
    answers: dict[str, Any] | None = None


class IntakeSubmissionSummaryOut(BaseModel):
    """One row of the review list — metadata only. The answers (and anything derived
    from them) come only from the authorised per-submission detail."""

    id: uuid.UUID
    member_id: uuid.UUID
    status: str  # pending | applied | rejected
    source: str  # local | link | invite
    created_at: datetime.datetime
    applied_at: datetime.datetime | None = None


class IntakeLinkCreate(BaseModel):
    expires_in_days: int = Field(default=14, ge=1, le=365)
    # How many submissions the link accepts before it stops working (1..100).
    max_uses: int = Field(default=10, ge=1, le=100, strict=True)
    # A password is generated and required at the filler by default (double protection).
    password_protect: bool = True
    # If set, the link (and password, when protected) is emailed to this address.
    recipient_email: NormalizedEmail | None = None


class IntakeLinkOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    # token/url/password only present at creation — the token is stored hashed, so listed
    # links can't reproduce the URL/password (copy them when you create the link).
    token: str | None = None
    url: str | None = None
    password: str | None = None
    password_protected: bool = False
    emailed: bool = False
    expires_at: datetime.datetime
    created_at: datetime.datetime
    revoked_at: datetime.datetime | None = None
    last_used_at: datetime.datetime | None = None
    use_count: int = 0
    # The link is exhausted (no longer accepts submissions) once use_count reaches it.
    max_uses: int


class IntakeShareMeta(BaseModel):
    """Public, no-PHI metadata for an intake link — lets the filler page show a gate +
    confirm who they're filling in for, before fetching the form."""

    family_name: str
    person_name: str  # the person's FIRST name, or a generic label
    requires_password: bool = False
    expires_at: datetime.datetime


class IntakePublicSubmitResult(BaseModel):
    """Generic acknowledgement for the unauthenticated submit — carries no PHI and does
    not reveal whether/what landed (the submission goes to the family's review queue)."""

    ok: bool = True


# --- Public developer API: personal access tokens -----------


class ApiScopeOut(BaseModel):
    """One grantable scope, for the mint UI's picker (served from API_SCOPES —
    clients render this generically, never hardcode the catalog)."""

    key: str
    description: str


class ApiTokenCreate(PasskeyRegisterBeginRequest):
    name: str = Field(min_length=1, max_length=120)
    # Family this token acts on; defaults to the caller's first/only unit when omitted
    # (the common case — one account, one family).
    family_id: uuid.UUID | None = None
    # Scope strings — literal keys from API_SCOPES, or the "read"/"write" umbrellas.
    scopes: list[str] = Field(default_factory=lambda: ["read"], max_length=40)
    read_only: bool = False
    write_only: bool | None = None
    # Omitted = 90 days; explicit null = never expires (long-lived integrations).
    expires_in: str | None = Field(default="90d", pattern=r"^(30d|90d|365d)$")


class ApiTokenOut(BaseModel):
    id: uuid.UUID
    name: str
    family_id: uuid.UUID
    scopes: list[str]
    read_only: bool
    last_four: str
    # Present ONLY in the create response — shown once, never retrievable again.
    token: str | None = None
    expires_at: datetime.datetime | None = None
    revoked_at: datetime.datetime | None = None
    last_used_at: datetime.datetime | None = None
    created_at: datetime.datetime


class ApiUsagePoint(BaseModel):
    day: datetime.date
    requests: int
    errors: int


class ApiUsageOut(BaseModel):
    key_id: uuid.UUID
    points: list[ApiUsagePoint]


from app.schemas.hubs import HubShareOut  # noqa: E402

ReportOut.model_rebuild()
ReportPreviewOut.model_rebuild()


class ParserErrorDetail(BaseModel):
    code: str
    message: str


class ParserErrorOut(BaseModel):
    detail: ParserErrorDetail | str | list[ValidationIssue]


class ParserApiErrorOut(BaseModel):
    error: ParserErrorDetail


from app.schemas.foreground import (
    ExtractionNotReadyDetail as ExtractionNotReadyDetail,  # noqa: E402
)
from app.schemas.foreground import ExtractionNotReadyOut as ExtractionNotReadyOut  # noqa: E402
from app.schemas.foreground import ForegroundErrorDetail as ForegroundErrorDetail  # noqa: E402
from app.schemas.foreground import ForegroundErrorOut as ForegroundErrorOut  # noqa: E402
from app.schemas.recent_auth import (  # noqa: F401
    ReauthFailedDetail,
    ReauthFailedResponse,
    RecentAuthRequiredDetail,
    RecentAuthRequiredResponse,
    StepUpOut,
    StepUpPasskeyBeginOut,
    StepUpPasskeyBeginRequest,
    StepUpRequest,
)
