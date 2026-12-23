"""What only real Postgres can prove about the flusher: lock order and transaction-local limits."""

import asyncio
import os
import random
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.config import get_settings
from app.db import RestoreGuardedSession
from app.services.secops import (
    SignalKind,
    collector,
    emit,
    entities,
    flusher,
    note_active,
    pseudonym,
    threat_ranges,
)
from app.services.secops.collector import health
from app.services.secops.constants import (
    FLUSH_CHECKOUT_TIMEOUT_S,
    FLUSH_LOCK_TIMEOUT_MS,
    FLUSH_STATEMENT_TIMEOUT_MS,
    HLL_TTL_S,
)
from app.services.secops.flusher import (
    _RECANCEL_S,
    _write_deadline,
    final_flush,
    flush_now,
    sync_flush,
)
from tests.secops_helpers import events

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean")]
NOW = datetime(2026, 11, 6, 12, 0, 5, tzinfo=UTC)


@pytest.fixture
def pg_url():
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")
    return url


@pytest_asyncio.fixture
async def engine(pg_url):
    built = create_async_engine(pg_url, pool_size=8)
    yield built
    await built.dispose()


@pytest.fixture
def factory(engine):
    return async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )


@pytest.fixture
def fixed_clock(monkeypatch):
    monkeypatch.setattr(collector, "_now", lambda: NOW)


@pytest_asyncio.fixture
async def real_redis():
    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("no Redis (DM_TEST_REDIS_URL) — pg lane skipped")
    from redis.asyncio import Redis

    client = Redis.from_url(url)
    yield client
    try:
        if keys := await client.keys("secops:hll:*"):
            await client.delete(*keys)
    finally:
        await client.aclose()


async def test_a_real_sketch_lives_by_its_day_and_a_read_unions_eight(
    factory, real_redis, secops_on, monkeypatch
):
    now = datetime.now(UTC)
    midnight = datetime(now.year, now.month, now.day, tzinfo=UTC)
    network = pseudonym.network_keys("203.0.113.9")[0].hex()

    # Fixed ids: a sketch counts two users that share a register as one, and random ones
    # sometimes do.
    users = (UUID(int=n) for n in range(1, 11))

    async def note_at(when):
        monkeypatch.setattr(flusher, "_now", lambda: when)
        note_active(user_id=next(users), ip="203.0.113.9")
        await flush_now(redis=real_redis, session_factory=factory)

    for days_ago in range(9):
        await note_at(midnight - timedelta(days=days_ago, hours=-1))
    today = flusher.sketch_key("network", network, midnight.date())
    created = await real_redis.expiretime(today)
    await note_at(midnight + timedelta(hours=23))

    assert created == int(midnight.timestamp()) + HLL_TTL_S
    assert await real_redis.expiretime(today) == created, "a later write must not extend it"
    assert await real_redis.pfcount(today) == 2
    oldest = flusher.sketch_key("network", network, (midnight - timedelta(days=8)).date())
    assert not await real_redis.exists(oldest), "its day ended 8 days ago"
    async with factory() as session:
        panel = await entities.network_panel(
            session, "network", network, redis=real_redis, now=midnight + timedelta(hours=23)
        )
    assert panel.accounts_seen_lower_bound == 9, "7 earlier days of one user, and two today"


class Http:
    def __init__(self, ip):
        self.scope = {
            "type": "http",
            "method": "POST",
            "path": "/auth/login",
            "headers": [],
            "client": (ip, 443),
        }


async def test_a_tor_row_shares_no_transaction_or_neighbour_with_a_sign_in(
    engine, factory, secops_on, monkeypatch
):
    """`xmin` names the writing transaction and `ctid` the row's slot: neither may name a user."""
    clock = [NOW.replace(minute=20)]
    monkeypatch.setattr(collector, "_now", lambda: clock[0])
    threat_ranges.load("tor", ["203.0.113.99/32"])
    tor_user = uuid4()
    emit(SignalKind.LOGIN_SUCCESS, user_id=uuid4(), request=Http("198.51.100.7"))
    emit(SignalKind.LOGIN_SUCCESS, user_id=tor_user, request=Http("203.0.113.99"))
    await flush_now(session_factory=factory)
    clock[0] += timedelta(hours=1)
    emit(SignalKind.LOGIN_SUCCESS, user_id=uuid4(), request=Http("198.51.100.8"))
    for _ in range(2):
        await flush_now(session_factory=factory)

    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT kind, user_id, xmin::text::bigint FROM secops_events ORDER BY ctid")
            )
        ).all()
    [at] = [index for index, row in enumerate(rows) if row.kind == "feed.tor_seen"]
    tor_xid = rows[at][2]
    near_in_time = {row.user_id for row in rows if abs(row[2] - tor_xid) <= 1}
    near_in_place = {row.user_id for row in rows[max(at - 1, 0) : at + 2]}
    assert tor_user not in near_in_time | near_in_place
    assert len([row for row in rows if row.user_id == tor_user]) == 1


async def test_concurrent_flushers_do_not_deadlock(factory, secops_on, fixed_clock):
    users = [uuid4() for _ in range(120)]
    flushers = 6

    async def one_process():
        shuffled = random.sample(users, len(users))
        for user in shuffled:
            emit(SignalKind.LOGIN_FAILED, user_id=user)
        return await flush_now(session_factory=factory)

    written = await asyncio.wait_for(
        asyncio.gather(*(one_process() for _ in range(flushers))), timeout=30
    )

    assert written == [len(users)] * flushers
    assert health().buffered == 0
    async with factory() as session:
        rows = await events(session, SignalKind.LOGIN_FAILED)
    assert {row.user_id for row in rows} == set(users)
    assert {row.count for row in rows} == {flushers}


async def test_statement_timeout_set_local(pg_url, secops_on, fixed_clock):
    engine = create_async_engine(pg_url, pool_size=1, max_overflow=0)
    factory = async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )
    seen = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    async def show(name):
        async with factory() as session:
            return await session.scalar(text(f"SHOW {name}"))

    try:
        statement_before, lock_before = await show("statement_timeout"), await show("lock_timeout")
        emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
        seen.clear()
        assert await flush_now(session_factory=factory) == 1

        limits = [i for i, sql in enumerate(seen) if sql.startswith("SET LOCAL")]
        insert = next(i for i, sql in enumerate(seen) if sql.startswith("INSERT"))
        assert [seen[i] for i in limits] == [
            f"SET LOCAL statement_timeout = {FLUSH_STATEMENT_TIMEOUT_MS}",
            f"SET LOCAL lock_timeout = {FLUSH_LOCK_TIMEOUT_MS}",
        ]
        assert max(limits) < insert
        # One pooled connection, so these read the very session the flush used.
        assert await show("statement_timeout") == statement_before
        assert await show("lock_timeout") == lock_before
    finally:
        await engine.dispose()


async def test_a_held_row_times_out_and_requeues(engine, factory, secops_on, fixed_clock):
    user = uuid4()
    emit(SignalKind.LOGIN_FAILED, user_id=user)
    await flush_now(session_factory=factory)

    async with engine.connect() as holder:
        await holder.execute(text("UPDATE secops_events SET count = count"))
        emit(SignalKind.LOGIN_FAILED, user_id=user)
        started = time.monotonic()
        with pytest.raises(DBAPIError):
            # The outer bound turns a lost lock_timeout into a failure instead of a hang.
            await asyncio.wait_for(flush_now(session_factory=factory), timeout=5)
        assert time.monotonic() - started < 1.5
        assert health().buffered == 1
        await holder.rollback()

    assert await flush_now(session_factory=factory) == 1
    async with factory() as session:
        assert (await events(session, SignalKind.LOGIN_FAILED))[0].count == 2


class SilentHost:
    """A TCP hop to Postgres that can go quiet, holding sockets open with no RST, as a hung host."""

    def __init__(self, host, port):
        self.target = (host, port)
        self.answering = asyncio.Event()
        self.answering.set()
        self.tasks = set()
        self.writers = []

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def __aexit__(self, *exc):
        self.server.close()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        # Close both sides: an open hop to Postgres keeps an abandoned write's backend idle in
        # transaction, and later tests that count such backends would see it.
        for writer in self.writers:
            writer.close()

    async def _serve(self, client_reader, client_writer):
        self.tasks.add(asyncio.current_task())
        self.writers.append(client_writer)
        server_reader, server_writer = await asyncio.open_connection(*self.target)
        self.writers.append(server_writer)
        await asyncio.gather(
            self._pump(client_reader, server_writer), self._pump(server_reader, client_writer)
        )

    async def _pump(self, reader, writer):
        while chunk := await reader.read(65536):
            await self.answering.wait()
            writer.write(chunk)
            await writer.drain()


@pytest.mark.parametrize("pre_ping", [False, True], ids=["mid-transaction", "app-engine-ping"])
async def test_a_host_that_goes_silent_cannot_hold_the_flush(
    pg_url, secops_on, fixed_clock, pre_ping
):
    url = make_url(pg_url)
    host = SilentHost(url.host, url.port)
    async with host as port:
        engine = create_async_engine(
            url.set(host="127.0.0.1", port=port),
            pool_size=1,
            max_overflow=0,
            pool_pre_ping=pre_ping,
        )
        factory = async_sessionmaker(
            engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
        )
        try:
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            assert await flush_now(session_factory=factory) == 1

            host.answering.clear()
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            flush = asyncio.create_task(flush_now(session_factory=factory))
            # wait() and not wait_for(): a hung cleanup must fail this test, not hang it.
            done, _ = await asyncio.wait({flush}, timeout=_write_deadline(1) + 1)
            flush.cancel()
            assert done
            assert isinstance(flush.exception(), TimeoutError)
            assert health().buffered == 1
        finally:
            host.answering.set()
            await engine.dispose()


class Silencer:
    """SQLAlchemy hooks that make the hop go quiet as a write reaches `stage`."""

    def __init__(self, host, stage):
        self.host = host
        self.stage = stage
        self.armed = False

    def reached(self, statement):
        if self.armed and statement.startswith(self.stage):
            self.host.answering.clear()

    def on_statement(self, conn, cursor, statement, parameters, context, executemany):
        self.reached(statement)

    def on_commit(self, conn):
        self.reached("COMMIT")

    def attach(self, target):
        event.listen(target, "before_cursor_execute", self.on_statement)
        event.listen(target, "commit", self.on_commit)

    def detach(self, target):
        event.remove(target, "before_cursor_execute", self.on_statement)
        event.remove(target, "commit", self.on_commit)


def through(url, port):
    engine = create_async_engine(
        url.set(host="127.0.0.1", port=port), pool_size=1, max_overflow=0, pool_pre_ping=True
    )
    return engine, async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )


def abandoned_writes():
    return [task for task in asyncio.all_tasks() if task.get_coro().__name__ == "_write"]


@pytest.mark.parametrize("stage", ["SET LOCAL", "INSERT", "COMMIT"])
async def test_a_host_that_goes_silent_mid_write_cannot_hold_the_flush(
    pg_url, secops_on, fixed_clock, stage
):
    url = make_url(pg_url)
    host = SilentHost(url.host, url.port)
    async with host as port:
        engine, factory = through(url, port)
        silencer = Silencer(host, stage)
        silencer.attach(engine.sync_engine)
        try:
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            assert await flush_now(session_factory=factory) == 1

            silencer.armed = True
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            flush = asyncio.create_task(flush_now(session_factory=factory))
            done, _ = await asyncio.wait({flush}, timeout=_write_deadline(1) + 1)
            flush.cancel()
            assert done
            assert not host.answering.is_set(), "the write reached the stage"
            assert isinstance(flush.exception(), TimeoutError)
            assert health().buffered == 1

            stuck = abandoned_writes()
            if stuck:
                await asyncio.wait(stuck, timeout=3 * _RECANCEL_S)
            assert not abandoned_writes(), "the host is still silent and the write has ended"
        finally:
            host.answering.set()
            await engine.dispose()


async def test_a_host_that_goes_silent_cannot_hold_shutdown(
    pg_url, secops_on, fixed_clock, monkeypatch
):
    url = make_url(pg_url)
    host = SilentHost(url.host, url.port)
    async with host as port:
        engine, factory = through(url, port)
        silencer = Silencer(host, "COMMIT")
        silencer.attach(engine.sync_engine)
        monkeypatch.setattr(db, "SessionLocal", factory)
        try:
            silencer.armed = True
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            started = time.monotonic()
            flush = asyncio.create_task(final_flush())
            done, _ = await asyncio.wait({flush}, timeout=FLUSH_CHECKOUT_TIMEOUT_S + 0.5)
            flush.cancel()
            assert done
            assert time.monotonic() - started < FLUSH_CHECKOUT_TIMEOUT_S + 0.5
            assert health().buffered == 1
        finally:
            host.answering.set()
            await engine.dispose()


async def test_a_host_that_goes_silent_cannot_hold_a_cli_exit(
    pg_url, secops_on, fixed_clock, monkeypatch
):
    url = make_url(pg_url)
    host = SilentHost(url.host, url.port)
    silencer = Silencer(host, "INSERT")
    silencer.armed = True
    async with host as port:
        hop = url.set(host="127.0.0.1", port=port)
        monkeypatch.setattr(get_settings(), "database_url", hop.render_as_string(False))
        silencer.attach(Engine)
        try:
            emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
            exit_flush = asyncio.create_task(asyncio.to_thread(sync_flush))
            done, _ = await asyncio.wait({exit_flush}, timeout=flusher.SYNC_FLUSH_TIMEOUT_S + 2)
            assert done
            assert not host.answering.is_set(), "the write reached the stage"
            assert health().buffered == 1
        finally:
            host.answering.set()
            silencer.detach(Engine)
            await exit_flush


async def test_sync_flush_writes_through_its_own_engine(
    pg_url, factory, secops_on, fixed_clock, monkeypatch
):
    monkeypatch.setattr(get_settings(), "database_url", pg_url)
    emit(SignalKind.LOGIN_FAILED, user_id=uuid4())
    # asyncio.run refuses a running loop, and the CLI calls this from synchronous code.
    await asyncio.to_thread(sync_flush)
    assert health().buffered == 0
    async with factory() as session:
        assert len(await events(session, SignalKind.LOGIN_FAILED)) == 1
