"""Guard the logcat guard: `scripts/check_kotlin_sources.py` check 3.

The Android app was logging PHI in release — the widget refresh printed the latest
reading's VALUE, and the readiness SCORE with doses taken/target, at `Log.i`. The fix
routes every diagnostic through
`com.dossiermd.DevLog`, which compiles the message away outside `BuildConfig.DEBUG`, and
check 3 of `scripts/check_kotlin_sources.py` holds the line.

A regex guard with no test of its own is the shape this repo has already been bitten by:
`tests/test_ruff_pin_drift.py` exists because a gate's comment asserted a constraint its
code did not carry, went vacuous, and skipped mypy plus the entire backend suite for
weeks before anyone noticed. So these tests drive the REAL entry point as a subprocess and
assert both directions — that it fires, and that it does not fire where it must not.

The `src/release` case is the one worth reading twice. An earlier draft of check 3 keyed
on `"/src/main/" in path`, and `android/app/src/release/` really exists (the
`DebugRouteEntry` no-op stub), so a `Log.i` added there would have shipped to release
logcat with the guard green — a hole in the one tree that is release-only by definition.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "check_kotlin_sources.py"

# Each of these reaches logcat on a device. `print`/`println` count because Android
# redirects stdout; parametrising them means one narrowing edit to the regex cannot
# silently disarm the guard without a test going red.
_LOGGING_FORMS = (
    'android.util.Log.i("t", "glucose=$v")',
    'Log.i("t", "glucose=$v")',
    'Log.d("t", "readiness=$v")',
    'Log.w("t", "x")',
    'println("glucose=$v")',
    'print("glucose=$v")',
    "runCatching { f() }.onFailure { it.printStackTrace() }",
    'System.out.println("glucose=$v")',
)


def _run(*paths: Path) -> subprocess.CompletedProcess[str]:
    """Invoke the script exactly as CI and the pre-commit hook do."""
    return subprocess.run(  # noqa: S603 - fixed argv, no shell, paths are tmp_path fixtures
        [sys.executable, str(_SCRIPT), *(str(p) for p in paths)],
        capture_output=True,
        text=True,
        cwd=_REPO,
    )


def _plant(root: Path, tree: str, name: str, body: str) -> Path:
    """Write a .kt file into a synthetic `android/app/src/<tree>/java/com/dossiermd` root."""
    pkg_dir = root / "android" / "app" / "src" / tree / "java" / "com" / "dossiermd"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    path = pkg_dir / name
    path.write_text(f"package com.dossiermd\n\nfun f(v: String) {{\n    {body}\n}}\n")
    return path


@pytest.mark.parametrize("body", _LOGGING_FORMS)
def test_planted_log_call_fails_from_src_main(tmp_path: Path, body: str) -> None:
    result = _run(_plant(tmp_path, "main", "Bad.kt", body))
    assert result.returncode == 1, f"guard did not fire on {body!r}:\n{result.stdout}"
    # The message has to name the remedy, or the guard just blocks people.
    assert "DevLog" in result.stderr


@pytest.mark.parametrize("body", _LOGGING_FORMS)
def test_planted_log_call_fails_from_src_release(tmp_path: Path, body: str) -> None:
    """src/release SHIPS. This is the hole a `/src/main/` predicate would have left open."""
    result = _run(_plant(tmp_path, "release", "BadRelease.kt", body))
    assert result.returncode == 1, f"guard did not fire in src/release on {body!r}"
    assert "DevLog" in result.stderr


def test_the_channel_itself_is_allowed() -> None:
    """DevLog is the one shipped file that may name the platform logger."""
    devlog = _REPO / "android" / "app" / "src" / "main" / "java" / "com" / "dossiermd" / "DevLog.kt"
    assert devlog.exists(), "DevLog.kt has moved — update _LOG_ALLOWLIST in the script too"
    assert _run(devlog).returncode == 0


@pytest.mark.parametrize("tree", ["test", "androidTest", "testDebug", "debug"])
def test_unshipped_trees_may_log(tmp_path: Path, tree: str) -> None:
    """Tests and the debug-only source set never ship, so they log freely."""
    planted = _plant(tmp_path, tree, "Fine.kt", 'println("whatever")')
    assert _run(planted).returncode == 0, f"{tree} should be exempt"


def test_prose_discussing_logging_is_not_a_failure(tmp_path: Path) -> None:
    """A guard that fails on a COMMENT is a guard someone switches off.

    This repo's own KDoc discusses `Log.i` and `println` — including DevLog's.
    """
    pkg_dir = tmp_path / "android" / "app" / "src" / "main" / "java" / "com" / "dossiermd"
    pkg_dir.mkdir(parents=True)
    path = pkg_dir / "CommentOnly.kt"
    path.write_text(
        "package com.dossiermd\n\n"
        "/**\n"
        " * This used to call android.util.Log.i with a glucose value, and println() before that.\n"
        " */\n"
        "fun f() {\n"
        '    // Log.d("t", "x") — removed; see DevLog\n'
        "    val x = 1\n"
        "}\n"
    )
    result = _run(path)
    assert result.returncode == 0, f"comment-only mention should pass:\n{result.stderr}"


def test_the_real_tree_is_clean() -> None:
    """The standing assertion: no shipped Android source logs, today and from now on.

    This is what turns a one-off cleanup into a gate. It runs the script with no args, so
    it scans every `android/*/src` module exactly as CI does.
    """
    result = _run()
    assert result.returncode == 0, "a shipped Android source tree logs to logcat:\n" + result.stderr
