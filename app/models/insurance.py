"""Insurance policies — the "shoebox drawer" of care admin.

Tier-0: the renewal date (drives the yearly renewal reminder without a key) and
member scoping. **Tier-1**: everything identifying — `{insurer, policy_number,
member_number, coverage_notes}` in one encrypted payload. Deliberately NOT fed
to the assistant/RAG (no agent ever needs a member number); this
domain is excluded by omission from `rag/structured.py` and must stay that way.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, Date, ForeignKey, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class InsurancePolicy(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "insurance_policies"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_insurance_policies_history", "family_id", "created_at", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # NULL = a family-wide policy; set = one person's cover.
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), index=True, default=None
    )

    # --- Tier 0: when it renews (drives the reminder) ------------------------
    renewal_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)

    # --- Tier 1: the policy itself (insurer/numbers + the financial figures that
    # power the deductible/out-of-pocket tracker: deductible, oop_max, premium,
    # coverage_type, currency) --------------------------------------------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("insurance_policy", self.id, column)


class InsuranceClaim(UUIDPrimaryKey, Timestamps, Base):
    """A claim made against a policy. Tiering mirrors ``DoseLog``: dates/status/links are
    Tier-0 (so a claims list can be filtered/summarised without a key), while the amounts,
    provider, claim number and notes are Tier-1. Like the rest of insurance, this domain is
    NEVER fed to the assistant/RAG."""

    __tablename__ = "insurance_claims"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_insurance_claims_history", "family_id", "service_date", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), index=True, default=None
    )
    policy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("insurance_policies.id", ondelete="SET NULL"), index=True, default=None
    )
    # An optional attached document (the EOB / claim form).
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), default=None
    )

    # --- Tier 0: when + where it is in its lifecycle -------------------------
    service_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # submitted / in_review / approved / partially_approved / denied / appealed / paid / …
    # stored as varchar (native_enum=False) so new statuses never need a migration.
    status: Mapped[str] = mapped_column(String(30), default="submitted", index=True)

    # --- Tier 1: {provider, description, claim_number, billed_amount, allowed_amount,
    #             insurer_paid, patient_owes, currency, notes} -----------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("insurance_claim", self.id, column)


class MedicalExpense(UUIDPrimaryKey, Timestamps, Base):
    """An out-of-pocket medical cost (copay, prescription, non-covered charge). Tier-0 =
    date/category/reimbursable + the links (member/policy/claim/document); Tier-1 = the amount,
    who it was paid to, any reimbursed amount, and notes. Feeds the YTD/deductible tracker
    client-side (the server can't sum encrypted amounts). Never fed to the assistant/RAG."""

    __tablename__ = "medical_expenses"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_medical_expenses_history", "family_id", "expense_date", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), index=True, default=None
    )
    policy_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("insurance_policies.id", ondelete="SET NULL"), index=True, default=None
    )
    # The claim this expense belongs to (e.g. the patient-responsibility portion), if any.
    claim_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("insurance_claims.id", ondelete="SET NULL"), index=True, default=None
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), default=None
    )

    # --- Tier 0: when + what kind + is it claimable back --------------------
    expense_date: Mapped[datetime.date] = mapped_column(Date, index=True)
    # copay / coinsurance / deductible / prescription / dental / vision / equipment / premium / …
    category: Mapped[str] = mapped_column(String(30), default="other", index=True)
    # True = eligible for reimbursement (drives the "owed back to me" total).
    reimbursable: Mapped[bool] = mapped_column(Boolean, default=False)

    # --- Tier 1: {amount, currency, paid_to, description, notes, reimbursed_amount} ---
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("medical_expense", self.id, column)
