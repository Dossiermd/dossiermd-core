"""What only real Postgres can prove about the prune: the plan a batch runs on."""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models.secops import SecopsAlert, SecopsEvent
from app.services.secops import prune, pseudonym
from app.services.secops.constants import (
    ALERT_ENTITY_CLEAR_DAYS,
    ALERT_RETENTION_DAYS,
    EVENT_RETENTION_SHORT_DAYS,
)
from app.services.secops.prune import run_prune
from app.services.secops.signals import SignalKind

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean", "pg_client")]
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
LONG_KIND = SignalKind.LOGIN_FAILED.value
SHORT_KIND = SignalKind.PAT_INVALID.value


def event_row(kind: str, at: datetime) -> SecopsEvent:
    return SecopsEvent(
        bucket=at,
        dedupe_key=secrets.token_bytes(32),
        kind=kind,
        category="account",
        count=1,
        first_seen_at=at,
        last_seen_at=at,
        key_id=pseudonym.key_id(),
    )


def resolved_alert(days_ago: int, *, cleared: bool = False) -> SecopsAlert:
    return SecopsAlert(
        rule_id="ato.password_spray",
        category="ato",
        severity="high",
        mode="live",
        state="resolved",
        entity_type="account",
        entity_key=str(uuid4()),
        first_seen_at=NOW - timedelta(days=1000),
        last_seen_at=NOW - timedelta(days=1000),
        disposition="benign",
        resolved_at=NOW - timedelta(days=days_ago),
        entity_cleared_at=NOW if cleared else None,
        key_id=pseudonym.key_id(),
    )


async def _analyzed(session: AsyncSession, rows: list[SecopsEvent]) -> None:
    session.add_all(rows)
    await session.commit()
    await session.execute(text("ANALYZE secops_events"))
    await session.commit()


async def _plan_of_each_delete(session: AsyncSession) -> list[str]:
    """EXPLAIN of what the real prune sends, so the proof cannot drift from a copy of the query."""
    statements: list[tuple[str, object]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("DELETE FROM SECOPS_EVENTS"):
            statements.append((statement, parameters))

    bind = (await session.connection()).sync_engine
    event.listen(bind, "before_cursor_execute", capture)
    try:
        await run_prune(now=NOW)
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert statements

    def explain(sync_session, statement: str, parameters: object) -> str:
        connection = sync_session.connection()
        plan = connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)
        return "\n".join(row[0] for row in plan)

    return [await session.run_sync(explain, *captured) for captured in statements]


async def test_prune_uses_the_primary_key_order(monkeypatch):
    monkeypatch.setattr(prune, "PRUNE_BATCH", 500)
    rows = [
        event_row(SHORT_KIND if n % 2 else LONG_KIND, NOW - timedelta(days=20, minutes=n))
        for n in range(5000)
    ]
    rows += [event_row(LONG_KIND, NOW - timedelta(days=100, minutes=n)) for n in range(1000)]
    async with db.SessionLocal() as session:
        await _analyzed(session, rows)
        plans = await _plan_of_each_delete(session)

    assert all("secops_events_pkey" in plan for plan in plans), plans
    # A later batch may hold few enough rows to sort cheaply. The first, over the whole backlog,
    # must not: the index serves its ORDER BY, so the LIMIT stops the scan early.
    assert "Index Scan using secops_events_pkey" in plans[0], plans[0]
    assert "Sort" not in plans[0], plans[0]


async def test_a_batch_takes_the_oldest_rows_first(monkeypatch):
    monkeypatch.setattr(prune, "PRUNE_BATCH", 2)
    at = NOW - timedelta(days=EVENT_RETENTION_SHORT_DAYS + 1)
    buckets = [at - timedelta(hours=n) for n in range(5)]
    async with db.SessionLocal() as session:
        await _analyzed(session, [event_row(SHORT_KIND, bucket) for bucket in buckets])
    batches: list[list[datetime]] = []
    real = prune._delete_batch

    async def recorded(model, *args):
        rows = await real(model, *args)
        if model is SecopsEvent:
            batches.append(sorted(row[0] for row in rows))
        return rows

    monkeypatch.setattr(prune, "_delete_batch", recorded)

    await run_prune(now=NOW)

    assert batches == [[buckets[4], buckets[3]], [buckets[2], buckets[1]], [buckets[0]]]


async def _prune_behind_a_reopen(row: SecopsAlert) -> SecopsAlert | None:
    """The reopen holds the row, the prune queues on its lock, and the reopen then commits."""
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
        alert_id = row.id
    async with db.SessionLocal() as reopening:
        await reopening.execute(
            update(SecopsAlert)
            .where(SecopsAlert.id == alert_id)
            .values(state="open", resolved_at=None, disposition=None)
        )
        prune_run = asyncio.create_task(run_prune(now=NOW))
        await asyncio.sleep(0.5)
        assert not prune_run.done()
        await reopening.commit()
    await prune_run
    async with db.SessionLocal() as session:
        return await session.get(SecopsAlert, alert_id)


async def test_a_reopen_that_raced_the_clear_keeps_its_identity():
    row = resolved_alert(ALERT_ENTITY_CLEAR_DAYS + 1)
    key = row.entity_key

    reopened = await _prune_behind_a_reopen(row)

    assert reopened is not None
    assert (reopened.state, reopened.entity_key) == ("open", key)
    assert reopened.entity_cleared_at is None


async def test_a_reopen_that_raced_the_delete_survives_it():
    reopened = await _prune_behind_a_reopen(resolved_alert(ALERT_RETENTION_DAYS + 1, cleared=True))

    assert reopened is not None
    assert reopened.state == "open"
