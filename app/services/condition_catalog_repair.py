"""Exact historical catalogue repair with instance-local, per-family checkpoints."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast

from cryptography.exceptions import InvalidTag
from sqlalchemy import Select, delete, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.embedding import RecordChunk
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord, RecordType
from app.schemas import CatalogRepairStatusOut
from app.schemas.record_explanations import SourceRef
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.condition_catalog import TREE_NUT_RULE_VERSION as TREE_NUT_RULE_VERSION
from app.services.condition_catalog import normalise_catalog_concept
from app.services.record_explanations.lifecycle import invalidate_source
from app.services.records import decrypt_concept_payload

REPAIR_PRINCIPAL = Principal.worker("condition-catalog-repair")
REPAIR_VERSION = 1
_COUNTERS = ("processed_count", "changed_count", "ambiguous_count", "private_skipped_count")


def catalog_repair_decision(
    *,
    record_type: str,
    title: str,
    code_system: str | None,
    code: str | None,
    code_display: str | None,
) -> Literal["available", "needs_review"] | None:
    if record_type != "allergy" or code_system != "icd10" or code != "Z91.011":
        return None
    corrected, _ = normalise_catalog_concept(
        record_type=record_type,
        title=title,
        code_system=code_system,
        code=code,
        code_display=code_display,
    )
    if corrected != code:
        return "available"
    if (
        " ".join(title.casefold().split()) == "milk allergy"
        and " ".join((code_display or "").casefold().split()) == "milk allergy"
    ):
        return None
    return "needs_review"


def _read_candidate(
    cipher: FamilyCipher, record: MedicalRecord
) -> tuple[str | None, dict[str, Any], str]:
    if not record.concept_ciphertext:
        raise ValueError("invalid_catalog_concept")
    title = cipher.decrypt_str(
        record.title_ciphertext, context=record.aad_context("title_ciphertext")
    )
    concept = decrypt_concept_payload(cipher, record)
    if not isinstance(concept, dict) or any(
        value is not None and not isinstance(value, str)
        for value in (concept.get("code"), concept.get("display"))
    ):
        raise ValueError("invalid_catalog_concept")
    return (
        catalog_repair_decision(
            record_type=record.record_type,
            title=title,
            code_system=record.code_system,
            code=concept.get("code"),
            code_display=concept.get("display"),
        ),
        concept,
        title,
    )


async def apply_catalog_record_repair(
    session: AsyncSession,
    record: MedicalRecord,
    cipher: FamilyCipher,
    principal: Principal,
) -> bool:
    """Caller owns the lock and authority; never commit or reset the pass here."""
    if record.exclude_from_processing and principal.actor_type != ActorType.user:
        raise PermissionError("private_catalog_repair_requires_user")
    decision, concept, title = _read_candidate(cipher, record)
    if decision != "available":
        return False
    concept["code"], _ = normalise_catalog_concept(
        record_type=record.record_type,
        title=title,
        code_system=record.code_system,
        code=concept.get("code"),
        code_display=concept.get("display"),
    )
    from app.services.records import write_record_content

    # The shared content writer; this repair keeps its own fixed-reason audit/version.
    write_record_content(cipher, record, changes={"concept": concept})
    record.content_version += 1
    await session.execute(delete(RecordChunk).where(RecordChunk.record_id == record.id))
    await invalidate_source(session, record.family_id, SourceRef(kind="record", id=record.id))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.record_update,
        family_id=record.family_id,
        resource=str(record.id),
        reason=TREE_NUT_RULE_VERSION,
    )
    return True


class CatalogRepairAmbiguousError(ValueError):
    pass


async def normalise_restored_catalog_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    after: uuid.UUID | None = None,
    batch_size: int = 200,
    cipher: FamilyCipher | None = None,
) -> tuple[uuid.UUID | None, int]:
    """One eligible page in the caller's locked restore; never commit or inspect private rows.
    ``cipher``: restore's one transaction-local cipher, reused instead of a new
    unwrap per page."""
    if not 1 <= batch_size <= 200:
        raise ValueError("batch_size must be between 1 and 200")
    candidates = (
        _candidate_ids(family_id)
        .with_only_columns(MedicalRecord.id)
        .where(MedicalRecord.exclude_from_processing.is_(False))
    )
    if after is not None:
        candidates = candidates.where(MedicalRecord.id > after)
    rows = list(
        await session.scalars(
            select(MedicalRecord)
            .where(MedicalRecord.id.in_(candidates.order_by(MedicalRecord.id).limit(batch_size)))
            .options(
                load_only(
                    MedicalRecord.id,
                    MedicalRecord.family_id,
                    MedicalRecord.record_type,
                    MedicalRecord.code_system,
                    MedicalRecord.exclude_from_processing,
                    MedicalRecord.title_ciphertext,
                    MedicalRecord.concept_ciphertext,
                    MedicalRecord.content_version,
                )
            )
            .order_by(MedicalRecord.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    changed = 0
    if rows:
        async with family_cipher_scope(
            session, family_id, principal, reason=TREE_NUT_RULE_VERSION, cipher=cipher
        ) as page_cipher:
            for row in rows:
                changed += await apply_catalog_record_repair(session, row, page_cipher, principal)
    return (rows[-1].id if len(rows) == batch_size else None), changed


async def repair_catalog_record(
    session: AsyncSession,
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    principal: Principal,
) -> bool:
    """Explicit user action; caller owns locked authority, transaction and publication."""
    if principal.actor_type != ActorType.user:
        raise PermissionError("catalog_repair_requires_user")
    family = await session.scalar(
        select(Family)
        .where(Family.id == family_id, Family.erasure_requested_at.is_(None))
        .execution_options(populate_existing=True)
    )
    key = await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    row = await session.scalar(
        select(MedicalRecord)
        .where(
            MedicalRecord.id == record_id,
            MedicalRecord.family_id == family_id,
            select(FamilyMember.id)
            .where(
                FamilyMember.id == MedicalRecord.member_id,
                FamilyMember.family_id == family_id,
                FamilyMember.erasure_requested_at.is_(None),
            )
            .exists(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if family is None or key is None or row is None:
        raise LookupError("record not found")
    if (
        row.record_type != RecordType.allergy
        or row.code_system != "icd10"
        or row.concept_ciphertext is None
    ):
        return False
    async with open_family_cipher(
        session, family_id, principal, reason=TREE_NUT_RULE_VERSION
    ) as cipher:
        decision, _, _ = _read_candidate(cipher, row)
        if decision == "needs_review":
            raise CatalogRepairAmbiguousError("catalog_repair_ambiguous")
        changed = await apply_catalog_record_repair(session, row, cipher, principal)
    if changed:
        await mark_catalog_repair_pending(session, family_id)
    return changed


@dataclass(frozen=True)
class CatalogRepairBatch:
    phase: str
    scanned: int = 0
    changed: int = 0
    ambiguous: int = 0
    private_skipped: int = 0
    busy: bool = False
    missing: bool = False


def _candidate_ids(family_id: uuid.UUID) -> Select[uuid.UUID, bool]:
    return select(MedicalRecord.id, MedicalRecord.exclude_from_processing).where(
        MedicalRecord.family_id == family_id,
        MedicalRecord.record_type == RecordType.allergy,
        MedicalRecord.code_system == "icd10",
        MedicalRecord.concept_ciphertext.is_not(None),
        select(FamilyMember.id)
        .where(
            FamilyMember.id == MedicalRecord.member_id,
            FamilyMember.family_id == family_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
        .exists(),
    )


def _state_query(family_id: uuid.UUID) -> Select[ClinicalDataRepairState]:
    return (
        select(ClinicalDataRepairState)
        .where(
            ClinicalDataRepairState.family_id == family_id,
            ClinicalDataRepairState.repair_key == TREE_NUT_RULE_VERSION,
        )
        .execution_options(populate_existing=True)
    )


def _reset(state: ClinicalDataRepairState) -> None:
    state.phase = "paused" if state.phase == "paused" else "pending"
    state.cursor, state.registry_version = None, REPAIR_VERSION
    for field in _COUNTERS:
        setattr(state, field, 0)


async def repair_condition_catalog_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 200,
    resume_paused: bool = False,
    blocking: bool = False,
) -> CatalogRepairBatch:
    """A clean session owns one batch. Failed data rolls back before safe attribution commits."""
    if not 1 <= batch_size <= 200:
        raise ValueError("batch_size must be between 1 and 200")
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError("repair requires a clean session")
    try:
        if not await acquire_family_crypto_lock(session, family_id, blocking=blocking):
            await session.rollback()
            return CatalogRepairBatch("pending", busy=True)
        family = await session.scalar(
            select(Family)
            .where(
                Family.id == family_id,
                Family.erasure_requested_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        key = (
            await session.scalar(
                select(FamilyKey)
                .where(
                    FamilyKey.family_id == family_id,
                )
                .execution_options(populate_existing=True)
            )
            if family is not None
            else None
        )
        if family is None or key is None:
            await session.rollback()
            return CatalogRepairBatch("pending", missing=True)
        state = await session.scalar(_state_query(family_id).with_for_update())
        if state is not None:
            if state.phase == "paused" and not resume_paused:
                await session.rollback()
                return CatalogRepairBatch("paused")
            if state.phase == "complete" and state.registry_version == REPAIR_VERSION:
                await session.rollback()
                return CatalogRepairBatch("complete")
        else:
            state = ClinicalDataRepairState(family_id=family_id, repair_key=TREE_NUT_RULE_VERSION)
            session.add(state)
        if state.registry_version != REPAIR_VERSION or state.phase in (None, "pending"):
            _reset(state)
        state.phase = "rows"
        await session.flush()
        query = _candidate_ids(family_id)
        if state.cursor is not None:
            query = query.where(MedicalRecord.id > state.cursor)
        candidates = (
            await session.execute(query.order_by(MedicalRecord.id).limit(batch_size))
        ).all()
        if not candidates:
            state.phase, state.cursor = "complete", None
            await session.commit()
            return CatalogRepairBatch("complete")
        public_ids = [rid for rid, private in candidates if not private]
        rows = list(
            (
                await session.scalars(
                    select(MedicalRecord)
                    .where(
                        MedicalRecord.id.in_(public_ids),
                        MedicalRecord.family_id == family_id,
                        MedicalRecord.exclude_from_processing.is_(False),
                    )
                    .options(
                        load_only(
                            MedicalRecord.id,
                            MedicalRecord.family_id,
                            MedicalRecord.record_type,
                            MedicalRecord.code_system,
                            MedicalRecord.exclude_from_processing,
                            MedicalRecord.title_ciphertext,
                            MedicalRecord.concept_ciphertext,
                            MedicalRecord.content_version,
                        )
                    )
                    .order_by(MedicalRecord.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        failure: BaseException | None = None
        resource = None

        async def apply_page(cipher: FamilyCipher | None) -> CatalogRepairBatch:
            nonlocal resource
            async with session.begin_nested():
                changed = ambiguous = 0
                for row in rows:
                    resource = str(row.id)
                    assert cipher is not None  # noqa: S101 — rows require an open boundary
                    decision, _, _ = _read_candidate(cipher, row)
                    if decision == "available":
                        changed += await apply_catalog_record_repair(
                            session, row, cipher, principal
                        )
                    elif decision == "needs_review":
                        ambiguous += 1
                private_skipped = len(candidates) - len(public_ids)
                state.cursor = candidates[-1][0]
                state.processed_count += len(candidates)
                state.changed_count += changed
                state.ambiguous_count += ambiguous
                state.private_skipped_count += private_skipped
                if not await session.scalar(
                    _candidate_ids(family_id)
                    .where(MedicalRecord.id > state.cursor)
                    .exists()
                    .select()
                ):
                    state.phase, state.cursor = "complete", None
                await session.flush()
                return CatalogRepairBatch(
                    state.phase, len(candidates), changed, ambiguous, private_skipped
                )

        try:
            if rows:
                async with open_family_cipher(
                    session, family_id, principal, reason=TREE_NUT_RULE_VERSION
                ) as cipher:
                    await session.flush()  # unwrap attribution survives the data savepoint
                    result = await apply_page(cipher)
            else:
                result = await apply_page(None)
        except BaseException as exc:
            if not session.is_active or (
                isinstance(exc, DBAPIError) and exc.connection_invalidated
            ):
                raise
            failure = exc
            integrity = isinstance(
                exc, (InvalidTag, ValueError, TypeError, KeyError, AttributeError)
            )
            await session.refresh(state)
            if integrity:
                state.phase = "paused"
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.record_update,
                family_id=family_id,
                resource=resource,
            )
            result = CatalogRepairBatch(state.phase)
        await session.commit()  # cipher scope has closed
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        if failure is not None and result.phase != "paused":
            raise RuntimeError("condition_catalog_repair_failed") from None
        return result
    except BaseException as exc:
        try:
            await session.rollback()
        except SQLAlchemyError:
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        if isinstance(exc, Exception):
            raise RuntimeError("condition_catalog_repair_failed") from None
        raise


async def catalog_repair_counts(
    session: AsyncSession, family_id: uuid.UUID
) -> CatalogRepairStatusOut:
    """One Tier-0 snapshot; availability never relies on a historical checkpoint."""
    key_exists = select(FamilyKey.id).where(FamilyKey.family_id == Family.id).exists()
    row = (
        await session.execute(
            select(
                ClinicalDataRepairState,
                Family.erasure_requested_at,
                key_exists,
            )
            .select_from(Family)
            .outerjoin(
                ClinicalDataRepairState,
                (ClinicalDataRepairState.family_id == Family.id)
                & (ClinicalDataRepairState.repair_key == TREE_NUT_RULE_VERSION),
            )
            .where(Family.id == family_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return CatalogRepairStatusOut(unavailable=True)
    state, erasing, has_key = row
    unavailable = erasing is not None or not has_key
    if state is None or state.registry_version != REPAIR_VERSION:
        return CatalogRepairStatusOut(unavailable=unavailable)
    return CatalogRepairStatusOut(
        phase=cast(Literal["pending", "rows", "complete", "paused"], state.phase),
        scanned=state.processed_count,
        changed=state.changed_count,
        ambiguous=state.ambiguous_count,
        private_skipped=state.private_skipped_count,
        unresolved=state.ambiguous_count + state.private_skipped_count,
        counts_complete=state.phase == "complete" and not unavailable,
        unavailable=unavailable,
    )


async def backfill_condition_catalog(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 200,
    resume_paused: bool = False,
    blocking: bool = False,
) -> CatalogRepairStatusOut:
    while True:
        result = await repair_condition_catalog_batch(
            session,
            family_id,
            principal,
            batch_size=batch_size,
            resume_paused=resume_paused,
            blocking=blocking,
        )
        resume_paused = False
        if result.phase in ("complete", "paused") or result.busy or result.missing:
            counts = await catalog_repair_counts(session, family_id)
            await session.rollback()
            return counts.model_copy(
                update={
                    "busy": result.busy,
                    "unavailable": result.missing or counts.unavailable,
                    "counts_complete": counts.counts_complete
                    and not result.busy
                    and not result.missing,
                }
            )


async def mark_catalog_repair_pending(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Caller holds the family lock; never resurrect erased authority or release a pause."""
    family = await session.scalar(
        select(Family)
        .where(
            Family.id == family_id,
            Family.erasure_requested_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    if family is None:
        return
    state = await session.scalar(_state_query(family_id).with_for_update())
    if state is None:
        state = ClinicalDataRepairState(family_id=family_id, repair_key=TREE_NUT_RULE_VERSION)
        session.add(state)
    _reset(state)


async def catalog_repair_candidates(
    session: AsyncSession,
    *,
    after: uuid.UUID | None = None,
    limit: int = 50,
) -> list[uuid.UUID]:
    state = select(ClinicalDataRepairState.id).where(
        ClinicalDataRepairState.family_id == Family.id,
        ClinicalDataRepairState.repair_key == TREE_NUT_RULE_VERSION,
    )
    current = state.where(
        ClinicalDataRepairState.phase == "complete",
        ClinicalDataRepairState.registry_version == REPAIR_VERSION,
    ).exists()
    paused = state.where(ClinicalDataRepairState.phase == "paused").exists()
    query = select(Family.id).where(~current, ~paused)
    if after is not None:
        query = query.where(Family.id > after)
    return list((await session.scalars(query.order_by(Family.id).limit(limit))).all())


async def catalog_repair_inventory(session: AsyncSession) -> dict[str, int | bool]:
    """Bounded Tier-0 inventory includes completed, paused and unavailable families."""
    totals: dict[str, int | bool] = {
        "families": 0,
        "scanned": 0,
        "changed": 0,
        "ambiguous": 0,
        "private_skipped": 0,
        "unresolved": 0,
        "paused": 0,
        "unavailable": 0,
        "counts_complete": True,
    }
    after = None
    while True:
        query = select(Family.id)
        if after is not None:
            query = query.where(Family.id > after)
        ids = list((await session.scalars(query.order_by(Family.id).limit(50))).all())
        if not ids:
            return totals
        for fid in ids:
            counts = await catalog_repair_counts(session, fid)
            totals["families"] += 1
            for field in ("scanned", "changed", "ambiguous", "private_skipped", "unresolved"):
                totals[field] += getattr(counts, field)
            totals["paused"] += counts.phase == "paused"
            totals["unavailable"] += counts.unavailable
            totals["counts_complete"] = bool(totals["counts_complete"] and counts.counts_complete)
        after = ids[-1]
