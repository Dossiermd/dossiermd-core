"""The first sync after a sign-in sends a whole year. Nobody asked it to replace anything, so it
adds only what is missing: a reading that is stored, wherever it came from, stays as it is."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app import db
from app.models.measurement import Measurement
from app.services.profile_sync import leave_copies
from tests.read_budget_cases import capture_sql
from tests.test_device_precedence import ago, iso, reading
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_one_reading_per_unit import _listed, _self_in
from tests.test_phone_day_totals import DAY, MORNING, NOON, total
from tests.test_reimport_sources import _batch, _from_an_archive, _packed, _source
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _grant, _reading, _rows

pytestmark = pytest.mark.asyncio


async def _keep(client, token, unit, *rows, expect=201, headers=None):
    r = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token) | (headers or {}),
        params={"report_skipped_cloud": True},
        json={"source": "health_app", "keep_stored": True, "measurements": list(rows)},
    )
    assert r.status_code == expect, r.text
    return r.json()


async def _nothing(client, token, unit, source) -> None:
    pass


def _series(member, name, value=5, **over):
    return reading(member, value=value) | {
        "metric_type": "other",
        "custom_metric": name,
        "unit": "ms",
        **over,
    }


@pytest.mark.parametrize("before", [_nothing, _from_an_archive, _packed])
async def test_a_first_sync_adds_only_what_is_missing(client, before):
    token, a, a_self, _ = await _two_units(client, f"keep{before.__name__}@example.com")
    source = await _source(client, token, a, a_self)
    rows = [
        reading(a_self, value=61, measured_at=iso(ago(300) + timedelta(minutes=n)))
        for n in range(31)
    ]
    await _batch(client, token, a, source, *rows[:30])
    await before(client, token, a, source)
    sent = [r | {"value": 70} for r in rows]
    out = await _keep(client, token, a, *sent)
    assert ([m["value"] for m in out["measurements"]], out["skipped_stored"]) == ([70], 30)
    assert sorted(await _listed(client, token, a, a_self)) == [61] * 30 + [70]


async def test_other_readings_of_the_same_moment_do_not_count(client):
    token, a, a_self, _ = await _two_units(client, "keep-others@example.com")
    row = reading(a_self, value=61)
    others = [
        row | {"value": 62, "source_app": None},
        row | {"value": 63, "source_app": "Garmin"},
        row | {"value": 64, "source": "manual", "source_app": None},
    ]
    await _batch(client, token, a, None, *others)
    assert (await _keep(client, token, a, row))["skipped_stored"] == 0


async def test_a_days_total_is_known_by_its_day(client):
    token, a, a_self, _ = await _two_units(client, "keep-total@example.com")
    await _batch(client, token, a, None, total(a_self, 800, MORNING))
    other_day = (DAY - timedelta(days=3)).isoformat()
    out = await _keep(
        client,
        token,
        a,
        total(a_self, 700, NOON, overwrite=False),
        total(a_self, 500, NOON - timedelta(days=3), total_day=other_day, overwrite=False),
    )
    assert ([m["value"] for m in out["measurements"]], out["skipped_stored"]) == ([500], 1)
    # The phone asks for its totals to be replaced: they grow until the day is over.
    out = await _keep(client, token, a, total(a_self, 9000, NOON))
    assert ([m["value"] for m in out["measurements"]], out["skipped_stored"]) == ([9000], 0)
    assert sorted(await _listed(client, token, a, a_self)) == [500, 9000]


async def test_a_custom_series_is_known_by_its_name(client):
    token, a, a_self, _ = await _two_units(client, "keep-custom@example.com")
    await _batch(client, token, a, None, _series(a_self, "hrv"))
    await _from_an_archive(client, token, a, None)
    out = await _keep(client, token, a, _series(a_self, "hrv", 9), _series(a_self, "body_fat", 9))
    assert [m["custom_metric"] for m in out["measurements"]] == ["body_fat"]
    assert out["skipped_stored"] == 1
    r = await client.get(f"/families/{a}/measurements", headers=_auth(token))
    assert {(m["custom_metric"], m["value"]) for m in r.json()} == {("hrv", 5), ("body_fat", 9)}


async def test_a_replacement_in_the_same_batch_still_replaces(client):
    token, a, a_self, _ = await _two_units(client, "keep-mixed@example.com")
    row = reading(a_self, value=61)
    await _batch(client, token, a, None, row)
    out = await _keep(client, token, a, row | {"value": 70, "overwrite": True}, row | {"value": 71})
    assert ([m["value"] for m in out["measurements"]], out["skipped_stored"]) == ([71], 0)
    assert await _listed(client, token, a, a_self) == [71]


@pytest.mark.parametrize("left", [False, True])
async def test_a_copy_from_another_unit_counts(client, left):
    token, a, a_self, b = await _two_units(client, f"keep-copy-{left}@example.com")
    b_self = await _self_in(client, token, b)
    await _batch(client, token, a, None, reading(a_self, value=61))
    if left:
        async with db.SessionLocal() as session:
            ids = select(Measurement.id).where(Measurement.family_id == uuid.UUID(b))
            await leave_copies(session, await session.scalars(ids))
            await session.commit()
    assert (await _keep(client, token, b, reading(b_self, value=70)))["skipped_stored"] == 1
    assert await _listed(client, token, b, b_self) == [61]


async def test_a_reading_sent_twice_in_one_batch_is_stored_once(client):
    token, a, a_self, _ = await _two_units(client, "keep-twice@example.com")
    out = await _keep(client, token, a, reading(a_self, value=61), reading(a_self, value=62))
    assert [m["value"] for m in out["measurements"]] == [62]


@pytest.mark.parametrize("kind", [{}, {"metric_type": "other", "custom_metric": "hrv_sdnn"}])
async def test_it_costs_the_same_for_many_readings(client, kind):
    token, a, a_self, _ = await _two_units(client, f"keep-cost{len(kind)}@example.com")
    sent = []
    for count in (10, 200):
        rows = [
            reading(a_self, value=60, measured_at=iso(ago(n + 1)), **kind) for n in range(count)
        ]
        await _keep(client, token, a, *rows)
        async with db.SessionLocal() as session:
            with capture_sql(session) as statements:
                assert (await _keep(client, token, a, *rows))["skipped_stored"] == count
        sent.append(len(statements))
    assert sent[1] - sent[0] <= 3


async def test_it_needs_the_keys_and_lets_later_uploads_without_them_find_the_reading(client):
    uid, fid, mid, _tv, dk_std, *_ = await _seed_tno_family(email="keep-keys@example.com")
    from tests.session_cases import issue_access

    token = await issue_access(uid)
    batch = f"/families/{fid}/measurements/batch"
    auth = {"Authorization": f"Bearer {token}"}
    at = "2026-06-01T10:00:00Z"

    async def send(headers, **body):
        return await client.post(
            batch,
            headers=auth | headers,
            json={"measurements": [_reading(mid, at, **body)]} | extra,
        )

    extra: dict = {}
    r = await send({"X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch)})
    assert r.status_code == 201, r.text
    async with db.SessionLocal() as session:
        await session.execute(update(Measurement).values(written_by_user_id=None))
        await session.commit()
    extra = {"keep_stored": True}
    for headers in ({}, MARKER):
        r = await send(headers)
        assert (r.status_code, r.json()["detail"]["code"]) == (428, "vault_locked")
    r = await send({"X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch)})
    assert (r.status_code, r.json()) == (201, [])
    extra = {}
    r = await send(MARKER, overwrite=True)
    assert (r.status_code, r.json()) == (201, [])
    [row] = await _rows(fid)
    assert row.written_by_user_id == uid
