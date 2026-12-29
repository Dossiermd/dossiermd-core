"""Real-time change events over Redis pub/sub.

When something changes in a family unit, the server publishes a small "this
resource changed, refetch it" event to a per-family Redis channel. Connected
clients subscribe via the SSE endpoint (``app/api/events.py``) and invalidate the
matching query — no polling. Redis is the backplane, so this fans out correctly
across multiple API processes/instances.

Events are intentionally tiny and carry NO sensitive data — just *what* changed
(``resource`` + ``family_id``), and ``origin``: the random id of the browser tab whose
request made the change. The stream compares it with its own tab's id and forwards only
``own: true``, never the id, so nobody learns which tab made someone else's change.
The client then refetches through the normal audited, access-controlled endpoints.
Publishing is best-effort: a realtime hiccup must never break the request that triggered it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from contextvars import ContextVar
from typing import Any
from weakref import WeakSet

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

EVENT_CHANNEL_PREFIX = "mm:events:"
_PUBLISH_TIMEOUT_S = 1

#: The web tab's random id, sent on its writes (web ``lib/eventOrigin.ts``): 32 hex characters.
#: Anything else is dropped, so no other text gets into an event.
EVENT_ORIGIN_HEADER = "X-Event-Origin"
EVENT_ORIGIN = re.compile(r"[0-9a-f]{32}")
_origin: ContextVar[str | None] = ContextVar("event_origin", default=None)


class EventOriginMiddleware:
    """Pure ASGI, so the value stays in the task that runs the route. The worker has none: what
    it publishes is nobody's own echo."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = Headers(scope=scope).get(EVENT_ORIGIN_HEADER, "")
        token = _origin.set(sent if EVENT_ORIGIN.fullmatch(sent) else None)
        try:
            await self.app(scope, receive, send)
        finally:
            _origin.reset(token)


def channel_for(family_id: uuid.UUID | str) -> str:
    return f"{EVENT_CHANNEL_PREFIX}{family_id}"


def user_channel(user_id: uuid.UUID | str) -> str:
    """A per-USER channel (distinct from the family channels) for user-scoped changes like the
    signed-in account's own profile — reaches only that user's open streams, not co-members."""
    return f"{EVENT_CHANNEL_PREFIX}user:{user_id}"


def search_channel(family_id: uuid.UUID | str) -> str:
    """Changes that only the API processes' search indexes need to hear: no stream listens."""
    return f"{EVENT_CHANNEL_PREFIX}search:{family_id}"


# Resources whose content feeds the transient search index (search_index.py). A mutation to any
# of these drops the family's cached index: in this process at once, and in every other API
# process when its subscriber hears the event. While Redis is down only the cache TTL bounds the
# others. Kept narrow so measurement/notification churn doesn't needlessly rebuild the index.
_SEARCH_ONLY = "search"
_SEARCH_INVALIDATING = frozenset(
    {
        "records",
        "supplements",
        "nutrition",
        "workouts",
        "events",
        "documents",
        "care-providers",
        "members",
        "lab-panels",
        _SEARCH_ONLY,
    }
)


def _drop_search_index(payload: str) -> None:
    """Forget the cached search index a published event makes stale (any process published it)."""
    from app.services import search_index

    try:
        event = json.loads(payload)
        if event["resource"] in _SEARCH_INVALIDATING:
            search_index.invalidate(event["family_id"])
    except (ValueError, TypeError, KeyError):
        return  # not one of ours


async def publish_change(redis, family_id: uuid.UUID | str, resource: str) -> None:
    """Tell subscribers that ``resource`` changed for ``family_id``.

    ``redis`` is an async Redis client (the shared ARQ pool) or ``None`` (no
    Redis / inline mode), in which case the SSE publish is a no-op — but the local
    search-index invalidation below still runs.
    """
    if resource in _SEARCH_INVALIDATING:
        # Lazy import: search_index pulls in the crypto/model stack; keep it out of realtime's
        # import path. invalidate() is sync + best-effort.
        from app.services import search_index

        search_index.invalidate(family_id)
    await _publish_family_event(redis, channel_for(family_id), family_id, resource)


async def publish_search_change(redis: Any, family_id: uuid.UUID | str) -> None:
    """Drop the family's search index in every API process, without telling any client."""
    from app.services import search_index

    search_index.invalidate(family_id)
    await _publish_family_event(redis, search_channel(family_id), family_id, _SEARCH_ONLY)


async def _publish_family_event(
    redis: Any, channel: str, family_id: uuid.UUID | str, resource: str
) -> None:
    if redis is None:
        return
    try:
        event = {"resource": resource, "family_id": str(family_id)}
        if origin := _origin.get():
            event["origin"] = origin
        payload = json.dumps(event)
        # Runs after the caller's commit: a half-open Redis must not hold the write's answer,
        # not even for the shared pool's longer timeout.
        async with asyncio.timeout(_PUBLISH_TIMEOUT_S):
            await redis.publish(channel, payload)
    except Exception as exc:  # noqa: BLE001 - realtime is best-effort
        logger.debug("event publish failed (%s); ignoring", exc)


#: Set on a session whose readings changed the series name of a calendar reminder.
REMINDERS_RESPELLED = "reminders_respelled"


async def publish_respelled_reminders(session, redis, family_id: uuid.UUID | str) -> None:
    """After the commit of new readings: refresh open calendars and bells if they changed a
    reminder."""
    if session.info.pop(REMINDERS_RESPELLED, False):
        await publish_change(redis, family_id, "events")
        await publish_change(redis, family_id, "notifications")


async def publish_user_change(redis, user_id: uuid.UUID | str, resource: str) -> None:
    """Tell a user's OWN devices that a user-scoped resource (e.g. their profile) changed, so an
    open session on another device refetches it live. The payload has NO ``family_id`` (that's how
    the client tells a user event from a family one). Best-effort, like :func:`publish_change`."""
    if redis is None:
        return
    try:
        payload = json.dumps({"resource": resource})
        async with asyncio.timeout(_PUBLISH_TIMEOUT_S):
            await redis.publish(user_channel(user_id), payload)
    except Exception as exc:  # noqa: BLE001 - realtime is best-effort
        logger.debug("user event publish failed (%s); ignoring", exc)


# --- Shared per-process pub/sub subscriber (SSE fan-out) --------------------------
#
# Each open SSE stream used to pin its OWN dedicated Redis pub/sub connection on the
# shared pool — N connected clients = N Redis connections. Instead, ONE background
# task per process psubscribes to `mm:events:*` and demultiplexes messages to a small
# asyncio.Queue per stream, so client count no longer drives Redis connection count.
# The API process starts it with its Redis connection (app/main.py) and keeps it running
# without streams too, because it also drops the search indexes other processes made stale.

_EVENT_PATTERN = f"{EVENT_CHANNEL_PREFIX}*"
# Per-stream buffer. Events are tiny "refetch this" hints; a stalled client that
# overflows its queue just misses a hint (it refetches on the next one anyway).
_QUEUE_MAX = 100

# Self-healing. The open SSE streams send their own ping heartbeats, so their clients
# never notice a dead pump and never reconnect — the pump has to heal itself.
# - A Redis restart / network blip raises out of get_message: reconnect with backoff.
# - A half-open socket (NAT / load-balancer idle drop, no RST) raises NOTHING: reads just
#   time out forever. The ARQ pool sets no health_check_interval, and redis-py's pub/sub
#   health check only SENDS a PING anyway — it never notices the reply not coming. So when
#   the connection has been quiet we PING it ourselves and treat a missing PONG as dead.
_READ_TIMEOUT = 5.0  # one get_message wait
_PING_AFTER = 15.0  # nothing heard from Redis this long → PING the pub/sub connection
_PONG_TIMEOUT = 10.0  # that PING (or the psubscribe handshake) unanswered this long → dead
_RETRY_FIRST = 1.0  # reconnect backoff: 1 s, 2 s, 4 s … capped; reset once Redis answers
_RETRY_MAX = 30.0
_READY_WAIT = 2.0  # how long opening a stream waits for Redis to confirm the subscription
# Pub/sub has no replay: hints published while nothing is subscribed are lost. Once Redis confirms
# the subscription, every stream that was open without one gets a None in its queue and ends
# (app/api/events.py). Its client reconnects on its own jittered backoff and refetches, as after
# any drop. Not before the confirmation: a client sent away earlier would refetch too soon.


class RealtimeSubscriber:
    """Demultiplexes ``mm:events:*`` pub/sub messages to per-stream queues.

    ``register`` returns a queue that receives the payloads published to any of the
    given channels; ``unregister`` stops delivery. The single pump task runs from ``start``
    (or the first stream) until shutdown. If Redis fails under it, the pump re-arms itself
    after a backoff (a new stream restarts it at once). Once Redis is back it drops every
    cached search index and puts None in the queue of every stream that may have lost a
    hint: that stream must end."""

    def __init__(self, redis) -> None:
        self.redis = redis
        self._queues: dict[str, set[asyncio.Queue[str | None]]] = {}
        self._subscribed = asyncio.Event()  # Redis has confirmed the running pump's subscription
        # Streams open without a subscription (weak: a stream that ended meanwhile drops out).
        self._missed: WeakSet[asyncio.Queue[str | None]] = WeakSet()
        self._task: asyncio.Task[None] | None = None
        self._retry: asyncio.TimerHandle | None = None  # pending backoff reconnect
        self._backoff = _RETRY_FIRST  # next reconnect delay; doubles per failure

    def register(self, channels: list[str]) -> asyncio.Queue[str | None]:
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=_QUEUE_MAX)
        for ch in channels:
            self._queues.setdefault(ch, set()).add(queue)
        if not self._subscribed.is_set():
            self._missed.add(queue)
        self.start()
        return queue

    async def ready(self) -> None:
        """Wait (bounded) until Redis has confirmed the subscription. Call it before a stream
        opens: the client refetches as it opens, so a hint must not be lost after that. If Redis
        does not answer in time the stream opens anyway and ends once it does."""
        self.start()
        try:
            await asyncio.wait_for(self._subscribed.wait(), _READY_WAIT)
        except TimeoutError:
            pass

    def start(self) -> None:
        """Run the pump unless it is already running (a pending backoff is skipped)."""
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._pump())

    def unregister(self, channels: list[str], queue: asyncio.Queue[str | None]) -> None:
        for ch in channels:
            subs = self._queues.get(ch)
            if subs is None:
                continue
            subs.discard(queue)
            if not subs:
                self._queues.pop(ch, None)

    def _end_missed(self) -> None:
        """End every stream that was open without a subscription (its queued hints go too)."""
        missed, self._missed = self._missed, WeakSet()
        for queue in missed:
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)

    def stop(self) -> None:
        """Cancel the pump task and any pending reconnect (no await — safe from sync
        cleanup paths)."""
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        self._subscribed.clear()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()

    async def aclose(self) -> None:
        """Clean shutdown: cancel the pump and wait for it to finish."""
        self._queues.clear()
        task = self._task
        self.stop()  # cancels the pump and any pending reconnect
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001, S110 — shutdown is best-effort
                pass

    async def _pump(self) -> None:
        from app.services import search_index

        try:
            async with self.redis.pubsub() as pubsub:
                # Bounded here too, whatever pool this was given: a Redis that finishes the
                # TCP/TLS setup and then goes silent raises no error, so no reconnect would ever
                # be armed. Timing out drops that socket (redis-py disconnects on cancel) and
                # goes through the backoff below.
                await asyncio.wait_for(pubsub.psubscribe(_EVENT_PATTERN), _PONG_TIMEOUT)
                loop = asyncio.get_running_loop()
                heard = loop.time()  # last reply of any kind (a PONG counts)
                pinged: float | None = None  # when the unanswered PING went out
                while True:
                    message = await pubsub.get_message(timeout=_READ_TIMEOUT)
                    now = loop.time()
                    if message:
                        heard, pinged = now, None
                        if message.get("type") == "psubscribe":
                            self._subscribed.set()
                            search_index.invalidate_all()  # changes nobody heard until now
                            self._end_missed()
                        else:
                            self._backoff = _RETRY_FIRST
                    elif pinged is None:
                        if now - heard >= _PING_AFTER:
                            await pubsub.ping()
                            pinged = now
                    elif now - pinged >= _PONG_TIMEOUT:
                        # Drop the socket WITHOUT the graceful close first. Over TLS (prod is
                        # rediss://) that close waits for the peer's close_notify, which a
                        # half-open peer never sends: aclose() would time out before releasing
                        # the connection, leaking one slot of the shared ARQ pool per detection.
                        if pubsub.connection is not None:
                            await pubsub.connection.disconnect(nowait=True)
                        raise ConnectionError("no PONG from Redis; pub/sub connection is dead")
                    if not message or message.get("type") not in ("message", "pmessage"):
                        continue
                    channel = message.get("channel")
                    if isinstance(channel, bytes):
                        channel = channel.decode()
                    data = message.get("data")
                    if isinstance(data, bytes):
                        data = data.decode()
                    _drop_search_index(data)
                    for queue in tuple(self._queues.get(channel, ())):
                        try:
                            queue.put_nowait(data)
                        except asyncio.QueueFull:
                            pass  # stalled client misses one refetch hint — harmless
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — re-armed below
            if self._task is not asyncio.current_task():
                return  # stopped: closing a dead socket raised instead of our cancellation
            self._subscribed.clear()
            for queues in self._queues.values():
                self._missed.update(queues)
            delay = self._backoff
            self._backoff = min(_RETRY_MAX, delay * 2)
            reason = str(exc) or type(exc).__name__  # a bare TimeoutError() has no message
            logger.warning(
                "realtime subscriber lost Redis (%s); reconnecting in %gs", reason, delay
            )
            self._retry = asyncio.get_running_loop().call_later(delay, self.start)


_subscriber: RealtimeSubscriber | None = None


def get_subscriber(redis) -> RealtimeSubscriber:
    """The process-wide shared subscriber for ``redis`` (recreated if the client
    instance changes, e.g. app restarts in tests)."""
    global _subscriber
    if _subscriber is None or _subscriber.redis is not redis:
        if _subscriber is not None:
            _subscriber.stop()
        _subscriber = RealtimeSubscriber(redis)
    return _subscriber


async def close_subscriber() -> None:
    """Shut the shared subscriber down (app shutdown)."""
    global _subscriber
    sub, _subscriber = _subscriber, None
    if sub is not None:
        await sub.aclose()
