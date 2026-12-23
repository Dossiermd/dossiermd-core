"""Caregiver overview coverage counts.

``labs_recent`` and ``appointments_tracked`` let a client tell "nothing on record" from "all
fine": without them a person with no labs and no appointments read as "On track". A private
("keep private") lab panel never becomes countable (Tier-2 invariant), and self-log reminders
are not appointments.
"""

from __future__ import annotations

import datetime
import json
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api import caregiver as caregiver_api
from app.models.document import Document, DocumentType
from app.models.family import Family, FamilyMember
from app.models.record import MedicalRecord, RecordType
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement, SupplementIntake
from app.models.treatment import TreatmentCycle
from app.schemas import CaregiverMemberRow
from app.security.principal import Principal
from app.services import caregiver
from app.services.caregiver import caregiver_overview, members_needing_attention
from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body

TODAY = datetime.date(2026, 10, 19)
NOW = datetime.datetime(2026, 10, 19, 12, tzinfo=datetime.UTC)
# At most 2 doses in any 30 days: tracked, but under compute_adherence's 3-dose minimum.
MONTHLY = {
    "pattern": "monthly",
    "month_day": 1,
    "anchor_date": "2026-09-01",
    "slots": [{"time": "09:00", "label": None}],
}


def test_caregiver_twin_vectors_are_identical():
    expected = json.loads(
        """
[
  ["mixed",7,4,3,2,0,0,0,0,0,"attention","2 of 7 items behind; 3 not yet assessed"],
  ["unknown",7,0,7,0,0,0,0,0,0,"coverage","7 items tracked; none assessed yet"],
  ["clear",7,7,0,0,0,0,0,0,0,"clear","0 of 7 items behind; all assessed"],
  ["none",0,0,0,0,0,0,0,0,0,"untracked","No scheduled regimen to assess"],
  ["one-unknown",1,0,1,0,0,0,0,0,0,"coverage","1 item tracked; none assessed yet"],
  ["one-clear",1,1,0,0,0,0,0,0,0,"clear","0 of 1 item behind; all assessed"],
  ["partial",7,4,3,0,0,0,0,0,0,"coverage","0 of 7 items behind; 3 not yet assessed"],
  ["one-missing",2,1,1,0,0,0,0,0,0,"coverage","0 of 2 items behind; 1 not yet assessed"],
  ["results-first",7,0,7,0,3,0,1,0,0,"review","7 items tracked; none assessed yet"],
  ["critical-first",7,0,7,0,3,0,1,1,0,"attention","7 items tracked; none assessed yet"],
  ["overdue-first",7,0,7,0,0,1,0,0,1,"attention","7 items tracked; none assessed yet"],
  ["lab-only",0,0,0,0,3,0,0,0,0,"clear","No scheduled regimen to assess"],
  ["appointment-only",0,0,0,0,0,1,0,0,0,"clear","No scheduled regimen to assess"],
  ["legacy",7,null,null,0,0,0,0,0,0,"coverage","7 items tracked; assessment coverage unavailable"]
]
"""
    )
    root = Path(__file__).resolve().parents[1]
    for relative in (
        "web/src/lib/caregiver.test.ts",
        "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        "ios/DossierMDTests/TwinLogicTests.swift",
    ):
        source = (root / relative).read_text()
        begin, end = "CAREGIVER_COVERAGE_V1_BEGIN", "CAREGIVER_COVERAGE_V1_END"
        assert source.count(begin) == source.count(end) == 1, relative
        block = source.split(begin, 1)[1].split(end, 1)[0]
        literal = re.search(r'(`|""")(.*?)\1', block, re.DOTALL)
        assert literal is not None, relative
        assert json.loads(literal[2]) == expected, relative
    for (
        name,
        tracked,
        assessed,
        unassessed,
        behind,
        labs,
        visits,
        abnormal,
        critical,
        late,
        status,
        _,
    ) in expected:
        if assessed is None:  # a payload without coverage counts; this server always sends them
            continue
        row = _status_row(
            supplements_tracked=tracked,
            supplements_assessed=assessed,
            supplements_unassessed=unassessed,
            supplements_behind=behind,
            labs_recent=labs,
            appointments_tracked=visits,
            abnormal_labs_recent=abnormal,
            critical_labs_recent=critical,
            overdue_reminders=late,
        )
        assert caregiver.caregiver_status(row) == status, name


def _status_row(**counts) -> CaregiverMemberRow:
    return CaregiverMemberRow(member_id=uuid.uuid4(), member_name="Robin", **counts)


@pytest.fixture(autouse=True)
def _caregiver_api_clock(monkeypatch):
    class CaregiverClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(
        caregiver_api, "datetime", SimpleNamespace(datetime=CaregiverClock, UTC=datetime.UTC)
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _date(offset_days: int) -> str:
    # The server's "today" is the UTC date, not the host's local date.
    return (TODAY + datetime.timedelta(days=offset_days)).isoformat()


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _row(client, token, unit, member) -> dict:
    r = await client.get(f"/families/{unit}/caregiver/overview", headers=_auth(token))
    assert r.status_code == 200, r.text
    return next(m for m in r.json()["members"] if m["member_id"] == member)


async def _lab_panel(client, token, unit, member, *, private: bool) -> None:
    r = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": member,
            "panel_type": "custom",
            "panel_name": "Private panel" if private else "Lipids",
            "collected_on": _date(-1),
            "exclude_from_processing": private,
            "results": [{"analyte": "ldl", "value": 2.0, "unit": "mmol/L", "ref_high": 3.0}],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _event(client, token, unit, member, event_type: str, offset: int, **extra) -> str:
    r = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": member,
            "event_type": event_type,
            "title": "Visit",
            "scheduled_for": _date(offset),
            **extra,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _resolve(client, token, unit, event_id: str, outcome: str) -> None:
    r = await client.post(
        f"/families/{unit}/events/{event_id}/resolve",
        json=await resolve_body(event_id, outcome),
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_caregiver_overview_reports_coverage(client):
    token, unit, me = await _ctx(client, "coverage@example.com")

    # A fresh unit: nothing on record — zero coverage, not "all fine".
    row = await _row(client, token, unit, me)
    assert row["labs_recent"] == 0
    assert row["appointments_tracked"] == 0
    assert row["supplements_tracked"] == 0
    assert row["supplements_assessed"] == row["supplements_unassessed"] == 0
    response = await client.get(f"/families/{unit}/caregiver/overview", headers=_auth(token))
    assert response.json()["adherence_window_days"] == 14

    # An in-range lab result is coverage, not a flag.
    await _lab_panel(client, token, unit, me, private=False)
    row = await _row(client, token, unit, me)
    assert row["labs_recent"] == 1
    assert row["abnormal_labs_recent"] == 0
    before_private = row

    # A "keep private" panel never becomes countable.
    await _lab_panel(client, token, unit, me, private=True)
    row = await _row(client, token, unit, me)
    assert row["labs_recent"] == 1
    assert row == before_private

    # An appointment two months out is tracked, though outside the "upcoming" window.
    await _event(client, token, unit, me, "appointment", 60)
    row = await _row(client, token, unit, me)
    assert row["appointments_tracked"] == 1
    assert row["upcoming_events"] == 0

    # A self-log measurement reminder is not an appointment.
    await _event(client, token, unit, me, "measurement", 1, metric_type="weight")
    row = await _row(client, token, unit, me)
    assert row["appointments_tracked"] == 1

    # Called-off and no-show appointments are not coverage.
    cancelled = await _event(client, token, unit, me, "appointment", 5)
    await _resolve(client, token, unit, cancelled, "cancelled")
    missed = await _event(client, token, unit, me, "appointment", -3)
    await _resolve(client, token, unit, missed, "missed")
    row = await _row(client, token, unit, me)
    assert row["appointments_tracked"] == 1

    # An attended appointment in the past is: "scheduled or completed, any date".
    attended = await _event(client, token, unit, me, "appointment", -30)
    await _resolve(client, token, unit, attended, "completed")
    row = await _row(client, token, unit, me)
    assert row["appointments_tracked"] == 2


async def _coverage_fixture(session, *, daily=4, monthly=3, family=None, member=None):
    if family is None:
        family = Family(name="Coverage unit", is_personal=True)
        session.add(family)
        await session.flush()
    if member is None:
        member = FamilyMember(family_id=family.id, display_name="Robin")
        session.add(member)
        await session.flush()
    for index in range(daily + monthly):
        supplement = Supplement(
            family_id=family.id,
            member_id=member.id,
            kind="medication",
            active=True,
            frequency="daily" if index < daily else "custom",
            schedule=None if index < daily else MONTHLY,
            started_on=TODAY - datetime.timedelta(days=30),
            payload_ciphertext=b"",
        )
        session.add(supplement)
        await session.flush()
        if 2 <= index < daily:
            session.add_all(
                [
                    SupplementIntake(
                        family_id=family.id,
                        member_id=member.id,
                        supplement_id=supplement.id,
                        taken_on=TODAY - datetime.timedelta(days=offset),
                    )
                    for offset in range(14)
                ]
            )
    await session.flush()
    return family, member


@pytest.mark.asyncio
async def test_caregiver_seven_tracked_four_assessed_two_behind(db_session):
    family, member = await _coverage_fixture(db_session)
    overview = await caregiver_overview(
        db_session, family.id, Principal.worker("coverage"), today=TODAY, now=NOW
    )
    row = next(row for row in overview.members if row.member_id == member.id)
    assert overview.adherence_window_days == 14
    assert (
        row.supplements_tracked,
        row.supplements_assessed,
        row.supplements_behind,
        row.supplements_unassessed,
    ) == (7, 4, 2, 3)
    assert row.supplement_adherence == 0.0
    assert 0 <= row.supplements_behind <= row.supplements_assessed <= row.supplements_tracked
    assert row.supplements_unassessed == row.supplements_tracked - row.supplements_assessed


@pytest.mark.asyncio
async def test_monthly_items_are_tracked_but_not_assessed(db_session):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=7)
    overview = await caregiver_overview(
        db_session, family.id, Principal.worker("coverage"), today=TODAY, now=NOW
    )
    row = next(row for row in overview.members if row.member_id == member.id)
    assert (row.supplements_tracked, row.supplements_assessed) == (7, 0)
    assert (row.supplements_behind, row.supplements_unassessed) == (0, 7)
    assert row.supplement_adherence is None


EVENT_SOURCE_KINDS = ("event", "record", "supplement", "treatment_cycle", "document")


async def _linked_appointments(session, family, member, kind, *, private):
    sources = []
    events = []
    for offset, status in (
        (-1, EventStatus.scheduled),
        (1, EventStatus.scheduled),
        (-30, EventStatus.completed),
    ):
        links = {}
        if kind != "event":
            model, fields = {
                "record": (
                    MedicalRecord,
                    {"record_type": RecordType.condition, "title_ciphertext": b""},
                ),
                "supplement": (
                    Supplement,
                    {"active": False, "frequency": "as_needed", "payload_ciphertext": b""},
                ),
                "treatment_cycle": (
                    TreatmentCycle,
                    {"started_on": TODAY, "cycle_length_days": 14, "payload_ciphertext": b""},
                ),
                "document": (
                    Document,
                    {
                        "filename": "synthetic.txt",
                        "content_type": "text/plain",
                        "size_bytes": 0,
                        "document_type": DocumentType.other,
                        "content_ciphertext": b"",
                    },
                ),
            }[kind]
            source = model(
                family_id=family.id,
                member_id=member.id,
                exclude_from_processing=private,
                **fields,
            )
            session.add(source)
            await session.flush()
            sources.append(source)
            links[f"{kind}_id"] = source.id
        events.append(
            CalendarEvent(
                family_id=family.id,
                member_id=member.id,
                event_type=EventType.appointment,
                scheduled_for=TODAY + datetime.timedelta(days=offset),
                status=status,
                title_ciphertext=b"",
                exclude_from_processing=private if kind == "event" else False,
                **links,
            )
        )
    session.add_all(events)
    await session.flush()
    return sources, events


async def _coverage_snapshot(session, family):
    overview = await caregiver_overview(
        session, family.id, Principal.worker("event-coverage"), today=TODAY, now=NOW
    )
    return overview.model_dump(mode="json")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", EVENT_SOURCE_KINDS)
@pytest.mark.parametrize("initially_private", [True, False])
async def test_private_event_sources_preserve_all_counts(db_session, kind, initially_private):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    before = await _coverage_snapshot(db_session, family)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 0

    sources, events = await _linked_appointments(
        db_session, family, member, kind, private=initially_private
    )
    if not initially_private:
        public = (await _coverage_snapshot(db_session, family))["members"][0]
        assert (
            public["overdue_reminders"],
            public["upcoming_events"],
            public["appointments_tracked"],
        ) == (1, 1, 3)
        assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 1
        for target in sources if kind != "event" else events:
            target.exclude_from_processing = True
        await db_session.flush()
    if kind != "event":
        assert len(sources) == len(events) == 3
        assert all(source.exclude_from_processing is True for source in sources)
        assert all(event.exclude_from_processing is False for event in events)
    assert await _coverage_snapshot(db_session, family) == before
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 0


def _regimen_counts(row):
    return (
        row.supplements_tracked,
        row.supplements_assessed,
        row.supplements_behind,
        row.supplements_unassessed,
        row.supplement_adherence,
    )


async def _single_regimen(session, **fields):
    family, member = await _coverage_fixture(session, daily=0, monthly=0)
    supp = Supplement(
        family_id=family.id,
        member_id=member.id,
        payload_ciphertext=b"",
        **{"frequency": "daily", "started_on": datetime.date(2026, 9, 1), **fields},
    )
    session.add(supp)
    await session.flush()
    overview = await caregiver_overview(
        session, family.id, Principal.worker("coverage"), today=TODAY, now=NOW
    )
    return overview.members[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"frequency": "as_needed"},
        {"active": False},
        {"started_on": datetime.date(2026, 10, 20)},
        {"is_course": True, "ended_on": datetime.date(2026, 10, 18)},
        {"ended_on": datetime.date(2026, 9, 1)},
        {"exclude_from_processing": True},
    ],
)
async def test_caregiver_eligibility_exclusions(db_session, fields):
    row = await _single_regimen(db_session, **fields)
    assert _regimen_counts(row) == (0, 0, 0, 0, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("started_on", [datetime.date(2026, 10, 19), None])
async def test_caregiver_minimum_history(db_session, started_on):
    row = await _single_regimen(db_session, started_on=started_on)
    assert _regimen_counts(row) == (1, 0, 0, 1, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("ended_on", [None, TODAY])
async def test_caregiver_three_day_floor_and_inclusive_end(db_session, ended_on):
    # Three whole days: the dose still due today counts tomorrow.
    row = await _single_regimen(
        db_session, started_on=datetime.date(2026, 10, 16), ended_on=ended_on
    )
    assert _regimen_counts(row) == (1, 1, 1, 0, 0.0)


@pytest.mark.asyncio
async def test_caregiver_fully_assessed_zero_behind(db_session):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    for _ in range(7):
        supp = Supplement(
            family_id=family.id,
            member_id=member.id,
            frequency="daily",
            started_on=datetime.date(2026, 9, 1),
            payload_ciphertext=b"",
        )
        db_session.add(supp)
        await db_session.flush()
        db_session.add_all(
            [
                SupplementIntake(
                    family_id=family.id,
                    member_id=member.id,
                    supplement_id=supp.id,
                    taken_on=TODAY - datetime.timedelta(days=offset),
                )
                for offset in range(14)
            ]
        )
    await db_session.flush()
    overview = await caregiver_overview(
        db_session, family.id, Principal.worker("coverage"), today=TODAY, now=NOW
    )
    assert _regimen_counts(overview.members[0]) == (7, 7, 0, 0, 1.0)


@pytest.mark.asyncio
async def test_caregiver_window_even_when_no_members(db_session):
    family = Family(name="Empty unit", is_personal=True)
    db_session.add(family)
    await db_session.flush()
    overview = await caregiver_overview(
        db_session,
        family.id,
        Principal.worker("coverage"),
        today=TODAY,
        now=NOW,
        adherence_window=21,
    )
    assert overview.members == []
    assert overview.adherence_window_days == 21
    await _coverage_fixture(db_session, family=family)
    overview = await caregiver_overview(
        db_session,
        family.id,
        Principal.worker("coverage"),
        today=TODAY,
        now=NOW,
        adherence_window=30,
    )
    assert overview.adherence_window_days == 30


@pytest.mark.asyncio
async def test_private_regimen_does_not_change_any_coverage_count(db_session):
    family, member = await _coverage_fixture(db_session)
    before = await _coverage_snapshot(db_session, family)
    db_session.add(
        Supplement(
            family_id=family.id,
            member_id=member.id,
            frequency="daily",
            started_on=datetime.date(2026, 9, 1),
            exclude_from_processing=True,
            payload_ciphertext=b"",
        )
    )
    await db_session.flush()
    assert await _coverage_snapshot(db_session, family) == before


@pytest.mark.asyncio
async def test_private_appointments_are_uncountable(db_session):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    await _linked_appointments(db_session, family, member, "event", private=True)
    db_session.add(
        CalendarEvent(
            family_id=family.id,
            member_id=member.id,
            event_type=EventType.appointment,
            scheduled_for=TODAY - datetime.timedelta(days=30),
            status=EventStatus.completed,
            title_ciphertext=b"",
        )
    )
    await db_session.flush()
    row = (await _coverage_snapshot(db_session, family))["members"][0]
    assert (row["overdue_reminders"], row["upcoming_events"], row["appointments_tracked"]) == (
        0,
        0,
        1,
    )


@pytest.mark.asyncio
async def test_caregiver_foreign_family_denied(client):
    from app.db import SessionLocal

    token_a, unit_a, _ = await _ctx(client, "coverage-a@example.com")
    _, unit_b, member_b = await _ctx(client, "coverage-b@example.com")
    response = await client.get(f"/families/{unit_b}/caregiver/overview", headers=_auth(token_a))
    # The flag dependency resolves the target family first, so a foreign family is the
    # fixed 404 (it never confirms the family exists), not the 403 membership check.
    assert response.status_code == 404
    assert response.json() == {"detail": "feature not available"}
    assert "coverage-b" not in response.text
    assert member_b not in response.text
    assert "members" not in response.json()
    async with SessionLocal() as session:
        family_a = await session.get(Family, uuid.UUID(unit_a))
        family_b = await session.get(Family, uuid.UUID(unit_b))
        member = await session.get(FamilyMember, uuid.UUID(member_b))
        before = await _coverage_snapshot(session, family_a)
        await _coverage_fixture(session, family=family_b, member=member)
        await _linked_appointments(session, family_b, member, "event", private=False)
        deceased = FamilyMember(family_id=family_a.id, display_name="Deceased", is_deceased=True)
        session.add(deceased)
        await session.flush()
        await _coverage_fixture(session, family=family_a, member=deceased)
        await _linked_appointments(session, family_a, deceased, "event", private=False)
        assert await _coverage_snapshot(session, family_a) == before
        assert await members_needing_attention(session, family_a.id, TODAY, now=NOW) == 0


@pytest.mark.asyncio
async def test_private_only_labs_never_open_the_boundary(client, monkeypatch):
    token, unit, member = await _ctx(client, "coverage-private-labs@example.com")
    await _lab_panel(client, token, unit, member, private=True)

    def forbidden_boundary(*args, **kwargs):
        raise AssertionError("Private labs must be filtered before opening the boundary")

    monkeypatch.setattr(caregiver, "open_family_cipher", forbidden_boundary)
    row = await _row(client, token, unit, member)
    assert row["labs_recent"] == row["abnormal_labs_recent"] == row["critical_labs_recent"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "now, zone, start, intake_days",
    [
        ("2026-10-25T00:30:00+00:00", "Europe/London", "2026-10-23", [23, 24, 25]),
        ("2026-10-25T01:30:00+00:00", "Europe/London", "2026-10-23", [23, 24, 25]),
        ("2026-10-19T18:30:00+00:00", "Asia/Kathmandu", "2026-10-18", [18, 19, 20]),
    ],
)
async def test_caregiver_coverage_uses_schedule_local_day(
    db_session, now, zone, start, intake_days
):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    schedule = {
        "pattern": "daily",
        "anchor_date": start,
        "slots": [{"time": "00:00", "label": None}],
        "remind": True,
        "tz": zone,
    }
    daily = Supplement(
        family_id=family.id,
        member_id=member.id,
        frequency="daily",
        started_on=datetime.date.fromisoformat(start),
        schedule=schedule,
        payload_ciphertext=b"",
    )
    db_session.add(daily)
    db_session.add_all(
        [
            Supplement(
                family_id=family.id,
                member_id=member.id,
                frequency="custom",
                started_on=datetime.date(2026, 9, 1),
                payload_ciphertext=b"",
                schedule={**MONTHLY, "tz": zone},
            )
            for _ in range(7)
        ]
    )
    await db_session.flush()
    db_session.add_all(
        [
            SupplementIntake(
                family_id=family.id,
                member_id=member.id,
                supplement_id=daily.id,
                taken_on=datetime.date(2026, 10, day),
            )
            for day in intake_days
        ]
    )
    await db_session.flush()
    at = datetime.datetime.fromisoformat(now)
    overview = await caregiver_overview(
        db_session, family.id, Principal.worker("coverage"), today=at.date(), now=at
    )
    assert _regimen_counts(overview.members[0]) == (8, 1, 0, 7, 1.0)
    assert await members_needing_attention(db_session, family.id, at.date(), now=at) == 0


@pytest.mark.asyncio
async def test_overview_order_follows_the_status_shown(client):
    """A person whose medication is behind ("Needs attention") sorts above one with results to
    review, however many results are flagged; nothing on record sorts last."""
    from app.db import SessionLocal

    token, unit, me = await _ctx(client, "order@example.com")
    r = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": me,
            "panel_type": "custom",
            "panel_name": "Lipids",
            "collected_on": _date(-1),
            "results": [
                {"analyte": a, "value": 9.0, "unit": "mmol/L", "ref_high": 3.0}
                for a in ("ldl", "total_cholesterol")
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    async with SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit))
        nothing = FamilyMember(family_id=family.id, display_name="Nothing")
        behind = FamilyMember(family_id=family.id, display_name="Behind")
        session.add_all([nothing, behind])
        await session.flush()
        await _coverage_fixture(session, daily=1, monthly=0, family=family, member=behind)
        expected = [str(behind.id), me, str(nothing.id)]
        await session.commit()
    rows = (await client.get(f"/families/{unit}/caregiver/overview", headers=_auth(token))).json()[
        "members"
    ]
    assert [m["member_id"] for m in rows] == expected
    assert rows[1]["abnormal_labs_recent"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event_type, custom_reminder, counted",
    [
        ("appointment", False, 1),
        ("test", False, 1),
        ("screening", False, 1),
        ("vaccination", False, 1),
        ("treatment", False, 1),
        ("review", False, 1),
        ("class", False, 0),
        ("medication", False, 0),
        ("other", False, 1),
        ("other", True, 0),
        ("measurement", False, 0),
    ],
)
async def test_only_appointments_are_overdue(db_session, event_type, custom_reminder, counted):
    """The overview, its weekly email and the web Home signals share one definition; the web
    half is pinned in web/src/lib/signals.test.ts."""
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    db_session.add_all(
        CalendarEvent(
            family_id=family.id,
            member_id=member.id,
            event_type=EventType(event_type),
            is_reminder=custom_reminder,
            scheduled_for=TODAY + datetime.timedelta(days=offset),
            status=EventStatus.scheduled,
            title_ciphertext=b"",
        )
        for offset in (-1, 1)
    )
    await db_session.flush()
    row = (await _coverage_snapshot(db_session, family))["members"][0]
    assert (row["overdue_reminders"], row["upcoming_events"]) == (counted, counted)
    assert row["appointments_tracked"] == 2 * counted
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == counted


@pytest.mark.asyncio
async def test_last_recorded_dates(client):
    from app.db import SessionLocal

    token, unit, me = await _ctx(client, "last-dates@example.com")
    row = await _row(client, token, unit, me)
    assert (row["last_lab_on"], row["last_appointment_on"]) == (None, None)

    # Private ones are never hinted at.
    await _lab_panel(client, token, unit, me, private=True)
    private = await _event(client, token, unit, me, "appointment", -2)
    await _resolve(client, token, unit, private, "completed")
    async with SessionLocal() as session:
        (await session.get(CalendarEvent, uuid.UUID(private))).exclude_from_processing = True
        await session.commit()
    row = await _row(client, token, unit, me)
    assert (row["last_lab_on"], row["last_appointment_on"]) == (None, None)

    # A result older than the 90-day window still has a date, though nothing recent is counted.
    r = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": me,
            "panel_type": "custom",
            "panel_name": "Lipids",
            "collected_on": _date(-200),
            "results": [{"analyte": "ldl", "value": 2.0, "unit": "mmol/L"}],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    for offset, outcome in ((-40, "completed"), (-20, "missed"), (-10, "cancelled")):
        event = await _event(client, token, unit, me, "appointment", offset)
        await _resolve(client, token, unit, event, outcome)
    await _event(client, token, unit, me, "appointment", -5)  # overdue, not attended
    row = await _row(client, token, unit, me)
    assert row["labs_recent"] == 0
    assert (row["last_lab_on"], row["last_appointment_on"]) == (_date(-200), _date(-40))

    # Moved up and attended today, before the day it was booked for.
    early = await _event(client, token, unit, me, "appointment", 5)
    await _resolve(client, token, unit, early, "completed")
    async with SessionLocal() as session:
        # The resolve route uses the real clock, not this file's.
        (await session.get(CalendarEvent, uuid.UUID(early))).completed_on = TODAY
        await session.commit()
    assert (await _row(client, token, unit, me))["last_appointment_on"] == _date(0)
