"""Typed contracts for source-bounded record explanations."""

from __future__ import annotations

import enum
from collections import Counter
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.record import RecordType

MAX_MANIFEST_BLOCKS = 4_096


class SourceKind(str, enum.Enum):
    record = "record"
    document = "document"
    lab_panel = "lab_panel"
    supplement = "supplement"


class ExplanationReason(str, enum.Enum):
    excluded_from_processing = "excluded_from_processing"
    no_readable_text = "no_readable_text"
    selection_required = "selection_required"
    source_changed = "source_changed"
    provider_unavailable = "provider_unavailable"
    invalid_model_output = "invalid_model_output"
    model_context_limit = "model_context_limit"
    cancelled = "cancelled"


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _duplicates(values: list[Any]) -> set[Any]:
    return {value for value, count in Counter(values).items() if count > 1}


class SourceRef(_ContractModel):
    kind: SourceKind
    id: UUID


class EvidenceBlock(_ContractModel):
    id: str = Field(min_length=1, max_length=512)
    source: SourceRef
    label: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=24_000)
    field_path: str | None = Field(default=None, max_length=512)


class SourceCoverage(_ContractModel):
    scope: Literal["structured_record", "extracted_text", "selected_passages"]
    completeness: Literal["complete", "partial", "unknown"]
    method: str | None = Field(default=None, max_length=100)
    pages_total: int | None = Field(default=None, ge=0)
    pages_read: int | None = Field(default=None, ge=0)
    text_truncated: bool = False
    warnings: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def pages_read_cannot_exceed_total(self) -> Self:
        if (
            self.pages_read is not None
            and self.pages_total is not None
            and self.pages_read > self.pages_total
        ):
            raise ValueError("pages_read cannot exceed pages_total")
        return self


class SourceSnapshot(_ContractModel):
    source: SourceRef
    family_id: UUID
    member_id: UUID
    record_type: RecordType | None = None
    title: str = Field(min_length=1, max_length=800)
    occurred_on: date | None = None
    canonical: dict[str, Any]
    revision: str = Field(min_length=1, max_length=256)
    blocks: list[EvidenceBlock] = Field(max_length=MAX_MANIFEST_BLOCKS)
    coverage: SourceCoverage

    @model_validator(mode="after")
    def block_ids_are_unique_and_belong_to_source(self) -> Self:
        duplicate_ids = _duplicates([block.id for block in self.blocks])
        if duplicate_ids:
            raise ValueError("block ids must be unique within a source")
        if any(block.source != self.source for block in self.blocks):
            raise ValueError("every evidence block must belong to the snapshot source")
        return self


class ExplanationStatement(_ContractModel):
    section: Literal["summary", "uncertainty", "next_steps", "questions", "connections"]
    text: str = Field(min_length=1, max_length=800)
    evidence_ids: list[str] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def evidence_ids_are_unique(self) -> Self:
        if _duplicates(self.evidence_ids):
            raise ValueError("evidence ids must be unique within a statement")
        return self


class ExplainedTerm(_ContractModel):
    term: str = Field(min_length=1, max_length=200)
    evidence_ids: list[str] = Field(min_length=1, max_length=12)
    reference_id: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def evidence_ids_are_unique(self) -> Self:
        if _duplicates(self.evidence_ids):
            raise ValueError("evidence ids must be unique within a term")
        return self


class ExplanationDraft(_ContractModel):
    statements: list[ExplanationStatement] = Field(max_length=22)
    terms: list[ExplainedTerm] = Field(max_length=8)

    @model_validator(mode="after")
    def enforce_section_and_term_limits(self) -> Self:
        limits = {
            "summary": 3,
            "uncertainty": 6,
            "next_steps": 6,
            "questions": 3,
            "connections": 4,
        }
        counts: Counter[str] = Counter(statement.section for statement in self.statements)
        for section, limit in limits.items():
            if counts[section] > limit:
                raise ValueError(f"{section} supports at most {limit} statements")
        normalised_terms = [term.term.casefold().strip() for term in self.terms]
        if _duplicates(normalised_terms):
            raise ValueError("explained terms must be unique")
        return self


class ExplanationCreate(_ContractModel):
    source: SourceRef
    related_sources: list[SourceRef] = Field(default_factory=list, max_length=5)
    block_ids: list[str] | None = Field(default=None, max_length=256)
    refresh: bool = False
    mode: Literal["auto", "basic"] = "auto"
    comparison: bool = False

    @model_validator(mode="after")
    def selections_are_unique(self) -> Self:
        if self.comparison and (self.mode != "basic" or len(self.related_sources) != 1):
            raise ValueError("comparison requires basic mode and one earlier source")
        refs = [self.source, *self.related_sources]
        if _duplicates([(ref.kind, ref.id) for ref in refs]):
            raise ValueError("source references must be unique")
        if self.block_ids is not None and _duplicates(self.block_ids):
            raise ValueError("block ids must be unique")
        return self


class ReferenceDefinition(_ContractModel):
    id: str = Field(min_length=1, max_length=200)
    definition: str = Field(min_length=1, max_length=1_200)
    source_title: str = Field(min_length=1, max_length=300)
    source_url: str | None = Field(max_length=2_000)
    reviewed_on: date
    version: str = Field(min_length=1, max_length=100)
    review_status: Literal["clinical_reviewed", "product_semantics"]

    @field_validator("source_url")
    @classmethod
    def source_url_must_be_http(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or parsed.hostname is None
            or any(character.isspace() for character in value)
        ):
            raise ValueError("source_url must be an http:// or https:// URL")
        return value


class GenerationProvenance(_ContractModel):
    generation_identity: str | None = Field(default=None, exclude=True, pattern=r"^[0-9a-f]{64}$")
    model: str = Field(min_length=1, max_length=200)
    model_revision: str | None = Field(default=None, max_length=256)
    prompt_version: str = Field(min_length=1, max_length=100)
    profile_version: str = Field(min_length=1, max_length=100)
    tokenizer_revision: str = Field(min_length=1, max_length=256)
    evidence_builder_version: str = Field(min_length=1, max_length=100)
    reference_versions: dict[str, str] = Field(default_factory=dict, max_length=8)


class ComparisonReason(str, enum.Enum):
    chronology_unknown = "chronology_unknown"
    chronology_equal = "chronology_equal"
    chronology_reversed = "chronology_reversed"
    incompatible_sources = "incompatible_sources"
    identity_not_established = "identity_not_established"
    ambiguous_match = "ambiguous_match"
    incompatible_units = "incompatible_units"
    partial_coverage = "partial_coverage"
    unsupported_numeric_precision = "unsupported_numeric_precision"
    not_recorded_in_selection = "not_recorded_in_selection"
    text_only = "text_only"


class ComparisonItem(_ContractModel):
    label: str = Field(min_length=1, max_length=200)
    status: Literal["changed", "same", "cannot_compare"]
    reason: ComparisonReason | None = None
    left_evidence_ids: list[str] = Field(max_length=MAX_MANIFEST_BLOCKS)
    right_evidence_ids: list[str] = Field(max_length=MAX_MANIFEST_BLOCKS)

    @model_validator(mode="after")
    def valid_evidence_and_reason(self) -> Self:
        if not self.left_evidence_ids and not self.right_evidence_ids:
            raise ValueError("comparison requires evidence")
        if _duplicates(self.left_evidence_ids) or _duplicates(self.right_evidence_ids):
            raise ValueError("comparison evidence must be unique")
        if self.status == "cannot_compare" and (self.reason is None or self.reason == "text_only"):
            raise ValueError("comparison limitation requires a reason")
        if self.status != "cannot_compare" and (
            not self.left_evidence_ids
            or not self.right_evidence_ids
            or self.reason not in {None, ComparisonReason.text_only}
        ):
            raise ValueError("comparable rows require both sides and no limitation")
        return self


class RecordComparison(_ContractModel):
    method: Literal["literal_fields_v1"] = "literal_fields_v1"
    items: list[ComparisonItem] = Field(min_length=1, max_length=MAX_MANIFEST_BLOCKS * 2)


QuestionIndex = Annotated[int, Field(strict=True, ge=0, le=21)]


class SavedQuestionsUpdate(_ContractModel):
    indices: list[QuestionIndex] = Field(max_length=3)

    @model_validator(mode="after")
    def unique_indices(self) -> Self:
        if _duplicates(self.indices):
            raise ValueError("saved question indices must be unique")
        return self


class ExplanationResult(_ContractModel):
    schema_version: Literal[1] = 1
    mode: Literal["explanation", "basic"]
    sources: list[SourceSnapshot] = Field(min_length=1, max_length=6)
    statements: list[ExplanationStatement] = Field(max_length=22)
    terms: list[ExplainedTerm] = Field(max_length=8)
    references: list[ReferenceDefinition] = Field(max_length=8)
    generated_at: datetime
    historical: bool = False
    provenance: GenerationProvenance | None = None
    comparison: RecordComparison | None = None
    saved_question_indices: list[QuestionIndex] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_membership_and_bounds(self) -> Self:
        SavedQuestionsUpdate(indices=self.saved_question_indices)
        if any(
            i >= len(self.statements) or self.statements[i].section != "questions"
            for i in self.saved_question_indices
        ):
            raise ValueError("saved indices must refer to question statements")
        if self.saved_question_indices and self.mode != "explanation":
            raise ValueError("only generated questions may be saved")
        if self.comparison is not None:
            from app.services.record_explanations.comparison import build_comparison

            if self.mode != "basic" or len(self.sources) != 2:
                raise ValueError("comparison requires two basic sources")
            if self.comparison != build_comparison(self.sources):
                raise ValueError("comparison must match selected literal evidence")
        draft = ExplanationDraft(statements=self.statements, terms=self.terms)
        del draft

        source_keys = [(source.source.kind, source.source.id) for source in self.sources]
        if _duplicates(source_keys):
            raise ValueError("result sources must be unique")

        block_ids = [block.id for source in self.sources for block in source.blocks]
        if _duplicates(block_ids):
            raise ValueError("evidence block ids must be unique across all sources")
        available_blocks = set(block_ids)
        evidence_items: list[ExplanationStatement | ExplainedTerm] = [*self.statements, *self.terms]
        used_evidence = {
            evidence_id for item in evidence_items for evidence_id in item.evidence_ids
        }
        if not used_evidence <= available_blocks:
            raise ValueError("all evidence ids must resolve to result sources")

        block_sources = {
            block.id: (block.source.kind, block.source.id)
            for source in self.sources
            for block in source.blocks
        }
        if any(
            statement.section == "connections"
            and len({block_sources[i] for i in statement.evidence_ids}) < 2
            for statement in self.statements
        ):
            raise ValueError("connections require two selected sources")

        reference_ids = [reference.id for reference in self.references]
        if _duplicates(reference_ids):
            raise ValueError("reference ids must be unique")
        available_references = set(reference_ids)
        if any(term.reference_id not in available_references for term in self.terms):
            raise ValueError("every explained term must resolve to a reference")
        return self


class ExplanationOut(_ContractModel):
    id: UUID
    state: Literal["queued", "working", "ready", "basic", "historical", "stale", "failed"]
    reason: ExplanationReason | None = None
    result: ExplanationResult | None = None


class SavedQuestionsPage(_ContractModel):
    items: list[ExplanationOut] = Field(max_length=50)
    next_cursor: str | None = None
