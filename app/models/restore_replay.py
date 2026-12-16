"""Installation-local restore/replay fence.

One row per restored family. A restore commits a fresh ``pending`` generation in the same
transaction as the restored rows; ordinary serving stays closed until the erasure ledger
has been replayed and the marker reaches ``complete``/``verified``. Ids, fixed states and
timestamps only: never a name, phrase, error text, ledger blob or medical datum.

``target_family_id`` is deliberately NOT a foreign key and not named ``family_id``: replay
may delete the family, and the marker must survive that to prove the replay finished. It
is installation recovery state, excluded from every backup and archive, and never pruned.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import CheckConstraint, DateTime, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

RESTORE_STATES = ("pending", "running", "complete", "failed")
RESTORE_CHECKPOINTS = ("restored", "replayed", "verified")
RESTORE_ERRORS = ("replay_incomplete", "ledger_unavailable", "replay_failed")
# The ONE "unfinished" condition, byte-identical in the index predicate and the query
# (``app/services/erasure/restore.py _incomplete``), so PostgreSQL can prove the match.
INCOMPLETE_SQL = "state <> 'complete' OR checkpoint <> 'verified' OR completed_at IS NULL"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class RestoreReplay(Base):
    __tablename__ = "restore_replays"

    target_family_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    generation: Mapped[uuid.UUID] = mapped_column(Uuid)
    state: Mapped[str] = mapped_column(String(8))
    checkpoint: Mapped[str] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(String(40), default=None)
    restored_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    __table_args__ = (
        CheckConstraint(_in("state", RESTORE_STATES), name="ck_restore_replay_state"),
        CheckConstraint(
            _in("checkpoint", RESTORE_CHECKPOINTS), name="ck_restore_replay_checkpoint"
        ),
        CheckConstraint(
            "last_error IS NULL OR " + _in("last_error", RESTORE_ERRORS),
            name="ck_restore_replay_error",
        ),
        # The per-transaction fence reads only unfinished generations: a partial index on
        # exactly the predicate of ``replay_incomplete_predicate``.
        Index(
            "ix_restore_replays_incomplete",
            "target_family_id",
            postgresql_where=text(INCOMPLETE_SQL),
            sqlite_where=text(INCOMPLETE_SQL),
        ),
    )
