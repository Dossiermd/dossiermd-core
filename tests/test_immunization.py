"""Immunisation tracking: record/list/delete a dose (Tier-1 details round-trip) + member DOB."""

from __future__ import annotations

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

    imms = (await client.get(f"/families/{unit}/immunizations?member_id={me}", headers=h)).json()
    assert len(imms) == 1 and imms[0]["site"] == "left deltoid"

    d = await client.delete(f"/families/{unit}/immunizations/{body['id']}", headers=h)
    assert d.status_code == 204
    assert (await client.get(f"/families/{unit}/immunizations", headers=h)).json() == []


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
