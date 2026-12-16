"""Installation-local audit minimization; one atomic, bounded batch per call."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Integer, Select, exists, literal_column, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.audit.log import (
    AUDIT_FORMAT_VERSION,
    MAX_AUDIT_EVIDENCE_IDS,
    AuditDetails,
    sanitize_audit_fields,
)
from app.models.audit import AuditLog
from app.models.instance_setting import InstanceSetting

AUDIT_REPAIR_KEY = "audit_text_repair_v1"


class AuditRepairError(RuntimeError):
    """Fixed failure boundary: database statements/parameters must not escape."""


@dataclass(frozen=True)
class AuditRepairBatch:
    processed: int = 0
    cursor: uuid.UUID | None = None
    complete: bool = False
    busy: bool = False


def _pending_rows_stmt(*, cursor: uuid.UUID | None, batch_size: int) -> Select[AuditLog]:
    # A bound version prevents PG generic plans from using the partial index.
    statement = select(AuditLog).where(AuditLog.format_version != literal_column("1", Integer()))
    if cursor is not None:
        statement = statement.where(AuditLog.id > cursor)
    return (
        statement.order_by(AuditLog.id)
        .limit(batch_size)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _pending_exists_stmt() -> Select[bool]:
    return select(exists().where(AuditLog.format_version != literal_column("1", Integer())))


async def _pending_read_policy(session: AsyncSession) -> None:
    if session.get_bind().dialect.name == "postgresql":
        # A bitmap builds every match before LIMIT can stop it; EXISTS can also
        # scan repaired history before a pending row. Both reads need the partial
        # index's stoppable scan, independent of statistics and heap layout.
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        await session.execute(text("SET LOCAL enable_bitmapscan = off"))


def _initial_state() -> dict[str, object]:
    return {"version": 1, "cursor": None, "processed": 0, "complete": False}


def _validated_state(value: object) -> dict[str, object]:
    if (
        type(value) is not dict
        or value.keys() != _initial_state().keys()
        or type(value["version"]) is not int
        or value["version"] != 1
        or type(value["processed"]) is not int
        or value["processed"] < 0
        or type(value["complete"]) is not bool
    ):
        raise AuditRepairError("audit_repair_failed")
    cursor = value["cursor"]
    if cursor is not None:
        if type(cursor) is not str or len(cursor) != 36 or str(uuid.UUID(cursor)) != cursor:
            raise AuditRepairError("audit_repair_failed")
    return dict(value)


async def _lock_repair_state(session: AsyncSession) -> InstanceSetting:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        await session.execute(text("SET LOCAL lock_timeout = '1s'"))
        await session.execute(text("SET LOCAL statement_timeout = '5s'"))
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    await session.execute(
        insert(InstanceSetting)
        .values(key=AUDIT_REPAIR_KEY, value=_initial_state(), updated_by="audit-repair")
        .on_conflict_do_nothing(index_elements=[InstanceSetting.key])
    )
    return (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == AUDIT_REPAIR_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


def _existing_evidence(row: AuditLog) -> AuditDetails:
    evidence = row.evidence_ids
    if type(evidence) is not list or len(evidence) > MAX_AUDIT_EVIDENCE_IDS:
        raise ValueError("Invalid audit evidence IDs.")
    related = []
    for value in evidence:
        if type(value) is not str or len(value) != 36:
            raise ValueError("Invalid audit evidence IDs.")
        parsed = uuid.UUID(value)
        if str(parsed) != value.lower():
            raise ValueError("Invalid audit evidence IDs.")
        related.append(parsed)
    return AuditDetails(related_ids=tuple(related))


async def repair_audit_batch(session: AsyncSession, *, batch_size: int = 500) -> AuditRepairBatch:
    """Lock checkpoint → ascending audit UUIDs; commit normalized fields and state together."""
    if type(batch_size) is not int or not 1 <= batch_size <= 500:
        raise ValueError("invalid_audit_repair_batch_size")
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError("audit_repair_requires_clean_session")
    try:
        checkpoint = await _lock_repair_state(session)
        state = _validated_state(checkpoint.value)
        cursor = uuid.UUID(str(state["cursor"])) if state["cursor"] is not None else None
        await _pending_read_policy(session)
        rows = list(
            (
                await session.execute(_pending_rows_stmt(cursor=cursor, batch_size=batch_size))
            ).scalars()
        )
        complete = False
        if rows:
            for row in rows:
                fields = sanitize_audit_fields(
                    row.action,
                    row.resource,
                    row.reason,
                    legacy=True,
                    details=_existing_evidence(row),
                )
                row.resource = fields.resource
                row.reason = fields.reason
                row.evidence_ids = list(fields.evidence_ids)
                row.format_version = AUDIT_FORMAT_VERSION
                # Include original timestamps in UPDATE, suppressing Timestamps.onupdate.
                flag_modified(row, "created_at")
                flag_modified(row, "updated_at")
            cursor = rows[-1].id
        else:
            await _pending_read_policy(session)
            if await session.scalar(_pending_exists_stmt()):
                cursor = None
            else:
                complete = True
        checkpoint.value = {
            "version": 1,
            "cursor": str(cursor) if cursor is not None else None,
            "processed": cast(int, state["processed"]) + len(rows),
            "complete": complete,
        }
        checkpoint.updated_by = "audit-repair"
        await session.flush()
        await session.commit()
        return AuditRepairBatch(processed=len(rows), cursor=cursor, complete=complete)
    except (Exception, asyncio.CancelledError) as exc:
        with suppress(Exception):
            await session.rollback()
        if isinstance(exc, asyncio.CancelledError):
            raise asyncio.CancelledError from None
        original = getattr(exc, "orig", exc)
        if getattr(original, "sqlstate", None) in ("55P03", "57014"):
            return AuditRepairBatch(busy=True)
        raise AuditRepairError("audit_repair_failed") from None


async def audit_repair_status(session: AsyncSession) -> dict[str, object]:
    """Read-only status; even a complete checkpoint requires cursor-free discovery."""
    try:
        row = (
            await session.execute(
                select(InstanceSetting.value).where(InstanceSetting.key == AUDIT_REPAIR_KEY)
            )
        ).one_or_none()
        state = _validated_state(row[0]) if row is not None else _initial_state()
        await _pending_read_policy(session)
        return {**state, "pending": bool(await session.scalar(_pending_exists_stmt()))}
    except Exception:
        with suppress(Exception):
            await session.rollback()
        raise AuditRepairError("audit_repair_failed") from None
