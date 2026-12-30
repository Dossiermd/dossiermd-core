"""Explicit in-process data-path transport; never container-isolation evidence."""

import io
import json
import zipfile
from collections import deque
from contextlib import contextmanager
from dataclasses import replace

import pytest
from greenlet import GreenletExit, greenlet

from app.backup.limits import BackupLimits, BackupValidationError
from app.backup.runner import RestoreProfile, receive_inventory
from app.backup.validation import (
    RESTORE_POLICIES,
    BackupAdmission,
    read_envelope,
    restore_descriptor,
)
from restore_runner.graph import check_manifest, check_row
from restore_runner.protocol import OPERATION, frame, read_frame
from restore_runner.worker import run


class HostRestoreRunner:
    profile = replace(RestoreProfile(), spool_bytes=128 * 1024 * 1024)

    def __init__(self, *, directory, **kwargs):
        self.directory = directory
        self.worker = None

    async def run(self, source, sink):
        # A greenlet steps the synchronous worker between protocol frames on
        # this thread. No subprocess, rlimits, credentials or runtime fallback.
        incoming = deque()

        def worker_receive():
            if not incoming:
                raise AssertionError("worker requested an unprovided frame")
            return read_frame(io.BytesIO(incoming.popleft()))

        def worker_send(kind, data):
            self.worker.parent.switch(frame(kind, data))

        def worker_main():
            try:
                run(worker_receive, worker_send)
            except BackupValidationError as exc:
                worker_send(b"X", exc.code.encode("ascii"))

        self.worker = greenlet(worker_main)

        async def receive():
            raw = self.worker.switch()
            if self.worker.dead:
                raise BackupValidationError()
            return read_frame(io.BytesIO(raw))

        async def send(kind, data):
            incoming.append(frame(kind, data))

        source.seek(0, 2)
        descriptor = restore_descriptor()
        await send(
            b"J",
            json.dumps(
                {"operation": OPERATION, "size": source.tell(), "descriptor": descriptor}
            ).encode(),
        )
        result = await receive_inventory(source, sink, receive, send)
        self.worker.switch()  # Consume the final acknowledgement.
        assert self.worker.dead and not incoming
        return result

    async def close(self):
        if self.worker is not None and not self.worker.dead:
            self.worker.throw(GreenletExit)


@pytest.fixture
def host_restore_runner(monkeypatch, tmp_path_factory, request):
    from app.backup import runner

    directory = tmp_path_factory.mktemp("operator-restore") / "spool"
    monkeypatch.setattr(
        runner,
        "OperatorRestoreRunner",
        lambda **kwargs: HostRestoreRunner(directory=directory, **kwargs),
    )


async def backup_bytes(session, family_id, principal) -> bytes:
    """The family's encrypted backup, as the file an operator would keep."""
    from app.backup.archive import create_backup_archive

    spool, _ = await create_backup_archive(session, family_id, principal)
    with spool:
        return spool.read()


def unpack_backup(raw: bytes) -> tuple[dict, dict[str, bytes]]:
    """A backup's manifest, with its rows under ``tables``, and its files, by name."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(members.pop("manifest.json"))
    manifest["tables"] = {
        table: [json.loads(line) for line in members.pop(f"tables/{table}.jsonl", b"").splitlines()]
        for table in manifest["counts"]
    }
    return manifest, members


def split_manifest(manifest: dict) -> tuple[dict, dict[str, list[dict]]]:
    """The manifest as the file holds it, and its rows. Counts, and the header fields that a
    small test manifest leaves out, are filled in."""
    header = {name: value for name, value in manifest.items() if name != "tables"}
    header.setdefault("created_at", "2026-01-15T12:00:00+00:00")
    header["key"] = {"kc_std": None, "kc_priv": None, **header["key"]}
    tables = manifest["tables"]
    header["counts"] = dict.fromkeys(RESTORE_POLICIES, 0) | {
        table: len(rows) for table, rows in tables.items() if rows or table not in RESTORE_POLICIES
    }
    return header, tables


def pack_backup(manifest: dict, blobs: dict[str, bytes]) -> bytes:
    """The reverse of ``unpack_backup``, for a test that edited the manifest."""
    header, tables = split_manifest(manifest)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        archive.writestr("manifest.json", json.dumps(header))
        for table, rows in tables.items():
            if rows:
                archive.writestr(
                    f"tables/{table}.jsonl", "".join(json.dumps(row) + "\n" for row in rows)
                )
        for name, data in blobs.items():
            archive.writestr(name, data)
    return result.getvalue()


def child_check(manifest: dict) -> None:
    """The field checks that the isolated child makes on a manifest and its rows."""
    header, tables = split_manifest(manifest)
    descriptor = restore_descriptor()
    for table in check_manifest(header, descriptor):
        for row in tables[table]:
            check_row(row, descriptor[table])


def admit(manifest: dict, member_names=frozenset()):
    """The restore's own checks on rows held in memory, without a ZIP or a runner."""
    header, tables = split_manifest(manifest)
    family_id, _, _ = read_envelope(header)
    admission = BackupAdmission(family_id, BackupLimits())
    for table in admission.counts:
        for row in tables.get(table, []):
            admission.add(table, row)
    if admission.files != set(member_names):
        raise BackupValidationError()
    return admission.finish(header, lambda table: tables.get(table, []))


async def replay_restored(session=None) -> int:
    """Deliberately complete the restore/replay fence after a committed test restore.

    Runs the real coordinator (real ledger replay + verification); never marks a generation
    complete by hand. Call it with the restoring session committed and idle. ``session``
    names the database when it is not ``app.db.SessionLocal``'s (a bare ``db_session``):
    the coordinator then runs on guarded sessions over that same bind.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.db as app_db
    from app.services.erasure.restore import resume_restore_replays

    if session is None:
        return await resume_restore_replays()
    original = app_db.SessionLocal
    app_db.SessionLocal = async_sessionmaker(
        session.bind, expire_on_commit=False, sync_session_class=app_db.RestoreGuardedSession
    )
    try:
        return await resume_restore_replays()
    finally:
        app_db.SessionLocal = original


@contextmanager
def opened_backup(backup, phrase):
    """The keys the recovery phrase opens, installed as the restore installs them."""
    from app.backup.archive import _unwrap_v3_recovery_sync
    from app.security.grant_context import with_vault_bundle

    bundle = _unwrap_v3_recovery_sync(
        backup.family_id,
        phrase,
        backup.recovery_salt,
        backup.recovery_wrapped_dek,
        backup.tno_key_metadata,
    )
    try:
        with with_vault_bundle(bundle):
            yield
    finally:
        bundle.zeroize()


async def hold_restored_keys(session, family_id, phrase):
    """A device that opened the restored family with its recovery phrase holds its keys."""
    from sqlalchemy import select

    from app.models.family_key import FamilyKey
    from app.security.opaque import unwrap_recovery_v4
    from tests.device_transport import Device

    key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    raw = unwrap_recovery_v4(family_id, phrase, key.recovery_wrapped_dek)
    Device("restored@example.com", "", family_id, b"", b"").hold(family_id, key.key_epoch, raw)


def offline_recovery(session=None):
    """The explicit recovery scope a direct restore caller must hold.

    ``session`` names the database being restored into when it is not ``app.db.SessionLocal``
    (a bare ``db_session``); SQLite recovery runs under the test-only gate (conftest).
    """
    from app.services.erasure.restore import recovery_scope

    return recovery_scope(bind=None if session is None else session.bind)


async def restore_in_scope(restore, session, *args, **kwargs):
    """Run one direct restore entrance inside ``offline_recovery``.

    The scope ends with the call: the caller's later commit is the modelled crash boundary,
    and a guarded reader then needs ``replay_restored()`` before it may read again.
    """
    from app.db import RestoreGuardedSession
    from app.services.erasure.restore import bind_recovery_lease, drop_recovery_lease

    async with offline_recovery(session):
        # A guarded session joins the lease it is CONSTRUCTED under; this one was built before
        # the scope opened (a pg_client session), so bind it for the call, as if built inside.
        guarded = isinstance(session.sync_session, RestoreGuardedSession)
        if guarded:
            bind_recovery_lease(session.sync_session)
        try:
            return await restore(session, *args, **kwargs)
        finally:
            if guarded:
                drop_recovery_lease(session.sync_session)
