"""Auth reservations: finite failure windows, exact leases and closed store failures."""

import asyncio
import time
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services import ratelimit as limits

IDENTITY = limits.ClientIdentity(None, "unavailable", False)


@pytest.mark.parametrize(
    "failures,delay", [(0, 0), (4, 0), (5, 2), (9, 2), (10, 10), (19, 10), (20, 30), (200, 30)]
)
def test_delay_thresholds(failures, delay):
    assert limits.auth_delay_seconds(failures) == delay


@pytest.mark.asyncio
async def test_missing_security_store_is_closed():
    with pytest.raises(HTTPException) as caught:
        await limits.auth_admit(None, purpose="login", identity=IDENTITY)
    assert caught.value.status_code == 503
    assert caught.value.headers["Retry-After"] == "5"
    assert caught.value.detail == {
        "code": "security_store_unavailable",
        "message": "Sign-in checks are temporarily unavailable. Try again in 5 seconds.",
    }


def test_account_keys_normalize_and_separate_purposes():
    key = limits.auth_account_key("  PERSON@Example.com ")
    assert key == limits.auth_account_key("person@example.com")
    assert "person" not in key
    assert key != limits.auth_key("session", "person@example.com")


@pytest.mark.asyncio
async def test_progression_polling_and_tier_transitions(memory_auth_policy):
    p = memory_auth_policy
    key = limits.auth_account_key("victim@example.com")
    for count in range(1, 22):
        decision = await limits.auth_admit(
            None, purpose="login", identity=IDENTITY, account_key=key
        )
        assert decision.reservation is not None
        assert await limits.auth_finish(None, decision.reservation, outcome="failed")
        state = p.failures[key].copy()
        assert state["count"] == count
        assert state["expires"] == 900_000
        if count >= 5:
            for _ in range(3):
                denied = await limits.auth_admit(
                    None, purpose="login", identity=IDENTITY, account_key=key
                )
                assert denied.reservation is None
                assert denied.retry_after_seconds == limits.auth_delay_seconds(count)
                assert denied.next_action == "security_check"
            assert p.failures[key] == state
            p.advance(limits.auth_delay_seconds(count))
    p.advance(901)
    assert (
        await limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation


@pytest.mark.asyncio
async def test_pending_lease_ownership_and_complete_fence(memory_auth_policy):
    key = limits.auth_account_key("pending@example.com")
    decisions = await asyncio.gather(
        *(
            limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
            for _ in range(40)
        )
    )
    admitted = [d.reservation for d in decisions if d.reservation]
    assert len(admitted) == 5
    assert all(1 <= d.retry_after_seconds <= 30 for d in decisions if not d.reservation)
    memory_auth_policy.advance(31)
    fresh = (
        await limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation
    assert not await limits.auth_finish(None, admitted[0], outcome="failed")
    assert await limits.auth_finish(None, fresh, outcome="failed")
    assert not await limits.auth_finish(None, fresh, outcome="failed")
    a, b = [
        (
            await limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
        ).reservation
        for _ in range(2)
    ]
    assert await limits.auth_finish(None, a, outcome="complete")
    assert not await limits.auth_finish(None, b, outcome="failed")
    assert key not in memory_auth_policy.failures


@pytest.mark.asyncio
async def test_primary_pass_does_not_clear_factor_failures(memory_auth_policy):
    key = limits.auth_account_key("factor@example.com")
    a = (
        await limits.auth_admit(None, purpose="factor", identity=IDENTITY, account_key=key)
    ).reservation
    assert await limits.auth_finish(None, a, outcome="failed")
    b = (
        await limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation
    assert await limits.auth_finish(None, b, outcome="passed")
    assert memory_auth_policy.failures[key]["count"] == 1


@pytest.mark.asyncio
async def test_failure_metrics_are_purpose_only_and_finish_is_idempotent(
    memory_auth_policy, monkeypatch
):
    increments, observations = [], []
    monkeypatch.setattr(limits.METRICS, "incr", lambda name: increments.append(name))
    monkeypatch.setattr(
        limits.METRICS, "observe", lambda name, value: observations.append((name, value))
    )
    key = limits.auth_account_key("private-person@example.com")
    reservation = (
        await limits.auth_admit(None, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation
    assert await limits.auth_finish(None, reservation, outcome="failed")
    assert not await limits.auth_finish(None, reservation, outcome="failed")
    assert increments == ["auth.failure.login"]
    assert observations == [("auth.failure_window_count.login", 1)]


@pytest.mark.asyncio
async def test_continuation_shares_deadline_without_recharging_network_or_global(
    memory_auth_policy,
):
    key = limits.auth_account_key("refresh@example.com")
    async with limits.auth_store_transaction():
        reservation = (
            await limits.auth_admit(None, purpose="refresh", identity=IDENTITY)
        ).reservation
        assert (
            await limits.auth_account_admit(
                None,
                reservation,
                account_key=key,
                session_key=limits.auth_key("session", "validated-token"),
            )
        ).reservation
    assert memory_auth_policy.global_calls == 1


@pytest.mark.asyncio
async def test_expired_factor_reservation_cannot_claim_success(memory_auth_policy):
    key = limits.auth_account_key("factor-expired@example.com")
    reservation = (
        await limits.auth_admit(
            None,
            purpose="factor",
            identity=IDENTITY,
            account_key=key,
            ceremony_key=limits.auth_key("factor-jti", uuid.uuid4().hex),
            ceremony_ttl=1,
        )
    ).reservation
    memory_auth_policy.advance(2)
    assert not await limits.auth_finish(None, reservation, outcome="complete")


@pytest.mark.asyncio
async def test_work_slot_refuses_without_queueing():
    async with limits.auth_work_slot("logout"):
        async with limits.auth_work_slot("logout"):
            with pytest.raises(HTTPException) as busy:
                async with limits.auth_work_slot("logout"):
                    pytest.fail("third work slot admitted")
            assert busy.value.status_code == 503
            assert busy.value.headers["Retry-After"] == "1"
    async with limits.auth_work_slot("logout"):
        pass


@pytest.mark.asyncio
async def test_finish_cannot_substitute_a_different_ceremony(memory_auth_policy):
    from dataclasses import replace

    key = limits.auth_account_key("ceremony@example.com")
    a, b = [
        (
            await limits.auth_admit(
                None,
                purpose="factor",
                identity=IDENTITY,
                account_key=key,
                ceremony_key=limits.auth_key("factor-jti", uuid.uuid4().hex),
            )
        ).reservation
        for _ in range(2)
    ]
    # Even an internal stale/mismatched continuation may finish only its exact ceremony.
    assert not await limits.auth_finish(None, replace(a, ceremony_key=None), outcome="complete")
    assert await limits.auth_finish(None, b, outcome="complete")


@pytest.mark.asyncio
async def test_continuation_outage_has_purpose_only_metric(memory_auth_policy, monkeypatch):
    reservation = (await limits.auth_admit(None, purpose="refresh", identity=IDENTITY)).reservation
    increments = []
    monkeypatch.setattr(limits.METRICS, "incr", lambda name: increments.append(name))
    monkeypatch.setattr(limits, "_auth_eval", AsyncMock(side_effect=ConnectionError("secret")))
    with pytest.raises(HTTPException) as unavailable:
        await limits.auth_account_admit(
            None, reservation, account_key=limits.auth_account_key("outage@example.com")
        )
    assert unavailable.value.status_code == 503
    assert increments == ["auth.outage.refresh"]


@pytest.mark.asyncio
async def test_global_capacity_refusal_is_not_reported_as_a_store_outage(monkeypatch):
    increments = []
    monkeypatch.setattr(limits.METRICS, "incr", lambda name: increments.append(name))
    monkeypatch.setattr(
        limits,
        "_admit_global",
        AsyncMock(
            side_effect=HTTPException(
                503,
                {"code": "resource_busy", "message": "Try again in 1 second."},
                headers={"Retry-After": "1"},
            )
        ),
    )
    with pytest.raises(HTTPException) as busy:
        await limits.auth_admit(object(), purpose="login", identity=IDENTITY)
    assert busy.value.status_code == 503
    assert increments == ["auth.refusal.login"]


@pytest.mark.asyncio
async def test_network_refusal_precedes_global(memory_auth_policy, monkeypatch):
    identity = limits.ClientIdentity("192.0.2.7", "direct", True)
    for _ in range(60):
        d = await limits.auth_admit(None, purpose="login", identity=identity)
        await limits.auth_finish(None, d.reservation, outcome="cancelled")
    global_admit = AsyncMock(side_effect=AssertionError("global charged after network refusal"))
    monkeypatch.setattr(limits, "_admit_global", global_admit)
    with pytest.raises(HTTPException) as refused:
        await limits.auth_admit(None, purpose="login", identity=identity)
    assert refused.value.status_code == 429
    global_admit.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_absolute_store_deadline(monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.sleep(0.6)
        return [1, 0]

    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 1)  # the production deadline, two 0.6 s stages
    monkeypatch.setattr(limits, "_auth_eval", slow)
    monkeypatch.setattr(limits, "_admit_global", slow)
    started = time.monotonic()
    with pytest.raises(HTTPException) as refused:
        await limits.auth_admit(
            object(), purpose="login", identity=limits.ClientIdentity("192.0.2.8", "direct", True)
        )
    assert refused.value.status_code == 503
    assert time.monotonic() - started < 1.3


@pytest.mark.parametrize("reply", [None, [], [1], ["1", 0], [1, -1], [3, 0], True])
@pytest.mark.asyncio
async def test_malformed_store_reply_is_closed(monkeypatch, reply):
    monkeypatch.setattr(limits, "_auth_eval", AsyncMock(return_value=reply))
    monkeypatch.setattr(limits, "_admit_global", AsyncMock())
    with pytest.raises(HTTPException) as refused:
        await limits.auth_admit(object(), purpose="login", identity=IDENTITY)
    assert refused.value.status_code == 503


@pytest.mark.parametrize("failure", ["disconnect", "blackhole", "cancel"])
@pytest.mark.asyncio
async def test_store_failure_and_cancellation(monkeypatch, failure):
    async def unavailable(*args):
        if failure == "disconnect":
            raise ConnectionError("private detail")
        if failure == "cancel":
            raise asyncio.CancelledError
        await asyncio.Event().wait()

    monkeypatch.setattr(limits, "_auth_eval", unavailable)
    monkeypatch.setattr(limits, "_admit_global", AsyncMock())
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.02)
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else HTTPException) as refused:
        await limits.auth_admit(object(), purpose="login", identity=IDENTITY)
    if failure != "cancel":
        assert refused.value.status_code == 503
        assert "private detail" not in str(refused.value.detail)


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_fifth_failure_waits_without_poll_renewal(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    for _ in range(5):
        d = await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
        assert d.retry_after_seconds == 0
        assert await limits.auth_finish(r, d.reservation, outcome="failed")
    first_ttl = await r.pttl(f"auth:v1:fail:{key}")
    first_gate = await r.hget(f"auth:v1:fail:{key}", "ready_at_ms")
    for _ in range(8):
        d = await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
        assert d.reservation is None
        assert 1 <= d.retry_after_seconds <= 2
    assert await r.hget(f"auth:v1:fail:{key}", "ready_at_ms") == first_gate
    assert 0 < await r.pttl(f"auth:v1:fail:{key}") <= first_ttl <= 900_000


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_a_finish_does_not_wait_out_its_own_start(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")

    async def admit(**kwargs):
        return await limits.auth_admit(
            r, purpose="reauth", identity=IDENTITY, account_key=key, **kwargs
        )

    for _ in range(5):
        started = await admit()
        assert await limits.auth_finish(r, started.reservation, outcome="failed")
    ready = await r.hget(f"auth:v1:fail:{key}", "ready_at_ms")
    finish = await admit(charged_at_start=True)
    assert finish.reservation is not None
    # The next start still waits, and a finish neither lengthens nor shortens that wait.
    assert await r.hget(f"auth:v1:fail:{key}", "ready_at_ms") == ready
    # A factor refused in that finish is one more failure.
    assert await limits.auth_finish(r, finish.reservation, outcome="failed")
    assert await r.hget(f"auth:v1:fail:{key}", "failures") == b"6"
    # A refund takes back one attempt and leaves the wait alone.
    ready = await r.hget(f"auth:v1:fail:{key}", "ready_at_ms")
    half = await admit(charged_at_start=True)
    assert await limits.auth_finish(r, half.reservation, outcome="refunded")
    assert await r.hget(f"auth:v1:fail:{key}", "failures") == b"5"
    assert await r.hget(f"auth:v1:fail:{key}", "ready_at_ms") == ready
    refused = await admit()
    assert refused.reservation is None and refused.retry_after_seconds == 2
    # With nothing charged it creates no window.
    other = await limits.auth_admit(
        r, purpose="reauth", identity=IDENTITY, account_key=f"{key}-other", charged_at_start=True
    )
    assert await limits.auth_finish(r, other.reservation, outcome="refunded")
    assert not await r.exists(f"auth:v1:fail:{key}-other")


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_pending_idempotency_expiry_and_late_finish(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    decisions = await asyncio.gather(
        *(
            limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
            for _ in range(40)
        )
    )
    admitted = [d.reservation for d in decisions if d.reservation]
    assert len(admitted) == 5
    assert await limits.auth_finish(r, admitted[0], outcome="failed")
    assert not await limits.auth_finish(r, admitted[0], outcome="failed")
    assert await r.hget(f"auth:v1:fail:{key}", "failures") == b"1"
    await r.pexpire(f"auth:v1:reservation:{admitted[1].id}", 1)
    await asyncio.sleep(0.02)
    assert not await limits.auth_finish(r, admitted[1], outcome="failed")
    assert await limits.auth_finish(r, admitted[2], outcome="complete")
    assert not await limits.auth_finish(r, admitted[3], outcome="failed")
    assert not await r.exists(f"auth:v1:fail:{key}")


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_tiers_and_forced_window_expiry(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    fail = f"auth:v1:fail:{key}"
    for previous, delay in [(9, 10), (19, 30)]:
        await r.hset(fail, mapping={"failures": previous, "ready_at_ms": 0})
        await r.pexpire(fail, 5000)
        before = await r.pttl(fail)
        d = await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
        assert await limits.auth_finish(r, d.reservation, outcome="failed")
        assert (
            await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
        ).retry_after_seconds == delay
        assert 0 < await r.pttl(fail) <= before
    await r.pexpire(fail, 1)
    async with asyncio.timeout(1):
        while await r.exists(fail):
            await asyncio.sleep(0.01)
    assert (
        await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_independent_clients_and_lost_committed_reply(real_auth_redis):
    import os

    from redis.asyncio import Redis

    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")

    class LostReply:
        async def eval(self, script, numkeys, *args):
            reply = await r.eval(script, numkeys, *args)
            if script == limits._AUTH_RESERVE:
                raise ConnectionError("lost reply after commit")
            return reply

    with pytest.raises(HTTPException) as unavailable:
        await limits.auth_admit(LostReply(), purpose="login", identity=IDENTITY, account_key=key)
    assert unavailable.value.status_code == 503
    ids = await r.zrange(f"auth:v1:pending:{key}", 0, -1)
    assert len(ids) == 1
    assert 0 < await r.pttl(f"auth:v1:reservation:{ids[0].decode()}") <= 30000
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as second:
        decisions = await asyncio.gather(
            *(
                limits.auth_admit(
                    second if i % 2 else r, purpose="login", identity=IDENTITY, account_key=key
                )
                for i in range(40)
            )
        )
        admitted = [d.reservation for d in decisions if d.reservation]
        try:
            assert len(admitted) == 4
            for reservation in admitted:
                assert await limits.auth_finish(second, reservation, outcome="failed")
                assert not await limits.auth_finish(r, reservation, outcome="failed")
        finally:
            await r.delete(*(f"auth:v1:reservation:{a.id}" for a in admitted))


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_lost_finish_reply_cannot_charge_twice(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    reservation = (
        await limits.auth_admit(r, purpose="login", identity=IDENTITY, account_key=key)
    ).reservation

    class LostFinish:
        async def eval(self, script, numkeys, *args):
            reply = await r.eval(script, numkeys, *args)
            if script == limits._AUTH_FINISH:
                raise ConnectionError("lost completion reply")
            return reply

    with pytest.raises(HTTPException) as unavailable:
        await limits.auth_finish(LostFinish(), reservation, outcome="failed")
    assert unavailable.value.status_code == 503
    assert not await limits.auth_finish(r, reservation, outcome="failed")
    assert await r.hget(f"auth:v1:fail:{key}", "failures") == b"1"
    assert 0 < await r.pttl(f"auth:v1:fail:{key}") <= 900000


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_real_redis_factor_alert_and_success_claim_are_exact(real_auth_redis):
    r = real_auth_redis
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    ceremony = limits.auth_key("factor-jti", uuid.uuid4().hex)
    for index in range(5):
        reservation = (
            await limits.auth_admit(
                r, purpose="factor", identity=IDENTITY, account_key=key, ceremony_key=ceremony
            )
        ).reservation
        assert await limits.auth_finish(r, reservation, outcome="failed")
        assert await limits.auth_factor_alert(r, reservation) == (index == 4)
        assert not await limits.auth_factor_alert(r, reservation)
    key = limits.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    ceremony = limits.auth_key("factor-jti", uuid.uuid4().hex)
    reservations = [
        (
            await limits.auth_admit(
                r, purpose="factor", identity=IDENTITY, account_key=key, ceremony_key=ceremony
            )
        ).reservation
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(limits.auth_finish(r, a, outcome="complete") for a in reservations)
    )
    assert results.count(True) == 1
