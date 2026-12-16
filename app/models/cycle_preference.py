"""Per-person cycle preferences — the user's expected cycle/period length.

**Tier-0**: like ``MetricRange``, these are guidance numbers (not observations), so they live
in plaintext and need no crypto boundary. When set, the client-side cycle predictor uses them
in place of the blind 28-day / 5-day fallbacks, so next-period and fertile-window predictions
are useful from the very first logged cycle instead of only after two-plus cycles of history.
Once enough real cycles are logged the client prefers the *measured* averages, so a stale
preference never overrides observed data. One row per member (NULL fields = no override).
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class CyclePreference(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "cycle_preferences"
    # One preference row per person.
    __table_args__ = (UniqueConstraint("member_id", name="uq_cycle_pref_member"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # Expected typical lengths, in days. NULL = no override (fall back to measured
    # averages, else the client's built-in default).
    expected_cycle_length: Mapped[int | None] = mapped_column(Integer, default=None)
    expected_period_length: Mapped[int | None] = mapped_column(Integer, default=None)
    # The person uses contraception that suppresses ovulation (continuous pill, hormonal IUD,
    # implant), so there is no fertile window to draw. USER-DECLARED, never inferred from a
    # medication name — deriving contraception use from a supplement is precisely the kind of
    # inference reproductive privacy exists to avoid. Tier-0 like the lengths beside
    # it: guidance for the client-side predictor, not an observation.
    suppresses_ovulation: Mapped[bool] = mapped_column(default=False, server_default="false")
