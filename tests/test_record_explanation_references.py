from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

import pytest

from app.models.record import RecordType
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplainedTerm,
    ExplanationDraft,
    ExplanationStatement,
    SourceCoverage,
    SourceKind,
    SourceRef,
    SourceSnapshot,
)
from app.services.record_explanations.sources import ExplanationUnavailable

FAMILY_ID = UUID("20000000-0000-0000-0000-000000000001")
MEMBER_ID = UUID("30000000-0000-0000-0000-000000000001")


def _snapshot(
    *,
    source_id: UUID = UUID("10000000-0000-0000-0000-000000000001"),
    texts: tuple[str, ...] = (
        "frequency: as_needed",
        "occurred_on_approximate: true",
    ),
    coverage: SourceCoverage | None = None,
    kind: SourceKind = SourceKind.record,
    record_type: RecordType = RecordType.medication,
    field_paths: tuple[str, ...] | None = None,
) -> SourceSnapshot:
    ref = SourceRef(kind=kind, id=source_id)
    paths = field_paths or tuple(f"/field/{index}" for index in range(len(texts)))
    return SourceSnapshot(
        source=ref,
        family_id=FAMILY_ID,
        member_id=MEMBER_ID,
        record_type=record_type if kind == SourceKind.record else None,
        title="Synthetic medication",
        canonical={"sentinel": "full canonical source remains authoritative"},
        revision="full-source-revision",
        blocks=[
            EvidenceBlock(
                id=f"{kind.value}:{source_id}/field/{index}",
                source=ref,
                label=f"Field {index}",
                text=text,
                field_path=paths[index],
            )
            for index, text in enumerate(texts)
        ],
        coverage=coverage or SourceCoverage(scope="structured_record", completeness="complete"),
    )


def test_registry_is_offline_versioned_and_publishes_only_reviewed_product_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("runtime HTTP forbidden")),
    )
    from app.services.record_explanations.references import load_reference_registry

    registry = load_reference_registry()

    assert registry.version == "1"
    assert registry.entries
    assert {entry.review_status for entry in registry.entries} == {"product_semantics"}
    assert all(entry.source_url is None for entry in registry.entries)
    assert all(entry.version == registry.version for entry in registry.entries)
    assert {entry.id for entry in registry.entries} == {
        "record.approximate_date",
        "lab.reference_range_fields",
        "lab.reported_flag_field",
        "medication.route_field",
        "medication.scheduled_frequency",
        "medication.as_needed_frequency",
    }
    assert {entry.id for entry in registry.pending_entries} == {
        "medical.possibility_confirmation",
        "medical.history_family_history",
        "medical.negation",
        "medical.lab_interpretation",
        "medical.follow_up_referral",
        "medical.extracted_text_uncertainty",
    }


def test_frequency_definition_says_it_summarises_the_dose_schedule() -> None:
    # A regimen's `frequency` is derived from its dose schedule (a richer schedule reads
    # "custom"), so the definition must not claim the field records the chosen schedule.
    from app.services.record_explanations.references import reference_entry

    entry = reference_entry("medication.scheduled_frequency")

    assert entry is not None
    text = entry.definition.casefold()
    assert "derive" in text and "dose schedule" in text and "custom" in text
    assert "records the schedule selected" not in text
    # Patients read this definition: plain words ("twice daily"), never the API's snake_case
    # tokens ("twice_daily", "as_needed").
    assert re.search(r"\b[a-z]+_[a-z_]+\b", entry.definition) is None
    assert "twice daily" in text and "as needed" in text


def test_matching_uses_exact_curated_occurrences_and_leaves_medical_terms_unresolved() -> None:
    from app.services.record_explanations.references import matching_references

    snapshot = _snapshot(
        texts=(
            "frequency: AS_NEEDED. Possible MS was mentioned; XYZ is unknown.",
            "frequency: as_neededness is not the curated value.",
        ),
        kind=SourceKind.supplement,
        field_paths=("/frequency", "/frequency"),
    )

    terms, definitions = matching_references([snapshot], snapshot.blocks)

    assert [(term.term, term.reference_id, term.evidence_ids) for term in terms] == [
        (
            "frequency",
            "medication.scheduled_frequency",
            [snapshot.blocks[0].id, snapshot.blocks[1].id],
        ),
        ("AS_NEEDED", "medication.as_needed_frequency", [snapshot.blocks[0].id]),
    ]
    assert [definition.id for definition in definitions] == [
        "medication.scheduled_frequency",
        "medication.as_needed_frequency",
    ]
    assert all(term not in {"Possible", "MS", "XYZ"} for term in [item.term for item in terms])


def test_ambiguous_or_unknown_reference_ids_are_not_resolved() -> None:
    from app.services.record_explanations.references import definitions_for_ids

    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        definitions_for_ids({"medical.ms", "unknown.reference"})


def test_alias_collision_is_left_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.record_explanations.references as references

    registry = references.load_reference_registry()
    first = registry.entries[0].model_copy(update={"id": "collision.first", "match": ["shared"]})
    second = registry.entries[0].model_copy(update={"id": "collision.second", "match": ["shared"]})
    fixture = registry.model_copy(update={"entries": [first, second]})
    monkeypatch.setattr(references, "load_reference_registry", lambda: fixture)
    snapshot = _snapshot(
        texts=("occurred_on_approximate: shared",),
        field_paths=("/occurred_on_approximate",),
    )

    terms, definitions = references.matching_references([snapshot], snapshot.blocks)

    assert terms == []
    assert definitions == []


def test_pending_medical_content_cannot_be_looked_up_or_matched() -> None:
    from app.services.record_explanations.references import (
        definitions_for_ids,
        load_reference_registry,
        matching_references,
    )

    registry = load_reference_registry()
    pending_id = registry.pending_entries[0].id
    snapshot = _snapshot(
        texts=("Possible condition, not confirmed. Follow-up referral recommended.",),
        field_paths=("/body",),
    )

    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        definitions_for_ids({pending_id})
    assert matching_references([snapshot], snapshot.blocks) == ([], [])


def test_product_semantics_require_matching_source_and_field_context() -> None:
    from app.services.record_explanations.references import matching_references

    text = "frequency: as_needed; ref_low; occurred_on_approximate: true; route: oral"
    document = _snapshot(
        texts=(text,),
        kind=SourceKind.document,
        field_paths=("/text/0",),
    )
    unrelated_record = _snapshot(
        texts=(text,),
        record_type=RecordType.note,
        field_paths=("/body",),
    )
    regimen = _snapshot(
        texts=("frequency: as_needed",),
        kind=SourceKind.supplement,
        field_paths=("/frequency",),
    )

    assert matching_references([document], document.blocks) == ([], [])
    assert matching_references([unrelated_record], unrelated_record.blocks) == ([], [])
    terms, _ = matching_references([regimen], regimen.blocks)
    assert {term.reference_id for term in terms} == {
        "medication.scheduled_frequency",
        "medication.as_needed_frequency",
    }


def test_mixed_aliases_never_share_a_citation_for_absent_surface_text() -> None:
    from app.services.record_explanations.references import matching_references

    snapshot = _snapshot(
        texts=(
            'results: {"ref_low": 1}',
            'results: {"ref_high": 2}',
            'results: {"ref_low": 3}',
        ),
        kind=SourceKind.lab_panel,
        field_paths=("/results/0", "/results/1", "/results/2"),
    )

    terms, _ = matching_references([snapshot], snapshot.blocks)
    term = next(item for item in terms if item.reference_id == "lab.reference_range_fields")

    assert term.term == "ref_low"
    assert term.evidence_ids == [snapshot.blocks[0].id, snapshot.blocks[2].id]
    assert all(term.term in snapshot.blocks[index].text for index in (0, 2))


def test_citation_from_unselected_source_is_rejected() -> None:
    from app.services.record_explanations.generation import validate_draft

    snapshot = _snapshot()
    selected_block = snapshot.blocks[0]
    draft = ExplanationDraft(
        statements=[
            ExplanationStatement(
                section="summary",
                text="A point",
                evidence_ids=[snapshot.blocks[1].id],
            )
        ],
        terms=[],
    )

    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        validate_draft(draft, [snapshot], [selected_block], set())


def test_selected_evidence_must_be_the_actual_source_block() -> None:
    from app.services.record_explanations.generation import validate_draft

    snapshot = _snapshot()
    altered = snapshot.blocks[0].model_copy(update={"text": "frequency: daily"})

    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        validate_draft(ExplanationDraft(statements=[], terms=[]), [snapshot], [altered], set())


def test_term_requires_curated_alias_exact_occurrence_and_allowed_registry_id() -> None:
    from app.services.record_explanations.generation import validate_draft

    snapshot = _snapshot(
        texts=("frequency: as_needed",),
        kind=SourceKind.supplement,
        field_paths=("/frequency",),
    )
    block = snapshot.blocks[0]
    allowed = {"medication.as_needed_frequency"}

    valid = ExplanationDraft(
        statements=[],
        terms=[
            ExplainedTerm(
                term="as_needed",
                evidence_ids=[block.id],
                reference_id="medication.as_needed_frequency",
            )
        ],
    )
    assert validate_draft(valid, [snapshot], [block], allowed) == valid

    document = _snapshot(
        texts=("frequency: as_needed",),
        kind=SourceKind.document,
        field_paths=("/text/0",),
    )
    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        validate_draft(
            valid.model_copy(
                update={
                    "terms": [
                        valid.terms[0].model_copy(update={"evidence_ids": [document.blocks[0].id]})
                    ]
                }
            ),
            [document],
            document.blocks,
            allowed,
        )

    for term, reference_id in [
        ("needed", "medication.as_needed_frequency"),
        ("as_needed", "record.approximate_date"),
        ("PRN", "medication.as_needed_frequency"),
    ]:
        draft = ExplanationDraft(
            statements=[],
            terms=[
                ExplainedTerm(
                    term=term,
                    evidence_ids=[block.id],
                    reference_id=reference_id,
                )
            ],
        )
        with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
            validate_draft(draft, [snapshot], [block], allowed)


def test_validator_rechecks_section_counts_even_for_constructed_input() -> None:
    from app.services.record_explanations.generation import validate_draft

    snapshot = _snapshot(texts=("one",))
    statements = [
        ExplanationStatement(section="summary", text=f"Point {index}", evidence_ids=["id"])
        for index in range(4)
    ]
    unchecked = ExplanationDraft.model_construct(statements=statements, terms=[])

    with pytest.raises(ExplanationUnavailable, match="invalid_model_output"):
        validate_draft(unchecked, [snapshot], [snapshot.blocks[0]], set())


def test_selected_result_sources_copy_blocks_and_preserve_full_source_identity() -> None:
    from app.services.record_explanations.generation import prepare_result_sources

    coverage = SourceCoverage(
        scope="extracted_text",
        completeness="complete",
        method="pdf_text",
        pages_total=4,
        pages_read=4,
        warnings=["synthetic provenance"],
    )
    snapshot = _snapshot(coverage=coverage).model_copy(
        update={"canonical": {"selected": "visible", "unselected": "canonical sentinel"}}
    )
    original_dump = snapshot.model_dump()

    selected = prepare_result_sources([snapshot], [snapshot.blocks[1]])

    assert len(selected) == 1
    assert selected[0] is not snapshot
    assert selected[0].blocks == [snapshot.blocks[1]]
    assert selected[0].coverage == coverage.model_copy(
        update={"scope": "selected_passages", "completeness": "partial"}
    )
    assert selected[0].coverage.method == "pdf_text"
    assert selected[0].coverage.pages_total == 4
    assert selected[0].coverage.pages_read == 4
    assert selected[0].revision == "full-source-revision"
    assert selected[0].canonical == {}
    assert "canonical sentinel" not in selected[0].model_dump_json()
    assert snapshot.model_dump() == original_dump


def test_full_selection_keeps_truthful_partial_or_unknown_extraction_coverage() -> None:
    from app.services.record_explanations.generation import prepare_result_sources

    for completeness in ("partial", "unknown"):
        coverage = SourceCoverage(
            scope="extracted_text",
            completeness=completeness,
            method="legacy",
            pages_total=None,
            pages_read=None,
        )
        snapshot = _snapshot(texts=("all selected",), coverage=coverage)

        selected = prepare_result_sources([snapshot], snapshot.blocks)

        assert selected[0].coverage == coverage
        assert selected[0].coverage.completeness == completeness


def test_unselected_sources_are_absent_from_result_view() -> None:
    from app.services.record_explanations.generation import prepare_result_sources

    first = _snapshot()
    second = _snapshot(
        source_id=UUID("10000000-0000-0000-0000-000000000002"),
        texts=("unselected sentinel",),
    )

    selected = prepare_result_sources([first, second], [first.blocks[0]])

    assert [source.source for source in selected] == [first.source]
    assert all(
        "unselected sentinel" not in block.text for source in selected for block in source.blocks
    )


def test_basic_result_is_exact_selected_details_and_definitions_without_synthetic_summary() -> None:
    from app.services.record_explanations.generation import basic_result

    snapshot = _snapshot(
        texts=("frequency: as_needed", "unselected sentinel"),
        kind=SourceKind.supplement,
        field_paths=("/frequency", "/notes"),
    ).model_copy(update={"canonical": {"frequency": "as_needed", "body": "unselected sentinel"}})
    original_dump = snapshot.model_dump()
    now = datetime(2026, 9, 21, 12, tzinfo=UTC)

    result = basic_result([snapshot], [snapshot.blocks[0]], now=now)

    assert result.mode == "basic"
    assert result.generated_at == now
    assert result.statements == []
    assert result.sources[0].blocks == [snapshot.blocks[0]]
    assert result.sources[0].coverage.scope == "selected_passages"
    assert result.sources[0].coverage.completeness == "partial"
    assert [(term.term, term.reference_id) for term in result.terms] == [
        ("frequency", "medication.scheduled_frequency"),
        ("as_needed", "medication.as_needed_frequency"),
    ]
    assert [reference.id for reference in result.references] == [
        "medication.scheduled_frequency",
        "medication.as_needed_frequency",
    ]
    assert "nothing to worry about" not in result.model_dump_json().casefold()
    assert "unselected sentinel" not in result.model_dump_json()
    assert snapshot.model_dump() == original_dump


@pytest.mark.parametrize("mode", ["basic", "explanation"])
def test_partial_selection_omits_date_when_clearing_uncertainty(mode):
    from datetime import date

    from app.schemas.record_explanations import ExplanationResult
    from app.services.record_explanations.generation import basic_result, prepare_result_sources

    snapshot = _snapshot().model_copy(
        update={
            "occurred_on": date(2020, 1, 1),
            "canonical": {"occurred_on_approximate": True, "unselected": "private sentinel"},
        }
    )
    selected = prepare_result_sources([snapshot], [snapshot.blocks[1]])
    assert selected[0].occurred_on is None
    assert selected[0].canonical == {}
    full = prepare_result_sources([snapshot], snapshot.blocks)
    assert full[0].occurred_on == date(2020, 1, 1)
    assert full[0].canonical["occurred_on_approximate"] is True
    result = basic_result([snapshot], [snapshot.blocks[1]], now=datetime.now(UTC))
    if mode == "explanation":
        result = result.model_copy(update={"mode": mode})
    saved = ExplanationResult.model_validate_json(result.model_dump_json())
    assert saved.sources[0].occurred_on is None
    assert "private sentinel" not in saved.model_dump_json()
