"""Independent curated mapping vectors and staged terminology evidence regressions."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from app.models.medical_code import MedicalCode
from app.services import condition_catalog, intake_catalog
from app.services.condition_catalog import CONCEPTS, catalog_payload, search_concepts

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "condition_catalog_vectors.json").read_text())
MI_LABELS = [
    "Myocardial infarction",
    "Acute myocardial infarction",
    "Previous myocardial infarction",
]


@pytest.fixture
def unimported_session():
    session = AsyncMock()
    session.execute.return_value = MagicMock()
    session.execute.return_value.all.return_value = []
    return session


@pytest.mark.parametrize("expected", VECTORS["vectors"], ids=lambda row: row["label"])
def test_every_curated_mapping(expected):
    matches = [row for row in CONCEPTS if row["label"] == expected["label"]]
    assert matches == [expected]


def test_curated_set_is_complete_and_codes_do_not_collide():
    expected = VECTORS["vectors"]
    assert len(expected) == 44
    assert sorted(CONCEPTS, key=lambda row: row["label"]) == sorted(
        expected, key=lambda row: row["label"]
    )
    assert len(CONCEPTS) == 44
    assert len({row["label"] for row in CONCEPTS}) == 44
    for system in ("icd10", "snomed", "loinc"):
        codes = [row[system] for row in CONCEPTS if row[system]]
        assert len(codes) == len(set(codes)), system
    assert all(row["loinc"] == "" for row in CONCEPTS)
    assert catalog_payload() == {"concepts": CONCEPTS}


def test_tree_nut_is_other_foods_while_milk_and_peanut_keep_their_codes():
    codes = {row["label"]: (row["icd10"], row["snomed"]) for row in CONCEPTS}
    assert codes["Tree nut allergy"] == ("Z91.018", "")
    assert codes["Milk allergy"] == ("Z91.011", "")
    assert codes["Peanut allergy"] == ("Z91.010", "91935009")


def test_mapping_provenance_covers_every_nonempty_code():
    reference_bytes = (FIXTURES / "condition_catalog_reference.json").read_bytes()
    assert hashlib.sha256(reference_bytes).hexdigest() == VECTORS["reference_sha256"]
    reference = json.loads(reference_bytes)
    assert VECTORS["status"] == reference["status"] == "reviewed_staged_extracts"
    assert VECTORS["icd10_release"] == reference["icd10_release"] == "FY2027"
    assert (
        VECTORS["icd10_source_url"]
        == reference["icd10_source_url"]
        == ("https://www.cms.gov/files/zip/2027-code-descriptions-tabular-order.zip")
    )
    assert (
        VECTORS["icd10_source_sha256"]
        == reference["icd10_source_sha256"]
        == ("91c6c9d1117764ce72375a0f3a5493b1725dafbc1ab283b55799076c9e194965")
    )
    labels = {row["label"] for row in VECTORS["vectors"]}
    assert set(reference["mappings"]) == set(VECTORS["provenance"]) == labels
    for row in VECTORS["vectors"]:
        assert set(row) == {"label", "category", "icd10", "snomed", "loinc"}
        for system in ("icd10", "snomed", "loinc"):
            assert VECTORS["provenance"][row["label"]][system]
            if row[system]:
                evidence = reference["mappings"][row["label"]][system]
                assert evidence["code"] == row[system]
                assert evidence["decision"] == "retained"
                assert evidence["description"] and evidence["locator"]
                assert evidence["source_url"] and evidence["evidence_kind"]
                assert evidence["reviewed_on"] == "2026-10-19"
                assert evidence["rationale"]
                if system == "icd10":
                    extract = reference["icd10_extracts"][row[system]]
                    assert evidence["description"] == extract["description"]
                    assert evidence["source_url"] == reference["icd10_source_url"]
                else:
                    capture = reference["snomed_captures"][row[system]]
                    assert capture["http_status"] == 200
                    assert capture["inactive"] is False
                    assert evidence["description"] == capture["display"]
                    assert evidence["source_url"] == capture["lookup_url"]
                    assert evidence["concept_uri"] == capture["source_uri"]
            else:
                assert VECTORS["provenance"][row["label"]][system].startswith("Empty:")


def test_cms_extract_includes_category_entries_and_reviewed_candidate_lines():
    reference = json.loads((FIXTURES / "condition_catalog_reference.json").read_bytes())
    source = reference["sources"]["cms"]
    assert source["sha256"] == reference["icd10_source_sha256"]
    assert source["edition"] == "FY2027 ICD-10-CM"
    assert source["captured_on"] == "2026-10-19"
    for code, extract in reference["icd10_extracts"].items():
        line = extract["line"]
        assert int(line[:5]) == extract["line_number"]
        assert line[6:13].strip() == code.replace(".", "")
        assert (line[14] == "1") is extract["billable"]
        assert line[77:] == extract["description"]
    for code in ("E11", "J45", "Z91.011", "Z91.012"):
        assert reference["icd10_extracts"][code]["billable"] is False
    assert reference["icd10_extracts"]["I63"]["description"] == "Cerebral infarction"
    assert reference["icd10_extracts"]["C18"]["description"] == "Malignant neoplasm of colon"
    assert reference["icd10_extracts"]["M81"]["description"] == (
        "Osteoporosis without current pathological fracture"
    )


def test_snomed_extract_keeps_every_capture_digest_and_explicit_status():
    reference = json.loads((FIXTURES / "condition_catalog_reference.json").read_bytes())
    source = reference["sources"]["snomed"]
    assert source["source_url"] == "https://tx.fhir.org/r4"
    assert source["edition"] == "SNOMED CT International Edition"
    assert source["version"] == "http://snomed.info/sct/900000000000207008/version/20250201"
    assert source["captured_on"] == "2026-10-19"
    assert re.fullmatch(r"[0-9a-f]{64}", source["manifest_sha256"])
    captures = reference["snomed_captures"]
    gps = json.loads((FIXTURES / "snomed_gps_evidence.json").read_text())["concepts"]
    assert len(captures) == source["capture_count"] == 35
    candidates = {
        evidence.get("candidate_code", evidence["code"])
        for mappings in reference["mappings"].values()
        if (evidence := mappings.get("snomed"))
    }
    assert set(captures) == (candidates - {"22298006", ""}) | {"197507"}
    for code, capture in captures.items():
        assert re.fullmatch(r"[0-9a-f]{64}", capture["sha256"])
        assert capture["source_uri"] == f"http://snomed.info/id/{code}"
        assert capture["lookup_url"] == (
            f"https://tx.fhir.org/r4/CodeSystem/$lookup?system=http://snomed.info/sct&code={code}"
        )
        assert capture["captured_at"].startswith("2026-10-19T")
        if capture["http_status"] == 200:
            assert capture["display"] == gps[code]
            assert capture["display_source"] == f"snomed_gps_evidence.json#/concepts/{code}"
            assert isinstance(capture["inactive"], bool) and capture["inactive_locator"]
        else:
            assert capture["http_status"] == 404
            assert capture["outcome"] and capture["outcome_locator"]
    assert not any(item.get("inactive") for item in captures.values())
    assert {code for code, item in captures.items() if item["http_status"] == 404} == {
        "197507",
        "300909009",
    }


def test_every_bundled_snomed_code_is_in_the_global_patient_set():
    # The bundled codes ride SNOMED International's CC BY-ND 4.0 Global Patient Set grant
    # (NOTICE), so a code outside it cannot ship. The evidence file records each code's GPS
    # display, read from the HL7 snomed-intl-gps value set.
    evidence = json.loads((FIXTURES / "snomed_gps_evidence.json").read_text())
    assert evidence["valueset"] == "http://terminology.hl7.org/ValueSet/snomed-intl-gps"
    bundled = {row["snomed"] for row in CONCEPTS if row["snomed"]}
    for group in intake_catalog.catalog_payload()["groups"]:
        for system in group.get("by_system", []):
            bundled |= {item["snomed"] for item in system["items"] if item["snomed"]}
    assert len(bundled) > len({row["snomed"] for row in CONCEPTS if row["snomed"]})
    assert bundled == set(evidence["concepts"])
    assert all(evidence["concepts"].values())


def test_every_snomed_code_in_the_reference_fixture_is_in_the_global_patient_set():
    # The reference fixture is distributed too, so it may hold only GPS concepts, each shown
    # with its GPS Fully Specified Name. Lookups that found no concept (404) name none.
    reference = json.loads((FIXTURES / "condition_catalog_reference.json").read_bytes())
    gps = json.loads((FIXTURES / "snomed_gps_evidence.json").read_text())["concepts"]
    not_found = {
        code for code, item in reference["snomed_captures"].items() if item["http_status"] == 404
    }
    codes = set(reference["snomed_captures"])
    for mapping in reference["mappings"].values():
        evidence = mapping.get("snomed") or {}
        codes |= {evidence.get("code", ""), evidence.get("candidate_code", "")} - {""}
        if evidence.get("code"):
            assert evidence["description"] == gps[evidence["code"]]
    # 22298006 is a rejected candidate named without any description.
    assert codes - set(gps) == not_found | {"22298006"}


@pytest.mark.parametrize(
    "label,icd10,snomed",
    [
        ("Colorectal cancer", "", ""),
        ("Stroke", "", "230690007"),
        ("Osteoporosis", "", "64859006"),
        ("Penicillin allergy", "Z88.0", ""),
        ("Egg allergy", "Z91.012", ""),
        ("Milk allergy", "Z91.011", ""),
        ("Latex allergy", "Z91.040", ""),
        ("Bee sting allergy", "Z91.030", ""),
        ("Myocardial infarction", "", ""),
    ],
)
def test_choices_do_not_infer_subtypes_or_use_unsupported_snomed(label, icd10, snomed):
    row = next(row for row in CONCEPTS if row["label"] == label)
    assert (row["icd10"], row["snomed"]) == (icd10, snomed)


@pytest.mark.parametrize("system", ["icd10", "snomed", "none", "unsupported"])
async def test_heart_attack_returns_canonical_choices(unimported_session, system):
    rows = await search_concepts(
        unimported_session,
        preferred_system=system,
        q="  HEART   attack  ",
        category="Condition",
    )
    assert [row["label"] for row in rows] == MI_LABELS
    assert [(row["icd10"], row["snomed"]) for row in rows] == [
        ("", ""),
        ("I21.9", ""),
        ("I25.2", ""),
    ]
    assert all(row["loinc"] == "" for row in rows)
    if system in ("none", "unsupported"):
        unimported_session.execute.assert_not_called()


@pytest.mark.parametrize("vector", VECTORS["search_vectors"], ids=lambda row: row["name"])
async def test_search_vectors(unimported_session, vector):
    rows = await search_concepts(unimported_session, **vector["inputs"])
    assert [row["label"] for row in rows] == vector["labels"]


async def test_exact_label_precedes_substring(unimported_session, monkeypatch):
    rows = await search_concepts(
        unimported_session,
        preferred_system="none",
        q="Myocardial infarction",
        category="Condition",
        limit=3,
    )
    assert [row["label"] for row in rows] == MI_LABELS
    # A substring earlier in catalogue order must not displace an exact match.
    synthetic = {
        "label": "Fictional asthma complication",
        "category": "Condition",
        "icd10": "",
        "snomed": "",
        "loinc": "",
    }
    monkeypatch.setattr(condition_catalog, "CONCEPTS", [synthetic, *CONCEPTS])
    rows = await search_concepts(
        unimported_session, preferred_system="none", q="asthma", category=None, limit=2
    )
    assert [row["label"] for row in rows] == ["Asthma", "Fictional asthma complication"]


async def test_exact_alias_precedes_substring_label(unimported_session, monkeypatch):
    synthetic = {
        "label": "Fictional heart attack history",
        "category": "Condition",
        "icd10": "",
        "snomed": "",
        "loinc": "",
    }
    monkeypatch.setattr(condition_catalog, "CONCEPTS", [synthetic, *CONCEPTS])
    rows = await search_concepts(
        unimported_session, preferred_system="none", q="heart attack", category=None, limit=3
    )
    assert [row["label"] for row in rows] == MI_LABELS


@pytest.mark.parametrize("q", [None, "", " \t\n "])
async def test_browse_and_unknown_category_keep_legacy_rules(unimported_session, q):
    rows = await search_concepts(unimported_session, preferred_system="snomed", q=q, category=None)
    assert len(rows) == 25
    assert rows[0]["label"] == "Type 2 diabetes mellitus"
    assert rows[-1]["label"] == "Anaemia"
    unknown = await search_concepts(
        unimported_session, preferred_system="snomed", q=q, category="Fictional category"
    )
    assert unknown == rows
    allergies = await search_concepts(
        unimported_session, preferred_system="snomed", q=q, category="Allergy"
    )
    assert [row["label"] for row in allergies] == [
        "Penicillin allergy",
        "Peanut allergy",
        "Tree nut allergy",
        "Shellfish allergy",
        "Egg allergy",
        "Milk allergy",
        "Pollen allergy (hay fever)",
        "Latex allergy",
        "Aspirin allergy",
        "Bee sting allergy",
    ]
    unimported_session.execute.assert_not_called()


@pytest.mark.parametrize("display", ["Heart attack", "Heart attack (disorder)"])
async def test_alias_does_not_duplicate_a_canonical_result(db_session, monkeypatch, display):
    # Real generic MI stays uncoded pending evidence. A synthetic code exercises
    # code deduplication even for a distinct display, without inventing a clinical mapping.
    monkeypatch.setattr(
        condition_catalog,
        "CONCEPTS",
        [
            {**row, "snomed": "SYNTH-MI"} if row["label"] == MI_LABELS[0] else row
            for row in CONCEPTS
        ],
    )

    async def search(q):
        return await search_concepts(
            db_session, preferred_system="snomed", q=q, category="Condition"
        )

    before = await search("heart attack")
    db_session.add(MedicalCode(system="snomed", code="SYNTH-MI", display=display))
    await db_session.commit()
    eligible = (
        (
            await db_session.execute(
                select(MedicalCode.code).where(MedicalCode.display.ilike("%heart attack%"))
            )
        )
        .scalars()
        .all()
    )
    assert eligible == ["SYNTH-MI"]
    after = await search("heart attack")
    assert [row["label"] for row in before] == MI_LABELS
    assert after == before
    assert len(after) == 3
    assert sum(row["snomed"] == "SYNTH-MI" for row in after) == 1
    assert [row["label"] for row in await search("myocardial")] == MI_LABELS


async def test_imported_alias_does_not_duplicate_uncoded_curated_choices(db_session):
    # Clearing an unsupported code must not reintroduce a literal alias result.
    db_session.add(MedicalCode(system="snomed", code="SYNTH-IMPORTED-MI", display="Heart attack"))
    await db_session.commit()
    rows = await search_concepts(
        db_session, preferred_system="snomed", q="heart attack", category="Condition"
    )
    assert [row["label"] for row in rows] == MI_LABELS
    assert [(row["icd10"], row["snomed"]) for row in rows] == [
        ("", ""),
        ("I21.9", ""),
        ("I25.2", ""),
    ]


async def test_imported_normalised_label_does_not_duplicate_curated(db_session):
    # Deliberately synthetic codes; no test creates an alleged medical mapping.
    db_session.add(
        MedicalCode(system="snomed", code="SYNTH-LABEL", display="  MYOCARDIAL   infarction ")
    )
    await db_session.commit()
    rows = await search_concepts(
        db_session, preferred_system="snomed", q="myocardial", category="Condition"
    )
    assert [row["label"] for row in rows] == MI_LABELS


@pytest.mark.parametrize("system", ["icd10", "snomed", "loinc"])
@pytest.mark.parametrize("category", [None, "Allergy"])
async def test_imported_terms_remain_available(db_session, system, category):
    db_session.add_all(
        [
            MedicalCode(
                system=system, code="SYNTH-UNCLASSIFIED", display="Fictional imported term"
            ),
            MedicalCode(
                system=system,
                code="SYNTH-CLASSIFIED",
                display="Fictional classified term",
                category="Fictional grouping",
            ),
            MedicalCode(system="other", code="SYNTH-OTHER", display="Fictional imported term"),
        ]
    )
    await db_session.commit()
    for query, code, expected_category in [
        ("fictional imported", "SYNTH-UNCLASSIFIED", ""),
        ("fictional classified", "SYNTH-CLASSIFIED", "Fictional grouping"),
    ]:
        rows = await search_concepts(
            db_session, preferred_system=system, q=query, category=category
        )
        expected = {
            "label": "Fictional imported term"
            if code == "SYNTH-UNCLASSIFIED"
            else "Fictional classified term",
            "category": expected_category,
            "icd10": "",
            "snomed": "",
            "loinc": "",
        }
        expected[system] = code
        assert rows == [expected]


async def test_imported_append_uses_remaining_limit(db_session):
    db_session.add_all(
        [
            MedicalCode(system="snomed", code="SYNTH-FIRST", display="Heart attack fictional"),
            MedicalCode(
                system="snomed", code="SYNTH-SECOND", display="Heart attack fictional extended"
            ),
        ]
    )
    await db_session.commit()
    rows = await search_concepts(
        db_session, preferred_system="snomed", q="heart attack", category="Condition", limit=4
    )
    assert [row["label"] for row in rows] == [*MI_LABELS, "Heart attack fictional"]


async def test_imported_equal_length_matches_have_stable_order(db_session):
    db_session.add_all(
        [
            MedicalCode(system="snomed", code="SYNTH-ZETA", display="Fictional zeta"),
            MedicalCode(system="snomed", code="SYNTH-BETA", display="Fictional beta"),
        ]
    )
    await db_session.commit()
    rows = await search_concepts(
        db_session, preferred_system="snomed", q="fictional", category=None, limit=1
    )
    assert [row["label"] for row in rows] == ["Fictional beta"]


@pytest.mark.parametrize(
    ("record_type", "title", "system", "code", "display", "expected"),
    [
        ("allergy", "Tree nut allergy", "icd10", "Z91.011", "Tree nut allergy", "Z91.018"),
        ("allergy", "  TREE  nut allergy ", "icd10", "Z91.011", "tree NUT  allergy", "Z91.018"),
        ("allergy", "Milk allergy", "icd10", "Z91.011", "Milk allergy", "Z91.011"),
        ("allergy", "Peanut allergy", "icd10", "Z91.010", "Peanut allergy", "Z91.010"),
        ("allergy", "My custom nut history", "icd10", "Z91.011", "Tree nut allergy", "Z91.011"),
        ("allergy", "Tree nut allergy", "icd10", "Z91.011", "Milk allergy", "Z91.011"),
        ("condition", "Tree nut allergy", "icd10", "Z91.011", "Tree nut allergy", "Z91.011"),
        ("intolerance", "Tree nut allergy", "icd10", "Z91.011", "Tree nut allergy", "Z91.011"),
        ("allergy", "Tree nut allergy", "snomed", "91934008", "Tree nut allergy", "91934008"),
        ("allergy", "Tree nut allergy", "custom", "Z91.011", "Tree nut allergy", "Z91.011"),
        ("allergy", "Tree nut allergy", None, None, None, None),
        ("allergy", "Tree nut allergy", "none", None, None, None),
        ("allergy", "Tree nut allergy", "icd10", "Z91.018", "Tree nut allergy", "Z91.018"),
    ],
)
def test_only_exact_legacy_signature_is_normalised(
    record_type, title, system, code, display, expected
):
    from app.services.condition_catalog import normalise_catalog_concept

    assert normalise_catalog_concept(
        record_type=record_type,
        title=title,
        code_system=system,
        code=code,
        code_display=display,
    ) == (expected, display)
