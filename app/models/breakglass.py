"""Break-glass emergency access — a USER-INITIATED consent primitive.

This is deliberately NOT an automated bypass of encryption. Access is only ever
possible because the data owner *pre-authorised* it: a ``BreakGlassGrant`` is a
standing permission the owner grants to one connected family ("if I'm
incapacitated, the Okafors may request an emergency copy of these sections of my
profile, after a 24-hour veto window"). A ``BreakGlassRequest`` is the grantee
invoking that standing permission; the owner gets a veto window; only if they
don't veto does a time-boxed **report share link** get minted (the same
capability as a physician report — see report_share.py), all audited.

Two hard rules, both essential:
- **Tier-2 is opt-in per grant, never silent.** ``include_private`` defaults
  False; only when the owner explicitly set it does the released report include
  ``exclude_from_processing`` records/documents. Structured genetics is never a
  report section at all, so it is never released this way.
- **The owner is always in the loop.** Every request notifies the owner, who can
  veto during ``delay_hours``; nothing releases before the deadline.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, LargeBinary, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class BreakGlassGrant(UUIDPrimaryKey, Timestamps, Base):
    """A standing pre-authorisation. All Tier-0 operational config — no health data."""

    __tablename__ = "break_glass_grants"

    # The OWNER family (whose data may be released) and the person the grant covers.
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # The connection whose OTHER side is the grantee family that may request access.
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("unit_connections.id", ondelete="CASCADE"), index=True
    )
    # CSV of REPORT_SECTIONS (empty = all sections), like a report link.
    sections: Mapped[str] = mapped_column(String(200), default="")
    # The veto window: hours the owner has to decline before a request can release.
    delay_hours: Mapped[int] = mapped_column(Integer, default=24)
    # EXPLICIT Tier-2 opt-in — include exclude_from_processing records/documents in the
    # emergency report. Defaults False; never silently on.
    include_private: Mapped[bool] = mapped_column(Boolean, default=False)
    # How long the released report link stays valid once minted.
    link_expires_days: Mapped[int] = mapped_column(Integer, default=7)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # 2-of-2 split-secret escrow: Share A (grantee Pub_Vault) + Share B (recovery-hsm).
    wrapped_share_a: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    wrapped_share_b: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # Device-sealed emergency copy (ADR-0061): the split protects only K_emergency, which
    # seals the snapshot; ``wrapped_emergency_key`` is K_emergency sealed under DK_Standard
    # (DK_Private for a private grant) so the owner's devices can refresh it. A released epoch
    # takes no further snapshot until the owner's device sends a new epoch.
    key_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    epoch_released: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    wrapped_emergency_key: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The grant settings a person approved, sealed on the owner's device under the same family
    # key as ``wrapped_emergency_key``. Devices check a grant against it
    # before making new emergency keys; the server never opens it.
    sealed_approval: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)


class BreakGlassRequest(UUIDPrimaryKey, Timestamps, Base):
    """One invocation of a grant by the grantee family. Tier-0 only."""

    __tablename__ = "break_glass_requests"
    __table_args__ = (
        Index(
            "uq_break_glass_requests_pending_grant",
            "grant_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
    )

    grant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("break_glass_grants.id", ondelete="CASCADE"), index=True
    )
    # Denormalised owner family (for scoping the owner's incoming-request list + notifications).
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # A short, optional justification from the requester (their message, not owner PHI).
    reason: Mapped[str | None] = mapped_column(String(300), default=None)
    veto_deadline: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    # pending | vetoed | released | expired | cancelled — varchar (no migration for new values).
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    released_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # The report link minted on release (the grantee opens it). Set only once released.
    released_link_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("profile_share_links.id", ondelete="SET NULL"), default=None
    )
    # The admin whose poll or reissue received that link. It opens only while they still run the
    # requesting family, so a deleted login ends it.
    received_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # A device-sealed release (ADR-0061): the grant's key epoch it handed over. A reissue
    # works only while the grant still holds that epoch's Share A.
    release_epoch: Mapped[int | None] = mapped_column(Integer, default=None)
    # What the request history shows, never re-read from the live grant or person: the
    # person's display name when the request was made, and the grant's terms (sections CSV as
    # stored, empty = all; the private opt-in) — taken at request time and overwritten with what
    # was minted at release. NULL only on a row written before these columns existed, and
    # member_name is always NULL for a device-held family (its names are never stored in plaintext).
    member_name: Mapped[str | None] = mapped_column(String(200), default=None)
    sections: Mapped[str | None] = mapped_column(String(200), default=None)
    include_private: Mapped[bool | None] = mapped_column(Boolean, default=None)
