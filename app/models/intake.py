"""Health-history intake: a submitted questionnaire + the capability link that lets
an unauthenticated relative submit one.

The intake **question set** is Tier-0 reference content (see
``app/services/intake_catalog.py``) — the questions aren't secret and are served to
both the authenticated wizard and the public filler.

A **submission** is the sensitive part; its tiering mirrors ``Assessment`` /
``DoseLog`` exactly: Tier-0 keeps only *which person* + *when* + *how it arrived*
(so it's listable/filterable without a key), while the raw **answers** ride a Tier-1
``answers_ciphertext`` — AAD-bound to the row and decrypted only through the audited
boundary. A submission is *reviewed* before it becomes structured chart data
(``status`` pending → applied/rejected); the owner's own local wizard applies
immediately.

An **IntakeLink** is a time-boxed, unauthenticated capability (mirrors
``ProfileShareLink``): whoever holds the unguessable token — and its default-on
password — can *submit* a health history for one specific person. Only the token's
**hash** is stored (a DB leak yields no working links); the raw token is shown once
at creation. The link binds ``family_id`` + ``member_id`` server-side, so the filler
never supplies (or can tamper with) which person/family they write to.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad

#: A new link accepts at most this many submissions unless minted with another
#: limit (1..``INTAKE_LINK_MAX_USES_CEILING``); a family holds at most
#: ``INTAKE_PENDING_CAP`` pending submissions across all its links.
INTAKE_LINK_DEFAULT_MAX_USES = 10
INTAKE_LINK_MAX_USES_CEILING = 100
INTAKE_PENDING_CAP = 100


class IntakeSubmission(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "intake_submissions"
    __table_args__ = (
        # The pending-capacity probe (``LIMIT 100`` over pending ids) and the
        # metadata history page (``(created_at, id)`` newest first) each read one index.
        Index("ix_intake_submissions_pending_admission", "family_id", "status", "id"),
        Index("ix_intake_submissions_history", "family_id", "created_at", "id"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: lifecycle + provenance (filterable without a key) -----------
    # 'pending' | 'applied' | 'rejected'. A plain varchar (not a native PG enum) so a
    # new status never needs a migration — mirrors AuditAction/MetricType.
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    # How the submission arrived: 'local' (owner filled it in-app) | 'link'
    # (unauthenticated capability link) | 'invite' (a co-membership invite flow).
    source: Mapped[str] = mapped_column(String(20), default="local")
    applied_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Tier 1: the raw answers JSON (AAD-bound to this row) -----------------
    answers_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("intake_submission", self.id, column)


class IntakeLink(UUIDPrimaryKey, Timestamps, Base):
    """A capability to submit a health history for one person, held by someone with
    no account. Bounded by a 256-bit token (stored hashed), a default-on password, a
    short lifetime, revocation, and an audit trail — exactly like a document/report
    share link, but the payload is an *inbound* write that lands in review."""

    __tablename__ = "intake_links"
    __table_args__ = (
        # No global ``max_uses <= 100`` check: a legacy link kept max(10, its use count),
        # which can exceed the mint ceiling.
        CheckConstraint("max_uses >= 1", name="ck_intake_links_max_uses_positive"),
        CheckConstraint("use_count >= 0", name="ck_intake_links_use_count_nonnegative"),
        CheckConstraint("use_count <= max_uses", name="ck_intake_links_use_count_within_max"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # SHA-256 hex of the raw token — we store ONLY the hash (never the raw token), so a
    # DB leak yields no working links. The lookup hashes the presented token to match.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Default-on second factor: Argon2id hash of a short generated password. 255 fits the
    # ~97-char Argon2 encoding. NULL = no password required.
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    use_count: Mapped[int] = mapped_column(Integer, default=0)
    # The link stops accepting submissions (meta/form/submit answer the ordinary
    # unavailable 404) once ``use_count`` reaches this. Fixed at mint; never reset.
    max_uses: Mapped[int] = mapped_column(
        Integer, default=INTAKE_LINK_DEFAULT_MAX_USES, server_default="10"
    )
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # SET NULL (not CASCADE) so erasing the creator's account never destroys a live link
    # — it just loses provenance (mirrors ProfileShareLink.created_by_user_id).
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class IntakeSubmitReceipt(Base):
    """Operational proof of acceptance; never stores or grants access to answers."""

    __tablename__ = "intake_submit_receipts"

    link_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("intake_links.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
