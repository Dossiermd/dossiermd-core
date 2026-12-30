"""The assistant's answer when no AI model writes one: the records that match the question.

Works on the chunks already retrieved for the question (``rag/structured.py`` and
``rag/retrieval.py``, private entries excluded there) and reads nothing itself. A question that
names a kind of record ("lab results") is answered from that kind only, or told there are none;
any other question by the words it shares with what is on record. It quotes and counts, and never
interprets: a question that asks for a judgement is told so.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace

from app.rag.retrieval import Fact, RetrievedChunk
from app.rag.structured import LAB_PANELS
from app.schemas import RenderPreferencesOut
from app.services.render_preferences import render_dates

#: Shown above the excerpts when a model is set up but did not answer.
MODEL_DID_NOT_ANSWER = "The AI model didn't answer, so this comes straight from your records."
#: Ends an answer that the model broke off.
MODEL_STOPPED = "The AI model stopped here, so this answer is not complete."
#: Ends an answer in a conversation about everyone, in a family of several people.
OWN_LISTS = (
    "Lists and lab results here are your own. Documents and notes can be about anyone in the "
    "family. To see one person's records, start a new conversation and choose them under "
    '"Ask about".'
)

_MAX_FACTS = 50
_MAX_PANELS = 3
_MAX_PASSAGES = 3
_MAX_PASSAGE = 320
#: Cosine distance under which a passage is about the question. The hash-based stand-in for an
#: embedding model scores near 1 for everything, so it never passes.
_NEAR = 0.6


@dataclass(frozen=True)
class _Topic:
    name: str  # as in "I found no <name> on record."
    kinds: frozenset[str]  # RetrievedChunk.kind
    pattern: re.Pattern[str]
    record_type: str | None = None  # how the indexer starts such a record's text


def _topic(name: str, kinds: str, words: str, record_type: str | None = None) -> _Topic:
    pattern = re.compile(rf"\b(?:{words})\b", re.IGNORECASE)
    return _Topic(name, frozenset(kinds.split()), pattern, record_type)


_TOPICS = (
    _topic(
        "lab results",
        "lab_panel",
        r"labs?|panels?|results?|blood tests?|blood work|reference ranges?",
        "lab result",
    ),
    _topic(
        "current medications",
        "medication",
        r"medications?|medicines?|meds|drugs?|prescriptions?",
        "medication",
    ),
    _topic("current supplements", "supplement", r"supplements?"),
    _topic("current treatments or medications", "treatment medication", r"treatments?|chemo\w*"),
    _topic("allergies", "allergy", r"allerg\w*|intoleran\w*"),
    _topic("vaccinations", "immunization", r"vaccin\w*|immuni[sz]\w*|shots?|jabs?|boosters?"),
    _topic("conditions", "condition", r"conditions?|diagnos\w*|illness\w*|diseases?"),
    _topic("measurements", "measurement", r"measurements?|readings?|vitals?"),
    _topic("period entries", "cycle", r"periods?|menstrua\w*"),
    _topic("sleep entries from the last 14 days", "sleep", r"sleep\w*|slept"),
    _topic("workouts from the last 28 days", "workout", r"workouts?|exercis\w*|training"),
    _topic(
        "food entries from the last 7 days",
        "nutrition",
        r"nutrition\w*|calori\w*|food (?:diary|log|entr\w+)|eat|eating|ate|diet|protein|carbs|"
        r"macros",
    ),
)
# Words that fit two kinds: they count only when the question names neither.
_TAKING = _topic(
    "current medications or supplements", "medication supplement", r"tak(?:e|ing)|doses?"
)

# What people type for a name that is written differently on record.
_SHORT_FOR = {
    "bp": "blood pressure",
    "hr": "heart rate",
    "temp": "temperature",
    "a1c": "hba1c",
    "blood sugar": "glucose",
}
_SHORT = re.compile(rf"\b(?:{'|'.join(_SHORT_FOR)})\b", re.IGNORECASE)

_JUDGEMENT = re.compile(
    r"\b(?:should|interact\w*|safe|healthy|unhealthy|normal|worr\w+|risks?|avoid|due|mean|means|"
    r"why|caus\w+|better|worse|improv\w+|recommend\w*)\b",
    re.IGNORECASE,
)
_OUT_OF_RANGE = re.compile(
    r"\b(?:abnormal|out of range|outside|flagged|too high|too low|normal|in range)\b",
    re.IGNORECASE,
)

# Never what a question is about. Times of day are here on purpose: a dose listed as "08:00"
# would be left out of an answer that kept only the lines saying "morning".
_COMMON = frozenset(
    """
    about active after all also and any anything are ask average been compare contain details
    explain food happen happened happening mention mentions please quick read
    onward onwards through until till review understand been before being best between blood
    can could count current currently daily date day days did does done each entries entry ever
    every family file find for from get give good had has have health high how into know last
    late later latest least less list logged long look low many may meant month months more
    morning evening afternoon night noon bedtime most much need needed new next not now often
    old one our out outside over past person please range rate recent recently record recorded
    records reference see she show since some start started still summarise summarize summary
    take taken taking tell test tests than that the their them then there these they this time
    times today twice once two type under use used was way week weekly weeks well were what when
    where which while who why will with would year years yesterday you your his her him its
    amount level levels value values number history overview
    """.split()  # noqa: SIM905 — a readable block
)


def _words(text: str) -> set[str]:
    """Lower-case words without a plural "s"; short ones only with a digit in them ("d3")."""
    found = re.findall(r"[^\W_]+", text.casefold())
    return {
        w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
        for w in found
        if not w.isdigit() and (len(w) > 2 or any(c.isdigit() for c in w))
    }


_IGNORED = _COMMON | _words(" ".join(_COMMON))
# Too common to look for alone, but a question may hold nothing else ("What is my blood type?"):
# then every one of them has to be there.
_WEAK = frozenset("blood type family history health level rate range".split())


def _subject(question: str) -> set[str]:
    """What the question is about, beyond the kind of record it names."""
    for topic in (*_TOPICS, _TAKING):
        question = topic.pattern.sub(" ", question)
    question = _JUDGEMENT.sub(" ", _OUT_OF_RANGE.sub(" ", question))
    return _words(question) - _IGNORED


_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
# "5 Jan 2026", "January 5th, 2026", "January"
_MONTH = re.compile(
    rf"\b(?:{_DAY}\s+(?:of\s+)?)?"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
    rf"(?:\s+{_DAY}\b)?(?:,?\s+(?:of\s+)?((?:19|20)\d\d)\b)?",
    re.IGNORECASE,
)
# A bare number is a year only here: "more than 2000 calories" has none.
_YEAR = re.compile(r"\b(?:in|from|during|since|before|after|until)\s+((?:19|20)\d\d)\b", re.I)
_IN_BEFORE = re.compile(r"\b(?:in|from|during|of|for|on|last|since|until|to|and|or)\s+$", re.I)
_OPEN_BEFORE = re.compile(r"\b(?:since|before|after|until|till|by)\s+(?:the\s+)?$", re.I)
_OPEN_AFTER = re.compile(r"\s*(?:to|until|till|through|onwards?|[-–])(?!\w)", re.I)
_PANEL_DATE = re.compile(r"\((\d{4})-(\d{2})-\d{2}\)")


@dataclass(frozen=True)
class _Period:
    month: int | None
    year: str | None

    def __str__(self) -> str:
        month = calendar.month_name[self.month] if self.month else None
        return " ".join(part for part in (month, self.year) if part)

    def holds(self, panel: RetrievedChunk) -> bool:
        date = _PANEL_DATE.search(panel.source)
        return bool(
            date and self.year in (None, date.group(1)) and self.month in (None, int(date.group(2)))
        )


def _period(question: str) -> tuple[_Period | None, str]:
    """The one month or year the question is about, and the question without its months. It is
    None for a stretch of time ("since March", "January to June")."""
    months = [
        m
        for m in _MONTH.finditer(question)
        # "May I see my results?"
        if m.group().lower() != "may" or _IN_BEFORE.search(question[: m.start()])
    ]
    rest = question
    for m in reversed(months):
        rest = f"{rest[: m.start()]} {rest[m.end() :]}"
    years = list(_YEAR.finditer(rest)) if not months else []
    if len(months) + len(years) != 1:
        return None, rest
    at = (months or years)[0]
    before = question[: at.start(1)] if years else question[: at.start()]
    if _OPEN_BEFORE.search(before) or _OPEN_AFTER.match(question, at.end()):
        return None, rest
    if years:
        return _Period(None, at.group(1)), rest
    number = [name[:3].lower() for name in calendar.month_name].index(at.group(1)[:3].lower())
    return _Period(number, at.group(2)), rest


def _from_period(
    chunks: list[RetrievedChunk], period: _Period | None
) -> tuple[list[RetrievedChunk], bool]:
    """The chunks without the lab panels from another time, and whether any panel is from the
    period; all of them when none is. Lists stay whole, since each line shows its date."""
    if period and any(c.kind == "lab_panel" and period.holds(c) for c in chunks):
        return [c for c in chunks if c.kind != "lab_panel" or period.holds(c)], True
    return chunks, False


def _is_passage(chunk: RetrievedChunk) -> bool:
    return chunk.kind in ("record", "document")


def _asked_words(question: str, subject: set[str]) -> str:
    """The subject as the person wrote it: '"penicillin" or "amoxicillin"'."""
    written = [w for w in re.findall(r"[^\W_]+", question) if _words(w) & subject]
    return " or ".join(f'"{w}"' for w in dict.fromkeys(written))


def _matching(
    chunks: list[RetrievedChunk],
    subject: set[str],
    *,
    every_word: bool = False,
    panel_names: bool = False,
) -> list[RetrievedChunk]:
    """The chunks that mention the subject, each cut down to the lines that do.
    ``panel_names``: a lab panel whose name mentions it counts whole."""

    def about(text: str) -> bool:
        found = subject & _words(text)
        return found == subject if every_word else bool(found)

    if not subject:
        return []
    out = []
    for chunk in chunks:
        if _is_passage(chunk):
            if about(f"{chunk.source} {chunk.text}"):
                out.append(chunk)
        elif panel_names and chunk.kind == "lab_panel" and about(chunk.source):
            out.append(chunk)
        elif facts := tuple(f for f in chunk.facts if about(f.text)):
            out.append(replace(chunk, facts=facts))
    return out


def _content(chunk: RetrievedChunk) -> str:
    """A passage without the "condition: Asthma" line the indexer starts a record with, which
    the heading already says."""
    first, _, rest = chunk.text.partition("\n")
    title = first.partition(": ")[2]
    if chunk.kind == "record" and title and title in chunk.source:
        return rest
    return chunk.text


def _passage(chunk: RetrievedChunk, subject: set[str]) -> str:
    """Up to ``_MAX_PASSAGE`` characters of a record or document, from near the first match."""
    text = " ".join(_content(chunk).split())
    if len(text) <= _MAX_PASSAGE:
        return text
    at = next((m.start() for m in re.finditer(r"[^\W_]+", text) if subject & _words(m.group())), 0)
    start = 0 if at < _MAX_PASSAGE // 2 else text.rfind(" ", 0, at - _MAX_PASSAGE // 4) + 1
    piece = text[start : start + _MAX_PASSAGE]
    if start + _MAX_PASSAGE < len(text):
        piece = piece.rsplit(" ", 1)[0] + "…"
    return ("…" if start else "") + piece


def _section(chunk: RetrievedChunk, subject: set[str]) -> str:
    if _is_passage(chunk):
        return f"**{chunk.source}**\n{_passage(chunk, subject)}".strip()
    lines = [f"- {fact.text}" for fact in chunk.facts[:_MAX_FACTS]] or ["- No results to show"]
    if len(chunk.facts) > _MAX_FACTS:
        lines.append(f"- and {len(chunk.facts) - _MAX_FACTS} more")
    return "\n".join([f"**{chunk.source}**", *lines])


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _out_of_range(
    panels: list[RetrievedChunk], *, latest: bool
) -> tuple[str, list[RetrievedChunk]]:
    panels = [p for p in panels if p.facts] or panels
    facts: list[Fact] = [f for p in panels for f in p.facts]
    if not facts:
        return "These lab panels have no results to compare.", panels
    outside = [
        replace(p, facts=kept)
        for p in panels
        if (kept := tuple(f for f in p.facts if f.in_range is False))
    ]
    n = sum(len(p.facts) for p in outside)
    unjudged = sum(f.in_range is None for f in facts)
    where = f"{'your latest ' if latest else ''}{_plural(len(panels), 'panel')}"
    scope = f"the {_plural(len(facts), 'result')} in {where}"
    intro = (
        f"{n} of {scope} {'is' if n == 1 else 'are'} marked outside the reference range."
        if n
        else f"None of {scope} {'is' if len(facts) == 1 else 'are'} marked outside the "
        "reference range."
    )
    if unjudged:
        intro += f" {unjudged} {'has' if unjudged == 1 else 'have'} no range to compare with."
    return intro, outside or panels


def _none_found(what: str, chunks: list[RetrievedChunk], *, understood: bool) -> str:
    if what:
        found = f"I found no {what} on record."
    elif understood:
        # Not "nothing on record": older panels and stopped medications are not looked at.
        found = (
            "I found nothing about that. I look at current medications and treatments, the "
            f"latest {LAB_PANELS} lab panels, recent entries, and matching documents and notes."
        )
    else:
        found = "I couldn't tell which records you mean. Try naming one, such as a medication."
    text = f"{found} Anything marked private is left out here."
    kinds = {c.kind for c in chunks}
    has = [t.name for t in _TOPICS if len(t.kinds) == 1 and t.kinds & kinds]
    if has:
        text += f"\n\nYou can ask about: {', '.join(has)}."
    return text


def excerpt_answer(
    question: str,
    chunks: list[RetrievedChunk],
    preferences: RenderPreferencesOut,
    *,
    own_lists: bool = False,
) -> tuple[str, list[RetrievedChunk]]:
    """The answer, and the chunks it quotes. ``own_lists``: the question is about a family of
    several people, and the lists are only the asker's."""
    text, used = _answer(question, chunks)
    if own_lists:
        text += f"\n\n{OWN_LISTS}"
    return render_dates(text, preferences), used


def _answer(question: str, chunks: list[RetrievedChunk]) -> tuple[str, list[RetrievedChunk]]:
    question = _SHORT.sub(lambda m: f"{m.group()} {_SHORT_FOR[m.group().lower()]}", question)
    period, undated = _period(question)
    subject = _subject(undated)
    weak: set[str] = set()
    named = [t for t in _TOPICS if t.pattern.search(question)]
    if not named and _TAKING.pattern.search(question):
        named = [_TAKING]

    missing: list[str] = []
    notes: list[str] = []  # what was asked for and is not among what is shown
    about: list[RetrievedChunk] = []  # the chunks that mention the subject
    shown: list[RetrievedChunk] = []
    others: list[RetrievedChunk] = []  # of another kind than asked for
    narrowed = False  # the panels are the ones asked for, not simply the latest
    if named:
        for topic in named:
            own = [
                c
                for c in chunks
                if c.kind in topic.kinds
                or (topic.record_type and c.text.startswith(f"{topic.record_type}: "))
            ]
            if not own:
                missing.append(topic.name)
                continue
            matched = _matching(own, subject, panel_names=True)
            if subject and not matched:
                words = _asked_words(undated, subject)
                notes.append(f"None of the {topic.name} I looked at mention {words}.")
            found, dated = _from_period(matched or own, period)
            if "lab_panel" in topic.kinds:
                narrowed = bool(matched) or dated
            about += matched
            shown += [c for c in found if c not in shown]
        if not about:
            # It can sit in a letter that nobody typed in, or be another kind of record.
            rest = [c for c in chunks if c not in shown]
            others = _matching(rest, subject)
            if not shown:
                others += [
                    c
                    for c in rest
                    if c.kind == "document" and c.distance < _NEAR and c not in others
                ]
            shown = others + shown
    else:
        weak = _words(question) & _WEAK
        shown = _matching(chunks, subject or weak, every_word=not subject)
        shown += [c for c in chunks if _is_passage(c) and c.distance < _NEAR and c not in shown]
        # "How is my thyroid?" can be answered by a panel of that name.
        shown = shown or _matching(chunks, subject, panel_names=True)
        if not shown and not subject and period:
            shown = [c for c in chunks if c.kind == "lab_panel" and period.holds(c)]
        shown, _ = _from_period(shown, period)
        narrowed = True

    # The snapshot lists panels oldest first, for a model to follow; a person wants the newest.
    panels = [c for c in shown if c.kind == "lab_panel"][::-1]
    if period and panels and not any(period.holds(p) for p in panels):
        notes.append(f"None of these lab panels are from {period}.")
    ranges = bool(_OUT_OF_RANGE.search(question))
    cut = not narrowed and not ranges and len(panels) > _MAX_PANELS
    if cut:
        panels = panels[:_MAX_PANELS]
    older = cut or sum(c.kind == "lab_panel" for c in chunks) >= LAB_PANELS
    lists = [c for c in shown if c.kind not in ("lab_panel", "lab_trend") and not _is_passage(c)]
    listed = {ref for c in lists for ref in c.sources}
    passages = [
        c
        for c in shown
        if _is_passage(c) and (_content(c).strip() or not listed.issuperset(c.sources))
    ][:_MAX_PASSAGES]

    if not (panels or lists or passages):
        return _none_found(
            " or ".join(missing), chunks, understood=bool(subject or named or weak)
        ), []

    intro = "Here's what I found on record:"
    if panels and ranges:
        intro, panels = _out_of_range(panels, latest=not narrowed)
        intro += " Your clinician can tell you what that means."
    elif _JUDGEMENT.search(question):
        intro = (
            "I can show what's on record but not judge it, so ask your clinician about that. "
            f"{intro}"
        )
    if notes:
        intro = f"{' '.join(notes)} {intro}"
    if missing:
        intro = f"I found no {' or '.join(missing)} on record. {intro}"
    used = [*passages, *panels, *lists] if others else [*panels, *lists, *passages]
    parts = [intro, *(_section(c, subject) for c in used)]
    if panels and older:
        parts.append("Older lab panels are under Lab results.")
    return "\n\n".join(parts), used
