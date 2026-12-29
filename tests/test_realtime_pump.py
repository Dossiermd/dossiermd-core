"""The shared pub/sub pump (app/realtime.py) heals itself, with or without open streams.

A Redis blip used to kill the pump for good. The streams already open kept their own
20 s ping heartbeats (app/api/events.py), so no client ever reconnected and nothing
re-registered — the pump was only restarted by the NEXT stream to open. Every open tab and
phone silently stopped receiving "refetch this" hints until it happened to reconnect.

A half-open socket (a NAT / load-balancer idle drop with no RST) is worse: it raises nothing,
``get_message`` just keeps timing out, and the ARQ pool sets no ``health_check_interval`` (and
redis-py's pub/sub health check only SENDS a PING, it never notices a missing reply).

Pub/sub has no replay, so after a gap every stream that was open gets None in its queue: it ends,
and its client reconnects and refetches.

Exercised against a fake pub/sub (no Redis), like tests/test_scaling_infra.py.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app import realtime
from app.realtime import RealtimeSubscriber
from app.services import search_index

CHANNEL = "mm:events:fam1"


class FakeConnection:
    """The pub/sub's pooled socket. ``tls_half_open``: production Redis is rediss://, and a
    GRACEFUL close waits for the peer's TLS close_notify, which a half-open peer never sends —
    redis-py's disconnect() then times out (after socket_connect_timeout) and raises instead of
    returning. A ``nowait`` drop does not wait for the peer."""

    def __init__(self, *, tls_half_open: bool = False) -> None:
        self.tls_half_open = tls_half_open
        self.connected = True

    async def disconnect(self, nowait: bool = False) -> None:
        if not self.connected:
            return
        self.connected = False  # redis-py forgets its reader/writer in a finally either way
        if self.tls_half_open and not nowait:
            raise RedisTimeoutError("Timed out closing connection after 1")


class FakePubSub:
    """One pub/sub connection: plays back its own script (message dicts, or exceptions to
    raise). ``answers_ping=False`` is a half-open socket — the PING goes out, nothing returns.
    ``hangs_subscribing``: psubscribe never returns (a Redis that finished the TCP/TLS setup and
    then went silent mid-handshake; the ARQ pool sets no socket_timeout)."""

    def __init__(
        self,
        script: list | None = None,
        *,
        answers_ping: bool = True,
        tls_half_open: bool = False,
        hangs_subscribing: bool = False,
    ) -> None:
        self.script = list(script or [])
        self.answers_ping = answers_ping
        self.hangs_subscribing = hangs_subscribing
        self.connection = FakeConnection(tls_half_open=tls_half_open)
        self.patterns: list[str] = []
        self.pings = 0
        self.closed = False
        self.released = False  # the connection went back to the shared pool

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        # Mirrors redis-py PubSub.aclose(): disconnect, THEN release to the pool. A disconnect
        # that raises skips the release, so that pool slot stays "in use" for good.
        self.closed = True
        await self.connection.disconnect()
        self.released = True
        return False

    async def psubscribe(self, *patterns: str) -> None:
        if self.hangs_subscribing:
            await asyncio.Event().wait()
        self.patterns.extend(patterns)
        # Redis confirms the subscription, unless this connection is scripted to fail first.
        if not (self.script and isinstance(self.script[0], Exception)):
            self.script.insert(0, {"type": "psubscribe", "channel": b"mm:events:*", "data": 1})

    async def ping(self) -> None:
        self.pings += 1
        if self.answers_ping:
            # redis-py surfaces the reply to a subscribed-mode PING as a "pong" message.
            self.script.append({"type": "pong", "pattern": None, "channel": None, "data": b""})

    async def get_message(self, timeout=None):
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        await asyncio.sleep(0.005)
        return None


class FakeRedis:
    """Hands out the given connections in order, then healthy idle ones."""

    def __init__(self, connections: list[FakePubSub]) -> None:
        self.pending = list(connections)
        self.opened: list[FakePubSub] = []

    def pubsub(self) -> FakePubSub:
        conn = self.pending.pop(0) if self.pending else FakePubSub()
        self.opened.append(conn)
        return conn


def _msg(channel: str, data: str) -> dict:
    return {
        "type": "pmessage",
        "pattern": b"mm:events:*",
        "channel": channel.encode(),
        "data": data.encode(),
    }


def _cache_index(*families: str) -> None:
    for family in families:
        search_index._cache[family] = search_index.FamilySearchIndex(  # noqa: SLF001
            [], time.monotonic(), False
        )


def _tune(monkeypatch, **values: float) -> None:
    """Shrink the pump's timings so a test runs in milliseconds."""
    for name, value in values.items():
        monkeypatch.setattr(realtime, name, value)


async def _until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition never became true"
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_a_redis_error_keeps_delivering_to_a_stream_registered_before_it(monkeypatch):
    _tune(monkeypatch, _RETRY_FIRST=0.01)
    broken = FakePubSub([RedisConnectionError("Connection closed by server.")])
    healed = FakePubSub([_msg(CHANNEL, "after-the-blip")])
    redis = FakeRedis([broken, healed])
    sub = RealtimeSubscriber(redis)
    queue = sub.register([CHANNEL])  # an SSE stream open BEFORE the blip; it never re-registers
    try:
        assert await asyncio.wait_for(queue.get(), timeout=2) is None  # hints were lost
        assert await asyncio.wait_for(queue.get(), timeout=2) == "after-the-blip"
        assert broken.closed  # the dead connection was let go...
        assert healed.patterns == ["mm:events:*"]  # ...and a fresh one re-psubscribed
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_half_open_socket_is_caught_by_its_unanswered_ping_and_reopened(monkeypatch):
    _tune(monkeypatch, _PING_AFTER=0.05, _PONG_TIMEOUT=0.05, _RETRY_FIRST=0.01)
    half_open = FakePubSub(answers_ping=False)  # never raises, never delivers
    healed = FakePubSub([_msg(CHANNEL, "after-reopen")])
    redis = FakeRedis([half_open, healed])
    sub = RealtimeSubscriber(redis)
    await sub.ready()
    queue = sub.register([CHANNEL])
    try:
        assert await asyncio.wait_for(queue.get(), timeout=2) is None  # hints were lost
        assert await asyncio.wait_for(queue.get(), timeout=2) == "after-reopen"
        assert half_open.pings == 1  # one unanswered PING was the proof
        assert half_open.closed
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_half_open_tls_socket_is_dropped_so_its_pool_slot_comes_back(monkeypatch, caplog):
    # The pub/sub borrows its connection from the shared ARQ pool (max 50) that also serves
    # enqueue + publish_change. Closing a half-open TLS socket gracefully timed out BEFORE the
    # release, so every half-open detection kept one slot until "Too many connections".
    _tune(monkeypatch, _PING_AFTER=0.05, _PONG_TIMEOUT=0.05, _RETRY_FIRST=0.01)
    half_open = FakePubSub(answers_ping=False, tls_half_open=True)
    healed = FakePubSub([_msg(CHANNEL, "after-reopen")])
    redis = FakeRedis([half_open, healed])
    sub = RealtimeSubscriber(redis)
    caplog.set_level(logging.WARNING, logger="app.realtime")
    await sub.ready()
    queue = sub.register([CHANNEL])
    try:
        assert await asyncio.wait_for(queue.get(), timeout=2) is None  # hints were lost
        assert await asyncio.wait_for(queue.get(), timeout=2) == "after-reopen"
        assert half_open.released  # the slot went back to the pool...
        assert "no PONG" in caplog.text  # ...and the log names the real reason
        assert "Timed out closing" not in caplog.text
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_subscribe_that_never_completes_is_abandoned_and_retried(monkeypatch):
    # A reconnect landing on a Redis that finishes the TCP/TLS setup and then goes silent used
    # to hang in psubscribe forever: no error, so no retry was ever armed.
    _tune(monkeypatch, _PONG_TIMEOUT=0.05, _RETRY_FIRST=0.01)
    stuck = FakePubSub(hangs_subscribing=True)
    healed = FakePubSub([_msg(CHANNEL, "after-retry")])
    redis = FakeRedis([stuck, healed])
    sub = RealtimeSubscriber(redis)
    queue = sub.register([CHANNEL])
    try:
        assert await asyncio.wait_for(queue.get(), timeout=2) is None  # hints were lost
        assert await asyncio.wait_for(queue.get(), timeout=2) == "after-retry"
        assert stuck.closed
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_quiet_healthy_connection_answers_its_pings_and_is_kept(monkeypatch):
    # The health check must not turn a quiet family (no writes for a while) into reconnect churn.
    _tune(monkeypatch, _PING_AFTER=0.02, _PONG_TIMEOUT=0.02)
    quiet = FakePubSub()
    redis = FakeRedis([quiet])
    sub = RealtimeSubscriber(redis)
    queue = sub.register([CHANNEL])
    try:
        await _until(lambda: quiet.pings >= 3)
        assert redis.opened == [quiet]
        assert sub._task is not None and not sub._task.done()  # noqa: SLF001
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_reconnects_back_off_while_redis_is_down_and_start_over_once_it_answers(
    monkeypatch, caplog
):
    _tune(monkeypatch, _RETRY_FIRST=0.01, _RETRY_MAX=0.03)
    down = RedisConnectionError("Error 111 connecting to redis:6379. Connection refused.")
    redis = FakeRedis(
        [
            FakePubSub([down]),
            FakePubSub([down]),
            FakePubSub([down]),
            FakePubSub([_msg(CHANNEL, "back"), down]),  # heard from Redis, then dropped again
            FakePubSub([down]),
        ]
    )
    sub = RealtimeSubscriber(redis)
    caplog.set_level(logging.WARNING, logger="app.realtime")
    queue = sub.register([CHANNEL])
    try:
        assert await asyncio.wait_for(queue.get(), timeout=2) is None  # hints were lost
        assert await asyncio.wait_for(queue.get(), timeout=2) == "back"
        await _until(lambda: len(redis.opened) == 6)  # the sixth is the healthy one
        delays = [float(m) for m in re.findall(r"reconnecting in ([\d.]+)s", caplog.text)]
        # Doubling, capped at _RETRY_MAX; hearing from Redis resets it to the first step.
        assert delays == [0.01, 0.02, 0.03, 0.01, 0.02]
    finally:
        sub.unregister([CHANNEL], queue)
        await sub.aclose()


@pytest.mark.asyncio
async def test_it_keeps_reconnecting_and_drops_search_indexes_without_any_stream(monkeypatch):
    # An API process with no live-update stream still hears what other processes changed.
    _tune(monkeypatch, _RETRY_FIRST=0.01)
    down = RedisConnectionError("gone")
    healed = FakePubSub()
    redis = FakeRedis([FakePubSub([down]), FakePubSub([down]), healed])
    _cache_index("fam1", "fam2")
    sub = RealtimeSubscriber(redis)
    sub.start()
    try:
        await _until(lambda: len(redis.opened) == 3 and not healed.script)
        # Changes made while it was not listening are unknown, so nothing cached is kept.
        assert not search_index._cache  # noqa: SLF001
        _cache_index("fam1", "fam2")
        healed.script.append(_msg(CHANNEL, "not json"))
        healed.script.append(_msg(CHANNEL, '{"resource": "notifications", "family_id": "fam1"}'))
        healed.script.append(_msg(CHANNEL, '{"resource": "records", "family_id": "fam1"}'))
        await _until(lambda: "fam1" not in search_index._cache)  # noqa: SLF001
        assert "fam2" in search_index._cache  # noqa: SLF001
        assert len(redis.opened) == 3
    finally:
        await sub.aclose()
        search_index.clear_all()


@pytest.mark.asyncio
async def test_a_notification_keeps_the_search_index():
    conn = FakePubSub()
    sub = RealtimeSubscriber(FakeRedis([conn]))
    await sub.ready()
    _cache_index("fam1")
    queue = sub.register([CHANNEL])
    try:
        hint = '{"resource": "notifications", "family_id": "fam1"}'
        conn.script.append(_msg(CHANNEL, hint))
        assert await asyncio.wait_for(queue.get(), timeout=2) == hint
        assert "fam1" in search_index._cache  # noqa: SLF001
    finally:
        await sub.aclose()
        search_index.clear_all()


@pytest.mark.asyncio
async def test_after_a_gap_every_open_stream_is_ended_once_and_a_later_one_is_not(monkeypatch):
    _tune(monkeypatch, _RETRY_FIRST=5)
    first, second = FakePubSub(), FakePubSub()
    sub = RealtimeSubscriber(FakeRedis([first, second]))
    await sub.ready()
    one = sub.register([CHANNEL, "mm:events:user:u1"])
    full = sub.register(["mm:events:fam2"])
    try:
        first.script.append(_msg(CHANNEL, "before"))
        assert await asyncio.wait_for(one.get(), timeout=2) == "before"  # no signal at first start
        first.script.append(RedisConnectionError("gone"))
        await _until(lambda: first.closed)
        while not full.full():
            full.put_nowait("stale")
        assert one.empty()  # not before Redis is back: a refetch now would still miss hints
        await sub.ready()  # the next stream to open restarts the pump at once
        assert one.get_nowait() is None
        assert full.get_nowait() is None  # a stalled client's full queue cannot hide it
        assert full.empty()
        late = sub.register([CHANNEL])
        second.script.append(_msg(CHANNEL, "after"))
        assert await asyncio.wait_for(late.get(), timeout=2) == "after"
        assert one.get_nowait() == "after"
        await asyncio.sleep(0.05)
        assert one.empty() and late.empty()
    finally:
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_stream_opened_before_redis_confirms_is_ended_once_it_does(monkeypatch):
    # Its client refetched as it opened, so a hint published before the confirmation is lost.
    _tune(monkeypatch, _READY_WAIT=0.02, _RETRY_FIRST=0.05)
    sub = RealtimeSubscriber(FakeRedis([FakePubSub(hangs_subscribing=True)]))
    _tune(monkeypatch, _PONG_TIMEOUT=0.1)
    await sub.ready()  # bounded: a silent Redis does not hold the stream back for good
    queue = sub.register([CHANNEL])
    try:
        assert queue.empty()
        assert await asyncio.wait_for(queue.get(), timeout=2) is None
        await asyncio.sleep(0.05)
        assert queue.empty()
    finally:
        await sub.aclose()


@pytest.mark.asyncio
async def test_streams_ended_after_a_gap_do_not_take_the_new_subscription_with_them(monkeypatch):
    # A client that is opening while the old streams end must not be sent away again.
    _tune(monkeypatch, _RETRY_FIRST=5)
    first = FakePubSub()
    redis = FakeRedis([first])
    sub = RealtimeSubscriber(redis)
    await sub.ready()
    old = sub.register([CHANNEL])
    first.script.append(RedisConnectionError("gone"))
    await _until(lambda: first.closed)
    await sub.ready()  # a new client arrives; its stream is not registered yet
    assert old.get_nowait() is None
    sub.unregister([CHANNEL], old)  # the last registered stream leaves
    queue = sub.register([CHANNEL])
    try:
        redis.opened[1].script.append(_msg(CHANNEL, "after"))
        assert await asyncio.wait_for(queue.get(), timeout=2) == "after"
        assert len(redis.opened) == 2
    finally:
        await sub.aclose()


@pytest.mark.asyncio
async def test_a_stopped_pump_that_fails_late_leaves_the_new_subscription_alone():
    # Closing a half-open TLS socket raises after the cancellation, once a new pump may be running.
    old, new = FakePubSub(tls_half_open=True), FakePubSub()
    sub = RealtimeSubscriber(FakeRedis([old, new]))
    closing = asyncio.Event()

    async def close_late(nowait: bool = False) -> None:
        await closing.wait()
        raise RedisTimeoutError("Timed out closing connection after 1")

    old.connection.disconnect = close_late
    await sub.ready()
    stopped = sub._task  # noqa: SLF001
    sub.stop()
    await sub.ready()
    queue = sub.register([CHANNEL])
    try:
        closing.set()
        await asyncio.wait([stopped], timeout=2)
        assert sub._subscribed.is_set() and sub._retry is None  # noqa: SLF001
        assert not sub._missed and queue.empty()  # noqa: SLF001
    finally:
        await sub.aclose()
