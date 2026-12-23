"""Restore rejects hostile authority/graphs before recovery and keeps grants disconnected."""

import copy
import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from tests.backup_cases import (  # noqa: F401, F811
    PRINCIPAL,
    RESTORE_ATTACKS,
    mutate_backup,
)
from tests.restore_helpers import restore_in_scope

pytest_plugins = ["tests.backup_cases"]

pytestmark = [pytest.mark.security_foundation, pytest.mark.usefixtures("host_restore_runner")]


@pytest.mark.parametrize("attack", RESTORE_ATTACKS)
async def test_restore_rejects_graph_before_unwrap(backup_case, attack, monkeypatch):
    from app.backup.validation import BackupValidationError
    from app.security import boundary, recovery

    case = backup_case
    unwrap = AsyncMock(side_effect=AssertionError("unwrap before validation"))
    prepared_unwrap = Mock(side_effect=AssertionError("AES unwrap before validation"))
    wrap = AsyncMock(side_effect=AssertionError("KMS wrap before validation"))
    monkeypatch.setattr(recovery, "unwrap_dek_async", unwrap)
    monkeypatch.setattr(recovery, "unwrap_dek_prepared", prepared_unwrap)
    monkeypatch.setattr(boundary.get_kms(), "wrap_async", wrap)
    # Graph attacks are rejected even before candidate KDF derivation. Destination
    # conflicts require a locked DB read, but still precede AES unwrap/wrap.
    if attack != "destination_id":
        monkeypatch.setattr(recovery, "prepare_recovery_unwrap", unwrap)
    before = await case.snapshot_destination()
    with pytest.raises(BackupValidationError) as error:
        await case.restore(mutate_backup(case.manifest, attack))
    assert str(error.value) == (
        "restore_unavailable" if attack == "destination_id" else "invalid_backup"
    )
    unwrap.assert_not_awaited()
    prepared_unwrap.assert_not_called()
    wrap.assert_not_awaited()
    await case.rollback_and_assert_unchanged(before)


@pytest.mark.parametrize("backup_case", ["v2"], indirect=True)
async def test_legacy_connector_restores_disabled_with_empty_encrypted_bundle(
    backup_case, monkeypatch
):
    case = backup_case
    await case.restore_legacy_connector()
    row = await case.restored_integration()
    assert row.status == "disabled"
    assert row.connected_by_user_id is None
    assert await case.decrypt_bundle(row) == {}
    assert row.credentials_ciphertext != case.legacy_credentials_ciphertext
    assert row.reading_count == 17
    assert row.last_error is None and row.last_attempt_at is None
    assert row.registration_confirmed_at is None
    monkeypatch.setattr(
        "app.services.oauth_health._load_bundle",
        AsyncMock(side_effect=AssertionError("disabled grant opened credentials")),
    )
    assert await case.try_all_sync_entrypoints(row) == 0
    case.vendor.assert_not_awaited()
    assert await case.medical_history_matches()


async def test_valid_backup_restores_under_different_master(backup_case):
    from sqlalchemy import select

    from app.models.document import Document

    await backup_case.restore(backup_case.manifest)
    await backup_case.destination.commit()
    assert await backup_case.medical_history_matches()
    assert (
        await backup_case.destination.scalar(
            select(Document.scan_status).where(Document.family_id == backup_case.family_id)
        )
        == "not_scanned"
    )


def test_restore_policy_classifies_every_column_and_fk():
    from app.backup.archive import BACKUP_TABLES
    from app.backup.validation import RESTORE_POLICIES

    assert set(RESTORE_POLICIES) == {m.__tablename__ for m, _, _ in BACKUP_TABLES}
    for model, _, _ in BACKUP_TABLES:
        policy = RESTORE_POLICIES[model.__tablename__]
        columns = {c.key for c in model.__table__.columns}
        assert (
            columns
            == policy.allowed_fields | policy.forbidden_authority_fields | policy.deferred_blobs
        )
        assert not policy.allowed_fields & policy.forbidden_authority_fields
        assert policy.nullable_fields == {c.key for c in model.__table__.columns if c.nullable}
        assert policy.foreign_keys == {
            c.key: next(iter(c.foreign_keys)).target_fullname
            for c in model.__table__.columns
            if c.foreign_keys
        }


# (stamp, method) as written → (stamp kept?, method restored). Absent means the key is missing,
# as in a backup written before the field existed.
_REVIEW_STATES = {
    "as_written": ("keep", "keep", True, "explicit"),
    "legacy": ("keep", "legacy_unknown", True, "legacy_unknown"),
    "stamp_method_absent": ("keep", "absent", True, "legacy_unknown"),
    "stamp_method_null": ("keep", None, True, "legacy_unknown"),
    "method_without_stamp": (None, "explicit", False, None),
    "open": (None, None, False, None),
    "fields_absent": ("absent", "absent", False, None),
}


@pytest.mark.parametrize("state", sorted(_REVIEW_STATES))
async def test_document_review_state_survives_restore(backup_case, state):
    """Both formats carry a document's review state; restore reads a stamp without a method
    as ``legacy_unknown`` (never ``explicit``) and a method without a stamp as no review."""
    import uuid

    from app.backup.validation import restore_descriptor
    from app.models.document import Document
    from tests.backup_cases import REVIEWED_AT

    stamp, method, reviewed, expected = _REVIEW_STATES[state]
    manifest = copy.deepcopy(backup_case.manifest)
    tables = manifest.get("tables", manifest)
    row = tables["documents"][0]
    for field, value in (("extraction_reviewed_at", stamp), ("extraction_review_method", method)):
        if value == "absent":
            row.pop(field, None)
        elif value != "keep":
            row[field] = value
    if state == "fields_absent":
        row.pop("extracted_count", None)
    # The isolated worker and the parent both need the reviewed field policy.
    assert restore_descriptor()["documents"]["fields"]["extraction_review_method"] == {
        "nullable": True,
        "required": False,
        "kind": "str",
        "length": 16,
    }
    await backup_case.restore(manifest)
    await backup_case.destination.commit()
    restored = await backup_case.destination.get(Document, uuid.UUID(row["id"]))
    assert restored.extraction_review_method == expected
    assert (
        restored.extraction_reviewed_at
        and restored.extraction_reviewed_at.replace(tzinfo=datetime.UTC)
    ) == (REVIEWED_AT if reviewed else None)
    assert restored.extracted_count == (0 if state == "fields_absent" else 2)
    assert await backup_case.medical_history_matches()


async def test_document_review_method_unknown_is_refused(backup_case):
    from app.backup.validation import BackupValidationError

    manifest = copy.deepcopy(backup_case.manifest)
    manifest.get("tables", manifest)["documents"][0]["extraction_review_method"] = "implicit"
    before = await backup_case.snapshot_destination()
    with pytest.raises(BackupValidationError):
        await backup_case.restore(manifest)
    await backup_case.rollback_and_assert_unchanged(before)


@pytest.mark.parametrize(
    "table,field",
    [
        ("family_members", "journal_author_user_id"),
        ("import_runs", "requested_by"),
        ("record_explanations", "requested_by"),
        ("hubs", "created_by_user_id"),
    ],
)
@pytest.mark.parametrize("backup_case", ["v2"], indirect=True)
async def test_null_login_authority_is_not_a_legacy_default(backup_case, table, field):
    from app.backup.validation import BackupValidationError

    manifest = copy.deepcopy(backup_case.manifest)
    manifest["tables"].setdefault(table, []).append({field: None})
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        await backup_case.restore(manifest)


@pytest.mark.parametrize("provider", ["oauth", "libreview"])
async def test_disabled_provider_entry_preserves_callers_transaction(db_session, provider):
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.family import Family
    from app.models.integration import Integration
    from app.services import libreview, oauth_health

    marker = uuid.uuid4()
    db_session.add(Family(id=marker, name="Uncommitted caller work"))
    row = Integration(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        provider="oura",
        status="disabled",
        credentials_ciphertext=b"",
    )
    entry = (
        oauth_health.sync_oauth_integration if provider == "oauth" else libreview.sync_integration
    )
    assert await entry(db_session, row, PRINCIPAL) == 0
    async with AsyncSession(db_session.bind) as observer:
        assert await observer.scalar(select(Family.id).where(Family.id == marker)) is None
    assert db_session.in_transaction()


def minimal_manifest():
    import base64

    return {
        "format": "dossiermd.backup.v2",
        "encrypted": True,
        "family": {"id": "00000000-0000-0000-0000-000000000001", "name": "Synthetic"},
        "key": {
            "recovery_salt": base64.b64encode(b"s" * 16).decode(),
            "recovery_wrapped_dek": base64.b64encode(b"\x01" + b"w" * 60).decode(),
        },
        "tables": {
            "family_members": [
                {
                    "id": "00000000-0000-0000-0000-000000000002",
                    "family_id": "00000000-0000-0000-0000-000000000001",
                    "display_name": "Synthetic",
                }
            ],
            "medical_records": [
                {
                    "id": "00000000-0000-0000-0000-000000000003",
                    "family_id": "00000000-0000-0000-0000-000000000001",
                    "member_id": "00000000-0000-0000-0000-000000000002",
                    "record_type": "note",
                    "title_ciphertext": "",
                }
            ],
        },
    }


@pytest.mark.parametrize("value", [False, True, None, "false", 0])
@pytest.mark.parametrize("omit_source", [False, True])
def test_hub_ancestry_normalizes_after_bounded_graph_admission(value, omit_source):
    from app.backup.validation import normalize_backup, restore_descriptor
    from restore_runner.graph import check_graph

    manifest = minimal_manifest()
    manifest["tables"]["hubs"] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            "record_id": manifest["tables"]["medical_records"][0]["id"],
            "payload_ciphertext": "",
            "inherited_private": value,
        }
    ]
    if omit_source:
        manifest["tables"]["medical_records"] = []
    before = copy.deepcopy(manifest)
    check_graph(manifest, set(), restore_descriptor())
    admitted = normalize_backup(manifest, member_names=frozenset())
    row = next(table.rows[0] for table in admitted.tables if table.model.__tablename__ == "hubs")
    assert row["inherited_private"] is (omit_source or value is not False)
    assert (row["record_id"] is None) is omit_source
    assert manifest == before


@pytest.mark.parametrize("backup_case", ["v2"], indirect=True)
@pytest.mark.parametrize(
    "table", ["sleep_entries", "workout_sessions", "workout_goals", "calendar_events"]
)
async def test_duplicate_unique_keys_refuse_before_recovery_or_kms(backup_case, table, monkeypatch):
    import uuid

    from app.backup.validation import BackupValidationError
    from app.security import boundary, recovery

    case = backup_case
    manifest = copy.deepcopy(case.manifest)
    tables = manifest["tables"]
    family, member = str(case.family_id), tables["family_members"][0]["id"]
    row = {"id": str(uuid.uuid4()), "family_id": family, "member_id": member}
    if table == "sleep_entries":
        row.update(night_of="2026-01-15", payload_ciphertext="")
    elif table == "workout_sessions":
        row.update(performed_on="2026-01-15", external_id="synthetic", payload_ciphertext="")
    elif table == "calendar_events":
        cycle_id = str(uuid.uuid4())
        tables["treatment_cycles"] = [
            {
                "id": cycle_id,
                "family_id": family,
                "member_id": member,
                "started_on": "2026-01-15",
                "cycle_length_days": 14,
                "payload_ciphertext": "",
            }
        ]
        manifest["counts"]["treatment_cycles"] = 1
        row.update(
            treatment_cycle_id=cycle_id,
            event_type="treatment",
            scheduled_for="2026-01-15",
            title_ciphertext="",
        )
    duplicate = {**row, "id": str(uuid.uuid4())}
    # Omitted scalar defaults must participate just like explicit values do.
    if table == "workout_sessions":
        duplicate["source"] = "manual"
    elif table == "calendar_events":
        duplicate["status"] = "scheduled"
    tables[table] = [row, duplicate]
    manifest["counts"][table] = 2
    prepare = AsyncMock(wraps=recovery.prepare_recovery_unwrap)
    unwrap = Mock(wraps=recovery.unwrap_dek_prepared)
    kms = boundary.get_kms()
    kms_unwrap = AsyncMock(wraps=kms.unwrap_async)
    kms_wrap = AsyncMock(wraps=kms.wrap_async)
    monkeypatch.setattr(recovery, "prepare_recovery_unwrap", prepare)
    monkeypatch.setattr(recovery, "unwrap_dek_prepared", unwrap)
    monkeypatch.setattr(kms, "unwrap_async", kms_unwrap)
    monkeypatch.setattr(kms, "wrap_async", kms_wrap)
    before = await case.snapshot_destination()
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        await case.restore(manifest)
    prepare.assert_not_awaited()
    unwrap.assert_not_called()
    kms_unwrap.assert_not_awaited()
    kms_wrap.assert_not_awaited()
    await case.rollback_and_assert_unchanged(before)


@pytest.mark.parametrize("kind", ["constraint", "index"])
def test_unique_rules_are_derived_from_mapper_metadata(kind):
    from sqlalchemy import Index, UniqueConstraint

    from app.backup.validation import BackupValidationError, normalize_backup
    from app.models.record import MedicalRecord

    manifest = minimal_manifest()
    row = manifest["tables"]["medical_records"][0]
    row["code_system"] = "icd10"  # a listed system (unknown ones are nulled)
    manifest["tables"]["medical_records"].append(
        {**row, "id": "00000000-0000-0000-0000-000000000004"}
    )
    table = MedicalRecord.__table__
    if kind == "constraint":
        rule = UniqueConstraint(table.c.member_id, table.c.code_system)
        collection = table.constraints
    else:
        rule = Index(
            "uq_synthetic_restore_test", table.c.member_id, table.c.code_system, unique=True
        )
        collection = table.indexes
    try:
        with pytest.raises(BackupValidationError, match="^invalid_backup$"):
            normalize_backup(manifest, member_names=frozenset())
    finally:
        collection.remove(rule)


@pytest.mark.parametrize(
    "table,fields",
    [
        ("metric_ranges", {"metric_type": "weight"}),
        ("workout_sessions", {"performed_on": "2026-01-15", "payload_ciphertext": ""}),
        ("calendar_events", {"status": "completed"}),
        ("calendar_events", {"status": "cancelled"}),
        ("calendar_events", {"status": "missed"}),
    ],
)
def test_unique_nulls_and_partial_index_exclusions_remain_valid(table, fields):
    from app.backup.validation import normalize_backup

    manifest = minimal_manifest()
    family = manifest["family"]["id"]
    member = manifest["tables"]["family_members"][0]["id"]
    row = {
        "id": "00000000-0000-0000-0000-000000000004",
        "family_id": family,
        "member_id": member,
        **fields,
    }
    if table == "calendar_events":
        cycle_id = "00000000-0000-0000-0000-000000000006"
        manifest["tables"]["treatment_cycles"] = [
            {
                "id": cycle_id,
                "family_id": family,
                "member_id": member,
                "started_on": "2026-01-15",
                "cycle_length_days": 14,
                "payload_ciphertext": "",
            }
        ]
        row.update(
            treatment_cycle_id=cycle_id,
            event_type="treatment",
            scheduled_for="2026-01-15",
            title_ciphertext="",
        )
    manifest["tables"][table] = [
        row,
        {**row, "id": "00000000-0000-0000-0000-000000000005"},
    ]
    backup = normalize_backup(manifest, member_names=frozenset())
    assert len(next(t.rows for t in backup.tables if t.model.__tablename__ == table)) == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", None),
        ("id", True),
        ("id", "bad UUID"),
        ("record_type", "not-an-enum"),
        ("title_ciphertext", "$$$"),
        ("title_ciphertext", None),
        ("occurred_on", "2026-13-15"),
        ("exclude_from_processing", 1),
        ("content_version", 1.5),
        ("content_version", 2**40),
        ("member_id", None),
        ("family_id", None),
        ("unknown", "supplied secret"),
    ],
)
def test_bad_field_values_refuse_with_fixed_code(field, value):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    manifest["tables"]["medical_records"][0][field] = value
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize("target", ["record_id", "document_id", "collection_id"])
def test_foreign_link_parents_are_not_silently_cleared(target):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    link = {
        "id": "00000000-0000-0000-0000-000000000004",
        "family_id": manifest["family"]["id"],
        "record_id": manifest["tables"]["medical_records"][0]["id"],
    }
    link[target] = "00000000-0000-0000-0000-000000000999"
    manifest["tables"]["record_document_links"] = [link]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize(
    "path",
    ["../file", "/file", "documents\\file", "documents/\x00.bin", "documents/other.bin", None],
)
def test_blob_reference_must_be_its_own_canonical_document_path(path):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    manifest["tables"]["documents"] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            "filename": "synthetic",
            "content_type": "text/plain",
            "size_bytes": 1,
            "document_type": "other",
            "content_path": path,
        }
    ]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset({"documents/other.bin"}))


@pytest.mark.parametrize("failure", ["wrong_phrase", "late_failure", "cancelled"])
async def test_restore_failure_rolls_back_only_its_savepoint(backup_case, failure, monkeypatch):
    import asyncio
    import uuid

    from cryptography.exceptions import InvalidTag
    from sqlalchemy import event, select

    from app.models.document import Document
    from app.models.family import Family
    from app.models.family_key import FamilyKey
    from app.models.record import MedicalRecord
    from app.security import recovery

    case, session = backup_case, backup_case.destination
    marker = uuid.uuid4()
    session.add(Family(id=marker, name="Caller work"))
    await session.flush()
    before_failure = []

    def fail_after_flushed_table(sync_session, _context, _instances):
        if any(isinstance(row, Document) for row in sync_session.new):
            # These rows really reached SQL before the injected late failure.
            assert (
                sync_session.scalar(
                    select(MedicalRecord.id).where(MedicalRecord.family_id == case.family_id)
                )
                is not None
            )
            assert (
                sync_session.scalar(
                    select(FamilyKey.id).where(FamilyKey.family_id == case.family_id)
                )
                is not None
            )
            before_failure.append(True)
            raise (
                asyncio.CancelledError()
                if failure == "cancelled"
                else RuntimeError("synthetic late failure")
            )

    if failure == "wrong_phrase":
        case.phrase = recovery.generate_recovery_code()
        error = InvalidTag
    else:
        event.listen(session.sync_session, "before_flush", fail_after_flushed_table)
        error = asyncio.CancelledError if failure == "cancelled" else RuntimeError
    try:
        with pytest.raises(error):
            await case.restore(case.manifest)
    finally:
        if failure != "wrong_phrase":
            event.remove(session.sync_session, "before_flush", fail_after_flushed_table)
    assert session.is_active
    assert case.family_id in session.info["family_crypto_locks"]
    assert (failure == "wrong_phrase") is (not before_failure)
    for model in (Family, FamilyKey, MedicalRecord, Document):
        column = model.id if model is Family else model.family_id
        assert await session.scalar(select(model.id).where(column == case.family_id)) is None
    await session.commit()
    assert await session.get(Family, marker) is not None


async def test_empty_neutralised_bundle_is_not_a_sync_grant(db_session):
    from app.services import oauth_health
    from app.services.integrations import read_sync_grant
    from tests.test_connector_crypto_phases import seed_integration

    row = await seed_integration(db_session)
    await oauth_health.store_bundle(db_session, row, {}, PRINCIPAL)
    await db_session.commit()
    assert await read_sync_grant(db_session, row, PRINCIPAL) is None
    assert row.last_attempt_at is None and row.last_error == "policy_denied"


@pytest.mark.parametrize(
    "table,parent,fields",
    [
        ("workout_exercises", "session_id", {}),
        ("workout_sets", "exercise_id", {}),
        (
            "lab_results",
            "panel_id",
            {"analyte": "synthetic", "collected_on": "2026-01-15", "data_ciphertext": ""},
        ),
        (
            "record_explanation_sources",
            "explanation_id",
            {"kind": "record", "source_id": "00000000-0000-0000-0000-000000000003", "ordinal": 0},
        ),
    ],
)
def test_transitive_child_fk_requires_a_manifest_parent(table, parent, fields):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    row = {
        "id": "00000000-0000-0000-0000-000000000004",
        parent: "00000000-0000-0000-0000-000000000999",
        **fields,
    }
    if table in {"lab_results", "record_explanation_sources"}:
        row["family_id"] = manifest["family"]["id"]
    if table == "lab_results":
        row["member_id"] = manifest["tables"]["family_members"][0]["id"]
    manifest["tables"][table] = [row]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize(
    "field,value", [("low", float("nan")), ("high", float("inf")), ("target", "10")]
)
def test_nonfinite_or_mistyped_numbers_refuse_before_apply(field, value):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    manifest["tables"]["metric_ranges"] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            "metric_type": "weight",
            field: value,
        }
    ]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize("value", [None, "!", 123, "eA==" * (1 << 19)])
def test_legacy_connector_ciphertext_must_be_bounded_base64(value):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    manifest["tables"]["integrations"] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            "credentials_ciphertext": value,
        }
    ]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


def test_detached_normalization_preserves_allowed_fixups_and_does_not_mutate_input():
    import uuid

    from app.backup.validation import normalize_backup

    manifest = minimal_manifest()
    manifest["tables"]["measurements"] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            "metric_type": "weight",
            "measured_at": "2026-01-15T12:00:00Z",
            "value_ciphertext": "",
            "origin_id": "00000000-0000-0000-0000-000000000999",
            "source_id": "00000000-0000-0000-0000-000000000998",
        }
    ]
    before = copy.deepcopy(manifest)
    validated = normalize_backup(manifest, member_names=frozenset())
    rows = next(t.rows for t in validated.tables if t.model.__tablename__ == "measurements")
    assert rows[0]["origin_id"] is None and rows[0]["source_id"] is None
    assert rows[0]["id"] == uuid.UUID(int=4)
    assert manifest == before


@pytest.mark.parametrize(
    "table,field,value,extra",
    [
        ("supplements", "schedule", "wrong", {"payload_ciphertext": ""}),
        ("meal_presets", "nutrients", [], {"name": "Synthetic"}),
        ("workout_plans", "days", {}, {"name": "Synthetic"}),
    ],
)
def test_json_column_keeps_its_declared_container_type(table, field, value, extra):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    manifest["tables"][table] = [
        {
            "id": "00000000-0000-0000-0000-000000000004",
            "family_id": manifest["family"]["id"],
            "member_id": manifest["tables"]["family_members"][0]["id"],
            field: value,
            **extra,
        }
    ]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize("mismatch", ["family", "salt", "wrap", "closed"])
async def test_apply_refuses_prepared_material_for_a_different_envelope(
    backup_case, mismatch, monkeypatch
):
    import io
    import uuid

    from app.backup.archive import apply_validated_backup
    from app.backup.validation import BackupValidationError, normalize_backup
    from app.security import recovery

    case = backup_case
    backup = normalize_backup(case.manifest, member_names=frozenset(case.blobs))
    before = await case.snapshot_destination()
    with await recovery.prepare_recovery_unwrap(
        backup.family_id, case.phrase, backup.recovery_salt, backup.recovery_wrapped_dek
    ) as prepared:
        if mismatch == "family":
            prepared.family_id = uuid.uuid4()
        elif mismatch == "salt":
            prepared.salt = b"different salt"
        elif mismatch == "wrap":
            prepared.wrapped = b"different wrap"
        else:
            prepared.close()
        unwrap = Mock(side_effect=AssertionError("mismatched prepared unwrap"))
        monkeypatch.setattr(recovery, "unwrap_dek_prepared", unwrap)
        with pytest.raises(BackupValidationError, match="^invalid_backup$"):
            await restore_in_scope(
                apply_validated_backup,
                case.destination,
                backup,
                {n: io.BytesIO(b) for n, b in case.blobs.items()},
                prepared,
                PRINCIPAL,
            )
        unwrap.assert_not_called()
    await case.rollback_and_assert_unchanged(before)


@pytest.mark.parametrize(
    "backup_case,link_kind",
    [("v1", "document"), ("v2", "document"), ("v2", "collection")],
    indirect=["backup_case"],
)
async def test_restore_keeps_links_valid_under_migrated_exactly_one_parent_check(
    backup_case, link_kind
):
    import uuid

    from sqlalchemy import CheckConstraint, MetaData, select

    from app.models import Base
    from app.models.document import RecordDocumentLink

    case = backup_case
    # The baseline migration adds a PostgreSQL CHECK absent from mapper create_all.
    # Add its equivalent to this independent host schema: exercise real SQL.
    metadata = MetaData()
    for name in (
        "families",
        "medical_records",
        "documents",
        "document_collections",
        "record_document_links",
    ):
        Base.metadata.tables[name].to_metadata(metadata)
    table = metadata.tables["record_document_links"]
    table.append_constraint(
        CheckConstraint("(document_id IS NOT NULL) <> (collection_id IS NOT NULL)")
    )
    connection = await case.destination.connection()
    await connection.run_sync(lambda conn: RecordDocumentLink.__table__.drop(conn))
    await connection.run_sync(lambda conn: table.create(conn))
    await case.destination.commit()
    manifest = copy.deepcopy(case.manifest)
    if link_kind == "collection":
        tables = manifest["tables"]
        collection_id = str(uuid.uuid4())
        tables["document_collections"] = [
            {
                "id": collection_id,
                "family_id": str(case.family_id),
                "member_id": tables["family_members"][0]["id"],
                "name": "Synthetic collection",
            }
        ]
        tables["record_document_links"][0].update(document_id=None, collection_id=collection_id)
        manifest["counts"]["document_collections"] = 1
    await case.restore(manifest)
    await case.destination.commit()
    links = list(
        await case.destination.scalars(
            select(RecordDocumentLink).where(RecordDocumentLink.family_id == case.family_id)
        )
    )
    assert len(links) == 1
    assert (links[0].document_id is not None) is (link_kind == "document")
    assert (links[0].collection_id is not None) is (link_kind == "collection")


@pytest.mark.parametrize(
    "table,field,value",
    [
        ("documents", "content_path", None),
        ("family_members", "photo_ciphertext", None),
        ("workout_sessions", "route_ciphertext", None),
        ("meal_photos", "image_ciphertext", None),
    ],
)
def test_missing_stored_file_ciphertext_is_not_a_successful_restore(table, field, value):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    family = manifest["family"]["id"]
    member = manifest["tables"]["family_members"][0]["id"]
    row = {"id": "00000000-0000-0000-0000-000000000004", "family_id": family, "member_id": member}
    if table == "documents":
        row.update(
            filename="synthetic",
            content_type="text/plain",
            size_bytes=18,
            document_type="other",
            scan_status="clean",
            storage_backend="fs",
            storage_ref="previous/store/key",
        )
    elif table == "family_members":
        row = manifest["tables"]["family_members"][0]
        row.update(
            has_photo=True,
            photo_storage_backend="fs",
            photo_storage_ref="previous/photo",
            photo_scan_status="clean",
        )
    elif table == "workout_sessions":
        row.update(
            performed_on="2026-01-15",
            has_route=True,
            route_storage_backend="fs",
            route_storage_ref="previous/route",
        )
    else:
        row.update(
            logged_on="2026-01-15",
            image_size_bytes=18,
            image_storage_backend="fs",
            image_storage_ref="previous/image",
        )
    if field != "content_path":
        row[field] = value
    manifest["tables"][table] = [row]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize(
    "field,value",
    [("state", "unrecognised"), ("inference_attempts", -1), ("inference_attempts", 3)],
)
def test_explanation_check_invariants_are_admitted_before_recovery(field, value):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    row = {
        "id": "00000000-0000-0000-0000-000000000004",
        "family_id": manifest["family"]["id"],
        "member_id": manifest["tables"]["family_members"][0]["id"],
        "selection_key": "synthetic",
        "schema_version": 1,
        "prompt_version": "synthetic",
        "library_version": "synthetic",
        "evidence_builder_version": "synthetic",
        "request_ciphertext": "",
        field: value,
    }
    manifest["tables"]["record_explanations"] = [row]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize("parents", [(), ("document_id", "collection_id")])
def test_link_requires_exactly_one_parent_before_recovery(parents):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    row = {
        "id": "00000000-0000-0000-0000-000000000004",
        "family_id": manifest["family"]["id"],
        "record_id": manifest["tables"]["medical_records"][0]["id"],
    }
    row.update({parent: "00000000-0000-0000-0000-000000000005" for parent in parents})
    if parents:
        manifest["tables"]["document_collections"] = [
            {
                "id": "00000000-0000-0000-0000-000000000005",
                "family_id": manifest["family"]["id"],
                "member_id": manifest["tables"]["family_members"][0]["id"],
                "name": "Synthetic",
            }
        ]
        manifest["tables"]["documents"] = [
            {
                "id": "00000000-0000-0000-0000-000000000005",
                "family_id": manifest["family"]["id"],
                "member_id": manifest["tables"]["family_members"][0]["id"],
                "filename": "blocked.txt",
                "content_type": "text/plain",
                "size_bytes": 0,
                "document_type": "other",
                "scan_status": "blocked",
            }
        ]
    manifest["tables"]["record_document_links"] = [row]
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


@pytest.mark.parametrize("backup_case", ["v2"], indirect=True)
@pytest.mark.parametrize(
    "attack",
    [
        "missing_content",
        "explanation_state",
        "explanation_attempts",
        "no_link_target",
        "two_link_targets",
        "self_relation",
    ],
)
async def test_semantic_refusal_precedes_all_recovery_work(backup_case, attack, monkeypatch):
    import uuid

    from app.backup.validation import BackupValidationError

    case = backup_case
    manifest = copy.deepcopy(case.manifest)
    tables = manifest["tables"]
    family, member = str(case.family_id), tables["family_members"][0]["id"]
    if attack == "missing_content":
        tables["documents"][0].pop("content_path")
        tables["documents"][0]["scan_status"] = "clean"
        case.blobs = {}
    elif attack.startswith("explanation_"):
        row = {
            "id": str(uuid.uuid4()),
            "family_id": family,
            "member_id": member,
            "selection_key": "synthetic",
            "schema_version": 1,
            "prompt_version": "synthetic",
            "library_version": "synthetic",
            "evidence_builder_version": "synthetic",
            "request_ciphertext": "",
        }
        row.update(
            {"state": "unrecognised"}
            if attack == "explanation_state"
            else {"inference_attempts": -1}
        )
        tables["record_explanations"] = [row]
        manifest["counts"]["record_explanations"] = 1
    elif attack == "no_link_target":
        tables["record_document_links"][0].update(document_id=None, collection_id=None)
    elif attack == "two_link_targets":
        collection = str(uuid.uuid4())
        tables["document_collections"] = [
            {"id": collection, "family_id": family, "member_id": member, "name": "Synthetic"}
        ]
        manifest["counts"]["document_collections"] = 1
        tables["record_document_links"][0]["collection_id"] = collection
    else:
        tables["member_relationships"] = [
            {
                "id": str(uuid.uuid4()),
                "family_id": family,
                "from_member_id": member,
                "to_member_id": member,
                "relation_type": "sibling",
            }
        ]
        manifest["counts"]["member_relationships"] = 1
    no_kdf = AsyncMock(side_effect=AssertionError("KDF before semantic refusal"))
    monkeypatch.setattr("app.security.recovery.prepare_recovery_unwrap", no_kdf)
    before = await case.snapshot_destination()
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        await case.restore(manifest)
    no_kdf.assert_not_awaited()
    await case.rollback_and_assert_unchanged(before)


async def test_blocked_document_tombstones_restore_without_file_bytes(backup_case):
    from sqlalchemy import select
    from sqlalchemy.orm import undefer

    from app.models.document import Document

    case = backup_case
    manifest = copy.deepcopy(case.manifest)
    if "tables" in manifest:
        row = manifest["tables"]["documents"][0]
        row.pop("content_path")
        case.blobs = {}
    else:
        row = manifest["documents"][0]
        row["content_ciphertext"] = ""
    row.update(scan_status="blocked", storage_backend="fs", storage_ref="retired/blocked-blob")
    await case.restore(manifest)
    await case.destination.commit()
    doc = await case.destination.scalar(
        select(Document)
        .where(Document.family_id == case.family_id)
        .options(undefer(Document.content_ciphertext))
    )
    assert doc.scan_status == "blocked" and doc.content_ciphertext == b""
    assert doc.storage_backend == "db" and doc.storage_ref is None
    assert not list(case.blob_root.rglob("*"))


def test_v1_explicit_empty_document_tombstone_keeps_blocked_state():
    from app.backup.validation import normalize_backup

    manifest = minimal_manifest()
    tables = manifest.pop("tables")
    manifest.update(
        format="dossiermd.backup.v1",
        members=tables["family_members"],
        records=tables["medical_records"],
        documents=[
            {
                "id": "00000000-0000-0000-0000-000000000004",
                "member_id": tables["family_members"][0]["id"],
                "filename": "legacy-blocked.txt",
                "content_type": "text/plain",
                "size_bytes": 18,
                "document_type": "other",
                "parse_status": "failed",
                "content_ciphertext": "",
            }
        ],
    )
    # The historical v1 writer omitted scan_status, including blocked tombstones.
    # It explicitly included empty content; this is distinct from a missing v2 member.
    backup = normalize_backup(manifest, member_names=frozenset())
    document = next(
        table.rows[0] for table in backup.tables if table.model.__tablename__ == "documents"
    )
    assert document["content_ciphertext"] == b""
    assert document["scan_status"] == "blocked"


@pytest.mark.parametrize(
    "backup_case,scan_status",
    [("v1", None), ("v2", "not_scanned"), ("v2", "blocked")],
    indirect=["backup_case"],
)
async def test_blobless_tombstone_survives_restore_backup_restore(backup_case, scan_status):
    import json
    import uuid
    import zipfile

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.orm import undefer

    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.models import Base
    from app.models.document import Document
    from tests.conftest import _TABLES, _enforce_sqlite_fks

    case = backup_case
    manifest = copy.deepcopy(case.manifest)
    if "tables" in manifest:
        row = manifest["tables"]["documents"][0]
        row.pop("content_path")
        row["scan_status"] = scan_status
        case.blobs = {}
    else:
        # The v1 writer omitted scan_status even for a blocked tombstone.
        row = manifest["documents"][0]
        row["content_ciphertext"] = ""
    row["parse_status"] = "failed"
    document_id = uuid.UUID(row["id"])
    await case.restore(manifest)
    await case.destination.commit()
    spool, _ = await create_backup_archive(case.destination, case.family_id, PRINCIPAL)
    try:
        with zipfile.ZipFile(spool) as archive:
            emitted = json.loads(archive.read("manifest.json"))
            assert archive.namelist() == ["manifest.json"]
        emitted_row = emitted["tables"]["documents"][0]
        assert emitted_row["scan_status"] == "blocked"
        assert "content_path" not in emitted_row
        spool.seek(0)
        encoded = spool.read()
    finally:
        spool.close()
    # A third instance proves the emitted backup really restores, with FKs on.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    _enforce_sqlite_fks(engine)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda conn: Base.metadata.create_all(
                    conn, tables=[Base.metadata.tables[name] for name in _TABLES]
                )
            )
        async with async_sessionmaker(engine, expire_on_commit=False)() as destination:
            await restore_in_scope(
                restore_backup_archive, destination, encoded, case.phrase, PRINCIPAL
            )
            await destination.commit()
            document = await destination.scalar(
                select(Document)
                .where(Document.id == document_id)
                .options(undefer(Document.content_ciphertext))
            )
            assert document.scan_status == "blocked"
            assert document.content_ciphertext == b""
            assert document.storage_backend == "db" and document.storage_ref is None
        assert not list(case.blob_root.rglob("*"))
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "field", ["text_ciphertext", "llm_candidates_ciphertext", "extraction_metadata_ciphertext"]
)
def test_deferred_document_overrides_belong_to_v2_only(field):
    from app.backup.validation import BackupValidationError, normalize_backup

    manifest = minimal_manifest()
    tables = manifest.pop("tables")
    manifest.update(
        format="dossiermd.backup.v1",
        members=tables["family_members"],
        records=tables["medical_records"],
        documents=[
            {
                "id": "00000000-0000-0000-0000-000000000004",
                "member_id": tables["family_members"][0]["id"],
                "filename": "legacy-blocked.txt",
                "content_type": "text/plain",
                "size_bytes": 18,
                "document_type": "other",
                "scan_status": "blocked",
                "content_ciphertext": "",
                field: "",
            }
        ],
    )
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


def test_an_import_from_an_older_backup_loses_only_its_stored_messages():
    from app.backup.validation import (
        BackupValidationError,
        normalize_backup,
        restore_descriptor,
    )
    from restore_runner.graph import check_graph

    manifest = minimal_manifest()
    run = {
        "id": "00000000-0000-0000-0000-000000000005",
        "family_id": manifest["family"]["id"],
        "member_id": manifest["tables"]["family_members"][0]["id"],
        "format": "csv",
        "filename": "readings.csv",
        "status": "completed",
        "rows": 1,
        "created": 1,
        "duplicates": 0,
        "skipped": 0,
        "truncated": 0,
        "rejected_count": 0,
        "expires_at": "2026-12-01T00:00:00+00:00",
        "staged_ciphertext": "",
        "errors_ciphertext": "AAAA",
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-01T00:00:00+00:00",
    }
    manifest["tables"]["import_runs"] = [run]
    check_graph(manifest, set(), restore_descriptor())
    admitted = normalize_backup(manifest, member_names=frozenset())
    (row,) = next(t.rows for t in admitted.tables if t.model.__tablename__ == "import_runs")
    assert "errors_ciphertext" not in row and row["filename"] == "readings.csv"

    run["warnings_ciphertext"] = "AAAA"
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        normalize_backup(manifest, member_names=frozenset())


def test_restore_descriptor_limits_provenance_discard_to_measurement_spellings():
    from app.backup.validation import restore_descriptor
    from restore_runner.graph import _value

    schema = restore_descriptor()
    normalized = {
        (table, field)
        for table, policy in schema.items()
        for field, rule in policy["fields"].items()
        if rule["kind"] == "measurement_provenance"
    }
    assert normalized == {
        ("measurements", "original_unit"),
        ("measurement_chunks", "original_unit"),
    }
    with pytest.raises(ValueError, match="invalid_backup"):
        _value("x" * 257, schema["measurements"]["fields"]["unit"])


@pytest.mark.parametrize("table", ["profile_share_links", "report_templates", "report_schedules"])
async def test_restore_never_admits_report_capability_or_schedule_authority(
    backup_case, table, monkeypatch
):
    """An injected report link, reviewed (doctor-v1) template or live schedule
    is refused before any recovery work; a restore never grants report authority."""
    import uuid

    from app.backup.validation import BackupValidationError

    case = backup_case
    manifest = copy.deepcopy(case.manifest)
    target = manifest["tables"] if "tables" in manifest else manifest
    members = target["family_members"] if "tables" in manifest else target["members"]
    family, member = str(case.family_id), members[0]["id"]
    row = {
        "id": str(uuid.uuid4()),
        "family_id": family,
        "member_id": member,
        "token": "0" * 64,
        "sections": "records",
        "selection_policy_version": "doctor-v1",
        "template_id": str(uuid.uuid4()),
        "recipient_email": "gp@example.com",
        "active": True,
    }
    target[table] = [row]
    no_kdf = AsyncMock(side_effect=AssertionError("KDF before the refusal"))
    monkeypatch.setattr("app.security.recovery.prepare_recovery_unwrap", no_kdf)
    before = await case.snapshot_destination()
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        await case.restore(manifest)
    no_kdf.assert_not_awaited()
    await case.rollback_and_assert_unchanged(before)
