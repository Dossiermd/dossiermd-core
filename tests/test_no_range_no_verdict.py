"""Regression: no range-based verdict without a range the person set (user-owned ranges).

A reading is only ever compared with a range the person set or accepted. For EVERY metric that has a
general adult reference (``measurement_policy._GENERAL``) a series with no personal ``MetricRange``
must produce, in the complete summary:

* no within / above / below counts or shares, no target-band (time-in-range) partition;
* no ``latest_reading`` / ``window_mean`` verdict that is derived from a range;
* a ``No reference`` resolved range, with the product's proposal only in ``suggested_range``.

Deliberate exemptions, all fixed-limit safety/staging logic left in place as owner
decisions (tracked as an issue):

* blood-pressure staging: ``measurement_range_code`` (``stage_1_range`` / ``stage_2_range`` /
  ``elevated_range`` / ``normal_range`` for BP only) and ``bp_below_stage1``;
* ``measurement_urgency`` (glucose < 3.0 mmol/L, BP >= 180/120);
* the named glucose consensus bands (``consensus_distributions``, the legacy ``bands`` request);
* lab panic thresholds (``lab_catalog`` / ``auto_flag``) and the Android/iOS/web fixed-band UI
  signals - outside this server summary entirely.
"""

import datetime as dt
from uuid import UUID

import pytest

from app.models.measurement import MetricType as M
from app.models.metric_range import MetricRange
from app.services.measurement_policy import (
    _GENERAL,
    PolicyContext,
    classify_component,
    classify_range,
    resolve_measurement_policy,
)
from app.services.measurement_summary import (
    SummaryReading,
    SummarySeriesKey,
    reduce_measurement_summary,
)
from app.services.measurement_units import canonical_unit
from app.services.measurement_window import parse_measurement_window

T = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)
BP_STAGING_EXEMPT = {"stage_1_range", "stage_2_range", "elevated_range", "normal_range"}


def _readings(metric: M) -> list[SummaryReading]:
    low, high = _GENERAL[metric]
    span = high - low
    values = [low - span, low, (low + high) / 2, high, high + span, low - span / 2, high + span / 2]
    paired = metric == M.blood_pressure
    return [
        SummaryReading(
            UUID(int=i + 1),
            T + dt.timedelta(minutes=20 * i),
            v,
            (60 + 10 * (i % 4)) if paired else None,
        )
        for i, v in enumerate(values)
    ]


def _summary(metric: M, override=None, context=PolicyContext(), readings=None):
    unit = canonical_unit(metric)
    return reduce_measurement_summary(
        readings if readings is not None else _readings(metric),
        key=SummarySeriesKey(UUID(int=100), metric, None, unit),
        policy=resolve_measurement_policy(metric, unit, override, context, custom_metric=None),
        window=parse_measurement_window("2026-10-16", "2026-10-16", "UTC"),
        generated_at=dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
        complete=True,
    )


@pytest.mark.parametrize(
    "context", [PolicyContext(), PolicyContext(diabetes=True, hypertension=True)]
)
@pytest.mark.parametrize("metric", sorted(_GENERAL, key=lambda m: m.value))
def test_no_range_based_verdict_without_a_personal_range(metric, context):
    s = _summary(metric, context=context)
    assert s.n == 7
    assert s.resolved_range.label == "No reference"
    assert (s.resolved_range.low, s.resolved_range.high) == (None, None)
    assert set(s.resolved_range.sources.model_dump().values()) == {"none"}
    # The product's proposal rides along - and is applied to nothing.
    assert s.suggested_range is not None
    # No range-based share, count or time-in-range partition.
    assert s.counts is None and s.percentages is None
    assert s.primary_counts is None and s.primary_percentages is None
    assert s.bands == []
    if s.value2 is not None:
        assert s.value2.counts is None and s.value2.percentages is None
    # No verdict derived from a range (BP staging is the named, recorded exemption).
    for verdict in s.verdicts:
        assert verdict.basis in ("latest_reading", "window_mean", "window_trend")
        if verdict.basis == "window_trend":
            continue
        assert metric == M.blood_pressure and verdict.code in BP_STAGING_EXEMPT, verdict
    # The Python authority agrees: with no range there is nothing to classify against.
    for r in _readings(metric):
        assert classify_component(r.value, s.resolved_range, field="value") is None
        assert classify_range(r.value, r.value2, s.resolved_range) is None
        assert classify_range(r.value, r.value2, s.resolved_range, paired=True) is None


def _accepted(metric: M, **band) -> MetricRange:
    return MetricRange(metric_type=metric, unit=canonical_unit(metric), **band)


def _series(values, values2=None) -> list[SummaryReading]:
    return [
        SummaryReading(
            UUID(int=i + 1),
            T + dt.timedelta(minutes=20 * i),
            v,
            None if values2 is None else values2[i],
        )
        for i, v in enumerate(values)
    ]


def _no_share(s) -> None:
    """No count, share or range_share verdict; the suppression says why."""
    assert s.counts is None and s.percentages is None
    assert s.primary_counts is None and s.primary_percentages is None
    assert not any(v.code == "range_share" for v in s.verdicts)
    assert any(x.feature == "range_shares" and x.reason == "no_reference" for x in s.suppressed)


def test_one_edge_with_every_reading_outside_it_produces_no_range_share():
    """A high-only range with EVERY reading above it must not read 0% within / 100% above -
    the person never defined a 'within'. Counts, shares and the range_share verdict stay off."""
    values = [9.0, 9.5, 10.0, 10.5, 11.0, 12.0, 13.0]
    s = _summary(M.blood_glucose, _accepted(M.blood_glucose, high=7.8), readings=_series(values))
    assert s.n == 7
    _no_share(s)
    assert s.bands == []
    # The outside direction is still reported for the latest reading (one edge is enough there).
    assert {v.basis: v.code for v in s.verdicts if v.basis != "window_trend"} == {
        "latest_reading": "high_range",
        "window_mean": "high_range",
    }
    # Same for a low-only edge with every reading below it.
    s = _summary(
        M.blood_glucose,
        _accepted(M.blood_glucose, low=3.9),
        readings=_series([1.0, 1.5, 2.0, 2.5, 3.0, 3.5]),
    )
    _no_share(s)


def test_a_systolic_only_blood_pressure_range_with_every_reading_above_it_has_no_share():
    systolic = [150, 155, 160, 165, 170, 175]
    diastolic = [85, 90, 70, 75, 80, 95]
    s = _summary(
        M.blood_pressure,
        _accepted(M.blood_pressure, high=140),  # one systolic edge, no diastolic band
        readings=_series(systolic, diastolic),
    )
    assert s.n == 6
    _no_share(s)
    assert s.value2 is not None and s.value2.counts is None and s.value2.percentages is None
    # A complete systolic band but no diastolic band still has no PAIRED share.
    s = _summary(
        M.blood_pressure,
        _accepted(M.blood_pressure, low=90, high=140),
        readings=_series(systolic, diastolic),
    )
    assert s.counts is None and s.percentages is None
    assert not any(v.code == "range_share" for v in s.verdicts)


@pytest.mark.parametrize("metric", sorted(_GENERAL, key=lambda m: m.value))
def test_the_same_series_is_judged_once_the_person_accepts_a_range(metric):
    """The counterpart: accepting the suggestion switches every range output on."""
    suggestion = _summary(metric).suggested_range
    override = MetricRange(
        metric_type=metric,
        unit=suggestion.unit,
        low=suggestion.low,
        high=suggestion.high,
        value2_low=suggestion.value2_low,
        value2_high=suggestion.value2_high,
    )
    s = _summary(metric, override)
    assert s.resolved_range.label == "Personal target"
    assert s.counts is not None and s.counts.denominator > 0
    # _readings() = 2 below, 3 within, 2 above the range (BP: classification is pairwise, so
    # only the totals are pinned for it).
    assert s.counts.below + s.counts.within + s.counts.above == s.counts.denominator == 7
    if metric != M.blood_pressure:
        assert (s.counts.below, s.counts.within, s.counts.above) == (2, 3, 2)
    assert s.suggested_range is None  # nothing left to suggest


@pytest.mark.parametrize("metric", sorted(_GENERAL, key=lambda m: m.value))
def test_no_general_adult_reference_is_suggested_for_a_child(metric):
    policy = resolve_measurement_policy(
        metric, canonical_unit(metric), None, PolicyContext(), custom_metric=None, minor=True
    )
    assert policy.suggested_range is None
    assert policy.resolved_range.label == "No reference"
