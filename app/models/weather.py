"""Weather observations — environmental reference data for the trigger/pattern-finder.

Barometric pressure / humidity / temperature per **coarse location cell** per day. This is
**not PHI and not family-scoped**: weather is the same for everyone in a location cell, so it's
shared Tier-0 reference data (like the food catalog with ``family_id IS NULL``) — plaintext,
no per-family DEK. The *link* between a person and a location is the sensitive part, and that
lives only as ``User.location_cell`` (a rounded ~0.5° grid, never a precise home coordinate —
the ``WorkoutSession`` route rule: a fine coordinate re-identifies home).

The 24–48h pressure **delta** (what matters for migraine) is derived from this series by the
engine, not stored. Populated only when the opt-in weather cron (``DM_WEATHER_SYNC_ENABLED``)
runs; absent otherwise, in which case the engine simply skips the pressure feature.
"""

from __future__ import annotations

import datetime

from sqlalchemy import Date, Float, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class WeatherObservation(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "weather_observations"
    # One row per (cell, day); a re-fetch upserts.
    __table_args__ = (UniqueConstraint("location_cell", "observed_on", name="uq_weather_cell_day"),)

    # Coarse "lat,lon" grid cell (rounded ~0.5°). Indexed for the per-cell series read.
    location_cell: Mapped[str] = mapped_column(String(32), index=True)
    observed_on: Mapped[datetime.date] = mapped_column(Date, index=True)

    pressure_hpa: Mapped[float | None] = mapped_column(Float, default=None)
    humidity_pct: Mapped[float | None] = mapped_column(Float, default=None)
    temp_c: Mapped[float | None] = mapped_column(Float, default=None)
