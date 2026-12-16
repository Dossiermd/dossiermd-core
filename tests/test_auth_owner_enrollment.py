"""An owner-proven passkey begin retains its authority until completion."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select

import app.db as db
from app.deps import get_redis
from app.main import app
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security import totp
from app.security.tokens import create_token
from app.services import auth_links, passkeys
from app.services import ratelimit as admission
from tests.test_auth_owner_lane import EMAIL, account, exchanged, issued
from tests.test_auth_step_up import MemoryRedis
from tests.test_devices import PASSWORD, _register
from tests.test_twofa import _code

pytestmark = pytest.mark.asyncio


@pytest.fixture
def enrollment_redis(client):
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


async def begin(client, mail, monkeypatch, *, email=EMAIL, recovery=False, before_begin=None):
    tokens = await _register(client, email)
    secret = totp.generate_secret()
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == email))
        user.totp_enabled, user.totp_secret = True, secret
        user.totp_recovery = json.dumps([totp.hash_recovery_code("enrollment-recovery")])
        await session.commit()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    proof = await exchanged(
        client, (await issued(client, mail, email=email))[0], stage="reauth", headers=headers
    )
    if before_begin is not None:
        before_begin()
    response = await client.post(
        "/auth/passkeys/register/begin",
        headers=headers,
        json={
            "current_password": PASSWORD,
            "totp_code": "enrollment-recovery" if recovery else _code(secret),
            **proof,
        },
    )
    assert response.status_code == 200, response.text
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"owner-enrollment", credential_public_key=b"key", sign_count=0
            )
        ),
    )
    return headers


async def complete(client, headers):
    return await client.post(
        "/auth/passkeys/register/complete", headers=headers, json={"credential": {}}
    )


async def assert_no_credential():
    async with db.SessionLocal() as session:
        assert await session.scalar(select(WebauthnCredential)) is None


async def test_owner_enrollment_completes_during_ordinary_saturation(
    client, mail, monkeypatch, enrollment_redis, memory_auth_policy
):
    email = f"owner-enrollment-{uuid.uuid4().hex}@example.com"
    headers = await begin(client, mail, monkeypatch, email=email, recovery=True)
    key = admission.auth_account_key(email)
    memory_auth_policy.failures[key] = {"count": 20, "ready": 900000, "expires": 900000}
    memory_auth_policy.pending[key] = {str(n): 30000 for n in range(5)}
    memory_auth_policy.counters[f"auth:v1:user:passkey_enroll:{key}"] = (30, 60000)
    response = await complete(client, headers)
    assert response.status_code == 201, response.text
    assert json.loads((await account(email=email)).totp_recovery) == []
    # Remove ordinary saturation so the replay must fail on the consumed ceremony itself.
    memory_auth_policy.failures.pop(key, None)
    memory_auth_policy.pending.pop(key, None)
    memory_auth_policy.counters.pop(f"auth:v1:user:passkey_enroll:{key}", None)
    assert (await complete(client, headers)).status_code == 400
    async with db.SessionLocal() as session:
        assert len(list((await session.scalars(select(WebauthnCredential))).all())) == 1


@pytest.mark.parametrize("change", ["recovery_set", "authority", "expiry", "session"])
async def test_owner_enrollment_rejects_changed_authority(
    client, mail, monkeypatch, enrollment_redis, memory_auth_policy, change
):
    headers = await begin(
        client,
        mail,
        monkeypatch,
        before_begin=lambda: memory_auth_policy.advance(290 if change == "expiry" else 0),
    )
    user = await account()
    if change == "recovery_set":
        async with db.SessionLocal() as session:
            row = await session.get(User, user.id)
            row.totp_recovery = "[]"
            await session.commit()
    elif change == "authority":
        await auth_links.invalidate_auth_links(
            None, email=EMAIL, credential_epoch=auth_links.auth_credential_epoch(user)
        )
    elif change == "expiry":
        # The ceremony cache deliberately retains the challenge: authority has its own deadline.
        memory_auth_policy.advance(10)
    else:
        from uuid import UUID

        from app.security.tokens import TokenBindings, decode_token

        claims = decode_token(headers["Authorization"].partition(" ")[2], expected_type="access")
        # A different access token on the same live installation is a different session.
        headers = {
            "Authorization": "Bearer "
            + create_token(
                str(user.id),
                "access",
                token_version=user.token_version,
                jti="other-enrollment-session",
                bindings=TokenBindings(
                    device_id=UUID(claims["did"]), device_epoch=claims.get("de")
                ),
            )
        }
    response = await complete(client, headers)
    assert response.status_code == 400, response.text
    await assert_no_credential()


async def test_pre_fix_enrollment_state_cannot_drop_owner_authority(
    client, mail, monkeypatch, enrollment_redis
):
    headers = await begin(client, mail, monkeypatch)
    key = passkeys._REG + str((await account()).id)
    state = json.loads(enrollment_redis.values[key])
    state.pop("owner", None)
    enrollment_redis.values[key] = json.dumps(state)
    response = await complete(client, headers)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "That passkey setup has expired. Start again."
    await assert_no_credential()


@pytest.mark.parametrize("change", ["recovery_set", "device_epoch", "authority", "expiry"])
async def test_owner_enrollment_rechecks_after_verification(
    client, mail, monkeypatch, enrollment_redis, memory_auth_policy, change
):
    from app.models.device import UserDevice
    from app.security.tokens import decode_token

    headers = await begin(client, mail, monkeypatch)
    user = await account()
    original = admission.auth_finish

    async def finish_then_change(*args, **kwargs):
        result = await original(*args, **kwargs)
        if kwargs.get("outcome") != "passed":
            return result
        if change == "authority":
            await auth_links.invalidate_auth_links(
                None, email=EMAIL, credential_epoch=auth_links.auth_credential_epoch(user)
            )
        elif change == "expiry":
            # Expiry while the verifier is running must prevent its accounting finish.
            return result
        else:
            async with db.SessionLocal() as session:
                if change == "recovery_set":
                    row = await session.get(User, user.id)
                    row.totp_recovery = "[]"
                else:
                    from uuid import UUID

                    claims = decode_token(
                        headers["Authorization"].partition(" ")[2], expected_type="access"
                    )
                    device = await session.get(UserDevice, UUID(claims["did"]))
                    device.auth_epoch += 1
                await session.commit()
        return result

    monkeypatch.setattr(admission, "auth_finish", finish_then_change)
    if change == "expiry":
        verifier = passkeys.verify_registration_response

        def verify_then_expire(**kwargs):
            result = verifier(**kwargs)
            memory_auth_policy.advance(300)
            return result

        monkeypatch.setattr(passkeys, "verify_registration_response", verify_then_expire)
    response = await complete(client, headers)
    if change == "device_epoch":
        # In prepare a token signed at an older device epoch is itself refused,
        # before the owner-proof recheck: the device was signed out since it was minted.
        assert response.status_code == 401, response.text
        assert response.json()["detail"]["code"] == "device_revoked"
        await assert_no_credential()
        return
    assert response.status_code == (503 if change == "expiry" else 400), response.text
    if change != "expiry":
        assert response.json()["detail"] == "This sign-in proof is invalid or has expired."
    await assert_no_credential()


@pytest.mark.foundation_redis
@pytest.mark.parametrize("invalidated", [False, True])
async def test_real_redis_owner_enrollment_continuation(
    client, mail, monkeypatch, real_auth_redis, invalidated
):
    from app.services import email_budgets

    app.dependency_overrides[get_redis] = lambda: real_auth_redis

    async def budget_eval(keys, args):
        result, wait = await real_auth_redis.eval(email_budgets._EVENT, len(keys), *keys, *args)
        return result.decode(), int(wait)

    monkeypatch.setattr(email_budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(email_budgets, "_eval", budget_eval)
    # Mail coalescing and daily pools survive in real Redis between parametrized cases/runs.
    email = f"owner-enrollment-{uuid.uuid4().hex}@example.com"
    headers = await begin(client, mail, monkeypatch, email=email)
    key = admission.auth_account_key(email)
    await real_auth_redis.set(f"auth:v1:user:passkey_enroll:{key}", 30, ex=60)
    if invalidated:
        await auth_links.invalidate_auth_links(
            real_auth_redis,
            email=email,
            credential_epoch=auth_links.auth_credential_epoch(await account(email=email)),
        )
    response = await complete(client, headers)
    assert response.status_code == (400 if invalidated else 201), response.text
    if invalidated:
        await assert_no_credential()
