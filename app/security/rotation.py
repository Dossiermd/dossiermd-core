"""Key-lifecycle operations: KMS master-key rewrap-all, and per-family DEK rotation.

Two distinct, deliberately-separated jobs (see ``SECURITY.md`` — the ``key_version``
column anticipated exactly this):

* **Master-key rewrap** (:func:`rewrap_all`) — rotate the *KMS master key* that wraps
  every family's DEK. It unwraps each wrapped blob with the OLD master key and
  re-wraps it with the NEW one. The DEK itself never changes, so **no Tier-1 field is
  touched** — only the small wrapped-key blobs (family DEKs, stored TOTP secrets and
  Email-in address tokens). This is the cheap, safe rotation you do when the
  master key is compromised or on a schedule.

* **Per-family DEK rotation** (:func:`rotate_family_dek`) — generate a BRAND-NEW DEK for
  one family and re-encrypt **every Tier-1/2 field** of that family under it (records,
  measurements, documents, labs, events, supplements, sleep, doses, assessments,
  nutrition, workouts, photos, routes, rollups, …). This is the heavy rotation you do
  after a co-member departs or a DEK leak is suspected. It is all-or-nothing: everything
  happens in the caller's single transaction, so a failure rolls the whole thing back and
  the family stays fully readable under its old DEK.

Both re-encryptions go through the audited crypto boundary for the read side. The AAD of
every encrypted field is bound to that row's own id (``record:<id>`` etc.), which is
stable across a rotation — so re-encryption is purely decrypt-old / encrypt-new with the
same context.
"""

from __future__ import annotations

import base64
import binascii
import os
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import delete, null, or_, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.annotation import MeasurementAnnotation
from app.models.api_key import PersonalAccessToken
from app.models.assessment import Assessment
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant
from app.models.care_provider import CareProvider
from app.models.checkin import DailyCheckin
from app.models.cycle import CycleLog
from app.models.document import Document
from app.models.dose import DoseLog
from app.models.embedding import DocumentChunk, RecordChunk
from app.models.episode import Episode
from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.models.genetics import GeneticVariant
from app.models.hub import Hub
from app.models.immunization import Immunization
from app.models.import_run import ImportRun
from app.models.inbound_mail import InboundAddress, InboundMessage
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.models.intake import IntakeSubmission
from app.models.integration import Integration
from app.models.journal import JournalEntry
from app.models.lab import LabPanel, LabResult
from app.models.lifestyle import SocialHistory
from app.models.mcp_connector import McpToken
from app.models.measurement import Measurement, MeasurementChunk, MeasurementDailyRollup
from app.models.metric_range import MetricRange
from app.models.newborn import NewbornLog
from app.models.nutrition import FoodEntry, MealPhoto
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation
from app.models.schedule import CalendarEvent
from app.models.share import SharedRecord
from app.models.sleep import SleepEntry
from app.models.stand_test import StandTest
from app.models.supplement import Supplement, SupplementIntake, SupplementStockEvent
from app.models.treatment import TreatmentCycle
from app.models.user import User
from app.security import recovery
from app.security.boundary import (
    CURRENT_KEY_VERSION,
    CUSTODY_TNO_V3,
    compute_pub_vault_mac,
    invalidate_family_ciphers,
    open_family_cipher,
    prepared_recovery_wrap,
)
from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
    SLOT_PRIVATE,
    SLOT_STANDARD,
    FamilyCipher,
    PrivateSlotUnavailableError,
    _CipherLease,
    decrypt_with_file_dek,
    encrypt_with_file_dek,
    generate_dek,
    wrap_key_to_xwing,
)
from app.security.field_aad import field_aad
from app.security.key_commitment import commit_private, commit_standard
from app.security.kms import KMS, KMSBusy, VaultKMS, get_kms, is_integrity_failure
from app.security.kms_preparation import OperatorPacer
from app.security.locks import (
    _LEASES,
    acquire_family_crypto_lock,
    acquire_family_crypto_locks,
    transaction_scopes,
)
from app.security.opaque import wrap_recovery_v4
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import XWING_PK_LEN, xwing_keygen_derand
from app.services.blobstore import BACKEND_DB, get_blob_store, new_ref
from app.services.inbound_mail.addresses import InvalidTokenFrame, token_from_frame

_REWRAP_BATCH = 200
# Rows a DEK rotation holds in memory at a time. asyncpg's cursor fetches at least 50 at once,
# so a smaller number would not lower the bound.
_REENCRYPT_BATCH = 200

# rotate_family_dek stashes the OLD blob-store refs it superseded here, on the session,
# so the caller can delete them AFTER a successful commit (fs writes aren't transactional,
# so deleting old ciphertext before commit would lose data on a rollback). Drain with
# purge_rotation_blobs(session).
_STALE_BLOB_REFS_KEY = "rotation_stale_blob_refs"


def _family_aad(family_id: uuid.UUID) -> bytes:
    # MUST match app.security.boundary._aad / the KMS wrap AAD used at provisioning.
    return f"family:{family_id}".encode()


# --- The encrypted-model registry (per-family DEK rotation) -----------------
#
# ONE declarative list of every model that stores a family-DEK-encrypted field, so DEK
# rotation stays maintainable: when you add an encrypted field/model, add it here (the
# regression test in tests/test_scaling_crypto.py asserts the registry stays in sync with
# the *_ciphertext columns declared on the models). Each field's AAD context is
# ``field_aad(aad_prefix, row_id, column)`` — matching that model's ``aad_context(column)``
# (verified against the model definitions), and stable across rotation because the row id
# doesn't change.


@dataclass(frozen=True)
class _Field:
    attr: str  # the *_ciphertext column name
    aad_prefix: str  # AAD context == f"{aad_prefix}:{row.id}"
    # For a blob field that may be offloaded to the external store (DM_BLOB_BACKEND=fs),
    # the names of the row's storage-backend + storage-ref columns. When set and the row's
    # backend is "fs", the ciphertext lives in the blob store (the DB column is empty) and
    # must be re-encrypted through the store, not the column. None → always a DB column.
    backend_col: str | None = None
    ref_col: str | None = None


def _family_scope(model: Any, fid: uuid.UUID) -> Any:
    return model.family_id == fid


@dataclass(frozen=True)
class EncryptedModel:
    """One model carrying family-DEK-encrypted fields, and how to find its rows."""

    model: type
    fields: tuple[_Field, ...]
    # Where-clause builder scoping the model's rows to a family. Defaults to a direct
    # ``family_id`` match; child models (no family_id of their own) scope via a parent.
    scope: Callable[[Any, uuid.UUID], Any] = field(default=_family_scope)


def _workout_exercise_scope(model: Any, fid: uuid.UUID) -> Any:
    return model.session_id.in_(select(WorkoutSession.id).where(WorkoutSession.family_id == fid))


def _workout_set_scope(model: Any, fid: uuid.UUID) -> Any:
    return model.exercise_id.in_(
        select(WorkoutExercise.id).where(
            WorkoutExercise.session_id.in_(
                select(WorkoutSession.id).where(WorkoutSession.family_id == fid)
            )
        )
    )


def _assistant_message_scope(model: Any, fid: uuid.UUID) -> Any:
    return model.thread_id.in_(select(AssistantThread.id).where(AssistantThread.family_id == fid))


# The full registry. Family-scoped models first, then parent-scoped child models.
ENCRYPTED_MODELS: tuple[EncryptedModel, ...] = (
    EncryptedModel(
        MedicalRecord,
        (
            _Field("title_ciphertext", "record"),
            _Field("body_ciphertext", "record"),
            _Field("concept_ciphertext", "record"),
            _Field("details_ciphertext", "record"),
        ),
    ),
    EncryptedModel(
        RecordExplanation,
        (
            _Field("request_ciphertext", "record_explanation"),
            _Field("payload_ciphertext", "record_explanation"),
        ),
    ),
    EncryptedModel(
        Measurement,
        (
            _Field("value_ciphertext", "measurement"),
            _Field("notes_ciphertext", "measurement"),
            _Field("canonical_value_ciphertext", "measurement_canonical"),
        ),
    ),
    EncryptedModel(MeasurementDailyRollup, (_Field("payload_ciphertext", "measurement_rollup"),)),
    # Packed device time-series days — PRIMARY data (raw rows deleted after packing),
    # never a droppable cache: must re-encrypt on rotation like any Tier-1 field.
    EncryptedModel(MeasurementChunk, (_Field("payload_ciphertext", "measurement_chunk"),)),
    EncryptedModel(
        MeasurementAnnotation,
        (
            _Field("note_ciphertext", "measurement_annotation"),
            _Field("custom_metric_ciphertext", "measurement_annotation"),
        ),
    ),
    # A custom series name on a tno_v3 vault (the column beside it holds the blind index).
    EncryptedModel(MetricRange, (_Field("custom_metric_ciphertext", "metric_range"),)),
    # A staged import preview and its raw-value-bearing parser messages. Both AAD-bound to
    # `import_run:<id>` (ImportRun.aad_context), so rotation is a plain decrypt-old/
    # encrypt-new. A completed run's staged payload is b"" and is skipped by the
    # `if not blob: continue` guard in _reencrypt_model.
    EncryptedModel(
        ImportRun,
        (
            _Field("staged_ciphertext", "import_run"),
            _Field("errors_ciphertext", "import_run"),
        ),
    ),
    EncryptedModel(SocialHistory, (_Field("payload_ciphertext", "social_history"),)),
    EncryptedModel(JournalEntry, (_Field("payload_ciphertext", "journal_entry"),)),
    EncryptedModel(
        CalendarEvent,
        (
            _Field("title_ciphertext", "event"),
            _Field("notes_ciphertext", "event"),
            _Field("location_ciphertext", "event"),
        ),
    ),
    EncryptedModel(
        Document,
        (
            _Field(
                "content_ciphertext",
                "document",
                backend_col="storage_backend",
                ref_col="storage_ref",
            ),
            _Field("text_ciphertext", "document"),
            _Field("extraction_metadata_ciphertext", "document"),
            # The LLM second reader's stored candidates (app/services/extract_llm.py) — same
            # DEK + AAD as the text, so rotation must re-encrypt it too or a rotated family's
            # review would fail to decode them.
            _Field("llm_candidates_ciphertext", "document"),
            _Field("filename_ciphertext", "document"),
            _Field("wrapped_file_dek", "file_dek"),
        ),
    ),
    EncryptedModel(
        LabPanel,
        (
            _Field("panel_name_ciphertext", "labpanel"),
            _Field("lab_name_ciphertext", "labpanel"),
            _Field("notes_ciphertext", "labpanel"),
        ),
    ),
    EncryptedModel(LabResult, (_Field("data_ciphertext", "labresult"),)),
    EncryptedModel(Supplement, (_Field("payload_ciphertext", "supplement"),)),
    EncryptedModel(SupplementIntake, (_Field("dose_ciphertext", "supplement_intake"),)),
    EncryptedModel(
        SupplementStockEvent, (_Field("quantity_ciphertext", "supplement_stock_event"),)
    ),
    EncryptedModel(FoodEntry, (_Field("payload_ciphertext", "food_entry"),)),
    EncryptedModel(
        MealPhoto,
        (
            _Field(  # may be fs/s3-offloaded, like the member profile photo
                "image_ciphertext",
                "meal-photo",
                backend_col="image_storage_backend",
                ref_col="image_storage_ref",
            ),
        ),
    ),
    # Email in: the raw forwarded email (may be fs/s3-offloaded, like a meal photo) and its
    # encrypted summary, both AAD-bound to `inbound:<id>` (InboundMessage.aad_context). A purged
    # item has NULL columns and is skipped by the `if not blob` guard.
    EncryptedModel(
        InboundMessage,
        (
            _Field(
                "raw_ciphertext",
                "inbound",
                backend_col="raw_storage_backend",
                ref_col="raw_storage_ref",
            ),
            _Field("summary_ciphertext", "inbound"),
        ),
    ),
    EncryptedModel(SleepEntry, (_Field("payload_ciphertext", "sleep"),)),
    EncryptedModel(DoseLog, (_Field("payload_ciphertext", "dose_log"),)),
    EncryptedModel(Episode, (_Field("payload_ciphertext", "episode"),)),
    EncryptedModel(CareProvider, (_Field("payload_ciphertext", "care_provider"),)),
    EncryptedModel(InsurancePolicy, (_Field("payload_ciphertext", "insurance_policy"),)),
    EncryptedModel(InsuranceClaim, (_Field("payload_ciphertext", "insurance_claim"),)),
    EncryptedModel(MedicalExpense, (_Field("payload_ciphertext", "medical_expense"),)),
    EncryptedModel(NewbornLog, (_Field("payload_ciphertext", "newborn_log"),)),
    EncryptedModel(GeneticVariant, (_Field("payload_ciphertext", "genetic_variant"),)),
    EncryptedModel(TreatmentCycle, (_Field("payload_ciphertext", "treatment_cycle"),)),
    EncryptedModel(CycleLog, (_Field("payload_ciphertext", "cycle"),)),
    EncryptedModel(DailyCheckin, (_Field("payload_ciphertext", "daily_checkin"),)),
    EncryptedModel(Hub, (_Field("payload_ciphertext", "hub"),)),
    EncryptedModel(StandTest, (_Field("payload_ciphertext", "stand_test"),)),
    EncryptedModel(Assessment, (_Field("payload_ciphertext", "assessment"),)),
    EncryptedModel(IntakeSubmission, (_Field("answers_ciphertext", "intake_submission"),)),
    EncryptedModel(Immunization, (_Field("payload_ciphertext", "immunization"),)),
    EncryptedModel(Pregnancy, (_Field("notes_ciphertext", "pregnancy"),)),
    EncryptedModel(PregnancyLog, (_Field("payload_ciphertext", "pregnancy_log"),)),
    EncryptedModel(Integration, (_Field("credentials_ciphertext", "integration"),)),
    EncryptedModel(AssistantThread, (_Field("title_ciphertext", "assistant_thread"),)),
    EncryptedModel(
        WorkoutSession,
        (
            _Field("payload_ciphertext", "workout_session"),
            _Field(  # distinct AAD from the payload; may be fs-offloaded
                "route_ciphertext",
                "workout_route",
                backend_col="route_storage_backend",
                ref_col="route_storage_ref",
            ),
        ),
    ),
    EncryptedModel(
        FamilyMember,
        (
            _Field(
                "photo_ciphertext",
                "member-photo",
                backend_col="photo_storage_backend",
                ref_col="photo_storage_ref",
            ),
            _Field("display_name_ciphertext", "member"),
        ),
    ),
    # --- child models (no family_id — scoped via their parent) --------------
    EncryptedModel(
        WorkoutExercise,
        (_Field("payload_ciphertext", "workout_exercise"),),
        scope=_workout_exercise_scope,
    ),
    EncryptedModel(
        WorkoutSet,
        (_Field("payload_ciphertext", "workout_set"),),
        scope=_workout_set_scope,
    ),
    EncryptedModel(
        AssistantMessage,
        (
            _Field("content_ciphertext", "assistant_message"),
            _Field("citations_ciphertext", "assistant_message"),
        ),
        scope=_assistant_message_scope,
    ),
)

# NOTE (intentionally NOT in the generic registry, handled specially in rotate_family_dek):
#  * SharedRecord.payload_ciphertext is encrypted under a per-share CEK (not the family
#    DEK); only the CEK's *wrapping* (cek_wrapped_owner / cek_wrapped_recipient) is under
#    the DEK, so we re-wrap those (see _rewrap_shared_ceks) and leave the payload alone.
#  * RecordChunk / DocumentChunk are derived RAG cache; we drop them (a reindex rebuilds
#    them under the new DEK) rather than re-encrypt (see _drop_rag_chunks).
#  * User.totp_secret is wrapped under the KMS MASTER key, not a family DEK — it belongs
#    to master-key rotation (rewrap_all_totp_secrets), not DEK rotation.


def encrypted_models() -> tuple[EncryptedModel, ...]:
    """The registry of models re-encrypted on a per-family DEK rotation (maintenance
    seam + what the regression test checks against the models' declared columns)."""
    return ENCRYPTED_MODELS


async def _existing_tables(session: AsyncSession) -> set[str]:
    """Table names present in the connected DB — so rotation skips a model whose table
    isn't there (a test harness without pgvector, or a not-yet-migrated rollup table)
    instead of poisoning the transaction with a 'no such table' error."""

    def _names(sync_session: Any) -> set[str]:
        return set(sa_inspect(sync_session.connection()).get_table_names())

    return set(await session.run_sync(_names))


def _is_private_slot(blob: bytes) -> bool:
    return len(blob) >= 2 and blob[0] in (ENVELOPE_V2_1, ENVELOPE_V3) and blob[1] == SLOT_PRIVATE


@asynccontextmanager
async def _streamed(session: AsyncSession, statement: Any) -> AsyncIterator[Any]:
    """The statement's rows, ``_REENCRYPT_BATCH`` in memory at a time. The cursor reads one
    snapshot, so rows the caller updates on the way are not returned again."""
    rows = await session.stream(statement.execution_options(yield_per=_REENCRYPT_BATCH))
    try:
        yield rows
    finally:
        await rows.close()


async def _reencrypt_model(
    session: AsyncSession,
    spec: EncryptedModel,
    family_id: uuid.UUID,
    old: FamilyCipher,
    new: FamilyCipher,
    *,
    stale_refs: list[str],
    new_refs: list[str],
) -> int:
    """Re-encrypt one model's ciphertext columns old→new. Reads via a column select
    (never touches deferred attributes on a loaded instance, which would trigger a
    forbidden async lazy-load) and writes via a per-row UPDATE.

    Rows arrive in batches from one cursor, so memory does not grow with the family. A column
    the model defers can hold a whole file, so it is left out of the batch and read for one
    row at a time.

    For a fs-offloaded blob field (``_Field.backend_col`` set, row backend == "fs") the
    real ciphertext lives in the blob store, not the DB column: it is read from the store,
    re-encrypted, and WRITTEN TO A NEW ref (never overwriting the old — fs writes aren't
    transactional, so a rollback must leave the old bytes intact). The row's ref column is
    swapped to the new ref; the old ref is queued in ``stale_refs`` for deletion by the
    caller AFTER commit, and the new ref in ``new_refs`` so a failed rotation can clean it up.
    """
    store = get_blob_store()
    # Build the select: id, then each field's ciphertext column, plus backend+ref columns
    # for fs-capable blob fields. Track each field's positional index into the row. A deferred
    # column's place is held by NULL and filled per row below.
    select_cols: list[Any] = [spec.model.id]
    column_attrs: Any = sa_inspect(spec.model).column_attrs
    deferred_cols: list[tuple[int, Any]] = []
    plan: list[tuple[_Field, int, int | None, int | None]] = []
    idx = 1
    wrapped_file_dek_idx: int | None = None
    for f in spec.fields:
        attr_idx = idx
        column = getattr(spec.model, f.attr)
        if column_attrs[f.attr].deferred:
            deferred_cols.append((attr_idx, column))
            select_cols.append(null().label(f.attr))
        else:
            select_cols.append(column)
        if spec.model is Document and f.attr == "wrapped_file_dek":
            wrapped_file_dek_idx = attr_idx
        idx += 1
        backend_idx = ref_idx = None
        if f.backend_col and f.ref_col:
            backend_idx = idx
            select_cols.append(getattr(spec.model, f.backend_col))
            idx += 1
            ref_idx = idx
            select_cols.append(getattr(spec.model, f.ref_col))
            idx += 1
        plan.append((f, attr_idx, backend_idx, ref_idx))

    changed = 0
    async with _streamed(
        session, select(*select_cols).where(spec.scope(spec.model, family_id))
    ) as rows:
        async for streamed in rows:
            row = list(streamed)
            rid = row[0]
            if deferred_cols:
                large = await session.execute(
                    select(*(column for _, column in deferred_cols)).where(select_cols[0] == rid)
                )
                values_now = large.one_or_none()
                if values_now is None:
                    continue  # deleted since the cursor opened: nothing left to re-encrypt
                for (at, _), value in zip(deferred_cols, values_now, strict=True):
                    row[at] = value
            values: dict[str, Any] = {}
            # TNO v3 documents encrypt content under a per-document File_DEK (wrapped in
            # Document.wrapped_file_dek) rather than directly under the family DEK.
            doc_wrapped_fdek = (
                row[wrapped_file_dek_idx] if wrapped_file_dek_idx is not None else None
            )
            old_file_dek: bytes | None = None
            fresh_file_dek: bytes | None = None
            if doc_wrapped_fdek:
                old_file_dek = old.unwrap_file_dek(doc_wrapped_fdek, doc_id=rid)
                fresh_file_dek = generate_dek()
            for f, attr_idx, backend_idx, ref_idx in plan:
                aad = field_aad(f.aad_prefix, rid, f.attr)
                if spec.model is Document and f.attr == "wrapped_file_dek" and fresh_file_dek:
                    assert doc_wrapped_fdek is not None  # noqa: S101
                    values[f.attr] = new.wrap_file_dek(
                        fresh_file_dek,
                        doc_id=rid,
                        private=_is_private_slot(doc_wrapped_fdek),
                    )
                    changed += 1
                    continue
                if spec.model is Document and f.attr == "content_ciphertext" and old_file_dek:
                    assert fresh_file_dek is not None  # noqa: S101
                    if backend_idx is not None and row[backend_idx] != BACKEND_DB:
                        old_ref = row[ref_idx]
                        if not old_ref:
                            continue
                        raw_ct = await store.get(old_ref)
                        plaintext = decrypt_with_file_dek(
                            old_file_dek, raw_ct, family_id=str(family_id), doc_id=rid
                        )
                        fresh_ref = new_ref(family_id)
                        await store.put(
                            fresh_ref,
                            encrypt_with_file_dek(
                                fresh_file_dek, plaintext, family_id=str(family_id), doc_id=rid
                            ),
                        )
                        new_refs.append(fresh_ref)
                        stale_refs.append(old_ref)
                        values[f.ref_col] = fresh_ref
                        changed += 1
                    else:
                        blob = row[attr_idx]
                        if not blob:
                            continue
                        plaintext = decrypt_with_file_dek(
                            old_file_dek, blob, family_id=str(family_id), doc_id=rid
                        )
                        values[f.attr] = encrypt_with_file_dek(
                            fresh_file_dek, plaintext, family_id=str(family_id), doc_id=rid
                        )
                        changed += 1
                    continue
                if backend_idx is not None and row[backend_idx] != BACKEND_DB:
                    old_ref = row[ref_idx]
                    if not old_ref:  # fs-flagged but no blob (shouldn't happen) — nothing to do
                        continue
                    raw_blob = await store.get(old_ref)
                    plaintext = old.decrypt(raw_blob, context=aad)
                    fresh_ref = new_ref(family_id)
                    await store.put(
                        fresh_ref,
                        new.encrypt(plaintext, context=aad, private=_is_private_slot(raw_blob)),
                    )
                    new_refs.append(fresh_ref)
                    stale_refs.append(old_ref)
                    values[f.ref_col] = fresh_ref
                    changed += 1
                else:
                    blob = row[attr_idx]
                    if not blob:  # None or b"" — nothing to re-encrypt
                        continue
                    values[f.attr] = new.encrypt(
                        old.decrypt(blob, context=aad),
                        context=aad,
                        private=_is_private_slot(blob),
                    )
                    changed += 1
            if values:
                await session.execute(
                    update(spec.model).where(spec.model.id == rid).values(**values)
                )
    return changed


async def _retire_export_artifacts(session: AsyncSession, family_id: uuid.UUID) -> list[str]:
    """Retire every stored export artifact of the family: they are sealed under the DEK being
    replaced, and a short-lived download is not worth re-encrypting.

    A ready download stops being downloadable now; an import that has not started fails with
    fixed copy and is uploaded again. Bytes in the database go now. A file in the file store
    keeps its ref and is deleted by the export pruner, which retries: dropping the ref here
    and deleting best-effort after commit could strand the file with nothing pointing at it.
    A running import is left to its worker, which either read its source already or finds
    that it is gone. Its file is returned for deletion after commit, with the ref kept on the
    row: old-key ciphertext must not wait on a worker that may never finish."""
    from app.models.export_job import ExportJob
    from app.services.export_jobs import SOURCE_GONE_ERROR, defer_artifact_cleanup

    jobs = await session.scalars(
        select(ExportJob)
        .where(
            ExportJob.family_id == family_id,
            or_(ExportJob.artifact_ref.is_not(None), ExportJob.artifact_bytes.is_not(None)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    running_refs: list[str] = []
    for job in jobs:
        if job.kind == "import" and job.status == "pending":
            job.status, job.error = "failed", SOURCE_GONE_ERROR
        job.artifact_bytes = None
        if job.storage_backend != BACKEND_DB and job.artifact_ref:
            if job.status in ("ready", "failed"):
                # Expired at once; purge_rotation_blobs runs the pruner right after commit.
                defer_artifact_cleanup(job)
            elif job.status == "running":
                running_refs.append(job.artifact_ref)
            continue
        if job.kind != "import" and job.status == "ready":
            job.status, job.byte_size, job.expires_at = "expired", None, None
    return running_refs


async def _rewrap_shared_ceks(
    session: AsyncSession, family_id: uuid.UUID, old: FamilyCipher, new: FamilyCipher
) -> int:
    """Re-wrap this family's shared-record CEKs (its owner-side and recipient-side wraps)
    old→new. The CEK — and therefore the payload encrypted under it — is unchanged; only
    the family-DEK wrapping of the CEK is refreshed, so both sides keep reading the share
    with their own (rotated) key. A revoked share has a NULL recipient wrap → skipped."""
    changed = 0
    for column, family_col in (
        (SharedRecord.cek_wrapped_owner, SharedRecord.owner_family_id),
        (SharedRecord.cek_wrapped_recipient, SharedRecord.recipient_family_id),
    ):
        async with _streamed(
            session, select(SharedRecord.id, column).where(family_col == family_id)
        ) as rows:
            async for sid, wrapped in rows:
                if not wrapped:
                    continue
                aad = field_aad("cek", sid, column.key)
                rewrapped = new.encrypt(
                    old.decrypt(wrapped, context=aad),
                    context=aad,
                    private=_is_private_slot(wrapped),
                )
                await session.execute(
                    update(SharedRecord).where(SharedRecord.id == sid).values({column: rewrapped})
                )
                changed += 1
    return changed


async def _drop_rag_chunks(session: AsyncSession, family_id: uuid.UUID, existing: set[str]) -> int:
    """Delete the family's RAG vector rows (derived cache, encrypted under the OLD DEK).
    They would otherwise fail to decrypt under the new key; a ``reindex`` rebuilds them.
    No-op where the pgvector tables aren't present (e.g. the SQLite test harness)."""
    dropped = 0
    for model in (RecordChunk, DocumentChunk):
        if model.__tablename__ in existing:
            res = await session.execute(delete(model).where(model.family_id == family_id))
            dropped += res.rowcount or 0
    return dropped


async def rotate_family_dek(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    prepared: recovery.PreparedRecoveryWrap | None = None,
) -> str:
    """Rotate one family's DEK: mint a new DEK, re-encrypt EVERY Tier-1/2 field under it,
    re-wrap the new DEK under the KMS master key and a freshly issued recovery phrase, and
    bump ``key_version``. Returns the NEW recovery phrase — the old phrase wrapped the old
    DEK and no longer unwraps anything (that is the point of a leak-response rotation), so
    surface the returned phrase to the operator exactly once.

    All work happens in the caller's transaction — commit for all-or-nothing; a failure
    rolls back and the family stays fully readable under its old DEK. After a rotation the
    RAG store is dropped for this family; run ``dossiermd reindex --family <id>`` to
    rebuild it under the new key.

    **Blob-backend (DM_BLOB_BACKEND=fs) note:** fs-offloaded documents/photos/routes are
    re-encrypted to NEW blob-store refs (the old bytes are left untouched until commit).
    The superseded OLD refs — ciphertext under the now-retired DEK — are stashed on the
    session; the caller MUST call :func:`purge_rotation_blobs` after a successful commit to
    delete them (leaving them would let a leaked old DEK keep decrypting them). On a
    rollback the new refs are best-effort cleaned up here and the old blobs remain valid.
    """
    # Blocking acquisition uses the configured bounded DB lock timeout.
    try:
        was_in_tx = session.in_transaction()
        with session.no_autoflush:
            preflight_mode = await session.scalar(
                select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
            )
        if not was_in_tx:
            await session.rollback()
        if preflight_mode == CUSTODY_TNO_V3:
            raise RuntimeError(
                "server-side DEK rotation is not supported for Zero-Standing-Key (tno_v3) families"
            )
    except BaseException:
        # A refusal or failure before the scope below must still erase the caller's prepared
        # recovery material (phrase and derived key), exactly as that scope does on every exit.
        if prepared is not None:
            prepared.close()
        raise
    async with prepared_recovery_wrap(session, family_id, prepared) as prepared:
        try:
            await acquire_family_crypto_lock(session, family_id, blocking=True)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != "55P03":
                raise
            raise RuntimeError(
                f"family {family_id} is busy (measurement compaction or another rotation "
                "in progress); retry shortly"
            ) from None
        key_row = (
            await session.execute(
                select(FamilyKey)
                .where(FamilyKey.family_id == family_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if key_row is None:
            raise LookupError(f"no encryption key provisioned for family {family_id}")
        if key_row.custody_mode == CUSTODY_TNO_V3:
            raise RuntimeError(
                "server-side DEK rotation is not supported for Zero-Standing-Key (tno_v3) families"
            )

        existing = await _existing_tables(session)
        new_dek = generate_dek()
        # The new master wrap comes FIRST, before any row or blob is touched, so a
        # key-service refusal (or outage) can only happen while nothing is staged: the
        # caller rolls back and, as an operator, retries after the wait.
        new_wrapped_dek = await get_kms().wrap_async(new_dek, aad=_family_aad(family_id))
        new_cipher = FamilyCipher(
            family_id=str(family_id),
            _dek=bytearray(new_dek),
            key_version=key_row.key_version + 1,
            _lease=_CipherLease(
                session.sync_session,
                session.sync_session.get_transaction(),
                transaction_scopes(session.sync_session),
                key_row.id,
                True,
            ),
        )
        session.info.setdefault(_LEASES, []).append(new_cipher)

        try:
            fields_reencrypted = 0
            stale_refs: list[
                str
            ] = []  # OLD blob refs superseded — deleted post-commit by the caller
            new_refs: list[str] = []  # NEW blob refs written — cleaned up here if rotation aborts
            try:
                async with open_family_cipher(
                    session,
                    family_id,
                    principal,
                    reason="rotate family DEK (re-encrypt all fields)",
                ) as old_cipher:
                    for spec in ENCRYPTED_MODELS:
                        if spec.model.__tablename__ not in existing:
                            continue  # unmigrated table / no pgvector
                        fields_reencrypted += await _reencrypt_model(
                            session,
                            spec,
                            family_id,
                            old_cipher,
                            new_cipher,
                            stale_refs=stale_refs,
                            new_refs=new_refs,
                        )
                    fields_reencrypted += await _rewrap_shared_ceks(
                        session, family_id, old_cipher, new_cipher
                    )
                    chunks_dropped = await _drop_rag_chunks(session, family_id, existing)
                    if "export_jobs" in existing:
                        stale_refs.extend(await _retire_export_artifacts(session, family_id))
            except BaseException:
                # Rotation aborted → the DB will roll back to the old refs. Best-effort delete the
                # new-DEK blobs we already wrote so they don't linger as orphans (they're
                # undecryptable garbage once the new DEK is discarded).
                await _delete_blob_refs(new_refs)
                raise

            # Hand the superseded OLD refs to the caller for post-commit deletion (see docstring).
            session.info.setdefault(_STALE_BLOB_REFS_KEY, []).extend(stale_refs)

            old_version = key_row.key_version or 0
            new_version = old_version + 1
            phrase = prepared.phrase
            salt, recovery_wrapped = recovery.wrap_dek_prepared(new_dek, prepared)
            if key_row.recovery_holder_user_id is not None:
                from app.services.units import clear_recovery_holder

                # The operator receives this phrase, not the login shown the superseded one.
                await clear_recovery_holder(
                    session, family_id, key_row.recovery_holder_user_id, notify_holder=True
                )
            key_row.wrapped_dek = new_wrapped_dek
            key_row.recovery_salt = salt
            key_row.recovery_wrapped_dek = recovery_wrapped
            key_row.key_version = new_version
            # A boundary reopen refreshes without autoflush; publish the replacement
            # inside this locked transaction before it can reload the old envelope.
            await session.flush()
            invalidate_family_ciphers(session, family_id)
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.key_rewrap_recovery,
                family_id=family_id,
                reason=(
                    f"family DEK rotated: {fields_reencrypted} fields re-encrypted, "
                    f"{chunks_dropped} RAG chunks dropped, "
                    f"key_version {old_version}->{new_version}, "
                    "recovery phrase reissued"
                ),
            )
            return phrase
        finally:
            new_cipher.close()
            leases = session.info.get(_LEASES, [])
            leases[:] = [cipher for cipher in leases if cipher is not new_cipher]


async def _delete_blob_refs(refs: list[str]) -> None:
    """Best-effort delete a list of blob-store refs. Failures are swallowed: a lingering
    old blob is ciphertext under a retired key — no worse than the pre-rotation state, and
    never a reason to fail the surrounding operation."""
    if not refs:
        return
    store = get_blob_store()
    for ref in refs:
        try:
            await store.delete(ref)
        except Exception:  # noqa: BLE001, S110 - best-effort cleanup, must not raise
            pass


async def purge_rotation_blobs(session: AsyncSession) -> int:
    """Delete the OLD blob-store refs a :func:`rotate_family_dek` superseded, draining the
    list stashed on the session. **Call this only AFTER the rotation transaction commits**
    (fs writes aren't transactional, so deleting before commit would lose data on rollback).
    Returns the number of refs purged. A no-op when no fs blobs were rotated."""
    refs: list[str] = session.info.pop(_STALE_BLOB_REFS_KEY, [])
    await _delete_blob_refs(refs)
    # Export artifacts the rotation retired keep their refs (see _retire_export_artifacts):
    # the export pruner deletes them now, and its cron retries whatever fails here.
    import datetime
    import logging

    from app.services.export_jobs import prune_expired_exports

    # Best effort, like the blob deletes above: the rotation has already committed, and the
    # caller still has the new recovery phrase to show. The nightly prune retries.
    try:
        await prune_expired_exports(session, now=datetime.datetime.now(datetime.UTC))
    except Exception:
        await session.rollback()
        logging.getLogger(__name__).warning(
            "rotation: pruning retired exports failed; the nightly prune retries"
        )
    return len(refs)


async def build_tno_family_key(
    family_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    owner_pub_kem: bytes | None,
    recovery_phrase: str | None = None,
) -> tuple[FamilyKey, FamilyMemberKey | None, VaultKeyBundle, str]:
    """Construct a fresh ``tno_v3`` ``FamilyKey``, optional owner ``FamilyMemberKey``,
    in-memory ``VaultKeyBundle``, and recovery phrase for server-orchestrated family
    creation paths (unit creation, move-out, erasure survivor reprovisioning) under
    ``tno_mode == "enforce"``.

    Caller MUST zeroize the returned ``VaultKeyBundle`` once any immediate writes finish.
    """
    dk_std = os.urandom(32)
    dk_priv = os.urandom(32)
    pv_seed = os.urandom(32)
    pvp_seed = os.urandom(32)
    pv_kp = xwing_keygen_derand(pv_seed)
    pvp_kp = xwing_keygen_derand(pvp_seed)
    pv_mac = await compute_pub_vault_mac(
        family_id, key_epoch=1, slot=SLOT_STANDARD, pub_vault=pv_kp.public_key
    )
    pvp_mac = await compute_pub_vault_mac(
        family_id, key_epoch=1, slot=SLOT_PRIVATE, pub_vault=pvp_kp.public_key
    )
    phrase = recovery_phrase or recovery.generate_recovery_code()
    raw_128 = dk_std + pv_seed + dk_priv + pvp_seed
    # Argon2id: admitted through the process KDF lane and run off the event loop, like every
    # other recovery-phrase derivation (it used to run inline, blocking every request).
    from app.services.cost_admission import run_kdf

    rec_salt, rec_wrapped = await run_kdf(lambda: wrap_recovery_v4(family_id, phrase, raw_128))
    key = FamilyKey(
        family_id=family_id,
        wrapped_dek=b"",
        key_version=CURRENT_KEY_VERSION,
        custody_mode=CUSTODY_TNO_V3,
        key_epoch=1,
        pub_vault=pv_kp.public_key,
        pub_vault_sig=pv_mac,
        pub_vault_private=pvp_kp.public_key,
        pub_vault_private_sig=pvp_mac,
        recovery_salt=rec_salt,
        recovery_wrapped_dek=rec_wrapped,
        recovery_hsm_wrapped=None,
        strict_tno=False,
        # The server made these keys, so it records their commitments now: a new family is
        # never without them.
        kc_std=commit_standard(dk_std, family_id, 1),
        kc_priv=commit_private(dk_priv, family_id, 1),
    )
    member_key: FamilyMemberKey | None = None
    if owner_pub_kem is not None:
        vk_aad = f"fmk:v3:{family_id}:{owner_user_id}:1".encode("ascii")
        wrapped_vk = wrap_key_to_xwing(owner_pub_kem, raw_128, aad=vk_aad)
        member_key = FamilyMemberKey(
            family_id=family_id,
            user_id=owner_user_id,
            key_epoch=1,
            wrapped_vk=wrapped_vk,
            signer_user_id=None,
            signature=b"",
        )
    bundle = VaultKeyBundle(
        family_id=family_id,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
        priv_vault_seed=bytearray(pv_seed),
        priv_vault_private_seed=bytearray(pvp_seed),
    )
    return key, member_key, bundle, phrase


def _coerce_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


async def rotate_tno_family_keys(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    new_dk_standard: bytes,
    new_dk_private: bytes,
    new_pub_vault: bytes,
    new_pub_vault_sig: bytes,
    new_pub_vault_private: bytes,
    new_pub_vault_private_sig: bytes,
    member_wraps: Sequence[Mapping[str, Any]],
    recovery_wrapped_dek: bytes | None = None,
    recovery_kdf_salt: bytes | None = None,
    actor_id: str | None = None,
    pat_rewraps: Mapping[uuid.UUID, bytes] | None = None,
    mcp_rewraps: Mapping[uuid.UUID, bytes] | None = None,
) -> int:
    """Rotate a ``tno_v3`` family's vault keys to ``key_epoch + 1``.

    Re-encrypts every Tier-1/2 field from the currently unlocked grant bundle to
    ``new_dk_standard`` / ``new_dk_private`` (preserving ``SLOT_STANDARD`` vs
    ``SLOT_PRIVATE``), re-wraps or invalidates active PAT/MCP wraps, invalidates all
    ``BreakGlassGrant`` bundles and ``recovery_hsm_wrapped``, deletes superseded
    ``VaultBatch`` rows, and replaces ``FamilyMemberKey`` rows at the new epoch.

    **Not wired and not safe to wire as it stands.** No endpoint, CLI command or job calls
    this, and it must not be reached until it also recomputes every blind-index column
    (``h1:`` tokens such as ``Measurement.custom_metric``, ``LabResult.analyte``,
    ``LabPanel.panel_type``, ``Immunization.vaccine_code``, the questionnaire keys): those
    are HMACs keyed from ``dk_standard``, so after a rotation every lookup by name would
    silently match nothing.

    Returns the new ``key_epoch``. Caller owns the transaction and MUST call
    :func:`purge_rotation_blobs` after commit.
    """
    if len(new_dk_standard) != 32:
        raise ValueError("new_dk_standard must be 32 bytes")
    if len(new_dk_private) != 32:
        raise ValueError("new_dk_private must be 32 bytes")
    if len(new_pub_vault) != XWING_PK_LEN:
        raise ValueError("new_pub_vault must be a 1,216-byte X-Wing public key")
    if len(new_pub_vault_private) != XWING_PK_LEN:
        raise ValueError("new_pub_vault_private must be a 1,216-byte X-Wing public key")
    if len(new_pub_vault_sig) != 64:
        raise ValueError("new_pub_vault_sig must be a 64-byte Ed25519 signature")
    if len(new_pub_vault_private_sig) != 64:
        raise ValueError("new_pub_vault_private_sig must be a 64-byte Ed25519 signature")

    try:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        raise RuntimeError(
            f"family {family_id} is busy (measurement compaction or another rotation "
            "in progress); retry shortly"
        ) from None

    key_row = (
        await session.execute(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if key_row is None:
        raise LookupError(f"no encryption key provisioned for family {family_id}")
    if key_row.custody_mode != CUSTODY_TNO_V3:
        raise RuntimeError("rotate_tno_family_keys is only valid for tno_v3 families")

    old_epoch = key_row.key_epoch
    new_epoch = old_epoch + 1
    old_version = key_row.key_version or 1
    new_version = old_version + 1

    actor_uuid = _coerce_uuid(actor_id)
    if actor_uuid is not None:
        actor_sign_pub = await session.scalar(
            select(User.pub_user_sign).where(User.id == actor_uuid)
        )
        if actor_sign_pub:
            sign_pk = Ed25519PublicKey.from_public_bytes(bytes(actor_sign_pub))
            try:
                sign_pk.verify(
                    new_pub_vault_sig,
                    f"dm-pv-sig-v3|{family_id}|{new_epoch}|1|".encode("ascii") + new_pub_vault,
                )
            except InvalidSignature as exc:
                raise ValueError("invalid new_pub_vault_sig") from exc
            try:
                sign_pk.verify(
                    new_pub_vault_private_sig,
                    f"dm-pv-sig-v3|{family_id}|{new_epoch}|2|".encode("ascii")
                    + new_pub_vault_private,
                )
            except InvalidSignature as exc:
                raise ValueError("invalid new_pub_vault_private_sig") from exc

    pv_mac = await compute_pub_vault_mac(
        family_id, key_epoch=new_epoch, slot=SLOT_STANDARD, pub_vault=new_pub_vault
    )
    pvp_mac = await compute_pub_vault_mac(
        family_id, key_epoch=new_epoch, slot=SLOT_PRIVATE, pub_vault=new_pub_vault_private
    )

    principal = Principal.user(actor_id) if actor_id else Principal.system("tno-rotation")
    existing = await _existing_tables(session)
    new_cipher = FamilyCipher(
        family_id=str(family_id),
        _dek=bytearray(new_dk_standard),
        _dk_private=bytearray(new_dk_private),
        key_epoch=new_epoch,
        key_version=new_version,
        strict_versioned=True,
        _lease=_CipherLease(
            session.sync_session,
            session.sync_session.get_transaction(),
            transaction_scopes(session.sync_session),
            key_row.id,
            True,
        ),
    )
    session.info.setdefault(_LEASES, []).append(new_cipher)

    try:
        fields_reencrypted = 0
        stale_refs: list[str] = []
        new_refs: list[str] = []
        try:
            async with open_family_cipher(
                session,
                family_id,
                principal,
                reason="rotate TNO family keys (re-encrypt all fields)",
            ) as old_cipher:
                if not old_cipher.has_private_key:
                    raise PrivateSlotUnavailableError(
                        "full vault unlock (DK_Standard + DK_Private) is required for TNO rotation"
                    )
                for spec in ENCRYPTED_MODELS:
                    if spec.model.__tablename__ not in existing:
                        continue
                    fields_reencrypted += await _reencrypt_model(
                        session,
                        spec,
                        family_id,
                        old_cipher,
                        new_cipher,
                        stale_refs=stale_refs,
                        new_refs=new_refs,
                    )
                fields_reencrypted += await _rewrap_shared_ceks(
                    session, family_id, old_cipher, new_cipher
                )
                chunks_dropped = await _drop_rag_chunks(session, family_id, existing)
        except BaseException:
            await _delete_blob_refs(new_refs)
            raise

        session.info.setdefault(_STALE_BLOB_REFS_KEY, []).extend(stale_refs)

        now = datetime.now(UTC)

        # Re-wrap active PAT tokens if the caller supplied re-wraps; otherwise revoke/wipe
        # any token holding a wrap of the retired DK_Standard (write-only PATs keep working
        # via the new Pub_Vault).
        if PersonalAccessToken.__tablename__ in existing:
            pat_rows = (
                await session.execute(
                    select(PersonalAccessToken).where(
                        PersonalAccessToken.family_id == family_id,
                        PersonalAccessToken.revoked_at.is_(None),
                        PersonalAccessToken.wrapped_dk_standard.isnot(None),
                    )
                )
            ).scalars()
            for pat in pat_rows:
                if pat_rewraps and pat.id in pat_rewraps:
                    pat.wrapped_dk_standard = pat_rewraps[pat.id]
                else:
                    pat.wrapped_dk_standard = None
                    pat.revoked_at = now

        # Same for active MCP tokens.
        if McpToken.__tablename__ in existing:
            mcp_rows = (
                await session.execute(
                    select(McpToken).where(
                        McpToken.family_id == family_id,
                        McpToken.revoked_at.is_(None),
                        McpToken.wrapped_dk_standard.isnot(None),
                    )
                )
            ).scalars()
            for tok in mcp_rows:
                if mcp_rewraps and tok.id in mcp_rewraps:
                    tok.wrapped_dk_standard = mcp_rewraps[tok.id]
                else:
                    tok.wrapped_dk_standard = None
                    tok.revoked_at = now

        # Invalidate all BreakGlassGrant bundles (they wrapped the retired epoch).
        if BreakGlassGrant.__tablename__ in existing:
            await session.execute(
                update(BreakGlassGrant)
                .where(BreakGlassGrant.family_id == family_id)
                .values(
                    active=False,
                    wrapped_share_a=None,
                    wrapped_share_b=None,
                    wrapped_vault_bundle=None,
                )
            )

        # Delete superseded Envelope v3 ingest batches (every 0x03 row was just folded into
        # Envelope v2.1 at new_epoch).
        if VaultBatch.__tablename__ in existing:
            await session.execute(delete(VaultBatch).where(VaultBatch.family_id == family_id))

        # Replace FamilyMemberKey rows for remaining members at new_epoch.
        await session.execute(delete(FamilyMemberKey).where(FamilyMemberKey.family_id == family_id))
        for wrap in member_wraps:
            uid = _coerce_uuid(wrap["user_id"])
            if uid is None:
                raise ValueError("member_wraps entry missing valid user_id")
            wrapped_vk = wrap["wrapped_vk"]
            if not isinstance(wrapped_vk, (bytes, bytearray)) or not wrapped_vk:
                raise ValueError("member_wraps entry missing wrapped_vk bytes")
            signer_uid = _coerce_uuid(wrap.get("signer_user_id", actor_uuid))
            sig = wrap.get("signature", b"")
            if not isinstance(sig, (bytes, bytearray)):
                raise ValueError("member_wraps signature must be bytes")
            session.add(
                FamilyMemberKey(
                    family_id=family_id,
                    user_id=uid,
                    key_epoch=new_epoch,
                    wrapped_vk=bytes(wrapped_vk),
                    signer_user_id=signer_uid,
                    signature=bytes(sig),
                )
            )

        key_row.key_epoch = new_epoch
        key_row.key_version = new_version
        # Commitments name one epoch: the rotation holds the new keys, so it records theirs
        # and the family is never without them after a rotation.
        key_row.kc_std = commit_standard(new_dk_standard, family_id, new_epoch)
        key_row.kc_priv = commit_private(new_dk_private, family_id, new_epoch)
        key_row.pub_vault = new_pub_vault
        key_row.pub_vault_sig = new_pub_vault_sig + pv_mac
        key_row.pub_vault_private = new_pub_vault_private
        key_row.pub_vault_private_sig = new_pub_vault_private_sig + pvp_mac
        key_row.recovery_hsm_wrapped = None
        if recovery_wrapped_dek is not None:
            key_row.recovery_wrapped_dek = recovery_wrapped_dek
            key_row.recovery_salt = recovery_kdf_salt
        else:
            key_row.recovery_wrapped_dek = None
            key_row.recovery_salt = None

        await session.flush()
        invalidate_family_ciphers(session, family_id)
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.key_rewrap_recovery,
            family_id=family_id,
            reason=(
                f"tno family keys rotated: {fields_reencrypted} fields re-encrypted, "
                f"{chunks_dropped} RAG chunks dropped, "
                f"key_epoch {old_epoch}->{new_epoch}"
            ),
        )
        return new_epoch
    finally:
        new_cipher.close()
        leases = session.info.get(_LEASES, [])
        leases[:] = [cipher for cipher in leases if cipher is not new_cipher]


async def flag_active_tno_window_for_rotation(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    actor_id: str = "operator",
) -> list[uuid.UUID]:
    """Incident-response helper: find every ``tno_v3`` family with ``key_unwrap`` audit
    activity in ``[since, until]``, invalidate its active PAT/MCP wraps, Break-Glass
    bundles, and 72h recovery-hsm escrow, and record a ``rotation_required`` audit row (the
    operator never holds ``dk_standard``).

    Nothing acts on that audit row yet: no client or server path rotates a ``tno_v3``
    family's keys (``rotate_tno_family_keys`` is not wired to any route or command), so the
    family keeps its keys and devices that hold them keep working (tracked as an issue).
    """
    existing = await _existing_tables(session)
    rows = (
        await session.execute(
            select(AuditLog.family_id)
            .distinct()
            .join(FamilyKey, FamilyKey.family_id == AuditLog.family_id)
            .where(
                AuditLog.action == AuditAction.key_unwrap,
                AuditLog.family_id.isnot(None),
                AuditLog.created_at >= since,
                AuditLog.created_at <= until,
                FamilyKey.custody_mode == CUSTODY_TNO_V3,
            )
        )
    ).scalars()
    family_ids = sorted({fid for fid in rows if fid is not None})
    now = datetime.now(UTC)
    for fid in family_ids:
        await acquire_family_crypto_lock(session, fid, blocking=True)
        if PersonalAccessToken.__tablename__ in existing:
            await session.execute(
                update(PersonalAccessToken)
                .where(
                    PersonalAccessToken.family_id == fid,
                    PersonalAccessToken.revoked_at.is_(None),
                    PersonalAccessToken.wrapped_dk_standard.isnot(None),
                )
                .values(revoked_at=now, wrapped_dk_standard=None)
            )
        if McpToken.__tablename__ in existing:
            await session.execute(
                update(McpToken)
                .where(
                    McpToken.family_id == fid,
                    McpToken.revoked_at.is_(None),
                    McpToken.wrapped_dk_standard.isnot(None),
                )
                .values(revoked_at=now, wrapped_dk_standard=None)
            )
        if BreakGlassGrant.__tablename__ in existing:
            await session.execute(
                update(BreakGlassGrant)
                .where(BreakGlassGrant.family_id == fid, BreakGlassGrant.active.is_(True))
                .values(
                    active=False,
                    wrapped_share_a=None,
                    wrapped_share_b=None,
                    wrapped_vault_bundle=None,
                )
            )
        await session.execute(
            update(FamilyKey).where(FamilyKey.family_id == fid).values(recovery_hsm_wrapped=None)
        )
        await record_audit(
            session,
            actor_type=ActorType.admin,
            actor_id=actor_id,
            action=AuditAction.security_alert,
            family_id=fid,
            resource=str(fid),
            reason="rotation_required",
        )
    await session.flush()
    return family_ids


# --- KMS master-key rewrap-all ----------------------------------------------


async def _rewrap_family(
    session: AsyncSession, family_id: uuid.UUID, old_kms: KMS, new_kms: KMS
) -> bool:
    """Stage one fresh, locked envelope; the transaction owner commits or rolls back."""
    import httpx

    await acquire_family_crypto_locks(session, (family_id,))
    row = await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise RuntimeError("family set changed during master-key rewrap; retry")
    if row.custody_mode == CUSTODY_TNO_V3:
        return False
    aad = _family_aad(family_id)
    already_rewrapped = False
    try:
        await new_kms.unwrap_async(row.wrapped_dek, aad=aad)
        already_rewrapped = True
    except (InvalidTag, UnicodeDecodeError):
        pass
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 400:
            raise
    if not already_rewrapped:
        dek = await old_kms.unwrap_async(row.wrapped_dek, aad=aad)
        row.wrapped_dek = await new_kms.wrap_async(dek, aad=aad)
    return not already_rewrapped


async def rewrap_all_families(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, *, pacer: OperatorPacer | None = None
) -> int:
    """Re-wrap every family's DEK from ``old_kms`` to ``new_kms``.

    Unwraps ``FamilyKey.wrapped_dek`` with the old master key and re-wraps it with the new
    one — the DEK is unchanged, so NO Tier-1 field is touched (only the small wrapped-DEK
    blob). The recovery wrap (phrase-derived, not master-wrapped) is left untouched.
    Owns one transaction per family. Run with ingress/workers stopped and retain both
    keys until completion: an interruption leaves each committed family under the new
    key, and every remaining family under the old key. Re-running verifies and skips
    families already wrapped under the new key. The recovery wrap is unchanged.

    With a ``pacer`` a key-service refusal rolls the CURRENT family back (releasing
    its lock — nothing is held while waiting), waits, and retries only that family;
    committed families are never redone. Without one the refusal propagates."""
    family_ids = list((await session.scalars(select(FamilyKey.family_id))).all())
    await session.commit()
    count = 0
    for family_id in sorted(family_ids):
        while True:
            try:
                changed = await _rewrap_family(session, family_id, old_kms, new_kms)
                await session.commit()
                count += changed
                break
            except KMSBusy as busy:
                await session.rollback()
                if pacer is None:
                    raise
                await pacer.wait(busy)
            except BaseException:
                await session.rollback()
                raise
    if set(await session.scalars(select(FamilyKey.family_id))) != set(family_ids):
        raise RuntimeError("family set changed during master-key rewrap; retry")
    await session.commit()
    return count


_CREDENTIAL_SET_CHANGED = "credential set changed during master-key rewrap; retry"

#: (row id, column) -> the stored base64 value as read at preparation.
_Snapshot = dict[tuple[uuid.UUID, str], str]


@dataclass
class _Prepared:
    """Scalar snapshot + the new envelopes. No ORM object, Session or plaintext secret."""

    snapshot: _Snapshot
    owners: dict[uuid.UUID, uuid.UUID]
    new_values: _Snapshot
    skipped: int


async def _call(pacer: OperatorPacer | None, operation: Callable[[], Any]) -> Any:
    return await (pacer.call(operation) if pacer is not None else operation())


async def _unwrap_or_none(
    kms: KMS, pacer: OperatorPacer | None, wrapped: bytes, **context: Any
) -> bytes | None:
    """The key or secret, or None when this KMS says the bytes are not one of its wraps. Any
    other failure is an outage or a misconfiguration, and propagates."""
    # Every supported KMS envelope is at least a 12-byte nonce (Vault's ASCII envelope is
    # longer). Reject truncation before a remote KMS call.
    if len(wrapped) < 12:
        return None
    if isinstance(kms, VaultKMS) and not wrapped.isascii():
        return None  # Vault's own wraps are ASCII; it can't be offered any other
    try:
        return bytes(await _call(pacer, partial(kms.unwrap_async, wrapped, **context)))
    except Exception as exc:
        if not is_integrity_failure(exc):
            raise
        return None


async def opens_wrap(kms: KMS, wrapped: bytes, *, aad: bytes) -> bool:
    return await _unwrap_or_none(kms, None, wrapped, aad=aad) is not None


async def _totp_snapshot(session: AsyncSession) -> _Snapshot:
    rows = await session.execute(
        select(User.id, User.totp_secret, User.totp_pending_secret)
        .where(User.totp_secret.isnot(None) | User.totp_pending_secret.isnot(None))
        .order_by(User.id)
    )
    snapshot: _Snapshot = {}
    for user_id, enabled, pending in rows:
        for column, stored in (("totp_secret", enabled), ("totp_pending_secret", pending)):
            if stored:
                snapshot[(user_id, column)] = stored
    return snapshot


async def _prepare_totp(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, pacer: OperatorPacer | None
) -> _Prepared:
    snapshot = await _totp_snapshot(session)
    # The read ends here: every KMS call (and every wait) below runs with no transaction.
    await session.commit()
    new_values: _Snapshot = {}
    skipped = 0
    for (user_id, column), stored in snapshot.items():
        aad = f"totp:{user_id}".encode()
        try:
            wrapped = base64.b64decode(stored, validate=True)
        except (binascii.Error, ValueError):
            skipped += 1
            continue
        if await _unwrap_or_none(new_kms, pacer, wrapped, aad=aad) is not None:
            continue  # moved by an earlier run
        secret = await _unwrap_or_none(old_kms, pacer, wrapped, aad=aad)
        if secret is None:
            skipped += 1
            continue
        rewrapped = await _call(pacer, partial(new_kms.wrap_async, secret, aad=aad))
        new_values[(user_id, column)] = base64.b64encode(rewrapped).decode()
    return _Prepared(snapshot, {}, new_values, skipped)


async def _apply_totp(session: AsyncSession, prepared: _Prepared) -> None:
    """Zero KMS calls: recheck the complete inventory under row locks, then write."""
    if await _totp_snapshot(session) != prepared.snapshot:
        raise RuntimeError(_CREDENTIAL_SET_CHANGED)
    ids = sorted({user_id for user_id, _ in prepared.new_values})
    for start in range(0, len(ids), _REWRAP_BATCH):
        users = await session.scalars(
            select(User)
            .where(User.id.in_(ids[start : start + _REWRAP_BATCH]))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for user in users:
            for column in ("totp_secret", "totp_pending_secret"):
                value = prepared.new_values.get((user.id, column))
                if value is not None:
                    if getattr(user, column) != prepared.snapshot[(user.id, column)]:
                        raise RuntimeError(_CREDENTIAL_SET_CHANGED)
                    setattr(user, column, value)
        await session.flush()


async def rewrap_all_totp_secrets(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, *, pacer: OperatorPacer | None = None
) -> tuple[int, int]:
    """Re-wrap stored TOTP secrets (also master-key-wrapped, AAD ``totp:<user_id>``,
    base64-stored) old→new. Returns ``(rewrapped, skipped)``. A secret that does not
    unwrap under the old key (a legacy plaintext enrolment — see auth._dec_totp's
    fallback) is left exactly as-is; without this, master rotation would silently break
    every enrolled user's 2FA. Only a PERMANENT "this is not a wrap" verdict skips: bad
    base64, a frame too short to hold a nonce, an AES-GCM tag failure, or the key
    service's HTTP 400 ("unwrap failed"). Operational KMS failures (unreachable, 401, 5xx)
    propagate so the caller rolls back — skipping them would commit secrets still wrapped
    under the retiring key and lock those users out once the key is swapped.

    Prepared first, outside any transaction (paced when a ``pacer`` is given), then
    applied with zero KMS calls after comparing the complete inventory; any change (a new
    enrolment, a disabled factor) aborts the whole apply."""
    prepared = await _prepare_totp(session, old_kms, new_kms, pacer)
    await _apply_totp(session, prepared)
    return len(prepared.new_values), prepared.skipped


async def _inbound_snapshot(session: AsyncSession) -> tuple[_Snapshot, dict[uuid.UUID, uuid.UUID]]:
    rows = await session.execute(
        select(InboundAddress.id, InboundAddress.user_id, InboundAddress.token_wrapped).order_by(
            InboundAddress.id
        )
    )
    snapshot: _Snapshot = {}
    owners: dict[uuid.UUID, uuid.UUID] = {}
    for address_id, owner, stored in rows:
        snapshot[(address_id, "token_wrapped")] = stored
        owners[address_id] = owner
    return snapshot, owners


async def _prepare_inbound(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, pacer: OperatorPacer | None
) -> _Prepared:
    snapshot, owners = await _inbound_snapshot(session)
    await session.commit()
    new_values: _Snapshot = {}
    skipped = 0
    for (address_id, column), stored in snapshot.items():
        aad = f"inbound_address:{address_id}".encode()
        owner = owners[address_id]
        try:
            wrapped = base64.b64decode(stored, validate=True)
        except (binascii.Error, ValueError):
            skipped += 1
            continue
        if await _unwrap_or_none(new_kms, pacer, wrapped, aad=aad, owner_id=owner) is not None:
            continue  # moved by an earlier run
        frame = await _unwrap_or_none(old_kms, pacer, wrapped, aad=aad, owner_id=owner)
        if frame is None:
            skipped += 1
            continue
        try:
            token_from_frame(frame)
        except InvalidTokenFrame:
            skipped += 1
            continue
        rewrapped = await _call(pacer, partial(new_kms.wrap_async, frame, aad=aad, owner_id=owner))
        new_values[(address_id, column)] = base64.b64encode(rewrapped).decode()
    return _Prepared(snapshot, owners, new_values, skipped)


async def _apply_inbound(session: AsyncSession, prepared: _Prepared) -> None:
    if await _inbound_snapshot(session) != (prepared.snapshot, prepared.owners):
        raise RuntimeError(_CREDENTIAL_SET_CHANGED)
    ids = sorted(address_id for address_id, _ in prepared.new_values)
    for start in range(0, len(ids), _REWRAP_BATCH):
        rows = await session.scalars(
            select(InboundAddress)
            .where(InboundAddress.id.in_(ids[start : start + _REWRAP_BATCH]))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for row in rows:
            key = (row.id, "token_wrapped")
            if (
                row.token_wrapped != prepared.snapshot[key]
                or row.user_id != prepared.owners[row.id]
            ):
                raise RuntimeError(_CREDENTIAL_SET_CHANGED)
            row.token_wrapped = prepared.new_values[key]
        await session.flush()


async def rewrap_all_inbound_tokens(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, *, pacer: OperatorPacer | None = None
) -> tuple[int, int]:
    """Re-wrap Email-in address tokens (master-key-wrapped, AAD ``inbound_address:<id>``,
    base64-stored) old→new. Returns ``(rewrapped, skipped)``; permanently invalid ciphertext
    or token frames are left untouched. Operational KMS failures propagate so the caller
    rolls back instead of committing tokens still wrapped under the retiring key. Valid
    32-byte frames are passed to the new KMS unchanged. Each call carries the address's
    trusted login as admission metadata. Prepared/applied like TOTP."""
    prepared = await _prepare_inbound(session, old_kms, new_kms, pacer)
    await _apply_inbound(session, prepared)
    return len(prepared.new_values), prepared.skipped


async def _integration_snapshot(session: AsyncSession) -> dict[uuid.UUID, bytes]:
    """Connector credential blobs whose key the master key wraps (TNO v3 families)."""
    from app.models.integration import Integration
    from app.services.oauth_health import is_kms_credential

    rows = await session.execute(
        select(Integration.id, Integration.credentials_ciphertext).order_by(Integration.id)
    )
    return {row_id: blob for row_id, blob in rows if is_kms_credential(blob)}


async def _prepare_integrations(
    session: AsyncSession, old_kms: KMS, new_kms: KMS, pacer: OperatorPacer | None
) -> tuple[dict[uuid.UUID, bytes], dict[uuid.UUID, bytes], int]:
    """Only the wrapped 32-byte key moves; the sealed bundle beside it is untouched."""
    from app.services.oauth_health import (
        join_kms_credential,
        kms_credential_aad,
        split_kms_credential,
    )

    snapshot = await _integration_snapshot(session)
    await session.commit()
    new_values: dict[uuid.UUID, bytes] = {}
    skipped = 0
    for row_id, blob in snapshot.items():
        aad = kms_credential_aad(row_id)
        try:
            wrapped, sealed = split_kms_credential(blob)
        except ValueError:
            skipped += 1
            continue
        if await _unwrap_or_none(new_kms, pacer, wrapped, aad=aad) is not None:
            continue  # moved by an earlier run
        key = await _unwrap_or_none(old_kms, pacer, wrapped, aad=aad)
        if key is None:
            skipped += 1
            continue
        rewrapped = await _call(pacer, partial(new_kms.wrap_async, key, aad=aad))
        new_values[row_id] = join_kms_credential(rewrapped, sealed)
    return snapshot, new_values, skipped


async def _apply_integrations(
    session: AsyncSession, snapshot: dict[uuid.UUID, bytes], new_values: dict[uuid.UUID, bytes]
) -> None:
    from app.models.integration import Integration

    if await _integration_snapshot(session) != snapshot:
        raise RuntimeError(_CREDENTIAL_SET_CHANGED)
    ids = sorted(new_values)
    for start in range(0, len(ids), _REWRAP_BATCH):
        rows = await session.scalars(
            select(Integration)
            .where(Integration.id.in_(ids[start : start + _REWRAP_BATCH]))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for row in rows:
            if row.credentials_ciphertext != snapshot[row.id]:
                raise RuntimeError(_CREDENTIAL_SET_CHANGED)
            row.credentials_ciphertext = new_values[row.id]
        await session.flush()


class SkippedCredentials(Exception):
    """Some credentials open under neither key. Raised before anything is saved."""

    def __init__(self, counts: dict[str, int]) -> None:
        super().__init__(f"credentials open under neither key: {counts}")
        self.counts = counts


async def rewrap_all(
    session: AsyncSession,
    old_kms: KMS,
    new_kms: KMS,
    *,
    pacer: OperatorPacer | None = None,
    accept_skipped: bool = True,
) -> dict[str, int]:
    """Rotate the KMS master key: re-wrap EVERYTHING the master key protects — family DEKs
    AND stored TOTP secrets AND Email-in address tokens AND the keys of TNO v3 connector
    credentials — from ``old_kms`` to ``new_kms``. Keys DERIVED from the KHS seed are not
    here: ``rewrap-master`` refuses unless ``DM_KHS_SEED`` pins them.
    TOTP secrets, address tokens and connector keys are prepared first, outside any
    transaction (a paced wait never holds a lock), so a key service that fails on one, or a
    credential that opens under neither key without ``accept_skipped``, stops the change
    before anything is saved. Family DEKs then commit individually and resume on retry. The
    prepared values are applied in the one remaining transaction with zero KMS calls; the
    caller commits it, then swaps ``DM_MASTER_KEY`` and restarts. Keep ingress and workers
    stopped and retain both keys until completion. Returns per-kind counts: ``skipped`` opens
    under neither key and is left as it is; what an earlier run moved is not counted."""
    totp = await _prepare_totp(session, old_kms, new_kms, pacer)
    inbound = await _prepare_inbound(session, old_kms, new_kms, pacer)
    integ_snapshot, integ_values, integ_skipped = await _prepare_integrations(
        session, old_kms, new_kms, pacer
    )
    skipped = {
        "totp_skipped": totp.skipped,
        "inbound_skipped": inbound.skipped,
        "integrations_skipped": integ_skipped,
    }
    if any(skipped.values()) and not accept_skipped:
        raise SkippedCredentials({kind: count for kind, count in skipped.items() if count})
    families = await rewrap_all_families(session, old_kms, new_kms, pacer=pacer)
    await _apply_totp(session, totp)
    await _apply_inbound(session, inbound)
    await _apply_integrations(session, integ_snapshot, integ_values)
    return {
        "families": families,
        "totp_rewrapped": len(totp.new_values),
        "totp_skipped": totp.skipped,
        "inbound_rewrapped": len(inbound.new_values),
        "inbound_skipped": inbound.skipped,
        "integrations_rewrapped": len(integ_values),
        "integrations_skipped": integ_skipped,
    }


__all__ = [
    "EncryptedModel",
    "ENCRYPTED_MODELS",
    "build_tno_family_key",
    "encrypted_models",
    "flag_active_tno_window_for_rotation",
    "rewrap_all",
    "rewrap_all_families",
    "rewrap_all_totp_secrets",
    "rewrap_all_inbound_tokens",
    "rotate_family_dek",
    "rotate_tno_family_keys",
    "purge_rotation_blobs",
]
