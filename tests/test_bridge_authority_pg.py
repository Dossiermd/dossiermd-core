"""Both bridge orderings witnessed by pg_blocking_pids and committed observers."""

from __future__ import annotations

import asyncio
import uuid
from contextvars import ContextVar

import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.api import connections, links
from app.deps import CurrentUser
from app.models import Base
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.instance_setting import InstanceSetting
from app.models.member_link import LinkStatus, MemberLink
from app.models.share import SharedRecord, ShareStatus
from app.models.user import User
from app.schemas import MemberLinkConfirm
from app.security.principal import Principal
from app.services import authority_repair as repair
from app.services import connection_authority as authority
from tests.pg_races import PgRaceHarness
from tests.test_bridge_authority_repair import KEY, PENDING, legacy_pair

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
    pg_race, pg_client, monkeypatch, frozen_app_clock, action, revoke_first
):
    # Real endpoint-created records and wraps, then stage an uncompleted ceremony.
    pair = await legacy_pair(pg_client, "independent", frozen_app_clock)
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


@pytest_asyncio.fixture
async def bridge_repair_store(pg_race, monkeypatch):
    schema = "bridge_repair_" + uuid.uuid4().hex
    async with pg_race.engine.begin() as connection:
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        pg_race.engine.url, connect_args={"server_settings": {"search_path": schema}}
    )
    names = (
        "users",
        "families",
        "family_members",
        "medical_records",
        "unit_connections",
        "member_links",
        "audit_logs",
        "shared_records",
        "calendar_events",
        "supplements",
        "treatment_cycles",
        "documents",
        "document_collections",
        "notifications",
        "break_glass_grants",
        "break_glass_requests",
        "profile_share_links",
        "instance_settings",
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Base.metadata.create_all(
                sync, tables=[Base.metadata.tables[n] for n in names]
            )
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    try:
        yield factory, PgRaceHarness(engine, watchdog_seconds=10)
    finally:
        await engine.dispose()
        async with pg_race.engine.begin() as connection:
            await connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))


async def test_bridge_repair_row_timeout_and_restart_keep_committed_progress(
    bridge_repair_store, monkeypatch, frozen_app_clock
):
    from app.models.family import Family

    factory, race = bridge_repair_store
    async with factory() as session:
        a, b = Family(name="Synthetic A"), Family(name="Synthetic B")
        session.add_all([a, b])
        await session.flush()
        ids = [uuid.UUID(int=200), uuid.UUID(int=300)]
        # Different family pairs avoid the existing active-pair uniqueness constraint.
        c = Family(name="Synthetic C")
        session.add(c)
        await session.flush()
        session.add_all(
            [
                UnitConnection(
                    id=ids[0],
                    requester_family_id=a.id,
                    addressee_family_id=b.id,
                    status=ConnectionStatus.accepted,
                ),
                UnitConnection(
                    id=ids[1],
                    requester_family_id=a.id,
                    addressee_family_id=c.id,
                    status=ConnectionStatus.accepted,
                ),
                InstanceSetting(key=KEY, value=dict(PENDING)),
            ]
        )
        await session.commit()
    first = await repair.repair_authority_batch(phase="bridges", batch_size=1)
    assert first["invalidated"] == 1
    remaining = ids[1]
    ready = asyncio.Event()
    pids = {}
    original = repair.acquire_family_crypto_lock

    async def tracked(session, fid, **kwargs):
        pids["repair"] = await session.scalar(sa.text("SELECT pg_backend_pid()"))
        ready.set()
        return await original(session, fid, **kwargs)

    monkeypatch.setattr(repair, "acquire_family_crypto_lock", tracked)
    async with race.participant("hold-unrepaired-row") as holder:
        await holder.session.scalar(
            sa.select(UnitConnection).where(UnitConnection.id == remaining).with_for_update()
        )
        task = asyncio.create_task(repair.repair_authority_batch(phase="bridges", batch_size=1))
        try:
            await ready.wait()
            await race.assert_blocked(pids["repair"], holder.pid)
            result = await task
            assert result["busy"] and result["invalidated"] == 1 and result["state"] == "pending"
            async with race.observer() as observer:
                assert (
                    await observer.get(UnitConnection, remaining)
                ).status == ConnectionStatus.accepted
                assert (await observer.get(InstanceSetting, KEY)).value["invalidated"] == 1
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    completed = await repair.repair_authority(phase="bridges", batch_size=1)
    assert completed["state"] == "complete" and completed["invalidated"] == 2
