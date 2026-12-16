"""TWIN: Python tests/test_lab_units.py ↔ web/src/lib/labs.test.ts
↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift (aliases and copied factors).
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from app.services import lab_units
from app.services.lab_units import LAB_UNIT_CONVERSIONS, canonical_unit, convert_lab_value

_TS = pathlib.Path(__file__).resolve().parents[1] / "web/src/lib/labs.ts"


def test_converts_hba1c_between_ifcc_and_dcct():
    assert convert_lab_value("hba1c", 42, "mmol/mol", "%") == pytest.approx(6.0, abs=0.05)
    assert convert_lab_value("hba1c", 6.2, "%", "%") == 6.2
    assert canonical_unit("hba1c", ["%", "mmol/mol"]) == "%"


def test_converts_lipids_and_glucose_from_mg_dl():
    assert convert_lab_value("ldl", 100, "mg/dL", "mmol/L") == pytest.approx(2.586, abs=0.005)
    assert convert_lab_value("glucose_fasting", 90, "mg/dL", "mmol/L") == pytest.approx(
        4.995, abs=0.005
    )
    assert convert_lab_value("triglycerides", 150, "mg/dL", "mmol/L") == pytest.approx(
        1.694, abs=0.005
    )


def test_excludes_rather_than_coerces():
    assert convert_lab_value("hba1c", 5, "bananas", "%") is None
    assert convert_lab_value("ldl", 3, None, "mmol/L") is None
    assert canonical_unit("hep_c_ab", [None, None]) is None
    assert canonical_unit("custom_thing", ["ng/mL", "ng/mL"]) == "ng/mL"
    assert canonical_unit("custom_thing", ["ng/mL", "µg/L"]) is None


def test_same_eleven_analytes_as_the_typescript_table():
    ts = _TS.read_text()
    block = ts[ts.index("const LAB_UNIT_CONVERSIONS") : ts.index("/** `divisor` converts")]
    ts_keys = set(re.findall(r"^\s{2}(\w+): \{", block, re.MULTILINE))
    assert ts_keys == set(LAB_UNIT_CONVERSIONS) and len(ts_keys) == 11


@pytest.mark.parametrize(
    ("analyte", "unit", "value", "expected"),
    [
        ("total_cholesterol", "mg/dL", 38.67, 1.0),
        ("hdl", "mg/dL", 38.67, 1.0),
        ("glucose_random", "mg/dL", 18.016, 1.0),
        ("creatinine", "mg/dL", 1.0, 88.4),
        ("bilirubin", "mg/dL", 1.0, 17.1),
        ("calcium", "mg/dL", 4.0, 1.0),
        ("hemoglobin", "g/dL", 13.0, 130.0),
    ],
)
def test_every_factor(analyte, unit, value, expected):
    target = LAB_UNIT_CONVERSIONS[analyte][0]
    assert convert_lab_value(analyte, value, unit, target) == pytest.approx(expected, rel=1e-9)


# LAB_UNIT_VECTORS_V1_BEGIN
LAB_UNIT_VECTORS_JSON = r"""
{
  "normalise": [["umol/L","µmol/l"],["µmol/l","µmol/l"],["μmol/L","µmol/l"],[" UMOL / L ","µmol/l"],["\tμmol\u00a0/ L\n","µmol/l"],["ug/L","µg/l"],["uIU/mL","µiu/ml"],["uL","µl"],["U/L","u/l"],["IU/L","iu/l"],["ugly/L","ugly/l"],["mmol/mol","mmol/mol"],["mmol*mol","mmol*mol"],[null,""],["10^3/uL","10^3/µl"],["K/uL","k/µl"],["x10E3/uL","x10e3/µl"],["cells/uL","cells/µl"],["pg/uL","pg/µl"],["ug/uL","µg/µl"],["mU/L","mu/l"],["mg/U","mg/u"],["U/uL","u/µl"],["/ug","/µg"]],
  "factors": [["hba1c",62,"mmol/mol","%",7.8229801445694935],["total_cholesterol",38.67,"mg/dL","mmol/L",1],["ldl",38.67,"mg/dL","mmol/L",1],["hdl",38.67,"mg/dL","mmol/L",1],["triglycerides",88.57,"mg/dL","mmol/L",1],["glucose_fasting",18.016,"mg/dL","mmol/L",1],["glucose_random",18.016,"mg/dL","mmol/L",1],["creatinine",1,"mg/dL","µmol/L",88.4],["bilirubin",1,"mg/dL","µmol/L",17.1],["calcium",4,"mg/dL","mmol/L",1],["hemoglobin",13,"g/dL","g/L",130]]
}
"""
# LAB_UNIT_VECTORS_V1_END


def _vector_payload(path: pathlib.Path, marker: str) -> str:
    source = path.read_text()
    block = source.split(f"{marker}_BEGIN", 1)[1].split(f"{marker}_END", 1)[0]
    payload = block[block.index("{") :]
    _, end = json.JSONDecoder().raw_decode(payload)
    return payload[:end]


def test_lab_unit_golden_payloads_match_all_four_twins():
    root = _TS.parents[3]
    paths = [
        root / "tests/test_lab_units.py",
        root / "web/src/lib/labs.test.ts",
        root / "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        root / "ios/DossierMDTests/TwinLogicTests.swift",
    ]
    for path in paths:
        payload = _vector_payload(path, "LAB_UNIT_VECTORS_V1")
        assert payload.encode("utf-8") == LAB_UNIT_VECTORS_JSON.strip().encode("utf-8"), path
        assert json.loads(payload)


@pytest.mark.parametrize(("unit", "expected"), json.loads(LAB_UNIT_VECTORS_JSON)["normalise"])
def test_lab_unit_normalise_golden_rows(unit, expected):
    assert lab_units.normalise_lab_unit(unit) == expected


@pytest.mark.parametrize(
    ("analyte", "value", "unit", "target", "expected"),
    json.loads(LAB_UNIT_VECTORS_JSON)["factors"],
)
def test_lab_unit_factor_golden_rows(analyte, value, unit, target, expected):
    assert convert_lab_value(analyte, value, unit, target) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("unit", ["umol/L", "µmol/l", "μmol/L", " UMOL / L ", "\tμmol\u00a0/ L\n"])
def test_creatinine_micro_aliases(unit):
    assert convert_lab_value("creatinine", 78, unit, " µMOL / L ") == 78


def test_micro_units_do_not_coerce_enzyme_or_dimensions():
    assert convert_lab_value("creatinine", 78, "U/L", "µmol/L") is None
    assert convert_lab_value("custom", 1, "IU/L", "µIU/L") is None
    assert convert_lab_value("custom", 1, "µg/L", "µg/mL") is None
    assert canonical_unit("custom", ["ug/L", " μg / L "]) == "ug/L"
    for unit, expected in [("ug^2", "µg^2"), ("uL·L", "µl·l"), ("umolar/L", "umolar/l")]:
        assert lab_units.normalise_lab_unit(unit) == expected


@pytest.mark.parametrize("key", ["constructor", "__proto__", "toString", "hasOwnProperty"])
def test_prototype_keys_are_opaque_analytes_and_units(key):
    assert canonical_unit(key, [None, None]) is None
    assert canonical_unit(key, ["ng/mL", "ng/mL"]) == "ng/mL"
    assert canonical_unit(key, ["ng/mL", "µg/L"]) is None
    assert convert_lab_value(key, 0.004, "mg/dL", "mmol/L") is None
    assert convert_lab_value(key, 0.004, "ng/mL", "ng/mL") == 0.004
    assert canonical_unit("custom", [key, key]) == key
    assert convert_lab_value("hba1c", 0.004, key, "%") is None
    assert convert_lab_value("hba1c", 0.004, "%", key) is None
    assert convert_lab_value("custom", 0.004, key, key) == 0.004


@pytest.mark.parametrize("unit", ["10^3/uL", "K/uL", "x10E3/uL", "cells/uL", "pg/uL", "ug/uL"])
def test_micro_aliases_at_each_unit_component(unit):
    target = unit.replace("u", "µ")
    assert canonical_unit("platelets", [unit, target]) == unit
    assert convert_lab_value("platelets", 123, unit, target) == 123
    assert convert_lab_value("platelets", 123, target, unit) == 123


def test_lab_display_golden_payloads_match_the_three_clients():
    root = _TS.parents[3]
    paths = [
        root / "web/src/lib/labs.test.ts",
        root / "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        root / "ios/DossierMDTests/TwinLogicTests.swift",
    ]
    expected = _vector_payload(paths[0], "LAB_DISPLAY_VECTORS_V1")
    assert json.loads(expected)
    for path in paths[1:]:
        payload = _vector_payload(path, "LAB_DISPLAY_VECTORS_V1")
        assert payload.encode("utf-8") == expected.encode("utf-8"), path
        assert json.loads(payload)


def test_lab_trend_golden_payloads_match_the_three_clients():
    root = _TS.parents[3]
    paths = [
        root / "web/src/lib/labs.test.ts",
        root / "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        root / "ios/DossierMDTests/TwinLogicTests.swift",
    ]
    expected = _vector_payload(paths[0], "LAB_TREND_VECTORS_V1")
    vectors = json.loads(expected)["series"]
    assert len(vectors) == 12
    tie = vectors[-1][1]
    assert tie[0][2] == tie[1][2]
    assert tie[0][3] > tie[1][3]
    for path in paths[1:]:
        assert _vector_payload(path, "LAB_TREND_VECTORS_V1").encode("utf-8") == expected.encode(
            "utf-8"
        ), path
