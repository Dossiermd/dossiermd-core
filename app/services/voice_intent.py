"""Deterministic voice-intent grammar — the offline tier of the voice assistant.

Turns a short spoken utterance ("I took my vitamin D", "weight is 82 kilos", "glucose
5.6", "slept 7 hours", "drank 500 ml of water", "10 units of insulin") into PROPOSED
structured actions. **Pure logic, no DB and no I/O** — the endpoint (``app/api/voice.py``)
decrypts the person's active regimen through the crypto boundary, passes the names in as
``supplements``, calls :func:`parse_intent`, and renders a confirm card from the result.
Nothing is written until the user confirms.

Pipeline (each stage is a plain function, tested through ``tests/test_voice_corpus.py``):

1. :func:`normalise` — how speech engines actually write things: "12,500" → 12500, "5,6" →
   5.6, "120/80" → "120 over 80", "82kg" → "82 kg", "5'10" → "5 foot 10", sentence
   punctuation dropped, fillers ("um", "okay so", "please") removed.
2. :func:`_numbers_to_digits` — spoken cardinals ("one hundred and twenty", colloquial
   "one twenty", "seven and a half", "half a", "a couple of", "10k"). **A number is only ever a
   whole token**, so "spo2", "b12", "d3" and "omega-3" are names, never values.
3. :func:`split_clauses` — "and" / "," / "then" / "but" split an utterance into clauses, but
   only where BOTH sides name something ("7 hours and 30 minutes of sleep" stays one clause).
4. Per clause: questions and negations are refused first (``reason`` says why), then blood
   pressure → water → sleep → dose → vitals → regimen intake → a NEW regimen item. Each metric
   binds the number NEXT TO its own keyword, never "the first number in the sentence".

Safety rules that are pinned by the SAFETY set in ``tests/voice_corpus.py``:
- a negated / skipped / forgotten intake ("I didn't take my metformin") is never proposed;
- a question ("did I take my vitamin D") is never proposed;
- a NEW regimen item needs positive evidence (a known product, a product word, or "took my …"),
  so "I had a headache" does not become a supplement called "Headache";
- a generic phrase ("took my meds") asks which one rather than inventing an item.

Everything is a *proposal* with a confidence — low-confidence guesses are still returned so
the client can pre-fill the confirm card and let the user correct it.
"""

from __future__ import annotations

import datetime
import math
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from app.services.parser_limits import VoiceAdmissionError, finite_number, validate_hypothesis
from app.services.voice_time import MemberVocab, When, clock_at, find_member, night_of, resolve_when

__all__ = ["MemberVocab", "ParsedIntent", "SupplementVocab", "parse_actions", "parse_intent"]


@dataclass
class SupplementVocab:
    """One active regimen item, name already decrypted by the caller."""

    id: uuid.UUID
    name: str
    kind: str  # supplement | medication
    dose: float | None = None
    dose_unit: str | None = None


@dataclass
class ParsedIntent:
    """A proposed structured action. ``kind == "unknown"`` means no confident parse."""

    kind: str  # supplement | measurement | water | sleep | dose | unknown
    confidence: float = 0.0
    summary: str = ""
    # supplement
    supplement_id: uuid.UUID | None = None
    supplement_name: str | None = None
    candidates: list[SupplementVocab] = field(default_factory=list)
    intake_fraction: float | None = None
    intake_amount: float | None = None
    intake_unit: str | None = None
    spoken_count: int | None = None
    # Retain the reader's count for fraction arithmetic after consuming the card's count note.
    # The flat fields above remain available to the corpus matcher and older internal callers.
    intake_quantity: IntakeQuantity | None = None
    # measurement / water (water is metric_type=other, custom_metric="hydration", unit=ml)
    metric_type: str | None = None
    custom_metric: str | None = None
    value: float | None = None
    value2: float | None = None
    unit: str | None = None
    # sleep
    duration_min: int | None = None
    # dose
    dose_kind: str | None = None
    dose_name: str | None = None
    dose_amount: float | None = None
    dose_unit: str | None = None
    # journal (mood on the journal's own 1-5 scale; tags are the journal's "factors")
    mood: int | None = None
    journal_tags: list[str] = field(default_factory=list)
    journal_text: str | None = None
    # symptom → an Episode (kind from the episode vocabulary, severity 0-10)
    symptom_kind: str | None = None
    severity: int | None = None
    ongoing: bool | None = None
    # food: the spoken description; the endpoint matches it against the catalogue. A "weak"
    # food ("had a coffee" — no eat verb, no meal word) survives only if every item matches.
    meal: str | None = None
    food_text: str | None = None
    food_weak: bool = False
    # exercise
    activity_type: str | None = None
    distance_m: float | None = None
    # When it happened (aware, account zone) — None means "now". Sleep uses ``night_of``.
    occurred_at: datetime.datetime | None = None
    night_of: datetime.date | None = None
    # The person the utterance named ("Emma's temperature"); None = the caller's choice.
    member_id: uuid.UUID | None = None
    # Why an ``unknown`` was deliberately NOT turned into a log: "negated" (I didn't take it),
    # "question" (did I take it?) or "generic" (took my meds — which one?). The endpoint must
    # not hand these to the LLM tier, which could otherwise "rescue" them into a log.
    reason: str | None = None


# ==========================================================================================
# 1. Normalisation
# ==========================================================================================

_CHAR_MAP = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})

_DATE_LEADS = (
    "on|the|january|february|march|april|may|june|july|august|september|october|november|"
    "december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)

_FILLERS = {"um", "umm", "uh", "uhh", "er", "erm", "hmm", "okay", "ok", "so", "please", "hey"}


def normalise(text: str) -> list[str]:
    """Lower-case, speech-engine-tolerant token list (see module docstring, step 1)."""
    validate_hypothesis(text)
    s = text.lower().translate(_CHAR_MAP)

    # Decide on the WHOLE comma number: 0,125 is decimal, 1,000 is grouped.
    def comma_number(match: re.Match[str]) -> str:
        number = match.group()
        if re.fullmatch(r"\d{1,3}(,\d{3})+", number) and number.split(",")[0] != "0":
            return number.replace(",", "")
        if re.fullmatch(r"\d+,\d+", number):
            return number.replace(",", ".")
        return number

    s = re.sub(r"(?<![\w.,])\d+(?:,\d+)+(?![\d,])", comma_number, s)
    s = s.replace("°c", " celsius ").replace("°f", " fahrenheit ").replace("°", " degrees ")
    s = s.replace("%", " percent ")
    # Compound units become one token BEFORE "/" turns into "over".
    # Whisper spells the slash out: "98 mg slash DL".
    s = re.sub(
        r"\bmg\s*(?:/|slash|per)\s*(?:dl|decilit(?:er|re))\b"
        r"|\bmilligrams?\s+per\s+decilit(?:er|re)\b",
        " mgdl ",
        s,
    )
    s = re.sub(
        r"\bmmol\s*(?:/|slash|per)\s*(?:l|lit(?:er|re))\b"
        r"|\bmillimoles?(?:\s+per\s+lit(?:er|re))?\b",
        " mmol ",
        s,
    )
    # A short vitals keyword glued to its number ("BG6", "HR72") — only these, since "b12",
    # "d3" and "spo2" are names that must stay whole.
    s = re.sub(r"\b(bg|bp|hr|inr)(\d)", r"\1 \2", s)
    s = re.sub(r"\bmm\s*hg\b|\bmillimet(?:er|re)s?\s+of\s+mercury\b", " mmhg ", s)
    s = re.sub(r"\bbeats?\s+(?:per|a)\s+minute\b", " bpm ", s)
    s = re.sub(r"\bbreaths?\s+(?:per|a)\s+minute\b", " breaths ", s)
    s = re.sub(r"\blit(?:er|re)s?\s+(?:per|a)\s+min(?:ute)?\b", " lpm ", s)
    # Feet and inches written with quote marks: 5'10" → "5 foot 10".
    s = re.sub(r"(\d)\s*'\s*(\d{1,2})\s*(?:\"|''|inches\b|inch\b)?", r"\1 foot \2 ", s)
    s = re.sub(r"(\d)\s*'(?![a-z])", r"\1 foot ", s)
    # Supported intake fractions are atomic BEFORE a BP-style slash is split. Keep them
    # as fraction words so "1/2 mg" cannot be mistaken for an explicit amount of 2 mg.
    slash_fractions = {
        "1/2": "half",
        "1/4": "a quarter",
        "3/4": "three quarters",
        "1/3": "one third",
        "2/3": "two thirds",
    }

    def slash_quantity(m: re.Match[str]) -> str:
        raw = m.group()
        if raw in slash_fractions:
            date_lead = re.search(rf"\b(?:{_DATE_LEADS})\s*$", s[: m.start()])
            time_tail = re.match(r"\s+(?:hours?|hrs?|min|minutes?|mins|ago)\b", s[m.end() :])
            if date_lead or time_tail:
                return raw  # Keep date/time tokens for voice_time, never a dose fraction.
            return slash_fractions[raw]
        return re.sub(r"\s*(?:/|slash)\s*", " over ", raw)

    # Supported fractions stay atomic; other slash readings retain BP's "over" form.
    s = re.sub(r"(?<![\w/])\d+\s*(?:/|\bslash\b)\s*\d+(?![\w/])", slash_quantity, s)
    # "7.30pm" — a dotted clock time (Whisper's British spelling) is a time, not 7.3.
    s = re.sub(r"\b(\d{1,2})\.(\d{2})\s*([ap])\.?\s*m\b\.?", r"\1:\2 \3m", s)
    # Split a number glued to a unit ("82kg", "11pm", "10k"). A letter-led token ("d3", "b12",
    # "spo2", "omega-3") is left whole: it is a name, not a number.
    s = re.sub(r"(?<![a-z\d.])(\d+(?:\.\d+)?)([a-z]+)\b", r"\1 \2", s)
    # Clock times ("6:30") survive; every other punctuation mark becomes a separator. Commas
    # and semicolons survive as a "," token so a spoken list can be split into clauses.
    s = re.sub(r"(?<=\d):(?=\d{2})", "\x00", s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)
    s = s.replace(",", " , ").replace(";", " , ")
    s = re.sub(r"[!?\"():\[\]{}]", " ", s)
    s = s.replace("\x00", ":")
    s = re.sub(r"(?<![a-z\d])-|-(?![a-z\d])", " ", s)
    s = re.sub(r"(?<![a-z])'|'(?![a-z])", " ", s)
    return [t for t in s.split() if t not in _FILLERS]


# ==========================================================================================
# 2. Numbers
# ==========================================================================================

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}  # fmt: skip

_NUM_TOKEN = re.compile(r"^\d+(?:\.\d+)?$")


def _finite(v: float) -> float:
    if not math.isfinite(v) or len(f"{v:.0f}") > 64:
        raise VoiceAdmissionError("unavailable")
    return v


def _fmt(v: float) -> str:
    """82.0 → "82", 5.6 → "5.6", 12500.0 → "12500" (never scientific notation)."""
    _finite(v)
    if v == int(v):
        return str(int(v))
    return f"{v:.6f}".rstrip("0").rstrip(".")


def _is_num(tok: str) -> bool:
    return bool(_NUM_TOKEN.match(tok)) and finite_number(tok) is not None


def _read_words(tokens: list[str], i: int) -> tuple[float, int] | None:
    """Read a spoken cardinal starting at ``tokens[i]``; returns (value, next index)."""
    n = len(tokens)
    total, current = 0.0, 0.0
    last: str | None = None  # unit | teen | tens | hundred | thousand
    hundreds = False
    j = i
    while j < n:
        w = tokens[j]
        if (
            w in ("a", "one")
            and last is None
            and j + 1 < n
            and tokens[j + 1] in ("hundred", "thousand")
        ):
            current, last = 1, "unit"
            j += 1
            continue
        if w in _UNITS:
            u = _UNITS[w]
            if last == "unit" and 0 < current < 10 and u >= 10 and total == 0 and not hundreds:
                current = current * 100 + u  # colloquial "one eighteen" → 118
                last = "tens"
                j += 1
                continue
            if last == "tens" and 0 < u < 10:
                current += u
                last = "unit"
                j += 1
                continue
            if last in (None, "hundred", "thousand"):
                current += u
                last = "unit" if u < 10 else "teen"
                j += 1
                continue
            break  # "five six" is two numbers
        if w == "oh" and last == "unit" and current < 10 and not hundreds and j + 1 < n:
            nxt = tokens[j + 1]
            if nxt in _UNITS and _UNITS[nxt] < 10:  # "one oh five" → 105
                current = current * 100 + _UNITS[nxt]
                j += 2
                last = "unit"
                break
            break
        if w in _TENS:
            t = _TENS[w]
            if last in ("unit", "teen") and 0 < current < 20 and total == 0 and not hundreds:
                # Colloquial pairs: "one twenty" → 120 (a BP), "eleven thirty" → 1130 (a clock
                # time; the sleep handler reads 1130 as 11:30).
                current = current * 100 + t
                last = "tens"
                j += 1
                continue
            if last in (None, "hundred", "thousand"):
                current += t
                last = "tens"
                j += 1
                continue
            break
        if w == "hundred" and last in ("unit", "teen", "tens"):
            current = (current or 1) * 100
            hundreds, last = True, "hundred"
            j += 1
            continue
        if w == "thousand" and last in ("unit", "teen", "tens", "hundred"):
            total += (current or 1) * 1000
            current, last = 0, "thousand"
            j += 1
            continue
        if (
            w == "and"
            and last in ("hundred", "thousand")
            and j + 1 < n
            and (tokens[j + 1] in _UNITS or tokens[j + 1] in _TENS)
        ):
            j += 1  # "one hundred and twenty"
            continue
        break
    if last is None:
        return None
    return total + current, j


def _read_decimal_tail(tokens: list[str], j: int, value: float) -> tuple[float, int]:
    """Consume "point six (two)" and "and a half" after a number."""
    n = len(tokens)
    if j + 1 < n and tokens[j] == "point":
        digits = ""
        k = j + 1
        while k < n and (
            tokens[k] in _UNITS and _UNITS[tokens[k]] < 10 or re.fullmatch(r"\d+", tokens[k])
        ):
            piece = str(_UNITS[tokens[k]]) if tokens[k] in _UNITS else tokens[k]
            if len(digits) + len(piece) + len(_fmt(value)) + 1 > 64:
                raise VoiceAdmissionError("unavailable")
            digits += piece
            k += 1
            if tokens[k - 1] not in _UNITS:
                break  # "5 point 6" — a digit run is a single token
        if digits:
            value = float(f"{int(value)}.{digits}")
            j = k
    part = _mixed_part_at(tokens, j)
    if part is not None:
        value += part
        j += 3
    return value, j


_MIXED_PARTS = {"half": 0.5, "quarter": 0.25}


def _mixed_part_at(tokens: list[str], j: int) -> float | None:
    """The "and a half" / "and a quarter" that completes a spoken number at ``tokens[j]``."""
    if j + 2 < len(tokens) and tokens[j] == "and" and tokens[j + 1] in ("a", "one"):
        return _MIXED_PARTS.get(tokens[j + 2])
    return None


class _SpokenHalf(str):
    """A numeric half from speech, preserving provenance through token-list slicing."""


class _SpokenMixed(str):
    """A mixed number spoken as words ("one and a half"), so a dose factor needs no unit or
    count after it, unlike a typed decimal ("1.5 metformin" stays an unknown amount)."""


def _mixed_token(text: str, tokens: list[str], at: int) -> str:
    return _SpokenMixed(text) if _mixed_part_at(tokens, at) is not None else text


def _numbers_to_digits(tokens: list[str]) -> list[str]:
    """Rewrite spoken numbers as digit tokens (see module docstring, step 2)."""
    out: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < n else ""
        if t == "half" and nxt in ("a", "an"):  # "half a litre", "half an hour"
            out.append(_SpokenHalf("0.5"))
            i += 2
            continue
        if t == "a" and tokens[i + 1 : i + 3] == ["couple", "of"]:
            out.append("2")
            i += 3
            continue
        if t == "an" and nxt in ("hour", "hr"):
            out.append("1")
            i += 1
            continue
        if _is_num(t):
            number = finite_number(t)
            if number is None:
                raise VoiceAdmissionError("unavailable")
            value, j = number, i + 1
            if j < n and tokens[j] in ("k", "thousand"):
                value, j = value * 1000, j + 1
            elif j < n and tokens[j] == "hundred":
                value, j = value * 100, j + 1
            tail_at = j
            value, j = _read_decimal_tail(tokens, j, value)
            out.append(_mixed_token(_fmt(value), tokens, tail_at))
            i = j
            continue
        read = _read_words(tokens, i)
        if read is not None:
            value, j = read
            tail_at = j
            value, j = _read_decimal_tail(tokens, j, value)
            out.append(_mixed_token(_fmt(value), tokens, tail_at))
            i = j
            continue
        out.append(t)
        i += 1
    # "an hour and a half", "2 hours and a half" — the half belongs to the number.
    k = 0
    while k + 4 < len(out):
        if (
            _is_num(out[k])
            and out[k + 1] in ("hour", "hours", "hr", "hrs")
            and out[k + 2 : k + 5] == ["and", "a", "half"]
        ):
            out[k] = _fmt(float(out[k]) + 0.5)
            del out[k + 2 : k + 5]
        k += 1
    return out


def _numbers(tokens: list[str]) -> list[tuple[int, float]]:
    return [(i, float(t)) for i, t in enumerate(tokens) if _is_num(t)]


# ==========================================================================================
# 3. Vocabulary
# ==========================================================================================

_MASS_UNITS = {
    "kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg", "kilogram": "kg",
    "kilograms": "kg", "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "stone": "st", "stones": "st", "st": "st",
}  # fmt: skip
_LEN_UNITS = {"cm": "cm", "centimeter": "cm", "centimeters": "cm", "centimetre": "cm",
              "centimetres": "cm", "m": "m", "meter": "m", "metre": "m", "inch": "in",
              "inches": "in", "in": "in", "foot": "ft", "feet": "ft", "ft": "ft"}  # fmt: skip
_TEMP_UNITS = {"c": "°C", "celsius": "°C", "centigrade": "°C", "f": "°F", "fahrenheit": "°F"}
_GLUCOSE_UNITS = {"mmol": "mmol/L", "mgdl": "mg/dL", "mg": "mg/dL", "milligrams": "mg/dL"}
# Unit words too short or too common to trust anywhere but right after the number.
_ADJACENT_ONLY = {"in", "m", "c", "f", "st", "mg"}


@dataclass
class _Metric:
    metric_type: str
    keywords: tuple[str, ...]
    default_unit: str
    default_unit_imperial: str = ""
    units: dict[str, str] = field(default_factory=dict)
    low: float = 0.0
    high: float = 1e9


_METRICS: list[_Metric] = [
    _Metric(
        "blood_glucose",
        ("blood glucose", "glucose", "blood sugar", "sugar", "sugars", "bg"),
        "mmol/L",
        "mg/dL",
        _GLUCOSE_UNITS,
        low=1,
        high=600,
    ),
    _Metric(
        "weight",
        # "weighted" is how Whisper often writes a spoken "weighed".
        ("weight", "weigh", "weighed", "weighs", "weighing", "weigh in", "weighted"),
        "kg",
        "lb",
        _MASS_UNITS,
        low=1,
        high=500,
    ),
    _Metric("height", ("height", "tall"), "cm", "in", _LEN_UNITS, low=20, high=260),
    # NB: no bare "sat" — it collides with everyday speech ("sat down", "Saturday"). The
    # clinical plural "sats" is safe: nobody says "I sats".
    _Metric(
        "oxygen_saturation",
        (
            "oxygen saturation",
            "pulse ox",
            "pulse oximeter",
            "oxygen",
            "o2",
            "spo2",
            "saturation",
            "sats",
        ),
        "%",
        low=50,
        high=100,
    ),
    _Metric(
        "heart_rate",
        ("resting heart rate", "heart rate", "heartrate", "pulse", "hr", "bpm"),
        "bpm",
        low=25,
        high=250,
    ),
    _Metric(
        "temperature", ("temperature", "temp", "fever"), "°C", "°F", _TEMP_UNITS, low=30, high=45
    ),
    _Metric(
        "respiratory_rate",
        ("respiratory rate", "breathing rate", "respiration", "breaths"),
        "bpm",
        low=4,
        high=60,
    ),
    _Metric("steps", ("steps", "step count"), "steps", low=1, high=200000),
    _Metric("waist", ("waist",), "cm", "in", _LEN_UNITS, low=20, high=250),
    _Metric("hip", ("hip", "hips"), "cm", "in", _LEN_UNITS, low=20, high=250),
    _Metric("peak_flow", ("peak flow",), "L/min", low=50, high=900),
    _Metric("inr", ("inr",), "", low=0.5, high=12),
]
# Longest phrase first, so "resting heart rate" beats "heart rate" and "pulse ox" beats "pulse".
_METRIC_PHRASES: list[tuple[list[str], _Metric]] = sorted(
    ((kw.split(), m) for m in _METRICS for kw in m.keywords), key=lambda p: -len(p[0])
)

_BP_KEYWORDS = (["blood", "pressure"], ["bp"], ["systolic"], ["diastolic"])
_WATER_WORDS = {"water", "hydration"}
_SLEEP_ANCHORS = {"sleep", "slept", "asleep", "bed"}

# Intake verbs. STRICT verbs mean "I consumed a dose"; SOFT verbs ("had", "gave") only count
# when there is other evidence it's a product — "I had a headache" is not a supplement.
_STRICT_VERBS = {"took", "take", "taken", "taking", "takes", "log", "logged", "record",
                 "recorded", "mark", "marked"}  # fmt: skip
_SOFT_VERBS = {"had", "have", "having", "has", "used", "use", "gave", "give", "given",
               "swallowed", "popped", "injected", "inhaled", "applied", "drank", "drink",
               "done"}  # fmt: skip
_TAKE_WORDS = _STRICT_VERBS | _SOFT_VERBS

_NEGATION_WORDS = {
    "didn't", "didnt", "don't", "dont", "haven't", "havent", "hasn't", "hasnt", "not",
    "never", "forgot", "forget", "forgotten", "forgetting", "missed", "miss", "skip",
    "skipped", "skipping", "won't", "wont", "can't", "cant", "cannot", "couldn't", "couldnt",
}  # fmt: skip

_QUESTION_LEADS = (
    ("did", "i"), ("have", "i"), ("should", "i"), ("do", "i"), ("can", "i"), ("could", "i"),
    ("shall", "i"), ("am", "i"), ("when",), ("what",), ("what's",), ("whats",), ("how",),
    ("how's",), ("hows",),
    ("why",), ("which",), ("where",), ("is", "it"), ("do", "you"),
)  # fmt: skip

# Words that say "this is a medicine / supplement" — positive evidence for a new item.
_PRODUCT_WORDS = {"pill", "pills", "tablet", "tablets", "tab", "tabs", "capsule", "capsules",
                  "softgel", "softgels", "gummy", "gummies", "supplement", "supplements",
                  "medication", "medications", "medicine", "medicines", "meds", "med",
                  "dose", "vitamin", "vitamins", "drops", "spray", "inhaler"}  # fmt: skip

# A name made ONLY of these words is a category, not a product — ask which one.
_GENERIC_WORDS = {"all", "morning", "evening", "night", "nightly", "bedtime", "daily", "usual",
                  "regular", "normal", "everything", "stuff", "lot", "vitamin", "vitamins",
                  "supplement", "supplements", "meds", "med", "medication", "medications",
                  "medicine", "medicines", "pill", "pills", "tablet", "tablets", "dose",
                  "doses", "stack", "other", "rest"}  # fmt: skip

# Built-in "this is a real product" lexicon. The endpoint adds the supplement classifier on
# top (``is_known_product``); this list keeps the pure grammar useful without it.
_PRODUCT_LEXICON = {
    # supplements
    "vitamin", "multivitamin", "d3", "d2", "b12", "b6", "k2", "magnesium", "zinc", "iron",
    "calcium", "potassium", "selenium", "iodine", "biotin", "folate", "folic", "creatine",
    "collagen", "probiotic", "probiotics", "melatonin", "omega-3", "omega", "coq10",
    "electrolytes", "ashwagandha", "turmeric", "curcumin", "glucosamine", "psyllium",
    "fibre", "fiber", "whey", "berberine", "rhodiola", "ginseng", "echinacea", "elderberry",
    # common medicines
    "paracetamol", "acetaminophen", "tylenol", "panadol", "calpol", "ibuprofen", "advil",
    "nurofen", "motrin", "aspirin", "naproxen", "aleve", "codeine", "co-codamol", "tramadol",
    "cetirizine", "zyrtec", "loratadine", "claritin", "fexofenadine", "allegra", "benadryl",
    "diphenhydramine", "piriton", "chlorphenamine", "gaviscon", "rennie", "tums", "antacid",
    "imodium", "loperamide", "senna", "laxative", "ventolin", "salbutamol", "albuterol",
    "prednisolone", "prednisone", "antibiotic", "antibiotics", "amoxicillin", "penicillin",
    "insulin", "metformin", "levothyroxine", "warfarin", "eliquis", "xarelto",
}  # fmt: skip
_DRUG_SUFFIXES = ("pril", "sartan", "olol", "dipine", "statin", "formin", "prazole", "oxetine",
                  "pram", "triptan", "cillin", "mycin", "cycline", "floxacin", "tidine", "lukast",
                  "gliptin", "gliflozin", "glutide", "parin", "xaban", "zepam", "zolam",
                  "thyroxine", "semide", "thiazide")  # fmt: skip

# Everyday objects of "took a …" that are NOT supplements (matched singular or plural).
_NON_SUPPLEMENT_OBJECTS = {
    "walk", "nap", "shower", "bath", "break", "breather", "breath", "rest", "seat", "look",
    "photo", "picture", "selfie", "taxi", "cab", "bus", "buse", "train", "day", "turn",
    "chance", "risk", "guess", "moment", "class", "lesson", "call", "note", "screenshot",
    "dump", "leak", "while", "peek", "sip", "bite", "step", "dip", "swim", "run", "jog",
    "hike", "drive", "ride", "trip", "holiday", "vacation", "dive", "stroll", "detour",
    "sick", "off", "one", "it", "them", "some", "kid", "kids", "child", "children", "dog",
    "cat", "car", "age", "ages", "time", "headache", "migraine", "fall", "lunch",
    "breakfast", "dinner", "supper", "meal", "snack", "coffee", "tea", "work", "school",
    "shopping", "out", "home",
}  # fmt: skip

# Medication-class phrases ("my thyroid pill") → how to recognise a member of that class in the
# regimen. Resolved against the person's OWN regimen only; never invents an item.
_CLASS_ALIASES: dict[str, tuple[str, ...]] = {
    "thyroid": ("thyroxine", "levothyroxine", "liothyronine", "eltroxin", "synthroid",
                "euthyrox", "levoxyl", "tirosint"),
    "blood pressure": ("pril", "sartan", "olol", "dipine", "thiazide", "indapamide",
                       "doxazosin", "clonidine"),
    "cholesterol": ("statin", "ezetimibe"),
    "statin": ("statin",),
    "diabetes": ("metformin", "gliclazide", "gliptin", "gliflozin", "glutide", "glipizide"),
    "blood thinner": ("warfarin", "xaban", "dabigatran", "clopidogrel", "eliquis", "xarelto"),
    "water": ("semide", "thiazide", "spironolactone", "indapamide"),
    "stomach": ("prazole", "tidine"),
    "acid": ("prazole", "tidine"),
    "reflux": ("prazole", "tidine"),
    "allergy": ("cetirizine", "loratadine", "fexofenadine", "zyrtec", "claritin", "allegra"),
    "antidepressant": ("oxetine", "pram", "sertraline", "mirtazapine", "venlafaxine"),
    "sleeping": ("melatonin", "zopiclone", "zolpidem"),
    "sleep": ("melatonin", "zopiclone", "zolpidem"),
}  # fmt: skip

_INSULIN_BRANDS = {
    "novorapid", "novolog", "humalog", "fiasp", "lyumjev", "apidra", "admelog", "actrapid",
    "humulin", "novolin", "lantus", "levemir", "tresiba", "toujeo", "basaglar", "abasaglar",
    "semglee", "insulatard",
}  # fmt: skip

_DOSE_UNITS = {
    "unit": "units", "units": "units", "u": "units", "iu": "IU", "mg": "mg", "milligram": "mg",
    "milligrams": "mg", "mcg": "mcg", "ug": "mcg", "microgram": "mcg", "micrograms": "mcg",
    "g": "g", "gram": "g", "grams": "g", "ml": "ml", "milliliter": "ml", "milliliters": "ml",
    "millilitre": "ml", "millilitres": "ml", "puff": "puffs", "puffs": "puffs",
    "drop": "drops", "drops": "drops", "spray": "sprays", "sprays": "sprays",
    "tablet": "tablets", "tablets": "tablets", "tab": "tablets", "tabs": "tablets",
    "pill": "pills", "pills": "pills", "capsule": "capsules", "capsules": "capsules",
    "softgel": "softgels", "softgels": "softgels", "gummy": "gummies", "gummies": "gummies",
    "sachet": "sachets", "sachets": "sachets", "scoop": "scoops", "scoops": "scoops",
    "patch": "patches", "patches": "patches", "teaspoon": "tsp", "teaspoons": "tsp",
    "tsp": "tsp", "tablespoon": "tbsp", "tablespoons": "tbsp", "tbsp": "tbsp",
    "injection": "injections", "injections": "injections",
}  # fmt: skip


@dataclass
class IntakeQuantity:
    fraction: float | None = None
    amount: float | None = None
    unit: str | None = None
    count: int | None = None
    factor: float | None = None  # a mixed number of doses: "one and a half", "1,5 tablets"


FRACTIONS: tuple[float, ...] = (0.25, 1 / 3, 0.5, 2 / 3, 0.75)
FRACTION_LABELS: dict[float, str] = {
    0.25: "quarter dose",
    1 / 3: "third of a dose",
    0.5: "half dose",
    2 / 3: "two-thirds of a dose",
    0.75: "three-quarter dose",
}
_COUNT_UNITS = {"tablet", "tablets", "tab", "tabs", "capsule", "capsules", "pill", "pills"}
_FRACTION_WORDS = {"half", "quarter", "quarters", "third", "thirds"}
# dose_unit values (as _DOSE_UNITS normalises them) that state a dose per tablet or capsule.
_PER_ITEM_UNITS = {"tablets", "capsules", "pills"}
# Words that make "one and a half" a duration or a clock time, not a dose factor.
_TIME_TAIL_WORDS = {
    "hour", "hours", "hr", "hrs", "min", "mins", "minute", "minutes", "sec", "secs", "second",
    "seconds", "day", "days", "week", "weeks", "month", "months", "year", "years", "ago", "past",
    "to", "after", "before", "o'clock",
}  # fmt: skip


def _dose_factor(q: IntakeQuantity, dose_unit: str | None) -> float | None:
    """How many usual doses the intake is, or None when the quantity is not a dose factor."""
    if q.fraction is not None:
        return (q.count or 1) * q.fraction
    if q.factor is not None:
        return q.factor
    if q.count is not None and dose_unit in _PER_ITEM_UNITS:
        return float(q.count)  # "two tablets" of a dose stated per tablet
    return None


def intake_dose_text(q: IntakeQuantity, dose: float | None, dose_unit: str | None) -> str | None:
    """Actual dose text. A factor scales the usual dose; a whole-item count only does so when
    the dose is stated per tablet or capsule, otherwise the usual dose stands."""
    if q.amount is not None:
        unit = f" {q.unit}" if q.unit else ""
        amount = _fmt(round(_finite(q.amount), 2))
        if q.fraction is not None:
            word = {
                0.25: "quarter",
                1 / 3: "a third",
                0.5: "half",
                2 / 3: "two-thirds",
                0.75: "three-quarters",
            }[q.fraction]
            return (
                f"{_fmt(round(_finite(q.amount * q.fraction), 2))}{unit} ({word} of {amount}{unit})"
            )
        return f"{amount}{unit}"
    factor = _dose_factor(q, dose_unit)
    if factor is None or math.isclose(factor, 1):
        return None
    if q.fraction is not None:
        label = FRACTION_LABELS[q.fraction]
        if q.count is not None:
            label = f"{q.count} × {label}"
    else:
        label = f"{_fmt(round(_finite(factor), 2))} × dose"
    if dose is None:
        return label
    unit = f" {dose_unit}" if dose_unit else ""
    return f"{_fmt(round(_finite(dose * factor), 2))}{unit} ({label})"


def intake_summary_suffix(q: IntakeQuantity) -> str:
    """The shared grammar/LLM summary of a dose-factor intake."""
    has_factor = q.fraction is not None or q.factor is not None
    text = intake_dose_text(q, None, None) if has_factor else None
    return f" · {text}" if text else ""


def with_intake_quantity(intent: ParsedIntent, q: IntakeQuantity) -> ParsedIntent:
    """Copy the reader's quantity, consuming counts already included in fraction arithmetic."""
    intent.intake_quantity = q
    intent.intake_fraction = q.fraction
    intent.intake_amount = q.amount
    intent.intake_unit = q.unit
    intent.spoken_count = None if q.fraction is not None else q.count
    return intent


def read_intake_quantity(tokens: list[str], *, consumed: set[int] | None = None) -> IntakeQuantity:
    """Read this intake clause's quantity, excluding the time parser's claimed tokens."""
    # Only the consumed spans matter, so a fixed reference keeps this reader pure.
    if consumed is None:
        when = resolve_when(tokens, datetime.datetime(2000, 1, 3, 12, tzinfo=datetime.UTC))
        consumed = when.consumed if when else set()
    used = set(consumed)
    # Use the time grammar's clock spans even when no "at"/meridiem was spoken.
    for i, t in enumerate(tokens):
        if t in ("half", "quarter") and (clock := clock_at(tokens, i)) is not None:
            used.update(range(i, clock[1]))
    words = [t for i, t in enumerate(tokens) if i not in used]
    q = IntakeQuantity()
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if (
            _is_num(t)
            and not isinstance(t, _SpokenHalf)
            and nxt in _DOSE_UNITS
            and nxt not in _COUNT_UNITS
            and not _clean_name(words[:i])[0]
        ):
            q.amount, q.unit = float(t), _DOSE_UNITS[nxt]
            break
    # A mixed number is the whole quantity: "one and a half metformin" (spoken, so marked by
    # _numbers_to_digits) or a typed "1,5 tablets" before a count unit. Not a duration ("two
    # and a half hours") or an absolute amount ("one and a half mg"), which keep their readings.
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if isinstance(t, _SpokenMixed) and (
            nxt in _COUNT_UNITS or (nxt not in _DOSE_UNITS and nxt not in _TIME_TAIL_WORDS)
        ):
            q.factor = float(t)
            return q
        if (
            _is_num(t)
            and not isinstance(t, _SpokenHalf)
            and nxt in _COUNT_UNITS
            and not float(t).is_integer()
        ):
            q.factor = float(t)
            return q
    fraction_tokens: set[int] = set()
    for i, t in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        value: float | None = None
        width = 1
        if nxt in ("thirds", "quarters") and _is_num(t):
            value = float(t) / (3 if nxt == "thirds" else 4)
            width = 2
        elif t == "half":
            value = 0.5
        elif t == "quarter":
            prev = words[i - 1] if i else ""
            following = words[i + 1 : i + 4]
            time_phrase = nxt in ("past", "to", "after", "hour", "hours", "hr") or following in (
                ["of", "1", "hour"],
                ["of", "a", "hour"],
            )
            of_item = nxt == "of" and words[i + 2 : i + 3] in (["my"], ["a"], ["the"])
            if not time_phrase and (
                prev == "a" or of_item or nxt in {"dose", "tablet", "pill", "capsule"}
            ):
                value = 0.25
        elif t == "third":
            prev = words[i - 1] if i else ""
            if (
                (prev == "a" and nxt == "of")
                or prev == "1"
                or words[i + 1 : i + 4] in (["of", "a", "dose"], ["of", "a", "tablet"])
            ):
                value = 1 / 3
        elif isinstance(t, _SpokenHalf):
            value = 0.5
        fraction = next(
            (f for f in FRACTIONS if value is not None and math.isclose(f, value, abs_tol=1e-6)),
            None,
        )
        if fraction is not None:
            q.fraction = fraction
            fraction_tokens.update(range(i, i + width))
            break
    # A count can accompany a fraction ("two half tablets"), but a fraction's own
    # numerator ("two thirds") is never a count.
    words = [t for i, t in enumerate(words) if i not in fraction_tokens]
    for i, t in enumerate(words):
        if t == "both" and "and" not in words[i + 1 :]:
            q.count = 2
            break
        if _is_num(t) and float(t) >= 2 and float(t).is_integer():
            nxt = words[i + 1] if i + 1 < len(words) else ""
            prev = words[i - 1] if i else ""
            # A count precedes the object, never a strength/number inside its name.
            if nxt in _COUNT_UNITS or (
                nxt
                and nxt not in _DOSE_UNITS
                and prev in _TAKE_WORDS | {"", "my", "the", "a", "of"}
                and nxt not in _NAME_STOP
            ):
                q.count = int(float(t))
                break
    return q


_WEEKDAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


# ==========================================================================================
# Helpers over token lists
# ==========================================================================================


def _find(tokens: list[str], phrase: list[str]) -> list[int]:
    k = len(phrase)
    return [i for i in range(len(tokens) - k + 1) if tokens[i : i + k] == phrase]


def _has(tokens: list[str], phrase: str) -> bool:
    return bool(_find(tokens, phrase.split()))


def _metric_spans(tokens: list[str]) -> list[tuple[int, int, _Metric]]:
    """Non-overlapping metric-keyword spans, longest phrase winning."""
    taken: set[int] = set()
    spans: list[tuple[int, int, _Metric]] = []
    for phrase, metric in _METRIC_PHRASES:
        for i in _find(tokens, phrase):
            rng = set(range(i, i + len(phrase)))
            if rng & taken:
                continue
            taken |= rng
            spans.append((i, i + len(phrase), metric))
    return sorted(spans, key=lambda s: s[0])


def _bp_spans(tokens: list[str]) -> list[int]:
    return sorted(i for kw in _BP_KEYWORDS for i in _find(tokens, kw))


def _negated(tokens: list[str]) -> bool:
    if any(t in _NEGATION_WORDS for t in tokens):
        return True
    joined = " ".join(tokens)
    return bool(re.search(r"\b(?:did|do|have|has|will|could) not\b", joined))


_NOT_YET = re.compile(
    r"\b(?:remember|remind me|need|needs|have got|got|going|want|wants|plan|planning|"
    r"about) to\b|\bgonna\b|\b(?:will|should|must|shall)\b"
)


def _not_yet(tokens: list[str]) -> bool:
    """ "remember to take my vitamin C", "I need to take my metformin", "I'll take it" — an
    intention, not something that happened."""
    return bool(_NOT_YET.search(" ".join(tokens))) or any(t in ("i'll", "ill") for t in tokens)


def _is_question(tokens: list[str], raw: str) -> bool:
    if raw.rstrip().endswith("?"):
        return True
    return any(tuple(tokens[: len(lead)]) == lead for lead in _QUESTION_LEADS)


def _unit_after(tokens: list[str], idx: int, units: dict[str, str]) -> str | None:
    """A unit word right after the number at ``idx`` (skipping "degrees")."""
    for k in (idx + 1, idx + 2):
        if k < len(tokens):
            if tokens[k] in units:
                return units[tokens[k]]
            if tokens[k] != "degrees":
                break
    return None


def _unit_anywhere(tokens: list[str], units: dict[str, str]) -> str | None:
    for t in tokens:
        if t in units and t not in _ADJACENT_ONLY:
            return units[t]
    return None


# ==========================================================================================
# 4. Clause splitting
# ==========================================================================================

_SPLITTERS = {",", "and", "then", "also", "plus", "but"}


def _anchored(tokens: list[str], ctx: _Ctx) -> bool:
    """Does this piece NAME something loggable on its own? Only then may it stand as a
    clause — "30 minutes" or "12 units" are attached to their neighbour."""
    if _metric_spans(tokens) or _bp_spans(tokens):
        return True
    if any(t in _WATER_WORDS or t in _SLEEP_ANCHORS or t in _INSULIN_BRANDS for t in tokens):
        return True
    if "insulin" in tokens or any(t in _TAKE_WORDS for t in tokens):
        return True
    if any(
        t in _EAT_VERBS
        or t in _ACTIVITY_WORDS
        or (t in _MEALS and t != "tea")
        or t in ("mood", "feeling", "feel", "felt", "journal", "diary")
        for t in tokens
    ):
        return True
    if any(_find(tokens, phrase) for phrase, _k in _SYMPTOMS):
        return True
    if any(_find(tokens, re.findall(r"[a-z0-9]+", c.lower())) for c in ctx.custom_metrics):
        return True
    if any(
        _is_num(tokens[i]) and tokens[i + 1] == "over" and _is_num(tokens[i + 2])
        for i in range(len(tokens) - 2)
    ):
        return True
    name = _clean_name(tokens)[0]
    if not name:
        return False
    if _known_product(name, ctx.is_known_product):
        return True
    _best, _ties, score = _match_supplement(name, ctx.supplements)
    return score >= 0.8


def split_clauses(tokens: list[str], ctx: _Ctx | None = None) -> list[list[str]]:
    """Split coordinated pieces. Without a grammar context, retain ambiguous pieces too:
    the LLM tier cannot safely lend one unknown item's quantity to another item's name."""
    # Each piece remembers the splitter before it, so a piece merged back into its neighbour
    # keeps its conjunction ("a cheese sandwich and a coffee" stays one food description).
    if "both" in tokens and "and" in tokens[tokens.index("both") + 1 :]:
        tokens = [t for t in tokens if t != "both"]
    pieces: list[tuple[str | None, list[str]]] = [(None, [])]
    for t in tokens:
        current = pieces[-1][1]
        refused_or = t == "or" and (
            _negated(current) or _not_yet(current) or _is_question(current, "")
        )
        if t in _SPLITTERS or refused_or:
            pieces.append((t, []))
        else:
            pieces[-1][1].append(t)
    pieces = [(s, p) for s, p in pieces if p]
    if ctx is None:
        return [p for _s, p in pieces]
    clauses: list[list[str]] = []
    pending: list[str] = []  # an un-anchored lead piece waits for the next one
    for sep, p in pieces:
        # "Systolic 128, diastolic 82" is ONE reading — the diastolic half joins its systolic.
        pairs_up = "diastolic" in p and clauses and "systolic" in clauses[-1]
        if _anchored(p, ctx) and not pairs_up:
            clauses.append(pending + ([sep] if pending and sep else []) + p)
            pending = []
        elif clauses:
            clauses[-1] = clauses[-1] + ([sep] if sep else []) + p
        else:
            pending += p
    if pending:
        clauses.append(pending)
    return clauses


# ==========================================================================================
# 5. Per-kind handlers
# ==========================================================================================


@dataclass
class _Ctx:
    supplements: list[SupplementVocab]
    unit_system: str
    temperature_unit: str
    is_known_product: Callable[[str], bool] | None
    now: datetime.datetime = field(default_factory=lambda: datetime.datetime.now(tz=datetime.UTC))
    custom_metrics: list[str] = field(default_factory=list)
    raw: str = ""  # the utterance as spoken — journal text keeps its casing
    # The utterance-wide time, for clauses that name none of their own.
    when: When | None = None
    # Carried from the previous clause: "took my vitamin D and magnesium" — the second clause
    # inherits the verb; refusals carry until a clause has its own intake verb.
    verb: str | None = None
    negated: bool = False
    not_yet: bool = False
    question: bool = False


def _num_after_word(tokens: list[str], word: str) -> int | None:
    """Index of the first number within 3 tokens after ``word``'s first occurrence."""
    for i in _find(tokens, [word])[:1]:
        for k in range(i + 1, min(i + 4, len(tokens))):
            if _is_num(tokens[k]):
                return k
    return None


def _bp_action(tokens: list[str], used: set[int]) -> ParsedIntent | None:
    """Blood pressure: "120 over 80" (plausible pairs need no keyword) or a BP keyword with an
    adjacent pair. The pair must be ADJACENT numbers, never the first two anywhere."""
    kw = _bp_spans(tokens)
    pairs: list[tuple[int, int, bool]] = []  # (i of systolic, i of diastolic, via "over")
    # "systolic 128 diastolic 82" — each half named explicitly.
    si, di = _num_after_word(tokens, "systolic"), _num_after_word(tokens, "diastolic")
    if si is not None and di is not None:
        pairs.append((si, di, True))
        kw = kw or [min(si, di) - 1]
    for i in range(len(tokens) - 1):
        if not _is_num(tokens[i]):
            continue
        if (
            i + 2 < len(tokens)
            and (tokens[i + 1] in ("over", "slash", "on", "by") or (kw and tokens[i + 1] == "and"))
            and _is_num(tokens[i + 2])
        ):
            pairs.append((i, i + 2, tokens[i + 1] == "over"))
        elif kw and _is_num(tokens[i + 1]):
            pairs.append((i, i + 1, False))
    if kw:
        after = [p for p in pairs if p[0] > kw[0]]
        pairs = after or pairs
    for si, di, via_over in pairs:
        sys_, dia = float(tokens[si]), float(tokens[di])
        plausible = 60 <= sys_ <= 260 and 30 <= dia <= 160 and sys_ > dia
        if kw or (via_over and plausible):
            used.update((si, di))
            return ParsedIntent(
                kind="measurement",
                metric_type="blood_pressure",
                value=sys_,
                value2=dia,
                unit="mmHg",
                confidence=0.9 if plausible else 0.5,
                summary=f"Blood pressure {_fmt(sys_)}/{_fmt(dia)} mmHg",
            )
    return None


_GLASS_ML = {"glass": 250, "glasses": 250, "cup": 240, "cups": 240, "mug": 300, "mugs": 300,
             "bottle": 500, "bottles": 500}  # fmt: skip
_VOL_ML = {
    "ml": 1.0, "milliliter": 1.0, "millilitre": 1.0, "milliliters": 1.0, "millilitres": 1.0,
    "l": 1000.0, "litre": 1000.0, "litres": 1000.0, "liter": 1000.0, "liters": 1000.0,
}  # fmt: skip


def _water_action(tokens: list[str]) -> ParsedIntent | None:
    if not any(t in _WATER_WORDS for t in tokens):
        return None
    ml: float | None = None
    for i, t in enumerate(tokens):
        if t in _GLASS_ML or t in _VOL_ML:
            per = _GLASS_ML.get(t) or _VOL_ML[t]
            n = float(tokens[i - 1]) if i > 0 and _is_num(tokens[i - 1]) else None
            if n is None and (t in _GLASS_ML or (i > 0 and tokens[i - 1] in ("a", "an", "one"))):
                n = 1.0  # "a glass of water", "a litre of water"
            elif n is None and i + 1 < len(tokens) and _is_num(tokens[i + 1]):
                n = None  # "ml 500" isn't speech; fall through to the bare number
            if n is not None:
                ml = n * per
                break
    if ml is None:
        nums = _numbers(tokens)
        if nums:
            n = nums[0][1]
            ml = n if n >= 20 else n * 1000  # bare "water 2" → litres, "water 750" → ml
    if ml is None:
        # "had water" — a sensible default the card lets you correct.
        return ParsedIntent(
            kind="water",
            metric_type="other",
            custom_metric="hydration",
            value=250.0,
            unit="ml",
            confidence=0.5,
            summary="250 ml of water",
        )
    return ParsedIntent(
        kind="water",
        metric_type="other",
        custom_metric="hydration",
        value=float(int(_finite(ml))),
        unit="ml",
        confidence=0.85,
        summary=f"{_fmt(int(_finite(ml)))} ml of water",
    )


def _sleep_range(tokens: list[str]) -> int | None:
    """ "from 11 to 7", "11pm to 6:30am", "bed at 10:30 … woke up at 6" → minutes."""
    start: tuple[float, bool] | None = None
    end: float | None = None
    for i in range(len(tokens)):
        c = clock_at(tokens, i)
        if c is None:
            continue
        hour, j, explicit = c
        if start is None:
            prev = tokens[i - 1] if i > 0 else ""
            if prev in ("from", "at", "between", "around") or (
                j < len(tokens) and tokens[j] in ("to", "until", "till", "til", "and")
            ):
                start = (hour, explicit)
            continue
        prev = tokens[i - 1] if i > 0 else ""
        if prev in ("to", "until", "till", "til", "and", "at") and not (
            j < len(tokens) and tokens[j] in ("hours", "hour", "hrs", "h")
        ):
            end = hour
            break
    if start is None or end is None:
        return None
    s, explicit = start
    # Without am/pm, a bedtime from 6 to 12 is the evening.
    if not explicit and 6 <= s < 12:
        s += 12
    mins = round(_finite(((end - s) % 24) * 60))
    return mins if 0 < mins <= 20 * 60 else None


def _sleep_action(tokens: list[str]) -> ParsedIntent | None:
    if not any(t in ("sleep", "slept", "asleep", "bed") for t in tokens):
        return None
    mins = _sleep_range(tokens)
    if mins is None:
        norm = " ".join(tokens)
        nums = _numbers(tokens)
        hm = re.search(r"(\d+(?:\.\d+)?) (?:hours?|hrs?|h)\b\D*?(\d+) (?:minutes?|mins?|m)\b", norm)
        h_only = re.search(r"(\d+(?:\.\d+)?) (?:hours?|hrs?|h)\b", norm)
        m_only = re.search(r"(\d+) (?:minutes?|mins?)\b", norm)
        if hm:
            mins = round(_finite(float(hm.group(1)) * 60 + float(hm.group(2))))
        elif h_only:
            mins = round(_finite(float(h_only.group(1)) * 60))
        elif m_only:
            mins = int(m_only.group(1))
        elif nums and ("slept" in tokens or "sleep" in tokens):
            mins = round(_finite(nums[0][1] * 60))  # bare "slept 7" → hours
    if not mins or mins <= 0 or mins > 24 * 60:
        return None
    h, m = divmod(mins, 60)
    label = f"{h}h" + (f" {m}m" if m else "")
    return ParsedIntent(
        kind="sleep",
        duration_min=mins,
        confidence=0.85 if mins <= 16 * 60 else 0.5,
        summary=f"Slept {label}",
    )


_NAME_STOP = {"for", "with", "at", "before", "after", "this", "today", "tonight", "yesterday",
              "now", "ago", "in", "because", "to", "on"}  # fmt: skip


def _name_after(tokens: list[str], i: int) -> list[str]:
    out: list[str] = []
    for t in tokens[i:]:
        if t in _NAME_STOP or _is_num(t):
            break
        out.append(t)
    return out


def _dose_action(tokens: list[str], ctx: _Ctx) -> ParsedIntent | None:
    """Ad-hoc dose: insulin (by word or brand), "<n> <unit> of <name>", "<name> <n> <unit>",
    or a counted known product ("took two paracetamol"). A name that IS a tracked regimen item
    returns None so the intake path logs a proper, adherence-counting SupplementIntake."""
    quantity = read_intake_quantity(tokens, consumed=set())
    if quantity.fraction is not None or quantity.factor is not None:
        return None  # Fractions and dose factors belong to the intake path, incl. NEW items.
    nums = _numbers(tokens)
    brand = next((t for t in tokens if t in _INSULIN_BRANDS), None)
    if brand or "insulin" in tokens:
        amount: float | None = None
        for i, v in nums:
            if i + 1 < len(tokens) and tokens[i + 1] in ("units", "unit", "u", "iu"):
                amount = v
                break
        if amount is None and nums:
            amount = nums[0][1]
        name = brand.title() if brand else "Insulin"
        if amount is None:
            if (
                _clean_name(tokens)[0]
                and _match_supplement(_clean_name(tokens)[0], ctx.supplements)[2] >= 0.8
            ):
                return None  # insulin tracked as a regimen item → intake path
            return ParsedIntent(
                kind="dose",
                dose_kind="insulin",
                dose_name=name,
                dose_amount=None,
                dose_unit="units",
                confidence=0.6,
                summary=f"{name} — how many units?",
            )
        return ParsedIntent(
            kind="dose",
            dose_kind="insulin",
            dose_name=name,
            dose_amount=amount,
            dose_unit="units",
            confidence=0.9,
            summary=f"{_fmt(amount)} units of {name.lower() if not brand else name}",
        )

    if _metric_spans(tokens):
        return None  # "fasting glucose 98 mg" is a reading whose unit sounds like a dose
    found: tuple[float, str, list[str]] | None = None
    for i, v in nums:
        unit_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
        if unit_tok in _DOSE_UNITS:
            j = i + 2
            if j < len(tokens) and tokens[j] == "of":
                j += 1
            after = _name_after(tokens, j)
            if not after:
                # "<name> <n> <unit>": the words just before the number.
                before = [t for t in tokens[:i] if t not in _TAKE_WORDS]
                before = [
                    t for t in before if t not in ("my", "the", "a", "i", "i've", "ive", "some")
                ]
                after = before[-3:]
            found = (v, _DOSE_UNITS[unit_tok], after)
            break
        counted = _name_after(tokens, i + 1)
        if (
            counted
            and len(counted) <= 3
            and _known_product(" ".join(counted), ctx.is_known_product)
        ):
            found = (v, "tablets", counted)  # "took two paracetamol"
            break
    if found is None:
        return None
    amount, unit, name_toks = found
    name = _clean_name(name_toks)[0] or " ".join(name_toks)
    if not name or not any(c.isalpha() for c in name) or _stoplisted(name):
        return None
    _best, _ties, score = _match_supplement(name, ctx.supplements)
    if score >= 0.7:
        return None
    return ParsedIntent(
        kind="dose",
        dose_kind="medication",
        dose_name=name.title(),
        dose_amount=amount,
        dose_unit=unit,
        confidence=0.7,
        summary=f"{_fmt(amount)} {unit} of {name}",
    )


def _metric_actions(tokens: list[str], used: set[int], ctx: _Ctx) -> list[ParsedIntent]:
    spans = _metric_spans(tokens)
    out: list[ParsedIntent] = []
    starts = [s for s, _e, _m in spans]
    for s, e, metric in spans:
        bound = _bind_number(tokens, s, e, used, starts)
        if bound is None:
            continue
        idx, val = bound
        used.add(idx)
        out.append(_metric_value(tokens, idx, val, metric, used, ctx))
    # "I'm 5 foot 10" / "5'10" with no keyword is a height.
    if not any(m.metric_type in ("height", "waist", "hip") for _s, _e, m in spans):
        for i, t in enumerate(tokens):
            if (
                t in ("foot", "feet", "ft")
                and i > 0
                and _is_num(tokens[i - 1])
                and i - 1 not in used
                and 3 <= float(tokens[i - 1]) <= 7
            ):
                used.add(i - 1)
                height = next(m for m in _METRICS if m.metric_type == "height")
                out.append(_metric_value(tokens, i - 1, float(tokens[i - 1]), height, used, ctx))
                break
    return out


def _bind_number(
    tokens: list[str], start: int, end: int, used: set[int], starts: list[int]
) -> tuple[int, float] | None:
    """The number that belongs to a keyword spanning [start, end): the first free number
    after it (up to 5 tokens, never crossing another keyword), else one just before it."""
    nxt_kw = min((s for s in starts if s >= end), default=len(tokens))
    for k in range(end, min(end + 6, nxt_kw)):
        if _is_num(tokens[k]) and k not in used:
            return k, float(tokens[k])
    prv_kw = max((s for s in starts if s < start), default=-1)
    for k in range(start - 1, max(start - 4, prv_kw), -1):
        if k >= 0 and _is_num(tokens[k]) and k not in used:
            return k, float(tokens[k])
    return None


def _metric_value(
    tokens: list[str], idx: int, val: float, metric: _Metric, used: set[int], ctx: _Ctx
) -> ParsedIntent:
    unit = _unit_after(tokens, idx, metric.units) or _unit_anywhere(tokens, metric.units)
    conf_cap = 1.0
    mt = metric.metric_type
    if mt == "blood_glucose" and unit is None:
        # A meter can't read below ~1 mmol/L or 20 mg/dL, so the magnitude decides the unit;
        # only the 25–40 band is genuinely ambiguous (severe hyper in mmol vs hypo in mg/dL).
        if val >= 40:
            unit = "mg/dL"
        elif val < 25:
            unit = "mmol/L"
        else:
            conf_cap = 0.55
    if mt == "temperature" and unit is None:
        unit = "°F" if val >= 45 else "°C"
    if mt == "weight" and unit == "st":
        # "12 stone 4" → 172 lb (stored in pounds: exact, and every client converts it).
        lb = val * 14
        k = idx + 1
        while k < len(tokens) and tokens[k] in ("stone", "stones", "st", "and"):
            k += 1
        if k < len(tokens) and _is_num(tokens[k]) and float(tokens[k]) < 14:
            lb += float(tokens[k])
            used.add(k)
        val, unit = lb, "lb"
    if unit is None:
        if mt == "temperature":
            unit = "°F" if (ctx.temperature_unit or "").upper().startswith("F") else "°C"
        elif ctx.unit_system == "imperial" and metric.default_unit_imperial:
            unit = metric.default_unit_imperial
        else:
            unit = metric.default_unit
    if mt in ("height", "waist", "hip") and unit in ("ft", "in", "m"):
        if unit == "ft":
            inches = 0.0
            k = idx + 2
            if k < len(tokens) and _is_num(tokens[k]) and 0 <= float(tokens[k]) < 12:
                inches = float(tokens[k])
                used.add(k)
            val = (val * 12 + inches) * 2.54
        elif unit == "in":
            val *= 2.54
        else:
            val *= 100
        val, unit = round(_finite(val), 1), "cm"
    low, high = (86.0, 113.0) if unit == "°F" else (metric.low, metric.high)
    conf = 0.9 if low <= val <= high else 0.55
    conf = min(conf, conf_cap)
    label = mt.replace("_", " ")
    tail = f" {unit}" if unit else ""
    return ParsedIntent(
        kind="measurement",
        metric_type=mt,
        value=val,
        unit=unit,
        confidence=conf,
        summary=f"{label} {_fmt(val)}{tail}",
    )


# ==========================================================================================
# 5b. The person's own series, exercise, symptoms, journal, food
# ==========================================================================================


def _custom_metric_actions(tokens: list[str], used: set[int], ctx: _Ctx) -> list[ParsedIntent]:
    """ "energy 7", "pain level 4" — a number beside one of the person's OWN series names."""
    out: list[ParsedIntent] = []
    spans: list[tuple[int, int, str]] = []
    for name in sorted(ctx.custom_metrics, key=lambda n: -len(n.split())):
        phrase = re.findall(r"[a-z0-9]+", name.lower())
        if not phrase:
            continue
        for i in _find(tokens, phrase):
            if not any(s <= i < e for s, e, _n in spans):
                spans.append((i, i + len(phrase), name))
    starts = [s for s, _e, _n in spans]
    for s, e, name in sorted(spans):
        bound = _bind_number(tokens, s, e, used, starts)
        if bound is None:
            continue
        idx, val = bound
        used.add(idx)
        out.append(
            ParsedIntent(
                kind="measurement",
                metric_type="other",
                custom_metric=name,
                value=val,
                confidence=0.85,
                summary=f"{name} {_fmt(val)}",
            )
        )
    return out


_ACTIVITY_WORDS: dict[str, str] = {
    "ran": "running", "run": "running", "running": "running", "jog": "running",
    "jogged": "running", "jogging": "running", "walked": "walking", "walk": "walking",
    "walking": "walking", "hike": "walking", "hiked": "walking", "hiking": "walking",
    "cycled": "cycling", "cycle": "cycling", "cycling": "cycling", "biked": "cycling",
    "bike": "cycling", "rode": "cycling", "swam": "swimming", "swim": "swimming",
    "swimming": "swimming", "rowed": "rowing", "rowing": "rowing", "hiit": "hiit",
    "yoga": "yoga", "pilates": "pilates", "stretched": "stretching", "stretching": "stretching",
    "stretch": "stretching", "gym": "strength_training", "weights": "strength_training",
    "lifting": "strength_training", "lifted": "strength_training",
    "strength": "strength_training", "cardio": "cardio", "workout": "other",
    "exercise": "other", "exercised": "other", "football": "sport", "soccer": "sport",
    "tennis": "sport", "basketball": "sport", "squash": "sport", "badminton": "sport",
    "golf": "sport", "netball": "sport", "rugby": "sport", "cricket": "sport",
    "padel": "sport", "climbing": "sport", "dancing": "sport", "danced": "sport",
}  # fmt: skip
_ACTIVITY_LABELS = {"running": "Run", "walking": "Walk", "cycling": "Ride", "swimming": "Swim",
                    "rowing": "Row", "hiit": "HIIT", "yoga": "Yoga", "pilates": "Pilates",
                    "stretching": "Stretching", "strength_training": "Strength training",
                    "cardio": "Cardio", "sport": "Sport", "other": "Workout"}  # fmt: skip
_DIST_UNITS = {"km": 1000.0, "kms": 1000.0, "kilometer": 1000.0, "kilometers": 1000.0,
               "kilometre": 1000.0, "kilometres": 1000.0, "mile": 1609.344, "miles": 1609.344,
               "mi": 1609.344, "m": 1.0, "meter": 1.0, "meters": 1.0, "metre": 1.0,
               "metres": 1.0}  # fmt: skip
_DISTANCE_ACTIVITIES = {"running", "walking", "cycling", "swimming", "rowing"}


def _exercise_action(tokens: list[str], ctx: _Ctx) -> ParsedIntent | None:
    """ "ran 5 km in 28 minutes", "30 minutes of yoga", "gym for an hour". Needs a duration or a
    distance — "took a walk" alone is conversation, not a workout."""
    activity = next((_ACTIVITY_WORDS[t] for t in tokens if t in _ACTIVITY_WORDS), None)
    if activity is None:
        return None
    joined = " ".join(tokens)
    minutes: float | None = None
    hm = re.search(
        r"(\d+(?:\.\d+)?) (?:hours?|hrs?|h)\b(?:\D*?(\d+) (?:minutes?|mins?)\b)?", joined
    )
    mm = re.search(r"(\d+(?:\.\d+)?) (?:minutes?|mins?|min)\b", joined)
    if hm:
        minutes = float(hm.group(1)) * 60 + (float(hm.group(2)) if hm.group(2) else 0)
    elif mm:
        minutes = float(mm.group(1))
    distance: float | None = None
    for i, t in enumerate(tokens):
        if _is_num(t) and i + 1 < len(tokens) and tokens[i + 1] in _DIST_UNITS:
            distance = float(t) * _DIST_UNITS[tokens[i + 1]]
            break
    if distance is None and activity in _DISTANCE_ACTIVITIES:
        # A bare number after a distance sport: "ran 5" (km, or miles on imperial) or "ran a 5k"
        # (the number pass made that 5000 → metres).
        for i, t in enumerate(tokens):
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if _is_num(t) and nxt not in (
                "minutes",
                "minute",
                "mins",
                "min",
                "hours",
                "hour",
                "hrs",
                "h",
            ):
                v = float(t)
                if minutes is not None and v == minutes:
                    continue
                if v >= 100:
                    distance = v
                elif v > 0:
                    distance = v * (1609.344 if ctx.unit_system == "imperial" else 1000.0)
                break
    if minutes is None and distance is None:
        return None
    if minutes is not None and not 0 < minutes <= 24 * 60:
        return None
    label = _ACTIVITY_LABELS[activity]
    parts = [label]
    if distance is not None:
        km = distance / 1000
        parts.append(
            f"{_fmt(round(_finite(distance / 1609.344), 2))} mi"
            if ctx.unit_system == "imperial"
            else f"{_fmt(round(_finite(km), 2))} km"
        )
    if minutes is not None:
        parts.append(f"{_fmt(round(_finite(minutes)))} min")
    return ParsedIntent(
        kind="exercise",
        activity_type=activity,
        duration_min=round(_finite(minutes)) if minutes is not None else None,
        distance_m=round(_finite(distance), 1) if distance is not None else None,
        confidence=0.8,
        summary=" · ".join(parts),
    )


# (spoken phrase, episode kind). Only the episode vocabulary every client labels — the
# server accepts any string, but an unknown kind would render as a raw key.
_SYMPTOMS: list[tuple[list[str], str]] = sorted(
    [
        (p.split(), k)
        for p, k in [
            ("migraine", "migraine"), ("headache", "headache"), ("asthma attack", "asthma_attack"),
            ("asthma", "asthma_attack"), ("hot flush", "hot_flush"), ("hot flushes", "hot_flush"),
            ("hot flash", "hot_flush"), ("hot flashes", "hot_flush"),
            ("night sweats", "night_sweat"), ("night sweat", "night_sweat"),
            ("seizure", "seizure"), ("panic attack", "panic_attack"),
            ("allergic reaction", "allergy_reaction"), ("vertigo", "vertigo"),
            ("dizzy", "vertigo"), ("dizziness", "vertigo"), ("flu", "flu"),
            ("a cold", "cold"), ("covid", "covid"), ("fever", "fever"),
            ("sore throat", "sore_throat"), ("chest infection", "chest_infection"),
            ("stomach bug", "stomach_bug"), ("food poisoning", "food_poisoning"),
            ("uti", "uti"), ("urine infection", "uti"), ("sprained", "sprain"),
            ("sprain", "sprain"), ("ibd flare", "ibd_flare"), ("crohn's flare", "ibd_flare"),
            ("colitis flare", "ibd_flare"), ("ibs flare", "gut_flare"),
            ("gut flare", "gut_flare"), ("pain flare", "pain_flare"),
            ("back pain", "pain_flare"), ("pots flare", "pots_flare"), ("hypo", "hypo"),
        ]
    ],
    key=lambda p: -len(p[0]),
)  # fmt: skip
_SEVERITY_WORDS = {"mild": 3, "slight": 2, "moderate": 5, "bad": 7, "severe": 8, "terrible": 9,
                   "awful": 9, "horrible": 9, "worst": 10, "excruciating": 10}  # fmt: skip
_SYMPTOM_LABELS = {"asthma_attack": "Asthma attack", "hot_flush": "Hot flush",
                   "night_sweat": "Night sweat", "panic_attack": "Panic attack",
                   "allergy_reaction": "Allergic reaction", "sore_throat": "Sore throat",
                   "chest_infection": "Chest infection", "stomach_bug": "Stomach bug",
                   "food_poisoning": "Food poisoning", "uti": "UTI", "ibd_flare": "IBD flare",
                   "gut_flare": "Gut flare", "pain_flare": "Pain flare", "pots_flare": "POTS flare",
                   "covid": "COVID-19", "hypo": "Hypo", "vertigo": "Dizziness"}  # fmt: skip


def _scale_of_ten(tokens: list[str]) -> float | None:
    """ "6 out of 10" / "6 over 10" / "severity 6" / "level 6" → 6."""
    for i, t in enumerate(tokens):
        if not _is_num(t):
            continue
        if tokens[i + 1 : i + 4] == ["out", "of", "10"] or tokens[i + 1 : i + 3] == ["over", "10"]:
            return float(t)
        if i > 0 and tokens[i - 1] in ("severity", "level", "pain", "intensity"):
            return float(t)
    return None


def _symptom_action(tokens: list[str]) -> ParsedIntent | None:
    if any(t in _STRICT_VERBS for t in tokens):
        return None  # "took paracetamol for my headache" is an intake, not a new episode
    for phrase, kind in _SYMPTOMS:
        for i in _find(tokens, phrase):
            if i > 0 and tokens[i - 1] in ("no", "without", "any"):
                return None
            sev = _scale_of_ten(tokens)
            if sev is None:
                sev = next(
                    (float(_SEVERITY_WORDS[t]) for t in tokens if t in _SEVERITY_WORDS), None
                )
            if sev is None:
                # "headache about a 5" — a lone small number in a symptom clause is its severity.
                lone = [float(t) for t in tokens if _is_num(t) and float(t) <= 10]
                sev = lone[0] if len(lone) == 1 else None
            severity = int(max(0, min(10, round(_finite(sev))))) if sev is not None else None
            past = any(
                t in ("had", "was", "ended", "gone", "over", "passed", "went") for t in tokens
            )
            label = _SYMPTOM_LABELS.get(kind, kind.replace("_", " ").capitalize())
            return ParsedIntent(
                kind="symptom",
                symptom_kind=kind,
                severity=severity,
                ongoing=not past,
                confidence=0.8,
                summary=label + (f" · {severity}/10" if severity is not None else ""),
            )
    return None


# Feeling words → the journal's 1-5 mood, and the ones that are also journal "factors".
_MOOD_WORDS = {
    "great": 5, "amazing": 5, "fantastic": 5, "excellent": 5, "brilliant": 5, "wonderful": 5,
    "good": 4, "happy": 4, "fine": 4, "well": 4, "positive": 4, "calm": 4, "relaxed": 4,
    "okay": 3, "ok": 3, "alright": 3, "meh": 3, "average": 3, "so-so": 3,
    "low": 2, "down": 2, "sad": 2, "tired": 2, "stressed": 2, "anxious": 2, "irritable": 2,
    "grumpy": 2, "lonely": 2, "flat": 2, "bad": 2, "worried": 2, "overwhelmed": 2,
    "awful": 1, "terrible": 1, "rough": 1, "horrible": 1, "depressed": 1, "miserable": 1,
    "dreadful": 1,
}  # fmt: skip
_MOOD_FACTORS = {"tired", "stressed", "anxious", "irritable", "lonely", "worried",
                 "overwhelmed", "calm", "relaxed", "happy", "sad"}  # fmt: skip
_JOURNAL_LEAD = re.compile(
    r"^\s*(?:(?:um+|uh+|okay|ok|so)[\s,]+)*(?:journal|diary|dear diary|note to self|journal entry)"
    r"\s*[:,.\-]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _strip_journal_suffix(text: str) -> str:
    end = len(text)
    while end and (text[end - 1].isspace() or text[end - 1] == "."):
        end -= 1
    start = end - len("please")
    if start >= 0 and text[start:end].lower() == "please":
        previous = text[start - 1] if start else ""
        if not previous or not (previous.isalnum() or previous == "_"):
            end = start
            while end and (text[end - 1].isspace() or text[end - 1] == "."):
                end -= 1
    return text[:end]


def _journal_action(tokens: list[str], ctx: _Ctx) -> ParsedIntent | None:
    """Mood and diary: "mood 4", "my mood is 7 out of 10", "feeling anxious", "journal: …"."""
    text_m = _JOURNAL_LEAD.match(ctx.raw) if ctx.raw else None
    journal_text = (
        text_m.group(1).strip()
        if text_m and tokens and tokens[0] in ("journal", "diary", "dear", "note")
        else None
    )
    if journal_text is not None:
        # The dictation's own end-of-speech artefacts, not the diarist's words.
        journal_text = _strip_journal_suffix(journal_text)
        journal_text = journal_text or None
    mood: int | None = None
    tags: list[str] = []
    if "mood" in tokens:
        i = tokens.index("mood")
        num = next((float(t) for t in tokens[i + 1 : i + 5] if _is_num(t)), None)
        if num is not None:
            out_of_10 = "10" in tokens[i + 2 : i + 8] or num > 5
            v = num / 2 if out_of_10 else num
            mood = int(max(1, min(5, math.floor(v + 0.5))))
    feeling = any(t in ("feeling", "feel", "felt", "feels", "mood", "i'm", "im") for t in tokens)
    if feeling or journal_text is None:
        for i, t in enumerate(tokens):
            if t in _MOOD_WORDS and (feeling or "mood" in tokens):
                score = _MOOD_WORDS[t]
                if any(
                    w in ("not", "never", "hardly", "isn't", "wasn't")
                    for w in tokens[max(0, i - 3) : i]
                ):
                    score = 2 if score >= 4 else 3
                if mood is None:
                    mood = score
                if t in _MOOD_FACTORS:
                    tags.append(t)
    if mood is None and journal_text is None:
        return None
    parts = []
    if mood is not None:
        parts.append(f"Mood {mood}/5")
    if tags:
        parts.append(", ".join(tags))
    if journal_text:
        parts.append(f"“{journal_text[:60]}{'…' if len(journal_text) > 60 else ''}”")
    return ParsedIntent(
        kind="journal",
        mood=mood,
        journal_tags=tags,
        journal_text=journal_text,
        confidence=0.8,
        summary=" · ".join(parts) or "Journal",
    )


_EAT_VERBS = {"ate", "eaten", "eat", "eating", "snacked", "munched", "scoffed"}
_MEALS = {"breakfast": "breakfast", "brunch": "breakfast", "lunch": "lunch", "dinner": "dinner",
          "supper": "dinner", "tea": "dinner", "snack": "snack", "snacks": "snack"}  # fmt: skip


def _meal_for(tokens: list[str], ctx: _Ctx) -> tuple[str | None, set[int]]:
    """An explicit meal ("for breakfast", "lunch was …") and the tokens that said it."""
    for i, t in enumerate(tokens):
        if t not in _MEALS:
            continue
        if t == "tea" and not (i > 0 and tokens[i - 1] == "for"):
            continue  # "a cup of tea" is food; "for tea" is the evening meal
        used = {i}
        if i > 0 and tokens[i - 1] in ("for", "at", "with", "my"):
            used.add(i - 1)
        if i + 1 < len(tokens) and tokens[i + 1] in ("was", "is"):
            used.add(i + 1)
        return _MEALS[t], used
    return None, set()


def _meal_by_clock(at: datetime.datetime) -> str:
    h = at.hour + at.minute / 60
    if 4 <= h < 10.5:
        return "breakfast"
    if 11 <= h < 14.5:
        return "lunch"
    if 17 <= h < 21.5:
        return "dinner"
    return "snack"


_NOT_FOOD = {"day", "time", "headache", "migraine", "nap", "shower", "bath", "break", "look",
             "go", "chance", "rest", "walk", "run", "chat", "call", "meeting", "word", "think",
             "feeling", "fall", "accident", "cold", "flu", "fever", "bad", "good", "great",
             "lot", "fun", "laugh", "cry", "dream", "sleep", "lie", "lie-in", "row", "argument",
             "session", "appointment", "visit", "baby", "operation", "scan", "test",
             "problem", "problems", "issue", "issues", "pain", "night", "morning",
             "week"}  # fmt: skip


def _food_action(tokens: list[str], full: list[str], ctx: _Ctx) -> ParsedIntent | None:
    """ "ate a banana", "had two eggs on toast for breakfast", "lunch was a chicken salad". A
    bare "had X" is only a WEAK food — the endpoint keeps it only if the catalogue knows X.
    The meal is read from ``full`` (the time pass may have taken "for lunch" as a clock time)."""
    meal, _ = _meal_for(full, ctx)
    _m, meal_idx = _meal_for(tokens, ctx)
    eat = next((i for i, t in enumerate(tokens) if t in _EAT_VERBS), None)
    had = next((i for i, t in enumerate(tokens) if t in ("had", "have", "having", "drank")), None)
    start = eat if eat is not None else had
    if start is None and meal is None:
        return None
    body = [
        t
        for i, t in enumerate(tokens)
        if i not in meal_idx
        and (start is None or i > start)
        and t not in ("i", "i've", "ive", "my", "just", "some", "today", "for", "was", "is",
                      "had", "ate")
    ]  # fmt: skip
    while body and body[0] in ("on", "of", ",", "and"):
        body.pop(0)  # "snacked on crisps"
    while body and body[-1] in (",", "and"):
        body.pop()
    desc = " ".join(body).replace(" , ", ", ").strip()
    if not desc or not any(c.isalpha() for c in desc):
        return None
    weak = eat is None and meal is None
    if weak and any(t in _NOT_FOOD or t.rstrip("s") in _NOT_FOOD for t in body):
        return None
    when = ctx.when.at if ctx.when else ctx.now
    meal = meal or _meal_by_clock(when)
    return ParsedIntent(
        kind="food",
        meal=meal,
        food_text=desc,
        food_weak=weak,
        confidence=0.4 if weak else 0.75,
        summary=f"{meal.capitalize()}: {desc}",
    )


# ==========================================================================================
# 6. Regimen intake
# ==========================================================================================

_DROP_PHRASES = [
    rf"\b(?:(?:{_DATE_LEADS}) )?\d+/\d+(?: (?:hours?|hrs?|mins?|minutes?)(?: ago)?| ago)?\b",
    r"\b(?:this|in the) (?:morning|evening|afternoon)\b",
    r"\blast (?:night|week|evening)\b",
    r"\b(?:with|before|after) (?:my |a |the )?"
    r"(?:breakfast|lunch|dinner|supper|food|meal|meals|bed|bedtime)\b",
    r"\bat \d+(?:\.\d+)?(?: [ap]m)?\b",
    r"\b\d+(?:\.\d+)? (?:hours?|hrs?|days?|minutes?|mins?) ago\b",
    r"\bday before\b",
    # The reason for a dose isn't its name: "took paracetamol for my headache".
    r"\bfor (?:my|a|the|his|her|their|your) [a-z']+(?: [a-z']+)?$",
    r"\b(?:to|up|about|just now|right now)\b",
]
_DROP_WORDS = (
    {"i", "i've", "ive", "i'm", "im", "i'd", "id", "me", "my", "the", "a", "an", "some", "of",
     "that", "today", "tonight", "now", "already", "just", "yesterday", "earlier", "also",
     "her", "his", "their", "our", "your", ",",
     "again", "too", "as", "well", "usual", "normal", "am", "pm", "o'clock", "yet", "all",
     "everyday", "daily", "was", "is", "have", "has", "been", "dose", "doses"}
    | _TAKE_WORDS
    | _FRACTION_WORDS
    | {"both", "over"}
    | _NEGATION_WORDS
    | _WEEKDAYS
)  # fmt: skip


def _clean_name(tokens: list[str]) -> tuple[str, bool]:
    """Strip verbs, pronouns, time phrases and product words from a spoken name:
    "took my vitamin d today" → ("vitamin d", False). Returns (name, had a product word).
    "d 3" is joined to "d3" so it matches "Vitamin D3"."""
    s = " ".join(tokens)
    for pat in _DROP_PHRASES:
        s = re.sub(pat, " ", s)
    s = re.sub(r"\b([a-z])\s+(\d{1,2})\b", r"\1\2", s)  # "d 3" → "d3", "b 12" → "b12"
    s = re.sub(r"\bomega\s+(\d)\b", r"omega-\1", s)
    s = re.sub(r"\bco\s*-?\s*q\s*-?\s*10\b|\bcoq\s+10\b", "coq10", s)
    words = [w for w in s.split() if w not in _DROP_WORDS and not _is_num(w)]
    product_word = any(w in _PRODUCT_WORDS for w in words)
    words = [w for w in words if w not in _DOSE_UNITS or w in _PRODUCT_WORDS]
    # "vitamin" is part of a real name ("vitamin d"); other product words are packaging.
    words = [
        w for w in words if w not in _PRODUCT_WORDS or w in ("vitamin", "inhaler", "drops", "spray")
    ]
    return " ".join(words).strip(), product_word


def _norm_name(name: str) -> list[str]:
    """Tokens of a regimen/spoken name for matching: dose strengths dropped ("Vitamin D3 2000 IU"
    → vitamin, d3), letter+digit joined ("d 3" → d3)."""
    s = re.sub(r"[^a-z0-9\- ]", " ", name.lower())
    s = re.sub(r"\b([a-z])\s+(\d{1,2})\b", r"\1\2", s)
    return [t for t in s.split() if not _is_num(t) and t not in _DOSE_UNITS]


_WEAK_NAME_TOKENS = {"vitamin", "vitamins", "oil", "acid", "extract", "complex", "supplement",
                     "powder", "liquid", "plus", "max", "forte", "extra", "strength", "daily",
                     "tea", "root", "leaf", "formula", "blend", "gummies", "gummy"}  # fmt: skip


def _tok_match(w: str, h: str) -> bool:
    if w == h or w.rstrip("s") == h.rstrip("s"):
        return True
    if len(w) <= 2 and h.startswith(w) and h[len(w) :].isdigit():
        return True  # "d" ~ "d3"
    if len(w) >= 4 and h.startswith(w):
        return True  # "levo" ~ "levothyroxine"
    if len(w) >= 5 and len(h) >= 5 and SequenceMatcher(None, w, h).ratio() >= 0.85:
        return True  # STT slip: "metforming" ~ "metformin"
    return False


def _match_supplement(
    name: str, supplements: list[SupplementVocab]
) -> tuple[SupplementVocab | None, list[SupplementVocab], float]:
    """Best supplement for a spoken name + any close ties (for disambiguation). Whole-name
    and token matches rank above the fuzzy ratio."""
    want = _norm_name(name)
    if not want or not supplements:
        return None, [], 0.0
    # Partial and fuzzy matches only count on DISTINCTIVE tokens: sharing "vitamin" or "oil"
    # doesn't make "vitamin c" a Vitamin B12 or "evening primrose oil" a Fish Oil.
    want_strong = [w for w in want if w not in _WEAK_NAME_TOKENS] or want
    scored: list[tuple[float, SupplementVocab]] = []
    for s in supplements:
        have = _norm_name(s.name)
        if not have:
            continue
        have_strong = [h for h in have if h not in _WEAK_NAME_TOKENS] or have
        if all(any(_tok_match(w, h) for h in have) for w in want):
            score = 0.95
        elif hits := [w for w in want_strong if any(_tok_match(w, h) for h in have_strong)]:
            score = 0.6 + 0.3 * len(hits) / len(set(want_strong) | set(have_strong))
        else:
            ratio = SequenceMatcher(None, " ".join(want_strong), " ".join(have_strong)).ratio()
            # A whole-name near-miss only counts when it is CLOSE: "mentolin" (a misheard
            # Ventolin) is 0.71 like "metformin" and must not become a Metformin dose.
            score = min(0.85, ratio) if ratio >= 0.8 else ratio * 0.6
        scored.append((score, s))
    if not scored:
        return None, [], 0.0
    scored.sort(key=lambda t: t[0], reverse=True)
    best_score, best = scored[0]
    ties = [s for sc, s in scored if best_score - sc <= 0.08 and sc >= 0.55]
    return best, ties, best_score


def _class_members(name: str, supplements: list[SupplementVocab]) -> list[SupplementVocab] | None:
    """ "thyroid" / "blood pressure" → the regimen items in that medication class, or None when
    the name isn't a class phrase at all."""
    patterns = _CLASS_ALIASES.get(name)
    if patterns is None:
        return None
    return [s for s in supplements if any(p in s.name.lower() for p in patterns)]


def _known_product(name: str, extra: Callable[[str], bool] | None) -> bool:
    toks = name.split()
    if name in _PRODUCT_LEXICON or any(t in _PRODUCT_LEXICON for t in toks):
        return True
    if "fish oil" in name or "cod liver" in name:
        return True
    if any(t.endswith(sfx) and len(t) > len(sfx) + 2 for t in toks for sfx in _DRUG_SUFFIXES):
        return True
    return bool(extra and extra(name))


def _stoplisted(name: str) -> bool:
    return any(
        t in _NON_SUPPLEMENT_OBJECTS or t.rstrip("s") in _NON_SUPPLEMENT_OBJECTS
        for t in name.split()
    )


def _intake_action(tokens: list[str], ctx: _Ctx) -> ParsedIntent | None:
    # _parse_clause already removed the resolved time span.
    q = read_intake_quantity(tokens, consumed=set())
    suffix = intake_summary_suffix(q)
    name, product_word = _clean_name(tokens)
    verb = next((t for t in tokens if t in _TAKE_WORDS), None) or ctx.verb
    strict = verb in _STRICT_VERBS
    words = name.split()
    if (not words and product_word) or (words and all(w in _GENERIC_WORDS for w in words)):
        return _unknown("generic", "Which one? Say its name — for example “took my vitamin D”.")
    if not name:
        return None

    members = _class_members(name, ctx.supplements)
    if members is not None:
        if not members:
            return _unknown("generic", f"Which {name} medicine? Say its name.")
        return with_intake_quantity(
            ParsedIntent(
                kind="supplement",
                supplement_id=members[0].id,
                supplement_name=members[0].name,
                candidates=members if len(members) > 1 else [],
                confidence=0.8 if len(members) == 1 else 0.6,
                summary=f"Log {members[0].name}{suffix}",
            ),
            q,
        )

    best, ties, score = _match_supplement(name, ctx.supplements)
    if best is not None and score >= 0.55 and (verb or score >= 0.8):
        conf = min(0.95, score) * (1.0 if strict else 0.9 if verb else 0.85)
        return with_intake_quantity(
            ParsedIntent(
                kind="supplement",
                supplement_id=best.id,
                supplement_name=best.name,
                candidates=ties if len(ties) > 1 else [],
                confidence=round(_finite(conf), 2),
                summary=f"Log {best.name}{suffix}",
            ),
            q,
        )

    # A NEW regimen item needs positive evidence: a known product (or a product word) with an
    # intake verb, or an explicit "took my <name>". "I had a headache" has neither.
    if not verb or not _looks_like_supplement_name(name):
        return None
    evidence = product_word or _known_product(name, ctx.is_known_product)
    possessive = "my" in tokens
    if evidence and verb:
        conf = 0.6 if strict else 0.5
    elif strict and possessive:
        conf = 0.45
    else:
        return None
    pretty = name.title()
    return with_intake_quantity(
        ParsedIntent(
            kind="supplement",
            supplement_id=None,
            supplement_name=pretty,
            confidence=conf,
            summary=f"Log {pretty}{suffix}",
        ),
        q,
    )


def _looks_like_supplement_name(name: str) -> bool:
    """A plausible supplement/medication name to propose as a NEW regimen item: 1–4 words,
    has a letter, isn't a common non-supplement 'took a …' object."""
    if not name or len(name) > 48:
        return False
    tokens = name.split()
    if not (1 <= len(tokens) <= 4):
        return False
    if _stoplisted(name):
        return False
    return any(c.isalpha() for c in name)


def _unknown(reason: str | None = None, summary: str = "") -> ParsedIntent:
    return ParsedIntent(kind="unknown", confidence=0.0, summary=summary, reason=reason)


_NEGATED_SUMMARY = "Sounds like you didn't take it — nothing to log."
_NOT_YET_SUMMARY = "Sounds like that hasn't happened yet — nothing to log."
_DIDNT_HAPPEN_SUMMARY = "Sounds like that didn't happen — nothing to log."
_ALTERNATIVE_SUMMARY = "Which one did you take? Say just that one."
_QUESTION_SUMMARY = "That sounds like a question — voice logging only records things you did."


def _parse_clause(clause: list[str], ctx: _Ctx) -> list[ParsedIntent]:
    """Every action in one clause, each stamped with the time the clause (or, failing that,
    the utterance) named."""
    when = resolve_when(clause, ctx.now) or ctx.when
    stripped = [t for i, t in enumerate(clause) if when is None or i not in when.consumed]
    out = _parse_clause_values(stripped or clause, clause, ctx)
    for a in out:
        if a.kind == "sleep":
            a.night_of = night_of(when, ctx.now)
        elif a.kind != "unknown" and when is not None:
            a.occurred_at = when.at
    return out


def _parse_clause_values(tokens: list[str], full: list[str], ctx: _Ctx) -> list[ParsedIntent]:
    """Every action in one clause (BP + its pulse can share a clause). ``tokens`` has the time
    expression removed ("glucose at 8am was 6.1" must not read 8); sleep keeps ``full`` because
    "from 11pm to 6:30" IS its value."""
    own_verb = next((t for t in tokens if t in _TAKE_WORDS), None)
    negated = _negated(tokens) or (ctx.negated and own_verb is None)
    not_yet = _not_yet(tokens) or (ctx.not_yet and own_verb is None)
    question = _is_question(tokens, "") or (ctx.question and own_verb is None)
    if own_verb:
        ctx.verb = own_verb
    ctx.negated = negated
    ctx.not_yet = not_yet
    ctx.question = question
    if question:
        return [_unknown("question", _QUESTION_SUMMARY)]
    # An intake (supplement, dose, water) that didn't happen — or hasn't yet — is never proposed.
    refusal = (
        _unknown("negated", _NEGATED_SUMMARY)
        if negated
        else _unknown("negated", _NOT_YET_SUMMARY)
        if not_yet
        else None
    )

    if "or" in tokens and refusal is None:
        return [_unknown("generic", _ALTERNATIVE_SUMMARY)]

    used: set[int] = set()
    bp = _bp_action(tokens, used)
    if bp is not None:
        return [bp, *_metric_actions(tokens, used, ctx)]

    water = _water_action(tokens)
    if water is not None:
        return [refusal or water]

    sleep = _sleep_action(full)
    if sleep is not None:
        return [sleep]

    dose = _dose_action(tokens, ctx)
    if dose is not None:
        return [refusal or dose]

    metrics = _metric_actions(tokens, used, ctx) + _custom_metric_actions(tokens, used, ctx)
    if metrics:
        return metrics

    # Something that didn't happen — or hasn't yet — is never logged, whatever its kind.
    happened_refusal = (
        _unknown("negated", _DIDNT_HAPPEN_SUMMARY)
        if negated
        else _unknown("negated", _NOT_YET_SUMMARY)
        if not_yet
        else None
    )
    exercise = _exercise_action(tokens, ctx)
    if exercise is not None:
        return [happened_refusal or exercise]

    symptom = _symptom_action(tokens)
    if symptom is not None:
        return [happened_refusal or symptom]

    # The journal handles its own negation ("not feeling great" is a LOW mood, not a refusal).
    journal = _journal_action(tokens, ctx)
    if journal is not None:
        return [journal]

    intake = _intake_action(tokens, ctx)
    if refusal is not None and (intake is not None and intake.kind != "unknown" or ctx.verb):
        return [refusal]
    if intake is not None:
        return [intake]

    food = _food_action(tokens, full, ctx)
    if food is not None:
        return [happened_refusal or food]
    # Nothing loggable, but the clause said something didn't (or hasn't yet) happened —
    # "didn't eat breakfast" — so say so rather than "didn't catch that".
    return [happened_refusal] if happened_refusal is not None else []


# ==========================================================================================
# Public API
# ==========================================================================================


def tokens_for(text: str) -> list[str]:
    """The normalised, number-resolved tokens every stage works on (no leading/trailing
    commas — "Um, journal: …" loses its filler and must not start with ",")."""
    tokens = _numbers_to_digits(normalise(text))
    start, end = 0, len(tokens)
    while start < end and tokens[start] == ",":
        start += 1
    while end > start and tokens[end - 1] == ",":
        end -= 1
    return tokens[start:end]


def detect_member(text: str, members: list[MemberVocab]) -> MemberVocab | None:
    """The unit member an utterance names ("Emma's temperature…"), or None. The endpoint calls
    this BEFORE parsing so the regimen vocabulary it loads is that person's."""
    try:
        return find_member(tokens_for(text), members)[0]
    except (VoiceAdmissionError, OverflowError):
        return None


def _parse_actions(
    text: str,
    *,
    supplements: list[SupplementVocab],
    unit_system: str = "metric",
    temperature_unit: str = "C",
    today: datetime.date | None = None,
    is_known_product: Callable[[str], bool] | None = None,
    now: datetime.datetime | None = None,
    members: list[MemberVocab] | None = None,
    custom_metrics: list[str] | None = None,
) -> list[ParsedIntent]:
    """Every proposed action in an utterance, in spoken order. When nothing is loggable the
    list holds ONE ``unknown`` — with a ``reason`` when the refusal was deliberate.

    ``now`` must be aware and in the account's timezone ("this morning" is THEIR morning);
    it defaults to UTC for callers that don't care about time. ``members`` lets "Emma's
    temperature" resolve to Emma (``member_id`` on every action); ``custom_metrics`` are the
    person's own series names ("energy 7")."""
    ctx = _Ctx(
        supplements=supplements,
        unit_system=unit_system,
        temperature_unit=temperature_unit,
        is_known_product=is_known_product,
        now=now or datetime.datetime.now(tz=datetime.UTC),
        custom_metrics=[c for c in (custom_metrics or []) if c.strip()],
        raw=text,
    )
    tokens = tokens_for(text)
    person, person_idx = find_member(tokens, members or [])
    tokens = [t for i, t in enumerate(tokens) if i not in person_idx]
    if not tokens:
        return [_unknown()]
    if text.rstrip().endswith("?"):
        return [_unknown("question", _QUESTION_SUMMARY)]
    # A time named anywhere applies to every clause that doesn't name its own ("yesterday I
    # took my vitamin D and magnesium").
    ctx.when = resolve_when(tokens, ctx.now)

    # "Journal: …" is ONE diary entry — its commas and "and"s are prose, not a list of logs,
    # and nothing dictated into it (even "didn't take my meds") is parsed as an action.
    if tokens[0] in ("journal", "diary", "dear", "note") and _JOURNAL_LEAD.match(text):
        entry = _journal_action(tokens, ctx)
        if entry is not None:
            if ctx.when is not None:
                entry.occurred_at = ctx.when.at
            if person is not None:
                entry.member_id = person.id
            return [entry]

    actions: list[ParsedIntent] = []
    refusals: list[ParsedIntent] = []
    for clause in split_clauses(tokens, ctx):
        for a in _parse_clause(clause, ctx):
            if a.reason == "generic" and a.summary == _ALTERNATIVE_SUMMARY:
                return [a]  # An alternative intake never proposes either item or a partial batch.
            (refusals if a.kind == "unknown" else actions).append(a)

    if person is not None:
        for a in actions:
            a.member_id = person.id
    if actions:
        return actions
    return [
        next((r for r in refusals if r.reason == "negated"), None)
        or (refusals[0] if refusals else _unknown())
    ]


def parse_actions(
    text: str,
    *,
    supplements: list[SupplementVocab],
    unit_system: str = "metric",
    temperature_unit: str = "C",
    today: datetime.date | None = None,
    is_known_product: Callable[[str], bool] | None = None,
    now: datetime.datetime | None = None,
    members: list[MemberVocab] | None = None,
    custom_metrics: list[str] | None = None,
) -> list[ParsedIntent]:
    try:
        validate_hypothesis(text)
        return _parse_actions(
            text,
            supplements=supplements,
            unit_system=unit_system,
            temperature_unit=temperature_unit,
            today=today,
            is_known_product=is_known_product,
            now=now,
            members=members,
            custom_metrics=custom_metrics,
        )
    except (VoiceAdmissionError, OverflowError, ZeroDivisionError):
        return [
            ParsedIntent(
                kind="unknown",
                reason="unavailable",
                summary="Voice entry isn't available for this input.",
            )
        ]


def parse_intent(
    text: str,
    *,
    supplements: list[SupplementVocab],
    unit_system: str = "metric",
    temperature_unit: str = "C",
    today: datetime.date | None = None,
    is_known_product: Callable[[str], bool] | None = None,
    now: datetime.datetime | None = None,
    members: list[MemberVocab] | None = None,
    custom_metrics: list[str] | None = None,
) -> ParsedIntent:
    """The FIRST proposed action of an utterance (see :func:`parse_actions`)."""
    return parse_actions(
        text,
        supplements=supplements,
        unit_system=unit_system,
        temperature_unit=temperature_unit,
        today=today,
        is_known_product=is_known_product,
        now=now,
        members=members,
        custom_metrics=custom_metrics,
    )[0]
