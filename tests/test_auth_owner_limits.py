"""Protected ceilings must reject atomically without charging unproven callers."""

import asyncio
import secrets
import uuid

import pytest
from fastapi import HTTPException

from app.config import get_settings
from app.deps import get_redis
from app.main import app
from app.services import auth_links
from app.services import ratelimit as admission
from tests.capability_helpers import HandleStore
from tests.test_auth_owner_lane import EMAIL, account, link_exchange
from tests.test_devices import _register

pytestmark = pytest.mark.asyncio


async def exercise_ceiling(redis, dimension, concurrent):
    cap, window = (5, 300) if dimension == "account" else (30, 60)
    # Distinct IPv6 /64s keep the account case independent of the network ceiling.
    network_id = uuid.uuid4().int >> 96
    prefix = f"2001:db8:{network_id >> 16:x}:{network_id & 65535:x}"
    account_key = admission.auth_account_key(f"{uuid.uuid4().hex}@example.com")
    gate = asyncio.Event()

    def identity(index):
        ip = (
            f"{prefix}::{index + 1}"
            if dimension == "network"
            else (f"2001:db8:{network_id >> 16:x}:{index:x}::1")
        )
        return admission.ClientIdentity(ip, "direct", True)

    async def admit(index, *, wait=False):
        if wait:
            await gate.wait()
        try:
            await auth_links.protected_admit(
                redis,
                account_key=account_key
                if dimension == "account"
                else (admission.auth_account_key(f"{index}-{account_key}@example.com")),
                identity=identity(index),
            )
        except HTTPException as exc:
            assert exc.status_code == 429
            assert 1 <= int(exc.headers["Retry-After"]) <= window
            return False
        return True

    # Every below-limit admission succeeds. One remaining place is shared by all contenders.
    for index in range(cap - 1):
        assert await admit(index)
    if concurrent:
        tasks = [asyncio.create_task(admit(cap + i, wait=True)) for i in range(20)]
        gate.set()
        assert (await asyncio.gather(*tasks)).count(True) == 1
    else:
        assert await admit(cap - 1)
        assert not await admit(cap)
    assert not await admit(cap + 30)
    # Rejection must not increment the other bucket. Its whole allowance remains usable.
    if dimension == "account":
        for i in range(30):
            await auth_links.protected_admit(
                redis,
                account_key=admission.auth_account_key(f"unspent-{i}-{account_key}@example.com"),
                identity=identity(cap + 30),
            )
    else:
        rejected_account = admission.auth_account_key(f"{cap + 30}-{account_key}@example.com")
        for i in range(5):
            await auth_links.protected_admit(
                redis,
                account_key=rejected_account,
                identity=admission.ClientIdentity(f"2001:db8:ffff:{i:x}::1", "direct", True),
            )


@pytest.mark.parametrize("dimension", ["account", "network"])
@pytest.mark.parametrize("concurrent", [False, True], ids=["boundary", "concurrent"])
async def test_protected_ceiling(memory_auth_policy, dimension, concurrent):
    await exercise_ceiling(None, dimension, concurrent)


@pytest.mark.foundation_redis
@pytest.mark.parametrize("dimension", ["account", "network"])
@pytest.mark.parametrize("concurrent", [False, True], ids=["boundary", "concurrent"])
async def test_real_redis_protected_ceiling(real_auth_redis, dimension, concurrent):
    await exercise_ceiling(real_auth_redis, dimension, concurrent)


async def exercise_invalid_proofs(client, redis, monkeypatch, read_counter):
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    app.dependency_overrides[get_redis] = lambda: redis
    await _register(client, EMAIL)
    user = await account()
    key = admission.auth_account_key(EMAIL)
    token = secrets.token_urlsafe(32)
    await auth_links.store_signin_authority(
        redis,
        account_key=key,
        user_id=user.id,
        credential_epoch=auth_links.auth_credential_epoch(user),
        email_epoch=auth_links.auth_email_epoch(EMAIL),
        token=token,
        code=auth_links._new_code(),
    )
    account_bucket = f"auth:v1:protected:account:{key}"
    network_bucket = "auth:v1:protected:network:" + admission.network_bucket(
        admission.ClientIdentity("127.0.0.1", "direct", True)
    )

    async def exchange(proof, *, stage="primary"):
        # A mailed link is opened, then exchanged with its handle.
        return await link_exchange(client, proof, stage=stage)

    for _ in range(6):
        assert (await exchange(secrets.token_urlsafe(32))).status_code == 404
        # Even a real link cannot spend protected capacity on unauthenticated reauth.
        assert (await exchange(token, stage="reauth")).status_code == 404
    assert await read_counter(account_bucket) == 0
    assert await read_counter(network_bucket) == 0
    assert (await exchange(token)).status_code == 200
    for _ in range(6):
        assert (await exchange(token)).status_code == 404
    assert await read_counter(account_bucket) == 1
    assert await read_counter(network_bucket) == 1


async def test_invalid_proofs_cannot_spend_protected_capacity(
    client, monkeypatch, memory_auth_policy
):
    async def counter(key):
        return memory_auth_policy.counters.get(key, (0, 0))[0]

    # The opened handle needs a handle store; the auth state itself is the memory policy.
    await exercise_invalid_proofs(client, HandleStore(), monkeypatch, counter)


@pytest.mark.foundation_redis
async def test_real_redis_invalid_proofs_cannot_spend_protected_capacity(
    client, monkeypatch, real_auth_redis
):
    async def counter(key):
        return int(await real_auth_redis.get(key) or 0)

    await exercise_invalid_proofs(client, real_auth_redis, monkeypatch, counter)
