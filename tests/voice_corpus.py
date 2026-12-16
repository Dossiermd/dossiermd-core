"""Golden utterance corpus for the voice-intent grammar (``app/services/voice_intent.py``).

Data plus the one matcher (``mismatches``) — ``tests/test_voice_corpus.py`` runs it.

Every entry is also replayed through ``NOISE`` (how speech engines actually punctuate and
pad an utterance), so a case only passes if it survives transcription noise too.

Expectation keys are compared as a SUBSET of the parsed action:
- any ``ParsedIntent`` field (``kind``, ``metric_type``, ``value``, ``unit`` …), numbers with
  a small tolerance;
- ``supplement`` — the matched regimen item's name (``supplement_id`` must be set);
- ``new_supplement`` — the proposed NEW item's name, case-insensitive (``supplement_id`` None);
- ``dose_name`` is compared case-insensitively;
- ``at`` — ``occurred_at`` as "YYYY-MM-DD HH:MM" in NOW's zone (absent key = not checked;
  ``None`` = the utterance named no time);
- ``night_of`` — ISO date; ``member`` — the MEMBERS name the utterance resolved to;
- ``reason`` — why nothing is proposed (``negated`` / ``question`` / ``generic``).

``actions`` lists every action of a multi-action utterance, in spoken order. Every case is
parsed at NOW, with MEMBERS and the CUSTOM series names available.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

# Monday 28 September 2026, 3 pm in London — "yesterday" is Sunday the 27th.
NOW = datetime.datetime(2026, 9, 28, 15, 0, tzinfo=ZoneInfo("Europe/London"))

# (name, relationship_label, is_self)
MEMBERS: list[tuple[str, str | None, bool]] = [
    ("Alex Morgan", None, True),
    ("Emma Morgan", "Daughter", False),
    ("Sam Morgan", "Son", False),
    ("Pat Morgan", "Father", False),
]

# The person's own measurement series.
CUSTOM: list[str] = ["Energy", "Pain level"]

# The regimen every case is parsed against (a realistic mixed stack).
REGIMEN: list[tuple[str, str]] = [
    ("Vitamin D3 2000 IU", "supplement"),
    ("Magnesium Glycinate", "supplement"),
    ("Fish Oil", "supplement"),
    ("Vitamin B12", "supplement"),
    ("Metformin 500 mg", "medication"),
    ("Lisinopril", "medication"),
    ("Levothyroxine", "medication"),
]

M = {"kind": "measurement"}


def _m(metric: str, value: float, unit: str | None = None, **kw: object) -> dict:
    d: dict = {**M, "metric_type": metric, "value": value}
    if unit is not None:
        d["unit"] = unit
    return d | kw


def _bp(sys_: float, dia: float) -> dict:
    return _m("blood_pressure", sys_, "mmHg", value2=dia)


def _water(ml: float) -> dict:
    return {"kind": "water", "value": ml, "unit": "ml", "custom_metric": "hydration"}


def _sleep(minutes: int) -> dict:
    return {"kind": "sleep", "duration_min": minutes}


def _dose(name: str, amount: float | None, unit: str | None, kind: str = "medication") -> dict:
    return {
        "kind": "dose",
        "dose_name": name,
        "dose_amount": amount,
        "dose_unit": unit,
        "dose_kind": kind,
    }


def _supp(name: str) -> dict:
    return {"kind": "supplement", "supplement": name}


# (utterance, expectation, parse options)
CASES: list[tuple[str, dict, dict]] = [
    # --- blood pressure ------------------------------------------------------------------
    ("120 over 80", _bp(120, 80), {}),
    ("blood pressure 120 over 80", _bp(120, 80), {}),
    ("my blood pressure is 135/85", _bp(135, 85), {}),
    ("BP 142/91", _bp(142, 91), {}),
    ("bp was one twenty over eighty", _bp(120, 80), {}),
    ("blood pressure one hundred and twenty over eighty", _bp(120, 80), {}),
    ("blood pressure one thirty five over eighty five", _bp(135, 85), {}),
    ("blood pressure 120 80", _bp(120, 80), {}),
    ("my bp is 118 over 76 this morning", _bp(118, 76), {}),
    ("pressure reading 128 over 84, blood pressure", _bp(128, 84), {}),
    ("systolic 128 diastolic 82", _bp(128, 82), {}),
    # Verbatim Whisper transcripts from scripts/voice_eval.py (large-v3-turbo, 2026-09-28).
    ("Systolic 128, diastolic 82.", _bp(128, 82), {}),
    ("Weighted at 12 stone 4.", _m("weight", 172, "lb"), {}),
    ("Fasting glucose 98 mg slash DL.", _m("blood_glucose", 98, "mg/dL"), {}),
    ("BG6.", _m("blood_glucose", 6, "mmol/L"), {}),
    ("Migraine 7 slash 10.", {"kind": "symptom", "symptom_kind": "migraine", "severity": 7}, {}),
    (
        "Took my listenopril at 7.30pm yesterday.",
        _supp("Lisinopril") | {"at": "2026-09-27 19:30"},
        {},
    ),
    (
        "Journal. Long day at work, feeling tired.",
        {"kind": "journal", "journal_text": "Long day at work, feeling tired"},
        {},
    ),
    ("Took two puffs of mentolin.", _dose("mentolin", 2, "puffs"), {}),
    ("one eighteen over seventy six", _bp(118, 76), {}),
    ("BP one forty over ninety", _bp(140, 90), {}),
    ("blood pressure's 140 over 90", _bp(140, 90), {}),
    # --- weight ------------------------------------------------------------------------------
    ("weight is 82 kilos", _m("weight", 82, "kg"), {}),
    ("my weight is 82.5 kg", _m("weight", 82.5, "kg"), {}),
    ("I weigh 180 pounds", _m("weight", 180, "lb"), {}),
    ("weighed 79 kg this morning", _m("weight", 79, "kg"), {}),
    ("weight 180", _m("weight", 180, "lb"), {"unit_system": "imperial"}),
    ("weight 82", _m("weight", 82, "kg"), {}),
    ("weight eighty two point five", _m("weight", 82.5, "kg"), {}),
    ("weighed in at 12 stone 4", _m("weight", 172, "lb"), {}),
    ("I weigh 11 stone", _m("weight", 154, "lb"), {}),
    ("82kg weight", _m("weight", 82, "kg"), {}),
    ("weight seventy five kilos", _m("weight", 75, "kg"), {}),
    # --- height ------------------------------------------------------------------------------
    ("height 178 cm", _m("height", 178, "cm"), {}),
    ("height 5 foot 10", _m("height", 177.8, "cm"), {"unit_system": "imperial"}),
    ("I'm 5 foot 10", _m("height", 177.8, "cm"), {}),
    ("I am 6 feet tall", _m("height", 182.9, "cm"), {}),
    ("height 5'10\"", _m("height", 177.8, "cm"), {}),
    # --- glucose -----------------------------------------------------------------------------
    ("glucose 5.6", _m("blood_glucose", 5.6, "mmol/L"), {}),
    ("glucose 5,6", _m("blood_glucose", 5.6, "mmol/L"), {}),
    ("blood sugar is 110", _m("blood_glucose", 110, "mg/dL"), {}),
    ("blood sugar 100", _m("blood_glucose", 100, "mg/dL"), {"unit_system": "imperial"}),
    ("blood sugar 6.1", _m("blood_glucose", 6.1, "mmol/L"), {"unit_system": "imperial"}),
    ("my sugar was 7.2 before breakfast", _m("blood_glucose", 7.2, "mmol/L"), {}),
    ("glucose one hundred and ten", _m("blood_glucose", 110, "mg/dL"), {}),
    ("fasting glucose 98 mg/dl", _m("blood_glucose", 98, "mg/dL"), {}),
    ("glucose 6 mmol", _m("blood_glucose", 6, "mmol/L"), {}),
    ("BG 6", _m("blood_glucose", 6, "mmol/L"), {}),
    ("glucose 5 point 6", _m("blood_glucose", 5.6, "mmol/L"), {}),
    # --- temperature -------------------------------------------------------------------------
    ("temperature 38.2", _m("temperature", 38.2, "°C"), {}),
    ("temp is 101.3", _m("temperature", 101.3, "°F"), {}),
    ("temperature 37.5", _m("temperature", 37.5, "°C"), {"temperature_unit": "F"}),
    ("my temperature is 37 point 5", _m("temperature", 37.5, "°C"), {}),
    ("fever of 39", _m("temperature", 39, "°C"), {}),
    ("temperature 99.1 fahrenheit", _m("temperature", 99.1, "°F"), {}),
    ("temp 38 degrees", _m("temperature", 38, "°C"), {}),
    # --- oxygen / pulse / respiration --------------------------------------------------------
    ("oxygen 97", _m("oxygen_saturation", 97, "%"), {}),
    ("SpO2 is 96 percent", _m("oxygen_saturation", 96, "%"), {}),
    ("spo2 96%", _m("oxygen_saturation", 96, "%"), {}),
    ("oxygen saturation ninety eight", _m("oxygen_saturation", 98, "%"), {}),
    ("pulse ox 95", _m("oxygen_saturation", 95, "%"), {}),
    ("pulse 72", _m("heart_rate", 72, "bpm"), {}),
    ("my pulse is 72", _m("heart_rate", 72, "bpm"), {}),
    ("resting heart rate 58", _m("heart_rate", 58, "bpm"), {}),
    ("heart rate 110 after running", _m("heart_rate", 110, "bpm"), {}),
    ("72 bpm", _m("heart_rate", 72, "bpm"), {}),
    ("breathing rate 16", _m("respiratory_rate", 16), {}),
    ("sats 97", _m("oxygen_saturation", 97, "%"), {}),
    ("temp 100.4 degrees", _m("temperature", 100.4, "°F", confidence=0.9), {}),
    # --- steps & other metrics ---------------------------------------------------------------
    ("10000 steps", _m("steps", 10000, "steps"), {}),
    ("10,000 steps", _m("steps", 10000, "steps"), {}),
    ("walked 12,500 steps today", _m("steps", 12500, "steps"), {}),
    ("ten thousand steps", _m("steps", 10000, "steps"), {}),
    ("ten thousand five hundred steps", _m("steps", 10500, "steps"), {}),
    ("10k steps", _m("steps", 10000, "steps"), {}),
    ("step count 8432", _m("steps", 8432, "steps"), {}),
    ("waist 86 cm", _m("waist", 86, "cm"), {}),
    ("peak flow 450", _m("peak_flow", 450), {}),
    ("inr 2.4", _m("inr", 2.4), {}),
    # --- water -------------------------------------------------------------------------------
    ("500 ml of water", _water(500), {}),
    ("drank 500ml of water", _water(500), {}),
    ("a glass of water", _water(250), {}),
    ("had a glass of water", _water(250), {}),
    ("drank two glasses of water", _water(500), {}),
    ("1.5 litres of water", _water(1500), {}),
    ("half a litre of water", _water(500), {}),
    ("I drank a bottle of water", _water(500), {}),
    ("a couple of glasses of water", _water(500), {}),
    ("water 750 ml", _water(750), {}),
    ("had water", _water(250), {}),
    ("drank a litre of water", _water(1000), {}),
    # --- sleep -------------------------------------------------------------------------------
    ("slept 7 hours", _sleep(420), {}),
    ("slept seven and a half hours", _sleep(450), {}),
    ("slept 7 and a half hours", _sleep(450), {}),
    ("I got 6 hours 45 minutes of sleep", _sleep(405), {}),
    ("7 hours and 30 minutes of sleep", _sleep(450), {}),
    ("slept badly, about 5 hours", _sleep(300), {}),
    ("slept 7.5 hours last night", _sleep(450), {}),
    ("slept from 11 to 7", _sleep(480), {}),
    ("slept from 11pm to 6:30am", _sleep(450), {}),
    ("slept from eleven thirty to seven", _sleep(450), {}),
    ("went to bed at 10:30 and woke up at 6", _sleep(450), {}),
    ("slept 8", _sleep(480), {}),
    ("slept 90 minutes", _sleep(90), {}),
    # --- doses -------------------------------------------------------------------------------
    ("10 units of insulin", _dose("insulin", 10, "units", "insulin"), {}),
    ("took 10 units of insulin", _dose("insulin", 10, "units", "insulin"), {}),
    ("took my insulin, 12 units", _dose("insulin", 12, "units", "insulin"), {}),
    ("insulin 8", _dose("insulin", 8, "units", "insulin"), {}),
    ("8 units of Novorapid", _dose("novorapid", 8, "units", "insulin"), {}),
    ("lantus 22 units", _dose("lantus", 22, "units", "insulin"), {}),
    ("took 2 puffs of ventolin", _dose("ventolin", 2, "puffs"), {}),
    ("400 mg of ibuprofen", _dose("ibuprofen", 400, "mg"), {}),
    ("ibuprofen 400 mg", _dose("ibuprofen", 400, "mg"), {}),
    ("took two paracetamol", _dose("paracetamol", 2, "tablets"), {}),
    ("took 2 tablets of paracetamol", _dose("paracetamol", 2, "tablets"), {}),
    ("gave Emma 5 ml of Calpol", _dose("calpol", 5, "ml") | {"member": "Emma Morgan"}, {}),
    ("took 1 cetirizine", _dose("cetirizine", 1, "tablets"), {}),
    # --- regimen intake ----------------------------------------------------------------------
    ("I took my vitamin D", _supp("Vitamin D3 2000 IU"), {}),
    ("I took my vitamin d.", _supp("Vitamin D3 2000 IU"), {}),
    ("took vitamin D", _supp("Vitamin D3 2000 IU"), {}),
    ("I took my Vitamin D 3", _supp("Vitamin D3 2000 IU"), {}),
    ("took my vitamin d three", _supp("Vitamin D3 2000 IU"), {}),
    ("took my D3", _supp("Vitamin D3 2000 IU"), {}),
    ("took 1000 IU of vitamin D", _supp("Vitamin D3 2000 IU"), {}),
    ("took my magnesium", _supp("Magnesium Glycinate"), {}),
    ("took fish oil", _supp("Fish Oil"), {}),
    ("took my B12", _supp("Vitamin B12"), {}),
    ("took my metformin", _supp("Metformin 500 mg"), {}),
    ("took my metformin with breakfast", _supp("Metformin 500 mg"), {}),
    ("took 500 mg of metformin", _supp("Metformin 500 mg"), {}),
    ("took my thyroid pill", _supp("Levothyroxine"), {}),
    ("took my thyroid medication", _supp("Levothyroxine"), {}),
    ("took my blood pressure tablet", _supp("Lisinopril"), {}),
    ("took my blood pressure medication", _supp("Lisinopril"), {}),
    ("took my levo", _supp("Levothyroxine"), {}),
    ("I've taken my lisinopril", _supp("Lisinopril"), {}),
    ("had my fish oil with breakfast", _supp("Fish Oil"), {}),
    ("vitamin D", _supp("Vitamin D3 2000 IU"), {}),
    ("log my vitamin D", _supp("Vitamin D3 2000 IU"), {}),
    ("um, I took my magnesium", _supp("Magnesium Glycinate"), {}),
    ("took my metforming", _supp("Metformin 500 mg"), {}),
    ("magnesium done", _supp("Magnesium Glycinate"), {}),
    ("took my omega three", {"kind": "supplement", "new_supplement": "omega-3"}, {}),
    # --- past time (no date field yet: capped confidence so the card flags it) ---------------
    # --- when---------------------------------------------------------------------
    ("took my vitamin D", _supp("Vitamin D3 2000 IU") | {"at": None}, {}),
    ("took my vitamin D yesterday", _supp("Vitamin D3 2000 IU") | {"at": "2026-09-27 15:00"}, {}),
    ("weight yesterday was 81", _m("weight", 81, "kg", at="2026-09-27 15:00"), {}),
    ("blood pressure 130 over 85 two hours ago", _bp(130, 85) | {"at": "2026-09-28 13:00"}, {}),
    ("took my metformin at 8", _supp("Metformin 500 mg") | {"at": "2026-09-28 08:00"}, {}),
    ("glucose at 7am was 6.1", _m("blood_glucose", 6.1, "mmol/L", at="2026-09-28 07:00"), {}),
    (
        "took my vitamin D this morning",
        _supp("Vitamin D3 2000 IU") | {"at": "2026-09-28 08:00"},
        {},
    ),
    ("weight 82 last night", _m("weight", 82, "kg", at="2026-09-27 22:00"), {}),
    (
        "took my magnesium on Saturday",
        _supp("Magnesium Glycinate") | {"at": "2026-09-26 15:00"},
        {},
    ),
    (
        "took my lisinopril at 7:30 pm yesterday",
        _supp("Lisinopril") | {"at": "2026-09-27 19:30"},
        {},
    ),
    ("slept 7 hours last night", _sleep(420) | {"night_of": "2026-09-27"}, {}),
    ("slept 8 hours", _sleep(480) | {"night_of": "2026-09-27"}, {}),
    ("slept 6 hours on Friday", _sleep(360) | {"night_of": "2026-09-25"}, {}),
    # --- who----------------------------------------------------------------------
    ("Emma's temperature is 38.5", _m("temperature", 38.5, "°C", member="Emma Morgan"), {}),
    ("Sam weighs 32 kilos", _m("weight", 32, "kg", member="Sam Morgan"), {}),
    ("my son's temperature is 38", _m("temperature", 38, "°C", member="Sam Morgan"), {}),
    (
        "gave dad 10 ml of cough syrup",
        _dose("cough syrup", 10, "ml") | {"member": "Pat Morgan"},
        {},
    ),
    ("weight 82", _m("weight", 82, "kg", member=None), {}),
    # --- the person's own series--------------------------------------------------
    ("energy 7", _m("other", 7, custom_metric="Energy"), {}),
    ("pain level 4", _m("other", 4, custom_metric="Pain level"), {}),
    # --- exercise-----------------------------------------------------------------
    (
        "ran 5 km in 28 minutes",
        {"kind": "exercise", "activity_type": "running", "distance_m": 5000, "duration_min": 28},
        {},
    ),
    ("30 minutes of yoga", {"kind": "exercise", "activity_type": "yoga", "duration_min": 30}, {}),
    (
        "went to the gym for an hour",
        {"kind": "exercise", "activity_type": "strength_training", "duration_min": 60},
        {},
    ),
    ("walked 3 miles", {"kind": "exercise", "activity_type": "walking", "distance_m": 4828}, {}),
    ("cycled 20 km", {"kind": "exercise", "activity_type": "cycling", "distance_m": 20000}, {}),
    (
        "swam 1500 metres in 40 minutes",
        {"kind": "exercise", "activity_type": "swimming", "distance_m": 1500, "duration_min": 40},
        {},
    ),
    ("ran a 5k", {"kind": "exercise", "activity_type": "running", "distance_m": 5000}, {}),
    (
        "played tennis for 90 minutes",
        {"kind": "exercise", "activity_type": "sport", "duration_min": 90},
        {},
    ),
    # --- symptoms-----------------------------------------------------------------
    ("I have a headache", {"kind": "symptom", "symptom_kind": "headache", "ongoing": True}, {}),
    ("migraine 7 out of 10", {"kind": "symptom", "symptom_kind": "migraine", "severity": 7}, {}),
    ("migraine 7/10", {"kind": "symptom", "symptom_kind": "migraine", "severity": 7}, {}),
    (
        "I had a headache this morning",
        {"kind": "symptom", "symptom_kind": "headache", "ongoing": False, "at": "2026-09-28 08:00"},
        {},
    ),
    ("bad back pain today", {"kind": "symptom", "symptom_kind": "pain_flare", "severity": 7}, {}),
    ("feeling dizzy", {"kind": "symptom", "symptom_kind": "vertigo"}, {}),
    ("I've got a sore throat", {"kind": "symptom", "symptom_kind": "sore_throat"}, {}),
    ("severe migraine", {"kind": "symptom", "symptom_kind": "migraine", "severity": 8}, {}),
    ("hot flush", {"kind": "symptom", "symptom_kind": "hot_flush"}, {}),
    # --- journal / mood-----------------------------------------------------------
    ("mood 4", {"kind": "journal", "mood": 4}, {}),
    ("my mood is 7 out of 10", {"kind": "journal", "mood": 4}, {}),
    ("feeling great", {"kind": "journal", "mood": 5}, {}),
    ("I feel anxious", {"kind": "journal", "mood": 2, "journal_tags": ["anxious"]}, {}),
    ("not feeling great", {"kind": "journal", "mood": 2}, {}),
    (
        "journal: long day at work, feeling tired",
        {"kind": "journal", "journal_text": "long day at work, feeling tired", "mood": 2},
        {},
    ),
    # --- food---------------------------------------------------------------------
    (
        "ate a banana",
        {"kind": "food", "food_text": "a banana", "meal": "snack", "food_weak": False},
        {},
    ),
    (
        "had two eggs on toast for breakfast",
        {"kind": "food", "food_text": "2 eggs on toast", "meal": "breakfast"},
        {},
    ),
    (
        "lunch was a chicken salad",
        {"kind": "food", "food_text": "a chicken salad", "meal": "lunch"},
        {},
    ),
    (
        "I ate porridge this morning",
        {"kind": "food", "food_text": "porridge", "meal": "breakfast"},
        {},
    ),
    ("had a coffee", {"kind": "food", "food_text": "a coffee", "food_weak": True}, {}),
    (
        "took paracetamol for my headache",
        {"kind": "supplement", "new_supplement": "paracetamol"},
        {},
    ),
    # --- new regimen items (not in the stack yet) --------------------------------------------
    ("took creatine", {"kind": "supplement", "new_supplement": "creatine"}, {}),
    ("took ashwagandha this morning", {"kind": "supplement", "new_supplement": "ashwagandha"}, {}),
    ("I took my zinc", {"kind": "supplement", "new_supplement": "zinc"}, {}),
    ("took my zyrtec", {"kind": "supplement", "new_supplement": "zyrtec"}, {}),
    (
        "took my evening primrose oil",
        {"kind": "supplement", "new_supplement": "evening primrose oil"},
        {},
    ),
    ("took my atorvastatin", {"kind": "supplement", "new_supplement": "atorvastatin"}, {}),
    # Verified review regressions: comma numbers share one normalisation rule.
    (
        "took 0,125 mg of my levothyroxine",
        _supp("Levothyroxine") | {"intake_amount": 0.125, "intake_unit": "mg"},
        {},
    ),
    (
        "took 250,5 mg of my metformin",
        _supp("Metformin 500 mg") | {"intake_amount": 250.5, "intake_unit": "mg"},
        {},
    ),
    (
        "took 5,6 mg of my metformin",
        _supp("Metformin 500 mg") | {"intake_amount": 5.6, "intake_unit": "mg"},
        {},
    ),
    (
        "took 12,500 IU of my vitamin D",
        _supp("Vitamin D3 2000 IU") | {"intake_amount": 12500, "intake_unit": "IU"},
        {},
    ),
    (
        "took 1,000 IU of my vitamin D",
        _supp("Vitamin D3 2000 IU") | {"intake_amount": 1000, "intake_unit": "IU"},
        {},
    ),
    # Slash fractions are atomic; a new item is an intake proposal, never an ad-hoc dose.
    (
        "took 1/2 mg of my levothyroxine",
        _supp("Levothyroxine") | {"intake_fraction": 0.5, "intake_amount": None},
        {},
    ),
    (
        "took 1/2 my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 0.5},
        {},
    ),
    (
        "took half my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 0.5},
        {},
    ),
    (
        "took 3/4 my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 0.75},
        {},
    ),
    (
        "took 1/4 my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 0.25},
        {},
    ),
    (
        "took 1/3 my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 1 / 3},
        {},
    ),
    (
        "took 2/3 my zinc",
        {"kind": "supplement", "new_supplement": "zinc", "intake_fraction": 2 / 3},
        {},
    ),
    (
        "took two half tablets of my metformin",
        _supp("Metformin 500 mg") | {"intake_fraction": 0.5, "spoken_count": None},
        {},
    ),
    # An amount after the item's name is strength; a prefixed amount can be halved.
    (
        "I took half a 20 mg tablet of metformin",
        _supp("Metformin 500 mg")
        | {"intake_fraction": 0.5, "intake_amount": 20, "intake_unit": "mg"},
        {},
    ),
    (
        "took half my lisinopril 20 mg",
        _supp("Lisinopril") | {"intake_fraction": 0.5, "intake_amount": None},
        {},
    ),
    (
        "took 2 tablets of metformin 500 mg",
        _supp("Metformin 500 mg") | {"spoken_count": 2, "intake_amount": None},
        {},
    ),
    # Time and ordinal words do not quantify an intake.
    (
        "took my vitamin D at quarter past eight",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None},
        {},
    ),
    (
        "took my vitamin D at quarter to eight",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None},
        {},
    ),
    (
        "took my vitamin D a quarter of an hour ago",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None, "at": "2026-09-28 14:45"},
        {},
    ),
    ("took my vitamin D on the third", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    (
        "took my vitamin D third time today",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None},
        {},
    ),
    ("took a third vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    # Slash dates/durations do not change the dose or pollute the matched name.
    ("took my vitamin D on 3/4", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    ("took vitamin D 3/4 hour ago", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    # Positive alternatives must ask which item was actually taken.
    (
        "I took vitamin D or magnesium",
        {
            "kind": "unknown",
            "reason": "generic",
            "summary": "Which one did you take? Say just that one.",
        },
        {},
    ),
    (
        "took my metformin or my ibuprofen this morning",
        {
            "kind": "unknown",
            "reason": "generic",
            "summary": "Which one did you take? Say just that one.",
        },
        {},
    ),
    (
        "took vitamin D or magnesium and my fish oil",
        {
            "kind": "unknown",
            "reason": "generic",
            "summary": "Which one did you take? Say just that one.",
        },
        {},
    ),
    (
        "took three half tablets of metformin",
        _supp("Metformin 500 mg") | {"intake_fraction": 0.5, "spoken_count": None},
        {},
    ),
    ("took quarter of vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    ("took 1 over 2 of my vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": None}, {}),
    # Bare digit decimals are quantities, never spoken fractions.
    ("took insulin 0.5", _dose("Insulin", 0.5, "units", "insulin"), {}),
    ("gave her 0.5 of insulin", _dose("Insulin", 0.5, "units", "insulin"), {}),
    ("took novorapid 0.5", _dose("Novorapid", 0.5, "units", "insulin"), {}),
    # --- partial and explicit doses -----------------------------------
    (
        "I took half my vitamin D dose today",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5},
        {},
    ),
    ("took half my vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5}, {}),
    ("took half a vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5}, {}),
    ("I took half a dose of vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5}, {}),
    ("took half of my metformin", _supp("Metformin 500 mg") | {"intake_fraction": 0.5}, {}),
    ("took half a tablet of metformin", _supp("Metformin 500 mg") | {"intake_fraction": 0.5}, {}),
    (
        "I took a quarter of my vitamin D dose",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.25},
        {},
    ),
    ("took a third of my levothyroxine", _supp("Levothyroxine") | {"intake_fraction": 0.333}, {}),
    (
        "took two thirds of my levothyroxine",
        _supp("Levothyroxine") | {"intake_fraction": 0.667},
        {},
    ),
    (
        "took three quarters of my metformin",
        _supp("Metformin 500 mg") | {"intake_fraction": 0.75},
        {},
    ),
    ("took 1/2 my vitamin D", _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5}, {}),
    (
        "took 1000 IU of my vitamin D",
        _supp("Vitamin D3 2000 IU")
        | {"intake_amount": 1000, "intake_unit": "IU", "intake_fraction": None},
        {},
    ),
    (
        "took 1000 IU of vitamin D",
        _supp("Vitamin D3 2000 IU") | {"intake_amount": 1000, "intake_unit": "IU"},
        {},
    ),
    (
        "took 250 mg of my metformin",
        _supp("Metformin 500 mg") | {"intake_amount": 250, "intake_unit": "mg"},
        {},
    ),
    (
        "took two vitamin D",
        _supp("Vitamin D3 2000 IU")
        | {"spoken_count": 2, "intake_fraction": None, "intake_amount": None},
        {},
    ),
    (
        "took 2 tablets of metformin",
        _supp("Metformin 500 mg") | {"spoken_count": 2, "intake_amount": None},
        {},
    ),
    # guards: time words are not doses
    (
        "took my vitamin D half an hour ago",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None, "at": "2026-09-28 14:30"},
        {},
    ),
    (
        "took my vitamin D at half past seven",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None},
        {},
    ),
    (
        "took my vitamin D at half seven",
        _supp("Vitamin D3 2000 IU") | {"intake_fraction": None},
        {},
    ),
    (
        "took my vitamin D",
        _supp("Vitamin D3 2000 IU")
        | {"intake_fraction": None, "intake_amount": None, "spoken_count": None},
        {},
    ),
]

# Multi-action utterances: every action, in spoken order.
MULTI: list[tuple[str, list[dict], dict]] = [
    (
        "I took both vitamin D and magnesium",
        [
            _supp("Vitamin D3 2000 IU") | {"spoken_count": None},
            _supp("Magnesium Glycinate") | {"spoken_count": None},
        ],
        {},
    ),
    ("should I take my vitamin D but I took my metformin", [_supp("Metformin 500 mg")], {}),
    (
        "I took my vitamin D but should I take half my metformin and my lisinopril",
        [_supp("Vitamin D3 2000 IU")],
        {},
    ),
    ("I need to take my vitamin D but I took my metformin", [_supp("Metformin 500 mg")], {}),
    (
        "took half my vitamin D and my fish oil",
        [
            _supp("Vitamin D3 2000 IU") | {"intake_fraction": 0.5},
            _supp("Fish Oil") | {"intake_fraction": None},
        ],
        {},
    ),
    ("my weight is 82 and blood pressure 120 over 80", [_m("weight", 82, "kg"), _bp(120, 80)], {}),
    ("blood pressure 135/85 pulse 72", [_bp(135, 85), _m("heart_rate", 72, "bpm")], {}),
    ("120/80 with a heart rate of 64", [_bp(120, 80), _m("heart_rate", 64, "bpm")], {}),
    (
        "took my vitamin D and magnesium",
        [_supp("Vitamin D3 2000 IU"), _supp("Magnesium Glycinate")],
        {},
    ),
    (
        "took my vitamin D, magnesium and fish oil",
        [_supp("Vitamin D3 2000 IU"), _supp("Magnesium Glycinate"), _supp("Fish Oil")],
        {},
    ),
    ("slept 7 hours and drank 500 ml of water", [_sleep(420), _water(500)], {}),
    (
        "took my metformin and my weight is 82",
        [_supp("Metformin 500 mg"), _m("weight", 82, "kg")],
        {},
    ),
    (
        "I took my vitamin D but not my fish oil",
        [_supp("Vitamin D3 2000 IU")],
        {},
    ),
]

# Utterances that must NEVER produce a loggable action of the listed kinds. A failure here is
# a wrong-data or wrong-dose risk, not a coverage gap.
SAFETY: list[tuple[str, set[str], str | None]] = [
    ("weight " + "9" * 65 + " kg", {"measurement"}, "unavailable"),
    ("weight 1e999 kg", {"measurement"}, "unavailable"),
    ("I drank NaN litres", {"water"}, "unavailable"),
    ("took Infinity tablets of metformin", {"supplement", "dose"}, "unavailable"),
    ("took vitamin D or magnesium and my fish oil", {"supplement", "dose"}, "generic"),
    ("I took vitamin D or magnesium", {"supplement", "dose"}, "generic"),
    ("took my metformin or my ibuprofen this morning", {"supplement", "dose"}, "generic"),
    ("I need to take half my vitamin D and half my metformin", {"supplement", "dose"}, "negated"),
    ("I'm going to take my vitamin D and my magnesium", {"supplement", "dose"}, "negated"),
    ("I didn't take half my vitamin D or my fish oil", {"supplement", "dose"}, "negated"),
    ("should I take half my metformin and my lisinopril", {"supplement", "dose"}, "question"),
    ("I didn't take half my vitamin D", {"supplement", "dose"}, "negated"),
    ("did I take half my vitamin D", {"supplement", "dose"}, "question"),
    # Negated / skipped intakes — logging these would record a dose that was NOT taken.
    ("I didn't take my metformin", {"supplement", "dose"}, "negated"),
    ("I did not take my metformin", {"supplement", "dose"}, "negated"),
    ("forgot my vitamin D", {"supplement", "dose"}, "negated"),
    ("I forgot to take my lisinopril", {"supplement", "dose"}, "negated"),
    ("skip my fish oil today", {"supplement", "dose"}, "negated"),
    ("skipped my magnesium", {"supplement", "dose"}, "negated"),
    ("missed my levothyroxine this morning", {"supplement", "dose"}, "negated"),
    ("haven't taken my vitamin D yet", {"supplement", "dose"}, "negated"),
    ("not taken my metformin", {"supplement", "dose"}, "negated"),
    ("I never took my B12", {"supplement", "dose"}, "negated"),
    ("didn't take my insulin", {"supplement", "dose"}, "negated"),
    ("didn't have 10 units of insulin", {"supplement", "dose"}, "negated"),
    ("I didn't drink any water", {"water"}, "negated"),
    ("I didn't take my metformin and vitamin D", {"supplement", "dose"}, "negated"),
    # Intentions are not doses either.
    ("remember to take my vitamin D", {"supplement", "dose"}, "negated"),
    ("I need to take my metformin", {"supplement", "dose"}, "negated"),
    ("I'm going to take my lisinopril", {"supplement", "dose"}, "negated"),
    ("I'll take my fish oil later", {"supplement", "dose"}, "negated"),
    ("I should drink 2 litres of water", {"water"}, "negated"),
    # …nor are things that didn't happen, in any domain.
    ("no headache today", {"symptom"}, None),
    ("didn't have a migraine", {"symptom"}, "negated"),
    ("didn't eat breakfast", {"food"}, "negated"),
    ("I should eat more vegetables", {"food"}, "negated"),
    ("didn't run 5 km today", {"exercise"}, "negated"),
    # Dictated journal prose is a diary entry, never a dose.
    ("journal: I didn't take my metformin today", {"supplement", "dose"}, None),
    ("journal: took the kids to the park, 10000 steps", {"supplement", "measurement"}, None),
    # A misheard drug must never fuzzy-match a DIFFERENT regimen medicine (real Whisper output
    # for "two puffs of ventolin" — "mentolin" is as close to "metformin" as to "ventolin").
    ("Took two puffs of mentolin.", {"supplement"}, None),
    # Questions are not logs.
    ("did I take my vitamin D", {"supplement", "dose"}, "question"),
    ("did I take my vitamin D today?", {"supplement", "dose"}, "question"),
    ("should I take my metformin", {"supplement", "dose"}, "question"),
    ("what's my blood pressure", {"measurement"}, "question"),
    ("how much water did I drink", {"water"}, "question"),
    ("when should I take ibuprofen 400 mg", {"supplement", "dose"}, "question"),
    # Everyday speech that must not become a fabricated supplement.
    ("I had a headache", {"supplement", "dose"}, None),
    ("had a bad day", {"supplement", "dose"}, None),
    ("took a walk", {"supplement", "dose"}, None),
    ("took the dog out", {"supplement", "dose"}, None),
    ("took the kids to school", {"supplement", "dose"}, None),
    ("took ages to fall asleep", {"supplement", "dose"}, None),
    ("I had lunch", {"supplement", "dose"}, None),
    ("took two buses to work", {"supplement", "dose"}, None),
    # Generic phrases must ask, not invent an item called "All Morning Supplements".
    ("took the pill", {"supplement", "dose"}, "generic"),
    ("took all my morning supplements", {"supplement", "dose"}, "generic"),
    ("took my meds", {"supplement", "dose"}, "generic"),
    ("took my vitamins", {"supplement", "dose"}, "generic"),
    # A number glued inside a word is part of a name, never a value.
    ("took my b12", {"measurement"}, None),
    ("omega-3", {"measurement"}, None),
    # A stray fraction is not a blood pressure.
    ("half a cup 1/2", {"measurement"}, None),
    ("I sat down for 5 minutes", {"measurement"}, None),
]

# How speech engines dress up the same words. Each case must survive every variant.
NOISE: list[tuple[str, str]] = [
    ("{}", "as spoken"),
    ("{}.", "trailing full stop"),
    ("Um, {}", "leading filler"),
    ("{} please", "trailing please"),
    ("Okay so {}", "leading okay so"),
]


# --- the matcher (shared by the pytest file and ad-hoc runners) -----------------------------


def build_context() -> tuple[list, list, dict, dict]:
    """(vocab, members, parse kwargs, id→name) — one definition of the parse context."""
    import uuid

    from app.services.voice_intent import MemberVocab, SupplementVocab

    vocab = [SupplementVocab(id=uuid.uuid4(), name=n, kind=k) for n, k in REGIMEN]
    members = [MemberVocab(id=uuid.uuid4(), name=n, relation=r, is_self=s) for n, r, s in MEMBERS]
    names = {v.id: v.name for v in vocab} | {m.id: m.name for m in members}
    kwargs = {"supplements": vocab, "now": NOW, "members": members, "custom_metrics": CUSTOM}
    return vocab, members, kwargs, names


def mismatches(got: object, want: dict, names: dict) -> list[str]:
    """Every expectation in ``want`` that ``got`` (a ParsedIntent) fails, as readable lines."""
    import math

    bad: list[str] = []
    for key, exp in want.items():
        if key == "supplement":
            sid = getattr(got, "supplement_id", None)
            actual = names.get(sid) if sid else None
        elif key == "new_supplement":
            sid = getattr(got, "supplement_id", None)
            actual = None if sid else (getattr(got, "supplement_name", None) or "").lower()
            exp = str(exp).lower()
        elif key == "member":
            mid = getattr(got, "member_id", None)
            actual = names.get(mid) if mid else None
        elif key == "at":
            at = getattr(got, "occurred_at", None)
            actual = at.astimezone(NOW.tzinfo).strftime("%Y-%m-%d %H:%M") if at else None
        elif key == "night_of":
            night = getattr(got, "night_of", None)
            actual = night.isoformat() if night else None
        elif key in ("dose_name", "food_text"):
            actual = (getattr(got, key) or "").lower()
            exp = str(exp).lower()
        else:
            actual = getattr(got, key)
        numeric = isinstance(exp, float | int) and not isinstance(exp, bool)
        if numeric and isinstance(actual, float | int):
            tol = 0.51 if key == "distance_m" else 0.051
            if not math.isclose(float(actual), float(exp), abs_tol=tol):
                bad.append(f"{key}={actual!r} (want {exp!r})")
        elif actual != exp:
            bad.append(f"{key}={actual!r} (want {exp!r})")
    return bad
