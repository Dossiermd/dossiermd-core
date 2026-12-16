"""Timeline annotations on a metric's chart — a dated note marker (e.g. "started
insulin", "changed diet", "felt unwell"). Tier-0: which series (metric_type +
custom_metric, blinded on a tno_v3 vault) and *when*. **Tier-1**: the note text (and the
custom series name on a tno_v3 vault), encrypted under the family DEK.
Rendered as a vertical marker on the measurement chart; tapping reads the note.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, Enum, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import MetricType
from app.security.field_aad import field_aad


class MeasurementAnnotation(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "measurement_annotations"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: which chart + when ---
    metric_type: Mapped[MetricType] = mapped_column(
        Enum(MetricType, native_enum=False, length=40), index=True
    )
    # On a tno_v3 vault: the keyed blind index, with the name in custom_metric_ciphertext
    # (app/security/tno_metadata.py), as for MetricRange.
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None)
    custom_metric_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)

    # --- Tier 1: the note ---
    note_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("measurement_annotation", self.id, column)
