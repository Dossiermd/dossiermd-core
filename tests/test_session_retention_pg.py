"""Expiry proofs and bounded retention; PostgreSQL owns all lock claims."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select, text, update

from app.models import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    TotpUsedStep,
    User,
    UserDevice,
)
from app.services import sessions as core
from tests.pg_races import is_account_row_lock
from tests.session_cases import harness_policy, request_id, session_case

pytestmark = pytest.mark.pg


@pytest.mark.parametrize("transport", ["native", "browser"])
@pytest.mark.parametrize("first", ["sessions", "devices"])
async def test_device_sweep_cannot_cascade_retained_session_evidence(
    pg_race, monkeypatch, transport, first
):
    from app import db
    from app.services.retention import run_retention_sweep

    monkeypatch.setattr(db, "SessionLocal", pg_race.observer)
    async with session_case(pg_race, transport=transport) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        async with pg_race.observer() as session:
            await core.revoke_device_chains(
                session,
                user_id=c.user_id,
                device_id=c.device_id,
                now=c.now + timedelta(days=1),
                reason="device_revoke",
            )
            await session.commit()
        credentials = await c.credentials()
        deadline = c.now + timedelta(days=120)  # 90-day absolute life + 30 days.
        for at in (c.now + timedelta(days=32), deadline - timedelta(microseconds=1)):
            if first == "sessions":
                await c.prune(at=at)
            # The additive PG database can contain other eligible revoked devices;
            # observe this fixture's parent and retained evidence, not global totals.
            await run_retention_sweep(now=at)
            assert await c.device() is not None
            if first == "devices":
                await c.prune(at=at)
            assert await c.device() is not None
            assert await c.read_session() is not None
            retained = await c.credentials()
            assert [row.secret_hash for row in retained] == [row.secret_hash for row in credentials]
            assert [row.accepted_request_id_hashes for row in retained] == [
                [core.hash_request_id(request_id(1))],
                [],
            ]

        if first == "devices":
            # Let the session pruner drain its own row budget before deleting parents.
            await run_retention_sweep(now=deadline)
            assert await c.device() is not None
        await c.prune(at=deadline)
        assert await c.read_session() is None
        assert await c.credentials() == []
        assert await c.device() is not None
        await run_retention_sweep(now=deadline)
        assert await c.device() is None


async def test_years_offline_expiry_proof_is_not_pruned(pg_race):
    async with session_case(pg_race) as c:
        rotated = await c.rotate(c.initial.refresh_token, request_id(1))
        years_later = c.now + timedelta(days=3650)
        await c.prune(at=years_later)
        before, device = await c.read_session(), await c.device()
        for raw, op in ((rotated.result.refresh_token, 2), (c.initial.refresh_token, 1)):
            expired = await c.rotate(raw, request_id(op), at=years_later)
            assert expired.failure.code == "refresh_expired"
        after = await c.read_session()
        assert (after.created_at, after.last_refreshed_at, after.idle_expires_at) == (
            before.created_at,
            before.last_refreshed_at,
            before.idle_expires_at,
        )
        assert (await c.device()).last_seen_at == device.last_seen_at
        replay = await c.rotate(c.initial.refresh_token, request_id(99), at=years_later)
        assert replay.failure.code == "revoked"
        assert (await c.read_session()).revoked_at is not None


async def test_external_restore_epoch_invalidates_recovered_chain(pg_race):
    async with session_case(pg_race) as c:
        policy = replace(c.policy, deployment_epoch=uuid4())
        answer = await c.rotate(c.initial.refresh_token, request_id(1), policy=policy)
        assert answer.result is None and answer.failure.code == "revoked"
        # The new epoch invalidates every retained chain in the shared database, not just this one.
        await c.prune(at=c.now + timedelta(days=3650), policy=policy, drain=True)
        assert await c.read_session() is None


async def test_new_epoch_prune_drains_past_other_retained_chains(pg_race):
    """CI 2026-11-13: ``prune`` is global and ordered by id, so under a new deployment epoch every
    retained chain in the shared database is eligible and one budgeted pass can miss this case's
    row (single pass: 6/6 misses with three other chains and batch=1). ``drain`` keeps passing."""
    from contextlib import AsyncExitStack

    async with AsyncExitStack() as stack:
        for _ in range(3):
            await stack.enter_async_context(session_case(pg_race))
        c = await stack.enter_async_context(session_case(pg_race))
        policy = replace(c.policy, deployment_epoch=uuid4())
        await c.rotate(c.initial.refresh_token, request_id(1), policy=policy)
        await c.prune(at=c.now + timedelta(days=3650), policy=policy, batch=1, drain=True)
        assert await c.read_session() is None


async def test_native_compacts_to_two_hashes_after_detail_window(pg_race):
    async with session_case(pg_race) as c:
        raw = c.initial.refresh_token
        for n in (1, 2, 3):
            answer = await c.rotate(raw, request_id(n))
            raw = answer.result.refresh_token
        await c.prune(at=c.now + timedelta(days=90))
        assert len(await c.credentials()) == 4
        assert all(row.retry_envelope is None for row in await c.credentials())
        await c.prune(at=c.now + timedelta(days=120))
        assert [row.generation for row in await c.credentials()] == [2, 3]
        assert (await c.credentials())[0].accepted_request_id_hashes == [
            core.hash_request_id(request_id(3))
        ]
        assert (await c.read_session()).created_at == c.now
        assert await c.prune(at=c.now + timedelta(days=3650)) == 0
        await c.advance_account_version()
        await c.prune(at=c.now + timedelta(days=3650))
        assert await c.read_session() is None


@pytest.mark.parametrize(
    "change,code",
    [
        ("inactive", "revoked"),
        ("deleted", "invalid"),
        ("tv", "revoked"),
        ("device_revoked", "device_revoked"),
        ("device_missing", "invalid"),
        ("device_foreign", "device_revoked"),
        ("epoch", "device_revoked"),
        ("deployment", "revoked"),
        ("random", "invalid"),
    ],
)
async def test_stronger_refusals_outrank_years_offline(pg_race, change, code):
    async with session_case(pg_race) as c:
        raw, policy = c.initial.refresh_token, c.policy
        async with pg_race.observer() as session:
            if change == "inactive":
                await session.execute(
                    update(User).where(User.id == c.user_id).values(is_active=False)
                )
            elif change == "deleted":
                await session.execute(delete(User).where(User.id == c.user_id))
            elif change == "tv":
                await session.execute(
                    update(User).where(User.id == c.user_id).values(token_version=1)
                )
            elif change == "device_revoked":
                await session.execute(
                    update(UserDevice).where(UserDevice.id == c.device_id).values(revoked_at=c.now)
                )
            elif change == "device_missing":
                await session.execute(delete(UserDevice).where(UserDevice.id == c.device_id))
            elif change == "device_foreign":
                other_id = uuid4()
                c.extra_user_ids.append(other_id)
                session.add(
                    User(
                        id=other_id,
                        email=f"{other_id.hex}@example.test",
                        password_hash="unused",
                        display_name="Test",
                    )
                )
                await session.flush()
                await session.execute(
                    update(UserDevice).where(UserDevice.id == c.device_id).values(user_id=other_id)
                )
            elif change == "epoch":
                await session.execute(
                    update(UserDevice)
                    .where(UserDevice.id == c.device_id)
                    .values(auth_epoch=UserDevice.auth_epoch + 1)
                )
            elif change == "deployment":
                policy = replace(policy, deployment_epoch=uuid4())
            elif change == "random":
                raw = "dmr1.eu.user." + request_id(999)
            await session.commit()
        answer = await c.rotate(raw, request_id(1), at=c.now + timedelta(days=3650), policy=policy)
        assert answer.result is None and answer.failure.code == code
        if change == "device_foreign":
            async with pg_race.observer() as session:
                await session.execute(delete(User).where(User.id == other_id))
                await session.commit()


@pytest.mark.parametrize("deadline", ["idle", "absolute"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/London", "Asia/Kathmandu"])
async def test_expiry_exact_boundary_uses_utc(pg_race, deadline, zone):
    async with session_case(pg_race) as c:
        if deadline == "absolute":
            async with pg_race.observer() as session:
                await session.execute(
                    update(AuthSession)
                    .where(AuthSession.id == c.initial.session_id)
                    .values(idle_expires_at=c.initial.absolute_expires_at)
                )
                await session.commit()
        at = getattr(c.initial, f"{deadline}_expires_at").astimezone(ZoneInfo(zone))
        answer = await c.rotate(c.initial.refresh_token, request_id(1), at=at)
        assert answer.failure.code == "refresh_expired"
        assert (await c.read_session()).current_generation == 0


@pytest.mark.parametrize(
    "realm,transport", [("user", "browser"), ("admin", "browser"), ("user", "native")]
)
async def test_ordinary_retention_and_context_dependencies(pg_race, realm, transport):
    async with session_case(pg_race, realm=realm, transport=transport) as c:
        if transport == "native":
            await c.logout(c.initial.refresh_token)
        expiry = c.initial.absolute_expires_at
        await c.prune(at=expiry + timedelta(days=30) - timedelta(microseconds=1))
        assert await c.read_session() is not None
        if c.browser:
            async with pg_race.observer() as session:
                assert await session.get(BrowserAuthContext, c.browser.context_id) is not None
        await c.prune(at=expiry + timedelta(days=30))
        assert await c.read_session() is None
        # Context only expires on its own deadline, and never cascades a live chain.
        await c.prune(at=c.now + timedelta(days=121))
        if c.browser:
            async with pg_race.observer() as session:
                assert await session.get(BrowserAuthContext, c.browser.context_id) is None


async def test_legacy_tombstone_and_totp_exact_retention(pg_race):
    async with session_case(pg_race) as c:
        legacy_id = await c.seed_legacy()
        async with pg_race.observer() as session:
            exchange = await session.get(LegacyRefreshExchange, legacy_id)
            exchange.accepted_request_id_hashes = [core.hash_request_id(request_id(3))]
            session.add_all(
                [
                    TotpUsedStep(
                        user_id=c.user_id,
                        factor_id="a" * 64,
                        timestep=n,
                        consumed_at=c.now - timedelta(minutes=10, microseconds=offset),
                    )
                    for n, offset in [(1, 0), (2, 1)]
                ]
            )
            await session.execute(delete(AuthSession).where(AuthSession.id == c.initial.session_id))
            await session.commit()
        await c.prune(at=c.now)
        async with pg_race.observer() as session:
            exchange = await session.get(LegacyRefreshExchange, legacy_id)
            assert exchange.session_id is None and exchange.retry_envelope is None
            assert len(exchange.accepted_request_id_hashes) == 1
            assert list(
                await session.scalars(
                    select(TotpUsedStep.timestep).where(TotpUsedStep.user_id == c.user_id)
                )
            ) == [1]
        await c.prune(at=c.now + timedelta(days=1))
        async with pg_race.observer() as session:
            assert await session.get(LegacyRefreshExchange, legacy_id) is None


async def test_pruning_honors_batch_and_caller_rollback(pg_race):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            session.add_all(
                [
                    TotpUsedStep(
                        user_id=c.user_id,
                        factor_id="b" * 64,
                        timestep=n,
                        consumed_at=c.now - timedelta(minutes=11),
                    )
                    for n in range(5)
                ]
            )
            await session.commit()
        async with pg_race.observer() as session:
            if session.get_bind().dialect.name == "sqlite":
                # sqlite3's legacy transaction mode otherwise commits a top-level SAVEPOINT.
                await session.execute(text("BEGIN"))
            assert await core.prune(session, policy=c.policy, now=c.now, batch=2) == 2
            await session.rollback()
        async with pg_race.observer() as session:
            assert (
                len(
                    list(
                        await session.scalars(
                            select(TotpUsedStep).where(TotpUsedStep.user_id == c.user_id)
                        )
                    )
                )
                == 5
            )
        assert await c.prune(at=c.now, batch=2) == 2
        assert await c.prune(at=c.now, batch=2) == 2
        assert await c.prune(at=c.now, batch=2) == 1
        assert await c.prune(at=c.now, batch=2) == 0


RETENTION_CASES = [
    test_years_offline_expiry_proof_is_not_pruned,
    test_external_restore_epoch_invalidates_recovered_chain,
    test_native_compacts_to_two_hashes_after_detail_window,
    test_legacy_tombstone_and_totp_exact_retention,
    test_pruning_honors_batch_and_caller_rollback,
]


async def _drain_retained_sessions(pg_race):
    """``prune`` is global and this lane's database keeps every earlier test's chains: drain them
    first so the counts below are this case's own."""
    from datetime import UTC, datetime

    policy = harness_policy("user")
    later = datetime(2026, 10, 18, 12, tzinfo=UTC) + timedelta(days=3650)
    async with pg_race.observer() as session:
        while True:
            pruned = await core.prune(session, policy=policy, now=later)
            await session.commit()
            if not pruned:
                break


@pytest.mark.pg_race
async def test_two_pruners_skip_chain_while_rotation_holds_account(pg_race, monkeypatch):
    import asyncio

    done = asyncio.Event()
    await _drain_retained_sessions(pg_race)
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        held = pg_race.checkpoint("prune-rotation-held")
        held.start.set()
        pids, counts = {}, []

        async def rotation():
            async with pg_race.participant("rotation") as participant:
                pids["rotation"] = participant.pid
                session = participant.session
                await session.rollback()
                original = session.commit

                async def commit():
                    await session.flush()
                    await held.pause()
                    await original()

                monkeypatch.setattr(session, "commit", commit)
                result = await core.rotate(
                    session, **c.rotate_args(c.initial.refresh_token, request_id(1))
                )
                assert result.failure is None

        async def pruner(label):
            await held.arrived.wait()
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                counts.append(
                    await core.prune(
                        participant.session, policy=c.policy, now=c.now + timedelta(days=3650)
                    )
                )
                await participant.session.commit()
                await done.wait()

        async def release():
            import asyncio

            while len(counts) < 2:
                await asyncio.sleep(0)
            assert len(set(pids.values())) == 3 and counts == [0, 0]
            async with pg_race.observer() as session:
                assert await session.scalar(text("SELECT pg_backend_pid()")) not in pids.values()
                assert (
                    await session.get(AuthSession, c.initial.session_id)
                ).current_generation == 1
            done.set()
            held.release.set()

        await pg_race.run(rotation, lambda: pruner("prune-a"), lambda: pruner("prune-b"), release)
        assert len(await c.credentials()) == 2
        assert (await c.credentials())[0].retry_envelope is not None


@pytest.mark.pg_race
async def test_rotation_waits_for_pruner_account_lock(pg_race, monkeypatch):
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        held = pg_race.checkpoint("pruner-held")
        held.start.set()
        pids = {}

        async def pruner():
            async with pg_race.participant("prune") as participant:
                pids["prune"] = participant.pid
                assert (
                    await core.prune(
                        participant.session, policy=c.policy, now=c.now + timedelta(days=3650)
                    )
                    == 1
                )
                await held.pause()
                await participant.session.commit()

        async def rotation():
            await held.arrived.wait()
            async with pg_race.participant("rotate") as participant:
                pids["rotate"] = participant.pid
                await participant.session.rollback()
                answer = await core.rotate(
                    participant.session,
                    **c.rotate_args(
                        c.initial.refresh_token, request_id(1), at=c.now + timedelta(days=3650)
                    ),
                )
                assert answer.failure.code == "refresh_expired"

        async def observe():
            import asyncio

            await held.arrived.wait()
            while "rotate" not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["rotate"], pids["prune"])
            async with pg_race.observer() as session:
                assert await session.scalar(text("SELECT pg_backend_pid()")) not in pids.values()
                query = await session.scalar(
                    text("SELECT query FROM pg_stat_activity WHERE pid=:pid"),
                    {"pid": pids["rotate"]},
                )
                assert is_account_row_lock(query)
            held.release.set()

        await pg_race.run(pruner, rotation, observe)


async def test_new_login_retires_retained_native_proof(pg_race):
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        await c.prune(at=c.now + timedelta(days=3650))
        answer = await c.create(now=c.now + timedelta(days=3650))
        assert answer.failure is None
        await c.prune(at=c.now + timedelta(days=3650))
        assert await c.read_session() is None
        live = await c.rotate(
            answer.result.refresh_token, request_id(2), at=c.now + timedelta(days=3650)
        )
        assert live.failure is None


RETENTION_CASES += [test_new_login_retires_retained_native_proof]


@pytest.mark.parametrize("revoked", [False, True])
async def test_prune_bounds_rows_including_chain_detail(pg_race, revoked):
    async with session_case(pg_race) as c:
        raw = c.initial.refresh_token
        for n in (1, 2, 3):
            answer = await c.rotate(raw, request_id(n))
            raw = answer.result.refresh_token
        if revoked:
            await c.logout(raw)
        before = await c.credentials()
        count = await c.prune(at=c.now + timedelta(days=120), batch=1)
        after = await c.credentials()
        remaining = {row.id: row for row in after}
        changed = sum(
            row.id not in remaining
            or (row.retry_envelope is not None and remaining[row.id].retry_envelope is None)
            for row in before
        )
        changed += int(await c.read_session() is None)
        assert 0 < count <= 1
        assert changed <= 1
        assert all(row.retry_envelope is None for row in after)
        for _ in range(10):
            if await c.prune(at=c.now + timedelta(days=120), batch=1) == 0:
                break
        if revoked:
            assert await c.read_session() is None
        else:
            assert [row.generation for row in await c.credentials()] == [2, 3]
            assert all(row.retry_envelope is None for row in await c.credentials())


async def test_context_pruning_bounds_legacy_set_null_cascade(pg_race):
    async with session_case(pg_race, transport="browser", context_seconds=5) as c:
        for _ in range(2):
            legacy_id = await c.seed_legacy()
            async with pg_race.observer() as session:
                await session.execute(
                    update(LegacyRefreshExchange)
                    .where(LegacyRefreshExchange.id == legacy_id)
                    .values(
                        browser_context_id=c.browser.context_id,
                        source_expires_at=c.now + timedelta(days=365),
                    )
                )
                await session.commit()
        await c.logout(c.initial.refresh_token)
        async with pg_race.observer() as session:
            await session.execute(delete(AuthSession).where(AuthSession.id == c.initial.session_id))
            await session.commit()

        async def state():
            async with pg_race.observer() as session:
                context = await session.get(BrowserAuthContext, c.browser.context_id)
                refs = list(
                    await session.scalars(
                        select(LegacyRefreshExchange.browser_context_id)
                        .where(LegacyRefreshExchange.id.in_(c.legacy_ids))
                        .order_by(LegacyRefreshExchange.id)
                    )
                )
                return context is not None, refs

        for _ in range(3):
            before = await state()
            assert await c.prune(at=c.now + timedelta(days=31), batch=1) == 1
            after = await state()
            assert (
                sum(a != b for a, b in zip(before[1], after[1], strict=True))
                + int(before[0] != after[0])
                == 1
            )
        assert await state() == (False, [None, None])
