"""The rollup sweep, archive import and restore keep their locks and never log values."""

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.security.locks import acquire_family_crypto_lock
from tests.measurement_helpers import ROLLUP_PRINCIPAL
from tests.restore_helpers import backup_bytes, restore_in_scope


async def test_portable_import_requeues_the_rollups(client):
    from tests.test_pg_measurement_rollups import assert_portable_import_requeues_the_rollups

    await assert_portable_import_requeues_the_rollups(client)


@pytest.mark.usefixtures("host_restore_runner")
async def test_restore_takes_family_lock_before_erasure_guard(client, monkeypatch):
    from app.backup import archive
    from tests.test_scaling_backup import _ctx as backup_ctx

    _, family, _, code = await backup_ctx(client, f"lock-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as s:
        blob = await backup_bytes(s, uuid.UUID(family), ROLLUP_PRINCIPAL)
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
