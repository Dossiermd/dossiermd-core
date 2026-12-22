"""Resumed device syncs overwrite packed history through the same batch contract."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.audit import AuditAction, AuditLog
from app.models.family import Family
from app.models.measurement import Measurement, MeasurementChunk, ObservationSource
from app.services.measurement import release_mirrors
from tests.quota_cases import legacy_create_unit
from tests.test_measurement_compaction import (
    _at,
    _auth,
    _compact,
    _counts,
    _ctx,
    _day,
    _fetch_all,
    _norm_ts,
    _seed_device_days,
)


async def _packed(client):
    token, unit_id, member_id = await _ctx(client, "batch-packed@example.com")
    day = _day(45)
    await _seed_device_days(client, token, unit_id, member_id, days=[day])
    await _compact(unit_id)
    assert await _counts(unit_id) == (0, 1)
    return token, unit_id, member_id, day


def _item(member_id, day, **changes):
    return {
        "member_id": member_id,
        "metric_type": "blood_glucose",
        "unit": "mmol/L",
        "value": 5.0,
        "measured_at": _at(day, 6),
        "overwrite": True,
        **changes,
    }


async def _post(client, token, unit_id, items, **changes):
    response = await client.post(
        f"/families/{unit_id}/measurements/batch",
        headers=_auth(token),
        json={"source": "device", "measurements": items, **changes},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _daily(client, token, unit_id, member_id, day):
    response = await client.get(
        f"/families/{unit_id}/measurements/daily",
        headers=_auth(token),
        params={"member_id": member_id, "metric_type": "blood_glucose"},
    )
    assert response.status_code == 200, response.text
    return next(d for d in response.json()["days"] if d["day"] == day.isoformat())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"value": 7.0},
        {"source_app": "Replacement app"},
        {"unit": "mg/dL", "value": 90.0},
        {"source": "health_app"},
        {"value2": 6.0},
        {"notes": "Updated reading"},
    ],
    ids=["identical", "value", "source-app", "unit", "source", "value2", "notes"],
)
async def test_overwrite_reaches_packed_reading(client, changes):
    token, unit_id, member_id, day = await _packed(client)
    async with _db.SessionLocal() as session:
        audit_before = set((await session.scalars(select(AuditLog.id))).all())
    distinct_writer = "source_app" in changes
    result = await _post(client, token, unit_id, [_item(member_id, day, **changes)])
    assert len(result) == 1
    assert await _counts(unit_id) == (1, 1)
    async with _db.SessionLocal() as session:
        chunk = await session.scalar(select(MeasurementChunk))
        assert chunk.count == (30 if distinct_writer else 29)
        unwraps = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.id.not_in(audit_before),
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )
        ).all()
        assert len(unwraps) == 1
        assert unwraps[0].reason == "1 key unwrap"
    readings = await _fetch_all(client, token, unit_id, member_id)
    at = datetime.datetime.fromisoformat(_at(day, 6))
    matching = [r for r in readings if _norm_ts(r["measured_at"]) == at]
    assert len(readings) == (31 if distinct_writer else 30)
    assert len(matching) == (2 if distinct_writer else 1)
    inserted = next(r for r in matching if r["id"] == result[0]["id"])
    assert inserted["value"] == changes.get("value", 5.0)
    assert inserted["source_app"] == changes.get("source_app")
    if distinct_writer:
        original = next(r for r in matching if r["id"] != result[0]["id"])
        assert (original["source"], original["source_app"], original["value"]) == (
            "device",
            None,
            5.0,
        )
    daily = await _daily(client, token, unit_id, member_id, day)
    assert daily["count"] == (31 if distinct_writer else 30)
    if changes.get("unit", "mmol/L") == "mmol/L":
        # Original hand-summed day = 175.5; same-writer correction replaces its first 5.0.
        assert daily["mean"] == pytest.approx(
            (175.5 - (0 if distinct_writer else 5.0) + changes.get("value", 5.0)) / daily["count"]
        )


@pytest.mark.asyncio
async def test_identical_overwrite_preserves_raw_other_writer_and_refreshes_day(client):
    token, unit_id, member_id, day = await _packed(client)
    await _post(
        client,
        token,
        unit_id,
        [
            _item(
                member_id,
                day,
                overwrite=False,
                source_app="Other app",
                value=9.0,
            )
        ],
    )
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 31
    result = await _post(
        client,
        token,
        unit_id,
        [
            _item(member_id, day),
            _item(
                member_id,
                day,
                metric_type="unknown_metric",
            ),
        ],
    )
    assert len(result) == 1
    assert await _counts(unit_id) == (2, 1)
    daily = await _daily(client, token, unit_id, member_id, day)
    assert daily["count"] == 31
    assert daily["mean"] == pytest.approx((175.5 + 9.0) / 31)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_timestamp", [None, "aware", "naive"])
async def test_identical_overwrite_rebuilds_raw_duplicates_mirror(client, first_timestamp):
    token, unit_id, member_id, day = await _packed(client)
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    members = await client.get(f"/families/{second_id}/members", headers=_auth(token))
    assert members.status_code == 200, members.text
    sibling_id = next(m for m in members.json() if m["is_self"])["id"]

    duplicate = await _post(client, token, unit_id, [_item(member_id, day, overwrite=False)])
    assert await _counts(unit_id) == (1, 1)
    assert await _counts(second_id) == (1, 0)
    async with _db.SessionLocal() as session:
        mirror = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(second_id))
        )
        assert mirror.origin_id == uuid.UUID(duplicate[0]["id"])
    assert (await _daily(client, token, second_id, sibling_id, day))["count"] == 1

    items = [_item(member_id, day)]
    if first_timestamp is not None:
        measured_at = _at(day, 6)
        if first_timestamp == "naive":
            measured_at = measured_at.removesuffix("Z")
        # A later DELETE of this same UTC key finds no rows; the retained draft
        # must still rebuild the mirror deleted by the first DELETE's cascade.
        items.insert(0, _item(member_id, day, measured_at=measured_at))
    result = await _post(client, token, unit_id, items)

    siblings = await _fetch_all(client, token, second_id, sibling_id)
    assert len(siblings) == 1
    assert _norm_ts(siblings[0]["measured_at"]) == _norm_ts(_at(day, 6))
    assert siblings[0]["value"] == 5.0
    daily = await _daily(client, token, second_id, sibling_id, day)
    assert daily["count"] == len(siblings)
    assert daily["mean"] == pytest.approx(5.0)
    assert len(result) == 1
    async with _db.SessionLocal() as session:
        mirror = await session.get(Measurement, uuid.UUID(siblings[0]["id"]))
        assert mirror.origin_id == uuid.UUID(result[0]["id"])
        assert mirror.origin_id != uuid.UUID(duplicate[0]["id"])
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == 30
    assert len([r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(_at(day, 6))]) == 1
    assert await _counts(unit_id) == (1, 1)
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 30


@pytest.fixture(params=["client", pytest.param("pg_client", marks=pytest.mark.pg)])
def mirror_client(request):
    return request.getfixturevalue(request.param)


@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [True, False], ids=["packed", "raw-only"])
@pytest.mark.parametrize("source_app", [None, "Other app"], ids=["same-source", "other-source"])
async def test_overwrite_preserves_origin_readings_across_mirrors(
    mirror_client, source_app, packed
):
    client = mirror_client
    distinct_writer = source_app is not None
    token, unit_id, member_id = await _ctx(client, f"mirror-noop-{uuid.uuid4().hex}@example.com")
    day = _day(45)
    if packed:
        await _seed_device_days(client, token, unit_id, member_id, days=[day])
        await _compact(unit_id)
        assert await _counts(unit_id) == (0, 1)
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    members = await client.get(f"/families/{second_id}/members", headers=_auth(token))
    assert members.status_code == 200, members.text
    sibling_id = next(m for m in members.json() if m["is_self"])["id"]

    primary = await _post(
        client,
        token,
        second_id,
        [_item(sibling_id, day, overwrite=False, source_app=source_app)],
    )
    assert len(primary) == 1
    assert await _counts(unit_id) == (1, int(packed))
    assert await _counts(second_id) == (1, 0)
    async with _db.SessionLocal() as session:
        mirror = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(unit_id))
        )
        assert mirror.origin_id == uuid.UUID(primary[0]["id"])
    # A distinct mirror source contributes a second reading before deletion.
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == (
        (30 if source_app is None else 31) if packed else 1
    )
    assert (await _daily(client, token, second_id, sibling_id, day))["count"] == 1

    result = await _post(client, token, unit_id, [_item(member_id, day)])

    siblings = await _fetch_all(client, token, second_id, sibling_id)
    assert len(siblings) == (2 if distinct_writer else 1)
    original = next(r for r in siblings if r["id"] == primary[0]["id"])
    assert _norm_ts(original["measured_at"]) == _norm_ts(_at(day, 6))
    assert {r["value"] for r in siblings} == {5.0}
    assert len(result) == 1
    assert await _counts(unit_id) == (2 if distinct_writer else 1, int(packed))
    assert await _counts(second_id) == (2 if distinct_writer else 1, 0)
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == (30 if packed else 1) + int(distinct_writer)
    matching = [r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(_at(day, 6))]
    assert len(matching) == (2 if distinct_writer else 1)
    assert {r["value"] for r in matching} == {5.0}
    if distinct_writer:
        assert {r["source_app"] for r in matching} == {None, "Other app"}
    daily = await _daily(client, token, unit_id, member_id, day)
    assert daily["count"] == len(readings)
    assert daily["mean"] == pytest.approx(
        (175.5 + (5.0 if distinct_writer else 0)) / len(readings) if packed else 5.0
    )
    daily = await _daily(client, token, second_id, sibling_id, day)
    assert daily["count"] == (2 if distinct_writer else 1)
    assert daily["mean"] == pytest.approx(5.0)


def _clone(row, **changes):
    values = {c.key: getattr(row, c.key) for c in Measurement.__mapper__.column_attrs}
    return Measurement(**{**values, "id": uuid.uuid4(), **changes})


async def _two_units(client, *, packed=False, own=False):
    """One person in units A and B, with a reading logged in B and mirrored into A.
    ``own``: A already held its own copy of that reading, from before B existed."""
    token, unit_id, member_id = await _ctx(client, f"mirrored-{uuid.uuid4().hex}@example.com")
    day = _day(45)
    if packed:
        await _seed_device_days(client, token, unit_id, member_id, days=[day])
        await _compact(unit_id)
    if own:
        await _post(client, token, unit_id, [_item(member_id, day, overwrite=False)])
    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    members = await client.get(f"/families/{second_id}/members", headers=_auth(token))
    sibling_id = next(m for m in members.json() if m["is_self"])["id"]
    [primary] = await _post(
        client, token, second_id, [_item(sibling_id, day, overwrite=False, notes="After lunch")]
    )
    async with _db.SessionLocal() as session:
        mirror_id = await session.scalar(
            select(Measurement.id).where(Measurement.origin_id == uuid.UUID(primary["id"]))
        )
    assert mirror_id is not None
    return token, (unit_id, member_id), (second_id, sibling_id), day, primary["id"], str(mirror_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [True, False], ids=["packed", "raw-only"])
@pytest.mark.parametrize("endpoint", ["batch", "single"])
async def test_overwrite_with_a_new_value_updates_the_mirrored_copy_in_place(
    mirror_client, endpoint, packed
):
    client = mirror_client
    (
        token,
        (unit_id, member_id),
        (second_id, sibling_id),
        day,
        primary_id,
        mirror_id,
    ) = await _two_units(client, packed=packed)
    item = _item(member_id, day, value=7.0)
    if endpoint == "batch":
        [result] = await _post(client, token, unit_id, [item])
    else:
        response = await client.post(
            f"/families/{unit_id}/measurements",
            headers=_auth(token),
            json={**item, "source": "device"},
        )
        assert response.status_code == 201, response.text
        result = response.json()
    assert (result["id"], result["value"]) == (mirror_id, 7.0)

    # The unit written to lists the new value once; the original is untouched.
    readings = await _fetch_all(client, token, unit_id, member_id)
    matching = [r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(_at(day, 6))]
    assert [(r["id"], r["value"]) for r in matching] == [(mirror_id, 7.0)]
    assert len(readings) == (30 if packed else 1)
    siblings = await _fetch_all(client, token, second_id, sibling_id)
    assert [(r["id"], r["value"]) for r in siblings] == [(primary_id, 5.0)]
    daily = await _daily(client, token, unit_id, member_id, day)
    assert daily["count"] == len(readings)
    assert daily["mean"] == pytest.approx((175.5 + 2.0) / 30 if packed else 7.0)
    daily = await _daily(client, token, second_id, sibling_id, day)
    assert (daily["count"], daily["mean"]) == (1, pytest.approx(5.0))
    async with _db.SessionLocal() as session:
        mirror = await session.get(Measurement, uuid.UUID(mirror_id))
        assert mirror.origin_id == uuid.UUID(primary_id)


@pytest.mark.asyncio
async def test_identical_overwrite_leaves_the_mirrored_copy_untouched(mirror_client):
    client = mirror_client
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    async with _db.SessionLocal() as session:
        before = (await session.get(Measurement, uuid.UUID(mirror_id))).value_ciphertext
    new = _item(member_id, day, measured_at=_at(day, 7))
    result = await _post(client, token, unit_id, [_item(member_id, day), new])
    # Answers keep the order of the readings sent, whether stored or already there.
    assert [_norm_ts(r["measured_at"]) for r in result] == [
        _norm_ts(_at(day, 6)),
        _norm_ts(_at(day, 7)),
    ]
    # The stored note stays, but a caller that may only write is not told of it.
    assert (result[0]["id"], result[0]["notes"]) == (mirror_id, None)
    [stored, _] = sorted(
        await _fetch_all(client, token, unit_id, member_id), key=lambda r: r["measured_at"]
    )
    assert stored["notes"] == "After lunch"
    async with _db.SessionLocal() as session:
        assert (await session.get(Measurement, uuid.UUID(mirror_id))).value_ciphertext == before


@pytest.mark.asyncio
async def test_overwrite_collapses_an_own_copy_beside_a_mirrored_one(mirror_client):
    client = mirror_client
    (
        token,
        (unit_id, member_id),
        (second_id, sibling_id),
        day,
        primary_id,
        mirror_id,
    ) = await _two_units(client, own=True)
    assert len(await _fetch_all(client, token, unit_id, member_id)) == 2
    await _post(client, token, unit_id, [_item(member_id, day)])
    assert [r["id"] for r in await _fetch_all(client, token, unit_id, member_id)] == [mirror_id]
    assert [r["id"] for r in await _fetch_all(client, token, second_id, sibling_id)] == [primary_id]
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 1
    assert (await _daily(client, token, second_id, sibling_id, day))["count"] == 1


@pytest.mark.asyncio
async def test_a_deleted_own_copy_marks_its_cascaded_mirrors_day_stale(client, monkeypatch):
    (
        token,
        (unit_id, member_id),
        (second_id, sibling_id),
        day,
        primary_id,
        mirror_id,
    ) = await _two_units(client)
    # Both units now hold an original and the other's copy.
    await _post(client, token, unit_id, [_item(member_id, day, overwrite=False)])
    assert len(await _fetch_all(client, token, second_id, sibling_id)) == 2
    published = []

    async def record(_redis, family_id, topic):
        published.append((str(family_id), topic))

    monkeypatch.setattr("app.api.measurement.publish_change", record)
    await _post(client, token, unit_id, [_item(member_id, day)])
    assert (second_id, "measurements") in published
    assert [r["id"] for r in await _fetch_all(client, token, unit_id, member_id)] == [mirror_id]
    assert [r["id"] for r in await _fetch_all(client, token, second_id, sibling_id)] == [primary_id]
    response = await client.get(
        f"/families/{second_id}/measurements/daily",
        headers=_auth(token),
        params={"member_id": sibling_id, "metric_type": "blood_glucose"},
    )
    assert response.json()["coverage"]["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["batch", "single"])
async def test_collapsing_an_own_copy_never_takes_a_third_units_only_reading(
    mirror_client, endpoint
):
    client = mirror_client
    (
        token,
        (unit_id, member_id),
        (second_id, sibling_id),
        day,
        primary_id,
        mirror_id,
    ) = await _two_units(client)
    third = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Third", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert third.status_code == 201, third.text
    third_id = third.json()["id"]
    members = await client.get(f"/families/{third_id}/members", headers=_auth(token))
    third_member = next(m for m in members.json() if m["is_self"])["id"]
    # The third unit joined later: its only copy is the one of A's own duplicate.
    await _post(client, token, unit_id, [_item(member_id, day, overwrite=False)])
    [only] = await _fetch_all(client, token, third_id, third_member)

    item = _item(member_id, day)
    if endpoint == "batch":
        await _post(client, token, unit_id, [item])
    else:
        response = await client.post(
            f"/families/{unit_id}/measurements",
            headers=_auth(token),
            json={**item, "source": "device"},
        )
        assert response.status_code == 201, response.text
    for family, member, kept in (
        (unit_id, member_id, mirror_id),
        (second_id, sibling_id, primary_id),
        (third_id, third_member, only["id"]),
    ):
        readings = await _fetch_all(client, token, family, member)
        assert [(r["id"], r["value"]) for r in readings] == [(kept, 5.0)]
    async with _db.SessionLocal() as session:
        moved = await session.get(Measurement, uuid.UUID(only["id"]))
        assert moved.origin_id == uuid.UUID(primary_id)


@pytest.mark.asyncio
async def test_a_third_units_differently_labelled_copy_becomes_its_own(client):
    """A connector corrects an original only while its mirrors carry the same label."""
    *_, mirror_id = await _two_units(client)
    async with _db.SessionLocal() as session:
        copy = await session.get(Measurement, uuid.UUID(mirror_id))
        third = Family(name="Third")
        own = _clone(copy, origin_id=None)
        session.add_all([third, own])
        await session.flush()
        other = _clone(copy, family_id=third.id, origin_id=own.id, source=ObservationSource.manual)
        session.add(other)
        await session.flush()
        assert await release_mirrors(session, [own], [copy]) is False
        assert other.origin_id is None
        await session.rollback()


@pytest.mark.asyncio
async def test_overwrite_keeps_one_of_two_copies_mirrored_from_two_units(mirror_client):
    client = mirror_client
    token, (unit_id, member_id), (second_id, sibling_id), day, _, _ = await _two_units(client)
    # A second original in the other unit stands in for one from a third unit.
    await _post(client, token, second_id, [_item(sibling_id, day, overwrite=False)])
    assert len(await _fetch_all(client, token, unit_id, member_id)) == 2
    [result] = await _post(client, token, unit_id, [_item(member_id, day, value=7.0)])
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [(r["id"], r["value"]) for r in readings] == [(result["id"], 7.0)]
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 1
    assert len(await _fetch_all(client, token, second_id, sibling_id)) == 2


@pytest.mark.asyncio
async def test_overwrite_replaces_a_damaged_mirrored_copy(client):
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    async with _db.SessionLocal() as session:
        row = await session.get(Measurement, uuid.UUID(mirror_id))
        row.value_ciphertext = row.value_ciphertext[:-1] + bytes([row.value_ciphertext[-1] ^ 1])
        await session.commit()
    await _post(client, token, unit_id, [_item(member_id, day)])
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [(r["id"], r["value"]) for r in readings] == [(mirror_id, 5.0)]


@pytest.mark.asyncio
async def test_an_updated_mirrored_copy_keeps_its_writers_label(mirror_client):
    client = mirror_client
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    async with _db.SessionLocal() as session:
        before = await session.get(Measurement, uuid.UUID(mirror_id))
        label = (before.source, before.source_id, before.source_app)
    await _post(
        client, token, unit_id, [_item(member_id, day, value=7.0) | {"source": "health_app"}]
    )
    async with _db.SessionLocal() as session:
        after = await session.get(Measurement, uuid.UUID(mirror_id))
        assert (after.source, after.source_id, after.source_app) == label


@pytest.mark.asyncio
async def test_overwrite_deletes_own_empty_chunk_and_preserves_other_writer_chunk(client):
    token, unit_id, member_id, day = await _packed(client)
    originals = await _fetch_all(client, token, unit_id, member_id)
    items = [
        _item(
            member_id,
            day,
            measured_at=r["measured_at"],
            value=r["value"],
            overwrite=False,
            source_app="Other app",
        )
        for r in originals
    ]
    await _post(client, token, unit_id, items)
    await _compact(unit_id)
    assert await _counts(unit_id) == (0, 2)
    overwritten = [
        _item(member_id, day, measured_at=r["measured_at"], value=7.0) for r in originals
    ]
    result = await _post(client, token, unit_id, overwritten)
    assert len(result) == 30
    assert await _counts(unit_id) == (30, 1)
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == 60
    assert {r["value"] for r in readings if r["source_app"] is None} == {7.0}
    assert [r["value"] for r in readings if r["source_app"] == "Other app"] == [
        r["value"] for r in originals
    ]
    daily = await _daily(client, token, unit_id, member_id, day)
    assert daily["count"] == 60
    assert daily["mean"] == pytest.approx((175.5 + 30 * 7.0) / 60)


@pytest.mark.asyncio
async def test_non_overwrite_keeps_existing_chunk_behavior(client):
    token, unit_id, member_id, day = await _packed(client)
    result = await _post(
        client,
        token,
        unit_id,
        [
            _item(
                member_id,
                day,
                overwrite=False,
                source_app="Other app",
            )
        ],
    )
    assert len(result) == 1
    assert await _counts(unit_id) == (1, 1)
    assert len(await _fetch_all(client, token, unit_id, member_id)) == 31


@pytest.mark.asyncio
async def test_source_id_change_replaces_packed_reading(client):
    token, unit_id, member_id, day = await _packed(client)
    source = await client.post(
        f"/families/{unit_id}/health-sources",
        headers=_auth(token),
        json={"member_id": member_id, "label": "Replacement device"},
    )
    assert source.status_code == 201, source.text
    source_id = source.json()["id"]
    result = await _post(client, token, unit_id, [_item(member_id, day)], source_id=source_id)
    assert len(result) == 1
    async with _db.SessionLocal() as session:
        assert (await session.scalar(select(MeasurementChunk))).count == 29
    readings = await _fetch_all(client, token, unit_id, member_id)
    matching = [
        r
        for r in readings
        if _norm_ts(r["measured_at"]) == datetime.datetime.fromisoformat(_at(day, 6))
    ]
    assert len(readings) == 30
    assert len(matching) == 1
    assert matching[0]["source_id"] == source_id
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("final_value", [5.0, 8.0], ids=["identical-final", "changed-final"])
@pytest.mark.parametrize("first_naive", [False, True], ids=["aware", "naive"])
async def test_later_batch_overwrite_wins_before_chunk_comparison(client, final_value, first_naive):
    token, unit_id, member_id, day = await _packed(client)
    result = await _post(
        client,
        token,
        unit_id,
        [
            _item(
                member_id,
                day,
                value=7.0,
                measured_at=_at(day, 6).removesuffix("Z") if first_naive else _at(day, 6),
            ),
            _item(member_id, day, value=final_value),
        ],
    )
    assert len(result) == 1
    async with _db.SessionLocal() as session:
        chunk = await session.scalar(select(MeasurementChunk))
        assert chunk.count == 29
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == 30
    matching = [
        r
        for r in readings
        if _norm_ts(r["measured_at"]) == datetime.datetime.fromisoformat(_at(day, 6))
    ]
    assert len(matching) == 1
    assert matching[0]["value"] == final_value


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["off", "shadow", "on"])
@pytest.mark.parametrize(
    "storage", ["packed", "compactable", "naive-compactable", "routine", "watermark"]
)
async def test_crypto_lock_precedes_probe_and_delete_for_compactable_overwrites(
    client, monkeypatch, storage, mode
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.config import get_settings
    from app.services import measurement

    monkeypatch.setattr(get_settings(), "measurement_compact_after_days", 17)
    monkeypatch.setattr(get_settings(), "measurement_compaction", mode)
    packed = storage == "packed"
    if packed:
        token, unit_id, member_id, day = await _packed(client)
    else:
        token, unit_id, member_id = await _ctx(client, "batch-lock@example.com")
        day = _day(17 if storage == "watermark" else 1 if storage == "routine" else 18)
    measured_at = _at(day, 0 if storage == "watermark" else 6)
    if storage == "naive-compactable":
        measured_at = measured_at.removesuffix("Z")
    item = _item(member_id, day, measured_at=measured_at)
    await _post(client, token, unit_id, [{**item, "overwrite": False, "value": 9.0}])
    assert await _counts(unit_id) == (1, 1 if packed else 0)
    events = []
    execute = AsyncSession.execute
    acquire = measurement.acquire_family_crypto_lock

    async def record_execute(session, statement, *args, **kwargs):
        if (
            getattr(statement, "is_select", False)
            and any(
                d["entity"] is MeasurementChunk
                for d in getattr(statement, "column_descriptions", ())
            )
            and "probe" not in events
        ):
            events.append("probe")
        if getattr(statement, "is_delete", False) and statement.table.name == "measurements":
            events.append("delete")
        return await execute(session, statement, *args, **kwargs)

    async def record_lock(session, family_id, *, blocking=False):
        assert str(family_id) == unit_id
        assert blocking
        events.append("lock")
        return await acquire(session, family_id, blocking=blocking)

    monkeypatch.setattr(AsyncSession, "execute", record_execute)
    monkeypatch.setattr(measurement, "acquire_family_crypto_lock", record_lock)
    result = await _post(client, token, unit_id, [{**item, "value": 7.0}])
    # Every mode, "off" included: the mode is per process (the CLI can pack while the
    # API reads "off"), so it can't prove no pack is in flight.
    compactable = storage not in {"routine", "watermark"}
    # Every bulk encryption takes the family lock, including the
    # ordinary-row path; compactable overwrites also lock before the chunk probe.
    expected = ["lock", "probe", "delete", "lock"] if compactable else ["probe", "delete", "lock"]
    assert events == expected
    assert len(result) == 1
    assert await _counts(unit_id) == (1, 1 if packed else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [True, False], ids=["packed", "raw-only"])
async def test_overwrite_normalizes_custom_metric_for_builtin_metric(client, packed):
    token, unit_id, member_id = await _ctx(client, "batch-custom-builtin@example.com")
    day = _day(45)
    items = [
        _item(
            member_id,
            day,
            metric_type="heart_rate",
            unit="bpm",
            value=70.0,
            measured_at=_at(day, 6, i),
            overwrite=False,
        )
        for i in range(30)
    ]
    await _post(client, token, unit_id, items)
    if packed:
        await _compact(unit_id)
        assert await _counts(unit_id) == (0, 1)
    result = await _post(
        client,
        token,
        unit_id,
        [{**items[0], "custom_metric": "hr", "overwrite": True, "value": 80.0}],
    )
    assert len(result) == 1
    assert result[0]["custom_metric"] is None
    assert await _counts(unit_id) == ((1, 1) if packed else (30, 0))
    if packed:
        async with _db.SessionLocal() as session:
            assert (await session.scalar(select(MeasurementChunk))).count == 29
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == 30
    matching = [r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(_at(day, 6))]
    assert len(matching) == 1
    assert matching[0]["id"] == result[0]["id"]
    assert matching[0]["value"] == 80.0
