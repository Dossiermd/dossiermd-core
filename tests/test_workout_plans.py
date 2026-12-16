"""Training plans (multi-day programs): CRUD, isolation, and portable round-trip."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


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
    return token, unit_id


async def _make_routine(client, token, unit_id, name="Push") -> str:
    r = await client.post(
        f"/families/{unit_id}/workout-routines",
        json={
            "name": name,
            "activity_type": "strength_training",
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [{"set_type": "working", "weight": 60, "reps": 5}],
                }
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_workout_plan_crud(client):
    token, unit = await _ctx(client, "plan@example.com")
    push = await _make_routine(client, token, unit, "Push")
    pull = await _make_routine(client, token, unit, "Pull")

    created = await client.post(
        f"/families/{unit}/workout-plans",
        json={
            "name": "PPL",
            "notes": "6-day split",
            "days": [
                {"label": "Push", "routine_id": push},
                {"label": "Pull", "routine_id": pull},
                {"label": "Rest", "routine_id": None},
            ],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["name"] == "PPL"
    assert len(plan["days"]) == 3
    assert plan["days"][0]["routine_id"] == push
    assert plan["days"][2]["routine_id"] is None

    listed = await client.get(f"/families/{unit}/workout-plans", headers=_auth(token))
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    deleted = await client.delete(
        f"/families/{unit}/workout-plans/{plan['id']}", headers=_auth(token)
    )
    assert deleted.status_code == 204
    assert (await client.get(f"/families/{unit}/workout-plans", headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_workout_plan_isolated(client):
    a_token, a_unit = await _ctx(client, "plan-a@example.com")
    b_token, b_unit = await _ctx(client, "plan-b@example.com")
    rid = await _make_routine(client, a_token, a_unit)
    made = await client.post(
        f"/families/{a_unit}/workout-plans",
        json={"name": "A's plan", "days": [{"label": "Push", "routine_id": rid}]},
        headers=_auth(a_token),
    )
    plan_id = made.json()["id"]
    assert (
        await client.get(f"/families/{b_unit}/workout-plans", headers=_auth(b_token))
    ).json() == []
    # B can't delete A's plan via B's path.
    resp = await client.delete(
        f"/families/{b_unit}/workout-plans/{plan_id}", headers=_auth(b_token)
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_workout_plan_rides_portable_archive(client):
    token, unit = await _ctx(client, "plan-arch@example.com")
    rid = await _make_routine(client, token, unit, "Legs")
    await client.post(
        f"/families/{unit}/workout-plans",
        json={"name": "Simple", "days": [{"label": "Legs", "routine_id": rid}]},
        headers=_auth(token),
    )
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content

    t2, u2 = await _ctx(client, "plan-arch2@example.com")
    imp = await client.post(
        f"/families/{u2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(t2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["workout_plans"] == 1

    plans = (await client.get(f"/families/{u2}/workout-plans", headers=_auth(t2))).json()
    assert len(plans) == 1 and plans[0]["name"] == "Simple"
    # The day's routine_id was remapped to the imported routine in the new unit.
    new_routines = (await client.get(f"/families/{u2}/workout-routines", headers=_auth(t2))).json()
    legs = next(r for r in new_routines if r["name"] == "Legs")
    assert plans[0]["days"][0]["routine_id"] == legs["id"]
