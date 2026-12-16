"""Bounded primary-data repair; operational checkpoints contain only ids and counts."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from sqlalchemy import func, or_, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, undefer
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MeasurementRollupState,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import measurement_units
from app.services.measurement import (
    ROLLUP_PAYLOAD_VERSION,
    MeasurementDataUnreadable,
    _chunk_samples,
    _locked_rollup_state,
    _prepare_canonical_sample,
    _utc_us,
    backfill_rollups,
    lock_rollup_families,
    mark_rollups_stale,
    rewrite_chunk,
    rollup_coverage,
    write_measurement_value,
)

REPAIR_KEY = "measurement_canonical_v1"
REPAIR_PRINCIPAL = Principal.worker("measurement-canonical-backfill")

version = measurement_units.MEASUREMENT_REGISTRY_VERSION
row_pending = or_(
    Measurement.canonical_status == "pending",
    Measurement.canonical_version.is_(None),
    Measurement.canonical_version != version,
)
chunk_pending = or_(
    MeasurementChunk.canonical_version.is_(None), MeasurementChunk.canonical_version != version
)


@dataclass(frozen=True)
class CanonicalRepairBatch:
    phase: str
    processed: int = 0
    ready: int = 0
    unconvertible: int = 0
    custom: int = 0
    chunks: int = 0
    busy: bool = False
    missing: bool = False


def _owned(
    model: type[Measurement] | type[MeasurementChunk],
    family_id: uuid.UUID | InstrumentedAttribute[uuid.UUID],
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (
        model.family_id == family_id,
        select(FamilyMember.id)
        .where(
            FamilyMember.id == model.member_id,
            FamilyMember.family_id == model.family_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
        .exists(),
    )


def _eligible() -> tuple[ColumnElement[bool], ...]:
    return (
        Family.erasure_requested_at.is_(None),
        select(FamilyKey.id).where(FamilyKey.family_id == Family.id).exists(),
        ~select(FamilyMember.id)
        .where(
            FamilyMember.family_id == Family.id,
            FamilyMember.erasure_requested_at.is_not(None),
        )
        .exists(),
    )


async def canonical_repair_candidates(
    session: AsyncSession, *, after: uuid.UUID | None = None, limit: int = 50
) -> list[uuid.UUID]:
    """Tier-0 discovery ignores checkpoints when primary data or cache is noncurrent."""
    state = select(ClinicalDataRepairState.id).where(
        ClinicalDataRepairState.family_id == Family.id,
        ClinicalDataRepairState.repair_key == REPAIR_KEY,
    )
    rows = select(Measurement.id).where(*_owned(Measurement, Family.id))
    chunks = select(MeasurementChunk.id).where(*_owned(MeasurementChunk, Family.id))
    buckets = select(MeasurementDailyRollup.id).where(MeasurementDailyRollup.family_id == Family.id)
    unfinished = state.where(ClinicalDataRepairState.phase != "complete").exists()
    current_rollups = (
        select(MeasurementRollupState.id)
        .where(
            MeasurementRollupState.family_id == Family.id,
            MeasurementRollupState.version == ROLLUP_PAYLOAD_VERSION,
            MeasurementRollupState.rebuilding.is_(False),
        )
        .exists()
    )
    stmt = select(Family.id).where(
        *_eligible(),
        ~state.where(ClinicalDataRepairState.phase == "paused").exists(),
        or_(
            unfinished,
            rows.where(row_pending).exists(),
            chunks.where(chunk_pending).exists(),
            ~current_rollups & or_(rows.exists(), chunks.exists(), buckets.exists()),
        ),
    )
    if after is not None:
        stmt = stmt.where(Family.id > after)
    return list((await session.scalars(stmt.order_by(Family.id).limit(limit))).all())


async def canonical_repair_counts(session: AsyncSession, family_id: uuid.UUID) -> dict[str, int]:
    """Pending inventory and committed classifications are separate, value-free counts."""
    rows: int | None = await session.scalar(
        select(func.count())
        .select_from(Measurement)
        .where(*_owned(Measurement, family_id), row_pending)
    )
    chunks: int | None = await session.scalar(
        select(func.count())
        .select_from(MeasurementChunk)
        .where(*_owned(MeasurementChunk, family_id), chunk_pending)
    )
    state = await session.scalar(
        select(ClinicalDataRepairState)
        .where(
            ClinicalDataRepairState.family_id == family_id,
            ClinicalDataRepairState.repair_key == REPAIR_KEY,
        )
        .execution_options(populate_existing=True)
    )
    return {
        "pending_rows": rows or 0,
        "pending_chunks": chunks or 0,
        **{
            name: getattr(state, name + "_count") if state else 0
            for name in ("processed", "ready", "unconvertible", "custom")
        },
    }


async def repair_measurement_canonical_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 500,
    resume_paused: bool = False,
) -> CanonicalRepairBatch:
    """Commit one bounded primary batch and its checkpoint, closing the cipher first.

    The caller supplies a clean session. The outer transaction retains access/failure
    attribution when the nested data transaction rolls back; connection loss cannot
    promise that audit durability.
    """
    if not 1 <= batch_size <= 500:
        raise ValueError("batch_size must be between 1 and 500")
    if session.in_transaction():
        raise ValueError("repair requires a clean session")
    try:
        if not await acquire_family_crypto_lock(session, family_id, blocking=False):
            await session.rollback()
            return CanonicalRepairBatch("pending", busy=True)
        family: Family | None = await session.scalar(
            select(Family)
            .where(Family.id == family_id, *_eligible())
            .execution_options(populate_existing=True)
        )
        if family is None:
            await session.rollback()
            return CanonicalRepairBatch("pending", missing=True)
        # Keep the fresh key in the identity map until the boundary opens under this lock.
        key = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
        if key is None:
            await session.rollback()
            return CanonicalRepairBatch("pending", missing=True)
        state = await session.scalar(
            select(ClinicalDataRepairState)
            .where(
                ClinicalDataRepairState.family_id == family_id,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if state is not None and state.phase == "paused" and not resume_paused:
            await session.rollback()
            return CanonicalRepairBatch("paused")
        if state is None:
            state = ClinicalDataRepairState(family_id=family_id, repair_key=REPAIR_KEY)
            session.add(state)
        previous_phase = state.phase
        row_query = select(Measurement).where(*_owned(Measurement, family_id), row_pending)
        chunk_query = select(MeasurementChunk).where(
            *_owned(MeasurementChunk, family_id), chunk_pending
        )
        has_rows = bool(await session.scalar(select(row_query.exists())))
        has_chunks = bool(await session.scalar(select(chunk_query.exists())))
        if state.registry_version != version or state.phase in (None, "pending", "paused"):
            state.phase, state.cursor, state.registry_version = "rows", None, version
        elif state.phase in ("complete", "rollups") and has_rows:
            state.phase, state.cursor = "rows", None
        elif state.phase in ("complete", "rollups") and has_chunks:
            state.phase, state.cursor = "chunks", None
        elif state.phase == "complete":
            current = await session.scalar(
                select(MeasurementRollupState.id).where(
                    MeasurementRollupState.family_id == family_id,
                    MeasurementRollupState.version == ROLLUP_PAYLOAD_VERSION,
                    MeasurementRollupState.rebuilding.is_(False),
                )
            )
            if current is None:
                state.phase, state.cursor = "rollups", None
        # Multi-family ingest prelocks rollup state. Match that order before
        # claiming data rows so an edit/repair cannot hold the opposite edge.
        await lock_rollup_families(session, [family_id])
        rows: list[Measurement] = []
        if state.phase == "rows":
            row_batch_query = row_query
            if state.cursor is not None:
                row_batch_query = row_batch_query.where(Measurement.id > state.cursor)
            rows = list(
                (
                    await session.scalars(
                        row_batch_query.order_by(Measurement.id)
                        .limit(batch_size)
                        .with_for_update(of=Measurement)
                        .execution_options(populate_existing=True)
                    )
                ).all()
            )
            if not rows:
                # Completion proof is deliberately independent of the optimisation cursor.
                has_rows = bool(await session.scalar(select(row_query.exists())))
                state.phase, state.cursor = ("rows" if has_rows else "chunks"), None
        chunk: MeasurementChunk | None = None
        if not rows and state.phase == "chunks" and has_chunks:
            chunk_batch_query = chunk_query
            if state.cursor is not None:
                chunk_batch_query = chunk_batch_query.where(MeasurementChunk.id > state.cursor)
            chunk = await session.scalar(
                chunk_batch_query.order_by(MeasurementChunk.id)
                .limit(1)
                .options(undefer(MeasurementChunk.payload_ciphertext))
                .with_for_update(of=MeasurementChunk)
                .execution_options(populate_existing=True)
            )
            if chunk is None:
                state.cursor = None  # final scan saw candidates behind the cursor
        if not rows and chunk is None:
            if state.phase == "chunks":
                has_chunks = bool(await session.scalar(select(chunk_query.exists())))
                has_rows = bool(await session.scalar(select(row_query.exists())))
                state.cursor = None
                if not has_chunks:
                    state.phase = "rows" if has_rows else "rollups"
            if state.phase in ("rollups", "complete"):
                # Even a completed checkpoint cannot veto primary work discovered late.
                if await session.scalar(select(row_query.exists())):
                    state.phase, state.cursor = "rows", None
                elif await session.scalar(select(chunk_query.exists())):
                    state.phase, state.cursor = "chunks", None
            if state.phase == "rollups" and previous_phase != "rollups":
                await mark_rollups_stale(session, family_id)
            result = CanonicalRepairBatch(state.phase)
            await session.commit()
            return result
        failure = None
        resource = f"measurement_chunk:{chunk.id}" if chunk is not None else None
        try:
            async with open_family_cipher(
                session, family_id, principal, reason="measurement canonical repair"
            ) as cipher:
                await session.flush()  # key_unwrap is OUTSIDE the data savepoint
                async with session.begin_nested():
                    counts = {"ready": 0, "unconvertible": 0, "custom": 0}
                    if chunk is not None:
                        source_id = chunk.id
                        samples = _chunk_samples(cipher, chunk)
                        expected = []
                        processed = 0
                        for sample in samples:
                            if sample.canonical_version == version and sample.canonical_status in (
                                "ready",
                                "custom",
                                "unconvertible",
                            ):
                                expected.append(sample)
                            else:
                                checked = _prepare_canonical_sample(chunk, sample, "archive")
                                expected.append(checked)
                                counts[checked.canonical_status] += 1
                                processed += 1
                        new = await rewrite_chunk(
                            session, cipher=cipher, chunk=chunk, samples=samples, mode="repair"
                        )
                        if (
                            new is None
                            or _chunk_samples(cipher, new) != expected
                            or (
                                new.family_id,
                                new.member_id,
                                new.metric_type,
                                new.custom_metric,
                                new.unit,
                                new.source,
                                new.source_id,
                                new.source_app,
                                new.day,
                                _utc_us(new.start_at),
                                _utc_us(new.end_at),
                                new.count,
                            )
                            != (
                                chunk.family_id,
                                chunk.member_id,
                                chunk.metric_type,
                                chunk.custom_metric,
                                chunk.unit,
                                chunk.source,
                                chunk.source_id,
                                chunk.source_app,
                                chunk.day,
                                _utc_us(chunk.start_at),
                                _utc_us(chunk.end_at),
                                chunk.count,
                            )
                            or new.canonical_version != version
                        ):
                            raise MeasurementDataUnreadable()
                    else:
                        for row in rows:
                            resource = f"measurement:{row.id}"
                            write_measurement_value(cipher, row, mode="repair")
                            counts[row.canonical_status] += 1
                        source_id, processed = rows[-1].id, len(rows)
                    await mark_rollups_stale(session, family_id)
                    state.cursor = source_id
                    state.processed_count += processed
                    for name, count in counts.items():
                        setattr(state, name + "_count", getattr(state, name + "_count") + count)
                    await session.flush()
                    if chunk is None and not await session.scalar(select(row_query.exists())):
                        state.phase, state.cursor = "chunks", None
                    elif chunk is not None and not await session.scalar(
                        select(chunk_query.exists())
                    ):
                        more_rows = await session.scalar(select(row_query.exists()))
                        state.phase, state.cursor = ("rows" if more_rows else "rollups"), None
                    result = CanonicalRepairBatch(
                        state.phase,
                        processed=processed,
                        chunks=int(chunk is not None),
                        ready=counts["ready"],
                        unconvertible=counts["unconvertible"],
                        custom=counts["custom"],
                    )
        except BaseException as exc:
            if not session.is_active or (
                isinstance(exc, DBAPIError) and exc.connection_invalidated
            ):
                raise
            failure = exc
            integrity = isinstance(
                exc,
                (
                    InvalidTag,
                    MeasurementDataUnreadable,
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                ),
            )
            if integrity:
                # SAVEPOINT rollback expires changed ORM fields; reload before recording the pause.
                await session.refresh(state)
                state.phase = "paused"
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.measurement_canonical_repair,
                family_id=family_id,
                resource=resource,
                reason="integrity failure" if integrity else "batch interrupted",
            )
            result = CanonicalRepairBatch("paused" if integrity else "rows")
        await session.commit()
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        if failure is not None and result.phase != "paused":
            raise RuntimeError("measurement_canonical_repair_failed") from None
        return result
    except BaseException as exc:
        try:
            await session.rollback()
        except SQLAlchemyError:
            # A dead connection can fail cleanup too; never expose its SQL/parameters.
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        if isinstance(exc, Exception):
            raise RuntimeError("measurement_canonical_repair_failed") from None
        raise


async def backfill_measurement_canonical(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 500,
    resume_paused: bool = False,
) -> dict[str, int | str | bool]:
    """Drain bounded primary batches, then certify a full derived rebuild under lock."""
    try:
        while True:
            result = await repair_measurement_canonical_batch(
                session, family_id, principal, batch_size=batch_size, resume_paused=resume_paused
            )
            resume_paused = False  # an explicit retry is one attempt, not an integrity loop
            if result.busy or result.missing or result.phase == "paused":
                break
            if result.phase not in ("rollups", "complete"):
                continue
            if result.phase == "rollups":
                # A new invocation replays the prefix; an old version-0 cursor is no proof.
                await backfill_rollups(session, family_id, principal)
            if not await acquire_family_crypto_lock(session, family_id, blocking=False):
                await session.rollback()
                result = CanonicalRepairBatch("rollups", busy=True)
                break
            family = await session.scalar(
                select(Family.id).where(Family.id == family_id, *_eligible())
            )
            if family is None:
                await session.rollback()
                result = CanonicalRepairBatch("pending", missing=True)
                break
            state = await session.scalar(
                select(ClinicalDataRepairState)
                .where(
                    ClinicalDataRepairState.family_id == family_id,
                    ClinicalDataRepairState.repair_key == REPAIR_KEY,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if state is None:
                # A restore between windows can replace operational state entirely.
                await session.rollback()
                continue
            if state.phase == "paused":
                await session.rollback()
                result = CanonicalRepairBatch("paused")
                break
            # Serialize with import-style stale markers as well as crypto-locked writers.
            await _locked_rollup_state(session, family_id)
            pending = await canonical_repair_counts(session, family_id)
            if state.registry_version != version or pending["pending_rows"]:
                state.phase, state.cursor, state.registry_version = "rows", None, version
            elif pending["pending_chunks"]:
                state.phase, state.cursor = "chunks", None
            elif (await rollup_coverage(session, family_id))["complete"]:
                state.phase, state.cursor = "complete", None
            else:
                state.phase, state.cursor = "rollups", None
            result = CanonicalRepairBatch(state.phase, busy=state.phase == "rollups")
            await session.commit()
            if result.phase == "complete" or result.busy:
                break
        # Results describe committed state only, including earlier invocations' work.
        counts = await canonical_repair_counts(session, family_id)
        state = await session.scalar(
            select(ClinicalDataRepairState)
            .where(
                ClinicalDataRepairState.family_id == family_id,
                ClinicalDataRepairState.repair_key == REPAIR_KEY,
            )
            .execution_options(populate_existing=True)
        )
        phase = state.phase if state is not None else result.phase
        await session.rollback()
        return {
            "family": str(family_id),
            "phase": phase,
            "registry_version": version,
            **counts,
            "busy": result.busy,
        }
    except BaseException as exc:
        try:
            await session.rollback()
        except SQLAlchemyError:
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        if isinstance(exc, Exception):
            raise RuntimeError("measurement_canonical_repair_failed") from None
        raise
