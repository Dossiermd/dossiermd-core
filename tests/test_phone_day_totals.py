"""A phone sends the running total of a day at every sync. The day keeps one row, the fullest.

The total is stamped with the time of the sync until noon, so ``total_day`` and not the time says
which stored total it replaces."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.models.family import Membership, Role
from app.models.measurement import Measurement
from tests.recent_auth_cases import proof_headers
from tests.test_device_precedence import ago, reading
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_one_reading_per_unit import _listed, _self_in, _send, _stored, _three_units

pytestmark = pytest.mark.asyncio

# In Sydney 08:00 is still the UTC day before, and noon is not.
DAY = ago(2).date()
MORNING = datetime.datetime.combine(DAY, datetime.time(22), datetime.UTC) - datetime.timedelta(
    days=1
)
NOON = datetime.datetime.combine(DAY, datetime.time(2), datetime.UTC)


def total(member: str, value: float, at: datetime.datetime, **changes) -> dict:
    return {
        "member_id": member,
        "metric_type": "steps",
        "value": value,
        "unit": "steps",
        "measured_at": at.isoformat(),
        "source": "health_app",
        "overwrite": True,
        "total_day": DAY.isoformat(),
        **changes,
    }


def water(member: str, value: float, at: datetime.datetime) -> dict:
    return total(member, value, at, metric_type="other", custom_metric="hydration", unit="L")


async def test_each_sync_of_a_day_replaces_the_last(client):
    """The morning total and its day bucket go when the noon total lands on the next UTC day."""
    token, a, a_self, b = await _two_units(client, "day-total@example.com")
    b_self = await _self_in(client, token, b)
    for value, at in ((800, MORNING), (1500, MORNING + datetime.timedelta(hours=1)), (9000, NOON)):
        await _send(client, token, a, total(a_self, value, at))
        assert await _listed(client, token, a, a_self) == [value]
        assert await _listed(client, token, b, b_self) == [value]
    assert (await _stored(a), await _stored(b)) == (1, 1)

    # The phone moved to another time zone: another instant, the same day.
    await _send(client, token, a, total(a_self, 9100, NOON + datetime.timedelta(hours=9)))
    assert await _listed(client, token, a, a_self) == [9100]


async def test_a_total_replaces_only_its_own_day_series_and_writer(client):
    token, a, a_self, _ = await _two_units(client, "day-total-scope@example.com")
    before = (DAY - datetime.timedelta(days=1)).isoformat()
    await _send(
        client,
        token,
        a,
        total(a_self, 1, MORNING),
        total(
            a_self,
            2,
            MORNING,
            total_day=before,
            measured_at=(MORNING - datetime.timedelta(hours=4)).isoformat(),
        ),
        total(a_self, 3, MORNING, source_app="Samsung Health"),
        total(a_self, 4, MORNING, source="manual"),
        water(a_self, 5, MORNING),
    )
    await _send(client, token, a, total(a_self, 6, NOON))
    async with db.SessionLocal() as session:
        kept = (
            await session.scalars(select(Measurement).where(Measurement.family_id == uuid.UUID(a)))
        ).all()
    assert len(kept) == 5
    assert await _listed(client, token, a, a_self) == [2, 3, 4, 5, 6]


async def test_a_day_sent_twice_in_one_batch_is_stored_once(client):
    token, a, a_self, _ = await _two_units(client, "day-total-batch@example.com")
    await _send(client, token, a, water(a_self, 0.4, MORNING), water(a_self, 1.8, NOON))
    assert await _listed(client, token, a, a_self) == [1.8]


async def test_a_total_moved_by_hand_is_not_replaced(client):
    token, a, a_self, _ = await _two_units(client, "day-total-moved@example.com")
    [row] = await _send(client, token, a, total(a_self, 800, NOON))
    r = await client.patch(
        f"/families/{a}/measurements/{row['id']}",
        headers=_auth(token),
        json={"measured_at": (NOON - datetime.timedelta(days=1)).isoformat()},
    )
    assert r.status_code == 200, r.text
    await _send(client, token, a, total(a_self, 9000, NOON))
    assert await _listed(client, token, a, a_self) == [800, 9000]


async def test_noon_on_two_dates_can_be_one_instant(client):
    """Kiritimati (UTC+14) and Honolulu (UTC-10) are 24 hours apart."""
    token, a, a_self, _ = await _two_units(client, "day-total-dateline@example.com")
    noon = datetime.datetime.combine(DAY, datetime.time(22), datetime.UTC)
    after = (DAY + datetime.timedelta(days=1)).isoformat()
    await _send(client, token, a, total(a_self, 5000, noon, total_day=after))
    await _send(client, token, a, total(a_self, 7000, noon))
    assert await _listed(client, token, a, a_self) == [5000, 7000]


async def test_a_reading_must_lie_on_the_day_it_counts(client):
    token, a, a_self, _ = await _two_units(client, "day-total-refused@example.com")
    far = (DAY - datetime.timedelta(days=3)).isoformat()
    assert await _send(client, token, a, total(a_self, 800, NOON, total_day=far)) == []


async def test_an_archive_keeps_the_day(client):
    """Without it, the next sync after an import would leave a second total for the day."""
    token, a, a_self, _ = await _two_units(client, "day-total-archive@example.com")
    await _send(client, token, a, total(a_self, 800, MORNING))
    h = _auth(token)
    r = await client.get(f"/families/{a}/archive", headers=await proof_headers(client, h, a))
    assert r.status_code == 200, r.text
    other, c, _, _ = await _two_units(client, "day-total-target@example.com")
    r = await client.post(
        f"/families/{c}/archive/import",
        files={"file": ("archive.zip", r.content, "application/zip")},
        headers=_auth(other),
    )
    assert r.status_code == 200, r.text
    async with db.SessionLocal() as session:
        days = await session.scalars(
            select(Measurement.total_day).where(Measurement.family_id == uuid.UUID(c))
        )
        assert list(days) == [DAY]


async def _role_in(unit: str, role: Role) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(Membership).where(Membership.family_id == uuid.UUID(unit)).values(role=role)
        )
        await session.commit()


async def _values(client, token: str, unit: str) -> list[float]:
    """What a unit lists for someone who may only read it: that person's request can't rebuild
    its chart cache, which ``_listed`` compares too."""
    r = await client.get(f"/families/{unit}/measurements", headers=_auth(token))
    assert r.status_code == 200, r.text
    return sorted(m["value"] for m in r.json())


@pytest.mark.parametrize("make", [total, water])
async def test_a_copy_that_may_not_be_replaced_does_not_stop_the_sync(client, make):
    """The person may only read ``b`` now: its copy keeps the old total, their own unit gets the
    new one, and the rest of the batch and the copy in ``c`` go on as before."""
    token, [(a, a_self), (b, b_self), (c, c_self)] = await _three_units(
        client, f"day-total-readonly-{make.__name__}@example.com"
    )
    [first] = await _send(client, token, a, make(a_self, 800, MORNING))
    await _role_in(b, Role.viewer)
    heart = reading(a_self, value=61, overwrite=True)
    for value, at in ((1500, MORNING + datetime.timedelta(hours=1)), (9000, NOON), (9000, NOON)):
        rows = await _send(client, token, a, make(a_self, value, at), heart)
        assert [row["value"] for row in rows] == [value, 61]
        assert rows[0]["id"] == first["id"]
        assert await _listed(client, token, a, a_self) == [61, value]
        assert await _values(client, token, b) == [800]
        assert await _listed(client, token, c, c_self) == [61, value]
    assert (await _stored(a), await _stored(b), await _stored(c)) == (2, 1, 2)

    # Once they may write there again, the next sync brings the copy up to date.
    await _role_in(b, Role.owner)
    await _send(client, token, a, make(a_self, 9500, NOON), heart)
    for unit, member in ((a, a_self), (b, b_self), (c, c_self)):
        assert await _listed(client, token, unit, member) == [61, 9500]


async def test_two_uploads_of_one_kept_reading_in_a_batch_store_the_last(client):
    token, a, a_self, b = await _two_units(client, "day-total-kept-twice@example.com")
    await _send(client, token, a, total(a_self, 800, MORNING))
    await _role_in(b, Role.viewer)
    await _send(client, token, a, total(a_self, 900, MORNING), total(a_self, 9000, NOON))
    assert await _listed(client, token, a, a_self) == [9000]
    assert await _values(client, token, b) == [800]
