"""Structured genetics — variant-level results (gene, variant, classification).

The single most identifying data class in the app: a pathogenic variant names a
person and their blood relatives for life. So **everything clinical is Tier-1**
— gene, variant, zygosity, ACMG classification, associated condition, lab and
notes all ride one encrypted payload; only the person, the test date, and the
Tier-2 flag are plaintext. `exclude_from_processing` defaults **True** here
(unlike records/documents where it defaults False): variant data is Tier-2 by
default, so no agent/RAG/report path may read it unless the user explicitly
opts a row in. Genetics is deliberately NOT wired into any egress path
(report_share, hereditary, rag, sharing, global search); it rides only the
owner's portable archive.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, Date, ForeignKey, Index, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class GeneticVariant(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "genetic_variants"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_genetic_variants_history", "family_id", "created_at", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: minimal footprint ------------------------------------------
    tested_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # Tier-2 by default — the most identifying data class. When True, no agent /
    # report / share path may read this row (all such paths must filter it).
    exclude_from_processing: Mapped[bool] = mapped_column(Boolean, default=True)

    # --- Tier 1: the variant (JSON {gene, variant, zygosity, classification,
    #     condition, lab, notes}) ------------------------------------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("genetic_variant", self.id, column)
