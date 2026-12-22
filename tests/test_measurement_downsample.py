"""Chart downsampling must never silently drop an extreme.

The old ``_lttb`` (Largest-Triangle-Three-Buckets) picked ONE point per bucket by
triangle area. That is a *visual* heuristic: it usually keeps peaks, but it offers no
guarantee, and every client charts with ``max_points=1000`` — so ~96% of a dense CGM
series was discarded by a rule that can drop the very spike the chart exists to show.

These tests pin the replacement contract: **every bucket's minimum and maximum survive**,
so no reading can be dropped in a way that changes what the chart says. That is the
property the product's accuracy claim rests on; a downsampler that fails these is a bug,
not a tuning choice.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

from app.models.measurement import MetricType
from app.services.measurement import MeasurementValue, _downsample_per_series

_T0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class _Point:
    """Minimal stand-in for the (Measurement | ChunkReading) the downsampler duck-types."""

    def __init__(self, i: int, *, custom: str | None = None) -> None:
        self.id = uuid.uuid4()
        self.member_id = "same-member"
        self.unit = "mmol/L"
        self.metric_type = MetricType.blood_glucose
        self.custom_metric = custom
        self.measured_at = _T0 + datetime.timedelta(minutes=5 * i)


def _series(values: list[float], *, custom: str | None = None):
    return [
        (
            _Point(i, custom=custom),
            MeasurementValue(
                value=v,
                value2=None,
                notes=None,
                canonical_value=v,
                canonical_unit="mmol/L",
                canonical_status="ready",
                canonical_version=1,
            ),
        )
        for i, v in enumerate(values)
    ]


def _values(points) -> list[float]:
    return [v.value for _, v in points]


def _lcg(n: int, *, seed: int) -> list[float]:
    """Deterministic pseudo-random series — no rng import, reproducible across machines."""
    out, x = [], seed
    for _ in range(n):
        x = (1103515245 * x + 12345) % 2147483648
        out.append(5.0 + (x % 10000) / 1000.0)
    return out


@pytest.mark.parametrize("seed", [1, 7, 42, 1234, 99991])
def test_global_extremes_always_survive(seed: int) -> None:
    """The whole series' min and max must appear in the output, for every input."""
    values = _lcg(4000, seed=seed)
    out = _downsample_per_series(_series(values), 100)
    kept = _values(out)
    assert max(values) in kept, f"seed {seed}: global maximum was dropped"
    assert min(values) in kept, f"seed {seed}: global minimum was dropped"


def test_isolated_spike_survives_aggressive_downsampling() -> None:
    """A single 5-minute excursion in a flat 3-day CGM trace must reach the chart —
    this is the clinical case the whole guarantee exists for."""
    values = [5.4] * 864
    values[300] = 21.7  # one hyperglycaemic spike
    values[700] = 2.1  # one hypo
    out = _downsample_per_series(_series(values), 20)
    kept = _values(out)
    assert 21.7 in kept
    assert 2.1 in kept


def test_every_bucket_extreme_survives() -> None:
    """Stronger than the global guarantee: no *local* excursion is dropped either.

    Ten evenly spaced spikes, one per bucket, must all survive — a downsampler that
    keeps only the single largest would pass the global test and still lie.
    """
    n, threshold = 2000, 40
    values = [7.0] * n
    spikes = {i * 200 + 37: 15.0 + i for i in range(10)}
    for idx, val in spikes.items():
        values[idx] = val
    kept = set(_values(_downsample_per_series(_series(values), threshold)))
    missing = sorted(v for v in spikes.values() if v not in kept)
    assert not missing, f"local excursions dropped: {missing}"


def test_respects_threshold_and_stays_time_ordered() -> None:
    out = _downsample_per_series(_series(_lcg(5000, seed=3)), 100)
    assert len(out) <= 100
    stamps = [p.measured_at for p, _ in out]
    assert stamps == sorted(stamps)
    assert len(stamps) == len(set(stamps)), "a reading was emitted twice"


def test_keeps_the_window_endpoints() -> None:
    """The chart must span the requested window, not start at the first bucket extreme."""
    values = _lcg(3000, seed=11)
    series = _series(values)
    out = _downsample_per_series(series, 50)
    assert out[0][0].measured_at == series[0][0].measured_at
    assert out[-1][0].measured_at == series[-1][0].measured_at


def test_short_series_is_returned_untouched() -> None:
    series = _series([1.0, 2.0, 3.0])
    assert _downsample_per_series(series, 100) == series


def test_each_metric_series_is_capped_independently() -> None:
    """A dense CGM series must not consume a sparse series' budget (and vice versa)."""
    dense = _series(_lcg(3000, seed=5), custom=None)
    sparse = _series([70.0, 71.0, 72.0], custom="resting_pulse")
    for p, _ in sparse:
        p.metric_type = MetricType.heart_rate
    out = _downsample_per_series(dense + sparse, 40)
    hr = [v.value for p, v in out if p.metric_type == MetricType.heart_rate]
    assert hr == [70.0, 71.0, 72.0], "the sparse series must survive intact"
    bg = [v for p, v in out if p.metric_type == MetricType.blood_glucose]
    assert len(bg) <= 40


def _bp_series(pairs: list[tuple[float, float | None]]):
    series = [
        (
            _Point(i),
            MeasurementValue(
                value=s,
                value2=d,
                notes=None,
                canonical_value=s,
                canonical_value2=d,
                canonical_unit="mmHg",
                canonical_status="ready",
                canonical_version=1,
            ),
        )
        for i, (s, d) in enumerate(pairs)
    ]
    for p, _ in series:
        p.metric_type = MetricType.blood_pressure
    return series


@pytest.mark.parametrize("threshold", [10, 11, 50, 1000])
def test_diastolic_extremes_survive_on_mid_range_systolics(threshold: int) -> None:
    """The highest and lowest diastolic of every bucket reach the chart, even when that
    reading's own systolic is unremarkable, and the point budget still holds."""
    n = 4000
    pairs = [(110.0 + (i % 21), 70.0 + (i % 11)) for i in range(n)]
    buckets = (threshold - 2) // 4
    spikes = set()
    for b in range(buckets):
        start = 1 + (b * (n - 2)) // buckets
        pairs[start + 1] = (120.0, 100.0 + b / 10)
        pairs[start + 2] = (120.0, 50.0 - b / 10)
        spikes |= {pairs[start + 1], pairs[start + 2]}
    out = _downsample_per_series(_bp_series(pairs), threshold)
    kept = {(v.value, v.value2) for _, v in out}
    assert spikes <= kept
    assert {min(pairs)[0], max(pairs)[0]} <= {s for s, _ in kept}
    assert len(out) <= threshold
    stamps = [p.measured_at for p, _ in out]
    assert stamps == sorted(set(stamps))


def test_a_reading_without_a_second_value_does_not_break_a_paired_series() -> None:
    pairs: list[tuple[float, float | None]] = [(120.0, None if i % 2 else 80.0) for i in range(500)]
    pairs[250] = (120.0, 111.0)
    out = _downsample_per_series(_bp_series(pairs), 10)
    assert 111.0 in [v.value2 for _, v in out]
    assert len(out) <= 10


def test_value2_stays_paired_with_its_own_reading() -> None:
    """Blood pressure: a decimated point must keep ITS OWN diastolic, never a neighbour's."""
    pairs = [(120.0 + (i % 17), 80.0 + (i % 17)) for i in range(1000)]
    series = [
        (
            _Point(i),
            MeasurementValue(
                value=s,
                value2=d,
                notes=None,
                canonical_value=s,
                canonical_value2=d,
                canonical_unit="mmHg",
                canonical_status="ready",
                canonical_version=1,
            ),
        )
        for i, (s, d) in enumerate(pairs)
    ]
    for p, _ in series:
        p.metric_type = MetricType.blood_pressure
    for _, v in _downsample_per_series(series, 50):
        assert v.value2 == v.value - 40.0, "systolic/diastolic were split across readings"
