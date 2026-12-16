"""Instance-local repair checkpoints: ids, phases and counts only, never medical data."""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ClinicalDataRepairState(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "clinical_data_repair_state"
    __table_args__ = (
        UniqueConstraint("family_id", "repair_key", name="uq_clinical_data_repair_family_key"),
        CheckConstraint(
            "repair_key IN ('measurement_canonical_v1','sleep_semantics_v1',"
            "'condition_catalog_tree_nut_v1')",
            name="ck_clinical_data_repair_key",
        ),
        CheckConstraint(
            "phase IN ('pending','rows','chunks','rollups','complete','paused')",
            name="ck_clinical_data_repair_phase",
        ),
        CheckConstraint(
            "processed_count >= 0 AND ready_count >= 0 AND unconvertible_count >= 0 "
            "AND custom_count >= 0",
            name="ck_clinical_data_repair_counts",
        ),
        CheckConstraint(
            "changed_count >= 0 AND ambiguous_count >= 0 AND private_skipped_count >= 0",
            name="ck_clinical_data_repair_catalog_counts",
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    repair_key: Mapped[str] = mapped_column(String(40))
    phase: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    cursor: Mapped[uuid.UUID | None] = mapped_column(default=None)
    registry_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    processed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ready_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unconvertible_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    custom_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    changed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ambiguous_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    private_skipped_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
