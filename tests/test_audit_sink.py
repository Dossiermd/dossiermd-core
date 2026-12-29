"""The off-database audit copy and what retention must leave for it."""

from __future__ import annotations

import datetime
import functools
import hashlib
import json
import re
import threading

import pytest
from sqlalchemy import func, select

from app import db
from app.audit.log import activate_key_unwrap_aggregation, record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.instance_setting import InstanceSetting
from app.observability.metrics import METRICS
from app.services import audit_sink
from app.services.audit_retention import SINK_PENDING_GRACE_DAYS, prune_audit_log
from app.worker.main import WorkerSettings

NOW = datetime.datetime(2026, 11, 7, 12, 0, tzinfo=datetime.UTC)
SAFE_FIELDS = {
    "id",
    "created_at",
    "actor_type",
    "actor_id",
    "action",
    "family_id",
    "actor_family_id",
    "resource",
    "reason",
    "ip",
    "client",
    "retention_class",
}


class FakeS3:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.objects: list[dict] = []

    def put_object(self, **kwargs) -> None:
        if self.fail:
            raise ConnectionError("sink down")
        self.objects.append(kwargs)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_sink_s3_bucket", "audit-bucket")
    monkeypatch.setattr(get_settings(), "audit_sink_object_lock_days", 400)


async def _write(count: int = 1, *, action=AuditAction.login, offset_minutes: int = 0) -> None:
    async with db.SessionLocal() as session:
        for index in range(count):
            row = await record_audit(
                session,
                actor_type=ActorType.system,
                actor_id="anonymous",
                action=action,
                subject_key="a" * 32,
            )
            row.created_at = NOW - datetime.timedelta(minutes=offset_minutes, seconds=index)
            row.updated_at = row.created_at
        await session.commit()


async def _pending() -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.sink_pending)
        )


async def _chain() -> dict | None:
    async with db.SessionLocal() as session:
        row = await session.get(InstanceSetting, audit_sink.CHAIN_KEY)
        return row.value if row is not None else None


def _lines(stored: dict) -> list[dict]:
    return [json.loads(line) for line in stored["Body"].decode().splitlines()]


async def _flush(s3, redis=None) -> int:
    return await audit_sink.flush_audit_sink(db.SessionLocal, redis, client=s3, now=NOW)


async def test_rows_are_marked_only_while_the_sink_is_on(client, monkeypatch):
    await _write()
    assert await _pending() == 0
    monkeypatch.setattr(get_settings(), "audit_sink_s3_bucket", "audit-bucket")
    await _write()
    assert await _pending() == 1


def test_the_sink_is_optional_and_switched_by_its_bucket(monkeypatch):
    settings = get_settings()
    assert settings.audit_sink_s3_bucket is None and not settings.audit_sink_enabled
    assert settings.audit_sink_object_lock_days == 400
    monkeypatch.setattr(settings, "audit_sink_s3_bucket", "b")
    assert settings.audit_sink_enabled


async def test_nothing_happens_when_the_sink_is_off(client):
    s3 = FakeS3()
    assert await _flush(s3) == 0
    assert s3.objects == []


async def test_a_flush_writes_one_chained_locked_object(client, enabled):
    await _write(3)
    s3 = FakeS3()
    assert await _flush(s3) == 3

    assert len(s3.objects) == 1
    stored = s3.objects[0]
    digest = hashlib.sha256(stored["Body"]).hexdigest()
    assert stored["Bucket"] == "audit-bucket"
    assert stored["Key"] == f"audit/2026/11/07/1-{digest}.ndjson"
    assert re.fullmatch(r"audit/\d{4}/\d{2}/\d{2}/\d+-[0-9a-f]{64}\.ndjson", stored["Key"])
    assert stored["ObjectLockMode"] == "COMPLIANCE"
    assert stored["ObjectLockRetainUntilDate"] == NOW + datetime.timedelta(days=400)
    assert stored["ContentMD5"]

    header, *rows = _lines(stored)
    assert header == {"seq": 1, "prev": "", "count": 3}
    assert len(rows) == 3
    assert all(row.keys() == SAFE_FIELDS for row in rows)
    assert await _pending() == 0
    assert await _chain() == {"seq": 1, "sha256": digest}


async def test_the_copy_counts_key_uses_after_a_commit_too(client, enabled):
    """The copy may run between two commits of one request; its rows must add up to the
    database's."""
    s3 = FakeS3()

    async def unwrap(session):
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id="someone",
            action=AuditAction.key_unwrap,
        )

    async with db.SessionLocal() as session:
        activate_key_unwrap_aggregation(session)
        await unwrap(session)
        await session.commit()
        assert await _flush(s3) == 1
        await unwrap(session)
        await unwrap(session)
        await session.commit()
    assert await _flush(s3) == 1
    copied = {row["id"]: row["reason"] for stored in s3.objects for row in _lines(stored)[1:]}
    async with db.SessionLocal() as session:
        kept = {str(row.id): row.reason for row in await session.scalars(select(AuditLog))}
    assert copied == kept
    assert sorted(copied.values()) == ["1 key unwrap", "2 key unwraps"]


async def test_the_next_object_links_to_the_last(client, enabled):
    s3 = FakeS3()
    await _write()
    await _flush(s3)
    await _write()
    await _flush(s3)
    first, second = s3.objects
    assert _lines(second)[0] == {
        "seq": 2,
        "prev": hashlib.sha256(first["Body"]).hexdigest(),
        "count": 1,
    }
    assert (await _chain())["seq"] == 2


async def test_no_object_is_written_for_an_empty_queue(client, enabled):
    s3 = FakeS3()
    assert await _flush(s3) == 0
    assert s3.objects == []
    assert await _chain() is None


async def test_a_put_failure_leaves_rows_and_chain_and_the_next_run_continues(client, enabled):
    await _write(2)
    before = METRICS.counters.get("audit_sink_failed", 0)

    assert await _flush(FakeS3(fail=True)) == 0
    assert await _pending() == 2
    assert await _chain() is None
    assert METRICS.counters.get("audit_sink_failed", 0) == before + 1

    s3 = FakeS3()
    assert await _flush(s3) == 2
    assert _lines(s3.objects[0])[0]["seq"] == 1
    assert await _pending() == 0


async def test_a_missing_boto3_is_a_counted_failure_not_a_crash(client, enabled, monkeypatch):
    @functools.cache
    def unavailable():
        raise RuntimeError("needs boto3")

    monkeypatch.setattr(audit_sink, "_s3_client", unavailable)
    await _write()
    before = METRICS.counters.get("audit_sink_failed", 0)
    assert await audit_sink.flush_audit_sink(db.SessionLocal, None, now=NOW) == 0
    assert METRICS.counters.get("audit_sink_failed", 0) == before + 1
    assert await _pending() == 1


async def test_a_batch_takes_the_oldest_five_hundred(client, enabled):
    await _write(2, offset_minutes=90)  # the oldest
    await _write(audit_sink.BATCH_SIZE - 1)
    s3 = FakeS3()
    assert await _flush(s3) == audit_sink.BATCH_SIZE + 1
    header, *rows = _lines(s3.objects[0])
    assert header["count"] == audit_sink.BATCH_SIZE
    assert await _pending() == 0
    stamps = [row["created_at"] for row in rows]
    assert stamps == sorted(stamps)


async def test_a_run_drains_a_backlog_up_to_its_bound(client, enabled, monkeypatch):
    monkeypatch.setattr(audit_sink, "BATCH_SIZE", 2)
    monkeypatch.setattr(audit_sink, "MAX_BATCHES_PER_RUN", 3)
    await _write(7)
    s3 = FakeS3()
    assert await _flush(s3) == 6
    assert len(s3.objects) == 3
    assert await _pending() == 1


async def test_a_failed_put_ends_the_run(client, enabled, monkeypatch):
    monkeypatch.setattr(audit_sink, "BATCH_SIZE", 2)
    await _write(6)
    s3 = FakeS3(fail=True)
    assert await _flush(s3) == 0
    assert await _pending() == 6


async def test_no_transaction_is_open_during_the_put(client, enabled):
    await _write()
    open_sessions = 0

    class Tracked:
        def __call__(self):
            factory_session = db.SessionLocal()

            class Scope:
                async def __aenter__(self):
                    nonlocal open_sessions
                    open_sessions += 1
                    return await factory_session.__aenter__()

                async def __aexit__(self, *exc):
                    nonlocal open_sessions
                    open_sessions -= 1
                    return await factory_session.__aexit__(*exc)

            return Scope()

    seen = []

    class Watching(FakeS3):
        def put_object(self, **kwargs):
            seen.append(open_sessions)
            super().put_object(**kwargs)

    assert await audit_sink.flush_audit_sink(Tracked(), None, client=Watching(), now=NOW) == 1
    assert seen == [0]


async def test_a_lost_commit_sends_the_same_rows_again(client, enabled, monkeypatch):
    """Delivery is at-least-once: the crash window between PUT and commit repeats an object."""
    await _write(2)
    s3 = FakeS3()
    real = audit_sink._advance

    async def crash(*_, **__):
        raise RuntimeError("worker died")

    monkeypatch.setattr(audit_sink, "_advance", crash)
    with pytest.raises(RuntimeError):
        await _flush(s3)
    assert await _pending() == 2
    assert await _chain() is None

    monkeypatch.setattr(audit_sink, "_advance", real)
    assert await _flush(s3) == 2
    first, second = (_lines(item)[1:] for item in s3.objects)
    assert {row["id"] for row in first} == {row["id"] for row in second}


async def test_a_run_that_lost_the_chain_changes_nothing(client, enabled, monkeypatch):
    await _write()

    async def another_run_won(*_):
        async with db.SessionLocal() as session:
            session.add(
                InstanceSetting(key=audit_sink.CHAIN_KEY, value={"seq": 9, "sha256": "f" * 64})
            )
            await session.commit()

    monkeypatch.setattr(audit_sink, "_put", another_run_won)
    assert await _flush(FakeS3()) == 0
    assert await _pending() == 1
    assert (await _chain())["seq"] == 9


async def test_a_held_lock_skips_the_run(client, enabled):
    from tests.test_auth_step_up import MemoryRedis

    redis = MemoryRedis()
    await redis.set(audit_sink.LOCK_KEY, "1")
    await _write()
    s3 = FakeS3()
    assert await _flush(s3, redis) == 0
    assert s3.objects == []


async def test_the_lock_is_released_after_a_run(client, enabled):
    from tests.test_auth_step_up import MemoryRedis

    redis = MemoryRedis()
    await _write()
    assert await _flush(FakeS3(), redis) == 1
    assert await redis.get(audit_sink.LOCK_KEY) is None


async def test_a_run_that_outlived_its_lock_leaves_the_next_runs_lock(client, enabled, monkeypatch):
    # Run A's lock expired during a slow PUT and run B took it. If A's release deleted B's lock,
    # a run C could start beside B and write duplicate locked objects.
    from tests.test_auth_step_up import MemoryRedis

    redis = MemoryRedis()
    real_put = audit_sink._put

    async def slow_put(target, stored, settings, now):
        await real_put(target, stored, settings, now)
        redis.values[audit_sink.LOCK_KEY] = "run-b"

    monkeypatch.setattr(audit_sink, "_put", slow_put)
    await _write()
    assert await _flush(FakeS3(), redis) == 1
    assert await redis.get(audit_sink.LOCK_KEY) == "run-b"


async def test_a_run_starts_no_batch_its_lock_cannot_cover(client, enabled, monkeypatch):
    clock = [0.0]

    class SlowS3(FakeS3):
        def put_object(self, **kwargs) -> None:
            clock[0] += 70  # both attempts at the client's timeouts
            super().put_object(**kwargs)

    monkeypatch.setattr(audit_sink, "BATCH_SIZE", 1)
    monkeypatch.setattr(audit_sink, "_clock", lambda: clock[0], raising=False)
    await _write(5)
    s3 = SlowS3()
    assert await _flush(s3) == 1
    assert len(s3.objects) == 1
    assert await _pending() == 4


async def test_a_redis_outage_does_not_stop_the_copy(client, enabled):
    class Down:
        async def set(self, *_, **__):
            raise ConnectionError("redis down")

        async def delete(self, *_):
            raise ConnectionError("redis down")

    await _write()
    assert await _flush(FakeS3(), Down()) == 1


def test_both_minute_crons_are_registered():
    names = {job.coroutine.__name__: job for job in WorkerSettings.cron_jobs}
    for name in ("audit_sink_flush", "secops_audit_rules"):
        assert names[name].minute == set(range(60))


async def _aged(session, action: AuditAction, *, age_days: int, pending: bool) -> None:
    row = await record_audit(
        session, actor_type=ActorType.system, actor_id="anonymous", action=action
    )
    row.created_at = NOW - datetime.timedelta(days=age_days)
    row.updated_at = row.created_at
    row.sink_pending = pending


async def _survivors(session) -> set[tuple[int, bool]]:
    rows = await session.execute(
        select(AuditLog.created_at, AuditLog.sink_pending).where(
            AuditLog.action == AuditAction.record_read
        )
    )
    return {
        ((NOW.replace(tzinfo=None) - stamp.replace(tzinfo=None)).days, pending)
        for stamp, pending in rows
    }


async def test_prune_keeps_a_pending_row_until_its_bound(db_session):
    await _aged(db_session, AuditAction.record_read, age_days=100, pending=False)
    await _aged(db_session, AuditAction.record_read, age_days=100, pending=True)
    await _aged(
        db_session, AuditAction.record_read, age_days=90 + SINK_PENDING_GRACE_DAYS - 1, pending=True
    )
    await _aged(
        db_session, AuditAction.record_read, age_days=90 + SINK_PENDING_GRACE_DAYS + 1, pending=True
    )
    await db_session.commit()

    assert await prune_audit_log(db_session, now=NOW) == 2
    assert await _survivors(db_session) == {
        (100, True),
        (90 + SINK_PENDING_GRACE_DAYS - 1, True),
    }


async def test_a_copied_row_prunes_on_its_normal_window(client, enabled):
    async with db.SessionLocal() as session:
        await _aged(session, AuditAction.record_read, age_days=100, pending=True)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await prune_audit_log(session, now=NOW) == 0
    await audit_sink.flush_audit_sink(db.SessionLocal, None, client=FakeS3(), now=NOW)
    async with db.SessionLocal() as session:
        assert await prune_audit_log(session, now=NOW) == 1


@pytest.mark.pg
async def test_two_runs_cannot_both_advance_the_chain(pg_client, enabled):
    """Each commits its own object; the row lock on the chain lets exactly one of them count."""
    import asyncio

    from sqlalchemy import delete

    async with db.SessionLocal() as session:
        await session.execute(
            delete(InstanceSetting).where(InstanceSetting.key == audit_sink.CHAIN_KEY)
        )
        await session.commit()
    stored = [
        audit_sink._Object(key=f"k{n}", body=b"", sha256=str(n) * 64, seq=1, ids=()) for n in (1, 2)
    ]

    async def advance(item) -> bool:
        async with db.SessionLocal() as session:
            return await audit_sink._advance(session, item)

    outcomes = await asyncio.gather(*(advance(item) for item in stored))
    assert sorted(outcomes) == [False, True]
    assert (await _chain())["seq"] == 1


@pytest.mark.pg
async def test_the_pending_scan_uses_its_partial_index(pg_client, enabled):
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql

    statement = audit_sink.pending_rows_statement().compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )
    async with db.SessionLocal() as session:
        # An almost empty table costs every index alike. Rolled back with the transaction.
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_created_at"))
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_action"))
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await session.scalars(text(f"EXPLAIN {statement}"))
        assert "ix_audit_logs_sink_pending" in "\n".join(plan)
        await session.rollback()


async def test_the_sink_client_is_built_once_and_off_the_event_loop(client, enabled, monkeypatch):
    built_on: list[int] = []
    s3 = FakeS3()

    def build(*_args, **_kwargs):
        built_on.append(threading.get_ident())
        return s3

    monkeypatch.setattr("boto3.session.Session.client", build)
    audit_sink._s3_client.cache_clear()
    try:
        for expected in (1, 2):
            await _write()
            assert await audit_sink.flush_audit_sink(db.SessionLocal, None, now=NOW) == 1
            assert len(s3.objects) == expected
    finally:
        audit_sink._s3_client.cache_clear()
    assert len(built_on) == 1
    assert built_on[0] != threading.get_ident()


async def test_a_failed_put_builds_a_new_client(client, enabled, monkeypatch):
    """boto3 looks for a role's credentials once, when it builds the client."""

    class WithoutCredentials:
        def put_object(self, **_):
            raise RuntimeError("no credentials")

    s3 = FakeS3()
    clients = iter([WithoutCredentials(), s3])
    monkeypatch.setattr("boto3.session.Session.client", lambda *args, **kwargs: next(clients))
    audit_sink._s3_client.cache_clear()
    try:
        await _write()
        assert await audit_sink.flush_audit_sink(db.SessionLocal, None, now=NOW) == 0
        assert await audit_sink.flush_audit_sink(db.SessionLocal, None, now=NOW) == 1
    finally:
        audit_sink._s3_client.cache_clear()
    assert len(s3.objects) == 1
