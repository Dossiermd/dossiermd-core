"""Producer gate: output formats are written only through their encoders.

This is a guard against accidental new producer patterns, not a proof about arbitrary
dynamic code: unresolved dynamic access to a tracked sink is itself a violation. It covers
ZIP writers, Content-Disposition headers, generated markup and CSV cells; the browser twin is
``frontendEncodingViolations`` in ``web/src/lib/outputEncoding.test.ts``.

Diagnostics are ``path:qualname:line:REASON`` with fixed reason codes, never source text.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.edition import hosted_cases

pytestmark = pytest.mark.security_foundation

ROOT = Path(__file__).resolve().parents[1]

ZIP_ENCODER = ("app/services/output_encoding.py", "ZipEntries")
# The admitted async ZIP sink. It alone constructs the write-mode archive of
# an admitted build and drives it on the slot's ZIP worker; its name rules are ZipNames'.
ZIP_ASYNC_ENCODER = ("app/services/zip_build.py", "AsyncZipWriter")
ZIP_ASYNC_CONSTRUCTOR = ("app/services/zip_build.py", "AsyncZipWriter._archive")
# The four patient-data ZIP builders. Each writes through one AsyncZipWriter (or, for a
# synchronous owner, hands its own archive to one ZipEntries); only these may construct
# an AsyncZipWriter, so a new builder cannot skip review (or admission).
# clean_collection_images rebuilds a shared collection ZIP with each image's
# metadata removed, under its own build_entrance slot.
ZIP_WRITE_OWNERS = frozenset(
    {
        ("app/services/share_link.py", "zip_documents"),
        ("app/services/share_link.py", "clean_collection_images"),
        ("app/export/portable.py", "build_portable_archive"),
        ("app/backup/archive.py", "create_backup_archive"),
    }
)
# Reviewed non-patient writers: repository brand assets and the synthetic production-profile
# backup corpus. ``True`` = every ZipInfo carries a
# literal date_time, so the build is reproducible.
STATIC_ZIP_EXCEPTIONS = {
    ("scripts/build_brand.py", "main"): True,
    ("scripts/generate_backup_corpus.py", "write_largest"): False,
}
# Reviewed builders in another language whose embedded Python is scanned too: path -> pattern
# whose first group is the Python source.
EMBEDDED_PYTHON: dict[str, re.Pattern[str]] = {}
# The hosted edition's reviewed builders are named in a private module, and join only when
# the extension is loaded.
if (_hosted := hosted_cases("format_encoding_cases")) is not None:
    STATIC_ZIP_EXCEPTIONS |= _hosted.STATIC_ZIP_EXCEPTIONS
    EMBEDDED_PYTHON |= _hosted.EMBEDDED_PYTHON

_ZIP_MODULES = frozenset({"zipfile", "pyzipper"})
_ZIP_CLASSES = frozenset({"ZipFile", "AESZipFile", "PyZipFile"})
_WRITE_MODES = frozenset({"w", "a", "x"})


def repository_sources(root: Path) -> dict[str, str]:
    """Application and build-script Python, plus Python embedded in a reviewed builder."""
    sources = {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for base in ("app", "scripts")
        for path in sorted((root / base).rglob("*.py"))
    }
    for rel, pattern in EMBEDDED_PYTHON.items():
        for i, match in enumerate(pattern.finditer((root / rel).read_text(encoding="utf-8"))):
            sources[f"{rel}#python" + (f"{i}" if i else "")] = match.group(1)
    return sources


def _literal_mode(call: ast.Call, position: int) -> str | None | bool:
    """The literal mode string, None when absent (read), False when not a literal."""
    node = call.args[position] if len(call.args) > position else None
    for keyword in call.keywords:
        if keyword.arg == "mode":
            node = keyword.value
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return False


def _dynamic_arguments(call: ast.Call) -> bool:
    return any(isinstance(a, ast.Starred) for a in call.args) or any(
        k.arg is None for k in call.keywords
    )


def _target_key(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


class _ZipScan(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.stack: list[str] = []
        self.modules: set[str] = set()
        self.ctors: set[str] = set()
        self.tracked: list[set[str]] = [set()]
        # Write-mode archives: their only permitted use is ``ZipEntries(<archive>)``.
        self.archives: list[set[str]] = [set()]
        self.class_archives: list[set[str]] = []
        self.allowed: set[int] = set()
        self.shutil_modules: set[str] = set()
        self.make_archive: set[str] = set()
        self.found: list[tuple[str, int, str]] = []
        self.owners_seen: set[str] = set()
        self.writers_seen: set[str] = set()
        self.zipinfo_unpinned: set[str] = set()

    @property
    def qualname(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _flag(self, node: ast.AST, code: str) -> None:
        self.found.append((self.qualname, getattr(node, "lineno", 0), code))

    def _is_ctor(self, func: ast.expr) -> bool:
        if isinstance(func, ast.Name):
            return func.id in self.ctors
        return (
            isinstance(func, ast.Attribute)
            and func.attr in _ZIP_CLASSES
            and isinstance(func.value, ast.Name)
            and func.value.id in self.modules
        )

    def _is_zip_annotation(self, node: ast.expr | None) -> bool:
        if node is None:
            return False
        text = ast.unparse(node).strip("'\"")
        return text.split(".")[-1] in _ZIP_CLASSES and (
            "." not in text or text.split(".")[0] in self.modules
        )

    def _is_write_ctor(self, node: ast.expr) -> bool:
        if not (isinstance(node, ast.Call) and self._is_ctor(node.func)):
            return False
        mode = _literal_mode(node, 1)
        return mode is False or _dynamic_arguments(node) or bool(mode and set(mode) & _WRITE_MODES)

    def _track(self, target: ast.expr, value: ast.expr | None = None) -> None:
        key = _target_key(target)
        if key is None:
            return
        self.tracked[-1].add(key)
        if value is not None and self._is_write_ctor(value):
            self.allowed.add(id(value))
            if "." in key and self.class_archives:
                self.class_archives[-1].add(key)
            else:
                self.archives[-1].add(key)

    def _is_archive(self, node: ast.expr) -> bool:
        key = _target_key(node)
        if key is None:
            return False
        if "." in key:
            return bool(self.class_archives) and key in self.class_archives[-1]
        return any(key in scope for scope in self.archives)

    def _is_tracked(self, node: ast.expr) -> bool:
        key = _target_key(node)
        if key is not None and self.class_archives and key in self.class_archives[-1]:
            return True
        return key is not None and any(key in scope for scope in self.tracked)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name in _ZIP_MODULES:
                self.modules.add(alias.asname or alias.name)
            elif alias.name == "shutil":
                self.shutil_modules.add(alias.asname or alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module in _ZIP_MODULES:
            for alias in node.names:
                if alias.name in _ZIP_CLASSES:
                    self.ctors.add(alias.asname or alias.name)
        elif node.module == "shutil":
            for alias in node.names:
                if alias.name == "make_archive":
                    self.make_archive.add(alias.asname or alias.name)

    def _scope(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.tracked.append(set())
        self.archives.append(set())
        if isinstance(node, ast.ClassDef):
            # An archive stored on ``self`` in one method is still tracked in the others.
            stored: set[str] = set()
            for inner in ast.walk(node):
                pairs: list[tuple[ast.expr, ast.expr]] = []
                if isinstance(inner, ast.Assign):
                    pairs = [(t, inner.value) for t in inner.targets]
                elif isinstance(inner, ast.With | ast.AsyncWith):
                    pairs = [
                        (i.optional_vars, i.context_expr) for i in inner.items if i.optional_vars
                    ]
                for target, value in pairs:
                    key = _target_key(target)
                    if key and "." in key and self._is_write_ctor(value):
                        stored.add(key)
            self.class_archives.append(stored)
        else:
            for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                if self._is_zip_annotation(arg.annotation):
                    self.tracked[-1].add(arg.arg)
        self.generic_visit(node)
        if isinstance(node, ast.ClassDef):
            self.class_archives.pop()
        self.archives.pop()
        self.tracked.pop()
        self.stack.pop()

    visit_ClassDef = _scope
    visit_FunctionDef = _scope
    visit_AsyncFunctionDef = _scope

    def visit_Assign(self, node: ast.Assign) -> None:
        value = node.value
        if isinstance(value, ast.Call) and self._is_ctor(value.func):
            for target in node.targets:
                self._track(target, value)
        elif self._is_ctor(value) or (
            isinstance(value, ast.Attribute) and value.attr in _ZIP_CLASSES
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.ctors.add(target.id)
        self.generic_visit(node)

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call) and self._is_ctor(call.func) and item.optional_vars:
                self._track(item.optional_vars, call)
        self.generic_visit(node)

    visit_AsyncWith = visit_With

    def _visit_archive_name(self, node: ast.Name) -> None:
        if (
            isinstance(node.ctx, ast.Load)
            and id(node) not in self.allowed
            and self._is_archive(node)
        ):
            self._flag(node, "ZIP_ARCHIVE_ESCAPE")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            isinstance(node.ctx, ast.Load)
            and id(node) not in self.allowed
            and isinstance(node.value, ast.Name)
            and "." in (_target_key(node) or "")
            and self._is_archive(node)
        ):
            self._flag(node, "ZIP_ARCHIVE_ESCAPE")
            # The archive attribute itself is reported; do not visit ``self`` again.
        if node.attr == "writestr":
            self._flag(node, "ZIP_WRITE_OUTSIDE_ENTRIES")
        elif node.attr == "write" and self._is_tracked(node.value):
            self._flag(node, "ZIP_WRITE_OUTSIDE_ENTRIES")
        elif node.attr in {"_archive", "_zip"}:
            # ZipEntries' / AsyncZipWriter's own archive; only their classes may touch it.
            self._flag(node, "ZIP_ENTRIES_INTERNALS")
        elif (
            node.attr == "make_archive"
            and isinstance(node.value, ast.Name)
            and node.value.id in self.shutil_modules
        ):
            self._flag(node, "ZIP_WRITE_CONSTRUCTOR")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and node.id in self.make_archive:
            self._flag(node, "ZIP_WRITE_CONSTRUCTOR")
        self._visit_archive_name(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        is_entries = (isinstance(func, ast.Name) and func.id == "ZipEntries") or (
            isinstance(func, ast.Attribute) and func.attr == "ZipEntries"
        )
        if is_entries and len(node.args) == 1 and not node.keywords:
            self.allowed.add(id(node.args[0]))
        if (isinstance(func, ast.Name) and func.id == "AsyncZipWriter") or (
            isinstance(func, ast.Attribute) and func.attr == "AsyncZipWriter"
        ):
            self.writers_seen.add(self.qualname)
        if self._is_ctor(func):
            mode = _literal_mode(node, 1)
            if self._is_write_ctor(node) and id(node) not in self.allowed:
                # Chained (``ZipFile(p, "w").open(...)``) or passed on unnamed.
                self._flag(node, "ZIP_ARCHIVE_ESCAPE")
            if mode is False or _dynamic_arguments(node):
                self._flag(node, "ZIP_DYNAMIC_ACCESS")
            elif mode is not None and set(mode) & _WRITE_MODES:
                self.owners_seen.add(self.qualname)
                self._flag(node, "ZIP_WRITE_CONSTRUCTOR")
        if isinstance(func, ast.Attribute) and func.attr == "open" and self._is_tracked(func.value):
            mode = _literal_mode(node, 1)
            if mode is False or _dynamic_arguments(node):
                self._flag(node, "ZIP_DYNAMIC_ACCESS")
            elif mode is not None and set(mode) & _WRITE_MODES:
                self._flag(node, "ZIP_WRITE_OUTSIDE_ENTRIES")
        if isinstance(func, ast.Name) and func.id == "getattr" and node.args:
            attr = node.args[1] if len(node.args) > 1 else None
            if isinstance(attr, ast.Constant) and attr.value == "_archive":
                self._flag(node, "ZIP_ENTRIES_INTERNALS")
            elif isinstance(attr, ast.Constant) and attr.value == "make_archive":
                self._flag(node, "ZIP_WRITE_CONSTRUCTOR")
            elif isinstance(attr, ast.Constant) and attr.value in {"writestr", "write", "open"}:
                if attr.value == "writestr" or self._is_tracked(node.args[0]):
                    self._flag(node, "ZIP_WRITE_OUTSIDE_ENTRIES")
            elif self._is_tracked(node.args[0]):
                self._flag(node, "ZIP_DYNAMIC_ACCESS")
        if (isinstance(func, ast.Name) and func.id == "ZipInfo") or (
            isinstance(func, ast.Attribute) and func.attr == "ZipInfo"
        ):
            pinned = len(node.args) > 1 or any(k.arg == "date_time" for k in node.keywords)
            if not pinned:
                self.zipinfo_unpinned.add(self.qualname)
        self.generic_visit(node)


def _within(qualname: str, owner: str) -> bool:
    return qualname == owner or qualname.startswith(owner + ".")


# --- headers, markup and CSV ----------------------------------------------------

# Generated markup that must keep its text encoder, and the script envelope that must keep
# its ``</``/``<!--`` containment. Removing the helper from a registered producer fails.
MARKUP_PRODUCERS = {
    ("app/export/fhir.py", "_resource"): "markup_text",
    ("app/export/viewer.py", "render_index_html"): "markup_text",
    ("app/export/viewer.py", "_statement"): "script_envelope",
}
# Markdown, not markup: the archive README is a plain UTF-8 companion file.
MARKUP_NOT_HTML = frozenset({("app/export/portable.py", "_render_readme")})
# Repository-owned brand/SVG builders interpolate only repository constants.
STATIC_MARKUP_MODULES = frozenset({"scripts/build_brand.py"})
# The one CSV producer; both data writes encode every cell, only ``_HEADER`` is exempt.
CSV_PRODUCERS = frozenset({("app/services/measurement_export.py", "build_measurements_csv")})
# The one response that serves CSV bytes (its body comes from the CSV producer above).
CSV_RESPONDERS = frozenset({("app/api/measurement.py", "export_measurements_csv")})
# A regular expression's "(?P<name>" is a group, not a tag.
_TAG = re.compile(r"(?<!\(\?P)<[A-Za-z/]|<!--")


def _calls(node: ast.expr, name: str) -> bool:
    func = node.func if isinstance(node, ast.Call) else None
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name
    )


def _disposition_constant(value: object) -> bool:
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    return isinstance(value, str) and value.lower() == "content-disposition"


def _is_disposition_key(node: ast.expr | None, names: frozenset[str] = frozenset()) -> bool:
    if isinstance(node, ast.Name):
        return node.id in names
    return isinstance(node, ast.Constant) and _disposition_constant(node.value)


def _encoded_header(node: ast.expr | None) -> bool:
    """``content_disposition(...)``, or its ``.encode(...)`` for raw (bytes) headers."""
    if node is None:
        return False
    if _calls(node, "content_disposition"):
        return True
    return (
        _calls(node, "encode")
        and isinstance(node.func, ast.Attribute)
        and _calls(node.func.value, "content_disposition")
    )


def _tag_literal(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and bool(_TAG.search(node.value))
    )


def _encoded_markup(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) or _calls(node, "markup_text")


class _FormatScan(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.found: list[tuple[str, int, str]] = []
        self.csv_modules: set[str] = set()
        self.csv_writers: set[str] = set()
        # Response classes by local name: FileResponse/HTMLResponse and their import aliases.
        self.responses: dict[str, str] = {
            "FileResponse": "FileResponse",
            "HTMLResponse": "HTMLResponse",
        }
        self.bodies: dict[str, ast.AST] = {}
        # Local names bound to the literal "Content-Disposition" (str or bytes).
        self.disposition_names: frozenset[str] = frozenset()

    @property
    def qualname(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _flag(self, node: ast.AST, code: str) -> None:
        self.found.append((self.qualname, getattr(node, "lineno", 0), code))

    def visit_Module(self, node: ast.Module) -> None:
        self.disposition_names = frozenset(
            t.id
            for n in ast.walk(node)
            if isinstance(n, ast.Assign)
            and isinstance(n.value, ast.Constant)
            and _disposition_constant(n.value.value)
            for t in n.targets
            if isinstance(t, ast.Name)
        )
        self.generic_visit(node)

    def _key(self, node: ast.expr | None) -> bool:
        return _is_disposition_key(node, self.disposition_names)

    def _scope(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.bodies[self.qualname] = node
        self.generic_visit(node)
        self.stack.pop()

    visit_ClassDef = _scope
    visit_FunctionDef = _scope
    visit_AsyncFunctionDef = _scope

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "csv":
                self.csv_modules.add(alias.asname or alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name in {"FileResponse", "HTMLResponse"}:
                self.responses[alias.asname or alias.name] = alias.name
        if node.module == "csv":
            for alias in node.names:
                if alias.name in {"writer", "DictWriter"}:
                    self.csv_writers.add(alias.asname or alias.name)

    def visit_Dict(self, node: ast.Dict) -> None:
        for key, value in zip(node.keys, node.values, strict=True):
            if self._key(key) and not _encoded_header(value):
                self._flag(node, "UNENCODED_HEADER")
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if (
                isinstance(target, ast.Subscript)
                and self._key(target.slice)
                and not _encoded_header(node.value)
            ):
                self._flag(node, "UNENCODED_HEADER")
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        text = "".join(
            v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
        if _TAG.search(text) and any(
            isinstance(v, ast.FormattedValue) and not _calls(v.value, "markup_text")
            for v in node.values
        ):
            self._flag(node, "UNENCODED_MARKUP")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Mod) and _tag_literal(node.left):
            values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
            if not all(_encoded_markup(v) for v in values):
                self._flag(node, "UNENCODED_MARKUP")
        if isinstance(node.op, ast.Add):
            sides = (node.left, node.right)
            literal = [s for s in sides if isinstance(s, ast.Constant) and isinstance(s.value, str)]
            other = [s for s in sides if not isinstance(s, ast.Constant)]
            if (
                any(_TAG.search(s.value) for s in literal)
                and other
                and not all(_calls(s, "markup_text") or isinstance(s, ast.BinOp) for s in other)
            ):
                self._flag(node, "UNENCODED_MARKUP")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        local = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        response = self.responses.get(local)
        if response == "FileResponse" and (
            any(k.arg == "filename" for k in node.keywords) or len(node.args) > 5
        ):
            self._flag(node, "UNENCODED_HEADER")
        if response == "HTMLResponse":
            self._flag(node, "UNENCODED_HTML_SINK")
        if local.endswith("Response"):
            media = next((k.value for k in node.keywords if k.arg == "media_type"), None)
            if media is None and len(node.args) > 3:
                media = node.args[3]
            if isinstance(media, ast.Constant) and isinstance(media.value, str):
                kind = media.value.split(";")[0].strip().lower()
                if kind in {"text/html", "application/xhtml+xml", "image/svg+xml"}:
                    self._flag(node, "UNENCODED_HTML_SINK")
                elif kind == "text/csv":
                    self._flag(node, "UNREGISTERED_CSV_RESPONSE")
        if isinstance(func, ast.Attribute) and func.attr in {
            "append",
            "setdefault",
            "__setitem__",
            "add_header",
        }:
            if node.args and self._key(node.args[0]):
                value = node.args[1] if len(node.args) > 1 else None
                if not _encoded_header(value):
                    self._flag(node, "UNENCODED_HEADER")
            elif node.args and isinstance(node.args[0], ast.Tuple) and node.args[0].elts:
                pair = node.args[0].elts
                if self._key(pair[0]) and not (len(pair) > 1 and _encoded_header(pair[1])):
                    self._flag(node, "UNENCODED_HEADER")
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "format"
            and _tag_literal(func.value)
            and not all(_encoded_markup(a) for a in [*node.args, *(k.value for k in node.keywords)])
        ):
            self._flag(node, "UNENCODED_MARKUP")
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "join"
            and node.args
            and isinstance(node.args[0], ast.List | ast.Tuple)
            and any(_tag_literal(e) for e in node.args[0].elts)
            and not all(_encoded_markup(e) for e in node.args[0].elts)
        ):
            self._flag(node, "UNENCODED_MARKUP")
        if isinstance(func, ast.Attribute) and func.attr == "to_csv":
            self._flag(node, "UNREGISTERED_CSV_WRITER")
        constructs = (
            isinstance(func, ast.Attribute)
            and func.attr in {"writer", "DictWriter"}
            and isinstance(func.value, ast.Name)
            and func.value.id in self.csv_modules
        ) or (isinstance(func, ast.Name) and func.id in self.csv_writers)
        if constructs:
            self._flag(node, "UNREGISTERED_CSV_WRITER")
        if isinstance(func, ast.Attribute) and func.attr in {"writerow", "writerows"}:
            arg = node.args[0] if node.args else None
            header = isinstance(arg, ast.Name) and arg.id == "_HEADER"
            encoded = (
                func.attr == "writerow"
                and isinstance(arg, ast.ListComp)
                and _calls(arg.elt, "csv_cell")
            )
            if not (header or encoded):
                self._flag(node, "UNENCODED_CSV_CELL")
        self.generic_visit(node)


def _keeps(body: ast.AST, helper: str) -> bool:
    calls = [n for n in ast.walk(body) if isinstance(n, ast.Call)]
    if helper == "script_envelope":
        replaced = {
            n.args[0].value
            for n in calls
            if _calls(n, "replace") and n.args and isinstance(n.args[0], ast.Constant)
        }
        return {"</", "<!--"} <= replaced
    return any(_calls(n, helper) for n in calls)


def format_violations(sources: Mapping[str, str], *, partial: bool = False) -> list[str]:
    violations: list[str] = []
    if not partial:
        registered = {*MARKUP_PRODUCERS, *CSV_PRODUCERS, *CSV_RESPONDERS, *MARKUP_NOT_HTML}
        for path, qualname in sorted(registered):
            if path not in sources:
                violations.append(f"{path}:{qualname}:0:STALE_REGISTRATION")
    for path, source in sorted(sources.items()):
        violations.extend(_format_file_violations(path, source))
    return violations


# The two per-file scans are pure functions of one file's path and text (the registries they
# read are module constants), so they are cached: each mutant of the complete repository map
# re-parses only the file it changes. Both return immutable values.
@functools.cache
def _format_file_violations(path: str, source: str) -> tuple[str, ...]:
    violations: list[str] = []
    scan = _FormatScan()
    scan.visit(ast.parse(source))
    for qualname, line, code in scan.found:
        key = (path, qualname)
        if code == "UNENCODED_MARKUP" and (path in STATIC_MARKUP_MODULES or key in MARKUP_NOT_HTML):
            continue
        if code == "UNREGISTERED_CSV_WRITER" and key in CSV_PRODUCERS:
            continue
        if code == "UNREGISTERED_CSV_RESPONSE" and key in CSV_RESPONDERS:
            continue
        violations.append(f"{path}:{qualname}:{line}:{code}")
    for (owner_path, qualname), helper in MARKUP_PRODUCERS.items():
        if owner_path != path:
            continue
        body = scan.bodies.get(qualname)
        if body is None:
            violations.append(f"{path}:{qualname}:0:STALE_REGISTRATION")
        elif not _keeps(body, helper):
            violations.append(f"{path}:{qualname}:0:ENCODER_REMOVED")
    for owner_path, qualname in sorted(CSV_PRODUCERS | CSV_RESPONDERS | MARKUP_NOT_HTML):
        if owner_path == path and qualname not in scan.bodies:
            violations.append(f"{path}:{qualname}:0:STALE_REGISTRATION")
    return tuple(violations)


@functools.cache
def _zip_file_findings(path: str, source: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """The file's ZIP violations, and the owner/writer qualnames it defines."""
    violations: list[str] = []
    scan = _ZipScan(path)
    scan.visit(ast.parse(source))
    for qualname in sorted(scan.writers_seen):
        if (path, qualname) not in ZIP_WRITE_OWNERS:
            violations.append(f"{path}:{qualname}:0:ZIP_WRITE_CONSTRUCTOR")
    for qualname, line, code in scan.found:
        if path == ZIP_ENCODER[0] and _within(qualname, ZIP_ENCODER[1]):
            if code in {"ZIP_WRITE_OUTSIDE_ENTRIES", "ZIP_ENTRIES_INTERNALS"}:
                continue
        if path == ZIP_ASYNC_ENCODER[0] and _within(qualname, ZIP_ASYNC_ENCODER[1]):
            if code in {"ZIP_WRITE_OUTSIDE_ENTRIES", "ZIP_ENTRIES_INTERNALS"}:
                continue
            if (path, qualname) == ZIP_ASYNC_CONSTRUCTOR and code in {
                "ZIP_WRITE_CONSTRUCTOR",
                # The archive is created on the ZIP worker and kept on the writer.
                "ZIP_ARCHIVE_ESCAPE",
            }:
                continue
        if code == "ZIP_WRITE_CONSTRUCTOR" and (path, qualname) in ZIP_WRITE_OWNERS:
            continue
        if (path, qualname) in STATIC_ZIP_EXCEPTIONS and code in {
            "ZIP_WRITE_CONSTRUCTOR",
            "ZIP_WRITE_OUTSIDE_ENTRIES",
            "ZIP_ARCHIVE_ESCAPE",
        }:
            continue
        violations.append(f"{path}:{qualname}:{line}:{code}")
    for qualname in sorted(scan.zipinfo_unpinned):
        if STATIC_ZIP_EXCEPTIONS.get((path, qualname)):
            violations.append(f"{path}:{qualname}:0:ZIP_STATIC_EXCEPTION_UNPINNED")
    return tuple(violations), frozenset(scan.owners_seen | scan.writers_seen)


def encoding_violations(sources: Mapping[str, str], *, partial: bool = False) -> list[str]:
    """``partial=True`` for a hand-made source map (mutants): registrations whose files are
    absent are then not reported. A repository map is complete: a missing file is stale."""
    violations: list[str] = []
    owners_present: set[tuple[str, str]] = set()
    for path, source in sorted(sources.items()):
        found, owners = _zip_file_findings(path, source)
        violations.extend(found)
        owners_present.update((path, owner) for owner in owners)
    registered = set(ZIP_WRITE_OWNERS) | set(STATIC_ZIP_EXCEPTIONS) | {ZIP_ASYNC_CONSTRUCTOR}
    for path, qualname in sorted(registered - owners_present):
        if path in sources or not partial:
            violations.append(f"{path}:{qualname}:0:STALE_REGISTRATION")
    return violations + format_violations(sources, partial=partial)


def _codes(source: str, path: str = "app/new_output.py") -> list[str]:
    return [v.rsplit(":", 1)[1] for v in encoding_violations({path: source}, partial=True)]


@pytest.mark.parametrize(
    "source",
    [
        'from zipfile import ZipFile as Z\ndef emit(p):\n    with Z(p, "w") as z:\n        z.writestr("../x", b"x")\n',
        'def emit(z):\n    put = z.writestr\n    put("../x", b"x")\n',
    ],
)
def test_new_python_producer_cannot_bypass_encoder(source):
    assert encoding_violations({"app/new_output.py": source}, partial=True)


@pytest.mark.parametrize(
    ("source", "codes"),
    [
        (
            'import zipfile as zf\ndef emit(p):\n    with zf.ZipFile(p, mode="a") as z:\n'
            "        pass\n",
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            'from zipfile import ZipFile\ndef emit(p):\n    z = ZipFile(p, "x")\n',
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            'import zipfile\nZ = zipfile.ZipFile\ndef emit(p):\n    Z(p, "w")\n',
            ["ZIP_ARCHIVE_ESCAPE", "ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            "import pyzipper\ndef emit(p):\n    pyzipper.AESZipFile(p, 'w')\n",
            ["ZIP_ARCHIVE_ESCAPE", "ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            "import zipfile\ndef emit(p, mode):\n    zipfile.ZipFile(p, mode)\n",
            ["ZIP_ARCHIVE_ESCAPE", "ZIP_DYNAMIC_ACCESS"],
        ),
        (
            "import zipfile\ndef emit(z: zipfile.ZipFile):\n"
            '    with z.open("x", "w") as member:\n        member.write(b"x")\n',
            ["ZIP_WRITE_OUTSIDE_ENTRIES"],
        ),
        (
            'import zipfile\ndef emit(z: "zipfile.ZipFile", p):\n    z.write(p)\n',
            ["ZIP_WRITE_OUTSIDE_ENTRIES"],
        ),
        (
            "import zipfile\ndef emit(z: zipfile.ZipFile):\n    put = z.write\n",
            ["ZIP_WRITE_OUTSIDE_ENTRIES"],
        ),
        (
            "class Sink:\n    def __init__(self, z):\n        self.put = z.writestr\n",
            ["ZIP_WRITE_OUTSIDE_ENTRIES"],
        ),
        (
            "import zipfile\ndef emit(z: zipfile.ZipFile, name):\n"
            '    getattr(z, name)("x", b"x")\n',
            ["ZIP_DYNAMIC_ACCESS"],
        ),
        (
            'def emit(z):\n    getattr(z, "writestr")("x", b"x")\n',
            ["ZIP_WRITE_OUTSIDE_ENTRIES"],
        ),
        (
            "import zipfile\ndef emit(z: zipfile.ZipFile, mode):\n    z.open('x', mode)\n",
            ["ZIP_DYNAMIC_ACCESS"],
        ),
    ],
)
def test_zip_bypass_mutants_carry_their_reason(source, codes):
    assert _codes(source) == codes


@pytest.mark.parametrize(
    "source",
    [
        "import zipfile\ndef read(p):\n    with zipfile.ZipFile(p) as z:\n"
        '        return z.read("a"), z.open("b").read(), z.namelist()\n',
        'from zipfile import ZipFile\ndef read(p):\n    return ZipFile(p, "r").infolist()\n',
        "import pyzipper\ndef read(p):\n    return pyzipper.AESZipFile(p).namelist()\n",
        "def emit(entries, data):\n    entries.write_path('data/a.json', data)\n"
        "    with entries.open_path('documents/a.bin') as member:\n        member.write(data)\n",
        "from pathlib import Path\ndef save(p: Path):\n    with p.open('w') as fh:\n"
        "        fh.write('x')\n",
    ],
)
def test_read_only_zip_and_encoder_use_are_not_producers(source):
    assert encoding_violations({"app/new_output.py": source}, partial=True) == []


def test_repository_producers_use_the_registered_format_seams():
    assert encoding_violations(repository_sources(ROOT)) == []


def test_routing_a_collection_write_around_the_encoder_is_caught():
    sources = repository_sources(ROOT)
    path = "app/services/share_link.py"
    original = sources[path]
    mutated = original.replace("await writer.write_flat(", "writer._zip.writestr(", 1)
    assert mutated != original
    violations = encoding_violations({**sources, path: mutated})
    assert sorted(v.split(":", 1)[1].split(":")[::2] for v in violations) == [
        ["zip_documents", "ZIP_ENTRIES_INTERNALS"],
        ["zip_documents", "ZIP_WRITE_OUTSIDE_ENTRIES"],
    ]
    assert all(v.startswith(f"{path}:") for v in violations)


def test_streaming_a_backup_member_around_the_encoder_is_caught():
    sources = repository_sources(ROOT)
    path = "app/backup/archive.py"
    mutated = sources[path].replace(
        "await writer.copy_from(path, plan.documents, offset, size, force_zip64=True)",
        'import zipfile; zipfile.ZipFile(spool, "a").open(path, "w").write(b"")',
        1,
    )
    assert mutated != sources[path]
    violations = encoding_violations({**sources, path: mutated})
    assert sorted(v.split(":")[1::2] for v in violations) == [
        ["_emit_backup", "ZIP_ARCHIVE_ESCAPE"],
        ["_emit_backup", "ZIP_WRITE_CONSTRUCTOR"],
    ]


def test_a_new_builder_constructing_the_async_writer_must_register():
    sources = repository_sources(ROOT)
    path = "app/services/share_link.py"
    mutated = sources[path] + ("\n\nasync def zip_more(slot):\n    return AsyncZipWriter(slot)\n")
    assert encoding_violations({**sources, path: mutated}) == [
        f"{path}:zip_more:0:ZIP_WRITE_CONSTRUCTOR"
    ]


def test_the_async_encoder_is_the_only_unregistered_archive_constructor():
    sources = repository_sources(ROOT)
    path, qualname = ZIP_ASYNC_CONSTRUCTOR
    mutated = sources[path].replace("def _archive(", "def _open_archive(", 1)
    assert mutated != sources[path]
    violations = encoding_violations({**sources, path: mutated})
    assert f"{path}:{qualname}:0:STALE_REGISTRATION" in violations


_OWNER = "app/services/share_link.py"
_OWNER_HEAD = (
    "import zipfile\nfrom app.services.output_encoding import ZipEntries\n"
    # The file's other registered owner, present so it is not reported stale here.
    "async def clean_collection_images(slot, spool):\n"
    "    return AsyncZipWriter(slot, spool=spool)\n"
    "async def zip_documents(p, data):\n"
)


@pytest.mark.parametrize(
    ("path", "source", "codes"),
    [
        # The archive handed to an un-annotated helper escapes the encoder.
        (
            _OWNER,
            _OWNER_HEAD + '    with zipfile.ZipFile(p, "w") as zf:\n'
            "        entries = ZipEntries(zf)\n        helper(zf)\n",
            ["ZIP_ARCHIVE_ESCAPE"],
        ),
        # So does an alias of it.
        (
            _OWNER,
            _OWNER_HEAD + '    with zipfile.ZipFile(p, "w") as zf:\n'
            "        out = zf\n        ZipEntries(out)\n",
            ["ZIP_ARCHIVE_ESCAPE"],
        ),
        # A chained write-mode constructor never reaches ZipEntries.
        (
            _OWNER,
            _OWNER_HEAD + '    zipfile.ZipFile(p, "w").open("x", "w").write(data)\n',
            ["ZIP_ARCHIVE_ESCAPE"],
        ),
        # ZipEntries with extra arguments is not the sanctioned hand-off.
        (
            _OWNER,
            _OWNER_HEAD + '    with zipfile.ZipFile(p, "w") as zf:\n'
            "        ZipEntries(zf, strict=False)\n",
            ["ZIP_ARCHIVE_ESCAPE"],
        ),
        # An archive stored on self in one method is tracked in the others.
        (
            "app/new_output.py",
            "import zipfile\nclass Sink:\n    def emit(self, data):\n        put(self.z, data)\n"
            '    def __init__(self, p):\n        self.z = zipfile.ZipFile(p, "w")\n',
            ["ZIP_ARCHIVE_ESCAPE", "ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            "app/new_output.py",
            "import zipfile\nclass Sink:\n    def __init__(self, p):\n"
            '        self.z = zipfile.ZipFile(p, "w")\n'
            '    def emit(self, data):\n        self.z.open("x", "w")\n',
            ["ZIP_WRITE_CONSTRUCTOR", "ZIP_WRITE_OUTSIDE_ENTRIES", "ZIP_ARCHIVE_ESCAPE"],
        ),
        # A **kwargs (or *args) constructor cannot be judged read-only.
        (
            "app/new_output.py",
            "import zipfile\ndef emit(p, **kw):\n    with zipfile.ZipFile(p, **kw) as z:\n"
            "        pass\n",
            ["ZIP_DYNAMIC_ACCESS"],
        ),
        (
            "app/new_output.py",
            "import zipfile\ndef emit(p, *args):\n    with zipfile.ZipFile(p, *args) as z:\n"
            "        pass\n",
            ["ZIP_DYNAMIC_ACCESS"],
        ),
    ],
)
def test_an_archive_escaping_its_zip_entries_is_caught(path, source, codes):
    assert [v.rsplit(":", 1)[1] for v in encoding_violations({path: source}, partial=True)] == codes


@pytest.mark.parametrize(
    ("source", "codes"),
    [
        ('def emit(e):\n    e._archive.open("x", "w")\n', ["ZIP_ENTRIES_INTERNALS"]),
        ('def emit(e, p):\n    e._archive.write(p, "x")\n', ["ZIP_ENTRIES_INTERNALS"]),
        (
            'def emit(e):\n    getattr(e._archive, "open")("x", "w")\n',
            ["ZIP_ENTRIES_INTERNALS"],
        ),
        ('def emit(e):\n    getattr(e, "_archive").open("x", "w")\n', ["ZIP_ENTRIES_INTERNALS"]),
        (
            'import shutil\ndef emit(p):\n    shutil.make_archive(p, "zip", "x")\n',
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            "import shutil as s\ndef emit(p):\n    run = s.make_archive\n",
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            'from shutil import make_archive as m\ndef emit(p):\n    m(p, "zip", "x")\n',
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
        (
            'import shutil\ndef emit(p):\n    getattr(shutil, "make_archive")(p, "zip")\n',
            ["ZIP_WRITE_CONSTRUCTOR"],
        ),
    ],
)
def test_entries_internals_and_shutil_archives_are_caught(source, codes):
    assert _codes(source) == codes


def test_an_owner_handing_its_archive_only_to_zip_entries_passes():
    source = _OWNER_HEAD + (
        '    with zipfile.ZipFile(p, "w") as zf:\n        entries = ZipEntries(zf)\n'
        '        entries.write_flat("a.pdf", data)\n'
    )
    assert encoding_violations({_OWNER: source}, partial=True) == []


def test_a_renamed_owner_leaves_a_stale_registration():
    sources = repository_sources(ROOT)
    path = "app/services/share_link.py"
    mutated = sources[path].replace("async def zip_documents(", "async def zip_slices(", 1)
    violations = encoding_violations({**sources, path: mutated})
    assert f"{path}:zip_documents:0:STALE_REGISTRATION" in violations
    assert f"{path}:zip_slices" in " ".join(violations)


def test_static_build_exceptions_keep_fixed_zip_timestamps():
    sources = repository_sources(ROOT)
    path = "scripts/build_brand.py"
    mutated = sources[path].replace("date_time=(2026, 1, 1, 0, 0, 0),", "", 1)
    assert mutated != sources[path]
    assert encoding_violations({**sources, path: mutated}) == [
        f"{path}:main:0:ZIP_STATIC_EXCEPTION_UNPINNED"
    ]


# --- headers, markup and CSV mutants ---------------------------------------------


@pytest.mark.parametrize(
    ("source", "codes"),
    [
        (
            'def emit(r, n):\n    r.headers["Content-Disposition"] = "attachment; filename=" + n\n',
            ["UNENCODED_HEADER"],
        ),
        (
            "from starlette.responses import FileResponse as F\n"
            "def emit(p, n):\n    return F(p, filename=n)\n",
            ["UNENCODED_HEADER"],
        ),
        (
            'def emit(r, n):\n    r.headers.update({"content-disposition": f"inline; filename={n}"})\n',
            ["UNENCODED_HEADER"],
        ),
        (
            'def emit(r, n):\n    r.headers.append("Content-Disposition", n)\n',
            ["UNENCODED_HEADER"],
        ),
        (
            "def emit(n):\n    return {'content-disposition': f'attachment; filename=\"{n}\"'}\n",
            ["UNENCODED_HEADER"],
        ),
        (
            "from fastapi.responses import HTMLResponse\n"
            'def emit():\n    return HTMLResponse("<p>fixed</p>")\n',
            ["UNENCODED_HTML_SINK"],
        ),
        (
            "from fastapi.responses import HTMLResponse\n"
            "def emit(body):\n    return HTMLResponse(content=body)\n",
            ["UNENCODED_HTML_SINK"],
        ),
        (
            'def emit(title):\n    return f"<div>{title}</div>"\n',
            ["UNENCODED_MARKUP"],
        ),
        (
            'def emit(low):\n    return f"(?P<low>)<b>{low}</b>"\n',
            ["UNENCODED_MARKUP"],
        ),
        (
            'def emit(title):\n    return "<title>" + title + "</title>"\n',
            ["UNENCODED_MARKUP"],
        ),
        (
            "import json\n"
            'def emit(data):\n    return f"<script>window.x={json.dumps(data)}</script>"\n',
            ["UNENCODED_MARKUP"],
        ),
        (
            "import csv\ndef emit(out, rows):\n    w = csv.writer(out)\n"
            "    for row in rows:\n        w.writerow(row)\n",
            ["UNREGISTERED_CSV_WRITER", "UNENCODED_CSV_CELL"],
        ),
        (
            "from csv import DictWriter as D\ndef emit(out, rows):\n    D(out, ['a']).writerows(rows)\n",
            ["UNENCODED_CSV_CELL", "UNREGISTERED_CSV_WRITER"],
        ),
        ("def emit(w, x):\n    w.writerow([x])\n", ["UNENCODED_CSV_CELL"]),
    ],
)
def test_header_markup_and_csv_bypasses_carry_their_reason(source, codes):
    assert _codes(source) == codes


@pytest.mark.parametrize(
    "source",
    [
        "from app.services.output_encoding import content_disposition\n"
        "def emit(n):\n    return {'content-disposition': content_disposition(n)}\n",
        "from app.services.output_encoding import content_disposition\n"
        'def emit(r, n):\n    r.headers["content-disposition"] = content_disposition(n)\n',
        "def read(part):\n    return part.get_content_disposition(), part.get('content-disposition')\n",
        "from app.services.output_encoding import markup_text\n"
        'def emit(t):\n    return f"<div>{markup_text(t)}</div>"\n',
        "from app.services.output_encoding import csv_cell\n"
        "def emit(w, line):\n    w.writerow([csv_cell(c) for c in line])\n",
        'def emit(name):\n    return f"Hello {name}, <3 from us"\n',
        'def pattern(number):\n    return rf"(?P<low>{number})"\n',
    ],
)
def test_encoded_header_markup_and_csv_are_not_violations(source):
    assert encoding_violations({"app/new_output.py": source}, partial=True) == []


@pytest.mark.parametrize(
    ("path", "old", "new", "expected"),
    [
        (
            "app/export/fhir.py",
            "{markup_text(record['title'])}",
            "{record['title']}",
            [
                "app/export/fhir.py:_resource:LINE:UNENCODED_MARKUP",
                "app/export/fhir.py:_resource:0:ENCODER_REMOVED",
            ],
        ),
        (
            "app/services/measurement_export.py",
            "writer.writerow([csv_cell(cell) for cell in line])",
            "writer.writerow(line)",
            ["app/services/measurement_export.py:_write_rows:LINE:UNENCODED_CSV_CELL"],
        ),
        (
            "app/export/viewer.py",
            "markup_text(family_name)",
            "family_name",
            ["app/export/viewer.py:render_index_html:0:ENCODER_REMOVED"],
        ),
        (
            "app/export/viewer.py",
            '.replace("<!--", "<\\\\!--")',
            "",
            ["app/export/viewer.py:_statement:0:ENCODER_REMOVED"],
        ),
        (
            "app/api/measurement.py",
            'content_disposition("measurements.csv")',
            "'attachment; filename=\"measurements.csv\"'",
            ["app/api/measurement.py:export_measurements_csv:LINE:UNENCODED_HEADER"],
        ),
    ],
)
def test_removing_a_registered_encoder_is_caught(path, old, new, expected):
    sources = repository_sources(ROOT)
    mutated = sources[path].replace(old, new, 1)
    assert mutated != sources[path]
    found = encoding_violations({**sources, path: mutated})
    assert [
        v if ":0:" in v else ":".join([*v.split(":")[:2], "LINE", v.split(":")[3]]) for v in found
    ] == expected


def test_renamed_markup_and_csv_producers_leave_stale_registrations():
    sources = repository_sources(ROOT)
    fhir = sources["app/export/fhir.py"].replace("def _resource(", "def _resource_v2(")
    found = encoding_violations({**sources, "app/export/fhir.py": fhir})
    assert "app/export/fhir.py:_resource:0:STALE_REGISTRATION" in found
    csv_path = "app/services/measurement_export.py"
    renamed = sources[csv_path].replace(
        "async def build_measurements_csv(", "async def build_csv(", 1
    )
    found = encoding_violations({**sources, csv_path: renamed})
    assert f"{csv_path}:build_measurements_csv:0:STALE_REGISTRATION" in found


# Every encoding regression runs in the strict ``security_foundation`` selection.
L25_MARKED = {
    "tests/test_output_encoding.py": None,
    "tests/test_format_encoding_inventory.py": None,
    "tests/test_share_links.py": [
        "test_collection_zips_use_flat_safe_names_for_hostile_stored_labels",
        "test_document_downloads_encode_c3_names",
    ],
    "tests/test_scaling_backup.py": ["test_backups_restore_under_new_master"],
    "tests/test_portable.py": ["test_hostile_labels_archive_round_trip"],
    "tests/test_export_jobs.py": ["test_archive_downloads_encode_producer_names_only"],
    "tests/test_export_import.py": ["test_fhir_title_is_one_xhtml_text_node"],
    "tests/test_viewer_emit.py": ["test_archive_title_and_shards_round_trip"],
    "tests/test_measurement_export.py": ["test_csv_formulas_raw_and_compacted"],
}


def _marked(node: ast.AST) -> bool:
    return any("security_foundation" in ast.unparse(d) for d in getattr(node, "decorator_list", []))


@pytest.mark.parametrize("path", sorted(L25_MARKED))
def test_regressions_keep_the_strict_marker(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    names = L25_MARKED[path]
    if names is None:
        assert any(
            isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
            and "security_foundation" in ast.unparse(n.value)
            for n in tree.body
        ), path
        return
    defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    for name in names:
        assert name in defs, f"{path}:{name}"
        assert _marked(defs[name]), f"{path}:{name}"


# --- further bypass shapes ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "codes"),
    [
        (
            "from starlette.responses import StreamingResponse\n"
            'def emit(it):\n    return StreamingResponse(it, media_type="text/html")\n',
            ["UNENCODED_HTML_SINK"],
        ),
        (
            "from starlette.responses import Response\n"
            "def emit(body):\n    return Response(body, 200, None, 'text/html; charset=utf-8')\n",
            ["UNENCODED_HTML_SINK"],
        ),
        (
            "from starlette.responses import StreamingResponse\n"
            'def emit(it):\n    return StreamingResponse(it, media_type="text/csv")\n',
            ["UNREGISTERED_CSV_RESPONSE"],
        ),
        ('def emit(t):\n    return "<b>%s</b>" % t\n', ["UNENCODED_MARKUP"]),
        ('def emit(t):\n    return "<b>{}</b>".format(t)\n', ["UNENCODED_MARKUP"]),
        ('def emit(t):\n    return "".join(["<b>", t, "</b>"])\n', ["UNENCODED_MARKUP"]),
        (
            'def emit(r, n):\n    r.raw_headers.append((b"content-disposition", n))\n',
            ["UNENCODED_HEADER"],
        ),
        (
            'CD = "Content-Disposition"\ndef emit(n):\n    return {CD: f"attachment; filename={n}"}\n',
            ["UNENCODED_HEADER"],
        ),
        (
            "from starlette.responses import FileResponse\n"
            "def emit(p, n):\n    return FileResponse(p, 200, None, None, None, n)\n",
            ["UNENCODED_HEADER"],
        ),
        ("def emit(frame, out):\n    frame.to_csv(out)\n", ["UNREGISTERED_CSV_WRITER"]),
    ],
)
def test_review_round_bypass_shapes_are_caught(source, codes):
    assert _codes(source) == codes


@pytest.mark.parametrize(
    "source",
    [
        "from app.services.output_encoding import content_disposition\n"
        'def emit(r, n):\n    r.raw_headers.append((b"content-disposition", '
        'content_disposition(n).encode("latin-1")))\n',
        "from app.services.output_encoding import markup_text\n"
        'def emit(t):\n    return "<b>%s</b>" % markup_text(t)\n',
        "from app.services.output_encoding import markup_text\n"
        'def emit(t):\n    return "".join(["<b>", markup_text(t), "</b>"])\n',
        "from starlette.responses import StreamingResponse\n"
        'def emit(it):\n    return StreamingResponse(it, media_type="text/event-stream")\n',
    ],
)
def test_review_round_encoded_shapes_pass(source):
    assert encoding_violations({"app/new_output.py": source}, partial=True) == []


def test_a_registered_file_missing_from_a_complete_map_is_stale():
    sources = repository_sources(ROOT)
    for path, qualname in (
        ("app/export/fhir.py", "_resource"),
        ("app/services/measurement_export.py", "build_measurements_csv"),
        ("app/services/share_link.py", "zip_documents"),
    ):
        reduced = {k: v for k, v in sources.items() if k != path}
        assert f"{path}:{qualname}:0:STALE_REGISTRATION" in encoding_violations(reduced)
        assert not any(v.startswith(f"{path}:") for v in encoding_violations(reduced, partial=True))
