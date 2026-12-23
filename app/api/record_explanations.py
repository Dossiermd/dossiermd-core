"""Authenticated source inspection and saved explanations; no inference in requests."""

import asyncio
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_member
from app.models.audit import AuditAction
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.realtime import publish_change
from app.schemas.record_explanations import (
    ExplanationCreate,
    ExplanationOut,
    ExplanationReason,
    SavedQuestionsPage,
    SavedQuestionsUpdate,
    SourceKind,
    SourceRef,
    SourceSnapshot,
)
from app.security.locks import acquire_family_crypto_lock, lock_clash_as
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.record_explanations import lifecycle
from app.services.record_explanations.generation import GenerationContext
from app.services.record_explanations.sources import (
    ExplanationUnavailable,
    authorize_source_ref,
    load_source,
)

router = APIRouter(prefix="/families/{family_id}/record-explanations", tags=["record-explanations"])

_WAKE_TIMEOUT_S = 1


class CapabilityOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool
    reason: Literal["provider_unavailable"] | None = None
    basic_available: bool = True
    source_kinds: list[SourceKind] = list(SourceKind)
    max_related_sources: int = 5
    max_characters: int = 24_000
    max_block_ids: int = 256


class SourcePreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceSnapshot | None
    reason: ExplanationReason | None = None
    latest_result_id: UUID | None = None
    latest_comparison_result_id: UUID | None = None
    latest_historical_result_id: UUID | None = None


class CacheStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    status: Literal["usable", "discard"]


def unavailable(exc: ExplanationUnavailable) -> HTTPException:
    return HTTPException(404 if exc.code == "source_not_found" else 422, exc.code)


def busy() -> HTTPException:
    """Another request holds a row the source guard needs (it never waits: NOWAIT)."""
    return HTTPException(
        503,
        {"code": "record_explanation_busy", "message": "This is busy. Please try again."},
        headers={"Retry-After": "1", "Cache-Control": "no-store"},
    )


async def context_for_read(
    session: AsyncSession, family_id: UUID, current: CurrentUser, *, probe: bool = False
) -> tuple[dict[str, str | None], GenerationContext]:
    """The configuration a saved result is checked against; ``probe`` also asks whether the
    provider is ready, which can take as long as the provider does."""
    await lifecycle.authorize_operation(session, family_id, current.user.id)
    resolve = lifecycle.resolve_operation_context if probe else lifecycle.resolve_read_context
    provider, context = await resolve(session)
    if await lifecycle.provider_snapshot(session) != provider:
        context = GenerationContext()
    return provider, context


@router.get("/capability", response_model=CapabilityOut)
async def capability(
    family_id: UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> CapabilityOut:
    try:
        _, context = await context_for_read(session, family_id, current, probe=True)
        return CapabilityOut(
            available=context.available,
            reason=None if context.available else "provider_unavailable",
        )
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None


@router.get("/cache-status", response_model=list[CacheStatusOut])
async def cache_status(
    family_id: UUID,
    ids: Annotated[list[UUID], Query(max_length=100)],
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[CacheStatusOut]:
    try:
        await lifecycle.authorize_operation(session, family_id, current.user.id)
        context = GenerationContext()
        generated = set(
            (
                await session.scalars(
                    select(RecordExplanation.id).where(
                        RecordExplanation.family_id == family_id,
                        RecordExplanation.id.in_(ids),
                        RecordExplanation.state == "ready",
                    )
                )
            ).all()
        )
        if generated:
            _, context = await context_for_read(session, family_id, current)
    except ExplanationUnavailable:
        return [CacheStatusOut(id=id, status="discard") for id in ids]
    output = []
    for id in ids:
        try:
            out = await lifecycle.read_explanation(
                session, family_id, id, current, generation_context=context
            )
            usable = out.state in {"ready", "basic", "historical"} and out.result is not None
        except ExplanationUnavailable:
            usable = False
        else:
            if id in generated and lifecycle.identity_unchecked(out, context):
                # "discard" deletes the phone's saved copy; an outage is not that verdict.
                raise HTTPException(503, ExplanationReason.provider_unavailable.value)
        output.append(CacheStatusOut(id=id, status="usable" if usable else "discard"))
    return output


@router.get("/sources/{kind}/{source_id}", response_model=SourcePreviewOut)
async def source_preview(
    family_id: UUID,
    kind: SourceKind,
    source_id: UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SourcePreviewOut:
    try:
        await lifecycle.authorize_operation(session, family_id, current.user.id)
        ref = SourceRef(kind=kind, id=source_id)
        await authorize_source_ref(session, family_id, ref, user_id=current.user.id)
        ids = (
            await session.scalars(
                select(RecordExplanation)
                .join(
                    RecordExplanationSource,
                    RecordExplanationSource.explanation_id == RecordExplanation.id,
                )
                .where(
                    RecordExplanation.family_id == family_id,
                    RecordExplanationSource.kind == kind.value,
                    RecordExplanationSource.source_id == source_id,
                    RecordExplanationSource.ordinal == 0,
                )
                .order_by(RecordExplanation.created_at.desc(), RecordExplanation.id.desc())
            )
        ).all()
        context = GenerationContext()
        if any(row.state == "ready" for row in ids):
            _, context = await context_for_read(session, family_id, current)
            await authorize_source_ref(session, family_id, ref, user_id=current.user.id)
        source, reason = None, None
        try:
            source = await load_source(
                session, family_id, ref, current.principal, user_id=current.user.id
            )
        except ExplanationUnavailable as exc:
            if exc.code not in {"no_readable_text", "selection_required"}:
                raise
            reason = ExplanationReason(exc.code)
        latest, unchecked, historical, comparison = None, None, None, None
        for row in ids:
            try:
                out = await lifecycle.read_explanation(
                    session, family_id, row.id, current, generation_context=context
                )
            except ExplanationUnavailable:
                continue  # A related dependency can be unavailable without hiding this source.
            if out.result is not None and out.result.comparison is not None:
                if comparison is None and out.state in {"basic", "historical"}:
                    comparison = row.id
                continue
            if out.state in {"ready", "basic"} and latest is None:
                latest = row.id
            elif (
                unchecked is None
                and row.state == "ready"
                and lifecycle.identity_unchecked(out, context)
            ):
                unchecked = row.id
            elif out.state == "historical" and out.result is not None and historical is None:
                historical = row.id
        return SourcePreviewOut(
            source=source,
            reason=reason,
            # A result that reads now wins. Failing that, a ready one whose identity went
            # unchecked is still the latest: its read answers 503 (phones show their saved
            # copy), where no id would read as "none saved".
            latest_result_id=latest or unchecked,
            latest_comparison_result_id=comparison,
            latest_historical_result_id=historical,
        )
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None


@router.post("", response_model=ExplanationOut)
async def create(
    family_id: UUID,
    req: ExplanationCreate,
    response: Response,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ExplanationOut:
    try:
        async with lock_clash_as(session, busy()):
            out = await lifecycle.request_explanation(session, family_id, req, current, redis)
            await record_audit(
                session,
                actor_type=current.principal.actor_type,
                actor_id=current.principal.actor_id,
                action=AuditAction.record_explanation_create,
                family_id=family_id,
                resource=str(out.id),
            )
            await session.commit()
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None
    response.status_code = 202 if out.state in {"queued", "working"} else 200
    if out.state == "queued" and redis is not None:
        try:
            # Shorter than the shared pool's timeout: a silent Redis must not hold the answer.
            async with asyncio.timeout(_WAKE_TIMEOUT_S):
                await redis.enqueue_job("ai_queue_wake")
        except Exception:  # noqa: S110 — no raw transport errors in feature logs
            pass  # Durable sweep recovers lost wakes; never run inference inline.
    await publish_change(redis, family_id, "record-explanations")
    return out


@router.get("/saved-questions", response_model=SavedQuestionsPage)
async def saved_questions(
    family_id: UUID,
    member_id: UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SavedQuestionsPage:
    if member_id is not None:
        # This feature's own refusal: phones drop their saved copies on it and on no other 404.
        await get_member(
            session, family_id, member_id, detail="source_not_found", allow_missing=True
        )
    try:
        return await lifecycle.list_saved_questions(
            session, family_id, current, member_id=member_id, cursor=cursor
        )
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None


@router.put("/{explanation_id}/saved-questions", response_model=ExplanationOut)
async def update_saved_questions(
    family_id: UUID,
    explanation_id: UUID,
    req: SavedQuestionsUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ExplanationOut:
    try:
        async with lock_clash_as(session, busy()):
            out = await lifecycle.save_questions(
                session, family_id, explanation_id, req.indices, current
            )
            await session.commit()
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None
    await publish_change(redis, family_id, "record-explanations")
    return out


@router.get("/{explanation_id}", response_model=ExplanationOut)
async def read(
    family_id: UUID,
    explanation_id: UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> ExplanationOut:
    try:
        await lifecycle.authorize_operation(session, family_id, current.user.id)
        row = await session.get(RecordExplanation, explanation_id)
        context = GenerationContext()
        probed = row is not None and row.family_id == family_id and row.state == "ready"
        if probed:
            _, context = await context_for_read(session, family_id, current)
        out = await lifecycle.read_explanation(
            session, family_id, explanation_id, current, generation_context=context
        )
        if not probed and row is not None and row.state == "ready":
            # The worker committed "ready" after the first load (the read reloads the row):
            # judge the identity once it has actually been asked, not the skipped probe.
            probed = True
            _, context = await context_for_read(session, family_id, current)
            out = await lifecycle.read_explanation(
                session, family_id, explanation_id, current, generation_context=context
            )
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None
    if probed and lifecycle.identity_unchecked(out, context):
        # Not the artifact's state: phones delete a saved copy on a 200 "failed".
        raise HTTPException(503, ExplanationReason.provider_unavailable.value)
    return out


@router.delete("/{explanation_id}", status_code=204)
async def remove(
    family_id: UUID,
    explanation_id: UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    try:
        async with lock_clash_as(session, busy()):
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            await lifecycle.authorize_operation(session, family_id, current.user.id, write=True)
            # Without this family's keys a stored row is never deleted (428 ``vault_locked``);
            # checked once the caller is authorised, so no one else learns the lock state.
            await require_keys_to_replace(session, family_id)
            row = await session.get(RecordExplanation, explanation_id)
            if row is None or row.family_id != family_id:
                # Already gone, as after a first delete whose answer was lost. A 404 stays a
                # refusal, so an app never reads "not allowed" as "deleted".
                return
            await session.execute(delete(RecordExplanation).where(RecordExplanation.id == row.id))
            await record_audit(
                session,
                actor_type=current.principal.actor_type,
                actor_id=current.principal.actor_id,
                action=AuditAction.record_explanation_delete,
                family_id=family_id,
                resource=str(row.id),
            )
            await session.commit()
    except ExplanationUnavailable as exc:
        raise unavailable(exc) from None
    await publish_change(redis, family_id, "record-explanations")
