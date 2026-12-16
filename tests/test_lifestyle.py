"""Lifestyle: social history (smoking/alcohol/substance use), the report's lifestyle
section (drug fields NEVER leave), weight goals (adults only), and the new
substance-use questionnaires riding the generic assessments engine."""

from __future__ import annotations

import datetime

import pytest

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


@pytest.mark.asyncio
async def test_social_history_roundtrip(client):
    token, unit_id, self_id = await _ctx(client, "social@example.com")

    # Empty by default (no row is created by reading).
    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/social-history", headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert r.json()["smoking_status"] is None

    r = await client.put(
        f"/families/{unit_id}/members/{self_id}/social-history",
        json={
            "smoking_status": "former",
            "smoking_quit_date": "2024-01-01",
            "cigarettes_per_day": 10,
            "smoking_years": 8,
            "alcohol_units_per_week": 6,
            "alcohol_notes": "mostly weekends",
            "drug_use_notes": "occasional cannabis",
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["smoking_status"] == "former"
    assert body["drug_use_notes"] == "occasional cannabis"

    # Read-back decrypts the same payload.
    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/social-history", headers=_auth(token)
    )
    assert r.json()["alcohol_units_per_week"] == 6
    assert r.json()["smoking_quit_date"] == "2024-01-01"


@pytest.mark.asyncio
async def test_report_lifestyle_section_never_includes_drug_fields(client):
    """Smoking + alcohol status ride the report's lifestyle section; the drug-use
    fields and free-text notes NEVER leave through a report — the privacy default
    this feature was designed around."""
    token, unit_id, self_id = await _ctx(client, "social-report@example.com")
    await client.put(
        f"/families/{unit_id}/members/{self_id}/social-history",
        json={
            "smoking_status": "former",
            "smoking_quit_date": "2024-01-01",
            "alcohol_units_per_week": 4,
            "alcohol_notes": "SENSITIVE-ALCOHOL-NOTE",
            "drug_use_notes": "SENSITIVE-DRUG-NOTE",
        },
        headers=_auth(token),
    )

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/report",
        params={"sections": "lifestyle"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    report = r.json()
    lifestyle = report["lifestyle"]
    assert lifestyle["smoking_status"] == "former"
    assert lifestyle["alcohol_units_per_week"] == 4
    assert lifestyle["smoke_free_days"] is not None and lifestyle["smoke_free_days"] > 0
    # The whole payload must be free of the sensitive fields — belt and braces.
    assert "SENSITIVE-DRUG-NOTE" not in r.text
    assert "SENSITIVE-ALCOHOL-NOTE" not in r.text
    assert "drug" not in str(lifestyle)


@pytest.mark.asyncio
async def test_weight_goal_roundtrip_and_child_gate(client):
    token, unit_id, self_id = await _ctx(client, "goal@example.com")

    # No goal yet.
    r = await client.get(f"/families/{unit_id}/members/{self_id}/weight-goal", headers=_auth(token))
    assert r.status_code == 200 and r.json() is None

    r = await client.put(
        f"/families/{unit_id}/members/{self_id}/weight-goal",
        json={
            "target_value": 78,
            "unit": "kg",
            "start_value": 86,
            "start_date": "2026-07-01",
            "target_date": "2026-11-01",
            "active": True,
        },
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["target_value"] == 78

    # A child never gets a weight goal — growth percentiles are their context.
    child_year = datetime.date.today().year - 9
    r = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Kid", "relationship_label": "Child", "birth_year": child_year},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    kid_id = r.json()["id"]
    r = await client.put(
        f"/families/{unit_id}/members/{kid_id}/weight-goal",
        json={"target_value": 30, "unit": "kg", "active": True},
        headers=_auth(token),
    )
    assert r.status_code == 422
    assert "children" in r.json()["detail"].lower()

    # Delete removes it.
    r = await client.delete(
        f"/families/{unit_id}/members/{self_id}/weight-goal", headers=_auth(token)
    )
    assert r.status_code == 204
    r = await client.get(f"/families/{unit_id}/members/{self_id}/weight-goal", headers=_auth(token))
    assert r.json() is None
