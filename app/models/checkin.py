"""Daily check-in — one ruthlessly-capped row per person per day for the trigger engine.

A 10-second daily log: a 1–5 stress scale plus a handful of user-chosen boolean toggles
(alcohol, skipped meals, suspect food, …). Structurally identical to ``CycleLog``: the *when*
is Tier-0 (``logged_on``, so the series orders without a key), and the values are Tier-1 —
encrypted together as JSON under the family DEK. At most one row per (member, day); re-logging
a day upserts. The trigger/pattern-finder engine (``app/services/triggers.py``) reads these
as candidate daily exposures.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, ForeignKey, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class DailyCheckin(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "daily_checkins"
    # One check-in per person per day — re-logging the same day upserts.
    __table_args__ = (UniqueConstraint("member_id", "logged_on", name="uq_checkin_member_day"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: series metadata (plaintext, indexable) ---------------------
    logged_on: Mapped[datetime.date] = mapped_column(Date, index=True)

    # --- Tier 1: encrypted details ------------------------------------------
    # JSON: {stress: 1-5|null, toggles: {alcohol: true, skipped_meals: true, ...}, notes}.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("daily_checkin", self.id, column)
