"""The durable restore/replay fence on the SQLite lane.

A restore commits a pending RestoreReplay generation WITH its rows; every ordinary
transaction then refuses (JSON 503 / public 404 / readiness 503) until the real erasure engine
has replayed the current ledger and verification commits ``complete``/``verified``.
Concurrent serving/recovery exclusion is PostgreSQL-only and proven in
``tests/test_restore_replay_pg.py``; here SQLite proves the
atomic marker, the refusal shapes, the coordinator and the restore-time refusals.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.backup.archive import create_backup, restore_backup, restore_backup_archive
from app.config import get_settings
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.record import MedicalRecord
from app.models.restore_replay import RestoreReplay
from app.security.kms import LocalKMS
from app.security.principal import Principal
from app.services.erasure import restore
from app.services.erasure.restore import (
    RecoveryScopeRequiredError,
    RestoreGateBusyError,
    RestoreReplayPendingError,
    SQLiteRecoveryRefusedError,
    recovery_scope,
    resume_restore_replays,
)
from app.services.erasure.sweep import sweep_family
from tests.capability_client import document_content, document_meta, report_content
from tests.erasure_helpers import _add_member, _add_record, _auth, _register
from tests.recent_auth_cases import proof_headers
from tests.source_roots import python_sources

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("host_restore_runner")]
PRINCIPAL = Principal.worker("restore")
REPLAY_BODY = {
    "detail": {
        "code": "restore_replay_pending",
        "message": "Your records are being restored. Please try again shortly.",
    }
}
BUSY_BODY = {
    "detail": {
        "code": "restore_gate_busy",
        "message": "The service is busy. Please try again shortly.",
    }
}


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    return tmp_path


def _observer():
    """Test-only independent reads: a plain (unguarded) session on the same database.

    Ordinary SessionLocal must refuse even metadata reads while replay is incomplete, so
    marker/row inspection never goes through it. Never a production bypass.
    """
    return async_sessionmaker(db.SessionLocal.kw["bind"], expire_on_commit=False)()


async def _marker(family_id):
    async with _observer() as session:
        return await session.get(RestoreReplay, family_id)


async def _seed(client, email):
    reg = await _register(client, email)
    token, code = reg["access_token"], reg["recovery_code"]
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    alice = await _add_member(client, token, unit_id, "Alice")
    kept = await _add_record(client, token, unit_id, alice["id"], "Restorable")
    return SimpleNamespace(
        token=token,
        code=code,
        user_id=uuid.UUID(me["id"]),
        family_id=uuid.UUID(unit_id),
        unit_id=unit_id,
        alice=uuid.UUID(alice["id"]),
        record=uuid.UUID(kept["id"]),
    )


async def _backup(client, case, backup_format):
    if backup_format == "v2":
        response = await client.get(
            f"/families/{case.unit_id}/backup",
            headers=await proof_headers(client, _auth(case.token), case.unit_id),
        )
        assert response.status_code == 200, response.text
        return response.content
    async with db.SessionLocal() as session:
        archive = await create_backup(session, case.family_id, PRINCIPAL)
        await session.commit()
    return archive


async def _sweep(case):
    # The source dataset disappears without a fabricated erasure record.
    async with db.SessionLocal() as session:
        await sweep_family(session, case.family_id)
        await session.commit()


async def _restore(backup, case, backup_format):
    async with db.SessionLocal() as session:
        if backup_format == "v2":
            restored = await restore_backup_archive(session, backup, case.code, PRINCIPAL)
        else:
            restored = await restore_backup(session, backup, case.code, PRINCIPAL)
        await session.commit()
    return restored


async def _rejoin(case):
    """An independently established membership AFTER restoring (backups carry none), so
    an absent membership is never mistaken for the fence."""
    async with _observer() as session:
        session.add(Membership(user_id=case.user_id, family_id=case.family_id, role=Role.owner))
        await session.commit()


async def _restored_case(client, monkeypatch, email, backup_format):
    case = await _seed(client, email)
    backup = await _backup(client, case, backup_format)
    await _sweep(case)
    # Recovery on a different master key: the recovery-wrapped DEK is the only way back.
    destination = LocalKMS(b"\x07" * 32)
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: destination)
    async with recovery_scope():
        assert await _restore(backup, case, backup_format) == case.family_id
    await _rejoin(case)
    return case, backup


def _ready(monkeypatch):
    from app.api import health

    monkeypatch.setattr(health, "engine", db.SessionLocal.kw["bind"])
    monkeypatch.setattr(health, "kms_ready", _kms_counter())
    return health


def _kms_counter():
    calls = {"n": 0}

    async def ready():
        calls["n"] += 1
        return True

    ready.calls = calls
    return ready


async def _readiness(client):
    return await client.get("/readyz")


@pytest.mark.parametrize("backup_format", ["v1", "v2"])
async def test_restore_commits_pending_with_rows(client, monkeypatch, backup_format):
    _ready(monkeypatch)
    case, _ = await _restored_case(
        client, monkeypatch, f"pending-{backup_format}@example.com", backup_format
    )
    marker = await _marker(case.family_id)
    assert (marker.state, marker.checkpoint) == ("pending", "restored")
    assert marker.completed_at is None and marker.last_error is None
    async with _observer() as session:
        assert await session.get(MedicalRecord, case.record) is not None
    # The global fence: every ordinary transaction refuses with the fixed shape.
    read = await client.get(
        f"/families/{case.unit_id}/records/{case.record}", headers=_auth(case.token)
    )
    assert read.status_code == 503
    assert read.json() == REPLAY_BODY
    assert read.headers["retry-after"] == "5"
    assert "no-store" in read.headers["cache-control"]
    me = await client.get("/me", headers=_auth(case.token))
    assert me.status_code == 503 and me.json() == REPLAY_BODY
    # Public capability: the uniform link 404, no replay state, no family id.
    public = await report_content(client, "x" * 43)
    # A handle route acting for a signed-in caller gets the ordinary retryable refusal, so the
    # browser keeps its handle and input (only the anonymous open answers the uniform 404).
    acting = await client.post(
        "/capabilities/invite/accept",
        json={},
        headers={**_auth(case.token), "X-Capability-Handle": "h" * 43},
    )
    assert acting.status_code == 503 and acting.json() == REPLAY_BODY
    assert acting.headers["retry-after"] == "5"
    assert public.status_code == 404
    assert public.json() == {"detail": {"code": "capability_unavailable"}}
    assert "no-store" in public.headers["cache-control"]
    assert str(case.family_id) not in public.text
    assert (await _readiness(client)).status_code == 503
    assert (await client.get("/healthz")).status_code == 200
    # Direct services refuse too: no session hands out restored data.
    with pytest.raises(RestoreReplayPendingError):
        async with db.SessionLocal() as session:
            await session.get(MedicalRecord, case.record)

    assert await resume_restore_replays() == 1
    marker = await _marker(case.family_id)
    assert (marker.state, marker.checkpoint, marker.last_error) == ("complete", "verified", None)
    assert marker.completed_at is not None
    read = await client.get(
        f"/families/{case.unit_id}/records/{case.record}", headers=_auth(case.token)
    )
    assert read.status_code == 200, read.text
    assert read.json()["title"] == "Restorable"
    assert (await _readiness(client)).status_code == 200


async def test_failed_restore_writes_neither_rows_nor_marker(client, monkeypatch):
    case = await _seed(client, "failed-restore@example.com")
    backup = await _backup(client, case, "v2")
    await _sweep(case)
    from app.backup.limits import BackupValidationError

    case.code = " ".join(["abandon"] * 11 + ["about"])  # Valid checksum, wrong phrase.
    async with recovery_scope():
        with pytest.raises((BackupValidationError, ValueError, Exception)):
            await _restore(backup, case, "v2")
    assert await _marker(case.family_id) is None
    async with _observer() as session:
        assert await session.get(Family, case.family_id) is None
        assert await session.scalar(select(func.count()).select_from(RestoreReplay)) == 0


async def test_prior_complete_marker_cannot_authorize_a_new_restore(client, monkeypatch):
    case, backup = await _restored_case(client, monkeypatch, "again@example.com", "v2")
    assert await resume_restore_replays() == 1
    first = (await _marker(case.family_id)).generation
    await _sweep(case)
    async with recovery_scope():
        await _restore(backup, case, "v2")
    marker = await _marker(case.family_id)
    assert marker.generation != first
    assert (marker.state, marker.checkpoint, marker.completed_at) == ("pending", "restored", None)
    with pytest.raises(RestoreReplayPendingError):
        async with db.SessionLocal() as session:
            await session.get(Family, case.family_id)


async def test_restore_without_the_recovery_scope_writes_nothing(client, monkeypatch):
    case = await _seed(client, "no-scope@example.com")
    backup = await _backup(client, case, "v2")
    await _sweep(case)
    with pytest.raises(RecoveryScopeRequiredError):
        await _restore(backup, case, "v2")
    monkeypatch.setattr(restore, "_sqlite_offline_test_gate", False)
    with pytest.raises(SQLiteRecoveryRefusedError):
        await _restore(backup, case, "v2")
    assert await _marker(case.family_id) is None
    async with _observer() as session:
        assert await session.get(Family, case.family_id) is None


@pytest.mark.security_foundation
async def test_concurrent_sqlite_recovery_is_refused(client, monkeypatch):
    """SQLite recovery is single-flight under the test gate, and refused
    outright without it. Real tasks, real scope; no sleeps, no mocked acquisition."""
    case = await _seed(client, "single-flight@example.com")
    backup = await _backup(client, case, "v1")
    await _sweep(case)
    holding, release = asyncio.Event(), asyncio.Event()

    async def first():
        async with recovery_scope():
            holding.set()
            await release.wait()

    owner = asyncio.create_task(first())
    try:
        async with asyncio.timeout(5):
            await holding.wait()
        with pytest.raises(SQLiteRecoveryRefusedError) as refused:
            async with recovery_scope():
                pass
        assert refused.value.code == "sqlite_recovery_requires_offline_single_flight"
        assert str(refused.value) == "SQLite recovery requires offline single-flight mode."
        # The second task cannot ride the first task's lease either.
        with pytest.raises(RecoveryScopeRequiredError):
            await _restore(backup, case, "v1")
        assert await _marker(case.family_id) is None
    finally:
        release.set()
        async with asyncio.timeout(5):
            await owner
    assert restore._active_lease is None
    # Without the test gate there is no SQLite recovery at all.
    monkeypatch.setattr(restore, "_sqlite_offline_test_gate", False)
    with pytest.raises(SQLiteRecoveryRefusedError):
        async with recovery_scope():
            pass
    monkeypatch.setattr(restore, "_sqlite_offline_test_gate", True)
    # Offline single-flight positive control: restore + real replay.
    async with recovery_scope():
        await _restore(backup, case, "v1")
        assert await resume_restore_replays() == 1
    assert (await _marker(case.family_id)).state == "complete"


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["cli_restore", "worker_startup"])
async def test_online_sqlite_recovery_is_refused(client, monkeypatch, tmp_path, capsys, entry):
    """Without the test gate, every SQLite recovery entry refuses with the fixed error and
    writes nothing; with it, the same entry recovers single-flight."""
    from app import cli
    from app.worker import main as worker

    case = await _seed(client, f"online-{entry}@example.com")
    backup = await _backup(client, case, "v2")
    await _sweep(case)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(restore, "_sqlite_offline_test_gate", False)
    if entry == "cli_restore":
        path = tmp_path / "backup.zip"
        path.write_bytes(backup)
        args = cli.build_parser().parse_args(
            ["restore", "--in", str(path), "--recovery-code", case.code]
        )
        with pytest.raises(SystemExit) as exc:
            await cli._restore(args)
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert err == "error: SQLite recovery requires offline single-flight mode.\n"
        assert await _marker(case.family_id) is None
        monkeypatch.setattr(restore, "_sqlite_offline_test_gate", True)
        await cli._restore(args)
        assert f"restored family {case.family_id}" in capsys.readouterr().err
    else:
        # worker.main bound `SessionLocal` at import: without this its startup reads reach the
        # real database's engine, whose pooled connection belongs to an earlier test's loop.
        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
        monkeypatch.setattr(restore, "_sqlite_offline_test_gate", True)
        async with recovery_scope():
            await _restore(backup, case, "v2")
        monkeypatch.setattr(restore, "_sqlite_offline_test_gate", False)
        with pytest.raises(SQLiteRecoveryRefusedError):
            await worker.on_startup({})
        assert (await _marker(case.family_id)).state == "pending"
        monkeypatch.setattr(restore, "_sqlite_offline_test_gate", True)
        await worker.on_startup({})
    assert (await _marker(case.family_id)).state == "complete"


async def test_detached_task_and_http_never_inherit_recovery(client, monkeypatch):
    case, _ = await _restored_case(client, monkeypatch, "detached@example.com", "v1")

    async def read():
        async with db.SessionLocal() as session:
            return await session.get(Family, case.family_id)

    async with recovery_scope():
        # The owner's own session is exempt; a spawned task is not.
        assert await read() is not None
        with pytest.raises(RestoreReplayPendingError):
            await asyncio.create_task(read())
        # An HTTP request in the same task is always an ordinary session.
        response = await client.get("/me", headers=_auth(case.token))
        assert response.status_code == 503
    # A stale lease confers nothing after the scope ends.
    with pytest.raises(RestoreReplayPendingError):
        await read()


async def test_cancellation_releases_recovery_ownership(client):
    entered = asyncio.Event()

    async def hold():
        async with recovery_scope():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(hold())
    async with asyncio.timeout(5):
        await entered.wait()
    assert restore._active_lease is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert restore._active_lease is None
    async with recovery_scope():
        pass


async def test_refused_transaction_stays_refused_until_rollback(client, monkeypatch):
    case, _ = await _restored_case(client, monkeypatch, "sticky@example.com", "v1")
    async with db.SessionLocal() as session:
        for _ in range(2):
            with pytest.raises(RestoreReplayPendingError):
                await session.get(Family, case.family_id)
        session.add(Family(name="never written"))
        with pytest.raises(RestoreReplayPendingError):
            await session.commit()
        await session.rollback()
    async with _observer() as session:
        assert await session.scalar(select(func.count()).select_from(Family)) == 1


@pytest.mark.parametrize("backup_format", ["v1", "v2"])
@pytest.mark.parametrize("stays", ["nothing", "placeholder", "placeholder_hereditary"])
async def test_existing_completed_person_history_is_replayed_after_family_restore(
    client, monkeypatch, backup_format, stays
):
    """History already in the database (``missing_from_db == []``) still re-cuts the
    restored rows: completed erasure history is not proof the restored rows were swept."""
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.ledger import missing_from_db

    case = await _seed(client, f"history-{backup_format}-{stays}@example.com")
    bob = await _add_member(client, case.token, case.unit_id, "Bob")
    bob_record = await _add_record(client, case.token, case.unit_id, bob["id"], "Kept")
    backup = await _backup(client, case, backup_format)
    async with db.SessionLocal() as session:
        await cut_person(
            session,
            case.family_id,
            member_id=case.alice,
            stays=stays,
            new_owner_user_id=None,
            via="owner",
            actor_id=str(case.user_id),
        )
        await session.commit()
    await run_due_erasures()
    async with db.SessionLocal() as session:
        assert await missing_from_db(session) == []
        assert {r.status for r in await session.scalars(select(ErasureRequest))} == {"completed"}
    await _sweep(case)
    async with recovery_scope():
        await _restore(backup, case, backup_format)
    async with _observer() as session:
        assert await session.get(FamilyMember, case.alice) is not None  # Old rows are back.
    assert await resume_restore_replays() == 1
    marker = await _marker(case.family_id)
    assert (marker.state, marker.checkpoint) == ("complete", "verified")
    async with _observer() as session:
        alice = await session.get(FamilyMember, case.alice)
        removed = await session.get(MedicalRecord, case.record)
        if stays == "nothing":
            assert alice is None
        else:
            assert alice is not None  # The recorded placeholder choice is honoured.
        assert removed is None  # A non-hereditary condition never survives.
        assert await session.get(MedicalRecord, uuid.UUID(bob_record["id"])) is not None


async def _retrying_restore(client, monkeypatch, email):
    from app.services.erasure import person
    from app.services.erasure.cut import cut_person
    from app.services.erasure.engine import run_due_erasures

    case = await _seed(client, email)
    backup = await _backup(client, case, "v2")
    async with db.SessionLocal() as session:
        await cut_person(
            session,
            case.family_id,
            member_id=case.alice,
            stays="nothing",
            new_owner_user_id=None,
            via="owner",
            actor_id=str(case.user_id),
        )
        await session.commit()
    await run_due_erasures()
    await _sweep(case)
    async with recovery_scope():
        await _restore(backup, case, "v2")
    await _rejoin(case)

    async def failing_sweep(session, request):
        raise RuntimeError("synthetic sweep failure")

    # A real retrying child in the existing engine: the replayed person sweep fails once
    # and the engine schedules its retry (not forced due).
    monkeypatch.setattr(person, "execute_person", failing_sweep)
    return case


async def test_replay_summary_does_not_authorize_incomplete_restore(client, monkeypatch):
    _ready(monkeypatch)
    case = await _retrying_restore(client, monkeypatch, "retrying@example.com")
    generation = (await _marker(case.family_id)).generation
    assert await resume_restore_replays() == 0
    marker = await _marker(case.family_id)
    assert marker.generation == generation
    assert (marker.state, marker.last_error, marker.completed_at) == (
        "failed",
        "replay_incomplete",
        None,
    )
    async with _observer() as session:
        retrying = list(
            await session.scalars(
                select(ErasureRequest).where(ErasureRequest.requested_via == "reapply")
            )
        )
        assert retrying and all(r.status == "retrying" for r in retrying)
    assert (await _readiness(client)).status_code == 503
    read = await client.get(
        f"/families/{case.unit_id}/records/{case.record}", headers=_auth(case.token)
    )
    assert read.status_code == 503


async def test_unreadable_mirror_keeps_fence(client, monkeypatch):
    from app.services.erasure import ledger

    case, _ = await _restored_case(client, monkeypatch, "mirror-down@example.com", "v2")

    from app.services.erasure import ledger_index_store
    from app.services.erasure.ledger_index_store import FsLedgerIndexStore

    async def unreadable(self, *, timeout=1.0):
        raise ledger_index_store.LedgerIndexUnavailable()

    # Replay and its completion proof read the indexed ledger, never the mirror.
    monkeypatch.setattr(FsLedgerIndexStore, "read_head", unreadable)
    assert ledger.read_mirror is not None
    assert await resume_restore_replays() == 0
    marker = await _marker(case.family_id)
    assert marker.state == "failed"
    assert marker.last_error in {"replay_failed", "ledger_unavailable"}
    with pytest.raises(RestoreReplayPendingError):
        async with db.SessionLocal() as session:
            await session.get(Family, case.family_id)


async def test_running_marker_is_resumed_after_owner_dies(client, monkeypatch):
    case, _ = await _restored_case(client, monkeypatch, "crash-left@example.com", "v2")
    async with _observer() as session:
        marker = await session.get(RestoreReplay, case.family_id)
        marker.state, marker.checkpoint = "running", "replayed"  # Owner killed mid-replay.
        await session.commit()
    # A checkpoint is a restart hint: replay and verification run again in full.
    assert await resume_restore_replays() == 1
    assert (await _marker(case.family_id)).state == "complete"


async def test_completion_commit_failure_leaves_replay_fenced(client, monkeypatch):
    case, _ = await _restored_case(client, monkeypatch, "lost-lease@example.com", "v2")
    original = restore.RecoveryLease.ensure_control
    calls = {"n": 0}

    async def lose_before_completion(self):
        calls["n"] += 1
        if calls["n"] == 4:  # running, replay start, replayed, then the completion commit.
            self.live = False
            raise RestoreGateBusyError()
        await original(self)

    monkeypatch.setattr(restore.RecoveryLease, "ensure_control", lose_before_completion)
    with pytest.raises(RestoreGateBusyError):
        await resume_restore_replays()
    marker = await _marker(case.family_id)
    assert (marker.state, marker.checkpoint, marker.completed_at) == ("running", "replayed", None)
    assert restore._active_lease is None
    monkeypatch.setattr(restore.RecoveryLease, "ensure_control", original)
    assert await resume_restore_replays() == 1


async def test_raw_database_preparation_replaces_snapshot_completion(client, monkeypatch, capsys):
    from app import cli

    case, _ = await _restored_case(client, monkeypatch, "raw-db@example.com", "v2")
    assert await resume_restore_replays() == 1
    completed = (await _marker(case.family_id)).generation
    other = await _seed(client, "raw-db-other@example.com")
    assert await _marker(other.family_id) is None
    # Preparation rollback leaves the snapshot state untouched.
    async with recovery_scope(), db.SessionLocal() as session:
        await restore.prepare_database_replay(session)
        await session.rollback()
    assert (await _marker(case.family_id)).generation == completed
    assert await _marker(other.family_id) is None
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    await cli._reapply_erasures(
        cli.build_parser().parse_args(["reapply-erasures", "--restored-database"])
    )
    for family_id in (case.family_id, other.family_id):
        marker = await _marker(family_id)
        assert marker.state == "complete" and marker.checkpoint == "verified"
    assert (await _marker(case.family_id)).generation != completed


async def test_cli_restore_announces_success_only_after_verified_replay(
    client, monkeypatch, tmp_path, capsys, mail
):
    # The export notice is mailed on GET /backup; keep it out of captured stdout.
    from app import cli
    from app.services.erasure import ledger

    case = await _seed(client, "cli-order@example.com")
    backup = await _backup(client, case, "v2")
    await _sweep(case)
    path = tmp_path / "backup.zip"
    path.write_bytes(backup)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        ["restore", "--in", str(path), "--recovery-code", case.code]
    )

    async def broken(**kwargs):
        raise RuntimeError("synthetic replay failure")

    real_reapply = ledger.reapply_erasures
    monkeypatch.setattr(ledger, "reapply_erasures", broken)
    with pytest.raises(SystemExit) as exc:
        await cli._restore(args)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err.endswith(
        "error: restore replay is incomplete; run reapply-erasures before serving\n"
    )
    assert "synthetic" not in captured.err  # Class-only log, no exception text.
    assert "restored family" not in captured.err and captured.out == ""
    marker = await _marker(case.family_id)
    assert (marker.state, marker.last_error) == ("failed", "replay_failed")
    monkeypatch.setattr(ledger, "reapply_erasures", real_reapply)
    await cli._reapply_erasures(cli.build_parser().parse_args(["reapply-erasures"]))
    assert (await _marker(case.family_id)).state == "complete"


async def test_busy_maps_to_fixed_503(client, monkeypatch):
    case = await _seed(client, "busy@example.com")

    def busy(session, connection):
        raise RestoreGateBusyError()

    monkeypatch.setattr(restore, "check_serving_gate", busy)
    response = await client.get("/me", headers=_auth(case.token))
    assert response.status_code == 503
    assert response.json() == BUSY_BODY
    assert response.headers["retry-after"] == "1"
    assert "no-store" in response.headers["cache-control"]
    public = await document_meta(client, "y" * 43)
    assert public.status_code == 404
    assert public.json() == {"detail": {"code": "capability_unavailable"}}


# ── Regressions (1) ───────────────────────────────────────────────────────────────────


async def test_an_ordinary_pool_timeout_is_not_a_restore_refusal():
    """Item 3: only the fence path maps a checkout timeout to busy; elsewhere a pool timeout
    keeps its existing behaviour (no handler turns it into restore_gate_busy)."""
    from sqlalchemy.exc import TimeoutError as PoolTimeoutError

    from app.api.restore_gate import RESTORE_REFUSALS
    from app.main import app

    assert PoolTimeoutError not in RESTORE_REFUSALS
    assert PoolTimeoutError not in app.exception_handlers


async def test_fence_checkout_is_bounded_whatever_the_pool_timeout(client, monkeypatch):
    """Item 3: a fence-path checkout that cannot get a connection answers busy within
    RESTORE_GATE_ADMISSION_SECONDS, not the pool's own (production 30 s) timeout."""
    import time

    monkeypatch.setattr(restore, "RESTORE_GATE_ADMISSION_SECONDS", 0.05)

    async with db.SessionLocal() as session:

        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(session, "connection", stalled)
        started = time.monotonic()
        with pytest.raises(RestoreGateBusyError):
            await restore.assert_restore_ready(session)
        assert time.monotonic() - started < 1.0


class _FakeLockConnection:
    """Stands in for the control connection: scripted lock outcomes per attempt."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.statements: list[str] = []
        self.begins = self.rollbacks = 0
        self._open = False

    def in_transaction(self):
        return self._open

    async def begin(self):
        self.begins += 1
        self._open = True

    async def rollback(self):
        self.rollbacks += 1
        self._open = False

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if "pg_advisory_xact_lock" in sql:
            outcome = self.outcomes.pop(0)
            if outcome is not None:
                raise outcome


def _lock_timeout():
    from sqlalchemy.exc import OperationalError

    class Orig(Exception):
        sqlstate = "55P03"

    return OperationalError("SELECT pg_advisory_xact_lock", {}, Orig())


async def test_exclusive_lock_waits_bounded_and_retries(monkeypatch):
    """Item 2 (liveness): the coordinator WAITS for the exclusive lock under SET LOCAL
    lock_timeout, retrying on a lock timeout in a fresh transaction; exhaustion is busy and
    any other database error propagates. The PG proof is test_restore_replay_pg.py."""
    from sqlalchemy.exc import OperationalError

    monkeypatch.setattr(restore, "RESTORE_EXCLUSIVE_ATTEMPTS", 3)
    connection = _FakeLockConnection([_lock_timeout(), _lock_timeout(), None])
    await restore.acquire_exclusive(connection)
    assert (connection.begins, connection.rollbacks) == (3, 2)
    assert sum("lock_timeout" in sql for sql in connection.statements) == 3
    assert all(
        "pg_try_advisory" not in sql and "pg_advisory_xact_lock(" in sql
        for sql in connection.statements
        if "advisory" in sql
    )

    connection = _FakeLockConnection([_lock_timeout()] * 3)
    with pytest.raises(RestoreGateBusyError):
        await restore.acquire_exclusive(connection)

    class Other(Exception):
        sqlstate = "57014"

    connection = _FakeLockConnection([OperationalError("x", {}, Other())])
    with pytest.raises(OperationalError):
        await restore.acquire_exclusive(connection)


_SESSION_GATE_ALLOWED = {
    # Operator restore-status: metadata-only read that MUST work while a generation is
    # pending (ordinary sessions refuse exactly then).
    ("app/services/erasure/restore.py", "restore_status"),
}


def _guarded_value(node) -> bool:
    import ast

    return (isinstance(node, ast.Name) and node.id == "RestoreGuardedSession") or (
        isinstance(node, ast.Attribute) and node.attr == "RestoreGuardedSession"
    )


def _session_gate_offenders(source: str, rel: str) -> list[str]:
    """Every SQLAlchemy session constructor call in ``source`` that is not guarded.

    ``AsyncSession(``/``async_sessionmaker(`` need ``sync_session_class=RestoreGuardedSession``;
    a sync ``Session(`` is never allowed (use ``RestoreGuardedSession(``); a sync
    ``sessionmaker(`` needs ``class_=RestoreGuardedSession``. Only names imported from
    ``sqlalchemy`` (or ``sqlalchemy.<x>`` attribute calls) count, so a parameter that happens
    to be called ``sessionmaker`` is not a constructor.
    """
    import ast

    tree = ast.parse(source)
    imported: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
            for alias in node.names:
                imported[alias.asname or alias.name] = alias.name
    rules = {
        "AsyncSession": "sync_session_class",
        "async_sessionmaker": "sync_session_class",
        "sessionmaker": "class_",
        "Session": None,
    }
    offenders: list[str] = []

    def visit(node, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                name = imported.get(func.id)
            elif isinstance(func, ast.Attribute) and func.attr in rules:
                root = func.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                name = func.attr if isinstance(root, ast.Name) and root.id == "sqlalchemy" else None
                name = name or (func.attr if func.attr in imported.values() else None)
            else:
                name = None
            if name in rules:
                keyword = rules[name]
                guarded = keyword is not None and any(
                    k.arg == keyword and _guarded_value(k.value) for k in node.keywords
                )
                if not guarded and (rel, function) not in _SESSION_GATE_ALLOWED:
                    offenders.append(f"{rel}:{node.lineno} {name}( in {function}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return offenders


async def test_every_app_session_construction_is_guarded():
    """A plain SQLAlchemy session in app/ would run outside the fence.
    Every constructor must name RestoreGuardedSession, or be listed with its reason."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path, _ in python_sources(root):
        offenders += _session_gate_offenders(path.read_text(), str(path.relative_to(root)))
    assert offenders == []


@pytest.mark.parametrize(
    ("source", "flagged"),
    [
        ("from sqlalchemy.ext.asyncio import AsyncSession\nAsyncSession(bind=b)", True),
        (
            "from sqlalchemy.ext.asyncio import AsyncSession\n"
            "from sqlalchemy.orm import Session\n"
            "AsyncSession(bind=b, sync_session_class=Session)",
            True,
        ),
        ("from sqlalchemy.orm import Session\nSession(bind=b)", True),
        ("from sqlalchemy.orm import sessionmaker\nsessionmaker(bind=e)", True),
        ("from sqlalchemy.ext.asyncio import async_sessionmaker\nasync_sessionmaker(e)", True),
        ("import sqlalchemy.orm\nsqlalchemy.orm.Session(bind=b)", True),
        (
            "from sqlalchemy.ext.asyncio import AsyncSession\n"
            "AsyncSession(bind=b, sync_session_class=RestoreGuardedSession)",
            False,
        ),
        (
            "from sqlalchemy.orm import sessionmaker\n"
            "sessionmaker(bind=e, class_=app_db.RestoreGuardedSession)",
            False,
        ),
        ("def f(sessionmaker):\n    return sessionmaker()", False),
    ],
)
async def test_session_gate_catches_unguarded_constructors(source, flagged):
    assert bool(_session_gate_offenders(source, "app/synthetic.py")) is flagged


async def test_side_session_refuses_while_a_generation_is_pending(client):
    """Item 1: the portable/move-out side-session construction refuses like any ordinary one."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import RestoreGuardedSession

    case = await _seed(client, "side-session@example.com")
    async with _observer() as session:
        session.add(
            RestoreReplay(
                target_family_id=uuid.uuid4(),
                generation=uuid.uuid4(),
                state="pending",
                checkpoint="restored",
            )
        )
        await session.commit()
    bind = db.SessionLocal.kw["bind"]
    with pytest.raises(RestoreReplayPendingError):
        async with AsyncSession(
            bind=bind, expire_on_commit=False, sync_session_class=RestoreGuardedSession
        ) as reading:
            await reading.get(Family, case.family_id)


async def test_raw_connection_after_a_refusal_is_refused(client, monkeypatch):
    """Item 9: after an after_begin refusal, ``session.connection()`` is refused too."""
    case, _ = await _restored_case(client, monkeypatch, "raw-conn@example.com", "v1")
    async with db.SessionLocal() as session:
        with pytest.raises(RestoreReplayPendingError):
            await session.get(Family, case.family_id)
        with pytest.raises(RestoreReplayPendingError):
            await session.connection()
        await session.rollback()
        with pytest.raises(RestoreReplayPendingError):  # A NEW transaction re-checks.
            await session.connection()


async def test_middleware_refusal_carries_security_headers():
    """Item 10: a refusal answered by the outermost RestoreGateMiddleware gets the same
    baseline headers SecurityHeadersMiddleware would add."""
    from httpx import ASGITransport, AsyncClient

    from app.api.restore_gate import RestoreGateMiddleware

    async def raising_app(scope, receive, send):
        raise RestoreReplayPendingError()

    transport = ASGITransport(app=RestoreGateMiddleware(raising_app))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/me")
        public = await document_content(client, "z" * 43)
    assert response.status_code == 503
    assert response.json() == REPLAY_BODY
    assert response.headers["retry-after"] == "5"
    for result in (response, public):
        assert result.headers["x-content-type-options"] == "nosniff"
        assert result.headers["x-frame-options"] == "DENY"
        assert result.headers["referrer-policy"] == "no-referrer"
        assert "no-store" in result.headers["cache-control"]
    assert public.status_code == 404


async def test_restore_status_lists_markers_and_blocking_requests(
    client, monkeypatch, capsys, mail
):
    # The export notice is mailed on GET /backup; keep it out of captured stdout.
    """Item 7: the operator view works while ordinary sessions refuse, names the open
    requests blocking verification, and exits 1 until every generation is complete."""
    from app import cli

    case = await _retrying_restore(client, monkeypatch, "status@example.com")
    assert await resume_restore_replays() == 0
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    with pytest.raises(SystemExit) as exc:
        await cli._restore_status(cli.build_parser().parse_args(["restore-status"]))
    assert exc.value.code == 1
    import json

    out = json.loads(capsys.readouterr().out)
    row = next(item for item in out if item["family_id"] == str(case.family_id))
    assert (row["state"], row["last_error"], row["complete"]) == (
        "failed",
        "replay_incomplete",
        False,
    )
    async with _observer() as session:
        open_ids = {
            str(r.id)
            for r in await session.scalars(
                select(ErasureRequest).where(ErasureRequest.status != "completed")
            )
        }
    assert {item["id"] for item in row["blocking_requests"]} == open_ids != set()
    assert all(set(item) == {"id", "via", "status"} for item in row["blocking_requests"])


async def test_marker_read_uses_the_partial_index(client):
    """Item 6: the per-transaction predicate is the partial index's own predicate, so the
    planner reads only unfinished generations."""
    from sqlalchemy import select as sa_select

    from app.models.restore_replay import INCOMPLETE_SQL

    index = next(ix for ix in RestoreReplay.__table__.indexes if ix.name.endswith("incomplete"))
    assert str(index.dialect_options["postgresql"]["where"]) == INCOMPLETE_SQL
    assert str(index.dialect_options["sqlite"]["where"]) == INCOMPLETE_SQL
    async with _observer() as session:
        compiled = sa_select(restore.replay_incomplete_predicate()).compile(
            session.bind, compile_kwargs={"literal_binds": True}
        )
        plan = await session.execute(text_plan(str(compiled)))
        details = " ".join(str(row[-1]) for row in plan)
    assert "ix_restore_replays_incomplete" in details


def text_plan(sql):
    from sqlalchemy import text

    return text("EXPLAIN QUERY PLAN " + sql)


async def test_readyz_checks_replay_before_kms(client, monkeypatch):
    health = _ready(monkeypatch)
    case, _ = await _restored_case(client, monkeypatch, "readyz@example.com", "v1")
    for path in ("/readyz", "/health/ready"):
        response = await client.get(path)
        assert response.status_code == 503
        assert response.json() == {"detail": "restore replay incomplete"}
    assert health.kms_ready.calls["n"] == 0
    for path in ("/healthz", "/health"):
        assert (await client.get(path)).status_code == 200
    assert await resume_restore_replays() == 1
    assert (await client.get("/readyz")).json()["status"] == "ready"
    assert health.kms_ready.calls["n"] == 1


async def test_pending_generation_is_a_pending_erasure_subject(client):
    """The ONE report decision includes the family's unfinished generation (the root)."""
    from app.services.erasure.guard import subject_erasure_pending

    case = await _seed(client, "subject@example.com")
    async with _observer() as session:
        assert not await subject_erasure_pending(
            session, family_id=case.family_id, member_id=case.alice
        )
        session.add(
            RestoreReplay(
                target_family_id=case.family_id,
                generation=uuid.uuid4(),
                state="complete",
                checkpoint="restored",  # An invalid combination never means allow.
            )
        )
        await session.flush()
        assert await subject_erasure_pending(
            session, family_id=case.family_id, member_id=case.alice
        )
        await session.rollback()


async def test_restore_replay_is_installation_state_excluded_everywhere():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES, BACKUP_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.services.retention import RETENTION_RULES

    assert "restore_replays" in BACKUP_EXCLUDED_TABLES
    assert "restore_replays" in ARCHIVE_EXCLUDED_TABLES
    assert "restore_replays" not in ARCHIVE_TABLES
    assert all(model.__tablename__ != "restore_replays" for model, _, _ in BACKUP_TABLES)
    rule = RETENTION_RULES["restore_replays"]
    assert rule.action == "kept"
    assert not RestoreReplay.__table__.foreign_keys
    assert "family_id" not in RestoreReplay.__table__.c


async def test_restore_lock_key_is_one_two_integer_pair():
    from app.security.locks import RESTORE_REPLAY_LOCK_KEY

    assert RESTORE_REPLAY_LOCK_KEY == (7400, 2)
    assert restore._SHARED_SQL.text.count(":namespace") == 1
    assert restore._EXCLUSIVE_SQL.text.count(":resource") == 1
    assert "hashtext" not in restore._SHARED_SQL.text + restore._EXCLUSIVE_SQL.text


# ── Regressions (2)─────────────────────────────────────────────────────────────────────


async def test_a_family_filter_never_reads_another_familys_pending_generation(client):
    """With family A complete and family B pending, A is not pending.
    The OR chain is parenthesised, so the family filter binds to the whole condition."""
    from sqlalchemy import select as sa_select

    from app.services.erasure.guard import pending_erasure_predicate, subject_erasure_pending

    case = await _seed(client, "two-families@example.com")
    other = uuid.uuid4()
    async with _observer() as session:
        session.add_all(
            [
                RestoreReplay(
                    target_family_id=case.family_id,
                    generation=uuid.uuid4(),
                    state="complete",
                    checkpoint="verified",
                    completed_at=datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC),
                ),
                RestoreReplay(
                    target_family_id=other,
                    generation=uuid.uuid4(),
                    state="pending",
                    checkpoint="restored",
                ),
            ]
        )
        await session.flush()
        assert not await session.scalar(
            sa_select(restore.replay_incomplete_predicate(case.family_id))
        )
        assert await session.scalar(sa_select(restore.replay_incomplete_predicate(other)))
        assert await session.scalar(sa_select(restore.replay_incomplete_predicate()))
        assert not await session.scalar(
            sa_select(pending_erasure_predicate(family_id=case.family_id))
        )
        assert not await subject_erasure_pending(
            session, family_id=case.family_id, member_id=case.alice
        )
        await session.rollback()


async def test_a_cancelled_gate_check_is_remembered_as_busy(client, monkeypatch):
    """A check that ends in a non-refusal (cancelled or timed out) never
    stores that exception as the transaction's verdict: it is busy until rollback."""
    case = await _seed(client, "cancelled-gate@example.com")
    real = restore.check_serving_gate

    def cancelled(session, connection):
        raise asyncio.CancelledError()

    monkeypatch.setattr(restore, "check_serving_gate", cancelled)
    async with db.SessionLocal() as session:
        with pytest.raises(asyncio.CancelledError):
            await session.get(Family, case.family_id)
        monkeypatch.setattr(restore, "check_serving_gate", real)
        with pytest.raises(RestoreGateBusyError):
            await session.connection()
        with pytest.raises(RestoreGateBusyError):
            await session.get(Family, case.family_id)
        await session.rollback()
        assert await session.get(Family, case.family_id) is not None


async def test_readiness_checkout_is_bounded(monkeypatch):
    """A readiness probe that cannot get a connection is "not ready"
    within the fence bound, not the pool's own timeout and never an unmapped error."""
    import time

    from fastapi import HTTPException

    from app.api import health

    class StalledEngine:
        def connect(self):
            class _Conn:
                async def __aenter__(self):
                    await asyncio.Event().wait()

                async def __aexit__(self, *exc):
                    return False

            return _Conn()

    monkeypatch.setattr(health, "engine", StalledEngine())
    monkeypatch.setattr(restore, "RESTORE_GATE_ADMISSION_SECONDS", 0.05)
    started = time.monotonic()
    with pytest.raises(HTTPException) as refused:
        await health.readyz(redis=None)
    assert (refused.value.status_code, refused.value.detail) == (503, "database busy")
    assert time.monotonic() - started < 1.0


async def test_sse_revocation_check_is_bounded(client, monkeypatch):
    """The heartbeat's revocation check cannot hang on a saturated pool;
    a timeout there ends the stream (busy), never an unmapped error."""
    import time

    from app.api import events as events_api

    monkeypatch.setattr(restore, "RESTORE_GATE_ADMISSION_SECONDS", 0.05)
    real = db.SessionLocal

    class Stalled:
        kw = real.kw

        def __call__(self):
            session = real()

            async def stalled(*args, **kwargs):
                await asyncio.Event().wait()

            session.connection = stalled
            return session

    monkeypatch.setattr(db, "SessionLocal", Stalled())
    from app.services.sessions import SessionAuthority
    from app.services.sse_tickets import StreamGrant

    authority = SessionAuthority(
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        device_id=uuid.uuid4(),
        device_epoch=0,
        token_version=0,
        realm="user",
        region="eu",
        issuer="https://app.eu.example.org",
        audience="dossiermd:eu:user",
        deployment_epoch=uuid.uuid4(),
        browser_context_id=None,
        browser_epoch=None,
    )
    started = time.monotonic()
    # The open stream's shared check maps a saturated pool to the busy refusal, which ends
    # the stream with its recovery frame.
    assert await events_api._current_scope(StreamGrant(authority, frozenset())) == (
        RestoreGateBusyError.code,
        RestoreGateBusyError.retry_after_seconds,
    )
    with pytest.raises(RestoreGateBusyError):
        await restore.bounded_connection(db.SessionLocal())
    assert time.monotonic() - started < 1.0
