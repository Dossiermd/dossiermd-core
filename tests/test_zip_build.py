"""Family-first ZIP admission and the bounded off-loop ZIP sink.

Unit cases use a PostgreSQL-shaped lease adapter with REAL shared lease state (a held key
refuses every other holder) over the real process slots and the real ZIP executor threads.
The PG cases at the end use real independent engines and need PostgreSQL.
"""

from __future__ import annotations

import asyncio
import io
import os
import threading
import uuid
import zipfile

import anyio
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.services import zip_build

pytestmark = pytest.mark.asyncio


class LeaseStore:
    """Shared advisory-lease state across fake engines (one key, one holder)."""

    def __init__(self) -> None:
        self.held: set[str] = set()
        self.attempts: list[str] = []
        self.closed = 0


class LeaseEngine:
    class _Dialect:
        name = "postgresql"

    def __init__(self, store: LeaseStore, *, broken: bool = False, yielding: bool = False) -> None:
        self.dialect = self._Dialect()
        self.store, self.broken, self.yielding = store, broken, yielding

    async def connect(self):
        if self.broken:
            raise ConnectionError("private DSN")
        store, yielding = self.store, self.yielding
        taken: list[str] = []

        class Transaction:
            is_active = True

            async def rollback(self):
                if yielding:
                    # A real driver round trip: a checkpoint an unshielded cancel interrupts.
                    await asyncio.sleep(0)
                for key in taken:
                    store.held.discard(key)
                taken.clear()

        class Connection:
            invalidated = False

            async def begin(self):
                return Transaction()

            async def scalar(self, statement, parameters):
                key = parameters["key"]
                store.attempts.append(key)
                if key in store.held:
                    return False
                store.held.add(key)
                taken.append(key)
                return True

            async def execute(self, statement):
                return None

            async def close(self):
                store.closed += 1

            async def invalidate(self):
                self.invalidated = True

        return Connection()


class Slots:
    """The real process semaphore, observed."""

    def __init__(self) -> None:
        self.real = threading.BoundedSemaphore(2)
        self.acquired = 0
        self.held = 0
        self.peak = 0

    def acquire(self, blocking=True):
        ok = self.real.acquire(blocking=blocking)
        if ok:
            self.acquired += 1
            self.held += 1
            self.peak = max(self.peak, self.held)
        return ok

    def release(self):
        self.held -= 1
        self.real.release()


@pytest.fixture
def slots(monkeypatch):
    observed = Slots()
    monkeypatch.setattr(zip_build, "_ZIP_SLOTS", observed)
    return observed


async def _parked_build(family_id, engine, entered: asyncio.Event, release: threading.Event):
    loop = asyncio.get_running_loop()
    async with zip_build.zip_build_slot(family_id, family_engine=engine) as slot:

        def park():
            loop.call_soon_threadsafe(entered.set)
            release.wait(30)
            return threading.current_thread().name

        return await slot.run(park)


async def test_a_family_flood_refuses_at_its_lease_and_never_takes_a_process_slot(slots):
    store = LeaseStore()
    a, b = uuid.uuid4(), uuid.uuid4()
    entered, release = asyncio.Event(), threading.Event()
    holder = asyncio.create_task(_parked_build(a, LeaseEngine(store), entered, release))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert slots.acquired == 1
        statuses = []
        for _ in range(20):
            with pytest.raises(HTTPException) as busy:
                async with zip_build.zip_build_slot(a, family_engine=LeaseEngine(store)):
                    pass
            statuses.append(busy.value.status_code)
            assert busy.value.detail["code"] == "zip_busy"
            assert busy.value.headers == {"Retry-After": "1"}
        assert statuses == [503] * 20
        assert slots.acquired == 1  # no A contender ever held a local slot
        # B builds alongside A.
        async with zip_build.zip_build_slot(b, family_engine=LeaseEngine(store)) as slot:
            name = await slot.run(lambda: threading.current_thread().name)
            assert name.startswith("zip-build")
        assert slots.peak == 2
    finally:
        release.set()
        assert (await holder).startswith("zip-build")
    assert slots.held == 0 and not store.held


async def test_two_families_fill_the_process_and_a_third_refuses_before_any_thread(slots):
    store = LeaseStore()
    release = threading.Event()
    events = [asyncio.Event(), asyncio.Event()]
    holders = [
        asyncio.create_task(_parked_build(uuid.uuid4(), LeaseEngine(store), event, release))
        for event in events
    ]
    try:
        for event in events:
            await asyncio.wait_for(event.wait(), 10)
        submitted = []
        third = uuid.uuid4()
        with pytest.raises(HTTPException) as busy:
            async with zip_build.zip_build_slot(third, family_engine=LeaseEngine(store)) as slot:
                await slot.run(lambda: submitted.append(True))
        assert busy.value.detail["code"] == "zip_busy"
        assert submitted == []
        assert f"dm_zip:{third}" not in store.held  # the just-taken lease was released
        # The loop stays responsive while both ZIP workers are parked.
        started = asyncio.get_running_loop().time()
        await asyncio.sleep(0)
        assert asyncio.get_running_loop().time() - started < 1
    finally:
        release.set()
        await asyncio.gather(*holders)
    assert slots.held == 0


async def test_store_failure_is_a_retryable_refusal_with_no_local_fallback(slots, monkeypatch):
    from app.services import cost_admission

    monkeypatch.setattr(cost_admission, "STORE_DEADLINE_SECONDS", 0.01)
    with pytest.raises(HTTPException) as error:
        async with zip_build.zip_build_slot(
            uuid.uuid4(), family_engine=LeaseEngine(LeaseStore(), broken=True)
        ):
            pytest.fail("no local fallback")
    assert error.value.status_code == 503
    assert error.value.detail["code"] == "security_store_unavailable"
    assert error.value.headers == {"Retry-After": "5"}
    assert slots.acquired == 0


async def test_cancellation_waits_for_the_running_zip_thread_before_release(slots):
    store = LeaseStore()
    family = uuid.uuid4()
    entered, release = asyncio.Event(), threading.Event()
    task = asyncio.create_task(_parked_build(family, LeaseEngine(store), entered, release))
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # still owns the slot: the thread has not stopped
    assert slots.held == 1 and f"dm_zip:{family}" in store.held
    with pytest.raises(HTTPException):
        async with zip_build.zip_build_slot(family, family_engine=LeaseEngine(store)):
            pass
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert slots.held == 0 and not store.held


async def test_writer_keeps_zip_work_off_loop_in_bounded_submissions(slots):
    payload = os.urandom(3 * 1024 * 1024 + 17)
    loop_thread = threading.get_ident()
    threads: set[int] = set()
    real_open = zipfile.ZipFile.open

    def observed_open(self, *args, **kwargs):
        threads.add(threading.get_ident())
        return real_open(self, *args, **kwargs)

    zipfile.ZipFile.open = observed_open
    try:
        async with zip_build.zip_build_slot(uuid.uuid4(), family_engine=None) as slot:
            writer = zip_build.AsyncZipWriter(slot)
            await writer.write_path("data/big.bin", payload)
            source = io.BytesIO(b"x" * 2_500_000)
            await writer.copy_from("files/copy.bin", source, 0, 2_500_000)
            await writer.write_flat("Report.pdf", b"%PDF")
            with pytest.raises(ValueError, match="duplicate"):
                await writer.write_path("data/big.bin", b"duplicate")
            spool = await writer.finish()
    finally:
        zipfile.ZipFile.open = real_open
    assert writer.max_submission <= zip_build.ZIP_CHUNK
    assert loop_thread not in threads and threads
    with zipfile.ZipFile(spool) as archive:
        assert archive.read("data/big.bin") == payload
        assert archive.read("files/copy.bin") == b"x" * 2_500_000
        assert archive.read("Report.pdf") == b"%PDF"
    assert slots.held == 0


async def test_a_write_failure_aborts_and_releases_once(slots):
    async with zip_build.zip_build_slot(uuid.uuid4(), family_engine=None) as slot:
        writer = zip_build.AsyncZipWriter(slot)

        class Broken(io.BytesIO):
            def read(self, *args):
                raise OSError("disk full")

        with pytest.raises(OSError):
            await writer.copy_from("files/a.bin", Broken(b"x"), 0, 10)
        await writer.abort()
    assert slots.held == 0


@pytest.mark.security_foundation
@pytest.mark.parametrize("path", ["backup", "archive"])
async def test_every_builder_writes_its_zip_members_on_the_zip_workers(
    lease_client, monkeypatch, path
):
    client = lease_client
    """Builder thread inventory: every write-mode member open (and the backup's self-check
    read) of a real backup / archive build runs on a ``zip-build`` worker, never the loop."""
    from tests.recent_auth_cases import proof_headers
    from tests.test_export_budget import _auth, _ctx

    token, unit = await _ctx(client, f"zip-threads-{path}-{uuid.uuid4().hex[:8]}@example.com")
    headers = await proof_headers(client, _auth(token), unit)
    opened: list[tuple[str, str]] = []
    real_open = zipfile.ZipFile.open

    def observed_open(self, name, mode="r", *args, **kwargs):
        if self.mode != "r" or mode == "w":
            opened.append((threading.current_thread().name, mode))
        return real_open(self, name, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", observed_open)
    resp = await client.get(f"/families/{unit}/{path}", headers=headers)
    assert resp.status_code == 200, resp.text
    writes = [thread for thread, mode in opened if mode == "w"]
    assert writes, "the build wrote no members"
    assert all(thread.startswith("zip-build") for thread in writes), set(writes)
    with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
        assert archive.testzip() is None


async def test_an_anyio_cancelled_build_still_releases_its_lease_and_slot(slots):
    """Level-triggered anyio cancellation must not leave dm_zip:<family> held until GC."""
    store = LeaseStore()
    family = uuid.uuid4()
    with anyio.CancelScope() as scope:
        async with zip_build.zip_build_slot(
            family, family_engine=LeaseEngine(store, yielding=True)
        ) as slot:
            writer = zip_build.AsyncZipWriter(slot)
            await writer.write_path("a.txt", b"x")
            scope.cancel()
            try:
                await anyio.sleep(1)
            finally:
                await writer.abort()
    assert scope.cancelled_caught
    assert not store.held and store.closed == 1
    assert slots.held == 0


async def test_an_anyio_cancelled_capability_work_still_releases_its_lease():
    from types import SimpleNamespace

    from app.services import cost_admission

    store = LeaseStore()
    session = SimpleNamespace(bind=LeaseEngine(store, yielding=True))
    with anyio.CancelScope() as scope:
        async with cost_admission.capability_work(session, family_id=uuid.uuid4()):
            scope.cancel()
            await anyio.sleep(1)
    assert scope.cancelled_caught
    assert not store.held and store.closed == 1


# --- real PostgreSQL ----------------------------------------------------------------------


@pytest.mark.pg_race
@pytest.mark.parametrize("first", [0, 1])
async def test_zip_family_lease_is_shared_between_engines_and_blocks_an_observer(pg_race, first):
    other = create_async_engine(os.environ["DM_TEST_DATABASE_URL"], pool_size=3)
    engines = (pg_race.engine, other)
    family = uuid.uuid4()
    entered, release = asyncio.Event(), threading.Event()

    async def interleave():
        holder = asyncio.create_task(_parked_build(family, engines[first], entered, release))
        try:
            await entered.wait()
            with pytest.raises(HTTPException) as busy:
                async with zip_build.zip_build_slot(family, family_engine=engines[1 - first]):
                    pass
            assert busy.value.detail["code"] == "zip_busy"
            async with pg_race.participant("observer") as observer:
                async with pg_race.observer() as session:
                    key = f"dm_zip:{family}"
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
                waiting = asyncio.create_task(
                    observer.session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"dm_zip:{family}"},
                    )
                )
                await pg_race.assert_blocked(observer.pid, lease_pid)
                holder.cancel()
                await pg_race.assert_blocked(observer.pid, lease_pid)  # thread still running
                release.set()
                await waiting
        finally:
            release.set()
            await asyncio.gather(holder, return_exceptions=True)

    try:
        await pg_race.run(interleave)
    finally:
        await other.dispose()
