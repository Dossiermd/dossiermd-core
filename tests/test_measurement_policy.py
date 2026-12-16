"""Pure policy vectors; client counterparts consume measurement_summary_policy_v1.json."""

import datetime as dt
import json
from pathlib import Path

import pytest

from app.models.measurement import MetricType as M
from app.models.metric_range import MetricRange
from app.services.measurement_policy import (
    _GENERAL,
    PolicyCondition,
    PolicyContext,
    classify_component,
    classify_range,
    component_band_complete,
    metric_normal_range,
    metric_normal_range2,
    policy_context,
    resolve_measurement_policy,
)
from app.services.measurement_units import canonical_unit

TODAY = dt.date(2026, 10, 16)
CONDITION_VECTORS = json.loads(
    (Path(__file__).parent / "fixtures" / "measurement_summary_policy_v1.json").read_text()
)["condition_context"]


@pytest.mark.parametrize("vector", CONDITION_VECTORS["cases"], ids=lambda v: v["id"])
def test_shared_condition_mentions_select_context_and_target(vector):
    fact = PolicyCondition(
        record_type=vector.get("record_type", CONDITION_VECTORS["record_type"]),
        title=vector["title"],
        code_system=vector["code_system"],
        code=vector["code"],
        occurred_on=(
            dt.date.fromisoformat(start)
            if (start := vector.get("occurred_on", CONDITION_VECTORS["occurred_on"]))
            else None
        ),
        ended_on=(
            dt.date.fromisoformat(end)
            if (end := vector.get("ended_on", CONDITION_VECTORS["ended_on"]))
            else None
        ),
        **{
            field: vector[field]
            for field in ("clinical_status", "verification_status")
            if field in vector
        },
    )
    context = policy_context([fact], as_of=dt.date.fromisoformat(CONDITION_VECTORS["as_of"]))
    assert context == PolicyContext(vector["diabetes"], vector["hypertension"])
    policy = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", None, context, custom_metric=None
    )
    # The fixture's range/source are now what the product SUGGESTS; with no personal range
    # nothing is applied (user-owned ranges).
    suggested = policy.suggested_range
    assert [suggested.low, suggested.high] == vector["glucose_range"]
    assert suggested.sources.low == vector["range_source"]
    assert suggested.sources.high == vector["range_source"]
    assert policy.resolved_range.label == "No reference"
    assert [policy.resolved_range.low, policy.resolved_range.high] == [None, None]


@pytest.mark.parametrize(
    ("system", "code", "title", "expected"),
    [
        ("icd10", "E10.9", "Condition", True),
        ("icd10", "E11", "Condition", True),
        ("icd10", "E13.8", "Condition", True),
        ("snomed", "44054006", "Condition", True),
        ("snomed", "46635009", "Condition", True),
        ("snomed", "440540060", "Condition", False),
        ("snomed", "E11", "Condition", False),
        ("icd10", "44054006", "Condition", False),
        # A supplied code owns identity; structured verification owns refutation.
        ("icd10", "E11", "Diabetes ruled out", True),
        (None, None, "T1D", True),
        (None, None, "t2d", True),
        (None, None, "Type 2 DIABETES", True),
        (None, None, "prediabetes", False),
        (None, None, "diabetes insipidus", False),
        (None, None, "antidiabetes", False),
        *[
            (None, None, title, False)
            for title in (
                "No diabetes",
                "Not diabetes",
                "Without diabetes",
                "Denies diabetes",
                "Diabetes ruled out",
                "Family history of diabetes",
                "History of diabetes",
                "Resolved diabetes",
            )
        ],
    ],
)
def test_condition_policy_matches_verified_codes_and_whole_words(system, code, title, expected):
    fact = PolicyCondition("condition", title, system, code, None, None)
    assert policy_context([fact], as_of=TODAY).diabetes is expected


@pytest.mark.parametrize("code", ["I10", "I11.9", "I12", "I13.1", "I15"])
def test_hypertension_icd_codes(code):
    fact = PolicyCondition("condition", "Condition", "icd10", code, None, None)
    assert policy_context([fact], as_of=TODAY).hypertension


@pytest.mark.parametrize(
    ("system", "code", "title", "expected"),
    [
        ("snomed", "59621000", "Condition", True),
        ("snomed", "596210001", "Condition", False),
        ("snomed", "I10", "Condition", False),
        (None, None, "High blood pressure", True),
        (None, None, "HYPERTENSION", True),
        ("icd10", "I10", "No hypertension", True),
    ],
)
def test_hypertension_catalogue_and_aliases(system, code, title, expected):
    fact = PolicyCondition("condition", title, system, code, None, None)
    assert policy_context([fact], as_of=TODAY).hypertension is expected


@pytest.mark.parametrize(
    ("kind", "start", "end"),
    [
        ("family_history", None, None),
        ("condition", None, TODAY),
        ("condition", None, TODAY + dt.timedelta(days=1)),
        ("condition", TODAY + dt.timedelta(days=1), None),
    ],
)
def test_only_current_conditions_enter_context(kind, start, end):
    fact = PolicyCondition(kind, "Diabetes and hypertension", None, None, start, end)
    assert policy_context([fact], as_of=TODAY) == PolicyContext()


@pytest.mark.parametrize("metric", list(M))
def test_every_metric_resolves_in_its_registry_unit(metric):
    unit = "arbitrary" if metric == M.other else canonical_unit(metric)
    p = resolve_measurement_policy(metric, unit, None, PolicyContext(), custom_metric=None)
    assert p.resolved_range.unit == unit
    assert (p.policy_version, p.canonical_version, p.sparse_readings) == (1, 1, 5)
    assert p.resolved_range.target is None
    assert p.resolved_range.sources.target == "none"
    assert p.resolved_range.states.target == "absent"
    # No personal range -> nothing is applied, for every metric.
    assert p.resolved_range.label == "No reference"
    assert p.resolved_range.low is None and p.resolved_range.high is None
    if metric in _GENERAL:
        assert p.suggested_range is not None
        assert p.suggested_range.label == "General reference"
    else:
        assert p.suggested_range is None
    assert set(p.model_dump()) == {
        "policy_version",
        "canonical_version",
        "resolved_range",
        "suggested_range",
        "cumulative",
        "sparse_readings",
        "prompts",
        "suppressed",
        "consensus_bands",
    }


def test_partial_bp_override_is_personal_only_and_the_rest_is_a_suggestion():
    override = MetricRange(metric_type=M.blood_pressure, unit="mmHg", high=130)
    p = resolve_measurement_policy(
        M.blood_pressure, "mmHg", override, PolicyContext(), custom_metric=None
    )
    r = p.resolved_range
    assert (r.low, r.high, r.value2_low, r.value2_high) == (None, 130, None, None)
    assert (r.sources.low, r.sources.high, r.sources.value2_high) == ("none", "personal", "none")
    assert r.label == "Personal target"
    assert r.hi_inclusive and not r.lo_inclusive and not r.lo2_inclusive and not r.hi2_inclusive
    # The suggestion fills only what the person has not set.
    s = p.suggested_range
    assert (s.low, s.high, s.value2_low, s.value2_high) == (90, None, 60, 80)
    assert (s.sources.low, s.sources.high, s.sources.value2_high) == ("general", "none", "general")
    # One edge: only the outside direction is reported, never "normal".
    assert classify_range(131, 50, r) == "high"
    assert classify_range(110, 70, r) is None
    assert classify_range(110, 70, r, paired=True) is None
    assert classify_range(131, None, r, paired=True) == "high"


def test_personal_glucose_edge_converts_and_a_condition_suggestion_is_not_applied():
    override = MetricRange(metric_type=M.blood_glucose, unit="mg/dL", low=90.091)
    p = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", override, PolicyContext(diabetes=True), custom_metric=None
    )
    assert (p.resolved_range.low, p.resolved_range.high) == (5, None)
    assert p.resolved_range.sources.low == "personal"
    assert p.resolved_range.sources.high == "none"
    assert (p.suggested_range.low, p.suggested_range.high) == (None, 10)
    assert p.suggested_range.sources.low == "none"
    assert p.suggested_range.sources.high == "condition"
    assert p.suggested_range.label == "Condition-based target"


def test_condition_suggestion_for_a_diabetic_person_is_not_applied():
    p = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", None, PolicyContext(diabetes=True), custom_metric=None
    )
    assert p.resolved_range.label == "No reference"
    assert (p.resolved_range.low, p.resolved_range.high) == (None, None)
    assert (p.suggested_range.low, p.suggested_range.high) == (3.9, 10)
    assert p.suggested_range.label == "Condition-based target"
    assert p.suppressed == []  # no-reference is not a failure
    assert classify_component(5, p.resolved_range, field="value") is None


def test_glucose_high_only_reports_high_never_normal():
    override = MetricRange(metric_type=M.blood_glucose, unit="mmol/L", high=10)
    r = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", override, PolicyContext(), custom_metric=None
    ).resolved_range
    assert classify_component(3.4, r, field="value") is None
    assert classify_component(10, r, field="value") is None
    assert classify_component(12, r, field="value") == "high"
    assert not component_band_complete(r, field="value")


def test_complete_personal_band_keeps_the_three_way_verdict():
    override = MetricRange(metric_type=M.blood_glucose, unit="mmol/L", low=4, high=8)
    r = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", override, PolicyContext(), custom_metric=None
    ).resolved_range
    assert [classify_component(v, r, field="value") for v in (3.9, 4, 8, 8.1)] == [
        "low",
        "normal",
        "normal",
        "high",
    ]
    assert component_band_complete(r, field="value")


def test_blood_pressure_within_needs_both_pairs():
    sys_only = MetricRange(metric_type=M.blood_pressure, unit="mmHg", low=90, high=120)
    r = resolve_measurement_policy(
        M.blood_pressure, "mmHg", sys_only, PolicyContext(), custom_metric=None
    ).resolved_range
    # 125/100: systolic is above its high -> "high"; never "normal".
    assert classify_range(125, 100, r, paired=True) == "high"
    # 110/70 sits inside the systolic pair but the diastolic pair is not the person's: no verdict.
    assert classify_range(110, 70, r, paired=True) is None
    both = MetricRange(
        metric_type=M.blood_pressure, unit="mmHg", low=90, high=120, value2_low=60, value2_high=80
    )
    r2 = resolve_measurement_policy(
        M.blood_pressure, "mmHg", both, PolicyContext(), custom_metric=None
    ).resolved_range
    assert classify_range(110, 70, r2, paired=True) == "normal"
    assert classify_range(110, None, r2, paired=True) is None
    assert classify_range(110, 90, r2, paired=True) == "high"
    # Diastolic-only pair: a high diastolic is reported, an in-band one is not "normal".
    dia_only = MetricRange(metric_type=M.blood_pressure, unit="mmHg", value2_low=60, value2_high=80)
    r3 = resolve_measurement_policy(
        M.blood_pressure, "mmHg", dia_only, PolicyContext(), custom_metric=None
    ).resolved_range
    assert classify_range(110, 90, r3, paired=True) == "high"
    assert classify_range(110, 70, r3, paired=True) is None


@pytest.mark.parametrize(
    ("name", "expected"), [("Water intake", True), ("Mood", False), (None, False)]
)
def test_custom_policy_uses_series_name_without_an_override(name, expected):
    p = resolve_measurement_policy(M.other, "units", None, PolicyContext(), custom_metric=name)
    assert p.cumulative is expected


@pytest.mark.parametrize("field", ["low", "high", "target", "value2_low", "value2_high"])
def test_unreadable_personal_component_stops_only_its_fallback(field):
    override = MetricRange(metric_type=M.blood_pressure, unit="cups", **{field: 4})
    p = resolve_measurement_policy(
        M.blood_pressure, "mmHg", override, PolicyContext(), custom_metric=None
    )
    r = p.resolved_range
    assert getattr(r, field) is None
    assert getattr(r.states, field) == "unavailable"
    assert getattr(r.sources, field) == "personal"
    if field == "target":
        # No usable edge at all (and no fallback): nothing to judge against.
        assert classify_range(110, 70, r) is None
    else:
        affected = "value2" if field.startswith("value2") else "value"
        assert classify_component(110, r, field=affected) is None
        assert classify_range(110, 70, r) is None
        assert {s.feature for s in p.suppressed if s.component == affected} >= {
            "range_shares",
            "distributions",
            "verdicts",
        }
        assert all(s.reason == "reference_unavailable" for s in p.suppressed)


def test_unreadable_personal_edge_is_not_an_absent_bound():
    override = MetricRange(metric_type=M.blood_glucose, unit="cups", low=4)
    p = resolve_measurement_policy(
        M.blood_glucose, "mmol/L", override, PolicyContext(), custom_metric=None
    )
    r = p.resolved_range
    assert (r.low, r.states.low, r.sources.low) == (None, "unavailable", "personal")
    # The other edge is NOT borrowed from the general reference any more.
    assert (r.high, r.states.high, r.sources.high) == (None, "absent", "none")
    assert classify_component(5, r, field="value") is None
    assert classify_range(5, None, r) is None


def test_intentionally_absent_bound_stays_open():
    override = MetricRange(metric_type=M.other, custom_metric="Mood", unit="score", low=2)
    p = resolve_measurement_policy(
        M.other, "score", override, PolicyContext(), custom_metric="Mood"
    )
    assert p.resolved_range.states.high == "absent"
    assert not p.resolved_range.hi_inclusive
    # Open high edge: below the low is "low", but in-between is no verdict.
    assert classify_component(3, p.resolved_range, field="value") is None
    assert classify_component(1, p.resolved_range, field="value") == "low"


@pytest.mark.parametrize("numeric", [False, True])
def test_hypertension_prompt_ignores_favourite_only_override(numeric):
    override = MetricRange(
        metric_type=M.blood_pressure, unit="mmHg", favorite=True, high=130 if numeric else None
    )
    p = resolve_measurement_policy(
        M.blood_pressure, "mmHg", override, PolicyContext(hypertension=True), custom_metric=None
    )
    assert bool(p.prompts) is (not numeric)
    if not numeric:
        assert p.prompts[0].model_dump() == {
            "code": "set_personal_bp_target",
            "text": "Set a personal blood pressure target with your clinician.",
            "action": "edit_metric_range",
        }
        assert (
            p.resolved_range.low,
            p.resolved_range.high,
            p.resolved_range.value2_low,
            p.resolved_range.value2_high,
        ) == (None, None, None, None)
        assert (
            p.suggested_range.low,
            p.suggested_range.high,
            p.suggested_range.value2_low,
            p.suggested_range.value2_high,
        ) == (90, 120, 60, 80)


@pytest.mark.parametrize(
    ("metric", "unit", "expected"),
    [
        (M.blood_glucose, "mg/dL", (70.27098, 140.54196)),
        (M.blood_glucose, "mg / dl", (70.27098, 140.54196)),
        (M.temperature, "°F", (96.98, 98.96)),
        (M.blood_glucose, None, (3.9, 7.8)),
    ],
)
def test_general_reference_helpers_convert_canonical_edges(metric, unit, expected):
    assert metric_normal_range(metric, unit) == pytest.approx(expected)


def test_unsupported_general_units_and_secondary_conversion():
    assert metric_normal_range(M.temperature, "cups") is None
    assert metric_normal_range(M.heart_rate, "cups") is None
    assert metric_normal_range2(M.blood_pressure) == (60, 80)
    assert metric_normal_range2(M.blood_pressure, "kPa") == pytest.approx(
        (60 / 7.50062, 80 / 7.50062)
    )


@pytest.mark.parametrize(
    ("metric", "unit", "edges", "component"),
    [
        (M.blood_glucose, "mmol/L", {"low": 10, "high": 7.8}, "value"),
        (M.blood_pressure, "mmHg", {"low": 90, "high": 80}, "value"),
        (M.blood_pressure, "mmHg", {"value2_low": 90, "value2_high": 80}, "value2"),
    ],
)
def test_inverted_personal_range_is_never_interpreted(metric, unit, edges, component):
    from app.services.hubs.metrics import effective_band

    override = MetricRange(metric_type=metric, unit=unit, **edges)
    policy = resolve_measurement_policy(metric, unit, override, PolicyContext(), custom_metric=None)
    r = policy.resolved_range
    # Each edge converted successfully; retain its source and value without
    # reinterpreting an inverted interval as a valid/open reference.
    for field, value in edges.items():
        assert getattr(r, field) == value
        assert getattr(r.states, field) == "available"
        assert getattr(r.sources, field) == "personal"
    assert classify_component(100, r, field=component) is None
    assert classify_range(180, 70, r) is None
    assert effective_band(metric, unit, override) is None
    assert {x.feature for x in policy.suppressed if x.component == component} == {
        "range_shares",
        "distributions",
        "verdicts",
    }
