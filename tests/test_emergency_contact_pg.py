"""Migrated PostgreSQL evidence for contact ownership and lock-before-read PATCH."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import delete, text

from app import db
from app.api import care_team as api
from app.models.care_provider import CareProvider
from app.models.family import FamilyMember
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from tests.device_transport import open_family_cipher
from tests.test_care_team_links import _auth, _ctx


async def _contact(client, email):
    token, family, surviving_member = await _ctx(client, email)
    member = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={"display_name": "Fictional relative"},
    )
    assert member.status_code == 201
    member_id = member.json()["id"]
    response = await client.post(
        f"/families/{family}/care-providers",
        headers=_auth(token),
        json={
            "member_id": member_id,
            "name": "Alex Contact",
            "phone": "555-0123",
            "roles": ["care_provider", "emergency_contact"],
            "contact_relationship": "Sibling",
        },
    )
    assert response.status_code == 201
    return token, family, surviving_member, member_id, response.json()


@pytest.mark.asyncio
@pytest.mark.pg
@pytest.mark.security_foundation
async def test_emergency_contact_set_null_is_not_reassigned(pg_client):
    token, family, survivor, member, contact = await _contact(
        pg_client,
        f"s07-delete-{uuid.uuid4().hex}@example.com",
    )
    async with db.SessionLocal() as session:
        await session.execute(delete(FamilyMember).where(FamilyMember.id == uuid.UUID(member)))
        await session.commit()
    async with db.SessionLocal() as session:
        row = await session.get(CareProvider, uuid.UUID(contact["id"]))
        assert row is not None
        assert row.member_id is None
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason="Action recorded."
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        assert payload["roles"] == ["care_provider", "emergency_contact"]
        assert payload["contact_relationship"] == "Sibling"
    response = await pg_client.get(
        f"/families/{family}/care-providers", headers=_auth(token), params={"member_id": survivor}
    )
    assert response.status_code == 200
    assert contact["id"] not in {row["id"] for row in response.json()}
    all_rows = (
        await pg_client.get(f"/families/{family}/care-providers", headers=_auth(token))
    ).json()
    orphan = next(row for row in all_rows if row["id"] == contact["id"])
    assert orphan["member_id"] is None
    assert orphan["roles"] == contact["roles"]


@pytest.mark.asyncio
@pytest.mark.pg
@pytest.mark.pg_race
async def test_contact_patch_validates_roles_after_family_lock(pg_client, pg_race, monkeypatch):
    token, family, _, _, contact = await _contact(
        pg_client,
        f"s07-lock-{uuid.uuid4().hex}@example.com",
    )
    family_id, provider_id = uuid.UUID(family), uuid.UUID(contact["id"])
    holder_ready, waiter_entered = asyncio.Event(), asyncio.Event()
    waiter_pids = []
    real_lock = api.acquire_family_crypto_lock

    async def capture_waiter(session, locked_family, *, blocking=False):
        waiter_pids.append(await session.scalar(text("SELECT pg_backend_pid()")))
        waiter_entered.set()
        return await real_lock(session, locked_family, blocking=blocking)

    monkeypatch.setattr(api, "acquire_family_crypto_lock", capture_waiter)

    async def holder():
        async with pg_race.participant("holder") as participant:
            session = participant.session
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            row = await session.get(CareProvider, provider_id)
            async with open_family_cipher(
                session, family_id, Principal.worker("test"), reason="Action recorded."
            ) as cipher:
                data = json.loads(
                    cipher.decrypt_str(
                        row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                    )
                )
                data["roles"] = ["care_provider"]
                row.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(data), context=row.aad_context("payload_ciphertext")
                )
            await session.flush()
            holder_ready.set()
            await waiter_entered.wait()
            assert waiter_pids[0] != participant.pid
            await pg_race.assert_blocked(waiter_pids[0], participant.pid)
            await session.commit()

    async def waiter():
        await holder_ready.wait()
        return await pg_client.patch(
            f"/families/{family}/care-providers/{provider_id}",
            headers=_auth(token),
            json={"phone": ""},
        )

    _, response = await pg_race.run(holder, waiter)
    assert response.status_code == 200
    assert response.json()["roles"] == ["care_provider"]
    assert response.json()["phone"] is None
    async with db.SessionLocal() as session:
        row = await session.get(CareProvider, provider_id)
        async with open_family_cipher(
            session, family_id, Principal.worker("test"), reason="Action recorded."
        ) as cipher:
            data = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        assert data["roles"] == ["care_provider"]
        assert not data.get("phone")
