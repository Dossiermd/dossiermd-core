"""Lifestyle / social history + body-weight goals.

``SocialHistory`` is one row per person (lazily created): smoking status, alcohol
intake, and optional substance-use notes — the "social history" block every clinician
asks about. Tiering mirrors ``Assessment``/``DoseLog``: Tier-0 is just identity; the
whole substance payload is Tier-1 JSON in ``payload_ciphertext``, AAD-bound to the row.
The drug-use fields are the most sensitive data in the product — they are NEVER
included in any report/share egress (see ``report_share.assemble_report``).

``WeightGoal`` is one row per person: a target weight with optional start point and
target date. Tier-0 like ``MetricRange`` (a goal/threshold isn't a reading — the same
"thresholds aren't PHI" call as an earlier change); the chart's target line stays the
existing ``MetricRange.target``, which the clients keep in sync on goal save.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, Date, Float, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad

# The Tier-1 payload keys a social-history row carries (the JSON documented on the model
# below). Kept in one place — like ``nutrition.NUTRIENTS`` — so every reader (the API's
# full-replace save, the portable archive) enumerates the same fields.
SOCIAL_HISTORY_FIELDS = (
    "smoking_status",
    "smoking_quit_date",
    "cigarettes_per_day",
    "smoking_years",
    "alcohol_units_per_week",
    "alcohol_notes",
    "drug_use_notes",
)


class SocialHistory(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "social_histories"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), unique=True, index=True
    )
    # Tier-1 JSON: {smoking_status, smoking_quit_date, cigarettes_per_day, smoking_years,
    # alcohol_units_per_week, alcohol_notes, drug_use_notes}.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("social_history", self.id, column)


class WeightGoal(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "weight_goals"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), unique=True, index=True
    )
    target_value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(8), default="kg")  # kg | lb
    # Where the journey started (the clients stamp the latest reading at goal creation),
    # so progress is measurable even as new readings arrive.
    start_value: Mapped[float | None] = mapped_column(Float, default=None)
    start_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    target_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
