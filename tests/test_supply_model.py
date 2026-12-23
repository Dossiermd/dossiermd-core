"""The medication supply ledger table.

`SupplementStockEvent` stores each count/refill/dose-size/rebase with a Tier-0 kind and
server instant and a Tier-1 quantity bound to `supplement_stock_event:<id>`. The rows belong
to their supplement: deleting the supplement must take its ledger with it.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

import app.db as db
from app.models.supplement import Supplement, SupplementStockEvent
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.device_transport import open_family_cipher

RECORDED = datetime.datetime(2026, 11, 13, 8, 30, tzinfo=datetime.UTC)
PRINCIPAL = Principal.worker("test")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _supplement(client, email: str) -> tuple[str, uuid.UUID, uuid.UUID, uuid.UUID]:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Supply",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    r = await client.post(
        f"/families/{fid}/supplements",
        json={"member_id": me, "name": "Metformin", "kind": "medication", "frequency": "daily"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return token, uuid.UUID(fid), uuid.UUID(me), uuid.UUID(r.json()["id"])


def _utc(value: datetime.datetime) -> datetime.datetime:
    # SQLite hands back a naive datetime; PostgreSQL an aware one.
    return value if value.tzinfo else value.replace(tzinfo=datetime.UTC)


@pytest.mark.asyncio
async def test_stock_event_round_trips_and_cascades_with_its_supplement(client):
    token, fid, me, sid = await _supplement(client, "supply-model@example.com")

    async with db.SessionLocal() as s:
        supp = await s.get(Supplement, sid)
        assert supp is not None and supp.tracks_supply is False
        async with open_family_cipher(s, fid, PRINCIPAL, reason="test") as cipher:
            event = SupplementStockEvent(
                id=uuid.uuid4(),
                family_id=fid,
                supplement_id=sid,
                member_id=me,
                kind="count",
                recorded_at=RECORDED,
            )
            event.quantity_ciphertext = cipher.encrypt_str(
                "30", context=event.aad_context("quantity_ciphertext")
            )
            s.add(event)
        await s.commit()
        event_id = event.id

    async with db.SessionLocal() as s:
        row = await s.get(SupplementStockEvent, event_id)
        assert row is not None
        assert row.aad_context("quantity_ciphertext") == (
            f"supplement_stock_event:{event_id}|quantity_ciphertext".encode()
        )
        assert (row.kind, _utc(row.recorded_at)) == ("count", RECORDED)
        async with open_family_cipher(s, fid, PRINCIPAL, reason="test", for_write=False) as c:
            assert (
                c.decrypt_str(
                    row.quantity_ciphertext, context=row.aad_context("quantity_ciphertext")
                )
                == "30"
            )

    r = await client.delete(f"/families/{fid}/supplements/{sid}", headers=_auth(token))
    assert r.status_code == 204, r.text

    async with db.SessionLocal() as s:
        left = await s.scalar(
            select(func.count())
            .select_from(SupplementStockEvent)
            .where(SupplementStockEvent.supplement_id == sid)
        )
    assert left == 0


@pytest.mark.asyncio
async def test_stock_event_kind_is_constrained(client):
    _, fid, me, sid = await _supplement(client, "supply-kind@example.com")
    async with db.SessionLocal() as s:
        s.add(
            SupplementStockEvent(
                family_id=fid,
                supplement_id=sid,
                member_id=me,
                kind="bogus",
                recorded_at=RECORDED,
                quantity_ciphertext=b"x",
            )
        )
        with pytest.raises(IntegrityError):
            await s.commit()
