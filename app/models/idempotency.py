"""Idempotency keys for offline-replayed quick-log writes and
for the user-facing form creates — a person, a record, a medication, ….

One row per (user, key), reserved in the same transaction as the create it guards:
the resource and its receipt commit together, recording the created row's id + status,
and a replay of the same key answers with that instead of creating it again. Tier-0 and
deliberately **body-free** — the response shapes carry decrypted Tier-1 values which
must never land in a plaintext column, so only the resource id is kept. The offline
replay worker needs "applied, here's the id", nothing more; a form's replay re-reads
the resource through its normal read path to answer with the full body.

User-scoped (no family_id): like ``client_seen``/``personal_access_tokens`` it is
operational state, outside the family backup. **Receipts for every offline-queue
kind keep a year-long window** (``QUEUE_RETENTION_DAYS`` in
``app/services/idempotency.py``) — the queue has no expiry, so a receipt that goes
first is the duplicate it exists to prevent; it is a bound rather than permanent
retention because every quick-log writes one, online calls included. Form receipts
(``FORM_KINDS``) and anything else keep the 7-day prune: a form's key lives only as
long as the open form. Receipts never contain clinical bodies.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class IdempotencyKey(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "idempotency_keys"

    # No index of its own: the unique constraint below starts with it.
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))
    # Which create the key was used against, as "<kind>:<family hex>" ("measurement:0f…").
    # A key reused against a DIFFERENT endpoint — or the same kind in a different unit —
    # is a client bug and answers 409, never a replay. 64 holds the
    # longest kind, "supplement_intake:" + 32 hex = 50; it was 40 while the non-workout
    # kinds were bare names.
    endpoint: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[uuid.UUID] = mapped_column()
    response_status: Mapped[int] = mapped_column(Integer, default=201)

    __table_args__ = (
        UniqueConstraint("user_id", "key", name="uq_idempotency_user_key"),
        # One per statement of ``prune_idempotency_keys``. The last one's WHERE is the
        # statement's own predicate, word for word, which is what lets PostgreSQL use it.
        Index("ix_idempotency_keys_created_at", "created_at"),
        Index(
            "ix_idempotency_keys_endpoint_created_at",
            "endpoint",
            "created_at",
            postgresql_ops={"endpoint": "varchar_pattern_ops"},
        ),
        Index(
            "ix_idempotency_keys_legacy_created_at",
            "created_at",
            postgresql_where=text("endpoint NOT LIKE '%:%'"),
            sqlite_where=text("endpoint NOT LIKE '%:%'"),
        ),
    )
