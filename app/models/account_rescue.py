"""Mailed account-rescue links.

One row per mailed "this wasn't me" link. Only the SHA-256 of the raw token is stored
(invariant 3). ``restore_email`` is set for ``email_change`` links only and reserves that
address while the link can still be redeemed.

Account authentication state: excluded from backup and the portable archive, cascaded by
login deletion, and pruned seven days after expiry.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class AccountRescueLink(UUIDPrimaryKey, Base):
    __tablename__ = "account_rescue_links"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    restore_email: Mapped[str | None] = mapped_column(String(320), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
