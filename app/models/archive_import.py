"""Duplicate-import guard for portable archives.

Importing an archive is **additive and id-remapping** by design (see
``app/export/portable.py``) — so importing the same file twice silently doubles every
person, record and reading it carries, with no way to tell the copies apart afterwards.
One row per (family, archive fingerprint) is what lets the import endpoints answer
``409 archive_already_imported`` instead, with an explicit ``?force=true`` override for
the user who really does mean it.

The fingerprint is the SHA-256 of the **unwrapped** ZIP bytes: the optional passphrase
container is nonced, so the same archive wrapped twice is byte-different and would sail
past a hash of the upload as received.

All Tier-0 operational state (a content hash + the uploaded filename), which is why it is
excluded from both the backup and the portable archive — a fingerprint means nothing in
another unit.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ArchiveImportRecord(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "archive_imports"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64))  # hex SHA-256 of the unwrapped ZIP
    filename: Mapped[str | None] = mapped_column(String(255), default=None)
    # Who imported it first; SET NULL so closing an account keeps the guard working.
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # Most recent import of this archive (``created_at`` stays the first one, which is what
    # the 409 reports).
    last_imported_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    __table_args__ = (
        UniqueConstraint("family_id", "fingerprint", name="uq_archive_import_fingerprint"),
    )
