"""Seeding for food-only nutrient metadata tests, through production writers only."""

from __future__ import annotations

from tests.account_acceptance import valid_acceptance

PRIVATE_SENTINEL = "private-nutrient-sentinel"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def seed_nutrient_food_case(
    client, *, private_supplement: bool = False, email: str = "nutrient-case@example.com"
) -> tuple[str, str, str]:
    """A fictional adult (DOB 1980-01-02) with food on 2026-10-15 (D 1000) and 2026-10-16
    (D 5000), magnesium 1000 on each. Optionally a PRIVATE regimen carrying D 90000 and a unique
    sentinel name, which no food-only output may reveal. Returns (token, family_id, member_id)."""
    registered = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Nutrient Case",
            "family_name": "Nutrient unit",
            "country": "GB",
        },
    )
    assert registered.status_code == 201, registered.text
    token = registered.json()["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    member_id = next(m for m in members if m["is_self"])["id"]
    dob = await client.patch(
        f"/families/{fid}/members/{member_id}",
        json={"birth_date": "1980-01-02"},
        headers=_auth(token),
    )
    assert dob.status_code == 200, dob.text
    for day, vitamin_d in (("2026-10-15", 1000), ("2026-10-16", 5000)):
        food = await client.post(
            f"/families/{fid}/food-entries",
            json={
                "member_id": member_id,
                "logged_on": day,
                "meal": "breakfast",
                "name": "Fortified cereal",
                "nutrients": {"calories": 300, "vitamin_d_iu": vitamin_d, "magnesium_mg": 1000},
            },
            headers=_auth(token),
        )
        assert food.status_code == 201, food.text
    if private_supplement:
        supplement = await client.post(
            f"/families/{fid}/supplements",
            json={
                "member_id": member_id,
                "name": PRIVATE_SENTINEL,
                "frequency": "daily",
                "nutrients": {"vitamin_d_iu": 90000},
                "exclude_from_processing": True,
            },
            headers=_auth(token),
        )
        assert supplement.status_code == 201, supplement.text
        # A LOGGED dose too, so the food-only paths are exercised against a real recorded
        # private intake, not just a planned one.
        logged = await client.post(
            f"/families/{fid}/supplements/{supplement.json()['id']}/log",
            json={"taken_on": "2026-10-16", "taken_at": "2026-10-16T08:00:00Z"},
            headers=_auth(token),
        )
        assert logged.status_code == 201, logged.text
    return token, fid, member_id
