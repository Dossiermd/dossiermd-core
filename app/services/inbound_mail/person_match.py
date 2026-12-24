# app/services/inbound_mail/person_match.py
"""Email in — whose letter is this? Deterministic; no AI.

Default: the address owner's own person. Another family member is suggested only on clearly
stronger evidence from the email body and attachment text, and the Inbox card states why. Nothing
is decrypted to score them: where a family holds its own keys, only dates of birth count.
The user always confirms the person when filing.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
import uuid
from collections.abc import Sequence

from app.services.inbound_mail.types import MemberRef, Suggestion

_LABEL = re.compile(r"(?:\bpatient\b|\bname\b|\bre:|\bdob\b|\bdate of birth\b)")
_LABEL_WINDOW = 40
_LABEL_MAX_LENGTH = len("date of birth")
_NAME_CHARS = r"\w'-"
_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_MONTHS_SHORT = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    # NFKD folds fullwidth /.,; fold Unicode dashes for both name boundaries and dates.
    stripped = "".join(
        "-" if unicodedata.category(c) == "Pd" or c == "\u2212" else c
        for c in decomposed
        if not unicodedata.combining(c) and unicodedata.category(c) != "Cf"
    )
    return re.sub(r"\s+", " ", stripped.casefold()).strip()


def _tokens(display_name: str) -> list[str]:
    return [t for t in re.split(rf"[^{_NAME_CHARS}]+", normalize(display_name)) if len(t) >= 2]


def _starts(pattern: str, text: str) -> list[tuple[int, int]]:
    bounded = rf"(?<![{_NAME_CHARS}])(?:{pattern})(?![{_NAME_CHARS}])"
    return [(m.start(), m.end()) for m in re.finditer(bounded, text)]


def _label_before(text: str, start: int) -> bool:
    # Include the complete longest label; regex boundaries still see the original text.
    window_start = max(0, start - _LABEL_WINDOW - _LABEL_MAX_LENGTH)
    return any(start - m.end() <= _LABEL_WINDOW for m in _LABEL.finditer(text, window_start, start))


def _next_to_digit(text: str, start: int, end: int) -> bool:
    return bool(re.search(r"\d[\s,./-]*$", text[max(0, start - 5) : start])) or bool(
        re.match(r"[\s,./-]*\d", text[end : end + 5])
    )


def _dob_forms(d: datetime.date) -> list[str]:
    day, mon, yr = d.day, d.month, d.year
    month, short = _MONTHS[mon - 1], _MONTHS_SHORT[mon - 1]
    return [
        f"{day:02d}/{mon:02d}/{yr}",
        f"{day}/{mon}/{yr}",
        f"{mon:02d}/{day:02d}/{yr}",
        f"{mon}/{day}/{yr}",
        f"{yr}-{mon:02d}-{day:02d}",
        f"{day:02d}.{mon:02d}.{yr}",
        f"{day:02d}-{mon:02d}-{yr}",
        f"{day} {month} {yr}",
        f"{day:02d} {month} {yr}",
        f"{day} {short} {yr}",
        f"{day:02d} {short} {yr}",
        f"{month} {day}, {yr}",
        f"{short} {day}, {yr}",
        f"{day}-{short}-{yr}",
    ]


def score_member(text: str, member: MemberRef) -> tuple[int, bool, bool]:
    """(score, name_hit, dob_hit) of one member against already-normalised text."""
    tokens = _tokens(member.display_name)
    score = 0
    hits: list[int] = []
    if len(tokens) >= 2:
        first, last = tokens[0], tokens[-1]
        in_order = r"\s+".join(re.escape(t) for t in tokens)
        reversed_ = rf"{re.escape(last)},?\s+{re.escape(first)}"
        full = _starts(in_order, text) + _starts(reversed_, text)
        initial = (
            rf"{re.escape(first[0])}\.?\s+{re.escape(last)}"
            rf"|{re.escape(last)},?\s+{re.escape(first[0])}"
        )
        partial = _starts(initial, text)
        hits = [s for s, _e in full + partial]
        if full:
            score += 2
        elif partial:
            score += 1
        if hits and any(_label_before(text, s) for s in hits):
            score += 1
    elif len(tokens) == 1:
        hits = [
            s
            for s, e in _starts(re.escape(tokens[0]), text)
            if not _next_to_digit(text, s, e) and _label_before(text, s)
        ]
        if hits:
            score += 3  # the name (+2) and its label (+1)
    dob_hit = member.birth_date is not None and any(
        re.search(rf"(?<!\d){re.escape(form)}(?!\d)", text)
        for form in _dob_forms(member.birth_date)
    )
    if dob_hit:
        score += 3
    return score, bool(hits), dob_hit


def _reason(member: MemberRef, name_hit: bool, dob_hit: bool) -> str:
    words = member.display_name.strip().split()
    if not words:  # the worker can't read the names of a family that holds its own keys
        return "Date of birth matches"
    first = words[0]
    if name_hit and dob_hit:
        return f"Name and date of birth match {first}"
    if dob_hit:
        return f"Date of birth matches {first}"
    return f"Name matches {first}"


def suggest_person(
    texts: Sequence[str], members: Sequence[MemberRef], owner_user_id: uuid.UUID
) -> Suggestion:
    text = normalize("\n".join(t for t in texts if t))
    owner = next((m for m in members if m.user_id == owner_user_id), None)
    owner_score = score_member(text, owner)[0] if owner is not None else 0
    best: tuple[int, MemberRef, bool, bool] | None = None
    tied = False
    for member in members:
        if owner is not None and member.id == owner.id:
            continue
        score, name_hit, dob_hit = score_member(text, member)
        if best is None or score > best[0]:
            best, tied = (score, member, name_hit, dob_hit), False
        elif score == best[0]:
            tied = True
    if best is not None and not tied and best[0] >= 3 and best[0] >= owner_score + 2:
        return Suggestion(best[1].id, _reason(best[1], best[2], best[3]))
    return Suggestion(owner.id if owner is not None else None, None)
