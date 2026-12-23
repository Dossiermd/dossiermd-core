"""Menstrual cycle tracking: log/upsert a day, list, round-trip the encrypted details, delete."""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

pytestmark = pytest.mark.usefixtures("enforced_mode")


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


def _day(offset: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()


async def _preference_for_patch(client):
    token, unit_id, member_id = await _ctx(client, "cycle-pref-patch@example.com")
    url = f"/families/{unit_id}/cycle-preference?member_id={member_id}"
    response = await client.put(
        url,
        json={
            "expected_cycle_length": 30,
            "expected_period_length": 6,
            "suppresses_ovulation": True,
        },
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    return token, url, member_id, response.json()


async def test_cycle_preference_patch_rejects_required_null_without_writing(client):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.cycle_preference import CyclePreference

    token, url, member_id, preference = await _preference_for_patch(client)
    query = select(CyclePreference.__table__).where(
        CyclePreference.member_id == uuid.UUID(member_id)
    )
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.patch(
            url,
            json={"suppresses_ovulation": None, "expected_cycle_length": 35},
            headers=_auth(token),
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", "suppresses_ovulation"]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    assert (await client.get(url, headers=_auth(token))).json() == preference
    omitted = await client.patch(url, json={}, headers=_auth(token))
    assert omitted.status_code == 200, omitted.text
    assert omitted.json() == preference
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    response = await client.patch(url, json={"suppresses_ovulation": False}, headers=_auth(token))
    assert response.status_code == 200, response.text
    assert response.json() == {**preference, "suppresses_ovulation": False}


@pytest.mark.parametrize("field", ["expected_cycle_length", "expected_period_length"])
async def test_cycle_preference_patch_null_clears_nullable_field(client, field):
    token, url, _, preference = await _preference_for_patch(client)
    response = await client.patch(url, json={field: None}, headers=_auth(token))
    assert response.status_code == 200, response.text
    expected = {**preference, field: None}
    assert response.json() == expected
    assert (await client.get(url, headers=_auth(token))).json() == expected


async def test_log_list_and_decrypt(client):
    token, unit, me = await _ctx(client, "cycle@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={
            "member_id": me,
            "logged_on": _day(0),
            "flow": "medium",
            "symptoms": ["cramps", "headache"],
            "mood": "tired",
            "notes": "day 1",
            "bbt": 36.6,
            "lh_test": "positive",
            "cervical_mucus": "eggwhite",
            "sexual_activity": "unprotected",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["flow"] == "medium"
    assert set(body["symptoms"]) == {"cramps", "headache"}
    assert body["bbt"] == 36.6 and body["lh_test"] == "positive"

    # Listed back decrypted (Tier-1 round-trip through the boundary).
    logs = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    assert len(logs) == 1
    assert logs[0]["flow"] == "medium"
    assert logs[0]["notes"] == "day 1"
    # The fertility-awareness fields round-trip too (all Tier-1).
    assert logs[0]["bbt"] == 36.6
    assert logs[0]["cervical_mucus"] == "eggwhite"
    assert logs[0]["sexual_activity"] == "unprotected"


async def test_cycle_in_clinician_report(client):
    """The clinician report assembles a cycle summary (avg cycle/period length, regularity,
    period starts, frequent symptoms) — cycle as part of the shareable medical record."""
    token, unit, me = await _ctx(client, "cycrep@example.com")
    h = _auth(token)
    # Three period starts 28 days apart (two complete cycles), 4-day periods + symptoms.
    for d in (-56, -55, -54, -53, -28, -27, -26, -25, 0):
        await client.post(
            f"/families/{unit}/cycle-logs",
            json={"member_id": me, "logged_on": _day(d), "flow": "medium", "symptoms": ["cramps"]},
            headers=h,
        )
    link = (
        await mint_report_link(
            client, unit, me, {"sections": ["cycle"], "password_protect": False}, h
        )
    ).json()
    tok = link_token(link["url"])
    report = (await report_content(client, tok)).json()
    assert "cycle" in report["sections"]
    c = report["cycle"]
    assert c["logged_days"] == 9
    assert c["avg_cycle_length"] == 28
    assert c["regularity"] == "regular"
    assert c["last_period_start"] == _day(0)
    assert "cramps" in c["recent_symptoms"]


async def test_relogging_same_day_upserts(client):
    token, unit, me = await _ctx(client, "upsert@example.com")
    h = _auth(token)
    revision = None
    for flow in ("light", "heavy"):
        r = await client.post(
            f"/families/{unit}/cycle-logs",
            json={
                "member_id": me,
                "logged_on": _day(-1),
                "flow": flow,
                "symptoms": [],
                "expected_updated_at": revision,
            },
            headers=h,
        )
        assert r.status_code == 201, r.text
        revision = r.json()["updated_at"]
    logs = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    # One day → one entry; the second log updated the first.
    assert len([x for x in logs if x["logged_on"] == _day(-1)]) == 1
    assert logs[0]["flow"] == "heavy"


async def test_delete(client):
    token, unit, me = await _ctx(client, "cycledel@example.com")
    h = _auth(token)
    saved = (
        await client.post(
            f"/families/{unit}/cycle-logs",
            json={"member_id": me, "logged_on": _day(-2), "flow": "spotting", "symptoms": []},
            headers=h,
        )
    ).json()
    d = await client.delete(
        f"/families/{unit}/cycle-logs/{saved['id']}",
        params={"expected_updated_at": saved["updated_at"]},
        headers=h,
    )
    assert d.status_code == 204
    logs = (await client.get(f"/families/{unit}/cycle-logs?member_id={me}", headers=h)).json()
    assert logs == []


async def test_cycle_reminder_satisfied_by_logging(client, tick_reminders):
    """A recurring 'log your cycle' reminder surfaces until that day is logged, then is
    suppressed (decoupled self-log model, like sleep/measurement reminders)."""
    token, unit, me = await _ctx(client, "cyrem@example.com")
    h = _auth(token)
    ev = (
        await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": me,
                "event_type": "cycle",
                "title": "Log your cycle",
                "scheduled_for": _day(0),
                "recurrence_interval": 1,
                "recurrence_unit": "day",
            },
            headers=h,
        )
    ).json()
    # Worker tick generates today's reminder; it surfaces in the bell.
    await tick_reminders()
    before = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert any(n.get("event_id") == ev["id"] for n in before)

    # Logging the day satisfies it → suppressed (no reading needed beyond a cycle log).
    await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "flow": "light", "symptoms": []},
        headers=h,
    )
    after = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert not any(n.get("event_id") == ev["id"] for n in after)


async def test_bad_flow_rejected(client):
    token, unit, me = await _ctx(client, "badflow@example.com")
    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "flow": "tsunami"},
        headers=_auth(token),
    )
    assert r.status_code == 422


async def test_cycle_preference_round_trip_and_validation(client):
    """Expected cycle/period length persists per member (lazily created), and out-of-range
    values are rejected — the client uses these to predict from the first cycle."""
    token, unit, me = await _ctx(client, "cyclepref@example.com")
    h = _auth(token)

    # Unset by default (row lazily created, both fields null).
    before = (
        await client.get(f"/families/{unit}/cycle-preference?member_id={me}", headers=h)
    ).json()
    assert before["expected_cycle_length"] is None
    assert before["expected_period_length"] is None

    # Set it.
    put = await client.put(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={"expected_cycle_length": 30, "expected_period_length": 6},
        headers=h,
    )
    assert put.status_code == 200, put.text
    assert put.json()["expected_cycle_length"] == 30
    assert put.json()["expected_period_length"] == 6

    # Persists.
    after = (
        await client.get(f"/families/{unit}/cycle-preference?member_id={me}", headers=h)
    ).json()
    assert after["expected_cycle_length"] == 30 and after["expected_period_length"] == 6

    # Clearing a field reverts it to null (falls back to measured averages / default).
    cleared = await client.put(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={"expected_cycle_length": None, "expected_period_length": 5},
        headers=h,
    )
    assert cleared.json()["expected_cycle_length"] is None

    # Out-of-range rejected.
    bad = await client.put(
        f"/families/{unit}/cycle-preference?member_id={me}",
        json={"expected_cycle_length": 400},
        headers=h,
    )
    assert bad.status_code == 422


async def test_standalone_intimacy_log_merges_without_cycle_context(client):
    """The standalone intimacy log records sexual activity with no period/fertility fields and
    is gated independently of the cycle flag; it MERGES into an existing
    day so flow/symptoms are never wiped, and creates a day from scratch when none exists."""
    token, unit, me = await _ctx(client, "intimacy@example.com")
    h = _auth(token)

    # A full period day already exists.
    r = await client.post(
        f"/families/{unit}/cycle-logs",
        json={"member_id": me, "logged_on": _day(0), "flow": "medium", "symptoms": ["cramps"]},
        headers=h,
    )
    assert r.status_code == 201, r.text

    # Log intimacy for the SAME day — only sexual_activity, merged into the existing entry.
    intim = await client.post(
        f"/families/{unit}/intimacy-log",
        json={"member_id": me, "logged_on": _day(0), "sexual_activity": "protected"},
        headers=h,
    )
    assert intim.status_code == 201, intim.text
    body = intim.json()
    assert body["sexual_activity"] == "protected"
    assert body["flow"] == "medium"  # period data preserved (merge, not replace)
    assert body["symptoms"] == ["cramps"]

    # A day with no prior cycle entry — intimacy log creates it with just the activity.
    fresh = await client.post(
        f"/families/{unit}/intimacy-log",
        json={"member_id": me, "logged_on": _day(-3), "sexual_activity": "unprotected"},
        headers=h,
    )
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["sexual_activity"] == "unprotected"
    assert fresh.json()["flow"] is None
