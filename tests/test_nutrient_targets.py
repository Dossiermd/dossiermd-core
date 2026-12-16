"""Micronutrients + supplement nutrient contributions + DRI goal fields."""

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
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit, self_id


@pytest.mark.asyncio
async def test_food_entry_carries_micros(client):
    token, unit, me = await _ctx(client, "micro@example.com")
    resp = await client.post(
        f"/families/{unit}/food-entries",
        json={
            "member_id": me,
            "logged_on": datetime.date.today().isoformat(),
            "meal": "breakfast",
            "name": "Fortified cereal",
            "nutrients": {"calories": 200, "iron_mg": 8, "calcium_mg": 130, "vitamin_d_iu": 40},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    n = resp.json()["nutrients"]
    assert n["iron_mg"] == 8 and n["calcium_mg"] == 130 and n["vitamin_d_iu"] == 40


@pytest.mark.asyncio
async def test_supplement_nutrient_contributions(client):
    token, unit, me = await _ctx(client, "suppnutri@example.com")
    resp = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Vitamin D",
            "dose": 1000,
            "dose_unit": "IU",
            "frequency": "daily",
            "nutrients": {"vitamin_d_iu": 1000},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    listed = await client.get(
        f"/families/{unit}/supplements", params={"member_id": me}, headers=_auth(token)
    )
    vd = next(s for s in listed.json() if s["name"] == "Vitamin D")
    assert vd["nutrients"]["vitamin_d_iu"] == 1000


@pytest.mark.asyncio
async def test_supplement_nutrients_derived_from_name_and_dose(client):
    """A single-ingredient supplement with no explicit nutrients still contributes to the
    micronutrient view, derived from its name + dose (the "took Vitamin C, doesn't show up" bug)."""
    token, unit, me = await _ctx(client, "suppderive@example.com")

    async def add(name: str, dose, dose_unit: str, nutrients=None, *, duplicate=False) -> dict:
        body = {
            "member_id": me,
            "name": name,
            "dose": dose,
            "dose_unit": dose_unit,
            "frequency": "daily",
        }
        if nutrients is not None:
            body["nutrients"] = nutrients
        r = await client.post(f"/families/{unit}/supplements", json=body, headers=_auth(token))
        if duplicate:
            assert r.status_code == 409, r.text
            review = r.json()["detail"]
            assert review["code"] == "regimen_duplicate_review_required"
            assert review["candidates"] and review["review_version"]
            r = await client.post(
                f"/families/{unit}/supplements",
                json={
                    **body,
                    "confirm_duplicate": True,
                    "review_version": review["review_version"],
                },
                headers=_auth(token),
            )
        assert r.status_code == 201, r.text
        return r.json()

    await add("Vitamin C", 500, "mg")  # the user's case — no nutrients entered
    await add("Vitamin D3", 25, "mcg")  # mass -> IU (1 µg = 40 IU) => 1000 IU
    await add("Iron", 18, "mg")
    await add("Vitamin C gummies", 1, "gummy")  # non-mass unit -> not guessed
    await add("Vitamin C", 250, "mg", nutrients={"vitamin_c_mg": 200}, duplicate=True)

    listed = (
        await client.get(
            f"/families/{unit}/supplements", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    by_name: dict[str, list[dict]] = {}
    for s in listed:
        by_name.setdefault(s["name"], []).append(s)

    # Derived from name + dose.
    assert by_name["Vitamin D3"][0]["nutrients"]["vitamin_d_iu"] == 1000
    assert by_name["Iron"][0]["nutrients"]["iron_mg"] == 18
    # A non-mass/IU dose unit ("1 gummy") is not guessed.
    assert by_name["Vitamin C gummies"][0]["nutrients"] == {}
    # Explicit user-entered nutrients are never overridden by derivation.
    vcs = by_name["Vitamin C"]
    derived = next(s for s in vcs if s["nutrients"].get("vitamin_c_mg") == 500)
    explicit = next(s for s in vcs if s["nutrients"].get("vitamin_c_mg") == 200)
    assert derived["nutrients"] == {"vitamin_c_mg": 500}
    assert explicit["nutrients"] == {"vitamin_c_mg": 200}


@pytest.mark.asyncio
async def test_nutrition_goal_custom_meals(client):
    """Custom meal slots round-trip, blanks are trimmed, a targets-only save preserves them, and
    an empty list resets to the default meals (null)."""
    token, unit, me = await _ctx(client, "meals@example.com")

    async def put(body: dict):
        return await client.put(
            f"/families/{unit}/nutrition-goal",
            params={"member_id": me},
            json=body,
            headers=_auth(token),
        )

    base = {"calorie_target": 2000, "protein_g": 100, "carbs_g": 250, "fat_g": 67}

    # Default: no custom meals.
    got = (
        await client.get(
            f"/families/{unit}/nutrition-goal", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    assert got["meals"] is None

    # Set custom meals — blanks dropped, order + duplicates preserved.
    r = await put({**base, "meals": ["Fast broken", "  ", "Feast", "Feast"]})
    assert r.status_code == 200, r.text
    assert r.json()["meals"] == ["Fast broken", "Feast", "Feast"]

    # A targets-only save (no `meals` field sent) leaves them untouched.
    r2 = await put({**base, "calorie_target": 2200})
    assert r2.status_code == 200, r2.text
    assert r2.json()["meals"] == ["Fast broken", "Feast", "Feast"]
    assert r2.json()["calorie_target"] == 2200

    # Empty resets to the client default (null).
    r3 = await put({**base, "meals": []})
    assert r3.json()["meals"] is None


@pytest.mark.asyncio
async def test_nutrition_goal_water_target(client):
    """The daily hydration target round-trips; a fresh goal defaults to 2000 ml; 0 = no target."""
    token, unit, me = await _ctx(client, "water@example.com")

    async def put(water):
        return await client.put(
            f"/families/{unit}/nutrition-goal",
            params={"member_id": me},
            json={
                "calorie_target": 2000,
                "protein_g": 100,
                "carbs_g": 250,
                "fat_g": 67,
                "water_target_ml": water,
            },
            headers=_auth(token),
        )

    # A brand-new goal gets a sensible default.
    got = (
        await client.get(
            f"/families/{unit}/nutrition-goal", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    assert got["water_target_ml"] == 2000

    r = await put(3000)
    assert r.status_code == 200, r.text
    assert r.json()["water_target_ml"] == 3000
    got2 = (
        await client.get(
            f"/families/{unit}/nutrition-goal", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    assert got2["water_target_ml"] == 3000

    # 0 = "no target" is accepted.
    assert (await put(0)).json()["water_target_ml"] == 0
    # Out-of-range is rejected (ge=0, le=20000).
    assert (await put(-5)).status_code == 422


@pytest.mark.asyncio
async def test_nutrition_goal_dri_fields(client):
    token, unit, me = await _ctx(client, "dri@example.com")
    resp = await client.put(
        f"/families/{unit}/nutrition-goal",
        params={"member_id": me},
        json={
            "calorie_target": 2000,
            "protein_g": 100,
            "carbs_g": 250,
            "fat_g": 67,
            "dri_preset": "us",
            "nutrient_targets": {"iron_mg": 18, "vitamin_d_iu": 800},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    got = await client.get(
        f"/families/{unit}/nutrition-goal", params={"member_id": me}, headers=_auth(token)
    )
    body = got.json()
    assert body["dri_preset"] == "us"
    assert body["nutrient_targets"]["iron_mg"] == 18
    assert body["nutrient_targets"]["vitamin_d_iu"] == 800
