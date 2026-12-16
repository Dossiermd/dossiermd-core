import argparse
import json
import uuid

import pytest
from sqlalchemy import select

from app import cli, db
from app.cli import build_parser
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.sleep import SleepEntry
from app.worker import main as worker
from app.worker.main import WorkerSettings, enqueue_sleep_semantics_backfill
from tests.test_sleep import _ctx
from tests.test_sleep_semantics_repair import seed_legacy


def test_sleep_parser_defaults_and_bounds():
    p = build_parser()
    args = p.parse_args(["backfill-sleep-semantics"])
    assert args.family is None and args.batch_size == 500
    for bad in ("0", "501", "-1"):
        with pytest.raises(SystemExit):
            p.parse_args(["backfill-sleep-semantics", "--batch-size", bad])
    with pytest.raises(SystemExit):
        p.parse_args(["backfill-sleep-semantics", "--family", "invalid"])


async def test_sleep_registration_uses_its_own_job_id():
    class Queue:
        def __init__(self):
            self.calls = []

        async def enqueue_job(self, name, **kwargs):
            self.calls.append((name, kwargs))

    q = Queue()
    for _ in range(2):
        await enqueue_sleep_semantics_backfill({"redis": q})
    assert q.calls == [("sleep_semantics_backfill", {"_job_id": "repair:sleep_semantics_v1"})] * 2
    assert any(
        getattr(f, "name", None) == "sleep_semantics_backfill" for f in WorkerSettings.functions
    )
    assert any(c.minute == 23 for c in WorkerSettings.cron_jobs)


async def test_worker_isolates_corrupt_family_publishes_only_committed_work_and_cli_retries(
    client, monkeypatch, capsys
):
    families = []
    for i in range(3):
        _, family, member = await _ctx(client, f"sleep-worker-{i}@example.com")
        fid = uuid.UUID(family)
        ids = await seed_legacy(fid, uuid.UUID(member), 1)
        families.append((fid, ids))
    async with db.SessionLocal() as s:
        (await s.get(SleepEntry, families[1][1][0])).payload_ciphertext = b"broken"
        await s.commit()
    published = []

    async def publish(redis, fid, topic):
        async with db.SessionLocal() as s:
            st = await s.scalar(
                select(ClinicalDataRepairState).where(
                    ClinicalDataRepairState.family_id == fid,
                    ClinicalDataRepairState.repair_key == "sleep_semantics_v1",
                )
            )
            assert st.processed_count == 1 and st.phase == "complete"
        published.append((fid, topic))

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker, "publish_change", publish)
    assert await worker.sleep_semantics_backfill({"redis": object()}) == 2
    assert set(published) == {(families[i][0], "sleep") for i in (0, 2)}
    assert await worker.sleep_semantics_backfill({"redis": object()}) == 0
    args = argparse.Namespace(family=families[0][0], batch_size=1)
    await cli._backfill_sleep_semantics(args)
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "family": str(families[0][0]),
        "phase": "complete",
        "version": 1,
        "processed": 1,
        "busy": False,
    }

    # An explicit family command retries a paused family after its ciphertext is fixed.
    from app.security.boundary import open_family_cipher
    from app.services.sleep_semantics_repair import REPAIR_PRINCIPAL

    fid, entry_ids = families[1]
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="fix CLI fixture") as cipher:
            row = await s.get(SleepEntry, entry_ids[0])
            row.payload_ciphertext = cipher.encrypt_str(
                '{"duration_min":480}', context=row.aad_context("payload_ciphertext")
            )
        await s.commit()
    await cli._backfill_sleep_semantics(argparse.Namespace(family=fid, batch_size=1))
    retried = json.loads(capsys.readouterr().out)
    assert retried["phase"] == "complete" and retried["processed"] == 1
