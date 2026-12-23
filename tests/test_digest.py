"""Weekly digest email — Tier-0 counts only, no PHI.

`/digest` was in-app only, so it could never pull anyone back; this is the outbound half.
The essential property is that the email carries counts and a link and NOTHING else —
the rich signal sweep stays client-side precisely because it needs decrypted data.
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select

from app.models.family import Family, FamilyMember
from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification, RecurrenceUnit
from app.services.digest import DigestCounts, digest_counts, digest_email_text


async def _family_with(db_session, *, events=(), notifications=()):
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    person = FamilyMember(family_id=fam.id, display_name="A")
    db_session.add(person)
    await db_session.flush()
    for offset, status in events:
        db_session.add(
            CalendarEvent(
                family_id=fam.id,
                member_id=person.id,
                event_type=EventType.appointment,
                scheduled_for=datetime.date.today() + datetime.timedelta(days=offset),
                status=status,
                title_ciphertext=b"",
            )
        )
    notification_event = CalendarEvent(
        family_id=fam.id,
        member_id=person.id,
        event_type=EventType.other,
        scheduled_for=datetime.date.today() + datetime.timedelta(days=30),
        title_ciphertext=b"",
    )
    db_session.add(notification_event)
    await db_session.flush()
    for read in notifications:
        db_session.add(
            Notification(
                family_id=fam.id,
                member_id=person.id,
                kind="reminder",
                event_id=notification_event.id,
                due_on=datetime.date.today(),
                read_at=datetime.datetime.now(tz=datetime.UTC) if read else None,
            )
        )
    await db_session.flush()
    return fam


@pytest.mark.asyncio
async def test_counts_overdue_upcoming_and_unread(db_session):
    today = datetime.date.today()
    fam = await _family_with(
        db_session,
        events=[
            (-3, EventStatus.scheduled),  # overdue
            (-1, EventStatus.scheduled),  # overdue
            (2, EventStatus.scheduled),  # upcoming
            (30, EventStatus.scheduled),  # beyond the horizon
        ],
        notifications=[False, False, True],  # two unread, one read
    )
    counts = await digest_counts(db_session, fam.id, today)
    assert (counts.overdue, counts.upcoming, counts.unread) == (2, 1, 2)
    assert counts.total == 5


@pytest.mark.asyncio
async def test_resolved_events_are_not_overdue(db_session):
    """A past appointment someone already marked attended/cancelled/missed is history, not a
    thing waiting — nagging about it is how a digest trains people to ignore it."""
    today = datetime.date.today()
    fam = await _family_with(
        db_session,
        events=[
            (-5, EventStatus.completed),
            (-4, EventStatus.cancelled),
            (-3, EventStatus.missed),
            (-2, EventStatus.scheduled),
        ],
    )
    counts = await digest_counts(db_session, fam.id, today)
    assert counts.overdue == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["count", "until", "ongoing"])
@pytest.mark.parametrize(
    "event_type",
    ["measurement", "supplement", "sleep", "cycle", "assessment", "checkin", "journal"],
)
async def test_living_reminders_do_not_count_as_overdue(db_session, ending, event_type):
    today = datetime.date.today()
    fam = await _family_with(db_session, events=[(-3, EventStatus.scheduled)])
    person = (
        await db_session.execute(select(FamilyMember).where(FamilyMember.family_id == fam.id))
    ).scalar_one()
    db_session.add(
        CalendarEvent(
            family_id=fam.id,
            member_id=person.id,
            event_type=EventType(event_type),
            scheduled_for=today - datetime.timedelta(days=2),
            recurrence_interval=1,
            recurrence_unit=RecurrenceUnit.day,
            recurrence_count=1 if ending == "count" else None,
            recurrence_until=today - datetime.timedelta(days=2) if ending == "until" else None,
            reminder_generated=True,
            title_ciphertext=b"",
        )
    )
    await db_session.flush()
    counts = await digest_counts(db_session, fam.id, today)
    assert counts.overdue == 1
    assert counts.summary_lines() == ["1 reminder is overdue"]


@pytest.mark.asyncio
async def test_counts_are_scoped_to_one_family(db_session):
    today = datetime.date.today()
    mine = await _family_with(db_session, events=[(-1, EventStatus.scheduled)])
    await _family_with(db_session, events=[(-1, EventStatus.scheduled)] * 5)
    counts = await digest_counts(db_session, mine.id, today)
    assert counts.overdue == 1


@pytest.mark.asyncio
async def test_empty_family_totals_zero(db_session):
    fam = await _family_with(db_session)
    counts = await digest_counts(db_session, fam.id, datetime.date.today())
    assert counts.total == 0
    assert counts.summary_lines() == []


@pytest.mark.asyncio
async def test_today_counts_as_upcoming_not_overdue(db_session):
    fam = await _family_with(db_session, events=[(0, EventStatus.scheduled)])
    counts = await digest_counts(db_session, fam.id, datetime.date.today())
    assert (counts.overdue, counts.upcoming) == (0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event_type, appointments",
    [
        (EventType.appointment, 1),
        (EventType.test, 1),
        (EventType.screening, 1),
        (EventType.vaccination, 1),
        (EventType.treatment, 1),
        (EventType.review, 1),
        (EventType.medication, 0),
        (EventType.measurement, 0),
        (EventType.supplement, 0),
        (EventType.sleep, 0),
        (EventType.cycle, 0),
        (EventType.fitness_class, 0),
        (EventType.assessment, 0),
        (EventType.checkin, 0),
        (EventType.journal, 0),
        # Not made as a reminder, so an appointment (tests/test_custom_reminders.py).
        (EventType.other, 1),
    ],
)
async def test_upcoming_counts_only_care_appointments(db_session, event_type, appointments):
    today = datetime.date.today()
    fam = await _family_with(db_session)
    person = (
        await db_session.execute(select(FamilyMember).where(FamilyMember.family_id == fam.id))
    ).scalar_one()
    db_session.add(
        CalendarEvent(
            family_id=fam.id,
            member_id=person.id,
            event_type=event_type,
            scheduled_for=today + datetime.timedelta(days=2),
            title_ciphertext=b"",
        )
    )
    await db_session.flush()
    counts = await digest_counts(db_session, fam.id, today)
    assert counts.upcoming == appointments


@pytest.mark.asyncio
async def test_digest_mixed_window_has_one_appointment(db_session):
    today = datetime.date.today()
    fam = await _family_with(db_session, events=[(2, EventStatus.scheduled)])
    person = (
        await db_session.execute(select(FamilyMember).where(FamilyMember.family_id == fam.id))
    ).scalar_one()
    for event_type in (
        EventType.supplement,
        EventType.measurement,
        EventType.assessment,
        EventType.sleep,
        EventType.cycle,
        EventType.checkin,
        EventType.journal,
    ):
        db_session.add(
            CalendarEvent(
                family_id=fam.id,
                member_id=person.id,
                event_type=event_type,
                scheduled_for=today + datetime.timedelta(days=1),
                title_ciphertext=b"",
            )
        )
    await db_session.flush()
    counts = await digest_counts(db_session, fam.id, today)
    assert counts.upcoming == 1
    assert counts.summary_lines() == ["1 appointment coming up in the next 7 days"]


def test_email_body_carries_counts_and_a_link_but_no_phi():
    """The invariant. If this ever fails because someone enriched the digest with a title,
    a reading or a person's name, that is a PHI leak into an unencrypted channel — the same
    rule the caregiver digest and support-reply emails follow."""
    counts = DigestCounts(overdue=2, upcoming=1, unread=3)
    body = digest_email_text(counts, "The Smiths", "https://app.example.com/digest")
    assert "2 reminders are overdue" in body
    assert "1 appointment coming up" in body
    assert "3 unread notifications" in body
    assert "https://app.example.com/digest" in body
    assert "turn these emails off" in body
    # Only the family name and the digits appear — no clinical vocabulary.
    for leaked in ("mmol", "mg/dL", "diagnos", "medication", "glucose", "blood pressure"):
        assert leaked.lower() not in body.lower()


def test_email_body_pluralises_singular_counts():
    body = digest_email_text(DigestCounts(1, 1, 1), "Unit", "https://x/digest")
    assert "1 reminder is overdue" in body
    assert "1 appointment coming up" in body
    assert "1 unread notification" in body


def test_summary_lines_omit_zero_buckets():
    assert DigestCounts(0, 0, 4).summary_lines() == ["4 unread notifications"]


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("mixed", [False, True])
async def test_digest_counts_excludes_private_sources(db_session, monkeypatch, mixed):
    from tests.policy_assertions import no_policy_effects
    from tests.private_egress_helpers import prepare_digest_privacy_case

    case = await prepare_digest_privacy_case(db_session, mixed=mixed)
    with no_policy_effects(monkeypatch) as effects:
        counts = await digest_counts(db_session, case.family_id, datetime.date(2026, 11, 1))
    assert counts == (DigestCounts(1, 1, 2) if mixed else DigestCounts(0, 0, 0))
    effects.assert_zero()


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "kind,source_kind",
    [
        ("reminder", "calendar_events"),
        ("adherence_drop", "supplements"),
        ("supply_low", "supplements"),
        ("supply_out", "supplements"),
        ("file_blocked", "documents"),
        ("unknown_clinical", "medical_records"),
    ],
)
@pytest.mark.parametrize("state", ["private", "missing", "pending"])
async def test_notification_counts_resolve_typed_sources(db_session, kind, source_kind, state):

    from tests.private_egress_helpers import source_row

    fam = await _family_with(db_session)
    person = await db_session.scalar(select(FamilyMember).where(FamilyMember.family_id == fam.id))
    sid = await source_row(
        db_session, source_kind, fam.id, person.id, exclude_from_processing=state == "private"
    )
    if state == "pending":
        person.erasure_requested_at = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
    if state == "missing":
        import uuid

        if kind == "reminder":
            sid = None
        else:
            sid = uuid.uuid4()
    db_session.add(
        Notification(
            family_id=fam.id,
            member_id=person.id,
            kind=kind,
            due_on=datetime.date(2026, 11, 1),
            **({"event_id": sid} if kind == "reminder" else {"source_record_id": sid}),
        )
    )
    await db_session.flush()
    assert (await digest_counts(db_session, fam.id, datetime.date(2026, 11, 1))).unread == 0


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("cut", ["private", "unproved_connection", "unproved_link", "disconnected"])
async def test_connected_notification_uses_current_proven_authority(client, monkeypatch, cut):
    from sqlalchemy import update

    from app import db
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.member_link import MemberLink
    from app.models.record import MedicalRecord
    from tests.policy_assertions import no_policy_effects
    from tests.private_egress_helpers import prepare_egress_case

    case = await prepare_egress_case(client, operation="connected_mint", state="public")
    async with db.SessionLocal() as session:
        await session.execute(
            update(Notification)
            .where(Notification.family_id == case.recipient_id)
            .values(read_at=datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC))
        )
        mid = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == case.recipient_id)
        )
        session.add(
            Notification(
                family_id=case.recipient_id,
                member_id=mid,
                kind="family_history",
                source_record_id=case.source_id,
                due_on=datetime.date(2026, 11, 1),
            )
        )
        await session.commit()
        with no_policy_effects(monkeypatch) as effects:
            assert (
                await digest_counts(session, case.recipient_id, datetime.date(2026, 11, 1))
            ).unread == 1
        effects.assert_zero()
        if cut == "private":
            (await session.get(MedicalRecord, case.source_id)).exclude_from_processing = True
        elif cut == "unproved_link":
            (await session.scalar(select(MemberLink))).confirmed_by_user_id = None
        else:
            connection = await session.scalar(select(UnitConnection))
            if cut == "unproved_connection":
                connection.responded_by_user_id = None
            else:
                connection.status = ConnectionStatus.revoked
        await session.commit()
        with no_policy_effects(monkeypatch) as effects:
            assert (
                await digest_counts(session, case.recipient_id, datetime.date(2026, 11, 1))
            ).unread == 0
        effects.assert_zero()


@pytest.mark.asyncio
@pytest.mark.security_foundation
async def test_operational_notices_keep_their_nonclinical_ids(db_session):
    import uuid

    fam = await _family_with(db_session)
    person = await db_session.scalar(select(FamilyMember).where(FamilyMember.family_id == fam.id))
    for kind in ("security", "support", "connection_request", "link_request", "file_blocked"):
        db_session.add(
            Notification(
                family_id=fam.id,
                member_id=person.id,
                kind=kind,
                source_record_id=None if kind == "file_blocked" else uuid.uuid4(),
                due_on=datetime.date(2026, 11, 1),
            )
        )
    db_session.add(
        Notification(
            family_id=fam.id,
            member_id=person.id,
            kind="reminder",
            due_on=datetime.date(2026, 11, 1),
        )
    )
    await db_session.flush()
    assert (await digest_counts(db_session, fam.id, datetime.date(2026, 11, 1))).unread == 5
