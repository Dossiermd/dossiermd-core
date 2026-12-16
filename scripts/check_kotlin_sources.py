#!/usr/bin/env python3
"""Guard Android Kotlin sources against three whole-class defects that broke CI.

1. **Package must match directory.** A stray `package com.example.dossiermd.ui`
   left in `…/com/dossiermd/ui/DicomDecoder.kt` (a rename leftover) compiled fine on
   its own but made the class unresolvable from its same-directory callers — a
   confusing cascade of "cannot infer type" errors far from the real cause.
2. **No binary bytes.** That same file carried a raw NUL byte (a control char written
   instead of the `'\\u0000'` escape), which made it register as a binary file and
   silently defeated grep-based tooling.
3. **No logcat from a SHIPPED source tree.** The repo invariant is "never log
   secrets/PHI" (root CLAUDE.md) and the app was breaking it in release: the widget
   refresh printed the latest reading's VALUE, and the readiness SCORE with doses
   taken/target, at `Log.i`. Auditing each
   interpolation is the judgement that decays — `HealthConnectManager` had already
   drifted into printing which record types a person has data for. So the channel is the
   boundary: every diagnostic goes through `com.dossiermd.DevLog`, which compiles the
   message away outside `BuildConfig.DEBUG`, and this check holds the line.

   Which trees count as shipped is the essential detail. Only `src/test`,
   `src/androidTest`, `src/test<Variant>` and `src/debug` are exempt; `src/main` AND
   `src/release` AND any future flavour are covered. `android/app/src/release/` really
   exists (the `DebugRouteEntry` no-op stub), so a predicate keyed on `/src/main/` would
   have left a hole in the one tree that is release-only by definition.

This is the cheap, no-Gradle guard (runs in the fast lane + pre-commit) that catches all
three before the ~7-minute Android build does. Run with no args to scan the whole tree,
or pass specific files (pre-commit passes staged .kt files).

Usage:
    scripts/check_kotlin_sources.py                 # scan every android/*/src module
    scripts/check_kotlin_sources.py path/to/A.kt …  # scan specific files
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
# Every Android Gradle module, not just :app — the :wear module's Kotlin has to clear the same
# bar, and a scan pinned to android/app/src would silently skip it.
_ANDROID_ROOT = _REPO / "android"
# Kotlin source roots: the package is the path beneath one of these.
_ROOT_MARKERS = ("/java/", "/kotlin/")
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)

# Check 3. Source trees that never ship, and so may log freely. Everything else — src/main,
# src/release, any future flavour — is held to the DevLog channel.
_UNSHIPPED_TREE_RE = re.compile(r"/src/(?:test|androidTest|test[A-Z]\w*|debug)/")
# The ONE file allowed to name the platform logger: the channel itself.
_LOG_ALLOWLIST = ("android/app/src/main/java/com/dossiermd/DevLog.kt",)
_LOG_CALL_RES = (
    re.compile(r"\bandroid\.util\.Log\b"),
    # `DevLog.i(` does not match: 'v' and 'L' are both word chars, so \b cannot fall inside it.
    re.compile(r"\bLog\s*\.\s*[diwev]\s*\("),
    # Bare `print(`/`println(` reach logcat too — Android redirects stdout.
    re.compile(r"\bprint(?:ln)?\s*\("),
    re.compile(r"\bprintStackTrace\s*\("),
    re.compile(r"\bSystem\s*\.\s*(?:out|err)\b"),
)
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")


def _strip_comments(text: str) -> str:
    """Blank out comments, preserving newlines so reported line numbers stay true.

    Prose has to be able to discuss `Log.i` — this very repo's KDoc does — and a guard that
    fails on a comment is a guard someone switches off. Only real code is scanned.
    """

    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    return _LINE_COMMENT_RE.sub(blank, _BLOCK_COMMENT_RE.sub(blank, text))


def _expected_package(path: Path) -> str | None:
    """Package implied by the file's location, or None if not under a source root."""
    posix = path.as_posix()
    for marker in _ROOT_MARKERS:
        idx = posix.rfind(marker)
        if idx != -1:
            rel = posix[idx + len(marker) :]
            parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
            return parent.replace("/", ".")
    return None


def _check_file(path: Path) -> list[str]:
    problems: list[str] = []
    raw = path.read_bytes()

    if b"\x00" in raw:
        problems.append(
            "contains a NUL byte (binary) — use the '\\u0000' escape, not a literal control char"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        problems.append(f"is not valid UTF-8 (byte {exc.start})")
        return problems  # can't reason about package without decodable text

    expected = _expected_package(path)
    if expected is not None:
        m = _PACKAGE_RE.search(text)
        declared = m.group(1) if m else None
        if declared != expected:
            problems.append(
                f"package is {declared!r} but its directory implies {expected!r} "
                f"(move the file or fix the package declaration)"
            )

    problems.extend(_check_logging(path, text))
    return problems


def _check_logging(path: Path, text: str) -> list[str]:
    """Check 3: no platform logging from a tree that ships. See the module docstring."""
    posix = path.as_posix()
    if _UNSHIPPED_TREE_RE.search(posix):
        return []
    if any(posix.endswith(allowed) for allowed in _LOG_ALLOWLIST):
        return []

    code = _strip_comments(text)
    hits: list[str] = []
    for lineno, line in enumerate(code.splitlines(), start=1):
        for pattern in _LOG_CALL_RES:
            m = pattern.search(line)
            if m:
                hits.append(f"line {lineno}: {m.group(0).strip().rstrip('( ')}")
                break
    return (
        [
            f"logs from a shipped source tree ({', '.join(hits)}) — route it through "
            f"com.dossiermd.DevLog, which emits nothing outside BuildConfig.DEBUG. A release "
            f"logcat is readable by adb, a shared bug report and a device-management agent, and "
            f"these arguments are one edit away from PHI (see DevLog's KDoc)."
        ]
        if hits
        else []
    )


def _targets(argv: list[str]) -> list[Path]:
    if argv:
        return [Path(a) for a in argv if a.endswith(".kt")]
    return sorted(p for module in sorted(_ANDROID_ROOT.glob("*/src")) for p in module.rglob("*.kt"))


def main(argv: list[str]) -> int:
    files = _targets(argv)
    failures: dict[str, list[str]] = {}
    for path in files:
        if not path.exists():
            continue
        problems = _check_file(path)
        if problems:
            failures[str(path)] = problems

    if failures:
        print("Kotlin source check FAILED:\n", file=sys.stderr)
        for name, problems in failures.items():
            for p in problems:
                print(f"  {name}: {p}", file=sys.stderr)
        print(
            "\nThese defects compile (or grep) cleanly in isolation but break the "
            "Android build or tooling. Fix them before pushing.",
            file=sys.stderr,
        )
        return 1
    print(f"Kotlin source check OK ({len(files)} file(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
