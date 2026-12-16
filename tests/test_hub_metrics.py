"""Metric semantics twins used by the hub resolver."""

from __future__ import annotations

import pytest

from app.models.measurement import MetricType
from app.models.metric_range import MetricRange
from app.schemas.hubs import Band
from app.services.hubs.metrics import (
    band_verdict,
    effective_band,
    is_cumulative_metric,
    metric_label,
    metric_normal_range,
    modal_unit,
)

M = MetricType


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Calories burned", True),
        ("Active minutes", True),
        ("Water intake", True),
        ("Mood score", False),
        ("energy", False),
        ("Energy level", False),
        ("morning energy", False),
        ("Active energy", True),
        ("active_energy", True),
        ("total-energy", True),
        ("Basal energy", True),
        ("Resting energy", True),
        ("Energy burned", True),
        ("energy_expended", True),
    ],
)
def test_cumulative_custom_names(name, expected):
    # Same vectors as web/src/lib/schedule.test.ts "isCumulativeMetric".
    assert is_cumulative_metric(M.other, name) is expected


def test_cumulative_first_class_metrics():
    assert is_cumulative_metric(M.steps, None) is True
    assert is_cumulative_metric(M.calories_burned, None) is True
    assert is_cumulative_metric(M.active_calories, None) is True
    assert is_cumulative_metric(M.weight, None) is False


def test_normal_ranges_follow_the_unit():
    assert metric_normal_range(M.blood_glucose, "mmol/L") == (3.9, 7.8)
    assert metric_normal_range(M.blood_glucose, "mg/dL") == pytest.approx((70.27098, 140.54196))
    assert metric_normal_range(M.temperature, "°F") == pytest.approx((96.98, 98.96))
    assert metric_normal_range(M.hrv, "ms") is None


def test_effective_band_is_personal_only_and_converts_overrides():
    # No MetricRange -> no band: a range is the person's own choice (user-owned ranges).
    assert effective_band(M.blood_pressure, "mmHg", None) is None
    assert effective_band(M.blood_glucose, "mmol/L", None) is None
    o = MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=4.0, high=7.0)
    b = effective_band(M.blood_glucose, "mg/dL", o)
    assert b.low == pytest.approx(72.0728, abs=1e-3)
    assert b.high == pytest.approx(126.1274, abs=1e-3)
    bp = effective_band(
        M.blood_pressure,
        "mmHg",
        MetricRange(metric_type=M.blood_pressure, low=100, high=130, value2_low=60, value2_high=85),
    )
    assert (bp.low, bp.high, bp.low2, bp.high2) == (100, 130, 60, 85)
    assert effective_band(M.hrv, "ms", None) is None
    # An override of only one edge no longer borrows the built-in other edge.
    partial = effective_band(
        M.blood_pressure, "mmHg", MetricRange(metric_type=M.blood_pressure, high=130)
    )
    assert (partial.low, partial.high, partial.low2, partial.high2) == (None, 130, None, None)


def test_band_verdict_matches_bp_band_status():
    band = Band(low=90, high=120, low2=60, high2=80)
    assert band_verdict(118, 95, band, paired=True) == "high"
    assert band_verdict(120, 130, band, paired=True) == "high"
    assert band_verdict(85, 55, band, paired=True) == "low"
    assert band_verdict(110, 70, band, paired=True) == "normal"
    assert band_verdict(130, 50, band, paired=True) == "high"  # high wins a split
    # A pair needs BOTH bands for "within": a systolic-only band never says normal.
    assert band_verdict(110, 70, Band(low=90, high=120), paired=True) is None
    assert band_verdict(5.0, None, Band(low=3.9, high=7.8)) == "normal"
    # One edge is never "normal": only the outside direction is reported.
    assert band_verdict(5.0, None, Band(high=7.8)) is None
    assert band_verdict(9.0, None, Band(high=7.8)) == "high"
    assert band_verdict(3.0, None, Band(low=3.9)) == "low"
    assert band_verdict(5.0, None, None) is None
    assert band_verdict(110, None, band, paired=True) is None


def test_labels_and_modal_unit():
    assert metric_label(M.blood_glucose, None) == "Blood glucose"
    assert metric_label(M.other, "mood") == "mood"
    assert modal_unit(["kg", "kg", "lb", None]) == "kg"
    assert modal_unit([None, ""]) is None


@pytest.mark.parametrize("unit", [None, "", "  "])
def test_glucose_missing_unit_uses_canonical_band(unit):
    assert metric_normal_range(M.blood_glucose, unit) == (3.9, 7.8)


def test_glucose_unknown_unit_has_no_band():
    assert metric_normal_range(M.blood_glucose, "unrecognised") is None


def test_unsupported_override_is_not_a_reference_band():
    override = MetricRange(metric_type=M.blood_glucose, unit="cups", low=4, high=7)
    assert effective_band(M.blood_glucose, "mmol/L", override) is None
