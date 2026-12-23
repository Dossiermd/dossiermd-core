#!/usr/bin/env python3
"""Guard Android Kotlin sources against six whole-class defects.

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

4. **No default lambda that uses another parameter, and no `return@key`.** For
   `fun X(a: A, onDone: () -> Unit = { use(a) })`, and for `return@key` in a Compose
   `key {}` block, the Kotlin compiler has written a class with a method named
   `<anonymous>`. It compiles, then crashes the screen the first time it opens. Make the
   parameter nullable and apply the default in the body. `ClassLoadingTest` (Android unit
   tests) loads every compiled class, so it catches the same crash from any other shape.

5. **No androidx dialog, sheet or menu outside `ui/design/AppWindows.kt`.** Each one is a
   window of its own ABOVE the activity, so the app lock's screen cannot cover it. The
   same-named wrappers in that file hide it while the app is locked; an original would
   leave a health record readable over the lock screen.

6. **No bare `Gson()` in a shipped tree.** Plain Gson puts null in a non-null Kotlin property
   and skips declared defaults. Use `AppGson` (data/AppGson.kt). Tests may use their own Gson to
   write JSON, but their Retrofit reads through `AppGson` too, or they test another decoder.

This is the cheap, no-Gradle guard (runs in the fast lane + pre-commit) that catches all
six before the ~7-minute Android build does. Run with no args to scan the whole tree,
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

# Check 4. Comments and literals in one pass, so a `//` inside a string is not a comment.
_NON_CODE_RE = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|'
    r"'(?:\\.|[^'\\\n])+'|//[^\n]*|/\*[\s\S]*?\*/"
)
_TEMPLATE_RE = re.compile(r"\$(?:\w+|\{[^}]*\})")
_PARAMETERS_RE = re.compile(r"\bfun\b[^({=]*\(|\bclass\s+\w+[^({=]*\(|\bconstructor\s*\(")
_PARAMETER_RE = re.compile(r"(\w+)\s*:")
_LAMBDA_DEFAULT_RE = re.compile(r"(?<![=!<>])=\s*(?:\w+@\s*)?\{")
_RETURN_KEY_RE = re.compile(r"\breturn@key\b")

# Check 5. The one file that may open a window directly.
_WINDOW_ALLOWLIST = ("android/app/src/main/java/com/dossiermd/ui/design/AppWindows.kt",)
_WRAPPED = r"(?:AlertDialog|ModalBottomSheet|DatePickerDialog|DropdownMenu|Dialog)"
_UNWRAPPED = r"(?:BasicAlertDialog|ExposedDropdownMenu|TimePickerDialog|TooltipBox|Popup)"
_WINDOW_RES = (
    re.compile(rf"\bandroidx\.compose\.[\w.]*\.(?:{_WRAPPED}|{_UNWRAPPED})\b"),
    re.compile(rf"(?<![\w.])(?:android\.app\.)?{_UNWRAPPED}\s*[({{]"),
    re.compile(r"\bandroid\.app\.\w*Dialog\b"),
)
# A star import resolves these names to the originals unless the wrapper is imported by name.
_WINDOW_STAR_RE = re.compile(
    r"^import androidx\.compose\.(?:material3|ui\.window)\.\*", re.MULTILINE
)
_WINDOW_USE_RE = re.compile(rf"(?<![\w.])({_WRAPPED})\s*[({{]")

# Check 6. Retrofit's converter makes a plain Gson of its own when it is given none.
_BARE_CONVERTER_RE = re.compile(r"\bGsonConverterFactory\s*\.\s*create\(\s*\)")
_BARE_GSON_RE = re.compile(rf"\bGson\(\)|{_BARE_CONVERTER_RE.pattern}")


def _strip_comments(text: str) -> str:
    """Blank out comments, preserving newlines so reported line numbers stay true.

    Prose has to be able to discuss `Log.i` — this very repo's KDoc does — and a guard that
    fails on a comment is a guard someone switches off. Only real code is scanned.
    """

    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    return _LINE_COMMENT_RE.sub(blank, _BLOCK_COMMENT_RE.sub(blank, text))


def _code_only(text: str) -> str:
    """Blank comments and literals, keeping offsets and what a string template refers to."""

    def blank(m: re.Match[str]) -> str:
        out = list(re.sub(r"[^\n]", " ", m.group(0)))
        if m.group(0).startswith('"'):
            for t in _TEMPLATE_RE.finditer(m.group(0)):
                out[t.start() : t.end()] = re.sub(r"[${}]", " ", t.group(0))
        return "".join(out)

    return _NON_CODE_RE.sub(blank, text)


def _parameters(code: str, start: int) -> list[tuple[int, str]]:
    """Split the parameter list that opens just before `start` into (offset, source) pairs."""
    params: list[tuple[int, str]] = []
    depth = 0
    begin = start
    for i in range(start, len(code)):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                params.append((begin, code[begin:i]))
                break
            depth -= 1
        elif c == "," and depth == 0:
            params.append((begin, code[begin:i]))
            begin = i + 1
    return params


def _check_first_load(path: Path, text: str) -> list[str]:
    """Check 4: shapes compiled into a class that cannot be loaded. See the module docstring."""
    if _UNSHIPPED_TREE_RE.search(path.as_posix()):
        return []
    code = _code_only(text)
    hits = [(m.start(), "return@key") for m in _RETURN_KEY_RE.finditer(code)]
    for signature in _PARAMETERS_RE.finditer(code):
        params = _parameters(code, signature.end())
        named = [m.group(1) for _, p in params if (m := _PARAMETER_RE.search(p))]
        for offset, param in params:
            default = _LAMBDA_DEFAULT_RE.search(param)
            if not default:
                continue
            for name in named:
                # `x.name` is a member and `name =` labels an argument: neither is the parameter.
                if re.search(rf"(?<![.\w]){name}\b(?!\s*=(?!=))", param[default.end() :]):
                    hits.append((offset + default.start(), f"default lambda uses `{name}`"))
    return (
        [
            f"has a shape that can crash when the class first loads "
            f"({', '.join(f'line {code.count(chr(10), 0, at) + 1}: {what}' for at, what in hits)})"
            f" — make the parameter nullable and apply the default in the body, and use "
            f"an if/else instead of `return@key`"
        ]
        if hits
        else []
    )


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
    problems.extend(_check_first_load(path, text))
    problems.extend(_check_windows(path, text))
    problems.extend(_check_gson(path, text))
    return problems


def _check_gson(path: Path, text: str) -> list[str]:
    """Check 6: one Gson for the whole app. See the module docstring."""
    unshipped = _UNSHIPPED_TREE_RE.search(path.as_posix())
    pattern = _BARE_CONVERTER_RE if unshipped else _BARE_GSON_RE
    code = _code_only(text)
    lines = [str(code.count("\n", 0, m.start()) + 1) for m in pattern.finditer(code)]
    return [f"bare Gson at line {', '.join(lines)}: use AppGson (data/AppGson.kt)"] if lines else []


def _check_windows(path: Path, text: str) -> list[str]:
    """Check 5: every dialog, sheet and menu follows the app lock. See the module docstring."""
    posix = path.as_posix()
    if not re.search(r"/(?:app|operator)/src/", posix) or _UNSHIPPED_TREE_RE.search(posix):
        return []
    if any(posix.endswith(allowed) for allowed in _WINDOW_ALLOWLIST):
        return []

    code = _code_only(text)
    hits = [(m.start(), m.group(0)) for pattern in _WINDOW_RES for m in pattern.finditer(code)]
    # In the wrappers' own package the same-package name already wins over a star import.
    if _WINDOW_STAR_RE.search(code) and "package com.dossiermd.ui.design\n" not in code:
        hits += [
            (m.start(), m.group(1))
            for m in _WINDOW_USE_RE.finditer(code)
            if f"import com.dossiermd.ui.design.{m.group(1)}\n" not in code
        ]
    lines = sorted({(code.count("\n", 0, at) + 1, what.rstrip("({ \t")) for at, what in hits})
    return (
        [
            f"opens a window the app lock cannot cover "
            f"({', '.join(f'line {line}: {what}' for line, what in lines)}) — use the "
            f"same-named wrapper from com.dossiermd.ui.design (ui/design/AppWindows.kt)"
        ]
        if lines
        else []
    )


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
