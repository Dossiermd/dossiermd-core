import json
import math
import statistics
from pathlib import Path

import pytest

from app.models.measurement import MetricType
from app.services.measurement_units import (
    MEASUREMENT_REGISTRY,
    MeasurementRefusal,
    convert_metric_value,
    measurement_registry_descriptor,
    prepare_measurement_value,
    within_hard_bounds,
)

# MEASUREMENT_UNIT_VECTORS_V1_BEGIN
MEASUREMENT_UNIT_VECTORS_V1 = r"""
[
  ["U01","blood_glucose",90.091,"mg/dL","mmol/L","value",null,5],
  ["U02","blood_glucose",180.182,"MG/DL","mmol/L","value",null,10],
  ["U03","blood_glucose",5,"mmol/L","mg/dL","value",null,90.091],
  ["U04","blood_glucose",5.40546,"mg/dL","mmol/L","value",null,0.3],
  ["U05","blood_glucose",1081.092,"mg/dL","mmol/L","value",null,60],
  ["U06","blood_glucose",6.2,"","mmol/L","value",null,6.2],
  ["U07","blood_glucose",6.2,null,"mmol/L","value",null,6.2],
  ["U08","blood_glucose",90.091," mg / dl ","mmol/L","value",null,5],
  ["U09","weight",1000,"g","kg","value",null,1],
  ["U10","weight",10,"lbs","kg","value",null,4.5359237],
  ["U11","weight",2,"Kilogrammes","kg","value",null,2],
  ["U12","height",1750,"mm","cm","value",null,175],
  ["U13","blood_pressure",16,"kPa","mmHg","value",null,120.00992],
  ["U14","screen_time",2,"hours","min","value",null,120],
  ["U15","active_calories",418.4,"kJ","kcal","value",null,100],
  ["U16","temperature",98.6,"deg F","°C","value",null,37],
  ["U17","temperature",25,"°C","°F","value",null,77],
  ["U18","temperature",5,"°C","°F","spread",null,9],
  ["U19","temperature",50,"°C","°F","total",2,154],
  ["U20","temperature",154,"°F","°C","total",2,50],
  ["U21","temperature",0,"°C","°F","total",0,0],
  ["U22","temperature",50,"°C","°F","total",null,null],
  ["U23","inr",1.2,"  ","","value",null,1.2],
  ["U24","cigarettes",4,"/day","/day","value",null,4],
  ["U25","alcohol_units",2,"drinks","units","value",null,null],
  ["U26","heart_rate",60,"/min","bpm","value",null,null],
  ["U27","respiratory_rate",12,"bpm","/min","value",null,null],
  ["U28","weight",5,"constructor","kg","value",null,null],
  ["U29","weight",5,"kg","cm","value",null,null],
  ["U30","weight",0,"zzz","kg","value",null,null],
  ["U31","other",-2,"cups","cups","value",null,-2],
  ["U32","other",2,"kg","lb","value",null,null]
]
"""

# MEASUREMENT_UNIT_VECTORS_V1_END


@pytest.mark.parametrize("row", json.loads(MEASUREMENT_UNIT_VECTORS_V1))
def test_shared_vectors(row):
    ident, metric, value, source, target, kind, count, expected = row
    result = convert_metric_value(MetricType(metric), value, source, target, kind=kind, count=count)
    assert result.status == ("unsupported" if expected is None else "ok"), ident
    if expected is not None:
        assert result.value == pytest.approx(expected, rel=1e-12, abs=1e-12), ident


def test_registry_complete_snapshot():
    doc = measurement_registry_descriptor()
    assert doc["registry_version"] == 1
    assert set(doc["metrics"]) == {m.value for m in MetricType if m != MetricType.other}
    assert len(doc["metrics"]) == 24
    assert doc["metrics"]["inr"]["canonical_unit"] == ""
    assert doc["metrics"]["hrv"]["dimension"] != doc["metrics"]["hrv_sdnn"]["dimension"]
    assert json.loads(json.dumps(doc, allow_nan=False)) == doc
    assert doc == json.loads(Path("tests/fixtures/measurement_registry_v1.json").read_text())


@pytest.mark.parametrize("value", [5.40546, 1081.092])
def test_inclusive_glucose_endpoints(value):
    p = prepare_measurement_value(MetricType.blood_glucose, value, None, "mg/dL")
    assert (p.canonical_status, p.entered_value, p.entered_unit) == ("ready", value, "mg/dL")


@pytest.mark.parametrize("value", [5.4054599, 1081.0920001])
def test_outside_glucose_endpoints(value):
    with pytest.raises(MeasurementRefusal) as exc:
        prepare_measurement_value(MetricType.blood_glucose, value, None, "mg/dL")
    assert exc.value.detail["code"] == "measurement_value_out_of_bounds"
    assert exc.value.detail["min"] == pytest.approx(5.40546)
    assert exc.value.detail["max"] == pytest.approx(1081.092)
    assert "value" not in exc.value.detail


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("metric,unit", [(MetricType.other, "widgets"), (MetricType.weight, "kg")])
def test_non_finite_refusal(metric, unit, value):
    with pytest.raises(MeasurementRefusal) as exc:
        prepare_measurement_value(metric, value, None, unit)
    assert exc.value.detail["field"] == "value"


def test_raw_alias_provenance_and_custom():
    p = prepare_measurement_value(MetricType.weight, 2, None, " Kilogrammes ")
    assert (p.entered_unit, p.canonical_value, p.canonical_unit) == (" Kilogrammes ", 2, "kg")
    p = prepare_measurement_value(MetricType.other, -2, None, "cups")
    assert (p.canonical_status, p.canonical_value, p.canonical_unit) == ("custom", None, None)


@pytest.mark.parametrize("count", [None, -1, 1.5, math.inf, math.nan])
def test_total_requires_count(count):
    assert (
        convert_metric_value(MetricType.weight, 1, "kg", "kg", kind="total", count=count).status
        == "unsupported"
    )


@pytest.mark.parametrize("unit", ["zzz", "__proto__", "toString", "constructor"])
def test_unknown_identity_is_not_a_conversion(unit):
    assert convert_metric_value(MetricType.weight, 5, unit, unit).status == "unsupported"
    assert not within_hard_bounds(MetricType.weight, 5, unit)


def test_secondary_limits_and_possible_urgent_values():
    with pytest.raises(MeasurementRefusal) as exc:
        prepare_measurement_value(MetricType.blood_pressure, 16, 40, "kPa")
    assert exc.value.detail["field"] == "value2"
    assert exc.value.detail["max"] == pytest.approx(220 / 7.50062)
    prepare_measurement_value(MetricType.blood_glucose, 999, None, "mg/dL")
    prepare_measurement_value(MetricType.temperature, 106.7, None, "°F")


def test_every_permitted_alias_and_endpoint():
    for metric, d in MEASUREMENT_REGISTRY.items():
        b = d.bounds
        for alias, unit in d.aliases.items():
            c = d.scale_offset[unit]
            entered = ((b.soft_min + b.soft_max) / 2 - c.offset) / c.scale
            p = prepare_measurement_value(metric, entered, None, alias)
            assert p.canonical_value == pytest.approx((b.soft_min + b.soft_max) / 2)
        for unit, c in d.scale_offset.items():
            for endpoint in [b.hard_min, b.hard_max]:
                assert within_hard_bounds(
                    metric, (1 / c.scale) * endpoint - c.offset / c.scale, unit
                )


def test_clinical_fixture_independent_oracle():
    f = json.loads(Path("tests/fixtures/clinical_correctness.json").read_text())
    values = []
    for row in f["readings"]:
        p = prepare_measurement_value(MetricType.blood_glucose, row["value"], None, row["unit"])
        assert p.canonical_value == pytest.approx(row["expected_canonical_value"], abs=1e-12)
        values.append(p.canonical_value)
    assert statistics.mean(values) == pytest.approx(f["expected"]["mean"])
    assert statistics.pstdev(values) == pytest.approx(f["expected"]["sd_population"])


# Wire literals from HealthConnectManager.kt / HealthKitManager.swift (amendment 4).
# HealthKit's internal count()/count per minute units are sent as steps/bpm, not
# count/count/min. Keep custom names too: several phone metrics still use `other`.
PHONE_SENDER_SAMPLES = [
    ("heart_rate", 70, "bpm"),
    ("resting_heart_rate", 60, "bpm"),
    ("weight", 70, "kg"),
    ("height", 170, "cm"),
    ("blood_pressure", 120, "mmHg"),
    ("oxygen_saturation", 98, "%"),
    ("temperature", 37, "°C"),
    ("respiratory_rate", 12, "/min"),
    ("blood_glucose", 5, "mmol/L"),
    ("hrv", 40, "ms"),
    ("hrv_sdnn", 40, "ms"),
    ("steps", 100, "steps"),
    ("calories_burned", 100, "kcal"),
    ("active_calories", 100, "kcal"),
    ("vo2max", 40, "mL/kg/min"),
]
PHONE_CUSTOM_SENDER_SAMPLES = [
    ("resting_heart_rate", 60, "bpm"),
    ("hrv", 40, "ms"),
    ("hrv_sdnn", 40, "ms"),
    ("vo2max", 40, "mL/kg/min"),
    ("active_calories", 100, "kcal"),
    ("calories_burned", 100, "kcal"),
    ("body_fat", 20, "%"),
    ("sleep", 6, "h"),
    ("exercise", 30, "min"),
    ("distance", 1, "km"),
    ("floors", 2, "floors"),
    ("hydration", 2, "L"),
    ("bmr", 1500, "kcal/day"),
]


@pytest.mark.parametrize(
    "metric,value,unit",
    PHONE_SENDER_SAMPLES
    + [("other", value, unit) for _, value, unit in PHONE_CUSTOM_SENDER_SAMPLES],
)
def test_phone_sender_units(metric, value, unit):
    assert prepare_measurement_value(MetricType(metric), value, None, unit).canonical_status == (
        "custom" if metric == "other" else "ready"
    )
