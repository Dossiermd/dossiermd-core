"""Literal, cross-client reference assessments without goal or clock inputs."""

import json
from pathlib import Path

import pytest

from app.services.nutrient_interpretation import (
    NUTRIENT_UPPER_LIMITS,
    UPPER_LIMIT_VERSION,
    age_band,
    nutrient_upper_limit,
)

VECTORS = json.loads(
    Path("tests/fixtures/nutrient_interpretation.json").read_text(encoding="utf-8")
)


def test_reference_descriptor_matches_reviewable_literals():
    assert UPPER_LIMIT_VERSION == VECTORS["version"]
    assert list(NUTRIENT_UPPER_LIMITS) == VECTORS["references"]


@pytest.mark.parametrize("case", VECTORS["upper_cases"], ids=lambda case: case["id"])
def test_upper_limit_literal_vectors(case):
    assert age_band(case["context"]) == case["age_band"]
    result = nutrient_upper_limit(case["key"], case["context"], case["evidence"], case["basis"])
    reference = result["reference"]
    assert result["basis"] == case["basis"]
    assert result["status"] == case["expected"]["status"]
    assert result["amount"] == case["expected"]["amount"]
    assert result["reason"] == case["expected"]["reason"]
    assert (reference or {}).get("amount") == case["expected"]["reference_amount"]
    assert (reference or {}).get("scope") == case["expected"]["reference_scope"]


def test_explicit_frozen_references_never_fall_back_to_bundled():
    case = VECTORS["upper_cases"][0]
    result = nutrient_upper_limit(
        case["key"], case["context"], case["evidence"], case["basis"], references=[]
    )
    assert result["status"] == "not_established"
    assert result["reason"] == "no_reference"
    assert result["reference"] is None
    frozen = [dict(row) for row in VECTORS["references"]]
    assert (
        nutrient_upper_limit(
            case["key"], case["context"], case["evidence"], case["basis"], references=frozen
        )["reference"]
        == frozen[1]
    )
