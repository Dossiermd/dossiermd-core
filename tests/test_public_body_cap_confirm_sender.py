"""Anonymous sender confirmation is capped while streaming, before its handler runs."""

from __future__ import annotations

import datetime
import hashlib
import json
import uuid

import pytest

import app.db as _db
from app.config import get_settings
from app.main import _PUBLIC_BODY_MAX_BYTES, PublicBodyCapMiddleware
from app.models.inbound_mail import TrustedSender, TrustedSenderOrigin
from tests.capability_client import handle_headers
from tests.test_inbound_foundation import register


@pytest.mark.asyncio
async def test_retired_confirmation_body_is_never_read() -> None:
    """The retired POST /inbound/confirm-sender is refused 410 before routing and
    before the public body cap, without reading a single chunk."""
    from app.main import app

    reads = 0
    sent = []

    async def receive():
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"x" * _PUBLIC_BODY_MAX_BYTES, "more_body": True}

    async def send(message):
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/inbound/confirm-sender",
            "raw_path": b"/inbound/confirm-sender",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json"), (b"transfer-encoding", b"chunked")],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        },
        receive,
        send,
    )
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 410
    assert reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["/inbound/other", "/inbound/confirm-sender-extra", "/families/unit/records"]
)
async def test_confirmation_streaming_cap_does_not_extend_to_other_paths(path) -> None:
    reached = False

    async def receive():
        pytest.fail("streaming cap unexpectedly read another route's body")

    async def send(message):
        pass

    async def inner(scope, receive, send):
        nonlocal reached
        reached = True

    await PublicBodyCapMiddleware(inner)(
        {"type": "http", "method": "POST", "path": path, "headers": []}, receive, send
    )
    assert reached is True


@pytest.mark.asyncio
async def test_normal_chunked_confirmation_body_is_replayed_to_route(client, monkeypatch) -> None:
    ctx = await register(client, "chunked-confirm@example.com")
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "in.test")
    token = "fake-confirm-capability-0123456789"
    row = TrustedSender(
        user_id=uuid.UUID(ctx["user_id"]),
        address="chunked-confirm@example.org",
        origin=TrustedSenderOrigin.own,
        confirm_token_hash=hashlib.sha256(token.encode()).hexdigest(),
        confirm_expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=24),
    )
    async with _db.SessionLocal() as session:
        session.add(row)
        await session.commit()
        sender_id = row.id

    async def assert_chunked(request):
        assert "content-length" not in request.headers
        assert request.headers["transfer-encoding"] == "chunked"

    def chunks(body: bytes):  # type: ignore[no-untyped-def]
        async def gen():  # type: ignore[no-untyped-def]
            yield body[:1]
            yield body[1:]

        return gen()

    # The former raw-token body is the retired transport: a fixed 410 that
    # consumes nothing, even when the token is live.
    retired = await client.post(
        "/inbound/confirm-sender",
        content=chunks(json.dumps({"token": token}).encode()),
        headers={"content-type": "application/json"},
    )
    assert retired.status_code == 410
    assert retired.json()["detail"]["code"] == "legacy_link_retired"
    async with _db.SessionLocal() as session:
        assert (await session.get(TrustedSender, sender_id)).confirmed_at is None

    opened = await handle_headers(client, "sender_confirmation", token)
    assert isinstance(opened, dict), opened.text
    client.event_hooks["request"].append(assert_chunked)
    response = await client.post(
        "/capabilities/sender_confirmation/confirm",
        content=chunks(b"{}"),
        headers={"content-type": "application/json", **opened},
    )
    assert response.status_code == 200 and response.json() == {"confirmed": True}
    assert "no-store" in response.headers["cache-control"]
    async with _db.SessionLocal() as session:
        confirmed = await session.get(TrustedSender, sender_id)
        assert confirmed.confirmed_at is not None
        assert confirmed.confirm_token_hash is None and confirmed.confirm_expires_at is None
