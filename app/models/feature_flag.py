"""Feature flags — runtime on/off switches for product features and "all their arms".

A flag gates a feature across the whole stack: the backend endpoints that power it
(``require_flag``), the web UI, and the Android UI (both fetch the resolved flag map
from ``GET /feature-flags`` and hide the feature when off). One flag, every surface.

Targeting (see ``app/services/feature_flags.py`` for evaluation):

- ``default_enabled`` — the global baseline ("all users").
- ``rules`` JSON — allow/deny lists by user id, family id, and country code:

      {"allow": {"users": [...], "families": [...], "countries": ["DE", "FR"]},
       "deny":  {"users": [...], "families": [...], "countries": [...]}}

  Evaluation: a ``deny`` match always wins (off). Otherwise, if any ``allow`` target
  is configured, the flag is on only for matching subjects (allowlist mode). With no
  allow/deny targets it falls back to ``default_enabled``. This maps directly to the
  product ask: all users (default on) / a subset (allow users+families) / a geolocated
  set (allow countries). Country comes from the user's self-declared ``User.country``.

The shape is an open JSON blob so new targeting dimensions (e.g. percentage rollout)
can be added without a migration.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Boolean, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class FeatureFlag(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "feature_flags"

    # Stable identifier the clients/backend gate on, e.g. "exercise" or "nutrition".
    key: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(500), default="")
    default_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # The admin who last changed it (admin_users.id, as text — no cross-realm FK).
    updated_by: Mapped[str | None] = mapped_column(String(64), default=None)
