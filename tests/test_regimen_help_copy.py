"""Supplement & reminder help says what the regimen code does — on web, Android AND iOS.

The help center ships three copies of the same articles: ``shared/src/help/content/*.tsx`` (the
web app and the marketing site), Android ``ui/help/HelpContent.kt``, and iOS
``Help/HelpContent.swift`` + ``Help/HelpContentB.swift``. After dose schedules and timed reminders
shipped, the phone copies
still described five fixed frequencies and a "time of day" dropdown, and all three told patients
that logging a dose "completes the earliest due reminder" — but logging is decoupled from
reminders: ``log_intake`` never touches an event, and a day's reminder clears once that day's
expected doses are logged (``satisfied_supplement_days``) while the tick rolls it forward.

A static scan, like ``tests/test_libreview_client_policy.py``: it fails on the stale sentence
itself, on whichever platform brings it back, and on a platform that drops a current one.
"""

from __future__ import annotations

import pathlib
import re

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_SOURCES = {
    "web": (
        "shared/src/help/content/supplements.tsx",
        "shared/src/help/content/reminders-calendar.tsx",
    ),
    "android": ("android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",),
    "ios": ("ios/DossierMD/Help/HelpContent.swift", "ios/DossierMD/Help/HelpContentB.swift"),
}

#: Claims that stopped being true. Each one was on at least one platform.
_STALE = (
    # Logging never completes or advances a reminder.
    "completes the earliest due reminder",
    "resolves the due occurrence",
    "advances the schedule",
    # Adherence is schedule-aware, not per-frequency; the five fixed frequencies are gone.
    "frequency-aware",
    "twice daily, three times daily, weekly, or as needed",
    # One logged dose doesn't satisfy a twice-daily day.
    "once you log a dose on a given day",
    # An edit keeps the schedule's own time zone, so re-saving never moves it.
    "save it again so its reminders follow",
    # Supply history lists only ledger entries: counts, refills and dose-size changes, never a
    # logged dose or a threshold edit, and at most 100 of them.
    "supply history lists every change",
)

#: What the code does now — every platform must say it.
_CURRENT = (
    "specific days",
    "on/off cycle",
    "remind me at these times",
    # Logging vs reminders.
    "never resolves or advances",
    # Reminders and "today" go by the schedule's own zone.
    "the schedule's time zone",
    "not due today",
    # A scheduled item with nothing due yet shows no percentage — "As needed" is only as-needed.
    "shows no percentage",
    # Supply tracking: each logged dose counts,
    # a count is ground truth, a recorded amount counts as such, private items raise no alert,
    # and alerts are checked on opening the app and never arrive overnight.
    "tracking your supply",
    "count against your supply",
    "a count replaces the running total",
    "counts as half a dose",
    "aren't linked to an item",
    "lists your counts, refills and changes to how much a dose uses",
    # Each entry keeps its own unit, and the count that changed the unit is locked.
    "each in the unit it was recorded in",
    "a count entered when you changed the unit can't be removed",
    "you keep private gets no alert",
    "the app checks for these when you open it, and alerts never arrive overnight",
)


def _text(platform: str) -> str:
    """The article prose of one platform, markup and literal-splitting removed, lower-cased."""
    raw = "\n".join((_ROOT / path).read_text(encoding="utf-8") for path in _SOURCES[platform])
    if platform == "web":
        raw = raw.replace('{" "}', " ")
        raw = re.sub(r"<[^>]+>", " ", raw)
    else:
        # "…first half " +\n "second half…" -> one literal.
        raw = re.sub(r'"\s*\+\s*"', "", raw)
        raw = raw.replace('\\"', '"')
    return re.sub(r"\s+", " ", raw).casefold()


@pytest.mark.parametrize("platform", sorted(_SOURCES))
def test_no_help_copy_repeats_a_retired_regimen_claim(platform: str) -> None:
    text = _text(platform)
    stale = [claim for claim in _STALE if claim.casefold() in text]
    assert stale == [], f"{platform} help still says: {stale}"


@pytest.mark.parametrize("platform", sorted(_SOURCES))
def test_every_platform_describes_the_current_regimen_behaviour(platform: str) -> None:
    text = _text(platform)
    missing = [claim for claim in _CURRENT if claim.casefold() not in text]
    assert missing == [], f"{platform} help is missing: {missing}"
