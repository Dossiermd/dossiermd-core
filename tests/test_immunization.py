"""Immunisation tracking: record/list/delete a dose (Tier-1 details round-trip) + member DOB."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str):
    """(token, unit id, self member id, recovery phrase)."""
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
    return token, unit_id, self_id, resp.json()["recovery_code"]


async def _ctx(client, email: str):
    return (await _register(client, email))[:3]


async def test_immunization_crud(client):
    token, unit, me = await _ctx(client, "imm@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/immunizations",
        json={
            "member_id": me,
            "vaccine_code": "mmr",
            "dose_number": 1,
            "given_on": "2026-01-15",
            "brand": "Priorix",
            "lot": "ABC123",
            "provider": "Dr Smith",
            "site": "left deltoid",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["vaccine_code"] == "mmr" and body["dose_number"] == 1
    # Tier-1 details round-trip.
    assert body["lot"] == "ABC123" and body["provider"] == "Dr Smith"
    assert body["brand"] == "Priorix"

    imms = (await client.get(f"/families/{unit}/immunizations?member_id={me}", headers=h)).json()
    assert len(imms) == 1 and imms[0]["site"] == "left deltoid"
    assert imms[0]["brand"] == "Priorix"

    d = await client.delete(f"/families/{unit}/immunizations/{body['id']}", headers=h)
    assert d.status_code == 204
    assert (await client.get(f"/families/{unit}/immunizations", headers=h)).json() == []


async def test_immunization_brand_is_short(client):
    token, unit, me = await _ctx(client, "imm-brand@example.com")
    r = await client.post(
        f"/families/{unit}/immunizations",
        json={"member_id": me, "vaccine_code": "rv", "brand": "x" * 41},
        headers=_auth(token),
    )
    assert r.status_code == 422


async def test_immunization_rejects_foreign_member(client):
    t1, u1, _ = await _ctx(client, "imm-a@example.com")
    t2, u2, m2 = await _ctx(client, "imm-b@example.com")
    # Unit 1 can't record a dose against unit 2's member (IDOR guard on the path family).
    bad = await client.post(
        f"/families/{u1}/immunizations",
        json={"member_id": m2, "vaccine_code": "dtap"},
        headers=_auth(t1),
    )
    assert bad.status_code == 404


async def test_member_birth_date_round_trips(client):
    token, unit, _ = await _ctx(client, "dob@example.com")
    h = _auth(token)
    r = await client.post(
        f"/families/{unit}/members",
        json={"display_name": "Baby", "sex": "female", "birth_date": "2025-03-10"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["birth_date"] == "2025-03-10"
    mid = r.json()["id"]
    # Editable.
    u = await client.patch(
        f"/families/{unit}/members/{mid}", json={"birth_date": "2025-03-11"}, headers=h
    )
    assert u.status_code == 200 and u.json()["birth_date"] == "2025-03-11"


@pytest.mark.usefixtures("host_restore_runner")
async def test_a_dose_with_no_date_survives_archive_and_backup(client, db_session):
    """ "I've had this, date unknown" saves a dose with no date: neither path may drop the dose or
    give it one."""
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.models.immunization import Immunization
    from tests.restore_helpers import restore_in_scope

    token, unit, me, recovery = await _register(client, "imm-undated@example.com")
    h = _auth(token)
    dose = {"member_id": me, "vaccine_code": "mmr", "dose_number": 1, "given_on": None}
    made = await client.post(f"/families/{unit}/immunizations", json=dose, headers=h)
    assert made.status_code == 201, made.text
    assert made.json()["given_on"] is None

    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, h, unit)
    )
    assert archive.status_code == 200, archive.text
    token2, unit2, _ = await _ctx(client, "imm-undated-dst@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    listed = await client.get(f"/families/{unit2}/immunizations", headers=_auth(token2))
    assert [(d["vaccine_code"], d["dose_number"], d["given_on"]) for d in listed.json()] == [
        ("mmr", 1, None)
    ]

    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(session, uuid.UUID(unit), Principal.worker("backup"))
        await session.commit()
    blob = spool.read()
    spool.close()
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    restored = await db_session.scalars(
        select(Immunization).where(Immunization.family_id == uuid.UUID(unit))
    )
    assert [(d.dose_number, d.given_on) for d in restored] == [(1, None)]
