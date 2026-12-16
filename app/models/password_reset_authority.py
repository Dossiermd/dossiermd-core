"""Hash-indexed, single-use password-reset authority.

One row per mailed reset link, written in enforce only. It stores the SHA-256 of the
link's token and the account bindings captured from one account read when the link was
minted; never the token, the email address or the password. The direct
``/auth/reset-password`` route and the capability handle both consume it
through ``app.services.password_reset.confirm_reset_reference``, in the same locked
transaction that changes the password, so exactly one use can win.

Account authentication state: excluded from backup and the portable archive, cascaded
by login deletion, and pruned once its original expiry has passed.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class PasswordResetAuthority(UUIDPrimaryKey, Base):
    __tablename__ = "password_reset_authorities"

    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_version: Mapped[int] = mapped_column(Integer)
    email_fingerprint: Mapped[str] = mapped_column(String(64))
    password_fingerprint: Mapped[str] = mapped_column(String(64))
    jti: Mapped[str] = mapped_column(String(64))
    issuer: Mapped[str] = mapped_column(String(255))
    audience: Mapped[str] = mapped_column(String(255))
    deployment_epoch: Mapped[uuid.UUID] = mapped_column(Uuid)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
