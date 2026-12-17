"""Moves collected signals into `secops_events`. Bounded, so an outage never queues requests."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Coroutine
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.sql.dml import Insert

from app import db
from app.config import get_settings
from app.extensions import decoys as extension_decoys
from app.models.secops import SecopsEvent
from app.services.secops import blocks, collector, feeds
from app.services.secops.collector import ActiveNote, PendingEvent
from app.services.secops.constants import (
    BLOCK_REFRESH_S,
    FEED_RELOAD_S,
    FLUSH_CHECKOUT_TIMEOUT_S,
    FLUSH_CHUNK_ROWS,
    FLUSH_INTERVAL_S,
    FLUSH_LOCK_TIMEOUT_MS,
    FLUSH_MAX_BACKOFF_S,
    FLUSH_STATEMENT_TIMEOUT_MS,
    FLUSHER_KEEPALIVE_S,
    HLL_TTL_S,
)
from app.services.secops.signals import SignalKind

logger = logging.getLogger(__name__)

SYNC_FLUSH_TIMEOUT_S = 5.0
_RECANCEL_S = 1.0
# A chore shares the flusher's loop, so a silent database must not cost it the flush after.
CHORE_DEADLINE_S = float(FLUSH_INTERVAL_S)
_chores_ran: dict[str, float] = {}
_HLL_KINDS = frozenset({SignalKind.LOGIN_SUCCESS.value, SignalKind.SESSION_NETWORK_CHANGE.value})
_DAY = timedelta(days=1)
_SKETCH_DAYS = HLL_TTL_S // 86400
_LIMITS = (
    # nosemgrep: avoid-sqlalchemy-text -- an integer constant; SET cannot take a bound parameter
    text(f"SET LOCAL statement_timeout = {FLUSH_STATEMENT_TIMEOUT_MS}"),
    # nosemgrep: avoid-sqlalchemy-text -- an integer constant; SET cannot take a bound parameter
    text(f"SET LOCAL lock_timeout = {FLUSH_LOCK_TIMEOUT_MS}"),
)


def _log_failure(what: str, exc: Exception) -> None:
    # The class name only: a driver error's text carries the statement's bound parameters.
    logger.warning("secops %s failed: %s", what, type(exc).__name__)


def _upsert(rows: list[PendingEvent], dialect: str) -> Insert:
    sqlite = dialect == "sqlite"
    stmt = (sqlite_insert if sqlite else pg_insert)(SecopsEvent).values(
        [asdict(row) for row in rows]
    )
    earliest, latest = (func.min, func.max) if sqlite else (func.least, func.greatest)
    return stmt.on_conflict_do_update(
        index_elements=[SecopsEvent.bucket, SecopsEvent.dedupe_key],
        set_={
            "count": SecopsEvent.count + stmt.excluded["count"],
            "first_seen_at": earliest(SecopsEvent.first_seen_at, stmt.excluded["first_seen_at"]),
            "last_seen_at": latest(SecopsEvent.last_seen_at, stmt.excluded["last_seen_at"]),
        },
    )


def _write_deadline(rows: int) -> float:
    # statement_timeout needs a server that answers. One more statement's worth is for the commit.
    statements = math.ceil(rows / FLUSH_CHUNK_ROWS) + 1
    return FLUSH_CHECKOUT_TIMEOUT_S + statements * FLUSH_STATEMENT_TIMEOUT_MS / 1000


async def _write(rows: list[PendingEvent], session_factory: Any) -> int:
    # Every flusher locks keys in this one order, so two of them can only ever queue.
    ordered = sorted(rows, key=lambda row: (row.bucket, row.dedupe_key))
    async with session_factory() as session:
        connection = await asyncio.wait_for(session.connection(), FLUSH_CHECKOUT_TIMEOUT_S)
        dialect = connection.dialect.name
        if dialect == "postgresql":
            for limit in _LIMITS:
                await session.execute(limit)
        for start in range(0, len(ordered), FLUSH_CHUNK_ROWS):
            await session.execute(_upsert(ordered[start : start + FLUSH_CHUNK_ROWS], dialect))
        await session.commit()
    return len(ordered)


def _cancel_until_done(task: asyncio.Task[Any]) -> None:
    # A silent host needs more than one: asyncpg's close waits, with no bound, on the cancel
    # request it sent there. The pending timer is also what keeps the task referenced.
    if not task.done():
        task.cancel()
        asyncio.get_running_loop().call_later(_RECANCEL_S, _cancel_until_done, task)


def _mark_retrieved(task: asyncio.Task[Any]) -> None:
    # asyncio would otherwise log an abandoned write's error, bound parameters included.
    if not task.cancelled():
        task.exception()


async def within_deadline[T](work: Coroutine[Any, Any, T], deadline: float) -> T:
    # Its own task, because wait_for awaits the cleanup of what it cancels, and that can hang.
    task = asyncio.create_task(work)
    task.add_done_callback(_mark_retrieved)
    try:
        await asyncio.wait({task}, timeout=deadline)
    finally:
        if not task.done():
            _cancel_until_done(task)
    if not task.done():
        raise TimeoutError
    return task.result()


async def _write_within_deadline(rows: list[PendingEvent], session_factory: Any) -> int:
    return await within_deadline(_write(rows, session_factory), _write_deadline(len(rows)))


def _now() -> datetime:
    return datetime.now(UTC)


def sketch_key(level: str, key: str, day: date) -> str:
    return f"secops:hll:{level}:{key}:{day:%Y%m%d}"


def sketch_keys(level: str, key: str, now: datetime) -> list[str]:
    """The day keys a read unions: today's and the 7 before it, the most a key can outlive."""
    return [sketch_key(level, key, (now - back * _DAY).date()) for back in range(_SKETCH_DAYS)]


async def _feed_hll(redis: Any, rows: list[PendingEvent], notes: list[ActiveNote]) -> None:
    if redis is None:
        return
    now = _now()
    midnight = datetime(now.year, now.month, now.day, tzinfo=UTC)
    # Fixed by the key's day, so a later write cannot extend it: an id lives at most 8 days.
    expires_at = int(midnight.timestamp()) + HLL_TTL_S
    observed: list[tuple[bytes | None, bytes | None, Any]] = [
        (note.network_hash, note.coarse_hash, note.user_id) for note in notes
    ]
    observed += [
        (row.network_hash, row.coarse_hash, row.user_id) for row in rows if row.kind in _HLL_KINDS
    ]
    members: dict[str, set[str]] = {}
    for network, coarse, user_id in observed:
        if user_id is None:
            continue
        for level, value in (("network", network), ("coarse", coarse)):
            if value is not None:
                key = sketch_key(level, value.hex(), now.date())
                members.setdefault(key, set()).add(str(user_id))
    if not members:
        return
    try:
        # One transaction, so no key is ever left without its expiry.
        pipeline = redis.pipeline(transaction=True)
        for key, users in members.items():
            pipeline.pfadd(key, *users)
            pipeline.expireat(key, expires_at)
        await asyncio.wait_for(pipeline.execute(), FLUSH_CHECKOUT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - a lost sketch update costs only a lower bound
        _log_failure("active-user sketch", exc)


async def flush_now(*, redis: Any = None, session_factory: Any = None) -> int:
    """Write what is buffered. A failure requeues the rows and raises, so callers can back off."""
    degraded, blind = collector.take_unreported()
    if degraded:
        collector.emit(SignalKind.SENSOR_COLLECTOR_DEGRADED)
    if blind:
        collector.emit(SignalKind.SENSOR_IDENTITY_BLIND)
    factory = session_factory or db.SessionLocal
    rows = collector.swap_buffer()
    written = 0
    if rows:
        try:
            written = await _write_within_deadline(rows, factory)
        except BaseException:
            # BaseException: a cancelled task has still swapped its rows out of the collector.
            collector.requeue(rows)
            raise
    await _feed_hll(redis, rows, collector.swap_notes())
    # A transaction of their own: one shared with a sign-in links the two through `xmin`.
    if held := collector.release_held():
        try:
            written += await _write_within_deadline(held, factory)
        except BaseException:
            collector.hold(held)
            raise
    return written


async def _flush_with_own_engine() -> None:
    # Each CLI command's asyncio.run closes the loop its pooled connections belong to.
    engine = create_async_engine(
        get_settings().database_url, poolclass=NullPool, connect_args=db.connect_args()
    )
    try:
        factory = async_sessionmaker(
            engine, expire_on_commit=False, sync_session_class=db.RestoreGuardedSession
        )
        await flush_now(session_factory=factory)
    finally:
        await engine.dispose()


def sync_flush() -> None:
    if not get_settings().secops_enabled:
        return
    state = collector.health()
    if not state.buffered and not state.dropped:
        return
    try:
        asyncio.run(asyncio.wait_for(_flush_with_own_engine(), SYNC_FLUSH_TIMEOUT_S))
    except Exception as exc:  # noqa: BLE001 - a CLI command's exit outranks its signals
        _log_failure("exit flush", exc)


def _monotonic() -> float:
    return time.monotonic()


async def _chore(name: str, every: float, work: Callable[[], Coroutine[Any, Any, int]]) -> None:
    started = _monotonic()
    last = _chores_ran.get(name)
    if last is not None and started - last < every:
        return
    try:
        await within_deadline(work(), CHORE_DEADLINE_S)
    except Exception as exc:  # noqa: BLE001 - the next chore still runs, and this one retries
        _log_failure(name, exc)
        return
    _chores_ran[name] = started


async def _periodic(role: str) -> None:
    if not get_settings().secops_enabled:
        return
    if role == "api":
        await _chore("block refresh", BLOCK_REFRESH_S, blocks.refresh_active)
    await _chore("range reload", FEED_RELOAD_S, feeds.reload_ranges)


async def run_loop(role: Literal["api", "worker"], redis: Callable[[], Any]) -> None:
    delay: float = FLUSH_INTERVAL_S
    keepalive_at: float | None = None
    while True:
        await asyncio.sleep(delay)
        now = _monotonic()
        if keepalive_at is None or now - keepalive_at >= FLUSHER_KEEPALIVE_S:
            # Buffered like any row, so `sensors` hears it only if this flush actually lands.
            collector.emit(SignalKind.SENSOR_FLUSHER_ALIVE, attrs={"role": role})
            keepalive_at = now
        try:
            await flush_now(redis=redis())
            delay = FLUSH_INTERVAL_S
        except Exception as exc:  # noqa: BLE001 - the loop outlives any one flush
            _log_failure("flush", exc)
            delay = min(delay * 2, FLUSH_MAX_BACKOFF_S)
        try:
            await _periodic(role)
        except Exception as exc:  # noqa: BLE001 - the loop outlives any one chore
            _log_failure("periodic work", exc)


def load_decoys() -> None:
    """The collector asks about decoys under its lock, so it must find them loaded and derived."""
    decoys = extension_decoys()
    if decoys is not None:
        decoys.subject_hashes()
        decoys.token_hashes()


def start_loop(
    role: Literal["api", "worker"], redis: Callable[[], Any]
) -> asyncio.Task[None] | None:
    if not get_settings().secops_enabled:
        return None
    load_decoys()
    return asyncio.create_task(run_loop(role, redis), name=f"secops-flush-{role}")


async def final_flush() -> None:
    try:
        await asyncio.wait_for(flush_now(), FLUSH_CHECKOUT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - shutdown goes on, with the buffer lost
        _log_failure("final flush", exc)


async def stop_loop(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
