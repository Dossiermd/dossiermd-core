"""Ad-hoc dose log — insulin units, a painkiller, a rescue-inhaler puff, etc.

Distinct from the regular supplement regimen (`Supplement`/`SupplementIntake`): these are
one-off doses taken at a point in time. Tier-0: *when*, the coarse `kind`, and the
`source` (so a future companion / CGM app / connected insulin pen can stamp imported
doses — insulin pens can report to CGM apps). **Tier-1**: the substance name + amount +
unit + notes (as revealing as a medication), encrypted under the family DEK and decrypted
through the audited boundary for display + the insulin chart.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, Enum, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import ObservationSource
from app.security.field_aad import field_aad


class DoseLog(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "dose_logs"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: when / kind / provenance (orderable, chartable without a key) ---
    taken_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    # insulin | medication | other — drives the insulin chart + filtering. Stored as a
    # string so new kinds never need a migration.
    kind: Mapped[str] = mapped_column(String(20), default="other", index=True)
    source: Mapped[ObservationSource] = mapped_column(
        Enum(ObservationSource, native_enum=False, length=20), default=ObservationSource.manual
    )

    # --- Tier 1: the dose itself (JSON {name, amount, unit, notes}) ---
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("dose_log", self.id, column)
