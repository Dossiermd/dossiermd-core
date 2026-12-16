"""Generator mechanics use current writers here."""

import hashlib
import json
import zipfile

import pytest
from sqlalchemy import delete

from tests.restore_helpers import replay_restored, restore_in_scope

pytestmark = pytest.mark.usefixtures("host_restore_runner")


async def test_historical_v1_capture_has_db_bytes_before_v2_offload(
    db_session, monkeypatch, tmp_path
):
    from sqlalchemy import select
    from sqlalchemy.orm import undefer

    from app.backup import archive
    from app.models.document import Document
    from scripts.generate_backup_corpus import emit_corpus

    original = archive.create_backup

    async def observed_v1(session, family_id, principal):
        # The pre-package v1 writer reads this column directly (it cannot hydrate
        # FS bytes). Observe the real source row, then execute the real writer.
        document = await session.scalar(
            select(Document).options(undefer(Document.content_ciphertext))
        )
        assert document.storage_backend == "db" and document.content_ciphertext
        return await original(session, family_id, principal)

    monkeypatch.setattr(archive, "create_backup", observed_v1)
    await emit_corpus(db_session, tmp_path, mode="pre-package", source_revision="host-control")
    with zipfile.ZipFile(tmp_path / "v2.zip") as source:
        manifest = json.loads(source.read("manifest.json"))
        assert manifest["tables"]["documents"][0]["storage_backend"] == "fs"


def test_pre_package_generator_refuses_an_attached_or_wrong_checkout(tmp_path):
    from scripts.generate_backup_corpus import pre_package_revision

    (tmp_path / ".git").mkdir()
    head = tmp_path / ".git/HEAD"
    revision = "a" * 40
    for value in ["ref: refs/heads/current", "f" * 40]:
        head.write_text(value + "\n")
        with pytest.raises(ValueError, match="detached worktree at the old-writer revision"):
            pre_package_revision(tmp_path, revision)
    head.write_text(revision + "\n")
    with pytest.raises(ValueError, match="full 40-character"):
        pre_package_revision(tmp_path, "a" * 8)
    assert pre_package_revision(tmp_path, revision) == revision


@pytest.mark.parametrize("version", ["v1", "v2"])
async def test_synthetic_frozen_generator_emits_recoverable_hash_manifest(
    db_session, monkeypatch, tmp_path, version
):
    from app.config import get_settings
    from scripts.generate_backup_corpus import emit_corpus

    # This checks mechanics with this writer, never labels the result a frozen artifact.
    settings = get_settings()
    previous = (settings.blob_backend, settings.blob_fs_root)
    metadata = await emit_corpus(
        db_session,
        tmp_path / "control",
        mode="pre-package",
        source_revision="current-writer-host-control",
    )
    assert (settings.blob_backend, settings.blob_fs_root) == previous
    path = tmp_path / "control" / ("v1.json" if version == "v1" else "v2.zip")
    detail = metadata["artifacts"][version]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == detail["sha256"]
    assert "old_master_key_b64" not in metadata
    await assert_generated_recovery(db_session, path, metadata, detail, monkeypatch)


async def assert_generated_recovery(session, path, metadata, detail, monkeypatch):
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
    assert await replay_restored(session) == 1  # The restore/replay fence before export.
    for fmt in ["json", "fhir"]:
        payload = await export_family(
            session, family_id, Principal.worker("generator-control"), fmt=fmt
        )
        assert all(text in json.dumps(payload) for text in detail["medical_plaintexts"])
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
            assert all(text in records and text in shards for text in detail["medical_plaintexts"])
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
    metadata = await emit_corpus(db_session, tmp_path, mode="largest", limits=limits)
    with (tmp_path / "backup.zip").open("rb") as source:
        inventory = inventory_zip(source, BackupLimits(**limits))
    assert sum(e.decoded_bytes for e in inventory.entries) == limits["max_decoded_bytes"]
    assert max(e.decoded_bytes for e in inventory.entries) == limits["max_member_bytes"]
    assert metadata["actual_inventory"]["decoded_bytes"] == limits["max_decoded_bytes"]
    await assert_generated_recovery(
        db_session, tmp_path / "backup.zip", metadata, metadata, monkeypatch
    )
