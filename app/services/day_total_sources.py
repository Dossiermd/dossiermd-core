"""Which readings make up a day's total of a cumulative metric (steps, calories, …).

A phone and a cloud wearable both report the same walk, so adding every reading counts it
twice (ADR-0075). For one person, series, unit and day the total takes ONE automatic source:

1. a cloud connection that reported the day (several: the first label in alphabetical
   order, so the choice never changes between two reads);
2. else the phone's merged total (``health_app`` with no writer named);
3. else every other automatic reading, added up.

Readings a person entered themselves are always added on top. Nothing is deleted or hidden:
only day TOTALS leave readings out, so counts, latest values and lists still see them all.

TWIN: web/src/lib/dayTotals.ts (also the offline viewer) ↔ Android ui/DayTotals.kt ↔ iOS
UI/DayTotals.swift, all on tests/fixtures/day_total_sources_v1.json.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable
from typing import Any, Protocol

# The label each connector stamps as ``source_app``; pinned to ``oauth_health.PROVIDER_LABELS``.
CLOUD_LABELS = frozenset({"Dexcom", "Fitbit", "Oura", "Polar", "Strava", "Withings"})
TYPED_SOURCES = frozenset({"manual", "home_test", "voice", "assistant"})


class Sourced(Protocol):
    @property
    def source(self) -> Any: ...

    @property
    def source_app(self) -> str | None: ...


def _rank(reading: Sourced) -> tuple[int, str] | None:
    """The automatic source a reading belongs to, best first; None = entered by a person."""
    source = getattr(reading.source, "value", reading.source)
    if source in TYPED_SOURCES:
        return None
    if source == "device" and reading.source_app in CLOUD_LABELS:
        return 0, str(reading.source_app)
    if source == "health_app" and not reading.source_app:
        return 1, ""
    return 2, ""


def counted_in_day_total[T: Sourced](
    readings: Iterable[T], day_of: Callable[[T], Hashable]
) -> list[T]:
    """The readings that make up each day's total, in their given order.

    Pass one series' readings, only those with a usable value: a reading that cannot be
    converted must not win a day it adds nothing to. ``day_of`` names the day (and the unit,
    where one series holds several).
    """
    ranked = [(r, day_of(r), _rank(r)) for r in readings]
    best: dict[Hashable, tuple[int, str]] = {}
    for _, day, rank in ranked:
        if rank is not None and (day not in best or rank < best[day]):
            best[day] = rank
    return [r for r, day, rank in ranked if rank is None or rank == best[day]]
