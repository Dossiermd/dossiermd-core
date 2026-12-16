"""End-to-end tests for cross-unit record sharing (per-share content keys)."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _accept_connection(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    return conn["id"]


async def _hereditary_record(client, token, unit_id, member_id) -> str:
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Huntington's disease",
            "body": "Confirmed genetic diagnosis.",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_share_and_read_with_provenance(client):
    a_token, a_unit, a_self = await _ctx(client, "amy@example.com")
    b_token, b_unit, b_self = await _ctx(client, "ben@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)

    shared = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert shared.status_code == 201, shared.text
    shared_id = shared.json()["id"]

    # Ben reads it, decrypted, with provenance — using only Ben's own key.
    content = await client.get(
        f"/families/{b_unit}/shares/incoming/{shared_id}", headers=_auth(b_token)
    )
    assert content.status_code == 200, content.text
    data = content.json()
    assert data["title"] == "Huntington's disease"
    assert data["body"] == "Confirmed genetic diagnosis."
    assert data["is_hereditary"] is True
    assert data["inheritance_pattern"] == "autosomal_dominant"
    assert data["owner_family_name"] == "amy's unit"
    assert data["source_member_name"] == "amy"


@pytest.mark.asyncio
async def test_revoke_blocks_recipient_access(client):
    a_token, a_unit, a_self = await _ctx(client, "cora@example.com")
    b_token, b_unit, _ = await _ctx(client, "dave@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)
    shared_id = (
        await client.post(
            f"/families/{a_unit}/records/{record_id}/shares",
            json={"recipient_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()["id"]

    # Works before revoke.
    assert (
        await client.get(f"/families/{b_unit}/shares/incoming/{shared_id}", headers=_auth(b_token))
    ).status_code == 200

    revoke = await client.post(
        f"/families/{a_unit}/shares/{shared_id}/revoke", headers=_auth(a_token)
    )
    assert revoke.status_code == 200
    assert revoke.json()["status"] == "revoked"

    # After revoke the recipient can no longer read it.
    after = await client.get(
        f"/families/{b_unit}/shares/incoming/{shared_id}", headers=_auth(b_token)
    )
    assert after.status_code == 404
    assert after.json()["detail"] == "shared record not available"


@pytest.mark.asyncio
async def test_cannot_share_without_accepted_connection(client):
    a_token, a_unit, a_self = await _ctx(client, "ed@example.com")
    b_token, b_unit, _ = await _ctx(client, "fay@example.com")
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)
    resp = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_private_record_cannot_be_shared(client):
    a_token, a_unit, a_self = await _ctx(client, "gwen@example.com")
    b_token, b_unit, _ = await _ctx(client, "hank@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    rec = await client.post(
        f"/families/{a_unit}/records",
        json={
            "member_id": a_self,
            "record_type": "note",
            "title": "Private",
            "exclude_from_processing": True,
        },
        headers=_auth(a_token),
    )
    record_id = rec.json()["id"]
    resp = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_share_rechecks_privacy_after_family_locks(client, monkeypatch):
    from uuid import UUID

    from sqlalchemy import select, update

    from app import db
    from app.models.record import MedicalRecord
    from app.models.share import SharedRecord
    from app.services import sharing

    a_token, a_unit, a_self = await _ctx(client, "privacy-owner@example.com")
    b_token, b_unit, _ = await _ctx(client, "privacy-recipient@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)
    lock = sharing.lock_source_egress_families

    async def turn_private_before_lock(session, **kwargs):
        # Emulate a committed privacy change unseen by the request's identity map.
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == UUID(record_id))
            .values(exclude_from_processing=True)
            .execution_options(synchronize_session=False)
        )
        await lock(session, **kwargs)

    def forbidden_decrypt(*args, **kwargs):
        pytest.fail("private record reached the crypto boundary")

    monkeypatch.setattr(sharing, "lock_source_egress_families", turn_private_before_lock)
    monkeypatch.setattr(sharing, "open_family_cipher", forbidden_decrypt)
    response = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(SharedRecord.id))) == []


@pytest.mark.asyncio
async def test_duplicate_active_share_rejected(client):
    a_token, a_unit, a_self = await _ctx(client, "ian@example.com")
    b_token, b_unit, _ = await _ctx(client, "jan@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)
    first = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert first.status_code == 201
    dup = await client.post(
        f"/families/{a_unit}/records/{record_id}/shares",
        json={"recipient_family_id": b_unit},
        headers=_auth(a_token),
    )
    assert dup.status_code == 409


@pytest.mark.asyncio
async def test_outsider_cannot_read_share(client):
    a_token, a_unit, a_self = await _ctx(client, "kim@example.com")
    b_token, b_unit, _ = await _ctx(client, "leo@example.com")
    c_token, c_unit, _ = await _ctx(client, "mia@example.com")
    await _accept_connection(client, a_token, a_unit, b_token, b_unit)
    record_id = await _hereditary_record(client, a_token, a_unit, a_self)
    shared_id = (
        await client.post(
            f"/families/{a_unit}/records/{record_id}/shares",
            json={"recipient_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()["id"]
    # Mia (unrelated) cannot read it via her own unit.
    resp = await client.get(
        f"/families/{c_unit}/shares/incoming/{shared_id}", headers=_auth(c_token)
    )
    assert resp.status_code == 404
