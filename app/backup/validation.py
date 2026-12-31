"""Explicit, side-effect-free admission of encrypted family backup rows.

Field permission is pinned here. SQLAlchemy types decode admitted fields only;
new model columns and foreign keys require a policy review and drift-test update.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import math
import os
import sqlite3
import tempfile
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Set
from dataclasses import dataclass
from functools import partial
from pathlib import Path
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

from app.backup.limits import BACKUP_FORMAT, BackupLimits
from app.backup.limits import BackupValidationError as BackupValidationError


@dataclass(frozen=True)
class RestoreTablePolicy:
    allowed_fields: frozenset[str]
    forbidden_authority_fields: frozenset[str]
    deferred_blobs: frozenset[str]
    nullable_fields: frozenset[str]
    foreign_keys: Mapping[str, str]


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
        "outsider !graduation_wrap? id created_at updated_at"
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
        "measured_at source source_id?=health_data_sources.id source_app? total_day? "
        "!left_at? !left_from? document_id?=documents.id origin_id?=measurements.id "
        "!written_by_user_id?=users.id value_ciphertext notes_ciphertext? original_unit? id "
        "created_at updated_at"
    ),
    "measurement_chunks": (
        "family_id=families.id member_id=family_members.id metric_type custom_metric? unit? source "
        "source_id?=health_data_sources.id source_app? day start_at end_at count "
        "payload_ciphertext? original_unit? "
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
        "taken_at? status source dose_ciphertext? reminder_event_id? reminder_on? "
        "reminder_time? id created_at updated_at"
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
        "exclude_from_processing event_type is_reminder metric_type? custom_metric? "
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
    "supplement_catalog_items": (
        "family_id?=families.id kind name default_dose? default_unit? form? category? source "
        "external_id? unii? id created_at updated_at"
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


def _policy(specification: str) -> RestoreTablePolicy:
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
    )


RESTORE_POLICIES = {name: _policy(fields) for name, fields in _POLICY_FIELDS.items()}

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


# The column whose ciphertext travels as a file of its own, ``<table>/<row id>.bin``, and the
# prefix of its storage columns. The row names the file in ``content_path``.
FILE_COLUMNS = {
    "family_members": ("photo_", "photo_ciphertext"),
    "documents": ("", "content_ciphertext"),
    "workout_sessions": ("route_", "route_ciphertext"),
    "meal_photos": ("image_", "image_ciphertext"),
}


@dataclass(frozen=True)
class ValidatedTable:
    """``rows`` reads and decodes the table again, one row at a time, on every use."""

    model: type[Any]
    _read: Callable[[], Iterator[dict[str, Any]]]

    @property
    def rows(self) -> Iterator[dict[str, Any]]:
        return self._read()


@dataclass(frozen=True)
class ValidatedBackup:
    family_id: uuid.UUID
    family_name: str
    recovery_salt: bytes
    recovery_wrapped_dek: bytes
    tables: tuple[ValidatedTable, ...]
    files: frozenset[str]
    tno_key_metadata: Mapping[str, Any]
    index: BackupIndex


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
        decoded = uuid.UUID(value)
        if str(decoded) != value:
            raise BackupValidationError()
        return decoded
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
        return value
    else:
        raise BackupValidationError()
    return value


@dataclass(frozen=True)
class _Schema:
    model: type[Any]
    policy: RestoreTablePolicy
    columns: Mapping[str, Any]
    permitted: frozenset[str]
    # Only known model defaults/nullable additions can be absent. Encrypted
    # row IDs are always required: generating a replacement would break AAD.
    required: frozenset[str]
    unique: tuple[tuple[tuple[str, ...], bool], ...]
    defaults: Mapping[str, Any]


def _schema(model: type[Any]) -> _Schema:
    table = model.__table__
    name = table.name
    policy = RESTORE_POLICIES[name]
    columns = {column.key: column for column in table.columns}
    permitted = policy.allowed_fields | policy.deferred_blobs
    file_column = None
    if name in FILE_COLUMNS:
        file_column = FILE_COLUMNS[name][1]
        permitted = (permitted - {file_column}) | {"content_path"}
    return _Schema(
        model,
        policy,
        columns,
        permitted,
        frozenset(
            field
            for field, column in columns.items()
            if field not in policy.forbidden_authority_fields
            and field != file_column
            and (
                field == "id"
                or not column.nullable
                and column.default is None
                and column.server_default is None
            )
        ),
        _unique_rules(table),
        {
            column.key: column.default.arg
            for column in table.columns
            if column.default is not None and column.default.is_scalar
        },
    )


def _unique_rules(table: Any) -> tuple[tuple[tuple[str, ...], bool], ...]:
    """Unique keys from the mapper: their fields, and whether only scheduled cycle events count."""
    rules = [rule for rule in table.constraints if isinstance(rule, UniqueConstraint)]
    rules.extend(index for index in table.indexes if index.unique)
    result = []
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
        result.append(
            (
                tuple(column.key for column in rule.columns),
                predicate == "treatment_cycle_id IS NOT NULL AND status = 'scheduled'",
            )
        )
    return tuple(result)


# These source IDs are polymorphic links, rather than SQL FKs.
_EXPLANATION_SOURCES = {
    "record": "medical_records",
    "document": "documents",
    "lab_panel": "lab_panels",
    "supplement": "supplements",
}


class BackupIndex:
    """Every admitted row's id, unique keys and later links, in a private temporary file.

    A family can have millions of rows, so none of this is kept in memory. The file holds
    row ids and hashes, and its name is removed at once: nothing outlives the process.
    """

    def __init__(self, directory: Path | None = None) -> None:
        name = None
        if directory is not None:
            handle, name = tempfile.mkstemp(prefix="restore-index-", dir=directory)
            os.close(handle)
        try:
            # An empty name is a file that SQLite makes and unlinks itself.
            self._db = sqlite3.connect(name or "", isolation_level=None)
            for statement in (
                "PRAGMA journal_mode = OFF",
                "PRAGMA synchronous = OFF",
                "PRAGMA locking_mode = EXCLUSIVE",
                "PRAGMA temp_store = MEMORY",
                "PRAGMA cache_size = -65536",
                "CREATE TABLE ids (place INTEGER, id BLOB, private INTEGER,"
                " PRIMARY KEY (place, id)) WITHOUT ROWID",
                "CREATE TABLE keys (hash BLOB PRIMARY KEY) WITHOUT ROWID",
                "CREATE TABLE later (place INTEGER, id BLOB, field TEXT, target INTEGER,"
                " value BLOB)",
                "BEGIN",
            ):
                self._run(statement)
        finally:
            if name is not None:
                Path(name).unlink()

    def _run(self, statement: str, *values: Any) -> sqlite3.Cursor:
        try:
            return self._db.execute(statement, values)
        except sqlite3.IntegrityError:
            raise BackupValidationError() from None
        except sqlite3.Error as exc:  # a full disk, like any other failed write
            raise OSError("the index of a backup could not be written") from exc

    def add(self, place: int, row_id: uuid.UUID, *, private: bool) -> None:
        self._run("INSERT INTO ids VALUES (?, ?, ?)", place, row_id.bytes, private)

    def add_key(self, key: tuple[Any, ...]) -> None:
        digest = hashlib.blake2b(repr(key).encode(), digest_size=16).digest()
        self._run("INSERT INTO keys VALUES (?)", digest)

    def private(self, place: int, row_id: uuid.UUID) -> bool | None:
        """Whether an admitted row is private; None for a row that is not in the backup."""
        found = self._run(
            "SELECT private FROM ids WHERE place = ? AND id = ?", place, row_id.bytes
        ).fetchone()
        return None if found is None else bool(found[0])

    def add_later(
        self, place: int, row_id: uuid.UUID, field: str, target: int, value: uuid.UUID
    ) -> None:
        self._run(
            "INSERT INTO later VALUES (?, ?, ?, ?, ?)",
            place,
            row_id.bytes,
            field,
            target,
            value.bytes,
        )

    def settle(self, optional: Set[tuple[int, str]]) -> None:
        """Drop the ``optional`` links to rows that are not here, and refuse any other."""
        missing = (
            "FROM later WHERE NOT EXISTS"
            " (SELECT 1 FROM ids WHERE ids.place = later.target AND ids.id = later.value)"
        )
        found = set(self._run(f"SELECT DISTINCT place, field {missing}"))  # noqa: S608
        if found - optional:
            raise BackupValidationError()
        if found:
            self._run(f"DELETE {missing}")  # noqa: S608

    def ids(self, place: int) -> Iterator[uuid.UUID]:
        for (value,) in self._run("SELECT id FROM ids WHERE place = ?", place):
            yield uuid.UUID(bytes=value)

    def later(self) -> Iterator[tuple[int, uuid.UUID, str, uuid.UUID]]:
        """The links to set once every row is there: table, row, field and the row it names."""
        for place, row_id, field, value in self._run("SELECT place, id, field, value FROM later"):
            yield place, uuid.UUID(bytes=row_id), field, uuid.UUID(bytes=value)

    def close(self) -> None:
        self._db.close()


class BackupAdmission:
    """Admits a backup row by row before any recovery KDF, unwrap or destination I/O.

    Add the rows table by table in the order of ``BACKUP_TABLES``, then call ``finish``.
    """

    def __init__(
        self, family_id: uuid.UUID, limits: BackupLimits, *, directory: Path | None = None
    ) -> None:
        # Local import avoids making the table inventory depend on its validator.
        from app.backup.archive import BACKUP_TABLES

        self.family_id = family_id
        self.counts = {model.__tablename__: 0 for model, _, _ in BACKUP_TABLES}
        self.files: set[str] = set()
        self._limits = limits
        self._schemas = {model.__tablename__: _schema(model) for model, _, _ in BACKUP_TABLES}
        self._places = {name: place for place, name in enumerate(self.counts)}
        self._current = 0
        self._total = 0
        self.index = BackupIndex(directory)

    def add(self, table: str, raw: dict[str, Any]) -> None:
        try:
            self._add(table, raw)
        except BackupValidationError:
            raise
        except _REFUSED:
            raise BackupValidationError() from None

    def _add(self, name: str, raw: dict[str, Any]) -> None:
        place, schema = self._places[name], self._schemas[name]
        if place < self._current:
            raise BackupValidationError()
        self._current = place
        self._total += 1
        if self._total > self._limits.max_rows:
            raise BackupValidationError("input_limit_exceeded")
        row, has_file = _decode_row(schema, raw, self.family_id)
        row_id = row["id"]
        self.index.add(place, row_id, private=row.get("exclude_from_processing") is True)
        self.counts[name] += 1
        if has_file:
            self.files.add(f"{name}/{row_id}.bin")
            # With the manifest.
            if len(self.files) + 1 > self._limits.max_members:
                raise BackupValidationError("input_limit_exceeded")
        for number, (fields, scheduled_only) in enumerate(schema.unique):
            values = {**schema.defaults, **row}
            if scheduled_only and values.get("status") != "scheduled":
                continue
            key = tuple(values.get(field) for field in fields)
            # SQL unique keys treat NULLs as distinct; this also handles the
            # external_id IS NOT NULL index without rejecting manual workouts.
            if not any(value is None for value in key):
                self.index.add_key((place, number, *key))
        for field, target, value in self._links(name, row):
            if target >= place:
                self.index.add_later(place, row_id, field, target, value)
            elif (
                self.index.private(target, value) is None and (name, field) not in _REFERENCE_FIXUPS
            ):
                raise BackupValidationError()

    def _links(self, name: str, row: dict[str, Any]) -> Iterator[tuple[str, int, uuid.UUID]]:
        policy = self._schemas[name].policy
        for field, target in policy.foreign_keys.items():
            value = row.get(field)
            target_table = target.split(".")[0]
            if value is not None and target_table in self._places:
                yield field, self._places[target_table], value
        if name == "record_explanation_sources":
            yield "source_id", self._places[_EXPLANATION_SOURCES[row["kind"]]], row["source_id"]

    def _rows(self, name: str, read: _ReadRows) -> Iterator[dict[str, Any]]:
        """The rows as they are inserted: a link to a later row is set afterwards."""
        place, schema = self._places[name], self._schemas[name]
        for raw in read(name):
            row, _ = _decode_row(schema, raw, self.family_id)
            missing_record = False
            for field, target, value in list(self._links(name, row)):
                if target >= place:
                    if field in schema.policy.nullable_fields:
                        row[field] = None
                    continue
                private = self.index.private(target, value)
                if private is None:
                    row[field] = None
                    missing_record = True
                elif name == "hubs" and field == "record_id" and private:
                    row["inherited_private"] = True
            if name == "hubs" and missing_record:
                row["inherited_private"] = True
            yield row

    def finish(self, manifest: dict[str, Any], read: _ReadRows) -> ValidatedBackup:
        """``read`` gives a table's rows again, as they were added."""
        self.index.settle({(self._places[name], field) for name, field in _REFERENCE_FIXUPS})
        family_id, counts, build = read_envelope(manifest)
        if family_id != self.family_id or counts != self.counts:
            raise BackupValidationError()
        tables = tuple(
            ValidatedTable(schema.model, partial(self._rows, name, read))
            for name, schema in self._schemas.items()
        )
        return build(tables=tables, files=frozenset(self.files), index=self.index)


_ReadRows = Callable[[str], Iterable[dict[str, Any]]]
# Never include attacker-controlled keys, field values or decoder messages.
_REFUSED = (ValueError, TypeError, KeyError, OverflowError, RecursionError, AttributeError)


def read_envelope(
    manifest: dict[str, Any],
) -> tuple[uuid.UUID, dict[str, int], Callable[..., ValidatedBackup]]:
    """The family id, the number of rows in each table, and the backup without its rows."""
    try:
        return _read_envelope(manifest)
    except _REFUSED:
        raise BackupValidationError() from None


def _read_envelope(
    manifest: dict[str, Any],
) -> tuple[uuid.UUID, dict[str, int], Callable[..., ValidatedBackup]]:
    if not isinstance(manifest, dict) or manifest.get("encrypted") is not True:
        raise BackupValidationError()
    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupValidationError()
    if manifest.keys() != {"format", "encrypted", "family", "key", "created_at", "counts"}:
        raise BackupValidationError()
    family, key = manifest["family"], manifest["key"]
    if set(family) != {"id", "name"} or not isinstance(key, dict):
        raise BackupValidationError()
    family_id = uuid.UUID(family["id"])
    if str(family_id) != family["id"]:
        raise BackupValidationError()
    family_name = family["name"]
    if not isinstance(family_name, str) or len(family_name) > 200 or "\x00" in family_name:
        raise BackupValidationError()
    if set(key) != {
        "custody_mode",
        "key_epoch",
        "pub_vault",
        "pub_vault_sig",
        "pub_vault_private",
        "pub_vault_private_sig",
        "recovery_salt",
        "recovery_wrapped_dek",
        "strict_tno",
        "kc_std",
        "kc_priv",
    }:
        raise BackupValidationError()
    if key["custody_mode"] != "tno_v3":
        raise BackupValidationError()
    kcs: dict[str, bytes | None] = {}
    for name in ("kc_std", "kc_priv"):
        raw = key[name]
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
        _binary(key["pub_vault_private_sig"]) if key["pub_vault_private_sig"] is not None else None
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
    datetime.datetime.fromisoformat(manifest["created_at"])
    counts = manifest["counts"]
    if counts.keys() - RESTORE_POLICIES.keys() or any(
        type(count) is not int or count < 0 for count in counts.values()
    ):
        raise BackupValidationError()
    return (
        family_id,
        # A backup made before a table existed has no rows of it.
        dict.fromkeys(RESTORE_POLICIES, 0) | counts,
        partial(
            ValidatedBackup,
            family_id=family_id,
            family_name=family_name,
            recovery_salt=salt,
            recovery_wrapped_dek=wrapped,
            tno_key_metadata=tno_meta,
        ),
    )


def _decode_row(
    schema: _Schema, supplied: dict[str, Any], family_id: uuid.UUID
) -> tuple[dict[str, Any], bool]:
    """One row as it is stored, and whether it has a file; never what another row says."""
    name = schema.model.__tablename__
    raw = dict(supplied)
    if name == "hubs":
        # Legacy/invalid ancestry cannot become a public layout on restore.
        raw["inherited_private"] = raw.get("inherited_private") is not False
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
    if raw.keys() - schema.permitted:
        raise BackupValidationError()
    row: dict[str, Any] = {}
    for field, value in raw.items():
        if field == "content_path":
            continue
        if value is None:
            if field not in schema.policy.nullable_fields:
                raise BackupValidationError()
            row[field] = None
        else:
            row[field] = _decode(schema.columns[field], value)
    # Only known model defaults/nullable additions can be absent. Encrypted
    # row IDs are always required: generating a replacement would break AAD.
    if schema.required - row.keys():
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
    if "family_id" in schema.columns and row.get("family_id") != family_id:
        raise BackupValidationError()
    has_file = "content_path" in raw
    if has_file and raw["content_path"] != f"{name}/{row['id']}.bin":
        raise BackupValidationError()
    # A document with no file member is a blocked tombstone.
    # A metadata-only import (file_available false) has no bytes by design and keeps
    # its source scan state (pending included); never rewrite or refuse it.
    if name == "documents" and row.get("file_available", True) is not False and not has_file:
        if row.get("scan_status", "not_scanned") not in {"blocked", "not_scanned"}:
            raise BackupValidationError()
        row["scan_status"] = "blocked"
    if (
        name == "family_members"
        and row.get("has_photo")
        and row.get("photo_scan_status") != "blocked"
    ):
        if not has_file:
            raise BackupValidationError()
    if name == "workout_sessions" and row.get("has_route") and not has_file:
        raise BackupValidationError()
    if name == "meal_photos" and (
        row.get("image_size_bytes", 0) > 0 or row.get("image_storage_ref")
    ):
        if not has_file:
            raise BackupValidationError()
    if name == "record_document_links":
        if (row.get("document_id") is None) == (row.get("collection_id") is None):
            raise BackupValidationError()
    if name == "member_relationships" and row["from_member_id"] == row["to_member_id"]:
        raise BackupValidationError()
    if name == "record_explanation_sources" and row["kind"] not in _EXPLANATION_SOURCES:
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
        if f"{prefix}storage_backend" in schema.columns:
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
    return row, has_file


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
            if (
                column.key not in policy.allowed_fields | policy.deferred_blobs
                or column.key == (FILE_COLUMNS.get(name, ("", ""))[1])
            ):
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
        result[name] = {"fields": fields, "file": name in FILE_COLUMNS}
    return result
