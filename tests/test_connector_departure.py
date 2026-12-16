"""A person who leaves or is erased stops feeding the family at once.

Cloud connectors are deleted (credentials and all) at the access cut — never left
running until the asynchronous sweep, and never kept on a person whose login left.
Recorded readings are not touched here; retention decides those.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app import db
from app.models.integration import Integration
from tests.test_scaling_moveout import _add_member, _auth, _claim_teen, _ctx


async def _connect(family_id: str, member_id: str, provider: str = "polar") -> uuid.UUID:
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(family_id),
            member_id=uuid.UUID(member_id),
            provider=provider,
            credentials_ciphertext=b"test-only",
        )
        session.add(row)
        await session.commit()
        return row.id


async def _remaining(family_id: str) -> set[uuid.UUID]:
    async with db.SessionLocal() as session:
        rows = await session.execute(
            select(Integration.id).where(Integration.family_id == uuid.UUID(family_id))
        )
        return set(rows.scalars())


async def _self_id(client, token: str, family_id: str) -> str:
    members = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()
    return next(m["id"] for m in members if m["is_self"])


@pytest.fixture
def no_sweep(monkeypatch):
    # Hold the asynchronous sweep back so the assertions see the cut alone.
    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())


@pytest.mark.asyncio
async def test_person_erasure_stops_their_connectors_at_the_cut(client, no_sweep):
    owner, family = await _ctx(client, "departure-person@example.com")
    leaving = await _add_member(client, owner, family, "Leaving")
    staying = await _add_member(client, owner, family, "Staying")
    removed = {await _connect(family, leaving["id"]), await _connect(family, leaving["id"], "oura")}
    kept = await _connect(family, staying["id"])

    deleted = await client.request(
        "DELETE",
        f"/families/{family}/members/{leaving['id']}",
        json={"password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert deleted.status_code == 202, deleted.text

    remaining = await _remaining(family)
    assert removed.isdisjoint(remaining)
    assert kept in remaining


@pytest.mark.asyncio
async def test_family_erasure_stops_every_connector_at_the_cut(client, no_sweep):
    owner, family = await _ctx(client, "departure-family@example.com")
    await _connect(family, await _self_id(client, owner, family))
    other = await _add_member(client, owner, family, "Relative")
    await _connect(family, other["id"], "withings")

    erased = await client.post(
        f"/families/{family}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(owner),
    )
    assert erased.status_code == 202, erased.text

    assert await _remaining(family) == set()


@pytest.mark.asyncio
async def test_removed_login_stops_their_own_connectors(client, *, mail):
    owner, family = await _ctx(client, "departure-login@example.com")
    _, teen_member_id, teen_user_id = await _claim_teen(client, owner, family, mail=mail)
    removed = await _connect(family, teen_member_id)
    managed = await _add_member(client, owner, family, "Child")
    kept = {
        await _connect(family, await _self_id(client, owner, family), "withings"),
        await _connect(family, managed["id"]),
    }

    response = await client.delete(
        f"/families/{family}/memberships/{teen_user_id}", headers=_auth(owner)
    )
    assert response.status_code == 204, response.text

    remaining = await _remaining(family)
    assert removed not in remaining
    assert kept <= remaining
