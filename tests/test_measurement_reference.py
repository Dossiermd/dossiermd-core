import json
from pathlib import Path

import pytest

from tests.test_measurement_validation import _auth, _ctx


@pytest.mark.parametrize(
    "country,action",
    [
        ("GB", "call 999 or 112"),
        ("US", "call 911"),
        ("CA", "call 911"),
        ("IE", "call 112"),
        ("DE", "call 112"),
        ("NO", "call 112"),
        ("gb", "call 999 or 112"),
        ("ZZ", "call your local emergency number"),
        ("", "call your local emergency number"),
    ],
)
def test_urgent_resources(country, action):
    from app.services.questionnaire_catalog import urgent_medical_resources_for

    r = urgent_medical_resources_for(country)
    assert r["emergency_action"] == action
    assert r["fallback_emergency_action"] == "call your local emergency number"
    assert "988" not in str(r) and "116 123" not in str(r)


@pytest.mark.asyncio
async def test_reference_auth_snapshot_and_compatibility(client):
    assert (await client.get("/measurement-reference")).status_code == 401
    token, _, _ = await _ctx(client, "reference@example.com")
    r = await client.get("/measurement-reference", headers=_auth(token))
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    doc = r.json()
    assert doc.pop("urgent_resources")["emergency_action"] == "call 999 or 112"
    assert doc == json.loads(Path("tests/fixtures/measurement_registry_v1.json").read_text())
    bounds = (await client.get("/measurement-bounds", headers=_auth(token))).json()
    for b in bounds:
        d = doc["metrics"][b.pop("metric_type")]
        assert b.pop("unit") == d["canonical_unit"]
        assert b == d["bounds"]
