"""Literal comparisons must remain bounded by identity, chronology and selected evidence."""

import importlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.record_explanations import (
    ExplanationCreate,
    ExplanationResult,
    SourceRef,
    SourceSnapshot,
)
from app.services.record_explanations.generation import basic_result
from app.services.record_explanations.sources import structured_snapshot
from tests.quota_cases import family_owner

FAMILY, MEMBER = uuid4(), uuid4()


def snapshot(source_kind="record", *, earlier=False, **fields):
    return structured_snapshot(
        source=SourceRef(kind=source_kind, id=uuid4()),
        family_id=FAMILY,
        member_id=MEMBER,
        title="Synthetic record",
        occurred_on=date(2020 if earlier else 2021, 1, 1),
        record_type="condition" if source_kind == "record" else None,
        canonical=fields,
    )


def compare(sources):
    package = importlib.import_module("app.services.record_explanations")
    assert importlib.util.find_spec(package.__name__ + ".comparison"), (
        "literal comparison is missing"
    )
    return importlib.import_module(package.__name__ + ".comparison").build_comparison(sources)


def pair(kind="record", **overrides):
    fields = {"title": "Condition X", "code_system": "icd10", "code": "X", "status": "active"}
    if kind == "supplement":
        fields = {"name": "Medicine X", "kind": "medication", "dose": 0, "dose_unit": "mg"}
    elif kind == "lab_panel":
        fields = {"results": [{"analyte": "zero", "value": 0, "unit": "mg/L"}]}
    elif kind == "document":
        fields = {"text": "Original literal text"}
    left = snapshot(kind, earlier=True, **fields)
    right = snapshot(kind, **(fields | overrides))
    return [right, left]


def replace_block_text(source, field_path, text):
    return source.model_copy(
        update={
            "blocks": [
                block.model_copy(update={"text": text}) if block.field_path == field_path else block
                for block in source.blocks
            ]
        }
    )


def test_numeric_json_representations_compare_as_the_same_typed_value():
    left = snapshot(earlier=True, title="Condition X", code_system="icd10", code="X", status=1.0)
    right = snapshot(title="Condition X", code_system="icd10", code="X", status=1)
    item = next(i for i in compare([right, left]).items if i.label == "Status")
    assert item.status == "same"


def test_structured_evidence_allows_json_whitespace_but_must_match_canonical_value():
    left = snapshot(earlier=True, title="Condition X", code_system="icd10", code="X", status=1)
    right = snapshot(title="Condition X", code_system="icd10", code="X", status=2)
    sources = [right, left]
    sources[0] = replace_block_text(sources[0], "/status", "status: 2 \n")
    sources[1] = replace_block_text(sources[1], "/status", "status: 1 \t")
    item = next(i for i in compare(sources).items if i.label == "Status")
    assert item.status == "changed"

    sources[0] = replace_block_text(sources[0], "/status", "status: 3")
    item = next(i for i in compare(sources).items if i.label == "Status")
    assert item.status == "cannot_compare"
    assert item.reason == "not_recorded_in_selection"


def test_shared_comparison_conformance_vectors_match_backend_builder():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "record_comparison_conformance_v1.json").read_text()
    )
    assert fixture["schema_version"] == 1
    for case in fixture["cases"]:
        sources = [SourceSnapshot.model_validate(source) for source in case["sources"]]
        assert compare(sources).model_dump(mode="json") == case["expected"], case["name"]


@pytest.mark.parametrize(
    "kind,changes,label",
    [
        ("record", {"status": "resolved"}, "Status"),
        ("supplement", {"dose": 2}, "Dose"),
        ("lab_panel", {"results": [{"analyte": "zero", "value": 2, "unit": "mg/L"}]}, "zero"),
        ("document", {"text": "Changed literal text"}, "Selected text"),
    ],
)
def test_changed_rows_cite_earlier_left_primary_right(kind, changes, label):
    sources = pair(kind, **changes)
    comparison = compare(sources)
    assert comparison.method == "literal_fields_v1"
    item = next(i for i in comparison.items if i.label == label)
    assert item.status == "changed"
    assert set(item.left_evidence_ids) <= {b.id for b in sources[1].blocks}
    assert set(item.right_evidence_ids) <= {b.id for b in sources[0].blocks}
    assert item.left_evidence_ids and item.right_evidence_ids
    if kind == "document":
        assert item.reason == "text_only"


@pytest.mark.parametrize(
    "occurred,reason",
    [
        (None, "chronology_unknown"),
        (date(2020, 1, 1), "chronology_equal"),
        (date(2019, 1, 1), "chronology_reversed"),
    ],
)
def test_unknown_equal_reversed_dates_never_claim_longitudinal_change(occurred, reason):
    sources = pair(status="resolved")
    sources[0] = sources[0].model_copy(update={"occurred_on": occurred})
    items = compare(sources).items
    assert items and all(i.status == "cannot_compare" and i.reason == reason for i in items)


@pytest.mark.parametrize(
    "kind,changes",
    [("record", {"code": "unrelated"}), ("supplement", {"name": "Unrelated medicine"})],
)
def test_coincident_fields_do_not_match_unrelated_clinical_identity(kind, changes):
    items = compare(pair(kind, **changes)).items
    assert items and all(i.status == "cannot_compare" for i in items)
    assert all(i.reason == "identity_not_established" for i in items)


def test_reordered_labs_match_exact_analyte_not_row_offset_and_ignore_row_id():
    sources = pair(
        "lab_panel",
        results=[
            {"analyte": "other", "value": 5, "unit": "mg/L"},
            {"id": str(uuid4()), "analyte": "zero", "value": 0, "unit": "mg/L"},
        ],
    )
    items = compare(sources).items
    zero = next(i for i in items if i.label == "zero")
    assert zero.status == "same"
    assert zero.right_evidence_ids == [sources[0].blocks[1].id]
    assert next(i for i in items if i.label == "other").reason == "not_recorded_in_selection"


@pytest.mark.parametrize(
    "results,reason",
    [
        ([{"analyte": "zero", "value": 0, "unit": "mmol/L"}], "incompatible_units"),
        ([{"analyte": "zero", "value": None, "unit": "mg/L"}], "not_recorded_in_selection"),
        ([{"analyte": "zero", "value": 0, "unit": "mg/L"}] * 2, "ambiguous_match"),
        ([{"analyte": "ZERO", "value": 0, "unit": "mg/L"}], "not_recorded_in_selection"),
    ],
)
def test_labs_fail_closed_on_unit_null_ambiguous_or_different_identity(results, reason):
    assert all(
        i.status == "cannot_compare" and i.reason == reason
        for i in compare(pair("lab_panel", results=results)).items
    )


def test_partial_selected_and_approximate_sources_disclose_limits():
    sources = pair(status="resolved")
    selected = basic_result(
        sources, [sources[0].blocks[-1], sources[1].blocks[-1]], now=datetime.now(UTC)
    )
    assert all(
        i.reason == "chronology_unknown" and i.status == "cannot_compare"
        for i in compare(selected.sources).items
    )
    assert all(
        s.coverage.scope == "selected_passages" and s.occurred_on is None for s in selected.sources
    )
    assert all(
        i.reason == "chronology_unknown" for i in compare(pair(occurred_on_approximate=True)).items
    )


def test_comparison_contract_defaults_and_request_constraints():
    sources = pair()
    req = ExplanationCreate(source=sources[0].source)
    assert getattr(req, "comparison", None) is False
    for changes in [{}, {"mode": "basic"}, {"related_sources": [sources[1].source]}]:
        with pytest.raises(ValidationError):
            ExplanationCreate(source=sources[0].source, comparison=True, **changes)
    result = basic_result(sources, [b for s in sources for b in s.blocks], now=datetime.now(UTC))
    assert getattr(result, "comparison", "missing") is None
    assert getattr(result, "saved_question_indices", None) == []


def test_result_rejects_swapped_forged_and_nonmember_comparison_evidence():
    sources = pair(status="resolved")
    result = basic_result(sources, [b for s in sources for b in s.blocks], now=datetime.now(UTC))
    value = result.model_dump()
    value["comparison"] = compare(sources).model_dump()
    assert ExplanationResult.model_validate(value).comparison is not None
    for ids in [["forged"], value["comparison"]["items"][0]["right_evidence_ids"]]:
        forged = {
            **value,
            "comparison": {
                **value["comparison"],
                "items": [{**value["comparison"]["items"][0], "left_evidence_ids": ids}],
            },
        }
        with pytest.raises(ValidationError):
            ExplanationResult.model_validate(forged)
    value["sources"][1]["member_id"] = uuid4()
    with pytest.raises(ValidationError):
        ExplanationResult.model_validate(value)


async def test_comparison_api_is_separate_basic_identity_with_no_job_or_model(client, monkeypatch):
    from app.services.record_explanations import generation
    from tests.test_record_explanation_lifecycle import _setup
    from tests.test_record_explanation_sources import _create
    from tests.test_scaling_backup import _auth

    async def forbidden(*args, **kwargs):
        pytest.fail("comparison must not call model/capability")

    monkeypatch.setattr(generation, "post_json", forbidden)
    ctx, uid, ref = await _setup(client)
    earlier = await _create(client, ctx[:3], occurred_on="2019-01-01")
    payload = {
        "source": ref.model_dump(mode="json"),
        "related_sources": [{"kind": "record", "id": earlier["id"]}],
        "mode": "basic",
    }
    url, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    ordinary = await client.post(url, json=payload, headers=headers)
    response = await client.post(url, json={**payload, "comparison": True}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["id"] != ordinary.json()["id"]
    assert response.json()["result"]["comparison"]["method"] == "literal_fields_v1"
    preview = (await client.get(f"{url}/sources/record/{ref.id}", headers=headers)).json()
    assert preview["latest_result_id"] == ordinary.json()["id"]
    assert preview["latest_comparison_result_id"] == response.json()["id"]
    blocks = ordinary.json()["result"]["sources"][0]["blocks"]
    invalid = await client.post(
        url, json={**payload, "comparison": True, "block_ids": [blocks[0]["id"]]}, headers=headers
    )
    assert invalid.status_code == 422


async def test_comparison_portable_roundtrip_remaps_both_sides_and_rejects_forgery(client):
    import copy
    from uuid import UUID

    from sqlalchemy import select

    import app.db as db
    from app.export.portable import import_portable_archive
    from app.export.record_explanations import parse_envelopes
    from app.models.record_explanation import RecordExplanation
    from app.security.principal import Principal
    from app.tasks import InlineDispatcher
    from tests.test_record_explanation_lifecycle import _setup
    from tests.test_record_explanation_portability import _archive, _dataset
    from tests.test_record_explanation_sources import _create
    from tests.test_scaling_backup import _auth, _ctx

    ctx, uid, ref = await _setup(client)
    earlier = await _create(
        client, ctx[:3], occurred_on="2019-01-01", occurred_on_approximate=False
    )
    url, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    response = await client.post(
        url,
        headers=headers,
        json={
            "source": ref.model_dump(mode="json"),
            "related_sources": [{"kind": "record", "id": earlier["id"]}],
            "mode": "basic",
            "comparison": True,
        },
    )
    assert response.status_code == 200
    target = await _ctx(client, f"compare-import-{uuid4()}@example.com")
    principal = Principal.worker("comparison-portability")
    async with db.SessionLocal() as session:
        # A patient export (target policy): a worker principal has no archive actor.
        archive = await _archive(session, ctx[1], Principal.user(str(uid)))
        exported = _dataset(archive)
        corrupt = copy.deepcopy(exported)
        corrupt[0]["result"]["comparison"]["items"][0]["left_evidence_ids"] = ["forged"]
        with pytest.raises(ValueError):
            parse_envelopes(corrupt)
        await import_portable_archive(
            session,
            UUID(target[1]),
            archive,
            principal,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target[1])),
        )
        await session.commit()
        row = await session.scalar(
            select(RecordExplanation).where(RecordExplanation.family_id == UUID(target[1]))
        )
        id = row.id
    imported = await client.get(
        f"/families/{target[1]}/record-explanations/{id}", headers=_auth(target[0])
    )
    assert imported.status_code == 200
    result = imported.json()["result"]
    assert result["historical"]
    for item in result["comparison"]["items"]:
        assert set(item["left_evidence_ids"]) <= {b["id"] for b in result["sources"][1]["blocks"]}
        assert set(item["right_evidence_ids"]) <= {b["id"] for b in result["sources"][0]["blocks"]}


def test_false_and_zero_are_distinct_literal_values():
    sources = pair(status=0)
    sources[1] = snapshot(
        earlier=True, title="Condition X", code_system="icd10", code="X", status=False
    )
    item = next(i for i in compare(sources).items if i.label == "Status")
    assert item.status == "changed"


@pytest.mark.parametrize(
    "field,value",
    [("label", "Uncited clinical claim"), ("status", "same"), ("reason", "text_only")],
)
def test_comparison_rejects_forged_claim_with_valid_sided_citations(field, value):
    sources = pair(status="resolved")
    result = basic_result(sources, [b for s in sources for b in s.blocks], now=datetime.now(UTC))
    payload = result.model_dump()
    payload["comparison"] = compare(sources).model_dump()
    row = next(i for i in payload["comparison"]["items"] if i["label"] == "Status")
    row[field] = value
    with pytest.raises(ValidationError):
        ExplanationResult.model_validate(payload)


@pytest.mark.parametrize("kind,field", [("document", "document_type"), ("lab_panel", "panel_type")])
def test_different_recorded_source_types_are_not_comparable(kind, field):
    items = compare(pair(kind, **{field: "different recorded type"})).items
    assert all(
        item.status == "cannot_compare" and item.reason == "incompatible_sources" for item in items
    )


def test_shipped_viewer_comparison_fixture_matches_portable_contract():
    from app.export.record_explanations import parse_envelopes

    fixtures = Path(__file__).parents[1] / "viewer" / "fixtures"
    rows = parse_envelopes(json.loads((fixtures / "record_explanations.json").read_text()))
    comparison = next(row for row in rows if row.result.comparison is not None)
    assert [
        (item.label, item.status, item.reason) for item in comparison.result.comparison.items
    ] == [
        ("hdl", "same", None),
        ("ldl", "cannot_compare", "not_recorded_in_selection"),
        ("total_cholesterol", "changed", None),
    ]
    panels = {
        panel["id"]: panel for panel in json.loads((fixtures / "lab_panels.json").read_text())
    }
    for source in comparison.result.sources:
        panel = panels[str(source.source.id)]
        assert source.canonical["results"] == panel["results"]
        assert source.occurred_on.isoformat() == panel["collected_on"]
    assert any(row.result.saved_question_indices for row in rows)


def test_precision_metadata_is_not_a_comparison_row():
    """Date precision/year are metadata, never a patient comparison row."""
    fields = {
        "title": "Condition X",
        "code_system": "icd10",
        "code": "X",
        "status": "active",
        "date_precision": "day",
        "occurred_year": None,
    }
    left = snapshot(earlier=True, **fields)
    right = snapshot(**(fields | {"status": "resolved"}))
    items = compare([right, left]).items
    assert {item.label for item in items} == {"Title", "Status"}
    assert next(item for item in items if item.label == "Status").status == "changed"


@pytest.mark.parametrize(
    "precision,year,approximate",
    [("year", 2015, False), ("year", 2015, True), ("unknown", None, False)],
)
def test_partial_record_dates_cannot_claim_exact_day_chronology(precision, year, approximate):
    fields = {
        "title": "Condition X",
        "date_precision": precision,
        "occurred_year": year,
        "occurred_on_approximate": approximate,
    }
    sources = [
        snapshot(**fields).model_copy(update={"occurred_on": None}),
        snapshot(earlier=True, **fields).model_copy(update={"occurred_on": None}),
    ]
    items = compare(sources).items
    assert len(items) == 1
    assert items[0].label == "Selected records"
    assert items[0].status == "cannot_compare"
    assert items[0].reason == "chronology_unknown"
