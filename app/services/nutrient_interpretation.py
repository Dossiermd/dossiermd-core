"""Pure nutrient reference assessments. Twins: web nutrition.ts, Kotlin/Swift Nutrients.

Adult NIH/FNB Tolerable Upper Intake Level literals; independent of DRI goals.
No patient reads, persisted eligibility, system clock or network lookup lives here.
"""

import re
from datetime import date
from math import isfinite
from typing import Any

UPPER_LIMIT_VERSION = "nih-fnb-adult-ul-2026-10-16-v1"

#: The nine micronutrients every client's Nutrients view shows (web MICRONUTRIENT_KEYS).
MICRONUTRIENT_KEYS = [
    "vitamin_a_ug",
    "vitamin_c_mg",
    "vitamin_d_iu",
    "vitamin_b12_ug",
    "folate_ug",
    "iron_mg",
    "calcium_mg",
    "magnesium_mg",
    "zinc_mg",
]


def _reference(
    key: str,
    amount: float | None,
    unit: str,
    source_suffix: str,
    *,
    min_age: int = 19,
    max_age: int | None = None,
    scope: str = "all_sources",
    form: str | None = None,
    availability: str = "established",
) -> dict[str, Any]:
    return {
        "key": key,
        "amount": amount,
        "unit": unit,
        "min_age": min_age,
        "max_age": max_age,
        "population": "general_adult",
        "source": "NIH/FNB",
        "source_url": f"https://ods.od.nih.gov/factsheets/{source_suffix}-HealthProfessional/",
        "scope": scope,
        "form": form,
        "availability": availability,
        "version": UPPER_LIMIT_VERSION,
    }


NUTRIENT_UPPER_LIMITS = (
    _reference("vitamin_c_mg", 2000, "mg", "VitaminC"),
    _reference("vitamin_d_iu", 4000, "IU", "VitaminD"),
    _reference("iron_mg", 45, "mg", "Iron"),
    _reference("calcium_mg", 2500, "mg", "Calcium", max_age=50),
    _reference("calcium_mg", 2000, "mg", "Calcium", min_age=51),
    _reference("zinc_mg", 40, "mg", "Zinc"),
    _reference("magnesium_mg", 350, "mg", "Magnesium", scope="supplements"),
    _reference(
        "vitamin_a_ug",
        None,
        "µg",
        "VitaminA",
        scope="preformed",
        form="preformed vitamin A",
        availability="form_required",
    ),
    _reference(
        "folate_ug",
        None,
        "µg",
        "Folate",
        scope="synthetic",
        form="synthetic folic acid",
        availability="form_required",
    ),
    _reference("vitamin_b12_ug", None, "µg", "VitaminB12", availability="not_established"),
)


def _civil_date(value: Any) -> date | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def age_band(context: dict[str, Any]) -> str | None:
    """Resolve age only; an adult age never establishes population applicability."""
    as_of = _civil_date(context.get("as_of"))
    if as_of is None:
        return None
    if context.get("birth_date") is not None:
        born = _civil_date(context["birth_date"])
        if born is None or born > as_of:
            return None
        lower = upper = as_of.year - born.year - ((as_of.month, as_of.day) < (born.month, born.day))
    else:
        year = context.get("birth_year")
        if type(year) is not int or not 1 <= year <= as_of.year:
            return None
        lower, upper = as_of.year - year - 1, as_of.year - year
    if lower >= 19 and upper <= 50:
        return "19_50"
    if lower >= 51:
        return "51_plus"
    return None


def nutrient_upper_limit(
    key: str,
    context: dict[str, Any],
    evidence: dict[str, Any],
    basis: str,
    *,
    references: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assess unrounded amounts in the named scope; above is a known lower bound."""
    band = age_band(context)
    rows = NUTRIENT_UPPER_LIMITS if references is None else references
    reference = next(
        (
            row
            for row in rows
            if row["key"] == key
            and row["population"] == "general_adult"
            and band is not None
            and row["min_age"] <= (19 if band == "19_50" else 51)
            and (row["max_age"] is None or (band == "19_50" and row["max_age"] >= 50))
        ),
        None,
    )
    supplemental = reference is not None and reference["scope"] == "supplements"
    sources = [] if supplemental else [evidence["food"]]
    if basis != "food_only":
        sources.append(
            evidence["planned_supplements" if basis == "planned" else "recorded_supplements"]
        )
    values = [source.get(key, 0) for source in sources]
    valid = [isinstance(v, (int, float)) and isfinite(v) and v >= 0 for v in values]
    total = sum(v for v, usable in zip(values, valid, strict=True) if usable and v > 0)
    amount = total if total > 0 and isfinite(total) else None

    def result(status: str, reason: str) -> dict[str, Any]:
        return {
            "status": status,
            "amount": amount,
            "reference": reference,
            "basis": basis,
            "reason": reason,
        }

    if band is None or context.get("population") != "general_adult":
        return result("not_assessable", "person_unknown")
    if reference is None or reference["availability"] == "not_established":
        return result("not_established", "no_reference")
    if reference["availability"] == "form_required":
        return result("not_assessable", "form_unknown")
    if supplemental and basis == "food_only":
        return result("not_assessable", "source_scope_missing")
    if amount is not None and amount > reference["amount"]:
        return result("above", "above")
    complete = evidence["planned_complete"] if basis == "planned" else evidence["complete"]
    if basis == "recorded" and evidence["unquantified_doses"] > 0:
        complete = False
    if amount is None or not all(valid) or not complete:
        return result("not_assessable", "intake_incomplete")
    return result("within", "within")


def food_interpretation(
    day_totals: dict[date, dict[str, float]],
    *,
    keys: list[str],
    complete: bool,
    references: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Food-only reference metadata for report/hub outputs.

    One entry per civil day with the day's UNROUNDED food totals for ``keys`` and an assessment
    per key that the reference dataset names. The server never knows the population, so every
    assessment is ``person_unknown``; a client may compare the same day values locally after an
    explicit general-adult choice. Age is assessed as of each food day, never today. No
    supplement contribution is ever added here: these outputs are recorded FOOD only.
    """
    rows = list(NUTRIENT_UPPER_LIMITS if references is None else references)
    assessed = {row["key"] for row in rows}
    days: list[dict[str, Any]] = []
    for day in sorted(day_totals):
        nutrients = {k: v for k, v in day_totals[day].items() if k in keys}
        context = {"as_of": day.isoformat(), "birth_date": None, "birth_year": None}
        context["population"] = "unknown"
        evidence = {
            "food": nutrients,
            "recorded_supplements": {},
            "planned_supplements": {},
            "unquantified_doses": 0,
            "complete": complete,
            "planned_complete": complete,
        }
        days.append(
            {
                "day": day.isoformat(),
                "nutrients": nutrients,
                "assessments": {
                    k: nutrient_upper_limit(k, context, evidence, "food_only", references=rows)
                    for k in keys
                    if k in assessed
                },
            }
        )
    return {
        "basis": "food_only",
        "reference_version": rows[0]["version"] if rows else UPPER_LIMIT_VERSION,
        "references": rows,
        "days": days,
        "complete": complete,
    }
