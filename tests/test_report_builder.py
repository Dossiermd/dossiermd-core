"""Reports builder: authenticated report assembly (incl. the diary sections —
nutrition/exercise/sleep/assessments), saved report templates, and scheduled report
emails (each run mints a fresh password-protected link)."""

from __future__ import annotations

import csv
import datetime
import io
import json
import math
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
from app.models.measurement import Measurement
from app.models.report import ReportSchedule
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services import report_share
from app.services.report_schedule import next_run_after, send_due_report_schedules
from tests.account_acceptance import valid_acceptance
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    reviewed_template,
)
from tests.schedule_helpers import ready_to_send

pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.mark.asyncio
async def test_report_summary_is_complete_before_drawing_is_thinned(client, monkeypatch):
    from app.services import report_share
    from tests.hub_helpers import accept_range
    from tests.test_clinical_correctness import seed_clinical_readings
    from tests.test_measurement_summary_loader import AS_OF, seed_policy_condition

    token, fid, member = await _ctx(client, "report-summary@example.com")
    await seed_clinical_readings(client, token, fid, member)
    await seed_policy_condition(client, token, fid, member, code_system="icd10", code="E10")
    await accept_range(client, token, fid, member, "blood_glucose", "mmol/L", low=3.9, high=10.0)
    monkeypatch.setattr(report_share, "_now", lambda: AS_OF)
    original = report_share._downsample_per_series
    monkeypatch.setattr(report_share, "_downsample_per_series", lambda rows, cap: original(rows, 2))
    response = await client.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "window_days": 14, "tz": "Europe/London"},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    s = report["measurement_summaries"][0]
    assert s["n"] == 5 and s["mean"] == pytest.approx(7.58)
    assert len(report["measurements"]) < s["n"]
    assert s["window_start"] == "2026-10-02T23:00:00Z"
    assert s["window_end_exclusive"] == "2026-10-16T09:01:00Z"
    assert s["resolved_range"]["high"] == 10


# The same vectors as viewer/src/data/report.test.ts.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "member,adult",
    [
        ({"birth_date": "2008-07-01", "birth_year": 2008}, True),
        ({"birth_date": "2008-07-02", "birth_year": 2008}, False),
        ({"birth_year": 2009}, False),
        ({"birth_year": 2008}, True),
        ({"birth_date": "1988-07-02", "birth_year": 2016}, False),
        ({}, True),
        (
            {
                "birth_date": "1980-01-01",
                "birth_year": 1980,
                "is_deceased": True,
                "deceased_on": "1990-01-01",
            },
            False,
        ),
        ({"birth_date": "2016-01-01", "birth_year": 2016, "is_deceased": True}, False),
    ],
)
async def test_report_says_when_adult_bmi_bands_do_not_apply(client, monkeypatch, member, adult):
    token, fid, _ = await _ctx(client, "bmi-report@example.com")
    created = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Robin", **member}
    )
    assert created.status_code == 201, created.text
    member_id = created.json()["id"]
    now = datetime.datetime(2026, 7, 1, 10, tzinfo=datetime.UTC)
    monkeypatch.setattr(report_share, "_now", lambda: now)

    async def add(metric: str, value: float, unit: str, value2: float | None = None) -> None:
        saved = await client.post(
            f"/families/{fid}/measurements",
            headers=_auth(token),
            json={
                "member_id": member_id,
                "metric_type": metric,
                "value": value,
                "value2": value2,
                "unit": unit,
                "measured_at": "2026-06-30T08:00:00Z",
            },
        )
        assert saved.status_code == 201, saved.text

    async def bands(tz: str = "UTC") -> bool:
        # The profile section, and so the birth year, is off.
        response = await client.get(
            f"/families/{fid}/members/{member_id}/report",
            headers=_auth(token),
            params={"sections": "measurements", "tz": tz},
        )
        assert response.status_code == 200, response.text
        assert response.json()["profile"] is None
        assert response.json()["measurements"]
        # A blood pressure is staged on the adult cut-points for the same people.
        for s in response.json()["measurement_summaries"]:
            if s["metric_type"] == "blood_pressure":
                staged = s["bp_below_stage1"] is not None
                assert staged is any(v["code"] == "stage_1_range" for v in s["verdicts"])
                assert staged is response.json()["adult_bmi_bands"]
        return response.json()["adult_bmi_bands"]

    await add("weight", 40, "kg")
    assert await bands() is True  # no BMI reading: nothing is said about the person's age
    await add("bmi", 16, "kg/m²")
    await add("blood_pressure", 132, "mmHg", 78)
    assert await bands() is adult
    if member.get("birth_date") == "2008-07-02":
        now = datetime.datetime(2026, 7, 1, 22, 30, tzinfo=datetime.UTC)
        assert await bands() is False
        assert await bands("Pacific/Auckland") is True  # already the 2nd there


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zone,start",
    [
        ("Europe/London", "2026-10-09T23:00:00Z"),
        ("Asia/Kathmandu", "2026-10-09T18:15:00Z"),
        ("Pacific/Auckland", "2026-10-09T11:00:00Z"),
    ],
)
async def test_report_and_list_share_account_calendar_start(client, monkeypatch, zone, start):
    token, family, member = await _ctx(client, "window-report@example.com")
    changed = await client.patch("/me", headers=_auth(token), json={"timezone": "Etc/GMT-12"})
    assert changed.status_code == 200, changed.text
    first = datetime.datetime.fromisoformat(start)
    as_of = datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC)
    stamps = [
        first - datetime.timedelta(microseconds=1),
        first,
        as_of - datetime.timedelta(microseconds=1),
        as_of,
    ]
    for i, stamp in enumerate(stamps):
        created = await client.post(
            f"/families/{family}/measurements",
            headers=_auth(token),
            json={
                "member_id": member,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "value": 4 + i,
                "measured_at": stamp.isoformat(),
            },
        )
        assert created.status_code == 201, created.text
    clock_calls = []

    def clock():
        clock_calls.append(None)
        return as_of

    monkeypatch.setattr("app.services.report_share._now", clock)
    report = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "window_days": 7, "tz": zone},
    )
    assert report.status_code == 200, report.text
    assert len(clock_calls) == 1
    bounds = {"member_id": member, "start": start, "end": as_of.isoformat(), "tz": zone}
    listed = await client.get(
        f"/families/{family}/measurements", headers=_auth(token), params=bounds
    )
    summary = await client.get(
        f"/families/{family}/measurements/summary",
        headers=_auth(token),
        params={**bounds, "metric_type": "blood_glucose"},
    )
    from tests.recent_auth_cases import proof_headers

    exported = await client.get(
        f"/families/{family}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), family),
        params=bounds,
    )
    assert listed.status_code == summary.status_code == exported.status_code == 200
    payload = report.json()
    assert sorted(x["value"] for x in payload["measurements"]) == [5, 6]
    assert sorted(x["value"] for x in listed.json()) == [5, 6]
    assert summary.json()[0]["n"] == 2
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    exported_times = [datetime.datetime.fromisoformat(x["measured_at"]) for x in rows]
    # SQLite drops the UTC offset; PostgreSQL preserves it.
    assert (
        sorted(
            at.replace(tzinfo=datetime.UTC) if at.tzinfo is None else at.astimezone(datetime.UTC)
            for at in exported_times
        )
        == stamps[1:3]
    )
    window = payload["measurement_window"]
    assert datetime.datetime.fromisoformat(window["start"]) == first
    assert datetime.datetime.fromisoformat(window["end_exclusive"]) == as_of
    assert window["tz"] == zone and not window["assumed_utc"]
    assert datetime.datetime.fromisoformat(payload["generated_at"]) == as_of


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["Asia/Kathmandu", None])
async def test_live_report_uses_account_zone_then_utc(client, monkeypatch, zone):
    token, family, member = await _ctx(client, "window-report-default@example.com")
    changed = await client.patch("/me", headers=_auth(token), json={"timezone": zone})
    assert changed.status_code == 200, changed.text
    monkeypatch.setattr(
        "app.services.report_share._now",
        lambda: datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC),
    )
    report = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "window_days": 7},
    )
    assert report.status_code == 200, report.text
    window = report.json()["measurement_window"]
    assert window["tz"] == (zone or "UTC")
    assert window["assumed_utc"] is (zone is None)


@pytest.mark.asyncio
async def test_report_refuses_invalid_zone_before_opening_cipher(client, monkeypatch):
    token, family, member = await _ctx(client, "window-report-invalid@example.com")

    def no_cipher(*args, **kwargs):
        pytest.fail("invalid report zone must be rejected before decrypting")

    monkeypatch.setattr("app.services.report_share.open_family_cipher", no_cipher)
    response = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "measurements", "tz": "Not/AZone"},
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "measurement_window_invalid",
            "message": "Choose valid measurement dates and a time zone.",
        }
    }


@pytest.mark.asyncio
async def test_report_stored_invalid_zone_falls_back_to_utc(client, monkeypatch):
    """A stored zone that is no longer a valid IANA name reads as UTC (like report_share and
    hub zones); only an explicit invalid `tz` query is refused."""
    from sqlalchemy import update

    from app import db
    from app.models.user import User

    token, family, member = await _ctx(client, "window-report-stored-invalid@example.com")
    async with db.SessionLocal() as s:
        await s.execute(
            update(User)
            .where(User.email == "window-report-stored-invalid@example.com")
            .values(timezone="Not/AZone")
        )
        await s.commit()
    monkeypatch.setattr(
        "app.services.report_share._now",
        lambda: datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC),
    )
    url = f"/families/{family}/members/{member}/report"
    report = await client.get(
        url, headers=_auth(token), params={"sections": "measurements", "window_days": 7}
    )
    assert report.status_code == 200, report.text
    window = report.json()["measurement_window"]
    assert window["tz"] == "UTC" and window["assumed_utc"] is True
    refused = await client.get(
        url, headers=_auth(token), params={"sections": "measurements", "tz": "Not/AZone"}
    )
    assert refused.status_code == 422, refused.text


@pytest.mark.parametrize(
    "operation",
    ["template-patch", "template-delete", "schedule-post", "schedule-patch", "schedule-delete"],
)
async def test_report_writes_accept_database_uuid_subclasses(client, operation):
    from sqlalchemy import event
    from sqlalchemy.orm import Session, attributes

    from app.models.report import ReportTemplate

    class LoadedUUID(uuid.UUID):
        pass

    token, fid, mid = await _ctx(client, "uuid-subclass@example.com")
    headers = _auth(token)
    base = f"/families/{fid}"
    created = await reviewed_template(
        client, fid, {"member_id": mid, "name": "Report", "sections": ["measurements"]}, headers
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    url = base + "/report-templates/" + tid
    if operation in ("schedule-patch", "schedule-delete"):
        schedule = await client.post(
            base + "/report-schedules",
            headers=headers,
            json={
                "template_id": tid,
                "recipient_email": "recipient@example.com",
                "cadence": "weekly",
            },
        )
        assert schedule.status_code == 201, schedule.text
        url = base + "/report-schedules/" + schedule.json()["id"]

    # SQLite supplies base UUIDs; model the driver's subtype at the ORM load boundary.
    loaded = []

    def driver_ids(session, row):
        if isinstance(row, ReportTemplate):
            for key in ("id", "member_id"):
                attributes.set_committed_value(row, key, LoadedUUID(int=getattr(row, key).int))
            loaded.append(row.id)

    event.listen(Session, "loaded_as_persistent", driver_ids)
    try:
        if operation == "schedule-post":
            response = await client.post(
                base + "/report-schedules",
                headers=headers,
                json={
                    "template_id": tid,
                    "recipient_email": "recipient@example.com",
                    "cadence": "weekly",
                },
            )
            expected = 201
        elif operation.endswith("patch"):
            response = await client.patch(
                url,
                headers=headers,
                json={"name": "Updated report"}
                if operation == "template-patch"
                else {"active": False},
            )
            expected = 200
        else:
            response = await client.delete(url, headers=headers)
            expected = 204
        assert response.status_code == expected, response.text
    finally:
        event.remove(Session, "loaded_as_persistent", driver_ids)
    assert loaded
    async with db.SessionLocal() as session:
        audit = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action
                    == AuditAction(
                        "report_"
                        + operation.replace("-post", "_create")
                        .replace("-patch", "_update")
                        .replace("-delete", "_delete")
                    )
                )
            )
        ).one()
        assert mid in audit.evidence_ids
        assert audit.reason == "Action recorded."


async def _seed_diary(client, token: str, unit_id: str, self_id: str) -> None:
    """One food entry, one strength workout, one night of sleep, one assessment."""
    today = datetime.date.today().isoformat()
    r = await client.post(
        f"/families/{unit_id}/food-entries",
        json={
            "member_id": self_id,
            "logged_on": today,
            "meal": "breakfast",
            "name": "Porridge",
            "nutrients": {"calories": 350, "protein_g": 12, "carbs_g": 60, "fat_g": 7},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": today,
            "activity_type": "strength_training",
            "title": "Push day",
            # Retrospective log: no started/ended span, duration carried in the payload.
            "duration_min": 55,
            "exercises": [
                {
                    "name": "Bench press",
                    "measurement_type": "weight_reps",
                    "sets": [
                        {"weight": 60, "reps": 8},
                        {"weight": 60, "reps": 6},
                    ],
                }
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/families/{unit_id}/sleep-entries",
        json={
            "member_id": self_id,
            "night_of": today,
            "duration_min": 450,
            "quality": 4,
            "awakenings": 1,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    # Answer the PHQ-9 from the catalog (first option per question) — scoring is
    # server-side, so build the answers from what the server serves.
    catalog = (
        await client.get(f"/families/{unit_id}/questionnaire-catalog", headers=_auth(token))
    ).json()
    phq9 = next(q for q in catalog["questionnaires"] if q["key"] == "phq9")
    answers = {q["id"]: q["options"][0]["value"] for q in phq9["questions"]}
    r = await client.post(
        f"/families/{unit_id}/assessments",
        json={
            "member_id": self_id,
            "questionnaire_key": "phq9",
            "taken_on": today,
            "answers": answers,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_authenticated_report_includes_diary_sections(client):
    token, unit_id, self_id = await _ctx(client, "builder@example.com")
    await _seed_diary(client, token, unit_id, self_id)

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/report",
        params={"sections": "nutrition,exercise,sleep,assessments", "window_days": 30},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["window_days"] == 30
    assert report["sections"] == ["nutrition", "exercise", "sleep", "assessments"]

    day = report["nutrition"][0]
    assert day["entries"][0]["name"] == "Porridge"
    assert day["total_calories"] == 350
    assert day["total_protein_g"] == 12

    workout = report["exercise"][0]
    assert workout["title"] == "Push day"
    # Duration precedence mirrors the clients: no started/ended → payload duration_min.
    assert workout["duration_minutes"] == 55
    assert workout["duration_seconds"] == 3300
    assert workout["exercises"][0]["name"] == "Bench press"
    assert workout["exercises"][0]["sets"] == ["60 × 8", "60 × 6"]

    assert report["sleep"]["nights_logged"] == 1
    assert report["sleep"]["avg_duration_min"] == 450
    assert report["sleep"]["nights"][0]["quality"] == 4

    a = report["assessments"][0]
    assert a["questionnaire_key"] == "phq9"
    assert a["label"]
    assert a["max_score"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source, logged_minutes, expected",
    [
        ("strava", 30, 30),
        ("strava", 30.5, 31),  # Vendor moving 1830 s / 60; HALF-UP, never ties-to-even.
        ("strava", 0, 0),
        ("strava", None, 60),
        ("oura", 30.5, 60),
    ],
)
async def test_report_duration_uses_strava_moving_time(client, source, logged_minutes, expected):
    token, unit, member = await _ctx(client, "report-strava-duration@example.com")
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)
    created = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": start.date().isoformat(),
            "activity_type": "cycling",
            "source": source,
            "started_at": start.isoformat(),
            "ended_at": (start + datetime.timedelta(hours=1)).isoformat(),
            "duration_min": logged_minutes,
            "exercises": [],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    report = await client.get(
        f"/families/{unit}/members/{member}/report",
        params={"sections": "exercise"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    assert report.json()["exercise"][0]["duration_minutes"] == expected
    assert report.json()["exercise"][0]["duration_seconds"] == (
        3600 if logged_minutes is None or source != "strava" else logged_minutes * 60
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("logged_minutes", [float("nan"), float("inf"), float("-inf")])
async def test_report_nonfinite_strava_moving_time_falls_back_to_elapsed(client, logged_minutes):
    token, unit, member = await _ctx(client, "report-strava-nonfinite@example.com")
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)
    created = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": start.date().isoformat(),
            "activity_type": "cycling",
            "source": "strava",
            "started_at": start.isoformat(),
            "ended_at": (start + datetime.timedelta(hours=1)).isoformat(),
            "duration_min": 30,
            "exercises": [],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    # Old/imported encrypted payloads need not have passed today's request validation.
    async with db.SessionLocal() as session:
        workout = await session.get(WorkoutSession, uuid.UUID(created.json()["id"]))
        async with open_family_cipher(
            session, uuid.UUID(unit), Principal.worker("test"), reason="seed nonfinite duration"
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    workout.payload_ciphertext, context=workout.aad_context("payload_ciphertext")
                )
            )
            payload["duration_min"] = logged_minutes
            workout.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=workout.aad_context("payload_ciphertext")
            )
        await session.commit()
    report = await client.get(
        f"/families/{unit}/members/{member}/report",
        params={"sections": "exercise"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    assert report.json()["exercise"][0]["duration_minutes"] == 60
    assert report.json()["exercise"][0]["duration_seconds"] == 3600


@pytest.mark.asyncio
async def test_authenticated_report_defaults_to_safe_sections(client):
    token, unit_id, self_id = await _ctx(client, "builder-all@example.com")
    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/report",
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    report = r.json()
    # Omitted sections = the safe defaults that are available (treatments is flagged
    # off by default) — never hereditary or a sensitive domain.
    assert report["sections"] == [
        "profile",
        "records",
        "measurements",
        "labs",
        "supplements",
        "lifestyle",
        "exercise",
        "sleep",
        "documents",
    ]
    assert report["profile"]["name"]


@pytest.mark.asyncio
async def test_report_templates_crud(client):
    token, unit_id, self_id = await _ctx(client, "builder-tpl@example.com")

    r = await reviewed_template(
        client,
        unit_id,
        {
            "member_id": self_id,
            "name": "GP visit pack",
            # An unknown key is refused (tests/test_report_sections.py), so send
            # known keys only; the server still stores them in canonical order.
            "sections": ["nutrition", "measurements"],
            "window_days": 14,
        },
        _auth(token),
    )
    assert r.status_code == 201, r.text
    tpl = r.json()
    assert tpl["sections"] == ["measurements", "nutrition"]  # canonical order
    assert tpl["window_days"] == 14

    r = await client.patch(
        f"/families/{unit_id}/report-templates/{tpl['id']}",
        json={"name": "Diabetes clinic pack", "sections": ["measurements", "labs"]},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Diabetes clinic pack"
    assert r.json()["sections"] == ["measurements", "labs"]

    listed = (
        await client.get(f"/families/{unit_id}/report-templates", headers=_auth(token))
    ).json()
    assert len(listed) == 1

    r = await client.delete(
        f"/families/{unit_id}/report-templates/{tpl['id']}", headers=_auth(token)
    )
    assert r.status_code == 204
    listed = (
        await client.get(f"/families/{unit_id}/report-templates", headers=_auth(token))
    ).json()
    assert listed == []


@pytest.mark.asyncio
async def test_report_schedule_mints_link_and_advances(client):
    token, unit_id, self_id = await _ctx(client, "builder-sched@example.com")
    tpl = (
        await reviewed_template(
            client,
            unit_id,
            {"member_id": self_id, "name": "Weekly summary", "sections": ["profile"]},
            _auth(token),
        )
    ).json()

    r = await client.post(
        f"/families/{unit_id}/report-schedules",
        json={
            "template_id": tpl["id"],
            "recipient_email": "gp@example.org",
            "cadence": "weekly",
            "shows_password": True,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    sched = r.json()
    assert sched["active"] is True
    assert sched["template_name"] == "Weekly summary"

    async with db.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_create)
            )
        ).scalar_one()
        assert audit.reason == "Action recorded."
        assert audit.resource == sched["id"]
        assert set(audit.evidence_ids) == {sched["id"], tpl["id"], self_id}

    # Nothing is due yet — the first send is one cadence period out.
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 0
        await session.commit()

    # The person's device seals the next report; then time-travel the schedule into the past and
    # run the cron body.
    await ready_to_send(client, _auth(token), unit_id, sched["id"])
    async with db.SessionLocal() as session:
        row = (
            await session.execute(
                select(ReportSchedule).where(ReportSchedule.id == uuid.UUID(sched["id"]))
            )
        ).scalar_one()
        row.next_run_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=1)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 1
        await session.commit()

    # A fresh password-protected link was minted for the person…
    links = (
        await client.get(
            f"/families/{unit_id}/members/{self_id}/report-links", headers=_auth(token)
        )
    ).json()
    assert len(links) == 1
    assert links[0]["password_protected"] is True
    assert links[0]["sections"] == ["profile"]

    # …and the schedule advanced into the future with a sent status.
    listed = (
        await client.get(f"/families/{unit_id}/report-schedules", headers=_auth(token))
    ).json()
    assert listed[0]["last_status"] == "sent"
    next_at = datetime.datetime.fromisoformat(listed[0]["next_run_at"])
    if next_at.tzinfo is None:
        next_at = next_at.replace(tzinfo=datetime.UTC)
    assert next_at > datetime.datetime.now(tz=datetime.UTC)


@pytest.mark.asyncio
async def test_report_schedule_update_audit_omits_recipient(client):
    token, unit_id, self_id = await _ctx(client, "builder-sched-audit@example.com")
    template = await reviewed_template(
        client,
        unit_id,
        {"member_id": self_id, "name": "Weekly summary", "sections": ["profile"]},
        _auth(token),
    )
    assert template.status_code == 201, template.text
    schedule = await client.post(
        f"/families/{unit_id}/report-schedules",
        json={
            "template_id": template.json()["id"],
            "recipient_email": "gp@example.org",
            "cadence": "weekly",
        },
        headers=_auth(token),
    )
    assert schedule.status_code == 201, schedule.text
    updated = await client.patch(
        f"/families/{unit_id}/report-schedules/{schedule.json()['id']}",
        json={"recipient_email": "clinic@example.org", "cadence": "monthly", "active": False},
        headers=_auth(token),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["recipient_email"] == "clinic@example.org"
    assert updated.json()["active"] is False
    async with db.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.report_schedule_update)
            )
        ).scalar_one()
        assert audit.reason == "Action recorded."
        assert audit.resource == schedule.json()["id"]
        assert "clinic@example.org" not in audit.reason


def test_next_run_after_cadence_math():
    jan31 = datetime.datetime(2026, 1, 31, 8, 0, tzinfo=datetime.UTC)
    assert next_run_after(jan31, "weekly") == jan31 + datetime.timedelta(days=7)
    assert next_run_after(jan31, "fortnightly") == jan31 + datetime.timedelta(days=14)
    # Monthly clamps the day into the target month (Feb 30 doesn't exist).
    assert next_run_after(jan31, "monthly") == datetime.datetime(
        2026, 2, 28, 8, 0, tzinfo=datetime.UTC
    )
    dec15 = datetime.datetime(2026, 12, 15, 8, 0, tzinfo=datetime.UTC)
    assert next_run_after(dec15, "monthly") == datetime.datetime(
        2027, 1, 15, 8, 0, tzinfo=datetime.UTC
    )
    with pytest.raises(ValueError, match="cadence"):
        next_run_after(jan31, "daily")


@pytest.mark.asyncio
async def test_report_measurements_are_time_series_and_survive_null_value(client):
    """Regression: the report's measurements section is a full CHARTABLE time-series
    (multiple points per metric, systolic+diastolic for BP), and a reading whose decrypted
    value is null (a bad/legacy row) is skipped rather than 500-ing the whole report."""
    token, unit_id, self_id = await _ctx(client, "builder-vitals@example.com")

    # Anchor to yesterday, not today: a today@08:00Z reading is "in the future" (→422, the
    # no-future-measurement rule) whenever the suite runs before 08:00 UTC. Yesterday is always past.
    base = datetime.date.today() - datetime.timedelta(days=1)
    for i, w in enumerate([82.0, 81.4, 80.9]):
        d = (base - datetime.timedelta(days=i)).isoformat()
        r = await client.post(
            f"/families/{unit_id}/measurements",
            json={
                "member_id": self_id,
                "metric_type": "weight",
                "unit": "kg",
                "measured_at": f"{d}T08:00:00Z",
                "value": w,
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    r = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "blood_pressure",
            "unit": "mmHg",
            "value": 122,
            "value2": 78,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    # A reading whose decrypted payload is {"value": null} — the exact shape that used to
    # violate the required-float schema and 500 the whole report. Re-encrypt under the
    # family DEK so it decrypts cleanly (only the value is null, not the ciphertext).
    bad = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80.0},
        headers=_auth(token),
    )
    bad_id = uuid.UUID(bad.json()["id"])
    # The client's data lives on the engine the `client` fixture rebinds db.SessionLocal to.
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="seed-null"
        ) as cipher:
            row = await session.get(Measurement, bad_id)
            assert row is not None
            row.value_ciphertext = cipher.encrypt_str(
                json.dumps({"value": None, "value2": None}),
                context=row.aad_context("value_ciphertext"),
            )
        await session.commit()

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/report",
        params={"sections": "measurements", "window_days": 90},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    ms = r.json()["measurements"]
    weights = [m for m in ms if m["metric_type"] == "weight"]
    assert len(weights) >= 3  # a series, not just the latest vital
    assert all(w["value"] is not None for w in weights)  # the null-value row was dropped
    assert all(w.get("measured_at") for w in weights)
    bp = next(m for m in ms if m["metric_type"] == "blood_pressure")
    assert bp["value"] == 122 and bp["value2"] == 78  # both readings for the chart


@pytest.mark.asyncio
async def test_report_includes_structured_immunization_doses(client):
    """The Immunisations register (structured doses with provider/lot) rides the
    report's records section — not just record_type=immunization free-text records."""
    token, unit_id, self_id = await _ctx(client, "builder-imms@example.com")
    r = await client.post(
        f"/families/{unit_id}/immunizations",
        json={
            "member_id": self_id,
            "vaccine_code": "influenza",
            "dose_number": 1,
            "given_on": "2025-10-01",
            "provider": "Boots pharmacy",
            "lot": "FLU123",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    report = (
        await client.get(
            f"/families/{unit_id}/members/{self_id}/report",
            params={"sections": "records"},
            headers=_auth(token),
        )
    ).json()
    dose = report["immunizations"][0]
    assert dose["vaccine_code"] == "influenza"
    assert dose["provider"] == "Boots pharmacy"
    assert dose["lot"] == "FLU123"


WORKOUT_SECONDS_VECTORS = json.loads(
    """WORKOUT_SECONDS_VECTORS_V1_BEGIN
[
{"name":"route wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":1950,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"route zero wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":0,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"vendor moving","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"vendor zero","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":0,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"manual span","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"manual fractional","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"subsecond","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30.250Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950.25,"available":true},
{"name":"missing","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0,"available":false},
{"name":"reversed span fallback","started_at":"2026-10-16T10:32:30Z","ended_at":"2026-10-16T10:00:00Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"bad span fallback","started_at":"not-a-date","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"completed sets","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":1950,"seconds":1950,"available":true},
{"name":"negative route fallback","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":-1,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"negative vendor fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":-1,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"invalid end fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"not-a-date","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"epoch zero","started_at":"1970-01-01T00:00:00Z","ended_at":"1970-01-01T00:32:30Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London spring","started_at":"2026-03-29T00:45:00+00:00","ended_at":"2026-03-29T02:17:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London autumn","started_at":"2026-10-25T01:45:00+01:00","ended_at":"2026-10-25T01:17:30+00:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"Kathmandu","started_at":"2026-10-16T10:00:00+05:45","ended_at":"2026-10-16T10:32:30+05:45","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive UTC across London spring","started_at":"2026-03-29T00:45:00","ended_at":"2026-03-29T01:17:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive start offset end","started_at":"2026-10-16T10:00:00","ended_at":"2026-10-16T11:32:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"offset start naive end","started_at":"2026-10-16T15:45:00+05:45","ended_at":"2026-10-16T10:32:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"editor minutes round trip","started_at":null,"ended_at":null,"duration_min":8.416666666666666,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":505,"available":true,"distance_m":2000,"pace":"4:13 /km"},
{"name":"millisecond pace boundary","started_at":"2026-10-16T10:00:00.000600Z","ended_at":"2026-10-16T10:32:27.400400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1947.4,"available":true,"distance_m":5200,"pace":"6:15 /km"},
{"name":"negative epoch millisecond floor","started_at":"1969-12-31T23:59:59.999600Z","ended_at":"1970-01-01T00:00:00.000400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0.001,"available":true}
]
WORKOUT_SECONDS_VECTORS_V1_END""".split("\n", 1)[1].rsplit("\n", 1)[0]
)


@pytest.mark.parametrize("vector", WORKOUT_SECONDS_VECTORS, ids=lambda v: v["name"])
def test_report_duration_seconds_shared_vectors(vector):
    def instant(value):
        try:
            return datetime.datetime.fromisoformat(value) if value else None
        except ValueError:
            return None

    actual = report_share.session_duration_seconds(
        moving_seconds=vector["moving_seconds"],
        source=vector["source"],
        started_at=instant(vector["started_at"]),
        ended_at=instant(vector["ended_at"]),
        duration_min=vector["duration_min"],
        completed_set_seconds=vector["completed_set_seconds"],
    )
    assert (actual is not None) == vector["available"]
    assert (actual if actual is not None else 0) == vector["seconds"]
    if "pace" in vector:
        # Display rounding is HALF-UP, as in the client formatters.
        pace = math.floor(actual / (vector["distance_m"] / 1000) + 0.5)
        assert f"{pace // 60}:{pace % 60:02d} /km" == vector["pace"]


def test_workout_seconds_vectors_match_all_four_suites():
    root = Path(__file__).resolve().parents[1]
    paths = [
        "web/src/lib/workouts.test.ts",
        "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
        "ios/DossierMDTests/TwinLogicTests.swift",
        "tests/test_report_builder.py",
    ]
    blocks = []
    for path in paths:
        source = (root / path).read_bytes()
        block = source.split(b"WORKOUT_SECONDS_VECTORS_V1_BEGIN\n", 1)[1].split(
            b"\nWORKOUT_SECONDS_VECTORS_V1_END", 1
        )[0]
        assert len(json.loads(block)) == 24, path
        blocks.append(block)
    assert all(block == blocks[0] for block in blocks[1:])


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf"), "bad", -0.000001])
def test_report_duration_skips_invalid_numbers(invalid):
    assert (
        report_share.session_duration_seconds(
            moving_seconds=invalid,
            source="strava",
            started_at=None,
            ended_at=None,
            duration_min=invalid,
            completed_set_seconds=1950,
        )
        == 1950
    )
    assert (
        report_share.session_duration_seconds(
            moving_seconds=None,
            source="manual",
            started_at=None,
            ended_at=None,
            duration_min=invalid,
            completed_set_seconds=invalid,
        )
        is None
    )


@pytest.mark.asyncio
async def test_report_preserves_manual_seconds(client):
    token, fid, member = await _ctx(client, "report-seconds@example.com")
    start = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=2)
    created = await client.post(
        f"/families/{fid}/workout-sessions",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": start.date().isoformat(),
            "activity_type": "running",
            "started_at": start.isoformat(),
            "ended_at": (start + datetime.timedelta(seconds=1950.25)).isoformat(),
            "duration_min": 40,
            "exercises": [],
        },
    )
    assert created.status_code == 201, created.text
    response = await client.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "exercise"},
    )
    assert response.status_code == 200, response.text
    row = response.json()["exercise"][0]
    assert row["duration_seconds"] == 1950.25
    assert row["duration_minutes"] == 33
    assert isinstance(row["duration_minutes"], int)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, moving, minutes, span, sets, seconds, legacy, distance",
    [
        ("route conflict", 1950, 40, 3600, [], 1950, 33, 5.2004),
        ("route only", 1950, None, None, [], 1950, 33, 5.2004),
        ("route zero", 0, 40, 3600, [], 0, 0, 5.2004),
        ("fractional", None, 32.5, None, [], 1950, 33, 5.2004),
        (
            "completed sets",
            None,
            None,
            None,
            [
                {"duration_seconds": 1900, "distance_m": 5000, "set_type": "warmup"},
                {"duration_seconds": 50, "distance_m": 200.4},
                {"duration_seconds": 900, "distance_m": 1000, "completed": False},
            ],
            1950,
            33,
            5.2004,
        ),
        ("subminute", None, None, 29.75, [], 29.75, 0, 5.2004),
        ("missing", None, None, None, [], None, None, 5.2004),
    ],
)
async def test_report_duration_sources_and_exact_distance(
    client, case, moving, minutes, span, sets, seconds, legacy, distance
):
    token, fid, member = await _ctx(client, "report-sources@example.com")
    start = datetime.datetime.now(datetime.UTC).replace(microsecond=0) - datetime.timedelta(hours=2)
    created = await client.post(
        f"/families/{fid}/workout-sessions",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": start.date().isoformat(),
            "activity_type": "running",
            "started_at": start.isoformat() if span is not None else None,
            "ended_at": (start + datetime.timedelta(seconds=span)).isoformat()
            if span is not None
            else None,
            "duration_min": minutes,
            "exercises": [{"name": "Run", "measurement_type": "distance_duration", "sets": sets}]
            if sets
            else [],
        },
    )
    assert created.status_code == 201, created.text
    # Route summaries are derived response fields, so seed them in the DB, never the create body.
    async with db.SessionLocal() as session:
        workout = await session.get(WorkoutSession, uuid.UUID(created.json()["id"]))
        workout.moving_seconds = moving
        workout.total_distance_m = 9999 if sets else 5200.4
        await session.commit()
    response = await client.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "exercise"},
    )
    assert response.status_code == 200, response.text
    row = response.json()["exercise"][0]
    assert row["duration_seconds"] == seconds, case
    assert row["duration_minutes"] == legacy, case
    assert row["duration_minutes"] is None or isinstance(row["duration_minutes"], int)
    assert row["distance_km"] == pytest.approx(distance)


@pytest.mark.asyncio
async def test_report_ignores_invalid_completed_duration_sets(client):
    token, fid, member = await _ctx(client, "report-invalid-sets@example.com")
    created = await client.post(
        f"/families/{fid}/workout-sessions",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": datetime.date.today().isoformat(),
            "activity_type": "running",
            "exercises": [
                {
                    "name": "Run",
                    "measurement_type": "distance_duration",
                    "sets": [{"duration_seconds": value} for value in [1900, 50, 1, 1, 1, 1]],
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    async with db.SessionLocal() as session:
        sets = list(
            (
                await session.execute(
                    select(WorkoutSet)
                    .join(WorkoutExercise)
                    .where(WorkoutExercise.session_id == uuid.UUID(created.json()["id"]))
                    .order_by(WorkoutSet.position)
                )
            ).scalars()
        )
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.worker("test"), reason="seed invalid duration sets"
        ) as cipher:
            for row, value in zip(sets[2:], [float("nan"), float("inf"), -10, "bad"], strict=True):
                row.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({"duration_seconds": value}),
                    context=row.aad_context("payload_ciphertext"),
                )
        await session.commit()
    response = await client.get(
        f"/families/{fid}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "exercise"},
    )
    assert response.status_code == 200, response.text
    row = response.json()["exercise"][0]
    assert row["duration_seconds"] == 1950
    assert row["duration_minutes"] == 33
    assert row["exercises"][0]["sets"] == ["31:40", "0:50"]


@pytest.mark.asyncio
async def test_clinical_template_and_schedule_names_never_enter_audit(client):
    token, family, member = await _ctx(client, "bounded-report@example.com")
    headers = _auth(token)
    base = f"/families/{family}"
    template = await reviewed_template(
        client,
        family,
        {"member_id": member, "name": "CLINICAL_TEMPLATE_SENTINEL", "sections": ["labs"]},
        headers,
    )
    assert template.status_code == 201
    template_id = template.json()["id"]
    assert template.json()["name"] == "CLINICAL_TEMPLATE_SENTINEL"
    changed = await client.patch(
        base + "/report-templates/" + template_id,
        headers=headers,
        json={"name": "CLINICAL_UPDATED_SENTINEL"},
    )
    assert changed.status_code == 200 and changed.json()["name"] == "CLINICAL_UPDATED_SENTINEL"
    schedule = await client.post(
        base + "/report-schedules",
        headers=headers,
        json={
            "template_id": template_id,
            "recipient_email": "clinic@example.org",
            "cadence": "weekly",
        },
    )
    assert schedule.status_code == 201
    schedule_id = schedule.json()["id"]
    changed = await client.patch(
        base + "/report-schedules/" + schedule_id, headers=headers, json={"cadence": "monthly"}
    )
    assert changed.status_code == 200
    assert (
        await client.delete(base + "/report-schedules/" + schedule_id, headers=headers)
    ).status_code == 204
    assert (
        await client.delete(base + "/report-templates/" + template_id, headers=headers)
    ).status_code == 204
    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.family_id == uuid.UUID(family))))
            .scalars()
            .all()
        )
        selected = [
            r for r in rows if r.action.value.startswith(("report_template_", "report_schedule_"))
        ]
        assert len(selected) == 6
        for row in selected:
            assert row.reason == "Action recorded."
            assert row.resource == (
                schedule_id if row.action.value.startswith("report_schedule_") else template_id
            )
            assert {member, template_id} <= set(row.evidence_ids)


@pytest.mark.asyncio
async def test_shared_report_stays_private_after_named_self_search(client, monkeypatch):
    from tests.regimen_search_cases import (
        assert_private_absent,
        forbid_private_decrypt,
        make_egress_case,
    )

    case = await make_egress_case(client)
    created = await mint_report_link(
        client, case.family, case.member, {"sections": ["supplements"]}, _auth(case.token)
    )
    assert created.status_code == 201, created.text
    link = created.json()
    assert link["password"]
    token = link_token(link["url"])
    attempts = forbid_private_decrypt(monkeypatch, case)
    response = await report_content(client, token, password=link["password"])
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    assert "Zinnia sentinel public" in response.text
    assert_private_absent(response.text)
    assert attempts == []


async def test_manual_only_report_keeps_in_bed_fallback_separate(client):
    from tests.test_sleep import _night

    token, family, member = await _ctx(client, "sleep-report-fallback@example.com")
    r = await client.post(
        f"/families/{family}/sleep-entries",
        headers=_auth(token),
        json=_night(member, latency_min=60, awakenings=4),
    )
    assert r.status_code == 201, r.text
    r = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "sleep", "window_days": 30},
    )
    assert r.status_code == 200, r.text
    s = r.json()["sleep"]
    assert s["nights_logged"] == 1 and s["eligible_nights"] == 0
    assert s["avg_duration_min"] is None
    assert (s["avg_in_bed_min"], s["in_bed_nights"]) == (480, 1)
    assert s["nights"][0]["duration_basis"] == "unknown"
    assert s["nights"][0]["in_bed_min"] == 480


async def test_sleep_report_rounds_half_away_from_zero_like_the_offline_report(client, monkeypatch):
    """``round`` is half-to-even, so 450.5 minutes read 450 live and
    451 in the offline viewer. Same vector: viewer/src/data/report.test.ts."""
    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.services import report_share

    token, family, member = await _ctx(client, "sleep-report-rounding@example.com")
    fid = uuid.UUID(family)
    monkeypatch.setattr(
        report_share, "_now", lambda: datetime.datetime(2026, 7, 21, tzinfo=datetime.UTC)
    )
    # (asleep basis, asleep, wake minute after 08:00, quality): asleep mean 450.5, in-bed
    # mean 480.5, quality mean 3.25.
    rows = [("device", 450, 0, 3), ("device", 451, 1, 3), (None, 480, 0, 3), (None, 481, 1, 4)]
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("sleep-report-test"), reason="report fixture"
        ) as cipher:
            for i, (basis, asleep, extra, quality) in enumerate(rows):
                day = datetime.date(2026, 7, 20) - datetime.timedelta(days=i)
                p = {
                    "sleep_start": f"{day}T00:00:00Z",
                    "sleep_end": f"{day}T08:{extra:02d}:00Z",
                    "duration_min": asleep,
                    "quality": quality,
                }
                if basis:
                    p["duration_basis"] = basis
                e = SleepEntry(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=uuid.UUID(member),
                    night_of=day,
                    source=ObservationSource.device,
                    payload_ciphertext=b"",
                )
                e.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(p), context=e.aad_context("payload_ciphertext")
                )
                session.add(e)
        await session.commit()
    r = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "sleep", "window_days": 30},
    )
    assert r.status_code == 200, r.text
    s = r.json()["sleep"]
    assert (s["avg_duration_min"], s["avg_in_bed_min"], s["avg_quality"]) == (451, 481, 3.3)
    assert (s["eligible_nights"], s["in_bed_nights"]) == (2, 4)


async def test_sleep_report_counts_full_window_and_preserves_inconsistent_and_legacy_rows(
    client, monkeypatch
):
    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry
    from app.services import report_share

    token, family, member = await _ctx(client, "sleep-report-mixed@example.com")
    fid = uuid.UUID(family)
    monkeypatch.setattr(
        report_share, "_now", lambda: datetime.datetime(2026, 7, 21, tzinfo=datetime.UTC)
    )
    # Beyond the 31-row table cap: means and eligible counts include the oldest rows.
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("sleep-report-test"), reason="report fixture"
        ) as cipher:
            for i in range(35):
                day = datetime.date(2026, 7, 21) - datetime.timedelta(days=i)
                p = {
                    "sleep_start": f"{day}T00:00:00Z",
                    "sleep_end": f"{day}T08:00:00Z",
                    "duration_min": 480,
                    "quality": 4,
                }
                if i == 0:
                    p.update(duration_min=600, duration_basis="device")
                elif i == 33:
                    p.update(duration_min=420, duration_basis="reported")
                elif i == 34:
                    p.update(duration_min=390, duration_basis="device")
                e = SleepEntry(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=uuid.UUID(member),
                    night_of=day,
                    source=ObservationSource.device,
                    payload_ciphertext=b"",
                )
                e.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(p), context=e.aad_context("payload_ciphertext")
                )
                session.add(e)
        await session.commit()
    r = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "sleep", "window_days": 90},
    )
    assert r.status_code == 200, r.text
    s = r.json()["sleep"]
    assert (s["nights_logged"], s["eligible_nights"], s["avg_duration_min"]) == (35, 2, 405)
    assert (s["in_bed_nights"], s["avg_in_bed_min"]) == (35, 480)
    assert len(s["nights"]) == 31
    assert (
        s["nights"][0]["duration_min"],
        s["nights"][0]["duration_basis"],
        s["nights"][0]["in_bed_min"],
    ) == (600, "device", 480)
    assert (s["nights"][1]["duration_min"], s["nights"][1]["legacy_duration_min"]) == (None, 480)


async def test_sleep_public_report_keeps_password_no_store_and_private_record_boundary(client):
    from tests.test_sleep import _night

    token, family, member = await _ctx(client, "sleep-report-public@example.com")
    created = await client.post(
        f"/families/{family}/sleep-entries",
        headers=_auth(token),
        json=_night(member, duration_min=420),
    )
    assert created.status_code == 201, created.text
    private = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Private unrelated condition",
            "exclude_from_processing": True,
        },
    )
    assert private.status_code == 201, private.text
    response = await mint_report_link(
        client,
        family,
        member,
        {"sections": ["sleep", "records"], "password_protect": True, "window_days": 30},
        _auth(token),
    )
    assert response.status_code == 201, response.text
    link = response.json()
    raw = link_token(link["url"])
    refused = await report_content(client, raw)
    assert refused.status_code == 401
    view = await report_content(client, raw, password=link["password"])
    assert view.status_code == 200, view.text
    assert "no-store" in view.headers["cache-control"]
    s = view.json()["sleep"]
    assert (s["avg_duration_min"], s["eligible_nights"], s["avg_in_bed_min"]) == (420, 1, 480)
    assert s["nights"][0]["duration_basis"] == "reported"
    assert view.json()["records"] == []
    assert "Private unrelated condition" not in view.text


@pytest.mark.parametrize(
    "day,start,end,span",
    [
        ("2025-03-30", "2025-03-29T23:00:00+00:00", "2025-03-30T07:00:00+01:00", 420),
        ("2025-10-26", "2025-10-25T23:00:00+01:00", "2025-10-26T07:00:00+00:00", 540),
        ("2025-07-02", "2025-07-01T23:00:00+05:45", "2025-07-02T07:00:00+05:45", 480),
    ],
)
async def test_sleep_interval_report_archive_and_shards_agree_across_zones(
    client, monkeypatch, day, start, end, span
):
    import io
    import zipfile

    from app.services import report_share
    from tests.test_viewer_emit import shard_payload

    token, family, member = await _ctx(client, f"sleep-egress-{day}@example.com")
    monkeypatch.setattr(
        report_share, "_now", lambda: datetime.datetime(2025, 10, 27, tzinfo=datetime.UTC)
    )
    response = await client.post(
        f"/families/{family}/sleep-entries",
        headers=_auth(token),
        json={
            "member_id": member,
            "night_of": day,
            "sleep_start": start,
            "sleep_end": end,
            "latency_min": 60,
            "awakenings": 4,
        },
    )
    assert response.status_code == 201, response.text
    assert (
        response.json()["duration_basis"],
        response.json()["duration_min"],
        response.json()["in_bed_min"],
    ) == ("unknown", None, span)
    report = await client.get(
        f"/families/{family}/members/{member}/report",
        headers=_auth(token),
        params={"sections": "sleep", "window_days": 365},
    )
    assert report.status_code == 200, report.text
    summary = report.json()["sleep"]
    assert (
        summary["avg_duration_min"],
        summary["eligible_nights"],
        summary["avg_in_bed_min"],
        summary["in_bed_nights"],
    ) == (None, 0, span, 1)
    from tests.recent_auth_cases import proof_headers

    archive = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        readable = json.loads(z.read("data/sleep_entries.json"))[0]
        name = next(n for n in z.namelist() if n.startswith("viewer/data/sleep_entries-"))
        shard = shard_payload(z.read(name).decode(), "sleep_entries", 0)["rows"][0]
    for row in (readable, shard):
        assert (row["duration_basis"], row["duration_min"], row["in_bed_min"]) == (
            "unknown",
            None,
            span,
        )
        assert row["latency_min"] == 60 and row["awakenings"] == 4


# --- Food-only nutrient reference metadata ---------------------------------


def _freeze_report_clock(monkeypatch) -> None:
    from app.services import capabilities

    frozen = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(report_share, "_now", lambda: frozen)
    # A link minted on this clock is opened on it too (the handle is bounded by its expiry).
    monkeypatch.setattr(capabilities, "_now", lambda: frozen)


@pytest.mark.asyncio
async def test_report_food_scope_excludes_private_regimen_influence(client, monkeypatch):
    from tests.nutrient_cases import PRIVATE_SENTINEL, seed_nutrient_food_case

    _freeze_report_clock(monkeypatch)
    token, fid, member_id = await seed_nutrient_food_case(client, private_supplement=True)
    response = await client.get(
        f"/families/{fid}/members/{member_id}/report",
        params={"sections": "nutrition", "window_days": 14},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    days = response.json()["nutrition"]
    item = next(day for day in days if day["day"] == "2026-10-16")
    meta = item["nutrient_interpretation"]
    assert meta["basis"] == "food_only"
    assert meta["complete"] is True
    assert meta["reference_version"] == "nih-fnb-adult-ul-2026-10-16-v1"
    assert meta["days"][0]["nutrients"]["vitamin_d_iu"] == 5000
    assert meta["days"][0]["nutrients"]["magnesium_mg"] == 1000
    assert meta["days"][0]["assessments"]["vitamin_d_iu"]["status"] == "not_assessable"
    assert meta["days"][0]["assessments"]["vitamin_d_iu"]["reason"] == "person_unknown"
    assert "90000" not in json.dumps(meta)
    assert PRIVATE_SENTINEL not in response.text
    # The legacy macro totals are unchanged.
    assert item["total_calories"] == 300


@pytest.mark.asyncio
async def test_food_metadata_is_identical_with_or_without_a_private_regimen(client, monkeypatch):
    from tests.nutrient_cases import seed_nutrient_food_case

    _freeze_report_clock(monkeypatch)
    plain = await seed_nutrient_food_case(client, email="nutrient-plain@example.com")
    private = await seed_nutrient_food_case(
        client, private_supplement=True, email="nutrient-private@example.com"
    )

    async def meta(case):
        token, fid, member_id = case
        r = await client.get(
            f"/families/{fid}/members/{member_id}/report",
            params={"sections": "profile,nutrition", "window_days": 14},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        return [d["nutrient_interpretation"] for d in r.json()["nutrition"]]

    assert await meta(plain) == await meta(private)


@pytest.mark.asyncio
async def test_public_report_carries_the_same_food_only_metadata(client, monkeypatch):
    from tests.nutrient_cases import PRIVATE_SENTINEL, seed_nutrient_food_case

    _freeze_report_clock(monkeypatch)
    token, fid, member_id = await seed_nutrient_food_case(
        client, private_supplement=True, email="nutrient-public@example.com"
    )
    owner = await client.get(
        f"/families/{fid}/members/{member_id}/report",
        params={"sections": "nutrition", "window_days": 14},
        headers={"Authorization": f"Bearer {token}"},
    )
    created = await mint_report_link(
        client,
        fid,
        member_id,
        {"sections": ["nutrition"], "password_protect": True, "window_days": 14},
        {"Authorization": f"Bearer {token}"},
    )
    assert created.status_code == 201, created.text
    link = created.json()
    view = await report_content(client, link_token(link["url"]), password=link["password"])
    assert view.status_code == 200, view.text
    assert "no-store" in view.headers["cache-control"]
    public_meta = [d["nutrient_interpretation"] for d in view.json()["nutrition"]]
    assert public_meta == [d["nutrient_interpretation"] for d in owner.json()["nutrition"]]
    assert PRIVATE_SENTINEL not in view.text
    assert "90000" not in view.text


def test_explicit_adult_comparison_of_a_returned_day_is_local_and_pure():
    from app.services.nutrient_interpretation import food_interpretation, nutrient_upper_limit

    meta = food_interpretation(
        {datetime.date(2026, 10, 16): {"vitamin_d_iu": 5000.0, "magnesium_mg": 1000.0}},
        keys=["vitamin_d_iu", "magnesium_mg", "vitamin_b12_ug"],
        complete=True,
    )
    day = meta["days"][0]
    adult = {"as_of": day["day"], "birth_date": "1980-01-02", "birth_year": None}
    adult["population"] = "general_adult"
    evidence = {
        "food": day["nutrients"],
        "recorded_supplements": {},
        "planned_supplements": {},
        "unquantified_doses": 0,
        "complete": meta["complete"],
        "planned_complete": meta["complete"],
    }
    assert nutrient_upper_limit("vitamin_d_iu", adult, evidence, "food_only")["status"] == "above"
    magnesium = nutrient_upper_limit("magnesium_mg", adult, evidence, "food_only")
    assert magnesium["reason"] == "source_scope_missing"
    # An undeclared nutrient is not a complete zero.
    assert "vitamin_b12_ug" not in day["nutrients"]
    assert day["assessments"]["vitamin_b12_ug"]["reason"] == "person_unknown"


async def _food_report_day(client, token, fid, member_id, day: str) -> dict:
    response = await client.get(
        f"/families/{fid}/members/{member_id}/report",
        params={"sections": "nutrition", "window_days": 14},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    return next(d for d in response.json()["nutrition"] if d["day"] == day)


async def _log_food(client, token, fid, member_id, day: str, nutrients: dict) -> str:
    r = await client.post(
        f"/families/{fid}/food-entries",
        json={
            "member_id": member_id,
            "logged_on": day,
            "meal": "lunch",
            "name": "Food",
            "nutrients": {"calories": 100, **nutrients},
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_a_corrupt_or_negative_food_row_makes_the_day_incomplete(client, monkeypatch):
    from app.models.nutrition import FoodEntry

    _freeze_report_clock(monkeypatch)
    token, fid, member_id = await _ctx(client, "nutrient-incomplete@example.com")
    # (a) a row whose ciphertext cannot be read
    await _log_food(client, token, fid, member_id, "2026-10-15", {"vitamin_d_iu": 1000})
    corrupt = await _log_food(client, token, fid, member_id, "2026-10-15", {"vitamin_d_iu": 900})
    async with db.SessionLocal() as session:
        row = await session.get(FoodEntry, uuid.UUID(corrupt))
        row.payload_ciphertext = b"not-a-valid-ciphertext"
        await session.commit()
    day = await _food_report_day(client, token, fid, member_id, "2026-10-15")
    assert day["nutrient_interpretation"]["complete"] is False
    # (b) a negative micronutrient
    await _log_food(client, token, fid, member_id, "2026-10-16", {"vitamin_c_mg": 2100})
    await _log_food(client, token, fid, member_id, "2026-10-16", {"vitamin_c_mg": -200})
    day = await _food_report_day(client, token, fid, member_id, "2026-10-16")
    meta = day["nutrient_interpretation"]
    assert meta["complete"] is False
    assert meta["days"][0]["nutrients"]["vitamin_c_mg"] == 2100


@pytest.mark.asyncio
async def test_same_day_fractional_micros_are_summed_unrounded(client, monkeypatch):
    _freeze_report_clock(monkeypatch)
    token, fid, member_id = await _ctx(client, "nutrient-fraction@example.com")
    await _log_food(client, token, fid, member_id, "2026-10-16", {"iron_mg": 0.1})
    await _log_food(client, token, fid, member_id, "2026-10-16", {"iron_mg": 0.2})
    day = await _food_report_day(client, token, fid, member_id, "2026-10-16")
    meta = day["nutrient_interpretation"]
    assert meta["complete"] is True
    assert meta["days"][0]["nutrients"]["iron_mg"] == 0.1 + 0.2  # 0.30000000000000004


@pytest.mark.asyncio
async def test_another_family_cannot_read_the_food_metadata(client, monkeypatch):
    from tests.nutrient_cases import seed_nutrient_food_case

    _freeze_report_clock(monkeypatch)
    _, fid, member_id = await seed_nutrient_food_case(client, email="nutrient-owner@example.com")
    stranger, _, _ = await _ctx(client, "nutrient-stranger@example.com")
    response = await client.get(
        f"/families/{fid}/members/{member_id}/report",
        params={"sections": "nutrition", "window_days": 14},
        headers={"Authorization": f"Bearer {stranger}"},
    )
    assert response.status_code in (403, 404), response.text
    assert "nutrient_interpretation" not in response.text
