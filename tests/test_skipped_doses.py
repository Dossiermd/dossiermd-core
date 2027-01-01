"""A dose marked as skipped: it answers its reminder, and counts as not taken everywhere else."""

from __future__ import annotations

import datetime
import uuid

import pytest

import app.db as _db
from app.security.principal import Principal
from app.services.caregiver import _recent_adherence
from tests.test_api_v1 import _mint
from tests.test_supplement_schedule import _auth, _create, _ctx, _dose_day
from tests.test_supply_api import _listed, _tracked


async def _log(client, base: str, sid: str, h: dict, **body) -> dict:
    r = await client.post(f"{base}/supplements/{sid}/log", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_a_skipped_dose_stops_its_reminder_and_is_not_taken(client, monkeypatch):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "skip-feed@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    day = datetime.date.today().isoformat()
    skipped = await _log(
        client, base, sid, h, status="skipped", taken_on=day, reminder_time="20:00"
    )
    assert skipped["status"] == "skipped"
    assert await listed() == ["08:00"]
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"], row["taken_today"]) == (0, 1, False)
    assert row["answered_times"] == ["20:00"]
    # The other dose is taken, and nothing more is asked for.
    assert (await _log(client, base, sid, h, taken_on=day))["status"] == "taken"
    assert await listed() == []
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"], row["taken_today"]) == (1, 1, False)
    # Undone, it reminds again.
    r = await client.delete(f"{base}/supplement-intakes/{skipped['id']}", headers=h)
    assert r.status_code == 204, r.text
    assert await listed() == ["20:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False])
async def test_a_skipped_dose_marked_done_in_the_calendar_becomes_taken(client, monkeypatch, tied):
    base, sid, h, events, _ = await _dose_day(
        client, monkeypatch, f"skip-then-done-{tied}@example.com", [{"time": "08:00"}]
    )
    day = datetime.date.today().isoformat()
    named = {"reminder_time": "08:00"} if tied else {}
    await _log(client, base, sid, h, status="skipped", taken_on=day, **named)
    for _ in range(2):  # the second one adds nothing
        r = await client.post(
            f"{base}/events/{events['08:00']}/resolve",
            json={"status": "completed", "scheduled_for": day},
            headers=h,
        )
        assert r.status_code == 200, r.text
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"]) == (1, 0)


def _at(clock: str) -> str:
    return f"{datetime.date.today().isoformat()}T{clock}:00Z"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slots", "doses", "left", "counts"),
    [
        # Skipped by mistake, then logged as taken before the evening dose is due.
        (["08:00", "20:00"], ["skip 08:00", "take @09:00"], ["20:00"], (1, 0)),
        (["08:00", "20:00"], ["skip 08:00", "take 08:00 @09:00"], ["20:00"], (1, 0)),
        (["08:00", "20:00"], ["skip", "take 08:00 @09:00"], ["20:00"], (1, 0)),
        # The evening dose was due by then: this is that one.
        (["08:00", "20:00"], ["skip 08:00", "take @20:10"], [], (1, 1)),
        (["08:00", "20:00"], ["skip 08:00", "take @19:50"], [], (1, 1)),
        (["08:00", "20:00"], ["skip 08:00", "take 20:00 @20:10"], [], (1, 1)),
        # Skipped ahead: the next dose logged is the earlier one.
        (["08:00", "20:00"], ["skip 20:00", "take @07:50"], [], (1, 1)),
        # A second device with an old list skips what was already logged, or skips it twice.
        (["08:00", "20:00"], ["take 08:00 @08:05", "skip 08:00"], ["20:00"], (1, 0)),
        (["08:00", "20:00"], ["take @08:05", "skip 08:00"], ["20:00"], (1, 0)),
        (["08:00", "20:00"], ["skip 08:00", "skip 08:00"], ["20:00"], (0, 1)),
        # Both skipped, one taken after all.
        (["08:00", "20:00"], ["skip 08:00", "skip 20:00", "take @09:00"], [], (1, 1)),
        # A dose without a time is still open, and may be this one.
        (["08:00", None], ["skip 08:00", "take @09:00"], [], (1, 1)),
    ],
)
async def test_one_dose_answers_one_reminder(client, monkeypatch, slots, doses, left, counts):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "skip-once@example.com", [{"time": t} if t else {} for t in slots]
    )
    for dose in doses:
        kind, *rest = dose.split()
        body = {"taken_on": datetime.date.today().isoformat()}
        if kind == "skip":
            body["status"] = "skipped"
        for word in rest:
            if word.startswith("@"):
                body["taken_at"] = _at(word[1:])
            else:
                body["reminder_time"] = word
        await _log(client, base, sid, h, **body)
    assert await listed() == left
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"]) == counts


@pytest.mark.asyncio
async def test_a_skip_of_a_taken_dose_answers_with_that_dose(client, monkeypatch):
    base, sid, h, _, _ = await _dose_day(
        client, monkeypatch, "skip-late@example.com", [{"time": "08:00"}]
    )
    day = datetime.date.today().isoformat()
    taken = await _log(client, base, sid, h, taken_on=day, reminder_time="08:00")
    late = await _log(client, base, sid, h, status="skipped", taken_on=day, reminder_time="08:00")
    assert (late["id"], late["status"]) == (taken["id"], "taken")


@pytest.mark.asyncio
async def test_a_skip_taken_after_all_stays_the_same_entry(client, monkeypatch):
    """A phone that sent both offline keeps the skip until a read holds its id."""
    base, sid, h, _, _ = await _dose_day(
        client, monkeypatch, "skip-same-row@example.com", [{"time": "08:00"}]
    )
    day = datetime.date.today().isoformat()
    skip = await _log(client, base, sid, h, status="skipped", taken_on=day)
    taken = await _log(client, base, sid, h, taken_on=day, taken_at=_at("09:00"), dose="5 mg")
    assert (taken["id"], taken["status"], taken["dose"]) == (skip["id"], "taken", "5 mg")
    intakes = await client.get(f"{base}/supplement-intakes", params={"start": day}, headers=h)
    assert [(i["id"], i["status"], i["dose"]) for i in intakes.json()] == [
        (skip["id"], "taken", "5 mg")
    ]


@pytest.mark.asyncio
async def test_a_skipped_dose_marked_done_on_a_full_day_is_removed(client, monkeypatch):
    base, sid, h, events, _ = await _dose_day(
        client, monkeypatch, "skip-full-day@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    day = datetime.date.today().isoformat()
    await _log(client, base, sid, h, status="skipped", taken_on=day, reminder_time="08:00")
    for _ in range(2):  # from two devices
        await _log(client, base, sid, h, taken_on=day, reminder_time="20:00", taken_at=_at("20:05"))
    for answer in ("missed", "completed"):  # the first moves the reminder on to its next day
        r = await client.post(
            f"{base}/events/{events['08:00']}/resolve",
            json={"status": answer, "scheduled_for": day},
            headers=h,
        )
        assert r.status_code == 200, r.text
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"]) == (2, 0)


@pytest.mark.asyncio
async def test_a_write_only_token_neither_changes_nor_reads_a_stored_dose(client, monkeypatch):
    base, sid, h, _, listed = await _dose_day(
        client, monkeypatch, "skip-token@example.com", [{"time": "08:00"}, {"time": "20:00"}]
    )
    pat = _auth(await _mint(client, h["Authorization"].split()[1], ["supplements:write"]))
    day = datetime.date.today().isoformat()
    skip = await _log(client, base, sid, h, status="skipped", taken_on=day, reminder_time="08:00")
    body = {"taken_on": day, "reminder_time": "08:00"}
    for again in (body, {**body, "status": "skipped"}):
        r = await client.post(f"/api/v1/supplements/{sid}/log", json=again, headers=pat)
        assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict"), r.text
        assert skip["id"] not in r.text
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"]) == (0, 1)
    assert await listed() == ["20:00"]
    # Its own skip, marked as taken in the app since: a repeat of the request is not shown that.
    keyed = {**pat, "Idempotency-Key": str(uuid.uuid4())}
    evening = {"taken_on": day, "reminder_time": "20:00", "status": "skipped"}
    for _ in range(2):
        r = await client.post(f"/api/v1/supplements/{sid}/log", json=evening, headers=keyed)
        assert r.status_code == 201, r.text
    at = {"taken_at": _at("20:05")}
    await _log(client, base, sid, h, taken_on=day, reminder_time="20:00", **at)
    r = await client.post(f"/api/v1/supplements/{sid}/log", json=evening, headers=keyed)
    assert (r.status_code, r.json()["status"], r.json()["taken_at"]) == (201, "skipped", None)
    # No reminder is left to hide, so one more dose is simply added.
    r = await client.post(f"/api/v1/supplements/{sid}/log", json={"taken_on": day}, headers=pat)
    assert r.status_code == 201, r.text
    row = (await client.get(f"{base}/supplements", headers=h)).json()[0]
    assert (row["doses_today"], row["skipped_today"]) == (2, 1)
    # A token that may read them too answers the skip itself, as the app does.
    both = ["supplements:read", "supplements:write"]
    pat = _auth(await _mint(client, h["Authorization"].split()[1], both))
    r = await client.post(f"/api/v1/supplements/{sid}/log", json=body, headers=pat)
    assert (r.status_code, r.json()["id"]) == (201, skip["id"]), r.text


@pytest.mark.asyncio
async def test_a_skipped_dose_has_no_amount_and_no_other_status(client):
    token, unit, me = await _ctx(client, "skip-invalid@example.com")
    h = _auth(token)
    sid = (await _create(client, unit, h, {"member_id": me, "name": "Metformin"}))["id"]
    for body in ({"status": "skipped", "dose": "5 mg"}, {"status": "missed"}):
        r = await client.post(f"/families/{unit}/supplements/{sid}/log", json=body, headers=h)
        assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_a_skipped_dose_lowers_adherence_like_a_missed_one(client):
    token, unit, me = await _ctx(client, "skip-adherence@example.com")
    h = _auth(token)
    today = datetime.datetime.now(datetime.UTC).date()
    day = [(today - datetime.timedelta(days=n)).isoformat() for n in range(21)]
    items = {
        name: await _create(
            client,
            unit,
            h,
            {
                "member_id": me,
                "name": name,
                "started_on": day[20],
                "schedule": {"pattern": "daily", "slots": [{"time": "08:00"}], "tz": "UTC"},
            },
        )
        for name in ("Skipped", "Missed")
    }
    for name, item in items.items():
        for n in range(1, 21):
            if n > 5:
                await _log(client, f"/families/{unit}", item["id"], h, taken_on=day[n])
            elif name == "Skipped":
                await _log(
                    client, f"/families/{unit}", item["id"], h, taken_on=day[n], status="skipped"
                )
    rows = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    assert [r["adherence_30d"] for r in rows] == [pytest.approx(0.75)] * 2
    # The carer's figure and the hub chart read the same doses.
    from app.models.supplement import Supplement

    async with _db.SessionLocal() as session:
        supps = [await session.get(Supplement, uuid.UUID(i["id"])) for i in items.values()]
        recent = await _recent_adherence(session, supps, today, None, 14)
    assert len({r[1] for r in recent.values()}) == 1


@pytest.mark.asyncio
async def test_a_skipped_dose_leaves_the_supply_alone(client):
    token, unit, _, sid = await _tracked(client, "skip-supply@example.com")
    before = (await _listed(client, token, unit, sid))["supply"]["on_hand"]
    await _log(client, f"/families/{unit}", sid, _auth(token), status="skipped")
    assert (await _listed(client, token, unit, sid))["supply"]["on_hand"] == before
    await _log(client, f"/families/{unit}", sid, _auth(token))
    assert (await _listed(client, token, unit, sid))["supply"]["on_hand"] < before


@pytest.mark.asyncio
async def test_a_skipped_dose_stays_skipped_in_an_archive(client):
    from app.export.portable import build_portable_archive
    from tests.test_portable import _import_into_new_unit

    token, unit, me = await _ctx(client, "skip-archive@example.com")
    h = _auth(token)
    sid = (await _create(client, unit, h, {"member_id": me, "name": "Metformin"}))["id"]
    await _log(client, f"/families/{unit}", sid, h, taken_on="2026-09-07", status="skipped")
    await _log(client, f"/families/{unit}", sid, h, taken_on="2026-09-08")
    user_id = (await client.get("/me", headers=h)).json()["id"]
    async with _db.SessionLocal() as session:
        spool, _ = await build_portable_archive(session, uuid.UUID(unit), Principal.user(user_id))
        archive = spool.read()
        spool.close()
    h2, unit2 = await _import_into_new_unit(client, archive, "skip-archive-in@example.com")
    r = await client.get(
        f"/families/{unit2}/supplement-intakes", params={"start": "2026-09-01"}, headers=h2
    )
    assert {i["taken_on"]: i["status"] for i in r.json()} == {
        "2026-09-07": "skipped",
        "2026-09-08": "taken",
    }
