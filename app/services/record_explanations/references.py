"""Versioned, offline definitions for DossierMD record-field semantics."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.record import RecordType
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplainedTerm,
    ExplanationReason,
    ReferenceDefinition,
    SourceKind,
    SourceSnapshot,
)
from app.services.record_explanations.sources import ExplanationUnavailable

_REGISTRY_PATH = Path(__file__).parents[2] / "content" / "record_explanation_terms.v1.json"


def _normalise(value: str) -> str:
    return value.strip().casefold()


class _RegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReferenceApplicability(_RegistryModel):
    source_kind: SourceKind
    record_types: list[RecordType] | None = None
    field_paths: list[str] = Field(default_factory=list, max_length=32)
    field_path_prefixes: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def paths_are_present_and_unique(self) -> Self:
        paths = [*self.field_paths, *self.field_path_prefixes]
        if not paths or any(not path.startswith("/") for path in paths):
            raise ValueError("reference applicability requires absolute field paths")
        if len(set(paths)) != len(paths):
            raise ValueError("reference applicability paths must be unique")
        return self


class ReferenceEntry(ReferenceDefinition):
    match: list[str] = Field(min_length=1, max_length=32)
    applies_to: list[ReferenceApplicability] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def matches_are_unique(self) -> Self:
        aliases = [_normalise(alias) for alias in self.match]
        if any(not alias for alias in aliases) or len(set(aliases)) != len(aliases):
            raise ValueError("reference matches must be non-empty and unique")
        return self

    def as_definition(self) -> ReferenceDefinition:
        return ReferenceDefinition.model_validate(self.model_dump(exclude={"match", "applies_to"}))


class PendingReference(_RegistryModel):
    id: str = Field(min_length=1, max_length=200)
    topic: str = Field(min_length=1, max_length=300)
    match: list[str] = Field(min_length=1, max_length=32)
    reason: Literal["qualified_clinical_review_required"]


class ReferenceRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=100)
    entries: list[ReferenceEntry] = Field(max_length=64)
    pending_entries: list[PendingReference] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def entry_ids_are_unique(self) -> Self:
        ids = [entry.id for entry in self.entries] + [entry.id for entry in self.pending_entries]
        if len(set(ids)) != len(ids):
            raise ValueError("reference ids must be unique")
        if any(entry.version != self.version for entry in self.entries):
            raise ValueError("published reference versions must match the registry version")
        return self


@lru_cache(maxsize=1)
def load_reference_registry() -> ReferenceRegistry:
    """Read the packaged registry only; reference resolution never performs HTTP."""
    return ReferenceRegistry.model_validate(json.loads(_REGISTRY_PATH.read_text(encoding="utf-8")))


def _occurrence(text: str, alias: str, *, ignore_case: bool = True) -> str | None:
    escaped = re.escape(alias)
    prefix = r"(?<!\w)" if alias[0].isalnum() or alias[0] == "_" else ""
    suffix = r"(?!\w)" if alias[-1].isalnum() or alias[-1] == "_" else ""
    flags = re.IGNORECASE if ignore_case else 0
    match = re.search(prefix + escaped + suffix, text, flags=flags)
    return match.group(0) if match else None


def _unambiguous_aliases() -> dict[str, tuple[ReferenceEntry, str]]:
    candidates: dict[str, list[tuple[ReferenceEntry, str]]] = {}
    for entry in load_reference_registry().entries:
        for alias in entry.match:
            candidates.setdefault(_normalise(alias), []).append((entry, alias))
    return {
        alias: matches[0]
        for alias, matches in candidates.items()
        if len({entry.id for entry, _ in matches}) == 1
    }


def reference_entry(reference_id: str) -> ReferenceEntry | None:
    return next(
        (entry for entry in load_reference_registry().entries if entry.id == reference_id),
        None,
    )


def definitions_for_ids(reference_ids: set[str]) -> list[ReferenceDefinition]:
    """Resolve approved ids in registry order; unknown ids fail closed."""
    entries = load_reference_registry().entries
    known = {entry.id for entry in entries}
    if not reference_ids <= known:
        raise ExplanationUnavailable(ExplanationReason.invalid_model_output)
    return [entry.as_definition() for entry in entries if entry.id in reference_ids]


def _entry_applies(entry: ReferenceEntry, source: SourceSnapshot, block: EvidenceBlock) -> bool:
    for rule in entry.applies_to:
        if rule.source_kind != source.source.kind:
            continue
        if rule.record_types is not None and source.record_type not in rule.record_types:
            continue
        if block.field_path is None:
            continue
        if block.field_path in rule.field_paths or any(
            block.field_path.startswith(prefix) for prefix in rule.field_path_prefixes
        ):
            return True
    return False


def term_matches_reference(
    reference_id: str,
    term: str,
    source: SourceSnapshot,
    block: EvidenceBlock,
) -> bool:
    entry = reference_entry(reference_id)
    if entry is None:
        return False
    aliases = _unambiguous_aliases()
    normalised = _normalise(term)
    match = aliases.get(normalised)
    return (
        match is not None
        and match[0].id == entry.id
        and block.source == source.source
        and _entry_applies(entry, source, block)
    )


def term_occurs(text: str, term: str) -> bool:
    return _occurrence(text, term, ignore_case=False) is not None


def matching_references(
    sources: list[SourceSnapshot], blocks: list[EvidenceBlock]
) -> tuple[list[ExplainedTerm], list[ReferenceDefinition]]:
    """Match only curated whole aliases and omit ambiguous or unknown language."""
    aliases = sorted(
        _unambiguous_aliases().values(),
        key=lambda item: (-len(item[1]), item[0].id, item[1].casefold()),
    )
    source_index = {(source.source.kind.value, source.source.id): source for source in sources}
    matches: dict[str, tuple[str, list[str]]] = {}
    for block in blocks:
        source = source_index.get((block.source.kind.value, block.source.id))
        if source is None:
            continue
        for entry, alias in aliases:
            if not _entry_applies(entry, source, block):
                continue
            found = _occurrence(block.text, alias)
            if found is None:
                continue
            if entry.id not in matches:
                if len(matches) == 8:
                    continue
                matches[entry.id] = (found, [block.id])
            elif (
                term_occurs(block.text, matches[entry.id][0])
                and block.id not in matches[entry.id][1]
                and len(matches[entry.id][1]) < 12
            ):
                matches[entry.id][1].append(block.id)

    ordered_ids = [entry.id for entry in load_reference_registry().entries if entry.id in matches]
    terms = [
        ExplainedTerm(
            term=matches[reference_id][0],
            evidence_ids=matches[reference_id][1],
            reference_id=reference_id,
        )
        for reference_id in ordered_ids
    ]
    return terms, definitions_for_ids(set(ordered_ids))
