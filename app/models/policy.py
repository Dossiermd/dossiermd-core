"""Auto-share policy — the rule that drives hereditary propagation.

One policy per unit. When a hereditary record is logged, the propagation engine
(``app/services/propagation.py``) consults the *owner unit's* policy to decide
whether and how far to auto-share. This is the "policy-based auto-share" model.

Defaults are deliberately conservative: enabled, but first-degree only and
hereditary-only. Nothing actually leaves the unit until BOTH an accepted
connection and a confirmed biological link exist — the policy only governs the
*reach*, never bypasses consent.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class SharingPolicy(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "sharing_policies"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), unique=True, index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Share with biological relatives up to this degree (1 = first-degree only).
    max_degree: Mapped[int] = mapped_column(Integer, default=1)
    # When True, only records flagged is_hereditary auto-share.
    only_hereditary: Mapped[bool] = mapped_column(Boolean, default=True)
    # Receive a gentle "consider discussing with your doctor" nudge when a
    # first-degree relative in a connected unit logs a hereditary condition. The
    # *recipient's* opt-out (default on); the nudge never names the condition
    # unless it was also shared.
    receive_history_alerts: Mapped[bool] = mapped_column(Boolean, default=True)
