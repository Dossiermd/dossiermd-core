"""Independent complete-input policy oracle; fixtures are shared with the native and archive ports."""

import datetime as dt
import json
from pathlib import Path
from uuid import UUID

import pytest

from app.models.measurement import MetricType as M
from app.models.metric_range import MetricRange
from app.services.measurement_policy import (
    PolicyCondition,
    PolicyContext,
    band_index,
    glucose_consensus_bands,
    policy_context,
    resolve_measurement_policy,
)
from app.services.measurement_summary import (
    SummaryReading,
    SummarySeriesKey,
    integrate_bands,
    reduce_measurement_summary,
)
from app.services.measurement_window import parse_measurement_window

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "measurement_summary_policy_v1.json").read_text())
T = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)

# User-owned ranges: a reading is judged only against a range the person set or accepted. The
# vectors below that predate that
# rule keep their expectations by ACCEPTING the band the product used to apply silently, i.e. by
# storing it as the person's own MetricRange. ``ACCEPTED_DIABETIC_GLUCOSE`` is the former
# condition-based glucose band (3.9-10 mmol/L) as a personal range.
ACCEPTED_DIABETIC_GLUCOSE = MetricRange(
    metric_type=M.blood_glucose, unit="mmol/L", low=3.9, high=10.0
)


def accepted(metric, unit, context=PolicyContext()):
    """The person accepts the product's current suggestion for ``metric`` (stored as theirs)."""
    suggestion = resolve_measurement_policy(
        metric, unit, None, context, custom_metric=None
    ).suggested_range
    return MetricRange(
        metric_type=metric,
        unit=suggestion.unit,
        low=suggestion.low,
        high=suggestion.high,
        value2_low=suggestion.value2_low,
        value2_high=suggestion.value2_high,
    )


@pytest.mark.parametrize("vector", VECTORS["condition_context"]["cases"], ids=lambda v: v["id"])
def test_shared_condition_mentions_keep_glucose_shares_and_verdicts_correct(vector):
    inputs = VECTORS["condition_context"]
    context = policy_context(
        [
            PolicyCondition(
                record_type=vector.get("record_type", inputs["record_type"]),
                title=vector["title"],
                code_system=vector["code_system"],
                code=vector["code"],
                occurred_on=(
                    dt.date.fromisoformat(start)
                    if (start := vector.get("occurred_on", inputs["occurred_on"]))
                    else None
                ),
                ended_on=(
                    dt.date.fromisoformat(end)
                    if (end := vector.get("ended_on", inputs["ended_on"]))
                    else None
                ),
                **{
                    field: vector[field]
                    for field in ("clinical_status", "verification_status")
                    if field in vector
                },
            )
        ],
        as_of=dt.date.fromisoformat(inputs["as_of"]),
    )

    def reduce(override):
        return reduce_measurement_summary(
            [
                SummaryReading(
                    UUID(int=i + 1), dt.datetime.fromisoformat(r["at"]), r["value"], None
                )
                for i, r in enumerate(inputs["glucose_readings"])
            ],
            key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
            policy=resolve_measurement_policy(
                M.blood_glucose, "mmol/L", override, context, custom_metric=None
            ),
            window=parse_measurement_window("2026-10-16", "2026-10-16", "UTC"),
            generated_at=dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
            complete=True,
        )

    wire = json.loads((FIXTURES / "measurement_summary_contract_v1.json").read_text())
    source = vector["range_source"]

    # (1) Nothing accepted: the vector's range is only a SUGGESTION. No share, no verdict.
    suggested = reduce(None)
    assert suggested.model_dump(mode="json") == wire["condition_summaries"][source]
    assert suggested.complete and suggested.n == 5
    assert suggested.resolved_range.label == "No reference"
    assert [suggested.resolved_range.low, suggested.resolved_range.high] == [None, None]
    assert [suggested.suggested_range.low, suggested.suggested_range.high] == vector[
        "glucose_range"
    ]
    assert suggested.suggested_range.sources.high == source
    assert suggested.counts is None and suggested.percentages is None
    assert not [v for v in suggested.verdicts if v.basis in ("latest_reading", "window_mean")]

    # (2) The person accepts exactly that suggestion (it becomes their own MetricRange): every
    # share and verdict the vector pinned before user-owned ranges still holds.
    low, high = vector["glucose_range"]
    summary = reduce(MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=low, high=high))
    assert summary.model_dump(mode="json") == wire["accepted_condition_summaries"][source]
    assert summary.complete and summary.n == 5
    assert [summary.resolved_range.low, summary.resolved_range.high] == vector["glucose_range"]
    assert summary.resolved_range.sources.high == "personal"
    assert summary.counts.denominator == 5
    assert summary.counts.within == vector["within_count"]
    assert summary.percentages.denominator == 3600
    assert summary.percentages.denominator_unit == "seconds"
    assert summary.percentages.within == vector["within_percent"]
    assert [v.code for v in summary.verdicts if v.basis == "latest_reading"] == [
        vector["range_verdict"]
    ]
    assert [v.code for v in summary.verdicts if v.basis == "window_mean"] == [
        vector["range_verdict"]
    ]


@pytest.mark.parametrize("vector", VECTORS["consensus"])
def test_consensus_boundaries_are_literal_per_unit(vector):
    bands = glucose_consensus_bands(vector["unit"])
    assert [band_index(v, bands) for v in vector["values"]] == vector["indices"]
    assert [b.hi for b in bands[:-1]] == vector["edges"]
    for field in ("key", "lo_inclusive", "hi_inclusive"):
        assert [getattr(b, field) for b in bands] == vector["keys" if field == "key" else field]
    assert all(b.unit == vector["unit"] for b in bands)


@pytest.mark.parametrize(("unit", "value", "index"), [("mg/dL", 54, 1), ("mmol/L", 10, 2)])
def test_flat_boundary_and_long_gap_use_the_same_band(unit, value, index):
    bands = integrate_bands(
        [(T, value), (T + dt.timedelta(hours=6), value)], glucose_consensus_bands(unit)
    )
    assert [b.count for b in bands] == [2 if i == index else 0 for i in range(5)]
    assert [b.seconds for b in bands] == [1800 if i == index else 0 for i in range(5)]


def test_duplicate_instants_have_zero_gap_denominator():
    bands = integrate_bands([(T, 3.9), (T, 10)], glucose_consensus_bands("mmol/L"))
    assert sum(b.seconds for b in bands) == 0
    assert bands[2].count == 2


def test_boundary_segments_and_reversed_values_are_symmetric():
    bands = glucose_consensus_bands("mmol/L")
    for start, end in [(3.9, 10), (10, 3.9)]:
        result = integrate_bands([(T, start), (T + dt.timedelta(seconds=900), end)], bands)
        assert [b.seconds for b in result] == [0, 0, 900, 0, 0]
    forward = integrate_bands([(T, 2), (T + dt.timedelta(seconds=900), 15)], bands)
    backward = integrate_bands([(T, 15), (T + dt.timedelta(seconds=900), 2)], bands)
    assert [b.seconds for b in forward] == [b.seconds for b in backward]


def test_consensus_conversion_round_trip_has_no_tolerance():
    from app.models.measurement import MetricType as M
    from app.services.measurement_units import convert_metric_value

    bands = glucose_consensus_bands("mg/dL")
    native = convert_metric_value(M.blood_glucose, 54 / 18.0182, "mmol/L", "mg/dL").value
    assert native == 54
    assert band_index(native, bands) == 1
    assert band_index(53.999999999, bands) == 0


def test_complete_policy_summary_matches_the_independent_clinical_oracle():
    s = clinical_summary()
    assert (s.n, s.n_total, s.complete) == (5, 5, True)
    assert s.mean == pytest.approx(7.58)
    assert s.sd_population == pytest.approx(3.030775478322339)
    assert s.glucose_estimates.gmi_percent == pytest.approx(6.57694470752)
    assert s.glucose_estimates.cv_population_percent == pytest.approx(39.98384536045302)
    assert s.counts.within == 4 and s.counts.denominator == 5
    assert s.percentages.within == pytest.approx(75)
    assert s.percentages.denominator == 3600
    assert s.percentages.denominator_unit == "seconds"
    assert s.range_method == "time_weighted_linear_gap_capped_30m"
    assert s.resolved_range.low == 3.9 and s.resolved_range.high == 10
    assert s.glucose_estimates.observed_days == 1
    assert s.analytics_tier == "full"


def summary_for_test(
    metric,
    unit,
    custom_metric,
    rows,
    *,
    override=None,
    hist_bins=12,
    accept=False,
    context=PolicyContext(),
    minor=False,
):
    """``accept=True`` stores the product's suggestion as the person's own range first."""
    key = SummarySeriesKey(UUID(int=100), metric, custom_metric, unit)
    if accept and override is None:
        override = accepted(metric, unit, context)
    policy = resolve_measurement_policy(
        metric, unit, override, context, custom_metric=key.custom_metric
    )
    return reduce_measurement_summary(
        [SummaryReading(UUID(int=i + 1), at, v, v2) for i, (at, v, v2) in enumerate(rows)],
        key=key,
        policy=policy,
        window=parse_measurement_window("2026-10-03", "2026-10-16", "Asia/Kathmandu"),
        generated_at=dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
        complete=True,
        hist_bins=hist_bins,
        minor=minor,
    )


def test_a_minors_blood_pressure_is_never_staged_as_an_adults():
    t = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)
    rows = [(t + dt.timedelta(minutes=i), 132, 84) for i in range(5)]

    def codes(s):
        return {v.basis: v.code for v in s.verdicts}

    adult = summary_for_test(M.blood_pressure, "mmHg", None, rows)
    assert codes(adult)["window_mean"] == "stage_1_range"
    assert adult.bp_below_stage1.percentage == 0
    child = summary_for_test(M.blood_pressure, "mmHg", None, rows, minor=True)
    assert child.verdicts == [] and child.bp_below_stage1 is None
    assert (child.mean, child.value2.mean) == (132, 84)
    # Their own range still judges it, and a dangerously high reading is still urgent.
    own = summary_for_test(M.blood_pressure, "mmHg", None, rows, accept=True, minor=True)
    assert codes(own)["latest_reading"] == codes(own)["window_mean"] == "high_range"
    assert own.bp_below_stage1 is None
    high = summary_for_test(M.blood_pressure, "mmHg", None, [(t, 185, 84)], minor=True)
    assert high.urgency.trigger == "bp_very_high"


def test_bp_components_have_independent_shares_and_secondary_trend():
    t = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)
    pairs = [(130, 70), (110, 70), (85, 55), (118, 95), (110, 75), (110, None)]
    rows = [(t + dt.timedelta(minutes=i), v, v2) for i, (v, v2) in enumerate(pairs)]
    s = summary_for_test(M.blood_pressure, "mmHg", None, rows, accept=True)
    assert s.primary_counts.denominator == 6 and s.primary_counts.within == 4
    assert s.primary_percentages.within == pytest.approx(200 / 3)
    assert s.value2.counts.denominator == 5 and s.value2.counts.within == 3
    assert s.value2.percentages.within == 60
    assert s.value2.percentages.denominator == 5
    assert s.value2.percentages.denominator_unit == "readings"
    assert s.counts.denominator == 5 and s.counts.within == 2
    assert s.percentages.within == 40
    assert s.bp_below_stage1.numerator == 3 and s.bp_below_stage1.denominator == 5
    assert s.value2.trend.delta == 5
    assert (s.value2.trend.older_count, s.value2.trend.newer_count) == (2, 3)
    assert s.trend.delta == pytest.approx(13 / 3)
    assert (s.mean, s.value2.mean) == (110.5, 73)
    assert s.latest.value == 110 and s.latest.value2 is None
    assert s.latest.id == UUID(int=6)


def test_cumulative_distributions_and_weekdays_weight_account_days_once():
    # 18:30Z is 00:15 on the NEXT account date in Kathmandu.
    groups = [(4, [2, 3]), (5, [10]), (6, [20]), (7, [30]), (11, [1, 2, 3, 4, 5])]
    rows = [
        (dt.datetime(2026, 10, day, 18, 30 + i, tzinfo=dt.UTC), v, None)
        for day, values in groups
        for i, v in enumerate(values)
    ]
    override = MetricRange(
        metric_type=M.other, custom_metric="Water intake", unit="L", low=10, high=20
    )
    s = summary_for_test(M.other, "L", "Water intake", rows, override=override, hist_bins=5)
    d = s.daily_totals
    assert (s.n, s.analytics_count, s.analytics_tier) == (10, 5, "full")
    assert (d.basis, d.days_logged, d.total, d.mean) == ("daily_total", 5, 80, 16)
    assert (d.min, d.max, d.first, d.last, d.median, d.p25, d.p75) == (5, 30, 5, 15, 15, 10, 20)
    assert [(b.lo, b.hi, b.count) for b in d.histogram] == [
        (5, 10, 1),
        (10, 15, 1),
        (15, 20, 1),
        (20, 25, 1),
        (25, 30, 1),
    ]
    assert [(w.weekday, w.n, w.mean) for w in d.by_weekday] == [
        (0, 2, 10),
        (1, 1, 10),
        (2, 1, 20),
        (3, 1, 30),
    ]
    assert s.trend.basis == "daily_total" and s.trend.delta == pytest.approx(85 / 6)
    assert s.counts.basis == "daily_total" and s.counts.denominator == 5
    assert s.percentages.within == 60 and s.percentages.denominator_unit == "account_days"
    assert s.range_method == "per_account_day"
    assert s.histogram_basis == "per_reading" and sum(b.count for b in s.histogram) == 10
    mood = summary_for_test(M.other, "L", "Mood", rows, hist_bins=5)
    assert mood.daily_totals is None and mood.analytics_count == 10
    assert mood.trend.basis == "per_reading"


def test_unavailable_personal_low_blocks_dependent_outputs():
    t = dt.datetime(2026, 10, 16, 8, tzinfo=dt.UTC)
    override = MetricRange(metric_type=M.blood_glucose, unit="cups", low=4)
    rows = [(t + dt.timedelta(minutes=15 * i), 2 + i, None) for i in range(5)]
    s = summary_for_test(M.blood_glucose, "mmol/L", None, rows, override=override)
    # No other edge is borrowed from the general reference any more.
    assert s.resolved_range.states.low == "unavailable" and s.resolved_range.high is None
    assert s.counts is None and s.primary_counts is None
    assert s.percentages is None and s.primary_percentages is None and s.bands == []
    assert s.verdicts == []
    assert {x.feature for x in s.suppressed if x.reason == "reference_unavailable"} >= {
        "range_shares",
        "distributions",
        "verdicts",
    }
    # Descriptive and named-consensus distributions have no dependency on that edge.
    assert s.mean == 4 and sum(b.count for b in s.histogram) == 5
    assert set(s.consensus_distributions) == {"mmol/L", "mg/dL"}


def clinical_summary(
    *,
    excluded=0,
    complete=True,
    override=ACCEPTED_DIABETIC_GLUCOSE,
    legacy_bands=None,
    window=None,
    agp_slots=0,
):
    fixture = json.loads((FIXTURES / "clinical_correctness.json").read_text())
    readings = [
        SummaryReading(
            UUID(int=i + 1),
            dt.datetime.fromisoformat(r["measured_at"]),
            r["expected_canonical_value"],
            None,
        )
        for i, r in enumerate(fixture["readings"])
    ]
    readings += [
        SummaryReading(
            UUID(int=1000 + i), dt.datetime.fromisoformat("2026-10-16T10:00:30+01:00"), None, None
        )
        for i in range(excluded)
    ]
    return reduce_measurement_summary(
        readings,
        key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
        policy=resolve_measurement_policy(
            M.blood_glucose, "mmol/L", override, PolicyContext(diabetes=True), custom_metric=None
        ),
        window=window or parse_measurement_window("2026-10-03", "2026-10-16", "Europe/London"),
        generated_at=dt.datetime.fromisoformat(fixture["as_of"]),
        complete=complete,
        legacy_bands=legacy_bands,
        agp_slots=agp_slots,
    )


@pytest.mark.parametrize(("n", "tier"), [(0, "hidden"), (1, "hidden"), (4, "sparse"), (5, "full")])
def test_sparse_uses_included_count(n, tier):
    s = summary_for_test(
        M.blood_glucose,
        "mmol/L",
        None,
        [(T + dt.timedelta(minutes=i), 5.0, None) for i in range(n)]
        + [(T - dt.timedelta(minutes=1), None, None)],
        accept=True,
    )
    assert (s.n, s.n_total, s.analytics_count, s.analytics_tier) == (n, n + 1, n, tier)
    if n < 5:
        assert s.glucose_estimates is None and s.percentages is None and s.trend is None
        assert not s.histogram and not s.by_hour and not s.by_weekday and not s.bands
        assert not s.profile and not s.consensus_distributions
        assert not any(v.basis in ("window_range_share", "window_trend") for v in s.verdicts)
    if n in (1, 4):
        assert s.latest.value == 5
        assert any(v.basis == "latest_reading" and v.code == "normal_range" for v in s.verdicts)
        assert any(x.message == VECTORS["copy"]["sparse"] for x in s.suppressed)


def test_excluded_only_is_complete_but_has_no_statistics():
    s = summary_for_test(M.blood_glucose, "mmol/L", None, [(T, None, None)])
    assert s.complete and s.n == 0 and s.excluded_unconvertible == 1
    assert all(
        getattr(s, k) is None
        for k in (
            "mean",
            "min",
            "max",
            "first",
            "last",
            "start",
            "end",
            "latest",
            "counts",
            "percentages",
        )
    )
    assert not s.verdicts and s.unavailable_reason == "no_convertible_values"
    assert any(x.reason == "no_eligible_values" for x in s.suppressed)


def test_newest_excluded_does_not_relabel_an_older_reading_latest():
    s = clinical_summary(excluded=1)
    assert (s.n, s.n_total, s.last) == (5, 6, 12)
    assert s.latest is None and s.latest_observation_excluded
    assert s.end == dt.datetime.fromisoformat("2026-10-16T10:00:00+01:00")
    assert any(
        x.feature == "latest" and x.reason == "latest_unit_needs_review" for x in s.suppressed
    )
    assert all(v.basis != "latest_reading" for v in s.verdicts)
    assert s.percentages is not None


def test_zero_time_uses_reading_share():
    override = MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=3.9, high=10)
    s = summary_for_test(
        M.blood_glucose,
        "mmol/L",
        None,
        [(T, v, None) for v in (3.9, 5, 7, 10, 12)],
        override=override,
    )
    assert s.covered_seconds == 0 and s.range_method == "per_reading"
    assert (s.percentages.within, s.percentages.denominator, s.percentages.denominator_unit) == (
        80,
        5,
        "readings",
    )
    empty = summary_for_test(M.blood_glucose, "mmol/L", None, [])
    assert empty.percentages is None and empty.range_method == "unavailable"


def test_primary_target_is_not_the_consensus_table():
    from app.services.measurement_summary import BandRequest

    override = MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=5, high=7)
    s = clinical_summary(override=override, legacy_bands=BandRequest("mg/dL", (54, 70, 180, 250)))
    assert s.counts.within == 2 and s.percentages.within == 25
    assert s.percentages.denominator == 3600
    assert s.consensus_distributions["mmol/L"].percentages[2] == 75
    assert s.consensus_distributions["mmol/L"].label == "Consensus bands"
    assert s.bands[2].hi == 180 and s.bands[2].unit == "mg/dL"
    assert [b.count for b in s.bands] == [0, 0, 3, 2, 0]


def test_urgency_is_independent_of_sparsity_and_personal_target():
    from app.services.measurement_policy import measurement_urgency

    for metric, value, value2, expected in [
        (M.blood_glucose, 2.999, None, "glucose_very_low"),
        (M.blood_glucose, 3, None, None),
        (M.blood_pressure, 180, 80, "bp_very_high"),
        (M.blood_pressure, 120, 120, "bp_very_high"),
        (M.blood_pressure, 180, None, "bp_very_high"),
        (M.blood_pressure, None, 120, "bp_very_high"),
        (M.blood_pressure, 179.999, 119.999, None),
    ]:
        u = measurement_urgency(metric, value, value2, observation_id=UUID(int=1), observed_at=T)
        if expected is None:
            assert u is None
        else:
            assert (
                u.guidance_key,
                u.guidance_version,
                u.trigger,
                u.observed_at,
                u.observation_id,
            ) == ("urgent_result", 1, expected, T, UUID(int=1))
    s = summary_for_test(
        M.blood_glucose,
        "mmol/L",
        None,
        [(T, 2.999, None)],
        override=MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=2, high=20),
    )
    assert s.urgency.trigger == "glucose_very_low" and s.urgency.observed_at != s.generated_at
    assert s.analytics_tier == "hidden"


def test_bp_latest_is_one_pair_and_mean_has_its_own_basis():
    rows = [
        (T + dt.timedelta(minutes=i), a, b)
        for i, (a, b) in enumerate([(110, 70)] * 4 + [(145, None)])
    ]
    s = summary_for_test(M.blood_pressure, "mmHg", None, rows)
    assert (s.latest.value, s.latest.value2, s.value2.n, s.mean, s.value2.mean) == (
        145,
        None,
        4,
        117,
        70,
    )
    latest = next(v for v in s.verdicts if v.basis == "latest_reading")
    assert (latest.code, latest.severity, latest.value2) == ("stage_2_range", "warning", None)
    assert not any(v.basis == "window_mean" for v in s.verdicts)
    assert latest.observed_at == rows[-1][0]
    assert latest.window_end_exclusive == s.window_end_exclusive


def test_paired_share_denominators_and_high_wins():
    rows = [
        (T + dt.timedelta(minutes=i), a, b)
        for i, (a, b) in enumerate([(130, 50), (110, 70), (85, 55), (118, 95), (110, None)])
    ]
    s = summary_for_test(M.blood_pressure, "mmHg", None, rows, accept=True)
    assert (s.counts.below, s.counts.within, s.counts.above, s.counts.denominator) == (1, 1, 2, 4)
    assert (s.bp_below_stage1.numerator, s.bp_below_stage1.denominator) == (2, 4)
    assert s.percentages is None and s.value2.percentages is None and s.value2.trend is None
    assert s.value2.histogram == [] and s.value2.by_hour == [] and s.value2.by_weekday == []
    assert s.primary_percentages is not None
    unpaired = summary_for_test(M.blood_pressure, "mmHg", None, [(T, 110, None)] * 5, accept=True)
    assert unpaired.counts is None and unpaired.percentages is None
    assert unpaired.bp_below_stage1.denominator == 0 and unpaired.bp_below_stage1.percentage is None
    assert not any(
        v.code == "normal_range" and v.basis == "latest_reading" for v in unpaired.verdicts
    )


def test_bp_distribution_ignores_incomplete_pairs():
    # ↔ analytics.test.ts / TwinLogicTest.kt / TwinLogicTests.swift.
    rows = [(T + dt.timedelta(minutes=i), 110, 70) for i in range(100)]
    rows.append((T + dt.timedelta(minutes=100), 110, None))
    s = summary_for_test(M.blood_pressure, "mmHg", None, rows, accept=True)
    assert s.counts.denominator == 100 and s.counts.within == 100
    assert s.percentages.within == 100


@pytest.mark.parametrize("paired_count", [0, 1, 4, 5])
def test_bp_window_verdict_requires_five_of_each_component(paired_count):
    rows = [(T + dt.timedelta(minutes=i), 110, 95 if i < paired_count else None) for i in range(5)]
    s = summary_for_test(M.blood_pressure, "mmHg", None, rows)
    means = [v for v in s.verdicts if v.basis == "window_mean"]
    assert bool(means) == (paired_count == 5)
    if means:
        assert (means[0].code, means[0].value2) == ("stage_2_range", 95)


def test_cumulative_tier_counts_account_days():
    one = summary_for_test(
        M.steps, "steps", None, [(T + dt.timedelta(minutes=i), 10, None) for i in range(5)]
    )
    assert (one.n, one.analytics_count, one.analytics_tier, one.daily_totals.days_logged) == (
        5,
        1,
        "hidden",
        1,
    )
    assert one.trend is None and one.percentages is None
    assert not any(v.basis in ("window_range_share", "window_trend") for v in one.verdicts)
    five = summary_for_test(
        M.steps, "steps", None, [(T - dt.timedelta(days=2 * i), 10, None) for i in range(5)]
    )
    assert (five.analytics_count, five.analytics_tier, five.daily_totals.total) == (5, "full", 50)


def test_trend_uses_complete_chronological_halves():
    s = summary_for_test(
        M.other,
        "score",
        "Mood",
        [(T + dt.timedelta(minutes=i), i + 1, None) for i in reversed(range(5))],
    )
    assert (s.trend.delta, s.trend.older_count, s.trend.newer_count, s.trend.basis) == (
        2.5,
        2,
        3,
        "per_reading",
    )


@pytest.mark.parametrize(
    ("zone", "times", "slot"),
    [
        ("Asia/Kathmandu", ["2026-10-16T00:15:00Z"] * 5, 12),
        ("Europe/London", ["2026-10-25T00:30:00Z"] * 3 + ["2026-10-25T01:30:00Z"] * 2, 3),
    ],
)
def test_agp_retains_local_slots_and_omits_empty_slots(zone, times, slot):
    s = reduce_measurement_summary(
        [
            SummaryReading(UUID(int=i + 1), dt.datetime.fromisoformat(t), i + 4, None)
            for i, t in enumerate(times)
        ],
        key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
        policy=resolve_measurement_policy(
            M.blood_glucose, "mmol/L", None, PolicyContext(), custom_metric=None
        ),
        window=parse_measurement_window(None, None, zone),
        generated_at=T,
        complete=True,
        agp_slots=48,
    )
    assert len(s.profile) == 1 and s.profile[0].slot == slot and s.profile[0].n == 5


@pytest.mark.parametrize(
    ("zone", "times", "slot", "days"),
    [
        # Both 01:30s of the night the clocks go back are one day; the next night is a second.
        (
            "Europe/London",
            ["2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "2026-10-26T01:30:00Z"],
            3,
            2,
        ),
        # 18:30 UTC is 00:15 the next day in Kathmandu.
        ("Asia/Kathmandu", ["2026-10-15T18:30:00Z", "2026-10-16T18:30:00Z"], 0, 2),
        # Either side of midnight UTC, and one Kathmandu morning.
        ("Asia/Kathmandu", ["2026-10-15T23:50:00Z", "2026-10-16T00:05:00Z"], 11, 1),
    ],
)
def test_agp_counts_the_local_days_behind_each_slot(zone, times, slot, days):
    from zoneinfo import ZoneInfo

    from app.services.measurement_summary import _agp_profile

    points = [(dt.datetime.fromisoformat(t), 5.0) for t in times]
    [got] = _agp_profile(points, 48, ZoneInfo(zone))
    assert (got["slot"], got["n"], got["days_observed"]) == (slot, len(times), days)


def test_reducer_refuses_incomplete_or_unknown_policy():
    from app.services.measurement_policy import UnsupportedMeasurementPolicy
    from app.services.measurement_summary import MeasurementSummaryIncomplete

    with pytest.raises(MeasurementSummaryIncomplete):
        clinical_summary(complete=False)
    for field in ("policy_version", "canonical_version"):
        policy = resolve_measurement_policy(
            M.blood_glucose, "mmol/L", None, PolicyContext(), custom_metric=None
        )
        policy = policy.model_copy(update={field: 2})
        with pytest.raises(UnsupportedMeasurementPolicy):
            reduce_measurement_summary(
                [],
                key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
                policy=policy,
                window=parse_measurement_window(None, None, None),
                generated_at=T,
                complete=True,
            )


@pytest.mark.parametrize(
    ("edges", "affected"),
    [
        # The affected pair is inverted (reference_unavailable); the other pair is valid.
        ({"low": 130, "high": 120, "value2_low": 60, "value2_high": 80}, "value"),
        ({"low": 90, "high": 120, "value2_low": 90, "value2_high": 80}, "value2"),
    ],
)
def test_bp_unavailable_reference_only_suppresses_dependent_components(edges, affected):
    s = summary_for_test(
        M.blood_pressure,
        "mmHg",
        None,
        [(T + dt.timedelta(minutes=i), 110, 70) for i in range(5)],
        override=MetricRange(metric_type=M.blood_pressure, unit="mmHg", **edges),
    )
    assert s.counts is None and s.percentages is None
    if affected == "value":
        assert s.primary_counts is None and s.primary_percentages is None
        assert s.value2.counts.within == 5 and s.value2.percentages.within == 100
    else:
        assert s.value2.counts is None and s.value2.percentages is None
        assert s.primary_counts.within == 5 and s.primary_percentages.within == 100
    assert any(
        x.reason == "reference_unavailable" and x.component == "paired" for x in s.suppressed
    )


def test_one_sided_personal_range_has_no_within_share_or_normal_verdict():
    # With only a low edge a reading is "below" or no verdict, never within / normal.
    s = summary_for_test(
        M.other,
        "score",
        "Mood",
        [(T + dt.timedelta(minutes=i), v, None) for i, v in enumerate([1, 2, 3, 4, 5])],
        override=MetricRange(metric_type=M.other, unit="score", low=2),
    )
    assert s.resolved_range.states.high == "absent"
    assert s.counts is None and s.percentages is None and s.bands == []
    assert not any(v.code == "normal_range" for v in s.verdicts)
    assert any(
        x.feature == "range_shares" and x.reason == "no_reference" and x.component == "value"
        for x in s.suppressed
    )
    low_only = summary_for_test(
        M.other,
        "score",
        "Mood",
        [(T + dt.timedelta(minutes=i), 1, None) for i in range(5)],
        override=MetricRange(metric_type=M.other, unit="score", low=2),
    )
    assert [v.code for v in low_only.verdicts if v.basis == "latest_reading"] == ["low_range"]


def test_shared_constants_and_general_reference_vectors():
    from app.services import measurement_policy as policy

    assert policy.SPARSE_READINGS == VECTORS["sparse_readings"]
    assert policy.TIR_MAX_GAP_SECONDS == VECTORS["max_gap_seconds"]
    assert [
        policy.TIME_WEIGHTED_NOTE,
        policy.READING_SHARE_LABEL,
        policy.DAILY_SHARE_LABEL,
        policy.SPARSE_NOTE,
        policy.ESTIMATE_NOTE,
    ] == list(VECTORS["copy"].values())
    for v in VECTORS["general_references"]:
        actual = policy.metric_normal_range(M(v["metric"]), v["unit"])
        assert actual == (pytest.approx(v["range"], abs=1e-8) if v["range"] is not None else None)
    for v in VECTORS["custom_cumulative"]:
        assert policy.is_cumulative_metric(M.other, v["name"]) is v["expected"]


def test_complete_canonical_reader_projection_preserves_exclusions_and_window():
    from types import SimpleNamespace

    from app.services.measurement import MeasurementValue, measurement_computation

    fixture = json.loads((FIXTURES / "clinical_correctness.json").read_text())
    readings = []
    for i, r in enumerate(fixture["readings"]):
        row = SimpleNamespace(metric_type=M.blood_glucose, unit=r["unit"])
        numeric = measurement_computation(
            row,
            MeasurementValue(
                r["value"], None, None, r["expected_canonical_value"], None, "mmol/L", "ready", 1
            ),
        )
        readings.append(
            SummaryReading(
                UUID(int=i + 1),
                dt.datetime.fromisoformat(r["measured_at"]),
                numeric.value,
                numeric.value2,
            )
        )
    s = reduce_measurement_summary(
        readings,
        key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
        policy=resolve_measurement_policy(
            M.blood_glucose,
            "mmol/L",
            ACCEPTED_DIABETIC_GLUCOSE,
            PolicyContext(diabetes=True),
            custom_metric=None,
        ),
        window=parse_measurement_window("2026-10-03", "2026-10-16", "Europe/London"),
        generated_at=T,
        complete=True,
    )
    assert s.mean == 7.58 and s.percentages.within == 75
    assert s.window_start == dt.datetime(2026, 10, 2, 23, tzinfo=dt.UTC)
    assert s.window_end_exclusive == dt.datetime(2026, 10, 16, 23, tzinfo=dt.UTC)
    assert s.start == readings[0].at and s.end == readings[-1].at


@pytest.mark.parametrize(
    "edges", [(), (1, 1), (2, 1), (float("nan"),), (float("inf"),), tuple(range(13))]
)
def test_band_request_rejects_invalid_edges_without_echo(edges):
    from app.services.measurement_summary import BandRequest, MeasurementThresholdUnitInvalid

    with pytest.raises(MeasurementThresholdUnitInvalid) as exc:
        BandRequest("mmol/L", edges)
    assert str(exc.value) == ""


def test_legacy_bands_use_declared_unit_and_generic_open_high_edges():
    from app.services.measurement_summary import BandRequest, MeasurementThresholdUnitInvalid

    s = clinical_summary(legacy_bands=BandRequest("mg/dL", (90.091, 180.182)))
    assert [b.count for b in s.bands] == [1, 2, 2]
    assert [(b.lo_inclusive, b.hi_inclusive) for b in s.bands] == [
        (False, False),
        (True, False),
        (True, False),
    ]
    assert s.percentages.within == 75
    with pytest.raises(MeasurementThresholdUnitInvalid):
        clinical_summary(legacy_bands=BandRequest("cups", (1, 2)))


def test_literal_54_consensus_and_canonical_urgency_stay_distinct():
    s = summary_for_test(
        M.blood_glucose,
        "mmol/L",
        None,
        [(T + dt.timedelta(minutes=i), 54 / 18.0182, None) for i in range(5)],
    )
    assert [b.count for b in s.consensus_distributions["mg/dL"].bands] == [0, 5, 0, 0, 0]
    assert [b.count for b in s.consensus_distributions["mmol/L"].bands] == [5, 0, 0, 0, 0]
    assert s.urgency.trigger == "glucose_very_low"


def test_cumulative_target_bands_count_days_and_never_interpret_an_increment():
    override = MetricRange(
        metric_type=M.other, custom_metric="Water intake", unit="L", low=10, high=20
    )
    rows = [
        (T - dt.timedelta(days=day, minutes=minute), 5, None)
        for day in range(5)
        for minute in range(2)
    ]
    s = summary_for_test(M.other, "L", "Water intake", rows, override=override)
    assert sum(b.count for b in s.bands) == 5
    assert next(b for b in s.bands if b.key == "within").count == 5
    assert sum(b.seconds for b in s.bands) == 0
    assert not any(v.basis == "latest_reading" for v in s.verdicts)
    one_day = summary_for_test(
        M.other,
        "L",
        "Water intake",
        [(T + dt.timedelta(minutes=i), 2, None) for i in range(5)],
        override=override,
    )
    assert one_day.bands == [] and one_day.daily_totals.histogram == []


def test_stable_identity_order_and_half_open_membership():
    window = parse_measurement_window("2026-10-16", "2026-10-16", "Asia/Kathmandu")
    at = window.start
    s = reduce_measurement_summary(
        [
            SummaryReading(UUID(int=9), at, None, None),
            SummaryReading(UUID(int=1), at, 2.9, None),
            SummaryReading(UUID(int=2), window.end_exclusive, 20, None),
        ],
        key=SummarySeriesKey(UUID(int=100), M.blood_glucose, None, "mmol/L"),
        policy=resolve_measurement_policy(
            M.blood_glucose, "mmol/L", None, PolicyContext(), custom_metric=None
        ),
        window=window,
        generated_at=T,
        complete=True,
    )
    assert (s.n, s.n_total, s.latest, s.urgency) == (1, 2, None, None)
    assert s.latest_observation_excluded and s.mean == 2.9


def test_glucose_estimates_are_independently_nullable():
    s = summary_for_test(
        M.blood_glucose, "mmol/L", None, [(T + dt.timedelta(minutes=i), 0, None) for i in range(5)]
    )
    assert s.glucose_estimates.gmi_percent == 3.31
    assert s.glucose_estimates.cv_population_percent is None
    assert s.glucose_estimates.coverage_note == VECTORS["copy"]["estimate"]


def test_legacy_bands_stay_eligible_when_personal_reference_is_unavailable():
    from app.services.measurement_summary import BandRequest

    s = clinical_summary(
        override=MetricRange(metric_type=M.blood_glucose, unit="cups", low=4),
        legacy_bands=BandRequest("mg/dL", (54, 70, 180, 250)),
    )
    assert s.counts is None and s.percentages is None and s.verdicts == []
    assert [b.count for b in s.bands] == [0, 0, 3, 2, 0]


def contract_cases():
    def rows(pairs):
        return [(T + dt.timedelta(minutes=i), a, b) for i, (a, b) in enumerate(pairs)]

    groups = [(4, [2, 3]), (5, [10]), (6, [20]), (7, [30]), (11, [1, 2, 3, 4, 5])]
    glucose_rows = [
        (T + dt.timedelta(minutes=15 * i), v, None) for i, v in enumerate([3.4, 6, 9, 12, 8])
    ]
    return {
        # The complete case carries the real 48-slot London profile.
        "complete": clinical_summary(agp_slots=48),
        # Label policy: one London account day, and a personal 5–8 target.
        "reading_policy_day": clinical_summary(
            window=parse_measurement_window("2026-10-16", "2026-10-16", "Europe/London")
        ),
        "reading_policy_personal": clinical_summary(
            override=MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=5, high=8)
        ),
        "cumulative_steps": summary_for_test(
            M.steps,
            "steps",
            None,
            [
                (dt.datetime(2026, 10, day, 18, 30 + i, tzinfo=dt.UTC), v, None)
                for day, vs in groups
                for i, v in enumerate(vs)
            ],
        ),
        "sparse_urgent": summary_for_test(
            M.blood_glucose, "mmol/L", None, [(T, 2.999, None)], accept=True
        ),
        "excluded_only": summary_for_test(M.blood_glucose, "mmol/L", None, [(T, None, None)]),
        "bp_missing_pair": summary_for_test(
            M.blood_pressure, "mmHg", None, rows([(110, 70)] * 4 + [(145, None)]), accept=True
        ),
        "bp_components": summary_for_test(
            M.blood_pressure,
            "mmHg",
            None,
            rows([(130, 70), (110, 70), (85, 55), (118, 95), (110, 75), (110, None)]),
            accept=True,
        ),
        "cumulative_uneven": summary_for_test(
            M.other,
            "L",
            "Water intake",
            [
                (dt.datetime(2026, 10, day, 18, 30 + i, tzinfo=dt.UTC), v, None)
                for day, vs in groups
                for i, v in enumerate(vs)
            ],
            override=MetricRange(metric_type=M.other, unit="L", low=10, high=20),
            hist_bins=5,
        ),
        "unavailable_personal_edge": summary_for_test(
            M.blood_glucose,
            "mmol/L",
            None,
            [(T + dt.timedelta(minutes=15 * i), 2 + i, None) for i in range(5)],
            override=MetricRange(metric_type=M.blood_glucose, unit="cups", low=4),
        ),
        # User-owned ranges: no accepted range -> no share, no verdict; the suggestion rides along.
        "glucose_suggested_only": summary_for_test(M.blood_glucose, "mmol/L", None, glucose_rows),
        "glucose_condition_suggested_only": summary_for_test(
            M.blood_glucose, "mmol/L", None, glucose_rows, context=PolicyContext(diabetes=True)
        ),
        "bp_suggested_only": summary_for_test(
            M.blood_pressure, "mmHg", None, rows([(130, 70), (110, 70), (85, 55), (118, 95)] * 2)
        ),
        # One personal edge: the outside direction is reported, "within" never is.
        "glucose_high_only": summary_for_test(
            M.blood_glucose,
            "mmol/L",
            None,
            glucose_rows,
            override=MetricRange(metric_type=M.blood_glucose, unit="mmol/L", high=10),
        ),
    }


def test_independently_authored_wire_cases_validate_and_match_reducer():
    from app.schemas.measurement_summary import SeriesSummaryOut

    fixture = json.loads((FIXTURES / "measurement_summary_contract_v1.json").read_text())
    actual = contract_cases()
    assert fixture["fixture_version"] == 1
    assert set(fixture["cases"]) == set(actual)

    def check(got, expected, selected):
        if isinstance(selected, dict):
            for key, value in selected.items():
                check(got[key], expected[key], value)
        elif isinstance(selected, list):
            assert len(got) == len(expected)
            for a, b, c in zip(got, expected, selected, strict=True):
                check(a, b, c)
        elif isinstance(expected, float):
            assert got == pytest.approx(expected, abs=1e-8)
        else:
            assert got == expected

    for name, raw in fixture["cases"].items():
        expected = SeriesSummaryOut.model_validate(raw)
        assert expected.n_total == expected.n + expected.excluded_unconvertible
        assert expected.complete and expected.policy_version == expected.canonical_version == 1
        check(actual[name].model_dump(), expected.model_dump(), raw)


def test_inverted_partial_target_cannot_double_count_covered_time():
    s = summary_for_test(
        M.blood_glucose,
        "mmol/L",
        None,
        [
            (T + dt.timedelta(minutes=15 * i), value, None)
            for i, value in enumerate([8, 8.5, 9, 9.5, 10])
        ],
        override=MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=10, high=7.8),
    )
    assert (s.resolved_range.low, s.resolved_range.high) == (10, 7.8)
    assert s.counts is None and s.percentages is None and s.bands == [] and s.verdicts == []
    assert s.covered_seconds == 3600 and s.mean == 9
    assert set(s.consensus_distributions) == {"mmol/L", "mg/dL"}
    assert any(x.reason == "reference_unavailable" for x in s.suppressed)


def test_inverted_secondary_target_refuses_paired_share_but_preserves_fixed_bp_urgency():
    s = summary_for_test(
        M.blood_pressure,
        "mmHg",
        None,
        [(T, 180, 70)] * 5,
        override=MetricRange(
            metric_type=M.blood_pressure,
            unit="mmHg",
            low=90,
            high=120,
            value2_low=90,
            value2_high=80,
        ),
    )
    assert s.counts is None and s.percentages is None and s.value2.counts is None
    assert s.primary_counts.above == 5 and s.primary_percentages.above == 100
    assert s.urgency.trigger == "bp_very_high"
    assert any(
        x.reason == "reference_unavailable" and x.component == "paired" for x in s.suppressed
    )


def test_agp_vectors_match_the_server_profile():
    """The shared AGP vectors every client renderer twin reads."""
    from zoneinfo import ZoneInfo

    from app.services.measurement_summary import _agp_profile, _quantile

    agp = VECTORS["agp"]
    for vector in agp["quantiles"]:
        got = [_quantile(sorted(vector["values"]), q) for q in vector["q"]]
        if None in vector["expected"]:
            assert got == vector["expected"]
        else:
            assert got == pytest.approx(vector["expected"])
    for vector in agp["slots"]:
        at = dt.datetime.fromisoformat(vector["at"].replace("Z", "+00:00"))
        [slot] = _agp_profile([(at, 5.0)], vector["slots"], ZoneInfo(vector["tz"]))
        assert slot["slot"] == vector["slot"]
        assert slot["days_observed"] == 1
    profile = contract_cases()[agp["clinical"]["case"]].profile
    assert [p.slot for p in profile] == agp["clinical"]["slots"]
    assert [p.n for p in profile] == agp["clinical"]["n"]
    assert [p.days_observed for p in profile] == [1, 1, 1]
    assert [p.p50 for p in profile] == pytest.approx(agp["clinical"]["p50"])
