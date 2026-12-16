"""Curated health-history intake question set (Tier-0 reference content).

A grouped question set the clients render **generically** (they must never hardcode
question text). The same catalog is served to the authenticated wizard and to the
public filler — it is reference content, never PHI.

Structure — ``{version, groups: [...]}`` — where each group has a ``kind`` telling the
client how to render it:

* ``fields``     — a flat list of ``questions`` (demographics, lifestyle).
* ``conditions`` — a "common health issues" checklist grouped ``by_system`` (body
  systems); each item carries its curated ICD-10/SNOMED concept where available. Each
  system implicitly allows a free-text "other".
* ``list``       — a repeatable entry with ``entry_fields`` (medications, allergies,
  surgeries/procedures, family history, immunizations).

The condition concepts are **seeded from + extend** ``app/services/condition_catalog.py``
(which is flat): each item's codes are resolved from the curated catalog by label when
present, so the codes stay canonical there and don't drift.

The lifestyle group references optional scored screeners **by key** (the catalog's
``intake_screener`` instruments, e.g. AUDIT-C) from ``app/services/questionnaire_catalog.py``
— it never reimplements their scoring.
"""

from __future__ import annotations

from typing import Any

from app.services import questionnaire_catalog
from app.services.condition_catalog import CONCEPTS as _CONDITION_CONCEPTS

CATALOG_VERSION = 1

# Curated codes keyed by (lowercased) label, so a body-system item can inherit the
# canonical ICD-10/SNOMED from condition_catalog without duplicating them here.
_CODES_BY_LABEL: dict[str, dict[str, str]] = {c["label"].lower(): c for c in _CONDITION_CONCEPTS}


def _concept(label: str, icd10: str = "", snomed: str = "") -> dict[str, str]:
    """A condition checklist item ``{label, icd10, snomed}``. Explicit codes win; else
    inherit from the curated condition_catalog by label; else empty (free text still
    works — the ``condition_catalog`` philosophy)."""
    known = _CODES_BY_LABEL.get(label.lower(), {})
    return {
        "label": label,
        "icd10": icd10 or known.get("icd10", ""),
        "snomed": snomed or known.get("snomed", ""),
    }


# Common health issues grouped by body system. Labels that exist in condition_catalog
# reuse its codes (empty codes → resolved); the rest extend the curated set with codes
# inline. (system_key, system_label, [(label, icd10, snomed), ...]).
_CONDITION_SYSTEMS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    (
        "cardiovascular",
        "Heart & circulation",
        [
            ("Essential hypertension", "", ""),
            ("Coronary artery disease", "", ""),
            ("Atrial fibrillation", "", ""),
            ("Heart failure", "", ""),
            ("Stroke", "", ""),
            ("Hyperlipidaemia", "", ""),
            ("Deep vein thrombosis", "I82.4", "128053003"),
        ],
    ),
    (
        "endocrine",
        "Hormones & metabolism",
        [
            ("Type 2 diabetes mellitus", "", ""),
            ("Type 1 diabetes mellitus", "", ""),
            ("Hypothyroidism", "", ""),
            ("Hyperthyroidism", "", ""),
            ("Obesity", "", ""),
            ("Polycystic ovary syndrome", "E28.2", ""),
            ("Gout", "M10", "90560007"),
        ],
    ),
    (
        "respiratory",
        "Lungs & breathing",
        [
            ("Asthma", "", ""),
            ("COPD", "", ""),
            ("Obstructive sleep apnoea", "G47.33", "78275009"),
            ("Pulmonary fibrosis", "J84.1", "51615001"),
        ],
    ),
    (
        "gastro",
        "Digestive system",
        [
            ("Gastro-oesophageal reflux disease", "", ""),
            ("Coeliac disease", "", ""),
            ("Crohn's disease", "", ""),
            ("Ulcerative colitis", "", ""),
            ("Irritable bowel syndrome", "K58", "10743008"),
            ("Fatty liver disease", "K76.0", "197315008"),
        ],
    ),
    (
        "neuro_mental",
        "Brain & mental health",
        [
            ("Depression", "", ""),
            ("Anxiety disorder", "", ""),
            ("Migraine", "", ""),
            ("Epilepsy", "", ""),
            ("Parkinson's disease", "G20", "49049000"),
            ("Alzheimer's disease", "G30", "26929004"),
            ("Bipolar disorder", "F31", "13746004"),
        ],
    ),
    (
        "musculoskeletal",
        "Bones, joints & muscles",
        [
            ("Osteoarthritis", "", ""),
            ("Rheumatoid arthritis", "", ""),
            ("Osteoporosis", "", ""),
            ("Chronic back pain", "M54", "161891005"),
            ("Fibromyalgia", "M79.7", ""),
        ],
    ),
    (
        "renal_urinary",
        "Kidneys & urinary",
        [
            ("Chronic kidney disease", "", ""),
            ("Kidney stones", "N20", "95570007"),
            ("Recurrent urinary tract infections", "N39.0", "68566005"),
            ("Benign prostatic hyperplasia", "N40", "266569009"),
        ],
    ),
    (
        "blood_cancer",
        "Blood, immune & cancer",
        [
            ("Anaemia", "", ""),
            ("Breast cancer", "", ""),
            ("Colorectal cancer", "", ""),
            ("Prostate cancer", "", ""),
            ("Lung cancer", "C34", "93880001"),
            ("HIV infection", "B20", "86406008"),
        ],
    ),
    (
        "skin",
        "Skin",
        [
            ("Eczema (atopic dermatitis)", "", ""),
            ("Psoriasis", "", ""),
        ],
    ),
]

_SEX_OPTIONS = [
    {"value": "female", "label": "Female"},
    {"value": "male", "label": "Male"},
    {"value": "intersex", "label": "Intersex"},
    {"value": "unknown", "label": "Prefer not to say"},
]

_BLOOD_TYPES = ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"]

# Kept aligned with the supplement/medication FREQUENCIES vocabulary.
_MED_FREQUENCIES = [
    {"value": "daily", "label": "Once a day"},
    {"value": "twice_daily", "label": "Twice a day"},
    {"value": "thrice_daily", "label": "Three times a day"},
    {"value": "weekly", "label": "Weekly"},
    {"value": "as_needed", "label": "As needed"},
]
_MED_ROUTES = [
    {"value": "oral", "label": "By mouth (oral)"},
    {"value": "topical", "label": "On the skin (topical)"},
    {"value": "injection", "label": "Injection"},
    {"value": "inhaled", "label": "Inhaled"},
    {"value": "other", "label": "Other"},
]
_ALLERGY_TYPES = [
    {"value": "allergy", "label": "Allergy"},
    {"value": "intolerance", "label": "Intolerance"},
]
_ALLERGY_SEVERITY = [
    {"value": "mild", "label": "Mild"},
    {"value": "moderate", "label": "Moderate"},
    {"value": "severe", "label": "Severe"},
    {"value": "life_threatening", "label": "Life-threatening (anaphylaxis)"},
]
_RELATIVES = [
    {"value": "mother", "label": "Mother"},
    {"value": "father", "label": "Father"},
    {"value": "sister", "label": "Sister"},
    {"value": "brother", "label": "Brother"},
    {"value": "daughter", "label": "Daughter"},
    {"value": "son", "label": "Son"},
    {"value": "grandmother", "label": "Grandmother"},
    {"value": "grandfather", "label": "Grandfather"},
    {"value": "aunt", "label": "Aunt"},
    {"value": "uncle", "label": "Uncle"},
    {"value": "cousin", "label": "Cousin"},
    {"value": "other", "label": "Other relative"},
]
_SMOKING = [
    {"value": "never", "label": "Never smoked"},
    {"value": "former", "label": "Former smoker"},
    {"value": "current", "label": "Current smoker"},
]
_ALCOHOL = [
    {"value": "never", "label": "Never"},
    {"value": "monthly", "label": "Monthly or less"},
    {"value": "weekly", "label": "Weekly"},
    {"value": "daily", "label": "Daily or almost daily"},
]
_EXERCISE = [
    {"value": "none", "label": "Rarely / never"},
    {"value": "light", "label": "1–2 days a week"},
    {"value": "moderate", "label": "3–4 days a week"},
    {"value": "active", "label": "5+ days a week"},
]


def _field(
    fid: str,
    group: str,
    kind: str,
    label: str,
    *,
    options: list[dict[str, str]] | None = None,
    concept_category: str | None = None,
    optional: bool = True,
) -> dict[str, Any]:
    return {
        "id": fid,
        "group": group,
        "kind": kind,
        "label": label,
        "options": options or [],
        "concept_category": concept_category,
        "optional": optional,
    }


def _groups() -> list[dict[str, Any]]:
    return [
        {
            "key": "demographics",
            "label": "About you",
            "description": "Basic details that help interpret the rest of the history.",
            "kind": "fields",
            "questions": [
                _field("sex", "demographics", "choice", "Sex at birth", options=_SEX_OPTIONS),
                _field("birth_date", "demographics", "date", "Date of birth"),
                _field(
                    "blood_type",
                    "demographics",
                    "choice",
                    "Blood type (if known)",
                    options=[{"value": b, "label": b} for b in _BLOOD_TYPES],
                ),
            ],
        },
        {
            "key": "conditions",
            "label": "Health conditions",
            "description": (
                'Tick any conditions that apply. Add anything not listed under "Other".'
            ),
            "kind": "conditions",
            "by_system": [
                {
                    "key": system_key,
                    "label": system_label,
                    "items": [_concept(label, icd10, snomed) for (label, icd10, snomed) in items],
                }
                for (system_key, system_label, items) in _CONDITION_SYSTEMS
            ],
        },
        {
            "key": "medications",
            "label": "Current medications",
            "description": "Medicines taken regularly, including doses if known.",
            "kind": "list",
            "entry_fields": [
                _field("name", "medications", "text", "Medication name", optional=False),
                _field("dose", "medications", "number", "Dose"),
                _field("dose_unit", "medications", "text", "Unit (mg, ml, …)"),
                _field(
                    "frequency",
                    "medications",
                    "choice",
                    "How often",
                    options=_MED_FREQUENCIES,
                ),
                _field("route", "medications", "choice", "How it's taken", options=_MED_ROUTES),
            ],
        },
        {
            "key": "allergies",
            "label": "Allergies & intolerances",
            "description": "Reactions to medicines, foods, or other substances.",
            "kind": "list",
            "entry_fields": [
                _field("type", "allergies", "choice", "Type", options=_ALLERGY_TYPES),
                _field(
                    "substance",
                    "allergies",
                    "concept",
                    "Substance",
                    concept_category="Allergy",
                    optional=False,
                ),
                _field("reaction", "allergies", "text", "Reaction"),
                _field("severity", "allergies", "choice", "Severity", options=_ALLERGY_SEVERITY),
            ],
        },
        {
            "key": "procedures",
            "label": "Surgeries & procedures",
            "description": "Operations or procedures you've had.",
            "kind": "list",
            "entry_fields": [
                _field("name", "procedures", "text", "Procedure", optional=False),
                _field("year", "procedures", "number", "Approx. year"),
                _field("facility", "procedures", "text", "Hospital / clinic"),
            ],
        },
        {
            "key": "family_history",
            "label": "Family history",
            "description": "Conditions that run in your blood relatives.",
            "kind": "list",
            "entry_fields": [
                _field(
                    "condition",
                    "family_history",
                    "concept",
                    "Condition",
                    concept_category="Condition",
                    optional=False,
                ),
                _field("relative", "family_history", "choice", "Relative", options=_RELATIVES),
                _field("hereditary", "family_history", "bool", "Believed hereditary"),
            ],
        },
        {
            "key": "immunizations",
            "label": "Vaccinations",
            "description": "Vaccines you've received.",
            "kind": "list",
            "entry_fields": [
                _field("vaccine", "immunizations", "text", "Vaccine", optional=False),
                _field("date", "immunizations", "date", "Date given"),
            ],
        },
        {
            "key": "lifestyle",
            "label": "Lifestyle",
            "description": "A few habits that affect long-term health.",
            "kind": "fields",
            "questions": [
                _field("smoking", "lifestyle", "choice", "Smoking", options=_SMOKING),
                _field("alcohol", "lifestyle", "choice", "Alcohol", options=_ALCOHOL),
                _field("exercise", "lifestyle", "choice", "Physical activity", options=_EXERCISE),
            ],
            # Optional embedded scored screeners, referenced BY KEY from
            # questionnaire_catalog — their questions/scoring are served + computed there.
            # The catalog's intake screeners, in catalog order: an extension may supply one.
            "screeners": [
                q.key for q in questionnaire_catalog.CATALOG.values() if q.intake_screener
            ],
        },
    ]


def catalog_payload() -> dict[str, Any]:
    """The serialisable intake question set the clients render from. Tier-0 reference
    content — never PHI."""
    return {"version": CATALOG_VERSION, "groups": _groups()}
