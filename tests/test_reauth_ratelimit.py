"""Failure-only throttles fail open, but never charge successes or reset a failure window."""

from __future__ import annotations

import asyncio
import os
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services.ratelimit import FailureLimit, rate_limit
from tests.test_auth_step_up import MemoryRedis

pytestmark = pytest.mark.asyncio


async def test_only_failures_count_and_the_window_is_not_extended():
    redis = MemoryRedis()
    throttle = FailureLimit(redis, "test", limit=2, window_seconds=60)
    for _ in range(5):
        await throttle.check()
    assert redis.values == {}
    await throttle.record_failure()
    assert redis.expirations["rl:test"] == 60
    redis.expirations["rl:test"] = 31
    await throttle.check()
    await throttle.record_failure()
    assert redis.expirations["rl:test"] == 31
    with pytest.raises(HTTPException) as refusal:
        await throttle.check()
    assert refusal.value.status_code == 429
    assert refusal.value.detail == "Too many attempts. Please wait a moment and try again."
    assert refusal.value.headers == {"Retry-After": "31"}
    redis.values.clear()  # the TTL expires
    await throttle.check()


@pytest.mark.parametrize(
    "redis",
    [
        None,
        AsyncMock(
            get=AsyncMock(side_effect=ConnectionError), eval=AsyncMock(side_effect=ConnectionError)
        ),
    ],
)
async def test_failure_limit_fails_open_without_redis(redis):
    throttle = FailureLimit(redis, "test", limit=1, window_seconds=60)
    await throttle.check()
    await throttle.record_failure()


async def test_failure_limit_fails_open_when_redis_stalls(monkeypatch):
    import app.services.ratelimit as limits

    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.01)

    async def stalled(*args):
        await asyncio.Event().wait()

    throttle = FailureLimit(
        AsyncMock(get=stalled, eval=stalled), "test", limit=1, window_seconds=60
    )
    await asyncio.wait_for(throttle.check(), timeout=1)
    await asyncio.wait_for(throttle.record_failure(), timeout=1)


async def test_a_lost_increment_reply_cannot_leave_a_counter_without_expiry():
    class LostReplyRedis(MemoryRedis):
        async def incr(self, key):
            await super().incr(key)
            raise ConnectionError("reply lost after increment")

        async def eval(self, script, number_of_keys, key, seconds):
            await super().eval(script, number_of_keys, key, seconds)
            raise ConnectionError("reply lost after atomic increment and expiry")

    redis = LostReplyRedis()
    throttle = FailureLimit(redis, "test", limit=1, window_seconds=60)
    await throttle.record_failure()
    assert redis.values["rl:test"] == 1
    assert redis.expirations["rl:test"] == 60


async def test_failure_limit_runs_the_real_lua_script_against_redis():
    from redis.asyncio import Redis

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("no Redis (DM_TEST_REDIS_URL) — real Lua test skipped")
    async with Redis.from_url(url) as redis:
        throttle = FailureLimit(redis, f"real-test:{uuid.uuid4().hex}", limit=2, window_seconds=60)
        try:
            for _ in range(5):
                await throttle.check()
            assert await redis.get(throttle.bucket) is None
            await throttle.record_failure()
            assert await redis.get(throttle.bucket) == b"1"
            assert 0 < await redis.ttl(throttle.bucket) <= 60
            await redis.expire(throttle.bucket, 30)
            await throttle.record_failure()
            assert await redis.get(throttle.bucket) == b"2"
            assert 0 < await redis.ttl(throttle.bucket) <= 30
            with pytest.raises(HTTPException) as refusal:
                await throttle.check()
            assert refusal.value.status_code == 429
            assert 0 < int(refusal.value.headers["Retry-After"]) <= 30
            await redis.pexpire(throttle.bucket, 20)
            await asyncio.sleep(0.05)
            await throttle.check()
            assert await redis.get(throttle.bucket) is None
        finally:
            await redis.delete(throttle.bucket)


async def test_a_rate_limit_charge_carries_its_expiry_against_redis():
    """A separate EXPIRE that failed used to leave the bucket in Redis for good."""
    from redis.asyncio import Redis

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("DM_TEST_REDIS_URL not supplied")

    class NoExpire(Redis):
        async def expire(self, *args, **kwargs):
            raise ConnectionError("injected EXPIRE failure")

    async with NoExpire.from_url(url) as redis:
        key = f"real-window:{uuid.uuid4().hex}"
        bucket = await rate_limit(redis, key, limit=2, window_seconds=86_400)
        try:
            assert 0 < await redis.ttl(bucket) <= 86_400
            await redis.pexpire(bucket, 30_000)
            await rate_limit(redis, key, limit=2, window_seconds=86_400)
            assert 0 < await redis.ttl(bucket) <= 30  # a later charge does not extend it
            with pytest.raises(HTTPException) as refusal:
                await rate_limit(redis, key, limit=2, window_seconds=86_400)
            assert refusal.value.status_code == 429
        finally:
            await redis.delete(bucket)


async def test_a_rate_limit_charge_carries_its_expiry():
    class NoExpire(MemoryRedis):
        async def expire(self, *args, **kwargs):
            raise ConnectionError("injected EXPIRE failure")

    redis = NoExpire()
    bucket = await rate_limit(redis, "test", limit=1, window_seconds=60)
    assert redis.expirations == {bucket: 60}


@pytest.mark.parametrize("operation", ["check", "record_failure"])
async def test_configured_factor_failure_budget_refuses_redis_outage(operation):
    redis = AsyncMock(
        get=AsyncMock(side_effect=ConnectionError), eval=AsyncMock(side_effect=ConnectionError)
    )
    throttle = FailureLimit(redis, "factor", limit=10, window_seconds=900, fail_closed=True)
    with pytest.raises(HTTPException) as refused:
        await getattr(throttle, operation)()
    assert refused.value.status_code == 503
    assert refused.value.headers == {"Retry-After": "5"}


@pytest.mark.parametrize("operation", ["check", "record_failure"])
async def test_factor_failure_budget_distinguishes_unconfigured_from_startup_outage(operation):
    unconfigured = FailureLimit(None, "factor", limit=10, window_seconds=900, fail_closed=True)
    await getattr(unconfigured, operation)()
    degraded = FailureLimit(
        None, "factor", limit=10, window_seconds=900, fail_closed=True, degraded=True
    )
    with pytest.raises(HTTPException) as refused:
        await getattr(degraded, operation)()
    assert refused.value.status_code == 503
    assert refused.value.headers == {"Retry-After": "5"}
