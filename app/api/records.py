"""Medical-record endpoints.

Encrypted content is decrypted only inside the crypto boundary, and only to
serve an authorized request. Each access is audited. (Family-member and
relationship endpoints live in ``app/api/members.py``.)
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    OFFSET_MAX,
    CurrentUser,
    get_dispatcher,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_admin,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.record import MedicalRecord
from app.realtime import publish_change
from app.schemas import (
    CatalogRepairConflictOut,
    CatalogRepairNotFoundOut,
    CatalogRepairStatusOut,
    ConditionCatalogOut,
    ConditionExistsOut,
    FamilyBusyOut,
    RecordCreate,
    RecordErrorOut,
    RecordOut,
    RecordUpdate,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.principal import Principal
from app.services import records as records_service
from app.services import search_index
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.ratelimit import catalog_repair_limit
from app.services.records import decrypt_concept as _decrypt_concept
from app.services.records import decrypt_details as _decrypt_details
from app.services.records import record_out as _to_out
from app.tasks import TaskDispatcher, commit_and_run_followups, take_refreshed_share_families

router = APIRouter(prefix="/families/{family_id}", tags=["records"])


@router.get(
    "/condition-catalog",
    response_model=ConditionCatalogOut,
    response_description="Curated and imported coded suggestions",
)
async def get_condition_catalog(
    family_id: uuid.UUID,
    q: str | None = Query(default=None),
    category: str | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> ConditionCatalogOut:
    """Concepts for the coded picker: the curated common conditions/allergies (with
    both ICD-10 + SNOMED codes), plus matches from any **bulk-imported** full code
    set (ICD-10-CM / SNOMED) for the unit's preferred taxonomy when a query is given.
    Free-text entry remains available for anything not listed."""
    from app.services.condition_catalog import search_concepts
    from app.services.quota import get_family

    family = await get_family(session, family_id)
    concepts = await search_concepts(
        session,
        preferred_system=family.preferred_taxonomy,
        q=q,
        category=category,
    )
    return ConditionCatalogOut.model_validate({"concepts": concepts})


async def _read_record(
    session: AsyncSession,
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    user_id: uuid.UUID,
    principal: Principal,
) -> RecordOut:
    """One record, decrypted through the boundary and audited as a read."""
    record = await records_service.get_record_resource(session, family_id, record_id)

    async with open_family_cipher(
        session, family_id, principal, reason="read record", for_write=False
    ) as cipher:
        title = cipher.decrypt_str(
            record.title_ciphertext, context=record.aad_context("title_ciphertext")
        )
        body = (
            cipher.decrypt_str(
                record.body_ciphertext, context=record.aad_context("body_ciphertext")
            )
            if record.body_ciphertext
            else None
        )
        code, code_display = _decrypt_concept(cipher, record)
        details = _decrypt_details(cipher, record)

    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user_id),
        action=AuditAction.record_read,
        family_id=family_id,
        resource=str(record.id),
    )
    return _to_out(
        record,
        title=title,
        body=body,
        code=code,
        code_display=code_display,
        details=details,
        include_catalog_repair_status=True,
    )


@router.post(
    "/records",
    response_description="Original create result or previously committed acknowledgement",
    response_model=RecordOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "model": ConditionExistsOut | FamilyBusyOut,
            "description": (
                "The person already has this condition (code `condition_exists`), or the "
                "family is busy: retry"
            ),
        },
        422: {
            "model": RecordErrorOut,
            "description": (
                "Invalid date (`invalid_record_date`), coding (`invalid_record_coding`) "
                "or onset age (`invalid_onset_age`)"
            ),
        },
    },
)
async def create_record(
    family_id: uuid.UUID,
    req: RecordCreate,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> RecordOut:
    await get_member(session, family_id, req.member_id)

    # A form's retry after a lost response answers with the record the first attempt
    # created, re-read and decrypted like any read — and skips the hereditary fan-out and
    # the search-index invalidation, which already ran for it.
    # If that record was deleted since, a new one is created like any other: the fan-out runs
    # for it under the sharing policy in force now.
    caller_id = current.user.id  # before reserve(): its race path expires loaded objects
    reservation = await reserve(
        session, request, caller_id, form_endpoint("record", family_id), resource=MedicalRecord
    )
    if isinstance(reservation, Replayed):
        return await _read_record(
            session, family_id, reservation.resource_id, caller_id, current.principal
        )

    if "date_precision" in req.model_fields_set and req.date_precision is None:
        records_service.refuse_record_date()
    clean_details = {k: v for k, v in (req.details or {}).items() if v not in (None, "")}
    record = await records_service.create_record(
        session,
        family_id=family_id,
        member_id=req.member_id,
        record_type=req.record_type,
        title=req.title,
        body=req.body,
        date_precision=req.date_precision,
        occurred_on=req.occurred_on,
        occurred_year=req.occurred_year,
        occurred_on_approximate=req.occurred_on_approximate,
        ended_on=req.ended_on,
        exclude_from_processing=(
            req.exclude_from_processing
            if "exclude_from_processing" in req.model_fields_set
            else None
        ),
        is_hereditary=req.is_hereditary,
        inheritance_pattern=req.inheritance_pattern,
        code_system=req.code_system.value if req.code_system else None,
        code=req.code,
        code_display=req.code_display,
        details=clean_details or None,
        onset_changes={
            key: getattr(req, key)
            for key in ("onset_age_years", "onset_age_precision")
            if key in req.model_fields_set
        },
        principal=current.principal,
        refuse_duplicate_condition=True,
    )
    if reservation is not None:
        reservation.resource_id = record.id

    # Hereditary records auto-share with connected relatives per the unit's
    # policy. Handed to the background dispatcher (ARQ in production; inline when
    # no worker is available) so the response isn't blocked by the fan-out.
    await dispatcher.propagate(session, record, current.user.id)
    # Records don't publish a realtime event, so invalidate the search index directly (other
    # searchable entities go through publish_change → search_index.invalidate). Commit first so a
    # concurrent rebuild can't re-cache a pre-commit snapshot.
    await commit_and_run_followups(session)
    search_index.invalidate(family_id)
    return await _read_record(session, family_id, record.id, current.user.id, current.principal)


@router.get("/records", response_model=list[RecordOut])
async def list_records(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    record_type: str | None = Query(default=None),
    limit: int | None = Query(
        # Safety cap (not None): listing records decrypts each server-side through the crypto
        # boundary, so an unbounded default is an O(rows) decrypt storm for a decades-long family.
        # 2000 is far above any realistic discrete-record count (records ≠ measurements/labs, which
        # have their own models) yet bounds the pathological case; a caller that truly needs more
        # pages explicitly. Proper per-page virtualization for the tail is a follow-up.
        default=2000,
        ge=1,
        le=100000,
        description="Cap DB rows (most-recent-first pages).",
    ),
    offset: int | None = Query(
        default=None, ge=0, le=OFFSET_MAX, description="Skip rows (use with limit)."
    ),
    is_hereditary: bool | None = Query(
        default=None,
        description=(
            "Only records whose hereditary flag matches (a Tier-0 column: no decryption to filter)."
        ),
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[RecordOut]:
    """List records (decrypted) for the unit, optionally filtered. Audited as a read."""
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(MedicalRecord).where(MedicalRecord.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(MedicalRecord.member_id == member_id)
    if record_type is not None:
        stmt = stmt.where(MedicalRecord.record_type == record_type)
    if is_hereditary is not None:
        # Narrows only: a hereditary view reaches an old/undated record the capped
        # most-recent-first page would otherwise cut off.
        stmt = stmt.where(MedicalRecord.is_hereditary.is_(is_hereditary))
    if limit is not None or offset is not None:
        # Paged reads are most-recent-first (undated records last), deterministically
        # ordered so offset pagination is stable; the unpaged response keeps its
        # existing order.
        stmt = stmt.order_by(
            MedicalRecord.occurred_on.desc().nulls_last(),
            MedicalRecord.created_at.desc(),
            MedicalRecord.id,
        )
        if offset is not None:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
    records = list((await session.execute(stmt)).scalars())

    out: list[RecordOut] = []
    if records:
        async with open_family_cipher(
            session, family_id, current.principal, reason="list records", for_write=False
        ) as cipher:

            def _decrypt_all() -> list[RecordOut]:
                # One thread hop for the whole decrypt loop (AES-GCM releases the GIL)
                # so a large record list doesn't stall the event loop.
                decoded: list[RecordOut] = []
                for r in records:
                    try:
                        title = cipher.decrypt_str(
                            r.title_ciphertext, context=r.aad_context("title_ciphertext")
                        )
                        body = (
                            cipher.decrypt_str(
                                r.body_ciphertext, context=r.aad_context("body_ciphertext")
                            )
                            if r.body_ciphertext
                            else None
                        )
                        code, code_display = _decrypt_concept(cipher, r)
                        details = _decrypt_details(cipher, r)
                    except PrivateSlotUnavailableError:
                        if cipher._dk_private is None:
                            continue
                        raise
                    decoded.append(
                        _to_out(
                            r,
                            title=title,
                            body=body,
                            code=code,
                            code_display=code_display,
                            details=details,
                            include_catalog_repair_status=True,
                        )
                    )
                return decoded

            out = await asyncio.to_thread(_decrypt_all)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.record_read,
            family_id=family_id,
            reason=f"listed {len(out)} records",
        )
    return out


@router.get("/records/{record_id}", response_model=RecordOut)
async def get_record(
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> RecordOut:
    return await _read_record(session, family_id, record_id, current.user.id, current.principal)


@router.patch(
    "/records/{record_id}",
    response_model=RecordOut,
    responses={
        409: {
            "model": ConditionExistsOut | FamilyBusyOut | RecordErrorOut,
            "description": (
                "The change would duplicate an active condition (`condition_exists`), the "
                "record's year date needs an updated app (`record_precision_upgrade_required`), "
                "or the family is busy: retry"
            ),
        },
        422: {
            "model": RecordErrorOut,
            "description": (
                "Invalid date (`invalid_record_date`), coding (`invalid_record_coding`) or "
                "onset age (`invalid_onset_age`), or a coded record was renamed without a "
                "coding choice (`record_coding_choice_required`)"
            ),
        },
    },
)
async def update_record(
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    req: RecordUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> RecordOut:
    written = await records_service.update_record(
        session,
        family_id=family_id,
        record_id=record_id,
        changes=req,
        principal=current.principal,
    )
    if written.changed and not written.record.exclude_from_processing:
        # An existing active share of this record carries a copy of its disclosed fields;
        # refresh it after commit. Private records were retired above.
        await dispatcher.refresh_record_shares(session, written.record.id, current.user.id)
    await commit_and_run_followups(session)  # commit-then-invalidate (see create_record)
    search_index.invalidate(family_id)
    for affected in sorted(written.affected_families):
        await publish_change(redis, affected, "records")
        await publish_change(redis, affected, "shares")
        await publish_change(redis, affected, "hubs")
    # Inline share refresh: tell the recipients after the refresh committed.
    for refreshed in sorted(take_refreshed_share_families(session) - written.affected_families):
        await publish_change(redis, refreshed, "shares")
    return written.out


@router.get(
    "/catalog-repair",
    response_model=CatalogRepairStatusOut,
    response_description="Current or last catalogue repair pass; counts may be incomplete",
)
async def catalog_repair_status(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> CatalogRepairStatusOut:
    from app.services.condition_catalog_repair import catalog_repair_counts

    await catalog_repair_limit(redis, current.user.id)
    return await catalog_repair_counts(session, family_id)


@router.post(
    "/records/{record_id}/repair-catalog",
    response_model=RecordOut,
    response_description="Updated or unchanged saved record",
    responses={
        404: {"model": CatalogRepairNotFoundOut, "description": "Record is unavailable"},
        409: {
            "model": CatalogRepairConflictOut,
            "description": "Saved coding needs deliberate review",
        },
    },
)
async def repair_catalog_record(
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RecordOut:
    from app.services.condition_catalog_repair import CatalogRepairAmbiguousError
    from app.services.condition_catalog_repair import repair_catalog_record as repair

    await catalog_repair_limit(redis, current.user.id)
    try:
        changed = await repair(session, family_id, record_id, current.principal)
    except LookupError:
        raise HTTPException(404, "record not found") from None
    except CatalogRepairAmbiguousError:
        raise HTTPException(409, {"code": "catalog_repair_ambiguous"}) from None
    # Serialize while still holding the lock; a rotation/cut cannot change this response.
    out = await _read_record(session, family_id, record_id, current.user.id, current.principal)
    await session.commit()
    if changed:
        await publish_change(redis, family_id, "records")
        await publish_change(redis, family_id, "hubs")
    return out


@router.delete("/records/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_record(
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    from app.services.private_egress import SourceRef, lock_source_egress_families

    await lock_source_egress_families(
        session, family_id=family_id, sources=(SourceRef("medical_records", record_id, None),)
    )
    record = await session.scalar(
        select(MedicalRecord)
        .where(MedicalRecord.id == record_id, MedicalRecord.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if record is None or record.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "record not found")
    from app.services.records import delete_record as delete_source_record

    affected_families = await delete_source_record(session, record)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.record_delete,
        family_id=family_id,
        resource=str(record_id),
    )
    await session.commit()  # commit-then-invalidate (see create_record)
    search_index.invalidate(family_id)
    for affected in sorted(affected_families):
        await publish_change(redis, affected, "records")
        await publish_change(redis, affected, "shares")
        await publish_change(redis, affected, "hubs")
