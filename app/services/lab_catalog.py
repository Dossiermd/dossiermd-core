"""Catalog of common lab analytes and panel templates.

Gives the UI sensible defaults (canonical unit + typical adult reference range +
category + LOINC where well-known) so logging a result is fast and professional.
Ranges are *typical adult* suggestions, always editable per result — labs differ, and
ranges are age/sex/assay-dependent. A saved suggestion is marked ``ref_source:
"suggested"``; the server never judges a value against the catalogue itself. A leg
of the range may be ``None`` when only one side is clinically meaningful (e.g. LDL
has an upper target; HDL a lower one).
"""

from __future__ import annotations

import re
from typing import Any

# key -> {label, unit, ref_low, ref_high, category, loinc}
CATALOG: dict[str, dict[str, Any]] = {
    # Diabetes
    "hba1c": {
        "label": "HbA1c",
        "unit": "%",
        "ref_low": None,
        "ref_high": 5.7,
        "category": "Diabetes",
        "loinc": "4548-4",
    },
    "glucose_fasting": {
        "label": "Glucose (fasting)",
        "unit": "mmol/L",
        "ref_low": 3.9,
        "ref_high": 5.5,
        "category": "Diabetes",
        "loinc": "1558-6",
    },
    "glucose_random": {
        "label": "Glucose (random)",
        "unit": "mmol/L",
        "ref_low": 3.9,
        "ref_high": 7.8,
        "category": "Diabetes",
        "loinc": "2345-7",
    },
    # Lipids
    "total_cholesterol": {
        "label": "Total cholesterol",
        "unit": "mmol/L",
        "ref_low": None,
        "ref_high": 5.0,
        "category": "Lipids",
        "loinc": "2093-3",
    },
    "ldl": {
        "label": "LDL cholesterol",
        "unit": "mmol/L",
        "ref_low": None,
        "ref_high": 3.0,
        "category": "Lipids",
        "loinc": "2089-1",
    },
    "hdl": {
        "label": "HDL cholesterol",
        "unit": "mmol/L",
        "ref_low": 1.0,
        "ref_high": None,
        "category": "Lipids",
        "loinc": "2085-9",
    },
    "triglycerides": {
        "label": "Triglycerides",
        "unit": "mmol/L",
        "ref_low": None,
        "ref_high": 1.7,
        "category": "Lipids",
        "loinc": "2571-8",
    },
    # Thyroid
    "tsh": {
        "label": "TSH",
        "unit": "mIU/L",
        "ref_low": 0.4,
        "ref_high": 4.0,
        "category": "Thyroid",
        "loinc": "3016-3",
    },
    "free_t4": {
        "label": "Free T4",
        "unit": "pmol/L",
        "ref_low": 12.0,
        "ref_high": 22.0,
        "category": "Thyroid",
        "loinc": "3024-7",
    },
    "free_t3": {
        "label": "Free T3",
        "unit": "pmol/L",
        "ref_low": 3.1,
        "ref_high": 6.8,
        "category": "Thyroid",
        "loinc": "3051-0",
    },
    # Haematology (CBC)
    "hemoglobin": {
        "label": "Haemoglobin",
        "unit": "g/L",
        "ref_low": 120.0,
        "ref_high": 170.0,
        "category": "Blood count",
        "loinc": "718-7",
    },
    "wbc": {
        "label": "White cell count",
        "unit": "10^9/L",
        "ref_low": 4.0,
        "ref_high": 11.0,
        "category": "Blood count",
        "loinc": "6690-2",
    },
    "platelets": {
        "label": "Platelets",
        "unit": "10^9/L",
        "ref_low": 150.0,
        "ref_high": 400.0,
        "category": "Blood count",
        "loinc": "777-3",
    },
    "hematocrit": {
        "label": "Haematocrit",
        "unit": "%",
        "ref_low": 36.0,
        "ref_high": 50.0,
        "category": "Blood count",
        "loinc": "4544-3",
    },
    "mcv": {
        "label": "MCV",
        "unit": "fL",
        "ref_low": 80.0,
        "ref_high": 100.0,
        "category": "Blood count",
        "loinc": "787-2",
    },
    # Percent of white cells (the differential), NOT the absolute lymphocyte count — a
    # report giving "Lymphocytes 1.8 10^9/L" is the count and carries its own unit.
    "lymphocyte_pct": {
        "label": "Lymphocytes",
        "unit": "%",
        "ref_low": 20.0,
        "ref_high": 40.0,
        "category": "Blood count",
        "loinc": "736-9",
    },
    "rdw": {
        "label": "RDW",
        "unit": "%",
        "ref_low": 11.5,
        "ref_high": 14.5,
        "category": "Blood count",
        "loinc": "788-0",
    },
    # Coagulation
    "inr": {
        "label": "INR",
        "unit": "",
        "ref_low": 0.8,
        "ref_high": 1.2,
        "category": "Coagulation",
        "loinc": "6301-6",
    },
    # Kidney / metabolic
    "creatinine": {
        "label": "Creatinine",
        "unit": "umol/L",
        "ref_low": 60.0,
        "ref_high": 110.0,
        "category": "Kidney",
        "loinc": "2160-0",
    },
    "egfr": {
        "label": "eGFR",
        "unit": "mL/min/1.73m2",
        "ref_low": 90.0,
        "ref_high": None,
        "category": "Kidney",
        "loinc": "33914-3",
    },
    "urea": {
        "label": "Urea",
        "unit": "mmol/L",
        "ref_low": 2.5,
        "ref_high": 7.8,
        "category": "Kidney",
        "loinc": "22664-7",
    },
    "sodium": {
        "label": "Sodium",
        "unit": "mmol/L",
        "ref_low": 135.0,
        "ref_high": 145.0,
        "category": "Kidney",
        "loinc": "2951-2",
    },
    "potassium": {
        "label": "Potassium",
        "unit": "mmol/L",
        "ref_low": 3.5,
        "ref_high": 5.1,
        "category": "Kidney",
        "loinc": "2823-3",
    },
    # Liver
    "alt": {
        "label": "ALT",
        "unit": "U/L",
        "ref_low": 7.0,
        "ref_high": 56.0,
        "category": "Liver",
        "loinc": "1742-6",
    },
    "ast": {
        "label": "AST",
        "unit": "U/L",
        "ref_low": 10.0,
        "ref_high": 40.0,
        "category": "Liver",
        "loinc": "1920-8",
    },
    "alp": {
        "label": "Alkaline phosphatase",
        "unit": "U/L",
        "ref_low": 44.0,
        "ref_high": 147.0,
        "category": "Liver",
        "loinc": "6768-6",
    },
    "bilirubin": {
        "label": "Bilirubin (total)",
        "unit": "umol/L",
        "ref_low": 3.0,
        "ref_high": 17.0,
        "category": "Liver",
        "loinc": "1975-2",
    },
    "albumin": {
        "label": "Albumin",
        "unit": "g/L",
        "ref_low": 35.0,
        "ref_high": 50.0,
        "category": "Liver",
        "loinc": "1751-7",
    },
    # Vitamins / nutrition
    "vitamin_d": {
        "label": "Vitamin D (25-OH)",
        "unit": "nmol/L",
        "ref_low": 50.0,
        "ref_high": 125.0,
        "category": "Vitamins",
        "loinc": "1989-3",
    },
    "vitamin_b12": {
        "label": "Vitamin B12",
        "unit": "pmol/L",
        "ref_low": 145.0,
        "ref_high": 569.0,
        "category": "Vitamins",
        "loinc": "2132-9",
    },
    "ferritin": {
        "label": "Ferritin",
        "unit": "ug/L",
        "ref_low": 30.0,
        "ref_high": 400.0,
        "category": "Vitamins",
        "loinc": "2276-4",
    },
    "folate": {
        "label": "Folate",
        "unit": "nmol/L",
        "ref_low": 7.0,
        "ref_high": 46.0,
        "category": "Vitamins",
        "loinc": "2284-8",
    },
    # Inflammation
    "crp": {
        "label": "C-reactive protein",
        "unit": "mg/L",
        "ref_low": None,
        "ref_high": 5.0,
        "category": "Inflammation",
        "loinc": "1988-5",
    },
    "esr": {
        "label": "ESR",
        "unit": "mm/hr",
        "ref_low": 0.0,
        "ref_high": 20.0,
        "category": "Inflammation",
        "loinc": "30341-2",
    },  # Stool test for gut inflammation (IBD). Labs' cut-offs vary; 50 ug/g is the usual upper.
    "calprotectin": {
        "label": "Faecal calprotectin",
        "unit": "ug/g",
        "ref_low": None,
        "ref_high": 50.0,
        "category": "Inflammation",
        "loinc": "38445-3",
    },
}

# panel key -> {label, analytes}
PANELS: dict[str, dict[str, Any]] = {
    "hba1c": {"label": "HbA1c", "analytes": ["hba1c"]},
    "lipid": {
        "label": "Lipid panel",
        "analytes": ["total_cholesterol", "ldl", "hdl", "triglycerides"],
    },
    "thyroid": {"label": "Thyroid panel", "analytes": ["tsh", "free_t4", "free_t3"]},
    "cbc": {
        "label": "Full blood count",
        "analytes": [
            "hemoglobin",
            "wbc",
            "platelets",
            "hematocrit",
            "mcv",
            "lymphocyte_pct",
            "rdw",
        ],
    },
    "metabolic": {
        "label": "Metabolic panel",
        "analytes": ["glucose_fasting", "sodium", "potassium", "urea", "creatinine", "egfr"],
    },
    "liver": {"label": "Liver function", "analytes": ["alt", "ast", "alp", "bilirubin", "albumin"]},
    "kidney": {
        "label": "Kidney function",
        "analytes": ["creatinine", "egfr", "urea", "sodium", "potassium"],
    },
    "vitamins": {
        "label": "Vitamins & nutrition",
        "analytes": ["vitamin_d", "vitamin_b12", "ferritin", "folate"],
    },
    "inflammation": {"label": "Inflammation", "analytes": ["crp", "esr"]},
    "custom": {"label": "Custom / other", "analytes": []},
}


def catalog_payload() -> dict[str, Any]:
    """Serialisable catalog for the client (analytes + panel templates)."""
    return {
        "analytes": [{"key": k, **v} for k, v in CATALOG.items()],
        "panels": [{"key": k, **v} for k, v in PANELS.items()],
    }


def _normalize_name(s: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace — so 'Na+', 'Sodium,' and
    'SODIUM' all normalise to the same token."""
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


# name variants a report might use that don't equal our canonical label. Targets MUST be
# CATALOG keys (validated at build time below). Kept server-side (no client twin) — the
# client just renders the returned analyte key, like assessment scoring.
_ANALYTE_ALIASES: dict[str, str] = {
    "na": "sodium",
    "k": "potassium",
    "hb": "hemoglobin",
    "hgb": "hemoglobin",
    "haemoglobin": "hemoglobin",
    "haematocrit": "hematocrit",
    "hct": "hematocrit",
    "plt": "platelets",
    "lymphocytes": "lymphocyte_pct",
    "lymphocyte %": "lymphocyte_pct",
    "lymph %": "lymphocyte_pct",
    "red cell distribution width": "rdw",
    "rdw-cv": "rdw",
    "wbc": "wbc",
    "white cell count": "wbc",
    "white blood cell count": "wbc",
    "white blood cells": "wbc",
    "ldl cholesterol": "ldl",
    "ldl c": "ldl",
    "hdl cholesterol": "hdl",
    "hdl c": "hdl",
    "cholesterol": "total_cholesterol",
    "chol": "total_cholesterol",
    "tg": "triglycerides",
    "trig": "triglycerides",
    "a1c": "hba1c",
    "hemoglobin a1c": "hba1c",
    "haemoglobin a1c": "hba1c",
    "gfr": "egfr",
    "creat": "creatinine",
    "sgpt": "alt",
    "sgot": "ast",
    "alk phos": "alp",
    "alkaline phosphatase": "alp",
    "fecal calprotectin": "calprotectin",
    "calprotectin": "calprotectin",
    "stool calprotectin": "calprotectin",
    "vitamin d": "vitamin_d",
    "25 oh vitamin d": "vitamin_d",
    "25 hydroxyvitamin d": "vitamin_d",
    "vit d": "vitamin_d",
    "vitamin b12": "vitamin_b12",
    "b12": "vitamin_b12",
    "cobalamin": "vitamin_b12",
    "vit b12": "vitamin_b12",
    "t4": "free_t4",
    "free t4": "free_t4",
    "t3": "free_t3",
    "free t3": "free_t3",
    "fasting glucose": "glucose_fasting",
    "glucose fasting": "glucose_fasting",
    "random glucose": "glucose_random",
    "glucose": "glucose_random",
}

# normalized label / key -> key.
_ANALYTE_LOOKUP: dict[str, str] = {}
for _key, _meta in CATALOG.items():
    _ANALYTE_LOOKUP.setdefault(_normalize_name(str(_meta.get("label", ""))), _key)
    _ANALYTE_LOOKUP.setdefault(_normalize_name(_key), _key)
for _alias, _target in _ANALYTE_ALIASES.items():
    if _target in CATALOG:  # ignore an alias whose target isn't a real analyte
        _ANALYTE_LOOKUP[_normalize_name(_alias)] = _target

# Leading qualifier words a report may prepend ("Serum sodium", "Plasma glucose").
_QUALIFIER_PREFIXES = ("serum", "plasma", "blood", "fasting")


def match_analyte(name: str) -> str | None:
    """Map a free-text analyte name from a lab report to a catalog key, or None if it's
    not a recognised analyte. Conservative (exact normalised match / alias / one stripped
    leading qualifier) to avoid turning arbitrary text into a fake result."""
    n = _normalize_name(name)
    if not n:
        return None
    if n in _ANALYTE_LOOKUP:
        return _ANALYTE_LOOKUP[n]
    parts = n.split(" ", 1)
    if len(parts) == 2 and parts[0] in _QUALIFIER_PREFIXES and parts[1] in _ANALYTE_LOOKUP:
        return _ANALYTE_LOOKUP[parts[1]]
    return None


def guess_panel_type(analyte_keys: list[str]) -> str:
    """The best-matching panel template for a set of extracted analyte keys — so a lipid
    report prefills the 'lipid' template. Requires ≥2 of a template's analytes to match;
    else 'custom'."""
    present = set(analyte_keys)
    best_key, best_hits = "custom", 0
    for pkey, meta in PANELS.items():
        analytes = meta.get("analytes") or []
        if not analytes:
            continue
        hits = sum(1 for a in analytes if a in present)
        # A template qualifies with ≥2 matches, OR when it's fully matched (lets a valid
        # single-analyte panel like hba1c win). Most-hits wins among the qualifiers.
        qualifies = hits >= 2 or (hits >= 1 and hits == len(analytes))
        if qualifies and hits > best_hits:
            best_key, best_hits = pkey, hits
    return best_key
