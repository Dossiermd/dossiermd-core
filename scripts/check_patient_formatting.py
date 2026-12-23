#!/usr/bin/env python3
"""Bounded lexical guard for patient date/clock display.

This is a source boundary, not whole-program type or taint analysis. It follows
local assignments within brace scopes and inspects known display sinks. Rendered
tests remain necessary for values passed between functions/components. No source
text or patient values are printed by the CLI.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str


@dataclass(frozen=True)
class Token:
    value: str
    line: int
    kind: str = "code"


def _tag_end(source: str, start: int) -> int | None:
    """A JSX tag ends outside attribute expressions and quoted attributes."""
    if not re.match(r"</?(?:[A-Za-z_$][\w$.-]*|>)", source[start:]):
        return None
    depth, quote = 0, ""
    i = start + 1
    while i < len(source):
        c = source[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in "\"'`":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0:
            if c == ">":
                return i
            if c in "<;,|?():":
                return None
        i += 1
    return None


def _lex(source: str, line: int = 1, *, jsx: bool = False) -> list[Token]:
    """Keep strings as literals, recursively lexing executable interpolations."""
    out: list[Token] = []
    i = 0
    braces = 0
    elements: list[int] = []
    while i < len(source):
        c = source[i]
        text = bool(elements) and elements[-1] == braces
        if jsx and c == "<":
            candidate = (
                text
                or source.startswith("</", i)
                or not out
                or out[-1].kind != "identifier"
                or out[-1].value == "return"
            )
            end = _tag_end(source, i) if candidate else None
            if end is not None and not (end + 1 < len(source) and source[end + 1] == "("):
                closing = source.startswith("</", i)
                out.append(Token("<", line, "jsx-close" if closing else "jsx-open"))
                out.extend(_lex(source[i + 1 : end], line, jsx=True))
                line += source[i : end + 1].count("\n")
                out.append(Token(">", line))
                if closing:
                    if elements:
                        elements.pop()
                elif source[end - 1] != "/":
                    elements.append(braces)
                i = end + 1
                continue
        if text and c not in "<{":
            end = i + 1
            while end < len(source) and source[end] not in "<{":
                end += 1
            out.append(Token(source[i:end], line, "jsx-text"))
            line += source[i:end].count("\n")
            i = end
            continue
        if c.isspace():
            line += c == "\n"
            i += 1
        elif source.startswith("//", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = len(source) if end < 0 else end + 2
            line += source[i:end].count("\n")
            i = end
        elif c in "\"'`" and not (
            c == "'" and i > 0 and source[i - 1].isalnum() and source[i + 1 : i + 2].isalnum()
        ):
            quote_line = line
            quote = c * 3 if source.startswith(c * 3, i) else c
            i += len(quote)
            start, start_line = i, line
            parts: list[Token] = []
            while i < len(source) and not source.startswith(quote, i):
                marker = "${" if source.startswith("${", i) else ""
                if source.startswith("\\(", i):
                    marker = "\\("
                if marker:
                    parts.append(Token(source[start:i], start_line, "string"))
                    closer = "}" if marker == "${" else ")"
                    opener = "{" if closer == "}" else "("
                    j, depth = i + 2, 1
                    # Match interpolation delimiters while respecting quoted strings.
                    quoted = ""
                    while j < len(source) and depth:
                        ch = source[j]
                        if quoted:
                            if ch == "\\":
                                j += 2
                                continue
                            if ch == quoted:
                                quoted = ""
                        elif ch in "\"'`":
                            quoted = ch
                        elif ch == opener:
                            depth += 1
                        elif ch == closer:
                            depth -= 1
                        j += 1
                    parts.append(Token("(", line))
                    parts.extend(_lex(source[i + 2 : j - 1], line, jsx=jsx))
                    parts.append(Token(")", line + source[i:j].count("\n")))
                    line += source[i:j].count("\n")
                    i = j
                    start, start_line = i, line
                elif (
                    c != "'" and source[i] == "$" and re.match(r"[A-Za-z_]", source[i + 1 : i + 2])
                ):
                    parts.append(Token(source[start:i], start_line, "string"))
                    match = next(re.finditer(r"\$([A-Za-z_]\w*)", source[i:]))
                    parts.append(Token(match[1], line, "identifier"))
                    i += len(match[0])
                    start, start_line = i, line
                elif source[i] == "\\":
                    i += 2
                else:
                    line += source[i] == "\n"
                    i += 1
            parts.append(Token(source[start:i], start_line, "string"))
            if len(parts) > 1:
                out.extend([Token("(", quote_line), *parts, Token(")", line)])
            else:
                out.extend(parts)
            i += len(quote)
        elif c.isalpha() or c in "_$":
            attribute = re.match(r"aria-(?:label|description)\b", source[i:]) if jsx else None
            match = attribute or next(re.finditer(r"[\w$]+", source[i:]))
            out.append(Token(match[0], line, "identifier"))
            i += len(match[0])
        elif c.isdigit():
            match = next(re.finditer(r"[\d.]+", source[i:]))
            out.append(Token(match[0], line, "number"))
            i += len(match[0])
        else:
            op = next(
                (
                    v
                    for v in ("?.", "=>", "??", "?:", "&&", "||", "==", "!=", "->")
                    if source.startswith(v, i)
                ),
                c,
            )
            out.append(Token(op, line))
            braces += (op == "{") - (op == "}")
            i += len(op)
    return out


def _groups(tokens: list[Token]) -> dict[int, int]:
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for i, token in enumerate(tokens):
        if token.value in ("(", "[", "{"):
            stack.append(i)
        elif token.value in (")", "]", "}") and stack:
            if tokens[stack[-1]].value == {")": "(", "]": "[", "}": "{"}[token.value]:
                start = stack.pop()
                pairs[start] = i
    return pairs


CANONICAL = {
    "formatDate",
    "formatDateTime",
    "formatTime",
    "formatClock",
    "formatClockMinutes",
    "formatShortDay",
    "fmtDate",
    "fmtDateTime",
    "fmtTime",
    "fmtTimeMinutes",
    "fmtShortDay",
    "fmtShortDate",
    "fmtInstant",
    "fmtDay",
    "fmtDayHeading",
    "fmtMonthName",
    "fmtCalendarHeading",
    "fmtWeekdayName",
}
DATE_NAME = re.compile(
    r"(?:.*_(?:at|on|date|timestamp)|.*(?:At|Date|Timestamp)|birth_date|scheduled_for|date|day|timestamp|lastSync|exportedOn)$"
)
CLOCK_NAME = re.compile(r"(?:.*_(?:time|clock)|scheduled_time|clock|HHMM)$")
DISPLAY_KEYS = {
    "title",
    "sub",
    "subtitle",
    "label",
    "aria-label",
    "aria-description",
    "alt",
    "contentDescription",
    "accessibilityLabel",
    "accessibilityValue",
    "dateText",
    "timeText",
}
DISPLAY_CALLS = {
    "Text",
    "MutedText",
    "DetailRow",
    "InfoRow",
    "MetaRow",
    "LabeledRow",
    "accessibilityLabel",
    "accessibilityValue",
    "accessibilityHint",
}
CANONICAL_FILES = {
    "web/src/lib/utils.ts",
    "android/app/src/main/java/com/dossiermd/ui/DateFormat.kt",
    "ios/DossierMD/UI/DateFormat.swift",
}
INPUT_FILES = {
    "web/src/components/ui/input.tsx",
    "android/app/src/main/java/com/dossiermd/ui/Pickers.kt",
    # Only wraps the picker so the app lock can hide it; a caller outside Pickers.kt still fails.
    "android/app/src/main/java/com/dossiermd/ui/design/AppWindows.kt",
    "ios/DossierMD/UI/Pickers.swift",
}


def _path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _expression_end(tokens: list[Token], pairs: dict[int, int], start: int) -> int:
    i = start
    while i < len(tokens):
        if tokens[i].value in (";", ",", "}", ")", "]"):
            break
        if i > start and tokens[i].line > tokens[i - 1].line:
            if tokens[i].value not in (".", "?.", "?", ":", "||", "&&", "??", "?:") and tokens[
                i - 1
            ].value not in ("=", "?", ":", "||", "&&", "??", "?:", "+", "=>"):
                break
        if i in pairs:
            i = pairs[i] + 1
        else:
            i += 1
    return i


@dataclass(frozen=True)
class Binding:
    raw: frozenset[str] = frozenset()
    symbol: str = ""
    constant: str | None = None
    formatted: bool = False


def _named(value: str) -> Binding:
    raw = (
        "raw-date-display"
        if value in ("dateOf", "Date") or DATE_NAME.fullmatch(value)
        else "raw-clock-display"
        if value == "fmtClock" or CLOCK_NAME.fullmatch(value)
        else ""
    )
    return Binding(frozenset([raw]) if raw else frozenset(), value)


def _member(base: Binding, key: str) -> Binding:
    if key == "self":
        return base
    symbol = f"{base.symbol}.{key}"
    if key in (
        "DateFormatter",
        "SimpleDateFormat",
        "DateTimeFormatter",
        "DateTimeFormatterBuilder",
    ):
        symbol = key
    raw = _named(key).raw or (
        base.raw
        if key
        in (
            "slice",
            "prefix",
            "substring",
            "toString",
            "toISOString",
            "format",
            "string",
            "formatted",
            "let",
            "map",
            "flatMap",
            "orEmpty",
            "ifBlank",
            "toLocaleString",
            "toLocaleDateString",
            "toLocaleTimeString",
            "prototype",
        )
        else frozenset()
    )
    if key in (
        "length",
        "count",
        "getTime",
        "getDate",
        "getDay",
        "getMonth",
        "getFullYear",
        "compareTo",
        "timeIntervalSince1970",
        "dayOfMonth",
        "dayOfWeek",
        "year",
        "monthValue",
    ):
        raw = frozenset()
    return Binding(raw, symbol)


def _reference(
    tokens: list[Token], start: int, env: dict[str, Binding], pairs: dict[int, int]
) -> tuple[Binding, int]:
    base = env.get(tokens[start].value, _named(tokens[start].value))
    j = start + 1
    while j < len(tokens):
        if tokens[j].value in (".", "?."):
            j += 1
            if j >= len(tokens):
                break
            if tokens[j].kind == "identifier":
                base = _member(base, tokens[j].value)
                j += 1
                continue
        if tokens[j].value == "[" and j in pairs:
            end = pairs[j]
            key = tokens[j + 1] if j + 2 == end else None
            constant = (
                (key.value if key.kind == "string" else env.get(key.value, Binding()).constant)
                if key
                else None
            )
            if constant is None:
                # An ISO dictionary key is not the dictionary's displayed value.
                base = Binding(base.raw, base.symbol)
            else:
                base = _member(base, constant)
            j = end + 1
        else:
            break
    return base, j


def _raw(tokens: list[Token], env: dict[str, Binding]) -> set[str]:
    env = dict(env)
    pairs = _groups(tokens)
    # Conditions choose a label; their dates are not themselves displayed.
    j = 0
    while j < len(tokens):
        if tokens[j].value in ("?", "&&"):
            return _raw(tokens[j + 1 :], env)
        j = pairs[j] + 1 if j in pairs else j + 1
    result: set[str] = set()
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.value == "if" and i + 1 in pairs and tokens[i + 1].value == "(":
            i = pairs[i + 1] + 1  # Kotlin's condition chooses text; it is not displayed.
            continue
        if token.value == "else":
            i += 1  # An interpolated branch starts with "("; else is not a function call.
            continue
        if (
            token.value == "<"
            and i + 1 < len(tokens)
            and (tokens[i + 1].kind == "identifier" or tokens[i + 1].value in ("/", ">"))
        ):
            # JSX has its own attribute/child sinks in check_source. Treating the
            # entire element as text would mistake input wire values for labels.
            break
        if (
            token.value in ("let", "var", "val", "const")
            and i + 2 < len(tokens)
            and tokens[i + 1].kind == "identifier"
        ):
            j = i + 2
            while j < len(tokens) and tokens[j].value not in ("=", ";", "{", "}"):
                j += 1
            if j < len(tokens) and tokens[j].value == "=":
                end = _expression_end(tokens, pairs, j + 1)
                if i > 0 and tokens[i - 1].value in ("if", "guard", ","):
                    end = next((k for k in range(j + 1, end) if tokens[k].value == "{"), end)
                env[tokens[i + 1].value] = _binding(tokens[j + 1 : end], env)
                i = end
                continue
        if token.kind == "identifier":
            base, j = _reference(tokens, i, env, pairs)
            if j in pairs and tokens[j].value == "(":
                args = tokens[j + 1 : pairs[j]]
                leaf = base.symbol.rsplit(".", 1)[-1]
                if leaf in CANONICAL:
                    base = Binding()
                elif leaf in (
                    "DateTimeFormat",
                    "DateFormatter",
                    "SimpleDateFormat",
                ) or base.symbol.startswith("DateTimeFormatter.of"):
                    # An allowed parser/key formatter is still not a display adapter.
                    base = Binding(frozenset({"raw-date-display"}), base.symbol)
                elif leaf in (
                    "String",
                    "dateOf",
                    "fmtClock",
                    "substring",
                    "prefix",
                    "slice",
                    "toString",
                    "toISOString",
                    "append",
                    "appendLine",
                    "mutableStateOf",
                ):
                    base = Binding(base.raw | _raw(args, env), base.symbol)
                    if (
                        leaf in ("slice", "substring")
                        and [t.value for t in args] == ["0", ",", "4"]
                    ) or (leaf == "prefix" and [t.value for t in args] == ["4"]):
                        base = Binding()  # A civil onset-year field is not a raw date label.
                elif "." not in base.symbol and leaf != "Date":
                    # Unknown function results require rendered coverage; this guard
                    # follows local values, not interprocedural return types.
                    base = Binding()
                i = pairs[j] + 1
                # Chained operations after a call (including new Date().toLocaleString).
                while i < len(tokens) and tokens[i].value in (".", "?.") and i + 1 < len(tokens):
                    base = _member(base, tokens[i + 1].value)
                    i += 2
                    if i in pairs and tokens[i].value == "(":
                        i = pairs[i] + 1
            else:
                i = j
                leaf = base.symbol.rsplit(".", 1)[-1]
                if (
                    i in pairs
                    and tokens[i].value == "{"
                    and leaf in ("let", "map", "flatMap", "buildString")
                ):
                    body_env = {**env, "it": base, "$0": base}
                    base = Binding(frozenset(_raw(tokens[i + 1 : pairs[i]], body_env)))
                    i = pairs[i] + 1
            result |= base.raw
            continue
        elif token.kind == "string":
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.*)?", token.value):
                result.add("raw-date-display")
            elif re.fullmatch(r"[0-2]\d:[0-5]\d(?::[0-5]\d)?", token.value):
                result.add("raw-clock-display")
        elif i in pairs:
            result |= _raw(tokens[i + 1 : pairs[i]], env)
            i = pairs[i] + 1
            continue
        i += 1
    return result


def _binding(tokens: list[Token], env: dict[str, Binding]) -> Binding:
    if len(tokens) == 1 and tokens[0].kind == "string":
        return Binding(frozenset(_raw(tokens, env)), constant=tokens[0].value)
    if tokens and tokens[0].kind == "identifier":
        base, end = _reference(tokens, 0, env, _groups(tokens))
        if end == len(tokens):
            return base
    raw = frozenset(_raw(tokens, env))
    references = [
        t
        for i, t in enumerate(tokens)
        if t.kind == "identifier" and (i == 0 or tokens[i - 1].value not in (".", "?."))
    ]
    formatted = any(
        t.value in CANONICAL or env.get(t.value, Binding()).formatted for t in references
    )
    return Binding(raw, formatted=formatted)


@dataclass(frozen=True)
class ExceptionRecord:
    path: str
    declaration: str
    rule: str
    reason: str


# These allow construction/API calls only. They cannot suppress a display sink.
EXCEPTIONS = (
    ExceptionRecord(
        "web/src/lib/doseSchedule.ts",
        "todayIn",
        "platform-date-api",
        "Schedule-owned timezone validation and ISO day keys.",
    ),
    ExceptionRecord(
        "web/src/lib/doseSchedule.ts",
        "doseDueAt",
        "platform-date-api",
        "Schedule-zone wall-to-instant arithmetic with DST folds/gaps, never display.",
    ),
    ExceptionRecord(
        "web/src/lib/measurementBackEntry.ts",
        "zoneOffsetMs",
        "platform-date-api",
        "Back-entry account-zone offset arithmetic for strict reading times; never display.",
    ),
    ExceptionRecord(
        "web/src/lib/measurementBackEntry.ts",
        "zoneFormatters",
        "platform-date-api",
        "Per-zone cache of zoneOffsetMs's offset formatter (type only); never display.",
    ),
    ExceptionRecord(
        "web/src/lib/episodes.ts",
        "episodeDay",
        "platform-date-api",
        "Episode ISO day keys for arithmetic.",
    ),
    ExceptionRecord(
        "web/src/lib/hubChart.ts",
        "resolvedWindowDates",
        "platform-date-api",
        "Response-zone ISO request bounds.",
    ),
    ExceptionRecord(
        "viewer/src/data/measurementSummary.ts",
        "partsFormatter",
        "platform-date-api",
        "Summary reducer port: a fixed-locale parts formatter for zone day/hour/weekday bucketing, "
        "never display.",
    ),
    ExceptionRecord(
        "web/src/lib/voice.ts",
        "zonedYmd",
        "platform-date-api",
        "Voice draft ISO day serialization.",
    ),
    ExceptionRecord(
        "web/src/lib/api.ts",
        "voiceJournalDay",
        "platform-date-api",
        "ISO day in the request's zone that sealed voice-journal prose is bound to "
        "(must equal the server's filing day); never display.",
    ),
    ExceptionRecord(
        "web/src/lib/rollup.ts",
        "clampWindow",
        "platform-date-api",
        "ISO raw-window floor, never display.",
    ),
    ExceptionRecord(
        "android/app/src/main/java/com/dossiermd/data/LibreLinkUpClient.kt",
        "TS_FORMATS",
        "platform-date-api",
        "Fixed vendor timestamp parsers.",
    ),
    ExceptionRecord(
        "android/app/src/main/java/com/dossiermd/ui/MeasurementBackEntry.kt",
        "DATE",
        "platform-date-api",
        "Back-entry strict ISO day key parser/serializer; display goes through DateField.",
    ),
    ExceptionRecord(
        "android/app/src/main/java/com/dossiermd/ui/MeasurementBackEntry.kt",
        "TIME",
        "platform-date-api",
        "Back-entry strict HH:mm key parser/serializer; display goes through TimeField/fmtTime.",
    ),
    ExceptionRecord(
        "android/app/src/main/java/com/dossiermd/ui/VoiceCard.kt",
        "HHMM",
        "platform-date-api",
        "Voice draft HH:mm serializer.",
    ),
    ExceptionRecord(
        "android/app/src/main/java/com/dossiermd/ui/EpisodesScreen.kt",
        "AddEpisodeDialog",
        "platform-date-api",
        "HH:mm wire prefill for the canonical time input.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Data/LibreLinkUpClient.swift",
        "TS_FORMATS",
        "platform-date-api",
        "Fixed vendor timestamp parsers.",
    ),
    ExceptionRecord(
        "ios/DossierMD/UI/Hubs.swift",
        "hubNaive",
        "platform-date-api",
        "Strict UTC response timestamp parser.",
    ),
    ExceptionRecord(
        "ios/DossierMD/UI/Hubs.swift",
        "hubWindowDates",
        "platform-date-api",
        "Response-zone ISO window keys.",
    ),
    ExceptionRecord(
        "ios/DossierMD/UI/Hubs.swift",
        "hubRequestBounds",
        "platform-date-api",
        "Inclusive response-zone ISO request bounds.",
    ),
    ExceptionRecord(
        "ios/DossierMD/UI/RegimenOverlay.swift",
        "laneFormatter",
        "platform-date-api",
        "Zone-free UTC-noon overlay parsing and ISO storage.",
    ),
    ExceptionRecord(
        "ios/DossierMD/UI/Nutrients.swift",
        "dailyTotals",
        "platform-date-api",
        "UTC ISO day keys for nutrition aggregation, never display labels.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Data/Offline/IntakeCoverage.swift",
        "savedIntakeCoverage",
        "platform-date-api",
        "Conservative historic ISO coverage bounds.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Data/DossierMDRepository.swift",
        "localDate",
        "platform-date-api",
        "Health import local ISO date keys.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Health/HealthKitManager.swift",
        "localDayFmt",
        "platform-date-api",
        "HealthKit import ISO day keys.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Screens/PersonScreen.swift",
        "readingTimestamp",
        "platform-date-api",
        "Account-zone ISO measurement write serialization.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Screens/SleepScreen.swift",
        "sleepClockIso",
        "platform-date-api",
        "Sleep-zone wall clock to ISO instant write serialization, never display.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Screens/EpisodesScreen.swift",
        "AddEpisodeDialog.save",
        "platform-date-api",
        "HH:mm dirty comparison preserves the original write instant.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Screens/EpisodesScreen.swift",
        "AddEpisodeDialog.body",
        "platform-date-api",
        "HH:mm onAppear prefill for the canonical time input.",
    ),
    ExceptionRecord(
        "ios/DossierMD/Data/WidgetRefresh.swift",
        "clock",
        "platform-date-api",
        "HH:mm next-item selection key, never a prepared display string.",
    ),
)


def _declarations(tokens: list[Token], pairs: dict[int, int]) -> list[tuple[str, int, int]]:
    declarations: list[tuple[str, int, int]] = []
    types: list[tuple[str, int, int]] = []
    for i, token in enumerate(tokens[:-1]):
        if (
            token.value
            not in (
                "function",
                "fun",
                "func",
                "const",
                "let",
                "val",
                "var",
                "struct",
                "class",
                "object",
                "enum",
            )
            or tokens[i + 1].kind != "identifier"
        ):
            continue
        j = i + 2
        while j < len(tokens) and tokens[j].value not in ("=", "{", ";", "}"):
            if (
                j > i + 2
                and tokens[j].line > tokens[j - 1].line
                and tokens[j].value in ("let", "var", "val", "func", "fun")
            ):
                break
            j = pairs[j] + 1 if j in pairs else j + 1
        if j >= len(tokens) or tokens[j].value not in ("=", "{"):
            continue
        if token.value in ("function", "fun", "func") and j in pairs:
            after_type = pairs[j] + 1
            if after_type < len(tokens) and tokens[after_type].value == "{":
                j = after_type
        end = (
            pairs[j]
            if tokens[j].value == "{" and j in pairs
            else _expression_end(tokens, pairs, j + 1)
        )
        name = tokens[i + 1].value
        parents = [t for t, start, finish in types if start < i < finish]
        declarations.append((".".join([*parents, name]), i, end))
        if token.value in ("struct", "class", "object", "enum"):
            types.append((name, i, end))
    return declarations


def _function_parameters(
    tokens: list[Token], pairs: dict[int, int]
) -> tuple[dict[int, dict[str, Binding]], dict[int, tuple[int, dict[str, Binding]]]]:
    result: dict[int, dict[str, Binding]] = {}
    expressions: dict[int, tuple[int, dict[str, Binding]]] = {}
    reverse_pairs = {end: start for start, end in pairs.items()}
    for i, token in enumerate(tokens):
        arrow = token.value == "=>"
        if not arrow and token.value not in ("function", "fun", "func"):
            continue
        if arrow:
            end = i - 1
            start = reverse_pairs[end] + 1 if end in reverse_pairs else end
            end = end if end in reverse_pairs else i
            body = i + 1
        else:
            start = i + 1
            while start < len(tokens) and tokens[start].value not in ("(", "{", ";"):
                start += 1
            if start not in pairs or tokens[start].value != "(":
                continue
            end = pairs[start]
            start += 1
            body = end + 1
        names: dict[str, Binding] = {}
        j = start
        while j < end:
            if tokens[j].kind == "identifier":
                name = tokens[j].value
                names[name] = _named(name)
                if (
                    j + 2 < end
                    and tokens[j + 1].value == ":"
                    and tokens[j + 2].value in ("Date", "LocalDate", "LocalDateTime", "Instant")
                ):
                    names[name] = Binding(frozenset({"raw-date-display"}), name)
                while j < end and tokens[j].value != ",":
                    j = pairs[j] + 1 if j in pairs else j + 1
            j += 1
        if arrow and body < len(tokens) and tokens[body].value != "{":
            expressions[body] = (_expression_end(tokens, pairs, body), names)
            continue
        while body < len(tokens) and tokens[body].value not in ("{", "=", ";", "}"):
            body += 1
        if body in pairs and pairs[body] + 1 < len(tokens) and tokens[pairs[body] + 1].value == "{":
            body = pairs[body] + 1
        if body < len(tokens) and tokens[body].value == "{":
            result[body] = names
    return result, expressions


def _check_source(path: Path, source: str, used: set[ExceptionRecord]) -> list[Violation]:

    name = _path(path)
    if name in CANONICAL_FILES:
        return []
    tokens = _lex(source, jsx=path.suffix == ".tsx")
    pairs = _groups(tokens)
    reverse_pairs = {finish: start for start, finish in pairs.items()}
    declarations = _declarations(tokens, pairs)
    parameters, expression_parameters = _function_parameters(tokens, pairs)
    issues: set[Violation] = set()
    scopes: list[dict[str, Binding]] = [{}]
    in_jsx = 0
    tag_end = -1
    jsx_expressions: list[tuple[int, int]] = []
    declared_lhs: set[int] = set()
    expression_scopes: list[int] = []
    i = 0

    def sink(start: int, end: int) -> None:
        if start >= end:
            return
        env = {k: v for scope in scopes for k, v in scope.items()}
        for rule in _raw(tokens[start:end], env):
            issues.add(Violation(name, tokens[start].line, rule))

    while i < len(tokens):
        while expression_scopes and i >= expression_scopes[-1]:
            scopes.pop()
            expression_scopes.pop()
        if i in expression_parameters:
            end, names = expression_parameters[i]
            scopes.append(dict(names))
            expression_scopes.append(end)
        token = tokens[i]
        val = token.value
        if token.kind == "jsx-text":
            text = token.value.strip()
            line = token.line + token.value[: len(token.value) - len(token.value.lstrip())].count(
                "\n"
            )
            for rule in _raw([Token(text, line, "string")], {}):
                issues.add(Violation(name, line, rule))
        while jsx_expressions and i > jsx_expressions[-1][0]:
            jsx_expressions.pop()
        env = {k: v for scope in scopes for k, v in scope.items()}
        if token.kind == "identifier":
            base, end = _reference(tokens, i, env, pairs)
            leaf = base.symbol.rsplit(".", 1)[-1]
            called = end < len(tokens) and tokens[end].value == "("
            receiver: list[Token] = []
            if i >= 2 and tokens[i - 1].value in (".", "?.") and i - 2 in reverse_pairs:
                start = reverse_pairs[i - 2]
                while start > 0 and (
                    tokens[start - 1].kind == "identifier" or tokens[start - 1].value in (".", "?.")
                ):
                    start -= 1
                receiver = tokens[start : i - 1]
            date_receiver = bool(base.raw) or bool(_raw(receiver, env))
            prohibited = (
                (
                    base.symbol == "Intl.DateTimeFormat"
                    or base.symbol.startswith("Intl.DateTimeFormat.")
                )
                or leaf in ("toLocaleDateString", "toLocaleTimeString")
                or (leaf == "toLocaleString" and date_receiver)
                or leaf
                in (
                    "monthSymbols",
                    "shortMonthSymbols",
                    "weekdaySymbols",
                    "shortWeekdaySymbols",
                    "standaloneMonthSymbols",
                )
                or (
                    leaf == "getDisplayName"
                    and (
                        any(
                            part in ("Month", "DayOfWeek", "month", "dayOfWeek")
                            for part in base.symbol.split(".")
                        )
                        or any(t.value in ("Month", "DayOfWeek") for t in receiver)
                    )
                )
                or (
                    base.symbol in ("DateFormatter", "SimpleDateFormat", "DateTimeFormatterBuilder")
                    and called
                )
                or base.symbol
                in (
                    "DateTimeFormatter.ofPattern",
                    "DateTimeFormatter.ofLocalizedDate",
                    "DateTimeFormatter.ofLocalizedTime",
                    "DateTimeFormatter.ofLocalizedDateTime",
                )
                or (
                    leaf == "formatted"
                    and called
                    and (
                        date_receiver
                        or any(
                            t.value in ("date", "time")
                            for t in tokens[end + 1 : pairs.get(end, end)]
                        )
                    )
                )
            )
            if prohibited:
                exception = next(
                    (
                        record
                        for record in EXCEPTIONS
                        if record.path == name
                        and record.rule == "platform-date-api"
                        and any(
                            start <= i <= finish
                            and (
                                declaration == record.declaration
                                or (
                                    "." not in record.declaration
                                    and declaration.rsplit(".", 1)[-1] == record.declaration
                                )
                            )
                            for declaration, start, finish in declarations
                        )
                    ),
                    None,
                )
                if exception:
                    used.add(exception)
                else:
                    issues.add(Violation(name, token.line, "platform-date-api"))
            if leaf in CANONICAL and called and end in pairs:
                arg_end = end + 1
                while arg_end < pairs[end] and tokens[arg_end].value != ",":
                    arg_end = pairs[arg_end] + 1 if arg_end in pairs else arg_end + 1
                args = tokens[end + 1 : arg_end]
                argument = _binding(args, env)
                direct_extraction = bool(argument.raw) and any(
                    t.value in ("dateOf", "slice", "prefix", "substring", "components")
                    for t in args
                )
                if direct_extraction or argument.formatted:
                    issues.add(Violation(name, token.line, "invalid-format-input"))
            if val in CANONICAL and called and end in pairs:
                after = pairs[end] + 1
                if (
                    after + 2 < len(tokens)
                    and tokens[after].value in (".", "?.")
                    and tokens[after + 1].value == "let"
                    and after + 2 in pairs
                ):
                    if any(t.value in CANONICAL for t in tokens[after + 3 : pairs[after + 2]]):
                        issues.add(Violation(name, token.line, "invalid-format-input"))
        if (
            val in ("DatePicker", "TimePicker", "DatePickerDialog", "TimePickerDialog")
            and name not in INPUT_FILES
        ):
            if i + 1 < len(tokens) and tokens[i + 1].value == "(":
                issues.add(Violation(name, token.line, "native-date-input"))
        if val in ("const", "let", "val", "var") and i + 2 < len(tokens):
            if tokens[i + 1].kind == "identifier":
                scopes[-1][tokens[i + 1].value] = _named(tokens[i + 1].value)
                if (
                    tokens[i + 2].value == "by"
                    and i + 3 < len(tokens)
                    and tokens[i + 3].value == "remember"
                ):
                    # Kotlin delegates hold their initializer's value across recompositions.
                    j = i + 4
                    if j in pairs and tokens[j].value == "(":
                        j = pairs[j] + 1
                    if j in pairs and tokens[j].value == "{":
                        scopes[-1][tokens[i + 1].value] = _binding(tokens[j + 1 : pairs[j]], env)
            if tokens[i + 1].value == "[" and i + 1 in pairs:
                end = pairs[i + 1]
                if end + 2 < len(tokens) and tokens[end + 1].value == "=":
                    value = _binding(tokens[end + 2 : _expression_end(tokens, pairs, end + 2)], env)
                    for part in tokens[i + 2 : end]:
                        if part.kind == "identifier":
                            scopes[-1][part.value] = value
            if tokens[i + 1].value == "{" and i + 1 in pairs:
                end = pairs[i + 1]
                if end + 2 < len(tokens) and tokens[end + 1].value == "=":
                    base, _ = _reference(tokens, end + 2, env, pairs)
                    j = i + 2
                    while j < end:
                        key = tokens[j].value
                        alias = (
                            tokens[j + 2].value
                            if j + 2 < end and tokens[j + 1].value == ":"
                            else key
                        )
                        scopes[-1][alias] = _member(base, key)
                        j += 3 if alias != key else 1
                        if j < end and tokens[j].value == ",":
                            j += 1
            j = i + 2
            while (
                j < len(tokens)
                and tokens[j].value not in ("=", ";", "{", "}")
                and tokens[j].line == token.line
            ):
                j += 1
            if j < len(tokens) and tokens[j].value == "=":
                end = _expression_end(tokens, pairs, j + 1)
                if i > 0 and tokens[i - 1].value in ("if", "guard", "while", ","):
                    end = next((k for k in range(j + 1, end) if tokens[k].value == "{"), end)
                scopes[-1][tokens[i + 1].value] = _binding(tokens[j + 1 : end], env)
                declared_lhs.add(i + 1)
        if val == "as" and i > 0 and i + 1 < len(tokens):
            scopes[-1][tokens[i + 1].value] = _named(tokens[i - 1].value)
        if val == "typealias" and i + 3 < len(tokens) and tokens[i + 2].value == "=":
            base, _ = _reference(tokens, i + 3, env, pairs)
            scopes[-1][tokens[i + 1].value] = base
        if (
            token.kind == "identifier"
            and i not in declared_lhs
            and i > tag_end
            and (i == 0 or tokens[i - 1].value not in ("(", ",", ".", "?."))
            and i + 1 < len(tokens)
            and tokens[i + 1].value == "="
            and val in env
        ):
            for scope in reversed(scopes):
                if val in scope:
                    scope[val] = _binding(
                        tokens[i + 2 : _expression_end(tokens, pairs, i + 2)], env
                    )
                    break
        if val in DISPLAY_CALLS and i + 1 in pairs and tokens[i + 1].value == "(":
            if i == 0 or tokens[i - 1].value not in ("fun", "func", "function"):
                start, end = i + 2, pairs[i + 1]
                j = start
                while j < end:
                    if tokens[j].value == ",":
                        sink(start, j)
                        start = j + 1
                        if val in (
                            "Text",
                            "MutedText",
                            "accessibilityLabel",
                            "accessibilityValue",
                            "accessibilityHint",
                        ):
                            break
                    j = pairs[j] + 1 if j in pairs else j + 1
                else:
                    sink(start, end)
        if (
            val in DISPLAY_KEYS
            and i + 2 < len(tokens)
            and tokens[i + 1].value in ("=", ":")
            and (i == 0 or tokens[i - 1].value not in ("const", "let", "val", "var"))
        ):
            start = i + 2
            end = (
                pairs[start] + 1
                if start in pairs
                else (
                    start + 1
                    if tokens[start].kind == "string"
                    else _expression_end(tokens, pairs, start)
                )
            )
            sink(start, end)
        if (
            val in DISPLAY_KEYS
            and val in env
            and i > 0
            and tokens[i - 1].value in ("{", ",")
            and i + 1 < len(tokens)
            and tokens[i + 1].value in ("}", ",")
        ):
            sink(i, i + 1)
        if token.kind in ("jsx-open", "jsx-close") and i + 1 < len(tokens):
            j = i + 1
            closing = tokens[j].value == "/"
            candidate = True
            while (
                candidate
                and j < len(tokens)
                and tokens[j].value not in (">", ";", "=>", "&&", "||", "<", ",", "|", "?")
            ):
                if tokens[j].value == "type" and j + 2 < len(tokens) and name not in INPUT_FILES:
                    if tokens[j + 2].value in ("datetime-local", "date", "time"):
                        # Shared Input handles date/time faces, but not datetime-local.
                        tag = tokens[i + 1].value
                        if (
                            tag not in ("Input", "FormattedDateInput")
                            or tokens[j + 2].value == "datetime-local"
                        ):
                            issues.add(Violation(name, tokens[j].line, "native-date-input"))
                j = pairs[j] + 1 if j in pairs else j + 1
            if candidate and j < len(tokens) and tokens[j].value == ">":
                tag_end = j
                in_jsx += -1 if closing else (0 if tokens[j - 1].value == "/" else 1)
        if val == "{" and i in pairs:
            if (
                in_jsx > 0
                and i > tag_end
                and (not jsx_expressions or in_jsx > jsx_expressions[-1][1])
            ):
                sink(i + 1, pairs[i])
                jsx_expressions.append((pairs[i], in_jsx))
            scopes.append(dict(parameters.get(i, {})))
        elif val == "}" and len(scopes) > 1:
            scopes.pop()
        i += 1
    return sorted(issues, key=lambda v: (v.path, v.line, v.rule))


def check_source(path: Path, source: str) -> list[Violation]:
    return _check_source(path, source, set())


def _check_paths(paths: list[Path], *, all_exceptions: bool = False) -> list[Violation]:
    used: set[ExceptionRecord] = set()
    names = {_path(path) for path in paths}
    issues = [issue for path in paths for issue in _check_source(path, path.read_text(), used)]
    issues.extend(
        Violation(record.path, 1, "stale-exception")
        for record in EXCEPTIONS
        if (all_exceptions or record.path in names) and record not in used
    )
    return issues


def check_paths(paths: list[Path]) -> list[Violation]:
    return _check_paths(paths)


def production_paths(root: Path = ROOT) -> list[Path]:
    paths = [
        p
        for folder in (
            "web/src",
            "viewer/src",
            "shared/src",
            "ios/DossierMD",
            "ios/DossierMDWidgets",
            "ios/DossierMDWidgetsShared",
        )
        for p in (root / folder).rglob("*")
        if p.suffix in (".ts", ".tsx", ".swift")
    ]
    # The operator app is no patient surface: like the web console, it uses the device's own format.
    paths.extend(
        p
        for p in (root / "android").glob("*/src/**/*.kt")
        if p.relative_to(root).parts[1] != "operator"
    )
    return sorted(
        p
        for p in paths
        if not re.search(
            r"(?:\.(?:test|spec|stories|fixtures)\.|/src/(?:test|androidTest|test[A-Z]\w*|debug)/|/(?:__tests__|fixtures)/|api\.gen\.ts$|ApiModels(?:\.generated)?\.kt$)",
            p.as_posix(),
        )
    )


def main() -> int:
    paths = [Path(p) for p in sys.argv[1:]] if len(sys.argv) > 1 else production_paths()
    issues = _check_paths(paths, all_exceptions=len(sys.argv) == 1)
    for issue in issues:
        print(f"{issue.path}:{issue.line}/{issue.rule}")
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
