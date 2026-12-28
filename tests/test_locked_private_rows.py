"""A read whose key holds only the standard slot skips a private row it cannot open.

``records.py`` and the event list already do this; these are the other loops that decrypt a
family's rows one by one. ``locked`` makes chosen ciphertexts behave like private-slot blobs on a
cipher without the private key, which is what a PAT, the worker and an unlocked-standard session
hold on a tno_v3 family.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from tests.hub_helpers import add_condition, add_supplement, auth, ctx, enable_flag

TODAY = datetime.datetime.now(datetime.UTC).date()


def _day(offset: int) -> str:
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


@pytest.fixture
def locked(monkeypatch):
    """Returns the set of ciphertexts that read as locked private-slot blobs."""
    blobs: set[bytes] = set()
    decrypt = FamilyCipher.decrypt

    def guarded(self, blob, **kwargs):
        if blob in blobs:
            raise PrivateSlotUnavailableError("DK_Private is not granted in this context")
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guarded)
    monkeypatch.setattr(
        FamilyCipher, "_dk_private", property(lambda self: None, lambda self, key: None)
    )
    return blobs


async def _column(model, column: str, row_id) -> bytes:
    async with db.SessionLocal() as session:
        value = await session.scalar(
            select(getattr(model, column)).where(model.id == uuid.UUID(str(row_id)))
        )
    assert value
    return value


async def test_cycle_logs_skip_a_locked_day(client, locked):
    from app.models.cycle import CycleLog

    token, fid, me = await ctx(client, "locked-cycle@example.com")
    await enable_flag("cycle")
    ids = []
    for offset, flow in ((0, "medium"), (-1, "heavy")):
        r = await client.post(
            f"/families/{fid}/cycle-logs",
            json={"member_id": str(me), "logged_on": _day(offset), "flow": flow},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    locked.add(await _column(CycleLog, "payload_ciphertext", ids[1]))
    listed = await client.get(f"/families/{fid}/cycle-logs", headers=auth(token))
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [ids[0]]


async def test_pregnancies_skip_a_locked_note(client, locked):
    from app.models.pregnancy import Pregnancy

    token, fid, me = await ctx(client, "locked-pregnancy@example.com")
    await enable_flag("pregnancy")
    ids = []
    for notes in ("first", "second"):
        r = await client.post(
            f"/families/{fid}/pregnancies",
            json={"member_id": str(me), "last_period_date": _day(-30), "notes": notes},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
        ended = await client.patch(
            f"/families/{fid}/pregnancies/{ids[-1]}",
            json={"active": False, "ended_on": _day(0)},
            headers=auth(token),
        )
        assert ended.status_code == 200, ended.text
    locked.add(await _column(Pregnancy, "notes_ciphertext", ids[1]))
    listed = await client.get(f"/families/{fid}/pregnancies", headers=auth(token))
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [ids[0]]


async def test_supplement_intakes_leave_a_locked_dose_unshown(client, locked):
    from app.models.supplement import SupplementIntake

    token, fid, me = await ctx(client, "locked-intake@example.com")
    sid = await add_supplement(client, token, fid, me, "Vitamin D")
    ids = []
    for dose in ("1 tablet", "2 tablets"):
        r = await client.post(
            f"/families/{fid}/supplements/{sid}/log",
            json={"taken_on": _day(0), "dose": dose},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    locked.add(await _column(SupplementIntake, "dose_ciphertext", ids[1]))
    listed = await client.get(f"/families/{fid}/supplement-intakes", headers=auth(token))
    assert listed.status_code == 200, listed.text
    doses = {row["id"]: row.get("dose") for row in listed.json()}
    assert doses == {ids[0]: "1 tablet", ids[1]: None}


async def test_a_locked_condition_is_not_compared_as_a_duplicate(client, locked):
    from app.models.record import MedicalRecord

    token, fid, me = await ctx(client, "locked-condition@example.com")
    first = await add_condition(client, token, fid, me, "Asthma")
    locked.add(await _column(MedicalRecord, "title_ciphertext", first))
    second = await client.post(
        f"/families/{fid}/records",
        json={"member_id": str(me), "record_type": "condition", "title": "Asthma"},
        headers=auth(token),
    )
    assert second.status_code == 201, second.text


async def test_a_locked_regimen_item_is_not_compared_as_a_duplicate(client, locked):
    from app.models.supplement import Supplement

    token, fid, me = await ctx(client, "locked-regimen@example.com")
    first = await add_supplement(client, token, fid, me, "Vitamin D")
    locked.add(await _column(Supplement, "payload_ciphertext", first))
    second = await client.post(
        f"/families/{fid}/supplements",
        json={"member_id": str(me), "name": "Vitamin D", "frequency": "daily"},
        headers=auth(token),
    )
    assert second.status_code == 201, second.text


async def test_notifications_skip_a_locked_reminder(client, locked, tick_reminders):
    from app.models.schedule import CalendarEvent

    token, fid, me = await ctx(client, "locked-reminder@example.com")
    ids = []
    for title in ("Dentist", "Clinic"):
        r = await client.post(
            f"/families/{fid}/events",
            json={
                "member_id": str(me),
                "event_type": "appointment",
                "scheduled_for": _day(1),
                "title": title,
                "reminder_days_before": 3,
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    await tick_reminders()
    locked.add(await _column(CalendarEvent, "title_ciphertext", ids[1]))
    listed = await client.get(f"/families/{fid}/notifications", headers=auth(token))
    assert listed.status_code == 200, listed.text
    reminders = [n for n in listed.json() if n["kind"] == "reminder"]
    assert [n["event_id"] for n in reminders] == [ids[0]]


async def test_triggers_skip_a_locked_cycle_day(client, locked):
    import json

    from pydantic import TypeAdapter

    from app.models.cycle import CycleLog
    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "locked-triggers@example.com")
    async with resolve_ctx(fid, me) as c:
        row = CycleLog(
            id=uuid.uuid4(),
            family_id=fid,
            member_id=me,
            logged_on=TODAY - datetime.timedelta(days=2),
            payload_ciphertext=b"",
        )
        row.payload_ciphertext = c.cipher.encrypt_str(
            json.dumps({"flow": "heavy"}), context=row.aad_context("payload_ciphertext")
        )
        c.session.add(row)
        await c.session.commit()
        locked.add(row.payload_ciphertext)
    tile = TypeAdapter(list[Tile]).validate_python(
        [{"id": "t", "kind": "triggers", "pack": "migraine"}]
    )
    async with resolve_ctx(fid, me, mode="archive") as c:
        out = (await resolve_tiles(c, tile, HubWindow(preset="90d"))).tiles[0]
    assert out.status == "ok" and out.trigger_analysis is not None
