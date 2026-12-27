"""Measurement summary contracts shared by the measurements API and hub results.

Kept outside app.api so importing a schema never initialises the aggregate router.
"""

from __future__ import annotations

import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.measurement import MetricType

RangeSource = Literal["personal", "condition", "general", "none", "shared"]
RangeState = Literal["available", "absent", "unavailable"]
RangeMethod = Literal[
    "time_weighted_linear_gap_capped_30m", "per_reading", "per_account_day", "unavailable"
]


class RangeSourcesOut(BaseModel):
    low: RangeSource = "none"
    high: RangeSource = "none"
    target: RangeSource = "none"
    value2_low: RangeSource = "none"
    value2_high: RangeSource = "none"


class RangeStatesOut(BaseModel):
    # ↔ Android/iOS RangeStatesOut: an omitted state is unknown, never an open bound.
    low: RangeState = "unavailable"
    high: RangeState = "unavailable"
    target: RangeState = "unavailable"
    value2_low: RangeState = "unavailable"
    value2_high: RangeState = "unavailable"


class ResolvedRangeOut(BaseModel):
    unit: str | None
    low: float | None = None
    high: float | None = None
    target: float | None = None
    value2_low: float | None = None
    value2_high: float | None = None
    sources: RangeSourcesOut
    states: RangeStatesOut
    lo_inclusive: bool = False
    hi_inclusive: bool = False
    lo2_inclusive: bool = False
    hi2_inclusive: bool = False
    label: Literal[
        "Personal target",
        "Condition-based target",
        "General reference",
        "No reference",
        "Shared target",
    ]


class BandDefinition(BaseModel):
    key: str
    unit: str
    lo: float | None = None
    hi: float | None = None
    lo_inclusive: bool = False
    hi_inclusive: bool = False


class TargetPromptOut(BaseModel):
    code: Literal["set_personal_bp_target"] = "set_personal_bp_target"
    text: str = "Set a personal blood pressure target with your clinician."
    action: Literal["edit_metric_range"] = "edit_metric_range"


class SuppressionOut(BaseModel):
    feature: Literal[
        "estimates", "range_shares", "distributions", "patterns", "trend", "latest", "verdicts"
    ]
    reason: Literal[
        "sparse_readings",
        "no_eligible_values",
        "no_reference",
        "reference_unavailable",
        "zero_denominator",
        "missing_pair",
        "latest_unit_needs_review",
        "incomplete_input",
    ]
    component: Literal["value", "value2", "paired", "target"] | None = None
    message: str | None = None


class ResolvedMeasurementPolicy(BaseModel):
    policy_version: int = 1
    canonical_version: int = 1
    # ONLY what the person set (a personal ``MetricRange`` bound). Every verdict, shaded band and
    # range share is judged against this; with no personal bound it is "No reference".
    resolved_range: ResolvedRangeOut
    # What the product would propose for the components the person has NOT set (condition-based,
    # else the general adult reference). Never used to judge a reading: clients offer it for the
    # person to accept or edit. None when nothing is suggestible (custom/cumulative series). Not
    # archived.
    suggested_range: ResolvedRangeOut | None = None
    cumulative: bool
    sparse_readings: int = 5
    prompts: list[TargetPromptOut] = Field(default_factory=list)
    suppressed: list[SuppressionOut] = Field(default_factory=list)
    consensus_bands: dict[str, list[BandDefinition]] = Field(default_factory=dict)


class HistogramBin(BaseModel):
    lo: float
    hi: float
    count: int


class BandStat(BaseModel):
    """One time-in-range band. ``lo``/``hi`` are None at the open ends.

    ``count`` is a plain reading tally; ``seconds`` integrates between consecutive
    readings, capping each gap's contribution at 30 minutes.
    """

    lo: float | None = None
    hi: float | None = None
    count: int
    seconds: float
    key: str | None = None
    unit: str | None = None
    lo_inclusive: bool = False
    hi_inclusive: bool = False


class HourStat(BaseModel):
    hour: int
    n: int
    mean: float


class WeekdayStat(BaseModel):
    weekday: int
    n: int
    mean: float


class LatestReadingOut(BaseModel):
    id: UUID
    measured_at: datetime.datetime
    value: float
    value2: float | None = None


class RangeCountsOut(BaseModel):
    below: int
    within: int
    above: int
    denominator: int
    basis: Literal["per_reading", "paired_reading", "daily_total"]


class RangePercentagesOut(BaseModel):
    below: float
    within: float
    above: float
    denominator: float
    denominator_unit: Literal["seconds", "readings", "account_days"]


class SummaryTrendOut(BaseModel):
    delta: float
    older_count: int
    newer_count: int
    basis: Literal["per_reading", "daily_total"]


class BpBelowStage1Out(BaseModel):
    numerator: int
    denominator: int
    percentage: float | None = None


class GlucoseEstimatesOut(BaseModel):
    gmi_percent: float | None = None
    cv_population_percent: float | None = None
    observed_days: int
    coverage_note: Literal["Estimate from logged readings"] = "Estimate from logged readings"


class DailyTotalsSummaryOut(BaseModel):
    basis: Literal["daily_total"] = "daily_total"
    days_logged: int
    total: float
    mean: float
    min: float
    max: float
    first: float
    last: float
    sd: float | None = None
    sd_population: float | None = None
    median: float | None = None
    p25: float | None = None
    p75: float | None = None
    histogram: list[HistogramBin] = Field(default_factory=list)
    by_weekday: list[WeekdayStat] = Field(default_factory=list)


class MeasurementVerdictOut(BaseModel):
    code: str
    severity: Literal["info", "warning", "urgent"]
    basis: Literal["latest_reading", "window_mean", "window_range_share", "window_trend"]
    value: float | None = None
    value2: float | None = None
    window_start: datetime.datetime | None
    window_end_exclusive: datetime.datetime | None
    method: RangeMethod
    observed_at: datetime.datetime | None = None
    observation_id: UUID | None = None


class MeasurementUrgencyOut(BaseModel):
    guidance_key: Literal["urgent_result"] = "urgent_result"
    guidance_version: int = 1
    trigger: Literal["glucose_very_low", "bp_very_high"]
    basis: Literal["latest_reading"] = "latest_reading"
    observation_id: UUID
    observed_at: datetime.datetime
    value: float | None
    value2: float | None = None


class ConsensusDistributionOut(BaseModel):
    label: Literal["Consensus bands"] = "Consensus bands"
    unit: str
    bands: list[BandStat]
    range_method: RangeMethod
    covered_seconds: float
    denominator: float
    denominator_unit: Literal["seconds", "readings"]
    percentages: list[float] | None = None


class PairedSummary(BaseModel):
    """The second value of a paired metric (BP diastolic), summarised the same way —
    including its own distribution and time-of-day/weekday means, so a paired chart never
    reduces a decimated payload for its second value."""

    n: int
    mean: float
    sd: float | None = None
    sd_population: float | None = None
    min: float
    max: float
    first: float
    last: float
    median: float | None = None
    p25: float | None = None
    p75: float | None = None
    histogram: list[HistogramBin] = Field(default_factory=list)
    by_hour: list[HourStat] = Field(default_factory=list)
    by_weekday: list[WeekdayStat] = Field(default_factory=list)
    counts: RangeCountsOut | None = None
    percentages: RangePercentagesOut | None = None
    range_method: RangeMethod = "unavailable"
    trend: SummaryTrendOut | None = None


class AgpSlot(BaseModel):
    """One time-of-day slot of the day-overlay profile, as a percentile envelope."""

    slot: int
    from_minute: int
    to_minute: int
    n: int
    # Distinct account-zone dates with a reading in this slot: a pattern needs several days.
    days_observed: int = 0
    p5: float | None = None
    p25: float | None = None
    p50: float | None = None
    p75: float | None = None
    p95: float | None = None


class SeriesSummaryOut(BaseModel):
    """Aggregates for ONE metric series over the requested window, computed over EVERY
    reading in it.

    This is what reading-level statistics must be rendered from. They may be derived
    neither from a rollup bucket nor from a ``max_points`` response — min/max decimation
    keeps both extremes of each bucket and discards the middle, which inflates spread and
    replaces the reading count with a payload size.

    ``sd`` is the SAMPLE SD (what a CV against a clinical target means); ``sd_population``
    treats the window as the whole population. Both are named because conflating them
    silently changes what "spread" means between surfaces.
    """

    metric_type: MetricType
    custom_metric: str | None = None
    unit: str | None = None
    mixed_units: bool = False
    n: int
    n_total: int = 0
    excluded_unconvertible: int = 0
    canonical_version: int | None = None
    unavailable_reason: str | None = None
    start: datetime.datetime | None
    end: datetime.datetime | None
    mean: float | None = None
    sd: float | None = None
    sd_population: float | None = None
    min: float | None = None
    max: float | None = None
    first: float | None = None
    last: float | None = None
    median: float | None = None
    p25: float | None = None
    p75: float | None = None
    histogram: list[HistogramBin] = Field(default_factory=list)
    bands: list[BandStat] = Field(default_factory=list)
    by_hour: list[HourStat] = Field(default_factory=list)
    by_weekday: list[WeekdayStat] = Field(default_factory=list)
    # The day-overlay (AGP) envelope — empty unless `agp_slots` was requested.
    profile: list[AgpSlot] = Field(default_factory=list)
    value2: PairedSummary | None = None
    # Defaults identify responses from the pre-policy service as uninterpretable.
    # Job 2 supplies these explicitly; job 3 regenerates the cross-client contract.
    member_id: UUID | None = None
    policy_version: int | None = None
    window_start: datetime.datetime | None = None
    window_end_exclusive: datetime.datetime | None = None
    tz: str = "UTC"
    assumed_utc: bool = False
    generated_at: datetime.datetime | None = None
    complete: bool = False
    resolved_range: ResolvedRangeOut | None = None
    # The product's proposal for the components the person has not set (see
    # ResolvedMeasurementPolicy). Never judged against; app mode only, nulled for reports and every
    # non-app hub mode.
    suggested_range: ResolvedRangeOut | None = None
    prompts: list[TargetPromptOut] = Field(default_factory=list)
    latest: LatestReadingOut | None = None
    latest_observation_excluded: bool = False
    analytics_tier: Literal["hidden", "sparse", "full"] = "hidden"
    analytics_count: int = 0
    suppressed: list[SuppressionOut] = Field(default_factory=list)
    range_method: RangeMethod = "unavailable"
    covered_seconds: float = 0
    counts: RangeCountsOut | None = None
    percentages: RangePercentagesOut | None = None
    primary_counts: RangeCountsOut | None = None
    primary_percentages: RangePercentagesOut | None = None
    consensus_distributions: dict[str, ConsensusDistributionOut] = Field(default_factory=dict)
    glucose_estimates: GlucoseEstimatesOut | None = None
    trend: SummaryTrendOut | None = None
    daily_totals: DailyTotalsSummaryOut | None = None
    bp_below_stage1: BpBelowStage1Out | None = None
    verdicts: list[MeasurementVerdictOut] = Field(default_factory=list)
    urgency: MeasurementUrgencyOut | None = None
    histogram_basis: Literal["per_reading"] = "per_reading"
    patterns_basis: Literal["per_reading"] = "per_reading"


class MeasurementSummaryRefusalDetail(BaseModel):
    code: Literal["measurement_summary_too_large", "measurement_threshold_unit_invalid"]
    message: str


class MeasurementSummaryRefusalResponse(BaseModel):
    detail: MeasurementSummaryRefusalDetail


class MeasurementSummaryQueryRefusalResponse(BaseModel):
    detail: str
