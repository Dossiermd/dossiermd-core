"""Explicit, side-effect-free admission of encrypted family backup rows.

Field permission is pinned here. SQLAlchemy types decode admitted fields only;
new model columns and foreign keys require a policy review and drift-test update.
"""

from __future__ import annotations

import base64
import binascii
import copy
import datetime
import math
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    Time,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import Enum as SAEnum

from app.backup.limits import BackupValidationError as BackupValidationError


@dataclass(frozen=True)
class RestoreTablePolicy:
    allowed_fields: frozenset[str]
    forbidden_authority_fields: frozenset[str]
    deferred_blobs: frozenset[str]
    nullable_fields: frozenset[str]
    foreign_keys: Mapping[str, str]
    legacy_discard_fields: frozenset[str] = frozenset()


# A suffix ? permits null; ! forbids supplied installation authority; * is a
# document blob override. =table.id pins each FK, including cleared authority.
# This literal inventory is intentionally independent of the live mapper.
_POLICY_FIELDS = {
    "family_members": (
        "family_id=families.id !user_id?=users.id is_self erasure_requested_at? display_name "
        "display_name_ciphertext? relationship_label? sex? birth_year? birth_date? "
        "is_deceased deceased_on? "
        "deceased_on_approximate blood_type? sleep_target_min? journal_visibility "
        "!journal_author_user_id? has_photo "
        "photo_scan_status? photo_content_type? photo_ciphertext? photo_storage_backend "
        "photo_storage_ref? photo_size_bytes id created_at updated_at"
    ),
    "vault_batches": (
        "family_id=families.id member_id?=family_members.id slot kem_capsule commit_tag "
        "outsider id created_at updated_at"
    ),
    "member_relationships": (
        "family_id=families.id from_member_id=family_members.id to_member_id=family_members.id "
        "relation_type note? half biological id created_at updated_at"
    ),
    "medical_records": (
        "family_id=families.id member_id=family_members.id record_type date_precision "
        "occurred_on? occurred_year? ended_on? "
        "occurred_on_approximate title_ciphertext body_ciphertext? code_system? "
        "concept_ciphertext? "
        "details_ciphertext? exclude_from_processing is_hereditary inheritance_pattern? "
        "content_version id created_at updated_at"
    ),
    "document_collections": (
        "family_id=families.id member_id=family_members.id name document_type collection_date? "
        "files_left_out id created_at updated_at"
    ),
    "documents": (
        "family_id=families.id member_id=family_members.id collection_id?=document_collections.id "
        "filename display_name? filename_ciphertext? content_type size_bytes document_type "
        "document_date? tags "
        "*content_ciphertext wrapped_file_dek? storage_backend storage_ref? *text_ciphertext? "
        "*extraction_metadata_ciphertext? *llm_candidates_ciphertext? exclude_from_processing "
        "parse_status scan_status file_available extracted_count extraction_reviewed_at? "
        "extraction_review_method? content_version id created_at updated_at"
    ),
    "record_document_links": (
        "family_id=families.id record_id=medical_records.id document_id?=documents.id "
        "collection_id?=document_collections.id id created_at updated_at"
    ),
    "record_explanations": (
        "family_id=families.id member_id=family_members.id !requested_by?=users.id state "
        "safe_reason? generation_token inference_attempts selection_key schema_version "
        "prompt_version library_version evidence_builder_version request_ciphertext "
        "payload_ciphertext? id created_at updated_at"
    ),
    "record_explanation_sources": (
        "explanation_id=record_explanations.id family_id=families.id kind source_id ordinal id"
    ),
    "health_data_sources": (
        "family_id=families.id member_id=family_members.id kind label external_id? last_synced_at? "
        "reading_count id created_at updated_at"
    ),
    "import_runs": (
        "family_id=families.id member_id=family_members.id format filename status rows created "
        "duplicates skipped truncated rejected_count source_id?=health_data_sources.id "
        "!requested_by?=users.id expires_at completed_at? staged_ciphertext? id "
        "created_at updated_at"
    ),
    "measurements": (
        "family_id=families.id member_id=family_members.id metric_type custom_metric? unit? "
        "measured_at source source_id?=health_data_sources.id source_app? "
        "origin_id?=measurements.id !written_by_user_id?=users.id "
        "value_ciphertext notes_ciphertext? original_unit? canonical_value_ciphertext? "
        "canonical_unit? canonical_version? canonical_status id created_at updated_at"
    ),
    "measurement_chunks": (
        "family_id=families.id member_id=family_members.id metric_type custom_metric? unit? source "
        "source_id?=health_data_sources.id source_app? day start_at end_at count "
        "payload_ciphertext? original_unit? canonical_version? "
        "id created_at updated_at"
    ),
    "metric_ranges": (
        "family_id=families.id member_id=family_members.id metric_type custom_metric? "
        "custom_metric_ciphertext? unit? low? high? target? value2_low? value2_high? favorite "
        "id created_at updated_at"
    ),
    "social_histories": (
        "family_id=families.id member_id=family_members.id payload_ciphertext id created_at "
        "updated_at"
    ),
    "journal_entries": (
        "family_id=families.id member_id=family_members.id entry_date payload_ciphertext id "
        "created_at updated_at"
    ),
    "weight_goals": (
        "family_id=families.id member_id=family_members.id target_value unit start_value? "
        "start_date? target_date? active id created_at updated_at"
    ),
    "measurement_annotations": (
        "family_id=families.id member_id=family_members.id metric_type custom_metric? "
        "custom_metric_ciphertext? at note_ciphertext id created_at updated_at"
    ),
    "dose_logs": (
        "family_id=families.id member_id=family_members.id taken_at kind source payload_ciphertext "
        "id created_at updated_at"
    ),
    "sleep_entries": (
        "family_id=families.id member_id=family_members.id night_of source source_app? "
        "synced_night_of? payload_ciphertext id created_at updated_at"
    ),
    "supplements": (
        "family_id=families.id member_id=family_members.id kind active frequency schedule? "
        "is_course "
        "started_on? ended_on? schedule_from? previous_schedule? "
        "code_system? exclude_from_processing "
        "tracks_supply payload_ciphertext id created_at updated_at"
    ),
    "supplement_intakes": (
        "family_id=families.id supplement_id=supplements.id member_id=family_members.id taken_on "
        "taken_at? source dose_ciphertext? reminder_event_id? reminder_on? id created_at updated_at"
    ),
    "supplement_spans": (
        "family_id=families.id supplement_id=supplements.id member_id=family_members.id started_on "
        "ended_on? id created_at updated_at"
    ),
    "supplement_stock_events": (
        "family_id=families.id supplement_id=supplements.id member_id=family_members.id kind "
        "recorded_at quantity_ciphertext id created_at updated_at"
    ),
    "calendar_events": (
        "family_id=families.id member_id=family_members.id record_id?=medical_records.id "
        "supplement_id?=supplements.id treatment_cycle_id?=treatment_cycles.id "
        "exclude_from_processing event_type metric_type? custom_metric? "
        "questionnaire_key? schedule_active "
        "scheduled_for scheduled_time? timezone? status completed_on? recurrence_interval? "
        "recurrence_unit? recurrence_weekdays? recurrence_until? recurrence_count? "
        "reminder_days_before reminder_generated document_id?=documents.id external_uid_hash? "
        "title_ciphertext notes_ciphertext? location_ciphertext? id created_at updated_at"
    ),
    "assessments": (
        "family_id=families.id member_id=family_members.id questionnaire_key taken_on "
        "payload_ciphertext id created_at updated_at"
    ),
    "intake_submissions": (
        "family_id=families.id member_id=family_members.id status source applied_at? "
        "answers_ciphertext id created_at updated_at"
    ),
    "lab_panels": (
        "family_id=families.id member_id=family_members.id document_id?=documents.id panel_type "
        "collected_on fasting source exclude_from_processing panel_name_ciphertext "
        "lab_name_ciphertext? notes_ciphertext? id created_at updated_at"
    ),
    "lab_results": (
        "panel_id=lab_panels.id family_id=families.id member_id=family_members.id analyte "
        "collected_on data_ciphertext id created_at updated_at"
    ),
    "exercise_catalog_items": (
        "family_id?=families.id name measurement_type category primary_muscles secondary_muscles "
        "equipment? mechanic? force? met default_unit? is_distance_based instructions source "
        "external_id? verified id created_at updated_at"
    ),
    "workout_sessions": (
        "family_id=families.id member_id=family_members.id performed_on started_at? "
        "ended_at? status "
        "activity_type source source_app? external_id? position origin_id?=workout_sessions.id "
        "payload_ciphertext has_route total_distance_m? elevation_gain_m? elevation_loss_m? "
        "moving_seconds? break_count? route_ciphertext? route_storage_backend route_storage_ref? "
        "route_size_bytes id created_at updated_at"
    ),
    "workout_exercises": (
        "session_id=workout_sessions.id catalog_item_id?=exercise_catalog_items.id "
        "measurement_type "
        "position superset_group? rest_seconds? payload_ciphertext id created_at updated_at"
    ),
    "workout_sets": (
        "exercise_id=workout_exercises.id position set_type completed payload_ciphertext id "
        "created_at updated_at"
    ),
    "workout_goals": (
        "family_id=families.id member_id=family_members.id weekly_sessions_target "
        "weekly_active_minutes_target weekly_sets_target? weekly_distance_m_target? "
        "max_hr_override? "
        "resting_hr? id created_at updated_at"
    ),
    "workout_routines": (
        "family_id=families.id member_id?=family_members.id name activity_type notes? exercises "
        "shared id created_at updated_at"
    ),
    "workout_plans": (
        "family_id=families.id member_id?=family_members.id name notes? days id created_at "
        "updated_at"
    ),
    "food_catalog_items": (
        "family_id?=families.id name brand? serving_qty serving_unit verified source external_id? "
        "barcode? popularity? calories protein_g carbs_g fat_g saturated_fat_g fiber_g sugar_g "
        "sodium_mg cholesterol_mg potassium_mg vitamin_a_ug vitamin_c_mg vitamin_d_iu "
        "vitamin_b12_ug "
        "folate_ug iron_mg calcium_mg magnesium_mg zinc_mg id created_at updated_at"
    ),
    "meal_photos": (
        "family_id=families.id member_id=family_members.id logged_on meal image_content_type "
        "image_ciphertext? image_storage_backend image_storage_ref? image_size_bytes id created_at "
        "updated_at !uploaded_by_user_id?=users.id"
    ),
    "food_entries": (
        "family_id=families.id member_id=family_members.id logged_on meal position source "
        "confidence? meal_photo_id?=meal_photos.id payload_ciphertext id created_at updated_at"
    ),
    "nutrition_goals": (
        "family_id=families.id member_id=family_members.id calorie_target protein_g carbs_g fat_g "
        "water_target_ml dri_preset nutrient_targets meals? id created_at updated_at"
    ),
    "meal_presets": (
        "family_id=families.id member_id?=family_members.id name meal items? nutrients id "
        "created_at "
        "updated_at"
    ),
    "episodes": (
        "family_id=families.id member_id=family_members.id started_at ended_at? payload_ciphertext "
        "id created_at updated_at"
    ),
    "care_providers": (
        "family_id=families.id member_id?=family_members.id payload_ciphertext id created_at "
        "updated_at"
    ),
    "care_provider_record_links": (
        "family_id=families.id provider_id=care_providers.id record_id=medical_records.id id "
        "created_at updated_at"
    ),
    "insurance_policies": (
        "family_id=families.id member_id?=family_members.id renewal_date? payload_ciphertext id "
        "created_at updated_at"
    ),
    "insurance_claims": (
        "family_id=families.id member_id?=family_members.id policy_id?=insurance_policies.id "
        "document_id?=documents.id service_date? status payload_ciphertext id created_at updated_at"
    ),
    "medical_expenses": (
        "family_id=families.id member_id?=family_members.id policy_id?=insurance_policies.id "
        "claim_id?=insurance_claims.id document_id?=documents.id expense_date category "
        "reimbursable "
        "payload_ciphertext id created_at updated_at"
    ),
    "newborn_logs": (
        "family_id=families.id member_id=family_members.id kind started_at ended_at? "
        "payload_ciphertext? id created_at updated_at"
    ),
    "genetic_variants": (
        "family_id=families.id member_id=family_members.id tested_on? exclude_from_processing "
        "payload_ciphertext id created_at updated_at"
    ),
    "treatment_cycles": (
        "family_id=families.id member_id=family_members.id started_on cycle_length_days "
        "cycles_planned? status payload_ciphertext exclude_from_processing reminders_armed id "
        "created_at updated_at"
    ),
    "cycle_logs": (
        "family_id=families.id member_id=family_members.id logged_on exclude_from_processing "
        "payload_ciphertext id created_at updated_at"
    ),
    "cycle_preferences": (
        "family_id=families.id member_id=family_members.id expected_cycle_length? "
        "expected_period_length? suppresses_ovulation id created_at updated_at"
    ),
    "daily_checkins": (
        "family_id=families.id member_id=family_members.id logged_on payload_ciphertext id "
        "created_at updated_at"
    ),
    "stand_tests": (
        "family_id=families.id member_id=family_members.id taken_at payload_ciphertext id "
        "created_at "
        "updated_at"
    ),
    "pregnancies": (
        "family_id=families.id member_id=family_members.id due_date? last_period_date? started_on "
        "active ended_on? exclude_from_processing notes_ciphertext? id created_at updated_at"
    ),
    "pregnancy_logs": (
        "family_id=families.id member_id=family_members.id pregnancy_id=pregnancies.id kind "
        "started_at ended_at? payload_ciphertext? id created_at updated_at"
    ),
    "immunizations": (
        "family_id=families.id member_id=family_members.id vaccine_code dose_number? given_on? "
        "payload_ciphertext? id created_at updated_at"
    ),
    "hubs": (
        "family_id=families.id member_id=family_members.id record_id?=medical_records.id position "
        "hidden customized inherited_private version !created_by_user_id?=users.id "
        "payload_ciphertext id created_at "
        "updated_at"
    ),
    "integrations": (
        "family_id=families.id member_id=family_members.id provider status region? last_synced_at? "
        "last_error? unavailable? coverage_withheld? connected_at registration_confirmed_at? "
        "reading_count last_attempt_at? id created_at updated_at !credentials_ciphertext "
        "!connected_by_user_id?=users.id"
    ),
    "connector_deletions": (
        "family_id=families.id member_id=family_members.id provider item_key "
        "id created_at updated_at"
    ),
}

_LEGACY_INTEGRATION_FIELDS = frozenset(
    """
connected_by_user_id sidecar_user_id health_source_id registration_state registered_at
sync_state sync_generation sync_attempt_id sync_started_at sync_lease_expires_at
sync_window_start sync_window_end last_extracted_at provider_coverage next_attempt_at
consecutive_failures sync_error_code
""".split()
)
# Columns an older backup carries that nothing keeps any more.
_LEGACY_DISCARD_FIELDS = {
    "integrations": _LEGACY_INTEGRATION_FIELDS,
    "import_runs": frozenset({"errors_ciphertext"}),
}


def _policy(table: str, specification: str) -> RestoreTablePolicy:
    allowed: set[str] = set()
    forbidden: set[str] = set()
    blobs: set[str] = set()
    nullable: set[str] = set()
    foreign_keys = {}
    for token in specification.split():
        field, _, target = token.partition("=")
        bucket = forbidden if field.startswith("!") else blobs if field.startswith("*") else allowed
        field = field.lstrip("!*")
        if field.endswith("?"):
            field = field[:-1]
            nullable.add(field)
        bucket.add(field)
        if target:
            foreign_keys[field] = target
    return RestoreTablePolicy(
        frozenset(allowed),
        frozenset(forbidden),
        frozenset(blobs),
        frozenset(nullable),
        MappingProxyType(foreign_keys),
        _LEGACY_DISCARD_FIELDS.get(table, frozenset()),
    )


RESTORE_POLICIES = {name: _policy(name, fields) for name, fields in _POLICY_FIELDS.items()}

# These are the only manifest-external references historical restore ever cleared.
_REFERENCE_FIXUPS = frozenset(
    {
        ("measurements", "origin_id"),
        ("workout_sessions", "origin_id"),
        ("measurements", "source_id"),
        ("measurement_chunks", "source_id"),
        ("import_runs", "source_id"),
        ("workout_exercises", "catalog_item_id"),
        ("hubs", "record_id"),
    }
)


@dataclass(frozen=True)
class ValidatedTable:
    model: type[Any]
    rows: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class ValidatedBackup:
    family_id: uuid.UUID
    family_name: str
    recovery_salt: bytes
    recovery_wrapped_dek: bytes
    tables: tuple[ValidatedTable, ...]
    document_paths: Mapping[uuid.UUID, str]
    tno_key_metadata: Mapping[str, Any] | None = None


def _binary(value: Any) -> bytes:
    if not isinstance(value, str):
        raise BackupValidationError()
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise BackupValidationError() from None


def _json_value(value: Any) -> None:
    if value is None or type(value) in {str, bool, int}:
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, list):
        for item in value:
            _json_value(item)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _json_value(item)
        return
    raise BackupValidationError()


def _decode(column: Any, value: Any) -> Any:
    kind = column.type
    if isinstance(kind, LargeBinary):
        return _binary(value)
    if isinstance(kind, Uuid):
        if not isinstance(value, str):
            raise BackupValidationError()
        return uuid.UUID(value)
    if isinstance(kind, SAEnum):
        if not isinstance(value, str):
            raise BackupValidationError()
        if kind.enum_class is not None:
            return kind.enum_class(value)
        if value not in kind.enums:
            raise BackupValidationError()
        return value
    if isinstance(kind, (DateTime, Date, Time)):
        if not isinstance(value, str):
            raise BackupValidationError()
        if isinstance(kind, DateTime):
            stamp = datetime.datetime.fromisoformat(value)
            return stamp.astimezone(datetime.UTC) if stamp.tzinfo is not None else stamp
        if isinstance(kind, Time):
            return datetime.time.fromisoformat(value)
        return datetime.date.fromisoformat(value)
    if isinstance(kind, Boolean):
        if type(value) is not bool:
            raise BackupValidationError()
    elif isinstance(kind, Integer):
        # Reject booleans, floats and integers PostgreSQL cannot represent.
        bits = 64 if str(kind) == "BIGINT" else 32
        if type(value) is not int or not -(2 ** (bits - 1)) <= value < 2 ** (bits - 1):
            raise BackupValidationError()
    elif isinstance(kind, Float):
        if type(value) not in {int, float} or not math.isfinite(value):
            raise BackupValidationError()
    elif isinstance(kind, String):
        if (
            not isinstance(value, str)
            or "\x00" in value
            or (kind.length and len(value) > kind.length)
        ):
            raise BackupValidationError()
    elif isinstance(kind, JSON):
        expected = (
            dict
            if (column.table.name, column.key)
            in {
                ("supplements", "schedule"),
                ("supplements", "previous_schedule"),
                ("nutrition_goals", "nutrient_targets"),
                ("meal_presets", "nutrients"),
            }
            else list
        )
        if not isinstance(value, expected):
            raise BackupValidationError()
        _json_value(value)
        return copy.deepcopy(value)
    else:
        raise BackupValidationError()
    return value


def normalize_backup(manifest: dict[str, Any], *, member_names: frozenset[str]) -> ValidatedBackup:
    """Admit the whole row graph before any recovery KDF, unwrap or destination I/O."""
    try:
        return _normalize(manifest, member_names)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, AttributeError):
        # Never include attacker-controlled keys, field values or decoder messages.
        raise BackupValidationError() from None


def _validate_unique_rows(model: type[Any], rows: list[dict[str, Any]]) -> None:
    """Derive unique keys from mapper UniqueConstraints and unique indexes."""
    if not rows:
        return
    table = model.__table__
    rules = [rule for rule in table.constraints if isinstance(rule, UniqueConstraint)]
    rules.extend(index for index in table.indexes if index.unique)
    defaults = {
        column.key: column.default.arg
        for column in table.columns
        if column.default is not None and column.default.is_scalar
    }
    for rule in rules:
        predicate = None
        if isinstance(rule, Index):
            # Current unique indexes use columns and these two fixed predicates.
            # Refuse unsupported metadata rather than silently missing a constraint.
            if any(not isinstance(expression, Column) for expression in rule.expressions):
                raise BackupValidationError()
            where = rule.dialect_options["postgresql"].get("where")
            predicate = str(where) if where is not None else None
            if predicate not in {
                None,
                "external_id IS NOT NULL",
                # uq_record_collection; the NULL-key skip below covers it.
                "collection_id IS NOT NULL",
                "treatment_cycle_id IS NOT NULL AND status = 'scheduled'",
            }:
                raise BackupValidationError()
        seen = set()
        for row in rows:
            values = defaults | row
            if predicate == "treatment_cycle_id IS NOT NULL AND status = 'scheduled'":
                if values.get("treatment_cycle_id") is None or values.get("status") != "scheduled":
                    continue
            key = tuple(values.get(column.key) for column in rule.columns)
            # SQL unique keys treat NULLs as distinct; this also handles the
            # external_id IS NOT NULL index without rejecting manual workouts.
            if any(value is None for value in key):
                continue
            if key in seen:
                raise BackupValidationError()
            seen.add(key)


def _normalize(manifest: dict[str, Any], member_names: frozenset[str]) -> ValidatedBackup:
    # Local import avoids making the table inventory depend on its validator.
    from app.backup.archive import (
        ARCHIVE_FORMAT,
        ARCHIVE_FORMAT_V2,
        ARCHIVE_FORMAT_V3,
        BACKUP_TABLES,
    )

    if not isinstance(manifest, dict) or manifest.get("encrypted") is not True:
        raise BackupValidationError()
    version = manifest.get("format")
    v1 = version == ARCHIVE_FORMAT
    v3 = version == ARCHIVE_FORMAT_V3
    if version not in {ARCHIVE_FORMAT, ARCHIVE_FORMAT_V2, ARCHIVE_FORMAT_V3}:
        raise BackupValidationError()
    inline_v1_shape = v1 or (v3 and "tables" not in manifest)
    envelope = {"format", "encrypted", "family", "key", "created_at", "counts"}
    envelope |= (
        {"members", "records", "documents", "record_document_links"}
        if inline_v1_shape
        else {"tables"}
    )
    if manifest.keys() - envelope:
        raise BackupValidationError()
    family, key = manifest["family"], manifest["key"]
    if set(family) != {"id", "name"} or not isinstance(key, dict):
        raise BackupValidationError()
    family_id = uuid.UUID(family["id"])
    family_name = family["name"]
    if not isinstance(family_name, str) or len(family_name) > 200 or "\x00" in family_name:
        raise BackupValidationError()
    tno_meta: Mapping[str, Any] | None = None
    if v3:
        v3_keys = {
            "custody_mode",
            "key_epoch",
            "pub_vault",
            "pub_vault_sig",
            "pub_vault_private",
            "pub_vault_private_sig",
            "recovery_salt",
            "recovery_wrapped_dek",
            "strict_tno",
        }
        # The key commitments are absent from backups made before they existed.
        if not (v3_keys <= set(key) <= v3_keys | {"kc_std", "kc_priv"}):
            raise BackupValidationError()
        if key["custody_mode"] != "tno_v3":
            raise BackupValidationError()
        kcs: dict[str, bytes | None] = {}
        for name in ("kc_std", "kc_priv"):
            raw = key.get(name)
            kc = _binary(raw) if raw is not None else None
            if kc is not None and len(kc) != 32:
                raise BackupValidationError()
            kcs[name] = kc
        if (
            type(key["key_epoch"]) is not int
            or key["key_epoch"] < 1
            or type(key["strict_tno"]) is not bool
        ):
            raise BackupValidationError()
        pv = _binary(key["pub_vault"]) if key["pub_vault"] is not None else None
        pvs = _binary(key["pub_vault_sig"]) if key["pub_vault_sig"] is not None else None
        pvp = _binary(key["pub_vault_private"]) if key["pub_vault_private"] is not None else None
        pvps = (
            _binary(key["pub_vault_private_sig"])
            if key["pub_vault_private_sig"] is not None
            else None
        )
        salt = _binary(key["recovery_salt"]) if key["recovery_salt"] is not None else b""
        wrapped = (
            _binary(key["recovery_wrapped_dek"]) if key["recovery_wrapped_dek"] is not None else b""
        )
        if not wrapped or wrapped[0] != 0x04 or len(wrapped) != 173:
            raise BackupValidationError()
        if pv is not None and len(pv) != 1216:
            raise BackupValidationError()
        if pvp is not None and len(pvp) != 1216:
            raise BackupValidationError()
        tno_meta = MappingProxyType(
            {
                "custody_mode": "tno_v3",
                "key_epoch": key["key_epoch"],
                "pub_vault": pv,
                "pub_vault_sig": pvs,
                "pub_vault_private": pvp,
                "pub_vault_private_sig": pvps,
                "strict_tno": key["strict_tno"],
                "kc_std": kcs["kc_std"],
                "kc_priv": kcs["kc_priv"],
            }
        )
    else:
        if set(key) != {"recovery_salt", "recovery_wrapped_dek"}:
            raise BackupValidationError()
        salt, wrapped = _binary(key["recovery_salt"]), _binary(key["recovery_wrapped_dek"])
        # Legacy nonce||32-byte-DEK||tag, or version||nonce||DEK||tag.
        if len(salt) != 16 or not (len(wrapped) == 60 or len(wrapped) == 61 and wrapped[0] == 1):
            raise BackupValidationError()
    if "created_at" in manifest:
        datetime.datetime.fromisoformat(manifest["created_at"])
    raw_tables = (
        {
            "family_members": manifest["members"],
            "medical_records": manifest["records"],
            "documents": manifest.get("documents", []),
            "record_document_links": manifest.get("record_document_links", []),
        }
        if inline_v1_shape
        else manifest["tables"]
    )
    if not isinstance(raw_tables, dict) or raw_tables.keys() - RESTORE_POLICIES.keys():
        raise BackupValidationError()
    if "counts" in manifest:
        counts = manifest["counts"]
        if not isinstance(counts, dict) or counts.keys() - RESTORE_POLICIES.keys():
            raise BackupValidationError()
        if any(
            type(count) is not int or count < 0 or count != len(raw_tables.get(name, []))
            for name, count in counts.items()
        ):
            raise BackupValidationError()
    tables: dict[str, list[dict[str, Any]]] = {}
    ids: dict[str, set[uuid.UUID]] = {"families": {family_id}}
    paths = {}
    for model, _, _ in BACKUP_TABLES:
        name = model.__tablename__
        policy = RESTORE_POLICIES[name]
        columns = {column.key: column for column in model.__table__.columns}
        values = raw_tables.get(name, [])
        if not isinstance(values, list):
            raise BackupValidationError()
        rows = tables[name] = []
        seen = ids[name] = set()
        for supplied in values:
            if not isinstance(supplied, dict):
                raise BackupValidationError()
            raw = dict(supplied)
            if name == "hubs":
                # Legacy/invalid ancestry cannot become a public layout on restore.
                raw["inherited_private"] = raw.get("inherited_private") is not False
            if inline_v1_shape:
                raw.setdefault("family_id", str(family_id))
                if name == "record_document_links":
                    raw.setdefault("id", str(uuid.uuid4()))
            if name == "integrations":
                # Legacy credentials are admitted solely to discard them. Never decrypt.
                if "credentials_ciphertext" in raw:
                    value = raw.pop("credentials_ciphertext")
                    if not isinstance(value, str) or len(value) > ((1 << 20) * 4 // 3 + 4):
                        raise BackupValidationError()
                    if len(_binary(value)) > 1 << 20:
                        raise BackupValidationError()
            for field in policy.legacy_discard_fields:
                raw.pop(field, None)
            if name in ("measurements", "measurement_chunks") and "original_unit" in raw:
                from app.models.measurement import MetricType
                from app.services.measurement_units import measurement_original_unit

                raw["original_unit"] = measurement_original_unit(
                    MetricType(raw["metric_type"]), raw.get("unit"), raw["original_unit"]
                )
            if name == "medical_records" and "code_system" in raw:
                # A legacy/invalid taxonomy value restores as uncoded (metadata
                # only; the encrypted concept and display bytes are kept as they are).
                from app.services.records import normalise_record_code_system

                if normalise_record_code_system(raw["code_system"]) is None:
                    raw["code_system"] = None
            if raw.keys() & policy.forbidden_authority_fields:
                raise BackupValidationError()
            allowed = policy.allowed_fields | policy.deferred_blobs
            if name == "documents":
                allowed = policy.allowed_fields | (
                    {"content_ciphertext"}
                    if inline_v1_shape
                    else (policy.deferred_blobs - {"content_ciphertext"}) | {"content_path"}
                )
            if raw.keys() - allowed:
                raise BackupValidationError()
            row: dict[str, Any] = {}
            for field, value in raw.items():
                if field == "content_path":
                    continue
                if value is None:
                    if field not in policy.nullable_fields:
                        raise BackupValidationError()
                    row[field] = None
                else:
                    row[field] = _decode(columns[field], value)
            # Only known model defaults/nullable additions can be absent. Encrypted
            # row IDs are always required: generating a replacement would break AAD.
            for field, column in columns.items():
                if field in policy.forbidden_authority_fields:
                    continue
                if field == "content_ciphertext" and name == "documents" and not inline_v1_shape:
                    continue
                if field not in row and (
                    field == "id"
                    or not column.nullable
                    and column.default is None
                    and column.server_default is None
                ):
                    raise BackupValidationError()
            if name == "medical_records":
                # A legacy row has no precision and follows its actual day; a bad
                # shape refuses the whole restore. Tier-0 only — no ciphertext is read.
                from fastapi import HTTPException

                from app.services.records import normalise_restored_record_dates

                try:
                    row = normalise_restored_record_dates(row)
                except HTTPException:
                    raise BackupValidationError() from None
            if name == "documents":
                # A stamp with no method predates the method column: never read it as an
                # explicit review. A method with no stamp marks nothing.
                method = row.get("extraction_review_method")
                if method not in (None, "explicit", "legacy_unknown"):
                    raise BackupValidationError()
                if row.get("extraction_reviewed_at") is None:
                    row["extraction_review_method"] = None
                elif method is None:
                    row["extraction_review_method"] = "legacy_unknown"
            if "family_id" in columns and row.get("family_id") != family_id:
                raise BackupValidationError()
            row_id = row["id"]
            if row_id in seen:
                raise BackupValidationError()
            seen.add(row_id)
            if name == "documents" and "content_path" in raw:
                path = raw["content_path"]
                if path != f"documents/{row_id}.bin" or path not in member_names:
                    raise BackupValidationError()
                paths[row_id] = path
            # v1 omitted scan_status even for empty blocked tombstones. Older v2
            # restores consequently re-emitted those as blob-less not_scanned rows.
            # A metadata-only import (file_available false) has no bytes by design and keeps
            # its source scan state (pending included); never rewrite or refuse it.
            if (
                name == "documents"
                and row.get("file_available", True) is not False
                and (
                    inline_v1_shape
                    and row.get("content_ciphertext") == b""
                    or not inline_v1_shape
                    and row_id not in paths
                )
            ):
                if row.get("scan_status", "not_scanned") not in {"blocked", "not_scanned"}:
                    raise BackupValidationError()
                row["scan_status"] = "blocked"
            if (
                name == "family_members"
                and row.get("has_photo")
                and row.get("photo_scan_status") != "blocked"
            ):
                if not row.get("photo_ciphertext"):
                    raise BackupValidationError()
            if (
                name == "workout_sessions"
                and row.get("has_route")
                and not row.get("route_ciphertext")
            ):
                raise BackupValidationError()
            if name == "meal_photos" and (
                row.get("image_size_bytes", 0) > 0 or row.get("image_storage_ref")
            ):
                if not row.get("image_ciphertext"):
                    raise BackupValidationError()
            if name == "record_document_links":
                if (row.get("document_id") is None) == (row.get("collection_id") is None):
                    raise BackupValidationError()
            if name == "member_relationships" and row["from_member_id"] == row["to_member_id"]:
                raise BackupValidationError()
            if name == "record_explanations":
                if row.get("state", "queued") not in {
                    "queued",
                    "working",
                    "ready",
                    "basic",
                    "historical",
                    "stale",
                    "failed",
                }:
                    raise BackupValidationError()
                if not 0 <= row.get("inference_attempts", 0) <= 2:
                    raise BackupValidationError()
            # All stored-file references are installation-local. Only the admitted
            # ciphertext can travel; supplied paths are never dereferenced.
            for prefix in ("", "photo_", "route_", "image_"):
                if f"{prefix}storage_backend" in columns:
                    row[f"{prefix}storage_backend"] = "db"
                    row[f"{prefix}storage_ref"] = None
            if name == "integrations":
                row.update(
                    connected_by_user_id=None,
                    status="disabled",
                    last_error=None,
                    last_attempt_at=None,
                    registration_confirmed_at=None,
                )
            if name == "record_explanations" and row.get("state", "queued") in {
                "queued",
                "working",
            }:
                row.update(state="stale", safe_reason="cancelled", payload_ciphertext=None)
            rows.append(row)
    if set(paths.values()) != set(member_names) or len(paths) != len(member_names):
        raise BackupValidationError()
    for name, rows in tables.items():
        policy = RESTORE_POLICIES[name]
        for row in rows:
            for field, target in policy.foreign_keys.items():
                value = row.get(field)
                if value is None or field in policy.forbidden_authority_fields:
                    continue
                target_table = target.split(".")[0]
                if value not in ids[target_table]:
                    if name == "hubs" and field == "record_id":
                        row["record_id"] = None
                        row["inherited_private"] = True
                        continue
                    if (name, field) not in _REFERENCE_FIXUPS:
                        raise BackupValidationError()
                    row[field] = None
            # These source IDs are polymorphic links, rather than SQL FKs.
            if name == "record_explanation_sources":
                source_table = {
                    "record": "medical_records",
                    "document": "documents",
                    "lab_panel": "lab_panels",
                    "supplement": "supplements",
                }.get(row["kind"])
                if source_table is None or row["source_id"] not in ids[source_table]:
                    raise BackupValidationError()
    private_records = {
        row["id"] for row in tables.get("medical_records", []) if row.get("exclude_from_processing")
    }
    for hub in tables.get("hubs", []):
        hub["inherited_private"] = (
            hub["inherited_private"] or hub.get("record_id") in private_records
        )
    for model, _, _ in BACKUP_TABLES:
        _validate_unique_rows(model, tables[model.__tablename__])
    return ValidatedBackup(
        family_id,
        family_name,
        salt,
        wrapped,
        tuple(
            ValidatedTable(
                model, tuple(MappingProxyType(row) for row in tables[model.__tablename__])
            )
            for model, _, _ in BACKUP_TABLES
        ),
        MappingProxyType(paths),
        tno_meta,
    )


def _fixup_cross_refs(tables: dict[str, list[dict[str, Any]]]) -> None:
    """Compatibility helper for documented local and missing hub source references."""
    for table, field in _REFERENCE_FIXUPS:
        target = RESTORE_POLICIES[table].foreign_keys[field].split(".")[0]
        ids = {row.get("id") for row in tables.get(target, [])}
        for row in tables.get(table, []):
            if row.get(field) is not None and row[field] not in ids:
                row[field] = None
                if table == "hubs":
                    row["inherited_private"] = True


def restore_descriptor() -> dict[str, Any]:
    """Trusted bounded worker schema derived from the reviewed field policies.

    The original stays in the parent. A child cannot supply or amend its schema.
    """
    from app.backup.archive import BACKUP_TABLES, _encode_value

    result = {}
    for model, _, _ in BACKUP_TABLES:
        name = model.__tablename__
        policy = RESTORE_POLICIES[name]
        fields = {}
        for column in model.__table__.columns:
            if column.key not in policy.allowed_fields | policy.deferred_blobs:
                continue
            kind = column.type
            rule: dict[str, Any] = {
                "nullable": column.key in policy.nullable_fields,
                "required": column.key == "id"
                or not column.nullable
                and column.default is None
                and column.server_default is None,
            }
            if isinstance(kind, LargeBinary):
                rule["kind"] = "bytes"
            elif isinstance(kind, Uuid):
                rule["kind"] = "uuid"
            elif isinstance(kind, SAEnum):
                values = (
                    [_encode_value(value) for value in kind.enum_class]
                    if kind.enum_class is not None
                    else kind.enums
                )
                rule.update(kind="enum", values=values)
            elif isinstance(kind, DateTime):
                rule["kind"] = "datetime"
            elif isinstance(kind, Date):
                rule["kind"] = "date"
            elif isinstance(kind, Time):
                rule["kind"] = "time"
            elif isinstance(kind, Boolean):
                rule["kind"] = "bool"
            elif isinstance(kind, Integer):
                rule.update(kind="int", bits=64 if str(kind) == "BIGINT" else 32)
            elif isinstance(kind, Float):
                rule["kind"] = "float"
            elif isinstance(kind, String):
                rule.update(kind="str", length=kind.length)
            elif isinstance(kind, JSON):
                rule.update(
                    kind="json",
                    object=(name, column.key)
                    in {
                        ("supplements", "schedule"),
                        ("supplements", "previous_schedule"),
                        ("nutrition_goals", "nutrient_targets"),
                        ("meal_presets", "nutrients"),
                    },
                )
            else:
                raise BackupValidationError()
            if name in ("measurements", "measurement_chunks") and column.key == "original_unit":
                # This non-authoritative spelling is normalized/discarded in the parent,
                # before typed decoding; invalid provenance never loses an observation.
                rule["kind"] = "measurement_provenance"
            if name == "hubs" and column.key == "inherited_private":
                # The parent treats every value except literal false as restricted.
                rule.update(kind="privacy_latch", nullable=True)
            fields[column.key] = rule
        unique_rules = []
        sql_table = model.__table__
        unique_constraints = [
            rule for rule in sql_table.constraints if isinstance(rule, UniqueConstraint)
        ]
        unique_constraints.extend(index for index in sql_table.indexes if index.unique)
        for constraint in unique_constraints:
            predicate = None
            if isinstance(constraint, Index):
                where = constraint.dialect_options["postgresql"].get("where")
                predicate = str(where) if where is not None else None
                if predicate not in {
                    None,
                    "external_id IS NOT NULL",
                    # uq_record_collection (now also in the ORM).
                    "collection_id IS NOT NULL",
                    "treatment_cycle_id IS NOT NULL AND status = 'scheduled'",
                }:
                    raise BackupValidationError()
            unique_rules.append(
                {"fields": [column.key for column in constraint.columns], "predicate": predicate}
            )
        defaults = {
            column.key: _encode_value(column.default.arg)
            for column in sql_table.columns
            if column.default is not None and column.default.is_scalar
        }
        result[name] = {
            "fields": fields,
            "unique": unique_rules,
            "defaults": defaults,
            "foreign_keys": {
                field: target.split(".")[0]
                for field, target in policy.foreign_keys.items()
                if field not in policy.forbidden_authority_fields
            },
            "fixups": sorted(field for table, field in _REFERENCE_FIXUPS if table == name),
            "discard": sorted(policy.legacy_discard_fields),
        }
    return result
