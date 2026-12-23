"""Real PostgreSQL audit schema and bounded prune lock/transaction schedules."""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from sqlalchemy import select, text, update

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.instance_setting import InstanceSetting
from app.security.principal import Principal
from app.services.audit_retention import AUDIT_RETENTION_KEY, AuditPruneError, prune_audit_log

# These schedules use only isolated tables copied from the migrated disposable schema.
# Every service call, including its policy lock and DELETE, is the production path.
PRUNE_NOW = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)


@pytest_asyncio.fixture
async def prune_schema(pg_race, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    schema = "audit_prune_" + uuid.uuid4().hex
    async with pg_race.engine.begin() as connection:
        await connection.execute(text(f"CREATE SCHEMA {schema}"))
        for table in ("audit_logs", "instance_settings"):
            await connection.execute(
                text(f"CREATE TABLE {schema}.{table} (LIKE public.{table} INCLUDING ALL)")
            )
    try:
        yield schema
    finally:
        async with pg_race.engine.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))


@asynccontextmanager
async def _prune_participant(harness, schema, name):
    async with harness.participant(name) as participant:
        await participant.session.execute(text(f"SET search_path TO {schema}, public"))
        await participant.session.commit()
        try:
            yield participant
        finally:
            await participant.session.rollback()
            await participant.session.execute(text("SET search_path TO public"))
            await participant.session.commit()


async def _seed_prune(harness, schema, count=1, *, policy=True):
    ids = [uuid.UUID(int=i + 1) for i in range(count)]
    async with _prune_participant(harness, schema, "seed") as p:
        if policy:
            p.session.add(InstanceSetting(key=AUDIT_RETENTION_KEY, value={}))
        for row_id in ids:
            p.session.add(
                AuditLog(
                    id=row_id,
                    actor_type=ActorType.system,
                    actor_id="seed",
                    action=AuditAction.record_read,
                    created_at=PRUNE_NOW - dt.timedelta(days=91),
                    updated_at=PRUNE_NOW - dt.timedelta(days=91),
                )
            )
        await p.session.commit()
    return ids


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["policy", "candidate"])
async def test_prune_lock_timeout_retains_evidence_without_deletion_pg(
    pg_race, prune_schema, target
):
    ids = await _seed_prune(pg_race, prune_schema)
    held = pg_race.checkpoint("holder")
    held.start.set()
    started = pg_race.checkpoint("waiter")
    ended = pg_race.checkpoint("ended")
    pids = {}

    async def holder():
        async with _prune_participant(pg_race, prune_schema, "external-holder") as p:
            pids["holder"] = p.pid
            statement = (
                select(InstanceSetting).where(InstanceSetting.key == AUDIT_RETENTION_KEY)
                if target == "policy"
                else select(AuditLog).where(AuditLog.id == ids[0])
            )
            await p.session.execute(statement.with_for_update())
            await held.pause()

    async def waiter():
        await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "pruner") as p:
            pids["waiter"] = p.pid
            started.arrived.set()
            with pytest.raises(AuditPruneError, match="^audit_prune_retryable$"):
                await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)
            ended.arrived.set()

    async def observer():
        await started.arrived.wait()
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        await ended.arrived.wait()
        held.release.set()

    await pg_race.run(holder, waiter, observer)
    async with _prune_participant(pg_race, prune_schema, "result") as p:
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        assert ids[0] in {row.id for row in rows}
        assert not any((row.reason or "").startswith("Prune batch completed.") for row in rows)
        assert sum(row.action == AuditAction.audit_prune_request for row in rows) == (
            target == "candidate"
        )
        if target == "candidate":
            assert any((row.reason or "").startswith("Prune stopped. deleted=0") for row in rows)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["policy", "candidate"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_pruner_locks_first_and_writer_waits_for_batch_outcome_pg(
    pg_race, prune_schema, monkeypatch, target, outcome
):
    ids = await _seed_prune(pg_race, prune_schema)
    held = pg_race.checkpoint("prune-batch-held")
    held.start.set()
    started = pg_race.checkpoint("writer-started")
    written = pg_race.checkpoint("writer-committed")
    pids = {}

    async def pruner():
        async with _prune_participant(pg_race, prune_schema, "pruner") as p:
            pids["pruner"] = p.pid
            original_commit = p.session.commit
            commits = 0

            async def commit():
                nonlocal commits
                commits += 1
                if commits == 2:
                    # The real service has locked policy/candidate and issued DELETE.
                    await held.pause()
                    if outcome == "rollback":
                        raise RuntimeError("injected_batch_failure")
                    await original_commit()
                    await written.arrived.wait()
                else:
                    await original_commit()

            monkeypatch.setattr(p.session, "commit", commit)
            if outcome == "rollback":
                with pytest.raises(AuditPruneError, match="^audit_prune_retryable$"):
                    await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)
                return 0
            return await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)

    async def writer():
        await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "writer") as p:
            pids["writer"] = p.pid
            statement = (
                update(InstanceSetting)
                .where(InstanceSetting.key == AUDIT_RETENTION_KEY)
                .values(value={"routine_days": 0, "days": 0, "security_days": 0})
                if target == "policy"
                else update(AuditLog)
                .where(AuditLog.id == ids[0])
                .values(actor_id="candidate-writer")
            )
            started.arrived.set()
            result = await p.session.execute(statement)
            await p.session.commit()
            written.arrived.set()
            return result.rowcount

    async def observer():
        await started.arrived.wait()
        await pg_race.assert_blocked(pids["writer"], pids["pruner"])
        assert not written.arrived.is_set()
        async with _prune_participant(pg_race, prune_schema, "uncommitted-observer") as p:
            rows = list((await p.session.execute(select(AuditLog))).scalars())
            assert ids[0] in {row.id for row in rows}
            assert sum(row.action == AuditAction.audit_prune_request for row in rows) == 1
            assert not any(row.action == AuditAction.audit_prune_result for row in rows)
        held.release.set()

    deleted, updated, _ = await pg_race.run(pruner, writer, observer)
    assert deleted == (outcome == "commit")
    assert updated == (target == "policy" or outcome == "rollback")
    async with _prune_participant(pg_race, prune_schema, "result") as p:
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        candidate = next((row for row in rows if row.id == ids[0]), None)
        assert (candidate is None) == (outcome == "commit")
        if candidate is not None and target == "candidate":
            assert candidate.actor_id == "candidate-writer"
        assert sum(row.action == AuditAction.audit_prune_request for row in rows) == 1
        batch_results = [
            row
            for row in rows
            if (row.reason or "").startswith("Prune batch completed. deleted=1 ")
        ]
        assert len(batch_results) == (outcome == "commit")
        terminal = (
            "Prune completed. deleted=1 " if outcome == "commit" else "Prune stopped. deleted=0 "
        )
        assert sum((row.reason or "").startswith(terminal) for row in rows) == 1
        if target == "policy":
            assert (await p.session.get(InstanceSetting, AUDIT_RETENTION_KEY)).value == {
                "routine_days": 0,
                "days": 0,
                "security_days": 0,
            }


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_prune_reloads_changed_policy_between_batches_pg(pg_race, prune_schema, monkeypatch):
    ids = await _seed_prune(pg_race, prune_schema, count=2)
    committed = pg_race.checkpoint("first-batch-committed")
    committed.start.set()
    inspected = pg_race.checkpoint("inspected")

    async def pruner():
        async with _prune_participant(pg_race, prune_schema, "pruner") as p:
            original_commit = p.session.commit
            commits = 0

            async def commit():
                nonlocal commits
                await original_commit()
                commits += 1
                if commits == 2:
                    await committed.pause()

            monkeypatch.setattr(p.session, "commit", commit)
            return await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)

    async def observer():
        await committed.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "observer") as p:
            rows = list((await p.session.execute(select(AuditLog))).scalars())
            assert ids[0] not in {row.id for row in rows} and ids[1] in {row.id for row in rows}
            assert any(
                (row.reason or "").startswith("Prune batch completed. deleted=1") for row in rows
            )
        inspected.arrived.set()

    async def updater():
        await inspected.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "updater") as p:
            await p.session.execute(
                update(InstanceSetting)
                .where(InstanceSetting.key == AUDIT_RETENTION_KEY)
                .values(value={"routine_days": 0, "days": 0, "security_days": 0})
            )
            await p.session.commit()
        committed.release.set()

    result, _, _ = await pg_race.run(pruner, observer, updater)
    assert result == 1
    async with _prune_participant(pg_race, prune_schema, "result") as p:
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        assert ids[1] in {row.id for row in rows}
        completion = next(row for row in rows if (row.reason or "").startswith("Prune completed."))
        assert (
            completion.reason
            == "Prune completed. deleted=1 routine_cutoff=none standard_cutoff=none security_cutoff=none"
        )


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_prune_overlapping_jobs_count_only_committed_deletes_pg(
    pg_race, prune_schema, monkeypatch
):
    ids = await _seed_prune(pg_race, prune_schema, count=3, policy=False)
    held = pg_race.checkpoint("first-delete-held")
    held.start.set()
    started = pg_race.checkpoint("second-started")
    pids = {}

    async def first():
        async with _prune_participant(pg_race, prune_schema, "first") as p:
            pids["holder"] = p.pid
            original_commit = p.session.commit
            commits = 0

            async def commit():
                nonlocal commits
                commits += 1
                if commits == 2:
                    await held.pause()
                await original_commit()

            monkeypatch.setattr(p.session, "commit", commit)
            return await prune_audit_log(
                p.session,
                now=PRUNE_NOW,
                batch_size=1,
                principal=Principal.worker("audit-retention"),
            )

    async def second():
        await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "second") as p:
            pids["waiter"] = p.pid
            started.arrived.set()
            return await prune_audit_log(
                p.session,
                now=PRUNE_NOW,
                batch_size=1,
                principal=Principal.worker("audit-retention"),
            )

    async def observer():
        await started.arrived.wait()
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        async with _prune_participant(pg_race, prune_schema, "uncommitted-observer") as p:
            rows = list((await p.session.execute(select(AuditLog))).scalars())
            assert sum(row.action == AuditAction.record_read for row in rows) == 3
            assert not any((row.reason or "").startswith("Prune batch completed.") for row in rows)
        held.release.set()

    first_count, second_count, _ = await pg_race.run(first, second, observer)
    assert first_count + second_count == len(ids)
    async with _prune_participant(pg_race, prune_schema, "result") as p:
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        assert not (set(ids) & {row.id for row in rows})
        assert len(rows) == 7  # two requests, three batch results, two completions
        operations = {row.resource for row in rows}
        assert len(operations) == 2
        for operation in operations:
            trail = [row.reason for row in rows if row.resource == operation]
            batch_count = sum(
                int(reason.split(" deleted=")[1].split()[0])
                for reason in trail
                if reason.startswith("Prune batch completed.")
            )
            assert any(
                reason.startswith(f"Prune completed. deleted={batch_count} ") for reason in trail
            )
        assert await p.session.get(InstanceSetting, AUDIT_RETENTION_KEY) is not None


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["database", "cancelled"])
async def test_prune_committed_batch_with_lost_ack_has_exact_stopped_count_pg(
    pg_race, prune_schema, monkeypatch, failure
):

    from sqlalchemy.exc import DBAPIError

    ids = await _seed_prune(pg_race, prune_schema)
    async with _prune_participant(pg_race, prune_schema, "pruner") as p:
        real_commit = p.session.commit
        commits = 0

        async def commit():
            nonlocal commits
            await real_commit()
            commits += 1
            if commits == 2:
                if failure == "cancelled":
                    raise asyncio.CancelledError
                raise DBAPIError("PHI_SENTINEL SQL", {}, Exception("PHI_SENTINEL"))

        monkeypatch.setattr(p.session, "commit", commit)
        with pytest.raises(asyncio.CancelledError if failure == "cancelled" else AuditPruneError):
            await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)
    async with _prune_participant(pg_race, prune_schema, "fresh-observer") as p:
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        assert len(rows) == 3 and ids[0] not in {row.id for row in rows}
        assert (
            sum((row.reason or "").startswith("Prune batch completed. deleted=1 ") for row in rows)
            == 1
        )
        assert sum((row.reason or "").startswith("Prune stopped. deleted=1 ") for row in rows) == 1
