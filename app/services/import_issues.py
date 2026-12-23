"""Pure, bounded import diagnostics. Never accept exceptions or source rows."""

import re
from dataclasses import dataclass
from typing import Literal
from unicodedata import category

ImportIssueCode = Literal[
    "not_number",
    "missing_value",
    "invalid_date",
    "invalid_bp",
    "unsupported_row",
    "unreadable_file",
]
IMPORT_ISSUE_COLUMNS = ("Value", "Blood pressure", "Date/time", "Metric")
IMPORT_ISSUE_CODES = (
    "not_number",
    "missing_value",
    "invalid_date",
    "invalid_bp",
    "unsupported_row",
    "unreadable_file",
)
MAX_IMPORT_ISSUES = 25
UNREADABLE_WARNING = "left out {} reading(s) from a time when stored readings can't be read"
_WARNING_TEMPLATES = (
    "only the first {} new readings will be imported ({} more are ready for a second import)",
    "{} reading(s) are already in this person's history",
    "refused {} implausible reading(s)",
    "only the first {} readings were imported",
    "skipped {} reading(s) already imported",
    UNREADABLE_WARNING,
)
_WARNING_PATTERNS = tuple(
    re.compile(re.escape(template).replace(r"\{\}", r"([1-9][0-9]{0,4})"))
    for template in _WARNING_TEMPLATES
)


def unreadable_warning(count: int) -> str:
    return UNREADABLE_WARNING.format(count)


@dataclass(frozen=True)
class ParsedImportIssue:
    row: int | None
    column: str | None
    code: ImportIssueCode
    value: str | None


def safe_import_value(value: str | None) -> str | None:
    if value is None:
        return None
    token: list[str] = []
    for char in value:
        if category(char).startswith("C"):
            continue
        if not (char.isascii() and (char.isalnum() or char in ".+-")):
            return None
        if len(token) < 80:
            token.append(char)
    return "".join(token) or None


def make_import_issue(
    *,
    row: int | None = None,
    column: str | None = None,
    code: ImportIssueCode,
    value: str | None = None,
) -> ParsedImportIssue:
    return ParsedImportIssue(
        row=None if code == "unreadable_file" else row,
        column=column if column in IMPORT_ISSUE_COLUMNS else None,
        code=code,
        value=safe_import_value(value) if code == "not_number" else None,
    )


def _message(row: int | None, code: ImportIssueCode, value: str | None) -> str:
    if code == "unreadable_file":
        return "We couldn't read this file. Check its format and try again."
    reason = {
        "not_number": f"'{value}' isn't a number." if value else "enter a number.",
        "missing_value": "a required value is missing.",
        "invalid_date": "the date could not be read.",
        "invalid_bp": "enter blood pressure as two numbers, such as 128/82.",
        "unsupported_row": "this row could not be read.",
    }[code]
    return f"Row {row}: {reason}" if row is not None else reason


def format_import_issue(issue: ParsedImportIssue) -> str:
    return _message(issue.row, issue.code, issue.value)


def append_import_issue(
    errors: list[str],
    issues: list[ParsedImportIssue] | None,
    *,
    row: int | None,
    column: str | None,
    code: ImportIssueCode,
    value: str | None = None,
) -> None:
    # Keep legacy row accounting after the structured collector is full.
    value = safe_import_value(value) if code == "not_number" else None
    row = None if code == "unreadable_file" else row
    errors.append(_message(row, code, value))
    if issues is not None and len(issues) < MAX_IMPORT_ISSUES:
        issues.append(
            ParsedImportIssue(row, column if column in IMPORT_ISSUE_COLUMNS else None, code, value)
        )


def safe_import_warning(message: str) -> str | None:
    if len(message) > 240:
        return None
    for fixed in (
        "stopped after 20000 readings (very large export)",
        "Additional input was not counted; split the file to import the rest.",
    ):
        if message == fixed:
            return fixed
    for template, pattern in zip(_WARNING_TEMPLATES, _WARNING_PATTERNS, strict=True):
        match = pattern.fullmatch(message)
        if match is not None:
            quantities = tuple(int(n) for n in match.groups())
            if all(n <= 20_000 for n in quantities):
                return template.format(*quantities)
    return None


def valid_import_issue_fields(value: dict[str, object]) -> bool:
    """Closed data validation shared by the runner and encrypted compatibility codec."""
    if set(value) != {"row", "column", "code", "value"}:
        return False
    row, column, code, token = (value[k] for k in ("row", "column", "code", "value"))
    return (
        (row is None or (type(row) is int and 1 <= row <= 2_147_483_647))
        and (column is None or (type(column) is str and column in IMPORT_ISSUE_COLUMNS))
        and type(code) is str
        and code in IMPORT_ISSUE_CODES
        and (
            token is None
            or (type(token) is str and len(token) <= 80 and safe_import_value(token) == token)
        )
        and (code not in ("invalid_date", "invalid_bp", "unreadable_file") or token is None)
        and (code != "unreadable_file" or row is None)
    )
