"""Active-stand test — a guided orthostatic test for POTS / dysautonomia monitoring.

The person lies down, captures a resting (supine) heart rate, stands, and records heart rate
at intervals over ~10 minutes. The **orthostatic delta** (standing HR − supine HR) trended
over many tests is the referral evidence ("12 stand tests, average +38 bpm").

Tiering mirrors ``DoseLog``/``Episode``: Tier-0 is *when* (``taken_at``); the heart-rate
readings + symptoms are medical, so they ride the Tier-1 ``payload_ciphertext``. The delta is
derived from the readings (client + server), never stored. It is a way to *organise your own
measurements for a clinician* — never a diagnosis.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class StandTest(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "stand_tests"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: when (orderable/trendable without a key) -------------------
    taken_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)

    # --- Tier 1: the readings + context -------------------------------------
    # JSON: {supine_hr, readings: [{minute, hr}], symptoms: [str], salt, fluids, notes}.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("stand_test", self.id, column)
