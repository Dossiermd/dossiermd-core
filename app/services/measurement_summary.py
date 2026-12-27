"""Window summaries for measurement series.

Reading-level statistics may be derived neither from a rollup bucket (a day averaging
6.5 mmol/L can have spent hours above 10) **nor from a
``max_points`` response**. Min/max decimation deliberately keeps BOTH extremes of every
bucket and throws the middle away: exactly right for drawing a line, systematically wrong
for anything about spread. Measured on a 90-day CGM trace, taking CV from the decimated
payload reported **25.3% against a true 16.5%**, and "999 readings" against 8,640 — and
because the error scales with how hard decimation bites, a user widening 14D→90D saw their
glycaemic variability appear to worsen when nothing had changed.

The server already decrypts the whole window before decimating, so it aggregates here —
over every reading, once — and the clients render the result instead of recomputing it
from the handful of points they were handed to plot.
"""

from __future__ import annotations

import asyncio
import datetime
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.family import FamilyMember
from app.models.measurement import Measurement, MetricType
from app.models.metric_range import MetricRange
from app.models.record import MedicalRecord, RecordType
from app.schemas.measurement_summary import (
    BandDefinition,
    BandStat,
    BpBelowStage1Out,
    ConsensusDistributionOut,
    DailyTotalsSummaryOut,
    GlucoseEstimatesOut,
    LatestReadingOut,
    MeasurementVerdictOut,
    PairedSummary,
    RangeCountsOut,
    RangePercentagesOut,
    ResolvedMeasurementPolicy,
    ResolvedRangeOut,
    SeriesSummaryOut,
    SummaryTrendOut,
    SuppressionOut,
    WeekdayStat,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_custom_metric_with_cipher
from app.services.account_acceptance import is_underage
from app.services.day_total_sources import counted_in_day_total
from app.services.dose_schedule import local_today
from app.services.measurement import (
    ChunkReading,
    MeasurementReadTooLarge,
    MeasurementValue,
    SeriesResult,
    measurement_candidate_count,
    measurement_computation,
    read_series,
)
from app.services.measurement_policy import (
    SPARSE_NOTE,
    SUMMARY_POLICY_VERSION,
    TIR_MAX_GAP_SECONDS,
    PolicyCondition,
    PolicyContext,
    UnsupportedMeasurementPolicy,
    band_index,
    classify_component,
    classify_range,
    component_band_complete,
    component_reference_reason,
    glucose_consensus_bands,
    is_cumulative_metric,
    measurement_range_code,
    measurement_urgency,
    policy_context,
    resolve_measurement_policy,
)
from app.services.measurement_units import (
    MEASUREMENT_REGISTRY_VERSION,
    canonical_unit,
    convert_metric_value,
    convert_metric_values,
)
from app.services.measurement_window import MeasurementWindow, parse_measurement_window
from app.services.read_budgets import RAW_READING_CAP
from app.services.records import decrypt_concept, decrypt_details

# Each interval contributes at most 30 minutes, including long sensor gaps.
# TIR_MAX_GAP_SECONDS is shared with the versioned policy vectors.


class MeasurementSummaryTooLarge(RuntimeError):
    pass


class MeasurementThresholdUnitInvalid(ValueError):
    pass


def canonical_thresholds(
    metric: MetricType | None, thresholds: list[float] | None, unit: str | None
) -> list[float] | None:
    if not thresholds:
        return thresholds
    if metric is None or metric == MetricType.other or unit is None:
        raise MeasurementThresholdUnitInvalid()
    converted = []
    for edge in thresholds:
        result = convert_metric_value(metric, edge, unit, canonical_unit(metric))
        if result.status != "ok" or result.value is None:
            raise MeasurementThresholdUnitInvalid()
        converted.append(result.value)
    return converted


def _aware(t: datetime.datetime) -> datetime.datetime:
    return t.replace(tzinfo=datetime.UTC) if t.tzinfo is None else t


def _quantile(sorted_values: list[float], q: float) -> float | None:
    """Linear-interpolation quantile over a pre-sorted list."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[int(pos)]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def _spread(values: list[float]) -> dict:
    """Mean plus BOTH spreads, named.

    ``sd`` is the SAMPLE SD — what the clients' ``analyzeSeries`` computes, and what a CV
    quoted against a clinical target means. ``sd_population`` treats the window as the whole
    population. They are different statistics and conflating them is how a "spread" number
    silently changes meaning between two surfaces, so both are returned and named.
    """
    n = len(values)
    if not n:
        return {"mean": None, "sd": None, "sd_population": None}
    mean = sum(values) / n
    if n < 2:
        return {"mean": mean, "sd": None, "sd_population": 0.0}
    m2 = sum((v - mean) ** 2 for v in values)
    return {"mean": mean, "sd": math.sqrt(m2 / (n - 1)), "sd_population": math.sqrt(m2 / n)}


def _histogram(values: list[float], bins: int) -> list[dict]:
    """Equal-width bins spanning [min, max]; the last bin is closed so the maximum lands
    inside it rather than falling off the end."""
    if not values or bins < 1:
        return []
    lo, hi = min(values), max(values)
    if hi == lo:
        return [{"lo": lo, "hi": hi, "count": len(values)}]
    width = (hi - lo) / bins
    counts = [0] * bins
    for v in values:
        counts[min(int((v - lo) / width), bins - 1)] += 1
    return [
        {"lo": lo + i * width, "hi": lo + (i + 1) * width, "count": c} for i, c in enumerate(counts)
    ]


def integrate_bands(
    points: Sequence[tuple[datetime.datetime, float]], bands: Sequence[BandDefinition]
) -> list[BandStat]:
    """Counts use explicit endpoint rules; linear intervals use overlap measure.

    Values and edges must share an arithmetic unit. A long gap contributes the
    same proportions as a short gap, but at most TIR_MAX_GAP_SECONDS in total.
    """
    counts = [0] * len(bands)
    seconds = [0.0] * len(bands)
    for _, value in points:
        counts[band_index(value, bands)] += 1
    limits = [
        (b.lo if b.lo is not None else -math.inf, b.hi if b.hi is not None else math.inf)
        for b in bands
    ]
    ordered = sorted(points, key=lambda p: p[0])
    for (t0, v0), (t1, v1) in zip(ordered, ordered[1:], strict=False):
        gap = min((t1 - t0).total_seconds(), TIR_MAX_GAP_SECONDS)
        if gap <= 0:
            continue
        if v0 == v1:
            seconds[band_index(v0, bands)] += gap
            continue
        low, high = (v0, v1) if v0 < v1 else (v1, v0)
        for i, (lo, hi) in enumerate(limits):
            overlap = (hi if hi < high else high) - (lo if lo > low else low)
            if overlap > 0:
                seconds[i] += overlap / (high - low) * gap
    return [
        BandStat(**band.model_dump(), count=counts[i], seconds=seconds[i])
        for i, band in enumerate(bands)
    ]


def _agp_profile(
    points: list[tuple[datetime.datetime, float]],
    slots: int,
    tz: datetime.tzinfo,
) -> list[dict]:
    """Collapse every day onto ONE 24-hour axis and report each slot's percentile envelope.

    This is the ambulatory-glucose-profile view. A chronological CGM line is unreadable at any
    real width (988 points over a fortnight, worse on a phone), and the daily pattern — "my
    mornings run high" — is exactly what it hides. Overlaying the days makes the pattern the
    subject and the noise the background.

    Slots are cut in the caller's timezone, because time-of-day only means anything on the
    person's own clock. A slot with no readings is omitted rather than interpolated: a gap in
    the profile is information (the sensor was off, or they were asleep and it was fine).

    ``days_observed`` counts each slot's distinct dates on that same clock. The clients draw the
    pattern only where enough days were observed (``agpPattern`` in web/src/lib/agp.ts).
    """
    if slots < 1:
        return []
    width = 1440 / slots
    buckets: dict[int, list[float]] = {}
    days: dict[int, set[datetime.date]] = {}
    for t, v in points:
        local = _aware(t).astimezone(tz)
        minute = local.hour * 60 + local.minute
        slot = min(slots - 1, int(minute / width))
        buckets.setdefault(slot, []).append(v)
        days.setdefault(slot, set()).add(local.date())

    out = []
    for slot in sorted(buckets):
        vals = sorted(buckets[slot])
        out.append(
            {
                "slot": slot,
                "from_minute": int(slot * width),
                "to_minute": int((slot + 1) * width),
                "n": len(vals),
                "days_observed": len(days[slot]),
                "p5": _quantile(vals, 0.05),
                "p25": _quantile(vals, 0.25),
                "p50": _quantile(vals, 0.5),
                "p75": _quantile(vals, 0.75),
                "p95": _quantile(vals, 0.95),
            }
        )
    return out


def _time_breakdown(
    points: list[tuple[datetime.datetime, float]], tz: datetime.tzinfo
) -> tuple[list[dict[str, float]], list[dict[str, float]]]:
    """Per-hour and per-weekday means, folded on the clock of ``tz``."""
    by_hour: dict[int, list[float]] = {}
    by_weekday: dict[int, list[float]] = {}
    for t, v in points:
        local = _aware(t).astimezone(tz)
        by_hour.setdefault(local.hour, []).append(v)
        by_weekday.setdefault(local.weekday(), []).append(v)
    return (
        [{"hour": h, "n": len(vs), "mean": sum(vs) / len(vs)} for h, vs in sorted(by_hour.items())],
        [
            {"weekday": w, "n": len(vs), "mean": sum(vs) / len(vs)}
            for w, vs in sorted(by_weekday.items())
        ],
    )


@dataclass(frozen=True)
class SummarySeriesKey:
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None


@dataclass(frozen=True)
class SummaryReading:
    """A complete reader item projected through measurement_computation.

    A null value retains an excluded original. Callers retain its identity/time;
    neither original-unit values, rollups nor drawing points belong in this type.
    """

    id: uuid.UUID
    at: datetime.datetime
    value: float | None
    value2: float | None
    source: str = "manual"
    source_app: str | None = None


@dataclass(frozen=True)
class BandRequest:
    unit: str
    edges: tuple[float, ...]

    def __post_init__(self) -> None:
        if (
            not 1 <= len(self.edges) <= 12
            or any(not math.isfinite(v) for v in self.edges)
            or any(a >= b for a, b in zip(self.edges, self.edges[1:], strict=False))
        ):
            raise MeasurementThresholdUnitInvalid()


class MeasurementSummaryIncomplete(ValueError):
    """A partial input may not produce an apparently complete interpretation."""


def _target_bands(range_: ResolvedRangeOut) -> list[BandDefinition]:
    # A "within" band needs both of the person's own edges: one edge alone is no band.
    if not component_band_complete(range_, field="value"):
        return []
    low, high = range_.low, range_.high
    bands = []
    if low is not None:
        bands.append(BandDefinition(key="below", unit=range_.unit or "", hi=low))
    bands.append(
        BandDefinition(
            key="within",
            unit=range_.unit or "",
            lo=low,
            hi=high,
            lo_inclusive=low is not None,
            hi_inclusive=high is not None,
        )
    )
    if high is not None:
        bands.append(BandDefinition(key="above", unit=range_.unit or "", lo=high))
    return bands


def _legacy_band_definitions(metric: MetricType, request: BandRequest) -> list[BandDefinition]:
    if (
        metric == MetricType.other
        or convert_metric_value(metric, 0, canonical_unit(metric), request.unit).value is None
    ):
        raise MeasurementThresholdUnitInvalid()
    if metric == MetricType.blood_glucose:
        consensus = glucose_consensus_bands(request.unit)
        if request.edges == tuple(b.hi for b in consensus[:-1]):
            return list(consensus)
    return [
        BandDefinition(
            key=f"band_{i}", unit=request.unit, lo=low, hi=high, lo_inclusive=low is not None
        )
        for i, (low, high) in enumerate(
            zip((None, *request.edges), (*request.edges, None), strict=True)
        )
    ]


def _descriptive(values: list[float]) -> dict[str, float | None]:
    ordered = sorted(values)
    return {
        **_spread(values),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "first": values[0] if values else None,
        "last": values[-1] if values else None,
        "median": _quantile(ordered, 0.5),
        "p25": _quantile(ordered, 0.25),
        "p75": _quantile(ordered, 0.75),
    }


def _trend(values: list[float], *, basis: str, minimum: int) -> SummaryTrendOut | None:
    if len(values) < minimum:
        return None
    split = len(values) // 2
    older, newer = values[:split], values[split:]
    return SummaryTrendOut(
        delta=sum(newer) / len(newer) - sum(older) / len(older),
        older_count=len(older),
        newer_count=len(newer),
        basis=basis,
    )


def _range_counts(categories: list[str | None], basis: str) -> RangeCountsOut | None:
    if not categories or any(c is None for c in categories):
        return None
    return RangeCountsOut(
        below=categories.count("low"),
        within=categories.count("normal"),
        above=categories.count("high"),
        denominator=len(categories),
        basis=basis,
    )


def _range_percentages(
    counts: RangeCountsOut | None, *, minimum: int, bands: list[BandStat] | None = None
) -> RangePercentagesOut | None:
    if counts is None or counts.denominator < minimum:
        return None
    seconds = sum(b.seconds for b in bands) if bands else 0
    if seconds > 0 and bands:
        by_key = {b.key: b.seconds for b in bands}
        return RangePercentagesOut(
            **{k: 100 * by_key.get(k, 0) / seconds for k in ("below", "within", "above")},
            denominator=seconds,
            denominator_unit="seconds",
        )
    return RangePercentagesOut(
        below=100 * counts.below / counts.denominator,
        within=100 * counts.within / counts.denominator,
        above=100 * counts.above / counts.denominator,
        denominator=counts.denominator,
        denominator_unit="account_days" if counts.basis == "daily_total" else "readings",
    )


def _points_in_unit(
    points: Sequence[tuple[datetime.datetime, float]],
    metric: MetricType,
    unit: str,
    definitions: Sequence[BandDefinition],
) -> list[tuple[datetime.datetime, float]]:
    # Undo round-trip error only for an EXACT canonical representation of a supplied edge.
    # E.g. stored 250 mg/dL projects back to 250.00000000000003. No tolerance/display
    # rounding: only exact canonical edge matches are restored. Classification uses the
    # literal native table, never edges converted from the other consensus table.
    edge_round_trips = {
        convert_metric_value(metric, edge, unit, canonical_unit(metric)).value: edge
        for band in definitions
        for edge in (band.lo, band.hi)
        if edge is not None
    }
    natives = convert_metric_values(metric, (v for _, v in points), canonical_unit(metric), unit)
    converted = []
    for (at, value), native in zip(points, natives, strict=True):
        if native is None:
            raise MeasurementThresholdUnitInvalid()
        converted.append((at, edge_round_trips.get(value, native)))
    return converted


def reduce_measurement_summary(
    readings: Sequence[SummaryReading],
    *,
    key: SummarySeriesKey,
    policy: ResolvedMeasurementPolicy,
    window: MeasurementWindow,
    generated_at: datetime.datetime,
    complete: bool,
    hist_bins: int = 12,
    agp_slots: int = 0,
    legacy_bands: BandRequest | None = None,
    minor: bool = False,
) -> SeriesSummaryOut:
    """Reduce every canonical/custom-checked observation in one resolved half-open window.

    No database, cipher, sampling or source-unit inference occurs here. The caller projects
    The read_series items with measurement_computation before calling this reducer.
    ``minor`` withholds the adult blood-pressure stages and the below-130/80 share.
    """
    if not complete:
        raise MeasurementSummaryIncomplete()
    if (
        policy.policy_version != SUMMARY_POLICY_VERSION
        or policy.canonical_version != MEASUREMENT_REGISTRY_VERSION
    ):
        raise UnsupportedMeasurementPolicy()
    if key.unit != policy.resolved_range.unit or (
        key.metric_type != MetricType.other and key.unit != canonical_unit(key.metric_type)
    ):
        raise ValueError("summary policy unit mismatch")
    zone = ZoneInfo(window.tz)
    originals = sorted(
        (r for r in readings if _within(r.at, window)),
        key=lambda r: (r.at, r.id),
    )
    included = [r for r in originals if r.value is not None]
    points = [(r.at, cast(float, r.value)) for r in included]
    values = [v for _, v in points]
    secondary = [(r.at, r.value2) for r in included if r.value2 is not None]
    pairs = [r for r in included if r.value2 is not None]
    minimum = policy.sparse_readings
    range_ = policy.resolved_range
    suppressed = list(policy.suppressed)

    def suppress(
        feature: str, reason: str, component: str = "value", message: str | None = None
    ) -> None:
        item = SuppressionOut(feature=feature, reason=reason, component=component, message=message)
        if item not in suppressed:
            suppressed.append(item)

    daily = None
    analytics_values = values
    if policy.cumulative and values:
        # The source is chosen from every reading given, so a window that cuts a day short
        # still sees the source that supplies it.
        usable = [r for r in readings if r.value is not None]
        counted = {
            id(r) for r in counted_in_day_total(usable, lambda r: r.at.astimezone(zone).date())
        }
        dates: dict[datetime.date, float] = {}
        for r in included:
            if id(r) in counted:
                day = r.at.astimezone(zone).date()
                dates[day] = dates.get(day, 0) + cast(float, r.value)
        daily_values = [dates[day] for day in sorted(dates)]
        daily_weekdays: dict[int, list[float]] = {}
        for day, value in dates.items():
            daily_weekdays.setdefault(day.weekday(), []).append(value)
        daily = DailyTotalsSummaryOut(
            days_logged=len(dates),
            total=sum(daily_values),
            # Hours that hold only readings another source replaces add up to nothing.
            **_descriptive(daily_values or [0.0]),
            histogram=_histogram(daily_values, hist_bins) if len(dates) >= minimum else [],
            by_weekday=[
                WeekdayStat(weekday=day, n=len(vs), mean=sum(vs) / len(vs))
                for day, vs in sorted(daily_weekdays.items())
            ]
            if len(dates) >= minimum
            else [],
        )
        analytics_values = daily_values
    analytics_count = len(analytics_values)
    tier = "hidden" if analytics_count < 2 else "sparse" if analytics_count < minimum else "full"
    for component, count in (
        ("value", analytics_count),
        ("value2", len(secondary)),
        ("paired", len(pairs)),
    ):
        if component != "value" and key.metric_type != MetricType.blood_pressure:
            continue
        if count < minimum:
            sparse_reason = (
                "sparse_readings"
                if count
                else "missing_pair"
                if component == "paired" and values
                else "no_eligible_values"
            )
            for feature in ("range_shares", "distributions", "patterns", "trend"):
                suppress(feature, sparse_reason, component, SPARSE_NOTE if count else None)
            if component == "value":
                suppress("estimates", sparse_reason, component, SPARSE_NOTE if count else None)
        reason = component_reference_reason(
            range_, field="value" if component == "value" else "value2"
        )
        if component == "paired":
            primary_reason = component_reference_reason(range_, field="value")
            reason = (
                "reference_unavailable"
                if "reference_unavailable" in (primary_reason, reason)
                else primary_reason or reason
            )
        if reason:
            for feature in ("range_shares", "distributions", "verdicts"):
                suppress(feature, reason, component)
        elif not all(
            component_band_complete(range_, field=f)
            for f in (("value", "value2") if component == "paired" else (component,))
        ):
            # One personal edge only: the outside direction may still be reported, but a
            # share "within" needs both edges.
            suppress("range_shares", "no_reference", component)

    # Counts/shares need a COMPLETE personal band: with one edge a series wholly outside
    # it would otherwise read "0% within / 100% above" - a share the person never defined.
    primary_counts = (
        _range_counts(
            [classify_component(v, range_, field="value") for v in analytics_values],
            "daily_total" if policy.cumulative else "per_reading",
        )
        if component_band_complete(range_, field="value")
        else None
    )
    definitions = _target_bands(range_)
    target_bands = []
    if definitions and analytics_values:
        if key.metric_type == MetricType.blood_glucose:
            target_bands = integrate_bands(points, definitions)
        else:
            indices = [band_index(v, definitions) for v in analytics_values]
            target_bands = [
                BandStat(**band.model_dump(), count=indices.count(i), seconds=0)
                for i, band in enumerate(definitions)
            ]
    glucose = key.metric_type == MetricType.blood_glucose
    covered = (
        sum(
            min((b[0] - a[0]).total_seconds(), TIR_MAX_GAP_SECONDS)
            for a, b in zip(points, points[1:], strict=False)
            if b[0] > a[0]
        )
        if glucose
        else 0
    )
    primary_percentages = _range_percentages(
        primary_counts, minimum=minimum, bands=target_bands if glucose else None
    )
    method = (
        "unavailable"
        if primary_counts is None
        else "per_account_day"
        if policy.cumulative
        else "time_weighted_linear_gap_capped_30m"
        if glucose and covered > 0
        else "per_reading"
    )
    paired = None
    if secondary:
        secondary_values = [v for _, v in secondary]
        hours, weekdays = (
            _time_breakdown(secondary, zone) if len(secondary) >= minimum else ([], [])
        )
        secondary_counts = (
            _range_counts(
                [classify_component(v, range_, field="value2") for v in secondary_values],
                "per_reading",
            )
            if component_band_complete(range_, field="value2")
            else None
        )
        paired = PairedSummary(
            n=len(secondary),
            **_descriptive(secondary_values),
            histogram=_histogram(secondary_values, hist_bins) if len(secondary) >= minimum else [],
            by_hour=hours,
            by_weekday=weekdays,
            counts=secondary_counts,
            percentages=_range_percentages(secondary_counts, minimum=minimum),
            range_method="per_reading" if secondary_counts else "unavailable",
            trend=_trend(secondary_values, basis="per_reading", minimum=minimum),
        )
    counts, percentages = primary_counts, primary_percentages
    bp_below = None
    if key.metric_type == MetricType.blood_pressure:
        counts = (
            _range_counts(
                [
                    classify_range(cast(float, r.value), r.value2, range_, paired=True)
                    for r in pairs
                ],
                "paired_reading",
            )
            if component_band_complete(range_, field="value")
            and component_band_complete(range_, field="value2")
            else None
        )
        percentages = _range_percentages(counts, minimum=minimum)
        method = "per_reading" if counts else "unavailable"
        if not minor:
            numerator = sum(
                cast(float, r.value) < 130 and cast(float, r.value2) < 80 for r in pairs
            )
            bp_below = BpBelowStage1Out(
                numerator=numerator,
                denominator=len(pairs),
                percentage=100 * numerator / len(pairs) if len(pairs) >= minimum else None,
            )
    consensus = {}
    if glucose and len(values) >= minimum:
        for unit, definitions in policy.consensus_bands.items():
            native_points = _points_in_unit(points, key.metric_type, unit, definitions)
            bands = integrate_bands(native_points, definitions)
            seconds = sum(b.seconds for b in bands)
            denominator = seconds if seconds > 0 else len(values)
            consensus[unit] = ConsensusDistributionOut(
                unit=unit,
                bands=bands,
                covered_seconds=seconds,
                denominator=denominator,
                denominator_unit="seconds" if seconds > 0 else "readings",
                range_method="time_weighted_linear_gap_capped_30m"
                if seconds > 0
                else "per_reading",
                percentages=[
                    100 * (b.seconds if seconds > 0 else b.count) / denominator for b in bands
                ],
            )
    legacy_definitions = (
        _legacy_band_definitions(key.metric_type, legacy_bands) if legacy_bands else None
    )
    bands = []
    if analytics_count >= minimum:
        if legacy_definitions and legacy_bands:
            native_points = _points_in_unit(
                points, key.metric_type, legacy_bands.unit, legacy_definitions
            )
            bands = integrate_bands(native_points, legacy_definitions)
        else:
            bands = target_bands
    estimates = None
    spread = _spread(values)
    if glucose and len(values) >= minimum:
        mean = spread["mean"]
        estimates = GlucoseEstimatesOut(
            gmi_percent=3.31
            + 0.02392
            * cast(float, convert_metric_value(key.metric_type, mean, key.unit, "mg/dL").value),
            cv_population_percent=100 * spread["sd_population"] / mean if mean > 0 else None,
            observed_days=len({at.astimezone(zone).date() for at, _ in points}),
        )
    trend = _trend(
        analytics_values,
        basis="daily_total" if policy.cumulative else "per_reading",
        minimum=minimum,
    )
    newest = originals[-1] if originals else None
    latest = (
        LatestReadingOut(
            id=newest.id, measured_at=newest.at, value=newest.value, value2=newest.value2
        )
        if newest and newest.value is not None
        else None
    )
    if newest and latest is None:
        suppress("latest", "latest_unit_needs_review")
    urgency = (
        measurement_urgency(
            key.metric_type,
            latest.value,
            latest.value2,
            observation_id=latest.id,
            observed_at=latest.measured_at,
        )
        if latest
        else None
    )
    verdicts = []

    def verdict(
        code: str,
        basis: str,
        value: float | None = None,
        value2: float | None = None,
        observation: LatestReadingOut | None = None,
        range_method: str = "per_reading",
    ) -> None:
        verdicts.append(
            MeasurementVerdictOut(
                code=code,
                severity="urgent"
                if observation and urgency
                else "info"
                if code in ("normal_range", "range_share", "increasing", "decreasing", "stable")
                else "warning",
                basis=basis,
                value=value,
                value2=value2,
                window_start=window.start,
                window_end_exclusive=window.end_exclusive,
                method=range_method,
                observation_id=observation.id if observation else None,
                observed_at=observation.measured_at if observation else None,
            )
        )

    # Cumulative targets describe a logged day's total, never the newest increment.
    if latest and not policy.cumulative:
        code = measurement_range_code(
            key.metric_type, latest.value, latest.value2, range_, minor=minor
        )
        if code:
            verdict(code, "latest_reading", latest.value, latest.value2, latest)
    if analytics_count >= minimum:
        mean = sum(analytics_values) / analytics_count
        value2_mean = paired.mean if paired else None
        # ↔ web/Android/iOS bpMeanSufficient: both components need five readings.
        code = (
            measurement_range_code(key.metric_type, mean, value2_mean, range_, minor=minor)
            if key.metric_type != MetricType.blood_pressure or (paired and paired.n >= minimum)
            else None
        )
        if code:
            verdict(
                code,
                "window_mean",
                mean,
                value2_mean,
                range_method="per_account_day" if policy.cumulative else "per_reading",
            )
        if percentages:
            verdict("range_share", "window_range_share", range_method=method)
        if trend and code:
            verdict(
                "increasing" if trend.delta > 0 else "decreasing" if trend.delta < 0 else "stable",
                "window_trend",
                trend.delta,
                range_method="per_account_day" if policy.cumulative else "per_reading",
            )
    hours, weekdays = _time_breakdown(points, zone) if len(values) >= minimum else ([], [])
    return SeriesSummaryOut(
        member_id=key.member_id,
        metric_type=key.metric_type,
        custom_metric=key.custom_metric,
        unit=key.unit,
        policy_version=policy.policy_version,
        canonical_version=policy.canonical_version,
        window_start=window.start,
        window_end_exclusive=window.end_exclusive,
        tz=window.tz,
        assumed_utc=window.assumed_utc,
        generated_at=generated_at,
        complete=True,
        n=len(values),
        n_total=len(originals),
        excluded_unconvertible=len(originals) - len(values),
        unavailable_reason=None if values else "no_convertible_values",
        start=included[0].at if included else None,
        end=included[-1].at if included else None,
        **_descriptive(values),
        histogram=_histogram(values, hist_bins) if len(values) >= minimum else [],
        by_hour=hours,
        by_weekday=weekdays,
        bands=bands,
        profile=_agp_profile(points, agp_slots, zone)
        if len(values) >= minimum and not policy.cumulative
        else [],
        value2=paired,
        resolved_range=range_,
        suggested_range=policy.suggested_range,
        prompts=policy.prompts,
        suppressed=suppressed,
        analytics_count=analytics_count,
        analytics_tier=tier,
        range_method=method,
        covered_seconds=covered,
        counts=counts,
        percentages=percentages,
        primary_counts=primary_counts,
        primary_percentages=primary_percentages,
        consensus_distributions=consensus,
        glucose_estimates=estimates,
        trend=trend,
        daily_totals=daily,
        bp_below_stage1=bp_below,
        latest=latest,
        latest_observation_excluded=bool(newest and latest is None),
        urgency=urgency,
        verdicts=verdicts,
    )


def _within(at: datetime.datetime, window: MeasurementWindow) -> bool:
    return (window.start is None or at >= window.start) and (
        window.end_exclusive is None or at < window.end_exclusive
    )


def _whole_days(window: MeasurementWindow) -> MeasurementWindow:
    """The window grown to whole days in its own zone: a chart asks for part of a day, and
    the source that supplies the day may have reported outside that part (ADR-0076)."""
    zone = ZoneInfo(window.tz)

    def midnight(at: datetime.datetime, days: int = 0) -> datetime.datetime:
        # Days are added to the local date: the day the clocks go back has 25 hours.
        day = at.astimezone(zone).date() + datetime.timedelta(days=days)
        return datetime.datetime.combine(day, datetime.time.min, zone).astimezone(datetime.UTC)

    start, end = window.start, window.end_exclusive
    try:
        if start is not None:
            start = midnight(start)
        if end is not None and midnight(end) < end:
            end = midnight(end, 1)
    except OverflowError:  # year 1 or 9999: there is no whole day to grow to
        return window
    return replace(window, start=start, end_exclusive=end)


@dataclass(frozen=True)
class SummaryBatch:
    readings: SeriesResult
    summaries: list[SeriesSummaryOut]
    # ``readings`` with the rest of the days the window cuts: what a day's source is chosen from.
    whole_days: list[tuple[Measurement | ChunkReading, MeasurementValue]]


def summary_for_egress(summary: SeriesSummaryOut) -> SeriesSummaryOut:
    """Share numbers without disclosing condition provenance or owner-only actions.

    Used by reports and every non-app hub mode (including exported summaries).
    Neutralise all target provenance: a condition-only replacement is itself a signal.
    Copy nested models so an owner response in the same request keeps its policy.
    """
    range_ = summary.resolved_range
    if range_ is not None:
        range_ = range_for_egress(range_)
    return summary.model_copy(
        update={"resolved_range": range_, "suggested_range": None, "prompts": []}
    )


def range_for_egress(range_: ResolvedRangeOut) -> ResolvedRangeOut:
    """The same edges and states, with every target provenance neutralised to ``shared``."""
    sources = range_.sources.model_copy(
        update={k: "shared" for k, v in range_.sources.model_dump().items() if v != "none"}
    )
    return range_.model_copy(
        update={
            "sources": sources,
            "label": "No reference" if range_.label == "No reference" else "Shared target",
        }
    )


def policy_for_egress(policy: ResolvedMeasurementPolicy) -> ResolvedMeasurementPolicy:
    """A report/egress-scoped policy: neutral provenance and no owner-only prompts.

    The SUGGESTED range is dropped too: it is the product's own proposal, and a condition-based one
    would disclose a condition from the record to whoever reads the report or archive."""
    return policy.model_copy(
        update={
            "resolved_range": range_for_egress(policy.resolved_range),
            "suggested_range": None,
            "prompts": [],
        }
    )


def is_known_minor(member: FamilyMember, tz: str | None, as_of: datetime.datetime) -> bool:
    """Whether a stored birth date or year makes them under 18 on that day in ``tz``.

    A deceased person is judged at their death. TWIN: ``isKnownMinor`` in
    viewer/src/data/measurementSummary.ts and in Percentiles.kt / Percentiles.swift.
    """
    return is_underage(
        member,
        (member.deceased_on if member.is_deceased else None) or local_today(tz, as_of),
    )


async def load_policy_context(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    as_of: datetime.datetime,
    charge: Callable[[int], None] | None = None,
) -> PolicyContext:
    """Only authorised, ongoing, non-private facts can influence any target."""
    rows = list(
        (
            await session.execute(
                select(MedicalRecord).where(
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == member_id,
                    MedicalRecord.record_type == RecordType.condition,
                    MedicalRecord.exclude_from_processing.is_(False),
                    MedicalRecord.ended_on.is_(None),
                    or_(
                        MedicalRecord.occurred_on.is_(None),
                        MedicalRecord.occurred_on <= as_of.date(),
                    ),
                )
            )
        ).scalars()
    )
    if charge is not None:
        charge(len(rows))

    def resolve() -> PolicyContext:
        facts = []
        for row in rows:
            code, _ = decrypt_concept(cipher, row)
            details = decrypt_details(cipher, row) or {}
            facts.append(
                PolicyCondition(
                    record_type=row.record_type.value,
                    title=cipher.decrypt_str(
                        row.title_ciphertext, context=row.aad_context("title_ciphertext")
                    ),
                    code_system=row.code_system,
                    code=code,
                    occurred_on=row.occurred_on,
                    ended_on=row.ended_on,
                    clinical_status=details.get("clinical_status"),
                    verification_status=details.get("verification_status"),
                )
            )
        return policy_context(facts, as_of=as_of.date())

    return await asyncio.to_thread(resolve)


async def summarise_with_cipher(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    custom_metric: str | None,
    cipher: FamilyCipher,
    window: MeasurementWindow,
    generated_at: datetime.datetime,
    hist_bins: int = 12,
    agp_slots: int = 0,
    legacy_bands: BandRequest | None = None,
    charge: Callable[[int], None] | None = None,
) -> SummaryBatch:
    """Complete canonical interpretation, with the caller's already-open cipher.

    The budget is a conservative candidate bound, not an observation count. A tiny
    slice of a large chunk can refuse; no snapshot/race guarantee is claimed.
    """
    parse_measurement_window(
        window.start.isoformat() if window.start is not None else None,
        window.end_exclusive.isoformat() if window.end_exclusive is not None else None,
        window.tz,
    )
    if legacy_bands is not None:
        if metric_type is None:
            raise MeasurementThresholdUnitInvalid()
        _legacy_band_definitions(metric_type, legacy_bands)
    read = window
    if metric_type is None or is_cumulative_metric(metric_type, custom_metric):
        read = _whole_days(window)
    filters = dict(
        family_id=family_id,
        member_id=member_id,
        metric_type=metric_type,
        custom_metric=custom_metric,
        start=read.start,
        end=read.end_exclusive,
    )
    # The tighter of the interactive raw ceiling and the configured explode cap.
    cap = min(RAW_READING_CAP, get_settings().measurement_explode_cap)
    candidates = await measurement_candidate_count(session, **filters)
    if candidates > cap:
        raise MeasurementSummaryTooLarge()
    if charge is not None:
        charge(candidates)
    try:
        result = await read_series(session, cipher=cipher, candidate_cap=cap, **filters)
    except MeasurementReadTooLarge as exc:
        raise MeasurementSummaryTooLarge() from exc
    if result.exploded_truncated:
        raise MeasurementSummaryTooLarge()
    series: dict[tuple[Any, ...], list[SummaryReading]] = {}
    for row, reading in result.items:
        metric = row.metric_type
        unit = row.unit if metric == MetricType.other else canonical_unit(metric)
        value = measurement_computation(row, reading)
        series.setdefault((row.member_id, metric, row.custom_metric, unit), []).append(
            SummaryReading(
                row.id,
                _aware(row.measured_at),
                value.value if value else None,
                value.value2 if value else None,
                row.source.value,
                row.source_app,
            )
        )
    grouped = {SummarySeriesKey(*fields): items for fields, items in series.items()}
    whole_days = result.items
    if read != window:
        # The hours around the window only chose the source.
        result.items = [
            item for item in result.items if _within(_aware(item[0].measured_at), window)
        ]
        grouped = {
            key: readings
            for key, readings in grouped.items()
            if any(_within(r.at, window) for r in readings)
        }
    members = {key.member_id for key in grouped}
    contexts = {}
    for person in members:
        contexts[person] = await load_policy_context(
            session,
            family_id=family_id,
            member_id=person,
            cipher=cipher,
            as_of=generated_at.astimezone(ZoneInfo(window.tz)),
            charge=charge,
        )
    # Only blood pressure is staged on adult cut-points here.
    bp_people = {k.member_id for k in grouped if k.metric_type == MetricType.blood_pressure}
    minors = (
        {
            person.id
            for person in (
                await session.execute(
                    select(FamilyMember).where(
                        FamilyMember.family_id == family_id, FamilyMember.id.in_(bp_people)
                    )
                )
            ).scalars()
            if is_known_minor(person, window.tz, generated_at)
        }
        if bp_people
        else set()
    )
    range_rows = (
        list(
            (
                await session.execute(
                    select(MetricRange).where(
                        MetricRange.family_id == family_id,
                        MetricRange.member_id.in_(members),
                    )
                )
            ).scalars()
        )
        if members
        else []
    )
    for row in range_rows:
        # The readings carry the series name; a tno_v3 range carries it encrypted.
        hydrate_custom_metric_with_cipher(cipher, row)
    overrides = {(row.member_id, row.metric_type, row.custom_metric): row for row in range_rows}

    def reduce_all() -> list[SeriesSummaryOut]:
        return [
            reduce_measurement_summary(
                readings,
                key=key,
                policy=resolve_measurement_policy(
                    key.metric_type,
                    key.unit,
                    overrides.get((key.member_id, key.metric_type, key.custom_metric)),
                    contexts[key.member_id],
                    custom_metric=key.custom_metric,
                ),
                window=window,
                generated_at=generated_at,
                complete=True,
                hist_bins=hist_bins,
                agp_slots=agp_slots,
                legacy_bands=legacy_bands,
                minor=key.member_id in minors,
            )
            for key, readings in grouped.items()
        ]

    summaries = await asyncio.to_thread(reduce_all)
    summaries.sort(
        key=lambda s: (str(s.member_id), str(s.metric_type), s.custom_metric or "", s.unit or "")
    )
    return SummaryBatch(result, summaries, whole_days)


async def summarise_series(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    principal: Principal,
    *,
    window: MeasurementWindow,
    generated_at: datetime.datetime,
    hist_bins: int = 12,
    thresholds: list[float] | None = None,
    threshold_unit: str | None = None,
    agp_slots: int = 0,
    custom_metric: str | None = None,
) -> list[SeriesSummaryOut]:
    """Boundary-owning HTTP service; internal report/hub consumers inject their cipher."""
    canonical_thresholds(metric_type, thresholds, threshold_unit)
    bands = BandRequest(cast(str, threshold_unit), tuple(thresholds)) if thresholds else None
    async with open_family_cipher(
        session, family_id, principal, reason="summarise measurements", for_write=False
    ) as cipher:
        batch = await summarise_with_cipher(
            session,
            family_id=family_id,
            member_id=member_id,
            metric_type=metric_type,
            custom_metric=custom_metric,
            cipher=cipher,
            window=window,
            generated_at=generated_at,
            hist_bins=hist_bins,
            agp_slots=agp_slots,
            legacy_bands=bands,
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_read,
        family_id=family_id,
        reason=(
            f"summarise {len(batch.readings.items)} measurements in {len(batch.summaries)} series"
        ),
    )
    return batch.summaries
