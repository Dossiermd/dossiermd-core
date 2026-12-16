"""Medical records.

Demonstrates the tiered storage model:

* Tier-0 operational columns (``record_type``, ``occurred_on``, ``member_id``)
  are plaintext so records can be listed, filtered, and sorted without
  unwrapping the family key.
* Tier-1/2 content (``title``, ``body``) is stored as AES-256-GCM ciphertext in
  ``LargeBinary`` columns, encrypted with the family DEK.
* ``exclude_from_processing`` forces a record to Tier-2 semantics: background
  agents (RAG, cron) must skip it.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    text,
)
from sqlalchemy.engine.default import DefaultExecutionContext
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class RecordType(str, enum.Enum):
    condition = "condition"
    medication = "medication"  # also covers prescriptions
    allergy = "allergy"
    intolerance = "intolerance"
    procedure = "procedure"
    visit = "visit"
    # A discrete point-in-time event — a fall, head bump, injury ("2 falls in 6
    # months" is the clinical trigger). Recurring symptom episodes (migraine,
    # flare) belong to the planned Episode model, not here.
    incident = "incident"
    lab_result = "lab_result"
    immunization = "immunization"
    family_history = "family_history"
    note = "note"


class InheritancePattern(str, enum.Enum):
    """How a hereditary condition is passed on — informs which relatives are at
    risk and how strongly. Stored as Tier-0 metadata (low sensitivity); the
    condition name itself stays encrypted in the record body."""

    autosomal_dominant = "autosomal_dominant"
    autosomal_recessive = "autosomal_recessive"
    x_linked = "x_linked"
    mitochondrial = "mitochondrial"
    multifactorial = "multifactorial"
    unknown = "unknown"


# A record's date is exactly one of day / year / unknown. Frozen identically in
# the baseline migration (migrations never import app code); explicit IS NOT
# NULL tests avoid SQL CHECK's null-success.
DATE_PRECISIONS = ("day", "year", "unknown")
DATE_SHAPE_CHECKS = {
    "ck_records_day_shape": (
        "date_precision IN ('day', 'year', 'unknown') AND "
        "(date_precision <> 'day' OR "
        "(occurred_on IS NOT NULL AND occurred_year IS NULL))"
    ),
    "ck_records_year_shape": (
        "date_precision <> 'year' OR "
        "(occurred_on IS NULL AND occurred_year IS NOT NULL "
        "AND occurred_year BETWEEN 1 AND 9999)"
    ),
    "ck_records_unknown_shape": (
        "date_precision <> 'unknown' OR "
        "(occurred_on IS NULL AND occurred_year IS NULL "
        "AND occurred_on_approximate = false)"
    ),
}


def _derived_precision(context: DefaultExecutionContext) -> str:
    """An insert that names no precision (a legacy backup row) takes it from the actual
    date: never a year, which only an explicit writer may claim."""
    params = context.get_current_parameters()  # type: ignore[no-untyped-call]
    return "day" if params.get("occurred_on") is not None else "unknown"


class MedicalRecord(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "medical_records"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: operational metadata (plaintext, indexable) ----------------
    record_type: Mapped[RecordType] = mapped_column(Enum(RecordType))
    # occurred_on doubles as the start date for things with a duration
    # (a medication/prescription course); ended_on is its end (NULL == ongoing).
    occurred_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    ended_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # When the exact date isn't known, the user supplies a best-guess date and
    # flags it approximate (e.g. "diagnosed around 2015"). Tier-0; UI shows "~".
    occurred_on_approximate: Mapped[bool] = mapped_column(Boolean, default=False)
    # ``day`` (occurred_on set), ``year`` (only occurred_year, 1–9999) or ``unknown``
    # (neither, never approximate). The one writer is ``app.services.records``.
    date_precision: Mapped[str] = mapped_column(
        String(7), default=_derived_precision, server_default=text("'unknown'")
    )
    occurred_year: Mapped[int | None] = mapped_column(Integer, default=None)

    # --- Tier 1/2: encrypted content (AES-256-GCM ciphertext) ---------------
    title_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    body_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    # --- Coded concept (medical taxonomy) -----------------------------------
    # Optional structured coding so conditions/allergies conform to a standard
    # vocabulary for future processing, while free-text entry still works. The
    # *system* (icd10/snomed/custom) is Tier-0 (reveals nothing alone); the code
    # + display are as revealing as the title, so they ride in an encrypted JSON
    # blob `{code, display}` alongside it.
    code_system: Mapped[str | None] = mapped_column(String(20), default=None, index=True)
    concept_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    # Structured, type-specific fields as an encrypted JSON blob (Tier-1): e.g.
    # medication {dose, dose_unit, frequency, route, prescriber}; allergy /
    # intolerance {reaction, severity}. Flexible so new record types add keys
    # without a migration. NULL when there are no extra details.
    details_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    # When True, treat as Tier 2: never index, never feed to agents.
    exclude_from_processing: Mapped[bool] = mapped_column(Boolean, default=False)

    # --- Hereditary metadata (Tier 0) ---------------------------------------
    # Marks a condition relevant to blood relatives. The propagation engine
    # (planned) uses this plus the biological relationship graph to decide what
    # to surface/share. The condition name remains encrypted; only the fact that
    # *a* hereditary condition exists and its inheritance pattern are plaintext.
    is_hereditary: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    inheritance_pattern: Mapped[InheritancePattern | None] = mapped_column(
        Enum(InheritancePattern), default=None
    )

    # Bumped whenever encrypted content changes, so the RAG indexer knows what
    # is stale without decrypting anything.
    content_version: Mapped[int] = mapped_column(default=1)

    __table_args__ = (
        # The core record read filters member_id + record_type and sorts by occurred_on;
        # the composite serves the whole predicate + ordering in one index scan (the bare
        # member_id index above can't order the result).
        Index(
            "ix_medical_records_member_type_occurred",
            "member_id",
            "record_type",
            "occurred_on",
        ),
        *(CheckConstraint(sql, name=name) for name, sql in DATE_SHAPE_CHECKS.items()),
    )

    def aad_context(self, column: str) -> bytes:
        """Bind ciphertext to this specific record (defends against blob swap)."""
        return field_aad("record", self.id, column)
