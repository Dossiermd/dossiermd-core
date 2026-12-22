"""The per-reading arithmetic gives exactly the answers of the plain formulas it stands for.

It runs for every reading on a page, so units are resolved once and reused. Each reference
below is the direct, one-value-at-a-time form; results must be equal bit for bit, refusals
included.
"""

from __future__ import annotations

import datetime as dt
import math
import random

import pytest

from app.models.measurement import MetricType
from app.services import measurement_units as mu
from app.services.measurement_policy import band_index, glucose_consensus_bands
from app.services.measurement_summary import TIR_MAX_GAP_SECONDS, integrate_bands

VALUES = [0, 1, -1, 0.1, 5.55, 36.6, 72.123456789, 180, 1e6, 1e308, -1e308]
NON_FINITE = [math.inf, -math.inf, math.nan]
PAIRS = [
    (metric, source, target)
    for metric, d in mu.MEASUREMENT_REGISTRY.items()
    for source in [*d.allowed_units, None, "bogus"]
    for target in [*d.allowed_units, "bogus"]
]


def _reference_convert(metric, value, source, target):
    scale_offset = mu.MEASUREMENT_REGISTRY[metric].scale_offset
    a = scale_offset.get(mu.normalise_unit(metric, source))
    c = scale_offset.get(mu.normalise_unit(metric, target))
    if a is None or c is None or not math.isfinite(value):
        return None
    converted = a.scale / c.scale * value + (a.offset - c.offset) / c.scale
    return converted if math.isfinite(converted) else None


def test_every_unit_pair_converts_exactly_as_the_plain_formula():
    values = [*VALUES, *NON_FINITE]
    for metric, source, target in PAIRS:
        expected = [_reference_convert(metric, v, source, target) for v in values]
        assert mu.convert_metric_values(metric, values, source, target) == expected
        assert [
            mu.convert_metric_value(metric, v, source, target).value for v in values
        ] == expected, (metric, source, target)


def _reference_prepare(metric, value, value2, unit):
    """(canonical, canonical2), or the refusal, checking each value on its own."""
    d = mu.MEASUREMENT_REGISTRY.get(metric)
    detail = {
        "metric_type": metric.value,
        "entered_unit": unit,
        "allowed_units": d.allowed_units if d else [],
    }
    if d is not None and mu.normalise_unit(metric, unit) not in d.scale_offset:
        return {**detail, "code": "measurement_unit_unsupported", "field": "unit"}
    for field, v in (("value", value), ("value2", value2)):
        if v is not None and not mu._within(metric, v, unit, field):
            low, high = mu._limits(metric, unit, field)
            code = "measurement_value_out_of_bounds"
            return {**detail, "code": code, "field": field, "min": low, "max": high}
    if d is None:
        return None, None
    return tuple(
        None if v is None else mu.to_canonical(metric, v, unit)[0] for v in (value, value2)
    )


def _prepare(metric, value, value2, unit):
    try:
        p = mu.prepare_measurement_value(metric, value, value2, unit)
    except mu.MeasurementRefusal as refused:
        return refused.detail
    assert (p.entered_value, p.entered_value2, p.entered_unit) == (value, value2, unit)
    return p.canonical_value, p.canonical_value2


@pytest.mark.parametrize("metric", list(MetricType))
def test_a_prepared_entry_and_its_refusals_match_the_separate_checks(metric):
    d = mu.MEASUREMENT_REGISTRY.get(metric)
    outcomes = set()
    for unit in [*(d.allowed_units if d else ["points"]), None, "bogus"]:
        edges = [e for f in ("value", "value2") for e in mu._limits(metric, unit, f) if e]
        near = [x for e in edges for x in (math.nextafter(e, -math.inf), e, e + 1e-9)]
        middle = [sum(mu._limits(metric, unit)) / 2] if edges else [1.0]
        for value in [*VALUES, *NON_FINITE, *near]:
            for pair in [(value, None), (value, middle[0]), (middle[0], value)]:
                got = _prepare(metric, *pair, unit)
                assert got == _reference_prepare(metric, *pair, unit), (pair, unit)
                outcomes.add(type(got))
    assert outcomes == {tuple, dict}


def test_an_old_custom_reading_without_a_value_stays_custom():
    prepared = mu.prepare_measurement_value(MetricType.other, None, None, "points")
    assert (prepared.canonical_status, prepared.canonical_value) == ("custom", None)
    with pytest.raises(mu.MeasurementRefusal):
        mu.prepare_measurement_value(MetricType.weight, None, math.inf, "kg")
    with pytest.raises(TypeError):
        mu.prepare_measurement_value(MetricType.weight, None, None, "kg")


def _reference_integrate(points, bands):
    counts, seconds = [0] * len(bands), [0.0] * len(bands)
    for _, value in points:
        counts[band_index(value, bands)] += 1
    ordered = sorted(points, key=lambda p: p[0])
    for (t0, v0), (t1, v1) in zip(ordered, ordered[1:], strict=False):
        gap = min((t1 - t0).total_seconds(), TIR_MAX_GAP_SECONDS)
        if gap <= 0:
            continue
        if v0 == v1:
            seconds[band_index(v0, bands)] += gap
            continue
        low, high = sorted((v0, v1))
        for i, band in enumerate(bands):
            overlap = min(math.inf if band.hi is None else band.hi, high) - max(
                -math.inf if band.lo is None else band.lo, low
            )
            if overlap > 0:
                seconds[i] += overlap / (high - low) * gap
    return list(zip(counts, seconds, strict=True))


@pytest.mark.parametrize("unit", ["mmol/L", "mg/dL"])
def test_time_in_each_band_matches_the_plain_overlap_formula(unit):
    rng = random.Random(7)  # noqa: S311 - fixed test data
    bands = glucose_consensus_bands(unit)
    edges = [e for b in bands for e in (b.lo, b.hi) if e is not None]
    top = max(edges) * 1.5
    for _ in range(40):
        at = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        points = []
        for _ in range(60):
            at += dt.timedelta(seconds=rng.choice([0, 60, 300, 900, 90_000]))
            points.append((at, rng.choice([rng.uniform(0, top), rng.choice(edges)])))
        rng.shuffle(points)
        result = [(b.count, b.seconds) for b in integrate_bands(points, bands)]
        assert result == _reference_integrate(points, bands)
