"""Travel-health catalog endpoint (curated Tier-0 reference data)."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.hub_helpers import enable_flag


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str]:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Trip",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


@pytest.mark.asyncio
async def test_travel_catalog_lists_destinations(client):
    token, unit_id = await _ctx(client, "voyager@example.com")
    await enable_flag("travel")  # ships off by default; a missing flag row uses that default
    cat = (await client.get(f"/families/{unit_id}/travel-catalog", headers=_auth(token))).json()
    assert cat["disclaimer"]
    keys = {d["key"] for d in cat["destinations"]}
    assert {"kenya", "india", "peru"} <= keys

    kenya = next(d for d in cat["destinations"] if d["key"] == "kenya")
    # Yellow fever is a required entry vaccine for Kenya; malaria prophylaxis is offered.
    vax_codes = {v["code"] for v in kenya["vaccines"]}
    assert "yellow_fever" in vax_codes
    assert any(v["requirement"] == "required" for v in kenya["vaccines"])
    assert any(m["category"] == "malaria" for m in kenya["medications"])
    assert kenya["advice"]


@pytest.mark.asyncio
async def test_travel_catalog_hidden_when_flag_off(client):
    """With the `travel` flag explicitly disabled for the caller, the endpoint 404s
    (feature looks absent), matching the other flag-gated features."""
    token, unit_id = await _ctx(client, "grounded@example.com")
    # Bootstrap an admin to flip the flag off for everyone.
    import app.db as _db
    from app.models.feature_flag import FeatureFlag

    async with _db.SessionLocal() as session:
        session.add(FeatureFlag(key="travel", description="t", default_enabled=False, rules={}))
        await session.commit()

    resp = await client.get(f"/families/{unit_id}/travel-catalog", headers=_auth(token))
    assert resp.status_code == 404
