"""The rollup sweep, archive import and restore keep their locks and never log values."""

import json
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.security.locks import acquire_family_crypto_lock
from app.services import measurement as measurement_module
from app.worker import main as worker
from tests.measurement_helpers import ROLLUP_PRINCIPAL, seed_readings
from tests.restore_helpers import restore_in_scope
from tests.test_measurement_validation import _ctx


async def test_portable_import_requeues_the_rollups(client):
    from tests.test_pg_measurement_rollups import assert_portable_import_requeues_the_rollups

    await assert_portable_import_requeues_the_rollups(client)


@pytest.mark.parametrize("kind", ["zip", "json"])
@pytest.mark.usefixtures("host_restore_runner")
async def test_restore_takes_family_lock_before_erasure_guard(client, monkeypatch, kind):
    from app.backup import archive
    from tests.test_scaling_backup import _ctx as backup_ctx

    _, family, _, code = await backup_ctx(client, f"lock-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as s:
        if kind == "zip":
            spool, _ = await archive.create_backup_archive(s, uuid.UUID(family), ROLLUP_PRINCIPAL)
            blob = spool.read()
            spool.close()
        else:
            blob = json.dumps(
                await archive.create_backup(s, uuid.UUID(family), ROLLUP_PRINCIPAL)
            ).encode()
        await s.commit()
    locked, guards = [], []
    real_lock = acquire_family_crypto_lock
    real_guard = archive.assert_not_erased

    async def lock(s, fid, *, blocking):
        assert blocking is True
        result = await real_lock(s, fid, blocking=blocking)
        locked.append(fid)
        return result

    async def guard(s, fid):
        held = fid in s.info.get("family_crypto_locks", {})
        guards.append(held)
        assert locked == ([fid] if held else [])
        await real_guard(s, fid)

    monkeypatch.setattr(archive, "acquire_family_crypto_lock", lock, raising=False)
    monkeypatch.setattr(archive, "assert_not_erased", guard)
    async with db.SessionLocal() as s:
        with pytest.raises(ValueError, match="restore_unavailable"):
            await restore_in_scope(archive.restore_backup_archive, s, blob, code, ROLLUP_PRINCIPAL)
        await s.rollback()
    assert guards == [False, True]  # Pre-KDF read, then mandatory locked apply recheck.


async def test_rollup_failure_action_uses_standard_audit_retention(client):
    from app.audit.log import record_audit
    from app.models.audit import RETENTION_STANDARD

    async with db.SessionLocal() as s:
        await record_audit(
            s,
            actor_type=ROLLUP_PRINCIPAL.actor_type,
            actor_id=ROLLUP_PRINCIPAL.actor_id,
            action=AuditAction.measurement_canonical_repair,
            reason="integrity failure",
        )
        await s.commit()
        row = await s.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.measurement_canonical_repair)
        )
        assert row.retention_class == RETENTION_STANDARD


async def test_the_hourly_sweep_never_overlaps_itself():
    calls = []

    class Queue:
        async def enqueue_job(self, name, **kwargs):
            calls.append((name, kwargs))

    await worker.enqueue_rollup_backfill({"redis": Queue()})
    assert calls == [("rollup_backfill", {"_job_id": "rollup_backfill"})]
    functions = {getattr(f, "name", None) for f in worker.WorkerSettings.functions}
    assert "rollup_backfill" in functions
    crons = {c.name for c in worker.WorkerSettings.cron_jobs}
    assert "cron:enqueue_rollup_backfill" in crons
    assert "cron:rollup_backfill" not in crons


async def test_the_command_fails_while_a_reading_stays_unreadable(client, monkeypatch, capsys):
    from types import SimpleNamespace

    from app import cli
    from app.models.measurement import Measurement

    _, family, member = await _ctx(client, f"cli-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_readings(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        await measurement_module.mark_rollups_stale(s, fid)
        row = await s.scalar(select(Measurement).where(Measurement.family_id == fid))
        good, row.value_ciphertext = row.value_ciphertext, b"broken"
        reading = row.id
        await s.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = SimpleNamespace(family=family, since=None, pace_ms=0, max_families=None)
    for _ in range(2):
        with pytest.raises(SystemExit) as stopped:
            await cli._backfill_rollups(args)
        assert stopped.value.code == 1
        assert json.loads(capsys.readouterr().out)["results"][0]["complete"] is False
    async with db.SessionLocal() as s:
        (await s.get(Measurement, reading)).value_ciphertext = good
        await s.commit()
    await cli._backfill_rollups(args)
    assert json.loads(capsys.readouterr().out)["results"][0]["complete"] is True


async def test_routine_rollup_sweep_contains_exception_text(client, monkeypatch, caplog):
    _, family, member = await _ctx(client, f"sweep-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_readings(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        await measurement_module.mark_rollups_stale(s, fid)
        await s.commit()

    async def fail(*args, **kwargs):
        raise RuntimeError("PHI SQL parameters secret")

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker.get_settings(), "rollup_backfill", "on")
    monkeypatch.setattr(worker, "backfill_rollups", fail)
    assert await worker.rollup_backfill({}) == 0
    assert str(fid) in caplog.text
    assert "PHI SQL parameters secret" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
