"""Selected-source preparation, validation and one-attempt sidecar dispatch."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import get_settings
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplanationDraft,
    ExplanationReason,
    ExplanationResult,
    GenerationProvenance,
    SourceSnapshot,
)
from app.services.ai_egress import ai_service_headers
from app.services.record_explanations import metrics
from app.services.record_explanations.references import (
    definitions_for_ids,
    matching_references,
    term_matches_reference,
    term_occurs,
)
from app.services.record_explanations.sources import ExplanationUnavailable

# This transport also ships independently in the AI image; no backend imports there.
from app.services.record_explanations.transport import (
    DestinationUnavailable,
    origin_of,
    post_json,
    resolve_destination,
)


def _invalid() -> ExplanationUnavailable:
    return ExplanationUnavailable(ExplanationReason.invalid_model_output)


def _validated_selection(
    sources: list[SourceSnapshot], blocks: list[EvidenceBlock]
) -> tuple[dict[tuple[str, UUID], SourceSnapshot], list[EvidenceBlock]]:
    source_index: dict[tuple[str, UUID], SourceSnapshot] = {}
    known_blocks: dict[str, EvidenceBlock] = {}
    for source in sources:
        key = (source.source.kind.value, source.source.id)
        if key in source_index:
            raise _invalid()
        source_index[key] = source
        for block in source.blocks:
            if block.id in known_blocks:
                raise _invalid()
            known_blocks[block.id] = block
    if not sources or not blocks:
        raise _invalid()
    if (
        len({source.family_id for source in sources}) != 1
        or len({source.member_id for source in sources}) != 1
    ):
        raise _invalid()
    if len({block.id for block in blocks}) != len(blocks):
        raise _invalid()
    if any(known_blocks.get(block.id) != block for block in blocks):
        raise _invalid()
    return source_index, blocks


def prepare_result_sources(
    sources: list[SourceSnapshot], blocks: list[EvidenceBlock]
) -> list[SourceSnapshot]:
    """Copy only selected evidence into display snapshots without changing freshness ids."""
    source_index, selected = _validated_selection(sources, blocks)
    selected_by_source: dict[tuple[str, UUID], list[EvidenceBlock]] = {}
    for block in selected:
        key = (block.source.kind.value, block.source.id)
        if key not in source_index:
            raise _invalid()
        selected_by_source.setdefault(key, []).append(block)

    result: list[SourceSnapshot] = []
    for source in sources:
        key = (source.source.kind.value, source.source.id)
        chosen = selected_by_source.get(key)
        if not chosen:
            continue
        full_ids = {block.id for block in source.blocks}
        selected_ids = {block.id for block in chosen}
        coverage = source.coverage.model_copy(deep=True)
        updates: dict[str, object] = {
            "blocks": [block.model_copy(deep=True) for block in chosen],
            "coverage": coverage,
        }
        if selected_ids != full_ids:
            coverage = coverage.model_copy(
                update={"scope": "selected_passages", "completeness": "partial"}
            )
            # Date uncertainty lived in canonical; do not retain an apparently exact date.
            updates.update(coverage=coverage, canonical={}, occurred_on=None)
        result.append(
            source.model_copy(
                deep=True,
                update=updates,
            )
        )
    return result


def validate_draft(
    draft: ExplanationDraft,
    sources: list[SourceSnapshot],
    blocks: list[EvidenceBlock],
    reference_ids: set[str],
) -> ExplanationDraft:
    """Reject model output that escapes selected evidence or approved definitions."""
    try:
        checked = ExplanationDraft.model_validate(draft.model_dump())
    except ValidationError as exc:
        raise _invalid() from exc
    source_index, _ = _validated_selection(sources, blocks)
    selected = {block.id: block for block in blocks}
    definitions_for_ids(reference_ids)
    for statement in checked.statements:
        if any(evidence_id not in selected for evidence_id in statement.evidence_ids):
            raise _invalid()
        if (
            statement.section == "connections"
            and len(
                {(selected[i].source.kind, selected[i].source.id) for i in statement.evidence_ids}
            )
            < 2
        ):
            raise _invalid()
    for term in checked.terms:
        if any(evidence_id not in selected for evidence_id in term.evidence_ids):
            raise _invalid()
        if term.reference_id not in reference_ids:
            raise _invalid()
        for evidence_id in term.evidence_ids:
            block = selected[evidence_id]
            source = source_index[(block.source.kind.value, block.source.id)]
            if not term_matches_reference(term.reference_id, term.term, source, block):
                raise _invalid()
            if not term_occurs(block.text, term.term):
                raise _invalid()
    return checked


def basic_result(
    sources: list[SourceSnapshot], blocks: list[EvidenceBlock], *, now: datetime
) -> ExplanationResult:
    """Return selected details and local definitions, without generated conclusions."""
    result_sources = prepare_result_sources(sources, blocks)
    selected_blocks = [block for source in result_sources for block in source.blocks]
    terms, references = matching_references(result_sources, selected_blocks)
    return ExplanationResult(
        mode="basic",
        sources=result_sources,
        statements=[],
        terms=terms,
        references=references,
        generated_at=now,
    )


class GenerationContext(BaseModel):
    """Internal source-free identity, deliberately absent from public capability."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    configuration_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    available: bool = False
    reason: ExplanationReason | None = ExplanationReason.provider_unavailable


class GenerationIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    configuration_id: str = Field(pattern=r"^[0-9a-f]{64}$")


def generation_configured() -> bool:
    """resolve_destination's static precondition, with no DNS or network: the AI service URL
    parses and its origin is on the record-explanation allowlist. When False every probe fails
    closed before any network call, so an unknown identity is this deployment's steady state
    (no generation), never an outage. Keep in step with transport.resolve_destination."""
    settings = get_settings()
    try:
        allowlist = {
            origin_of(value.strip(), origin_only=True)
            for value in settings.ai_record_explanation_allowed_origins.split(",")
            if value.strip()
        }
        return origin_of(settings.ai_service_url) in allowlist
    except DestinationUnavailable:
        return False


async def resolve_generation_identity(
    provider: dict[str, str | None], *, timeout: float = 2
) -> str | None:
    """One source-free call the AI service answers without touching its provider, bounded
    across DNS/connect/read, no retries. Enough to check a saved result, so reads and
    archives use it."""
    settings = get_settings()
    try:
        async with asyncio.timeout(timeout):
            target = await resolve_destination(
                settings.ai_service_url, settings.ai_record_explanation_allowed_origins
            )
            response = await post_json(
                target,
                "/explain-record/identity",
                provider,
                ai_service_headers(),
                timeout=timeout,
            )
            return GenerationIdentity.model_validate(response, strict=True).configuration_id
    except Exception:  # noqa: S110 — no provider diagnostics in archives or reads
        pass
    return None


async def resolve_generation_context(provider: dict[str, str | None]) -> GenerationContext:
    settings = get_settings()
    try:
        async with asyncio.timeout(12):
            target = await resolve_destination(
                settings.ai_service_url, settings.ai_record_explanation_allowed_origins
            )
            # Longer than the 10 s the AI service gives its provider: its own "unavailable"
            # names the configuration, which giving up at the same moment would lose.
            response = await post_json(
                target, "/explain-record/capability", provider, ai_service_headers(), timeout=12
            )
        context = GenerationContext.model_validate(response)
        # The internal reason is deliberately closed; don't trust provider error detail.
        if context.configuration_id and (
            context.available or response.get("reason") == "provider_unavailable"
        ):
            return context
    except Exception:  # noqa: S110 — source-free transport errors are intentionally undisclosed
        pass
    return GenerationContext()


async def generation_capability(provider: dict[str, str | None]) -> dict[str, Any]:
    context = await resolve_generation_context(provider)
    return {"available": context.available, "reason": context.reason}


async def generate_explanation(
    sources: list[SourceSnapshot],
    blocks: list[EvidenceBlock],
    provider: dict[str, str | None],
    *,
    now: datetime,
    expected_configuration_id: str | None = None,
) -> ExplanationResult:
    """One dispatch, no session/cipher/ORM objects and no hidden model retry.

    Unavailable capability returns basic details. A dispatched failure raises a closed
    reason for lifecycle to persist as failed; callers can explicitly request basic details.
    """
    result_sources = prepare_result_sources(sources, blocks)
    if sum(len(block.text) for block in blocks) > 24000 or len(blocks) > 256:
        raise ExplanationUnavailable(ExplanationReason.selection_required)
    _, references = matching_references(sources, blocks)
    settings = get_settings()
    if not settings.ai_service_url:
        return basic_result(sources, blocks, now=now)
    if expected_configuration_id is None:
        context = await resolve_generation_context(provider)
        if not context.available or context.configuration_id is None:
            return basic_result(sources, blocks, now=now)
        expected_configuration_id = context.configuration_id
    attempted = False
    try:
        async with asyncio.timeout(125):  # sidecar owns the inner total 120-second attempt
            target = await resolve_destination(
                settings.ai_service_url, settings.ai_record_explanation_allowed_origins
            )
            payload = {
                "expected_configuration_id": expected_configuration_id,
                **{key: provider.get(key) for key in ("provider", "base_url", "model")},
                "blocks": [b.model_dump(mode="json") for b in blocks],
                "references": [{"id": r.id, "definition": r.definition} for r in references],
            }
            attempted = True
            started = time.monotonic()
            try:
                response = await post_json(
                    target, "/explain-record", payload, ai_service_headers(), timeout=123
                )
            finally:
                metrics.inference(sources[0].source.kind, (time.monotonic() - started) * 1000)
    except DestinationUnavailable:
        if not attempted:
            return basic_result(sources, blocks, now=now)
        raise ExplanationUnavailable(ExplanationReason.provider_unavailable) from None
    except TimeoutError:
        if not attempted:
            return basic_result(sources, blocks, now=now)
        raise ExplanationUnavailable(ExplanationReason.provider_unavailable) from None
    if response.get("status") == "changed":
        raise ExplanationUnavailable(ExplanationReason.source_changed)
    if response.get("status") == "unavailable":
        if response.get("reason") == "model_context_limit":
            raise ExplanationUnavailable(ExplanationReason.model_context_limit)
        return basic_result(sources, blocks, now=now)
    if response.get("status") != "ready":
        reason = (
            ExplanationReason.invalid_model_output
            if response.get("reason") == "invalid_model_output"
            else ExplanationReason.provider_unavailable
        )
        raise ExplanationUnavailable(reason)
    try:
        if response.get("configuration_id") != expected_configuration_id:
            raise ExplanationUnavailable(ExplanationReason.source_changed)
        draft = ExplanationDraft.model_validate(response["draft"], strict=True)
        draft = validate_draft(draft, sources, blocks, {r.id for r in references})
        provenance = GenerationProvenance.model_validate(
            {
                **response["provenance"],
                "generation_identity": expected_configuration_id,
                "evidence_builder_version": "1",
                "reference_versions": {r.id: r.version for r in references},
            },
            strict=True,
        )
        return ExplanationResult(
            mode="explanation",
            sources=result_sources,
            statements=draft.statements,
            terms=draft.terms,
            references=definitions_for_ids({term.reference_id for term in draft.terms}),
            generated_at=now,
            provenance=provenance,
        )
    except (KeyError, TypeError, ValueError):
        raise _invalid() from None
