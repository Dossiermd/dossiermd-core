"""Curated catalog of standardized clinical questionnaires + the one scoring engine.

These are third-party, widely-reproduced screening instruments (PHQ-9, GAD-7,
Katz ADL, STEADI and others); an extension can add more (``Extension.questionnaires``).
The *definitions* are Tier-0 reference data —
the questions aren't secret — and are served to the clients (``GET .../questionnaire-
catalog``) so each renders the questionnaire generically. A *completed* assessment's
answers + score are Tier-1 (see ``app/models/assessment.py``).

**Scoring lives here, server-side and authoritative**: the raw answers are in hand at
write time (in the request body, before encryption), so the server computes the score
+ severity band once — one definition, no client drift. Every band carries an explicit
per-option ``value`` so reverse-scored items and weighted items (STEADI) are
encoded directly; the score is always ``sum(selected option values)``.

These are screening aids, **not diagnoses** — every definition carries a ``disclaimer``
the clients surface, and high-severity bands carry safety ``advice``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.extensions import extension_questionnaires

_DISCLAIMER = (
    "This is a screening questionnaire, not a diagnosis. Scores are a starting point "
    "for a conversation with a healthcare professional, not a substitute for one."
)


@dataclass(frozen=True)
class Option:
    label: str
    value: int


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    options: tuple[Option, ...] = ()
    # "options" (pick one) or "count" — a bounded integer answer (e.g. "on how many
    # days…", 0–90) whose value IS the score contribution. Unlocks day-count
    # instruments (MIDAS-style) without faking 91 options.
    input: str = "options"
    count_min: int = 0
    count_max: int = 0  # inclusive upper bound; only meaningful for input="count"


@dataclass(frozen=True)
class Band:
    """A score range → its interpretation. ``severity`` drives the client colour;
    it reflects *clinical concern*, so for an ability scale (ADL/IADL, where a high
    score is good) full function is ``none`` and severe dependence is ``high``."""

    min: int
    max: int  # inclusive
    label: str
    severity: str
    advice: str | None = None


# Clinical concern, ascending. A fired ``ItemFlag`` may only move a result UP this
# ladder — never down (see ``effective_severity``).
SEVERITY_RANK: dict[str, int] = {"none": 0, "low": 1, "moderate": 2, "high": 3, "severe": 4}


@dataclass(frozen=True)
class ItemFlag:
    """A per-item rule that fires **regardless of the total score**.

    Bands answer "how bad is the total"; some instruments also have items that matter on
    their own. The standard example is PHQ-9 item 9 (self-harm ideation) and its EPDS
    counterpart item 10: any positive answer warrants a risk response even when the total
    lands in the lowest band. Before this existed, answering PHQ-9 q9 "Nearly every day"
    and nothing else scored 3/27 and displayed a green "Minimal depression" badge with no
    advice at all — the product affirmatively reassuring someone who had just reported
    daily suicidal ideation.

    ``crisis=True`` additionally attaches the region's crisis resources — we never
    print "contact a crisis line" without also handing over a number.
    """

    question_id: str
    min_value: int  # fires when the recorded answer is >= this
    severity: str  # none | low | moderate | high | severe
    label: str  # short badge/callout heading, e.g. "Self-harm item endorsed"
    advice: str
    crisis: bool = False


@dataclass(frozen=True)
class Questionnaire:
    key: str
    name: str
    short_name: str
    category: str  # mental_health | urology | cognition | function | falls
    description: str
    instructions: str
    questions: tuple[Question, ...]
    bands: tuple[Band, ...]
    # Item-level rules that fire regardless of the total score (see ItemFlag). Empty for
    # every instrument without a genuine per-item rule — a readiness check-in must never
    # sprout a crisis callout.
    item_flags: tuple[ItemFlag, ...] = ()
    # Surfacing hints (suggest the right instrument for a person — never a hard gate).
    sex: str | None = None  # "male" | "female" | None
    min_age: int | None = None
    max_age: int | None = None
    higher_is_worse: bool = True  # display hint: which direction is "improvement"
    disclaimer: str = _DISCLAIMER
    citation: str = ""
    attribution: str | None = None
    # False retains the definition for existing results, but neither offers nor accepts new takes.
    available_for_new: bool = True
    # Where else the instrument is offered: the condition-hub templates whose default
    # layout gets its assessment tile, and whether the intake form embeds it as an optional
    # lifestyle screener. Declared here so a template or the intake form never names an
    # instrument this edition's catalog may not hold.
    hub_templates: tuple[str, ...] = ()
    intake_screener: bool = False

    @property
    def max_score(self) -> int:
        return sum(
            q.count_max if q.input == "count" else max(o.value for o in q.options)
            for q in self.questions
        )


def _opts(*pairs: tuple[str, int]) -> tuple[Option, ...]:
    return tuple(Option(label=label, value=value) for label, value in pairs)


# --------------------------------------------------------------------------------------
# Crisis resources (Tier-0 reference data).
#
# The rule this table exists to enforce: **never tell someone to contact a crisis line
# without handing them one.** Before this, "contact a crisis line or emergency services
# now" was printed in two band descriptions and no number, link or component existed
# anywhere in the product.
#
# Served with the catalog (not baked into clients) so it can be corrected without a client
# release. Seeded for the launch markets (UK / EU / US / Canada);
# any other EU-EEA country falls back to the EU-harmonised 116 123, and everywhere else
# falls back to findahelpline.com plus "your local emergency number".
#
# STALENESS: these numbers must be re-checked at each compliance review — the owner and
# cadence are tracked as an issue ("Assessments crisis resources").
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CrisisLine:
    name: str
    number: str  # as dialled, human-formatted
    hours: str = "24/7"
    sms: str | None = None  # e.g. "Text SHOUT to 85258"
    url: str | None = None


_EU_LINE = CrisisLine(
    name="Emotional support helpline (EU-wide)",
    number="116 123",
    hours="Hours vary by country",
    url="https://findahelpline.com",
)

CRISIS_RESOURCES: dict[str, tuple[CrisisLine, ...]] = {
    "GB": (
        CrisisLine("Samaritans", "116 123", url="https://www.samaritans.org"),
        CrisisLine("Shout", "85258", sms="Text SHOUT to 85258", url="https://giveusashout.org"),
    ),
    "IE": (
        CrisisLine("Samaritans Ireland", "116 123", url="https://www.samaritans.org/ireland"),
        CrisisLine("Text About It", "50808", sms="Text HELLO to 50808"),
    ),
    "US": (
        CrisisLine("988 Suicide & Crisis Lifeline", "988", sms="Call or text 988"),
        CrisisLine(
            "Crisis Text Line",
            "741741",
            sms="Text HOME to 741741",
            url="https://www.crisistextline.org",
        ),
    ),
    "CA": (CrisisLine("9-8-8 Suicide Crisis Helpline", "988", sms="Call or text 988"),),
    "DE": (
        CrisisLine("Telefonseelsorge", "0800 111 0 111", url="https://www.telefonseelsorge.de"),
        CrisisLine("Telefonseelsorge (second line)", "0800 111 0 222"),
    ),
    "FR": (
        CrisisLine(
            "Numéro national de prévention du suicide",
            "3114",
            url="https://3114.fr",
        ),
    ),
    "NL": (CrisisLine("113 Zelfmoordpreventie", "113", url="https://www.113.nl"),),
}

# EU/EEA members without an explicit entry above still get the harmonised 116 123.
_EU_EEA = frozenset(
    """AT BE BG HR CY CZ DK EE FI GR HU IS IT LV LI LT LU MT NO PL PT RO SK SI ES SE""".split()
)

_GLOBAL_FALLBACK_URL = "https://findahelpline.com"
_EMERGENCY_HINT = "If you are in immediate danger, call your local emergency number."


def urgent_medical_resources_for(country: str | None) -> dict[str, Any]:
    """Medical emergency metadata, independent of mental-health helplines or region."""
    code = (country or "").strip().upper()
    fallback = "call your local emergency number"
    action = fallback
    if code == "GB":
        action = "call 999 or 112"
    elif code in {"US", "CA"}:
        action = "call 911"
    elif code in _EU_EEA | {"IE", "DE", "FR", "NL"}:
        action = "call 112"
    return {
        "version": 1,
        "country": code if action != fallback else None,
        "emergency_action": action,
        "fallback_emergency_action": fallback,
    }


def crisis_resources_for(country: str | None) -> dict[str, Any]:
    """Crisis lines for an account's country. ``country`` is ``User.country`` — an
    ISO-3166 alpha-2 code, stored as the user gave it, so the lookup is case-insensitive.

    Always returns something actionable: a national line where we have one, the EU-wide
    number for an EU/EEA country we haven't seeded, and otherwise a directory link. Never
    an empty result — the whole point is that the instruction ships with the means.
    """
    code = (country or "").strip().upper()
    lines: tuple[CrisisLine, ...] = ()
    if code in CRISIS_RESOURCES:
        lines = CRISIS_RESOURCES[code]
    elif code in _EU_EEA:
        lines = (_EU_LINE,)
    return {
        "country": code if lines else None,
        "lines": [
            {
                "name": ln.name,
                "number": ln.number,
                "hours": ln.hours,
                "sms": ln.sms,
                "url": ln.url,
            }
            for ln in lines
        ],
        "fallback_url": _GLOBAL_FALLBACK_URL,
        "emergency_hint": _EMERGENCY_HINT,
    }


# Shared 0–3 frequency scale (PHQ-9 / GAD-7).
_FREQ = (
    ("Not at all", 0),
    ("Several days", 1),
    ("More than half the days", 2),
    ("Nearly every day", 3),
)


def _freq_q(qid: str, text: str) -> Question:
    return Question(id=qid, text=text, options=_opts(*_FREQ))


# --------------------------------------------------------------------------------------
# PHQ-9 — depression (universal); Pfizer-sponsored PHQ family.
# --------------------------------------------------------------------------------------
_PHQ9 = Questionnaire(
    key="phq9",
    attribution=(
        "Developed by Drs. Robert L. Spitzer, Janet B.W. Williams, Kurt Kroenke and colleagues, "
        "with an educational grant from Pfizer Inc."
    ),
    name="Patient Health Questionnaire (PHQ-9)",
    short_name="PHQ-9",
    category="mental_health",
    description="A nine-item screen for the presence and severity of depression.",
    instructions=(
        "Over the last 2 weeks, how often have you been bothered by any of the following problems?"
    ),
    min_age=12,
    citation="Kroenke, Spitzer & Williams (2001).",
    questions=(
        _freq_q("q1", "Little interest or pleasure in doing things"),
        _freq_q("q2", "Feeling down, depressed, or hopeless"),
        _freq_q("q3", "Trouble falling or staying asleep, or sleeping too much"),
        _freq_q("q4", "Feeling tired or having little energy"),
        _freq_q("q5", "Poor appetite or overeating"),
        _freq_q(
            "q6",
            "Feeling bad about yourself — or that you are a failure or have let "
            "yourself or your family down",
        ),
        _freq_q(
            "q7",
            "Trouble concentrating on things, such as reading the newspaper or watching television",
        ),
        _freq_q(
            "q8",
            "Moving or speaking so slowly that other people could have noticed? Or the "
            "opposite — being so fidgety or restless that you have been moving around a "
            "lot more than usual",
        ),
        _freq_q(
            "q9",
            "Thoughts that you would be better off dead or of hurting yourself in some way",
        ),
    ),
    bands=(
        Band(0, 4, "Minimal depression", "none"),
        Band(5, 9, "Mild depression", "low"),
        Band(10, 14, "Moderate depression", "moderate"),
        Band(
            15,
            19,
            "Moderately severe depression",
            "high",
            advice="Consider discussing these results with a healthcare professional.",
        ),
        Band(
            20,
            27,
            "Severe depression",
            "severe",
            advice=(
                "A score this high suggests significant depression — please consider "
                "reaching out to a healthcare professional."
            ),
        ),
    ),
    # Item 9 is the standard PHQ-9 risk item: ANY positive answer warrants a response,
    # regardless of the total (a 3/27 "Minimal depression" can still contain a 3 here).
    item_flags=(
        ItemFlag(
            question_id="q9",
            min_value=1,
            severity="high",
            label="You mentioned thoughts of self-harm",
            advice=(
                "You answered that you have had thoughts of being better off dead, or of "
                "hurting yourself. That matters on its own, whatever the total score says. "
                "Please talk to someone today — a healthcare professional, or one of the "
                "lines below."
            ),
            crisis=True,
        ),
    ),
)


# --------------------------------------------------------------------------------------
# GAD-7 — anxiety (universal); Pfizer-sponsored screener.
# --------------------------------------------------------------------------------------
_GAD7 = Questionnaire(
    key="gad7",
    attribution=(
        "Developed by Drs. Robert L. Spitzer, Janet B.W. Williams, Kurt Kroenke and colleagues, "
        "with an educational grant from Pfizer Inc."
    ),
    name="Generalized Anxiety Disorder (GAD-7)",
    short_name="GAD-7",
    category="mental_health",
    description="A seven-item screen for generalized anxiety severity.",
    instructions=(
        "Over the last 2 weeks, how often have you been bothered by the following problems?"
    ),
    min_age=12,
    citation="Spitzer, Kroenke, Williams & Löwe (2006).",
    questions=(
        _freq_q("q1", "Feeling nervous, anxious or on edge"),
        _freq_q("q2", "Not being able to stop or control worrying"),
        _freq_q("q3", "Worrying too much about different things"),
        _freq_q("q4", "Trouble relaxing"),
        _freq_q("q5", "Being so restless that it is hard to sit still"),
        _freq_q("q6", "Becoming easily annoyed or irritable"),
        _freq_q("q7", "Feeling afraid as if something awful might happen"),
    ),
    bands=(
        Band(0, 4, "Minimal anxiety", "none"),
        Band(5, 9, "Mild anxiety", "low"),
        Band(10, 14, "Moderate anxiety", "moderate"),
        Band(
            15,
            21,
            "Severe anxiety",
            "high",
            advice="Consider discussing these results with a healthcare professional.",
        ),
    ),
)


# --------------------------------------------------------------------------------------
# Katz ADL — basic activities of daily living (older adults). Higher = more independent. The
# six-item 1/0 version (0–6 total) is the one the Hartford Institute for Geriatric Nursing
# publishes in Try This, Issue 2, which asks to be credited as the source.
# --------------------------------------------------------------------------------------
_ADL_OPTS = (("Independent", 1), ("Dependent", 0))


def _adl_q(qid: str, text: str) -> Question:
    return Question(qid, text, _opts(*_ADL_OPTS))


_KATZ = Questionnaire(
    key="katz_adl",
    attribution=(
        "Katz ADL index (Katz et al., JAMA 1963) in the version of the Hartford Institute for "
        "Geriatric Nursing, NYU Rory Meyers College of Nursing (Try This, Issue 2)."
    ),
    name="Katz Index of Independence in Activities of Daily Living",
    short_name="Katz ADL",
    category="function",
    description="Independence in six basic self-care activities (6 = fully independent).",
    instructions="For each activity, choose whether the person manages it independently.",
    min_age=65,
    higher_is_worse=False,
    citation=(
        "Katz et al. (1963); Shelkey & Wallace, Try This: Best Practices in Nursing Care to "
        "Older Adults, Issue 2, Hartford Institute for Geriatric Nursing."
    ),
    questions=(
        _adl_q("q1", "Bathing (washes completely, or needs help with only one body part)"),
        _adl_q("q2", "Dressing (gets clothes and dresses without help, except tying shoes)"),
        _adl_q("q3", "Toileting (goes to and from the toilet and arranges clothes unaided)"),
        _adl_q("q4", "Transferring (moves in and out of bed/chair without assistance)"),
        _adl_q("q5", "Continence (has complete control of bladder and bowel)"),
        _adl_q("q6", "Feeding (gets food from plate to mouth without help)"),
    ),
    bands=(
        Band(6, 6, "Fully independent", "none"),
        Band(3, 5, "Moderate impairment", "moderate"),
        Band(
            0,
            2,
            "Severe functional impairment",
            "high",
            advice="Significant dependence in self-care — consider a care assessment.",
        ),
    ),
)


# --------------------------------------------------------------------------------------
# STEADI "Stay Independent" — fall risk (older adults). Weighted. The CDC brochure carries the
# checklist "adapted with permission of the authors" (Rubenstein et al. 2011); the attribution
# repeats that credit and HHS policy's line that the agency does not endorse the product.
# --------------------------------------------------------------------------------------
def _steadi_q(qid: str, text: str, yes_points: int = 1) -> Question:
    return Question(qid, text, _opts(("No", 0), ("Yes", yes_points)))


_STEADI = Questionnaire(
    key="steadi",
    attribution=(
        "CDC STEADI Stay Independent brochure, adapted with permission of the authors from "
        "Rubenstein et al., J Safety Res 2011. CDC does not endorse DossierMD."
    ),
    name="STEADI Stay Independent — fall risk",
    short_name="Fall risk",
    category="falls",
    description="A twelve-item checklist screening for risk of falling (≥4 = higher risk).",
    instructions="Please answer yes or no for each statement.",
    min_age=65,
    citation="CDC STEADI initiative; Rubenstein et al. (2011).",
    questions=(
        _steadi_q("q1", "I have fallen in the past year.", yes_points=2),
        _steadi_q(
            "q2",
            "I use or have been advised to use a cane or walker to get around safely.",
            yes_points=2,
        ),
        _steadi_q("q3", "Sometimes I feel unsteady when I am walking."),
        _steadi_q("q4", "I steady myself by holding onto furniture when walking at home."),
        _steadi_q("q5", "I am worried about falling."),
        _steadi_q("q6", "I need to push with my hands to stand up from a chair."),
        _steadi_q("q7", "I have some trouble stepping up onto a curb."),
        _steadi_q("q8", "I often have to rush to the toilet."),
        _steadi_q("q9", "I have lost some feeling in my feet."),
        _steadi_q(
            "q10",
            "I take medicine that sometimes makes me feel light-headed or more tired than usual.",
        ),
        _steadi_q("q11", "I take medicine to help me sleep or improve my mood."),
        _steadi_q("q12", "I often feel sad or depressed."),
    ),
    bands=(
        Band(0, 3, "Lower fall risk", "none"),
        Band(
            4,
            14,
            "Higher fall risk",
            "high",
            advice=(
                "A score of 4 or more suggests higher fall risk — consider "
                "discussing fall prevention with your doctor."
            ),
        ),
    ),
)


# --------------------------------------------------------------------------------------
# MRC Dyspnoea Scale — breathlessness grade 1–5 (COPD & respiratory), from the 1959 MRC
# Breathlessness Scale. UKRI's reuse terms ask for the credit "Used with the permission of
# the Medical Research Council", a note of any changes, and no suggestion of MRC endorsement;
# they give no permission for modified versions such as the 0–4 mMRC. The grades keep the
# 1959 wording, put as first-person statements so one choice gives the grade.
# --------------------------------------------------------------------------------------
_MRC = Questionnaire(
    key="mrc",
    attribution=(
        "MRC Breathlessness Scale (1959), grades put as statements. Used with the permission "
        "of the Medical Research Council."
    ),
    name="MRC Dyspnoea Scale",
    short_name="MRC",
    category="respiratory",
    description="A one-question grade of how much breathlessness limits everyday activity.",
    instructions="Pick the one statement that best describes your breathlessness.",
    min_age=18,
    citation="Medical Research Council Breathlessness Scale (1959).",
    questions=(
        Question(
            id="q1",
            text="Which statement best describes your breathlessness?",
            options=_opts(
                ("I am not troubled by breathlessness except on strenuous exertion", 1),
                (
                    "I am short of breath when hurrying on the level or walking up a slight hill",
                    2,
                ),
                (
                    "I have to walk slower than most people on the level, or stop after a mile "
                    "or so (or after ¼ hour) on the level at my own pace",
                    3,
                ),
                (
                    "I have to stop for breath after walking about 100 yards (or after a few "
                    "minutes) on the level",
                    4,
                ),
                (
                    "I am too breathless to leave the house, or breathless after undressing",
                    5,
                ),
            ),
        ),
    ),
    bands=(
        Band(
            min=1,
            max=1,
            label="Grade 1 — breathless only on strenuous exertion",
            severity="none",
        ),
        Band(
            min=2,
            max=2,
            label="Grade 2 — short of breath hurrying or on slight hills",
            severity="low",
        ),
        Band(
            min=3,
            max=3,
            label="Grade 3 — walks slower than others or stops for breath",
            severity="moderate",
            advice=(
                "A grade of 3 or more is the usual threshold for reviewing symptoms "
                "and treatment options, such as pulmonary rehabilitation, with your doctor."
            ),
        ),
        Band(
            min=4, max=4, label="Grade 4 — stops for breath after about 100 yards", severity="high"
        ),
        Band(
            min=5,
            max=5,
            label="Grade 5 — too breathless to leave the house",
            severity="severe",
            advice="Please discuss this level of breathlessness with your doctor promptly.",
        ),
    ),
)


# --------------------------------------------------------------------------------------
# PHQ-15 — somatic symptom severity (PHQ family, like PHQ-9).
# --------------------------------------------------------------------------------------
_PHQ15_OPTS = (
    ("Not bothered at all", 0),
    ("Bothered a little", 1),
    ("Bothered a lot", 2),
)


def _phq15_q(qid: str, text: str) -> Question:
    return Question(id=qid, text=text, options=_opts(*_PHQ15_OPTS))


_PHQ15 = Questionnaire(
    key="phq15",
    attribution=(
        "Developed by Drs. Robert L. Spitzer, Janet B.W. Williams, Kurt Kroenke and colleagues, "
        "with an educational grant from Pfizer Inc."
    ),
    name="Patient Health Questionnaire — Physical Symptoms (PHQ-15)",
    short_name="PHQ-15",
    category="mental_health",
    description="A fifteen-item screen for the burden of physical (somatic) symptoms.",
    instructions=(
        "During the past 4 weeks, how much have you been bothered by any of the following problems?"
    ),
    min_age=18,
    citation="Kroenke, Spitzer & Williams (2002).",
    questions=(
        _phq15_q("q1", "Stomach pain"),
        _phq15_q("q2", "Back pain"),
        _phq15_q("q3", "Pain in your arms, legs, or joints (knees, hips, etc.)"),
        _phq15_q(
            "q4",
            "Menstrual cramps or other problems with your periods (women only)",
        ),
        _phq15_q("q5", "Headaches"),
        _phq15_q("q6", "Chest pain"),
        _phq15_q("q7", "Dizziness"),
        _phq15_q("q8", "Fainting spells"),
        _phq15_q("q9", "Feeling your heart pound or race"),
        _phq15_q("q10", "Shortness of breath"),
        _phq15_q("q11", "Pain or problems during sexual intercourse"),
        _phq15_q("q12", "Constipation, loose bowels, or diarrhea"),
        _phq15_q("q13", "Nausea, gas, or indigestion"),
        _phq15_q("q14", "Feeling tired or having low energy"),
        _phq15_q("q15", "Trouble sleeping"),
    ),
    bands=(
        Band(min=0, max=4, label="Minimal somatic symptom burden", severity="none"),
        Band(min=5, max=9, label="Low somatic symptom burden", severity="low"),
        Band(min=10, max=14, label="Medium somatic symptom burden", severity="moderate"),
        Band(
            min=15,
            max=30,
            label="High somatic symptom burden",
            severity="high",
            advice=(
                "A high symptom burden is worth reviewing with your doctor — bring "
                "this result to the conversation."
            ),
        ),
    ),
)


# --------------------------------------------------------------------------------------
# AUDIT-C — alcohol use screen, in the US Department of Veterans Affairs wording of Bush et
# al. (1998), a US federal work. The VA form's extra "None, I do not drink" answer to the
# second question is left out: it scores 0 like "1 or 2", and "Never" already covers it.
# --------------------------------------------------------------------------------------
_AUDITC = Questionnaire(
    key="auditc",
    attribution=(
        "US Department of Veterans Affairs AUDIT-C; Bush, Kivlahan, McDonell, Fihn & Bradley, "
        "Arch Intern Med 158:1789–1795 (1998)."
    ),
    name="Alcohol Use Screen (AUDIT-C)",
    short_name="AUDIT-C",
    category="substance_use",
    intake_screener=True,
    description="A three-question screen for risky drinking.",
    instructions="Thinking about the past year, pick the answer closest to your experience.",
    min_age=18,
    citation="Bush et al. (1998); US Department of Veterans Affairs AUDIT-C.",
    questions=(
        Question(
            id="q1",
            text="How often did you have a drink containing alcohol in the past year?",
            options=_opts(
                ("Never", 0),
                ("Monthly or less", 1),
                ("Two to four times a month", 2),
                ("Two to three times a week", 3),
                ("Four or more times a week", 4),
            ),
        ),
        Question(
            id="q2",
            text=(
                "How many drinks did you have on a typical day when you were drinking in "
                "the past year?"
            ),
            options=_opts(
                ("1 or 2", 0),
                ("3 or 4", 1),
                ("5 or 6", 2),
                ("7 to 9", 3),
                ("10 or more", 4),
            ),
        ),
        Question(
            id="q3",
            text="How often did you have six or more drinks on one occasion in the past year?",
            options=_opts(
                ("Never", 0),
                ("Less than monthly", 1),
                ("Monthly", 2),
                ("Weekly", 3),
                ("Daily or almost daily", 4),
            ),
        ),
    ),
    bands=(
        Band(min=0, max=2, label="Lower risk", severity="none"),
        Band(
            min=3,
            max=4,
            label="At or above the screening threshold (3+ for women, 4+ for men)",
            severity="low",
            advice=(
                "A score of 3 or more for women, or 4 or more for men, is a positive "
                "screen — consider discussing your drinking with a healthcare professional."
            ),
        ),
        Band(
            min=5,
            max=7,
            label="Above threshold — increased risk",
            severity="moderate",
            advice="Consider discussing your drinking with a healthcare professional.",
        ),
        Band(
            min=8,
            max=12,
            label="High risk",
            severity="high",
            advice=(
                "This level suggests alcohol may be significantly affecting your "
                "health — please discuss it with a healthcare professional."
            ),
        ),
    ),
)


# --------------------------------------------------------------------------------------
# Readiness check-in — a code-only daily training-readiness pulse (ours, not a published
# instrument — hence no citation). Five 0–3 items where HIGHER = BETTER (soreness and
# stress are reverse-worded so 3 is the good end); the score feeds the exercise logger's
# "how ready are you today?" chip.
# --------------------------------------------------------------------------------------
_READINESS = Questionnaire(
    key="readiness_checkin",
    name="Training Readiness Check-in",
    short_name="Readiness",
    category="fitness",
    description="A five-item daily pulse of how ready your body is to train.",
    instructions="Thinking about right now, pick the answer closest to how you feel.",
    higher_is_worse=False,
    questions=(
        Question(
            "q1",
            "How well did you sleep last night?",
            _opts(
                ("Very poorly", 0),
                ("Poorly", 1),
                ("Fairly well", 2),
                ("Very well", 3),
            ),
        ),
        Question(
            "q2",
            "How sore are your muscles today?",
            _opts(
                ("Very sore", 0),
                ("Quite sore", 1),
                ("A little sore", 2),
                ("Not sore at all", 3),
            ),
        ),
        Question(
            "q3",
            "How stressed do you feel?",
            _opts(
                ("Very stressed", 0),
                ("Quite stressed", 1),
                ("A little stressed", 2),
                ("Calm", 3),
            ),
        ),
        Question(
            "q4",
            "How is your energy right now?",
            _opts(
                ("Exhausted", 0),
                ("Low", 1),
                ("Decent", 2),
                ("Full of energy", 3),
            ),
        ),
        Question(
            "q5",
            "How motivated are you to train today?",
            _opts(
                ("Not at all", 0),
                ("Slightly", 1),
                ("Fairly motivated", 2),
                ("Raring to go", 3),
            ),
        ),
    ),
    bands=(
        Band(0, 5, "Take it easy — consider lighter volume today", "moderate"),
        Band(6, 10, "Train as planned", "none"),
        Band(11, 15, "Primed — a good day to push", "none"),
    ),
)


# --------------------------------------------------------------------------------------
# Harvey-Bradshaw Index — Crohn's disease activity (a 1980 scoring rule, in our own wording).
# The abdominal-mass item needs an examination, so it records what a clinician last found;
# "No, or not checked" scores 0, as the index scores no mass.
# --------------------------------------------------------------------------------------
_YES_NO = (("No", 0), ("Yes", 1))


def _hbi_complication(qid: str, text: str) -> Question:
    return Question(id=qid, text=text, options=_opts(*_YES_NO))


_HBI = Questionnaire(
    key="hbi",
    attribution=(
        "Harvey-Bradshaw Index (Harvey and Bradshaw, 1980), in DossierMD's own wording. "
        "The lump question records what a clinician last found."
    ),
    name="Harvey-Bradshaw Index (Crohn's disease activity)",
    short_name="HBI",
    category="digestive",
    description="A short score of how active Crohn's disease has been over the last day.",
    instructions="Answer about yesterday, from waking to going to bed.",
    min_age=18,
    citation=(
        "Harvey RF, Bradshaw JM. A simple index of Crohn's-disease activity. "
        "Lancet 1980;1(8167):514."
    ),
    disclaimer=(
        "This measures Crohn's disease activity; it is not a diagnosis. Your IBD team reads "
        "the score alongside your tests and examination."
    ),
    questions=(
        Question(
            "wellbeing",
            "How was your general wellbeing yesterday?",
            _opts(
                ("Very well", 0),
                ("Slightly below par", 1),
                ("Poor", 2),
                ("Very poor", 3),
                ("Terrible", 4),
            ),
        ),
        Question(
            "pain",
            "How bad was any tummy (abdominal) pain yesterday?",
            _opts(("None", 0), ("Mild", 1), ("Moderate", 2), ("Severe", 3)),
        ),
        Question(
            "liquid_stools",
            "How many liquid or very soft stools did you pass yesterday?",
            input="count",
            count_min=0,
            count_max=30,
        ),
        Question(
            "mass",
            "At your last examination, did a clinician feel a lump (mass) in your tummy?",
            _opts(
                ("No, or not checked", 0),
                ("Possibly", 1),
                ("Yes", 2),
                ("Yes, and it was tender", 3),
            ),
        ),
        _hbi_complication("joints", "Do you have joint pain (arthralgia)?"),
        _hbi_complication("eyes", "Do you have a red, painful eye (uveitis)?"),
        _hbi_complication(
            "erythema_nodosum", "Do you have tender red lumps on your shins (erythema nodosum)?"
        ),
        _hbi_complication("mouth_ulcers", "Do you have mouth ulcers?"),
        _hbi_complication(
            "pyoderma", "Do you have a deep, painful skin ulcer (pyoderma gangrenosum)?"
        ),
        _hbi_complication("fissure", "Do you have a tear near your bottom (anal fissure)?"),
        _hbi_complication("fistula", "Do you have a new fistula?"),
        _hbi_complication("abscess", "Do you have an abscess?"),
    ),
    bands=(
        Band(0, 4, "Remission", "none"),
        Band(5, 7, "Mild activity", "low"),
        Band(
            8,
            16,
            "Moderate activity",
            "moderate",
            advice=(
                "A score of 8 or more usually means active disease. Tell your IBD team, "
                "especially if it is new or getting worse."
            ),
        ),
        Band(
            17,
            48,
            "Severe activity",
            "high",
            advice=(
                "Contact your IBD team or doctor promptly. Seek urgent care for severe pain, a "
                "high temperature, heavy bleeding, or if you cannot keep fluids down."
            ),
        ),
    ),
)


CATALOG: dict[str, Questionnaire] = {
    q.key: q
    for q in (
        _PHQ9,
        _GAD7,
        _PHQ15,
        _AUDITC,
        _MRC,
        _HBI,
        _KATZ,
        _STEADI,
        _READINESS,
    )
}
# Instruments an extension adds (``Extension.questionnaires``), after the core's own.
CATALOG.update(extension_questionnaires(CATALOG))


def get(key: str) -> Questionnaire | None:
    return CATALOG.get(key)


def _band_for(q: Questionnaire, score: int) -> Band | None:
    for band in q.bands:
        if band.min <= score <= band.max:
            return band
    return None


def score_answers(q: Questionnaire, answers: dict[str, int]) -> tuple[int, int, Band | None]:
    """Validate ``answers`` against ``q`` and return ``(score, max_score, band)``.

    Requires every question answered with one of its option values; raises
    ``ValueError`` otherwise. The score is the sum of the selected option values.
    """
    by_id = {question.id: question for question in q.questions}
    missing = [qid for qid in by_id if qid not in answers]
    if missing:
        raise ValueError(f"missing answers for: {', '.join(missing)}")
    total = 0
    for qid, value in answers.items():
        question = by_id.get(qid)
        if question is None:
            raise ValueError(f"unknown question {qid!r}")
        ivalue = int(value)
        if question.input == "count":
            if not (question.count_min <= ivalue <= question.count_max):
                raise ValueError(f"value {value!r} out of range for {qid!r}")
        elif ivalue not in {o.value for o in question.options}:
            raise ValueError(f"invalid value {value!r} for {qid!r}")
        total += ivalue
    return total, q.max_score, _band_for(q, total)


def fired_flags(q: Questionnaire, answers: dict[str, int]) -> tuple[ItemFlag, ...]:
    """The instrument's item-level rules that the given answers trip, in declaration order.

    Deliberately independent of the total and of ``score_answers``' validation, so it can
    also be applied to already-stored answers when re-reading a row written before item
    flags existed (absent must mean "recompute", never "empty because safe").
    """
    out: list[ItemFlag] = []
    for flag in q.item_flags:
        value = answers.get(flag.question_id)
        if value is not None and int(value) >= flag.min_value:
            out.append(flag)
    return tuple(out)


def effective_severity(q: Questionnaire, answers: dict[str, int]) -> str | None:
    """The severity the clients actually render: the band's, raised by any fired flag.

    A flag may only move a result UP the concern ladder. An instrument already in its
    "severe" band is not pulled down to "high" because a "high" flag also fired.
    """
    _score, _mx, band = score_answers(q, answers)
    return severity_with_flags(band.severity if band else None, fired_flags(q, answers))


def severity_with_flags(
    band_severity: str | None, flags: tuple[ItemFlag, ...] | list[ItemFlag]
) -> str | None:
    """``max(band, *flags)`` over ``SEVERITY_RANK``. Split out from
    ``effective_severity`` so readers that already hold a stored band severity (the list
    endpoint, the archive importer) don't re-score to escalate it.

    TWIN: web ``lib/questionnaires.ts severityWithFlags`` ↔ Android ``ui/Questionnaires.kt``
    ↔ iOS ``UI/Questionnaires.swift``. Keep the ladder and the max rule identical.
    """
    best = band_severity
    best_rank = SEVERITY_RANK.get(band_severity or "", -1)
    for flag in flags:
        rank = SEVERITY_RANK.get(flag.severity, -1)
        if rank > best_rank:
            best, best_rank = flag.severity, rank
    return best


def _question_payload(question: Question) -> dict[str, Any]:
    return {
        "id": question.id,
        "text": question.text,
        "options": [{"label": o.label, "value": o.value} for o in question.options],
        "input": question.input,
        "count_min": question.count_min,
        "count_max": question.count_max,
    }


def questionnaire_payload(q: Questionnaire) -> dict[str, Any]:
    return {
        "key": q.key,
        "name": q.name,
        "short_name": q.short_name,
        "category": q.category,
        "description": q.description,
        "instructions": q.instructions,
        "sex": q.sex,
        "min_age": q.min_age,
        "max_age": q.max_age,
        "higher_is_worse": q.higher_is_worse,
        "available_for_new": q.available_for_new,
        "disclaimer": q.disclaimer,
        "citation": q.citation,
        "attribution": q.attribution,
        "max_score": q.max_score,
        "questions": [_question_payload(question) for question in q.questions],
        "item_flags": [
            {
                "question_id": f.question_id,
                "min_value": f.min_value,
                "severity": f.severity,
                "label": f.label,
                "advice": f.advice,
                "crisis": f.crisis,
            }
            for f in q.item_flags
        ],
        "bands": [
            {
                "min": b.min,
                "max": b.max,
                "label": b.label,
                "severity": b.severity,
                "advice": b.advice,
            }
            for b in q.bands
        ],
    }


def catalog_payload(country: str | None = None) -> dict[str, Any]:
    """The serialisable catalog the clients render from, plus the crisis resources for the
    caller's country (Tier-0 — see ``crisis_resources_for``)."""
    return {
        "questionnaires": [questionnaire_payload(q) for q in CATALOG.values()],
        "crisis_resources": crisis_resources_for(country),
    }
