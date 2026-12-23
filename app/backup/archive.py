"""Portable, still-encrypted backup archives.

A backup archive is the answer to "how do I not lose my data" AND "how do I move
to another server" — without ever exposing plaintext and without needing the
original KMS master key.

Key properties:

* **The archive carries only ciphertext.** Record content is copied out exactly
  as stored (already AES-GCM encrypted under the family DEK). The archive builder
  never opens the crypto boundary, so producing a backup reveals no plaintext.
* **The DEK travels recovery-wrapped, not KMS-wrapped.** We include the
  recovery-code wrapping of the DEK. On restore, the target instance re-derives
  the DEK from the recovery code and re-wraps it under ITS own KMS master key
  (see ``rewrap_from_recovery``). This is what makes a backup restorable on a
  fresh box / new SaaS tenant.
* **Record ids are preserved on restore.** Field encryption binds ciphertext to
  ``record:<id>`` via GCM AAD, so the original id must survive the round trip or
  decryption would fail.

Two container formats:

* **v1 (legacy)** — one JSON document with every field (including document blobs)
  base64-inlined. Kept readable for restore only.
* **v2 (current)** — a ZIP: ``manifest.json`` carries every table's rows (small
  ciphertext fields as base64), and each document's raw ciphertext is its own zip
  member (``documents/<id>.bin``) streamed one row at a time — so building or
  restoring a backup never holds the document corpus in RAM. v2 also extends
  coverage to (nearly) every family-scoped health domain via a generic column
  dump; :data:`BACKUP_EXCLUDED_TABLES` names the deliberate exceptions, and the
  coverage test in ``tests/test_scaling_backup.py`` fails when a new family-scoped
  model is neither covered nor excluded.

Without the recovery code, the archive is inert — it is encrypted at rest by
construction.
"""

from __future__ import annotations

import base64
import datetime
import enum
import io
import json
import tempfile
import uuid
import zipfile
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import IO, Any, BinaryIO, cast

from sqlalchemy import LargeBinary, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.audit.log import AuditDetails, record_audit
from app.backup.inventory import inventory_zip, iter_decoded_member, read_bounded_json
from app.backup.limits import BackupLimits, DecodeBudget
from app.backup.validation import (  # noqa: F401 -- historical import-run helper
    RESTORE_POLICIES,
    BackupValidationError,
    ValidatedBackup,
    _fixup_cross_refs,
    normalize_backup,
)
from app.extensions import extension_backup_excluded
from app.models.annotation import MeasurementAnnotation
from app.models.assessment import Assessment
from app.models.audit import AuditAction
from app.models.care_provider import CareProvider, CareProviderRecordLink
from app.models.checkin import DailyCheckin
from app.models.cycle import CycleLog
from app.models.cycle_preference import CyclePreference
from app.models.document import (
    Document,
    DocumentCollection,
    RecordDocumentLink,
)
from app.models.dose import DoseLog
from app.models.episode import Episode
from app.models.exercise import (
    ExerciseCatalogItem,
    WorkoutExercise,
    WorkoutGoal,
    WorkoutPlan,
    WorkoutRoutine,
    WorkoutSession,
    WorkoutSet,
)
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey, VaultBatch
from app.models.genetics import GeneticVariant
from app.models.hub import Hub
from app.models.immunization import Immunization
from app.models.import_run import ImportRun
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.intake import IntakeSubmission
from app.models.integration import ConnectorDeletion, Integration
from app.models.journal import JournalEntry
from app.models.lab import LabPanel, LabResult
from app.models.lifestyle import SocialHistory, WeightGoal
from app.models.measurement import HealthDataSource, Measurement, MeasurementChunk
from app.models.metric_range import MetricRange
from app.models.newborn import NewbornLog
from app.models.nutrition import (
    FoodCatalogItem,
    FoodEntry,
    MealPhoto,
    MealPreset,
    NutritionGoal,
)
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.models.relationship import MemberRelationship
from app.models.schedule import CalendarEvent
from app.models.sleep import SleepEntry
from app.models.stand_test import StandTest
from app.models.supplement import (
    Supplement,
    SupplementIntake,
    SupplementSpan,
    SupplementStockEvent,
)
from app.models.treatment import TreatmentCycle
from app.security import recovery
from app.security.boundary import (
    open_family_cipher,
    recovery_preparation_engine,
    require_recovery_preparation_phase,
    rewrap_from_recovery,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rls import grant_session_rls_family
from app.services.erasure.guard import assert_not_erased
from app.services.measurement import mark_rollups_stale
from app.services.zip_build import AsyncZipWriter, ZipBuildSlot, build_entrance

ARCHIVE_FORMAT = "dossiermd.backup.v1"
ARCHIVE_FORMAT_V2 = "dossiermd.backup.v2"
ARCHIVE_FORMAT_V3 = "dossiermd.backup.v3"

# In-RAM cap before the spooled zip spills to disk.
_SPOOL_MEMORY_CAP = 16 << 20


def _b64(data: bytes | None) -> str | None:
    return base64.b64encode(data).decode("ascii") if data is not None else None


def _unb64(data: str | None) -> bytes | None:
    return base64.b64decode(data) if data is not None else None


# ---------------------------------------------------------------------------
# v2: generic ciphertext-as-is row (de)serialisation
# ---------------------------------------------------------------------------
#
# The backup copies every column verbatim (ciphertext stays ciphertext), so any
# family-scoped table can be carried mechanically: dump each mapped column to a
# JSON-safe value, restore by decoding against the column's type. Ids are
# preserved (AAD binds ciphertext to the row id).

# Ordered FK-safe: parents before children (mirrors app/export/portable.py).
# Each entry: (model, columns excluded from the dump, deferred attrs to undefer).
BACKUP_TABLES: list[tuple[type[Any], frozenset[str], tuple[str, ...]]] = [
    # user_id links a login account, which is not part of a family backup — and so does
    # journal_author_user_id (the login a person's journal belongs to): carrying it to a fresh
    # instance would point at accounts that don't exist there, sealing every adult's journal
    # forever and 409-ing every re-link. Restore remains the recovery-phrase holder's path;
    # every journal ROW still rides the backup.
    (FamilyMember, frozenset({"user_id", "journal_author_user_id"}), ("photo_ciphertext",)),
    (VaultBatch, frozenset(), ()),
    (MemberRelationship, frozenset(), ()),
    (MedicalRecord, frozenset(), ()),
    (DocumentCollection, frozenset(), ()),
    # The raw blob travels as its own zip member (documents/<id>.bin), streamed
    # one row at a time; text_ciphertext + llm_candidates_ciphertext are fetched per-id
    # alongside it. Both are DEFERRED, so they must be excluded here or _dump_row triggers an
    # implicit per-row load (MissingGreenlet under async) — and both are re-attached below so a
    # restore keeps them.
    (
        Document,
        frozenset(
            {
                "content_ciphertext",
                "text_ciphertext",
                "llm_candidates_ciphertext",
                "extraction_metadata_ciphertext",
            }
        ),
        (),
    ),
    (RecordDocumentLink, frozenset(), ()),
    # IDs/AAD preserved; login provenance and durable jobs do not travel.
    (RecordExplanation, frozenset({"requested_by"}), ("request_ciphertext", "payload_ciphertext")),
    (RecordExplanationSource, frozenset(), ()),
    (HealthDataSource, frozenset(), ()),
    # Import history — INCLUDED (unlike archive_imports, which is a dedup fingerprint with
    # no meaning off this install): a restore that brought back a family's readings but not
    # the record of where they came from would leave every auto-created file-import source
    # with arrivals it can't account for. Placed after FamilyMember + HealthDataSource
    # (member_id / source_id FKs). Both Tier-1 columns are deferred() and MUST be undeferred
    # here or _dump_row triggers an implicit load and raises MissingGreenlet under async.
    # `requested_by` is EXCLUDED for the same reason FamilyMember excludes user_id: it links a
    # login account, and no users rows travel in a family backup — dumping it would insert a
    # dangling FK on restore, which Postgres enforces.
    (ImportRun, frozenset({"requested_by"}), ("staged_ciphertext", "errors_ciphertext")),
    # written_by_user_id links a login account, which no family backup carries.
    (Measurement, frozenset({"written_by_user_id"}), ()),
    # Packed device time-series days — PRIMARY data (unlike the rollup cache below in
    # BACKUP_EXCLUDED_TABLES): after compaction the chunk is the only copy of those
    # readings. Ciphertext rides verbatim; ids are preserved so the id-bound AAD holds.
    # The deferred payload must be undeferred or the dump lazy-loads per row.
    (MeasurementChunk, frozenset(), ("payload_ciphertext",)),
    (MetricRange, frozenset(), ()),
    (SocialHistory, frozenset(), ()),
    (JournalEntry, frozenset(), ()),
    (WeightGoal, frozenset(), ()),
    (MeasurementAnnotation, frozenset(), ()),
    (DoseLog, frozenset(), ()),
    (SleepEntry, frozenset(), ()),
    (Supplement, frozenset(), ()),
    (SupplementIntake, frozenset(), ()),
    (SupplementSpan, frozenset(), ()),
    (SupplementStockEvent, frozenset(), ()),
    # After records + supplements (record_id / supplement_id FKs).
    (CalendarEvent, frozenset(), ()),
    (Assessment, frozenset(), ()),
    # Pending/applied intake submissions (Tier-1 answers) — member-scoped, so after members.
    (IntakeSubmission, frozenset(), ()),
    (LabPanel, frozenset(), ()),
    (LabResult, frozenset(), ()),
    # Only this family's custom catalog rows (family_id filter excludes globals).
    (ExerciseCatalogItem, frozenset(), ()),
    (WorkoutSession, frozenset(), ("route_ciphertext",)),
    (WorkoutExercise, frozenset(), ()),
    (WorkoutSet, frozenset(), ()),
    (WorkoutGoal, frozenset(), ()),
    (WorkoutRoutine, frozenset(), ()),
    (WorkoutPlan, frozenset(), ()),
    (FoodCatalogItem, frozenset(), ()),
    # Before FoodEntry: entries carry meal_photo_id (the restore loop flushes per table).
    # uploaded_by_user_id links a login account, which no family backup carries: a
    # restored photo has an unknown uploader, so it is never sent to an external AI).
    (MealPhoto, frozenset({"uploaded_by_user_id"}), ("image_ciphertext",)),
    (FoodEntry, frozenset(), ()),
    (NutritionGoal, frozenset(), ()),
    (MealPreset, frozenset(), ()),
    (Episode, frozenset(), ()),
    (CareProvider, frozenset(), ()),
    # After records + care_providers (FKs on both).
    (CareProviderRecordLink, frozenset(), ()),
    (InsurancePolicy, frozenset(), ()),
    (InsuranceClaim, frozenset(), ()),
    (MedicalExpense, frozenset(), ()),
    (NewbornLog, frozenset(), ()),
    (GeneticVariant, frozenset(), ()),
    (TreatmentCycle, frozenset(), ()),
    (CycleLog, frozenset(), ()),
    (CyclePreference, frozenset(), ()),
    (DailyCheckin, frozenset(), ()),
    (StandTest, frozenset(), ()),
    (Pregnancy, frozenset(), ()),
    (PregnancyLog, frozenset(), ()),
    (Immunization, frozenset(), ()),
    # Hub layouts (Tier-1 payload rides verbatim; ids preserved so the hub:<id> AAD holds).
    # After records (record_id FK). created_by_user_id links a login account, which no
    # family backup carries — excluded exactly like ImportRun.requested_by.
    (Hub, frozenset({"created_by_user_id"}), ()),
    (Integration, frozenset({"credentials_ciphertext", "connected_by_user_id"}), ()),
    # So a reconnect after a restore does not backfill what the person had deleted.
    (ConnectorDeletion, frozenset(), ()),
]


OPERATOR_EXCLUSION_REASON = (
    "Operator console identities, factors and sessions; never restored or exported with "
    "family health data."
)

# Tables deliberately NOT carried by the backup, each with the reason. This includes
# selected instance-local operational tables as well as family-scoped tables. The
# coverage test (tests/test_scaling_backup.py) walks the model registry and fails when
# a family-scoped model is neither in BACKUP_TABLES nor here — so a new domain can't
# silently fall out of disaster recovery.
BACKUP_EXCLUDED_TABLES: dict[str, str] = {
    "reminder_work_cursors": (
        "Recreated reminder-scheduling scan cursor; installation-local, never "
        "patient record or portable authority. A restore starts from NULL cursors."
    ),
    "integration_dedup_ledger": (
        "Transient HMAC deduplication cache for cloud wearable overlap windows; rebuilt "
        "automatically on sync and holds no health content."
    ),
    "auth_sessions": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "refresh_credentials": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "browser_auth_contexts": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "legacy_refresh_exchanges": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "totp_used_steps": (
        "Account authentication state; never restored or exported with family health data."
    ),
    # The operator realm is installation authority, never patient data.
    **{
        name: OPERATOR_EXCLUSION_REASON
        for name in (
            "admin_users",
            "admin_webauthn_credentials",
            "admin_enrollment_capabilities",
            "admin_webauthn_challenges",
            "admin_session_assurance",
            "admin_step_up_receipts",
            "admin_security_notices",
        )
    },
    **{
        name: "Operator security telemetry; never restored or exported with family health data."
        for name in (
            "secops_events",
            "secops_alerts",
            "secops_mutes",
            "secops_blocks",
            "secops_unwrap_hourly",
        )
    },
    "auth_security_notices": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "account_rescue_links": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "password_reset_holds": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "password_reset_authorities": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "sse_tickets": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "person_creation_daily": (
        "Per-login daily new-person counters; abuse metadata, never restored"
    ),
    "clinical_data_repair_state": (
        "instance-local repair checkpoints; restored families rediscover work"
    ),
    "connection_codes": (
        "transient connection discovery authority; never exported/restored; "
        "create a new code after restore"
    ),
    "users": "Account authentication state; never restored or exported with family health data.",
    "user_devices": (
        "Account authentication state; never restored or exported with family health data."
    ),
    "instance_settings": (
        "installation settings/authority-repair checkpoints; never portable patient authority"
    ),
    "erasure_ledger_entries": (
        "Installation-local cache/checkpoint of the external erasure ledger index; "
        "ids and fixed state only. Must never roll back with a database restore."
    ),
    "erasure_ledger_checkpoints": (
        "Installation-local cache/checkpoint of the external erasure ledger index; "
        "ids and fixed state only. Must never roll back with a database restore."
    ),
    "restore_replays": (
        "Installation restore/replay fence; ids and fixed state only. Every "
        "restore recreates a pending generation; no completion authority rides a backup."
    ),
    "family_keys": "restored via the recovery-wrapped DEK in the `key` block, not row copy",
    "family_member_keys": (
        "per-login wrapped family keys; user accounts aren't part of a per-family data backup"
    ),
    "memberships": "login links; user accounts aren't part of a per-family data backup",
    "invitations": "transient tokens tied to user accounts",
    "claim_grants": (
        "Single-use claim authority; never exported or restored. "
        "A fresh independent grant is required after recovery."
    ),
    "email_challenges": (
        "account-level, pre-account state (pending signups / address changes); "
        "never rides a family backup"
    ),
    "audit_logs": "append-only operational log, not user data",
    "export_jobs": "transient async export/import job state + TTL'd artifacts, not user data",
    "family_key_changes": "the state of one background key change; holds no user data",
    "ai_jobs": "transient durable-queue state for background AI work, not user data",
    "notifications": "derived reminder state; regenerated from events",
    "record_chunks": "RAG index; rebuilt by reindex",
    "document_chunks": "RAG index; rebuilt by reindex",
    "measurement_daily_rollups": "derived per-day aggregate cache; rebuilt by backfill_rollups",
    "measurement_rollup_state": "bookkeeping for the derived rollup cache; reset on restore",
    "sharing_policies": "cross-unit sharing config; connections don't survive a restore",
    "document_share_links": "capability tokens; deliberately not restored",
    "profile_share_links": "capability tokens; deliberately not restored",
    "intake_submit_receipts": (
        "Operational capability-submit receipts; links and replay authority never survive "
        "backup/portable restore."
    ),
    "intake_links": "capability tokens; deliberately not restored",
    "break_glass_grants": "tied to user accounts and share links",
    "break_glass_requests": "tied to user accounts and share links",
    "assistant_threads": "author-private conversational cache; deliberately never exported",
    "assistant_messages": "author-private messages follow excluded conversational cache",
    "assistant_thread_subjects": (
        "operational subject evidence follows excluded conversational cache"
    ),
    "assistant_thread_sources": "operational source evidence follows excluded conversational cache",
    "report_templates": "saved report definitions; convenience config, re-creatable",
    "report_schedules": "email cadences referencing templates; minted links excluded too",
    # Device-sealed outward copies (ADR-0061): ciphertext the server can't open, bound to
    # links, runs and grants that are themselves excluded; a restore rebuilds none of them.
    "outward_blobs": "sealed outward copies; follow their excluded links, runs and grants",
    "outward_sources": "Tier-0 manifest of an excluded sealed copy",
    "report_schedule_runs": "a schedule's prepared or sent run; follows its excluded link",
    "emergency_snapshots": "pointer to an excluded sealed emergency copy",
    # Deferred, not entangled: family custom quick-add templates with no FK dependents
    # (the regimen rows carry the name/class/UNII themselves). Tracked as an issue.
    "supplement_catalog_items": "custom quick-add catalog rows; deferred (no dependents)",
    "personal_access_tokens": (
        "developer API credentials; capability tokens, deliberately not restored"
    ),
    # The patient AI-assistant connector: bearer credentials and their
    # bookkeeping.
    "mcp_clients": (
        "AI assistant OAuth client registrations, the issuers of connector credentials; "
        "installation-local, never restored"
    ),
    "mcp_grants": "AI assistant connector credential grants; deliberately not restored",
    "mcp_tokens": (
        "AI assistant connector credentials; capability tokens, deliberately not restored"
    ),
    "inbound_addresses": (
        "personal forwarding addresses and processor consent receipts; operational authority, "
        "deliberately not restored"
    ),
    "inbound_messages": (
        "transient Email-in staging; raw mail is purged on filing or expiry, and filed items "
        "ride the backup as documents, collections and events"
    ),
    "archive_imports": "operational dedup fingerprints of imported archives, not health data",
}
# Tables of the extensions named in DM_EXTENSIONS (app/extensions.py).
BACKUP_EXCLUDED_TABLES.update(extension_backup_excluded(BACKUP_EXCLUDED_TABLES))


def _encode_value(val: Any) -> Any:
    if isinstance(val, bytes):
        return base64.b64encode(val).decode("ascii")
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, enum.Enum):
        return val.value
    if isinstance(val, (datetime.datetime, datetime.date, datetime.time)):
        return val.isoformat()
    return val


def _dump_row(obj: Any, exclude: frozenset[str] = frozenset()) -> dict[str, Any]:
    mapper: Any = sa_inspect(type(obj))
    return {
        c.key: _encode_value(getattr(obj, c.key)) for c in mapper.columns if c.key not in exclude
    }


def _table_select(model: type[Any], family_id: uuid.UUID):  # type: ignore[no-untyped-def]
    """Family-scoped select for a backup table. Workout children have no family_id
    column, so they join through their session."""
    if model is WorkoutExercise:
        return (
            select(WorkoutExercise)
            .join(WorkoutSession, WorkoutExercise.session_id == WorkoutSession.id)
            .where(WorkoutSession.family_id == family_id)
        )
    if model is WorkoutSet:
        return (
            select(WorkoutSet)
            .join(WorkoutExercise, WorkoutSet.exercise_id == WorkoutExercise.id)
            .join(WorkoutSession, WorkoutExercise.session_id == WorkoutSession.id)
            .where(WorkoutSession.family_id == family_id)
        )
    return select(model).where(model.family_id == family_id)


async def _family_and_key(session: AsyncSession, family_id: uuid.UUID) -> tuple[Family, FamilyKey]:
    family = await session.get(Family, family_id, populate_existing=True)
    if family is None:
        raise LookupError(f"family {family_id} not found")
    key = (
        await session.execute(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    from app.security.boundary import CUSTODY_TNO_V3

    if key is None:
        raise ValueError("family has no recovery-wrapped key; cannot build a portable backup")
    if key.custody_mode == CUSTODY_TNO_V3:
        if (
            not key.recovery_wrapped_dek
            or key.recovery_wrapped_dek[0] != 0x04
            or len(key.recovery_wrapped_dek) != 173
        ):
            raise ValueError("family has no recovery-wrapped key; cannot build a portable backup")
    elif not key.recovery_wrapped_dek or not key.recovery_salt:
        raise ValueError("family has no recovery-wrapped key; cannot build a portable backup")
    return family, key


@dataclass
class BackupEmissionPlan:
    manifest: BinaryIO
    documents: BinaryIO
    extents: dict[str, tuple[int, int]]
    counts: dict[str, int]
    manifest_bytes: int
    created_at: str

    def __enter__(self) -> BackupEmissionPlan:
        return self

    def __exit__(self, *args: Any) -> None:
        self.manifest.close()
        self.documents.close()


def _encode_bounded(
    value: Any, output: BinaryIO, budget: DecodeBudget, *, aggregate: DecodeBudget | None = None
) -> None:
    for fragment in json.JSONEncoder(separators=(",", ":"), allow_nan=False).iterencode(value):
        if len(fragment) > budget.max_bytes - budget.used:
            raise BackupValidationError("input_limit_exceeded")
        raw = fragment.encode("utf-8")
        budget.consume(len(raw))
        if aggregate is not None:
            aggregate.consume(len(raw))
        output.write(raw)


async def _blob_chunks(session: AsyncSession, obj: Any, prefix: str = "") -> AsyncIterator[bytes]:
    from app.services.blobstore import BACKEND_DB, blob_store_for

    backend = getattr(obj, f"{prefix}storage_backend") or BACKEND_DB
    reference = getattr(obj, f"{prefix}storage_ref")
    if backend != BACKEND_DB or reference:
        store = blob_store_for(backend)
        async for raw in store.iter_chunks(reference):
            yield raw
        return
    column_name = "content_ciphertext" if not prefix else f"{prefix}ciphertext"
    column = getattr(type(obj), column_name)
    offset = 1
    while True:
        chunk = await session.scalar(
            select(func.substr(column, offset, 65536)).where(type(obj).id == obj.id)
        )
        if not chunk:
            return
        yield chunk
        offset += len(chunk)


async def _no_chunks() -> AsyncIterator[bytes]:
    return
    yield b""  # pragma: no cover - makes this an (empty) async generator


async def _inline_blob(session: AsyncSession, obj: Any, prefix: str, maximum: int) -> bytes:
    budget = DecodeBudget(maximum)
    value = bytearray()
    async for raw in _blob_chunks(session, obj, prefix):
        budget.consume(len(raw))
        value.extend(raw)
    return bytes(value)


async def preflight_backup(
    session: AsyncSession, family_id: uuid.UUID, *, limits: BackupLimits
) -> BackupEmissionPlan:
    """Pin one snapshot and bounded ciphertext spools before emitting a download."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.commit()
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    await grant_session_rls_family(session, family_id)
    family, key = await _family_and_key(session, family_id)
    manifest = tempfile.TemporaryFile()
    documents = tempfile.TemporaryFile()
    budget = DecodeBudget(limits.max_manifest_bytes)
    aggregate = DecodeBudget(limits.max_decoded_bytes)
    extents: dict[str, tuple[int, int]] = {}
    counts = {}
    created = datetime.datetime.now(tz=datetime.UTC).isoformat(timespec="microseconds")
    try:
        from app.security.boundary import CUSTODY_TNO_V3

        if key.custody_mode == CUSTODY_TNO_V3:
            envelope = {
                "format": ARCHIVE_FORMAT_V3,
                "encrypted": True,
                "created_at": created,
                "family": {"id": str(family.id), "name": family.name},
                "key": {
                    "custody_mode": CUSTODY_TNO_V3,
                    "key_epoch": int(key.key_epoch),
                    "pub_vault": _b64(key.pub_vault),
                    "pub_vault_sig": _b64(key.pub_vault_sig),
                    "pub_vault_private": _b64(key.pub_vault_private),
                    "pub_vault_private_sig": _b64(key.pub_vault_private_sig),
                    "recovery_salt": _b64(key.recovery_salt),
                    "recovery_wrapped_dek": _b64(key.recovery_wrapped_dek),
                    "strict_tno": bool(key.strict_tno),
                    "kc_std": _b64(key.kc_std),
                    "kc_priv": _b64(key.kc_priv),
                },
            }
        else:
            envelope = {
                "format": ARCHIVE_FORMAT_V2,
                "encrypted": True,
                "created_at": created,
                "family": {"id": str(family.id), "name": family.name},
                "key": {
                    "recovery_salt": _b64(key.recovery_salt),
                    "recovery_wrapped_dek": _b64(key.recovery_wrapped_dek),
                },
            }

        def write(raw: bytes) -> None:
            budget.consume(len(raw))
            aggregate.consume(len(raw))
            manifest.write(raw)

        _encode_bounded(envelope, manifest, budget, aggregate=aggregate)
        manifest.seek(-1, 1)
        budget.used -= 1
        aggregate.used -= 1
        write(b',"tables":{')
        for index, (model, exclude, undefer_names) in enumerate(BACKUP_TABLES):
            if index:
                write(b",")
            _encode_bounded(model.__tablename__, manifest, budget, aggregate=aggregate)
            write(b":[")
            stmt = (
                _table_select(model, family_id)
                .order_by(model.id)
                .execution_options(populate_existing=True)
            )
            for name in undefer_names:
                stmt = stmt.options(undefer(getattr(model, name)))
            binary_columns = [
                column
                for column in model.__table__.columns
                if isinstance(column.type, LargeBinary)
                and (
                    column.key not in exclude
                    or model is Document
                    and column.key != "content_ciphertext"
                )
            ]
            if binary_columns:
                sizes = (
                    await session.execute(
                        stmt.with_only_columns(
                            *(func.max(func.length(column)) for column in binary_columns),
                            maintain_column_froms=True,
                        ).order_by(None)
                    )
                ).one()
                if any((size or 0) > limits.max_manifest_bytes * 3 // 4 for size in sizes):
                    raise BackupValidationError("input_limit_exceeded")
            rows = await session.stream_scalars(stmt.execution_options(yield_per=1))
            count = 0
            try:
                async for obj in rows:
                    row = _dump_row(obj, exclude)
                    if model is Document:
                        text_ct, llm_ct, metadata_ct = (
                            await session.execute(
                                select(
                                    Document.text_ciphertext,
                                    Document.llm_candidates_ciphertext,
                                    Document.extraction_metadata_ciphertext,
                                ).where(Document.id == obj.id)
                            )
                        ).one()
                        row.update(
                            text_ciphertext=_b64(text_ct),
                            llm_candidates_ciphertext=_b64(llm_ct),
                            extraction_metadata_ciphertext=_b64(metadata_ct),
                        )
                        member_budget = DecodeBudget(limits.max_member_bytes)
                        start = documents.tell()
                        # A metadata-only import has no original: keep its manifest row,
                        # scan state and links, but never read or emit a .bin.
                        chunks = _blob_chunks(session, obj) if obj.file_available else _no_chunks()
                        async for raw in chunks:
                            if len(extents) + 2 > limits.max_members:
                                raise BackupValidationError("input_limit_exceeded")
                            member_budget.consume(len(raw))
                            aggregate.consume(len(raw))
                            documents.write(raw)
                        if member_budget.used:
                            path = f"documents/{obj.id}.bin"
                            extents[path] = start, member_budget.used
                            row["content_path"] = path
                    elif model is FamilyMember and not row.get("photo_ciphertext"):
                        row["photo_ciphertext"] = _b64(
                            await _inline_blob(
                                session, obj, "photo_", limits.max_manifest_bytes * 3 // 4
                            )
                        )
                    elif model is MealPhoto and not row.get("image_ciphertext"):
                        row["image_ciphertext"] = _b64(
                            await _inline_blob(
                                session, obj, "image_", limits.max_manifest_bytes * 3 // 4
                            )
                        )
                    elif model is WorkoutSession and not row.get("route_ciphertext"):
                        row["route_ciphertext"] = _b64(
                            await _inline_blob(
                                session, obj, "route_", limits.max_manifest_bytes * 3 // 4
                            )
                        )
                    if count:
                        write(b",")
                    _encode_bounded(row, manifest, budget, aggregate=aggregate)
                    count += 1
            finally:
                await rows.close()
            write(b"]")
            counts[model.__tablename__] = count
        write(b'},"counts":')
        _encode_bounded(counts, manifest, budget, aggregate=aggregate)
        write(b"}")
        if limits.max_members < 1:
            raise BackupValidationError("input_limit_exceeded")
        manifest.seek(0)
        value = read_bounded_json(
            iter(lambda: manifest.read(65536), b""),
            max_bytes=limits.max_manifest_bytes,
            max_depth=limits.max_json_depth,
        )
        normalize_backup(value, member_names=frozenset(extents))
        manifest.seek(0)
        documents.seek(0)
        return BackupEmissionPlan(manifest, documents, extents, counts, budget.used, created)
    except BaseException:
        manifest.close()
        documents.close()
        raise


async def create_backup_archive(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    build_slot: ZipBuildSlot | None = None,
) -> tuple[IO[bytes], str]:
    """Ciphertext-only, preflighted ZIP; no partial download can escape.

    The build holds one ZIP build slot: the caller's, else one reserved here
    before the preflight. ZIP writes and the self-check decode run on the slot's worker.
    """
    limits = BackupLimits()
    async with build_entrance(session, family_id, build_slot) as slot:
        writer = AsyncZipWriter(
            slot, spool=tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_CAP)
        )
        try:
            return await _emit_backup(session, family_id, principal, limits, slot, writer)
        except BaseException:
            await writer.abort()
            raise


async def _emit_backup(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    limits: BackupLimits,
    slot: ZipBuildSlot,
    writer: AsyncZipWriter,
) -> tuple[IO[bytes], str]:
    with await preflight_backup(session, family_id, limits=limits) as plan:
        manifest = plan.manifest
        manifest_size = await slot.run(lambda: manifest.seek(0, 2))
        try:
            await writer.copy_from("manifest.json", manifest, 0, manifest_size, force_zip64=True)
            for path, (offset, size) in plan.extents.items():
                await writer.copy_from(path, plan.documents, offset, size, force_zip64=True)
        except EOFError:
            raise BackupValidationError() from None
        spool = await writer.finish()

        def self_check() -> None:
            inventory = inventory_zip(spool, limits)
            total = DecodeBudget(limits.max_decoded_bytes)
            for entry in inventory.entries:
                for _ in iter_decoded_member(spool, entry, total):
                    pass
            spool.seek(0)

        # One pure pass over the finished archive, on the ZIP worker, never the loop.
        await slot.run(self_check)
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.backup_create,
            family_id=family_id,
            reason=(
                f"backup v2: {sum(plan.counts.values())} rows across {len(plan.counts)} tables"
            ),
        )
        filename = f"dossiermd-backup-{family_id}-{plan.created_at[:10]}.zip"
    await slot.confirm()
    return spool, filename


def _restored_commitments(
    family_id: uuid.UUID, key_epoch: int, meta: Mapping[str, Any]
) -> tuple[bytes, bytes]:
    """The key commitments a restored ``tno_v3`` family is written with.

    They are computed from the bundle the recovery phrase opened, which this restore installed.
    A backup that carries commitments must match it: one whose commitments name other keys than
    its recovery phrase opens is refused, since the first unlock would then be refused too.
    """
    from app.security.grant_context import resolve_vault_bundle_for_family
    from app.security.key_commitment import (
        commit_private,
        commit_standard,
        commitment_matches,
    )

    bundle = resolve_vault_bundle_for_family(family_id)
    try:
        if bundle.key_epoch != key_epoch or bundle.dk_private is None:
            raise BackupValidationError()
        kc_std = commit_standard(bundle.dk_standard, family_id, key_epoch)
        kc_priv = commit_private(bundle.dk_private, family_id, key_epoch)
    finally:
        bundle.zeroize()
    for stored, computed in ((meta.get("kc_std"), kc_std), (meta.get("kc_priv"), kc_priv)):
        if stored is not None and not commitment_matches(cast(bytes, stored), computed):
            raise BackupValidationError()
    return kc_std, kc_priv


async def apply_validated_backup(
    session: AsyncSession,
    backup: ValidatedBackup,
    blobs: Mapping[str, BinaryIO],
    recovery: recovery.PreparedRecoveryUnwrap | None,
    principal: Principal,
) -> uuid.UUID:
    """Apply one admitted graph atomically; the caller owns the root transaction."""
    if set(blobs) != set(backup.document_paths.values()):
        raise BackupValidationError()
    if backup.tno_key_metadata is None and (
        recovery is None
        or recovery.family_id != backup.family_id
        or recovery.salt != backup.recovery_salt
        or recovery.wrapped != backup.recovery_wrapped_dek
        or recovery._closed
    ):
        raise BackupValidationError()
    from app.services.erasure.restore import mark_restore_pending, require_recovery_lease

    # Both formats land here: refuse a caller without this task's exclusive recovery
    # scope before any lock or write.
    await require_recovery_lease(session)
    family_id = backup.family_id
    # Outside the savepoint: even an embedding caller catching a restore failure
    # retains exclusion until its root transaction ends.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await grant_session_rls_family(session, family_id)
    with session.no_autoflush:
        await assert_not_erased(session, family_id)
        if await session.scalar(select(Family.id).where(Family.id == family_id)) is not None:
            raise BackupValidationError("restore_unavailable")
        if (
            await session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == family_id))
            is not None
        ):
            raise BackupValidationError("restore_unavailable")
        for table in backup.tables:
            row_ids = [row["id"] for row in table.rows]
            for offset in range(0, len(row_ids), 500):
                if (
                    await session.scalar(
                        select(table.model.id)
                        .where(table.model.id.in_(row_ids[offset : offset + 500]))
                        .limit(1)
                    )
                    is not None
                ):
                    raise BackupValidationError("restore_unavailable")
    # begin_nested flushes unrelated pending caller work before its savepoint;
    # a failed restore never rolls that work back or commits it.
    async with session.begin_nested():
        # The restored family gets the installation's TRUSTED default limits (a
        # backup carries none, and none are ever read from it); its restored people and
        # stored bytes are admitted against them before the restore can commit.
        from app.config import get_settings

        settings = get_settings()
        session.add(
            Family(
                id=family_id,
                name=backup.family_name,
                member_seats=settings.default_member_seats,
                user_seats=settings.default_user_seats,
                storage_quota_bytes=(
                    settings.default_storage_mb * 1024 * 1024
                    if settings.default_storage_mb is not None
                    else None
                ),
            )
        )
        await session.flush()
        from app.services.quota import QuotaBaseline, admit_import_growth

        restored_quota = QuotaBaseline(family_id, members_used=0, storage_used=0)
        # The fence commits WITH the restored rows: no restored byte is visible without
        # an incomplete generation keeping ordinary serving closed until replay verifies.
        await mark_restore_pending(session, family_id=family_id)
        if backup.tno_key_metadata is not None:
            from app.security.boundary import (
                CURRENT_KEY_VERSION,
                CUSTODY_TNO_V3,
                compute_pub_vault_mac,
            )
            from app.security.envelope import SLOT_PRIVATE, SLOT_STANDARD

            meta = backup.tno_key_metadata
            key_epoch = int(meta["key_epoch"])
            pv = cast(bytes | None, meta["pub_vault"])
            pv_sig_raw = cast(bytes | None, meta["pub_vault_sig"])
            pvp = cast(bytes | None, meta["pub_vault_private"])
            pvp_sig_raw = cast(bytes | None, meta["pub_vault_private_sig"])
            new_pv_sig = None
            if pv is not None:
                owner_sig = (
                    pv_sig_raw[:64] if pv_sig_raw and len(pv_sig_raw) >= 64 else b"\x00" * 64
                )
                new_pv_sig = owner_sig + await compute_pub_vault_mac(
                    family_id, key_epoch=key_epoch, slot=SLOT_STANDARD, pub_vault=pv
                )
            new_pvp_sig = None
            if pvp is not None:
                owner_psig = (
                    pvp_sig_raw[:64] if pvp_sig_raw and len(pvp_sig_raw) >= 64 else b"\x00" * 64
                )
                new_pvp_sig = owner_psig + await compute_pub_vault_mac(
                    family_id, key_epoch=key_epoch, slot=SLOT_PRIVATE, pub_vault=pvp
                )
            kc_std, kc_priv = _restored_commitments(family_id, key_epoch, meta)
            session.add(
                FamilyKey(
                    family_id=family_id,
                    wrapped_dek=b"",
                    key_version=CURRENT_KEY_VERSION,
                    custody_mode=CUSTODY_TNO_V3,
                    key_epoch=key_epoch,
                    pub_vault=pv,
                    pub_vault_sig=new_pv_sig,
                    pub_vault_private=pvp,
                    pub_vault_private_sig=new_pvp_sig,
                    recovery_salt=backup.recovery_salt or None,
                    recovery_wrapped_dek=backup.recovery_wrapped_dek or None,
                    strict_tno=bool(meta["strict_tno"]),
                    kc_std=kc_std,
                    kc_priv=kc_priv,
                )
            )
        else:
            await rewrap_from_recovery(
                session,
                family_id,
                "",
                wrapped_recovery_dek=backup.recovery_wrapped_dek,
                recovery_salt=backup.recovery_salt,
                prepared=recovery,
            )
        await session.flush()  # The reconstructed key must exist before the boundary.
        # ONE transaction-local cipher for the whole apply — the disconnected
        # connectors, measurement validation, catalog and private-reminder repairs all reuse
        # it, so a restore makes one remote unwrap whatever its row count (5,401 connectors
        # used to cost 5,401 unwraps, beyond one family's 600-a-minute KMS budget).
        async with open_family_cipher(
            session, family_id, principal, reason="restore backup"
        ) as restore_cipher:
            delayed = []
            table_order = {
                table.model.__tablename__: index for index, table in enumerate(backup.tables)
            }
            total = 0
            for table in backup.tables:
                model = table.model
                policy = RESTORE_POLICIES[model.__tablename__]
                for row in table.rows:
                    data = dict(row)
                    # Keep already inserted parents (links require exactly one target
                    # even during insertion). Only forward/self edges need delaying.
                    for field in policy.foreign_keys.keys() & policy.nullable_fields:
                        value = data.get(field)
                        target_table = policy.foreign_keys[field].split(".")[0]
                        if (
                            value is not None
                            and table_order.get(target_table, -1)
                            >= table_order[model.__tablename__]
                        ):
                            delayed.append((model, data["id"], field, value))
                            data[field] = None
                    if model is Document:
                        path = backup.document_paths.get(data["id"])
                        data["content_ciphertext"] = (
                            blobs[path].read() if path else data.get("content_ciphertext", b"")
                        )
                    if model in (Measurement, MeasurementChunk):
                        from app.services.measurement_units import measurement_original_unit

                        data["original_unit"] = measurement_original_unit(
                            data["metric_type"], data.get("unit"), data.get("original_unit")
                        )
                    obj = model(**data)
                    if model is Integration:
                        obj.credentials_ciphertext = restore_cipher.encrypt_str(
                            "{}", context=obj.aad_context("credentials_ciphertext")
                        )
                    session.add(obj)
                    total += 1
                    # Documents are flushed/released individually; no whole-corpus ORM
                    # accumulation, and no root commit between admitted members.
                    if model is Document or total % 500 == 0:
                        await session.flush()
                    if model is Document:
                        session.expunge(obj)
                await session.flush()
            for model, row_id, field, value in delayed:
                await session.execute(
                    model.__table__.update().where(model.id == row_id).values({field: value})
                )
            if backup.tno_key_metadata is not None:
                from app.security.boundary import _preload_vault_batches
                from app.security.grant_context import resolve_vault_bundle_for_family

                v3_bundle = resolve_vault_bundle_for_family(family_id)
                try:
                    await _preload_vault_batches(
                        session,
                        family_id,
                        restore_cipher,
                        priv_vault_seed=v3_bundle.priv_vault_seed,
                        priv_vault_private_seed=v3_bundle.priv_vault_private_seed,
                    )
                finally:
                    v3_bundle.zeroize()
            from app.services.measurement import write_measurement_value

            for model in (Measurement, MeasurementChunk):
                stmt = select(model).where(model.family_id == family_id)
                if model is MeasurementChunk:
                    stmt = stmt.options(undefer(MeasurementChunk.payload_ciphertext))
                for target in await session.scalars(stmt):
                    write_measurement_value(restore_cipher, target, mode="restore")

            from app.services.condition_catalog_repair import (
                mark_catalog_repair_pending,
                normalise_restored_catalog_batch,
            )

            catalog_after = None
            catalog_changed = 0
            while True:
                catalog_after, changed = await normalise_restored_catalog_batch(
                    session, family_id, principal, after=catalog_after, cipher=restore_cipher
                )
                catalog_changed += changed
                if catalog_after is None:
                    break
            await mark_catalog_repair_pending(session, family_id)
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.backup_restore,
                family_id=family_id,
                details=AuditDetails(count=catalog_changed),
            )
            await mark_rollups_stale(session, family_id)
            from app.services.supplement import repair_private_reminder_title_batch

            after = None
            while True:
                _, after = await repair_private_reminder_title_batch(
                    session, family_id, principal, after=after, cipher=restore_cipher
                )
                if after is None:
                    break
            await session.flush()
            # Identity-preserving disaster recovery is not new-person creation: seats and
            # storage only, never a login's daily allowance. A refusal raises out of this
            # savepoint, so nothing of the restore is left behind.
            await admit_import_growth(session, restored_quota, actor_user_id=None, relocation=True)
    return family_id


def _unwrap_v3_recovery_sync(
    family_id: uuid.UUID,
    recovery_code: str,
    recovery_salt: bytes,
    wrapped: bytes,
    meta: Mapping[str, Any],
) -> Any:
    import hmac

    from cryptography.exceptions import InvalidTag

    from app.security.opaque import (
        RECOVERY_WRAP_V4_LEN,
        RECOVERY_WRAP_V4_VERSION,
        unwrap_recovery_v4,
    )
    from app.security.vault_grant import VaultKeyBundle
    from app.security.xwing import xwing_keygen_derand

    if (
        not wrapped
        or wrapped[0] != RECOVERY_WRAP_V4_VERSION
        or len(wrapped) != RECOVERY_WRAP_V4_LEN
    ):
        raise BackupValidationError()

    raw_bundle = unwrap_recovery_v4(family_id, recovery_code, wrapped)

    dk_std = raw_bundle[0:32]
    pv_seed = raw_bundle[32:64]
    dk_priv = raw_bundle[64:96]
    pvp_seed = raw_bundle[96:128]
    expected_pv = cast(bytes | None, meta.get("pub_vault"))
    expected_pvp = cast(bytes | None, meta.get("pub_vault_private"))
    if expected_pv is not None:
        kp = xwing_keygen_derand(pv_seed)
        try:
            if not hmac.compare_digest(kp.public_key, expected_pv):
                raise InvalidTag()
        finally:
            kp.zeroize()
    if expected_pvp is not None:
        pkp = xwing_keygen_derand(pvp_seed)
        try:
            if not hmac.compare_digest(pkp.public_key, expected_pvp):
                raise InvalidTag()
        finally:
            pkp.zeroize()
    return VaultKeyBundle(
        family_id=family_id,
        key_epoch=int(meta["key_epoch"]),
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
        priv_vault_seed=bytearray(pv_seed),
        priv_vault_private_seed=bytearray(pvp_seed),
    )


async def _restore_validated(
    session: AsyncSession,
    backup: ValidatedBackup,
    blobs: Mapping[str, BinaryIO],
    recovery_code: str,
    principal: Principal,
) -> uuid.UUID:
    require_recovery_preparation_phase(session)
    from app.services.erasure.restore import require_recovery_lease

    await require_recovery_lease(session)
    # Erasure is checked before KDF and again under the family lock. This read
    # introduces no write transaction and preserves the existing mirror safeguard.
    await assert_not_erased(session, backup.family_id)
    if backup.tno_key_metadata is not None:
        import asyncio

        from app.security.grant_context import with_vault_bundle

        bundle = await asyncio.to_thread(
            _unwrap_v3_recovery_sync,
            backup.family_id,
            recovery_code,
            backup.recovery_salt,
            backup.recovery_wrapped_dek,
            backup.tno_key_metadata,
        )
        try:
            with with_vault_bundle(bundle):
                return await apply_validated_backup(session, backup, blobs, None, principal)
        finally:
            bundle.zeroize()
    with await recovery.prepare_recovery_unwrap(
        backup.family_id,
        recovery_code,
        backup.recovery_salt,
        backup.recovery_wrapped_dek,
        family_engine=recovery_preparation_engine(session),
    ) as prepared:
        return await apply_validated_backup(session, backup, blobs, prepared, principal)


async def restore_backup_zip(
    session: AsyncSession,
    zf: zipfile.ZipFile,
    recovery_code: str,
    principal: Principal,
) -> uuid.UUID:
    """Compatibility wrapper: inventory the original handle, never ZipFile.read."""
    if zf.fp is None:
        raise BackupValidationError()
    return await restore_backup_archive(session, zf.fp, recovery_code, principal)


async def restore_backup_archive(
    session: AsyncSession,
    src: bytes | IO[bytes],
    recovery_code: str,
    principal: Principal,
) -> uuid.UUID:
    """Isolated bounded admission of either legacy JSON or ZIP, then atomic apply."""
    from app.backup.runner import prepare_backup_restore

    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    async with await prepare_backup_restore(cast(BinaryIO, src)) as prepared:
        return await _restore_validated(
            session, prepared.backup, prepared.blobs, recovery_code, principal
        )


# ---------------------------------------------------------------------------
# v1 (legacy): single-JSON container. Kept for restoring old backups (and as the
# in-memory dict API some tests exercise); new backups are v2 zips.
# ---------------------------------------------------------------------------


async def create_backup(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> dict[str, Any]:
    """Bounded v1 compatibility helper over the same coherent emission snapshot."""
    limits = BackupLimits()
    with await preflight_backup(session, family_id, limits=limits) as plan:
        value = read_bounded_json(
            iter(lambda: plan.manifest.read(65536), b""),
            max_bytes=limits.max_manifest_bytes,
            max_depth=64,
        )
        tables = value.pop("tables")
        value.pop("counts")
        is_v3 = value.get("format") == ARCHIVE_FORMAT_V3
        if not is_v3:
            value["format"] = ARCHIVE_FORMAT
        value.update(
            members=tables["family_members"],
            records=tables["medical_records"],
            documents=tables["documents"],
            record_document_links=[
                row for row in tables["record_document_links"] if row.get("document_id") is not None
            ],
        )
        for row in value["documents"]:
            for field in (
                "text_ciphertext",
                "llm_candidates_ciphertext",
                "extraction_metadata_ciphertext",
            ):
                row.pop(field, None)
            row["collection_id"] = None
            path = row.pop("content_path", None)
            if path:
                offset, size = plan.extents[path]
                if size > limits.max_legacy_bytes * 3 // 4:
                    raise BackupValidationError("input_limit_exceeded")
                plan.documents.seek(offset)
                row["content_ciphertext"] = _b64(plan.documents.read(size))
            else:
                row["content_ciphertext"] = ""
        # Preserve the historical helper's v1 projection, including link IDs
        # generated on import (only v2 emitted the link's primary key).
        member_fields = {"id", "display_name", "relationship_label"}
        doc_fields = {
            "id",
            "member_id",
            "filename",
            "display_name",
            "content_type",
            "size_bytes",
            "document_type",
            "document_date",
            "content_ciphertext",
            "exclude_from_processing",
            "parse_status",
            "content_version",
            # Without these a metadata-only row restored as a readable-looking
            # not_scanned file. Older v1 payloads lack them (true / not_scanned on restore).
            "file_available",
            "scan_status",
            # Review state; older v1 payloads lack it (open review, no extraction count).
            "extracted_count",
            "extraction_reviewed_at",
            "extraction_review_method",
        }
        if is_v3:
            member_fields = member_fields | {"display_name_ciphertext"}
            doc_fields = doc_fields | {"filename_ciphertext", "wrapped_file_dek"}
        projections = {
            "members": member_fields,
            "records": {
                "id",
                "member_id",
                "record_type",
                "occurred_on",
                # Older v1 files lack these; restore follows the actual day.
                "date_precision",
                "occurred_year",
                "occurred_on_approximate",
                "ended_on",
                "details_ciphertext",
                "title_ciphertext",
                "body_ciphertext",
                "code_system",
                "concept_ciphertext",
                "exclude_from_processing",
                "content_version",
            },
            "documents": doc_fields,
            "record_document_links": {"record_id", "document_id"},
        }
        for name, fields in projections.items():
            value[name] = [
                {field: item for field, item in row.items() if field in fields}
                for row in value[name]
            ]
        with tempfile.TemporaryFile() as encoded:
            _encode_bounded(value, encoded, DecodeBudget(limits.max_legacy_bytes))
        normalize_backup(value, member_names=frozenset())
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.backup_create,
        family_id=family_id,
        reason="legacy backup",
    )
    return value


async def restore_backup(
    session: AsyncSession,
    archive: dict[str, Any],
    recovery_code: str,
    principal: Principal,
) -> uuid.UUID:
    """Restore legacy JSON through the same validation and mutation core as v2."""
    from app.backup.inventory import check_json_shape

    limits = BackupLimits()
    check_json_shape(archive, limits)
    budget = DecodeBudget(limits.max_legacy_bytes)
    with tempfile.TemporaryFile() as source:
        try:
            for fragment in json.JSONEncoder(allow_nan=False).iterencode(archive):
                if len(fragment) > limits.max_legacy_bytes:
                    raise BackupValidationError("input_limit_exceeded")
                raw = fragment.encode("utf-8")
                budget.consume(len(raw))
                source.write(raw)
        except BackupValidationError:
            raise
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise BackupValidationError() from None
        source.seek(0)
        return await restore_backup_archive(session, source, recovery_code, principal)
