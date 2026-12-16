"""Episode / flare diary — bounded symptom events (a migraine attack, an asthma
exacerbation, an IBD flare, a seizure, a hypo).

Measurements are points and records are diagnoses; an episode is "started 14:00,
lasted 3h, severity 7, resolved". **Tier-0 is timing only** (`started_at` /
`ended_at`; NULL end = ongoing) — deliberately narrower than the usual
kind-discriminator posture: an episode *kind* ("seizure", "ibd_flare",
"chemo_side_effect") is a plaintext diagnosis per row, and Tier-0 timing per kind
would hand the host disease-activity analytics in the clear. So the kind rides the
encrypted payload (the CycleLog stance), and per-kind lists/frequency charts are
client-side over decrypted rows — Tier-1 math stays client-side by design.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Episode(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "episodes"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_episodes_history", "family_id", "started_at", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: timing only (orderable without a key; NULL end = ongoing) ---
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: everything else (JSON {kind, severity, notes, fields}) ------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("episode", self.id, column)
