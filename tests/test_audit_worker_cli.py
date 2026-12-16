"""Repair entry points share the service and bound each invocation."""

from __future__ import annotations

import json
import traceback
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app import cli
from app.worker import main as worker


def install_batches(monkeypatch, results):
    from app.services import audit_repair

    sessions = []

    @asynccontextmanager
    async def factory():
        session = object()
        sessions.append(session)
        yield session

    batch = AsyncMock(side_effect=results)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(audit_repair, "repair_audit_batch", batch)
    return batch, sessions


def test_cli_shares_service_and_stops_at_budget(monkeypatch, capsys):
    from app.services.audit_repair import AuditRepairBatch

    batch, sessions = install_batches(monkeypatch, [AuditRepairBatch(processed=500)] * 11)
    cli.main(["repair-audit-log"])
    assert batch.await_count == len(sessions) == len(set(sessions)) == 10
    assert all(call.kwargs == {"batch_size": 500} for call in batch.await_args_list)
    assert json.loads(capsys.readouterr().out) == {
        "status": "progress",
        "processed": 5000,
        "cursor": None,
        "complete": False,
        "busy": False,
    }


@pytest.mark.asyncio
async def test_worker_and_cli_share_service_and_stop_at_budget(monkeypatch):
    from app.services.audit_repair import AuditRepairBatch

    batch, sessions = install_batches(monkeypatch, [AuditRepairBatch(processed=500)] * 11)
    assert await worker.repair_audit_log_job({}) == 5000
    assert batch.await_count == len(sessions) == len(set(sessions)) == 10
    assert all(call.kwargs == {"batch_size": 500} for call in batch.await_args_list)


@pytest.mark.parametrize("kind,code", [("busy", 2), ("failed", 1), ("complete", 0)])
def test_cli_stops_on_busy_error_or_complete(monkeypatch, capsys, kind, code):
    from app.services.audit_repair import AuditRepairBatch, AuditRepairError

    result = {
        "busy": AuditRepairBatch(busy=True),
        "failed": AuditRepairError("PATIENT_PHI_SENTINEL"),
        "complete": AuditRepairBatch(complete=True),
    }[kind]
    batch, sessions = install_batches(monkeypatch, [result, AssertionError("eleventh")])
    if code:
        with pytest.raises(SystemExit) as caught:
            cli.main(["repair-audit-log"])
        assert caught.value.code == code
    else:
        cli.main(["repair-audit-log"])
    output = capsys.readouterr()
    assert "PATIENT_PHI_SENTINEL" not in output.out + output.err
    assert json.loads(output.out)["status"] == kind
    assert batch.await_count == len(sessions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["busy", "failed", "complete"])
async def test_worker_stops_on_busy_error_or_complete(monkeypatch, caplog, kind):
    from app.services.audit_repair import AuditRepairBatch, AuditRepairError

    result = {
        "busy": AuditRepairBatch(busy=True),
        "failed": AuditRepairError("PATIENT_PHI_SENTINEL"),
        "complete": AuditRepairBatch(complete=True),
    }[kind]
    batch, sessions = install_batches(monkeypatch, [result, AssertionError("extra")])
    assert await worker.repair_audit_log_job({}) == 0
    assert batch.await_count == len(sessions) == 1
    assert "PATIENT_PHI_SENTINEL" not in caplog.text


def test_cli_status_is_read_only_and_failure_is_fixed(monkeypatch, capsys):
    from app.services import audit_repair

    batch, sessions = install_batches(monkeypatch, [])
    state = {"version": 1, "cursor": None, "processed": 3, "complete": True, "pending": True}
    status = AsyncMock(return_value=state)
    monkeypatch.setattr(audit_repair, "audit_repair_status", status)
    cli.main(["repair-audit-log", "--status"])
    assert json.loads(capsys.readouterr().out) == state
    batch.assert_not_awaited()
    assert len(sessions) == 1
    status.side_effect = RuntimeError("PATIENT_PHI_SENTINEL")
    with pytest.raises(SystemExit) as caught:
        cli.main(["repair-audit-log", "--status"])
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["status"] == "failed"
    assert "PATIENT_PHI_SENTINEL" not in output.out + output.err + "".join(
        traceback.format_exception(caught.value)
    )


@pytest.mark.parametrize(
    "option,value",
    [
        ("--batch-size", "0"),
        ("--batch-size", "501"),
        ("--max-batches", "0"),
        ("--max-batches", "11"),
    ],
)
def test_cli_rejects_invalid_budgets_before_opening_session(monkeypatch, option, value):
    batch, sessions = install_batches(monkeypatch, [])
    with pytest.raises(SystemExit) as caught:
        cli.main(["repair-audit-log", option, value])
    assert caught.value.code == 2
    assert sessions == []
    batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_cron_rediscover_completed_repairs_and_deduplicate(monkeypatch):
    redis = AsyncMock()

    # Discovery must not read a stale completed singleton or any audit text.
    def no_database():
        raise AssertionError("discovery must enqueue without consulting completion")

    class NoSession:
        """Startup's recovery and authority-repair gates open a session; they have nothing to read."""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("app.db.SessionLocal", NoSession)
    monkeypatch.setattr("app.services.erasure.restore.assert_restore_ready", AsyncMock())
    monkeypatch.setattr(
        "app.services.authority_repair.assert_authority_repairs_complete", AsyncMock()
    )
    # The erasure-ledger startup gate reads the ledger; it is covered by its own suite.
    monkeypatch.setattr(
        "app.services.erasure.ledger.startup_ledger_verdict", AsyncMock(return_value="complete")
    )
    # The extension-table guard reads the instance settings; tests/test_extension_guard.py covers it.
    monkeypatch.setattr("app.services.extension_guard.startup_guard", AsyncMock())
    monkeypatch.setattr(worker, "SessionLocal", no_database)
    monkeypatch.setattr(worker, "enqueue_private_reminder_title_backfill", AsyncMock())
    monkeypatch.setattr(worker, "enqueue_measurement_canonical_backfill", AsyncMock())
    for other in (
        "enqueue_condition_catalog_repair",
        "enqueue_sleep_semantics_backfill",
        "enqueue_icd10_first_import",
    ):
        monkeypatch.setattr(worker, other, AsyncMock())
    await worker.on_startup({"redis": redis})
    cron = next(
        c for c in worker.WorkerSettings.cron_jobs if c.coroutine.__name__ == "enqueue_audit_repair"
    )
    assert cron.minute == set(range(0, 60, 5))
    await cron.coroutine({"redis": redis})
    assert redis.enqueue_job.await_count == 2
    for call in redis.enqueue_job.await_args_list:
        assert call.args == ("repair_audit_log_job",)
        assert call.kwargs == {"_job_id": "repair:audit_text_repair_v1"}
    registered = next(
        fn
        for fn in worker.WorkerSettings.functions
        if getattr(fn, "name", None) == "repair_audit_log_job"
    )
    assert registered.keep_result_s == 0
