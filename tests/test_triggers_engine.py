"""Golden-vector tests for the deterministic trigger engine (pure core, no DB).

Constructs synthetic attack + exposure series with a KNOWN planted association and asserts
the engine (a) gates before enough attacks, (b) flags the planted trigger as "strong", (c)
does NOT over-flag a null feature (FDR working), and (d) marks a barely-observed feature
"insufficient". Also pins the statistical primitives.
"""

from __future__ import annotations

import datetime

from app.services import triggers as T
from app.services.condition_pack_catalog import CheckinField, ConditionPack, Feature

WINDOW = (datetime.date(2025, 1, 1), datetime.date(2025, 6, 30))


def _pack(min_attacks: int = 10) -> ConditionPack:
    return ConditionPack(
        key="test",
        label="Test",
        symptom_kinds=("x",),
        checkin_fields=(CheckinField("alcohol", "Alcohol", "toggle"),),
        features=(
            Feature("alcohol", "Alcohol", "checkin_toggle", "binary", "present", "alcohol"),
            Feature("noise", "Noise", "checkin_toggle", "binary", "present", "noise"),
            Feature("rare", "Rare", "checkin_toggle", "binary", "present", "rare"),
        ),
        lag_days=(0, 1),
        min_attacks=min_attacks,
    )


def _all_days() -> list[datetime.date]:
    start, end = WINDOW
    return [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]


def _attacks(n: int) -> set[datetime.date]:
    # n attacks spaced 12 days apart, starting well inside the window (room for referents).
    base = datetime.date(2025, 2, 1)
    return {base + datetime.timedelta(days=12 * i) for i in range(n)}


def _series(attacks: set[datetime.date]) -> dict:
    days = _all_days()
    # alcohol: exposed the day before each attack (lag 1), never otherwise → strong planted OR.
    alcohol = dict.fromkeys(days, 0.0)
    for d in attacks:
        alcohol[d - datetime.timedelta(days=1)] = 1.0
    # noise: exposed on ~1/3 of days on a 13-day cycle — coprime to the 12-day attack spacing
    # AND the 7-day referent offset, so exposure is phase-independent of the design → OR ≈ 1
    # (must NOT be flagged; this is the FDR/null control).
    noise = {d: (1.0 if d.toordinal() % 13 < 4 else 0.0) for d in days}
    # rare: exposed on only two days total → too few exposed observations → "insufficient".
    rare = dict.fromkeys(days, 0.0)
    rare[datetime.date(2025, 3, 3)] = 1.0
    rare[datetime.date(2025, 3, 10)] = 1.0
    return {"alcohol": alcohol, "noise": noise, "rare": rare}


def test_gate_locks_before_min_attacks():
    attacks = _attacks(6)
    res = T.analyze_pack(_pack(min_attacks=10), attacks, _series(attacks), WINDOW)
    assert res["status"] == "locked"
    assert res["attacks_logged"] == 6
    assert res["attacks_needed"] == 10
    assert res["findings"] == []


def test_planted_trigger_is_strong_and_null_is_not():
    attacks = _attacks(14)
    res = T.analyze_pack(_pack(min_attacks=10), attacks, _series(attacks), WINDOW)
    assert res["status"] == "ready"
    assert res["attacks_logged"] == 14
    by_feature = {f["feature"]: f for f in res["findings"]}

    # The planted trigger: strong tier, OR well above 1.
    assert by_feature["alcohol"]["tier"] == "strong"
    assert by_feature["alcohol"]["odds_ratio"] > 2.0
    assert by_feature["alcohol"]["n_case_exposed"] == 14  # every attack's pre-window was exposed

    # The null feature must NOT be flagged strong (FDR + effect-size floors doing their job).
    assert by_feature["noise"]["tier"] in ("none", "possible")
    assert by_feature["noise"]["tier"] != "strong"

    # The barely-observed feature is honestly marked insufficient (no odds ratio).
    assert by_feature["rare"]["tier"] == "insufficient"
    assert by_feature["rare"]["odds_ratio"] is None

    # Strong findings sort first.
    assert res["findings"][0]["feature"] == "alcohol"


def test_percentile_interpolates():
    assert T._percentile([10, 20, 30, 40], 50) == 25.0
    assert T._percentile([10, 20, 30, 40], 0) == 10.0
    assert T._percentile([10, 20, 30, 40], 100) == 40.0
    assert T._percentile([5], 25) == 5.0


def test_odds_ratio_direction_and_haldane():
    # Strong positive association: exposure common in cases, rare in referents.
    hi = T._or_stats(a=12, b=1, c=2, d=40)
    assert hi.odds_ratio > 1 and hi.p_value < 0.05
    # No association → OR near 1, not significant.
    flat = T._or_stats(a=5, b=5, c=20, d=20)
    assert 0.5 < flat.odds_ratio < 2.0 and flat.p_value > 0.05
    # Zero cells don't blow up (Haldane–Anscombe).
    z = T._or_stats(a=8, b=0, c=0, d=30)
    assert z.odds_ratio > 1 and z.odds_ratio < float("inf")


def _its_pack() -> ConditionPack:
    return ConditionPack(
        key="med",
        label="Med",
        symptom_kinds=("dose_change",),
        checkin_fields=(),
        features=(
            Feature("focus", "Focus", "measurement", "continuous", "high", "other:focus"),
            Feature("mood", "Mood", "measurement", "continuous", "high", "other:mood"),
            Feature("sparse", "Sparse", "measurement", "continuous", "high", "other:sparse"),
        ),
        lag_days=(0,),
        min_attacks=1,
        analysis_mode="interrupted_time_series",
    )


def test_interrupted_time_series_detects_before_after_shift():
    change = datetime.date(2025, 3, 15)
    days = _all_days()

    def around(base_before: float, base_after: float) -> dict:
        out = {}
        for d in days:
            if change - datetime.timedelta(days=28) <= d < change:
                out[d] = base_before + (0.1 if d.toordinal() % 2 else -0.1)
            elif change < d <= change + datetime.timedelta(days=28):
                out[d] = base_after + (0.1 if d.toordinal() % 2 else -0.1)
        return out

    series = {
        "focus": around(3.0, 4.5),  # clear improvement after the change
        "mood": around(4.0, 4.0),  # unchanged
        "sparse": {change - datetime.timedelta(days=1): 3.0},  # too few points either side
    }
    res = T.analyze_its(_its_pack(), {change}, series, WINDOW, change_label="Sertraline 50→100 mg")
    assert res["status"] == "ready"
    assert res["mode"] == "interrupted_time_series"
    assert res["change_at"] == change
    assert res["change_label"] == "Sertraline 50→100 mg"
    by = {f["feature"]: f for f in res["findings"]}
    assert by["focus"]["tier"] == "strong"
    assert by["focus"]["before"] == 3.0 and by["focus"]["after"] == 4.5
    assert by["focus"]["delta"] == 1.5
    assert by["mood"]["tier"] == "none" and abs(by["mood"]["delta"]) < 0.2
    assert by["sparse"]["tier"] == "insufficient" and by["sparse"]["delta"] is None


def test_its_locks_with_no_change_event():
    res = T.analyze_its(_its_pack(), set(), {}, WINDOW)
    assert res["status"] == "locked"
    assert res["attacks_logged"] == 0 and res["findings"] == []


def test_benjamini_hochberg_controls_discoveries():
    # One tiny p among many large ones → only the tiny one survives at q=0.1.
    pvals = [0.001, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]
    sig = T._benjamini_hochberg(pvals, 0.1)
    assert sig[0] is True
    assert sum(sig) == 1
    # All large → none significant.
    assert not any(T._benjamini_hochberg([0.3, 0.4, 0.5], 0.1))


# --- metric-spec resolution after the wearable-metric promotion ------------------------
# Regression: HRV / resting HR / VO2max / calories were promoted out of the `other:` custom
# namespace into first-class MetricType values and an earlier migration relabelled the rows. A pack
# feature still spelling its metric `other:hrv` would query (other, "hrv"), match nothing, and
# silently drop that exposure from the analysis — no error, just a trigger that never fires.


def test_measurement_spec_folds_promoted_legacy_names():
    from app.models.measurement import MetricType

    for legacy, expected in [
        ("other:hrv", MetricType.hrv),
        ("other:hrv_rmssd", MetricType.hrv),
        ("other:hrv_sdnn", MetricType.hrv_sdnn),
        ("other:resting_heart_rate", MetricType.resting_heart_rate),
        ("other:vo2max", MetricType.vo2max),
        ("other:calories_burned", MetricType.calories_burned),
    ]:
        mtype, custom = T._measurement_spec(legacy)
        assert mtype == expected, legacy
        assert custom is None, f"{legacy} must not keep a custom_metric"


def test_measurement_spec_leaves_genuinely_custom_and_first_class_alone():
    from app.models.measurement import MetricType

    assert T._measurement_spec("other:mood") == (MetricType.other, "mood")
    assert T._measurement_spec("steps") == (MetricType.steps, None)
    assert T._measurement_spec("hrv") == (MetricType.hrv, None)


def test_no_shipped_pack_feature_uses_a_stale_promoted_key():
    """The definitions themselves must use the new spelling — the fold above is a safety net,
    not a licence to leave them stale."""
    from app.models.measurement import PROMOTED_CUSTOM_METRICS
    from app.services.condition_pack_catalog import CATALOG

    stale = [
        f"{pack.key}.{f.key}={f.metric}"
        for pack in CATALOG.values()
        for f in pack.features
        if f.metric
        and f.metric.startswith("other:")
        and f.metric.split(":", 1)[1].lower() in PROMOTED_CUSTOM_METRICS
    ]
    assert stale == []
