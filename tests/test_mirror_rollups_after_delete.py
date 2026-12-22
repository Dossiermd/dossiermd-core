"""Deleting or replacing a reading refreshes the daily rollups of every unit it was mirrored to.

The mirrors go with their original (``origin_id`` ON DELETE CASCADE), so nothing else would tell
the other unit's rollup cache, and its long-window charts kept counting a reading that was gone.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import set_committed_value

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.measurement import Measurement
from app.security.kms import KMSBusy
from app.services import measurement as svc
from tests.quota_cases import legacy_create_unit
from tests.test_rollup_coverage import _auth, _ctx
from tests.test_rollup_coverage import rclient as rclient

pytestmark = pytest.mark.asyncio

DAY = "2026-06-01"


async def _two_units(client, email: str):
    token, fid, mid = await _ctx(client, email)
    other = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    return token, fid, mid, other.json()["id"]


def _reading(mid: str, hour: int, value: float, day: str = DAY, **extra) -> dict:
    return {
        "member_id": mid,
        "metric_type": "heart_rate",
        "unit": "bpm",
        "value": value,
        "measured_at": f"{day}T{hour:02}:00:00Z",
    } | extra


async def _log(client, token, fid, body) -> str:
    r = await client.post(f"/families/{fid}/measurements", headers=_auth(token), json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _days(client, token, fid) -> dict[str, tuple[int, float]]:
    """{day: (count, max)}, only while the unit's cache says it is complete."""
    r = await client.get(
        f"/families/{fid}/measurements/daily",
        headers=_auth(token),
        params={"start": "2026-05-01", "end": "2026-07-01"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["coverage"]["complete"] is True
    return {d["day"]: (d["count"], d["max"]) for d in r.json()["days"]}


async def _delete(client, token, fid, mid, reading_id, bulk: bool):
    r = await client.delete(
        f"/families/{fid}/measurements" + ("" if bulk else f"/{reading_id}"),
        headers=_auth(token),
        params={"member_id": mid, "source": "manual"} if bulk else {},
    )
    assert r.status_code == 204, r.text


@pytest.mark.parametrize("bulk", [False, True])
async def test_a_delete_refreshes_the_mirror_units_day(rclient, monkeypatch, bulk):
    token, fid, mid, dst = await _two_units(rclient, f"mirror-day-{bulk}@example.com")
    gone = await _log(rclient, token, fid, _reading(mid, 8, 61))
    # A reading of another source, on the same day, survives both kinds of delete.
    await _log(rclient, token, fid, _reading(mid, 9, 90, source="device"))
    assert await _days(rclient, token, dst) == {DAY: (2, 90)}

    published = []

    async def record(redis, family_id, resource):
        published.append((str(family_id), resource))

    monkeypatch.setattr("app.api.measurement.publish_change", record)
    await _delete(rclient, token, fid, mid, gone, bulk)

    assert await _days(rclient, token, fid) == {DAY: (1, 90)}
    assert await _days(rclient, token, dst) == {DAY: (1, 90)}
    # Clients open on either unit hear about it, once.
    assert sorted(published) == sorted([(fid, "measurements"), (dst, "measurements")])


@pytest.mark.parametrize("bulk", [False, True])
async def test_an_emptied_day_leaves_the_mirror_units_chart(rclient, bulk):
    token, fid, mid, dst = await _two_units(rclient, f"mirror-empty-{bulk}@example.com")
    gone = await _log(rclient, token, fid, _reading(mid, 8, 61))
    assert await _days(rclient, token, dst) == {DAY: (1, 61)}
    await _delete(rclient, token, fid, mid, gone, bulk)
    assert await _days(rclient, token, dst) == {}


async def test_deleting_the_copy_leaves_the_original(rclient):
    token, fid, mid, dst = await _two_units(rclient, "mirror-copy@example.com")
    await _log(rclient, token, fid, _reading(mid, 8, 61))
    r = await rclient.get(
        f"/families/{dst}/measurements", headers=_auth(token), params={"start": "2026-05-01"}
    )
    [copy] = r.json()
    await _delete(rclient, token, dst, copy["member_id"], copy["id"], False)
    assert await _days(rclient, token, dst) == {}
    assert await _days(rclient, token, fid) == {DAY: (1, 61)}


@pytest.mark.parametrize("path", ["measurements", "measurements/batch"])
async def test_an_overwrite_clears_the_day_a_moved_original_left_its_copy_on(rclient, path):
    """An edit moves the original only. Overwriting it deletes the copy still on the old day."""
    token, fid, mid, dst = await _two_units(rclient, f"mirror-{len(path)}@example.com")
    rid = await _log(rclient, token, fid, _reading(mid, 8, 61))
    r = await rclient.patch(
        f"/families/{fid}/measurements/{rid}",
        headers=_auth(token),
        json={"measured_at": "2026-06-03T08:00:00Z"},
    )
    assert r.status_code == 200, r.text
    assert await _days(rclient, token, dst) == {DAY: (1, 61)}

    body = _reading(mid, 8, 70, "2026-06-03", overwrite=True)
    if path.endswith("batch"):
        body = {"source": "manual", "measurements": [body]}
    r = await rclient.post(f"/families/{fid}/{path}", headers=_auth(token), json=body)
    assert r.status_code == 201, r.text
    assert await _days(rclient, token, dst) == {"2026-06-03": (1, 70)}


async def test_an_ordinary_overwrite_recomputes_no_extra_day(rclient, monkeypatch):
    """Phones overwrite on every sync: the new copy already refreshed the day it shares."""
    token, fid, mid, dst = await _two_units(rclient, "mirror-same@example.com")
    await _log(rclient, token, fid, _reading(mid, 8, 61))

    refreshed = []
    real = svc._refresh_rollups

    async def record(session, **kwargs):
        refreshed.append(str(kwargs["family_id"]))
        await real(session, **kwargs)

    monkeypatch.setattr(svc, "_refresh_rollups", record)
    await _log(rclient, token, fid, _reading(mid, 8, 70, overwrite=True))
    assert sorted(refreshed) == sorted([fid, dst])


@pytest.mark.parametrize("bulk", [False, True])
async def test_a_mirror_unit_without_keys_is_marked_stale(rclient, monkeypatch, bulk):
    """The delete goes ahead as before; the other unit's cache stops claiming to be complete."""
    token, fid, mid, dst = await _two_units(rclient, f"mirror-keyless-{bulk}@example.com")
    gone = await _log(rclient, token, fid, _reading(mid, 8, 61))

    async def lacks(session, family_id):
        return str(family_id) == dst

    monkeypatch.setattr(svc, "lacks_keys_to_replace", lacks)
    await _delete(rclient, token, fid, mid, gone, bulk)
    async with db.SessionLocal() as session:
        assert (await svc.rollup_coverage(session, uuid.UUID(dst)))["complete"] is False
        assert (await svc.rollup_coverage(session, uuid.UUID(fid)))["complete"] is True


@pytest.mark.parametrize("bulk", [False, True])
async def test_a_damaged_reading_in_the_mirror_unit_does_not_stop_the_delete(rclient, bulk):
    token, fid, mid, dst = await _two_units(rclient, f"mirror-damaged-{bulk}@example.com")
    gone = await _log(rclient, token, fid, _reading(mid, 8, 61))
    kept = await _log(rclient, token, fid, _reading(mid, 9, 90, source="device"))
    async with db.SessionLocal() as session:
        copy = await session.scalar(
            select(Measurement).where(Measurement.origin_id == uuid.UUID(kept))
        )
        blob = bytearray(copy.value_ciphertext)
        blob[-1] ^= 1
        copy.value_ciphertext = copy.canonical_value_ciphertext = bytes(blob)
        await session.commit()
        unwraps = (
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.family_id == uuid.UUID(dst), AuditLog.action == AuditAction.key_unwrap)
        )
        before = await session.scalar(unwraps)
    await _delete(rclient, token, fid, mid, gone, bulk)
    assert await _days(rclient, token, fid) == {DAY: (1, 90)}
    async with db.SessionLocal() as session:
        assert await session.scalar(unwraps) == before + 1  # opening the unit stays audited
        assert await session.get(Measurement, uuid.UUID(gone)) is None
        assert (await svc.rollup_coverage(session, uuid.UUID(dst)))["complete"] is False


@pytest.mark.parametrize(
    "refusal",
    [HTTPException(428, "stale keys"), KMSBusy(1), LookupError(), RuntimeError("unwrap refused")],
    ids=lambda e: type(e).__name__,
)
async def test_a_mirror_unit_that_cannot_be_opened_does_not_stop_the_delete(
    rclient, monkeypatch, refusal
):
    token, fid, mid, dst = await _two_units(rclient, f"closed-{type(refusal).__name__}@example.com")
    gone = await _log(rclient, token, fid, _reading(mid, 8, 61))
    real = svc.open_family_cipher

    def refuse(session, family_id, *args, **kwargs):
        if str(family_id) == dst:
            raise refusal
        return real(session, family_id, *args, **kwargs)

    monkeypatch.setattr(svc, "open_family_cipher", refuse)
    await _delete(rclient, token, fid, mid, gone, False)
    async with db.SessionLocal() as session:
        assert (await svc.rollup_coverage(session, uuid.UUID(dst)))["complete"] is False


async def test_mirror_keys_use_the_stored_name(rclient):
    """A row in memory can carry its series name where the column holds a blind index; a key
    built from it would match no bucket."""
    token, fid, mid, dst = await _two_units(rclient, "mirror-stored@example.com")
    rid = await _log(
        rclient,
        token,
        fid,
        _reading(mid, 8, 5, metric_type="other", custom_metric="Mood", unit=None),
    )
    async with db.SessionLocal() as session:
        mirror = await session.scalar(
            select(Measurement).where(Measurement.origin_id == uuid.UUID(rid))
        )
        set_committed_value(mirror, "custom_metric", "shown")
        keys = await svc.mirror_rollup_keys(session, [uuid.UUID(rid)])
    [(member, metric, name, day)] = keys[uuid.UUID(dst)]
    assert (member, metric, name, str(day)) == (mirror.member_id, mirror.metric_type, "Mood", DAY)
