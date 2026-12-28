"""Day-domain series loaders and the hub-series catalog."""

from __future__ import annotations

import datetime
import json
import uuid
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import app.db as db
from app.models.assessment import Assessment
from app.models.exercise import WorkoutSession
from app.models.family import Role
from app.schemas.hubs import HubWindow, SeriesRef
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.hubs.context import ResolveContext, TileError
from app.services.hubs.series import (
    DAY_LOADERS,
    Bucket,
    MeasurementSeries,
    Reading,
    decimate,
    load_points,
    series_payload,
    timed_efficiency,
)
from app.services.hubs.windows import Win, resolve_window
from tests.hub_helpers import (
    add_login,
    add_reading,
    add_supplement,
    auth,
    ctx,
    enable_flag,
    hub_data,
    resolve_ctx,
)
from tests.test_hub_share import make_hub

TODAY = datetime.datetime.now(tz=datetime.UTC).date()


def day(n: int) -> datetime.date:
    return TODAY - datetime.timedelta(days=n)


def win14(c):
    return resolve_window(HubWindow(preset="14d"), c.tz, c.now)


@pytest.mark.asyncio
async def test_supplement_intakes_are_daily_counts_zero_filled(client):
    token, fid, me = await ctx(client, "ser-supp@example.com")
    sid = await add_supplement(client, token, fid, me, "Vitamin D")
    for d in (1, 1, 3):
        r = await client.post(
            f"/families/{fid}/supplements/{sid}/log",
            json={"taken_on": day(d).isoformat()},
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    async with resolve_ctx(fid, me) as c:
        ds = await DAY_LOADERS["supplement"](
            c, SeriesRef(domain="supplement", key=str(sid)), win14(c)
        )
    assert ds.cumulative is True and ds.label == "Vitamin D"
    assert ds.values[day(1)] == 2 and ds.values[day(3)] == 1 and ds.values[day(2)] == 0


@pytest.mark.asyncio
async def test_private_supplement_is_forbidden_in_egress(client):
    token, fid, me = await ctx(client, "ser-private@example.com")
    sid = await add_supplement(client, token, fid, me, "Pill", private=True)
    async with resolve_ctx(fid, me, mode="egress") as c:
        with pytest.raises(TileError) as e:
            await DAY_LOADERS["supplement"](
                c, SeriesRef(domain="supplement", key=str(sid)), win14(c)
            )
    assert (e.value.status, e.value.reason) == ("forbidden", "private_item")


@pytest.mark.asyncio
async def test_doses_sum_amounts_or_count(client):
    token, fid, me = await ctx(client, "ser-dose@example.com")
    for d, amount in ((1, 4.0), (1, 6.0), (2, 8.0)):
        at = datetime.datetime.combine(day(d), datetime.time(9), tzinfo=datetime.UTC)
        r = await client.post(
            f"/families/{fid}/doses",
            json={
                "member_id": str(me),
                "name": "Novorapid",
                "amount": amount,
                "unit": "U",
                "kind": "insulin",
                "taken_at": at.isoformat(),
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    async with resolve_ctx(fid, me) as c:
        amount = await DAY_LOADERS["dose"](
            c, SeriesRef(domain="dose", key="insulin", field="amount"), win14(c)
        )
        count = await DAY_LOADERS["dose"](
            c, SeriesRef(domain="dose", key="insulin", field="count"), win14(c)
        )
    assert amount.values == {day(1): 10.0, day(2): 8.0} and amount.unit == "U"
    assert count.values == {day(1): 2.0, day(2): 1.0}


@pytest.mark.asyncio
async def test_sleep_fields_and_efficiency(client):
    token, fid, me = await ctx(client, "ser-sleep@example.com")
    start = datetime.datetime.combine(
        day(1), datetime.time(0), tzinfo=datetime.UTC
    ) - datetime.timedelta(hours=1)
    r = await client.post(
        f"/families/{fid}/sleep-entries",
        json={
            "member_id": str(me),
            "night_of": day(1).isoformat(),
            "sleep_start": start.isoformat(),
            "sleep_end": (start + datetime.timedelta(hours=8)).isoformat(),
            "duration_min": 432,
            "quality": 4,
        },
        headers=auth(token),
    )
    assert r.status_code == 201, r.text
    async with resolve_ctx(fid, me) as c:
        dur = await DAY_LOADERS["sleep"](
            c, SeriesRef(domain="sleep", key="night", field="duration"), win14(c)
        )
        eff = await DAY_LOADERS["sleep"](
            c, SeriesRef(domain="sleep", key="night", field="efficiency"), win14(c)
        )
    assert dur.values == {day(1): 432}
    assert eff.values == {}  # A patient-reported total is not measured efficiency.
    assert timed_efficiency({"duration_min": 400}) is None


@pytest.mark.asyncio
async def test_mood_needs_journal_access(client):
    token, fid, me = await ctx(client, "ser-mood@example.com")
    r = await client.put(
        f"/families/{fid}/journal-entries",
        json={
            "member_id": str(me),
            "entry_date": day(2).isoformat(),
            "text": "private words",
            "mood": 4,
            "tags": ["work"],
        },
        headers=auth(token),
    )
    assert r.status_code == 200, r.text
    ref = SeriesRef(domain="mood", key="journal")
    async with resolve_ctx(fid, me) as c:
        assert (await DAY_LOADERS["mood"](c, ref, win14(c))).values == {day(2): 4.0}
    async with resolve_ctx(fid, me, journal=False) as c:
        with pytest.raises(TileError) as e:
            await DAY_LOADERS["mood"](c, ref, win14(c))
    assert e.value.reason == "journal_private"


@pytest.mark.asyncio
async def test_nutrition_episode_checkin_assessment_exercise(client):
    token, fid, me = await ctx(client, "ser-mix@example.com")
    h = auth(token)
    for n, carbs in ((1, 40), (1, 25)):
        r = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": str(me),
                "logged_on": day(n).isoformat(),
                "meal": "lunch",
                "name": "Rice",
                "quantity": 1,
                "serving_unit": "bowl",
                "nutrients": {"carbs_g": carbs},
            },
            headers=h,
        )
        assert r.status_code == 201, r.text
    at = datetime.datetime.combine(day(3), datetime.time(10), tzinfo=datetime.UTC)
    r = await client.post(
        f"/families/{fid}/episodes",
        json={"member_id": str(me), "started_at": at.isoformat(), "kind": "migraine"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/families/{fid}/daily-checkins",
        json={
            "member_id": str(me),
            "logged_on": day(2).isoformat(),
            "stress": 3,
            "toggles": {"alcohol": True},
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            a = Assessment(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                questionnaire_key="phq9",
                taken_on=day(4),
                payload_ciphertext=b"",
            )
            a.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"score": 7}), context=a.aad_context("payload_ciphertext")
            )
            w = WorkoutSession(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                performed_on=day(5),
                activity_type="run",
                status="completed",
                payload_ciphertext=b"",
            )
            w.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"duration_min": 30}), context=w.aad_context("payload_ciphertext")
            )
            s.add_all([a, w])
            await s.commit()
    async with resolve_ctx(fid, me) as c:
        w = win14(c)
        carbs = await DAY_LOADERS["nutrition"](c, SeriesRef(domain="nutrition", key="carbs_g"), w)
        ep = await DAY_LOADERS["episode"](c, SeriesRef(domain="episode", key="migraine"), w)
        stress = await DAY_LOADERS["checkin"](c, SeriesRef(domain="checkin", key="stress"), w)
        alcohol = await DAY_LOADERS["checkin"](c, SeriesRef(domain="checkin", key="alcohol"), w)
        phq = await DAY_LOADERS["assessment"](c, SeriesRef(domain="assessment", key="phq9"), w)
        mins = await DAY_LOADERS["exercise"](
            c, SeriesRef(domain="exercise", key="activity", field="active_minutes"), w
        )
        pts = await load_points(c, SeriesRef(domain="nutrition", key="carbs_g"), w)
    assert carbs.values == {day(1): 65.0} and carbs.unit == "g"
    assert ep.values[day(3)] == 1 and ep.values[day(4)] == 0  # zero-filled
    assert stress.values == {day(2): 3.0} and alcohol.values == {day(2): 1.0}
    assert phq.values == {day(4): 7.0}
    assert mins.values == {day(5): 30.0}
    assert [v for _, v in pts.points] == [65.0]


@pytest.mark.asyncio
async def test_exercise_prefers_strava_moving_duration_and_rounds_like_clients(client):
    _, fid, me = await ctx(client, "ser-moving@example.com")
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="seed") as cipher:
            started = datetime.datetime.combine(day(1), datetime.time(10), tzinfo=datetime.UTC)
            row = WorkoutSession(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                performed_on=day(1),
                source="strava",
                started_at=started,
                ended_at=started + datetime.timedelta(minutes=90),
            )
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"duration_min": 30.5}), context=row.aad_context("payload_ciphertext")
            )
            s.add(row)
            await s.commit()
    async with resolve_ctx(fid, me) as c:
        ds = await DAY_LOADERS["exercise"](
            c, SeriesRef(domain="exercise", key="activity", field="active_minutes"), win14(c)
        )
    assert ds.values == {day(1): 31.0}


@pytest.mark.asyncio
async def test_hub_series_lists_what_the_person_has(client):
    token, fid, me = await ctx(client, "cat-owner@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    await add_reading(
        client, token, fid, me, "weight", 80, now - datetime.timedelta(days=3), unit="kg"
    )
    await add_reading(
        client, token, fid, me, "weight", 81, now - datetime.timedelta(days=1), unit="kg"
    )
    await add_reading(client, token, fid, me, "blood_pressure", 120, now, value2=80, unit="mmHg")
    await add_reading(client, token, fid, me, "other", 3, now, custom="energy")
    sid = await add_supplement(client, token, fid, me, "Vitamin D")
    r = await client.put(
        f"/families/{fid}/journal-entries",
        json={"member_id": str(me), "entry_date": day(1).isoformat(), "mood": 4},
        headers=auth(token),
    )
    assert r.status_code == 200
    got = (await client.get(f"/families/{fid}/members/{me}/hub-series", headers=auth(token))).json()
    refs = {(s["ref"]["domain"], s["ref"]["key"], s["ref"]["field"]): s for s in got}
    weight = refs[("measurement", "weight", "value")]
    assert (weight["count"], weight["native_grain"], weight["cumulative"], weight["unit"]) == (
        2,
        "reading",
        False,
        "kg",
    )
    assert ("measurement", "blood_pressure", "value2") in refs
    assert ("measurement", "other:energy", "value") in refs
    assert refs[("supplement", str(sid), "intakes")]["label"] == "Vitamin D"
    assert refs[("mood", "journal", "mood")]["native_grain"] == "day"

    member = await add_login(client, fid, "cat-member@example.com", Role.member)
    theirs = (
        await client.get(f"/families/{fid}/members/{me}/hub-series", headers=auth(member))
    ).json()
    assert not any(s["ref"]["domain"] == "mood" for s in theirs)  # journal is private to its author


@pytest.mark.asyncio
async def test_labs_and_questionnaires_are_found_by_name(client):
    """Their names are stored as a blind index: the lists still name them, and a tile that asks
    for one by name still finds its results."""
    token, fid, me = await ctx(client, "cat-names@example.com")
    await enable_flag("hub_builder")
    base = f"/families/{fid}"
    panel = {
        "member_id": str(me),
        "panel_type": "custom",
        "panel_name": "Bloods",
        "collected_on": day(2).isoformat(),
        "results": [
            {"analyte": "hba1c", "value": 5.4, "unit": "%"},
            {"analyte": "clinic_marker", "value": 12, "unit": "U/L"},
        ],
    }
    assessment = {
        "member_id": str(me),
        "questionnaire_key": "mrc",
        "taken_on": day(1).isoformat(),
        "answers": {"q1": 2},
    }
    for path, body in (("lab-panels", panel), ("assessments", assessment)):
        made = await client.post(f"{base}/{path}", json=body, headers=auth(token))
        assert made.status_code == 201, made.text

    got = (await client.get(f"{base}/members/{me}/hub-series", headers=auth(token))).json()
    named = {(s["ref"]["domain"], s["ref"]["key"]): s["count"] for s in got}
    assert named == {("lab", "hba1c"): 1, ("lab", "clinic_marker"): 1, ("assessment", "mrc"): 1}

    tiles = [
        {"id": "known", "kind": "lab_trend", "analyte": "hba1c"},
        {"id": "own", "kind": "lab_trend", "analyte": "clinic_marker"},
        {"id": "never", "kind": "lab_trend", "analyte": "not_recorded"},
        {"id": "score", "kind": "stat", "ref": {"domain": "assessment", "key": "mrc"}},
    ]
    out = await hub_data(client, token, fid, me, tiles)
    assert [p["v"] for p in out["known"]["series"]["series"][0]["points"]] == [5.4]
    assert [p["v"] for p in out["own"]["series"]["series"][0]["points"]] == [12]
    assert out["never"]["reason"] == "reference_missing"
    assert out["score"]["status"] == "ok"

    saved = await make_hub(client, token, fid, me, tiles[:2])
    assert [t["analyte"] for t in saved["tiles"]] == ["hba1c", "clinic_marker"]


@pytest.mark.asyncio
@pytest.mark.parametrize("vector_index", [1, 2])
@pytest.mark.parametrize("storage", ["rows", "chunks"])
async def test_closed_memo_reads_keep_edges_once(client, vector_index, storage):
    from app.models.measurement import MetricType
    from app.services.hubs.series import read_raw
    from tests.measurement_window_cases import VECTORS, seed_window_case

    c = await seed_window_case(client, VECTORS[vector_index], storage)
    end = c["end"] - datetime.timedelta(microseconds=1)
    async with resolve_ctx(uuid.UUID(c["family"]), uuid.UUID(c["member"]), tz=c["tz"]) as context:
        # Cache two overlapping intervals before asking for their union.
        await read_raw(
            context,
            MetricType.blood_glucose,
            None,
            c["start"],
            c["start"] + datetime.timedelta(minutes=10),
        )
        await read_raw(
            context, MetricType.blood_glucose, None, c["start"] + datetime.timedelta(minutes=5), end
        )
        rows = await read_raw(context, MetricType.blood_glucose, None, c["start"], end)
        again = await read_raw(context, MetricType.blood_glucose, None, c["start"], end)
    assert [r.at for r in rows] == [r.at for r in again] == c["expected"]


@pytest.mark.asyncio
async def test_sleep_legacy_and_reported_are_not_device_efficiency(client):
    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.services.sleep import sleep_payload_for_read

    _, fid, me = await ctx(client, "ser-sleep-legacy@example.com")
    async with resolve_ctx(fid, me) as c:
        for i, basis in enumerate((None, "reported", "device"), 1):
            payload = {
                "sleep_start": "2026-07-01T23:00:00Z",
                "sleep_end": "2026-07-02T07:00:00Z",
                "duration_min": 420,
                "latency_min": 60,
                "quality": 4,
            }
            if basis:
                payload["duration_basis"] = basis
            row = SleepEntry(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=me,
                night_of=day(i),
                source=ObservationSource.device,
            )
            row.payload_ciphertext = c.cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
            c.session.add(row)
        await c.session.flush()
        dur = await DAY_LOADERS["sleep"](
            c, SeriesRef(domain="sleep", key="night", field="duration"), win14(c)
        )
        eff = await DAY_LOADERS["sleep"](
            c, SeriesRef(domain="sleep", key="night", field="efficiency"), win14(c)
        )
        quality = await DAY_LOADERS["sleep"](
            c, SeriesRef(domain="sleep", key="night", field="quality"), win14(c)
        )
    assert dur.values == {day(2): 420, day(3): 420}
    assert eff.values == {day(3): 87.5}
    assert len(quality.values) == 3
    for basis in (None, "reported", "unknown"):
        assert (
            timed_efficiency(sleep_payload_for_read({**payload, "duration_basis": basis})) is None
        )
    assert timed_efficiency({**payload, "duration_basis": "device", "duration_min": 600}) is None


@pytest.mark.asyncio
async def test_nutrition_series_carries_daily_food_metadata_not_the_window_mean(client):
    # D 5000 on one day and 0 on another averages 2500, yet the day vector stays
    # 5000. The server's population is unknown, so nothing is assessed as above here.
    from app.services.nutrient_interpretation import nutrient_upper_limit

    token, fid, me = await ctx(client, "ser-nutrient-meta@example.com")
    for n, vitamin_d in ((1, 5000), (2, 0)):
        r = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": str(me),
                "logged_on": day(n).isoformat(),
                "meal": "breakfast",
                "name": "Fortified cereal",
                "nutrients": {"vitamin_d_iu": vitamin_d},
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    ref = SeriesRef(domain="nutrition", key="vitamin_d_iu")
    async with resolve_ctx(fid, me) as c:
        pts = await load_points(c, ref, win14(c))
    meta = pts.interpretation
    assert meta is not None and meta["basis"] == "food_only"
    by_day = {d["day"]: d for d in meta["days"]}
    assert by_day[day(1).isoformat()]["nutrients"] == {"vitamin_d_iu": 5000.0}
    assert by_day[day(1).isoformat()]["assessments"]["vitamin_d_iu"]["reason"] == "person_unknown"
    # Only the requested key is assessed.
    assert set(by_day[day(1).isoformat()]["assessments"]) == {"vitamin_d_iu"}
    adult = {"as_of": day(1).isoformat(), "birth_date": "1980-01-02", "birth_year": None}
    adult["population"] = "general_adult"
    evidence = {
        "food": by_day[day(1).isoformat()]["nutrients"],
        "recorded_supplements": {},
        "planned_supplements": {},
        "unquantified_doses": 0,
        "complete": True,
        "planned_complete": True,
    }
    assert nutrient_upper_limit("vitamin_d_iu", adult, evidence, "food_only")["status"] == "above"


@pytest.mark.asyncio
async def test_a_negative_food_amount_cannot_lower_a_day_or_pass_as_complete(client):
    # Review: +2100 and -200 mg vitamin C must not sum to 1900 and hide an excess;
    # the bad row is left out and the metadata says it is incomplete (the report's guard).
    token, fid, me = await ctx(client, "ser-nutrient-negative@example.com")
    for amount in (2100, -200):
        r = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": str(me),
                "logged_on": day(1).isoformat(),
                "meal": "lunch",
                "name": "Juice",
                "nutrients": {"vitamin_c_mg": amount},
            },
            headers=auth(token),
        )
        assert r.status_code == 201, r.text
    async with resolve_ctx(fid, me) as c:
        pts = await load_points(c, SeriesRef(domain="nutrition", key="vitamin_c_mg"), win14(c))
    assert [v for _, v in pts.points] == [2100.0]
    assert pts.interpretation is not None
    assert pts.interpretation["complete"] is False
    assert pts.interpretation["days"][0]["nutrients"] == {"vitamin_c_mg": 2100.0}


def test_a_long_blood_pressure_series_keeps_its_diastolic_extremes():
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    readings = [
        Reading(start + datetime.timedelta(hours=i), 110.0 + i % 21, 70.0 + i % 11)
        for i in range(3000)
    ]
    readings[1100] = Reading(readings[1100].at, 120.0, 115.0)
    readings[1900] = Reading(readings[1900].at, 120.0, 41.0)
    kept = decimate(readings, 1000)
    assert len(kept) <= 1000
    assert readings[1100] in kept
    assert readings[1900] in kept


@pytest.mark.parametrize("cumulative", [False, True])
@pytest.mark.parametrize("tz", ["Pacific/Auckland", "America/Los_Angeles", "UTC"])
def test_a_day_bucket_is_drawn_inside_its_own_account_day(tz, cumulative):
    from app.models.measurement import MetricType

    zone = ZoneInfo(tz)
    # The account's 10 to 13 March, cut off at 17:00 on the last day.
    win = Win(
        datetime.datetime(2026, 3, 10, tzinfo=zone).astimezone(datetime.UTC),
        datetime.datetime(2026, 3, 13, 17, tzinfo=zone).astimezone(datetime.UTC),
    )
    days = [
        win.start.date() + datetime.timedelta(days=n)
        for n in range((win.end.date() - win.start.date()).days + 1)
    ]
    ms = MeasurementSeries(
        metric=MetricType.heart_rate,
        custom=None,
        label="Heart rate",
        cumulative=cumulative,
        unit="bpm",
        grain="day",
        window=win,
        buckets=[
            Bucket(
                datetime.datetime.combine(d, datetime.time(12), tzinfo=datetime.UTC),
                *(1, 60.0, 60.0, 60.0, 60.0, 0, None, None, None, None, "bpm"),
            )
            for d in days
        ],
    )
    # Both read only the context's zone.
    context = SimpleNamespace(tz=zone)
    context.local_noon = lambda day: ResolveContext.local_noon(context, day)
    context.local_date = lambda at: ResolveContext.local_date(context, at)
    drawn = [
        p.t
        for p in series_payload(
            context, ms, SeriesRef(domain="measurement", key="heart_rate")
        ).points
    ]
    if cumulative:  # the clients add up the totals of one day
        last = datetime.date(2026, 3, 13)
        assert [t.astimezone(zone).date() for t in drawn] == [min(d, last) for d in days]
    else:
        assert drawn == sorted(set(drawn))
        assert all(win.start <= t <= win.end for t in drawn)
    for day, at in zip(days[1:-1], drawn[1:-1], strict=True):
        assert at.astimezone(zone) == datetime.datetime.combine(day, datetime.time(12), tzinfo=zone)
