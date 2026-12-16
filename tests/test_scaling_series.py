"""Scaling regression tests: server-side date windows + row limits on the list
endpoints that decrypt per row (sleep, supplement intakes, records, assessments,
workout sessions, lab panels), and the humanized storage-quota 413."""

from __future__ import annotations

import datetime
import uuid

import pytest

from app import db
from app.models.family import Family
from app.models.supplement import SupplementIntake
from app.services import questionnaire_catalog as qcatalog
from tests.account_acceptance import valid_acceptance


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


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


# --- sleep: default 366-night window + explicit override + limit ---------------


async def _log_sleep(client, unit_id: str, member_id: str, night_of: str, token: str) -> None:
    resp = await client.post(
        f"/families/{unit_id}/sleep-entries",
        json={"member_id": member_id, "night_of": night_of, "duration_min": 420},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_sleep_default_window_excludes_old_nights(client):
    token, unit_id, me = await _ctx(client, "sleepwin@example.com")
    await _log_sleep(client, unit_id, me, _date(-400), token)
    await _log_sleep(client, unit_id, me, _date(0), token)

    # Default (no params): only the last 366 nights.
    listed = (await client.get(f"/families/{unit_id}/sleep-entries", headers=_auth(token))).json()
    assert [e["night_of"] for e in listed] == [_date(0)]

    # An explicit start overrides the default window.
    both = (
        await client.get(
            f"/families/{unit_id}/sleep-entries",
            params={"start": _date(-500)},
            headers=_auth(token),
        )
    ).json()
    assert [e["night_of"] for e in both] == [_date(0), _date(-400)]


@pytest.mark.asyncio
async def test_sleep_limit_returns_most_recent(client):
    token, unit_id, me = await _ctx(client, "sleeplimit@example.com")
    for off in (-2, -1, 0):
        await _log_sleep(client, unit_id, me, _date(off), token)
    listed = (
        await client.get(
            f"/families/{unit_id}/sleep-entries", params={"limit": 2}, headers=_auth(token)
        )
    ).json()
    assert [e["night_of"] for e in listed] == [_date(0), _date(-1)]


# --- supplement intakes: default 366-day window when no start + limit ----------


@pytest.mark.asyncio
async def test_intakes_default_window_and_limit(client):
    token, unit_id, me = await _ctx(client, "intakes@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Vitamin C", "frequency": "daily"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supp_id = created.json()["id"]
    for taken_on in (_date(-400), _date(-1), _date(0)):
        logged = await client.post(
            f"/families/{unit_id}/supplements/{supp_id}/log",
            json={"taken_on": taken_on},
            headers=_auth(token),
        )
        assert logged.status_code == 201, logged.text

    # Default (no start): the last 366 days — the 400-day-old dose is excluded.
    listed = (
        await client.get(f"/families/{unit_id}/supplement-intakes", headers=_auth(token))
    ).json()
    assert [i["taken_on"] for i in listed] == [_date(0), _date(-1)]

    # Explicit start overrides the default window.
    all_rows = (
        await client.get(
            f"/families/{unit_id}/supplement-intakes",
            params={"start": _date(-500)},
            headers=_auth(token),
        )
    ).json()
    assert [i["taken_on"] for i in all_rows] == [_date(0), _date(-1), _date(-400)]

    # Limit returns the most recent N.
    top = (
        await client.get(
            f"/families/{unit_id}/supplement-intakes", params={"limit": 1}, headers=_auth(token)
        )
    ).json()
    assert [i["taken_on"] for i in top] == [_date(0)]


@pytest.mark.asyncio
async def test_intake_limit_orders_times_and_nulls_before_taking_boundary_day(client):
    token, unit_id, me = await _ctx(client, "intakeorder@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Vitamin C", "frequency": "daily"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supplement_id = uuid.UUID(created.json()["id"])
    boundary = datetime.date.today() - datetime.timedelta(days=1)

    def at(day: datetime.date, hour: int) -> datetime.datetime:
        return datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)

    # Deliberately seed untimed/early rows before later ones, including two equal instants.
    # UUID order provides the stable tie-break independently of insertion order.
    rows = [
        (5, boundary, None),
        (4, boundary, at(boundary, 8)),
        (3, boundary, at(boundary, 21)),
        (2, boundary, at(boundary, 21)),
        (6, boundary - datetime.timedelta(days=1), at(boundary - datetime.timedelta(days=1), 23)),
        (1, boundary + datetime.timedelta(days=1), None),
    ]
    async with db.SessionLocal() as session:
        session.add_all(
            SupplementIntake(
                id=uuid.UUID(int=key),
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(me),
                supplement_id=supplement_id,
                taken_on=day,
                taken_at=instant,
                source="manual",
            )
            for key, day, instant in rows
        )
        await session.commit()

    async def listed(limit: int) -> list[str]:
        response = await client.get(
            f"/families/{unit_id}/supplement-intakes",
            params={"limit": limit},
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
        return [row["id"] for row in response.json()]

    # Newest day stays first even without a time. The limited boundary day must then
    # contain its latest two timed doses, with null time after all timed doses.
    expected = [str(uuid.UUID(int=key)) for key in (1, 2, 3, 4, 5, 6)]
    assert await listed(3) == expected[:3]
    assert await listed(6) == expected
    assert await listed(3) == expected[:3]


# --- records: limit + offset paginate most-recent-first ------------------------


@pytest.mark.asyncio
async def test_records_limit_offset_most_recent_first(client):
    token, unit_id, me = await _ctx(client, "recpage@example.com")
    for title, occurred in (
        ("Oldest", "2020-01-01"),
        ("Middle", "2021-06-01"),
        ("Newest", "2022-03-05"),
    ):
        resp = await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": me,
                "record_type": "condition",
                "title": title,
                "occurred_on": occurred,
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    page1 = (
        await client.get(f"/families/{unit_id}/records", params={"limit": 2}, headers=_auth(token))
    ).json()
    assert [r["title"] for r in page1] == ["Newest", "Middle"]

    page2 = (
        await client.get(
            f"/families/{unit_id}/records",
            params={"limit": 2, "offset": 2},
            headers=_auth(token),
        )
    ).json()
    assert [r["title"] for r in page2] == ["Oldest"]

    # Unpaged still returns everything.
    everything = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    assert len(everything) == 3


# --- assessments: limit + start/end window -------------------------------------


@pytest.mark.asyncio
async def test_assessments_limit_and_date_window(client):
    token, unit_id, me = await _ctx(client, "assesswin@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions}
    for off in (-30, -10, 0):
        resp = await client.post(
            f"/families/{unit_id}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": _date(off),
                "answers": answers,
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    top = (
        await client.get(
            f"/families/{unit_id}/assessments", params={"limit": 2}, headers=_auth(token)
        )
    ).json()
    assert [a["taken_on"] for a in top] == [_date(0), _date(-10)]

    windowed = (
        await client.get(
            f"/families/{unit_id}/assessments",
            params={"start": _date(-15), "end": _date(-1)},
            headers=_auth(token),
        )
    ).json()
    assert [a["taken_on"] for a in windowed] == [_date(-10)]


# --- workout sessions: limit (and deliberately NO default window) ---------------


@pytest.mark.asyncio
async def test_workout_sessions_limit_but_no_default_window(client):
    token, unit_id, me = await _ctx(client, "workoutlimit@example.com")
    for off, title in ((-1200, "Ancient"), (-1, "Yesterday"), (0, "Today")):
        resp = await client.post(
            f"/families/{unit_id}/workout-sessions",
            json={"member_id": me, "performed_on": _date(off), "title": title},
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    # No default window: the years-old session still lists ("previous set" auto-fill
    # needs the last session of an exercise regardless of age).
    everything = (
        await client.get(f"/families/{unit_id}/workout-sessions", headers=_auth(token))
    ).json()
    assert [s["title"] for s in everything] == ["Today", "Yesterday", "Ancient"]

    top = (
        await client.get(
            f"/families/{unit_id}/workout-sessions", params={"limit": 2}, headers=_auth(token)
        )
    ).json()
    assert [s["title"] for s in top] == ["Today", "Yesterday"]


# --- lab panels: limit returns the most recent N --------------------------------


@pytest.mark.asyncio
async def test_lab_panels_limit_returns_most_recent(client):
    token, unit_id, me = await _ctx(client, "lablimit@example.com")
    for off in (-2, -1, 0):
        resp = await client.post(
            f"/families/{unit_id}/lab-panels",
            json={
                "member_id": me,
                "panel_type": "custom",
                "panel_name": f"Panel {off}",
                "collected_on": _date(off),
                "results": [{"analyte": "hba1c", "value": 5.0, "unit": "%"}],
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    top = (
        await client.get(
            f"/families/{unit_id}/lab-panels", params={"limit": 2}, headers=_auth(token)
        )
    ).json()
    assert [p["collected_on"] for p in top] == [_date(0), _date(-1)]
    assert [p["panel_name"] for p in top] == ["Panel 0", "Panel -1"]


# --- storage quota: 413 detail is humanized -------------------------------------


@pytest.mark.asyncio
async def test_storage_quota_413_message_is_humanized(client):
    token, unit_id, self_id = await _ctx(client, "quotamsg@example.com")
    async with db.SessionLocal() as s:
        family = await s.get(Family, uuid.UUID(unit_id))
        family.storage_quota_bytes = 10
        await s.commit()

    blocked = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("big.txt", b"this is more than ten bytes", "text/plain")},
        headers=_auth(token),
    )
    assert blocked.status_code == 413
    detail = blocked.json()["detail"]
    # One fixed, typed sentence (no sizes, no "upgrade" phrasing); clients map the
    # code to the same copy.
    assert detail["code"] == "storage_limit_reached"
    assert "upgrade" not in detail["message"].lower()
    assert "Free up space" in detail["message"]
    assert "operator" in detail["message"]
