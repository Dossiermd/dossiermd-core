# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""PostgreSQL proof: composable issuance, reuse finality and notice delivery.

Real participants on distinct backends, an observed blocking edge where a lock is shared,
and fresh observer reads. The second half of the file drives the HTTP races
over the real ASGI app: two concurrent requests, an end state read through a fresh
observer. Needs PostgreSQL and Redis:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... DM_TEST_MIGRATION_DATABASE_URL=... \
      python -m pytest -p no:cacheprovider -W ignore tests/test_session_enforcement_pg.py
"""

import asyncio
import contextlib
import contextvars
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AuthSecurityNotice,
    AuthSession,
    LegacyRefreshExchange,
    Notification,
    RefreshCredential,
    User,
    UserDevice,
)
from app.models.audit import AuditAction, AuditLog
from app.services import auth_security_notices as notices
from app.services import legacy_sessions as legacy_core
from app.services import sessions as core
from app.services.api_key import lock_credential_user
from tests.browser_session_cases import browser_case
from tests.pg_races import Checkpoint
from tests.session_cases import request_id, session_case
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_session_enforcement_http import (
    NEW_PASSWORD,
    _auth,
    _claims,
    _device_less_jwt,
    _expire_grace,
    _legacy_config,
    _native,
    _refresh,
    _roomy_store_deadline,  # autouse: no test here is about the 1 s store deadline
    _user,
    enforced_mode,
)


@pytest.mark.pg_race
async def test_replacement_rollback_preserves_old_authority(pg_race):
    async with session_case(pg_race) as c:
        old = await c.read_session()
        async with pg_race.participant("replacement") as p:
            user = await lock_credential_user(p.session, c.user_id)
            await core.revoke_user_sessions_locked(
                p.session,
                user=user,
                now=c.now + timedelta(seconds=1),
                reason="password_change",
                replacement_device_id=c.device_id,
            )
            await core.create_session_locked(
                p.session,
                principal=user,
                device_id=c.device_id,
                context=None,
                policy=c.policy,
                now=c.now + timedelta(seconds=1),
            )
            await p.session.rollback()
        assert (await c.read_session()).revoked_at is None
        assert (await c.device()).auth_epoch == old.device_epoch
        async with pg_race.observer() as observer:
            assert (
                await observer.scalar(select(User.token_version).where(User.id == c.user_id)) == 0
            )
            ids = await observer.scalars(
                select(AuthSession.id).where(AuthSession.user_id == c.user_id)
            )
            assert list(ids) == [old.id]


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["reuse", "rotate"])
async def test_reuse_and_rotation_have_monotonic_final_authority(pg_race, monkeypatch, first):
    async with session_case(pg_race) as c:
        successor = (await c.rotate(c.initial.refresh_token, request_id(1))).result
        gate = pg_race.checkpoint("before-first-commit")
        gate.start.set()
        waiter_started = asyncio.Event()
        pids, outcomes = {}, {}
        second = "rotate" if first == "reuse" else "reuse"

        async def actor(label):
            if label == second:
                await gate.arrived.wait()
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                commit = session.commit

                async def observed_commit():
                    if label == first:
                        await gate.pause()
                    await commit()

                monkeypatch.setattr(session, "commit", observed_commit)
                if label == second:
                    waiter_started.set()
                presented = c.initial.refresh_token if label == "reuse" else successor.refresh_token
                outcomes[label] = await core.rotate(
                    session,
                    **c.rotate_args(
                        presented,
                        request_id(2 if label == "reuse" else 3),
                        at=c.now + timedelta(seconds=31),
                    ),
                )

        async def observer():
            await waiter_started.wait()
            await pg_race.assert_blocked(pids[second], pids[first])
            gate.release.set()

        try:
            await pg_race.run(lambda: actor(first), lambda: actor(second), observer)
        finally:
            gate.release.set()
        assert outcomes["reuse"].failure.code == "revoked"
        if first == "rotate":
            assert outcomes["rotate"].result is not None
        else:
            assert outcomes["rotate"].failure.code == "revoked"
        assert (await c.read_session()).revoked_at is not None
        assert all(row.retry_envelope is None for row in await c.credentials())
        counts = await c.counts()
        assert counts.reuse_audits == 1
        # One durable intent, committed with the revocation, delivered at most once.
        assert counts.reuse_intents == 1 and counts.reuse_notices <= 1


async def _pending_factor_notice(c):
    async with c.harness.observer() as session:
        notice_id = await notices.enqueue_security_notice(
            session,
            user_id=c.user_id,
            session_id=None,
            kind="twofa_enable",
            event_key=notices.factor_event_key("twofa_enable", c.user_id, 1),
            now=c.now,
        )
        await session.commit()
    return notice_id


@pytest.mark.pg_race
@pytest.mark.parametrize("winner", ["a", "b"])
async def test_two_projectors_deliver_one_bell_row(pg_race, monkeypatch, winner):
    async with session_case(pg_race) as c:
        notice_id = await _pending_factor_notice(c)
        held = pg_race.checkpoint("projector-holds-notice")
        held.start.set()
        results, pids = {}, {}
        loser = "b" if winner == "a" else "a"

        async def project(label):
            if label == loser:
                await held.arrived.wait()
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                commit = session.commit

                async def gated_commit():
                    if label == winner:
                        await held.pause()
                    await commit()

                monkeypatch.setattr(session, "commit", gated_commit)
                results[label] = await notices.project_security_notice(
                    session, notice_id, now=c.now
                )
                await session.commit()

        async def observe():
            await held.arrived.wait()
            while loser not in pids:
                await asyncio.sleep(0)
            # The projector locks its target family first (a family erasure must be able to
            # make it wait there), so the second projector queues behind the first...
            await pg_race.assert_blocked(pids[loser], pids[winner])
            held.release.set()

        try:
            await pg_race.run(lambda: project(winner), lambda: project(loser), observe)
        finally:
            held.release.set()
        # ...and finds the notice delivered once the first commits: exactly one bell row.
        assert results[winner] is not None and results[loser] is None
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(Notification)
                    .where(Notification.source_record_id == notice_id)
                )
                == 1
            )
            assert (await session.get(AuthSecurityNotice, notice_id)).delivered_at is not None
        assert await notices.deliver_security_notices(pg_race.observer) == 0


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["projector", "delete"])
async def test_login_deletion_and_projector_serialize_in_either_order(pg_race, monkeypatch, first):
    """Review fold-in: the projector takes the account's KEY SHARE before the notice. A
    login deletion (users DELETE, whose cascade needs the notice row) and a delivery then
    wait on each other in one direction only, never deadlock."""
    from sqlalchemy import delete

    async with session_case(pg_race) as c:
        notice_id = await _pending_factor_notice(c)
        held = pg_race.checkpoint("first-holds-its-locks")
        held.start.set()
        second = "delete" if first == "projector" else "projector"
        pids, answers = {}, {}

        async def project():
            if second == "projector":
                await held.arrived.wait()
            async with pg_race.participant("projector") as participant:
                pids["projector"] = participant.pid
                session = participant.session
                await session.rollback()
                commit = session.commit

                async def gated_commit():
                    if first == "projector":
                        await held.pause()
                    await commit()

                monkeypatch.setattr(session, "commit", gated_commit)
                try:
                    answers["projected"] = await notices.project_security_notice(
                        session, notice_id, now=c.now
                    )
                    await session.commit()
                except notices.NoticeTargetUnavailable:
                    answers["projected"] = None
                    await session.rollback()

        async def delete_login():
            if second == "delete":
                await held.arrived.wait()
            async with pg_race.participant("delete") as participant:
                pids["delete"] = participant.pid
                await participant.session.execute(delete(User).where(User.id == c.user_id))
                if first == "delete":
                    await held.pause()
                await participant.session.commit()
                answers["deleted"] = True

        async def observe():
            await held.arrived.wait()
            while second not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids[second], pids[first])
            if second == "projector":
                async with pg_race.observer() as session:
                    query = await session.scalar(
                        text("SELECT query FROM pg_stat_activity WHERE pid=:p"),
                        {"p": pids["projector"]},
                    )
                    # The projector locks its target (family, then the member the login
                    # deletion's cascade touches) before the account, and the notice last:
                    # it waits on the account side, holding no notice lock.
                    assert "users" in query or "family_members" in query
                    assert "auth_security_notices" not in query
            held.release.set()

        try:
            await pg_race.run(project, delete_login, observe)
        finally:
            held.release.set()
        assert answers["deleted"] is True
        assert (answers["projected"] is not None) == (first == "projector")
        async with pg_race.observer() as session:
            assert await session.get(AuthSecurityNotice, notice_id) is None
            assert await session.get(User, c.user_id) is None


@pytest.mark.pg_race
async def test_projector_waits_for_a_family_erase_after_the_reuse_commit(pg_race):
    """The reuse revocation commits FIRST (it cannot run inside an erase: see
    ``test_reuse_revocation_waits_behind_an_in_flight_family_erase``). The separate
    projector then waits on the family behind the erase; an erased target leaves the notice
    pending and a later run delivers it."""
    from app.models import ErasureRequest, ErasureSideEffect, Family, Membership
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure.cut import cut_family
    from app.services.erasure.preparation import prepare_erasure

    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        pids, answers = {}, {}

        # Reuse revocation commits its durable intent first: it takes the account's credential
        # row lock, which a running family erasure holds, so it cannot run inside the erase.
        # Skip the immediate delivery so only the separate projector meets the erase.
        async def no_delivery(session, chain, now):
            return None

        answers["reuse"] = await c.rotate(
            c.initial.refresh_token,
            request_id(2),
            at=c.now + timedelta(seconds=31),
            write_reuse_notice=no_delivery,
        )
        family = pg_race.checkpoint("erase-family-held")
        family.start.set()

        async def erase():
            async with pg_race.participant("erase") as participant:
                pids["erase"] = participant.pid
                session = participant.session
                async with prepare_erasure(session, family_ids=[c.family_id]):
                    await acquire_family_crypto_lock(session, c.family_id, blocking=True)
                    await session.execute(
                        select(Family).where(Family.id == c.family_id).with_for_update()
                    )
                    await family.pause()
                    answers["erase"] = await cut_family(
                        session,
                        c.family_id,
                        requested_by=None,
                        via="operator",
                        actor_id=str(c.user_id),
                    )
                    await session.commit()

        async def reuse_then_project():
            await family.arrived.wait()
            async with pg_race.participant("projector") as participant:
                pids["projector"] = participant.pid
                # This account's notice only: the PG lane's database is shared and additive.
                notice_id = await participant.session.scalar(
                    select(AuthSecurityNotice.id).where(AuthSecurityNotice.user_id == c.user_id)
                )
                try:
                    answers["projected"] = await notices.project_security_notice(
                        participant.session, notice_id, now=c.now
                    )
                    await participant.session.commit()
                except notices.NoticeTargetUnavailable:
                    answers["projected"] = None
                    await participant.session.rollback()

        async def observe():
            await family.arrived.wait()
            while "projector" not in pids:
                await asyncio.sleep(0)
            async with pg_race.observer() as session:
                # The authority cut is already durable while the projector waits.
                while (
                    await session.scalar(
                        select(func.count())
                        .select_from(AuthSecurityNotice)
                        .where(AuthSecurityNotice.user_id == c.user_id)
                    )
                ) == 0:
                    await asyncio.sleep(0)
                assert (await session.get(AuthSession, c.initial.session_id)).revoked_at
            await pg_race.assert_blocked(pids["projector"], pids["erase"])
            async with pg_race.observer() as session:
                query, wait = (
                    await session.execute(
                        text("SELECT query, wait_event_type FROM pg_stat_activity WHERE pid=:p"),
                        {"p": pids["projector"]},
                    )
                ).one()
                assert wait == "Lock" and "families" in query
            family.release.set()

        try:
            await pg_race.run(erase, reuse_then_project, observe)
            assert answers["reuse"].failure.code == "revoked"
            counts = await c.counts()
            assert counts.reuse_intents == 1 and counts.reuse_audits == 1
            if answers["projected"] is None:
                assert counts.pending_intents == 1
            assert await c.deliver_notices() in (0, 1)
            assert (await c.counts()).pending_intents == 0
        finally:
            from sqlalchemy import delete

            async with pg_race.observer() as session:
                replacement = select(Membership.family_id).where(
                    Membership.user_id == c.user_id, Membership.family_id != c.family_id
                )
                await session.execute(delete(Family).where(Family.id.in_(replacement)))
                await session.execute(
                    delete(ErasureSideEffect).where(
                        ErasureSideEffect.request_id.in_(
                            select(ErasureRequest.id).where(
                                ErasureRequest.target_family_id == c.family_id
                            )
                        )
                    )
                )
                await session.execute(
                    delete(ErasureRequest).where(ErasureRequest.target_family_id == c.family_id)
                )
                await session.commit()


@pytest.mark.pg_race
async def test_reuse_revocation_waits_behind_an_in_flight_family_erase(pg_race):
    """Accepted behaviour ("refresh-reuse revocation waits"): a
    refresh-reuse revocation does NOT commit concurrently with a sole-member family erasure.
    ``prepare_erasure`` holds FOR NO KEY UPDATE on the candidate users and rotation locks the
    same user row, so the revocation queues behind the erase, commits only after the erasure
    step committed, and is bounded (it finishes once the erase releases; the erase here is
    held for a fraction of the 10 s lock timeout)."""
    from app.models import ErasureRequest, ErasureSideEffect, Family, Membership
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure.cut import cut_family
    from app.services.erasure.preparation import prepare_erasure

    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        pids, answers, order = {}, {}, []
        family = pg_race.checkpoint("erase-family-held-for-reuse")
        family.start.set()

        async def no_delivery(session, chain, now):
            return None

        async def erase():
            async with pg_race.participant("erase") as participant:
                pids["erase"] = participant.pid
                session = participant.session
                async with prepare_erasure(session, family_ids=[c.family_id]):
                    await acquire_family_crypto_lock(session, c.family_id, blocking=True)
                    await session.execute(
                        select(Family).where(Family.id == c.family_id).with_for_update()
                    )
                    await family.pause()
                    await cut_family(
                        session,
                        c.family_id,
                        requested_by=None,
                        via="operator",
                        actor_id=str(c.user_id),
                    )
                    await session.commit()
                    order.append("erase committed")

        async def reuse():
            await family.arrived.wait()
            async with asyncio.timeout(10):
                answers["reuse"] = await c.rotate(
                    c.initial.refresh_token,
                    request_id(2),
                    at=c.now + timedelta(seconds=31),
                    write_reuse_notice=no_delivery,
                )
            order.append("reuse committed")

        async def observe():
            await family.arrived.wait()
            async with asyncio.timeout(10):
                while True:
                    async with pg_race.observer() as session:
                        waiting = await session.scalar(
                            text(
                                "SELECT count(*) FROM pg_stat_activity "
                                "WHERE :erase = ANY(pg_blocking_pids(pid))"
                            ),
                            {"erase": pids["erase"]},
                        )
                    if waiting:
                        break
                    await asyncio.sleep(0.02)
            # While the erase is held, the revocation is not durable and nothing was audited.
            counts = await c.counts()
            assert counts.reuse_intents == 0 and counts.reuse_audits == 0
            assert order == []
            family.release.set()

        try:
            await pg_race.run(erase, reuse, observe)
            assert order == ["erase committed", "reuse committed"]
            assert answers["reuse"].failure.code == "revoked"
            counts = await c.counts()
            assert counts.reuse_intents == 1 and counts.reuse_audits == 1
        finally:
            family.release.set()
            from sqlalchemy import delete

            async with pg_race.observer() as session:
                replacement = select(Membership.family_id).where(
                    Membership.user_id == c.user_id, Membership.family_id != c.family_id
                )
                await session.execute(delete(Family).where(Family.id.in_(replacement)))
                await session.execute(
                    delete(ErasureSideEffect).where(
                        ErasureSideEffect.request_id.in_(
                            select(ErasureRequest.id).where(
                                ErasureRequest.target_family_id == c.family_id
                            )
                        )
                    )
                )
                await session.execute(
                    delete(ErasureRequest).where(ErasureRequest.target_family_id == c.family_id)
                )
                await session.commit()


@pytest.mark.pg_race
async def test_targeted_access_cut_leaves_sibling_and_version(pg_race):
    async with session_case(pg_race) as c:
        sibling = await c.create(device_id=None)
        await c.logout(c.initial.refresh_token)
        async with pg_race.observer() as session:
            assert await session.scalar(select(User.token_version).where(User.id == c.user_id)) == 0
            assert (await session.get(AuthSession, sibling.result.session_id)).revoked_at is None
        alive = await c.rotate(sibling.result.refresh_token, request_id(9))
        assert alive.failure is None


# --- The A-owned HTTP races over the real ASGI app ------------------------------
#
# Two concurrent requests, an end state read through a fresh observer. ``held`` runs the
# first request up to its authority commit (locks taken, nothing durable), starts the
# second only then, waits until PostgreSQL reports a backend blocked behind it, and
# releases: a deterministic "A then B" order with the blocking edge observed. ``free``
# fires both at once (with a bounded rendezvous at the account lock) and the assertions
# hold for either winner. Every test works on a fresh unique account (additive data).

_actor: contextvars.ContextVar[str | None] = contextvars.ContextVar("race_actor", default=None)
_BLOCKED = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
)
_REFUSED = ("revoked", "device_revoked")


async def _until_blocked(pg_race, waiter):
    async with pg_race.observer() as session:
        async with asyncio.timeout(10):
            while True:
                if waiter.done():
                    raise AssertionError("the second request finished instead of waiting")
                if await session.scalar(_BLOCKED):
                    return
                # pg_stat_activity is a per-transaction snapshot: end it, or a waiter that
                # blocks after the first poll is never seen.
                await session.rollback()
                await asyncio.sleep(0.02)


def _rendezvous(monkeypatch, wait=0.5):
    """Best effort: the first two requests reaching the account lock leave together.

    Every patient path takes that lock through ``lock_credential_user``: the core by its
    own module name (``_lock_principal`` for rotation/logout/exchange, ``revoke_all``) and
    password replacement by the route module's imported name, so both names are wrapped.
    """
    import app.api.auth as auth_api

    arrived, both = set(), asyncio.Event()

    def gated(real):
        async def lock(*args, **kwargs):
            task = asyncio.current_task()
            if task not in arrived and len(arrived) < 2:
                arrived.add(task)
                if len(arrived) == 2:
                    both.set()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(both.wait(), wait)
            return await real(*args, **kwargs)

        return lock

    for module in (core, auth_api):
        monkeypatch.setattr(module, "lock_credential_user", gated(module.lock_credential_user))


async def race(pg_race, monkeypatch, held, first, second):
    """Run two zero-argument request coroutines; returns (first_reply, second_reply)."""
    if not held:
        _rendezvous(monkeypatch)
        async with asyncio.timeout(60):
            return tuple(await asyncio.gather(first(), second()))
    gate = Checkpoint()
    gate.start.set()
    real_commit, spent = AsyncSession.commit, False

    async def gated_commit(self):
        nonlocal spent
        if _actor.get() == "first" and not spent:
            spent = True
            await gate.pause()
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", gated_commit)

    async def actor(label, request):
        _actor.set(label)
        return await request()

    tasks = []
    try:
        async with asyncio.timeout(60):
            tasks.append(asyncio.create_task(actor("first", first)))
            arrived = asyncio.create_task(gate.arrived.wait())
            await asyncio.wait({tasks[0], arrived}, return_when=asyncio.FIRST_COMPLETED)
            assert gate.arrived.is_set(), "the held request ended without reaching its commit"
            tasks.append(asyncio.create_task(actor("second", second)))
            await _until_blocked(pg_race, tasks[1])
            gate.release.set()
            return tuple(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        raise
    finally:
        gate.release.set()


async def snapshot(pg_race, user_id):
    """Plain committed values for one account, read on a fresh connection."""
    async with pg_race.observer() as s:
        chains = (
            await s.execute(
                select(
                    AuthSession.id,
                    AuthSession.revoked_at,
                    AuthSession.current_generation,
                    AuthSession.transport,
                    AuthSession.device_id,
                ).where(AuthSession.user_id == user_id)
            )
        ).all()
        return SimpleNamespace(
            tv=await s.scalar(select(User.token_version).where(User.id == user_id)),
            chains=chains,
            live=[c for c in chains if c.revoked_at is None],
            creds=(
                await s.execute(
                    select(
                        RefreshCredential.session_id,
                        RefreshCredential.generation,
                        RefreshCredential.retry_envelope,
                        RefreshCredential.accepted_request_id_hashes,
                    )
                    .where(RefreshCredential.session_id.in_([c.id for c in chains]))
                    .order_by(RefreshCredential.session_id, RefreshCredential.generation)
                )
            ).all(),
            devices=(
                await s.execute(
                    select(UserDevice.id, UserDevice.auth_epoch, UserDevice.revoked_at).where(
                        UserDevice.user_id == user_id
                    )
                )
            ).all(),
            reuse_audits=await s.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.actor_id == str(user_id), AuditLog.action == AuditAction.session_reuse
                )
            ),
            reuse_intents=await s.scalar(
                select(func.count())
                .select_from(AuthSecurityNotice)
                .where(
                    AuthSecurityNotice.user_id == user_id,
                    AuthSecurityNotice.kind == "session_reuse",
                )
            ),
        )


async def _logout_audits(pg_race, device_id):
    async with pg_race.observer() as s:
        return await s.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == AuditAction.logout, AuditLog.resource == str(device_id))
        )


async def _account(client, tag):
    email = f"{tag}-{uuid4().hex[:12]}@example.com"
    pair = await _register(client, email, f"{tag}-{uuid4().hex[:8]}")
    return pair, await _user(email)


def _refused(reply, *codes):
    assert reply.status_code == 401, (reply.status_code, reply.text)
    assert reply.json()["detail"]["code"] in (codes or _REFUSED), reply.text


async def _assert_dead(client, body):
    """A pair issued by a request that lost to a later cut carries no authority."""
    assert (await client.get("/me", headers=_auth(body["access_token"]))).status_code == 401
    _refused(await _refresh(client, body["refresh_token"], request_id(900)))


def _no_envelopes(snap):
    assert all(row.retry_envelope is None for row in snap.creds)


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
@pytest.mark.parametrize("same_id", [True, False], ids=["same_request_id", "different_request_id"])
async def test_same_predecessor_yields_exactly_one_successor(
    pg_client, pg_race, enforced_mode, monkeypatch, held, same_id
):
    pair, user = await _account(pg_client, "race-same")
    ids = (request_id(1), request_id(1) if same_id else request_id(2))
    first, second = await race(
        pg_race,
        monkeypatch,
        held,
        lambda: _refresh(pg_client, pair["refresh_token"], ids[0]),
        lambda: _refresh(pg_client, pair["refresh_token"], ids[1]),
    )
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json()["refresh_token"] == second.json()["refresh_token"]
    assert first.json()["refresh_generation"] == second.json()["refresh_generation"] == 1
    snap = await snapshot(pg_race, user.id)
    [chain] = snap.chains
    assert chain.revoked_at is None and chain.current_generation == 1
    assert [row.generation for row in snap.creds] == [0, 1]  # one successor, never a second
    assert len(snap.creds[0].accepted_request_id_hashes) == (1 if same_id else 2)
    assert snap.tv == 0
    me = await pg_client.get("/me", headers=_auth(first.json()["access_token"]))
    assert me.status_code == 200


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
@pytest.mark.parametrize("first", ["reuse", "rotate"])
async def test_http_reuse_and_successor_rotation_end_in_one_revoked_chain(
    pg_client, pg_race, enforced_mode, monkeypatch, held, first
):
    pair, user = await _account(pg_client, "race-reuse")
    successor = await _refresh(pg_client, pair["refresh_token"], request_id(1))
    assert successor.status_code == 200, successor.text
    await _expire_grace(pair["session_id"])
    requests = {
        "reuse": lambda: _refresh(pg_client, pair["refresh_token"], request_id(2)),
        "rotate": lambda: _refresh(pg_client, successor.json()["refresh_token"], request_id(3)),
    }
    other = "rotate" if first == "reuse" else "reuse"
    answers = dict(
        zip(
            (first, other),
            await race(pg_race, monkeypatch, held, requests[first], requests[other]),
            strict=True,
        )
    )
    _refused(answers["reuse"], "revoked")
    rotated = answers["rotate"]
    if held:
        assert rotated.status_code == (200 if first == "rotate" else 401), rotated.text
    else:
        assert rotated.status_code in (200, 401), rotated.text
    if rotated.status_code == 401:
        _refused(rotated, "revoked")
    snap = await snapshot(pg_race, user.id)
    assert [c.revoked_at is not None for c in snap.chains] == [True] and snap.tv == 0
    _no_envelopes(snap)
    # One audit and one durable account intent, however the two requests interleaved.
    assert snap.reuse_audits == 1 and snap.reuse_intents == 1
    await _assert_dead(pg_client, successor.json())
    if rotated.status_code == 200:
        await _assert_dead(pg_client, rotated.json())


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
@pytest.mark.parametrize("first", ["refresh", "logout"])
async def test_http_refresh_vs_logout_ends_with_the_install_signed_out(
    pg_client, pg_race, enforced_mode, monkeypatch, held, first
):
    pair, user = await _account(pg_client, "race-logout")
    device_id = _claims(pair["access_token"])["did"]
    requests = {
        "refresh": lambda: _refresh(pg_client, pair["refresh_token"], request_id(1)),
        "logout": lambda: pg_client.post(
            "/auth/logout", json={"refresh_token": pair["refresh_token"]}
        ),
    }
    other = "logout" if first == "refresh" else "refresh"
    answers = dict(
        zip(
            (first, other),
            await race(pg_race, monkeypatch, held, requests[first], requests[other]),
            strict=True,
        )
    )
    assert answers["logout"].status_code == 204, answers["logout"].text
    refreshed = answers["refresh"].status_code == 200
    if held:
        assert refreshed == (first == "refresh"), answers["refresh"].text
    if not refreshed:
        _refused(answers["refresh"])
    snap = await snapshot(pg_race, user.id)
    [chain] = snap.chains
    assert chain.revoked_at is not None and snap.tv == 0  # targeted: no account cut
    assert [row.generation for row in snap.creds] == ([0, 1] if refreshed else [0])
    _no_envelopes(snap)
    [device] = snap.devices
    assert device.revoked_at is not None
    assert await _logout_audits(pg_race, device_id) == 1
    if refreshed:
        await _assert_dead(pg_client, answers["refresh"].json())


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
async def test_http_refresh_vs_revoke_all_cuts_the_account_exactly_once(
    pg_client, pg_race, enforced_mode, monkeypatch, held
):
    pair, user = await _account(pg_client, "race-revoke-all")
    refreshed, cut = await race(
        pg_race,
        monkeypatch,
        held,
        lambda: _refresh(pg_client, pair["refresh_token"], request_id(1)),
        lambda: pg_client.post("/me/devices/revoke-all", headers=_auth(pair["access_token"])),
    )
    assert cut.status_code == 204, cut.text
    if held:
        assert refreshed.status_code == 200, refreshed.text
    snap = await snapshot(pg_race, user.id)
    assert snap.tv == 1  # one bump whichever request won
    assert snap.live == [] and all(d.revoked_at is not None for d in snap.devices)
    _no_envelopes(snap)
    if refreshed.status_code == 200:
        await _assert_dead(pg_client, refreshed.json())
    else:
        _refused(refreshed)
    await _assert_dead(pg_client, pair)


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
async def test_http_refresh_vs_password_replacement_leaves_one_replacement_session(
    pg_client, pg_race, enforced_mode, monkeypatch, held
):
    pair, user = await _account(pg_client, "race-replace")
    refreshed, replaced = await race(
        pg_race,
        monkeypatch,
        held,
        lambda: _refresh(pg_client, pair["refresh_token"], request_id(1)),
        lambda: pg_client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(pair["access_token"]),
        ),
    )
    assert replaced.status_code == 200, replaced.text
    claims = _native(replaced.json())
    assert claims["tv"] == 1
    if held:
        assert refreshed.status_code == 200, refreshed.text
    snap = await snapshot(pg_race, user.id)
    assert snap.tv == 1  # exactly one bump
    assert [str(c.id) for c in snap.live] == [replaced.json()["session_id"]]
    _no_envelopes(snap)
    assert len(snap.chains) == 2  # the retired original and the replacement
    if refreshed.status_code == 200:
        await _assert_dead(pg_client, refreshed.json())
    else:
        _refused(refreshed)
    await _assert_dead(pg_client, pair)
    me = await pg_client.get("/me", headers=_auth(replaced.json()["access_token"]))
    assert me.status_code == 200


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
@pytest.mark.parametrize("first", ["change", "recovery"])
async def test_http_lost_change_recovery_vs_the_change_itself(
    pg_client, pg_race, enforced_mode, monkeypatch, held, first
):
    """The client gives its change up and asks for the outcome while the server still works
    on it: it gets the new session, or the change never happens. Never a revoked answer."""
    pair, user = await _account(pg_client, "race-lost-change")
    change_id = request_id(803)

    def change():
        return pg_client.post(
            "/auth/change-password",
            json={
                "current_password": PASSWORD,
                "new_password": NEW_PASSWORD,
                "change_id": change_id,
            },
            headers=_auth(pair["access_token"]),
        )

    def recover():
        return pg_client.post(
            "/auth/refresh",
            json={
                "refresh_token": pair["refresh_token"],
                "request_id": request_id(1),
                "change_id": change_id,
            },
        )

    requests = (change, recover) if first == "change" else (recover, change)
    answers = await race(pg_race, monkeypatch, held, *requests)
    changed, recovered = answers if first == "change" else reversed(answers)
    assert recovered.status_code == 200, recovered.text
    snap = await snapshot(pg_race, user.id)
    assert [str(c.id) for c in snap.live] == [recovered.json()["session_id"]]
    if changed.status_code == 200:
        assert snap.tv == 1
        assert recovered.json()["refresh_token"] == changed.json()["refresh_token"]
    else:
        assert changed.status_code == 409, changed.text
        assert changed.json()["detail"]["code"] == "change_superseded"
        assert snap.tv == 0 and recovered.json()["session_id"] == pair["session_id"]
    if held:
        assert changed.status_code == (200 if first == "change" else 409)


@pytest.mark.pg_race
@pytest.mark.parametrize("held", [True, False], ids=["held", "free"])
@pytest.mark.parametrize("same_digest", [True, False], ids=["same_digest", "distinct_digests"])
async def test_http_concurrent_device_less_digests_cut_the_account_once(
    pg_client, pg_race, enforced_mode, monkeypatch, held, same_digest
):
    settings = enforced_mode.settings
    _legacy_config(settings, monkeypatch)
    monkeypatch.setattr(settings, "session_mode", "prepare")
    _, user = await _account(pg_client, "race-device-less")  # prepare: a JWT pair, no session
    monkeypatch.setattr(settings, "session_mode", "enforce")
    tokens = [_device_less_jwt(settings, user.id), _device_less_jwt(settings, user.id, days_ago=2)]
    if same_digest:
        tokens[1] = tokens[0]
    try:
        first, second = await race(
            pg_race,
            monkeypatch,
            held,
            lambda: _refresh(pg_client, tokens[0], request_id(1)),
            lambda: _refresh(pg_client, tokens[1], request_id(2)),
        )
        snap = await snapshot(pg_race, user.id)
        assert snap.tv == 1  # the first exchange cuts the version; nothing else bumps it
        assert len(snap.chains) == 1 and len(snap.live) == 1
        async with pg_race.observer() as s:
            recorded = (
                await s.scalars(
                    select(LegacyRefreshExchange.secret_hash).where(
                        LegacyRefreshExchange.session_id == snap.chains[0].id
                    )
                )
            ).all()
        if same_digest:
            assert first.status_code == second.status_code == 200, (first.text, second.text)
            assert first.json()["session_id"] == second.json()["session_id"]
            assert first.json()["refresh_token"] == second.json()["refresh_token"]
        else:
            assert sorted([first.status_code, second.status_code]) == [200, 401]
            loser = first if first.status_code == 401 else second
            _refused(loser, "revoked")  # unidentified history died with the cut
        assert len(recorded) == 1
    finally:
        async with pg_race.observer() as s:
            await s.execute(
                delete(LegacyRefreshExchange).where(
                    LegacyRefreshExchange.secret_hash.in_(
                        [legacy_core._legacy_digest(t) for t in tokens]
                    )
                )
            )
            await s.commit()


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["native", "browser"])
async def test_http_native_and_browser_legacy_exchanges_admit_one_transport(
    pg_race, monkeypatch, first
):
    """One historical token presented to /auth/refresh (native) and /auth/legacy-exchange
    (browser) at once: the first commit records the digest for its transport; the other
    transport is refused as revoked and creates nothing. Both orders, blocking edge observed."""
    import app.api.auth as auth_api

    async with browser_case(pg_race, legacy=True) as c:
        now = c.core.now

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        # The native route reads the process clock and settings; align both with the case.
        monkeypatch.setattr(auth_api, "datetime", Frozen)
        monkeypatch.setattr(auth_api, "get_settings", lambda: c.settings)
        legacy = await c.legacy_pair()
        digest = legacy_core._legacy_digest(legacy)
        await c.reserve()
        native = AsyncClient(
            transport=ASGITransport(app=c.app), base_url="https://app.eu.example.org"
        )
        requests = {
            "native": lambda: native.post(
                "/auth/refresh", json={"refresh_token": legacy, "request_id": request_id(41)}
            ),
            "browser": lambda: c.exchange(legacy, request_id(42)),
        }
        other = "browser" if first == "native" else "native"
        try:
            async with native:
                answers = dict(
                    zip(
                        (first, other),
                        await race(pg_race, monkeypatch, True, requests[first], requests[other]),
                        strict=True,
                    )
                )
            assert answers[first].status_code == 200, answers[first].text
            _refused(answers[other], "revoked")
            snap = await snapshot(pg_race, c.core.user_id)
            [chain] = snap.chains
            assert chain.transport == first and chain.revoked_at is None
            assert [d.auth_epoch for d in snap.devices] == [1]  # one epoch advance
            async with pg_race.observer() as s:
                rows = (
                    await s.execute(
                        select(LegacyRefreshExchange.transport).where(
                            LegacyRefreshExchange.secret_hash == digest
                        )
                    )
                ).all()
            assert [row.transport for row in rows] == [first]
        finally:
            async with pg_race.observer() as s:
                await s.execute(
                    delete(LegacyRefreshExchange).where(LegacyRefreshExchange.secret_hash == digest)
                )
                await s.commit()


# --- The rollback floor on PostgreSQL -------------------------------------


@pytest.mark.pg_race
async def test_startup_cannot_reopen_prepare_over_opaque_sessions(pg_race):
    from app.config import Settings

    async with session_case(pg_race) as c:
        settings = Settings(_env_file=None, environment="development", session_mode="prepare")
        async with pg_race.observer() as session:
            with pytest.raises(
                ValueError, match="prepare cannot serve enforced authentication state"
            ):
                await core.validate_session_startup(session, settings)
        assert (await c.read_session()).revoked_at is None


@pytest.mark.pg_race
async def test_startup_cannot_reopen_prepare_with_a_cutoff_after_pruning(pg_race):
    from app.config import Settings

    settings = Settings(
        _env_file=None,
        environment="development",
        session_mode="prepare",
        legacy_issuance_cutoff="2026-11-02T12:00:00Z",
    )
    async with pg_race.observer() as session:
        # "Pruned" inside this transaction only: the guard sees no session row, and the
        # rollback leaves the shared database untouched for other tests.
        await session.execute(delete(AuthSession))
        assert not await session.scalar(select(func.count()).select_from(AuthSession))
        with pytest.raises(ValueError, match="prepare cannot serve enforced authentication state"):
            await core.validate_session_startup(session, settings)
        await session.rollback()
