"""Both bridge orderings witnessed by pg_blocking_pids and committed observers."""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app import db
from app.api import connections, links
from app.deps import CurrentUser
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.member_link import LinkStatus, MemberLink
from app.models.record import MedicalRecord
from app.models.share import SharedRecord, ShareStatus
from app.models.user import User
from app.schemas import MemberLinkConfirm
from app.security.principal import Principal
from app.services import connection_authority as authority
from app.services.sharing import share_record
from tests.test_links import _auth, _connect, _ctx

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
operation = ContextVar("bridge_race_operation", default=None)


@pytest.fixture(autouse=True)
def proof_is_not_under_test(monkeypatch):
    """These races are about the row locks; tests/test_sharing_step_up.py owns the proof."""

    async def admitted(*_args) -> None:
        return None

    monkeypatch.setattr(connections, "require_sharing_auth", admitted)


async def linked_pair(client):
    """Two connected families, a confirmed link and one record shared across it."""
    a, af, am = await _ctx(client, f"pair-a-{uuid.uuid4().hex}@example.com")
    b, bf, bm = await _ctx(client, f"pair-b-{uuid.uuid4().hex}@example.com")
    cid = await _connect(client, a, af, b, bf)
    proposed = await client.post(
        f"/connections/{cid}/links",
        headers=_auth(a),
        json={"member_id": am, "suggested_member_id": bm},
    )
    assert proposed.status_code == 201, proposed.text
    lid = proposed.json()["id"]
    confirmed = await client.post(f"/links/{lid}/confirm", headers=_auth(b), json={"member_id": bm})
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
            b=b,
            af=uuid.UUID(af),
            bf=uuid.UUID(bf),
        )


@pytest.mark.parametrize("action", ["accept", "confirm"])
@pytest.mark.parametrize("revoke_first", [False, True])
async def test_revoke_serializes_with_independent_consent(
    pg_race, pg_client, monkeypatch, action, revoke_first
):
    # Real endpoint-created records and wraps, then stage an uncompleted ceremony.
    pair = await linked_pair(pg_client)
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, pair.connection_id)
        link = await session.get(MemberLink, pair.link_id)
        confirmer = conn.responded_by_user_id
        proposer = conn.requested_by_user_id
        member = link.b_member_id
        if action == "accept":
            conn.status = ConnectionStatus.pending
            conn.responded_by_user_id = None
        link.status, link.b_member_id, link.confirmed_by_user_id = LinkStatus.pending, None, None
        await session.commit()
    winner = "revoke" if revoke_first else "consent"
    loser = "consent" if revoke_first else "revoke"
    gate = pg_race.checkpoint("bridge-winner-holds-families")
    gate.start.set()
    arrivals = {name: asyncio.Event() for name in (winner, loser)}
    pids = {}
    original = authority.acquire_family_crypto_lock

    async def locked(session, fid, **kwargs):
        name = operation.get()
        if name is not None:
            pids[name] = await session.scalar(sa.text("SELECT pg_backend_pid()"))
            arrivals[name].set()
        got = await original(session, fid, **kwargs)
        if name == winner and fid == max(pair.af, pair.bf) and not gate.arrived.is_set():
            await gate.pause()
        return got

    monkeypatch.setattr(authority, "acquire_family_crypto_lock", locked)

    async def invoke(name):
        token = operation.set(name)
        try:
            async with pg_race.participant(name) as participant:
                session = participant.session
                # Prime stale identity maps before lock waits. The endpoint must refresh.
                stale_conn = await session.get(UnitConnection, pair.connection_id)
                stale_link = await session.get(MemberLink, pair.link_id)
                assert stale_conn is not None and stale_link is not None
                user = await session.get(User, proposer if name == "revoke" else confirmer)
                current = CurrentUser(user=user, principal=Principal.user(str(user.id)))
                try:
                    if name == "revoke":
                        await connections.revoke_connection(
                            pair.connection_id,
                            mode="remove",
                            revoke_shares=True,
                            expected_status=None,
                            current=current,
                            session=session,
                            redis=None,
                        )
                    elif action == "accept":
                        await connections.accept_connection(
                            pair.connection_id,
                            request=None,
                            current=current,
                            session=session,
                            redis=None,
                        )
                    else:
                        await links.confirm_link(
                            pair.link_id,
                            MemberLinkConfirm(member_id=member),
                            current=current,
                            session=session,
                            redis=None,
                        )
                    return 200
                except HTTPException as exc:
                    await session.rollback()
                    return exc.status_code
        finally:
            operation.reset(token)

    async def first():
        return await invoke(winner)

    async def second():
        await gate.arrived.wait()
        task = asyncio.create_task(invoke(loser))
        try:
            await arrivals[loser].wait()
            await pg_race.assert_blocked(pids[loser], pids[winner])
            async with pg_race.observer() as observer:
                assert (
                    await observer.scalar(sa.text("SELECT pg_backend_pid()")) not in pids.values()
                )
            gate.release.set()
            return await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    results = await pg_race.run(first, second)
    assert results == ((200, 409) if revoke_first else (200, 200))
    async with pg_race.observer() as observer:
        assert (
            await observer.get(UnitConnection, pair.connection_id)
        ).status == ConnectionStatus.revoked
        assert (await observer.get(MemberLink, pair.link_id)).status == LinkStatus.removed
        shared = await observer.get(SharedRecord, pair.share_id)
        assert shared.status == ShareStatus.revoked and shared.cek_wrapped_recipient is None
    # A delayed retry cannot resurrect authority after either ordering.
    refused = await pg_client.post(
        f"/links/{pair.link_id}/confirm",
        headers={"Authorization": "Bearer " + pair.b},
        json={"member_id": str(member)},
    )
    assert refused.status_code == 409
