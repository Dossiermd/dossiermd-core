"""Metric semantics twins used by the hub resolver."""

from __future__ import annotations

import pytest

from app.models.measurement import MetricType
from app.services.hubs.metrics import (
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
