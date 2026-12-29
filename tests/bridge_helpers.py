"""Two families joined the way the real endpoints join them."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from app import db
from app.models.connection import UnitConnection
from app.models.record import MedicalRecord
from app.security.principal import Principal
from app.services.sharing import share_record
from tests.test_links import _auth, _connect, _ctx


async def linked_pair(client):
    """Two connected families, a confirmed link and one record shared across it."""
    a, af, am = await _ctx(client, f"pair-a-{uuid.uuid4().hex}@example.com")
    b, bf, bm = await _ctx(client, f"pair-b-{uuid.uuid4().hex}@example.com")
    cid = await _connect(client, a, af, b, bf)
    proposed = await client.post(
        f"/families/{af}/connections/{cid}/links",
        headers=_auth(a),
        json={"member_id": am},
    )
    assert proposed.status_code == 201, proposed.text
    lid = proposed.json()["id"]
    confirmed = await client.post(
        f"/families/{bf}/links/{lid}/confirm", headers=_auth(b), json={"member_id": bm}
    )
    assert confirmed.status_code == 200, confirmed.text
    rec = await client.post(
        f"/families/{af}/records",
        headers=_auth(a),
        json={"member_id": am, "record_type": "condition", "title": "Synthetic condition"},
    )
    assert rec.status_code == 201, rec.text
    async with db.SessionLocal() as session:
        shared = await share_record(
            session,
            record=await session.get(MedicalRecord, uuid.UUID(rec.json()["id"])),
            recipient_family_id=uuid.UUID(bf),
            principal=Principal.worker("bridge-fixture"),
            shared_by_user_id=(
                await session.get(UnitConnection, uuid.UUID(cid))
            ).requested_by_user_id,
        )
        await session.commit()
        return SimpleNamespace(
            connection_id=uuid.UUID(cid),
            link_id=uuid.UUID(lid),
            share_id=shared.id,
            a=a,
            b=b,
            af=uuid.UUID(af),
            bf=uuid.UUID(bf),
        )
