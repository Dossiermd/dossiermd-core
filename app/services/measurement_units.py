"""Versioned measurement policy. Twins: units.ts, Metrics.kt, Metrics.swift.

Requests are preflighted here; the shared encrypted writer enforces preparation.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from functools import lru_cache, wraps
from typing import Any, Literal

from app.models.measurement import MetricType

_MASS = {
    "kg": "kg",
    "kgs": "kg",
    "kilo": "kg",
    "kilos": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "kilogramme": "kg",
    "kilogrammes": "kg",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "st": "st",
    "stone": "st",
    "stones": "st",
    "g": "g",
    "gram": "g",
    "grams": "g",
}
_LENGTH = {
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "centimetre": "cm",
    "centimetres": "cm",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "in": "in",
    "inch": "in",
    "inches": "in",
    '"': "in",
    "ft": "ft",
    "foot": "ft",
    "feet": "ft",
    "'": "ft",
    "mm": "mm",
    "millimetre": "mm",
    "millimeter": "mm",
}
_TEMPERATURE = {
    "°c": "°C",
    "c": "°C",
    "celsius": "°C",
    "centigrade": "°C",
    "degc": "°C",
    "deg c": "°C",
    "°celsius": "°C",
    "°f": "°F",
    "f": "°F",
    "fahrenheit": "°F",
    "degf": "°F",
    "deg f": "°F",
}
_GLUCOSE = {
    "mmol/l": "mmol/L",
    "mmoll": "mmol/L",
    "mmol per l": "mmol/L",
    "mmol/litre": "mmol/L",
    "mg/dl": "mg/dL",
    "mgdl": "mg/dL",
    "mg/dl.": "mg/dL",
    "mg per dl": "mg/dL",
}
_PRESSURE = {"mmhg": "mmHg", "mm hg": "mmHg", "kpa": "kPa"}
_RATE = {"bpm": "bpm", "beats/min": "bpm", "beats per minute": "bpm", "/min": "/min"}
_PERCENT = {"%": "%", "percent": "%", "pct": "%"}
_DURATION = {
    "min": "min",
    "mins": "min",
    "minute": "min",
    "minutes": "min",
    "h": "h",
    "hr": "h",
    "hour": "h",
    "hours": "h",
}
_ENERGY = {"kcal": "kcal", "cal": "kcal", "calories": "kcal", "kj": "kJ"}
_TIME_MS = {"ms": "ms", "millisecond": "ms", "milliseconds": "ms"}

_ALIASES: dict[MetricType, dict[str, str]] = {
    MetricType.weight: _MASS,
    MetricType.height: _LENGTH,
    MetricType.waist: _LENGTH,
    MetricType.hip: _LENGTH,
    MetricType.head_circumference: _LENGTH,
    MetricType.temperature: _TEMPERATURE,
    MetricType.blood_glucose: _GLUCOSE,
    MetricType.blood_pressure: _PRESSURE,
    MetricType.heart_rate: _RATE,
    MetricType.resting_heart_rate: _RATE,
    MetricType.respiratory_rate: _RATE,
    MetricType.oxygen_saturation: _PERCENT,
    MetricType.screen_time: _DURATION,
    MetricType.calories_burned: _ENERGY,
    MetricType.active_calories: _ENERGY,
    MetricType.hrv: _TIME_MS,
    MetricType.hrv_sdnn: _TIME_MS,
}


@dataclass(frozen=True)
class Bounds:
    """Plausibility limits for a metric, in its canonical unit.

    ``hard_*`` reject (422). ``soft_*`` only flag: outside them is unusual but real, and the
    client asks for confirmation rather than the server refusing. ``value2_*`` bound the
    second value of a paired metric (BP diastolic).
    """

    hard_min: float
    hard_max: float
    soft_min: float
    soft_max: float
    value2_hard_min: float | None = None
    value2_hard_max: float | None = None


# Deliberately generous: these exist to catch data corruption (a negative weight, a step
# count of a billion), not to police a person's body. Where a metric has no entry, any
# finite value is accepted — an unbounded custom metric is the point of `other`.
METRIC_BOUNDS: dict[MetricType, Bounds] = {
    MetricType.weight: Bounds(0.2, 650.0, 2.0, 300.0),
    MetricType.height: Bounds(10.0, 280.0, 40.0, 230.0),
    MetricType.bmi: Bounds(5.0, 200.0, 12.0, 70.0),
    MetricType.blood_pressure: Bounds(
        30.0, 320.0, 80.0, 200.0, value2_hard_min=10.0, value2_hard_max=220.0
    ),
    MetricType.heart_rate: Bounds(10.0, 300.0, 35.0, 200.0),
    MetricType.resting_heart_rate: Bounds(10.0, 250.0, 35.0, 120.0),
    MetricType.blood_glucose: Bounds(0.3, 60.0, 3.0, 20.0),
    MetricType.temperature: Bounds(20.0, 46.0, 35.0, 40.0),
    MetricType.oxygen_saturation: Bounds(30.0, 100.0, 90.0, 100.0),
    MetricType.respiratory_rate: Bounds(2.0, 90.0, 8.0, 40.0),
    MetricType.waist: Bounds(20.0, 300.0, 40.0, 200.0),
    MetricType.hip: Bounds(20.0, 300.0, 40.0, 200.0),
    MetricType.head_circumference: Bounds(20.0, 80.0, 30.0, 65.0),
    MetricType.peak_flow: Bounds(20.0, 1200.0, 100.0, 800.0),
    MetricType.inr: Bounds(0.3, 30.0, 0.8, 8.0),
    MetricType.steps: Bounds(0.0, 300_000.0, 0.0, 60_000.0),
    MetricType.hrv: Bounds(0.5, 600.0, 5.0, 250.0),
    MetricType.hrv_sdnn: Bounds(0.5, 600.0, 5.0, 250.0),
    MetricType.vo2max: Bounds(5.0, 100.0, 15.0, 85.0),
    MetricType.calories_burned: Bounds(0.0, 30_000.0, 0.0, 8_000.0),
    MetricType.active_calories: Bounds(0.0, 30_000.0, 0.0, 6_000.0),
    MetricType.cigarettes: Bounds(0.0, 200.0, 0.0, 60.0),
    MetricType.alcohol_units: Bounds(0.0, 200.0, 0.0, 30.0),
    MetricType.screen_time: Bounds(0.0, 1440.0, 0.0, 960.0),
}


MEASUREMENT_REGISTRY_VERSION = 1


@dataclass(frozen=True)
class AffineUnit:
    scale: float = 1.0
    offset: float = 0.0


@dataclass(frozen=True)
class MetricUnitDefinition:
    canonical_unit: str
    dimension: str
    allowed_units: list[str]
    aliases: dict[str, str]
    scale_offset: dict[str, AffineUnit]
    bounds: Bounds | None


# The unit helpers below are pure functions of immutable strings over this module's constant
# registry, and the measurement read path calls them several times PER READING (a 14-day
# family read is thousands of calls on a handful of distinct spellings). Bounded LRU caches
# keep a hostile stream of novel spellings from growing memory; results are unchanged
# (tests/test_measurement_read_golden.py).
_UNIT_CACHE = 4096
# Units longer than any real spelling (file import does not bound the unit column) bypass
# the caches, so a hostile file cannot pin thousands of long strings in every worker.
_MAX_CACHED_UNIT = 256

_UNIT_CACHES: list[Any] = []  # every unit cache, for tests


def _unit_cache[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    cached = lru_cache(maxsize=_UNIT_CACHE)(fn)
    _UNIT_CACHES.append(cached)

    @wraps(fn)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        # A plain loop: this runs several times per reading, where a generator costs more than
        # the cached lookup it guards.
        for a in (*args, *kwargs.values()) if kwargs else args:
            if isinstance(a, str) and len(a) > _MAX_CACHED_UNIT:
                return fn(*args, **kwargs)
        return cached(*args, **kwargs)  # type: ignore[arg-type]

    return call


@_unit_cache
def _key(raw: str) -> str:
    return re.sub(r"\s*/\s*", "/", " ".join(raw.split()).casefold())


def _definition(
    metric: str, canonical: str, dimension: str, units: dict[str, AffineUnit]
) -> tuple[MetricType, MetricUnitDefinition]:
    m = MetricType(metric)
    aliases = {_key(k): v for k, v in _ALIASES.get(m, {}).items() if v in units}
    aliases.update({_key(u): u for u in units})
    if m == MetricType.bmi:
        aliases.update({"kg/m2": canonical, "kg/m^2": canonical})
    return m, MetricUnitDefinition(
        canonical, dimension, list(units), aliases, units, METRIC_BOUNDS[m]
    )


_ID = AffineUnit()
_MASS_UNITS = {
    "kg": _ID,
    "lb": AffineUnit(0.45359237),
    "st": AffineUnit(6.35029318),
    "g": AffineUnit(0.001),
}
_LENGTH_UNITS = {
    "cm": _ID,
    "m": AffineUnit(100),
    "mm": AffineUnit(0.1),
    "in": AffineUnit(2.54),
    "ft": AffineUnit(30.48),
}
_ENERGY_UNITS = {"kcal": _ID, "kJ": AffineUnit(1 / 4.184)}
MEASUREMENT_REGISTRY = dict(
    [
        _definition("weight", "kg", "mass", _MASS_UNITS),
        *[
            _definition(m, "cm", "length", _LENGTH_UNITS)
            for m in ("height", "waist", "hip", "head_circumference")
        ],
        _definition("bmi", "kg/m²", "bmi", {"kg/m²": _ID}),
        _definition(
            "blood_pressure", "mmHg", "pressure", {"mmHg": _ID, "kPa": AffineUnit(7.50062)}
        ),
        *[
            _definition(m, "bpm", "heart_rate", {"bpm": _ID})
            for m in ("heart_rate", "resting_heart_rate")
        ],
        _definition(
            "blood_glucose", "mmol/L", "glucose", {"mmol/L": _ID, "mg/dL": AffineUnit(1 / 18.0182)}
        ),
        _definition(
            "temperature", "°C", "temperature", {"°C": _ID, "°F": AffineUnit(5 / 9, -160 / 9)}
        ),
        _definition("oxygen_saturation", "%", "percentage", {"%": _ID}),
        _definition("respiratory_rate", "/min", "respiratory_rate", {"/min": _ID}),
        _definition("peak_flow", "L/min", "peak_flow", {"L/min": _ID}),
        _definition("inr", "", "ratio", {"": _ID}),
        _definition("steps", "steps", "steps", {"steps": _ID}),
        _definition("hrv", "ms", "rmssd", {"ms": _ID}),
        _definition("hrv_sdnn", "ms", "sdnn", {"ms": _ID}),
        _definition("vo2max", "mL/kg/min", "vo2max", {"mL/kg/min": _ID}),
        *[
            _definition(m, "kcal", "energy", _ENERGY_UNITS)
            for m in ("calories_burned", "active_calories")
        ],
        _definition("cigarettes", "/day", "cigarettes", {"/day": _ID}),
        _definition("alcohol_units", "units", "alcohol_units", {"units": _ID}),
        _definition("screen_time", "min", "duration", {"min": _ID, "h": AffineUnit(60)}),
    ]
)
CANONICAL_UNIT = {m: d.canonical_unit for m, d in MEASUREMENT_REGISTRY.items()}
# Compatibility projections have one policy source.
METRIC_BOUNDS = {m: d.bounds for m, d in MEASUREMENT_REGISTRY.items() if d.bounds is not None}


def measurement_registry_descriptor() -> dict[str, Any]:
    return {
        "registry_version": MEASUREMENT_REGISTRY_VERSION,
        "metrics": {m.value: asdict(d) for m, d in MEASUREMENT_REGISTRY.items()},
    }


def canonical_unit(metric: MetricType) -> str | None:
    return CANONICAL_UNIT.get(metric)


# Countries that report blood glucose in mg/dL; everyone else (and an unknown country) mmol/L.
# TWIN: web lib/schedule.ts MGDL_COUNTRIES ↔ Android/iOS `glucoseDefaultUnit`.
MGDL_COUNTRIES = frozenset({"US", "DE", "FR", "IT", "ES", "JP", "IL", "AT", "BE", "PT"})
# The imperial unit per metric; glucose follows the country, temperature its own setting.
# TWIN: web lib/schedule.ts IMPERIAL_DEFAULT_UNIT ↔ Android ui/Metrics.kt.
_IMPERIAL_DISPLAY_UNIT = {
    MetricType.weight: "lb",
    MetricType.height: "in",
    MetricType.waist: "in",
    MetricType.hip: "in",
    MetricType.head_circumference: "in",
}


def measurement_display_unit(
    metric: str,
    system: str | None,
    country: str | None,
    temperature_unit: str | None,
) -> str | None:
    """The ONE unit an account reads a known metric in wherever a value is SHOWN. Temperature
    follows the °C/°F setting, blood glucose the account COUNTRY, everything else the
    metric/imperial system (null = metric). None for a custom series and an unknown metric.
    TWIN: web lib/schedule.ts ↔ Android ui/Metrics.kt ↔ iOS UI/Metrics.swift
    `measurementDisplayUnit`; vectors tests/fixtures/measurement_display_unit_v1.json."""
    try:
        m = MetricType(metric)
    except ValueError:
        return None
    if m not in MEASUREMENT_REGISTRY:
        return None
    if m == MetricType.temperature:
        return "°F" if temperature_unit == "f" else "°C"
    if m == MetricType.blood_glucose:
        return "mg/dL" if country and country.strip().upper() in MGDL_COUNTRIES else "mmol/L"
    if system == "imperial" and m in _IMPERIAL_DISPLAY_UNIT:
        return _IMPERIAL_DISPLAY_UNIT[m]
    return MEASUREMENT_REGISTRY[m].canonical_unit


@_unit_cache
def normalise_unit(metric: MetricType, raw: str | None) -> str | None:
    d = MEASUREMENT_REGISTRY.get(metric)
    if d is None:
        return " ".join(raw.split()) or None if raw is not None else None
    if raw is None or not raw.strip():
        return d.canonical_unit
    return d.aliases.get(_key(raw), " ".join(raw.split()))


# Provider-only lookup spellings; values and original_unit provenance stay unchanged.
_INGEST_UNITS = {
    MetricType.bmi: {"count": "kg/m²"},
    MetricType.vo2max: {"ml/min·kg": "mL/kg/min", "ml/kg*min": "mL/kg/min"},
    MetricType.steps: {"count": "steps"},
    MetricType.heart_rate: {"count/min": "bpm", "/min": "bpm"},
    MetricType.resting_heart_rate: {"count/min": "bpm", "/min": "bpm"},
    MetricType.respiratory_rate: {
        "bpm": "/min",
        "count/min": "/min",
        "beats/min": "/min",
        "beats per minute": "/min",
    },
}


@_unit_cache
def measurement_ingest_unit(metric: MetricType, unit: str | None) -> str | None:
    lookup = _INGEST_UNITS.get(metric, {}).get(_key(unit)) if unit is not None else None
    return normalise_unit(metric, lookup if lookup is not None else unit)


@_unit_cache
def normalise_storage_unit(metric: MetricType, unit: str | None) -> str | None:
    """Older storage spelling, including legacy ingest-only rate aliases."""
    return _ALIASES.get(metric, {}).get(_key(unit or ""), normalise_unit(metric, unit))


def measurement_original_unit(
    metric: MetricType, stored_unit: str | None, original_unit: object, *, ingest: bool = True
) -> str | None:
    """Plaintext provenance is a bounded spelling of this exact stored unit.

    Invalid metadata never rejects an observation or selects its conversion unit.
    Ingest validates provider spellings through the same lookup used for values.
    """
    if not isinstance(original_unit, str):
        return None
    return _original_unit(metric, stored_unit, original_unit, ingest)


@_unit_cache
def _original_unit(
    metric: MetricType, stored_unit: str | None, original_unit: str, ingest: bool
) -> str | None:
    original = original_unit.strip()
    if not original or len(original) > 256:
        return None
    normalized = (normalise_storage_unit if ingest else normalise_unit)(metric, original)
    definition = MEASUREMENT_REGISTRY.get(metric)
    lookup = (
        measurement_ingest_unit(metric, original) if ingest else normalise_unit(metric, original)
    )
    if normalized != stored_unit or (
        definition is not None and lookup not in definition.allowed_units
    ):
        return None
    return original


def measurement_storage_unit(metric: MetricType, unit: str | None) -> tuple[str | None, str | None]:
    """Keep the bounded lookup column; invalid provenance is simply absent."""
    stored = normalise_storage_unit(metric, unit)
    if stored is not None and len(stored) > 20:
        definition = MEASUREMENT_REGISTRY.get(metric)
        raise MeasurementRefusal(
            {
                "code": "measurement_unit_unsupported",
                "field": "unit",
                "metric_type": metric.value,
                "entered_unit": unit,
                "allowed_units": definition.allowed_units if definition else [],
            }
        )
    return stored, measurement_original_unit(metric, stored, unit)


@dataclass(frozen=True)
class ConversionResult:
    status: Literal["ok", "unsupported"]
    value: float | None = None
    reason: Literal["unit", "non_finite", "count"] | None = None


@_unit_cache
def _affine(
    metric: MetricType, from_unit: str | None, to_unit: str | None
) -> tuple[float, float] | None:
    """``(scale, offset)`` between two units of a metric, None when it can't be converted."""
    d = MEASUREMENT_REGISTRY.get(metric)
    if d is None:
        if metric != MetricType.other or (from_unit or "").strip() != (to_unit or "").strip():
            return None
        a = c = _ID
    else:
        source = normalise_unit(metric, from_unit)
        destination = normalise_unit(metric, to_unit)
        if source not in d.scale_offset or destination not in d.scale_offset:
            return None
        a, c = d.scale_offset[source], d.scale_offset[destination]
    return a.scale / c.scale, (a.offset - c.offset) / c.scale


def _apply(affine: tuple[float, float] | None, value: float) -> float | None:
    """One value through ``_affine``; None when unsupported or not finite either side."""
    if affine is None or not math.isfinite(value):
        return None
    converted = affine[0] * value + affine[1]
    return converted if math.isfinite(converted) else None


def convert_metric_values(
    metric: MetricType, values: Iterable[float], from_unit: str | None, to_unit: str | None
) -> list[float | None]:
    """``convert_metric_value(...).value`` for a whole series, resolving the units once."""
    affine = _affine(metric, from_unit, to_unit)
    return [_apply(affine, v) for v in values]


def convert_metric_value(
    metric: MetricType,
    value: float,
    from_unit: str | None,
    to_unit: str | None,
    *,
    kind: str = "value",
    count: float | None = None,
) -> ConversionResult:
    affine = _affine(metric, from_unit, to_unit)
    if affine is None:
        return ConversionResult("unsupported", reason="unit")
    if not math.isfinite(value):
        return ConversionResult("unsupported", reason="non_finite")
    if kind == "total" and (
        count is None or not math.isfinite(count) or count < 0 or count != int(count)
    ):
        return ConversionResult("unsupported", reason="count")
    scale, offset = affine
    converted = (
        abs(scale) * value
        if kind == "spread"
        else scale * value + offset * (count if kind == "total" else 1)
    )
    return (
        ConversionResult("ok", converted)
        if math.isfinite(converted)
        else ConversionResult("unsupported", reason="non_finite")
    )


def to_canonical(
    metric: MetricType, value: float, unit: str | None
) -> tuple[float | None, str | None]:
    c = canonical_unit(metric)
    result = convert_metric_value(metric, value, unit, c)
    return (result.value, c) if c is not None and result.status == "ok" else (None, unit)


@_unit_cache
def _limits(
    metric: MetricType, unit: str | None, field: str = "value", soft: bool = False
) -> tuple[float | None, float | None]:
    d = MEASUREMENT_REGISTRY.get(metric)
    if d is None or d.bounds is None:
        return None, None
    b = d.bounds
    low, high = (
        (b.value2_hard_min, b.value2_hard_max)
        if field == "value2"
        else ((b.soft_min, b.soft_max) if soft else (b.hard_min, b.hard_max))
    )
    coefficient = d.scale_offset.get(normalise_unit(metric, unit))
    if coefficient is None or low is None or high is None:
        return None, None
    inverse_scale = 1 / coefficient.scale
    inverse_offset = -coefficient.offset / coefficient.scale
    return inverse_scale * low + inverse_offset, inverse_scale * high + inverse_offset


def _within(
    metric: MetricType, value: float, unit: str | None, field: str = "value", soft: bool = False
) -> bool:
    if (
        convert_metric_value(
            metric, value, unit, canonical_unit(metric) if metric != MetricType.other else unit
        ).status
        != "ok"
    ):
        return False
    low, high = _limits(metric, unit, field, soft)
    return (low is None or value >= low) and (high is None or value <= high)


def within_hard_bounds(metric: MetricType, value: float, unit: str | None) -> bool:
    return _within(metric, value, unit)


def within_soft_bounds(metric: MetricType, value: float, unit: str | None) -> bool:
    return _within(metric, value, unit, soft=True)


def within_hard_bounds_value2(metric: MetricType, value2: float, unit: str | None) -> bool:
    return _within(metric, value2, unit, "value2")


class MeasurementRefusal(ValueError):
    def __init__(self, detail: dict[str, Any]):
        super().__init__("Measurement entry refused")
        self.detail = detail


@dataclass(frozen=True)
class PreparedMeasurementValue:
    entered_value: float
    entered_value2: float | None
    entered_unit: str | None
    canonical_value: float | None
    canonical_value2: float | None
    canonical_unit: str | None
    canonical_version: int
    canonical_status: Literal["ready", "custom", "unconvertible"]


def prepare_measurement_value(
    metric: MetricType, value: float, value2: float | None, unit: str | None
) -> PreparedMeasurementValue:
    d = MEASUREMENT_REGISTRY.get(metric)

    def refusal(**fields: Any) -> MeasurementRefusal:
        return MeasurementRefusal(
            {
                "metric_type": metric.value,
                "entered_unit": unit,
                "allowed_units": d.allowed_units if d else [],
                **fields,
            }
        )

    affine = _affine(metric, unit, d.canonical_unit if d else unit)
    if d is not None and affine is None:
        raise refusal(code="measurement_unit_unsupported", field="unit")

    def checked(field: str, v: float) -> float:
        converted = _apply(affine, v)
        low, high = _limits(metric, unit, field)
        if converted is None or (low is not None and v < low) or (high is not None and v > high):
            raise refusal(code="measurement_value_out_of_bounds", field=field, min=low, max=high)
        return converted

    # An old custom reading may hold no value at all; a known metric always needs one.
    canonical = checked("value", value) if value is not None else None
    canonical2 = checked("value2", value2) if value2 is not None else None
    if d is not None and canonical is None:
        raise TypeError("a reading of a known metric needs a value")
    return PreparedMeasurementValue(
        value,
        value2,
        unit,
        canonical if d else None,
        canonical2 if d else None,
        d.canonical_unit if d else None,
        MEASUREMENT_REGISTRY_VERSION,
        "ready" if d else "custom",
    )
