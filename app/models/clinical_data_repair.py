"""Instance-local repair checkpoints: ids and phases only, never medical data."""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ClinicalDataRepairState(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "clinical_data_repair_state"
    __table_args__ = (
        UniqueConstraint("family_id", "repair_key", name="uq_clinical_data_repair_family_key"),
        CheckConstraint(
            "repair_key IN ('measurement_rollup_v1')",
            name="ck_clinical_data_repair_key",
        ),
        CheckConstraint(
            "phase IN ('pending','rows','chunks','rollups','complete','paused')",
            name="ck_clinical_data_repair_phase",
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    repair_key: Mapped[str] = mapped_column(String(40))
    phase: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
