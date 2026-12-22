"""PostgreSQL proofs of the restore/replay fence.

Real PostgreSQL only: independent connections and PIDs, ``pg_blocking_pids`` witnesses in
both orderings through ``pg_race.assert_blocked``, the production guarded session class and
the real coordinator. Needs PostgreSQL and Redis:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... python -m pytest -p no:cacheprovider \
      -W ignore tests/test_restore_replay_pg.py

The fence is GLOBAL: an unfinished marker refuses every guarded transaction on the shared
disposable database, so every test removes its markers in ``finally`` (never run this file
in parallel with other PG files against one database).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.db as app_db
from app.config import get_settings
from app.models.restore_replay import RestoreReplay
from app.security.locks import RESTORE_REPLAY_LOCK_KEY
from app.services.erasure import restore
from app.services.erasure.restore import (
    RestoreGateBusyError,
    RestoreReplayPendingError,
    recovery_scope,
    resume_restore_replays,
)
from tests.edition import hosted_cases

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.security_foundation,
    pytest.mark.asyncio,
]
NS, RES = RESTORE_REPLAY_LOCK_KEY
PACKED = (NS << 32) | RES  # Same bits in the bigint namespace: must NOT conflict.
# A non-blocking probe of the exclusive mode (production WAITS for it; see recovery_scope).
TRY_EXCLUSIVE = "SELECT pg_try_advisory_xact_lock(:namespace, :resource)"


@pytest_asyncio.fixture
async def guarded(pg_race, monkeypatch, tmp_path):
    """Point production session/recovery code at the race database with the guarded class."""
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    factory = async_sessionmaker(
        pg_race.engine, expire_on_commit=False, sync_session_class=app_db.RestoreGuardedSession
    )
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    monkeypatch.setattr(restore, "_active_lease", None)
    created: list[uuid.UUID] = []
    try:
        yield factory, created
    finally:
        async with pg_race.observer() as session:
            if created:
                await session.execute(
                    delete(RestoreReplay).where(RestoreReplay.target_family_id.in_(created))
                )
                await session.commit()


async def _pending_marker(pg_race, created) -> uuid.UUID:
    family_id = uuid.uuid4()
    created.append(family_id)
    async with pg_race.observer() as session:
        session.add(
            RestoreReplay(
                target_family_id=family_id,
                generation=uuid.uuid4(),
                state="pending",
                checkpoint="restored",
            )
        )
        await session.commit()
    return family_id


_EXISTING_KEYS = {
    "family_crypto": (
        "SELECT pg_advisory_xact_lock(hashtext(:k))",
        {"k": f"dm_family_crypto:{uuid.uuid4()}"},
    ),
    "email": ("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))", {"k": "email-verify-probe"}),
    "repair": ("SELECT pg_advisory_xact_lock(hashtext(:k))", {"k": "authority_repair_actors_v1"}),
    "cost": (
        "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))",
        {"k": "cost-admission-probe"},
    ),
    "invitation": (
        "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))",
        {"k": "invitation-proof-probe"},
    ),
    "migration": ("SELECT pg_advisory_xact_lock(:k)", {"k": 0x646D5F6D69677261}),
    "bootstrap_pair": ("SELECT pg_advisory_xact_lock(7400, 1)", {}),
    "packed_bigint": ("SELECT pg_advisory_xact_lock(:k)", {"k": PACKED}),
}
# Hosted keys (the demo seed's lock) come from the private cases when the extension is loaded.
if (_hosted := hosted_cases("pg_race_cases")) is not None:
    _EXISTING_KEYS |= _hosted.EXISTING_LOCK_KEYS
_RESTORE_SQL = {
    "shared": "SELECT pg_advisory_xact_lock_shared(:namespace, :resource)",
    "exclusive": "SELECT pg_advisory_xact_lock(:namespace, :resource)",
}


@pytest.mark.parametrize("existing", sorted(_EXISTING_KEYS))
@pytest.mark.parametrize("mode", ["shared", "exclusive"])
@pytest.mark.parametrize("restore_first", [True, False])
async def test_restore_lock_does_not_interfere_with_existing_keys(
    pg_race, existing, mode, restore_first
):
    """Primitive namespace test: two raw connections WITHOUT the serving hook (its shared
    restore lease would confound it). Each acquisition succeeds while the other is held."""
    other_sql, other_params = _EXISTING_KEYS[existing]
    restore_params = {"namespace": NS, "resource": RES}
    async with pg_race.participant("first") as first, pg_race.participant("second") as second:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            if restore_first:
                await first.session.execute(text(_RESTORE_SQL[mode]), restore_params)
                await second.session.execute(text(other_sql), other_params)
            else:
                await first.session.execute(text(other_sql), other_params)
                await second.session.execute(text(_RESTORE_SQL[mode]), restore_params)
        async with pg_race.observer() as observer:
            rows = (
                await observer.execute(
                    text(
                        "SELECT pid, classid::bigint, objid::bigint, objsubid FROM pg_locks "
                        "WHERE locktype = 'advisory' AND pid IN (:a, :b) AND granted"
                    ),
                    {"a": first.pid, "b": second.pid},
                )
            ).all()
        restore_pid = first.pid if restore_first else second.pid
        assert any(
            r.pid == restore_pid and r.objsubid == 2 and (r.classid, r.objid) == (NS, RES)
            for r in rows
        )
        if existing == "packed_bigint":
            other_pid = second.pid if restore_first else first.pid
            assert any(r.pid == other_pid and r.objsubid == 1 for r in rows)


async def test_restore_lock_modes_conflict_only_as_intended(pg_race):
    params = {"namespace": NS, "resource": RES}
    async with pg_race.participant("a") as a, pg_race.participant("b") as b:
        assert await a.session.scalar(text(restore._SHARED_SQL.text), params)
        assert await b.session.scalar(text(restore._SHARED_SQL.text), params)  # shared + shared
        assert not await b.session.scalar(text(TRY_EXCLUSIVE), params)
    async with pg_race.participant("c") as c, pg_race.participant("d") as d:
        assert await c.session.scalar(text(TRY_EXCLUSIVE), params)
        assert not await d.session.scalar(text(restore._SHARED_SQL.text), params)
        assert not await d.session.scalar(text(TRY_EXCLUSIVE), params)


async def _control_pid(lease) -> int:
    return await lease.control.scalar(text("SELECT pg_backend_pid()"))


async def test_two_restore_coordinators_serialize(pg_race, guarded):
    """The exclusive coordinator lock: a second coordinator is refused (local slot and a
    separate connection's try-lock); a blocking witness waits on the real control PID."""
    entered, release = asyncio.Event(), asyncio.Event()
    holder: dict[str, int] = {}

    async def coordinator():
        async with recovery_scope() as lease:
            holder["pid"] = await _control_pid(lease)
            entered.set()
            await release.wait()

    owner = asyncio.create_task(coordinator())
    try:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            await entered.wait()

        async def second():
            async with recovery_scope():
                pass

        with pytest.raises(RestoreGateBusyError):
            await asyncio.create_task(second())  # Local one-slot admission.
        async with pg_race.participant("independent") as other:
            # An independent process's coordinator: the real exclusive try-lock refuses.
            assert not await other.session.scalar(
                text(TRY_EXCLUSIVE), {"namespace": NS, "resource": RES}
            )
        async with pg_race.participant("waiter") as waiter:

            async def blocked():
                await waiter.session.execute(
                    text(_RESTORE_SQL["exclusive"]), {"namespace": NS, "resource": RES}
                )

            task = asyncio.create_task(blocked())
            await pg_race.assert_blocked(waiter.pid, holder["pid"])
            release.set()
            async with asyncio.timeout(pg_race.watchdog_seconds):
                await owner
                await task
    finally:
        release.set()
        await asyncio.gather(owner, return_exceptions=True)
    assert restore._active_lease is None


@pytest.mark.parametrize("serving_first", [True, False])
async def test_restore_excludes_serving_operation(pg_race, guarded, serving_first):
    """Serving-first: the REAL coordinator waits (blocked on the serving PID) while a NEW
    ordinary transaction is refused busy (PostgreSQL queues it behind the exclusive waiter),
    then recovery acquires once the serving transaction commits. Recovery-first refuses the
    new ordinary transaction (busy); a pending marker then yields the replay refusal."""
    factory, created = guarded
    params = {"namespace": NS, "resource": RES}
    if serving_first:
        acquired = asyncio.Event()
        release = asyncio.Event()
        control: dict[str, int] = {}

        async def coordinator():
            async with recovery_scope() as lease:
                control["pid"] = await _control_pid(lease)
                acquired.set()
                await release.wait()

        async with factory() as serving:
            await serving.execute(text("SELECT 1"))  # after_begin took the shared lock.
            serving_pid = await serving.scalar(text("SELECT pg_backend_pid()"))
            owner = asyncio.create_task(coordinator())
            try:
                async with pg_race.observer() as observer:
                    async with asyncio.timeout(pg_race.watchdog_seconds):
                        while True:  # The coordinator's control connection is waiting.
                            waiting = await observer.scalar(
                                text(
                                    "SELECT pid FROM pg_locks WHERE locktype = 'advisory' "
                                    "AND NOT granted AND classid = :ns AND objid = :res"
                                ),
                                {"ns": NS, "res": RES},
                            )
                            if waiting is not None:
                                break
                            await observer.rollback()
                            await asyncio.sleep(0)
                await pg_race.assert_blocked(waiting, serving_pid)
                # Liveness: a NEW ordinary transaction does not jump the queued exclusive.
                with pytest.raises(RestoreGateBusyError):
                    async with factory() as newcomer:
                        await newcomer.execute(text("SELECT 1"))
                assert not acquired.is_set()
                await serving.commit()  # The serving operation completes on the old database.
                async with asyncio.timeout(pg_race.watchdog_seconds):
                    await acquired.wait()
                assert control["pid"] == waiting
            finally:
                release.set()
                await asyncio.gather(owner, return_exceptions=True)
    else:
        entered, release = asyncio.Event(), asyncio.Event()
        holder: dict[str, int] = {}

        async def coordinator():
            async with recovery_scope() as lease:
                holder["pid"] = await _control_pid(lease)
                entered.set()
                await release.wait()

        owner = asyncio.create_task(coordinator())
        try:
            async with asyncio.timeout(pg_race.watchdog_seconds):
                await entered.wait()
            with pytest.raises(RestoreGateBusyError):
                async with factory() as serving:
                    await serving.execute(text("SELECT 1"))
            async with pg_race.participant("waiter") as waiter:
                task = asyncio.create_task(
                    waiter.session.execute(text(_RESTORE_SQL["shared"]), params)
                )
                await pg_race.assert_blocked(waiter.pid, holder["pid"])
                release.set()
                async with asyncio.timeout(pg_race.watchdog_seconds):
                    await owner
                    await task
        finally:
            release.set()
            await asyncio.gather(owner, return_exceptions=True)
    # The production decision once a restore committed but replay has not run.
    await _pending_marker(pg_race, created)
    with pytest.raises(RestoreReplayPendingError):
        async with factory() as session:
            await session.execute(text("SELECT 1"))


async def test_commit_reacquires_shared_gate_and_rechecks(pg_race, guarded):
    """A check before commit cannot authorize the next transaction: after the commit, a
    recovery that committed a pending marker and released wins the next statement."""
    factory, created = guarded
    async with factory() as session:
        await session.execute(text("SELECT 1"))
        await session.commit()
        await _pending_marker(pg_race, created)
        with pytest.raises(RestoreReplayPendingError):
            await session.execute(text("SELECT 1"))
        await session.rollback()


async def test_exclusive_wait_is_bounded_and_retried(pg_race, guarded, monkeypatch):
    """An exclusive holder that never lets go: every bounded wait times out (55P03), the
    coordinator retries RESTORE_EXCLUSIVE_ATTEMPTS times, then answers busy and disposes."""
    monkeypatch.setattr(restore, "RESTORE_EXCLUSIVE_WAIT_MS", 200)
    monkeypatch.setattr(restore, "RESTORE_EXCLUSIVE_ATTEMPTS", 2)
    async with pg_race.participant("holder") as holder:
        await holder.session.execute(
            text(_RESTORE_SQL["exclusive"]), {"namespace": NS, "resource": RES}
        )
        async with asyncio.timeout(pg_race.watchdog_seconds):
            with pytest.raises(RestoreGateBusyError):
                async with recovery_scope():
                    pass
    assert restore._active_lease is None
    async with recovery_scope() as lease:  # Once released, the wait succeeds at once.
        assert lease.control is not None


async def test_exclusive_control_slot_is_one_and_released_on_refusal(pg_race, guarded, monkeypatch):
    engines = []
    original = restore._control_engine

    def recording(bind):
        engine = original(bind)
        engines.append(engine)
        return engine

    monkeypatch.setattr(restore, "_control_engine", recording)
    monkeypatch.setattr(restore, "RESTORE_EXCLUSIVE_WAIT_MS", 200)
    monkeypatch.setattr(restore, "RESTORE_EXCLUSIVE_ATTEMPTS", 1)
    params = {"namespace": NS, "resource": RES}
    async with pg_race.participant("independent") as other:
        assert await other.session.scalar(text(TRY_EXCLUSIVE), params)
        with pytest.raises(RestoreGateBusyError):
            async with recovery_scope():
                pass
    assert len(engines) == 1
    assert engines[0].pool.size() == 1
    assert engines[0].pool.checkedout() == 0  # Disposed on refusal; no retained control.
    assert restore._active_lease is None
    async with recovery_scope() as lease:  # A later recovery succeeds.
        assert lease.control is not None


async def test_working_pool_exhaustion_returns_typed_busy_and_releases_control(
    pg_race, guarded, monkeypatch
):
    """Hold the only working connection, then run real recovery: the control slot is taken,
    the first working stage cannot check out within the FENCE's own one-second bound (the pool
    keeps the production 30 s timeout), and control is released."""
    import time

    from sqlalchemy.ext.asyncio import create_async_engine

    working = create_async_engine(
        pg_race.engine.url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=get_settings().db_pool_timeout,  # production 30 s: not the bound under test
    )
    factory = async_sessionmaker(
        working, expire_on_commit=False, sync_session_class=app_db.RestoreGuardedSession
    )
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    _, created = guarded
    await _pending_marker(pg_race, created)
    try:
        async with working.connect() as hog:
            await hog.execute(text("SELECT 1"))
            started = time.monotonic()
            with pytest.raises(RestoreGateBusyError):
                async with asyncio.timeout(pg_race.watchdog_seconds):
                    await resume_restore_replays()
            assert time.monotonic() - started < 5.0
        assert restore._active_lease is None
        async with pg_race.observer() as session:
            marker = await session.scalar(
                select(RestoreReplay).where(RestoreReplay.target_family_id == created[-1])
            )
            assert marker.state == "pending" and marker.completed_at is None
    finally:
        await working.dispose()


# ── Needs PostgreSQL ────────────────────────────────────────────────────


async def _seed_family(pg_client, email):
    """A registered family with one person and one record, through the real HTTP API."""
    from tests.erasure_helpers import _add_member, _add_record, _auth, _register

    reg = await _register(pg_client, email)
    token = reg["access_token"]
    me = (await pg_client.get("/me", headers=_auth(token))).json()
    unit = me["units"][0]["id"]
    person = await _add_member(pg_client, token, unit, "Alice")
    record = await _add_record(pg_client, token, unit, person["id"], "Survives the restore")
    return {
        "token": token,
        "phrase": reg["recovery_code"],
        "user_id": uuid.UUID(me["id"]),
        "family_id": uuid.UUID(unit),
        "record_id": record["id"],
    }


async def _backup_and_sweep(case, backup_format) -> bytes:
    import json

    from app.backup.archive import create_backup, create_backup_archive
    from app.security.principal import Principal
    from app.services.erasure.sweep import sweep_family

    async with app_db.SessionLocal() as session:
        if backup_format == "v1":
            data = json.dumps(
                await create_backup(session, case["family_id"], Principal.worker("proof"))
            ).encode()
        else:
            spool, _ = await create_backup_archive(
                session, case["family_id"], Principal.worker("proof")
            )
            data = spool.read()
            spool.close()
        await session.commit()
    async with app_db.SessionLocal() as session:
        await sweep_family(session, case["family_id"])  # No fabricated erasure record.
        await session.commit()
    return data


@pytest.mark.parametrize("backup_format", ["v1", "v2"])
async def test_sigkill_after_restore_commit_cannot_serve_before_replay(
    pg_race, pg_client, guarded, tmp_path, backup_format
):
    """B: the restore process commits rows + pending marker and is SIGKILLed before replay.
    The API and a worker transaction refuse; a NEW recovery process resumes the generation;
    then the permitted record is served. Process start has a 60 s deadline; no DSN, phrase
    or PHI in argv/stdout."""
    import json
    import os
    import subprocess
    import sys

    from app.models.family import Membership, Role
    from tests.erasure_helpers import _auth

    factory, created = guarded
    case = await _seed_family(pg_client, f"sigkill-{backup_format}@example.com")
    created.append(case["family_id"])
    data = await _backup_and_sweep(case, backup_format)
    backup = tmp_path / "backup.bin"
    backup.write_bytes(data)
    phrase = tmp_path / "phrase.txt"
    phrase.write_text(case["phrase"])
    phrase.chmod(0o600)
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "backup_path": str(backup),
                "phrase_path": str(phrase),
                "format": backup_format,
                "ledger_dir": str(get_settings().erasure_ledger_dir),
                "spool_dir": str(tmp_path / "spool"),
            }
        )
    )
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": root}

    child = subprocess.Popen(  # noqa: S603 - fixed interpreter and module, no secrets in argv
        [sys.executable, "-m", "tests.restore_replay_process", "restore", str(config)],
        cwd=root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        line = await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), timeout=60)
        assert line.strip() == "rows_committed"
        async with pg_race.observer() as observer:
            marker = await observer.get(RestoreReplay, case["family_id"])
            assert (marker.state, marker.checkpoint) == ("pending", "restored")
        child.kill()  # SIGKILL: no Python exception, no cleanup, no replay.
        await asyncio.to_thread(child.wait, 10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(10)
    # The killed backend's exclusive lock goes away only when PostgreSQL notices the dead
    # client: wait (under the watchdog) until no granted (7400, 2) lock remains, so the
    # refusals below are the replay fence, not a busy answer.
    async with pg_race.observer() as observer:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            while await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                    "AND granted AND classid = :ns AND objid = :res AND objsubid = 2)"
                ),
                {"ns": NS, "res": RES},
            ):
                await observer.rollback()
                await asyncio.sleep(0.05)

    # The API refuses (JSON 503, never a sign-out), and so does a worker transaction.
    me = await pg_client.get("/me", headers=_auth(case["token"]))
    assert me.status_code == 503 and me.json()["detail"]["code"] == "restore_replay_pending"
    with pytest.raises(RestoreReplayPendingError):
        async with factory() as worker_session:
            await worker_session.execute(text("SELECT 1"))

    # Restart: a NEW process runs the real coordinator (the worker-startup path).
    resumed = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "tests.restore_replay_process", "resume", str(config)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert resumed.returncode == 0, resumed.stderr[-500:]
    assert resumed.stdout.strip() == "completed 1"
    assert case["phrase"] not in resumed.stdout + resumed.stderr
    async with pg_race.observer() as observer:
        marker = await observer.get(RestoreReplay, case["family_id"], populate_existing=True)
        assert (marker.state, marker.checkpoint) == ("complete", "verified")
        observer.add(
            Membership(user_id=case["user_id"], family_id=case["family_id"], role=Role.owner)
        )
        await observer.commit()
    read = await pg_client.get(
        f"/families/{case['family_id']}/records/{case['record_id']}",
        headers=_auth(case["token"]),
    )
    assert read.status_code == 200 and read.json()["title"] == "Survives the restore"


@pytest.mark.parametrize("seam", ["http", "worker"])
async def test_commit_gap_restore_is_refused_at_the_next_dispatch(
    pg_race, pg_client, guarded, seam
):
    """C: an operation committed its first stage; a REAL recovery then committed a pending
    generation and released. The next stage (HTTP request / worker transaction) re-takes the
    shared lock and reads current state: refused, with no data."""
    from tests.erasure_helpers import _auth

    factory, created = guarded
    case = await _seed_family(pg_client, f"gap-{seam}@example.com")
    family_id = uuid.uuid4()
    created.append(family_id)

    async def recovery_commits_marker():
        async with recovery_scope():
            async with factory() as session:
                await restore.mark_restore_pending(session, family_id=family_id)
                await session.commit()

    if seam == "http":
        first = await pg_client.get("/me", headers=_auth(case["token"]))
        assert first.status_code == 200
        await recovery_commits_marker()
        second = await pg_client.get("/me", headers=_auth(case["token"]))
        assert second.status_code == 503
        assert second.json()["detail"]["code"] == "restore_replay_pending"
    else:
        async with factory() as session:
            await session.execute(text("SELECT 1"))
            await session.commit()  # Stage one is done; its shared lock is gone.
            await recovery_commits_marker()
            with pytest.raises(RestoreReplayPendingError):
                await session.execute(text("SELECT 1"))
            await session.rollback()
            with pytest.raises(RestoreReplayPendingError):
                await restore.assert_restore_ready(session)


async def test_portable_side_session_is_fenced_after_the_outer_commit(pg_race, pg_client, guarded):
    """Item 1: build_portable_archive commits its outer session and reads through a side
    session. With an unfinished generation, that side session refuses (no archive)."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.export.portable import build_portable_archive
    from app.security.principal import Principal
    from app.services.feature_flags import PolicyActor

    _, created = guarded
    case = await _seed_family(pg_client, "side-pg@example.com")
    marker_family = uuid.uuid4()
    created.append(marker_family)
    async with pg_race.observer() as observer:
        observer.add(
            RestoreReplay(
                target_family_id=marker_family,
                generation=uuid.uuid4(),
                state="pending",
                checkpoint="restored",
            )
        )
        await observer.commit()
    # A plain outer session isolates the proof to the side session's own fence.
    async with AsyncSession(bind=pg_race.engine, expire_on_commit=False) as outer:
        with pytest.raises(RestoreReplayPendingError):
            await build_portable_archive(
                outer,
                case["family_id"],
                Principal.worker("side-session-proof"),
                export_actor=PolicyActor(None, export_mode="operator"),
            )


@pytest.mark.parametrize("condition", ["ready", "exclusive_held", "pending"])
async def test_readyz_postgres_branch(pg_race, guarded, monkeypatch, condition):
    """The readiness probe's PostgreSQL branch: the shared try-lock, then the marker read,
    both before any KMS question (test_kms_service_mode's fake engine is SQLite-only)."""
    from fastapi import HTTPException

    from app.api import health

    _, created = guarded
    monkeypatch.setattr(health, "engine", pg_race.engine)
    calls = {"kms": 0}

    async def kms_ready():
        calls["kms"] += 1
        return True

    monkeypatch.setattr(health, "kms_ready", kms_ready)
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    if condition == "ready":
        assert (await health.readyz(redis=None))["status"] == "ready"
        assert calls["kms"] == 1
        return
    if condition == "pending":
        await _pending_marker(pg_race, created)
        with pytest.raises(HTTPException) as refused:
            await health.readyz(redis=None)
    else:
        async with pg_race.participant("holder") as holder:
            await holder.session.execute(
                text(_RESTORE_SQL["exclusive"]), {"namespace": NS, "resource": RES}
            )
            with pytest.raises(HTTPException) as refused:
                await health.readyz(redis=None)
    assert (refused.value.status_code, refused.value.detail) == (503, "restore replay incomplete")
    assert calls["kms"] == 0
