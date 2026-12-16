"""Keep observation authority and route-table writes at reviewed decision sites."""

import ast
from pathlib import Path

import pytest

from tests.source_roots import python_sources

APP = Path(__file__).resolve().parents[1] / "app"
pytestmark = pytest.mark.security_foundation


def _scan(source, module):
    tree = ast.parse(source)
    bindings = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                bindings[name] = alias.name if alias.asname else name
        elif isinstance(node, ast.ImportFrom):
            origin = node.module or ""
            if node.level:
                origin = ".".join([*module.split(".")[: -node.level], *origin.split(".")]).rstrip(
                    "."
                )
            for alias in node.names:
                bindings[alias.asname or alias.name] = f"{origin}.{alias.name}"

    def dotted(node):
        if isinstance(node, ast.Name):
            return bindings.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return f"{dotted(node.value)}.{node.attr}"
        return ""

    sites, writes = set(), set()

    def visit(node, scope=(), local=False):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = scope + (("<locals>",) if local else ()) + (node.name,)
            local = not isinstance(node, ast.ClassDef)
        if isinstance(node, ast.Call) and dotted(node.func) in (
            "app.services.admission_observer.record",
            "app.services.cost_admission.record",
            "app.services.ratelimit.record",
            "parser_runner.observer.record",
        ):
            sites.add(f"{module}.{'.'.join(scope) or '<module>'}")
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else (node.target,)
            if isinstance(node, (ast.AnnAssign, ast.AugAssign))
            else ()
        )
        if any(
            isinstance(part, ast.Attribute) and part.attr == "routes"
            for target in targets
            for part in ast.walk(target)
        ):
            writes.add(f"{module}:{node.lineno}")
        for child in ast.iter_child_nodes(node):
            visit(child, scope, local)

    visit(tree)
    return sites, writes


@pytest.mark.parametrize(
    "imports, call",
    [
        ("from app.services.admission_observer import record", "record"),
        ("from app.services.admission_observer import record as observe", "observe"),
        ("from app.services import admission_observer", "admission_observer.record"),
        ("from app.services import admission_observer as observer", "observer.record"),
        ("import app.services.admission_observer", "app.services.admission_observer.record"),
        ("import app.services.admission_observer as observer", "observer.record"),
        ("from app.services.cost_admission import record", "record"),
        ("from app.services import cost_admission as admission", "admission.record"),
        ("import app.services.cost_admission as admission", "admission.record"),
        ("from app.services.ratelimit import record", "record"),
        ("from app.services import ratelimit as admission", "admission.record"),
    ],
)
def test_bare_endpoint_observer_call_is_rejected(imports, call):
    from tests.route_policy_evidence import REVIEWED_DECISION_SITES

    source = f"""
{imports}
from app.services.cost_admission import admit_anonymous, run_kdf
async def endpoint():
    if False:
        await admit_anonymous(None)
        await run_kdf(lambda: 1)
    {call}("anonymous.global")
    {call}("kdf.process")
"""
    sites, _ = _scan(source, "app.api.synthetic")
    assert sites - REVIEWED_DECISION_SITES == {"app.api.synthetic.endpoint"}


@pytest.mark.parametrize(
    "statement",
    [
        "router.routes += (late,)",
        "router.routes = [late]",
        "router.routes: list = []",
        "other, router.routes = None, []",
    ],
)
def test_route_table_assignment_is_detected(statement):
    _, writes = _scan(statement, "app.api.synthetic")
    assert writes == {"app.api.synthetic:1"}


def test_every_observer_call_is_at_a_reviewed_decision_site():
    from tests.route_policy_evidence import REVIEWED_DECISION_SITES

    sites = set()
    runner = APP.parent / "parser_runner"
    for path, module in (
        *python_sources(APP.parent),
        *(
            (p, ".".join(p.relative_to(APP.parent).with_suffix("").parts))
            for p in sorted(runner.rglob("*.py"))
        ),
    ):
        found, _ = _scan(path.read_text(), module)
        sites.update(found)
    assert sites == REVIEWED_DECISION_SITES, (
        f"Unreviewed observer sites: {sites - REVIEWED_DECISION_SITES}; "
        f"stale reviewed sites: {REVIEWED_DECISION_SITES - sites}"
    )


def test_route_tables_are_only_assigned_by_the_freezer():
    writes = set()
    for path, module in python_sources(APP.parent):
        if module != "app.route_freeze":
            _, found = _scan(path.read_text(), module)
            writes.update(found)
    assert not writes, f"Route-table assignment outside the freezer: {sorted(writes)}"


def test_runtime_policy_has_no_membership_union_resolver():
    forbidden = {"resolve_flags", "is_flag_enabled", "plan_disabled_features"}
    violations = []
    for path, _ in python_sources(APP.parent):
        if path.name == "route_policy.py":
            continue  # generated historical review prose is not executable authority
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in forbidden:
                violations.append(f"{path}:{node.lineno}: legacy resolver")
            elif isinstance(node, ast.Call):
                name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else None
                )
                if name in forbidden:
                    violations.append(f"{path}:{node.lineno}: union decision")
    assert not violations, "\n".join(violations)
