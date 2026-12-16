"""Real PostgreSQL proofs for canonical repair and rollup ownership (scratch DB only)."""

import asyncio
import datetime
import io
import json
import os
import uuid
import zipfile
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import undefer

from app import db
from app.audit.log import AUDIT_FIXED_REASON
from app.backup import archive as backup_module
from app.backup.limits import BackupValidationError
from app.export import portable as portable_module
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family_key import FamilyKey
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementRollupState,
    MetricType,
    ObservationSource,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rotation import rotate_family_dek
from app.services import measurement as measurement_module
from app.services import measurement as svc
from app.services import measurement_canonical_repair as repair_module
from app.services import measurement_compaction as compaction_module
from app.services.erasure.sweep import sweep_family, sweep_person_rows
from app.services.measurement import (
    backfill_rollups,
    mark_rollups_stale,
    rollup_coverage,
    update_measurement_value,
)
from app.services.measurement_canonical_repair import (
    REPAIR_KEY,
    REPAIR_PRINCIPAL,
    backfill_measurement_canonical,
    canonical_repair_counts,
    repair_measurement_canonical_batch,
)
from app.services.measurement_compaction import compact_family
from app.tasks import InlineDispatcher
from tests.quota_cases import family_owner
from tests.restore_helpers import restore_in_scope
from tests.test_measurement_canonical_repair import seed_legacy, state_for
from tests.test_pg_compaction import _auth, _ctx, _now, _unique_email
from tests.test_rollup_coverage import _assert_daily_rebuild_interleaving, _dated_readings
from tests.test_scaling_backup import _ctx as _backup_ctx

pytestmark = [
    pytest.mark.pg,
    pytest.mark.skipif(
        not os.environ.get("DM_TEST_DATABASE_URL"),
        reason="requires DM_TEST_DATABASE_URL scratch PostgreSQL",
    ),
]


@pytest.mark.pg_race
async def test_cross_mirrored_writes_lock_families_in_order(pg_client, monkeypatch):
    from app.models.family import FamilyMember, Membership, Role
    from app.services.inbound_mail import retention

    x_token, a, x_a = await _ctx(pg_client, _unique_email("mirror-x"))
    y_token, b, y_b = await _ctx(pg_client, _unique_email("mirror-y"))
    async with db.SessionLocal() as s:
        x = await s.get(FamilyMember, uuid.UUID(x_a))
        y = await s.get(FamilyMember, uuid.UUID(y_b))
        x_b = FamilyMember(
            id=uuid.uuid4(),
            family_id=uuid.UUID(b),
            user_id=x.user_id,
            display_name="X",
            is_self=True,
        )
        y_a = FamilyMember(
            id=uuid.uuid4(),
            family_id=uuid.UUID(a),
            user_id=y.user_id,
            display_name="Y",
            is_self=True,
        )
        s.add_all(
            [
                x_b,
                y_a,
                Membership(family_id=uuid.UUID(b), user_id=x.user_id, role=Role.member),
                Membership(family_id=uuid.UUID(a), user_id=y.user_id, role=Role.member),
            ]
        )
        await s.commit()
    # Holder writes the larger id, watchdog writes the smaller id. On the old
    # primary-first path they own opposite locks before either can finish mirroring.
    if uuid.UUID(a) > uuid.UUID(b):
        holder_args, waiter_args = (x_token, a, x_a), (y_token, b, y_b)
    else:
        holder_args, waiter_args = (y_token, b, y_b), (x_token, a, x_a)
    entered, release = asyncio.Event(), asyncio.Event()
    pids, acquisitions = {}, {}
    original = svc._locked_rollup_state
    original_crypto_lock = retention.acquire_family_crypto_lock
    holder_session = None

    async def observe_crypto_locks(session, family_id, **kwargs):
        nonlocal holder_session
        if holder_session is None:
            holder_session = session
        name = "holder" if session is holder_session else "waiter"
        pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
        return await original_crypto_lock(session, family_id, **kwargs)

    async def observe_lock(session, fid):
        name = "holder" if session is holder_session else "waiter"
        state = await original(session, fid)
        acquisitions.setdefault(name, []).append(fid)
        if name == "holder" and len(acquisitions[name]) == 1:
            entered.set()
            await asyncio.wait_for(release.wait(), 20)
        return state

    monkeypatch.setattr(svc, "_locked_rollup_state", observe_lock)
    # The writer freezes the full crypto set before reaching either rollup row. Observe
    # the actual waiting connection there, while still checking both rollup orders.
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", observe_crypto_locks)

    async def write(args):
        token, family, member = args
        return await pg_client.post(
            f"/families/{family}/measurements",
            headers=_auth(token),
            json={"member_id": member, "metric_type": "heart_rate", "unit": "bpm", "value": 61},
        )

    holder = asyncio.create_task(write(holder_args))
    waiter = None
    try:
        # Stage the holder before starting the watchdog, independent of KDF/runtime speed.
        await asyncio.wait_for(entered.wait(), 20)
        waiter = asyncio.create_task(write(waiter_args))
        async with asyncio.timeout(15), db.SessionLocal() as observer:
            while True:
                assert not holder.done() and not waiter.done()
                if "waiter" in pids:
                    blockers = await observer.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": pids["waiter"]}
                    )
                    if pids["holder"] in blockers:
                        break
                await asyncio.sleep(0.01)
            release.set()  # only an observed PostgreSQL blocking edge releases the holder
            responses = await asyncio.gather(holder, waiter)
        assert [r.status_code for r in responses] == [201, 201]
        expected = sorted([uuid.UUID(a), uuid.UUID(b)])
        assert [list(dict.fromkeys(acquisitions[name])) for name in ("holder", "waiter")] == [
            expected,
            expected,
        ]
        async with db.SessionLocal() as s:
            rows = list(
                (
                    await s.scalars(select(Measurement).where(Measurement.family_id.in_(expected)))
                ).all()
            )
            assert len(rows) == 4 and sum(m.origin_id is not None for m in rows) == 2
            for fid in expected:
                assert (await svc.rollup_coverage(s, fid))["complete"] is True
    finally:
        release.set()
        tasks = [task for task in (holder, waiter) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def live_window(client, monkeypatch, *, missing_state=False):
    _, family, _ = await _dated_readings(
        client, f"pg-v3-{uuid.uuid4().hex}@example.com", ("2026-01-01",)
    )
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        # Start from current v3 coverage: an unconditional stale marker would hide
        # false certification during the first window's uncommitted invalidation.
        assert (await svc.rollup_coverage(s, fid))["complete"] is True
        if missing_state:
            from sqlalchemy import delete

            from app.models.measurement import MeasurementRollupState

            await s.execute(
                delete(MeasurementRollupState).where(MeasurementRollupState.family_id == fid)
            )
        await s.commit()
    entered, release = asyncio.Event(), asyncio.Event()
    original = svc._refresh_rollups
    owner = {}

    async def hold_window(session, **kwargs):
        await original(session, **kwargs)
        owner["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        owner["role"] = await session.scalar(text("SELECT current_user"))
        entered.set()
        await asyncio.wait_for(release.wait(), 30)

    monkeypatch.setattr(svc, "_refresh_rollups", hold_window)

    async def run():
        async with db.SessionLocal() as s:
            return await svc.backfill_rollups(s, fid, REPAIR_PRINCIPAL)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 20)
        yield fid, owner
    finally:
        release.set()
        await asyncio.wait_for(task, 20)


@pytest.mark.parametrize("missing_state", [False, True], ids=["existing-state", "missing-state"])
async def test_pg_rollup_rebuilding_visible_to_same_role(pg_client, monkeypatch, missing_state):
    async with live_window(pg_client, monkeypatch, missing_state=missing_state) as (fid, owner):
        async with db.SessionLocal() as observer:
            assert await observer.scalar(text("SELECT current_user")) == owner["role"]
            assert await observer.scalar(text("SELECT pg_backend_pid()")) != owner["pid"]
            assert await svc._rollup_rebuild_active(observer, fid)
            assert not await svc._rollup_rebuild_active(observer, uuid.uuid4())
            cov = await svc.rollup_coverage(observer, fid)
            assert cov["rebuilding"] is True and cov["complete"] is False
    async with db.SessionLocal() as observer:
        cov = await svc.rollup_coverage(observer, fid)
        assert cov["rebuilding"] is False and cov["complete"] is True


async def test_pg_rollup_rebuilding_visible_to_restricted_role(pg_client, monkeypatch):
    # application_name is visible across roles without pg_read_all_stats. Exercise
    # the live-owner coverage gate from a separate, restricted observer role.
    role = "s01_rollup_" + uuid.uuid4().hex
    async with db.SessionLocal() as admin:
        capable = await admin.scalar(
            text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        )
        if not capable:
            pytest.skip("restricted observer proof requires CREATEROLE on the scratch database")
        await admin.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOINHERIT'))
        await admin.execute(text(f'GRANT "{role}" TO CURRENT_USER'))
        await admin.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
        await admin.execute(text(f'GRANT SELECT ON measurement_rollup_state TO "{role}"'))
        await admin.commit()
    try:
        async with live_window(pg_client, monkeypatch) as (fid, owner):
            async with db.SessionLocal() as observer:
                await observer.execute(text(f'SET LOCAL ROLE "{role}"'))
                assert await observer.scalar(text("SELECT current_user")) == role
                assert role != owner["role"]
                assert await observer.scalar(text("SELECT pg_backend_pid()")) != owner["pid"]
                assert not await observer.scalar(
                    text("SELECT pg_has_role(current_user, 'pg_read_all_stats', 'USAGE')")
                )
                visible = await observer.scalar(
                    text("SELECT application_name FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": owner["pid"]},
                )
                assert visible == f"dm-rollup:{fid}"
                assert await svc._rollup_rebuild_active(observer, fid) is True
                cov = await svc.rollup_coverage(observer, fid)
                assert cov["version"] == 3
                assert cov["rebuilding"] is True and cov["complete"] is False
    finally:
        async with db.SessionLocal() as admin:
            await admin.execute(text(f'REVOKE SELECT ON measurement_rollup_state FROM "{role}"'))  # noqa: S608 — generated UUID identifier
            await admin.execute(text(f'REVOKE USAGE ON SCHEMA public FROM "{role}"'))
            await admin.execute(text(f'DROP ROLE "{role}"'))
            await admin.commit()


async def test_pg_daily_read_does_not_certify_buckets_fetched_before_rebuild(
    pg_client, monkeypatch
):
    await _assert_daily_rebuild_interleaving(pg_client, monkeypatch)


async def test_repair_does_not_overwrite_committed_patient_edit(pg_client):
    token, family, member = await _ctx(pg_client, _unique_email("repair-edit"))
    fid = uuid.UUID(family)
    r = await pg_client.post(
        f"/families/{family}/measurements",
        headers=_auth(token),
        json={
            "member_id": member,
            "metric_type": "blood_glucose",
            "value": 90.091,
            "unit": "mg/dL",
            "measured_at": "2026-01-01T12:00:00Z",
        },
    )
    rid = uuid.UUID(r.json()["id"])
    async with db.SessionLocal() as setup:
        row = await setup.get(Measurement, rid)
        row.canonical_version = None
        row.canonical_status = "pending"
        row.canonical_value_ciphertext = None
        await setup.commit()
    async with db.SessionLocal() as edit, db.SessionLocal() as repair:
        await update_measurement_value(
            edit,
            family_id=fid,
            measurement_id=rid,
            updates={"value": 180.182},
            principal=Principal.worker("test-edit"),
        )
        assert await acquire_family_crypto_lock(edit, fid)  # same-session re-entry
        pid = await edit.scalar(text("SELECT pg_backend_pid()"))
        async with db.SessionLocal() as observer:
            assert await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE pid=:pid AND locktype='advisory' AND granted)"
                ),
                {"pid": pid},
            )
        result = await asyncio.wait_for(
            repair_measurement_canonical_batch(repair, fid, REPAIR_PRINCIPAL), 10
        )
        assert result.busy and result.processed == 0
        await edit.commit()
    async with db.SessionLocal() as s:
        await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
    async with db.SessionLocal() as s:
        row = await s.get(Measurement, rid)
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify") as c:
            raw = json.loads(
                c.decrypt_str(row.value_ciphertext, context=row.aad_context("value_ciphertext"))
            )
            canonical = json.loads(
                c.decrypt_str(
                    row.canonical_value_ciphertext,
                    context=row.canonical_aad_context("canonical_value_ciphertext"),
                )
            )
        assert raw["value"] == 180.182 and canonical["value"] == 10


async def _pending_family(client, n):
    _, family, member = await _ctx(client, _unique_email("repair-race"))
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), n)
    async with db.SessionLocal() as s:
        await mark_rollups_stale(s, fid)
        await s.commit()
    return fid, ids


async def _batch(fid, size=500):
    async with db.SessionLocal() as s:
        return await repair_measurement_canonical_batch(s, fid, REPAIR_PRINCIPAL, batch_size=size)


async def _assert_advisory_owner(session):
    pid = await session.scalar(text("SELECT pg_backend_pid()"))
    async with db.SessionLocal() as observer:
        assert await observer.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid "
                "AND locktype='advisory' AND granted)"
            ),
            {"pid": pid},
        )


async def _join_tasks(*tasks):
    outcomes = await asyncio.wait_for(
        asyncio.gather(
            *(task for task in tasks if task is not None),
            return_exceptions=True,
        ),
        10,
    )
    for result in outcomes:
        if isinstance(result, BaseException):
            raise result
    return outcomes


@asynccontextmanager
async def _pause_open(monkeypatch, *, owner=None):
    entered, release = asyncio.Event(), asyncio.Event()
    real = repair_module.open_family_cipher

    @asynccontextmanager
    async def paused(*args, **kwargs):
        async with real(*args, **kwargs) as c:
            await _assert_advisory_owner(args[0])
            if owner is not None:
                owner["pid"] = await args[0].scalar(text("SELECT pg_backend_pid()"))
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
            yield c

    monkeypatch.setattr(repair_module, "open_family_cipher", paused)
    try:
        yield entered, release
    finally:
        release.set()
        monkeypatch.setattr(repair_module, "open_family_cipher", real)


async def test_two_workers_commit_one_bounded_batch(pg_client, monkeypatch):
    fid, ids = await _pending_family(pg_client, 501)
    async with _pause_open(monkeypatch) as (entered, release):
        first = asyncio.create_task(_batch(fid))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            second = await asyncio.wait_for(_batch(fid), 10)
            assert second.busy and second.processed == 0
        finally:
            release.set()
            first_result = await asyncio.wait_for(first, 10)
    assert first_result.processed == 500
    async with db.SessionLocal() as s:
        state = await s.scalar(
            select(ClinicalDataRepairState).where(
                ClinicalDataRepairState.family_id == fid,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
        )
        assert state.cursor == ids[499]
        assert state.processed_count == state.ready_count == 500
        assert (await canonical_repair_counts(s, fid))["pending_rows"] == 1


async def test_resume_after_post_commit_worker_failure(pg_client):
    fid, ids = await _pending_family(pg_client, 501)

    async def interrupted_worker():
        result = await _batch(fid)
        assert result.processed == 500
        raise RuntimeError("injected post-commit crash")

    with pytest.raises(RuntimeError, match="post-commit"):
        await interrupted_worker()
    async with db.SessionLocal() as s:
        before = (await s.get(Measurement, ids[0])).canonical_value_ciphertext
        state = await s.scalar(
            select(ClinicalDataRepairState).where(
                ClinicalDataRepairState.family_id == fid,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
        )
        assert state.cursor == ids[499] and state.processed_count == 500
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete"
        assert result["processed"] == result["ready"] == 501
    async with db.SessionLocal() as s:
        assert (await s.get(Measurement, ids[0])).canonical_value_ciphertext == before
        cov = await rollup_coverage(s, fid)
        assert cov["version"] == 3 and cov["complete"] and not cov["rebuilding"]


async def test_rotation_between_batches_uses_current_key(pg_client):
    fid, ids = await _pending_family(pg_client, 2)
    assert (await _batch(fid, 1)).processed == 1
    async with db.SessionLocal() as s:
        version = await s.scalar(select(FamilyKey.key_version).where(FamilyKey.family_id == fid))
        await rotate_family_dek(s, fid, Principal.worker("test-rotate"))
        await s.commit()
    assert (await _batch(fid, 1)).processed == 1
    async with db.SessionLocal() as s:
        assert (
            await s.scalar(select(FamilyKey.key_version).where(FamilyKey.family_id == fid))
            == version + 1
        )
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify") as c:
            for rid in ids:
                m = await s.get(Measurement, rid)
                raw = json.loads(
                    c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
                )
                cv = json.loads(
                    c.decrypt_str(
                        m.canonical_value_ciphertext,
                        context=m.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                assert raw == {"value": 90.091, "value2": None}
                assert cv == {"value": 5, "value2": None}


async def _wait_advisory_wait(pid):
    async def observe():
        while True:
            async with db.SessionLocal() as s:
                waiting = await s.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid "
                        "AND locktype='advisory' AND NOT granted) "
                        "AND cardinality(pg_blocking_pids(:pid)) > 0"
                    ),
                    {"pid": pid},
                )
            if waiting:
                return

    await asyncio.wait_for(observe(), 10)


@pytest.mark.parametrize("repair_first", [True, False])
async def test_repair_and_compaction_serialize(pg_client, monkeypatch, repair_first):
    fid, ids = await _pending_family(pg_client, 30)
    async with db.SessionLocal() as s:
        await s.execute(
            update(Measurement)
            .where(Measurement.family_id == fid)
            .values(source=ObservationSource.device)
        )
        await s.commit()

    async def compact():
        async with db.SessionLocal() as s:
            result = await compact_family(s, fid, mode="on", now=_now())
            await s.commit()
            return result

    if repair_first:
        async with _pause_open(monkeypatch) as (entered, release):
            task = asyncio.create_task(_batch(fid))
            try:
                await asyncio.wait_for(entered.wait(), 10)
                skipped = await asyncio.wait_for(compact(), 10)
                assert skipped.chunks_written == skipped.rows_packed == 0
            finally:
                release.set()
                await asyncio.wait_for(task, 10)
        assert (await compact()).rows_packed == 30
    else:
        entered, release = asyncio.Event(), asyncio.Event()
        real = compaction_module._compact_group

        async def hold_group(*args, **kwargs):
            result = await real(*args, **kwargs)
            if result:
                await _assert_advisory_owner(args[0])
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(compaction_module, "_compact_group", hold_group)
            task = asyncio.create_task(compact())
            try:
                await asyncio.wait_for(entered.wait(), 10)
                skipped = await asyncio.wait_for(_batch(fid), 10)
                assert skipped.busy and skipped.processed == 0
            finally:
                release.set()
                assert (await asyncio.wait_for(task, 10)).rows_packed == 30
    async with db.SessionLocal() as s:
        await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
    async with db.SessionLocal() as s:
        assert not list(await s.scalars(select(Measurement).where(Measurement.family_id == fid)))
        chunks = list(
            await s.scalars(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == fid)
                .options(undefer(MeasurementChunk.payload_ciphertext))
            )
        )
        assert len(chunks) == 1 and chunks[0].canonical_version == 1
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify") as c:
            out = measurement_module._chunk_samples(c, chunks[0])
        assert len(out) == 30
        assert [v.value for v in out] == [90.091] * 30
        assert [v.canonical_value for v in out] == [5.0] * 30


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.usefixtures("host_restore_runner")
async def test_restore_and_repair_share_the_family_lock(pg_client, monkeypatch, existing):
    _, family, member, code = await _backup_ctx(pg_client, _unique_email("repair-restore"))
    fid = uuid.UUID(family)
    ids = await seed_legacy(fid, uuid.UUID(member), 1)
    async with db.SessionLocal() as s:
        original = (await s.get(Measurement, ids[0])).value_ciphertext
        spool, _ = await backup_module.create_backup_archive(s, fid, REPAIR_PRINCIPAL)
        blob = spool.read()
        spool.close()
        await s.commit()
    if not existing:
        async with db.SessionLocal() as s:
            await sweep_family(s, fid)  # direct test cleanup, no erasure ledger entry
            await s.commit()

    async def restore():
        async with db.SessionLocal() as s:
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                restored = await restore_in_scope(
                    backup_module.restore_backup_zip, s, zf, code, REPAIR_PRINCIPAL
                )
            await s.commit()
            return restored

    # Since the restore gate a restore holds an EXCLUSIVE gate lock that every guarded
    # transaction conflicts with, so restore and repair exclude each other at the gate (before
    # the family lock they used to share): neither runs while the other is in a transaction.
    if existing:
        async with _pause_open(monkeypatch) as (entered, release):
            repair_task = asyncio.create_task(_batch(fid))
            restore_task = None
            try:
                await asyncio.wait_for(entered.wait(), 10)
                restore_task = asyncio.create_task(restore())
                # The open batch holds the shared gate lock: the restore cannot start.
                await asyncio.sleep(1)
                assert not restore_task.done()
            finally:
                release.set()
                outcomes = await asyncio.wait_for(
                    asyncio.gather(
                        *(t for t in (repair_task, restore_task) if t is not None),
                        return_exceptions=True,
                    ),
                    30,
                )
                assert not isinstance(outcomes[0], BaseException)
                if restore_task is not None:
                    assert isinstance(outcomes[1], BackupValidationError)
                    assert outcomes[1].code == "restore_unavailable"
    else:
        entered, release = asyncio.Event(), asyncio.Event()
        real = backup_module.acquire_family_crypto_lock

        async def hold_restore_lock(*args, **kwargs):
            result = await real(*args, **kwargs)
            await _assert_advisory_owner(args[0])
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(backup_module, "acquire_family_crypto_lock", hold_restore_lock)
            task = asyncio.create_task(restore())
            try:
                await asyncio.wait_for(entered.wait(), 10)
                # The restore owns the exclusive gate: a repair batch is refused outright (the
                # worker retries on its next tick) and writes nothing, not even its own seed.
                with pytest.raises(RuntimeError, match="measurement_canonical_repair_failed"):
                    await asyncio.wait_for(_batch(fid), 10)
            finally:
                release.set()
                assert await asyncio.wait_for(task, 10) == fid
        from tests.restore_helpers import replay_restored

        await replay_restored()  # the restore/replay fence: reads refuse until replay completes
        async with db.SessionLocal() as s:
            # Restore seeds catalogue repair; the busy measurement worker must not seed its own.
            assert (
                await s.scalar(
                    select(ClinicalDataRepairState.id).where(
                        ClinicalDataRepairState.family_id == fid,
                        ClinicalDataRepairState.repair_key == REPAIR_KEY,
                    )
                )
                is None
            )
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete"
    async with db.SessionLocal() as s:
        assert (await s.get(Measurement, ids[0])).value_ciphertext == original
        assert (await rollup_coverage(s, fid))["complete"]


def _portable_measurement_archive(schema_version=3):
    member_id = str(uuid.uuid4())
    entries = {
        "manifest.json": {
            "format": "dossiermd.archive.v2",
            "schema_version": schema_version,
            "family": {"id": str(uuid.uuid4())},
        },
        "data/members.json": [{"id": member_id, "display_name": "Imported person"}],
        "data/measurements.json": [
            {
                "id": str(uuid.uuid4()),
                "member_id": member_id,
                "metric_type": "blood_glucose",
                "value": 180.182,
                "unit": "mg/dL",
                "measured_at": "2026-01-02T12:00:00+00:00",
            }
        ],
    }
    if schema_version == 4:
        entries["manifest.json"]["measurement_units"] = {"registry_version": 99}
        entries["data/measurements.json"][0].update(
            canonical_value=999,
            canonical_value2=999,
            canonical_unit="forged",
            canonical_status="ready",
            canonical_version=99,
        )
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, json.dumps(content))
    return blob.getvalue()


@pytest.mark.parametrize("schema_version", [3, 4])
async def test_portable_import_waits_for_repair_family_lock(pg_client, monkeypatch, schema_version):
    from app.models.family import FamilyMember

    fid, _ = await _pending_family(pg_client, 1)
    blob = _portable_measurement_archive(schema_version)
    async with db.SessionLocal() as s:
        before_members = await s.scalar(
            select(func.count()).select_from(FamilyMember).where(FamilyMember.family_id == fid)
        )
        before_ids = set(
            await s.scalars(select(Measurement.id).where(Measurement.family_id == fid))
        )
        before_count = await s.scalar(
            select(func.count()).select_from(Measurement).where(Measurement.family_id == fid)
        )
    ready, importer, owner = asyncio.Event(), {}, {}
    real_lock = portable_module.acquire_family_crypto_lock

    async def recording_lock(session, family_id, **kwargs):
        # The import releases its preparation-phase connection before it locks (quota
        # actor lookup + pooled reconnect), so its backend is the one that ASKS for the lock.
        if family_id == fid and "pid" not in importer:
            importer["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(portable_module, "acquire_family_crypto_lock", recording_lock)

    async def import_archive():
        async with db.SessionLocal() as s:
            result = await portable_module.import_portable_archive(
                s,
                fid,
                blob,
                REPAIR_PRINCIPAL,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(fid),
            )
            await s.commit()
            return result

    async with _pause_open(monkeypatch, owner=owner) as (entered, release):
        repair_task = asyncio.create_task(_batch(fid))
        import_task = None
        try:
            await asyncio.wait_for(entered.wait(), 10)
            import_task = asyncio.create_task(import_archive())
            await asyncio.wait_for(ready.wait(), 10)
            assert importer["pid"] != owner["pid"]
            await _wait_advisory_wait(importer["pid"])
            async with db.SessionLocal() as observer:
                assert await observer.scalar(text("SELECT pg_backend_pid()")) not in (
                    owner["pid"],
                    importer["pid"],
                )
                blockers = await observer.scalar(text("SELECT pg_blocking_pids(:pid)"), importer)
                assert owner["pid"] in blockers
                assert await observer.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid "
                        "AND locktype='advisory' AND NOT granted)"
                    ),
                    importer,
                )
                assert (
                    await observer.scalar(
                        select(func.count())
                        .select_from(Measurement)
                        .where(Measurement.family_id == fid)
                    )
                    == before_count
                )
                assert (
                    await observer.scalar(
                        select(func.count())
                        .select_from(FamilyMember)
                        .where(FamilyMember.family_id == fid)
                    )
                    == before_members
                )
            assert not import_task.done()
        finally:
            release.set()
            results = await _join_tasks(repair_task, import_task)
    assert results[0].processed == 1
    assert results[1].counts["measurements"] == 1
    async with db.SessionLocal() as s:
        from app.models.audit import AuditAction, AuditLog
        from app.services.measurement import decrypt_measurement

        assert not await s.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid IN (:holder, :importer) "
                "AND locktype='advisory')"
            ),
            {"holder": owner["pid"], "importer": importer["pid"]},
        )
        imported = (
            await s.scalars(
                select(Measurement).where(
                    Measurement.family_id == fid, Measurement.id.not_in(before_ids)
                )
            )
        ).one()
        async with open_family_cipher(
            s, fid, REPAIR_PRINCIPAL, reason="verify imported lanes"
        ) as cipher:
            value = decrypt_measurement(cipher, imported)
        assert (value.value, imported.unit) == (180.182, "mg/dL")
        assert (
            value.canonical_value,
            value.canonical_unit,
            value.canonical_version,
            value.canonical_status,
        ) == (10, "mmol/L", 1, "ready")
        reasons = list(
            await s.scalars(
                select(AuditLog.reason).where(
                    AuditLog.family_id == fid, AuditLog.action == AuditAction.data_import
                )
            )
        )
        # The audit row keeps the fixed reason: the mismatch count is not audited.
        assert reasons and all(reason == AUDIT_FIXED_REASON for reason in reasons)
        state = await s.scalar(
            select(ClinicalDataRepairState).where(
                ClinicalDataRepairState.family_id == fid,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
        )
        assert state is not None and state.phase != "complete"
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete"
    async with db.SessionLocal() as s:
        assert (await rollup_coverage(s, fid))["complete"]


async def assert_portable_import_rediscovers_completed_checkpoint(client):
    fid, ids = await _pending_family(client, 1)
    after = uuid.UUID(int=fid.int - 1)
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete"
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        checkpoint = (state.id, state.processed_count, state.ready_count)
        original = (await s.get(Measurement, ids[0])).value_ciphertext
        assert (await rollup_coverage(s, fid))["complete"]
        assert fid not in await repair_module.canonical_repair_candidates(s, after=after, limit=1)
        outcome = await portable_module.import_portable_archive(
            s,
            fid,
            _portable_measurement_archive(),
            REPAIR_PRINCIPAL,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(fid),
        )
        assert outcome.counts["measurements"] == 1
        await s.commit()
    async with db.SessionLocal() as s:
        state = await state_for(s, fid)
        assert state.phase == "complete"
        assert (state.id, state.processed_count, state.ready_count) == checkpoint
        # Import writes current canonical rows; only the stale-rollup marker can
        # rediscover this family despite its already-complete repair checkpoint.
        counts = await canonical_repair_counts(s, fid)
        assert counts["pending_rows"] == counts["pending_chunks"] == 0
        assert not (await rollup_coverage(s, fid))["complete"]
        assert await repair_module.canonical_repair_candidates(s, after=after, limit=1) == [fid]
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete" and result["processed"] == checkpoint[1]
    async with db.SessionLocal() as s:
        assert (await s.get(Measurement, ids[0])).value_ciphertext == original
        assert (await rollup_coverage(s, fid))["complete"]
        assert fid not in await repair_module.canonical_repair_candidates(s, after=after, limit=1)
        for grain in ("day", "hour"):
            buckets = await measurement_module.list_daily_rollups(
                s, fid, None, None, REPAIR_PRINCIPAL, grain=grain
            )
            assert sum(payload["count"] for _, payload in buckets) == 2
            assert sum(payload["sum"] for _, payload in buckets) == 15


async def test_portable_import_rediscovers_completed_checkpoint(pg_client):
    await assert_portable_import_rediscovers_completed_checkpoint(pg_client)


async def test_dead_rebuild_connection_is_not_perpetually_rebuilding(pg_client, monkeypatch):
    fid, _ = await _pending_family(pg_client, 2)
    entered, release, owner = asyncio.Event(), asyncio.Event(), {}
    real = measurement_module._refresh_rollups

    async def hold_refresh(session, **kwargs):
        owner["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        entered.set()
        await asyncio.wait_for(release.wait(), 10)
        return await real(session, **kwargs)

    async def rebuild():
        async with db.SessionLocal() as s:
            return await backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)

    with monkeypatch.context() as patch:
        patch.setattr(measurement_module, "_refresh_rollups", hold_refresh)
        task = asyncio.create_task(rebuild())
        try:
            await asyncio.wait_for(entered.wait(), 10)
            async with db.SessionLocal() as s:
                cov = await rollup_coverage(s, fid)
                assert cov["rebuilding"] and not cov["complete"]
                assert await s.scalar(text("SELECT pg_terminate_backend(:pid)"), owner)
        finally:
            release.set()
            outcome = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
        assert isinstance(outcome[0], Exception)
    async with db.SessionLocal() as s:
        cov = await rollup_coverage(s, fid)
        assert not cov["rebuilding"] and not cov["complete"]
    await rebuild()
    async with db.SessionLocal() as s:
        cov = await rollup_coverage(s, fid)
        assert cov["version"] == 3 and cov["complete"] and not cov["rebuilding"]


async def _assert_pair(fid, rid, value, canonical):
    async with db.SessionLocal() as s:
        row = await s.get(Measurement, rid)
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify") as c:
            raw = json.loads(
                c.decrypt_str(row.value_ciphertext, context=row.aad_context("value_ciphertext"))
            )
            cv = json.loads(
                c.decrypt_str(
                    row.canonical_value_ciphertext,
                    context=row.canonical_aad_context("canonical_value_ciphertext"),
                )
            )
        assert raw == {"value": value, "value2": None}
        assert cv == {"value": canonical, "value2": None}


async def test_patient_patch_waits_for_repair(pg_client, monkeypatch):
    fid, ids = await _pending_family(pg_client, 1)
    ready, pid = asyncio.Event(), {}

    async def patch():
        async with db.SessionLocal() as s:
            pid["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            await update_measurement_value(
                s,
                family_id=fid,
                measurement_id=ids[0],
                updates={"value": 180.182},
                principal=REPAIR_PRINCIPAL,
            )
            await s.commit()

    async with _pause_open(monkeypatch) as (entered, release):
        holder = asyncio.create_task(_batch(fid))
        waiter = None
        try:
            await asyncio.wait_for(entered.wait(), 10)
            waiter = asyncio.create_task(patch())
            await asyncio.wait_for(ready.wait(), 10)
            await _wait_advisory_wait(pid["pid"])
        finally:
            release.set()
            await _join_tasks(holder, waiter)
    await _assert_pair(fid, ids[0], 180.182, 10)


async def test_rotation_cannot_interleave_repair(pg_client, monkeypatch):
    from app.security.recovery import prepare_recovery_wrap

    fid, ids = await _pending_family(pg_client, 31)
    # Real packing supplies a canonical encrypted chunk that must survive rotation too.
    async with db.SessionLocal() as s:
        await s.execute(
            update(Measurement)
            .where(Measurement.id.in_(ids[:30]))
            .values(source=ObservationSource.device)
        )
        await s.commit()
        assert (await compact_family(s, fid, mode="on", now=_now())).rows_packed == 30
        await s.commit()
    prepared = await prepare_recovery_wrap(fid)
    async with _pause_open(monkeypatch) as (entered, release):
        task = asyncio.create_task(_batch(fid))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            async with db.SessionLocal() as rotation:
                # The rotation waits: expire its DB wait before the repair pause's
                # watchdog, matching test_pg_compaction's contention schedule.
                await rotation.execute(text("SET LOCAL lock_timeout = '100ms'"))
                with pytest.raises(RuntimeError, match="busy"):
                    await rotate_family_dek(
                        rotation, fid, Principal.worker("test-rotate"), prepared=prepared
                    )
                await rotation.rollback()
        finally:
            release.set()
            await asyncio.wait_for(task, 10)
    async with db.SessionLocal() as rotation:
        await rotate_family_dek(rotation, fid, Principal.worker("test-rotate"))
        pid = await rotation.scalar(text("SELECT pg_backend_pid()"))
        async with db.SessionLocal() as observer:
            assert await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=:pid AND locktype='advisory' AND granted)"
                ),
                {"pid": pid},
            )
        assert (await asyncio.wait_for(_batch(fid), 10)).busy
        await rotation.commit()
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete"
    await _assert_pair(fid, ids[-1], 90.091, 5)
    async with db.SessionLocal() as s:
        chunks = list(
            await s.scalars(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == fid)
                .options(undefer(MeasurementChunk.payload_ciphertext))
            )
        )
        assert len(chunks) == 1
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify rotated chunk") as c:
            samples = measurement_module._chunk_samples(c, chunks[0])
        assert len(samples) == 30
        assert all(sample.value == 90.091 and sample.canonical_value == 5 for sample in samples)


async def test_rotation_between_rollup_windows_uses_current_key(pg_client, monkeypatch):
    fid, ids = await _pending_family(pg_client, 2)
    async with db.SessionLocal() as s:
        row = await s.get(Measurement, ids[-1])
        row.measured_at += datetime.timedelta(days=1)
        await s.commit()
    real_commit = db.SessionLocal.class_.commit
    rotated = False

    async def commit_and_rotate(s):
        nonlocal rotated
        tag = await s.scalar(text("SELECT current_setting('application_name')"))
        await real_commit(s)
        # The backfill restores application_name before commit; use its checkpoint,
        # observed after the real commit, to inject rotation between the two windows.
        if not rotated and s.info.get("test-rebuilder"):
            async with db.SessionLocal() as observer:
                state = await measurement_module.get_rollup_state(observer, fid)
                checkpoint = state.built_through if state else None
            if checkpoint is not None:
                rotated = True
                async with db.SessionLocal() as rotation:
                    await rotate_family_dek(rotation, fid, Principal.worker("test-window-rotate"))
                    await real_commit(rotation)
        assert isinstance(tag, str)

    monkeypatch.setattr(db.SessionLocal.class_, "commit", commit_and_rotate)
    async with db.SessionLocal() as s:
        s.info["test-rebuilder"] = True
        await backfill_rollups(s, fid, REPAIR_PRINCIPAL, window_days=1)
    assert rotated
    async with db.SessionLocal() as s:
        for grain in ("day", "hour"):
            buckets = await measurement_module.list_daily_rollups(
                s, fid, None, None, REPAIR_PRINCIPAL, grain=grain
            )
            assert len(buckets) == 2
            assert all(payload["sum"] == 5 for _, payload in buckets)
        assert (await rollup_coverage(s, fid))["complete"]


async def _wait_row_wait(waiter_pid, holder_pid):
    async def observe():
        while True:
            async with db.SessionLocal() as s:
                blockers = await s.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                )
                row_wait = await s.scalar(
                    text("SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid=:pid"),
                    {"pid": waiter_pid},
                )
            if holder_pid in blockers and row_wait:
                return

    await asyncio.wait_for(observe(), 10)


async def test_rollup_insert_and_stale_marker_races(pg_client, monkeypatch):
    fid, ids = await _pending_family(pg_client, 1)
    async with db.SessionLocal() as s:
        member = (await s.get(Measurement, ids[0])).member_id
    entered, release, holder, waiter = asyncio.Event(), asyncio.Event(), {}, {}
    real = measurement_module._refresh_rollups

    async def hold_refresh(s, **kwargs):
        await real(s, **kwargs)
        if s.info.get("rebuild-holder"):
            holder["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            entered.set()
            await asyncio.wait_for(release.wait(), 10)

    async def rebuild():
        async with db.SessionLocal() as s:
            s.info["rebuild-holder"] = True
            await backfill_rollups(s, fid, REPAIR_PRINCIPAL)

    async def insert():
        async with db.SessionLocal() as s:
            waiter["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            waiter["ready"].set()
            await measurement_module.create_measurement(
                s,
                family_id=fid,
                member_id=member,
                metric_type=MetricType.blood_glucose,
                unit="mg/dL",
                measured_at=datetime.datetime(2026, 1, 1, 1, tzinfo=datetime.UTC),
                reading=measurement_module.MeasurementValue(180.182, None, None),
                principal=REPAIR_PRINCIPAL,
            )
            await s.commit()

    with monkeypatch.context() as patch:
        patch.setattr(measurement_module, "_refresh_rollups", hold_refresh)
        task = asyncio.create_task(rebuild())
        inserting = None
        try:
            await asyncio.wait_for(entered.wait(), 10)
            waiter["ready"] = asyncio.Event()
            inserting = asyncio.create_task(insert())
            await asyncio.wait_for(waiter["ready"].wait(), 10)
            await _wait_row_wait(waiter["pid"], holder["pid"])
        finally:
            release.set()
            await _join_tasks(task, inserting)
    async with db.SessionLocal() as s:
        for grain in ("day", "hour"):
            buckets = await measurement_module.list_daily_rollups(
                s, fid, None, None, REPAIR_PRINCIPAL, grain=grain
            )
            assert sum(p["count"] for _, p in buckets) == 2
            assert sum(p["sum"] for _, p in buckets) == 15
    # Hold the actual finalization transaction after it has written version 3.
    finalized, finish, owner, stale_ready = asyncio.Event(), asyncio.Event(), {}, asyncio.Event()
    real_commit = db.SessionLocal.class_.commit

    async def hold_finalization(s):
        state = next(
            (
                o
                for o in s.identity_map.values()
                if isinstance(o, MeasurementRollupState) and o.family_id == fid
            ),
            None,
        )
        if s.info.get("finalize-holder") and state is not None and state.version == 3:
            await s.flush()
            owner["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            finalized.set()
            await asyncio.wait_for(finish.wait(), 10)
        await real_commit(s)

    async def finalize():
        async with db.SessionLocal() as s:
            s.info["finalize-holder"] = True
            await backfill_rollups(s, fid, REPAIR_PRINCIPAL)

    async def stale():
        async with db.SessionLocal() as s:
            waiter["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            stale_ready.set()
            await mark_rollups_stale(s, fid)
            await real_commit(s)

    with monkeypatch.context() as patch:
        patch.setattr(db.SessionLocal.class_, "commit", hold_finalization)
        task = asyncio.create_task(finalize())
        stale_task = None
        try:
            await asyncio.wait_for(finalized.wait(), 10)
            stale_task = asyncio.create_task(stale())
            await asyncio.wait_for(stale_ready.wait(), 10)
            await _wait_row_wait(waiter["pid"], owner["pid"])
        finally:
            finish.set()
            await _join_tasks(task, stale_task)
    async with db.SessionLocal() as s:
        cov = await rollup_coverage(s, fid)
        assert cov["version"] == 0 and not cov["complete"]
    await rebuild()
    async with db.SessionLocal() as s:
        assert (await rollup_coverage(s, fid))["complete"]


@pytest.mark.parametrize("scope", ["person", "family"])
@pytest.mark.parametrize("repair_first", [True, False])
async def test_erasure_and_repair_never_resurrect_data(pg_client, monkeypatch, scope, repair_first):
    from app.models.family import FamilyMember

    fid, ids = await _pending_family(pg_client, 1)
    async with db.SessionLocal() as s:
        mid = (await s.get(Measurement, ids[0])).member_id

    async def erase(s):
        if scope == "family":
            await sweep_family(s, fid)
        else:
            await sweep_person_rows(s, fid, mid, keep_hereditary_records=False)
            (await s.get(FamilyMember, mid)).erasure_requested_at = datetime.datetime.now(
                tz=datetime.UTC
            )

    pid, ready = {}, asyncio.Event()

    async def erase_waiter():
        async with db.SessionLocal() as s:
            pid["pid"] = await s.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            await erase(s)
            await s.commit()

    if repair_first:
        async with _pause_open(monkeypatch) as (entered, release):
            task = asyncio.create_task(_batch(fid))
            erasing = None
            try:
                await asyncio.wait_for(entered.wait(), 10)
                erasing = asyncio.create_task(erase_waiter())
                await asyncio.wait_for(ready.wait(), 10)
                await _wait_advisory_wait(pid["pid"])
            finally:
                release.set()
                await _join_tasks(task, erasing)
    else:
        async with db.SessionLocal() as s:
            await erase(s)
            assert (await asyncio.wait_for(_batch(fid), 10)).busy
            await s.commit()
    async with db.SessionLocal() as s:
        result = await backfill_measurement_canonical(s, fid, REPAIR_PRINCIPAL)
        assert result["pending_rows"] == result["pending_chunks"] == 0
        assert not await s.scalar(select(Measurement.id).where(Measurement.family_id == fid))
        assert not await s.scalar(
            select(MeasurementChunk.id).where(MeasurementChunk.family_id == fid)
        )
        if scope == "family":
            assert not await s.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))
        else:
            assert await s.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))


async def test_primary_final_scan_uses_candidate_indexes(pg_client):
    from app.services.measurement_codec import ChunkSample

    fid, ids = await _pending_family(pg_client, 6)
    async with db.SessionLocal() as s:
        rows = list(
            await s.scalars(
                select(Measurement).where(Measurement.id.in_(ids)).order_by(Measurement.id)
            )
        )
        mid = rows[0].member_id
        for row, status in zip(rows[3:], ("ready", "custom", "unconvertible"), strict=True):
            row.canonical_status, row.canonical_version = status, 1
        rows[1].canonical_version = 99
        rows[2].canonical_status, rows[2].canonical_version = "ready", None
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="index fixture") as c:
            expected_chunks = set()
            for header in (0, None, 99, 1):
                chunk = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    source=ObservationSource.device,
                    day=datetime.date(2026, 1, 1),
                    start_at=rows[0].measured_at,
                    end_at=rows[0].measured_at,
                    count=1,
                    payload_ciphertext=b"",
                )
                measurement_module.write_measurement_value(
                    c, chunk, samples=[ChunkSample(rows[0].measured_at, 90.091, None)]
                )
                chunk.canonical_version = header
                s.add(chunk)
                if header != 1:
                    expected_chunks.add(chunk.id)
        s.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key=REPAIR_KEY,
                phase="rows",
                registry_version=1,
                cursor=ids[-1],
            )
        )
        await s.commit()
    async with db.SessionLocal() as s:
        indexes = (
            await s.execute(
                text(
                    "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid "
                    "WHERE c.relname IN ('ix_measurements_canonical_candidates', 'ix_measurement_chunks_canonical_candidates')"
                )
            )
        ).all()
        assert set(indexes) == {
            ("ix_measurements_canonical_candidates", True),
            ("ix_measurement_chunks_canonical_candidates", True),
        }
        await s.execute(text("SET LOCAL enable_seqscan=off"))
        await s.execute(text("SET LOCAL enable_sort=off"))
        await s.execute(text("SET LOCAL enable_incremental_sort=off"))
        for model, predicate, expected, index in (
            (
                Measurement,
                repair_module.row_pending,
                set(ids[:3]),
                "ix_measurements_canonical_candidates",
            ),
            (
                MeasurementChunk,
                repair_module.chunk_pending,
                expected_chunks,
                "ix_measurement_chunks_canonical_candidates",
            ),
        ):
            query = select(model.id).where(*repair_module._owned(model, fid), predicate)
            assert set(await s.scalars(query)) == expected
            sql = str(
                query.compile(dialect=s.get_bind().dialect, compile_kwargs={"literal_binds": True})
            )
            explain = await s.scalar(text("EXPLAIN (FORMAT JSON) " + sql))
            # Disable both sorts to avoid cost ties with other family-id indexes
            # on tiny fixtures. Keep the real pending/ownership predicate while
            # requesting the candidate index's full key order to prove applicability.
            eligibility = query.order_by(model.family_id, model.canonical_version, model.id)
            if model is Measurement:
                eligibility = query.order_by(
                    model.family_id, model.canonical_status, model.canonical_version, model.id
                )
            ordered = str(
                eligibility.compile(
                    dialect=s.get_bind().dialect, compile_kwargs={"literal_binds": True}
                )
            )
            ordered_explain = await s.scalar(text("EXPLAIN (FORMAT JSON) " + ordered))
            assert explain and index in json.dumps(ordered_explain)
    # The source UUID is only an optimization: a final scan must rediscover the prefix.
    assert (await _batch(fid)).phase == "rows"
    assert (await _batch(fid)).processed == 3
    async with db.SessionLocal() as s:
        assert (await canonical_repair_counts(s, fid))["pending_rows"] == 0


@pytest.mark.usefixtures("host_restore_runner")
async def test_pg_erased_family_restore_is_refused(pg_client, tmp_path, monkeypatch):
    from app.config import get_settings
    from app.services.erasure.guard import ErasedFamilyError
    from tests.erasure_helpers import _backup_then_erase

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    family, blob, code = await _backup_then_erase(pg_client, _unique_email("repair-erased"))
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            with pytest.raises(ErasedFamilyError):
                await restore_in_scope(
                    backup_module.restore_backup_zip, s, zf, code, REPAIR_PRINCIPAL
                )
        await s.rollback()
    assert (await _batch(fid)).missing
    async with db.SessionLocal() as s:
        assert await s.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid)) is None
        assert await state_for(s, fid) is None
