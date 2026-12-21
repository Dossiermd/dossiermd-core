"""Condition-pack catalog — the ONE place a trigger/pattern-finder condition is defined.

Mirrors ``questionnaire_catalog.py``: frozen dataclasses are the single source of truth, a
``CATALOG`` dict keys them by condition, and ``catalog_payload()`` serialises them to plain
dicts served read-only to the clients (which render the check-in + surface the pack
generically, never hardcoding a condition). Adding a condition = one ``ConditionPack``
constant + one line in ``CATALOG`` — no migration.

A pack declares:
* ``symptom_kinds`` — the ``Episode.kind`` values counted as *attacks* (the case series).
* ``features`` — the candidate exposures the engine tests for association, each pointing at
  an existing data source (sleep / measurement / cycle) or a daily check-in field by key
  (the ``intake_catalog`` "reference by key, don't redeclare" trick).
* ``checkin_fields`` — the ruthlessly-capped daily check-in (a 1–5 scale + a few toggles).
* ``lag_days`` — the pre-attack exposure windows to test (0 = 0–24h, 1 = 24–48h, …).
* ``min_attacks`` — no results are shown before this many attacks (the honesty gate).

The engine (``app/services/triggers.py``) consumes this config; it never hardcodes a
condition. Weather features are declared here too but degrade gracefully when the (opt-in)
weather pipeline hasn't populated data.
"""

from __future__ import annotations

from dataclasses import dataclass

# --- Feature sources --------------------------------------------------------
# Where the engine reads a candidate exposure from. Each maps to a decrypted series the
# engine already knows how to assemble per day.
SRC_SLEEP = "sleep"  # SleepEntry payload, e.g. duration_min
SRC_MEASUREMENT = "measurement"  # a Measurement series (metric_type or "other:<custom>")
SRC_CHECKIN_SCALE = "checkin_scale"  # a 1–5 DailyCheckin scale (e.g. stress)
SRC_CHECKIN_TOGGLE = "checkin_toggle"  # a boolean DailyCheckin toggle (e.g. alcohol)
SRC_CYCLE = "cycle"  # a CycleLog-derived flag (e.g. menstruation day)
SRC_WEATHER = "weather"  # a WeatherObservation-derived value (e.g. 48h pressure delta)


@dataclass(frozen=True)
class Feature:
    """One candidate exposure the engine tests for association with attacks."""

    key: str  # stable id, unique within a pack
    label: str  # human label for the *exposed* state, e.g. "Short sleep"
    source: str  # one of the SRC_* constants
    kind: str  # "continuous" | "binary"
    direction: str  # "low" | "high" (continuous tail) | "present" (binary)
    metric: str | None = (
        None  # for measurement: metric_type or "other:<custom>"; else the field key
    )
    # For continuous features: the person's own percentile that marks the exposed tail
    # (dichotomise at *your* 25th/75th, never a population cutoff). None for binary.
    percentile: float | None = None


@dataclass(frozen=True)
class CheckinField:
    """One field in the daily check-in. `kind` is "scale" (1–5) or "toggle" (boolean)."""

    key: str
    label: str
    kind: str  # "scale" | "toggle"


@dataclass(frozen=True)
class ConditionPack:
    key: str
    label: str
    symptom_kinds: tuple[str, ...]
    checkin_fields: tuple[CheckinField, ...]
    features: tuple[Feature, ...]
    lag_days: tuple[int, ...] = (0, 1)  # 0–24h and 24–48h before onset
    min_attacks: int = 10
    analysis_mode: str = "case_crossover"
    disclaimer: str = (
        "Patterns are shown as associations, never causes — a pattern can be a warning sign "
        "(prodrome) rather than a trigger. Discuss anything you find with your clinician."
    )


# --- The catalog ------------------------------------------------------------

_MIGRAINE = ConditionPack(
    key="migraine",
    label="Migraine",
    symptom_kinds=("migraine", "headache"),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("alcohol", "Alcohol", "toggle"),
        CheckinField("skipped_meals", "Skipped meals", "toggle"),
        CheckinField("dehydration", "Dehydrated", "toggle"),
        CheckinField("bright_light", "Bright light / screens", "toggle"),
        CheckinField("suspect_food", "Suspect food", "toggle"),
    ),
    features=(
        Feature(
            "sleep_duration", "Short sleep", SRC_SLEEP, "continuous", "low", "duration_min", 25
        ),
        Feature("hrv", "Low HRV", SRC_MEASUREMENT, "continuous", "low", "hrv", 25),
        Feature(
            "resting_hr",
            "High resting HR",
            SRC_MEASUREMENT,
            "continuous",
            "high",
            "resting_heart_rate",
            75,
        ),
        Feature("activity", "High activity", SRC_MEASUREMENT, "continuous", "high", "steps", 75),
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
        Feature("alcohol", "Alcohol", SRC_CHECKIN_TOGGLE, "binary", "present", "alcohol"),
        Feature(
            "skipped_meals",
            "Skipped meals",
            SRC_CHECKIN_TOGGLE,
            "binary",
            "present",
            "skipped_meals",
        ),
        Feature(
            "dehydration", "Dehydration", SRC_CHECKIN_TOGGLE, "binary", "present", "dehydration"
        ),
        Feature(
            "suspect_food", "Suspect food", SRC_CHECKIN_TOGGLE, "binary", "present", "suspect_food"
        ),
        Feature("menstruation", "Menstruation", SRC_CYCLE, "binary", "present", "menstruation"),
        # Weather features — populated only when the opt-in weather pipeline is enabled; the
        # engine skips a feature with no data, so these degrade gracefully.
        Feature(
            "pressure_drop",
            "Falling barometric pressure",
            SRC_WEATHER,
            "continuous",
            "low",
            "pressure_delta_48h",
            25,
        ),
    ),
    lag_days=(0, 1),
    min_attacks=10,
)


_PERIMENOPAUSE = ConditionPack(
    key="perimenopause",
    label="Perimenopause",
    symptom_kinds=("hot_flush", "night_sweat"),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("alcohol", "Alcohol", "toggle"),
        CheckinField("caffeine", "Caffeine", "toggle"),
        CheckinField("spicy_food", "Spicy food", "toggle"),
        CheckinField("poor_sleep", "Poor sleep", "toggle"),
    ),
    features=(
        Feature(
            "sleep_duration", "Short sleep", SRC_SLEEP, "continuous", "low", "duration_min", 25
        ),
        Feature("hrv", "Low HRV", SRC_MEASUREMENT, "continuous", "low", "hrv", 25),
        Feature(
            "resting_hr",
            "High resting HR",
            SRC_MEASUREMENT,
            "continuous",
            "high",
            "resting_heart_rate",
            75,
        ),
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
        Feature("alcohol", "Alcohol", SRC_CHECKIN_TOGGLE, "binary", "present", "alcohol"),
        Feature("caffeine", "Caffeine", SRC_CHECKIN_TOGGLE, "binary", "present", "caffeine"),
        Feature("spicy_food", "Spicy food", SRC_CHECKIN_TOGGLE, "binary", "present", "spicy_food"),
        Feature("poor_sleep", "Poor sleep", SRC_CHECKIN_TOGGLE, "binary", "present", "poor_sleep"),
    ),
    lag_days=(0, 1),
    min_attacks=10,
)

_CHRONIC_PAIN = ConditionPack(
    key="chronic_pain",
    label="Chronic pain",
    symptom_kinds=("pain_flare",),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("overexertion", "Overexertion", "toggle"),
        CheckinField("poor_sleep", "Poor sleep", "toggle"),
    ),
    features=(
        # Boom-bust: a big activity day today, a flare 24–48h later.
        Feature("activity", "High activity", SRC_MEASUREMENT, "continuous", "high", "steps", 75),
        Feature(
            "sleep_duration", "Short sleep", SRC_SLEEP, "continuous", "low", "duration_min", 25
        ),
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
        Feature(
            "overexertion", "Overexertion", SRC_CHECKIN_TOGGLE, "binary", "present", "overexertion"
        ),
        Feature("poor_sleep", "Poor sleep", SRC_CHECKIN_TOGGLE, "binary", "present", "poor_sleep"),
        Feature(
            "pressure_drop",
            "Falling barometric pressure",
            SRC_WEATHER,
            "continuous",
            "low",
            "pressure_delta_48h",
            25,
        ),
    ),
    lag_days=(0, 1, 2),  # flares can lag overactivity by up to ~48h
    min_attacks=10,
)


_IBS = ConditionPack(
    key="ibs",
    label="IBS / gut",
    symptom_kinds=("gut_flare",),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("dairy", "Dairy", "toggle"),
        CheckinField("gluten", "Gluten / wheat", "toggle"),
        CheckinField("high_fodmap", "High-FODMAP food", "toggle"),
        CheckinField("caffeine", "Caffeine", "toggle"),
        CheckinField("alcohol", "Alcohol", "toggle"),
        CheckinField("fatty_food", "Fatty / fried food", "toggle"),
    ),
    features=(
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
        Feature(
            "sleep_duration", "Short sleep", SRC_SLEEP, "continuous", "low", "duration_min", 25
        ),
        Feature("dairy", "Dairy", SRC_CHECKIN_TOGGLE, "binary", "present", "dairy"),
        Feature("gluten", "Gluten / wheat", SRC_CHECKIN_TOGGLE, "binary", "present", "gluten"),
        Feature(
            "high_fodmap",
            "High-FODMAP food",
            SRC_CHECKIN_TOGGLE,
            "binary",
            "present",
            "high_fodmap",
        ),
        Feature("caffeine", "Caffeine", SRC_CHECKIN_TOGGLE, "binary", "present", "caffeine"),
        Feature("alcohol", "Alcohol", SRC_CHECKIN_TOGGLE, "binary", "present", "alcohol"),
        Feature(
            "fatty_food",
            "Fatty / fried food",
            SRC_CHECKIN_TOGGLE,
            "binary",
            "present",
            "fatty_food",
        ),
    ),
    lag_days=(0, 1, 2, 3),  # gut transit — a food eaten 1–3 days before can precede a flare
    min_attacks=10,
)


# Med-change uses the interrupted-time-series mode: "attacks" are DOSE-CHANGE events, and the
# features are OUTCOMES (continuous daily series) compared before vs after the change — the
# engine ignores direction/percentile/lags in this mode. Daily self-ratings (focus/mood/energy)
# are logged as custom measurements (other:<name>), like the existing mood check-in card.
_MED_CHANGE = ConditionPack(
    key="med_change",
    label="Medication change",
    symptom_kinds=("dose_change",),
    checkin_fields=(),
    features=(
        Feature("focus", "Focus", SRC_MEASUREMENT, "continuous", "high", "other:focus"),
        Feature("mood", "Mood", SRC_MEASUREMENT, "continuous", "high", "other:mood"),
        Feature("energy", "Energy", SRC_MEASUREMENT, "continuous", "high", "other:energy"),
        Feature("sleep_duration", "Sleep", SRC_SLEEP, "continuous", "high", "duration_min"),
        Feature("hrv", "HRV", SRC_MEASUREMENT, "continuous", "high", "hrv"),
        Feature(
            "resting_hr",
            "Resting HR",
            SRC_MEASUREMENT,
            "continuous",
            "high",
            "resting_heart_rate",
        ),
    ),
    lag_days=(0,),  # unused in interrupted-time-series mode
    min_attacks=1,  # one logged dose change is enough to compare before vs after
    analysis_mode="interrupted_time_series",
    disclaimer=(
        "This describes what followed your doctor's dose change — it never suggests a dose. "
        "'No detectable change' is a valid result. Discuss any change with your prescriber."
    ),
)


# POTS: the distinctive feature is the active-stand test (app/services/stand_test.py); this
# pack is the complementary boom-bust "activity → flare" case-crossover (overactivity/heat/low
# fluids preceding a flare).
_POTS = ConditionPack(
    key="pots",
    label="POTS / dysautonomia",
    symptom_kinds=("pots_flare",),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("overexertion", "Overexertion", "toggle"),
        CheckinField("dehydration", "Dehydrated", "toggle"),
        CheckinField("heat", "Heat exposure", "toggle"),
        CheckinField("low_salt", "Low salt", "toggle"),
        CheckinField("poor_sleep", "Poor sleep", "toggle"),
    ),
    features=(
        Feature("activity", "High activity", SRC_MEASUREMENT, "continuous", "high", "steps", 75),
        Feature(
            "overexertion", "Overexertion", SRC_CHECKIN_TOGGLE, "binary", "present", "overexertion"
        ),
        Feature(
            "dehydration", "Dehydration", SRC_CHECKIN_TOGGLE, "binary", "present", "dehydration"
        ),
        Feature("heat", "Heat exposure", SRC_CHECKIN_TOGGLE, "binary", "present", "heat"),
        Feature("low_salt", "Low salt", SRC_CHECKIN_TOGGLE, "binary", "present", "low_salt"),
        Feature("poor_sleep", "Poor sleep", SRC_CHECKIN_TOGGLE, "binary", "present", "poor_sleep"),
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
    ),
    lag_days=(0, 1, 2),  # boom-bust: overactivity today, a flare 1–2 days later
    min_attacks=10,
    disclaimer=(
        "Patterns are associations, not causes. This organises your own measurements for a "
        "clinician — it is not a diagnosis of POTS or any condition."
    ),
)


# IBD (Crohn's, ulcerative colitis): flares follow inflammation, not food intolerance, so the
# candidates are the exposures IBD guidance names: smoking, NSAID painkillers, missed doses,
# stress and short sleep. Lags reach three days, like the IBS pack.
_IBD = ConditionPack(
    key="ibd",
    label="IBD",
    symptom_kinds=("ibd_flare",),
    checkin_fields=(
        CheckinField("stress", "Stress", "scale"),
        CheckinField("smoked", "Smoked", "toggle"),
        CheckinField("nsaid", "Took ibuprofen, naproxen or aspirin", "toggle"),
        CheckinField("missed_dose", "Missed a medication dose", "toggle"),
        CheckinField("alcohol", "Alcohol", "toggle"),
    ),
    features=(
        Feature("stress", "High stress", SRC_CHECKIN_SCALE, "continuous", "high", "stress", 75),
        Feature(
            "sleep_duration", "Short sleep", SRC_SLEEP, "continuous", "low", "duration_min", 25
        ),
        Feature("smoked", "Smoking", SRC_CHECKIN_TOGGLE, "binary", "present", "smoked"),
        Feature("nsaid", "NSAID painkillers", SRC_CHECKIN_TOGGLE, "binary", "present", "nsaid"),
        Feature(
            "missed_dose", "Missed dose", SRC_CHECKIN_TOGGLE, "binary", "present", "missed_dose"
        ),
        Feature("alcohol", "Alcohol", SRC_CHECKIN_TOGGLE, "binary", "present", "alcohol"),
    ),
    lag_days=(0, 1, 2, 3),
    min_attacks=10,
)


CATALOG: dict[str, ConditionPack] = {
    p.key: p for p in (_MIGRAINE, _PERIMENOPAUSE, _CHRONIC_PAIN, _IBS, _IBD, _MED_CHANGE, _POTS)
}


def get_pack(key: str) -> ConditionPack | None:
    return CATALOG.get(key)


def _feature_payload(f: Feature) -> dict:
    return {
        "key": f.key,
        "label": f.label,
        "source": f.source,
        "kind": f.kind,
        "direction": f.direction,
        "metric": f.metric,
        "percentile": f.percentile,
    }


def _pack_payload(p: ConditionPack) -> dict:
    return {
        "key": p.key,
        "label": p.label,
        "symptom_kinds": list(p.symptom_kinds),
        "checkin_fields": [
            {"key": c.key, "label": c.label, "kind": c.kind} for c in p.checkin_fields
        ],
        "features": [_feature_payload(f) for f in p.features],
        "lag_days": list(p.lag_days),
        "min_attacks": p.min_attacks,
        "analysis_mode": p.analysis_mode,
        "disclaimer": p.disclaimer,
    }


def catalog_payload() -> dict:
    """The whole catalog as plain dicts for the read-only catalog endpoint."""
    return {"packs": [_pack_payload(p) for p in CATALOG.values()]}
