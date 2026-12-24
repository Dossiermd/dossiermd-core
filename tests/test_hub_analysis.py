"""Analysis tiles: labs, correlation, overlay, compare."""

from __future__ import annotations

import datetime
import json
import uuid

import pytest

import app.db as db
from app.models.family import Role
from app.models.lab import LabPanel, LabResult
from app.models.supplement import SupplementSpan
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.security.tno_metadata import blind_if_strict
from app.services.hubs.analysis import align_days, correlation_stats, strength_of
from tests.hub_helpers import (
    accept_range,
    add_login,
    add_reading,
    add_supplement,
    auth,
    ctx,
    hub_data,
)

NOW = datetime.datetime.now(tz=datetime.UTC)
TODAY = NOW.date()


def ago(n: int) -> datetime.date:
    return TODAY - datetime.timedelta(days=n)


async def seed_labs(fid, member_id, analyte, rows, *, private=False):
    """rows: [(days_ago, value, unit)] — one panel per row, encrypted like the service does."""
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            for days_ago, value, unit in rows:
                panel = LabPanel(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=member_id,
                    panel_type="other",
                    collected_on=ago(days_ago),
                    exclude_from_processing=private,
                    panel_name_ciphertext=b"",
                )
                panel.panel_name_ciphertext = cipher.encrypt_str(
                    "Bloods", context=panel.aad_context("panel_name_ciphertext")
                )
                result = LabResult(
                    id=uuid.uuid4(),
                    panel_id=panel.id,
                    family_id=fid,
                    member_id=member_id,
                    analyte=blind_if_strict(cipher, "analyte", analyte),
                    collected_on=ago(days_ago),
                    data_ciphertext=b"",
                )
                result.data_ciphertext = cipher.encrypt_str(
                    json.dumps(
                        {
                            "analyte": analyte,
                            "value": value,
                            "unit": unit,
                            "ref_low": None,
                            "ref_high": 6.5,
                        }
                    ),
                    context=result.aad_context("data_ciphertext"),
                )
                s.add_all([panel, result])
        await s.commit()


@pytest.mark.asyncio
async def test_lab_trend_converts_and_counts_exclusions(client):
    token, fid, me = await ctx(client, "lab-trend@example.com")
    await seed_labs(fid, me, "hba1c", [(300, 6.2, "%"), (200, 42, "mmol/mol"), (100, 5, "bananas")])
    t = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [{"id": "l", "kind": "lab_trend", "analyte": "hba1c"}],
            window={"preset": "1y"},
        )
    )["l"]
    assert t["status"] == "ok"
    s = t["series"]["series"][0]
    assert s["unit"] == "%" and s["excluded"] == 1 and s["total_count"] == 3
    assert [round(p["v"], 1) for p in s["points"]] == [6.2, 6.0]
    assert t["detail"]["excluded"] == 1
    assert [r["flag"] for r in t["lab_results"]][:1] == ["normal"]


@pytest.mark.asyncio
async def test_custom_analyte_with_two_units_keeps_the_latest(client):
    token, fid, me = await ctx(client, "lab-mixed@example.com")
    await seed_labs(
        fid, me, "vitamin_x", [(30, 10, "ng/mL"), (20, 25, "nmol/L"), (10, 12, "ng/mL")]
    )
    s = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [{"id": "l", "kind": "lab_trend", "analyte": "vitamin_x"}],
            window={"preset": "90d"},
        )
    )["l"]["series"]["series"][0]
    assert s["unit"] == "ng/mL" and [p["v"] for p in s["points"]] == [10, 12] and s["excluded"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("units", "values", "excluded"),
    [
        (["mg/L", "ug/L"], [2], 1),
        ([" MG/L", "mg/l"], [1, 2], 0),
        ([None, None], [1, 2], 0),
    ],
)
async def test_custom_lab_axis_policy_matches_live_clients(client, units, values, excluded):
    token, fid, me = await ctx(client, "lab-live-policy@example.com")
    await seed_labs(fid, me, "custom", [(20, 1, units[0]), (10, 2, units[1])])
    tile = (
        await hub_data(
            client, token, fid, me, [{"id": "l", "kind": "lab_trend", "analyte": "custom"}]
        )
    )["l"]
    series = tile["series"]["series"][0]
    from app.services.lab_units import normalise_lab_unit

    assert normalise_lab_unit(series["unit"]) == normalise_lab_unit(units[-1])
    assert [p["v"] for p in series["points"]] == values
    assert series["excluded"] == excluded
    assert series["total_count"] == 2
    assert [r["unit"] for r in tile["lab_results"]] == units
    if excluded:
        assert tile["detail"]["excluded"] == excluded


@pytest.mark.asyncio
@pytest.mark.parametrize("reversed_rows", [False, True])
async def test_custom_lab_same_date_tie_uses_panel_id(client, reversed_rows):
    token, fid, me = await ctx(client, "lab-date-tie@example.com")
    rows = [
        ("f0000000-0000-4000-8000-000000000001", "10000000-0000-4000-8000-000000000001", 1, "mg/L"),
        ("90000000-0000-4000-8000-000000000002", "f0000000-0000-4000-8000-000000000002", 2, "ug/L"),
    ]
    if reversed_rows:
        rows.reverse()
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            for panel_id, result_id, value, unit in rows:
                panel = LabPanel(
                    id=uuid.UUID(panel_id),
                    family_id=fid,
                    member_id=me,
                    panel_type="other",
                    collected_on=ago(10),
                    panel_name_ciphertext=b"",
                )
                panel.panel_name_ciphertext = cipher.encrypt_str(
                    "Bloods", context=panel.aad_context("panel_name_ciphertext")
                )
                result = LabResult(
                    id=uuid.UUID(result_id),
                    panel_id=panel.id,
                    family_id=fid,
                    member_id=me,
                    analyte="custom",
                    collected_on=panel.collected_on,
                    data_ciphertext=b"",
                )
                result.data_ciphertext = cipher.encrypt_str(
                    json.dumps({"value": value, "unit": unit}),
                    context=result.aad_context("data_ciphertext"),
                )
                s.add_all([panel, result])
        await s.commit()
    tile = (
        await hub_data(
            client, token, fid, me, [{"id": "l", "kind": "lab_trend", "analyte": "custom"}]
        )
    )["l"]
    series = tile["series"]["series"][0]
    assert series["unit"] == "mg/L"
    assert [p["v"] for p in series["points"]] == [1]
    assert series["excluded"] == 1 and series["total_count"] == 2
    assert tile["detail"]["excluded"] == 1
    assert {r["unit"] for r in tile["lab_results"]} == {"mg/L", "ug/L"}


@pytest.mark.asyncio
async def test_private_panel_is_dropped_in_egress(client):
    import app.services.hubs.labs  # noqa: F401 — registers the lab loader
    from app.schemas.hubs import HubWindow, SeriesRef
    from app.services.hubs.series import load_points
    from app.services.hubs.windows import resolve_window
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "lab-private@example.com")
    await seed_labs(fid, me, "ldl", [(20, 3.1, "mmol/L")], private=True)
    await seed_labs(fid, me, "ldl", [(10, 2.9, "mmol/L")])
    for mode, expected in (("app", [3.1, 2.9]), ("egress", [2.9])):
        async with resolve_ctx(fid, me, mode=mode) as c:
            w = resolve_window(HubWindow(preset="90d"), c.tz, c.now)
            ps = await load_points(c, SeriesRef(domain="lab", key="ldl"), w)
        assert [v for _, v in ps.points] == expected, mode


@pytest.mark.asyncio
async def test_custom_analyte_latest_without_unit_excludes_older_units(client):
    token, fid, me = await ctx(client, "lab-unitless@example.com")
    await seed_labs(fid, me, "vitamin_x", [(20, 25, "nmol/L"), (10, 12, None)])
    t = (
        await hub_data(
            client, token, fid, me, [{"id": "l", "kind": "lab_trend", "analyte": "vitamin_x"}]
        )
    )["l"]
    s = t["series"]["series"][0]
    assert s["unit"] is None and [p["v"] for p in s["points"]] == [12]
    assert s["excluded"] == 1


X14 = [float(i) for i in range(1, 15)]
V1 = [2, 1, 4, 3, 6, 5, 8, 7, 10, 9, 12, 11, 14, 13]
V2 = [5, 3, 6, 2, 7, 4, 5, 6, 3, 8, 4, 6, 5, 7]
V3 = [10, 12, 9, 11, 8, 10, 7, 9, 6, 8, 9, 5, 7, 6]


def test_v1_strong_positive():
    s = correlation_stats(X14, [float(v) for v in V1])
    assert s["r"] == pytest.approx(63 / 65, abs=1e-9)
    assert (s["ci_low"], s["ci_high"]) == (
        pytest.approx(0.903047, abs=1e-6),
        pytest.approx(0.990462, abs=1e-6),
    )
    assert (s["strength"], s["direction"], s["likely_chance"]) == ("strong", "positive", False)
    assert s["slope"] == pytest.approx(63 / 65) and s["intercept"] == pytest.approx(
        0.230769, abs=1e-6
    )


def test_v2_moderate_but_likely_chance():
    s = correlation_stats(X14, [float(v) for v in V2])
    assert s["r"] == pytest.approx(0.345349, abs=1e-6)
    assert (s["ci_low"], s["ci_high"]) == (
        pytest.approx(-0.226785, abs=1e-6),
        pytest.approx(0.740283, abs=1e-6),
    )
    assert (s["strength"], s["direction"], s["likely_chance"]) == ("moderate", "positive", True)
    assert s["slope"] == pytest.approx(1 / 7) and s["intercept"] == pytest.approx(4.0)


def test_v3_strong_negative():
    s = correlation_stats(X14, [float(v) for v in V3])
    assert s["r"] == pytest.approx(-0.758895, abs=1e-6)
    assert (s["ci_low"], s["ci_high"]) == (
        pytest.approx(-0.919310, abs=1e-6),
        pytest.approx(-0.382216, abs=1e-6),
    )
    assert (s["strength"], s["direction"], s["likely_chance"]) == ("strong", "negative", False)
    assert s["slope"] == pytest.approx(-0.367033, abs=1e-6) and s["intercept"] == pytest.approx(
        11.109890, abs=1e-6
    )


def test_lag_pairs_x_today_with_y_tomorrow():
    base = datetime.date(2026, 1, 1)
    x = {base + datetime.timedelta(days=i): float(i + 1) for i in range(15)}
    ys = [8, 2, 1, 4, 3, 6, 5, 8, 7, 10, 9, 12, 11, 14, 13]
    y = {base + datetime.timedelta(days=i): float(v) for i, v in enumerate(ys)}
    lag1 = align_days(x, y, 1)
    assert len(lag1) == 14 and lag1[0] == (base, 1.0, 2.0)
    assert correlation_stats([p[1] for p in lag1], [p[2] for p in lag1])["r"] == pytest.approx(
        63 / 65
    )
    lag0 = align_days(x, y, 0)
    assert len(lag0) == 15
    assert correlation_stats([p[1] for p in lag0], [p[2] for p in lag0])["r"] == pytest.approx(
        0.859345, abs=1e-6
    )


def test_constant_series_has_no_r():
    s = correlation_stats(X14, [3.0] * 14)
    assert s["r"] is None and s["ci_low"] is None and s["ci_high"] is None
    assert (s["strength"], s["direction"], s["likely_chance"]) == ("none", "none", True)
    assert s["slope"] == 0.0 and s["intercept"] == 3.0


def test_strength_thresholds():
    assert [strength_of(r) for r in (0.0999, 0.1, 0.2999, 0.3, 0.4999, 0.5, -0.5, None)] == [
        "none",
        "weak",
        "weak",
        "moderate",
        "moderate",
        "strong",
        "strong",
        "none",
    ]


async def seed_pairs(client, token, fid, me, xs, ys, *, start_days_ago: int):
    """x = custom 'energy' reading at 12:00 UTC; y = sleep duration for the same night_of."""
    for i, (xv, yv) in enumerate(zip(xs, ys, strict=True)):
        d = ago(start_days_ago - i)
        at = datetime.datetime.combine(d, datetime.time(12), tzinfo=datetime.UTC)
        await add_reading(client, token, fid, me, "other", xv, at, custom="energy")
        r = await client.post(
            f"/families/{fid}/sleep-entries",
            json={"member_id": str(me), "night_of": d.isoformat(), "duration_min": yv},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text


CORR = {
    "id": "c",
    "kind": "correlation",
    "x": {"domain": "measurement", "key": "other:energy"},
    "y": {"domain": "sleep", "key": "night", "field": "duration"},
}


@pytest.mark.asyncio
async def test_correlation_worked_vector_through_the_resolver(client):
    token, fid, me = await ctx(client, "corr-v1@example.com")
    await seed_pairs(client, token, fid, me, X14, [float(v) for v in V1], start_days_ago=20)
    c = (await hub_data(client, token, fid, me, [CORR], window={"preset": "30d"}))["c"]
    assert c["status"] == "ok"
    data = c["correlation"]
    assert data["n"] == 14 and data["r"] == pytest.approx(63 / 65, abs=1e-9)
    assert data["day_basis"] == "local" and data["lag_days"] == 0
    assert (data["strength"], data["direction"], data["likely_chance"]) == (
        "strong",
        "positive",
        False,
    )
    assert len(data["points"]) == 14 and data["x_label"] == "energy"


@pytest.mark.asyncio
async def test_thirteen_days_is_insufficient(client):
    token, fid, me = await ctx(client, "corr-13@example.com")
    await seed_pairs(
        client, token, fid, me, X14[:13], [float(v) for v in V1[:13]], start_days_ago=20
    )
    c = (await hub_data(client, token, fid, me, [CORR], window={"preset": "30d"}))["c"]
    assert (c["status"], c["reason"]) == ("insufficient", "not_enough_days")
    assert c["detail"] == {"have": 13, "need": 14, "excluded": None}
    assert c["correlation"]["r"] is None


@pytest.mark.asyncio
async def test_half_hour_zone_uses_utc_day_basis(client):
    token, fid, me = await ctx(client, "corr-ist@example.com")
    await seed_pairs(client, token, fid, me, X14, [float(v) for v in V1], start_days_ago=20)
    c = (
        await hub_data(client, token, fid, me, [CORR], window={"preset": "30d"}, tz="Asia/Kolkata")
    )["c"]
    assert c["correlation"]["day_basis"] == "utc"
    assert c["correlation"]["n"] == 14


@pytest.mark.asyncio
async def test_correlation_with_the_journal_is_forbidden_to_others(client):
    token, fid, me = await ctx(client, "corr-journal@example.com")
    member = await add_login(client, fid, "corr-journal-b@example.com", Role.member)
    tile = CORR | {"y": {"domain": "mood", "key": "journal"}}
    c = (await hub_data(client, member, fid, me, [tile], window={"preset": "30d"}))["c"]
    assert (c["status"], c["reason"]) == ("forbidden", "journal_private")


@pytest.mark.asyncio
async def test_measurement_days_clip_edges_and_weight_local_hour_buckets(client):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.analysis import day_values
    from app.services.hubs.windows import Win
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "corr-edges@example.com")
    first = datetime.datetime.combine(ago(30), datetime.time.min, tzinfo=datetime.UTC)
    last = datetime.datetime.combine(ago(1), datetime.time.min, tzinfo=datetime.UTC)
    for at, value in [
        (first + datetime.timedelta(minutes=10), 300),
        (first + datetime.timedelta(minutes=45), 10),
        (first + datetime.timedelta(hours=12), 20),
        (first + datetime.timedelta(hours=12, minutes=5), 40),
        (last + datetime.timedelta(minutes=10), 30),
        (last + datetime.timedelta(minutes=45), 400),
    ]:
        await add_reading(client, token, fid, me, "weight", value, at)
    async with resolve_ctx(fid, me, tz="America/New_York") as c:
        w = Win(first + datetime.timedelta(minutes=30), last + datetime.timedelta(minutes=30))
        ds = await day_values(c, SeriesRef(domain="measurement", key="weight"), w)
    assert ds.basis == "local"
    assert ds.values == {ago(31): 10, ago(30): 30, ago(2): 30}


@pytest.mark.asyncio
async def test_raw_days_in_a_half_hour_zone_remain_local(client):
    from app.schemas.hubs import HubWindow, SeriesRef
    from app.services.hubs.analysis import day_values
    from app.services.hubs.windows import resolve_window
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "corr-raw-ist@example.com")
    at = datetime.datetime.combine(ago(3), datetime.time(23), tzinfo=datetime.UTC)
    await add_reading(client, token, fid, me, "weight", 80, at)
    async with resolve_ctx(fid, me, tz="Asia/Kolkata") as c:
        ds = await day_values(
            c,
            SeriesRef(domain="measurement", key="weight"),
            resolve_window(HubWindow(preset="14d"), c.tz, c.now),
        )
    assert ds.basis == "local" and ds.values == {ago(2): 80}


@pytest.mark.asyncio
async def test_cumulative_measurement_days_use_totals(client):
    from app.schemas.hubs import HubWindow, SeriesRef
    from app.services.hubs.analysis import day_values
    from app.services.hubs.windows import resolve_window
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "corr-steps@example.com")
    at = datetime.datetime.combine(ago(20), datetime.time(12), tzinfo=datetime.UTC)
    for i, value in enumerate([100, 200, 300]):
        await add_reading(client, token, fid, me, "steps", value, at + datetime.timedelta(hours=i))
    async with resolve_ctx(fid, me) as c:
        ds = await day_values(
            c,
            SeriesRef(domain="measurement", key="steps"),
            resolve_window(HubWindow(preset="30d"), c.tz, c.now),
        )
    assert ds.values == {ago(20): 600}


@pytest.mark.asyncio
async def test_correlation_caps_points_but_uses_every_day(client):
    from app.models.checkin import DailyCheckin
    from app.models.sleep import SleepEntry

    token, fid, me = await ctx(client, "corr-cap@example.com")
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            for i in range(1005):
                d = ago(1100 - i)
                sleep = SleepEntry(
                    id=uuid.uuid4(), family_id=fid, member_id=me, night_of=d, payload_ciphertext=b""
                )
                check = DailyCheckin(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=me,
                    logged_on=d,
                    payload_ciphertext=b"",
                )
                sleep.payload_ciphertext = cipher.encrypt_str(
                    # Only a reported/recorded total is time asleep.
                    json.dumps({"duration_min": i + 1, "duration_basis": "reported"}),
                    context=sleep.aad_context("payload_ciphertext"),
                )
                check.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({"stress": -1000 if i < 5 else i + 1}),
                    context=check.aad_context("payload_ciphertext"),
                )
                s.add_all([sleep, check])
        await s.commit()
    tile = CORR | {
        "x": {"domain": "sleep", "key": "night", "field": "duration"},
        "y": {"domain": "checkin", "key": "stress"},
    }
    c = (await hub_data(client, token, fid, me, [tile], window={"preset": "all"}))["c"][
        "correlation"
    ]
    assert c["n"] == 1005 and len(c["points"]) == 1000
    assert 0.9 < c["r"] < 0.999  # The first five outliers still affect r after payload capping.
    assert c["points"][0]["x"] == 6
    overlay = {"id": "long", "kind": "overlay", "series": [{"ref": tile["x"]}]}
    ps = (await hub_data(client, token, fid, me, [overlay], window={"preset": "all"}))["long"][
        "series"
    ]["series"][0]
    assert ps["total_count"] == 1005 and len(ps["points"]) <= 1000
    assert min(p["v"] for p in ps["points"]) == 1 and max(p["v"] for p in ps["points"]) == 1005


OVERLAY = {
    "id": "o",
    "kind": "overlay",
    "series": [
        {"ref": {"domain": "measurement", "key": "weight"}, "axis": "left"},
        {"ref": {"domain": "sleep", "key": "night", "field": "duration"}, "axis": "right"},
    ],
    "markers": ["episodes", "regimen_changes"],
}


@pytest.mark.asyncio
async def test_overlay_aligns_domains_on_one_axis_with_markers(client):
    token, fid, me = await ctx(client, "ovl@example.com")
    h = auth(token)
    for n, v in ((3, 80), (2, 81)):
        await add_reading(
            client,
            token,
            fid,
            me,
            "weight",
            v,
            datetime.datetime.combine(ago(n), datetime.time(8), tzinfo=datetime.UTC),
        )
    r = await client.post(
        f"/families/{fid}/sleep-entries",
        json={"member_id": str(me), "night_of": ago(2).isoformat(), "duration_min": 420},
        headers=h,
    )
    assert r.status_code == 201
    at = datetime.datetime.combine(ago(1), datetime.time(15), tzinfo=datetime.UTC)
    r = await client.post(
        f"/families/{fid}/episodes",
        json={"member_id": str(me), "started_at": at.isoformat(), "kind": "migraine"},
        headers=h,
    )
    assert r.status_code == 201
    sid = await add_supplement(client, token, fid, me, "Magnesium")
    from app.models.supplement import SupplementSpan

    async with db.SessionLocal() as s:
        s.add(SupplementSpan(family_id=fid, supplement_id=sid, member_id=me, started_on=ago(5)))
        await s.commit()
    o = (await hub_data(client, token, fid, me, [OVERLAY], window={"preset": "14d"}))["o"]
    assert o["status"] == "ok"
    left, right = o["series"]["series"]
    assert (left["axis"], left["grain"], [p["v"] for p in left["points"]]) == (
        "left",
        "raw",
        [80, 81],
    )
    assert (right["axis"], right["grain"], [p["v"] for p in right["points"]]) == (
        "right",
        "day",
        [420],
    )
    assert right["points"][0]["t"].startswith(ago(2).isoformat() + "T12:00:00")
    kinds = sorted((m["kind"], m["label"]) for m in o["series"]["markers"])
    assert ("episode", "migraine") in kinds and ("regimen_start", "Magnesium") in kinds


@pytest.mark.asyncio
async def test_overlay_drops_an_unreadable_journal_series(client):
    token, fid, me = await ctx(client, "ovl-journal@example.com")
    member = await add_login(client, fid, "ovl-journal-b@example.com", Role.member)
    tile = {
        "id": "o",
        "kind": "overlay",
        "series": [
            {"ref": {"domain": "measurement", "key": "weight"}},
            {"ref": {"domain": "mood", "key": "journal"}, "axis": "right"},
        ],
    }
    o = (await hub_data(client, member, fid, me, [tile], window={"preset": "14d"}))["o"]
    assert [s["ref"]["domain"] for s in o["series"]["series"]] == ["measurement"]
    assert o["series"]["omitted"] == [{"label": "Mood", "reason": "journal_private"}]
    only_journal = tile | {"series": [{"ref": {"domain": "mood", "key": "journal"}}]}
    o = (await hub_data(client, member, fid, me, [only_journal], window={"preset": "14d"}))["o"]
    assert (o["status"], o["reason"]) == ("forbidden", "journal_private")


@pytest.mark.asyncio
async def test_overlay_missing_series_is_omitted_without_reading_another_member(client):
    token, fid, me = await ctx(client, "ovl-missing@example.com")
    other = await client.post(
        f"/families/{fid}/members", json={"display_name": "Other"}, headers=auth(token)
    )
    assert other.status_code == 201
    foreign = await add_supplement(
        client, token, fid, uuid.UUID(other.json()["id"]), "Other medicine"
    )
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=1))
    tile = {
        "id": "o",
        "kind": "overlay",
        "series": [
            {"ref": {"domain": "measurement", "key": "weight"}},
            {"ref": {"domain": "supplement", "key": str(foreign)}},
        ],
    }
    o = (await hub_data(client, token, fid, me, [tile]))["o"]
    assert o["status"] == "ok" and len(o["series"]["series"]) == 1
    assert o["series"]["omitted"] == [{"label": "Supplement", "reason": "reference_missing"}]


@pytest.mark.asyncio
async def test_overlay_private_regimen_markers_are_self_only(client, monkeypatch):
    from app.models.supplement import Supplement
    from app.security.envelope import FamilyCipher

    token, fid, me = await ctx(client, "ovl-private-markers@example.com")
    sid = await add_supplement(client, token, fid, me, "Private medicine", private=True)
    tile = OVERLAY | {"markers": ["regimen_changes"]}
    own = (await hub_data(client, token, fid, me, [tile]))["o"]
    assert any(m["label"] == "Private medicine" for m in own["series"]["markers"])
    other_owner = await add_login(client, fid, "ovl-private-owner@example.com", Role.owner)
    async with db.SessionLocal() as s:
        supp = await s.get(Supplement, sid)
        private = supp.payload_ciphertext
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob != private, "private regimen marker decrypted for a non-self reader"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    other = (await hub_data(client, other_owner, fid, me, [tile]))["o"]
    assert other["status"] == "empty" and other["series"]["markers"] == []


@pytest.mark.asyncio
async def test_overlay_egress_hides_omissions_and_private_markers(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "ovl-egress@example.com")
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=1))
    await add_supplement(client, token, fid, me, "Private medicine", private=True)
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "o",
            "kind": "overlay",
            "markers": ["regimen_changes"],
            "series": [
                {"ref": {"domain": "measurement", "key": "weight"}},
                {"ref": {"domain": "mood", "key": "journal"}},
            ],
        }
    )
    for mode, journal, expected in [("archive", True, True), ("egress", False, False)]:
        async with resolve_ctx(fid, me, mode=mode, journal=journal) as c:
            o = (await resolve_tiles(c, [tile], HubWindow(preset="14d"))).tiles[0]
        assert o.status == "ok" and o.series.omitted == []
        assert bool(o.series.markers) == expected


@pytest.mark.asyncio
async def test_overlay_lab_preserves_exclusion_count_and_true_count(client):
    token, fid, me = await ctx(client, "ovl-lab@example.com")
    await seed_labs(fid, me, "hba1c", [(20, 42, "mmol/mol"), (10, 5, "bananas")])
    tile = {"id": "o", "kind": "overlay", "series": [{"ref": {"domain": "lab", "key": "hba1c"}}]}
    ps = (await hub_data(client, token, fid, me, [tile]))["o"]["series"]["series"][0]
    assert (ps["grain"], ps["excluded"], ps["total_count"]) == ("raw", 1, 2)


async def weights(client, token, fid, me, pairs):
    for n, v in pairs:
        await add_reading(
            client,
            token,
            fid,
            me,
            "weight",
            v,
            datetime.datetime.combine(ago(n), datetime.time(12), tzinfo=datetime.UTC),
        )


@pytest.mark.asyncio
async def test_compare_before_and_after_a_regimen_start(client):
    token, fid, me = await ctx(client, "cmp-regimen@example.com")
    from sqlalchemy import delete

    sid = await add_supplement(client, token, fid, me, "Metformin", kind="medication")
    async with db.SessionLocal() as s:
        # Replace whatever span creation opened (it may start today) with a known history.
        await s.execute(delete(SupplementSpan).where(SupplementSpan.supplement_id == sid))
        s.add(SupplementSpan(family_id=fid, supplement_id=sid, member_id=me, started_on=ago(10)))
        await s.commit()
    await weights(client, token, fid, me, [(n, 90) for n in (17, 16, 15, 14, 13)])  # before
    await weights(client, token, fid, me, [(n, 85) for n in (10, 9, 8, 7, 6)])  # after
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "weight"}],
        "stat": "mean",
        "mode": "regimen_change",
        "supplement_id": str(sid),
        "edge": "start",
        "days": 7,
    }
    k = (await hub_data(client, token, fid, me, [tile]))["k"]
    assert k["status"] == "ok"
    row = k["compare"]["rows"][0]
    assert (row["a"], row["a_n"], row["b"], row["b_n"], row["delta"], row["withheld"]) == (
        90.0,
        5,
        85.0,
        5,
        -5.0,
        False,
    )
    assert k["compare"]["window_b"]["start"].startswith(ago(10).isoformat())


@pytest.mark.asyncio
async def test_compare_withholds_below_five_per_side(client):
    token, fid, me = await ctx(client, "cmp-sparse@example.com")
    await weights(
        client, token, fid, me, [(n, 80) for n in (1, 2, 3, 4, 5)] + [(n, 82) for n in (16, 17, 18)]
    )
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "weight"}],
        "stat": "mean",
    }
    row = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["k"][
        "compare"
    ]["rows"][0]
    assert (row["a"], row["a_n"], row["b"], row["b_n"]) == (82.0, 3, 80.0, 5)
    assert row["withheld"] is True and row["delta"] is None


@pytest.mark.asyncio
async def test_compare_custom_windows(client):
    token, fid, me = await ctx(client, "cmp-custom@example.com")
    await weights(
        client,
        token,
        fid,
        me,
        [(n, 70 + n) for n in range(40, 45)] + [(n, 60 + n) for n in range(1, 6)],
    )
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "weight"}],
        "stat": "max",
        "mode": "custom",
        "a": {"start": ago(44).isoformat(), "end": ago(40).isoformat()},
        "b": {"start": ago(5).isoformat(), "end": ago(1).isoformat()},
    }
    row = (await hub_data(client, token, fid, me, [tile]))["k"]["compare"]["rows"][0]
    assert (row["a"], row["b"], row["delta"]) == (114.0, 65.0, -49.0)


@pytest.mark.asyncio
async def test_compare_lists_an_unreadable_journal_series_as_omitted(client):
    token, fid, me = await ctx(client, "cmp-omit@example.com")
    member = await add_login(client, fid, "cmp-omit-b@example.com", Role.member)
    await weights(client, token, fid, me, [(n, 80) for n in range(1, 6)])
    tile = {
        "id": "k",
        "kind": "compare",
        "stat": "mean",
        "refs": [{"domain": "measurement", "key": "weight"}, {"domain": "mood", "key": "journal"}],
    }
    k = (await hub_data(client, member, fid, me, [tile], window={"preset": "14d"}))["k"]
    assert [r["label"] for r in k["compare"]["rows"]] == ["Weight"]
    assert k["compare"]["omitted"] == [{"label": "Mood", "reason": "journal_private"}]


@pytest.mark.asyncio
async def test_private_regimen_anchor_is_forbidden_in_egress(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "cmp-private@example.com")
    sid = await add_supplement(client, token, fid, me, "Pill", private=True)
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "k",
            "kind": "compare",
            "refs": [{"domain": "measurement", "key": "weight"}],
            "mode": "regimen_change",
            "supplement_id": str(sid),
            "edge": "start",
            "days": 7,
        }
    )
    async with resolve_ctx(fid, me, mode="egress") as c:
        out = await resolve_tiles(c, [tile], HubWindow(preset="90d"))
    assert (out.tiles[0].status, out.tiles[0].reason) == ("forbidden", "private_item")


@pytest.mark.asyncio
async def test_compare_missing_series_retains_the_valid_series(client):
    token, fid, me = await ctx(client, "cmp-missing@example.com")
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [
            {"domain": "measurement", "key": "weight"},
            {"domain": "supplement", "key": str(uuid.uuid4())},
        ],
    }
    k = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["k"]
    assert [r["label"] for r in k["compare"]["rows"]] == ["Weight"]
    assert k["compare"]["omitted"] == [{"label": "Supplement", "reason": "reference_missing"}]


@pytest.mark.asyncio
async def test_compare_incompatible_lab_units_are_unavailable(client):
    token, fid, me = await ctx(client, "cmp-lab-units@example.com")
    await seed_labs(
        fid,
        me,
        "vitamin_x",
        [(n, 20, "ng/mL") for n in range(20, 25)] + [(n, 10, "nmol/L") for n in range(1, 6)],
    )
    tile = {"id": "k", "kind": "compare", "refs": [{"domain": "lab", "key": "vitamin_x"}]}
    k = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["k"]
    assert k["status"] == "unavailable" and k["compare"] is None


@pytest.mark.asyncio
async def test_regimen_compare_does_not_count_future_zero_intake_days(client):
    token, fid, me = await ctx(client, "cmp-future-intakes@example.com")
    sid = await add_supplement(client, token, fid, me, "Vitamin D")
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "supplement", "key": str(sid)}],
        "mode": "regimen_change",
        "supplement_id": str(sid),
        "edge": "start",
        "days": 7,
    }
    k = (await hub_data(client, token, fid, me, [tile]))["k"]
    row = k["compare"]["rows"][0]
    assert row["b_n"] == 1 and row["withheld"] is True
    assert datetime.datetime.fromisoformat(
        k["compare"]["window_b"]["end"].replace("Z", "+00:00")
    ) <= datetime.datetime.now(datetime.UTC)


@pytest.mark.asyncio
async def test_regimen_stop_anchor_uses_latest_past_boundary(client):
    from sqlalchemy import delete

    token, fid, me = await ctx(client, "cmp-stop@example.com")
    sid = await add_supplement(client, token, fid, me, "Metformin")
    async with db.SessionLocal() as s:
        await s.execute(delete(SupplementSpan).where(SupplementSpan.supplement_id == sid))
        s.add_all(
            [
                SupplementSpan(
                    family_id=fid,
                    member_id=me,
                    supplement_id=sid,
                    started_on=ago(40),
                    ended_on=ago(20),
                ),
                SupplementSpan(
                    family_id=fid,
                    member_id=me,
                    supplement_id=sid,
                    started_on=ago(15),
                    ended_on=ago(10),
                ),
            ]
        )
        await s.commit()
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "weight"}],
        "mode": "regimen_change",
        "supplement_id": str(sid),
        "edge": "stop",
        "days": 7,
    }
    k = (await hub_data(client, token, fid, me, [tile]))["k"]
    assert k["compare"]["window_b"]["start"].startswith(ago(10).isoformat())


@pytest.mark.asyncio
async def test_compare_counts_do_not_carry_the_analyte_unit(client):
    token, fid, me = await ctx(client, "cmp-count-unit@example.com")
    await seed_labs(fid, me, "hba1c", [(n, 6.2, "%") for n in (20, 21, 22, 23, 24, 1, 2, 3, 4, 5)])
    tile = {
        "id": "k",
        "kind": "compare",
        "stat": "count",
        "refs": [{"domain": "lab", "key": "hba1c"}],
    }
    row = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["k"][
        "compare"
    ]["rows"][0]
    assert (row["a"], row["b"], row["unit"]) == (5, 5, None)


@pytest.mark.asyncio
async def test_raw_correlation_converts_a_known_unit_switch(client):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.analysis import day_values
    from app.services.hubs.windows import Win
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "corr-unit-switch@example.com")
    at = (NOW - datetime.timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    await add_reading(client, token, fid, me, "weight", 80, at, unit=None)
    await add_reading(
        client, token, fid, me, "weight", 176, at + datetime.timedelta(hours=1), unit="lb"
    )
    async with resolve_ctx(fid, me) as c:
        values = await day_values(c, SeriesRef(domain="measurement", key="weight"), Win(at, c.now))
    assert values.unit == "kg"
    assert values.values == pytest.approx({at.date(): (80 + 176 * 0.45359237) / 2})


@pytest.mark.asyncio
async def test_raw_analysis_accepts_canonical_null_and_alias_units(client):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.analysis import day_values
    from app.services.hubs.windows import Win
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "corr-unit-alias@example.com")
    at = (NOW - datetime.timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    for i, unit in enumerate([None, "kg", " KG "]):
        await add_reading(
            client, token, fid, me, "weight", 80, at + datetime.timedelta(minutes=i), unit=unit
        )
    async with resolve_ctx(fid, me) as c:
        values = await day_values(c, SeriesRef(domain="measurement", key="weight"), Win(at, c.now))
    assert values.values == {at.date(): 80.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("stat", ["mean", "in_range_pct"])
async def test_raw_compare_converts_within_period_known_units(client, stat):
    token, fid, me = await ctx(client, f"cmp-unit-mix-{stat}@example.com")
    await accept_range(client, token, fid, me, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    for n in range(1, 6):
        for offset in [0, 10]:
            mixed = n == 1 and offset == 0
            await add_reading(
                client,
                token,
                fid,
                me,
                "blood_glucose",
                108 if mixed else 6,
                datetime.datetime.combine(ago(n + offset), datetime.time(12), tzinfo=datetime.UTC),
                unit="mg/dL" if mixed else "mmol/L",
            )
    tile = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "blood_glucose"}],
        "stat": stat,
        "mode": "custom",
        "a": {"start": ago(15).isoformat(), "end": ago(11).isoformat()},
        "b": {"start": ago(5).isoformat(), "end": ago(1).isoformat()},
    }
    result = (await hub_data(client, token, fid, me, [tile]))["k"]
    assert result["status"] == "ok"
    row = result["compare"]["rows"][0]
    assert row["a_n"] == row["b_n"] == 5
    assert row["a"] == pytest.approx(6 if stat == "mean" else 100)
    assert row["b"] == pytest.approx((4 * 6 + 108 / 18.0182) / 5 if stat == "mean" else 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", ["episode", "supplement"])
@pytest.mark.parametrize("mode", ["custom", "previous_period"])
@pytest.mark.parametrize("future_only", [False, True])
async def test_compare_observations_never_count_future_days(client, domain, mode, future_only):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, f"cmp-future-{domain}-{mode}-{future_only}@example.com")
    if domain == "supplement":
        sid = await add_supplement(client, token, fid, me, "Magnesium")
        ref = {"domain": domain, "key": str(sid)}
    else:
        ref = {"domain": domain, "key": "migraine"}
    b = {
        "start": ago(-3 if future_only else 0).isoformat(),
        "end": ago(-9 if future_only else -7).isoformat(),
    }
    tile = {"id": "k", "kind": "compare", "refs": [ref], "stat": "mean", "mode": mode}
    if mode == "custom":
        tile.update(a={"start": ago(7).isoformat(), "end": ago(1).isoformat()}, b=b)
        window = HubWindow(preset="14d")
    else:
        window = HubWindow(**b)
    async with resolve_ctx(fid, me) as c:
        c.now = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
        out = (await resolve_tiles(c, [TypeAdapter(Tile).validate_python(tile)], window)).tiles[0]
    row = out.compare.rows[0]
    assert row.b_n == (0 if future_only else 1)
    assert row.withheld is True and row.delta is None
    assert out.compare.window_a.start <= out.compare.window_a.end
    assert out.compare.window_b.start <= out.compare.window_b.end
    if not future_only:
        assert out.compare.window_b.end == c.now


@pytest.mark.asyncio
async def test_native_previous_period_does_not_reuse_the_boundary_day(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "cmp-native-boundary@example.com")
    # 14D is today and the thirteen dates before it; day 13 is its first date.
    for n in [1, 2, 3, 4, 13, 14, 15, 16, 17]:
        r = await client.post(
            f"/families/{fid}/sleep-entries",
            headers=auth(token),
            json={
                "member_id": str(me),
                "night_of": ago(n).isoformat(),
                "duration_min": 700 if n == 13 else 420,
            },
        )
        assert r.status_code == 201, r.text
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "k",
            "kind": "compare",
            "refs": [{"domain": "sleep", "key": "night", "field": "duration"}],
            "stat": "mean",
        }
    )
    async with resolve_ctx(fid, me) as c:
        c.now = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
        out = (await resolve_tiles(c, [tile], HubWindow(preset="14d"))).tiles[0]
    row = out.compare.rows[0]
    assert (row.a_n, row.b_n) == (4, 5)
    assert row.withheld is True and row.delta is None
    assert (
        out.compare.window_a.end.astimezone(c.tz).date()
        < out.compare.window_b.start.astimezone(c.tz).date()
    )


@pytest.mark.asyncio
async def test_measurement_previous_period_preserves_exact_instants(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "cmp-instant-boundary@example.com")
    # A rolling preset (7D) keeps exact instants; 14D alone is account days.
    for n in [1, 2, 3, 7, 8, 9, 10, 11]:
        at = datetime.datetime.combine(
            ago(n), datetime.time(11 if n == 7 else 12), tzinfo=datetime.UTC
        )
        await add_reading(client, token, fid, me, "weight", 80, at, unit="kg")
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "k",
            "kind": "compare",
            "refs": [{"domain": "measurement", "key": "weight"}],
            "stat": "mean",
        }
    )
    async with resolve_ctx(fid, me) as c:
        c.now = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
        out = (await resolve_tiles(c, [tile], HubWindow(preset="7d"))).tiles[0]
    row = out.compare.rows[0]
    assert (row.a_n, row.b_n) == (5, 3)
    assert out.compare.window_b.start == c.now - datetime.timedelta(days=7)


@pytest.mark.asyncio
async def test_diastolic_analysis_labels_are_field_aware(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "analysis-diastolic@example.com")
    refs = [
        {"domain": "measurement", "key": "blood_pressure"},
        {"domain": "measurement", "key": "blood_pressure", "field": "value2"},
    ]
    tiles = TypeAdapter(list[Tile]).validate_python(
        [
            {"id": "c", "kind": "correlation", "x": refs[0], "y": refs[1]},
            {"id": "o", "kind": "overlay", "series": [{"ref": ref} for ref in refs]},
        ]
    )
    async with resolve_ctx(fid, me) as c:
        out = (await resolve_tiles(c, tiles, HubWindow(preset="14d"))).tiles
    assert (out[0].correlation.x_label, out[0].correlation.y_label) == (
        "Blood pressure",
        "Blood pressure (diastolic)",
    )
    assert [s.label for s in out[1].series.series] == [
        "Blood pressure",
        "Blood pressure (diastolic)",
    ]


def test_diastolic_omitted_label_keeps_its_field():
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.analysis import fallback_label

    assert (
        fallback_label(SeriesRef(domain="measurement", key="blood_pressure", field="value2"))
        == "Blood pressure (diastolic)"
    )


@pytest.mark.asyncio
async def test_mixed_native_and_measurement_compare_reports_one_calendar_partition(client):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "cmp-shared-calendar@example.com")
    # Day 13 is the first date of the 14D window, day 14 the last of the previous one.
    for n, value in [(13, 80), (14, 70)]:
        await add_reading(
            client,
            token,
            fid,
            me,
            "weight",
            value,
            datetime.datetime.combine(ago(n), datetime.time(11), tzinfo=datetime.UTC),
            unit="kg",
        )
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "k",
            "kind": "compare",
            "refs": [
                {"domain": "measurement", "key": "weight"},
                {"domain": "sleep", "key": "night", "field": "duration"},
            ],
        }
    )
    async with resolve_ctx(fid, me, tz="Europe/London") as c:
        c.now = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
        out = (await resolve_tiles(c, [tile], HubWindow(preset="14d"))).tiles[0]
    row = out.compare.rows[0]
    assert (row.a, row.a_n, row.b, row.b_n) == (70, 1, 80, 1)
    assert out.compare.window_b.start.astimezone(c.tz).time() == datetime.time.min
    assert (
        out.compare.window_a.end + datetime.timedelta(microseconds=1) == out.compare.window_b.start
    )


@pytest.mark.asyncio
async def test_overlay_converts_compatible_raw_measurement_units(client):
    token, fid, me = await ctx(client, "ovl-unit-switch@example.com")
    at = NOW - datetime.timedelta(days=1)
    await add_reading(client, token, fid, me, "weight", 80, at, unit=None)
    await add_reading(
        client, token, fid, me, "weight", 176, at + datetime.timedelta(hours=1), unit="lb"
    )
    tile = {
        "id": "o",
        "kind": "overlay",
        "series": [{"ref": {"domain": "measurement", "key": "weight"}}],
    }
    out = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["o"]
    assert out["status"] == "ok"
    series = out["series"]["series"][0]
    assert series["unit"] == "kg"
    assert [p["v"] for p in series["points"]] == pytest.approx([80, 176 * 0.45359237])


@pytest.mark.asyncio
@pytest.mark.parametrize("future_only", [False, True])
async def test_correlation_floor_uses_observed_days_not_future_zeros(client, future_only):
    from pydantic import TypeAdapter

    from app.schemas.hubs import HubWindow, Tile
    from app.services.hubs.resolve import resolve_tiles
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, f"corr-future-{future_only}@example.com")
    sid = await add_supplement(client, token, fid, me, "Magnesium")
    from app.models.supplement import Supplement

    async with db.SessionLocal() as s:
        supplement = await s.get(Supplement, sid)
        supplement.started_on = ago(2)
        await s.commit()
    tile = TypeAdapter(Tile).validate_python(
        {
            "id": "c",
            "kind": "correlation",
            "x": {"domain": "supplement", "key": str(sid)},
            "y": {"domain": "episode", "key": "migraine"},
        }
    )
    window = HubWindow(start=ago(-1 if future_only else 2), end=ago(-20))
    async with resolve_ctx(fid, me) as c:
        c.now = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
        out = (await resolve_tiles(c, [tile], window)).tiles[0]
    assert (out.status, out.reason) == ("insufficient", "not_enough_days")
    assert out.correlation.n == (0 if future_only else 3)
    assert out.correlation.r is None
    assert out.window.start <= out.window.end
    if not future_only:
        assert out.window.end == c.now


@pytest.mark.asyncio
async def test_creatinine_aliases_are_included_and_bad_units_counted(client):
    token, fid, me = await ctx(client, "lab-aliases@example.com")
    await seed_labs(
        fid,
        me,
        "creatinine",
        [(4, 78, "umol/L"), (3, 79, "μmol/L"), (2, 80, " UMOL / L "), (1, 81, "U/L")],
    )
    tile = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [{"id": "l", "kind": "lab_trend", "analyte": "creatinine"}],
            window={"preset": "1y"},
        )
    )["l"]
    series = tile["series"]["series"][0]
    assert [p["v"] for p in series["points"]] == [78, 79, 80]
    assert series["unit"] == "µmol/L"
    assert series["excluded"] == 1 and series["total_count"] == 4
    assert tile["detail"]["excluded"] == 1
    assert tile["lab_results"][0]["unit"] == "umol/L"


@pytest.mark.asyncio
async def test_custom_analyte_micro_aliases_are_one_unit(client):
    token, fid, me = await ctx(client, "lab-custom-aliases@example.com")
    await seed_labs(
        fid,
        me,
        "vitamin_x",
        [(4, 10, "ug/L"), (3, 11, " μg / L "), (2, 12, "U/L"), (1, 13, "µg/L")],
    )
    tile = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [{"id": "l", "kind": "lab_trend", "analyte": "vitamin_x"}],
            window={"preset": "1y"},
        )
    )["l"]
    series = tile["series"]["series"][0]
    assert [p["v"] for p in series["points"]] == [10, 11, 13]
    assert series["unit"] == "µg/L"
    assert series["excluded"] == 1 and series["total_count"] == 4


@pytest.mark.asyncio
async def test_platelet_denominator_micro_alias_keeps_older_points(client):
    token, fid, me = await ctx(client, "lab-platelet-aliases@example.com")
    await seed_labs(
        fid, me, "platelets", [(3, 150, "10^3/uL"), (2, 151, "10^3/U"), (1, 152, "10^3/µL")]
    )
    tile = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [{"id": "l", "kind": "lab_trend", "analyte": "platelets"}],
            window={"preset": "1y"},
        )
    )["l"]
    series = tile["series"]["series"][0]
    assert [p["v"] for p in series["points"]] == [150, 152]
    assert series["unit"] == "10^3/µL"
    assert series["excluded"] == 1 and series["total_count"] == 3
    assert tile["detail"]["excluded"] == 1
    assert tile["lab_results"][0]["unit"] == "10^3/uL"
