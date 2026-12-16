"""Discover every clinical-summary/policy consumer and reconcile it with the
checked output inventory (`tests/fixtures/clinical_output_inventory_v1.json`).

The scanner reads ALL production source under the five platform roots, discovered from the file
system — never from the inventory — and records each call/projection site of the measurement
summary and policy surface: fetch/reduce/presentation helpers, per-reading and draft classifiers,
trend helpers, `resolved_range` reads, and local mean arithmetic (`.average()`, `sum/len`,
`reduce(+) / count`). Python is walked as an AST; TS/TSX/Kotlin/Swift with a comment- and
string-aware token walk that tracks the enclosing declaration. It is a conservative source guard,
not a semantic proof.

Reconciliation is fail-closed: an uncovered site raises `UnlistedClinicalConsumer`; a stale or
duplicate site, an entry without real test/fixture evidence, or an invalid exemption raises
`ClinicalInventoryError`. There is no accept/update flag — the inventory is reviewed input.

Usage: ``python scripts/clinical_consumer_inventory.py`` (exit 0 when the real tree reconciles).
"""

from __future__ import annotations

import ast
import functools
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "tests/fixtures/clinical_output_inventory_v1.json"
PLATFORMS = ("backend", "web", "viewer", "android", "ios")

# (platform, root, suffixes) — every root must exist and contribute inspected files.
SOURCE_ROOTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("backend", "app", (".py",)),
    ("web", "web/src", (".ts", ".tsx")),
    ("viewer", "viewer/src", (".ts", ".tsx")),
    ("android", "android/app/src/main", (".kt",)),
    ("ios", "ios/DossierMD", (".swift",)),
    ("ios", "ios/DossierMDWidgets", (".swift",)),
    ("ios", "ios/DossierMDWidgetsShared", (".swift",)),
)
# Excluded by named rule only (each rule is itself tested): tests, stories, fixtures, generated
# declarations, build outputs and vendored dependencies.
EXCLUDED_DIRS = frozenset(
    {"node_modules", "dist", "build", "__pycache__", "test", "tests", "__tests__", "generated"}
)
EXCLUDED_SUFFIXES = (
    ".test.ts",
    ".test.tsx",
    ".stories.tsx",
    ".stories.ts",
    ".d.ts",
    ".gen.ts",
    ".fixtures.ts",
    "Test.kt",
    "Tests.swift",
)

# Named callees: summary fetch/reduce/presentation, per-reading/draft policy, trend helpers.
CALLEES = frozenset(
    {
        # fetch / reduce / presentation
        "measurementsSummary",
        "measurementSummary",
        "measurement_summary_for",
        "summaryForScope",
        "summaryForDisplay",
        "egressSummaryState",
        "reduceMeasurementSummary",
        "reduceSummaryReadings",
        "summarise_with_cipher",
        "summarise_series",
        "reduce_measurement_summary",
        "measurementSummaryState",
        "measurementSummaries",
        "useMeasurementSummary",
        "rememberSummaryState",
        "summary_for_egress",
        "measurement_policy_snapshots",
        "resolve_measurement_policy",
        "policy_for_egress",
        # per-reading / draft classification
        "readingStatus",
        "captureStatus",
        "captureComparison",
        "classifyRange",
        "classifyComponent",
        "classify_range",
        "classify_component",
        "component_band_complete",
        "measurement_range_code",
        "measurementRangeCode",
        "sparkStatus",
        "measurementRowStatus",
        "classifyStatus",
        "bpBandStatus",
        "vitalStatus",
        "effectiveRange",
        "drawableBand",
        "metricNormalRange",
        "metricNormalRange2",
        "importSeriesStatus",
        # trend helpers
        "trendOf",
        "trendInsight",
        "trendInsightValues",
        "bpTrendText",
    }
)
FIELDS = frozenset(
    {
        "resolved_range",
        "suggested_range",
        "daily_totals",
        "glucose_summary",
        "measurement_summary",
        "measurement_summaries",
        "trend",
        "verdicts",
    }
)
# Shared clinical components: a JSX use (`<X`) or a Compose/SwiftUI call (`X(`) renders one.
COMPONENTS = frozenset(
    {
        "CaptureRangeContext",
        "ManualBpBandContext",
        "CaptureReferenceStrip",
        "MetricAnalyticsPanel",
        "GlucoseAnalyticsView",
        "GlucoseAnalyticsCard",
        "RangeFlag",
        "VitalRow",
    }
)


class ClinicalInventoryError(Exception):
    """The inventory is stale, duplicated, unevidenced or otherwise invalid."""


class UnlistedClinicalConsumer(ClinicalInventoryError):
    """A discovered consumer site has no inventory entry."""


@dataclass(frozen=True)
class ConsumerSite:
    platform: str
    path: str
    owner: str
    kind: str  # call | field | mean
    callee: str
    ordinal: int
    line: int

    @property
    def identity(self) -> tuple[str, str, str, str, str, int]:
        return (self.platform, self.path, self.owner, self.kind, self.callee, self.ordinal)


@dataclass
class ConsumerScan:
    root: Path
    files_inspected: dict[str, tuple[str, ...]] = field(default_factory=dict)
    sites: tuple[ConsumerSite, ...] = ()


def _excluded(path: Path, base: Path) -> bool:
    rel = path.relative_to(base)
    return any(part in EXCLUDED_DIRS for part in rel.parts[:-1]) or path.name.endswith(
        EXCLUDED_SUFFIXES
    )


# --- Python ------------------------------------------------------------------------------------


def _python_sites(platform: str, rel: str, source: str) -> list[tuple[str, str, str, int]]:
    tree = ast.parse(source)
    found: list[tuple[str, str, str, int]] = []

    def walk(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = owner
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{owner}.{child.name}" if owner != "<module>" else child.name
            if isinstance(child, ast.Call):
                func = child.func
                callee = (
                    func.id
                    if isinstance(func, ast.Name)
                    else func.attr
                    if isinstance(func, ast.Attribute)
                    else None
                )
                if callee in CALLEES:
                    found.append((name, "call", callee, child.lineno))
                if callee == "fmean":
                    found.append((name, "mean", "fmean", child.lineno))
            elif (
                isinstance(child, ast.Attribute)
                and child.attr in FIELDS
                and isinstance(child.ctx, ast.Load)
            ):
                found.append((name, "field", child.attr, child.lineno))
            elif (
                isinstance(child, ast.BinOp)
                and isinstance(child.op, ast.Div)
                and isinstance(child.left, ast.Call)
                and isinstance(child.left.func, ast.Name)
                and child.left.func.id == "sum"
                and isinstance(child.right, ast.Call)
                and isinstance(child.right.func, ast.Name)
                and child.right.func.id == "len"
            ):
                found.append((name, "mean", "sum/len", child.lineno))
            walk(child, name)

    walk(tree, "<module>")
    return found


# --- TS / Kotlin / Swift ----------------------------------------------------------------------

_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|\S")
_DECLARATION = {
    "ts": ("function", "class", "interface", "const", "let"),
    "kt": ("fun", "class", "object", "val", "var"),
    "swift": ("func", "class", "struct", "enum", "extension", "var", "let"),
}


def _strip(source: str, lang: str) -> list[tuple[str, int]]:
    """Tokens with line numbers, comments and string/template/character literals removed."""
    out: list[tuple[str, int]] = []
    i, line, n = 0, 1, len(source)
    while i < n:
        c = source[i]
        if c == "\n":
            line += 1
            i += 1
        elif source.startswith("//", i):
            while i < n and source[i] != "\n":
                i += 1
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            line += source.count("\n", i, end)
            i = end
        elif source.startswith('"""', i):
            end = source.find('"""', i + 3)
            end = n if end < 0 else end + 3
            line += source.count("\n", i, end)
            out.append(('""', line))
            i = end
        elif (
            c in "\"'`" and not (lang == "swift" and c in "'`") and not (lang == "kt" and c == "`")
        ):
            j = i + 1
            while j < n and source[j] != c and source[j] != "\n":
                j += 2 if source[j] == "\\" else 1
            out.append(('""', line))
            i = j + 1
        else:
            m = _TOKEN.match(source, i)
            if m is None:
                i += 1
                continue
            if not m.group().isspace():
                out.append((m.group(), line))
            i = m.end()
    return out


def _token_sites(lang: str, source: str) -> list[tuple[str, str, str, int]]:
    tokens = _strip(source, lang)
    found: list[tuple[str, str, str, int]] = []
    stack: list[tuple[str, int]] = []  # (owner, brace depth at which it opened)
    depth = 0
    parens = 0
    pending: tuple[str, int] | None = None  # (name, paren level of the declaration)
    keywords = _DECLARATION[lang]
    for k, (tok, line) in enumerate(tokens):
        nxt = tokens[k + 1][0] if k + 1 < len(tokens) else ""
        prev = tokens[k - 1][0] if k else ""
        if tok in keywords and re.match(r"[A-Za-z_]", nxt):
            pending = (nxt, parens)
        if tok == "(":
            parens += 1
        elif tok == ")":
            parens -= 1
        if tok == "{":
            depth += 1
            # A body opens at the declaration's own paren level: a destructured parameter list
            # (`function X({ a }: P) {`) or a call's lambda argument is not that body.
            if pending is not None and parens == pending[1]:
                stack.append((pending[0], depth))
                pending = None
        elif tok == "}":
            while stack and stack[-1][1] >= depth:
                stack.pop()
            depth -= 1
        elif tok == ";" and pending is not None and lang == "ts" and parens == pending[1]:
            pending = None  # a declaration statement without a body (`const x = 1;`)
        owner = ".".join(s for s, _ in stack) or "<file>"
        if (
            tok in CALLEES
            and nxt in ("(", "<", "{")
            and prev not in ("fun", "func", "function", "def")
        ):
            found.append((owner, "call", tok, line))
        elif tok in COMPONENTS and prev not in (
            "fun",
            "func",
            "function",
            "struct",
            "class",
            "def",
            "import",
            ",",
            "{",
            ".",
        ):
            if (lang == "ts" and prev == "<") or (lang != "ts" and nxt in ("(", "{")):
                found.append((owner, "render", tok, line))
        elif tok in FIELDS and prev in (".", "?.", "?"):
            found.append((owner, "field", tok, line))
        elif tok == "average" and prev == "." and nxt == "(":
            found.append((owner, "mean", "average", line))
        elif tok == "reduce" and nxt == "(":
            window = [t for t, _ in tokens[k : k + 24]]
            if "+" in window and "/" in window:
                found.append((owner, "mean", "reduce/count", line))
    return found


_LANG = {".ts": "ts", ".tsx": "ts", ".kt": "kt", ".swift": "swift"}


@functools.cache
def _file_sites(
    platform: str, rel: str, suffix: str, source: str
) -> tuple[tuple[str, str, str, int], ...]:
    """One file's sites: a pure function of its text, so a scan of a copied tree (the tests'
    mutants) re-reads every file but re-parses only the ones that changed."""
    if suffix == ".py":
        return tuple(_python_sites(platform, rel, source))
    return tuple(_token_sites(_LANG[suffix], source))


def scan_consumers(root: Path) -> ConsumerScan:
    root = root.resolve()
    inspected: dict[str, list[str]] = {p: [] for p in PLATFORMS}
    raw: list[tuple[str, str, str, str, str, int]] = []
    for platform, sub, suffixes in SOURCE_ROOTS:
        base = root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix not in suffixes or not path.is_file() or _excluded(path, base):
                continue
            if path.is_symlink() or root not in path.resolve().parents:
                raise ClinicalInventoryError(
                    f"{platform}: {path.relative_to(root)} escapes the root"
                )
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise ClinicalInventoryError(
                    f"{platform}: unreadable {path.relative_to(root)}"
                ) from exc
            rel = path.relative_to(root).as_posix()
            inspected[platform].append(rel)
            found = _file_sites(platform, rel, path.suffix, source)
            raw.extend(
                (platform, rel, owner, kind, callee, line) for owner, kind, callee, line in found
            )
    ordinals: dict[tuple[str, str, str, str, str], int] = {}
    sites = []
    for platform, rel, owner, kind, callee, line in raw:
        key = (platform, rel, owner, kind, callee)
        ordinals[key] = ordinals.get(key, 0) + 1
        sites.append(ConsumerSite(platform, rel, owner, kind, callee, ordinals[key], line))
    return ConsumerScan(root, {p: tuple(v) for p, v in inspected.items()}, tuple(sites))


# Independent output anchors (path, owner prefix) that must exist with a recognised site, so a
# migrated renderer cannot drop out of the inventory by losing its old local arithmetic.
KNOWN_ANCHORS: tuple[tuple[str, str, str], ...] = (
    ("backend", "app/services/measurement_summary.py", "summarise_series"),
    ("backend", "app/services/report_share.py", ""),
    ("backend", "app/export/measurement_policy.py", "measurement_policy_snapshots"),
    ("web", "web/src/components/CaptureRangeContext.tsx", "captureComparison"),
    ("web", "web/src/components/MetricAnalyticsPanel.tsx", "MetricAnalyticsPanel"),
    ("web", "web/src/pages/MeasurementsTablePage.tsx", ""),
    ("web", "web/src/components/RecentReadingRow.tsx", ""),
    ("web", "web/src/components/ReportView.tsx", ""),
    ("web", "web/src/pages/ParseDocumentPage.tsx", "RangeFlag"),
    ("viewer", "viewer/src/sections/Measurements.tsx", "MeasurementDetail"),
    ("viewer", "viewer/src/data/report.ts", ""),
    ("android", "android/app/src/main/java/com/dossiermd/ui/CaptureRangeContext.kt", ""),
    ("android", "android/app/src/main/java/com/dossiermd/ui/TodayData.kt", "stepsTile"),
    ("android", "android/app/src/main/java/com/dossiermd/widget/WidgetRefresh.kt", ""),
    ("android", "android/app/src/main/java/com/dossiermd/ui/MeasurementDataScreen.kt", ""),
    ("ios", "ios/DossierMD/UI/CaptureRangeContext.swift", ""),
    ("ios", "ios/DossierMD/Data/WidgetRefresh.swift", ""),
    ("ios", "ios/DossierMD/Screens/PersonSections.swift", ""),
    ("ios", "ios/DossierMD/Screens/MeasurementsScreen.swift", ""),
)


def validate_scan(
    scan: ConsumerScan, *, anchors: tuple[tuple[str, str, str], ...] = KNOWN_ANCHORS
) -> None:
    for platform in PLATFORMS:
        if not scan.files_inspected.get(platform):
            raise ClinicalInventoryError(f"{platform}: no production files inspected")
        if not any(s.platform == platform for s in scan.sites):
            raise ClinicalInventoryError(f"{platform}: no clinical consumer sites found")
    for platform, path, owner in anchors:
        if path not in scan.files_inspected.get(platform, ()):
            raise ClinicalInventoryError(f"{platform}: known anchor {path} is missing")
        if not any(
            s.path == path
            and s.owner.split(".")[-1].startswith(owner)
            or (s.path == path and owner in s.owner)
            for s in scan.sites
        ):
            raise ClinicalInventoryError(
                f"{platform}: known anchor {path} {owner} has no recognised site"
            )


_MODES = {"summary", "resolved_policy", "dated_fact", "exempt"}
_EXEMPT_CATEGORIES = {"no_surface", "nonmeasurement", "complete_domain"}
_GENERIC = re.compile(r"\btested elsewhere\b|\bn/a\b|\btodo\b|\btbd\b", re.IGNORECASE)


def _site_key(entry: dict) -> tuple[str, str, str, str, str, int]:
    return (
        entry["platform"],
        entry["path"],
        entry["owner"],
        entry["kind"],
        entry["callee"],
        int(entry["ordinal"]),
    )


def declares_test(filename: str, source: str, name: str) -> bool:
    """True when [source] DECLARES a test called [name] in its language's runner — a pytest
    function, a JUnit `@Test fun`, an XCTest `func test…`, or a Vitest `it`/`test` title. The name
    merely appearing (a comment, a string, an assertion's text) is not a declared test."""
    if not name:
        return False
    escaped = re.escape(name)
    if filename.endswith(".py"):
        return bool(re.search(rf"^\s*(?:async\s+)?def\s+{escaped}\s*\(", source, re.M))
    if filename.endswith(".kt"):
        for match in re.finditer(rf"\bfun\s+`?{escaped}`?\s*\(", source):
            before = source[: match.start()]
            # The annotations between the previous declaration (or block end) and this one.
            start = max(before.rfind("fun "), before.rfind("}"))
            if "@Test" in (before[start:] if start >= 0 else before):
                return True
        return False
    if filename.endswith(".swift"):
        return name.startswith("test") and bool(re.search(rf"\bfunc\s+{escaped}\s*\(", source))
    if filename.endswith((".ts", ".tsx")):
        return bool(re.search(rf"\b(?:it|test)(?:\.\w+)?\(\s*([\"'`]){escaped}\1", source))
    return False


def reconcile_inventory(scan: ConsumerScan, inventory: dict, *, repo_root: Path) -> None:
    if inventory.get("inventory_version") != 1 or not isinstance(inventory.get("outputs"), list):
        raise ClinicalInventoryError("inventory_version 1 with an outputs list is required")
    assigned: dict[tuple, str] = {}
    for output in inventory["outputs"]:
        oid = output.get("id")
        platforms = output.get("platforms")
        if not oid or not isinstance(platforms, dict) or set(platforms) != set(PLATFORMS):
            raise ClinicalInventoryError(f"output {oid!r} must name all five platforms")
        for platform, cell in platforms.items():
            mode = cell.get("mode")
            if mode not in _MODES:
                raise ClinicalInventoryError(f"{oid}/{platform}: invalid mode {mode!r}")
            if mode == "exempt":
                reason, evidence = cell.get("reason", ""), cell.get("evidence") or {}
                if (
                    cell.get("category") not in _EXEMPT_CATEGORIES
                    or len(reason) < 20
                    or _GENERIC.search(reason)
                ):
                    raise ClinicalInventoryError(
                        f"{oid}/{platform}: exemption needs a category and a substantive reason"
                    )
                if not (repo_root / evidence.get("path", "")).is_file() or evidence.get(
                    "symbol", ""
                ) not in (repo_root / evidence["path"]).read_text(encoding="utf-8"):
                    raise ClinicalInventoryError(f"{oid}/{platform}: exemption evidence is missing")
                if cell.get("assertions"):
                    raise ClinicalInventoryError(
                        f"{oid}/{platform}: an exemption cannot invent assertions"
                    )
            else:
                assertions = cell.get("assertions") or []
                if not assertions:
                    raise ClinicalInventoryError(
                        f"{oid}/{platform}: {mode} needs fixture assertions"
                    )
                for record in assertions:
                    test = repo_root / record.get("test_file", "")
                    if not test.is_file() or not declares_test(
                        test.name, test.read_text(encoding="utf-8"), record.get("test_name", "")
                    ):
                        raise ClinicalInventoryError(
                            f"{oid}/{platform}: assertion {record.get('test_name')} not found"
                        )
                    fixture = repo_root / "tests/fixtures" / record.get("fixture_file", "")
                    if not fixture.is_file() or not record.get("checks"):
                        raise ClinicalInventoryError(
                            f"{oid}/{platform}: assertion needs a fixture and named checks"
                        )
            for site in cell.get("sites", []):
                key = _site_key({**site, "platform": platform})
                if key in assigned:
                    raise ClinicalInventoryError(
                        f"{platform}: {site.get('path')} {site.get('owner')} assigned twice"
                    )
                assigned[key] = oid
    discovered = {s.identity: s for s in scan.sites}
    for key in assigned:
        if key not in discovered:
            raise ClinicalInventoryError(
                f"{key[0]}: stale inventory site {key[1]} {key[2]} {key[4]}"
            )
    for identity, site in discovered.items():
        if identity not in assigned:
            raise UnlistedClinicalConsumer(
                f"{site.platform}: {site.path} {site.owner} ({site.callee}) is not in the inventory"
            )


def main() -> int:
    scan = scan_consumers(ROOT)
    validate_scan(scan)
    reconcile_inventory(scan, json.loads(INVENTORY.read_text(encoding="utf-8")), repo_root=ROOT)
    counts = {p: len(scan.files_inspected[p]) for p in PLATFORMS}
    print(f"clinical consumer inventory: {len(scan.sites)} sites reconciled; files {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
