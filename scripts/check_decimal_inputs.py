#!/usr/bin/env python3
"""Conservative decimal entry inventory, not whole-program data-flow analysis.

Exact counted exceptions cover reviewed integer controls, codecs and numeric math.
The CLI emits only path:line/rule, never source snippets or entered values.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# Reuse lexical infrastructure only; do not couple decimal policy to formatting policy.
try:
    from scripts.check_patient_formatting import Token, _expression_end, _lex
except ModuleNotFoundError:  # direct script invocation, including from web/
    from check_patient_formatting import Token, _expression_end, _lex

ROOT = Path(__file__).resolve().parents[1]
EXCEPTIONS = ROOT / "scripts/decimal_input_exceptions.json"
# A private extension tree, named by DM_EXTENSION_DIR, is held to the same rules: its web code
# under <dir>/web, its exceptions in <dir>/decimal_input_exceptions.json.
EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")
ROOTS = (
    "web/src",
    "android/app/src/main/java",
    "android/operator/src/main/java",
    "ios/DossierMD",
    *((f"{EXTENSION_DIR}/web",) if EXTENSION_DIR else ()),
)
FLOAT_CALLS = {
    "Number",
    "parseFloat",
    "parseDouble",
    "Double",
    "Float",
    "toDouble",
    "toDoubleOrNull",
    "toFloat",
    "toFloatOrNull",
}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str


@dataclass(frozen=True)
class Entry:
    path: str
    line: int
    rule: str
    symbol: str
    expression: str


def relative(path: Path) -> str:
    return (
        path.resolve().relative_to(ROOT).as_posix()
        if path.is_absolute() and path.is_relative_to(ROOT)
        else path.as_posix()
    )


def is_production(path: Path) -> bool:
    name = relative(path)
    return (
        any(name.startswith(root + "/") for root in ROOTS)
        and path.suffix in {".ts", ".tsx", ".kt", ".swift"}
        and not re.search(
            r"\.(?:test|spec|stories|fixtures)\.|/(?:__tests__|test|fixtures)/|/api\.gen\.ts$|/ApiModels\.generated\.kt$",
            name,
        )
    )


def production_paths() -> list[Path]:
    return sorted(
        p for root in ROOTS for p in (ROOT / root).rglob("*") if p.is_file() and is_production(p)
    )


def load_exceptions() -> list[dict]:
    """The reviewed exceptions: ``{reason: {path: {symbol: [expression, ...]}}}``, where an
    expression that a symbol holds twice is listed twice."""
    files = [EXCEPTIONS]
    if EXTENSION_DIR:
        files.append(ROOT / EXTENSION_DIR / "decimal_input_exceptions.json")
    return [
        {"path": path, "symbol": symbol, "expression": expression, "count": count, "reason": reason}
        for file in files
        for reason, paths in json.loads(file.read_text()).items()
        for path, symbols_of in paths.items()
        for symbol, expressions in symbols_of.items()
        for expression, count in Counter(expressions).items()
    ]


def tokens_for(source: str, path: Path) -> list[Token]:
    # Mask regex literals outside strings/comments, retaining their exact spelling.
    # The shared lexer already handles quoted and interpolated strings.
    if path.suffix in {".ts", ".tsx"}:
        pattern = re.compile(
            r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|(?P<regex>(?<=[=(,:])\s*/(?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\n\\])+/[dgimsuvy]*)"""
        )
        source = pattern.sub(
            lambda m: (
                m["regex"][: len(m["regex"]) - len(m["regex"].lstrip())]
                + json.dumps(m["regex"].strip())
                if m["regex"]
                else m[0]
            ),
            source,
        )
    return _lex(source, jsx=path.suffix == ".tsx")


def groups(tokens: list[Token]) -> dict[int, int]:
    pairs, stack = {}, []
    for i, t in enumerate(tokens):
        if t.kind != "code":
            continue
        if t.value in {"(", "[", "{"}:
            stack.append(i)
        elif (
            stack
            and t.value in {")", "]", "}"}
            and tokens[stack[-1]].value == {")": "(", "]": "[", "}": "{"}[t.value]
        ):
            pairs[stack.pop()] = i
    return pairs


def symbols(tokens: list[Token], pairs: dict[int, int]) -> list[tuple[str, int, int]]:
    result = []
    declarations = {
        "fun",
        "func",
        "function",
        "const",
        "val",
        "let",
        "var",
        "struct",
        "class",
        "object",
        "enum",
    }
    for i, t in enumerate(tokens[:-1]):
        if (
            t.kind != "identifier"
            or t.value not in declarations
            or tokens[i + 1].kind != "identifier"
        ):
            continue
        j = i + 2
        while j < len(tokens) and tokens[j].value not in {"=", "{", ";", "}"}:
            if tokens[j].value in declarations or (
                tokens[j].value == "," and t.value not in {"fun", "func", "function"}
            ):
                break
            # Uninitialised properties and body-less data classes end at the line.
            if tokens[j].line > tokens[j - 1].line and t.value not in {"fun", "func", "function"}:
                break
            j = pairs[j] + 1 if j in pairs else j + 1
        if j >= len(tokens) or tokens[j].value not in {"=", "{"}:
            continue
        end = j
        if tokens[j].value == "{" and j in pairs:
            end = pairs[j]
        else:
            end = _expression_end(tokens, pairs, j + 1)
        result.append((tokens[i + 1].value, i, end))
    return result


def normalize(tokens: list[Token]) -> str:
    return " ".join(
        json.dumps(t.value, ensure_ascii=False) if t.kind == "string" else t.value for t in tokens
    )


def entries(path: Path, source: str) -> list[Entry]:
    if not is_production(path):
        return []
    tokens = tokens_for(source, path)
    values = [t.value for t in tokens]
    pairs = groups(tokens)
    backwards = {end: start for start, end in pairs.items()}
    declarations = symbols(tokens, pairs)
    out: dict[tuple[int, int, str], Entry] = {}

    def add(start: int, end: int, rule: str) -> None:
        containing = [(name, a, b) for name, a, b in declarations if a <= start <= b]
        symbol = (
            ".".join(name.split(".")[-1] for name, _, _ in sorted(containing, key=lambda d: d[1]))
            or "<top-level>"
        )
        out[start, end, rule] = Entry(
            relative(path), tokens[start].line, rule, symbol, normalize(tokens[start:end])
        )

    def receiver(start: int) -> int:
        # Walk one balanced member/call receiver, without swallowing its enclosing call.
        while start > 0 and values[start] == "!":
            start -= 1
        if start in backwards:
            start = backwards[start]
            if start > 0 and (
                tokens[start - 1].kind == "identifier" or values[start - 1] in {")", "]", "!"}
            ):
                if values[start - 1] not in {"if", "when", "while", "return", "switch"}:
                    start = receiver(start - 1)
        if start >= 2 and values[start - 1] in {".", "?."} and values[start - 2] != ".":
            start = receiver(start - 2)
        return start

    for i, token in enumerate(tokens):
        v = token.value
        following = values[i + 1] if i + 1 < len(tokens) else ""
        previous = values[i - 1] if i else ""
        # References/aliases are guarded at their extraction point as well as calls.
        floating = token.kind == "identifier" and v in FLOAT_CALLS
        callable_reference = path.suffix == ".kt" and values[max(0, i - 2) : i] == [":", ":"]
        bracket = (
            token.kind == "string"
            and v in FLOAT_CALLS
            and previous == "["
            and following == "]"
            and i >= 2
            and (
                (
                    tokens[i - 2].kind == "identifier"
                    and values[i - 2]
                    not in {"return", "throw", "yield", "await", "case", "new", "else"}
                )
                or values[i - 2] in {")", "]", "?.", "!"}
            )
        )
        if floating or bracket:
            start, end = i, i + 1
            if bracket:
                start = receiver(i - 3 if values[i - 2] == "?." else i - 2)
                end = i + 2
            elif previous in {".", "?."}:
                start = receiver(i - 2)
            elif callable_reference:
                start = receiver(i - 3) if i >= 3 else i - 2
            if end + 1 < len(tokens) and values[end] == "." and values[end + 1] == "init":
                end += 2
            if end < len(tokens) and values[end] == "(" and end in pairs:
                add(start, pairs[end] + 1, "floating-conversion")
            elif v.startswith("to") and "import" in values[max(0, i - 8) : i]:
                add(start, end, "floating-conversion")
            elif (
                end > i + 1
                or previous == "="
                or callable_reference
                or (
                    path.suffix in {".ts", ".tsx"}
                    and (
                        following in {";", ",", ")", "}", "]"}
                        or (i + 1 < len(tokens) and tokens[i + 1].line > token.line)
                    )
                )
            ):
                javascript = path.suffix in {".ts", ".tsx"}
                if previous in {".", "?."} and v == "Number" and not javascript:
                    continue
                # Avoid type declarations; Number/Double used as a value is unsafe.
                if previous not in {"is", "as", "->", "<"} and (
                    previous != ":" or javascript or callable_reference
                ):
                    # Never authorize a bare constructor for a static member or callback.
                    # The reviewed expression includes its property/arguments or data source.
                    while end + 1 < len(tokens) and values[end] in {".", "?."}:
                        end += 2
                    if end in pairs and values[end] == "(":
                        end = pairs[end] + 1
                    before_reference = (
                        values[start - 1] if callable_reference and start else previous
                    )
                    if (
                        before_reference in {"(", ","}
                        and end < len(values)
                        and values[end] in {")", ","}
                    ):
                        calls = [a for a, b in pairs.items() if a < i < b and values[a] == "("]
                        if calls:
                            opening = max(calls)
                            if opening and tokens[opening - 1].kind == "identifier":
                                start, end = receiver(opening - 1), pairs[opening] + 1
                    add(start, end, "floating-conversion")
        if v == "Decimal" and previous == ".":
            add(receiver(i - 2), i + 1, "decimal-keyboard")
        if v == "decimalPad" and previous == ".":
            add(i - 1, i + 1, "decimal-keyboard")
        if (
            token.kind in {"identifier", "string"}
            and v in {"type", "inputMode"}
            and following in {"=", ":"}
        ):
            end = i + 2
            if end in pairs:
                end = pairs[end]
            else:
                end += 1
            props = tokens[i + 2 : end]
            target = "number" if v == "type" else "decimal"
            known = any(t.kind == "string" and t.value == target for t in props)
            for prop in props:
                if prop.kind == "identifier":
                    aliases = {target}
                    for j in range(i - 2):
                        if values[j + 1] == "=" and values[j + 2] in aliases:
                            aliases.add(values[j])
                    known |= prop.value in aliases
            if known:
                # Pin the full opening tag for an integer control, including its value
                # and callback, so one integer field cannot authorize a decimal sibling.
                tags = [j for j in range(i) if tokens[j].kind == "jsx-open"]
                tag = tags[-1] if tags else None
                if (
                    v == "type"
                    and tag is not None
                    and not any(values[j] == ">" for j in range(tag, i))
                ):
                    j = i
                    while j < len(tokens) and values[j] != ">":
                        j = pairs[j] + 1 if j in pairs else j + 1
                    add(tag, min(j + 1, len(tokens)), "number-control")
                else:
                    add(i, end, "number-control" if v == "type" else "decimal-keyboard")
        if path.suffix in {".ts", ".tsx"} and v == "+" and token.kind == "code":
            if (
                (not i or tokens[i - 1].kind != "string")
                and previous in {"=", "=>", "(", ":", ",", "return", "[", "?", "||", "??"}
                and i + 1 < len(tokens)
                and (tokens[i + 1].kind == "identifier" or following == "(")
            ):
                end = pairs[i + 1] + 1 if i + 1 in pairs else i + 2
                while end < len(tokens):
                    if end in pairs:
                        end = pairs[end] + 1
                    elif end + 1 < len(tokens) and values[end] in {".", "?."}:
                        end += 2
                    else:
                        break
                add(i, end, "unary-conversion")
        if (
            v in {"filter", "replace", "replaceAll", "replacingOccurrences"}
            and token.kind == "identifier"
        ):
            end = pairs.get(i + 1)
            if end is not None:
                arguments = []
                start = i + 2
                while start < end:
                    stop = start
                    while stop < end and not (tokens[stop].kind == "code" and values[stop] == ","):
                        stop = pairs[stop] + 1 if stop in pairs else stop + 1
                    arguments.append(tokens[start:stop])
                    start = stop + 1
                if path.suffix == ".kt" and following == "(":
                    # Kotlin's final transform argument may follow the parentheses.
                    trailing = end + 1
                    # Annotations can precede a lambda's optional label.
                    while trailing < len(tokens) and values[trailing] == "@":
                        trailing += 1
                        if trailing in pairs and values[trailing] == "[":
                            trailing = pairs[trailing] + 1
                        elif trailing < len(tokens) and tokens[trailing].kind == "identifier":
                            trailing += 1
                            while (
                                trailing + 1 < len(tokens)
                                and values[trailing] == "."
                                and tokens[trailing + 1].kind == "identifier"
                            ):
                                trailing += 2
                            if trailing in pairs and values[trailing] == "(":
                                trailing = pairs[trailing] + 1
                        else:
                            break
                    if (
                        trailing + 1 < len(tokens)
                        and tokens[trailing].kind == "identifier"
                        and values[trailing + 1] == "@"
                    ):
                        trailing += 2
                    if trailing in pairs and values[trailing] == "{":
                        arguments.append(tokens[trailing : pairs[trailing] + 1])
                        end = pairs[trailing]
                part = tokens[i + 1 : end + 1]
                named = {
                    arg[0].value: arg[2:]
                    for arg in arguments
                    if len(arg) >= 3 and arg[0].kind == "identifier" and arg[1].value in {":", "="}
                }
                pattern = next(
                    (named[key] for key in ("of", "oldValue", "regex") if key in named),
                    arguments[0] if arguments else [],
                )
                replacement = next(
                    (
                        named[key]
                        for key in ("with", "newValue", "replacement", "transform")
                        if key in named
                    ),
                    arguments[1] if len(arguments) > 1 else [],
                )
                if (
                    v in {"replace", "replaceAll", "replacingOccurrences"}
                    # Regex literals/constructor arguments retain their spelling as
                    # string tokens too: /,/g, Regex("[.,]") and Swift regex options.
                    and any(t.kind == "string" and any(c in t.value for c in ",.") for t in pattern)
                    # Include callbacks returning empty text, not just literals.
                    and any(t.kind == "string" and t.value == "" for t in replacement)
                ) or any(
                    t.value in {"isDigit", "isNumber", "isWholeNumber"}
                    or (
                        t.kind == "string"
                        and (
                            any(s in t.value for s in ("0-9", "\\d", "decimalDigits"))
                            and not any(s in t.value for s in ("a-z", "A-Z", "a-f", "p{L}"))
                        )
                    )
                    for t in part
                ):
                    add(receiver(i - 2) if previous == "." else i, end + 1, "numeric-filter")
    return list(out.values())


def valid_exception(record: dict) -> bool:
    return (
        set(record) == {"path", "symbol", "expression", "count", "reason"}
        and all(
            isinstance(record[k], str) and record[k].strip()
            for k in ("path", "symbol", "expression", "reason")
        )
        and is_production(Path(record["path"]))
        and not any(c in record["path"] + record["symbol"] for c in "*?[]\\")
        and ".." not in Path(record["path"]).parts
        and record["symbol"] != "<top-level>"
        and not re.search(r"\(\s*\*\s*\)|\.\*", record["expression"])
        and type(record["count"]) is int
        and record["count"] > 0
        and bool(re.match(r"E(?:0[1-9]|1[01]):\s+\S", record["reason"]))
    )


def _check(sources: dict[Path, str], *, full: bool = False) -> list[Violation]:
    try:
        records = load_exceptions()
    except (ValueError, OSError, AttributeError, TypeError):
        return [Violation(relative(EXCEPTIONS), 1, "invalid-exceptions")]
    if not isinstance(records, list) or any(
        not isinstance(r, dict) or not valid_exception(r) for r in records
    ):
        return [Violation(relative(EXCEPTIONS), 1, "invalid-exceptions")]
    allowed = {(r["path"], r["symbol"], r["expression"]): r for r in records}
    if len(allowed) != len(records):
        return [Violation(relative(EXCEPTIONS), 1, "duplicate-exception")]
    found = [entry for path, source in sources.items() for entry in entries(path, source)]
    counts = Counter((e.path, e.symbol, e.expression) for e in found)
    violations = [
        Violation(e.path, e.line, e.rule)
        for e in found
        if (e.path, e.symbol, e.expression) not in allowed
    ]
    scanned = {relative(p) for p in sources}
    for key, record in allowed.items():
        if (full or record["path"] in scanned) and counts[key] != record["count"]:
            line = next((e.line for e in found if (e.path, e.symbol, e.expression) == key), 1)
            violations.append(Violation(record["path"], line, "exception-count"))
    return sorted(set(violations), key=lambda v: (v.path, v.line, v.rule))


def check_source(path: Path, source: str) -> list[Violation]:
    return _check({path: source})


def check_paths(paths: list[Path]) -> list[Violation]:
    return _check(
        {path: path.read_text() for path in paths}, full=set(paths) == set(production_paths())
    )


def main() -> int:
    paths = [Path(p) for p in sys.argv[1:]] if sys.argv[1:] else production_paths()
    try:
        violations = check_paths(paths)
    except OSError:
        violations = [Violation("scripts/check_decimal_inputs.py", 1, "unreadable-input")]
    for v in violations:
        print(f"{v.path}:{v.line}/{v.rule}")
    return bool(violations)


if __name__ == "__main__":
    raise SystemExit(main())
