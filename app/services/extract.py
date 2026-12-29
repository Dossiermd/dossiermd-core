"""Pull text + candidate measurements out of an uploaded document.

Deliberately heuristic and *review-before-import*: we extract a document's text
layer (PDF via pdfminer, plain text/CSV directly, .eml via the stdlib email parser)
and run a handful of robust regexes for common vitals/labs. The caller reviews the
candidates and chooses what to save — so false positives are harmless. No external/LLM
calls. **Local OCR** is a best-effort fallback for image-only PDFs and image uploads:
RapidOCR (PP-OCR detection+recognition on ONNX Runtime, weights bundled in the wheel, no
network) with tesseract behind it; if neither is present it degrades to "".
"""

from __future__ import annotations

import datetime as _dt
import email
import email.policy
import io
import itertools
import math
import re
import unicodedata
from array import array
from bisect import bisect_right
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any

from app.services.parser_limits import CANDIDATE_MAX, CONTEXT_BYTES, admit_text, limit
from parser_runner.contract import TEXT_MAX, ParserFailure


@dataclass
class Candidate:
    metric_type: str
    value: float
    value2: float | None
    unit: str
    label: str  # the matched snippet (the exact text the value was read from)
    context: str = ""  # the surrounding line, so the reviewer sees where it came from
    measured_at: str | None = None  # ISO datetime read from the context line, if any
    # Aggregate qualifier ("mean"/"min"/"max"/…) when the line describes a summary
    # statistic rather than a point-in-time reading (e.g. a sleep study's "Mean SpO2
    # was 96%"). The review UI shows it and default-EXCLUDES such rows — importing a
    # nightly mean as a moment reading misrepresents the data.
    qualifier: str | None = None
    # --- Provenance of the reading, for the supervised review (see extract_llm.py) ---
    # Which reader produced it: the deterministic regexes, the optional LLM second reader,
    # or BOTH agreeing. Defaults keep every existing construction site regex-sourced and
    # fully confident, so nothing changes unless the second reader actually runs.
    source: str = "regex"  # "regex" | "llm" | "both"
    confidence: float = 1.0
    # Set when the two readers disagreed about this reading (a human-readable note naming
    # both values). The review UI sorts these first — a disagreement is the single best
    # signal of where a reviewer's attention is worth spending.
    conflict: str | None = None


@dataclass
class LabCandidate:
    """A single lab analyte read from a report line — analyte + value (+ the lab's own
    reference range when printed), for the supervised lab-panel review. The analyte is a
    ``lab_catalog`` key (matched server-side); everything is reviewer-editable before import."""

    analyte: str  # a lab_catalog key
    analyte_label: str  # human label (the catalog label, or the raw name if custom)
    value: float | None  # None when the report prints only a limit: see `value_text`
    unit: str
    ref_low: float | None = None  # the range printed ON the report (preferred over the catalog)
    ref_high: float | None = None
    # A result printed only as a limit ("< 0.5") is text and never the number 0.5. Its range is
    # text too ("< 5"), so nothing compares the two.
    value_text: str | None = None
    ref_text: str | None = None
    # The report's OWN marker beside the value ("H", "LL", …) as a ResultFlag value.
    report_flag: str | None = None
    # The report prints a range or a marker we could not read safely. The review then leaves
    # the range blank: a suggested range could call the value normal against the report.
    range_unread: bool = False
    label: str = ""  # the raw analyte name as printed
    context: str = ""  # the full line, so the reviewer sees where it came from
    collected_on: str | None = None  # ISO date parsed from the line / document
    # Same provenance triple as Candidate — see extract_llm.py.
    source: str = "regex"  # "regex" | "llm" | "both"
    confidence: float = 1.0
    conflict: str | None = None


@dataclass(frozen=True)
class CandidateResult:
    measurements: tuple[Candidate, ...]
    labs: tuple[LabCandidate, ...]
    document_date: _dt.date | None


class SourceContextIndex:
    """One admitted text and compact newline index shared by every reader."""

    def __init__(self, text: str) -> None:
        admit_text(text, TEXT_MAX, line_maximum=CONTEXT_BYTES)
        self.text = text
        self.starts = array("I", [0])
        self.starts.extend(i + 1 for i, c in enumerate(text) if c == "\n")
        self.cache: dict[tuple[int, int, bool], tuple[str, str | None, str | None]] = {}

    def lines(self) -> Iterator[str]:
        for i, start in enumerate(self.starts):
            end = self.starts[i + 1] - 1 if i + 1 < len(self.starts) else len(self.text)
            # splitlines semantics also cover CR and Unicode separators, within one
            # already admitted physical line rather than a second document-sized list.
            yield from self.text[start:end].splitlines()

    def context(self, start: int, end: int, day_first: bool) -> tuple[str, str | None, str | None]:
        key = (start, end, day_first)
        if key not in self.cache:
            if end - start > CONTEXT_BYTES:
                limit()
            admit_text(self.text[start:end], CONTEXT_BYTES)
            text = re.sub(r"\s+", " ", self.text[start:end]).strip()
            when = _find_datetime(text, day_first)
            agg = _AGGREGATE_RE.search(text)
            qualifier = _AGGREGATE_CANON.get(agg[1].lower(), agg[1].lower()) if agg else None
            self.cache[key] = (text, when, qualifier)
        return self.cache[key]

    def find_many(self, requests: tuple[tuple[float, str], ...]) -> tuple[str, ...]:
        """Batched substring matching (including numeric substrings, not just tokens).

        Aho-Corasick scans each line once. A state is expanded at most once per
        line; repeated occurrences cannot repeat the same query's work.
        """
        if len(requests) > CANDIDATE_MAX:
            limit()
        by_value: dict[str, set[int]] = {}
        names: set[str] = set()
        pending: dict[str, dict[str, list[int]]] = {}
        for i, (value, name) in enumerate(requests):
            if not math.isfinite(value):
                raise ValueError("invalid_candidate")
            needles = {f"{value:g}"}
            if value == int(value):
                needles.add(str(int(value)))
            name = name.strip().lower()
            for needle in needles:
                by_value.setdefault(needle, set()).add(i)
                if name:
                    names.add(name)
                    pending.setdefault(needle, {}).setdefault(name, []).append(i)
        trie: list[dict[str, int]] = [{}]
        fail = [0]
        output: list[list[str]] = [[]]
        for needle in by_value.keys() | names:
            state = 0
            for char in needle:
                if char not in trie[state]:
                    trie[state][char] = len(trie)
                    trie.append({})
                    fail.append(0)
                    output.append([])
                state = trie[state][char]
            output[state].append(needle)
        queue = deque(trie[0].values())
        while queue:
            state = queue.popleft()
            for char, child in trie[state].items():
                queue.append(child)
                fallback = fail[state]
                while fallback and char not in trie[fallback]:
                    fallback = fail[fallback]
                fail[child] = trie[fallback].get(char, 0)
        fallback_lines = [""] * len(requests)
        preferred = [""] * len(requests)
        for raw in self.lines():
            line = raw.strip()
            if not line:
                continue
            found: set[str] = set()
            visited: set[int] = set()
            state = 0
            for char in line.lower():
                while state and char not in trie[state]:
                    state = fail[state]
                state = trie[state].get(char, 0)
                match = state
                while match and match not in visited:
                    visited.add(match)
                    found.update(output[match])
                    match = fail[match]
            for needle in found:
                for i in by_value.pop(needle, ()):
                    if not fallback_lines[i]:
                        fallback_lines[i] = line[:300]
                matches = pending.get(needle)
                if matches is None:
                    continue
                # Join through values actually present, never revisit every unresolved
                # candidate for a repeated name. Each name/value pair resolves once.
                for name in found & matches.keys():
                    for i in matches.pop(name):
                        if not preferred[i]:
                            preferred[i] = line[:300]
                if not matches:
                    del pending[needle]
            if not by_value and not pending:
                break
        return tuple(p or f for p, f in zip(preferred, fallback_lines, strict=True))


_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}


def _find_datetime(context: str, day_first: bool = True) -> str | None:
    """Best-effort timestamp from a reading's context line, so documents that log many
    readings at different times (e.g. a monitoring report / CGM export) keep each one's own
    time rather than all sharing one date. `day_first` is the user's date-format preference
    (the starting point for ambiguous slash dates like 05/06); a clearly-out-of-range
    component still overrides it. Always reviewer-editable, so a wrong guess is harmless."""
    # 27/05/25 or 27-05-2025, optional time "10:46[:00]"
    m = re.search(
        r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})"
        r"(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        context,
    )
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        # Honour the preference, but let an impossible component force the obvious reading.
        if a > 12 >= b:
            day, month = a, b
        elif b > 12 >= a:
            day, month = b, a
        else:
            day, month = (a, b) if day_first else (b, a)
        result = _build_iso(y, month, day, m[4], m[5], m[6])
        if result:
            return result
    # ISO 2025-05-27 [10:46[:00]]
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", context)
    if m:
        result = _build_iso(int(m[1]), int(m[2]), int(m[3]), m[4], m[5], m[6])
        if result:
            return result
    # 27 May 2025 / 27 May 25
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{2,4})\b", context)
    if m and m[2][:3].lower() in _MONTHS:
        return _build_iso(int(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]), None, None, None)
    return None


_DATE_LABEL_RE = re.compile(
    r"\b(date|dated|collected|collection|sample|reported|report|visit|seen|drawn|received"
    r"|effective|recorded|recording|measurement|study|performed)\b",
    re.I,
)
# Lines whose date is about the PERSON, never the document — "Date of Birth: 07/03/1987"
# contains the word "date" and used to win the labelled-date race, filing a 2024 sleep
# study under 1987. Skip such lines entirely (not even a fallback candidate).
_NOT_DOC_DATE_RE = re.compile(r"\b(birth|dob|born|geb(?:oren)?)\b", re.I)


def _guess_document_date(index: SourceContextIndex, day_first: bool = True) -> _dt.date | None:
    """Best-effort single 'document date' (the letter/collection date) from a document's
    header, for sorting + onboarding backfill. Prefers a date on a line that names one
    ("Date: …", "Collected …", "Recorded …"); else the first plausible non-future date
    near the top. Date-of-birth lines are never document dates. Day granularity; always
    overridable in the review UI, so a wrong guess is harmless."""
    if not index.text:
        return None
    today = _dt.date.today()
    first_any: _dt.date | None = None
    # 80 non-blank lines: PDF text layers often emit one field per line, so a report's
    # own date ("Recorded Time …") can sit well below the letterhead block. For the same
    # reason a bare date line inherits the PREVIOUS line's label — "Date of Birth:" and
    # "07/03/1987" usually arrive as separate lines. Only a DATELESS line propagates as
    # a label; a complete "label: date" line must not leak onto its successor.
    prev_label = ""
    count = 0
    header_cursor = 0
    for line in index.lines():
        if not line.strip():
            continue
        if count == 80:
            break
        count += 1
        scope = f"{prev_label} {line}"
        start = index.text.find(line, header_cursor)
        header_cursor = start + len(line)
        _, iso, _ = index.context(start, header_cursor, day_first)
        prev_label = "" if iso else line
        if _NOT_DOC_DATE_RE.search(scope):
            continue
        if not iso:
            continue
        try:
            d = _dt.datetime.fromisoformat(iso).date()
        except ValueError:
            continue
        if d > today:  # a future date on a letter is almost never its issue date
            continue
        if _DATE_LABEL_RE.search(scope):
            return d  # a labelled date is the strongest signal
        if first_any is None:
            first_any = d
    return first_any


def _build_iso(
    year: int, month: int, day: int, hh: str | None, mm: str | None, ss: str | None
) -> str | None:
    if year < 100:
        year += 2000
    try:
        d = _dt.datetime(year, month, day, int(hh or 0), int(mm or 0), int(ss or 0))
    except ValueError:
        return None
    # Reject implausible years so a stray number isn't read as a date.
    if not (1900 <= year <= 2100):
        return None
    return d.isoformat()


@lru_cache(maxsize=1)
def _rapidocr_engine() -> object | None:
    """The RapidOCR engine (PP-OCR detection + recognition via ONNX Runtime), or None when
    the package isn't installed. Cached because a multi-page PDF OCRs page after page in the
    same sandbox child and model init costs ~0.6s; the process is short-lived either way.

    The ONNX weights ship INSIDE the wheel (``rapidocr/models/*.onnx``, ~32MB), so this never
    reaches the network — which is what lets it run in the scrubbed-env sandbox child.
    """
    try:
        from rapidocr import RapidOCR

        # ONNX Runtime reads no thread-count environment variable (the sandbox's ORT_NUM_THREADS
        # is inert): left at -1 it starts one thread per host core. On a 16-core host that ran
        # into the parser container's --pids-limit, the child aborted ("Resource temporarily
        # unavailable") and every scan came back empty. Pin both pools on the session itself.
        engine = RapidOCR(
            params={
                "EngineConfig.onnxruntime.intra_op_num_threads": 1,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            }
        )
        # RapidOCR configures its own logger at INFO on construction and narrates every model
        # load; the sandbox parent logs the child's stderr, so quiet it AFTER building.
        import logging

        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
    except Exception:  # noqa: BLE001 - optional engine; caller falls back to tesseract
        return None
    return engine


def _ocr_rows(boxes: object, txts: object) -> str:
    """Reassemble RapidOCR's per-box detections into reading-order LINES.

    **Essential, not cosmetic.** RapidOCR emits one box per text *run*, so a lab row
    ("Haemoglobin | 14.2 g/dL | (13.0 - 17.0)") arrives as three separate detections in
    detection order. Everything downstream — ``extract_measurements`` / ``extract_labs``
    matching an analyte to a value, and the ``context`` line the reviewer is shown — assumes
    one physical row is one line, which tesseract gave us for free. Emitting the raw box order
    would break that association even though the characters are more accurate.

    Boxes whose vertical centres sit within ~0.6 of the median glyph height are one row;
    within a row, order by left edge.
    """
    if boxes is None or txts is None:
        return ""
    items: list[dict[str, float | str]] = []
    for box, txt in zip(boxes, txts, strict=False):  # type: ignore[call-overload]
        text = str(txt).strip()
        if not text:
            continue
        ys = [float(pt[1]) for pt in box]
        xs = [float(pt[0]) for pt in box]
        items.append({"y": sum(ys) / len(ys), "x": min(xs), "h": max(ys) - min(ys), "t": text})
    if not items:
        return ""
    heights = sorted(float(i["h"]) for i in items)
    tol = max(heights[len(heights) // 2] * 0.6, 1.0)
    items.sort(key=lambda i: float(i["y"]))
    rows: list[list[dict[str, float | str]]] = []
    current = [items[0]]
    for item in items[1:]:
        mean_y = sum(float(c["y"]) for c in current) / len(current)
        if abs(float(item["y"]) - mean_y) <= tol:
            current.append(item)
        else:
            rows.append(current)
            current = [item]
    rows.append(current)
    from parser_runner.contract import TEXT_MAX, TextSink

    sink = TextSink(TEXT_MAX + 4)  # One UTF-8 character of lookahead for the output sink.
    for index, row in enumerate(rows):
        if index:
            sink.write("\n")
        for column, cell in enumerate(sorted(row, key=lambda c: float(c["x"]))):
            if column:
                sink.write(" ")
            sink.write(str(cell["t"]))
            if sink.truncated:
                return sink.getvalue()
    return sink.getvalue()


def _ocr_one(image: object) -> str:
    """OCR one image (PIL image or raw bytes) — RapidOCR first, tesseract as fallback.

    RapidOCR is markedly more accurate on scans and phone photos (tesseract misreads
    "14.2 g/dL" as "14.2 9/dL" on a blurred printout), but degrading to tesseract keeps the
    old behaviour whenever the ONNX engine is missing or errors on a given page.
    """
    engine = _rapidocr_engine()
    if engine is not None:
        try:
            result = engine(image)  # type: ignore[operator]
            text = _ocr_rows(getattr(result, "boxes", None), getattr(result, "txts", None))
            if text.strip():
                return text
        except Exception:  # noqa: BLE001, S110 - fall through to tesseract below
            pass
    try:
        import pytesseract
        from PIL import Image

        img = Image.open(io.BytesIO(image)) if isinstance(image, bytes) else image
        return pytesseract.image_to_string(img) or ""
    except Exception:  # noqa: BLE001 - OCR optional; missing binary/lib degrades to ""
        return ""


def _ocr_image_bytes(data: bytes) -> str:
    """OCR a single image, best-effort; "" when no engine can read it."""
    return _ocr_one(data)


def has_text_layer(content_type: str, filename: str, data: bytes) -> bool:
    """True when the document carries its own extractable text (a digital PDF / text file).

    Used to decide whether a VISION model should look at the pages at all. A digital PDF's text
    layer is EXACT; a VLM transcription of the same page is a re-reading that can drift. So the
    vision tier is for documents that had to be OCR'd, never for ones that didn't. Mirrors the
    16-character threshold ``extract_text`` already uses to trigger its own OCR fallback.
    """
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    if ct.startswith("image/") or name.endswith(
        (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")
    ):
        return False
    if ct == "application/pdf" or name.endswith(".pdf"):
        try:
            from pdfminer.high_level import extract_text_to_fp

            from parser_runner.contract import TextSink

            sink = TextSink()
            extract_text_to_fp(io.BytesIO(data), sink, output_type="text", codec=None)
            return len(sink.getvalue().strip()) >= 16
        except Exception:  # noqa: BLE001 - unreadable PDF: treat as no text layer
            return False
    # Everything else (text/CSV/.eml/CDA) is text by construction.
    return True


def rasterize_pages(
    content_type: str,
    filename: str,
    data: bytes,
    max_pages: int = 8,
    max_dim: int = 1600,
    *,
    output_bytes: int = 16 * 1024**2,
) -> list[bytes]:
    """Render a document's pages to PNG bytes, for a downstream vision model.

    **This is a security boundary, not a convenience.** It runs in the parser sandbox child,
    where the untrusted upload is already being eaten by poppler/PIL. What leaves is a PNG WE
    re-encoded, so the model tier (the ai sidecar, or a burst worker on another host) never
    parses attacker-supplied bytes — it only ever sees our own rasters.

    Bounded on purpose: page count, longest edge, and therefore the pipe payload. Returns []
    for anything not renderable, which the caller treats as "no vision pass available".
    """
    from PIL import Image

    from parser_runner.contract import BinarySink, ParserCode, ParserFailure

    name = (filename or "").lower()
    ct = (content_type or "").lower()
    images: list[Image.Image] = []
    try:
        if ct == "application/pdf" or name.endswith(".pdf"):
            from pdf2image import convert_from_bytes

            images = convert_from_bytes(data, dpi=200, fmt="png", last_page=max_pages)[:max_pages]
        elif ct.startswith("image/") or name.endswith(
            (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")
        ):
            images = [Image.open(io.BytesIO(data))]
    except Exception:  # noqa: BLE001 - unrenderable input is an expected outcome
        return []

    out: list[bytes] = []
    for img in images:
        try:
            page = img.convert("RGB")
            longest = max(page.size)
            if longest > max_dim:
                scale = max_dim / longest
                page = page.resize((int(page.width * scale), int(page.height * scale)))
            buf = BinarySink(output_bytes - sum(map(len, out)))
            page.save(buf, format="PNG", optimize=True)
            out.append(buf.getvalue())
        except ParserFailure as exc:
            if exc.code != ParserCode.input_limit_exceeded:
                raise
            break  # The shared budget is spent: keep the pages that fitted.
        except Exception:  # noqa: BLE001, S112 - skip an unencodable page, keep the rest
            continue
    return out


def _strip_html(text: str) -> str:
    """Replace complete tag spans once; keep an unclosed trailing span verbatim."""
    admit_text(text, TEXT_MAX)
    out = []
    start = 0
    while start < len(text):
        opening = text.find("<", start)
        if opening < 0:
            out.append(text[start:])
            break
        closing = text.find(">", opening + 1)
        if closing < 0:
            out.append(text[start:])
            break
        if closing == opening + 1:  # old <[^>]+> does not match <>
            out.append(text[start : closing + 1])
            start = closing + 1
            continue
        out.append(text[start:opening])
        out.append(" ")
        start = closing + 1
    return "".join(out)


def _extract_cda(data: bytes) -> str:
    """Bounded XML target: narrative order without a tree or recursive text walk."""
    from app.services.parser_limits import BoundedXmlTarget, parse_xml
    from parser_runner.contract import TextSink

    class Narrative(BoundedXmlTarget):
        def __init__(self) -> None:
            super().__init__()
            self.valid = False
            self.sections: list[dict[str, str]] = []
            self.active_sections: list[tuple[int, dict[str, str]]] = []
            self.titles: list[str] = []
            self.capture: tuple[int, str, dict[str, str] | None] | None = None
            self.chunks: list[str] = []
            self.parts: list[str] = []
            self.used = 0

        def flush(self) -> None:
            part = "".join(self.chunks).strip()
            self.chunks.clear()
            if part:
                self.parts.append(part)

        def on_start(self, tag: str, attrs: dict[str, str]) -> None:
            if len(self.stack) == 1:
                self.valid = tag == "clinicaldocument"
            if not self.valid:
                return
            if self.capture is not None:
                self.flush()
                return
            if tag == "section":
                self.sections.append({})
                self.active_sections.append((len(self.stack), self.sections[-1]))
            parent = self.stack[-2].tag if len(self.stack) > 1 else None
            if (tag == "title" and len(self.stack) == 2) or (
                parent == "section" and tag in ("title", "text")
            ):
                self.capture = (
                    len(self.stack),
                    tag,
                    self.active_sections[-1][1] if parent == "section" else None,
                )
                self.parts = []

        def data(self, text: str) -> None:
            super().data(text)
            if self.capture is not None:
                self.used += len(text.encode("utf-8"))
                if self.used > TEXT_MAX:
                    limit()
                self.chunks.append(text)

        def on_end(self, tag: str, text: str) -> None:
            if self.capture is not None:
                self.flush()
                depth, field, section = self.capture
                if depth == len(self.stack):
                    value = " ".join(self.parts)
                    if section is None:
                        self.titles.append(value)
                    else:
                        section[field] = value
                    self.capture = None
                    self.parts = []
            if self.active_sections and self.active_sections[-1][0] == len(self.stack):
                self.active_sections.pop()

    target = Narrative()
    try:
        parse_xml(data, target)
    except ParserFailure:
        raise
    except Exception:  # noqa: BLE001 -- malformed CDA remains empty
        return ""
    sink = TextSink()
    blocks = iter(target.titles)
    for block in blocks:
        if block:
            sink.write(block)
            sink.write("\n\n")
    for section in target.sections:
        block = "\n".join(section[k] for k in ("title", "text") if section.get(k))
        if block:
            sink.write(block)
            sink.write("\n\n")
        if sink.truncated:
            limit()
    return sink.getvalue().strip()


def extract_with_coverage(
    content_type: str, filename: str, data: bytes
) -> tuple[str, dict[str, Any]]:
    """Parser provenance shared by isolated and explicitly in-process paths.

    Text on one page cannot verify adjacent image-only pages. OCR describes only
    the supplied image/page, never whether the original report was cropped.
    The sandbox coverage type imports only the standard library.
    """
    from dataclasses import asdict, replace

    from parser_runner.contract import ExtractionCoverage, TextSink

    name = (filename or "").lower()
    ct = (content_type or "").lower()
    coverage = ExtractionCoverage()
    sink = TextSink()
    if ct == "application/pdf" or name.endswith(".pdf"):
        text = ""
        try:
            from pdfminer.high_level import extract_pages, extract_text_to_fp
            from pdfminer.layout import LTContainer, LTImage, LTTextContainer

            extract_text_to_fp(io.BytesIO(data), sink, output_type="text", codec=None)
            text = sink.getvalue()
            total = read = 0
            has_images = False

            def contains_image(item: object) -> bool:
                return isinstance(item, LTImage) or (
                    isinstance(item, LTContainer) and any(contains_image(child) for child in item)
                )

            for page in extract_pages(io.BytesIO(data)):
                total += 1
                read += any(
                    isinstance(item, LTTextContainer) and item.get_text().strip() for item in page
                )
                has_images |= contains_image(page)
            if len(text.strip()) >= 16:
                coverage = ExtractionCoverage(
                    method="pdf_text",
                    pages_total=total,
                    pages_read=read,
                    completeness="complete"
                    if total and read == total and not has_images
                    else "unknown",
                )
                if sink.truncated:
                    coverage = replace(coverage, text_truncated=True, completeness="partial")
                return text, asdict(coverage)
            # Bound poppler itself, as in the existing text-only OCR path. Count
            # actual nonempty OCR outputs, not just pages sent to the engine.
            from pdf2image import convert_from_bytes

            images = convert_from_bytes(data, dpi=200, fmt="png", last_page=10)[:10]
            ocr_sink = TextSink()
            read_pages = 0
            for image in images:
                page_text = _ocr_one(image)
                read_pages += bool(page_text.strip())
                if ocr_sink.retained_bytes:
                    ocr_sink.write("\n")
                ocr_sink.write(page_text)
                if ocr_sink.truncated:
                    break
            ocr_text = ocr_sink.getvalue()
            coverage = ExtractionCoverage(
                method="ocr",
                pages_total=total,
                pages_read=read_pages,
                text_truncated=ocr_sink.truncated,
                completeness="partial" if total > len(images) or ocr_sink.truncated else "unknown",
            )
            return ocr_text or text, asdict(coverage)
        except Exception:  # noqa: BLE001 - unreadable/unsupported input is expected
            if sink.truncated:
                coverage = replace(coverage, text_truncated=True, completeness="partial")
            return text, asdict(coverage)
    plain = (
        (ct.startswith("text/") or name.endswith((".txt", ".csv", ".md", ".log")))
        and ct != "text/xml"
        and not name.endswith(".xml")
    )
    if plain:
        text, was_truncated = _decode_plain_text(data)
    else:
        text, was_truncated = extract_text(content_type, filename, data), False
    if ct.startswith("image/") or name.endswith(
        (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")
    ):
        coverage = ExtractionCoverage(method="ocr")
    elif ct.startswith("text/") or name.endswith((".txt", ".csv", ".md", ".log")):
        # XML/CDA extraction selects narrative; it does not read the whole input.
        is_xml = ct == "text/xml" or name.endswith(".xml")
        coverage = ExtractionCoverage(
            method="text", completeness="complete" if text and not is_xml else "unknown"
        )
    sink.write(text)
    if sink.truncated or was_truncated:
        coverage = replace(coverage, text_truncated=True, completeness="partial")
    return sink.getvalue(), asdict(coverage)


def _decode_plain_text(data: bytes) -> tuple[str, bool]:
    import codecs

    from parser_runner.contract import TextSink

    sink = TextSink()
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    for offset in range(0, len(data), 4096):
        sink.write(decoder.decode(data[offset : offset + 4096], final=offset + 4096 >= len(data)))
        if sink.truncated:
            break
    return sink.getvalue(), sink.truncated


def extract_text(content_type: str, filename: str, data: bytes) -> str:
    """Best-effort plain text from a document. Returns "" when nothing readable."""
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    try:
        if (
            ct == "application/x-cdax"
            or ct in ("application/xml", "text/xml")
            or name.endswith((".cdax", ".xml"))
        ):
            return _extract_cda(data)
        if ct == "application/pdf" or name.endswith(".pdf"):
            return extract_with_coverage(content_type, filename, data)[0]
        image_exts = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")
        if ct.startswith("image/") or name.endswith(image_exts):
            return _ocr_image_bytes(data)
        if ct == "message/rfc822" or name.endswith(".eml"):
            # compat32 has no get_body and leaves quoted-printable bodies encoded.
            # Multipart/QP regressions are pinned in tests/test_extract.py.
            msg = email.message_from_bytes(data, policy=email.policy.default)
            from parser_runner.contract import TEXT_MAX, TextSink

            sink = TextSink(TEXT_MAX + 4)
            for h in ("From", "To", "Date", "Subject"):
                try:
                    value = msg.get(h)
                except Exception:  # noqa: BLE001 - a hostile header must not erase the body
                    value = None
                if value:
                    sink.write(f"{h}: ")
                    sink.write(str(value))
                    sink.write("\n")
            body = msg.get_body(preferencelist=("plain", "html"))
            if body is not None:
                payload = body.get_content()
                if isinstance(payload, str):
                    sink.write(_strip_html(payload))
            return sink.getvalue()
        if ct.startswith("text/") or name.endswith((".txt", ".csv", ".md", ".log")):
            return _decode_plain_text(data)[0]
    except ParserFailure:
        raise
    except Exception:  # noqa: BLE001 — extraction is best-effort; never raise to the caller
        return ""
    return ""


# Each pattern: (metric_type, unit, compiled regex). The regex captures value (and
# value2 for paired). Anchored to a keyword so stray numbers aren't grabbed.
_NUM = r"(\d{1,3}(?:\.\d{1,2})?)"
_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "blood_pressure",
        "mmHg",
        # \bbp\b so "bp" doesn't match inside "bpm" (which would read "bpm (27/05" as 27/05).
        re.compile(r"(?:blood pressure|\bbp\b)\D{0,12}(\d{2,3})\s*/\s*(\d{2,3})", re.I),
    ),
    ("weight", "kg", re.compile(rf"weight\D{{0,12}}{_NUM}\s*(?:kg|kilograms?)", re.I)),
    ("weight", "lb", re.compile(rf"weight\D{{0,12}}{_NUM}\s*(?:lb|lbs|pounds?)", re.I)),
    ("height", "cm", re.compile(rf"height\D{{0,12}}{_NUM}\s*cm", re.I)),
    # (?<![/\w])hr\b: no word char before (not inside a word) AND no "/" — otherwise the
    # per-hour unit of sleep-study indices ("CnAHI = 0.4/hr") reads as a 0.4 bpm pulse.
    (
        "heart_rate",
        "bpm",
        re.compile(rf"(?:heart rate|pulse|(?<![/\w])hr\b)\D{{0,12}}{_NUM}\s*(?:bpm)?", re.I),
    ),
    (
        "blood_glucose",
        "mmol/L",
        re.compile(rf"(?:glucose|hba1c|blood sugar)\D{{0,14}}{_NUM}\s*mmol", re.I),
    ),
    ("blood_glucose", "mg/dL", re.compile(rf"(?:glucose|blood sugar)\D{{0,14}}{_NUM}\s*mg", re.I)),
    ("temperature", "°C", re.compile(rf"temp(?:erature)?\D{{0,12}}{_NUM}\s*(?:°\s*)?c", re.I)),
    (
        "oxygen_saturation",
        "%",
        re.compile(rf"(?:spo2|oxygen saturation|o2 sat)\D{{0,12}}{_NUM}\s*%?", re.I),
    ),
    # Start once per word; a possessive non-digit suffix cannot rescan overlapping
    # "respirat" prefixes or consume the leading digits of an attached reading.
    (
        "respiratory_rate",
        "/min",
        re.compile(rf"\brespirat[^\W\d]*+\D{{0,12}}{_NUM}", re.I),
    ),
]


# Physiologically plausible bounds per (metric, unit) — anything outside is chart-axis /
# threshold / index junk, not a reading (a 3% SpO2 or 0.4 bpm pulse is never real data).
_PLAUSIBLE: dict[tuple[str, str], tuple[float, float]] = {
    ("blood_pressure", "mmHg"): (40, 260),  # systolic; diastolic checked via _BP_DIASTOLIC
    ("weight", "kg"): (1, 500),
    ("weight", "lb"): (2, 1100),
    ("height", "cm"): (30, 250),
    ("heart_rate", "bpm"): (20, 250),
    ("blood_glucose", "mmol/L"): (0.5, 50),
    ("blood_glucose", "mg/dL"): (10, 900),
    ("temperature", "°C"): (30, 45),
    ("oxygen_saturation", "%"): (50, 100),
    ("respiratory_rate", "/min"): (4, 60),
}
_BP_DIASTOLIC = (20, 200)

# A comparator between keyword and value means the line states a THRESHOLD or a
# time-in-band ("SpO2 > 3% ODI", "SpO2 Time < 90%", "% SpO2 below 60%"), not a reading.
_COMPARATOR_RE = re.compile(r"[<>≤≥]|\b(below|above|under|over|less than|greater than)\b", re.I)

# The value is a per-hour index ("desaturations = 1.8/hr"), not a measurement.
_PER_HOUR_RE = re.compile(r"^\s*/\s*h(?:r|our)?s?\b", re.I)

# Summary statistics — real data, but NOT a point-in-time reading. Flagged (not dropped)
# so the reviewer sees "mean" and the row defaults to excluded.
_AGGREGATE_RE = re.compile(
    r"\b(mean|average|avg|median|nadir|baseline|min(?:imum)?|max(?:imum)?|lowest|highest|peak)\b",
    re.I,
)
_AGGREGATE_CANON = {
    "average": "mean",
    "avg": "mean",
    "minimum": "min",
    "lowest": "min",
    "nadir": "min",
    "maximum": "max",
    "highest": "max",
    "peak": "max",
}


def _extract_measurements(index: SourceContextIndex, day_first: bool = True) -> list[Candidate]:
    """Heuristic candidate measurements from text. De-duplicated by (metric, value, time).
    `day_first` is the user's date-format preference for parsing ambiguous dates."""
    text = index.text
    out: list[Candidate] = []
    seen: set[tuple[str, float, float | None, str | None]] = set()
    for metric, unit, pattern in _PATTERNS:
        cursor = 0
        for m in pattern.finditer(text):
            try:
                value = float(m.group(1))
                value2 = float(m.group(2)) if metric == "blood_pressure" else None
            except (ValueError, IndexError):
                continue
            snippet = re.sub(r"\s+", " ", m.group(0)).strip()
            # Thresholds/time-in-band ("SpO2 > 3%", "Time < 90%") are definitions, not data.
            if _COMPARATOR_RE.search(snippet):
                continue
            # "1.8/hr" after the value = a per-hour index (AHI/ODI/…), never a reading.
            if _PER_HOUR_RE.match(text[m.end(1) : m.end(1) + 10]):
                continue
            # Physiological plausibility — kills chart-axis and stray-number junk.
            lo, hi = _PLAUSIBLE.get((metric, unit), (float("-inf"), float("inf")))
            if not (lo <= value <= hi):
                continue
            if value2 is not None and not (_BP_DIASTOLIC[0] <= value2 <= _BP_DIASTOLIC[1]):
                continue
            # The full line the match sits on — context for the reviewer to verify it.
            while cursor + 1 < len(index.starts) and index.starts[cursor + 1] <= m.start():
                cursor += 1
            end_line = bisect_right(index.starts, m.end())
            line_end = index.starts[end_line] - 1 if end_line < len(index.starts) else len(text)
            context, measured_at, qualifier = index.context(
                index.starts[cursor], line_end, day_first
            )
            # Include the timestamp in the dedup key so the same value at different times
            # (e.g. 84 bpm at 10:46 and at 11:30) is kept as two distinct readings.
            key = (metric, value, value2, measured_at)
            if key in seen:
                continue
            if len(out) >= CANDIDATE_MAX:
                limit()
            seen.add(key)
            out.append(
                Candidate(
                    metric,
                    value,
                    value2,
                    unit,
                    snippet[:120],
                    context[:300],
                    measured_at,
                    qualifier,
                )
            )
    return out


# Common lab units — parsed from the report when present, else the catalog's canonical unit.
_LAB_UNIT_PATTERN = (
    r"%|mmol/mol|mmol/L|mmol/l|mg/dL|mg/dl|g/L|g/dL|g/l|U/L|IU/L|mIU/L|umol/L|µmol/L|μmol/L|nmol/L"
    r"|pmol/L|ng/mL|ng/dL|ug/L|µg/L|mg/L|fL|mL/min(?:/1\.73 ?m2)?|x?10\^\d+/?L?|x?10\d{1,2}/L"
    r"|mm/hr|ratio"
)
_LAB_UNIT_RE = re.compile(rf"({_LAB_UNIT_PATTERN})", re.I)

# The report's own markers, matched whole by `lab_marker`. "critical" is a marker with no
# direction: only the printed range can say which side.
_LAB_MARKERS = {
    **dict.fromkeys(("h", "hi", "high", "↑"), "high"),
    **dict.fromkeys(("l", "lo", "low", "↓"), "low"),
    **dict.fromkeys(("hh", "↑↑"), "critical_high"),
    **dict.fromkeys(("ll", "↓↓"), "critical_low"),
    **dict.fromkeys(("abn", "abnormal"), "abnormal"),
}


# What a report's marker can say, as ResultFlag values: a marker never means "normal".
REPORT_FLAGS = ("low", "high", "critical_low", "critical_high", "abnormal")


def lab_marker(text: str) -> str | None:
    """A printed marker as a ResultFlag value, "critical" when it names no side, else None."""
    words = text.lower().split()
    sides = [w for w in words if w not in ("critical", "critically", "crit", "panic")]
    side = _LAB_MARKERS.get(" ".join(sides))
    if len(sides) == len(words):
        return side
    return f"critical_{side}" if side in ("high", "low") else "critical"


# One whole number: never part of "1,000", "5,4" or a longer decimal.
_LAB_NUM = r"(?<![\d.,])-?\d+(?:\.\d+)?(?![.,]?\d)"
# A marker letter counts only on its own; single letters only in capitals.
_LAB_LETTER_FLAG = r"(?-i:HH|LL|H|L)(?=$|[\s()\[\]*!,;<>≤≥])"
_LAB_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
_LAB_MONTH_FIRST = rf"{_LAB_MONTH}\s?\d{{1,2}}(?:st|nd|rd|th)?,?\s\d{{4}}\b"
_LAB_DATE = (
    r"(?:\b(?:\d{4}(?P<ysep>[/.\-])\d{1,2}(?P=ysep)\d{1,2}"
    r"|\d{1,4}(?P<sep>[/.\-])\d{1,2}(?P=sep)\d{2,4})"
    r"(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+\-]\d{2}:?\d{2})?)?\b"
    # The 42 of "42 Jan 12, 2025" is a result, not a day.
    rf"|\b(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?[\s\-]?(?!{_LAB_MONTH_FIRST}){_LAB_MONTH}"
    r",?[\s\-]?(?:\d{4}|\d{2})\b"
    rf"|\b{_LAB_MONTH_FIRST})"
)
# Not the start of "2.1 - 0.4 - 4.0" (a dash before the range) or of "42 - 5 Jun 2025".
_LAB_RANGE = (
    rf"(?P<low>{_LAB_NUM})\s*(?:[-–—]|to\b)\s*(?P<high>{_LAB_NUM})"
    rf"(?![-/]\d|\s*(?:[-–—]|to\b)\s*\d|[\s\-]?(?!{_LAB_MONTH_FIRST}){_LAB_MONTH},?[\s\-]?\d)"
)
_LAB_RANGE_START = rf"{_LAB_NUM}\s*(?:[-–—]\s*{_LAB_NUM}(?!-)|to\b)|[<>≤≥]"
_LAB_COMPARATOR = (
    r"(?:[<>]\s?=|=\s?[<>]|[<>≤≥＜＞]|\b(?:(?:less|greater|more) than(?: or equal to)?"
    r"|below|under|above|over|up to|at (?:most|least))\b)"
)
_LAB_BOUND = rf"(?P<comparator>{_LAB_COMPARATOR})\s*(?P<bound>{_LAB_NUM})(?![-/]\d)"
# Everything printed after the value, one token at a time. Order matters: a unit is taken
# before a marker, so the L of "10^9 L" is litres and never "low".
_LAB_TOKEN_RE = re.compile(
    rf"(?P<date>{_LAB_DATE}|\b\d{{1,2}}:\d{{2}}(?::\d{{2}})?(?:\s?[ap]m)?\b)"
    rf"|(?P<unit>(?:x\s?10[\s^*e]?\d{{1,2}}|10[\^*e]\d{{1,2}}"
    r"|x?\s?10\(\d{1,2}\))(?:\s?/?\s?(?:(?:[uµμ]|mc)?L|mm\^?[3³]|cu?mm))?(?![\w/])"
    rf"|(?:mL/min/1\.73\s?m(?:2|²|\^2)|{_LAB_UNIT_PATTERN})(?:(?![^\W\d]|/)|(?={_LAB_LETTER_FLAG}))|%"
    # "g%" is g/dL, and "6100 /uL" counts cells.
    r"|\bm?gm?s?%|/\s?(?:(?:[uµμ]|mc)L|mm\^?[3³]|cu?mm)(?![\w/])"
    r"|\bL/L(?![\w/])|(?!(?:h|l|hh|ll|hi|lo|high|low|n|abn\w*|crit\w*|panic|above|below|out|pos\w*|neg\w*)/)"
    r"[a-zµμ][\wµμ.^*]*(?:/[\wµμ.^*]+)+)"
    rf"|(?P<range>{_LAB_RANGE})|(?P<one_sided>{_LAB_BOUND})"
    rf"|(?P<comparison>{_LAB_COMPARATOR})|(?P<number>{_LAB_NUM}(?![^\s()\[\],;:]))"
    rf"|(?P<ignored>\bn/a\b|\b(?:reference|ref)\b\.?(?:\s?(?:range|interval|limits)\b)?"
    r"|\bnormal(?:\s(?:range|limits))?\b|\b(?:range|interval|flag)\b|(?-i:\bN\b)"
    r"|\b(?:serum|plasma|blood|venous|verified|results?|values?|biological|expected|(?:non-?)?fasting|random|final|secs?|seconds)\b"
    # "F" is a final result, unless it says whose range follows.
    rf"|(?-i:\bF\b)(?!\s?:?[\s(\[]*(?:{_LAB_RANGE_START}))"
    r"|\b(?:mon|tue|tues|wed|wednes|thu|thurs?|fri|sat|satur|sun)(?:day)?\b(?=[,.]?\s?\d)"
    r"|\b(?:adults?|ok|in range|within (?:(?:normal|reference) )?(?:range|limits|interval)"
    r"|jaffe|enzymatic"
    r"|calc(?:ulated)?|method|collected|ISE|HPLC|ELISA|E?CLIA|CMIA|immunoassay|photometr\w+"
    r"|colou?rimetr\w+|turbidimetr\w+|nephelometr\w+)\b"
    r"|[†‡§\s/()\[\],;:=\-–—.])"
    r"|(?P<flag>\b(?:(?:high|low|(?-i:[HL]))\s)?(?:critical(?:ly)?|crit|panic)\b"
    r"(?:\s(?:(?:high|low)\b|(?-i:[HL])\b))?"
    rf"|{_LAB_LETTER_FLAG}|↑+|↓+"
    r"|\b(?:high|low|hi|lo|abnormal|abn)\b)"
    r"|(?P<mark>(?-i:\bAA?\b)|[*!]+)"
    r"|(?P<word>[^\s()\[\]]+)",
    re.I,
)
# The 12 of "Vitamin B12 - 300" and the 4 of "Free T4 - 15.2" start no range.
_LAB_PRINTED_RE = re.compile(rf"{_LAB_DATE}|(?<![^\W\d]){_LAB_RANGE}|{_LAB_BOUND}", re.I)
# A standalone result value (space-/line-bounded so digits WITHIN a name — B12, T3, HbA1c —
# aren't read as the value). The trailing context may be whitespace/end/%/bracket **or a unit
# or marker run straight onto the digits** — OCR of a scan routinely drops the thin space in
# "72 nmol/L", and without that alternative the line matches no value at all and the analyte is
# silently DROPPED rather than mis-read. A missing reading is worse than a wrong one: nothing
# signals it.
_LAB_VALUE_RE = re.compile(
    rf"(?:^|\s)(?!10[*^]\d|10\(\d{{1,2}}\)\s?/)(-?\d+(?:\.\d+)?)"  # not the 10 of "10*9/L"
    rf"(?=$|[\s%(\[*<>≤≥↑↓]|(?:{_LAB_UNIT_PATTERN})|{_LAB_LETTER_FLAG})",
    re.I,
)


# A number that belongs to the analyte's name: "Vitamin D 25(OH)", "Glucose 2 (h)", "24H".
_LAB_NAME_NUMBER_RE = re.compile(
    r"\d+[\s(\[\-]*(?:OH|hydroxy\w*|hrs?|hours?)\b|(?:[123]|24)\s?(?-i:\(h\))", re.I
)
_LAB_TIMED = {
    "glucose_random": ("1", "2", "3"),
    "creatinine": ("24",),
}  # hours these tests are run over
_LAB_HOURS_RE = re.compile(r"(?:[123]|24|(?:8|10|12|14)(?=H))( ?)[Hh]\b")
# "high normal" is a normal result, whichever way round it is printed.
_LAB_NORMAL_SIDE_RE = re.compile(
    r"\b(?:high|low|hi|lo)[\s\-]+normal\b(?!\s(?:range|limits))|\bnormal[\s\-]+(?:high|low)\b"
    r"|(?-i:(?<![\w/])[HL]\s+N\b|\bN\s+[HL]\b)",
    re.I,
)
# A marker printed before the value: "Potassium ↑ 5.0". The star of "eGFR* 85" is a footnote.
_LAB_LEAD_MARKER_RE = re.compile(r"(?:[↑↓▲▼△▽⬆⬇!]|[\s(\[]\*+)[)\]]*$")
_LAB_SPACED_PAIR_RE = re.compile(
    rf"(?<=\s)({_LAB_NUM})(?=\s+(?:(?:[-–—]|to)\s+{_LAB_NUM}|{_LAB_MONTH},?\s\d))", re.I
)
_LAB_SPACED_UNIT_RE = re.compile(
    r"(?<![/\w])([a-zµμ]{1,5}) ?/ ?(?=(?:[duµμ]?L|mol|min|hr)\b)|(?<=min) ?/ ?(?=1\.73)",
    re.I,
)


_LAB_OTHER_UNIT_RE = re.compile(
    r"m?gm?s?%|[a-zµμ]{0,12}/(?:(?:[dcmuµμnpf]|mc)?L|m?mol|k?g|hr?|mm3|cu?mm|100mL|[HL]PF)", re.I
)
# A result printed as a limit. "below" and "up to" are how a range is worded, not a result.
_LAB_LIMITS = {
    **dict.fromkeys(("<", "＜", "less than"), "<"),
    **dict.fromkeys((">", "＞", "greater than", "more than"), ">"),
    **dict.fromkeys(("≤", "<=", "=<", "less than or equal to"), "≤"),
    **dict.fromkeys(("≥", ">=", "=>", "greater than or equal to", "more than or equal to"), "≥"),
}
# "HbA1c < 42 mmol/mol normal" explains a range and holds no result.
_LAB_GUIDE_RE = re.compile(
    r"\b(?:normal|ref|reference|range|interval|limits?|expected|target|goal|adults?)\b", re.I
)
# The report's own word that a result is usual.
_LAB_NORMAL_RE = re.compile(
    r"(?-i:\bN\b)|\b(?:normal|ok|(?:in|within) (?:\w+ )?(?:range|limits|interval))\b", re.I
)
# How a guide words its bands: "LDL > 4.9 mmol/L high". A result's marker is "H" or "HIGH".
_LAB_BAND_RE = re.compile(r"\b(?:[Hh]igh|[Ll]ow|[Cc]rit[a-z]*|[Pp]anic|[Aa]bn[a-z]*)\b")
# Whose range a line of its own holds: "Male: 13.5 - 17.5".
_LAB_WHOSE_RE = re.compile(r"\b(?:(?:fe)?males?|(?:wo)?m[ae]n|(?-i:[MF]))\b", re.I)
# One name for each unit with several, as `_lab_unit_key` compares them.
_LAB_UNIT_NAMES = {
    **dict.fromkeys(("k/ul", "thou/ul", "thousand/ul"), "10^9/l"),
    **dict.fromkeys(("m/ul", "mil/ul", "million/ul"), "10^12/l"),
    **dict.fromkeys(("uiu/ml", "mciu/ml", "mu/l"), "miu/l"),
    **dict.fromkeys(("iu/l", "unit/l", "units/l"), "u/l"),
    **dict.fromkeys(("mcg/l", "ng/ml"), "ug/l"),
    "mcg/g": "ug/g",
    "meq/l": "mmol/l",
    "mcmol/l": "umol/l",
    **dict.fromkeys(("mm/h", "mm/hour"), "mm/hr"),
    "ml/min/1.73": "ml/min/1.73m2",
}
# "5.4 % (36 mmol/mol)": the same result again in another unit.
_LAB_RESTATED_RE = re.compile(rf"\(\s?({_LAB_NUM})\s?((?:{_LAB_UNIT_PATTERN}))\s?\)", re.I)


def _lab_line(line: str) -> str:
    """A report line for the readers below: table pipes separate cells, a scan may space out
    "g / L", and "×10⁹/L" is "x10^9/L"."""
    text = re.sub(r"[\s|]+", " ", line).strip().replace("×", "x")
    text = re.sub(
        r"(?<=10)[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + unicodedata.normalize("NFKC", m[0]), text
    )
    text = _LAB_SPACED_UNIT_RE.sub(lambda m: f"{m[1] or ''}/", text)
    return re.sub(r"(?<=1\.73) ?m(?:²|\^2|2)", "m2", text)


@dataclass
class _LabTail:
    unit: str | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    report_flag: str | None = None  # as `lab_marker` reads it: "critical" can still lack a side
    unread: bool = False
    doubt: bool = False  # unread, and the line says something about the value
    strict: bool = False  # a one-sided limit that is itself outside: "< 41", not "≤ 41"
    edge: bool = False  # `report_flag` is that limit's: "41" against "< 41"


def _read_lab_tail(key: str, value: float, tail: str) -> _LabTail:
    """Read the unit, reference range and the report's own marker printed after a value.

    A wrong range or marker misleads someone about their health, so the range and the marker
    are read only from a tail that can mean one thing: at most one range, straight after the
    value, its unit or its marker, and a marker that agrees with it. Anything else is
    `unread`, with neither returned."""
    restated = _LAB_RESTATED_RE.search(tail)
    if restated:
        tail = f"{tail[: restated.start()]} {tail[restated.end() :]}"
    from app.services import lab_catalog

    tokens = [
        (str(m.lastgroup), m)  # the outermost group: the token's kind
        for m in _LAB_TOKEN_RE.finditer(tail)
        if m["ignored"] is None
    ]
    units = [m[0] for kind, m in tokens if kind == "unit"]
    unit = None
    unit_read = True
    if units:
        same, own = _lab_unit_key(units[0]), _lab_unit_key(lab_catalog.CATALOG[key]["unit"] or "")
        known = _LAB_UNIT_RE.fullmatch(units[0])
        if re.fullmatch(r"10\^\d+/l", same):
            unit = same.replace("l", "L")
        elif known and not re.match(r"x?\s?10", units[0], re.I):
            unit = known[0]
        # "pg/mL" and "cells/uL" are not the catalogue's unit under another name: keep them.
        elif same != own:
            unit_read = _LAB_OTHER_UNIT_RE.fullmatch(units[0]) is not None
            unit = units[0] if len(units[0]) <= 30 else None
    marked = any(kind == "mark" for kind, _ in tokens)
    tokens = [t for t in tokens if t[0] != "mark"]
    kinds = [kind for kind, _ in tokens]
    doubt = marked or "flag" in kinds or "word" in kinds
    unread = _LabTail(unit=unit, unread=True, doubt=doubt)

    ranges = [i for i, kind in enumerate(kinds) if kind in ("range", "one_sided")]
    if (
        not unit_read
        or len(ranges) > 1
        or "comparison" in kinds
        # "3,5-5,1" or "150,000": numbers we don't read, so not proof of a missing range.
        or any(kind == "word" and re.search(r"\d", m[0]) for kind, m in tokens)
    ):
        return unread

    low = high = None
    strict = False
    if ranges:
        at = ranges[0]
        if any(kind not in ("unit", "flag") for kind in kinds[:at]):
            return unread
        if len({_lab_unit_key(u) for u in units}) > 1:
            return unread
        m = tokens[at][1]
        if kinds[at] == "range":
            low, high = float(m["low"]), float(m["high"])
            # A dash printed before "0.4-4.0" is not a minus sign.
            if low >= high or low < 0:
                return unread
        else:
            comparator, bound = m["comparator"].lower(), float(m["bound"])
            strict = not re.search(r"=|equal|≤|≥|up to|at ", comparator)
            if re.search(r">|≥|＞|greater|more|above|over|least", comparator):
                low = bound
            else:
                high = bound
            # "3.0 below 3.5" can be a remark that the result is low, not the usual range.
            remark = comparator in ("below", "under", "above", "over")
            if remark and not _lab_flag_agrees(value, low, high, "abnormal"):
                return unread
        if restated:
            # The range has to be in the result's own unit, not in the restated one.
            other = float(restated[1])
            limit = (low if high is None else high) or 0
            if min(value, other, limit) <= 0:
                return unread
            if abs(math.log(limit / other)) < abs(math.log(limit / value)):
                return unread
    elif "number" in kinds:
        return unread  # another bare number: a range without its dash, or an earlier result

    # "<25 deficient" and "25-50 insufficient" are cut-offs, not what is usual: words after a
    # range need a marker that confirms it. Two capitals are the code of the lab that ran the
    # test, unless they can be a marker ("CH", "PL", "AB") or diabetes.
    words = [m[0] for kind, m in tokens[ranges[0] if ranges else len(tokens) :] if kind == "word"]
    explained = any(not re.fullmatch(r"(?!DM)[BD-GI-KM-OQ-Z]{2}", word) for word in words)

    markers = set()
    stray = critical = False
    for i, (kind, m) in enumerate(tokens):
        if kind != "flag":
            continue
        # Markers printed together ("HH CRITICAL") stand in one place.
        before = next((k for k in reversed(kinds[:i]) if k != "flag"), "unit")
        after = next((k for k in kinds[i + 1 :] if k != "flag"), "date")
        # "H Serum" after a range is still the marker; "high risk" is not.
        letter = ranges and re.fullmatch(r"(?:[HL]{1,2}|[↑↓]+)", m[0])
        if before in ("unit", "range", "one_sided", "date") and (
            letter
            or after in ("unit", "range", "one_sided", "date")
            or (ranges and after == "number")
        ):
            markers.add(lab_marker(m[0]))
        else:
            stray = True
            critical = critical or str(lab_marker(m[0])).startswith("critical")
    # Two markers that agree say what the stronger one says.
    for side in ("low", "high"):
        if f"critical_{side}" in markers:
            markers -= {side, "critical"}
    if len(markers) > 1 and ranges:  # "High/Abnormal" alone can be a column's heading
        markers.discard("abnormal")
    if len(markers) > 1 or (markers and stray) or critical or _LAB_NORMAL_SIDE_RE.search(tail):
        return unread
    flag = markers.pop() if markers else None

    if not ranges:
        # "elevated" or "out of range" says something about the value that we don't read, and
        # "2.5L" with nothing to check it against may be litres.
        litres = flag in ("low", "critical_low") and tail[:1] == "L"
        if (flag is None and (marked or stray or "word" in kinds)) or litres:
            return unread
        return _LabTail(unit, report_flag=flag)
    if flag is None:
        # A marker we couldn't read never stands beside a range that calls the value normal.
        outside = (low is not None and value < low) or (high is not None and value > high)
        # Words are no cut-off when the usual range puts the value on the same side: "3.5-5.1
        # Comment: repeat" beside 6.9. Two capitals can still be a marker that says more.
        plain = low is not None and high is not None and not (marked or stray)
        coded = any(re.fullmatch(r"[A-Z]{2}", word) for word in words)
        if explained and outside and plain and not coded:
            side = "low" if low is not None and value < low else "high"
            explained = _lab_usual_side(key, value, unit) != side
        if explained or ((marked or stray) and not outside):
            return unread
        # "41" against "< 41" is outside, but our bounds are inclusive and would call it normal:
        # the limit says which side it is on, as a marker would.
        if strict and value in (low, high):
            if _LAB_NORMAL_RE.search(tail):
                return unread
            side = "low" if value == low else "high"
            return _LabTail(unit, low, high, side, strict=True, edge=True)
    if not _lab_flag_agrees(value, low, high, flag):
        return unread
    return _LabTail(unit, low, high, flag, doubt=flag is None and (marked or stray), strict=strict)


def _read_lab_limit(
    text: str, printed: list[re.Match[str]]
) -> tuple[str, str, float, str, _LabTail] | None:
    """A result printed only as a limit, "CRP < 0.5 mg/L (<5)": the analyte's key and name, a
    number just past the limit for comparing, the limit as text, and what follows it.

    Such a line can also be a range without its result, or a guide ("LDL < 2.0 optimal"). It is
    read only when nothing but a unit, a marker or the range follows the limit."""
    from app.services import lab_catalog

    limits = [p for p in printed if p["low"] or p["comparator"]]
    if not limits or not limits[0]["comparator"]:
        return None
    first = limits[0]
    comparator = first["comparator"].lower()
    sign = _LAB_LIMITS.get(comparator) or _LAB_LIMITS.get(comparator.replace(" ", ""))
    name = text[: printed[0].start()].strip(" :\t-.–")
    key = lab_catalog.match_analyte(name)
    if sign is None or key is None:
        return None
    value = float(first["bound"])
    if sign in "<>":
        value = math.nextafter(value, -math.inf if sign == "<" else math.inf)
    after = text[first.end() :]
    tail = _read_lab_tail(key, value, after)
    alone = len(limits) == 1
    explained = any(m["word"] or m["number"] for m in _LAB_TOKEN_RE.finditer(after))
    if (tail.unread and (explained or (alone and not tail.doubt))) or (
        alone and _LAB_GUIDE_RE.search(text)
    ):
        return None
    if tail.unit is None:  # the catalogue's unit under another name
        printed_unit = next((m[0] for m in _LAB_TOKEN_RE.finditer(after) if m["unit"]), None)
        tail = replace(tail, unit=printed_unit)
    if tail.report_flag is None or tail.edge:
        # "<25 25-50 >50" and "<5.7 5.7-6.4" are bands that follow each other. In "TSH <0.4
        # 0.4-4.0" the second one is the usual range.
        joined = "low" if sign in "<≤" else "high"
        if len(limits) > 2:
            return None
        if not alone and limits[1][joined] == first["bound"]:
            middle = (float(limits[1]["low"]) + float(limits[1]["high"])) / 2
            if _lab_usual_side(key, middle, tail.unit):
                return None
        # A marker we couldn't read: nothing else will show that the result is outside.
        marked = tail.doubt or _LAB_LEAD_MARKER_RE.search(name)
        if tail.edge or marked or _lab_cut_off(key, tail):
            tail = _LabTail(tail.unit, unread=True, doubt=True)
    return key, name, value, f"{sign} {first['bound']}", tail


def _lab_wrapped(text: str, above: _LabTail) -> set[str] | None:
    """What a line that names no result holds for the result above it: a narrow column wraps, so
    its range or marker is printed underneath. None for a line about anything else."""
    text = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", _LAB_WHOSE_RE.sub(" ", text))
    kinds, sides = set(), set()
    for m in _LAB_TOKEN_RE.finditer(text):
        kind = str(m.lastgroup)
        if kind in ("word", "number") or (kind == "unit" and not _lab_is_unit(m[0])):
            return None
        if kind == "range":
            low, high = float(m["low"]), float(m["high"])
            if re.fullmatch(r"(?:19|20)\d\d\D+(?:19|20)\d\d", m[0]):
                return None  # "2024-2025" in a footer
            if (low, high) == (above.ref_low, above.ref_high):
                continue  # the same range again
        if kind == "flag":
            marker = str(lab_marker(m[0]))
            sides.add(marker.removeprefix("critical_"))
            if marker.startswith("critical"):
                kind = "critical"
        kinds.add("range" if kind in ("one_sided", "comparison") else kind)
    # "H = High, L = Low" explains the markers and is none.
    if {"low", "high"} <= sides or re.search(r"(?<![<>])\s?=(?!\s?[<>])", text):
        return None
    if above.edge and _LAB_NORMAL_RE.search(text):
        kinds.add("flag")
    return kinds & {"range", "flag", "critical"}


def _lab_is_unit(text: str) -> bool:
    """Whether what reads like a unit is one: "Chol/HDL" and "ratio" name another test."""
    return text.lower() != "ratio" and bool(
        re.match(r"[x\d%/]", text, re.I)
        or _LAB_UNIT_RE.fullmatch(text)
        or _LAB_OTHER_UNIT_RE.fullmatch(text)
    )


def _with_wrapped(tail: _LabTail, kinds: set[str]) -> _LabTail:
    """A result's tail once the line under it is known to hold a range or a marker. In a report
    read column by column that line can belong to another result, so it is never read as this
    one's: it only shows that the report prints more than we read."""
    marker = (tail.report_flag is None or tail.edge) and bool(kinds & {"flag", "critical"})
    if tail.ref_low is None and tail.ref_high is None:
        return replace(tail, unread=True, doubt=tail.doubt or marker)
    # A marker that says more than the one we read, or than the limit itself.
    critical = "critical" in kinds and not str(tail.report_flag).startswith("critical")
    if critical or (marker and tail.edge):
        return _LabTail(tail.unit, unread=True, doubt=True)
    # A second range or a marker only matters where the first range calls the value normal.
    return replace(tail, doubt=True)


def _lab_flag_agrees(value: float, low: float | None, high: float | None, flag: str | None) -> bool:
    """Whether a marker fits its range. On the edge, the marker is the report saying that its
    bounds are exclusive."""
    if flag in ("low", "critical_low"):
        return low is not None and value <= low
    if flag in ("high", "critical_high"):
        return high is not None and value >= high
    if flag in ("abnormal", "critical"):
        return (low is not None and value < low) or (high is not None and value > high)
    return True


def _lab_in_usual_unit(key: str, value: float, unit: str | None) -> float | None:
    from app.services import lab_catalog
    from app.services.lab_units import convert_lab_value

    usual = str(lab_catalog.CATALOG[key].get("unit") or "")
    if unit is None or _lab_unit_key(unit) == _lab_unit_key(usual):
        return value
    return convert_lab_value(key, value, unit, usual)


def _lab_usual_side(key: str, value: float, unit: str | None) -> str | None:
    """The side of the catalogue's range the value is on, None inside it or when unknown."""
    from app.services import lab_catalog

    low, high = (lab_catalog.CATALOG[key].get(k) for k in ("ref_low", "ref_high"))
    usual = _lab_in_usual_unit(key, value, unit)
    if usual is None:
        return None
    if low is not None and usual < low:
        return "low"
    return "high" if high is not None and usual > high else None


def _lab_cut_off(key: str, tail: _LabTail) -> bool:
    """Whether a one-sided limit is a cut-off for an abnormal result, not the usual range:
    "HbA1c >6.5", "Glucose >7.0", "Sodium <135". It is one when it sits at the other end of the
    catalogue's range."""
    from app.services import lab_catalog

    if (tail.ref_low is None) == (tail.ref_high is None):
        return False
    low, high = (lab_catalog.CATALOG[key].get(k) for k in ("ref_low", "ref_high"))
    if low is None or high is None:
        return (low is None) != (high is None) and (low is None) == (tail.ref_low is not None)
    printed = tail.ref_low if tail.ref_high is None else tail.ref_high
    bound = _lab_in_usual_unit(key, printed or 0, tail.unit)
    if bound is None:  # which end it is at can't be told
        return True
    middle = math.sqrt(low * high) if low > 0 else high / 2
    return bound > middle if tail.ref_high is None else bound < middle


def _lab_line_date(printed: list[re.Match[str]], day_first: bool) -> str | None:
    """The date printed on a lab line, never read out of a range such as "13.5-17.5"."""
    for m in printed:
        if m["low"] or m["comparator"]:
            continue
        text = m[0]
        if month := re.search(r"[a-z]{3,}", text, re.I):
            day, year = re.findall(r"\d+", text)
            text = f"{day} {month[0]} {year}"
        elif parts := re.match(r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})", text):
            text = f"{parts[1]}-{parts[2]:0>2}-{parts[3]:0>2}"
        if found := _find_datetime(text, day_first):
            return found
    return None


def _lab_unit_key(unit: str) -> str:
    """One spelling for the ways a report writes the same unit: "µmol/L" and "umol/L",
    "x10E3/uL" and "10^9/L"."""
    key = re.sub(r"\s", "", unit.lower().translate({0xB5: "u", 0x3BC: "u"}))
    key = re.sub(r"/?(?:mm\^?[3³]|cu?mm|mcl)$", "/ul", key).replace("²", "2").replace("^2", "2")
    key = re.sub(r"10\((\d+)\)", r"10^\1", key)
    key = re.sub(r"^x1000(?=/)", "10^3", key)
    if power := re.fullmatch(r"x?10[*^e]?([1-9]\d?)(?:/?(u?)l)?", key):
        # "x10^3" alone is a count in a microlitre, "x10^9" one in a litre.
        micro = power[2] or (power[2] is None and power[1] in ("3", "6"))
        return f"10^{int(power[1]) + (6 if micro else 0)}/l"
    return _LAB_UNIT_NAMES.get(key, key)


def _settle_lab(
    c: LabCandidate, value: float, lines: list[tuple[_LabTail, str, str | None, bool]]
) -> None:
    """Fill a candidate from every line that prints this result. A report can print it twice, in
    a summary and in its table: keep what any line says about it, and neither range nor marker
    when two lines disagree. A line with another date (its own, else the document's) is
    another visit's."""
    date = next((ln[2] for ln in lines if ln[2]), None)
    others = [ln[0] for ln in lines if ln[2] not in (None, date)]
    lines = [ln for ln in lines if ln[2] in (None, date)]
    tails = [ln[0] for ln in lines]
    units = list(dict.fromkeys(t.unit for t in tails if t.unit))
    ranges = {(t.ref_low, t.ref_high) for t in tails} - {(None, None)}
    flags = {t.report_flag for t in tails} - {None}
    if flags & {"critical_low", "critical_high"}:
        flags.discard("critical")
    low, high = next(iter(ranges), (None, None))
    flag = next(iter(flags), None)
    if units:
        c.unit = units[0]
    c.context = max(
        lines,
        key=lambda ln: (
            ln[0].ref_low is not None or ln[0].ref_high is not None,
            bool(ln[0].report_flag or ln[0].unread),
        ),
    )[1][:300]
    if (
        len(ranges) > 1
        or len(flags) > 1
        or len({_lab_unit_key(u) for u in units}) > 1
        or (ranges and not _lab_flag_agrees(value, low, high, flag))
        # One line marks the value in a way we couldn't read; the range would call it normal.
        or (
            ranges
            and flag is None
            and any(t.doubt for t in tails)
            # A limit is saved as text, so its range never shows that it is outside.
            and (c.value is None or not _lab_flag_agrees(value, low, high, "abnormal"))
        )
    ):
        c.range_unread = True
        return
    if flag == "critical":
        below, above = low is not None and value < low, high is not None and value > high
        flag = "critical_low" if below else "critical_high" if above else "abnormal"
    c.report_flag = flag
    if c.value is not None:
        c.ref_low, c.ref_high = low, high
    elif low is not None and high is not None:
        c.ref_text = f"{low:.10g} - {high:.10g}"
    elif ranges:
        sign = ("<" if low is None else ">") if any(t.strict for t in tails) else None
        sign = sign or ("≤" if low is None else "≥")
        c.ref_text = f"{sign} {high if low is None else low:.10g}"
    # Beside lines without a date of their own, a line dated differently can still be this result:
    # a report's date is not always the day the sample was taken. Its range isn't ours to use,
    # but it shows that the report prints one.
    elsewhere = not any(ln[3] for ln in lines) and any(
        t.unread or t.report_flag or t.ref_low or t.ref_high for t in others
    )
    # A "CRITICAL" whose side we don't know says more than "abnormal".
    unsided = "critical" in {t.report_flag for t in tails} and flag == "abnormal"
    c.range_unread = (
        unsided or not ranges and (any(t.unread for t in tails) or (not flag and elsewhere))
    )


def _extract_lab_results(
    index: SourceContextIndex,
    doc_date: _dt.date | None,
    day_first: bool = True,
    *,
    existing: int = 0,
) -> list[LabCandidate]:
    """Heuristic lab analytes from a report's text: one analyte per line
    (``<name> <value> <unit> (<ref range>)``), gated by the ``lab_catalog`` vocabulary so only
    recognised analytes become candidates. Best-effort + fully reviewer-editable, like
    ``extract_measurements``. Dedup by (analyte, value)."""
    from app.services import lab_catalog

    out: list[LabCandidate] = []
    seen: dict[
        tuple[str, float, str | None], list[tuple[_LabTail, str, str | None, bool]]
    ] = {}  # in the order of `out`; the number of a limit is the one that stands for it
    above: list[tuple[_LabTail, str, str | None, bool]] | None = None  # the line above's result

    def add(
        key: str,
        name: str,
        value: float,
        value_text: str | None,
        tail: _LabTail,
        line: str,
        printed: list[re.Match[str]],
    ) -> list[tuple[_LabTail, str, str | None, bool]]:
        # A lab panel's collected_on is a DATE — slice off any time so it satisfies the
        # date-only LabPanelCreate.collected_on (a datetime string would 422 on save).
        found_at = _lab_line_date(printed, day_first)
        collected = (found_at[:10] if found_at else None) or (
            doc_date.isoformat() if doc_date else None
        )
        printed_line = (tail, line, collected, bool(found_at))
        result = (key, value, value_text)
        repeated = seen.get(result)
        if repeated is not None:
            repeated.append(printed_line)
            return repeated
        if len(out) + existing >= CANDIDATE_MAX:
            limit()
        cat = lab_catalog.CATALOG.get(key, {})
        seen[result] = [printed_line]
        out.append(
            LabCandidate(
                analyte=key,
                analyte_label=str(cat.get("label") or name),
                value=value if value_text is None else None,
                value_text=value_text,
                # A limit shows its unit as part of the text: only one the line prints.
                unit=(cat.get("unit") or "") if value_text is None else "",
                label=name[:80],
                collected_on=collected,
            )
        )
        return seen[result]

    for raw in index.lines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        if len(line) > 200:
            above = None
            continue
        text = _lab_line(line)
        if above is not None:
            wrapped = _lab_wrapped(text, above[-1][0])
            if wrapped is not None:
                if wrapped:
                    under, printed_as, day, dated = above[-1]
                    above[-1] = (_with_wrapped(under, wrapped), f"{printed_as} {line}", day, dated)
                continue
            above = None
        # Dates, ranges and "< 41" bounds hold numbers that are never the result.
        printed = list(_LAB_PRINTED_RE.finditer(text))
        nums = [
            m
            for m in _LAB_VALUE_RE.finditer(text)
            if not any(p.start() <= m.start(1) < p.end() for p in printed)
        ]
        if not nums and (only_limit := _read_lab_limit(text, printed)):
            above = add(*only_limit, line, printed)
            continue
        unsure = False
        if not nums and (pair := _LAB_SPACED_PAIR_RE.search(text)):
            # "Sodium 142 - 140": more likely two results than a range with no result. The 20 of
            # "Ferritin 20 Mar 2025" can be one too.
            nums = [pair]
            printed = [p for p in printed if p.start() != pair.start(1)]
            unsure = True
        if not nums:
            continue
        first = nums[0].start(1)
        before = [p for p in printed if p.start() < first]
        # "CRP < 0.5 mg/L 12": the result is the limit, and 12 is an earlier one. Only a number
        # straight after the limit, with the line's unit, is the result: "< 5.0 5.4 mmol/L".
        if any(p["comparator"] for p in before):
            unit_after = _LAB_TOKEN_RE.match(text[nums[0].end(1) :].lstrip())
            if before[-1].end() != nums[0].start() or not (unit_after and unit_after["unit"]):
                continue
            unsure = True
        # The analyte name is the text before the FIRST standalone number.
        name = text[: min([first, *(p.start() for p in before)])].strip(" :\t-.–")
        key = lab_catalog.match_analyte(name)
        if key is None:
            continue
        # The VALUE is the first number after the name, and a name can hold a number itself
        # ("Vitamin D 25-OH 45 nmol/L", "Vitamin D 25 45 nmol/L", "Glucose 75 g 7.4 mmol/L").
        mval = nums[0]
        after = [_LAB_TOKEN_RE.match(text[m.end(1) :].lstrip()) for m in nums]
        for i, (mval, later) in enumerate(itertools.pairwise(nums)):
            word = after[i]
            adjacent = later.start() == mval.end()
            unit_later = any(t and t["unit"] for t in after[i + 1 :])
            hours = _LAB_HOURS_RE.match(text, mval.start(1))
            timed = bool(hours and not hours[1]) and mval[1] in _LAB_TIMED.get(key, ())
            if _LAB_NAME_NUMBER_RE.match(text, mval.start(1)) or (
                unit_later
                and (
                    timed
                    or (key == "vitamin_d" and mval[1] in ("2", "3", "25") and adjacent)
                    or (
                        word
                        and word["word"]
                        and not re.match(r"prev|prior|last|was", word[0], re.I)
                    )
                )
            ):
                mval = later
                continue
            between = hours and (hours[1] or hours.end() == later.start())
            if hours and (timed or (unit_later and between)):
                # "Glucose 2 H 7.4 mmol/L" is hours; "CRP 24 H 5 mg/L" could be a marker.
                mval, unsure = later, True
            elif adjacent:
                # Two bare numbers. The second is usually the previous result, but a whole number
                # before the one with the unit can be a footnote, a code or a year. Either way
                # the review asks the person to check.
                unsure = True
                direct = after[i + 1]
                # With no unit to show which it is, a range says it only for one digit or for a
                # number of the name: "Glucose 1 95 70-99". 142 before "140 135-145" is a result.
                small = len(mval[1]) == 1 or (key == "vitamin_d" and mval[1] == "25")
                shown = direct and (
                    direct["unit"] or (small and (direct["range"] or direct["one_sided"]))
                )
                if shown and "." not in mval[1]:
                    mval = later
            break
        value = float(mval.group(1))
        if not math.isfinite(value):
            continue
        tail = _read_lab_tail(key, value, text[mval.end(1) :])
        # A range printed before the value is a layout we don't read, and so is a marker, unless
        # the range shows on its own that the value is outside it.
        if (tail.report_flag is None or tail.edge) and _LAB_LEAD_MARKER_RE.search(name):
            if tail.edge or not _lab_flag_agrees(value, tail.ref_low, tail.ref_high, "abnormal"):
                tail = _LabTail(tail.unit, unread=True, doubt=True)
        if (
            unsure
            # A limit with the report's own side beside it is no cut-off.
            or (
                (tail.edge or tail.report_flag in (None, "abnormal", "critical"))
                and _lab_cut_off(key, tail)
            )
            or any((p["low"] or p["comparator"]) and p.start() < mval.start(1) for p in printed)
        ):
            doubt = tail.doubt or tail.report_flag is not None
            tail = _LabTail(tail.unit, unread=True, doubt=doubt)
        above = add(key, name, value, None, tail, line, printed)
    for candidate, ((_, value, _), printed_lines) in zip(out, seen.items(), strict=True):
        _settle_lab(candidate, value, printed_lines)
    # Beside a number for the same test, a limit is that test's guide, unless its line prints
    # what only a result has: a range, a marker or another visit's date. A range on the line
    # under it can be the guide's next band.
    numbers = {(c.analyte, c.collected_on) for c in out if c.value is not None}
    measured = {analyte for analyte, _ in numbers}
    return [
        c
        for c, printed_lines in zip(out, seen.values(), strict=True)
        if c.value is not None
        or c.analyte not in measured
        or c.ref_text
        or (c.report_flag and not _LAB_BAND_RE.search(c.context))
        or (c.range_unread and any(ln[0].doubt for ln in printed_lines))
        or (printed_lines[0][3] and (c.analyte, c.collected_on) not in numbers)
    ]


def guess_document_date(text: str, day_first: bool = True) -> _dt.date | None:
    return _guess_document_date(SourceContextIndex(text), day_first)


def extract_candidates(
    text: str, *, day_first: bool = True, _index: SourceContextIndex | None = None
) -> CandidateResult:
    index = _index or SourceContextIndex(text)
    measurements = _extract_measurements(index, day_first)
    document_date = _guess_document_date(index, day_first)
    labs = _extract_lab_results(index, document_date, day_first, existing=len(measurements))
    return CandidateResult(tuple(measurements), tuple(labs), document_date)


def extract_measurements(text: str, day_first: bool = True) -> list[Candidate]:
    return list(extract_candidates(text, day_first=day_first).measurements)


def extract_lab_results(text: str, day_first: bool = True) -> list[LabCandidate]:
    return list(extract_candidates(text, day_first=day_first).labs)
