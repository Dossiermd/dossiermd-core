"""Shared operational entry points use real committed repair results, never values."""

import json
import uuid
from contextlib import nullcontext

import pytest
from sqlalchemy import delete, select

from app import cli, db
from app.models.audit import AuditAction, AuditLog
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import Measurement
from app.services import measurement as measurement_module
from app.services import measurement_canonical_repair as repair
from app.worker import main as worker
from tests.restore_helpers import restore_in_scope
from tests.test_measurement_canonical_repair import seed_legacy, state_for
from tests.test_measurement_validation import _ctx

RESULT_KEYS = {
    "family",
    "phase",
    "registry_version",
    "processed",
    "ready",
    "unconvertible",
    "custom",
    "pending_rows",
    "pending_chunks",
    "busy",
}


def test_canonical_cli_defaults_and_bounds():
    parser = cli.build_parser()
    args = parser.parse_args(["backfill-measurement-canonical"])
    assert args.family is None and args.batch_size == 500
    fid = uuid.uuid4()
    args = parser.parse_args(
        [
            "backfill-measurement-canonical",
            "--family",
            str(fid),
            "--batch-size",
            "1",
        ]
    )
    assert args.family == fid and args.batch_size == 1
    for bad in ("0", "501", "-1", "garbage"):
        with pytest.raises(SystemExit):
            parser.parse_args(["backfill-measurement-canonical", "--batch-size", bad])
    with pytest.raises(SystemExit):
        parser.parse_args(["backfill-measurement-canonical", "--family", "not-a-uuid"])


@pytest.mark.parametrize(
    ("phase", "busy", "pending_rows", "pending_chunks", "exit_code"),
    [
        ("complete", False, 0, 0, 0),
        ("paused", False, 1, 0, 1),
        ("complete", True, 0, 0, 1),
        ("pending", False, 0, 0, 1),
        ("complete", False, 1, 0, 1),
        ("complete", False, 0, 1, 1),
    ],
    ids=["complete", "paused", "busy", "pending", "pending-rows", "pending-chunks"],
)
def test_canonical_main_exit_status_preserves_json(
    monkeypatch, capsys, phase, busy, pending_rows, pending_chunks, exit_code
):
    fid = uuid.uuid4()
    result = {
        "family": str(fid),
        "phase": phase,
        "registry_version": 1,
        "processed": 2,
        "ready": 2,
        "unconvertible": 0,
        "custom": 0,
        "pending_rows": pending_rows,
        "pending_chunks": pending_chunks,
        "busy": busy,
    }

    async def outcome(session, family_id, principal, *, batch_size, resume_paused):
        return result

    # Exercise the real parser, handler, JSON emitter and main() dispatch; only
    # the runner's committed status is supplied at this CLI boundary.
    monkeypatch.setattr(cli, "SessionLocal", lambda: nullcontext())
    monkeypatch.setattr(repair, "backfill_measurement_canonical", outcome)
    args = ["backfill-measurement-canonical", "--family", str(fid)]
    if exit_code:
        with pytest.raises(SystemExit) as exc:
            cli.main(args)
        assert exc.value.code == exit_code
    else:
        assert cli.main(args) is None
    output = capsys.readouterr()
    assert output.out == json.dumps({"families": 1, "results": [result]}, indent=2) + "\n"
    assert output.err == ""


async def test_worker_enqueue_is_repeatable_and_single_flight():
    class Queue:
        def __init__(self):
            self.calls = []

        async def enqueue_job(self, name, **kwargs):
            self.calls.append((name, kwargs))

    queue = Queue()
    await worker.enqueue_measurement_canonical_backfill({"redis": queue})
    await worker.enqueue_measurement_canonical_backfill({"redis": queue})
    assert (
        queue.calls
        == [("measurement_canonical_backfill", {"_job_id": "repair:measurement_canonical_v1"})] * 2
    )
    fn = next(
        fn
        for fn in worker.WorkerSettings.functions
        if getattr(fn, "name", None) == "measurement_canonical_backfill"
    )
    assert fn.keep_result_s == 0
    assert any(
        job.name.endswith("enqueue_measurement_canonical_backfill") and job.minute == 17
        for job in worker.WorkerSettings.cron_jobs
    )


async def legacy_families(client):
    families = []
    for kind in ("good", "corrupt", "unsupported", "good"):
        _, family, member = await _ctx(client, f"runner-{uuid.uuid4().hex}@example.com")
        fid, mid = uuid.UUID(family), uuid.UUID(member)
        ids = await seed_legacy(fid, mid, 2, unit="cups" if kind == "unsupported" else "mg/dL")
        async with db.SessionLocal() as s:
            s.add(
                ClinicalDataRepairState(
                    family_id=fid, repair_key="sleep_semantics_v1", phase="rows", processed_count=7
                )
            )
            if kind == "corrupt":
                (await s.get(Measurement, ids[0])).value_ciphertext = b"unreadable"
            await s.commit()
        families.append((fid, kind))
    return families


@pytest.mark.parametrize("entry", ["worker", "cli"])
async def test_operational_scan_isolates_families_and_stops_retrying_terminal_data(
    client,
    monkeypatch,
    capsys,
    entry,
):
    families = await legacy_families(client)
    pages = []
    real_candidates = repair.canonical_repair_candidates

    async def small_pages(s, *, after=None, limit=50):
        pages.append((after, limit))
        return await real_candidates(s, after=after, limit=2)

    monkeypatch.setattr(repair, "canonical_repair_candidates", small_pages)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    published = []

    async def publish(_redis, fid, topic):
        # The notification must see committed complete state in an independent session.
        async with db.SessionLocal() as s:
            state = await state_for(s, fid)
            assert state.phase == "complete"
        published.append((fid, topic))

    monkeypatch.setattr(worker, "publish_change", publish)
    if entry == "worker":
        assert await worker.measurement_canonical_backfill({}) == 6
        assert set(published) == {
            (fid, "measurements") for fid, kind in families if kind != "corrupt"
        }
    else:
        with pytest.raises(SystemExit) as exc:
            await cli._backfill_measurement_canonical(
                cli.build_parser().parse_args(
                    [
                        "backfill-measurement-canonical",
                        "--batch-size",
                        "1",
                    ]
                )
            )
        assert exc.value.code == 1
        output = json.loads(capsys.readouterr().out)
        assert output["families"] == 4
        assert {r["family"] for r in output["results"]} == {str(fid) for fid, _ in families}
        for result in output["results"]:
            assert set(result) == RESULT_KEYS
            assert result["registry_version"] == 1
            kind = dict((str(fid), kind) for fid, kind in families)[result["family"]]
            assert result["phase"] == ("paused" if kind == "corrupt" else "complete")
            assert result["processed"] == (0 if kind == "corrupt" else 2)
            assert result["ready"] == (2 if kind == "good" else 0)
            assert result["unconvertible"] == (2 if kind == "unsupported" else 0)
            assert result["custom"] == result["pending_chunks"] == 0
            assert result["pending_rows"] == (2 if kind == "corrupt" else 0)
            assert result["busy"] is False
    ordered = sorted(fid for fid, _ in families)
    assert pages == [(None, 50), (ordered[1], 50), (ordered[3], 50)]
    async with db.SessionLocal() as s:
        audits = len(
            list(
                await s.scalars(
                    select(AuditLog.id).where(AuditLog.action == AuditAction.key_unwrap)
                )
            )
        )
        for fid, kind in families:
            state = await state_for(s, fid)
            assert state.phase == ("paused" if kind == "corrupt" else "complete")
            assert state.processed_count == (0 if kind == "corrupt" else 2)
            assert state.unconvertible_count == (2 if kind == "unsupported" else 0)
            sleep = await state_for(s, fid, "sleep_semantics_v1")
            assert sleep.phase == "rows" and sleep.processed_count == 7
        assert await repair.canonical_repair_candidates(s) == []
    if entry == "worker":
        assert await worker.measurement_canonical_backfill({}) == 0
    else:
        await cli._backfill_measurement_canonical(
            cli.build_parser().parse_args(["backfill-measurement-canonical"])
        )
        assert json.loads(capsys.readouterr().out) == {"families": 0, "results": []}
    async with db.SessionLocal() as s:
        assert (
            len(
                list(
                    await s.scalars(
                        select(AuditLog.id).where(AuditLog.action == AuditAction.key_unwrap)
                    )
                )
            )
            == audits
        )


async def test_explicit_cli_retries_paused_once_without_resetting_counts(
    client, monkeypatch, capsys
):
    families = await legacy_families(client)
    fid = families[1][0]
    async with db.SessionLocal() as s:
        s.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key=repair.REPAIR_KEY,
                phase="paused",
                registry_version=1,
                processed_count=9,
                ready_count=9,
            )
        )
        await s.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    with pytest.raises(SystemExit) as exc:
        await cli._backfill_measurement_canonical(
            cli.build_parser().parse_args(
                [
                    "backfill-measurement-canonical",
                    "--family",
                    str(fid),
                    "--batch-size",
                    "1",
                ]
            )
        )
    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)["results"][0]
    assert result["phase"] == "paused" and result["processed"] == 9
    assert result["pending_rows"] == 2 and not result["busy"]


@pytest.mark.parametrize("kind", ["missing", "keyless", "family-erasing", "member-erasing"])
async def test_runner_does_not_provision_or_checkpoint_ineligible_families(client, kind):
    _, family, member = await _ctx(client, f"ineligible-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        if kind == "missing":
            fid = uuid.uuid4()
        elif kind == "keyless":
            await s.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        else:
            obj = await s.get(
                Family if kind == "family-erasing" else FamilyMember,
                fid if kind == "family-erasing" else uuid.UUID(member),
            )
            from tests.test_measurement_canonical_repair import AT

            obj.erasure_requested_at = AT
        await s.commit()
    async with db.SessionLocal() as s:
        result = await repair.backfill_measurement_canonical(s, fid, repair.REPAIR_PRINCIPAL)
        assert result["phase"] == "pending" and result["processed"] == 0
        assert not s.in_transaction()
    async with db.SessionLocal() as s:
        assert await state_for(s, fid) is None
        if kind in ("missing", "keyless"):
            assert await s.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid)) is None


async def test_runner_final_scan_revisits_late_lower_uuid(client, monkeypatch):
    _, family, member = await _ctx(client, f"late-{uuid.uuid4().hex}@example.com")
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, ids=[uuid.UUID(int=2)])
    real = measurement_module.backfill_rollups
    injected = False

    async def late(*args, **kwargs):
        nonlocal injected
        result = await real(*args, **kwargs)
        if not injected:
            injected = True
            await seed_legacy(fid, mid, ids=[uuid.UUID(int=1)])
        return result

    monkeypatch.setattr(repair, "backfill_rollups", late, raising=False)
    async with db.SessionLocal() as s:
        result = await repair.backfill_measurement_canonical(
            s, fid, repair.REPAIR_PRINCIPAL, batch_size=1
        )
    assert result["phase"] == "complete" and result["processed"] == 2
    async with db.SessionLocal() as s:
        assert (await measurement_module.rollup_coverage(s, fid))["complete"]


def test_cli_failure_contains_exception_text(monkeypatch, capsys):
    async def fail(_args):
        raise RuntimeError("PHI SQL bind value secret")

    monkeypatch.setattr(cli, "_backfill_measurement_canonical", fail, raising=False)
    with pytest.raises(SystemExit) as exc:
        cli.main(["backfill-measurement-canonical"])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "error: measurement canonical backfill failed\n"


async def test_portable_import_rediscovers_completed_checkpoint(client):
    from tests.test_pg_measurement_canonical_repair import (
        assert_portable_import_rediscovers_completed_checkpoint,
    )

    await assert_portable_import_rediscovers_completed_checkpoint(client)


@pytest.mark.parametrize("kind", ["zip", "json"])
@pytest.mark.usefixtures("host_restore_runner")
async def test_restore_takes_family_lock_before_erasure_guard(client, monkeypatch, kind):
    from app.backup import archive
    from tests.test_scaling_backup import _ctx as backup_ctx

    _, family, _, code = await backup_ctx(client, f"lock-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as s:
        if kind == "zip":
            spool, _ = await archive.create_backup_archive(
                s, uuid.UUID(family), repair.REPAIR_PRINCIPAL
            )
            blob = spool.read()
            spool.close()
        else:
            blob = json.dumps(
                await archive.create_backup(s, uuid.UUID(family), repair.REPAIR_PRINCIPAL)
            ).encode()
        await s.commit()
    locked, guards = [], []
    real_lock = repair.acquire_family_crypto_lock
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
            await restore_in_scope(
                archive.restore_backup_archive, s, blob, code, repair.REPAIR_PRINCIPAL
            )
        await s.rollback()
    assert guards == [False, True]  # Pre-KDF read, then mandatory locked apply recheck.


async def test_repair_action_uses_standard_audit_retention(client):
    from app.audit.log import record_audit
    from app.models.audit import RETENTION_STANDARD

    async with db.SessionLocal() as s:
        await record_audit(
            s,
            actor_type=repair.REPAIR_PRINCIPAL.actor_type,
            actor_id=repair.REPAIR_PRINCIPAL.actor_id,
            action=AuditAction.measurement_canonical_repair,
            reason="integrity failure",
        )
        await s.commit()
        row = await s.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.measurement_canonical_repair)
        )
        assert row.retention_class == RETENTION_STANDARD


async def test_routine_rollup_sweep_contains_exception_text(client, monkeypatch, caplog):
    _, family, member = await _ctx(client, f"sweep-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1)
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


async def test_worker_isolates_unexpected_family_failure(client, monkeypatch, caplog):
    families = await legacy_families(client)
    real = repair.backfill_measurement_canonical

    async def fail_one(s, fid, *args, **kwargs):
        if fid == families[0][0]:
            raise RuntimeError("PHI SQL parameters secret")
        return await real(s, fid, *args, **kwargs)

    monkeypatch.setattr(repair, "backfill_measurement_canonical", fail_one)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.measurement_canonical_backfill({}) == 4
    assert str(families[0][0]) in caplog.text
    assert "PHI SQL parameters secret" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


async def test_runner_rediscovers_when_checkpoint_disappears_before_completion(client, monkeypatch):
    _, family, member = await _ctx(client, f"checkpoint-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1)
    real = repair.backfill_rollups
    dropped = False

    async def drop_checkpoint(*args, **kwargs):
        nonlocal dropped
        result = await real(*args, **kwargs)
        if not dropped:
            dropped = True
            async with db.SessionLocal() as s:
                await s.execute(
                    delete(ClinicalDataRepairState).where(
                        ClinicalDataRepairState.family_id == fid,
                        ClinicalDataRepairState.repair_key == repair.REPAIR_KEY,
                    )
                )
                await s.commit()
        return result

    monkeypatch.setattr(repair, "backfill_rollups", drop_checkpoint)
    async with db.SessionLocal() as s:
        result = await repair.backfill_measurement_canonical(s, fid, repair.REPAIR_PRINCIPAL)
    assert result["phase"] == "complete" and result["pending_rows"] == 0


async def test_worker_does_not_subtract_progress_erased_after_discovery(client, monkeypatch):
    from app.services.erasure.sweep import sweep_family

    _, family, member = await _ctx(client, f"sweep-count-{uuid.uuid4().hex}@example.com")
    fid = uuid.UUID(family)
    await seed_legacy(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        s.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key=repair.REPAIR_KEY,
                phase="rows",
                registry_version=1,
                processed_count=9,
                ready_count=9,
            )
        )
        await s.commit()
    real = repair.backfill_measurement_canonical

    async def erase_before_run(s, family_id, *args, **kwargs):
        async with db.SessionLocal() as erasing:
            await sweep_family(erasing, family_id)
            await erasing.commit()
        return await real(s, family_id, *args, **kwargs)

    monkeypatch.setattr(repair, "backfill_measurement_canonical", erase_before_run)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.measurement_canonical_backfill({}) == 0
