"""Streaming XML admission shared by secret-free parser operations."""

from __future__ import annotations

import codecs
import datetime
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, NoReturn

from defusedxml.common import DTDForbidden
from defusedxml.ElementTree import DefusedXMLParser

from parser_runner.clinical_types import MAX_PARSE_ROWS, ImportedSample
from parser_runner.contract import ParserCode, ParserFailure

XML_DEPTH = 64
XML_TEXT_BYTES = 1024**2


def limit() -> NoReturn:
    raise ParserFailure(ParserCode.input_limit_exceeded)


@dataclass
class XmlFrame:
    tag: str
    text_bytes: int = 0
    pieces: list[str] = field(default_factory=list)


class BoundedXmlTarget:
    def __init__(self) -> None:
        self.stack: list[XmlFrame] = []
        self.max_depth = 0
        self.max_element_text_bytes = 0

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if len(self.stack) >= XML_DEPTH:
            limit()
        size = sum(len(v.encode("utf-8")) for v in attrs.values())
        if size > XML_TEXT_BYTES:
            limit()
        self.stack.append(XmlFrame(tag.rsplit("}", 1)[-1].lower(), size))
        self.max_depth = max(self.max_depth, len(self.stack))
        self.max_element_text_bytes = max(self.max_element_text_bytes, size)
        self.on_start(self.stack[-1].tag, attrs)

    def data(self, text: str) -> None:
        if not self.stack:
            return
        frame = self.stack[-1]
        size = len(text.encode("utf-8"))
        if frame.text_bytes + size > XML_TEXT_BYTES:
            limit()
        frame.text_bytes += size
        self.max_element_text_bytes = max(self.max_element_text_bytes, frame.text_bytes)
        if self.keep_text(frame.tag):
            frame.pieces.append(text)

    def end(self, tag: str) -> None:
        frame = self.stack[-1]
        self.on_end(frame.tag, "".join(frame.pieces))
        self.stack.pop()

    def close(self) -> None:
        return None

    def doctype(self, name: str, sysid: str | None, pubid: str | None) -> None:
        raise DTDForbidden(name, sysid, pubid)

    def keep_text(self, tag: str) -> bool:
        return False

    def on_start(self, tag: str, attrs: dict[str, str]) -> None:
        pass

    def on_end(self, tag: str, text: str) -> None:
        pass


class _XmlLexicalAdmission:
    """Bound incomplete Expat tokens, including quoted attributes/comments/CDATA.

    Decode only for admission; feed the original bytes so Expat owns XML encodings.
    No token text is retained here. Chunk boundaries have no lexical meaning.
    """

    def __init__(self, encoding: str) -> None:
        self.decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
        self.mode = "text"
        self.prefix = ""
        self.tail = ""
        self.quote: str | None = None
        self.token_bytes = self.attribute_bytes = 0
        self.doctype_subset = self.doctype_comment = self.doctype_pi = False

    def feed(self, raw: bytes, *, final: bool = False) -> None:
        for char in self.decoder.decode(raw, final=final):
            if self.mode == "text":
                if char == "&":
                    self.mode, self.token_bytes = "entity", 1
                elif char == "<":
                    self.mode, self.prefix = "markup", "<"
                    self.token_bytes = self.attribute_bytes = 0
                continue
            self.token_bytes += len(char.encode("utf-8"))
            if self.mode == "entity":
                if self.token_bytes > XML_TEXT_BYTES:
                    limit()
                if char == ";":
                    self.mode = "text"
                continue
            # Fixed delimiter/name overhead is bounded independently of attribute text.
            if self.token_bytes > XML_TEXT_BYTES + 65536:
                limit()
            self.tail = (self.tail + char)[-4:]
            if self.mode == "comment":
                if self.tail.endswith("-->"):
                    self.mode = "text"
                continue
            if self.mode == "cdata":
                if self.tail.endswith("]]>"):
                    self.mode = "text"
                continue
            if self.mode == "doctype":
                # Bound the whole subset, not each inner declaration. Quoted
                # values/comments may contain brackets and closing delimiters.
                if self.doctype_comment:
                    if self.tail.endswith("-->"):
                        self.doctype_comment = False
                    continue
                if self.doctype_pi:
                    if self.tail.endswith("?>"):
                        self.doctype_pi = False
                    continue
                if not self.quote:
                    if self.tail == "<!--":
                        self.doctype_comment = True
                    elif self.tail.endswith("<?"):
                        self.doctype_pi = True
                    elif char == "[":
                        self.doctype_subset = True
                    elif char == "]":
                        self.doctype_subset = False
                    elif char == ">" and not self.doctype_subset:
                        self.mode = "text"
            if len(self.prefix) < 9:
                self.prefix += char
                if self.prefix == "<!--":
                    self.mode = "comment"
                elif self.prefix == "<![CDATA[":
                    self.mode = "cdata"
                elif self.prefix == "<!DOCTYPE":
                    self.mode = "doctype"
            if self.quote:
                if char == self.quote:
                    self.quote = None
                else:
                    self.attribute_bytes += len(char.encode("utf-8"))
                    if self.attribute_bytes > XML_TEXT_BYTES:
                        limit()
            elif char in ("'", '"'):
                self.quote = char
            elif char == ">" and self.mode != "doctype":
                self.mode = "text"


def _xml_encoding(prefix: bytes) -> str:
    if prefix.startswith(b"\xff\xfe") or (
        len(prefix) >= 2 and prefix[0] in b"< \t\r\n" and prefix[1] == 0
    ):
        return "utf-16" if prefix.startswith(b"\xff\xfe") else "utf-16-le"
    if prefix.startswith(b"\xfe\xff") or (
        len(prefix) >= 2 and prefix[0] == 0 and prefix[1] in b"< \t\r\n"
    ):
        return "utf-16" if prefix.startswith(b"\xfe\xff") else "utf-16-be"
    prefix = prefix.removeprefix(b"\xef\xbb\xbf")
    if prefix.startswith(b"<?xml") and prefix[5:6] in (b" ", b"\t", b"\r", b"\n"):
        declaration = prefix.split(b"?>", 1)[0]
        rest = declaration.partition(b"encoding")[2].lstrip()
        if rest.startswith(b"="):
            rest = rest[1:].lstrip()
            if rest[:1] in (b"'", b'"'):
                return rest[1:].split(rest[:1], 1)[0].decode("ascii")
    return "utf-8-sig"


def parse_xml_chunks(chunks: Iterable[bytes], target: BoundedXmlTarget) -> None:
    parser = DefusedXMLParser(
        target=target, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )

    def admit_doctype(
        name: str, sysid: str | None, pubid: str | None, has_internal_subset: int
    ) -> None:
        target.doctype(name, sysid, pubid)

    # Consult the target before any internal declarations; entities/external
    # references remain independently forbidden by defusedxml.
    parser.parser.StartDoctypeDeclHandler = admit_doctype
    iterator = (
        raw[offset : offset + 4096] for raw in chunks for offset in range(0, len(raw), 4096)
    )
    # A bounded prefix permits encoding detection even on single-byte input chunks.
    prefix = bytearray()
    while len(prefix) < 9:
        try:
            raw = next(iterator)
        except StopIteration:
            break
        prefix.extend(raw)
    # An ASCII-compatible declaration may put its encoding after whitespace.
    # Retain one bounded declaration, with a monotonic delimiter search, rather
    # than choosing a decoder while its encoding is still unread.
    declaration = bytes(prefix).removeprefix(b"\xef\xbb\xbf")
    if (
        declaration.startswith(b"<?xml")
        and declaration[5:6] in (b" ", b"\t", b"\r", b"\n")
        and b"?>" not in declaration
    ):
        tail = bytes(prefix[-1:])
        for raw in iterator:
            if len(prefix) + len(raw) > XML_TEXT_BYTES + 65536:
                limit()
            complete = b"?>" in tail + raw
            prefix.extend(raw)
            if complete:
                break
            tail = raw[-1:]
    admission = _XmlLexicalAdmission(_xml_encoding(bytes(prefix)))

    def feed(raw: bytes) -> None:
        for offset in range(0, len(raw), 4096):
            piece = raw[offset : offset + 4096]
            admission.feed(piece)
            parser.feed(piece)

    feed(bytes(prefix))
    for chunk in iterator:
        feed(chunk)
    admission.feed(b"", final=True)
    parser.close()


def parse_xml(data: bytes, target: BoundedXmlTarget) -> None:
    parse_xml_chunks((data,), target)


CSV_COLUMNS = 256
CELL_BYTES = 64 * 1024
ROW_BYTES = 1024**2
TAIL_WARNING = "Additional input was not counted; split the file to import the rest."
STOP_WARNING = f"stopped after {MAX_PARSE_ROWS} readings (very large export)"


class HealthStop(Exception):
    """A bounded lookahead found input outside the considered prefix."""


@dataclass
class HealthBudget:
    csv_rows: Iterator[tuple[int, list[str]]] | None = field(default=None, repr=False)
    output: list[ImportedSample] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    steps: dict[datetime.date, float] = field(default_factory=dict)
    samples: int = 0
    errors: int = 0
    pending_bp: int = 0
    retained_rows: int = 0
    parse_limit_reached: bool = False

    def reserve(self) -> None:
        if self.samples + self.errors >= MAX_PARSE_ROWS:
            self.parse_limit_reached = True
            raise HealthStop
        self.samples += 1
        self.retained_rows = max(self.retained_rows, self.samples + self.errors)

    def error(self, errors: list[str], message: str) -> None:
        if self.samples + self.errors >= MAX_PARSE_ROWS:
            self.parse_limit_reached = True
            raise HealthStop
        self.errors += 1
        self.retained_rows = max(self.retained_rows, self.samples + self.errors)
        errors.append(message)


def decoded_chunks(chunks: Iterable[bytes]) -> Iterable[str]:
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    for raw in chunks:
        # Limit decoding allocations even if a bytes wrapper supplies a large chunk.
        for offset in range(0, len(raw), 4096):
            yield decoder.decode(raw[offset : offset + 4096])
    yield decoder.decode(b"", final=True)


def iter_csv_rows(chunks: Iterable[bytes]) -> Iterator[tuple[int, list[str]]]:
    """Admit each character, yielding each bounded row with its starting source line."""
    import csv
    import io

    row: list[str] = []
    state, columns, cell_bytes, row_bytes = "start", 1, 0, 0
    skip_lf = False
    source_line = row_line = 1
    previous_cr = False
    for text in decoded_chunks(chunks):
        for char in text:
            # Count physical lines even inside quoted cells; CRLF counts once.
            if char == "\r" or (char == "\n" and not previous_cr):
                source_line += 1
            previous_cr = char == "\r"
            if skip_lf:
                skip_lf = False
                if char == "\n":
                    continue
            terminal = char in "\r\n" and state != "quoted"
            if terminal:
                try:
                    yield row_line, next(csv.reader(io.StringIO("".join(row), newline="")), [])
                except csv.Error:
                    raise ParserFailure(ParserCode.invalid_request) from None
                row.clear()
                row_line = source_line
                state, columns, cell_bytes, row_bytes = "start", 1, 0, 0
                skip_lf = char == "\r"
                continue
            size = len(char.encode("utf-8"))
            row_bytes += size
            if row_bytes > ROW_BYTES:
                limit()
            delimiter = char == "," and state != "quoted"
            if delimiter:
                columns += 1
                if columns > CSV_COLUMNS:
                    limit()
                cell_bytes, state = 0, "start"
            elif char == '"' and state in ("start", "quoted"):
                state = "quoted" if state == "start" else "quote"
            else:
                cell_bytes += size
                if cell_bytes > CELL_BYTES:
                    limit()
                state = (
                    "quoted"
                    if state == "quote" and char == '"'
                    else ("quoted" if state == "quoted" else "plain")
                )
            row.append(char)
    if row:
        try:
            yield row_line, next(csv.reader(io.StringIO("".join(row), newline="")), [])
        except csv.Error:
            raise ParserFailure(ParserCode.invalid_request) from None


class JsonStringAdmission:
    def __init__(self, maximum: int = CELL_BYTES) -> None:
        self.maximum = maximum
        self.quoted = self.escaped = self.high_surrogate = False
        self.string_bytes = self.unicode_left = 0
        self.unicode_digits = ""

    def feed(self, char: str) -> None:
        if self.quoted:
            if self.unicode_left:
                if char not in "0123456789abcdefABCDEF":
                    raise ParserFailure(ParserCode.invalid_request)
                self.unicode_digits += char
                self.unicode_left -= 1
                if not self.unicode_left:
                    codepoint = int(self.unicode_digits, 16)
                    if (self.high_surrogate and not 0xDC00 <= codepoint <= 0xDFFF) or (
                        0xDC00 <= codepoint <= 0xDFFF and not self.high_surrogate
                    ):
                        raise ParserFailure(ParserCode.invalid_request)
                    if 0xDC00 <= codepoint <= 0xDFFF and self.high_surrogate:
                        self.string_bytes += (
                            1  # previous surrogate spent three; pair is four UTF-8 bytes
                        )
                    else:
                        self.string_bytes += 1 if codepoint < 128 else 2 if codepoint < 2048 else 3
                    self.high_surrogate = 0xD800 <= codepoint <= 0xDBFF
            elif self.escaped:
                self.escaped = False
                if char == "u":
                    self.unicode_left, self.unicode_digits = 4, ""
                elif char in '"\\/bfnrt':
                    if self.high_surrogate:
                        raise ParserFailure(ParserCode.invalid_request)
                    self.string_bytes += 1
                    self.high_surrogate = False
                else:
                    raise ParserFailure(ParserCode.invalid_request)
            elif char == "\\":
                self.escaped = True
            elif char == '"':
                if self.high_surrogate:
                    raise ParserFailure(ParserCode.invalid_request)
                self.quoted = False
            else:
                if self.high_surrogate:
                    raise ParserFailure(ParserCode.invalid_request)
                self.string_bytes += len(char.encode("utf-8"))
                self.high_surrogate = False
            if self.string_bytes > self.maximum:
                limit()
        elif char == '"':
            self.quoted, self.string_bytes, self.high_surrogate = True, 0, False


def iter_json_records(chunks: Iterable[bytes]) -> Iterator[dict[str, Any]]:
    """Top-level array, one admitted value at a time, before stdlib expansion."""
    import json
    import math

    def invalid_json() -> NoReturn:
        raise ParserFailure(ParserCode.invalid_request)

    def finite(value: object) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            invalid_json()
        if isinstance(value, dict):
            for child in value.values():
                finite(child)
        elif isinstance(value, list):
            for child in value:
                finite(child)

    phase, depth = "array", 0
    strings = JsonStringAdmission()
    record: list[str] = []
    record_bytes = 0
    for text in decoded_chunks(chunks):
        for char in text:
            if phase == "done":
                if not char.isspace():
                    invalid_json()
                continue
            if phase == "array":
                if char.isspace():
                    continue
                if char != "[":
                    invalid_json()
                phase, depth = "first", 1
                continue
            if phase in ("first", "next") and not record:
                if char.isspace():
                    continue
                if char == "]" and phase == "first":
                    phase = "done"
                    continue
                phase = "value"
            if not strings.quoted and depth == 1 and char in ",]":
                if not record:
                    invalid_json()
                try:
                    value = json.loads("".join(record), parse_constant=lambda _: invalid_json())
                except (ValueError, RecursionError):
                    invalid_json()
                finite(value)
                record.clear()
                record_bytes = 0
                phase = "next" if char == "," else "done"
                yield value if isinstance(value, dict) else {}
                continue
            size = len(char.encode("utf-8"))
            record_bytes += size
            if record_bytes > ROW_BYTES:
                limit()
            was_quoted = strings.quoted
            strings.feed(char)
            if not was_quoted and char in "[{":
                if depth >= XML_DEPTH:
                    limit()
                depth += 1
            elif not was_quoted and char in "]}":
                depth -= 1
                if depth < 1:
                    invalid_json()
            record.append(char)
    if phase != "done":
        invalid_json()


MAX_SECOND_READER_BYTES = 200_000
CANDIDATE_MAX = 2_000
CONTEXT_BYTES = 64 * 1024
VOICE_BYTES = 16 * 1024
NUMERIC_CHARS = 64


def admit_text(text: str, maximum: int, *, line_maximum: int | None = None) -> None:
    """Count UTF-8 in bounded chunks before any normalization or parsing."""
    used = line_bytes = 0
    if len(text) > maximum:
        limit()
    for start in range(0, len(text), 4096):
        chunk = text[start : start + 4096]
        try:
            used += len(chunk.encode("utf-8"))
        except UnicodeError:
            raise ParserFailure(ParserCode.invalid_request) from None
        if used > maximum:
            limit()
        if line_maximum is not None:
            # Context spans have always used LF boundaries. Other separators
            # remain part of that span even when a lab/header reader splits them.
            pieces = chunk.split("\n")
            for i, piece in enumerate(pieces):
                line_bytes += len(piece.encode("utf-8"))
                if line_bytes > line_maximum:
                    limit()
                if i < len(pieces) - 1:
                    line_bytes = 0


class VoiceAdmissionError(ValueError):
    """Fixed refusal, never includes spoken text."""


def finite_number(token: str) -> float | None:
    import math

    if len(token) > NUMERIC_CHARS:
        return None
    try:
        number = float(token)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def validate_hypothesis(text: str) -> None:
    try:
        admit_text(text, VOICE_BYTES)
    except ParserFailure:
        raise VoiceAdmissionError("unavailable") from None
    # Check runs BEFORE punctuation/unit normalization can split a dangerous number.
    start = None
    for i in range(len(text) + 1):
        char = text[i] if i < len(text) else " "
        if char.isalnum() or char in ".,+-–—−":
            if start is None:
                start = i
        elif start is not None:
            token = text[start:i].translate(str.maketrans("–—−", "---")).strip(".,+-").lower()
            if token in ("nan", "inf", "infinity"):
                raise VoiceAdmissionError("unavailable")
            run = 0
            for c in token:
                run = run + 1 if c.isdigit() or c in ".," else 0
                if run > NUMERIC_CHARS:
                    raise VoiceAdmissionError("unavailable")
            if token and token[0].isdigit() and "e" in token:
                # Scientific numeric spellings must not normalize into suffix readings.
                import re

                if re.match(r"[\d.,]+e[+-]?\d+", token):
                    raise VoiceAdmissionError("unavailable")
            start = None


def admit_json(
    raw: bytes,
    *,
    maximum: int,
    items: int | None = None,
    keys: set[str] | None = None,
    rows: dict[str, set[str]] | None = None,
    array_limits: dict[str, int] | None = None,
) -> None:
    """Structural/string/number admission without constructing JSON containers.

    All array entries count, including invalid or duplicate candidate rows. The
    decoder only runs after this pass; recursion is limited to eight containers.
    """
    if len(raw) > maximum:
        limit()
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise ParserFailure(ParserCode.invalid_request) from None
    pos, count = 0, 0

    def space() -> None:
        nonlocal pos
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1

    def string(*, key: bool = False) -> str:
        nonlocal pos
        start = pos
        admission = JsonStringAdmission(CONTEXT_BYTES)
        admission.feed(text[pos])
        pos += 1
        while pos < len(text) and admission.quoted:
            admission.feed(text[pos])
            pos += 1
        if admission.quoted:
            raise ParserFailure(ParserCode.invalid_request)
        if key and keys is not None and text[start + 1 : pos - 1] not in keys:
            raise ParserFailure(ParserCode.invalid_request)
        return text[start + 1 : pos - 1] if key else ""

    def value(depth: int, row_keys: set[str] | None = None, array_max: int | None = None) -> None:
        nonlocal pos, count
        space()
        if pos >= len(text):
            raise ParserFailure(ParserCode.invalid_request)
        char = text[pos]
        if rows is not None and (
            (depth <= 2 and char != ("{" if depth in (0, 2) else "["))
            or (depth > 2 and char in "[{")
        ):
            raise ParserFailure(ParserCode.invalid_request)
        if char in "[{":
            if depth >= 8:
                limit()
            close = "]" if char == "[" else "}"
            seen: set[str] = set()
            entries = 0
            pos += 1
            space()
            if pos < len(text) and text[pos] == close:
                pos += 1
                return
            while True:
                if char == "[":
                    count += 1
                    entries += 1
                    if items is not None and count > items:
                        limit()
                    if array_max is not None and entries > array_max:
                        limit()
                    child_keys, child_max = row_keys, None
                else:
                    if pos >= len(text) or text[pos] != '"':
                        raise ParserFailure(ParserCode.invalid_request)
                    key = string(key=True)
                    if key in seen or (
                        rows is not None and key not in (rows if depth == 0 else row_keys or set())
                    ):
                        raise ParserFailure(ParserCode.invalid_request)
                    seen.add(key)
                    child_keys = rows[key] if rows is not None and depth == 0 else None
                    child_max = (array_limits or {}).get(key)
                    space()
                    if pos >= len(text) or text[pos] != ":":
                        raise ParserFailure(ParserCode.invalid_request)
                    pos += 1
                value(depth + 1, child_keys, child_max)
                space()
                if pos < len(text) and text[pos] == close:
                    pos += 1
                    return
                if pos >= len(text) or text[pos] != ",":
                    raise ParserFailure(ParserCode.invalid_request)
                pos += 1
                space()
        elif char == '"':
            string()
        else:
            start = pos
            while pos < len(text) and text[pos] not in " \t\r\n,]}":
                pos += 1
                if pos - start > NUMERIC_CHARS:
                    limit()
            token = text[start:pos]
            if token not in ("null", "true", "false") and finite_number(token) is None:
                raise ParserFailure(ParserCode.invalid_request)

    value(0)
    space()
    if pos != len(text):
        raise ParserFailure(ParserCode.invalid_request)
