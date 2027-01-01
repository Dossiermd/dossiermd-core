"""Portable, browsable, re-importable data archive (GDPR + longevity).

This is the artifact that lets a family's data **outlive the system**. Unlike the
encrypted backup (ciphertext bound to this version's crypto scheme), a portable
archive is *decrypted and self-describing*, so it is:

* **Browsable forever** — ``index.html`` plus the offline viewer app in ``viewer/``
  (its bundle and this archive's data, no server and no network) renders people,
  records, measurements, and links to the raw files. Open it by double-clicking, on
  any machine, in ten years. Delete ``viewer/`` and nothing is lost: ``data/`` is the
  canonical copy and the archive still re-imports.
* **Portable for GDPR** — the data this requester may read in open formats: structured
  JSON (one file per resource) + the *raw ingested files* in their original
  format + profile photos + a FHIR bundle for clinical interop.
* **Re-importable** — :func:`import_portable_archive` reconstructs everything into
  a unit, re-encrypting under that unit's key. Because it carries plaintext, it
  survives crypto-scheme and schema changes between versions (the manifest names
  the schema version; the importer tolerates unknown extras).

Producing an archive goes through the audited crypto boundary (it includes
Tier-2 — this is the user taking their own data, not an agent reading it).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import io
import json
import math
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from typing import IO, TYPE_CHECKING, Annotated, Any, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.audit.log import record_audit
from app.db import side_session
from app.export import fhir
from app.export.dicom_preview import (
    MAX_SOURCE_BYTES,
    PREVIEW_BATCH_BYTES,
    PREVIEW_BATCH_SLICES,
    rasterize_dicom_batch_sandboxed,
)
from app.export.importer import member_life_dates, member_sleep_target
from app.export.measurement_policy import measurement_policy_snapshots
from app.export.staged_readings import ImportedReadings, StagedReadings
from app.export.viewer import (
    BOOT_PROTOCOL,
    ViewerAssets,
    iter_viewer_payload,
    load_viewer_assets,
    render_index_html,
)
from app.extensions import extension_archive_excluded
from app.models.annotation import MeasurementAnnotation
from app.models.assessment import Assessment
from app.models.audit import ActorType, AuditAction
from app.models.care_provider import CareProvider, CareProviderRecordLink
from app.models.checkin import DailyCheckin
from app.models.cycle import CycleLog
from app.models.cycle_preference import CyclePreference
from app.models.document import (
    Document,
    DocumentCollection,
    DocumentType,
    ParseStatus,
    RecordDocumentLink,
    ScanStatus,
)
from app.models.dose import DoseLog
from app.models.episode import Episode
from app.models.exercise import (
    WorkoutExercise,
    WorkoutGoal,
    WorkoutPlan,
    WorkoutRoutine,
    WorkoutSession,
    WorkoutSet,
)
from app.models.family import BiologicalSex, Family, FamilyMember
from app.models.genetics import GeneticVariant
from app.models.hub import Hub
from app.models.immunization import Immunization
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.intake import IntakeSubmission
from app.models.journal import JournalEntry
from app.models.lab import LabPanel, LabResult, ResultFlag
from app.models.lifestyle import SOCIAL_HISTORY_FIELDS, SocialHistory, WeightGoal
from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.models.metric_range import MetricRange
from app.models.newborn import NewbornLog
from app.models.nutrition import (
    NUTRIENTS,
    FoodEntry,
    FoodEntrySource,
    Meal,
    MealPhoto,
    MealPreset,
    NutritionGoal,
)
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.models.record import MedicalRecord
from app.models.relationship import MemberRelationship, RelationType
from app.models.schedule import CalendarEvent, EventStatus, EventType, RecurrenceUnit
from app.models.sleep import SleepEntry
from app.models.stand_test import StandTest
from app.models.supplement import (
    Supplement,
    SupplementIntake,
    SupplementSpan,
    SupplementStockEvent,
)
from app.models.treatment import TreatmentCycle
from app.schemas import CareProviderRole, DoseSchedule, SupplyIn
from app.schemas.hubs import HubPayload
from app.security.boundary import (
    family_cipher_scope,
    fold_pending_batches_for_read,
    open_family_cipher,
)
from app.security.envelope import (
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
)
from app.security.grant_context import (
    is_grant_header_request,
    vault_private_key_required_exception,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rls import grant_session_rls_family
from app.security.tno_metadata import hydrate_member_names_with_cipher
from app.services.archive_import import ArchiveTooLarge, InvalidPeriodArchive, UnsupportedArchive
from app.services.assessment import resolve_stored, stored_questionnaire_key
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.blob_mutation import stage_blobs
from app.services.blobstore import BACKEND_DB, get_blob_store, new_ref
from app.services.care_team import provider_payload, provider_record_ids, provider_roles
from app.services.cost_admission import thread_work_to_completion
from app.services.dose_schedule import (
    ReminderEventSpec,
    archived_schedule,
    derived_frequency,
    effective_schedule,
    reminder_event_specs,
)
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.file_safety import SIGNATURE_BYTES, classify_stored_file, metadata_content_type
from app.services.hubs.archive import HUB_DATA_KEY, build_hub_data, hub_archive_row, remap_tiles
from app.services.hubs.display import principal_display_prefs
from app.services.hubs.store import encrypt_payload as encrypt_hub_payload
from app.services.hubs.zones import principal_zone
from app.services.image_sanitize import sanitize_image_sandboxed_async
from app.services.immunization import PAYLOAD_FIELDS as IMMUNIZATION_FIELDS
from app.services.immunization import decrypt_immunization
from app.services.insurance import CLAIM_TIER1, EXPENSE_TIER1, POLICY_TIER1
from app.services.intake import decrypt_answers, live_intake_members
from app.services.journal import decrypt_journal, readable_journal_member_ids
from app.services.lab import (
    ResultInput,
    _result_data,
    decrypt_panel,
    decrypt_result,
    resolve_flag,
)
from app.services.malware import MalwareFound, MalwareScanner, get_scanner
from app.services.measurement import (
    ChunkReading,
    MeasurementValue,
    _dedup_key,
    decrypt_measurement,
    explode_chunk,
    listed_once,
    mark_rollups_stale,
    stored_custom_name,
    stored_spelling,
    writer_key,
)
from app.services.measurement_units import (
    MEASUREMENT_REGISTRY_VERSION,
    measurement_registry_descriptor,
)
from app.services.nutrient_interpretation import NUTRIENT_UPPER_LIMITS, UPPER_LIMIT_VERSION
from app.services.nutrition import decrypt_food
from app.services.output_encoding import ZipNames
from app.services.pregnancy import LOG_PAYLOAD_FIELDS as PREGNANCY_LOG_FIELDS
from app.services.pregnancy import decrypt_log
from app.services.questionnaire_catalog import SEVERITY_RANK
from app.services.record_onset import onset_fields
from app.services.scan_gate import is_servable
from app.services.scan_state import initial_scan_status
from app.services.sleep import INTERNAL_PAYLOAD_FIELDS as SLEEP_INTERNAL_FIELDS
from app.services.sleep import PAYLOAD_FIELDS as SLEEP_FIELDS
from app.services.sleep import create_sleep_entry, decrypt_sleep, sleep_payload_for_read
from app.services.supplement import (
    CurrentPeriodConflict,
    _current_span,
    _is_clock_time,
    _reminder_start,
    _with_reminder_zone,
    decrypt_payload,
    normalize_regimen_name,
    set_reminders,
    supply_snapshot,
)
from app.services.supply import (
    DEFAULT_UNIT,
    SUPPLY_UNITS,
    _database_now,
    _read_entry,
    _utc,
    _write_event,
    unit_now,
)
from app.services.tree import edges_that_fit
from app.services.unreadable_day import unreadable_reason
from app.services.zip_build import AsyncZipWriter, ZipBuildSlot, build_entrance

if TYPE_CHECKING:
    from app.tasks import TaskDispatcher

ARCHIVE_FORMAT = "dossiermd.archive.v2"
# The one schema an import accepts.
SCHEMA_VERSION = 6
_EVENT_SOURCE_PRIVACY_VERSION = 1


# In-RAM cap before the spooled archive zip spills to disk.
_SPOOL_MEMORY_CAP = 16 << 20
# Flush imported rows in batches instead of per-row (ids are pre-assigned).
_IMPORT_FLUSH_EVERY = 500
# The decompressed-total cap is this multiple of max_archive_mb (which caps any single
# member); v3 archives carry the structured data twice — data/*.json + the viewer's data
# shards — plus previews, and the import streams to disk, so the total stays disk-bound.
ARCHIVE_TOTAL_CAP_MULTIPLIER = 12
#: Entries an archive may list. Far above a real export (data, viewer assets and one entry
#: per file), and bounding the central directory a crafted archive can make us walk.
ARCHIVE_MAX_MEMBERS = 100_000
#: The archive folders an import stores files from; anything else in an archive is ignored.
IMPORTED_FILE_PREFIXES = ("documents/", "photos/", "meal-photos/")

# A portable archive is a hand-editable FILE. Connector totals restored from it must be
# plausible for one session, or they are recomputed from the route / cleared.
_MAX_IMPORTED_DISTANCE_M = 1_000_000.0  # 1,000 km
_MAX_IMPORTED_ELEVATION_GAIN_M = 20_000.0  # 20 km


def _bounded(value: object, cap: float | None) -> float | None:
    if cap is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) and 0 <= value <= cap else None
    except (OverflowError, ValueError, TypeError):
        return None


def _plausible_vendor_totals(w: dict[str, Any]) -> dict[str, Any]:
    span: float | None = None
    try:
        if w.get("started_at") and w.get("ended_at"):
            span = (
                datetime.datetime.fromisoformat(w["ended_at"])
                - datetime.datetime.fromisoformat(w["started_at"])
            ).total_seconds()
    except (OverflowError, ValueError, TypeError):
        span = None
    moving = _bounded(w.get("moving_seconds"), span if span and span > 0 else None)
    return {
        "total_distance_m": _bounded(w.get("total_distance_m"), _MAX_IMPORTED_DISTANCE_M),
        "elevation_gain_m": _bounded(w.get("elevation_gain_m"), _MAX_IMPORTED_ELEVATION_GAIN_M),
        # Moving time can never exceed the session's own elapsed span.
        "moving_seconds": int(moving) if moving is not None else None,
    }


_MAX_INT32 = 2_147_483_647
# The workout values stored in the encrypted payload. Wider than what a person may type
# (WorkoutSessionCreate), because a connector's multi-day duration has no such limit, and an
# archive the server wrote must import whole.
_WORKOUT_TEXT_KEYS = ("title", "notes", "class_name", "studio", "instructor")
_MAX_WORKOUT_TEXT = 2000
_WORKOUT_NUMBER_BOUNDS = {"duration_min": (0, _MAX_INT32), "calories": (0, 100_000)}
_WORKOUT_INTEGER_BOUNDS = {
    "elapsed_seconds": (0, _MAX_INT32),
    "avg_hr": (0, 1000),
    "max_hr": (0, 1000),
    "tz_offset_min": (-1080, 1080),
}


def _is_utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _workout_payload(w: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """An archived workout's payload values, and how many were left out as unusable: a wrong
    type or an impossible number would make every later read of the workout fail."""

    def usable(key: str, value: Any) -> bool:
        if key in _WORKOUT_TEXT_KEYS:
            return isinstance(value, str) and len(value) <= _MAX_WORKOUT_TEXT and _is_utf8(value)
        whole = key in _WORKOUT_INTEGER_BOUNDS
        low, high = (_WORKOUT_INTEGER_BOUNDS if whole else _WORKOUT_NUMBER_BOUNDS)[key]
        # A comparison with NaN is false, so a non-finite number never passes.
        return type(value) in ((int,) if whole else (int, float)) and low <= value <= high

    given = {
        k: w[k]
        for k in (*_WORKOUT_TEXT_KEYS, *_WORKOUT_NUMBER_BOUNDS, *_WORKOUT_INTEGER_BOUNDS)
        if w.get(k) is not None
    }
    kept = {k: v for k, v in given.items() if usable(k, v)}
    return kept, len(given) - len(kept)


def _slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", (text or "").strip()).strip("-")
    return s[:60] or fallback


async def _emit_previews(
    z: AsyncZipWriter,
    batch: list[tuple[uuid.UUID, bytes]],
    previews: dict[str, Any],
    *,
    family_id: uuid.UUID,
) -> None:
    """Render one batch of buffered DICOM slices and write the PNGs into ``z``.

    Empties ``batch`` (it is the export's only decrypted-file buffer) and records every
    slice in ``previews`` — with a path when it rendered, with the reason when it didn't.
    The rasteriser never raises, so one unreadable slice can't fail an archive build. Runs
    through the restricted runner with immediate admission.
    """
    if not batch:
        return
    rendered = await rasterize_dicom_batch_sandboxed(
        [payload for _, payload in batch], family_id=family_id
    )
    for (doc_id, _), result in zip(batch, rendered, strict=True):
        if result.png is None:
            previews[str(doc_id)] = {"skipped": result.skipped or "preview rendering failed"}
            continue
        path = await z.write_path(f"viewer/previews/{doc_id}.png", result.png)
        previews[str(doc_id)] = {"path": path, "w": result.width, "h": result.height}
    batch.clear()


class _PreparedArchiveFiles:
    """Plain bytes copied during the short read phase; compression/rendering follows commit.

    Staged paths go through the archive's own name rules now, so a refused or repeated path
    fails before its reference enters the archive data (a dict key would silently replace
    the earlier file); ``emit`` checks every path again against the real archive.
    """

    def __init__(self) -> None:
        self.spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_CAP)
        self.readings = StagedReadings()
        self.files: dict[str, tuple[int, int]] = {}
        self.preview_jobs: list[tuple[uuid.UUID, str]] = []
        self._names = ZipNames()

    def write_path(self, name: str, data: bytes | str) -> str:
        self._names.check_path(name)
        encoded = data.encode() if isinstance(data, str) else data
        self.spool.seek(0, 2)
        offset = self.spool.tell()
        self.spool.write(encoded)
        self.files[name] = (offset, len(encoded))
        self._names.add(name)
        return name

    def namelist(self) -> list[str]:
        return list(self.files)

    async def emit(
        self, archive: AsyncZipWriter, previews: dict[str, Any], *, family_id: uuid.UUID
    ) -> None:
        # Every staged read and ZIP write is a bounded submission on the build's ZIP worker.
        for name, (offset, size) in self.files.items():
            await archive.copy_from(name, self.spool, offset, size)
        batch: list[tuple[uuid.UUID, bytes]] = []
        batch_bytes = 0
        for document_id, name in self.preview_jobs:
            offset, size = self.files[name]
            if size > MAX_SOURCE_BYTES:
                previews[str(document_id)] = {"skipped": "file larger than 25 MB"}
                continue
            if batch and (
                len(batch) >= PREVIEW_BATCH_SLICES or batch_bytes + size > PREVIEW_BATCH_BYTES
            ):
                await _emit_previews(archive, batch, previews, family_id=family_id)
                batch_bytes = 0
            batch.append((document_id, await archive.read_range(self.spool, offset, size)))
            batch_bytes += size
        await _emit_previews(archive, batch, previews, family_id=family_id)

    def close(self) -> None:
        self.spool.close()
        self.readings.close()


_StagedReading = tuple[dict[str, Any], tuple[Any, ...], tuple[Any, ...]]


def _reading_row(
    m: Measurement | ChunkReading, value: MeasurementValue, custom_metric: str | None
) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "member_id": str(m.member_id),
        "metric_type": m.metric_type.value,
        "custom_metric": custom_metric,
        "unit": m.unit,
        "original_unit": m.original_unit,
        "measured_at": m.measured_at.isoformat(),
        "source": m.source.value,
        "source_app": m.source_app,
        "total_day": None,
        "document_id": None,
        "value": value.value,
        "value2": value.value2,
        "notes": value.notes,
        "canonical_value": value.canonical_value,
        "canonical_value2": value.canonical_value2,
        "canonical_unit": value.canonical_unit,
        "canonical_status": value.canonical_status,
        "canonical_version": value.canonical_version,
    }


async def _stage_readings(
    session: AsyncSession,
    cipher: FamilyCipher,
    readings: StagedReadings,
    row_stmt: Select[Any],
    chunk_stmt: Select[Any],
    exported_documents: set[str],
) -> None:
    """Decrypt every reading into ``readings``, a batch at a time.

    Packed device history (chunks) becomes plain readings, so the archive format stays
    human-readable and version-tolerant; import recreates ordinary rows and the compactor
    packs them again."""

    def same_as(m: Measurement | ChunkReading, custom_metric: str | None) -> tuple[Any, ...]:
        return _dedup_key(
            m.member_id,
            m.metric_type,
            custom_metric,
            m.unit,
            m.source,
            m.source_id,
            m.source_app,
            m.measured_at,
        )

    def from_rows(rows: Sequence[Measurement]) -> Iterator[_StagedReading]:
        for m in rows:
            # Its own column still holds the stored name; decrypting replaces it.
            copy_of = writer_key(m, m.custom_metric) if m.copied else ()
            value = decrypt_measurement(cipher, m)
            name = stored_custom_name(m) or None
            row = _reading_row(m, value, name) | {
                "total_day": m.total_day.isoformat() if m.total_day else None,
                "document_id": str(m.document_id)
                if str(m.document_id) in exported_documents
                else None,
            }
            yield row, copy_of, () if m.copied else same_as(m, name)

    def from_chunks(chunks: Sequence[MeasurementChunk]) -> Iterator[_StagedReading]:
        for chunk in chunks:
            for m, value in explode_chunk(cipher, chunk):
                yield (
                    _reading_row(m, value, m.custom_metric),
                    writer_key(m, chunk.custom_metric),
                    same_as(m, m.custom_metric),
                )

    for stmt, batch, decrypted, packed in (
        (row_stmt, 5000, from_rows, False),
        (chunk_stmt, 100, from_chunks, True),
    ):
        found = await session.stream_scalars(stmt.execution_options(yield_per=batch))
        async for part in found.partitions():
            await thread_work_to_completion(
                partial(readings.add, decrypted(part), packed=packed)  # type: ignore[operator]
            )
            for loaded in part:
                session.expunge(loaded)
    await thread_work_to_completion(readings.finish)


class UnreadableDayError(Exception):
    """A journal or cycle day doesn't open, and this archive moves the person: it can't be left out."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def _collect(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    z: _PreparedArchiveFiles,
    member_ids: set[uuid.UUID] | None = None,
    generation_identity: str | None = None,
    identity_provider: dict[str, str | None] | None = None,
    include_pending: bool = False,
    *,
    now: datetime.datetime | None = None,
    export_actor: PolicyActor | None = None,
) -> tuple[
    dict[str, Any],
    int,
    dict[str, Any],
    int,
    dict[str, str],
    dict[str, Any],
    list[dict[str, Any]],
]:
    """Build the structured (decrypted) data and stream the raw document bytes and
    profile photos straight into ``z`` — one row at a time, fetching each blob by id
    so the decrypted corpus is never held in RAM. Returns
    (structured_data, n_photos, viewer_previews, n_meal_photos, dataset_omissions,
    measurement_metadata, unreadable_days) — ``measurement_metadata`` being the optional,
    versioned resolved measurement policies (``app.export.measurement_policy``), merged into the
    manifest outside ``_DATA_KEYS``.

    When ``member_ids`` is given, only those members and *their own* data are
    exported (a single person's slice — for a generational move-out). Every
    per-member query is scoped by ``member_ids`` in SQL so no other member's Tier-1
    data is ever decrypted or emitted; relationships are kept only when both
    endpoints are in the set, and family-scoped-but-not-member-owned rows
    (member_id NULL — e.g. shared care providers/insurance/routines) are excluded
    (NULL never matches an IN list).
    """
    export_actor = _archive_actor(principal, export_actor, member_ids)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await grant_session_rls_family(session, family_id)
    await require_target_policy(
        session, export_actor, family_id, None, PolicyAction("export", "archive")
    )
    intake_allowed = (
        await evaluate_target_policy(
            session, export_actor, family_id, None, PolicyAction("export", "intake_submissions")
        )
    ).allowed
    dataset_omissions = {} if intake_allowed else {"intake_submissions": "not_authorized"}
    family = await session.get(Family, family_id, populate_existing=True)
    if family is None:
        raise LookupError(f"family {family_id} not found")

    def _scope(stmt, member_col):  # type: ignore[no-untyped-def]
        """Add the ``member_col IN member_ids`` filter for a per-member export."""
        return stmt.where(member_col.in_(member_ids)) if member_ids is not None else stmt

    # Metadata-only pass: photo/content blobs are deferred columns and are fetched
    # per-id below, so these selects never load them.
    members = list(
        (
            await session.execute(
                _scope(
                    select(FamilyMember).where(FamilyMember.family_id == family_id),
                    FamilyMember.id,
                )
            )
        ).scalars()
    )
    records = list(
        (
            await session.execute(
                _scope(
                    select(MedicalRecord)
                    .execution_options(populate_existing=True)
                    .where(MedicalRecord.family_id == family_id),
                    MedicalRecord.member_id,
                )
            )
        ).scalars()
    )
    relationships_stmt = select(MemberRelationship).where(MemberRelationship.family_id == family_id)
    if member_ids is not None:
        # Keep an edge only when BOTH people are in the exported slice.
        relationships_stmt = relationships_stmt.where(
            MemberRelationship.from_member_id.in_(member_ids),
            MemberRelationship.to_member_id.in_(member_ids),
        )
    relationships = list((await session.execute(relationships_stmt)).scalars())
    metric_ranges = list(
        (
            await session.execute(
                _scope(
                    select(MetricRange).where(MetricRange.family_id == family_id),
                    MetricRange.member_id,
                )
            )
        ).scalars()
    )
    doses = list(
        (
            await session.execute(
                _scope(select(DoseLog).where(DoseLog.family_id == family_id), DoseLog.member_id)
            )
        ).scalars()
    )
    episodes = list(
        (
            await session.execute(
                _scope(select(Episode).where(Episode.family_id == family_id), Episode.member_id)
            )
        ).scalars()
    )
    care_providers = list(
        (
            await session.execute(
                _scope(
                    select(CareProvider).where(CareProvider.family_id == family_id),
                    CareProvider.member_id,
                )
            )
        ).scalars()
    )
    provider_links = await provider_record_ids(session, [cp.id for cp in care_providers])
    insurance_policies = list(
        (
            await session.execute(
                _scope(
                    select(InsurancePolicy).where(InsurancePolicy.family_id == family_id),
                    InsurancePolicy.member_id,
                )
            )
        ).scalars()
    )
    insurance_claims = list(
        (
            await session.execute(
                _scope(
                    select(InsuranceClaim).where(InsuranceClaim.family_id == family_id),
                    InsuranceClaim.member_id,
                )
            )
        ).scalars()
    )
    medical_expenses = list(
        (
            await session.execute(
                _scope(
                    select(MedicalExpense).where(MedicalExpense.family_id == family_id),
                    MedicalExpense.member_id,
                )
            )
        ).scalars()
    )
    newborn_logs = list(
        (
            await session.execute(
                _scope(
                    select(NewbornLog).where(NewbornLog.family_id == family_id),
                    NewbornLog.member_id,
                )
            )
        ).scalars()
    )
    genetic_variants = list(
        (
            await session.execute(
                _scope(
                    select(GeneticVariant).where(GeneticVariant.family_id == family_id),
                    GeneticVariant.member_id,
                )
            )
        ).scalars()
    )
    treatment_cycles = list(
        (
            await session.execute(
                _scope(
                    select(TreatmentCycle).where(TreatmentCycle.family_id == family_id),
                    TreatmentCycle.member_id,
                )
            )
        ).scalars()
    )
    annotations = list(
        (
            await session.execute(
                _scope(
                    select(MeasurementAnnotation).where(
                        MeasurementAnnotation.family_id == family_id
                    ),
                    MeasurementAnnotation.member_id,
                )
            )
        ).scalars()
    )
    assessments = list(
        (
            await session.execute(
                _scope(
                    select(Assessment).where(Assessment.family_id == family_id),
                    Assessment.member_id,
                    # As the app lists them: the offline viewer keeps this order within a day.
                ).order_by(Assessment.taken_on.desc(), Assessment.created_at.desc())
            )
        ).scalars()
    )
    checkins = list(
        (
            await session.execute(
                _scope(
                    select(DailyCheckin).where(DailyCheckin.family_id == family_id),
                    DailyCheckin.member_id,
                )
            )
        ).scalars()
    )
    hubs = list(
        (
            await session.execute(
                _scope(select(Hub).where(Hub.family_id == family_id), Hub.member_id)  # type: ignore[no-untyped-call]
            )
        ).scalars()
    )
    stand_tests = list(
        (
            await session.execute(
                _scope(
                    select(StandTest).where(StandTest.family_id == family_id),
                    StandTest.member_id,
                )
            )
        ).scalars()
    )
    supplements = list(
        (
            await session.execute(
                _scope(
                    select(Supplement)
                    .execution_options(populate_existing=True)
                    .where(Supplement.family_id == family_id),
                    Supplement.member_id,
                )
            )
        ).scalars()
    )
    cycle_logs = list(
        (
            await session.execute(
                _scope(select(CycleLog).where(CycleLog.family_id == family_id), CycleLog.member_id)
            )
        ).scalars()
    )
    cycle_preferences = list(
        (
            await session.execute(
                _scope(
                    select(CyclePreference).where(CyclePreference.family_id == family_id),
                    CyclePreference.member_id,
                )
            )
        ).scalars()
    )
    supplement_intakes = list(
        (
            await session.execute(
                _scope(
                    select(SupplementIntake).where(SupplementIntake.family_id == family_id),
                    SupplementIntake.member_id,
                )
            )
        ).scalars()
    )
    # Span history rides NESTED under its supplement (like lab_results under a panel), so it
    # needs no re-parenting on import and no separate data file.
    supplement_spans = list(
        (
            await session.execute(
                _scope(
                    select(SupplementSpan)
                    .execution_options(populate_existing=True)
                    .where(SupplementSpan.family_id == family_id),
                    SupplementSpan.member_id,
                ).order_by(SupplementSpan.started_on)
            )
        ).scalars()
    )
    spans_by_sup: dict[uuid.UUID, list[SupplementSpan]] = {}
    for _sp in supplement_spans:
        spans_by_sup.setdefault(_sp.supplement_id, []).append(_sp)
    # The supply ledger rides nested too (`stock_events`), in ledger order. Import keeps each
    # entry's `recorded_at`; the quantity is decrypted with the rest below.
    stock_events_by_sup: dict[uuid.UUID, list[SupplementStockEvent]] = {}
    for _ev in (
        await session.execute(
            _scope(
                select(SupplementStockEvent)
                .execution_options(populate_existing=True)
                .where(SupplementStockEvent.family_id == family_id),
                SupplementStockEvent.member_id,
            ).order_by(SupplementStockEvent.recorded_at, SupplementStockEvent.id)
        )
    ).scalars():
        stock_events_by_sup.setdefault(_ev.supplement_id, []).append(_ev)
    span_order: dict[uuid.UUID, int] = {}
    span_creation_group: dict[uuid.UUID, int] = {}
    ambiguous_periods: set[uuid.UUID] = set()
    for sup in supplements:
        try:
            _current_span(sup, spans_by_sup.get(sup.id, []))
        except CurrentPeriodConflict:
            ambiguous_periods.add(sup.id)
        ordered = sorted(
            spans_by_sup.get(sup.id, []),
            key=lambda sp: (sp.created_at, sp.ended_on == sup.ended_on, sp.started_on, str(sp.id)),
        )
        span_order.update({sp.id: ordinal for ordinal, sp in enumerate(ordered)})
        groups = {at: rank for rank, at in enumerate(sorted({sp.created_at for sp in ordered}))}
        span_creation_group.update({sp.id: groups[sp.created_at] for sp in ordered})
    events = list(
        (
            await session.execute(
                _scope(
                    select(CalendarEvent).where(CalendarEvent.family_id == family_id),
                    CalendarEvent.member_id,
                )
            )
        ).scalars()
    )
    documents = list(
        (
            await session.execute(
                _scope(
                    select(Document)
                    .execution_options(populate_existing=True)
                    .where(Document.family_id == family_id),
                    Document.member_id,
                )
            )
        ).scalars()
    )
    collections = list(
        (
            await session.execute(
                _scope(
                    select(DocumentCollection).where(DocumentCollection.family_id == family_id),
                    DocumentCollection.member_id,
                )
            )
        ).scalars()
    )
    lab_panels = list(
        (
            await session.execute(
                _scope(
                    select(LabPanel)
                    .execution_options(populate_existing=True)
                    .where(LabPanel.family_id == family_id),
                    LabPanel.member_id,
                )
            )
        ).scalars()
    )
    lab_results = list(
        (
            await session.execute(
                _scope(
                    select(LabResult)
                    .execution_options(populate_existing=True)
                    .where(LabResult.family_id == family_id),
                    LabResult.member_id,
                )
            )
        ).scalars()
    )
    results_by_panel: dict[uuid.UUID, list[LabResult]] = {}
    for lr in lab_results:
        results_by_panel.setdefault(lr.panel_id, []).append(lr)
    # Workouts: session → exercise → set. Load children grouped for decryption.
    workout_sessions = list(
        (
            await session.execute(
                _scope(
                    select(WorkoutSession).where(WorkoutSession.family_id == family_id),
                    WorkoutSession.member_id,
                )
            )
        ).scalars()
    )
    ws_ids = [w.id for w in workout_sessions]
    # Route tracks are a `deferred` column — fetch them backend-aware (DB column or fs blob
    # store) so an fs-offloaded track isn't silently omitted from the export. Never touch the
    # attribute directly on a bulk-loaded row (that would trigger an implicit async lazy-load).
    from app.services.exercise import load_route_ciphertext

    route_ct_by_id: dict[Any, bytes] = {}
    for w in workout_sessions:
        ct = await load_route_ciphertext(session, w)
        if ct:
            route_ct_by_id[w.id] = ct
    workout_exercises = (
        list(
            (
                await session.execute(
                    select(WorkoutExercise)
                    .where(WorkoutExercise.session_id.in_(ws_ids))
                    .order_by(WorkoutExercise.position)
                )
            ).scalars()
        )
        if ws_ids
        else []
    )
    ex_ids = [e.id for e in workout_exercises]
    workout_sets = (
        list(
            (
                await session.execute(
                    select(WorkoutSet)
                    .where(WorkoutSet.exercise_id.in_(ex_ids))
                    .order_by(WorkoutSet.position)
                )
            ).scalars()
        )
        if ex_ids
        else []
    )
    ex_by_session: dict[uuid.UUID, list[WorkoutExercise]] = {}
    for we in workout_exercises:
        ex_by_session.setdefault(we.session_id, []).append(we)
    sets_by_ex: dict[uuid.UUID, list[WorkoutSet]] = {}
    for st in workout_sets:
        sets_by_ex.setdefault(st.exercise_id, []).append(st)
    routines = list(
        (
            await session.execute(
                _scope(
                    select(WorkoutRoutine).where(WorkoutRoutine.family_id == family_id),
                    WorkoutRoutine.member_id,
                )
            )
        ).scalars()
    )
    plans = list(
        (
            await session.execute(
                _scope(
                    select(WorkoutPlan).where(WorkoutPlan.family_id == family_id),
                    WorkoutPlan.member_id,
                )
            )
        ).scalars()
    )
    workout_goals = list(
        (
            await session.execute(
                _scope(
                    select(WorkoutGoal).where(WorkoutGoal.family_id == family_id),
                    WorkoutGoal.member_id,
                )
            )
        ).scalars()
    )
    sleep_entries = list(
        (
            await session.execute(
                _scope(
                    select(SleepEntry).where(SleepEntry.family_id == family_id),
                    SleepEntry.member_id,
                )
            )
        ).scalars()
    )
    food_entries = list(
        (
            await session.execute(
                _scope(
                    select(FoodEntry).where(FoodEntry.family_id == family_id),
                    FoodEntry.member_id,
                )
            )
        ).scalars()
    )
    meal_photos = list(
        (
            await session.execute(
                _scope(
                    select(MealPhoto).where(MealPhoto.family_id == family_id),
                    MealPhoto.member_id,
                )
            )
        ).scalars()
    )
    nutrition_goals = list(
        (
            await session.execute(
                _scope(
                    select(NutritionGoal).where(NutritionGoal.family_id == family_id),
                    NutritionGoal.member_id,
                )
            )
        ).scalars()
    )
    # member_id is nullable (a unit-wide preset); NULL never matches an IN list, so a
    # per-member slice drops unowned presets — same rule as the routines export above.
    meal_presets = list(
        (
            await session.execute(
                _scope(
                    select(MealPreset).where(MealPreset.family_id == family_id),
                    MealPreset.member_id,
                )
            )
        ).scalars()
    )
    pregnancies = list(
        (
            await session.execute(
                _scope(
                    select(Pregnancy).where(Pregnancy.family_id == family_id),
                    Pregnancy.member_id,
                )
            )
        ).scalars()
    )
    pregnancy_logs = list(
        (
            await session.execute(
                _scope(
                    select(PregnancyLog).where(PregnancyLog.family_id == family_id),
                    PregnancyLog.member_id,
                )
            )
        ).scalars()
    )
    immunizations = list(
        (
            await session.execute(
                _scope(
                    select(Immunization).where(Immunization.family_id == family_id),
                    Immunization.member_id,
                )
            )
        ).scalars()
    )
    journal_entries = list(
        (
            await session.execute(
                _scope(
                    select(JournalEntry).where(
                        JournalEntry.family_id == family_id,
                        JournalEntry.member_id.in_(
                            await readable_journal_member_ids(session, family_id, principal)
                        ),
                    ),
                    JournalEntry.member_id,
                )
            )
        ).scalars()
    )
    social_histories = list(
        (
            await session.execute(
                _scope(
                    select(SocialHistory).where(SocialHistory.family_id == family_id),
                    SocialHistory.member_id,
                )
            )
        ).scalars()
    )
    weight_goals = list(
        (
            await session.execute(
                _scope(
                    select(WeightGoal).where(WeightGoal.family_id == family_id),
                    WeightGoal.member_id,
                )
            )
        ).scalars()
    )
    intake_submissions = (
        list(
            (
                await session.execute(
                    _scope(
                        select(IntakeSubmission).where(
                            IntakeSubmission.family_id == family_id,
                            IntakeSubmission.member_id.in_(live_intake_members(family_id)),
                        ),
                        IntakeSubmission.member_id,
                    )
                )
            ).scalars()
        )
        if intake_allowed
        else []
    )
    # Direct and whole-collection links from the one table: only to an exported record of
    # the SAME person as the target, sorted and de-duplicated.
    record_member = {r.id: r.member_id for r in records}
    target_member = {d.id: d.member_id for d in documents} | {
        c.id: c.member_id for c in collections
    }
    links_by_doc: dict[str, list[str]] = {}
    links_by_collection: dict[str, list[str]] = {}
    for doc_id, coll_id, rec_id in (
        await session.execute(
            select(
                RecordDocumentLink.document_id,
                RecordDocumentLink.collection_id,
                RecordDocumentLink.record_id,
            ).where(RecordDocumentLink.family_id == family_id)
        )
    ).all():
        target = doc_id or coll_id
        if target is None or record_member.get(rec_id) is None:
            continue
        if record_member[rec_id] != target_member.get(target):
            continue
        bucket = links_by_doc if doc_id is not None else links_by_collection
        bucket.setdefault(str(target), []).append(str(rec_id))
    for bucket in (links_by_doc, links_by_collection):
        for key, ids in bucket.items():
            bucket[key] = sorted(set(ids))

    n_photos = 0
    n_meal_photos = 0

    members_out: list[dict[str, Any]] = []
    records_out: list[dict[str, Any]] = []
    doses_out: list[dict[str, Any]] = []
    episodes_out: list[dict[str, Any]] = []
    care_providers_out: list[dict[str, Any]] = []
    insurance_out: list[dict[str, Any]] = []
    insurance_claims_out: list[dict[str, Any]] = []
    medical_expenses_out: list[dict[str, Any]] = []
    newborn_logs_out: list[dict[str, Any]] = []
    genetic_variants_out: list[dict[str, Any]] = []
    treatment_cycles_out: list[dict[str, Any]] = []
    annotations_out: list[dict[str, Any]] = []
    assessments_out: list[dict[str, Any]] = []
    checkins_out: list[dict[str, Any]] = []
    stand_tests_out: list[dict[str, Any]] = []
    events_out: list[dict[str, Any]] = []
    documents_out: list[dict[str, Any]] = []
    collections_out: list[dict[str, Any]] = []
    lab_panels_out: list[dict[str, Any]] = []
    supplements_out: list[dict[str, Any]] = []
    supplement_intakes_out: list[dict[str, Any]] = []
    cycle_logs_out: list[dict[str, Any]] = []
    workouts_out: list[dict[str, Any]] = []
    sleep_entries_out: list[dict[str, Any]] = []
    food_entries_out: list[dict[str, Any]] = []
    pregnancies_out: list[dict[str, Any]] = []
    pregnancy_logs_out: list[dict[str, Any]] = []
    immunizations_out: list[dict[str, Any]] = []
    journal_entries_out: list[dict[str, Any]] = []
    social_histories_out: list[dict[str, Any]] = []
    intake_submissions_out: list[dict[str, Any]] = []
    # Rendered stand-ins the offline viewer can show without decoding the original file
    # (DICOM slices): document id → {path, w, h} or {skipped: why}. Slices are buffered
    # into `preview_batch` and rendered a batch at a time (see `_emit_previews`).
    previews: dict[str, Any] = {}
    n_dicom = 0

    from app.config import get_settings

    preview_cap = get_settings().archive_dicom_previews_max

    from app.services.file_safety import safe_file_name
    from app.services.file_snapshot import (
        EncryptedFileSnapshot,
        FileKind,
        UnavailableFileSnapshot,
        capture_moveout_file,
        capture_servable_file,
        decrypt_file_snapshot,
    )

    async def capture(file_id: uuid.UUID, kind: FileKind) -> EncryptedFileSnapshot:
        await session.flush()  # persist earlier audit rows outside the read-only savepoint
        reader = capture_moveout_file if include_pending else capture_servable_file
        return await reader(session, family_id=family_id, file_id=file_id, kind=kind)

    from app.export.record_explanations import collect_explanations
    from app.services.record_explanations.lifecycle import provider_snapshot

    # Consume the preflight only against freshly observed local settings, after metadata
    # collection and before opening the export key. This is not a cross-host config lock.
    if generation_identity and await provider_snapshot(session) != identity_provider:
        generation_identity = None

    async with open_family_cipher(
        session, family_id, principal, reason="portable archive export", for_write=False
    ) as cipher:
        from app.security.tno_metadata import (
            hydrate_custom_metric_with_cipher,
            hydrate_document_names_with_cipher,
            hydrate_member_names_with_cipher,
        )

        if export_actor.export_mode == "transport" or is_grant_header_request():
            # The original may be erased once this copy lands, and a device's own archive must
            # be whole: a private item these keys can't open stops both, where an archive made
            # with an API key leaves it out.
            cipher._can_retry_private = True

        for m in members:
            hydrate_member_names_with_cipher(cipher, m)
        # A tno_v3 vault keeps a custom series name blinded, the name itself encrypted.
        for series_row in (*metric_ranges, *annotations):
            hydrate_custom_metric_with_cipher(cipher, series_row)
        for d in documents:
            with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
                hydrate_document_names_with_cipher(cipher, d)

        # Stable per-member slug for organising raw files and photos (built after
        # display_name_ciphertext hydration on tno_v3 vaults).
        member_slug: dict[uuid.UUID, str] = {}
        used: set[str] = set()
        for m in members:
            base = _slug(m.display_name, str(m.id)[:8])
            slug = base
            i = 2
            while slug in used:
                slug = f"{base}-{i}"
                i += 1
            used.add(slug)
            member_slug[m.id] = slug

        explanations_out = await collect_explanations(
            session,
            family_id,
            cipher,
            records,
            documents,
            lab_panels,
            lab_results,
            supplements,
            supplement_spans,
            member_ids={m.id for m in members},
            generation_identity=generation_identity,
        )
        for m in members:
            photo_path: str | None = None
            photo_file_type: str | None = None
            photo_kind = "unsupported"
            try:
                photo_snapshot = await capture(m.id, "member_photo")
                photo_metadata = photo_snapshot
                served_photo = await decrypt_file_snapshot(session, photo_snapshot, principal)
                photo_path = z.write_path(
                    f"photos/{safe_file_name(m.id, served_photo.safety)}", served_photo.data
                )
                photo_file_type = served_photo.safety.content_type
                photo_kind = (
                    served_photo.safety.preview_kind
                    if is_servable(photo_snapshot.scan_status)
                    else "unsupported"
                )
                n_photos += 1
            except UnavailableFileSnapshot as exc:
                photo_metadata = exc.metadata
            # `capture` re-reads the row from the database, which puts back the stored
            # (blank, on a tno_v3 vault) name over the decrypted one.
            hydrate_member_names_with_cipher(cipher, m)
            members_out.append(
                {
                    "id": str(m.id),
                    "display_name": m.display_name,
                    "relationship_label": m.relationship_label,
                    "sex": m.sex.value if m.sex else None,
                    "birth_year": m.birth_year,
                    "birth_date": m.birth_date.isoformat() if m.birth_date else None,
                    "is_deceased": m.is_deceased,
                    "deceased_on": m.deceased_on.isoformat() if m.deceased_on else None,
                    "deceased_on_approximate": m.deceased_on_approximate,
                    "blood_type": m.blood_type,
                    "sleep_target_min": m.sleep_target_min,
                    "is_self": m.is_self,
                    # The folder this person's raw files and photo live under — reusing the
                    # map the paths themselves are built from, so it can never drift.
                    "slug": member_slug[m.id],
                    "photo_path": photo_path,
                    "photo_content_type": photo_metadata.content_type,
                    # The byte classifier's type for the file at `photo_path` (the stored type
                    # above stays the original metadata); the viewer checks the path against it.
                    "photo_file_content_type": photo_file_type,
                    "photo_scan_status": photo_metadata.scan_status.value
                    if photo_metadata.scan_status
                    else None,
                    "photo_size_bytes": photo_metadata.size_bytes,
                    "photo_updated_at": photo_metadata.updated_at.isoformat(),
                    "file_policy_version": 1,
                    "preview_kind": photo_kind,
                }
            )

        for r in records:
            try:
                rec_title = cipher.decrypt_str(
                    r.title_ciphertext, context=r.aad_context("title_ciphertext")
                )
                rec_body = (
                    cipher.decrypt_str(r.body_ciphertext, context=r.aad_context("body_ciphertext"))
                    if r.body_ciphertext
                    else None
                )
                rec_concept = (
                    json.loads(
                        cipher.decrypt_str(
                            r.concept_ciphertext, context=r.aad_context("concept_ciphertext")
                        )
                    )
                    if r.concept_ciphertext
                    else {"code": None, "display": None}
                )
                details = (
                    json.loads(
                        cipher.decrypt_str(
                            r.details_ciphertext, context=r.aad_context("details_ciphertext")
                        )
                    )
                    if r.details_ciphertext
                    else None
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            records_out.append(
                {
                    "id": str(r.id),
                    "member_id": str(r.member_id),
                    "record_type": r.record_type.value,
                    "date_precision": r.date_precision,
                    "occurred_on": r.occurred_on.isoformat() if r.occurred_on else None,
                    "occurred_year": r.occurred_year,
                    "occurred_on_approximate": r.occurred_on_approximate,
                    "ended_on": r.ended_on.isoformat() if r.ended_on else None,
                    "title": rec_title,
                    "body": rec_body,
                    "excluded_from_processing": r.exclude_from_processing,
                    "is_hereditary": r.is_hereditary,
                    "inheritance_pattern": (
                        r.inheritance_pattern.value if r.inheritance_pattern else None
                    ),
                    "code_system": r.code_system,
                    **rec_concept,
                    "details": details,
                    **onset_fields(details),
                }
            )

        for d in doses:
            payload = json.loads(
                cipher.decrypt_str(
                    d.payload_ciphertext, context=d.aad_context("payload_ciphertext")
                )
            )
            doses_out.append(
                {
                    "member_id": str(d.member_id),
                    "taken_at": d.taken_at.isoformat(),
                    "kind": d.kind,
                    "source": d.source.value,
                    "name": payload.get("name", ""),
                    "amount": payload.get("amount"),
                    "unit": payload.get("unit"),
                    "notes": payload.get("notes"),
                }
            )

        for ep in episodes:
            payload = json.loads(
                cipher.decrypt_str(
                    ep.payload_ciphertext, context=ep.aad_context("payload_ciphertext")
                )
            )
            episodes_out.append(
                {
                    "member_id": str(ep.member_id),
                    "started_at": ep.started_at.isoformat(),
                    "ended_at": ep.ended_at.isoformat() if ep.ended_at else None,
                    "kind": payload.get("kind", "other"),
                    "severity": payload.get("severity"),
                    "notes": payload.get("notes"),
                    "fields": payload.get("fields"),
                }
            )

        for cp in care_providers:
            payload = json.loads(
                cipher.decrypt_str(
                    cp.payload_ciphertext, context=cp.aad_context("payload_ciphertext")
                )
            )
            care_providers_out.append(
                {
                    "member_id": str(cp.member_id) if cp.member_id else None,
                    "name": payload.get("name", ""),
                    "specialty": payload.get("specialty"),
                    "phone": payload.get("phone"),
                    "email": payload.get("email"),
                    "address": payload.get("address"),
                    "notes": payload.get("notes"),
                    # Who this entry is to the person: a care provider and/or an emergency
                    # contact, and the contact's relationship ("daughter").
                    "roles": provider_roles(payload),
                    "contact_relationship": payload.get("contact_relationship"),
                    # Conditions this provider treats (remapped to fresh ids on import).
                    "record_ids": [str(rid) for rid in provider_links.get(cp.id, [])],
                }
            )

        for pol in insurance_policies:
            payload = json.loads(
                cipher.decrypt_str(
                    pol.payload_ciphertext, context=pol.aad_context("payload_ciphertext")
                )
            )
            insurance_out.append(
                {
                    "id": str(pol.id),  # so claims/expenses can reference it on import
                    "member_id": str(pol.member_id) if pol.member_id else None,
                    "renewal_date": pol.renewal_date.isoformat() if pol.renewal_date else None,
                    "insurer": payload.get("insurer", ""),
                    "policy_number": payload.get("policy_number"),
                    "member_number": payload.get("member_number"),
                    "coverage_notes": payload.get("coverage_notes"),
                    "plan_name": payload.get("plan_name"),
                    "group_number": payload.get("group_number"),
                    "coverage_type": payload.get("coverage_type"),
                    "premium": payload.get("premium"),
                    "deductible": payload.get("deductible"),
                    "out_of_pocket_max": payload.get("out_of_pocket_max"),
                    "currency": payload.get("currency"),
                }
            )

        for clm in insurance_claims:
            payload = json.loads(
                cipher.decrypt_str(
                    clm.payload_ciphertext, context=clm.aad_context("payload_ciphertext")
                )
            )
            insurance_claims_out.append(
                {
                    "id": str(clm.id),
                    "member_id": str(clm.member_id) if clm.member_id else None,
                    "policy_id": str(clm.policy_id) if clm.policy_id else None,
                    "document_id": str(clm.document_id) if clm.document_id else None,
                    "service_date": clm.service_date.isoformat() if clm.service_date else None,
                    "status": clm.status,
                    **{k: payload.get(k) for k in CLAIM_TIER1},
                }
            )

        for exp in medical_expenses:
            payload = json.loads(
                cipher.decrypt_str(
                    exp.payload_ciphertext, context=exp.aad_context("payload_ciphertext")
                )
            )
            medical_expenses_out.append(
                {
                    "member_id": str(exp.member_id) if exp.member_id else None,
                    "policy_id": str(exp.policy_id) if exp.policy_id else None,
                    "claim_id": str(exp.claim_id) if exp.claim_id else None,
                    "document_id": str(exp.document_id) if exp.document_id else None,
                    "expense_date": exp.expense_date.isoformat(),
                    "category": exp.category,
                    "reimbursable": exp.reimbursable,
                    **{k: payload.get(k) for k in EXPENSE_TIER1},
                }
            )

        for nb in newborn_logs:
            payload = (
                json.loads(
                    cipher.decrypt_str(
                        nb.payload_ciphertext, context=nb.aad_context("payload_ciphertext")
                    )
                )
                if nb.payload_ciphertext
                else {}
            )
            newborn_logs_out.append(
                {
                    "member_id": str(nb.member_id),
                    "kind": nb.kind,
                    "started_at": nb.started_at.isoformat(),
                    "ended_at": nb.ended_at.isoformat() if nb.ended_at else None,
                    "side": payload.get("side"),
                    "volume_ml": payload.get("volume_ml"),
                    "diaper": payload.get("diaper"),
                    "notes": payload.get("notes"),
                }
            )

        for gv in genetic_variants:
            try:
                payload = json.loads(
                    cipher.decrypt_str(
                        gv.payload_ciphertext, context=gv.aad_context("payload_ciphertext")
                    )
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            genetic_variants_out.append(
                {
                    "member_id": str(gv.member_id),
                    "tested_on": gv.tested_on.isoformat() if gv.tested_on else None,
                    "exclude_from_processing": gv.exclude_from_processing,
                    "gene": payload.get("gene", ""),
                    "variant": payload.get("variant"),
                    "zygosity": payload.get("zygosity"),
                    "classification": payload.get("classification"),
                    "condition": payload.get("condition"),
                    "lab": payload.get("lab"),
                    "notes": payload.get("notes"),
                }
            )

        for tc in treatment_cycles:
            try:
                payload = json.loads(
                    cipher.decrypt_str(
                        tc.payload_ciphertext, context=tc.aad_context("payload_ciphertext")
                    )
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            treatment_cycles_out.append(
                {
                    "id": str(tc.id),
                    "member_id": str(tc.member_id),
                    "started_on": tc.started_on.isoformat(),
                    "cycle_length_days": tc.cycle_length_days,
                    "cycles_planned": tc.cycles_planned,
                    "status": tc.status,
                    "reminders_armed": tc.reminders_armed,
                    "regimen": payload.get("regimen", ""),
                    "notes": payload.get("notes"),
                    "exclude_from_processing": tc.exclude_from_processing,
                }
            )

        for asm in assessments:
            payload = json.loads(
                cipher.decrypt_str(
                    asm.payload_ciphertext, context=asm.aad_context("payload_ciphertext")
                )
            )
            questionnaire_key = stored_questionnaire_key(asm, payload)
            severity, band_severity, flags = resolve_stored(questionnaire_key, payload)
            assessments_out.append(
                {
                    "member_id": str(asm.member_id),
                    "questionnaire_key": questionnaire_key,
                    "taken_on": asm.taken_on.isoformat(),
                    "score": payload.get("score"),
                    "max_score": payload.get("max_score"),
                    "interpretation": payload.get("interpretation"),
                    "severity": severity,
                    "band_severity": band_severity,
                    "flags": flags,
                    "answers": payload.get("answers") or {},
                    "notes": payload.get("notes"),
                    "created_at": _utc(asm.created_at).isoformat(),
                }
            )

        for ci in checkins:
            payload = json.loads(
                cipher.decrypt_str(
                    ci.payload_ciphertext, context=ci.aad_context("payload_ciphertext")
                )
            )
            checkins_out.append(
                {
                    "member_id": str(ci.member_id),
                    "logged_on": ci.logged_on.isoformat(),
                    "stress": payload.get("stress"),
                    "toggles": payload.get("toggles") or {},
                    "notes": payload.get("notes"),
                }
            )

        for st in stand_tests:
            payload = json.loads(
                cipher.decrypt_str(
                    st.payload_ciphertext, context=st.aad_context("payload_ciphertext")
                )
            )
            stand_tests_out.append(
                {
                    "member_id": str(st.member_id),
                    "taken_at": st.taken_at.isoformat(),
                    "supine_hr": payload.get("supine_hr"),
                    "readings": payload.get("readings") or [],
                    "symptoms": payload.get("symptoms") or [],
                    "salt": bool(payload.get("salt")),
                    "fluids": bool(payload.get("fluids")),
                    "notes": payload.get("notes"),
                }
            )

        for a in annotations:
            annotations_out.append(
                {
                    "member_id": str(a.member_id),
                    "metric_type": a.metric_type.value,
                    "custom_metric": a.custom_metric,
                    "at": a.at.isoformat(),
                    "note": cipher.decrypt_str(
                        a.note_ciphertext, context=a.aad_context("note_ciphertext")
                    ),
                }
            )

        from app.services.schedule import decrypt_event, is_reminder_event

        for ev in events:
            # Supplement reminders are a derived layer tied to a supplement; the
            # supplements (and their intake history) round-trip on their own, and
            # reminders are re-creatable — so skip them here to avoid orphaned events.
            if ev.event_type == EventType.supplement:
                continue
            try:
                ev_content = decrypt_event(cipher, ev)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            events_out.append(
                {
                    "id": str(ev.id),
                    "member_id": str(ev.member_id),
                    "record_id": str(ev.record_id) if ev.record_id else None,
                    "treatment_cycle_id": (
                        str(ev.treatment_cycle_id) if ev.treatment_cycle_id else None
                    ),
                    "exclude_from_processing": ev.exclude_from_processing,
                    "event_type": ev.event_type.value,
                    "is_reminder": is_reminder_event(ev),
                    "metric_type": ev.metric_type.value if ev.metric_type else None,
                    "custom_metric": ev.custom_metric,
                    "scheduled_for": ev.scheduled_for.isoformat(),
                    "scheduled_time": ev.scheduled_time,
                    "status": ev.status.value,
                    "completed_on": ev.completed_on.isoformat() if ev.completed_on else None,
                    "recurrence_interval": ev.recurrence_interval,
                    "recurrence_unit": ev.recurrence_unit.value if ev.recurrence_unit else None,
                    # The rest of the recurrence rule + the re-take instrument: Tier-0
                    # columns the export used to drop, so a weekday-limited or ending
                    # series came back as a plain repeat.
                    "recurrence_weekdays": ev.recurrence_weekdays,
                    "recurrence_until": (
                        ev.recurrence_until.isoformat() if ev.recurrence_until else None
                    ),
                    "recurrence_count": ev.recurrence_count,
                    "questionnaire_key": ev.questionnaire_key,
                    "reminder_days_before": ev.reminder_days_before,
                    "remind": ev.schedule_active,
                    "timezone": ev.timezone,
                    "document_id": str(ev.document_id) if ev.document_id else None,
                    "external_uid_hash": ev.external_uid_hash,
                    "title": ev_content.title,
                    "notes": ev_content.notes,
                    "location": ev_content.location,
                    "screening_key": ev_content.screening_key,
                }
            )

        for d in documents:
            try:
                hydrate_document_names_with_cipher(cipher, d)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            rel: str | None = None
            file_type: str | None = None
            preview_kind = "unsupported"
            try:
                snapshot = await capture(d.id, "document")
                # `capture` re-read the row and put back the stored (redacted) names.
                hydrate_document_names_with_cipher(cipher, d)
                metadata = snapshot
                served = await decrypt_file_snapshot(session, snapshot, principal)
                rel = z.write_path(
                    f"documents/{d.member_id}/{safe_file_name(d.id, served.safety)}", served.data
                )
                file_type = served.safety.content_type
                preview_kind = (
                    served.safety.preview_kind
                    if is_servable(snapshot.scan_status)
                    else "unsupported"
                )
            except UnavailableFileSnapshot as exc:
                metadata = exc.metadata
                hydrate_document_names_with_cipher(cipher, d)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            # A file:// page can't decode a scan, so DICOM slices get a PNG rendered here —
            # in a spawned, key-free child (these are attacker-supplied bytes and this
            # process holds the DEK). Batched, so one child serves a whole study; the batch
            # is the only place decrypted files pile up, hence the two bounds below.
            if rel is not None and preview_kind == "dicom":
                if n_dicom >= preview_cap:
                    previews[str(d.id)] = {"skipped": "preview cap reached"}
                else:
                    n_dicom += 1
                    z.preview_jobs.append((d.id, rel))
            documents_out.append(
                {
                    "id": str(d.id),
                    "member_id": str(d.member_id),
                    "filename": d.filename if d.filename_ciphertext else metadata.filename,
                    "display_name": d.display_name,
                    "content_type": metadata.content_type,
                    "size_bytes": metadata.size_bytes,
                    "document_type": d.document_type.value,
                    "document_date": d.document_date.isoformat() if d.document_date else None,
                    "exclude_from_processing": d.exclude_from_processing,
                    "collection_id": str(d.collection_id) if d.collection_id else None,
                    "linked_record_ids": links_by_doc.get(str(d.id), []),
                    "scan_status": metadata.scan_status.value if metadata.scan_status else None,
                    "file_path": rel,
                    # The byte classifier's type for the file at `file_path`; `content_type`
                    # above stays the stored metadata. The viewer checks the path against this.
                    "file_content_type": file_type,
                    "updated_at": metadata.updated_at.isoformat(),
                    "file_policy_version": 1,
                    "preview_kind": preview_kind,
                }
            )

        exported = {d["id"] for d in documents_out}
        await _stage_readings(
            session,
            cipher,
            z.readings,
            _scope(
                select(Measurement).where(Measurement.family_id == family_id, listed_once()),
                Measurement.member_id,
            ),
            _scope(
                select(MeasurementChunk)
                .where(MeasurementChunk.family_id == family_id)
                .options(undefer(MeasurementChunk.payload_ciphertext)),
                MeasurementChunk.member_id,
            ),
            exported,
        )
        partial = {d.collection_id for d in documents if str(d.id) not in exported}
        for c in collections:
            collections_out.append(
                {
                    "id": str(c.id),
                    "member_id": str(c.member_id),
                    "name": c.name,
                    "document_type": c.document_type.value,
                    "collection_date": c.collection_date.isoformat() if c.collection_date else None,
                    "linked_record_ids": links_by_collection.get(str(c.id), []),
                    # A private file this export had no key for is missing above. The viewer's
                    # doctor report then keeps the study's name out, as the server's does.
                    "files_left_out": c.files_left_out or c.id in partial,
                }
            )

        for p in lab_panels:
            try:
                content = decrypt_panel(cipher, p)
                results = []
                for lr in results_by_panel.get(p.id, []):
                    data = decrypt_result(cipher, lr)
                    # Export the RESOLVED flag, not the raw write-time one. The offline viewer has
                    # no server, so whatever we write here is what a reader sees forever — a stale
                    # `normal` on a REACTIVE serology would be baked into the archive.
                    # `resolve_flag` honours a flag recorded from the report; `flag_source` and
                    # `ref_source` ride along in the payload so import can tell the two apart.
                    results.append(
                        {
                            **data,
                            "id": str(lr.id),
                            "analyte": lr.analyte,
                            "flag": resolve_flag(data, lr.analyte).value,
                        }
                    )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            lab_panels_out.append(
                {
                    "id": str(p.id),
                    "member_id": str(p.member_id),
                    "document_id": str(p.document_id) if p.document_id else None,
                    "panel_type": p.panel_type,
                    "panel_name": content.panel_name,
                    "lab_name": content.lab_name,
                    "notes": content.notes,
                    "collected_on": p.collected_on.isoformat(),
                    "fasting": p.fasting,
                    "source": p.source.value,
                    # The archive is the user's OWN complete, re-importable copy, so a
                    # "keep private" panel RIDES it (only third-party egress filters it) —
                    # the flag travels so the choice survives a round-trip.
                    "exclude_from_processing": p.exclude_from_processing,
                    "results": results,
                }
            )

        # A row with no stored schedule (a pre-0156 backup restored) derives it the way
        # `list_supplements` does — from its reminder events' clock times, and a weekly item's
        # weekday from its first one — so the archive says what the live app shows.
        reminder_times_of: dict[uuid.UUID, list[str]] = {}
        first_event_day_of: dict[uuid.UUID, datetime.date] = {}
        for ev in sorted(events, key=lambda e: (e.scheduled_for, e.scheduled_time or "")):
            if ev.supplement_id is None or ev.status != EventStatus.scheduled:
                continue
            first_event_day_of.setdefault(ev.supplement_id, ev.scheduled_for)
            times = reminder_times_of.setdefault(ev.supplement_id, [])
            if _is_clock_time(ev.scheduled_time) and ev.scheduled_time not in times:
                times.append(ev.scheduled_time)

        supplement_payloads: dict[uuid.UUID, dict[str, Any]] = {}
        for sup in supplements:
            try:
                supplement_payloads[sup.id] = (
                    json.loads(
                        cipher.decrypt_str(
                            sup.payload_ciphertext, context=sup.aad_context("payload_ciphertext")
                        )
                    )
                    if sup.payload_ciphertext
                    else {}
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
        supplements = [sup for sup in supplements if sup.id in supplement_payloads]
        kept_sup_ids = {sup.id for sup in supplements}
        # Each tracked item's supply as of this export, exactly as the exporter's list would
        # show it now (same derivation and day basis). Import rebases on its `on_hand`, and the
        # offline viewer shows it as of the archive date, never as live.
        supply_of = await supply_snapshot(
            session,
            cipher,
            [(sup, supplement_payloads[sup.id]) for sup in supplements],
            now=now or datetime.datetime.now(tz=datetime.UTC),
            account_tz=(await principal_zone(session, principal)).key,
        )
        for sup in supplements:
            payload = supplement_payloads[sup.id]
            supply_out = supply_of.get(sup.id)
            schedule_out = effective_schedule(
                sup,
                reminder_times=reminder_times_of.get(sup.id, []),
                first_event_day=first_event_day_of.get(sup.id),
            )
            archived_events = []
            for ev in stock_events_by_sup.get(sup.id, []):
                try:
                    archived_events.append(_archived_stock_event(cipher, ev, payload))
                except PrivateSlotUnavailableError:
                    if cipher._dk_private is None:
                        continue
                    raise
            supplements_out.append(
                {
                    "id": str(sup.id),
                    "member_id": str(sup.member_id),
                    "kind": sup.kind,
                    "active": sup.active,
                    "frequency": sup.frequency,
                    # The schedule is the regimen's source of truth (Tier-0); `frequency` is
                    # only its coarse summary. The EFFECTIVE schedule, so a row stored before
                    # schedules existed still exports one. Its reminder events never ride the
                    # archive — the import re-creates them from this.
                    "schedule": schedule_out.model_dump(mode="json"),
                    "is_course": sup.is_course,
                    "started_on": sup.started_on.isoformat() if sup.started_on else None,
                    "ended_on": sup.ended_on.isoformat() if sup.ended_on else None,
                    "schedule_from": sup.schedule_from.isoformat() if sup.schedule_from else None,
                    # The full history the two columns above cannot hold: reactivating clears
                    # `ended_on`, so without these a stop-then-restart reads as one long span.
                    "spans": [
                        {
                            "started_on": sp.started_on.isoformat(),
                            "ended_on": sp.ended_on.isoformat() if sp.ended_on else None,
                            "ordinal": span_order[sp.id],
                            "creation_group": span_creation_group[sp.id],
                        }
                        for sp in spans_by_sup.get(sup.id, [])
                    ],
                    # Keep exports readable, but do not manufacture editable identity on import.
                    **({"period_order_ambiguous": True} if sup.id in ambiguous_periods else {}),
                    "name": payload.get("name", "Supplement"),
                    "brand": payload.get("brand"),
                    "dose": payload.get("dose"),
                    "dose_unit": payload.get("dose_unit"),
                    "form": payload.get("form"),
                    "timing": payload.get("timing"),
                    "intake_timing": payload.get("intake_timing"),
                    "with_food": bool(payload.get("with_food", False)),
                    "route": payload.get("route"),
                    "prescriber": payload.get("prescriber"),
                    "nutrients": payload.get("nutrients"),
                    "source_url": payload.get("source_url"),
                    "notes": payload.get("notes"),
                    # Structured identity (class, UNII code/display = Tier-1 payload).
                    "supplement_class": payload.get("supplement_class"),
                    "code_system": sup.code_system,
                    "unii_code": payload.get("unii_code"),
                    "unii_display": payload.get("unii_display"),
                    # "Keep private" rides the archive so a contraception/HRT med stays private on import.
                    "exclude_from_processing": sup.exclude_from_processing,
                    # Supply tracking: the settings and on-hand quantity as of this export (a
                    # SupplyOut, null when untracked), and the full ledger. Import restores the
                    # settings from the snapshot and rebases on its `on_hand`.
                    "supply": supply_out.model_dump(mode="json") if supply_out else None,
                    "stock_events": archived_events,
                }
            )
        for it in supplement_intakes:
            if it.supplement_id not in kept_sup_ids:
                continue
            # The dose taken when it differed from the regimen's (Tier-1); null = as usual.
            # Without it a re-imported dose counts as a usual one.
            try:
                dose = (
                    cipher.decrypt(
                        it.dose_ciphertext, context=it.aad_context("dose_ciphertext")
                    ).decode()
                    if it.dose_ciphertext
                    else None
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            supplement_intakes_out.append(
                {
                    "id": str(it.id),
                    "supplement_id": str(it.supplement_id),
                    "member_id": str(it.member_id),
                    "taken_on": it.taken_on.isoformat(),
                    "taken_at": it.taken_at.isoformat() if it.taken_at else None,
                    "status": it.status,
                    "source": it.source,
                    "dose": dose,
                }
            )

        # Journal and cycle days that don't open. The archive names each one it left out; a move
        # to another family must not lose one.
        unreadable_days: list[dict[str, Any]] = []
        moving = export_actor is not None and export_actor.export_mode == "transport"

        def needs_private_key() -> None:
            """A private day without the private key: damage in its header hides which key it is
            under, so it is handled like a private day that is whole."""
            if cipher._can_retry_private:
                raise vault_private_key_required_exception(family_id=family_id)

        def leave_out(
            dataset: str, member_id: uuid.UUID, day: datetime.date, reason: str, *, private: bool
        ) -> None:
            if moving:
                raise UnreadableDayError(reason)
            unreadable_days.append(
                {
                    "dataset": dataset,
                    "member_id": str(member_id),
                    "date": day.isoformat(),
                    "reason": reason,
                    "private": private,
                }
            )

        for cl in cycle_logs:
            try:
                payload = (
                    json.loads(
                        cipher.decrypt_str(
                            cl.payload_ciphertext, context=cl.aad_context("payload_ciphertext")
                        )
                    )
                    if cl.payload_ciphertext
                    else {}
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            except Exception as exc:
                reason = unreadable_reason(
                    cipher, cl.payload_ciphertext, exc, private=cl.exclude_from_processing
                )
                if reason is None:
                    raise
                if cl.exclude_from_processing and not cipher.has_private_key:
                    needs_private_key()
                    continue
                leave_out(
                    "cycle_logs",
                    cl.member_id,
                    cl.logged_on,
                    reason,
                    private=cl.exclude_from_processing,
                )
                continue
            cycle_logs_out.append(
                {
                    "id": str(cl.id),
                    "member_id": str(cl.member_id),
                    "logged_on": cl.logged_on.isoformat(),
                    "flow": payload.get("flow"),
                    "symptoms": payload.get("symptoms") or [],
                    "mood": payload.get("mood"),
                    "notes": payload.get("notes"),
                    "bbt": payload.get("bbt"),
                    "lh_test": payload.get("lh_test"),
                    "cervical_mucus": payload.get("cervical_mucus"),
                    "sexual_activity": payload.get("sexual_activity"),
                    "exclude_from_processing": cl.exclude_from_processing,
                }
            )

        for se in sleep_entries:
            payload = sleep_payload_for_read(decrypt_sleep(cipher, se))
            sleep_entries_out.append(
                {
                    "member_id": str(se.member_id),
                    "night_of": se.night_of.isoformat(),
                    "synced_night_of": se.synced_night_of.isoformat()
                    if se.synced_night_of
                    else None,
                    "in_bed_min": payload["in_bed_min"],
                    "source": se.source.value,
                    "source_app": se.source_app,
                    # One key list shared with the live write path (services/sleep.py) so a
                    # new night field can't be silently dropped from the archive; internal
                    # connector bookkeeping (vendor_sha256) stays out of the copy of record.
                    **{k: payload.get(k) for k in SLEEP_FIELDS if k not in SLEEP_INTERNAL_FIELDS},
                }
            )

        # Meal photos ride their entries' dataset as a relative PATH, not an id: archived
        # food rows carry no id at all (they are in _SYNTHETIC_ID_DATASETS), and the offline
        # viewer cannot fetch — it resolves files exactly like members.photo_path.
        meal_photo_paths: dict[uuid.UUID, str] = {}
        for mp in meal_photos:
            from app.services.meal_photo import ImageRejected, read_meal_photo

            try:
                meal_bytes = await read_meal_photo(session, mp, principal, audit=False)
            except ImageRejected:
                continue
            rel = z.write_path(f"meal-photos/{mp.member_id}/{mp.id}.jpg", meal_bytes)
            meal_photo_paths[mp.id] = rel
            n_meal_photos += 1

        for fe in food_entries:
            payload = decrypt_food(cipher, fe)
            nutrients = payload.get("nutrients") or {}
            food_entries_out.append(
                {
                    "member_id": str(fe.member_id),
                    "logged_on": fe.logged_on.isoformat(),
                    "meal": fe.meal.value,
                    "position": fe.position,
                    # How the numbers were arrived at — Tier-0, straight off the row.
                    "source": fe.source.value if hasattr(fe.source, "value") else str(fe.source),
                    "confidence": fe.confidence,
                    "meal_photo_path": meal_photo_paths.get(fe.meal_photo_id)
                    if fe.meal_photo_id
                    else None,
                    "name": payload.get("name", "Food"),
                    "brand": payload.get("brand"),
                    "quantity": payload.get("quantity", 1),
                    "serving_unit": payload.get("serving_unit", "serving"),
                    # Already scaled to the eaten amount, so a day totals by plain sum.
                    # A key absent from the stored payload (an entry written before the
                    # micronutrients joined NUTRIENTS) exports as 0, never null — the diary
                    # read path types every nutrient as a float, so a null would 500 the
                    # whole GET /food-entries response after a round trip.
                    "nutrients": {k: nutrients.get(k, 0) for k in NUTRIENTS},
                }
            )

        kept_pregnancy_ids: set[uuid.UUID] = set()
        for pg in pregnancies:
            try:
                pg_notes = (
                    cipher.decrypt_str(
                        pg.notes_ciphertext, context=pg.aad_context("notes_ciphertext")
                    )
                    if pg.notes_ciphertext
                    else None
                )
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            kept_pregnancy_ids.add(pg.id)
            pregnancies_out.append(
                {
                    "id": str(pg.id),  # so the logs below can reference it on import
                    "member_id": str(pg.member_id),
                    "due_date": pg.due_date.isoformat() if pg.due_date else None,
                    "last_period_date": (
                        pg.last_period_date.isoformat() if pg.last_period_date else None
                    ),
                    "started_on": pg.started_on.isoformat(),
                    "active": pg.active,
                    "ended_on": pg.ended_on.isoformat() if pg.ended_on else None,
                    "exclude_from_processing": pg.exclude_from_processing,
                    "notes": pg_notes,
                }
            )

        for pl in pregnancy_logs:
            if pl.pregnancy_id not in kept_pregnancy_ids:
                continue
            try:
                payload = decrypt_log(cipher, pl)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            pregnancy_logs_out.append(
                {
                    "member_id": str(pl.member_id),
                    "pregnancy_id": str(pl.pregnancy_id),
                    "kind": pl.kind,
                    "started_at": pl.started_at.isoformat(),
                    "ended_at": pl.ended_at.isoformat() if pl.ended_at else None,
                    **{k: payload.get(k) for k in PREGNANCY_LOG_FIELDS},
                }
            )

        for im in immunizations:
            payload = decrypt_immunization(cipher, im)
            immunizations_out.append(
                {
                    "member_id": str(im.member_id),
                    "vaccine_code": im.vaccine_code,
                    "dose_number": im.dose_number,
                    "given_on": im.given_on.isoformat() if im.given_on else None,
                    **{k: payload.get(k) for k in IMMUNIZATION_FIELDS},
                }
            )

        for je in journal_entries:
            try:
                payload = decrypt_journal(cipher, je)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            except Exception as exc:
                reason = unreadable_reason(cipher, je.payload_ciphertext, exc)
                if reason is None:
                    raise
                if not cipher.has_private_key:
                    needs_private_key()
                    continue
                leave_out("journal_entries", je.member_id, je.entry_date, reason, private=True)
                continue
            je_row: dict[str, Any] = {
                # Sealed words are bound to it, so their author's device needs it to open them.
                "id": str(je.id),
                "member_id": str(je.member_id),
                "entry_date": je.entry_date.isoformat(),
                "text": payload.get("text", ""),
                "mood": payload.get("mood"),
                "tags": payload.get("tags") or [],
                # Linked conditions (remapped to fresh record ids on import).
                "record_ids": payload.get("record_ids") or [],
            }
            if payload.get("encrypted_text"):
                je_row["encrypted_text"] = payload["encrypted_text"]
                if payload.get("author_user_id"):
                    je_row["author_user_id"] = payload["author_user_id"]
            journal_entries_out.append(je_row)

        # DIY hub layouts — real rows only; virtual template hubs are re-derived on import.
        hubs_out = []
        for h in hubs:
            try:
                hubs_out.append(hub_archive_row(cipher, h))
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
        # The offline viewer's hubs: every VISIBLE hub (virtual included) resolved at five
        # windows, anchored now, in the exporter's timezone. Derived like
        # measurements_daily — shards only, never data/.
        hub_data_out = await build_hub_data(
            session,
            cipher,
            family_id,
            [m.id for m in members],
            principal,
            now=now,
            tz=await principal_zone(session, principal),
            display=await principal_display_prefs(session, principal),
        )
        # The resolved measurement policies (app + report scopes) for the offline viewer,
        # resolved inside this same boundary — never by the viewer.
        measurement_metadata = await measurement_policy_snapshots(
            session,
            family_id=family_id,
            member_ids=[m.id for m in members],
            cipher=cipher,
            now=now or datetime.datetime.now(tz=datetime.UTC),
            tz=await principal_zone(session, principal),
        )

        for sh in social_histories:
            payload = json.loads(
                cipher.decrypt_str(
                    sh.payload_ciphertext, context=sh.aad_context("payload_ciphertext")
                )
            )
            social_histories_out.append(
                {
                    "member_id": str(sh.member_id),
                    **{k: payload.get(k) for k in SOCIAL_HISTORY_FIELDS},
                }
            )

        # Workouts: decrypt session title/notes, each exercise name/note, each set's numbers.
        # catalog_item_id is unit-local so it's dropped (the exercise name carries identity).
        from app.services.exercise import _INTERNAL_SESSION_KEYS, _SESSION_PAYLOAD_KEYS

        for w in workout_sessions:
            meta = (
                json.loads(
                    cipher.decrypt_str(
                        w.payload_ciphertext, context=w.aad_context("payload_ciphertext")
                    )
                )
                if w.payload_ciphertext
                else {}
            )
            ex_list: list[dict[str, Any]] = []
            for we in ex_by_session.get(w.id, []):
                ep = (
                    json.loads(
                        cipher.decrypt_str(
                            we.payload_ciphertext, context=we.aad_context("payload_ciphertext")
                        )
                    )
                    if we.payload_ciphertext
                    else {}
                )
                sets_list: list[dict[str, Any]] = []
                for st in sets_by_ex.get(we.id, []):
                    sp = (
                        json.loads(
                            cipher.decrypt_str(
                                st.payload_ciphertext, context=st.aad_context("payload_ciphertext")
                            )
                        )
                        if st.payload_ciphertext
                        else {}
                    )
                    sets_list.append(
                        {
                            "set_type": st.set_type,
                            "completed": st.completed,
                            **{
                                k: sp.get(k)
                                for k in (
                                    "weight",
                                    "reps",
                                    "distance_m",
                                    "duration_seconds",
                                    "rpe",
                                    "rir",
                                    "note",
                                )
                            },
                        }
                    )
                ex_list.append(
                    {
                        "name": ep.get("name", "Exercise"),
                        "measurement_type": we.measurement_type,
                        "superset_group": we.superset_group,
                        "rest_seconds": we.rest_seconds,
                        "note": ep.get("note"),
                        "sets": sets_list,
                    }
                )
            route_points = None
            rct = route_ct_by_id.get(w.id)
            if rct:
                route_points = json.loads(
                    decompress_blob(
                        cipher.decrypt(rct, context=w.route_aad_context("route_ciphertext"))
                    ).decode()
                ).get("points")
            workouts_out.append(
                {
                    "id": str(w.id),
                    "member_id": str(w.member_id),
                    "performed_on": w.performed_on.isoformat(),
                    "activity_type": w.activity_type,
                    "status": w.status,
                    "started_at": w.started_at.isoformat() if w.started_at else None,
                    "ended_at": w.ended_at.isoformat() if w.ended_at else None,
                    "source": w.source,
                    "source_app": w.source_app,
                    "external_id": w.external_id,
                    # One key list shared with the live write path so a new session
                    # payload key can't be silently dropped from the archive; internal
                    # connector bookkeeping (vendor_sha256) stays out of the copy of record.
                    **{
                        k: meta.get(k)
                        for k in _SESSION_PAYLOAD_KEYS
                        if k not in _INTERNAL_SESSION_KEYS
                    },
                    "exercises": ex_list,
                    "has_route": w.has_route,
                    "total_distance_m": w.total_distance_m,
                    "elevation_gain_m": w.elevation_gain_m,
                    "elevation_loss_m": w.elevation_loss_m,
                    "moving_seconds": w.moving_seconds,
                    "break_count": w.break_count,
                    "route": route_points,
                }
            )

        # Health-history intake submissions (Tier-1 answers decrypted; the review status +
        # provenance are Tier-0). Carried, not skipped: move-out rides this archive, so a
        # member-scoped domain it drops is permanent data loss under a purging retention mode.
        for sub in intake_submissions:
            intake_submissions_out.append(
                {
                    "member_id": str(sub.member_id),
                    "status": sub.status,
                    "source": sub.source,
                    "applied_at": sub.applied_at.isoformat() if sub.applied_at else None,
                    "answers": decrypt_answers(cipher, sub),
                }
            )

    # A dropped link must not remove the protection it supplied. Inspect only source
    # ids/privacy flags, never another person's omitted medical content. Documents
    # without bytes will not import; supplement links are not carried on events.
    original_events = {str(ev.id): ev for ev in events}
    exported_member_ids = {m["id"] for m in members_out}
    archive_paths = set(z.namelist())
    for model, key, carried_ids in (
        (
            MedicalRecord,
            "record_id",
            {r["id"] for r in records_out if r["member_id"] in exported_member_ids},
        ),
        (
            Document,
            "document_id",
            {
                d["id"]
                for d in documents_out
                if d["member_id"] in exported_member_ids and d["file_path"] in archive_paths
            },
        ),
        (Supplement, "supplement_id", set()),
        (
            TreatmentCycle,
            "treatment_cycle_id",
            {
                tc["id"]
                for tc in treatment_cycles_out
                if tc["member_id"] in exported_member_ids and tc["regimen"]
            },
        ),
    ):
        if not any(getattr(original_events[row["id"]], key) for row in events_out):
            continue
        public_ids = {
            str(source_id)
            for source_id in await session.scalars(
                select(model.id).where(
                    model.family_id == family_id,
                    model.exclude_from_processing.is_(False),
                    model.id.in_(
                        _scope(
                            select(getattr(CalendarEvent, key)).where(
                                CalendarEvent.family_id == family_id
                            ),
                            CalendarEvent.member_id,
                        )
                    ),
                )
            )
        }
        for row in events_out:
            source_id = getattr(original_events[row["id"]], key)
            if source_id and str(source_id) not in carried_ids and str(source_id) not in public_ids:
                row["exclude_from_processing"] = True

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.data_export,
        family_id=family_id,
        reason=(
            f"portable archive: {len(records_out)} records, {len(z.readings)} measurements, "
            f"{len(documents_out)} documents, {n_photos} photos"
        ),
    )

    data = {
        "format": ARCHIVE_FORMAT,
        "family": {"id": str(family.id), "name": family.name},
        "members": members_out,
        "relationships": [
            {
                "from_member_id": str(rel.from_member_id),
                "to_member_id": str(rel.to_member_id),
                "relation_type": rel.relation_type.value,
                "note": rel.note,
                "half": rel.half,
                "biological": rel.biological,
            }
            for rel in relationships
        ],
        "records": records_out,
        "measurements": z.readings,
        "metric_ranges": [
            {
                "member_id": str(mr.member_id),
                "metric_type": mr.metric_type.value,
                "custom_metric": mr.custom_metric,
                "unit": mr.unit,
                "low": mr.low,
                "high": mr.high,
                "target": mr.target,
                "value2_low": mr.value2_low,
                "value2_high": mr.value2_high,
                "favorite": mr.favorite,
            }
            for mr in metric_ranges
        ],
        "cycle_preferences": [
            {
                "member_id": str(cp.member_id),
                "expected_cycle_length": cp.expected_cycle_length,
                "expected_period_length": cp.expected_period_length,
                "suppresses_ovulation": cp.suppresses_ovulation,
            }
            for cp in cycle_preferences
        ],
        "doses": doses_out,
        "episodes": episodes_out,
        "care_providers": care_providers_out,
        "insurance_policies": insurance_out,
        "insurance_claims": insurance_claims_out,
        "medical_expenses": medical_expenses_out,
        "newborn_logs": newborn_logs_out,
        "genetic_variants": genetic_variants_out,
        "treatment_cycles": treatment_cycles_out,
        "annotations": annotations_out,
        "assessments": assessments_out,
        "daily_checkins": checkins_out,
        "stand_tests": stand_tests_out,
        "events": events_out,
        "documents": documents_out,
        "collections": collections_out,
        "lab_panels": lab_panels_out,
        "record_explanations": explanations_out,
        "supplements": supplements_out,
        "supplement_intakes": supplement_intakes_out,
        "cycle_logs": cycle_logs_out,
        "workouts": workouts_out,
        "workout_routines": [
            {
                "id": str(r.id),
                "member_id": str(r.member_id) if r.member_id else None,
                "name": r.name,
                "activity_type": r.activity_type,
                "notes": r.notes,
                "exercises": r.exercises or [],
                "shared": r.shared,
            }
            for r in routines
        ],
        "workout_plans": [
            {
                "id": str(p.id),
                "member_id": str(p.member_id) if p.member_id else None,
                "name": p.name,
                "notes": p.notes,
                "days": p.days or [],
            }
            for p in plans
        ],
        "sleep_entries": sleep_entries_out,
        "food_entries": food_entries_out,
        "nutrition_goals": [
            {
                "member_id": str(ng.member_id),
                "calorie_target": ng.calorie_target,
                "protein_g": ng.protein_g,
                "carbs_g": ng.carbs_g,
                "fat_g": ng.fat_g,
                "water_target_ml": ng.water_target_ml,
                "dri_preset": ng.dri_preset,
                "nutrient_targets": ng.nutrient_targets or {},
                "meals": ng.meals,
            }
            for ng in nutrition_goals
        ],
        "meal_presets": [
            {
                "member_id": str(mp.member_id) if mp.member_id else None,
                "name": mp.name,
                "meal": mp.meal.value,
                "items": mp.items,
                "nutrients": mp.nutrients or {},
            }
            for mp in meal_presets
        ],
        "pregnancies": pregnancies_out,
        "pregnancy_logs": pregnancy_logs_out,
        "immunizations": immunizations_out,
        "journal_entries": journal_entries_out,
        "hubs": hubs_out,
        HUB_DATA_KEY: hub_data_out,
        "social_histories": social_histories_out,
        "intake_submissions": intake_submissions_out,
        "weight_goals": [
            {
                "member_id": str(wg.member_id),
                "target_value": wg.target_value,
                "unit": wg.unit,
                "start_value": wg.start_value,
                "start_date": wg.start_date.isoformat() if wg.start_date else None,
                "target_date": wg.target_date.isoformat() if wg.target_date else None,
                "active": wg.active,
            }
            for wg in weight_goals
        ],
        "workout_goals": [
            {
                "member_id": str(wg.member_id),
                "weekly_sessions_target": wg.weekly_sessions_target,
                "weekly_active_minutes_target": wg.weekly_active_minutes_target,
                "weekly_sets_target": wg.weekly_sets_target,
                "weekly_distance_m_target": wg.weekly_distance_m_target,
                "max_hr_override": wg.max_hr_override,
                "resting_hr": wg.resting_hr,
            }
            for wg in workout_goals
        ],
    }
    return (
        data,
        n_photos,
        previews,
        n_meal_photos,
        dataset_omissions,
        measurement_metadata,
        unreadable_days,
    )


@dataclass(frozen=True)
class ArchiveReaderProof:
    user_id: uuid.UUID
    token_version: int
    device_id: uuid.UUID | None = None


async def _check_archive_reader(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    proof: ArchiveReaderProof | None,
) -> ArchiveReaderProof | None:
    from fastapi import HTTPException

    from app.models.device import UserDevice
    from app.models.family import Membership
    from app.models.user import User

    if principal.actor_type != ActorType.user:
        if proof is not None:
            raise PermissionError("archive reader proof requires a user principal")
        return None
    user_id = uuid.UUID(principal.actor_id)
    user = await session.get(User, user_id, populate_existing=True)
    if (
        user is None
        or not user.is_active
        or proof is not None
        and (proof.user_id != user_id or proof.token_version != user.token_version)
    ):
        raise HTTPException(401, "session expired, please sign in again")
    proof = proof or ArchiveReaderProof(user_id, user.token_version)
    if proof.device_id is not None:
        device = await session.get(UserDevice, proof.device_id, populate_existing=True)
        if device is None or device.user_id != user_id or device.revoked_at is not None:
            raise HTTPException(401, "session expired, please sign in again")
    if (
        await session.scalar(
            select(Membership.id).where(
                Membership.family_id == family_id,
                Membership.user_id == user_id,
            )
        )
        is None
    ):
        raise HTTPException(404, "feature not available")
    return proof


def _archive_actor(
    principal: Principal, actor: PolicyActor | None, member_ids: set[uuid.UUID] | None
) -> PolicyActor:
    from fastapi import HTTPException

    if principal.actor_type == ActorType.user:
        patient = PolicyActor(uuid.UUID(principal.actor_id))
        if actor is not None and actor != patient:
            raise HTTPException(404, "feature not available")
        return patient
    actor = actor or PolicyActor(None)
    if actor.export_mode == "transport" and (
        not actor.member_ids or member_ids != set(actor.member_ids)
    ):
        raise HTTPException(404, "feature not available")
    return actor


async def build_portable_archive(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    now: datetime.datetime | None = None,
    member_ids: set[uuid.UUID] | None = None,
    viewer_context: dict[str, Any] | None = None,
    include_pending: bool = False,
    reader_proof: ArchiveReaderProof | None = None,
    export_actor: PolicyActor | None = None,
    build_slot: ZipBuildSlot | None = None,
) -> tuple[IO[bytes], str]:
    """Build the browsable, re-importable ZIP into a spooled temp file (spills to
    disk past ~16 MB — the archive is never held whole in RAM). Returns
    ``(file_like_positioned_at_0, filename)``; the caller owns closing it.

    The whole build holds one ZIP build slot: ``build_slot`` when the caller
    already reserved one for this family, else one reserved here, after the policy checks
    and before any decryption, so the CLI and move-out cannot skip admission.

    ``member_ids`` (optional) limits the export to those people and their own data —
    a single person's slice, for a generational move-out. ``None`` (default) exports
    the whole unit.

    ``viewer_context`` (optional) is the requesting user's feature-toggle snapshot
    (``app/services/viewer_context.py``), carried on the manifest verbatim for the
    offline viewer to gate rendering with. ``None`` for the CLI, a move-out transport,
    or any caller with no signed-in requester — the viewer then shows everything.

    ``include_pending`` is for the move-out transport ONLY: pending and legacy unscanned files ride
    with its bytes, because that archive never leaves the server and its import re-stores the
    copy pending. Every other archive carries bytes only for servable files."""
    if session.new or session.dirty or session.deleted or session.info.get("family_crypto_locks"):
        raise RuntimeError("prepare portable export before write locks or mutations")
    export_actor = _archive_actor(principal, export_actor, member_ids)
    reader_proof = await _check_archive_reader(session, family_id, principal, reader_proof)
    await require_target_policy(
        session, export_actor, family_id, None, PolicyAction("export", "archive")
    )
    now = now or datetime.datetime.now(tz=datetime.UTC)
    created_at = now.isoformat()
    # Only a CLI/operator archive borrows the owner's format; a move-out transport carries none.
    display_format = (
        await _owner_display_format(session, family_id)
        if viewer_context is None and export_actor.export_mode == "operator"
        else None
    )
    # Before anything is decrypted: a missing viewer bundle is a build mistake, and finding
    # it out after opening the crypto boundary would waste a full decrypt pass.
    assets = load_viewer_assets()

    from app.models.record_explanation import RecordExplanation
    from app.services.record_explanations.generation import resolve_generation_identity
    from app.services.record_explanations.lifecycle import provider_snapshot

    # A trusted caller can already hold move-out/graduation locks. Never commit their
    # transaction. This sole source-free HTTP check precedes every cipher/export lock.
    candidates = select(RecordExplanation.id).where(
        RecordExplanation.family_id == family_id, RecordExplanation.state == "ready"
    )
    if member_ids is not None:
        candidates = candidates.where(RecordExplanation.member_id.in_(member_ids))
    identity = None
    provider = None
    if await session.scalar(candidates.limit(1)) is not None:
        provider = await provider_snapshot(session)
        await session.commit()
        identity = await resolve_generation_identity(provider)
        if await provider_snapshot(session) != provider:
            identity = None

    from fastapi import HTTPException

    from app.export.revision import source_revision

    await session.commit()
    async with build_entrance(session, family_id, build_slot) as slot:
        writer = AsyncZipWriter(
            slot, spool=tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_CAP)
        )
        staged = _PreparedArchiveFiles()
        try:
            async with side_session(session) as reading:
                await acquire_family_crypto_lock(reading, family_id, blocking=True)
                # A keyed read folds pending one-way batches, rewriting rows: before the fence.
                await fold_pending_batches_for_read(
                    reading, family_id, principal, reason="portable archive export"
                )
                revision = await source_revision(reading, family_id)
                await _check_archive_reader(reading, family_id, principal, reader_proof)
                (
                    data,
                    n_photos,
                    previews,
                    n_meal_photos,
                    dataset_omissions,
                    measurement_metadata,
                    unreadable_days,
                ) = await _collect(
                    reading,
                    family_id,
                    principal,
                    staged,
                    member_ids,
                    identity,
                    provider,
                    include_pending,
                    now=now,
                    export_actor=export_actor,
                )
                await reading.commit()
            # One writer and one name namespace for every member of this archive.
            z = writer
            await _PreparedArchiveFiles.emit(staged, z, previews, family_id=family_id)
            manifest = _build_manifest(
                data,
                n_photos,
                created_at,
                assets,
                n_meal_photos,
                dataset_omissions=dataset_omissions,
                measurement_metadata=measurement_metadata,
                unreadable_days=unreadable_days,
            )
            # Operational bindings are never part of an offline archive.
            viewer_context = (
                {
                    k: v
                    for k, v in viewer_context.items()
                    if k not in {"_authorization", "_file_policy_version"}
                }
                if viewer_context is not None
                else None
            )
            manifest["viewer_context"] = viewer_context
            if display_format is not None:
                manifest["display_format"] = display_format
            await z.write_path("manifest.json", json.dumps(manifest, indent=2))
            await z.write_path("README.md", _render_readme(manifest))
            await z.write_path("index.html", render_index_html(assets, data["family"]["name"]))
            # Structured data, one file per resource.
            await z.write_path("data/family.json", json.dumps(data["family"], indent=2))
            for key in _DATA_KEYS:
                if key == "measurements":
                    await z.write_stream(_READINGS_MEMBER, staged.readings.json())
                    continue
                await z.write_path(
                    f"data/{key}.json",
                    json.dumps(data[key], indent=2),
                    # The author's device puts their words into these files before it saves the
                    # archive (TWINS.md, "Journal words"), so they are written uncompressed.
                    stored=key == "journal_entries",
                )
            await z.write_path(
                "fhir/bundle.json",
                json.dumps(
                    fhir.to_bundle(
                        {
                            "family": data["family"],
                            "members": data["members"],
                            "records": data["records"],
                        }
                    ),
                    indent=2,
                ),
            )
            # The offline viewer app + this archive's data shards. Written after the
            # canonical data/ files, so the browsable layer can never be mistaken for
            # the record of truth.
            for path, payload in iter_viewer_payload(
                manifest, data, viewer_context, previews, assets
            ):
                await z.write_path(
                    path, payload, stored=path.startswith("viewer/data/journal_entries-")
                )
            spool = await writer.finish()
            async with side_session(session) as checking:
                await acquire_family_crypto_lock(checking, family_id, blocking=True)
                # Membership is also part of the revision: report lost authority before
                # a generic source change so clients can request a newly filtered archive.
                await _check_archive_reader(checking, family_id, principal, reader_proof)
                await require_target_policy(
                    checking, export_actor, family_id, None, PolicyAction("export", "archive")
                )
                if (
                    "intake_submissions" not in dataset_omissions
                    and not (
                        await evaluate_target_policy(
                            checking,
                            export_actor,
                            family_id,
                            None,
                            PolicyAction("export", "intake_submissions"),
                        )
                    ).allowed
                ):
                    raise HTTPException(409, "export_authority_changed")
                if await source_revision(checking, family_id) != revision:
                    raise HTTPException(
                        409, "The record changed while preparing the archive. Please try again."
                    )
            # A lost family lease withholds the artifact.
            await slot.confirm()
        except BaseException:
            await writer.abort()
            raise
        finally:
            staged.close()

        slug = _slug(data["family"]["name"], "family")
        date = created_at[:10]
        return spool, f"dossiermd-archive-{slug}-{date}.zip"


_DATA_KEYS = (
    "record_explanations",
    "members",
    "relationships",
    "records",
    "measurements",
    "metric_ranges",
    "cycle_preferences",
    "doses",
    "episodes",
    "care_providers",
    "insurance_policies",
    "insurance_claims",
    "medical_expenses",
    "newborn_logs",
    "genetic_variants",
    "treatment_cycles",
    "annotations",
    "assessments",
    "daily_checkins",
    "stand_tests",
    "events",
    "documents",
    "collections",
    "lab_panels",
    "supplements",
    "supplement_intakes",
    "cycle_logs",
    "workouts",
    "workout_routines",
    "workout_plans",
    "sleep_entries",
    "food_entries",
    "nutrition_goals",
    "meal_presets",
    "pregnancies",
    "pregnancy_logs",
    "immunizations",
    "journal_entries",
    "social_histories",
    "intake_submissions",
    "weight_goals",
    "workout_goals",
    "hubs",
)


# Which ``_DATA_KEYS`` file each covered table's rows land under. Several tables share a
# key (chunked readings explode into ``measurements``; child/link tables ride their parent's
# objects), which is exactly why this is declared rather than inferred.
ARCHIVE_TABLES: dict[str, str] = {
    "record_explanations": "record_explanations",
    "record_explanation_sources": "record_explanations",  # ordered links nested in envelope
    "family_members": "members",
    "member_relationships": "relationships",
    "medical_records": "records",
    "measurements": "measurements",
    "measurement_chunks": "measurements",  # exploded into plain readings on export
    "metric_ranges": "metric_ranges",
    "cycle_preferences": "cycle_preferences",
    "dose_logs": "doses",
    "episodes": "episodes",
    "care_providers": "care_providers",
    "care_provider_record_links": "care_providers",  # each provider's `record_ids`
    "insurance_policies": "insurance_policies",
    "insurance_claims": "insurance_claims",
    "medical_expenses": "medical_expenses",
    "newborn_logs": "newborn_logs",
    "genetic_variants": "genetic_variants",
    "treatment_cycles": "treatment_cycles",
    "measurement_annotations": "annotations",
    "assessments": "assessments",
    "daily_checkins": "daily_checkins",
    "stand_tests": "stand_tests",
    "calendar_events": "events",
    "documents": "documents",
    "record_document_links": "documents",  # `linked_record_ids` on documents AND collections
    "document_collections": "collections",
    "lab_panels": "lab_panels",
    "lab_results": "lab_panels",  # nested under their panel's `results`
    "supplements": "supplements",
    "supplement_intakes": "supplement_intakes",
    "supplement_spans": "supplements",  # nested under their supplement's `spans`
    "supplement_stock_events": "supplements",  # nested under their supplement's `stock_events`
    "cycle_logs": "cycle_logs",
    "workout_sessions": "workouts",
    "workout_exercises": "workouts",  # nested under their session's `exercises`
    "workout_sets": "workouts",  # nested under their exercise's `sets`
    "workout_routines": "workout_routines",
    "workout_plans": "workout_plans",
    "sleep_entries": "sleep_entries",
    "food_entries": "food_entries",
    "meal_photos": "food_entries",  # the photo rides its entries' file as a path
    "nutrition_goals": "nutrition_goals",
    "meal_presets": "meal_presets",
    "pregnancies": "pregnancies",
    "pregnancy_logs": "pregnancy_logs",
    "immunizations": "immunizations",
    "journal_entries": "journal_entries",
    "social_histories": "social_histories",
    "intake_submissions": "intake_submissions",
    "weight_goals": "weight_goals",
    "workout_goals": "workout_goals",
    "hubs": "hubs",
}


# Tables deliberately NOT carried by the portable archive, each with the reason. This
# includes selected instance-local operational tables as well as family-scoped tables.
# The coverage test (tests/test_portable.py) walks the model registry and fails when a
# family-scoped model is neither in ARCHIVE_TABLES nor here — so a new health domain can't
# silently fall out of the user's own "take my data with me" export. (Sibling guard to
# BACKUP_EXCLUDED_TABLES in app/backup/archive.py, which is about disaster recovery; the
# archive is deliberately narrower — it carries user DATA, not instance-local plumbing.)
ARCHIVE_EXCLUDED_TABLES: dict[str, str] = {
    "reminder_work_cursors": (
        "Recreated reminder-scheduling scan cursor; installation-local, never "
        "patient record or portable authority. A restore starts from NULL cursors."
    ),
    "integration_dedup_ledger": (
        "Transient HMAC deduplication cache for cloud wearable overlap windows; rebuilt "
        "automatically on sync and holds no health content."
    ),
    "auth_sessions": "Account authentication state; never restored or exported with family health data.",
    "refresh_credentials": "Account authentication state; never restored or exported with family health data.",
    "browser_auth_contexts": "Account authentication state; never restored or exported with family health data.",
    "totp_used_steps": "Account authentication state; never restored or exported with family health data.",
    # The operator realm is installation authority, never patient data.
    "admin_users": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_webauthn_credentials": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_enrollment_capabilities": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_webauthn_challenges": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_session_assurance": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_step_up_receipts": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "admin_security_notices": "Operator console identities, factors and sessions; never restored or exported with family health data.",
    "secops_events": "Operator security telemetry; never restored or exported with family health data.",
    "secops_alerts": "Operator security telemetry; never restored or exported with family health data.",
    "secops_mutes": "Operator security telemetry; never restored or exported with family health data.",
    "secops_blocks": "Operator security telemetry; never restored or exported with family health data.",
    "secops_unwrap_hourly": "Operator security telemetry; never restored or exported with family health data.",
    "auth_security_notices": "Account authentication state; never restored or exported with family health data.",
    "account_rescue_links": "Account authentication state; never restored or exported with family health data.",
    "email_outbox": "Account authentication state; never restored or exported with family health data.",
    "password_reset_holds": "Account authentication state; never restored or exported with family health data.",
    "password_reset_authorities": "Account authentication state; never restored or exported with family health data.",
    "sse_tickets": "Account authentication state; never restored or exported with family health data.",
    "person_creation_daily": "Per-login daily new-person counters; abuse metadata, never portable",
    "clinical_data_repair_state": "instance-local repair checkpoints; imported families rediscover work",
    "connection_codes": "transient connection discovery authority; never exported/restored; create a new code after restore",
    "users": "Account authentication state; never restored or exported with family health data.",
    "user_devices": "Account authentication state; never restored or exported with family health data.",
    "instance_settings": "installation settings; never portable patient authority",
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
    "family_keys": "the archive is decrypted by construction; it carries no key material",
    "family_member_keys": "the archive is decrypted by construction; it carries no key material",
    "vault_batches": "Envelope v3 KEM batch encapsulations; the archive is decrypted by construction",
    "memberships": "login links; user accounts aren't part of a portable data export",
    "invitations": "transient tokens tied to user accounts",
    "claim_grants": (
        "Claim permission is live account authority, not a medical record; "
        "the offline viewer has no accounts or writes."
    ),
    "audit_logs": "append-only operational log, not user data",
    "export_jobs": "transient async export/import job state + TTL'd artifacts, not user data",
    "family_key_changes": "the state of one background key change; holds no user data",
    "ai_jobs": "transient durable-queue state for background AI work, not user data",
    "notifications": "derived reminder state; regenerated from events",
    "record_chunks": "RAG index; rebuilt by reindex",
    "document_chunks": "RAG index; rebuilt by reindex",
    "measurement_daily_rollups": "derived per-day aggregate cache; rebuilt by backfill_rollups",
    "measurement_rollup_state": "bookkeeping for the derived rollup cache; reset on import",
    "health_data_sources": "instance-local device/connector registry; re-linked per install",
    "integrations": "instance-local connector credentials + sync state; re-connected per install",
    "connector_deletions": (
        "instance-local connector sync state: which synced nights/workouts not to pull again"
    ),
    "sharing_policies": "cross-unit sharing config; a connection can't follow the data",
    "document_share_links": "capability tokens; deliberately never exported",
    "profile_share_links": "capability tokens; deliberately never exported",
    "intake_submit_receipts": "Operational capability-submit receipts; links and replay authority never survive backup/portable restore.",
    "intake_links": "capability tokens; deliberately never exported",
    "break_glass_grants": "tied to user accounts and share links",
    "break_glass_requests": "tied to user accounts and share links",
    "assistant_threads": "author-private conversational cache; deliberately never exported",
    "assistant_messages": "author-private messages follow excluded conversational cache",
    "assistant_thread_subjects": "operational subject evidence follows excluded conversational cache",
    "assistant_thread_sources": "operational source evidence follows excluded conversational cache",
    "report_templates": "saved report definitions; convenience config, re-creatable",
    "report_schedules": "email cadences referencing templates; minted links excluded too",
    # Device-sealed outward copies (ADR-0061): ciphertext the server can't open, bound to
    # links, runs and grants that are themselves excluded; a restore rebuilds none of them.
    "outward_blobs": "sealed outward copies; follow their excluded links, runs and grants",
    "outward_sources": "Tier-0 manifest of an excluded sealed copy",
    "report_schedule_runs": "a schedule's prepared or sent run; follows its excluded link",
    "emergency_snapshots": "pointer to an excluded sealed emergency copy",
    "food_catalog_items": "custom food rows; each diary entry carries its own name + nutrients",
    "supplement_catalog_items": "custom quick-add rows; each regimen row carries its own identity",
    "exercise_catalog_items": "custom exercise rows; each logged exercise carries its own name",
    "personal_access_tokens": "developer API credentials; capability tokens, never exported",
    # The patient AI-assistant connector: bearer credentials and their bookkeeping.
    "mcp_clients": "AI assistant OAuth client registrations, the issuers of connector credentials; never exported",
    "mcp_grants": "AI assistant connector credential grants; never exported",
    "mcp_tokens": "AI assistant connector credentials; capability tokens, never exported",
    "inbound_addresses": "personal forwarding addresses and processor consent receipts; operational authority, never exported",
    "inbound_messages": (
        "transient Email-in staging; raw mail is purged on filing or expiry, and filed items "
        "ride the archive as documents, collections and events"
    ),
    "archive_imports": "operational dedup fingerprints of imported archives, not health data",
    "import_runs": (
        "instance-local record of file imports into this install; the readings themselves "
        "ride the archive"
    ),
}
# Tables of the extensions named in DM_EXTENSIONS (app/extensions.py).
ARCHIVE_EXCLUDED_TABLES.update(extension_archive_excluded(ARCHIVE_EXCLUDED_TABLES))


async def _owner_display_format(
    session: AsyncSession, family_id: uuid.UUID
) -> dict[str, str | None] | None:
    """The family owner's country, zone and date/time styles, for an archive with no exporting user.

    A CLI or operator archive carries no ``viewer_context``, so its viewer would otherwise
    format dates in the reader's browser locale (US dates for a UK account). Tier-0 account
    settings only; ``None`` when the family has no owner login."""
    from app.models.family import Membership, Role
    from app.models.user import User

    row = (
        await session.execute(
            select(User.country, User.timezone, User.date_style, User.time_style)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family_id, Membership.role == Role.owner)
            .order_by(User.id)
            .limit(1)
        )
    ).first()
    return None if row is None else dict(row._mapping)


def _build_manifest(
    data: dict[str, Any],
    n_photos: int,
    created_at: str,
    assets: ViewerAssets,
    n_meal_photos: int = 0,
    *,
    dataset_omissions: dict[str, str],
    measurement_metadata: dict[str, Any] | None = None,
    unreadable_days: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    names = {m["id"]: m["display_name"] for m in data.get("members", [])}
    return (measurement_metadata or {}) | {
        "format": ARCHIVE_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "measurement_units": measurement_registry_descriptor(),
        # The PUBLIC NIH/FNB upper-limit reference this archive was written with, frozen
        # for every export (CLI/operator too, independent of viewer_context). The viewer compares
        # with these rows and never substitutes a newer bundled dataset. No person data here.
        "nutrient_reference": {
            "version": UPPER_LIMIT_VERSION,
            "references": [dict(row) for row in NUTRIENT_UPPER_LIMITS],
        },
        "dataset_omissions": dataset_omissions,
        # The journal and cycle days this archive could not include, because their stored entry
        # doesn't open.
        "unreadable_days": [
            d | {"person": names.get(d["member_id"], "")} for d in unreadable_days or []
        ],
        "event_source_privacy": _EVENT_SOURCE_PRIVACY_VERSION,
        "application": "dossiermd",
        "explanation_notices": {
            "generation_verification_unavailable": sum(
                e["disposition"] == "generation_verification_unavailable"
                or e["origin"]["disposition"] == "generation_verification_unavailable"
                for e in data.get("record_explanations", [])
            )
        },
        "created_at": created_at,
        "file_policy_version": 1,
        "family": data["family"],
        # Which viewer build shipped in this archive, and the boot shape it speaks.
        "viewer": {
            "version": assets.manifest["viewer_version"],
            "boot_protocol": BOOT_PROTOCOL,
        },
        # Derived from _DATA_KEYS so a new resource can never be exported without being
        # counted (they used to be two hand-maintained lists that drifted).
        "counts": {k: len(data.get(k, [])) for k in _DATA_KEYS}
        | {"photos": n_photos, "meal_photos": n_meal_photos},
        "layout": {
            "index.html": "The offline viewer (open in any browser; no server, no network).",
            "viewer/": (
                "The offline viewer app + its data shards; safe to delete — data/ is the "
                "canonical copy."
            ),
            "data/": "Structured data, one JSON file per resource type.",
            "documents/": "Raw ingested files in their original format, by person.",
            "photos/": "Profile photos.",
            "meal-photos/": "Photographs of meals you logged, by person.",
            "fhir/bundle.json": "HL7 FHIR Bundle for clinical interoperability.",
            "manifest.json": "This file: format, schema version, and counts.",
        },
    }


def _archived_stock_event(
    cipher: FamilyCipher, ev: SupplementStockEvent, payload: dict[str, Any]
) -> dict[str, Any]:
    """One ledger entry as the archive carries it, in the unit it was recorded in.
    A row stored before entries kept a unit reads as the item's unit now (``payload``)."""
    quantity, unit = _read_entry(cipher, ev)
    return {
        "kind": ev.kind,
        "quantity": quantity,
        "unit": unit or unit_now(payload),
        "recorded_at": _utc(ev.recorded_at).isoformat(),
    }


_INVALID_SUPPLY = "The archive's medication supply is invalid. Export a new archive and try again."
_SUPPLY_SETTINGS = ("unit", "per_dose", "pack_size", "warn_days", "warn_left")


# Each ledger kind's quantity bounds, as the live writes admit it (stored to 3 decimals): whether
# 0 is allowed, and the ceiling. A dose size of 0 would mean the supply never falls and the
# refill alert never comes; a refill adds something; a count may be 0 (none left). A rebase has
# no ceiling: import writes it at the snapshot's on hand, which counts plus refills can take
# past a count's 100000, so a re-exported import must import again.
_LEDGER_BOUNDS: dict[str, tuple[bool, float | None]] = {
    "count": (True, 100000.0),
    "rebase": (True, None),
    "refill": (False, 100000.0),
    "dose_size": (False, 1000.0),
}
# An archived ledger entry as import writes it: (kind, quantity, recorded_at, unit).
_ArchivedEntry = tuple[str, float, datetime.datetime, str]


def _archive_quantity(value: object, *, zero_ok: bool = True, high: float | None = None) -> float:
    """A ledger or on-hand quantity from an archive: a finite number, never negative, judged
    after rounding to the 3 decimals it is stored to."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(_INVALID_SUPPLY)
    stored = round(float(value), 3)
    if stored < 0 or (stored == 0 and not zero_ok) or (high is not None and stored > high):
        raise ValueError(_INVALID_SUPPLY)
    return float(value)


def _kept_instants(
    recorded: list[datetime.datetime], imported_at: datetime.datetime
) -> list[datetime.datetime]:
    """When each imported row was recorded. One at or after ``imported_at`` (a source clock
    running ahead) is moved to just before it: the n such rows, in (recorded, list position)
    order, take ``imported_at`` − n µs … − 1 µs, so all stay strictly below the import and keep
    their order. Earlier rows keep their exact instant."""
    ahead = sorted(
        (i for i, at in enumerate(recorded) if at >= imported_at),
        key=lambda i: recorded[i],  # a stable sort: ties keep the list's order
    )
    instants = list(recorded)
    for rank, i in enumerate(ahead):
        instants[i] = imported_at - datetime.timedelta(microseconds=len(ahead) - rank)
    return instants


_INVALID_DOSE = "The archive's medication dose is invalid. Export a new archive and try again."


def _archive_dose(sup: dict[str, Any]) -> tuple[float | None, str | None]:
    """A supplement row's regimen dose and unit as import stores them: a finite number (never a
    bool) or none, and a string or none. No build wrote anything else, and a ``"500"`` dose
    would fail every later regimen read of the family. A pair the live writes would refuse
    today (``validate_regimen_dose``: a zero dose, half a pair) imports as it is: rows from
    before that check hold such pairs, and every read takes them. Malformed is a ValueError,
    raised before anything is written."""
    dose, unit = sup.get("dose"), sup.get("dose_unit")
    if dose is not None and (
        isinstance(dose, bool) or not isinstance(dose, (int, float)) or not math.isfinite(dose)
    ):
        raise ValueError(_INVALID_DOSE)
    if unit is not None and not isinstance(unit, str):
        raise ValueError(_INVALID_DOSE)
    return dose, unit


_INVALID_ANSWERS = (
    "The archive's questionnaire answers are invalid. Export a new archive and try again."
)


def _archive_answers(value: Any) -> dict[str, int]:
    if not isinstance(value or {}, dict):
        raise ValueError(_INVALID_ANSWERS)
    try:
        return {str(k): int(v) for k, v in (value or {}).items()}
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(_INVALID_ANSWERS) from exc


def _archive_severity(value: Any) -> str | None:
    if value is None:
        return None
    if str(value) not in SEVERITY_RANK:
        raise ValueError(_INVALID_ANSWERS)
    return str(value)


def _archive_recorded_at(value: object) -> datetime.datetime:
    try:
        # An extreme offset can parse yet leave the UTC range ("0001-01-01T00:00+01:00").
        recorded_at = _utc(datetime.datetime.fromisoformat(str(value)))
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid recorded time in archive.") from exc
    if recorded_at.year < 1900:  # as `AssessmentCreate.recorded_at`, which puts a row back
        raise ValueError("Invalid recorded time in archive.")
    return recorded_at


class _ArchivedSupply(SupplyIn):
    """A request refuses a number sent as text; an archive is still read."""

    per_dose: float = Field(gt=0, le=1000, allow_inf_nan=False)
    pack_size: float | None = Field(default=None, gt=0, le=100000, allow_inf_nan=False)
    warn_left: float | None = Field(default=None, ge=0, le=100000, allow_inf_nan=False)


def _archive_supply(
    sup: dict[str, Any],
) -> tuple[dict[str, Any] | None, float | None, list[_ArchivedEntry]]:
    """A supplement row's supply as import writes it: the settings for its payload (None when
    untracked), the export snapshot's on-hand quantity to rebase on (None: no count to rebase
    on), and its ledger as ``(kind, quantity, recorded_at, unit)``. An archive written before
    supply tracking has neither key, and the item imports untracked. An entry's ``unit`` is
    kept; an archive written before entries carried one reads as the item's
    archived unit (``DEFAULT_UNIT`` for an untracked item). Anything malformed is a ValueError,
    raised while the import is prepared, before anything is written."""
    raw = sup.get("supply")
    settings: dict[str, Any] | None = None
    on_hand: float | None = None
    if raw is not None:
        if not isinstance(raw, dict):
            raise ValueError(_INVALID_SUPPLY)
        try:
            checked = _ArchivedSupply.model_validate(
                {k: raw[k] for k in _SUPPLY_SETTINGS if raw.get(k) is not None}
            )
        except ValidationError as exc:
            raise ValueError(_INVALID_SUPPLY) from exc
        settings = checked.model_dump(include=set(_SUPPLY_SETTINGS))
        if raw.get("on_hand") is not None:
            on_hand = _archive_quantity(raw["on_hand"])
    entries = sup.get("stock_events")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ValueError(_INVALID_SUPPLY)
    item_unit = DEFAULT_UNIT if settings is None else settings["unit"]
    ledger: list[_ArchivedEntry] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(_INVALID_SUPPLY)
        kind, at, unit = entry.get("kind"), entry.get("recorded_at"), entry.get("unit", item_unit)
        # Each is checked as a string before any membership test: an unhashable value (a list,
        # an object) must be a refusal, never a TypeError (a 500).
        if not (
            isinstance(kind, str)
            and kind in _LEDGER_BOUNDS
            and isinstance(at, str)
            and isinstance(unit, str)
            and unit in SUPPLY_UNITS
        ):
            raise ValueError(_INVALID_SUPPLY)
        zero_ok, high = _LEDGER_BOUNDS[kind]
        quantity = _archive_quantity(entry.get("quantity"), zero_ok=zero_ok, high=high)
        try:
            # An extreme offset can parse yet leave the UTC range ("0001-01-01T00:00+01:00").
            recorded_at = _utc(datetime.datetime.fromisoformat(at))
        except (ValueError, OverflowError) as exc:
            raise ValueError(_INVALID_SUPPLY) from exc
        ledger.append((kind, quantity, recorded_at, unit))
    return settings, on_hand, ledger


def _enum(cls, value):  # type: ignore[no-untyped-def]
    return cls(value) if value is not None else None


#: The only compression an archive may use. ``zipfile`` decompresses a bzip2 or LZMA chunk
#: with no output limit, so a small member of either can expand without bound in one read.
ARCHIVE_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_MEMBER_CHUNK = 64 * 1024
_READINGS_MEMBER = "data/measurements.json"
_READINGS_PER_MB = 10_000


def read_archive_member(z: zipfile.ZipFile, member: str | zipfile.ZipInfo) -> bytes:
    """One member of an untrusted archive, decompressed in bounded chunks.

    Never ``z.read``: that decompresses with a 2 GiB output limit before it compares the
    result with the header's declared size, so a member whose header lies about its size
    allocates gigabytes in one call. Here at most one 64 KiB chunk is decoded at a time, and
    the bytes actually produced are counted against the per-member cap."""
    from app.config import get_settings

    info = member if isinstance(member, zipfile.ZipInfo) else z.getinfo(member)
    if info.compress_type not in ARCHIVE_COMPRESSION:
        raise ValueError("archive uses an unsupported compression method")
    cap = get_settings().max_archive_mb * 1024 * 1024
    out = bytearray()
    with z.open(info) as stream:
        while chunk := stream.read(_MEMBER_CHUNK):
            out += chunk
            if len(out) > cap:
                raise ArchiveTooLarge()
    return bytes(out)


def _spool_imported_files(z: zipfile.ZipFile, spool: Any) -> dict[str, tuple[int, int]]:
    """Copy the files an import stores (``IMPORTED_FILE_PREFIXES``) into ``spool``, counting
    the bytes each member actually decompresses to: a header that understates a member's size
    (or entries that share compressed data) stops at the per-member and total caps, never at
    the size the header declared."""
    from app.config import get_settings

    cap = get_settings().max_archive_mb * 1024 * 1024
    total_cap = cap * ARCHIVE_TOTAL_CAP_MULTIPLIER
    files: dict[str, tuple[int, int]] = {}
    total = 0
    for info in z.infolist():
        if info.is_dir() or not info.filename.startswith(IMPORTED_FILE_PREFIXES):
            continue
        if info.compress_type not in ARCHIVE_COMPRESSION:
            raise ValueError("archive uses an unsupported compression method")
        offset = spool.tell()
        with z.open(info) as member:
            while chunk := member.read(_MEMBER_CHUNK):
                spool.write(chunk)
                size = spool.tell() - offset
                if size > cap or total + size > total_cap:
                    raise ArchiveTooLarge()
        total += spool.tell() - offset
        files[info.filename] = (offset, spool.tell() - offset)
    return files


def _objects(rows: Any, where: str) -> list[dict[str, Any]]:
    """``rows`` when it is a list of objects, else a refusal that names the place, never a value."""
    if not isinstance(rows, list):
        raise ValueError(f"{where} is not a list")
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"{where}, row {number} is not an object")
    return rows


def _read_readings(z: zipfile.ZipFile, member_ids: set[str]) -> ImportedReadings:
    """The one member that may pass the per-file cap: a few million readings do. Its bytes
    still count towards the total, and its rows have a limit of their own."""
    from app.config import get_settings

    max_mb = get_settings().max_archive_mb
    readings = ImportedReadings()
    try:
        with contextlib.suppress(KeyError), z.open(_READINGS_MEMBER) as member:
            readings.load(
                member,
                member_ids=member_ids,
                max_bytes=int(max_mb * 1024 * 1024 * ARCHIVE_TOTAL_CAP_MULTIPLIER),
                max_rows=int(max_mb * _READINGS_PER_MB),
            )
    except BaseException:
        readings.close()
        raise
    return readings


def _read_json(z: zipfile.ZipFile, name: str) -> list[dict[str, Any]]:
    try:
        raw = read_archive_member(z, name)
    except KeyError:
        return []
    return _objects(json.loads(raw), name)


_LabText = Annotated[str, Field(max_length=1_000_000)]  # a bound also refuses broken Unicode


class _ArchivedLabResult(BaseModel):
    """What the stored result needs. The lengths are wider than a typed one's (``LabResultIn``),
    because an archive the server wrote must import whole."""

    model_config = ConfigDict(allow_inf_nan=False)

    analyte: str = Field(default="custom", max_length=60)
    value: float | None = None
    value_text: _LabText | None = None
    unit: _LabText | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: _LabText | None = None
    notes: _LabText | None = None


def _check_lab_rows(panels: list[dict[str, Any]]) -> None:
    """Refuse an archived lab result no later read could use, before anything is written. An
    unknown flag or range source is not refused: the import reads it as none."""
    for number, panel in enumerate(panels, 1):
        where = f"data/lab_panels.json, row {number}, results"
        results = _objects(panel.get("results", []), where)
        for position, res in enumerate(results, 1):
            try:
                checked = _ArchivedLabResult.model_validate(res)
            except ValidationError as exc:
                fields = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors()}))
                raise ValueError(f"{where}, row {position}: {fields} is not valid") from None
            res.update(checked.model_dump())


def _metadata_only(d: dict[str, Any]) -> bool:
    """A document the export left without its file, because it was waiting for its malware scan
    or removed by it. The import re-creates it without a file."""
    return d.get("file_path") is None and d.get("scan_status") in ("pending", "blocked")


@dataclass
class ArchiveImportOutcome:
    """What an import produced: the counts, plus what the caller needs to ask "which of
    these people is you?" — the ids of everyone created and, when the archive named exactly
    one, the new id of the person it exported as its own ``is_self``."""

    counts: dict[str, int]
    created_member_ids: list[uuid.UUID]
    suggested_self_member_id: uuid.UUID | None


def validate_archive_sizes(z: zipfile.ZipFile) -> None:
    from app.config import get_settings
    from app.services.admission_observer import record

    record("decoded-limit")
    _cap = get_settings().max_archive_mb * 1024 * 1024
    _total_cap = _cap * ARCHIVE_TOTAL_CAP_MULTIPLIER
    _total = 0
    if len(z.infolist()) > ARCHIVE_MAX_MEMBERS:
        raise ValueError("archive has too many entries")
    for _info in z.infolist():
        if _info.compress_type not in ARCHIVE_COMPRESSION:
            raise ValueError("archive uses an unsupported compression method")
        _total += _info.file_size
        if _total > _total_cap or (_info.file_size > _cap and _info.filename != _READINGS_MEMBER):
            raise ArchiveTooLarge()


@dataclass
class PreparedPortableImport:
    """Decoded rows and staged bytes; no ORM object, family key or live ZIP reader."""

    rows: dict[str, Any]
    spool: IO[bytes]
    files: dict[str, tuple[int, int]]
    meal_images: dict[str, Any]
    meal_verdicts: dict[str, MalwareFound | None]
    incoming_members: int
    incoming_bytes: int
    closed: bool = False

    def namelist(self) -> list[str]:
        return list(self.files)

    def read(self, path: str) -> bytes:
        if self.closed:
            raise RuntimeError("portable preparation is closed")
        offset, size = self.files[path]
        self.spool.seek(offset)
        return self.spool.read(size)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.spool.close()
        self.rows["measurements"].close()
        self.rows.clear()
        self.meal_images.clear()

    def __enter__(self) -> PreparedPortableImport:
        if self.closed:
            raise RuntimeError("portable preparation is closed")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


async def prepare_portable_import(
    source: bytes | IO[bytes],
    scanner: MalwareScanner,
    *,
    family_id: uuid.UUID,
) -> PreparedPortableImport:
    src: IO[bytes] = io.BytesIO(bytes(source)) if isinstance(source, (bytes, bytearray)) else source
    try:
        z = zipfile.ZipFile(src)
    except zipfile.BadZipFile as exc:
        raise ValueError("not a valid archive (.zip expected)") from exc

    try:
        return await _prepare_portable_import_zip(z, scanner, family_id=family_id)
    finally:
        z.close()


async def _prepare_portable_import_zip(
    z: zipfile.ZipFile,
    scanner: MalwareScanner,
    *,
    family_id: uuid.UUID,
) -> PreparedPortableImport:
    # Zip-bomb guard: reject up front (from the central directory's declared sizes, before any
    # any read) if a member uses a compression other than stored/deflated, a single member
    # exceeds the per-member cap (max_archive_mb) or the cumulative decompressed total exceeds
    # its multiple, so a tiny archive can't expand to GBs and OOM the process. The upload
    # itself is streamed to a spooled temp file (disk-bound, not RAM), which is why the total
    # cap can sit well above the per-member one. The declared sizes can lie, so every member is
    # then read in 64 KiB chunks (read_archive_member, and the chunked spool copy below): a
    # lying header costs one chunk, never a whole decompression in memory.
    from app.config import get_settings

    scan_status = initial_scan_status(get_settings())
    validate_archive_sizes(z)

    try:
        manifest = json.loads(read_archive_member(z, "manifest.json"))
    except KeyError as exc:
        raise ValueError("archive is missing manifest.json") from exc
    if manifest.get("format") != ARCHIVE_FORMAT:
        raise UnsupportedArchive("Unsupported archive format.")
    # `event_source_privacy` is the exporter's promise that an event whose private source was
    # left out is itself marked private. Without it an import could show what was private.
    for key, supported in (
        ("schema_version", SCHEMA_VERSION),
        ("event_source_privacy", _EVENT_SOURCE_PRIVACY_VERSION),
    ):
        version = manifest.get(key)
        if type(version) is not int or version != supported:
            raise UnsupportedArchive("Unsupported archive schema version.")

    members = _read_json(z, "data/members.json")
    relationships = _read_json(z, "data/relationships.json")
    records = _read_json(z, "data/records.json")
    from app.services.record_onset import normalise_imported_record_onset

    # Preflight: an onset conflict refuses before any member is written.
    for r in records:
        normalise_imported_record_onset(r)
    metric_ranges = _read_json(z, "data/metric_ranges.json")
    cycle_preferences = _read_json(z, "data/cycle_preferences.json")
    doses = _read_json(z, "data/doses.json")
    episodes = _read_json(z, "data/episodes.json")
    care_providers = _read_json(z, "data/care_providers.json")
    insurance_policies = _read_json(z, "data/insurance_policies.json")
    insurance_claims = _read_json(z, "data/insurance_claims.json")
    medical_expenses = _read_json(z, "data/medical_expenses.json")
    newborn_logs = _read_json(z, "data/newborn_logs.json")
    genetic_variants = _read_json(z, "data/genetic_variants.json")
    treatment_cycles = _read_json(z, "data/treatment_cycles.json")
    annotations = _read_json(z, "data/annotations.json")
    assessments = _read_json(z, "data/assessments.json")
    daily_checkins = _read_json(z, "data/daily_checkins.json")
    stand_tests = _read_json(z, "data/stand_tests.json")
    events = _read_json(z, "data/events.json")
    documents = _read_json(z, "data/documents.json")
    # Each row stores its own copy, so one small file named by many rows could fill the store.
    stored = [str(m["photo_path"]) for m in members if m.get("photo_path")]
    stored += [str(d["file_path"]) for d in documents if d.get("file_path")]
    if len(set(stored)) != len(stored):
        raise ValueError("archive names one file in more than one place")
    collections = _read_json(z, "data/collections.json")
    lab_panels = _read_json(z, "data/lab_panels.json")
    _check_lab_rows(lab_panels)
    supplements = _read_json(z, "data/supplements.json")
    for number, sup in enumerate(supplements, 1):
        _archive_supply(sup)  # refuse a malformed supply before anything is written
        periods = _objects(sup.get("spans") or [], f"data/supplements.json, row {number}, spans")
        if any("ordinal" in sp for sp in periods):
            ordinals = [sp.get("ordinal") for sp in periods]
            if any(type(n) is not int or n < 0 for n in ordinals) or len(set(ordinals)) != len(
                ordinals
            ):
                raise InvalidPeriodArchive
        if any("creation_group" in sp for sp in periods):
            ordered = sorted(enumerate(periods), key=lambda pair: pair[1].get("ordinal", pair[0]))
            groups = [sp.get("creation_group") for _, sp in ordered]
            if any(
                type(n) is not int or not 0 <= n < len(periods) for n in groups
            ) or groups != sorted(groups):
                raise InvalidPeriodArchive
    cycle_logs = _read_json(z, "data/cycle_logs.json")
    supplement_intakes = _read_json(z, "data/supplement_intakes.json")
    workouts = _read_json(z, "data/workouts.json")
    workout_routines = _read_json(z, "data/workout_routines.json")
    workout_plans = _read_json(z, "data/workout_plans.json")
    # Added in a later version than the keys above — an archive written before them has no
    # such file, and _read_json yields [] (version tolerance runs in both directions).
    sleep_entries = _read_json(z, "data/sleep_entries.json")
    food_entries = _read_json(z, "data/food_entries.json")
    nutrition_goals = _read_json(z, "data/nutrition_goals.json")
    meal_presets = _read_json(z, "data/meal_presets.json")
    pregnancies = _read_json(z, "data/pregnancies.json")
    pregnancy_logs = _read_json(z, "data/pregnancy_logs.json")
    immunizations = _read_json(z, "data/immunizations.json")
    journal_entries = _read_json(z, "data/journal_entries.json")
    social_histories = _read_json(z, "data/social_histories.json")
    intake_submissions = _read_json(z, "data/intake_submissions.json")
    weight_goals = _read_json(z, "data/weight_goals.json")
    workout_goals = _read_json(z, "data/workout_goals.json")
    hubs_in = _read_json(z, "data/hubs.json")

    from app.export.record_explanations import (
        parse_envelopes,
        validate_import_dependencies,
    )

    explanations = parse_envelopes(_read_json(z, "data/record_explanations.json"))
    validate_import_dependencies(
        explanations,
        {
            "record": records,
            "document": [
                d for d in documents if _metadata_only(d) or d.get("file_path") in z.namelist()
            ],
            "lab_panel": lab_panels,
            "supplement": supplements,
            "member": members,
            "collection": collections,
            "lab_result": [r for p in lab_panels for r in p.get("results", []) if "id" in r],
        },
        uuid.UUID(manifest["family"]["id"]),
    )

    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    readings: ImportedReadings | None = None
    images = {}
    verdicts: dict[str, MalwareFound | None] = {}
    try:
        # Decompression is blocking CPU work: off the event loop.
        readings = await thread_work_to_completion(
            partial(_read_readings, z, {str(m.get("id")) for m in members}),
            on_late_result=ImportedReadings.close,
        )
        files = await asyncio.to_thread(_spool_imported_files, z, spool)
        for entry in food_entries:
            path = entry.get("meal_photo_path")
            if not path or path in verdicts or path not in files:
                continue
            offset, size = files[path]
            spool.seek(offset)
            raw = spool.read(size)
            try:
                await scanner.scan_if_warm(raw, "meal-photo.jpg")
                verdicts[path] = None
            except MalwareFound as exc:
                verdicts[path] = exc
                continue
            images[path] = await sanitize_image_sandboxed_async(raw, family_id=family_id)
        return PreparedPortableImport(
            rows={
                "members": members,
                "relationships": relationships,
                "records": records,
                "measurements": readings,
                "metric_ranges": metric_ranges,
                "cycle_preferences": cycle_preferences,
                "doses": doses,
                "episodes": episodes,
                "care_providers": care_providers,
                "insurance_policies": insurance_policies,
                "insurance_claims": insurance_claims,
                "medical_expenses": medical_expenses,
                "newborn_logs": newborn_logs,
                "genetic_variants": genetic_variants,
                "treatment_cycles": treatment_cycles,
                "annotations": annotations,
                "assessments": assessments,
                "daily_checkins": daily_checkins,
                "stand_tests": stand_tests,
                "events": events,
                "documents": documents,
                "collections": collections,
                "lab_panels": lab_panels,
                "supplements": supplements,
                "cycle_logs": cycle_logs,
                "supplement_intakes": supplement_intakes,
                "workouts": workouts,
                "workout_routines": workout_routines,
                "workout_plans": workout_plans,
                "sleep_entries": sleep_entries,
                "food_entries": food_entries,
                "nutrition_goals": nutrition_goals,
                "meal_presets": meal_presets,
                "pregnancies": pregnancies,
                "pregnancy_logs": pregnancy_logs,
                "immunizations": immunizations,
                "journal_entries": journal_entries,
                "social_histories": social_histories,
                "intake_submissions": intake_submissions,
                "weight_goals": weight_goals,
                "workout_goals": workout_goals,
                "hubs_in": hubs_in,
                "manifest": manifest,
                "explanations": explanations,
                "scan_status": scan_status,
            },
            spool=spool,
            files=files,
            meal_images=images,
            meal_verdicts=verdicts,
            incoming_members=len(members),
            # What was actually decompressed, not what the headers declared.
            incoming_bytes=sum(size for _, size in files.values()),
        )
    except BaseException:
        spool.close()
        if readings is not None:
            readings.close()
        raise


_SCHEDULE_LOSS_COUNTS = {
    "zone_dropped": "schedule_zones_dropped",
    "unreadable": "schedules_unreadable",
}


# Imported files written to an external store together.
_FILE_BATCH = 200
_FILE_BATCH_BYTES = 32 * 1024 * 1024

_RECURRENCE_DAYS = {
    RecurrenceUnit.day: 1,
    RecurrenceUnit.week: 7,
    RecurrenceUnit.month: 31,
    RecurrenceUnit.year: 366,
}


def _nudge(
    supp: Supplement,
    payload: dict[str, Any],
    today: datetime.date,
    event: CalendarEvent | ReminderEventSpec,
    until: datetime.date | None,
    tz: str | None,
) -> tuple[Any, ...]:
    """What one reminder event does: which item it is for, and when it fires. Equal nudges come
    at the same moments. The event's own date moves on with every dose, so only its place in
    the recurrence counts."""
    day = event.scheduled_for
    time: str | None
    interval: int | None
    unit: RecurrenceUnit | None
    if isinstance(event, ReminderEventSpec):
        time = event.time
        interval, unit, weekdays = event.interval, event.unit, event.weekdays
    else:
        time = event.scheduled_time
        interval, unit = event.recurrence_interval, event.recurrence_unit
        weekdays = event.recurrence_weekdays
    place: tuple[int, ...]
    if not interval:
        place = (day.toordinal(),)  # once
    elif unit is RecurrenceUnit.day:
        place = (day.toordinal() % interval,)
    elif unit is RecurrenceUnit.week:
        monday = day.toordinal() - day.weekday()
        place = (monday // 7 % interval,)
        weekdays = weekdays or str(day.weekday())  # unset means the event's own weekday
    else:
        months = interval * (12 if unit is RecurrenceUnit.year else 1)
        place = ((day.year * 12 + day.month) % months, day.day)
    return (
        supp.kind,
        normalize_regimen_name(payload["name"]),
        payload.get("dose"),
        payload.get("dose_unit"),
        bool(supp.exclude_from_processing),
        max(supp.started_on or today, today),
        (time, tz, until),
        (interval, unit, weekdays, place),
    )


async def _existing_nudges(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    members: list[dict[str, Any]],
    id_map: dict[str, uuid.UUID],
    today: datetime.date,
) -> dict[str, set[tuple[Any, ...]]]:
    """Archived person id -> the medication reminders that person already gets in this family.
    An import always adds a new copy of each person, so without this every nudge would come
    twice. The same person means the same id (the archive came from this family), or the same
    name and exact birth date; anyone less certain keeps the reminders of both copies."""
    created = set(id_map.values())
    people: dict[uuid.UUID, list[str]] = {}
    for person in await session.scalars(
        select(FamilyMember).where(
            FamilyMember.family_id == family_id,
            FamilyMember.erasure_requested_at.is_(None),
            FamilyMember.is_deceased.is_(False),  # their reminders never fire
        )
    ):
        if person.id in created:
            continue
        hydrate_member_names_with_cipher(cipher, person)
        name = normalize_regimen_name(person.display_name)
        born = person.birth_date.isoformat() if person.birth_date else None
        people[person.id] = [
            m["id"]
            for m in members
            if m["id"] == str(person.id)
            or (
                name
                and born
                and m.get("birth_date") == born
                and normalize_regimen_name(m["display_name"]) == name
            )
        ]
    # The events themselves, not the schedule: one can be moved or deleted in the calendar.
    events: dict[Supplement, list[CalendarEvent]] = {}
    for supp, event in await session.execute(
        select(Supplement, CalendarEvent)
        .join(CalendarEvent, CalendarEvent.supplement_id == Supplement.id)
        .where(
            Supplement.family_id == family_id,
            Supplement.member_id.in_([pid for pid, same in people.items() if same]),
            Supplement.active.is_(True),
            CalendarEvent.status == EventStatus.scheduled,
            CalendarEvent.schedule_active.is_(True),
            CalendarEvent.reminder_days_before == 0,  # as the import arms its own
            CalendarEvent.recurrence_count.is_(None),
        )
    ):
        # One moved further ahead than its own next turn leaves a gap the copy has to fill.
        unit = event.recurrence_unit
        turn = (event.recurrence_interval or 0) * _RECURRENCE_DAYS[unit] if unit else 0
        if (event.scheduled_for - max(supp.started_on or today, today)).days <= turn:
            events.setdefault(supp, []).append(event)
    out: dict[str, set[tuple[Any, ...]]] = {}
    for supp, armed in events.items():
        try:
            payload = {"name": "", **decrypt_payload(cipher, supp)}
        except (PrivateSlotUnavailableError, LockedPrivateEpochError):
            continue  # a locked private item can't be compared, so both keep reminding
        nudges = {_nudge(supp, payload, today, e, e.recurrence_until, e.timezone) for e in armed}
        for archived_id in people[supp.member_id]:
            out.setdefault(archived_id, set()).update(nudges)
    return out


async def apply_portable_import(
    session: AsyncSession,
    family_id: uuid.UUID,
    prepared: PreparedPortableImport,
    principal: Principal,
    *,
    dispatcher: TaskDispatcher,
    scanner: MalwareScanner | None = None,
    cipher: FamilyCipher | None = None,
    deferred_scans: list[tuple[str, uuid.UUID]] | None = None,
    actor_user_id: uuid.UUID | None = None,
    relocation: bool = False,
) -> ArchiveImportOutcome:
    """Apply a prepared archive into ``family_id``. Capacity is all-or-nothing on what is
    actually written: the family is frozen and its usage recorded first, and after
    the last write :func:`app.services.quota.admit_import_growth` admits the created people
    and stored logical bytes — or refuses, rolling the whole import back. ``actor_user_id``
    spends the daily new-person allowance; ``relocation`` (move-out/graduation/leave copy)
    moves already-owned people and spends seats only."""
    from app.export.record_explanations import import_explanations
    from app.models.user import User
    from app.security.boundary import validate_family_cipher
    from app.services.quota import admit_import_growth, quota_baseline

    if prepared.closed:
        raise RuntimeError("portable preparation is closed")
    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    if actor_user_id is None and principal.actor_type == ActorType.user:
        # A user principal IS the initiating login; worker/operator principals must name one.
        actor_user_id = uuid.UUID(principal.actor_id)
    target_family_id = family_id
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    quota_start = await quota_baseline(session, family_id)
    z = prepared
    to_scan: list[tuple[str, uuid.UUID]] = []
    members = prepared.rows["members"]
    relationships = prepared.rows["relationships"]
    records = prepared.rows["records"]
    measurements = prepared.rows["measurements"]
    metric_ranges = prepared.rows["metric_ranges"]
    cycle_preferences = prepared.rows["cycle_preferences"]
    doses = prepared.rows["doses"]
    episodes = prepared.rows["episodes"]
    care_providers = prepared.rows["care_providers"]
    insurance_policies = prepared.rows["insurance_policies"]
    insurance_claims = prepared.rows["insurance_claims"]
    medical_expenses = prepared.rows["medical_expenses"]
    newborn_logs = prepared.rows["newborn_logs"]
    genetic_variants = prepared.rows["genetic_variants"]
    treatment_cycles = prepared.rows["treatment_cycles"]
    annotations = prepared.rows["annotations"]
    assessments = prepared.rows["assessments"]
    daily_checkins = prepared.rows["daily_checkins"]
    stand_tests = prepared.rows["stand_tests"]
    events = prepared.rows["events"]
    documents = prepared.rows["documents"]
    collections = prepared.rows["collections"]
    lab_panels = prepared.rows["lab_panels"]
    supplements = prepared.rows["supplements"]
    cycle_logs = prepared.rows["cycle_logs"]
    supplement_intakes = prepared.rows["supplement_intakes"]
    workouts = prepared.rows["workouts"]
    workout_routines = prepared.rows["workout_routines"]
    workout_plans = prepared.rows["workout_plans"]
    sleep_entries = prepared.rows["sleep_entries"]
    food_entries = prepared.rows["food_entries"]
    nutrition_goals = prepared.rows["nutrition_goals"]
    meal_presets = prepared.rows["meal_presets"]
    pregnancies = prepared.rows["pregnancies"]
    pregnancy_logs = prepared.rows["pregnancy_logs"]
    immunizations = prepared.rows["immunizations"]
    journal_entries = prepared.rows["journal_entries"]
    social_histories = prepared.rows["social_histories"]
    intake_submissions = prepared.rows["intake_submissions"]
    weight_goals = prepared.rows["weight_goals"]
    workout_goals = prepared.rows["workout_goals"]
    hubs_in = prepared.rows["hubs_in"]
    manifest = prepared.rows["manifest"]
    explanations = prepared.rows["explanations"]
    scan_status = prepared.rows["scan_status"]
    counts = {
        k: 0
        for k in (
            "members",
            "relationships",
            "records",
            "measurements",
            "metric_ranges",
            "cycle_preferences",
            "doses",
            "episodes",
            "care_providers",
            "insurance_policies",
            "insurance_claims",
            "medical_expenses",
            "newborn_logs",
            "genetic_variants",
            "treatment_cycles",
            "annotations",
            "assessments",
            "daily_checkins",
            "stand_tests",
            "events",
            "documents",
            "collections",
            "lab_panels",
            "supplements",
            "supplement_intakes",
            "supplement_spans",
            "supplement_stock_events",
            "cycle_logs",
            "workouts",
            "workout_values_dropped",
            "workout_routines",
            "workout_plans",
            "sleep_entries",
            "food_entries",
            "meal_photos",
            "nutrition_goals",
            "meal_presets",
            "pregnancies",
            "pregnancy_logs",
            "immunizations",
            "journal_entries",
            "social_histories",
            "intake_submissions",
            "weight_goals",
            "workout_goals",
            "hubs",
            "photos",
            # Left out as impossible: dates (a future birth, a death before birth) and
            # relationships that contradict the rest of the file's family tree.
            "life_dates_skipped",
            "relationships_skipped",
            # Medications and supplements whose schedule lost its unknown time zone, or couldn't
            # be read at all, and copies left without a reminder the person already gets.
            "schedule_zones_dropped",
            "schedules_unreadable",
            "duplicate_reminders_off",
        )
    }
    # old id -> new id, for claims/expenses to re-link their policy/claim references on import.
    policy_id_map: dict[str, uuid.UUID] = {}
    claim_id_map: dict[str, uuid.UUID] = {}
    pregnancy_id_map: dict[str, uuid.UUID] = {}
    pregnancy_privacy_map: dict[uuid.UUID, bool] = {}
    treatment_cycle_id_map: dict[str, uuid.UUID] = {}
    id_map: dict[str, uuid.UUID] = {}
    created_member_ids: list[uuid.UUID] = []
    doc_id_map: dict[str, uuid.UUID] = {}
    # Events precede documents: defer links until the destination document ids exist.
    event_doc_links: list[tuple[CalendarEvent, str, dict[str, Any], str | None, str | None]] = []
    collection_id_map: dict[str, uuid.UUID] = {}
    panel_id_map: dict[str, uuid.UUID] = {}
    result_id_map: dict[str, uuid.UUID] = {}
    supplement_id_map: dict[str, uuid.UUID] = {}
    supplement_private: dict[uuid.UUID, bool] = {}
    routine_id_map: dict[str, uuid.UUID] = {}

    # Rows are constructed with pre-assigned uuid4 ids so the AAD (bound to the row id)
    # and every FK can be computed BEFORE insert — no insert-empty-then-update, and one
    # flush per batch instead of per row.
    _pending = 0

    async def _added() -> None:
        nonlocal _pending
        _pending += 1
        if _pending >= _IMPORT_FLUSH_EVERY:
            await session.flush()
            _pending = 0

    async def _barrier() -> None:
        # Ordering guard, not batching: SQLAlchemy flushes same-flush INSERTs in mapper
        # class-name order (these models declare no relationship()s, so it has no FK
        # dependency graph) — a pending child row can hit the database before its pending
        # parent and violate the FK on Postgres (e.g. WorkoutExercise < WorkoutSession).
        # Call this between a block that creates rows and any block that references them;
        # never let a parent and its children share one flush. The FK-enforcing test lane
        # (tests/conftest.py) fails if a new block breaks this.
        nonlocal _pending
        await session.flush()
        _pending = 0

    store = get_blob_store()
    unstored: dict[str, bytes] = {}

    async def _store_files() -> None:
        if unstored:
            await stage_blobs(session, store=store, files=unstored)
            unstored.clear()

    async def _place_file(ciphertext: bytes) -> tuple[str, str | None, bytes | None]:
        """An imported file's backend, ref and column value, as an uploaded one has them. Files
        for an external store are written a batch at a time."""
        if store.backend == BACKEND_DB:
            return store.backend, None, ciphertext
        ref = new_ref(target_family_id)
        unstored[ref] = ciphertext
        if len(unstored) >= _FILE_BATCH or sum(map(len, unstored.values())) >= _FILE_BATCH_BYTES:
            await _store_files()
        return store.backend, ref, None

    async with family_cipher_scope(
        session, target_family_id, principal, reason="import portable archive", cipher=cipher
    ) as cipher:
        from app.security.envelope import encrypt_with_file_dek, generate_dek
        from app.security.tno_metadata import (
            blind_if_strict,
            persist_and_mask_document_names,
            persist_and_mask_member_name,
            seal_custom_metric_with_cipher,
        )
        from app.services.schedule import EventContent, _encrypt_into, effective_private

        # People (+ photos).
        for m in members:
            dates, skipped = member_life_dates(m, keep_impossible=relocation)
            counts["life_dates_skipped"] += skipped
            member = FamilyMember(
                id=uuid.uuid4(),
                family_id=target_family_id,
                display_name="" if cipher.strict_versioned else m["display_name"],
                relationship_label=m.get("relationship_label"),
                sex=_enum(BiologicalSex, m.get("sex")),
                **dates,
                blood_type=m.get("blood_type"),
                sleep_target_min=member_sleep_target(m),
                is_self=False,
            )
            session.add(member)
            if cipher.strict_versioned:
                await persist_and_mask_member_name(session, cipher, member, m["display_name"])
            await _added()
            id_map[m["id"]] = member.id
            created_member_ids.append(member.id)
            counts["members"] += 1
            path = m.get("photo_path")
            if path and path in z.namelist():
                raw_photo = prepared.read(path)
                member.photo_content_type = classify_stored_file(
                    path.rsplit("/", 1)[-1],
                    m.get("photo_content_type"),
                    raw_photo[:SIGNATURE_BYTES],
                ).content_type
                member.photo_size_bytes = len(raw_photo)
                ciphertext = cipher.encrypt(
                    compress_blob(raw_photo), context=member.photo_aad("photo_ciphertext")
                )
                (
                    member.photo_storage_backend,
                    member.photo_storage_ref,
                    member.photo_ciphertext,
                ) = await _place_file(ciphertext)
                member.has_photo = True
                member.photo_scan_status = scan_status
                if scan_status is ScanStatus.pending:
                    to_scan.append(("member_photo", member.id))
                counts["photos"] += 1
        await _barrier()  # everything below references member ids

        # Relationships.
        file_rels: list[MemberRelationship] = []
        for rel in relationships:
            frm, to = id_map.get(rel["from_member_id"]), id_map.get(rel["to_member_id"])
            if frm is None or to is None:
                continue
            file_rels.append(
                MemberRelationship(
                    family_id=target_family_id,
                    from_member_id=frm,
                    to_member_id=to,
                    relation_type=RelationType(rel["relation_type"]),
                    note=rel.get("note"),
                    half=bool(rel.get("half", False)),
                    biological=bool(rel.get("biological", True)),
                )
            )
        kept_rels, counts["relationships_skipped"] = edges_that_fit(file_rels)
        for kept in kept_rels:
            session.add(kept)
            counts["relationships"] += 1
            await _added()

        # Records (re-encrypted). Keep a map so document links can be rewired.
        from app.services.records import import_record

        record_id_map: dict[str, uuid.UUID] = {}
        for r in records:
            member_id = id_map.get(r["member_id"])
            if member_id is None:
                continue
            # The one record writer, with this import's open boundary.
            record = await import_record(
                session,
                family_id=target_family_id,
                member_id=member_id,
                data=r,
                principal=principal,
                cipher=cipher,
            )
            record_id_map[r["id"]] = record.id
            counts["records"] += 1
            await _added()
        await _barrier()  # care-provider/document link rows below reference record ids

        # The readings themselves follow their documents, below.
        series_names = {
            id_map[old]: names for old, names in measurements.series_names.items() if old in id_map
        }

        # Per-person reference ranges (Tier-0; remap to the new member ids).
        for mr in metric_ranges:
            member_id = id_map.get(mr["member_id"])
            if member_id is None:
                continue
            metric_range = MetricRange(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                metric_type=MetricType(mr["metric_type"]),
                unit=mr.get("unit"),
                low=mr.get("low"),
                high=mr.get("high"),
                target=mr.get("target"),
                # Older archives carry neither: no diastolic band, not a favourite.
                value2_low=mr.get("value2_low"),
                value2_high=mr.get("value2_high"),
                favorite=bool(mr.get("favorite", False)),
            )
            # Blinded + encrypted on a tno_v3 vault, never the name in clear.
            seal_custom_metric_with_cipher(cipher, metric_range, mr.get("custom_metric"))
            session.add(metric_range)
            counts["metric_ranges"] += 1
            await _added()

        # Per-person cycle preferences (Tier-0; remap to the new member ids).
        for cp in cycle_preferences:
            member_id = id_map.get(cp["member_id"])
            if member_id is None:
                continue
            session.add(
                CyclePreference(
                    family_id=target_family_id,
                    member_id=member_id,
                    expected_cycle_length=cp.get("expected_cycle_length"),
                    expected_period_length=cp.get("expected_period_length"),
                    suppresses_ovulation=bool(cp.get("suppresses_ovulation", False)),
                )
            )
            counts["cycle_preferences"] += 1
            await _added()

        # Ad-hoc doses (Tier-1 payload re-encrypted).
        for d in doses:
            member_id = id_map.get(d["member_id"])
            if member_id is None:
                continue
            dose = DoseLog(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                taken_at=datetime.datetime.fromisoformat(d["taken_at"]),
                kind=d.get("kind", "other"),
                source=_enum(ObservationSource, d.get("source")) or ObservationSource.manual,
                payload_ciphertext=b"",
            )
            session.add(dose)
            dose.payload_ciphertext = cipher.encrypt_str(
                json.dumps(
                    {
                        "name": d.get("name", ""),
                        "amount": d.get("amount"),
                        "unit": d.get("unit"),
                        "notes": d.get("notes"),
                    }
                ),
                context=dose.aad_context("payload_ciphertext"),
            )
            counts["doses"] += 1
            await _added()

        # Episodes / flares (Tier-1 kind + payload re-encrypted).
        for ep in episodes:
            member_id = id_map.get(ep["member_id"])
            if member_id is None:
                continue
            episode = Episode(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                started_at=datetime.datetime.fromisoformat(ep["started_at"]),
                ended_at=(
                    datetime.datetime.fromisoformat(ep["ended_at"]) if ep.get("ended_at") else None
                ),
                payload_ciphertext=b"",
            )
            session.add(episode)
            payload: dict = {"kind": ep.get("kind", "other")}
            if ep.get("severity") is not None:
                payload["severity"] = ep["severity"]
            if ep.get("notes"):
                payload["notes"] = ep["notes"]
            if ep.get("fields"):
                payload["fields"] = ep["fields"]
            episode.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=episode.aad_context("payload_ciphertext"),
            )
            counts["episodes"] += 1
            await _added()

        # Care team (Tier-1 payload re-encrypted; member link optional).
        for cp in care_providers:
            if not cp.get("name"):
                continue
            provider = CareProvider(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=id_map.get(cp["member_id"]) if cp.get("member_id") else None,
                payload_ciphertext=b"",
            )
            session.add(provider)
            # An archive written before roles rode it imports as a care provider; a role this
            # server doesn't know is dropped, and cleared roles stay cleared.
            roles = (
                [r for r in cp["roles"] or [] if r in get_args(CareProviderRole)]
                if "roles" in cp
                else None
            )
            relationship = cp.get("contact_relationship")
            payload = provider_payload(
                cp["name"],
                cp.get("specialty"),
                cp.get("phone"),
                cp.get("email"),
                cp.get("address"),
                cp.get("notes"),
                roles=roles,
                contact_relationship=relationship if isinstance(relationship, str) else None,
            )
            provider.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=provider.aad_context("payload_ciphertext"),
            )
            # Re-link to the freshly-imported condition records (ids remapped; records
            # from another archive version we didn't import are skipped; deduped like
            # the API path — a duplicate would trip uq_care_provider_record).
            for old_record_id in dict.fromkeys(cp.get("record_ids") or []):
                new_record_id = record_id_map.get(old_record_id)
                if new_record_id is not None:
                    session.add(
                        CareProviderRecordLink(
                            family_id=target_family_id,
                            provider_id=provider.id,
                            record_id=new_record_id,
                        )
                    )
            counts["care_providers"] += 1
            await _added()

        # Insurance policies (Tier-1 payload re-encrypted; member link optional).
        for pol in insurance_policies:
            if not pol.get("insurer"):
                continue
            policy = InsurancePolicy(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=id_map.get(pol["member_id"]) if pol.get("member_id") else None,
                renewal_date=(
                    datetime.date.fromisoformat(pol["renewal_date"])
                    if pol.get("renewal_date")
                    else None
                ),
                payload_ciphertext=b"",
            )
            session.add(policy)
            payload = {
                k: pol[k] for k in POLICY_TIER1 if pol.get(k) is not None and pol.get(k) != ""
            }
            payload["insurer"] = pol["insurer"]
            policy.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=policy.aad_context("payload_ciphertext"),
            )
            if pol.get("id"):
                policy_id_map[pol["id"]] = policy.id
            counts["insurance_policies"] += 1
            await _added()

        # Newborn care logs (Tier-1 details re-encrypted).
        for nb in newborn_logs:
            member_id = id_map.get(nb["member_id"])
            if member_id is None:
                continue
            log = NewbornLog(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                kind=nb.get("kind", "nursing"),
                started_at=datetime.datetime.fromisoformat(nb["started_at"]),
                ended_at=(
                    datetime.datetime.fromisoformat(nb["ended_at"]) if nb.get("ended_at") else None
                ),
            )
            session.add(log)
            payload = {}
            for key in ("side", "diaper", "notes"):
                if nb.get(key):
                    payload[key] = nb[key]
            if nb.get("volume_ml") is not None:
                payload["volume_ml"] = nb["volume_ml"]
            if payload:
                log.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(payload),
                    context=log.aad_context("payload_ciphertext"),
                )
            counts["newborn_logs"] += 1
            await _added()

        # Genetic variants (Tier-2 by default; the archive is the owner's own full export,
        # so it carries them, re-encrypted under the target unit's key).
        for gv in genetic_variants:
            member_id = id_map.get(gv["member_id"])
            if member_id is None or not gv.get("gene"):
                continue
            variant = GeneticVariant(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                tested_on=(
                    datetime.date.fromisoformat(gv["tested_on"]) if gv.get("tested_on") else None
                ),
                exclude_from_processing=bool(gv.get("exclude_from_processing", True)),
                payload_ciphertext=b"",
            )
            session.add(variant)
            payload = {"gene": gv["gene"]}
            for key in ("variant", "zygosity", "classification", "condition", "lab", "notes"):
                if gv.get(key):
                    payload[key] = gv[key]
            variant.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=variant.aad_context("payload_ciphertext"),
                private=bool(variant.exclude_from_processing),
            )
            counts["genetic_variants"] += 1
            await _added()

        # Treatment cycles (Tier-1 regimen re-encrypted).
        scheduled_treatment_ids = {
            ev["treatment_cycle_id"]
            for ev in events
            if ev.get("treatment_cycle_id")
            and ev.get("status", "scheduled") == EventStatus.scheduled.value
        }
        for tc in treatment_cycles:
            member_id = id_map.get(tc["member_id"])
            if member_id is None or not tc.get("regimen"):
                continue
            cyc = TreatmentCycle(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                started_on=datetime.date.fromisoformat(tc["started_on"]),
                cycle_length_days=int(tc.get("cycle_length_days") or 1),
                cycles_planned=tc.get("cycles_planned"),
                status=tc.get("status", "active"),
                reminders_armed=bool(
                    tc.get("reminders_armed", tc.get("id") in scheduled_treatment_ids)
                ),
                exclude_from_processing=bool(tc.get("exclude_from_processing", False)),
                payload_ciphertext=b"",
            )
            session.add(cyc)
            payload = {"regimen": tc["regimen"]}
            if tc.get("notes"):
                payload["notes"] = tc["notes"]
            cyc.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=cyc.aad_context("payload_ciphertext"),
                private=bool(cyc.exclude_from_processing),
            )
            counts["treatment_cycles"] += 1
            if tc.get("id"):
                treatment_cycle_id_map[tc["id"]] = cyc.id
            await _added()
        await _barrier()  # Calendar events below reference these cycles.

        # Clinical assessments (Tier-1 answers + score re-encrypted).
        now = await _database_now(session)
        # Within a day the app lists the last recorded first. Rows without a time keep file order.
        recorded = [_archive_recorded_at(asm.get("created_at") or now) for asm in assessments]
        for asm, created_at in zip(assessments, _kept_instants(recorded, now), strict=True):
            member_id = id_map.get(asm["member_id"])
            if member_id is None:
                continue
            raw_qk = asm.get("questionnaire_key", "")
            assessment = Assessment(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                questionnaire_key=blind_if_strict(cipher, "questionnaire_key", raw_qk),
                taken_on=datetime.date.fromisoformat(asm["taken_on"]),
                payload_ciphertext=b"",
                created_at=created_at,
            )
            session.add(assessment)
            asm_payload: dict[str, Any] = {
                "answers": _archive_answers(asm.get("answers")),
                "score": asm.get("score"),
                "max_score": asm.get("max_score"),
                "interpretation": asm.get("interpretation"),
                # `flags` stay out, so they are worked out again: never a file's own advice.
                "severity": _archive_severity(asm.get("severity")),
                "band_severity": _archive_severity(asm.get("band_severity")),
                "notes": asm.get("notes"),
            }
            if cipher.strict_versioned:
                asm_payload["questionnaire_key"] = raw_qk
            assessment.payload_ciphertext = cipher.encrypt_str(
                json.dumps(asm_payload),
                context=assessment.aad_context("payload_ciphertext"),
            )
            counts["assessments"] += 1
            await _added()

        # Daily check-ins (Tier-1 stress/toggles re-encrypted; one per member per day).
        for ci in daily_checkins:
            member_id = id_map.get(ci["member_id"])
            if member_id is None:
                continue
            checkin = DailyCheckin(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                logged_on=datetime.date.fromisoformat(ci["logged_on"]),
                payload_ciphertext=b"",
            )
            session.add(checkin)
            checkin.payload_ciphertext = cipher.encrypt_str(
                json.dumps(
                    {
                        "stress": ci.get("stress"),
                        "toggles": ci.get("toggles") or {},
                        "notes": ci.get("notes"),
                    }
                ),
                context=checkin.aad_context("payload_ciphertext"),
            )
            counts["daily_checkins"] += 1
            await _added()

        # Active-stand tests (Tier-1 readings/symptoms re-encrypted).
        for st in stand_tests:
            member_id = id_map.get(st["member_id"])
            if member_id is None:
                continue
            stand_test = StandTest(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                taken_at=datetime.datetime.fromisoformat(st["taken_at"]),
                payload_ciphertext=b"",
            )
            session.add(stand_test)
            stand_test.payload_ciphertext = cipher.encrypt_str(
                json.dumps(
                    {
                        "supine_hr": st.get("supine_hr"),
                        "readings": st.get("readings") or [],
                        "symptoms": st.get("symptoms") or [],
                        "salt": bool(st.get("salt")),
                        "fluids": bool(st.get("fluids")),
                        "notes": st.get("notes"),
                    }
                ),
                context=stand_test.aad_context("payload_ciphertext"),
            )
            counts["stand_tests"] += 1
            await _added()

        # Chart annotations (Tier-1 note re-encrypted).
        for a in annotations:
            member_id = id_map.get(a["member_id"])
            if member_id is None:
                continue
            ann = MeasurementAnnotation(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                metric_type=MetricType(a["metric_type"]),
                at=datetime.datetime.fromisoformat(a["at"]),
                note_ciphertext=b"",
            )
            seal_custom_metric_with_cipher(cipher, ann, a.get("custom_metric"))
            session.add(ann)
            ann.note_ciphertext = cipher.encrypt_str(
                a.get("note", ""), context=ann.aad_context("note_ciphertext")
            )
            counts["annotations"] += 1
            await _added()

        # A source row can ride but fail to import. Its own privacy still protects
        # an event whose link drops, in every archive version.
        source_privacy = {
            "record_id": {
                r.get("id"): bool(r.get("excluded_from_processing", False)) for r in records
            },
            "document_id": {
                d.get("id"): bool(d.get("exclude_from_processing", False)) for d in documents
            },
            "treatment_cycle_id": {
                tc.get("id"): bool(tc.get("exclude_from_processing", False))
                for tc in treatment_cycles
            },
        }
        # Calendar events (re-encrypted).
        for ev in events:
            member_id = id_map.get(ev["member_id"])
            if member_id is None:
                continue
            record_id = record_id_map.get(ev.get("record_id")) if ev.get("record_id") else None
            treatment_cycle_id = treatment_cycle_id_map.get(ev.get("treatment_cycle_id"))
            private = bool(ev.get("exclude_from_processing", False))
            for key, mapped_id in (
                ("record_id", record_id),
                ("treatment_cycle_id", treatment_cycle_id),
            ):
                if ev.get(key) and mapped_id is None and source_privacy[key].get(ev[key], False):
                    private = True
            raw_ev_cm = ev.get("custom_metric")
            if raw_ev_cm and cipher.strict_versioned:
                # As ``reminder_series_name``: a sealed name meets only its exact spelling.
                raw_ev_cm = stored_spelling(series_names.get(member_id, ()), raw_ev_cm)
            raw_ev_qk = ev.get("questionnaire_key")
            event = CalendarEvent(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                record_id=record_id,
                treatment_cycle_id=treatment_cycle_id,
                exclude_from_processing=private,
                event_type=EventType(ev["event_type"]),
                is_reminder=(
                    ev["event_type"] == EventType.other.value and bool(ev.get("is_reminder"))
                ),
                metric_type=_enum(MetricType, ev.get("metric_type")),
                custom_metric=(
                    blind_if_strict(cipher, "custom_metric", raw_ev_cm) if raw_ev_cm else None
                ),
                scheduled_for=datetime.date.fromisoformat(ev["scheduled_for"]),
                scheduled_time=ev.get("scheduled_time"),
                status=EventStatus(ev.get("status", "scheduled")),
                completed_on=(
                    datetime.date.fromisoformat(ev["completed_on"])
                    if ev.get("completed_on")
                    else None
                ),
                recurrence_interval=ev.get("recurrence_interval"),
                recurrence_unit=_enum(RecurrenceUnit, ev.get("recurrence_unit")),
                # The rest of the recurrence rule + the re-take instrument. Absent in
                # archives written before they were exported — .get() keeps those importable.
                recurrence_weekdays=ev.get("recurrence_weekdays"),
                recurrence_until=(
                    datetime.date.fromisoformat(ev["recurrence_until"])
                    if ev.get("recurrence_until")
                    else None
                ),
                recurrence_count=ev.get("recurrence_count"),
                questionnaire_key=(
                    blind_if_strict(cipher, "questionnaire_key", raw_ev_qk) if raw_ev_qk else None
                ),
                reminder_days_before=ev.get("reminder_days_before", 7),
                schedule_active=ev.get("remind") is not False,
                timezone=ev.get("timezone"),
                external_uid_hash=ev.get("external_uid_hash"),
                title_ciphertext=b"",
            )
            sealed_private = await effective_private(session, event)  # queries: before the add
            session.add(event)
            _encrypt_into(
                cipher,
                event,
                EventContent(
                    title=ev["title"],
                    notes=ev.get("notes"),
                    location=ev.get("location"),
                    screening_key=ev.get("screening_key"),
                ),
                private=sealed_private,
                raw_custom_metric=raw_ev_cm,
                raw_questionnaire_key=raw_ev_qk,
            )
            counts["events"] += 1
            if ev.get("document_id"):
                event_doc_links.append((event, ev["document_id"], ev, raw_ev_cm, raw_ev_qk))
            await _added()

        # Supplements (regimen, payload re-encrypted) + their intake history. Reminder
        # events aren't exported; the supplements + intakes are what carry the history, and
        # the reminders are re-created from each schedule once the rows exist (below).
        today = datetime.date.today()
        importer = await session.get(User, actor_user_id) if actor_user_id else None
        # A move-out's copy replaces the original, so it keeps every reminder.
        reminded = (
            {}
            if relocation
            else await _existing_nudges(session, cipher, target_family_id, members, id_map, today)
        )
        rearm: list[tuple[Supplement, DoseSchedule, str]] = []
        # (item, its ledger, the export snapshot's on-hand quantity, its unit) for the supply
        # writes below.
        supply_rows: list[tuple[Supplement, list[_ArchivedEntry], float | None, str]] = []
        for sup in supplements:
            member_id = id_map.get(sup["member_id"])
            if member_id is None:
                continue
            supply_settings, supply_on_hand, supply_ledger = _archive_supply(sup)
            regimen_dose, regimen_dose_unit = _archive_dose(sup)
            supplement = Supplement(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                kind=sup.get("kind", "supplement"),
                active=sup.get("active", True),
                frequency=sup.get("frequency", "daily"),
                is_course=sup.get("is_course", False),
                started_on=(
                    datetime.date.fromisoformat(sup["started_on"])
                    if sup.get("started_on")
                    else None
                ),
                ended_on=datetime.date.fromisoformat(sup["ended_on"])
                if sup.get("ended_on")
                else None,
                schedule_from=(
                    datetime.date.fromisoformat(sup["schedule_from"])
                    if sup.get("schedule_from")
                    else None
                ),
                # Coding system (Tier-0). Version-tolerant: an older archive without the key
                # yields None (fine). The class rides the encrypted payload below.
                code_system=sup.get("code_system"),
                # Version-tolerant: an older archive without the key defaults to processed.
                exclude_from_processing=sup.get("exclude_from_processing", False),
                # Tracking is on exactly when the archive carries supply settings; an archive
                # written before supply tracking imports the item untracked.
                tracks_supply=supply_settings is not None,
                payload_ciphertext=b"",
            )
            # The schedule is the source of truth and `frequency` its derived summary. The
            # archive's schedule is re-validated (`archived_schedule`) and always STORED.
            schedule, lost = archived_schedule(
                sup.get("schedule"), supplement.frequency, supplement.started_on or today
            )
            if lost is not None:
                counts[_SCHEDULE_LOSS_COUNTS[lost]] += 1
            if lost == "zone_dropped":
                # As for an item saved in the app: reminders run in the person's own zone.
                schedule = _with_reminder_zone(schedule, importer.timezone if importer else None)
            name = sup.get("name", "Supplement")
            existing = reminded.get(sup["member_id"])
            if existing and supplement.active and schedule.remind:
                until = supplement.ended_on if supplement.is_course else None
                dosed = {"name": name, "dose": regimen_dose, "dose_unit": regimen_dose_unit}
                nudges = {
                    _nudge(supplement, dosed, today, spec, until, schedule.tz)
                    for spec in reminder_event_specs(
                        schedule, _reminder_start(schedule, supplement.started_on, today)
                    )
                    if until is None or spec.scheduled_for <= until
                }
            else:
                nudges = set()
            if existing and nudges and nudges <= existing:
                schedule = schedule.model_copy(update={"remind": False})
                counts["duplicate_reminders_off"] += 1
            supplement.schedule = schedule.model_dump(mode="json")
            supplement.frequency = derived_frequency(schedule)
            session.add(supplement)
            payload = {
                "name": name,
                "brand": sup.get("brand"),
                "dose": regimen_dose,
                "dose_unit": regimen_dose_unit,
                "form": sup.get("form"),
                "timing": sup.get("timing"),
                "intake_timing": sup.get("intake_timing"),
                "with_food": bool(sup.get("with_food", False)),
                "route": sup.get("route"),
                "prescriber": sup.get("prescriber"),
                "nutrients": sup.get("nutrients"),
                "source_url": sup.get("source_url"),
                "notes": sup.get("notes"),
                # Class and UNII code/display ride Tier-1 in the payload, re-encrypted under the
                # new key.
                "supplement_class": sup.get("supplement_class"),
                "unii_code": sup.get("unii_code"),
                "unii_display": sup.get("unii_display"),
                # Supply settings ride the Tier-1 payload too, as the live write stores them.
                "supply": supply_settings,
            }
            payload = {k: v for k, v in payload.items() if v is not None or k == "name"}
            supplement.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=supplement.aad_context("payload_ciphertext"),
                private=bool(supplement.exclude_from_processing),
            )
            supplement_id_map[sup["id"]] = supplement.id
            supplement_private[supplement.id] = bool(supplement.exclude_from_processing)
            if supply_ledger or supply_on_hand is not None:
                supply_rows.append((supplement, supply_ledger, supply_on_hand, unit_now(payload)))
            # A stopped item has no reminders in the live app either (deactivating clears them).
            if supplement.active and schedule.remind:
                rearm.append((supplement, schedule, name))
            # Span history rides nested, so it re-parents to the new supplement directly.
            # An archive written before spans existed yields [], and the row then behaves
            # exactly as it did before — one span inferred from the date pair, client-side.
            # Immutable period order is separate from the date-sorted viewer array.
            # Older archives have no ordinal: preserve their array order instead.
            periods = sorted(
                enumerate(sup.get("spans") or []), key=lambda pair: pair[1].get("ordinal", pair[0])
            )
            created_at = datetime.datetime.now(datetime.UTC)
            for ordinal, (_, sp) in enumerate(periods):
                if not sp.get("started_on"):
                    continue
                # Preserve creation-time ties, including uncertain paused histories.
                group = sp.get("creation_group", ordinal)
                session.add(
                    SupplementSpan(
                        id=uuid.uuid4(),
                        family_id=target_family_id,
                        member_id=member_id,
                        supplement_id=supplement.id,
                        created_at=created_at + datetime.timedelta(microseconds=group),
                        started_on=datetime.date.fromisoformat(sp["started_on"]),
                        ended_on=(
                            datetime.date.fromisoformat(sp["ended_on"])
                            if sp.get("ended_on")
                            else None
                        ),
                    )
                )
                counts["supplement_spans"] += 1
            counts["supplements"] += 1
            await _added()

        for cl in cycle_logs:
            member_id = id_map.get(cl["member_id"])
            if member_id is None:
                continue
            entry = CycleLog(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                logged_on=datetime.date.fromisoformat(cl["logged_on"]),
                payload_ciphertext=b"",
                # An archive written before this field defaults to false, matching how those
                # rows behaved when they were exported.
                exclude_from_processing=bool(cl.get("exclude_from_processing")),
            )
            session.add(entry)
            payload = {
                "flow": cl.get("flow"),
                "symptoms": cl.get("symptoms") or [],
                "mood": cl.get("mood"),
                "notes": cl.get("notes"),
                "bbt": cl.get("bbt"),
                "lh_test": cl.get("lh_test"),
                "cervical_mucus": cl.get("cervical_mucus"),
                "sexual_activity": cl.get("sexual_activity"),
            }
            entry.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=entry.aad_context("payload_ciphertext"),
                private=bool(entry.exclude_from_processing),
            )
            counts["cycle_logs"] += 1
            await _added()
        await _barrier()  # intakes and reminder events reference supplement ids

        # Re-arm reminders through the one definition the API uses (`set_reminders`), so an
        # imported item nudges exactly as the same schedule saved in the app would.
        for supplement, schedule, name in rearm:
            await set_reminders(
                session,
                supp=supplement,
                schedule=schedule,
                name=name,
                days_before=0,
                principal=principal,
                today=_reminder_start(schedule, supplement.started_on, today),
                until=supplement.ended_on if supplement.is_course else None,
            )

        for it in supplement_intakes:
            supp_id = supplement_id_map.get(it["supplement_id"])
            member_id = id_map.get(it["member_id"])
            if supp_id is None or member_id is None:
                continue
            intake = SupplementIntake(
                id=uuid.uuid4(),
                family_id=target_family_id,
                supplement_id=supp_id,
                member_id=member_id,
                taken_on=datetime.date.fromisoformat(it["taken_on"]),
                taken_at=(
                    datetime.datetime.fromisoformat(it["taken_at"]) if it.get("taken_at") else None
                ),
                status="skipped" if it.get("status") == "skipped" else "taken",
                source=it.get("source", "manual"),
            )
            # The recorded dose, re-encrypted under the new id with its regimen's privacy.
            dose = it.get("dose")
            if isinstance(dose, str) and dose.strip():
                intake.dose_ciphertext = cipher.encrypt(
                    dose.strip().encode(),
                    context=intake.aad_context("dose_ciphertext"),
                    private=supplement_private[supp_id],
                )
            session.add(intake)
            counts["supplement_intakes"] += 1
            await _added()
        # The supply ledger, each entry re-encrypted under its NEW id. The re-created doses carry
        # the import's own instant, so on their own they would all count as taken after the
        # last count: one `rebase` per tracked item at the export's on-hand quantity is stamped
        # by the database clock AFTER those doses are written, so they tie with or
        # precede it and are never subtracted again, while a dose logged from now on is. Every
        # kept entry keeps the instant it was recorded, except those at or after the import (a
        # source clock running ahead), which move to just before it in their own order: the
        # rebase then always outranks every kept count (`_kept_instants`).
        if supply_rows:
            await _barrier()
            imported_at = await _database_now(session)
            for supplement, ledger, on_hand, item_unit in supply_rows:
                for (kind, quantity, _, unit), recorded_at in zip(
                    ledger, _kept_instants([at for _, _, at, _ in ledger], imported_at), strict=True
                ):
                    await _write_event(
                        session, supplement, kind, quantity, cipher, recorded_at, unit=unit
                    )
                    counts["supplement_stock_events"] += 1
                if on_hand is not None:
                    # The rebase is the item's count now, in its unit now.
                    await _write_event(
                        session, supplement, "rebase", on_hand, cipher, imported_at, unit=item_unit
                    )
                    counts["supplement_stock_events"] += 1

        # Sleep nights (Tier-1 times/quality/journal re-encrypted).
        for se in sleep_entries:
            member_id = id_map.get(se["member_id"])
            if member_id is None:
                continue
            await create_sleep_entry(
                session,
                family_id=target_family_id,
                member_id=member_id,
                night_of=datetime.date.fromisoformat(se["night_of"]),
                synced_night_of=datetime.date.fromisoformat(se["synced_night_of"])
                if se.get("synced_night_of")
                else None,
                source=_enum(ObservationSource, se.get("source")) or ObservationSource.manual,
                source_app=se.get("source_app"),
                payload={k: se.get(k) for k in SLEEP_FIELDS if k not in SLEEP_INTERNAL_FIELDS},
                principal=principal,
                origin="archive",
                cipher=cipher,
            )
            counts["sleep_entries"] += 1
            await _added()

        # Food diary (Tier-1 name + already-scaled nutrients re-encrypted).
        # One MealPhoto per distinct archived path (several diary rows share a plate).
        # Archive import is a SECOND ingress for image bytes, so they are re-run through the
        # sanitiser exactly like an upload — otherwise an imported archive could plant a photo
        # with full GPS EXIF and arbitrary dimensions, and the GET endpoint's hardcoded
        # image/jpeg would be a lie. Like an upload's, the original bytes get a warm-only scan
        # — here, per photo, so the CLI, move-out and a zip too big for the HTTP
        # layer's own warm scan are covered too. A hit drops that photo, not the import.
        meal_photo_id_map: dict[str, uuid.UUID] = {}
        counts["meal_photos_dropped_malware"] = 0
        dropped_meal_photos: set[str] = set()  # several diary rows can share one plate
        for fe in food_entries:
            rel = fe.get("meal_photo_path")
            member_id = id_map.get(fe["member_id"])
            if not rel or member_id is None or rel in meal_photo_id_map:
                continue
            if rel in dropped_meal_photos:
                continue
            if rel not in z.namelist():
                continue
            verdict = prepared.meal_verdicts[rel]
            if verdict is not None:
                await record_audit(
                    session,
                    actor_type=principal.actor_type,
                    actor_id=principal.actor_id,
                    action=AuditAction.document_malware_blocked,
                    family_id=target_family_id,
                    resource=str(uuid.uuid4()),
                )
                counts["meal_photos_dropped_malware"] += 1
                dropped_meal_photos.add(rel)
                continue
            sanitized = prepared.meal_images.get(rel)
            if sanitized is None:
                continue  # unreadable in the archive = no photo, never the raw bytes
            photo = MealPhoto(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                logged_on=datetime.date.fromisoformat(fe["logged_on"]),
                meal=_enum(Meal, fe.get("meal")) or Meal.snack,
                image_content_type="image/jpeg",  # never read from the archive
                image_size_bytes=len(sanitized.jpeg),
                image_ciphertext=b"",
            )
            session.add(photo)
            await session.flush()  # the AAD binds the blob to this row
            ciphertext = cipher.encrypt(
                compress_blob(sanitized.jpeg), context=photo.aad_context("image_ciphertext")
            )
            (
                photo.image_storage_backend,
                photo.image_storage_ref,
                photo.image_ciphertext,
            ) = await _place_file(ciphertext)
            meal_photo_id_map[rel] = photo.id
            counts["meal_photos"] += 1
        # "FoodEntry" < "MealPhoto" in mapper class-name order, so a shared flush would insert
        # the child before its parent and violate the FK on Postgres.
        await _barrier()

        for fe in food_entries:
            member_id = id_map.get(fe["member_id"])
            if member_id is None:
                continue
            nutrients = fe.get("nutrients") or {}
            food = FoodEntry(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                logged_on=datetime.date.fromisoformat(fe["logged_on"]),
                meal=_enum(Meal, fe.get("meal")) or Meal.snack,
                position=fe.get("position", 0),
                source=_enum(FoodEntrySource, fe.get("source")) or FoodEntrySource.manual,
                confidence=fe.get("confidence"),
                meal_photo_id=meal_photo_id_map.get(fe.get("meal_photo_path") or ""),
                payload_ciphertext=b"",
            )
            session.add(food)
            food.payload_ciphertext = cipher.encrypt_str(
                json.dumps(
                    {
                        "name": fe.get("name", "Food"),
                        "brand": fe.get("brand"),
                        "quantity": fe.get("quantity", 1),
                        "serving_unit": fe.get("serving_unit", "serving"),
                        # 0, not null, for a nutrient the archive doesn't carry (see export).
                        "nutrients": {k: nutrients.get(k, 0) for k in NUTRIENTS},
                    }
                ),
                context=food.aad_context("payload_ciphertext"),
            )
            counts["food_entries"] += 1
            await _added()

        # Daily nutrition targets (Tier-0; one per member).
        for ng in nutrition_goals:
            member_id = id_map.get(ng["member_id"])
            if member_id is None:
                continue
            session.add(
                NutritionGoal(
                    family_id=target_family_id,
                    member_id=member_id,
                    calorie_target=ng.get("calorie_target", 2000),
                    protein_g=ng.get("protein_g", 100),
                    carbs_g=ng.get("carbs_g", 250),
                    fat_g=ng.get("fat_g", 67),
                    water_target_ml=ng.get("water_target_ml", 2000),
                    dri_preset=ng.get("dri_preset", ""),
                    nutrient_targets=ng.get("nutrient_targets") or {},
                    meals=ng.get("meals"),
                )
            )
            counts["nutrition_goals"] += 1
            await _added()

        # Reusable meals (Tier-0 templates; member link optional — a unit-wide preset).
        for mp in meal_presets:
            session.add(
                MealPreset(
                    family_id=target_family_id,
                    member_id=id_map.get(mp["member_id"]) if mp.get("member_id") else None,
                    name=mp.get("name", "Meal"),
                    meal=_enum(Meal, mp.get("meal")) or Meal.snack,
                    items=mp.get("items"),
                    nutrients=mp.get("nutrients") or {},
                )
            )
            counts["meal_presets"] += 1
            await _added()

        # Pregnancies (Tier-1 note re-encrypted). Before the logs, which reference them.
        for pg in pregnancies:
            member_id = id_map.get(pg["member_id"])
            if member_id is None:
                continue
            pregnancy = Pregnancy(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                due_date=(
                    datetime.date.fromisoformat(pg["due_date"]) if pg.get("due_date") else None
                ),
                last_period_date=(
                    datetime.date.fromisoformat(pg["last_period_date"])
                    if pg.get("last_period_date")
                    else None
                ),
                started_on=datetime.date.fromisoformat(pg["started_on"]),
                active=bool(pg.get("active", True)),
                ended_on=(
                    datetime.date.fromisoformat(pg["ended_on"]) if pg.get("ended_on") else None
                ),
                exclude_from_processing=bool(pg.get("exclude_from_processing", False)),
            )
            session.add(pregnancy)
            preg_priv = bool(pregnancy.exclude_from_processing)
            pregnancy_privacy_map[pregnancy.id] = preg_priv
            if pg.get("notes"):
                pregnancy.notes_ciphertext = cipher.encrypt_str(
                    pg["notes"],
                    context=pregnancy.aad_context("notes_ciphertext"),
                    private=preg_priv,
                )
            if pg.get("id"):
                pregnancy_id_map[pg["id"]] = pregnancy.id
            counts["pregnancies"] += 1
            await _added()
        await _barrier()  # the logs below reference pregnancy ids

        # Kick / contraction logs (Tier-1 count/intensity/notes re-encrypted).
        for pl in pregnancy_logs:
            member_id = id_map.get(pl["member_id"])
            preg_id = pregnancy_id_map.get(pl["pregnancy_id"])
            if member_id is None or preg_id is None:
                continue
            preg_log = PregnancyLog(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                pregnancy_id=preg_id,
                kind=pl.get("kind", "kick_session"),
                started_at=datetime.datetime.fromisoformat(pl["started_at"]),
                ended_at=(
                    datetime.datetime.fromisoformat(pl["ended_at"]) if pl.get("ended_at") else None
                ),
            )
            session.add(preg_log)
            preg_log.payload_ciphertext = cipher.encrypt_str(
                json.dumps({k: pl.get(k) for k in PREGNANCY_LOG_FIELDS}),
                context=preg_log.aad_context("payload_ciphertext"),
                private=pregnancy_privacy_map.get(preg_id, False),
            )
            counts["pregnancy_logs"] += 1
            await _added()

        # Immunisation doses (Tier-1 brand/lot/provider/site/notes re-encrypted).
        for im in immunizations:
            member_id = id_map.get(im["member_id"])
            if member_id is None or not im.get("vaccine_code"):
                continue
            raw_vc = str(im["vaccine_code"])
            imm = Immunization(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                vaccine_code=blind_if_strict(cipher, "vaccine_code", raw_vc),
                dose_number=im.get("dose_number"),
                given_on=(
                    datetime.date.fromisoformat(im["given_on"]) if im.get("given_on") else None
                ),
            )
            session.add(imm)
            if cipher.strict_versioned or any(im.get(k) for k in IMMUNIZATION_FIELDS):
                imm_payload = {k: im.get(k) for k in IMMUNIZATION_FIELDS}
                if cipher.strict_versioned:
                    imm_payload["vaccine_code"] = raw_vc
                imm.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(imm_payload),
                    context=imm.aad_context("payload_ciphertext"),
                )
            counts["immunizations"] += 1
            await _added()

        # Daily journal (Tier-1 text/mood/tags re-encrypted; linked conditions remapped —
        # runs after records, and an id we didn't import is dropped).
        for je in journal_entries:
            member_id = id_map.get(je["member_id"])
            if member_id is None:
                continue
            journal = JournalEntry(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                entry_date=datetime.date.fromisoformat(je["entry_date"]),
                payload_ciphertext=b"",
            )
            session.add(journal)
            je_payload: dict[str, Any] = {
                "text": "" if je.get("encrypted_text") else je.get("text", ""),
                "mood": je.get("mood"),
                "tags": je.get("tags") or [],
                "record_ids": [
                    str(record_id_map[rid])
                    for rid in (je.get("record_ids") or [])
                    if rid in record_id_map
                ],
            }
            if je.get("encrypted_text"):
                je_payload["encrypted_text"] = je["encrypted_text"]
                if je.get("author_user_id"):
                    je_payload["author_user_id"] = je["author_user_id"]
            journal.payload_ciphertext = cipher.encrypt_str(
                json.dumps(je_payload),
                context=journal.aad_context("payload_ciphertext"),
                private=cipher.strict_versioned,
            )
            counts["journal_entries"] += 1
            await _added()

        # DIY hubs: re-encrypted under THIS unit's key; the member,
        # the linked condition and every supplement id inside the tiles are remapped. A
        # layout this version can't read is skipped whole, never half-imported.
        for hb in hubs_in:
            member_id = id_map.get(hb.get("member_id"))
            if member_id is None:
                continue
            try:
                hub_payload = HubPayload.model_validate(
                    {
                        "title": hb.get("title") or "Hub",
                        "template_key": hb.get("template_key"),
                        "default_window": hb.get("default_window") or {"preset": "90d"},
                        "tiles": remap_tiles(hb.get("tiles") or [], supplement_id_map),
                    }
                )
            except ValidationError:
                continue
            old_record = hb.get("record_id")
            mapped_record = record_id_map.get(old_record) if old_record else None
            source_private = False
            if mapped_record is not None:
                source_private = (
                    await session.scalar(
                        select(MedicalRecord.exclude_from_processing).where(
                            MedicalRecord.id == mapped_record,
                            MedicalRecord.family_id == target_family_id,
                            MedicalRecord.member_id == member_id,
                        )
                    )
                    is not False
                )
            hub = Hub(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                record_id=mapped_record,
                inherited_private=(
                    hb.get("inherited_private") is not False
                    or bool(old_record and mapped_record is None)
                    or source_private
                ),
                position=int(hb.get("position") or 0),
                hidden=bool(hb.get("hidden")),
                customized=bool(hb.get("customized", True)),
                version=1,
                payload_ciphertext=b"",
            )
            encrypt_hub_payload(cipher, hub, hub_payload)
            session.add(hub)
            counts["hubs"] += 1
            await _added()

        # Social history (the whole substance payload is Tier-1, re-encrypted).
        for sh in social_histories:
            member_id = id_map.get(sh["member_id"])
            if member_id is None:
                continue
            history = SocialHistory(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                payload_ciphertext=b"",
            )
            session.add(history)
            history.payload_ciphertext = cipher.encrypt_str(
                json.dumps({k: sh.get(k) for k in SOCIAL_HISTORY_FIELDS}),
                context=history.aad_context("payload_ciphertext"),
            )
            counts["social_histories"] += 1
            await _added()

        # Weight + weekly training targets (Tier-0; one of each per member).
        for wg in weight_goals:
            member_id = id_map.get(wg["member_id"])
            if member_id is None or wg.get("target_value") is None:
                continue
            session.add(
                WeightGoal(
                    family_id=target_family_id,
                    member_id=member_id,
                    target_value=wg["target_value"],
                    unit=wg.get("unit", "kg"),
                    start_value=wg.get("start_value"),
                    start_date=(
                        datetime.date.fromisoformat(wg["start_date"])
                        if wg.get("start_date")
                        else None
                    ),
                    target_date=(
                        datetime.date.fromisoformat(wg["target_date"])
                        if wg.get("target_date")
                        else None
                    ),
                    active=bool(wg.get("active", True)),
                )
            )
            counts["weight_goals"] += 1
            await _added()

        for wg in workout_goals:
            member_id = id_map.get(wg["member_id"])
            if member_id is None:
                continue
            session.add(
                WorkoutGoal(
                    family_id=target_family_id,
                    member_id=member_id,
                    weekly_sessions_target=wg.get("weekly_sessions_target", 3),
                    weekly_active_minutes_target=wg.get("weekly_active_minutes_target", 150),
                    weekly_sets_target=wg.get("weekly_sets_target"),
                    weekly_distance_m_target=wg.get("weekly_distance_m_target"),
                    max_hr_override=wg.get("max_hr_override"),
                    resting_hr=wg.get("resting_hr"),
                )
            )
            counts["workout_goals"] += 1
            await _added()

        # Workouts: rebuild session → exercise → set, re-encrypting each row's payload.
        # catalog_item_id isn't carried (unit-local); the exercise name lives in the payload.
        from app.services.exercise import (
            _apply_vendor_summary,
            _route_summary,
        )
        from app.services.oauth_health import PROVIDER_LABELS  # cycle-safe local import
        from app.services.route_import import MAX_ROUTE_POINTS, valid_route_points

        # Three passes (sessions, then exercises, then sets) with a barrier between each:
        # a session and its children must never share a flush (see _barrier).
        imported_workouts: list[tuple[WorkoutSession, dict[str, Any]]] = []
        for w in workouts:
            member_id = id_map.get(w["member_id"])
            if member_id is None:
                continue
            ws = WorkoutSession(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                performed_on=datetime.date.fromisoformat(w["performed_on"]),
                activity_type=w.get("activity_type", "strength_training"),
                status=w.get("status", "completed"),
                started_at=(
                    datetime.datetime.fromisoformat(w["started_at"])
                    if w.get("started_at")
                    else None
                ),
                ended_at=(
                    datetime.datetime.fromisoformat(w["ended_at"]) if w.get("ended_at") else None
                ),
                source=w.get("source", "manual"),
                source_app=w.get("source_app"),
                external_id=w.get("external_id"),
                payload_ciphertext=b"",
            )
            session.add(ws)
            payload, dropped = _workout_payload(w)
            counts["workout_values_dropped"] += dropped
            ws.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=ws.aad_context("payload_ciphertext")
            )
            # An archive is a FILE — hand-editable — so its track goes through the same
            # bounds filter as every other ingest path, and the Tier-0 summary is RECOMPUTED
            # from the surviving fixes rather than trusted from the file (a poisoned
            # total_distance_m would otherwise escape the encryption boundary intact).
            raw_route = w.get("route") or []
            route_truncated = len(raw_route) > MAX_ROUTE_POINTS or (
                bool(raw_route) and w.get("break_count") is None
            )
            points = valid_route_points(raw_route[:MAX_ROUTE_POINTS])
            if points:
                summary = _route_summary(points)
                ws.has_route = True
                ws.total_distance_m = summary["total_distance_m"]
                ws.elevation_gain_m = summary["elevation_gain_m"]
                ws.elevation_loss_m = summary["elevation_loss_m"]
                ws.moving_seconds = summary["moving_seconds"]
                ws.break_count = summary["break_count"]
                route_plaintext = json.dumps({"points": points}).encode()
                ciphertext = cipher.encrypt(
                    compress_blob(route_plaintext), context=ws.route_aad_context("route_ciphertext")
                )
                (
                    ws.route_storage_backend,
                    ws.route_storage_ref,
                    ws.route_ciphertext,
                ) = await _place_file(ciphertext)
                # Imported routes are charged like any other (logical bytes).
                ws.route_size_bytes = len(route_plaintext)
            provider = w.get("source")
            identity = w.get("external_id")
            if (
                isinstance(provider, str)
                and provider in PROVIDER_LABELS
                and isinstance(identity, str)
                and identity.startswith(f"{provider}:")
            ):
                # A provider workout's totals are the vendor's, not the route's: keep the
                # plausible ones. Check the raw length before slicing and the capped-export
                # marker (no break count); neither prefix can stand in for a whole session.
                _apply_vendor_summary(
                    ws,
                    {
                        **_plausible_vendor_totals(w),
                        "route_truncated": route_truncated,
                    },
                )
            elif provider == ObservationSource.health_app and ws.total_distance_m is None:
                # A phone workout whose track gives no distance: the distance its health store gave.
                ws.total_distance_m = _plausible_vendor_totals(w)["total_distance_m"]
            imported_workouts.append((ws, w))
            counts["workouts"] += 1
            await _added()
        await _barrier()  # exercises reference session ids

        imported_exercises: list[tuple[WorkoutExercise, dict[str, Any]]] = []
        for ws, w in imported_workouts:
            for ei, ex in enumerate(w.get("exercises", [])):
                we = WorkoutExercise(
                    id=uuid.uuid4(),
                    session_id=ws.id,
                    catalog_item_id=None,
                    measurement_type=ex.get("measurement_type", "weight_reps"),
                    position=ei,
                    superset_group=ex.get("superset_group"),
                    rest_seconds=ex.get("rest_seconds"),
                    payload_ciphertext=b"",
                )
                session.add(we)
                we.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({"name": ex.get("name", "Exercise"), "note": ex.get("note")}),
                    context=we.aad_context("payload_ciphertext"),
                )
                imported_exercises.append((we, ex))
        await _barrier()  # sets reference exercise ids

        for we, ex in imported_exercises:
            for si, st in enumerate(ex.get("sets", [])):
                wset = WorkoutSet(
                    id=uuid.uuid4(),
                    exercise_id=we.id,
                    position=si,
                    set_type=st.get("set_type", "working"),
                    completed=bool(st.get("completed", True)),
                    payload_ciphertext=b"",
                )
                session.add(wset)
                wset.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(
                        {
                            k: st.get(k)
                            for k in (
                                "weight",
                                "reps",
                                "distance_m",
                                "duration_seconds",
                                "rpe",
                                "rir",
                                "note",
                            )
                        }
                    ),
                    context=wset.aad_context("payload_ciphertext"),
                )

        # Workout routines (Tier-0 templates). catalog_item_id inside the JSON is unit-local,
        # but harmless to keep (the editor falls back to the name); member_id is remapped.
        for rt in workout_routines:
            routine = WorkoutRoutine(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=id_map.get(rt.get("member_id")) if rt.get("member_id") else None,
                name=rt.get("name", "Routine"),
                activity_type=rt.get("activity_type", "strength_training"),
                notes=rt.get("notes"),
                exercises=rt.get("exercises", []),
                shared=bool(rt.get("shared", False)),
            )
            session.add(routine)
            if rt.get("id"):
                routine_id_map[rt["id"]] = routine.id
            counts["workout_routines"] += 1
            await _added()

        # Training plans (Tier-0). Remap member + each day's routine_id to the new ids.
        for pl in workout_plans:
            days = []
            for d in pl.get("days", []):
                rid = d.get("routine_id")
                mapped = routine_id_map.get(rid) if rid else None
                days.append(
                    {"label": d.get("label", ""), "routine_id": str(mapped) if mapped else None}
                )
            session.add(
                WorkoutPlan(
                    family_id=target_family_id,
                    member_id=id_map.get(pl.get("member_id")) if pl.get("member_id") else None,
                    name=pl.get("name", "Plan"),
                    notes=pl.get("notes"),
                    days=days,
                )
            )
            counts["workout_plans"] += 1
            await _added()

        # Record links (direct and whole-collection) remap only to records THIS import
        # created for the SAME person as the target. Each distinct invalid reference is
        # counted, never echoed; old archives omit collection links entirely.
        new_record_member = {
            record_id_map[r["id"]]: id_map.get(r["member_id"])
            for r in records
            if r.get("id") in record_id_map
        }
        counts["record_document_links_dropped"] = 0

        def _linked_records(old_ids: object, member_id: uuid.UUID) -> list[uuid.UUID]:
            linked: list[uuid.UUID] = []
            for old in dict.fromkeys(
                str(i) for i in (old_ids if isinstance(old_ids, list) else [])
            ):
                new = record_id_map.get(old)
                if new is None or new_record_member.get(new) != member_id:
                    counts["record_document_links_dropped"] += 1
                elif new not in linked:
                    linked.append(new)
            return linked

        # A row the archive carried WITHOUT its file (pending or removed at export) imports as
        # metadata only. Any other row without its file is damage (skipped).
        def _damaged(d: dict[str, Any]) -> bool:
            return not _metadata_only(d) and d.get("file_path") not in archive_names

        archive_names = set(z.namelist())
        lost_private = {
            d.get("collection_id")
            for d in documents
            if d.get("exclude_from_processing") and _damaged(d)
        }

        # Document collections (scan studies / uploaded folders) — recreate first so
        # documents can be re-grouped via the remapped ids.
        collection_links: list[tuple[uuid.UUID, list[uuid.UUID]]] = []
        for c in collections:
            member_id = id_map.get(c["member_id"])
            if member_id is None:
                continue
            cdate = c.get("collection_date")
            coll = DocumentCollection(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                name=c.get("name", "Collection"),
                document_type=DocumentType(c.get("document_type", "imaging")),
                collection_date=datetime.date.fromisoformat(cdate) if cdate else None,
                # An archive that doesn't say reads as left out.
                files_left_out=c.get("files_left_out") is not False or c["id"] in lost_private,
            )
            session.add(coll)
            collection_id_map[c["id"]] = coll.id
            collection_links.append(
                (coll.id, _linked_records(c.get("linked_record_ids"), member_id))
            )
            counts["collections"] += 1
            await _added()
        await _barrier()  # documents and collection links reference collection ids
        for coll_id, linked in collection_links:
            for new_rec in linked:
                session.add(
                    RecordDocumentLink(
                        family_id=target_family_id, record_id=new_rec, collection_id=coll_id
                    )
                )
                await _added()

        # Documents (raw bytes re-encrypted) + their record links. A row the archive carried
        # WITHOUT its file (pending or removed at export) imports as metadata only: its own
        # scan state, name, size and links, and file_available=false — no invented bytes, no
        # scan.
        for d in documents:
            member_id = id_map.get(d["member_id"])
            path = d.get("file_path")
            if member_id is None:
                continue
            source_status = d.get("scan_status")
            metadata_only = _metadata_only(d)
            if _damaged(d):
                continue
            raw = b"" if metadata_only else prepared.read(path)
            ddate = d.get("document_date")
            document = Document(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                collection_id=collection_id_map.get(d.get("collection_id")),
                filename=d["filename"],
                display_name=d.get("display_name"),
                content_type=(
                    metadata_content_type(d["filename"], d.get("content_type"))
                    if metadata_only
                    else classify_stored_file(
                        d["filename"], d.get("content_type"), raw[:SIGNATURE_BYTES]
                    ).content_type
                ),
                # No bytes are stored, so none are counted: an archive-supplied size is
                # never trusted for a row without its original.
                size_bytes=0 if metadata_only else len(raw),
                document_type=DocumentType(d["document_type"]),
                document_date=datetime.date.fromisoformat(ddate) if ddate else None,
                exclude_from_processing=d.get("exclude_from_processing", False),
                parse_status=ParseStatus.skipped,
                scan_status=ScanStatus(source_status) if metadata_only else scan_status,
                file_available=not metadata_only,
                content_ciphertext=b"",
            )
            session.add(document)
            if cipher.strict_versioned:
                await persist_and_mask_document_names(
                    session,
                    cipher,
                    document,
                    filename=d["filename"],
                    display_name=d.get("display_name"),
                )
            if not metadata_only:
                if scan_status is ScanStatus.pending:
                    to_scan.append(("document", document.id))
                if cipher.strict_versioned:
                    file_dek = generate_dek()
                    document.wrapped_file_dek = cipher.wrap_file_dek(
                        file_dek,
                        doc_id=document.id,
                        private=bool(document.exclude_from_processing),
                    )
                    session.info.setdefault("pending_file_deks", {})[document.id] = (
                        target_family_id,
                        bytes(file_dek),
                    )
                    ciphertext = encrypt_with_file_dek(
                        file_dek,
                        compress_blob(raw),
                        family_id=str(target_family_id),
                        doc_id=document.id,
                    )
                else:
                    ciphertext = cipher.encrypt(
                        compress_blob(raw), context=document.aad_context("content_ciphertext")
                    )
                document.storage_backend, document.storage_ref, stored = await _place_file(
                    ciphertext
                )
                document.content_ciphertext = stored or b""
            doc_id_map[d["id"]] = document.id
            for new_rec in _linked_records(d.get("linked_record_ids"), member_id):
                session.add(
                    RecordDocumentLink(
                        family_id=target_family_id,
                        record_id=new_rec,
                        document_id=document.id,
                    )
                )
            counts["documents"] += 1
            await _added()
        await _barrier()  # claims reference policy + document ids
        from app.services.measurement import MeasurementValue, write_measurement_value
        from app.services.measurement_units import (
            MeasurementRefusal,
            measurement_ingest_unit,
            prepare_measurement_value,
        )

        # A supplied descriptor is evidence only; the server registry remains authoritative.
        canonical_mismatches = int(
            "measurement_units" in manifest
            and manifest["measurement_units"] != measurement_registry_descriptor()
        )
        # Measurements retain originals and recompute derived fields under the target key.
        for ms in measurements:
            member_id = id_map.get(ms["member_id"])
            if member_id is None:
                continue
            measured_at = datetime.datetime.fromisoformat(ms["measured_at"])
            if measured_at.tzinfo is not None:
                measured_at = measured_at.astimezone(datetime.UTC)
            measurement = Measurement(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                metric_type=MetricType(ms["metric_type"]),
                custom_metric=ms.get("custom_metric"),
                unit=ms.get("unit"),
                original_unit=ms.get("original_unit"),
                measured_at=measured_at,
                source=_enum(ObservationSource, ms.get("source")) or ObservationSource.manual,
                source_app=ms.get("source_app"),
                total_day=(
                    datetime.date.fromisoformat(ms["total_day"]) if ms.get("total_day") else None
                ),
                document_id=doc_id_map.get(ms.get("document_id")),
                value_ciphertext=b"",
            )
            session.add(measurement)
            write_measurement_value(
                cipher,
                measurement,
                mode="archive",
                reading=MeasurementValue(ms.get("value"), ms.get("value2"), ms.get("notes")),
            )
            supplied = {
                key: ms[key]
                for key in (
                    "canonical_value",
                    "canonical_value2",
                    "canonical_unit",
                    "canonical_status",
                    "canonical_version",
                )
                if key in ms
            }
            if supplied:
                try:
                    canonical = prepare_measurement_value(
                        measurement.metric_type,
                        ms.get("value"),
                        ms.get("value2"),
                        measurement_ingest_unit(measurement.metric_type, measurement.unit),
                    )
                    expected = {key: getattr(canonical, key) for key in supplied}
                except MeasurementRefusal:
                    expected = {
                        "canonical_value": None,
                        "canonical_value2": None,
                        "canonical_unit": None,
                        "canonical_status": "unconvertible",
                        "canonical_version": MEASUREMENT_REGISTRY_VERSION,
                    }
                canonical_mismatches += any(
                    value != expected[key] for key, value in supplied.items()
                )
            counts["measurements"] += 1
            await _added()

        for linked_event, old_doc_id, ev_raw, raw_ev_cm, raw_ev_qk in event_doc_links:
            linked_event.document_id = doc_id_map.get(old_doc_id)
            if linked_event.document_id is None and source_privacy["document_id"].get(
                old_doc_id, False
            ):
                linked_event.exclude_from_processing = True
            if await effective_private(session, linked_event):
                _encrypt_into(
                    cipher,
                    linked_event,
                    EventContent(
                        title=ev_raw["title"],
                        notes=ev_raw.get("notes"),
                        location=ev_raw.get("location"),
                        screening_key=ev_raw.get("screening_key"),
                    ),
                    private=True,
                    raw_custom_metric=raw_ev_cm,
                    raw_questionnaire_key=raw_ev_qk,
                )

        # Insurance claims + out-of-pocket expenses (Tier-1 amounts re-encrypted; member/
        # policy/claim/document links remapped to the new ids). Run after documents so the
        # doc links resolve; claims before expenses so claim links resolve.
        for clm in insurance_claims:
            claim = InsuranceClaim(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=id_map.get(clm["member_id"]) if clm.get("member_id") else None,
                policy_id=policy_id_map.get(clm["policy_id"]) if clm.get("policy_id") else None,
                document_id=doc_id_map.get(clm["document_id"]) if clm.get("document_id") else None,
                service_date=(
                    datetime.date.fromisoformat(clm["service_date"])
                    if clm.get("service_date")
                    else None
                ),
                status=clm.get("status") or "submitted",
                payload_ciphertext=b"",
            )
            session.add(claim)
            payload = {
                k: clm[k] for k in CLAIM_TIER1 if clm.get(k) is not None and clm.get(k) != ""
            }
            claim.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=claim.aad_context("payload_ciphertext")
            )
            if clm.get("id"):
                claim_id_map[clm["id"]] = claim.id
            counts["insurance_claims"] += 1
            await _added()
        await _barrier()  # expenses reference claim ids

        for exp in medical_expenses:
            if not exp.get("expense_date"):
                continue
            expense = MedicalExpense(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=id_map.get(exp["member_id"]) if exp.get("member_id") else None,
                policy_id=policy_id_map.get(exp["policy_id"]) if exp.get("policy_id") else None,
                claim_id=claim_id_map.get(exp["claim_id"]) if exp.get("claim_id") else None,
                document_id=doc_id_map.get(exp["document_id"]) if exp.get("document_id") else None,
                expense_date=datetime.date.fromisoformat(exp["expense_date"]),
                category=exp.get("category") or "other",
                reimbursable=bool(exp.get("reimbursable")),
                payload_ciphertext=b"",
            )
            session.add(expense)
            payload = {
                k: exp[k] for k in EXPENSE_TIER1 if exp.get(k) is not None and exp.get(k) != ""
            }
            expense.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=expense.aad_context("payload_ciphertext")
            )
            counts["medical_expenses"] += 1
            await _added()

        # Lab panels + their analyte results (re-encrypted).
        for p in lab_panels:
            member_id = id_map.get(p["member_id"])
            if member_id is None:
                continue
            raw_pt = p.get("panel_type", "custom")
            panel = LabPanel(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                document_id=doc_id_map.get(p.get("document_id")) if p.get("document_id") else None,
                panel_type=blind_if_strict(cipher, "panel_type", raw_pt),
                collected_on=datetime.date.fromisoformat(p["collected_on"]),
                fasting=p.get("fasting", False),
                source=_enum(ObservationSource, p.get("source")) or ObservationSource.lab_import,
                # A panel read from a private document is private too, whatever the
                # archive says of the panel itself.
                exclude_from_processing=bool(p.get("exclude_from_processing", False))
                or bool(
                    p.get("document_id")
                    and source_privacy["document_id"].get(p["document_id"], False)
                ),
                panel_name_ciphertext=b"",
            )
            session.add(panel)
            if "id" in p:
                panel_id_map[p["id"]] = panel.id
            panel_priv = bool(panel.exclude_from_processing)
            if cipher.strict_versioned:
                panel.panel_name_ciphertext = cipher.encrypt_str(
                    json.dumps({"panel_name": p.get("panel_name", ""), "panel_type": raw_pt}),
                    context=panel.aad_context("panel_name_ciphertext"),
                    private=panel_priv,
                )
            else:
                panel.panel_name_ciphertext = cipher.encrypt_str(
                    p.get("panel_name", ""),
                    context=panel.aad_context("panel_name_ciphertext"),
                    private=panel_priv,
                )
            if p.get("lab_name"):
                panel.lab_name_ciphertext = cipher.encrypt_str(
                    p["lab_name"],
                    context=panel.aad_context("lab_name_ciphertext"),
                    private=panel_priv,
                )
            if p.get("notes"):
                panel.notes_ciphertext = cipher.encrypt_str(
                    p["notes"], context=panel.aad_context("notes_ciphertext"), private=panel_priv
                )
            await _barrier()
            for res in p.get("results", []):
                raw_analyte = res.get("analyte", "custom")
                result = LabResult(
                    id=uuid.uuid4(),
                    panel_id=panel.id,
                    family_id=target_family_id,
                    member_id=member_id,
                    analyte=blind_if_strict(cipher, "analyte", raw_analyte),
                    collected_on=panel.collected_on,
                    data_ciphertext=b"",
                )
                session.add(result)
                if "id" in res:
                    result_id_map[res["id"]] = result.id
                # The archive writes every row's RESOLVED flag; only one the person recorded
                # from the report (`flag_source: "user"`) imports as recorded. Any other row
                # (including one from an archive older than `flag_source`) imports as
                # automatic, so its flag is re-derived instead of frozen. `_result_data` keeps
                # a known `ref_source` only while the row carries a range.
                recorded = None
                if res.get("flag_source") == "user":
                    try:
                        recorded = ResultFlag(res.get("flag"))
                    except ValueError:  # an unknown flag (hand-edited archive): automatic
                        recorded = None
                payload = _result_data(
                    ResultInput(
                        analyte=raw_analyte,
                        value=res.get("value"),
                        value_text=res.get("value_text"),
                        unit=res.get("unit"),
                        ref_low=res.get("ref_low"),
                        ref_high=res.get("ref_high"),
                        ref_text=res.get("ref_text"),
                        ref_source=res.get("ref_source"),
                        flag=recorded,
                        notes=res.get("notes"),
                    )
                )
                result.data_ciphertext = cipher.encrypt_str(
                    json.dumps(payload),
                    context=result.aad_context("data_ciphertext"),
                    private=panel_priv,
                )
            counts["lab_panels"] += 1
            await _added()

        await _barrier()
        counts["record_explanations"] = await import_explanations(
            session,
            explanations,
            target_family_id,
            {
                "record": record_id_map,
                "document": doc_id_map,
                "lab_panel": panel_id_map,
                "lab_result": result_id_map,
                "supplement": supplement_id_map,
                "member": id_map,
                "collection": collection_id_map,
            },
            cipher,
        )

        # Health-history intake submissions (Tier-1 answers re-encrypted; the
        # review status + provenance ride Tier-0 so an applied submission stays
        # applied and a pending one stays reviewable).
        for sub in intake_submissions:
            member_id = id_map.get(sub["member_id"])
            if member_id is None:
                continue
            submission = IntakeSubmission(
                id=uuid.uuid4(),
                family_id=target_family_id,
                member_id=member_id,
                status=sub.get("status") or "pending",
                source=sub.get("source") or "local",
                applied_at=(
                    datetime.datetime.fromisoformat(sub["applied_at"])
                    if sub.get("applied_at")
                    else None
                ),
                answers_ciphertext=b"",
            )
            session.add(submission)
            submission.answers_ciphertext = cipher.encrypt_str(
                json.dumps(sub.get("answers") or {}),
                context=submission.aad_context("answers_ciphertext"),
            )
            counts["intake_submissions"] += 1
            await _added()

    await _store_files()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.data_import,
        family_id=target_family_id,
        reason=(
            f"portable archive import: {counts['members']} members, {counts['records']} records, "
            f"{counts['measurements']} measurements, {counts['documents']} documents, "
            f"{counts['lab_panels']} lab panels; canonical mismatches: {canonical_mismatches}"
        ),
    )
    # Imported measurements bypassed the normal write path, so their rollup buckets do not
    # exist. Declare the cache untrustworthy rather than leaving a chart unable to tell
    # "no rollup" from "no data" — the family's next chart reads rebuild it,
    # and until then the clients honestly stay on raw readings.
    if counts.get("measurements"):
        await mark_rollups_stale(session, target_family_id)
    # The archive records who its exporter's own "self" was; the import still creates everyone
    # as a managed person (is_self=False), so this is only a *suggestion* the caller can offer
    # ("is this you?"). Ambiguous archives (none, or several) suggest nothing.
    selves = [m for m in members if m.get("is_self")]
    # Stage scan intents after the final flush. The transaction owner must call
    # commit_and_run_followups: only its successful root commit permits ARQ enqueueing
    # or inline/fallback scanning in fresh Sessions. Queue delay is not the commit fence.
    if to_scan:
        if deferred_scans is not None:
            # Departure callers dispatch only after committing their family cut.
            # Pending rows remain quarantined, and the sweep recovers missed jobs.
            deferred_scans.extend(to_scan)
        else:
            await session.flush()  # persist imported rows before staging their scan intents
            scan_with = scanner or get_scanner()
            for kind, file_id in to_scan:
                await dispatcher.scan_file(session, kind, file_id, scanner=scan_with)
    await admit_import_growth(
        session, quota_start, actor_user_id=actor_user_id, relocation=relocation
    )
    return ArchiveImportOutcome(
        counts=counts,
        created_member_ids=created_member_ids,
        suggested_self_member_id=id_map.get(selves[0]["id"]) if len(selves) == 1 else None,
    )


async def import_portable_archive(
    session: AsyncSession,
    target_family_id: uuid.UUID,
    zip_bytes: bytes | IO[bytes],
    principal: Principal,
    scanner: MalwareScanner | None = None,
    *,
    dispatcher: TaskDispatcher,
    cipher: FamilyCipher | None = None,
    deferred_scans: list[tuple[str, uuid.UUID]] | None = None,
    meal_photo_scans: dict[str, MalwareFound | None] | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> ArchiveImportOutcome:
    """Prepare outside the write transaction, then apply with the current family key."""
    from app.security.boundary import require_recovery_preparation_phase

    require_recovery_preparation_phase(session)
    await session.rollback()
    with await prepare_portable_import(
        zip_bytes, scanner or get_scanner(), family_id=target_family_id
    ) as prepared:
        return await apply_portable_import(
            session,
            target_family_id,
            prepared,
            principal,
            dispatcher=dispatcher,
            scanner=scanner,
            cipher=cipher,
            deferred_scans=deferred_scans,
            actor_user_id=actor_user_id,
        )


def _markdown_code_span(value: str) -> str:
    """User text as one inert Markdown code span: line breaks collapse to spaces
    and the fence outgrows any backtick run, so no image, link, heading or HTML can render."""
    line = " ".join(str(value).split())
    fence = "`" * (max((len(run) for run in re.findall(r"`+", line)), default=0) + 1)
    pad = " " if not line or line[0] == "`" or line[-1] == "`" else ""
    return f"{fence}{pad}{line}{pad}{fence}"


def _unreadable_days_note(manifest: dict[str, Any]) -> str:
    days = manifest.get("unreadable_days") or []
    if not days:
        return ""
    kinds = {"journal_entries": "journal", "cycle_logs": "cycle"}
    lines = "".join(
        f"- {d['date']}, {kinds[d['dataset']]}, {_markdown_code_span(d['person'])}\n" for d in days
    )
    return (
        "## Days that are not included\n\n"
        "The entries saved for these days could not be opened, so they are not in this "
        f"archive:\n\n{lines}\n"
    )


def _render_readme(manifest: dict[str, Any]) -> str:
    c = manifest["counts"]
    return (
        f"# DossierMD data archive\n\n"
        f"**{_markdown_code_span(manifest['family']['name'])}** — exported "
        f"{manifest['created_at']}\n\n"
        f"This archive is a self-contained, decrypted copy of the data this "
        f"export was authorized to contain. It is designed to **outlive the software**: open "
        f"`index.html` in any web browser to browse everything offline, with no "
        f"server and no internet.\n\n"
        + (
            "Model configuration was not checked for some saved explanations. "
            "These are preserved historical copies, not current results.\n\n"
            if manifest.get("explanation_notices", {}).get("generation_verification_unavailable", 0)
            else ""
        )
        + (
            "Health-history questionnaires were not included because this export was not authorized to contain them.\n\n"
            if manifest.get("dataset_omissions", {}).get("intake_submissions") == "not_authorized"
            else "No health-history questionnaires are included in this archive.\n\n"
            if "dataset_omissions" in manifest and not c.get("intake_submissions", 0)
            else ""
        )
        + _unreadable_days_note(manifest)
        + f"## What's inside\n\n"
        f"- `index.html` — offline viewer (just open it).\n"
        f"- `viewer/` — the offline app that `index.html` runs, plus a copy of your "
        f"data for it to read. Your data itself is `data/` + `documents/`: you can "
        f"delete `viewer/` and the archive still opens elsewhere and re-imports fine.\n"
        f"- `data/*.json` — structured data, one file per resource type "
        f"(open formats, machine-readable).\n"
        f"- `documents/` — the original uploaded files (PDFs, reports, scans), "
        f"organised by person.\n"
        f"- `photos/` — profile photos.\n"
        f"- `fhir/bundle.json` — an HL7 FHIR Bundle for importing into other "
        f"health systems.\n"
        f"- `manifest.json` — format `{manifest['format']}` "
        f"(schema v{manifest['schema_version']}).\n\n"
        f"## Contents\n\n"
        f"- {c['members']} people, {c['relationships']} relationships\n"
        f"- {c['records']} medical records\n"
        f"- {c['measurements']} measurements, {c.get('lab_panels', 0)} lab panels\n"
        f"- {c.get('workouts', 0)} workouts\n"
        f"- {c.get('sleep_entries', 0)} sleep nights, {c.get('food_entries', 0)} food-diary "
        f"entries, {c.get('journal_entries', 0)} journal entries\n"
        f"- {c.get('immunizations', 0)} immunisations, {c.get('pregnancies', 0)} pregnancies\n"
        f"- {c['events']} calendar events\n"
        f"- {c['documents']} documents, {c['photos']} photos\n\n"
        f"## Re-importing\n\n"
        f"This archive opens offline. An instance operator can merge it with "
        f"`dossiermd import-archive --family <id> --in this.zip`. The command needs the target "
        f"family's recovery phrase.\n\n"
        f"Archive merge is additive and is not encrypted-backup restore. "
        f"It re-encrypts the data under the target unit's key, so it works across versions.\n\n"
        f"An optional archive passphrase protects the downloaded archive; it is separate "
        f"from your recovery phrase. A forgotten archive passphrase cannot be recovered.\n\n"
        f"The protected download is an encrypted .enc file. To open it, use the unlock page "
        f"on a computer: it gives you back the ZIP, with no internet and no DossierMD server. "
        f"Save the page from Your data and keep it with the file.\n\n"
        f"This copy can contain authorised private records. Private journals are limited "
        f"to those the requester can access. Words that a person's own device sealed can be "
        f"read here only when that person downloaded the archive in a DossierMD app, which adds "
        f"them on the device. Otherwise the entry says it is sealed. Store it securely.\n"
    )
