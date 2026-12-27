"""Window summaries.

Reading-level statistics (SD, CV, order statistics, histograms, time-in-range) may be
computed neither from a per-day/per-hour bucket NOR from a ``max_points``-decimated
response. Min/max decimation keeps BOTH extremes of every bucket and discards the middle,
which is right for drawing a line and systematically wrong for anything about spread:
measured on a 90-day CGM series it moved CV from a true 16.5% to 25.3% and turned 8,640
readings into "999".

``GET /measurements/summary`` is the answer — the server already decrypts the whole window
before decimating, so it aggregates there, over every reading, and the clients render the
result instead of recomputing from the points they were given to draw.
"""

from __future__ import annotations

import datetime
import json
import math
import statistics
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from app.services.measurement_summary import _agp_profile
from tests.account_acceptance import valid_acceptance
from tests.measurement_window_cases import window_case as window_case


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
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
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest_asyncio.fixture
async def rclient(client):
    import app.db as _db
    from app.models.measurement import MeasurementDailyRollup, MeasurementRollupState

    async with _db.SessionLocal() as s:
        conn = await s.connection()
        await conn.run_sync(lambda c: MeasurementDailyRollup.__table__.create(c, checkfirst=True))
        await conn.run_sync(lambda c: MeasurementRollupState.__table__.create(c, checkfirst=True))
        await s.commit()
    return client


def _cgm_series(days: int = 30) -> list[tuple[datetime.datetime, float]]:
    """A deterministic meal-shaped glucose trace, 96 readings/day (CGM cadence)."""
    base = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - datetime.timedelta(days=days)
    out = []
    for d in range(days):
        for q in range(96):
            t = base + datetime.timedelta(days=d, minutes=15 * q)
            h = t.hour + t.minute / 60
            meal = (
                2.6 * math.exp(-((h - 8) ** 2) / 1.6)
                + 3.0 * math.exp(-((h - 13) ** 2) / 2.2)
                + 2.4 * math.exp(-((h - 19.5) ** 2) / 2.0)
            )
            # Deterministic wobble — no RNG, so the expected stats are reproducible.
            v = 5.2 + meal + 0.5 * math.sin(h / 3.4) + 0.3 * math.sin(d * 1.7 + q * 0.9)
            out.append((t, round(max(2.6, v), 1)))
    return out


async def _seed(client, token, unit_id, member_id, series, metric="blood_glucose", unit="mmol/L"):
    rows = [
        {
            "member_id": member_id,
            "metric_type": metric,
            "unit": unit,
            "value": v,
            "measured_at": t.isoformat(),
        }
        for t, v in series
    ]
    for i in range(0, len(rows), 2000):
        r = await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={"measurements": rows[i : i + 2000], "source": "device"},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text


async def _summary(client, token, unit_id, member_id, **params):
    q = {"member_id": member_id}
    q.update(params)
    r = await client.get(
        f"/families/{unit_id}/measurements/summary", params=q, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_summary_counts_every_reading_not_the_decimated_payload(rclient):
    """The count the user sees must be the readings in the window, not the payload size."""
    token, unit_id, self_id = await _ctx(rclient, "sum-count@example.com")
    series = _cgm_series(30)
    await _seed(rclient, token, unit_id, self_id, series)

    body = await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose")
    assert len(body) == 1
    s = body[0]
    assert s["n"] == len(series) == 2880

    # And the decimated chart payload is genuinely smaller — i.e. the two differ, which is
    # exactly why the count must not be taken from the series.
    r = await rclient.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "metric_type": "blood_glucose", "max_points": 1000},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert len(r.json()) <= 1000 < s["n"]


@pytest.mark.asyncio
async def test_summary_spread_matches_the_undecimated_truth(rclient):
    """The keystone assertion. SD/CV from the summary must equal the statistics of every
    reading — not of a min/max-decimated sample, which inflates them."""
    token, unit_id, self_id = await _ctx(rclient, "sum-spread@example.com")
    series = _cgm_series(30)
    await _seed(rclient, token, unit_id, self_id, series)
    values = [v for _, v in series]

    s = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose"))[0]

    assert s["mean"] == pytest.approx(statistics.fmean(values), abs=0.01)
    assert s["sd"] == pytest.approx(statistics.stdev(values), abs=0.01)
    assert s["sd_population"] == pytest.approx(statistics.pstdev(values), abs=0.01)
    assert s["min"] == pytest.approx(min(values), abs=0.001)
    assert s["max"] == pytest.approx(max(values), abs=0.001)
    assert s["median"] == pytest.approx(statistics.median(values), abs=0.01)

    # The bug this pins: the same statistics over the DECIMATED series are materially
    # different, so a client computing them from the chart payload reports the wrong number.
    # The skew scales with the compression ratio — production hit ~8.6x (8,640 CGM readings
    # into max_points=1000) and reported CV 25.3% against a true 16.5%. 300 points out of
    # 2,880 reproduces that ratio without seeding a full 90 days here.
    r = await rclient.get(
        f"/families/{unit_id}/measurements",
        params={"member_id": self_id, "metric_type": "blood_glucose", "max_points": 300},
        headers=_auth(token),
    )
    dec = [m["value"] for m in r.json()]
    dec_cv = 100 * statistics.pstdev(dec) / statistics.fmean(dec)
    true_cv = 100 * statistics.pstdev(values) / statistics.fmean(values)
    assert dec_cv > true_cv + 2.0, (
        "min/max decimation must still be inflating spread — that is the whole reason "
        "the summary endpoint exists; if this ever stops being true, revisit the summary endpoint"
    )
    assert 100 * s["sd_population"] / s["mean"] == pytest.approx(true_cv, abs=0.05)


@pytest.mark.asyncio
async def test_summary_bands_are_time_weighted_and_counted(rclient):
    """Time-in-range needs the whole trace: it integrates BETWEEN consecutive readings, so a
    decimated series mis-weights it. Bands come back with both a reading count and seconds."""
    token, unit_id, self_id = await _ctx(rclient, "sum-bands@example.com")
    series = _cgm_series(10)
    await _seed(rclient, token, unit_id, self_id, series)
    values = [v for _, v in series]

    s = (
        await _summary(
            rclient,
            token,
            unit_id,
            self_id,
            metric_type="blood_glucose",
            bands="3.0,3.9,10.0,13.9",
            threshold_unit="mmol/L",
        )
    )[0]
    bands = s["bands"]
    assert len(bands) == 5, "4 thresholds ⇒ 5 bands"
    assert sum(b["count"] for b in bands) == len(values)

    below_39 = sum(1 for v in values if v < 3.9)
    in_target = sum(1 for v in values if 3.9 <= v < 10.0)
    assert bands[0]["count"] + bands[1]["count"] == below_39
    assert bands[2]["count"] == in_target
    assert all(b["seconds"] >= 0 for b in bands)
    assert sum(b["seconds"] for b in bands) > 0


@pytest.mark.asyncio
async def test_summary_reports_distribution_and_patterns(rclient):
    """Histogram bins and the time-of-day / weekday means also have to come from every
    reading — they are the other statistics the spec forbids deriving from buckets."""
    token, unit_id, self_id = await _ctx(rclient, "sum-dist@example.com")
    series = _cgm_series(14)
    await _seed(rclient, token, unit_id, self_id, series)
    values = [v for _, v in series]

    s = (
        await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose", hist_bins=12)
    )[0]
    assert len(s["histogram"]) == 12
    assert sum(b["count"] for b in s["histogram"]) == len(values)
    assert s["histogram"][0]["lo"] == pytest.approx(min(values), abs=0.001)
    assert s["histogram"][-1]["hi"] == pytest.approx(max(values), abs=0.001)

    # 96 readings/day over 14 days touches every hour and every weekday.
    assert {h["hour"] for h in s["by_hour"]} == set(range(24))
    assert sum(h["n"] for h in s["by_hour"]) == len(values)
    assert {w["weekday"] for w in s["by_weekday"]} == set(range(7))
    assert sum(w["n"] for w in s["by_weekday"]) == len(values)


@pytest.mark.asyncio
async def test_summary_carries_paired_canonical_values_across_input_units(rclient):
    """Blood pressure converts each complete pair before computing either mean."""
    token, unit_id, self_id = await _ctx(rclient, "sum-bp@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": 120 + i,
            "value2": 78 + (i % 5),
            "measured_at": (now - datetime.timedelta(days=i)).isoformat(),
        }
        for i in range(20)
    ]
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "home_test"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    s = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_pressure"))[0]
    assert s["n"] == 20
    assert s["mixed_units"] is False
    assert s["value2"] is not None
    assert s["value2"]["n"] == 20
    assert s["value2"]["mean"] == pytest.approx(statistics.fmean([78 + (i % 5) for i in range(20)]))

    # A kPa observation joins the same canonical axis, with its own diastolic.
    r = await rclient.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "kPa",
            "value": 16,
            "value2": 10,
            "measured_at": (now - datetime.timedelta(hours=1)).isoformat(),
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    s = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_pressure"))[0]
    assert s["mixed_units"] is False
    assert s["unit"] == "mmHg"
    assert s["mean"] == pytest.approx((sum(120 + i for i in range(20)) + 120.00992) / 21)
    assert s["value2"]["mean"] == pytest.approx((1600 + 75.0062) / 21)


@pytest.mark.asyncio
async def test_summary_folds_a_null_unit_onto_the_canonical_for_mixed_units(rclient):
    """A null unit means canonical; both supported source units reduce onto one axis."""
    now = datetime.datetime.now(tz=datetime.UTC)

    async def mixed(email: str, units: list[tuple[float, str | None]]) -> bool:
        token, unit_id, self_id = await _ctx(rclient, email)
        for i, (value, unit) in enumerate(units):
            body = {
                "member_id": self_id,
                "metric_type": "blood_glucose",
                "value": value,
                "measured_at": (now - datetime.timedelta(hours=i + 1)).isoformat(),
            }
            if unit is not None:
                body["unit"] = unit
            r = await rclient.post(
                f"/families/{unit_id}/measurements", json=body, headers=_auth(token)
            )
            assert r.status_code == 201, r.text
        s = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose"))[0]
        return s["mixed_units"]

    assert await mixed("sum-null-mmol@example.com", [(6.2, None), (5.8, "mmol/L")]) is False
    assert await mixed("sum-null-mgdl@example.com", [(6.2, None), (126, "mg/dL")]) is False


@pytest.mark.asyncio
async def test_summary_paired_value_carries_its_own_distribution_and_patterns(rclient):
    """The diastolic half gets its own histogram and time-of-day/weekday means, so a paired
    chart never reduces a decimated payload for its second value. A reading logged without a
    diastolic counts in the systolic breakdowns only."""
    token, unit_id, self_id = await _ctx(rclient, "sum-bp-dist@example.com")
    base = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - datetime.timedelta(days=22)
    paired = [
        (base + datetime.timedelta(days=i, hours=6 + (i % 3) * 6), 120 + i, 70 + (i % 10))
        for i in range(21)
    ]
    rows = [
        {
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": sys,
            "value2": dia,
            "measured_at": t.isoformat(),
        }
        for t, sys, dia in paired
    ]
    # value2 is optional — a systolic-only reading, at an hour no paired reading uses.
    rows.append(
        {
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": 150,
            "measured_at": (base + datetime.timedelta(days=21, hours=9)).isoformat(),
        }
    )
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "home_test"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    s = (
        await _summary(rclient, token, unit_id, self_id, metric_type="blood_pressure", hist_bins=10)
    )[0]
    v2 = s["value2"]
    dia = [d for _, _, d in paired]
    assert v2["n"] == 21

    assert len(v2["histogram"]) == 10
    assert sum(b["count"] for b in v2["histogram"]) == v2["n"]
    assert v2["histogram"][0]["lo"] == pytest.approx(min(dia))
    assert v2["histogram"][-1]["hi"] == pytest.approx(max(dia))

    assert {h["hour"] for h in v2["by_hour"]} == {6, 12, 18}
    assert sum(h["n"] for h in v2["by_hour"]) == v2["n"]
    morning = [d for t, _, d in paired if t.hour == 6]
    by_hour = {h["hour"]: h for h in v2["by_hour"]}
    assert by_hour[6]["mean"] == pytest.approx(statistics.fmean(morning))
    assert sum(w["n"] for w in v2["by_weekday"]) == v2["n"]
    assert {w["weekday"] for w in v2["by_weekday"]} == set(range(7))

    # The systolic breakdowns are unchanged: every reading, the lone systolic-only one included.
    assert s["n"] == 22
    assert sum(b["count"] for b in s["histogram"]) == s["n"]
    assert s["histogram"][0]["lo"] == pytest.approx(120)
    assert s["histogram"][0]["lo"] != v2["histogram"][0]["lo"]
    assert {h["hour"] for h in s["by_hour"]} == {6, 9, 12, 18}
    assert sum(h["n"] for h in s["by_hour"]) == s["n"]
    assert sum(w["n"] for w in s["by_weekday"]) == s["n"]


@pytest.mark.asyncio
async def test_paired_by_hour_is_bucketed_in_the_requested_timezone(rclient):
    """The diastolic breakdowns are folded on the same clock as the systolic ones."""
    token, unit_id, self_id = await _ctx(rclient, "sum-bp-tz@example.com")
    at = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=22, minute=0, second=0, microsecond=0
    ) - datetime.timedelta(days=3)
    # Five readings unlock patterns; all remain in the same local hour/day.
    for i in range(5):
        r = await rclient.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "blood_pressure",
                "unit": "mmHg",
                "value": 124,
                "value2": 82,
                "measured_at": (at + datetime.timedelta(minutes=i)).isoformat(),
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    utc = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_pressure"))[0]
    assert [h["hour"] for h in utc["value2"]["by_hour"]] == [22]
    assert [w["weekday"] for w in utc["value2"]["by_weekday"]] == [at.weekday()]

    nz = (
        await _summary(
            rclient, token, unit_id, self_id, metric_type="blood_pressure", tz="Pacific/Auckland"
        )
    )[0]
    assert [h["hour"] for h in nz["value2"]["by_hour"]] in ([10], [11])
    # 22:00 UTC is the next morning in Auckland — the weekday moves with it.
    assert nz["value2"]["by_weekday"] == [{"weekday": (at.weekday() + 1) % 7, "n": 5, "mean": 82.0}]


@pytest.mark.asyncio
async def test_an_unpaired_series_has_no_value2(rclient):
    """Only a paired metric carries a second-value summary — heart rate has none."""
    token, unit_id, self_id = await _ctx(rclient, "sum-hr-v2@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 60 + i,
            "measured_at": (now - datetime.timedelta(hours=i + 1)).isoformat(),
        }
        for i in range(6)
    ]
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    s = (await _summary(rclient, token, unit_id, self_id, metric_type="heart_rate"))[0]
    assert s["n"] == 6
    assert s["value2"] is None


@pytest.mark.asyncio
async def test_summary_respects_the_window_and_splits_series(rclient):
    """One call summarises every metric in the window, each keyed by its own series."""
    token, unit_id, self_id = await _ctx(rclient, "sum-window@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = []
    for i in range(10):
        rows.append(
            {
                "member_id": self_id,
                "metric_type": "weight",
                "unit": "kg",
                "value": 80 - i,
                "measured_at": (now - datetime.timedelta(days=i)).isoformat(),
            }
        )
    for i in range(6):
        rows.append(
            {
                "member_id": self_id,
                "metric_type": "steps",
                "unit": "steps",
                "value": 9000 + i,
                "measured_at": (now - datetime.timedelta(days=i)).isoformat(),
            }
        )
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "health_app"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    body = await _summary(rclient, token, unit_id, self_id)
    by_metric = {s["metric_type"]: s for s in body}
    assert by_metric["weight"]["n"] == 10
    assert by_metric["steps"]["n"] == 6

    start = (now - datetime.timedelta(days=3, hours=1)).isoformat()
    body = await _summary(rclient, token, unit_id, self_id, start=start)
    by_metric = {s["metric_type"]: s for s in body}
    assert by_metric["weight"]["n"] == 4
    assert by_metric["steps"]["n"] == 4


@pytest.mark.asyncio
async def test_summary_of_an_empty_window_is_empty_not_an_error(rclient):
    token, unit_id, self_id = await _ctx(rclient, "sum-empty@example.com")
    assert await _summary(rclient, token, unit_id, self_id) == []


@pytest.mark.asyncio
async def test_by_hour_is_bucketed_in_the_requested_timezone(rclient):
    """ "By time of day" means the person's own clock. The clients have always folded these
    locally, so a server-side breakdown must take a zone or it silently shifts the chart for
    everyone outside UTC."""
    token, unit_id, self_id = await _ctx(rclient, "sum-tz@example.com")
    # 22:00 UTC — which is 09:00 the NEXT day in Auckland (UTC+12/13).
    at = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=22, minute=0, second=0, microsecond=0
    ) - datetime.timedelta(days=3)
    # Five readings unlock patterns; all remain in the same local hour/day.
    for i in range(5):
        r = await rclient.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "heart_rate",
                "unit": "bpm",
                "value": 64,
                "measured_at": (at + datetime.timedelta(minutes=i)).isoformat(),
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    utc = (await _summary(rclient, token, unit_id, self_id, metric_type="heart_rate"))[0]
    assert [h["hour"] for h in utc["by_hour"]] == [22]

    nz = (
        await _summary(
            rclient, token, unit_id, self_id, metric_type="heart_rate", tz="Pacific/Auckland"
        )
    )[0]
    assert [h["hour"] for h in nz["by_hour"]] in ([10], [11]), "22:00 UTC is morning in Auckland"

    r = await rclient.get(
        f"/families/{unit_id}/measurements/summary",
        params={"member_id": self_id, "tz": "Mars/Olympus"},
        headers=_auth(token),
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_agp_profile_overlays_every_day_onto_one_clock(rclient):
    """The day-overlay (AGP).

    A chronological CGM line is unreadable at any real width, and the daily pattern is exactly
    what it hides. The overlay collapses every day onto one 24-hour axis and reports each
    slot's percentile envelope, so "my mornings run high" becomes the subject.
    """
    token, unit_id, self_id = await _ctx(rclient, "sum-agp@example.com")
    series = _cgm_series(14)
    await _seed(rclient, token, unit_id, self_id, series)

    s = (
        await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose", agp_slots=24)
    )[0]
    prof = s["profile"]
    assert len(prof) == 24, "96 readings/day over 14 days touches every hour"
    assert sum(p["n"] for p in prof) == len(series), "every reading lands in exactly one slot"

    for p in prof:
        # A percentile envelope must be ordered, or the band renders inside out.
        assert p["p5"] <= p["p25"] <= p["p50"] <= p["p75"] <= p["p95"]
        assert p["from_minute"] < p["to_minute"]
        assert 13 <= p["days_observed"] <= 15, "a fortnight reaches every hour about 14 times"

    # The seeded trace peaks after meals (08:00 / 13:00 / 19:30) and is flat overnight, so the
    # overlay must actually SHOW that — this is the whole point of the view.
    by_slot = {p["slot"]: p["p50"] for p in prof}
    assert by_slot[13] > by_slot[3], "the lunch peak should sit above the overnight baseline"
    assert by_slot[8] > by_slot[3]


@pytest.mark.asyncio
async def test_agp_slots_are_cut_in_the_requested_timezone(rclient):
    """Time of day only means anything on the person's own clock."""
    token, unit_id, self_id = await _ctx(rclient, "sum-agp-tz@example.com")
    at = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=22, minute=30, second=0, microsecond=0
    ) - datetime.timedelta(days=2)
    # Five readings unlock patterns; all remain in the same local hour/day.
    for i in range(5):
        r = await rclient.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 5.5,
                "measured_at": (at + datetime.timedelta(minutes=i)).isoformat(),
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    utc = (
        await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose", agp_slots=24)
    )[0]
    assert [p["slot"] for p in utc["profile"]] == [22]

    nz = (
        await _summary(
            rclient,
            token,
            unit_id,
            self_id,
            metric_type="blood_glucose",
            agp_slots=24,
            tz="Pacific/Auckland",
        )
    )[0]
    assert [p["slot"] for p in nz["profile"]] in ([10], [11])


@pytest.mark.asyncio
async def test_agp_is_omitted_unless_asked_for(rclient):
    """It costs a sort per slot, so it is opt-in — a caller that doesn't draw it doesn't pay."""
    token, unit_id, self_id = await _ctx(rclient, "sum-agp-off@example.com")
    await _seed(rclient, token, unit_id, self_id, _cgm_series(3))
    s = (await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose"))[0]
    assert s["profile"] == []


@pytest.mark.asyncio
async def test_agp_omits_empty_slots_rather_than_interpolating(rclient):
    """A gap in the profile is information — the sensor was off, or nothing was recorded. It
    must not be filled in with a neighbouring slot's value."""
    token, unit_id, self_id = await _ctx(rclient, "sum-agp-gaps@example.com")
    base = datetime.datetime.now(tz=datetime.UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - datetime.timedelta(days=3)
    rows = [
        {
            "member_id": self_id,
            "metric_type": "blood_glucose",
            "unit": "mmol/L",
            "value": 5.0 + h * 0.1,
            "measured_at": (base + datetime.timedelta(hours=h, minutes=i)).isoformat(),
        }
        # Only three hours of the day are ever recorded.
        for h in (7, 8, 9)
        for i in range(2)
    ]
    r = await rclient.post(
        f"/families/{unit_id}/measurements/batch",
        json={"measurements": rows, "source": "device"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    s = (
        await _summary(rclient, token, unit_id, self_id, metric_type="blood_glucose", agp_slots=24)
    )[0]
    assert [p["slot"] for p in s["profile"]] == [7, 8, 9]


@pytest.mark.asyncio
async def test_summary_counts_the_same_50_readings(client, window_case):
    c = window_case
    r = await client.get(
        f"/families/{c['family']}/measurements/summary",
        params={"member_id": c["member"], "start": c["date"], "end": c["date"], "tz": c["tz"]},
        headers=_auth(c["token"]),
    )
    assert r.status_code == 200, r.text
    assert r.json()[0]["n"] == 50
    assert r.json()[0]["mean"] == pytest.approx((2 * 25 + 48 * 5) / 50)
    assert r.headers["x-measurement-time-zone"] == c["tz"]


def test_agp_profile_matches_the_fixture_the_offline_viewer_reads():
    """TWIN: `agpProfile` in viewer/src/data/measurementSummary.ts, on the same file."""
    fixture = json.loads((Path(__file__).parent / "fixtures/agp_profile_v1.json").read_text())
    points = [(datetime.datetime.fromisoformat(r["at"]), r["value"]) for r in fixture["readings"]]
    for case in fixture["cases"]:
        got = _agp_profile(points, case["slots"], ZoneInfo(case["tz"]))
        assert len(got) == len(case["profile"])
        for slot, expected in zip(got, case["profile"], strict=True):
            assert slot == pytest.approx(expected), case["tz"]
