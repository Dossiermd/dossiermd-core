"""HTTP/report/hub agreement and egress refusal over real encrypted storage."""

import datetime as dt
import json
import os
import statistics
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app import db
from app.config import get_settings
from app.models.measurement import MetricType
from app.models.metric_range import MetricRange
from app.schemas.hubs import HubWindow, Tile
from app.services.hubs.resolve import resolve_tiles
from tests.hub_helpers import (
    GENERAL_BP,
    accept_range,
    add_reading,
    enable_flag,
    hub_data,
    resolve_ctx,
    stat_tile,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_clinical_correctness import seed_clinical_readings
from tests.test_hub_share import fetch_shared, make_hub, mint
from tests.test_measurement_summary import _auth, _ctx
from tests.test_measurement_summary import rclient as rclient
from tests.test_measurement_summary_loader import AS_OF, seed_policy_condition, summary

pytestmark = pytest.mark.usefixtures("enforced_mode", "hub_copies")

WINDOW = {"start": "2026-10-03", "end": "2026-10-16"}


async def report(client, token, fid, member, **params):
    return await client.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "window_days": 14, "tz": "Europe/London", **params},
    )


async def resolve_surface(client, token, fid, member, tiles, surface, monkeypatch):
    from app.services import report_share

    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    if surface == "app":
        return await hub_data(client, token, fid, member, tiles, window=WINDOW, tz="Asia/Kathmandu")
    if surface in ("archive", "egress"):
        async with resolve_ctx(
            uuid.UUID(str(fid)), uuid.UUID(str(member)), mode=surface, tz="Asia/Kathmandu"
        ) as context:
            context.now = AS_OF
            out = await resolve_tiles(
                context, [TypeAdapter(Tile).validate_python(t) for t in tiles], HubWindow(**WINDOW)
            )
        return {t.tile_id: t.model_dump(mode="json") for t in out.tiles}
    await enable_flag("hub_builder")
    await client.patch("/me", headers=_auth(token), json={"timezone": "Asia/Kathmandu"})
    hub = await make_hub(client, token, fid, member, [{**t, "window": WINDOW} for t in tiles])
    if surface == "print":
        response = await client.post(
            f"/families/{fid}/members/{member}/hub-data",
            headers=_auth(token),
            json={"hub_id": hub["id"], "egress": True, "tz": "Asia/Kathmandu"},
        )
        assert response.status_code == 200, response.text
        return {t["tile_id"]: t for t in response.json()["tiles"]}
    response = await mint(client, token, fid, member, hub["id"], window_days=14)
    assert response.status_code == 201, response.text
    link = response.json()
    response = await fetch_shared(client, link["token"], link["password"])
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return {t["tile_id"]: t for t in response.json()["hub"]["data"]["tiles"]}


@pytest.mark.asyncio
async def test_public_report_filters_policy_and_keeps_other_sections_over_cap_before_decrypt(
    rclient, monkeypatch
):
    from app.services import measurement_summary, report_share

    token, fid, member = await _ctx(rclient, f"public-policy-{uuid.uuid4().hex}@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    await seed_policy_condition(
        rclient, token, fid, member, private=True, code_system="icd10", code="E10"
    )
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    opens = []
    original = report_share.open_family_cipher

    @asynccontextmanager
    async def spy(*args, **kwargs):
        opens.append(1)
        async with original(*args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(report_share, "open_family_cipher", spy)

    def forbidden(*a, **kw):
        raise AssertionError("nested boundary or forbidden value decryption")

    monkeypatch.setattr(measurement_summary, "open_family_cipher", forbidden)
    response = await report(rclient, token, fid, member)
    assert response.status_code == 200, response.text
    assert opens == [1]
    assert response.json()["measurement_summaries"][0]["resolved_range"]["high"] == 7.8
    # A report never carries the product's proposal (a condition-based one would disclose it).
    assert response.json()["measurement_summaries"][0]["suggested_range"] is None
    response = await mint_report_link(
        rclient,
        fid,
        member,
        {"sections": ["measurements", "records"], "window_days": 14},
        _auth(token),
    )
    assert response.status_code == 201, response.text
    link = response.json()
    assert link["password"]
    opens.clear()
    response = await fetch_shared(rclient, link["token"], link["password"])
    assert response.status_code == 200, response.text
    # The device sealed the reviewed copy when the link was made: serving it opens no key.
    assert "no-store" in response.headers["cache-control"] and opens == []
    assert response.json()["measurement_summaries"][0]["resolved_range"]["high"] == 7.8
    assert response.json()["measurement_summaries"][0]["suggested_range"] is None
    await seed_policy_condition(rclient, token, fid, member, title="Asthma")
    # Each metric is below the cap on its own; the report conservatively bounds all metrics.
    await add_reading(rclient, token, fid, member, "heart_rate", 75, AS_OF - dt.timedelta(hours=1))
    monkeypatch.setattr(get_settings(), "measurement_explode_cap", 5)
    monkeypatch.setattr("app.services.measurement.decrypt_measurement", forbidden)
    response = await mint_report_link(
        rclient,
        fid,
        member,
        {"sections": ["measurements", "records"], "window_days": 14},
        _auth(token),
    )
    assert response.status_code == 201, response.text
    link = response.json()
    response = await fetch_shared(rclient, link["token"], link["password"])
    assert response.status_code == 200, response.text
    assert response.json()["measurement_unavailable_reason"] == "too_much_data"
    assert "no-store" in response.headers["cache-control"]
    assert response.json()["measurement_summaries"] == response.json()["measurements"] == []
    assert [r["title"] for r in response.json()["records"]] == ["Asthma"]
    response = await report(rclient, token, fid, member, sections="measurements,records")
    assert response.status_code == 200, response.text
    assert response.json()["measurement_unavailable_reason"] == "too_much_data"
    assert [r["title"] for r in response.json()["records"]] == ["Asthma"]


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize(
    "surface", ["report", "public", "app", "egress", "archive", "share", "print"]
)
async def test_condition_policy_metadata_is_owner_only(rclient, monkeypatch, surface, accepted):
    """Accepted: the person's own 3.9-10 band, provenance neutralised off the app surface.
    Not accepted: nothing is applied anywhere; the condition-based SUGGESTION is the owner's
    (app surface) only and never reaches a report, share, archive or print."""
    from app.services import report_share

    token, fid, member = await _ctx(rclient, f"egress-policy-{surface}-{accepted}@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    if accepted:
        await accept_range(
            rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=10.0
        )
    await seed_policy_condition(
        rclient, token, fid, member, title="Diabetes", code_system="icd10", code="E10"
    )
    await seed_policy_condition(
        rclient, token, fid, member, title="Hypertension", code_system="icd10", code="I10"
    )
    await add_reading(
        rclient,
        token,
        fid,
        member,
        "blood_pressure",
        110,
        AS_OF - dt.timedelta(hours=1),
        value2=70,
        unit="mmHg",
    )
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    if surface in ("report", "public"):
        if surface == "report":
            response = await report(rclient, token, fid, member)
        else:
            link_response = await mint_report_link(
                rclient,
                fid,
                member,
                {"sections": ["measurements"], "window_days": 14},
                _auth(token),
            )
            assert link_response.status_code == 201, link_response.text
            link = link_response.json()
            response = await fetch_shared(rclient, link["token"], link["password"])
        assert response.status_code == 200, response.text
        summaries = response.json()["measurement_summaries"]
    else:
        out = await resolve_surface(
            rclient,
            token,
            fid,
            member,
            [
                stat_tile("bp", "blood_pressure"),
                stat_tile("g", "blood_glucose"),
                {"id": "rich", "kind": "glucose"},
            ],
            surface,
            monkeypatch,
        )
        summaries = [
            out["bp"]["measurement_summary"],
            out["g"]["measurement_summary"],
            out["rich"]["glucose_summary"],
        ]
    bp = next(s for s in summaries if s["metric_type"] == "blood_pressure")
    glucose = [s for s in summaries if s["metric_type"] == "blood_glucose"]
    assert glucose
    if surface == "app":
        assert bp["prompts"][0]["action"] == "edit_metric_range"
    if accepted:
        assert all(s["resolved_range"]["high"] == 10 for s in glucose)
        assert all(s["suggested_range"] is None for s in glucose)  # nothing left to suggest
    else:
        assert all(s["resolved_range"]["high"] is None for s in glucose)
        assert all(s["resolved_range"]["label"] == "No reference" for s in glucose)
        assert all(s["counts"] is None and s["percentages"] is None for s in glucose)
    if surface == "app":
        if accepted:
            assert all(s["resolved_range"]["sources"]["high"] == "personal" for s in glucose)
        else:
            for s in glucose:
                assert s["suggested_range"]["high"] == 10
                assert s["suggested_range"]["label"] == "Condition-based target"
                assert s["suggested_range"]["sources"]["high"] == "condition"
    else:
        for s in summaries:
            assert not s.get("prompts")
            assert s.get("suggested_range") is None
            assert "condition" not in json.dumps(s).lower()
        if accepted:
            assert all(s["resolved_range"]["label"] == "Shared target" for s in glucose)
            assert all(s["resolved_range"]["sources"]["high"] == "shared" for s in glucose)


@pytest.mark.asyncio
async def test_omitted_or_condition_scoped_report_never_loads_summaries(rclient, monkeypatch):
    from app.services import report_share

    token, fid, member = await _ctx(rclient, "report-omitted-summary@example.com")
    rid = await seed_policy_condition(rclient, token, fid, member, title="Asthma")

    def forbidden(*a, **kw):
        raise AssertionError("omitted measurement section was loaded")

    monkeypatch.setattr(report_share, "summarise_with_cipher", forbidden)
    response = await report(rclient, token, fid, member, sections="profile")
    assert response.status_code == 200 and response.json()["measurement_summaries"] == []
    response = await mint_report_link(
        rclient,
        fid,
        member,
        {"sections": ["measurements", "records"], "condition_ids": [rid]},
        _auth(token),
    )
    assert response.status_code == 201, response.text
    link = response.json()
    response = await fetch_shared(rclient, link["token"], link["password"])
    assert response.status_code == 200 and response.json()["measurement_summaries"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [2, 200])
async def test_dense_paired_report_statistics_precede_drawing_cap(rclient, monkeypatch, cap):
    from app.services import report_share

    token, fid, member = await _ctx(rclient, "dense-summary@example.com")
    await accept_range(rclient, token, fid, member, "blood_pressure", "mmHg", **GENERAL_BP)
    rows = [
        {
            "member_id": member,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": 90 + i % 80,
            "value2": 55 + i % 40,
            "measured_at": (AS_OF - dt.timedelta(minutes=401 - i)).isoformat(),
        }
        for i in range(401)
    ]
    response = await rclient.post(
        f"/families/{fid}/measurements/batch",
        headers=_auth(token),
        json={"source": "device", "measurements": rows},
    )
    assert response.status_code == 201, response.text
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    downsample = report_share._downsample_per_series
    monkeypatch.setattr(
        report_share, "_downsample_per_series", lambda rows, _: downsample(rows, cap)
    )
    response = await report(rclient, token, fid, member)
    assert response.status_code == 200, response.text
    s = response.json()["measurement_summaries"][0]
    # A paired series keeps the extremes of both values, so its smallest thinned form is 6 points.
    assert len(response.json()["measurements"]) <= max(6, cap) < s["n"] == 401
    for component, field in [(s, "value"), (s["value2"], "value2")]:
        values = [r[field] for r in rows]
        assert component["mean"] == pytest.approx(statistics.fmean(values))
        assert component["sd_population"] == pytest.approx(statistics.pstdev(values))
    assert s["latest"]["value"] == rows[-1]["value"] and s["latest"]["value2"] == rows[-1]["value2"]
    assert s["counts"]["denominator"] == s["value2"]["counts"]["denominator"] == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["app", "egress", "archive", "share"])
@pytest.mark.parametrize("sparse", [False, True])
async def test_secondary_tiles_keep_their_own_denominator_and_latest(
    rclient, monkeypatch, surface, sparse
):
    token, fid, member = await _ctx(rclient, f"secondary-{uuid.uuid4().hex}@example.com")
    await accept_range(rclient, token, fid, member, "blood_pressure", "mmHg", **GENERAL_BP)
    pairs = [
        (130, 70),
        (110, 70),
        (85, 55),
        (118, None if sparse else 95),
        (110, None if sparse else 75),
        (110, None),
    ]
    for i, (v, v2) in enumerate(pairs):
        await add_reading(
            rclient,
            token,
            fid,
            member,
            "blood_pressure",
            v,
            AS_OF - dt.timedelta(minutes=6 - i),
            value2=v2,
            unit="mmHg",
        )
    tiles = [
        stat_tile("paired", "blood_pressure", "in_range_pct"),
        stat_tile("primary", "blood_pressure", "count"),
        stat_tile("paired-mean", "blood_pressure", "mean"),
    ]
    for stat in ("in_range_pct", "count", "latest"):
        tiles.append(
            stat_tile(
                stat,
                "blood_pressure",
                stat,
                ref={"domain": "measurement", "key": "blood_pressure", "field": "value2"},
            )
        )
    results = await resolve_surface(rclient, token, fid, member, tiles, surface, monkeypatch)
    assert results["primary"]["stat"]["value"] == 6
    assert results["count"]["stat"]["value"] == (3 if sparse else 5)
    assert results["latest"]["reason"] == "missing_pair" and results["latest"]["stat"] is None
    s = results["in_range_pct"]["measurement_summary"]
    if sparse:
        assert results["paired-mean"]["stat"]["in_range"] is None
        assert not any(v["basis"] == "window_mean" for v in s["verdicts"])
        assert results["in_range_pct"]["status"] == "insufficient"
        assert results["in_range_pct"]["reason"] == "not_enough_readings"
        assert s["value2"]["percentages"] is None and s["value2"]["trend"] is None
    else:
        assert results["paired-mean"]["stat"]["in_range"] == "normal"
        assert any(v["basis"] == "window_mean" for v in s["verdicts"])
        assert results["in_range_pct"]["stat"]["value"] == 60
        assert results["paired"]["stat"]["value"] == 40
        assert s["value2"]["trend"]["delta"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["app", "egress", "archive", "share"])
async def test_cumulative_stat_tiles_use_account_day_distribution(rclient, monkeypatch, surface):
    token, fid, member = await _ctx(rclient, f"daily-{uuid.uuid4().hex}@example.com")
    groups = [(4, [2, 3]), (5, [10]), (6, [20]), (7, [30]), (11, [1, 2, 3, 4, 5])]
    for day, values in groups:
        for i, value in enumerate(values):
            for custom in ("Water intake", "Mood"):
                await add_reading(
                    rclient,
                    token,
                    fid,
                    member,
                    "other",
                    value,
                    dt.datetime(2026, 10, day, 18, 30 + i, tzinfo=dt.UTC),
                    unit="L",
                    custom=custom,
                )
    tiles = [
        stat_tile(stat, "other:Water intake", stat)
        for stat in ("count", "mean", "latest", "min", "max")
    ]
    tiles.append(stat_tile("mood", "other:Mood", "mean"))
    results = await resolve_surface(rclient, token, fid, member, tiles, surface, monkeypatch)
    for stat, want in [("count", 5), ("mean", 16), ("latest", 15), ("min", 5), ("max", 30)]:
        assert results[stat]["stat"]["value"] == want
    s = results["mean"]["measurement_summary"]
    assert s["n"] == 10 and s["daily_totals"]["mean"] == 16
    assert sum(h["count"] for h in s["daily_totals"]["histogram"]) == 5
    assert next(d for d in s["daily_totals"]["by_weekday"] if d["weekday"] == 0)["mean"] == 10
    assert results["mood"]["stat"]["value"] == 8
    assert results["mood"]["measurement_summary"]["daily_totals"] is None


@pytest.mark.asyncio
async def test_unreadable_personal_edge_refuses_dependent_http_report_and_hub_outputs(
    rclient, monkeypatch
):
    from app.services import report_share

    token, fid, member = await _ctx(rclient, "unreadable-target@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    async with db.SessionLocal() as session:
        session.add(
            MetricRange(
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                unit="cups",
                low=4,
            )
        )
        await session.commit()
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    api = (await summary(rclient, token, fid, member)).json()[0]
    printed = (await report(rclient, token, fid, member)).json()["measurement_summaries"][0]
    hub = await hub_data(
        rclient,
        token,
        fid,
        member,
        [stat_tile("share", "blood_glucose", "in_range_pct")],
        window=WINDOW,
    )
    assert hub["share"]["status"] == "unavailable" and hub["share"]["reason"] == "no_reference_band"
    for s in [api, printed, hub["share"]["measurement_summary"]]:
        assert (
            s["resolved_range"]["high"] is None  # no other edge is borrowed
            and s["resolved_range"]["states"]["low"] == "unavailable"
        )
        assert s["counts"] is None and s["percentages"] is None and s["bands"] == []
        assert any(x["reason"] == "reference_unavailable" for x in s["suppressed"])
        assert not s["verdicts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [4, 5, 6])
async def test_hub_budget_charges_conditions_before_decrypt_and_memoises_complete_summary(
    rclient, monkeypatch, budget
):
    from app.services import measurement, measurement_summary
    from app.services.hubs import resolve

    token, fid, member = await _ctx(rclient, f"hub-budget-{uuid.uuid4().hex}@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await seed_policy_condition(rclient, token, fid, member, code_system="icd10", code="E10")
    monkeypatch.setattr(get_settings(), "hub_decrypt_budget", budget)
    opened, values, conditions = [], [], []
    original_open = resolve.open_family_cipher
    original_value, original_details = (
        measurement.decrypt_measurement,
        measurement_summary.decrypt_details,
    )

    @asynccontextmanager
    async def spy_open(*a, **kw):
        opened.append(1)
        async with original_open(*a, **kw) as cipher:
            yield cipher

    def spy_value(*a, **kw):
        values.append(1)
        assert budget >= 5
        return original_value(*a, **kw)

    def spy_details(*a, **kw):
        conditions.append(1)
        assert budget >= 6
        return original_details(*a, **kw)

    def forbidden(*a, **kw):
        raise AssertionError("internal consumer opened a second boundary")

    monkeypatch.setattr(resolve, "open_family_cipher", spy_open)
    monkeypatch.setattr(measurement_summary, "open_family_cipher", forbidden)
    monkeypatch.setattr(measurement, "decrypt_measurement", spy_value)
    monkeypatch.setattr(measurement_summary, "decrypt_details", spy_details)
    tiles = [{"id": "g", "kind": "glucose"}, stat_tile("m", "blood_glucose", "mean")]
    results = await hub_data(rclient, token, fid, member, tiles, window=WINDOW, tz="Europe/London")
    assert opened == [1]
    for tile in results.values():
        if budget < 6:
            assert (tile["status"], tile["reason"]) == ("unavailable", "too_much_data")
            assert (
                tile["stat"] is None
                and tile["glucose_summary"] is None
                and tile["measurement_summary"] is None
            )
        else:
            assert tile["status"] == "ok"
    assert len(values) == (0 if budget == 4 else 5)
    assert len(conditions) == (1 if budget == 6 else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["app", "egress", "archive", "share"])
async def test_private_and_foreign_conditions_cannot_influence_hub_targets(
    rclient, monkeypatch, surface
):
    token, fid, member = await _ctx(rclient, f"hub-policy-{uuid.uuid4().hex}@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await seed_policy_condition(
        rclient, token, fid, member, private=True, code_system="icd10", code="E10"
    )
    person = await rclient.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Other"}
    )
    assert person.status_code == 201, person.text
    await seed_policy_condition(
        rclient, token, fid, person.json()["id"], code_system="icd10", code="E10"
    )
    other, foreign, who = await _ctx(rclient, f"hub-foreign-{uuid.uuid4().hex}@example.com")
    await seed_policy_condition(rclient, other, foreign, who, code_system="icd10", code="E10")
    results = await resolve_surface(
        rclient,
        token,
        fid,
        member,
        [{"id": "g", "kind": "glucose"}, stat_tile("m", "blood_glucose", "in_range_pct")],
        surface,
        monkeypatch,
    )
    s = results["g"]["glucose_summary"]
    # Nothing accepted: nothing is applied, whatever the conditions say ...
    assert s["resolved_range"]["label"] == "No reference" and s["percentages"] is None
    assert (results["m"]["status"], results["m"]["reason"]) == ("unavailable", "no_reference_band")
    # ... and neither a private nor a foreign condition may even shape the SUGGESTION: it is the
    # general reference (owner's app surface only), never the condition-based 3.9-10.
    if surface == "app":
        assert s["suggested_range"]["label"] == "General reference"
        assert s["suggested_range"]["high"] == 7.8
    else:
        assert s["suggested_range"] is None


@pytest.mark.asyncio
async def test_chart_policy_does_not_require_complete_summary_loading(rclient, monkeypatch):
    from app.services.hubs import series

    token, fid, member = await _ctx(rclient, "chart-policy@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await seed_policy_condition(rclient, token, fid, member, code_system="icd10", code="E10")
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=10.0)

    def forbidden(*args, **kwargs):
        raise AssertionError("chart must not fetch a complete summary")

    monkeypatch.setattr(series, "summarise_with_cipher", forbidden)
    tiles = [
        {"id": "chart", "kind": "chart", "ref": {"domain": "measurement", "key": "blood_glucose"}}
    ]
    result = (await hub_data(rclient, token, fid, member, tiles, window=WINDOW))["chart"]
    assert result["status"] == "ok"
    assert result["series"]["band"]["high"] == 10


@pytest.mark.asyncio
async def test_one_personal_edge_with_every_reading_outside_it_has_no_share_over_http_and_hub(
    rclient,
):
    """Through the API and the hub: a high-only glucose range with ALL readings above it,
    and a systolic-only BP range with all systolic readings above it, produce no counts, no
    percentages, no range_share verdict, and the hub's in_range_pct says no_reference_band."""
    token, fid, member = await _ctx(rclient, f"one-edge-{uuid.uuid4().hex}@example.com")
    for i, v in enumerate([9.0, 9.5, 10.0, 10.5, 11.0, 12.0]):
        await add_reading(
            rclient, token, fid, member, "blood_glucose", v, AS_OF - dt.timedelta(hours=1 + i)
        )
    for i, (sys, dia) in enumerate(
        [(150, 85), (155, 90), (160, 70), (165, 75), (170, 80), (175, 95)]
    ):
        await add_reading(
            rclient,
            token,
            fid,
            member,
            "blood_pressure",
            sys,
            AS_OF - dt.timedelta(hours=1 + i),
            value2=dia,
        )
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", high=7.8)
    await accept_range(rclient, token, fid, member, "blood_pressure", "mmHg", high=140)

    for metric in ("blood_glucose", "blood_pressure"):
        response = await summary(rclient, token, fid, member, metric_type=metric)
        assert response.status_code == 200, response.text
        s = response.json()[0]
        assert s["n"] == 6, metric
        assert s["counts"] is None and s["percentages"] is None, metric
        assert s["primary_counts"] is None and s["primary_percentages"] is None, metric
        assert not any(v["code"] == "range_share" for v in s["verdicts"]), metric
        assert any(
            x["feature"] == "range_shares" and x["reason"] == "no_reference"
            for x in s["suppressed"]
        ), metric
    tiles = [
        stat_tile("glucose_share", "blood_glucose", "in_range_pct"),
        stat_tile("bp_share", "blood_pressure", "in_range_pct"),
    ]
    hub = await hub_data(rclient, token, fid, member, tiles, window=WINDOW)
    for tile_id in ("glucose_share", "bp_share"):
        assert (hub[tile_id]["status"], hub[tile_id]["reason"]) == (
            "unavailable",
            "no_reference_band",
        ), tile_id
        assert hub[tile_id].get("value") is None


@pytest.mark.asyncio
async def test_compare_propagates_unavailable_reference_instead_of_a_successful_empty_row(rclient):
    token, fid, member = await _ctx(rclient, "compare-unavailable-target@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    async with db.SessionLocal() as session:
        session.add(
            MetricRange(
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                unit="cups",
                low=4,
            )
        )
        await session.commit()
    tile = {
        "id": "comparison",
        "kind": "compare",
        "stat": "in_range_pct",
        "mode": "custom",
        "a": WINDOW,
        "b": WINDOW,
        "refs": [{"domain": "measurement", "key": "blood_glucose"}],
    }
    result = (await hub_data(rclient, token, fid, member, [tile], window=WINDOW))["comparison"]
    assert (result["status"], result["reason"]) == ("unavailable", "no_reference_band")
    assert result["compare"] is None


@pytest.mark.asyncio
async def test_stat_comparison_keeps_current_summary_when_prior_share_is_sparse(rclient):
    token, fid, member = await _ctx(rclient, "compare-prior-sparse@example.com")
    await seed_clinical_readings(rclient, token, fid, member)
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    await add_reading(
        rclient,
        token,
        fid,
        member,
        "blood_glucose",
        5,
        dt.datetime(2026, 9, 25, 8, tzinfo=dt.UTC),
        unit="mmol/L",
    )
    tile = stat_tile("comparison", "blood_glucose", "in_range_pct", compare="previous_period")
    result = (await hub_data(rclient, token, fid, member, [tile], window=WINDOW))["comparison"]
    assert (result["status"], result["reason"]) == ("insufficient", "not_enough_readings")
    assert result["measurement_summary"]["n"] == 5
    assert result["stat"]["previous_n"] == 1 and result["stat"]["delta"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_pairs", [0, 3])
async def test_stat_comparison_counts_sparse_bp_pairs_before_sufficiency(rclient, prior_pairs):
    token, fid, member = await _ctx(
        rclient, f"compare-prior-bp-pairs-{uuid.uuid4().hex}@example.com"
    )
    await accept_range(rclient, token, fid, member, "blood_pressure", "mmHg", **GENERAL_BP)
    for period, day in (("current", 10), ("prior", 1)):
        for i in range(6):
            await add_reading(
                rclient,
                token,
                fid,
                member,
                "blood_pressure",
                110,
                dt.datetime(2026, 10, day, 8 + i, tzinfo=dt.UTC),
                value2=70 if period == "current" or i < prior_pairs else None,
                unit="mmHg",
            )
    tile = stat_tile("comparison", "blood_pressure", "in_range_pct", compare="previous_period")
    result = (await hub_data(rclient, token, fid, member, [tile], window=WINDOW))["comparison"]
    assert (result["status"], result["reason"]) == ("insufficient", "not_enough_readings")
    assert result["measurement_summary"]["counts"]["denominator"] == 6
    assert result["stat"]["n"] == 6
    assert result["stat"]["previous_n"] == prior_pairs
    assert result["detail"]["have"] == prior_pairs and result["detail"]["need"] == 5
    assert result["stat"]["previous"] is None and result["stat"]["delta"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["app", "egress", "archive", "share"])
async def test_glucose_projection_preserves_resolved_policy_and_memo(rclient, monkeypatch, surface):
    token, fid, member = await _ctx(rclient, f"glucose-projection-{surface}@example.com")
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=7.8)
    for i in range(5):
        await add_reading(
            rclient,
            token,
            fid,
            member,
            "blood_glucose",
            9,
            dt.datetime(2026, 10, 10, 8, i * 5, tzinfo=dt.UTC),
            unit="mmol/L",
        )
    tiles = [{"id": "g", "kind": "glucose"}, stat_tile("s", "blood_glucose", "in_range_pct")]
    result = await resolve_surface(rclient, token, fid, member, tiles, surface, monkeypatch)
    glucose = result["g"]["glucose_summary"]
    stat = result["s"]["measurement_summary"]
    # The person's own 3.9–7.8 is deliberately distinct from consensus (3.9–10).
    assert glucose["resolved_range"]["high"] == 7.8
    assert glucose["percentages"]["within"] == result["s"]["stat"]["value"] == 0
    assert glucose["bands"] == glucose["consensus_distributions"]["mmol/L"]["bands"]
    assert [band["count"] for band in glucose["bands"]] == [0, 0, 5, 0, 0]
    assert [band["key"] for band in stat["bands"]] == ["below", "within", "above"]
    assert {k: v for k, v in glucose.items() if k != "bands"} == {
        k: v for k, v in stat.items() if k != "bands"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,values",
    [
        ("out", [15] * 5),
        ("in", [5] * 5),
        ("mixed", [5, 5, 15, 15, 5]),
        ("empty", []),
        ("sparse", [15] * 3),
    ],
)
async def test_glucose_egress_renderer_responses(rclient, monkeypatch, case, values):
    """Real responses consumed by web/integration/hubGlucose.test.tsx, never mock bands."""
    from app.services import report_share

    token, fid, member = await _ctx(rclient, f"glucose-render-{case}@example.com")
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    # Make primary and consensus targets coincide, so both server shares are an oracle.
    await seed_policy_condition(rclient, token, fid, member, code_system="icd10", code="E10")
    await accept_range(rclient, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    for i, value in enumerate(values):
        await add_reading(
            rclient,
            token,
            fid,
            member,
            "blood_glucose",
            value,
            dt.datetime(2026, 10, 10, 8, tzinfo=dt.UTC) + dt.timedelta(minutes=5 * i),
            unit="mmol/L",
        )
    await enable_flag("hub_builder")
    hub = await make_hub(
        rclient, token, fid, member, [{"id": "g", "kind": "glucose", "window": WINDOW}]
    )
    minted = await mint(rclient, token, fid, member, hub["id"], window_days=14)
    assert minted.status_code == 201, minted.text
    link = minted.json()
    response = await fetch_shared(rclient, link["token"], link["password"])
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    shared = response.json()["hub"]
    preview = await rclient.get(
        f"/families/{fid}/hubs/{hub['id']}/share-preview", headers=_auth(token)
    )
    assert preview.status_code == 200, preview.text
    printed = await rclient.post(
        f"/families/{fid}/members/{member}/hub-data",
        headers=_auth(token),
        json={"hub_id": hub["id"], "egress": True, "window": WINDOW, "tz": "UTC"},
    )
    assert printed.status_code == 200, printed.text
    surfaces = {
        "share": shared,
        "print": {
            "title": hub["title"],
            "tiles": preview.json()["tiles"],
            "data": printed.json(),
            "unavailable": False,
        },
    }
    for surface in surfaces.values():
        result = surface["data"]["tiles"][0]
        summary_ = result["glucose_summary"]
        if len(values) >= 5:
            target = summary_["percentages"]["within"]
            assert summary_["consensus_distributions"]["mmol/L"]["percentages"][2] == pytest.approx(
                target
            )
            if case == "out":
                assert target == 0
            elif case == "in":
                assert target == 100
            else:
                assert 0 < target < 100
        elif values:
            assert summary_["percentages"] is None
        else:
            assert summary_ is None and result["status"] == "empty"
    # Only the integration runner requests an artifact, in its own temporary directory.
    if output := os.environ.get("DM_HUB_RENDER_RESPONSES"):
        Path(output, f"{case}.json").write_text(json.dumps(surfaces))
