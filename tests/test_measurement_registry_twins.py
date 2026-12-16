"""Structural parity gate, not a scan for one conversion constant."""

import copy
import json
import re
from pathlib import Path

import pytest

from app.services.measurement_units import measurement_registry_descriptor
from tests.test_measurement_unit_registry import MEASUREMENT_UNIT_VECTORS_V1

SOURCES = [
    "web/src/lib/units.ts",
    "android/app/src/main/java/com/dossiermd/ui/Metrics.kt",
    "ios/DossierMD/UI/Metrics.swift",
]
TESTS = [
    "web/src/lib/units.test.ts",
    "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "ios/DossierMDTests/TwinLogicTests.swift",
]


def literal(path, name):
    text = Path(path).read_text().split(name + "_BEGIN", 1)[1].split(name + "_END", 1)[0]
    begin = min(i for i in (text.find("{"), text.find("[")) if i >= 0)
    end = max(text.rfind("}"), text.rfind("]")) + 1
    return json.loads(text[begin:end])


def assert_registry(actual):
    assert actual == measurement_registry_descriptor()


@pytest.mark.parametrize("path", SOURCES)
def test_bundled_registry_is_authoritative(path):
    assert_registry(literal(path, "MEASUREMENT_REGISTRY_V1_JSON"))
    assert_registry(json.loads(Path("tests/fixtures/measurement_registry_v1.json").read_text()))


@pytest.mark.parametrize("path", TESTS)
def test_vectors_match_literal_contract(path):
    assert literal(path, "MEASUREMENT_UNIT_VECTORS_V1") == json.loads(MEASUREMENT_UNIT_VECTORS_V1)


def test_gate_detects_a_changed_coefficient_alias_bound_and_version():
    for key in ["coefficient", "alias", "bound", "version"]:
        changed = copy.deepcopy(measurement_registry_descriptor())
        if key == "coefficient":
            changed["metrics"]["weight"]["scale_offset"]["kg"]["scale"] = 2
        if key == "alias":
            changed["metrics"]["weight"]["aliases"]["lbs"] = "kg"
        if key == "bound":
            changed["metrics"]["weight"]["bounds"]["hard_min"] = 0
        if key == "version":
            changed["registry_version"] = 999
        with pytest.raises(AssertionError):
            assert_registry(changed)


def test_no_best_effort_production_callers_or_viewer_fetch_dependency():
    for root in [
        "web/src",
        "viewer/src",
        "android/app/src/main/java/com/dossiermd",
        "ios/DossierMD",
    ]:
        for p in Path(root).rglob("*"):
            if p.suffix not in {".ts", ".tsx", ".kt", ".swift"} or ".test." in p.name:
                continue
            assert not re.search(r"\bconvertMetricValue\s*\(", p.read_text()), str(p)
    for path in [
        "web/src/lib/units.ts",
        "web/src/lib/measurementBounds.ts",
        "viewer/src/data/series.ts",
    ]:
        assert "useMeasurementBounds" not in Path(path).read_text()


def test_native_measurement_entry_wiring_source_only():
    """Static integration guard; does not replace native compilation/XCTest/Compose execution."""
    form = Path("ios/DossierMD/Screens/PersonScreen.swift").read_text()
    editor = Path("ios/DossierMD/Screens/MeasurementDataScreen.swift").read_text()
    assert "private struct EditMeasurementDialog" not in editor
    assert "AddMeasurementDialog(" in editor and "editing: m" in editor
    assert "runFormWrite(" in editor and "if result == nil" in editor
    assert "try? await vm.repo.api.updateMeasurement" not in editor
    assert "DecimalField(" in form and "MeasurementUnitField(" in form
    assert "measurementSubmitDecision(" in form
    for name in ["MeasurementsScreen", "PersonSections", "LogMeasurementScreen"]:
        caller = Path(f"ios/DossierMD/Screens/{name}.swift").read_text()
        # The dialog owns its keyed create: a caller hands it the
        # session repo and learns of a stored reading through onCreated, not saving:/error:.
        assert "repo:" in caller and "onCreated:" in caller
    android = Path("android/app/src/main/java/com/dossiermd/ui/AddMeasurementDialog.kt").read_text()
    assert "DecimalField(" in android and "MeasurementUnitField(" in android
    assert 'label = { Text("Custom unit") }' not in android


def test_native_measurement_pre_capture_and_receipt_wiring_source_only():
    """Static guard only; native runtime/queue assertions live in the Kotlin/Swift suites."""
    android = Path("android/app/src/main/java/com/dossiermd/ui/AddMeasurementDialog.kt").read_text()
    # The page owns its keyed submit: the commit call is `save(`.
    # Both Save buttons ("Save reading" and "Save & add another") go through one
    # `submit` lambda, which holds the gates; the footer only calls it.
    submit = android.split("val submit:", 1)[1].split("val saveAction:", 1)[0]
    commit = re.search(r"\n\s+save\(\n", submit).start()
    assert submit.index("draftError != null") < commit
    assert submit.index("softPrompt != null && !confirmedSoft") < commit
    footer = android.split("val saveAction:", 1)[1].split("// One presentation", 1)[0]
    assert not re.search(r"\bsave\(", footer)
    assert footer.count("submit(MeasurementSaveDisposition.") == 2
    swift = Path("ios/DossierMD/Screens/PersonScreen.swift").read_text()
    save = swift.split("private func save()", 1)[1].split("var body:", 1)[0]
    assert save.index("case .refused:") < save.index("onSave(")
    assert save.index("case .confirm:") < save.index("onSave(")
    for path, delimiter in [
        ("android/app/src/main/java/com/dossiermd/ui/Roles.kt", "fun serverDetail("),
        ("ios/DossierMD/UI/Roles.swift", "func serverDetail("),
    ]:
        mapper = Path(path).read_text().split(delimiter, 1)[1].split("private ", 1)[0]
        assert "measurementRefusalFromBody(" in mapper
        assert "measurementRefusalMessage" in mapper
    for path, delimiter in [
        (
            "android/app/src/main/java/com/dossiermd/ui/PendingCaptures.kt",
            "internal fun RefusedCaptureReceipt(",
        ),
        ("ios/DossierMD/UI/PendingCaptures.swift", "struct RefusedCaptureReceipt:"),
    ]:
        receipt = Path(path).read_text().split(delimiter, 1)[1]
        assert "serverDetail" in receipt
