"""Primitive-only budgets: no HTTP production caller is adopted in this package."""

from __future__ import annotations

import asyncio
import inspect
import os
import threading
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.services import cost_admission as admission
from app.services.ratelimit import limiter_registry

pytestmark = pytest.mark.asyncio


class ScriptClient:
    def __init__(self, result=1, failure=None, stalled=False):
        self.result, self.failure, self.stalled = result, failure, stalled
        self.calls = []

    async def eval(self, script, number, *args):
        self.calls.append((script, number, args))
        if self.stalled:
            await asyncio.Event().wait()
        if self.failure:
            raise self.failure
        return self.result


async def test_anonymous_fixed_key_and_saturation_stop_work_before_lookup():
    client = ScriptClient()
    for _ in range(300):
        await admission.admit_anonymous(client)
    assert len({call[2][0] for call in client.calls}) == 1
    assert client.calls[0][1:] == (1, ("rl:anonymous:global:v1", 120, 1000))
    assert list(inspect.signature(admission.admit_anonymous).parameters) == ["redis"]
    counts = {"lookup": 0, "kdf": 0}

    async def request():
        await admission.admit_anonymous(ScriptClient(result=0))
        counts["lookup"] += 1
        counts["kdf"] += 1

    with pytest.raises(HTTPException) as rejected:
        await request()
    assert rejected.value.status_code == 503
    assert rejected.value.headers == {"Retry-After": "1"}
    assert rejected.value.detail == {
        "code": "resource_busy",
        "message": "Sign-in checks are busy. Try again in 1 second.",
    }
    assert counts == {"lookup": 0, "kdf": 0}


@pytest.mark.parametrize(
    "client",
    [
        None,
        ScriptClient(failure=ConnectionError("private details")),
        ScriptClient(stalled=True),
        ScriptClient(result="bad reply"),
    ],
)
async def test_store_outages_are_bounded_closed_and_sanitized(client, monkeypatch, caplog):
    monkeypatch.setattr(admission, "STORE_DEADLINE_SECONDS", 0.01)
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(admission.admit_anonymous(client), 0.5)
    assert error.value.status_code == 503
    assert error.value.headers == {"Retry-After": "5"}
    assert error.value.detail == {
        "code": "security_store_unavailable",
        "message": "Sign-in checks are temporarily unavailable. Try again in 5 seconds.",
    }
    assert not caplog.records


@asynccontextmanager
async def held_work(*, family_id=None, family_engine=None):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    stop = threading.Event()

    def work():
        loop.call_soon_threadsafe(entered.set)
        if not stop.wait(60):
            raise RuntimeError("test worker not released")
        return "finished"

    before = set(admission._OWNED_TASKS)
    task = asyncio.create_task(
        admission.run_kdf(work, family_id=family_id, family_engine=family_engine)
    )
    owned = set()
    try:
        await asyncio.wait_for(entered.wait(), 30)
        owned = admission._OWNED_TASKS - before
        yield task, stop
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
        await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), 30)


async def test_process_capacity_rejects_before_submission_and_keeps_loop_responsive():
    async with held_work(), held_work():
        ran = []
        with pytest.raises(HTTPException) as busy:
            await admission.run_kdf(lambda: ran.append(True))
        assert busy.value.status_code == 503
        assert busy.value.headers == {"Retry-After": "1"}
        assert busy.value.detail == {
            "code": "kdf_busy",
            "message": "Security checks are busy. Try again in 1 second.",
        }
        assert ran == []
        callback = asyncio.Event()
        asyncio.get_running_loop().call_soon(callback.set)
        await asyncio.wait_for(callback.wait(), 0.5)
    assert await admission.run_kdf(lambda: 42) == 42


async def test_caller_cancellation_and_repeated_cancel_retain_capacity_until_thread_exits():
    async with held_work() as (first, stop), held_work():
        for _ in range(4):
            first.cancel()
            await asyncio.sleep(0)
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(HTTPException):
            await admission.run_kdf(lambda: "must not enter")
        stop.set()
        owned = tuple(admission._OWNED_TASKS)
        await asyncio.wait_for(
            asyncio.gather(*[t for t in owned if t.done()], return_exceptions=True), 30
        )
    assert await admission.run_kdf(lambda: "released") == "released"


async def test_operation_exception_releases_capacity_and_propagates():
    def broken():
        raise LookupError("synthetic operation failure")

    for _ in range(3):
        with pytest.raises(LookupError, match="synthetic"):
            await admission.run_kdf(broken)
    assert await admission.run_kdf(lambda: "next") == "next"


async def test_owned_task_exceptions_after_caller_cancellation_are_observed():
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    stop = threading.Event()
    failures = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: failures.append(context))

    def broken():
        loop.call_soon_threadsafe(entered.set)
        stop.wait(60)
        raise LookupError("after cancellation")

    task = asyncio.create_task(admission.run_kdf(broken))
    try:
        await asyncio.wait_for(entered.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        owned = tuple(admission._OWNED_TASKS)
        stop.set()
        await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), 30)
        await asyncio.sleep(0)
        assert not failures
    finally:
        stop.set()
        loop.set_exception_handler(previous)


async def test_family_argument_misuse_and_non_pg_engine_never_submit():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    ran = []
    try:
        for args in (
            {"family_id": uuid.uuid4()},
            {"family_engine": engine},
            {"family_id": uuid.uuid4(), "family_engine": engine},
        ):
            with pytest.raises(ValueError):
                await admission.run_kdf(lambda: ran.append(True), **args)
        assert ran == []
    finally:
        await engine.dispose()


async def test_known_family_engine_failure_and_stall_refuse_before_work(monkeypatch):
    class Dialect:
        name = "postgresql"

    class BrokenEngine:
        dialect = Dialect()

        async def connect(self):
            raise ConnectionError("private DSN")

    class StalledEngine(BrokenEngine):
        async def connect(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(admission, "STORE_DEADLINE_SECONDS", 0.01)
    ran = []
    for engine in (BrokenEngine(), StalledEngine()):
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(
                admission.run_kdf(
                    lambda: ran.append(True), family_id=uuid.uuid4(), family_engine=engine
                ),
                0.5,
            )
        assert error.value.status_code == 503
        assert error.value.detail["code"] == "security_store_unavailable"
        assert error.value.headers == {"Retry-After": "5"}
    assert ran == []
    assert await admission.run_kdf(lambda: "capacity released") == "capacity released"


async def test_registry_describes_precise_new_bounds():
    registry = limiter_registry(Settings())
    assert (registry["anonymous.global"].ceiling, registry["anonymous.global"].window_seconds) == (
        120,
        1,
    )
    assert registry["anonymous.global"].key_source == "global"
    assert registry["kdf.process"].maximum_concurrency == 2
    assert registry["kdf.family"].maximum_concurrency == 1
    assert all(
        registry[key].outage_mode == "closed" and registry[key].wait_deadline_seconds == 1
        for key in ("anonymous.global", "kdf.process", "kdf.family")
    )


@pytest_asyncio.fixture
async def real_redis(monkeypatch):
    from redis.asyncio import Redis

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    key = f"s04-test:{uuid.uuid4().hex}:anonymous"
    monkeypatch.setattr(admission, "ANONYMOUS_KEY", key)
    async with Redis.from_url(url) as redis:
        try:
            await redis.ping()
            yield redis
        finally:
            await redis.delete(key)


@pytest.mark.foundation_redis
async def test_global_bucket_is_atomic_and_has_constant_cardinality(real_redis, monkeypatch):
    monkeypatch.setattr(admission, "ANONYMOUS_WINDOW_MS", 60000)
    decisions = await asyncio.gather(
        *(admission.admit_anonymous(real_redis) for _ in range(121)), return_exceptions=True
    )
    assert sum(value is None for value in decisions) == 120
    rejected = [value for value in decisions if isinstance(value, HTTPException)]
    assert len(rejected) == 1
    assert rejected[0].status_code == 503
    assert rejected[0].headers == {"Retry-After": "1"}
    assert 0 < await real_redis.pttl(admission.ANONYMOUS_KEY) <= 60000
    assert [item async for item in real_redis.scan_iter(match=admission.ANONYMOUS_KEY + "*")] == [
        admission.ANONYMOUS_KEY.encode()
    ]
    assert await real_redis.hget(admission.ANONYMOUS_KEY, "count") == b"120"


@pytest.mark.foundation_redis
async def test_redis_time_rollover_expiry_and_denial_do_not_extend_first_window(real_redis):
    assert admission.ANONYMOUS_WINDOW_MS == 1000
    await admission.admit_anonymous(real_redis)
    assert 0 < await real_redis.pttl(admission.ANONYMOUS_KEY) <= 1000
    await real_redis.eval(
        """
local now = redis.call('TIME')
local ms = tonumber(now[1])*1000 + math.floor(tonumber(now[2])/1000)
redis.call('HSET', KEYS[1], 'started', ms, 'count', 1)
redis.call('PEXPIRE', KEYS[1], 500)
""",
        1,
        admission.ANONYMOUS_KEY,
    )
    await admission.admit_anonymous(real_redis)
    assert await real_redis.hget(admission.ANONYMOUS_KEY, "count") == b"2"
    assert 0 < await real_redis.pttl(admission.ANONYMOUS_KEY) <= 500
    await real_redis.hset(admission.ANONYMOUS_KEY, "count", 120)
    with pytest.raises(HTTPException):
        await admission.admit_anonymous(real_redis)
    assert 0 < await real_redis.pttl(admission.ANONYMOUS_KEY) <= 500
    await real_redis.eval(
        """
local now = redis.call('TIME')
local ms = tonumber(now[1])*1000 + math.floor(tonumber(now[2])/1000)
redis.call('HSET', KEYS[1], 'started', ms-1001)
""",
        1,
        admission.ANONYMOUS_KEY,
    )
    await admission.admit_anonymous(real_redis)
    assert await real_redis.hget(admission.ANONYMOUS_KEY, "count") == b"1"
    await real_redis.pexpire(admission.ANONYMOUS_KEY, 0)
    await admission.admit_anonymous(real_redis)
    assert await real_redis.hget(admission.ANONYMOUS_KEY, "count") == b"1"


@pytest.mark.foundation_redis
async def test_independent_redis_clients_share_cap_and_lost_reply_keeps_expiry(
    real_redis, monkeypatch
):
    from redis.asyncio import Redis

    monkeypatch.setattr(admission, "ANONYMOUS_WINDOW_MS", 60000)

    class LostReply:
        async def eval(self, *args):
            await real_redis.eval(*args)
            raise ConnectionError("reply lost")

    with pytest.raises(HTTPException):
        await admission.admit_anonymous(LostReply())
    assert 0 < await real_redis.pttl(admission.ANONYMOUS_KEY) <= 60000
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as second:
        for index in range(119):
            await admission.admit_anonymous(second if index % 2 else real_redis)
        with pytest.raises(HTTPException):
            await admission.admit_anonymous(second)
    assert await real_redis.hget(admission.ANONYMOUS_KEY, "count") == b"120"


async def lease_available(engine, family_id):
    async with engine.begin() as connection:
        return await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"dm_kdf:{family_id}"},
        )


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", [0, 1])
async def test_family_lease_is_shared_between_engines_and_survives_cancellation(pg_race, first):
    other = create_async_engine(os.environ["DM_TEST_DATABASE_URL"], pool_size=3)
    engines = (pg_race.engine, other)
    family_id = uuid.uuid4()
    second_family = uuid.uuid4()

    async def interleave():
        async with held_work(family_id=family_id, family_engine=engines[first]) as (task, stop):
            assert not await lease_available(engines[1 - first], family_id)
            with pytest.raises(HTTPException) as busy:
                await admission.run_kdf(
                    lambda: "must not run", family_id=family_id, family_engine=engines[1 - first]
                )
            assert busy.value.detail["code"] == "kdf_busy"
            async with held_work(family_id=second_family, family_engine=engines[1 - first]):
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert not await lease_available(pg_race.engine, family_id)
            stop.set()
        assert await lease_available(other, family_id)

    try:
        await pg_race.run(interleave)
    finally:
        await other.dispose()


@pytest.mark.pg
@pytest.mark.pg_race
async def test_family_exception_releases_lease_and_connection_loss_withholds_result(pg_race):
    family_id = uuid.uuid4()

    def broken():
        raise LookupError("synthetic")

    with pytest.raises(LookupError):
        await admission.run_kdf(broken, family_id=family_id, family_engine=pg_race.engine)
    assert await lease_available(pg_race.engine, family_id)

    async def interleave():
        async with held_work(family_id=family_id, family_engine=pg_race.engine) as (task, stop):
            async with pg_race.observer() as session:
                # Only terminate the backend owning this exact synthetic family's advisory lease.
                key = f"dm_kdf:{family_id}"
                pid = await session.scalar(
                    text("""
SELECT pid FROM pg_locks
WHERE locktype = 'advisory' AND granted
AND classid = ((hashtextextended(:key, 0) >> 32) & 4294967295)::oid
AND objid = (hashtextextended(:key, 0) & 4294967295)::oid
AND objsubid = 1
"""),
                    {"key": key},
                )
                assert pid is not None
                assert await session.scalar(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
            stop.set()
            with pytest.raises(HTTPException) as error:
                await task
            assert error.value.detail["code"] == "security_store_unavailable"

    await pg_race.run(interleave)
    assert await lease_available(pg_race.engine, family_id)


@pytest.mark.parametrize("reply", [True, False, None, b"1", 1.0, -1, 2])
async def test_malformed_store_replies_never_admit(reply):
    with pytest.raises(HTTPException) as error:
        await admission.admit_anonymous(ScriptClient(result=reply))
    assert error.value.status_code == 503
    assert error.value.detail["code"] == "security_store_unavailable"


@pytest.mark.parametrize("failed_phase", ["close", "rollback", "confirm"])
async def test_family_store_cleanup_and_confirmation_errors_are_retryable(failed_phase):
    class Transaction:
        is_active = True

        async def rollback(self):
            if failed_phase == "rollback":
                raise ConnectionError("private rollback details")

    class Connection:
        invalidated = False

        async def begin(self):
            return Transaction()

        async def scalar(self, statement, parameters):
            return True

        async def execute(self, statement):
            if failed_phase == "confirm":
                raise ConnectionError("private confirmation details")

        async def close(self):
            if failed_phase == "close":
                raise ConnectionError("private close details")

        async def invalidate(self):
            self.invalidated = True

    class Dialect:
        name = "postgresql"

    class Engine:
        dialect = Dialect()

        async def connect(self):
            return Connection()

    with pytest.raises(HTTPException) as error:
        await admission.run_kdf(lambda: "computed", family_id=uuid.uuid4(), family_engine=Engine())
    assert error.value.status_code == 503
    assert error.value.detail["code"] == "security_store_unavailable"
    assert await admission.run_kdf(lambda: "later") == "later"


# Public capability work is bounded per process, refused immediately.
async def test_capability_work_admits_two_per_process_and_refuses_the_third(db_session):
    family = uuid.uuid4()
    entered = asyncio.Event()
    release = asyncio.Event()
    holders = 0

    async def hold():
        nonlocal holders
        async with admission.capability_work(db_session, family_id=family):
            holders += 1
            if holders == 2:
                entered.set()
            await release.wait()

    tasks = [asyncio.create_task(hold()) for _ in range(2)]
    await asyncio.wait_for(entered.wait(), 5)
    with pytest.raises(HTTPException) as refused:
        async with admission.capability_work(db_session, family_id=family):
            pytest.fail("a third build ran")
    assert refused.value.status_code == 503
    assert refused.value.headers == {"Retry-After": "1"}
    assert refused.value.detail["code"] == "resource_busy"
    release.set()
    await asyncio.gather(*tasks)
    # Slots return after the work ends, including when it fails.
    with pytest.raises(RuntimeError):
        async with admission.capability_work(db_session, family_id=family):
            raise RuntimeError("build failed")
    async with admission.capability_work(db_session, family_id=family):
        pass


async def test_thread_work_to_completion_waits_for_the_thread_then_stays_cancelled():
    """The capability_work primitive: a cancelled caller resumes only after its thread
    ends, still raises CancelledError, and never sees (or logs) the thread's result."""
    started, finish = threading.Event(), threading.Event()
    ended = threading.Event()

    def work():
        started.set()
        assert finish.wait(10)
        ended.set()
        raise RuntimeError("late failure the cancelled caller must not surface")

    caller = asyncio.create_task(admission.thread_work_to_completion(work))
    assert await asyncio.to_thread(started.wait, 5)
    caller.cancel()
    await asyncio.sleep(0.05)
    assert not caller.done() and not ended.is_set()
    caller.cancel()  # a second cancel still waits
    await asyncio.sleep(0.05)
    assert not caller.done()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert ended.is_set()
    assert await admission.thread_work_to_completion(lambda: "done") == "done"
    with pytest.raises(ValueError):
        await admission.thread_work_to_completion(lambda: int("x"))


async def test_thread_work_to_completion_does_not_spin_under_anyio_cancellation(monkeypatch):
    """Requests run inside anyio task groups (BaseHTTPMiddleware), whose cancel scope
    re-delivers its cancellation on every loop tick. The wait for the thread must be
    entered once, not re-entered per tick, and the task still ends cancelled."""
    import anyio

    waits: list[int] = []

    class CountingAsyncio:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def wait(self, *args, **kwargs):
            waits.append(1)
            return await asyncio.wait(*args, **kwargs)

    monkeypatch.setattr(admission, "asyncio", CountingAsyncio())
    started, finish = threading.Event(), threading.Event()
    continued: list[str] = []

    def work():
        started.set()
        assert finish.wait(10)
        return "late"

    async def run():
        await admission.thread_work_to_completion(work)
        continued.append("after")

    async with anyio.create_task_group() as tg:
        tg.start_soon(run)
        with anyio.CancelScope(shield=True):
            assert await anyio.to_thread.run_sync(started.wait, 5)
            tg.cancel_scope.cancel()
            await anyio.sleep(0.2)  # the thread is still running: no busy loop meanwhile
            finish.set()
    assert len(waits) == 1
    assert continued == []


async def test_thread_work_to_completion_closes_a_late_result_when_cancellation_wins():
    """A cancelled caller never receives the result, so ``on_late_result`` releases it
    (an open file, a pooled HTTP body) instead of leaving it to the garbage collector."""
    started, finish = threading.Event(), threading.Event()
    closed: list[str] = []

    def work():
        started.set()
        assert finish.wait(10)
        return "handle"

    caller = asyncio.create_task(
        admission.thread_work_to_completion(work, on_late_result=closed.append)
    )
    assert await asyncio.to_thread(started.wait, 5)
    caller.cancel()
    await asyncio.sleep(0.05)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert closed == ["handle"]
    # Not cancelled: the caller owns the result, nothing is closed for it.
    assert await admission.thread_work_to_completion(lambda: "x", on_late_result=closed.append)
    assert closed == ["handle"]


# --- Actual-work ownership in the one shared KDF lane ---------------------


class CountingSlots:
    """The real BoundedSemaphore, observed: acquisitions and current holders."""

    def __init__(self) -> None:
        self.real = threading.BoundedSemaphore(2)
        self.acquired = 0
        self.held = 0

    def acquire(self, blocking=True):
        ok = self.real.acquire(blocking=blocking)
        if ok:
            self.acquired += 1
            self.held += 1
        return ok

    def release(self):
        self.held -= 1
        self.real.release()


@pytest.fixture
def kdf_slots(monkeypatch):
    slots = CountingSlots()
    monkeypatch.setattr(admission, "_PROCESS_SLOTS", slots)
    return slots


class KdfTaskEntryCase:
    """Cancels ONLY the module-owned KDF task before its first step, through the actual
    ``asyncio.create_task`` seam; observes real slot acquisitions and executor submits."""

    def __init__(self, monkeypatch, slots: CountingSlots) -> None:
        self.monkeypatch, self.slots = monkeypatch, slots
        self.submissions = 0
        real_thread_work = admission._thread_work

        async def counted(operation):
            self.submissions += 1
            return await real_thread_work(operation)

        monkeypatch.setattr(admission, "_thread_work", counted)

    async def cancel_before_first_step(self) -> None:
        real_create = asyncio.create_task
        cancelled = []

        def create(coro, **kwargs):
            task = real_create(coro, **kwargs)
            if getattr(coro, "__qualname__", "").endswith("_owned_kdf") and not cancelled:
                task.cancel()
                cancelled.append(task)
            return task

        self.monkeypatch.setattr(admission.asyncio, "create_task", create)
        try:
            with pytest.raises(asyncio.CancelledError):
                await admission.run_kdf(lambda: "must not run")
        finally:
            self.monkeypatch.setattr(admission.asyncio, "create_task", real_create)
        assert cancelled and cancelled[0].cancelled()
        await asyncio.sleep(0)  # done callbacks run

    async def run_two_successfully(self) -> list[str]:
        barrier = threading.Barrier(2, timeout=10)

        def work(name):
            barrier.wait()  # both slots must be free at the same time
            return name

        return list(
            await asyncio.gather(
                admission.run_kdf(lambda: work("left")), admission.run_kdf(lambda: work("right"))
            )
        )

    @property
    def active_threads(self) -> int:
        return self.slots.held

    @property
    def open_leases(self) -> int:
        return len(admission._OWNED_TASKS)


@pytest.fixture
def kdf_task_entry_case(monkeypatch, kdf_slots):
    return KdfTaskEntryCase(monkeypatch, kdf_slots)


async def test_cancel_before_owned_body_does_not_leak_kdf_slots(kdf_task_entry_case):
    case = kdf_task_entry_case
    await case.cancel_before_first_step()
    assert case.submissions == 0
    assert await case.run_two_successfully() == ["left", "right"]
    assert case.active_threads == 0
    assert case.open_leases == 0


class _Dialect:
    name = "postgresql"


class LeaseEngine:
    """A PostgreSQL-shaped engine whose advisory try-lock answers ``admit``; it records the
    order of lease and slot events and whether each lease transaction was released."""

    def __init__(self, events: list[str], admit: bool = True) -> None:
        self.dialect = _Dialect()
        self.events, self.admit = events, admit
        self.released = 0

    async def connect(self):
        engine = self

        class Transaction:
            is_active = True

            async def rollback(self):
                engine.released += 1

        class Connection:
            invalidated = False

            async def begin(self):
                return Transaction()

            async def scalar(self, statement, parameters):
                engine.events.append(f"lease:{parameters['key'].split(':', 1)[0]}")
                return engine.admit

            async def execute(self, statement):
                return None

            async def close(self):
                return None

            async def invalidate(self):
                self.invalidated = True

        return Connection()


async def test_known_family_takes_the_family_lease_before_a_process_slot(monkeypatch):
    events: list[str] = []

    class OrderedSlots(CountingSlots):
        def acquire(self, blocking=True):
            events.append("slot")
            return super().acquire(blocking)

    slots = OrderedSlots()
    monkeypatch.setattr(admission, "_PROCESS_SLOTS", slots)
    engine = LeaseEngine(events)
    assert (
        await admission.run_kdf(lambda: "ok", family_id=uuid.uuid4(), family_engine=engine) == "ok"
    )
    assert events == ["lease:dm_kdf", "slot"]
    assert slots.held == 0 and engine.released == 1


async def test_a_refused_family_never_occupies_a_process_slot(kdf_slots):
    """A flood of one family's duplicates is refused at its lease and never takes (even
    momentarily) a local slot another family could use."""
    engine = LeaseEngine([], admit=False)
    ran = []
    for _ in range(5):
        with pytest.raises(HTTPException) as busy:
            await admission.run_kdf(
                lambda: ran.append(True), family_id=uuid.uuid4(), family_engine=engine
            )
        assert busy.value.detail["code"] == "kdf_busy"
        assert busy.value.headers == {"Retry-After": "1"}
    assert ran == []
    assert kdf_slots.acquired == 0
    assert engine.released == 5


async def test_local_saturation_releases_the_just_acquired_lease_without_work(kdf_slots):
    engine = LeaseEngine([])
    async with held_work(), held_work():
        ran = []
        with pytest.raises(HTTPException) as busy:
            await admission.run_kdf(
                lambda: ran.append(True), family_id=uuid.uuid4(), family_engine=engine
            )
        assert busy.value.detail["code"] == "kdf_busy"
        assert ran == []
        assert engine.released == 1
    assert kdf_slots.held == 0


async def test_combined_auth_mint_and_recovery_occupancy_is_two(kdf_slots):
    """Sign-in verify, a share-link mint and recovery preparation share ONE two-slot lane."""
    from app.security.passwords import hash_password_async, verify_password_async

    loop = asyncio.get_running_loop()
    entered, stop = asyncio.Event(), threading.Event()

    def held():
        loop.call_soon_threadsafe(entered.set)
        stop.wait(30)
        return "held"

    first = asyncio.create_task(admission.run_kdf(held))
    await asyncio.wait_for(entered.wait(), 10)
    entered.clear()
    second = asyncio.create_task(admission.run_kdf(held))
    await asyncio.wait_for(entered.wait(), 10)
    try:
        assert kdf_slots.held == 2
        for call in (
            lambda: verify_password_async("x", "$argon2id$bad"),
            lambda: hash_password_async("synthetic share password"),
        ):
            with pytest.raises(HTTPException) as busy:
                await call()
            assert busy.value.detail["code"] == "kdf_busy"
    finally:
        stop.set()
        await asyncio.gather(first, second)
    assert kdf_slots.held == 0


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", [0, 1])
async def test_blocking_observer_waits_on_the_live_lease_until_the_thread_exits(pg_race, first):
    """For release proof only: an observer takes the BLOCKING form of the exact admission key
    and is witnessed waiting on the KDF lease; it stays blocked after caller cancellation
    until the thread exits. Reversed engine/winner by parameter."""
    other = create_async_engine(os.environ["DM_TEST_DATABASE_URL"], pool_size=3)
    engines = (pg_race.engine, other)
    family_id = uuid.uuid4()

    async def interleave():
        async with held_work(family_id=family_id, family_engine=engines[first]) as (task, stop):
            async with pg_race.participant("observer") as observer:
                lease_pid = None
                async with pg_race.observer() as session:
                    key = f"dm_kdf:{family_id}"
                    lease_pid = await session.scalar(
                        text("""
SELECT pid FROM pg_locks
WHERE locktype = 'advisory' AND granted
AND classid = ((hashtextextended(:key, 0) >> 32) & 4294967295)::oid
AND objid = (hashtextextended(:key, 0) & 4294967295)::oid
AND objsubid = 1
"""),
                        {"key": key},
                    )
                assert lease_pid is not None
                waiting = asyncio.create_task(
                    observer.session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_kdf:{family_id}"},
                    )
                )
                await pg_race.assert_blocked(observer.pid, lease_pid)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await pg_race.assert_blocked(observer.pid, lease_pid)  # still the live thread
                stop.set()
                await waiting

    try:
        await pg_race.run(interleave)
    finally:
        await other.dispose()
