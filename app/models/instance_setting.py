"""Instance-level settings — a tiny key→JSON store for operator-tunable config that isn't
a feature flag and shouldn't require an env change + restart (e.g. the assistant's chat
provider/model). Set via the admin console; read by the API at request time.

Secrets (API keys) deliberately do NOT live here — they stay in the relevant service's env.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps


class InstanceSetting(Timestamps, Base):
    __tablename__ = "instance_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_by: Mapped[str | None] = mapped_column(String(64), default=None)
