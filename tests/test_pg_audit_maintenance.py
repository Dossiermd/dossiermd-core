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
from app.services import audit_repair
from app.services.audit_retention import AUDIT_RETENTION_KEY, AuditPruneError, prune_audit_log
from tests.test_audit_repair import ACTOR, FAMILY, LINK, NOW, RESOURCE, seed_legacy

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
    import asyncio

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


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["checkpoint", "candidate"])
async def test_repair_checkpoint_timeout_does_not_advance(
    pg_race, prune_schema, monkeypatch, target
):
    async with _prune_participant(pg_race, prune_schema, "seed-repair") as p:
        row_id = await seed_legacy(p.session, uuid.UUID(int=5))
        p.session.add(
            InstanceSetting(
                key=audit_repair.AUDIT_REPAIR_KEY,
                value={"version": 1, "cursor": None, "processed": 0, "complete": False},
            )
        )
        await p.session.commit()
    held = pg_race.checkpoint("repair-held")
    held.start.set()
    before_lock = pg_race.checkpoint("repair-before-lock")
    before_lock.start.set()
    returned = asyncio.Event()
    pids, results = {}, []
    original_lock = audit_repair._lock_repair_state

    async def observed_lock(session):
        await before_lock.pause()
        return await original_lock(session)

    monkeypatch.setattr(audit_repair, "_lock_repair_state", observed_lock)

    async def holder():
        async with _prune_participant(pg_race, prune_schema, "holder") as p:
            pids["holder"] = p.pid
            stmt = (
                select(InstanceSetting).where(InstanceSetting.key == audit_repair.AUDIT_REPAIR_KEY)
                if target == "checkpoint"
                else select(AuditLog).where(AuditLog.id == row_id)
            )
            await p.session.execute(stmt.with_for_update())
            await held.pause()

    async def waiter():
        await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, "waiter") as p:
            pids["waiter"] = p.pid
            results.append(await audit_repair.repair_audit_batch(p.session))
            returned.set()

    async def coordinate():
        await before_lock.arrived.wait()
        before_lock.release.set()
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        await returned.wait()
        held.release.set()

    await pg_race.run(holder, waiter, coordinate)
    assert results == [audit_repair.AuditRepairBatch(busy=True)]
    async with _prune_participant(pg_race, prune_schema, "observer") as p:
        state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
        row = await p.session.get(AuditLog, row_id)
        assert state.value == {"version": 1, "cursor": None, "processed": 0, "complete": False}
        assert row.format_version == 0 and "PATIENT_PHI_SENTINEL" in row.reason


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["repair-a", "repair-b"])
async def test_repair_vs_repair_counts_each_id_once_pg(pg_race, prune_schema, monkeypatch, first):
    async with _prune_participant(pg_race, prune_schema, "seed") as p:
        row_id = await seed_legacy(p.session, uuid.UUID(int=5))
    held = pg_race.checkpoint("first-repair-flushed")
    held.start.set()
    started = asyncio.Event()
    pids, results = {}, {}

    async def repair(name):
        if name != first:
            await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, name) as p:
            pids[name] = p.pid
            original = p.session.commit

            async def commit():
                await p.session.flush()
                await held.pause()
                await original()

            if name == first:
                monkeypatch.setattr(p.session, "commit", commit)
            else:
                started.set()
            results[name] = await audit_repair.repair_audit_batch(p.session, batch_size=1)

    async def coordinate():
        await started.wait()
        second = "repair-b" if first == "repair-a" else "repair-a"
        await pg_race.assert_blocked(pids[second], pids[first])
        async with _prune_participant(pg_race, prune_schema, "uncommitted-observer") as p:
            assert (await p.session.get(AuditLog, row_id)).format_version == 0
            assert await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY) is None
        held.release.set()

    await pg_race.run(lambda: repair("repair-a"), lambda: repair("repair-b"), coordinate)
    assert sorted(result.processed for result in results.values()) == [0, 1]
    async with _prune_participant(pg_race, prune_schema, "committed-observer") as p:
        state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
        row = await p.session.get(AuditLog, row_id)
        assert state.value["processed"] == 1
        assert (
            row.actor_id == ACTOR and row.family_id == FAMILY and row.actor_type == ActorType.user
        )
        assert row.action == AuditAction.report_link_access and row.retention_class == "security"
        assert row.created_at == row.updated_at == NOW
        assert row.evidence_ids == [str(RESOURCE), str(LINK)] and row.format_version == 1


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["repair", "prune"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_repair_vs_prune_both_lock_orderings_pg(
    pg_race, prune_schema, monkeypatch, caplog, first, outcome
):
    old = PRUNE_NOW - dt.timedelta(days=91)
    async with _prune_participant(pg_race, prune_schema, "seed") as p:
        row_id = await seed_legacy(p.session, uuid.UUID(int=5), retention_class="routine")
        await p.session.execute(
            update(AuditLog).where(AuditLog.id == row_id).values(created_at=old, updated_at=old)
        )
        await p.session.commit()
    held = pg_race.checkpoint("first-maintenance-commit")
    held.start.set()
    started = asyncio.Event()
    pids, results = {}, {}

    async def run(name):
        if name != first:
            await held.arrived.wait()
        async with _prune_participant(pg_race, prune_schema, name) as p:
            pids[name] = p.pid
            commits = 0
            original = p.session.commit

            async def commit():
                nonlocal commits
                commits += 1
                if commits == (1 if name == "repair" else 2):
                    await p.session.flush()
                    await held.pause()
                    if outcome == "rollback":
                        raise RuntimeError("PATIENT_PHI_SENTINEL")
                await original()

            if name == first:
                monkeypatch.setattr(p.session, "commit", commit)
            else:
                started.set()
            try:
                if name == "repair":
                    results[name] = await audit_repair.repair_audit_batch(p.session, batch_size=1)
                else:
                    results[name] = await prune_audit_log(p.session, now=PRUNE_NOW, batch_size=1)
            except (audit_repair.AuditRepairError, AuditPruneError) as exc:
                results[name] = str(exc)

    async def coordinate():
        await started.wait()
        other = "prune" if first == "repair" else "repair"
        await pg_race.assert_blocked(pids[other], pids[first])
        async with _prune_participant(pg_race, prune_schema, "uncommitted-observer") as p:
            row = await p.session.get(AuditLog, row_id)
            assert row.format_version == 0 and row.created_at == row.updated_at == old
            rows = list((await p.session.execute(select(AuditLog))).scalars())
            assert not any((r.reason or "").startswith("Prune batch completed.") for r in rows)
        held.release.set()

    await pg_race.run(lambda: run("repair"), lambda: run("prune"), coordinate)
    async with _prune_participant(pg_race, prune_schema, "final-observer") as p:
        row = await p.session.get(AuditLog, row_id)
        state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
        rows = list((await p.session.execute(select(AuditLog))).scalars())
        deleted = 0 if first == "prune" and outcome == "rollback" else 1
        assert sum("Prune batch completed. deleted=1 " in (r.reason or "") for r in rows) == deleted
        assert (row is None) == bool(deleted)
        repaired = 1 if (first == "repair" and outcome == "commit") or not deleted else 0
        assert (state.value["processed"] if state is not None else 0) == repaired
        if row is not None:
            assert row.id == row_id and row.actor_id == ACTOR and row.family_id == FAMILY
            assert row.action == AuditAction.report_link_access and row.retention_class == "routine"
            assert row.created_at == row.updated_at == old and row.format_version == 1
            assert row.reason == "Legacy audit detail removed."
    assert "PATIENT_PHI_SENTINEL" not in caplog.text + str(results)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("death", ["before_commit", "after_commit"])
async def test_repair_worker_death_resumes_durable_checkpoint_pg(
    pg_race, prune_schema, monkeypatch, death
):
    async with _prune_participant(pg_race, prune_schema, "seed") as p:
        for n in (1, 2, 3):
            await seed_legacy(p.session, uuid.UUID(int=n))
        assert (await audit_repair.repair_audit_batch(p.session, batch_size=1)).processed == 1
    killed = pg_race.checkpoint("worker-killed")
    killed.start.set()
    task = None

    async def worker():
        nonlocal task
        task = asyncio.current_task()
        async with _prune_participant(pg_race, prune_schema, "dying-worker") as p:
            original = p.session.commit

            async def commit():
                await p.session.flush()
                if death == "after_commit":
                    await original()
                await killed.pause()
                await original()

            monkeypatch.setattr(p.session, "commit", commit)
            try:
                with pytest.raises(asyncio.CancelledError):
                    await audit_repair.repair_audit_batch(p.session, batch_size=1)
            finally:
                monkeypatch.setattr(p.session, "commit", original)

    async def killer():
        await killed.arrived.wait()
        task.cancel()

    await pg_race.run(worker, killer)
    async with _prune_participant(pg_race, prune_schema, "restart") as p:
        state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
        assert state.value["processed"] == (2 if death == "after_commit" else 1)
        await p.session.rollback()
        for _ in range(4):
            result = await audit_repair.repair_audit_batch(p.session, batch_size=1)
            if result.complete:
                break
        assert result.complete
    async with _prune_participant(pg_race, prune_schema, "final-observer") as p:
        state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
        rows = list((await p.session.execute(select(AuditLog).order_by(AuditLog.id))).scalars())
        assert state.value["processed"] == len(rows) == 3
        assert [r.id for r in rows] == [uuid.UUID(int=n) for n in (1, 2, 3)]
        assert all(r.format_version == 1 and r.created_at == r.updated_at == NOW for r in rows)
        assert all(r.actor_id == ACTOR and r.retention_class == "security" for r in rows)


@pytest.fixture
def pending_pg_bitmap_plan():
    return [
        {
            "Plan": {
                "Node Type": "Sort",
                "Plans": [
                    {
                        "Node Type": "Bitmap Heap Scan",
                        "Relation Name": "audit_logs",
                        "Actual Rows": 1,
                        "Actual Loops": 1,
                        "Shared Hit Blocks": 34,
                        "Shared Read Blocks": 2,
                        "Plans": [
                            {
                                "Node Type": "Bitmap Index Scan",
                                "Index Name": "ix_audit_logs_pending_id",
                                "Actual Rows": 1,
                                "Actual Loops": 1,
                            }
                        ],
                    }
                ],
            }
        }
    ]


@pytest.mark.parametrize("node_type", ["Index Scan", "Index Only Scan", "Bitmap Heap Scan"])
@pytest.mark.parametrize(("maximum_rows", "blocks"), [(0, 36), (1, 36), (500, 2032)])
def test_pending_pg_scan_accepts_bounded_production_index(
    pending_pg_bitmap_plan, node_type, maximum_rows, blocks
):
    scan = pending_pg_bitmap_plan[0]["Plan"]["Plans"][0]
    scan.update(
        {"Node Type": node_type, "Actual Rows": maximum_rows, "Shared Hit Blocks": blocks - 2}
    )
    if node_type == "Bitmap Heap Scan":
        scan["Plans"][0]["Actual Rows"] = maximum_rows
    else:
        del scan["Plans"]
        scan["Index Name"] = "ix_audit_logs_pending_id"
    assert_pending_pg_scan(pending_pg_bitmap_plan, maximum_rows=maximum_rows)


@pytest.mark.parametrize(
    ("target", "changes"),
    [
        ("heap", {"Node Type": "Seq Scan"}),
        ("heap", {"Relation Name": "other_table"}),
        ("heap", {"Plans": []}),
        ("heap", {"Actual Rows": 2}),
        ("heap", {"Actual Loops": 2}),
        ("heap", {"Rows Removed by Filter": 1}),
        ("heap", {"Rows Removed by Index Recheck": 1}),
        ("heap", {"Shared Hit Blocks": 35}),
        ("heap", {"Shared Read Blocks": 3}),
        ("index", {"Node Type": "BitmapAnd"}),
        ("index", {"Node Type": "BitmapOr"}),
        ("index", {"Index Name": "audit_logs_pkey"}),
        ("index", {"Index Name": "ix_audit_logs_format_version_id"}),
        ("index", {"Actual Rows": 2}),
        ("index", {"Actual Loops": 2}),
    ],
)
def test_pending_pg_scan_rejects_invalid_bitmap_or_excess_work(
    pending_pg_bitmap_plan, target, changes
):
    scan = pending_pg_bitmap_plan[0]["Plan"]["Plans"][0]
    (scan if target == "heap" else scan["Plans"][0]).update(changes)
    with pytest.raises(AssertionError):
        assert_pending_pg_scan(pending_pg_bitmap_plan, maximum_rows=1)


def test_pending_pg_scan_rejects_multiple_bitmap_indexes(pending_pg_bitmap_plan):
    scan = pending_pg_bitmap_plan[0]["Plan"]["Plans"][0]
    scan["Plans"].append(dict(scan["Plans"][0], **{"Index Name": "audit_logs_pkey"}))
    with pytest.raises(AssertionError):
        assert_pending_pg_scan(pending_pg_bitmap_plan, maximum_rows=1)


@pytest.mark.parametrize("target", ["heap", "index"])
def test_pending_pg_scan_rejects_excess_work_across_scans(pending_pg_bitmap_plan, target):
    from copy import deepcopy

    scans = pending_pg_bitmap_plan[0]["Plan"]["Plans"]
    scans.append(deepcopy(scans[0]))
    if target == "index":
        scans[1]["Actual Rows"] = 0
        scans[1]["Shared Hit Blocks"] = 0
        scans[1]["Shared Read Blocks"] = 0
    with pytest.raises(AssertionError):
        assert_pending_pg_scan(pending_pg_bitmap_plan, maximum_rows=1)


def assert_pending_pg_scan(document, *, maximum_rows):
    def walk(node):
        yield node
        for child in node.get("Plans", []):
            yield from walk(child)

    scans = [
        node for node in walk(document[0]["Plan"]) if node.get("Relation Name") == "audit_logs"
    ]
    assert scans
    assert sum(scan["Actual Rows"] * scan["Actual Loops"] for scan in scans) <= maximum_rows
    assert sum(
        scan.get("Shared Hit Blocks", 0) + scan.get("Shared Read Blocks", 0) for scan in scans
    ) <= 32 + 4 * max(1, maximum_rows)
    index_rows = 0
    for scan in scans:
        if scan["Node Type"] == "Bitmap Heap Scan":
            # The pruner bounds measured work, independently of planner statistics.
            children = scan.get("Plans", [])
            assert len(children) == 1
            index_scan = children[0]
            assert index_scan["Node Type"] == "Bitmap Index Scan"
            assert index_scan["Actual Rows"] * index_scan["Actual Loops"] <= maximum_rows
        else:
            assert scan["Node Type"] in {"Index Scan", "Index Only Scan"}
            index_scan = scan
        assert index_scan["Index Name"] == "ix_audit_logs_pending_id"
        index_rows += index_scan["Actual Rows"] * index_scan["Actual Loops"]
        assert scan["Actual Rows"] * scan["Actual Loops"] <= maximum_rows
        assert scan.get("Rows Removed by Filter", 0) == 0
        assert scan.get("Rows Removed by Index Recheck", 0) == 0
        assert scan.get("Shared Hit Blocks", 0) + scan.get("Shared Read Blocks", 0) <= 32 + 4 * max(
            1, maximum_rows
        )
    assert index_rows <= maximum_rows


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("repaired_count", [50_000, 200_000])
@pytest.mark.parametrize("pending_count", [0, 1, 501])
@pytest.mark.parametrize("force_bitmap", [False, True])
async def test_pending_reads_use_partial_index_with_bounded_pg_work(
    pg_race, prune_schema, repaired_count, pending_count, force_bitmap, record_property
):
    import json

    from sqlalchemy import delete, event, insert
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.ext.asyncio import AsyncSession

    # Inspect the migrated index, then use its LIKE INCLUDING ALL copy in a fresh
    # heap. Earlier suites' rows/dead tuples must not determine UUID correlation.
    base = uuid.UUID("e1000000-0000-0000-0000-000000000000").int
    stride = repaired_count // 501
    pending_ids = [uuid.UUID(int=base + 2 * stride * n + 1) for n in range(pending_count)]
    actor = "audit-query-plan-seed"
    dialect = postgresql.dialect(paramstyle="numeric_dollar")

    @asynccontextmanager
    async def plan_connection():
        async with pg_race.engine.begin() as connection:
            await connection.execute(text(f"SET LOCAL search_path TO {prune_schema}, public"))
            yield connection

    async def plans(connection, statements):
        if force_bitmap:
            # Low measured UUID correlation and random-I/O costs favor a bitmap
            # without disabling the ordered access path the production policy needs.
            await connection.execute(text("SET LOCAL random_page_cost = 10"))
            await connection.execute(text("SET LOCAL seq_page_cost = 2"))
        default_bitmap = await connection.scalar(text("SHOW enable_bitmapscan"))
        for number, (statement, expected, is_exists) in enumerate(statements):
            compiled = statement.compile(dialect=dialect)
            assert "audit_logs.format_version != 1" in str(compiled)
            case = await connection.begin_nested()
            captured = []

            def observe(orm, number=number, captured=captured):
                sql = str(orm.statement.compile(dialect=dialect))
                if "audit_logs.format_version != 1" not in sql:
                    return
                # Observe the actual service read, after its access-path policy.
                sync = orm.session.connection()
                setting = sync.scalar(text("SHOW enable_bitmapscan"))
                literal = str(
                    orm.statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
                )
                document = sync.scalar(text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + literal))
                compiled_read = orm.statement.compile(dialect=dialect)
                sync.execute(text("SET LOCAL plan_cache_mode=force_generic_plan"))
                name = f"audit_pending_{number}_{len(captured)}"
                sync.execute(text(f"PREPARE {name} AS " + str(compiled_read)))
                try:
                    arguments = []
                    for key in compiled_read.positiontup:
                        value = compiled_read.params[key]
                        arguments.append(
                            f"'{value}'::uuid" if isinstance(value, uuid.UUID) else str(value)
                        )
                    invocation = name + ("(" + ", ".join(arguments) + ")" if arguments else "")
                    generic = sync.scalar(
                        text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) EXECUTE " + invocation)
                    )
                    actual = sync.execute(text("EXECUTE " + invocation)).all()
                finally:
                    sync.execute(text(f"DEALLOCATE {name}"))
                captured.append((sql, setting, document, generic, actual))

            try:
                if not is_exists:
                    cursor = compiled.params.get("id_1")
                    checkpoint = {
                        "version": 1,
                        "cursor": str(cursor) if cursor is not None else None,
                        "processed": 0,
                        "complete": False,
                    }
                    await connection.execute(
                        pg_insert(InstanceSetting)
                        .values(
                            key=audit_repair.AUDIT_REPAIR_KEY,
                            value=checkpoint,
                        )
                        .on_conflict_do_update(
                            index_elements=[InstanceSetting.key], set_={"value": checkpoint}
                        )
                    )
                    if force_bitmap and pending_count == 501 and cursor is None and expected == 500:
                        baseline = await connection.scalar(
                            text(
                                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                                + str(
                                    statement.compile(
                                        dialect=dialect, compile_kwargs={"literal_binds": True}
                                    )
                                )
                            )
                        )
                        baseline = json.loads(baseline) if isinstance(baseline, str) else baseline
                        # Negative control: these statistics really make the old
                        # production read build all 501 index entries under LIMIT 500.
                        nodes = [baseline[0]["Plan"]]
                        bitmap_rows = 0
                        while nodes:
                            node = nodes.pop()
                            nodes.extend(node.get("Plans", []))
                            if node["Node Type"] == "Bitmap Index Scan":
                                assert node["Index Name"] == "ix_audit_logs_pending_id"
                                bitmap_rows += node["Actual Rows"] * node["Actual Loops"]
                        assert bitmap_rows == 501
                        with pytest.raises(AssertionError):
                            assert_pending_pg_scan(baseline, maximum_rows=500)
                async with AsyncSession(
                    connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
                ) as session:
                    event.listen(session.sync_session, "do_orm_execute", observe)
                    try:
                        if is_exists:
                            status = await audit_repair.audit_repair_status(session)
                            assert int(status["pending"]) == expected
                        else:
                            result = await audit_repair.repair_audit_batch(
                                session, batch_size=compiled.params["param_1"]
                            )
                            assert result.processed == expected
                    finally:
                        event.remove(session.sync_session, "do_orm_execute", observe)
                assert len(captured) == (2 if not is_exists and expected == 0 else 1)
                assert captured[0][0] == str(compiled)
                for read, setting, document, generic, actual in captured:
                    read_exists = "EXISTS (" in read
                    maximum = statements[0][1] if read_exists else expected
                    assert setting == "off"
                    for plan in (document, generic):
                        plan = json.loads(plan) if isinstance(plan, str) else plan
                        assert_pending_pg_scan(plan, maximum_rows=maximum)
                        assert "Bitmap" not in json.dumps(plan)
                        if not read_exists:
                            assert '"Node Type": "Index Scan"' in json.dumps(plan)
                    assert (int(actual[0][0]) if read_exists else len(actual)) == maximum
                    record_property(f"pending_plan_{number}", json.dumps([document, generic]))
            finally:
                # Undo only this measurement's normalization/checkpoint, preserving
                # every original cursor/limit fixture for the next production call.
                await case.rollback()
            assert await connection.scalar(text("SHOW enable_bitmapscan")) == default_bitmap

    async with plan_connection() as connection:
        index = (
            (
                await connection.execute(
                    text(
                        "SELECT i.indisvalid, pg_get_expr(i.indpred, i.indrelid) AS predicate FROM pg_index i WHERE i.indexrelid='public.ix_audit_logs_pending_id'::regclass"
                    )
                )
            )
            .mappings()
            .one()
        )
        assert index["indisvalid"] and index["predicate"].strip("()") == "format_version <> 1"
        cloned_index = await connection.scalar(
            text(
                "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid "
                "WHERE i.indrelid='audit_logs'::regclass AND "
                "pg_get_expr(i.indpred, i.indrelid)='(format_version <> 1)'"
            )
        )
        assert cloned_index is not None
        quoted_index = connection.dialect.identifier_preparer.quote(cloned_index)
        if cloned_index != "ix_audit_logs_pending_id":
            await connection.execute(
                text(
                    f"ALTER INDEX {prune_schema}.{quoted_index} RENAME TO ix_audit_logs_pending_id"
                )
            )
        assert not await connection.scalar(audit_repair._pending_exists_stmt())
        assert (
            await connection.scalar(
                select(InstanceSetting.key).where(
                    InstanceSetting.key == audit_repair.AUDIT_REPAIR_KEY
                )
            )
            is None
        )
    try:
        async with plan_connection() as connection:
            for first in range(0, repaired_count, 5000):
                await connection.execute(
                    insert(AuditLog),
                    [
                        dict(
                            id=uuid.UUID(int=base + 2 * (n + 1)),
                            actor_type=ActorType.system,
                            actor_id=actor,
                            action=AuditAction.record_read,
                            format_version=1,
                            created_at=NOW,
                            updated_at=NOW,
                        )
                        for n in (
                            offset * 7919 % repaired_count if force_bitmap else offset
                            for offset in range(first, min(first + 5000, repaired_count))
                        )
                    ],
                )
            if pending_ids:
                await connection.execute(
                    insert(AuditLog),
                    [
                        dict(
                            id=row_id,
                            actor_type=ActorType.system,
                            actor_id=actor,
                            action=AuditAction.record_read,
                            format_version=0,
                            created_at=NOW,
                            updated_at=NOW,
                        )
                        for row_id in pending_ids
                    ],
                )
            await connection.execute(text("ANALYZE audit_logs"))
            if force_bitmap:
                correlation = await connection.scalar(
                    text(
                        "SELECT correlation FROM pg_stats WHERE schemaname=current_schema() "
                        "AND tablename='audit_logs' AND attname='id'"
                    )
                )
                assert abs(correlation) < 0.1
            statements = [(audit_repair._pending_exists_stmt(), int(bool(pending_ids)), True)]
            for cursor in (
                None,
                uuid.UUID(int=base + repaired_count),
                uuid.UUID(int=base + 2 * repaired_count + 2),
            ):
                for limit in (1, 500):
                    expected = min(
                        limit, sum(cursor is None or row_id > cursor for row_id in pending_ids)
                    )
                    statements.append(
                        (
                            audit_repair._pending_rows_stmt(cursor=cursor, batch_size=limit),
                            expected,
                            False,
                        )
                    )
            await plans(connection, statements)
        async with plan_connection() as connection:
            async with AsyncSession(
                connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
            ) as session:
                for _ in range(4):
                    result = await audit_repair.repair_audit_batch(session)
                    if result.complete:
                        break
                assert result.complete
                assert not await session.scalar(audit_repair._pending_exists_stmt())
                assert not list(
                    (
                        await session.execute(
                            audit_repair._pending_rows_stmt(cursor=None, batch_size=500)
                        )
                    ).scalars()
                )
        async with pg_race.engine.connect() as raw:
            connection = await raw.execution_options(isolation_level="AUTOCOMMIT")
            # Fixture cleanup needs no parallel index workers (and their shared
            # memory allocation). Keep the full heap, indexes and plan bounds.
            await connection.execute(
                text(f"VACUUM (ANALYZE, PARALLEL 0) {prune_schema}.audit_logs")
            )
        async with plan_connection() as connection:
            await plans(
                connection,
                [
                    (audit_repair._pending_exists_stmt(), 0, True),
                    (audit_repair._pending_rows_stmt(cursor=None, batch_size=500), 0, False),
                ],
            )
    finally:
        async with plan_connection() as connection:
            await connection.execute(
                delete(AuditLog).where(
                    AuditLog.actor_id == actor,
                    AuditLog.id >= uuid.UUID(int=base),
                    AuditLog.id <= uuid.UUID(int=base + 2 * repaired_count + 2),
                )
            )
            await connection.execute(
                delete(InstanceSetting).where(InstanceSetting.key == audit_repair.AUDIT_REPAIR_KEY)
            )


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["commit", "rollback", "status"])
async def test_pending_access_policy_ends_with_transaction_pg(pg_race, prune_schema, outcome):
    from sqlalchemy import event

    async with _prune_participant(pg_race, prune_schema, "repair-policy") as p:
        session = p.session
        default_bitmap = await session.scalar(text("SHOW enable_bitmapscan"))
        default_seq = await session.scalar(text("SHOW enable_seqscan"))
        assert default_bitmap == "on"
        await session.commit()
        await seed_legacy(
            session, uuid.UUID(int=5), evidence_ids=["invalid"] if outcome == "rollback" else []
        )
        settings = []

        def observe(orm):
            if "audit_logs.format_version != 1" in str(orm.statement):
                connection = orm.session.connection()
                settings.append(
                    (
                        connection.scalar(text("SHOW enable_bitmapscan")),
                        connection.scalar(text("SHOW enable_seqscan")),
                    )
                )

        event.listen(session.sync_session, "do_orm_execute", observe)
        try:
            if outcome == "rollback":
                with pytest.raises(audit_repair.AuditRepairError, match="^audit_repair_failed$"):
                    await audit_repair.repair_audit_batch(session, batch_size=1)
            elif outcome == "status":
                assert (await audit_repair.audit_repair_status(session))["pending"] is True
                await session.rollback()
            else:
                assert (await audit_repair.repair_audit_batch(session, batch_size=1)).processed == 1
        finally:
            event.remove(session.sync_session, "do_orm_execute", observe)
        assert not session.in_transaction()
        assert settings == [("off", "off")]
        # The harness pins this session to one physical connection across commits.
        assert await session.scalar(text("SHOW enable_bitmapscan")) == default_bitmap
        assert await session.scalar(text("SHOW enable_seqscan")) == default_seq


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_repair_process_termination_and_restart_pg(pg_race, prune_schema):
    import os
    import sys
    from pathlib import Path

    worker_code = """
import asyncio, os, sys
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from app.services.audit_repair import repair_audit_batch
async def main():
    engine = create_async_engine(os.environ["DM_TEST_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("SET search_path TO " + sys.argv[1] + ", public"))
            await session.commit()
            print("ready", flush=True)
            while sys.stdin.readline().strip() == "batch":
                result = await repair_audit_batch(session, batch_size=1)
                print("complete" if result.complete else "committed", flush=True)
    finally:
        await engine.dispose()
asyncio.run(main())
"""
    async with _prune_participant(pg_race, prune_schema, "seed") as p:
        for n in (1, 2, 3):
            await seed_legacy(p.session, uuid.UUID(int=n))
    for invocation in range(2):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            worker_code,
            prune_schema,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            assert await asyncio.wait_for(process.stdout.readline(), 60) == b"ready\n"

            async def batches(process=process, invocation=invocation):
                for _ in range(1 if invocation == 0 else 3):
                    process.stdin.write(b"batch\n")
                    await process.stdin.drain()
                    answer = await process.stdout.readline()
                    assert answer in (b"committed\n", b"complete\n")
                if invocation == 1:
                    assert answer == b"complete\n"

            await pg_race.run(batches)
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 60)
            except (TimeoutError, asyncio.CancelledError):
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
        async with _prune_participant(pg_race, prune_schema, "observer") as p:
            state = await p.session.get(InstanceSetting, audit_repair.AUDIT_REPAIR_KEY)
            assert state.value["processed"] == (1 if invocation == 0 else 3)
            assert state.value["complete"] == bool(invocation)
            rows = list((await p.session.execute(select(AuditLog))).scalars())
            assert (
                len(rows) == 3
                and sum(r.format_version == 1 for r in rows) == state.value["processed"]
            )
            assert all(
                r.actor_id == ACTOR
                and r.created_at == r.updated_at == NOW
                and r.retention_class == "security"
                for r in rows
            )


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_repair_deadlines_are_transaction_local_pg(pg_race, prune_schema):
    async with _prune_participant(pg_race, prune_schema, "deadlines") as p:
        before = tuple(
            (
                await p.session.execute(
                    text(
                        "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
                    )
                )
            ).one()
        )
        await p.session.rollback()
        await audit_repair._lock_repair_state(p.session)
        during = tuple(
            (
                await p.session.execute(
                    text(
                        "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
                    )
                )
            ).one()
        )
        assert during == ("1s", "5s")
        await p.session.rollback()
        after = tuple(
            (
                await p.session.execute(
                    text(
                        "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
                    )
                )
            ).one()
        )
        assert after == before
