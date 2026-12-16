"""Pregnancy tracking: create/list/update/delete a pregnancy + kick/contraction logs,
plus the user's temperature-unit preference."""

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
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _pregnancy_for_patch(client):
    token, unit_id, member_id = await _ctx(client, "pregnancy-patch@example.com")
    response = await client.post(
        f"/families/{unit_id}/pregnancies",
        json={
            "member_id": member_id,
            "due_date": (datetime.date.today() + datetime.timedelta(days=120)).isoformat(),
            "last_period_date": (datetime.date.today() - datetime.timedelta(days=160)).isoformat(),
            "notes": "Synthetic notes",
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    pregnancy = response.json()
    response = await client.patch(
        f"/families/{unit_id}/pregnancies/{pregnancy['id']}",
        json={"active": False, "ended_on": datetime.date.today().isoformat()},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    return token, unit_id, response.json()


async def test_pregnancy_patch_rejects_required_null_without_writing(client):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.pregnancy import Pregnancy

    token, unit_id, pregnancy = await _pregnancy_for_patch(client)
    url = f"/families/{unit_id}/pregnancies/{pregnancy['id']}"
    query = select(Pregnancy.__table__).where(Pregnancy.id == uuid.UUID(pregnancy["id"]))
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.patch(
            url, json={"active": None, "notes": "Must not be saved"}, headers=_auth(token)
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", "active"]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    listed = await client.get(f"/families/{unit_id}/pregnancies", headers=_auth(token))
    assert listed.json() == [pregnancy]
    omitted = await client.patch(url, json={}, headers=_auth(token))
    assert omitted.status_code == 200, omitted.text
    assert omitted.json() == pregnancy
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before


@pytest.mark.parametrize("field", ["due_date", "last_period_date", "ended_on", "notes"])
async def test_pregnancy_patch_null_clears_nullable_field(client, field):
    token, unit_id, pregnancy = await _pregnancy_for_patch(client)
    response = await client.patch(
        f"/families/{unit_id}/pregnancies/{pregnancy['id']}",
        json={field: None},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    expected = {**pregnancy, field: None}
    assert response.json() == expected
    listed = await client.get(f"/families/{unit_id}/pregnancies", headers=_auth(token))
    assert listed.json() == [expected]


async def test_pregnancy_crud_and_logs(client):
    token, unit, me = await _ctx(client, "preg@example.com")
    h = _auth(token)
    due = (datetime.date.today() + datetime.timedelta(days=120)).isoformat()
    # Create a pregnancy (Tier-1 note round-trips).
    r = await client.post(
        f"/families/{unit}/pregnancies",
        json={"member_id": me, "due_date": due, "notes": "first ultrasound at 12w"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    preg = r.json()
    assert preg["due_date"] == due and preg["active"] is True
    assert preg["notes"] == "first ultrasound at 12w"
    pid = preg["id"]

    # Listed back decrypted.
    pregs = (await client.get(f"/families/{unit}/pregnancies?member_id={me}", headers=h)).json()
    assert len(pregs) == 1 and pregs[0]["notes"] == "first ultrasound at 12w"

    # A kick-count session + a contraction (Tier-1 count/intensity round-trip).
    now = datetime.datetime.now(tz=datetime.UTC)
    k = await client.post(
        f"/families/{unit}/pregnancy-logs",
        json={
            "pregnancy_id": pid,
            "kind": "kick_session",
            "started_at": now.isoformat(),
            "ended_at": (now + datetime.timedelta(minutes=20)).isoformat(),
            "count": 10,
        },
        headers=h,
    )
    assert k.status_code == 201, k.text
    assert k.json()["count"] == 10 and k.json()["kind"] == "kick_session"
    c = await client.post(
        f"/families/{unit}/pregnancy-logs",
        json={
            "pregnancy_id": pid,
            "kind": "contraction",
            "started_at": now.isoformat(),
            "ended_at": (now + datetime.timedelta(seconds=45)).isoformat(),
            "intensity": 3,
        },
        headers=h,
    )
    assert c.status_code == 201, c.text

    logs = (
        await client.get(f"/families/{unit}/pregnancy-logs?pregnancy_id={pid}", headers=h)
    ).json()
    assert len(logs) == 2
    assert {x["kind"] for x in logs} == {"kick_session", "contraction"}

    # Mark the pregnancy ended.
    end = datetime.date.today().isoformat()
    u = await client.patch(
        f"/families/{unit}/pregnancies/{pid}",
        json={"active": False, "ended_on": end},
        headers=h,
    )
    assert u.status_code == 200, u.text
    assert u.json()["active"] is False and u.json()["ended_on"] == end

    # Delete a log, then the pregnancy (cascades remaining logs).
    d = await client.delete(f"/families/{unit}/pregnancy-logs/{logs[0]['id']}", headers=h)
    assert d.status_code == 204
    dp = await client.delete(f"/families/{unit}/pregnancies/{pid}", headers=h)
    assert dp.status_code == 204
    assert (await client.get(f"/families/{unit}/pregnancies", headers=h)).json() == []


async def test_pregnancy_log_rejects_foreign_pregnancy(client):
    """A log must reference a pregnancy in the path family (no IDOR via pregnancy_id)."""
    t1, u1, m1 = await _ctx(client, "preg-a@example.com")
    t2, u2, _ = await _ctx(client, "preg-b@example.com")
    due = (datetime.date.today() + datetime.timedelta(days=60)).isoformat()
    pid = (
        await client.post(
            f"/families/{u1}/pregnancies",
            json={"member_id": m1, "due_date": due},
            headers=_auth(t1),
        )
    ).json()["id"]
    # Unit 2 can't attach a log to unit 1's pregnancy.
    now = datetime.datetime.now(tz=datetime.UTC)
    bad = await client.post(
        f"/families/{u2}/pregnancy-logs",
        json={"pregnancy_id": pid, "kind": "kick_session", "started_at": now.isoformat()},
        headers=_auth(t2),
    )
    assert bad.status_code == 404


async def test_temperature_unit_preference(client):
    token, _, _ = await _ctx(client, "tempunit@example.com")
    h = _auth(token)
    # Defaults to null (clients fall back to °C).
    assert (await client.get("/me", headers=h)).json()["temperature_unit"] is None
    # Set to Fahrenheit.
    r = await client.patch("/me", json={"temperature_unit": "f"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["temperature_unit"] == "f"
    assert (await client.get("/me", headers=h)).json()["temperature_unit"] == "f"
    # Bad value rejected.
    bad = await client.patch("/me", json={"temperature_unit": "kelvin"}, headers=h)
    assert bad.status_code == 422
