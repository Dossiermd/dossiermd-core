"""Medications reuse the supplement machinery via `kind`; reactivation clears the end date."""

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
            "display_name": "Med",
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
async def test_kind_filtering_and_reactivation(client):
    token, unit, me = await _ctx(client, "meds@example.com")
    h = _auth(token)
    # A medication and a supplement.
    med = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "kind": "medication",
            "name": "Metformin",
            "dose": 500,
            "dose_unit": "mg",
            "route": "oral",
            "prescriber": "Dr Lee",
            "frequency": "twice_daily",
        },
        headers=h,
    )
    assert med.status_code == 201, med.text
    assert med.json()["kind"] == "medication"
    assert med.json()["route"] == "oral" and med.json()["prescriber"] == "Dr Lee"
    await client.post(
        f"/families/{unit}/supplements",
        json={"member_id": me, "name": "Vitamin D", "frequency": "daily"},
        headers=h,
    )

    # Filter by kind.
    meds = (
        await client.get(f"/families/{unit}/supplements", params={"kind": "medication"}, headers=h)
    ).json()
    assert [s["name"] for s in meds] == ["Metformin"]
    supps = (
        await client.get(f"/families/{unit}/supplements", params={"kind": "supplement"}, headers=h)
    ).json()
    assert [s["name"] for s in supps] == ["Vitamin D"]

    # Deactivate then reactivate clears the end date and returns it to the active list.
    mid = med.json()["id"]
    await client.patch(
        f"/families/{unit}/supplements/{mid}",
        json={"active": False, "ended_on": "2026-01-01"},
        headers=h,
    )
    active = (
        await client.get(f"/families/{unit}/supplements", params={"kind": "medication"}, headers=h)
    ).json()
    assert active == []
    reac = await client.patch(
        f"/families/{unit}/supplements/{mid}", json={"active": True}, headers=h
    )
    assert reac.status_code == 200, reac.text
    assert reac.json()["active"] is True and reac.json()["ended_on"] is None


@pytest.mark.asyncio
async def test_deactivating_supplement_removes_its_reminders(client, tick_reminders):
    """A deactivated supplement must stop nudging — its reminder notifications disappear."""
    token, unit, me = await _ctx(client, "deact@example.com")
    h = _auth(token)
    sid = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "name": "Vitamin D",
                "frequency": "daily",
                "reminder_times": ["09:00"],
                "reminder_days_before": 0,
            },
            headers=h,
        )
    ).json()["id"]

    await tick_reminders()
    notes = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert any(n.get("supplement_id") == sid for n in notes), notes

    # Deactivate → reminders are cleared and no longer surface.
    r = await client.patch(f"/families/{unit}/supplements/{sid}", json={"active": False}, headers=h)
    assert r.status_code == 200, r.text
    notes2 = (await client.get(f"/families/{unit}/notifications", headers=h)).json()
    assert not any(n.get("supplement_id") == sid for n in notes2), notes2


@pytest.mark.asyncio
async def test_course_vs_ongoing_medication(client):
    """A finite course carries a planned end + days_remaining; once past, it's complete."""
    import datetime

    token, unit, me = await _ctx(client, "course@example.com")
    h = _auth(token)
    today = datetime.date.today()

    # An active antibiotic course ending in 6 days.
    course = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "kind": "medication",
                "name": "Amoxicillin",
                "frequency": "thrice_daily",
                "is_course": True,
                "ended_on": (today + datetime.timedelta(days=6)).isoformat(),
                "reminder_times": ["08:00", "14:00", "20:00"],
            },
            headers=h,
        )
    ).json()
    assert course["is_course"] is True
    assert course["course_complete"] is False
    assert course["days_remaining"] == 6

    # An ongoing medication has no course end.
    ongoing = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "kind": "medication",
                "name": "Lisinopril",
                "frequency": "daily",
            },
            headers=h,
        )
    ).json()
    assert ongoing["is_course"] is False
    assert ongoing["days_remaining"] is None

    # A course whose end has already passed reads as complete.
    done = (
        await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "kind": "medication",
                "name": "Old course",
                "is_course": True,
                "started_on": (today - datetime.timedelta(days=10)).isoformat(),
                "ended_on": (today - datetime.timedelta(days=3)).isoformat(),
            },
            headers=h,
        )
    ).json()
    assert done["course_complete"] is True


@pytest.mark.asyncio
async def test_storage_instructions_round_trip(client):
    """Optional storage instructions persist (Tier-1 payload) on create, fetch, and edit."""
    token, unit, me = await _ctx(client, "storage@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "kind": "supplement",
            "name": "Omega-3",
            "storage": "Keep refrigerated",
        },
        headers=h,
    )
    assert r.status_code in (200, 201), r.text
    sid = r.json()["id"]
    assert r.json()["storage"] == "Keep refrigerated"
    # Survives a round-trip (decrypted from the payload on fetch).
    listed = (await client.get(f"/families/{unit}/supplements", headers=h)).json()
    assert any(s["id"] == sid and s["storage"] == "Keep refrigerated" for s in listed)
    # Editable.
    r2 = await client.patch(
        f"/families/{unit}/supplements/{sid}", json={"storage": "Store below 25C, dry"}, headers=h
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["storage"] == "Store below 25C, dry"
