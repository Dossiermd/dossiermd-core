"""Completed clinical assessments — a person's scored answers to a standardized
questionnaire (PHQ-9, GAD-7, Katz ADL, STEADI, …).

The questionnaire *definitions* (questions, options, scoring bands) are public
clinical instruments and live in ``app/services/questionnaire_catalog.py`` (Tier-0
reference data, served to clients for rendering). A *completed* assessment is the
sensitive part: Tier-0 keeps only *which* instrument + *when* (so a series can be
trended/filtered without a key); the **answers + score + interpretation** ride a
Tier-1 ``payload_ciphertext`` — AAD-bound to the row and decrypted only through the
audited boundary, as revealing as a diagnosis (a high PHQ-9 is a depression signal).
Scoring is authoritative server-side (the answers are in hand at write time), so
there is one scoring definition and the clients never re-derive it.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Assessment(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "assessments"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: which instrument + when (trendable/filterable without a key) ---
    # Catalog key, e.g. "phq9". A string so new instruments never need a migration.
    questionnaire_key: Mapped[str] = mapped_column(String(40), index=True)
    taken_on: Mapped[datetime.date] = mapped_column(Date, index=True)

    # --- Tier 1: answers + computed score (JSON {answers, score, max_score, ...}) ---
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("assessment", self.id, column)
