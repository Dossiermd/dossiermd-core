"""When and who — the time and person resolution of the voice grammar.

Pure functions over the normalised token list produced by ``voice_intent.normalise`` (+ its
number pass). No DB, no clock of its own: the caller passes ``now`` as an AWARE datetime in the
account's timezone (``User.timezone``, binding dates convention), so "this morning" means the
person's morning, not the server's.

- :func:`resolve_when` — "yesterday", "last night", "this morning", "at 8", "7:30 pm",
  "2 hours ago", "on Monday", "before bed" → an aware datetime (never in the future), plus the
  token indices it consumed so the value handlers don't mistake "8" in "at 8am" for a reading.
- :func:`night_of` — the night a sleep entry belongs to ("last night" → yesterday).
- :func:`find_member` — "Emma's temperature", "gave Dad…", "for Sam" → a member of the unit.
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import dataclass

from app.services.parser_limits import VoiceAdmissionError, finite_number

_TIME_TOKEN = re.compile(r"^(\d{1,2}):(\d{2})$")
_NUM_TOKEN = re.compile(r"^\d+(?:\.\d+)?$")

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Clock time a named part of the day stands for.
_SLOTS: dict[str, datetime.time] = {
    "morning": datetime.time(8, 0),
    "breakfast": datetime.time(8, 0),
    "lunch": datetime.time(12, 30),
    "lunchtime": datetime.time(12, 30),
    "afternoon": datetime.time(15, 0),
    "dinner": datetime.time(18, 30),
    "supper": datetime.time(18, 30),
    "evening": datetime.time(19, 0),
    "tonight": datetime.time(19, 0),
    "bedtime": datetime.time(22, 0),
    "bed": datetime.time(22, 0),
    "night": datetime.time(22, 0),
}


# A number followed by one of these is a value with its unit, never "at <clock>".
_NOT_CLOCK_FOLLOWERS = {
    "stone", "stones", "st", "kg", "kgs", "kilo", "kilos", "lb", "lbs", "pound", "pounds", "cm",
    "mm", "ml", "l", "litre", "litres", "liter", "liters", "mg", "mcg", "units", "unit", "u",
    "iu", "percent", "bpm", "steps", "km", "miles", "mile", "mi", "m", "over", "degrees", "c",
    "f", "mmol", "mgdl", "minutes", "mins", "min", "hours", "hrs", "puffs", "tablets", "glasses",
    "cups", "foot", "feet", "ft", "inches", "in", "out",
}  # fmt: skip

# A part-of-day word is a TIME only in a time phrase ("this morning", "with breakfast") —
# otherwise it's a name ("evening primrose oil") or a meal the food handler wants.
_SLOT_LEADS = {"this", "in", "at", "with", "before", "after", "for", "last", "during", "by",
               "yesterday", "saturday", "sunday", "monday", "tuesday", "wednesday",
               "thursday", "friday"}  # fmt: skip


def _is_num(tok: str) -> bool:
    return bool(_NUM_TOKEN.match(tok)) and finite_number(tok) is not None


def clock_at(tokens: list[str], i: int) -> tuple[float, int, bool] | None:
    """A clock time at ``tokens[i]`` → (hour as a float, next index, am/pm was given).
    Accepts "11", "11 pm", "6:30 am", and "1130" (spoken "eleven thirty")."""
    t = tokens[i]
    if t in ("half", "quarter"):
        j = i + 1
        relation = tokens[j] if j < len(tokens) else ""
        if relation in ("past", "after", "to"):
            j += 1
        elif t == "quarter":
            return None
        if j < len(tokens) and tokens[j] in ("half", "quarter"):
            raise VoiceAdmissionError("unavailable")
        c = clock_at(tokens, j) if j < len(tokens) else None
        if c is None:
            return None
        hour, end, meridiem = c
        offset = 0.5 if t == "half" else 0.25
        return (hour - offset if relation == "to" else hour + offset) % 24, end, meridiem
    m = _TIME_TOKEN.match(t)
    if t in ("midnight", "noon", "midday"):
        return (0.0 if t == "midnight" else 12.0), i + 1, True
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
    elif _is_num(t) and "." not in t:
        v = int(t)
        if v <= 24:
            h, mi = v, 0
        elif 100 <= v <= 1259 and v % 100 < 60:
            h, mi = v // 100, v % 100
        else:
            return None
    else:
        return None
    j = i + 1
    mer = None
    if j < len(tokens) and tokens[j] in ("am", "pm", "a", "p"):
        mer = tokens[j][0]
        j += 1
        if j < len(tokens) and tokens[j] == "m":
            j += 1
    if mer == "p" and h < 12:
        h += 12
    if mer == "a" and h == 12:
        h = 0
    if h > 24 or mi > 59:
        return None
    return h + mi / 60, (j if mer else i + 1), mer is not None


@dataclass
class When:
    """A resolved time expression. ``at`` is aware (the caller's zone); ``day_offset`` is the
    number of days back the utterance named (0 = today / unspecified)."""

    at: datetime.datetime
    day_offset: int
    consumed: set[int]
    explicit_day: bool


def resolve_when(tokens: list[str], now: datetime.datetime) -> When | None:
    """The time an utterance says something happened, or None when it names no time (the
    caller then uses "now"). The result is never later than ``now``."""
    consumed: set[int] = set()
    joined = " ".join(tokens)
    day_offset = 0
    explicit_day = False
    clock: datetime.time | None = None
    clock_has_meridiem = False
    absolute: datetime.datetime | None = None

    def mark(phrase: list[str]) -> bool:
        k = len(phrase)
        for i in range(len(tokens) - k + 1):
            if tokens[i : i + k] == phrase:
                consumed.update(range(i, i + k))
                return True
        return False

    # "2 hours ago", "30 minutes ago", "3 days ago".
    m = re.search(
        r"(?:^| )(\d+(?:\.\d+|/\d+)?) (hours?|hrs?|minutes?|mins?|days?) ago(?: |$)", joined
    )
    quarter = re.search(r"(?:^| )(?:a )?quarter (?:of (?:a|an|1) )?(hour|hr) ago(?: |$)", joined)
    relative = quarter or m
    if relative:
        amount = "0.25" if quarter else relative.group(1)
        numerator, _, denominator = amount.partition("/")
        n = finite_number(numerator)
        divisor = finite_number(denominator) if denominator else 1.0
        if n is None or divisor is None or divisor <= 0:
            raise VoiceAdmissionError("unavailable")
        n /= divisor
        # datetime cannot represent a relative interval larger than its calendar.
        if not 0 <= n <= 3652058:
            raise VoiceAdmissionError("unavailable")
        unit = relative.group(1 if quarter else 2)
        delta = (
            datetime.timedelta(hours=n)
            if unit.startswith("h")
            else datetime.timedelta(minutes=n)
            if unit.startswith("m")
            else datetime.timedelta(days=n)
        )
        absolute = now - delta
        mark(relative.group().strip().split())
        if unit.startswith("d"):
            day_offset, explicit_day, absolute = int(n), True, None

    if mark(["the", "day", "before", "yesterday"]) or mark(["day", "before", "yesterday"]):
        day_offset, explicit_day = 2, True
    elif mark(["the", "night", "before", "last"]) or mark(["night", "before", "last"]):
        day_offset, explicit_day, clock = 2, True, _SLOTS["night"]
    elif "yesterday" in tokens:
        mark(["yesterday"])
        day_offset, explicit_day = 1, True
    elif mark(["last", "night"]):
        day_offset, explicit_day, clock = 1, True, _SLOTS["night"]
    elif mark(["last", "evening"]):
        day_offset, explicit_day, clock = 1, True, _SLOTS["evening"]
    else:
        for wi, weekday in enumerate(_WEEKDAYS):
            if weekday in tokens:
                idx = tokens.index(weekday)
                consumed.add(idx)
                if idx > 0 and tokens[idx - 1] in ("on", "last"):
                    consumed.add(idx - 1)
                back = (now.weekday() - wi) % 7
                day_offset, explicit_day = back, True
                break

    # A clock time: "at 8", "8 am", "7:30 pm" (a bare number only counts after "at" or with
    # am/pm — "weight 82" must stay a weight).
    for i in range(len(tokens)):
        if i in consumed:
            continue
        c = clock_at(tokens, i)
        if c is None:
            continue
        hour, j, meridiem = c
        colon = ":" in tokens[i]
        after_at = i > 0 and tokens[i - 1] in ("at", "around", "about")
        if not (meridiem or colon or after_at):
            continue
        if (
            not (meridiem or colon)
            and i + 1 < len(tokens)
            and tokens[i + 1] in _NOT_CLOCK_FOLLOWERS
        ):
            continue  # "weighed in at 12 stone 4" — a value with its unit, not a clock time
        h = int(hour) % 24
        clock = datetime.time(h, round((hour - int(hour)) * 60) % 60)
        clock_has_meridiem = meridiem
        consumed.update(range(i, j))
        if after_at:
            consumed.add(i - 1)
        break

    # A named part of the day: "this morning", "with breakfast", "before bed", "tonight".
    if clock is None:
        for word, t in _SLOTS.items():
            if word in tokens:
                idx = tokens.index(word)
                if word == "bed" and not (idx > 0 and tokens[idx - 1] in ("before", "at")):
                    continue  # "went to bed at 11" is a sleep range, not a slot
                lead = tokens[idx - 1] if idx > 0 else ""
                if word != "tonight" and lead not in _SLOT_LEADS and lead not in ("the", "my"):
                    continue
                if lead in ("the", "my") and not (idx > 1 and tokens[idx - 2] in _SLOT_LEADS):
                    continue
                consumed.add(idx)
                if lead in _SLOT_LEADS or lead in ("the", "my"):
                    consumed.add(idx - 1)
                    if lead in ("the", "my"):
                        consumed.add(idx - 2)
                clock = t
                clock_has_meridiem = True  # a slot is never ambiguous about am/pm
                break

    if absolute is not None:
        at = min(absolute, now)
        return When(
            at=at, day_offset=(now.date() - at.date()).days, consumed=consumed, explicit_day=True
        )
    if not explicit_day and clock is None:
        return None

    day = now.date() - datetime.timedelta(days=day_offset)
    t = clock or now.timetz().replace(tzinfo=None)
    at = datetime.datetime.combine(day, t, tzinfo=now.tzinfo)
    if at > now and clock is not None and not clock_has_meridiem and not explicit_day:
        # "at 10" said at 7 am means 10 pm last night, not 10 am today.
        for _ in range(2):
            if at <= now:
                break
            at -= datetime.timedelta(hours=12)
    if at > now:
        at = now  # speech never logs the future
    return When(
        at=at,
        day_offset=(now.date() - at.date()).days,
        consumed=consumed,
        explicit_day=explicit_day,
    )


def night_of(when: When | None, now: datetime.datetime) -> datetime.date:
    """The night a sleep entry belongs to: the night that ENDED this morning unless the
    utterance named another ("on Monday night", "the night before last")."""
    if when is None or not when.explicit_day:
        return now.date() - datetime.timedelta(days=1)
    return when.at.date() if when.day_offset >= 1 else now.date() - datetime.timedelta(days=1)


# ==========================================================================================
# Person
# ==========================================================================================


@dataclass
class MemberVocab:
    """A person in the unit a spoken name can resolve to (names are Tier-0 plaintext)."""

    id: uuid.UUID
    name: str
    relation: str | None = None  # the stored relationship_label ("Father", "Daughter"…)
    is_self: bool = False


_RELATION_WORDS: dict[str, str] = {
    "dad": "father", "daddy": "father", "father": "father", "papa": "father",
    "mum": "mother", "mom": "mother", "mummy": "mother", "mommy": "mother", "mother": "mother",
    "mama": "mother", "son": "son", "daughter": "daughter", "wife": "wife",
    "husband": "husband", "partner": "partner", "brother": "brother", "sister": "sister",
    "grandma": "grandmother", "granny": "grandmother", "nan": "grandmother",
    "nana": "grandmother", "grandmother": "grandmother", "grandpa": "grandfather",
    "grandad": "grandfather", "granddad": "grandfather", "grandfather": "grandfather",
}  # fmt: skip

# After a name, these make it the subject ("Emma took", "Sam has a fever").
_SUBJECT_FOLLOWERS = {"took", "takes", "had", "has", "have", "is", "was", "weighs", "weighed",
                      "slept", "drank", "ate", "got", "needed", "used", "walked", "ran",
                      "measured", "felt", "feels"}  # fmt: skip
_OBJECT_LEADS = {"for", "gave", "give", "given", "to"}


def find_member(
    tokens: list[str], members: list[MemberVocab]
) -> tuple[MemberVocab | None, set[int]]:
    """The unit member an utterance is about, or None (the caller keeps the active person).
    A name only counts in a person position — possessive ("Emma's"), after "for"/"gave", before
    a verb, or leading the utterance — so a member called "Mark" doesn't eat "mark it taken"."""
    if not members:
        return None, set()
    first_names: dict[str, list[MemberVocab]] = {}
    for m in members:
        for tok in re.findall(r"[a-z]+", m.name.lower()):
            if len(tok) >= 2:
                first_names.setdefault(tok, []).append(m)
    for i, raw in enumerate(tokens):
        possessive = raw.endswith("'s")
        tok = raw[:-2] if possessive else raw
        prev = tokens[i - 1] if i > 0 else ""
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        # Relationship words: "gave dad…", "my son's temperature".
        rel = _RELATION_WORDS.get(tok)
        if rel is not None:
            hits = [m for m in members if (m.relation or "").strip().lower() == rel]
            if len(hits) == 1 and (
                possessive or prev in _OBJECT_LEADS | {"my"} or nxt in _SUBJECT_FOLLOWERS or i == 0
            ):
                used = {i} | ({i - 1} if prev == "my" else set())
                return hits[0], used
            continue
        cands = first_names.get(tok, [])
        if len(cands) != 1:
            continue
        if possessive or prev in _OBJECT_LEADS or nxt in _SUBJECT_FOLLOWERS or i == 0:
            return cands[0], {i}
    return None, set()
