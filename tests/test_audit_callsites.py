"""Reviewed audit writer provenance and direct-constructor bypass gate."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from tests.edition import HOSTED_SNAPSHOTS
from tests.source_roots import python_sources

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "tests/snapshots/audit-writers.json"
# The extension's writers are reviewed beside its own tests, present only in the full tree.
HOSTED_SNAPSHOT = HOSTED_SNAPSHOTS / "audit-writers.json" if HOSTED_SNAPSHOTS else None
CONSTRUCTORS = {
    ("app/audit/log.py", "record_audit"),
    ("app/services/moveout.py", "_copy_audit_row"),
}
AUDIT_MODELS = {"app.models.audit.AuditLog", "app.models.AuditLog"}
AUDIT_TABLES = {*(f"{model}.__table__" for model in AUDIT_MODELS), "audit_logs"}


def reviewed_writers() -> list[dict]:
    rows = json.loads(SNAPSHOT.read_text())
    if HOSTED_SNAPSHOT is not None and HOSTED_SNAPSHOT.exists():
        rows += json.loads(HOSTED_SNAPSHOT.read_text())
    return rows


def scan_source(source: str, path: str) -> tuple[list[dict], list[tuple[str, str]]]:
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                aliases[item.asname or item.name] = f"{node.module}.{item.name}"
        elif isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split(".")[0]] = (
                    item.name if item.asname else item.name.split(".")[0]
                )
    writers, constructors = [], []

    def resolve(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            if node.attr == "__tablename__" and resolve(node.value) in AUDIT_MODELS:
                return "audit_logs"
            if node.attr == "name" and resolve(node.value) in AUDIT_TABLES:
                return "audit_logs"
            return f"{resolve(node.value)}.{node.attr}"
        if isinstance(node, ast.Constant) and node.value == "audit_logs":
            return "audit_logs"
        if isinstance(node, ast.Subscript) and resolve(node.slice) == "audit_logs":
            if isinstance(node.value, ast.Attribute) and node.value.attr == "tables":
                return "audit_logs"
        if isinstance(node, ast.Call):
            target = resolve(node.func)
            receiver, _, method = target.rpartition(".")
            if method == "alias" and receiver in AUDIT_TABLES:
                return "audit_logs"
            if target.startswith("sqlalchemy.") and node.args:
                argument = resolve(node.args[0])
                if method in ("table", "Table"):
                    return argument
                if method in ("alias", "aliased") and argument in AUDIT_MODELS | AUDIT_TABLES:
                    return argument
        return ""

    class Walker(ast.NodeVisitor):
        scope: list[str] = []

        def visit_FunctionDef(self, node):
            enclosing_aliases = aliases.copy()
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()
            aliases.clear()
            aliases.update(enclosing_aliases)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, node):
            value = resolve(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name) and value:
                    aliases[target.id] = value
            self.generic_visit(node)

        def visit_AnnAssign(self, node):
            value = resolve(node.value)
            if isinstance(node.target, ast.Name) and value:
                aliases[node.target.id] = value
            self.generic_visit(node)

        def visit_Call(self, node):
            target = resolve(node.func)
            if target == "app.audit.log.record_audit":
                keywords = {
                    k.arg: " ".join(ast.get_source_segment(source, k.value).split())
                    for k in node.keywords
                }
                arguments = {
                    k: v for k, v in keywords.items() if k in ("resource", "reason", "details")
                }
                # Source expressions pin provenance without Python-version formatting
                # drift. A wrapper's changed inputs still require reviewing its callers.
                context = [
                    k.value for k in node.keywords if k.arg in ("resource", "reason", "details")
                ]
                context = [
                    value
                    for value in context
                    if not isinstance(value, ast.Constant) or value.value is not None
                ]
                if not context:
                    argument_class = "identity"
                elif all(isinstance(value, ast.Constant) for value in context):
                    argument_class = "fixed"
                elif any(isinstance(value, ast.Name) for value in context):
                    argument_class = "forwarded"
                else:
                    argument_class = "dynamic"
                writers.append(
                    {
                        "path": path,
                        "function": ".".join(self.scope),
                        "action": keywords.get("action"),
                        "arguments": arguments,
                        "argument_class": argument_class,
                    }
                )
            elif target in AUDIT_MODELS:
                constructors.append((path, ".".join(self.scope)))
            elif target.rsplit(".", 1)[-1] in ("insert", "update"):
                receiver = target.rsplit(".", 1)[0]
                table = resolve(node.args[0]) if node.args else ""
                if receiver in AUDIT_TABLES or (
                    target.startswith("sqlalchemy.") and table in AUDIT_MODELS | AUDIT_TABLES
                ):
                    # Core writes have no constructor exception, even in the writer
                    # module: each must go through its sanitization policy first.
                    constructors.append((path, "<Core audit write>"))
            self.generic_visit(node)

    Walker().visit(tree)
    return writers, constructors


def assert_reviewed(writers, constructors, reviewed):
    assert all(site in CONSTRUCTORS for site in constructors), (
        "Unreviewed audit write or constructor"
    )
    expected = [{k: v for k, v in item.items() if k != "classification"} for item in reviewed]

    # A multiset catches two otherwise identical calls in one enclosing function.
    def key(item):
        return json.dumps(item, sort_keys=True)

    assert sorted(map(key, writers)) == sorted(map(key, expected)), "Audit writer inventory changed"
    assert all(item["classification"] in ("I", "F", "D", "U") for item in reviewed)


def test_complete_audit_writer_inventory_and_constructor_gate():
    writers, constructors = [], []
    for path, _ in python_sources(ROOT):
        calls, direct = scan_source(path.read_text(), path.relative_to(ROOT).as_posix())
        writers.extend(calls)
        constructors.extend(direct)
    reviewed = [item for item in reviewed_writers() if (ROOT / item["path"]).exists()]
    assert_reviewed(writers, constructors, reviewed)


def test_scanner_records_nested_quote_fstring_as_source_text():
    source = """
from app.audit.log import record_audit
async def existing(session):
    await record_audit(
        session,
        action=AuditAction.admin_erasure_retry,
        resource=f"erasure{('-side-effect' if effect else '')}:{request_id}",
        reason="Action recorded.",
        details=AuditDetails(
            related_ids=(request_id,),
        ),
    )
"""
    writers, constructors = scan_source(source, "app/existing.py")
    assert constructors == []
    assert len(writers) == 1
    assert writers[0]["action"] == "AuditAction.admin_erasure_retry"
    assert writers[0]["arguments"] == {
        "resource": '''f"erasure{('-side-effect' if effect else '')}:{request_id}"''',
        "reason": '"Action recorded."',
        "details": "AuditDetails( related_ids=(request_id,), )",
    }


def test_scanner_rejects_new_aliased_writer_and_constructor():
    source = """
from app.audit.log import record_audit as write
from app.models.audit import AuditLog as Row
import app.audit.log as audit
import app.models.audit as models
async def unexpected(session):
    await write(session, action=event, reason=untrusted)
    await audit.record_audit(session, action=other)
    Row(reason=untrusted)
    models.AuditLog(reason=untrusted)
"""
    writers, constructors = scan_source(source, "app/new_writer.py")
    assert len(writers) == 2 and len(constructors) == 2
    with pytest.raises(AssertionError, match="constructor"):
        assert_reviewed(writers, constructors, [])
    with pytest.raises(AssertionError, match="inventory"):
        assert_reviewed(writers, [], [])


def test_scanner_pins_argument_class_and_reexported_constructor_alias():
    source = """
from app.audit.log import record_audit as write
from app.models import AuditLog as Row
async def existing(session):
    await write(session, action=event, reason=purpose)
    Row(reason=purpose)
"""
    writers, constructors = scan_source(source, "app/forwarder.py")
    assert constructors == [("app/forwarder.py", "existing")]
    assert writers[0]["argument_class"] == "forwarded"
    reviewed = [{**writers[0], "argument_class": "identity", "classification": "I"}]
    with pytest.raises(AssertionError, match="inventory"):
        assert_reviewed(writers, [], reviewed)


@pytest.mark.parametrize(
    "setup,expression",
    [
        ("Row = AuditLog", "Row(reason=raw)"),
        ("Row = AuditLog; Alias = Row", "Alias(reason=raw)"),
        ("Row: object = AuditLog", "Row(reason=raw)"),
        ("", "insert(AuditLog).values(reason=raw)"),
        ("", "update(AuditLog).values(reason=raw)"),
        ("", "insert(AuditLog.__table__).values(reason=raw)"),
        ("", "update(AuditLog.__table__).values(reason=raw)"),
        ("", "AuditLog.__table__.insert().values(reason=raw)"),
        ("", "AuditLog.__table__.update().values(reason=raw)"),
        ("Row = AuditLog", "insert(Row).values(reason=raw)"),
        ("Row = AuditLog", "update(Row).values(reason=raw)"),
        ("TableAlias = AuditLog.__table__", "insert(TableAlias).values(reason=raw)"),
        ("TableAlias = AuditLog.__table__", "TableAlias.update().values(reason=raw)"),
        ("TableAlias = table('audit_logs')", "insert(TableAlias).values(reason=raw)"),
        ("TableAlias = Table('audit_logs', metadata)", "update(TableAlias).values(reason=raw)"),
        ("", "insert(table('audit_logs')).values(reason=raw)"),
        ("", "update(Table('audit_logs', metadata)).values(reason=raw)"),
        ("", "insert('audit_logs').values(reason=raw)"),
        ("", "update('audit_logs').values(reason=raw)"),
        ("audit_table = metadata.tables['audit_logs']", "audit_table.insert()"),
        ("TableAlias = table(AuditLog.__tablename__)", "TableAlias.update()"),
        ("name = AuditLog.__tablename__; TableAlias = table(name)", "TableAlias.insert()"),
        ("TableAlias = table(AuditLog.__table__.name)", "TableAlias.update()"),
        (
            "TableAlias = AuditLog.__table__.alias('history')",
            "update(TableAlias).values(reason=raw)",
        ),
        (
            "from sqlalchemy import alias; TableAlias = alias(AuditLog.__table__)",
            "insert(TableAlias).values(reason=raw)",
        ),
        (
            "from sqlalchemy.orm import aliased; Row = aliased(AuditLog)",
            "update(Row).values(reason=raw)",
        ),
        ("write = AuditLog.__table__.insert", "write().values(reason=raw)"),
        ("Row = Alias = AuditLog", "update(Alias).values(reason=raw)"),
        ("write = insert; Row = AuditLog", "write(Row).values(reason=raw)"),
        ("import sqlalchemy as sa", "sa.update(AuditLog).values(reason=raw)"),
        (
            "from sqlalchemy.dialects.postgresql import insert as upsert",
            "upsert(AuditLog).values(reason=raw)",
        ),
        (
            "from app.models import AuditLog as Row",
            "update(Row.__table__).values(reason=raw)",
        ),
        (
            "def unrelated():\n    Row = User\nRow = AuditLog",
            "Row(reason=raw)",
        ),
        (
            "Row = AuditLog\ndef unrelated():\n    Row = User",
            "Row(reason=raw)",
        ),
    ],
)
def test_scanner_rejects_core_audit_writes_and_assignment_aliases(setup, expression):
    source = f"""
from app.models.audit import AuditLog
from sqlalchemy import insert, update, table, Table
{setup}
async def unexpected(session):
    await session.execute({expression})
"""
    writers, constructors = scan_source(source, "app/new_writer.py")
    with pytest.raises(AssertionError, match="audit (constructor|write)"):
        assert_reviewed(writers, constructors, [])


def test_scanner_rejects_core_bypass_even_inside_an_allowed_constructor():
    source = """
from sqlalchemy import insert
from app.models.audit import AuditLog
async def record_audit(session):
    await session.execute(insert(AuditLog).values(reason=raw))
"""
    writers, constructors = scan_source(source, "app/audit/log.py")
    with pytest.raises(AssertionError, match="audit write"):
        assert_reviewed(writers, constructors, [])


def test_scanner_allows_unrelated_core_writes_and_read_queries():
    source = """
from sqlalchemy import insert, update, table, select
from app.models.audit import AuditLog
from app.models.user import User
Row = AuditLog
TableAlias = Row.__table__
async def existing(session):
    await session.execute(insert(User).values(display_name=value))
    await session.execute(update(table('other_logs')).values(reason=value))
    await session.execute(select(TableAlias))
"""
    writers, constructors = scan_source(source, "app/other.py")
    assert_reviewed(writers, constructors, [])
