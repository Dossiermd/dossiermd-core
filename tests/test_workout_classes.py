"""Attended-class metadata on a workout session: class_name/studio/instructor round-trip
through the encrypted Tier-1 payload (create → list)."""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str, str]:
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
    member_id = next((m["id"] for m in members if m.get("is_self")), members[0]["id"])
    return token, unit_id, member_id


@pytest.mark.asyncio
async def test_class_metadata_round_trips(client):
    token, unit_id, member_id = await _ctx(client, "class@example.com")
    h = _auth(token)
    resp = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": member_id,
            "performed_on": datetime.date.today().isoformat(),
            "activity_type": "yoga",
            "title": "Vinyasa flow",
            "class_name": "Vinyasa flow",
            "studio": "CorePower",
            "instructor": "Alex",
        },
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["studio"] == "CorePower"
    assert out["instructor"] == "Alex"
    assert out["class_name"] == "Vinyasa flow"

    # Survives a re-list (decrypted through the boundary again).
    listed = (
        await client.get(
            f"/families/{unit_id}/workout-sessions", params={"member_id": member_id}, headers=h
        )
    ).json()
    row = next(s for s in listed if s["id"] == out["id"])
    assert row["studio"] == "CorePower" and row["instructor"] == "Alex"


@pytest.mark.asyncio
async def test_non_class_session_has_no_class_fields(client):
    token, unit_id, member_id = await _ctx(client, "lift@example.com")
    h = _auth(token)
    resp = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": member_id,
            "performed_on": datetime.date.today().isoformat(),
            "activity_type": "strength_training",
            "title": "Push day",
        },
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["studio"] is None and out["instructor"] is None and out["class_name"] is None


@pytest.mark.asyncio
async def test_oversized_workout_payload_is_rejected(client):
    """The nested exercises/sets lists are capped so one cheap request can't force millions
    of encrypts + inserts inside a single open crypto boundary (DoS lever)."""
    token, unit_id, member_id = await _ctx(client, "huge@example.com")
    h = _auth(token)
    # 101 exercises exceeds the max_length=100 cap → 422 before any crypto/DB work.
    resp = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": member_id,
            "performed_on": datetime.date.today().isoformat(),
            "activity_type": "strength_training",
            "exercises": [{"name": f"ex{i}", "sets": []} for i in range(101)],
        },
        headers=h,
    )
    assert resp.status_code == 422, resp.text
