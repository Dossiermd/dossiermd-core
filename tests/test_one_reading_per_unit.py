"""A phone reading is listed and counted once in each of a person's units, each with its own value.

Two units can hold the same reading with different values. Neither deletes the other's: the copy
from the other unit stays stored, and is left out while the unit has the reading itself."""

from __future__ import annotations

import csv
import datetime
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import delete, func, select

from app import db
from app.backup.archive import _table_select
from app.models.measurement import Measurement, MeasurementChunk
from app.security.principal import Principal
from app.services.erasure.sweep import delete_rows
from app.services.measurement import backfill_rollups
from app.services.profile_sync import leave_copies
from tests.compaction_helpers import compact_family
from tests.quota_cases import legacy_create_unit
from tests.read_budget_cases import capture_sql
from tests.recent_auth_cases import proof_headers
from tests.test_device_precedence import ago, counted, iso, reading
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units

pytestmark = pytest.mark.asyncio


async def _self_in(client, token: str, unit: str) -> str:
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    return next(m["id"] for m in members if m["is_self"])


async def _three_units(client, email: str):
    token, a, _, b = await _two_units(client, email)
    made = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Third", "password": "correct horse battery staple"},
    )
    assert made.status_code == 201, made.text
    units = [a, b, made.json()["id"]]
    return token, [(u, await _self_in(client, token, u)) for u in units]


async def _send(client, token: str, unit: str, *rows: dict) -> list[dict]:
    r = await counted(client, unit, _auth(token), list(rows))
    assert r.status_code == 201, r.text
    return r.json()["measurements"]


async def _listed(client, token: str, unit: str, member: str) -> list[float]:
    """The values the unit lists, the same in every place that lists or counts them."""
    h = _auth(token)
    params = {"start": iso(ago(400))}
    r = await client.get(f"/families/{unit}/measurements", headers=h, params=params)
    assert r.status_code == 200, r.text
    values = sorted(m["value"] for m in r.json())

    r = await client.get(
        f"/families/{unit}/measurements/daily",
        headers=h,
        params={"start": ago(400).date().isoformat(), "end": ago(-1).date().isoformat()},
    )
    assert r.status_code == 200, r.text
    days = r.json()["days"]
    assert sum(d["count"] for d in days) == len(values)
    assert sum(d["count"] * d["mean"] for d in days) == pytest.approx(sum(values))

    r = await client.get(
        f"/families/{unit}/measurements/export.csv", headers=await proof_headers(client, h, unit)
    )
    assert r.status_code == 200, r.text
    exported = csv.DictReader(io.StringIO(r.text))
    assert sorted(float(row["value"]) for row in exported) == values

    r = await client.get(f"/families/{unit}/data-quality", headers=h)
    counts = {m["member_id"]: m["domains"].get("measurements") for m in r.json()["members"]}
    assert (counts[member] or {"count": 0})["count"] >= len(values)
    return values


async def _stored(unit: str) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == uuid.UUID(unit))
        )


async def test_each_unit_lists_its_own_value_once(client):
    token, [(a, a_self), (b, b_self), (c, c_self)] = await _three_units(client, "once@example.com")
    await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    await _send(client, token, b, reading(b_self, value=64, overwrite=True))
    assert await _listed(client, token, a, a_self) == [60]
    assert await _listed(client, token, b, b_self) == [64]
    # The third unit has only copies: one unit's is listed, always the same unit's.
    from_first = a < b
    assert await _listed(client, token, c, c_self) == [60 if from_first else 64]
    assert await _stored(c) == 2

    # Sending it again from the first unit changes nothing in the second.
    await _send(client, token, a, reading(a_self, value=61, overwrite=True))
    assert await _listed(client, token, a, a_self) == [61]
    assert await _listed(client, token, b, b_self) == [64]
    assert await _listed(client, token, c, c_self) == [61 if from_first else 64]


async def test_two_readings_of_one_unit_are_listed_together_or_not_at_all(client):
    token, [(a, a_self), (b, b_self), (c, c_self)] = await _three_units(client, "pair@example.com")
    await _send(client, token, a, reading(a_self, value=60))
    await _send(client, token, b, reading(b_self, value=64))
    await _send(client, token, a, reading(a_self, value=61))
    assert await _listed(client, token, a, a_self) == [60, 61]
    assert await _listed(client, token, b, b_self) == [64]
    assert await _listed(client, token, c, c_self) == ([60, 61] if a < b else [64])


async def test_a_backup_leaves_out_what_the_unit_does_not_list(client):
    token, a, a_self, b = await _two_units(client, "backup-once@example.com")
    b_self = await _self_in(client, token, b)
    await _send(client, token, b, reading(b_self, value=64))
    await _send(client, token, a, reading(a_self, value=60), reading(a_self, days_ago=2))
    async with db.SessionLocal() as session:
        rows = (await session.scalars(_table_select(Measurement, uuid.UUID(b)))).all()
    assert sorted(m.origin_id is None for m in rows) == [False, True]


async def _erase(session, unit: str) -> None:
    table = Measurement.__table__
    await delete_rows(session, delete(table).where(table.c.family_id == uuid.UUID(unit)))
    await session.commit()


async def test_erasing_a_unit_keeps_only_the_copies_listed_elsewhere(client):
    token, a, a_self, b = await _two_units(client, "erased-once@example.com")
    b_self = await _self_in(client, token, b)
    await _send(client, token, b, reading(b_self, value=64))
    await _send(client, token, a, reading(a_self, value=60), reading(a_self, value=70, days_ago=2))
    async with db.SessionLocal() as session:
        await _erase(session, a)
        await backfill_rollups(session, uuid.UUID(b), Principal.worker("test"))
        await session.commit()
    assert await _listed(client, token, b, b_self) == [64, 70]
    assert await _stored(b) == 2


@pytest.mark.parametrize("erased", [0, 1])
async def test_erasing_a_unit_never_drops_a_copy_that_another_copy_hid(client, erased):
    """The other unit's value may be the wrong one, so only a unit's own reading drops a copy."""
    token, units = await _three_units(client, f"erased-hidden-{erased}@example.com")
    for (unit, member), value in zip(units[:2], (60, 200), strict=True):
        await _send(client, token, unit, reading(member, value=value))
    c, c_self = units[2]
    async with db.SessionLocal() as session:
        await _erase(session, units[erased][0])
        await backfill_rollups(session, uuid.UUID(c), Principal.worker("test"))
        await session.commit()
    # The erased unit's copy is the third unit's own reading now.
    assert await _listed(client, token, c, c_self) == [(60, 200)[erased]]
    assert await _stored(c) == 2


@pytest.mark.parametrize("deleting", [0, 1])
async def test_a_hidden_copy_is_listed_when_the_other_reading_goes(client, deleting):
    token, units = await _three_units(client, f"heal-{deleting}@example.com")
    ids = []
    for (unit, member), value in zip(units[:2], (60, 64), strict=True):
        [saved] = await _send(client, token, unit, reading(member, value=value))
        ids.append(saved["id"])
    r = await client.delete(
        f"/families/{units[deleting][0]}/measurements/{ids[deleting]}", headers=_auth(token)
    )
    assert r.status_code == 204, r.text
    left = [64, 60][deleting]
    for unit, member in units:
        assert await _listed(client, token, unit, member) == [left]


async def test_different_readings_at_one_moment_are_all_listed(client):
    token, a, a_self, b = await _two_units(client, "apart@example.com")
    b_self = await _self_in(client, token, b)
    await _send(
        client,
        token,
        a,
        reading(a_self, value=60),
        reading(a_self, value=61),  # a second reading in the same unit
        reading(a_self, value=70, label="Garmin"),
        reading(a_self, value=71, label=None),
    )
    await _send(client, token, b, reading(b_self, value=80, label="Fitbit"))
    await _send(client, token, b, reading(b_self, value=90, source="manual", source_app=None))
    everything = [60, 61, 70, 71, 80, 90]
    assert await _listed(client, token, a, a_self) == everything
    assert await _listed(client, token, b, b_self) == everything


async def test_custom_series_are_matched_by_name(client):
    token, a, a_self, b = await _two_units(client, "custom@example.com")
    b_self = await _self_in(client, token, b)
    named = {"metric_type": "other", "unit": "x", "overwrite": True}
    await _send(client, token, a, reading(a_self, value=1, custom_metric="Grip", **named))
    await _send(client, token, b, reading(b_self, value=2, custom_metric="Grip", **named))
    await _send(client, token, b, reading(b_self, value=3, custom_metric="Reach", **named))
    assert await _listed(client, token, a, a_self) == [1, 3]
    assert await _listed(client, token, b, b_self) == [2, 3]


async def _packed_then_copied(client, email: str, *, left: bool = False):
    """Unit B holds a packed day; unit A then sends the same moments with other values."""
    token, a, a_self, b = await _two_units(client, email)
    b_self = await _self_in(client, token, b)
    day = ago(200).replace(hour=0, minute=0, second=0, microsecond=0)
    at = [iso(day + datetime.timedelta(minutes=20 * i)) for i in range(30)]
    await _send(client, token, b, *(reading(b_self, value=60, measured_at=t) for t in at))
    async with db.SessionLocal() as session:
        # The first unit's copies go, so that the readings may be packed.
        for m in await session.scalars(
            select(Measurement).where(Measurement.family_id == uuid.UUID(a))
        ):
            await session.delete(m)
        await session.commit()
        now = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(days=30)
        await compact_family(session, uuid.UUID(b), now=now)
        await session.commit()
        assert await session.scalar(select(func.sum(MeasurementChunk.count))) == 30
    assert await _stored(b) == 0
    await _send(client, token, a, *(reading(a_self, value=90, measured_at=t) for t in at))
    await _send(client, token, a, reading(a_self, value=95, measured_at=iso(ago(1))))
    assert await _stored(b) == 31
    if left:  # the originals are deleted by someone who may not edit unit B
        async with db.SessionLocal() as session:
            await leave_copies(
                session,
                await session.scalars(
                    select(Measurement.id).where(Measurement.family_id == uuid.UUID(b))
                ),
            )
            await session.commit()
    return token, b, b_self


@pytest.mark.parametrize("left", [False, True])
async def test_a_packed_reading_is_listed_instead_of_the_copy(client, left):
    token, b, b_self = await _packed_then_copied(client, f"packed-{left}@example.com", left=left)
    assert await _listed(client, token, b, b_self) == [60] * 30 + [95]
    # Pages are as long as asked for, and never show a copy the unit has itself.
    for offset, page in ((0, [60] * 4 + [95]), (28, [60] * 3)):
        r = await client.get(
            f"/families/{b}/measurements",
            headers=_auth(token),
            params={"start": iso(ago(400)), "limit": 5, "offset": offset},
        )
        assert [m["value"] for m in r.json()] == page


@pytest.mark.parametrize("left", [False, True])
async def test_the_index_lists_the_packed_reading(client, monkeypatch, left):
    from app.services import measurement_index as index

    token, b, b_self = await _packed_then_copied(client, f"index-{left}@example.com", left=left)
    for complete in (1000, 5):
        monkeypatch.setattr(index, "COMPLETE_READINGS", complete)
        async with db.SessionLocal() as session:
            user = (await client.get("/me", headers=_auth(token))).json()["id"]
            found = await index.measurement_index(
                session,
                uuid.UUID(b),
                uuid.UUID(b_self),
                Principal.user(user),
                start=ago(400),
            )
        values = {v.value for _, v in found.readings}
        assert values == {60, 95} and len(found.readings) >= index.NEWEST


@pytest.mark.parametrize(("packed", "left"), [(False, False), (True, False), (True, True)])
async def test_the_archive_holds_each_reading_once(client, packed, left):
    email = f"archive-{packed}-{left}@example.com"
    if packed:
        token, b, _ = await _packed_then_copied(client, email, left=left)
        expected = [60] * 30 + [95]
    else:
        token, a, a_self, b = await _two_units(client, email)
        b_self = await _self_in(client, token, b)
        await _send(client, token, b, reading(b_self, value=64))
        await _send(client, token, a, reading(a_self, value=60))
        expected = [64]
    r = await client.get(
        f"/families/{b}/archive", headers=await proof_headers(client, _auth(token), b)
    )
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        readings = json.loads(z.read("data/measurements.json"))
    assert sorted(m["value"] for m in readings) == expected


async def test_replacing_a_reading_costs_one_statement(client):
    """Permission and sealed copies are checked per unit and series. Only the lookup is per row."""
    token, a, a_self, _ = await _two_units(client, "replace-cost@example.com")
    sent = []
    for count in (10, 40):
        rows = [reading(a_self, value=60, measured_at=iso(ago(n + 1))) for n in range(count)]
        await _send(client, token, a, *rows)
        async with db.SessionLocal() as session:
            with capture_sql(session) as statements:
                await _send(client, token, a, *[r | {"value": 61, "overwrite": True} for r in rows])
        sent.append(len(statements))
    assert sent[1] - sent[0] <= 30
