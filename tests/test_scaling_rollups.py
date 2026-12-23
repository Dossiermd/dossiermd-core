"""Tier-1 per-day measurement rollups — the durable answer to "a CGM over decades
makes the all-time chart decrypt millions of raw rows."

Covers:
* logging readings creates/updates the day's rollup with the right count/sum/min/max
  (verified by decrypting the stored payload AND via the wide-window daily endpoint);
* deleting a reading recomputes the day (and removes the rollup when the day empties);
* the wide-window daily endpoint returns per-day aggregates matching a manual
  aggregation of the raw rows (incl. BP's second value);
* narrow-window raw reads are unchanged (still individual readings, not aggregates);
* backfill_rollups rebuilds the cache from raw rows.

The conftest ``client`` fixture doesn't create the rollup table (it's a subset schema),
so ``rclient`` creates it on the test engine first — the rollup maintenance no-ops
when the table is absent, so existing suites are unaffected.
"""

from __future__ import annotations

import datetime
import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _at(day: str, hour: int = 12) -> str:
    return f"{day}T{hour:02d}:00:00+00:00"


async def _log(
    client,
    token: str,
    unit_id: str,
    self_id: str,
    *,
    value: float,
    day: str,
    hour: int = 12,
    metric: str = "weight",
    unit: str = "kg",
    value2: float | None = None,
):
    body = {
        "member_id": self_id,
        "metric_type": metric,
        "unit": unit,
        "value": value,
        "measured_at": _at(day, hour),
    }
    if value2 is not None:
        body["value2"] = value2
    r = await client.post(f"/families/{unit_id}/measurements", json=body, headers=_auth(token))
    assert r.status_code == 201, r.text
    return r.json()


@pytest_asyncio.fixture
async def rclient(client):
    """The standard ASGI client, plus the rollup table created on the test engine."""
    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup

    async with _db.SessionLocal() as s:
        conn = await s.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await s.commit()
    return client


async def _daily_raw(client, token, unit_id, member_id, metric="weight", **params):
    """The full envelope: {"coverage": {...}, "days": [...]}."""
    q = {"member_id": member_id, "metric_type": metric}
    q.update({k: v for k, v in params.items() if v is not None})
    r = await client.get(f"/families/{unit_id}/measurements/daily", params=q, headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()


async def _daily(client, token, unit_id, member_id, metric="weight", start=None, end=None, **kw):
    return (
        await _daily_raw(client, token, unit_id, member_id, metric, start=start, end=end, **kw)
    )["days"]


@pytest.mark.asyncio
async def test_logging_builds_rollup_with_correct_aggregate(rclient):
    """Three readings on one day → one rollup row whose decrypted payload has the right
    count/sum/min/max/first/last, and the daily endpoint reflects it."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-build@example.com")
    await _log(rclient, token, unit_id, self_id, value=80.0, day="2026-01-10", hour=6)
    await _log(rclient, token, unit_id, self_id, value=84.0, day="2026-01-10", hour=12)
    await _log(rclient, token, unit_id, self_id, value=82.0, day="2026-01-10", hour=20)

    # Decrypt the stored rollup payload directly.
    import app.db as _db
    from app.models.measurement import (
        DAY_BUCKET_HOUR,
        GRAIN_DAY,
        GRAIN_HOUR,
        MeasurementDailyRollup,
    )
    from app.security.principal import Principal
    from tests.device_transport import open_family_cipher

    fam = uuid.UUID(unit_id)
    async with _db.SessionLocal() as s:
        row = (
            await s.execute(
                select(MeasurementDailyRollup).where(
                    MeasurementDailyRollup.family_id == fam,
                    MeasurementDailyRollup.grain == GRAIN_DAY,
                )
            )
        ).scalar_one()
        assert row.day == datetime.date(2026, 1, 10)
        assert row.hour == DAY_BUCKET_HOUR
        # The same write also maintains the hour buckets — one per hour that has
        # readings, never one per hour of the day.
        hours = list(
            (
                await s.execute(
                    select(MeasurementDailyRollup)
                    .where(
                        MeasurementDailyRollup.family_id == fam,
                        MeasurementDailyRollup.grain == GRAIN_HOUR,
                    )
                    .order_by(MeasurementDailyRollup.hour.asc())
                )
            ).scalars()
        )
        assert [h.hour for h in hours] == [6, 12, 20]
        async with open_family_cipher(s, fam, Principal.worker("test"), reason="t") as c:
            payload = json.loads(
                c.decrypt_str(row.payload_ciphertext, context=row.aad_context("payload_ciphertext"))
            )
            hour_payloads = [
                json.loads(
                    c.decrypt_str(h.payload_ciphertext, context=h.aad_context("payload_ciphertext"))
                )
                for h in hours
            ]
    # Each hour bucket holds exactly its own reading — the hour's min IS that reading,
    # so an excursion is never averaged away by the day it happened in.
    assert [p["count"] for p in hour_payloads] == [1, 1, 1]
    assert [p["min"] for p in hour_payloads] == pytest.approx([80.0, 84.0, 82.0])
    # Hour buckets compose back into the day exactly — that identity is what lets a wide
    # chart mix grains without changing what the data says.
    assert sum(p["count"] for p in hour_payloads) == payload["count"]
    assert sum(p["sum"] for p in hour_payloads) == pytest.approx(payload["sum"])
    assert min(p["min"] for p in hour_payloads) == pytest.approx(payload["min"])
    assert max(p["max"] for p in hour_payloads) == pytest.approx(payload["max"])
    assert payload["count"] == 3
    assert payload["sum"] == pytest.approx(246.0)
    assert payload["min"] == pytest.approx(80.0)
    assert payload["max"] == pytest.approx(84.0)
    assert payload["first"] == pytest.approx(80.0)  # 06:00
    assert payload["last"] == pytest.approx(82.0)  # 20:00

    days = await _daily(rclient, token, unit_id, self_id)
    assert len(days) == 1
    d = days[0]
    assert d["day"] == "2026-01-10"
    assert d["count"] == 3
    assert d["mean"] == pytest.approx(82.0)
    assert d["min"] == pytest.approx(80.0)
    assert d["max"] == pytest.approx(84.0)
    assert d["sd"] is not None and d["sd"] > 0


@pytest.mark.asyncio
async def test_delete_recomputes_and_removes_rollup(rclient):
    """Deleting one of two readings recomputes the day; deleting the last removes the row."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-del@example.com")
    a = await _log(rclient, token, unit_id, self_id, value=70.0, day="2026-02-01", hour=8)
    await _log(rclient, token, unit_id, self_id, value=72.0, day="2026-02-01", hour=18)

    days = await _daily(rclient, token, unit_id, self_id)
    assert days[0]["count"] == 2 and days[0]["mean"] == pytest.approx(71.0)

    r = await rclient.delete(f"/families/{unit_id}/measurements/{a['id']}", headers=_auth(token))
    assert r.status_code == 204, r.text
    days = await _daily(rclient, token, unit_id, self_id)
    assert len(days) == 1
    assert days[0]["count"] == 1 and days[0]["mean"] == pytest.approx(72.0)

    # Delete the survivor → the day is empty → its rollup is removed.
    raw = (
        await rclient.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "start": "2020-01-01T00:00:00+00:00"},
            headers=_auth(token),
        )
    ).json()
    for m in raw:
        await rclient.delete(f"/families/{unit_id}/measurements/{m['id']}", headers=_auth(token))
    days = await _daily(rclient, token, unit_id, self_id)
    assert days == []


@pytest.mark.asyncio
async def test_wide_window_daily_matches_manual_aggregation(rclient):
    """The daily endpoint's per-day aggregates equal a manual grouping of the raw rows,
    across several days."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-wide@example.com")
    logged: dict[str, list[float]] = {}
    plan = [
        ("2025-06-01", [90.0, 92.0]),
        ("2025-06-02", [88.0]),
        ("2025-08-15", [85.0, 86.0, 87.0]),
    ]
    for day, vals in plan:
        for i, v in enumerate(vals):
            await _log(rclient, token, unit_id, self_id, value=v, day=day, hour=6 + i)
        logged[day] = vals

    days = await _daily(rclient, token, unit_id, self_id, start="2025-01-01")
    by_day = {d["day"]: d for d in days}
    assert set(by_day) == set(logged)
    for day, vals in logged.items():
        d = by_day[day]
        assert d["count"] == len(vals)
        assert d["mean"] == pytest.approx(sum(vals) / len(vals))
        assert d["min"] == pytest.approx(min(vals))
        assert d["max"] == pytest.approx(max(vals))

    # A start filter past the earliest day drops it.
    later = await _daily(rclient, token, unit_id, self_id, start="2025-07-01")
    assert {d["day"] for d in later} == {"2025-08-15"}


@pytest.mark.asyncio
async def test_blood_pressure_rollup_carries_second_value(rclient):
    """BP rollups aggregate both systolic (value) and diastolic (value2)."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-bp@example.com")
    await _log(
        rclient,
        token,
        unit_id,
        self_id,
        value=120.0,
        value2=80.0,
        day="2026-03-03",
        hour=8,
        metric="blood_pressure",
        unit="mmHg",
    )
    await _log(
        rclient,
        token,
        unit_id,
        self_id,
        value=130.0,
        value2=84.0,
        day="2026-03-03",
        hour=20,
        metric="blood_pressure",
        unit="mmHg",
    )
    days = await _daily(rclient, token, unit_id, self_id, metric="blood_pressure")
    assert len(days) == 1
    d = days[0]
    assert d["mean"] == pytest.approx(125.0)
    assert d["value2_mean"] == pytest.approx(82.0)
    assert d["value2_min"] == pytest.approx(80.0)
    assert d["value2_max"] == pytest.approx(84.0)


@pytest.mark.asyncio
async def test_narrow_raw_read_is_unchanged(rclient):
    """The raw GET /measurements path still returns individual readings (not aggregated)
    even with rollups being maintained alongside."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-raw@example.com")
    await _log(rclient, token, unit_id, self_id, value=75.0, day="2026-04-01", hour=9)
    await _log(rclient, token, unit_id, self_id, value=76.0, day="2026-04-01", hour=15)

    raw = (
        await rclient.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "start": "2026-03-01T00:00:00+00:00"},
            headers=_auth(token),
        )
    ).json()
    assert len(raw) == 2  # two separate readings, not one aggregate
    assert sorted(m["value"] for m in raw) == [75.0, 76.0]


@pytest.mark.asyncio
async def test_backfill_rebuilds_rollups(rclient):
    """Wiping the rollups and running backfill_rollups reconstructs them from raw rows."""
    token, unit_id, self_id = await _ctx(rclient, "rollup-backfill@example.com")
    await _log(rclient, token, unit_id, self_id, value=60.0, day="2026-05-05", hour=7)
    await _log(rclient, token, unit_id, self_id, value=62.0, day="2026-05-05", hour=19)
    await _log(rclient, token, unit_id, self_id, value=61.0, day="2026-05-06", hour=7)

    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups

    fam = uuid.UUID(unit_id)
    # Wipe the cache, confirm it's gone, then rebuild.
    async with _db.SessionLocal() as s:
        await s.execute(
            MeasurementDailyRollup.__table__.delete().where(MeasurementDailyRollup.family_id == fam)
        )
        await s.commit()
    assert await _daily(rclient, token, unit_id, self_id) == []

    async with _db.SessionLocal() as s:
        made = await backfill_rollups(s, fam, Principal.worker("backfill"))
        await s.commit()
    assert made == 2  # two distinct days

    days = await _daily(rclient, token, unit_id, self_id)
    by_day = {d["day"]: d for d in days}
    assert by_day["2026-05-05"]["count"] == 2
    assert by_day["2026-05-05"]["mean"] == pytest.approx(61.0)
    assert by_day["2026-05-06"]["count"] == 1
