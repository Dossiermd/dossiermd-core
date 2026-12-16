"""Unit tests for the PhenoAge estimator (no database required).

The reference implementation below is written out from the paper (Levine 2018) rather than
imported, so the tests cross-check the service's coefficients and unit handling instead of
restating them.
"""

from __future__ import annotations

import math
from datetime import date

import pytest

from app.services.lab_catalog import CATALOG, PANELS
from app.services.phenoage import (
    MARKERS,
    LabValue,
    PhenoAgeMarkers,
    compute_phenoage,
    markers_from_lab_results,
    to_canonical,
)

# A well-looking 40-year-old, in the catalog's canonical units (CRP in mg/L).
HEALTHY_40 = {
    "albumin_g_per_l": 45.0,
    "creatinine_umol_per_l": 80.0,
    "glucose_mmol_per_l": 4.8,
    "crp_mg_per_l": 0.5,
    "lymphocyte_percent": 35.0,
    "mcv_fl": 90.0,
    "rdw_percent": 12.5,
    "alp_u_per_l": 60.0,
    "wbc_10e9_per_l": 5.5,
    "chronological_age_years": 40.0,
}

# Same age, poor markers across the board.
POOR_40 = {
    "albumin_g_per_l": 35.0,
    "creatinine_umol_per_l": 110.0,
    "glucose_mmol_per_l": 7.5,
    "crp_mg_per_l": 5.0,
    "lymphocyte_percent": 15.0,
    "mcv_fl": 98.0,
    "rdw_percent": 15.5,
    "alp_u_per_l": 140.0,
    "wbc_10e9_per_l": 10.5,
    "chronological_age_years": 40.0,
}

MARKER_FIELDS = [spec.field for spec in MARKERS]


def _reference_phenoage(
    *,
    albumin_g_per_l: float,
    creatinine_umol_per_l: float,
    glucose_mmol_per_l: float,
    crp_mg_per_dl: float,
    lymphocyte_percent: float,
    mcv_fl: float,
    rdw_percent: float,
    alp_u_per_l: float,
    wbc_10e9_per_l: float,
    chronological_age_years: float,
) -> float:
    """The published formula, verbatim — note CRP is taken in mg/dL here, not mg/L."""
    xb = (
        -19.907
        - 0.0336 * albumin_g_per_l
        + 0.0095 * creatinine_umol_per_l
        + 0.1953 * glucose_mmol_per_l
        + 0.0954 * math.log(crp_mg_per_dl)
        - 0.0120 * lymphocyte_percent
        + 0.0268 * mcv_fl
        + 0.3306 * rdw_percent
        + 0.00188 * alp_u_per_l
        + 0.0554 * wbc_10e9_per_l
        + 0.0804 * chronological_age_years
    )
    gamma = 0.0076927
    m = 1 - math.exp(-math.exp(xb) * (math.exp(120 * gamma) - 1) / gamma)
    return 141.50225 + math.log(-0.00553 * math.log(1 - m)) / 0.09165


def _age(**overrides: float) -> float:
    result = compute_phenoage(PhenoAgeMarkers(**{**HEALTHY_40, **overrides}))
    assert result is not None
    return result.phenotypic_age


def test_matches_the_published_formula() -> None:
    """Every coefficient, end to end (CRP 0.5 mg/L == 0.05 mg/dL)."""
    expected = _reference_phenoage(
        albumin_g_per_l=45.0,
        creatinine_umol_per_l=80.0,
        glucose_mmol_per_l=4.8,
        crp_mg_per_dl=0.05,
        lymphocyte_percent=35.0,
        mcv_fl=90.0,
        rdw_percent=12.5,
        alp_u_per_l=60.0,
        wbc_10e9_per_l=5.5,
        chronological_age_years=40.0,
    )
    assert _age() == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("field", MARKER_FIELDS)
def test_missing_any_single_marker_returns_none(field: str) -> None:
    """Never impute: eight markers plus a hole is not a PhenoAge."""
    assert compute_phenoage(PhenoAgeMarkers(**{**HEALTHY_40, field: None})) is None


def test_missing_chronological_age_returns_none() -> None:
    assert (
        compute_phenoage(PhenoAgeMarkers(**{**HEALTHY_40, "chronological_age_years": None})) is None
    )


def test_increases_with_chronological_age() -> None:
    ages = [20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0]
    estimates = [_age(chronological_age_years=a) for a in ages]
    assert estimates == sorted(estimates)
    assert all(b > a for a, b in zip(estimates, estimates[1:], strict=False))


@pytest.mark.parametrize(
    ("field", "direction"),
    [
        ("glucose_mmol_per_l", "older"),
        ("crp_mg_per_l", "older"),
        ("rdw_percent", "older"),
        ("wbc_10e9_per_l", "older"),
        ("creatinine_umol_per_l", "older"),
        ("mcv_fl", "older"),
        ("alp_u_per_l", "older"),
        ("albumin_g_per_l", "younger"),
        ("lymphocyte_percent", "younger"),
    ],
)
def test_each_marker_moves_the_estimate_the_physiological_way(field: str, direction: str) -> None:
    baseline = _age()
    raised = _age(**{field: float(HEALTHY_40[field]) * 1.2})
    if direction == "older":
        assert raised > baseline
    else:
        assert raised < baseline


def test_crp_is_converted_from_mg_per_l_to_mg_per_dl() -> None:
    """The /10 sits inside a natural log, so skipping it is materially wrong."""
    fixed = {k: v for k, v in HEALTHY_40.items() if k != "crp_mg_per_l"}
    correct = _reference_phenoage(crp_mg_per_dl=1.0, **fixed)  # type: ignore[arg-type]
    as_if_mg_dl = _reference_phenoage(crp_mg_per_dl=10.0, **fixed)  # type: ignore[arg-type]

    assert _age(crp_mg_per_l=10.0) == pytest.approx(correct, abs=1e-9)
    # ...and the un-converted reading is a different, wrong answer — not a rounding nicety.
    assert abs(as_if_mg_dl - correct) > 0.5
    assert _age(crp_mg_per_l=10.0) != pytest.approx(as_if_mg_dl, abs=0.5)


@pytest.mark.parametrize(
    ("analyte", "value", "unit", "expected"),
    [
        ("crp", 1.0, "mg/dL", 10.0),
        ("crp", 3.0, "mg/L", 3.0),
        ("albumin", 4.5, "g/dL", 45.0),
        ("albumin", 45.0, "g/L", 45.0),
        ("creatinine", 1.0, "mg/dL", 88.4),
        ("creatinine", 80.0, "µmol/L", 80.0),  # micro sign folded
        ("glucose_fasting", 90.0, "mg/dL", 5.0),
        ("glucose_fasting", 5.0, "mmol/l", 5.0),
        ("alp", 60.0, "IU/L", 60.0),
        ("wbc", 5.5, "10^3/uL", 5.5),
        ("lymphocyte_pct", 35.0, None, 35.0),  # blank unit = the canonical one
    ],
)
def test_unit_tolerant_conversion(
    analyte: str, value: float, unit: str | None, expected: float
) -> None:
    assert to_canonical(analyte, value, unit) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("analyte", "unit"),
    [
        ("crp", "nmol/L"),  # unrecognised for this analyte
        ("lymphocyte_pct", "10^9/L"),  # the absolute count, not the differential percent
        ("hba1c", "%"),  # not a PhenoAge marker at all
    ],
)
def test_unrecognised_units_are_rejected_never_guessed(analyte: str, unit: str) -> None:
    assert to_canonical(analyte, 1.0, unit) is None


def test_healthy_forty_year_old_lands_in_a_plausible_band() -> None:
    result = compute_phenoage(PhenoAgeMarkers(**HEALTHY_40))
    assert result is not None
    assert 25.0 < result.phenotypic_age < 40.0
    assert result.chronological_age == 40.0
    assert result.age_delta == pytest.approx(result.phenotypic_age - 40.0)
    assert "younger" in result.headline


def test_poor_markers_land_materially_higher() -> None:
    healthy = compute_phenoage(PhenoAgeMarkers(**HEALTHY_40))
    poor = compute_phenoage(PhenoAgeMarkers(**POOR_40))
    assert healthy is not None and poor is not None
    assert poor.phenotypic_age > healthy.phenotypic_age + 15.0
    assert poor.age_delta > 0
    assert "older" in poor.headline


@pytest.mark.parametrize("crp", [0.0, -0.1, 0.001])
def test_non_positive_crp_does_not_raise(crp: float) -> None:
    """hs-CRP under the assay's limit of detection is reported as 0; ln(0) is undefined, so
    the model input is clamped to a floor below any real LoD rather than blowing up."""
    value = _age(crp_mg_per_l=crp)
    assert math.isfinite(value)
    # Everything at or below the floor (0.01 mg/L) collapses to the same estimate.
    assert value == pytest.approx(_age(crp_mg_per_l=0.0))


def test_contributors_show_the_inputs() -> None:
    result = compute_phenoage(PhenoAgeMarkers(**{**HEALTHY_40, "crp_mg_per_l": 20.0}))
    assert result is not None
    assert [c.key for c in result.contributors] == [spec.analyte for spec in MARKERS]

    by_key = {c.key: c for c in result.contributors}
    crp = by_key["crp"]
    assert crp.value == 20.0 and crp.unit == "mg/L"
    assert crp.direction == "older" and crp.effect_years > 0
    assert "C-reactive protein 20 mg/L" in crp.detail

    # Albumin above its healthy reference pulls the other way.
    assert by_key["albumin"].direction == "younger"
    assert by_key["albumin"].effect_years < 0


def test_markers_stay_in_step_with_the_lab_catalog() -> None:
    """Drift guard: every marker is a real analyte and its canonical unit is the catalog's —
    the whole estimate is wrong if the catalog silently switches a unit."""
    for spec in MARKERS:
        assert spec.analyte in CATALOG, spec.analyte
        assert CATALOG[spec.analyte]["unit"] == spec.unit, spec.analyte
    # Both PhenoAge-only additions are standard FBC components.
    assert {"lymphocyte_pct", "rdw"} <= set(PANELS["cbc"]["analytes"])


def test_markers_from_lab_results_picks_the_most_recent_in_window() -> None:
    as_of = date(2026, 3, 15)
    results = [
        LabValue("crp", 3.0, "mg/L", date(2026, 1, 10)),
        LabValue("crp", 1.0, "mg/dL", date(2026, 3, 1)),  # newer, and in mg/dL
        LabValue("albumin", 4.5, "g/dL", date(2026, 2, 1)),
        LabValue("ldl", 3.0, "mmol/L", date(2026, 2, 1)),  # not a marker
        LabValue("rdw", 13.0, "%", date(2024, 1, 1)),  # outside the window
        LabValue("lymphocyte_pct", 1.8, "10^9/L", date(2026, 2, 1)),  # unconvertible unit
    ]
    markers = markers_from_lab_results(results, 50.0, as_of=as_of)

    assert markers.crp_mg_per_l == pytest.approx(10.0)
    assert markers.albumin_g_per_l == pytest.approx(45.0)
    assert markers.rdw_percent is None
    assert markers.lymphocyte_percent is None
    assert markers.chronological_age_years == 50.0
    # An incomplete set yields no estimate at all.
    assert compute_phenoage(markers) is None


def test_markers_from_lab_results_round_trips_a_full_panel() -> None:
    as_of = date(2026, 3, 15)
    collected = date(2026, 3, 1)
    results = [
        LabValue(spec.analyte, float(HEALTHY_40[spec.field]), spec.unit, collected)
        for spec in MARKERS
    ]
    markers = markers_from_lab_results(results, 40.0, as_of=as_of)
    result = compute_phenoage(markers)
    assert result is not None
    assert result.phenotypic_age == pytest.approx(_age())
