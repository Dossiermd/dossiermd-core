"""Guard `scripts/check_kotlin_sources.py` check 4: shapes that crash when a class first loads.

Each test drives the real script, as CI and the pre-commit hook do, over a planted file.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "check_kotlin_sources.py"

_REFUSED = (
    "fun X(a: A, onDone: () -> Unit = { use(a) }) {}",
    "fun X(\n    onOpen: (String) -> Unit = {},\n    go: (String, Int) -> Unit = { m, _ -> onOpen(m) },\n) {}",
    "fun X(a: A, send: suspend (B) -> C =\n    { b -> a.send(b) }) {}",
    "fun X(late: () -> Unit = { use(a) }, a: A) {}",
    "fun X(a: A, onDone: () -> Unit = done@{ use(a) }) {}",
    'fun X(a: A, label: () -> String = { "$a" }) {}',
    'fun X(a: A, label: () -> String = { "is ${a.name}" }) {}',
    'fun X(url: String = "https://example.com", onDone: () -> Unit = { use(url) }) {}',
    "class X(\n    app: App,\n    private val online: () -> Boolean = { check(app) },\n)",
    "class X internal constructor(a: A, val onDone: () -> Unit = { use(a) })",
    "fun X(a: A?) { key(a) { if (a == null) return@key } }",
)

_ALLOWED = (
    "fun X(a: A, onDone: () -> Unit = {}) {}",
    "fun X(a: A, onDone: (() -> Unit)? = null) { val done = onDone ?: { use(a) } }",
    "fun X(now: () -> Long = { System.nanoTime() }, onOpen: (B) -> Unit = { it.now }) {}",
    "fun X(id: A, seal: (B) -> C = { b -> lock(id = b) }) {}",
    "fun X(a: List<A>, first: A? = a.firstOrNull { it == a }) {}",
    'fun X(a: A, onDone: () -> Unit = { /* not a */ log("a") }) {}',
    "// fun X(a: A, onDone: () -> Unit = { use(a) }) {}",
    "fun X(a: A) { LaunchedEffect(a) { return@LaunchedEffect } }",
)


def _run(root: Path, tree: str, body: str) -> subprocess.CompletedProcess[str]:
    pkg_dir = root / "android" / "app" / "src" / tree / "java" / "com" / "dossiermd"
    pkg_dir.mkdir(parents=True)
    path = pkg_dir / "Planted.kt"
    path.write_text(f"package com.dossiermd\n\n{body}\n")
    return subprocess.run(  # noqa: S603 - fixed argv, no shell, the path is a tmp_path fixture
        [sys.executable, str(_SCRIPT), str(path)], capture_output=True, text=True, cwd=_REPO
    )


@pytest.mark.parametrize("body", _REFUSED)
def test_a_shape_that_can_crash_is_refused(tmp_path: Path, body: str) -> None:
    result = _run(tmp_path, "main", body)
    assert result.returncode == 1, f"guard did not fire on {body!r}"
    assert "first loads" in result.stderr


@pytest.mark.parametrize("body", _ALLOWED)
def test_a_safe_shape_passes(tmp_path: Path, body: str) -> None:
    result = _run(tmp_path, "main", body)
    assert result.returncode == 0, result.stderr


def test_test_sources_are_exempt(tmp_path: Path) -> None:
    assert _run(tmp_path, "test", _REFUSED[0]).returncode == 0
