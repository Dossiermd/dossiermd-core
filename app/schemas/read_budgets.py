"""Declared refusals for the read budgets.

Every refusal keeps the ``{"detail": {...}}`` shape, carries a fixed English message and
never echoes the request. Fixed messages live here so the handlers and the docs agree.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

CATALOGUE_BUSY_MESSAGE = "The catalogue is busy. Try again in 1 second."

RAW_READING_CAP = 100_000
RAW_WINDOW_TOO_LARGE_MESSAGE = (
    "Choose a shorter date range or use hourly or daily views to show this data."
)
IMPORT_DEDUP_WINDOW_TOO_LARGE_MESSAGE = (
    "This file spans too much existing history to check for duplicates. "
    "Split it into shorter date ranges and try again."
)
INVALID_HISTORY_CURSOR_MESSAGE = "This list changed. Reload it from the start."
HISTORY_PAGE_TOO_LARGE_MESSAGE = (
    "Choose fewer items per page. You can download the full record from Your data."
)
CLINICAL_HISTORY_TOO_LARGE_MESSAGE = (
    "There is too much lab history to calculate this estimate. "
    "Download the full record from Your data."
)


class CatalogueBusyDetail(BaseModel):
    code: Literal["catalogue_busy"]
    message: str


class CatalogueBusyOut(BaseModel):
    detail: CatalogueBusyDetail


class RawWindowTooLargeDetail(BaseModel):
    code: Literal["raw_window_too_large"]
    message: str
    max_readings: Literal[100000]


class RawWindowTooLargeOut(BaseModel):
    detail: RawWindowTooLargeDetail


class ImportDedupWindowTooLargeDetail(BaseModel):
    code: Literal["import_dedup_window_too_large"]
    message: str
    max_readings: Literal[100000]


class ImportDedupWindowTooLargeOut(BaseModel):
    detail: ImportDedupWindowTooLargeDetail


class HistoryReadErrorDetail(BaseModel):
    code: Literal["invalid_history_cursor", "history_page_too_large"]
    message: str


class HistoryReadErrorOut(BaseModel):
    detail: HistoryReadErrorDetail


class ClinicalHistoryTooLargeDetail(BaseModel):
    code: Literal["clinical_history_too_large"]
    message: str


class ClinicalHistoryTooLargeOut(BaseModel):
    detail: ClinicalHistoryTooLargeDetail


CATALOGUE_RESPONSES: dict[int | str, dict[str, Any]] = {
    503: {
        "model": CatalogueBusyOut,
        "description": (
            "The catalogue search took too long (catalogue_busy); retry after Retry-After. "
            "Successful answers carry X-Catalogue-Scope: suggestions (fewer than three "
            "characters: your own and curated items only) or full."
        ),
    }
}

RAW_READ_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": RawWindowTooLargeOut,
        "description": (
            "The window holds more than 100,000 readings (raw_window_too_large). Choose a "
            "shorter range or the hourly/daily views. Request validation errors also use 422."
        ),
    }
}

IMPORT_DEDUP_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": ImportDedupWindowTooLargeOut,
        "description": (
            "The file's date span covers more than 100,000 existing readings, too many to "
            "check for duplicates (import_dedup_window_too_large). Nothing was written. "
            "Request validation errors also use 422."
        ),
    }
}

HISTORY_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": (
            "One page, newest first. X-Next-Cursor is present only when there is an older "
            "page; send it back as cursor= with the same filters."
        ),
    },
    422: {
        "model": HistoryReadErrorOut,
        "description": (
            "The cursor is malformed or belongs to another list (invalid_history_cursor), or "
            "the page holds too much data (history_page_too_large; ask for fewer items). "
            "Request validation errors also use 422."
        ),
    },
}

CLINICAL_HISTORY_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": ClinicalHistoryTooLargeOut,
        "description": (
            "Too much lab history to calculate this estimate (clinical_history_too_large). "
            "Request validation errors also use 422."
        ),
    }
}
