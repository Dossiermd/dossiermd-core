"""A phone sends the running total of a day at every sync. The day keeps one row, the fullest.

The total is stamped with the time of the sync until noon, so ``total_day`` and not the time says
which stored total it replaces."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select, update

from app import db
from app.models.family import Membership, Role
from app.models.measurement import Measurement
from app.models.user import User
from app.services.measurement import listed_once
from tests.recent_auth_cases import proof_headers
from tests.test_device_precedence import ago, reading
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_one_reading_per_unit import _listed, _self_in, _send, _stored, _three_units
from tests.test_rollup_coverage import _ctx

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


async def _a_minute_later(unit: str) -> None:
    """What the unit holds becomes a minute older: SQLite's clock counts whole seconds."""
    async with db.SessionLocal() as session:
        for m in await session.scalars(
            select(Measurement).where(Measurement.family_id == uuid.UUID(unit))
        ):
            m.created_at -= datetime.timedelta(minutes=1)
            if m.left_at:
                m.left_at -= datetime.timedelta(minutes=1)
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


async def _delete_reading(client, token: str, unit: str, member: str, reading_id: str) -> None:
    r = await client.delete(f"/families/{unit}/measurements/{reading_id}", headers=_auth(token))
    assert r.status_code == 204, r.text


async def _reimport(client, token: str, unit: str, member: str, reading_id: str) -> None:
    r = await client.delete(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        params={"member_id": member, "source": "health_app"},
    )
    assert r.status_code == 204, r.text


async def _sync_profile(client, token: str, unit: str) -> None:
    r = await client.post(f"/families/{unit}/profile-sync", headers=_auth(token))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("remove", [_delete_reading, _reimport])
@pytest.mark.parametrize("make", [total, water])
async def test_a_deleted_reading_leaves_the_copy_in_a_read_only_unit(client, make, remove):
    token, [(a, a_self), (b, b_self), (c, c_self)] = await _three_units(
        client, f"left-{make.__name__}-{remove.__name__}@example.com"
    )
    [first] = await _send(client, token, a, make(a_self, 800, MORNING))
    await _role_in(b, Role.viewer)
    await remove(client, token, a, a_self, first["id"])
    assert await _listed(client, token, a, a_self) == []
    assert await _values(client, token, b) == [800]
    assert await _listed(client, token, c, c_self) == []

    # The copy left there is the unit's own now, and never brings the deleted reading back.
    await _role_in(b, Role.owner)
    await _sync_profile(client, token, a)
    assert (await _stored(a), await _stored(b), await _stored(c)) == (0, 1, 0)
    assert await _listed(client, token, b, b_self) == [800]


async def test_a_reading_deleted_and_sent_again_lists_once_beside_the_copy_left(client):
    token, a, a_self, b = await _two_units(client, "left-again@example.com")
    b_self = await _self_in(client, token, b)
    [mine] = await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    await _role_in(b, Role.viewer)
    await _delete_reading(client, token, a, a_self, mine["id"])
    await _role_in(b, Role.owner)
    await _a_minute_later(b)
    await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    assert await _listed(client, token, a, a_self) == [60]
    assert await _listed(client, token, b, b_self) == [60]


async def test_a_reading_left_twice_is_listed_once(client):
    token, a, a_self, b = await _two_units(client, "left-twice@example.com")
    b_self = await _self_in(client, token, b)
    for value in (60, 62):
        [mine] = await _send(client, token, a, reading(a_self, value=value, overwrite=True))
        await _role_in(b, Role.viewer)
        await _delete_reading(client, token, a, a_self, mine["id"])
        await _role_in(b, Role.owner)
        assert await _listed(client, token, b, b_self) == [value]
        await _a_minute_later(b)


@pytest.mark.parametrize("batch", [False, True])
async def test_a_reading_sent_to_both_units_is_not_copied_back_beside_a_copy_left(client, batch):
    token, a, a_self, b = await _two_units(client, f"left-held-{batch}@example.com")
    b_self = await _self_in(client, token, b)
    typed = {"metric_type": "weight", "unit": "kg", "source": "manual", "overwrite": True}
    row = reading(a_self, value=70, measured_at=NOON.isoformat(), **typed)
    [mine] = await _send(client, token, a, row)
    await _role_in(b, Role.viewer)
    await _delete_reading(client, token, a, a_self, mine["id"])
    await _role_in(b, Role.owner)
    await _send(client, token, a, row)
    if batch:
        await _send(client, token, b, row | {"member_id": b_self})
    else:
        r = await client.post(
            f"/families/{b}/measurements", headers=_auth(token), json=row | {"member_id": b_self}
        )
        assert r.status_code == 201, r.text
    assert await _listed(client, token, a, a_self) == [70]
    assert await _listed(client, token, b, b_self) == [70, 70]  # the copy left, and the new one


async def test_a_total_sent_to_both_units_replaces_the_one_left(client):
    token, a, a_self, b = await _two_units(client, "left-total-both@example.com")
    b_self = await _self_in(client, token, b)
    [mine] = await _send(client, token, a, total(a_self, 800, MORNING))
    await _role_in(b, Role.viewer)
    await _delete_reading(client, token, a, a_self, mine["id"])
    await _role_in(b, Role.owner)
    await _send(client, token, a, total(a_self, 9000, NOON))
    await _send(client, token, b, total(b_self, 9000, NOON))
    assert await _listed(client, token, b, b_self) == [9000]
    assert await _listed(client, token, a, a_self) == [9000]


@pytest.mark.parametrize("both", [False, True])
async def test_two_readings_of_one_moment_both_stay(client, both):
    token, a, a_self, b = await _two_units(client, f"left-pair-{both}@example.com")
    b_self = await _self_in(client, token, b)
    rows = await _send(client, token, a, reading(a_self, value=60), reading(a_self, value=62))
    assert await _listed(client, token, b, b_self) == [60, 62]
    await _role_in(b, Role.viewer)
    if both:
        await _reimport(client, token, a, a_self, rows[0]["id"])
    else:
        await _delete_reading(client, token, a, a_self, rows[0]["id"])
    assert await _values(client, token, b) == [60, 62]


@pytest.mark.parametrize("deleted", [0, 1])
async def test_deleting_never_changes_what_a_read_only_unit_lists(client, deleted):
    """``b`` has copies from two units and lists one unit's, also when their originals go."""
    token, [(a, a_self), (b, _), (c, c_self)] = await _three_units(
        client, f"left-third-{deleted}@example.com"
    )
    sent = []
    for unit, member, values in ((a, a_self, (60, 62)), (c, c_self, (64, 66))):
        rows = await _send(client, token, unit, *(reading(member, value=v) for v in values))
        sent += [(unit, member, row["id"]) for row in rows]
    listed = await _values(client, token, b)
    assert listed in ([60, 62], [64, 66])
    await _role_in(b, Role.viewer)
    for gone in sent[deleted::2] + sent[1 - deleted :: 2]:
        await _delete_reading(client, token, *gone)
        assert await _values(client, token, b) == listed
    assert await _stored(b) == 4  # someone who may not edit ``b`` deletes nothing there


async def test_a_copy_left_gives_way_to_the_units_own_reading(client):
    token, a, a_self, b = await _two_units(client, "left-own-later@example.com")
    [mine] = await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    await _role_in(b, Role.viewer)
    await _delete_reading(client, token, a, a_self, mine["id"])
    async with db.SessionLocal() as session:  # as a cloud pull would store it: beside the copy
        left = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(b))
        )
        assert left.left_at
        columns = {
            c.key: getattr(left, c.key)
            for c in Measurement.__table__.columns
            if c.key not in ("id", "left_at", "left_from", "created_at", "updated_at")
        }
        session.add(Measurement(**columns))
        await session.commit()
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Measurement)
                .where(Measurement.family_id == uuid.UUID(b), listed_once())
            )
            == 1
        )


async def test_someone_who_edits_both_units_deletes_the_copy_too(client):
    """The reading is another person's, so the deleter's own rights in ``b`` decide."""
    token, a, a_self, b = await _two_units(client, "left-other@example.com")
    [mine] = await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    partner, _, _ = await _ctx(client, "left-partner@example.com")
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "left-partner@example.com"))
        for unit in (a, b):
            session.add(Membership(user_id=user.id, family_id=uuid.UUID(unit), role=Role.member))
        await session.commit()
    await _delete_reading(client, partner, a, a_self, mine["id"])
    assert (await _stored(a), await _stored(b)) == (0, 0)


async def test_an_overwrite_deletes_the_other_copy_where_the_caller_may_edit(client, monkeypatch):
    """Someone else's two readings of one moment become one, in both units."""
    published = []

    async def publish(redis, family_id, resource):
        published.append(str(family_id))

    monkeypatch.setattr("app.api.measurement.publish_change", publish)
    token, a, a_self, b = await _two_units(client, "left-other-two@example.com")
    url = f"/families/{a}/measurements"
    body = {
        "member_id": a_self,
        "metric_type": "weight",
        "unit": "kg",
        "measured_at": NOON.isoformat(),
    }
    for value in (70, 72):
        r = await client.post(url, headers=_auth(token), json=body | {"value": value})
        assert r.status_code == 201, r.text
    partner, _, _ = await _ctx(client, "left-partner-two@example.com")
    async with db.SessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.email == "left-partner-two@example.com")
        )
        for unit in (a, b):
            session.add(Membership(user_id=user.id, family_id=uuid.UUID(unit), role=Role.member))
        await session.commit()
    published.clear()
    r = await client.post(url, headers=_auth(partner), json=body | {"value": 75, "overwrite": True})
    assert r.status_code == 201, r.text
    assert (await _stored(a), await _stored(b)) == (1, 1)
    assert published.count(b) == 1


async def test_deleting_leaves_a_read_only_units_own_reading_as_listed(client):
    """``b`` holds its own reading of that moment, which hides the copy."""
    token, a, a_self, b = await _two_units(client, "left-hidden@example.com")
    b_self = await _self_in(client, token, b)
    await _send(client, token, b, reading(b_self, value=64, overwrite=True))
    [mine] = await _send(client, token, a, reading(a_self, value=60, overwrite=True))
    assert await _stored(b) == 2
    await _role_in(b, Role.viewer)
    await _delete_reading(client, token, a, a_self, mine["id"])
    assert await _values(client, token, b) == [64]
    assert await _stored(b) == 2


async def test_a_single_overwrite_edits_the_reading_where_it_is(client):
    token, a, a_self, b = await _two_units(client, "left-single@example.com")
    body = {
        "member_id": a_self,
        "metric_type": "weight",
        "value": 70,
        "unit": "kg",
        "measured_at": NOON.isoformat(),
        "overwrite": True,
    }
    url = f"/families/{a}/measurements"
    first = await client.post(url, headers=_auth(token), json=body)
    await _role_in(b, Role.viewer)
    again = await client.post(url, headers=_auth(token), json=body | {"value": 71})
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert await _listed(client, token, a, a_self) == [71]
    assert await _values(client, token, b) == [70]


async def test_one_upload_replaces_two_readings_with_copies_that_stay(client):
    token, a, a_self, b = await _two_units(client, "left-two@example.com")
    await _send(client, token, a, total(a_self, 700, MORNING), total(a_self, 800, NOON))
    async with db.SessionLocal() as session:
        kept = await session.scalar(
            select(Measurement).where(
                Measurement.family_id == uuid.UUID(a), Measurement.origin_id.is_(None)
            )
        )
        kept.total_day = None  # so that the next upload is stored beside it
        await session.commit()
    await _send(client, token, a, total(a_self, 750, MORNING))
    assert await _listed(client, token, a, a_self) == [750, 800]
    await _role_in(b, Role.viewer)
    await _send(client, token, a, total(a_self, 9000, NOON))
    assert await _listed(client, token, a, a_self) == [9000]
    assert await _values(client, token, b) == [750, 800]


async def test_reimporting_brings_a_unit_up_to_date_after_a_read_only_time(client):
    """What the docs tell people to do: the old value goes, and the missing reading arrives."""
    token, a, a_self, b = await _two_units(client, "after-read-only@example.com")
    b_self = await _self_in(client, token, b)
    heart = reading(a_self, value=61, overwrite=True)
    gone = reading(a_self, value=55, measured_at=ago(300).isoformat())  # no longer on the phone
    [first] = await _send(client, token, a, total(a_self, 800, MORNING))
    await _role_in(b, Role.viewer)
    await _send(client, token, a, total(a_self, 9000, NOON), heart, gone)
    await _role_in(b, Role.owner)
    assert await _listed(client, token, b, b_self) == [800]
    r = await client.get(
        f"/families/{a}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), a),
    )
    assert r.status_code == 200, r.text
    await _reimport(client, token, a, a_self, first["id"])
    await _send(client, token, a, total(a_self, 9000, NOON), heart)
    for unit, member in ((a, a_self), (b, b_self)):
        assert await _listed(client, token, unit, member) == [61, 9000]
    r = await client.post(
        f"/families/{a}/measurements/import",
        files={"file": ("measurements.csv", r.content, "text/csv")},
        data={"member_id": a_self, "format": "csv"},
        headers=_auth(token),
    )
    assert (r.json()["created"], r.json()["duplicates"]) == (1, 2), r.text
    for unit, member in ((a, a_self), (b, b_self)):
        assert await _listed(client, token, unit, member) == [55, 61, 9000]


async def test_typing_a_reading_again_brings_a_unit_up_to_date_after_a_read_only_time(client):
    token, a, a_self, b = await _two_units(client, "typed-read-only@example.com")
    b_self = await _self_in(client, token, b)
    typed = {"metric_type": "weight", "unit": "kg", "source": "manual"}
    old = reading(a_self, value=70, measured_at=NOON.isoformat(), **typed)
    missing = reading(a_self, value=80, measured_at=MORNING.isoformat(), **typed)
    url = f"/families/{a}/measurements"
    first = await client.post(url, headers=_auth(token), json=old)
    await _role_in(b, Role.viewer)
    r = await client.patch(f"{url}/{first.json()['id']}", headers=_auth(token), json={"value": 71})
    assert r.status_code == 200, r.text
    second = await client.post(url, headers=_auth(token), json=missing)
    await _role_in(b, Role.owner)
    assert await _listed(client, token, b, b_self) == [70]
    for sent, body in ((first, old | {"value": 71}), (second, missing)):
        await _delete_reading(client, token, a, a_self, sent.json()["id"])
        r = await client.post(url, headers=_auth(token), json=body)
        assert r.status_code == 201, r.text
    for unit, member in ((a, a_self), (b, b_self)):
        assert await _listed(client, token, unit, member) == [71, 80]
