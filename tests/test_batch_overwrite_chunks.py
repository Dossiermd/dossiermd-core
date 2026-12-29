"""Resumed device syncs overwrite packed history through the same batch contract."""

from __future__ import annotations

import datetime
import secrets
import uuid

import pytest
from sqlalchemy import event, select

import app.db as _db
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditAction, AuditLog
from app.models.family import FamilyMember
from app.models.measurement import Measurement, MeasurementChunk
from app.security.capability_wrap import wrap_dk_for_pat
from app.services.share_link import hash_token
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


async def _overwrite(client, token, unit_id, item, endpoint):
    if endpoint == "batch":
        [result] = await _post(client, token, unit_id, [item])
        return result
    response = await client.post(
        f"/families/{unit_id}/measurements",
        headers=_auth(token),
        json={"source": "device", **item},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _two_units(client, *, packed=False):
    """One person in units A and B, with a reading logged in B and mirrored into A."""
    token, unit_id, member_id = await _ctx(client, f"mirrored-{uuid.uuid4().hex}@example.com")
    day = _day(45)
    if packed:
        await _seed_device_days(client, token, unit_id, member_id, days=[day])
        await _compact(unit_id)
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
@pytest.mark.parametrize("endpoint", ["batch", "single"])
async def test_overwrite_with_a_new_value_is_stored_and_reaches_the_other_unit(
    mirror_client, endpoint
):
    """The unit written to lists the new value alone; the other unit keeps its original, and lists
    only that. The new value is stored there as a hidden copy."""
    client = mirror_client
    token, (unit_id, member_id), (second_id, sibling_id), day, primary_id, _ = await _two_units(
        client
    )
    item = _item(member_id, day, value=7.0)
    result = await _overwrite(client, token, unit_id, item, endpoint)
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [(r["id"], r["value"]) for r in readings] == [(result["id"], 7.0)]
    siblings = await _fetch_all(client, token, second_id, sibling_id)
    assert [(r["id"], r["value"]) for r in siblings] == [(primary_id, 5.0)]
    assert await _counts(second_id) == (2, 0)
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == 1
    assert (await _daily(client, token, second_id, sibling_id, day))["count"] == 1


@pytest.mark.asyncio
async def test_identical_batch_overwrite_leaves_the_mirrored_copy_untouched(mirror_client):
    client = mirror_client
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    # The copy arrives sealed for the family; the first read with its key files it.
    await _fetch_all(client, token, unit_id, member_id)
    async with _db.SessionLocal() as session:
        before = (await session.get(Measurement, uuid.UUID(mirror_id))).value_ciphertext
    new = _item(member_id, day, measured_at=_at(day, 7))
    result = await _post(client, token, unit_id, [_item(member_id, day), new])
    # Answers keep the order of the readings sent, whether stored or already there.
    assert [_norm_ts(r["measured_at"]) for r in result] == [
        _norm_ts(_at(day, 6)),
        _norm_ts(_at(day, 7)),
    ]
    assert result[0]["canonical_value"] == 5.0
    # The stored note stays, but a caller that may only write is not told of it.
    assert (result[0]["id"], result[0]["notes"]) == (mirror_id, None)
    [stored, _] = sorted(
        await _fetch_all(client, token, unit_id, member_id), key=lambda r: r["measured_at"]
    )
    assert stored["notes"] == "After lunch"
    async with _db.SessionLocal() as session:
        assert (await session.get(Measurement, uuid.UUID(mirror_id))).value_ciphertext == before


@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [True, False], ids=["packed", "raw-only"])
async def test_identical_single_overwrite_keeps_one_reading_in_each_unit(mirror_client, packed):
    client = mirror_client
    (
        token,
        (unit_id, member_id),
        (second_id, sibling_id),
        day,
        primary_id,
        mirror_id,
    ) = await _two_units(client, packed=packed)
    result = await _overwrite(client, token, unit_id, _item(member_id, day), "single")
    assert (result["id"], result["notes"]) == (mirror_id, None)
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert len(readings) == (30 if packed else 1)
    # The unit's own packed reading is listed instead of the copy it keeps.
    assert (mirror_id in {r["id"] for r in readings}) is not packed
    assert [r["id"] for r in await _fetch_all(client, token, second_id, sibling_id)] == [primary_id]
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == len(readings)
    assert (await _daily(client, token, second_id, sibling_id, day))["count"] == 1


@pytest.mark.asyncio
async def test_an_own_row_beside_a_mirrored_copy_is_replaced_as_usual(mirror_client):
    """The unit's own row may be the only source of a third unit's copy, so it is not dropped
    in favour of the mirrored one: the overwrite stores and mirrors the reading."""
    client = mirror_client
    token, (unit_id, member_id), (second_id, sibling_id), day, primary_id, _ = await _two_units(
        client
    )
    await _post(client, token, unit_id, [_item(member_id, day, overwrite=False)])
    [result] = await _post(client, token, unit_id, [_item(member_id, day)])
    assert [r["id"] for r in await _fetch_all(client, token, unit_id, member_id)] == [result["id"]]
    assert [r["id"] for r in await _fetch_all(client, token, second_id, sibling_id)] == [primary_id]
    assert await _counts(second_id) == (2, 0)


@pytest.mark.asyncio
async def test_a_kept_copy_still_replaces_the_units_own_packed_reading(client):
    token, (unit_id, member_id), (second_id, sibling_id), day, *_ = await _two_units(
        client, packed=True
    )
    source = await client.post(
        f"/families/{unit_id}/health-sources",
        headers=_auth(token),
        json={"member_id": member_id, "label": "Phone"},
    )
    assert source.status_code == 201, source.text
    async with _db.SessionLocal() as session:
        # A packed reading of a named source is listed beside a copy, which never has one.
        chunk = await session.scalar(select(MeasurementChunk))
        chunk.source_id = uuid.UUID(source.json()["id"])
        await session.commit()
    at = _at(day, 7)  # the packed reading at 07:00 differs from the one the other unit logs
    [primary] = await _post(
        client,
        token,
        second_id,
        [_item(sibling_id, day, overwrite=False, value=9.5, measured_at=at)],
    )
    item = _item(member_id, day, value=9.5, measured_at=at)
    await _post(client, token, unit_id, [item])
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [r["value"] for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(at)] == [9.5]
    assert (await _daily(client, token, unit_id, member_id, day))["count"] == len(readings)
    siblings = await _fetch_all(client, token, second_id, sibling_id)
    assert [r["id"] for r in siblings if r["value"] == 9.5] == [primary["id"]]


@pytest.mark.asyncio
async def test_a_kept_copy_leaves_the_units_own_equal_packed_reading(client):
    token, (unit_id, member_id), (second_id, _), day, primary_id, _ = await _two_units(
        client, packed=True
    )
    await _post(client, token, unit_id, [_item(member_id, day)])
    assert len(await _fetch_all(client, token, unit_id, member_id)) == 30
    response = await client.delete(
        f"/families/{second_id}/measurements/{primary_id}", headers=_auth(token)
    )
    assert response.status_code == 204, response.text
    # The other unit's delete takes its copy along, never the reading this unit recorded itself.
    readings = await _fetch_all(client, token, unit_id, member_id)
    at = _norm_ts(_at(day, 6))
    assert [r["value"] for r in readings if _norm_ts(r["measured_at"]) == at] == [5.0]
    assert len(readings) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["batch", "single"])
async def test_an_empty_note_is_no_note_when_comparing_a_mirrored_copy(client, endpoint):
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    item = _item(member_id, day, notes="")
    assert (await _overwrite(client, token, unit_id, item, endpoint))["id"] == mirror_id


@pytest.mark.asyncio
async def test_an_overwrite_collapses_two_equal_mirrored_copies(mirror_client):
    client = mirror_client
    token, (unit_id, member_id), (second_id, sibling_id), day, *_ = await _two_units(client)
    await _post(client, token, second_id, [_item(sibling_id, day, overwrite=False)])
    assert len(await _fetch_all(client, token, unit_id, member_id)) == 2
    [result] = await _post(client, token, unit_id, [_item(member_id, day)])
    assert [r["id"] for r in await _fetch_all(client, token, unit_id, member_id)] == [result["id"]]


@pytest.mark.asyncio
async def test_a_batch_cannot_test_guesses_of_a_mirrored_value(mirror_client):
    """Drafts told apart only by an ignored label all match one copy: answering the right guess
    with the copy's id would tell a caller that may only write what is stored."""
    client = mirror_client
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    guesses = [
        _item(member_id, day, value=value, custom_metric=f"{value}-{n}")
        for value in (4.0, 5.0, 6.0)
        for n in range(2)
    ]
    result = await _post(client, token, unit_id, guesses)
    assert mirror_id not in {r["id"] for r in result}
    assert len({r["id"] for r in result}) == len(guesses)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["batch", "single"])
@pytest.mark.parametrize("read", [False, True], ids=["write-only", "read-write"])
async def test_a_token_that_may_only_write_learns_nothing_about_a_mirrored_value(
    mirror_client, endpoint, read
):
    client = mirror_client
    token, (unit_id, member_id), (second_id, sibling_id), day, _, mirror_id = await _two_units(
        client
    )
    raw = "dmk_" + secrets.token_urlsafe(32)
    async with _db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        _epoch, vk = client._transport._device_with(str(member.user_id)).families[
            uuid.UUID(unit_id)
        ]
        session.add(
            PersonalAccessToken(
                user_id=member.user_id,
                family_id=uuid.UUID(unit_id),
                name="Scale",
                token_hash=hash_token(raw),
                last_four=raw[-4:],
                scopes=["measurements:write"] + ["measurements:read"] * read,
                read_only=False,
                write_only=False,
                wrapped_dk_standard=wrap_dk_for_pat(
                    raw,
                    family_id=uuid.UUID(unit_id),
                    dk_standard=vk[:32],
                    priv_vault_seed=vk[32:64],
                ),
            )
        )
        await session.commit()

    async def send():
        item = _item(member_id, day)  # the stored value, guessed right
        body = {"source": "device", **item}
        if endpoint == "batch":
            body = {"source": "device", "measurements": [item]}
        path = "/api/v1/measurements" + ("/batch" if endpoint == "batch" else "")
        response = await client.post(path, headers=_auth(raw), json=body)
        assert response.status_code == 201, response.text
        return response.json()[0]["id"] if endpoint == "batch" else response.json()["id"]

    if endpoint == "batch":
        keep = {"source": "device", "keep_stored": True}
        keep["measurements"] = [_item(member_id, day) | {"overwrite": False}]
        path = "/api/v1/measurements/batch"
        response = await client.post(path, headers=_auth(raw), json=keep)
        assert response.status_code == (201 if read else 403)
        assert not read or response.json() == []
    ids = [await send(), await send()]
    if read:
        assert ids == [mirror_id, mirror_id]
        assert len(await _fetch_all(client, token, second_id, sibling_id)) == 1
    else:
        # As for a wrong guess: every write is stored anew.
        assert len({mirror_id, *ids}) == 3


@pytest.mark.asyncio
async def test_overwrite_replaces_a_damaged_mirrored_copy(client):
    token, (unit_id, member_id), _, day, _, mirror_id = await _two_units(client)
    async with _db.SessionLocal() as session:
        row = await session.get(Measurement, uuid.UUID(mirror_id))
        row.value_ciphertext = row.value_ciphertext[:-1] + bytes([row.value_ciphertext[-1] ^ 1])
        await session.commit()
    new = _item(member_id, day, measured_at=_at(day, 7))
    await _post(client, token, unit_id, [_item(member_id, day), new])
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [r["value"] for r in readings] == [5.0, 5.0]
    assert mirror_id not in {r["id"] for r in readings}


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
@pytest.mark.parametrize("mode", ["off", "on"])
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
    # Both modes: the mode is per process, so "off" here can't prove no pack is in flight.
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


@pytest.mark.asyncio
async def test_many_overwrites_cost_one_lookup(client):
    token, unit_id, member_id = await _ctx(client, "batch-lookup@example.com")
    day = _day(2)
    selects: list[str] = []

    def count(_conn, _cursor, statement, *_):
        if "FROM measurements" in statement:
            selects.append(statement)

    async def cost(n):
        items = [
            _item(member_id, day, measured_at=_at(day, 6, i % 60), source_app=f"app {i // 60}")
            for i in range(n)
        ]
        await _post(client, token, unit_id, items)
        selects.clear()
        result = await _post(client, token, unit_id, [{**i, "value": 7.0} for i in items])
        assert len(result) == n
        return len(selects)

    engine = _db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        few, many = await cost(3), await cost(90)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert few == many
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [r["value"] for r in readings] == [7.0] * 90


@pytest.mark.asyncio
@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("first_overwrites", [False, True])
async def test_an_overwrite_replaces_every_earlier_reading_of_its_batch(
    client, packed, first_overwrites
):
    if packed:
        token, unit_id, member_id, day = await _packed(client)
    else:
        token, unit_id, member_id = await _ctx(client, "batch-superseded@example.com")
        day = _day(2)
    items = [
        _item(member_id, day, value=5.5, overwrite=first_overwrites),
        _item(member_id, day, value=6.0, overwrite=False),
        _item(member_id, day, value=6.5),
    ]
    result = await _post(client, token, unit_id, items)
    assert [r["value"] for r in result] == [6.5]
    at = datetime.datetime.fromisoformat(_at(day, 6))
    readings = await _fetch_all(client, token, unit_id, member_id)
    assert [r["value"] for r in readings if _norm_ts(r["measured_at"]) == at] == [6.5]
