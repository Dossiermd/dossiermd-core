"""The hub resolver: envelope, isolation, IDOR on resolve, POST-as-read."""

from __future__ import annotations

import datetime
import logging
import types
import uuid

import pytest
from sqlalchemy import func, select, text, update

import app.db as db
from app.models.audit import AuditAction, AuditLog
from app.models.family import Role
from app.models.user import User
from app.schemas.hubs import HubWindow
from app.services.hubs.context import TileError
from app.services.hubs.windows import previous_window, resolve_window
from tests.hub_helpers import (
    GENERAL_BP,
    accept_range,
    add_condition,
    add_login,
    add_reading,
    add_supplement,
    auth,
    ctx,
    hub_data,
    stat_tile,
)

NOTE = {"id": "n1", "kind": "note", "text": "Bring the glucose log"}


@pytest.mark.asyncio
async def test_note_ok_and_glucose_resolves_on_server(client):
    token, fid, me = await ctx(client, "res-basic@example.com")
    out = await hub_data(client, token, fid, me, [NOTE, {"id": "g", "kind": "glucose"}])
    assert out["n1"]["status"] == "ok" and out["n1"]["kind"] == "note"
    # The summary resolves glucose from complete server inputs, including the empty case.
    assert out["g"]["status"] == "empty"
    assert out["g"]["glucose_summary"] is None
    assert out["g"]["window"]["preset"] == "90d"


@pytest.mark.asyncio
async def test_resolve_by_hub_id_uses_the_hub_layout(client):
    token, fid, me = await ctx(client, "res-hubid@example.com")
    rec = await add_condition(client, token, fid, me, "Epilepsy")
    out = await hub_data(client, token, fid, me, hub_id=f"r:{rec}:0")
    assert [out[k]["kind"] for k in ("t0", "t1", "t2", "t3")] == [
        "medications",
        "episodes",
        "documents",
        "appointments",
    ]
    assert out["t0"]["status"] == "client"
    # An unknown record id is not addressable.
    await hub_data(client, token, fid, me, hub_id=f"r:{uuid.uuid4()}:0", status=404)


@pytest.mark.asyncio
async def test_unknown_timezone_is_422(client):
    token, fid, me = await ctx(client, "res-tz@example.com")
    await hub_data(client, token, fid, me, [NOTE], tz="Mars/Olympus", status=422)


@pytest.mark.asyncio
async def test_foreign_supplement_is_reference_missing_on_resolve(client):
    token, fid, me = await ctx(client, "res-idor@example.com")
    o_token, o_fid, o_me = await ctx(client, "res-idor-b@example.com")
    foreign = await add_supplement(client, o_token, o_fid, o_me, "Iron")
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [{"id": "a", "kind": "adherence", "supplement_ids": [str(foreign)]}, NOTE],
    )
    assert (out["a"]["status"], out["a"]["reason"]) == ("unavailable", "reference_missing")
    assert out["a"]["supplements"] is None
    assert out["n1"]["status"] == "ok"


@pytest.mark.asyncio
async def test_one_failing_tile_does_not_fail_the_hub(client, monkeypatch, caplog):
    import app.services.hubs.resolve as resolve_mod

    token, fid, me = await ctx(client, "res-isolate@example.com")
    original = resolve_mod.RESOLVERS["note"]

    async def flaky(c, tile, win):
        if tile.id == "boom":
            raise RuntimeError("secret diagnosis text")
        return await original(c, tile, win)

    monkeypatch.setitem(resolve_mod.RESOLVERS, "note", flaky)
    with caplog.at_level(logging.WARNING, logger="dossiermd.hubs"):
        out = await hub_data(client, token, fid, me, [NOTE, {"id": "boom", "kind": "note"}])
    assert out["n1"]["status"] == "ok"
    assert (out["boom"]["status"], out["boom"]["reason"]) == ("unavailable", "internal_error")
    assert "RuntimeError" in caplog.text and "kind=note" in caplog.text
    assert "secret" not in caplog.text


async def _assert_sql_error_isolated(client, monkeypatch):
    import app.services.hubs.resolve as resolve_mod

    email = f"res-sql-isolate-{uuid.uuid4().hex}@example.com"
    token, fid, me = await ctx(client, email)
    audit_count = (
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.family_id == fid, AuditLog.action == AuditAction.key_unwrap)
    )
    async with db.SessionLocal() as s:
        before = (await s.execute(audit_count)).scalar_one()
    original = resolve_mod.RESOLVERS["note"]

    async def sql_error(c, tile, win):
        if tile.id == "boom":
            await c.session.execute(update(User).where(User.email == email).values(country="US"))
            await c.session.execute(text("SELECT hub_resolver_invalid_column"))
        else:
            # A later tile must still be able to query after a real DBAPI error.
            assert (
                await c.session.execute(select(User.country).where(User.email == email))
            ).scalar_one() == "GB"
        return await original(c, tile, win)

    monkeypatch.setitem(resolve_mod.RESOLVERS, "note", sql_error)
    out = await hub_data(client, token, fid, me, [{"id": "boom", "kind": "note"}, NOTE])
    assert (out["boom"]["status"], out["boom"]["reason"]) == ("unavailable", "internal_error")
    assert out["n1"]["status"] == "ok"
    async with db.SessionLocal() as s:
        assert (
            await s.execute(select(User.country).where(User.email == email))
        ).scalar_one() == "GB"
        assert (await s.execute(audit_count)).scalar_one() == before + 1


@pytest.mark.asyncio
async def test_sql_error_rolls_back_only_the_failed_tile(client, monkeypatch):
    await _assert_sql_error_isolated(client, monkeypatch)


@pytest.mark.pg
@pytest.mark.asyncio
async def test_postgres_sql_error_preserves_later_tiles_and_unwrap_audit(pg_client, monkeypatch):
    await _assert_sql_error_isolated(pg_client, monkeypatch)


@pytest.mark.asyncio
async def test_expected_tile_refusal_leaves_the_session_usable(client, monkeypatch):
    import app.services.hubs.resolve as resolve_mod

    token, fid, me = await ctx(client, "res-refusal@example.com")
    original = resolve_mod.RESOLVERS["note"]

    async def refusal(c, tile, win):
        if tile.id == "refused":
            raise TileError("unavailable", "too_much_data")
        await c.session.execute(text("SELECT 1"))
        return await original(c, tile, win)

    monkeypatch.setitem(resolve_mod.RESOLVERS, "note", refusal)
    out = await hub_data(client, token, fid, me, [{"id": "refused", "kind": "note"}, NOTE])
    assert (out["refused"]["status"], out["refused"]["reason"]) == (
        "unavailable",
        "too_much_data",
    )
    assert out["n1"]["status"] == "ok"


@pytest.mark.asyncio
async def test_viewer_may_resolve(client):
    token, fid, me = await ctx(client, "res-viewer-owner@example.com")
    viewer = await add_login(client, fid, "res-viewer@example.com", Role.viewer)
    out = await hub_data(client, viewer, fid, me, [NOTE])
    assert out["n1"]["status"] == "ok"


@pytest.mark.asyncio
async def test_demo_session_may_resolve_but_not_create(client):
    token, fid, me = await ctx(client, "res-demo@example.com")
    async with db.SessionLocal() as s:
        await s.execute(
            update(User).where(User.email == "res-demo@example.com").values(is_demo=True)
        )
        await s.commit()
    out = await hub_data(client, token, fid, me, [NOTE])
    assert out["n1"]["status"] == "ok"
    r = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "blank", "title": "x"},
        headers=auth(token),
    )
    assert r.status_code == 403 and "read-only" in r.text


def test_window_resolution():
    now = datetime.datetime(2026, 9, 28, 12, 0, tzinfo=datetime.UTC)
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/London")
    w = resolve_window(HubWindow(preset="14d"), tz, now)
    # 14D is fourteen whole London dates, 15 September through 28 September.
    assert w.start == datetime.datetime(2026, 9, 14, 23, 0, tzinfo=datetime.UTC)
    assert w.end + datetime.timedelta(microseconds=1) == datetime.datetime(
        2026, 9, 28, 23, 0, tzinfo=datetime.UTC
    )
    assert w.preset == "14d" and w.grain_days == 14
    assert resolve_window(HubWindow(preset="all"), tz, now).span_days == 3660
    c = resolve_window(HubWindow(start="2026-09-01", end="2026-09-01"), tz, now)
    # A custom range is whole LOCAL days: BST midnight is 23:00 UTC the day before.
    assert c.start == datetime.datetime(2026, 8, 31, 23, 0, tzinfo=datetime.UTC)
    assert c.dates(tz) == (datetime.date(2026, 9, 1), datetime.date(2026, 9, 1))
    p = previous_window(w)
    assert p.end < w.start and abs((p.end - p.start) - (w.end - w.start)).total_seconds() < 1e-3


NOW = datetime.datetime.now(tz=datetime.UTC)


def _chart(tile_id: str, key: str, **extra) -> dict:
    return {"id": tile_id, "kind": "chart", "ref": {"domain": "measurement", "key": key}, **extra}


@pytest.mark.asyncio
async def test_chart_raw_inside_fourteen_days_with_band(client):
    token, fid, me = await ctx(client, "chart-raw@example.com")
    await accept_range(client, token, fid, me, "heart_rate", "bpm", low=60, high=100)
    for d, v in ((5, 72), (3, 110), (1, 64)):
        await add_reading(client, token, fid, me, "heart_rate", v, NOW - datetime.timedelta(days=d))
    out = await hub_data(
        client, token, fid, me, [_chart("c", "heart_rate")], window={"preset": "14d"}
    )
    c = out["c"]
    assert c["status"] == "ok"
    s = c["series"]["series"][0]
    assert s["grain"] == "raw" and s["total_count"] == 3
    assert [p["v"] for p in s["points"]] == [72, 110, 64]
    assert c["series"]["band"]["low"] == 60 and c["series"]["band"]["high"] == 100


@pytest.mark.asyncio
async def test_chart_without_a_personal_range_draws_no_band(client):
    # User-owned ranges: the general 60-100 is only a suggestion, so the chart shades nothing.
    token, fid, me = await ctx(client, "chart-no-range@example.com")
    for d, v in ((5, 72), (3, 110), (1, 64)):
        await add_reading(client, token, fid, me, "heart_rate", v, NOW - datetime.timedelta(days=d))
    c = (
        await hub_data(
            client, token, fid, me, [_chart("c", "heart_rate")], window={"preset": "14d"}
        )
    )["c"]
    assert c["status"] == "ok"
    assert c["series"]["band"] is None


@pytest.mark.asyncio
async def test_chart_hour_buckets_carry_exact_extremes(client, monkeypatch):
    import app.services.hubs.grain as grain

    monkeypatch.setattr(grain, "RAW_PROMOTE_MAX_READINGS", 2)  # force the bucket path
    token, fid, me = await ctx(client, "chart-hour@example.com")
    base = (NOW - datetime.timedelta(days=40)).replace(minute=5, second=0, microsecond=0)
    for minutes, v in ((0, 60), (10, 90), (20, 75)):
        await add_reading(
            client, token, fid, me, "heart_rate", v, base + datetime.timedelta(minutes=minutes)
        )
    out = await hub_data(
        client, token, fid, me, [_chart("c", "heart_rate")], window={"preset": "90d"}
    )
    s = out["c"]["series"]["series"][0]
    assert s["grain"] == "hour" and s["total_count"] == 3
    (p,) = s["points"]
    assert (p["lo"], p["hi"], p["n"]) == (60, 90, 3)
    assert p["v"] == pytest.approx(75.0)


@pytest.mark.asyncio
async def test_sparse_bucketed_window_is_promoted_to_raw(client):
    token, fid, me = await ctx(client, "chart-sparse@example.com")
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=60))
    await add_reading(client, token, fid, me, "weight", 79, NOW - datetime.timedelta(days=2))
    s = (await hub_data(client, token, fid, me, [_chart("c", "weight")], window={"preset": "1y"}))[
        "c"
    ]["series"]["series"][0]
    assert s["grain"] == "raw" and [p["v"] for p in s["points"]] == [80, 79]


@pytest.mark.asyncio
async def test_incomplete_coverage_falls_back_to_thirty_raw_days(client, monkeypatch):
    import app.services.hubs.series as series

    async def rebuilding(_session, _fid):
        return {"complete": False, "rebuilding": True}

    monkeypatch.setattr(series, "rollup_coverage", rebuilding)
    token, fid, me = await ctx(client, "chart-fallback@example.com")
    await add_reading(client, token, fid, me, "weight", 80, NOW - datetime.timedelta(days=60))
    await add_reading(client, token, fid, me, "weight", 79, NOW - datetime.timedelta(days=2))
    c = (await hub_data(client, token, fid, me, [_chart("c", "weight")], window={"preset": "1y"}))[
        "c"
    ]
    s = c["series"]["series"][0]
    assert s["grain"] == "raw" and s["fallback_reason"] == "rebuilding"
    assert [p["v"] for p in s["points"]] == [79]
    start = datetime.datetime.fromisoformat(c["window"]["start"])
    end = datetime.datetime.fromisoformat(c["window"]["end"])
    assert end - start == datetime.timedelta(days=30)


@pytest.mark.asyncio
async def test_decrypt_budget_makes_the_tile_unavailable(client, monkeypatch):
    import app.services.hubs.resolve as resolve_mod

    monkeypatch.setattr(
        resolve_mod, "get_settings", lambda: types.SimpleNamespace(hub_decrypt_budget=2)
    )
    token, fid, me = await ctx(client, "chart-budget@example.com")
    for d in (1, 2, 3):
        await add_reading(
            client, token, fid, me, "weight", 80 + d, NOW - datetime.timedelta(days=d)
        )
    out = await hub_data(
        client, token, fid, me, [_chart("c", "weight"), NOTE], window={"preset": "14d"}
    )
    assert (out["c"]["status"], out["c"]["reason"]) == ("unavailable", "too_much_data")
    assert out["n1"]["status"] == "ok"


@pytest.mark.asyncio
async def test_blood_pressure_chart_is_a_pair_with_both_bands(client):
    token, fid, me = await ctx(client, "chart-bp@example.com")
    await accept_range(client, token, fid, me, "blood_pressure", "mmHg", **GENERAL_BP)
    await add_reading(
        client,
        token,
        fid,
        me,
        "blood_pressure",
        118,
        NOW - datetime.timedelta(days=1),
        value2=95,
        unit="mmHg",
    )
    c = (
        await hub_data(
            client, token, fid, me, [_chart("c", "blood_pressure")], window={"preset": "7d"}
        )
    )["c"]
    p = c["series"]["series"][0]["points"][0]
    assert (p["v"], p["v2"]) == (118, 95)
    band = c["series"]["band"]
    assert (band["low"], band["high"], band["low2"], band["high2"]) == (90, 120, 60, 80)


@pytest.mark.asyncio
async def test_empty_chart_is_empty_not_ok(client):
    token, fid, me = await ctx(client, "chart-empty@example.com")
    c = (await hub_data(client, token, fid, me, [_chart("c", "weight")]))["c"]
    assert c["status"] == "empty"


@pytest.mark.asyncio
async def test_regimen_uses_one_unwrap_and_charges_supplements(client, monkeypatch):
    import app.security.boundary as boundary
    import app.services.hubs.resolve as resolve_mod

    token, fid, me = await ctx(client, "chart-regimen@example.com")
    for name in ("Iron", "Zinc", "Vitamin D"):
        await add_supplement(client, token, fid, me, name)
    opened = boundary.build_tno_family_cipher
    calls = []

    async def counted(*args, **kwargs):
        calls.append(1)
        return await opened(*args, **kwargs)

    monkeypatch.setattr(boundary, "build_tno_family_cipher", counted)
    c = (await hub_data(client, token, fid, me, [_chart("c", "weight", regimen=True)]))["c"]
    assert c["status"] == "empty" and len(c["supplements"]) == 3
    assert len(calls) == 2  # the person's sealed name, then the whole page
    monkeypatch.setattr(
        resolve_mod, "get_settings", lambda: types.SimpleNamespace(hub_decrypt_budget=2)
    )
    c = (await hub_data(client, token, fid, me, [_chart("c", "weight", regimen=True)]))["c"]
    assert (c["status"], c["reason"]) == ("unavailable", "too_much_data")


async def _readings(client, token, fid, me, metric, pairs, **kw):
    for days_ago, v in pairs:
        await add_reading(
            client, token, fid, me, metric, v, NOW - datetime.timedelta(days=days_ago), **kw
        )


@pytest.mark.asyncio
async def test_stat_latest_mean_min_max_count(client):
    token, fid, me = await ctx(client, "stat-basic@example.com")
    await _readings(client, token, fid, me, "weight", [(3, 80), (2, 82), (1, 81)], unit="kg")
    tiles = [stat_tile(s, "weight", s) for s in ("latest", "mean", "min", "max", "count")]
    out = await hub_data(client, token, fid, me, tiles, window={"preset": "14d"})
    got = {k: (v["stat"]["value"], v["stat"]["n"]) for k, v in out.items()}
    assert got == {
        "latest": (81, 3),
        "mean": (81.0, 3),
        "min": (80, 3),
        "max": (82, 3),
        "count": (3, 3),
    }
    assert out["latest"]["stat"]["unit"] == "kg" and out["latest"]["stat"]["label"] == "Weight"
    # Weight has no built-in band and no override.
    nb = (
        await hub_data(
            client,
            token,
            fid,
            me,
            [stat_tile("nb", "weight", "in_range_pct")],
            window={"preset": "14d"},
        )
    )["nb"]
    assert (nb["status"], nb["reason"]) == ("unavailable", "no_reference_band")


@pytest.mark.asyncio
async def test_wide_mean_is_the_mean_of_readings_not_of_buckets(client):
    token, fid, me = await ctx(client, "stat-exact@example.com")
    # Day A: 4, 4 (two readings, same UTC day). Day B: 10.
    # Mean of readings = 18/3 = 6.0; the mean of the day means would be (4 + 10)/2 = 7.0.
    day_a = (NOW - datetime.timedelta(days=40)).replace(hour=9, minute=0, second=0, microsecond=0)
    for at, v in (
        (day_a, 4),
        (day_a + datetime.timedelta(hours=1), 4),
        (NOW - datetime.timedelta(days=20), 10),
    ):
        await add_reading(client, token, fid, me, "blood_glucose", v, at, unit="mmol/L")
    out = await hub_data(
        client, token, fid, me, [stat_tile("m", "blood_glucose", "mean")], window={"preset": "90d"}
    )
    assert out["m"]["stat"]["value"] == pytest.approx(6.0) and out["m"]["stat"]["n"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("preset", ["1y", "all", "custom"])
async def test_long_descriptive_stats_remain_exact_without_verdicts(client, monkeypatch, preset):
    import app.services.hubs.glance as glance
    import app.services.hubs.series as series

    token, fid, me = await ctx(client, f"stat-long-{preset}@example.com")
    base = (NOW - datetime.timedelta(days=150)).replace(hour=9, minute=0, second=0, microsecond=0)
    for metric, unit, values in [
        ("weight", "kg", [80, 80, 92]),
        ("steps", None, [3000, 2000, 7000]),
    ]:
        for hours, value in zip([0, 1, 24], values, strict=True):
            await add_reading(
                client,
                token,
                fid,
                me,
                metric,
                value,
                base + datetime.timedelta(hours=hours),
                unit=unit,
            )
    original = series.read_raw

    async def boundary_only(c, metric, custom, start, end):
        assert end - start <= datetime.timedelta(days=1), "wide stats decrypted interior rows"
        return await original(c, metric, custom, start, end)

    monkeypatch.setattr(series, "read_raw", boundary_only)
    # glance imports read_raw by name, so patch both bindings to guard its direct
    # fallback and midnight-split reads as well as callers using series.read_raw.
    monkeypatch.setattr(glance, "read_raw", boundary_only)
    window = (
        {"preset": preset}
        if preset != "custom"
        else {
            "start": (NOW - datetime.timedelta(days=180)).date().isoformat(),
            "end": NOW.date().isoformat(),
        }
    )
    tiles = [
        stat_tile(f"{metric}-{stat}", metric, stat)
        for metric in ["weight", "steps"]
        for stat in ["latest", "mean", "min", "max", "count"]
    ]
    out = await hub_data(client, token, fid, me, tiles, window=window, tz="UTC")
    for metric, expected in [
        ("weight", [92, 84, 80, 92, 3]),
        ("steps", [7000, 6000, 5000, 7000, 2]),
    ]:
        for stat, value in zip(["latest", "mean", "min", "max", "count"], expected, strict=True):
            tile = out[f"{metric}-{stat}"]
            assert tile["status"] == "ok", tile
            assert tile["stat"]["value"] == value
            assert tile["stat"]["in_range"] is None
            assert tile["measurement_summary"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tz", ["Europe/London", "Asia/Kathmandu"])
async def test_long_cumulative_stats_use_account_days(client, tz):
    from zoneinfo import ZoneInfo

    token, fid, me = await ctx(client, f"long-account-{tz.split('/')[-1]}@example.com")
    # London DST day and a fractional-offset midnight both cross UTC buckets.
    day = datetime.datetime(2026, 3, 29, tzinfo=ZoneInfo(tz))
    for at, value in [
        (day + datetime.timedelta(minutes=10), 2000),
        (day + datetime.timedelta(hours=23, minutes=50), 3000),
        (day + datetime.timedelta(days=1, minutes=10), 7000),
    ]:
        await add_reading(client, token, fid, me, "steps", value, at.astimezone(datetime.UTC))
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [stat_tile("s", "steps", "mean")],
        window={"start": "2026-01-01", "end": "2026-05-01"},
        tz=tz,
    )
    assert out["s"]["status"] == "ok", out
    assert (out["s"]["stat"]["value"], out["s"]["stat"]["n"]) == (6000, 2)


@pytest.mark.asyncio
async def test_long_latest_charges_one_row_not_the_whole_history(client):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs.glance import compute_stat
    from tests.hub_helpers import resolve_ctx

    token, fid, me = await ctx(client, "long-latest-budget@example.com")
    await _readings(client, token, fid, me, "weight", [(300, 80), (150, 82), (1, 81)], unit="kg")
    async with resolve_ctx(fid, me, budget=1) as c:
        out = await compute_stat(
            c,
            SeriesRef(domain="measurement", key="weight"),
            "latest",
            resolve_window(HubWindow(preset="all"), c.tz, c.now),
        )
        assert (out.value, out.unit, c.budget.used) == (81, "kg", 1)


@pytest.mark.asyncio
async def test_cumulative_stat_uses_day_totals(client):
    token, fid, me = await ctx(client, "stat-steps@example.com")
    base = (NOW - datetime.timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    for offset, v in ((0, 3000), (1, 2000), (24, 7000)):
        await add_reading(
            client, token, fid, me, "steps", v, base + datetime.timedelta(hours=offset)
        )
    out = await hub_data(
        client, token, fid, me, [stat_tile("s", "steps", "mean")], window={"preset": "7d"}
    )
    assert out["s"]["stat"]["value"] == pytest.approx(6000.0) and out["s"]["stat"]["n"] == 2


@pytest.mark.asyncio
async def test_previous_period_delta_and_withholding(client):
    token, fid, me = await ctx(client, "stat-prev@example.com")
    await _readings(
        client, token, fid, me, "weight", [(d, 80 + (5 - d)) for d in range(1, 6)]
    )  # 84..80 → mean 82
    await _readings(
        client, token, fid, me, "weight", [(15 + d, 90) for d in range(5)]
    )  # previous 14 days
    tile = stat_tile("w", "weight", "mean", compare="previous_period")
    w = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["w"]
    assert w["status"] == "ok"
    assert (w["stat"]["value"], w["stat"]["previous"], w["stat"]["delta"]) == (82.0, 90.0, -8.0)
    assert (w["stat"]["n"], w["stat"]["previous_n"]) == (5, 5)

    token2, fid2, me2 = await ctx(client, "stat-prev2@example.com")
    await _readings(client, token2, fid2, me2, "weight", [(d, 80) for d in range(1, 6)])
    await _readings(client, token2, fid2, me2, "weight", [(15 + d, 90) for d in range(4)])
    w = (await hub_data(client, token2, fid2, me2, [tile], window={"preset": "14d"}))["w"]
    assert (w["status"], w["reason"]) == ("insufficient", "not_enough_readings")
    assert w["detail"] == {"have": 4, "need": 5, "excluded": None}
    assert w["stat"]["delta"] is None and w["stat"]["previous"] == 90.0


@pytest.mark.asyncio
async def test_in_range_pct_is_reading_level_and_refuses_wide_windows(client):
    token, fid, me = await ctx(client, "stat-tir@example.com")
    await accept_range(client, token, fid, me, "heart_rate", "bpm", low=60, high=100)
    await _readings(client, token, fid, me, "heart_rate", [(4, 55), (3, 70), (2, 80), (1, 105)])
    tile = stat_tile("r", "heart_rate", "in_range_pct")
    r = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["r"]
    assert (r["status"], r["reason"]) == ("insufficient", "not_enough_readings")
    assert r["stat"] is None
    await _readings(client, token, fid, me, "heart_rate", [(5, 75)])
    r = (await hub_data(client, token, fid, me, [tile], window={"preset": "14d"}))["r"]
    assert r["stat"]["value"] == pytest.approx(60.0)
    # A percentage has no measurement-range category. The summary names each verdict's basis.
    assert r["stat"]["in_range"] is None
    assert any(v["basis"] == "window_range_share" for v in r["measurement_summary"]["verdicts"])
    wide = (await hub_data(client, token, fid, me, [tile], window={"preset": "1y"}))["r"]
    assert (wide["status"], wide["reason"]) == ("unavailable", "window_too_long")
    assert wide["stat"] is None


@pytest.mark.asyncio
async def test_bp_latest_judges_both_values(client):
    token, fid, me = await ctx(client, "stat-bp@example.com")
    await accept_range(client, token, fid, me, "blood_pressure", "mmHg", **GENERAL_BP)
    await add_reading(
        client,
        token,
        fid,
        me,
        "blood_pressure",
        118,
        NOW - datetime.timedelta(hours=2),
        value2=95,
        unit="mmHg",
    )
    s = (await hub_data(client, token, fid, me, [stat_tile("b", "blood_pressure")]))["b"]["stat"]
    assert (s["value"], s["value2"], s["in_range"]) == (118, 95, "high")


@pytest.mark.asyncio
async def test_stat_over_a_day_domain(client):
    token, fid, me = await ctx(client, "stat-sleep@example.com")
    for n, minutes in ((1, 420), (2, 480)):
        d = (NOW - datetime.timedelta(days=n)).date()
        r = await client.post(
            f"/families/{fid}/sleep-entries",
            json={"member_id": str(me), "night_of": d.isoformat(), "duration_min": minutes},
            headers=auth(token),
        )
        assert r.status_code == 201
    tile = {
        "id": "s",
        "kind": "stat",
        "ref": {"domain": "sleep", "key": "night", "field": "duration"},
        "stat": "mean",
    }
    s = (await hub_data(client, token, fid, me, [tile], window={"preset": "7d"}))["s"]
    assert (s["stat"]["value"], s["stat"]["n"], s["stat"]["unit"]) == (450.0, 2, "min")
    assert s["stat"]["label"] == "Sleep duration"


@pytest.mark.asyncio
async def test_adherence_carries_supplements_and_window_intakes(client):
    token, fid, me = await ctx(client, "glance-adh@example.com")
    # Live/print/archive renderers must recognise the resolver's actual no-schedule shape.
    empty = await hub_data(
        client, token, fid, me, [{"id": "all", "kind": "adherence"}], window={"preset": "30d"}
    )
    assert empty["all"]["status"] == "empty"
    assert empty["all"]["supplements"] == []
    assert empty["all"]["intakes"] == []
    sid = await add_supplement(client, token, fid, me, "Metformin", kind="medication")
    await add_supplement(client, token, fid, me, "Fish oil")
    d = (NOW - datetime.timedelta(days=1)).date().isoformat()
    r = await client.post(
        f"/families/{fid}/supplements/{sid}/log", json={"taken_on": d}, headers=auth(token)
    )
    assert r.status_code == 201
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [
            {"id": "all", "kind": "adherence"},
            {"id": "meds", "kind": "adherence", "item_kind": "medication"},
            {"id": "one", "kind": "adherence", "supplement_ids": [str(sid)]},
        ],
        window={"preset": "30d"},
    )
    assert len(out["all"]["supplements"]) == 2
    assert [s["name"] for s in out["meds"]["supplements"]] == ["Metformin"]
    assert [i["taken_on"] for i in out["one"]["intakes"]] == [d]


@pytest.mark.asyncio
async def test_sleep_tile_never_carries_the_sleep_note(client):
    token, fid, me = await ctx(client, "glance-sleep@example.com")
    d = (NOW - datetime.timedelta(days=1)).date().isoformat()
    r = await client.post(
        f"/families/{fid}/sleep-entries",
        json={
            "member_id": str(me),
            "night_of": d,
            "duration_min": 400,
            "journal": "dreamt of work",
        },
        headers=auth(token),
    )
    assert r.status_code == 201
    s = (
        await hub_data(
            client, token, fid, me, [{"id": "s", "kind": "sleep"}], window={"preset": "7d"}
        )
    )["s"]
    assert s["status"] == "ok" and s["sleep_entries"][0]["duration_min"] == 400
    assert s["sleep_entries"][0]["journal"] is None


@pytest.mark.asyncio
async def test_mood_tile_is_text_free_and_forbidden_to_others(client):
    token, fid, me = await ctx(client, "glance-mood@example.com")
    d = (NOW - datetime.timedelta(days=1)).date().isoformat()
    r = await client.put(
        f"/families/{fid}/journal-entries",
        json={
            "member_id": str(me),
            "entry_date": d,
            "text": "TOPSECRET diary",
            "mood": 2,
            "tags": ["work"],
        },
        headers=auth(token),
    )
    assert r.status_code == 200
    body_tiles = [
        {"id": "m", "kind": "mood"},
        {"id": "x", "kind": "stat", "ref": {"domain": "mood", "key": "journal"}, "stat": "mean"},
    ]
    r = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"tiles": body_tiles, "tz": "UTC"},
        headers=auth(token),
    )
    assert "TOPSECRET" not in r.text
    tiles = {t["tile_id"]: t for t in r.json()["tiles"]}
    assert tiles["m"]["mood_points"] == [{"entry_date": d, "mood": 2, "tags": ["work"]}]
    member_login = await add_login(client, fid, "glance-mood-b@example.com", Role.member)
    other = await hub_data(client, member_login, fid, me, body_tiles)
    assert (other["m"]["status"], other["m"]["reason"]) == ("forbidden", "journal_private")
    assert (other["x"]["status"], other["x"]["reason"]) == ("forbidden", "journal_private")
    assert other["m"]["mood_points"] is None


@pytest.mark.asyncio
async def test_appointments_are_upcoming_non_reminder_events(client):
    token, fid, me = await ctx(client, "glance-appt@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    for title, offset, etype in (
        ("Diabetes clinic", 10, "appointment"),
        ("Far away", 120, "appointment"),
        ("Log your sleep", 1, "sleep"),
    ):
        r = await client.post(
            f"/families/{fid}/events",
            json={
                "member_id": str(me),
                "title": title,
                "event_type": etype,
                "scheduled_for": (today + datetime.timedelta(days=offset)).isoformat(),
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    a = (
        await hub_data(
            client, token, fid, me, [{"id": "a", "kind": "appointments", "days_ahead": 90}]
        )
    )["a"]
    assert [e["title"] for e in a["events"]] == ["Diabetes clinic"]


@pytest.mark.asyncio
async def test_an_appointment_without_a_zone_is_due_on_the_viewers_clock(client):
    token, fid, me = await ctx(client, "glance-appt-zone@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() + datetime.timedelta(days=10)
    r = await client.post(
        f"/families/{fid}/events",
        json={
            "member_id": str(me),
            "title": "Clinic",
            "event_type": "appointment",
            "scheduled_for": day.isoformat(),
            "scheduled_time": "20:00",
            "reminder_days_before": 0,
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    tile = [{"id": "a", "kind": "appointments", "days_ahead": 90}]
    a = (await hub_data(client, token, fid, me, tile, tz="Asia/Tokyo"))["a"]
    due = datetime.datetime.fromisoformat(a["events"][0]["reminder_due_at"])
    assert due == datetime.datetime.combine(day, datetime.time(11), tzinfo=datetime.UTC)
