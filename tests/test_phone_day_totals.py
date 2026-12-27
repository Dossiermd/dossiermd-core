"""A phone sends the running total of a day at every sync. The day keeps one row, the fullest.

The total is stamped with the time of the sync until noon, so ``total_day`` and not the time says
which stored total it replaces."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.measurement import Measurement
from tests.recent_auth_cases import proof_headers
from tests.test_device_precedence import ago
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_one_reading_per_unit import _listed, _self_in, _send, _stored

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
