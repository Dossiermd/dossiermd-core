"""Metric semantics the hub resolver needs server-side.

TWINS (keep identical): ``is_cumulative_metric`` ↔ web lib/schedule.ts ``isCumulativeMetric``
(regex byte-identical; ``re.ASCII`` makes ``\\b`` behave like JavaScript's) ↔ Android/iOS
``isCumulativeMetric``; ``metric_normal_range``/``metric_normal_range2``/``effective_band`` ↔
``metricNormalRange``/``metricNormalRange2``/``effectiveRange``; ``band_verdict`` ↔
``bpBandStatus`` (a reading is high/low when EITHER value is out of its band, high winning).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from app.models.measurement import MetricType
from app.models.metric_range import MetricRange
from app.schemas.hubs import Band
from app.schemas.measurement_summary import RangeSourcesOut, RangeStatesOut, ResolvedRangeOut
from app.services.hubs.context import TileError
from app.services.measurement_policy import (
    PolicyContext,
    classify_range,
    component_reference_reason,
    resolve_measurement_policy,
)
from app.services.measurement_policy import (
    is_cumulative_metric as is_cumulative_metric,
)
from app.services.measurement_policy import (
    metric_normal_range as metric_normal_range,
)
from app.services.measurement_policy import (
    metric_normal_range2 as metric_normal_range2,
)
from app.services.measurement_units import canonical_unit, convert_metric_value, normalise_unit


def effective_band(
    metric: MetricType, unit: str | None, override: MetricRange | None
) -> Band | None:
    """Legacy hub projection; the complete policy retains component failure states."""
    resolved = resolve_measurement_policy(
        metric,
        unit,
        override,
        PolicyContext(),
        custom_metric=override.custom_metric if override is not None else None,
    ).resolved_range
    if (
        "unavailable" in resolved.states.model_dump().values()
        or component_reference_reason(resolved, field="value") == "reference_unavailable"
        or component_reference_reason(resolved, field="value2") == "reference_unavailable"
    ):
        return None
    values = {}
    for field, output in (
        ("low", "low"),
        ("high", "high"),
        ("target", "target"),
        ("value2_low", "low2"),
        ("value2_high", "high2"),
    ):
        value = getattr(resolved, field)
        converted = (
            convert_metric_value(metric, value, resolved.unit, unit).value
            if value is not None
            else None
        )
        if value is not None and converted is None:
            return None
        values[output] = converted
    return Band(**values) if any(v is not None for v in values.values()) else None


def band_verdict(
    value: float, value2: float | None, band: Band | None, *, paired: bool | None = None
) -> str | None:
    """Twin of ``classify_range``: ``paired=True`` for blood pressure (within needs BOTH pairs)."""
    if band is None:
        return None
    values = dict(
        low=band.low,
        high=band.high,
        target=band.target,
        value2_low=band.low2,
        value2_high=band.high2,
    )
    return classify_range(
        value,
        value2,
        ResolvedRangeOut(
            unit=None,
            **values,
            sources=RangeSourcesOut(),
            states=RangeStatesOut(
                **{k: "available" if v is not None else "absent" for k, v in values.items()}
            ),
            label="Personal target",  # a band reaching a verdict is the person's own
        ),
        paired=paired,
    )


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
