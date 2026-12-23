"""Process wiring: the worker jobs, the two hosted loops and the block middleware."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI
from pydantic import SecretStr

from app import db
from app.config import get_settings
from app.main import app
from app.services.email import spawn_email
from app.services.observability import redis_health
from app.services.secops import (
    blocks,
    deadman,
    engine,
    feeds,
    flusher,
    jobs,
    notify,
    prune,
    pseudonym,
    state,
)
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.blocks import NetworkBlockMiddleware
from app.services.secops.constants import (
    BLOCK_REFRESH_S,
    BLOCK_RETRY_AFTER_MAX_S,
    FEED_RELOAD_S,
)
from app.services.secops.engine import TickResult
from app.services.secops.notify import NotifyResult
from app.worker import main as worker
from app.worker.main import WorkerSettings

IP = "203.0.113.7"
NEIGHBOUR = "203.0.113.8"
JOBS = ("secops_tick", "secops_notify", "secops_prune", "secops_feeds")


def cron_job(name: str) -> Any:
    return next(job for job in WorkerSettings.cron_jobs if job.coroutine.__name__ == name)


class LockRedis:
    def __init__(self) -> None:
        self.held = False

    async def set(self, key, value, *, nx, ex):
        if self.held:
            return None
        self.held = True
        return True

    async def delete(self, key):
        self.held = False

    async def ping(self):
        return True


class Recorder:
    """An async stand-in that counts its calls and can fail or hang."""

    def __init__(self, result: Any = 0, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result
        self.error = error

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


def banned(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("must not run while secops is off")


async def hang(*_args: Any, **_kwargs: Any) -> Any:
    await asyncio.Event().wait()


# --- Jobs ------------------------------------------------------------------------------------


def test_cron_jobs_registered_with_timeouts():
    for name in ("secops_tick", "secops_notify"):
        job = cron_job(name)
        assert (job.timeout_s, job.max_tries) == (55, 1)
        assert job.minute == set(range(60))
        assert job.hour is None
    prune_job = cron_job("secops_prune")
    assert (prune_job.hour, prune_job.minute) == (4, 5)
    feeds_job = cron_job("secops_feeds")
    assert (feeds_job.hour, feeds_job.minute) == ({0, 6, 12, 18}, 33)


def test_jobs_are_instrumented():
    for name in JOBS:
        registered = cron_job(name).coroutine
        assert registered is not getattr(jobs, name)
        assert registered.__wrapped__ is getattr(jobs, name)


async def test_every_detection_job_stops_at_the_flag(monkeypatch):
    monkeypatch.setattr(engine, "run_tick", banned)
    monkeypatch.setattr(notify, "run_notify", banned)
    monkeypatch.setattr(feeds, "refresh_feeds", banned)
    monkeypatch.setattr(feeds, "reload_ranges", banned)

    assert await jobs.secops_tick({}) == 0
    assert await jobs.secops_notify({}) == 0
    assert await jobs.secops_feeds({}) == {}


async def test_tick_job_passes_the_real_redis_and_the_heartbeat(secops_on, monkeypatch):
    run_tick = Recorder(TickResult(ran=True, fires=3, failed_rules=()))
    monkeypatch.setattr(engine, "run_tick", run_tick)
    redis = object()

    assert await jobs.secops_tick({"redis": redis}) == 3
    assert run_tick.calls == [{"redis": redis, "heartbeat": deadman.ping_heartbeat}]


async def test_no_heartbeat_stamp_appears_with_the_url_unset(client, secops_on):
    await jobs.secops_tick({"redis": LockRedis()})

    async with db.SessionLocal() as session:
        tick = await state.read_tick(session)
    assert "last_tick_at" in tick
    assert "last_heartbeat_ok_at" not in tick
    assert "last_heartbeat_failed_at" not in tick


async def test_a_heartbeat_is_stamped_once_a_url_is_set(client, secops_on, monkeypatch):
    url = "https://heartbeat.example/ping"
    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(url))
    post = AsyncMock(return_value=True)
    monkeypatch.setattr(deadman, "post_off_host", post)

    await jobs.secops_tick({"redis": LockRedis()})

    async with db.SessionLocal() as session:
        tick = await state.read_tick(session)
    assert "last_heartbeat_ok_at" in tick
    post.assert_awaited_once()


async def test_notify_job_returns_the_alert_count(secops_on, monkeypatch):
    monkeypatch.setattr(notify, "run_notify", Recorder(NotifyResult(alerts=4, mails=1)))

    assert await jobs.secops_notify({}) == 4


async def test_prune_job_returns_the_counts(secops_on, monkeypatch):
    monkeypatch.setattr(prune, "run_prune", Recorder({"events": 2}))

    assert await jobs.secops_prune({}) == {"events": 2}


async def test_feeds_job_keeps_a_failed_feed_absent_and_reloads(secops_on, monkeypatch):
    refresh = Recorder({"tor": 7})
    reload_ranges = Recorder(99)
    monkeypatch.setattr(feeds, "refresh_feeds", refresh)
    monkeypatch.setattr(feeds, "reload_ranges", reload_ranges)

    assert await jobs.secops_feeds({}) == {"tor": 7}
    assert isinstance(refresh.calls[0]["now"], datetime)
    assert len(reload_ranges.calls) == 1


# --- The worker's loop -----------------------------------------------------------------------


def test_worker_settings_has_on_shutdown():
    assert WorkerSettings.on_shutdown is worker.on_shutdown


async def test_on_startup_starts_the_worker_loop_last(client, secops_on, monkeypatch):
    started: list[tuple[str, Any]] = []

    def start_loop(role, redis):
        started.append((role, redis))
        return "loop"

    monkeypatch.setattr(flusher, "start_loop", start_loop)
    redis = AsyncMock()
    ctx: dict[str, Any] = {"redis": redis}

    await worker.on_startup(ctx)

    assert ctx["secops_loop"] == "loop"
    assert started[0][0] == "worker"
    assert started[0][1]() is redis


async def test_on_shutdown_stops_the_loop(monkeypatch):
    final = Recorder(None)
    monkeypatch.setattr(flusher, "final_flush", final)
    loop = asyncio.create_task(asyncio.sleep(3600))

    await worker.on_shutdown({"secops_loop": loop})

    assert loop.cancelled()
    assert len(final.calls) == 1


async def test_on_shutdown_waits_for_mail_a_job_just_spawned():
    sent = asyncio.Event()

    async def send() -> bool:
        await asyncio.sleep(0.05)
        sent.set()
        return True

    spawn_email(send())
    await worker.on_shutdown({})

    assert sent.is_set()


async def test_a_stalled_relay_does_not_hold_the_worker_shutdown(monkeypatch):
    monkeypatch.setattr(worker, "_SHUTDOWN_EMAIL_DRAIN_S", 0.05)
    relay = asyncio.Event()

    async def send() -> bool:
        await relay.wait()
        return True

    task = spawn_email(send())
    try:
        await asyncio.wait_for(worker.on_shutdown({}), timeout=5)
        assert not task.done()
    finally:
        relay.set()
        await task


async def test_on_shutdown_with_no_loop_is_quiet():
    await worker.on_shutdown({})


async def test_repair_worker_starts_no_loop(client, secops_on, monkeypatch):
    monkeypatch.setattr(flusher, "start_loop", banned)
    ctx: dict[str, Any] = {}

    await worker.on_authority_repair_startup(ctx)

    assert "secops_loop" not in ctx
    assert not hasattr(worker.AuthorityRepairWorkerSettings, "on_shutdown")


# --- The middleware --------------------------------------------------------------------------


def test_block_middleware_is_outermost_user_middleware():
    assert app.user_middleware[0].cls is NetworkBlockMiddleware


async def _block(ip: str) -> None:
    network, _ = pseudonym.network_keys(ip)
    assert network is not None
    async with db.SessionLocal() as session:
        await blocks.create_block(
            session,
            level="network",
            network_hash=network,
            duration="24h",
            actor=CLI_ACTOR,
            alert_id=None,
            now=datetime.now(UTC),
        )
        await session.commit()
    await blocks.refresh_active()


async def _refresh_from(ip: str, origin: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, client=(ip, 4242))
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        return await http.post("/auth/refresh", headers={"origin": origin}, json={})


async def test_blocked_refresh_end_to_end(client):
    origin = get_settings().cors_origins[0]
    await _block(IP)

    refused = await _refresh_from(IP, origin)

    assert refused.status_code == 503
    assert refused.json()["detail"]["code"] == "network_blocked"
    assert 0 < int(refused.headers["retry-after"]) <= BLOCK_RETRY_AFTER_MAX_S
    assert refused.headers["cache-control"].startswith("no-store")
    assert refused.headers["x-content-type-options"] == "nosniff"
    assert refused.headers["access-control-allow-origin"] == origin
    assert refused.headers["access-control-allow-credentials"] == "true"
    assert "retry-after" in refused.headers["access-control-expose-headers"].lower()

    neighbour = await _refresh_from(NEIGHBOUR, origin)
    assert neighbour.status_code != 503


async def test_a_blocked_refresh_grants_no_cors_to_a_foreign_origin(client):
    await _block(IP)

    refused = await _refresh_from(IP, "https://evil.example")

    assert refused.status_code == 503
    assert "access-control-allow-origin" not in refused.headers


# --- The API process -------------------------------------------------------------------------


class _FakePool:
    async def aclose(self) -> None:
        return None


@pytest.fixture
def boot(client, monkeypatch):
    """The lifespan without a database or a real Redis, as `tests/test_main_resilience.py` boots."""
    from app import main
    from app.services.erasure import ledger

    settings = get_settings().model_copy(update={"auto_create_schema": False})

    async def open_redis(*_args: Any, **_kwargs: Any) -> _FakePool:
        return _FakePool()

    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(ledger, "startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.authority_repair.startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.sessions.startup_guard", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(main, "open_redis", open_redis)
    return main


def _secops_task_names() -> set[str]:
    return {
        task.get_name() for task in asyncio.all_tasks() if task.get_name().startswith("secops-")
    }


async def test_lifespan_with_secops_off_starts_nothing(boot, monkeypatch):
    # Recorders, not `banned`: the load guard would swallow its AssertionError.
    refresh = Recorder(0)
    reload_ranges = Recorder(0)
    monkeypatch.setattr(blocks, "refresh_active", refresh)
    monkeypatch.setattr(feeds, "reload_ranges", reload_ranges)

    async with boot.lifespan(FastAPI()):
        assert _secops_task_names() == set()

    assert (len(refresh.calls), len(reload_ranges.calls)) == (0, 0)


async def test_lifespan_with_secops_on_loads_state_and_hosts_the_loop(secops_on, boot, monkeypatch):
    refresh = Recorder(0)
    reload_ranges = Recorder(0)
    monkeypatch.setattr(blocks, "refresh_active", refresh)
    monkeypatch.setattr(feeds, "reload_ranges", reload_ranges)

    async with boot.lifespan(FastAPI()):
        assert _secops_task_names() == {"secops-flush-api"}
        assert (len(refresh.calls), len(reload_ranges.calls)) == (1, 1)

    assert _secops_task_names() == set()


async def test_a_failed_load_never_stops_startup(secops_on, boot, monkeypatch):
    refresh = Recorder(error=RuntimeError("no database"))
    reload_ranges = Recorder(error=RuntimeError("no database"))
    monkeypatch.setattr(blocks, "refresh_active", refresh)
    monkeypatch.setattr(feeds, "reload_ranges", reload_ranges)

    async with boot.lifespan(FastAPI()):
        assert _secops_task_names() == {"secops-flush-api"}

    # Each is guarded on its own, so the first failing does not skip the second.
    assert (len(refresh.calls), len(reload_ranges.calls)) == (1, 1)


async def test_a_hung_load_never_stops_startup(secops_on, boot, monkeypatch):
    reload_ranges = Recorder(0)
    monkeypatch.setattr(blocks, "refresh_active", hang)
    monkeypatch.setattr(feeds, "reload_ranges", reload_ranges)
    monkeypatch.setattr(flusher, "CHORE_DEADLINE_S", 0.01)

    async with asyncio.timeout(5), boot.lifespan(FastAPI()):
        assert _secops_task_names() == {"secops-flush-api"}

    assert len(reload_ranges.calls) == 1


async def test_final_flush_runs_before_engine_dispose(boot, monkeypatch):
    order: list[str] = []

    async def final_flush() -> None:
        order.append("final_flush")

    async def dispose() -> None:
        order.append("dispose")

    monkeypatch.setattr(flusher, "final_flush", final_flush)
    monkeypatch.setattr(boot.engine, "dispose", dispose)

    async with boot.lifespan(FastAPI()):
        pass

    assert order == ["final_flush", "dispose"]


class _Session:
    commits = 0

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def commit(self) -> None:
        type(self).commits += 1


async def _until(predicate: Any) -> None:
    while not predicate():
        await asyncio.sleep(0.01)


async def _run_snapshot_loop(monkeypatch, *, capture: Any, check: Any, done: Any) -> None:
    from app import main

    _Session.commits = 0
    monkeypatch.setattr(main, "capture_snapshot", capture)
    monkeypatch.setattr(main, "SessionLocal", _Session)
    monkeypatch.setattr(deadman, "check_tick_age", check)
    state_holder = SimpleNamespace(redis="live pool")
    task = asyncio.create_task(main._snapshot_loop("api", state_holder, interval_s=0))
    try:
        await asyncio.wait_for(_until(done), timeout=5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_snapshot_loop_survives_a_deadman_failure(monkeypatch):
    check = Recorder(error=RuntimeError("secret detail"))

    await _run_snapshot_loop(
        monkeypatch, capture=Recorder(None), check=check, done=lambda: _Session.commits >= 3
    )

    assert _Session.commits >= 3
    assert len(check.calls) >= 2
    assert check.calls[0] == {"redis": "live pool"}


async def test_a_failed_snapshot_still_checks_the_deadman(monkeypatch):
    check = Recorder(False)

    await _run_snapshot_loop(
        monkeypatch,
        capture=Recorder(error=RuntimeError("no gauges")),
        check=check,
        done=lambda: len(check.calls) >= 2,
    )

    assert _Session.commits == 0


async def test_a_hung_snapshot_still_checks_the_deadman(monkeypatch):
    from app import main

    check = Recorder(False)
    monkeypatch.setattr(main, "_SNAPSHOT_DEADLINE_S", 0.01)

    await _run_snapshot_loop(
        monkeypatch, capture=hang, check=check, done=lambda: len(check.calls) >= 2
    )

    assert check.calls[0] == {"redis": "live pool"}


async def test_a_hung_deadman_still_takes_snapshots(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "_DEADMAN_DEADLINE_S", 0.01)

    await _run_snapshot_loop(
        monkeypatch, capture=Recorder(None), check=hang, done=lambda: _Session.commits >= 2
    )


async def test_a_silent_redis_still_checks_the_deadman(monkeypatch):
    """The arq pool sets no socket timeout, so a Redis that answers nothing hangs `info()`."""
    from app import main

    silent = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(65536):
            if not silent.is_set():
                reply = b"+PONG\r\n" if b"PING" in data.upper() else b"+OK\r\n"
                writer.write(reply * (data.count(b"*") or 1))
                await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    settings = RedisSettings(host="127.0.0.1", port=port, conn_retries=0)
    pool = await asyncio.wait_for(create_pool(settings), timeout=5)
    silent.set()

    async def capture(_session: Any, _engine: Any, _role: str, *, redis: Any) -> None:
        await redis_health(pool)

    check = Recorder(False)
    monkeypatch.setattr(main, "_SNAPSHOT_DEADLINE_S", 0.05)
    try:
        await _run_snapshot_loop(
            monkeypatch, capture=capture, check=check, done=lambda: len(check.calls) >= 2
        )
    finally:
        server.close()
        await pool.aclose(close_connection_pool=True)


async def test_a_stalled_relay_still_records_the_webhook(client, secops_on, monkeypatch):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", datetime.now(UTC) - timedelta(hours=1))
    monkeypatch.setattr(get_settings(), "secops_alert_emails", ["ops@example.test"])
    monkeypatch.setattr(deadman, "post_webhook", AsyncMock(return_value=True))
    monkeypatch.setattr(deadman, "send_email", hang)
    monkeypatch.setattr(deadman, "_MAIL_WAIT_S", 0.01)

    async with db.SessionLocal() as session:
        async with asyncio.timeout(5):
            assert await deadman.check_tick_age(session, redis=None) is True
        assert "alerted_for_tick" in await state.read_deadman(session)


# --- The flusher's chores --------------------------------------------------------------------


@pytest.fixture
def chores(secops_on, monkeypatch):
    clock = SimpleNamespace(now=1000.0, refresh=Recorder(1), reload=Recorder(1))
    monkeypatch.setattr(flusher, "_monotonic", lambda: clock.now)
    monkeypatch.setattr(blocks, "refresh_active", clock.refresh)
    monkeypatch.setattr(feeds, "reload_ranges", clock.reload)
    return clock


async def test_api_chores_run_each_on_its_own_interval(chores):
    await flusher._periodic("api")
    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (1, 1)

    chores.now += BLOCK_REFRESH_S - 1
    await flusher._periodic("api")
    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (1, 1)

    chores.now += 1
    await flusher._periodic("api")
    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (2, 1)

    chores.now = 1000.0 + FEED_RELOAD_S
    await flusher._periodic("api")
    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (3, 2)


async def test_worker_chores_reload_ranges_only(chores):
    await flusher._periodic("worker")

    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (0, 1)


async def test_chores_stop_at_the_flag(chores, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    await flusher._periodic("api")

    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (0, 0)


async def test_a_failed_chore_spares_the_next_and_retries_at_once(chores, caplog):
    chores.refresh.error = RuntimeError("postgres://secret-host")

    await flusher._periodic("api")
    assert (len(chores.refresh.calls), len(chores.reload.calls)) == (1, 1)
    assert "secret-host" not in caplog.text

    chores.refresh.error = None
    chores.now += 1
    await flusher._periodic("api")
    assert len(chores.refresh.calls) == 2


async def test_a_hung_chore_cannot_stall_the_flusher(chores, monkeypatch):
    monkeypatch.setattr(blocks, "refresh_active", hang)
    monkeypatch.setattr(flusher, "CHORE_DEADLINE_S", 0.01)

    await asyncio.wait_for(flusher._periodic("api"), timeout=2)

    assert len(chores.reload.calls) == 1


async def test_a_lift_reaches_the_process_on_the_next_chore(client, secops_on):
    await _block(IP)
    network, coarse = pseudonym.network_keys(IP)
    assert blocks.is_blocked(network, coarse, datetime.now(UTC)) is not None

    async with db.SessionLocal() as session:
        rows = await blocks.list_blocks(session, now=datetime.now(UTC))
        await blocks.lift_block(session, rows[0].id, actor=CLI_ACTOR, now=datetime.now(UTC))
        await session.commit()
    await flusher._periodic("api")

    assert blocks.is_blocked(network, coarse, datetime.now(UTC)) is None
