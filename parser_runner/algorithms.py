"""Closed route-result codec; admit counts and each bounded record before expansion."""

from __future__ import annotations

import datetime
import math
import re
from collections import deque
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal, cast, overload
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.services.extract import (
    REPORT_FLAGS,
    Candidate,
    CandidateResult,
    LabCandidate,
    SourceContextIndex,
    _lab_unit_key,
    extract_candidates,
    lab_marker,
)
from app.services.import_issues import (
    IMPORT_ISSUE_CODES,
    MAX_IMPORT_ISSUES,
    ParsedImportIssue,
    valid_import_issue_fields,
)
from app.services.parser_limits import (
    CANDIDATE_MAX,
    MAX_SECOND_READER_BYTES,
    VOICE_BYTES,
    VoiceAdmissionError,
    admit_json,
    limit,
    validate_hypothesis,
)
from app.services.voice_intent import IntakeQuantity, MemberVocab, ParsedIntent, SupplementVocab
from parser_runner.clinical_types import (
    MAX_PARSE_ROWS,
    FormatGuess,
    ImportedSample,
    MetricType,
    RoutePoint,
)
from parser_runner.contract import (
    META_MAX,
    RESULT_MAX,
    FrameReader,
    JobHeader,
    Operation,
    ParserCode,
    ParserFailure,
    decode_metadata,
    fields,
    frame,
    integer,
    invalid,
    metadata,
    result_failure,
)

ROUTE_MAX = 100_000
POINT_MAX = 512
ROUTE_KEYS = {"activity_type", "title", "performed_on", "started_at", "ended_at"}


def _route(value: object) -> dict[str, Any]:
    value = fields(value, ROUTE_KEYS, ROUTE_KEYS)
    if value["activity_type"] not in (
        "running",
        "walking",
        "cycling",
        "swimming",
        "rowing",
        "cardio",
    ):
        raise invalid()
    if value["title"] is not None and (
        type(value["title"]) is not str or len(value["title"]) > 200
    ):
        raise invalid()
    try:
        if type(value["performed_on"]) is not str or len(value["performed_on"]) != 10:
            raise invalid()
        datetime.date.fromisoformat(value["performed_on"])
        for key in ("started_at", "ended_at"):
            raw = value[key]
            if raw is not None:
                if type(raw) is not str or len(raw) > 40:
                    raise invalid()
                if datetime.datetime.fromisoformat(raw).tzinfo is None:
                    raise invalid()
    except (ValueError, TypeError):
        raise invalid() from None
    return value


def _point(value: object) -> dict[str, Any]:
    value = fields(value, {"lat", "lng", "ele", "t", "hr", "cad"}, {"lat", "lng"})
    for key, number in value.items():
        if number is None and key not in ("lat", "lng"):
            continue
        if type(number) not in (int, float):
            raise invalid()
        try:
            finite = math.isfinite(number)
        except OverflowError:
            finite = False
        if not finite:
            raise invalid()
        if key in ("hr", "cad") and type(number) is not int:
            raise invalid()
    try:
        return RoutePoint.model_validate(value).model_dump(exclude_none=True)
    except ValidationError:
        raise invalid() from None


def encode_route(result: dict[str, Any] | None, header: JobHeader) -> Iterator[bytes]:
    points = result["points"] if result is not None else ()
    if len(points) > ROUTE_MAX:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    first = frame(
        metadata(
            {
                "type": "route",
                "count": len(points),
                "route": _route({k: result[k] for k in ROUTE_KEYS}) if result else None,
            }
        )
    )
    end = frame(metadata({"type": "success"}))
    used = len(first) + len(end)
    if used > header.limits.result_bytes:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    yield first
    for point in points:
        data = metadata(_point(point))
        used += len(data) + 4
        if len(data) > POINT_MAX or used > header.limits.result_bytes:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        yield frame(data)
    yield end


async def read_route(reader: FrameReader, header: JobHeader) -> dict[str, Any] | None:
    reader.total_max = min(reader.total_max, header.limits.result_bytes)
    value = decode_metadata(await reader.read_frame(maximum=META_MAX))
    result_failure(value)
    value = fields(value, {"type", "count", "route"}, {"type", "count", "route"})
    if value["type"] != "route" or not integer(value["count"], 0, ROUTE_MAX):
        raise invalid()
    if value["route"] is None:
        if value["count"] != 0:
            raise invalid()
        result = None
    else:
        result = _route(value["route"])
        if value["count"] == 0:
            raise invalid()
        result["points"] = []
    for _ in range(value["count"]):
        if result is None:
            raise invalid()
        point = _point(decode_metadata(await reader.read_frame(maximum=POINT_MAX)))
        result["points"].append(point)
    terminal = decode_metadata(await reader.read_frame(maximum=META_MAX))
    result_failure(terminal)
    if terminal != {"type": "success"}:
        raise invalid()
    await reader.finish()
    return result


HEALTH_FORMATS = ("csv", "apple_health", "google_fit", "libreview", "dexcom", "fitbit", "garmin")
HEALTH_RECORD_MAX = 1024**2
HEALTH_ISSUES_MAX = 16_384
_HEALTH_HEAD_KEYS = {"type", "kind", "samples", "errors", "guess", "parse_limit_reached", "issues"}
_HEALTH_HEAD_KEY = re.compile(rb'"([a-z_]+)"[ \t\r\n]*:[ \t\r\n]*')


@dataclass(frozen=True)
class HealthResult:
    samples: tuple[ImportedSample, ...]
    errors: tuple[str, ...]
    guess: FormatGuess
    parse_limit_reached: bool
    issues: tuple[ParsedImportIssue, ...] = ()


def _validate_health_issues(value: object) -> list[dict[str, Any]]:
    if type(value) is not list or len(value) > MAX_IMPORT_ISSUES:
        raise invalid()
    for entry in value:
        if type(entry) is not dict or not valid_import_issue_fields(entry):
            raise invalid()
    return cast(list[dict[str, Any]], value)


def health_issues_to_wire(issues: tuple[ParsedImportIssue, ...]) -> list[dict[str, object]]:
    if len(issues) > MAX_IMPORT_ISSUES:
        raise invalid()
    value = [asdict(issue) for issue in issues]
    _validate_health_issues(value)
    return value


def health_issues_from_wire(value: object) -> tuple[ParsedImportIssue, ...]:
    # Validate the ENTIRE array before constructing any trusted issue objects.
    rows = _validate_health_issues(value)
    return tuple(ParsedImportIssue(**row) for row in rows)


_ISSUE_KEY = re.compile(rb'"(row|column|code|value)"[ \t\r\n]*:[ \t\r\n]*')
_ISSUE_VALUES = {
    b"row": re.compile(rb"null|[1-9][0-9]{0,9}"),
    b"column": re.compile(rb'null|"(?:Value|Blood pressure|Date/time|Metric)"'),
    b"code": re.compile(b'"(?:' + b"|".join(c.encode() for c in IMPORT_ISSUE_CODES) + b')"'),
    b"value": re.compile(rb'null|"[A-Za-z0-9.+-]{1,80}"'),
}


def _admit_health_issues(raw: bytes) -> None:
    """Admit the canonical child array before any JSON expansion.

    Issue strings contain no escapes or brackets. Restricting this tiny closed
    grammar lets us reject lengths/counts/keys before allocating decoded objects.
    """
    # All head strings are closed ASCII names/tokens; the child never escapes them.
    # Admit top-level keys before decoding so nested/escaped keys cannot disguise
    # an oversized actual issues array behind a small decoy.
    if b"\\" in raw:
        raise invalid()
    depth, pos = 0, 0
    quoted = expecting_key = False
    keys: set[str] = set()
    start = None
    while pos < len(raw):
        char = raw[pos]
        if quoted:
            if char == ord('"'):
                quoted = False
        elif depth == 1 and expecting_key and char not in b" \t\r\n":
            key = _HEALTH_HEAD_KEY.match(raw, pos)
            if key is None:
                raise invalid()
            name = key[1].decode("ascii")
            if name not in _HEALTH_HEAD_KEYS or name in keys:
                raise invalid()
            keys.add(name)
            if name == "issues":
                start = key.end()
            expecting_key = False
            pos = key.end()
            continue
        elif char == ord('"'):
            quoted = True
        elif char in b"{[":
            depth += 1
            if depth == 1:
                expecting_key = True
        elif char in b"}]":
            depth -= 1
        elif char == ord(",") and depth == 1:
            expecting_key = True
        pos += 1
    if keys != _HEALTH_HEAD_KEYS or start is None:
        raise invalid()
    end = raw.find(b"]", start)
    if end < 0 or end - start + 1 > HEALTH_ISSUES_MAX or raw[start : start + 1] != b"[":
        raise invalid()
    array = raw[start : end + 1]
    pos, count = 1, 0

    def space(at: int) -> int:
        while at < len(array) and array[at] in b" \t\r\n":
            at += 1
        return at

    pos = space(pos)
    if array[pos:] == b"]":
        return
    while pos < len(array):
        count += 1
        if count > MAX_IMPORT_ISSUES or array[pos : pos + 1] != b"{":
            raise invalid()
        pos = space(pos + 1)
        values: dict[str, object] = {}
        for index in range(4):
            key = _ISSUE_KEY.match(array, pos)
            if key is None or key[1].decode() in values:
                raise invalid()
            token = _ISSUE_VALUES[key[1]].match(array, key.end())
            if token is None:
                raise invalid()
            encoded = token[0]
            values[key[1].decode()] = (
                None
                if encoded == b"null"
                else encoded[1:-1].decode("ascii")
                if encoded.startswith(b'"')
                else int(encoded)
            )
            pos = space(token.end())
            if array[pos : pos + 1] != (b"," if index < 3 else b"}"):
                raise invalid()
            pos = space(pos + 1)
        if not valid_import_issue_fields(values):
            raise invalid()
        if array[pos:] == b"]":
            return
        if array[pos : pos + 1] != b",":
            raise invalid()
        pos = space(pos + 1)
    raise invalid()


def _utf8_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError:
        raise invalid() from None


def _sample(value: object) -> ImportedSample:
    value = fields(
        value, set(ImportedSample.__dataclass_fields__), set(ImportedSample.__dataclass_fields__)
    )
    for key in ("value", "value2"):
        number = value[key]
        if key == "value2" and number is None:
            continue
        if type(number) not in (float, int):
            raise invalid()
        try:
            if not math.isfinite(number):
                raise invalid()
        except OverflowError:
            raise invalid() from None
    for key in ("unit", "custom_metric", "notes"):
        if value[key] is not None and (
            type(value[key]) is not str or _utf8_size(value[key]) > 65536
        ):
            raise invalid()
    try:
        if (
            type(value["metric_type"]) is not str
            or type(value["measured_at"]) is not str
            or len(value["measured_at"]) > 64
        ):
            raise invalid()
        metric = MetricType(value["metric_type"])
        when = datetime.datetime.fromisoformat(value["measured_at"])
        if when.tzinfo is None:
            raise invalid()
    except (ValueError, TypeError):
        raise invalid() from None
    return ImportedSample(**{**value, "metric_type": metric, "measured_at": when})


def _health_head(value: object) -> tuple[dict[str, Any], FormatGuess]:
    value = fields(value, _HEALTH_HEAD_KEYS, _HEALTH_HEAD_KEYS)
    if (
        value["type"] != "algorithm"
        or value["kind"] != "health_import"
        or type(value["parse_limit_reached"]) is not bool
        or not integer(value["samples"], 0, MAX_PARSE_ROWS)
        or not integer(value["errors"], 0, MAX_PARSE_ROWS + 2)
        or value["samples"] + value["errors"] > MAX_PARSE_ROWS + 2
    ):
        raise invalid()
    _validate_health_issues(value["issues"])
    guess = fields(value["guess"], {"format", "detection"}, {"format", "detection"})
    if guess["format"] not in HEALTH_FORMATS or guess["detection"] not in (
        "certain",
        "ask",
        "unknown",
    ):
        raise invalid()
    return value, FormatGuess(**guess)


def encode_health(result: HealthResult, header: JobHeader) -> Iterator[bytes]:
    import json

    head = {
        "type": "algorithm",
        "kind": "health_import",
        "samples": len(result.samples),
        "errors": len(result.errors),
        "guess": asdict(result.guess),
        "parse_limit_reached": result.parse_limit_reached,
        "issues": health_issues_to_wire(result.issues),
    }
    _health_head(head)
    if len(metadata(head["issues"])) > HEALTH_ISSUES_MAX:
        raise invalid()
    end = frame(metadata({"type": "success"}))
    first = frame(metadata(head))
    used = len(first) + len(end)
    if used > header.limits.result_bytes:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    yield first
    for sample in result.samples:
        raw_value = {
            **asdict(sample),
            "metric_type": sample.metric_type.value,
            "measured_at": sample.measured_at.isoformat(),
        }
        _sample(raw_value)
        raw = json.dumps(
            raw_value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        used += len(raw) + 4
        if len(raw) > HEALTH_RECORD_MAX or used > header.limits.result_bytes:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        yield frame(raw)
    for error in result.errors:
        if type(error) is not str or _utf8_size(error) > 1024:
            raise invalid()
        raw = metadata({"message": error})
        used += len(raw) + 4
        if used > header.limits.result_bytes:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        yield frame(raw)
    yield end


def _decode_health_object(raw: bytes, keys: set[str], maximum: int) -> dict[str, Any]:
    from app.services.parser_limits import JsonStringAdmission, decoded_chunks

    strings = JsonStringAdmission(maximum)
    depth, expect_key, in_key = 0, False, False
    key = ""
    seen: set[str] = set()
    try:
        for text in decoded_chunks((raw,)):
            for char in text:
                was_quoted = strings.quoted
                strings.feed(char)
                if in_key:
                    if not strings.quoted:
                        if key not in keys or key in seen:
                            raise invalid()
                        seen.add(key)
                        in_key = False
                    else:
                        if char not in "abcdefghijklmnopqrstuvwxyz_0123456789" or len(key) >= 32:
                            raise invalid()
                        key += char
                elif not was_quoted and strings.quoted and expect_key:
                    in_key, key = True, ""
                if not was_quoted:
                    if char == "[":
                        raise invalid()
                    if char == "{":
                        depth += 1
                        expect_key = True
                        if depth > 1:
                            raise invalid()
                    elif char == "}":
                        depth -= 1
                    elif char == ",":
                        expect_key = True
                    elif char == ":":
                        expect_key = False
        if seen != keys:
            raise invalid()
    except ParserFailure:
        raise invalid() from None
    return cast(dict[str, Any], decode_metadata(raw, maximum=HEALTH_RECORD_MAX))


def _decode_health_sample(raw: bytes) -> dict[str, Any]:
    return _decode_health_object(raw, set(ImportedSample.__dataclass_fields__), 65536)


async def read_health(reader: FrameReader, header: JobHeader) -> HealthResult:
    if header.operation != Operation.health_import:
        raise invalid()
    reader.total_max = min(reader.total_max, header.limits.result_bytes)
    raw_head = await reader.read_frame(maximum=META_MAX)
    if raw_head.startswith(b'{"type":"failure",'):
        result_failure(decode_metadata(raw_head))
    _admit_health_issues(raw_head)
    head = decode_metadata(raw_head)
    result_failure(head)
    head, guess = _health_head(head)
    samples = []
    errors = []
    for _ in range(head["samples"]):
        raw = await reader.read_frame(maximum=HEALTH_RECORD_MAX)
        if raw.startswith(b'{"type":"failure",'):
            result_failure(decode_metadata(raw))
        samples.append(_sample(_decode_health_sample(raw)))
    for _ in range(head["errors"]):
        raw = await reader.read_frame(maximum=8192)
        if raw.startswith(b'{"type":"failure",'):
            result_failure(decode_metadata(raw))
        value = _decode_health_object(raw, {"message"}, 1024)
        if type(value["message"]) is not str or _utf8_size(value["message"]) > 1024:
            raise invalid()
        errors.append(value["message"])
    terminal = decode_metadata(await reader.read_frame(maximum=META_MAX))
    result_failure(terminal)
    if terminal != {"type": "success"}:
        raise invalid()
    await reader.finish()
    return HealthResult(
        tuple(samples),
        tuple(errors),
        guess,
        head["parse_limit_reached"],
        health_issues_from_wire(head["issues"]),
    )


# Candidate/voice code below is pure and is included in the restricted image.


AlgorithmResult = CandidateResult | UUID | tuple[str, list[ParsedIntent]] | None

LLM_ONLY_CONFIDENCE = 0.5
AGREED_CONFIDENCE = 1.0
REGEX_ONLY_CONFIDENCE = 1.0


def _admit_candidates(*batches: Sequence[Candidate | LabCandidate]) -> None:
    for batch in batches:
        if len(batch) > CANDIDATE_MAX:
            limit()
        for c in batch:
            _candidate(asdict(c), isinstance(c, LabCandidate))


def _append_candidate[CandidateT: (Candidate, LabCandidate)](
    out: list[CandidateT], candidate: CandidateT, *, maximum: int = CANDIDATE_MAX, **changes: Any
) -> None:
    if len(out) >= maximum:
        limit()
    out.append(_replace(candidate, **changes))


def _num_key(value: float) -> float:
    """Round to a hair so 5.6 and 5.600000001 are the same reading."""
    return round(float(value), 4)


def _measurement_key(c: Candidate) -> tuple[str, float]:
    return (c.metric_type, _num_key(c.value))


def merge_measurements(
    regex: list[Candidate], llm: list[Candidate], *, maximum: int = CANDIDATE_MAX
) -> list[Candidate]:
    """Union the two readers' measurement candidates, stamping provenance.

    Agreement is keyed on (metric_type, value) — NOT on the unit or the timestamp, because
    those are exactly the fields the two readers are most likely to render differently while
    still meaning the same reading. A same-metric/different-value pair is treated as a
    CONFLICT on the regex row rather than as two separate readings, so the reviewer is shown
    one row to adjudicate instead of two rows to pick between.
    """
    _admit_candidates(regex, llm)
    out: list[Candidate] = []
    by_metric: dict[str, deque[Candidate]] = {}
    llm_by_key = {_measurement_key(c): c for c in llm}
    for c in llm:
        by_metric.setdefault(c.metric_type, deque()).append(c)

    matched_keys: set[tuple[str, float]] = set()
    for r in regex:
        key = _measurement_key(r)
        twin = llm_by_key.get(key)
        if twin is not None:
            matched_keys.add(key)
            _append_candidate(
                out, r, source="both", confidence=AGREED_CONFIDENCE, conflict=None, maximum=maximum
            )
            continue
        # No exact agreement. If the LLM read the SAME metric with a different value, that is
        # a disagreement worth surfacing on this row — not a second row.
        others = by_metric.get(r.metric_type, deque())
        while others and _measurement_key(others[0]) in matched_keys:
            others.popleft()
        if others:
            other = others[0]
            matched_keys.add(_measurement_key(other))
            note = f"second reader read {_fmt(other.value, other.unit)}"
            _append_candidate(
                out,
                r,
                source="regex",
                confidence=REGEX_ONLY_CONFIDENCE,
                conflict=note,
                maximum=maximum,
            )
            continue
        _append_candidate(
            out, r, source="regex", confidence=REGEX_ONLY_CONFIDENCE, conflict=None, maximum=maximum
        )

    for c in llm:
        if _measurement_key(c) in matched_keys:
            continue
        _append_candidate(
            out, c, source="llm", confidence=LLM_ONLY_CONFIDENCE, conflict=None, maximum=maximum
        )
    return out


def _lab_key(c: LabCandidate) -> tuple[str, float]:
    # The second reader gives numbers only, so a limit ("< 0.5") matches none of them.
    return (c.analyte, math.nan if c.value is None else _num_key(c.value))


def _compare_lab_details(r: LabCandidate, other: LabCandidate) -> tuple[LabCandidate, str | None]:
    """Compare the printed range and marker of one result as each reader read it. The second reader
    never supplies either: whatever it saw differently marks the row unread, so the review asks
    the person to check and suggests no range of its own. A printed range that would then call
    the value normal is left out."""
    # A lower limit of 0 says the same as none.
    theirs, ours = ((c.ref_low or None, c.ref_high) for c in (other, r))
    new_range = theirs not in ((None, None), ours)
    # Its "abnormal" agrees with any marker, but one from a "CRITICAL" without a side (also
    # `range_unread`) says more than "high" or "low".
    same_flags = (None, r.report_flag, "abnormal" if r.report_flag else None)
    vague = other.report_flag == "abnormal" and other.range_unread
    new_flag = other.report_flag not in same_flags or (vague and r.report_flag in ("high", "low"))
    no_range = r.ref_low is None and r.ref_high is None
    value = r.value or 0
    if new_range or new_flag or (other.range_unread and (no_range or r.report_flag is None)):
        r = _replace(r, range_unread=True)
        below = r.ref_low is not None and value < r.ref_low
        above = r.ref_high is not None and value > r.ref_high
        if r.report_flag is None and not below and not above:
            r = _replace(r, ref_low=None, ref_high=None)
    if not new_range and not new_flag:
        return r, None
    seen = [
        f"{side} {bound:g}"
        for side, bound in (("low", other.ref_low), ("high", other.ref_high))
        if new_range and bound is not None
    ]
    parts = [f"range {', '.join(seen)}"] if seen else []
    if new_flag:
        parts.append(f"marker {str(other.report_flag).replace('_', ' ')}")
    return r, f"second reader read {' and '.join(parts)}"


def merge_labs(
    regex: list[LabCandidate], llm: list[LabCandidate], *, maximum: int = CANDIDATE_MAX
) -> list[LabCandidate]:
    """Union the two readers' lab candidates. Same rules as ``merge_measurements``, keyed on
    (analyte, value)."""
    _admit_candidates(regex, llm)
    out: list[LabCandidate] = []
    by_analyte: dict[str, deque[LabCandidate]] = {}
    llm_by_key: dict[tuple[str, float], list[LabCandidate]] = {}
    ours = {_lab_key(r) for r in regex}
    for c in llm:
        llm_by_key.setdefault(_lab_key(c), []).append(c)
        # One that is another row's result says nothing about this row.
        if _lab_key(c) not in ours:
            by_analyte.setdefault(c.analyte, deque()).append(c)

    matched: set[tuple[str, float]] = set()
    for r in regex:
        if r.value is None:
            _append_candidate(out, r, maximum=maximum)
            continue
        key = _lab_key(r)
        if key in llm_by_key:
            matched.add(key)
            note = None
            for c in llm_by_key[key]:
                r, seen = _compare_lab_details(r, c)
                note = note or seen
            _append_candidate(
                out, r, source="both", confidence=AGREED_CONFIDENCE, conflict=note, maximum=maximum
            )
            continue
        others = by_analyte.get(r.analyte, deque())
        while others and _lab_key(others[0]) in matched:
            others.popleft()
        if others:
            other = others[0]
            matched.add(_lab_key(other))
            note = f"second reader read {_fmt(other.value or 0, other.unit)}"
            # Its range and marker belong to its own value. They only show that this row's missing
            # range may be printed after all.
            if r.ref_low is None and r.ref_high is None:
                r, _ = _compare_lab_details(r, other)
            _append_candidate(
                out,
                r,
                source="regex",
                confidence=REGEX_ONLY_CONFIDENCE,
                conflict=note,
                maximum=maximum,
            )
            continue
        _append_candidate(
            out, r, source="regex", confidence=REGEX_ONLY_CONFIDENCE, conflict=None, maximum=maximum
        )

    for c in llm:
        if _lab_key(c) in matched:
            continue
        _append_candidate(
            out, c, source="llm", confidence=LLM_ONLY_CONFIDENCE, conflict=None, maximum=maximum
        )
    return out


def _fmt(value: float, unit: str) -> str:
    text = f"{value:g}"
    return f"{text} {unit}".strip()


def _replace(obj: Any, **kwargs: Any) -> Any:
    """dataclasses.replace, but tolerant of the two different candidate types."""
    import dataclasses

    return dataclasses.replace(obj, **kwargs)


@overload
def _candidate(value: object, lab: Literal[False]) -> Candidate: ...
@overload
def _candidate(value: object, lab: Literal[True]) -> LabCandidate: ...
@overload
def _candidate(value: object, lab: bool) -> Candidate | LabCandidate: ...
def _candidate(value: object, lab: bool) -> Candidate | LabCandidate:
    cls = LabCandidate if lab else Candidate
    required = (
        {"analyte", "analyte_label", "value", "unit"}
        if lab
        else {"metric_type", "value", "value2", "unit", "label"}
    )
    value = fields(value, set(cls.__dataclass_fields__), required)
    # A lab result is a number or, printed only as a limit, text: always exactly one of them.
    limit_only = lab and value["value"] is None
    if lab and limit_only != bool(value.get("value_text")):
        raise invalid()
    numbers = (
        {"value", "ref_low", "ref_high", "confidence"} if lab else {"value", "value2", "confidence"}
    )
    for key, item in value.items():
        if item is None and limit_only and key == "value":
            continue
        if item is None and key not in {
            "value",
            "unit",
            "label",
            "metric_type",
            "analyte",
            "analyte_label",
            "confidence",
            "source",
            "range_unread",
        }:
            continue
        if key in numbers:
            if type(item) not in (int, float) or not math.isfinite(item):
                raise invalid()
        elif lab and key == "range_unread":
            if type(item) is not bool:
                raise invalid()
        elif type(item) is not str or _utf8_size(item) > 65536:
            raise invalid()
    if (
        value.get("source", "regex") not in ("regex", "llm", "both")
        or not 0 <= value.get("confidence", 1) <= 1
    ):
        raise invalid()
    if lab:
        from app.services.lab_catalog import match_analyte

        if match_analyte(value["analyte"]) is None:
            raise invalid()
        if value.get("report_flag") not in (None, *REPORT_FLAGS):
            raise invalid()
    elif value["metric_type"] not in {m.value for m in MetricType}:
        raise invalid()
    return cls(**value)


# What the second reader writes where the report prints no marker or no limit.
_NOT_PRINTED = frozenset(
    ("", "-", "–", "—", "n", "normal", "none", "null", "n/a", "na", "f", "final", "ok", "wnl")
    + ("in range", "within range", "within limits", "within normal limits", "false")
    + ("no", "normal range", "within normal range", "within reference range", "--", "unknown")
    + ("not flagged", "unflagged", "within reference interval", "within reference limits")
)


def _coerce_optional(data: dict[str, Any], index: SourceContextIndex) -> CandidateResult:
    from app.services import lab_catalog
    from app.services.parser_limits import NUMERIC_CHARS, finite_number

    measurements: list[Candidate] = []
    labs: list[LabCandidate] = []
    requests: list[tuple[float, str]] = []

    def number(value: object) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        result = finite_number(str(value))
        if result is None:
            raise ValueError("invalid_candidate")
        return result

    def bound(value: object, comparators: str, unit: str) -> float | None:
        # A bound copied as "< 41 U/L" is 41. "6.4 prediabetes", or a bound in another unit than the
        # result's, is not one we can use. It must not cost every reading in the answer.
        if value is None or isinstance(value, bool):
            return None
        text = str(value).strip(" ()[]").lstrip(comparators)
        if len(text) > NUMERIC_CHARS:
            return None
        text = re.sub(r"^(\s*\d+),(?=\d{1,2}(?!\d))", r"\1.", text)  # "3,5" is 3.5
        parts = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(.*)", text)
        if parts is None or (parts[2] and _lab_unit_key(parts[2]) != _lab_unit_key(unit)):
            return None
        return finite_number(parts[1])

    def marker(value: object) -> str | None:
        return lab_marker(value.strip(" ()[]*!")) if isinstance(value, str) else None

    for row in data.get("measurements", []):
        if not isinstance(row, dict):
            continue
        if set(row) - {"metric_type", "value", "value2", "unit", "context"}:
            raise ValueError("invalid_candidate")
        metric = str(row.get("metric_type") or "").strip().lower()
        if metric not in {m.value for m in MetricType} or row.get("value") is None:
            continue
        value, value2 = number(row["value"]), number(row.get("value2"))
        if value is None:
            continue
        measurements.append(
            Candidate(
                metric,
                value,
                value2,
                str(row.get("unit") or ""),
                "",
                source="llm",
                confidence=LLM_ONLY_CONFIDENCE,
            )
        )
        requests.append((value, metric.replace("_", " ")))
    for row in data.get("labs", []):
        if not isinstance(row, dict):
            continue
        if set(row) - {"name", "value", "unit", "ref_low", "ref_high", "flag", "context"}:
            raise ValueError("invalid_candidate")
        name = str(row.get("name") or "")
        key = lab_catalog.match_analyte(name)
        if key is None or row.get("value") is None:
            continue
        cat = lab_catalog.CATALOG[key]
        value = number(row["value"])
        if value is None:
            continue
        # The whole range in one field: "3.5-5.1".
        whole = {str(row[k]).strip(" ()[]") for k in ("ref_low", "ref_high") if row.get(k)}
        if (
            len(whole) == 1
            and len(min(whole)) <= NUMERIC_CHARS
            and (
                both := re.fullmatch(
                    r"(\d[\d.,]*)\s?(?:[-–—]|to)\s?(\d[\d.,]*(?:\s?[^\d\s].*)?)", whole.pop()
                )
            )
        ):
            row = {**row, "ref_low": both[1], "ref_high": both[2]}
        unit = str(row.get("unit") or cat.get("unit") or "")
        ref_low = bound(row.get("ref_low"), ">≥=", unit)
        ref_high = bound(row.get("ref_high"), "<≤=", unit)
        flag = marker(row.get("flag"))
        printed_flag, printed_low, printed_high = (
            str(row.get(k) or "").strip(" ()[].").lower() for k in ("flag", "ref_low", "ref_high")
        )
        half_read = (ref_low is None and printed_low not in _NOT_PRINTED) or (
            ref_high is None and printed_high not in _NOT_PRINTED
        )
        if half_read:
            ref_low = ref_high = None
        labs.append(
            LabCandidate(
                key,
                str(cat.get("label") or name or key),
                value,
                unit,
                ref_low,
                ref_high,
                report_flag="abnormal" if flag == "critical" else flag,
                # A bound or marker we can't use still says that the report prints one.
                range_unread=flag == "critical"
                or (flag is None and printed_flag not in _NOT_PRINTED)
                or half_read,
                label=name,
                source="llm",
                confidence=LLM_ONLY_CONFIDENCE,
            )
        )
        requests.append((value, name))
    contexts = index.find_many(tuple(requests))
    for i, c in enumerate(measurements):
        c.context = contexts[i]
        c.label = c.context or f"{c.value}"
    for i, lab_candidate in enumerate(labs, len(measurements)):
        lab_candidate.context = contexts[i]
    return CandidateResult(tuple(measurements), tuple(labs), None)


def _optional_candidates(
    payload: bytes | None, index: SourceContextIndex, *, stored: bool
) -> CandidateResult:
    import json

    empty = CandidateResult((), (), None)
    if payload is None:
        return empty
    keys = (
        {"measurements", "labs", "name", "flag"}
        | set(Candidate.__dataclass_fields__)
        | set(LabCandidate.__dataclass_fields__)
    )
    try:
        row_keys = (
            {
                "measurements": set(Candidate.__dataclass_fields__),
                "labs": set(LabCandidate.__dataclass_fields__),
            }
            if stored
            else {
                "measurements": {"metric_type", "value", "value2", "unit", "context"},
                "labs": {"name", "value", "unit", "ref_low", "ref_high", "flag", "context"},
            }
        )
        admit_json(
            payload, maximum=MAX_SECOND_READER_BYTES, items=CANDIDATE_MAX, keys=keys, rows=row_keys
        )
        data = fields(json.loads(payload), {"measurements", "labs"}, set())
        if any(type(data.get(k, [])) is not list for k in ("measurements", "labs")):
            return empty
        if stored:
            return CandidateResult(
                tuple(_candidate(c, False) for c in data.get("measurements", [])),
                tuple(_candidate(c, True) for c in data.get("labs", [])),
                None,
            )
        return _coerce_optional(data, index)
    except (ParserFailure, ValueError, TypeError, KeyError, OverflowError):
        return empty


def candidate_operation(
    text: str, payload: bytes | None = None, *, mode: str = "extract", day_first: bool = True
) -> CandidateResult:
    index = SourceContextIndex(text)
    if mode == "second_read":
        return _optional_candidates(payload, index, stored=False)
    deterministic = extract_candidates(text, day_first=day_first, _index=index)
    optional = (
        _optional_candidates(payload, index, stored=True)
        if mode == "review"
        else CandidateResult((), (), None)
    )
    if not optional.measurements and not optional.labs:
        return deterministic
    measurements = merge_measurements(list(deterministic.measurements), list(optional.measurements))
    labs = merge_labs(
        list(deterministic.labs), list(optional.labs), maximum=CANDIDATE_MAX - len(measurements)
    )
    if len(measurements) + len(labs) > CANDIDATE_MAX:
        limit()
    return CandidateResult(tuple(measurements), tuple(labs), deterministic.document_date)


def _find_source_line(text: str, value: float, name: str = "") -> str:
    return SourceContextIndex(text).find_many(((value, name),))[0]


def _coerce_measurements(raw: Any, text: str = "") -> list[Candidate]:
    return list(_coerce_legacy({"measurements": raw}, text).measurements)


def _coerce_labs(raw: Any, text: str = "") -> list[LabCandidate]:
    return list(_coerce_legacy({"labs": raw}, text).labs)


def _coerce_legacy(data: dict[str, Any], text: str) -> CandidateResult:
    return candidate_operation(text, candidate_json(data), mode="second_read")


def candidate_json(data: dict[str, Any]) -> bytes:
    import json

    out = bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False).iterencode(data):
        raw = chunk.encode("utf-8")
        if len(out) + len(raw) > MAX_SECOND_READER_BYTES:
            limit()
        out.extend(raw)
    return bytes(out)


# Fixed voice data contracts. No callback, ORM object, or importable type crosses the wire.


def _uuid(value: object) -> UUID:
    if type(value) is not str or len(value) != 36:
        raise invalid()
    try:
        return UUID(value)
    except ValueError:
        raise invalid() from None


@overload
def _vocab(value: object, *, member: Literal[True]) -> MemberVocab: ...
@overload
def _vocab(value: object, *, member: Literal[False]) -> SupplementVocab: ...
def _vocab(value: object, *, member: bool) -> MemberVocab | SupplementVocab:
    cls = MemberVocab if member else SupplementVocab
    value = fields(value, set(cls.__dataclass_fields__), set(cls.__dataclass_fields__))
    result = dict(value)
    result["id"] = _uuid(value["id"])
    for key in ("name", "relation") if member else ("name", "kind", "dose_unit"):
        item = value[key]
        if item is None and key in ("relation", "dose_unit"):
            continue
        if type(item) is not str or _utf8_size(item) > 65536:
            raise invalid()
    if member:
        if type(value["is_self"]) is not bool:
            raise invalid()
    elif value["kind"] not in ("supplement", "medication") or (
        value["dose"] is not None
        and (type(value["dose"]) not in (int, float) or not math.isfinite(value["dose"]))
    ):
        raise invalid()
    return cls(**result)


def _data(value: Any) -> Any:
    """Explicit primitive projection of already bounded dataclasses."""
    if isinstance(value, (UUID, datetime.datetime, datetime.date)):
        return str(value) if isinstance(value, UUID) else value.isoformat()
    if isinstance(value, (ParsedIntent, SupplementVocab, MemberVocab, IntakeQuantity)):
        return {k: _data(v) for k, v in asdict(value).items()}
    if isinstance(value, dict):
        return {k: _data(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_data(v) for v in value]
    return value


def voice_json(data: dict[str, Any]) -> bytes:
    import json

    # Legacy stored doses can be non-finite. Refuse before the strict JSON encoder
    # raises an untyped exception in the parent, even for an unrelated utterance.
    for supplement in data.get("supplements", ()):
        if supplement.dose is not None and not math.isfinite(supplement.dose):
            raise ParserFailure(ParserCode.parser_unavailable)
    out = bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False, default=_data).iterencode(
        data
    ):
        # Encoder emits individual strings; bound them before encoding/copying.
        if len(chunk) > RESULT_MAX:
            limit()
        raw = chunk.encode("utf-8")
        if len(out) + len(raw) > RESULT_MAX:
            limit()
        out.extend(raw)
    return bytes(out)


def _voice_request(raw: bytes, operation: Operation) -> dict[str, Any]:
    import json

    keys = (
        {"text", "members"}
        if operation == Operation.voice_member
        else {
            "hypotheses",
            "supplements",
            "members",
            "custom_metrics",
            "now",
            "unit_system",
            "temperature_unit",
        }
    )
    allowed = (
        keys
        | {"iso", "zone"}
        | set(MemberVocab.__dataclass_fields__)
        | set(SupplementVocab.__dataclass_fields__)
    )
    allowed.add("llm_hint")
    admit_json(raw, maximum=RESULT_MAX, keys=allowed, array_limits={"hypotheses": 5})
    data = fields(
        json.loads(raw),
        keys | ({"llm_hint"} if operation == Operation.voice_parse else set()),
        keys,
    )
    if "llm_hint" in data and (
        type(data["llm_hint"]) is not str or _utf8_size(data["llm_hint"]) > 65536
    ):
        raise invalid()
    if type(data["members"]) is not list:
        raise invalid()
    data["members"] = [_vocab(row, member=True) for row in data["members"]]
    if operation == Operation.voice_member:
        if type(data["text"]) is not str:
            raise invalid()
        return data
    if (
        type(data["hypotheses"]) is not list
        or not 1 <= len(data["hypotheses"]) <= 5
        or any(type(t) is not str for t in data["hypotheses"])
    ):
        raise invalid()
    if (
        type(data["supplements"]) is not list
        or type(data["custom_metrics"]) is not list
        or any(type(t) is not str for t in data["custom_metrics"])
    ):
        raise invalid()
    data["supplements"] = [_vocab(row, member=False) for row in data["supplements"]]
    if data["unit_system"] not in ("metric", "imperial") or data["temperature_unit"] not in (
        "C",
        "F",
    ):
        raise invalid()
    clock = fields(data["now"], {"iso", "zone"}, {"iso", "zone"})
    try:
        instant = datetime.datetime.fromisoformat(clock["iso"])
        if instant.tzinfo is None:
            raise invalid()
        data["now"] = (
            instant.astimezone(ZoneInfo(clock["zone"])) if clock["zone"] is not None else instant
        )
    except (ValueError, TypeError, KeyError):
        raise invalid() from None
    return data


def voice_operation(
    raw: bytes, operation: Operation
) -> UUID | tuple[str, list[ParsedIntent]] | None:
    from app.services.supplement_classify import classify_supplement
    from app.services.voice_intent import detect_member, parse_actions

    data = _voice_request(raw, operation)
    if operation == Operation.voice_member:
        member = detect_member(data["text"], data["members"])
        return member.id if member else None
    hypotheses = data.pop("hypotheses")
    try:
        for text in hypotheses:
            validate_hypothesis(text)
    except VoiceAdmissionError:
        return "", [
            ParsedIntent(
                kind="unknown",
                reason="unavailable",
                summary="Voice entry isn't available for this input.",
            )
        ]
    hint = data.pop("llm_hint", None)
    if hint is not None:
        action = voice_hint(hypotheses[0], data["supplements"], hint)
        return hypotheses[0], [action or ParsedIntent(kind="unknown")]

    def parse(text: str) -> list[ParsedIntent]:
        return parse_actions(
            text, **data, is_known_product=lambda name: classify_supplement(name) != "other"
        )

    def refused(actions: list[ParsedIntent]) -> bool:
        return any(a.kind == "unknown" and a.reason for a in actions)

    def score(actions: list[ParsedIntent]) -> tuple[int, float]:
        good = [a for a in actions if a.kind != "unknown"]
        return (len(good), sum(a.confidence for a in good) / len(good)) if good else (0, 0.0)

    transcript, actions = hypotheses[0], parse(hypotheses[0])
    if not refused(actions):
        for text in hypotheses[1:]:
            alternative = parse(text)
            if refused(alternative):
                for a in actions:
                    a.confidence = min(a.confidence, 0.5)
            elif score(alternative) > score(actions):
                transcript, actions = text, alternative
    return transcript, actions


def _intent(value: object) -> ParsedIntent:
    from app.services.voice_intent import FRACTIONS

    value = fields(
        value, set(ParsedIntent.__dataclass_fields__), set(ParsedIntent.__dataclass_fields__)
    )
    result = dict(value)
    floats = {
        "confidence",
        "intake_fraction",
        "intake_amount",
        "value",
        "value2",
        "dose_amount",
        "distance_m",
    }
    ints = {"spoken_count", "duration_min", "mood", "severity"}
    for key, item in value.items():
        if item is None and key not in {
            "kind",
            "confidence",
            "summary",
            "candidates",
            "journal_tags",
            "food_weak",
        }:
            continue
        if key in floats | ints:
            if type(item) not in ((int,) if key in ints else (float, int)) or not math.isfinite(
                item
            ):
                raise invalid()
        elif key in ("member_id", "supplement_id"):
            result[key] = _uuid(item)
        elif key == "candidates":
            if type(item) is not list:
                raise invalid()
            result[key] = [_vocab(c, member=False) for c in item]
        elif key == "intake_quantity":
            q = fields(
                item,
                {"fraction", "amount", "unit", "count"},
                {"fraction", "amount", "unit", "count"},
            )
            for k in ("fraction", "amount", "count"):
                if q[k] is not None and (
                    type(q[k]) not in ((int,) if k == "count" else (int, float))
                    or not math.isfinite(q[k])
                ):
                    raise invalid()
            if q["unit"] is not None and (
                type(q["unit"]) is not str or _utf8_size(q["unit"]) > 65536
            ):
                raise invalid()
            if q["fraction"] is not None and q["fraction"] not in FRACTIONS:
                raise invalid()
            result[key] = IntakeQuantity(**q)
        elif key == "journal_tags":
            if type(item) is not list or any(
                type(t) is not str or _utf8_size(t) > 65536 for t in item
            ):
                raise invalid()
        elif key in ("food_weak", "ongoing"):
            if type(item) is not bool:
                raise invalid()
        elif key in ("occurred_at", "night_of"):
            try:
                result[key] = (
                    datetime.datetime.fromisoformat(item)
                    if key == "occurred_at"
                    else datetime.date.fromisoformat(item)
                )
                if key == "occurred_at" and result[key].tzinfo is None:
                    raise invalid()
            except (TypeError, ValueError):
                raise invalid() from None
        elif type(item) is not str or _utf8_size(item) > 65536:
            raise invalid()
    if (
        value["kind"]
        not in (
            "supplement",
            "measurement",
            "water",
            "sleep",
            "dose",
            "journal",
            "symptom",
            "food",
            "exercise",
            "unknown",
        )
        or not 0 <= value["confidence"] <= 1
        or value["reason"] not in (None, "negated", "question", "generic", "unavailable")
        or (
            value["metric_type"] is not None
            and value["metric_type"] not in {m.value for m in MetricType}
        )
        or value["meal"] not in (None, "breakfast", "lunch", "dinner", "snack")
        or (value["intake_fraction"] is not None and value["intake_fraction"] not in FRACTIONS)
    ):
        raise invalid()
    return ParsedIntent(**result)


def encode_algorithm_result(result: object, header: JobHeader) -> Iterator[bytes]:
    import json

    operation = header.operation
    head: dict[str, Any] = {"type": "algorithm", "kind": operation.value}
    records: Iterator[dict[str, Any]] = iter(())
    if operation == Operation.candidates:
        if not isinstance(result, CandidateResult):
            raise invalid()
        if len(result.measurements) + len(result.labs) > CANDIDATE_MAX:
            limit()
        head.update(
            measurements=len(result.measurements),
            labs=len(result.labs),
            document_date=result.document_date.isoformat() if result.document_date else None,
        )
        records = (asdict(c) for batch in (result.measurements, result.labs) for c in batch)
    elif operation == Operation.voice_member:
        head["member_id"] = str(result) if result is not None else None
    elif operation == Operation.voice_parse:
        transcript, actions = cast(tuple[str, list[ParsedIntent]], result)
        if len(actions) > VOICE_BYTES:
            limit()
        head.update(count=len(actions), transcript_bytes=_utf8_size(transcript))
        records = (_data(c) for c in actions)
    else:
        raise invalid()
    end = frame(metadata({"type": "success"}))
    first = frame(metadata(head))
    used = len(first) + len(end)
    if used > header.limits.result_bytes:
        limit()
    yield first
    if operation == Operation.voice_parse:
        raw = transcript.encode("utf-8")
        if len(raw) > VOICE_BYTES:
            limit()
        used += len(raw) + 4
        if used > header.limits.result_bytes:
            limit()
        yield frame(raw)
    for row in records:
        raw = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
            "utf-8"
        )
        used += len(raw) + 4
        if len(raw) > 1024**2 or used > header.limits.result_bytes:
            limit()
        yield frame(raw)
    yield end


async def read_algorithm_result(reader: FrameReader, header: JobHeader) -> AlgorithmResult:
    reader.total_max = min(reader.total_max, header.limits.result_bytes)
    head = decode_metadata(await reader.read_frame(maximum=META_MAX))
    result_failure(head)
    operation = header.operation
    keys = {"type", "kind"} | (
        {"measurements", "labs", "document_date"}
        if operation == Operation.candidates
        else {"member_id"}
        if operation == Operation.voice_member
        else {"count", "transcript_bytes"}
    )
    head = fields(head, keys, keys)
    if head["type"] != "algorithm" or head["kind"] != operation.value:
        raise invalid()
    result: AlgorithmResult
    if operation == Operation.voice_member:
        result = _uuid(head["member_id"]) if head["member_id"] is not None else None
    else:
        if operation == Operation.candidates:
            if (
                any(not integer(head[k], 0, CANDIDATE_MAX) for k in ("measurements", "labs"))
                or head["measurements"] + head["labs"] > CANDIDATE_MAX
            ):
                raise invalid()
            try:
                day = (
                    datetime.date.fromisoformat(head["document_date"])
                    if head["document_date"] is not None
                    else None
                )
            except (ValueError, TypeError):
                raise invalid() from None
            count = head["measurements"] + head["labs"]
        else:
            if not integer(head["count"], 1, VOICE_BYTES) or not integer(
                head["transcript_bytes"], 0, VOICE_BYTES
            ):
                raise invalid()
            raw = await reader.read_frame(maximum=VOICE_BYTES)
            if len(raw) != head["transcript_bytes"]:
                raise invalid()
            try:
                transcript = raw.decode("utf-8")
            except UnicodeError:
                raise invalid() from None
            count = head["count"]
        rows: list[Any] = []
        row: Candidate | LabCandidate | ParsedIntent
        for i in range(count):
            raw = await reader.read_frame(maximum=1024**2)
            if raw.startswith(b'{"type":"failure",'):
                result_failure(decode_metadata(raw))
            if operation == Operation.candidates:
                lab = i >= head["measurements"]
                keys = set((LabCandidate if lab else Candidate).__dataclass_fields__)
                # Candidate rows are flat; arrays/nested objects are never legal.
                value = _decode_health_object(raw, keys, 65536)
                row = _candidate(value, lab)
            else:
                keys = (
                    set(ParsedIntent.__dataclass_fields__)
                    | set(SupplementVocab.__dataclass_fields__)
                    | set(IntakeQuantity.__dataclass_fields__)
                )
                admit_json(raw, maximum=1024**2, keys=keys)
                row = _intent(decode_metadata(raw, maximum=1024**2))
            rows.append(row)
        result = (
            CandidateResult(
                tuple(rows[: head["measurements"]]), tuple(rows[head["measurements"] :]), day
            )
            if operation == Operation.candidates
            else (transcript, rows)
        )
    terminal = decode_metadata(await reader.read_frame(maximum=META_MAX))
    result_failure(terminal)
    if terminal != {"type": "success"}:
        raise invalid()
    await reader.finish()
    return result


def finite_number_value(value: object) -> float | None:
    from app.services.parser_limits import finite_number

    return finite_number(str(value)) if value is not None and not isinstance(value, bool) else None


def voice_hint(text: str, vocab: list[SupplementVocab], raw: str) -> ParsedIntent | None:
    import json

    from app.services.voice_intent import (
        _match_supplement,
        intake_summary_suffix,
        read_intake_quantity,
        split_clauses,
        tokens_for,
        with_intake_quantity,
    )

    keys = {
        "kind",
        "name",
        "fraction",
        "amount",
        "unit",
        "metric_type",
        "value",
        "value2",
        "amount_ml",
        "duration_min",
        "dose_name",
        "dose_amount",
        "dose_unit",
    }
    try:
        admit_json(raw.encode("utf-8"), maximum=65536, keys=keys)
        data = json.loads(raw)
    except (ParserFailure, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    if kind == "supplement" and data.get("name"):
        # Quantities belong to a clause. A model's name alone cannot identify which
        # coordinated clause it meant, especially when the grammar didn't know the names.
        tokens = tokens_for(text)
        q = read_intake_quantity(tokens) if len(split_clauses(tokens)) == 1 else IntakeQuantity()
        suffix = intake_summary_suffix(q)
        spoken = str(data["name"]).strip()[:160]
        best, ties, score = _match_supplement(spoken.lower(), vocab)
        if best and score >= 0.5:
            return with_intake_quantity(
                ParsedIntent(
                    kind="supplement",
                    supplement_id=best.id,
                    supplement_name=best.name,
                    candidates=ties if len(ties) > 1 else [],
                    confidence=round(min(0.8, score), 2),
                    summary=f"Log {best.name}{suffix}",
                ),
                q,
            )
        # The model is confident it's a supplement intake but the name isn't in the regimen —
        # propose creating it on confirm (supplement_id stays None), same as the grammar tier.
        if spoken:
            pretty = spoken.title()
            return with_intake_quantity(
                ParsedIntent(
                    kind="supplement",
                    supplement_name=pretty,
                    confidence=0.5,
                    summary=f"Log {pretty}{suffix}",
                ),
                q,
            )
    if kind == "measurement" and data.get("metric_type") and data.get("value") is not None:
        try:
            mt = MetricType(str(data["metric_type"]))
        except ValueError:
            return None  # model returned junk for the enum — fall back to unknown
        value = finite_number_value(data.get("value"))
        if value is None:
            return None
        return ParsedIntent(
            kind="measurement",
            metric_type=mt.value,
            value=value,
            value2=finite_number_value(data.get("value2")),
            unit=str(data["unit"])[:20] if data.get("unit") else None,
            confidence=0.6,
            summary=f"{mt.value.replace('_', ' ')} {value:g}",
        )
    if kind == "water":
        ml = finite_number_value(data.get("amount_ml")) or finite_number_value(data.get("value"))
        if ml is None or not 0 < ml <= 10000:
            return None
        return ParsedIntent(
            kind="water",
            metric_type="other",
            custom_metric="hydration",
            value=float(int(ml)),
            unit="ml",
            confidence=0.6,
            summary=f"{int(ml)} ml of water",
        )
    if kind == "sleep":
        mins = finite_number_value(data.get("duration_min"))
        if mins is None or not 0 < mins <= 24 * 60:
            return None
        return ParsedIntent(
            kind="sleep", duration_min=int(mins), confidence=0.6, summary=f"Slept {int(mins)} min"
        )
    if kind == "dose" and data.get("dose_name"):
        name = str(data["dose_name"]).strip()[:120]
        amount = finite_number_value(data.get("dose_amount"))
        unit = str(data["dose_unit"])[:20] if data.get("dose_unit") else None
        return ParsedIntent(
            kind="dose",
            dose_kind="insulin" if "insulin" in name.lower() else "medication",
            dose_name=name.title(),
            dose_amount=amount,
            dose_unit=unit,
            confidence=0.6,
            summary=f"{name}" + (f" {amount:g} {unit or ''}".rstrip() if amount else ""),
        )
    return None
