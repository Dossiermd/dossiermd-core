"""Active-stand test + orthostatic summary (POTS monitoring) + the POTS case-crossover pack."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.family import FamilyMember
from app.services.stand_test import POTS_THRESHOLD_BPM, orthostatic_deltas
from tests.account_acceptance import valid_acceptance

PW = "correct horse battery staple"


def _auth(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


async def _ctx(client, email: str):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PW,
            "display_name": "x",
            "family_name": "U",
            "country": "GB",
        },
    )
    token = r.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    fid = uuid.UUID(me["units"][0]["id"])
    async with db.SessionLocal() as s:
        member_id = (
            (await s.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid)))
            .scalars()
            .first()
        )
    return token, fid, member_id


def test_deltas_peak_and_sustained():
    payload = {
        "supine_hr": 70,
        "readings": [{"minute": 1, "hr": 100}, {"minute": 3, "hr": 112}, {"minute": 10, "hr": 105}],
    }
    d = orthostatic_deltas(payload)
    assert d["peak"] == 42  # 112 − 70
    assert d["sustained"] == 35  # the ≥10-min reading (105) − 70
    assert orthostatic_deltas({"supine_hr": 70}) is None  # no readings
    assert orthostatic_deltas({"readings": [{"minute": 1, "hr": 100}]}) is None  # no supine


@pytest.mark.asyncio
async def test_stand_test_crud_and_orthostatic_summary(client):
    token, fid, member_id = await _ctx(client, "pots@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)

    async def log(supine: int, peak_hr: int, days_ago: int):
        return await client.post(
            f"/families/{fid}/stand-tests",
            json={
                "member_id": str(member_id),
                "taken_at": (now - datetime.timedelta(days=days_ago)).isoformat(),
                "supine_hr": supine,
                "readings": [{"minute": 1, "hr": peak_hr}, {"minute": 10, "hr": peak_hr - 5}],
                "symptoms": ["lightheaded"],
                "fluids": True,
            },
            headers=_auth(token),
        )

    r = await log(70, 110, 5)  # +40 peak → meets the ≥30 criterion
    assert r.status_code == 201, r.text
    assert r.json()["peak_delta"] == 40
    assert r.json()["sustained_delta"] == 35
    await log(72, 95, 1)  # +23 peak → below criterion

    listed = (await client.get(f"/families/{fid}/stand-tests", headers=_auth(token))).json()
    assert len(listed) == 2

    summary = (
        await client.get(
            f"/families/{fid}/members/{member_id}/orthostatic-summary", headers=_auth(token)
        )
    ).json()
    assert summary["count"] == 2
    assert summary["threshold"] == POTS_THRESHOLD_BPM
    assert summary["max_peak_delta"] == 40.0
    assert summary["avg_peak_delta"] == 31.5  # (40 + 23) / 2
    assert summary["latest_peak_delta"] == 23.0  # the most recent test
    assert summary["pct_meeting_threshold"] == 50.0
    assert len(summary["trend"]) == 2


@pytest.mark.asyncio
async def test_orthostatic_summary_empty(client):
    token, fid, member_id = await _ctx(client, "pots-empty@example.com")
    summary = (
        await client.get(
            f"/families/{fid}/members/{member_id}/orthostatic-summary", headers=_auth(token)
        )
    ).json()
    assert summary["count"] == 0 and summary["trend"] == []


@pytest.mark.asyncio
async def test_pots_pack_in_catalog_and_analyses(client):
    token, fid, member_id = await _ctx(client, "pots-pack@example.com")
    packs = (
        await client.get(f"/families/{fid}/condition-pack-catalog", headers=_auth(token))
    ).json()["packs"]
    pots = next(p for p in packs if p["key"] == "pots")
    assert "pots_flare" in pots["symptom_kinds"]
    r = await client.get(
        f"/families/{fid}/members/{member_id}/trigger-analysis?pack=pots", headers=_auth(token)
    )
    assert r.status_code == 200 and r.json()["status"] == "locked"
