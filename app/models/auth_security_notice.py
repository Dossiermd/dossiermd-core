"""Durable account-scoped security-notice intent.

The row commits with the revocation or factor change it reports, so a notice can
never be lost after the authority change it describes. It has no family foreign key:
inserting it never waits on a family lock held by erasure. A separate projector
(app/services/auth_security_notices.py) turns pending intents into the family-scoped
bell row afterwards, without holding any account/device/session lock.

No PHI, credential, code or request identifier is stored; ``event_key`` is built
only from fixed kinds and row ids.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey

SECURITY_NOTICE_KINDS = (
    "session_reuse",
    "twofa_enable",
    "twofa_disable",
    "twofa_recovery_reissue",
)


class AuthSecurityNotice(UUIDPrimaryKey, Base):
    __tablename__ = "auth_security_notices"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="SET NULL"), index=True
    )
    event_key: Mapped[str] = mapped_column(String(160), unique=True)
    kind: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "kind IN ('session_reuse', 'twofa_enable', 'twofa_disable', 'twofa_recovery_reissue')",
            name="ck_auth_security_notice_kind",
        ),
        Index(
            "ix_auth_security_notices_pending",
            "created_at",
            postgresql_where=text("delivered_at IS NULL"),
            sqlite_where=text("delivered_at IS NULL"),
        ),
    )
