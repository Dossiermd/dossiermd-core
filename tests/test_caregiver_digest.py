"""Caregiver digest trigger — Tier-0 attention count (no PHI)."""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.family import Family, FamilyMember, Membership, Role
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement, SupplementIntake
from app.models.user import User
from app.security.principal import Principal
from app.services.caregiver import (
    caregiver_overview,
    find_adherence_drops,
    members_needing_attention,
)
from app.worker import main as worker
from tests.test_caregiver_coverage import (
    EVENT_SOURCE_KINDS,
    NOW,
    TODAY,
    _coverage_fixture,
    _coverage_snapshot,
    _ctx,
    _event,
    _linked_appointments,
)


@pytest.mark.asyncio
async def test_members_needing_attention(db_session):
    today = datetime.date(2026, 10, 19)
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    overdue_person = FamilyMember(family_id=fam.id, display_name="A")
    behind_person = FamilyMember(family_id=fam.id, display_name="B")
    fine_person = FamilyMember(family_id=fam.id, display_name="C")
    deceased_person = FamilyMember(family_id=fam.id, display_name="D", is_deceased=True)
    db_session.add_all([overdue_person, behind_person, fine_person, deceased_person])
    await db_session.flush()

    # An overdue, still-scheduled appointment for A.
    db_session.add(
        CalendarEvent(
            family_id=fam.id,
            member_id=overdue_person.id,
            event_type=EventType.appointment,
            scheduled_for=today - datetime.timedelta(days=3),
            status=EventStatus.scheduled,
            title_ciphertext=b"",
        )
    )
    # A daily supplement for B, established but never taken → behind.
    db_session.add(
        Supplement(
            family_id=fam.id,
            member_id=behind_person.id,
            kind="supplement",
            active=True,
            frequency="daily",
            started_on=today - datetime.timedelta(days=20),
            payload_ciphertext=b"",
        )
    )
    # A daily supplement for the DECEASED person, never taken → must NOT count.
    db_session.add(
        Supplement(
            family_id=fam.id,
            member_id=deceased_person.id,
            kind="supplement",
            active=True,
            frequency="daily",
            started_on=today - datetime.timedelta(days=20),
            payload_ciphertext=b"",
        )
    )
    # A well-adhered supplement for C → not behind.
    good = Supplement(
        family_id=fam.id,
        member_id=fine_person.id,
        kind="supplement",
        active=True,
        frequency="daily",
        started_on=today - datetime.timedelta(days=20),
        payload_ciphertext=b"",
    )
    db_session.add(good)
    await db_session.flush()
    for d in range(14):
        db_session.add(
            SupplementIntake(
                family_id=fam.id,
                supplement_id=good.id,
                member_id=fine_person.id,
                taken_on=today - datetime.timedelta(days=d),
            )
        )
    await db_session.flush()

    # A (overdue) + B (behind) = 2; C fine; D deceased excluded.
    assert await members_needing_attention(db_session, fam.id, today) == 2


@pytest.mark.asyncio
async def test_caregiver_adherence_is_judged_on_the_schedules_day(db_session):
    """A Monday + Thursday 21:00 injection in Los Angeles, taken on every dose day from Mon
    7 Sep. At 21:05 on Sunday 20 Sep there, the server's UTC date is already Monday 21 Sep — the
    next dose day, whose 21:00 hasn't come yet in LA. Judged on the server's date, the 14-day
    window loses the dose taken on the 7th and owes one that isn't due: 3 of 4, "behind".
    Judged on the schedule's own day, as the supplement list is, it is 4 of 4.
    (Twice weekly, not the original fortnightly: a fortnightly item holds one dose in 14 days,
    below the adherence floor, so it would score nothing on either day.)"""
    sunday = datetime.date(2026, 9, 20)
    local = datetime.datetime.combine(
        sunday, datetime.time(21, 5), tzinfo=ZoneInfo("America/Los_Angeles")
    )
    now = local.astimezone(datetime.UTC)
    today = now.date()  # the server's date
    assert today == sunday + datetime.timedelta(days=1)

    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Mum")
    db_session.add(member)
    await db_session.flush()
    supp = Supplement(
        family_id=fam.id,
        member_id=member.id,
        kind="medication",
        active=True,
        frequency="custom",
        started_on=datetime.date(2026, 9, 1),
        schedule={
            "pattern": "weekdays",
            "weekdays": [0, 3],
            "anchor_date": "2026-09-07",
            "slots": [{"time": "21:00", "label": None}],
            "remind": True,
            "tz": "America/Los_Angeles",
        },
        payload_ciphertext=b"",
    )
    db_session.add(supp)
    await db_session.flush()
    for day in (7, 10, 14, 17):  # every Monday and Thursday dose day before the 20th
        db_session.add(
            SupplementIntake(
                family_id=fam.id,
                supplement_id=supp.id,
                member_id=member.id,
                taken_on=datetime.date(2026, 9, day),
            )
        )
    await db_session.flush()

    principal = Principal.worker("caregiver-test")
    assert await members_needing_attention(db_session, fam.id, today, now=now) == 0
    overview = await caregiver_overview(db_session, fam.id, principal, today=today, now=now)
    row = next(r for r in overview.members if r.member_id == member.id)
    assert row.supplements_tracked == 1
    assert (row.supplements_assessed, row.supplements_unassessed) == (1, 0)
    assert (row.supplements_behind, row.supplement_adherence) == (0, 1.0)
    assert await find_adherence_drops(db_session, fam.id, today, principal, now=now) == []


@pytest.mark.asyncio
async def test_unknown_coverage_alone_never_triggers_digest(db_session):
    family, _ = await _coverage_fixture(db_session, daily=0, monthly=7)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 0


@pytest.mark.asyncio
async def test_coverage_digest_counts_people_not_items(db_session):
    family, _ = await _coverage_fixture(db_session)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "started_on,ended_on,counts,attention",
    [
        ("2026-10-18", "2026-10-20", (1, 0, 0, 1, None), 0),
        ("2026-10-16", "2026-10-19", (1, 1, 1, 0, 0.0), 1),
        ("2026-10-16", "2026-10-20", (1, 1, 1, 0, 0.0), 1),
        ("2026-10-16", "2026-10-18", (0, 0, 0, 0, None), 0),
    ],
    ids=["too-new", "ends-today", "still-in-force", "finished"],
)
async def test_partial_window_courses_agree_across_overview_attention_and_worker(
    client, mail, monkeypatch, started_on, ended_on, counts, attention
):
    from app.db import SessionLocal

    _, unit, member_id = await _ctx(client, "course-coverage@example.com")

    class DigestClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=DigestClock, UTC=datetime.UTC))
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    async with SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit))
        family.caregiver_digest_enabled = True
        owner = await session.scalar(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family.id, Membership.role == Role.owner)
        )
        owner.email_verified_at = NOW
        session.add(
            Supplement(
                family_id=family.id,
                member_id=uuid.UUID(member_id),
                active=True,
                is_course=True,
                frequency="daily",
                started_on=datetime.date.fromisoformat(started_on),
                ended_on=datetime.date.fromisoformat(ended_on),
                payload_ciphertext=b"",
            )
        )
        await session.commit()
        overview = await caregiver_overview(
            session, family.id, Principal.worker("coverage"), today=TODAY, now=NOW
        )
        row = next(row for row in overview.members if row.member_id == uuid.UUID(member_id))
        assert overview.adherence_window_days == 14
        assert (
            row.supplements_tracked,
            row.supplements_assessed,
            row.supplements_behind,
            row.supplements_unassessed,
            row.supplement_adherence,
        ) == counts
        assert await members_needing_attention(session, family.id, TODAY, now=NOW) == attention

    assert await worker.caregiver_digest({}) == attention
    await mail.flush()
    sent = mail.to("course-coverage@example.com")
    assert len(sent) == attention
    if attention:
        assert "1 person needs a check-in" in sent[0]["text"]
        assert "/caregiver" in sent[0]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", EVENT_SOURCE_KINDS)
@pytest.mark.parametrize("initially_private", [True, False])
async def test_private_event_sources_never_send_digest(
    client, mail, monkeypatch, kind, initially_private
):
    from app.db import SessionLocal

    owner_email = "coverage-private-owner@example.com"
    _, unit, member_id = await _ctx(client, owner_email)

    class DigestClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=DigestClock, UTC=datetime.UTC))
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    async with SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit))
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        family.caregiver_digest_enabled = True
        owner = await session.scalar(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family.id, Membership.role == Role.owner)
        )
        owner.is_active = True
        owner.email_verified_at = NOW
        await session.flush()
        before = await _coverage_snapshot(session, family)
        sources, events = await _linked_appointments(
            session, family, member, kind, private=initially_private
        )
        if not initially_private:
            assert await members_needing_attention(session, family.id, TODAY, now=NOW) == 1
            for target in sources if kind != "event" else events:
                target.exclude_from_processing = True
            await session.flush()
        if kind != "event":
            assert len(sources) == len(events) == 3
            assert all(source.exclude_from_processing is True for source in sources)
            assert all(event.exclude_from_processing is False for event in events)
        assert await _coverage_snapshot(session, family) == before
        assert await members_needing_attention(session, family.id, TODAY, now=NOW) == 0
        await session.commit()

    assert await worker.caregiver_digest({}) == 0
    await mail.flush()
    assert mail.to(owner_email) == []


@pytest.mark.asyncio
async def test_finished_private_and_self_log_items_never_trigger_digest(db_session):
    family, member = await _coverage_fixture(db_session, daily=0, monthly=0)
    db_session.add_all(
        [
            Supplement(
                family_id=family.id,
                member_id=member.id,
                frequency="daily",
                is_course=True,
                started_on=datetime.date(2026, 9, 1),
                ended_on=datetime.date(2026, 10, 18),
                payload_ciphertext=b"",
            ),
            Supplement(
                family_id=family.id,
                member_id=member.id,
                frequency="daily",
                started_on=datetime.date(2026, 9, 1),
                exclude_from_processing=True,
                payload_ciphertext=b"",
            ),
            CalendarEvent(
                family_id=family.id,
                member_id=member.id,
                event_type=EventType.appointment,
                scheduled_for=datetime.date(2026, 10, 18),
                exclude_from_processing=True,
                title_ciphertext=b"",
            ),
            CalendarEvent(
                family_id=family.id,
                member_id=member.id,
                event_type=EventType.measurement,
                scheduled_for=datetime.date(2026, 10, 18),
                title_ciphertext=b"",
            ),
        ]
    )
    await db_session.flush()
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 0
    db_session.add(
        CalendarEvent(
            family_id=family.id,
            member_id=member.id,
            event_type=EventType.appointment,
            scheduled_for=datetime.date(2026, 10, 18),
            title_ciphertext=b"",
        )
    )
    await db_session.flush()
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 1
    await _coverage_fixture(db_session, daily=2, monthly=0, family=family, member=member)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 1
    await _coverage_fixture(db_session, daily=1, monthly=0, family=family)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 2
    deceased = FamilyMember(family_id=family.id, display_name="Deceased", is_deceased=True)
    db_session.add(deceased)
    await db_session.flush()
    await _coverage_fixture(db_session, daily=1, monthly=0, family=family, member=deceased)
    await _coverage_fixture(db_session, daily=1, monthly=0)
    assert await members_needing_attention(db_session, family.id, TODAY, now=NOW) == 2


@pytest.mark.asyncio
async def test_caregiver_worker_sends_only_checkin_count_and_link(client, mail, monkeypatch):
    from app.db import SessionLocal

    token, unit, member_id = await _ctx(client, "coverage-owner@example.com")
    run_at = NOW

    class DigestClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return run_at.astimezone(tz) if tz else run_at.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=DigestClock, UTC=datetime.UTC))
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    async with SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit))
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        family.name = "Coverage unit"
        family.caregiver_digest_enabled = True
        member.display_name = "Robin"
        owner = await session.scalar(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family.id, Membership.role == Role.owner)
        )
        owner.is_active = True
        owner.email_verified_at = NOW
        await _coverage_fixture(session, daily=0, monthly=7, family=family, member=member)
        await session.commit()
    assert await worker.caregiver_digest({}) == 0
    await mail.flush()
    assert mail.to("coverage-owner@example.com") == []
    sentinel = "Synthetic clinical sentinel 4821"
    await _event(client, token, unit, member_id, "appointment", -1, title=sentinel)
    await _event(client, token, unit, member_id, "appointment", -2)
    assert await worker.caregiver_digest({}) == 1
    await mail.flush()
    sent = mail.to("coverage-owner@example.com")
    assert len(sent) == 1
    assert sent[0]["subject"] == "Your weekly care summary"
    body = sent[0]["text"]
    assert "1 person needs a check-in" in body
    assert "/caregiver" in body
    for forbidden in (
        "Robin",
        "not yet assessed",
        "Lowest assessed item",
        "adherence",
        "mg/dL",
        "diagnosis",
        sentinel,
    ):
        assert forbidden.casefold() not in body.casefold()
    run_at = datetime.datetime(2026, 10, 20, 12, tzinfo=datetime.UTC)
    assert await worker.caregiver_digest({}) == 0
    await mail.flush()
    assert len(mail.to("coverage-owner@example.com")) == 1


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("mixed", [False, True])
async def test_members_needing_attention_excludes_private_sources(db_session, monkeypatch, mixed):
    from tests.policy_assertions import no_policy_effects
    from tests.private_egress_helpers import prepare_digest_privacy_case

    case = await prepare_digest_privacy_case(db_session, mixed=mixed, caregiver=True)
    with no_policy_effects(monkeypatch) as effects:
        count = await members_needing_attention(
            db_session, case.family_id, datetime.date(2026, 11, 2)
        )
    assert count == (2 if mixed else 0)
    effects.assert_zero()
