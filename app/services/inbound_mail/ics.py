# app/services/inbound_mail/ics.py
"""Email in — ``.ics`` calendar invites → appointment proposals (deterministic, no AI).

Proposals only PROPOSE: the user confirms each one when filing. The invite's UID is kept only as
a SHA-256 (``uid_hash``) so a later update/cancel for the same appointment finds the event; the
UID itself is never stored.
"""

from __future__ import annotations

import datetime
import hashlib
import re
from itertools import islice
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import icalendar
from icalendar.parser.content_line import Contentline
from icalendar.parser.ical.component import ComponentIcalParser
from icalendar.timezone.windows_to_olson import WINDOWS_TO_OLSON

from app.services.inbound_mail.constants import MAX_PROPOSALS
from app.services.inbound_mail.types import Proposal

_TEXT_MAX = 200


class _CalendarParser(ComponentIcalParser):
    """Parse per-message values without icalendar's shared timezone resolver/cache."""

    def parse_and_add_property(
        self,
        name: str,
        params: icalendar.Parameters,
        val: str,
        tzid: str | None,
        line: Contentline,
    ) -> None:
        # Keep the parameter for our ZoneInfo lookup, but never resolve it in the dependency.
        super().parse_and_add_property(name, params, val, None, line)

    def handle_end_component(self, vals: str) -> None:
        if vals.upper() == "VTIMEZONE":
            # The base method evaluates and globally caches this definition. Discard it instead.
            self._stack.pop()
            return
        super().handle_end_component(vals)


def _clip(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text[:_TEXT_MAX] or None


def _zone(name: str | None) -> ZoneInfo | None:
    if name is None:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _with_zone(dt: datetime.datetime, tzid: object, fallback_zone: ZoneInfo) -> datetime.datetime:
    if dt.tzinfo is not None or not isinstance(tzid, str):
        return dt
    zone = _zone(tzid) or _zone(WINDOWS_TO_OLSON.get(tzid, tzid)) or fallback_zone
    return dt.replace(tzinfo=zone)


def _localise(
    dt: datetime.datetime,
    fallback_tz: str | None,
    fallback_zone: ZoneInfo,
    forwarded_at: datetime.datetime | None,
    tzid: object,
) -> tuple[datetime.datetime, str | None]:
    """A floating time stays as written; an IANA-zoned time keeps its zone;
    UTC is converted into ``fallback_tz``. Embedded timezone definitions are never used."""
    if dt.tzinfo is None:
        return dt, fallback_tz
    key = getattr(dt.tzinfo, "key", None)
    if isinstance(key, str) and key and key.upper() != "UTC" and _zone(key) is not None:
        return dt, key
    if key == "UTC" and isinstance(tzid, str):
        # Distinguish explicit TZID=UTC from a Z timestamp (both parse as ZoneInfo UTC).
        return dt, key
    if fallback_tz is None:
        offset = forwarded_at.utcoffset() if forwarded_at is not None else None
        if offset is not None:
            return dt.astimezone(datetime.timezone(offset)), None
        return dt.astimezone(fallback_zone), "UTC"
    return dt.astimezone(fallback_zone), fallback_tz


def _visit_on(
    prop: Any, zone: ZoneInfo, event_zone: datetime.tzinfo | None
) -> datetime.date | None:
    """The date RECURRENCE-ID names, in the zone of the event's own date; None if unreadable."""
    try:
        named = prop.dt
        if isinstance(named, datetime.datetime):
            named = _with_zone(named, prop.params.get("TZID"), zone)
            return (named if named.tzinfo is None else named.astimezone(event_zone or zone)).date()
        return named if isinstance(named, datetime.date) else None
    except Exception:  # noqa: BLE001 - hostile value; the event itself still counts
        return None


def parse_ics(
    data: bytes,
    default_tz: str | None,
    *,
    part_id: str,
    forwarded_at: datetime.datetime | None = None,
) -> list[Proposal]:
    zone = _zone(default_tz)
    if zone is None:
        if default_tz is not None:
            default_tz = "UTC"
        zone = ZoneInfo("UTC")
    try:
        components = _CalendarParser(
            data, icalendar.ComponentFactory(), icalendar.Calendar.types_factory
        ).parse()
        if len(components) != 1:
            return []
        calendar = components[0]
        method = str(calendar.get("METHOD", "") or "").strip().upper()
        events = calendar.walk("VEVENT")
    except Exception:  # noqa: BLE001 - hostile calendar: no proposals, no content logged
        return []
    proposals: list[Proposal] = []
    # Bound the events considered, including missing/malformed starts, not just the output.
    for index, event in enumerate(islice(events, MAX_PROPOSALS)):
        try:
            start_prop = event.get("DTSTART")
            if start_prop is None:
                continue
            start = start_prop.dt
            time: str | None = None
            end_time: str | None = None
            tz: str | None = None
            event_zone: datetime.tzinfo | None = None
            if isinstance(start, datetime.datetime):
                start = _with_zone(start, start_prop.params.get("TZID"), zone)
                local, tz = _localise(
                    start, default_tz, zone, forwarded_at, start_prop.params.get("TZID")
                )
                day = local.date()
                time = local.strftime("%H:%M")
                event_zone = _zone(tz) or local.tzinfo
                end_prop = event.get("DTEND")
                if end_prop is not None:
                    end = end_prop.dt
                    if isinstance(end, datetime.datetime):
                        end = _with_zone(end, end_prop.params.get("TZID"), zone)
                        # The proposal carries one zone; compare/format its end in that zone too.
                        end_local = (
                            end if end.tzinfo is None else end.astimezone(event_zone or zone)
                        )
                        if end_local.date() == day:
                            end_time = end_local.strftime("%H:%M")
            elif isinstance(start, datetime.date):
                day = start
            else:
                continue
            visit_prop = event.get("RECURRENCE-ID")
            visit_on = _visit_on(visit_prop, zone, event_zone)
            status = str(event.get("STATUS", "") or "").strip().upper()
            kind: Literal["new", "cancel", "cancel_series"] = "new"
            if method == "CANCEL" or status == "CANCELLED":
                # RECURRENCE-ID names one visit; the rule without it, the whole series.
                series = "RRULE" in event and visit_prop is None
                kind = "cancel_series" if series else "cancel"
            uid = str(event.get("UID", "") or "").strip()
            organizer = event.get("ORGANIZER")
            params = getattr(organizer, "params", None)
            proposals.append(
                Proposal(
                    proposal_id=f"ics:{part_id}:{index}",
                    kind=kind,
                    date=day,
                    time=time,
                    end_time=end_time,
                    tz=tz,
                    title=_clip(event.get("SUMMARY")),
                    clinician=_clip(params.get("CN")) if params is not None else None,
                    location=_clip(event.get("LOCATION")),
                    confidence=1.0,
                    source="ics",
                    uid_hash=hashlib.sha256(uid.encode()).hexdigest() if uid else None,
                    visit_on=visit_on,
                )
            )
        except Exception:  # noqa: BLE001, S112 - hostile event; no content in logs
            continue
    return proposals


_PROPOSAL_KEYS = {
    "proposal_id",
    "kind",
    "date",
    "time",
    "end_time",
    "tz",
    "title",
    "clinician",
    "location",
    "uid_hash",
    "visit_on",
}


def proposals_to_json(proposals: list[Proposal]) -> list[dict[str, Any]]:
    """The sandbox child's frame for ``parse_ics`` output."""
    return [
        {
            "proposal_id": p.proposal_id,
            "kind": p.kind,
            "date": p.date.isoformat(),
            "time": p.time,
            "end_time": p.end_time,
            "tz": p.tz,
            "title": p.title,
            "clinician": p.clinician,
            "location": p.location,
            "uid_hash": p.uid_hash,
            "visit_on": p.visit_on.isoformat() if p.visit_on else None,
        }
        for p in proposals
    ]


def proposals_from_json(frame: object, part_id: str) -> list[Proposal]:
    """Re-validate the child's frame; anything unexpected raises ValueError."""
    if not isinstance(frame, list) or len(frame) > MAX_PROPOSALS:
        raise ValueError
    out: list[Proposal] = []
    for item in frame:
        if not isinstance(item, dict) or set(item) != _PROPOSAL_KEYS:
            raise ValueError
        index = item["proposal_id"]
        prefix = f"ics:{part_id}:"
        if not isinstance(index, str) or not index.startswith(prefix):
            raise ValueError
        number = index[len(prefix) :]
        if not re.fullmatch(r"(?:0|[1-9][0-9]*)", number) or int(number) >= MAX_PROPOSALS:
            raise ValueError
        if item["kind"] not in ("new", "cancel", "cancel_series"):
            raise ValueError
        for key in ("time", "end_time"):
            if item[key] is not None and not (
                isinstance(item[key], str)
                and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", item[key])
            ):
                raise ValueError
        for key in ("title", "clinician", "location"):
            value = item[key]
            if value is not None and (not isinstance(value, str) or len(value) > _TEXT_MAX):
                raise ValueError
        tz = item["tz"]
        if tz is not None and (not isinstance(tz, str) or _zone(tz) is None):
            raise ValueError
        uid_hash = item["uid_hash"]
        if uid_hash is not None and not (
            isinstance(uid_hash, str) and re.fullmatch(r"[0-9a-f]{64}", uid_hash)
        ):
            raise ValueError
        visit_on = item["visit_on"]
        if not isinstance(item["date"], str) or not isinstance(visit_on, str | None):
            raise ValueError
        out.append(
            Proposal(
                proposal_id=index,
                kind=item["kind"],
                date=datetime.date.fromisoformat(item["date"]),
                time=item["time"],
                end_time=item["end_time"],
                tz=tz,
                title=item["title"],
                clinician=item["clinician"],
                location=item["location"],
                confidence=1.0,
                source="ics",
                uid_hash=uid_hash,
                visit_on=None if visit_on is None else datetime.date.fromisoformat(visit_on),
            )
        )
    return out
