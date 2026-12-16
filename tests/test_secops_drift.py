"""The catalogs stay honest: every kind is produced and read, every rule is run and tested."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from app.main import app
from app.models.audit import AuditAction
from app.services.secops import queries
from app.services.secops.detectors import CUSTOM
from app.services.secops.entities import PANEL_ENTITY_TYPES
from app.services.secops.route_class import classify_route
from app.services.secops.rules import CORE_RULES, PUBLIC_RULE_IDS, RULES
from app.services.secops.signals import RouteClass, SignalKind
from scripts.generate_route_policy import inventory_app
from tests.edition import hosted, hosted_cases
from tests.pg_races import REQUIRED_MIGRATION_NODES, SECOPS_PG_NODES
from tests.source_roots import python_sources
from tests.test_audit_callsites import reviewed_writers, scan_source

ROOT = Path(__file__).resolve().parents[1]
SECOPS_CODE = (
    *sorted((ROOT / "app/services/secops").rglob("*.py")),
    ROOT / "app/api/admin_secops.py",
    ROOT / "app/secops_cli.py",
)
# The basic tier's rules (`PUBLIC_RULE_IDS`) are tested here.
RULE_TEST_FILES = (
    "tests/test_secops_threshold_rules.py",
    "tests/test_secops_rules_exfil.py",
    "tests/test_secops_rules_database.py",
    "tests/test_secops_rules_database_pg.py",
    "tests/test_secops_rules_insider.py",
    "tests/test_secops_rules_platform.py",
    "tests/test_secops_kms_tripwires.py",
)
# The advanced tier's rules, which the hosted extension adds, are tested in the extension's
# own test files, which the core alone does not have.
_HOSTED = hosted_cases("secops_drift_cases")
HOSTED_RULE_TEST_FILES: tuple[str, ...] = _HOSTED.RULE_TEST_FILES if _HOSTED else ()
# Signals the core collects that only the advanced tier's rules read. Without the hosted
# extension they reach the Activity tab and no rule.
ADVANCED_TIER_KINDS = frozenset(
    {
        SignalKind.EXEC_UNEXPECTED.value,
        SignalKind.KMS_KEY_SWEEP.value,
        SignalKind.PAT_USED.value,
        SignalKind.RUNTIME_UNEXPECTED.value,
    }
)
AUDIT_PREFIX = "audit."
# Pg tests this feature added to files it does not own.
PG_TESTS_OUTSIDE_THE_SECOPS_FILES = (
    "tests/test_canary_unit.py",
    *(_HOSTED.PG_TESTS_OUTSIDE_THE_SECOPS_FILES if _HOSTED else ()),
)
# `emit` adds this row itself beside the signal that came from a Tor exit.
RAISED_INSIDE_THE_COLLECTOR = frozenset({SignalKind.FEED_TOR_SEEN})
# The key service's own counts: the tick writes these rows from its report, never through `emit`.
WRITTEN_FROM_THE_REPORT = frozenset({SignalKind.KMS_CANARY_UNWRAP, SignalKind.KMS_KEY_SWEEP})
# A liveness mark, not a signal: only the sensors read it.
READ_ONLY_BY_THE_SENSORS = frozenset({SignalKind.SENSOR_FLUSHER_ALIVE.value})


def advanced_tier_kinds() -> frozenset[str]:
    return ADVANCED_TIER_KINDS


def _app_sources() -> Iterator[tuple[str, str]]:
    for path, _ in python_sources(ROOT):
        yield path.relative_to(ROOT).as_posix(), path.read_text()


def _emitted_kinds() -> set[str]:
    kinds = set()
    for _, source in _app_sources():
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else None
            name = node.func.id if isinstance(node.func, ast.Name) else name
            kind = node.args[0]
            if (
                name == "emit"
                and isinstance(kind, ast.Attribute)
                and isinstance(kind.value, ast.Name)
                and kind.value.id == "SignalKind"
            ):
                kinds.add(kind.attr)
    return kinds


def _audit_actions_in_writers() -> set[str]:
    """Reviewed writers, and any new site the snapshot has not taken in yet."""
    writers = reviewed_writers()
    for path, source in _app_sources():
        writers += scan_source(source, path)[0]
    named = (re.findall(r"AuditAction\.(\w+)", row["action"] or "") for row in writers)
    return {action for actions in named for action in actions}


def _test_functions(path: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse((ROOT / path).read_text())
    return [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name.startswith("test_")
    ]


def test_every_rule_kind_has_a_real_producer():
    emitted = _emitted_kinds()
    actions = _audit_actions_in_writers()
    missing = set()
    for rule in RULES:
        for kind in rule.kinds:
            if kind.startswith(AUDIT_PREFIX):
                action = kind.removeprefix(AUDIT_PREFIX)
                if AuditAction(action).name not in actions:
                    missing.add(kind)
            elif SignalKind(kind) not in WRITTEN_FROM_THE_REPORT and (
                SignalKind(kind).name not in emitted
            ):
                missing.add(kind)
    assert not missing


def test_every_catalogued_kind_has_a_real_producer():
    held_back = {kind.name for kind in RAISED_INSIDE_THE_COLLECTOR | WRITTEN_FROM_THE_REPORT}
    assert _emitted_kinds() | held_back == {kind.name for kind in SignalKind}
    assert not held_back & _emitted_kinds()
    tripwires = (ROOT / "app/services/secops/kms_tripwires.py").read_text()
    for kind in WRITTEN_FROM_THE_REPORT:
        assert f"SignalKind.{kind.name}" in tripwires
    for kind in RAISED_INSIDE_THE_COLLECTOR:
        collector = (ROOT / "app/services/secops/collector.py").read_text()
        assert f"SignalKind.{kind.name}" in collector


def test_every_kind_is_consumed():
    read_by_a_rule = {kind for rule in RULES for kind in rule.kinds}
    consumed = read_by_a_rule | queries.BOARD_KINDS | READ_ONLY_BY_THE_SENSORS | ADVANCED_TIER_KINDS
    assert {kind.value for kind in SignalKind} <= consumed
    assert not READ_ONLY_BY_THE_SENSORS & (read_by_a_rule | queries.BOARD_KINDS)
    sensors = (ROOT / "app/services/secops/sensors.py").read_text()
    for kind in READ_ONLY_BY_THE_SENSORS:
        assert f"SignalKind.{SignalKind(kind).name}" in sensors


def test_only_the_advanced_tier_reads_its_kinds():
    """The reviewed list stays true: no basic-tier rule reads one, and with the hosted
    extension loaded each is read by one of its rules."""
    assert not ADVANCED_TIER_KINDS & {kind for rule in CORE_RULES for kind in rule.kinds}
    if hosted():
        assert ADVANCED_TIER_KINDS <= {kind for rule in RULES for kind in rule.kinds}


def test_every_custom_rule_has_a_detector():
    assert {rule.id for rule in RULES if rule.shape == "custom"} == set(CUSTOM)


def test_no_detector_for_a_threshold_rule():
    assert not {rule.id for rule in RULES if rule.shape == "threshold"} & set(CUSTOM)


def test_every_rule_has_a_firing_and_near_miss_test():
    """Once each: a basic-tier rule in the public files, an advanced-tier rule in the hosted
    extension's test files."""
    found: dict[str, list[str]] = {}
    for path in (*RULE_TEST_FILES, *HOSTED_RULE_TEST_FILES):
        for node in _test_functions(path):
            found.setdefault(node.name, []).append(path)
    for rule in RULES:
        suffix = rule.id.split(".", 1)[1]
        files = RULE_TEST_FILES if rule.id in PUBLIC_RULE_IDS else HOSTED_RULE_TEST_FILES
        for name in (f"test_{suffix}_fires", f"test_{suffix}_near_miss"):
            assert len(found.get(name, [])) == 1, name
            assert found[name][0] in files, name


def test_a_firing_test_never_calls_emit():
    firing = {f"test_{rule.id.split('.', 1)[1]}_fires" for rule in RULES}
    for path in (*RULE_TEST_FILES, *HOSTED_RULE_TEST_FILES):
        for node in _test_functions(path):
            if node.name not in firing:
                continue
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    target = call.func
                    name = target.attr if isinstance(target, ast.Attribute) else None
                    name = target.id if isinstance(target, ast.Name) else name
                    assert name != "emit", node.name


def test_every_registered_route_has_a_route_class():
    operations = {(observed.key.method, observed.key.path) for observed in inventory_app(app)}
    assert any(path.startswith("/admin/secops/") for _, path in operations)
    for method, path in operations:
        route_class = classify_route(method, path)
        assert isinstance(route_class, RouteClass), (method, path)
        if path.startswith("/admin/"):
            assert route_class is RouteClass.admin, (method, path)
        elif path.startswith("/api/v1/"):
            assert route_class is RouteClass.api_v1, (method, path)
        elif path.startswith(("/shared/", "/capabilities/")):
            assert route_class is RouteClass.public_link, (method, path)
        elif "{family_id}" in path:
            read = method in ("GET", "HEAD", "OPTIONS")
            expected = RouteClass.family_read if read else RouteClass.family_write
            assert route_class is expected, (method, path)


def test_secops_writes_only_through_record_audit():
    assert (ROOT / "app/secops_cli.py").exists()
    for path in SECOPS_CODE:
        relative = path.relative_to(ROOT).as_posix()
        source = path.read_text()
        assert scan_source(source, relative)[1] == [], relative
        assert not re.search(r"(?i)\b(insert\s+into|update|delete\s+from)\s+audit_logs\b", source)


def test_every_secops_pg_test_is_required_by_the_strict_lane():
    """Registered by hand, so a new test, or a new case of one, would otherwise skip there unseen."""
    secops = {
        path.relative_to(ROOT).as_posix()
        for pattern in ("test_secops_*.py", *(_HOSTED.SECOPS_TEST_PATTERNS if _HOSTED else ()))
        for path in (ROOT / "tests").glob(pattern)
    }
    result = subprocess.run(  # noqa: S603 -- fixed local collection, no runtime or network
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "--collect-only",
            "-m",
            "pg",
            *sorted(secops),
            *PG_TESTS_OUTSIDE_THE_SECOPS_FILES,
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    collected = {line for line in result.stdout.splitlines() if line.startswith("tests/")}
    unregistered = sorted(collected - SECOPS_PG_NODES)
    assert not unregistered, f"add to SECOPS_PG_NODES: {unregistered}"
    stale = sorted(SECOPS_PG_NODES - collected)
    assert not stale, f"registered, never collected: {stale}"
    assert SECOPS_PG_NODES <= REQUIRED_MIGRATION_NODES


def test_panel_types_match_the_entity_service():
    console = (ROOT / "admin/src/pages/security/TransitionDialog.tsx").read_text()
    listed = re.search(r"PANEL_TYPES: EntityType\[\] = \[(.*?)\]", console, re.DOTALL)
    assert listed is not None
    assert set(re.findall(r'"(\w+)"', listed[1])) == set(PANEL_ENTITY_TYPES)


def test_the_activity_kind_filter_lists_every_signal():
    console = (ROOT / "admin/src/pages/security/ActivityTab.tsx").read_text()
    listed = re.search(r"const KINDS = \[(.*?)\];", console, re.DOTALL)
    assert listed is not None
    offered = re.findall(r'"([\w.]+)"', listed[1])
    assert len(offered) == len(set(offered))
    assert set(offered) == {kind.value for kind in SignalKind} - READ_ONLY_BY_THE_SENSORS
