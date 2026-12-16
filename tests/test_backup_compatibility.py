"""Paired emission, bounded failures and honest frozen-corpus prerequisites."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app import db
from app.backup.archive import create_backup_archive, preflight_backup
from app.backup.inventory import inventory_zip, iter_decoded_member, read_bounded_json
from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget
from app.backup.validation import normalize_backup
from app.models.family_key import FamilyKey
from app.security.principal import Principal
from app.services.feature_flags import PolicyActor
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_backup_restore import _seed

pytestmark = pytest.mark.usefixtures("host_restore_runner")


@pytest.mark.security_foundation
def test_worker_descriptor_covers_every_serialized_enum_value():
    from sqlalchemy import Enum

    from app.backup.archive import BACKUP_TABLES, _encode_value
    from app.backup.validation import restore_descriptor

    descriptor = restore_descriptor()
    for model, _, _ in BACKUP_TABLES:
        for column in model.__table__.columns:
            if isinstance(column.type, Enum):
                rule = descriptor[model.__tablename__]["fields"][column.key]
                assert rule["values"] == [_encode_value(v) for v in column.type.enum_class], (
                    model.__tablename__,
                    column.key,
                )


@pytest.mark.security_foundation
async def test_every_enum_survives_emission_worker_bounded_read_and_restore(db_session):
    from sqlalchemy import delete

    from app.backup.archive import restore_backup_archive
    from app.backup.runner import prepare_backup_restore
    from app.models.family import Family
    from tests.backup_enum_cases import seed_all_backup_enums

    seed, expected = await seed_all_backup_enums(db_session)
    spool, _ = await create_backup_archive(db_session, seed.family_id, Principal.worker("enums"))
    await db_session.commit()
    try:
        # Real worker inventory and bounded parent protocol, stepped in-process.
        async with await prepare_backup_restore(spool) as admitted:
            for table in admitted.backup.tables:
                for row in table.rows:
                    for (name, field), (row_id, value) in expected.items():
                        if name == table.model.__tablename__ and row["id"] == row_id:
                            assert row[field] == value
        await db_session.execute(delete(Family).where(Family.id == seed.family_id))
        await db_session.execute(delete(FamilyKey).where(FamilyKey.family_id == seed.family_id))
        await db_session.commit()
        spool.seek(0)
        assert (
            await restore_in_scope(
                restore_backup_archive, db_session, spool, seed.phrase, Principal.worker("enums")
            )
            == seed.family_id
        )
        await db_session.commit()
        from app.backup.archive import BACKUP_TABLES

        models = {m.__tablename__: m for m, _, _ in BACKUP_TABLES}
        for (name, field), (row_id, value) in expected.items():
            assert getattr(await db_session.get(models[name], row_id), field) == value
    finally:
        spool.close()


async def test_backup_emission_is_ciphertext_only_and_paired_reader_accepts(client, monkeypatch):
    family_id, record_id, _ = await _seed(client, "paired-writer@example.com")
    opens = AsyncMock(side_effect=AssertionError("backup opened crypto boundary"))
    monkeypatch.setattr("app.backup.archive.open_family_cipher", opens)
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, family_id, Principal.worker("backup-test"))
    try:
        inventory = inventory_zip(spool, BackupLimits())
        budget = DecodeBudget(10737418240)
        entry = next(e for e in inventory.entries if e.name == "manifest.json")
        manifest = read_bounded_json(
            iter_decoded_member(spool, entry, budget), max_bytes=67108864, max_depth=64
        )
        backup = normalize_backup(
            manifest, member_names=frozenset(e.name for e in inventory.entries) - {"manifest.json"}
        )
        records = next(t for t in backup.tables if t.model.__tablename__ == "medical_records")
        assert records.rows[0]["id"] == record_id
        assert "BACKUPTESTsecretDiagnosis" not in json.dumps(manifest)
        assert opens.call_count == 0
    finally:
        spool.close()


async def test_preflight_manifest_limit_covers_encoded_metadata(client):
    family_id, _, _ = await _seed(client, "bounded-writer@example.com")
    async with db.SessionLocal() as session:
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            await preflight_backup(
                session, family_id, limits=replace(BackupLimits(), max_manifest_bytes=100)
            )


async def test_preflight_exact_manifest_cap_and_one_less(client):
    family_id, _, _ = await _seed(client, "exact-writer@example.com")
    async with db.SessionLocal() as session:
        with await preflight_backup(session, family_id, limits=BackupLimits()) as first:
            size = first.manifest_bytes
        for delta in [0, 1]:
            with await preflight_backup(
                session, family_id, limits=replace(BackupLimits(), max_manifest_bytes=size + delta)
            ) as plan:
                assert plan.manifest_bytes == size
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            await preflight_backup(
                session, family_id, limits=replace(BackupLimits(), max_manifest_bytes=size - 1)
            )


async def test_key_selection_refreshes_presnapshot_identity_map(client):
    family_id, _, _ = await _seed(client, "fresh-key-writer@example.com")
    async with db.SessionLocal() as session:
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
        original = key.recovery_salt
        # An old identity-map image is not the snapshot's authoritative envelope.
        key.__dict__["recovery_salt"] = b"stale-key-image!"
        with await preflight_backup(session, family_id, limits=BackupLimits()) as plan:
            manifest = read_bounded_json(
                iter(lambda: plan.manifest.read(65536), b""), max_bytes=67108864, max_depth=64
            )
        import base64

        assert base64.b64decode(manifest["key"]["recovery_salt"]) == original


pytest_plugins = ["tests.backup_cases"]


@pytest.mark.parametrize("cli_entrypoint", [False, True])
async def test_current_backup_recovers_with_new_master_through_cli_and_exports(
    backup_case, cli_entrypoint, monkeypatch, tmp_path, capsys
):
    """Current-writer control; does not stand in for the missing frozen corpus."""
    import zipfile

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import cli
    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive
    from app.services.erasure.ledger import ReapplySummary

    case = backup_case
    manifest = case.manifest
    documents = manifest.get("tables", manifest).get("documents", [])
    if manifest["format"].endswith("v2"):
        documents[0]["scan_status"] = "clean"
    if cli_entrypoint:
        path = tmp_path / "backup"
        path.write_bytes(case.encode(manifest))
        factory = async_sessionmaker(case.destination.bind, expire_on_commit=False)
        monkeypatch.setattr(cli, "SessionLocal", factory)
        # The restore coordinator replays and verifies on the same database.
        monkeypatch.setattr("app.db.SessionLocal", factory)

        async def reapply(**kwargs):
            return ReapplySummary(inserted=0, families=0, persons=0, logins=0)

        monkeypatch.setattr("app.services.erasure.ledger.reapply_erasures", reapply)
        await cli._restore(
            cli.build_parser().parse_args(
                ["restore", "--in", str(path), "--recovery-code", case.phrase]
            )
        )
        assert "restored family" in capsys.readouterr().err
    else:
        await case.restore(manifest)
        await case.destination.commit()
        assert (
            await replay_restored(case.destination) == 1
        )  # The restore/replay fence before exports.
    assert await case.medical_history_matches()
    for fmt in ["json", "fhir"]:
        payload = await export_family(
            case.destination, case.family_id, Principal.worker("recovery-export"), fmt=fmt
        )
        assert "Synthetic condition" in json.dumps(payload)
        await case.destination.commit()
    spool, _ = await build_portable_archive(
        case.destination,
        case.family_id,
        Principal.worker("recovery-export"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            assert "Synthetic condition" in archive.read("data/records.json").decode()
            shards = [
                name for name in archive.namelist() if name.startswith("viewer/data/records-")
            ]
            assert shards
            assert any(b"Synthetic condition" in archive.read(name) for name in shards)
            assert archive.read("index.html")
    finally:
        spool.close()


@pytest.mark.parametrize("field", ["max_members", "max_member_bytes", "max_decoded_bytes"])
async def test_preflight_document_caps_are_paired_and_exact(backup_case, field):
    # A ciphertext-only preflight can inspect the source with the destination KMS
    # installed: opening the source DEK would fail, so successful admission proves
    # there is no dependency on the retired master key.
    async with db.SessionLocal() as session:
        with await preflight_backup(session, backup_case.family_id, limits=BackupLimits()) as plan:
            member = next(iter(plan.extents.values()))[1]
            value = {
                "max_members": 2,
                "max_member_bytes": member,
                "max_decoded_bytes": plan.manifest_bytes + member,
            }[field]
        for delta in [0, 1]:
            with await preflight_backup(
                session,
                backup_case.family_id,
                limits=replace(BackupLimits(), **{field: value + delta}),
            ):
                pass
        with pytest.raises(BackupValidationError, match="input_limit_exceeded"):
            await preflight_backup(
                session, backup_case.family_id, limits=replace(BackupLimits(), **{field: value - 1})
            )
