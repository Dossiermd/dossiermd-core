"""Curated catalog of common conditions & allergies with standard codes.

Lets the UI offer a coded picker so records conform to a medical taxonomy
(ICD-10 and SNOMED CT) for easier future processing — while **free-text entry
always remains available** for anything not listed. This is a deliberately small,
curated subset: full ICD-10 / SNOMED CT are large licensed/external datasets and
would be loaded from a data source, not bundled. Unsupported cross-system
mappings stay empty rather than implying an equivalence.

A concept's identity for storage is ``{system, code, display}`` (the system is
the unit's ``preferred_taxonomy``); the display text is what the user sees.
"""

from __future__ import annotations

from typing import Any

# label, icd10, snomed, category
# Reviewed descriptions/status and reasons for empty mappings:
# tests/fixtures/condition_catalog_reference.json.
_CONCEPTS: list[tuple[str, str, str, str]] = [
    # Conditions
    ("Type 2 diabetes mellitus", "E11", "44054006", "Condition"),
    ("Type 1 diabetes mellitus", "E10", "46635009", "Condition"),
    ("Essential hypertension", "I10", "59621000", "Condition"),
    ("Asthma", "J45", "195967001", "Condition"),
    ("COPD", "J44", "13645005", "Condition"),
    ("Coronary artery disease", "I25", "53741008", "Condition"),
    ("Atrial fibrillation", "I48", "49436004", "Condition"),
    ("Heart failure", "I50", "84114007", "Condition"),
    ("Chronic kidney disease", "N18", "709044004", "Condition"),
    ("Hypothyroidism", "E03", "40930008", "Condition"),
    ("Hyperthyroidism", "E05", "34486009", "Condition"),
    ("Hyperlipidaemia", "E78.5", "55822004", "Condition"),
    ("Obesity", "E66", "414916001", "Condition"),
    ("Depression", "F32", "35489007", "Condition"),
    ("Anxiety disorder", "F41", "197480006", "Condition"),
    ("Migraine", "G43", "37796009", "Condition"),
    ("Epilepsy", "G40", "84757009", "Condition"),
    ("Osteoarthritis", "M19", "396275006", "Condition"),
    ("Rheumatoid arthritis", "M06", "69896004", "Condition"),
    ("Osteoporosis", "", "64859006", "Condition"),
    ("Gastro-oesophageal reflux disease", "K21", "235595009", "Condition"),
    ("Coeliac disease", "K90.0", "396331005", "Condition"),
    ("Crohn's disease", "K50", "34000006", "Condition"),
    ("Ulcerative colitis", "K51", "64766004", "Condition"),
    ("Anaemia", "D64", "271737000", "Condition"),
    ("Breast cancer", "C50", "254837009", "Condition"),
    ("Colorectal cancer", "", "", "Condition"),
    ("Prostate cancer", "C61", "399068003", "Condition"),
    ("Stroke", "", "230690007", "Condition"),
    ("Eczema (atopic dermatitis)", "L20", "24079001", "Condition"),
    ("Psoriasis", "L40", "9014002", "Condition"),
    # Allergies
    ("Penicillin allergy", "Z88.0", "", "Allergy"),
    ("Peanut allergy", "Z91.010", "91935009", "Allergy"),
    # Broader "Allergy to other foods" category; not a tree-nut-specific ICD code.
    ("Tree nut allergy", "Z91.018", "", "Allergy"),
    ("Shellfish allergy", "Z91.013", "", "Allergy"),
    ("Egg allergy", "Z91.012", "", "Allergy"),
    ("Milk allergy", "Z91.011", "", "Allergy"),
    ("Pollen allergy (hay fever)", "J30.1", "21719001", "Allergy"),
    ("Latex allergy", "Z91.040", "", "Allergy"),
    ("Aspirin allergy", "Z88.6", "293586001", "Allergy"),
    ("Bee sting allergy", "Z91.030", "", "Allergy"),
    # "Heart attack" alone does not establish acuity or an ICD/SNOMED crosswalk.
    ("Myocardial infarction", "", "", "Condition"),
    ("Acute myocardial infarction", "I21.9", "", "Condition"),
    ("Previous myocardial infarction", "I25.2", "", "Condition"),
]

CONCEPTS: list[dict[str, Any]] = [
    # Curated entries are conditions/allergies, which LOINC (an observation vocabulary)
    # doesn't code — so `loinc` is empty here; LOINC codes come only from the imported set.
    {"label": label, "icd10": icd10, "snomed": snomed, "loinc": "", "category": category}
    for (label, icd10, snomed, category) in _CONCEPTS
]

ALIASES: dict[str, tuple[str, ...]] = {
    "Myocardial infarction": ("heart attack",),
    "Acute myocardial infarction": ("heart attack",),
    "Previous myocardial infarction": ("heart attack",),
}


def _normalise_search(value: str) -> str:
    return " ".join(value.casefold().split())


def catalog_payload() -> dict[str, Any]:
    return {"concepts": CONCEPTS}


TREE_NUT_RULE_VERSION = "condition_catalog_tree_nut_v1"


def normalise_catalog_concept(
    *,
    record_type: str,
    title: str,
    code_system: str | None,
    code: str | None,
    code_display: str | None,
) -> tuple[str | None, str | None]:
    """Correct only the exact legacy tree-nut signature on incoming plaintext.

    Callers supply their effective display (``code_display or title``). Historical
    reads and unrelated edits must retain the coding actually stored.
    """
    if (
        record_type == "allergy"
        and code_system == "icd10"
        and code == "Z91.011"
        and _normalise_search(title) == "tree nut allergy"
        and _normalise_search(code_display or "") == "tree nut allergy"
    ):
        code = next(row["icd10"] for row in CONCEPTS if row["label"] == "Tree nut allergy")
    return code, code_display


async def search_concepts(
    session: Any,
    *,
    preferred_system: str,
    q: str | None,
    category: str | None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Concepts for the coded picker: the curated set always, plus matches from the
    bulk-imported ``medical_codes`` table (full ICD-10 / SNOMED) when the unit's
    preferred system has been imported. Curated wins on a normalised label/alias or
    active-system code clash. Filters curated by ``category`` (Condition/Allergy); the imported
    full set isn't classified, so it's searched across when a query is given.

    With no query, returns just the curated set (a small starting list) — searching
    the huge imported set requires a query.
    """
    from sqlalchemy import func, select

    from app.models.medical_code import MedicalCode

    ql = _normalise_search(q or "")
    cat = category if category in ("Condition", "Allergy") else None

    exact = []
    partial = []
    for concept in CONCEPTS:
        if cat is not None and concept["category"] != cat:
            continue
        terms = [
            _normalise_search(term)
            for term in (concept["label"], *ALIASES.get(concept["label"], ()))
        ]
        if not ql or ql in terms:
            exact.append(concept)
        elif any(ql in term for term in terms):
            partial.append(concept)
    curated = exact + partial
    out: list[dict[str, Any]] = list(curated[:limit])
    seen = {
        _normalise_search(term) for c in out for term in (c["label"], *ALIASES.get(c["label"], ()))
    }
    seen_codes = {c[preferred_system] for c in out if c.get(preferred_system)}

    # Only hit the DB on an actual query and when the unit codes against a system.
    if ql and preferred_system in ("icd10", "snomed", "loinc") and len(out) < limit:
        rows = (
            await session.execute(
                select(MedicalCode.code, MedicalCode.display, MedicalCode.category)
                .where(
                    MedicalCode.system == preferred_system,
                    func.lower(MedicalCode.display).like(f"%{ql}%"),
                )
                .order_by(func.length(MedicalCode.display), MedicalCode.display, MedicalCode.code)
                .limit(limit - len(out))
            )
        ).all()
        for code, display, dbcat in rows:
            key = _normalise_search(display)
            if key in seen or (code and code in seen_codes):
                continue
            seen.add(key)
            if code:
                seen_codes.add(code)
            out.append(
                {
                    "label": display,
                    "icd10": code if preferred_system == "icd10" else "",
                    "snomed": code if preferred_system == "snomed" else "",
                    "loinc": code if preferred_system == "loinc" else "",
                    "category": dbcat or "",
                }
            )
    return out
