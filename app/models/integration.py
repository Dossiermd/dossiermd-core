"""External data-source integrations that the *server* pulls from on a schedule.

Today: the OAuth health connectors. The provider's tokens are
**Tier-1 — encrypted under the family DEK** like any other sensitive field (never
stored in the clear), and decrypted only through the audited crypto boundary when a
sync runs. Tier-0 status fields let the integrations list render without a key.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Integration(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "integrations"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Whose readings this pulls into.
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # The authenticated connector creator; attribution is never an ambient grant.
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None, index=True
    )
    provider: Mapped[str] = mapped_column(String(40), index=True)

    # --- Tier 0: status (plaintext, listable without a key) -----------------
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | error | disabled
    region: Mapped[str | None] = mapped_column(String(10), default=None)
    last_synced_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_error: Mapped[str | None] = mapped_column(String(300), default=None)
    # Scope-optional endpoints the last complete pull could not read (comma-joined
    # FetchResult.unavailable; Tier-0, no health data). Drives the "Reconnect to add workouts"
    # nudge only — never status or the cursor.
    unavailable: Mapped[str | None] = mapped_column(String(200), default=None)
    # Covered kinds of which a pull skipped a row it could not map or store, or could not reach
    # back far enough after a long outage, each with the periods no pull has read in full: JSON
    # {kind: [[from, to or null], …]} (Tier-0, no health data). Cloud/device precedence accepts
    # the phone's copy there. Server-only: never in the API. Written by
    # device_precedence.next_withheld.
    coverage_withheld: Mapped[str | None] = mapped_column(Text, default=None)
    # When this grant was connected, or last reconnected/reactivated (Tier-0). created_at stays
    # the row's birth; this is the coverage anchor cloud/device precedence uses.
    connected_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When a sync confirmed the vendor-side registration this grant's data depends on (Tier-0;
    # Polar AccessLink lists only exercises uploaded after it). Null until confirmed; cleared on
    # reconnect. Polar workout coverage starts here, never at connected_at.
    registration_confirmed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    reading_count: Mapped[int] = mapped_column(Integer, default=0)
    # When the background sweep last dispatched a sync for this row (Tier-0), success or not.
    # The sweep waits the provider's interval from it (IntegrationDef.sync_interval_minutes).
    last_attempt_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: encrypted credentials --------------------------------------
    # JSON {email, password} (and optionally a cached patient_id). AAD-bound to the row.
    credentials_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("integration", self.id, column)


class ConnectorDeletion(UUIDPrimaryKey, Timestamps, Base):
    """A cloud-connector night or workout the person deleted, so no later sync or reconnect
    backfill writes it again. Tier-0 identity only (never a medical value): the workout's
    vendor id, or the night's wake date. Kept for good; keyed on the person and provider, not
    on the connection, so it outlives a disconnect."""

    __tablename__ = "connector_deletions"
    __table_args__ = (
        UniqueConstraint("member_id", "provider", "item_key", name="uq_connector_deletion_item"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(40))
    # A workout's external_id ("oura:…") or "night:<YYYY-MM-DD>".
    item_key: Mapped[str] = mapped_column(String(120))


class IntegrationDedupLedger(UUIDPrimaryKey, Timestamps, Base):
    """Tier-0 HMAC deduplication cache for OAuth wearable overlap windows (zero vault decrypts)."""

    __tablename__ = "integration_dedup_ledger"
    __table_args__ = (
        UniqueConstraint("integration_id", "sample_key_hmac", name="uq_integration_dedup_sample"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    integration_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integrations.id", ondelete="CASCADE"), index=True
    )
    sample_key_hmac: Mapped[str] = mapped_column(String(64))
    value_hmac: Mapped[str] = mapped_column(String(64))
