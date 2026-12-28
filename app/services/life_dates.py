"""Impossible life dates (a future birth or death, death before birth): the ONE rule set.

The members API refuses them (422), an import and a health-history intake leave the bad value
out, and the data-quality page lists the ones already stored. A backup restore and a move-out
copy keep what was stored: those are the person's only copy.

A living person born more than ``MAX_LIVING_AGE_YEARS`` ago is refused and listed too, but an
import and a disconnect copy keep that birth: it is usually right, and the death is what is missing.
"""

from __future__ import annotations

import datetime
from typing import Any

LIFE_DATE_FIELDS = frozenset(
    {"birth_year", "birth_date", "is_deceased", "deceased_on", "deceased_on_approximate"}
)
MAX_LIVING_AGE_YEARS = 120


def life_date_errors(
    *,
    birth_year: int | None,
    birth_date: datetime.date | None,
    is_deceased: bool | None,
    deceased_on: datetime.date | None,
    deceased_on_approximate: bool | None,
    changed: set[str] | frozenset[str],
    impossible_only: bool = False,
) -> list[dict[str, Any]]:
    """Impossible life dates as FastAPI-validation-shaped errors (the clients already render
    a list detail as sentences). Messages name the field, never the value.

    Compares at the coarsest precision the data has: an approximate date of passing is only
    its year. The death checks run only when the person IS deceased, so a stale
    ``deceased_on`` left on a living person (Android can't clear it) never blocks an edit.
    There is deliberately no ``birth_year == birth_date.year`` rule — Android can't clear
    ``birth_date``, so it would refuse a legitimate year-only correction.
    ``impossible_only`` leaves out the check for a living person's age.
    Assist twin (never the guard): web/src/lib/lifeDates.ts ``lifeDatesProblem``."""
    # +1 day: a caller whose local date is already ahead of UTC may enter "today".
    latest = datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=1)
    errors: list[tuple[str, str]] = []
    if birth_year is not None and birth_year > latest.year:
        errors.append(("birth_year", "Birth year can't be in the future."))
    if birth_date is not None and birth_date > latest:
        errors.append(("birth_date", "Date of birth can't be in the future."))
    # The caller's local date may also still be behind UTC: judge the age on the earliest one.
    oldest_year = (latest - datetime.timedelta(days=2)).year - MAX_LIVING_AGE_YEARS
    born = birth_year if birth_date is None else birth_date.year
    if not impossible_only and not is_deceased and born is not None and born < oldest_year:
        errors.append(
            (
                "birth_year" if birth_date is None else "birth_date",
                f"This person would be over {MAX_LIVING_AGE_YEARS} years old. "
                "Mark them as deceased or correct when they were born.",
            )
        )
    if is_deceased and deceased_on is not None:
        if deceased_on > latest:
            errors.append(("deceased_on", "Date of passing can't be in the future."))
        before_birth = (birth_year is not None and deceased_on.year < birth_year) or (
            birth_date is not None
            and (
                deceased_on.year < birth_date.year
                if deceased_on_approximate
                else deceased_on < birth_date
            )
        )
        if before_birth:
            # Point at what the caller changed: the date of passing unless only a birth
            # field was sent (then that field — the stored death is not what they edited).
            if "deceased_on" in changed or "is_deceased" in changed:
                loc = "deceased_on"
            elif "birth_date" in changed:
                loc = "birth_date"
            elif "birth_year" in changed:
                loc = "birth_year"
            else:  # only deceased_on_approximate was sent
                loc = "deceased_on"
            errors.append((loc, "Date of passing can't be before the date of birth."))
    return [{"type": "value_error", "loc": ["body", f], "msg": m} for f, m in errors]


def drop_impossible_life_dates(values: dict[str, Any]) -> int:
    """Blank the impossible dates among an imported person's ``LIFE_DATE_FIELDS`` in place;
    returns how many. A future birth goes first, so a good date of passing isn't judged
    against it; a date of passing before the birth is the one left out."""
    dropped = 0
    while errors := life_date_errors(**values, changed=LIFE_DATE_FIELDS, impossible_only=True):
        values[errors[0]["loc"][1]] = None
        dropped += 1
    if dropped and values["deceased_on"] is None:
        values["deceased_on_approximate"] = False
    return dropped
