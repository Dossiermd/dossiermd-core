"""Pure measurement interpretation; callers supply authorised, non-private facts.

Reference/cumulative twins: web/src/lib/schedule.ts ↔ Android UI/Metrics.kt ↔
iOS UI/Metrics.swift. Sufficiency: web/src/lib/analytics.ts + rollup.ts ↔
native Analytics/Rollup. Shared expectations: measurement_summary_policy_v1.json.
Condition matching stays server-owned; web/native/viewer consume resolved policy,
with the structured-first rule and downstream summary vectors in that shared fixture.
Unit conversion belongs to measurement_units; this policy never prepares readings.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.models.measurement import MetricType
from app.models.metric_range import MetricRange
from app.schemas.measurement_summary import (
    BandDefinition,
    MeasurementUrgencyOut,
    RangeSourcesOut,
    RangeStatesOut,
    ResolvedMeasurementPolicy,
    ResolvedRangeOut,
    SuppressionOut,
    TargetPromptOut,
)
from app.services.condition_catalog import CONCEPTS
from app.services.measurement_units import (
    MEASUREMENT_REGISTRY_VERSION,
    canonical_unit,
    convert_metric_value,
    normalise_unit,
)

SUMMARY_POLICY_VERSION = 1
SPARSE_READINGS = 5
TIR_MAX_GAP_SECONDS = 1800
TIME_WEIGHTED_NOTE = "Time-weighted between readings; each gap contributes at most 30 minutes."
READING_SHARE_LABEL = "Share of readings"
DAILY_SHARE_LABEL = "Share of logged days"
SPARSE_NOTE = (
    "More readings are needed. GMI, variability and range shares appear from 5 readings "
    "in this window."
)
ESTIMATE_NOTE = "Estimate from logged readings"

_COMPONENTS = ("low", "high", "target", "value2_low", "value2_high")
_GENERAL = {
    MetricType.blood_pressure: (90, 120),
    MetricType.heart_rate: (60, 100),
    MetricType.oxygen_saturation: (95, 100),
    MetricType.respiratory_rate: (12, 20),
    MetricType.bmi: (18.5, 24.9),
    MetricType.inr: (2, 3),
    MetricType.resting_heart_rate: (50, 90),
    MetricType.blood_glucose: (3.9, 7.8),
    MetricType.temperature: (36.1, 37.2),
}
_CUMULATIVE_NAME_RE = re.compile(
    r"\b(calorie|kcal|(?:active|total|basal|resting)[\s_-]*energy|energy[\s_-]*(?:burn|expend)"
    r"|active\s*min|move|distance|flight|floor|step|water|hydration|fluid)\w*",
    re.IGNORECASE | re.ASCII,
)
_CUMULATIVE = frozenset({MetricType.steps, MetricType.calories_burned, MetricType.active_calories})
_DIABETES_ICD = ("E10", "E11", "E13")
_HYPERTENSION_ICD = ("I10", "I11", "I12", "I13", "I15")
# Uncoded titles must match an ENTIRE affirmative diagnosis, not a mention/clause.
# Only these exact qualifiers are accepted; arbitrary prose (including negated,
# historical, familial, resolved, suspected, screening or pre- diagnoses) fails
# closed to the general target. Keep the rule/vectors in the shared fixture in step.
_DIABETES_TITLE = re.compile(
    r"(?:(?:(?:type [12]|(?:non[- ]?)?insulin[- ]dependent) )?"
    r"diabetes(?: mellitus)?(?: type [12])?|t[12]dm?)"
    r"(?: without complications)?(?:\s*[-–—]\s*on (?:metformin|insulin))?\.?"
)
_HYPERTENSION_TITLE = re.compile(
    r"(?:(?:(?:essential|primary|secondary) )?hypertension|high blood pressure)"
    r"(?: without complications)?\.?"
)


class UnsupportedMeasurementPolicy(ValueError):
    """A future policy/registry cannot be interpreted by this reducer."""


@dataclass(frozen=True)
class PolicyCondition:
    """Already authorised facts; statuses come from the decrypted record details.

    ``occurred_on``/``ended_on`` are the stored onset/abatement dates. Missing
    statuses preserve legacy records; a supplied non-active/non-confirmed status
    excludes the condition. These internal fields are never a response DTO.
    """

    record_type: str
    title: str
    code_system: str | None
    code: str | None
    occurred_on: dt.date | None
    ended_on: dt.date | None
    clinical_status: str | None = None
    verification_status: str | None = None


@dataclass(frozen=True)
class PolicyContext:
    diabetes: bool = False
    hypertension: bool = False


def _matches_condition(
    system: str, code: str, title: str, prefixes: tuple[str, ...], aliases: re.Pattern[str]
) -> bool:
    if code:
        # A supplied code owns identity, even if unsupported/nonmatching. Never
        # replace structured evidence with a conflicting title or numeric ancestry.
        return (system == "icd10" and code.startswith(prefixes)) or (
            system == "snomed"
            and code in {c["snomed"] for c in CONCEPTS if c["icd10"].startswith(prefixes)}
        )
    return aliases.fullmatch(title) is not None


def policy_context(conditions: Sequence[PolicyCondition], *, as_of: dt.date) -> PolicyContext:
    """Dates/status first, then code identity; only uncoded records use whole titles.

    Only ``active``/``confirmed`` pass when the corresponding status is supplied;
    unknown/empty statuses are not absence. Any end date retains the existing
    conservative ongoing-only rule. No title can override these structured gates.
    """
    diabetes = hypertension = False
    for fact in conditions:
        if (
            fact.record_type != "condition"
            or fact.ended_on is not None
            or (fact.occurred_on is not None and fact.occurred_on > as_of)
            or (
                fact.clinical_status is not None
                and fact.clinical_status.strip().casefold() != "active"
            )
            or (
                fact.verification_status is not None
                and fact.verification_status.strip().casefold() != "confirmed"
            )
        ):
            continue
        code = (fact.code or "").strip().upper()
        system = (fact.code_system or "").strip().casefold()
        title = " ".join(fact.title.casefold().split()) if not code else ""
        diabetes |= _matches_condition(system, code, title, _DIABETES_ICD, _DIABETES_TITLE)
        hypertension |= _matches_condition(
            system, code, title, _HYPERTENSION_ICD, _HYPERTENSION_TITLE
        )
    return PolicyContext(diabetes, hypertension)


def is_cumulative_metric(metric: MetricType, custom: str | None) -> bool:
    if metric in _CUMULATIVE:
        return True
    return bool(metric == MetricType.other and custom and _CUMULATIVE_NAME_RE.search(custom))


def glucose_consensus_bands(unit: str) -> tuple[BandDefinition, ...]:
    """Named guideline tables are literal; only sample values are converted between them."""
    normalized = normalise_unit(MetricType.blood_glucose, unit)
    tables = {"mmol/L": (3.0, 3.9, 10.0, 13.9), "mg/dL": (54.0, 70.0, 180.0, 250.0)}
    if normalized is None or normalized not in tables:
        raise ValueError("unsupported consensus unit")
    unit = normalized
    edges = tables[unit]
    return tuple(
        BandDefinition(key=key, unit=unit, lo=lo, hi=hi, lo_inclusive=li, hi_inclusive=hi_i)
        for key, lo, hi, li, hi_i in zip(
            ("very_low", "low", "target", "high", "very_high"),
            (None, *edges),
            (*edges, None),
            (False, True, True, False, False),
            (False, False, True, True, False),
            strict=True,
        )
    )


def band_index(value: float, bands: Sequence[BandDefinition]) -> int:
    for index, band in enumerate(bands):
        above_low = band.lo is None or value > band.lo or (band.lo_inclusive and value == band.lo)
        below_high = band.hi is None or value < band.hi or (band.hi_inclusive and value == band.hi)
        if above_low and below_high:
            return index
    raise ValueError("value outside band partition")


def _converted_range(
    metric: MetricType, unit: str | None, edges: tuple[float, float] | None
) -> tuple[float, float] | None:
    if edges is None:
        return None
    low, high = (convert_metric_value(metric, v, canonical_unit(metric), unit).value for v in edges)
    return (low, high) if low is not None and high is not None else None


def metric_normal_range(metric: MetricType, unit: str | None) -> tuple[float, float] | None:
    return _converted_range(metric, unit, _GENERAL.get(metric))


def metric_normal_range2(metric: MetricType, unit: str | None = None) -> tuple[float, float] | None:
    return _converted_range(metric, unit, (60, 80) if metric == MetricType.blood_pressure else None)


def resolve_measurement_policy(
    metric: MetricType,
    unit: str | None,
    override: MetricRange | None,
    context: PolicyContext,
    *,
    custom_metric: str | None,
    minor: bool = False,
) -> ResolvedMeasurementPolicy:
    # Known-series policy is canonical regardless of display preference.
    unit = canonical_unit(metric) if metric != MetricType.other else unit
    # The general reference is an adult's, so nobody known to be under 18 is offered it.
    general = None if minor else _GENERAL.get(metric)
    secondary = None if minor else metric_normal_range2(metric)
    defaults = {
        "low": general[0] if general else None,
        "high": general[1] if general else None,
        "target": None,
        "value2_low": secondary[0] if secondary else None,
        "value2_high": secondary[1] if secondary else None,
    }
    condition = (
        {"low": 3.9, "high": 10.0}
        if metric == MetricType.blood_glucose and context.diabetes
        else {}
    )
    values = {}
    sources = {}
    states = {}
    # What the product itself would propose for a component the person has not set. NEVER part
    # of ``resolved_range``:
    # a reading is only judged against a range the person set or accepted.
    suggested_values: dict[str, float | None] = {}
    suggested_sources = {}
    suggested_states = {}
    for field in _COMPONENTS:
        personal = getattr(override, field) if override is not None else None
        if personal is not None and override is not None:
            # Custom subseries identity is exact, even if two spellings look similar.
            value = (
                None
                if metric == MetricType.other and override.unit != unit
                else convert_metric_value(metric, personal, override.unit, unit).value
            )
            source, state = "personal", "available" if value is not None else "unavailable"
            suggestion = None
        else:
            value, source, state = None, "none", "absent"
            suggestion = condition.get(field, defaults[field])
        values[field], sources[field], states[field] = value, source, state
        suggested_values[field] = suggestion
        suggested_sources[field] = (
            "condition"
            if suggestion is not None and field in condition
            else "general"
            if suggestion is not None
            else "none"
        )
        suggested_states[field] = "available" if suggestion is not None else "absent"
    label = "Personal target" if "personal" in sources.values() else "No reference"
    range_ = ResolvedRangeOut(
        unit=unit,
        **values,
        sources=RangeSourcesOut(**sources),
        states=RangeStatesOut(**states),
        label=label,
        lo_inclusive=states["low"] == "available",
        hi_inclusive=states["high"] == "available",
        lo2_inclusive=states["value2_low"] == "available",
        hi2_inclusive=states["value2_high"] == "available",
    )
    suggested_range = (
        ResolvedRangeOut(
            unit=unit,
            **suggested_values,
            sources=RangeSourcesOut(**suggested_sources),
            states=RangeStatesOut(**suggested_states),
            label="Condition-based target"
            if "condition" in suggested_sources.values()
            else "General reference",
            lo_inclusive=suggested_states["low"] == "available",
            hi_inclusive=suggested_states["high"] == "available",
            lo2_inclusive=suggested_states["value2_low"] == "available",
            hi2_inclusive=suggested_states["value2_high"] == "available",
        )
        if "available" in suggested_states.values()
        else None
    )
    suppressed: list[SuppressionOut] = []
    for component in ("value", "value2"):
        if (
            component_reference_reason(range_, field="value" if component == "value" else "value2")
            == "reference_unavailable"
        ):
            suppressed.extend(
                SuppressionOut(feature=f, reason="reference_unavailable", component=component)
                for f in ("range_shares", "distributions", "verdicts")
            )
    return ResolvedMeasurementPolicy(
        policy_version=SUMMARY_POLICY_VERSION,
        canonical_version=MEASUREMENT_REGISTRY_VERSION,
        resolved_range=range_,
        suggested_range=suggested_range,
        cumulative=is_cumulative_metric(metric, custom_metric),
        sparse_readings=SPARSE_READINGS,
        suppressed=suppressed,
        prompts=[TargetPromptOut()]
        if metric == MetricType.blood_pressure
        and context.hypertension
        and "personal" not in sources.values()
        else [],
        consensus_bands={unit: list(glucose_consensus_bands(unit)) for unit in ("mmol/L", "mg/dL")}
        if metric == MetricType.blood_glucose
        else {},
    )


def component_reference_reason(
    range_: ResolvedRangeOut, *, field: Literal["value", "value2"]
) -> Literal["no_reference", "reference_unavailable"] | None:
    low_key, high_key = ("low", "high") if field == "value" else ("value2_low", "value2_high")
    states = (getattr(range_.states, low_key), getattr(range_.states, high_key))
    if "unavailable" in states:
        return "reference_unavailable"
    low, high = getattr(range_, low_key), getattr(range_, high_key)
    # A valid partial override can cross the remaining fallback edge. Keep both
    # values and their successful conversion states, but never classify an inverted band.
    if low is not None and high is not None and low > high:
        return "reference_unavailable"
    return "no_reference" if "available" not in states else None


def component_band_complete(range_: ResolvedRangeOut, *, field: Literal["value", "value2"]) -> bool:
    """True when the person's own band has BOTH edges and can be judged."""
    low, high = (
        (range_.low, range_.high) if field == "value" else (range_.value2_low, range_.value2_high)
    )
    return component_reference_reason(range_, field=field) is None and None not in (low, high)


def classify_component(
    value: float, range_: ResolvedRangeOut, *, field: Literal["value", "value2"]
) -> str | None:
    """Verdict against the person's own edges only (B3, user-owned ranges).

    ``normal`` (within) needs BOTH edges: with one edge set only the outside direction is
    reported (above the high / below the low), otherwise there is no verdict. A blank side
    is "no limit stated", never an invitation to assume one.
    """
    if component_reference_reason(range_, field=field) is not None:
        return None
    low, high = (
        (range_.low, range_.high) if field == "value" else (range_.value2_low, range_.value2_high)
    )
    if high is not None and value > high:
        return "high"
    if low is not None and value < low:
        return "low"
    return "normal" if low is not None and high is not None else None


def classify_range(
    value: float,
    value2: float | None,
    range_: ResolvedRangeOut,
    *,
    paired: bool | None = None,
) -> str | None:
    """``paired`` forces a two-value metric (blood pressure): within then needs BOTH pairs.

    Left ``None`` it is inferred from the range (a diastolic edge present), as before.
    """
    if paired is None:
        paired = range_.states.value2_low != "absent" or range_.states.value2_high != "absent"
    if not paired:
        return classify_component(value, range_, field="value")
    # A failed conversion / inverted band on either pair is never judged.
    if "reference_unavailable" in (
        component_reference_reason(range_, field="value"),
        component_reference_reason(range_, field="value2"),
    ):
        return None
    primary = classify_component(value, range_, field="value")
    secondary = classify_component(value2, range_, field="value2") if value2 is not None else None
    if primary == "high" or secondary == "high":
        return "high"
    if primary == "low" or secondary == "low":
        return "low"
    return "normal" if primary == "normal" and secondary == "normal" else None


def measurement_urgency(
    metric: MetricType,
    value: float | None,
    value2: float | None,
    *,
    observation_id: UUID,
    observed_at: dt.datetime,
) -> MeasurementUrgencyOut | None:
    """Fixed canonical triggers; independent of targets, display units and sufficiency."""
    trigger = None
    if metric == MetricType.blood_glucose and value is not None and value < 3.0:
        trigger = "glucose_very_low"
    elif metric == MetricType.blood_pressure and (
        (value is not None and value >= 180) or (value2 is not None and value2 >= 120)
    ):
        trigger = "bp_very_high"
    return (
        MeasurementUrgencyOut(
            trigger=trigger,
            observation_id=observation_id,
            observed_at=observed_at,
            value=value,
            value2=value2,
        )
        if trigger
        else None
    )


def measurement_range_code(
    metric: MetricType,
    value: float,
    value2: float | None,
    range_: ResolvedRangeOut,
    *,
    minor: bool = False,
) -> str | None:
    """Reading/mean assertions, never a diagnosis. BP stages have fixed canonical edges.

    The stages are adults' cut-points: a ``minor``'s blood pressure is judged only against
    their own range, like every other metric.
    """
    bp = metric == MetricType.blood_pressure
    if bp and not minor:
        if value >= 140 or (value2 is not None and value2 >= 90):
            return "stage_2_range"
        if value >= 130 or (value2 is not None and value2 >= 80):
            return "stage_1_range"
        if value2 is None:
            return None
        if value >= 120 and value2 < 80:
            return "elevated_range"
        return "normal_range"
    result = classify_range(value, value2, range_, paired=True if bp else None)
    return f"{result}_range" if result is not None else None
