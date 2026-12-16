"""Treatment cycles — chemo / biologics / infusion regimens tracked by cycle.

Oncology and biologic therapy is organised in *cycles*: "C3D8 of FOLFOX" = cycle
3, day 8 of a 14-day cycle. The *schedule* is Tier-0 (start date, cycle length,
number of cycles, status — so the current cycle/day can be computed client-side
and infusion reminders scheduled without a key), but the **regimen name is among
the most sensitive strings in the app** — a diagnosis in a word — so it and any
notes ride the encrypted payload, AAD-bound, and never appear in notification
text (clients compose reminder copy from the decrypted cycle).
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, Date, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class TreatmentCycle(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "treatment_cycles"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: the schedule (drives the CxDy math + reminders without a key) ---
    started_on: Mapped[datetime.date] = mapped_column(Date)
    cycle_length_days: Mapped[int] = mapped_column(Integer)  # e.g. 14 for FOLFOX
    cycles_planned: Mapped[int | None] = mapped_column(Integer, default=None)  # NULL = open-ended
    # active | completed | paused | stopped — varchar (no migration for new values).
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)

    # --- Tier 1: regimen name + notes (JSON {regimen, notes}) -----------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    # Tier-2 opt-out ("Keep private"), the same primitive genetics and supplements carry.
    # A regimen name IS a diagnosis, so the user must be able to keep one out of every
    # egress — reports, share links, the assistant's index — without deleting the record.
    # Defaults False (unlike genetics) because the ordinary case is wanting your oncologist
    # to see it; the opt-out is for the regimen you would not put in a letter.
    exclude_from_processing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # Did the user ask for infusion-day reminders? Distinct from "an event row exists":
    # pausing a treatment must SUSPEND the series (a paused patient should not be told to
    # turn up) while remembering the intent, so resuming re-arms without asking again.
    reminders_armed: Mapped[bool] = mapped_column(Boolean, default=False)

    def aad_context(self, column: str) -> bytes:
        return field_aad("treatment_cycle", self.id, column)
