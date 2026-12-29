"""Opt-in real-store security harness and fail-closed strict pytest lane.

Only DM_TEST_DATABASE_URL is accepted. No schema creation, URL logging or fallback
onto a developer/application database is permitted here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from tests.edition import HOSTED_ONLY, hosted, hosted_cases

T = TypeVar("T")

# pg_stat_activity.query keeps at most track_activity_query_size - 1 bytes (1023 by default).
PG_ACTIVITY_QUERY_MAX = 1023


def is_account_row_lock(query: str | None) -> bool:
    """Is ``query`` (a pg_stat_activity row) the account-row lock ``lock_credential_user`` takes,
    ``SELECT users.* FROM users WHERE users.id = $1 FOR NO KEY UPDATE``?

    The SELECT names every users column, so it can be longer than PostgreSQL keeps and the lock
    clause at its end is then cut off. Compare with the compiled statement instead: the text must
    be all of it, or exactly its first PG_ACTIVITY_QUERY_MAX bytes."""
    import uuid

    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import asyncpg

    from app.models.user import User

    expected = str(
        select(User)
        .where(User.id == uuid.uuid4())
        .with_for_update(key_share=True)
        .compile(dialect=asyncpg.dialect())
    )
    assert "FROM users" in expected and expected.endswith("FOR NO KEY UPDATE")
    if not query:
        return False
    if query == expected:
        return True
    return len(query.encode()) >= PG_ACTIVITY_QUERY_MAX and expected.startswith(query)


ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("pg_race", "foundation_redis")
# The one strict selection. The sharded lane's merge refuses evidence recorded under any other.
STRICT_SELECTION = "pg_race or foundation_redis or security_foundation or parser_runtime"
EVIDENCE_FORMAT = 1
# Security operations console: what only real Postgres and Redis can prove. These files carry `pg`
# alone, so `pytest_itemcollected` puts each node in the strict selection, which refuses its skip.
SECOPS_PG_NODES = frozenset(
    {
        "tests/test_secops_alerts_pg.py::test_a_lifted_mute_mac_survives_timestamptz",
        "tests/test_secops_alerts_pg.py::test_a_mute_mac_survives_timestamptz",
        "tests/test_secops_alerts_pg.py::test_many_racing_sessions_leave_one_row",
        "tests/test_secops_alerts_pg.py::test_mute_sweeps_and_promotion_run_on_postgres",
        "tests/test_secops_alerts_pg.py::test_partial_unique_index_serialises_concurrent_fires",
        "tests/test_secops_api_pg.py::test_block_create_through_the_route",
        "tests/test_secops_api_pg.py::test_racing_block_creates_leave_one_row",
        "tests/test_secops_api_pg.py::test_racing_resolves_land_once",
        "tests/test_secops_api_pg.py::test_racing_revokes_land_once",
        "tests/test_secops_api_pg.py::test_real_redis_replicas_share_one_dead_man_mail",
        "tests/test_secops_api_pg.py::test_replicas_racing_the_first_dead_man_row",
        "tests/test_secops_api_pg.py::test_resolve_stays_open_during_a_rollback",
        "tests/test_secops_api_pg.py::test_secure_account_through_the_route",
        "tests/test_secops_api_pg.py::test_settle_writes_each_severity_and_leaves_a_rise_pending",
        "tests/test_secops_api_pg.py::test_transition_through_the_route",
        "tests/test_secops_db_sensors_pg.py::test_every_view_unreadable_is_unsupported",
        "tests/test_secops_db_sensors_pg.py::test_hosted_limit_reported",
        "tests/test_secops_db_sensors_pg.py::test_migration_job_is_seen_on_a_real_connection",
        "tests/test_secops_db_sensors_pg.py::test_real_catalog_read",
        "tests/test_secops_db_sensors_pg.py::test_real_truncate_is_unexplained",
        "tests/test_secops_db_sensors_pg.py::test_rollup_name_is_allowed_on_a_real_connection",
        "tests/test_secops_db_sensors_pg.py::test_unprivileged_reader_sees_another_roles_client",
        "tests/test_secops_db_sensors_pg.py::test_unreadable_view_is_unsupported",
        "tests/test_secops_engine.py::test_statement_timeout_per_rule",
        "tests/test_secops_flusher_pg.py::test_a_held_row_times_out_and_requeues",
        "tests/test_secops_flusher_pg.py::test_a_host_that_goes_silent_cannot_hold_a_cli_exit",
        "tests/test_secops_flusher_pg.py::test_a_host_that_goes_silent_cannot_hold_shutdown",
        "tests/test_secops_flusher_pg.py::"
        "test_a_host_that_goes_silent_cannot_hold_the_flush[app-engine-ping]",
        "tests/test_secops_flusher_pg.py::"
        "test_a_host_that_goes_silent_cannot_hold_the_flush[mid-transaction]",
        "tests/test_secops_flusher_pg.py::"
        "test_a_host_that_goes_silent_mid_write_cannot_hold_the_flush[COMMIT]",
        "tests/test_secops_flusher_pg.py::"
        "test_a_host_that_goes_silent_mid_write_cannot_hold_the_flush[INSERT]",
        "tests/test_secops_flusher_pg.py::"
        "test_a_host_that_goes_silent_mid_write_cannot_hold_the_flush[SET LOCAL]",
        "tests/test_secops_flusher_pg.py::test_concurrent_flushers_do_not_deadlock",
        "tests/test_secops_flusher_pg.py::test_statement_timeout_set_local",
        "tests/test_secops_flusher_pg.py::test_sync_flush_writes_through_its_own_engine",
        "tests/test_secops_kms_tripwires_pg.py::"
        "test_a_killed_tick_redelivers_onto_one_alert_on_postgres",
        "tests/test_secops_kms_tripwires_pg.py::"
        "test_a_repeat_landing_in_the_same_bucket_conflicts_on_postgres",
        "tests/test_secops_kms_tripwires_pg.py::test_racing_replicas_on_no_row_take_a_delta_once",
        "tests/test_secops_prune_pg.py::test_a_batch_takes_the_oldest_rows_first",
        "tests/test_secops_prune_pg.py::test_a_reopen_that_raced_the_clear_keeps_its_identity",
        "tests/test_secops_prune_pg.py::test_a_reopen_that_raced_the_delete_survives_it",
        "tests/test_secops_prune_pg.py::test_prune_uses_the_primary_key_order",
        "tests/test_secops_queries.py::test_read_models_and_posture_on_postgres",
        "tests/test_secops_rediscovery_pg.py::test_a_rollup_wider_than_one_statement_can_bind",
        "tests/test_secops_rediscovery_pg.py::test_plan_uses_the_action_index",
        "tests/test_secops_rediscovery_pg.py::test_rollup_and_sweep_on_postgres",
        "tests/test_secops_rediscovery_pg.py::test_round_trip_with_native_enums",
        "tests/test_secops_response_pg.py::test_concurrent_secure_and_signin[secure]",
        "tests/test_secops_response_pg.py::test_concurrent_secure_and_signin[signin]",
        "tests/test_secops_response_pg.py::test_email_link_in_flight_finds_no_challenge",
        "tests/test_secops_response_pg.py::test_free_race_ends_with_no_live_session",
        "tests/test_secops_response_pg.py::test_the_lock_is_for_update_against_a_key_share_holder",
        "tests/test_secops_rules_database_pg.py::test_audit_delete_fires_insider_tamper_input",
        "tests/test_secops_rules_database_pg.py::test_prune_spanning_two_ticks_stays_quiet",
        "tests/test_secops_rules_database_pg.py::test_rolled_back_prune_batch_stays_quiet",
        "tests/test_secops_rules_database_pg.py::test_truncate_reaches_audit_tamper",
        "tests/test_secops_alerts_pg.py::test_two_stale_drawers_merge_their_recorded_lists",
        "tests/test_secops_flusher_pg.py::"
        "test_a_real_sketch_lives_by_its_day_and_a_read_unions_eight",
        "tests/test_secops_flusher_pg.py::"
        "test_a_tor_row_shares_no_transaction_or_neighbour_with_a_sign_in",
        "tests/test_secops_queries.py::test_a_reopened_alert_lists_its_evidence_on_postgres",
        "tests/test_secops_queries.py::"
        "test_wide_console_reads_carry_a_statement_timeout_on_postgres",
        "tests/test_secops_response_pg.py::test_a_first_plant_racing_the_secure_is_still_ended",
        "tests/test_secops_response_pg.py::test_an_emergency_link_released_while_the_account_is_secured_is_ended",
        "tests/test_secops_response_pg.py::test_an_emergency_grant_created_while_the_account_is_secured_is_ended",
        "tests/test_secops_response_pg.py::test_an_emergency_request_made_while_the_account_is_secured_is_cancelled",
        "tests/test_secops_response_pg.py::test_a_release_to_another_admin_during_the_cancel_loses_its_link",
        "tests/test_secops_response_pg.py::"
        "test_emergency_access_changed_while_the_account_is_secured_is_listed",
        "tests/test_secops_response_pg.py::test_a_waiting_delete_checks_the_session_and_the_role_again[session]",
        "tests/test_secops_response_pg.py::test_a_waiting_delete_checks_the_session_and_the_role_again[role]",
        "tests/test_secops_response_pg.py::test_planted_access_ends_on_postgres",
        "tests/test_secops_response_pg.py::"
        "test_planted_access_waits_on_the_family_lock_with_the_user_row_free",
        "tests/test_secops_alerts_pg.py::test_a_reopen_beside_a_newer_fire_answers_409_on_postgres",
        "tests/test_secops_alerts_pg.py::test_racing_mute_ends_land_once",
        "tests/test_secops_api_pg.py::test_racing_lifts_land_once",
        "tests/test_secops_audit_rules.py::test_the_signal_scan_uses_its_partial_index",
        "tests/test_secops_kms_tripwires_pg.py::test_a_settle_racing_an_overlapping_reading_keeps_its_delta",
    }
)
REQUIRED_MIGRATION_NODES = frozenset(
    {
        # The core baseline on the separate migration database.
        "tests/test_core_baseline_pg.py::test_migrate_builds_an_empty_database_to_every_head",
        *SECOPS_PG_NODES,
    }
)
# Restore/replay fence: every instance must produce a passed call report.
REQUIRED_REPLAY_NODES = frozenset(
    {
        "tests/test_restore_replay.py::test_concurrent_sqlite_recovery_is_refused",
        "tests/test_restore_replay.py::test_online_sqlite_recovery_is_refused[cli_restore]",
        "tests/test_restore_replay.py::test_online_sqlite_recovery_is_refused[worker_startup]",
        "tests/test_restore_replay_pg.py::test_restore_lock_modes_conflict_only_as_intended",
        "tests/test_restore_replay_pg.py::test_two_restore_coordinators_serialize",
        "tests/test_restore_replay_pg.py::test_restore_excludes_serving_operation[True]",
        "tests/test_restore_replay_pg.py::test_restore_excludes_serving_operation[False]",
        "tests/test_restore_replay_pg.py::test_commit_reacquires_shared_gate_and_rechecks",
        "tests/test_restore_replay_pg.py::test_exclusive_control_slot_is_one_and_released_on_refusal",
        "tests/test_restore_replay_pg.py::"
        "test_working_pool_exhaustion_returns_typed_busy_and_releases_control",
        # Liveness, SIGKILL/restart (B), commit gap (C), side session, readiness.
        "tests/test_restore_replay_pg.py::test_exclusive_wait_is_bounded_and_retried",
        "tests/test_restore_replay_pg.py::"
        "test_sigkill_after_restore_commit_cannot_serve_before_replay",
        "tests/test_restore_replay_pg.py::test_commit_gap_restore_is_refused_at_the_next_dispatch[http]",
        "tests/test_restore_replay_pg.py::"
        "test_commit_gap_restore_is_refused_at_the_next_dispatch[worker]",
        "tests/test_restore_replay_pg.py::test_portable_side_session_is_fenced_after_the_outer_commit",
        "tests/test_restore_replay_pg.py::test_readyz_postgres_branch[ready]",
        "tests/test_restore_replay_pg.py::test_readyz_postgres_branch[exclusive_held]",
        "tests/test_restore_replay_pg.py::test_readyz_postgres_branch[pending]",
        *(
            "tests/test_restore_replay_pg.py::test_restore_lock_does_not_interfere_with_existing_keys"
            f"[{restore_first}-{mode}-{existing}]"
            for restore_first in ("True", "False")
            for mode in ("shared", "exclusive")
            for existing in (
                "bootstrap_pair",
                "cost",
                "email",
                "family_crypto",
                "invitation",
                "migration",
                "packed_bigint",
            )
        ),
    }
)


# Required nodes that test hosted code are named in the private hosted test cases, and join only
# when the hosted extension is loaded.
if (_hosted := hosted_cases("pg_race_cases")) is not None:
    SECOPS_PG_NODES |= _hosted.SECOPS_PG_NODES
    REQUIRED_MIGRATION_NODES |= _hosted.SECOPS_PG_NODES
    REQUIRED_REPLAY_NODES |= _hosted.REQUIRED_REPLAY_NODES


def _required_nodes() -> frozenset[str]:
    # Read at call time: the harness's own mutation tests replace either set.
    return REQUIRED_MIGRATION_NODES | REQUIRED_REPLAY_NODES


def validate_migration_url(value: str | None) -> URL:
    try:
        url = validate_database_url(value)

        def identity(u):
            return ((u.host or "").lower(), u.port or 5432, u.database)

        for key in ("DM_TEST_DATABASE_URL", "DM_DATABASE_URL"):
            if os.environ.get(key) and identity(url) == identity(make_url(os.environ[key])):
                raise ValueError
        return url
    except Exception:
        raise ValueError(
            "Migration proof requires a separate explicit disposable PostgreSQL URL"
        ) from None


async def probe_migration_store(url: URL) -> None:
    async def identity(target: URL):
        engine = create_async_engine(target.set(drivername="postgresql+asyncpg"))
        try:
            async with engine.connect() as connection:
                return (
                    await connection.execute(
                        text(
                            "SELECT current_database(), system_identifier::text FROM pg_control_system()"
                        )
                    )
                ).one()
        finally:
            await engine.dispose()

    async with asyncio.timeout(10):
        migration = await identity(url)
        if migration[0] != url.database:
            raise ValueError("Migration proof requires a separate disposable database")
        for key in ("DM_TEST_DATABASE_URL", "DM_DATABASE_URL"):
            value = os.environ.get(key)
            if value and make_url(value).drivername.startswith("postgresql"):
                if await identity(make_url(value)) == migration:
                    raise ValueError("Migration proof requires a separate disposable database")


def validate_database_url(value: str | None) -> URL:
    try:
        url = make_url(value or "")
        if url.drivername != "postgresql+asyncpg" or not url.host or not url.database:
            raise ValueError
        _ = url.port
        return url
    except Exception:
        raise ValueError(
            "An explicit disposable DM_TEST_DATABASE_URL with postgresql+asyncpg is required"
        ) from None


def validate_redis_url(value: str | None) -> str:
    try:
        parsed = urlsplit(value or "")
        if parsed.scheme not in ("redis", "rediss") or not parsed.hostname:
            raise ValueError
        _ = parsed.port
        return value
    except Exception:
        raise ValueError("An explicit disposable DM_TEST_REDIS_URL is required") from None


def current_heads() -> set[str]:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return set(ScriptDirectory.from_config(config).get_heads())


async def assert_migrated(engine: AsyncEngine, *, heads: set[str] | None = None) -> None:
    try:
        async with engine.connect() as connection:
            revisions = set(
                (
                    await connection.execute(text("SELECT version_num FROM alembic_version"))
                ).scalars()
            )
        if revisions != (current_heads() if heads is None else heads):
            raise ValueError("heads differ")
    except Exception:
        raise ValueError(
            "Security foundation PostgreSQL must be reachable and migrated to all worktree heads"
        ) from None


async def probe_stores(pg_url: URL, redis_url: str) -> None:
    from redis.asyncio import Redis

    engine = create_async_engine(pg_url, pool_size=4, max_overflow=0)
    try:
        async with asyncio.timeout(60):
            await assert_migrated(engine)
            async with Redis.from_url(redis_url) as redis:
                await redis.ping()
    finally:
        await engine.dispose()


@dataclass
class Checkpoint:
    start: asyncio.Event = field(default_factory=asyncio.Event)
    arrived: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def pause(self) -> None:
        await self.start.wait()
        self.arrived.set()
        await self.release.wait()


@dataclass(frozen=True)
class RaceParticipant:
    session: AsyncSession
    pid: int


class PgRaceHarness:
    def __init__(self, engine: AsyncEngine, *, watchdog_seconds: float = 15) -> None:
        self.engine = engine
        self.watchdog_seconds = watchdog_seconds
        self._checkpoints: dict[str, Checkpoint] = {}
        self._tasks: list[asyncio.Task] = []
        self._sessions: set[AsyncSession] = set()

    def checkpoint(self, name: str) -> Checkpoint:
        return self._checkpoints.setdefault(name, Checkpoint())

    @asynccontextmanager
    async def participant(self, name: str):
        # Explicit checkout ensures sessions cannot share a backend while racing.
        async with self.engine.connect() as connection:
            async with AsyncSession(bind=connection, expire_on_commit=False) as session:
                self._sessions.add(session)
                try:
                    pid = await session.scalar(text("SELECT pg_backend_pid()"))
                    yield RaceParticipant(session, pid)
                finally:
                    try:
                        await session.rollback()
                    finally:
                        self._sessions.discard(session)

    @asynccontextmanager
    async def observer(self):
        # A fresh connection/session for each observation, outside participant snapshots.
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            try:
                yield session
            finally:
                await session.rollback()

    async def assert_blocked(
        self, waiter_pid: int | Callable[[], int], holder_pid: int | Callable[[], int]
    ) -> None:
        """A callable pid is re-read on every poll, for a participant whose request may move to
        another pooled backend between statements (it ends a transaction mid-request)."""

        def current(pid: int | Callable[[], int]) -> int:
            return pid() if callable(pid) else pid

        async with asyncio.timeout(self.watchdog_seconds):
            async with self.observer() as session:
                while True:
                    if any(
                        task.done() for task in self._tasks if task is not asyncio.current_task()
                    ):
                        raise AssertionError(
                            "A race participant finished before the expected blocking edge"
                        )
                    blocked_by = await session.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": current(waiter_pid)}
                    )
                    if current(holder_pid) in blocked_by:
                        return
                    await asyncio.sleep(0)

    async def run(self, *participants: Callable[[], Awaitable[T]]) -> tuple[T, ...]:
        tasks = [asyncio.create_task(participant()) for participant in participants]
        self._tasks = tasks
        try:
            try:
                async with asyncio.timeout(self.watchdog_seconds):
                    return tuple(await asyncio.gather(*tasks))
            except TimeoutError:
                await self._print_lock_graph()
                raise
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks = []

    async def _print_lock_graph(self) -> None:
        """Test-only: who waited on whom when the watchdog fired, while the participants still run.

        Some runs had one or two watchdog TimeoutErrors, each in a different test. Prints
        backend states, wait events, blocking PIDs and the statement's first 80 characters (asyncpg
        sends $n placeholders, never values).
        """
        try:
            async with asyncio.timeout(5):
                async with self.observer() as session:
                    rows = await session.execute(
                        text(
                            "SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid),"
                            " left(regexp_replace(query, '\\s+', ' ', 'g'), 80)"
                            " FROM pg_stat_activity"
                            " WHERE datname = current_database() AND pid <> pg_backend_pid()"
                        )
                    )
                    for row in rows:
                        print("[pg-race-watchdog]", *row)
        except Exception as exc:  # noqa: BLE001 -- a diagnostic must never mask the TimeoutError
            print("[pg-race-watchdog] lock graph unavailable:", type(exc).__name__)


@pytest_asyncio.fixture(autouse=True)
async def isolate_restore_replay_markers(request):
    """One test's committed restore must not fence every later test on the shared database.

    The serving fence refuses ALL sessions while ANY restore marker is incomplete, and
    the PG lane keeps one additive database for the whole run. A test that commits a restore
    without calling ``replay_restored()`` therefore turned every later test into
    ``restore_replay_pending`` (503). After a real-PG test, drop only the markers it left
    incomplete; markers that predate it, and complete ones, are untouched.
    """
    if not {"pg_race", "pg_client"} & set(request.fixturenames):
        yield
        return
    value = os.environ.get("DM_TEST_DATABASE_URL")
    if value is None:
        yield
        return
    from sqlalchemy import delete, select

    from app.models.restore_replay import INCOMPLETE_SQL, RestoreReplay

    engine = create_async_engine(validate_database_url(value), poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            before = list(
                await connection.scalars(
                    select(RestoreReplay.target_family_id).where(text(INCOMPLETE_SQL))
                )
            )
        yield
        async with engine.begin() as connection:
            await connection.execute(
                delete(RestoreReplay).where(
                    text(INCOMPLETE_SQL), RestoreReplay.target_family_id.not_in(before)
                )
            )
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def pg_race(memory_auth_policy):
    value = os.environ.get("DM_TEST_DATABASE_URL")
    if value is None:
        pytest.skip("Disposable PostgreSQL not supplied (DM_TEST_DATABASE_URL)")
    try:
        url = validate_database_url(value)
    except ValueError as exc:
        pytest.fail(str(exc), pytrace=False)
    engine = create_async_engine(url, pool_size=4, max_overflow=0)
    try:
        try:
            async with asyncio.timeout(60):
                await assert_migrated(engine)
        except Exception:
            pytest.fail(
                "Security foundation PostgreSQL is unavailable or not at all worktree heads",
                pytrace=False,
            )
        yield PgRaceHarness(engine)
    finally:
        await engine.dispose()


@dataclass
class _StrictState:
    selected: set[str] = field(default_factory=set)
    migration_calls: set[str] = field(default_factory=set)
    bad: set[str] = field(default_factory=set)
    evidence: Any = None
    monkeypatch: Any = None
    optional_prerequisites: dict[str, str] = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    # Sharded mode (--security-shard=K/N): this process runs 1/N of the selection and writes
    # evidence for tests/security_foundation_merge.py, which makes the whole-selection checks.
    shard: tuple[int, int] | None = None
    evidence_out: Path | None = None
    full_ids: list[str] = field(default_factory=list)
    shard_ids: list[str] = field(default_factory=list)
    group_nodes: dict = field(default_factory=dict)
    markexpr: str = ""
    keyword: str = ""


_state: _StrictState | None = None
_SHARD = re.compile(r"([1-9][0-9]{0,2})/([1-9][0-9]{0,2})")


def selection_digest(node_ids) -> str:
    """Order-free digest of a full selection (sorted, newline-joined node ids)."""
    return hashlib.sha256("\n".join(sorted(node_ids)).encode()).hexdigest()


def pytest_addoption(parser):
    parser.addoption(
        "--require-security-foundation",
        action="store_true",
        default=False,
        help="Require migrated disposable PG/Redis, both marker groups and zero nonpasses",
    )
    parser.addoption(
        "--security-shard",
        default=None,
        metavar="K/N",
        help="Run shard K of N (1-based, round-robin over the collected order); needs "
        "--security-evidence-out. Whole-selection checks move to security_foundation_merge.",
    )
    parser.addoption(
        "--security-evidence-out",
        default=None,
        metavar="PATH",
        help="Write this shard's evidence JSON here (only with --security-shard)",
    )


def pytest_configure(config):
    global _state
    _state = _StrictState() if config.getoption("--require-security-foundation") else None
    shard, out = config.getoption("--security-shard"), config.getoption("--security-evidence-out")
    if (shard is not None or out is not None) and _state is None:
        raise pytest.UsageError("--security-shard needs --require-security-foundation")
    if _state is not None:
        if (shard is None) != (out is None):
            raise pytest.UsageError("--security-shard and --security-evidence-out go together")
        if shard is not None:
            match = _SHARD.fullmatch(shard)
            if not match or int(match[1]) > int(match[2]):
                raise pytest.UsageError("--security-shard must be K/N with 1 <= K <= N")
            _state.shard, _state.evidence_out = (int(match[1]), int(match[2])), Path(out)
        try:
            validate_database_url(os.environ.get("DM_TEST_DATABASE_URL"))
            validate_migration_url(os.environ.get("DM_TEST_MIGRATION_DATABASE_URL"))
            validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from None
        from tests.route_policy_evidence import AdmissionEvidence

        _state.monkeypatch = pytest.MonkeyPatch()
        _state.evidence = AdmissionEvidence()
        _state.evidence.install(_state.monkeypatch)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    from tests.route_policy_evidence import regression_node

    token = regression_node.set(item.nodeid)
    try:
        return (yield)
    finally:
        regression_node.reset(token)


@dataclass(frozen=True)
class PolicyInputs:
    service: str
    observed: Any
    policies: Any
    budgets: Any
    baseline: Any
    debt: Any


_INVENTORY_CHILD = (
    "import asyncio, pickle, sys\n"
    "from app.main import create_app\n"
    "from scripts.generate_route_policy import started_inventory\n"
    "rows = asyncio.run(started_inventory(create_app()))\n"
    "open(sys.argv[1], 'wb').write(pickle.dumps(rows))\n"
)


def _real_startup_inventory():
    """The API's route inventory after REAL startup, taken in a clean interpreter.

    Real startup runs the production guards against this lane's database. In this process
    that is unreliable by the end of a 5,000-test run: pools opened on finished tests' event
    loops die with ``InterfaceError``. A child process has no such history."""
    import pickle
    import subprocess
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "inventory.pickle"
        subprocess.run(  # noqa: S603 -- fixed interpreter and literal source
            [sys.executable, "-c", _INVENTORY_CHILD, str(target)],
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": os.pathsep.join([str(ROOT), os.environ.get("PYTHONPATH", "")]),
            },
            check=True,
            capture_output=True,
            timeout=900,
        )
        # Written by the child just above, in a private temporary directory.
        return pickle.loads(target.read_bytes())  # noqa: S301


def _policy_inputs():
    from app.config import get_settings
    from parser_runner.main import create_app as broker_app
    from scripts.generate_route_policy import load_inputs, started_inventory
    from scripts.limiter_policy import limiter_registry
    from scripts.parser_runner_policy import policy_inputs
    from tests.parser_runner_helpers import InventoryRefusalRuntime

    # The core seals merged with each extension's own (ADR-0063).
    policies, _, baseline, debt, _ = load_inputs()
    yield PolicyInputs(
        "api",
        _real_startup_inventory(),
        policies,
        limiter_registry(get_settings()),
        baseline,
        debt,
    )
    policies, budgets = policy_inputs()
    yield PolicyInputs(
        "parser-runner",
        asyncio.run(started_inventory(broker_app(runtime=InventoryRefusalRuntime()))),
        policies,
        budgets,
        {},
        {},
    )


def pytest_sessionstart(session):
    if _state is not None:
        try:
            asyncio.run(
                probe_migration_store(
                    validate_migration_url(os.environ.get("DM_TEST_MIGRATION_DATABASE_URL"))
                )
            )
            asyncio.run(
                probe_stores(
                    validate_database_url(os.environ.get("DM_TEST_DATABASE_URL")),
                    validate_redis_url(os.environ.get("DM_TEST_REDIS_URL")),
                )
            )
        except Exception:
            raise pytest.UsageError(
                "Security foundation store probe failed: require reachable Redis, separate migration PostgreSQL and application PostgreSQL at all worktree heads"
            ) from None


def pytest_itemcollected(item):
    if item.nodeid in SECOPS_PG_NODES:
        item.add_marker("security_foundation")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Keep item i of the FINAL selection (after -m, -k and --deselect) iff i % N == K - 1."""
    if _state is None or _state.shard is None:
        return
    k, n = _state.shard
    _state.markexpr = config.option.markexpr or ""
    _state.keyword = config.option.keyword or ""
    _state.full_ids = [item.nodeid for item in items]
    kept = [item for position, item in enumerate(items) if position % n == k - 1]
    dropped = [item for position, item in enumerate(items) if position % n != k - 1]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept


def pytest_collection_finish(session):
    if _state is not None:
        counts = {group: 0 for group in GROUPS}
        _state.group_nodes = {group: [] for group in GROUPS}
        for item in session.items:
            if item.get_closest_marker("security_foundation"):
                _state.selected.add(item.nodeid)
            for group in GROUPS:
                if item.get_closest_marker(group):
                    counts[group] += 1
                    _state.group_nodes[group].append(item.nodeid)
                    _state.selected.add(item.nodeid)
        _state.counts = counts
        _state.shard_ids = [item.nodeid for item in session.items]
        if _state.shard is not None:
            return  # A shard holds 1/N of the selection: the merge makes these whole-run checks.
        if not _required_nodes() <= _state.selected:
            raise pytest.UsageError("Security foundation requires every migration proof node")
        if not all(counts.values()):
            raise pytest.UsageError(
                "Security foundation requires selected tests in both pg_race and foundation_redis"
            )


def pytest_collectreport(report):
    if _state is not None and not report.passed:
        _state.bad.add(report.nodeid)


def pytest_runtest_logreport(report):
    if _state is not None:
        _state.evidence.report(report)
        if (
            report.nodeid in _required_nodes()
            and report.when == "call"
            and report.passed
            and not hasattr(report, "wasxfail")
        ):
            _state.migration_calls.add(report.nodeid)
    if _state is not None and report.nodeid in _state.selected:
        from tests.restore_prerequisites import OPTIONAL_PREREQUISITE

        if (
            report.when == "setup"
            and report.skipped
            and not hasattr(report, "wasxfail")
            and OPTIONAL_PREREQUISITE in dict(report.user_properties)
        ):
            _state.optional_prerequisites[report.nodeid] = dict(report.user_properties)[
                OPTIONAL_PREREQUISITE
            ]
            return
        # A hosted case run on the core alone is not part of that edition's selection.
        if (
            report.when == "setup"
            and report.skipped
            and not hasattr(report, "wasxfail")
            and not hosted()
            and HOSTED_ONLY in str(report.longrepr)
        ):
            _state.optional_prerequisites[report.nodeid] = HOSTED_ONLY
            return
        if not report.passed or hasattr(report, "wasxfail"):
            _state.bad.add(report.nodeid)


def _required_file_regressions():
    from tests.file_egress_inventory import REQUIRED_FILE_REGRESSIONS

    return REQUIRED_FILE_REGRESSIONS


def validate_session(evidence, migration_calls, fail) -> set[str]:
    """The session-end checks over ALL tests, shared by the single run and the shard merge.

    ``fail(line)`` is called once per failure line. Returns the names to add to ``bad``.
    """
    from scripts.route_policy import validate_policies

    bad: set[str] = set()
    try:
        from tests.file_egress_inventory import missing_file_regressions

        for node in sorted(missing_file_regressions(evidence, _required_file_regressions())):
            bad.add(node)
            fail(f"missing-regression-evidence: {node}")
        for inputs in _policy_inputs():
            violations = validate_policies(
                inputs.observed,
                inputs.policies,
                budgets=inputs.budgets,
                baseline=inputs.baseline,
                debt=inputs.debt,
                admission_evidence=evidence.passed(service=inputs.service),
            )
            for violation in violations:
                bad.add(
                    f"{inputs.service}: {violation.operation.method} {violation.operation.path}"
                )
                fail(
                    f"{inputs.service}: {violation.code}: {violation.operation.method} {violation.operation.path}: {violation.reason}"
                )
        for site in sorted(evidence.violations):
            bad.add(site)
            fail(f"unreviewed_admission_observer: {site}")
    except Exception as exc:
        bad.add("policy_inventory_load_failure")
        fail("policy_inventory_load_failure: " + type(exc).__name__)
    for node in sorted(_required_nodes() - migration_calls):
        bad.add(node)
        fail(f"missing-required-node-call: {node}")
    return bad


def _shard_evidence() -> dict:
    """This shard's whole contribution, strings only and sorted, for the merge."""
    from tests import parser_runtime_support

    evidence = _state.evidence
    k, n = _state.shard
    return {
        "format": EVIDENCE_FORMAT,
        "shard": k,
        "total": n,
        "selection": _state.markexpr,
        "keyword": _state.keyword,
        "require_parser_runtime": bool(parser_runtime_support.required),
        "full_digest": selection_digest(_state.full_ids),
        "full_count": len(_state.full_ids),
        "shard_nodes": sorted(_state.shard_ids),
        "selected": sorted(_state.selected),
        "bad": sorted(_state.bad),
        "migration_calls": sorted(_state.migration_calls),
        "optional_prerequisites": dict(sorted(_state.optional_prerequisites.items())),
        "counts": dict(_state.counts),
        "groups": {group: sorted(nodes) for group, nodes in _state.group_nodes.items()},
        "evidence": {
            "observations": {
                node: sorted(
                    [service, limiter, operation.method, operation.path]
                    for service, limiter, operation in observed
                )
                for node, observed in sorted(evidence.observations.items())
            },
            "phases": {node: sorted(phases) for node, phases in sorted(evidence.phases.items())},
            "bad": sorted(evidence.bad),
            "violations": sorted(evidence.violations),
        },
        "parser_runtime": {
            "selected": sorted(parser_runtime_support.selected),
            "nonpasses": sorted(parser_runtime_support.nonpasses),
        },
    }


def pytest_sessionfinish(session, exitstatus):
    if _state is None:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")

    def write(line):
        if reporter:
            reporter.write_line(line)

    for node, reason in sorted(_state.optional_prerequisites.items()):
        write(f"Optional owner acceptance skipped: {node}: {reason}")
    try:
        if _state.shard is None:
            _state.bad |= validate_session(_state.evidence, _state.migration_calls, write)
    finally:
        _state.monkeypatch.undo()
    write(
        "Security foundation groups: "
        + ", ".join(f"{key}={value}" for key, value in _state.counts.items())
    )
    if _state.shard is not None:
        try:
            _state.evidence_out.parent.mkdir(parents=True, exist_ok=True)
            _state.evidence_out.write_text(json.dumps(_shard_evidence(), indent=1, sort_keys=True))
            write(
                f"Security foundation shard {_state.shard[0]}/{_state.shard[1]}: evidence written"
            )
        except Exception as exc:
            _state.bad.add("shard_evidence_write_failure")
            write("shard_evidence_write_failure: " + type(exc).__name__)
    if _state.bad:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        write("Security foundation refuses skipped, xfailed or non-passing security results")
