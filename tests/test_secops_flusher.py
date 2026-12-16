"""The flusher: bounded writes, requeue on failure, and the active-user sketches."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.config import get_settings
from app.models.secops import SecopsEvent
from app.services.secops import (
    SignalKind,
    collector,
    emit,
    flusher,
    note_active,
    pseudonym,
    threat_ranges,
)
from app.services.secops.collector import health
from app.services.secops.constants import (
    FLUSH_CHECKOUT_TIMEOUT_S,
    FLUSH_CHUNK_ROWS,
    FLUSH_INTERVAL_S,
    FLUSH_MAX_BACKOFF_S,
    FLUSH_STATEMENT_TIMEOUT_MS,
    FLUSHER_KEEPALIVE_S,
    HLL_TTL_S,
    NEW_KEYS_PER_MINUTE,
)
from app.services.secops.flusher import (
    final_flush,
    flush_now,
    run_loop,
    start_loop,
    stop_loop,
    sync_flush,
)
from tests.conftest import _sqlite_engine
from tests.secops_helpers import alerts, events

K = SignalKind
START = datetime(2026, 11, 6, 12, 0, 5, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = START

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    fixed = Clock()
    monkeypatch.setattr(collector, "_now", lambda: fixed.now)
    return fixed


@pytest_asyncio.fixture
async def factory():
    engine = await _sqlite_engine()
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Http:
    def __init__(self, ip="203.0.113.9"):
        self.scope = {
            "type": "http",
            "method": "POST",
            "path": "/auth/login",
            "headers": [],
            "client": (ip, 443),
        }


class Sketches:
    """The two pipeline calls the flusher makes, kept as sets and expiry instants."""

    def __init__(self):
        self.sets = {}
        self.expiries = {}

    def pipeline(self, transaction=True):
        return self

    def pfadd(self, key, *members):
        self.sets.setdefault(key, set()).update(members)
        return self

    def expireat(self, key, when):
        self.expiries[key] = when
        return self

    async def execute(self):
        return []


class HangingSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def connection(self):
        await asyncio.Event().wait()


class RaisingSession(HangingSession):
    async def connection(self):
        raise ConnectionError("down")


class FrozenServerSession(HangingSession):
    """Checkout works, then the server stops answering and no RST ever arrives."""

    async def connection(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, statement):
        await asyncio.Event().wait()


class HungCloseSession(FrozenServerSession):
    """asyncpg's close: it waits on a cancel request the silent host never answers."""

    async def __aexit__(self, *exc):
        await asyncio.Event().wait()


class FailingCloseSession(FrozenServerSession):
    async def __aexit__(self, *exc):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ValueError("a driver error quoting a bound parameter") from None


async def settle(task, timeout):
    """wait() and not wait_for(): a hung cleanup must fail the test, not hang it."""
    done, _ = await asyncio.wait({task}, timeout=timeout)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return bool(done)


def writes_left_running():
    return asyncio.all_tasks() - {asyncio.current_task()}


async def count_rows(factory):
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(SecopsEvent))


async def test_flush_writes_and_empties(client, secops_on):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user, request=Http())
    emit(K.LOGIN_FAILED, user_id=user, request=Http())

    assert await flush_now() == 1
    assert health().buffered == 0
    async with db.SessionLocal() as session:
        rows = await events(session)
    assert len(rows) == 1
    assert rows[0].kind == "login.failed"
    assert rows[0].category == "account"
    assert rows[0].user_id == user
    assert rows[0].count == 2
    assert rows[0].key_id == pseudonym.key_id()
    assert rows[0].network_hash == pseudonym.network_keys("203.0.113.9")[0]
    assert await flush_now() == 0


async def test_repeat_flush_adds_counts(factory, secops_on, clock):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    await flush_now(session_factory=factory)
    clock.advance(20)
    emit(K.LOGIN_FAILED, user_id=user)
    emit(K.LOGIN_FAILED, user_id=user)
    await flush_now(session_factory=factory)

    async with factory() as session:
        rows = await events(session)
    assert len(rows) == 1
    assert rows[0].count == 3
    assert rows[0].first_seen_at.replace(tzinfo=UTC) == START
    assert rows[0].last_seen_at.replace(tzinfo=UTC) == START + timedelta(seconds=20)


async def test_a_late_flush_keeps_the_earliest_first_seen(factory, secops_on, clock):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    early = collector.swap_buffer()
    clock.advance(20)
    emit(K.LOGIN_FAILED, user_id=user)
    await flush_now(session_factory=factory)
    collector.requeue(early)
    await flush_now(session_factory=factory)

    async with factory() as session:
        row = (await events(session))[0]
    assert row.first_seen_at.replace(tzinfo=UTC) == START
    assert row.last_seen_at.replace(tzinfo=UTC) == START + timedelta(seconds=20)


@pytest.fixture
def batches(monkeypatch):
    """Each write is one transaction: the kinds and accounts it carried."""
    seen = []
    real = flusher._write

    async def recording(rows, session_factory):
        seen.append({(row.kind, row.user_id) for row in rows})
        return await real(rows, session_factory)

    monkeypatch.setattr(flusher, "_write", recording)
    return seen


async def test_a_tor_row_never_shares_a_write_with_an_account(factory, secops_on, clock, batches):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    await flush_now(session_factory=factory)
    clock.advance(3600)
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http("198.51.100.4"))
    await flush_now(session_factory=factory)
    async with factory() as session:
        assert await events(session, K.FEED_TOR_SEEN) == []

    assert await flush_now(session_factory=factory) == 1
    tor = [batch for batch in batches if (K.FEED_TOR_SEEN.value, None) in batch]
    assert tor == [{(K.FEED_TOR_SEEN.value, None)}]
    async with factory() as session:
        [row] = await events(session, K.FEED_TOR_SEEN)
    assert row.count == 1


async def test_a_failed_tor_write_waits_for_the_next_flush(factory, secops_on, clock):
    threat_ranges.load("tor", ["203.0.113.9/32"])
    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    await flush_now(session_factory=factory)
    clock.advance(3600)
    await flush_now(session_factory=factory)
    with pytest.raises(ConnectionError):
        await flush_now(session_factory=RaisingSession)

    assert await flush_now(session_factory=factory) == 1
    async with factory() as session:
        [row] = await events(session, K.FEED_TOR_SEEN)
    assert row.count == 1


async def test_skipped_when_empty(secops_on):
    def forbidden():
        raise AssertionError("a session was opened")

    assert await flush_now(session_factory=forbidden) == 0


async def test_failure_keeps_the_buffer_within_budget(factory, secops_on):
    user = uuid4()
    emit(K.LOGIN_FAILED, user_id=user)
    with pytest.raises(ConnectionError):
        await flush_now(session_factory=RaisingSession)
    assert health().buffered == 1

    emit(K.LOGIN_FAILED, user_id=user)
    assert await flush_now(session_factory=factory) == 1
    async with factory() as session:
        assert (await events(session))[0].count == 2


async def test_gives_up_within_one_second_with_pool_exhausted(secops_on):
    emit(K.LOGIN_FAILED, user_id=uuid4())
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await flush_now(session_factory=HangingSession)
    assert time.monotonic() - started < 1.5
    assert health().buffered == 1


async def test_a_server_that_stops_answering_is_bounded(secops_on, monkeypatch):
    monkeypatch.setattr(flusher, "FLUSH_STATEMENT_TIMEOUT_MS", 20)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(flush_now(session_factory=FrozenServerSession), timeout=3)
    assert time.monotonic() - started < 1.5, "the flush's own deadline, not the test's"
    assert health().buffered == 1


async def test_a_hung_cleanup_cannot_hold_the_flush(secops_on, monkeypatch):
    monkeypatch.setattr(flusher, "FLUSH_STATEMENT_TIMEOUT_MS", 20)
    monkeypatch.setattr(flusher, "_RECANCEL_S", 0.01)
    emit(K.LOGIN_FAILED, user_id=uuid4())

    flush = asyncio.create_task(flush_now(session_factory=HungCloseSession))
    finished = await settle(flush, flusher._write_deadline(1) + 0.5)

    assert finished
    assert isinstance(flush.exception(), TimeoutError)
    assert health().buffered == 1
    # The write outlives the flush, and the repeated cancel still gets it out of its cleanup.
    await asyncio.wait(writes_left_running(), timeout=1)
    assert not writes_left_running()


async def test_a_hung_cleanup_cannot_hold_shutdown(secops_on, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", HungCloseSession)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    started = time.monotonic()
    assert await settle(asyncio.create_task(final_flush()), 1.5)
    assert time.monotonic() - started < 1.5
    assert health().buffered == 1


async def test_an_abandoned_write_never_reaches_the_asyncio_log(secops_on, monkeypatch):
    monkeypatch.setattr(flusher, "FLUSH_STATEMENT_TIMEOUT_MS", 20)
    monkeypatch.setattr(flusher, "_RECANCEL_S", 0.01)
    emit(K.LOGIN_FAILED, user_id=uuid4())

    with pytest.raises(TimeoutError):
        await flush_now(session_factory=FailingCloseSession)
    abandoned = writes_left_running()
    await asyncio.wait(abandoned, timeout=1)

    assert [task.done() for task in abandoned] == [True]
    # What asyncio's task finalizer reads before logging the error's text.
    assert not any(task._log_traceback for task in abandoned)


def test_the_write_deadline_leaves_every_statement_its_server_timeout():
    per_statement = FLUSH_STATEMENT_TIMEOUT_MS / 1000
    assert flusher._write_deadline(1) > FLUSH_CHECKOUT_TIMEOUT_S + per_statement
    assert flusher._write_deadline(FLUSH_CHUNK_ROWS) == flusher._write_deadline(1)
    assert flusher._write_deadline(FLUSH_CHUNK_ROWS + 1) == (
        flusher._write_deadline(1) + per_statement
    )


async def test_cancelled_flush_requeues(secops_on):
    emit(K.LOGIN_FAILED, user_id=uuid4())
    task = asyncio.create_task(flush_now(session_factory=HangingSession))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert health().buffered == 1


async def test_rows_sorted_by_key(factory, secops_on, clock):
    for _ in range(3):
        for _ in range(20):
            emit(K.LOGIN_FAILED, user_id=uuid4())
        clock.advance(60)
    assert await flush_now(session_factory=factory) == 60

    async with factory() as session:
        written = (
            await session.execute(
                text("SELECT bucket, dedupe_key FROM secops_events ORDER BY rowid")
            )
        ).all()
    assert [tuple(row) for row in written] == sorted(tuple(row) for row in written)


async def test_chunks_cover_every_row(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(flusher, "FLUSH_CHUNK_ROWS", 7)
    for _ in range(50):
        emit(K.LOGIN_FAILED, user_id=uuid4())
    assert await flush_now(session_factory=factory) == 50
    assert await count_rows(factory) == 50


async def test_hll_only_for_signins_and_refreshes(factory, secops_on):
    redis = Sketches()
    signed_in, moved, noted, failed = uuid4(), uuid4(), uuid4(), uuid4()
    emit(K.LOGIN_SUCCESS, user_id=signed_in, request=Http("203.0.113.9"))
    emit(K.SESSION_NETWORK_CHANGE, user_id=moved, request=Http("203.0.113.10"))
    emit(K.LOGIN_FAILED, user_id=failed, request=Http("198.51.100.1"))
    note_active(user_id=noted, ip="203.0.113.11")
    await flush_now(redis=redis, session_factory=factory)

    def keys(ip):
        network, coarse = pseudonym.network_keys(ip)
        return _day_key("network", network), _day_key("coarse", coarse)

    for ip, user in (
        ("203.0.113.9", signed_in),
        ("203.0.113.10", moved),
        ("203.0.113.11", noted),
    ):
        assert redis.sets[keys(ip)[0]] == {str(user)}
    assert redis.sets[keys("203.0.113.9")[1]] == {str(signed_in), str(moved), str(noted)}
    assert keys("198.51.100.1")[0] not in redis.sets
    assert keys("198.51.100.1")[1] not in redis.sets
    assert str(failed) not in set().union(*redis.sets.values())
    assert HLL_TTL_S == 691200
    assert set(redis.expiries.values()) == {_expiry(datetime.now(UTC))}
    assert set(redis.expiries) == set(redis.sets)


async def test_a_signin_with_no_user_feeds_no_sketch(factory, secops_on):
    redis = Sketches()
    emit(K.LOGIN_SUCCESS, request=Http())

    assert await flush_now(redis=redis, session_factory=factory) == 1

    assert redis.sets == {}


async def test_notes_feed_the_hll_and_write_no_event(factory, secops_on):
    redis = Sketches()
    user = uuid4()
    note_active(user_id=user, ip="203.0.113.9")

    def forbidden():
        raise AssertionError("a note needs no database")

    assert await flush_now(redis=redis, session_factory=forbidden) == 0
    network, coarse = pseudonym.network_keys("203.0.113.9")
    assert redis.sets == {
        _day_key("network", network): {str(user)},
        _day_key("coarse", coarse): {str(user)},
    }
    assert health().notes == 0
    assert await count_rows(factory) == 0


def _day_key(level, value, when=None):
    day = (when or datetime.now(UTC)).date()
    return f"secops:hll:{level}:{value.hex()}:{day:%Y%m%d}"


def _expiry(when):
    return int(datetime(when.year, when.month, when.day, tzinfo=UTC).timestamp()) + HLL_TTL_S


async def test_a_write_cannot_extend_a_sketch(factory, secops_on, monkeypatch):
    redis = Sketches()
    network = pseudonym.network_keys("203.0.113.9")[0]
    day = datetime(2026, 11, 6, tzinfo=UTC)
    for hour in (0, 13, 23):
        monkeypatch.setattr(flusher, "_now", lambda hour=hour: day + timedelta(hours=hour))
        note_active(user_id=uuid4(), ip="203.0.113.9")
        await flush_now(redis=redis, session_factory=factory)
    key = "secops:hll:network:" + network.hex() + ":20261106"
    assert len(redis.sets[key]) == 3
    assert redis.expiries[key] == int((day + timedelta(days=8)).timestamp())

    monkeypatch.setattr(flusher, "_now", lambda: day + timedelta(days=1, minutes=1))
    note_active(user_id=uuid4(), ip="203.0.113.9")
    await flush_now(redis=redis, session_factory=factory)
    assert redis.expiries[key] == int((day + timedelta(days=8)).timestamp())
    assert redis.expiries[key[:-8] + "20261107"] == int((day + timedelta(days=9)).timestamp())


def test_a_read_unions_the_last_eight_day_keys():
    now = datetime(2026, 11, 6, 0, 0, 1, tzinfo=UTC)
    assert flusher.sketch_keys("coarse", "ab", now) == [
        f"secops:hll:coarse:ab:202611{day:02d}" for day in range(6, 0, -1)
    ] + ["secops:hll:coarse:ab:20261031", "secops:hll:coarse:ab:20261030"]


async def test_notes_are_dropped_without_redis(secops_on):
    note_active(user_id=uuid4(), ip="203.0.113.9")
    await flush_now()
    assert health().notes == 0


async def test_a_redis_failure_costs_nothing_but_the_sketch(factory, secops_on):
    class Down(Sketches):
        async def execute(self):
            raise ConnectionError("redis down")

    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    assert await flush_now(redis=Down(), session_factory=factory) == 1


async def test_a_hung_redis_is_bounded(factory, secops_on):
    class Hung(Sketches):
        async def execute(self):
            await asyncio.Event().wait()

    emit(K.LOGIN_SUCCESS, user_id=uuid4(), request=Http())
    started = time.monotonic()
    assert await flush_now(redis=Hung(), session_factory=factory) == 1
    assert time.monotonic() - started < 1.5


async def test_degradation_writes_a_sensor_row(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(collector, "NEW_KEYS_PER_MINUTE", 1)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    emit(K.LOGIN_FAILED, user_id=uuid4())
    await flush_now(session_factory=factory)
    async with factory() as session:
        assert (await events(session, K.SENSOR_COLLECTOR_DEGRADED))[0].count == 1
        assert await events(session, K.SENSOR_IDENTITY_BLIND) == []

    clock.advance(60)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    await flush_now(session_factory=factory)
    async with factory() as session:
        assert (await events(session, K.SENSOR_COLLECTOR_DEGRADED))[0].count == 1, "only once"


async def test_blindness_writes_a_sensor_row(factory, secops_on):
    blind = Http()
    blind.scope["client"] = None
    emit(K.LOGIN_FAILED, request=blind)
    await flush_now(session_factory=factory)
    async with factory() as session:
        assert (await events(session, "sensor.identity_blind"))[0].count == 1
        assert await events(session, K.SENSOR_COLLECTOR_DEGRADED) == []


async def test_a_lost_signal_still_writes_a_sensor_row(factory, secops_on):
    emit("not.a.kind")
    assert await flush_now(session_factory=factory) == 1
    async with factory() as session:
        assert len(await events(session, K.SENSOR_COLLECTOR_DEGRADED)) == 1


async def test_final_flush_is_bounded_when_the_database_is_down(secops_on, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", HangingSession)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    started = time.monotonic()
    assert await final_flush() is None
    assert time.monotonic() - started < 1.5

    monkeypatch.setattr(db, "SessionLocal", RaisingSession)
    assert await final_flush() is None


def test_sync_flush_is_a_no_op_when_empty(secops_on, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("an engine was built")

    monkeypatch.setattr(flusher, "create_async_engine", forbidden)
    assert sync_flush() is None


def test_sync_flush_reports_drops_with_nothing_buffered(secops_on, monkeypatch):
    calls = []

    async def flush():
        calls.append(collector.take_unreported())

    emit("not.a.kind")
    assert (health().buffered, health().dropped) == (0, 1)
    monkeypatch.setattr(flusher, "_flush_with_own_engine", flush)

    assert sync_flush() is None

    assert calls == [(True, False)]


def test_sync_flush_is_a_no_op_when_disabled(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("an engine was built")

    monkeypatch.setattr(flusher, "create_async_engine", forbidden)
    assert sync_flush() is None


def test_sync_flush_never_raises(secops_on, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no engine")

    emit(K.LOGIN_FAILED, user_id=uuid4())
    monkeypatch.setattr(flusher, "create_async_engine", broken)
    assert sync_flush() is None


def test_sync_flush_is_bounded(secops_on, monkeypatch):
    monkeypatch.setattr(flusher, "SYNC_FLUSH_TIMEOUT_S", 0.05)

    class Engine:
        async def dispose(self):
            return None

    monkeypatch.setattr(flusher, "create_async_engine", lambda *a, **k: Engine())
    monkeypatch.setattr(flusher, "async_sessionmaker", lambda *a, **k: HangingSession)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    started = time.monotonic()
    assert sync_flush() is None
    assert time.monotonic() - started < 0.9


def test_sync_flush_uses_a_throwaway_engine(secops_on, monkeypatch, tmp_path):
    calls = []
    real = flusher.create_async_engine
    url = f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"

    def build(database_url, **kwargs):
        calls.append(kwargs["poolclass"])
        kwargs.pop("connect_args")
        return real(database_url, **kwargs)

    monkeypatch.setattr(get_settings(), "database_url", url)
    monkeypatch.setattr(flusher, "create_async_engine", build)
    emit(K.LOGIN_FAILED, user_id=uuid4())
    # No table in this file, so the write fails, the error is swallowed and the row is kept.
    assert sync_flush() is None
    assert calls == [flusher.NullPool]
    assert health().buffered == 1


def test_start_loop_is_none_when_disabled():
    assert start_loop("api", lambda: None) is None


async def test_start_and_stop_loop(secops_on):
    task = start_loop("worker", lambda: None)
    assert isinstance(task, asyncio.Task)
    await asyncio.sleep(0)
    await stop_loop(task)
    assert task.cancelled()
    await stop_loop(None)


async def test_loop_backs_off_then_recovers(secops_on, monkeypatch):
    delays = []
    outcomes = iter([ConnectionError(), ConnectionError(), ConnectionError(), 0, ConnectionError()])
    periodic = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        if len(delays) == 6:
            raise asyncio.CancelledError

    async def fake_flush(*, redis):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def fake_periodic(role):
        periodic.append(role)

    monkeypatch.setattr(flusher.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(flusher, "flush_now", fake_flush)
    monkeypatch.setattr(flusher, "_periodic", fake_periodic)
    with pytest.raises(asyncio.CancelledError):
        await run_loop("api", lambda: None)

    assert FLUSH_INTERVAL_S == 15
    assert FLUSH_MAX_BACKOFF_S == 60
    assert delays == [15, 30, 60, 60, 15, 30]
    assert periodic == ["api"] * 5


async def test_a_periodic_failure_never_stops_the_loop(secops_on, monkeypatch):
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        if len(delays) == 3:
            raise asyncio.CancelledError

    async def fake_flush(*, redis):
        return 0

    async def broken(role):
        raise RuntimeError("feed reload failed")

    monkeypatch.setattr(flusher.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(flusher, "flush_now", fake_flush)
    monkeypatch.setattr(flusher, "_periodic", broken)
    with pytest.raises(asyncio.CancelledError):
        await run_loop("worker", lambda: None)
    assert delays == [15, 15, 15]


async def test_a_failed_chore_retries_on_the_next_pass(monkeypatch):
    now = {"monotonic": 1000.0}
    outcomes = [RuntimeError("down"), 1, 1]
    runs = []

    async def work():
        runs.append(now["monotonic"])
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(flusher, "_monotonic", lambda: now["monotonic"])
    await flusher._chore("chore", 60, work)
    now["monotonic"] += FLUSH_INTERVAL_S
    await flusher._chore("chore", 60, work)
    now["monotonic"] += FLUSH_INTERVAL_S
    await flusher._chore("chore", 60, work)

    assert runs == [1000.0, 1000.0 + FLUSH_INTERVAL_S], "a success waits its period, a failure not"


def run_passes(monkeypatch, clock, role, passes, redis=lambda: None):
    """Drive the real loop over the fake clock: each sleep advances it, the last ends the loop."""
    ticking = {"left": passes, "monotonic": 1000.0}

    async def fake_sleep(seconds):
        if ticking["left"] == 0:
            raise asyncio.CancelledError
        ticking["left"] -= 1
        ticking["monotonic"] += seconds
        clock.advance(seconds)

    monkeypatch.setattr(flusher.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(flusher, "_monotonic", lambda: ticking["monotonic"])

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await run_loop(role, redis)

    return run()


async def test_loop_emits_a_keepalive_each_minute(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", factory)
    clock.advance(3540)
    minutes = 3
    assert FLUSHER_KEEPALIVE_S == 60

    await run_passes(monkeypatch, clock, "api", minutes * 60 // FLUSH_INTERVAL_S)

    async with factory() as session:
        rows = await events(session, K.SENSOR_FLUSHER_ALIVE)
    assert len(rows) == 2, "one row per hourly bucket"
    assert all(row.attrs == {"role": "api"} for row in rows)
    assert [row.bucket.replace(tzinfo=UTC).hour for row in rows] == [12, 13]
    assert sum(row.count for row in rows) == minutes, "no more than one each minute"
    last_seen = [row.last_seen_at.replace(tzinfo=UTC) for row in rows]
    assert last_seen[1] - last_seen[0] == timedelta(seconds=2 * FLUSHER_KEEPALIVE_S)
    assert all(row.network_hash is None and row.user_id is None for row in rows)


async def test_keepalive_starts_on_the_first_pass(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", factory)

    await run_passes(monkeypatch, clock, "worker", 1)

    async with factory() as session:
        rows = await events(session, K.SENSOR_FLUSHER_ALIVE)
    assert [row.attrs for row in rows] == [{"role": "worker"}]


async def test_keepalive_makes_an_empty_flush_write(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", factory)
    assert health().buffered == 0

    await run_passes(monkeypatch, clock, "api", 1)

    assert await count_rows(factory) == 1
    assert health().buffered == 0


async def test_a_failed_flush_requeues_the_keepalive(factory, secops_on, clock, monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", RaisingSession)

    await run_passes(monkeypatch, clock, "api", 1)

    assert health().buffered == 1
    assert await flush_now(session_factory=factory) == 1


async def test_flush_now_alone_emits_no_keepalive(factory, secops_on):
    assert await flush_now(session_factory=factory) == 0
    assert health().buffered == 0


@pytest.mark.parametrize(
    ("kind", "ceiling"),
    [
        (K.LINK_PROBE, NEW_KEYS_PER_MINUTE - 1),
        # Every key spends the budget, and the floor row is the one row it does not cover.
        (K.LOGIN_FAILED, NEW_KEYS_PER_MINUTE + 1),
    ],
)
async def test_rotating_networks_stay_bounded(factory, secops_on, clock, kind, ceiling):
    cycles, per_cycle = 4, 2000
    for cycle in range(cycles):
        for index in range(per_cycle):
            emit(kind, request=Http(f"2001:db8:{cycle:x}:{index:x}::1"))
        await flush_now(session_factory=factory)
        clock.advance(60)

    async with factory() as session:
        per_bucket = (
            await session.execute(
                select(func.count(), func.sum(SecopsEvent.count))
                .where(SecopsEvent.kind == kind.value)
                .group_by(SecopsEvent.bucket)
            )
        ).all()
        assert len(await events(session, K.SENSOR_COLLECTOR_DEGRADED)) == cycles
    assert len(per_bucket) == cycles
    assert all(rows <= ceiling for rows, _ in per_bucket)
    assert sum(total for _, total in per_bucket) == cycles * per_cycle


async def test_helpers_read_rows(factory):
    async with factory() as session:
        assert await events(session) == []
        assert await alerts(session) == []
        assert await alerts(session, "ato.spray") == []


async def test_events_filters_on_audit_kinds_too(factory):
    audit = SecopsEvent(
        bucket=START,
        dedupe_key=bytes(32),
        kind="audit.password_change",
        category="account",
        first_seen_at=START,
        last_seen_at=START,
        key_id="test",
    )
    async with factory() as session:
        session.add(audit)
        await session.commit()
        assert [row.kind for row in await events(session, "audit.password_change")] == [audit.kind]
        assert await events(session, K.LOGIN_FAILED) == []
