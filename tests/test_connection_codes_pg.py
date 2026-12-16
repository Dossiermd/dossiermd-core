"""Real PostgreSQL serialization witnesses; every claimed blocking edge is observed."""

import asyncio
import datetime as dt
from dataclasses import replace

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import delete, func, select

from app.api import connections as routes
from app.models.connection import UnitConnection
from app.models.connection_code import ConnectionCode
from app.models.family import Membership, Role
from app.models.schedule import Notification
from app.schemas import ConnectionCreate
from app.services.connection_codes import (
    connection_code_hash,
    lock_connection_code_target,
    mint_connection_code,
    resolve_connection_code,
    revoke_connection_code,
)
from tests.connection_code_support import current_for

pytestmark = [pytest.mark.pg_race, pytest.mark.foundation_redis]


@pytest.fixture(autouse=True)
def proof_is_not_under_test(monkeypatch):
    """These races are about the row locks; tests/test_sharing_step_up.py owns the proof."""

    async def admitted(*_args) -> None:
        return None

    monkeypatch.setattr(routes, "require_sharing_auth", admitted)


async def observe_and_release(pg_race, checkpoint, pids):
    await checkpoint.arrived.wait()
    while "waiter" not in pids:
        await asyncio.sleep(0)
    assert pids["holder"] != pids["waiter"]
    await pg_race.assert_blocked(pids["waiter"], pids["holder"])
    checkpoint.release.set()


async def mutate(session, pair, mutation):
    current = await current_for(session, pair.target_user_id)
    if mutation == "rotate":
        return await mint_connection_code(session, family_id=pair.target_id, current=current)
    return await revoke_connection_code(session, family_id=pair.target_id, current=current)


async def request(session, pair, redis):
    return await routes.request_connection(
        pair.source_id,
        ConnectionCreate(connection_code=pair.raw),
        Request({"type": "http", "headers": [(b"authorization", b"Bearer race")]}),
        await current_for(session, pair.source_user_id),
        session,
        redis,
    )


async def counts(pg_race, pair):
    async with pg_race.observer() as session:
        # Scalar rows survive the observer's rollback; ORM instances are expired by it.
        connections = (
            await session.execute(
                select(UnitConnection.status).where(
                    UnitConnection.requester_family_id.in_([pair.source_id, pair.target_id])
                )
            )
        ).all()
        notifications = await session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.family_id == pair.target_id, Notification.kind == "connection_request"
            )
        )
        return connections, notifications


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("mutation", ["rotate", "revoke"])
async def test_rotation_or_revocation_wins_before_request(
    pg_race, code_pair, real_auth_redis, monkeypatch, mutation
):
    pair = code_pair
    checkpoint = pg_race.checkpoint("connection-code-winner")
    checkpoint.start.set()
    ready = asyncio.Event()
    pids = {}
    original = routes.resolve_connection_code

    async def resolved_before_winner(*args, **kwargs):
        candidate = await original(*args, **kwargs)
        ready.set()
        await checkpoint.arrived.wait()
        return candidate

    monkeypatch.setattr(routes, "resolve_connection_code", resolved_before_winner)

    async def holder():
        await ready.wait()
        async with pg_race.participant("winner") as participant:
            pids["holder"] = participant.pid
            await mutate(participant.session, pair, mutation)
            await checkpoint.pause()
            await participant.session.commit()

    async def waiter():
        async with pg_race.participant("request") as participant:
            pids["waiter"] = participant.pid
            # Retain an intentionally stale ORM instance across the winner's commit.
            stale = await participant.session.scalar(
                select(ConnectionCode).where(ConnectionCode.family_id == pair.target_id)
            )
            with pytest.raises(HTTPException) as caught:
                await request(participant.session, pair, real_auth_redis)
            assert caught.value.status_code == 404
            assert caught.value.detail["code"] == "connection_code_invalid"
            assert stale is not None

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, checkpoint, pids))
    rows, notifications = await counts(pg_race, pair)
    assert len(rows) == 0
    assert notifications == 0


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("mutation", ["rotate", "revoke"])
async def test_request_commits_before_rotation_or_revocation(
    pg_race, code_pair, real_auth_redis, monkeypatch, mutation
):
    pair = code_pair
    checkpoint = pg_race.checkpoint("connection-request-winner")
    checkpoint.start.set()
    pids = {}

    async def holder():
        async with pg_race.participant("request") as participant:
            pids["holder"] = participant.pid
            real_commit = participant.session.commit

            async def paused_commit():
                await participant.session.flush()
                await checkpoint.pause()
                await real_commit()

            monkeypatch.setattr(participant.session, "commit", paused_commit)
            response = await request(participant.session, pair, real_auth_redis)
            assert response.status.value == "pending"
            # Direct handler returns its typed 201 body; HTTP status is declared by the route.

    async def waiter():
        await checkpoint.arrived.wait()
        async with pg_race.participant("mutation") as participant:
            pids["waiter"] = participant.pid
            await mutate(participant.session, pair, mutation)
            await participant.session.commit()

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, checkpoint, pids))
    rows, notifications = await counts(pg_race, pair)
    assert len(rows) == 1
    assert notifications == 1
    assert rows[0].status.value == "pending"
    async with pg_race.observer() as session:
        with pytest.raises(HTTPException) as caught:
            await resolve_connection_code(session, raw=pair.raw)
        assert caught.value.status_code == 404


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("initial", ["absent", "present"])
async def test_parallel_mints_have_one_last_committed_hash(pg_race, code_pair, initial):
    pair = code_pair
    if initial == "absent":
        async with pg_race.observer() as session:
            await session.execute(
                delete(ConnectionCode).where(ConnectionCode.family_id == pair.target_id)
            )
            await session.commit()
    cp = pg_race.checkpoint("mint-winner")
    cp.start.set()
    pids = {}

    async def holder():
        async with pg_race.participant("first-mint") as p:
            pids["holder"] = p.pid
            issued = await mutate(p.session, pair, "rotate")
            await cp.pause()
            await p.session.commit()
            return issued.code

    async def waiter():
        await cp.arrived.wait()
        async with pg_race.participant("second-mint") as p:
            pids["waiter"] = p.pid
            issued = await mutate(p.session, pair, "rotate")
            await p.session.commit()
            return issued.code

    first, last, _ = await pg_race.run(
        holder, waiter, lambda: observe_and_release(pg_race, cp, pids)
    )
    assert first != last
    async with pg_race.observer() as session:
        rows = (
            await session.scalars(
                select(ConnectionCode).where(ConnectionCode.family_id == pair.target_id)
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].token_hash == connection_code_hash(last)
        with pytest.raises(HTTPException):
            await resolve_connection_code(session, raw=first)
        assert (await resolve_connection_code(session, raw=last)).family_id == pair.target_id


@pytest.mark.parametrize("source_first", [True, False])
async def test_opposite_direction_requests_leave_one_active_pair(
    pg_race, code_pair, real_auth_redis, monkeypatch
):
    pair = code_pair
    async with pg_race.observer() as session:
        issued = await mint_connection_code(
            session,
            family_id=pair.source_id,
            current=await current_for(session, pair.source_user_id),
        )
        await session.commit()
    reverse = replace(
        pair,
        source_id=pair.target_id,
        target_id=pair.source_id,
        source_user_id=pair.target_user_id,
        target_user_id=pair.source_user_id,
        raw=issued.code,
    )
    cp = pg_race.checkpoint("pending-winner")
    cp.start.set()
    pids = {}

    async def holder():
        async with pg_race.participant("forward") as p:
            pids["holder"] = p.pid
            commit = p.session.commit

            async def pause_commit():
                await p.session.flush()
                await cp.pause()
                await commit()

            monkeypatch.setattr(p.session, "commit", pause_commit)
            return await request(p.session, pair, real_auth_redis)

    async def waiter():
        await cp.arrived.wait()
        async with pg_race.participant("reverse") as p:
            pids["waiter"] = p.pid
            with pytest.raises(HTTPException) as caught:
                await request(p.session, reverse, real_auth_redis)
            assert caught.value.status_code == 409

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, cp, pids))
    rows, notifications = await counts(pg_race, pair)
    assert len(rows) == 1
    assert notifications == 1


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("change", ["demote", "remove", "expiry"])
async def test_request_rechecks_policy_after_wait(pg_race, code_pair, change):
    from app.services.connection_codes import _lock_connection_families

    pair = code_pair
    cp = pg_race.checkpoint("policy-winner")
    cp.start.set()
    pids = {}
    ready = asyncio.Event()

    async def holder():
        await ready.wait()
        async with pg_race.participant("policy-change") as p:
            pids["holder"] = p.pid
            await _lock_connection_families(p.session, (pair.source_id, pair.target_id))
            if change == "expiry":
                row = await p.session.scalar(
                    select(ConnectionCode).where(ConnectionCode.family_id == pair.target_id)
                )
                row.expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
            else:
                membership = await p.session.scalar(
                    select(Membership).where(
                        Membership.family_id == pair.source_id,
                        Membership.user_id == pair.source_user_id,
                    )
                )
                if change == "demote":
                    membership.role = Role.viewer
                else:
                    await p.session.delete(membership)
            await p.session.flush()
            await cp.pause()
            await p.session.commit()

    async def waiter():
        async with pg_race.participant("request-policy") as p:
            pids["waiter"] = p.pid
            candidate = await resolve_connection_code(p.session, raw=pair.raw)
            current = await current_for(p.session, pair.source_user_id)
            await p.session.scalar(select(Membership).where(Membership.family_id == pair.source_id))
            ready.set()
            await cp.arrived.wait()
            with pytest.raises(HTTPException) as caught:
                await lock_connection_code_target(
                    p.session, source_family_id=pair.source_id, candidate=candidate, current=current
                )
            assert caught.value.status_code == (404 if change == "expiry" else 403)

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, cp, pids))
    assert await counts(pg_race, pair) == ([], 0)


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("operation", ["request", "mint"])
async def test_erasure_cut_wins_before_discovery_write(pg_race, code_pair, operation):
    from app.services.erasure.cut import cut_family

    pair = code_pair
    # Keep the target login in its other existing household, avoiding reprovisioning.
    async with pg_race.observer() as session:
        session.add(
            Membership(family_id=pair.source_id, user_id=pair.target_user_id, role=Role.member)
        )
        await session.commit()
    cp = pg_race.checkpoint("erasure-winner")
    cp.start.set()
    ready = asyncio.Event()
    pids = {}

    async def holder():
        await ready.wait()
        async with pg_race.participant("cut") as p:
            pids["holder"] = p.pid
            await cut_family(
                p.session,
                pair.target_id,
                requested_by=pair.target_user_id,
                via="operator",
                actor_id="synthetic-race",
            )
            await p.session.flush()
            await cp.pause()
            await p.session.commit()

    async def waiter():
        async with pg_race.participant("after-cut") as p:
            pids["waiter"] = p.pid
            candidate = await resolve_connection_code(p.session, raw=pair.raw)
            actor = await current_for(
                p.session, pair.source_user_id if operation == "request" else pair.target_user_id
            )
            ready.set()
            await cp.arrived.wait()
            with pytest.raises(HTTPException) as caught:
                if operation == "request":
                    await lock_connection_code_target(
                        p.session,
                        source_family_id=pair.source_id,
                        candidate=candidate,
                        current=actor,
                    )
                else:
                    await mint_connection_code(p.session, family_id=pair.target_id, current=actor)
            assert caught.value.status_code == (404 if operation == "request" else 403)

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, cp, pids))
    assert await counts(pg_race, pair) == ([], 0)
    async with pg_race.observer() as session:
        assert (
            await session.scalar(
                select(ConnectionCode.id).where(ConnectionCode.family_id == pair.target_id)
            )
            is None
        )


@pytest.mark.parametrize("source_first", [True, False])
@pytest.mark.parametrize("operation", ["rotate", "revoke"])
@pytest.mark.parametrize("change", ["demote", "remove"])
async def test_code_mutation_rechecks_admin_after_wait(pg_race, code_pair, operation, change):
    from app.services.connection_codes import _lock_connection_families

    pair = code_pair
    cp = pg_race.checkpoint("admin-winner")
    cp.start.set()
    ready = asyncio.Event()
    pids = {}

    async def holder():
        await ready.wait()
        async with pg_race.participant("admin-change") as p:
            pids["holder"] = p.pid
            await _lock_connection_families(p.session, (pair.target_id,))
            membership = await p.session.scalar(
                select(Membership).where(
                    Membership.family_id == pair.target_id,
                    Membership.user_id == pair.target_user_id,
                )
            )
            if change == "demote":
                membership.role = Role.viewer
            else:
                await p.session.delete(membership)
            await p.session.flush()
            await cp.pause()
            await p.session.commit()

    async def waiter():
        async with pg_race.participant("stale-admin") as p:
            pids["waiter"] = p.pid
            await p.session.scalar(select(Membership).where(Membership.family_id == pair.target_id))
            ready.set()
            await cp.arrived.wait()
            with pytest.raises(HTTPException) as caught:
                await mutate(p.session, pair, operation)
            assert caught.value.status_code == 403

    await pg_race.run(holder, waiter, lambda: observe_and_release(pg_race, cp, pids))
    async with pg_race.observer() as session:
        assert (await resolve_connection_code(session, raw=pair.raw)).family_id == pair.target_id


@pytest.mark.parametrize("source_first", [True, False])
async def test_expiry_clock_is_fresh_after_lock_wait(pg_race, code_pair, monkeypatch):
    from types import SimpleNamespace

    from app.services import connection_codes as service

    pair = code_pair
    start = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)
    expiry = start + dt.timedelta(days=1)
    clock = [start]

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(
        service, "dt", SimpleNamespace(datetime=Clock, UTC=dt.UTC, timedelta=dt.timedelta)
    )
    async with pg_race.observer() as session:
        row = await session.scalar(
            select(ConnectionCode).where(ConnectionCode.family_id == pair.target_id)
        )
        row.expires_at = expiry
        await session.commit()
    cp = pg_race.checkpoint("expiry-clock")
    cp.start.set()
    ready = asyncio.Event()
    pids = {}

    async def holder():
        await ready.wait()
        async with pg_race.participant("clock-holder") as p:
            pids["holder"] = p.pid
            await service._lock_connection_families(p.session, (pair.target_id,))
            await cp.pause()
            await p.session.commit()

    async def waiter():
        async with pg_race.participant("expiring-request") as p:
            pids["waiter"] = p.pid
            candidate = await resolve_connection_code(p.session, raw=pair.raw)
            current = await current_for(p.session, pair.source_user_id)
            ready.set()
            await cp.arrived.wait()
            with pytest.raises(HTTPException) as caught:
                await lock_connection_code_target(
                    p.session, source_family_id=pair.source_id, current=current, candidate=candidate
                )
            assert caught.value.status_code == 404
            assert caught.value.detail["code"] == "connection_code_invalid"

    async def observe():
        await cp.arrived.wait()
        while "waiter" not in pids:
            await asyncio.sleep(0)
        await pg_race.assert_blocked(pids["waiter"], pids["holder"])
        clock[0] = expiry
        cp.release.set()

    await pg_race.run(holder, waiter, observe)
    assert await counts(pg_race, pair) == ([], 0)
