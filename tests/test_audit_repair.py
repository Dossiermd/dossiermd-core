"""Audit schema and bounded, resumable historical normalization."""

from __future__ import annotations

import datetime as dt
import traceback
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, insert

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.instance_setting import InstanceSetting

NOW = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)
ACTOR = "10000000-0000-0000-0000-000000000001"
FAMILY = uuid.UUID("20000000-0000-0000-0000-000000000002")
RESOURCE = uuid.UUID("30000000-0000-0000-0000-000000000003")
LINK = uuid.UUID("40000000-0000-0000-0000-000000000004")


async def seed_legacy(session, row_id, **values):
    row = AuditLog(
        id=uuid.UUID(str(row_id)),
        actor_type=ActorType.user,
        actor_id=ACTOR,
        family_id=FAMILY,
        action=AuditAction.report_link_access,
        retention_class=values.pop("retention_class", "security"),
        resource=values.pop("resource", f"erasure:{RESOURCE}"),
        reason=values.pop("reason", f"PATIENT_PHI_SENTINEL thyroid.pdf link={LINK}"),
        created_at=NOW,
        updated_at=NOW,
        **values,
    )
    session.add(row)
    await session.commit()
    return row.id


@pytest.mark.asyncio
async def test_repair_preserves_evidence_and_is_idempotent(db_session):
    from app.services.audit_repair import repair_audit_batch

    row_id = await seed_legacy(db_session, uuid.UUID(int=5))
    result = await repair_audit_batch(db_session, batch_size=1)
    assert result.processed == 1
    row = await db_session.get(AuditLog, row_id)
    assert row.id == row_id
    assert row.actor_type == ActorType.user and row.actor_id == ACTOR
    assert row.family_id == FAMILY and row.action == AuditAction.report_link_access
    assert row.retention_class == "security"
    assert row.created_at.replace(tzinfo=dt.UTC) == NOW
    assert row.updated_at.replace(tzinfo=dt.UTC) == NOW
    assert row.resource == str(RESOURCE)
    assert row.reason == "Legacy audit detail removed."
    assert row.evidence_ids == [str(RESOURCE), str(LINK)]
    assert row.format_version == 1
    await db_session.commit()
    again = await repair_audit_batch(db_session, batch_size=1)
    assert again.processed == 0 and again.complete
    checkpoint = await db_session.get(InstanceSetting, "audit_text_repair_v1")
    assert checkpoint.value == {
        "version": 1,
        "cursor": str(row_id),
        "processed": 1,
        "complete": True,
    }
    assert checkpoint.updated_by == "audit-repair"
    assert list((await db_session.execute(sa.select(AuditLog.id))).scalars()) == [row_id]


@pytest.mark.asyncio
async def test_repair_rollback_keeps_row_and_cursor_together(db_session, monkeypatch, caplog):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.audit_repair import AuditRepairError, repair_audit_batch

    row_id = await seed_legacy(db_session, uuid.UUID(int=5))
    db_session.add(
        InstanceSetting(
            key="audit_text_repair_v1",
            value={"version": 1, "cursor": None, "processed": 0, "complete": False},
        )
    )
    await db_session.commit()

    def fail(*args):
        raise RuntimeError("PATIENT_PHI_SENTINEL")

    with monkeypatch.context() as patch:
        patch.setattr(db_session.sync_session, "flush", fail)
        with pytest.raises(AuditRepairError, match="^audit_repair_failed$") as caught:
            await repair_audit_batch(db_session)
    assert (
        "PATIENT_PHI_SENTINEL"
        not in "".join(traceback.format_exception(caught.value)) + caplog.text
    )
    async with AsyncSession(db_session.bind) as fresh:
        row = await fresh.get(AuditLog, row_id)
        state = await fresh.get(InstanceSetting, "audit_text_repair_v1")
        assert row.format_version == 0 and "PATIENT_PHI_SENTINEL" in row.reason
        assert state.value["cursor"] is None and state.value["processed"] == 0
    assert (await repair_audit_batch(db_session)).processed == 1


@pytest.mark.asyncio
async def test_repair_restarts_after_committed_batch(db_session):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.audit_repair import repair_audit_batch

    for n in (1, 2, 3):
        await seed_legacy(db_session, uuid.UUID(int=n))
    assert (await repair_audit_batch(db_session, batch_size=1)).processed == 1
    await db_session.close()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as fresh:
        assert (await repair_audit_batch(fresh, batch_size=1)).processed == 1
        assert (await repair_audit_batch(fresh, batch_size=1)).processed == 1
        assert (await repair_audit_batch(fresh)).complete
        state = await fresh.get(InstanceSetting, "audit_text_repair_v1")
        assert state.value["processed"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("restored", [False, True])
async def test_completed_cursor_does_not_hide_lower_uuid_legacy_row(db_session, restored):
    from app.services.audit_repair import audit_repair_status, repair_audit_batch

    high = uuid.UUID("90000000-0000-0000-0000-000000000009")
    await seed_legacy(db_session, high)
    await repair_audit_batch(db_session)
    assert (await repair_audit_batch(db_session)).complete
    if restored:
        await db_session.execute(
            sa.update(InstanceSetting).values(
                value={"version": 1, "cursor": str(high), "processed": 1, "complete": True}
            )
        )
        await db_session.commit()
    await seed_legacy(db_session, uuid.UUID(int=1))
    await seed_legacy(db_session, uuid.UUID(int=2), format_version=1, reason="Action recorded.")
    status = await audit_repair_status(db_session)
    assert status["pending"] is True
    await db_session.rollback()
    reset = await repair_audit_batch(db_session)
    assert not reset.complete and reset.processed == 0 and reset.cursor is None
    assert (await repair_audit_batch(db_session)).processed == 1
    assert (await repair_audit_batch(db_session)).complete
    state = await db_session.get(InstanceSetting, "audit_text_repair_v1")
    assert state.value["processed"] == 2
    assert (await db_session.get(AuditLog, uuid.UUID(int=2))).reason == "Action recorded."


@pytest.mark.asyncio
async def test_repair_never_deletes_or_reclasses_erased_family_evidence(db_session):
    from app.services.audit_repair import repair_audit_batch

    for n, cls in enumerate(("routine", "standard", "security"), 1):
        await seed_legacy(db_session, uuid.UUID(int=n), retention_class=cls)
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(db_session.bind.sync_engine, "before_cursor_execute", capture)
    try:
        assert (await repair_audit_batch(db_session)).processed == 3
    finally:
        sa.event.remove(db_session.bind.sync_engine, "before_cursor_execute", capture)
    rows = list((await db_session.execute(sa.select(AuditLog).order_by(AuditLog.id))).scalars())
    assert [r.retention_class for r in rows] == ["routine", "standard", "security"]
    assert [r.id for r in rows] == [uuid.UUID(int=n) for n in (1, 2, 3)]
    for row in rows:
        assert row.actor_id == ACTOR and row.family_id == FAMILY
        assert row.action == AuditAction.report_link_access and row.actor_type == ActorType.user
        assert row.created_at.replace(tzinfo=dt.UTC) == row.updated_at.replace(tzinfo=dt.UTC) == NOW
        assert row.reason == "Legacy audit detail removed."
    assert not any("DELETE" in s.upper() for s in statements)
    updates = [s.split("WHERE")[0] for s in statements if s.startswith("UPDATE audit_logs")]
    assert updates and all("created_at=" in s and "updated_at=" in s for s in updates)
    assert all(
        not any(field in s for field in ("actor_id=", "action=", "retention_class="))
        for s in updates
    )
    assert all(
        not any(t in s for t in ("users", "families", "medical_records")) for s in statements
    )


@pytest.mark.asyncio
async def test_repair_batch_size_is_enforced_before_select(db_session):
    from app.services.audit_repair import repair_audit_batch

    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    sa.event.listen(db_session.bind.sync_engine, "before_cursor_execute", capture)
    try:
        for size in (0, 501, True):
            with pytest.raises(ValueError, match="^invalid_audit_repair_batch_size$"):
                await repair_audit_batch(db_session, batch_size=size)
        assert statements == []
        await db_session.execute(
            sa.insert(AuditLog),
            [
                dict(
                    id=uuid.UUID(int=n + 1),
                    actor_type=ActorType.system,
                    actor_id="seed",
                    action=AuditAction.record_read,
                )
                for n in range(501)
            ],
        )
        await db_session.commit()
        statements.clear()
        assert (await repair_audit_batch(db_session, batch_size=500)).processed == 500
    finally:
        sa.event.remove(db_session.bind.sync_engine, "before_cursor_execute", capture)
    reads = [s for s in statements if s.lstrip().startswith("SELECT") and "audit_logs" in s]
    assert len(reads) == 1 and "LIMIT" in reads[0]
    assert (
        await db_session.scalar(
            sa.select(sa.func.count()).select_from(AuditLog).where(AuditLog.format_version == 0)
        )
    ) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
@pytest.mark.parametrize("entry", ["batch", "reset", "complete", "status"])
async def test_pending_access_policy_precedes_each_production_read(
    db_session, monkeypatch, dialect, entry
):
    from types import SimpleNamespace

    from app.services import audit_repair

    if entry != "complete":
        await seed_legacy(db_session, uuid.UUID(int=5))
    if entry == "reset":
        db_session.add(
            InstanceSetting(
                key=audit_repair.AUDIT_REPAIR_KEY,
                value={
                    "version": 1,
                    "cursor": str(uuid.UUID(int=6)),
                    "processed": 0,
                    "complete": False,
                },
            )
        )
        await db_session.commit()
    original_execute, original_scalar = db_session.execute, db_session.scalar
    original_lock = audit_repair._lock_repair_state
    commands = []

    def postgres_bind():
        return SimpleNamespace(dialect=SimpleNamespace(name=dialect))

    async def lock(session):
        checkpoint = await original_lock(session)
        monkeypatch.setattr(session, "get_bind", postgres_bind)
        return checkpoint

    async def execute(statement, *args, **kwargs):
        sql = str(statement)
        commands.append(sql)
        # Only the external PostgreSQL SET boundary is substituted; all data
        # reads, normalization, checkpoint writes and commits use real SQLite.
        if sql in {"SET LOCAL enable_seqscan = off", "SET LOCAL enable_bitmapscan = off"}:
            return None
        return await original_execute(statement, *args, **kwargs)

    async def scalar(statement, *args, **kwargs):
        commands.append(str(statement))
        return await original_scalar(statement, *args, **kwargs)

    monkeypatch.setattr(audit_repair, "_lock_repair_state", lock)
    monkeypatch.setattr(db_session, "execute", execute)
    monkeypatch.setattr(db_session, "scalar", scalar)
    if entry == "status":
        monkeypatch.setattr(db_session, "get_bind", postgres_bind)
        assert (await audit_repair.audit_repair_status(db_session))["pending"] is True
    else:
        result = await audit_repair.repair_audit_batch(db_session, batch_size=1)
        assert result.processed == (entry == "batch")
        assert result.complete == (entry == "complete")
        if entry == "reset":
            assert result.cursor is None
    reads = [i for i, sql in enumerate(commands) if "audit_logs.format_version != 1" in sql]
    assert len(reads) == (2 if entry in {"reset", "complete"} else 1)
    if dialect == "postgresql":
        assert all(
            commands[i - 2 : i]
            == ["SET LOCAL enable_seqscan = off", "SET LOCAL enable_bitmapscan = off"]
            for i in reads
        )
    else:
        assert not any(sql.startswith("SET ") for sql in commands)


@pytest.mark.asyncio
async def test_repair_retains_all_bounded_uuid_tokens_and_existing_evidence(db_session):
    from app.audit.log import AuditDetails
    from app.services.audit_repair import repair_audit_batch

    extra = uuid.UUID(int=6)
    row_id = await seed_legacy(db_session, uuid.UUID(int=5), evidence_ids=[str(LINK), str(extra)])
    assert (await repair_audit_batch(db_session)).processed == 1
    row = await db_session.get(AuditLog, row_id)
    assert row.resource == str(RESOURCE)
    assert row.evidence_ids == sorted({str(RESOURCE), str(LINK), str(extra)})
    with pytest.raises(ValueError, match="^Invalid audit details.$"):
        AuditDetails(related_ids=tuple(uuid.UUID(int=n) for n in range(20)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence", [["PATIENT_PHI_SENTINEL"], [str(uuid.UUID(int=n)) for n in range(20)], None]
)
async def test_repair_invalid_existing_evidence_fails_without_overwrite(db_session, evidence):
    from app.services.audit_repair import AuditRepairError, repair_audit_batch

    row_id = await seed_legacy(db_session, uuid.UUID(int=5), evidence_ids=evidence)
    with pytest.raises(AuditRepairError, match="^audit_repair_failed$"):
        await repair_audit_batch(db_session)
    row = await db_session.get(AuditLog, row_id)
    assert row.format_version == 0 and row.evidence_ids == evidence


@pytest.mark.asyncio
async def test_repair_requires_clean_session_and_status_failure_is_fixed(db_session, monkeypatch):
    from app.services.audit_repair import AuditRepairError, audit_repair_status, repair_audit_batch

    db_session.add(InstanceSetting(key="unrelated", value={}))
    with pytest.raises(ValueError, match="^audit_repair_requires_clean_session$"):
        await repair_audit_batch(db_session)
    assert db_session.new
    await db_session.rollback()

    async def fail(*args, **kwargs):
        raise RuntimeError("PATIENT_PHI_SENTINEL")

    monkeypatch.setattr(db_session, "execute", fail)
    with pytest.raises(AuditRepairError, match="^audit_repair_failed$") as caught:
        await audit_repair_status(db_session)
    assert "PATIENT_PHI_SENTINEL" not in "".join(traceback.format_exception(caught.value))


def _check_pending_sqlite_work(repaired_count, pending_count, index_kind="partial"):
    from app.services.audit_repair import _pending_exists_stmt, _pending_rows_stmt

    engine = create_engine("sqlite://")
    AuditLog.__table__.create(engine)
    if index_kind != "partial":
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX ix_audit_logs_pending_id")
            if index_kind == "composite":
                connection.exec_driver_sql(
                    "CREATE INDEX ix_audit_logs_pending_id ON audit_logs (format_version, id)"
                )
    stride = repaired_count // 501
    pending_ids = [uuid.UUID(int=2 * stride * n + 1) for n in range(pending_count)]
    measurements = []
    try:
        with engine.begin() as connection:
            for first in range(0, repaired_count, 5_000):
                connection.execute(
                    insert(AuditLog),
                    [
                        {
                            "id": uuid.UUID(int=2 * (n + 1)),
                            "actor_type": ActorType.system,
                            "actor_id": "query-plan-seed",
                            "action": AuditAction.record_read,
                            "format_version": 1,
                        }
                        for n in range(first, min(first + 5_000, repaired_count))
                    ],
                )
            if pending_ids:
                connection.execute(
                    insert(AuditLog),
                    [
                        {
                            "id": row_id,
                            "actor_type": ActorType.system,
                            "actor_id": "query-plan-seed",
                            "action": AuditAction.record_read,
                            "format_version": 0,
                        }
                        for row_id in pending_ids
                    ],
                )
        statements = [(_pending_exists_stmt(), int(bool(pending_ids)), True)]
        for cursor in (None, uuid.UUID(int=repaired_count), uuid.UUID(int=2 * repaired_count + 2)):
            for limit in (1, 500):
                expected = min(
                    limit, sum(cursor is None or row_id > cursor for row_id in pending_ids)
                )
                statements.append(
                    (_pending_rows_stmt(cursor=cursor, batch_size=limit), expected, False)
                )
        with engine.connect() as connection:
            raw = connection.connection.driver_connection
            for statement, expected, is_exists in statements:
                # Check ordinary compilation too: literal_binds must not hide a bound version.
                assert "audit_logs.format_version != 1" in str(statement.compile(engine))
                sql = str(statement.compile(engine, compile_kwargs={"literal_binds": True}))
                details = [row[3] for row in raw.execute("EXPLAIN QUERY PLAN " + sql)]
                scans = [detail for detail in details if "audit_logs" in detail]
                assert scans and all("ix_audit_logs_pending_id" in detail for detail in scans)
                assert not any("USE TEMP B-TREE" in detail for detail in details)
                steps = 0
                budget = 500 + 80 * max(1, expected)

                def progress(budget=budget):
                    nonlocal steps
                    steps += 1
                    return int(steps > budget)

                raw.set_progress_handler(progress, 1)
                try:
                    rows = raw.execute(sql).fetchall()
                finally:
                    raw.set_progress_handler(None, 0)
                assert steps <= budget
                assert (int(rows[0][0]) if is_exists else len(rows)) == expected
                measurements.append((expected, steps))
    finally:
        engine.dispose()
    return measurements


@pytest.mark.parametrize("repaired_count", [50_000, 200_000])
@pytest.mark.parametrize("pending_count", [0, 1, 501])
def test_pending_reads_use_partial_index_with_bounded_sqlite_work(
    repaired_count, pending_count, record_property
):
    record_property(
        "pending_sqlite_vm_steps", _check_pending_sqlite_work(repaired_count, pending_count)
    )


@pytest.mark.parametrize("index_kind", ["composite", "absent"])
@pytest.mark.parametrize("pending_count", [0, 501])
def test_pending_query_negative_controls_reject_historical_scan(index_kind, pending_count):
    with pytest.raises(AssertionError):
        _check_pending_sqlite_work(50_000, pending_count, index_kind)


@pytest.mark.asyncio
async def test_repair_and_status_execute_pending_statements(db_session):
    from app.services import audit_repair

    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().startswith("SELECT") and "audit_logs" in statement:
            statements.append((statement, context.compiled.statement))

    sa.event.listen(db_session.bind.sync_engine, "before_cursor_execute", capture)

    async def status():
        result = await audit_repair.audit_repair_status(db_session)
        await db_session.rollback()
        return result

    try:
        # Absent checkpoint is read-only; then batch, empty suffix/reset, complete,
        # and restored/lower-UUID rediscovery all execute the shared builders.
        assert (await status()) == {
            "version": 1,
            "cursor": None,
            "processed": 0,
            "complete": False,
            "pending": False,
        }
        assert await db_session.get(InstanceSetting, "audit_text_repair_v1") is None
        await db_session.rollback()
        await seed_legacy(db_session, uuid.UUID(int=9))
        await audit_repair.repair_audit_batch(db_session, batch_size=1)
        assert not (await status())["pending"]
        await seed_legacy(db_session, uuid.UUID(int=1))
        assert not (await audit_repair.repair_audit_batch(db_session)).complete
        await audit_repair.repair_audit_batch(db_session)
        assert (await audit_repair.repair_audit_batch(db_session)).complete
        assert not (await status())["pending"]
        await seed_legacy(db_session, uuid.UUID(int=0))
        assert (await status())["pending"]
        await audit_repair.repair_audit_batch(db_session)
        assert (await audit_repair.repair_audit_batch(db_session)).processed == 1
    finally:
        sa.event.remove(db_session.bind.sync_engine, "before_cursor_execute", capture)
    assert len(statements) >= 12
    for sql, statement in statements:
        assert "audit_logs.format_version != 1" in sql and "count(" not in sql.lower()
        if "EXISTS" in sql:
            assert "ORDER BY" not in sql and "audit_logs.id >" not in sql
            assert statement.compare(audit_repair._pending_exists_stmt())
        else:
            assert "ORDER BY audit_logs.id" in sql and "LIMIT" in sql
            assert statement._limit_clause.value <= 500
            # Compare the actual statement's structure against the real builder.
            cursor_clause = next(
                (c for c in statement._where_criteria if str(c).startswith("audit_logs.id >")), None
            )
            cursor = cursor_clause.right.value if cursor_clause is not None else None
            assert statement.compare(
                audit_repair._pending_rows_stmt(
                    cursor=cursor, batch_size=statement._limit_clause.value
                )
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["55P03", "57014", "XX000"])
async def test_repair_database_timeout_rolls_back_with_fixed_result(db_session, monkeypatch, code):
    from sqlalchemy.exc import DBAPIError

    from app.services.audit_repair import AuditRepairError, repair_audit_batch

    await seed_legacy(db_session, uuid.UUID(int=5))

    class Failure(Exception):
        sqlstate = code

    async def fail(*args, **kwargs):
        raise DBAPIError("PATIENT_PHI_SENTINEL", {}, Failure("PATIENT_PHI_SENTINEL"))

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "execute", fail)
        if code in ("55P03", "57014"):
            result = await repair_audit_batch(db_session)
            assert result.busy and result.processed == 0 and not result.complete
        else:
            with pytest.raises(AuditRepairError, match="^audit_repair_failed$"):
                await repair_audit_batch(db_session)
    assert not db_session.in_transaction()
    assert (await repair_audit_batch(db_session)).processed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"processed": True},
        {"cursor": "PATIENT_PHI_SENTINEL"},
        {"complete": "true"},
        {"extra": "PATIENT_PHI_SENTINEL"},
    ],
)
async def test_malformed_checkpoint_is_never_treated_as_completion(db_session, change):
    from app.services.audit_repair import AuditRepairError, audit_repair_status, repair_audit_batch

    state = {"version": 1, "cursor": None, "processed": 0, "complete": False, **change}
    db_session.add(InstanceSetting(key="audit_text_repair_v1", value=state))
    await db_session.commit()
    with pytest.raises(AuditRepairError, match="^audit_repair_failed$"):
        await repair_audit_batch(db_session)
    with pytest.raises(AuditRepairError, match="^audit_repair_failed$"):
        await audit_repair_status(db_session)
    assert (await db_session.get(InstanceSetting, "audit_text_repair_v1")).value == state


@pytest.mark.asyncio
async def test_existing_and_extracted_evidence_union_cannot_silently_truncate(db_session):
    from app.services.audit_repair import AuditRepairError, repair_audit_batch

    existing = [str(uuid.UUID(int=n)) for n in range(19)]
    row_id = await seed_legacy(db_session, uuid.UUID(int=100), evidence_ids=existing)
    with pytest.raises(AuditRepairError, match="^audit_repair_failed$"):
        await repair_audit_batch(db_session)
    row = await db_session.get(AuditLog, row_id)
    assert row.evidence_ids == existing and row.format_version == 0
    assert row.reason == f"PATIENT_PHI_SENTINEL thyroid.pdf link={LINK}"


@pytest.mark.asyncio
async def test_actual_repair_removes_pending_index_entries_and_completion_work(
    db_session, record_property
):
    from app.services.audit_repair import (
        _pending_exists_stmt,
        _pending_rows_stmt,
        repair_audit_batch,
    )

    for n in (1, 2, 3):
        await seed_legacy(db_session, uuid.UUID(int=n))
    assert (await repair_audit_batch(db_session)).processed == 3
    assert (await repair_audit_batch(db_session)).complete
    connection = await db_session.connection()
    raw = (await connection.get_raw_connection()).driver_connection
    measurements = []
    for statement in (_pending_exists_stmt(), _pending_rows_stmt(cursor=None, batch_size=500)):
        sql = str(
            statement.compile(db_session.bind.sync_engine, compile_kwargs={"literal_binds": True})
        )
        plan = (await connection.execute(sa.text("EXPLAIN QUERY PLAN " + sql))).all()
        scans = [row[3] for row in plan if "audit_logs" in row[3]]
        assert scans and all("ix_audit_logs_pending_id" in detail for detail in scans)
        steps = 0

        def progress():
            nonlocal steps
            steps += 1
            return int(steps > 580)

        await raw.set_progress_handler(progress, 1)
        try:
            rows = (await connection.execute(statement)).all()
        finally:
            await raw.set_progress_handler(None, 0)
        assert steps <= 580
        assert rows == [(False,)] or rows == []
        measurements.append(steps)
    record_property("empty_completion_vm_steps", measurements)
