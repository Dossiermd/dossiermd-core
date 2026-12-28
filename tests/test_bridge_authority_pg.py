"""Both bridge orderings witnessed by pg_blocking_pids and committed observers."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from uuid import UUID

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app import db
from app.api import connections, links
from app.deps import CurrentUser
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family_key import VaultBatch
from app.models.member_link import LinkStatus, MemberLink
from app.models.share import SharedRecord, ShareStatus
from app.models.user import User
from app.schemas import MemberLinkConfirm
from app.security import boundary
from app.security.principal import Principal
from app.services import connection_authority as authority
from tests.bridge_helpers import linked_pair
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_outward_reports import _member

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
operation = ContextVar("bridge_race_operation", default=None)


@pytest.fixture(autouse=True)
def proof_is_not_under_test(monkeypatch):
    """These races are about the row locks; tests/test_sharing_step_up.py owns the proof."""

    async def admitted(*_args) -> None:
        return None

    monkeypatch.setattr(connections, "require_sharing_auth", admitted)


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
        requester_family = conn.requester_family_id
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
                            family_id=requester_family,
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
                            pair.bf,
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
        f"/families/{pair.bf}/links/{pair.link_id}/confirm",
        headers={"Authorization": "Bearer " + pair.b},
        json={"member_id": str(member)},
    )
    assert refused.status_code == 409


async def test_a_save_does_not_wait_for_the_other_familys_key_change(
    pg_client,
    monkeypatch,
    enforced_mode,  # noqa: F811
):
    """A key change holds the names on its links until it commits. The family on the other side
    keeps saving meanwhile, and its own waiting name is not lost."""
    amy, amy_self = await _member(pg_client, "busy-amy")
    bob, bob_self = await _member(pg_client, "busy-bob")
    asked = await amy.post(f"/units/{amy.fid}/connections", {"target_family_id": str(bob.fid)})
    cid = asked.json()["id"]
    accepted = await bob.post(f"/connections/{cid}/accept", {})
    assert accepted.status_code == 200, accepted.text
    offer = await amy.post(f"/families/{amy.fid}/connections/{cid}/links", {"member_id": amy_self})
    assert offer.status_code == 201, offer.text
    waiting = sa.select(sa.func.count(VaultBatch.id)).where(
        VaultBatch.family_id == UUID(str(bob.fid))
    )
    path = f"/families/{bob.fid}/members/{bob_self}"

    async def save(name: str):
        answer = await bob.client.patch(
            path, json={"display_name": name}, headers=bob.headers("PATCH", path)
        )
        assert answer.status_code == 200, answer.text

    folds = []
    real_fold = boundary._fold_vault_batches_with_cipher

    async def counted(session, family_id, cipher, **options):
        folds.append(family_id)
        return await real_fold(session, family_id, cipher, **options)

    monkeypatch.setattr(boundary, "_fold_vault_batches_with_cipher", counted)
    monkeypatch.setattr(boundary, "_FOLD_BUSY_UNTIL", {})

    async with db.SessionLocal() as key_change:
        await key_change.execute(
            sa.select(MemberLink.id)
            .where(MemberLink.id == UUID(offer.json()["id"]))
            .with_for_update()
        )
        await asyncio.wait_for(save("Robert"), 5)
        # The next requests don't scan everything again while the row is still held.
        tried = len(folds)
        await asyncio.wait_for(save("Rob"), 5)
        assert tried == len(folds) == 1
        async with db.SessionLocal() as session:
            assert await session.scalar(waiting) == 1
    boundary._FOLD_BUSY_UNTIL.clear()
    await save("Bob")
    async with db.SessionLocal() as session:
        assert await session.scalar(waiting) == 0
    listed = await bob.get(f"/families/{bob.fid}/connections/{cid}/links")
    assert listed.json()[0]["a_member_name"] == offer.json()["a_member_name"]
