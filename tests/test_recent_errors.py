"""The console's recent errors: what one entry holds, and that it holds nothing about a person."""

from __future__ import annotations

import datetime
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.observability import recent_errors as module
from app.observability.recent_errors import note_error, recent_errors, server_version

pytestmark = pytest.mark.asyncio


class Store:
    """The four hash commands the list uses, answering bytes as the real client does."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[bytes, bytes]] = {}

    def pipeline(self, transaction: bool) -> Store:
        return self

    def hset(self, name, key, value):
        self.hashes.setdefault(name, {})[key.encode()] = value.encode()

    def hincrby(self, name, key, by):
        row = self.hashes.setdefault(name, {})
        row[key.encode()] = str(int(row.get(key.encode(), b"0")) + by).encode()

    def expire(self, name, ttl):
        assert ttl == datetime.timedelta(days=7)

    async def execute(self):
        return []

    async def hgetall(self, name):
        return dict(self.hashes.get(name, {}))

    async def hdel(self, name, *keys):
        for key in keys:
            self.hashes.get(name, {}).pop(key.encode(), None)


@pytest.fixture
def app_and_store():
    app = create_app()
    app.state.redis = store = Store()
    return app, store


def _client(app):
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
    )


async def test_a_crash_is_kept_with_its_place_and_without_the_request(app_and_store):
    app, store = app_and_store
    secret = "ERRSENTINEL" + uuid4().hex

    @app.post("/__errors/{token}")
    async def boom(token: str):
        try:
            raise KeyError(token)
        except KeyError as exc:
            raise ValueError(token) from exc

    async with _client(app) as client:
        for _ in range(3):
            answer = await client.post(
                f"/__errors/{secret}", params={"q": secret}, headers={"cookie": secret}
            )
    [error] = await recent_errors(store)
    assert (error.method, error.route, error.status) == ("POST", "/__errors/{token}", 500)
    assert error.count == 3
    assert error.request_id == answer.headers["x-request-id"]
    assert error.error == "ValueError from KeyError"
    assert error.version == server_version()
    assert error.extension is False
    # Only what runs below the route handler, and no path of the machine it runs on.
    assert error.frames[-1].startswith("tests/test_recent_errors.py:")
    assert error.frames[-1].endswith(" in boom")
    assert not any("middleware" in frame or frame.startswith("/") for frame in error.frames)
    assert secret not in str(store.hashes)


async def test_a_refusal_with_a_server_status_names_where_it_was_raised(app_and_store):
    app, store = app_and_store

    @app.get("/__refused")
    async def refused():
        raise HTTPException(503, "private words")

    @app.get("/__missing")
    async def missing():
        raise HTTPException(404)

    async with _client(app) as client:
        await client.get("/__refused")
        await client.get("/__missing")
    [error] = await recent_errors(store)
    assert (error.status, error.error) == (503, "HTTPException")
    assert error.frames[-1].endswith(" in refused")
    assert "private words" not in str(store.hashes)


async def test_an_error_in_an_extension_is_marked(monkeypatch):
    store = Store()
    monkeypatch.setattr(module, "_extension_modules", lambda: ["tests"])
    try:
        raise RuntimeError
    except RuntimeError as exc:
        failure = module.describe(exc)
    await note_error(
        store, method="GET", route="/x", status=500, request_id=str(uuid4()), failure=failure
    )
    [error] = await recent_errors(store)
    assert error.extension is True


async def test_errors_older_than_a_week_leave_the_list():
    store = Store()
    await note_error(store, method="GET", route="/old", status=500, request_id="1")
    entries = store.hashes["errors:recent"]
    [(key, raw)] = entries.items()
    old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=8)
    entries[key] = json.dumps({**json.loads(raw), "last_at": old.isoformat()}).encode()
    assert await recent_errors(store) == []
    assert store.hashes == {"errors:recent": {}, "errors:recent:counts": {}}


async def test_an_unreadable_store_is_unknown_not_empty(app_and_store):
    app, _ = app_and_store

    class Down(Store):
        async def execute(self):
            raise ConnectionError

        async def hgetall(self, name):
            raise ConnectionError

    @app.get("/__down")
    async def down():
        raise ValueError

    app.state.redis = Down()
    async with _client(app) as client:
        assert (await client.get("/__down")).status_code == 500
    assert await recent_errors(Down()) is None
    assert await recent_errors(None) is None
