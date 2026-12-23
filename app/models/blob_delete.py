"""Stored files waiting to be deleted: one row per file whose row is gone.

Written in the transaction that removes the last reference to the file, so the file goes if and
only if that transaction commits, whatever happens to the process or the store afterwards. The
worker deletes the file, then this row (``app.services.blob_mutation.run_due_blob_deletes``).

No ``family_id`` column on purpose: erasing the family must not drop a file that is still queued.
"""

from __future__ import annotations

import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


class BlobDelete(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "blob_deletes"

    backend: Mapped[str] = mapped_column(String(20))
    ref: Mapped[str] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
