"""Choose the backend tests a pull request needs: all of them, or only those that read client files.

The backend gate runs for client changes (the web, admin, viewer, shared, Android and iOS
folders, plus any an extension tree names in ``DM_EXTENSION_CLIENT_ROOTS``)
because some pytest files read client sources: twin vectors, copy checks, source scans. Running
the whole suite (~50 minutes) for a client-only change tested nothing else. A pull request
that changes ONLY client files runs only the test files that read client files.

Input: the changed paths on stdin, one per line. Output on stdout:
* ``all`` — at least one changed path is neither a client path nor a Markdown file (or nothing
  changed): run everything.
* otherwise one test file per line (possibly none).

Markdown files ride along because tests can only READ them: a client pull request often also
edits a Markdown doc, and that alone used to cost the whole suite. A changed Markdown
file selects the tests that name its file name. A guide in ``app/guide/`` also selects the tests
that name that folder, because the index check reads the whole of it.

CI files (``.github/``) ride along the same way: a changed one selects the tests that name its file
name or read ``.github`` at all (the workflow guards glob the whole folder). The exceptions run
everything: the workflows that run this suite (``backend*.yml``, ``ci.yml``) and the Python helpers
under ``.github/scripts/`` that the suite's own lanes import.

A test file is selected when its source names a client path — a string starting with a client
root and ``/``, a ``Path / "web"`` or ``join(…, "web")`` component, or a client source extension
(``"*.kt"``, ``".swift"``, ``".tsx"`` …) — or when it names a helper module (``tests/*.py``,
``scripts/*.py``) that does, followed transitively. Deliberately generous: a wrongly selected test
costs seconds, a wrongly skipped one lets a broken twin merge. Stdlib only: CI runs it before
Python is set up. Pinned by tests/test_select_backend_tests.py.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLIENT_ROOTS = (
    "web",
    "admin",
    "viewer",
    "shared",
    "android",
    "ios",
    *filter(None, os.environ.get("DM_EXTENSION_CLIENT_ROOTS", "").split(",")),
)
_ROOTS = "|".join(CLIENT_ROOTS)
READS_CLIENT = re.compile(
    rf"""["']({_ROOTS})/"""
    rf"""|/\s*["']({_ROOTS})["']"""
    rf"""|join(path)?\([^)]*["']({_ROOTS})["']"""
    r"""|["'][^"'\s]*\.(kt|kts|swift|tsx?|jsx?|mjs|css)["']"""
)
SAFE_TEST_PATH = re.compile(r"^tests/[A-Za-z0-9_/]+\.py$")


CI_RUNS_EVERYTHING = re.compile(r"^\.github/(workflows/(backend[^/]*|ci)\.yml|scripts/[^/]*\.py)$")


def is_client_path(path: str) -> bool:
    return path.startswith(tuple(f"{root}/" for root in CLIENT_ROOTS))


def is_ci_path(path: str) -> bool:
    return path.startswith(".github/") and not CI_RUNS_EVERYTHING.match(path)


def _uses(stems: set[str]) -> re.Pattern[str]:
    """An import of, or a path to, one of these modules."""
    names = "|".join(sorted(re.escape(stem) for stem in stems))
    return re.compile(
        rf"""(?:from|import)\s+(?:tests\.|scripts\.)?(?:{names})\b"""
        rf"""|from\s+(?:tests|scripts)\s+import\s+[^\n]*\b(?:{names})\b"""
        rf"""|["'](?:tests|scripts)[/.](?:{names})(?:\.py)?["']"""
    )


def readers(reads: re.Pattern[str], root: Path = ROOT) -> list[str]:
    sources = {
        path: path.read_text(encoding="utf-8", errors="replace")
        for path in [*root.glob("tests/**/*.py"), *root.glob("scripts/*.py")]
        if path.name != "__init__.py"
    }
    tests = {path for path in sources if path.name.startswith("test_")}
    helpers = set(sources) - tests
    # Helpers (fixtures, case tables, scripts/ scanners) that read client files, transitively.
    reading = {path for path in helpers if reads.search(sources[path])}
    while reading:
        uses = _uses({path.stem for path in reading})
        more = {path for path in helpers - reading if uses.search(sources[path])}
        if not more:
            break
        reading |= more
    direct = {
        path
        for path in tests
        if reads.search(sources[path])
        or (reading and _uses({p.stem for p in reading}).search(sources[path]))
    }
    # One hop through test modules: a test importing from a client-reading test file. Not
    # further — chaining through test files selected most of the suite for no reader.
    if direct:
        uses = _uses({path.stem for path in direct})
        direct |= {path for path in tests - direct if uses.search(sources[path])}
    selected = (path.relative_to(root).as_posix() for path in direct)
    return sorted(path for path in selected if SAFE_TEST_PATH.match(path))


def select(changed: list[str], root: Path = ROOT) -> list[str] | None:
    """None means run everything."""
    changed = [path for path in changed if path]
    if not changed or not all(
        is_client_path(p) or is_ci_path(p) or p.endswith(".md") for p in changed
    ):
        return None
    patterns = [re.escape(Path(path).name) for path in changed if not is_client_path(path)]
    if any(is_ci_path(path) for path in changed):
        patterns.append(r"\.github")
    if any(path.startswith("app/guide/") for path in changed):
        patterns.append("app/guide")
    if any(is_client_path(path) for path in changed):
        patterns.append(READS_CLIENT.pattern)
    return readers(re.compile("|".join(sorted(set(patterns)))), root)


def main() -> int:
    selection = select(sys.stdin.read().splitlines())
    print("all" if selection is None else "\n".join(selection))
    return 0


if __name__ == "__main__":
    sys.exit(main())
