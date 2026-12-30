"""One damaged journal or cycle day must not stop anything else, and is never dropped silently.

Whatever reads the days carries on with the others. An archive names each day it left out, a move
to another family refuses, and a change of the family's keys keeps the day as damaged."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select, update

from app import db
from app.models.cycle import CycleLog
from app.models.family_key_change import FamilyKeyChange
from app.models.journal import JournalEntry
from app.schemas.hubs import HubWindow, MoodTileConfig, SeriesRef
from app.security import rotation
from app.security.rotation import _is_private_slot
from app.services import secops
from app.services.cycle import bleeding_days, period_starts
from app.services.hubs.glance import resolve_mood
from app.services.hubs.series import DAY_LOADERS
from app.services.hubs.windows import resolve_window
from tests.hub_helpers import enable_flag, resolve_ctx
from tests.key_change_helpers import ChangedDevice, change_keys, new_keys
from tests.outward_helpers import Device, device_member
from tests.recent_auth_cases import proof_headers
from tests.test_cycle import _auth, _ctx, _day, enforced_mode  # noqa: F401
from tests.test_family_key_change import _body, _path
from tests.test_journal_egress import PASSWORD, _author_with_marker

pytestmark = pytest.mark.usefixtures("enforced_mode")

FLIP_LAST = lambda b: b[:-1] + bytes([b[-1] ^ 1])  # noqa: E731
FLIP_HEADER = lambda b: bytes([b[0] ^ 0x80]) + b[1:]  # noqa: E731
LATER_EPOCH = lambda b: b[:2] + bytes([0, 9]) + b[4:]  # noqa: E731
BATCH_HEADER = lambda b: bytes([3]) + b[1:]  # noqa: E731
CUT_OFF = lambda b: b[:3]  # noqa: E731
NO_NONCE = lambda b: bytes([2]) + b[1:4]  # noqa: E731


async def _damage(model, row_id: str, change=FLIP_LAST) -> bytes:
    """Damage one stored day in place, keeping its revision. Returns the damaged bytes."""
    async with db.SessionLocal() as session:
        row = await session.get(model, uuid.UUID(row_id))
        assert row is not None
        blob = change(row.payload_ciphertext)
        await session.execute(
            update(model)
            .where(model.id == row.id)
            .values(payload_ciphertext=blob, updated_at=row.updated_at)
        )
        await session.commit()
    return blob


async def _cycle(client, unit, h, me, day, *, status=201, **body):
    response = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": day, **body},
        headers=h,
    )
    assert response.status_code == status, response.text
    return response.json()


async def _cycle_days(client, unit, h, me):
    response = await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)
    assert response.status_code == 200, response.text
    return {d["logged_on"]: d for d in response.json()}


async def _journal(client, unit, h, me, day, **body):
    response = await client.put(
        f"/families/{unit}/journal-entries",
        json={"member_id": me, "entry_date": day, **body},
        headers=h,
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize(
    "damage",
    [FLIP_LAST, FLIP_HEADER, LATER_EPOCH, BATCH_HEADER, CUT_OFF, NO_NONCE],
    ids=["text", "version", "epoch", "batch", "cut-off", "no-nonce"],
)
async def test_a_damaged_cycle_day_is_listed_and_replaced_only_on_purpose(
    client, monkeypatch, damage, private
):
    token, unit, me = await _ctx(client, f"damaged-cycle-{uuid.uuid4().hex}@example.com")
    h = _auth(token)
    saved = await _cycle(
        client, unit, h, me, _day(-1), flow="heavy", exclude_from_processing=private
    )
    await _cycle(client, unit, h, me, _day(0), flow="light")
    await _damage(CycleLog, saved["id"], damage)

    days = await _cycle_days(client, unit, h, me)
    assert (days[_day(0)]["flow"], days[_day(0)]["unreadable"]) == ("light", None)
    damaged = days[_day(-1)]
    assert (damaged["unreadable"], damaged["flow"]) == ("damaged", None)

    seen = damaged["updated_at"]
    reported: list[secops.SignalKind] = []
    monkeypatch.setattr(secops, "emit", lambda kind, **_: reported.append(kind))
    refused = await _cycle(
        client, unit, h, me, _day(-1), status=409, flow="medium", expected_updated_at=seen
    )
    assert refused["detail"]["code"] == "cycle_day_unreadable"
    # A save that was not told of the damage reports it; one that replaces it on purpose does not.
    # Nothing was authenticated without a nonce, or for a private epoch that never was.
    untried = damage is NO_NONCE or (private and damage is LATER_EPOCH)
    assert reported == ([] if untried else [secops.SignalKind.CIPHER_AUTH_FAILED])
    stale = await _cycle(
        client, unit, h, me, _day(-1), status=409, flow="medium", replace_unreadable=True
    )
    assert stale["detail"]["code"] != "cycle_day_unreadable"
    replaced = await _cycle(
        client,
        unit,
        h,
        me,
        _day(-1),
        flow="medium",
        expected_updated_at=seen,
        replace_unreadable=True,
    )
    assert (replaced["flow"], replaced["unreadable"]) == ("medium", None)
    assert len(reported) == (0 if untried else 1)

    # A day that opens is never replaced under that flag: the writer was looking at another state.
    late = await _cycle(
        client,
        unit,
        h,
        me,
        _day(-1),
        status=409,
        flow="spotting",
        expected_updated_at=replaced["updated_at"],
        replace_unreadable=True,
    )
    assert late["detail"]["code"] != "cycle_day_unreadable"


async def test_a_damaged_cycle_day_can_be_deleted(client):
    token, unit, me = await _ctx(client, "damaged-cycle-delete@example.com")
    h = _auth(token)
    saved = await _cycle(client, unit, h, me, _day(0), flow="heavy")
    await _damage(CycleLog, saved["id"])
    (day,) = (await _cycle_days(client, unit, h, me)).values()
    # It may be an intimacy day, so that list, which works with Cycle switched off, has it too.
    intimacy = await client.get(
        f"/families/{unit}/cycle-logs?member_id={me}&intimacy_only=true", headers=h
    )
    assert [d["unreadable"] for d in intimacy.json()] == ["damaged"]
    gone = await client.delete(
        f"/families/{unit}/cycle-logs/{saved['id']}",
        params={"expected_updated_at": day["updated_at"]},
        headers=h,
    )
    assert gone.status_code == 204, gone.text
    assert await _cycle_days(client, unit, h, me) == {}


def test_a_damaged_day_between_two_bleeding_days_does_not_split_a_period():
    d = [datetime.date(2026, 5, n) for n in range(1, 9)]
    assert bleeding_days({d[0]: "heavy", d[2]: "light"}, {d[1]}) == {d[0], d[1], d[2]}
    # Three in a row may be the time between two periods.
    assert bleeding_days({d[0]: "heavy", d[3]: "light"}, set(d[1:3])) == set(d[:4])
    assert bleeding_days({d[0]: "heavy", d[4]: "heavy"}, set(d[1:4])) == {d[0], d[4]}
    assert period_starts({d[0]: "spotting", d[4]: "heavy"}, set(d[1:4])) == [d[4]]
    # At an edge nobody knows, so it is not counted.
    assert bleeding_days({d[1]: "heavy"}, {d[0], d[2]}) == {d[1]}
    # A period that opens with spotting is found by its next day that opens.
    assert period_starts({d[0]: "spotting", d[2]: "heavy", d[3]: "medium"}, {d[1]}) == [d[0]]
    assert period_starts({d[0]: "spotting", d[2]: "spotting"}, {d[1]}) == []


def test_a_report_does_not_read_a_damaged_day_as_a_day_without_bleeding():
    from types import SimpleNamespace

    from cryptography.exceptions import InvalidTag

    from app.rag.structured import _cycle_lines
    from app.services.report_share import _cycle_summary

    def decrypt_str(blob, *, context):
        if blob is None:
            raise InvalidTag
        return blob

    cipher = SimpleNamespace(decrypt_str=decrypt_str)
    flows = {1: "heavy", 2: None, 3: "light", 29: "heavy"}
    logs = [
        SimpleNamespace(
            logged_on=datetime.date(2026, 5, n),
            payload_ciphertext=json.dumps({"flow": flow}) if flow else None,
            aad_context=lambda _column: "",
        )
        for n, flow in flows.items()
    ]
    summary = _cycle_summary(cipher, logs)
    assert summary is not None
    assert summary.recent_period_starts == [datetime.date(2026, 5, 1), datetime.date(2026, 5, 29)]
    assert summary.avg_cycle_length == 28
    assert "28" in "; ".join(_cycle_lines(cipher, logs))


async def test_an_archive_names_the_damaged_days_it_leaves_out(client):
    token, unit, me = await _ctx(client, "damaged-archive@example.com")
    h = _auth(token)
    bad_journal = await _journal(client, unit, h, me, _day(-1), text="Lost words", mood=2)
    await _journal(client, unit, h, me, _day(0), text="Kept words", mood=4)
    bad_cycle = await _cycle(client, unit, h, me, _day(-2), flow="heavy")
    await _cycle(client, unit, h, me, _day(-3), flow="light")
    await _damage(JournalEntry, bad_journal["id"])
    await _damage(CycleLog, bad_cycle["id"])

    response = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, h, unit)
    )
    assert response.status_code == 200, response.text
    assert response.headers["x-archive-unreadable-days"] == "2"
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
        journal = json.loads(z.read("data/journal_entries.json"))
        cycle = json.loads(z.read("data/cycle_logs.json"))
        readme = z.read("README.md").decode()
    assert [j["entry_date"] for j in journal] == [_day(0)]
    assert [c["logged_on"] for c in cycle] == [_day(-3)]
    left_out = {(d["dataset"], d["member_id"], d["date"]) for d in manifest["unreadable_days"]}
    assert left_out == {("journal_entries", me, _day(-1)), ("cycle_logs", me, _day(-2))}
    assert {d["reason"] for d in manifest["unreadable_days"]} == {"damaged"}
    assert f"- {_day(-1)}, journal" in readme and f"- {_day(-2)}, cycle" in readme

    # The same from a background export.
    headers = await proof_headers(client, h, unit)
    job = await client.post(f"/families/{unit}/exports", json={"kind": "archive"}, headers=headers)
    assert job.json()["status"] == "ready", job.text
    saved = await client.get(
        f"/families/{unit}/exports/{job.json()['id']}/download", headers=headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.headers["x-archive-unreadable-days"] == "2"


async def test_the_mood_tile_and_series_draw_the_days_that_open(client):
    token, unit, me = await _ctx(client, "damaged-mood@example.com")
    h = _auth(token)
    await enable_flag("hub_builder")
    bad = await _journal(client, unit, h, me, _day(-1), mood=1)
    await _journal(client, unit, h, me, _day(-2), mood=4)
    await _damage(JournalEntry, bad["id"])

    ref = SeriesRef(domain="mood", key="journal")
    async with resolve_ctx(uuid.UUID(unit), uuid.UUID(me)) as ctx:
        window = resolve_window(HubWindow(preset="14d"), ctx.tz, ctx.now)
        series = await DAY_LOADERS["mood"](ctx, ref, window)
        tile = await resolve_mood(ctx, MoodTileConfig(id="m", kind="mood"), window)
    assert {d.isoformat(): v for d, v in series.values.items()} == {_day(-2): 4.0}
    assert [(p.entry_date.isoformat(), p.mood) for p in tile.mood_points] == [(_day(-2), 4)]


async def test_a_move_out_never_leaves_a_damaged_day_behind(client, *, mail):
    owner, unit, _ = await _ctx(client, "damaged-move-owner@example.com")
    author, _uid, member, _ = await _author_with_marker(
        client, owner, unit, "named_invite", email="damaged-move@example.com", mail=mail
    )
    async with db.SessionLocal() as session:
        entry_id = await session.scalar(
            select(JournalEntry.id).where(JournalEntry.member_id == uuid.UUID(member))
        )
    await _damage(JournalEntry, str(entry_id))
    refused = await client.post(
        f"/families/{unit}/members/{member}/move-out",
        json={"retention": "placeholder", "password": PASSWORD},
        headers=_auth(author),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "unreadable_day"
    async with db.SessionLocal() as session:
        assert await session.get(JournalEntry, entry_id) is not None


async def _damaged_family(client, prefix: str) -> tuple[Device, str, dict, dict, bytes, bytes]:
    dev, mid = await device_member(client, prefix)
    dev.standard_only = False
    base = f"/families/{dev.fid}"

    async def journal(day, mood):
        path = f"{base}/journal-entries"
        response = await dev.client.put(
            path,
            json={"member_id": mid, "entry_date": day, "mood": mood},
            headers=dev.headers("PUT", path),
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def cycle(day, flow):
        response = await dev.post(
            f"{base}/cycle-logs", {"member_id": mid, "logged_on": day, "flow": flow}
        )
        assert response.status_code == 201, response.text
        return response.json()

    bad_journal = await journal(_day(-1), 1)
    await journal(_day(0), 4)
    bad_cycle = await cycle(_day(-1), "heavy")
    await cycle(_day(0), "light")
    # Its header names a key that was never made.
    old_journal = await _damage(JournalEntry, bad_journal["id"], LATER_EPOCH)
    # The header itself is damaged: nothing says which key it was under.
    old_cycle = await _damage(CycleLog, bad_cycle["id"], FLIP_HEADER)
    return dev, mid, bad_journal, bad_cycle, old_journal, old_cycle


@pytest.mark.parametrize("damage", [None, NO_NONCE], ids=["header", "no-nonce"])
async def test_a_key_change_keeps_a_damaged_day_as_damaged(client, damage):
    dev, mid, bad_journal, bad_cycle, old_journal, old_cycle = await _damaged_family(
        client, f"damaged-keys-{uuid.uuid4().hex}"
    )
    if damage:
        old_journal = await _damage(JournalEntry, bad_journal["id"], damage)
        old_cycle = await _damage(CycleLog, bad_cycle["id"], damage)
    fresh, args = new_keys(dev.reg)

    response = await dev.post(_path(dev), await _body(dev, args))

    assert response.status_code == 202, response.text
    attempt = response.json()["attempt"]
    assert (attempt["status"], attempt["unreadable_days"]) == ("done", 2)
    changed = ChangedDevice(client, fresh, dev.access)
    changed.standard_only = False
    base = f"/families/{dev.fid}"
    journal = (await changed.get(f"{base}/journal-entries?member_id={mid}")).json()
    assert {j["entry_date"]: (j["mood"], j["unreadable"]) for j in journal} == {
        _day(-1): (None, "damaged"),
        _day(0): (4, None),
    }
    cycle = (await changed.get(f"{base}/cycle-logs?member_id={mid}")).json()
    assert {c["logged_on"]: (c["flow"], c["unreadable"]) for c in cycle} == {
        _day(-1): (None, "damaged"),
        _day(0): ("light", None),
    }

    # The old bytes are still there, but only under the new keys.
    from tests.test_tno_key_change import _cipher

    async with db.SessionLocal() as session:
        for model, row_id, old in (
            (JournalEntry, bad_journal["id"], old_journal),
            (CycleLog, bad_cycle["id"], old_cycle),
        ):
            row = await session.get(model, uuid.UUID(row_id))
            assert row is not None
            assert old not in row.payload_ciphertext
            opened = _cipher(fresh, 2).decrypt(
                row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
            )
            assert opened == rotation.DAMAGED_PREFIX + old
            # The journal is always private; this cycle day is not, so whoever holds only the
            # family key still finds it listed.
            assert _is_private_slot(row.payload_ciphertext) == (model is JournalEntry)


async def test_a_locked_day_stops_a_key_change(client):
    """A copy of its key may still exist, so the change must not make the loss final."""
    dev, _mid, bad_journal, *_ = await _damaged_family(client, "locked-keys")
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    # As after a 72-hour recovery: the day is still under the private key of the first epoch.
    locked = await _damage(JournalEntry, bad_journal["id"], lambda b: b[:2] + bytes([0, 1]) + b[4:])
    _, args = new_keys(fresh, epoch=3)
    with pytest.raises(rotation.KeyChangeRefused) as refused:
        await change_keys(fresh, args, epoch=2)
    assert refused.value.code == "entries_unreadable"
    async with db.SessionLocal() as session:
        row = await session.get(JournalEntry, uuid.UUID(bad_journal["id"]))
        assert row is not None and row.payload_ciphertext == locked


async def test_too_many_damaged_days_stop_a_key_change(client, monkeypatch):
    """So many can only be a fault of ours, and a change would make it final."""
    monkeypatch.setattr(rotation, "_MAX_DAMAGED_DAYS", 1)
    dev, *_ = await _damaged_family(client, "damaged-many")
    _, args = new_keys(dev.reg)
    response = await dev.post(_path(dev), await _body(dev, args))
    attempt = response.json()["attempt"]
    assert (attempt["status"], attempt["error"]) == ("failed", "entries_unreadable")
    async with db.SessionLocal() as session:
        row = await session.get(FamilyKeyChange, dev.fid)
        assert row is not None and row.unreadable_days == 0


async def test_another_damaged_entry_still_stops_a_key_change(client):
    from app.models.record import MedicalRecord

    dev, mid = await device_member(client, "damaged-record")
    response = await dev.post(
        f"/families/{dev.fid}/records",
        {"member_id": mid, "record_type": "condition", "title": "Asthma"},
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, uuid.UUID(response.json()["id"]))
        assert row is not None
        row.title_ciphertext = FLIP_LAST(row.title_ciphertext)
        await session.commit()
    _, args = new_keys(dev.reg)
    with pytest.raises(rotation.KeyChangeRefused) as refused:
        await change_keys(dev.reg, args)
    assert refused.value.code == "entries_unreadable"
