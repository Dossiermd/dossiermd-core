"""SSE admission with one-use tickets and live-stream authority.

Real routes and the real ticket service on SQLite with a fake Redis subscriber (host
feedback). The lock/commit races, the real Redis subscriber and the real membership DELETE
race are proven on PostgreSQL in tests/test_events_pg.py.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from starlette.datastructures import Headers, QueryParams

from app import db
from app.api import events as events_api
from app.models import AuthSession, Membership, SseTicket, User
from app.realtime import channel_for, user_channel
from app.security.tokens import decode_token
from app.services import sse_tickets
from tests.quota_cases import legacy_create_unit
from tests.test_auth_session_end import _register
from tests.test_sessions_pg import secret_absent

REFUSAL = {
    "code": "sse_ticket_invalid",
    "message": "Event stream unavailable. Reconnect to try again.",
}
# Canonical opaque values that were never issued.
UNISSUED = "A" * 43


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def enforced(monkeypatch):
    """Enforce sessions (live-update tickets need a live session); monkeypatch restores prepare."""
    from tests.capability_pg import enforce_sessions

    enforce_sessions(monkeypatch)


async def _signed_in(client, email: str, device: str = "sse-device-0001") -> dict:
    return await _register(client, email, device)


async def _ticket(client, access_token: str) -> str:
    resp = await client.post("/events/ticket", headers=_auth(access_token))
    assert resp.status_code == 200, resp.text
    return resp.json()["ticket"]


async def _row(raw: str) -> SseTicket | None:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    # An unguarded observer: it must read through a pending restore marker too.
    async with async_sessionmaker(db.SessionLocal.kw["bind"])() as session:
        return await session.scalar(
            select(SseTicket).where(SseTicket.secret_hash == sse_tickets.hash_ticket(raw))
        )


def _no_store(headers) -> None:
    __tracebackhide__ = True
    assert headers.get_list("cache-control") == ["no-store, private"]
    vary = [v.strip().lower() for value in headers.get_list("vary") for v in value.split(",")]
    assert vary.count("authorization") == 1 and vary.count("cookie") == 1


def _refused(resp) -> None:
    __tracebackhide__ = True
    assert resp.status_code == 401, resp.text
    assert resp.json() == {"detail": REFUSAL}
    _no_store(resp.headers)


# --- mint --------------------------------------------------------------------------------


async def test_mint_returns_an_opaque_ticket_stored_only_as_a_hash(client, enforced):
    body = await _signed_in(client, "sse-mint@example.com")
    resp = await client.post("/events/ticket", headers=_auth(body["access_token"]))
    assert resp.status_code == 200, resp.text
    _no_store(resp.headers)
    raw = resp.json()["ticket"]
    assert len(raw) == 43 and "." not in raw
    row = await _row(raw)
    assert row is not None and row.consumed_at is None
    assert str(row.session_id) == body["session_id"]
    secret_absent(raw, repr(row))
    secret_absent(raw, json.dumps({k: str(v) for k, v in vars(row).items()}))


async def test_mint_requires_the_bearer(client, enforced):
    assert (await client.post("/events/ticket")).status_code == 401


# --- admission refusals ------------------------------------------------------------------


def _bad_queries(valid: str, access: str, refresh: str) -> dict[str, list[tuple[str, str]]]:
    return {
        "missing": [],
        "token_alone": [("token", valid)],
        "token_and_ticket": [("ticket", valid), ("token", valid)],
        "duplicate": [("ticket", valid), ("ticket", valid)],
        "empty": [("ticket", "")],
        "short": [("ticket", valid[:42])],
        "overlong": [("ticket", valid + "A")],
        "non_canonical": [("ticket", "A" * 42 + "B")],
        "padded": [("ticket", valid[:42] + "=")],
        "unissued": [("ticket", UNISSUED)],
        "access_jwt": [("ticket", access)],
        "refresh": [("ticket", refresh)],
    }


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "token_alone",
        "token_and_ticket",
        "duplicate",
        "empty",
        "short",
        "overlong",
        "non_canonical",
        "padded",
        "unissued",
        "access_jwt",
        "refresh",
    ],
)
async def test_legacy_query_and_bearer_cannot_open_stream(client, enforced, monkeypatch, case):
    from app.main import app

    # Redis present, so even a canonical unissued ticket reaches the store and is refused.
    monkeypatch.setattr(app.state, "redis", object(), raising=False)
    body = await _signed_in(client, f"sse-refuse-{case}@example.com")
    valid = await _ticket(client, body["access_token"])
    query = _bad_queries(valid, body["access_token"], body["refresh_token"])[case]
    resp = await client.get("/events", params=query, headers=_auth(body["access_token"]))
    _refused(resp)
    for _, value in query:
        if value:
            secret_absent(value, resp.text)
    # Refused before any lookup: the valid ticket is still unspent and the session lives.
    assert (await _row(valid)).consumed_at is None
    assert (await client.get("/me", headers=_auth(body["access_token"]))).status_code == 200
    async with db.SessionLocal() as session:
        chain = await session.get(AuthSession, uuid.UUID(body["session_id"]))
        assert chain.revoked_at is None


async def test_ticket_minted_before_a_device_revocation_is_refused(client, enforced, monkeypatch):
    from app.main import app

    monkeypatch.setattr(app.state, "redis", object(), raising=False)
    owner = await _signed_in(client, "sse-ticket-revoke@example.com", "sse-device-aaaa")
    other = await client.post(
        "/auth/login",
        json={"email": "sse-ticket-revoke@example.com", "password": "correct horse battery staple"},
        headers={"X-Device-Id": "sse-device-bbbb"},
    )
    assert other.status_code == 200, other.text
    raw = await _ticket(client, other.json()["access_token"])
    devices = (await client.get("/me/devices", headers=_auth(owner["access_token"]))).json()
    device_b = next(d for d in devices if not d["current"])
    revoke = await client.post(
        f"/me/devices/{device_b['id']}/revoke", headers=_auth(owner["access_token"])
    )
    assert revoke.status_code == 204, revoke.text
    # A stream refusal, never the session's own `device_revoked` code; nothing is spent.
    _refused(await client.get("/events", params={"ticket": raw}))
    assert (await _row(raw)).consumed_at is None


async def test_ticket_cannot_authenticate_other_api_routes(client, enforced):
    body = await _signed_in(client, "sse-other-routes@example.com")
    raw = await _ticket(client, body["access_token"])
    assert (await client.get("/me", headers=_auth(raw))).status_code == 401
    assert (await client.post("/events/ticket", headers=_auth(raw))).status_code == 401
    assert (await client.get("/me", params={"ticket": raw})).status_code == 401
    assert (await _row(raw)).consumed_at is None


async def test_without_redis_admission_is_unavailable_and_spends_nothing(client, enforced):
    body = await _signed_in(client, "sse-noredis@example.com")
    raw = await _ticket(client, body["access_token"])
    resp = await client.get("/events", params={"ticket": raw})
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"]["code"] == "realtime_unavailable"
    assert resp.headers["retry-after"] == "5"
    _no_store(resp.headers)
    assert (await _row(raw)).consumed_at is None


# --- the stream, called directly with a fake shared subscriber ---------------------------


class FakeSubscriber:
    def __init__(self):
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.registered: list[str] = []
        self.unregister = Mock(side_effect=self._unregister)

    async def ready(self):
        assert not self.registered  # subscribed before the stream opens

    def register(self, channels):
        self.registered = list(channels)
        return self.queue

    def _unregister(self, channels, queue):
        for channel in channels:
            if channel in self.registered:
                self.registered.remove(channel)


def _request(raw: str, headers: dict[str, str] | None = None, origin: str = ""):
    return SimpleNamespace(
        query_params=QueryParams([("ticket", raw)] + ([("origin", origin)] if origin else [])),
        headers=Headers(headers or {}),
        app=SimpleNamespace(state=SimpleNamespace(redis=object())),
        is_disconnected=AsyncMock(return_value=False),
    )


async def _open(monkeypatch, raw: str, headers: dict[str, str] | None = None, origin: str = ""):
    subscriber = FakeSubscriber()
    monkeypatch.setattr(events_api, "get_subscriber", lambda _: subscriber)
    response = await events_api.events(_request(raw, headers, origin), raw)
    raw_headers = dict(response.headers)
    assert raw_headers["cache-control"] == "no-store, private"
    assert raw_headers["x-accel-buffering"] == "no"
    stream = response.body_iterator
    assert await anext(stream) == ": connected\n\n"
    assert await anext(stream) == "event: ping\ndata: {}\n\n"
    return stream, subscriber


async def _ended(stream) -> None:
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stream), timeout=1)


def _family_hint(family_id) -> str:
    return json.dumps({"resource": "records", "family_id": str(family_id)})


async def _me(client, token):
    return (await client.get("/me", headers=_auth(token))).json()


async def test_ticket_is_one_use_on_the_actual_route(client, enforced, monkeypatch):
    body = await _signed_in(client, "sse-one-use@example.com")
    raw = await _ticket(client, body["access_token"])
    stream, subscriber = await _open(monkeypatch, raw)
    try:
        me = await _me(client, body["access_token"])
        family = me["units"][0]["id"]
        assert subscriber.registered == [user_channel(me["id"]), channel_for(family)]
        assert (await _row(raw)).consumed_at is not None
        # The replay is the fixed refusal and never touches the session.
        with pytest.raises(HTTPException) as replay:
            await events_api.events(_request(raw), raw)
        assert replay.value.status_code == 401 and replay.value.detail == REFUSAL
        assert (await client.get("/me", headers=_auth(body["access_token"]))).status_code == 200
    finally:
        await stream.aclose()
    subscriber.unregister.assert_called()


async def test_header_binding_uses_install_id(client, enforced, monkeypatch):
    body = await _signed_in(client, "sse-header@example.com", "sse-install-0042")
    raw = await _ticket(client, body["access_token"])
    device_uuid = decode_token(body["access_token"], expected_type="access")["did"]
    for wrong in (device_uuid, "sse-install-0043"):
        with pytest.raises(HTTPException) as refused:
            await events_api.events(_request(raw, {"x-device-id": wrong}), raw)
        assert refused.value.detail == REFUSAL
    assert (await _row(raw)).consumed_at is None
    stream, _ = await _open(monkeypatch, raw, {"x-device-id": "sse-install-0042"})
    await stream.aclose()


@pytest.mark.parametrize("trigger", ["heartbeat", "hint"])
@pytest.mark.parametrize("revoke", ["device", "token_version", "logout"])
async def test_open_stream_ends_when_its_session_does(
    client, enforced, monkeypatch, trigger, revoke
):
    body = await _signed_in(client, f"sse-live-{revoke}-{trigger}@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        if revoke == "device":
            devices = (await client.get("/me/devices", headers=_auth(body["access_token"]))).json()
            assert (
                await client.post(
                    f"/me/devices/{devices[0]['id']}/revoke", headers=_auth(body["access_token"])
                )
            ).status_code == 204
        elif revoke == "token_version":
            async with db.SessionLocal() as session:
                await session.execute(update(User).values(token_version=User.token_version + 1))
                await session.commit()
        else:
            async with db.SessionLocal() as session:
                await session.execute(update(AuthSession).values(revoked_at=AuthSession.created_at))
                await session.commit()
        if trigger == "heartbeat":
            monkeypatch.setattr(events_api, "_HEARTBEAT_SECONDS", 0.01)
        else:
            # Revoked authority yields no further queued data, devices hint included.
            subscriber.queue.put_nowait(json.dumps({"resource": "devices"}))
            subscriber.queue.put_nowait(_family_hint(family))
        await _ended(stream)
        assert subscriber.registered == []
    finally:
        await stream.aclose()


async def test_a_stream_that_may_have_missed_hints_ends(client, enforced, monkeypatch):
    body = await _signed_in(client, "sse-gap@example.com")
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    subscriber.queue.put_nowait(None)  # the shared subscriber lost Redis and is back
    await _ended(stream)
    subscriber.unregister.assert_called_once()


async def test_live_stream_forwards_hints_and_survives_heartbeats(client, enforced, monkeypatch):
    body = await _signed_in(client, "sse-alive@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    clock = {"now": 0.0}
    monkeypatch.setattr(events_api, "_clock", lambda: clock["now"])
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        subscriber.queue.put_nowait('{"resource": "devices"}')
        assert await anext(stream) == 'data: {"resource": "devices"}\n\n'
        subscriber.queue.put_nowait(_family_hint(family))
        assert await anext(stream) == f"data: {_family_hint(family)}\n\n"
        clock["now"] = 21.0
        # Grant expiry alone never ends a live session's stream.
        assert await asyncio.wait_for(anext(stream), timeout=1) == "event: ping\ndata: {}\n\n"
    finally:
        await stream.aclose()


async def test_a_tab_learns_which_hints_are_its_own_and_never_anothers_id(
    client, enforced, monkeypatch
):
    body = await _signed_in(client, "sse-own@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    mine, other = "0f" * 16, "1e" * 16
    hint = {"resource": "records", "family_id": family}
    for tab, expected in ((mine, [hint | {"own": True}, hint, hint]), ("", [hint, hint, hint])):
        ticket = await _ticket(client, body["access_token"])
        stream, subscriber = await _open(monkeypatch, ticket, origin=tab)
        try:
            for sent in (hint | {"origin": mine}, hint | {"origin": other}, hint):
                subscriber.queue.put_nowait(json.dumps(sent))
            for frame in expected:
                assert await anext(stream) == f"data: {json.dumps(frame)}\n\n"
        finally:
            await stream.aclose()


@pytest.mark.parametrize(
    "data",
    [
        "not json",
        '["resource"]',
        '{"family_id": "x"}',
        '{"resource": "Records"}',
        '{"resource": "records", "family_id": "not-a-uuid"}',
        '{"resource": "records", "title": "PHI-sentinel-diagnosis"}',
        '{"resource": "' + "r" * 65 + '"}',
        json.dumps(
            {"resource": "records", "family_id": str(uuid.UUID(int=1)), "origin": "PHI-sentinel"}
        ),
        json.dumps({"resource": "records", "family_id": str(uuid.UUID(int=1)), "origin": 7}),
        json.dumps({"resource": "records", "origin": "0f" * 16}),
    ],
)
async def test_malformed_or_extra_key_envelopes_never_leave_the_server(
    client, enforced, monkeypatch, data
):
    body = await _signed_in(client, "sse-envelope@example.com")
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        subscriber.queue.put_nowait(data)
        subscriber.queue.put_nowait('{"resource": "profile"}')
        frame = await asyncio.wait_for(anext(stream), timeout=1)
        assert frame == 'data: {"resource": "profile"}\n\n'
        assert "PHI-sentinel" not in frame
    finally:
        await stream.aclose()


async def test_removed_family_is_detached_and_its_queued_hints_dropped(
    client, enforced, monkeypatch
):
    body = await _signed_in(client, "sse-removed@example.com")
    first = (await _me(client, body["access_token"]))["units"][0]["id"]
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(body["access_token"]),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        assert channel_for(second_id) in subscriber.registered
        # Queued BEFORE the removal commits: still must not cross the next authorization.
        subscriber.queue.put_nowait(_family_hint(second_id))
        async with db.SessionLocal() as session:
            await session.execute(
                delete(Membership).where(Membership.family_id == uuid.UUID(second_id))
            )
            await session.commit()
        subscriber.queue.put_nowait(_family_hint(first))
        assert await anext(stream) == f"data: {_family_hint(first)}\n\n"
        assert channel_for(second_id) not in subscriber.registered
        assert channel_for(first) in subscriber.registered
    finally:
        await stream.aclose()


@pytest.mark.parametrize("how", ["heartbeat", "user_memberships_hint"])
async def test_an_added_family_or_membership_hint_closes_after_a_profile_hint(
    client, enforced, monkeypatch, how
):
    body = await _signed_in(client, f"sse-added-{how}@example.com")
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        if how == "heartbeat":
            # A membership added after admission whose publication was lost.
            created = await legacy_create_unit(
                client,
                "/units",
                json={"name": "Later", "password": "correct horse battery staple"},
                headers=_auth(body["access_token"]),
            )
            assert created.status_code == 201, created.text
            assert channel_for(created.json()["id"]) not in subscriber.registered
            monkeypatch.setattr(events_api, "_HEARTBEAT_SECONDS", 0.01)
        else:
            subscriber.queue.put_nowait('{"resource": "memberships"}')
        frame = await asyncio.wait_for(anext(stream), timeout=1)
        assert frame == 'data: {"resource": "profile"}\n\n'
        await _ended(stream)
    finally:
        await stream.aclose()


async def test_busy_traffic_cannot_postpone_the_heartbeat_check(client, enforced, monkeypatch):
    """A beat that falls due while hints are queued still runs, ahead of the queue, and
    costs one check like a forwarded hint."""
    body = await _signed_in(client, "sse-busy@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    clock = {"now": 0.0}
    monkeypatch.setattr(events_api, "_clock", lambda: clock["now"])
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    checks = []
    real = events_api._current_scope

    async def counted(grant):
        checks.append(1)
        return await real(grant)

    monkeypatch.setattr(events_api, "_current_scope", counted)
    try:
        for _ in range(3):
            subscriber.queue.put_nowait(_family_hint(family))
        assert (await anext(stream)).startswith("data: ")  # inside the 20-second window
        assert checks == [1]
        clock["now"] = 21.0  # the deadline passes while the queue is still busy
        assert await anext(stream) == "event: ping\ndata: {}\n\n"  # the beat runs first
        assert checks == [1, 1]
        assert (await anext(stream)).startswith("data: ")  # then the queue resumes
        assert checks == [1, 1, 1]
    finally:
        await stream.aclose()


async def test_a_fence_refusal_on_a_forwarded_hint_sends_the_recovery_frame(
    client, enforced, monkeypatch
):
    """Busy traffic cannot postpone the fence either: the hint's own check carries it."""
    body = await _signed_in(client, "sse-busy-fence@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    monkeypatch.setattr(events_api, "_clock", lambda: 0.0)  # never a heartbeat
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        await _commit_pending_marker()
        subscriber.queue.put_nowait(_family_hint(family))
        assert await asyncio.wait_for(anext(stream), timeout=1) == RECOVERY_FRAME
        await _ended(stream)
        assert subscriber.registered == []
    finally:
        await stream.aclose()


async def test_each_forwarded_hint_and_heartbeat_uses_short_closed_sessions(
    client, enforced, monkeypatch
):
    """No SQL session spans a send or a wait: one closed check per hint and per beat (the
    beat's restore fence rides the same session as its authority check)."""
    body = await _signed_in(client, "sse-sessions@example.com")
    family = (await _me(client, body["access_token"]))["units"][0]["id"]
    clock = {"now": 0.0}
    monkeypatch.setattr(events_api, "_clock", lambda: clock["now"])
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    opened, closed = [], []
    real = db.SessionLocal

    class Counting:
        kw = real.kw

        def __call__(self):
            session = real()
            opened.append(session)
            original_close = session.close

            async def close():
                closed.append(session)
                await original_close()

            session.close = close
            return session

    monkeypatch.setattr(db, "SessionLocal", Counting())
    try:
        for n in range(3):
            subscriber.queue.put_nowait(_family_hint(family))
            assert (await anext(stream)).startswith("data: ")
            assert len(opened) == len(closed) == n + 1
        opened.clear()
        closed.clear()
        clock["now"] = 21.0
        assert await asyncio.wait_for(anext(stream), timeout=1) == "event: ping\ndata: {}\n\n"
        assert len(opened) == 1 and len(closed) == 1
    finally:
        await stream.aclose()


# ── Restore/replay recovery ends streams ──────────────────────────────────


async def _commit_pending_marker():
    """An unfinished restore generation, written through a plain (unguarded) session the
    way a coordinator in another process would commit it."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models.restore_replay import RestoreReplay

    async with async_sessionmaker(db.SessionLocal.kw["bind"])() as session:
        session.add(
            RestoreReplay(
                target_family_id=uuid.uuid4(),
                generation=uuid.uuid4(),
                state="pending",
                checkpoint="restored",
            )
        )
        await session.commit()


RECOVERY_FRAME = (
    'event: recovery\ndata: {"code":"restore_replay_pending","retry_after_seconds":5}\n\n'
)
BUSY_FRAME = 'event: recovery\ndata: {"code":"restore_gate_busy","retry_after_seconds":1}\n\n'


@pytest.mark.parametrize("condition", ["pending", "busy"])
async def test_recovery_ends_a_live_stream_with_one_fixed_frame(
    client, enforced, monkeypatch, condition
):
    from app.services.erasure import restore

    body = await _signed_in(client, f"sse-recovery-{condition}@example.com")
    stream, subscriber = await _open(monkeypatch, await _ticket(client, body["access_token"]))
    try:
        if condition == "pending":
            await _commit_pending_marker()
        else:

            def busy(session, connection):
                raise restore.RestoreGateBusyError()

            monkeypatch.setattr(restore, "check_serving_gate", busy)
        monkeypatch.setattr(events_api, "_HEARTBEAT_SECONDS", 0.01)
        frame = await asyncio.wait_for(anext(stream), timeout=1)
        assert frame == (RECOVERY_FRAME if condition == "pending" else BUSY_FRAME)
        await _ended(stream)
        assert subscriber.registered == []
    finally:
        await stream.aclose()


async def test_opening_a_stream_during_recovery_is_the_fixed_refusal(client, enforced):
    body = await _signed_in(client, "sse-closed@example.com")
    raw = await _ticket(client, body["access_token"])
    await _commit_pending_marker()
    request = _request(raw)
    with pytest.raises(Exception) as refused:
        await events_api.events(request, raw)
    assert getattr(refused.value, "code", None) == "restore_replay_pending"
    # Refused before admission: the ticket is not spent.
    assert (await _row(raw)).consumed_at is None
    mint = await client.post("/events/ticket", headers=_auth(body["access_token"]))
    assert mint.status_code == 503
