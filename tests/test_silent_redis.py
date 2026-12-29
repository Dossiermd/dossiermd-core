"""A Redis that accepts connections and then goes silent raises no error of its own. Every wait
on the API's shared pool has to end by itself, and readiness has to show the outage.

The server here is a real socket, so redis-py's own connect, handshake and read paths run.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from redis.exceptions import RedisError, WatchError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import select

from app import db, main, realtime
from app.api import health
from app.api.v1.measurements import _idempotent
from app.config import get_settings
from app.models.metric_snapshot import MetricSnapshot
from app.services import observability, redis_pool

TIMEOUT_S = 0.3


class FakeServer:
    """Answers just enough of the Redis protocol for a handshake, PING and PSUBSCRIBE."""

    def __init__(self) -> None:
        self.silent = False
        self.silent_after: bytes | None = None  # answer this command, then nothing more
        self.drop_on: bytes | None = None  # close the connection instead of answering this
        self.subscribers: list[asyncio.StreamWriter] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while header := await reader.readline():
                args = []
                for _ in range(int(header[1:])):
                    size = int((await reader.readline())[1:])
                    args.append((await reader.readexactly(size + 2))[:-2])
                if self.silent:
                    continue
                if args[0] == self.drop_on:
                    return
                self.silent = args[0] == self.silent_after
                if args[0] == b"PSUBSCRIBE":
                    self.subscribers.append(writer)
                    writer.write(
                        b"*3\r\n$10\r\npsubscribe\r\n$%d\r\n%s\r\n:1\r\n" % (size, args[1])
                    )
                elif args[0] == b"EXISTS":
                    writer.write(b":0\r\n")
                else:
                    writer.write(b"+PONG\r\n" if args[0] == b"PING" else b"+OK\r\n")
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def publish(self, channel: str, data: str) -> None:
        parts = (b"pmessage", b"mm:events:*", channel.encode(), data.encode())
        frame = b"*4\r\n" + b"".join(b"$%d\r\n%s\r\n" % (len(p), p) for p in parts)
        for writer in self.subscribers:
            writer.write(frame)


@pytest_asyncio.fixture
async def server(monkeypatch) -> AsyncIterator[FakeServer]:
    fake = FakeServer()
    listener = await asyncio.start_server(fake.serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    settings = get_settings().model_copy(update={"redis_url": f"redis://127.0.0.1:{port}/0"})
    monkeypatch.setattr(redis_pool, "_TIMEOUT_S", TIMEOUT_S)
    fake.open = lambda: redis_pool.open_redis(settings, conn_retries=0)  # type: ignore[attr-defined]
    yield fake
    listener.close()


async def _refused_within(limit: float, call: Callable[[], Awaitable[Any]]) -> None:
    started = time.monotonic()
    async with asyncio.timeout(5):  # the unfixed pool never answers
        with pytest.raises(RedisTimeoutError):
            await call()
    assert time.monotonic() - started < limit


async def test_an_open_connection_that_goes_silent_times_out(server):
    pool = await server.open()
    try:
        await pool.ping()
        server.silent = True
        await _refused_within(TIMEOUT_S * 2, lambda: pool.enqueue_job("ai_queue_wake"))
    finally:
        await pool.aclose()


async def test_callers_queued_behind_a_silent_handshake_do_not_add_up(server):
    pool = await server.open()
    try:
        server.silent = True
        # redis-py connects under one lock: ten callers must not wait ten timeouts.
        await asyncio.gather(*(_refused_within(TIMEOUT_S * 3, pool.ping) for _ in range(10)))
        # And the pool works again as soon as Redis does.
        server.silent = False
        assert await pool.ping()
    finally:
        await pool.aclose()


async def test_opening_against_a_silent_redis_gives_up(server):
    server.silent = True
    await _refused_within(TIMEOUT_S * 3, server.open)


@pytest.mark.parametrize("answers", [b"WATCH", b"EXISTS"])
async def test_a_redis_that_goes_silent_mid_enqueue_keeps_no_pool_slot(server, answers):
    pool = await server.open()
    try:
        server.silent_after = answers
        async with asyncio.timeout(5):
            with pytest.raises(RedisError):
                await pool.enqueue_job("ai_queue_wake")
        assert not pool.connection_pool._in_use_connections
    finally:
        await pool.aclose()


async def test_an_enqueue_lost_with_its_connection_is_not_reported_as_queued(server):
    """arq answers None for a lost EXEC, the same as for a job id that is already queued."""
    pool = await server.open()
    try:
        server.drop_on = b"MULTI"
        for job_id in (None, "scan:document:1"):
            with pytest.raises(RedisError) as lost:
                await pool.enqueue_job("scan_file_job", _job_id=job_id)
            assert not isinstance(lost.value, WatchError)
        assert not pool.connection_pool._in_use_connections
    finally:
        await pool.aclose()


async def test_live_updates_survive_a_quiet_spell_longer_than_the_timeout(server):
    pool = await server.open()
    subscriber = realtime.RealtimeSubscriber(pool)
    try:
        await subscriber.ready()
        queue = subscriber.register(["mm:events:fam1"])
        async with asyncio.timeout(5):
            while not server.subscribers:
                await asyncio.sleep(0.01)
        await asyncio.sleep(TIMEOUT_S * 3)
        server.publish("mm:events:fam1", "refetch")
        assert await asyncio.wait_for(queue.get(), timeout=1) == "refetch"
        assert len(server.subscribers) == 1, "the quiet connection was dropped and reopened"
    finally:
        await subscriber.aclose()
        await pool.aclose()


async def test_readyz_reports_whether_redis_answers(client, server, monkeypatch):
    monkeypatch.setattr(health, "engine", db.SessionLocal.kw["bind"])
    monkeypatch.setattr(health, "_REDIS_PROBE_TIMEOUT_S", TIMEOUT_S)
    monkeypatch.setattr(health, "_redis_probe", {})
    monkeypatch.setattr(health, "_redis_probe_task", {})
    pool = await server.open()

    async def ready() -> dict[str, str]:
        async with asyncio.timeout(5):
            response = await client.get("/readyz")
        assert response.status_code == 200, "a Redis outage must not take the API out of rotation"
        body = response.json()
        return {"status": body["status"], "redis": body["redis"]}

    try:
        monkeypatch.setattr(main.app.state, "redis", pool, raising=False)
        assert await ready() == {"status": "ready", "redis": "ok"}
        server.silent = True
        health._redis_probe.clear()
        assert await ready() == {"status": "ready", "redis": "degraded"}
        monkeypatch.setattr(main.app.state, "redis", None)
        assert await ready() == {"status": "ready", "redis": "degraded"}
    finally:
        await pool.aclose()


async def test_a_silent_redis_costs_a_snapshot_only_its_redis_gauges(client, server, monkeypatch):
    monkeypatch.setattr(observability, "_REDIS_HEALTH_DEADLINE_S", TIMEOUT_S)
    # Without the pool's own timeout: the worker's pool, which arq opens, has none.
    monkeypatch.setattr(redis_pool, "_TIMEOUT_S", 60)
    monkeypatch.setattr(observability, "db_gauges", AsyncMock(return_value={"connections": 3}))
    pool = await server.open()
    try:
        server.silent = True
        async with asyncio.timeout(5), db.SessionLocal() as session:
            engine = db.SessionLocal.kw["bind"]
            await observability.capture_snapshot(session, engine, "api", redis=pool)
            await session.commit()
    finally:
        await pool.aclose()
    async with db.SessionLocal() as session:
        row = (await session.scalars(select(MetricSnapshot))).one()
    assert (row.payload["db"], row.payload["redis"]) == ({"connections": 3}, {})


async def test_a_burst_of_readiness_checks_sends_one_ping(monkeypatch):
    """/readyz is unauthenticated: its PINGs must not use up the pool the rate limits share."""
    monkeypatch.setattr(health, "_redis_probe", {})
    monkeypatch.setattr(health, "_redis_probe_task", {})
    redis = AsyncMock()
    assert await asyncio.gather(*(health.redis_status(redis) for _ in range(50))) == ["ok"] * 50
    redis.ping.assert_awaited_once()


async def test_a_saved_v1_write_answers_even_if_redis_then_stops():
    """An error after the commit makes the client retry, and store the readings twice."""
    redis = AsyncMock()
    redis.get.return_value = None
    redis.set.side_effect = [True, RedisTimeoutError("silent")]
    redis.delete.side_effect = RedisTimeoutError("silent")
    saved = SimpleNamespace(id=uuid.uuid4())
    compute = AsyncMock(return_value=saved)
    assert await _idempotent(redis, uuid.uuid4(), "measurements", "key", compute) is saved
