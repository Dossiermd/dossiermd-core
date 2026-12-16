"""A password reset waiting out its hold.

A reset on an account with a passkey and no TOTP is an inbox-only proof, so it does not
apply at once. At most one row per login holds the new password's Argon2 hash and the
fingerprints of the password and address it was requested against; a replacement swaps the
hash and keeps ``release_at``. An escrow hold also records the recovery service's hold id.
Account authentication state: excluded from backup and the
portable archive, cascaded by login deletion.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class PasswordResetHold(UUIDPrimaryKey, Base):
    __tablename__ = "password_reset_holds"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    password_hash: Mapped[str] = mapped_column(String(255))
    password_fingerprint: Mapped[str] = mapped_column(String(64))
    email_fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    release_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # A 72-hour recovery escrow: the recovery service's own hold id. A release must name this
    # hold; None for a reset from a reset link, which has no recovery-service hold.
    hsm_hold_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
