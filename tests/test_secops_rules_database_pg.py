"""insider.audit_tamper on real catalogs: a real delete, truncate and prune.

The advanced tier's database rules are tested on Postgres in
the hosted suite, with the fixtures here.
"""

import itertools
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.db import RestoreGuardedSession
from app.services import audit_retention
from app.services.audit_retention import AuditPruneError, prune_audit_log
from app.services.secops import detectors, state
from tests.secops_helpers import alerts, pg_dsn, pg_url, tick_now

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean", "pg_client")]

ACTOR = "secops-database-rules"
AUDIT_TAMPER = "insider.audit_tamper"
# Past the routine window, so a real prune takes these rows.
PRUNABLE_AGE_DAYS = 400
SEED_AUDIT = """
INSERT INTO audit_logs (id, actor_type, actor_id, action, retention_class, created_at, updated_at)
SELECT gen_random_uuid(), 'system'::actortype, $1, 'record_read', 'routine',
       now() - make_interval(days => $3), now()
FROM generate_series(1, $2)
"""
FORCE_FLUSH = "SELECT pg_stat_force_next_flush()"


async def _sql(statement: str, *args):
    """One short client. Its counters are flushed before it answers: they otherwise lag seconds."""
    conn = await asyncpg.connect(pg_dsn())
    try:
        rows = await conn.fetch(statement, *args)
        await conn.execute(FORCE_FLUSH)
        return rows
    finally:
        await conn.close()


async def _seed_audit(rows: int, *, age_days: int = 0) -> None:
    await _sql(SEED_AUDIT, ACTOR, rows, age_days)


async def _audit_rows() -> int:
    [row] = await _sql("SELECT count(*) FROM audit_logs WHERE actor_id = $1", ACTOR)
    return row[0]


@pytest_asyncio.fixture(autouse=True)
async def _no_leftover_audit(secops_pg_clean):
    # `audit_logs` is additive, and an open prune from an aborted run would hold every delete.
    forget = (
        "DELETE FROM audit_logs WHERE actor_id = $1 "
        "OR action IN ('audit_prune_request', 'audit_prune_result')"
    )
    await _sql(forget, ACTOR)
    yield
    await _sql(forget, ACTOR)


@pytest.fixture
def tick():
    """Each call is the next minute's tick, on the real clock: the prune rows carry real time."""
    start = datetime.now(UTC)
    minutes = itertools.count()

    async def run() -> None:
        result = await tick_now(start + timedelta(minutes=next(minutes)))
        assert result.ran and result.failed_rules == ()

    return run


@pytest.fixture
def tamper_input(monkeypatch):
    """What each tick handed the audit-tamper rule."""
    seen = []
    real = detectors.detect

    async def spied(session, rule, window, context):
        if rule.id == AUDIT_TAMPER:
            seen.append(context.db.unexplained_deletes)
        return await real(session, rule, window, context)

    monkeypatch.setattr(detectors, "detect", spied)
    return seen


@pytest_asyncio.fixture
async def prune_session():
    # One backend, so a forced flush reaches the counters this session's deletes left there.
    engine = create_async_engine(pg_url(), pool_size=1, max_overflow=0)
    factory = async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )
    async with factory() as session:
        yield session
    await engine.dispose()


async def _flush(session) -> None:
    await session.execute(text(FORCE_FLUSH))
    await session.commit()


async def _alerts(rule_id: str):
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


async def _baseline() -> dict:
    async with db.SessionLocal() as session:
        return await state.read_baseline(session)


async def test_audit_delete_fires_insider_tamper_input(tick, tamper_input):
    await _seed_audit(3)
    await tick()

    await _sql("DELETE FROM audit_logs WHERE actor_id = $1", ACTOR)
    await tick()
    await tick()

    # The middle reading holds it, because `pg_stat` lags.
    assert tamper_input == [0, 0, 3]


async def test_truncate_reaches_audit_tamper(tick, tamper_input):
    await _seed_audit(20)
    await tick()

    await _sql("TRUNCATE audit_logs")
    await tick()
    assert await _alerts(AUDIT_TAMPER) == []
    await tick()

    assert tamper_input[:2] == [0, 0]
    assert tamper_input[2] >= 20
    [alert] = await _alerts(AUDIT_TAMPER)
    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")


async def test_prune_spanning_two_ticks_stays_quiet(tick, tamper_input, prune_session, monkeypatch):
    await _seed_audit(5, age_days=PRUNABLE_AGE_DAYS)
    await tick()
    start = (await _baseline())["audit_deletes"]
    deleted_at_mid_tick = []
    real = audit_retention._locked_policy
    policy_reads = itertools.count(1)

    async def policy(session):
        # Read for the request, then once before each batch: the first batch has now committed.
        if next(policy_reads) == 3:
            await _flush(session)
            await tick()
            deleted_at_mid_tick.append((await _baseline())["audit_deletes"] - start)
        return await real(session)

    monkeypatch.setattr(audit_retention, "_locked_policy", policy)

    assert await prune_audit_log(prune_session, batch_size=2) == 5
    await _flush(prune_session)
    await tick()
    await tick()

    assert deleted_at_mid_tick == [2]
    assert (await _baseline())["audit_deletes"] - start == 5
    assert tamper_input == [0, 0, 0, 0]
    assert (await _baseline())["unexplained_streak"] == 0
    assert await _alerts(AUDIT_TAMPER) == []


async def test_rolled_back_prune_batch_stays_quiet(tick, tamper_input, prune_session, monkeypatch):
    await _seed_audit(3, age_days=PRUNABLE_AGE_DAYS)
    await tick()
    start = (await _baseline())["audit_deletes"]
    real = audit_retention._record_prune

    async def refuse_the_batch(session, principal, operation_id, ref, details):
        if details.phase == "batch":
            raise RuntimeError("this batch rolls back")
        return await real(session, principal, operation_id, ref, details)

    monkeypatch.setattr(audit_retention, "_record_prune", refuse_the_batch)

    with pytest.raises(AuditPruneError):
        await prune_audit_log(prune_session)
    await _flush(prune_session)
    await tick()
    await tick()

    assert await _audit_rows() == 3
    # Rolled back, and the counter moved anyway: the case the failed row has to explain.
    assert (await _baseline())["audit_deletes"] - start == 3
    assert tamper_input == [0, 0, 0]
    assert (await _baseline())["unexplained_streak"] == 0
    assert await _alerts(AUDIT_TAMPER) == []
