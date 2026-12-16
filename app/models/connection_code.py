"""Transient discovery authority; token_hash also enrolls this table in erasure cut/sweep."""

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class ConnectionCode(UUIDPrimaryKey, Base):
    __tablename__ = "connection_codes"
    __table_args__ = (
        UniqueConstraint("family_id", name="uq_connection_codes_family"),
        UniqueConstraint("token_hash", name="uq_connection_codes_hash"),
        Index("ix_connection_codes_expires_at", "expires_at"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
