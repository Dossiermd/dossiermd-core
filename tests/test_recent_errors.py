"""The console's recent errors: what one entry holds, and that it holds nothing about a person."""

from __future__ import annotations

import datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.main import create_app
from app.observability import recent_errors as module
from app.observability.recent_errors import note_error, recent_errors, server_version
from app.services.erasure.restore import RestoreGateBusyError

pytestmark = pytest.mark.asyncio


class Store:
    """The hash commands the list uses, answering bytes as the real client does."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[bytes, bytes]] = {}
        self.answers: list[dict[bytes, bytes]] = []

    def pipeline(self, transaction: bool) -> Store:
        self.answers = []
        return self

    def hset(self, name, key, value):
        self.hashes.setdefault(name, {})[key.encode()] = value.encode()

    def hincrby(self, name, key, by):
        row = self.hashes.setdefault(name, {})
        row[key.encode()] = str(int(row.get(key.encode(), b"0")) + by).encode()

    def expire(self, name, ttl):
        assert ttl == datetime.timedelta(days=7)

    async def execute(self):
        return self.answers

    def hgetall(self, name):
        self.answers.append(dict(self.hashes.get(name, {})))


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

    @app.get("/__restoring")
    async def restoring():
        raise RestoreGateBusyError

    @app.get("/__missing")
    async def missing():
        raise HTTPException(404)

    async with _client(app) as client:
        await client.get("/__refused")
        await client.get("/__missing")
        await client.get("/__restoring")
    gate, error = await recent_errors(store)
    assert (gate.status, gate.error) == (503, "RestoreGateBusyError")
    assert gate.frames[-1].endswith(" in restoring")
    assert (error.status, error.error) == (503, "HTTPException")
    assert error.frames[-1].endswith(" in refused")
    assert "private words" not in str(store.hashes)


async def test_the_version_names_the_build_of_a_published_image(monkeypatch):
    monkeypatch.delenv("DOSSIERMD_BUILD", raising=False)
    plain = server_version()
    monkeypatch.setenv("DOSSIERMD_BUILD", "abc123")
    assert server_version() == f"{plain} (build abc123)"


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


async def test_a_one_file_extension_does_not_claim_what_lies_beside_it(monkeypatch):
    monkeypatch.setattr(module, "_extension_modules", lambda: ["tests.conftest"])
    try:
        raise RuntimeError
    except RuntimeError as exc:
        assert module.describe(exc).extension is False


async def test_a_refusal_by_a_route_of_an_extension_is_marked(monkeypatch):
    store = Store()
    monkeypatch.setattr(module, "_extension_modules", lambda: ["acme.dossier"])

    def ours(): ...

    def theirs(): ...

    ours.__module__, theirs.__module__ = "acme.dossiers", "acme.dossier.api"
    for route, endpoint in (("/ours", ours), ("/theirs", theirs)):
        await note_error(
            store, method="GET", route=route, status=503, request_id="1", endpoint=endpoint
        )
    marked = {error.route: error.extension for error in await recent_errors(store)}
    assert marked == {"/ours": False, "/theirs": True}


async def test_the_count_is_of_the_last_seven_days(monkeypatch):
    store = Store()
    start = datetime.datetime.now(datetime.UTC)

    class Clock(datetime.datetime):
        today = start

        @classmethod
        def now(cls, tz=None):
            return cls.today

    monkeypatch.setattr(module.datetime, "datetime", Clock)
    for ago in range(20, -1, -1):
        Clock.today = start - datetime.timedelta(days=ago)
        await note_error(store, method="GET", route="/daily", status=500, request_id=str(ago))
        if ago == 15:
            await note_error(store, method="GET", route="/old", status=500, request_id="old")
    [error] = await recent_errors(store)
    assert (error.route, error.count, error.request_id) == ("/daily", 7, "0")


async def test_a_database_error_names_our_line_and_two_queries_stay_apart(app_and_store):
    app, store = app_and_store
    engine = create_async_engine("sqlite+aiosqlite://")

    async def first(session):
        await session.execute(text("SELECT 1 FROM nowhere"))

    async def second(session):
        await session.execute(text("SELECT 1 FROM nowhere"))

    @app.get("/__db")
    async def db(which: int):
        async with AsyncSession(engine) as session:
            await (first, second)[which](session)

    async with _client(app) as client:
        await client.get("/__db", params={"which": 0})
        await client.get("/__db", params={"which": 1})
    await engine.dispose()
    errors = await recent_errors(store)
    assert [error.count for error in errors] == [1, 1]
    for error, name in zip(errors, ("second", "first"), strict=True):
        assert any(frame.endswith(f" in {name}") for frame in error.frames)
        assert sum(frame.startswith(("sqlalchemy/", "aiosqlite/")) for frame in error.frames) == 2


async def test_a_plain_crash_names_itself_and_only_our_line(app_and_store):
    app, store = app_and_store

    @app.get("/__plain")
    async def plain():
        return {}["missing"]

    @app.get("/__model", response_model=int)
    async def model():
        return "private words"

    async with _client(app) as client:
        await client.get("/__plain")
        await client.get("/__model")
    broken, crash = await recent_errors(store)
    assert crash.error == "KeyError"
    assert [frame.rpartition(" in ")[2] for frame in crash.frames] == ["plain"]
    assert broken.error == "ResponseValidationError"
    assert [frame.startswith("fastapi/routing.py:") for frame in broken.frames] == [True]
    assert "private words" not in str(store.hashes)


async def test_a_wrapped_database_error_names_the_one_that_came_first():
    class UniqueViolationError(Exception):
        pass

    class IntegrityError(Exception):
        pass

    try:
        try:
            try:
                raise UniqueViolationError
            except UniqueViolationError as driver:
                raise IntegrityError from driver
        except IntegrityError as adapter:
            raise IntegrityError from adapter
    except IntegrityError as exc:
        assert module.describe(exc).error == "IntegrityError from UniqueViolationError"


async def test_an_outage_does_not_push_out_a_crash():
    store = Store()
    await note_error(store, method="GET", route="/crash", status=500, request_id="1")
    for i in range(60):
        await note_error(store, method="GET", route=f"/{i}", status=503, request_id="2")
    errors = await recent_errors(store)
    assert len(errors) == 50
    assert errors[-1].route == "/crash"


async def test_a_crash_answered_from_none_still_names_the_crash(app_and_store):
    app, store = app_and_store

    def inner():
        raise LookupError("private words")

    @app.get("/__hidden")
    async def hidden():
        try:
            inner()
        except LookupError:
            raise HTTPException(500, "Internal Server Error") from None

    async with _client(app) as client:
        await client.get("/__hidden")
    [error] = await recent_errors(store)
    assert error.error == "HTTPException from LookupError"
    assert error.frames[-1].endswith(" in inner")
    assert "private words" not in str(store.hashes)


async def test_hanging_up_is_not_an_error_of_the_server(app_and_store):
    app, store = app_and_store

    @app.post("/__upload")
    async def upload(request: Request):
        async for _ in request.stream():
            pass

    sent = []
    parts = iter([{"type": "http.request", "body": b"a", "more_body": True}])

    async def receive():
        return next(parts, {"type": "http.disconnect"})

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/__upload",
        "raw_path": b"/__upload",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"t")],
        "client": ("127.0.0.1", 1),
        "server": ("t", 80),
    }
    await app(scope, receive, send)
    assert sent[0]["status"] == 500
    assert await recent_errors(store) == []


async def test_a_blocked_network_is_not_an_error_of_the_server(app_and_store):
    app, store = app_and_store

    @app.get("/__blocked")
    async def blocked(request: Request):
        request.state.blocked = True
        raise HTTPException(503)

    async with _client(app) as client:
        await client.get("/__blocked")
    assert await recent_errors(store) == []


async def test_an_unreadable_store_is_unknown_not_empty(app_and_store):
    app, _ = app_and_store

    class Down(Store):
        async def execute(self):
            raise ConnectionError

    @app.get("/__down")
    async def down():
        raise ValueError

    app.state.redis = Down()
    async with _client(app) as client:
        assert (await client.get("/__down")).status_code == 500
    assert await recent_errors(Down()) is None
    assert await recent_errors(None) is None
