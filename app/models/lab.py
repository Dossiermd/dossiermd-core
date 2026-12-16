"""Lab / test results — clinician- or lab-reported analytes with reference ranges.

This is the *test results* side of health tracking, distinct from
``Measurement`` (self-tracked vitals time-series like BP, home glucose, weight):

* A **LabPanel** is one test event/order on a date for a person — a one-off
  HbA1c, a lipid panel, a full blood count, a thyroid panel, etc. It may link to
  the source report (a :class:`Document`).
* A **LabResult** is one analyte within a panel (e.g. HbA1c, LDL, TSH). It carries
  the value, unit, **reference range**, and an **abnormal flag** — the things a
  clinician reads off a report. Each analyte also trends over time across panels.

Tiering mirrors the rest of the system. Tier-0 (plaintext, indexable so a series
can be ordered/filtered without a key): ``panel_type``, ``analyte``,
``collected_on``, ``source``. **Everything clinically revealing is Tier-1**: the
panel/lab names and notes, and each result's value, unit, reference range, flag,
and notes — encrypted under the family DEK (a single JSON blob per result).
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import Boolean, Date, Enum, ForeignKey, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import ObservationSource
from app.security.field_aad import field_aad


class ResultFlag(str, enum.Enum):
    normal = "normal"
    low = "low"
    high = "high"
    critical_low = "critical_low"
    critical_high = "critical_high"
    abnormal = "abnormal"  # qualitative result outside expected (e.g. "Positive")
    indeterminate = "indeterminate"  # no reference range to judge against


class LabPanel(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "lab_panels"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_lab_panels_history", "family_id", "collected_on", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # The source report, if this panel was logged from an uploaded document.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), default=None
    )

    # --- Tier 0: orderable/filterable metadata -----------------------------
    panel_type: Mapped[str] = mapped_column(String(60), index=True)  # catalog key or "custom"
    collected_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    fasting: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[ObservationSource] = mapped_column(
        Enum(ObservationSource, native_enum=False, length=20),
        default=ObservationSource.lab_import,
    )
    # "Keep private" (Tier-0), mirroring Supplement.exclude_from_processing. When true this
    # panel is EXCLUDED from every automated / egress path — physician reports & report share
    # links, the portable archive, the caregiver overview, the public /api/v1 feed, and the
    # assistant's structured context — while staying fully visible to the family in the app.
    # Labs were the last clinical domain with no such lever, which meant an HIV/STI serology, a
    # toxicology screen, a hCG or a psychiatric drug level rode every share link unconditionally
    # — exactly the reproductive-privacy threat model that added the flag to Supplement.
    # The flag reveals nothing on its own, so it stays plaintext; the revealing panel name and
    # every analyte value stay encrypted.
    exclude_from_processing: Mapped[bool] = mapped_column(default=False, server_default="false")

    # --- Tier 1: encrypted descriptive fields ------------------------------
    panel_name_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    lab_name_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    notes_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("labpanel", self.id, column)


class LabResult(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "lab_results"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_lab_results_history", "family_id", "collected_on", "id"),)

    panel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lab_panels.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: the analyte key + date drive trending without a key --------
    analyte: Mapped[str] = mapped_column(String(60), index=True)  # e.g. "hba1c", "ldl"
    collected_on: Mapped[datetime.date] = mapped_column(Date, index=True)  # denormalised from panel

    # --- Tier 1: value, unit, reference range, flag, notes (JSON blob) ------
    data_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("labresult", self.id, column)
