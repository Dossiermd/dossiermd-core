"""Medication schedules and reminders through a portable archive import."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import select, update

import app.db as _appdb
from app.export import portable
from app.models.family import FamilyMember
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement
from app.security.envelope import LockedPrivateEpochError, PrivateSlotUnavailableError
from app.services.schedule import next_occurrence_date
from tests.test_supply_api import _create
from tests.test_supply_portable import (
    _archive,
    _auth,
    _import,
    _register,
    _rewrite_supplements,
)

SCHEDULE = {
    "pattern": "weekdays",
    "weekdays": [0, 2, 4],
    "slots": [{"time": "08:00", "label": "morning"}, {"time": "21:00", "label": "night"}],
    "remind": True,
    "tz": "Europe/London",
}


async def _rows(unit_id: str) -> tuple[list[Supplement], list[CalendarEvent]]:
    async with _appdb.SessionLocal() as s:
        supps = list(await s.scalars(select(Supplement)))
        events = list(
            await s.scalars(select(CalendarEvent).where(CalendarEvent.supplement_id.isnot(None)))
        )
    mine = [x for x in supps if str(x.family_id) == unit_id]
    return mine, [e for e in events if str(e.family_id) == unit_id]


async def _exported(client, email: str, *, birth_date: str | None = None, **body):
    """(token, unit id, member id, archive) of a family with one reminding medication."""
    token, unit, me, _ = await _register(client, email)
    if birth_date:
        resp = await client.patch(
            f"/families/{unit}/members/{me}",
            json={"display_name": "Alex", "birth_date": birth_date},
            headers=_auth(token),
        )
        assert resp.status_code == 200, resp.text
    made = await _create(
        client, token, unit, me, **{"name": "Alendronate", "schedule": SCHEDULE} | body
    )
    assert made.status_code == 201, made.text
    return token, unit, me, await _archive(client, token, unit)


async def _imported_counts(client, token, unit, archive) -> dict[str, int]:
    resp = await _import(client, token, unit, archive)
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["counts"]


@pytest.mark.asyncio
async def test_archive_schedule_loses_only_an_unknown_zone(client):
    *_, archive = await _exported(client, "zone@example.com")
    archive = _rewrite_supplements(archive, lambda row: row["schedule"].update(tz="Mars/Olympus"))
    token, unit, _, _ = await _register(client, "zone2@example.com")
    counts = await _imported_counts(client, token, unit, archive)
    assert (counts["schedule_zones_dropped"], counts["schedules_unreadable"]) == (1, 0)
    (supp,), events = await _rows(unit)
    kept = supp.schedule
    assert (kept["pattern"], kept["weekdays"], kept["tz"]) == ("weekdays", [0, 2, 4], None)
    assert (kept["slots"], kept["remind"]) == (SCHEDULE["slots"], True)
    assert supp.frequency == "custom"
    assert sorted(e.scheduled_time for e in events) == ["08:00", "21:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("schedule", [{"pattern": "lunar"}, None, "weekly", [1]])
async def test_an_unreadable_custom_schedule_is_kept_and_reported(client, schedule):
    *_, archive = await _exported(client, "lost@example.com")
    archive = _rewrite_supplements(archive, lambda row: row.update(schedule=schedule))
    token, unit, _, _ = await _register(client, "lost2@example.com")
    counts = await _imported_counts(client, token, unit, archive)
    assert (counts["supplements"], counts["schedules_unreadable"]) == (1, 1)
    (supp,), events = await _rows(unit)
    assert (supp.schedule["pattern"], supp.active, events) == ("as_needed", True, [])


@pytest.mark.asyncio
async def test_an_archive_without_schedules_uses_the_frequency_and_reports_nothing(client):
    *_, archive = await _exported(client, "old@example.com")
    archive = _rewrite_supplements(
        archive, lambda row: row.update(schedule=None, frequency="twice_daily")
    )
    token, unit, _, _ = await _register(client, "old2@example.com")
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["schedules_unreadable"] == 0
    (supp,), _ = await _rows(unit)
    assert (supp.schedule["pattern"], len(supp.schedule["slots"])) == ("daily", 2)


@pytest.mark.asyncio
async def test_reimport_of_the_same_supplement_does_not_double_its_reminders(client):
    token, unit, me, archive = await _exported(client, "again@example.com")
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == 1
    supps, events = await _rows(unit)
    assert len(supps) == 2 and len(events) == 2
    copy = next(s for s in supps if str(s.member_id) != me)
    assert {str(e.member_id) for e in events} == {me}
    # The copy says its reminders are off and keeps its times, so they can be turned on.
    assert copy.active and copy.schedule["remind"] is False
    assert copy.schedule["slots"] == SCHEDULE["slots"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("born", "events"), [("1980-02-03", 2), ("1980-02-04", 4)])
async def test_a_person_from_another_family_matches_on_name_and_birth_date(client, born, events):
    *_, archive = await _exported(client, "one@example.com", birth_date="1980-02-03")
    token, unit, *_ = await _exported(client, "two@example.com", birth_date=born)
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == (1 if events == 2 else 0)
    assert len((await _rows(unit))[1]) == events


@pytest.mark.asyncio
async def test_a_daily_reminder_added_on_another_day_is_still_the_same(client):
    token, unit, _, archive = await _exported(
        client, "daily@example.com", schedule=SCHEDULE | {"pattern": "daily"}
    )

    def earlier(row):
        row["started_on"] = row["schedule"]["anchor_date"] = "2020-01-01"

    counts = await _imported_counts(client, token, unit, _rewrite_supplements(archive, earlier))
    assert counts["duplicate_reminders_off"] == 1
    assert len((await _rows(unit))[1]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["being erased", "reminds days ahead", "moved", "postponed", "deceased"]
)
async def test_a_reminder_that_will_not_come_does_not_silence_the_copy(client, case):
    token, unit, me, archive = await _exported(client, "gone@example.com")
    async with _appdb.SessionLocal() as s:
        if case == "being erased":
            person = await s.get(FamilyMember, uuid.UUID(me))
            person.erasure_requested_at = dt.datetime.now(dt.UTC)
        elif case == "deceased":
            person = await s.get(FamilyMember, uuid.UUID(me))
            person.is_deceased = True
        elif case == "postponed":
            for event in await s.scalars(select(CalendarEvent)):
                event.scheduled_for += dt.timedelta(weeks=5)
        elif case == "reminds days ahead":
            await s.execute(update(CalendarEvent).values(reminder_days_before=2))
        else:
            await s.execute(
                update(CalendarEvent)
                .where(CalendarEvent.scheduled_time == "21:00")
                .values(scheduled_time="23:00")
            )
        await s.commit()
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == 0
    assert len((await _rows(unit))[1]) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pattern",
    [
        {"pattern": "daily"},
        {"pattern": "weekdays", "every": 2},
        {"pattern": "interval", "every": 3},
        {"pattern": "monthly", "month_day": min(dt.date.today().day, 28), "every": 2},
        {"pattern": "cycle", "cycle_on": 2, "cycle_off": 3},
    ],
)
async def test_every_pattern_matches_after_doses_moved_its_events_on(client, pattern):
    token, unit, _, archive = await _exported(
        client, "pattern@example.com", schedule=SCHEDULE | pattern
    )
    before = len((await _rows(unit))[1])
    async with _appdb.SessionLocal() as s:
        for event in await s.scalars(select(CalendarEvent)):
            if event.scheduled_for <= dt.datetime.now(dt.UTC).date():
                event.scheduled_for = next_occurrence_date(event)
        await s.commit()
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == 1
    assert len((await _rows(unit))[1]) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(("days", "off"), [(1, 1), (-1, 0)])
async def test_a_short_course_counts_only_the_reminders_before_its_end(client, days, off):
    today = dt.datetime.now(dt.UTC).date()
    token, unit, _, archive = await _exported(
        client,
        "course@example.com",
        schedule=SCHEDULE | {"pattern": "cycle", "cycle_on": 10, "cycle_off": 7, "tz": "UTC"},
        is_course=True,
        started_on=(today - dt.timedelta(days=5)).isoformat(),
        ended_on=(today + dt.timedelta(days=days)).isoformat(),
    )
    before = len((await _rows(unit))[1])
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == off
    assert len((await _rows(unit))[1]) == before


@pytest.mark.asyncio
async def test_an_item_without_a_stored_schedule_still_counts(client):
    token, unit, _, archive = await _exported(
        client, "legacy@example.com", schedule=SCHEDULE | {"weekdays": [2]}
    )
    async with _appdb.SessionLocal() as s:
        await s.execute(update(Supplement).values(schedule=None))
        await s.execute(update(CalendarEvent).values(recurrence_weekdays=None))
        await s.commit()
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PrivateSlotUnavailableError, LockedPrivateEpochError])
async def test_a_locked_private_item_does_not_stop_the_import(client, monkeypatch, error):
    token, unit, _, archive = await _exported(client, "locked@example.com")

    def locked(*_):
        raise error("locked")

    monkeypatch.setattr(portable, "decrypt_payload", locked)
    counts = await _imported_counts(client, token, unit, archive)
    assert (counts["supplements"], counts["duplicate_reminders_off"]) == (1, 0)


@pytest.mark.asyncio
async def test_an_unknown_zone_becomes_the_importers_own(client):
    *_, archive = await _exported(client, "travel@example.com")
    archive = _rewrite_supplements(archive, lambda row: row["schedule"].update(tz="Mars/Olympus"))
    token, unit, _, _ = await _register(client, "travel2@example.com")
    resp = await client.patch("/me", json={"timezone": "Asia/Tokyo"}, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    await _imported_counts(client, token, unit, archive)
    (supp,), events = await _rows(unit)
    assert supp.schedule["tz"] == "Asia/Tokyo"
    assert {e.timezone for e in events} == {"Asia/Tokyo"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        lambda row: row["schedule"]["slots"][0].update(time="09:00"),
        lambda row: row.update(name="Ibandronate"),
        lambda row: row.update(dose=75, dose_unit="mcg"),
        lambda row: row.update(exclude_from_processing=not row["exclude_from_processing"]),
        lambda row: row.update(started_on="2999-01-01"),
        lambda row: row["schedule"].update(tz="America/New_York"),
    ],
)
async def test_a_reminder_that_differs_is_kept(client, edit):
    token, unit, _, archive = await _exported(client, "differs@example.com")
    counts = await _imported_counts(client, token, unit, _rewrite_supplements(archive, edit))
    assert counts["duplicate_reminders_off"] == 0
    assert len((await _rows(unit))[1]) == 4


@pytest.mark.asyncio
async def test_a_stopped_supplement_does_not_silence_its_copy(client):
    token, unit, me, archive = await _exported(client, "stopped@example.com")
    (supp,), _ = await _rows(unit)
    resp = await client.patch(
        f"/families/{unit}/supplements/{supp.id}", json={"active": False}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    counts = await _imported_counts(client, token, unit, archive)
    assert counts["duplicate_reminders_off"] == 0
    _, events = await _rows(unit)
    assert len(events) == 2 and me not in {str(e.member_id) for e in events}
