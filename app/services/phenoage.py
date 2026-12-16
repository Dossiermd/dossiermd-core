"""PhenoAge — a biological-age estimate from nine routine lab markers.

Implements the published model from Levine ME, Lu AT, Quach A, et al., *"An epigenetic
biomarker of aging for lifespan and healthspan"*, Aging (Albany NY) 2018;10(4):573-591 —
the "phenotypic age" regression fit on **NHANES III (n = 11,432)** against 10-year
(120-month) all-cause mortality.

**It is a population mortality-risk model re-expressed in years, NOT a diagnostic.** It
answers "at what chronological age would this person's mortality risk be average?" — it
says nothing about *which* disease, and a single off result moves it a long way (an acute
infection lifting CRP and WBC can add years for a week). Treat the number as a
conversation-starter, never as a clinical finding, and never as a screening test.

Pure by design — stdlib plus the Tier-0 :mod:`app.services.lab_catalog` for analyte labels
— so it unit-tests with no Postgres, in the spirit of :mod:`app.services.tree`. It never
touches ciphertext: callers hand it values already decrypted through the crypto boundary.

Explainability follows the house style of ``holisticSleepQuality`` (``web/src/lib/sleep.ts``):
a score always shows its inputs, so every result carries per-marker contributors saying
which way each value pushed the estimate.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from app.services.lab_catalog import CATALOG

# --- the published regression -------------------------------------------------------
# xb = intercept + Σ(coefficient × marker, in the MODEL's units) + age term; the survival
# transform below turns xb into years. Coefficients are quoted verbatim from the paper —
# note the age term (+0.0804): a widely-copied version of this formula online drops it,
# which is simply wrong. Do not "simplify" any constant here.
_INTERCEPT = -19.907
_AGE_COEFFICIENT = 0.0804
_GAMMA = 0.0076927
_MONTHS = 120.0

# CRP is the only log-transformed marker, and hs-CRP assays report values at (or, after
# rounding, below) their limit of detection as 0 — ln(0) is undefined. Clamp to 0.001 mg/dL
# (= 0.01 mg/L), an order of magnitude under any real assay's LoD, so an undetectable CRP
# reads as "as low as it goes" instead of raising or silently dropping the marker.
_LOG_FLOOR_MODEL_UNITS = 1e-3

Direction = Literal["older", "younger", "neutral"]

# A contribution smaller than this is noise, not a signal worth a chip.
_NEUTRAL_YEARS = 0.05
# Below this the estimate reads as "in line with" the chronological age.
_HEADLINE_BAND_YEARS = 1.0


@dataclass(frozen=True)
class MarkerSpec:
    """One of the nine regression markers.

    ``unit`` is always the ``lab_catalog`` canonical unit — that is what a
    :class:`PhenoAgeMarkers` field holds, and a drift test keeps the two equal.
    ``coefficient`` is the paper's weight in the **model's** unit, reached from the
    canonical unit by ``to_model_unit`` (only CRP differs: mg/L → mg/dL). ``reference`` is a
    healthy comparator used only to explain contributions, never to impute.
    """

    field: str
    analyte: str
    unit: str
    coefficient: float
    to_model_unit: float
    log: bool
    reference: float

    @property
    def label(self) -> str:
        return str(CATALOG[self.analyte]["label"])


# References are the mid-point of the analyte's typical adult range in ``lab_catalog``,
# except CRP (whose range is one-sided): 1.0 mg/L is the conventional low-risk hs-CRP level.
MARKERS: tuple[MarkerSpec, ...] = (
    MarkerSpec("albumin_g_per_l", "albumin", "g/L", -0.0336, 1.0, False, 42.5),
    MarkerSpec("creatinine_umol_per_l", "creatinine", "umol/L", 0.0095, 1.0, False, 85.0),
    MarkerSpec("glucose_mmol_per_l", "glucose_fasting", "mmol/L", 0.1953, 1.0, False, 4.7),
    # The trap: the catalog stores CRP in mg/L, the model wants mg/dL — a factor of 10
    # INSIDE a natural log. Feeding mg/L straight in adds years out of thin air.
    MarkerSpec("crp_mg_per_l", "crp", "mg/L", 0.0954, 0.1, True, 1.0),
    MarkerSpec("lymphocyte_percent", "lymphocyte_pct", "%", -0.0120, 1.0, False, 30.0),
    MarkerSpec("mcv_fl", "mcv", "fL", 0.0268, 1.0, False, 90.0),
    MarkerSpec("rdw_percent", "rdw", "%", 0.3306, 1.0, False, 13.0),
    MarkerSpec("alp_u_per_l", "alp", "U/L", 0.00188, 1.0, False, 95.5),
    # 10^9/L and the model's 10^3/uL are numerically identical — no conversion.
    MarkerSpec("wbc_10e9_per_l", "wbc", "10^9/L", 0.0554, 1.0, False, 7.5),
)


@dataclass(frozen=True)
class PhenoAgeMarkers:
    """The nine markers plus chronological age, each in the ``lab_catalog`` canonical unit
    named by its field. ``None`` means "not available" — use :func:`to_canonical` (or
    :func:`markers_from_lab_results`) to get there from a result recorded in another unit.
    """

    albumin_g_per_l: float | None = None
    creatinine_umol_per_l: float | None = None
    glucose_mmol_per_l: float | None = None
    crp_mg_per_l: float | None = None
    lymphocyte_percent: float | None = None
    mcv_fl: float | None = None
    rdw_percent: float | None = None
    alp_u_per_l: float | None = None
    wbc_10e9_per_l: float | None = None
    chronological_age_years: float | None = None


@dataclass(frozen=True)
class PhenoAgeContributor:
    """What one marker did to the estimate: its value, and which way it pushed.

    ``effect_years`` is a one-at-a-time attribution — the estimate as computed, minus the
    estimate with this marker alone swapped for its healthy reference. The model is
    non-linear, so the nine effects do NOT sum to ``age_delta``; they rank and explain.
    """

    key: str  # lab_catalog analyte key
    label: str
    value: float
    unit: str
    direction: Direction
    effect_years: float
    detail: str


@dataclass(frozen=True)
class PhenoAgeResult:
    phenotypic_age: float
    chronological_age: float
    age_delta: float  # phenotypic − chronological; positive = older than your years
    headline: str
    contributors: list[PhenoAgeContributor]


def _xb(values: dict[str, float], age_years: float) -> float:
    total = _INTERCEPT + _AGE_COEFFICIENT * age_years
    for spec in MARKERS:
        x = values[spec.field] * spec.to_model_unit
        if spec.log:
            x = math.log(max(x, _LOG_FLOOR_MODEL_UNITS))
        total += spec.coefficient * x
    return total


def _phenotypic_age(values: dict[str, float], age_years: float) -> float:
    """The paper's transform of ``xb`` into years.

    Published as::

        M        = 1 - exp(-exp(xb) * (exp(120γ) - 1) / γ)
        PhenoAge = 141.50225 + ln(-0.00553 * ln(1 - M)) / 0.09165

    ``ln(1 - M)`` is exactly ``-hazard``, so we carry the hazard rather than round-tripping
    through ``M``: for an extreme profile ``M`` rounds to 1.0 in float64 and ``ln(1 - M)``
    would be ``ln(0)``. Algebraically identical, numerically safe.
    """
    hazard = math.exp(_xb(values, age_years)) * (math.exp(_MONTHS * _GAMMA) - 1.0) / _GAMMA
    return 141.50225 + math.log(0.00553 * hazard) / 0.09165


def _headline(delta: float) -> str:
    if delta <= -_HEADLINE_BAND_YEARS:
        return f"{-delta:.1f} years younger than your chronological age"
    if delta >= _HEADLINE_BAND_YEARS:
        return f"{delta:.1f} years older than your chronological age"
    return "In line with your chronological age"


def compute_phenoage(markers: PhenoAgeMarkers) -> PhenoAgeResult | None:
    """Estimate phenotypic age, or ``None`` if any marker (or the age) is missing.

    **Never imputes.** A missing marker is not filled with a population mean or a healthy
    default: dropping a term silently rewrites the regression, and the resulting number
    would look exactly as authoritative as a real one. Nine markers or no answer.

    Values must be in the units their field names give (the ``lab_catalog`` canonical ones);
    conversion is :func:`to_canonical`'s job, done before you get here.
    """
    resolved: dict[str, float] = {}
    for spec in MARKERS:
        value = getattr(markers, spec.field)
        if value is None:
            return None
        resolved[spec.field] = float(value)
    age = markers.chronological_age_years
    if age is None:
        return None
    age = float(age)

    phenotypic = _phenotypic_age(resolved, age)

    contributors: list[PhenoAgeContributor] = []
    for spec in MARKERS:
        baseline = dict(resolved)
        baseline[spec.field] = spec.reference
        effect = phenotypic - _phenotypic_age(baseline, age)
        direction: Direction = (
            "neutral" if abs(effect) < _NEUTRAL_YEARS else ("older" if effect > 0 else "younger")
        )
        value = resolved[spec.field]
        shown = f"{spec.label} {value:g} {spec.unit}".strip()
        detail = (
            f"{shown} — no material effect"
            if direction == "neutral"
            else f"{shown} — {effect:+.1f} years"
        )
        contributors.append(
            PhenoAgeContributor(
                key=spec.analyte,
                label=spec.label,
                value=value,
                unit=spec.unit,
                direction=direction,
                effect_years=effect,
                detail=detail,
            )
        )

    delta = phenotypic - age
    return PhenoAgeResult(
        phenotypic_age=phenotypic,
        chronological_age=age,
        age_delta=delta,
        headline=_headline(delta),
        contributors=contributors,
    )


# --- unit tolerance -------------------------------------------------------------------
# Accepted units per marker analyte, keyed by their normalised form, mapping onto the
# catalog's canonical unit. Anything not listed is rejected rather than guessed: a wrong
# unit is a wrong age (CRP sits inside a log; creatinine mg/dL vs umol/L is 88×).
_UNIT_FACTORS: dict[str, dict[str, float]] = {
    "albumin": {"g/l": 1.0, "g/dl": 10.0},
    "creatinine": {"umol/l": 1.0, "mg/dl": 88.4},  # mg/dL × 88.4 = umol/L
    "glucose_fasting": {"mmol/l": 1.0, "mg/dl": 1.0 / 18.0},
    "crp": {"mg/l": 1.0, "mg/dl": 10.0},
    "lymphocyte_pct": {"%": 1.0},
    "mcv": {"fl": 1.0},
    "rdw": {"%": 1.0},
    "alp": {"u/l": 1.0, "iu/l": 1.0},
    # 10^9/L, 10^3/uL and K/uL are the same number.
    "wbc": {"10^9/l": 1.0, "x10^9/l": 1.0, "10e9/l": 1.0, "10^3/ul": 1.0, "k/ul": 1.0},
}


def _normalize_unit(unit: str | None) -> str:
    """Fold the spellings a lab (or our own importer) may use: case, spacing, and the µ/μ
    micro signs, so 'µmol/L', 'umol/l' and ' uMol/L ' are one key."""
    if unit is None:
        return ""
    return unit.strip().lower().replace("µ", "u").replace("μ", "u").replace(" ", "")


def to_canonical(analyte: str, value: float, unit: str | None) -> float | None:
    """Convert one lab result into the catalog's canonical unit, or ``None`` when the unit
    isn't one we recognise for that analyte (rejected, never guessed).

    A blank/absent unit is taken as the canonical one — that is what the app records when a
    result is entered against a catalog analyte, whose unit is pre-filled. That is the one
    assumption made here, and it is deliberate.
    """
    factors = _UNIT_FACTORS.get(analyte)
    if factors is None:
        return None
    key = _normalize_unit(unit)
    if not key:
        return value
    factor = factors.get(key)
    return None if factor is None else value * factor


# --- building the input set from lab results ------------------------------------------
# A year: routine bloods are annual, and pairing markers drawn further apart than that
# stops describing one point in time.
DEFAULT_WINDOW_DAYS = 365


@dataclass(frozen=True)
class LabValue:
    """One decrypted lab result — the catalog analyte key, its value in whatever unit it
    was recorded in, and the date the sample was collected."""

    analyte: str
    value: float
    unit: str | None
    collected_on: date


def markers_from_lab_results(
    results: Iterable[LabValue],
    chronological_age_years: float | None,
    *,
    as_of: date | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> PhenoAgeMarkers:
    """Pick the most recent value of each marker within ``window_days`` before ``as_of``
    (default today) and return them as canonical-unit :class:`PhenoAgeMarkers`.

    Results that aren't a PhenoAge marker, fall outside the window, or carry an
    unconvertible unit are skipped — leaving that marker ``None``, which makes
    :func:`compute_phenoage` return ``None`` rather than a partial estimate.
    """
    end = as_of or date.today()
    start = end - timedelta(days=window_days)
    spec_by_analyte = {spec.analyte: spec for spec in MARKERS}

    picked: dict[str, float] = {}
    for result in sorted(results, key=lambda r: r.collected_on):  # newest wins, last write
        spec = spec_by_analyte.get(result.analyte)
        if spec is None or not (start <= result.collected_on <= end):
            continue
        value = to_canonical(spec.analyte, result.value, result.unit)
        if value is None or not math.isfinite(value):
            continue
        picked[spec.field] = value

    return PhenoAgeMarkers(chronological_age_years=chronological_age_years, **picked)
