"""Metric semantics the hub resolver needs server-side.

TWINS (keep identical): ``is_cumulative_metric`` ↔ web lib/schedule.ts ``isCumulativeMetric``
(regex byte-identical; ``re.ASCII`` makes ``\\b`` behave like JavaScript's) ↔ Android/iOS
``isCumulativeMetric``; ``metric_normal_range``/``metric_normal_range2`` ↔
``metricNormalRange``/``metricNormalRange2``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from app.models.measurement import MetricType
from app.services.hubs.context import TileError
from app.services.measurement_policy import (
    is_cumulative_metric as is_cumulative_metric,
)
from app.services.measurement_policy import (
    metric_normal_range as metric_normal_range,
)
from app.services.measurement_policy import (
    metric_normal_range2 as metric_normal_range2,
)
from app.services.measurement_units import canonical_unit, normalise_unit


def metric_label(metric: MetricType, custom: str | None, *, field: str | None = None) -> str:
    label = (
        custom
        if metric == MetricType.other and custom
        else metric.value.replace("_", " ").capitalize()
    )
    return f"{label} (diastolic)" if field == "value2" else label


def require_single_unit(metric: MetricType, units: Iterable[str | None]) -> None:
    """Raw aggregates must reject incompatible scales just as rollup aggregates do.

    Missing units mean the metric's canonical unit; recognized aliases are equivalent.
    """
    if len({normalise_unit(metric, u) or canonical_unit(metric) for u in units}) > 1:
        raise TileError("unavailable")


def modal_unit(units: Iterable[str | None]) -> str | None:
    counts = Counter(u for u in units if u)
    return counts.most_common(1)[0][0] if counts else None
