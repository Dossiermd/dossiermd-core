"""The rollup cache must say EXACTLY what the raw readings say.

The whole point of serving wide charts from aggregates is speed without losing what the
data means. That only holds if the aggregate is a faithful summary — so these are
property tests over the raw rows, not spot checks of hand-picked numbers:

* every bucket's count/sum/min/max/first/last equals a direct aggregation of the raw
  readings in that bucket;
* hour buckets compose back into their day EXACTLY (the identity that lets a chart mix
  grains without changing the answer);
* the extremes are the real extremes, and ``min_at``/``max_at`` point at the readings
  they came from — a chart drawing the band is drawing true values;
* the variance is computed stably, so a CGM sitting near 5.5 mmol/L reports a real SD
  rather than floating-point noise.

If any of these fail, a bucketed chart is lying, and the correct response is to stop
serving buckets — not to loosen the test.
"""

from __future__ import annotations

import datetime
import json
import math
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.models.measurement import (
    DAY_BUCKET_HOUR,
    GRAIN_DAY,
    GRAIN_HOUR,
    MeasurementDailyRollup,
)
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "T",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return token, unit_id, next(m for m in members if m["is_self"])["id"]


@pytest_asyncio.fixture
async def rclient(client):
    import app.db as _db

    async with _db.SessionLocal() as s:
        conn = await s.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await s.commit()
    return client


def _cgm_values(n: int, *, seed: int) -> list[float]:
    """A glucose-shaped series: tight spread around a large mean — the case where the
    naive Σx² variance identity loses its significant digits."""
    out, x = [], seed
    for _ in range(n):
        x = (1103515245 * x + 12345) % 2147483648
        out.append(round(5.5 + (x % 400 - 200) / 1000.0, 3))
    return out


@pytest.mark.asyncio
async def test_buckets_reproduce_the_raw_readings_exactly(rclient):
    import app.db as _db
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, unit_id, self_id = await _ctx(rclient, "fidelity@example.com")
    # Two days, several readings per hour, at hours that are NOT contiguous — so an
    # off-by-one in hour bucketing shows up rather than being masked by a full day.
    plan: dict[tuple[str, int], list[float]] = {}
    values = _cgm_values(36, seed=17)
    i = 0
    for day in ("2026-03-01", "2026-03-02"):
        for hour in (0, 5, 13, 23):
            vals = values[i : i + 3]
            i += 3
            plan[(day, hour)] = vals
            for minute, v in zip((3, 17, 41), vals, strict=True):
                r = await rclient.post(
                    f"/families/{unit_id}/measurements",
                    json={
                        "member_id": self_id,
                        "metric_type": "blood_glucose",
                        "unit": "mmol/L",
                        "value": v,
                        "measured_at": f"{day}T{hour:02d}:{minute:02d}:00+00:00",
                    },
                    headers=_auth(token),
                )
                assert r.status_code == 201, r.text

    fam = uuid.UUID(unit_id)
    async with _db.SessionLocal() as s:
        rows = list(
            (
                await s.execute(
                    select(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == fam)
                )
            ).scalars()
        )
        async with open_family_cipher(s, fam, Principal.worker("test"), reason="t") as c:
            payloads = {
                (r.day.isoformat(), r.grain, r.hour): json.loads(
                    c.decrypt_str(r.payload_ciphertext, context=r.aad_context("payload_ciphertext"))
                )
                for r in rows
            }

    # --- every HOUR bucket is exactly its own readings -------------------------------
    for (day, hour), vals in plan.items():
        p = payloads[(day, GRAIN_HOUR, hour)]
        assert p["count"] == len(vals)
        assert p["sum"] == pytest.approx(sum(vals))
        assert p["min"] == pytest.approx(min(vals))
        assert p["max"] == pytest.approx(max(vals))
        assert p["first"] == pytest.approx(vals[0])  # readings were logged ascending
        assert p["last"] == pytest.approx(vals[-1])
        # The extreme timestamps must point at the readings that actually held them.
        assert p["min_at"][:13] == f"{day}T{hour:02d}"
        assert p["max_at"][:13] == f"{day}T{hour:02d}"

    # --- no bucket exists for an hour with no readings --------------------------------
    for day in ("2026-03-01", "2026-03-02"):
        for hour in range(24):
            present = (day, GRAIN_HOUR, hour) in payloads
            assert present == ((day, hour) in plan), f"{day} {hour:02d}: unexpected bucket state"

    # --- HOUR buckets compose back into the DAY, exactly ------------------------------
    for day in ("2026-03-01", "2026-03-02"):
        d = payloads[(day, GRAIN_DAY, DAY_BUCKET_HOUR)]
        day_vals = [v for (dd, _h), vs in plan.items() if dd == day for v in vs]
        hours = [p for (dd, g, _h), p in payloads.items() if dd == day and g == GRAIN_HOUR]
        assert d["count"] == len(day_vals) == sum(p["count"] for p in hours)
        assert d["sum"] == pytest.approx(sum(day_vals))
        assert d["sum"] == pytest.approx(sum(p["sum"] for p in hours))
        assert (
            d["min"] == pytest.approx(min(day_vals)) == pytest.approx(min(p["min"] for p in hours))
        )
        assert (
            d["max"] == pytest.approx(max(day_vals)) == pytest.approx(max(p["max"] for p in hours))
        )

    # --- the variance is the real variance, not cancellation noise --------------------
    for day in ("2026-03-01", "2026-03-02"):
        d = payloads[(day, GRAIN_DAY, DAY_BUCKET_HOUR)]
        day_vals = [v for (dd, _h), vs in plan.items() if dd == day for v in vs]
        mean = sum(day_vals) / len(day_vals)
        expected_m2 = sum((v - mean) ** 2 for v in day_vals)
        assert d["m2"] == pytest.approx(expected_m2, rel=1e-9)
        # The naive identity it replaced would be materially worse here; assert the
        # stored value is usable as a real SD (positive, and matching numpy-free maths).
        assert math.sqrt(d["m2"] / d["count"]) == pytest.approx(
            math.sqrt(sum((v - mean) ** 2 for v in day_vals) / len(day_vals)), rel=1e-9
        )


@pytest.mark.asyncio
async def test_daily_endpoint_reports_the_true_extremes_and_unit(rclient):
    """What the API hands a chart must equal what the readings say — including the unit,
    because a glucose band in mmol/L against mg/dL values is off by 18x."""
    token, unit_id, self_id = await _ctx(rclient, "fidelity-api@example.com")
    vals = [4.1, 12.9, 5.0]  # a hypo-ish low and a clear spike in the same day
    for hour, v in zip((7, 14, 21), vals, strict=True):
        r = await rclient.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": v,
                "measured_at": f"2026-04-04T{hour:02d}:00:00+00:00",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    body = (
        await rclient.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "blood_glucose", "grain": "day"},
            headers=_auth(token),
        )
    ).json()
    day = body["days"][0]
    assert day["min"] == pytest.approx(4.1), "the low must survive into the band"
    assert day["max"] == pytest.approx(12.9), "the spike must survive into the band"
    assert day["mean"] == pytest.approx(sum(vals) / 3)
    assert day["total"] == pytest.approx(sum(vals))
    assert day["unit"] == "mmol/L"
    assert day["mixed_units"] is False
    assert day["grain"] == "day" and day["hour"] == -1
    assert day["min_at"].startswith("2026-04-04T07")
    assert day["max_at"].startswith("2026-04-04T14")

    hourly = (
        await rclient.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "blood_glucose", "grain": "hour"},
            headers=_auth(token),
        )
    ).json()["days"]
    assert [h["hour"] for h in hourly] == [7, 14, 21]
    assert [h["min"] for h in hourly] == pytest.approx(vals)


@pytest.mark.asyncio
async def test_mixed_known_units_share_only_canonical_arithmetic(rclient):
    """Known units normalize before summing, preserving exact canonical extrema."""
    token, unit_id, self_id = await _ctx(rclient, "fidelity-units@example.com")
    for hour, (v, unit) in enumerate([(80.0, "kg"), (178.0, "lb")], start=8):
        r = await rclient.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "weight",
                "unit": unit,
                "value": v,
                "measured_at": f"2026-05-05T{hour:02d}:00:00+00:00",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    day = (
        await rclient.get(
            f"/families/{unit_id}/measurements/daily",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()["days"][0]
    assert day["mixed_units"] is False
    assert day["unit"] == "kg"
    assert day["total"] == pytest.approx(80 + 178 * 0.45359237)
    assert day["mean"] == pytest.approx((80 + 178 * 0.45359237) / 2)


@pytest.mark.asyncio
async def test_coverage_reports_incomplete_until_the_cache_is_built(rclient):
    """A family holding readings with NO bookkeeping row must NOT be reported as complete —
    a chart cannot otherwise tell "no aggregate" from "no data" and would render empty.

    That state is now reachable only for a family predating ``mark_rollups_current`` (units
    created since get a row at creation, and every in-band write keeps its buckets current,
    which is why a freshly-written family is complete).
    The row is deleted here to reconstruct the legacy shape this guard exists for.
    """
    from sqlalchemy import delete as _delete

    import app.db as _db
    from app.models.measurement import MeasurementRollupState
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups

    token, unit_id, self_id = await _ctx(rclient, "fidelity-cov@example.com")
    r = await rclient.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 80.0,
            "measured_at": "2026-06-06T08:00:00+00:00",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    async def _coverage() -> dict:
        return (
            await rclient.get(
                f"/families/{unit_id}/measurements/daily",
                params={"member_id": self_id, "metric_type": "weight"},
                headers=_auth(token),
            )
        ).json()["coverage"]

    # Readings exist and are aggregated, so the family reports complete...
    assert (await _coverage())["complete"] is True

    # ...but strip the bookkeeping row and it becomes a legacy family: readings present,
    # nothing vouching for the cache. That must read incomplete until a backfill runs.
    async with _db.SessionLocal() as s:
        await s.execute(
            _delete(MeasurementRollupState).where(
                MeasurementRollupState.family_id == uuid.UUID(unit_id)
            )
        )
        await s.commit()
    assert (await _coverage())["complete"] is False

    async with _db.SessionLocal() as s:
        await backfill_rollups(s, uuid.UUID(unit_id), Principal.worker("test"))
        await s.commit()

    cov = await _coverage()
    assert cov["complete"] is True
    assert cov["rebuilding"] is False
    assert cov["version"] >= 2
    assert cov["built_through"] == datetime.date(2026, 6, 6).isoformat()


@pytest.mark.asyncio
async def test_restore_style_writes_mark_the_cache_stale(rclient):
    """mark_rollups_stale is what stops a restored/imported family from rendering a
    confidently-empty aggregate chart over data that exists."""
    import app.db as _db
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups, mark_rollups_stale

    token, unit_id, self_id = await _ctx(rclient, "fidelity-stale@example.com")
    r = await rclient.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 81.0,
            "measured_at": "2026-06-07T08:00:00+00:00",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    fam = uuid.UUID(unit_id)
    async with _db.SessionLocal() as s:
        await backfill_rollups(s, fam, Principal.worker("test"))
        await s.commit()

    async def _complete() -> bool:
        return (
            await rclient.get(
                f"/families/{unit_id}/measurements/daily",
                params={"member_id": self_id, "metric_type": "weight"},
                headers=_auth(token),
            )
        ).json()["coverage"]["complete"]

    assert await _complete() is True
    async with _db.SessionLocal() as s:
        await mark_rollups_stale(s, fam)
        await s.commit()
    assert await _complete() is False


@pytest.mark.asyncio
async def test_daily_endpoint_refuses_an_unbounded_span(rclient):
    """Unbounded, this endpoint would be worse than the raw read it replaces."""
    token, unit_id, self_id = await _ctx(rclient, "fidelity-bounds@example.com")
    r = await rclient.get(
        f"/families/{unit_id}/measurements/daily",
        params={
            "member_id": self_id,
            "metric_type": "weight",
            "start": "1900-01-01",
            "end": "2030-01-01",
        },
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text

    bad_grain = await rclient.get(
        f"/families/{unit_id}/measurements/daily",
        params={"member_id": self_id, "grain": "minute"},
        headers=_auth(token),
    )
    assert bad_grain.status_code == 422


def test_row_columns_and_rowreading_stay_aligned() -> None:
    """``RowReading`` is built POSITIONALLY from ``_ROW_COLUMNS``, so a reordering that
    swaps two same-typed fields (member_id/source_id/origin_id are all UUIDs) would
    silently mis-attribute every reading rather than raising. Pin the alignment."""
    from dataclasses import fields

    from app.services.measurement import _ROW_COLUMNS, RowReading

    assert [f.name for f in fields(RowReading)] == [c.key for c in _ROW_COLUMNS]


def test_rowreading_aad_matches_the_orm_model() -> None:
    """The AAD binds ciphertext to the row id. If these two ever disagree, every read
    fails to decrypt — so assert they produce the same bytes for the same id."""
    from app.models.measurement import Measurement
    from app.services.measurement import RowReading

    rid = uuid.uuid4()
    row = RowReading(
        id=rid,
        member_id=uuid.uuid4(),
        metric_type="weight",
        custom_metric=None,
        unit="kg",
        measured_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        source="manual",
        source_id=None,
        source_app=None,
        origin_id=None,
        notes_ciphertext=None,
        value_ciphertext=b"x",
        original_unit=None,
        canonical_value_ciphertext=None,
        canonical_unit=None,
        canonical_status=None,
        canonical_version=None,
    )
    orm = Measurement(id=rid)
    for column in ("value_ciphertext", "notes_ciphertext"):
        assert row.aad_context(column) == orm.aad_context(column)
    assert row.canonical_aad_context("canonical_value_ciphertext") == orm.canonical_aad_context(
        "canonical_value_ciphertext"
    )


@pytest.mark.asyncio
async def test_backfill_can_run_inside_the_callers_transaction(rclient):
    """`commit=False` must not commit — the demo seeder's single-flight guard is a
    Postgres advisory TRANSACTION lock, and an internal commit would release it mid-seed
    and let a second seeder interleave (the orphaned-families failure that guard exists
    to prevent). Regression: the first version of this backfill always committed.
    """
    import app.db as _db
    from app.security.principal import Principal
    from app.services.measurement import backfill_rollups, get_rollup_state

    token, unit_id, self_id = await _ctx(rclient, "fidelity-txn@example.com")
    r = await rclient.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 79.0,
            "measured_at": "2026-07-07T08:00:00+00:00",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    fam = uuid.UUID(unit_id)
    # The unit already carries a state row from creation (mark_rollups_current), so the tell
    # for "did it commit?" is the backfill's OWN bookkeeping: `built_through` is set only by a
    # completed backfill and is None until then.
    async with _db.SessionLocal() as s:
        before = await get_rollup_state(s, fam)
        assert before is not None and before.built_through is None

    async with _db.SessionLocal() as s:
        await backfill_rollups(s, fam, Principal.worker("test"), commit=False)
        state = await get_rollup_state(s, fam)
        assert state is not None and state.rebuilding is False
        assert state.built_through is not None, "backfill should have advanced it in-session"
        await s.rollback()  # the caller decides — nothing should have been committed

    async with _db.SessionLocal() as s:
        after = await get_rollup_state(s, fam)
        assert after is not None and after.built_through is None, (
            "backfill committed despite commit=False"
        )
