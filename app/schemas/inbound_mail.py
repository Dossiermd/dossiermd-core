# app/schemas/inbound_mail.py
"""Email in — request/response models. Split out of the big
app/schemas/__init__.py like record_explanations.py."""

from __future__ import annotations

import datetime
import uuid
from typing import Literal

from pydantic import BaseModel, Field, StrictBool, model_validator

from app.models.document import DocumentType
from app.models.inbound_mail import InboundStatus, InboundVia
from app.schemas import (
    _HHMM,
    InsuranceClaimCreate,
    InsuranceClaimUpdate,
    MedicalExpenseCreate,
    MedicalExpenseUpdate,
    NormalizedEmail,
    RegimenDuplicateReviewDetail,
    SupplementCreate,
    SupplementUpdate,
)
from app.services.inbound_mail.constants import (
    MAX_ATTACHMENTS,
    MAX_FILED_RECORDS,
    MAX_MIME_PARTS,
    MAX_PROPOSALS,
)

# The splitter records at most MAX_MIME_PARTS leaves plus one ``too_many_parts`` marker.
_MAX_SUMMARY_PARTS = MAX_MIME_PARTS + 1

# What filing can add besides documents; the detail advertises them in this order.
RecordKind = Literal["appointment", "claim", "expense", "medication"]


class InboundProcessorPolicyOut(BaseModel):
    version: str = Field(min_length=1, max_length=64)
    processor: str = Field(min_length=1, max_length=80)
    processing_region: str = Field(min_length=1, max_length=64)
    retention_days: int = Field(ge=0)
    disclosure: str = Field(min_length=1, max_length=2000)
    privacy_url: str = Field(min_length=1, max_length=2048)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class InboundProcessorConsent(BaseModel):
    accepted: StrictBool
    version: str = Field(min_length=1, max_length=64)
    fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class InboundAddressOut(BaseModel):
    enabled: bool
    attachments_scanned: bool
    address: str | None = None
    processor_disclosure: str | None = None
    processor_policy: InboundProcessorPolicyOut | None = None
    consent_required: bool = True
    consent_current: bool = False
    setup_available: bool = False
    address_id: uuid.UUID | None = None


class InboundAddressAction(BaseModel):
    action: Literal["enable", "rotate", "disable"]
    processor_consent: InboundProcessorConsent | None = None
    previous_address_id: uuid.UUID | None = None


class TrustedSenderOut(BaseModel):
    id: uuid.UUID
    address: str
    origin: Literal["own", "accepted"]
    confirmed: bool
    created_at: datetime.datetime


class TrustedSenderCreate(BaseModel):
    address: NormalizedEmail


class ConfirmSenderOut(BaseModel):
    confirmed: bool


class InboxItemOut(BaseModel):
    id: uuid.UUID
    status: Literal["received", "processing", "policy_paused", "ready", "held", "failed"]
    sender_trust: Literal["trusted", "unknown", "unverified"] | None
    is_private: bool
    received_at: datetime.datetime
    expires_at: datetime.datetime
    from_address: str | None
    subject: str | None
    attachment_count: int
    proposal_count: int
    lab_hint_count: int
    suggested_member_id: uuid.UUID | None


class InboxCountsOut(BaseModel):
    ready: int
    held: int
    failed: int
    processing: int  # received + processing
    paused: int = 0


class InboxPartOut(BaseModel):
    part_id: str
    filename: str
    content_type: str
    size: int
    kind: Literal["attachment", "ics", "dropped"]
    drop_reason: str | None = None
    password_needed: bool = False
    infected: bool = False
    suggested_type: DocumentType | None = None
    lab_hint: int = 0


class InboxProposalOut(BaseModel):
    proposal_id: str
    kind: Literal["new", "reschedule", "cancel", "cancel_series"]
    date: datetime.date
    time: str | None = None
    end_time: str | None = None
    tz: str | None = None
    title: str | None = None
    clinician: str | None = None
    location: str | None = None
    confidence: float
    source: Literal["ics", "text"]
    match_event_id: uuid.UUID | None = None


class InboxItemDetailOut(InboxItemOut):
    original_from: str | None = None
    sent_at: datetime.datetime | None = None
    body_text: str = ""
    parts: list[InboxPartOut] = Field(default_factory=list, max_length=_MAX_SUMMARY_PARTS)
    suggestion_reason: str | None = None
    proposals: list[InboxProposalOut] = []
    # What this server will accept for this caller — [] for a private or non-ready item.
    # An older server omits it, so clients show no "Add to your records" section.
    can_add: list[RecordKind] = []


class InboxAcceptRequest(BaseModel):
    always_trust: bool = False


class InboxFilePart(BaseModel):
    part_id: str
    include: bool = True
    document_type: DocumentType = DocumentType.letter
    # Unlocks a `password_needed` part at filing (M2 Contract note 3); never stored.
    password: str | None = Field(default=None, max_length=256)


class InboxFileAppointment(BaseModel):
    proposal_id: str
    action: Literal["add", "update", "cancel", "cancel_series", "skip"]
    event_id: uuid.UUID | None = None
    date: datetime.date | None = None
    time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    title: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)


def _create_xor_update(target: object, create: object, update: object, what: str) -> None:
    adding = target is None and create is not None and update is None
    changing = target is not None and create is None and update is not None
    if not (adding or changing):
        raise ValueError(f"Give either a new {what}, or the {what} to change with its changes.")


class InboxFileNewAppointment(BaseModel):
    """An appointment typed in by hand at filing — no proposal behind it."""

    date: datetime.date
    time: str | None = Field(default=None, pattern=_HHMM)
    title: str = Field(min_length=1, max_length=200)
    location: str | None = Field(default=None, max_length=200)


class InboxFileClaim(BaseModel):
    """Add a claim (`create`) or update an existing one (`claim_id` + `update`).
    `file` is "email", a kept attachment's part_id, or null (no file / keep the current link)."""

    claim_id: uuid.UUID | None = None
    file: str | None = Field(default=None, max_length=512)  # a part_id can nest 32 levels deep
    create: InsuranceClaimCreate | None = None
    update: InsuranceClaimUpdate | None = None

    @model_validator(mode="after")
    def _one_action(self) -> InboxFileClaim:
        _create_xor_update(self.claim_id, self.create, self.update, "claim")
        return self


class InboxFileExpense(BaseModel):
    """Add an expense (`create`) or update an existing one (`expense_id` + `update`)."""

    expense_id: uuid.UUID | None = None
    file: str | None = Field(default=None, max_length=512)
    create: MedicalExpenseCreate | None = None
    update: MedicalExpenseUpdate | None = None

    @model_validator(mode="after")
    def _one_action(self) -> InboxFileExpense:
        _create_xor_update(self.expense_id, self.create, self.update, "expense")
        return self


class InboxFileMedication(BaseModel):
    """Add a medication (`create`) or change one (`supplement_id` + `update`)."""

    supplement_id: uuid.UUID | None = None
    create: SupplementCreate | None = None
    update: SupplementUpdate | None = None

    @model_validator(mode="after")
    def _one_action(self) -> InboxFileMedication:
        _create_xor_update(self.supplement_id, self.create, self.update, "medication")
        # Supply tracking starts with the person's own count, never from an email.
        for action in (self.create, self.update):
            if action is not None and "supply" in action.model_fields_set:
                raise ValueError("supply can't be set from an email")
        return self


class InboxFileRequest(BaseModel):
    member_id: uuid.UUID
    keep_email: bool = True
    private: bool | None = None  # omitted: the family's "Private by default" setting
    parts: list[InboxFilePart] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)
    appointments: list[InboxFileAppointment] = Field(default_factory=list, max_length=MAX_PROPOSALS)
    new_appointments: list[InboxFileNewAppointment] = Field(
        default_factory=list, max_length=MAX_FILED_RECORDS
    )
    claims: list[InboxFileClaim] = Field(default_factory=list, max_length=MAX_FILED_RECORDS)
    expenses: list[InboxFileExpense] = Field(default_factory=list, max_length=MAX_FILED_RECORDS)
    medications: list[InboxFileMedication] = Field(
        default_factory=list, max_length=MAX_FILED_RECORDS
    )

    def has_records(self) -> bool:
        return bool(self.new_appointments or self.claims or self.expenses or self.medications)


class InboxDuplicateReviewDetail(RegimenDuplicateReviewDetail):
    medication: int  # the position in the request's `medications` that needs the review


class InboxFileConflictResponse(BaseModel):
    detail: InboxDuplicateReviewDetail | str


class InboxFileResult(BaseModel):
    collection_id: uuid.UUID | None  # always None: a filing is no longer grouped
    document_ids: list[uuid.UUID]
    event_ids: list[uuid.UUID]  # proposals first, then new_appointments, in request order
    claim_ids: list[uuid.UUID] = []  # created or updated, in request order
    expense_ids: list[uuid.UUID] = []
    supplement_ids: list[uuid.UUID] = []


class InboundSummary(BaseModel):
    """Internal — the encrypted JSON stored on InboundMessage.summary_ciphertext."""

    from_address: str | None = None
    original_from: str | None = None
    subject: str | None = None
    sent_at: datetime.datetime | None = None
    body_text: str = ""
    parts: list[InboxPartOut] = Field(default_factory=list, max_length=_MAX_SUMMARY_PARTS)
    suggestion_member_id: uuid.UUID | None = None
    suggestion_reason: str | None = None
    proposals: list[InboxProposalOut] = []
    # proposal_id → SHA-256 of the .ics UID, written by processing and read by filing
    # to stamp CalendarEvent.external_uid_hash. Never returned by the API.
    proposal_uid_hashes: dict[str, str] = {}
    proposal_visits_on: dict[str, datetime.date] = {}


# --- the operator's view: counts, times and fixed codes only, never an address or content ---

# The first five drop a whole email for one address; the rest drop one attachment.
InboundDropReason = Literal[
    "too_large",
    "unknown_address",
    "not_accepted",
    "rate_limited",
    "inbox_full",
    "unscanned",
    "infected",
    "blocked_type",
    "blocked_container",
    "too_many_parts",
    "logo",
    "tracking_pixel",
    "signature",
    "vcard",
]


class InboundStatusCount(BaseModel):
    """Emails received in the window, by the status they have now."""

    status: InboundStatus
    last_24h: int
    last_7d: int


class InboundDropCount(BaseModel):
    reason: InboundDropReason
    last_24h: int
    last_7d: int


class InboundReceiptOut(BaseModel):
    via: InboundVia
    configured: bool
    last_received_at: datetime.datetime | None


class InboundScannerOut(BaseModel):
    # off: no scanner is set. unverified: it answers, but without the size limits Email in
    # needs, so every attachment is dropped. unavailable: it did not answer. checking: the
    # first check is still running.
    state: Literal["off", "checking", "verified", "unverified", "unavailable"]
    checked_at: datetime.datetime | None


class InboundHealthOut(BaseModel):
    configured: bool
    switched_on: bool  # the email_in flag lets at least somebody use it
    statuses: list[InboundStatusCount]
    receipts: list[InboundReceiptOut]
    drops: list[InboundDropCount] | None  # null: the counts could not be read
    scanner: InboundScannerOut
