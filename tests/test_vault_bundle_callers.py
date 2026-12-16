"""Only ``grant_context`` may read a vault bundle before its key-commitment check.

Everything else goes through ``resolve_vault_bundle_for_family`` (which refuses a grant bundle the
request has not checked) or ``open_family_cipher`` (which checks it). A new caller of the raw
openers would skip the check."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.source_roots import python_sources

RAW_OPENERS = {"_resolve_raw_bundle", "_open_grant_with_path_fallback"}
ALLOWED = {Path("app/security/grant_context.py")}
ROOT = Path(__file__).resolve().parent.parent


def _references(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in RAW_OPENERS:
            found.add(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in RAW_OPENERS:
            found.add(node.attr)
        elif isinstance(node, ast.alias) and node.name in RAW_OPENERS:
            found.add(node.name)
    return found


def test_only_grant_context_reads_an_unchecked_vault_bundle() -> None:
    offenders = {}
    for path, _ in python_sources(ROOT):
        rel = path.relative_to(ROOT)
        if rel in ALLOWED:
            continue
        names = _references(path)
        if names:
            offenders[str(rel)] = sorted(names)
    assert offenders == {}


def test_the_gate_sees_the_raw_openers_where_they_live() -> None:
    assert _references(ROOT / "app/security/grant_context.py") == RAW_OPENERS
