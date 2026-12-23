"""A hub shows a measurement in the unit the account reads it in on
its Measurements page (`measurement_display_unit`, the twin of web `measurementDisplayUnit`),
in-app and in the archive; a share link and print stay canonical like the physician report.

The regression: a US account's glucose stat tile read 7.6 (canonical mmol/L) while its
Measurements page read 136.6 mg/dL for the same window."""

from __future__ import annotations

import datetime
import json
import pathlib
import uuid

import pytest
from sqlalchemy import update

import app.db as db
from app.models.user import User
from app.services.hubs.display import DisplayPrefs, result_for_display
from app.services.measurement_units import measurement_display_unit
from tests.hub_helpers import (
    accept_range,
    add_reading,
    auth,
    ctx,
    enable_flag,
    hub_data,
    stat_tile,
)

NOW = datetime.datetime.now(tz=datetime.UTC)
MGDL = 18.0182
FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "measurement_display_unit_v1.json"


@pytest.mark.parametrize("v", json.loads(FIXTURE.read_text()))
def test_display_unit_twin_matches_the_shared_vectors(v):
    got = measurement_display_unit(v["metric"], v["system"], v["country"], v["temperature_unit"])
    assert got == v["unit"]


async def _prefs(email: str, **values: str | None) -> None:
    async with db.SessionLocal() as s:
        await s.execute(update(User).where(User.email == email).values(**values))
        await s.commit()


async def _glucose(client, token, fid, me, values: list[float]) -> None:
    for i, v in enumerate(values):
        at = NOW - datetime.timedelta(days=len(values) - i)
        await add_reading(client, token, fid, me, "blood_glucose", v, at, unit="mmol/L")


def _chart(tile_id: str, key: str) -> dict:
    return {"id": tile_id, "kind": "chart", "ref": {"domain": "measurement", "key": key}}


@pytest.mark.asyncio
async def test_us_account_hub_glucose_reads_mg_dl_like_its_measurements_page(client):
    email = "hub-units-us@example.com"
    token, fid, me = await ctx(client, email)
    await _prefs(email, country="US")
    await accept_range(client, token, fid, me, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    values = [7.0, 8.0, 7.5, 7.2, 8.2]
    await _glucose(client, token, fid, me, values)
    tiles = [stat_tile("mean", "blood_glucose", "mean"), _chart("c", "blood_glucose")]
    tiles.append(stat_tile("pct", "blood_glucose", "in_range_pct"))
    out = await hub_data(client, token, fid, me, tiles, window={"preset": "14d"})

    mean = out["mean"]["stat"]
    assert mean["unit"] == "mg/dL"
    assert mean["value"] == pytest.approx(sum(values) / len(values) * MGDL)
    assert mean["band"]["low"] == pytest.approx(3.9 * MGDL)
    assert mean["band"]["high"] == pytest.approx(10.0 * MGDL)
    # A share of readings has no unit and is never converted.
    assert out["pct"]["stat"]["unit"] == "%" and out["pct"]["stat"]["value"] == 100

    series = out["c"]["series"]
    assert series["series"][0]["unit"] == "mg/dL"
    assert [p["v"] for p in series["series"][0]["points"]] == pytest.approx(
        [v * MGDL for v in values]
    )
    assert series["band"]["low"] == pytest.approx(3.9 * MGDL)
    # The SeriesSummaryOut rides canonical, as everywhere in the API; clients project it.
    assert out["mean"]["measurement_summary"]["unit"] == "mmol/L"


@pytest.mark.asyncio
async def test_mmol_account_and_egress_stay_canonical(client):
    email = "hub-units-gb@example.com"
    token, fid, me = await ctx(client, email)  # registered with country GB
    await _glucose(client, token, fid, me, [7.0, 8.0])
    tile = [stat_tile("latest", "blood_glucose", "latest")]
    gb = (await hub_data(client, token, fid, me, tile, window={"preset": "14d"}))["latest"]
    assert (gb["stat"]["unit"], gb["stat"]["value"]) == ("mmol/L", 8.0)

    # Egress (web print = what a share link carries) is canonical whatever the account.
    await _prefs(email, country="US")
    r = await client.post(
        f"/families/{fid}/members/{me}/hub-data",
        json={"tiles": tile, "window": {"preset": "14d"}, "tz": "UTC", "egress": True},
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    printed = r.json()["tiles"][0]["stat"]
    assert (printed["unit"], printed["value"]) == ("mmol/L", 8.0)


@pytest.mark.asyncio
async def test_imperial_weight_and_fahrenheit_follow_the_account(client):
    email = "hub-units-imperial@example.com"
    token, fid, me = await ctx(client, email)
    await _prefs(email, unit_system="imperial", temperature_unit="f")
    for i, v in enumerate([80.0, 81.0, 82.0, 81.0, 80.0, 79.0]):
        at = NOW - datetime.timedelta(days=30 - i)
        await add_reading(client, token, fid, me, "weight", v, at, unit="kg")
        await add_reading(
            client, token, fid, me, "weight", v - 1, at + datetime.timedelta(days=20), unit="kg"
        )
    await add_reading(
        client, token, fid, me, "temperature", 37.0, NOW - datetime.timedelta(days=1), unit="°C"
    )
    compare = {
        "id": "k",
        "kind": "compare",
        "refs": [{"domain": "measurement", "key": "weight"}],
        "stat": "mean",
        "mode": "custom",
        "a": {
            "start": (NOW - datetime.timedelta(days=31)).date().isoformat(),
            "end": (NOW - datetime.timedelta(days=24)).date().isoformat(),
        },
        "b": {
            "start": (NOW - datetime.timedelta(days=11)).date().isoformat(),
            "end": (NOW - datetime.timedelta(days=1)).date().isoformat(),
        },
    }
    tiles = [stat_tile("w", "weight", "latest"), stat_tile("t", "temperature", "latest"), compare]
    out = await hub_data(client, token, fid, me, tiles, window={"preset": "90d"})
    lb = 1 / 0.45359237
    assert out["w"]["stat"]["unit"] == "lb"
    assert out["w"]["stat"]["value"] == pytest.approx(78.0 * lb)
    assert out["t"]["stat"]["unit"] == "°F"
    assert out["t"]["stat"]["value"] == pytest.approx(98.6)
    row = out["k"]["compare"]["rows"][0]
    assert row["unit"] == "lb"
    assert row["a"] == pytest.approx(80.5 * lb) and row["b"] == pytest.approx(79.5 * lb)
    assert row["delta"] == pytest.approx(-1.0 * lb)

    # The series picker names the series by the same unit its tiles show.
    r = await client.get(f"/families/{fid}/members/{me}/hub-series", headers=auth(token))
    assert r.status_code == 200, r.text
    units = {s["ref"]["key"]: s["unit"] for s in r.json() if s["ref"]["domain"] == "measurement"}
    assert units["weight"] == "lb" and units["temperature"] == "°F"


def test_correlation_line_follows_the_converted_axes():
    from app.schemas.hubs import (
        CorrelationData,
        CorrelationPoint,
        CorrelationTileConfig,
        ResolvedWindow,
        TileResult,
    )

    tile = CorrelationTileConfig.model_validate(
        {
            "id": "c",
            "kind": "correlation",
            "x": {"domain": "measurement", "key": "temperature"},
            "y": {"domain": "measurement", "key": "blood_glucose"},
        }
    )
    day = datetime.date(2026, 1, 1)
    pts = [(36.0, 5.0), (37.0, 6.0), (38.0, 8.0)]
    result = TileResult(
        tile_id="c",
        kind="correlation",
        status="ok",
        window=ResolvedWindow(start=NOW, end=NOW),
        correlation=CorrelationData(
            x_label="Temperature",
            y_label="Glucose",
            x_unit="°C",
            y_unit="mmol/L",
            points=[CorrelationPoint(day=day, x=x, y=y) for x, y in pts],
            n=3,
            r=0.98,
            slope=1.5,
            intercept=-49.1666,
            day_basis="local",
        ),
    )
    out = result_for_display(result, tile, DisplayPrefs("metric", "US", "f")).correlation
    assert out is not None and (out.x_unit, out.y_unit) == ("°F", "mg/dL")
    assert out.r == 0.98
    for (x, y), p in zip(pts, out.points, strict=True):
        assert p.x == pytest.approx(x * 9 / 5 + 32) and p.y == pytest.approx(y * MGDL)
        # The fitted line still passes through each converted (x, line(x)) point.
        assert out.slope * p.x + out.intercept == pytest.approx((1.5 * x - 49.1666) * MGDL)
    # The memoised canonical result is untouched.
    assert result.correlation.x_unit == "°C"


@pytest.mark.asyncio
async def test_the_archive_hub_data_uses_the_exporters_units(client):
    from app.security.principal import Principal
    from app.services.hubs.archive import build_hub_data
    from app.services.hubs.display import principal_display_prefs
    from tests.device_transport import open_family_cipher

    email = "hub-units-archive@example.com"
    token, fid, me = await ctx(client, email)
    await _prefs(email, country="US")
    await _glucose(client, token, fid, me, [7.0, 8.0])
    await enable_flag("hub_builder")
    hub = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "blank", "title": "Glucose"},
        headers=auth(token),
    )
    assert hub.status_code == 201, hub.text
    r = await client.put(
        f"/families/{fid}/hubs/{hub.json()['id']}",
        json={
            "version": 1,
            "title": "Glucose",
            "default_window": {"preset": "90d"},
            "tiles": [stat_tile("g", "blood_glucose", "latest")],
        },
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    uid = uuid.UUID((await client.get("/me", headers=auth(token))).json()["id"])
    principal = Principal.user(str(uid))
    async with db.SessionLocal() as s:
        prefs = await principal_display_prefs(s, principal)
        async with open_family_cipher(s, fid, principal, reason="test") as cipher:
            rows = await build_hub_data(s, cipher, fid, [me], principal, display=prefs)
        await s.commit()
    stats = [t["stat"] for row in rows for t in row["data"]["tiles"] if t["tile_id"] == "g"]
    assert stats and all(st["unit"] == "mg/dL" for st in stats)
    assert stats[0]["value"] == pytest.approx(8.0 * MGDL)
