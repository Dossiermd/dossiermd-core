"""Pure return-path policy; never receives or grants authentication authority.

TWIN: web/src/lib/returnDestinations.ts ↔ Android ui/ReturnDestinations.kt
↔ iOS App/ReturnDestinations.swift. Vectors: tests/fixtures/return_destinations_v1.json.
"""

import re
from collections.abc import Callable
from datetime import date
from typing import Literal
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

from app.localization import ISO_COUNTRY_CODES

RETURN_ORIGIN = "https://return.invalid"
_ID = r"[A-Za-z0-9-]{1,128}"
_HUB = rf"(?:{_ID}|r%3A{_ID}%3A[0-9]+)"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\\]")
_OPTIONAL = set(
    "measurements journal assessments episodes screening treatments genetics newborn "
    "year-review sleep cycle intimacy pregnancy growth immunizations travel history labs nutrition "
    "nutrition/trends exercise exercise/strength exercise/cardio exercise/classes "
    "exercise/sport supplements medications allergies".split()
)
_FIXED = set(
    "people caregiver calendar reminders measurements/table reports hubs pedigree care-team "
    "insurance data-quality assistant integrations import-data your-data documents "
    "documents/extract inbox family-history connections notifications users sharing settings "
    "security developer plan audit support reports/print ai-assistants connect/authorize".split()
)
_REQUIRED = set(
    "people calendar emergency log condition documents collections inbox connections".split()
)
# useMemberRoute, plus the bounded Calendar/Reports query readers.
_MEMBER_QUERY = _OPTIONAL | {
    "measurements/table",
    "documents",
    "family-history",
    "calendar",
    "reports",
    "reports/print",
}


def _route(path: str) -> bool:
    key = path[1:]
    if path == "/" or key in _FIXED or key in _OPTIONAL:
        return True
    base, _, last = key.rpartition("/")
    return bool(
        ((base in _OPTIONAL or base in _REQUIRED) and re.fullmatch(_ID, last))
        or re.fullmatch(rf"hubs/{_HUB}(?:/print)?", key)
    )


def _permits_member(path: str) -> bool:
    key = path[1:]
    base, _, last = key.rpartition("/")
    return key in _MEMBER_QUERY or bool(
        (base in _OPTIONAL or base == "calendar") and re.fullmatch(_ID, last)
    )


def _hub_window(value: str) -> bool:
    if value in {"7d", "14d", "30d", "90d", "1y", "all"}:
        return True
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.\.[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    start, end = value.split("..")
    try:
        return date.fromisoformat(start) <= date.fromisoformat(end)
    except ValueError:
        return False


def safe_app_path(
    raw: object, *, origin: str, purpose: Literal["return", "region"] = "return"
) -> str:
    if (
        not isinstance(raw, str)
        or not raw
        # Match ECMAScript trim, which also treats a boundary BOM as whitespace.
        or raw.strip().strip("\ufeff") != raw
        or _CONTROL.search(raw)
        or not raw.startswith("/")
        or raw.startswith("//")
    ):
        return "/"
    try:
        if len(raw.encode("utf-8")) > 2048 or re.search(r"%(?![0-9A-Fa-f]{2})", raw):
            return "/"
        decoded = unquote(raw, encoding="utf-8", errors="strict")
        if _CONTROL.search(decoded):
            return "/"
        raw_path = re.split(r"[?#]", raw, maxsplit=1)[0]
        decoded_path = unquote(raw_path, errors="strict")
        if (
            re.search(r"%(?:2f|3f|23)", raw_path, re.IGNORECASE)
            or "%" in decoded_path
            or decoded_path.startswith("//")
            or any(part in {".", ".."} for part in decoded_path.split("/"))
        ):
            return "/"
        configured = urlsplit(origin)
        if (
            configured.scheme not in {"http", "https"}
            or not configured.hostname
            or configured.username is not None
            or configured.password is not None
            or configured.path not in {"", "/"}
            or configured.query
            or configured.fragment
        ):
            return "/"
        # A fixed base avoids dependence on forwarded Host or deployment credentials.
        parsed = urlsplit(urljoin(RETURN_ORIGIN, raw))
        if parsed.netloc != "return.invalid" or parsed.scheme != "https":
            return "/"
        path = re.sub(r"%3a", "%3A", raw_path, flags=re.IGNORECASE)
        if path in {"/dashboard", "/digest"}:
            path = "/"
        ceremony = purpose == "region" and path in {"/login", "/register"}
        if not ceremony and not _route(path):
            return "/"
        pairs = parse_qsl(parsed.query, keep_blank_values=True, errors="strict")
        query: dict[str, str] = {}

        def single(key: str) -> str | None:
            values = [value for name, value in pairs if name == key]
            return values[0] if len(values) == 1 else None

        if ceremony:
            validators: tuple[tuple[str, Callable[[str], bool]], ...] = (
                ("region", lambda v: v in {"eu", "us"}),
                ("plan", lambda v: v in {"personal", "family"}),
                ("ref", lambda v: bool(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", v))),
                ("country", lambda v: v in ISO_COUNTRY_CODES),
            )
            for key, valid in validators:
                value = single(key)
                if value is not None and valid(value):
                    query[key] = value
            next_path = single("next")
            if next_path is not None:
                query["next"] = safe_app_path(next_path, origin=origin)
        else:
            member = single("member")
            if _permits_member(path) and member is not None and re.fullmatch(_ID, member):
                query["member"] = member
            # A relative opened from family history keeps whose history it is.
            subject = single("historySubject")
            if (
                re.fullmatch(rf"/people/{_ID}", path)
                and subject is not None
                and re.fullmatch(_ID, subject)
            ):
                query["historySubject"] = subject
            metric = single("metric")
            if (
                re.fullmatch(r"/measurements(?:/[^/]+)?", path)
                and metric is not None
                and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", metric)
            ):
                query["metric"] = metric
            if re.fullmatch(r"/cycle(?:/[^/]+)?", path) and single("view") == "intimacy":
                query["view"] = "intimacy"
            # The AI-assistant consent page (2026-11-12): only its pending OAuth request handle.
            request = single("request")
            if (
                path == "/connect/authorize"
                and request is not None
                and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request)
            ):
                query["request"] = request
            window = single("window")
            if window is not None:
                if path in {"/reports", "/reports/print"}:
                    if re.fullmatch(r"[0-9]+", window) and 7 <= int(window) <= 365:
                        query["window"] = str(int(window))
                elif re.fullmatch(r"/hubs/[^/]+/print", path) and _hub_window(window):
                    query["window"] = window
        fragment = "#plan" if path == "/settings" and parsed.fragment == "plan" else ""
        result = path + ("?" + urlencode(query) if query else "") + fragment
        # TWIN: all four policies bound the canonical output as well as the input.
        if len(result.encode("utf-8")) > 2048:
            return "/"
        return (
            result if urlsplit(urljoin(RETURN_ORIGIN, result)).netloc == "return.invalid" else "/"
        )
    except (ValueError, UnicodeError):
        return "/"
