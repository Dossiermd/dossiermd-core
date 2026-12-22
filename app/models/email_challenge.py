"""Pending proof of an inbox: a signup, a change of sign-in address, or re-verifying the
current one, or an
invitation-bound proof.

Codes are stored as an HMAC keyed off the JWT secret and link tokens as SHA-256, never raw.
At most one unconsumed row exists per (signup, email) and per (user, change|verify).
app/services/email_verification.py enforces that by re-arming the live row for the same inbox
and deleting any other superseded row. Account-level
pre-account state: excluded from family backups (BACKUP_EXCLUDED_TABLES). Invitation purposes
instead expire/clear superseded rows per invitation ID; their versioned JSON binds the offer
and a keyed credential commitment, or the existing login's current identity.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class EmailChallenge(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "email_challenges"

    # signup | change | verify | invite | invite_graduate (15 characters)
    purpose: Mapped[str] = mapped_column(String(16))
    email: Mapped[str] = mapped_column(String(320), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, default=None
    )
    code_hmac: Mapped[str] = mapped_column(String(64))
    link_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # The code and link this row held before its last re-arm: they work until the relay accepts
    # the mail carrying the new ones, and never past their own original expiry.
    previous_code_hmac: Mapped[str | None] = mapped_column(String(64), default=None)
    previous_link_hash: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, default=None
    )
    previous_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Signup: pending registration (Argon2 hash). Invite: v1 offer/credential binding,
    # never a raw password or login hash. Nulled on consume or invite supersession.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
