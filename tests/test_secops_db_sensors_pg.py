"""What only real Postgres can prove about the catalog reads, including an unprivileged reader."""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.audit.log import record_audit
from app.db import RestoreGuardedSession
from app.extensions import decoys
from app.models.audit import ActorType, AuditAction
from app.services.secops import db_sensors, sensors, state
from app.services.secops.db_sensors import DbReadings, apply_baseline, read_catalogs

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean")]
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


@pytest.fixture
def pg_url():
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")
    return url


@pytest.fixture
def dsn(pg_url):
    return pg_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest_asyncio.fixture
async def factory(pg_url):
    engine = create_async_engine(pg_url)
    yield async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )
    await engine.dispose()


@pytest_asyncio.fixture
async def reader_role(dsn):
    """A role with no `pg_read_all_stats`, as hosted runs: the lane's own role is a superuser."""
    role = f"secops_reader_{uuid.uuid4().hex[:12]}"
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE ROLE "{role}" NOLOGIN')
    try:
        yield role
    finally:
        await conn.execute(f'DROP ROLE "{role}"')
        await conn.close()


async def _discard(_chunk: bytes) -> None:
    return None


@asynccontextmanager
async def _copy_in_flight(dsn, *, application_name):
    """`pg_stat_progress_copy` lists only running copies, so a finished COPY proves nothing."""
    copier = await asyncpg.connect(dsn, server_settings={"application_name": application_name})
    watcher = await asyncpg.connect(dsn)
    pid = copier.get_server_pid()
    task = asyncio.create_task(
        copier.copy_from_query("SELECT pg_sleep(0.5) FROM generate_series(1, 20)", output=_discard)
    )
    try:
        for _ in range(100):
            if await watcher.fetchval(
                "SELECT count(*) FROM pg_stat_progress_copy WHERE pid = $1", pid
            ):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the copy never started")
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        copier.terminate()
        # The server only notices a gone client when it next writes, so a later test would
        # count this copy too.
        await watcher.fetchval("SELECT pg_terminate_backend($1)", pid)
        while await watcher.fetchval("SELECT count(*) FROM pg_stat_activity WHERE pid = $1", pid):
            await asyncio.sleep(0.05)
        await watcher.close()


@asynccontextmanager
async def _client(dsn, application_name):
    conn = await asyncpg.connect(dsn, server_settings={"application_name": application_name})
    try:
        yield conn
    finally:
        await conn.close()


async def _settle_stats(session) -> None:
    await session.commit()
    await session.execute(text("SELECT pg_stat_force_next_flush()"))
    await session.commit()
    await session.execute(text("SELECT pg_stat_clear_snapshot()"))


def _readings(decoy_live) -> DbReadings:
    return DbReadings(
        unsupported=False,
        activity_visible=True,
        copy_visible=True,
        stats_visible=True,
        unknown_apps=(),
        copy_out=0,
        role_hash="roles",
        decoy_scans=0,
        decoy_live=decoy_live,
        audit_deletes=0,
        audit_live=0,
    )


async def test_real_catalog_read(factory, dsn):
    async with _copy_in_flight(dsn, application_name="evil-tool"), factory() as session:
        readings = await read_catalogs(session, NOW)

    assert readings.unsupported is False
    assert readings.activity_visible is True
    assert readings.copy_visible is True
    assert readings.stats_visible is True
    assert "evil-tool" in readings.unknown_apps
    assert readings.copy_out == 1
    assert len(readings.role_hash) == 64
    if decoys() is not None:  # only an extension registers a decoy table
        assert readings.decoy_scans >= 0
        assert readings.decoy_live >= 0
    else:
        assert (readings.decoy_scans, readings.decoy_live) == (None, None)
    assert readings.audit_deletes >= 0
    assert readings.audit_live >= 0


async def test_rollup_name_is_allowed_on_a_real_connection(factory, dsn):
    async with _client(dsn, f"dm-rollup:{uuid.uuid4()}"), factory() as session:
        readings = await read_catalogs(session, NOW)

    assert not [name for name in readings.unknown_apps if name.startswith("dm-")]


async def test_migration_job_is_seen_on_a_real_connection(factory, dsn):
    async with _client(dsn, "dm-migrate"), factory() as session:
        readings = await read_catalogs(session, NOW)

    assert readings.migrating is True


async def test_unreadable_view_is_unsupported(factory, monkeypatch):
    monkeypatch.setattr(db_sensors, "_ROLES_SQL", "SELECT rolname FROM pg_no_such_view")
    monkeypatch.setattr(db_sensors, "_COPY_SQL", "SELECT usesysid FROM pg_no_such_view")

    async with factory() as session:
        readings = await read_catalogs(session, NOW)
        # A refused read must not abort the tick's transaction.
        await session.execute(text("SELECT 1"))
        await apply_baseline(session, readings, NOW)
        await session.commit()
        baseline = await state.read_baseline(session)

    assert readings.unsupported is False
    assert readings.role_hash is None
    assert readings.copy_visible is False
    assert readings.copy_out == 0
    assert readings.activity_visible is True
    assert readings.audit_deletes is not None
    states = sensors._database_states(baseline, NOW, tick_fresh=True)
    assert states["db_roles"] == "unsupported"
    assert states["db_copy"] == "unsupported"
    assert states["db_activity"] == "live"
    assert states["audit_deletes"] == "live"


async def test_every_view_unreadable_is_unsupported(factory, monkeypatch):
    for name in ("_ACTIVITY_SQL", "_COPY_SQL", "_ROLES_SQL", "_STATS_SQL"):
        monkeypatch.setattr(db_sensors, name, "SELECT 1 FROM pg_no_such_view")

    async with factory() as session:
        readings = await read_catalogs(session, NOW)

    assert readings.unsupported is True


async def test_hosted_limit_reported(factory, dsn, reader_role):
    async with _copy_in_flight(dsn, application_name="pg_dump"), factory() as session:
        privileged = await read_catalogs(session, NOW)
        await session.rollback()
        await session.execute(text(f'SET LOCAL ROLE "{reader_role}"'))
        limited = await read_catalogs(session, NOW)
        await session.rollback()

    assert privileged.copy_out == 1
    assert limited.copy_out == 0
    assert limited.copy_visible is True
    assert limited.stats_visible is False


async def test_unprivileged_reader_sees_another_roles_client(factory, dsn, reader_role):
    async with _client(dsn, "evil-tool"), factory() as session:
        await session.execute(text(f'SET LOCAL ROLE "{reader_role}"'))
        readings = await read_catalogs(session, NOW)
        await session.rollback()

    assert "evil-tool" in readings.unknown_apps
    # Auxiliary processes read as a NULL backend type with an empty name to this reader.
    assert "" not in readings.unknown_apps


async def test_real_truncate_is_unexplained(factory):
    # The lane's role owns audit_logs as the hosted app role does, and TRUNCATE moves no n_tup_del.
    start = NOW
    async with factory() as session:
        for _ in range(20):
            await record_audit(
                session,
                actor_type=ActorType.system,
                actor_id="secops-test",
                action=AuditAction.key_unwrap,
            )
        await _settle_stats(session)
        first = await read_catalogs(session, start)
        await apply_baseline(session, first, start)

        await session.execute(text("TRUNCATE audit_logs"))
        await _settle_stats(session)
        second = await read_catalogs(session, start)
        held = await apply_baseline(session, second, start + timedelta(minutes=1))
        await _settle_stats(session)
        third = await read_catalogs(session, start)
        fired = await apply_baseline(session, third, start + timedelta(minutes=2))
        await session.rollback()

    assert first.audit_live >= 20
    assert second.audit_deletes == first.audit_deletes
    assert second.audit_live == 0
    assert held.unexplained_deletes == 0
    assert held.stats_reset is False
    assert fired.unexplained_deletes >= 20
