"""Erasure requests — the async work queue AND the permanent erasure record.

Holds ids,
timestamps and counts only — never a name, email or health datum. Columns are named
``target_*`` (never ``family_id``) so the family-erase sweep and the archive drift walk
don't treat this table as family data. Never pruned (the retention registry lists it as
kept on purpose).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey

ERASURE_SCOPES = ("family", "person", "login")
ERASURE_STATUSES = ("accepted", "running", "retrying", "completed", "stuck")
ERASURE_VIA = ("self", "owner", "operator", "reapply")
# The core's kinds. An extension adds its own by registering a handler (``ErasureParticipant``).
SIDE_EFFECT_KINDS = ("blob_delete", "notice", "ledger_mirror", "hsm_purge")
STAYS_VALUES = ("everything", "placeholder", "placeholder_hereditary", "nothing")


class ErasureRequest(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "erasure_requests"

    scope: Mapped[str] = mapped_column(String(12))
    target_family_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    target_member_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("erasure_requests.id"), default=None, index=True
    )
    # Deliberately NOT a FK: the requester's own user row is hard-deleted by a login erasure.
    requested_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    requested_via: Mapped[str] = mapped_column(String(12))
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="accepted")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_error: Mapped[str | None] = mapped_column(String(200), default=None)
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    accepted_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    __table_args__ = (
        Index("ix_erasure_requests_due", "status", "next_attempt_at"),
        Index(
            "uq_erasure_requests_open_person",
            "scope",
            "target_member_id",
            unique=True,
            postgresql_where=text(
                "completed_at IS NULL AND scope = 'person' AND requested_via <> 'reapply'"
            ),
            sqlite_where=text(
                "completed_at IS NULL AND scope = 'person' AND requested_via <> 'reapply'"
            ),
        ),
        Index(
            "uq_erasure_requests_open_family",
            "scope",
            "target_family_id",
            unique=True,
            postgresql_where=text(
                "completed_at IS NULL AND scope = 'family' AND requested_via <> 'reapply'"
            ),
            sqlite_where=text(
                "completed_at IS NULL AND scope = 'family' AND requested_via <> 'reapply'"
            ),
        ),
        Index(
            "uq_erasure_requests_open_person_reapply",
            "scope",
            "target_member_id",
            unique=True,
            # Weaker reapply requests do not cover the required full erasure.
            postgresql_where=text(
                "completed_at IS NULL AND scope = 'person' AND requested_via = 'reapply' "
                "AND options ->> 'stays' = 'nothing'"
            ),
            sqlite_where=text(
                "completed_at IS NULL AND scope = 'person' AND requested_via = 'reapply' "
                "AND options ->> 'stays' = 'nothing'"
            ),
        ),
        Index(
            "uq_erasure_requests_open_family_reapply",
            "scope",
            "target_family_id",
            unique=True,
            postgresql_where=text(
                "completed_at IS NULL AND scope = 'family' AND requested_via = 'reapply'"
            ),
            sqlite_where=text(
                "completed_at IS NULL AND scope = 'family' AND requested_via = 'reapply'"
            ),
        ),
        Index(
            "uq_erasure_requests_open_login_reapply",
            "scope",
            "target_user_id",
            unique=True,
            postgresql_where=text(
                "completed_at IS NULL AND scope = 'login' AND requested_via = 'reapply'"
            ),
            sqlite_where=text(
                "completed_at IS NULL AND scope = 'login' AND requested_via = 'reapply'"
            ),
        ),
    )


class ErasureSideEffect(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "erasure_side_effects"

    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("erasure_requests.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_error: Mapped[str | None] = mapped_column(String(200), default=None)

    __table_args__ = (Index("ix_erasure_side_effects_due", "completed_at", "next_attempt_at"),)


class ErasureLedgerEntry(Base):
    """Installation-local cache of one entry of the external, append-only ledger index. A durable
    copy of the complete canonical entry, never the authority:
    the external pages are. No FK to the disposable family/member/user/request rows, and
    excluded from every backup/archive (it must never roll back with the database).
    ``page_entries``/``page_hash`` let verification check contiguity without a page read.
    """

    __tablename__ = "erasure_ledger_entries"

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger)
    entry_offset: Mapped[int] = mapped_column(Integer)
    page_entries: Mapped[int] = mapped_column(Integer)
    page_hash: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(12))
    target_family_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    target_member_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    accepted_at: Mapped[str] = mapped_column(String(40))
    stays: Mapped[str | None] = mapped_column(String(24), default=None)
    entry_digest: Mapped[str] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("sequence", "entry_offset", name="uq_erasure_ledger_entries_position"),
        Index("ix_erasure_ledger_entries_scope_family", "scope", "target_family_id"),
    )


LEDGER_PHASES = ("sync", "compare", "missing", "complete")


class ErasureLedgerCheckpoint(Base):
    """Singleton verification state for the ledger index cache (installation-local).

    ``history_revision`` is bumped by database triggers on any delete/canonical change of
    ``erasure_requests`` or ``erasure_ledger_entries`` (inserts do not bump). A revision
    different from ``verified_revision`` restarts the compare walk from the start.
    ``anchor_sequence``/``anchor_hash`` are the highest page ever synced: a re-sync from
    page 1 (``--rebuild`` or a cache gap) must reach the same page with the same hash, so a
    rolled-back store can never be adopted.
    """

    __tablename__ = "erasure_ledger_checkpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ledger_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    synced_sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    synced_hash: Mapped[str] = mapped_column(String(64))
    synced_count: Mapped[int] = mapped_column(BigInteger, default=0)
    synced_last_entries: Mapped[int] = mapped_column(Integer, default=0)
    anchor_sequence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    anchor_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verify_sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    verify_offset: Mapped[int] = mapped_column(Integer, default=0)
    verify_page_entries: Mapped[int] = mapped_column(Integer, default=0)
    verified_count: Mapped[int] = mapped_column(BigInteger, default=0)
    verified_revision: Mapped[int] = mapped_column(BigInteger, default=0)
    history_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    phase: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_erasure_ledger_checkpoint_singleton"),
        CheckConstraint(
            "phase IN ('sync', 'compare', 'missing', 'complete')",
            name="ck_erasure_ledger_checkpoint_phase",
        ),
    )


# The revision triggers (one definition, used by the migration for PostgreSQL and by the
# metadata after_create hook for SQLite test schemas). Inserts never bump: an appended
# entry or a replayed history row is checked by the walk from its cursor.
_ERASURE_IDENTITY_CHANGED_PG = (
    "OLD.id IS DISTINCT FROM NEW.id OR OLD.scope IS DISTINCT FROM NEW.scope OR "
    "OLD.target_family_id IS DISTINCT FROM NEW.target_family_id OR "
    "OLD.target_member_id IS DISTINCT FROM NEW.target_member_id OR "
    "OLD.target_user_id IS DISTINCT FROM NEW.target_user_id OR "
    "OLD.accepted_at IS DISTINCT FROM NEW.accepted_at OR "
    "(OLD.options ->> 'stays') IS DISTINCT FROM (NEW.options ->> 'stays')"
)
_BUMP = "UPDATE erasure_ledger_checkpoints SET history_revision = history_revision + 1"

LEDGER_REVISION_PG_DDL = (
    f"""
CREATE OR REPLACE FUNCTION erasure_ledger_bump_revision() RETURNS trigger AS $$
BEGIN
    {_BUMP};
    RETURN NULL;
END;
$$ LANGUAGE plpgsql
""",
    f"""
CREATE OR REPLACE FUNCTION erasure_request_identity_changed() RETURNS trigger AS $$
BEGIN
    IF {_ERASURE_IDENTITY_CHANGED_PG} THEN
        {_BUMP};
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql
""",
    "CREATE TRIGGER trg_erasure_requests_ledger_delete AFTER DELETE ON erasure_requests "
    "FOR EACH ROW EXECUTE FUNCTION erasure_ledger_bump_revision()",
    "CREATE TRIGGER trg_erasure_requests_ledger_update AFTER UPDATE ON erasure_requests "
    "FOR EACH ROW EXECUTE FUNCTION erasure_request_identity_changed()",
    "CREATE TRIGGER trg_erasure_ledger_entries_change AFTER DELETE OR UPDATE ON "
    "erasure_ledger_entries FOR EACH ROW EXECUTE FUNCTION erasure_ledger_bump_revision()",
    # TRUNCATE fires no row trigger: a statement trigger bumps the revision for it too.
    "CREATE TRIGGER trg_erasure_requests_ledger_truncate AFTER TRUNCATE ON erasure_requests "
    "FOR EACH STATEMENT EXECUTE FUNCTION erasure_ledger_bump_revision()",
    "CREATE TRIGGER trg_erasure_ledger_entries_truncate AFTER TRUNCATE ON "
    "erasure_ledger_entries FOR EACH STATEMENT EXECUTE FUNCTION erasure_ledger_bump_revision()",
)
LEDGER_REVISION_PG_DROP = (
    "DROP TRIGGER IF EXISTS trg_erasure_ledger_entries_truncate ON erasure_ledger_entries",
    "DROP TRIGGER IF EXISTS trg_erasure_requests_ledger_truncate ON erasure_requests",
    "DROP TRIGGER IF EXISTS trg_erasure_ledger_entries_change ON erasure_ledger_entries",
    "DROP TRIGGER IF EXISTS trg_erasure_requests_ledger_update ON erasure_requests",
    "DROP TRIGGER IF EXISTS trg_erasure_requests_ledger_delete ON erasure_requests",
    "DROP FUNCTION IF EXISTS erasure_request_identity_changed()",
    "DROP FUNCTION IF EXISTS erasure_ledger_bump_revision()",
)
_ERASURE_IDENTITY_CHANGED_SQLITE = (
    "OLD.id IS NOT NEW.id OR OLD.scope IS NOT NEW.scope OR "
    "OLD.target_family_id IS NOT NEW.target_family_id OR "
    "OLD.target_member_id IS NOT NEW.target_member_id OR "
    "OLD.target_user_id IS NOT NEW.target_user_id OR "
    "OLD.accepted_at IS NOT NEW.accepted_at OR "
    "json_extract(OLD.options, '$.stays') IS NOT json_extract(NEW.options, '$.stays')"
)
LEDGER_REVISION_SQLITE_DDL = (
    "CREATE TRIGGER IF NOT EXISTS trg_erasure_requests_ledger_delete AFTER DELETE ON "
    f"erasure_requests BEGIN {_BUMP}; END",
    "CREATE TRIGGER IF NOT EXISTS trg_erasure_requests_ledger_update AFTER UPDATE ON "
    f"erasure_requests WHEN {_ERASURE_IDENTITY_CHANGED_SQLITE} BEGIN {_BUMP}; END",
    "CREATE TRIGGER IF NOT EXISTS trg_erasure_ledger_entries_delete AFTER DELETE ON "
    f"erasure_ledger_entries BEGIN {_BUMP}; END",
    "CREATE TRIGGER IF NOT EXISTS trg_erasure_ledger_entries_update AFTER UPDATE ON "
    f"erasure_ledger_entries BEGIN {_BUMP}; END",
)


@event.listens_for(Base.metadata, "after_create")
def _sqlite_ledger_triggers(target: Any, connection: Any, **kw: Any) -> None:
    if connection.dialect.name != "sqlite":
        return
    names = {table.name for table in kw.get("tables") or target.sorted_tables}
    if {"erasure_requests", "erasure_ledger_entries", "erasure_ledger_checkpoints"} <= names:
        for statement in LEDGER_REVISION_SQLITE_DDL:
            connection.exec_driver_sql(statement)
