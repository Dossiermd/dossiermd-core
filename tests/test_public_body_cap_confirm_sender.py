"""Anonymous sender confirmation is capped while streaming, before its handler runs."""

from __future__ import annotations

import datetime
import hashlib
import uuid

import pytest

import app.db as _db
from app.config import get_settings
from app.main import PublicBodyCapMiddleware
from app.models.inbound_mail import TrustedSender, TrustedSenderOrigin
from tests.capability_client import handle_headers
from tests.test_inbound_foundation import register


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
