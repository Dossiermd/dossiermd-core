"""LOINC support: the code-dump parser + the loinc-aware condition/code catalog search."""

from __future__ import annotations

import pytest

from app.services.code_import import parse_loinc_line
from tests.account_acceptance import valid_acceptance


def test_parse_loinc_line_builds_code_and_display():
    # LOINC.csv: LOINC_NUM,COMPONENT,PROPERTY,TIME_ASPCT,SYSTEM,SCALE_TYP,...
    row = '4548-4,"Hemoglobin A1c/Hemoglobin.total",MFr,Pt,Bld,Qn,,HEM/BC'
    pc = parse_loinc_line(row)
    assert pc is not None
    assert pc.code == "4548-4"
    assert "Hemoglobin A1c" in pc.display  # COMPONENT leads the display
    assert "Bld" in pc.display  # SYSTEM included


def test_parse_loinc_line_skips_header_and_junk():
    assert parse_loinc_line("LOINC_NUM,COMPONENT,PROPERTY") is None  # header
    assert parse_loinc_line("") is None
    assert parse_loinc_line("not,a,loinc,number") is None  # col0 isn't a LOINC num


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
            "family_name": "Lab unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


@pytest.mark.asyncio
async def test_unit_can_select_loinc_taxonomy(client):
    token, unit_id = await _ctx(client, "loinc-tax@example.com")
    r = await client.patch(
        f"/units/{unit_id}", json={"preferred_taxonomy": "loinc"}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    usage = (await client.get(f"/families/{unit_id}/usage", headers=_auth(token))).json()
    assert usage["preferred_taxonomy"] == "loinc"


@pytest.mark.asyncio
async def test_condition_catalog_searches_imported_loinc(client):
    token, unit_id = await _ctx(client, "loinc-search@example.com")
    await client.patch(
        f"/units/{unit_id}", json={"preferred_taxonomy": "loinc"}, headers=_auth(token)
    )
    # Seed a LOINC code directly (operators bulk-import these).
    import app.db as _db
    from app.models.medical_code import MedicalCode

    async with _db.SessionLocal() as session:
        session.add(MedicalCode(system="loinc", code="4548-4", display="Hemoglobin A1c in Blood"))
        await session.commit()

    res = (
        await client.get(
            f"/families/{unit_id}/condition-catalog",
            params={"q": "hemoglobin"},
            headers=_auth(token),
        )
    ).json()
    hit = next((c for c in res["concepts"] if c.get("loinc") == "4548-4"), None)
    assert hit is not None, res
    assert hit["icd10"] == "" and hit["snomed"] == ""  # only the LOINC code is set
