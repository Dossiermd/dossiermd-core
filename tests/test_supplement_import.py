"""Unit tests for structured supplement identity: name-based class derivation (the
web/Android twin) and the DSLD ingredient parser. Pure functions — no DB (the upsert is a
thin Postgres-specific wrapper mirroring the proven food import)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services.supplement import classify_supplement
from app.services.supplement_import import _clean_unii, parse_dsld


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "path,start,end",
    [
        ("web/src/lib/supplements.ts", "const CLASS_KEYWORDS:", "\n];"),
        (
            "android/app/src/main/java/com/dossiermd/ui/SupplementsScreen.kt",
            "private val CLASS_KEYWORDS:",
            "\n)",
        ),
        (
            "ios/DossierMD/Screens/SupplementsScreen.swift",
            "private let CLASS_KEYWORDS:",
            "\n]",
        ),
    ],
)
def test_pure_classifier_reexport_keeps_ordered_twin_rules(path, start, end):
    from app.services.supplement_classify import _CLASS_KEYWORDS
    from app.services.supplement_classify import classify_supplement as pure

    assert classify_supplement is pure
    source = (Path(__file__).resolve().parents[1] / path).read_text()
    rules = source.split(start, 1)[1].split(end, 1)[0]
    assert re.findall(r'"([^"]*)"', rules) == [
        token for kind, keywords in _CLASS_KEYWORDS for token in (kind, *keywords)
    ]
    assert pure("Xylanase") == "enzyme"
    assert pure("case") == "other"
    assert pure("whey amino acid") == "protein"
    assert pure("flaxseed oil extract") == "fatty_acid"


def test_classify_supplement_covers_non_micronutrients():
    # The whole point: a non-micronutrient like Nattokinase gets a real class, not free text.
    assert classify_supplement("Nattokinase") == "enzyme"
    assert classify_supplement("Serrapeptase") == "enzyme"
    # A trailing "-ase" enzyme not in the explicit list still classifies via the fallback.
    assert classify_supplement("Lumbrokinase XYZ-ase") == "enzyme"
    assert classify_supplement("Omega-3 Fish Oil") == "fatty_acid"
    assert classify_supplement("Lactobacillus Probiotic 50B CFU") == "probiotic"
    assert classify_supplement("Whey Protein Isolate") == "protein"  # protein before amino_acid
    assert classify_supplement("Vitamin D3") == "vitamin"
    assert classify_supplement("Magnesium Glycinate") == "mineral"
    assert classify_supplement("Turmeric Curcumin Extract") == "botanical"
    assert classify_supplement("L-Theanine") == "amino_acid"
    assert classify_supplement("Something Unrecognised") == "other"
    assert classify_supplement("") == "other"
    assert classify_supplement(None) == "other"


def test_clean_unii_validates_format():
    assert _clean_unii("H81695M5OP") == "H81695M5OP"  # Nattokinase
    assert _clean_unii("h81695m5op") == "H81695M5OP"  # normalised to upper-case
    assert _clean_unii("not-a-unii") is None
    assert _clean_unii("TOOSHORT") is None
    assert _clean_unii("") is None
    assert _clean_unii(None) is None


def test_parse_dsld_ingredient_record():
    """A DSLD record that is itself an ingredient → one ParsedSupplement with its UNII/class."""
    got = parse_dsld(
        {
            "ingredientId": 4213,
            "name": "Nattokinase",
            "ingredientGroup": "Enzyme",
            "uniiCode": "H81695M5OP",
        }
    )
    assert len(got) == 1
    it = got[0]
    assert it.name == "Nattokinase"
    assert it.unii == "H81695M5OP"
    assert it.supplement_class == "enzyme"
    assert it.external_id == "4213"  # the DSLD ingredient id is the upsert key


def test_parse_dsld_skips_an_id_wider_than_the_column():
    """One ``external_id`` over the 64-character column must not fail a whole upsert batch."""
    assert parse_dsld({"ingredientId": "9" * 65, "name": "Nattokinase"}) == []
    assert parse_dsld({"ingredientId": "9" * 64, "name": "Nattokinase"})[0].external_id == "9" * 64


def test_parse_dsld_product_label_explodes_ingredient_rows():
    """A DSLD product label carrying ingredientRows → one ParsedSupplement per ingredient."""
    got = parse_dsld(
        {
            "productName": "Some Multi",
            "ingredientRows": [
                {"ingredientId": 1, "name": "Vitamin C", "category": "Vitamin"},
                {"ingredientId": 2, "name": "Zinc", "category": "Mineral", "unii": "bad"},
                {"name": "Bromelain", "ingredientGroup": "Enzyme"},  # no id → slug fallback
            ],
        }
    )
    names = {p.name for p in got}
    assert names == {"Vitamin C", "Zinc", "Bromelain"}
    zinc = next(p for p in got if p.name == "Zinc")
    assert zinc.supplement_class == "mineral"
    assert zinc.unii is None  # "bad" isn't a valid UNII → dropped, not stored
    brom = next(p for p in got if p.name == "Bromelain")
    assert brom.external_id == "bromelain"  # slug fallback when no ingredientId/unii
    assert brom.supplement_class == "enzyme"


def test_parse_dsld_falls_back_to_name_classification():
    """No DSLD group/category → class is derived from the name (the classify twin)."""
    got = parse_dsld({"name": "Krill Oil", "ingredientId": 9})
    assert got[0].supplement_class == "fatty_acid"


def test_parse_dsld_skips_nameless_and_non_dict():
    assert parse_dsld({"ingredientId": 5}) == []  # no name
    assert parse_dsld("not a dict") == []  # type: ignore[arg-type]
