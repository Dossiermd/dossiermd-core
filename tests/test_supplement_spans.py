"""Supplement span history — the record of WHEN a regimen item was actually being taken.

`Supplement.started_on`/`ended_on` describe only the CURRENT span; reactivation clears
`ended_on` by design (app/services/supplement.py). `SupplementSpan` keeps the history those
two columns cannot hold, so a chart overlay can show a stop-then-restart truthfully instead
of one unbroken band.
"""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


async def _ctx(client, email: str):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Span",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit, me


@pytest.mark.asyncio
async def test_creating_a_supplement_opens_one_span(client):
    token, unit, me = await _ctx(client, "span-create@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Lisinopril",
            "frequency": "daily",
            "started_on": "2026-01-10",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["started_on"] == "2026-01-10"
    assert spans[0]["ended_on"] is None


@pytest.mark.asyncio
async def test_stop_then_restart_keeps_both_periods(client):
    """The whole point: reactivation must not erase the period that came before it."""
    token, unit, me = await _ctx(client, "span-restart@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Sertraline",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]

    # Stop it in March...
    await client.patch(
        f"/families/{unit}/supplements/{sid}",
        json={"active": False, "ended_on": "2026-03-15"},
        headers=h,
    )
    # ...and restart it.
    r = await client.patch(f"/families/{unit}/supplements/{sid}", json={"active": True}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()

    # Existing behaviour is preserved exactly (tests/test_medications.py).
    assert body["ended_on"] is None

    # ...but the history is now recoverable.
    spans = body["spans"]
    assert len(spans) == 2
    assert spans[0]["started_on"] == "2026-01-10"
    assert spans[0]["ended_on"] == "2026-03-15"
    assert spans[1]["ended_on"] is None
    assert spans[1]["started_on"] > "2026-03-15"


@pytest.mark.asyncio
async def test_course_span_carries_its_planned_end(client):
    token, unit, me = await _ctx(client, "span-course@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Amoxicillin",
            "frequency": "thrice_daily",
            "is_course": True,
            "started_on": "2026-02-01",
            "ended_on": "2026-02-07",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert (spans[0]["started_on"], spans[0]["ended_on"]) == ("2026-02-01", "2026-02-07")


@pytest.mark.asyncio
async def test_editing_dates_adjusts_the_current_period(client):
    token, unit, me = await _ctx(client, "span-edit@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Magnesium",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}", json={"started_on": "2026-01-01"}, headers=h
    )
    assert r.status_code == 200, r.text
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["started_on"] == "2026-01-01"


@pytest.mark.asyncio
async def test_deactivating_closes_the_open_period(client):
    token, unit, me = await _ctx(client, "span-stop@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Ibuprofen",
                "frequency": "daily",
                "started_on": "2026-01-10",
            },
            headers=h,
        )
    ).json()["id"]
    r = await client.patch(
        f"/families/{unit}/supplements/{sid}",
        json={"active": False, "ended_on": "2026-02-02"},
        headers=h,
    )
    spans = r.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["ended_on"] == "2026-02-02"
