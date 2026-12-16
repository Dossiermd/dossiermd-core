"""Bounded, audited sleep provenance repair using instance-local checkpoints."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.sleep import SleepEntry
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.sleep import SleepDataUnreadable, decrypt_sleep, prepare_sleep_payload

REPAIR_KEY = "sleep_semantics_v1"
REPAIR_VERSION = 1
REPAIR_PRINCIPAL = Principal.worker("sleep-semantics-backfill")


@dataclass(frozen=True)
class SleepRepairBatch:
    phase: str
    scanned: int = 0
    processed: int = 0
    busy: bool = False
    missing: bool = False


def _eligible_family():
    return (
        Family.erasure_requested_at.is_(None),
        select(FamilyKey.family_id).where(FamilyKey.family_id == Family.id).exists(),
        ~select(FamilyMember.id)
        .where(FamilyMember.family_id == Family.id, FamilyMember.erasure_requested_at.is_not(None))
        .exists(),
    )


def _owned_nights(family_id: uuid.UUID):
    return select(SleepEntry).where(
        SleepEntry.family_id == family_id,
        select(FamilyMember.id)
        .where(
            FamilyMember.id == SleepEntry.member_id,
            FamilyMember.family_id == family_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
        .exists(),
    )


async def sleep_repair_families(
    session: AsyncSession,
    *,
    after: uuid.UUID | None = None,
    limit: int = 50,
) -> list[uuid.UUID]:
    """Keyset-page each eligible family once.

    Basis is encrypted: only a bounded full scan certifies completion. A complete checkpoint is
    rescanned only when one of the family's nights was written at or after it (Tier-0
    ``created_at``/``updated_at``), so an unchanged family costs no key unwrap or audit per
    sweep. A legacy row written by a pre-package writer whose transaction began before the
    checkpoint can be missed until it is next written; the conservative read adapter
    (``sleep_payload_for_read``) still withholds its total meanwhile.
    """
    state = ClinicalDataRepairState
    changed_since = (
        select(SleepEntry.id)
        .where(
            SleepEntry.family_id == state.family_id,
            or_(
                SleepEntry.created_at >= state.updated_at,
                SleepEntry.updated_at >= state.updated_at,
            ),
        )
        .exists()
    )
    query = select(Family.id).where(
        *_eligible_family(),
        select(SleepEntry.id).where(SleepEntry.family_id == Family.id).exists(),
        ~select(state.id)
        .where(
            state.family_id == Family.id,
            state.repair_key == REPAIR_KEY,
            or_(
                state.phase == "paused",
                and_(
                    state.phase == "complete",
                    state.registry_version == REPAIR_VERSION,
                    ~changed_since,
                ),
            ),
        )
        .exists(),
    )
    if after is not None:
        query = query.where(Family.id > after)
    return list(await session.scalars(query.order_by(Family.id).limit(limit)))


async def repair_sleep_semantics_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 500,
    resume_paused: bool = False,
) -> SleepRepairBatch:
    """Own one transaction: try-lock, fresh reads, audited open, atomic data/checkpoint.

    The outer transaction retains attribution if the nested data SAVEPOINT rolls back.
    A dead connection cannot promise audit durability. No cipher survives a commit.
    """
    if not 1 <= batch_size <= 500:
        raise ValueError("batch_size must be between 1 and 500")
    if session.in_transaction():
        raise ValueError("repair requires a clean session")
    try:
        if not await acquire_family_crypto_lock(session, family_id):
            await session.rollback()
            return SleepRepairBatch(phase="pending", busy=True)
        family = await session.scalar(
            select(Family)
            .where(Family.id == family_id, *_eligible_family())
            .execution_options(populate_existing=True)
        )
        if family is None or not await session.scalar(select(_owned_nights(family_id).exists())):
            await session.rollback()
            return SleepRepairBatch(phase="pending", missing=True)
        # Retain the freshly read key in this identity map before opening the boundary.
        key = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
        if key is None:
            await session.rollback()
            return SleepRepairBatch(phase="pending", missing=True)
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
            return SleepRepairBatch("paused")
        if state is None:
            state = ClinicalDataRepairState(
                family_id=family_id,
                repair_key=REPAIR_KEY,
                phase="rows",
                registry_version=REPAIR_VERSION,
            )
            session.add(state)
        elif state.registry_version != REPAIR_VERSION or state.phase in (
            "complete",
            "paused",
            "chunks",
            "rollups",
        ):
            state.phase, state.cursor, state.registry_version = "rows", None, REPAIR_VERSION
        await session.flush()
        query = _owned_nights(family_id)
        if state.cursor is not None:
            query = query.where(SleepEntry.id > state.cursor)
        rows = list(
            await session.scalars(
                query.order_by(SleepEntry.id)
                .limit(batch_size)
                .with_for_update(of=SleepEntry)
                .execution_options(populate_existing=True)
            )
        )
        if not rows:
            state.phase = "pending" if state.phase == "rows" else "complete"
            state.cursor = None
            await session.commit()
            return SleepRepairBatch(state.phase)
        failure: BaseException | None = None
        resource = f"{REPAIR_KEY}:v{REPAIR_VERSION}"
        try:
            async with open_family_cipher(
                session, family_id, principal, reason="repair sleep semantics"
            ) as cipher:
                await session.flush()  # key_unwrap lives outside the data SAVEPOINT
                async with session.begin_nested():
                    processed = 0
                    for entry in rows:
                        resource = str(entry.id)
                        payload = decrypt_sleep(cipher, entry)
                        if payload.get("duration_basis") in ("device", "reported", "unknown"):
                            continue
                        prepared = prepare_sleep_payload(
                            night_of=entry.night_of,
                            payload=payload,
                            source=entry.source,
                            source_app=entry.source_app,
                            origin="repair",
                        )
                        entry.payload_ciphertext = cipher.encrypt_str(
                            json.dumps(prepared), context=entry.aad_context("payload_ciphertext")
                        )
                        processed += 1
                    state.cursor = rows[-1].id
                    state.processed_count += processed
                    state.ready_count += processed
                    # Repairs found during verification invalidate the verified prefix.
                    if state.phase == "pending" and processed:
                        state.cursor = None
                    # A batch that rewrote nothing is attributed by its key_unwrap row alone.
                    if processed:
                        await record_audit(
                            session,
                            actor_type=principal.actor_type,
                            actor_id=principal.actor_id,
                            action=AuditAction.sleep_semantics_repair,
                            family_id=family_id,
                            resource=f"{REPAIR_KEY}:v{REPAIR_VERSION}:scanned={len(rows)}:processed={processed}",
                            reason="batch committed",
                        )
                    await session.flush()
                    result = SleepRepairBatch(state.phase, scanned=len(rows), processed=processed)
        except BaseException as exc:
            if not session.is_active or isinstance(exc, DBAPIError) and exc.connection_invalidated:
                raise
            failure = exc
            integrity = isinstance(
                exc,
                (SleepDataUnreadable, InvalidTag, ValueError, TypeError, KeyError, AttributeError),
            )
            await session.refresh(state)
            if integrity:
                state.phase = "paused"
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.sleep_semantics_repair,
                family_id=family_id,
                resource=resource,
                reason="integrity failure" if integrity else "batch interrupted",
            )
            result = SleepRepairBatch(state.phase, scanned=len(rows))
        await session.commit()
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        if failure is not None and result.phase != "paused":
            raise RuntimeError("sleep_semantics_repair_failed") from None
        return result
    except BaseException as exc:
        try:
            await session.rollback()
        except SQLAlchemyError:
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        if isinstance(exc, Exception):
            raise RuntimeError("sleep_semantics_repair_failed") from None
        raise


async def backfill_sleep_semantics(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 500,
    resume_paused: bool = False,
) -> dict[str, int | str | bool]:
    while True:
        result = await repair_sleep_semantics_batch(
            session, family_id, principal, batch_size=batch_size, resume_paused=resume_paused
        )
        resume_paused = False
        if result.busy or result.missing or result.phase in ("paused", "complete"):
            break
    state = await session.scalar(
        select(ClinicalDataRepairState)
        .where(
            ClinicalDataRepairState.family_id == family_id,
            ClinicalDataRepairState.repair_key == REPAIR_KEY,
        )
        .execution_options(populate_existing=True)
    )
    out = {
        "family": str(family_id),
        "phase": state.phase if state else result.phase,
        "version": REPAIR_VERSION,
        "processed": state.processed_count if state else 0,
        "busy": result.busy,
    }
    await session.rollback()
    return out
