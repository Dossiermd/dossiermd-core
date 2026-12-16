# app/models/inbound_mail.py
"""Email in: personal forwarding addresses, trusted senders, and the staged Inbox.

Tiering:

* ``InboundAddress`` — the capability behind a login's forwarding address. Only a SHA-256
  of the token is indexed (the receive path never decrypts); ``token_wrapped`` is the token
  wrapped under the KMS master key (AAD ``inbound_address:<id>``, the TOTP precedent) so
  Settings can always show it. A DB leak alone reveals no address.
* ``TrustedSender`` — addresses whose mail is processed straight away (still subject to our
  own DKIM check). User-scoped account settings, like the login email.
* ``InboundMessage`` — one forwarded email awaiting filing. Tier-0: status, trust, counts,
  timestamps, ids. Tier-1 (family DEK, AAD ``inbound:<id>``): the raw email (``raw_*``, may be
  offloaded to the blob store exactly like a meal photo) and the summary JSON (sender,
  subject, body, filenames, proposals). Both are purged when the item is filed, discarded or
  expires; the Tier-0 row stays briefly as a dedup tombstone.

Neither table rides a backup or the portable archive (capability tokens; transient staging —
filed items travel as documents, collections and events).
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class InboundStatus(str, enum.Enum):
    received = "received"
    processing = "processing"
    policy_paused = "policy_paused"
    ready = "ready"
    held = "held"
    failed = "failed"
    filed = "filed"
    discarded = "discarded"
    expired = "expired"


OPEN_STATUSES: frozenset[InboundStatus] = frozenset(
    {
        InboundStatus.received,
        InboundStatus.processing,
        InboundStatus.policy_paused,
        InboundStatus.ready,
        InboundStatus.held,
        InboundStatus.failed,
    }
)
TERMINAL_STATUSES: frozenset[InboundStatus] = frozenset(
    {InboundStatus.filed, InboundStatus.discarded, InboundStatus.expired}
)


class SenderTrust(str, enum.Enum):
    trusted = "trusted"
    unknown = "unknown"
    unverified = "unverified"


class InboundVia(str, enum.Enum):
    postmark = "postmark"
    imap = "imap"
    cli = "cli"


class TrustedSenderOrigin(str, enum.Enum):
    own = "own"
    accepted = "accepted"


class InboundAddress(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "inbound_addresses"
    __table_args__ = (
        # One LIVE address per login; rotated/disabled rows stay for Inbox FKs.
        Index(
            "uq_inbound_addresses_user_enabled",
            "user_id",
            unique=True,
            sqlite_where=text("enabled"),
            postgresql_where=text("enabled"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_wrapped: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(12))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    disabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Operational authority stays with this binding, outside patient backup/export.
    # No default/backfill: an existing enabled row is not evidence of consent.
    processor_consent_version: Mapped[str | None] = mapped_column(String(64))
    processor_consented_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    processor_policy_digest: Mapped[str | None] = mapped_column(String(64))


class TrustedSender(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "trusted_senders"
    __table_args__ = (
        UniqueConstraint("user_id", "address", name="uq_trusted_senders_user_address"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    address: Mapped[str] = mapped_column(String(320))
    origin: Mapped[TrustedSenderOrigin] = mapped_column(
        Enum(TrustedSenderOrigin, native_enum=False, length=16)
    )
    confirmed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    confirm_token_hash: Mapped[str | None] = mapped_column(
        String(64), default=None, unique=True, index=True
    )
    confirm_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class InboundMessage(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "inbound_messages"
    __table_args__ = (
        UniqueConstraint("family_id", "dedup_hash", name="uq_inbound_messages_family_dedup"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    address_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inbound_addresses.id", ondelete="CASCADE"), index=True
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    received_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    via: Mapped[InboundVia] = mapped_column(Enum(InboundVia, native_enum=False, length=16))
    dedup_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[InboundStatus] = mapped_column(
        Enum(InboundStatus, native_enum=False, length=16),
        default=InboundStatus.received,
        index=True,
    )
    sender_trust: Mapped[SenderTrust | None] = mapped_column(
        Enum(SenderTrust, native_enum=False, length=16), default=None
    )
    is_private: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None
    )
    accepted_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    attachment_count: Mapped[int] = mapped_column(Integer, default=0)
    proposal_count: Mapped[int] = mapped_column(Integer, default=0)
    lab_hint_count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    terminal_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Tier-1. The `raw_`-prefixed names are essential: the DEK-rotation drift guards in
    # tests/test_scaling_crypto.py match on the `_ciphertext` / `_storage_backend` suffixes.
    raw_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)
    raw_storage_backend: Mapped[str] = mapped_column(String(20), default="db", server_default="db")
    raw_storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    summary_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, default=None, deferred=True
    )
    # TNO v3 transient 24h Pub_Worker_Epoch copy deleted immediately once process.py finishes.
    worker_staging_envelope: Mapped[bytes | None] = mapped_column(
        LargeBinary, default=None, deferred=True
    )

    def aad_context(self, column: str) -> bytes:
        """Bind the raw email and its summary to this Inbox item."""
        return field_aad("inbound", self.id, column)
