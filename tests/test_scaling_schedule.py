"""Scaling regressions for the calendar/reminder subsystem.

Covers: the bounded default window on GET /events, structural expiry + the bounded
read on GET /notifications, the reminder-window SQL pre-filter, the dispatcher's
inline fallback when Redis enqueue fails, and batched audit-log pruning.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.family import Family, FamilyMember
from app.models.schedule import CalendarEvent, EventStatus, EventType, Notification, RecurrenceUnit
from app.security.principal import Principal
from app.services import questionnaire_catalog as qcatalog
from app.services.audit_retention import AUDIT_RETENTION_KEY, prune_audit_log
from app.services.instance_settings import set_setting
from app.services.schedule import (
    SELF_LOG_REMINDER_TYPES,
    advance_due_reminders,
    expire_stale_reminder_notifications,
    families_with_reminder_work,
    generate_due_reminders,
    roll_reminder_forward,
)
from tests.account_acceptance import valid_acceptance
from tests.questionnaire_cases import UNAVAILABLE, unavailable_questionnaire  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("unavailable_questionnaire")]

TODAY = datetime.date.today()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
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
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _date(offset_days: int) -> str:
    return (TODAY + datetime.timedelta(days=offset_days)).isoformat()


async def _create_event(client, token, unit_id, member_id, *, title, offset_days):
    r = await client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": member_id,
            "event_type": "appointment",
            "title": title,
            "scheduled_for": _date(offset_days),
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


# --- helpers for service-level tests (no HTTP) --------------------------------------


async def _seed_family(session) -> tuple[uuid.UUID, uuid.UUID]:
    family = Family(name="Scaling")
    session.add(family)
    await session.flush()
    member = FamilyMember(family_id=family.id, display_name="P")
    session.add(member)
    await session.flush()
    return family.id, member.id


def _event(
    family_id,
    member_id,
    *,
    event_type=EventType.appointment,
    offset_days=0,
    reminder_days_before=7,
    recurring=False,
    questionnaire_key=None,
) -> CalendarEvent:
    return CalendarEvent(
        family_id=family_id,
        member_id=member_id,
        event_type=event_type,
        scheduled_for=TODAY + datetime.timedelta(days=offset_days),
        status=EventStatus.scheduled,
        reminder_days_before=reminder_days_before,
        recurrence_interval=1 if recurring else None,
        recurrence_unit=RecurrenceUnit.day if recurring else None,
        questionnaire_key=questionnaire_key,
        title_ciphertext=b"",
    )


# --- (a) GET /events: bounded default window ----------------------------------------


async def test_far_future_prefilter_checks_one_successor_and_living_roll_is_bounded(
    db_session, monkeypatch
):
    import app.services.schedule as schedule

    family, member = await _seed_family(db_session)
    reminder = _event(family, member, event_type=EventType.measurement, recurring=True)
    reminder.scheduled_for = datetime.date(1900, 1, 1)
    reminder.recurrence_until = datetime.date.max
    reminder.reminder_generated = True
    db_session.add(reminder)
    await db_session.flush()
    steps = 0
    next_date = schedule.next_occurrence_date

    def bounded_next(event):
        nonlocal steps
        steps += 1
        assert steps <= 1000, "living recurrence walk exceeded the existing domain bound"
        return next_date(event)

    monkeypatch.setattr(schedule, "next_occurrence_date", bounded_next)
    assert await schedule.families_with_reminder_work(db_session, TODAY) == {family}
    assert steps == 1  # the tick prefilter never walks the whole until-bounded series
    steps = 0
    successor = schedule._next_occurrence(reminder, datetime.date(1900, 1, 2))
    assert steps == 0  # one construction, no recurrence walk
    assert successor.recurrence_count is None
    assert successor.recurrence_until == datetime.date.max
    assert schedule.roll_reminder_forward(reminder, datetime.date.max) is True
    assert steps == 1000
    assert reminder.scheduled_for == datetime.date(1900, 1, 1) + datetime.timedelta(days=1000)
    assert reminder.recurrence_count is None


async def test_events_default_window_hides_ancient_but_keeps_future(client):
    token, unit_id, self_id = await _ctx(client, "evwin@example.com")
    await _create_event(client, token, unit_id, self_id, title="Ancient", offset_days=-730)
    await _create_event(client, token, unit_id, self_id, title="Recent", offset_days=-10)
    await _create_event(client, token, unit_id, self_id, title="Future", offset_days=400)

    # Default: ~last year + ALL future events; the 2-year-old one is out.
    events = (await client.get(f"/families/{unit_id}/events", headers=_auth(token))).json()
    titles = [e["title"] for e in events]
    assert titles == ["Recent", "Future"]  # ascending, unchanged shape

    # Explicit start is the escape hatch — everything comes back.
    all_events = (
        await client.get(f"/families/{unit_id}/events?start=1900-01-01", headers=_auth(token))
    ).json()
    assert [e["title"] for e in all_events] == ["Ancient", "Recent", "Future"]

    # end bounds the other side.
    past_only = (
        await client.get(
            f"/families/{unit_id}/events?start=1900-01-01&end={_date(0)}", headers=_auth(token)
        )
    ).json()
    assert [e["title"] for e in past_only] == ["Ancient", "Recent"]


async def test_events_limit_returns_most_recent_ascending(client):
    token, unit_id, self_id = await _ctx(client, "evlim@example.com")
    await _create_event(client, token, unit_id, self_id, title="Old", offset_days=-30)
    await _create_event(client, token, unit_id, self_id, title="Mid", offset_days=-5)
    await _create_event(client, token, unit_id, self_id, title="Next", offset_days=5)

    events = (await client.get(f"/families/{unit_id}/events?limit=2", headers=_auth(token))).json()
    # The MOST RECENT two (never the oldest), still in ascending order.
    assert [e["title"] for e in events] == ["Mid", "Next"]


# --- (b) notifications: structural expiry + bounded read -----------------------------


async def test_expiry_deletes_stale_reminders_but_never_unread_alerts(db_session):
    family_id, member_id = await _seed_family(db_session)

    # A recurring measurement reminder with a past-due notification (already invisible
    # to the read path) — expired.
    meas = _event(
        family_id, member_id, event_type=EventType.measurement, offset_days=0, recurring=True
    )
    db_session.add(meas)
    # An appointment reminder acknowledged 3 days ago (invisible 24h after read) — expired.
    appt_read = _event(family_id, member_id, offset_days=-2)
    db_session.add(appt_read)
    # An appointment reminder that is past due but UNREAD — still surfaces as overdue,
    # must NOT be expired.
    appt_unread = _event(family_id, member_id, offset_days=-2)
    db_session.add(appt_unread)
    await db_session.flush()

    yesterday = TODAY - datetime.timedelta(days=1)
    db_session.add(
        Notification(
            family_id=family_id,
            kind="reminder",
            event_id=meas.id,
            member_id=member_id,
            due_on=yesterday,
        )
    )
    db_session.add(
        Notification(
            family_id=family_id,
            kind="reminder",
            event_id=appt_read.id,
            member_id=member_id,
            due_on=yesterday,
            read_at=datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=3),
        )
    )
    db_session.add(
        Notification(
            family_id=family_id,
            kind="reminder",
            event_id=appt_unread.id,
            member_id=member_id,
            due_on=yesterday,
        )
    )
    # An UNREAD family_history nudge — non-reminder kinds are never auto-deleted.
    db_session.add(
        Notification(
            family_id=family_id, kind="family_history", member_id=member_id, due_on=yesterday
        )
    )
    await db_session.flush()

    deleted = await expire_stale_reminder_notifications(db_session, family_id, TODAY)
    assert deleted == 2
    remaining = list((await db_session.execute(select(Notification))).scalars())
    kinds = {(n.kind, n.event_id) for n in remaining}
    assert ("family_history", None) in kinds  # survived
    assert ("reminder", appt_unread.id) in kinds  # unread overdue appointment survived
    assert all(n.event_id != meas.id for n in remaining)
    assert all(n.event_id != appt_read.id for n in remaining)


async def test_expiry_runs_in_bounded_batches(db_session):
    family_id, member_id = await _seed_family(db_session)
    meas = _event(
        family_id, member_id, event_type=EventType.measurement, offset_days=0, recurring=True
    )
    db_session.add(meas)
    await db_session.flush()
    for i in range(5):
        db_session.add(
            Notification(
                family_id=family_id,
                kind="reminder",
                event_id=meas.id,
                member_id=member_id,
                due_on=TODAY - datetime.timedelta(days=i + 1),
            )
        )
    await db_session.flush()

    # max_batches caps the work per call; the rest goes next tick.
    assert (
        await expire_stale_reminder_notifications(
            db_session, family_id, TODAY, batch_size=2, max_batches=2
        )
        == 4
    )
    assert (
        await expire_stale_reminder_notifications(
            db_session, family_id, TODAY, batch_size=2, max_batches=2
        )
        == 1
    )


async def test_notifications_read_respects_limit_and_lookback(client):
    token, unit_id, self_id = await _ctx(client, "notiflim@example.com")
    import app.db as _db
    from app.api.schedule import _NOTIFICATIONS_LIMIT

    fid = uuid.UUID(unit_id)
    mid = uuid.UUID(self_id)
    async with _db.SessionLocal() as session:
        # One stale alert outside the 30-day lookback (unread — kept in the DB, but no
        # longer surfaced by the bounded read).
        session.add(
            Notification(
                family_id=fid,
                kind="family_history",
                member_id=mid,
                due_on=TODAY - datetime.timedelta(days=40),
            )
        )
        for _ in range(_NOTIFICATIONS_LIMIT + 5):
            session.add(
                Notification(family_id=fid, kind="family_history", member_id=mid, due_on=TODAY)
            )
        await session.commit()

    out = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    assert len(out) == _NOTIFICATIONS_LIMIT  # capped
    assert all(n["due_on"] == TODAY.isoformat() for n in out)  # the 40-day-old one is out


# --- (c) generate_due_reminders: far-future events stay untouched --------------------


async def test_generate_due_reminders_skips_far_future_events(db_session):
    family_id, member_id = await _seed_family(db_session)
    near = _event(family_id, member_id, offset_days=10, reminder_days_before=14)
    far = _event(family_id, member_id, offset_days=200, reminder_days_before=7)
    # Far out, but a huge reminder window (> the 60-day scan horizon) — must still fire.
    far_big_window = _event(family_id, member_id, offset_days=200, reminder_days_before=250)
    db_session.add_all([near, far, far_big_window])
    await db_session.flush()

    created = await generate_due_reminders(
        db_session, family_id, TODAY, Principal.worker("reminders")
    )
    assert {n.event_id for n in created} == {near.id, far_big_window.id}
    await db_session.refresh(far)
    assert far.reminder_generated is False  # untouched, not consumed


async def test_families_with_reminder_work_prefilter(db_session):
    family_id, member_id = await _seed_family(db_session)
    # Only a far-future event with a default window: no work — the tick skips the family.
    far = _event(family_id, member_id, offset_days=200, reminder_days_before=7)
    db_session.add(far)
    await db_session.flush()
    assert await families_with_reminder_work(db_session, TODAY) == set()

    # An event inside its reminder window makes the family show up.
    db_session.add(_event(family_id, member_id, offset_days=3, reminder_days_before=7))
    await db_session.flush()
    assert await families_with_reminder_work(db_session, TODAY) == {family_id}


@pytest.mark.parametrize("questionnaire_key", [UNAVAILABLE, "retired_questionnaire"])
async def test_prefilter_skips_dormant_assessment_generation(
    db_session, monkeypatch, questionnaire_key
):
    family_id, member_id = await _seed_family(db_session)
    db_session.add(
        _event(
            family_id,
            member_id,
            event_type=EventType.assessment,
            questionnaire_key=questionnaire_key,
        )
    )
    await db_session.flush()
    assert await families_with_reminder_work(db_session, TODAY) == set()
    if questionnaire_key == UNAVAILABLE:
        monkeypatch.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        assert await families_with_reminder_work(db_session, TODAY) == {family_id}


@pytest.mark.parametrize(
    "event_type, questionnaire_key",
    [
        (EventType.appointment, UNAVAILABLE),
        (EventType.assessment, None),
        (EventType.assessment, "phq9"),
    ],
)
async def test_prefilter_keeps_active_and_keyless_reminder_generation(
    db_session, event_type, questionnaire_key
):
    family_id, member_id = await _seed_family(db_session)
    due = _event(family_id, member_id, event_type=event_type, questionnaire_key=questionnaire_key)
    db_session.add(due)
    await db_session.flush()
    assert await families_with_reminder_work(db_session, TODAY) == {family_id}
    created = await generate_due_reminders(
        db_session, family_id, TODAY, Principal.worker("reminders")
    )
    assert [n.event_id for n in created] == [due.id]
    assert due.reminder_generated is True


async def test_generator_does_not_load_dormant_assessment_events(db_session, monkeypatch):
    family_id, member_id = await _seed_family(db_session)
    active_events = [
        _event(family_id, member_id, event_type=EventType.assessment, questionnaire_key=key)
        for key in (None, "phq9")
    ] + [_event(family_id, member_id)]
    retired = _event(
        family_id, member_id, event_type=EventType.assessment, questionnaire_key=UNAVAILABLE
    )
    unknown = _event(
        family_id,
        member_id,
        event_type=EventType.assessment,
        questionnaire_key="retired_questionnaire",
    )
    db_session.add_all([*active_events, retired, unknown])
    await db_session.flush()
    active_ids = {e.id for e in active_events}
    retired_id = retired.id
    # Observe real ORM loads after clearing the seed objects. Disabled rows must never be
    # loaded by the generator's locking SELECT, even though the in-loop guard also skips them.
    db_session.expunge_all()
    loaded_ids = set()

    def loaded(row, _context):
        loaded_ids.add(row.id)

    sqlalchemy_event.listen(CalendarEvent, "load", loaded)
    try:
        created = await generate_due_reminders(
            db_session, family_id, TODAY, Principal.worker("reminders")
        )
        assert loaded_ids == active_ids
        assert {n.event_id for n in created} == active_ids
        loaded_ids.clear()
        monkeypatch.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        resumed = await generate_due_reminders(
            db_session, family_id, TODAY, Principal.worker("reminders")
        )
        assert loaded_ids == {retired_id}
        assert [n.event_id for n in resumed] == [retired_id]
    finally:
        sqlalchemy_event.remove(CalendarEvent, "load", loaded)


async def test_prefilter_sees_overdue_selflog_and_stale_notifications(db_session):
    family_id, member_id = await _seed_family(db_session)
    # An overdue recurring self-log reminder to roll forward.
    overdue = _event(
        family_id, member_id, event_type=EventType.supplement, offset_days=-1, recurring=True
    )
    overdue.reminder_generated = True  # not the generate arm — the roll arm must match
    db_session.add(overdue)
    await db_session.flush()
    assert family_id in await families_with_reminder_work(db_session, TODAY)


async def test_prefilter_checks_only_until_bounded_tuples_without_loading_events(
    db_session, monkeypatch
):
    import app.services.schedule as schedule

    unbounded_family, unbounded_member = await _seed_family(db_session)
    bounded_family, bounded_member = await _seed_family(db_session)
    ended_family, ended_member = await _seed_family(db_session)
    for count, unit in (
        (None, RecurrenceUnit.day),
        (2, RecurrenceUnit.day),
        (3, RecurrenceUnit.week),
    ):
        reminder = _event(
            unbounded_family, unbounded_member, event_type=EventType.measurement, recurring=True
        )
        reminder.scheduled_for = datetime.date(2026, 10, 5)
        reminder.recurrence_count = count
        reminder.recurrence_unit = unit
        reminder.reminder_generated = True
        db_session.add(reminder)
    for until in (datetime.date(2026, 10, 6), datetime.date(2026, 10, 7)):
        reminder = _event(
            bounded_family, bounded_member, event_type=EventType.measurement, recurring=True
        )
        reminder.scheduled_for = datetime.date(2026, 10, 5)  # Monday
        reminder.recurrence_unit = RecurrenceUnit.week
        reminder.recurrence_weekdays = "0,2,4"  # next occurrence is Wednesday, not Tuesday
        reminder.recurrence_until = until
        reminder.reminder_generated = True
        db_session.add(reminder)
    for count, unit in ((1, RecurrenceUnit.day), (None, None)):
        reminder = _event(
            ended_family, ended_member, event_type=EventType.measurement, recurring=True
        )
        reminder.scheduled_for = datetime.date(2026, 10, 5)
        reminder.recurrence_count = count
        reminder.recurrence_unit = unit
        reminder.reminder_generated = True
        db_session.add(reminder)
    await db_session.flush()
    db_session.expunge_all()
    loaded_ids = []
    checked = []
    next_date = schedule.next_occurrence_date

    def loaded(row, _context):
        loaded_ids.append(row.id)

    def checked_next_date(row):
        checked.append((row.family_id, row.recurrence_until, isinstance(row, CalendarEvent)))
        return next_date(row)

    monkeypatch.setattr(schedule, "next_occurrence_date", checked_next_date)
    sqlalchemy_event.listen(CalendarEvent, "load", loaded)
    try:
        assert await families_with_reminder_work(db_session, datetime.date(2026, 10, 6)) == {
            unbounded_family,
            bounded_family,
        }
    finally:
        sqlalchemy_event.remove(CalendarEvent, "load", loaded)
    assert loaded_ids == []
    assert sorted(checked) == [
        (bounded_family, datetime.date(2026, 10, 6), False),
        (bounded_family, datetime.date(2026, 10, 7), False),
    ]


@pytest.mark.parametrize(
    "scheduled_for, unit, weekdays, until, count, next_date",
    [
        ("2026-10-10", "day", None, "2026-10-10", None, None),
        ("2026-10-10", "day", None, None, 1, None),
        ("2026-10-10", "day", None, None, 2, "2026-10-11"),
        ("2026-10-10", "day", None, "2026-10-11", None, "2026-10-11"),
        ("2026-10-05", "week", None, "2026-10-11", None, None),
        ("2026-10-05", "week", "0,2,4", "2026-10-06", None, None),
        ("2026-01-31", "month", None, "2026-02-27", None, None),
        ("2026-01-31", "month", None, "2026-02-28", None, "2026-02-28"),
        ("2024-02-29", "year", None, "2025-02-27", None, None),
    ],
)
async def test_prefilter_and_roll_agree_on_series_end(
    db_session, scheduled_for, unit, weekdays, until, count, next_date
):
    family_id, member_id = await _seed_family(db_session)
    reminder = _event(family_id, member_id, event_type=EventType.measurement, recurring=True)
    reminder.scheduled_for = datetime.date.fromisoformat(scheduled_for)
    reminder.recurrence_unit = RecurrenceUnit(unit)
    reminder.recurrence_weekdays = weekdays
    reminder.recurrence_until = datetime.date.fromisoformat(until) if until else None
    reminder.recurrence_count = count
    reminder.reminder_generated = True  # isolate the roll arm
    db_session.add(reminder)
    await db_session.flush()
    today = reminder.scheduled_for + datetime.timedelta(days=1)
    now = datetime.datetime.combine(today, datetime.time(12), tzinfo=datetime.UTC)

    assert await families_with_reminder_work(db_session, today, now) == (
        {family_id} if next_date else set()
    )
    assert await advance_due_reminders(
        db_session, family_id, today, SELF_LOG_REMINDER_TYPES, now=now
    ) is bool(next_date)
    assert reminder.scheduled_for.isoformat() == (next_date or scheduled_for)
    if next_date is None:
        assert reminder.reminder_generated is True


@pytest.mark.parametrize(
    "zone, scheduled_for, until, selected",
    [
        ("America/Los_Angeles", "2026-10-11", None, False),
        ("America/Los_Angeles", "2026-10-10", "2026-10-10", False),
        ("America/Los_Angeles", "2026-10-10", "2026-10-11", True),
        ("Australia/Sydney", "2026-10-12", "2026-10-12", False),
        ("Australia/Sydney", "2026-10-12", "2026-10-13", True),
    ],
)
async def test_prefilter_ended_series_uses_local_day(
    db_session, zone, scheduled_for, until, selected
):
    family_id, member_id = await _seed_family(db_session)
    reminder = _event(family_id, member_id, event_type=EventType.supplement, recurring=True)
    reminder.timezone = zone
    reminder.scheduled_for = datetime.date.fromisoformat(scheduled_for)
    reminder.recurrence_until = datetime.date.fromisoformat(until) if until else None
    reminder.reminder_generated = True
    db_session.add(reminder)
    await db_session.flush()
    hour = 1 if zone == "America/Los_Angeles" else 23
    now = datetime.datetime(2026, 10, 12, hour, tzinfo=datetime.UTC)
    assert await families_with_reminder_work(db_session, now.date(), now) == (
        {family_id} if selected else set()
    )
    assert (
        await advance_due_reminders(
            db_session, family_id, now.date(), SELF_LOG_REMINDER_TYPES, now=now
        )
        is selected
    )


async def test_living_reminder_consumes_count_and_stops_on_last_occurrence(db_session):
    family_id, member_id = await _seed_family(db_session)
    reminder = _event(
        family_id, member_id, event_type=EventType.measurement, offset_days=-5, recurring=True
    )
    reminder.recurrence_count = 3
    db_session.add(reminder)
    await db_session.flush()

    assert roll_reminder_forward(reminder, TODAY) is True
    assert reminder.scheduled_for == TODAY - datetime.timedelta(days=3)
    assert reminder.recurrence_count == 1
    reminder.reminder_generated = True
    await db_session.flush()
    assert await families_with_reminder_work(db_session, TODAY) == set()
    assert roll_reminder_forward(reminder, TODAY) is False
    assert reminder.reminder_generated is True


@pytest.mark.pg
@pytest.mark.parametrize(
    "outcome", [EventStatus.completed, EventStatus.cancelled, EventStatus.missed]
)
async def test_resolved_unread_reminder_expiry_on_postgres(pg_client, outcome):
    import app.db as db
    from app.services.digest import digest_counts

    async with db.SessionLocal() as session:
        family_id, member_id = await _seed_family(session)
        resolved = _event(family_id, member_id, offset_days=3)
        resolved.status = outcome
        resolved.reminder_generated = True
        session.add(resolved)
        await session.flush()
        session.add(
            Notification(
                family_id=family_id,
                member_id=member_id,
                event_id=resolved.id,
                due_on=resolved.scheduled_for,
            )
        )
        await session.flush()
        assert (await digest_counts(session, family_id, TODAY)).unread == 1
        assert family_id in await families_with_reminder_work(session, TODAY)
        assert await expire_stale_reminder_notifications(session, family_id, TODAY) == 1
        assert (await digest_counts(session, family_id, TODAY)).unread == 0
        assert family_id not in await families_with_reminder_work(session, TODAY)


@pytest.mark.pg
async def test_reminder_prefilter_series_ends_on_postgres(pg_client):
    import app.db as _db

    now = datetime.datetime(2026, 10, 12, 1, tzinfo=datetime.UTC)
    async with _db.SessionLocal() as session:
        families = set()
        selected = set()
        for until, count, zone, expected in (
            (datetime.date(2026, 10, 10), None, None, False),
            (None, 1, None, False),
            (None, 2, None, True),
            (datetime.date(2026, 10, 11), None, None, True),
            (datetime.date(2026, 10, 10), None, "America/Los_Angeles", False),
            (datetime.date(2026, 10, 11), None, "America/Los_Angeles", True),
        ):
            family_id, member_id = await _seed_family(session)
            families.add(family_id)
            if expected:
                selected.add(family_id)
            reminder = _event(
                family_id, member_id, event_type=EventType.measurement, recurring=True
            )
            reminder.scheduled_for = datetime.date(2026, 10, 10)
            reminder.recurrence_until = until
            reminder.recurrence_count = count
            reminder.timezone = zone
            reminder.reminder_generated = True
            session.add(reminder)
        await session.flush()
        assert await families_with_reminder_work(session, now.date(), now) & families == selected
        for family_id in families:
            assert await advance_due_reminders(
                session, family_id, now.date(), SELF_LOG_REMINDER_TYPES, now=now
            ) is (family_id in selected)


# --- (d) dispatcher: enqueue failure degrades inline, never fails the write ----------


class _FailingPool:
    async def enqueue_job(self, *args, **kwargs):
        raise ConnectionError("redis down")


async def test_record_create_and_upload_survive_enqueue_failure(client):
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import ArqDispatcher

    token, unit_id, self_id = await _ctx(client, "fallback@example.com")
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(_FailingPool())

    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "condition",
            "title": "Hypertension",
            "occurred_on": "2026-01-01",
            "is_hereditary": True,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text  # Redis blip ≠ failed write

    up = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("note.txt", b"bp 120/80", "text/plain")},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    # The upload stored ONE durable queued parse job (the Redis wake-up is advisory),
    # so a failed enqueue leaves it pending, not lost; the queue drain then parses it.
    import app.db as _db
    from app.services import ai_queue

    doc = up.json()[0]
    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert next(d for d in listed if d["id"] == doc["id"])["parse_status"] == "pending"
    assert await ai_queue.process_next_ai_job(_db.SessionLocal) is True
    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    parsed = next(d for d in listed if d["id"] == doc["id"])
    assert parsed["parse_status"] in ("parsed", "skipped")


# --- (e) audit retention: batched prune ----------------------------------------------


async def _add_audit(session, action: AuditAction, age_days: int) -> None:
    row = AuditLog(actor_type=ActorType.user, actor_id="u", action=action)
    session.add(row)
    await session.flush()
    row.created_at = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC) - datetime.timedelta(
        days=age_days
    )
    await session.flush()


async def test_prune_audit_log_batches_and_preserves_exemptions(db_session):
    for _ in range(5):
        await _add_audit(db_session, AuditAction.record_read, age_days=400)
    await _add_audit(db_session, AuditAction.login, age_days=400)  # security-exempt
    await _add_audit(db_session, AuditAction.record_read, age_days=5)  # recent
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 90, "exempt_security": True})

    # batch_size smaller than the prunable set forces the loop through several batches.
    await db_session.commit()
    deleted = await prune_audit_log(
        db_session, now=datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC), batch_size=2
    )
    assert deleted == 5
    remaining = list((await db_session.execute(select(AuditLog))).scalars())
    actions = {r.action for r in remaining}
    assert AuditAction.login in actions
    assert AuditAction.record_read in actions  # the recent one
    total = int((await db_session.execute(select(func.count()).select_from(AuditLog))).scalar_one())
    assert total == 7  # two retained data rows + request, three batches and completion
    assert sum((row.reason or "").startswith("Prune batch completed.") for row in remaining) == 3
