"""The clinical consumer scanner is fail-closed, and the real tree reconciles.

The scanner (scripts/clinical_consumer_inventory.py) discovers summary/policy consumers from the
file system; the checked inventory (tests/fixtures/clinical_output_inventory_v1.json) must cover
every discovered site with fixture evidence or a reasoned exemption. A new unlisted consumer on
any platform fails here even when every other gate is green.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "clinical_consumer_inventory", ROOT / "scripts/clinical_consumer_inventory.py"
)
assert _SPEC and _SPEC.loader
inv = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = inv  # dataclasses resolve their module through sys.modules
_SPEC.loader.exec_module(inv)

ClinicalInventoryError = inv.ClinicalInventoryError
UnlistedClinicalConsumer = inv.UnlistedClinicalConsumer
reconcile_inventory = inv.reconcile_inventory
scan_consumers = inv.scan_consumers
validate_scan = inv.validate_scan

INVENTORY = json.loads((ROOT / "tests/fixtures/clinical_output_inventory_v1.json").read_text())

NEW_CONSUMERS = [
    (
        "backend",
        "app/services/new_panel.py",
        "def panel(ctx):\n    return measurement_summary_for(ctx)\n",
    ),
    ("web", "web/src/components/NewPanel.tsx", "export function NewPanel(s) { return s.trend; }"),
    (
        "android",
        "android/app/src/main/java/com/dossiermd/ui/NewPanel.kt",
        "fun newPanel(values: List<Double>) = values.average()",
    ),
    (
        "ios",
        "ios/DossierMD/UI/NewPanel.swift",
        "func newPanel(_ values: [Double]) -> Double { values.reduce(0, +) / Double(values.count) }",
    ),
    (
        "viewer",
        "viewer/src/sections/NewPanel.tsx",
        "export function NewPanel(s) { return summaryForDisplay(s); }",
    ),
]


@pytest.mark.parametrize(("platform", "relative", "source"), NEW_CONSUMERS)
def test_new_unlisted_consumer_fails(tmp_path, platform, relative, source):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(source)
    scan = scan_consumers(tmp_path)
    assert relative in scan.files_inspected[platform]
    assert any(site.path == relative for site in scan.sites)
    with pytest.raises(UnlistedClinicalConsumer, match="NewPanel|new_panel|newPanel"):
        reconcile_inventory(scan, {"inventory_version": 1, "outputs": []}, repo_root=tmp_path)


def test_checked_inventory_covers_real_discovered_consumers():
    scan = scan_consumers(ROOT)
    validate_scan(scan)
    reconcile_inventory(scan, INVENTORY, repo_root=ROOT)


def test_real_source_counts_and_anchors_hold_independently_of_the_inventory():
    scan = scan_consumers(ROOT)
    for platform in inv.PLATFORMS:
        assert len(scan.files_inspected[platform]) > 20, platform
        assert sum(s.platform == platform for s in scan.sites) > 0, platform
    owners = {(s.path, s.owner) for s in scan.sites}
    for path, owner in [
        ("app/services/measurement_summary.py", "summarise_series"),
        ("web/src/components/MetricAnalyticsPanel.tsx", "MetricAnalyticsPanel"),
        ("web/src/components/ReportView.tsx", "VitalRow"),
        ("web/src/pages/ParseDocumentPage.tsx", "RangeFlag"),
        ("viewer/src/sections/Measurements.tsx", "MeasurementDetail"),
        ("android/app/src/main/java/com/dossiermd/ui/TodayData.kt", "stepsTile"),
        ("android/app/src/main/java/com/dossiermd/ui/CaptureRangeContext.kt", "captureComparison"),
        ("ios/DossierMD/UI/CaptureRangeContext.swift", "captureComparison"),
    ]:
        assert any(p == path and owner in o for p, o in owners), (path, owner)


def _copy_roots(tmp_path: Path) -> Path:
    for _platform, sub, _suffixes in inv.SOURCE_ROOTS:
        src = ROOT / sub
        if src.is_dir():
            shutil.copytree(
                src,
                tmp_path / sub,
                ignore=shutil.ignore_patterns(
                    "node_modules",
                    "dist",
                    "build",
                    "__pycache__",
                    "*.png",
                    "*.jpg",
                    "*.ttf",
                    "*.json",
                ),
            )
    return tmp_path


def test_a_new_consumer_in_a_copy_of_the_real_roots_fails_without_an_inventory_edit(tmp_path):
    root = _copy_roots(tmp_path)
    reconcile_inventory(scan_consumers(root), INVENTORY, repo_root=ROOT)  # the copy reconciles
    extension = root / "ios/DossierMDWidgets/NewWidgetStatus.swift"
    extension.write_text(
        "func status(_ r: Reading, _ p: SummaryState) -> String? { readingStatus(r, p) }\n"
    )
    with pytest.raises(UnlistedClinicalConsumer, match="NewWidgetStatus"):
        reconcile_inventory(scan_consumers(root), INVENTORY, repo_root=ROOT)


@pytest.mark.parametrize(
    "source",
    [
        "// return summaryForDisplay(s) in a comment\nexport const x = 1;",
        "export const doc = 'summaryForDisplay(s) in a string';",
        "/* values.average() */ export const y = 2;",
    ],
)
def test_comments_and_strings_are_not_sites(tmp_path, source):
    path = tmp_path / "web/src/lib/Doc.ts"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert scan_consumers(tmp_path).sites == ()


@pytest.mark.parametrize(
    "source",
    [
        "export function Badge(v, high) { return v > high ? classifyRange(v, null, r) : null; }",
        "import { effectiveRange as er } from '@/lib/schedule';\nexport const band = (r) => effectiveRange(r, 'weight', 'kg');",
        "export function Mean(xs) { return xs.reduce((a, b) => a + b, 0) / xs.length; }",
    ],
)
def test_inline_classification_and_means_are_discovered(tmp_path, source):
    path = tmp_path / "web/src/components/Inline.tsx"
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert scan_consumers(tmp_path).sites


def test_validate_scan_fails_closed(tmp_path):
    with pytest.raises(ClinicalInventoryError, match="no production files"):
        validate_scan(scan_consumers(tmp_path))
    root = _copy_roots(tmp_path)
    (root / "web/src/components/MetricAnalyticsPanel.tsx").write_text("// the panel was deleted\n")
    with pytest.raises(ClinicalInventoryError, match="MetricAnalyticsPanel"):
        validate_scan(scan_consumers(root))


def test_unreadable_source_fails(tmp_path):
    path = tmp_path / "app/services/broken.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe\x00 not utf-8")
    with pytest.raises(ClinicalInventoryError, match="unreadable"):
        scan_consumers(tmp_path)


def _first_cell(mode: str):
    for output in INVENTORY["outputs"]:
        for platform, cell in output["platforms"].items():
            if cell["mode"] == mode and cell.get("sites"):
                return output["id"], platform
    raise AssertionError(mode)


def _mutated(mutate):
    inventory = copy.deepcopy(INVENTORY)
    mutate(inventory)
    return inventory


def _cell(inventory, oid, platform):
    return next(o for o in inventory["outputs"] if o["id"] == oid)["platforms"][platform]


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_test",
        "missing_fixture",
        "no_assertions",
        "stale_site",
        "duplicate_site",
        "empty_exemption",
        "generic_exemption",
        "exemption_with_assertions",
        "relabel_retained_label_as_exempt",
        "missing_platform",
    ],
)
def test_inventory_mutations_fail(mutation):
    scan = scan_consumers(ROOT)
    labels = ("per_reading_labels", "android")
    oid, platform = _first_cell("summary")

    def mutate(inventory):
        cell = _cell(inventory, oid, platform)
        if mutation == "missing_test":
            cell["assertions"][0]["test_name"] = "a_test_that_does_not_exist_anywhere"
        elif mutation == "missing_fixture":
            cell["assertions"][0]["fixture_file"] = "no_such_fixture.json"
        elif mutation == "no_assertions":
            cell["assertions"] = []
        elif mutation == "stale_site":
            cell["sites"].append({**cell["sites"][0], "owner": "gone", "ordinal": 99})
        elif mutation == "duplicate_site":
            other = _cell(inventory, "reports", platform)
            other.setdefault("sites", []).append(cell["sites"][0])
        elif mutation in ("empty_exemption", "generic_exemption", "exemption_with_assertions"):
            exempt = _cell(inventory, "nonmeasurement_domains", "android")
            if mutation == "empty_exemption":
                exempt["reason"] = ""
            elif mutation == "generic_exemption":
                exempt["reason"] = "Tested elsewhere; see the other suites for this one."
            else:
                exempt["assertions"] = [cell["assertions"][0]]
        elif mutation == "relabel_retained_label_as_exempt":
            target = _cell(inventory, *labels)
            target.update(mode="exempt", category="nonmeasurement", reason="short")
        elif mutation == "missing_platform":
            next(o for o in inventory["outputs"] if o["id"] == oid)["platforms"].pop("viewer")

    with pytest.raises(ClinicalInventoryError):
        reconcile_inventory(scan, _mutated(mutate), repo_root=ROOT)


DECLARED_NAMES = {
    "test_x.py": "test_real",
    "XTest.kt": "realCase",
    "XTests.swift": "testRealCase",
    "x.test.tsx": "judges a real case",
}


@pytest.mark.parametrize(
    ("filename", "declared", "named_only"),
    [
        (
            "test_x.py",
            "async def test_real(rclient):\n    pass\n",
            "# test_real is covered elsewhere\nNAME = 'test_real'\n",
        ),
        (
            "XTest.kt",
            "class XTest {\n    @Test fun realCase() {}\n}\n",
            "class XTest {\n    // realCase\n    fun realCase() {}\n}\n",
        ),
        (
            "XTests.swift",
            "final class XTests: XCTestCase {\n    func testRealCase() {}\n}\n",
            'final class XTests: XCTestCase {\n    let name = "testRealCase"\n}\n',
        ),
        (
            "x.test.tsx",
            'it("judges a real case", () => {});\n',
            'expect(screen.getByText("judges a real case")).toBeTruthy();\n',
        ),
    ],
)
def test_an_assertion_names_a_declared_test_not_text(filename, declared, named_only):
    name = DECLARED_NAMES[filename]
    assert inv.declares_test(filename, declared, name)
    assert not inv.declares_test(filename, named_only, name)
    # A prefix of a real title is not that test either.
    assert not inv.declares_test(filename, declared, name[:-2])


def test_an_assertion_whose_name_is_only_text_fails_reconciliation():
    scan = scan_consumers(ROOT)
    inventory = copy.deepcopy(INVENTORY)
    cell = _cell(inventory, "hubs", "web")
    # Copy shown by the component under test: in the test file, but no test's title.
    cell["assertions"][0]["test_file"] = "web/src/components/hubs/HubRichTile.test.tsx"
    cell["assertions"][0]["test_name"] = "Measurement summary unavailable."
    with pytest.raises(ClinicalInventoryError, match="not found"):
        reconcile_inventory(scan, inventory, repo_root=ROOT)
