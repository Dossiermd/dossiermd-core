"""Durable prepare → infer → save. No DB transaction or cipher survives either HTTP hop.

Lock order is family → job → artifact; all auth/source/settings guards after that are
FOR SHARE NOWAIT, so unrelated multirow writers cannot invert our blocking order.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_job import AiJob
from app.models.record_explanation import RecordExplanation
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplanationReason,
    SourceSnapshot,
)
from app.security.principal import Principal
from app.services.private_egress import lock_source_egress_families
from app.services.record_explanations import generation, lifecycle, metrics
from app.services.record_explanations.sources import ExplanationUnavailable

if TYPE_CHECKING:
    from app.services.ai_queue import AiJobClaim

PRINCIPAL = Principal.worker("record-explanations")
GUARD_ATTEMPTS = 3


@dataclass(frozen=True)
class PreparedAttempt:
    family_id: UUID
    explanation_id: UUID
    generation_token: UUID
    sources: list[SourceSnapshot]
    blocks: list[EvidenceBlock]
    provider: dict[str, str | None]
    configuration_id: str


def lock_collision(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == "55P03"


async def guarded_phase[T](session: AsyncSession, operation: Callable[[], Awaitable[T]]) -> T:
    """Retry the entire short transaction; save retries reuse the in-memory result."""
    for attempt in range(GUARD_ATTEMPTS):
        try:
            result = await operation()
            await session.commit()
            return result
        except DBAPIError as exc:
            await session.rollback()
            if not lock_collision(exc) or attempt == GUARD_ATTEMPTS - 1:
                raise ExplanationUnavailable(ExplanationReason.provider_unavailable) from None
            await asyncio.sleep(0.03 * (attempt + 1))
        except Exception:
            await session.rollback()
            raise
    raise ExplanationUnavailable(ExplanationReason.provider_unavailable)


async def claimed_artifact(
    session: AsyncSession, family_id: UUID, explanation_id: UUID, claim: AiJobClaim
) -> RecordExplanation | None:
    from app.services.ai_queue import scrub_ticket

    await lock_source_egress_families(session, family_id=family_id, sources=())
    metadata = await session.scalar(
        select(RecordExplanation).where(
            RecordExplanation.id == explanation_id, RecordExplanation.family_id == family_id
        )
    )
    if metadata is not None:
        try:
            await lifecycle.guard_artifact_sources(session, metadata)
        except ExplanationUnavailable:
            # Continue only to terminalize this claim; current_sources repeats the denial
            # before any request/payload decrypt. Source locks already precede job/artifact.
            pass
    job = await session.scalar(
        select(AiJob)
        .where(AiJob.id == claim.job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        job is None
        or job.family_id != family_id
        or job.kind != "explain_record"
        or job.status != "running"
        or job.attempts != claim.attempt
        or scrub_ticket(job.payload) != {"explanation_id": str(explanation_id)}
    ):
        return None
    row: RecordExplanation | None = await session.scalar(
        select(RecordExplanation)
        .where(RecordExplanation.id == explanation_id, RecordExplanation.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    return row


async def current_sources(
    session: AsyncSession, row: RecordExplanation
) -> tuple[lifecycle.SavedRequest, list[SourceSnapshot], list[EvidenceBlock]]:
    if row.requested_by is None:
        raise ExplanationUnavailable("source_not_found")
    await lifecycle.authorize_operation(
        session, row.family_id, row.requested_by, write=True, guard=True, member_id=row.member_id
    )
    if any(
        getattr(row, key) != value for key, value in asdict(lifecycle.current_versions()).items()
    ):
        raise ExplanationUnavailable(ExplanationReason.source_changed)
    saved = await lifecycle.load_request(session, row, PRINCIPAL)
    await lifecycle.guard_sources(
        session, [r.source for r in saved.revisions], family_id=row.family_id
    )
    sources, blocks = await lifecycle.reload_request_sources(
        session, row, saved, PRINCIPAL, user_id=row.requested_by
    )
    return saved, sources, blocks


async def terminal(session: AsyncSession, row: RecordExplanation, code: str) -> None:
    row.safe_reason = "cancelled" if code in {"source_not_found", "invalid_selection"} else code
    row.state = (
        "stale"
        if row.safe_reason in {"cancelled", "source_changed", "excluded_from_processing"}
        else "failed"
    )
    row.payload_ciphertext = None
    await metrics.transition(session, row.id, metrics.Outcome(row.state), row.safe_reason)


async def run_explanation_job(
    session: AsyncSession, explanation_id: UUID, claim: AiJobClaim | None
) -> str | None:
    if claim is None:
        raise ExplanationUnavailable(ExplanationReason.cancelled)
    job = await session.get(AiJob, claim.job_id)
    if job is None:
        return None
    family_id = job.family_id
    queued_at = (
        job.created_at.replace(tzinfo=UTC) if job.created_at.tzinfo is None else job.created_at
    )
    provider, context = await lifecycle.resolve_operation_context(session)

    async def prepare() -> PreparedAttempt | None:
        row = await claimed_artifact(session, family_id, explanation_id, claim)
        if row is None or row.state not in {"queued", "working"}:
            return None
        try:
            saved, sources, blocks = await current_sources(session, row)
            if await lifecycle.provider_snapshot(session, guard=True) != provider:
                raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
            if context.configuration_id and context.configuration_id != saved.generation_identity:
                raise ExplanationUnavailable(ExplanationReason.source_changed)
            if not context.available or not context.configuration_id:
                raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
            if row.inference_attempts >= 2:
                await terminal(session, row, "provider_unavailable")
                return None
            if row.inference_attempts == 0:
                metrics.queue_delay(
                    session,
                    sources[0].source.kind,
                    (datetime.now(UTC) - queued_at).total_seconds() * 1000,
                )
            row.inference_attempts += 1  # Durable reservation, including crashes before dispatch.
            row.state = "working"
            row.safe_reason = None
            return PreparedAttempt(
                family_id,
                row.id,
                row.generation_token,
                sources,
                blocks,
                provider,
                context.configuration_id,
            )
        except ExplanationUnavailable as exc:
            if exc.code != "provider_unavailable":
                await terminal(session, row, exc.code)
                return None
            raise

    prepared = await guarded_phase(session, prepare)
    if prepared is None:
        return None
    try:
        result = await generation.generate_explanation(
            prepared.sources,
            prepared.blocks,
            prepared.provider,
            now=datetime.now(UTC),
            expected_configuration_id=prepared.configuration_id,
        )
        # A dispatched failure cannot silently turn into a successful basic explanation.
        if result.mode != "explanation":
            raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
        post_provider, post_context = await lifecycle.resolve_operation_context(session)

        async def save() -> None:
            row = await claimed_artifact(session, family_id, explanation_id, claim)
            if (
                row is None
                or row.state not in {"queued", "working"}
                or row.generation_token != prepared.generation_token
            ):
                return
            try:
                saved, current, _ = await current_sources(session, row)
                if [s.revision for s in current] != [s.revision for s in prepared.sources]:
                    raise ExplanationUnavailable(ExplanationReason.source_changed)
                if await lifecycle.provider_snapshot(session, guard=True) != post_provider:
                    raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
                if post_provider != prepared.provider:
                    raise ExplanationUnavailable(ExplanationReason.source_changed)
                if post_context.configuration_id is None:
                    raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
                actual = result.provenance.generation_identity if result.provenance else None
                if not (
                    saved.generation_identity
                    == prepared.configuration_id
                    == actual
                    == post_context.configuration_id
                ):
                    raise ExplanationUnavailable(ExplanationReason.source_changed)
                # Final fresh shared evaluator for optional-row insertion/billing semantics.
                if row.requested_by is None:
                    raise ExplanationUnavailable("source_not_found")
                await lifecycle.authorize_operation(
                    session, family_id, row.requested_by, write=True
                )
                await lifecycle.store_result(session, row, result, PRINCIPAL)
                metrics.stage(session, metrics.Outcome.ready, prepared.sources[0].source.kind)
            except ExplanationUnavailable as exc:
                if exc.code != "provider_unavailable":
                    await terminal(session, row, exc.code)
                    return
                raise

        await guarded_phase(session, save)
    except Exception as exc:
        from app.security.kms import KMSBusy

        # A key-service refusal requeues the row (never terminal, never a spent
        # inference verdict) and reaches the durable queue as KMSBusy, which retries it.
        busy = exc if isinstance(exc, KMSBusy) else None
        code = exc.code if isinstance(exc, ExplanationUnavailable) else "provider_unavailable"

        async def fail() -> None:
            row = await claimed_artifact(session, family_id, explanation_id, claim)
            if (
                row is not None
                and row.state in {"queued", "working"}
                and row.generation_token == prepared.generation_token
            ):
                if busy is None and (
                    code
                    in {
                        "source_changed",
                        "source_not_found",
                        "excluded_from_processing",
                        "invalid_selection",
                        "model_context_limit",
                    }
                    or row.inference_attempts >= 2
                ):
                    await terminal(session, row, code)
                else:
                    row.state, row.safe_reason = "queued", code

        await guarded_phase(session, fail)
        if busy is not None:
            raise KMSBusy(busy.retry_after_seconds) from None
        # No original exception, context or traceback enters queue logging.
        raise ExplanationUnavailable(
            ExplanationReason.cancelled
            if code in {"source_not_found", "invalid_selection"}
            else ExplanationReason(code)
        ) from None
    return "complete"
