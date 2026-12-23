"""Realm guard: the shared MCP core and the two realm packages never import across realms."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.edition import HOSTED_IMPORT_ROOT, extension_tests

ROOT = Path(__file__).resolve().parent.parent

# Package dir -> modules its files may not import. An entry matches the module itself and
# everything beneath it; a trailing ``*`` also matches siblings (``app.api.admin*`` covers
# ``app.api.admin_mcp``).
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "app/mcp": (
        "app.api.admin*",
        "app.services.secops",
        "app.api.v1",
        "app.mcp_patient",
        "app.deps",  # drags in secops; realms hand the core what it needs
    ),
    "app/mcp_patient": ("app.api.admin*", "app.services.secops"),
}
# The hosted extension's realm package and the rules naming it, where the tree has them.
try:
    _HOSTED_FORBIDDEN = extension_tests("mcp_realm_rules").FORBIDDEN
except ImportError:
    _HOSTED_FORBIDDEN = {}
for _package, _modules in _HOSTED_FORBIDDEN.items():
    FORBIDDEN[_package] = FORBIDDEN.get(_package, ()) + _modules


def _imported_modules(source: str, package: str) -> set[str]:
    """Every absolute module name a file imports (relative imports resolved)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = parts[: len(parts) - (node.level - 1)]
                module = ".".join([*base, node.module] if node.module else base)
            else:
                module = node.module or ""
            found.add(module)
            # ``from app import mcp_patient`` imports the submodule.
            found.update(f"{module}.{a.name}" for a in node.names)
    return found


def _matches(module: str, rule: str) -> bool:
    if rule.endswith("*"):
        return module.startswith(rule[:-1])
    return module == rule or module.startswith(f"{rule}.")


def _violations(source: str, package: str, forbidden: tuple[str, ...]) -> list[str]:
    return sorted(
        m for m in _imported_modules(source, package) if any(_matches(m, f) for f in forbidden)
    )


def test_guard_detects_a_crossing() -> None:
    bad = (
        "from app.api.admin_mcp import x\n"
        "import app.services.secops.rules\n"
        "from app import mcp_patient\n"
    )
    found = set(_violations(bad, "app.mcp", FORBIDDEN["app/mcp"]))
    assert {"app.api.admin_mcp", "app.mcp_patient", "app.services.secops.rules"} <= found
    rel = "from app.api import admin_mcp\n"
    assert "app.api.admin_mcp" in _violations(rel, "app.mcp_patient", FORBIDDEN["app/mcp_patient"])
    deps = "from app.deps import get_redis\nfrom app import deps\n"
    assert "app.deps" in _violations(deps, "app.mcp", FORBIDDEN["app/mcp"])
    ok = "from app.mcp.http import z\n"
    assert _violations(ok, "app.mcp_patient", FORBIDDEN["app/mcp_patient"]) == []


def test_realm_packages_never_cross() -> None:
    offenders: list[str] = []
    for rel, forbidden in FORBIDDEN.items():
        base = ROOT / rel
        if not base.is_dir():
            continue  # a realm package that does not exist yet passes vacuously
        for path in sorted(base.rglob("*.py")):
            module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            module = module.removeprefix(HOSTED_IMPORT_ROOT.replace("/", ".") + ".")
            package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
            package = package.removesuffix(".__init__")
            for bad in _violations(path.read_text(encoding="utf-8"), package, forbidden):
                offenders.append(f"{path.relative_to(ROOT)} imports {bad}")
    assert not offenders, "\n".join(offenders)


def _private_uses(source: str, package: str) -> list[str]:
    """Underscore names a file takes from modules outside its own package."""
    tree = ast.parse(source)
    outside: set[str] = set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module != package:
            if (node.module or "").startswith(f"{package}."):
                continue
            for alias in node.names:
                outside.add(alias.asname or alias.name)
                if alias.name.startswith("_"):
                    found.add(f"{node.module}.{alias.name}")
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in outside
            and node.attr.startswith("_")
        ):
            found.add(f"{node.value.id}.{node.attr}")
    return sorted(found)


def test_patient_realm_uses_no_private_names() -> None:
    """The connector reads and writes through shared functions, never another module's internals."""
    bad = "from app.api import records\nfrom app.api.records import _to_out\nrecords._list()\n"
    assert _private_uses(bad, "app.mcp_patient") == ["app.api.records._to_out", "records._list"]
    offenders = [
        f"{path.relative_to(ROOT)} uses {name}"
        for path in sorted((ROOT / "app/mcp_patient").rglob("*.py"))
        for name in _private_uses(path.read_text(encoding="utf-8"), "app.mcp_patient")
    ]
    assert not offenders, "\n".join(offenders)
