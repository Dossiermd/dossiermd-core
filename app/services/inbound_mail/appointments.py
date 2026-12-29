# app/services/inbound_mail/appointments.py

"""Free-text appointment proposals + matching them to existing events (Email in).

The AI sidecar's ``/extract-appointments`` reads a forwarded confirmation ("Your appointment
with Dr Patel is on Tue 14 Oct at 10:40") and answers with loosely-typed dicts. Nothing it
says is trusted: :func:`validate_items` re-checks every field — a real date inside a window
around the email's own sent date, a real 24-hour time, capped strings — and drops what fails.
Every proposal is still only a PROPOSAL: the user confirms it in the Inbox before an event is
created or changed.

Egress rule (binding, same as the document second reader): the text is Tier-1 PHI, so the
call happens only when ``llm_second_read_enabled()`` — an in-deployment AI service, or the
operator's explicit ``DM_AI_EXTERNAL_ENABLED``. Callers never pass Tier-2 (``#private`` or
held) text here; ``process.py`` owns that rule.

:func:`match_events` links a reschedule/cancellation — or a re-sent ``.ics`` invite — to the
person's existing event, so the Inbox can offer "Update this event" instead of a duplicate.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
import re
import uuid
from collections.abc import Sequence
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.security.envelope import FamilyCipher, LockedPrivateEpochError
from app.services.ai_egress import ai_service_client
from app.services.extract_llm import llm_second_read_enabled
from app.services.inbound_mail.constants import AI_TEXT_MAX, MATCH_WINDOW_DAYS, MAX_PROPOSALS
from app.services.inbound_mail.types import Proposal
from app.services.schedule import decrypt_event, public_event_filters

logger = logging.getLogger("mm.inbound_mail.appointments")

ProposalKind = Literal["new", "reschedule", "cancel", "cancel_series"]
_KINDS: dict[str, ProposalKind] = {"new": "new", "reschedule": "reschedule", "cancel": "cancel"}

#: Cap on every free-text field of a proposal (title, clinician, location).
STRING_CAP = 200
#: Minimum match score: a same-day event, or two shared words on another day.
MATCH_MIN_SCORE = 2
#: Confidence for an item that gave none (or gave garbage).
DEFAULT_CONFIDENCE = 0.5

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"([0-9]{1,2}):([0-9]{2})")
_WORD = re.compile(r"[a-z0-9]+")


def _shift_years(day: datetime.date, years: int) -> datetime.date:
    year = day.year + years
    if year < datetime.MINYEAR:
        return datetime.date.min
    if year > datetime.MAXYEAR:
        return datetime.date.max
    try:
        return day.replace(year=year)
    except ValueError:  # 29 Feb → 28 Feb in a non-leap year
        return day.replace(year=year, day=28)


def _shift_days(day: datetime.date, days: int) -> datetime.date:
    try:
        return day + datetime.timedelta(days=days)
    except OverflowError:
        return datetime.date.min if days < 0 else datetime.date.max


def _parse_date(value: Any) -> datetime.date | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _DATE.fullmatch(text):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def _parse_time(value: Any) -> tuple[bool, str | None]:
    """(valid, "HH:MM" | None). Absent/blank is valid-and-None; anything else must parse."""
    if value is None:
        return True, None
    if not isinstance(value, str):
        return False, None
    text = value.strip()
    if not text:
        return True, None
    m = _TIME.fullmatch(text)
    if not m:
        return False, None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return False, None
    return True, f"{hour:02d}:{minute:02d}"


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    collapsed = " ".join(value.split())[:STRING_CAP]
    try:
        collapsed.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return collapsed or None


def _confidence(value: Any) -> float:
    if isinstance(value, int):
        return float(min(1, max(0, value)))
    try:
        c = float(value)
    except (TypeError, ValueError):
        return DEFAULT_CONFIDENCE
    if c != c:  # NaN
        return DEFAULT_CONFIDENCE
    return min(1.0, max(0.0, c))


def validate_items(
    items: Sequence[Any], reference_date: datetime.date, tz: str | None
) -> list[Proposal]:
    """Re-validate the sidecar's raw items into proposals. Order-preserving; see the module
    docstring for exactly what is kept."""
    lo, hi = _shift_years(reference_date, -1), _shift_years(reference_date, 2)
    out: list[Proposal] = []
    seen: set[tuple[str, datetime.date, str | None]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_kind = item.get("kind")
        kind = _KINDS.get(raw_kind) if isinstance(raw_kind, str) else None
        if kind is None:
            continue
        day = _parse_date(item.get("date"))
        if day is None or not lo <= day <= hi:
            continue
        ok, time = _parse_time(item.get("time"))
        if not ok:
            continue
        ok_end, end_time = _parse_time(item.get("end_time"))
        if not ok_end or time is None or (end_time is not None and end_time <= time):
            end_time = None
        key = (kind, day, time)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            Proposal(
                proposal_id=f"txt:{len(out)}",
                kind=kind,
                date=day,
                time=time,
                end_time=end_time,
                tz=tz,
                title=_text(item.get("title")),
                clinician=_text(item.get("clinician")),
                location=_text(item.get("location")),
                confidence=_confidence(item.get("confidence")),
                source="text",
            )
        )
        if len(out) >= MAX_PROPOSALS:
            break
    return out


async def extract_free_text(
    text: str, reference_date: datetime.date, tz: str | None
) -> list[Proposal]:
    """Ask the sidecar for appointments in ``text``. ``[]`` when the AI may not read it, or
    on ANY failure — ``.ics`` invites are parsed separately and never depend on this."""
    if not text.strip() or not llm_second_read_enabled():
        return []
    s = get_settings()
    client = await ai_service_client(s.ai_extract_timeout)
    if client is None:
        return []
    try:
        async with client:
            resp = await client.post(
                f"{s.ai_service_url.rstrip('/')}/extract-appointments",
                json={
                    "text": text[:AI_TEXT_MAX],
                    "reference_date": reference_date.isoformat(),
                    "timezone": tz or "UTC",
                },
            )
            resp.raise_for_status()
            data = resp.json()
        items = data.get("appointments") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return validate_items(items, reference_date, tz)
    except Exception as exc:  # noqa: BLE001 — proposals are best-effort
        logger.debug("appointment reader unavailable: %s", type(exc).__name__)
        return []


def _words(*values: str | None) -> set[str]:
    out: set[str] = set()
    for value in values:
        if value:
            out |= {w for w in _WORD.findall(value.lower()) if len(w) >= 4}
    return out


def _about_visit(proposal: Proposal, visit: CalendarEvent) -> Proposal:
    """A cancelled series, shown with the date of the visit that is still open."""
    return dataclasses.replace(
        proposal,
        date=visit.scheduled_for,
        time=visit.scheduled_time,
        end_time=None,
        tz=visit.timezone,
        match_event_id=visit.id,
    )


async def _match_one(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    proposal: Proposal,
    today: datetime.date,
) -> Proposal:
    if member_id is None:
        return proposal
    # Automated processing never reads, nor proposes changes to, a private event.
    in_scope = (
        CalendarEvent.family_id == family_id,
        CalendarEvent.member_id == member_id,
        *public_event_filters(),
    )
    open_events = select(CalendarEvent).where(
        *in_scope,
        CalendarEvent.event_type == EventType.appointment,
        CalendarEvent.status == EventStatus.scheduled,
        # Filing refuses to change these: they follow a treatment course or a medication.
        CalendarEvent.treatment_cycle_id.is_(None),
        CalendarEvent.supplement_id.is_(None),
    )
    # UID and fuzzy matches share the suggested-person/window scope.
    candidates = open_events.where(
        CalendarEvent.scheduled_for >= _shift_days(proposal.date, -MATCH_WINDOW_DAYS),
        CalendarEvent.scheduled_for <= _shift_days(proposal.date, MATCH_WINDOW_DAYS),
    )
    same_uid = select(CalendarEvent.id).where(
        *in_scope, CalendarEvent.external_uid_hash == proposal.uid_hash
    )
    if proposal.kind == "cancel_series":
        # A series' rule starts at its first visit, so the date can't find the open one.
        if proposal.uid_hash:
            visits = [
                event
                for event in await session.scalars(
                    open_events.where(
                        CalendarEvent.external_uid_hash == proposal.uid_hash
                    ).order_by(CalendarEvent.scheduled_for)
                )
                if event.recurrence_interval is not None or event.scheduled_for >= today
            ]
            if visits:
                # The repeating one ends the series; visits added one by one have none.
                visit = next((e for e in visits if e.recurrence_interval is not None), visits[0])
                if len(visits) == 1 and visit.recurrence_interval is None:
                    proposal = dataclasses.replace(proposal, kind="cancel")
                return _about_visit(proposal, visit)
            if await session.scalar(same_uid.limit(1)):
                return proposal  # every visit is over or marked: nothing is left to cancel
        # Not a series here, or one typed in by hand: only the visit on the email's date.
        found = await _match_one(
            session,
            cipher,
            family_id,
            member_id,
            dataclasses.replace(proposal, kind="cancel"),
            today,
        )
        if found.match_event_id is None:
            return proposal
        visit = await session.get_one(CalendarEvent, found.match_event_id)
        # The date alone may be another appointment's, and one that is over may have taken place.
        content = decrypt_event(cipher, visit)
        same_title = (proposal.title or "").strip().casefold() == content.title.strip().casefold()
        same_words = _words(proposal.title, proposal.location, proposal.clinician) & _words(
            content.title, content.location
        )
        if visit.external_uid_hash is not None or not (same_title or same_words):
            return proposal
        if visit.recurrence_interval is not None:
            return _about_visit(proposal, visit)
        return found if visit.scheduled_for >= today else proposal
    cancelling = proposal.kind == "cancel"
    if cancelling:
        # Each visit of a series is its own event: only the one on the email's date is meant.
        # It may still be on the day it had before the clinic moved it.
        on_date = CalendarEvent.scheduled_for.in_(
            {proposal.date, proposal.visit_on or proposal.date}
        )
        several = same_uid.where(
            or_(
                CalendarEvent.status == EventStatus.scheduled,
                CalendarEvent.recurrence_interval.is_not(None),
                CalendarEvent.scheduled_for == proposal.date,
            )
        )
        one_of_several = proposal.visit_on is not None or (
            proposal.uid_hash is not None
            and len((await session.scalars(several.limit(2))).all()) > 1
        )
        candidates = candidates.where(
            on_date if one_of_several else or_(CalendarEvent.recurrence_interval.is_(None), on_date)
        )
    if proposal.uid_hash:
        # Several events can share a UID: the visit the invite names, else the one nearest the
        # email's date, then the newest.
        by_uid = min(
            await session.scalars(
                candidates.where(CalendarEvent.external_uid_hash == proposal.uid_hash).order_by(
                    CalendarEvent.created_at.desc()
                )
            ),
            key=lambda event: (
                event.scheduled_for != proposal.visit_on,
                abs((event.scheduled_for - proposal.date).days),
            ),
            default=None,
        )
        if (
            by_uid is not None
            and proposal.kind == "new"
            and by_uid.scheduled_for not in (proposal.date, proposal.visit_on)
            and proposal.visit_on is not None
            and await session.scalar(
                same_uid.where(CalendarEvent.scheduled_for == proposal.visit_on).limit(1)
            )
        ):
            # The visit it names is here but no longer open, so it books that visit again. It is
            # proposed as new; changing the nearest open visit is the other choice.
            return dataclasses.replace(proposal, match_event_id=by_uid.id)
        if by_uid is not None:
            kind: ProposalKind = "reschedule" if proposal.kind == "new" else proposal.kind
            return dataclasses.replace(proposal, kind=kind, match_event_id=by_uid.id)
        # The UID names an event that is out of reach (another visit of its series, or one already
        # cancelled): no look-alike may be cancelled in its place.
        if cancelling and await session.scalar(same_uid.limit(1)):
            return proposal
    if proposal.kind == "new":
        return proposal
    rows = (await session.execute(candidates)).scalars()
    wanted = _words(proposal.title, proposal.location, proposal.clinician)
    best: CalendarEvent | None = None
    best_key: tuple[int, int, str] | None = None
    for event in rows:
        try:
            content = decrypt_event(cipher, event)
        except (InvalidTag, LockedPrivateEpochError):
            continue  # one unreadable appointment must not keep the email from opening
        shared = len(wanted & _words(content.title, content.location))
        score = (2 if event.scheduled_for == proposal.date else 0) + min(3, shared)
        if score < MATCH_MIN_SCORE:
            continue
        key = (-score, abs((event.scheduled_for - proposal.date).days), str(event.id))
        if best_key is None or key < best_key:
            best, best_key = event, key
    if best is None:
        return proposal
    return dataclasses.replace(proposal, match_event_id=best.id)


async def match_events(
    session: AsyncSession,
    cipher: FamilyCipher,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    proposals: Sequence[Proposal],
    today: datetime.date,
) -> list[Proposal]:
    """Return copies of ``proposals`` with ``match_event_id`` (and, for a re-sent invite,
    ``kind``) filled in. ``cipher`` must be the open family cipher — event titles and
    locations are Tier-1 and are decrypted here, in memory only, to compare words. ``today`` is
    the owner's account day."""
    matched = [
        await _match_one(session, cipher, family_id, member_id, proposal, today)
        for proposal in proposals
    ]
    # The email may also name the visit that ends the series. Cancelling it is the same choice,
    # and a visit that is kept or moved is added beside it.
    series = {p.proposal_id for p in proposals if p.kind == "cancel_series"}
    ending = {p.match_event_id for p in matched if p.proposal_id in series and p.match_event_id}
    out: list[Proposal] = []
    for p in matched:
        if p.proposal_id in series or p.match_event_id not in ending:
            out.append(p)
        elif p.kind != "cancel":
            out.append(dataclasses.replace(p, kind="new", match_event_id=None))
    return out
