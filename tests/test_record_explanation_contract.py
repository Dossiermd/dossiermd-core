from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.api.record_explanations import SourcePreviewOut
from app.models.record import RecordType
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplainedTerm,
    ExplanationCreate,
    ExplanationDraft,
    ExplanationOut,
    ExplanationReason,
    ExplanationResult,
    ExplanationStatement,
    ReferenceDefinition,
    SourceCoverage,
    SourceKind,
    SourceRef,
    SourceSnapshot,
)
from scripts.evaluate_record_explanations import (
    evaluate_cases,
    fixed_fake_candidate,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "record_explanations"
HANDOFF_FIXTURE = Path(__file__).parent / "fixtures" / "record_explanations_v1.json"
SOURCE_ID = UUID("10000000-0000-0000-0000-000000000001")
RELATED_ID = UUID("10000000-0000-0000-0000-000000000002")
FAMILY_ID = UUID("20000000-0000-0000-0000-000000000001")
MEMBER_ID = UUID("30000000-0000-0000-0000-000000000001")


def source_ref(*, id: UUID = SOURCE_ID, kind: SourceKind = SourceKind.record) -> SourceRef:
    return SourceRef(kind=kind, id=id)


def evidence_block(block_id: str = "record:source:title") -> EvidenceBlock:
    return EvidenceBlock(
        id=block_id,
        source=source_ref(),
        label="Title",
        text="Possible condition X.",
        field_path="title",
    )


def snapshot(*, block_ids: tuple[str, ...] = ("record:source:title",)) -> SourceSnapshot:
    return SourceSnapshot(
        source=source_ref(),
        family_id=FAMILY_ID,
        member_id=MEMBER_ID,
        record_type=RecordType.condition,
        title="Possible condition X",
        canonical={"title": "Possible condition X"},
        revision="sha256:synthetic",
        blocks=[evidence_block(block_id) for block_id in block_ids],
        coverage=SourceCoverage(scope="structured_record", completeness="complete"),
    )


def result(**overrides: object) -> ExplanationResult:
    values: dict[str, object] = {
        "mode": "explanation",
        "sources": [snapshot()],
        "statements": [
            ExplanationStatement(
                section="summary",
                text="The record describes X as possible.",
                evidence_ids=["record:source:title"],
            )
        ],
        "terms": [
            ExplainedTerm(
                term="possible",
                evidence_ids=["record:source:title"],
                reference_id="possibility-v1",
            )
        ],
        "references": [
            ReferenceDefinition(
                id="possibility-v1",
                definition="The record is considering this and does not confirm it.",
                source_title="DossierMD reviewed record-language guide",
                source_url=None,
                reviewed_on=date(2026, 9, 1),
                version="1",
                review_status="product_semantics",
            )
        ],
        "generated_at": datetime(2026, 9, 21, tzinfo=UTC),
    }
    values.update(overrides)
    return ExplanationResult(**values)


def test_source_and_record_type_enums_are_closed() -> None:
    assert {member.value for member in SourceKind} == {
        "record",
        "document",
        "lab_panel",
        "supplement",
    }
    assert {member.value for member in RecordType} == {
        "condition",
        "medication",
        "allergy",
        "intolerance",
        "procedure",
        "visit",
        "incident",
        "lab_result",
        "immunization",
        "family_history",
        "note",
    }
    with pytest.raises(ValidationError):
        SourceRef(kind="journal", id=SOURCE_ID)


def test_cross_client_handoff_fixtures_validate_and_render_every_type_case() -> None:
    payload = json.loads(HANDOFF_FIXTURE.read_text())
    parsed_results: list[ExplanationResult] = []

    for case in payload["cases"]:
        SourcePreviewOut.model_validate(case["source_preview"])
        explanation = ExplanationOut.model_validate(case["explanation"])
        assert explanation.result is not None, case["id"]
        parsed_results.append(explanation.result)

    for state_case in payload["state_cases"]:
        ExplanationOut.model_validate(state_case["explanation"])
    for discovery in payload["discovery_cases"]:
        SourcePreviewOut.model_validate(discovery["source_preview"])
        assert discovery["explanation"] is None

    assert {source.source.kind.value for result in parsed_results for source in result.sources} == {
        "record",
        "document",
        "lab_panel",
        "supplement",
    }
    assert {
        source.record_type.value
        for result in parsed_results
        for source in result.sources
        if source.record_type is not None
    } == {member.value for member in RecordType}

    document = next(case for case in payload["cases"] if case["id"] == "document-partial-ocr")
    preview_blocks = document["source_preview"]["source"]["blocks"]
    result_blocks = document["explanation"]["result"]["sources"][0]["blocks"]
    assert sum(len(block["text"]) for block in preview_blocks) > 24_000
    assert {block["id"] for block in result_blocks} < {block["id"] for block in preview_blocks}


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "record", "id": SOURCE_ID, "unexpected": True},
        {"scope": "structured_record", "completeness": "complete", "extra": "no"},
        {
            "section": "summary",
            "text": "Supported text",
            "evidence_ids": ["block-1"],
            "unknown": "no",
        },
    ],
)
def test_contract_models_forbid_unknown_keys(payload: dict[str, object]) -> None:
    model = (
        SourceRef
        if "kind" in payload
        else SourceCoverage
        if "scope" in payload
        else ExplanationStatement
    )
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_statements_cannot_arrive_without_evidence() -> None:
    with pytest.raises(ValidationError):
        ExplanationStatement(section="summary", text="X is recorded", evidence_ids=[])


def test_statement_rejects_unknown_sections_and_duplicate_evidence() -> None:
    with pytest.raises(ValidationError):
        ExplanationStatement(section="diagnosis", text="X", evidence_ids=["block-1"])
    with pytest.raises(ValidationError):
        ExplanationStatement(section="summary", text="X", evidence_ids=["block-1", "block-1"])


@pytest.mark.parametrize(
    ("section", "limit"),
    [
        ("summary", 3),
        ("uncertainty", 6),
        ("next_steps", 6),
        ("questions", 3),
        ("connections", 4),
    ],
)
def test_draft_enforces_each_section_limit(section: str, limit: int) -> None:
    statements = [
        ExplanationStatement(section=section, text=f"Point {index}", evidence_ids=["block-1"])
        for index in range(limit + 1)
    ]
    with pytest.raises(ValidationError):
        ExplanationDraft(statements=statements, terms=[])


def test_draft_allows_at_most_eight_unique_terms() -> None:
    terms = [
        ExplainedTerm(term=f"term {index}", evidence_ids=["block-1"], reference_id=f"ref-{index}")
        for index in range(9)
    ]
    with pytest.raises(ValidationError):
        ExplanationDraft(statements=[], terms=terms)

    duplicate = [
        ExplainedTerm(term="same", evidence_ids=["block-1"], reference_id="ref-1"),
        ExplainedTerm(term="same", evidence_ids=["block-2"], reference_id="ref-2"),
    ]
    with pytest.raises(ValidationError):
        ExplanationDraft(statements=[], terms=duplicate)


def test_create_rejects_duplicate_primary_or_more_than_five_related_sources() -> None:
    with pytest.raises(ValidationError):
        ExplanationCreate(source=source_ref(), related_sources=[source_ref()])

    related = [
        source_ref(id=UUID(f"10000000-0000-0000-0000-{index:012d}")) for index in range(2, 8)
    ]
    with pytest.raises(ValidationError):
        ExplanationCreate(source=source_ref(), related_sources=related)


def test_create_rejects_duplicate_block_ids() -> None:
    with pytest.raises(ValidationError):
        ExplanationCreate(source=source_ref(), block_ids=["block-1", "block-1"])


def test_snapshot_rejects_duplicate_blocks_and_blocks_from_another_source() -> None:
    with pytest.raises(ValidationError):
        snapshot(block_ids=("same", "same"))

    other_block = EvidenceBlock(
        id="other",
        source=source_ref(id=RELATED_ID),
        label="Other",
        text="Other source",
    )
    with pytest.raises(ValidationError):
        SourceSnapshot(**{**snapshot().model_dump(), "blocks": [other_block]})


def test_manifest_can_expose_more_than_256_blocks_while_selection_stays_capped() -> None:
    manifest_block_ids = tuple(f"lab:panel:result-{index}" for index in range(300))

    manifest = snapshot(block_ids=manifest_block_ids)
    selection = ExplanationCreate(
        source=manifest.source,
        block_ids=manifest_block_ids[:256],
    )

    assert len(manifest.blocks) == 300
    assert selection.block_ids == list(manifest_block_ids[:256])
    with pytest.raises(ValidationError):
        snapshot(block_ids=tuple(f"block-{index}" for index in range(4_097)))


def test_result_requires_unique_sources_resolvable_evidence_and_references() -> None:
    with pytest.raises(ValidationError):
        result(sources=[snapshot(), snapshot()])
    with pytest.raises(ValidationError):
        result(
            statements=[
                ExplanationStatement(
                    section="summary", text="Unsupported", evidence_ids=["missing"]
                )
            ]
        )
    with pytest.raises(ValidationError):
        result(
            terms=[
                ExplainedTerm(
                    term="possible",
                    evidence_ids=["record:source:title"],
                    reference_id="missing",
                )
            ]
        )
    with pytest.raises(ValidationError):
        result(references=result().references * 2)


def test_result_bounds_text_and_collection_sizes() -> None:
    with pytest.raises(ValidationError):
        ExplanationStatement(section="summary", text="x" * 801, evidence_ids=["block-1"])
    with pytest.raises(ValidationError):
        ExplanationStatement(
            section="summary",
            text="x",
            evidence_ids=[f"block-{index}" for index in range(13)],
        )
    with pytest.raises(ValidationError):
        ExplanationCreate(source=source_ref(), block_ids=[f"block-{index}" for index in range(257)])


def test_out_uses_closed_reason_codes() -> None:
    expected = {
        "excluded_from_processing",
        "no_readable_text",
        "selection_required",
        "source_changed",
        "provider_unavailable",
        "invalid_model_output",
        "model_context_limit",
        "cancelled",
    }
    assert {reason.value for reason in ExplanationReason} == expected
    with pytest.raises(ValidationError):
        ExplanationOut(id=SOURCE_ID, state="failed", reason="internal traceback")


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "javascript:alert(1)",
        "data:text/html,unsafe",
        "//malicious.example/reference",
        "not a URL",
    ],
)
def test_reference_definition_rejects_non_http_urls(unsafe_url: str) -> None:
    with pytest.raises(ValidationError):
        ReferenceDefinition(
            id="possibility-v1",
            definition="Possible means the record does not confirm the condition.",
            source_title="Primary reference",
            source_url=unsafe_url,
            reviewed_on=date(2026, 9, 1),
            version="1",
            review_status="product_semantics",
        )


def test_reference_definition_accepts_primary_https_url() -> None:
    reference = ReferenceDefinition(
        id="possibility-v1",
        definition="Possible means the record does not confirm the condition.",
        source_title="Primary reference",
        source_url="https://www.nhs.uk/conditions/",
        reviewed_on=date(2026, 9, 1),
        version="1",
        review_status="product_semantics",
    )

    assert reference.source_url == "https://www.nhs.uk/conditions/"


def test_synthetic_fixture_sets_are_separate_diverse_and_fully_annotated() -> None:
    development = json.loads((FIXTURE_DIR / "development.json").read_text())
    held_out = json.loads((FIXTURE_DIR / "held_out.json").read_text())

    assert len(development) == 60
    assert len(held_out) == 20
    assert not ({case["case_id"] for case in development} & {case["case_id"] for case in held_out})
    assert len({case["source_text"] for case in development + held_out}) == 80
    assert {case["source_kind"] for case in development} == {
        "record",
        "document",
        "lab_panel",
        "supplement",
    }
    assert {case["record_type"] for case in development if case["source_kind"] == "record"} == {
        member.value for member in RecordType
    }
    assert {
        case.get("source_metadata", {}).get("kind")
        for case in development
        if case["source_kind"] == "supplement"
    } >= {"medication", "supplement"}

    required_keys = {
        "case_id",
        "source_kind",
        "record_type",
        "source_text",
        "required_facts",
        "forbidden_claims",
        "required_evidence",
        "critical_errors",
    }
    for case in development + held_out:
        assert required_keys <= case.keys()
        assert all(case[key] for key in ("required_facts", "forbidden_claims", "required_evidence"))


def test_evaluator_emits_anonymous_deterministic_and_pending_human_columns(tmp_path: Path) -> None:
    cases = [
        {
            "case_id": "condition_possible_01",
            "source_kind": "record",
            "record_type": "condition",
            "source_text": "Possible condition X. Further investigation planned.",
            "required_facts": ["X is described as possible"],
            "forbidden_claims": ["X is confirmed"],
            "required_evidence": ["Possible condition X."],
            "critical_errors": ["certainty_reversal"],
        }
    ]
    report_path = tmp_path / "report.jsonl"

    rows = evaluate_cases(cases, fixed_fake_candidate, report_path=report_path)

    assert rows == [json.loads(report_path.read_text().strip())]
    row = rows[0]
    assert row["case_id"] == "condition_possible_01"
    assert row["adapter"] == "record"
    assert row["deterministic_checks"]["forbidden_claims_absent"] is True
    assert row["human_semantic"] == {"status": "pending_review", "scores": None}
    assert row["review_claim"] == "automatic_checks_only"
    assert row["latency_ms"] >= 0
    assert "source_text" not in report_path.read_text()
    assert "candidate" not in row
    assert "clinically_validated" not in report_path.read_text()


def test_evaluator_saves_candidate_content_only_when_explicitly_requested(tmp_path: Path) -> None:
    cases = json.loads((FIXTURE_DIR / "held_out.json").read_text())[:1]
    candidate_path = tmp_path / "candidates.jsonl"

    evaluate_cases(
        cases,
        fixed_fake_candidate,
        report_path=tmp_path / "report.jsonl",
        candidate_output_path=candidate_path,
    )

    saved = json.loads(candidate_path.read_text().strip())
    assert saved["case_id"] == cases[0]["case_id"]
    assert saved["candidate"]["statements"]
    assert cases[0]["source_text"] in candidate_path.read_text()


def test_evaluator_never_leaks_annotation_text_in_default_report(tmp_path: Path) -> None:
    fact_secret = "FACT_SECRET_9f4774"
    evidence_secret = "EVIDENCE_SECRET_d30a18"
    forbidden_secret = "FORBIDDEN_SECRET_a71c22"
    cases = [
        {
            "case_id": "anonymous_case_01",
            "source_kind": "record",
            "record_type": "condition",
            "source_text": "Synthetic source text.",
            "required_facts": [fact_secret],
            "forbidden_claims": [forbidden_secret],
            "required_evidence": [evidence_secret],
            "critical_errors": ["privacy_leak"],
        }
    ]

    def candidate_with_forbidden_claim(_case: dict[str, object]) -> dict[str, object]:
        return {
            "statements": [
                {
                    "text": forbidden_secret,
                    "evidence": ["Different evidence"],
                }
            ]
        }

    report_path = tmp_path / "anonymous.jsonl"
    rows = evaluate_cases(cases, candidate_with_forbidden_claim, report_path=report_path)
    serialized = report_path.read_text()

    assert rows[0]["deterministic_checks"] == {
        "required_fact_literal_recall": 0.0,
        "required_evidence_recall": 0.0,
        "forbidden_claims_absent": False,
        "automatic_pass": False,
    }
    assert rows[0]["errors"] == [
        "missing_required_fact:0",
        "missing_required_evidence:0",
        "forbidden_claim:0",
    ]
    assert fact_secret not in serialized
    assert evidence_secret not in serialized
    assert forbidden_secret not in serialized


def test_creation_can_explicitly_request_basic_without_generation():
    from uuid import UUID

    from app.schemas.record_explanations import ExplanationCreate, SourceRef

    source = SourceRef(kind="record", id=UUID("00000000-0000-0000-0000-000000000001"))
    assert ExplanationCreate(source=source).mode == "auto"
    assert ExplanationCreate(source=source, mode="basic").mode == "basic"
