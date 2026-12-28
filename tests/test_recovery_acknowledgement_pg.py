"""Real-handler serialization; every claimed waiting edge is observed in PostgreSQL."""

import json
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from starlette.requests import Request
from starlette.responses import Response

from app.api import auth, opaque_auth
from app.deps import CurrentUser
from app.models.user import User
from app.schemas import TwoFACodeRequest, TwoFAEnableRequest, TwoFARecoveryAcknowledgeRequest
from app.security import totp
from app.security.principal import Principal
from app.services import ratelimit as limits
from tests.test_auth_step_up import PROOF
from tests.test_recovery_acknowledgement import (
    _code,
    fixed_authenticator_time,  # noqa: F401 -- real handlers use the same fixed TOTP instant
)

pytestmark = pytest.mark.pg_race


@dataclass
class RecoveryRaceCase:
    user_id: object
    original_generation: object
    secret: str

    async def run_handlers(self, pg_race, monkeypatch, holder, waiter="acknowledge"):
        checkpoint = pg_race.checkpoint("credential-held")
        checkpoint.start.set()
        real_lock = auth.lock_credential_user
        result = SimpleNamespace(blocking_edge_observed=False)
        async with pg_race.participant("holder") as first, pg_race.participant("waiter") as second:
            result.holder_pid, result.waiter_pid = first.pid, second.pid
            # Both identity maps contain G1 before the holder changes it. The waiter must
            # refresh this snapshot after its blocking lock, not acknowledge stale G1.
            user_a = await first.session.get(User, self.user_id)
            user_b = await second.session.get(User, self.user_id)
            assert user_a.totp_recovery_generation == user_b.totp_recovery_generation
            current_a = CurrentUser(user_a, Principal.user(str(self.user_id)))
            current_b = CurrentUser(user_b, Principal.user(str(self.user_id)))

            async def observed_lock(session, *args, **kwargs):
                user = await real_lock(session, *args, **kwargs)
                if session is first.session:
                    await checkpoint.pause()
                return user

            monkeypatch.setattr(auth, "lock_credential_user", observed_lock)

            async def invoke(action, participant, current):
                request = Request(
                    {
                        "type": "http",
                        "method": "POST",
                        "path": "/auth/2fa/" + action,
                        "headers": [(b"authorization", b"Bearer race-session")],
                        "client": None,
                    }
                )
                try:
                    if action == "regenerate":
                        response = await auth.twofa_enable(
                            TwoFAEnableRequest(
                                current_password="", **PROOF, code=_code(self.secret)
                            ),
                            request=request,
                            response=Response(),
                            current=current,
                            session=participant.session,
                            redis=None,
                            redis_degraded=False,
                        )
                        result.enable_status = 200
                        enabled = json.loads(response.body)
                        result.enable_generation = UUID(enabled["recovery_generation"])
                        result.enable_codes = enabled["recovery_codes"]
                    elif action == "disable":
                        await auth.twofa_disable(
                            TwoFACodeRequest(current_password="", **PROOF, code=_code(self.secret)),
                            request=request,
                            response=Response(),
                            current=current,
                            session=participant.session,
                            redis=None,
                            redis_degraded=False,
                        )
                    elif action == "version":
                        user = await auth.lock_credential_user(
                            participant.session, self.user_id, token_version=current.token_version
                        )
                        user.token_version += 1
                        await participant.session.commit()
                    else:
                        await auth.twofa_recovery_acknowledge(
                            TwoFARecoveryAcknowledgeRequest(
                                recovery_generation=self.original_generation, saved=True
                            ),
                            request=request,
                            current=current,
                            session=participant.session,
                            redis=None,
                        )
                        result.ack_status = 204
                        result.ack_timestamps = getattr(result, "ack_timestamps", []) + [
                            (
                                await participant.session.get(User, self.user_id)
                            ).totp_recovery_acknowledged_at
                        ]
                except HTTPException as exc:
                    assert action == "acknowledge"
                    result.ack_status = exc.status_code
                    await participant.session.rollback()

            async def holding():
                await invoke(holder, first, current_a)
                # Commit happened inside the actual handler, before replacement is allowed.
                if holder == "acknowledge":
                    assert (
                        await first.session.get(User, self.user_id)
                    ).totp_recovery_acknowledged_at

            async def waiting():
                await checkpoint.arrived.wait()
                await invoke(waiter, second, current_b)

            async def observing():
                await checkpoint.arrived.wait()
                await pg_race.assert_blocked(second.pid, first.pid)
                result.blocking_edge_observed = True
                checkpoint.release.set()

            await pg_race.run(holding, waiting, observing)
        async with pg_race.observer() as session:
            user = await session.get(User, self.user_id)
            result.final_generation = user.totp_recovery_generation
            result.final_acknowledged_at = user.totp_recovery_acknowledged_at
            result.final_hashes = json.loads(user.totp_recovery or "[]")
        return result


@pytest_asyncio.fixture
async def recovery_race_case(pg_race, memory_auth_policy, monkeypatch):
    assert memory_auth_policy is not None
    monkeypatch.setattr(opaque_auth, "check_credential_proof", AsyncMock(return_value=True))
    user_id, generation = uuid4(), uuid4()
    secret = totp.generate_secret()
    async with pg_race.observer() as session:
        session.add(
            User(
                id=user_id,
                email="race-" + uuid4().hex + "@example.com",
                display_name="T",
                password_hash="!",
                totp_enabled=True,
                totp_secret=await auth._enc_totp(secret, user_id),
                totp_recovery=json.dumps([totp.hash_recovery_code("old-test-code")]),
                totp_recovery_generation=generation,
            )
        )
        await session.commit()
    try:
        yield RecoveryRaceCase(user_id, generation, secret)
    finally:
        async with pg_race.observer() as session:
            await session.execute(delete(User).where(User.id == user_id))
            await session.commit()


@pytest.mark.parametrize("holder", ["regenerate", "acknowledge"])
async def test_acknowledgement_serializes_with_regeneration(
    pg_race, recovery_race_case, monkeypatch, holder
):
    case = recovery_race_case
    result = await case.run_handlers(
        pg_race, monkeypatch, holder, "regenerate" if holder == "acknowledge" else "acknowledge"
    )
    assert result.holder_pid != result.waiter_pid
    assert result.blocking_edge_observed is True
    assert result.enable_status == 200
    # New codes end every session, so the waiting acknowledgement is signed out.
    assert result.ack_status == (401 if holder == "regenerate" else 204)
    assert result.final_generation == result.enable_generation
    assert result.final_generation != case.original_generation
    assert result.final_acknowledged_at is None
    assert result.final_hashes == [totp.hash_recovery_code(code) for code in result.enable_codes]


@pytest.mark.parametrize("holder", ["disable", "version", "acknowledge"])
async def test_acknowledgement_rechecks_disabled_version_and_idempotence(
    pg_race, recovery_race_case, monkeypatch, holder
):
    result = await recovery_race_case.run_handlers(pg_race, monkeypatch, holder)
    assert result.blocking_edge_observed
    assert result.ack_status == {"disable": 401, "version": 401, "acknowledge": 204}[holder]
    if holder == "acknowledge":
        assert len(result.ack_timestamps) == 2
        assert result.ack_timestamps[0] == result.ack_timestamps[1] == result.final_acknowledged_at
    else:
        assert result.final_acknowledged_at is None
        assert result.final_generation == (
            None if holder == "disable" else recovery_race_case.original_generation
        )


async def test_failed_regeneration_rolls_back_hashes_and_generation(
    pg_race, recovery_race_case, monkeypatch
):
    case = recovery_race_case
    async with pg_race.participant("failed-write") as participant:
        session = participant.session
        user = await session.get(User, case.user_id)
        old_hashes = user.totp_recovery
        current = CurrentUser(user, Principal.user(str(user.id)))
        original_commit = session.commit

        async def failed_commit():
            await session.flush()
            raise RuntimeError("injected commit failure")

        monkeypatch.setattr(session, "commit", failed_commit)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            await auth.twofa_enable(
                TwoFAEnableRequest(current_password="", **PROOF, code=_code(case.secret)),
                request=Request({"type": "http", "method": "POST", "headers": [], "client": None}),
                response=Response(),
                current=current,
                session=session,
                redis=None,
                redis_degraded=False,
            )
        await session.rollback()
        monkeypatch.setattr(session, "commit", original_commit)
    async with pg_race.observer() as session:
        user = await session.get(User, case.user_id)
        assert user.totp_recovery == old_hashes
        assert user.totp_recovery_generation == case.original_generation
        assert user.totp_recovery_acknowledged_at is None


async def test_admission_wait_holds_no_credential_lock(pg_race, recovery_race_case, monkeypatch):
    case = recovery_race_case
    checkpoint = pg_race.checkpoint("admission")
    checkpoint.start.set()
    evaluate = limits._auth_eval

    async def paused_preflight(redis, script, keys, args):
        if script == limits._AUTH_RESERVE:
            await checkpoint.pause()
        return await evaluate(redis, script, keys, args)

    monkeypatch.setattr(limits, "_auth_eval", paused_preflight)
    async with pg_race.participant("ack") as participant:
        user = await participant.session.get(User, case.user_id)
        current = CurrentUser(user, Principal.user(str(user.id)))

        async def acknowledging():
            await auth.twofa_recovery_acknowledge(
                TwoFARecoveryAcknowledgeRequest(
                    recovery_generation=case.original_generation, saved=True
                ),
                request=Request({"type": "http", "method": "POST", "headers": [], "client": None}),
                current=current,
                session=participant.session,
                redis=None,
            )

        async def checking():
            await checkpoint.arrived.wait()
            async with pg_race.observer() as session:
                locked = await session.scalar(
                    select(User)
                    .where(User.id == case.user_id)
                    .with_for_update(key_share=True, nowait=True)
                )
                assert locked is not None
                await session.commit()
            checkpoint.release.set()

        await pg_race.run(acknowledging, checking)
