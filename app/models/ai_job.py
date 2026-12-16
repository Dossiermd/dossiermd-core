"""Durable queue for AI work (document parsing / OCR).

ARQ (Redis) is a *wake-up* mechanism only: this table is the source of truth for
queued AI work, so a Redis flush/restart can never lose a queued parse. Rows carry
a ``priority`` stamped at enqueue (higher priorities are claimed first; without an
extension that sets one, every family enqueues at the same priority — see
``app/services/ai_queue.py``).

All columns are Tier-0 job metadata — ``payload`` holds only opaque ids (e.g. a
document id), never PHI or decrypted content. Excluded from the health-data backup
(transient queue state, like ``export_jobs``).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey

# Stored as plain varchars (the AuditAction precedent) so new kinds/states never migrate.
AI_JOB_KINDS = ("parse_document", "explain_record")
AI_JOB_STATUSES = ("queued", "running", "done", "failed")


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


class AiJob(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "ai_jobs"
    # The claim query: WHERE status='queued' AND scheduled_at <= now
    # ORDER BY priority, created_at — one composite index serves it.
    __table_args__ = (
        Index("ix_ai_jobs_claim", "status", "priority", "created_at"),
        # One parse job per document content version (NULLs never collide).
        Index("uq_ai_jobs_dedup_key", "dedup_key", unique=True),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))  # parse_document
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # ``parse_document:<document id>:<content_version>`` for a keyed parse job, else NULL.
    # Opaque ids only, like ``payload``. Set by app/services/document_preparation.py.
    dedup_key: Mapped[str | None] = mapped_column(String(100), default=None)

    # Lower = sooner. Stamped at enqueue from the family's plan; never recomputed.
    priority: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500), default=None)

    # Not claimable before this time (retry backoff). Aware-UTC throughout.
    scheduled_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    started_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    finished_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
