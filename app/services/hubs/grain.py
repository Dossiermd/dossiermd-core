"""Grain routing for hub series — the Python member of the ``rollup`` twin set.

TWIN: web/src/lib/rollup.ts ↔ Android ui/Rollup.kt ↔ iOS UI/Rollup.swift. The constants
are pinned against the TypeScript literals by tests/test_hub_grain.py; change them there
first. (the resolver decides grain, so these must exist in Python.)
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.schemas.read_budgets import RAW_READING_CAP

RAW_MAX_DAYS = 14
HOUR_MAX_DAYS = 90
BUCKET_MAX_DAYS = 3660
RAW_ANALYTICS_DAYS = 30
RAW_TIR_DAYS = 90
RAW_ESCAPE_DAYS = 366
SPARSE_READINGS = 5
RAW_PROMOTE_MAX_READINGS = 1000


def grain_for_span(span_days: float) -> str:
    if span_days <= RAW_MAX_DAYS:
        return "raw"
    if span_days <= HOUR_MAX_DAYS:
        return "hour"
    return "day"


def can_render_buckets(coverage: dict[str, Any] | None) -> bool:
    return (
        coverage is not None
        and bool(coverage.get("complete"))
        and not bool(coverage.get("rebuilding"))
    )


def fallback_reason(
    coverage: dict[str, Any] | None, *, is_error: bool, mixed_units: bool
) -> str | None:
    if is_error:
        return "error"
    if mixed_units:
        return "mixed-units"
    if can_render_buckets(coverage):
        return None
    return "rebuilding" if coverage and coverage.get("rebuilding") else "not-built"


# A raw window holding more than RAW_READING_CAP candidate readings is refused by the
# reader (422 raw_window_too_large on GET /measurements). The chart is then drawn from buckets —
# hour within HOUR_MAX_DAYS, else day — and labelled with this fallback reason, never offered a
# "Show anyway" back into raw. TWIN: web rollup.ts `isRawWindowRefusal`/`grainAfterRawRefusal`/
# `rawRefusedNote` ↔ Android ui/Rollup.kt ↔ iOS UI/Rollup.swift.
RAW_REFUSED = "raw-too-large"


def raw_refused(candidates: int) -> bool:
    return candidates > RAW_READING_CAP


def grain_after_raw_refusal(span_days: float) -> str:
    return "hour" if span_days <= HOUR_MAX_DAYS else "day"


def should_promote_to_raw(counts: Iterable[int]) -> bool:
    n = sum(counts)
    return 0 < n <= RAW_PROMOTE_MAX_READINGS
