"""Frozen pre-package and configured-largest CLI/copy-of-record release gates."""

import base64
import hashlib
import json
import os
import re
import sys
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.backup.archive import BACKUP_TABLES, _table_select, restore_backup_archive
from app.security.kms import LocalKMS
from app.security.principal import Principal
from tests.restore_helpers import restore_in_scope
from tests.restore_runtime_observer import SPOOL_METADATA_SLACK_BYTES

pytestmark = [pytest.mark.pg, pytest.mark.security_foundation]


def frozen_corpus(version, *, required=False):
    largest = version == "largest"
    variable = "DM_TEST_LARGEST_BACKUP_CORPUS" if largest else "DM_TEST_FROZEN_BACKUP_CORPUS"
    configured = os.environ.get(variable)
    root = Path(configured) if configured else Path(__file__).parent / "fixtures/backup_corpus"
    artifact = root / ("backup.zip" if largest else "v1.json" if version == "v1" else "v2.zip")
    if (
        (largest and not configured)
        or not (root / "expected.json").is_file()
        or not artifact.is_file()
    ):
        reason = (
            f"{version} recovery corpus input is absent; run scripts/generate_backup_corpus.py "
            f"and provision {variable} (see tests/fixtures/backup_corpus/README.md)"
        )
        flag = (
            "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS"
            if largest
            else "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS"
        )
        if required or os.environ.get("DM_TEST_REQUIRE_BACKUP_CORPUS") or os.environ.get(flag):
            pytest.fail(reason)
        pytest.skip(reason)
    # Present but malformed metadata or digest mismatches are always failures.
    expected = json.loads((root / "expected.json").read_text())
    if version == "largest":
        from app.backup.limits import BackupLimits

        detail = expected
        limits = BackupLimits()
        ceiling = {
            name: getattr(limits, name)
            for name in (
                "max_members",
                "max_manifest_bytes",
                "max_member_bytes",
                "max_decoded_bytes",
            )
        }
        assert expected["configured_support_ceiling"] == ceiling, (
            "require the production-profile corpus"
        )
        assert expected["actual_inventory"]["decoded_bytes"] == limits.max_decoded_bytes
        assert expected["actual_inventory"]["largest_member_bytes"] == limits.max_member_bytes
    else:
        assert re.fullmatch(r"[0-9a-f]{40}", expected["source_revision"])
        detail = expected["artifacts"][version]
    digest = hashlib.sha256()
    with artifact.open("rb") as source:
        while raw := source.read(65536):
            digest.update(raw)
    assert digest.hexdigest() == detail["sha256"]
    return artifact, expected, detail


@pytest.mark.parametrize("version", ["v1", "v2", "largest"])
@pytest.mark.parametrize("cli", [False, True])
async def test_frozen_backup_restores_under_new_key_then_exports(
    version, cli, monkeypatch, tmp_path, recovery_corpus, pg_race
):
    import asyncio

    from app.security import boundary

    artifact, expected, detail = recovery_corpus
    destination_key = hashlib.sha256(
        b"dossiermd/backup-corpus/synthetic/destination-master/v1"
    ).digest()
    assert destination_key != hashlib.sha256(expected["source_master_key_label"].encode()).digest()
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(destination_key))
    family_id = uuid.UUID(expected["family_id"])
    url = os.environ["DM_TEST_DATABASE_URL"]
    assert url.startswith("postgresql+asyncpg://")
    image = os.environ["DM_TEST_RESTORE_RUNNER_IMAGE"]
    monkeypatch.setenv("DM_RESTORE_RUNNER_IMAGE", image)
    monkeypatch.setenv("DM_RESTORE_SPOOL_DIR", str(tmp_path / "spool"))
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    blob_root = tmp_path / "destination-blobs"
    blob_root.mkdir()
    monkeypatch.setenv("DM_BLOB_FS_ROOT", str(blob_root))
    monkeypatch.setenv("DM_MASTER_KEY", base64.b64encode(destination_key).decode())
    monkeypatch.setenv("DM_TEST_RECOVERY_CODE", expected["recovery_code"])
    monkeypatch.setenv(
        "DM_TEST_RESTORE_EVIDENCE_DIR",
        os.environ.get("DM_TEST_RESTORE_EVIDENCE_DIR", str(tmp_path / "evidence")),
    )
    env = dict(
        os.environ, DM_DATABASE_URL=url, DM_MASTER_KEY=base64.b64encode(destination_key).decode()
    )

    async def command(*arguments):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.cli",
            *arguments,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        error = await process.stderr.read(4097)
        assert len(error) <= 4096
        assert await process.wait() == 0, "recovery/export CLI refused synthetic corpus"

    from app.models.family import Family
    from app.models.family_key import FamilyKey

    async with factory() as session:
        assert await session.get(Family, family_id) is None, "corpus destination must be fresh"
    try:
        if cli:
            from tests.restore_runtime_cases import AdversarialRestoreCase
            from tests.restore_runtime_observer import measure_adversarial_restore

            case = AdversarialRestoreCase(
                f"corpus-{version}", lambda: artifact.open("rb"), "success"
            )
            proof = await measure_adversarial_restore(case, entrypoint="cli")
            assert proof["exit_code"] == 0
            assert proof["parent_peak_rss_bytes"] <= 2147483648
            assert proof["runner_tree_peak_memory_bytes"] <= 2147483648
            assert proof["runner_tree_cpu_seconds"] <= 300
            assert proof["combined_wall_seconds"] <= 605
            assert proof["spool_reserved_peak_bytes"] <= 10737418240
            assert (
                proof["spool_allocated_peak_bytes"]
                <= proof["spool_reserved_peak_bytes"] + SPOOL_METADATA_SLACK_BYTES
            )
            assert proof["spool_written_peak_bytes"] <= proof["spool_reserved_peak_bytes"]
            assert proof["child_tmp_peak_bytes"] <= 268435456
            assert proof["unwrap_calls"] >= 1 and proof["kdf_calls"] >= 1
            assert proof["remaining_spools"] == proof["live_children"] == 0
        else:
            with artifact.open("rb") as source:
                async with factory() as session:
                    restored = await restore_in_scope(
                        restore_backup_archive,
                        session,
                        source,
                        expected["recovery_code"],
                        Principal.worker("corpus-recovery"),
                    )
                    await session.commit()
                    assert restored == family_id
        async with factory() as session:
            for model, _, _ in BACKUP_TABLES:
                if version == "v1" and model.__tablename__ == "record_document_links":
                    links = await session.execute(
                        _table_select(model, family_id).with_only_columns(
                            model.record_id, model.document_id
                        )
                    )
                    assert (
                        sorted([str(record), str(document)] for record, document in links)
                        == detail["link_endpoints"]
                    )
                    continue  # v1 never serialized the link's primary key.
                want = detail["row_ids"].get(model.__tablename__, [])
                rows = set(
                    await session.scalars(
                        _table_select(model, family_id).with_only_columns(model.id)
                    )
                )
                assert rows == {uuid.UUID(value) for value in want}
            from app.models.integration import Integration

            integrations = list(
                await session.scalars(select(Integration).where(Integration.family_id == family_id))
            )
            assert all(row.status == "disabled" for row in integrations)
        for fmt in ["json", "fhir"]:
            output = tmp_path / f"{fmt}.json"
            await command(
                "export", "--family", str(family_id), "--format", fmt, "--out", str(output)
            )
            decoded = json.dumps(json.loads(output.read_text()), ensure_ascii=False)
            assert all(value in decoded for value in detail["medical_plaintexts"])
        output = tmp_path / "portable.zip"
        await command("archive", "--family", str(family_id), "--out", str(output))
        with zipfile.ZipFile(output) as archive:
            records = archive.read("data/records.json").decode()
            shards = b"".join(
                archive.read(name)
                for name in archive.namelist()
                if name.startswith("viewer/data/records-")
            ).decode()
            assert all(
                value in records and value in shards for value in detail["medical_plaintexts"]
            )
            original_found = False
            for name in archive.namelist():
                if not name.startswith("documents/") or name.endswith("/"):
                    continue
                digest = hashlib.sha256()
                with archive.open(name) as document:
                    while raw := document.read(65536):
                        digest.update(raw)
                if digest.hexdigest() == detail["original_document_sha256"]:
                    original_found = True
                    break
            assert original_found, "recovery must retain the original private document"
            assert archive.read("index.html")
    finally:
        async with factory() as session:
            await session.execute(delete(Family).where(Family.id == family_id))
            await session.execute(delete(FamilyKey).where(FamilyKey.family_id == family_id))
            await session.commit()
        await engine.dispose()


@pytest.fixture
def recovery_corpus(version, request):
    from tests.restore_prerequisites import require_runtime, unavailable_prerequisite

    # Resolve inputs before requesting a live DB; absent input has a useful diagnosis.
    try:
        corpus = frozen_corpus(version)
    except pytest.skip.Exception as exc:
        unavailable_prerequisite(request, str(exc), required=False)
    require_runtime(
        request,
        required=bool(
            os.environ.get("DM_TEST_REQUIRE_BACKUP_CORPUS")
            or os.environ.get(
                "DM_TEST_REQUIRE_LARGEST_BACKUP_CORPUS"
                if version == "largest"
                else "DM_TEST_REQUIRE_FROZEN_BACKUP_CORPUS"
            )
        ),
    )
    return corpus
