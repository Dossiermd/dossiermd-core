"""An owner's request to change a ``tno_v3`` family's keys, and how it ended.

One row per family: the latest attempt. The keys themselves are never here. They wait in two
worker tickets, sealed to the key service and gone within half an hour; ``payload`` holds only
what the owner's device sealed for others (``app/services/key_change.py``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps


class FamilyKeyChange(Timestamps, Base):
    __tablename__ = "family_key_changes"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), primary_key=True
    )
    # Made by the owner's device, so it can recognise its own attempt after a lost answer.
    attempt_id: Mapped[uuid.UUID]
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # The sign-in state that approved it: a password change or reset in between ends it.
    requested_token_version: Mapped[int] = mapped_column(Integer)
    # pending | running | done | failed. While running, the family's keys cannot be used
    # (app/security/locks.py).
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    status_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_epoch: Mapped[int] = mapped_column(Integer)
    # The members' copies, signatures and recovery copies; cleared when the attempt ends.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), default=None)
    # Set with ``done`` until the recovery service has dropped the holds that carry the old keys.
    holds_to_purge: Mapped[bool] = mapped_column(Boolean, default=False)
    # How many journal and cycle days a finished change could not open and kept as damaged. Only
    # the number: a day can be in a journal the owner may not read.
    unreadable_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # A fixed code, never exception text.
    error: Mapped[str | None] = mapped_column(String(40), default=None)
