"""Password resets never mint sessions; adding a sign-in method requires step-up."""

from __future__ import annotations

import datetime
import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import Response

import app.db as db
from app.api import auth as auth_api
from app.deps import CurrentUser, get_redis
from app.main import app
from app.models.device import UserDevice
from app.models.family import Family, Membership, Role
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security import totp
from app.security.principal import Principal
from app.security.tokens import create_token, decode_token
from app.services import passkeys
from scripts.limiter_policy import limiter_registry
from tests.capability_client import issue_reset_token, reset_password
from tests.session_cases import forget_used_codes, refresh
from tests.test_devices import DEV_A, DEV_B, PASSWORD, _auth, _register
from tests.test_twofa import _code

pytestmark = pytest.mark.asyncio
NEW_PASSWORD = "a new strong password 1"


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.expirations = {}

    async def set(self, key, value, **kwargs):
        if kwargs.get("nx") and key in self.values:
            return False
        self.values[key] = value
        self.expirations[key] = kwargs.get("ex")
        return True

    async def get(self, key):
        return self.values.get(key)

    async def delete(self, key):
        self.values.pop(key, None)
        self.expirations.pop(key, None)

    async def incr(self, key):
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def expire(self, key, seconds, *, nx=False):
        if key not in self.values or (nx and self.expirations.get(key) is not None):
            return False
        self.expirations[key] = seconds
        return True

    async def ttl(self, key):
        return self.expirations.get(key, -1)

    async def eval(self, script, numkeys, key, argument, *arguments):
        from app.services.audit_sink import _RELEASE
        from app.services.cost_admission import _ANONYMOUS_ADMIT
        from app.services.passkeys import _REGISTRATION_CONSUME
        from app.services.ratelimit import _TWOFA_ADMIT, _TWOFA_FINISH

        if script == _ANONYMOUS_ADMIT:
            (window_ms,) = arguments
            now_ms = int(time.time() * 1000)
            state = self.values.get(key)
            if state is None or now_ms - state["started"] >= window_ms:
                self.values[key] = {"started": now_ms, "count": 1}
                self.expirations[key] = window_ms / 1000
                return 1
            if state["count"] >= argument:
                return 0
            state["count"] += 1
            return 1
        if script in (_REGISTRATION_CONSUME, _RELEASE):
            if self.values.get(key) != argument:
                return 0
            await self.delete(key)
            return 1

        if script == _TWOFA_ADMIT:
            state = self.values.setdefault(key, {"failures": 0, "pending": 0})
            if state["failures"] >= 5:
                return -1
            if state["failures"] + state["pending"] >= 5:
                return -2
            state["pending"] += 1
            self.expirations[key] = argument
            return 1
        if script == _TWOFA_FINISH:
            if key not in self.values:
                return 0
            state = self.values[key]
            state["pending"] -= 1
            state["failures"] += argument
            return state["failures"] if argument else 0
        # Lua runs on the server atomically; client-method reply failures cannot
        # interrupt its increment/expiry between the two operations.
        count = self.values.get(key, 0) + 1
        self.values[key] = count
        if count == 1:
            self.expirations[key] = argument
        return count


@pytest.fixture
def redis(client):
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    return redis


@pytest.mark.parametrize("budget", ["anonymous", "invite_start", "invite_verify"])
async def test_memory_redis_admission_caps_and_renews_without_extending_window(monkeypatch, budget):
    from fastapi import HTTPException

    from app.services.cost_admission import admit_anonymous
    from app.services.ratelimit import invitation_attempt_limit

    store = MemoryRedis()
    now = 1000.0
    monkeypatch.setattr(time, "time", lambda: now)
    invite_id = uuid.uuid4()
    limit, window, status = {
        "anonymous": (120, 1, 503),
        "invite_start": (3, 3600, 429),
        "invite_verify": (10, 3600, 429),
    }[budget]

    async def admit():
        if budget == "anonymous":
            await admit_anonymous(store)
        else:
            await invitation_attempt_limit(
                store,
                invite_id,
                stage="start" if budget == "invite_start" else "verify",
                email="recipient@example.com",
            )

    await admit()
    now += window / 2
    for _ in range(limit - 1):
        await admit()
    with pytest.raises(HTTPException) as refused:
        await admit()
    assert refused.value.status_code == status
    now += window / 2
    await admit()


async def _factor(email, factor):
    secret = totp.generate_secret()
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one()
        if factor == "totp":
            user.totp_enabled = True
            user.totp_secret = await auth_api._enc_totp(secret, user.id)
        elif factor == "passkey":
            session.add(
                WebauthnCredential(
                    user_id=user.id, credential_id="dGVzdA", public_key=b"test", sign_count=0
                )
            )
        user_id = user.id
        await session.commit()
    return secret, await issue_reset_token(user_id)


async def _pat_factor(client, headers):
    setup = await client.post(
        "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
    )
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        headers=headers,
        json={"current_password": PASSWORD, "code": _code(secret)},
    )
    assert enabled.status_code == 200, enabled.text
    await forget_used_codes()
    # The enable ended every session: the caller's headers move to the fresh pair.
    headers.update(_auth(enabled.json()["session"]["access_token"]))
    return secret, enabled.json()["recovery_codes"][0]


async def test_api_token_requires_current_password(client, redis):
    reg = await _register(client, "pat-password-required@example.com")
    headers = _auth(reg["access_token"])
    response = await client.post("/me/api-tokens", headers=headers, json={"name": "Integration"})
    assert response.status_code == 422, response.text
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []


@pytest.mark.parametrize("code", ["123", "x" * 65])
async def test_api_token_rejects_out_of_bounds_factor_code(client, redis, code):
    reg = await _register(client, "pat-factor-code-length@example.com")
    headers = _auth(reg["access_token"])
    refused = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD, "totp_code": code},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"][0]["loc"] == ["body", "totp_code"]
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []


async def test_api_token_password_failures_share_reauth_throttle(client, redis):
    reg = await _register(client, "pat-password-throttle@example.com")
    headers = _auth(reg["access_token"])
    for _ in range(5):
        response = await client.post(
            "/me/api-tokens",
            headers=headers,
            json={"name": "Integration", "current_password": "wrong"},
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "current password is incorrect"
    # Reset only the endpoint call cap to isolate the retained shared failure budget.
    redis.values = {k: v for k, v in redis.values.items() if "api-token:user:" not in k}
    for path, body in (
        ("/me/api-tokens", {"name": "Integration", "current_password": PASSWORD}),
        ("/auth/passkeys/register/begin", {"current_password": PASSWORD}),
    ):
        blocked = await client.post(path, headers=headers, json=body)
        assert blocked.status_code == 429, blocked.text
        assert blocked.headers["Retry-After"] == "2"
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []


async def test_api_token_missing_factor_does_not_charge_failures(client, redis):
    reg = await _register(client, "pat-factor-required@example.com")
    headers = _auth(reg["access_token"])
    secret, _ = await _pat_factor(client, headers)
    for _ in range(5):
        missing = await client.post(
            "/me/api-tokens",
            headers=headers,
            json={"name": "Integration", "current_password": PASSWORD},
        )
        assert missing.status_code == 400, missing.text
        assert missing.json()["detail"] == "two-factor code is required"
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []
    assert not any("reauth-failure" in key for key in redis.values)
    assert not any("2fa-failure" in key for key in redis.values)
    # Missing input spends request admission but never the retired five-call mint cap.
    capped = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD},
    )
    assert capped.status_code == 400
    redis.values = {k: v for k, v in redis.values.items() if "api-token:user:" not in k}
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert created.status_code == 201, created.text
    assert (
        await client.get("/api/v1/whoami", headers=_auth(created.json()["token"]))
    ).status_code == 200


async def test_api_token_wrong_factor_charges_reauth_failures(client, redis, memory_auth_policy):
    reg = await _register(client, "pat-factor-throttle@example.com")
    headers = _auth(reg["access_token"])
    secret, _ = await _pat_factor(client, headers)
    # Enrollment used one check in the shared five-minute factor budget. Model
    # its window expiring so all five wrong PAT factors can spend reauth failures.
    redis.values = {k: v for k, v in redis.values.items() if "rl:2fa:user:" not in k}
    wrong_code = next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}"))
    for _ in range(5):
        wrong = await client.post(
            "/me/api-tokens",
            headers=headers,
            json={"name": "Integration", "current_password": PASSWORD, "totp_code": wrong_code},
        )
        assert wrong.status_code == 400, wrong.text
        assert wrong.json()["detail"] == "invalid two-factor code"
    from app.services.ratelimit import auth_account_key

    assert (
        memory_auth_policy.failures[auth_account_key("pat-factor-throttle@example.com")]["count"]
        == 5
    )
    # Isolate the shared failure bucket from the independent mint and check caps.
    redis.values = {
        k: v
        for k, v in redis.values.items()
        if "api-token:user:" not in k and "rl:2fa:user:" not in k
    }
    blocked = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert blocked.status_code == 429, blocked.text
    assert blocked.headers["Retry-After"] == "2"
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []


async def test_api_token_recovery_code_is_consumed_once(client, redis, mail):
    reg = await _register(client, "pat-recovery@example.com")
    headers = _auth(reg["access_token"])
    _, recovery_code = await _pat_factor(client, headers)
    body = {"name": "Integration", "current_password": PASSWORD, "totp_code": recovery_code}
    created = await client.post("/me/api-tokens", headers=headers, json=body)
    assert created.status_code == 201, created.text
    assert (
        await client.get("/api/v1/whoami", headers=_auth(created.json()["token"]))
    ).status_code == 200
    async with db.SessionLocal() as session:
        user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
        user = await session.get(User, user_id)
        assert totp.hash_recovery_code(recovery_code) not in json.loads(user.totp_recovery)
    reused = await client.post("/me/api-tokens", headers=headers, json=body)
    assert reused.status_code == 400, reused.text
    assert reused.json()["detail"] == "invalid two-factor code"
    assert len((await client.get("/me/api-tokens", headers=headers)).json()) == 1
    notices = await client.get(
        f"/families/{created.json()['family_id']}/notifications", headers=headers
    )
    assert len([n for n in notices.json() if n["kind"] == "security_api_token"]) == 1
    await mail.flush()
    assert len([m for m in mail.sent if "API token added" in m["subject"]]) == 1


async def test_api_token_wrong_password_does_not_consume_recovery_code(client, redis):
    reg = await _register(client, "pat-wrong-password-recovery@example.com")
    headers = _auth(reg["access_token"])
    _, recovery_code = await _pat_factor(client, headers)
    body = {"name": "Integration", "current_password": "wrong", "totp_code": recovery_code}
    refused = await client.post("/me/api-tokens", headers=headers, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "current password is incorrect"
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []
    async with db.SessionLocal() as session:
        user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
        user = await session.get(User, user_id)
        assert totp.hash_recovery_code(recovery_code) in json.loads(user.totp_recovery)
    body["current_password"] = PASSWORD
    created = await client.post("/me/api-tokens", headers=headers, json=body)
    assert created.status_code == 201, created.text


async def test_api_token_failed_mint_does_not_consume_recovery_code(client, redis, monkeypatch):
    from app.config import get_settings

    reg = await _register(client, "pat-failed-mint-recovery@example.com")
    headers = _auth(reg["access_token"])
    _, recovery_code = await _pat_factor(client, headers)
    body = {"name": "Integration", "current_password": PASSWORD, "totp_code": recovery_code}
    monkeypatch.setattr(get_settings(), "api_token_max_per_user", 0)
    refused = await client.post("/me/api-tokens", headers=headers, json=body)
    assert refused.status_code == 409, refused.text
    assert (await client.get("/me/api-tokens", headers=headers)).json() == []
    async with db.SessionLocal() as session:
        user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
        user = await session.get(User, user_id)
        assert totp.hash_recovery_code(recovery_code) in json.loads(user.totp_recovery)
    monkeypatch.setattr(get_settings(), "api_token_max_per_user", 1)
    created = await client.post("/me/api-tokens", headers=headers, json=body)
    assert created.status_code == 201, created.text


async def test_api_token_family_refusal_precedes_step_up(client, redis):
    reg = await _register(client, "pat-family-refusal@example.com")
    headers = _auth(reg["access_token"])
    _, recovery_code = await _pat_factor(client, headers)
    for _ in range(6):
        refused = await client.post(
            "/me/api-tokens",
            headers=headers,
            json={
                "name": "Integration",
                "family_id": str(uuid.uuid4()),
                "current_password": "wrong",
                "totp_code": recovery_code,
            },
        )
        assert refused.status_code == 404, refused.text
        # Current-target policy uses the same refusal for unavailable families/features.
        assert refused.json()["detail"] == "feature not available"
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD, "totp_code": recovery_code},
    )
    assert created.status_code == 201, created.text


@pytest.mark.parametrize("same_created_at", [False, True])
async def test_api_token_default_family_uses_membership_creation_order(
    client, redis, same_created_at
):
    reg = await _register(client, "pat-family-order@example.com")
    headers = _auth(reg["access_token"])
    user_id = uuid.UUID(decode_token(reg["access_token"], expected_type="access")["sub"])
    # A later-inserted membership must win by its earlier creation time (e.g. an imported
    # membership); identical times use the membership id. Keep family order opposite both.
    earlier_family_id = uuid.UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    created_at = datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        first_membership = (
            await session.execute(select(Membership).where(Membership.user_id == user_id))
        ).scalar_one()
        first_membership.created_at = created_at
        session.add(Family(id=earlier_family_id, name="Earlier membership's unit"))
        await session.flush()
        session.add(
            Membership(
                id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
                user_id=user_id,
                family_id=earlier_family_id,
                role=Role.owner,
                created_at=(
                    created_at if same_created_at else created_at - datetime.timedelta(days=1)
                ),
            )
        )
        await session.commit()
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    assert created.json()["family_id"] == str(earlier_family_id)
    identity = await client.get("/api/v1/whoami", headers=_auth(created.json()["token"]))
    assert identity.status_code == 200, identity.text
    assert identity.json()["family_id"] == str(earlier_family_id)


async def test_api_token_survives_sign_out_everywhere(client, redis):
    reg = await _register(client, "pat-survives-global-signout@example.com")
    headers = _auth(reg["access_token"])
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    signed_out = await client.post("/me/devices/revoke-all", headers=headers)
    assert signed_out.status_code == 204, signed_out.text
    assert (await client.get("/me", headers=headers)).status_code == 401
    assert (
        await client.get("/api/v1/whoami", headers=_auth(created.json()["token"]))
    ).status_code == 200


async def test_api_token_password_reset_revokes_tokens(client, redis):
    email = "pat-password-reset@example.com"
    reg = await _register(client, email)
    headers = _auth(reg["access_token"])
    _, reset_token = await _factor(email, "none")
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "Integration", "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    token_headers = _auth(created.json()["token"])
    assert (await client.get("/api/v1/whoami", headers=token_headers)).status_code == 200
    reset = await reset_password(client, reset_token, NEW_PASSWORD)
    assert reset.status_code == 204, reset.text
    assert (await client.get("/api/v1/whoami", headers=token_headers)).status_code == 401


@pytest.mark.parametrize("factor", ["totp", "passkey", "none"])
@pytest.mark.parametrize("endpoint", ["reset-password", "recover-account"])
async def test_reset_never_signs_in(client, mail, factor, endpoint):
    email = "reset-step-up@example.com"
    reg = await _register(client, email, DEV_A)
    secret, reset_token = await _factor(email, factor)
    if (factor, endpoint) == ("passkey", "reset-password"):
        await _factor(email, "totp")  # a passkey alone is held: test_password_reset_hold.py
    if endpoint == "reset-password":
        response = await reset_password(client, reset_token, NEW_PASSWORD)
    else:
        response = await client.post(
            "/auth/recover-account",
            json={
                "new_password": NEW_PASSWORD,
                "email": email,
                "recovery_code": reg["recovery_code"],
            },
            headers={"X-Device-Id": DEV_B},
        )
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert (await client.get("/me", headers=_auth(reg["access_token"]))).status_code == 401
    assert (await refresh(client, reg["refresh_token"])).status_code == 401
    async with db.SessionLocal() as session:
        devices = list((await session.execute(select(UserDevice))).scalars())
        assert len(devices) == 1 and devices[0].client_device_id == DEV_A
    login = await client.post("/auth/login", json={"email": email, "password": NEW_PASSWORD})
    assert login.status_code == 200, login.text
    if factor == "totp":
        assert login.json()["totp_required"] is True
        assert not {"access_token", "refresh_token"} & login.json().keys()
        verified = await client.post(
            "/auth/2fa/verify",
            json={"challenge": login.json()["challenge"], "code": _code(secret)},
        )
        assert verified.status_code == 200 and verified.json()["access_token"]
    elif (factor, endpoint) == ("passkey", "reset-password"):
        assert login.json()["totp_required"] is True  # the TOTP this case added stays
    else:
        assert login.json()["access_token"]
    if endpoint == "reset-password":
        assert (await reset_password(client, reset_token, NEW_PASSWORD)).status_code == 404
    else:
        await mail.flush()
        assert any("password was reset" in m["subject"] for m in mail.to(email))


async def test_twofa_enable_requires_current_password(client, redis):
    reg = await _register(client, "enable-step-up@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    code = _code(setup["secret"])
    missing = await client.post("/auth/2fa/enable", headers=headers, json={"code": code})
    assert missing.status_code in (400, 422), missing.text
    wrong = await client.post(
        "/auth/2fa/enable", headers=headers, json={"code": code, "current_password": "wrong"}
    )
    assert wrong.status_code == 400 and wrong.json()["detail"] == "current password is incorrect"
    assert (await client.get("/auth/2fa/status", headers=headers)).json()["enabled"] is False
    good = await client.post(
        "/auth/2fa/enable", headers=headers, json={"code": code, "current_password": PASSWORD}
    )
    assert good.status_code == 200, good.text


async def test_twofa_enable_rejects_wrong_code_with_current_password(client, redis):
    reg = await _register(client, "enable-wrong-code@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    code = next(f"{n:06}" for n in range(10) if not totp.verify(setup["secret"], f"{n:06}"))
    response = await client.post(
        "/auth/2fa/enable", headers=headers, json={"code": code, "current_password": PASSWORD}
    )
    assert response.status_code == 400 and response.json()["detail"] == "invalid two-factor code"
    assert (await client.get("/auth/2fa/status", headers=headers)).json()["enabled"] is False


@pytest.mark.parametrize("code", ["123", "x" * 65])
async def test_passkey_begin_rejects_out_of_bounds_factor_code(client, redis, code):
    reg = await _register(client, "passkey-code-length@example.com")
    response = await client.post(
        "/auth/passkeys/register/begin",
        headers=_auth(reg["access_token"]),
        json={"current_password": PASSWORD, "totp_code": code},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", "totp_code"]


@pytest.mark.parametrize("endpoint", ["/auth/2fa/enable", "/auth/passkeys/register/begin"])
async def test_enrollment_password_guesses_are_rate_limited(client, redis, endpoint):
    reg = await _register(client, "rate-step-up@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    body = {"code": _code(setup["secret"]), "current_password": "wrong"}
    for _ in range(5):
        response = await client.post(endpoint, headers=headers, json=body)
        assert response.status_code == 400, response.text
    assert (await client.post(endpoint, headers=headers, json=body)).status_code == 429


async def test_passkey_begin_requires_password_and_enabled_factor(client, redis):
    reg = await _register(client, "passkey-step-up@example.com")
    headers = _auth(reg["access_token"])
    missing = await client.post("/auth/passkeys/register/begin", headers=headers, json={})
    assert missing.status_code in (400, 422), missing.text
    wrong = await client.post(
        "/auth/passkeys/register/begin", headers=headers, json={"current_password": "wrong"}
    )
    assert wrong.status_code == 400
    good = await client.post(
        "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
    )
    assert good.status_code == 200 and good.json()["challenge"]
    secret, _ = await _factor("passkey-step-up@example.com", "totp")
    missing_code = await client.post(
        "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
    )
    assert missing_code.status_code == 400
    good = await client.post(
        "/auth/passkeys/register/begin",
        headers=headers,
        json={"current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert good.status_code == 200, good.text


async def test_passkey_begin_preserves_recovery_code_until_complete(client, redis, monkeypatch):
    reg = await _register(client, "passkey-recovery@example.com")
    await _factor("passkey-recovery@example.com", "totp")
    code = totp.generate_recovery_codes()[0]
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = json.dumps([totp.hash_recovery_code(code)])
        await session.commit()
    body = {"current_password": PASSWORD, "totp_code": code}
    headers = _auth(reg["access_token"])
    assert (
        await client.post("/auth/passkeys/register/begin", headers=headers, json=body)
    ).status_code == 200
    assert (
        await client.post("/auth/passkeys/register/begin", headers=headers, json=body)
    ).status_code == 200
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert json.loads(user.totp_recovery) == [totp.hash_recovery_code(code)]
    verifier = Mock(side_effect=ValueError("invalid credential"))
    monkeypatch.setattr(passkeys, "verify_registration_response", verifier)
    complete = {"credential": {}, "name": "Test key"}
    assert (
        await client.post("/auth/passkeys/register/complete", headers=headers, json=complete)
    ).status_code == 400
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert json.loads(user.totp_recovery) == [totp.hash_recovery_code(code)]
    verifier.side_effect = None
    verifier.return_value = SimpleNamespace(
        credential_id=b"test", credential_public_key=b"key", sign_count=0
    )
    assert (
        await client.post("/auth/passkeys/register/complete", headers=headers, json=complete)
    ).status_code == 201
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert json.loads(user.totp_recovery) == []
        assert len(list((await session.execute(select(WebauthnCredential))).scalars())) == 1


async def test_passkey_complete_requires_own_begin_challenge(client, redis, monkeypatch):
    first = await _register(client, "first-passkey@example.com")
    second = await _register(client, "second-passkey@example.com")
    verifier = Mock(
        return_value=SimpleNamespace(
            credential_id=b"test", credential_public_key=b"key", sign_count=0
        )
    )
    monkeypatch.setattr(passkeys, "verify_registration_response", verifier)
    body = {"credential": {}, "name": "Test key"}
    response = await client.post(
        "/auth/passkeys/register/complete", headers=_auth(first["access_token"]), json=body
    )
    assert response.status_code == 400
    verifier.assert_not_called()
    await client.post(
        "/auth/passkeys/register/begin",
        headers=_auth(first["access_token"]),
        json={"current_password": PASSWORD},
    )
    response = await client.post(
        "/auth/passkeys/register/complete", headers=_auth(second["access_token"]), json=body
    )
    assert response.status_code == 400
    verifier.assert_not_called()
    response = await client.post(
        "/auth/passkeys/register/complete", headers=_auth(first["access_token"]), json=body
    )
    assert response.status_code == 201
    verifier.assert_called_once()
    assert (
        await client.post(
            "/auth/passkeys/register/complete", headers=_auth(first["access_token"]), json=body
        )
    ).status_code == 400


async def test_passkey_login_obeys_totp(client, redis, monkeypatch):
    await _register(client, "passkey-login@example.com")
    secret, _ = await _factor("passkey-login@example.com", "totp")

    async def authenticate(session, *args, **kwargs):
        return (await session.execute(select(User))).scalar_one()

    monkeypatch.setattr(passkeys, "complete_authentication", authenticate)
    response = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": "test", "credential": {}},
        headers={"X-Device-Id": DEV_B},
    )
    assert response.status_code == 200
    assert response.json()["totp_required"] is True
    assert decode_token(response.json()["challenge"], expected_type="twofa")["jti"]
    assert not {"access_token", "refresh_token"} & response.json().keys()
    async with db.SessionLocal() as session:
        assert len(list((await session.execute(select(UserDevice))).scalars())) == 1
    verified = await client.post(
        "/auth/2fa/verify",
        json={"challenge": response.json()["challenge"], "code": _code(secret)},
        headers={"X-Device-Id": DEV_B},
    )
    assert verified.status_code == 200 and verified.json()["access_token"]


@pytest.mark.parametrize("endpoint", ["/auth/change-password", "/auth/2fa/disable"])
async def test_other_reauth_guesses_are_rate_limited(client, redis, endpoint):
    email = "other-reauth@example.com"
    reg = await _register(client, email)
    secret, _ = await _factor(email, "totp")
    body = (
        {"current_password": "wrong", "totp_code": _code(secret), "new_password": NEW_PASSWORD}
        if endpoint.endswith("change-password")
        else {
            "current_password": PASSWORD,
            "code": next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}")),
        }
    )
    for _ in range(5):
        response = await client.post(endpoint, headers=_auth(reg["access_token"]), json=body)
        assert response.status_code in (400, 403), response.text
    response = await client.post(endpoint, headers=_auth(reg["access_token"]), json=body)
    assert response.status_code == 429 and response.headers["retry-after"] == "2"


async def test_password_and_code_failures_share_one_reauth_bucket(client, redis):
    reg = await _register(client, "shared-reauth@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    bad = next(f"{n:06}" for n in range(10) if not totp.verify(setup["secret"], f"{n:06}"))
    for _ in range(2):
        assert (
            await client.post(
                "/auth/change-password",
                headers=headers,
                json={
                    "current_password": "wrong",
                    "new_password": NEW_PASSWORD,
                },
            )
        ).status_code == 400
    for _ in range(3):
        assert (
            await client.post(
                "/auth/2fa/enable",
                headers=headers,
                json={
                    "current_password": PASSWORD,
                    "code": bad,
                },
            )
        ).status_code == 400
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
            },
        )
    ).status_code == 429


async def test_successful_and_cancelled_enrollments_do_not_count(client, redis, memory_auth_policy):
    reg = await _register(client, "successful-reauth@example.com")
    headers = _auth(reg["access_token"])
    for _ in range(5):
        response = await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
            },
        )
        assert response.status_code == 200, response.text
    assert not any("reauth-failure" in key for key in redis.values)
    capped = await client.post(
        "/auth/passkeys/register/begin",
        headers=headers,
        json={"current_password": PASSWORD},
    )
    assert capped.status_code == 429
    # The independent enrollment call cap resets; successful checks did not spend failures.
    memory_auth_policy.advance(3601)
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    response = await client.post(
        "/auth/2fa/enable",
        headers=headers,
        json={
            "current_password": PASSWORD,
            "code": _code(setup["secret"]),
        },
    )
    assert response.status_code == 200, response.text
    assert not any("reauth-failure" in key for key in redis.values)


async def test_setup_has_a_per_account_call_limit(client, redis):
    reg = await _register(client, "setup-limit@example.com")
    headers = _auth(reg["access_token"])
    for _ in range(5):
        assert (
            await client.post(
                "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
            )
        ).status_code == 200
    assert (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).status_code == 429


@pytest.mark.parametrize("endpoint", ["setup", "enable"])
async def test_enrollment_rereads_user_under_a_lock(client, redis, monkeypatch, endpoint):
    """get_current_user loaded a stale row; another enrolment commits before our handler."""
    from fastapi import HTTPException

    from app.schemas import TwoFAEnableRequest, TwoFASetupRequest

    reg = await _register(client, "stale-enrollment@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    newer_secret = totp.generate_secret()
    while totp.verify(newer_secret, _code(setup["secret"])):
        newer_secret = totp.generate_secret()

    async with db.SessionLocal() as session:
        stale = (await session.execute(select(User))).scalar_one()
        async with db.SessionLocal() as other:
            user = await other.get(User, stale.id)
            if endpoint == "setup":
                user.totp_secret = await auth_api._enc_totp(newer_secret, user.id)
                user.totp_enabled = True
            else:
                # A competing setup replaces the PENDING secret only.
                user.totp_pending_secret = await auth_api._enc_totp(newer_secret, user.id)
            await other.commit()
        execute = session.execute
        locks = []

        async def track_lock(statement, *args, **kwargs):
            locks.append(
                (
                    statement._for_update_arg is not None,
                    statement.get_execution_options().get("populate_existing"),
                )
            )
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", track_lock)
        with pytest.raises(HTTPException) as refused:
            if endpoint == "setup":
                await auth_api.twofa_setup(
                    request=Request({"type": "http", "headers": [], "client": None}),
                    req=TwoFASetupRequest(current_password=PASSWORD),
                    redis_degraded=False,
                    current=CurrentUser(stale, Principal.user(str(stale.id))),
                    session=session,
                    redis=redis,
                )
            else:
                await auth_api.twofa_enable(
                    TwoFAEnableRequest(code=_code(setup["secret"]), current_password=PASSWORD),
                    request=Request({"type": "http", "headers": [], "client": None}),
                    response=Response(),
                    current=CurrentUser(stale, Principal.user(str(stale.id))),
                    session=session,
                    redis=redis,
                    redis_degraded=False,
                )
        assert refused.value.status_code == 409
        assert refused.value.detail == "Your sign-in settings changed. Please try again."
        assert (True, True) in locks


async def test_enable_retry_after_a_lost_response_returns_fresh_recovery_codes(client, redis):
    reg = await _register(client, "duplicate-enable@example.com")
    headers = _auth(reg["access_token"])
    setup = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()
    body = {"code": _code(setup["secret"]), "current_password": PASSWORD}
    first = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert first.status_code == 200
    # The first enable ended every session, so a retry on the pair whose answer was
    # lost is refused and changes nothing; the reissue runs on the fresh pair.
    lost = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert lost.status_code == 401, lost.text
    headers = _auth(first.json()["session"]["access_token"])
    await forget_used_codes()
    second = await client.post("/auth/2fa/enable", headers=headers, json=body)
    assert second.status_code == 200
    assert second.json()["recovery_codes"] != first.json()["recovery_codes"]
    assert second.json()["recovery_generation"] != first.json()["recovery_generation"]
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert json.loads(user.totp_recovery) == [
            totp.hash_recovery_code(c) for c in second.json()["recovery_codes"]
        ]
        assert str(user.totp_recovery_generation) == second.json()["recovery_generation"]
        assert user.totp_recovery_acknowledged_at is None


async def test_passkey_complete_refuses_recovery_code_consumed_elsewhere(
    client, redis, monkeypatch, caplog
):
    email = "passkey-reused-recovery@example.com"
    reg = await _register(client, email)
    await _factor(email, "totp")
    code = totp.generate_recovery_codes()[0]
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = json.dumps([totp.hash_recovery_code(code)])
        await session.commit()
    headers = _auth(reg["access_token"])
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "totp_code": code,
            },
        )
    ).status_code == 200
    # A different sign-in consumes the code after the ceremony began.
    challenge = (
        await client.post(
            "/auth/login",
            json={
                "email": email,
                "password": PASSWORD,
            },
        )
    ).json()["challenge"]
    assert (
        await client.post(
            "/auth/2fa/verify",
            json={
                "challenge": challenge,
                "code": code,
            },
        )
    ).status_code == 200
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"test",
                credential_public_key=b"key",
                sign_count=0,
            )
        ),
    )
    response = await client.post(
        "/auth/passkeys/register/complete",
        headers=headers,
        json={"credential": {}, "name": "Test key"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == (
        "That recovery code has already been used. Try another code."
    )
    assert not any(r.name == "app.services.passkeys" for r in caplog.records)
    async with db.SessionLocal() as session:
        assert list((await session.execute(select(WebauthnCredential))).scalars()) == []


async def _login_challenge(client, email):
    response = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200
    return response.json()["challenge"]


async def test_twofa_challenge_has_five_failures_across_ips(
    client, redis, monkeypatch, memory_auth_policy
):
    from app.config import get_settings
    from app.services import ratelimit
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    email = "challenge-limit@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    challenge = await _login_challenge(client, email)
    wrong = next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}"))
    policy = limiter_registry(get_settings())["auth.factor.network"]
    assert (policy.ceiling, policy.window_seconds) == (60, 60)
    for attempt in range(5):
        address = f"203.0.113.{attempt + 1}"
        assert (
            await client.post(
                "/auth/2fa/verify",
                headers={"X-Forwarded-For": address},
                json={
                    "challenge": challenge,
                    "code": wrong,
                },
            )
        ).status_code == 400
        opaque = ratelimit.network_bucket(ratelimit.ClientIdentity(address, "caddy", True))
        assert opaque is not None
        assert memory_auth_policy.counters[f"auth:v1:network:factor:{opaque}"] == (1, 60_000)
    # Let the account delay expire: the exhausted challenge must still refuse a
    # correct code from another verified network.
    memory_auth_policy.advance(2)
    response = await client.post(
        "/auth/2fa/verify",
        headers={"X-Forwarded-For": "203.0.113.6"},
        json={"challenge": challenge, "code": _code(secret)},
    )
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0


async def test_twofa_user_progresses_across_challenges(client, redis, memory_auth_policy):
    email = "user-challenge-limit@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user_id = str(user.id)
    wrong = next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}"))
    for attempt in range(1, 21):
        challenge = create_token(user_id, "twofa", token_version=0)
        response = await client.post(
            "/auth/2fa/verify", json={"challenge": challenge, "code": wrong}
        )
        assert response.status_code == 400, response.text
        if attempt >= 5:
            denied = await client.post(
                "/auth/2fa/verify",
                json={
                    "challenge": create_token(user_id, "twofa", token_version=0),
                    "code": _code(secret),
                },
            )
            assert denied.status_code == 429
            delay = 30 if attempt >= 20 else 10 if attempt >= 10 else 2
            assert int(denied.headers["Retry-After"]) == delay
            memory_auth_policy.advance(delay)
    response = await client.post(
        "/auth/2fa/verify",
        json={"challenge": create_token(user_id, "twofa", token_version=0), "code": _code(secret)},
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("factor", ["totp", "recovery"])
async def test_twofa_challenge_without_redis_uses_explicit_test_policy(client, factor):
    from app.deps import get_redis_degraded

    email = "no-redis-challenge@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    recovery = totp.generate_recovery_codes(1)[0]
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = json.dumps([totp.hash_recovery_code(recovery)])
        await session.commit()
    app.dependency_overrides[get_redis] = lambda: None
    app.dependency_overrides[get_redis_degraded] = lambda: False
    challenge = await _login_challenge(client, email)
    body = {"challenge": challenge, "code": _code(secret) if factor == "totp" else recovery}
    response = await client.post("/auth/2fa/verify", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]
    reused = await client.post("/auth/2fa/verify", json=body)
    assert reused.status_code == 429, reused.text


@pytest.mark.parametrize("change", ["password", "secret", "disable", "revoke"])
async def test_twofa_rechecks_credentials_after_lock(client, monkeypatch, change):
    email = "factor-credential-change@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    challenge = await _login_challenge(client, email)
    lock = auth_api.lock_credential_user

    async def change_before_lock(session, target, **kwargs):
        async with db.SessionLocal() as mutation:
            user = await mutation.get(User, target)
            if change == "password":
                user.password_hash = "changed-password-hash"
            elif change == "secret":
                user.totp_secret = await auth_api._enc_totp(totp.generate_secret(), target)
            elif change == "disable":
                user.totp_enabled = False
            else:
                user.token_version += 1
            await mutation.commit()
        return await lock(session, target, **kwargs)

    monkeypatch.setattr(auth_api, "lock_credential_user", change_before_lock)
    refused = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)}
    )
    assert refused.status_code == (401 if change == "revoke" else 400), refused.text
    assert "access_token" not in refused.json()


async def test_successful_twofa_challenge_is_single_use(client, redis):
    email = "single-use-challenge@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    challenge = await _login_challenge(client, email)
    body = {"challenge": challenge, "code": _code(secret)}
    assert (await client.post("/auth/2fa/verify", json=body)).status_code == 200
    reused = await client.post("/auth/2fa/verify", json=body)
    assert reused.status_code == 429 and int(reused.headers["Retry-After"]) > 0
    assert not any("2fa-failure" in k for k in redis.values)
    # Two sign-ins in the same second must issue independent challenges.
    second = await _login_challenge(client, email)
    assert second != challenge
    await forget_used_codes()
    assert (
        await client.post("/auth/2fa/verify", json={"challenge": second, "code": _code(secret)})
    ).status_code == 200


async def test_passkey_factor_guesses_are_failures_and_success_keeps_the_count(client, redis):
    email = "passkey-factor-limit@example.com"
    reg = await _register(client, email)
    secret, _ = await _factor(email, "totp")
    headers = _auth(reg["access_token"])
    wrong = next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}"))
    for _ in range(4):
        assert (
            await client.post(
                "/auth/passkeys/register/begin",
                headers=headers,
                json={
                    "current_password": PASSWORD,
                    "totp_code": wrong,
                },
            )
        ).status_code == 400
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "totp_code": _code(secret),
            },
        )
    ).status_code == 200
    # Continue after the independent five-check window without clearing failure counters.
    redis.values = {k: v for k, v in redis.values.items() if "rl:2fa:user:" not in k}
    assert (
        await client.post(
            "/auth/2fa/disable",
            headers=headers,
            json={"current_password": PASSWORD, "code": wrong},
        )
    ).status_code == 400
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "totp_code": _code(secret),
            },
        )
    ).status_code == 429


async def test_exhausted_reauth_limit_precedes_password_verification(
    client, redis, monkeypatch, memory_auth_policy
):
    from unittest.mock import AsyncMock

    reg = await _register(client, "early-throttle@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        from app.services.ratelimit import auth_account_key

        memory_auth_policy.failures[auth_account_key(user.email)] = {
            "count": 5,
            "ready": 2000,
            "expires": 900000,
        }
    verify = AsyncMock()
    monkeypatch.setattr(auth_api, "verify_password_async", verify)
    assert (
        await client.post(
            "/auth/change-password",
            headers=_auth(reg["access_token"]),
            json={
                "current_password": PASSWORD,
                "new_password": NEW_PASSWORD,
            },
        )
    ).status_code == 429
    verify.assert_not_called()


async def test_unknown_twofa_challenge_refuses_without_session_rejection(client, redis):
    response = await client.post(
        "/auth/2fa/verify",
        json={
            "challenge": create_token(str(uuid.uuid4()), "twofa", token_version=0),
            "code": "123456",
        },
    )
    assert response.status_code == 400 and response.json()["detail"] == "invalid challenge"


async def test_existing_twofa_ip_limit_stays_in_place(client, redis, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    for _ in range(60):
        assert (
            await client.post("/auth/2fa/verify", json={"challenge": "invalid", "code": "123456"})
        ).status_code == 400
    assert (
        await client.post("/auth/2fa/verify", json={"challenge": "invalid", "code": "123456"})
    ).status_code == 429


@pytest.mark.pg
@pytest.mark.parametrize("endpoint", ["setup", "enable"])
async def test_concurrent_enrollment_waits_for_the_user_lock(pg_client, monkeypatch, endpoint):
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy import text

    from app.schemas import TwoFAEnableRequest
    from tests.pg_races import PgRaceHarness

    redis = MemoryRedis()
    email = f"enrollment-lock-{uuid.uuid4().hex}@example.com"
    reg = await _register(pg_client, email)
    setup = (
        await pg_client.post(
            "/auth/2fa/setup",
            headers=_auth(reg["access_token"]),
            json={"current_password": PASSWORD},
        )
    ).json()
    secret = totp.generate_secret()
    while totp.verify(secret, _code(setup["secret"])):
        secret = totp.generate_secret()
    async with db.SessionLocal() as stale_session, db.SessionLocal() as writer:
        waiter_pid = await stale_session.scalar(text("SELECT pg_backend_pid()"))
        holder_pid = await writer.scalar(text("SELECT pg_backend_pid()"))
        assert waiter_pid != holder_pid
        race = PgRaceHarness(stale_session.bind)
        stale = (await stale_session.execute(select(User).where(User.email == email))).scalar_one()
        user = (
            await writer.execute(select(User).where(User.id == stale.id).with_for_update())
        ).scalar_one()
        user.totp_enabled = endpoint == "setup"
        user.totp_secret = await auth_api._enc_totp(secret, user.id)
        await writer.flush()
        waiting = asyncio.Event()
        execute = stale_session.execute

        async def signal_lock(statement, *args, **kwargs):
            waiting.set()
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(stale_session, "execute", signal_lock)
        if endpoint == "setup":
            call = auth_api.twofa_setup(
                request=Request({"type": "http", "headers": [], "client": None}),
                current=CurrentUser(stale, Principal.user(str(stale.id))),
                session=stale_session,
                redis=redis,
            )
        else:
            call = auth_api.twofa_enable(
                TwoFAEnableRequest(code=_code(setup["secret"]), current_password=PASSWORD),
                request=Request({"type": "http", "headers": [], "client": None}),
                response=Response(),
                current=CurrentUser(stale, Principal.user(str(stale.id))),
                session=stale_session,
                redis=redis,
                redis_degraded=False,
            )
        task = asyncio.create_task(call)
        try:
            await asyncio.wait_for(waiting.wait(), timeout=5)
            await race.assert_blocked(waiter_pid, holder_pid)
            assert not task.done(), "enrolment must block behind the concurrent user's row lock"
            await writer.commit()
            with pytest.raises(HTTPException) as refused:
                await asyncio.wait_for(task, timeout=5)
            assert refused.value.status_code == (400 if endpoint == "setup" else 409)
            assert refused.value.detail == (
                "two-factor auth is already enabled"
                if endpoint == "setup"
                else "Your sign-in settings changed. Please try again."
            )
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


async def test_passkey_storage_failure_does_not_consume_the_recovery_code(
    client, redis, monkeypatch, caplog
):
    email = "passkey-storage-failure@example.com"
    reg = await _register(client, email)
    await _factor(email, "totp")
    code = totp.generate_recovery_codes()[0]
    code_hash = totp.hash_recovery_code(code)
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = json.dumps([code_hash])
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    headers = _auth(reg["access_token"])
    assert (
        await client.post(
            "/auth/passkeys/register/begin",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "totp_code": code,
            },
        )
    ).status_code == 200
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"test",
                credential_public_key=b"key",
                sign_count=0,
            )
        ),
    )
    response = await client.post(
        "/auth/passkeys/register/complete", headers=headers, json={"credential": {}}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "This passkey is already registered."
    assert not any(r.name == "app.services.passkeys" for r in caplog.records)
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert json.loads(user.totp_recovery) == [code_hash]
        assert len(list((await session.execute(select(WebauthnCredential))).scalars())) == 1


@pytest.mark.pg
async def test_concurrent_change_password_guesses_are_serialized(pg_client, monkeypatch):
    """Admission caps pending guesses; KDF preparation must not hold the user lock."""
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy import text

    from app.schemas import ChangePasswordRequest
    from tests.pg_races import PgRaceHarness

    redis = MemoryRedis()
    email = f"password-lock-{uuid.uuid4().hex}@example.com"
    await _register(pg_client, email)
    ready = asyncio.Queue()
    start = asyncio.Event()
    release_verifier = asyncio.Event()
    verifying = asyncio.Queue()
    refused = asyncio.Queue()
    participant_pids = {}
    verified = 0

    async def wrong_password(*args, **kwargs):
        nonlocal verified
        verified += 1
        verifying.put_nowait(participant_pids[asyncio.current_task()])
        await release_verifier.wait()
        return False

    monkeypatch.setattr(auth_api, "verify_password_async", wrong_password)

    async def attempt():
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            participant_pids[asyncio.current_task()] = pid
            ready.put_nowait((pid, session.bind))
            await start.wait()
            try:
                await auth_api.change_password(
                    ChangePasswordRequest(current_password="wrong", new_password=NEW_PASSWORD),
                    request=Request({"type": "http", "headers": [], "client": None}),
                    response=Response(),
                    current=CurrentUser(user, Principal.user(str(user.id))),
                    session=session,
                    redis=redis,
                )
            except HTTPException as refusal:
                status_code = refusal.status_code
            else:
                pytest.fail("A wrong password was accepted")
        # Publish completion only once the participant's session has closed.
        # Async rollback/connection release can still yield after a 429 is raised.
        refused.put_nowait(status_code)
        return status_code

    tasks = [asyncio.create_task(attempt()) for _ in range(8)]
    try:
        participants = [await asyncio.wait_for(ready.get(), timeout=5) for _ in tasks]
        pids = {pid for pid, _ in participants}
        assert len(pids) == len(tasks)
        race = PgRaceHarness(participants[0][1])
        start.set()
        admitted = {await asyncio.wait_for(verifying.get(), timeout=5) for _ in range(5)}
        assert len(admitted) == 5 and admitted <= pids
        assert [await asyncio.wait_for(refused.get(), timeout=5) for _ in range(3)] == [429] * 3
        assert verified == 5
        assert sum(not task.done() for task in tasks) == 5
        async with race.observer() as observer:
            # Prove on PostgreSQL that the five parked verifiers leave the target
            # row writable. The merged contract moved verification before locking.
            user = await observer.scalar(
                select(User).where(User.email == email).with_for_update(nowait=True)
            )
            assert user is not None
            await observer.rollback()
        release_verifier.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)
        assert results.count(400) == 5
        assert results.count(429) == 3
        assert verified == 5
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("separate_issuer", [False, True])
async def test_reencoded_twofa_challenge_is_still_single_use(client, redis, separate_issuer):
    email = "reencoded-challenge@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    challenge = await _login_challenge(client, email)
    if separate_issuer:
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            challenge = create_token(str(user.id), "twofa", token_version=user.token_version)
    assert (
        await client.post(
            "/auth/2fa/verify",
            json={
                "challenge": challenge,
                "code": _code(secret),
            },
        )
    ).status_code == 200
    for padding in ("", "="):
        assert decode_token(challenge + padding, expected_type="twofa") == decode_token(
            challenge, expected_type="twofa"
        )
        response = await client.post(
            "/auth/2fa/verify",
            json={
                "challenge": challenge + padding,
                "code": _code(secret),
            },
        )
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0


@pytest.mark.parametrize("separate_issuer", [False, True])
async def test_reencoded_twofa_challenge_shares_its_failure_budget(client, redis, separate_issuer):
    email = "reencoded-budget@example.com"
    await _register(client, email)
    secret, _ = await _factor(email, "totp")
    challenge = await _login_challenge(client, email)
    if separate_issuer:
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            challenge = create_token(str(user.id), "twofa", token_version=user.token_version)
    wrong = next(f"{n:06}" for n in range(10) if not totp.verify(secret, f"{n:06}"))
    for padding in ("", "=", "", "=", "="):
        assert decode_token(challenge + padding, expected_type="twofa") == decode_token(
            challenge, expected_type="twofa"
        )
        response = await client.post(
            "/auth/2fa/verify",
            json={
                "challenge": challenge + padding,
                "code": wrong,
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "invalid code"
    for padding in ("", "="):
        assert decode_token(challenge + padding, expected_type="twofa") == decode_token(
            challenge, expected_type="twofa"
        )
        response = await client.post(
            "/auth/2fa/verify",
            json={
                "challenge": challenge + padding,
                "code": _code(secret),
            },
        )
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0


@pytest.mark.parametrize("operation", ["begin", "delete"])
async def test_passkey_missing_factor_does_not_charge_a_failure(
    client, redis, monkeypatch, operation
):
    email = f"missing-factor-{operation}@example.com"
    reg = await _register(client, email)
    secret, _ = await _factor(email, "totp")
    headers = _auth(reg["access_token"])
    if operation == "delete":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            credential = WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"test", sign_count=0
            )
            session.add(credential)
            await session.flush()
            path = f"/auth/passkeys/{credential.id}"
            await session.commit()
        method = "DELETE"
    else:
        path = "/auth/passkeys/register/begin"
        method = "POST"
    verify = AsyncMock(wraps=auth_api.verify_password_async)
    monkeypatch.setattr(auth_api, "verify_password_async", verify)
    for _ in range(5):
        response = await client.request(
            method, path, headers=headers, json={"current_password": PASSWORD}
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "two-factor code is required"
    assert verify.await_count == 0
    assert not any("reauth-failure" in key for key in redis.values)
    assert not any("2fa-failure" in key or "rl:2fa:user:" in key for key in redis.values)
    verify.reset_mock()
    capped = await client.request(
        method, path, headers=headers, json={"current_password": PASSWORD}
    )
    assert capped.status_code == 400, capped.text
    verify.assert_not_called()
    assert not any("reauth-failure" in key for key in redis.values)
    assert not any("2fa-failure" in key or "rl:2fa:user:" in key for key in redis.values)
    # Reset only the independent call cap; missing input spent no failure or factor budget.
    redis.values = {k: v for k, v in redis.values.items() if "signin-method:user:" not in k}
    valid = await client.request(
        method,
        path,
        headers=headers,
        json={"current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert valid.status_code == (204 if operation == "delete" else 200), valid.text
    verify.assert_awaited_once()


@pytest.mark.parametrize("method", ["set", "get", "eval"])
@pytest.mark.parametrize("failure", ["stall", "error"])
async def test_passkey_registration_redis_failure_is_bounded_and_plain(
    client,
    redis,
    monkeypatch,
    method,
    failure,
):
    import asyncio

    reg = await _register(client, "passkey-redis@example.com")
    headers = _auth(reg["access_token"])
    if method != "set":
        assert (
            await client.post(
                "/auth/passkeys/register/begin",
                headers=headers,
                json={"current_password": PASSWORD},
            )
        ).status_code == 200
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"redis-test",
                credential_public_key=b"key",
                sign_count=0,
            )
        ),
    )

    # Bound the injected outage, after the healthy setup ceremony has completed.
    monkeypatch.setattr("app.services.ratelimit._REDIS_TIMEOUT_S", 0.01)

    async def unavailable(*args, **kwargs):
        if failure == "stall":
            await asyncio.Event().wait()
        raise ConnectionError("raw Redis failure")

    monkeypatch.setattr(redis, method, unavailable)
    endpoint = "begin" if method == "set" else "complete"
    body = {"current_password": PASSWORD} if method == "set" else {"credential": {}}
    response = await asyncio.wait_for(
        client.post(
            f"/auth/passkeys/register/{endpoint}",
            headers=headers,
            json=body,
        ),
        timeout=1,
    )
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"]["code"] == "security_store_unavailable"
    async with db.SessionLocal() as session:
        assert not list((await session.execute(select(WebauthnCredential))).scalars())


@pytest.mark.parametrize("failure", ["legacy", "malformed", "verifier", "lock"])
async def test_passkey_complete_never_exposes_internal_errors(
    client, redis, monkeypatch, caplog, failure
):
    from sqlalchemy.exc import SQLAlchemyError

    reg = await _register(client, "passkey-plain-errors@example.com")
    headers = _auth(reg["access_token"])
    assert (
        await client.post(
            "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
        )
    ).status_code == 200
    key = next(key for key in redis.values if key.startswith("pk:reg:"))
    if failure == "legacy":
        redis.values[key] = "old-base64-challenge"
    elif failure == "malformed":
        redis.values[key] = "{}"
    elif failure == "verifier":
        monkeypatch.setattr(
            passkeys,
            "verify_registration_response",
            Mock(side_effect=ValueError("raw verifier details")),
        )
    else:
        monkeypatch.setattr(
            passkeys, "select", Mock(side_effect=SQLAlchemyError("raw lock timeout"))
        )
    response = await client.post(
        "/auth/passkeys/register/complete", headers=headers, json={"credential": {}}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == (
        "That passkey setup has expired. Start again."
        if failure in {"legacy", "malformed"}
        else "Could not add the passkey. Try again."
    )
    if failure in {"legacy", "malformed"}:
        assert not any(r.name == "app.services.passkeys" for r in caplog.records)


@pytest.mark.parametrize("detail", [None, "invalid challenge"])
async def test_locked_user_missing_detail_is_chosen_by_the_caller(client, detail):
    from fastapi import HTTPException

    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as refusal:
            kwargs = {} if detail is None else {"missing_detail": detail}
            await auth_api.lock_credential_user(session, uuid.uuid4(), **kwargs)
    assert refusal.value.status_code == 401
    assert refusal.value.detail == (detail or "account is no longer available")


@pytest.mark.pg
@pytest.mark.parametrize("path", ["reauth", "passkey"])
async def test_user_lock_allows_foreign_key_inserts(pg_client, monkeypatch, path):
    import asyncio
    from datetime import UTC, datetime

    email = f"foreign-key-lock-{uuid.uuid4().hex}@example.com"
    await _register(pg_client, email)
    redis = MemoryRedis()
    async with db.SessionLocal() as locked, db.SessionLocal() as writer:
        user = (await locked.execute(select(User).where(User.email == email))).scalar_one()
        if path == "reauth":
            await auth_api.lock_credential_user(locked, user.id)
        else:
            await passkeys.begin_registration(locked, redis, user)
            monkeypatch.setattr(
                passkeys,
                "verify_registration_response",
                Mock(
                    return_value=SimpleNamespace(
                        credential_id=uuid.uuid4().bytes,
                        credential_public_key=b"key",
                        sign_count=0,
                    )
                ),
            )
            await passkeys.complete_registration(locked, redis, user, "{}", "Passkey")
        writer.add(
            UserDevice(
                user_id=user.id, client_device_id=uuid.uuid4().hex, last_seen_at=datetime.now(UTC)
            )
        )
        await asyncio.wait_for(writer.flush(), timeout=2)
        await writer.rollback()
