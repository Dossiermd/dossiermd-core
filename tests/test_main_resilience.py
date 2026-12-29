"""Bad-network resilience of the ASGI shell in ``app/main.py``.

- An unhandled exception must reach a cross-origin browser as a *readable* JSON 500.
  Starlette's ``ServerErrorMiddleware`` sits outside every ``add_middleware`` layer, so its
  plain-text 500 used to leave without ``Access-Control-Allow-Origin``: the browser hid it and
  a self-hoster serving the SPA from another origin saw "Not connected" while the server was
  up and failing.
- An over-limit multipart upload is answered 413 from its declared Content-Length
  before one body byte is read. FastAPI parses the whole multipart body before auth or the
  handler runs, so the handler's own Content-Length check fired only after the client had
  sent every byte (minutes on a slow uplink, and again after a token refresh).
- Redis being down for the ~5 s ``create_pool`` retries at boot must not pin the
  process to the inline dispatcher with ``redis = None`` (no rate limits, no SSE) forever.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.routing import Route

from app.config import get_settings
from app.tasks import ArqDispatcher, InlineDispatcher

_MIB = 1 << 20


def _allowed_origin() -> str:
    return get_settings().cors_origins[0]


# --- JSON 500 inside CORS --------------------------------------------------------------


def _app_with_a_failing_route() -> FastAPI:
    """A fresh copy of the real app (same middleware + handlers) plus one route that raises."""
    from app.main import create_app

    test_app = create_app()

    @test_app.get("/__b8/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    return test_app


@pytest.mark.asyncio
async def test_unhandled_exception_is_a_json_500_with_cors_for_an_allowed_origin():
    origin = _allowed_origin()
    transport = ASGITransport(app=_app_with_a_failing_route(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/__b8/boom", headers={"origin": origin})
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json"), r.headers
    assert r.json() == {"detail": "Internal Server Error"}
    # The browser can only read the 500 (and so show a real error, not "Not connected") if
    # the CORS headers ride on it.
    assert r.headers.get("access-control-allow-origin") == origin, r.headers
    assert r.headers.get("access-control-allow-credentials") == "true"
    # Same baseline as every other non-cacheable response.
    assert r.headers.get("cache-control") == "no-store, private"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "secret internal detail" not in r.text


@pytest.mark.asyncio
async def test_unhandled_v1_exception_is_a_json_500_in_the_v1_envelope(monkeypatch):
    from app.api.v1 import api_v1
    from app.main import create_app

    async def boom(request) -> None:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(api_v1.router, "routes", [Route("/__b8/boom", boom)])
    origin = _allowed_origin()
    transport = ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/__b8/boom", headers={"origin": origin})
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json"), r.headers
    assert r.json() == {"error": {"code": "error", "message": "Internal Server Error"}}
    assert r.headers.get("access-control-allow-origin") == origin, r.headers
    assert "no-store" in r.headers["cache-control"]
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "secret internal detail" not in r.text


@pytest.mark.asyncio
async def test_json_500_grants_no_cors_to_a_disallowed_origin():
    transport = ASGITransport(app=_app_with_a_failing_route(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/__b8/boom", headers={"origin": "https://evil.example"})
    assert r.status_code == 500
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.asyncio
async def test_the_sealed_copy_read_passes_its_cors_preflight():
    """The public report and share pages open a password-protected sealed copy from the web
    origin with X-Capability-Handle and X-Share-Auth. A header missing from the CORS allow
    list fails the preflight (400), and the browser never sends the read."""
    from app.main import app

    origin = _allowed_origin()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        for path in ("/capabilities/report/sealed", "/capabilities/document/sealed"):
            preflight = await c.options(
                path,
                headers={
                    "origin": origin,
                    "access-control-request-method": "POST",
                    "access-control-request-headers": (
                        "content-type,x-capability-handle,x-share-auth"
                    ),
                },
            )
            assert preflight.status_code == 200, path
            assert preflight.headers["access-control-allow-origin"] == origin


@pytest.mark.asyncio
async def test_moving_cors_outward_leaves_ordinary_responses_unchanged():
    """Successful responses, handled errors and preflights keep the current CORS and
    outer security-header policy."""
    from app.main import app

    origin = _allowed_origin()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.get("/healthz", headers={"origin": origin})
        denied = await c.get("/me", headers={"origin": origin})
        preflight = await c.options(
            "/me",
            headers={
                "origin": origin,
                "access-control-request-method": "GET",
                "access-control-request-headers": "authorization",
            },
        )

    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == origin
    assert ok.headers["vary"] == "Origin"
    assert ok.headers["x-content-type-options"] == "nosniff"
    assert ok.headers["x-frame-options"] == "DENY"
    assert ok.headers["referrer-policy"] == "no-referrer"
    assert "cache-control" not in ok.headers  # /healthz stays cacheable

    assert denied.status_code == 401
    assert denied.headers["access-control-allow-origin"] == origin
    assert denied.headers["cache-control"] == "no-store, private"
    assert denied.headers["vary"] == "Authorization, Origin"

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == origin
    assert {
        header.strip().lower()
        for header in preflight.headers["access-control-allow-headers"].split(",")
    } == {
        "accept",
        "accept-language",
        "content-language",
        "content-type",
        "authorization",
        "x-client",
        "x-client-version",
        "x-client-capabilities",
        "x-device-id",
        "x-device-name",
        "x-session-transport",
        "x-auth-context-epoch",
        "x-dossiermd-csrf",
        "idempotency-key",
        "x-archive-passphrase",
        "x-share-password",
        "x-share-auth",
        "x-step-up-token",
        "x-operator-step-up",
        "x-capability-handle",
        "x-dossiermd-schedule-contract",
        "x-display-locale",
        "x-display-timezone",
        # Zero-standing-key custody: the browser sends the family's keys sealed per request,
        # and a graduation link's key on the invitation page.
        "x-vault-grant",
        "x-graduation-key",
        # The tab's random id, echoed in the live events its writes cause.
        "x-event-origin",
        # X-DossierMD-Background-Write is deliberately NOT here: only the native apps' background
        # sync sends it, and no browser code does. Add it with the first web caller.
    }
    assert preflight.headers["x-frame-options"] == "DENY"
    assert preflight.headers["cache-control"] == "no-store, private"


# --- 413 before the multipart body is read ---------------------------------------------


class _AsgiProbe:
    """Drive one request through a raw ASGI app, recording whether the body was ever read."""

    def __init__(self, body: bytes = b"--b8--\r\n") -> None:
        self.body = body
        self.body_reads = 0
        self.messages: list[dict[str, Any]] = []

    async def receive(self) -> dict[str, Any]:
        self.body_reads += 1
        return {"type": "http.request", "body": self.body, "more_body": False}

    async def send(self, message: dict[str, Any]) -> None:
        self.messages.append(message)

    @property
    def status(self) -> int | None:
        for m in self.messages:
            if m["type"] == "http.response.start":
                return int(m["status"])
        return None

    def header(self, name: str) -> str | None:
        for m in self.messages:
            if m["type"] == "http.response.start":
                for k, v in m["headers"]:
                    if k.decode().lower() == name:
                        return str(v.decode())
        return None

    @property
    def body_sent(self) -> bytes:
        return b"".join(
            m.get("body", b"") for m in self.messages if m["type"] == "http.response.body"
        )

    async def run(
        self,
        asgi_app: Any,
        method: str,
        path: str,
        content_length: int,
        headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [
                (b"host", b"t"),
                (b"origin", _allowed_origin().encode()),
                (b"content-type", b"multipart/form-data; boundary=b8"),
                (b"content-length", str(content_length).encode()),
                *(headers or []),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("t", 80),
        }
        await asgi_app(scope, self.receive, self.send)


def _upload_limit_bytes() -> int:
    return get_settings().max_upload_mb * _MIB


@pytest.mark.security_foundation
@pytest.mark.parametrize("configured_mb", [1, 50])
@pytest.mark.parametrize("trailing_slash", [False, True])
async def test_route_algorithm_body_cap_precedes_multipart_read(
    monkeypatch, configured_mb, trailing_slash
):
    from app.main import app

    monkeypatch.setattr(get_settings(), "max_upload_mb", configured_mb)
    probe = _AsgiProbe()
    await probe.run(
        app,
        "POST",
        f"/families/{uuid.uuid4()}/workout-sessions/import" + ("/" if trailing_slash else ""),
        (min(configured_mb, 25) + 1) * _MIB + 1,
    )
    assert probe.status == 413
    assert probe.body_reads == 0
    assert json.loads(probe.body_sent) == {
        "detail": {
            "code": "input_limit_exceeded",
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert probe.header("cache-control") == "no-store"
    assert probe.header("access-control-allow-origin") == _allowed_origin()


@pytest.mark.security_foundation
@pytest.mark.parametrize("declared_length", [None, "invalid", "1"])
async def test_route_streamed_body_overflow_has_typed_refusal(monkeypatch, declared_length):
    from app.main import app

    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    reads = []

    async def body():
        yield (
            b'--b8\r\nContent-Disposition: form-data; name="file"; filename="opaque"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
        )
        for index in range(4):
            reads.append(index)
            yield b"x" * _MIB
        raise AssertionError("over-limit request was drained")

    path = f"/families/{uuid.uuid4()}/workout-sessions/import"
    headers = {
        "content-type": "multipart/form-data; boundary=b8",
        "origin": _allowed_origin(),
    }
    if declared_length is not None:
        headers["content-length"] = declared_length
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(path, headers=headers, content=body())
    assert response.status_code == 413
    assert response.json() == {
        "detail": {
            "code": "input_limit_exceeded",
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert reads == [0, 1]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == _allowed_origin()


@pytest.mark.asyncio
async def test_oversized_document_upload_is_413_before_the_body_is_read():
    from app.main import app

    probe = _AsgiProbe()
    path = f"/families/{uuid.uuid4()}/documents"
    await probe.run(app, "POST", path, _upload_limit_bytes() + 2 * _MIB)

    assert probe.body_reads == 0, "the multipart body was read before the size check"
    assert probe.status == 413
    assert probe.header("content-type") == "application/json"
    assert probe.body_sent == b'{"detail":"upload exceeds the size limit"}'
    # The early 413 still reaches a cross-origin client readably.
    assert probe.header("access-control-allow-origin") == _allowed_origin()


@pytest.mark.asyncio
async def test_upload_size_gate_only_rejects_over_each_routes_own_cap(monkeypatch):
    """The gate never rejects what the handler would accept: an in-cap document upload and an
    archive import larger than a document (its cap is far higher, for a signed-in caller while
    archive import is on) both reach the app, and a multipart-typed body on a non-upload route
    still uses the JSON cap."""
    from app import main
    from app.main import PublicBodyCapMiddleware
    from app.security.tokens import TokenBindings, create_token

    settings = get_settings().model_copy(update={"archive_import_enabled": True})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    bearer = create_token(
        str(uuid.uuid4()),
        "access",
        token_version=0,
        bindings=TokenBindings(uuid.uuid4(), uuid.uuid4(), 0),
    )
    auth = [(b"authorization", f"Bearer {bearer}".encode())]

    reached: list[str] = []

    async def inner(scope, receive, send):  # type: ignore[no-untyped-def]
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    gate = PublicBodyCapMiddleware(inner)
    fid = uuid.uuid4()
    cases = [
        # (method, path, declared length, expected to reach the app)
        ("POST", f"/families/{fid}/documents", _upload_limit_bytes(), True),
        ("POST", f"/families/{fid}/archive/import", _upload_limit_bytes() * 2, True),
        ("POST", f"/families/{fid}/records", _upload_limit_bytes() * 2, False),
        ("POST", f"/families/{fid}/measurements/import", _upload_limit_bytes() + 2 * _MIB, False),
        ("PUT", f"/families/{fid}/members/{uuid.uuid4()}/photo", 7 * _MIB, False),
    ]
    for method, path, length, should_reach in cases:
        reached.clear()
        probe = _AsgiProbe()
        await probe.run(gate, method, path, length, auth)
        assert bool(reached) is should_reach, (method, path, length, probe.status)
        if not should_reach:
            assert probe.status == 413
            assert probe.body_reads == 0


def _is_file_field(prop: dict[str, Any]) -> bool:
    prop = prop.get("items", prop)  # list[UploadFile] is an array of files
    return prop.get("format") == "binary" or prop.get("contentMediaType") == (
        "application/octet-stream"
    )


def _file_upload_routes() -> list[tuple[str, str]]:
    """Every (METHOD, path) whose multipart body carries a file, read from the LIVE specs (the
    test_viewer_permissions walker precedent: ``app.routes`` no longer flattens included
    routers, so walking it finds nothing)."""
    from app.api.v1 import api_v1
    from app.main import app

    found: list[tuple[str, str]] = []
    for prefix, spec in (("", app.openapi()), ("/api/v1", api_v1.openapi())):
        schemas = spec.get("components", {}).get("schemas", {})
        for path, ops in spec["paths"].items():
            for method, op in ops.items():
                body = (op.get("requestBody") or {}).get("content", {}).get("multipart/form-data")
                if body is None:
                    continue
                schema = body["schema"]
                if "$ref" in schema:
                    schema = schemas[schema["$ref"].rsplit("/", 1)[-1]]
                if any(_is_file_field(p) for p in schema.get("properties", {}).values()):
                    found.append((method.upper(), prefix + path))
    return found


def test_every_file_upload_route_has_a_declared_size_cap():
    """Drift guard: a new ``UploadFile`` route must be given its cap in the early gate, or a
    slow client uploads the whole over-limit file before being told no."""
    from app.main import _upload_cap_bytes

    routes = _file_upload_routes()
    assert ("POST", "/families/{family_id}/documents") in routes  # detection sanity
    missing = [f"{m} {p}" for m, p in routes if _upload_cap_bytes(p) is None]
    assert not missing, "file-upload routes with no early size cap in app/main.py:\n  " + (
        "\n  ".join(missing)
    )


# --- Re-arm Redis after a boot-time outage ----------------------------------------------


class _FakePool:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


async def _until(predicate) -> None:  # type: ignore[no-untyped-def]
    while not predicate():
        await asyncio.sleep(0.01)


@pytest.fixture
def boot(client, monkeypatch):
    """Patch the lifespan's collaborators so it boots without a database or a real Redis."""
    from app import main
    from app.services.erasure import ledger

    settings = get_settings().model_copy(update={"auto_create_schema": False})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(ledger, "startup_guard", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(main, "_REDIS_REARM_FIRST_DELAY_S", 0.01, raising=False)
    monkeypatch.setattr(main, "_REDIS_REARM_MAX_DELAY_S", 0.02, raising=False)
    return main


@pytest.mark.asyncio
async def test_redis_down_at_boot_rearms_to_arq_when_redis_comes_back(boot, monkeypatch):
    pool = _FakePool()
    attempts = 0

    async def open_redis(*_a: Any, **_kw: Any) -> _FakePool:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:  # the boot attempt + two re-arm attempts find Redis down
            raise ConnectionError("redis is down")
        return pool

    monkeypatch.setattr(boot, "open_redis", open_redis)
    test_app = FastAPI()
    async with boot.lifespan(test_app):
        assert isinstance(test_app.state.dispatcher, InlineDispatcher)
        assert test_app.state.redis is None
        assert test_app.state.redis_degraded is True
        await asyncio.wait_for(_until(lambda: test_app.state.redis is pool), timeout=5)
        assert isinstance(test_app.state.dispatcher, ArqDispatcher)
        assert test_app.state.redis_degraded is False
    assert pool.closed, "the re-armed pool must be closed on shutdown"


@pytest.mark.asyncio
async def test_shutdown_while_redis_is_still_down_stops_the_rearm(boot, monkeypatch):
    attempts = 0

    async def open_redis(*_a: Any, **_kw: Any) -> _FakePool:
        nonlocal attempts
        attempts += 1
        raise ConnectionError("redis is down")

    monkeypatch.setattr(boot, "open_redis", open_redis)
    test_app = FastAPI()
    async with boot.lifespan(test_app):
        await asyncio.wait_for(_until(lambda: attempts >= 2), timeout=5)
    after_shutdown = attempts
    await asyncio.sleep(0.1)
    assert attempts == after_shutdown, "the re-arm loop kept dialling Redis after shutdown"
    assert test_app.state.redis is None


@pytest.mark.asyncio
@pytest.mark.parametrize("redis_available", [False, True])
async def test_cancelled_startup_during_dns_refresh_cleans_up(boot, monkeypatch, redis_available):
    from app.services import proxy_peers

    settings = boot.get_settings().model_copy(
        update={"client_ip_mode": "caddy", "trusted_proxy_peers": ["service:edge"]}
    )
    monkeypatch.setattr(boot, "get_settings", lambda: settings)
    pool = _FakePool()

    async def open_redis(_settings):
        if not redis_available:
            raise ConnectionError("redis is down")
        return pool

    resolving = asyncio.Event()

    async def resolve(_name):
        resolving.set()
        await asyncio.Future()

    tasks = {}
    stopped = set()

    async def background(name):
        tasks[name] = asyncio.current_task()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)  # Cleanup must be awaited, not just cancellation requested.
            stopped.add(name)

    monkeypatch.setattr(boot, "open_redis", open_redis)
    monkeypatch.setattr(proxy_peers, "_resolve_service", resolve)
    monkeypatch.setattr(boot, "_snapshot_loop", lambda *_args: background("snapshot"))
    monkeypatch.setattr(boot, "_rearm_redis", lambda *_args: background("redis-retry"))
    monkeypatch.setattr(boot.realtime, "close_subscriber", AsyncMock())
    monkeypatch.setattr(boot, "drain_spawned_emails", AsyncMock())
    context = boot.lifespan(FastAPI())
    startup = asyncio.create_task(context.__aenter__())
    try:
        await asyncio.wait_for(resolving.wait(), timeout=1)
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(startup, timeout=1)

        expected = {"snapshot"} if redis_available else {"snapshot", "redis-retry"}
        assert set(tasks) == expected
        assert stopped == expected
        assert all(task.done() for task in tasks.values())
        assert pool.closed is redis_available
        boot.realtime.close_subscriber.assert_awaited_once()
        boot.engine.dispose.assert_awaited_once()
    finally:
        startup.cancel()
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(startup, *tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
async def test_snapshot_loop_reads_redis_live_from_app_state(monkeypatch):
    """The snapshot loop used to be handed the boot-time ``redis`` (None after a boot outage)
    and kept it forever, so the console's queue gauges stayed blank after a re-arm."""
    from app import main

    state = SimpleNamespace(redis=None)
    seen: list[Any] = []

    async def capture(_session: Any, _engine: Any, _role: str, *, redis: Any) -> None:
        seen.append(redis)
        state.redis = "re-armed pool"

    class _Session:
        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def commit(self) -> None:
            return None

    monkeypatch.setattr(main, "capture_snapshot", capture)
    monkeypatch.setattr(main, "SessionLocal", _Session)
    task = asyncio.create_task(main._snapshot_loop("api", state, interval_s=0))
    try:
        await asyncio.wait_for(_until(lambda: len(seen) >= 2), timeout=5)
    finally:
        task.cancel()
    assert seen[:2] == [None, "re-armed pool"]


# --- shutdown drains spawned mail -------------------------------------------------------


def _healthy_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    async def open_redis(*_a: Any, **_kw: Any) -> _FakePool:
        return _FakePool()

    monkeypatch.setattr("app.main.open_redis", open_redis)


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_spawned_email(boot, monkeypatch):
    """A send spawned just before a deploy's SIGTERM used to be cancelled with the loop, so
    the invitation or share link it carried silently never went out."""
    from app.services.email import spawn_email

    _healthy_redis(monkeypatch)
    sent = asyncio.Event()

    async def send() -> bool:
        await asyncio.sleep(0.2)
        sent.set()
        return True

    async with boot.lifespan(FastAPI()):
        spawn_email(send())
    assert sent.is_set(), "shutdown cancelled a spawned send instead of letting it finish"


@pytest.mark.asyncio
async def test_a_stuck_email_does_not_hold_shutdown(boot, monkeypatch):
    from app.services.email import drain_spawned_emails, spawn_email

    _healthy_redis(monkeypatch)
    monkeypatch.setattr(boot, "_SHUTDOWN_EMAIL_DRAIN_S", 0.1, raising=False)
    relay = asyncio.Event()

    async def send() -> bool:
        await relay.wait()  # a black-holed relay: never answers on its own
        return True

    async def boot_and_stop() -> None:
        async with boot.lifespan(FastAPI()):
            spawn_email(send())

    try:
        await asyncio.wait_for(boot_and_stop(), timeout=2)
    finally:
        relay.set()
        await drain_spawned_emails(timeout=1)


# --- The Redis DSN (which carries the password) is never logged ------------------


@pytest.mark.asyncio
async def test_redis_password_never_reaches_the_log(boot, monkeypatch, caplog):
    import logging

    s = boot.get_settings().model_copy(update={"redis_url": "redis://u:s3cret@h:6379/0"})
    monkeypatch.setattr(boot, "get_settings", lambda: s)
    caplog.set_level(logging.INFO)

    # (i) a healthy boot
    _healthy_redis(monkeypatch)
    async with boot.lifespan(FastAPI()):
        pass

    # (ii) Redis down at boot, then re-armed
    pool = _FakePool()
    attempts = 0

    async def open_redis(*_a: Any, **_kw: Any) -> _FakePool:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise ConnectionError("redis is down")
        return pool

    monkeypatch.setattr(boot, "open_redis", open_redis)
    test_app = FastAPI()
    async with boot.lifespan(test_app):
        await asyncio.wait_for(_until(lambda: test_app.state.redis is pool), timeout=5)

    messages = [r.getMessage() for r in caplog.records]
    assert not [m for m in messages if "s3cret" in m], "the Redis password was logged"
    assert sum("h:6379" in m for m in messages) >= 2, messages


def test_redis_label_drops_credentials():
    from app.main import _redis_label

    assert _redis_label("redis://u:s3cret@h:6379/0") == "h:6379/0"
    assert _redis_label("rediss://:pw@cache.example.com") == "cache.example.com:6379/0"
    assert _redis_label("redis://h:1234") == "h:1234/0"
    assert _redis_label("redis://h:notaport/0") == "redis"


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
@pytest.mark.parametrize("configured_mb", [1, 50])
@pytest.mark.parametrize("trailing_slash", [False, True])
async def test_health_algorithm_body_cap_precedes_multipart_read(
    monkeypatch, configured_mb, trailing_slash, entry
):
    from app.main import app

    monkeypatch.setattr(get_settings(), "max_upload_mb", configured_mb)
    probe = _AsgiProbe()
    await probe.run(
        app,
        "POST",
        f"/families/{uuid.uuid4()}/measurements/import"
        + ("/preview" if entry == "preview" else "")
        + ("/" if trailing_slash else ""),
        (min(configured_mb, 25) + 1) * _MIB + 1,
    )
    assert probe.status == 413
    assert probe.body_reads == 0
    assert json.loads(probe.body_sent) == {
        "detail": {
            "code": "input_limit_exceeded",
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert probe.header("cache-control") == "no-store"
    assert probe.header("access-control-allow-origin") == _allowed_origin()


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
@pytest.mark.parametrize("declared_length", [None, "invalid", "1"])
async def test_health_streamed_body_overflow_has_typed_refusal(monkeypatch, declared_length, entry):
    from app.main import app

    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    reads = []

    async def body():
        yield (
            b'--b8\r\nContent-Disposition: form-data; name="file"; filename="opaque"\r\n'
            b"Content-Type: application/octet-stream\r\n\r\n"
        )
        for index in range(4):
            reads.append(index)
            yield b"x" * _MIB
        raise AssertionError("over-limit request was drained")

    path = f"/families/{uuid.uuid4()}/measurements/import" + (
        "/preview" if entry == "preview" else ""
    )
    headers = {
        "content-type": "multipart/form-data; boundary=b8",
        "origin": _allowed_origin(),
    }
    if declared_length is not None:
        headers["content-length"] = declared_length
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(path, headers=headers, content=body())
    assert response.status_code == 413
    assert response.json() == {
        "detail": {
            "code": "input_limit_exceeded",
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert reads == [0, 1]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == _allowed_origin()
