"""Newborn care log — nursing, bottles, pumping, nappies.

The highest-frequency logging a family does, and the natural continuation after
pregnancy. Follows the PregnancyLog template exactly: Tier-0 =
an open-string kind + interval timing (orderable without a key); **Tier-1** =
the details `{side, volume_ml, diaper, notes}` in one encrypted payload.
Kinds today: "nursing" (side + duration), "bottle" (volume), "pump" (side +
volume), "diaper" (wet/dirty/both). Varchar kind — new kinds never need a
migration.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class NewbornLog(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "newborn_logs"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_newborn_logs_history", "family_id", "started_at", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # The BABY the entry is about (feeds/nappies belong to the child's record).
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: timing + coarse kind ----------------------------------------
    kind: Mapped[str] = mapped_column(String(20), index=True)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: the details (JSON {side, volume_ml, diaper, notes}) ---------
    payload_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("newborn_log", self.id, column)
