"""Hash-only, one-use SSE admission tickets.

One row per ``POST /events/ticket``. It stores the purpose-hashed digest of the raw
43-character ticket and the patient-session authority captured when it was minted; never
the ticket, a URL, an IP address or a user agent. ``app.services.sse_tickets`` consumes a
row at most once, inside the shared session-authority locks, within 60 seconds of issue.
``family_ids`` is a ceiling: admission and every open-stream check intersect it with the
current memberships.

Account authentication state: excluded from backup, the portable archive and family
erasure, cascaded by login/session/device deletion, and pruned five minutes after expiry
by the minute ``prune_sse_tickets_job``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    column,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from app.models.base import Base, UUIDPrimaryKey

TICKET_SCOPE = "events:read"
TICKET_TTL_SECONDS = 60


class _TicketWindowValid(FunctionElement[bool]):
    """``issued_at < expires_at <= issued_at + 60 s`` (the baseline migration has the same SQL)."""

    type = Boolean()
    inherit_cache = True


@compiles(_TicketWindowValid)
def _sqlite_window(element: _TicketWindowValid, compiler: SQLCompiler, **kw: Any) -> str:
    # SQLite host lane only: julianday has millisecond resolution. PostgreSQL is exact.
    return (
        "julianday(issued_at) < julianday(expires_at) AND "
        f"julianday(expires_at) <= julianday(issued_at, '+{TICKET_TTL_SECONDS} seconds')"
    )


@compiles(_TicketWindowValid, "postgresql")
def _pg_window(element: _TicketWindowValid, compiler: SQLCompiler, **kw: Any) -> str:
    return (
        "issued_at < expires_at AND "
        f"expires_at <= issued_at + interval '{TICKET_TTL_SECONDS} seconds'"
    )


class _FamilyIdsValid(FunctionElement[bool]):
    type = Boolean()
    inherit_cache = True


@compiles(_FamilyIdsValid)
def _sqlite_family_ids(element: _FamilyIdsValid, compiler: SQLCompiler, **kw: Any) -> str:
    value = compiler.process(element.clauses, **kw)
    return f"json_type({value}) = 'array'"


@compiles(_FamilyIdsValid, "postgresql")
def _pg_family_ids(element: _FamilyIdsValid, compiler: SQLCompiler, **kw: Any) -> str:
    value = compiler.process(element.clauses, **kw)
    return f"jsonb_typeof({value}) = 'array'"


class SseTicket(UUIDPrimaryKey, Base):
    __tablename__ = "sse_tickets"

    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_devices.id", ondelete="CASCADE"), index=True
    )
    device_epoch: Mapped[int] = mapped_column(BigInteger)
    token_version: Mapped[int] = mapped_column(Integer)
    realm: Mapped[str] = mapped_column(String(8))
    region: Mapped[str] = mapped_column(String(32))
    issuer: Mapped[str] = mapped_column(String(255))
    audience: Mapped[str] = mapped_column(String(255))
    deployment_epoch: Mapped[uuid.UUID] = mapped_column(Uuid)
    browser_context_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    browser_epoch: Mapped[int | None] = mapped_column(BigInteger)
    scope: Mapped[str] = mapped_column(String(16))
    # Sorted, unique family UUID strings captured at issue: a ceiling, never permission.
    family_ids: Mapped[list[str]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "device_epoch >= 0 AND token_version >= 0 "
            "AND (browser_epoch IS NULL OR browser_epoch >= 0)",
            name="ck_sse_ticket_epochs",
        ),
        CheckConstraint(
            "(browser_context_id IS NULL AND browser_epoch IS NULL) "
            "OR (browser_context_id IS NOT NULL AND browser_epoch IS NOT NULL)",
            name="ck_sse_ticket_browser",
        ),
        CheckConstraint("realm = 'user'", name="ck_sse_ticket_realm"),
        CheckConstraint(f"scope = '{TICKET_SCOPE}'", name="ck_sse_ticket_scope"),
        CheckConstraint(_TicketWindowValid(), name="ck_sse_ticket_window"),
        CheckConstraint(_FamilyIdsValid(column("family_ids")), name="ck_sse_ticket_family_ids"),
        # Prune walks expired rows in (expires_at, id) order.
        Index("ix_sse_tickets_expires_at", "expires_at", "id"),
    )
