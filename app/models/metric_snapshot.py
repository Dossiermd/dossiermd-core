"""Persisted observability snapshots — operational time-series for the admin console.

Each process (API + worker) periodically writes a row capturing its in-memory metrics
(request rates, latencies, fallbacks, job outcomes), its DB pool usage, and — for one
role — live database health. The console charts these over time. Tier-0 / operational
only: never any PHI, only counters and gauges.
"""

from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class MetricSnapshot(UUIDPrimaryKey, Base):
    __tablename__ = "metric_snapshots"

    # Which process produced this snapshot ("api" | "worker").
    role: Mapped[str] = mapped_column(String(16), index=True)
    captured_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The full snapshot payload (metrics + pool + optional db-health), as JSON.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (Index("ix_metric_snapshots_role_captured", "role", "captured_at"),)
