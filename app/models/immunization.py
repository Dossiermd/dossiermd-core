"""Immunisation tracking — one row per administered vaccine dose, per person.

Structured (vs the free-text ``immunization`` record type): the *what/when* is Tier-0
(``vaccine_code`` + ``dose_number`` + ``given_on`` are plaintext so "due/overdue against the
standard schedule" can be computed client-side without a key), and the **details are Tier-1**
(lot number, provider, site, reaction) encrypted under the family DEK.

The recommended schedule (which vaccine at which age) is static client-side reference data
(a twin in ``web/src/lib/immunizations.ts`` ↔ Android), so due/overdue is derived client-side
from the member's date of birth + the doses recorded here.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Immunization(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "immunizations"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: what + when (plaintext, so schedule adherence computes without a key) ---
    # Catalog code, e.g. "dtap" / "mmr" / "hepb" (matches the shared vaccine catalog).
    vaccine_code: Mapped[str] = mapped_column(String(40), index=True)
    dose_number: Mapped[int | None] = mapped_column(Integer, default=None)
    given_on: Mapped[datetime.date | None] = mapped_column(Date, default=None, index=True)

    # --- Tier 1: encrypted details (JSON {lot, provider, site, notes}) ----------
    payload_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def aad_context(self, column: str) -> bytes:
        return field_aad("immunization", self.id, column)
