"""Menstrual cycle tracking — one entry per logged day per person.

Like sleep/measurements: the *when* is Tier-0 (``logged_on`` is plaintext so a series can
be ordered and cycles computed client-side without a key), and the **details are Tier-1** —
flow intensity, symptoms, mood, and the free-text note are encrypted together as JSON under
the family DEK. There is at most one entry per (member, day); re-logging a day updates it.

Cycle/period length, predictions and the fertile window are derived **client-side** from the
decrypted entries (mirrors the "Tier-1-derived math stays client-side" rule used by sleep /
nutrition / workouts), so the server never needs to read flow to predict the next period.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, ForeignKey, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class CycleLog(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "cycle_logs"
    # One entry per person per day — re-logging the same day upserts.
    __table_args__ = (UniqueConstraint("member_id", "logged_on", name="uq_cycle_member_day"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: series metadata (plaintext, indexable) ---------------------
    logged_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    # "Keep private" (Tier-0), mirroring Supplement.exclude_from_processing. When true this day
    # is EXCLUDED from every automated / egress path — the physician report, the caregiver
    # digest, and the assistant's structured context. It matters more here than almost anywhere
    # else: the payload can carry intercourse, LH results and cervical mucus. The flag reveals
    # nothing on its own (every day has one), so it stays plaintext; the revealing details stay
    # encrypted. Defaults from Family.default_private on the clients.
    exclude_from_processing: Mapped[bool] = mapped_column(default=False, server_default="false")

    # --- Tier 1: encrypted details ------------------------------------------
    # JSON: {flow, symptoms, mood, notes}. flow ∈ spotting/light/medium/heavy (absent = no
    # bleeding that day); symptoms = list of labels; mood = optional label.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("cycle", self.id, column)
