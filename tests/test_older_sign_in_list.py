"""tests/older_sign_in.txt names the tests still on the older password mode, and only shrinks."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.conftest import OLDER_SIGN_IN

TESTS = Path(__file__).parent
# Lower this when tests leave the list. Never raise it.
MOST_ENTRIES = 1383


def test_the_list_only_shrinks():
    assert len(OLDER_SIGN_IN) <= MOST_ENTRIES


def test_every_entry_names_a_test():
    gone = []
    for entry in sorted(OLDER_SIGN_IN):
        file, _, name = entry.partition("::")
        tree = ast.parse((TESTS / file).read_text()) if (TESTS / file).exists() else ast.Module([])
        functions = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        if not functions or (name and name not in functions):
            gone.append(entry)
    assert not gone, gone
