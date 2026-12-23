"""Frozen policy, read from the owner's extraction before the units change.

The literal table includes every declared old alias and unit, including aliases
filtered out of the interactive registry. Do not regenerate from the live code.
Old ingestion also passed unknown strings through (including custom units): that
open policy is retained for archival originals, not new strict ingestion.
"""

import pytest

from app.models.measurement import MetricType
from app.services.measurement import MeasurementValue, decrypt_measurement, write_measurement_value
from tests.test_measurement_canonical_storage import cipher, row

PRE_P03_UNITS = {
    "weight": {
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
    },
    "height": {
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
    },
    "waist": {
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
    },
    "hip": {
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
    },
    "head_circumference": {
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
    },
    "bmi": {"kg/m²": "kg/m²", "kg/m2": "kg/m²", "kg/m^2": "kg/m²"},
    "blood_pressure": {"mmhg": "mmHg", "mm hg": "mmHg", "kpa": "kPa", "mmHg": "mmHg"},
    "heart_rate": {"bpm": "bpm", "beats/min": "bpm", "beats per minute": "bpm", "/min": "/min"},
    "resting_heart_rate": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm",
        "/min": "/min",
    },
    "blood_glucose": {
        "mmol/l": "mmol/L",
        "mmoll": "mmol/L",
        "mmol per l": "mmol/L",
        "mmol/litre": "mmol/L",
        "mg/dl": "mg/dL",
        "mgdl": "mg/dL",
        "mg/dl.": "mg/dL",
        "mg per dl": "mg/dL",
        "mmol/L": "mmol/L",
    },
    "temperature": {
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
        "°C": "°C",
    },
    "oxygen_saturation": {"%": "%", "percent": "%", "pct": "%"},
    "respiratory_rate": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm",
        "/min": "/min",
    },
    "peak_flow": {"L/min": "L/min"},
    "inr": {"": ""},
    "steps": {"steps": "steps"},
    "hrv": {"ms": "ms", "millisecond": "ms", "milliseconds": "ms"},
    "hrv_sdnn": {"ms": "ms", "millisecond": "ms", "milliseconds": "ms"},
    "vo2max": {"mL/kg/min": "mL/kg/min"},
    "calories_burned": {"kcal": "kcal", "cal": "kcal", "calories": "kcal", "kj": "kJ"},
    "active_calories": {"kcal": "kcal", "cal": "kcal", "calories": "kcal", "kj": "kJ"},
    "cigarettes": {"/day": "/day"},
    "alcohol_units": {"units": "units"},
    "screen_time": {
        "min": "min",
        "mins": "min",
        "minute": "min",
        "minutes": "min",
        "h": "h",
        "hr": "h",
        "hour": "h",
        "hours": "h",
    },
}


def _value(metric, stored):
    if metric == "weight":
        return {"g": 70000, "lb": 150, "st": 11}.get(stored, 70)
    if metric in ("height", "waist", "hip", "head_circumference"):
        return {"m": 0.5, "mm": 500, "in": 20, "ft": 1.7}.get(stored, 50)
    return {
        "bmi": 24,
        "blood_pressure": 16 if stored == "kPa" else 120,
        "heart_rate": 60,
        "resting_heart_rate": 60,
        "blood_glucose": 90 if stored == "mg/dL" else 5,
        "temperature": 98.6 if stored == "°F" else 37,
        "oxygen_saturation": 98,
        "respiratory_rate": 12,
        "peak_flow": 400,
        "inr": 1.2,
        "steps": 1000,
        "hrv": 40,
        "hrv_sdnn": 40,
        "vo2max": 40,
        "calories_burned": 2000,
        "active_calories": 500,
        "cigarettes": 2,
        "alcohol_units": 1,
        "screen_time": 8 if stored == "h" else 480,
    }[metric]


@pytest.mark.parametrize(
    "metric,raw,stored",
    [
        (metric, raw, stored)
        for metric, units in PRE_P03_UNITS.items()
        for raw, stored in units.items()
    ],
)
def test_frozen_legacy_declared_units_remain_accepted(metric, raw, stored):
    m = row(MetricType(metric), raw)
    c = cipher(m)
    write_measurement_value(
        c, m, reading=MeasurementValue(_value(metric, stored), None, None), mode="ingest"
    )
    assert m.unit == stored
    assert decrypt_measurement(c, m).canonical_status == "ready"


@pytest.mark.parametrize("metric", list(PRE_P03_UNITS) + ["other"])
def test_legacy_open_unit_policy_is_preserved_for_archive(metric):
    m = row(MetricType(metric), "unrecognised unit")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(12, None, None), mode="archive")
    assert m.unit == "unrecognised unit"
    assert decrypt_measurement(c, m).canonical_status == (
        "custom" if metric == "other" else "unconvertible"
    )
