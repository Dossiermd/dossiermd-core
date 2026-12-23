"""One source per day for steps, calories and other per-day totals (ADR-0076)."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import app.db as db
from app.export.viewer import daily_buckets
from app.models.integration import Integration
from app.schemas.hubs import SeriesRef
from app.security.principal import Principal
from app.services import triggers
from app.services.condition_pack_catalog import SRC_MEASUREMENT, ConditionPack, Feature
from app.services.connector_ingest import persist_pulled_samples
from app.services.day_total_sources import (
    CLOUD_LABELS,
    TYPED_SOURCES,
    counted_in_day_total,
)
from app.services.health_import import day_stamp
from app.services.hubs import analysis, glance
from app.services.hubs.context import DecryptBudget, ResolveContext
from app.services.hubs.series import counted_in_buckets, load_measurement
from app.services.hubs.windows import Win
from app.services.measurement_summary import _whole_days, summarise_with_cipher
from app.services.measurement_window import MeasurementWindow, measurement_report_window
from app.services.oauth_health import PROVIDER_LABELS, map_oura_activity
from app.services.report_share import _by_day_source, assemble_report
from tests.device_transport import open_family_cipher
from tests.hub_helpers import auth, ctx, hub_data
from tests.test_oauth_sync import _creator_user_id, _make_integration

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "day_total_sources_v1.json").read_text())
CASES = FIXTURE["cases"]


@dataclass
class Row:
    id: str
    at: str
    value: float
    source: str
    source_app: str | None


def _day(row: Row) -> str:
    return row.at[:10]


def test_the_cloud_labels_are_the_ones_connectors_write():
    assert sorted(PROVIDER_LABELS.values()) == FIXTURE["cloud_labels"] == sorted(CLOUD_LABELS)
    assert FIXTURE["typed_sources"] == sorted(TYPED_SOURCES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_shared_cases(case):
    rows = [Row(**r) for r in case["readings"]]
    counted = counted_in_day_total(rows, _day)
    assert [r.id for r in counted] == case["counted"]
    # The order readings arrive in never changes the choice.
    assert {r.id for r in counted_in_day_total(rows[::-1], _day)} == set(case["counted"])
    totals: dict[str, float] = defaultdict(float)
    for r in counted:
        totals[_day(r)] += r.value
    assert totals == case["totals"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_archive_day_buckets_follow_the_shared_cases(case):
    member = str(uuid.uuid4())
    rows = [
        {
            "id": r["id"],
            "member_id": member,
            "metric_type": "steps",
            "custom_metric": None,
            "unit": "steps",
            "measured_at": r["at"],
            "value": r["value"],
            "source": r["source"],
            "source_app": r["source_app"],
        }
        for r in case["readings"]
    ]
    buckets = daily_buckets(rows)
    assert {b["day"]: b["total"] for b in buckets} == case["totals"]
    # Every reading is still counted as recorded.
    assert sum(b["count"] for b in buckets) == len(rows)


def test_a_reading_total_of_another_metric_still_adds_every_source():
    rows = [
        {
            "member_id": "m",
            "metric_type": "heart_rate",
            "custom_metric": None,
            "unit": "bpm",
            "measured_at": "2026-10-08T12:00:00Z",
            "value": value,
            "source": source,
            "source_app": app,
        }
        for value, source, app in ((60, "health_app", None), (70, "device", "Oura"))
    ]
    assert daily_buckets(rows)[0]["total"] == 130


# --- the same day, read every way the server serves it ---------------------------------

NOW = dt.datetime.now(tz=dt.UTC)


async def _two_sources(client, email: str, noon: dt.datetime):
    """A phone total in two parts and an Oura day total, all for one day."""
    token, fid, me = await ctx(client, email)
    for at, value, source, app in (
        (noon - dt.timedelta(hours=3), 4000, "health_app", None),
        (noon, 5000, "health_app", None),
        (noon, 8000, "device", "Oura"),
    ):
        item = {
            "member_id": str(me),
            "metric_type": "steps",
            "value": value,
            "unit": "steps",
            "measured_at": at.isoformat(),
            "source_app": app,
        }
        r = await client.post(
            f"/families/{fid}/measurements/batch",
            json={"measurements": [item], "source": source},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    return token, fid, me


@pytest.mark.asyncio
@pytest.mark.parametrize("days_ago", [2, 120])
@pytest.mark.parametrize("tz", ["UTC", "Asia/Kathmandu"])
async def test_summary_chart_and_hub_tiles_show_one_total(client, days_ago, tz):
    noon = (NOW - dt.timedelta(days=days_ago)).replace(hour=12, minute=0, second=0, microsecond=0)
    token, fid, me = await _two_sources(client, f"one-{days_ago}-{tz[:3]}@example.com", noon)
    start, end = (noon - dt.timedelta(days=100)).date(), min(noon + dt.timedelta(days=1), NOW)
    params = {"member_id": str(me), "metric_type": "steps"}

    r = await client.get(
        f"/families/{fid}/measurements/summary",
        params={**params, "start": noon.date().isoformat(), "end": end.date().isoformat()},
        headers=auth(token),
    )
    [summary] = r.json()
    assert summary["n"] == 3  # every reading is kept and counted
    assert summary["daily_totals"]["total"] == 8000

    for grain, expected in (("day", [8000]), ("hour", [None, 8000])):
        r = await client.get(
            f"/families/{fid}/measurements/daily",
            params={
                **params,
                "start": noon.date().isoformat(),
                "end": noon.date().isoformat(),
                "grain": grain,
            },
            headers=auth(token),
        )
        rows = r.json()["days"]
        assert [d["total"] for d in rows] == expected
        assert sum(d["count"] for d in rows) == 3
        # The mean stays the mean of the bucket's readings.
        assert sum(d["mean"] * d["count"] for d in rows) == pytest.approx(17000)

    ref = {"domain": "measurement", "key": "steps"}
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [
            {"id": "s", "kind": "stat", "ref": ref, "stat": "max"},
            {"id": "c", "kind": "chart", "ref": ref},
        ],
        window={"start": start.isoformat(), "end": end.date().isoformat()},
        tz=tz,
    )
    assert out["s"]["stat"]["value"] == 8000, out["s"]
    assert sum(p["v"] for p in out["c"]["series"]["series"][0]["points"]) == 8000


@pytest.mark.asyncio
async def test_a_deleted_cloud_total_gives_the_day_back_to_the_phone(client):
    noon = (NOW - dt.timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0)
    token, fid, me = await _two_sources(client, "gives-back@example.com", noon)
    params = {"member_id": str(me), "metric_type": "steps"}
    rows = (
        await client.get(f"/families/{fid}/measurements", params=params, headers=auth(token))
    ).json()
    cloud = next(m for m in rows if m["source_app"] == "Oura")
    r = await client.delete(f"/families/{fid}/measurements/{cloud['id']}", headers=auth(token))
    assert r.status_code == 204, r.text
    r = await client.get(
        f"/families/{fid}/measurements/daily",
        params={
            **params,
            "start": noon.date().isoformat(),
            "end": noon.date().isoformat(),
            "grain": "hour",
        },
        headers=auth(token),
    )
    assert [d["total"] for d in r.json()["days"]] == [4000, 5000]


@pytest.mark.asyncio
async def test_part_of_a_day_still_uses_the_source_that_supplies_the_day(client):
    """A long chart asks for the hours before the first whole UTC day on their own."""
    utc_day = (NOW - dt.timedelta(days=40)).replace(hour=0, minute=0, second=0, microsecond=0)
    token, fid, me = await ctx(client, "tokyo-edge@example.com")
    for at, value, source, app in (
        (utc_day - dt.timedelta(hours=2), 1200, "health_app", None),  # 07:00 in Tokyo
        (utc_day + dt.timedelta(hours=12), 8000, "device", "Oura"),  # 21:00, the same day
    ):
        item = {
            "member_id": str(me),
            "metric_type": "steps",
            "value": value,
            "unit": "steps",
            "measured_at": at.isoformat(),
            "source_app": app,
        }
        r = await client.post(
            f"/families/{fid}/measurements/batch",
            json={"measurements": [item], "source": source},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    slices = [
        (utc_day - dt.timedelta(hours=9), utc_day, 0),
        (utc_day, utc_day + dt.timedelta(hours=15), 8000),
    ]
    for start, end, total in slices:
        r = await client.get(
            f"/families/{fid}/measurements/summary",
            params={
                "member_id": str(me),
                "metric_type": "steps",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "tz": "Asia/Tokyo",
            },
            headers=auth(token),
        )
        [summary] = r.json()
        assert summary["n"] == 1  # the reading outside the slice only chose the source
        assert summary["daily_totals"]["total"] == total
    # Hours that hold no reading of their own have no summary, whatever the rest of the day has.
    r = await client.get(
        f"/families/{fid}/measurements/summary",
        params={
            "member_id": str(me),
            "metric_type": "steps",
            "start": (utc_day + dt.timedelta(hours=1)).isoformat(),
            "end": (utc_day + dt.timedelta(hours=2)).isoformat(),
            "tz": "Asia/Tokyo",
        },
        headers=auth(token),
    )
    assert r.json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("two_sources", [False, True])
async def test_a_half_hour_zone_rereads_a_day_only_when_sources_mix(
    client, monkeypatch, two_sources
):
    """Local midnight in Kolkata falls inside the 18:00Z hour. Reading the whole day for each
    one would spend the page's reading budget on a dense series."""
    at = (NOW - dt.timedelta(days=5)).replace(hour=18, minute=10, second=0, microsecond=0)
    token, fid, me = await ctx(client, f"kolkata-{two_sources}@example.com")
    rows = [(at, 300, "health_app", None), (at + dt.timedelta(minutes=30), 500, "health_app", None)]
    if two_sources:
        rows.append((at, 200, "device", "Oura"))
    for when, value, source, app in rows:
        item = {
            "member_id": str(me),
            "metric_type": "steps",
            "value": value,
            "unit": "steps",
            "measured_at": when.isoformat(),
            "source_app": app,
        }
        r = await client.post(
            f"/families/{fid}/measurements/batch",
            json={"measurements": [item], "source": source},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    whole_days = []

    async def spy(*args):
        whole_days.append(args)
        return await counted_in_buckets(*args)

    monkeypatch.setattr(glance, "counted_in_buckets", spy)
    out = await hub_data(
        client,
        token,
        fid,
        me,
        [
            {
                "id": "s",
                "kind": "stat",
                "ref": {"domain": "measurement", "key": "steps"},
                "stat": "max",
            }
        ],
        window={"preset": "1y"},  # long enough to be read from the hour buckets
        tz="Asia/Kolkata",
    )
    assert out["s"]["stat"]["value"] == (200 if two_sources else 500), out["s"]
    assert len(whole_days) == two_sources


@pytest.mark.asyncio
async def test_the_doctor_report_draws_the_source_that_supplies_the_day(client):
    noon = (NOW - dt.timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0)
    token, fid, me = await _two_sources(client, "report-steps@example.com", noon)
    async with db.SessionLocal() as session:
        report = await assemble_report(
            session,
            family_id=fid,
            member_id=me,
            sections=["measurements"],
            principal=Principal.worker("test"),
            reason="day totals",
            window_days=30,
        )
    # Every reading is listed; the ones the chart must not add are marked.
    assert sorted((m.value, m.counted_in_day_total) for m in report.measurements) == [
        (4000, False),
        (5000, False),
        (8000, True),
    ]
    assert report.measurement_summaries[0].daily_totals.total == 8000


@pytest.mark.asyncio
async def test_trigger_analysis_reads_the_day_total(client, monkeypatch):
    noon = (NOW - dt.timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0)
    token, fid, me = await _two_sources(client, "trigger-steps@example.com", noon)
    # A phone-only day in two parts is their sum, not their mean.
    before = noon - dt.timedelta(days=1)
    r = await client.post(
        f"/families/{fid}/measurements/batch",
        json={
            "measurements": [
                {
                    "member_id": str(me),
                    "metric_type": "steps",
                    "value": value,
                    "unit": "steps",
                    "measured_at": at.isoformat(),
                }
                for value, at in ((4000, before - dt.timedelta(hours=3)), (5000, before))
            ],
            "source": "health_app",
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    steps = Feature("steps", "Steps", SRC_MEASUREMENT, "continuous", "high", metric="steps")
    monkeypatch.setattr(triggers, "analyze_pack", lambda pack, attacks, series, window: series)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="day totals"
        ) as cipher:
            series = await triggers.compute_triggers(
                session,
                fid,
                me,
                cipher,
                ConditionPack("test", "test", (), (), (steps,)),
                start=before.date(),
                end=noon.date(),
            )
    assert series["steps"] == {before.date(): 9000, noon.date(): 8000}


async def _post_steps(client, token, fid, me, rows):
    for at, value, source, app in rows:
        item = {
            "member_id": str(me),
            "metric_type": "steps",
            "value": value,
            "unit": "steps",
            "measured_at": at.isoformat(),
            "source_app": app,
        }
        r = await client.post(
            f"/families/{fid}/measurements/batch",
            json={"measurements": [item], "source": source},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_a_window_that_starts_partway_through_a_day_keeps_its_source(client):
    """The day's Oura total is before the window and its phone total inside it, so that day
    has no total here: not the phone's, and not a zero that would lower the average."""
    token, fid, me = await ctx(client, "cut-day@example.com")
    first = (NOW - dt.timedelta(days=9)).replace(hour=6, minute=0, second=0, microsecond=0)
    rows = []
    for n in range(7):
        rows.append((first + dt.timedelta(days=n), 8000, "device", "Oura"))
        rows.append((first + dt.timedelta(days=n, hours=6), 9000, "health_app", None))
    await _post_steps(client, token, fid, me, rows)
    window = {
        "start": (first + dt.timedelta(hours=3)).isoformat(),
        "end": (first + dt.timedelta(days=6, hours=9)).isoformat(),
    }

    params = {"member_id": str(me), **window, "tz": "UTC"}
    for extra in ({"metric_type": "steps"}, {}):  # one metric, or all of them at once
        r = await client.get(
            f"/families/{fid}/measurements/summary",
            params={**params, **extra},
            headers=auth(token),
        )
        [summary] = r.json()
        daily = summary["daily_totals"]
        assert summary["n"] == 13
        assert (daily["days_logged"], daily["total"]) == (6, 48000)
        assert (daily["min"], daily["mean"], daily["max"]) == (8000, 8000, 8000)

    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="day totals"
        ) as cipher:
            context = ResolveContext(
                session=session,
                family_id=fid,
                member_id=me,
                cipher=cipher,
                principal=Principal.worker("test"),
                tz=ZoneInfo("UTC"),
                now=NOW,
                mode="app",
                journal_readable=True,
                budget=DecryptBudget(10_000),
            )
            win = Win(*(dt.datetime.fromisoformat(v) for v in window.values()))
            ref = SeriesRef(domain="measurement", key="steps")
            chart = await load_measurement(context, ref, win)
            assert [r.value for r in chart.readings] == [8000] * 6
            days = await analysis.day_values(context, ref, win)
            assert set(days.values.values()) == {8000} and len(days.values) == 6
            # The phone's last total is newer, but the figure shown is Oura's.
            latest = await glance.compute_stat(context, ref, "latest", win)
            assert (latest.value, latest.latest_at) == (8000, first + dt.timedelta(days=6))
            for stat, value in (("min", 8000), ("mean", 8000), ("count", 6)):
                assert (await glance.compute_stat(context, ref, stat, win)).value == value


def test_whole_days_reach_past_the_day_the_clocks_go_back():
    # 1 November 2026 has 25 hours in New York.
    window = MeasurementWindow(
        dt.datetime(2026, 11, 1, 4, 10, tzinfo=dt.UTC),
        dt.datetime(2026, 11, 1, 4, 30, tzinfo=dt.UTC),
        "America/New_York",
        False,
    )
    whole = _whole_days(window)
    assert whole.start == dt.datetime(2026, 11, 1, 4, tzinfo=dt.UTC)
    assert whole.end_exclusive == dt.datetime(2026, 11, 2, 5, tzinfo=dt.UTC)
    assert _whole_days(whole) == whole  # whole days do not grow


@pytest.mark.asyncio
async def test_the_doctor_report_marks_a_cut_day_like_its_summary(client):
    """The report ends now; Oura's figure for today is stamped later in the day."""
    now = (NOW - dt.timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
    token, fid, me = await ctx(client, "report-cut@example.com")
    await _post_steps(
        client,
        token,
        fid,
        me,
        [
            (now - dt.timedelta(hours=1), 3000, "health_app", None),
            (now + dt.timedelta(hours=3), 8000, "device", "Oura"),
        ],
    )
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="day totals"
        ) as cipher:
            batch = await summarise_with_cipher(
                session,
                family_id=fid,
                member_id=me,
                metric_type=None,
                custom_metric=None,
                cipher=cipher,
                window=measurement_report_window(30, "UTC", now),
                generated_at=now,
            )
    counted, left_out = _by_day_source(batch.readings.items, batch.whole_days, ZoneInfo("UTC"))
    assert (len(counted), len(left_out)) == (0, 1)
    daily = batch.summaries[0].daily_totals
    assert (daily.days_logged, daily.total) == (0, 0)


# --- a figure for a whole day is stored inside that day ----------------------------------

FAR_ZONES = [
    "Pacific/Auckland",
    "Pacific/Chatham",
    "Pacific/Apia",
    "Pacific/Tongatapu",
    "Pacific/Fiji",
    "Europe/London",
    "America/Los_Angeles",
    "America/Adak",
    "Pacific/Honolulu",
]


@pytest.mark.parametrize("tz", FAR_ZONES)
def test_a_day_figure_falls_on_its_own_day_all_year(tz):
    """Every day of a year, so each zone's clock changes are in it."""
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(365)]
    assert [day_stamp(d).astimezone(ZoneInfo(tz)).date() for d in days] == days
    assert [day_stamp(d).date() for d in days] == days  # and in its own UTC chart bucket


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tz,moved_to,day",
    [
        ("Pacific/Auckland", "Europe/London", dt.date(2026, 10, 8)),
        ("Pacific/Auckland", "America/Los_Angeles", dt.date(2026, 9, 27)),  # clocks go forward
        ("Pacific/Auckland", "Pacific/Honolulu", dt.date(2026, 4, 5)),  # clocks go back
        ("Pacific/Honolulu", "Pacific/Auckland", dt.date(2026, 10, 8)),
        ("America/Los_Angeles", "Pacific/Auckland", dt.date(2026, 11, 1)),  # clocks go back
    ],
)
async def test_a_synced_total_and_the_phones_next_day_stay_apart(
    client, monkeypatch, tz, moved_to, day
):
    token, fid, me = await ctx(client, f"far-{tz[-5:]}-{day}@example.com".lower())
    next_day = day + dt.timedelta(days=1)

    async def set_zone(zone):
        r = await client.patch("/me", json={"timezone": zone}, headers=auth(token))
        assert r.status_code == 200, r.text

    async def sync():
        """What Oura answers for the day, stored by the real connector path."""
        async with db.SessionLocal() as session:
            integration = await session.get(Integration, integration_id)
            counts = await persist_pulled_samples(
                session,
                integration=integration,
                principal=Principal.worker("test"),
                provider="oura",
                samples=map_oura_activity({"data": [{"day": day.isoformat(), "steps": 8000}]}),
            )
            await session.commit()
            return counts.created, counts.unchanged

    monkeypatch.setattr("app.services.oauth_health.is_enabled", lambda provider: True)
    await set_zone(tz)
    integration_id = await _make_integration(
        str(fid),
        str(me),
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(str(fid)),
    )
    assert await sync() == (1, 0)
    # The phone stamps its total at midday where the person is.
    r = await client.post(
        f"/families/{fid}/measurements/batch",
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": str(me),
                    "metric_type": "steps",
                    "value": 9000,
                    "unit": "steps",
                    "measured_at": dt.datetime.combine(next_day, dt.time(12), ZoneInfo(tz))
                    .astimezone(dt.UTC)
                    .isoformat(),
                }
            ],
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text

    params = {"member_id": str(me), "metric_type": "steps"}
    for shown, total in ((day, 8000), (next_day, 9000)):
        window = {"start": shown.isoformat(), "end": shown.isoformat()}
        r = await client.get(
            f"/families/{fid}/measurements/summary",
            params={**params, **window, "tz": tz},
            headers=auth(token),
        )
        [summary] = r.json()
        assert (summary["n"], summary["daily_totals"]["total"]) == (1, total), shown
        ref = {"domain": "measurement", "key": "steps"}
        out = await hub_data(
            client,
            token,
            fid,
            me,
            [
                {"id": "s", "kind": "stat", "ref": ref, "stat": "max"},
                {"id": "c", "kind": "chart", "ref": ref},
            ],
            window=window,
            tz=tz,
        )
        assert out["s"]["stat"]["value"] == total, (shown, out["s"])
        [point] = out["c"]["series"]["series"][0]["points"]
        assert point["v"] == total, shown

    await set_zone(moved_to)
    assert await sync() == (0, 1)
    rows = await client.get(
        f"/families/{fid}/measurements",
        params={**params, "start": day.isoformat()},
        headers=auth(token),
    )
    assert sorted(m["value"] for m in rows.json()) == [8000, 9000]
