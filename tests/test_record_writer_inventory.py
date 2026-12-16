"""Every medical-record write goes through ``app.services.records``.

The AST discovers, independently of receiver names, each function that:
- constructs a ``MedicalRecord`` (through any import alias) or issues ORM/Core INSERT/UPDATE
  against it;
- assigns a record-only column (``concept_ciphertext`` / ``date_precision`` /
  ``occurred_year``) anywhere;
- in a function that names ``MedicalRecord`` at all (including annotations), assigns ANY record
  column — the ``*_ciphertext`` columns and the date/coding columns — or calls ``setattr`` with
  a literal record column or a dynamic name.

Generic model-agnostic loops (backup restore's ``model(**row)``, DEK rotation's per-model
re-encryption) never name the record model and are covered by their own reviewed inventories
(``tests/test_crypto_write_inventory.py``). The result must equal the reviewed set below; a new
writer elsewhere fails here until it is routed through the shared writer or reviewed."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.edition import HOSTED_SOURCE

ROOT = Path(__file__).resolve().parents[1]
RECORD_ONLY_COLUMNS = {"concept_ciphertext", "date_precision", "occurred_year"}
RECORD_COLUMNS = RECORD_ONLY_COLUMNS | {
    "title_ciphertext",
    "body_ciphertext",
    "details_ciphertext",
    "occurred_on",
    "occurred_on_approximate",
    "ended_on",
    "code_system",
}

# Reviewed writers: the shared writer's own functions, plus narrow reviewed exceptions.
REVIEWED = {
    "app.services.records.create_record": "the one constructor (date/coding/content rules)",
    "app.services.records.update_record": "the one PATCH core (validated scalar apply)",
    "app.services.records.write_record_content": "the one content encryptor (record AAD)",
    # (app.export.portable.apply_portable_import used to be listed here: it names MedicalRecord,
    # records go through import_record, and its own assignment was an imported CalendarEvent's
    # title_ciphertext. It no longer assigns any such column, so the entry was stale.)
    # Zero-standing-key custody. The fold's generic per-table loop re-seals a record's one-way
    # (public vault key) ciphertext under the granted keys in place: the same plaintext and
    # AAD, so no date, coding or content rule applies (the DEK-rotation precedent).
    "app.security.boundary._fold_vault_batches_with_cipher": (
        "in-place re-seal of one-way ciphertext; same plaintext and AAD"
    ),
    # Names MedicalRecord only to read a source's privacy flag; its assignments re-seal a
    # latched document, lab panel/result, hub and event, never a record column.
    "app.services.private_egress.retire_source_egress": (
        "reads the record flag; re-seals other sources' columns only"
    ),
}


def _qualified(root: Path, path: Path) -> str:
    return ".".join(path.relative_to(root.parent).with_suffix("").parts)


def discover_record_writes(root: Path) -> set[str]:
    found: set[str] = set()
    for path in root.rglob("*.py"):
        _discover_module(_qualified(root, path), ast.parse(path.read_text()), found)
    return found


def _discover_module(module: str, tree: ast.Module, found: set[str]) -> None:
    aliases = {"MedicalRecord"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.models.record":
            aliases.update(a.asname or a.name for a in node.names if a.name == "MedicalRecord")

    def is_record(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id in aliases

    def writes(node: ast.AST, record_context: bool) -> bool:
        columns = RECORD_COLUMNS if record_context else RECORD_ONLY_COLUMNS
        if isinstance(node, ast.Call):
            func = node.func
            if is_record(func):
                return True
            if (
                isinstance(func, ast.Name)
                and func.id in {"update", "insert"}
                and node.args
                and is_record(node.args[0])
            ):
                return True
            if (
                isinstance(func, ast.Attribute)
                and func.attr in {"update", "insert"}
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "__table__"
                and is_record(func.value.value)
            ):
                return True
            if isinstance(func, ast.Name) and func.id == "setattr" and len(node.args) >= 2:
                name = node.args[1]
                if isinstance(name, ast.Constant):
                    return name.value in columns
                return record_context  # a dynamic column name on a record
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            return any(isinstance(t, ast.Attribute) and t.attr in columns for t in targets)
        return False

    def visit(node: ast.AST, scope: tuple[str, ...], record_context: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
            record_context = record_context or any(is_record(n) for n in ast.walk(node))
        elif isinstance(node, ast.ClassDef):
            scope = (*scope, node.name)
        elif scope and writes(node, record_context):
            found.add(".".join((module, *scope)))
        for child in ast.iter_child_nodes(node):
            visit(child, scope, record_context)

    visit(tree, (), False)


def assert_record_writers_reviewed(*roots: Path) -> None:
    discovered = set().union(*(discover_record_writes(root) for root in roots if root.is_dir()))
    unreviewed = sorted(discovered - REVIEWED.keys())
    assert not unreviewed, f"unreviewed record writers: {unreviewed}"
    stale = sorted(REVIEWED.keys() - discovered)
    assert not stale, f"stale reviewed record writers: {stale}"


def test_every_record_writer_is_the_shared_writer():
    # The hosted extension writes records too (the demo seeder), where the tree has it.
    assert_record_writers_reviewed(ROOT / "app", *([ROOT / HOSTED_SOURCE] if HOSTED_SOURCE else []))


@pytest.mark.parametrize(
    ("source", "name"),
    [
        (
            "from app.models.record import MedicalRecord as Row\n"
            "def insert(session):\n"
            "    session.add(Row(title_ciphertext=b''))\n",
            "app.rogue.insert",
        ),
        ("def touch(row):\n    setattr(row, 'occurred_year', 2015)\n", "app.rogue.touch"),
        ("def recode(row, blob):\n    row.concept_ciphertext = blob\n", "app.rogue.recode"),
        (
            "from app.models.record import MedicalRecord\n"
            "def retitle(row: MedicalRecord, blob):\n"
            "    row.title_ciphertext = blob\n",
            "app.rogue.retitle",
        ),
        (
            "from app.models.record import MedicalRecord\n"
            "def poke(row: MedicalRecord, key, value):\n"
            "    setattr(row, key, value)\n",
            "app.rogue.poke",
        ),
        (
            "from sqlalchemy import insert\n"
            "from app.models.record import MedicalRecord as R\n"
            "async def raw(session):\n"
            "    await session.execute(insert(R).values(title_ciphertext=b''))\n",
            "app.rogue.raw",
        ),
        (
            "from sqlalchemy import update\n"
            "from app.models.record import MedicalRecord\n"
            "async def bulk(session):\n"
            "    await session.execute(update(MedicalRecord).values(date_precision='day'))\n",
            "app.rogue.bulk",
        ),
        (
            "from app.models.record import MedicalRecord\n"
            "async def core(session):\n"
            "    await session.execute(MedicalRecord.__table__.insert().values())\n",
            "app.rogue.core",
        ),
    ],
)
def test_gate_rejects_unreviewed_record_writers(tmp_path, source, name):
    root = tmp_path / "app"
    root.mkdir()
    (root / "rogue.py").write_text(source)
    assert name in discover_record_writes(root)
    with pytest.raises(AssertionError, match=name.replace(".", r"\.")):
        assert_record_writers_reviewed(root)
