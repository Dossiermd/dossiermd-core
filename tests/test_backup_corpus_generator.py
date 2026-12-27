"""Generator mechanics use current writers here."""

import hashlib
import json
import zipfile
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete

from tests.restore_helpers import replay_restored, restore_in_scope

pytestmark = pytest.mark.usefixtures("host_restore_runner")


async def assert_generated_recovery(session, path, metadata, monkeypatch):
    import uuid

    from app.backup.archive import restore_backup_archive
    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive
    from app.models.family import Family
    from app.models.family_key import FamilyKey
    from app.security import boundary
    from app.security.kms import LocalKMS
    from app.security.principal import Principal
    from app.services.feature_flags import PolicyActor

    family_id = uuid.UUID(metadata["family_id"])
    await session.execute(delete(Family).where(Family.id == family_id))
    await session.execute(delete(FamilyKey).where(FamilyKey.family_id == family_id))
    await session.commit()
    destination = hashlib.sha256(
        b"dossiermd/backup-corpus/synthetic/destination-master/v1"
    ).digest()
    assert destination != hashlib.sha256(metadata["source_master_key_label"].encode()).digest()
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(destination))
    with path.open("rb") as source:
        assert (
            await restore_in_scope(
                restore_backup_archive,
                session,
                source,
                metadata["recovery_code"],
                Principal.worker("generator-control"),
            )
            == family_id
        )
    await session.commit()
    # Only a restore opens a family whose key the server holds, so the exports below pose as one.
    monkeypatch.setattr("app.services.erasure.restore.require_recovery_lease", AsyncMock())
    assert await replay_restored(session) == 1  # The restore/replay fence before export.
    for fmt in ["json", "fhir"]:
        payload = await export_family(
            session, family_id, Principal.worker("generator-control"), fmt=fmt
        )
        assert all(text in json.dumps(payload) for text in metadata["medical_plaintexts"])
        await session.commit()
    spool, _ = await build_portable_archive(
        session,
        family_id,
        Principal.worker("generator-control"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            records = archive.read("data/records.json").decode()
            shards = b"".join(
                archive.read(n) for n in archive.namelist() if n.startswith("viewer/data/records-")
            ).decode()
            assert all(
                text in records and text in shards for text in metadata["medical_plaintexts"]
            )
            assert any(
                archive.read(n) == b"Synthetic private file\n"
                for n in archive.namelist()
                if n.startswith("documents/") and not n.endswith("/")
            )
    finally:
        spool.close()


async def test_largest_generator_fills_exact_decoded_ceiling_with_bounded_members(
    db_session, monkeypatch, tmp_path
):
    from app.backup.inventory import inventory_zip
    from app.backup.limits import BackupLimits
    from app.config import get_settings
    from scripts.generate_backup_corpus import PRODUCTION_BACKUP_LIMITS, emit_corpus

    assert PRODUCTION_BACKUP_LIMITS == {
        name: getattr(BackupLimits(), name) for name in PRODUCTION_BACKUP_LIMITS
    }
    limits = {
        **PRODUCTION_BACKUP_LIMITS,
        "max_decoded_bytes": 3 * 1024**2,
        "max_member_bytes": 1024**2,
        "max_manifest_bytes": 65536,
    }
    # Only a restore opens a family whose key the server holds, so the generator poses as one.
    monkeypatch.setattr("app.services.erasure.restore.require_recovery_lease", AsyncMock())
    settings = get_settings()
    previous = (settings.blob_backend, settings.blob_fs_root)
    metadata = await emit_corpus(db_session, tmp_path, limits=limits)
    assert (settings.blob_backend, settings.blob_fs_root) == previous
    assert hashlib.sha256((tmp_path / "backup.zip").read_bytes()).hexdigest() == metadata["sha256"]
    with (tmp_path / "backup.zip").open("rb") as source:
        inventory = inventory_zip(source, BackupLimits(**limits))
    assert sum(e.decoded_bytes for e in inventory.entries) == limits["max_decoded_bytes"]
    assert max(e.decoded_bytes for e in inventory.entries) == limits["max_member_bytes"]
    assert metadata["actual_inventory"]["decoded_bytes"] == limits["max_decoded_bytes"]
    await assert_generated_recovery(db_session, tmp_path / "backup.zip", metadata, monkeypatch)
