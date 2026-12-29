# tests/test_inbound_appointments.py

"""Free-text appointment proposals for Email in.

validate_items is the server's re-validation of whatever the AI sidecar returned — the part
that keeps a hallucinated date or a 25:99 time from ever reaching the user as a proposal.
match_events links a reschedule/cancellation (or a re-sent .ics invite) to the event it is
about, so the Inbox can offer "Update this event".
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import uuid
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.inbound_mail import appointments
from app.services.inbound_mail.appointments import (
    DEFAULT_CONFIDENCE,
    extract_free_text,
    match_events,
    validate_items,
)
from app.services.inbound_mail.constants import MATCH_WINDOW_DAYS, MAX_PROPOSALS
from app.services.inbound_mail.types import Proposal
from tests.test_inbound_foundation import auth_header as _auth
from tests.test_inbound_foundation import register

REF = dt.date(2026, 9, 30)
TZ = "Europe/London"


def _item(**kw) -> dict:
    base = {
        "kind": "new",
        "date": "2026-10-14",
        "time": "10:40",
        "end_time": "11:10",
        "title": "Cardiology appointment",
        "clinician": "Dr Patel",
        "location": "Outpatients B",
        "confidence": 0.9,
    }
    base.update(kw)
    return base


# --- validate_items ------------------------------------------------------------------------


def test_a_good_item_becomes_a_text_proposal():
    [p] = validate_items([_item()], REF, TZ)
    assert p == Proposal(
        proposal_id="txt:0",
        kind="new",
        date=dt.date(2026, 10, 14),
        time="10:40",
        end_time="11:10",
        tz=TZ,
        title="Cardiology appointment",
        clinician="Dr Patel",
        location="Outpatients B",
        confidence=0.9,
        source="text",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "update"},
        {"kind": None},
        {"kind": ["new"]},
        {"date": "2026-02-30"},
        {"date": "next tuesday"},
        {"date": None},
        {"date": "2026-10-14junk"},
        {"date": "2026-10-14T10:40:00"},
        {"date": "20261014"},
        {"date": "2026-W42-3"},
        {"date": "2025-09-29"},  # one day before the 1-year floor
        {"date": "2028-10-01"},  # one day after the 2-year ceiling
        {"time": "25:00"},
        {"time": "10:61"},
        {"time": "10.40"},
        {"time": 1040},
        {"time": "10:40junk"},
        {"time": "١٠:٤٠"},
    ],
)
def test_invalid_items_are_dropped(bad):
    assert validate_items([_item(**bad)], REF, TZ) == []


def test_window_edges_are_inclusive():
    kept = validate_items([_item(date="2025-09-30"), _item(date="2028-09-30")], REF, TZ)
    assert [p.date for p in kept] == [dt.date(2025, 9, 30), dt.date(2028, 9, 30)]


def test_a_leap_day_reference_does_not_crash():
    kept = validate_items([_item(date="2025-02-28")], dt.date(2024, 2, 29), TZ)
    assert [p.date for p in kept] == [dt.date(2025, 2, 28)]


def test_times_are_normalised_and_optional():
    [a, b] = validate_items(
        [_item(time="9:05", end_time=None), _item(date="2026-10-15", time=None)], REF, TZ
    )
    assert (a.time, a.end_time) == ("09:05", None)
    assert (b.time, b.end_time) == (None, None)  # no start time → no end time either


@pytest.mark.parametrize("end", ["10:40", "09:00", "31:00", "soon"])
def test_a_bad_end_time_is_dropped_but_the_proposal_kept(end):
    [p] = validate_items([_item(end_time=end)], REF, TZ)
    assert p.end_time is None


def test_strings_are_collapsed_capped_and_blank_is_none():
    [p] = validate_items(
        [_item(title="  Heart\n\n  clinic  ", clinician="   ", location="x" * 500)], REF, TZ
    )
    assert p.title == "Heart clinic"
    assert p.clinician is None
    assert p.location == "x" * 200


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (1.7, 1.0),
        (-3, 0.0),
        ("0.25", 0.25),
        (None, DEFAULT_CONFIDENCE),
        ("high", DEFAULT_CONFIDENCE),
        (float("nan"), DEFAULT_CONFIDENCE),
        (float("inf"), 1.0),
        (float("-inf"), 0.0),
        (10**400, 1.0),
        (-(10**400), 0.0),
        ({}, DEFAULT_CONFIDENCE),
    ],
)
def test_confidence_is_clamped(raw, want):
    [p] = validate_items([_item(confidence=raw)], REF, TZ)
    assert p.confidence == want


def test_duplicates_collapse_and_ids_follow_kept_order():
    kept = validate_items(
        [_item(), "junk", _item(), _item(kind="cancel"), _item(time="12:00")], REF, TZ
    )
    assert [(p.proposal_id, p.kind, p.time) for p in kept] == [
        ("txt:0", "new", "10:40"),
        ("txt:1", "cancel", "10:40"),
        ("txt:2", "new", "12:00"),
    ]


def test_at_most_max_proposals():
    items = [_item(date=(REF + dt.timedelta(days=i + 1)).isoformat()) for i in range(40)]
    assert len(validate_items(items, REF, TZ)) == MAX_PROPOSALS


def test_non_strings_are_not_coerced_into_content():
    [p] = validate_items([_item(title=42, clinician=[], location={})], REF, TZ)
    assert (p.title, p.clinician, p.location) == (None, None, None)


@pytest.mark.parametrize("field", ["title", "clinician", "location"])
def test_invalid_unicode_content_is_cleared_before_serialising(field):
    from app.schemas.inbound_mail import InboxProposalOut

    [p] = validate_items([_item(**{field: "broken\ud800"})], REF, TZ)
    assert getattr(p, field) is None
    # The downstream summary must remain JSON-serialisable even if the AI supplied bad Unicode.
    InboxProposalOut(**vars(p)).model_dump_json().encode("utf-8")


def test_duplicate_times_are_compared_after_normalisation():
    kept = validate_items([_item(time="9:05"), _item(time="09:05")], REF, TZ)
    assert len(kept) == 1


def test_missing_optional_fields_and_confidence_have_defaults():
    [p] = validate_items([{"kind": "new", "date": "2026-10-14"}], REF, TZ)
    assert (p.time, p.end_time, p.title, p.clinician, p.location) == (None,) * 5
    assert p.confidence == DEFAULT_CONFIDENCE


def test_leap_day_window_edges_are_inclusive():
    kept = validate_items(
        [_item(date="2023-02-28"), _item(date="2026-02-28")], dt.date(2024, 2, 29), TZ
    )
    assert [p.date for p in kept] == [dt.date(2023, 2, 28), dt.date(2026, 2, 28)]


@pytest.mark.parametrize("reference", [dt.date.min, dt.date.max])
def test_empty_items_with_hostile_reference_dates_do_not_raise(reference):
    assert validate_items([], reference, TZ) == []


@pytest.mark.parametrize(
    ("reference", "kept", "dropped"),
    [
        (dt.date.min, ["0001-01-01", "0003-01-01"], ["0000-12-31", "0003-01-02"]),
        (dt.date.max, ["9998-12-31", "9999-12-31"], ["9998-12-30", "10000-01-01"]),
    ],
)
def test_hostile_reference_windows_clamp_and_drop_out_of_range_items(reference, kept, dropped):
    proposals = validate_items([_item(date=day) for day in kept + dropped], reference, TZ)
    assert [p.date.isoformat() for p in proposals] == kept


# --- extract_free_text ---------------------------------------------------------------------


def _fake_http(
    payload, calls: list, *, fail: bool = False, failure_stage: str = "post"
) -> SimpleNamespace:
    class _Resp:
        def raise_for_status(self) -> None:
            if fail and failure_stage == "status":
                raise RuntimeError("synthetic-content-marker")
            return None

        def json(self):
            if fail and failure_stage == "json":
                raise ValueError("synthetic-content-marker")
            return payload

    class _Client:
        def __init__(self, *args, **kwargs) -> None:
            calls.append({"init": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, **kwargs):
            calls.append({"url": url, "json": json})
            if fail and failure_stage == "post":
                raise RuntimeError("synthetic-content-marker")
            return _Resp()

    return SimpleNamespace(AsyncClient=_Client)


def _fake_ai(*args, **kwargs):
    """Stands in for ``ai_service_client``: the pinned sidecar client, here a fake."""
    fake = _fake_http(*args, **kwargs)

    async def client(timeout: float):
        return fake.AsyncClient(timeout=timeout)

    return client


def _settings() -> SimpleNamespace:
    return SimpleNamespace(ai_service_url="http://ai.test/", ai_extract_timeout=7.0)


@pytest.mark.asyncio
async def test_extract_is_a_noop_when_the_ai_may_not_read(monkeypatch):
    calls: list = []
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: False)
    monkeypatch.setattr(appointments, "ai_service_client", _fake_ai({}, calls))
    assert await extract_free_text("Appointment on 14 Oct", REF, TZ) == []
    assert calls == []


@pytest.mark.asyncio
async def test_extract_posts_to_the_sidecar_and_validates(monkeypatch):
    calls: list = []
    payload = {"appointments": [_item(), _item(time="99:00")]}
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "get_settings", _settings)
    monkeypatch.setattr(appointments, "ai_service_client", _fake_ai(payload, calls))
    text = "A" * 30_000
    out = await extract_free_text(text, REF, TZ)
    assert [p.proposal_id for p in out] == ["txt:0"]
    assert calls[0] == {"init": {"timeout": 7.0}}
    assert calls[1]["url"] == "http://ai.test/extract-appointments"
    assert calls[1]["json"] == {
        "text": "A" * 24_000,
        "reference_date": "2026-09-30",
        "timezone": TZ,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload", [{"appointments": "none"}, {"items": [_item()]}, {}, ["x"], None]
)
async def test_extract_ignores_a_misshapen_answer(monkeypatch, payload):
    calls: list = []
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "get_settings", _settings)
    monkeypatch.setattr(appointments, "ai_service_client", _fake_ai(payload, calls))
    assert await extract_free_text("Appointment on 14 Oct", REF, TZ) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["post", "status", "json"])
async def test_extract_is_best_effort(monkeypatch, caplog, failure_stage):
    calls: list = []
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "get_settings", _settings)
    monkeypatch.setattr(
        appointments,
        "ai_service_client",
        _fake_ai({}, calls, fail=True, failure_stage=failure_stage),
    )
    with caplog.at_level(logging.DEBUG, logger=appointments.logger.name):
        assert await extract_free_text("Appointment on 14 Oct", REF, TZ) == []
    assert "synthetic-content-marker" not in caplog.text
    records = [r for r in caplog.records if r.name == appointments.logger.name]
    assert records
    assert all(r.exc_info is None and r.stack_info is None for r in records)
    assert ("ValueError" if failure_stage == "json" else "RuntimeError") in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", [dt.date.min, dt.date.max])
async def test_extract_validates_hostile_reference_dates_without_raising(monkeypatch, reference):
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "get_settings", _settings)
    monkeypatch.setattr(
        appointments,
        "ai_service_client",
        _fake_ai({"appointments": [_item(date=reference.isoformat())]}, []),
    )
    [proposal] = await extract_free_text("Appointment", reference, TZ)
    assert proposal.date == reference


@pytest.mark.asyncio
async def test_extract_validation_failure_is_best_effort_and_redacted(monkeypatch, caplog):
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "get_settings", _settings)
    monkeypatch.setattr(
        appointments, "ai_service_client", _fake_ai({"appointments": [_item()]}, [])
    )

    def fail_validation(*args):
        raise ValueError("synthetic-content-marker")

    monkeypatch.setattr(appointments, "validate_items", fail_validation)
    with caplog.at_level(logging.DEBUG, logger=appointments.logger.name):
        assert await extract_free_text("Appointment", REF, TZ) == []
    assert "ValueError" in caplog.text
    assert "synthetic-content-marker" not in caplog.text
    assert all(r.exc_info is None and r.stack_info is None for r in caplog.records)


@pytest.mark.asyncio
async def test_extract_skips_blank_text(monkeypatch):
    calls: list = []
    monkeypatch.setattr(appointments, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(appointments, "ai_service_client", _fake_ai({}, calls))
    assert await extract_free_text("  \n", REF, TZ) == []
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["", "https://external.invalid"])
async def test_real_egress_gate_blocks_unconfigured_or_unapproved_ai(monkeypatch, url):
    from app.services import net_guard

    # Control DNS only; exercise the existing public-address check and second-read gate.
    monkeypatch.setattr(
        net_guard.socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", ("8.8.8.8", 443))]
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_service_url", url)
    monkeypatch.setattr(settings, "ai_external_enabled", False)
    calls: list = []
    monkeypatch.setattr(
        appointments, "ai_service_client", _fake_ai({"appointments": [_item()]}, calls)
    )
    assert await extract_free_text("Appointment", REF, TZ) == []
    assert calls == []


# --- match_events (real DB + real crypto via the API client fixture) -----------------------


async def _ctx(client, email: str):
    ctx = await register(client, email)  # the shared helper
    return ctx["token"], ctx["unit_id"], ctx["self_id"]


async def _event(client, token, fid, member_id, day, title, location=None, time="10:40"):
    resp = await client.post(
        f"/families/{fid}/events",
        json={
            "member_id": member_id,
            "event_type": "appointment",
            "scheduled_for": day,
            "scheduled_time": time,
            "title": title,
            "location": location,
        },
        headers=_auth(token),
    )
    assert resp.status_code in (200, 201), resp.text
    return uuid.UUID(resp.json()["id"])


def _p(
    kind,
    day,
    *,
    title=None,
    location=None,
    clinician=None,
    uid_hash=None,
    visit_on=None,
    pid="txt:0",
) -> Proposal:
    return Proposal(
        proposal_id=pid,
        kind=kind,
        date=dt.date.fromisoformat(day),
        time="10:40",
        end_time=None,
        tz=TZ,
        title=title,
        clinician=clinician,
        location=location,
        confidence=0.9,
        source="text",
        uid_hash=uid_hash,
        visit_on=dt.date.fromisoformat(visit_on) if visit_on else None,
    )


async def _match(fid: str, member_id: str | None, proposals: list[Proposal]) -> list[Proposal]:
    import app.db as _db

    async with _db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="test match"
        ) as cipher:
            return await match_events(
                session,
                cipher,
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(member_id) if member_id else None,
                proposals=proposals,
                today=dt.datetime.now(dt.UTC).date(),
            )


@pytest.mark.asyncio
async def test_an_invite_uid_matches_first_and_turns_new_into_reschedule(client):
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "uid@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Dental check")
    uid_hash = hashlib.sha256(b"invite-123@clinic.example").hexdigest()
    import app.db as _db

    async with _db.SessionLocal() as s:
        ev = await s.get(CalendarEvent, eid)
        ev.external_uid_hash = uid_hash
        await s.commit()
    [new, cancel, stranger] = await _match(
        fid,
        self_id,
        [
            _p("new", "2026-11-02", uid_hash=uid_hash),
            _p("cancel", "2026-11-02", uid_hash=uid_hash),
            _p("new", "2026-10-14", uid_hash="0" * 64),
        ],
    )
    assert (new.kind, new.match_event_id) == ("reschedule", eid)
    assert (cancel.kind, cancel.match_event_id) == ("cancel", eid)
    assert (stranger.kind, stranger.match_event_id) == ("new", None)  # new is never fuzzy-matched


@pytest.mark.asyncio
async def test_a_cancellation_on_the_same_day_matches(client):
    token, fid, self_id = await _ctx(client, "same@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Blood test")
    [p] = await _match(fid, self_id, [_p("cancel", "2026-10-14")])
    assert p.match_event_id == eid  # same date alone scores 2


@pytest.mark.asyncio
async def test_a_cancellation_matches_only_its_own_visit_of_a_series(client):
    token, fid, self_id = await _ctx(client, "series@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Physio session", "Clinic")
    repeating = await client.patch(
        f"/families/{fid}/events/{eid}",
        json={"recurrence_interval": 1, "recurrence_unit": "week"},
        headers=_auth(token),
    )
    assert repeating.status_code == 200, repeating.text
    words = {"title": "Physio session", "location": "Clinic"}
    [same, other, moved] = await _match(
        fid,
        self_id,
        [
            _p("cancel", "2026-10-14", **words),
            _p("cancel", "2026-10-07", **words),
            _p("reschedule", "2026-10-07", **words),
        ],
    )
    assert (same.match_event_id, other.match_event_id) == (eid, None)
    assert moved.match_event_id == eid

    # A UID that names the series never falls back to a look-alike one-off appointment.
    from app.models.schedule import CalendarEvent

    look_alike = await _event(client, token, fid, self_id, "2026-10-20", "Physio session", "Clinic")
    uid_hash = "a" * 64
    import app.db as _db

    async with _db.SessionLocal() as session:
        (await session.get(CalendarEvent, eid)).external_uid_hash = uid_hash
        await session.commit()
    [named, unnamed] = await _match(
        fid,
        self_id,
        [
            _p("cancel", "2026-10-07", uid_hash=uid_hash, **words),
            _p("cancel", "2026-10-07", **words),
        ],
    )
    assert (named.match_event_id, unnamed.match_event_id) == (None, look_alike)

    # The same email again once its visit is cancelled and the next one is months away.
    async with _db.SessionLocal() as session:
        visit = await session.get(CalendarEvent, eid)
        visit.scheduled_for = dt.date(2027, 1, 14)
        await session.commit()
    [again] = await _match(fid, self_id, [_p("cancel", "2026-10-14", uid_hash=uid_hash, **words)])
    assert again.match_event_id is None

    # Two open visits share the UID: the one on the email's date is meant, not the newest.
    newer = await _event(client, token, fid, self_id, "2027-01-07", "Physio session", "Clinic")
    async with _db.SessionLocal() as session:
        first = await session.get(CalendarEvent, eid)
        newest = await session.get(CalendarEvent, newer)
        newest.external_uid_hash = uid_hash
        newest.recurrence_interval, newest.recurrence_unit = 1, first.recurrence_unit
        await session.commit()
    [exact] = await _match(fid, self_id, [_p("cancel", "2027-01-14", uid_hash=uid_hash, **words)])
    assert exact.match_event_id == eid


@pytest.mark.asyncio
async def test_shared_words_match_a_moved_appointment(client):
    token, fid, self_id = await _ctx(client, "words@example.com")
    await _event(client, token, fid, self_id, "2026-10-20", "Physio session", "Leisure centre")
    eid = await _event(
        client, token, fid, self_id, "2026-10-21", "Cardiology review", "Outpatients Block B"
    )
    [p] = await _match(
        fid,
        self_id,
        [_p("reschedule", "2026-11-04", title="Cardiology clinic", location="Outpatients")],
    )
    assert p.match_event_id == eid  # "cardiology" + "outpatients" = 2


@pytest.mark.asyncio
async def test_one_shared_word_on_another_day_is_not_enough(client):
    token, fid, self_id = await _ctx(client, "weak@example.com")
    await _event(client, token, fid, self_id, "2026-10-21", "Cardiology review")
    [p] = await _match(fid, self_id, [_p("cancel", "2026-10-25", title="Cardiology")])
    assert p.match_event_id is None


@pytest.mark.asyncio
async def test_matching_stays_within_the_person_and_the_window(client):
    token, fid, self_id = await _ctx(client, "scope@example.com")
    leo = await client.post(
        f"/families/{fid}/members",
        json={"display_name": "Leo", "relationship_label": "son"},
        headers=_auth(token),
    )
    assert leo.status_code == 201, leo.text
    await _event(client, token, fid, leo.json()["id"], "2026-10-14", "Blood test")
    await _event(client, token, fid, self_id, "2026-07-01", "Blood test")  # 105 days away
    [p] = await _match(fid, self_id, [_p("cancel", "2026-10-14", title="Blood test")])
    assert p.match_event_id is None


@pytest.mark.asyncio
async def test_the_best_match_wins_and_proposals_are_not_mutated(client):
    token, fid, self_id = await _ctx(client, "best@example.com")
    await _event(client, token, fid, self_id, "2026-10-14", "Eye test")
    eid = await _event(
        client, token, fid, self_id, "2026-10-14", "Diabetes review", "Diabetes centre"
    )
    original = _p("cancel", "2026-10-14", title="Diabetes review")
    [p] = await _match(fid, self_id, [original])
    assert p.match_event_id == eid  # 2 (date) + 1 (diabetes) + 1 (review) beats 2
    assert original.match_event_id is None


@pytest.mark.asyncio
async def test_no_member_means_no_fuzzy_match(client):
    token, fid, self_id = await _ctx(client, "nomember@example.com")
    await _event(client, token, fid, self_id, "2026-10-14", "Blood test")
    [p] = await _match(fid, None, [_p("cancel", "2026-10-14")])
    assert p.match_event_id is None


@pytest.mark.asyncio
async def test_uid_matching_is_family_scoped_and_needs_no_decryption(client, monkeypatch):
    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "uid-scope@example.com")
    other_token, other_fid, other_self = await _ctx(client, "uid-other@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Existing invite")
    other = await _event(client, other_token, other_fid, other_self, "2026-10-14", "Other invite")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        event = await session.get(CalendarEvent, other)
        event.external_uid_hash = "b" * 64
        await session.commit()

    def forbidden(*args):
        pytest.fail("UID matching must not decrypt content")

    monkeypatch.setattr(appointments, "decrypt_event", forbidden)
    original = _p("new", "2026-10-14", uid_hash="a" * 64)
    matched, foreign = await _match(
        fid, self_id, [original, _p("new", "2026-10-14", uid_hash="b" * 64)]
    )
    assert (matched.kind, matched.match_event_id) == ("reschedule", eid)
    assert foreign.match_event_id is None
    assert (original.kind, original.match_event_id) == ("new", None)


@pytest.mark.asyncio
async def test_same_family_different_member_uid_does_not_match(client):
    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "uid-person@example.com")
    member = await client.post(
        f"/families/{fid}/members",
        json={"display_name": "Leo", "relationship_label": "son"},
        headers=_auth(token),
    )
    assert member.status_code == 201
    eid = await _event(client, token, fid, member.json()["id"], "2026-10-14", "Existing invite")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        await session.commit()
    original = _p("new", "2026-10-14", uid_hash="a" * 64)
    [proposal] = await _match(fid, self_id, [original])
    assert (proposal.kind, proposal.match_event_id) == ("new", None)
    assert (original.kind, original.match_event_id) == ("new", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-61, -60, 60, 61])
async def test_uid_matching_respects_the_inclusive_window(client, offset):
    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "uid-window@example.com")
    eid = await _event(
        client,
        token,
        fid,
        self_id,
        (REF + dt.timedelta(days=offset)).isoformat(),
        "Existing invite",
    )
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        await session.commit()
    [proposal] = await _match(fid, self_id, [_p("new", REF.isoformat(), uid_hash="a" * 64)])
    assert (proposal.kind, proposal.match_event_id) == (
        ("reschedule", eid) if abs(offset) <= MATCH_WINDOW_DAYS else ("new", None)
    )


@pytest.mark.asyncio
async def test_no_suggested_member_means_no_uid_match(client):
    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "uid-no-person@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Existing invite")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        await session.commit()
    [proposal] = await _match(fid, None, [_p("new", "2026-10-14", uid_hash="a" * 64)])
    assert (proposal.kind, proposal.match_event_id) == ("new", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("day", ["0001-01-01", "9999-12-31"])
async def test_matching_hostile_proposal_dates_clamps_uid_and_fuzzy_windows(client, day):
    import app.db as _db
    from app.models.schedule import CalendarEvent

    token, fid, self_id = await _ctx(client, "date-window@example.com")
    eid = await _event(client, token, fid, self_id, day, "Existing invite")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        await session.commit()
    uid, fuzzy = await _match(fid, self_id, [_p("new", day, uid_hash="a" * 64), _p("cancel", day)])
    assert (uid.kind, uid.match_event_id) == ("reschedule", eid)
    assert (fuzzy.kind, fuzzy.match_event_id) == ("cancel", eid)


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["treatment_cycle_id", "supplement_id"])
async def test_a_course_or_medication_event_is_never_matched(client, link):
    """Filing refuses to change these events, so they are never proposed, by uid or by day."""
    import app.db as _db
    from app.models.schedule import CalendarEvent
    from tests.test_schedule import _enable_treatments_for_family, _supplement_reminder
    from tests.test_treatment import _make

    token, fid, self_id = await _ctx(client, f"linked-{link}@example.com")
    if link == "treatment_cycle_id":
        await _enable_treatments_for_family(fid)
        linked = (await _make(client, token, fid, self_id))["id"]
    else:
        linked, _ = await _supplement_reminder(client, token, fid, self_id)
    day = REF.isoformat()
    eid = await _event(client, token, fid, self_id, day, "Cardiology Outpatients")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        event.external_uid_hash = "a" * 64
        await session.commit()
    proposals = [
        _p("cancel", day, uid_hash="a" * 64),
        _p("cancel", day, title="Cardiology Outpatients"),
    ]
    assert [p.match_event_id for p in await _match(fid, self_id, proposals)] == [eid, eid]
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        setattr(event, link, uuid.UUID(linked))
        await session.commit()
    assert [p.match_event_id for p in await _match(fid, self_id, proposals)] == [None, None]


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-60, 60, -61, 61])
async def test_match_window_is_inclusive(client, offset):
    token, fid, self_id = await _ctx(client, "window@example.com")
    eid = await _event(
        client,
        token,
        fid,
        self_id,
        (REF + dt.timedelta(days=offset)).isoformat(),
        "Cardiology Outpatients",
    )
    [p] = await _match(
        fid, self_id, [_p("cancel", REF.isoformat(), title="Cardiology Outpatients")]
    )
    assert p.match_event_id == (eid if abs(offset) <= MATCH_WINDOW_DAYS else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"), [("event_type", "test"), ("status", "completed"), ("status", "cancelled")]
)
async def test_uid_and_fuzzy_matching_only_consider_scheduled_appointments(client, field, value):
    import app.db as _db
    from app.models.schedule import CalendarEvent, EventStatus, EventType

    token, fid, self_id = await _ctx(client, "candidate@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Blood test")
    async with _db.SessionLocal() as session:
        event = await session.get(CalendarEvent, eid)
        setattr(event, field, EventType(value) if field == "event_type" else EventStatus(value))
        event.external_uid_hash = "a" * 64
        await session.commit()
    fuzzy, uid = await _match(
        fid,
        self_id,
        [
            _p("cancel", "2026-10-14", title="Blood test"),
            _p("new", "2026-10-14", uid_hash="a" * 64),
        ],
    )
    assert (fuzzy.match_event_id, uid.match_event_id, uid.kind) == (None, None, "new")


@pytest.mark.asyncio
async def test_equal_scores_prefer_nearest_date_then_smallest_id(client):
    token, fid, self_id = await _ctx(client, "ties@example.com")
    await _event(client, token, fid, self_id, "2026-10-01", "Heart clinic")
    first = await _event(client, token, fid, self_id, "2026-10-13", "Heart clinic")
    second = await _event(client, token, fid, self_id, "2026-10-15", "Heart clinic")
    [p] = await _match(fid, self_id, [_p("reschedule", "2026-10-14", title="Heart clinic")])
    assert p.match_event_id == min([first, second], key=str)


@pytest.mark.asyncio
async def test_shared_token_bonus_is_capped_at_three(client):
    token, fid, self_id = await _ctx(client, "score-cap@example.com")
    await _event(client, token, fid, self_id, "2026-10-01", "Heart clinic review centre")
    eid = await _event(client, token, fid, self_id, "2026-10-13", "Heart clinic review")
    [p] = await _match(
        fid, self_id, [_p("reschedule", "2026-10-14", title="Heart clinic review centre")]
    )
    assert p.match_event_id == eid


@pytest.mark.asyncio
async def test_clinician_tokens_count_but_short_tokens_do_not(client):
    token, fid, self_id = await _ctx(client, "tokens@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-13", "PATEL-CARDIOLOGY review")
    matched, short = await _match(
        fid,
        self_id,
        [
            _p("cancel", "2026-10-14", clinician="Patel", title="cardiology"),
            _p("cancel", "2026-10-14", title="Dr B"),
        ],
    )
    assert matched.match_event_id == eid
    assert short.match_event_id is None


@pytest.mark.asyncio
async def test_a_private_appointment_is_never_matched(client, monkeypatch):
    """Automated mail processing never decrypts, nor proposes a change to, a private event."""
    from app.models.schedule import CalendarEvent
    from app.services.inbound_mail import appointments as appointments_mod

    token, fid, self_id = await _ctx(client, "private-match@example.com")
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Clinic review")
    uid_hash = hashlib.sha256(b"private-invite@clinic.example").hexdigest()
    import app.db as _db

    async with _db.SessionLocal() as s:
        ev = await s.get(CalendarEvent, eid)
        ev.external_uid_hash = uid_hash
        ev.exclude_from_processing = True
        await s.commit()
    decrypted: list[uuid.UUID] = []
    real = appointments_mod.decrypt_event

    def spy(cipher, event):
        decrypted.append(event.id)
        return real(cipher, event)

    monkeypatch.setattr(appointments_mod, "decrypt_event", spy)
    [by_uid, by_day] = await _match(
        fid,
        self_id,
        [
            _p("cancel", "2026-10-14", uid_hash=uid_hash),
            _p("cancel", "2026-10-14", title="Clinic review"),
        ],
    )
    assert by_uid.match_event_id is None
    assert by_day.match_event_id is None
    assert decrypted == []


async def _series(client, token, fid, eid, uid_hash, *, repeats=True) -> None:
    import app.db as _db
    from app.models.schedule import CalendarEvent

    if repeats:
        repeating = await client.patch(
            f"/families/{fid}/events/{eid}",
            json={"recurrence_interval": 4, "recurrence_unit": "week"},
            headers=_auth(token),
        )
        assert repeating.status_code == 200, repeating.text
    async with _db.SessionLocal() as session:
        (await session.get(CalendarEvent, eid)).external_uid_hash = uid_hash
        await session.commit()


@pytest.mark.asyncio
async def test_a_cancelled_series_matches_its_open_visit_on_any_date(client):
    token, fid, self_id = await _ctx(client, "whole-series@example.com")
    today = dt.datetime.now(dt.UTC).date()
    soon, later, past = (str(today + dt.timedelta(days=n)) for n in (100, 130, -7))
    series, singles, single, gone = (c * 64 for c in "abcd")

    async def add(day, uid_hash, *, repeats=False, title="Physio"):
        eid = await _event(client, token, fid, self_id, day, title, time="09:15")
        await _series(client, token, fid, eid, uid_hash, repeats=repeats)
        return eid

    async def match(day="2024-01-03", uid_hash=None, title=None):
        [found] = await _match(
            fid, self_id, [_p("cancel_series", day, uid_hash=uid_hash, title=title)]
        )
        return found.kind, str(found.date), found.match_event_id

    # The rule starts at the first visit, long ago. A rebooked visit does not end the series.
    await add(soon, series)
    repeating = await add(later, series, repeats=True)
    assert await match(uid_hash=series) == ("cancel_series", later, repeating)
    # Visits added one by one.
    first = await add(soon, singles)
    await add(later, singles)
    assert await match(uid_hash=singles) == ("cancel_series", soon, first)
    only = await add(later, single)
    await add(past, single)
    assert await match(uid_hash=single) == ("cancel", later, only)
    # One that took place, if nobody marked it, is not cancelled afterwards.
    await add(past, gone)
    assert await match(uid_hash=gone) == ("cancel_series", "2024-01-03", None)
    assert await match(past, gone) == ("cancel_series", past, None)
    # Typed in by hand: the visit on the email's date, if a word agrees as well.
    by_hand = await add("2024-01-03", None, repeats=True)
    assert await match(title="Physio") == ("cancel_series", "2024-01-03", by_hand)
    assert await match(title="Dentist") == ("cancel_series", "2024-01-03", None)
    short = await add("2024-01-17", None, repeats=True, title="MRI")
    assert await match("2024-01-17", title="MRI") == ("cancel_series", "2024-01-17", short)
    # Another email's series is never ended by a look-alike.
    await add("2024-02-07", "e" * 64, repeats=True)
    assert await match("2024-02-07", "f" * 64, "Physio") == ("cancel_series", "2024-02-07", None)
    # The email names the open visit and the series: one choice.
    both = [
        _p("cancel", later, uid_hash=series),
        _p("cancel_series", "2024-01-03", uid_hash=series, pid="ics:2:0"),
    ]
    assert [(p.kind, p.match_event_id) for p in await _match(fid, self_id, both)] == [
        ("cancel_series", repeating)
    ]
    # A kept visit is added beside the series that ends.
    both[0] = _p("new", soon, uid_hash=series, visit_on=later)
    assert [(p.kind, p.match_event_id) for p in await _match(fid, self_id, both)] == [
        ("new", None),
        ("cancel_series", repeating),
    ]
    both = [
        _p("new", soon, uid_hash=single, visit_on=later),
        _p("cancel_series", "2024-01-03", uid_hash=single, pid="ics:2:0"),
    ]
    assert [(p.kind, p.match_event_id) for p in await _match(fid, self_id, both)] == [
        ("new", None),
        ("cancel", only),
    ]
    # An old cancellation read again does not reach the visit that was booked instead.
    [old] = await _match(fid, self_id, [_p("cancel", past, uid_hash=single)])
    assert old.match_event_id != only
    # A past one-off visit on the first day of the series is not offered.
    await add("2024-03-06", None)
    assert await match("2024-03-06", title="Physio") == ("cancel_series", "2024-03-06", None)


@pytest.mark.asyncio
async def test_a_rebooked_visit_is_added_and_the_next_visit_stays(client):
    token, fid, self_id = await _ctx(client, "rebooked@example.com")
    uid_hash = "c" * 64
    eid = await _event(client, token, fid, self_id, "2026-10-14", "Physio", "Clinic")
    await _series(client, token, fid, eid, uid_hash)

    async def match(day: str, visit_on=None, kind="new") -> tuple[str, uuid.UUID | None]:
        proposal = _p(kind, day, uid_hash=uid_hash, visit_on=visit_on)
        [found] = await _match(fid, self_id, [proposal])
        return found.kind, found.match_event_id

    async def resolve(event_id, day, status) -> uuid.UUID:
        done = await client.post(
            f"/families/{fid}/events/{event_id}/resolve",
            json={"status": status, "scheduled_for": day},
            headers=_auth(token),
        )
        assert done.status_code == 200, done.text
        return uuid.UUID(done.json()["id"])

    october, november = "2026-10-14", "2026-11-11"
    assert await match("2026-10-16", october) == ("reschedule", eid)  # its visit is still open
    upcoming = await resolve(eid, october, "cancelled")
    assert await match("2026-10-16", october) == ("new", upcoming)  # added, or that one moved
    assert await match("2026-10-16", november) == ("reschedule", upcoming)
    assert await match("2026-10-16") == ("reschedule", upcoming)  # names no visit
    rebooked = await _event(client, token, fid, self_id, "2026-10-16", "Physio", "Clinic")
    await _series(client, token, fid, rebooked, uid_hash, repeats=False)
    # Another one-off visit is not moved away by default.
    assert await match("2026-10-17", october) == ("new", rebooked)
    assert await match("2026-10-17") == ("reschedule", rebooked)
    # The visit nearest the new date, not the one added last.
    assert await match("2026-11-12") == ("reschedule", upcoming)
    # Cancelling a later visit does not reach the rebooked one.
    assert await match("2026-12-09", kind="cancel") == ("cancel", None)
    assert await match("2026-10-16", october, kind="cancel") == ("cancel", rebooked)
    # Moved by an email that was never filed, then cancelled.
    assert await match("2026-11-13", november, kind="cancel") == ("cancel", upcoming)
    # An attended visit was not cancelled, so a new date is about the open one.
    third = await resolve(upcoming, "2026-11-11", "completed")
    assert await match("2026-12-10") == ("reschedule", third)
