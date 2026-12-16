"""Critical paths: tracking-B domains — exercise/workouts, assessments, menstrual
cycle, pregnancy, newborn care, and treatment cycles.

One happy path per feature (register → act → observe the core effect); deep edge
cases live in the per-feature test_*.py. Cycle/pregnancy/newborn are feature-flag
gated but flags default ON in this harness, so no path is skipped.
"""

from __future__ import annotations

import datetime

import pytest

from tests.integration.helpers import add_member, enable_flag, register


def _today() -> str:
    return datetime.date.today().isoformat()


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


@pytest.mark.asyncio
async def test_workout_session_and_goal(client):
    """exercise.py: log a nested session (session→exercise→set) → it lists; set a weekly goal."""
    ctx = await register(client, "trackb-exercise@example.com")
    created = await client.post(
        f"/families/{ctx.family_id}/workout-sessions",
        json={
            "member_id": ctx.self_member_id,
            "performed_on": _today(),
            "activity_type": "strength_training",
            "title": "Push day",
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [{"set_type": "working", "weight": 60, "reps": 5}],
                }
            ],
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    out = created.json()
    assert out["title"] == "Push day"
    assert out["exercises"][0]["name"] == "Bench Press"
    assert out["exercises"][0]["sets"][0]["reps"] == 5

    listed = await client.get(
        f"/families/{ctx.family_id}/workout-sessions",
        params={"member_id": ctx.self_member_id},
        headers=ctx.h,
    )
    assert listed.status_code == 200, listed.text
    assert any(s["id"] == out["id"] for s in listed.json())

    goal = await client.put(
        f"/families/{ctx.family_id}/workout-goal",
        params={"member_id": ctx.self_member_id},
        json={"weekly_sessions_target": 4, "weekly_active_minutes_target": 200},
        headers=ctx.h,
    )
    assert goal.status_code == 200, goal.text
    assert goal.json()["weekly_sessions_target"] == 4


@pytest.mark.asyncio
async def test_assessment_scored_and_listed(client):
    """assessments.py: fetch the catalog → submit PHQ-9 → server scores it → it lists."""
    ctx = await register(client, "trackb-assess@example.com")
    catalog = (
        await client.get(f"/families/{ctx.family_id}/questionnaire-catalog", headers=ctx.h)
    ).json()["questionnaires"]
    phq9 = next(q for q in catalog if q["key"] == "phq9")
    answers = {q["id"]: 1 for q in phq9["questions"]}  # all "several days" → 9 → mild

    created = await client.post(
        f"/families/{ctx.family_id}/assessments",
        json={
            "member_id": ctx.self_member_id,
            "questionnaire_key": "phq9",
            "taken_on": _today(),
            "answers": answers,
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    # Scoring is authoritative server-side.
    assert body["score"] == 9 and body["max_score"] == 27
    assert body["band_severity"] == "low" and body["interpretation"] == "Mild depression"
    # Answering EVERY item "several days" endorses item 9 too, so the rendered severity is
    # escalated above the band's.
    assert body["severity"] == "high"
    assert [f["question_id"] for f in body["flags"]] == ["q9"]

    listed = await client.get(
        f"/families/{ctx.family_id}/assessments",
        params={"member_id": ctx.self_member_id},
        headers=ctx.h,
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1 and listed.json()[0]["answers"] == answers


@pytest.mark.asyncio
async def test_cycle_log_and_list(client):
    """cycle.py: log a menstrual-cycle day → it lists decrypted through the boundary."""
    ctx = await register(client, "trackb-cycle@example.com")
    r = await client.post(
        f"/families/{ctx.family_id}/cycle-logs",
        json={
            "member_id": ctx.self_member_id,
            "logged_on": _today(),
            "flow": "medium",
            "symptoms": ["cramps", "headache"],
            "mood": "tired",
            "notes": "day 1",
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["flow"] == "medium"

    logs = await client.get(
        f"/families/{ctx.family_id}/cycle-logs",
        params={"member_id": ctx.self_member_id},
        headers=ctx.h,
    )
    assert logs.status_code == 200, logs.text
    assert len(logs.json()) == 1
    assert logs.json()[0]["notes"] == "day 1"
    assert set(logs.json()[0]["symptoms"]) == {"cramps", "headache"}


@pytest.mark.asyncio
async def test_pregnancy_create_log_and_read(client):
    """pregnancy.py: create a pregnancy → log a kick session → read both back."""
    ctx = await register(client, "trackb-preg@example.com")
    due = (datetime.date.today() + datetime.timedelta(days=120)).isoformat()
    preg = await client.post(
        f"/families/{ctx.family_id}/pregnancies",
        json={
            "member_id": ctx.self_member_id,
            "due_date": due,
            "notes": "first ultrasound at 12w",
        },
        headers=ctx.h,
    )
    assert preg.status_code == 201, preg.text
    pid = preg.json()["id"]
    assert preg.json()["active"] is True and preg.json()["notes"] == "first ultrasound at 12w"

    now = _now()
    log = await client.post(
        f"/families/{ctx.family_id}/pregnancy-logs",
        json={
            "pregnancy_id": pid,
            "kind": "kick_session",
            "started_at": now.isoformat(),
            "ended_at": (now + datetime.timedelta(minutes=20)).isoformat(),
            "count": 10,
        },
        headers=ctx.h,
    )
    assert log.status_code == 201, log.text
    assert log.json()["count"] == 10 and log.json()["kind"] == "kick_session"

    # Read the pregnancy (Tier-1 note round-trips) and its logs.
    pregs = await client.get(
        f"/families/{ctx.family_id}/pregnancies",
        params={"member_id": ctx.self_member_id},
        headers=ctx.h,
    )
    assert pregs.status_code == 200 and len(pregs.json()) == 1
    logs = await client.get(
        f"/families/{ctx.family_id}/pregnancy-logs",
        params={"pregnancy_id": pid},
        headers=ctx.h,
    )
    assert logs.status_code == 200 and len(logs.json()) == 1


@pytest.mark.asyncio
async def test_newborn_log_and_list(client):
    """newborn.py: log a feed for the baby → it lists decrypted through the boundary."""
    ctx = await register(client, "trackb-newborn@example.com")
    baby = await add_member(client, ctx, "Baby")
    now = _now()
    r = await client.post(
        f"/families/{ctx.family_id}/newborn-logs",
        json={
            "member_id": baby,
            "kind": "bottle",
            "started_at": now.isoformat(),
            "ended_at": (now + datetime.timedelta(minutes=15)).isoformat(),
            "volume_ml": 90,
            "notes": "took it well",
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "bottle" and r.json()["volume_ml"] == 90

    logs = await client.get(
        f"/families/{ctx.family_id}/newborn-logs",
        params={"member_id": baby},
        headers=ctx.h,
    )
    assert logs.status_code == 200, logs.text
    assert len(logs.json()) == 1
    assert logs.json()[0]["notes"] == "took it well"


@pytest.mark.asyncio
async def test_treatment_cycle_create_and_read(client):
    """treatment.py: create a treatment cycle → read its status (regimen decrypted)."""
    ctx = await register(client, "trackb-treatment@example.com")
    await enable_flag("treatments")
    created = await client.post(
        f"/families/{ctx.family_id}/treatment-cycles",
        json={
            "member_id": ctx.self_member_id,
            "started_on": _today(),
            "cycle_length_days": 21,
            "cycles_planned": 6,
            "regimen": "FOLFOX",
            "notes": "port placed",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    out = created.json()
    assert out["status"] == "active" and out["regimen"] == "FOLFOX"

    listed = await client.get(
        f"/families/{ctx.family_id}/treatment-cycles",
        params={"member_id": ctx.self_member_id},
        headers=ctx.h,
    )
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0]["status"] == "active"
    assert listed.json()[0]["cycle_length_days"] == 21
    assert listed.json()[0]["regimen"] == "FOLFOX"
    assert listed.json()[0]["reminders_event_id"] is None


async def test_treatment_reminder_lifecycle(client):
    """treatment.py: arm infusion reminders → the series exists and points forward → stopping
    the treatment cancels it.

    This is the feature's real critical path, not an edge case: a cycle-based regimen exists
    to be *reminded about*, and the whole lifecycle (anchor, idempotency, cancel-on-stop) is
    server-owned since the 2026-08-25 audit.
    """
    ctx = await register(client, "trackb-treatment-reminders@example.com")
    await enable_flag("treatments")
    start = datetime.date.today() - datetime.timedelta(days=30)
    created = await client.post(
        f"/families/{ctx.family_id}/treatment-cycles",
        json={
            "member_id": ctx.self_member_id,
            "started_on": start.isoformat(),
            "cycle_length_days": 14,
            "cycles_planned": 6,
            "regimen": "R-CHOP",
        },
        headers=ctx.h,
    )
    assert created.status_code == 201, created.text
    cycle_id = created.json()["id"]
    url = f"/families/{ctx.family_id}/treatment-cycles/{cycle_id}/reminders"

    armed = await client.post(url, headers=ctx.h)
    assert armed.status_code == 201, armed.text
    assert armed.json()["reminders_event_id"] is not None

    events = await client.get(
        f"/families/{ctx.family_id}/events", params={"start": "1900-01-01"}, headers=ctx.h
    )
    series = [e for e in events.json() if e["event_type"] == "treatment"]
    assert len(series) == 1, "one series per cycle"
    assert datetime.date.fromisoformat(series[0]["scheduled_for"]) >= datetime.date.today(), (
        "a reminder anchored in the past renders as an overdue treatment"
    )
    assert series[0]["recurrence_interval"] == 14

    stopped = await client.patch(
        f"/families/{ctx.family_id}/treatment-cycles/{cycle_id}",
        json={"status": "stopped"},
        headers=ctx.h,
    )
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["reminders_event_id"] is None
    events = await client.get(
        f"/families/{ctx.family_id}/events", params={"start": "1900-01-01"}, headers=ctx.h
    )
    assert not [e for e in events.json() if e["event_type"] == "treatment"], (
        "a stopped treatment must stop telling the patient to turn up"
    )
