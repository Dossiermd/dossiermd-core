"""Device-sealed outward sharing (ADR-0061): sealed blobs, their source manifests, prepared
scheduled runs and emergency snapshots.

A member's DEVICE seals each outward copy (doctor link, document link, scheduled run,
emergency snapshot) under a key the server never holds; the server stores the ciphertext and
the Tier-0 manifest of every source the copy was built from, so a source turning private or
being deleted retires the copy (``app/services/outward.py``). Everything here is Tier-0 or
ciphertext the server cannot open: no key, salt-derived secret or verifier of a link lives in
these tables (a link's verifier lives on the link row).
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
)
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey

# Blob states. ``reserved``: prepared, waiting for the device's upload (leased). ``ready``:
# uploaded and checked. ``released``: an emergency snapshot moved to its grantee.
# ``deleted``: retired, its bytes waiting for the sweep's storage delete.
BLOB_RESERVED = "reserved"
BLOB_READY = "ready"
BLOB_RELEASED = "released"
BLOB_DELETED = "deleted"


class OutwardBlob(Base):
    """One sealed envelope. ``id`` IS the envelope's ``blob_id`` (bound into its AAD)."""

    __tablename__ = "outward_blobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # report | document | schedule | emergency (varchar; native_enum=False semantics)
    purpose: Mapped[str] = mapped_column(String(16))
    subject_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), default=None, index=True
    )
    state: Mapped[str] = mapped_column(String(16), default=BLOB_RESERVED, index=True)
    storage_backend: Mapped[str | None] = mapped_column(String(8), default=None)
    # ``outward/{family_id}/{id}`` for an offloaded backend; NULL for the db backend.
    storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    ciphertext: Mapped[bytes | None] = deferred(mapped_column(LargeBinary, default=None))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    ciphertext_sha256: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The envelope flags the reservation expects (bit 0 link key, bit 1 password).
    flags: Mapped[int] = mapped_column(SmallInteger)
    # A private emergency snapshot: its manifest is checked under COPY_OF_RECORD.
    include_private: Mapped[bool] = mapped_column(Boolean, default=False)
    as_of: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    built_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    lease_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    # The row this blob belongs to: the profile or document share link (report/document), the
    # schedule run (schedule) or the grant (emergency); and its place in a collection. No FK:
    # the owner is one of several tables.
    owner_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    position: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.datetime.now(datetime.UTC)
    )


class OutwardSource(UUIDPrimaryKey, Base):
    """One manifest entry: a source the blob's content was built from (Tier-0 refs only)."""

    __tablename__ = "outward_sources"
    __table_args__ = (
        Index("ix_outward_sources_kind_source", "kind", "source_id"),
        Index("ix_outward_sources_member_metric", "member_id", "metric_type"),
    )

    blob_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("outward_blobs.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    member_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    metric_type: Mapped[str | None] = mapped_column(String(64), default=None)
    custom_metric: Mapped[str | None] = mapped_column(String(120), default=None)


class ReportScheduleRun(UUIDPrimaryKey, Timestamps, Base):
    """The one prepared run of a sealed schedule, then its send record."""

    __tablename__ = "report_schedule_runs"

    schedule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("report_schedules.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    run_for: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    blob_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("outward_blobs.id", ondelete="CASCADE"), default=None, index=True
    )
    # The profile share link minted when the run is sent (it holds the hashed token).
    link_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("profile_share_links.id", ondelete="SET NULL"), default=None, index=True
    )
    # reserved | prepared | sent | skipped
    state: Mapped[str] = mapped_column(String(16), default="reserved")
    sent_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class EmergencySnapshot(Base):
    """The current sealed emergency copy of a grant, for one key epoch."""

    __tablename__ = "emergency_snapshots"

    grant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("break_glass_grants.id", ondelete="CASCADE"), primary_key=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("outward_blobs.id", ondelete="CASCADE"), index=True
    )
    epoch: Mapped[int] = mapped_column(Integer)
    as_of: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
