"""Integration tests for the trigger/pattern-finder + daily check-in over the live ASGI app.

Exercises the DB wrapper (compute_triggers reading Episodes + check-ins through the cipher),
the analysis endpoint, the catalog, and check-in CRUD. Data is inserted directly through the
services (fast, one boundary open) and the analysis is driven over HTTP.
"""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import db
from app.models.family import FamilyMember
from app.security.principal import Principal
from app.services.checkin import log_checkin
from app.services.episode import create_episode
from tests.account_acceptance import valid_acceptance

PW = "correct horse battery staple"
_P = Principal.worker("test")


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


async def _register(client, email: str) -> str:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PW,
            "display_name": "x",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    me = (await client.get("/me", headers=_auth(token))).json()
    fid = uuid.UUID(me["units"][0]["id"])
    async with db.SessionLocal() as s:
        member_id = (
            (await s.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid)))
            .scalars()
            .first()
        )
    return token, fid, member_id


async def _seed(fid, member_id, attacks: list[datetime.date], window_days: int):
    """Insert `attacks` migraine episodes + a daily check-in for every day in the window, with
    alcohol=True on the day before each attack (a planted trigger) and False otherwise."""
    today = datetime.datetime.now(tz=datetime.UTC).date()
    start = today - datetime.timedelta(days=window_days - 1)
    alcohol_days = {a - datetime.timedelta(days=1) for a in attacks}
    async with db.SessionLocal() as s:
        for a in attacks:
            at = datetime.datetime.combine(a, datetime.time(10, 0), tzinfo=datetime.UTC)
            await create_episode(
                s,
                family_id=fid,
                member_id=member_id,
                started_at=at,
                ended_at=None,
                kind="migraine",
                severity=7,
                principal=_P,
            )
        day = start
        while day <= today:
            await log_checkin(
                s,
                family_id=fid,
                member_id=member_id,
                logged_on=day,
                stress=2,
                toggles={"alcohol": day in alcohol_days},
                notes=None,
                principal=_P,
            )
            day += datetime.timedelta(days=1)
        await s.commit()


@pytest.mark.asyncio
async def test_condition_pack_catalog_lists_migraine(client):
    token, fid, _ = await _ctx(client, "cat@example.com")
    r = await client.get(f"/families/{fid}/condition-pack-catalog", headers=_auth(token))
    assert r.status_code == 200, r.text
    keys = {p["key"] for p in r.json()["packs"]}
    assert "migraine" in keys
    migraine = next(p for p in r.json()["packs"] if p["key"] == "migraine")
    assert "migraine" in migraine["symptom_kinds"]
    assert any(f["source"] == "checkin_toggle" for f in migraine["features"])


@pytest.mark.asyncio
async def test_catalog_and_analysis_cover_sibling_packs(client):
    """The "one engine, many packs" claim: perimenopause + chronic_pain are catalog-only
    additions that the same engine analyses (no engine changes)."""
    token, fid, member_id = await _ctx(client, "packs@example.com")
    packs = (
        await client.get(f"/families/{fid}/condition-pack-catalog", headers=_auth(token))
    ).json()["packs"]
    keys = {p["key"] for p in packs}
    assert {"migraine", "perimenopause", "chronic_pain", "ibs"} <= keys
    peri = next(p for p in packs if p["key"] == "perimenopause")
    assert "hot_flush" in peri["symptom_kinds"]
    ibs = next(p for p in packs if p["key"] == "ibs")
    assert ibs["lag_days"] == [0, 1, 2, 3]  # gut-transit long lags
    # The engine runs for a sibling pack (locked with no attacks — the same gate applies).
    for pack in ("perimenopause", "chronic_pain", "ibs"):
        r = await client.get(
            f"/families/{fid}/members/{member_id}/trigger-analysis?pack={pack}",
            headers=_auth(token),
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "locked"
        assert r.json()["attacks_logged"] == 0


@pytest.mark.asyncio
async def test_daily_checkin_crud_round_trip(client):
    token, fid, member_id = await _ctx(client, "checkin@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    r = await client.post(
        f"/families/{fid}/daily-checkins",
        json={
            "member_id": str(member_id),
            "logged_on": today.isoformat(),
            "stress": 4,
            "toggles": {"alcohol": True, "skipped_meals": False},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["stress"] == 4
    assert r.json()["toggles"] == {"alcohol": True}  # falsey toggles dropped
    listed = (await client.get(f"/families/{fid}/daily-checkins", headers=_auth(token))).json()
    assert len(listed) == 1 and listed[0]["stress"] == 4


@pytest.mark.asyncio
async def test_analysis_locked_before_min_attacks(client):
    token, fid, member_id = await _ctx(client, "locked@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    attacks = [today - datetime.timedelta(days=10 + 12 * i) for i in range(4)]  # only 4
    await _seed(fid, member_id, attacks, window_days=180)
    r = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=migraine&days=180",
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "locked"
    assert body["attacks_logged"] == 4
    assert body["attacks_needed"] == 10
    assert body["findings"] == []


@pytest.mark.asyncio
async def test_analysis_surfaces_planted_trigger(client):
    token, fid, member_id = await _ctx(client, "planted@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    attacks = [today - datetime.timedelta(days=8 + 12 * i) for i in range(13)]
    await _seed(fid, member_id, attacks, window_days=180)
    r = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=migraine&days=180",
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["attacks_logged"] == 13
    alcohol = next(f for f in body["findings"] if f["feature"] == "alcohol")
    assert alcohol["tier"] == "strong"
    assert alcohol["odds_ratio"] > 2.0
    # Pack + audit sanity.
    assert body["pack"] == "migraine"


@pytest.mark.asyncio
async def test_med_change_interrupted_time_series(client):
    """The med-change pack uses the interrupted-time-series mode: a dose-change event, and
    outcome ratings compared before vs after. A planted improvement surfaces as before/after."""
    import json

    from app.models.measurement import Measurement, MetricType
    from app.security.boundary import open_family_cipher

    token, fid, member_id = await _ctx(client, "medchange@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    change_day = today - datetime.timedelta(days=40)

    async with db.SessionLocal() as s:
        # The dose change (an Episode of kind "dose_change").
        await create_episode(
            s,
            family_id=fid,
            member_id=member_id,
            started_at=datetime.datetime.combine(change_day, datetime.time(9), tzinfo=datetime.UTC),
            ended_at=None,
            kind="dose_change",
            notes="Sertraline 50→100 mg",
            principal=_P,
        )
        # Daily "focus" self-ratings (custom measurements) — ~3 before, ~5 after the change.
        async with open_family_cipher(s, fid, _P, reason="seed") as cipher:
            for offset in range(-25, 26):
                if offset == 0:
                    continue
                d = change_day + datetime.timedelta(days=offset)
                val = 3.0 if offset < 0 else 5.0
                m = Measurement(
                    family_id=fid,
                    member_id=member_id,
                    metric_type=MetricType.other,
                    custom_metric="focus",
                    unit="",
                    measured_at=datetime.datetime.combine(
                        d, datetime.time(20), tzinfo=datetime.UTC
                    ),
                    value_ciphertext=b"",
                )
                s.add(m)
                await s.flush()
                m.value_ciphertext = cipher.encrypt_str(
                    json.dumps({"value": val, "value2": None}),
                    context=m.aad_context("value_ciphertext"),
                )
        await s.commit()

    body = (
        await client.get(
            f"/families/{fid}/members/{member_id}/trigger-analysis?pack=med_change&days=180",
            headers=_auth(token),
        )
    ).json()
    assert body["status"] == "ready"
    assert body["mode"] == "interrupted_time_series"
    assert body["change_label"] == "Sertraline 50→100 mg"
    focus = next(f for f in body["findings"] if f["feature"] == "focus")
    assert focus["before"] == 3.0 and focus["after"] == 5.0 and focus["delta"] == 2.0
    assert focus["tier"] in ("strong", "possible")


@pytest.mark.asyncio
async def test_analysis_unknown_pack_404(client):
    token, fid, member_id = await _ctx(client, "unknownpack@example.com")
    r = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=nope",
        headers=_auth(token),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_checkin_reminder_surfaces_then_suppressed(client, tick_reminders):
    """A recurring 'log your daily check-in' reminder surfaces (carrying its linked
    condition for the deep-link) until a check-in is logged that day, then is suppressed —
    the decoupled self-log model, like the sleep/cycle/assessment reminders."""
    token, fid, member_id = await _ctx(client, "checkinrem@example.com")
    h = _auth(token)
    today = datetime.date.today()

    # A condition the reminder is linked to (its pack drives the check-in dialog fields).
    rec = (
        await client.post(
            f"/families/{fid}/records",
            json={"member_id": str(member_id), "record_type": "condition", "title": "Migraine"},
            headers=h,
        )
    ).json()

    ev = (
        await client.post(
            f"/families/{fid}/events",
            json={
                "member_id": str(member_id),
                "event_type": "checkin",
                "title": "Daily check-in",
                "scheduled_for": today.isoformat(),
                "record_id": rec["id"],
                "recurrence_interval": 1,
                "recurrence_unit": "day",
            },
            headers=h,
        )
    ).json()

    await tick_reminders()
    before = (await client.get(f"/families/{fid}/notifications", headers=h)).json()
    n = next((x for x in before if x.get("event_id") == ev["id"]), None)
    assert n is not None, "check-in reminder should surface before logging"
    assert n["event_type"] == "checkin"
    assert n["record_id"] == rec["id"]  # carries the condition for the deep-link

    # Logging a check-in for today satisfies it → suppressed.
    async with db.SessionLocal() as s:
        await log_checkin(
            s,
            family_id=fid,
            member_id=member_id,
            logged_on=today,
            stress=3,
            toggles={"alcohol": True},
            notes=None,
            principal=_P,
        )
        await s.commit()

    after = (await client.get(f"/families/{fid}/notifications", headers=h)).json()
    assert not any(x.get("event_id") == ev["id"] for x in after)


@pytest.mark.asyncio
async def test_measurement_features_include_final_microsecond_only(client, monkeypatch):
    from app.security.boundary import open_family_cipher
    from app.services import triggers
    from app.services.condition_pack_catalog import SRC_MEASUREMENT, ConditionPack, Feature
    from tests.measurement_window_cases import seed_window_case

    vector = dict(
        date="2026-10-16", tz="UTC", start="2026-10-16T00:00:00Z", end="2026-10-17T00:00:00Z"
    )
    c = await seed_window_case(client, vector, "rows", outside_value=40)
    pack = ConditionPack(
        "test",
        "test",
        (),
        (),
        (
            Feature(
                "glucose", "Glucose", SRC_MEASUREMENT, "continuous", "high", metric="blood_glucose"
            ),
        ),
    )

    def capture(pack, attacks, series, window):
        return series

    monkeypatch.setattr(triggers, "analyze_pack", capture)
    fid, member = uuid.UUID(c["family"]), uuid.UUID(c["member"])
    async with db.SessionLocal() as session:
        async with open_family_cipher(session, fid, _P, reason="trigger edges") as cipher:
            result = await triggers.compute_triggers(
                session,
                fid,
                member,
                cipher,
                pack,
                start=datetime.date(2026, 10, 16),
                end=datetime.date(2026, 10, 16),
            )
    assert result["glucose"] == {datetime.date(2026, 10, 16): pytest.approx(5.8)}


@pytest.mark.asyncio
async def test_events_and_readings_count_on_the_accounts_day(client, monkeypatch):
    """At UTC+13 local noon is still the previous UTC day: a dose change stamped at midday must be
    analysed on the day it was logged for, with that day's readings beside it."""
    from app.api import triggers as api_triggers
    from app.models.measurement import Measurement, MetricType
    from app.security.boundary import open_family_cipher
    from app.services import triggers
    from app.services.condition_pack_catalog import SRC_MEASUREMENT, ConditionPack, Feature

    token, fid, member_id = await _ctx(client, "trigger-zone@example.com")
    day = datetime.date(2026, 12, 7)
    noon = datetime.datetime(2026, 12, 6, 23, tzinfo=datetime.UTC)
    async with db.SessionLocal() as s:
        # Midday on the 7th in Auckland, and the first moment of the 8th there.
        for at in (noon, datetime.datetime(2026, 12, 7, 11, tzinfo=datetime.UTC)):
            await create_episode(
                s,
                family_id=fid,
                member_id=member_id,
                started_at=at,
                ended_at=None,
                kind="dose_change",
                notes="",
                principal=_P,
            )
        async with open_family_cipher(s, fid, _P, reason="seed") as cipher:
            m = Measurement(
                family_id=fid,
                member_id=member_id,
                metric_type=MetricType.blood_glucose,
                unit="mmol/L",
                measured_at=noon,
                value_ciphertext=b"",
            )
            s.add(m)
            await s.flush()
            m.value_ciphertext = cipher.encrypt_str(
                '{"value": 5.8, "value2": null}', context=m.aad_context("value_ciphertext")
            )
        await s.commit()

    pack = ConditionPack(
        "test",
        "test",
        ("dose_change",),
        (),
        (
            Feature(
                "glucose", "Glucose", SRC_MEASUREMENT, "continuous", "high", metric="blood_glucose"
            ),
        ),
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            triggers, "analyze_pack", lambda pack, attacks, series, window: {"a": attacks, **series}
        )
        async with db.SessionLocal() as s:
            async with open_family_cipher(s, fid, _P, reason="test") as cipher:
                result = await triggers.compute_triggers(
                    s,
                    fid,
                    member_id,
                    cipher,
                    pack,
                    start=day,
                    end=day,
                    zone=ZoneInfo("Pacific/Auckland"),
                )
    assert set(result["a"]) == {day}
    assert result["glucose"] == {day: pytest.approx(5.8)}

    # The endpoint reads on the account's clock.
    seen = {}

    async def capture(*args, **kwargs):
        seen.update(kwargs)
        return await triggers.compute_triggers(*args, **kwargs)

    monkeypatch.setattr(api_triggers, "compute_triggers", capture)
    patched = await client.patch("/me", json={"timezone": "Pacific/Auckland"}, headers=_auth(token))
    assert patched.status_code == 200
    response = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=med_change",
        headers=_auth(token),
    )
    assert response.status_code == 200
    assert seen["zone"] == ZoneInfo("Pacific/Auckland")


@pytest.mark.asyncio
async def test_weather_is_matched_to_the_accounts_day(client, monkeypatch):
    """Observations are kept per UTC day. Most of 8 December in Auckland is 7 December in UTC."""
    from app.security.boundary import open_family_cipher
    from app.services import triggers
    from app.services.condition_pack_catalog import get_pack

    token, fid, member_id = await _ctx(client, "trigger-weather-zone@example.com")
    patched = await client.patch("/me", json={"location_cell": "51.5,0.0"}, headers=_auth(token))
    assert patched.status_code == 200, patched.text
    observed = {datetime.date(2026, 12, d): float(d) for d in range(5, 10)}

    async def weather(_session, _cell, start, end):
        return {"pressure_delta_48h": {d: v for d, v in observed.items() if start <= d <= end}}

    monkeypatch.setattr(triggers, "weather_feature_series", weather)
    monkeypatch.setattr(triggers, "analyze_pack", lambda pack, attacks, series, window: series)
    first, last = datetime.date(2026, 12, 7), datetime.date(2026, 12, 8)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, _P, reason="test") as cipher:
            for name, values in {"Pacific/Auckland": (6.0, 7.0), "UTC": (7.0, 8.0)}.items():
                result = await triggers.compute_triggers(
                    s,
                    fid,
                    member_id,
                    cipher,
                    get_pack("migraine"),
                    start=first,
                    end=last,
                    zone=ZoneInfo(name),
                )
                assert result["pressure_drop"] == dict(zip((first, last), values, strict=True))


@pytest.mark.asyncio
async def test_report_notes_every_row_the_trigger_section_reads(client):
    """The account's 180 days can start before the UTC ones. A row read for the analysis but left
    out of a sealed copy's manifest would not retire the copy when it is made private."""
    import json

    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.security.boundary import open_family_cipher
    from app.services.outward_manifest import collect_manifest
    from app.services.report_share import assemble_report

    _, fid, member_id = await _ctx(client, "trigger-manifest@example.com")
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, _P, reason="seed") as cipher:
            row = SleepEntry(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=member_id,
                night_of=datetime.date(2026, 6, 10),
                source=ObservationSource.device,
            )
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"duration_min": 420, "duration_basis": "device"}),
                context=row.aad_context("payload_ciphertext"),
            )
            s.add(row)
        await s.commit()
        with collect_manifest() as manifest:
            await assemble_report(
                s,
                family_id=fid,
                member_id=member_id,
                sections=["triggers"],
                principal=_P,
                reason="test",
                measurement_tz="America/Los_Angeles",
                # 18:00 on 7 December in Los Angeles, already the 8th in UTC.
                as_of=datetime.datetime(2026, 12, 8, 2, tzinfo=datetime.UTC),
            )
        assert any(str(row.id) in str(ref) for ref in manifest.refs)


@pytest.mark.asyncio
async def test_sleep_trigger_reads_legacy_payload_conservatively(client, monkeypatch):
    import json

    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.security.boundary import open_family_cipher
    from app.services import triggers
    from app.services.condition_pack_catalog import get_pack

    _, fid, mid = await _ctx(client, "sleep-trigger-legacy@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    captured = {}

    def capture(pack, attacks, series, window):
        captured.update(series)
        return {}

    monkeypatch.setattr(triggers, "analyze_pack", capture)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, _P, reason="test") as cipher:
            for i, basis in enumerate((None, "reported", "device")):
                row = SleepEntry(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=mid,
                    night_of=today - datetime.timedelta(days=i),
                    source=ObservationSource.device,
                )
                payload = {"duration_min": 420, "quality": 4}
                if basis:
                    payload["duration_basis"] = basis
                row.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(payload), context=row.aad_context("payload_ciphertext")
                )
                s.add(row)
            await s.flush()
            await triggers.compute_triggers(
                s,
                fid,
                mid,
                cipher,
                get_pack("migraine"),
                start=today - datetime.timedelta(days=7),
                end=today,
            )
    short = captured["sleep_duration"]
    assert today not in short
    assert short[today - datetime.timedelta(days=1)] == 420
    assert short[today - datetime.timedelta(days=2)] == 420


@pytest.mark.asyncio
async def test_checkin_scale_is_never_filtered_by_sleep_provenance(client, monkeypatch):
    """The sleep eligibility gate also ran over check-in payloads,
    which carry no asleep basis, so a check-in scale keyed ``duration_min`` read as empty."""
    import json
    from dataclasses import replace

    from app.models.checkin import DailyCheckin
    from app.security.boundary import open_family_cipher
    from app.services import triggers
    from app.services.condition_pack_catalog import SRC_CHECKIN_SCALE, Feature, get_pack

    _, fid, mid = await _ctx(client, "checkin-scale-provenance@example.com")
    today = datetime.datetime.now(tz=datetime.UTC).date()
    captured = {}

    def capture(pack, attacks, series, window):
        captured.update(series)
        return {}

    monkeypatch.setattr(triggers, "analyze_pack", capture)
    pack = replace(
        get_pack("migraine"),
        features=(
            Feature(
                "checkin_minutes",
                "Minutes",
                SRC_CHECKIN_SCALE,
                "continuous",
                "high",
                "duration_min",
            ),
        ),
    )
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, _P, reason="test") as cipher:
            row = DailyCheckin(id=uuid.uuid4(), family_id=fid, member_id=mid, logged_on=today)
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"stress": 2, "duration_min": 30}),
                context=row.aad_context("payload_ciphertext"),
            )
            s.add(row)
            await s.flush()
            await triggers.compute_triggers(
                s, fid, mid, cipher, pack, start=today - datetime.timedelta(days=7), end=today
            )
    assert captured["checkin_minutes"] == {today: 30.0}


@pytest.mark.asyncio
async def test_a_metric_with_too_many_readings_is_named_and_left_out(client, monkeypatch):
    """The app's analysis, the doctor report and the shared hub tile keep every other answer. The
    readings can't be decrypted, so a pass also means that none was opened."""
    from types import SimpleNamespace

    from app.models.measurement import MetricType
    from app.services import measurement
    from app.services.hubs import adapters
    from app.services.report_share import assemble_report
    from tests.hub_helpers import resolve_ctx
    from tests.read_budget_cases import seed_junk_rows

    token, fid, member_id = await _ctx(client, "dense@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    attacks = [now.date() - datetime.timedelta(days=11 * i + 2) for i in range(12)]
    await _seed(fid, member_id, attacks, 180)
    monkeypatch.setattr(measurement, "RAW_READING_CAP", 5)
    monkeypatch.setattr(adapters, "RAW_READING_CAP", 5)
    await seed_junk_rows(
        fid, member_id, 6, start=now - datetime.timedelta(days=5), metric=MetricType.steps
    )

    answer = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=migraine", headers=_auth(token)
    )
    assert answer.status_code == 200, answer.text
    async with resolve_ctx(fid, member_id, mode="egress") as ctx:
        tile = await adapters.triggers(
            ctx, SimpleNamespace(id="t", kind="triggers", pack="migraine"), None
        )
        assert ctx.budget.used == 12 + 180  # the episodes and check-ins: no reading is charged
    async with db.SessionLocal() as s:
        report = await assemble_report(
            s,
            family_id=fid,
            member_id=member_id,
            sections=["triggers"],
            principal=_P,
            reason="test",
        )
    packs = [
        answer.json(),
        tile.trigger_analysis.model_dump(),
        next(p for p in report.triggers if p.pack == "migraine").model_dump(),
    ]
    for pack in packs:
        assert pack["status"] == "ready"
        assert pack["features_unavailable"] == ["steps"]
        tiers = {f["feature"]: f["tier"] for f in pack["findings"]}
        assert tiers["alcohol"] == "strong"
        assert "activity" not in tiers
