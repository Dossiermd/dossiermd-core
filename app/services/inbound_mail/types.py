# app/services/inbound_mail/types.py
"""Email in — plain data carried between the pipeline stages.

Stdlib-only at import time (the sandbox child imports ``SplitPart``/``SplitResult``):
``SenderTrust`` is referenced for typing only.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.models.inbound_mail import SenderTrust


@dataclass(frozen=True)
class TrustResult:
    trust: SenderTrust
    from_address: str | None
    dkim_domain: str | None


@dataclass
class SplitPart:
    part_id: str  # MIME tree path, "1", "2.1" (1-based), stable across re-splits
    filename: str  # decoded, sanitised, never empty
    content_type: str  # lower-case
    size: int
    kind: Literal["attachment", "ics", "dropped"]
    drop_reason: str | None  # logo|tracking_pixel|signature|vcard|too_many_parts|infected
    data: bytes | None  # None when split with include_data=False (and always for dropped)


@dataclass
class SplitResult:
    from_address: str | None
    subject: str
    sent_at: datetime.datetime | None
    message_id: str | None
    original_from: str | None
    original_sent_at: datetime.datetime | None
    body_text: str  # ≤ BODY_TEXT_MAX chars
    parts: list[SplitPart]
    subject_undecodable: bool = False  # Fail closed as private; preserved in the split frame.


@dataclass(frozen=True)
class MemberRef:
    id: uuid.UUID
    display_name: str
    birth_date: datetime.date | None
    user_id: uuid.UUID | None


@dataclass(frozen=True)
class Suggestion:
    member_id: uuid.UUID | None
    reason: str | None


@dataclass
class Proposal:
    proposal_id: str  # "ics:<part_id>:<n>" or "txt:<n>"
    kind: Literal["new", "reschedule", "cancel", "cancel_series"]
    date: datetime.date
    time: str | None  # "HH:MM"
    end_time: str | None
    tz: str | None  # IANA
    title: str | None
    clinician: str | None
    location: str | None
    confidence: float
    source: Literal["ics", "text"]
    uid_hash: str | None = None
    visit_on: datetime.date | None = None  # RECURRENCE-ID: the visit of the series it is about
    match_event_id: uuid.UUID | None = None
