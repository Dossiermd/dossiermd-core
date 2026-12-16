"""Lab unit conversion — the Python member of the labs twin.

TWIN: Python app/services/lab_units.py ↔ web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt
↔ iOS Screens/LabsScreen.swift (normaliser / table / canonicalUnit / convertLabValue).
The 11 factors are COPIED, never re-derived (clinically critical);
tests/test_lab_units.py pins the analyte set against the TypeScript file. A trend must never
plot two units on one axis: an unconvertible point is EXCLUDED (``None``), never coerced.
"""

from __future__ import annotations

import re
from collections.abc import Callable


def _div(divisor: float) -> Callable[[float], float]:
    """Into canonical by division (the TS ``mgdl(divisor)`` helper's ``to``)."""
    return lambda v: v / divisor


# analyte -> (canonical unit, {normalised other unit -> conversion INTO canonical})
LAB_UNIT_CONVERSIONS: dict[str, tuple[str, dict[str, Callable[[float], float]]]] = {
    # IFCC (mmol/mol) -> DCCT/NGSP (%)
    "hba1c": ("%", {"mmol/mol": lambda v: v / 10.929 + 2.15}),
    # Lipids: mg/dL -> mmol/L
    "total_cholesterol": ("mmol/L", {"mg/dl": _div(38.67)}),
    "ldl": ("mmol/L", {"mg/dl": _div(38.67)}),
    "hdl": ("mmol/L", {"mg/dl": _div(38.67)}),
    "triglycerides": ("mmol/L", {"mg/dl": _div(88.57)}),
    "glucose_fasting": ("mmol/L", {"mg/dl": _div(18.016)}),
    "glucose_random": ("mmol/L", {"mg/dl": _div(18.016)}),
    "creatinine": ("µmol/L", {"mg/dl": _div(1 / 88.4)}),
    "bilirubin": ("µmol/L", {"mg/dl": _div(1 / 17.1)}),
    "calcium": ("mmol/L", {"mg/dl": _div(4.0)}),
    "hemoglobin": ("g/L", {"g/dl": _div(0.1)}),
}


def normalise_lab_unit(unit: str | None) -> str:
    """Normalise lookup tokens only; preserve punctuation and enzyme units (U/L)."""
    token = "".join(c for c in (unit or "").lower() if not c.isspace() and c != "\ufeff")
    token = token.replace("μ", "µ")
    return re.sub(r"(^|/)u(?=(?:mol|g|iu|l)(?:$|[/·^]))", r"\1µ", token)


def canonical_unit(analyte: str, units: list[str | None]) -> str | None:
    table = LAB_UNIT_CONVERSIONS.get(analyte)
    if table is not None:
        return table[0]
    present = {normalise_lab_unit(u) for u in units if normalise_lab_unit(u)}
    if len(present) != 1:
        return None
    only = next(iter(present))
    return next((u for u in units if normalise_lab_unit(u) == only), None)


def convert_lab_value(
    analyte: str, value: float, from_unit: str | None, target: str | None
) -> float | None:
    f, t = normalise_lab_unit(from_unit), normalise_lab_unit(target)
    if not t or f == t:
        return value
    if not f:
        return None  # a unit-less point in a united series — can't vouch for it
    table = LAB_UNIT_CONVERSIONS.get(analyte)
    if table is None or normalise_lab_unit(table[0]) != t:
        return None
    conv = next((conv for unit, conv in table[1].items() if normalise_lab_unit(unit) == f), None)
    return conv(value) if conv is not None else None
