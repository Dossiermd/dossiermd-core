"""Adherence leaves out pauses, days under an older schedule and a dose still due today."""

import datetime
import io
import json
import uuid
import zipfile

import pytest

import app.db as db
from app.models.supplement import Supplement, SupplementSpan
from app.schemas import DoseSchedule
from app.security.principal import Principal
from app.services.caregiver import _recent_adherence, find_adherence_drops
from app.services.supplement import _availability, compute_adherence, spans_by_supplement
from tests.recent_auth_cases import proof_headers
from tests.test_labs import _auth, _ctx
from tests.test_regimen_history import _clock

TODAY = datetime.date(2026, 10, 30)


def _ago(days: int) -> datetime.date:
    return TODAY - datetime.timedelta(days=days)


def _supp(started_ago: int, schedule: dict, **fields) -> Supplement:
    return Supplement(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        kind="medication",
        active=True,
        frequency="custom",
        started_on=_ago(started_ago),
        schedule=schedule,
        payload_ciphertext=b"",
        **fields,
    )


def _slots(n: int) -> dict:
    return {"pattern": "daily", "slots": [{"time": f"{8 + 4 * i:02d}:00"} for i in range(n)]}


def _span(first_ago: int, last_ago: int | None) -> SupplementSpan:
    return SupplementSpan(
        started_on=_ago(first_ago), ended_on=None if last_ago is None else _ago(last_ago)
    )


def test_a_pause_is_not_missed():
    supp = _supp(29, _slots(1))
    # Days 1 to 5 and 20 to 30 of the window, every dose taken.
    spans = [_span(29, 25), _span(10, None)]
    taken = {_ago(n): 1 for n in [*range(25, 30), *range(11)]}
    assert compute_adherence(supp, taken, TODAY, spans=spans) == 1.0
    # A dose logged during the pause makes up for none missed outside it.
    del taken[_ago(3)]
    taken[_ago(15)] = 1
    assert compute_adherence(supp, taken, TODAY, spans=spans) == pytest.approx(15 / 16)
    # The minimum history applies to the days left: two of them give no figure.
    assert compute_adherence(supp, taken, TODAY, spans=[_span(29, 28)]) is None
    # A stop and a restart on one day count that day once.
    both = [_span(29, 10), _span(10, None)]
    assert compute_adherence(supp, {_ago(n): 1 for n in range(30)}, TODAY, spans=both) == 1.0
    # Without period rows, the item's own dates decide.
    assert compute_adherence(supp, taken, TODAY, spans=()) == pytest.approx(16 / 30)


@pytest.mark.parametrize(
    "started, schedule, taken, want",
    [
        (2, _slots(1), {2: 1, 1: 1}, None),
        (2, _slots(1), {2: 1, 1: 1, 0: 1}, 1.0),
        (12, {**_slots(1), "pattern": "interval", "every": 6}, {12: 1, 6: 1}, None),
        (3, _slots(1), {3: 1, 2: 1}, 2 / 3),  # yesterday's missed dose counts
        (3, _slots(2), {3: 2, 2: 2, 1: 2, 0: 1}, 1.0),  # the evening dose is still to come
        (3, _slots(2), {3: 2, 2: 1, 1: 2, 0: 1}, 6 / 7),
    ],
    ids=["third-day", "third-day-taken", "every-6-days", "yesterday", "half-day", "half-day-miss"],
)
def test_a_dose_still_due_today_is_not_missed(started, schedule, taken, want):
    supp = _supp(started, {"anchor_date": _ago(started).isoformat(), **schedule})
    counts = {_ago(n): c for n, c in taken.items()}
    got = compute_adherence(supp, counts, TODAY, spans=())
    assert got == (None if want is None else pytest.approx(want))


async def _item(client, email: str, schedule: dict, monkeypatch, start: str):
    token, family, member = await _ctx(client, email)
    _clock(monkeypatch, start)
    created = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic", "started_on": start, "schedule": schedule},
    )
    assert created.status_code == 201, created.text
    return token, family, created.json()["id"]


async def _log(client, token, family, sid, days: dict[datetime.date, int]) -> None:
    for day, n in days.items():
        for _ in range(n):
            logged = await client.post(
                f"/families/{family}/supplements/{sid}/log",
                headers=_auth(token),
                json={"taken_on": day.isoformat()},
            )
            assert logged.status_code == 201, logged.text


async def _patch(client, token, family, sid, **fields) -> dict:
    edited = await client.patch(
        f"/families/{family}/supplements/{sid}", headers=_auth(token), json=fields
    )
    assert edited.status_code == 200, edited.text
    return edited.json()


@pytest.mark.asyncio
async def test_a_more_frequent_schedule_is_scored_from_the_change(client, monkeypatch):
    start = _ago(40)
    token, family, sid = await _item(
        client, "more-often@example.com", _slots(1), monkeypatch, start.isoformat()
    )
    # Once a day until the change 10 days ago, twice a day since, every dose taken.
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(10, 41)})
    _clock(monkeypatch, _ago(10).isoformat())
    changed = await _patch(client, token, family, sid, schedule=_slots(2))
    assert changed["schedule_from"] == _ago(9).isoformat()
    # No figure until enough of the new schedule has passed, and the wait says when.
    assert changed["adherence_30d"] is None
    assert changed["adherence_availability"]["status"] == "waiting"
    _clock(monkeypatch, TODAY.isoformat())
    await _log(client, token, family, sid, {_ago(n): 2 for n in range(10)})
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        recent = await _recent_adherence(session, [supp], TODAY, None, 14, 28)
        assert recent[supp.id][1:] == (1.0, 14, 10)
    # A new reminder time changes no dose, so the history stays.
    times = {"pattern": "daily", "slots": [{"time": "09:00"}, {"time": "21:00"}]}
    same = await _patch(client, token, family, sid, schedule=times)
    assert same["schedule_from"] == _ago(9).isoformat()
    assert same["adherence_30d"] == 1.0
    assert same["adherence_availability"]["status"] == "available"


@pytest.mark.asyncio
async def test_a_less_frequent_schedule_does_not_borrow_older_doses(client, monkeypatch):
    start = _ago(40)
    token, family, sid = await _item(
        client, "less-often@example.com", _slots(1), monkeypatch, start.isoformat()
    )
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(15, 41)})
    _clock(monkeypatch, _ago(14).isoformat())
    weekly = {**_slots(1), "pattern": "weekdays", "weekdays": [_ago(8).weekday()]}
    await _patch(client, token, family, sid, schedule=weekly)
    # Both weekly doses since were missed: too few for a figure, and never 100%.
    _clock(monkeypatch, TODAY.isoformat())
    [row] = (await client.get(f"/families/{family}/supplements", headers=_auth(token))).json()
    assert row["adherence_30d"] is None
    assert row["adherence_availability"]["status"] == "waiting"
    # The archive carries the date, and an import keeps it.
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        [stored] = json.loads(zf.read("data/supplements.json"))
    assert stored["schedule_from"] == _ago(13).isoformat()
    other, unit, _ = await _ctx(client, "less-often-import@example.com")
    imported = await client.post(
        f"/families/{unit}/archive/import",
        headers=_auth(other),
        files={"file": ("a.zip", archive.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    [copy] = (await client.get(f"/families/{unit}/supplements", headers=_auth(other))).json()
    assert copy["schedule_from"] == _ago(13).isoformat()


@pytest.mark.asyncio
async def test_a_correction_on_the_first_day_applies_from_the_start(client, monkeypatch):
    token, family, sid = await _item(
        client, "first-day@example.com", _slots(1), monkeypatch, TODAY.isoformat()
    )
    edited = await _patch(client, token, family, sid, schedule=_slots(2))
    assert edited["schedule_from"] is None


@pytest.mark.asyncio
async def test_an_alert_waits_for_enough_days_since_a_restart(client, monkeypatch):
    token, family, sid = await _item(
        client, "restart-alert@example.com", _slots(1), monkeypatch, _ago(40).isoformat()
    )
    _clock(monkeypatch, _ago(30).isoformat())
    await _patch(client, token, family, sid, active=False)
    _clock(monkeypatch, _ago(4).isoformat())
    await _patch(client, token, family, sid, active=True)
    fid, principal = uuid.UUID(family), Principal.worker("test")
    async with db.SessionLocal() as session:
        # Nothing was taken since, but five days are too few for an alert nobody asked for.
        assert await find_adherence_drops(session, fid, TODAY, principal) == []
        later = TODAY + datetime.timedelta(days=2)
        assert len(await find_adherence_drops(session, fid, later, principal)) == 1


@pytest.mark.asyncio
async def test_undoing_an_edit_the_same_day_gives_the_history_back(client, monkeypatch):
    token, family, sid = await _item(
        client, "undone-edit@example.com", _slots(1), monkeypatch, _ago(40).isoformat()
    )
    _clock(monkeypatch, TODAY.isoformat())
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(1, 41)})
    mistake = await _patch(client, token, family, sid, schedule=_slots(2))
    assert mistake["schedule_from"] == _ago(-1).isoformat()
    # Another wrong value first: the comparison stays with the schedule before the first edit.
    await _patch(client, token, family, sid, schedule=_slots(3))
    undone = await _patch(client, token, family, sid, schedule=_slots(1))
    assert undone["schedule_from"] is None
    assert undone["adherence_30d"] == 1.0
    # On a later day going back is a change like any other.
    await _patch(client, token, family, sid, schedule=_slots(2))
    _clock(monkeypatch, _ago(-3).isoformat())
    later = await _patch(client, token, family, sid, schedule=_slots(1))
    assert later["schedule_from"] == _ago(-4).isoformat()


def _wait(started: int, spans, schedule: dict, on: int, taken: dict[int, int]):
    """The figure and its availability ``on`` days before TODAY."""
    supp = _supp(started, {"anchor_date": _ago(started).isoformat(), **schedule})
    counts = {_ago(n): c for n, c in taken.items()}
    figure = compute_adherence(supp, counts, _ago(on), spans=spans)
    parsed = DoseSchedule.model_validate(supp.schedule)
    return figure, _availability(supp, spans, parsed, _ago(on), figure)


def test_the_promised_day_never_moves():
    promised = {"status": "waiting", "minimum_days": 3, "available_on": _ago(7).isoformat()}
    for on in (10, 9, 8):
        # Every earlier dose is taken; the day's own is still due.
        taken = {n: 1 for n in range(on + 1, 11)}
        assert _wait(10, [_span(10, None)], _slots(1), on, taken) == (None, promised)
    assert _wait(10, [_span(10, None)], _slots(1), 7, {}) == (0.0, {"status": "available"})


def test_the_wait_after_a_pause_counts_the_doses_before_it():
    weekly = {**_slots(1), "pattern": "weekdays", "weekdays": [_ago(29).weekday()]}
    # Paused after 9 days and resumed on day 13: doses were due on days 1 and 8, then on day 15.
    spans = [_span(29, 21), _span(17, None)]
    waiting = {"status": "waiting", "minimum_days": 12, "available_on": _ago(14).isoformat()}
    assert _wait(29, spans, weekly, 17, {}) == (None, waiting)
    assert _wait(29, spans, weekly, 14, {}) == (0.0, {"status": "available"})
    # Still paused: nothing more is coming, so no day is promised.
    assert _wait(29, spans[:1], weekly, 17, {}) == (None, {"status": "too_sparse"})


@pytest.mark.asyncio
@pytest.mark.usefixtures("host_restore_runner")
async def test_a_backup_keeps_a_schedule_change(client, db_session, monkeypatch):
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from tests.restore_helpers import restore_in_scope
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, family, member, recovery = await backup_ctx(client, "backup-change@example.com")
    _clock(monkeypatch, _ago(40).isoformat())
    created = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "name": "Synthetic regimen", "schedule": _slots(1)},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    _clock(monkeypatch, TODAY.isoformat())
    await _patch(client, token, family, sid, schedule=_slots(2))
    async with db.SessionLocal() as session:
        source = await session.get(Supplement, uuid.UUID(sid))
        before = (source.schedule_from, source.previous_schedule)
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family), Principal.worker("backup")
        )
        blob = spool.read()
        spool.close()
        await session.commit()
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    restored = await db_session.get(Supplement, uuid.UUID(sid))
    assert before[0] == _ago(-1) and before[1]["schedule"]["pattern"] == "daily"
    assert (restored.schedule_from, restored.previous_schedule) == before


def test_the_wait_leaves_out_days_before_a_pause_the_window_has_passed():
    # Tuesdays; paused 20 days ago and resumed today, a Friday. The third dose is in 18 days.
    weekly = {"pattern": "weekdays", "weekdays": [1], "slots": [{"time": "08:00"}]}
    waiting = {"status": "waiting", "minimum_days": 19, "available_on": _ago(-19).isoformat()}
    assert _wait(200, [_span(200, 20), _span(0, None)], weekly, 0, {}) == (None, waiting)


@pytest.mark.asyncio
async def test_a_period_opens_and_closes_on_the_schedules_own_day(client, monkeypatch):
    schedule = {**_slots(1), "tz": "Pacific/Auckland"}
    token, family, sid = await _item(
        client, "span-zone@example.com", schedule, monkeypatch, _ago(20).isoformat()
    )
    # 20:00 UTC is 09:00 the next morning in Auckland.
    for ago, active in ((10, False), (5, True)):
        _clock(monkeypatch, _ago(ago).isoformat())
        evening = datetime.datetime.combine(_ago(ago), datetime.time(20), tzinfo=datetime.UTC)
        monkeypatch.setattr("app.api.supplement._now", lambda evening=evening: evening)
        await _patch(client, token, family, sid, active=active)
    async with db.SessionLocal() as session:
        spans = await spans_by_supplement(session, [uuid.UUID(sid)])
    assert [(s.started_on, s.ended_on) for s in spans[uuid.UUID(sid)]] == [
        (_ago(20), _ago(9)),
        (_ago(4), None),
    ]


@pytest.mark.parametrize(
    ("account_tz", "hour", "shift"), [("Pacific/Auckland", 20, 1), ("America/Los_Angeles", 5, -1)]
)
async def test_an_item_without_a_zone_pauses_on_the_accounts_day(
    client, monkeypatch, account_tz, hour, shift
):
    token, family, sid = await _item(
        client, "account-day@example.com", _slots(1), monkeypatch, _ago(20).isoformat()
    )
    me = await client.patch("/me", headers=_auth(token), json={"timezone": account_tz})
    assert me.status_code == 200, me.text
    for ago, active in ((10, False), (5, True)):
        _clock(monkeypatch, _ago(ago).isoformat())
        at = datetime.datetime.combine(_ago(ago), datetime.time(hour), tzinfo=datetime.UTC)
        monkeypatch.setattr("app.api.supplement._now", lambda at=at: at)
        out = await _patch(client, token, family, sid, active=active)
        assert out["ended_on"] == (None if active else _ago(10 - shift).isoformat())
    async with db.SessionLocal() as session:
        spans = await spans_by_supplement(session, [uuid.UUID(sid)])
    assert [(s.started_on, s.ended_on) for s in spans[uuid.UUID(sid)]] == [
        (_ago(20), _ago(10 - shift)),
        (_ago(5 - shift), None),
    ]


async def test_stopping_a_finished_course_keeps_its_end(client, monkeypatch):
    token, family, sid = await _item(
        client, "finished-course@example.com", _slots(1), monkeypatch, _ago(24).isoformat()
    )
    await _patch(client, token, family, sid, is_course=True, ended_on=_ago(10).isoformat())
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(10, 25)})
    _clock(monkeypatch, TODAY.isoformat())
    stopped = await _patch(client, token, family, sid, active=False)
    assert stopped["ended_on"] == _ago(10).isoformat()
    assert [span["ended_on"] for span in stopped["spans"]] == [_ago(10).isoformat()]
    assert stopped["adherence_30d"] == 1.0


async def test_correcting_an_item_just_added_keeps_its_earlier_doses(client, monkeypatch):
    token, family, sid = await _item(
        client, "just-added@example.com", _slots(1), monkeypatch, _ago(40).isoformat()
    )
    _clock(monkeypatch, TODAY.isoformat())
    await _log(client, token, family, sid, {_ago(n): 2 for n in range(1, 30)})
    noon = datetime.datetime.combine(TODAY, datetime.time(12), tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(sid))
        supp.created_at = noon - datetime.timedelta(minutes=5)
        await session.commit()
    monkeypatch.setattr("app.api.supplement._now", lambda: noon)
    corrected = await _patch(client, token, family, sid, schedule=_slots(2))
    assert corrected["schedule_from"] is None and corrected["adherence_30d"] == 1.0
    # An archive import is new here too, but its old schedule set real doses.
    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    token, family, _ = await _ctx(client, "just-imported@example.com")
    imported = await client.post(
        f"/families/{family}/archive/import",
        headers=_auth(token),
        files={"file": ("a.zip", archive.content, "application/zip")},
    )
    assert imported.status_code in (200, 201), imported.text
    [row] = (await client.get(f"/families/{family}/supplements", headers=_auth(token))).json()
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(row["id"]))
        supp.created_at = noon - datetime.timedelta(minutes=5)
        await session.commit()
    changed = await _patch(client, token, family, row["id"], schedule=_slots(1))
    assert changed["schedule_from"] == _ago(-1).isoformat()


async def test_editing_a_stopped_item_keeps_the_day_it_stopped(client, monkeypatch):
    token, family, sid = await _item(
        client, "edit-stopped@example.com", _slots(1), monkeypatch, _ago(29).isoformat()
    )
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(20, 30)})
    _clock(monkeypatch, _ago(20).isoformat())
    await _patch(client, token, family, sid, active=False)
    # The web edit form sends both for every ongoing item.
    _clock(monkeypatch, _ago(15).isoformat())
    noted = await _patch(client, token, family, sid, notes="x", is_course=False, ended_on=None)
    assert noted["ended_on"] == _ago(20).isoformat()
    _clock(monkeypatch, _ago(8).isoformat())
    await _patch(client, token, family, sid, active=True)
    await _log(client, token, family, sid, {_ago(n): 1 for n in range(9)})
    _clock(monkeypatch, TODAY.isoformat())
    [row] = (await client.get(f"/families/{family}/supplements", headers=_auth(token))).json()
    assert [(s["started_on"], s["ended_on"]) for s in row["spans"]] == [
        (_ago(29).isoformat(), _ago(20).isoformat()),
        (_ago(8).isoformat(), None),
    ]
    assert row["adherence_30d"] == 1.0
