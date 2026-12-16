"""ImportRun: the storage shape the two-phase file import and its history depend on.

The model is checked at the METADATA level here (no DB): the SQLite test lane does not
create ``import_runs`` until the registry task adds it to ``tests/conftest.py`` ``_TABLES``,
and the shape rules below are the ones the rest of the feature is built on — the five
count names, the Tier-0/Tier-1 split, and the AAD binding.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Enum as SAEnum
from sqlalchemy import Integer, LargeBinary, String
from sqlalchemy import inspect as sa_inspect

import app.models as models
from app.models import Base
from app.models.import_run import ImportRun
from app.security.field_aad import field_aad
from app.services.feature_flags import PolicyActor
from tests.upload_harness import pg_upload_harness as pg_upload_harness
from tests.upload_harness import sqlite_queued_upload_harness as sqlite_queued_upload_harness

# A run row must never grow a plaintext summary of the VALUES it imported — the same rule
# MeasurementChunk states ("NEVER add min/max/avg/sum here"). The per-series ranges are
# computed from the decrypted staged payload at preview time and never persisted in clear.
_VALUE_AGGREGATE_NAMES = {
    "min_value",
    "max_value",
    "avg_value",
    "sum_value",
    "mean_value",
    "min",
    "max",
    "avg",
    "mean",
    "total",
}


def test_import_run_table_is_registered() -> None:
    assert ImportRun.__tablename__ == "import_runs"
    assert "import_runs" in Base.metadata.tables


def test_import_run_is_exported_from_the_models_package() -> None:
    assert models.ImportRun is ImportRun
    assert "ImportRun" in models.__all__


def test_tier0_columns_carry_the_frozen_dto_names() -> None:
    cols = {c.name: c for c in Base.metadata.tables["import_runs"].columns}
    expected = {
        "id",
        "created_at",
        "updated_at",
        "family_id",
        "member_id",
        "format",
        "filename",
        "status",
        "rows",
        "created",
        "duplicates",
        "skipped",
        "truncated",
        "rejected_count",
        "source_id",
        "requested_by",
        "expires_at",
        "completed_at",
        "staged_ciphertext",
        "errors_ciphertext",
    }
    assert set(cols) == expected


def test_the_five_count_columns_are_non_null_integers() -> None:
    cols = {c.name: c for c in Base.metadata.tables["import_runs"].columns}
    for name in ("rows", "created", "duplicates", "skipped", "truncated", "rejected_count"):
        assert isinstance(cols[name].type, Integer), name
        assert cols[name].nullable is False, name


def test_filename_is_not_nullable() -> None:
    """no client ever writes a `?? "file"` fallback, so the column can't be null."""
    col = Base.metadata.tables["import_runs"].c["filename"]
    assert col.nullable is False
    assert isinstance(col.type, String)
    assert col.type.length == 255


def test_status_and_format_are_plain_strings_not_enums() -> None:
    """string Literals, not SQLAlchemy enums — so no new PG type, no ALTER TYPE
    migration, and tests/test_enum_drift.py is untouched."""
    cols = {c.name: c for c in Base.metadata.tables["import_runs"].columns}
    for name, length in (("status", 20), ("format", 30)):
        assert isinstance(cols[name].type, String), name
        assert not isinstance(cols[name].type, SAEnum), name
        assert cols[name].type.length == length, name


def test_expiry_and_completion_columns() -> None:
    cols = {c.name: c for c in Base.metadata.tables["import_runs"].columns}
    # A staged `pending` run always has a reap deadline; the cron depends on it.
    assert cols["expires_at"].nullable is False
    # Only a finished run has a completion stamp.
    assert cols["completed_at"].nullable is True


def test_the_lookup_columns_are_indexed() -> None:
    names = {ix.name for ix in Base.metadata.tables["import_runs"].indexes}
    assert names == {
        "ix_import_runs_family_id",
        "ix_import_runs_member_id",
        "ix_import_runs_status",
        "ix_import_runs_expires_at",
    }


def test_tier1_payloads_are_deferred_large_binaries() -> None:
    cols = {c.name: c for c in Base.metadata.tables["import_runs"].columns}
    mapper = sa_inspect(ImportRun)
    for name in ("staged_ciphertext", "errors_ciphertext"):
        assert isinstance(cols[name].type, LargeBinary), name
        # Deferred so a Tier-0 history listing never detoasts the payload.
        assert mapper.attrs[name].deferred is True, name


def test_aad_context_binds_ciphertext_to_this_row() -> None:
    rid = uuid.uuid4()
    assert ImportRun(id=rid).aad_context("staged_ciphertext") == (
        f"import_run:{rid}|staged_ciphertext".encode()
    )


def test_no_value_aggregate_ever_becomes_a_tier0_column() -> None:
    cols = {c.name for c in Base.metadata.tables["import_runs"].columns}
    leaked = cols & _VALUE_AGGREGATE_NAMES
    assert not leaked, (
        f"import_runs must never carry a plaintext aggregate of imported VALUES: {leaked}. "
        "Values are PHI even in aggregate (the GPS-bbox lesson) — see the same rule on "
        "MeasurementChunk in app/models/measurement.py."
    )


# ---------------------------------------------------------------------------
# The import-runs migration: the table the models declare must exist at head too
# ---------------------------------------------------------------------------

import re  # noqa: E402
from pathlib import Path  # noqa: E402

from tests.restore_helpers import replay_restored, restore_in_scope  # noqa: E402

_VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"

_REVISION = re.compile(r'^revision = "([^"]+)"', re.M)
_DOWN_REVISION = re.compile(r'^down_revision = "([^"]+)"', re.M)


def test_no_two_migrations_share_a_parent() -> None:
    """Head-split guard, over the WHOLE chain rather than one hard-coded tip.

    Two PRs branching off the same tip split the chain AT MERGE TIME, which the pre-push hook
    cannot catch — and the fix is re-parenting, never `alembic merge` (a merge point breaks
    `downgrade -10` with 'Ambiguous walk').

    This fired for real: it caught `0147_lab_panel_keep_private` and this migration both
    claiming `0146_supplement_spans` as their parent after a mid-branch merge. The earlier
    version of this test hard-coded that one tip, so it would have gone quiet the moment the
    next pair collided somewhere else in the chain. Scanning every parent costs the same and
    keeps working.
    """
    parents: dict[str, list[str]] = {}
    for p in sorted(_VERSIONS.glob("0*.py")):
        if m := _DOWN_REVISION.search(p.read_text()):
            parents.setdefault(m.group(1), []).append(p.name)

    forks = {parent: kids for parent, kids in parents.items() if len(kids) > 1}
    assert not forks, (
        f"migrations fork the chain: {forks}. "
        "Re-parent and renumber the later one — do NOT `alembic merge`."
    )


# ---------------------------------------------------------------------------
# Registry coverage: the four places a new family-scoped table must be declared
# ---------------------------------------------------------------------------

import base64  # noqa: E402
import datetime  # noqa: E402

from sqlalchemy.orm import undefer  # noqa: E402

from app.backup.archive import (  # noqa: E402
    BACKUP_TABLES,
    _dump_row,
    _fixup_cross_refs,
    _table_select,
)
from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES  # noqa: E402
from app.models.audit import (  # noqa: E402
    RETENTION_STANDARD,
    AuditAction,
    retention_class_for,
)
from app.models.family import Family, FamilyMember  # noqa: E402
from app.security.rotation import ENCRYPTED_MODELS  # noqa: E402

_ARCHIVE_EXCLUSION_REASON = (
    "instance-local record of file imports into this install; the readings themselves "
    "ride the archive"
)


async def _seeded_run(session) -> tuple[Family, FamilyMember, ImportRun]:
    family = Family(name="Import unit")
    session.add(family)
    await session.flush()
    member = FamilyMember(family_id=family.id, display_name="Ann")
    session.add(member)
    await session.flush()
    run = ImportRun(
        family_id=family.id,
        member_id=member.id,
        format="apple_health",
        filename="apple_health_export.zip",
        status="completed",
        rows=120,
        created=100,
        duplicates=15,
        skipped=3,
        truncated=0,
        rejected_count=5,
        expires_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=24),
        completed_at=datetime.datetime.now(tz=datetime.UTC),
        staged_ciphertext=b"",  # cleared on commit
        errors_ciphertext=b"row-messages-ciphertext",
    )
    session.add(run)
    await session.flush()
    return family, member, run


async def test_the_sqlite_test_lane_creates_import_runs(db_session) -> None:
    """tests/conftest.py `_TABLES` is an explicit list — a table missing from it simply
    is not created, and every later test dies with 'no such table'."""
    _family, _member, run = await _seeded_run(db_session)
    assert run.id is not None
    assert run.created == 100


async def test_the_backup_dumps_both_ciphertext_columns_without_a_lazy_load(db_session) -> None:
    """Both Tier-1 columns are deferred(), so they MUST be undeferred in the backup entry
    or _dump_row triggers an implicit per-row load and raises MissingGreenlet under async."""
    family, _member, _run = await _seeded_run(db_session)
    entry = [e for e in BACKUP_TABLES if e[0] is ImportRun]
    assert entry, "ImportRun must be a COVERED backup model, not an excluded one"
    model, exclude, undefer_names = entry[0]
    # Same ruling as (FamilyMember, frozenset({"user_id"}), ...): a LOGIN account is not part
    # of a family backup and no `users` rows travel, so the FK is never dumped at all.
    assert exclude == frozenset({"requested_by"})
    assert undefer_names == ("staged_ciphertext", "errors_ciphertext")

    db_session.expunge_all()  # force a real load, not the identity map
    stmt = _table_select(model, family.id)
    for name in undefer_names:
        stmt = stmt.options(undefer(getattr(model, name)))
    row = (await db_session.execute(stmt)).scalars().one()
    dumped = _dump_row(row, exclude=exclude)

    assert dumped["errors_ciphertext"] == base64.b64encode(b"row-messages-ciphertext").decode()
    assert dumped["staged_ciphertext"] == base64.b64encode(b"").decode()
    assert dumped["rejected_count"] == 5
    assert dumped["filename"] == "apple_health_export.zip"
    # And the login FK is simply absent from the dump — nothing downstream has to null it.
    assert "requested_by" not in dumped


@pytest.mark.usefixtures("host_restore_runner")
async def test_v2_import_messages_survive_encrypted_backup_restore(client, db_session, monkeypatch):
    import io
    import json
    import uuid
    import zipfile

    from sqlalchemy import select

    import app.db as db
    from app.audit.log import AUDIT_FIXED_REASON
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.export.portable import build_portable_archive
    from app.models.family_key import FamilyKey
    from app.models.measurement import HealthDataSource, Measurement
    from app.security import boundary
    from app.security.boundary import open_family_cipher
    from app.security.kms import LocalKMS
    from app.security.principal import Principal
    from app.services.measurement_import import _decode_messages
    from tests.import_issue_fixtures import ROW_8_CSV
    from tests.recent_auth_cases import proof_headers
    from tests.test_import_issue_flow import ROW_8_ISSUE, _commit, _scripted, _upload
    from tests.test_portable import _import_into_new_unit
    from tests.test_scaling_backup import _ctx
    from tests.test_viewer_emit import shard_payload

    token, unit, member, recovery = await _ctx(client, "s08-backup@example.com")
    family = uuid.UUID(unit)
    _scripted(monkeypatch, unit, ROW_8_CSV)
    preview = await _upload(client, token, unit, member, ROW_8_CSV)
    assert preview.status_code == 201, preview.text
    assert preview.json()["issues"] == [ROW_8_ISSUE]
    ident = uuid.UUID(preview.json()["run_id"])
    committed = await _commit(client, token, unit, ident)
    assert committed.status_code == 200, committed.text
    source_id = uuid.UUID(committed.json()["source_id"])
    async with db.SessionLocal() as session:
        run = await session.get(ImportRun, ident)
        await session.refresh(run, ["errors_ciphertext"])
        ciphertext = run.errors_ciphertext
        async with open_family_cipher(
            session, family, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            blob = cipher.decrypt(ciphertext, context=run.aad_context("errors_ciphertext"))
        source_key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family))
        original_wrapped_dek = source_key.wrapped_dek
        await session.commit()
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, family, Principal.worker("backup"))
        await session.commit()
    archive = spool.read()
    spool.close()
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        manifest = json.loads(zipped.read("manifest.json"))
    assert ROW_8_ISSUE["message"] not in json.dumps(manifest)
    assert manifest["tables"]["import_runs"][0]["id"] == str(ident)
    assert "requested_by" not in manifest["tables"]["import_runs"][0]

    # A fresh engine AND a different master key: only the recovery phrase bridges them.
    with monkeypatch.context() as restore_patch:
        restore_patch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x28" * 32))
        assert (
            await restore_in_scope(
                restore_backup_archive, db_session, archive, recovery, Principal.worker("restore")
            )
            == family
        )
        await db_session.commit()
        restored_key = await db_session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == family)
        )
        assert restored_key.wrapped_dek != original_wrapped_dek
        restored = await db_session.get(ImportRun, ident)
        await db_session.refresh(restored, ["errors_ciphertext", "staged_ciphertext"])
        assert restored.errors_ciphertext == ciphertext and restored.staged_ciphertext == b""
        assert (restored.status, restored.rows, restored.created, restored.skipped) == (
            "completed",
            6,
            6,
            1,
        )
        assert restored.source_id == source_id and restored.requested_by is None
        source = await db_session.get(HealthDataSource, source_id)
        assert (source.external_id, source.reading_count) == ("file_import:csv", 6)
        rows = list(
            await db_session.scalars(select(Measurement).where(Measurement.family_id == family))
        )
        assert len(rows) == 6
        async with open_family_cipher(
            db_session, family, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            plain = cipher.decrypt(
                restored.errors_ciphertext, context=restored.aad_context("errors_ciphertext")
            )
            assert plain == blob
            assert [i.model_dump() for i in _decode_messages(plain).issues] == [ROW_8_ISSUE]
            for row in rows:
                value = json.loads(
                    cipher.decrypt(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )
                assert (value["value"], value["value2"], row.original_unit) == (128, 82, "mmHg")
                assert row.source_id == source_id and row.source.value == "health_app"
        await db_session.commit()
        assert (
            await replay_restored(db_session) == 1
        )  # The restore/replay fence before the guarded export.
        spool, _ = await build_portable_archive(
            db_session,
            family,
            Principal.worker("test"),
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        try:
            portable = spool.read()
        finally:
            spool.close()

    def assert_portable(blob):
        with zipfile.ZipFile(io.BytesIO(blob)) as zipped:
            boot = shard_payload(zipped.read("viewer/data/boot.js").decode(), "boot")
            assert "data/import_runs.json" not in zipped.namelist()
            assert not any(d["key"] == "import_runs" for d in boot["datasets"])
            for name in zipped.namelist():
                if name.startswith(("data/", "viewer/data/")):
                    assert ROW_8_ISSUE["message"].encode() not in zipped.read(name)
            rows = json.loads(zipped.read("data/measurements.json"))
            dataset = next(d for d in boot["datasets"] if d["key"] == "measurements")
            viewer_rows = [
                row
                for part, name in enumerate(dataset["files"])
                for row in shard_payload(
                    zipped.read(f"viewer/data/{name}").decode(), "measurements", part
                )["rows"]
            ]
            assert len(rows) == len(viewer_rows) == dataset["rows"] == 6
            for row in rows + viewer_rows:
                assert (row["value"], row["value2"], row["unit"], row["source"], row["notes"]) == (
                    128,
                    82,
                    "mmHg",
                    "health_app",
                    "fixture",
                )
            # Instance-local source ids are intentionally excluded from readable archives.
            assert all("source_id" not in row for row in rows)

    assert_portable(portable)
    headers, target = await _import_into_new_unit(client, portable, "s08-backup-dst@example.com")
    reexport = await client.get(
        f"/families/{target}/archive", headers=await proof_headers(client, headers, target)
    )
    assert reexport.status_code == 200, reexport.text
    assert_portable(reexport.content)


def test_import_runs_is_dumped_after_its_parents() -> None:
    order = [model.__tablename__ for model, _exclude, _undefer in BACKUP_TABLES]
    assert order.index("import_runs") > order.index("family_members")
    assert order.index("import_runs") > order.index("health_data_sources")


def test_restore_nulls_import_run_sources_that_cannot_resolve() -> None:
    tables = {
        "health_data_sources": [{"id": "src-kept"}],
        "import_runs": [
            {"id": "run-1", "source_id": "src-kept"},
            {"id": "run-2", "source_id": "src-gone"},
        ],
    }
    _fixup_cross_refs(tables)
    # A source that DID travel keeps its link.
    assert tables["import_runs"][0]["source_id"] == "src-kept"
    assert tables["import_runs"][1]["source_id"] is None
    # `requested_by` is deliberately NOT this function's problem: BACKUP_TABLES excludes it
    # at dump time (the FamilyMember precedent), so it never reaches the restore payload.
    assert "requested_by" not in tables["import_runs"][0]


def test_import_runs_is_archive_excluded_with_the_reason() -> None:
    assert "import_runs" not in ARCHIVE_TABLES
    assert ARCHIVE_EXCLUDED_TABLES["import_runs"] == _ARCHIVE_EXCLUSION_REASON


def test_dek_rotation_covers_both_import_run_payloads() -> None:
    spec = next(s for s in ENCRYPTED_MODELS if s.model is ImportRun)
    assert {(f.attr, f.aad_prefix) for f in spec.fields} == {
        ("staged_ciphertext", "import_run"),
        ("errors_ciphertext", "import_run"),
    }
    # The registry's AAD prefix must reproduce the model's own aad_context(), or a rotated
    # family's staged payload would fail to decrypt.
    rid = uuid.uuid4()
    for f in spec.fields:
        assert field_aad(f.aad_prefix, rid, f.attr) == ImportRun(id=rid).aad_context(f.attr)


def test_the_import_audit_actions_exist_and_are_self_named() -> None:
    assert AuditAction.import_run_create.value == "import_run_create"
    assert AuditAction.import_run_commit.value == "import_run_commit"
    # Stored native_enum=False (a varchar), so a new action needs no migration; and both
    # are ordinary write actions, so they land in the standard retention class.
    assert retention_class_for(AuditAction.import_run_create) == RETENTION_STANDARD
    assert retention_class_for(AuditAction.import_run_commit) == RETENTION_STANDARD


_HEALTH_CUTS = [
    ("token_version", 401),
    ("device_revoked", 401),
    ("membership_removed", 403),
    ("role_downgraded", 403),
    ("member_family_changed", 404),
    ("member_deleted", 404),
    ("member_removed", 404),
    ("feature_off", 404),
    ("source_foreign", 404),
    ("source_deleted", 404),
]


async def _health_queue_cut(harness, entry, change, status):
    from sqlalchemy import func, select, text

    from app.models.feature_flag import FeatureFlag
    from app.models.import_run import ImportRun
    from app.models.measurement import HealthDataSource, Measurement

    source_id = None
    if change.startswith("source_"):
        async with harness.sessions() as session:
            source = HealthDataSource(
                family_id=harness.family_id,
                member_id=harness.member_id,
                kind="file_import",
                label="synthetic",
            )
            session.add(source)
            await session.commit()
            source_id = source.id
        harness.health_source_id = source_id
    pending = await harness.queue_upload("health_" + entry)
    assert (
        pending.connection_balance == 0
        and not pending.session_in_transaction
        and pending.read_calls == 0
    )
    assert (await harness.unrelated_request()).status_code == 200
    if harness.pg_race is not None:
        async with harness.pg_race.observer() as observer:
            assert (
                await observer.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND state='idle in transaction' AND pid<>pg_backend_pid()"
                    )
                )
                == 0
            )
    if change == "feature_off":
        async with harness.sessions() as session:
            row = await session.scalar(
                select(FeatureFlag).where(FeatureFlag.key == "integration_file_import")
            )
            if row is None:
                session.add(
                    FeatureFlag(
                        key="integration_file_import",
                        description="synthetic",
                        default_enabled=False,
                        rules={},
                    )
                )
            else:
                row.default_enabled = False
                row.rules = {}
            await session.commit()
    elif change.startswith("source_"):
        async with harness.sessions() as session:
            source = await session.get(HealthDataSource, source_id)
            if change == "source_deleted":
                await session.delete(source)
            else:
                from app.models.family import Family

                family = Family(name="synthetic")
                session.add(family)
                await session.flush()
                source.family_id = family.id
            await session.commit()
    else:
        await harness.revoke_authority("session", change)
    response = await pending.finish()
    assert response.status_code == status, response.text
    async with harness.sessions() as observer:
        for model in (ImportRun, Measurement):
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.family_id == harness.family_id)
                )
                == 0
            )
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(HealthDataSource)
                .where(HealthDataSource.family_id == harness.family_id)
            )
            == 0
        )
    assert harness.broker.state.scheduler.snapshot().active == 0


_HEALTH_QUEUE_PARAMS = [
    (entry, change, status)
    for entry in ("legacy", "preview")
    for change, status in _HEALTH_CUTS
    if entry == "legacy" or not change.startswith("source_")
]


@pytest.mark.parametrize("existing_flag", [False, True])
async def test_queued_health_fixture_isolates_feature_changes(client, monkeypatch, existing_flag):
    from sqlalchemy import select

    import app.db as db
    from app.models.feature_flag import FeatureFlag
    from tests.upload_harness import _queued_upload_harness

    original_rules = {"deny": {"countries": ["GB"]}}
    if existing_flag:
        async with db.SessionLocal() as session:
            session.add(
                FeatureFlag(
                    key="integration_file_import",
                    description="Existing operator setting",
                    default_enabled=False,
                    rules=original_rules,
                )
            )
            await session.commit()
    async with _queued_upload_harness(db.SessionLocal, db.SessionLocal, monkeypatch) as harness:
        # A persistent PG flag from a previous scenario must not reject this upload
        # before the broker barrier; the real post-queue gate must still reject it.
        await _health_queue_cut(harness, "preview", "feature_off", 404)
    async with db.SessionLocal() as session:
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "integration_file_import")
        )
        if existing_flag:
            assert flag.default_enabled is False
            assert flag.rules == original_rules
            assert flag.description == "Existing operator setting"
        else:
            assert flag is None


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry,change,status", _HEALTH_QUEUE_PARAMS)
async def test_health_queue_rechecks_authority_host(
    sqlite_queued_upload_harness, entry, change, status
):
    await _health_queue_cut(sqlite_queued_upload_harness, entry, change, status)


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.parametrize("entry,change,status", _HEALTH_QUEUE_PARAMS)
async def test_health_queue_rechecks_authority(pg_upload_harness, entry, change, status):
    await _health_queue_cut(pg_upload_harness, entry, change, status)


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
async def test_health_queue_releases_connection_and_upload_reads(
    sqlite_queued_upload_harness, entry
):
    harness = sqlite_queued_upload_harness
    pending = await harness.queue_upload("health_" + entry)
    assert (
        pending.connection_balance == 0
        and not pending.session_in_transaction
        and pending.read_calls == 0
    )
    assert (await harness.unrelated_request()).status_code == 200
    assert (await pending.finish()).status_code == 201


@pytest.mark.security_foundation
def test_health_import_native_warning_surfaces_render_server_messages_verbatim():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    android = (root / "android/app/src/main/java/com/dossiermd/ui/ImportSection.kt").read_text()
    swift = (root / "ios/DossierMD/Screens/ImportDataScreen.swift").read_text()
    assert "importPreviewWarnings(preview).forEach { MutedText(it) }" in android
    assert "private var warnings: [String] { importPreviewWarnings(preview) }" in swift
    assert r"ForEach(warnings.indices, id: \.self) { MutedText(warnings[$0]) }" in swift


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["legacy", "preview"])
async def test_health_cancelled_queue_releases_capacity_without_reading(
    sqlite_queued_upload_harness, entry
):
    harness = sqlite_queued_upload_harness
    pending = await harness.queue_upload("health_" + entry)
    assert pending.read_calls == 0 and pending.connection_balance == 0
    pending.task.cancel()
    await pending.cancel()
    assert (
        pending.connection_balance == 0 and harness.broker.state.scheduler.snapshot().pending == 0
    )
    assert pending.read_calls == 0
    assert pending.task.done()


async def test_marking_a_run_failed_needs_its_own_family(db_session) -> None:
    """The commit route's failure path names the run by the caller's id: it must never flip
    (and wipe) another family's pending run."""
    from app.services.measurement_import import mark_import_run_failed

    family, _member, run = await _seeded_run(db_session)
    run.status = "pending"
    run.staged_ciphertext = b"staged"
    await db_session.commit()
    await mark_import_run_failed(db_session, run.id, family_id=uuid.uuid4())
    await db_session.refresh(run, ["status", "staged_ciphertext"])
    assert (run.status, run.staged_ciphertext) == ("pending", b"staged")
    await mark_import_run_failed(db_session, run.id, family_id=family.id)
    await db_session.refresh(run, ["status"])
    assert run.status == "failed"
