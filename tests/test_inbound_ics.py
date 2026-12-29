# tests/test_inbound_ics.py
"""Email in: .ics invites become appointment proposals."""

from __future__ import annotations

import datetime
import hashlib
import json
import socket
import subprocess
import sys
import urllib.request

import pytest
from icalendar.timezone import tzp

from app.services.inbound_mail.constants import MAX_PROPOSALS
from app.services.inbound_mail.ics import parse_ics, proposals_from_json, proposals_to_json


def _cal(*events: str, method: str = "REQUEST") -> bytes:
    body = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//EN",
            f"METHOD:{method}",
            *events,
            "END:VCALENDAR",
            "",
        ]
    )
    return body.encode()


def _event(*lines: str, uid: str = "appt-1@clinic.example") -> str:
    return "\r\n".join(
        ["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260929T100000Z", *lines, "END:VEVENT"]
    )


def test_utc_start_is_shown_in_the_account_zone() -> None:
    """23:30Z on 14 Oct is 01:30 on 15 Oct in Berlin (CEST)."""
    [p] = parse_ics(
        _cal(_event("DTSTART:20261014T233000Z", "SUMMARY:Scan")), "Europe/Berlin", part_id="2"
    )
    assert (p.date, p.time, p.tz) == (datetime.date(2026, 10, 15), "01:30", "Europe/Berlin")
    assert p.proposal_id == "ics:2:0" and p.source == "ics" and p.confidence == 1.0


def test_tzid_start_keeps_its_zone() -> None:
    """Times are read in the event's own zone."""
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART;TZID=America/New_York:20261014T093000",
                "DTEND;TZID=America/New_York:20261014T100000",
            )
        ),
        "Europe/London",
        part_id="3",
    )
    assert (p.date, p.time, p.end_time, p.tz) == (
        datetime.date(2026, 10, 14),
        "09:30",
        "10:00",
        "America/New_York",
    )


def test_all_day_event_has_no_time() -> None:
    """Times are read in the event's own zone."""
    [p] = parse_ics(_cal(_event("DTSTART;VALUE=DATE:20261020")), "Europe/London", part_id="2")
    assert (p.date, p.time, p.end_time, p.tz) == (datetime.date(2026, 10, 20), None, None, None)


def test_floating_time_uses_the_account_zone() -> None:
    [p] = parse_ics(_cal(_event("DTSTART:20261014T093000")), "Europe/Paris", part_id="2")
    assert (p.time, p.tz) == ("09:30", "Europe/Paris")


def test_end_on_another_day_has_no_end_time() -> None:
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART;TZID=Europe/London:20261014T233000",
                "DTEND;TZID=Europe/London:20261015T003000",
            )
        ),
        "Europe/London",
        part_id="2",
    )
    assert p.end_time is None


def test_cancel_method_and_cancelled_status() -> None:
    [a] = parse_ics(_cal(_event("DTSTART:20261014T093000Z"), method="CANCEL"), "UTC", part_id="2")
    [b] = parse_ics(
        _cal(_event("DTSTART:20261014T093000Z", "STATUS:CANCELLED")), "UTC", part_id="2"
    )
    [c] = parse_ics(_cal(_event("DTSTART:20261014T093000Z")), "UTC", part_id="2")
    assert (a.kind, b.kind, c.kind) == ("cancel", "cancel", "new")


@pytest.mark.parametrize(
    ("lines", "method", "kind"),
    [
        (("RRULE:FREQ=WEEKLY",), "CANCEL", "cancel_series"),
        (("RRULE:FREQ=WEEKLY", "STATUS:CANCELLED"), "REQUEST", "cancel_series"),
        (("RECURRENCE-ID:20261014T093000Z",), "CANCEL", "cancel"),
        (("RRULE:FREQ=WEEKLY", "RECURRENCE-ID:20261014T093000Z"), "CANCEL", "cancel"),
        (("RRULE:FREQ=WEEKLY",), "REQUEST", "new"),
    ],
)
def test_a_rule_without_one_visit_named_cancels_the_series(lines, method, kind) -> None:
    cal = _cal(_event("DTSTART:20261014T093000Z", *lines), method=method)
    [proposal] = parse_ics(cal, "UTC", part_id="2")
    assert proposal.kind == kind
    assert proposals_from_json(proposals_to_json([proposal]), "2") == [proposal]


@pytest.mark.parametrize(
    "line",
    [
        "RECURRENCE-ID:20261013T233000Z",
        "RECURRENCE-ID;TZID=Europe/London:20261014T093000",
        "RECURRENCE-ID;VALUE=DATE:20261014",
    ],
)
def test_the_visit_an_invite_names_is_kept(line) -> None:
    [proposal] = parse_ics(
        _cal(_event("DTSTART:20261016T093000Z", line)), "Europe/London", part_id="2"
    )
    assert (str(proposal.date), str(proposal.visit_on)) == ("2026-10-16", "2026-10-14")
    assert proposals_from_json(proposals_to_json([proposal]), "2") == [proposal]


def test_the_visit_named_in_utc_is_dated_where_the_event_is() -> None:
    event = _event(
        "DTSTART;TZID=America/New_York:20261014T200000", "RECURRENCE-ID:20261015T000000Z"
    )
    [proposal] = parse_ics(_cal(event), "Europe/London", part_id="2")
    assert proposal.visit_on == proposal.date
    # No account zone: both follow the offset of the forwarded email.
    in_utc = _event("DTSTART:20261015T000000Z", "RECURRENCE-ID:20261015T000000Z")
    sent = datetime.datetime.fromisoformat("2026-10-01T09:00:00-05:00")
    [proposal] = parse_ics(_cal(in_utc), None, part_id="2", forwarded_at=sent)
    assert (str(proposal.date), str(proposal.visit_on)) == ("2026-10-14", "2026-10-14")


@pytest.mark.parametrize("value", ["P1D", "garbage", ""])
def test_an_unreadable_visit_does_not_lose_the_event(value) -> None:
    cal = _cal(_event("DTSTART:20261014T093000Z", f"RECURRENCE-ID:{value}"))
    [proposal] = parse_ics(cal, "UTC", part_id="2")
    assert (str(proposal.date), proposal.visit_on) == ("2026-10-14", None)
    assert proposals_from_json(proposals_to_json([proposal]), "2") == [proposal]


def test_title_location_clinician_and_uid_hash() -> None:
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART:20261014T093000Z",
                "SUMMARY:Asthma review",
                "LOCATION:Clinic B",
                "ORGANIZER;CN=Dr Patel:mailto:bookings@clinic.example",
            )
        ),
        "UTC",
        part_id="2",
    )
    assert (p.title, p.location, p.clinician) == ("Asthma review", "Clinic B", "Dr Patel")
    assert p.uid_hash == hashlib.sha256(b"appt-1@clinic.example").hexdigest()


def test_long_strings_are_capped() -> None:
    [p] = parse_ics(
        _cal(_event("DTSTART:20261014T093000Z", "SUMMARY:" + "x" * 500)), "UTC", part_id="2"
    )
    assert p.title is not None and len(p.title) == 200


def test_garbage_and_events_without_a_start_yield_nothing() -> None:
    assert parse_ics(b"not a calendar", "UTC", part_id="2") == []
    assert parse_ics(_cal(_event("SUMMARY:No start")), "UTC", part_id="2") == []


def test_at_most_max_proposals() -> None:
    events = [_event(f"DTSTART:202610{d:02d}T093000Z", uid=f"u{d}") for d in range(1, 13)]
    proposals = parse_ics(_cal(*events), "UTC", part_id="2")
    assert len(proposals) == 10
    assert proposals[-1].proposal_id == "ics:2:9"


def test_unknown_default_zone_falls_back_to_utc() -> None:
    [p] = parse_ics(_cal(_event("DTSTART:20261014T233000Z")), "Mars/Olympus", part_id="2")
    assert (p.date, p.time, p.tz) == (datetime.date(2026, 10, 14), "23:30", "UTC")


@pytest.mark.parametrize(
    "lines",
    [
        ("DTSTART:not-a-date",),
        ("DTSTART:20261014T093000Z", "DTSTART:20261014T100000Z"),
        ("DTSTART:20261014T093000Z", "DTEND:not-a-date"),
        ("DTSTART:20261014T093000Z", "DTEND:20261014T100000Z", "DTEND:20261014T110000Z"),
        ("DTSTART:99991231T233000Z",),
    ],
    ids=["invalid-start", "duplicate-start", "invalid-end", "duplicate-end", "zone-overflow"],
)
def test_malformed_event_keeps_other_parsed_proposals(lines: tuple[str, ...]) -> None:
    proposals = parse_ics(
        _cal(
            _event("DTSTART:20261014T093000Z", uid="good-1"),
            _event(*lines, uid="bad"),
            _event("DTSTART:20261015T093000Z", uid="good-2"),
        ),
        "Europe/Berlin",
        part_id="2.1",
    )
    assert [p.proposal_id for p in proposals] == ["ics:2.1:0", "ics:2.1:2"]
    assert [p.date for p in proposals] == [datetime.date(2026, 10, 14), datetime.date(2026, 10, 15)]


def test_max_proposals_caps_events_considered_even_when_they_have_no_start() -> None:
    skipped = [_event("SUMMARY:No start", uid=f"skip-{n}") for n in range(MAX_PROPOSALS)]
    assert parse_ics(_cal(*skipped, _event("DTSTART:20261014T093000Z")), "UTC", part_id="2") == []


def test_end_in_a_different_zone_is_shown_in_the_start_zone() -> None:
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART;TZID=America/New_York:20261014T093000",
                "DTEND;TZID=Europe/London:20261014T150000",
            )
        ),
        "UTC",
        part_id="2",
    )
    assert (p.time, p.end_time, p.tz) == ("09:30", "10:00", "America/New_York")


def test_end_day_is_compared_in_the_start_zone() -> None:
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART;TZID=America/New_York:20261014T200000",
                "DTEND;TZID=Europe/London:20261015T020000",
            )
        ),
        "UTC",
        part_id="2",
    )
    assert (p.date, p.end_time) == (datetime.date(2026, 10, 14), "21:00")


def test_calendar_references_are_never_fetched(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden_fetch(*args: object, **kwargs: object) -> None:
        pytest.fail("Calendar references must not cause network access")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden_fetch)
    monkeypatch.setattr(socket.socket, "connect", forbidden_fetch)
    monkeypatch.setattr(socket.socket, "sendto", forbidden_fetch)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden_fetch)
    timezone = "\r\n".join(
        [
            "BEGIN:VTIMEZONE",
            "TZID:Clinic-Custom",
            "TZURL:https://calendar.invalid/zone",
            "BEGIN:STANDARD",
            "DTSTART:19700101T000000",
            "TZOFFSETFROM:+0200",
            "TZOFFSETTO:+0200",
            "END:STANDARD",
            "END:VTIMEZONE",
        ]
    )
    [p] = parse_ics(
        _cal(
            timezone,
            _event(
                "DTSTART;TZID=Clinic-Custom:20261014T093000",
                "URL:https://calendar.invalid/event",
                "ATTACH:https://calendar.invalid/attachment",
                "ORGANIZER:mailto:clinic@example.invalid",
                "RRULE:FREQ=DAILY",
                "BEGIN:VALARM",
                "ACTION:EMAIL",
                "TRIGGER:-PT10M",
                "ATTENDEE:mailto:recipient@example.invalid",
                "END:VALARM",
            ),
        ),
        "UTC",
        part_id="2",
    )
    assert (p.date, p.time, p.tz) == (datetime.date(2026, 10, 14), "09:30", "UTC")


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\x00garbage",
        b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:20261014T093000Z",
        b"BEGIN:VCALENDAR\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
    ],
    ids=["empty", "binary", "truncated", "mismatched-components"],
)
def test_malformed_calendar_returns_no_proposals(data: bytes) -> None:
    assert parse_ics(data, "UTC", part_id="2") == []


def test_location_and_clinician_are_also_capped() -> None:
    [p] = parse_ics(
        _cal(
            _event(
                "DTSTART:20261014T093000Z",
                "LOCATION:" + "x" * 500,
                "ORGANIZER;CN=" + "y" * 500 + ":mailto:clinic@example.invalid",
            )
        ),
        "UTC",
        part_id="2",
    )
    assert p.location == "x" * 200
    assert p.clinician == "y" * 200


def test_absent_optional_fields_and_uid_remain_none() -> None:
    event = "BEGIN:VEVENT\r\nDTSTART:20261014T093000Z\r\nEND:VEVENT"
    [p] = parse_ics(_cal(event, method="PUBLISH"), "UTC", part_id="2")
    assert (p.title, p.location, p.clinician, p.uid_hash, p.match_event_id) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert p.kind == "new"


def _embedded_zone(tzid: str, offset: str, *, recurring: bool = False) -> str:
    standard = [
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        f"TZOFFSETFROM:{offset}",
        f"TZOFFSETTO:{offset}",
    ]
    if recurring:
        standard.append("RRULE:FREQ=SECONDLY")
    standard.append("END:STANDARD")
    daylight = (
        [
            "BEGIN:DAYLIGHT",
            "DTSTART:19700101T000001",
            "TZOFFSETFROM:+0200",
            "TZOFFSETTO:+0300",
            "RRULE:FREQ=SECONDLY",
            "END:DAYLIGHT",
        ]
        if recurring
        else []
    )
    return "\r\n".join(["BEGIN:VTIMEZONE", f"TZID:{tzid}", *standard, *daylight, "END:VTIMEZONE"])


def test_hostile_timezone_recurrence_completes_in_the_fallback_zone() -> None:
    data = _cal(
        _embedded_zone("R23-Recurring", "+0200", recurring=True),
        _event("DTSTART;TZID=R23-Recurring:20261014T093000"),
    )
    # A process deadline contains the unfixed dateutil exhaustion without hanging pytest.
    script = """
import json
import sys
from app.services.inbound_mail.ics import parse_ics
proposals = parse_ics(sys.stdin.buffer.read(), "Europe/Paris", part_id="2")
print(json.dumps([(p.time, p.tz) for p in proposals]))
"""
    try:
        completed = subprocess.run(  # noqa: S603 - fixed interpreter/script; fixture bytes use stdin
            [sys.executable, "-c", script],
            input=data,
            capture_output=True,
            timeout=3,
            check=True,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("Embedded timezone recurrence exceeded the three-second parse deadline")
    assert json.loads(completed.stdout) == [["09:30", "Europe/Paris"]]
    assert completed.stderr == b""


def test_custom_timezone_definitions_do_not_leak_between_calendars() -> None:
    before = dict(tzp._TZP__tz_cache)  # noqa: SLF001 - dependency cache is the security boundary
    proposals = []
    for offset in ("+0200", "+0300"):
        [p] = parse_ics(
            _cal(
                _embedded_zone("R23-Sequential", offset),
                _event("DTSTART;TZID=R23-Sequential:20261014T093000"),
            ),
            "Europe/Paris",
            part_id="2",
        )
        proposals.append(p)
    assert [(p.time, p.tz) for p in proposals] == [
        ("09:30", "Europe/Paris"),
        ("09:30", "Europe/Paris"),
    ]
    assert tzp._TZP__tz_cache == before  # noqa: SLF001


def test_path_like_timezone_never_warns_or_prints_content(
    capsys: pytest.CaptureFixture[str], recwarn: pytest.WarningsRecorder
) -> None:
    [p] = parse_ics(
        _cal(_event("DTSTART;TZID=/fake-patient-information/Europe/Berlin:20261014T093000")),
        "UTC",
        part_id="2",
    )
    captured = capsys.readouterr()
    assert len(recwarn) == 0
    assert captured.out == captured.err == ""
    assert (p.time, p.tz) == ("09:30", "UTC")


def test_windows_timezone_resolves_to_iana_without_writing_the_dependency_cache() -> None:
    before = dict(tzp._TZP__tz_cache)  # noqa: SLF001
    [p] = parse_ics(
        _cal(
            _event(
                'DTSTART;TZID="W. Europe Standard Time":20261014T093000',
                'DTEND;TZID="W. Europe Standard Time":20261014T100000',
            )
        ),
        "UTC",
        part_id="2",
    )
    assert (p.time, p.end_time, p.tz) == ("09:30", "10:00", "Europe/Berlin")
    assert tzp._TZP__tz_cache == before  # noqa: SLF001


# --- Invites are parsed off the event loop, in the bounded child ---------------


def _invite() -> bytes:
    return _cal(
        _event(
            "DTSTART;TZID=Europe/London:20261014T093000",
            "DTEND;TZID=Europe/London:20261014T100000",
            "SUMMARY:Asthma review",
            "LOCATION:Clinic",
            "ORGANIZER;CN=Dr Lee:mailto:lee@clinic.example",
        ),
        _event("DTSTART;VALUE=DATE:20261020", "STATUS:CANCELLED", uid="appt-2@clinic.example"),
    )


@pytest.mark.asyncio
async def test_sandboxed_ics_matches_the_in_process_parse(monkeypatch) -> None:
    from app.config import get_settings
    from app.services.inbound_mail import split_sandbox

    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    children = []
    real_child = split_sandbox._run_child

    def spy(request, **kwargs):
        children.append(request.split(b"\n", 1)[0])
        return real_child(request, **kwargs)

    monkeypatch.setattr(split_sandbox, "_run_child", spy)
    forwarded = datetime.datetime(2026, 10, 1, 9, 0, tzinfo=datetime.UTC)
    got = await split_sandbox.parse_ics_isolated(
        _invite(), "Europe/Berlin", part_id="2", forwarded_at=forwarded
    )
    assert got == parse_ics(_invite(), "Europe/Berlin", part_id="2", forwarded_at=forwarded)
    assert [p.kind for p in got] == ["new", "cancel"]
    assert len(children) == 1 and json.loads(children[0])["ics"]["part_id"] == "2"


@pytest.mark.asyncio
async def test_oversized_invite_is_never_parsed(monkeypatch) -> None:
    from app.services.inbound_mail import split_sandbox
    from app.services.inbound_mail.constants import ICS_MAX_BYTES

    def never(*args, **kwargs):
        raise AssertionError("an oversized invite must not reach any parser")

    monkeypatch.setattr(split_sandbox, "_run_child", never)
    padding = "X-PAD:" + "a" * 70
    big = _cal(_event("DTSTART:20261014T093000Z", *([padding] * (ICS_MAX_BYTES // 70))))
    assert len(big) > ICS_MAX_BYTES
    assert await split_sandbox.parse_ics_isolated(big, None, part_id="2") == []


@pytest.mark.asyncio
async def test_no_ics_parse_while_parsing_is_off(monkeypatch) -> None:
    """DM_PARSER_SANDBOX=false disables parsing: no invite is read in-process instead."""
    from app.config import get_settings
    from app.services.inbound_mail import split_sandbox

    monkeypatch.setattr(get_settings(), "parser_sandbox", False)

    def forbidden(*_a, **_kw):
        raise AssertionError("no invite may be parsed while parsing is off")

    monkeypatch.setattr(split_sandbox, "_ics_in_child", forbidden)
    assert await split_sandbox.parse_ics_isolated(_invite(), None, part_id="3") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        {"ok": False, "error": "SECRET-SUBJECT"},
        {"ok": True, "proposals": "x"},
        {"ok": True, "proposals": [{"proposal_id": "ics:9:0"}]},
        {
            "ok": True,
            "proposals": [
                {
                    "proposal_id": "ics:2:0",
                    "kind": "reschedule",
                    "date": "2026-10-14",
                    "time": None,
                    "end_time": None,
                    "tz": None,
                    "title": None,
                    "clinician": None,
                    "location": None,
                    "uid_hash": None,
                    "visit_on": None,
                }
            ],
        },
    ],
)
async def test_child_failures_and_bad_frames_yield_no_proposals(monkeypatch, caplog, frame):
    from app.config import get_settings
    from app.services.inbound_mail import split_sandbox

    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    out = subprocess.CompletedProcess([], 0, json.dumps(frame).encode(), b"")
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: out)
    assert await split_sandbox.parse_ics_isolated(_invite(), None, part_id="2") == []
    assert "SECRET-SUBJECT" not in caplog.text


@pytest.mark.asyncio
async def test_child_timeout_yields_no_proposals(monkeypatch) -> None:
    from app.config import get_settings
    from app.services.inbound_mail import split_sandbox

    monkeypatch.setattr(get_settings(), "parser_sandbox", True)

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="mail_split_worker", timeout=1)

    monkeypatch.setattr(split_sandbox, "_run_child", slow)
    assert await split_sandbox.parse_ics_isolated(_invite(), None, part_id="2") == []


def test_the_ics_child_imports_nothing_privileged() -> None:
    code = (
        "import json, sys\n"
        "import app.services.inbound_mail.ics\n"
        "bad = sorted(m for m in sys.modules if m.startswith("
        "('app.config', 'app.db', 'app.security', 'app.models')))\n"
        "print(json.dumps(bad))\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == []
