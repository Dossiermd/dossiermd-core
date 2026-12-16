"""Pregnancy tracking — a per-person pregnancy + lightweight kick/contraction logs.

Like cycle tracking: the *scheduling* fields are Tier-0 (the estimated due date / last-period
date are plaintext so gestational age, trimester and the week-by-week countdown can be computed
**client-side** without a key), and the **free-text note is Tier-1** (encrypted under the family
DEK). The week-by-week development content (size comparisons, blurbs) is static client-side
reference data, not stored here.

A ``PregnancyLog`` is one logged event during a pregnancy — a kick-count session or a timed
contraction. The *timing* is Tier-0 (``started_at``/``ended_at`` so frequency/duration analytics
work without a key); the count + note ride a Tier-1 payload.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Pregnancy(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "pregnancies"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_pregnancies_history", "family_id", "started_on", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: scheduling (plaintext so gestational age computes client-side) ---
    # Estimated due date (EDD). If null, derived client-side from last_period_date (LMP + 280d).
    due_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    last_period_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    started_on: Mapped[datetime.date] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # When tracking ended (birth or otherwise). The *outcome* is intentionally NOT stored as a
    # plaintext column — it's among the most sensitive data there is; if recorded at all it lives
    # in the encrypted note.
    ended_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # "Keep private" (Tier-0), same contract as CycleLog/Supplement. Pregnancy has no report
    # section today, so nothing currently reads it — it exists so the one-tap "make everything
    # under the Reproductive hub private" control has a flag to set on every model in the hub,
    # and so any future egress has something to filter on.
    exclude_from_processing: Mapped[bool] = mapped_column(default=False, server_default="false")

    # --- Tier 1: encrypted note ---------------------------------------------
    notes_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("pregnancy", self.id, column)


class PregnancyLog(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "pregnancy_logs"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (
        Index("ix_pregnancy_logs_history", "family_id", "started_at", "id"),
        Index("ix_pregnancy_logs_parent_history", "family_id", "pregnancy_id", "started_at", "id"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    pregnancy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pregnancies.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: timing -----------------------------------------------------
    # "kick_session" (count fetal movements over a span) | "contraction" (one timed contraction).
    # native_enum=False (varchar) so new kinds never need a migration.
    kind: Mapped[str] = mapped_column(String(20), index=True)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: encrypted payload (JSON {count, intensity, notes}) ----------
    payload_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("pregnancy_log", self.id, column)
