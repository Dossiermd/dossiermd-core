"""Operator authority under real PostgreSQL interleavings.

Each schedule pauses the REAL operation after it holds the nominated lock and before it
commits, proves the waiter is blocked on that holder via ``pg_blocking_pids``, then checks
the committed state from a fresh observer. Covered: refresh vs offline factor reset /
chain revocation (both orders) the one issuer vs reset, and the online reset and
step-up schedules (owed to master CI).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select

from app.api import browser_sessions as browser_api
from app.config import get_settings
from app.models import AuthSession, BrowserAuthContext
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditLog
from app.models.instance_setting import InstanceSetting
from app.operator_cli import reset_operator_factor_locked
from app.services import admin_account, admin_factors, admin_phones
from app.services import sessions as core
from app.services.admin_bootstrap import BOOTSTRAP_KEY, provision_admin_locked
from app.services.admin_sessions import lock_operator, revoke_operator_sessions_locked
from tests.operator_cases import (
    HOSTED,
    NOW,
    VirtualOperatorAuthenticator,
    admin_context,
    enroll,
    enrollment_options,
    password_hash,
    signin_options,
)
from tests.operator_cases import ServiceOperator as Operator
from tests.session_cases import request_id

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.security_foundation]
EMAILS = {"a": "first-a@example.test", "b": "first-b@example.test"}


@asynccontextmanager
async def empty_operator_realm(pg_race, *, marker: str):
    """The bootstrap race needs a realm with no operator; restore the shared marker after."""
    async with pg_race.observer() as session:
        if await session.scalar(select(func.count()).select_from(AdminUser)):
            pytest.fail("bootstrap race requires an empty operator realm", pytrace=False)
        saved = await session.get(InstanceSetting, BOOTSTRAP_KEY)
        saved_value = None if saved is None else dict(saved.value)
        await session.execute(delete(InstanceSetting).where(InstanceSetting.key == BOOTSTRAP_KEY))
        if marker == "unconsumed":
            session.add(InstanceSetting(key=BOOTSTRAP_KEY, value={"consumed": False}))
        await session.commit()
    try:
        yield
    finally:
        async with pg_race.observer() as session:
            ids = [
                str(value)
                for value in await session.scalars(
                    select(AdminUser.id).where(AdminUser.email.in_(EMAILS.values()))
                )
            ]
            if ids:
                await session.execute(delete(AuditLog).where(AuditLog.resource.in_(ids)))
            await session.execute(delete(AdminUser).where(AdminUser.email.in_(EMAILS.values())))
            await session.execute(
                delete(InstanceSetting).where(InstanceSetting.key == BOOTSTRAP_KEY)
            )
            if saved_value is not None:
                session.add(InstanceSetting(key=BOOTSTRAP_KEY, value=saved_value))
            await session.commit()


@pytest.mark.parametrize("marker", ["absent", "unconsumed"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
@pytest.mark.parametrize("first", ["a", "b"])
async def test_concurrent_first_operator_bootstrap(pg_race, first, outcome, marker):
    second = "b" if first == "a" else "a"
    async with empty_operator_realm(pg_race, marker=marker):
        held = pg_race.checkpoint("bootstrap-holder-has-marker-lock")
        held.start.set()
        waiter_started = asyncio.Event()
        pids, results = {}, {}

        async def operation(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                if label == second:
                    waiter_started.set()
                try:
                    await provision_admin_locked(
                        session,
                        email=EMAILS[label],
                        password_hash="fixture-hash",
                        display_name="Operator",
                        role=AdminRole.super_admin,
                        now=NOW,
                        require_first=True,
                    )
                    if label == first:
                        await held.pause()  # marker inserted/row-locked, operator flushed
                        if outcome == "rollback":
                            await session.rollback()
                            results[label] = "rolled_back"
                            return
                    await session.commit()
                    results[label] = "created"
                except ValueError as exc:
                    await session.rollback()
                    results[label] = str(exc)

        async def waiter():
            await held.arrived.wait()
            await operation(second)

        async def observe():
            await held.arrived.wait()
            await waiter_started.wait()
            await pg_race.assert_blocked(pids[second], pids[first])
            held.release.set()

        await pg_race.run(lambda: operation(first), waiter, observe)
        winner = first if outcome == "commit" else second
        assert results == {
            first: "created" if outcome == "commit" else "rolled_back",
            second: "bootstrap_consumed" if outcome == "commit" else "created",
        }
        async with pg_race.observer() as session:
            emails = list(await session.scalars(select(AdminUser.email)))
            assert emails == [EMAILS[winner]]
            assert (await session.get(InstanceSetting, BOOTSTRAP_KEY)).value == {"consumed": True}
            assert (
                await session.scalar(select(func.count()).select_from(AdminEnrollmentCapability))
                == 0
            )


@pytest.mark.parametrize("first", ["a", "b"])
async def test_two_enrollment_completions(pg_race, first):
    second = "b" if first == "a" else "a"
    async with pg_race.observer() as session:
        admin = AdminUser(
            email="enrolling-operator@example.test",
            password_hash=password_hash(),
            display_name="Fictional operator",
            role=AdminRole.admin,
        )
        session.add(admin)
        await session.commit()
        admin_id = admin.id
    context_id = None
    try:
        async with pg_race.observer() as session:
            locked = await lock_operator(session, admin_id)
            capability = await admin_factors.issue_enrollment_locked(session, admin=locked, now=NOW)
            await session.commit()
        async with pg_race.observer() as session:
            binding = await admin_context(session)
            context_id = binding.context_id
        operator = Operator(admin_id, "enrolling-operator@example.test", capability)
        key = VirtualOperatorAuthenticator()
        async with pg_race.observer() as session:
            challenge = await enrollment_options(session, operator, binding, HOSTED)
        async with pg_race.observer() as session:
            proof = await admin_factors.verify_operator_factor(
                session,
                challenge_id=challenge.challenge_id,
                credential=key.registration(challenge.options, origin=HOSTED[1]),
                purpose="enrollment",
                rp_id=HOSTED[0],
                origin=HOSTED[1],
                now=NOW,
            )

        held = pg_race.checkpoint("enrollment-holder-has-context-lock")
        held.start.set()
        waiter_started = asyncio.Event()
        pids, results = {}, {}

        async def operation(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                if label == second:
                    waiter_started.set()
                try:
                    await admin_factors.complete_operator_enrollment_locked(
                        session, binding=binding, proof=proof, now=NOW
                    )
                    if label == first:
                        await held.pause()
                    await session.commit()
                    results[label] = "enrolled"
                except HTTPException as exc:
                    await session.rollback()
                    results[label] = (exc.status_code, exc.detail["code"])

        async def waiter():
            await held.arrived.wait()
            await operation(second)

        async def observe():
            await held.arrived.wait()
            await waiter_started.wait()
            await pg_race.assert_blocked(pids[second], pids[first])
            held.release.set()

        await pg_race.run(lambda: operation(first), waiter, observe)
        assert results == {first: "enrolled", second: (400, "operator_factor_invalid")}
        async with pg_race.observer() as session:
            credentials = list(
                await session.scalars(
                    select(AdminWebauthnCredential).where(
                        AdminWebauthnCredential.admin_user_id == admin_id
                    )
                )
            )
            assert [row.credential_id for row in credentials] == [key.credential_id]
            consumed = list(
                await session.scalars(
                    select(AdminEnrollmentCapability.consumed_at).where(
                        AdminEnrollmentCapability.admin_user_id == admin_id
                    )
                )
            )
            assert len(consumed) == 1 and consumed[0] is not None
            assert (await session.get(AdminWebauthnChallenge, challenge.challenge_id)).consumed_at
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AuthSession)
                    .where(AuthSession.admin_user_id == admin_id)
                )
                == 0
            )
    finally:
        async with pg_race.observer() as session:
            await session.execute(
                delete(AuditLog).where(
                    or_(AuditLog.actor_id == str(admin_id), AuditLog.resource == str(admin_id))
                )
            )
            await session.execute(delete(AdminUser).where(AdminUser.id == admin_id))
            if context_id is not None:
                await session.execute(
                    delete(BrowserAuthContext).where(BrowserAuthContext.id == context_id)
                )
            await session.commit()


# --- Refresh and the one issuer against reset/revoke ---------------
# Needs PostgreSQL (the pg_race lane). Each schedule pauses the real operation under its operator lock.

RACE_PASSWORD_EMAIL = "race-operator@example.test"


@asynccontextmanager
async def enrolled_operator(pg_race):
    """A real operator with a real passkey (service enrollment), cleaned up afterwards."""
    async with pg_race.observer() as session:
        admin = AdminUser(
            email=RACE_PASSWORD_EMAIL,
            password_hash=password_hash(),
            display_name="Fictional operator",
            role=AdminRole.admin,
        )
        session.add(admin)
        await session.commit()
        admin_id = admin.id
    contexts: list = []
    try:
        async with pg_race.observer() as session:
            locked = await lock_operator(session, admin_id)
            capability = await admin_factors.issue_enrollment_locked(session, admin=locked, now=NOW)
            await session.commit()
        key = VirtualOperatorAuthenticator()
        async with pg_race.observer() as session:
            binding = await admin_context(session)
            contexts.append(binding.context_id)
            await enroll(
                session, Operator(admin_id, RACE_PASSWORD_EMAIL, capability), key, binding, HOSTED
            )
        yield admin_id, key, contexts
    finally:
        async with pg_race.observer() as session:
            await session.execute(
                delete(AuditLog).where(
                    or_(AuditLog.actor_id == str(admin_id), AuditLog.resource == str(admin_id))
                )
            )
            await session.execute(delete(AdminUser).where(AdminUser.id == admin_id))
            if contexts:
                await session.execute(
                    delete(BrowserAuthContext).where(BrowserAuthContext.id.in_(contexts))
                )
            await session.commit()


async def verified_signin(pg_race, key, contexts):
    """A reserved context plus a verified UV sign-in proof for it (not yet finalized)."""
    async with pg_race.observer() as session:
        binding = await admin_context(session)
        contexts.append(binding.context_id)
    async with pg_race.observer() as session:
        challenge = await signin_options(session, RACE_PASSWORD_EMAIL, binding, HOSTED)
    async with pg_race.observer() as session:
        proof = await admin_factors.verify_operator_factor(
            session,
            challenge_id=challenge.challenge_id,
            credential=key.assertion(challenge.options, origin=HOSTED[1], count=1),
            purpose="signin",
            rp_id=HOSTED[0],
            origin=HOSTED[1],
            now=NOW,
        )
        await session.commit()
    return binding, challenge, proof


async def operator_authority_change(session, admin_id, kind):
    """The real offline reset (CLI core) or a chain revocation, uncommitted."""
    if kind == "reset":
        await reset_operator_factor_locked(session, admin_id=admin_id, now=NOW)
    else:
        admin = await lock_operator(session, admin_id)
        await revoke_operator_sessions_locked(
            session, admin=admin, now=NOW, reason="operator_revoked", bump_version=False
        )


@pytest.mark.parametrize("kind", ["reset", "revoke"])
@pytest.mark.parametrize("first", ["refresh", "change"])
async def test_operator_refresh_against_reset_or_revoke(pg_race, monkeypatch, kind, first):
    second = "change" if first == "refresh" else "refresh"
    async with enrolled_operator(pg_race) as (admin_id, key, contexts):
        binding, _challenge, proof = await verified_signin(pg_race, key, contexts)
        async with pg_race.observer() as session:
            issued = await admin_factors.complete_operator_signin(
                session, binding=binding, proof=proof, now=NOW
            )
        assert issued.result is not None
        session_id, refresh_token = issued.result.session_id, issued.result.refresh_token
        async with pg_race.observer() as session:
            context = await session.get(BrowserAuthContext, binding.context_id)
            rebound = core.BrowserBinding(binding.context_id, context.epoch, binding.secret)
            generation = (await session.get(AuthSession, session_id)).current_generation

        held = pg_race.checkpoint("operator-authority-holder")
        held.start.set()
        waiter_started = asyncio.Event()
        pids, results = {}, {}
        real_assurance = core._operator_assurance

        async def paused_assurance(*args, **kwargs):
            # Rotation re-validates assurance under the operator lock; the holder parks here.
            await real_assurance(*args, **kwargs)
            if first == "refresh":
                await held.pause()

        monkeypatch.setattr(core, "_operator_assurance", paused_assurance)

        async def operation(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                if label == second:
                    waiter_started.set()
                if label == "refresh":
                    outcome = await core.rotate(
                        session,
                        presented=refresh_token,
                        request_id=str(request_id(41)),
                        realm="admin",
                        transport="browser",
                        browser=rebound,
                        policy=core.session_policy(get_settings(), "admin"),
                        now=NOW + timedelta(seconds=60),
                        write_reuse_notice=browser_api._write_reuse_notice,
                    )
                    results[label] = (
                        "rotated" if outcome.result is not None else outcome.failure.status
                    )
                    return
                await operator_authority_change(session, admin_id, kind)
                if label == first:
                    await held.pause()
                await session.commit()
                results[label] = "changed"

        async def waiter():
            await held.arrived.wait()
            await operation(second)

        async def observe():
            await held.arrived.wait()
            await waiter_started.wait()
            await pg_race.assert_blocked(pids[second], pids[first])
            held.release.set()

        await pg_race.run(lambda: operation(first), waiter, observe)
        expected_refresh = "rotated" if first == "refresh" else 401
        assert results == {"refresh": expected_refresh, "change": "changed"}
        async with pg_race.observer() as session:
            chain = await session.get(AuthSession, session_id, populate_existing=True)
            assert chain.revoked_at is not None  # the change always wins in the end
            assert chain.current_generation == generation + (1 if first == "refresh" else 0)
            credentials = await session.scalar(
                select(func.count())
                .select_from(AdminWebauthnCredential)
                .where(AdminWebauthnCredential.admin_user_id == admin_id)
            )
            assert credentials == (0 if kind == "reset" else 1)


@pytest.mark.parametrize("first", ["signin", "reset"])
async def test_operator_signin_against_factor_reset(pg_race, monkeypatch, first):
    second = "reset" if first == "signin" else "signin"
    async with enrolled_operator(pg_race) as (admin_id, key, contexts):
        binding, challenge, proof = await verified_signin(pg_race, key, contexts)
        held = pg_race.checkpoint("operator-signin-holder")
        held.start.set()
        waiter_started = asyncio.Event()
        pids, results = {}, {}
        real_notice = admin_factors.record_operator_notice_locked

        async def paused_notice(*args, **kwargs):
            # The issuer writes its sign-in notice last, under every lock, before commit.
            await real_notice(*args, **kwargs)
            if first == "signin" and kwargs.get("kind") == "signin":
                await held.pause()

        monkeypatch.setattr(admin_factors, "record_operator_notice_locked", paused_notice)

        async def operation(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                if label == second:
                    waiter_started.set()
                if label == "signin":
                    outcome = await admin_factors.complete_operator_signin(
                        session, binding=binding, proof=proof, now=NOW
                    )
                    results[label] = (
                        "signed_in"
                        if outcome.result is not None
                        else (outcome.failure.status, outcome.failure.code)
                    )
                    return
                await reset_operator_factor_locked(session, admin_id=admin_id, now=NOW)
                if label == first:
                    await held.pause()
                await session.commit()
                results[label] = "reset"

        async def waiter():
            await held.arrived.wait()
            await operation(second)

        async def observe():
            await held.arrived.wait()
            await waiter_started.wait()
            await pg_race.assert_blocked(pids[second], pids[first])
            held.release.set()

        await pg_race.run(lambda: operation(first), waiter, observe)
        expected = "signed_in" if first == "signin" else (401, "revoked")
        assert results == {"signin": expected, "reset": "reset"}
        async with pg_race.observer() as session:
            chains = list(
                await session.scalars(
                    select(AuthSession).where(AuthSession.admin_user_id == admin_id)
                )
            )
            # Signed in first: the reset then revokes that chain. Reset first: no chain at all.
            assert len(chains) == (1 if first == "signin" else 0)
            assert all(chain.revoked_at is not None for chain in chains)
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AdminWebauthnCredential)
                    .where(AdminWebauthnCredential.admin_user_id == admin_id)
                )
                == 0
            )
            if first == "reset":
                row = await session.get(AdminWebauthnChallenge, challenge.challenge_id)
                assert row is None or row.consumed_at is None  # the refused proof was not spent


# --- Online reset, privileged action, step-up and last super_admin ----------
# Needs PostgreSQL (the pg_race lane). Each pauses the REAL operation after its real lock,
# before its commit.


async def signed_in_session(pg_race, key, contexts):
    """Real sign-in through the one issuer: (session_id, active binding)."""
    binding, _challenge, proof = await verified_signin(pg_race, key, contexts)
    async with pg_race.observer() as session:
        issued = await admin_factors.complete_operator_signin(
            session, binding=binding, proof=proof, now=NOW
        )
    assert issued.result is not None
    async with pg_race.observer() as session:
        context = await session.get(BrowserAuthContext, binding.context_id)
        active = core.BrowserBinding(binding.context_id, context.epoch, binding.secret)
    return issued.result.session_id, active


async def verified_step_up(pg_race, admin_id, session_id, binding, key, *, purpose, target, count):
    async with pg_race.observer() as session:
        challenge = await admin_factors.begin_operator_step_up(
            session,
            admin_id=admin_id,
            session_id=session_id,
            binding=binding,
            purpose=purpose,
            target=str(target),
            rp_id=HOSTED[0],
            origin=HOSTED[1],
            now=NOW,
        )
    async with pg_race.observer() as session:
        proof = await admin_factors.verify_operator_factor(
            session,
            challenge_id=challenge.challenge_id,
            credential=key.assertion(challenge.options, origin=HOSTED[1], count=count),
            purpose="step_up",
            rp_id=HOSTED[0],
            origin=HOSTED[1],
            now=NOW,
        )
        await session.commit()
    return proof


async def two_party_race(pg_race, *, first, second, holder_name, operations):
    """Run ``operations[label](session, pause)`` for both labels; the first pauses after
    its real lock; the observer proves the second is blocked on it, then releases."""
    held = pg_race.checkpoint(holder_name)
    held.start.set()
    waiter_started = asyncio.Event()
    pids, results = {}, {}

    async def operation(label):
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            session = participant.session
            await session.rollback()
            if label == second:
                waiter_started.set()

            async def pause():
                if label == first:
                    await held.pause()

            try:
                results[label] = await operations[label](session, pause)
            except HTTPException as exc:
                await session.rollback()
                results[label] = (exc.status_code, exc.detail)

    async def waiter():
        await held.arrived.wait()
        await operation(second)

    async def observe():
        await held.arrived.wait()
        await waiter_started.wait()
        await pg_race.assert_blocked(pids[second], pids[first])
        held.release.set()

    await pg_race.run(lambda: operation(first), waiter, observe)
    return results


@pytest.mark.parametrize("first", ["reset", "request"])
async def test_factor_reset_vs_active_session(pg_race, first):
    """The target operator's privileged mutation (a flag delete with its own fresh receipt)
    against another super_admin's online reset of that operator."""
    from app.models.feature_flag import FeatureFlag

    second = "request" if first == "reset" else "reset"
    async with enrolled_operator(pg_race) as (admin_id, key, contexts):
        async with pg_race.observer() as session:
            actor = AdminUser(
                email="race-actor@example.test",
                password_hash=password_hash(),
                display_name="Actor",
                role=AdminRole.super_admin,
            )
            flag = FeatureFlag(key="race_flag", description="x")
            session.add_all([actor, flag])
            await session.commit()
            actor_id, flag_id = actor.id, flag.id
        try:
            session_id, binding = await signed_in_session(pg_race, key, contexts)
            proof = await verified_step_up(
                pg_race,
                admin_id,
                session_id,
                binding,
                key,
                purpose="destructive",
                target=flag_id,
                count=2,
            )
            async with pg_race.observer() as session:
                raw, _ = await admin_factors.complete_operator_step_up(
                    session,
                    admin_id=admin_id,
                    session_id=session_id,
                    binding=binding,
                    proof=proof,
                    now=NOW,
                )

            async def request(session, pause):
                await admin_factors.consume_operator_step_up_locked(
                    session,
                    admin_id=admin_id,
                    session_id=session_id,
                    receipt=raw,
                    purpose="destructive",
                    target=flag_id,
                    now=NOW,
                )
                await pause()
                await session.delete(await session.get(FeatureFlag, flag_id))
                await session.commit()
                return "deleted"

            async def reset(session, pause):
                rows = await admin_factors.lock_operators_sorted(session, [actor_id, admin_id])
                await admin_factors.reset_operator_factor_online_locked(
                    session, actor_id=actor_id, target=rows[admin_id], now=NOW
                )
                await pause()
                await session.commit()
                return "reset"

            results = await two_party_race(
                pg_race,
                first=first,
                second=second,
                holder_name="reset-vs-request",
                operations={"request": request, "reset": reset},
            )
            assert results["reset"] == "reset"
            async with pg_race.observer() as session:
                flag_left = await session.get(FeatureFlag, flag_id)
                chain = await session.get(AuthSession, session_id, populate_existing=True)
                # Read inside the block: closing the observer rolls back and expires the row.
                chain_revoked = chain.revoked_at is not None
            # Reset first: the old session can no longer act (401), so no effect.
            # Request first: its authorized effect commits; then the reset revokes the chain.
            revoked = (401, {"code": "revoked", "message": "Sign in again to continue."})
            assert results["request"] == ("deleted" if first == "request" else revoked)
            assert (flag_left is None) is (first == "request")
            assert chain_revoked
        finally:
            async with pg_race.observer() as session:
                await session.execute(delete(AuditLog).where(AuditLog.actor_id == str(actor_id)))
                await session.execute(delete(AdminUser).where(AdminUser.id == actor_id))
                await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "race_flag"))
                await session.commit()


@pytest.mark.parametrize("first", ["step_up", "reset"])
async def test_step_up_vs_factor_reset(pg_race, first):
    """Receipt first: the reset then deletes the unspent receipt (it can never be used).
    Reset first: the old session's verified proof mints no receipt."""
    from app.models.admin_security import AdminStepUpReceipt

    second = "reset" if first == "step_up" else "step_up"
    async with enrolled_operator(pg_race) as (admin_id, key, contexts):
        session_id, binding = await signed_in_session(pg_race, key, contexts)
        proof = await verified_step_up(
            pg_race,
            admin_id,
            session_id,
            binding,
            key,
            purpose="destructive",
            target="instance",
            count=2,
        )

        async def step_up(session, pause):
            # The service flushes its receipt once, under every lock, right before COMMIT:
            # the holder parks there (a real lock, not a replacement algorithm).
            real_flush = session.flush

            async def flush_then_pause(*args, **kwargs):
                await real_flush(*args, **kwargs)
                await pause()

            session.flush = flush_then_pause
            await admin_factors.complete_operator_step_up(
                session,
                admin_id=admin_id,
                session_id=session_id,
                binding=binding,
                proof=proof,
                now=NOW,
            )
            return "receipt"

        async def reset(session, pause):
            await reset_operator_factor_locked(session, admin_id=admin_id, now=NOW)
            await pause()
            await session.commit()
            return "reset"

        results = await two_party_race(
            pg_race,
            first=first,
            second=second,
            holder_name="step-up-vs-reset",
            operations={"step_up": step_up, "reset": reset},
        )
        assert results["reset"] == "reset"
        assert (results["step_up"] == "receipt") is (first == "step_up")
        async with pg_race.observer() as session:
            receipts = await session.scalar(
                select(func.count())
                .select_from(AdminStepUpReceipt)
                .where(AdminStepUpReceipt.admin_user_id == admin_id)
            )
        assert receipts == 0


@pytest.mark.parametrize("first", ["phone", "key"])
async def test_two_passkeys_never_remove_each_other(pg_race, first):
    """Two sessions of one operator, each with a good receipt, remove the passkey the other
    signed in with. One removal commits and signs both out, so one passkey always remains."""
    second = "key" if first == "phone" else "phone"
    async with enrolled_operator(pg_race) as (admin_id, phone, contexts):
        keys = {"phone": phone, "key": VirtualOperatorAuthenticator(901)}
        async with pg_race.observer() as session:
            session.add(
                AdminWebauthnCredential(
                    admin_user_id=admin_id,
                    label="Security key",
                    credential_id=keys["key"].credential_id,
                    public_key=keys["key"].cose_key,
                    sign_count=0,
                )
            )
            await session.commit()
        async with pg_race.observer() as session:
            rows = await admin_account.list_passkeys(session, admin_id)
            ids = {row.credential_id: row.id for row in rows}
        assert len(ids) == 2

        async def remover(label):
            other = "key" if label == "phone" else "phone"
            target = ids[keys[other].credential_id]
            session_id, binding = await signed_in_session(pg_race, keys[label], contexts)
            proof = await verified_step_up(
                pg_race,
                admin_id,
                session_id,
                binding,
                keys[label],
                purpose="own_passkey_remove",
                target=target,
                count=2,
            )
            async with pg_race.observer() as session:
                raw, _ = await admin_factors.complete_operator_step_up(
                    session,
                    admin_id=admin_id,
                    session_id=session_id,
                    binding=binding,
                    proof=proof,
                    now=NOW,
                )

            async def run(session, pause):
                real_commit = session.commit

                async def pause_then_commit():
                    await pause()
                    await real_commit()

                session.commit = pause_then_commit
                await admin_account.remove_passkey(
                    session,
                    admin_id=admin_id,
                    session_id=session_id,
                    receipt=raw,
                    passkey_id=target,
                    now=NOW,
                )
                return "removed"

            return run

        results = await two_party_race(
            pg_race,
            first=first,
            second=second,
            holder_name="passkey-removal",
            operations={label: await remover(label) for label in ("phone", "key")},
        )
        assert results[first] == "removed"
        assert results[second][0] == 401
        async with pg_race.observer() as session:
            left = await admin_account.list_passkeys(session, admin_id)
            assert [row.credential_id for row in left] == [keys[first].credential_id]


@pytest.mark.parametrize("first", ["unlock", "remove"])
async def test_a_removed_phone_never_keeps_a_session(pg_race, first):
    """A phone unlocks while its operator removes it: whichever commits first, no session of the
    phone is left."""
    async with enrolled_operator(pg_race) as (admin_id, passkey, contexts):
        phone = VirtualOperatorAuthenticator(902)
        async with pg_race.observer() as session:
            row = AdminWebauthnCredential(
                admin_user_id=admin_id,
                kind="phone",
                label="Test phone",
                credential_id=phone.credential_id,
                public_key=phone.cose_key,
                sign_count=0,
                password_fingerprint=admin_factors._fingerprint(password_hash()),
                password_proved_at=NOW,
            )
            session.add(row)
            await session.commit()
            phone_id = row.id
        session_id, binding = await signed_in_session(pg_race, passkey, contexts)
        confirmed = await verified_step_up(
            pg_race,
            admin_id,
            session_id,
            binding,
            passkey,
            purpose="own_passkey_remove",
            target=phone_id,
            count=2,
        )
        async with pg_race.observer() as session:
            raw, _ = await admin_factors.complete_operator_step_up(
                session,
                admin_id=admin_id,
                session_id=session_id,
                binding=binding,
                proof=confirmed,
                now=NOW,
            )
        async with pg_race.observer() as session:
            reserved = await admin_context(session)
            contexts.append(reserved.context_id)
        rp = {"rp_id": HOSTED[0], "origin": HOSTED[1], "now": NOW}
        async with pg_race.observer() as session:
            challenge = await admin_phones.begin_phone_signin(
                session, binding=reserved, credential_id=phone.credential_id, **rp
            )
        async with pg_race.observer() as session:
            proof = await admin_factors.verify_operator_factor(
                session,
                challenge_id=challenge.challenge_id,
                credential=phone.assertion(challenge.options, origin=HOSTED[1], count=0),
                purpose="phone_signin",
                **rp,
            )
            await session.commit()

        def pausing(session, pause):
            real_commit = session.commit

            async def pause_then_commit():
                await pause()
                await real_commit()

            session.commit = pause_then_commit

        async def unlock(session, pause):
            pausing(session, pause)
            outcome = await admin_factors.complete_operator_signin(
                session, binding=reserved, proof=proof, now=NOW
            )
            return "signed_in" if outcome.result is not None else outcome.failure.status

        async def remove(session, pause):
            pausing(session, pause)
            await admin_account.remove_passkey(
                session,
                admin_id=admin_id,
                session_id=session_id,
                receipt=raw,
                passkey_id=phone_id,
                now=NOW,
            )
            return "removed"

        results = await two_party_race(
            pg_race,
            first=first,
            second="remove" if first == "unlock" else "unlock",
            holder_name="phone-removal",
            operations={"unlock": unlock, "remove": remove},
        )
        assert results["remove"] == "removed"
        assert (results["unlock"] == "signed_in") is (first == "unlock")
        async with pg_race.observer() as session:
            left = await admin_account.list_passkeys(session, admin_id)
            assert [row.credential_id for row in left] == [passkey.credential_id]
            live = select(func.count()).select_from(AuthSession)
            assert not await session.scalar(
                live.where(AuthSession.admin_user_id == admin_id, AuthSession.revoked_at.is_(None))
            )


@pytest.mark.parametrize("first", ["a", "b"])
async def test_last_super_admin_changes(pg_race, first):
    """Two super_admins each demote the OTHER at once: the directory guard serializes them,
    so exactly one demotion commits and one active super_admin always remains."""
    from app.services.admin_directory import lock_directory, refuse_last_super_admin_locked

    second = "b" if first == "a" else "a"
    async with pg_race.observer() as session:
        # The schedule is only meaningful when these two are the ONLY active super_admins.
        others = await session.scalar(
            select(func.count())
            .select_from(AdminUser)
            .where(AdminUser.role == AdminRole.super_admin, AdminUser.is_active.is_(True))
        )
        await session.commit()
        if others:
            pytest.fail("last-super-admin race requires no other active super_admin", pytrace=False)
    async with pg_race.observer() as session:
        rows = {
            label: AdminUser(
                email=f"race-super-{label}@example.test",
                password_hash=password_hash(),
                display_name=label,
                role=AdminRole.super_admin,
            )
            for label in ("a", "b")
        }
        session.add_all(rows.values())
        await session.commit()
        ids = {label: row.id for label, row in rows.items()}
    try:

        def demote(label):
            other = ids["b" if label == "a" else "a"]

            async def run(session, pause):
                locked = await lock_directory(session, [ids[label], other])
                await pause()
                await refuse_last_super_admin_locked(session, target=locked[other], removing=True)
                locked[other].role = AdminRole.admin
                await session.commit()
                return "demoted"

            return run

        results = await two_party_race(
            pg_race,
            first=first,
            second=second,
            holder_name="directory-guard",
            operations={"a": demote("a"), "b": demote("b")},
        )
        assert results[first] == "demoted"
        assert results[second] == (400, "can't remove the last super-admin")
        async with pg_race.observer() as session:
            supers = await session.scalar(
                select(func.count())
                .select_from(AdminUser)
                .where(
                    AdminUser.id.in_(ids.values()),
                    AdminUser.role == AdminRole.super_admin,
                    AdminUser.is_active.is_(True),
                )
            )
        assert supers == 1
    finally:
        async with pg_race.observer() as session:
            await session.execute(delete(AdminUser).where(AdminUser.id.in_(ids.values())))
            await session.commit()
