"""Per-person reference ranges for measurement metrics.

A ``MetricRange`` is one person's override of the *typical* reference band used to
shade a metric's chart and flag readings — e.g. a tighter glucose target for a
diabetic, or a clinician-set heart-rate band. **Tier-0**: thresholds are not PHI
(they're guidance numbers), so they live in plaintext and need no crypto boundary.

When a person has no override for a metric, clients fall back to the built-in adult
defaults (``metricNormalRange`` — the web ``lib/schedule.ts`` / Android
``PersonScreen.kt`` twins). So the row exists only to *override* the default; deleting
it reverts to the default. ``metric_type`` is stored as a string (mirrors
``Measurement``) so new metrics never need a migration; ``custom_metric`` lets a
custom ("other") series carry its own range, keyed exactly like the measurement
series identity (blinded on a ``tno_v3`` vault, with the name encrypted beside it).
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    Enum,
    Float,
    ForeignKey,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import MetricType
from app.security.field_aad import field_aad


class MetricRange(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "metric_ranges"
    __table_args__ = (
        # One override per person + metric series (custom metrics keyed by name).
        UniqueConstraint(
            "member_id", "metric_type", "custom_metric", name="uq_metric_range_member_metric"
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    metric_type: Mapped[MetricType] = mapped_column(
        Enum(MetricType, native_enum=False, length=40), index=True
    )
    # For metric_type == other: the custom series' canonical name (matches Measurement). On a
    # tno_v3 vault this holds the keyed blind index (as Measurement.custom_metric does) and the
    # name rides custom_metric_ciphertext (app/security/tno_metadata.py).
    custom_metric: Mapped[str | None] = mapped_column(String(60), default=None)
    custom_metric_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The unit the low/high/target are expressed in (so e.g. glucose mmol/L vs mg/dL
    # is unambiguous). Display-only context; uniqueness ignores it.
    unit: Mapped[str | None] = mapped_column(String(20), default=None)

    low: Mapped[float | None] = mapped_column(Float, default=None)
    high: Mapped[float | None] = mapped_column(Float, default=None)
    # An optional dashed "target" line (e.g. a personal glucose target).
    target: Mapped[float | None] = mapped_column(Float, default=None)
    # The band for the SECOND value of a paired metric (blood-pressure diastolic).
    #
    # Without these a paired chart had exactly one band, so blood pressure shaded the
    # systolic range (90-120) across a plot containing BOTH series — and every normal
    # diastolic (~80) rendered below the "typical range".
    # Null for every non-paired metric, and null here falls back to the client's built-in
    # value2 default exactly as `low`/`high` do.
    value2_low: Mapped[float | None] = mapped_column(Float, default=None)
    value2_high: Mapped[float | None] = mapped_column(Float, default=None)
    # Favourited series are pinned to always appear in the person's measurement sparklines
    # (independent of the range band — a row may exist purely to carry the star). Tier-0.
    favorite: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("metric_range", self.id, column)
