"""The actual /events routes on real PostgreSQL and real Redis.

Needs an explicit disposable ``DM_TEST_DATABASE_URL`` at the worktree head and
``DM_TEST_REDIS_URL``:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... python -m pytest -p no:cacheprovider \
      -W ignore tests/test_events_pg.py

The POST mint and the membership DELETE go through the real ASGI app. GET admission runs
the real route through a bounded ASGI driver (``OpenStream``): HTTPX's ASGI transport
buffers an endless response, so a live stream is never read with ``client.get``. Real Redis
subscriptions are awaited before publishing; there are no readiness sleeps.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select, text

from app import db
from app.api import events as events_api
from app.models import AuthSession, Membership, SseTicket
from app.models.family import Role
from app.realtime import close_subscriber, get_subscriber, publish_change
from app.services import sse_tickets
from tests.pg_races import is_account_row_lock
from tests.test_auth_session_end import _register

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.foundation_redis,
    pytest.mark.security_foundation,
    pytest.mark.asyncio,
]
REFUSAL = {
    "code": "sse_ticket_invalid",
    "message": "Event stream unavailable. Reconnect to try again.",
}
WATCHDOG = 5.0


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass
class OpenStream:
    """One GET /events through the real ASGI app; frames are read from the send hook."""

    app: object
    query: list[tuple[str, str]]
    on_start: object = None
    sent: asyncio.Queue = field(default_factory=asyncio.Queue)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    status: int | None = None
    headers: list[tuple[bytes, bytes]] = field(default_factory=list)
    finished: bool = False
    task: asyncio.Task | None = None
    _requested: bool = False

    async def _receive(self):
        if not self._requested:
            self._requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.disconnected.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message):
        if message["type"] == "http.response.start" and self.on_start is not None:
            await self.on_start(message)
        await self.sent.put(message)

    def start(self) -> OpenStream:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events",
            "raw_path": b"/events",
            "root_path": "",
            "query_string": urlencode(self.query).encode(),
            "headers": [(b"host", b"test")],
            "client": ("203.0.113.9", 4242),
            "server": ("test", 80),
        }
        self.task = asyncio.create_task(self.app(scope, self._receive, self._send))
        return self

    async def _next(self):
        async with asyncio.timeout(WATCHDOG):
            message = await self.sent.get()
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = list(message.get("headers", []))
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            self.finished = True
        return message

    async def response_start(self) -> int:
        while self.status is None:
            await self._next()
        return self.status

    async def body(self) -> str:
        """The next non-empty body chunk (bounded)."""
        await self.response_start()
        while True:
            message = await self._next()
            chunk = message.get("body", b"")
            if chunk or self.finished:
                return chunk.decode()

    async def first_comment(self) -> str:
        return await self.body()

    async def next_data(self) -> str:
        while True:
            chunk = await self.body()
            if not chunk.startswith((":", "event: ping")) or self.finished:
                return chunk

    async def close(self) -> None:
        self.disconnected.set()
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


@dataclass
class EventCase:
    client: object
    harness: object
    redis: object
    app: object
    token: str
    session_id: str
    user_id: uuid.UUID
    family_id: uuid.UUID

    async def mint(self, token: str | None = None) -> str:
        __tracebackhide__ = True
        resp = await self.client.post("/events/ticket", headers=_auth(token or self.token))
        assert resp.status_code == 200, "ticket mint failed"
        return resp.json()["ticket"]

    def open(self, raw: str, **kwargs) -> OpenStream:
        return OpenStream(self.app, [("ticket", raw)], **kwargs).start()

    async def row(self, raw: str) -> SseTicket | None:
        async with self.harness.observer() as session:
            row = await session.scalar(
                select(SseTicket).where(SseTicket.secret_hash == sse_tickets.hash_ticket(raw))
            )
            if row is not None:
                session.expunge(row)  # the closing rollback would expire it
            return row

    async def read_session(self) -> AuthSession:
        async with self.harness.observer() as session:
            row = await session.get(AuthSession, uuid.UUID(self.session_id))
            # Closing the observer rolls back and would expire the row: hand out a loaded copy.
            session.expunge(row)
            return row


@pytest.fixture
def event_case(pg_client, pg_race, monkeypatch):
    """Factory: enforced settings, the real app with app Redis, one signed-in patient."""
    from redis.asyncio import Redis

    from app.main import app
    from tests.capability_pg import enforce_sessions

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.fail("foundation_redis needs DM_TEST_REDIS_URL", pytrace=False)

    @asynccontextmanager
    async def make(email_prefix: str = "sse-pg"):
        enforce_sessions(monkeypatch)
        redis = Redis.from_url(url)
        monkeypatch.setattr(app.state, "redis", redis, raising=False)
        body = await _register(pg_client, f"{email_prefix}-{uuid.uuid4().hex}@example.com", "dev-1")
        me = (await pg_client.get("/me", headers=_auth(body["access_token"]))).json()
        try:
            yield EventCase(
                pg_client,
                pg_race,
                redis,
                app,
                body["access_token"],
                body["session_id"],
                uuid.UUID(me["id"]),
                uuid.UUID(me["units"][0]["id"]),
            )
        finally:
            await close_subscriber()
            await redis.aclose()

    return make


async def _subscribed(redis) -> None:
    """Wait for the shared subscriber's real psubscribe acknowledgement (no sleeps)."""
    async with asyncio.timeout(WATCHDOG):
        while True:
            counts = await redis.execute_command("PUBSUB", "NUMPAT")
            if counts:
                return
            await asyncio.sleep(0)


async def test_replayed_ticket_is_refused_without_ending_session(event_case):
    async with event_case() as c:
        raw = await c.mint()
        stream = c.open(raw)
        try:
            assert await stream.first_comment() == ": connected\n\n"
            response = await c.client.get("/events", params={"ticket": raw})
            assert response.status_code == 401
            assert response.json()["detail"] == REFUSAL
            assert (await c.read_session()).revoked_at is None
        finally:
            await stream.close()


@pytest.mark.parametrize("first", ["a", "b"])
async def test_two_gets_one_stream_pg(event_case, monkeypatch, first):
    """One ticket, two real admissions: one committed winner; the loser waits on the real
    account lock and then refuses. The 200 is sent only after the consume committed."""
    async with event_case() as c:
        raw = await c.mint()
        before = await c.read_session()
        held = c.harness.checkpoint("admit-held")
        held.start.set()
        real_factory = db.SessionLocal
        commits = {"armed": True}

        def factory():
            session = real_factory()
            real_commit = session.commit

            async def commit():
                if commits["armed"] and session.info.get("spent"):
                    commits["armed"] = False
                    await held.pause()
                await real_commit()

            real_execute = session.execute

            async def execute(statement, *args, **kwargs):
                result = await real_execute(statement, *args, **kwargs)
                if str(statement).startswith("UPDATE sse_tickets"):
                    session.info["spent"] = True
                return result

            session.commit = commit
            session.execute = execute
            return session

        factory.kw = real_factory.kw
        monkeypatch.setattr(db, "SessionLocal", factory)

        async def committed_before_headers(message):
            if message["status"] == 200:
                row = await c.row(raw)
                assert row.consumed_at is not None, "200 sent before the consume committed"

        streams = {
            label: OpenStream(c.app, [("ticket", raw)], on_start=committed_before_headers)
            for label in ("a", "b")
        }
        second = "b" if first == "a" else "a"
        try:
            streams[first].start()
            await asyncio.wait_for(held.arrived.wait(), WATCHDOG)
            streams[second].start()
            async with c.harness.observer() as observer, asyncio.timeout(WATCHDOG):
                while not any(
                    is_account_row_lock(query)
                    for query in await observer.scalars(
                        text("SELECT query FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
                    )
                ):
                    # pg_stat_activity is a per-transaction snapshot: end it before re-polling.
                    await observer.rollback()
                    await asyncio.sleep(0)
                # The winner's UPDATE ran but is not committed: no observer sees it spent.
                assert (await c.row(raw)).consumed_at is None
            held.release.set()
            statuses = sorted([await s.response_start() for s in streams.values()])
            assert statuses == [200, 401]
            winner = next(s for s in streams.values() if s.status == 200)
            assert await winner.first_comment() == ": connected\n\n"
            async with c.harness.observer() as observer:
                assert (
                    await observer.scalar(
                        select(func.count())
                        .select_from(SseTicket)
                        .where(SseTicket.user_id == c.user_id, SseTicket.consumed_at.is_not(None))
                    )
                    == 1
                )
            after = await c.read_session()
            assert after.current_generation == before.current_generation
            assert after.idle_expires_at == before.idle_expires_at
            assert after.revoked_at is None
        finally:
            held.release.set()
            for stream in streams.values():
                await stream.close()


async def _second_member(c) -> tuple[str, uuid.UUID]:
    """A removable co-member of ``c``'s family, with its own live session and family."""
    body = await _register(c.client, f"sse-member-{uuid.uuid4().hex}@example.com", "dev-2")
    me = (await c.client.get("/me", headers=_auth(body["access_token"]))).json()
    member_id = uuid.UUID(me["id"])
    async with c.harness.observer() as session:
        session.add(Membership(user_id=member_id, family_id=c.family_id, role=Role.member))
        await session.commit()
    return body["access_token"], uuid.UUID(me["units"][0]["id"])


@pytest.mark.parametrize("trigger", ["hint", "heartbeat"])
async def test_removed_family_cannot_emit_after_fresh_authorization(
    event_case, monkeypatch, trigger
):
    async with event_case("sse-owner") as c:
        member_token, own_family = await _second_member(c)
        member_id = uuid.UUID((await c.client.get("/me", headers=_auth(member_token))).json()["id"])
        clock = {"now": 0.0}
        monkeypatch.setattr(events_api, "_clock", lambda: clock["now"])
        if trigger == "heartbeat":
            # An open stream arms its wait with the interval when the wait begins, so a moved
            # clock cannot shorten a wait already running: use a short real interval.
            monkeypatch.setattr(events_api, "_HEARTBEAT_SECONDS", 0.3)
        target = c.open(await c.mint(member_token))
        owner = c.open(await c.mint())
        pause = c.harness.checkpoint("before-scope")
        real_scope = events_api._current_scope
        armed = {"on": False}

        async def paused_scope(grant):
            if armed["on"] and grant.authority.user_id == member_id:
                armed["on"] = False
                await pause.pause()
            return await real_scope(grant)

        monkeypatch.setattr(events_api, "_current_scope", paused_scope)
        try:
            assert await target.first_comment() == ": connected\n\n"
            assert await owner.first_comment() == ": connected\n\n"
            await _subscribed(c.redis)
            armed["on"] = True
            pause.start.set()
            if trigger == "hint":
                await publish_change(c.redis, c.family_id, "records")  # the removed-family sentinel
            else:
                clock["now"] = 21.0  # the heartbeat deadline, whatever the traffic
            await asyncio.wait_for(pause.arrived.wait(), WATCHDOG)
            removed = await c.client.delete(
                f"/families/{c.family_id}/memberships/{member_id}", headers=_auth(c.token)
            )
            assert removed.status_code == 204, removed.text
            async with c.harness.observer() as observer:
                assert (
                    await observer.scalar(
                        select(func.count())
                        .select_from(Membership)
                        .where(Membership.user_id == member_id, Membership.family_id == c.family_id)
                    )
                    == 0
                )
            await publish_change(c.redis, c.family_id, "documents")  # queued stale hint
            pause.release.set()
            await publish_change(c.redis, own_family, "journal")  # the surviving marker
            frame = await target.next_data()
            # The removal's own hint to the removed person; it names no family.
            assert json.loads(frame.removeprefix("data: ")) == {"resource": "profile"}
            frame = await target.next_data()
            assert json.loads(frame.removeprefix("data: ")) == {
                "resource": "journal",
                "family_id": str(own_family),
            }
            # The co-member's own stream still receives its family's hints.
            owner_frame = await owner.next_data()
            assert json.loads(owner_frame.removeprefix("data: "))["family_id"] == str(c.family_id)
            # Only the co-member's queue is still registered on the removed family's channel.
            channels = get_subscriber(c.redis)._queues
            assert len(channels.get(f"mm:events:{c.family_id}", set())) == 1
        finally:
            pause.release.set()
            await target.close()
            await owner.close()


async def test_idle_stream_holds_no_sql_connection_and_cleans_up(event_case):
    async with event_case() as c:
        pool = c.harness.engine.pool
        baseline = pool.checkedout()
        stream = c.open(await c.mint())
        try:
            assert await stream.first_comment() == ": connected\n\n"
            # Idle after the connected frame: no checkout held across the wait.
            assert pool.checkedout() == baseline
        finally:
            await stream.close()
        assert pool.checkedout() == baseline
        assert not get_subscriber(c.redis)._queues


async def test_a_lost_redis_connection_ends_the_open_stream(event_case):
    """Hints published while the subscriber is away are gone, so the stream ends once Redis has
    the subscriber back, and the client's next stream delivers again."""
    async with event_case() as c:
        stream = c.open(await c.mint())
        after = None
        try:
            assert await stream.first_comment() == ": connected\n\n"
            await _subscribed(c.redis)
            assert await c.redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub") == 1
            assert await stream.next_data() == ""
            assert stream.finished
            after = c.open(await c.mint())
            assert await after.first_comment() == ": connected\n\n"
            await _subscribed(c.redis)
            await publish_change(c.redis, c.family_id, "records")
            frame = await after.next_data()
            assert json.loads(frame.removeprefix("data: "))["resource"] == "records"
        finally:
            await stream.close()
            if after is not None:
                await after.close()


@pytest.mark.parametrize("revoke", ["session", "device", "account"])
async def test_revoked_authority_ends_an_open_stream(event_case, monkeypatch, revoke):
    from app.services import sessions as core

    async with event_case() as c:
        clock = {"now": 0.0}
        monkeypatch.setattr(events_api, "_clock", lambda: clock["now"])
        stream = c.open(await c.mint())
        try:
            assert await stream.first_comment() == ": connected\n\n"
            async with c.harness.observer() as session:
                row = await session.get(AuthSession, uuid.UUID(c.session_id))
                # The session operations need a dedicated clean session: end the read first.
                row_id, row_device, row_created = row.id, row.device_id, row.created_at
                await session.rollback()
                if revoke == "session":
                    await core.revoke_chain(
                        session,
                        session_id=row_id,
                        realm="user",
                        principal_id=c.user_id,
                        reason="logout",
                        now=row_created,
                    )
                elif revoke == "device":
                    await core.revoke_device_chains(
                        session,
                        user_id=c.user_id,
                        device_id=row_device,
                        now=row_created,
                        reason="fixture_revoke",
                    )
                    await session.commit()
                else:
                    await core.revoke_all(
                        session, user_id=c.user_id, now=row_created, reason="reset"
                    )
                    await session.commit()
            await _subscribed(c.redis)
            await publish_change(c.redis, c.family_id, "records")
            # Revoked authority yields no further data: the stream ends instead.
            async with asyncio.timeout(WATCHDOG):
                while not stream.finished:
                    message = await stream._next()
                    assert not message.get("body", b"").startswith(b"data:")
        finally:
            await stream.close()
