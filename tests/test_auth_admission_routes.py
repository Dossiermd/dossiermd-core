"""Admission must finish before verifier, device, credential and token side effects."""

import asyncio
import json
import secrets
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as db
from app.api import auth
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security.tokens import create_token
from app.services import passkeys
from app.services import ratelimit as limits
from app.services.ratelimit import _admit_global as real_admit_global
from scripts.limiter_policy import limiter_registry
from tests.test_auth_admission_policy import OWNED_OPERATIONS
from tests.test_devices import DEV_A, PASSWORD, _register

pytestmark = pytest.mark.asyncio


def _password_work_spies(monkeypatch):
    spies = []
    for name, mock_type in (
        ("run_kdf", AsyncMock),
        ("verify_password", Mock),
        ("hash_password", Mock),
        ("verify_password_async", AsyncMock),
        ("hash_password_async", AsyncMock),
    ):
        spy = mock_type(side_effect=AssertionError(f"{name} ran before admission"))
        monkeypatch.setattr(auth, name, spy)
        spies.append(spy)
    from app.security import passwords, recovery
    from app.services import cost_admission

    for module in (passwords, recovery, cost_admission):
        spy = AsyncMock(side_effect=AssertionError("actual KDF runner ran before admission"))
        monkeypatch.setattr(module, "run_kdf", spy)
        spies.append(spy)
    return spies


def _cost_work_spies(monkeypatch):
    from app.services import cost_admission, moveout

    spies = [AsyncMock(), Mock(), Mock(), AsyncMock()]
    monkeypatch.setattr(cost_admission, "_thread_work", spies[0])
    monkeypatch.setattr(passkeys, "verify_authentication_response", spies[1])
    monkeypatch.setattr(passkeys, "verify_registration_response", spies[2])
    monkeypatch.setattr(moveout, "build_portable_archive", spies[3])
    return spies


@pytest.fixture
def password_work_spies(monkeypatch):
    return _password_work_spies(monkeypatch)


async def test_login_network_refusal_never_checks_a_password(
    client, monkeypatch, password_work_spies
):
    admitted = AsyncMock(return_value=limits.AuthDecision(None, 2, "security_check"))
    monkeypatch.setattr(auth, "auth_admit", admitted)
    response = await client.post(
        "/auth/login", json={"email": "unknown@example.com", "password": "fictional password"}
    )
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"
    assert response.json()["detail"]["retry_after_seconds"] == 2
    for spy in password_work_spies:
        spy.assert_not_called()


@pytest.mark.parametrize(
    "endpoint,body,purpose",
    [
        ("/auth/login", {"email": "unknown@example.com", "password": "wrong"}, "login"),
        ("/auth/2fa/verify", {"challenge": "invalid", "code": "000000"}, "factor"),
        ("/auth/refresh", {"refresh_token": "invalid"}, "refresh"),
        ("/auth/passkeys/login/begin", {}, "passkey_begin"),
        (
            "/auth/passkeys/login/complete",
            {"handle": "invalid", "credential": {}},
            "passkey_complete",
        ),
    ],
)
async def test_each_network_boundary_precedes_work(
    client, memory_auth_policy, password_work_spies, endpoint, body, purpose
):
    identity = limits.ClientIdentity("127.0.0.1", "direct", True)
    key = f"auth:v1:network:{purpose}:{limits.network_bucket(identity)}"
    memory_auth_policy.counters[key] = (limits.AUTH_POLICIES[purpose].network[0], 60000)
    # The real request derives the same direct identity from its transport peer.
    from unittest.mock import patch

    from app.config import get_settings

    with patch.object(get_settings(), "client_ip_mode", "direct"):
        response = await client.post(endpoint, json=body)
    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0
    assert memory_auth_policy.global_calls == 0
    for spy in password_work_spies:
        spy.assert_not_called()


@pytest.mark.parametrize(
    "endpoint,body",
    [
        ("/auth/login", {"email": "unknown@example.com", "password": "wrong"}),
        ("/auth/refresh", {"refresh_token": "invalid"}),
    ],
)
async def test_global_refusal_never_reaches_database(
    client, monkeypatch, password_work_spies, endpoint, body
):
    from sqlalchemy.ext.asyncio import AsyncSession

    monkeypatch.setattr(
        limits, "_admit_global", AsyncMock(side_effect=limits.security_store_unavailable())
    )
    monkeypatch.setattr(
        AsyncSession,
        "execute",
        AsyncMock(side_effect=AssertionError("lookup before global admission")),
    )
    response = await client.post(endpoint, json=body)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    for spy in password_work_spies:
        spy.assert_not_called()


@pytest.mark.parametrize("finish", [False, "outage"])
async def test_login_finish_loss_publishes_no_session_or_factor(client, monkeypatch, finish):
    await _register(client, "finish@example.com")
    for totp in (False, True):
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            user.totp_enabled = totp
            await session.commit()
        monkeypatch.setattr(
            auth,
            "auth_finish",
            AsyncMock(
                return_value=False,
                side_effect=limits.security_store_unavailable() if finish == "outage" else None,
            ),
        )
        monkeypatch.setattr(
            auth,
            "_signin_result",
            AsyncMock(side_effect=AssertionError("session/challenge before finish")),
        )
        response = await client.post(
            "/auth/login", json={"email": "finish@example.com", "password": PASSWORD}
        )
        assert response.status_code == 503, response.text
        assert "access_token" not in response.json()
        assert "challenge" not in response.json()


@pytest.mark.parametrize("failure", ["deny", "outage", "finish"])
async def test_refresh_refusal_never_touches_device_or_issues_tokens(client, monkeypatch, failure):
    reg = await _register(client, "refresh-admit@example.com", device=DEV_A)
    token = reg["refresh_token"]
    from app.models.device import UserDevice
    from app.security.tokens import decode_token

    device_id = uuid.UUID(decode_token(token, expected_type="refresh")["did"])
    fields = ("created_at", "last_seen_at", "last_ip", "ip_source", "os_name", "browser_name")
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        before = tuple(getattr(device, field) for field in fields)
    touch = AsyncMock(side_effect=AssertionError("device touched before admission"))
    issue = Mock(side_effect=AssertionError("tokens issued before admission"))
    monkeypatch.setattr(auth.security_alerts, "touch_device_on_refresh", touch)
    monkeypatch.setattr(auth, "_issue_tokens", issue)
    if failure == "finish":
        monkeypatch.setattr(
            auth, "auth_finish", AsyncMock(side_effect=limits.security_store_unavailable())
        )
    else:
        monkeypatch.setattr(
            auth,
            "auth_account_admit",
            AsyncMock(
                return_value=limits.AuthDecision(None, 10, "retry"),
                side_effect=limits.security_store_unavailable() if failure == "outage" else None,
            ),
        )
    response = await client.post("/auth/refresh", json={"refresh_token": token})
    assert response.status_code == (429 if failure == "deny" else 503), response.text
    assert int(response.headers["Retry-After"]) > 0
    touch.assert_not_awaited()
    issue.assert_not_called()
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        assert tuple(getattr(device, field) for field in fields) == before


async def test_forged_factor_and_refresh_allocate_no_identity_keys(client, memory_auth_policy):
    before = dict(memory_auth_policy.counters)
    for endpoint, body in [
        ("/auth/2fa/verify", {"challenge": "invalid", "code": "000000"}),
        ("/auth/refresh", {"refresh_token": "invalid"}),
        (
            "/auth/2fa/verify",
            {
                "challenge": create_token(str(uuid.uuid4()), "twofa", token_version=0),
                "code": "000000",
            },
        ),
        (
            "/auth/refresh",
            {"refresh_token": create_token(str(uuid.uuid4()), "refresh", token_version=0)},
        ),
    ]:
        response = await client.post(endpoint, json=body)
        assert response.status_code in (400, 401)
    assert memory_auth_policy.failures == {}
    assert memory_auth_policy.ceremonies == {}
    assert not any(
        ":user:" in k or ":session:" in k
        for k in memory_auth_policy.counters.keys() - before.keys()
    )


@pytest.mark.parametrize("device", [DEV_A, None])
async def test_refresh_session_budget_preserves_the_submitted_token(
    client, device, memory_auth_policy
):
    reg = await _register(client, "refresh-session@example.com", device=device)
    token = reg["refresh_token"]
    for _ in range(10):
        response = await client.post("/auth/refresh", json={"refresh_token": token})
        assert response.status_code == 200, response.text
    denied = await client.post("/auth/refresh", json={"refresh_token": token})
    assert denied.status_code == 429
    assert denied.headers["Retry-After"] == "60"
    memory_auth_policy.advance(61)
    assert (await client.post("/auth/refresh", json={"refresh_token": token})).status_code == 200


async def test_refresh_user_budget_bounds_variations_of_valid_legacy_tokens(client):
    await _register(client, "refresh-user@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        subject = str(user.id)
    for index in range(61):
        token = create_token(subject, "refresh", token_version=0, nonce=index)
        response = await client.post("/auth/refresh", json={"refresh_token": token})
        assert response.status_code == (200 if index < 60 else 429), response.text


async def test_factor_finish_outage_never_consumes_a_recovery_code(client, monkeypatch):
    from app.security import totp
    from tests.test_auth_step_up import _factor

    email = "factor-finish@example.com"
    await _register(client, email)
    await _factor(email, "totp")
    code = totp.generate_recovery_codes(1)[0]
    before = json.dumps([totp.hash_recovery_code(code)])
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = before
        await session.commit()
    challenge = (
        await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    ).json()["challenge"]
    monkeypatch.setattr(
        auth, "auth_finish", AsyncMock(side_effect=limits.security_store_unavailable())
    )
    response = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": code})
    assert response.status_code == 503
    assert "access_token" not in response.json()
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert user.totp_recovery == before


async def test_passkey_begin_never_reads_accounts(client, memory_auth_policy):
    session = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("email lookup")))
    identity = limits.ClientIdentity("2001:db8:1234::4", "direct", True)
    for email in (None, "known@example.com", "unknown@example.com"):
        _, options = await passkeys.begin_authentication(session, None, email, identity=identity)
        assert not options.get("allowCredentials")
    session.execute.assert_not_awaited()


async def test_passkey_begin_capacity_and_expiry(client, memory_auth_policy):
    identity = limits.ClientIdentity("2001:db8:1234::4", "direct", True)
    session = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("email lookup")))
    for _ in range(10):
        await passkeys.begin_authentication(session, None, None, identity=identity)
    with pytest.raises(HTTPException) as refused:
        await passkeys.begin_authentication(session, None, None, identity=identity)
    assert refused.value.status_code == 429
    memory_auth_policy.advance(301)
    assert await passkeys.begin_authentication(session, None, None, identity=identity)


async def test_random_passkey_handle_allocates_no_handle_state(client, memory_auth_policy):
    response = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": uuid.uuid4().hex, "credential": {"id": "dGVzdA"}},
    )
    assert response.status_code == 401
    assert memory_auth_policy.passkeys == {}
    assert memory_auth_policy.failures == {}


async def _exercise_route_enforcement(client, monkeypatch, redis=None):
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import _factor
    from tests.test_twofa import _code

    email = f"enforcement-{uuid.uuid4().hex}@example.com"
    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setattr(
        client._transport, "client", (f"2001:db8:{secrets.randbits(16):x}::4", 1234)
    )
    reg = await _register(client, email)
    assert (
        await client.post("/auth/login", json={"email": email, "password": "wrong"})
    ).status_code == 401
    logged = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert logged.status_code == 200, logged.text
    assert (
        await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    ).status_code == 200
    secret, _ = await _factor(email, "totp")
    challenge = (
        await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    ).json()["challenge"]
    assert (
        await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)})
    ).status_code == 200
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    legacy_refresh = create_token(str(user.id), "refresh", token_version=user.token_version)
    legacy = await client.post("/auth/refresh", json={"refresh_token": legacy_refresh})
    assert legacy.status_code == 200, legacy.text
    begin = await client.post("/auth/passkeys/login/begin", json={"email": email})
    assert begin.status_code == 200, begin.text
    handle = begin.json()["handle"]
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    completed = await client.post(
        "/auth/passkeys/login/complete", json={"handle": handle, "credential": {"id": "dGVzdA"}}
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["totp_required"] is True
    oversized = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": uuid.uuid4().hex, "credential": {"id": "x" * 65537}},
    )
    assert oversized.status_code == 413
    if redis is not None:
        identity = limits.ClientIdentity(client._transport.client[0], "direct", True)
        for purpose, path, body in (
            ("login", "/auth/login", {"email": email, "password": PASSWORD}),
            ("factor", "/auth/2fa/verify", {"challenge": challenge, "code": _code(secret)}),
            ("refresh", "/auth/refresh", {"refresh_token": reg["refresh_token"]}),
            ("passkey_begin", "/auth/passkeys/login/begin", {}),
            (
                "passkey_complete",
                "/auth/passkeys/login/complete",
                {"handle": handle, "credential": {"id": "dGVzdA"}},
            ),
        ):
            await redis.set(
                f"auth:v1:network:{purpose}:{limits.network_bucket(identity)}",
                limits.AUTH_POLICIES[purpose].network[0],
                ex=60,
            )
            with monkeypatch.context() as patch:
                spies = _cost_work_spies(patch)
                refused = await client.post(path, json=body)
                assert refused.status_code == 429, refused.text
                for spy in spies:
                    spy.assert_not_called()


async def test_route_enforcement(client, monkeypatch, request):
    from scripts.route_policy import OperationKey
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set(request.node.nodeid)
    try:
        await _exercise_route_enforcement(client, monkeypatch)
    finally:
        regression_node.reset(token)
    expected = {
        "/auth/login": {
            "anonymous.global",
            "auth.login.network",
            "auth.login.account",
            "kdf.process",
        },
        "/auth/2fa/verify": {
            "anonymous.global",
            "auth.factor.network",
            "auth.factor.account",
            "auth.factor.ceremony",
        },
        "/auth/refresh": {
            "anonymous.global",
            "auth.refresh.network",
            "auth.refresh.account",
            "auth.refresh.user",
            "auth.refresh.session",
        },
        "/auth/passkeys/login/begin": {
            "anonymous.global",
            "auth.passkey_begin.network",
            "auth.passkey.live.global",
            "auth.passkey.live.network",
        },
        "/auth/passkeys/login/complete": {
            "anonymous.global",
            "auth.passkey_complete.network",
            "auth.passkey_complete.account",
            "auth.passkey.verifier",
            "decoded-limit",
        },
    }
    assert not evidence.violations
    observations = evidence.observations[request.node.nodeid]
    for path, controls in expected.items():
        # The explicit memory global policy cannot attest execution of the real
        # global primitive. The foundation_redis counterpart supplies that evidence.
        assert {
            ("api", control, OperationKey("POST", path))
            for control in controls - {"anonymous.global"}
        } <= observations


@pytest.mark.foundation_redis
async def test_real_redis_route_enforcement(client, real_auth_redis, monkeypatch):
    await _exercise_route_enforcement(client, monkeypatch, real_auth_redis)


@pytest.mark.security_foundation
async def test_passkey_login_body_limit(client, monkeypatch):
    verify = AsyncMock(side_effect=AssertionError("oversized body reached passkey verification"))
    monkeypatch.setattr(passkeys, "complete_authentication", verify)
    for length in ("65537", None, "1"):

        async def chunks():
            yield b" " * 65536
            yield b"x"

        response = await client.post(
            "/auth/passkeys/login/complete",
            content=chunks(),
            headers={
                "content-type": "application/json",
                **({"content-length": length} if length else {}),
            },
        )
        assert response.status_code == 413, response.text
        assert response.json()["detail"]["code"] == "payload_too_large"
        assert "no-store" in response.headers["cache-control"]
    verify.assert_not_awaited()


async def test_passkey_login_body_limit_records_operation(client, monkeypatch):
    from pathlib import Path

    from scripts.generate_route_policy import load_review
    from scripts.route_policy import OperationKey

    OPERATION_POLICIES, _ = load_review(
        Path(__file__).parent / "snapshots/route-policy-review.json"
    )
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    operation = OperationKey("POST", "/auth/passkeys/login/complete")
    node = "tests/test_auth_admission_routes.py::test_all_auth_received_body_caps"
    bound = next(
        bound
        for bound in OPERATION_POLICIES[operation].payload_bounds
        if bound.requirement == "body-limit"
    )
    assert bound.enforcement.regression_node == node
    assert bound.maximum == 65536
    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set(node)
    try:
        await test_all_auth_received_body_caps(client)
    finally:
        regression_node.reset(token)
    assert not evidence.violations
    assert ("api", "body-limit", operation) in evidence.observations[node]


async def test_passkey_failures_share_the_login_account_ledger(
    client, memory_auth_policy, monkeypatch
):
    await _register(client, "passkey-ledger@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(side_effect=ValueError("secret credential")),
    )
    for _ in range(5):
        response = await client.post(
            "/auth/passkeys/login/complete", json={"handle": handle, "credential": {"id": "dGVzdA"}}
        )
        assert response.status_code == 401, response.text
        assert "secret credential" not in response.text
    key = limits.auth_account_key("passkey-ledger@example.com")
    assert memory_auth_policy.failures[key]["count"] == 5
    response = await client.post(
        "/auth/login", json={"email": "passkey-ledger@example.com", "password": PASSWORD}
    )
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"


async def test_passkey_finish_outage_keeps_counter_and_returns_no_challenge(client, monkeypatch):
    await _register(client, "passkey-finish@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    monkeypatch.setattr(
        limits, "auth_finish", AsyncMock(side_effect=limits.security_store_unavailable())
    )
    response = await client.post(
        "/auth/passkeys/login/complete", json={"handle": handle, "credential": {"id": "dGVzdA"}}
    )
    assert response.status_code == 503
    async with db.SessionLocal() as session:
        cred = (await session.execute(select(WebauthnCredential))).scalar_one()
        assert cred.sign_count == 0
        assert cred.last_used_at is None


def _timed_store(evaluate, spent):
    """Record the time spent inside each store call. The budget bounds store time, not the
    request: a loaded runner spent 3.3 s in SQLite and CPU around a 0.4 s store budget."""

    async def timed(redis, script, keys, args):
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            return await evaluate(redis, script, keys, args)
        finally:
            spent.append(loop.time() - started)

    return timed


@pytest.mark.timing
@pytest.mark.parametrize("stage", ["admission", "disconnect", "complete", "failed"])
@pytest.mark.parametrize("cleanup_stall", ["release", "finish"])
async def test_passkey_stalled_cleanup_keeps_the_phase_deadline(
    client, memory_auth_policy, monkeypatch, stage, cleanup_stall
):
    await _register(client, "passkey-deadline@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(
            return_value=SimpleNamespace(new_sign_count=1),
            side_effect=ValueError("invalid assertion") if stage == "failed" else None,
        ),
    )
    # A 400 ms phase so load cannot blur one deadline (0.4 s) with a fresh second one
    # for cleanup (0.8 s); 80 ms left 40 ms of slack and overran on a loaded runner.
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.4)
    evaluate = limits._auth_eval

    async def stalled(redis, script, keys, args):
        data = json.loads(args[0]) if script != limits._AUTH_NETWORK else {}
        if (
            stage in ("admission", "disconnect")
            and script == limits._AUTH_RESERVE
            and data["continuation"]
        ):
            # Lose the reply after continuation committed, leaving exact TTL leases.
            memory_auth_policy.evaluate(script, keys, args)
            if stage == "disconnect":
                await asyncio.sleep(0.05)
                raise ConnectionError("lost continuation reply")
            await asyncio.Future()
        if stage in ("complete", "failed") and script == limits._AUTH_FINISH:
            if data["outcome"] != "cancelled":
                await asyncio.Future()
        if script == passkeys._PASSKEY_STATE and data["mode"] == "release":
            if cleanup_stall == "release":
                await asyncio.Future()
            await asyncio.sleep(0.02)
        if script == limits._AUTH_FINISH and data["outcome"] == "cancelled":
            await asyncio.Future()
        return memory_auth_policy.evaluate(script, keys, args)

    spent: list[float] = []
    monkeypatch.setattr(limits, "_auth_eval", _timed_store(stalled, spent))
    response = await client.post(
        "/auth/passkeys/login/complete", json={"handle": handle, "credential": {"id": "dGVzdA"}}
    )
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"]["code"] == "security_store_unavailable"
    assert sum(spent) < 0.6, f"400 ms phase budget overran: {sum(spent):.3f}s in the store"
    async with db.SessionLocal() as session:
        cred = (await session.execute(select(WebauthnCredential))).scalar_one()
        assert cred.sign_count == 0
        assert cred.last_used_at is None

    # Outage cleanup may rely on TTL, but it cannot strand the handle past 30 s.
    monkeypatch.setattr(limits, "_auth_eval", evaluate)
    memory_auth_policy.advance(31)
    claimed, _, _ = await passkeys._authentication_state(
        None, handle, mode="claim", reservation_id=uuid.uuid4().hex
    )
    assert claimed


@pytest.mark.timing
@pytest.mark.parametrize("flow", ["password", "totp", "recovery", "refresh", "passkey_begin"])
async def test_signin_admission_stall_is_bounded_and_retryable(
    client, memory_auth_policy, monkeypatch, flow
):
    from tests.test_auth_step_up import _factor

    reg = await _register(client, "admission-deadline@example.com")
    if flow in ("totp", "recovery"):
        await _factor("admission-deadline@example.com", "totp")
        challenge = (
            await client.post(
                "/auth/login",
                json={"email": "admission-deadline@example.com", "password": PASSWORD},
            )
        ).json()["challenge"]
        endpoint, body = (
            "/auth/2fa/verify",
            {
                "challenge": challenge,
                "code": "000000" if flow == "totp" else "recovery-code",
            },
        )
    elif flow == "refresh":
        endpoint, body = "/auth/refresh", {"refresh_token": reg["refresh_token"]}
    elif flow == "passkey_begin":
        endpoint, body = "/auth/passkeys/login/begin", {}
    else:
        endpoint, body = (
            "/auth/login",
            {
                "email": "admission-deadline@example.com",
                "password": PASSWORD,
            },
        )
    # 400 ms, as in the passkey test: 80 ms left 40 ms of slack and overran at 0.123 s on a
    # loaded runner. A stalled admission is still told apart from a fresh second deadline.
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.4)

    async def stalled(redis, script, keys, args):
        if script == limits._AUTH_RESERVE:
            continuation = json.loads(args[0])["continuation"]
            if continuation or flow == "password":
                await asyncio.Future()
        if script == passkeys._PASSKEY_STATE:
            await asyncio.Future()
        return memory_auth_policy.evaluate(script, keys, args)

    spent: list[float] = []
    monkeypatch.setattr(limits, "_auth_eval", _timed_store(stalled, spent))
    response = await client.post(endpoint, json=body)
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"]["code"] == "security_store_unavailable"
    assert sum(spent) < 0.6, f"400 ms admission budget overran: {sum(spent):.3f}s in the store"


@pytest.mark.parametrize("missing", [False, True])
async def test_registration_storage_outage_is_retryable(client, monkeypatch, missing):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis
    from tests.test_devices import _auth

    reg = await _register(client, "register-outage@example.com")
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: None if missing else redis
    monkeypatch.setattr(
        redis, "set", AsyncMock(side_effect=ConnectionError("private Redis detail"))
    )
    response = await client.post(
        "/auth/passkeys/register/begin",
        headers=_auth(reg["access_token"]),
        json={"current_password": PASSWORD},
    )
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "private Redis detail" not in response.text


@pytest.mark.foundation_redis
async def test_real_redis_discoverable_begin_never_reads_accounts(real_auth_redis):
    session = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("email lookup")))
    identity = limits.ClientIdentity(f"2001:db8:{secrets.randbits(16):x}::4", "direct", True)
    for email in (None, "known@example.com", "unknown@example.com"):
        _, options = await passkeys.begin_authentication(
            session, real_auth_redis, email, identity=identity
        )
        assert not options.get("allowCredentials")
    session.execute.assert_not_awaited()


@pytest.mark.foundation_redis
async def test_real_redis_passkey_live_capacity_and_expiry(real_auth_redis):
    import asyncio

    identity = limits.ClientIdentity(f"2001:db8:{secrets.randbits(16):x}::4", "direct", True)
    session = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("email lookup")))
    handles = []
    for _ in range(10):
        handle, _ = await passkeys.begin_authentication(
            session, real_auth_redis, None, identity=identity
        )
        handles.append(handle)
    with pytest.raises(HTTPException) as full:
        await passkeys.begin_authentication(session, real_auth_redis, None, identity=identity)
    assert full.value.status_code == 429
    key = "auth:v1:passkey:" + limits.auth_key("passkey-handle", handles[0])
    await real_auth_redis.pexpire(key, 1)
    # Expire its index score too, using Redis TIME rather than the host clock.
    await real_auth_redis.eval(
        """
local t = redis.call('TIME')
local now = tonumber(t[1])*1000 + math.floor(tonumber(t[2])/1000)
redis.call('ZADD', KEYS[1], now, ARGV[1])
redis.call('ZADD', KEYS[2], now, ARGV[1])
return 1
""",
        2,
        "auth:v1:passkey_live:" + limits.network_bucket(identity),
        "auth:v1:passkey_live:global",
        key,
    )
    await asyncio.sleep(0.02)
    assert await passkeys.begin_authentication(session, real_auth_redis, None, identity=identity)


@pytest.mark.foundation_redis
async def test_real_redis_unavailable_identity_has_global_handle_bound(real_auth_redis):
    import asyncio

    identity = limits.ClientIdentity(None, "unavailable", False)
    session = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("email lookup")))
    for _ in range(120):
        await passkeys.begin_authentication(session, real_auth_redis, None, identity=identity)
    # Let the unrelated one-second global work budget mature; test the live-state cap.
    await asyncio.sleep(1.01)
    with pytest.raises(HTTPException) as full:
        await passkeys.begin_authentication(session, real_auth_redis, None, identity=identity)
    assert full.value.status_code == 429
    # A fresh verified network still waits for the global live-state capacity.
    with pytest.raises(HTTPException) as verified:
        await passkeys.begin_authentication(
            session,
            real_auth_redis,
            None,
            identity=limits.ClientIdentity(f"2001:db8:{secrets.randbits(16):x}::4", "direct", True),
        )
    assert verified.value.status_code == 429
    assert 2 <= int(verified.value.headers["Retry-After"]) <= 300


async def test_unknown_handle_creates_no_handle_state(memory_auth_policy):
    handle = uuid.uuid4().hex
    with pytest.raises(passkeys.AuthenticationError):
        await passkeys.complete_authentication(
            SimpleNamespace(),
            None,
            handle,
            '{"id":"dW5rbm93bg"}',  # canonical unpadded base64url for b"unknown"
            identity=limits.ClientIdentity(None, "unavailable", False),
        )
    assert not memory_auth_policy.passkeys

    with pytest.raises(HTTPException) as malformed:
        await passkeys.complete_authentication(
            SimpleNamespace(),
            None,
            handle,
            '{"id":"unknown"}',  # non-zero unused trailing bits
            identity=limits.ClientIdentity(None, "unavailable", False),
        )
    assert malformed.value.status_code == 400
    assert malformed.value.detail["code"] == "invalid_credential"
    assert not memory_auth_policy.passkeys


@pytest.mark.foundation_redis
async def test_real_redis_unknown_handle_creates_no_handle_keys(real_auth_redis):
    handle = uuid.uuid4().hex
    with pytest.raises(passkeys.AuthenticationError):
        await passkeys.complete_authentication(
            SimpleNamespace(),
            real_auth_redis,
            handle,
            '{"id":"dW5rbm93bg"}',  # canonical unpadded base64url for b"unknown"
            identity=limits.ClientIdentity(None, "unavailable", False),
        )
    key = "auth:v1:passkey:" + limits.auth_key("passkey-handle", handle)
    assert not await real_auth_redis.exists(key)

    with pytest.raises(HTTPException) as malformed:
        await passkeys.complete_authentication(
            SimpleNamespace(),
            real_auth_redis,
            handle,
            '{"id":"unknown"}',  # non-zero unused trailing bits
            identity=limits.ClientIdentity(None, "unavailable", False),
        )
    assert malformed.value.status_code == 400
    assert malformed.value.detail["code"] == "invalid_credential"
    assert not await real_auth_redis.exists(key)


async def test_passkey_claim_cannot_be_stolen_or_released_by_an_expired_owner(memory_auth_policy):
    identity = limits.ClientIdentity(None, "unavailable", False)
    handle, _ = await passkeys.begin_authentication(
        SimpleNamespace(), None, None, identity=identity
    )
    a, b = uuid.uuid4().hex, uuid.uuid4().hex
    assert (await passkeys._authentication_state(None, handle, mode="claim", reservation_id=a))[0]
    denied = await passkeys._authentication_state(None, handle, mode="claim", reservation_id=b)
    assert denied[0] is False and denied[1] == 30
    memory_auth_policy.advance(31)
    assert (await passkeys._authentication_state(None, handle, mode="claim", reservation_id=b))[0]
    assert not (
        await passkeys._authentication_state(None, handle, mode="consume", reservation_id=a)
    )[0]
    assert (await passkeys._authentication_state(None, handle, mode="consume", reservation_id=b))[0]


@pytest.mark.parametrize(
    "endpoint,body,purpose",
    [
        ("/auth/register", None, "register"),
        (
            "/auth/register-and-accept",
            {"password": PASSWORD, "display_name": "Test", "country": "GB"},
            "register_accept",
        ),
        (
            "/auth/register-and-graduate",
            {"password": PASSWORD, "country": "GB"},
            "register_graduate",
        ),
        (
            "/auth/register/verify",
            {"email": "test@example.com", "code": "123456", "password": PASSWORD},
            "signup_confirm",
        ),
        ("/auth/register/resend", {"email": "test@example.com"}, "signup_resend"),
        ("/auth/request-reset", {"email": "test@example.com"}, "request_reset"),
        ("/auth/reset-password", {"token": "invalid", "new_password": PASSWORD}, "reset_password"),
        (
            "/auth/recover-account",
            {"email": "test@example.com", "recovery_code": "wrong", "new_password": PASSWORD},
            "recover",
        ),
        ("/capabilities/verify_email/confirm", {}, "email_confirm"),
    ],
)
async def test_signup_reset_network_refusal_precedes_work(
    client, monkeypatch, memory_auth_policy, password_work_spies, endpoint, body, purpose
):
    from app.config import get_settings
    from tests.account_acceptance import valid_acceptance

    if body is None:
        body = {
            "email": "test@example.com",
            "password": PASSWORD,
            "display_name": "Test",
            "family_name": "Test",
            "country": "GB",
        }
    if purpose.startswith("register"):
        body = {**body, "acceptance": valid_acceptance()}
    identity = limits.ClientIdentity("127.0.0.1", "direct", True)
    key = f"auth:v1:network:{purpose}:{limits.network_bucket(identity)}"
    memory_auth_policy.counters[key] = (limits.AUTH_POLICIES[purpose].network[0], 3600000)
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setattr(get_settings(), "email_verification", True)
    # Invitation and link routes act on an opened handle (an unknown one here).
    r = await client.post(endpoint, json=body, headers={"X-Capability-Handle": "A" * 43})
    assert r.status_code == 429, r.text
    assert int(r.headers["Retry-After"]) > 0
    for spy in password_work_spies:
        spy.assert_not_called()
    assert memory_auth_policy.global_calls == (1 if purpose == "reset_password" else 0)


PUBLIC_OPERATIONS = [
    "register",
    "accept",
    "graduate",
    "signup_confirm",
    "signup_resend",
    "email_verify",
    "email_resend",
    "email_confirm",
    "link",
    "request_reset",
    "reset",
    "recover",
    "rescue",
    "demo",
    "country",
    "invitation",
    "status",
]


async def _exercise_public_operation(client, monkeypatch, mail, target, redis=None, policy=None):
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app
    from app.models.email_challenge import EmailChallenge
    from app.services import email_verification as ev
    from app.services.account_rescue import issue_rescue_link
    from tests.account_acceptance import valid_acceptance
    from tests.test_devices import _auth

    if redis is not None:
        app.dependency_overrides[get_redis] = lambda: redis
    settings = get_settings()
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    monkeypatch.setattr(settings, "email_verification", False)
    ip = f"2001:db8:{secrets.randbits(16):x}:{secrets.randbits(16):x}::1"
    monkeypatch.setattr(client._transport, "client", (ip, 1234))
    email = f"public-{uuid.uuid4().hex}@example.com"
    reg = await _register(client, email, device=None)
    h = _auth(reg["access_token"])
    fid = (await client.get("/me", headers=h)).json()["units"][0]["id"]
    body = {
        "email": f"new-{uuid.uuid4().hex}@example.com",
        "password": PASSWORD,
        "display_name": "Test",
        "family_name": "Test",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }
    headers = {}
    method = "POST"
    path = "/auth/register"
    purpose = "register"
    if target in {"accept", "graduate", "invitation"}:
        other = f"invite-{uuid.uuid4().hex}@example.com"
        if target == "graduate":
            from tests.test_graduation import _add_member, _graduation_invite

            member = await _add_member(client, reg["access_token"], fid, "Adult")
            # This is the same adult fixture as the graduation suite.
            await client.patch(
                f"/families/{fid}/members/{member['id']}",
                headers=h,
                json={"birth_date": "1990-01-01"},
            )
            invite = await _graduation_invite(client, reg["access_token"], fid, member["id"], other)
        else:
            invite = await client.post(
                f"/units/{fid}/invitations", headers=h, json={"email": other, "role": "member"}
            )
        assert invite.status_code == 201, invite.text
        # The offer is opened once, then every request carries the handle.
        opened = await client.post(
            "/capabilities/open", json={"purpose": "invite", "token": invite.json()["token"]}
        )
        assert opened.status_code == 200, opened.text
        headers = {"X-Capability-Handle": opened.json()["handle"]}
        if target == "invitation":
            path = "/capabilities/invite/preview"
            body = {}
            purpose = "invitation_lookup"
        else:
            path = "/auth/register-and-" + ("graduate" if target == "graduate" else "accept")
            purpose = "register_graduate" if target == "graduate" else "register_accept"
            body = {
                "password": PASSWORD,
                "display_name": "Test",
                "country": "GB",
                "acceptance": valid_acceptance(),
            }
    elif target in {"signup_confirm", "signup_resend", "link", "capability_link"}:
        monkeypatch.setattr(settings, "email_verification", True)
        started = await client.post("/auth/register", json=body)
        assert started.status_code == 202, started.text
        await mail.flush()
        address = body["email"]
        if target == "signup_confirm":
            purpose = "signup_confirm"
            path = "/auth/register/verify"
            body = {"email": address, "code": mail.last_code(address), "password": PASSWORD}
        elif target == "signup_resend":
            purpose = "signup_resend"
            path = "/auth/register/resend"
            body = {"email": address}
        else:
            # The mailed link only works through the handle adapter.
            purpose = "email_confirm"
            opened = await client.post(
                "/capabilities/open",
                json={"purpose": "verify_email", "token": mail.last_link_token(address)},
            )
            assert opened.status_code == 200, opened.text
            path = "/capabilities/verify_email/confirm"
            headers = {"X-Capability-Handle": opened.json()["handle"]}
            body = {"password": PASSWORD}
    elif target in {"email_verify", "email_resend", "email_confirm"}:
        monkeypatch.setattr(settings, "email_verification", True)
        headers = h
        purpose = target
        path = {
            "email_verify": "/auth/email/verify",
            "email_resend": "/auth/email/resend",
            "email_confirm": "/auth/email/confirm",
        }[target]
        body = {}
        if target != "email_verify":
            async with db.SessionLocal() as session:
                user = (await session.execute(select(User).where(User.email == email))).scalar_one()
                ch = EmailChallenge(
                    id=uuid.uuid4(),
                    purpose="verify",
                    email=email,
                    user_id=user.id,
                    created_at=ev._now(),
                )
                issued = ev._arm(ch)
                session.add(ch)
                await session.commit()
            if target == "email_confirm":
                body = {"code": issued.code}
    elif target == "request_reset":
        path = "/auth/request-reset"
        purpose = "request_reset"
        body = {"email": email}
    elif target == "reset":
        path = "/auth/reset-password"
        purpose = "reset_password"
        # Live proof takes the protected path; an invalid probe below exercises ordinary admission.
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            reset = create_token(
                str(user.id),
                "reset",
                pwf=auth._pw_fingerprint(user.password_hash),
                token_version=user.token_version,
            )
        body = {"token": reset, "new_password": PASSWORD + " reset"}
    elif target == "recover":
        path = "/auth/recover-account"
        purpose = "recover"
        body = {
            "email": email,
            "recovery_code": reg["recovery_code"],
            "new_password": PASSWORD + " recovered",
        }
    elif target == "rescue":
        path = "/auth/rescue"
        purpose = "rescue"
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            raw = await issue_rescue_link(session, user, "new_device")
            await session.commit()
        body = {"token": raw}
    elif target == "demo":
        path = "/auth/demo-session"
        purpose = "demo"
        body = {}
    elif target == "country":
        method = "GET"
        path = "/auth/country-availability?country=GB"
        purpose = "country_availability"
        body = None
    elif target == "status":
        method = "GET"
        path = "/auth/2fa/status"
        purpose = "security_read"
        headers = h
        body = None
    first = await client.request(
        method, path, headers=headers, **({"json": body} if body is not None else {})
    )
    assert first.status_code in {200, 201, 202, 204, 404}, first.text
    if target == "recover":
        unknown = await client.post(
            path, json={**body, "email": f"unknown-{uuid.uuid4().hex}@example.com"}
        )
        assert unknown.status_code == 400, unknown.text
    if purpose == "reset_password":
        body = {"token": "invalid", "new_password": PASSWORD}
    dimension = "user" if target == "status" else "network"
    identity = limits.ClientIdentity(ip, "direct", True)
    key = f"auth:v1:{dimension}:{purpose}:{limits.auth_account_key(email) if dimension == 'user' else limits.network_bucket(identity)}"
    cap = getattr(limits.AUTH_POLICIES[purpose], dimension)[0]
    if redis is not None:
        await redis.set(key, cap, ex=3600)
    else:
        policy.counters[key] = (cap, policy.now + 3600000)
    with monkeypatch.context() as patch:
        spies = _cost_work_spies(patch)
        refused = await client.request(
            method, path, headers=headers, **({"json": body} if body is not None else {})
        )
        assert refused.status_code == 429, refused.text
        assert int(refused.headers["Retry-After"]) > 0
        for spy in spies:
            spy.assert_not_called()


@pytest.mark.parametrize("target", PUBLIC_OPERATIONS)
async def test_signup_reset_operation_enforcement(
    client, monkeypatch, mail, memory_auth_policy, target
):
    await _exercise_public_operation(client, monkeypatch, mail, target, policy=memory_auth_policy)


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/auth/register-and-accept", {"token": "invalid", "password": PASSWORD}),
        ("POST", "/auth/register-and-graduate", {"token": "invalid", "password": PASSWORD}),
        ("GET", "/invitations/lookup?token=invalid", None),
        ("POST", "/auth/email/verify-link", {"token": "invalid", "password": PASSWORD}),
    ],
)
async def test_retired_signup_reset_requests_are_fixed_410(
    client, monkeypatch, memory_auth_policy, password_work_spies, method, path, body
):
    """The retired transports answer the fixed 410 even with every bucket saturated;
    they spend no admission and do no password work. (Reset keeps its prepare-mode body
    transport and is not retired here.)"""
    from app.config import get_settings
    from tests.capability_retirement_cases import RETIRED_BODY

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    identity = limits.ClientIdentity("127.0.0.1", "direct", True)
    for purpose in ("register_accept", "register_graduate", "invitation_lookup", "email_confirm"):
        key = f"auth:v1:network:{purpose}:{limits.network_bucket(identity)}"
        memory_auth_policy.counters[key] = (limits.AUTH_POLICIES[purpose].network[0], 3600000)
    before = dict(memory_auth_policy.counters)
    r = await client.request(method, path, **({"json": body} if body is not None else {}))
    assert r.status_code == 410, r.text
    assert r.json() == RETIRED_BODY
    assert "retry-after" not in r.headers and "location" not in r.headers
    for spy in password_work_spies:
        spy.assert_not_called()
    assert memory_auth_policy.counters == before
    assert memory_auth_policy.global_calls == 0


async def test_signup_resend_review_has_only_executed_admission(
    client, monkeypatch, mail, memory_auth_policy
):
    from pathlib import Path

    from app.deps import get_redis
    from app.main import app, create_app
    from scripts.generate_route_policy import inventory_app, load_baseline, load_debt, load_review
    from scripts.route_policy import OperationKey, validate_policies
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    # Keep the real global decision/observer; only its external Redis eval is fake.
    monkeypatch.setattr(limits, "_admit_global", real_admit_global)
    store = SimpleNamespace(eval=AsyncMock(return_value=1))
    app.dependency_overrides[get_redis] = lambda: store
    node = "tests/test_auth_admission_routes.py::test_real_redis_signup_reset_enforcement"
    token = regression_node.set(node)
    try:
        await _exercise_public_operation(
            client, monkeypatch, mail, "signup_resend", policy=memory_auth_policy
        )
    finally:
        regression_node.reset(token)
    body_node = "tests/test_auth_admission_routes.py::test_all_auth_received_body_caps"
    token = regression_node.set(body_node)
    try:
        await test_all_auth_received_body_caps(client)
    finally:
        regression_node.reset(token)
    directory = Path(__file__).parent / "snapshots"
    policies, _ = load_review(directory / "route-policy-review.json")
    key = OperationKey("POST", "/auth/register/resend")
    violations = validate_policies(
        inventory_app(create_app()),
        policies,
        budgets=limiter_registry(auth.get_settings()),
        baseline=load_baseline(directory / "route-policy-baseline.json"),
        debt=load_debt(directory / "route-policy-legacy-debt.json"),
        admission_evidence={
            node: frozenset(
                (control, operation)
                for service, control, operation in observations
                if service == "api"
            )
            for node, observations in evidence.observations.items()
        },
    )
    assert not evidence.violations
    problems = [v for v in violations if v.operation == key]
    assert not problems, "\n".join(f"{v.code}: {v.reason}" for v in problems)


@pytest.mark.foundation_redis
@pytest.mark.pg_race
async def test_real_redis_signup_reset_enforcement(
    pg_client, pg_race, real_auth_redis, monkeypatch, mail
):
    for target in PUBLIC_OPERATIONS:
        await _exercise_public_operation(
            pg_client, monkeypatch, mail, target, redis=real_auth_redis
        )


async def test_verification_mail_cooldown_does_not_rotate_challenge(client, mail, monkeypatch):
    from app.config import get_settings
    from app.models.email_challenge import EmailChallenge
    from tests.test_email_verification import _body

    monkeypatch.setattr(get_settings(), "email_verification", True)
    email = "cooldown@example.com"
    assert (await client.post("/auth/register", json=_body(email))).status_code == 202
    async with db.SessionLocal() as session:
        ch = await session.scalar(select(EmailChallenge).where(EmailChallenge.email == email))
        before = (ch.id, ch.code_hmac, ch.link_hash, ch.expires_at)
    r = await client.post("/auth/register/resend", json={"email": email})
    assert r.status_code == 202, r.text
    async with db.SessionLocal() as session:
        ch = await session.scalar(select(EmailChallenge).where(EmailChallenge.email == email))
        assert (ch.id, ch.code_hmac, ch.link_hash, ch.expires_at) == before


async def test_factor_preflight_failed_transaction_keeps_retryable_refusal(client, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    from tests.test_auth_step_up import _factor

    await _register(client, "failed-preflight@example.com")
    await _factor("failed-preflight@example.com", "totp")
    challenge = (
        await client.post(
            "/auth/login", json={"email": "failed-preflight@example.com", "password": PASSWORD}
        )
    ).json()["challenge"]
    original = AsyncSession.get

    async def failed_lookup(session, entity, *args, **kwargs):
        if entity is User:
            # A cancelled/failed DB operation can leave admission's read transaction unusable.
            session.add(
                User(
                    email="failed-preflight@example.com",
                    password_hash="test-only",
                    display_name="Duplicate",
                )
            )
            try:
                await session.flush()
            except IntegrityError:
                raise limits.security_store_unavailable() from None
        return await original(session, entity, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "get", failed_lookup)
    r = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "5"


@pytest.mark.security_foundation
@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/auth/login"),
        ("POST", "/auth/passkeys/register/complete"),
        ("DELETE", "/auth/passkeys/00000000-0000-0000-0000-000000000001"),
        ("POST", "/me/api-tokens"),
        ("POST", "/units/00000000-0000-0000-0000-000000000001/recovery-phrase/verify"),
        ("POST", "/families/00000000-0000-0000-0000-000000000001/leave"),
        ("POST", "/families/00000000-0000-0000-0000-000000000001/erase"),
    ],
)
async def test_auth_received_body_cap_precedes_json(client, monkeypatch, declared, method, path):
    import json

    original = json.loads

    def bounded_parse(value, *args, **kwargs):
        assert len(value) <= 65536, "oversized request reached JSON parsing"
        return original(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", bounded_parse)

    async def chunks():
        yield b" " * 65536
        yield b"x"

    headers = {"Content-Type": "application/json"}
    if declared:
        headers["Content-Length"] = "65537"
    response = await client.request(method, path, headers=headers, content=chunks())
    assert response.status_code == 413, response.text
    assert response.headers["cache-control"] in ("no-store", "no-store, private")
    assert response.json()["detail"]["code"] == "payload_too_large"


@pytest.mark.security_foundation
@pytest.mark.parametrize("key", sorted(k for k in OWNED_OPERATIONS if k.method != "GET"))
async def test_chunked_auth_body_cap_precedes_dependencies(client, monkeypatch, key):
    from app.deps import get_current_user, get_redis, get_redis_degraded
    from app.main import app

    dependency_work = Mock()

    async def dependency():
        dependency_work()
        raise HTTPException(418, "dependency reached before body refusal")

    for target in (db.get_session, get_current_user, get_redis, get_redis_degraded):
        monkeypatch.setitem(app.dependency_overrides, target, dependency)
    work = _password_work_spies(monkeypatch) + _cost_work_spies(monkeypatch)

    async def chunks():
        yield b" " * 32768
        yield b" " * 32768
        yield b"x"
        pytest.fail("oversized auth body was drained after refusal")

    path = key.path.replace("{family_id}", str(uuid.uuid4())).replace(
        "{passkey_id}", str(uuid.uuid4())
    )
    response = await client.request(
        key.method, path, content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert "content-length" not in response.request.headers
    from app.api.legacy_capabilities import RETIRED_OPERATIONS

    if (key.method, key.path) in RETIRED_OPERATIONS:
        # A retired route is refused before routing and never reads its body.
        assert response.status_code == 410, response.text
        dependency_work.assert_not_called()
        return
    assert response.status_code == 413, response.text
    assert response.headers["cache-control"] in ("no-store", "no-store, private")
    assert response.json()["detail"]["code"] == "payload_too_large"
    dependency_work.assert_not_called()
    for spy in work:
        spy.assert_not_called()


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
@pytest.mark.parametrize("slash", ["", "/"])
@pytest.mark.parametrize("separator", ["/", "%2F", "%2f"])
async def test_chunked_auth_body_cap_covers_decoded_path_segments(
    client, monkeypatch, prefix, slash, separator
):
    from app.deps import get_current_user
    from app.main import app

    dependency_work = Mock()

    async def dependency():
        dependency_work()
        raise HTTPException(401, "authentication reached before body refusal")

    monkeypatch.setitem(app.dependency_overrides, get_current_user, dependency)
    reads = []

    async def chunks():
        for index, body in enumerate([b" " * 32768, b" " * 32768, b"x" * 24, b"unread"]):
            reads.append(index)
            yield body

    path = prefix + "/auth/passkeys/%0Abad-id" + slash
    path = "/" + path[1:].replace("/", separator)
    response = await client.request("DELETE", path, content=chunks())
    assert "content-length" not in response.request.headers
    assert response.status_code == 413, response.text
    assert response.headers["cache-control"] in ("no-store", "no-store, private")
    assert response.json()["detail"]["code"] == "payload_too_large"
    assert reads == [0, 1, 2]
    dependency_work.assert_not_called()


@pytest.mark.parametrize("drip", [False, True], ids=["stalled", "slow-drip"])
async def test_auth_body_read_deadline_refuses_without_ending_session(
    client, monkeypatch, memory_auth_policy, drip
):
    from app.deps import get_current_user
    from app.main import _AUTH_BODY_READ_TIMEOUT_SECONDS as budget
    from app.main import app

    registration = await _register(client, "body-deadline@example.com")
    headers = {"Authorization": f"Bearer {registration['access_token']}"}
    dependency_work = Mock()

    async def dependency():
        dependency_work()
        raise HTTPException(418, "authentication reached before body refusal")

    loop = asyncio.get_running_loop()
    now = loop.time()
    stalled = asyncio.Event()
    continue_drip = asyncio.Event()
    stalled_again = asyncio.Event()
    receive_released = False

    async def chunks():
        nonlocal receive_released
        try:
            yield b"x"
            stalled.set()
            await continue_drip.wait()
            yield b"y"
            stalled_again.set()
            await asyncio.Event().wait()
        finally:
            receive_released = True

    global_calls = memory_auth_policy.global_calls
    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_current_user, dependency)
        patch.setattr(loop, "time", lambda: now)
        task = asyncio.create_task(client.post("/auth/logout", content=chunks(), headers=headers))
        try:
            await stalled.wait()
            if drip:
                now += budget * 0.6
                continue_drip.set()
                await stalled_again.wait()
            # One absolute deadline, never renewed per chunk: 0.6 + 0.5 of it overruns.
            now += budget * 0.5 if drip else budget + 0.1
            # Run scheduled timeout/cancellation/response callbacks, without a real wait.
            for _ in range(50):
                await asyncio.sleep(0)
            assert task.done(), "auth body reception outlived its body-read budget"
            response = task.result()
            assert response.status_code == 408, response.text
            assert response.json() == {
                "detail": {
                    "code": "request_timeout",
                    "message": "Request body took too long. Try again.",
                }
            }
            assert "no-store" in response.headers["cache-control"]
            assert receive_released
            dependency_work.assert_not_called()
            assert memory_auth_policy.global_calls == global_calls
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # The refused logout never revoked the session; it can still perform a request.
    assert (await client.get("/me", headers=headers)).status_code == 200


@pytest.fixture
async def passkey_completion(client, monkeypatch, ceremony):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis
    from tests.test_devices import _auth

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    reg = await _register(client, "wire-passkey@example.com")
    headers = _auth(reg["access_token"])
    if ceremony == "registration":
        begin = await client.post(
            "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
        )
        assert begin.status_code == 200, begin.text
        path = "/auth/passkeys/register/complete"
        body = {}
        verifier = Mock(
            return_value=SimpleNamespace(
                credential_id=b"test", credential_public_key=b"key", sign_count=0
            )
        )
        monkeypatch.setattr(passkeys, "verify_registration_response", verifier)
    else:
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            session.add(
                WebauthnCredential(
                    user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
                )
            )
            await session.commit()
        begin = await client.post("/auth/passkeys/login/begin", json={})
        assert begin.status_code == 200, begin.text
        path = "/auth/passkeys/login/complete"
        body = {"handle": begin.json()["handle"]}
        verifier = Mock(return_value=SimpleNamespace(new_sign_count=1))
        monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    return path, headers, body, verifier


@pytest.fixture
def passkey_payload_evidence(monkeypatch):
    from app.services import admission_observer
    from tests.route_policy_evidence import AdmissionEvidence

    # Preserve the strict lane's recorder: these nodes are bound by the final gate.
    if admission_observer.recorder is not None:
        return admission_observer.recorder.__self__
    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    return evidence


@pytest.mark.security_foundation
@pytest.mark.parametrize("ceremony", ["registration", "authentication"])
@pytest.mark.parametrize("duplicates", [False, True], ids=["distinct", "duplicate"])
async def test_passkey_wire_member_limit_denies_before_verifier(
    client, passkey_completion, duplicates, passkey_payload_evidence, request
):
    from scripts.route_policy import OperationKey

    evidence = passkey_payload_evidence
    path, headers, body, verifier = passkey_completion
    # id + response + 64 response members = 66 original credential members.
    members = ",".join(f'"x{0 if duplicates else i}":0' for i in range(64))
    credential = '{"id":"dGVzdA","response":{' + members + "}}"
    raw = json.dumps(body)[:-1] + ("," if body else "") + '"credential":' + credential + "}"
    response = await client.post(
        path, headers={**headers, "Content-Type": "application/json"}, content=raw
    )
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["code"] == "payload_too_large"
    verifier.assert_not_called()
    assert not evidence.violations
    assert ("api", "decoded-limit", OperationKey("POST", path)) in evidence.observations[
        request.node.nodeid
    ]
    # The live ceremony is usable: the verifier is reachable for an allowed request.
    allowed = await client.post(
        path, headers=headers, json={**body, "credential": {"id": "dGVzdA"}}
    )
    assert allowed.status_code in {200, 201}, allowed.text
    verifier.assert_called_once()


@pytest.mark.security_foundation
@pytest.mark.parametrize("ceremony", ["registration", "authentication"])
@pytest.mark.parametrize("duplicate", [False, True], ids=["single", "overwritten"])
@pytest.mark.parametrize(
    "value,status",
    [
        ("eA" * 10923 + "A", 413),  # canonical base64url for 16,385 decoded bytes
        ("eA=", 400),
        ("eA!", 400),
        ("eA\n", 400),
        ("eB", 400),
        ("a", 400),
    ],
    ids=["field-size", "padding", "alphabet", "whitespace", "trailing-bits", "length"],
)
async def test_passkey_wire_fields_deny_before_verifier(
    client, passkey_completion, duplicate, value, status, passkey_payload_evidence, request
):
    from scripts.route_policy import OperationKey

    evidence = passkey_payload_evidence
    path, headers, body, verifier = passkey_completion
    response_fields = '"signature":' + json.dumps(value)
    if duplicate:
        response_fields += ',"signature":"eA"'
    credential = '{"id":"dGVzdA","response":{' + response_fields + "}}"
    raw = json.dumps(body)[:-1] + ("," if body else "") + '"credential":' + credential + "}"
    response = await client.post(
        path, headers={**headers, "Content-Type": "application/json"}, content=raw
    )
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == (
        "payload_too_large" if status == 413 else "invalid_credential"
    )
    verifier.assert_not_called()
    assert not evidence.violations
    assert ("api", "decoded-limit", OperationKey("POST", path)) in evidence.observations[
        request.node.nodeid
    ]
    allowed = await client.post(
        path, headers=headers, json={**body, "credential": {"id": "dGVzdA"}}
    )
    assert allowed.status_code in {200, 201}, allowed.text
    verifier.assert_called_once()


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "rawId",
        "clientDataJSON",
        "authenticatorData",
        "signature",
        "userHandle",
        "attestationObject",
    ],
)
@pytest.mark.parametrize(
    "value,status",
    [("a" * 21847, 413), ("eA=", 400), ("eA!", 400), ("eA\n", 400), ("eB", 400), ("a", 400)],
)
def test_passkey_fields_are_bounded_strict_base64url(field, value, status):
    import json

    from fastapi import HTTPException

    payload = {field: value} if field in {"id", "rawId"} else {"response": {field: value}}
    with pytest.raises(HTTPException) as caught:
        passkeys._check_authentication_payload(json.dumps(payload))
    assert caught.value.status_code == status
    assert isinstance(caught.value.detail["code"], str)


@pytest.mark.parametrize(
    "payload", ["{" + ",".join('"x":0' for _ in range(65)) + "}", '{"x":' * 1100 + "0" + "}" * 1100]
)
def test_passkey_json_member_and_depth_bounds_are_typed(payload):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        passkeys._check_authentication_payload(payload)
    assert caught.value.status_code in {400, 413}


def test_passkey_field_at_limit_is_accepted():
    import json

    from webauthn.helpers import bytes_to_base64url

    passkeys._check_authentication_payload(
        json.dumps({"response": {"signature": bytes_to_base64url(b"x" * 16384)}})
    )


@pytest.mark.security_foundation
async def test_all_auth_received_body_caps(client):
    from scripts.route_policy import OperationKey
    from tests.test_auth_admission_policy import OWNED_OPERATIONS

    for key in sorted(
        OWNED_OPERATIONS
        | {
            OperationKey("POST", "/auth/invitations/verify"),
            OperationKey("POST", "/auth/passkey-factor/begin"),
            OperationKey("POST", "/auth/passkey-factor/complete"),
            OperationKey("POST", "/auth/rescue"),
            OperationKey("DELETE", "/auth/reset-hold"),
            OperationKey("POST", "/invitations/accept"),
            OperationKey("POST", "/invitations/accept/start"),
            OperationKey("POST", "/units/{family_id}/recovery-phrase"),
        }
    ):
        if key.method == "GET":
            continue
        path = key.path.replace("{family_id}", str(uuid.uuid4())).replace(
            "{passkey_id}", str(uuid.uuid4())
        )
        response = await client.request(
            key.method, path, content=b" " * 65537, headers={"Content-Type": "application/json"}
        )
        from app.api.legacy_capabilities import RETIRED_OPERATIONS

        if (key.method, key.path) in RETIRED_OPERATIONS:
            # Refused before routing, so no body bound is needed or observed.
            assert response.status_code == 410, (key, response.text)
            continue
        assert response.status_code == 413, (key, response.text)
        assert response.json()["detail"]["code"] == "payload_too_large"
        # A small request also reaches the matched route, attaching middleware evidence
        # even when the oversized Content-Length was refused before routing.
        await client.request(key.method, path, json={})


@pytest.mark.security_foundation
@pytest.mark.parametrize("ceremony", ["registration", "authentication"])
async def test_passkey_verification_slot_refuses_before_actual_work(client, monkeypatch, ceremony):
    from app.deps import get_redis
    from app.main import app
    from app.services import ratelimit as limits
    from tests.test_auth_step_up import MemoryRedis
    from tests.test_devices import _auth

    app.dependency_overrides[get_redis] = lambda: store
    store = MemoryRedis()
    reg = await _register(client, "slot@example.com")
    headers = _auth(reg["access_token"])
    if ceremony == "registration":
        begin = await client.post(
            "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
        )
        assert begin.status_code == 200, begin.text
        path = "/auth/passkeys/register/complete"
        payload = {"credential": {"id": "dGVzdA"}}
        verifier = Mock(
            return_value=SimpleNamespace(
                credential_id=b"test", credential_public_key=b"key", sign_count=0
            )
        )
        monkeypatch.setattr(passkeys, "verify_registration_response", verifier)
    else:
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            session.add(
                WebauthnCredential(
                    user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
                )
            )
            await session.commit()
        begin = await client.post("/auth/passkeys/login/begin", json={})
        path = "/auth/passkeys/login/complete"
        payload = {"credential": {"id": "dGVzdA"}, "handle": begin.json()["handle"]}
        verifier = Mock(return_value=SimpleNamespace(new_sign_count=1))
        monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
    assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
    try:
        refused = await client.post(path, headers=headers, json=payload)
    finally:
        limits._AUTH_WORK_SLOTS.release()
        limits._AUTH_WORK_SLOTS.release()
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "resource_busy"
    verifier.assert_not_called()
    success = await client.post(path, headers=headers, json=payload)
    assert success.status_code in {200, 201}, success.text
    verifier.assert_called_once()


@pytest.mark.security_foundation
async def test_logout_revokes_during_redis_outage_and_work_slot_saturation(client):
    from app.deps import get_redis
    from app.main import app
    from app.services import ratelimit as limits
    from tests.test_devices import _auth

    reg = await _register(client, "logout-slot@example.com")
    headers = _auth(reg["access_token"])
    app.dependency_overrides[get_redis] = lambda: None
    assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
    assert limits._AUTH_WORK_SLOTS.acquire(blocking=False)
    try:
        response = await client.post("/auth/logout", headers=headers)
    finally:
        limits._AUTH_WORK_SLOTS.release()
        limits._AUTH_WORK_SLOTS.release()
    assert response.status_code == 204, response.text
    assert (await client.get("/me", headers=headers)).status_code == 401
    refreshed = await client.post("/auth/refresh", json={"refresh_token": reg["refresh_token"]})
    assert refreshed.status_code == 401, refreshed.text


@pytest.mark.parametrize("mode", ["busy", "outage", "cancelled", "success"])
async def test_source_family_work_slot_is_bounded_and_releases(monkeypatch, mode):
    from app.services import ratelimit as limits

    transaction = SimpleNamespace(rollback=AsyncMock(), is_active=True)
    connection = SimpleNamespace(
        begin=AsyncMock(return_value=transaction),
        scalar=AsyncMock(return_value=mode != "busy"),
        close=AsyncMock(),
        invalidate=AsyncMock(),
    )
    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), connect=AsyncMock(return_value=connection)
    )
    if mode == "outage":

        async def blocked():
            await asyncio.Future()

        engine.connect.side_effect = blocked
        monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 0.02)
    entered = False
    started = asyncio.get_running_loop().time()
    try:
        async with limits.auth_work_slot(
            "family_leave", family_id=uuid.uuid4(), family_engine=engine
        ):
            entered = True
            if mode == "cancelled":
                raise asyncio.CancelledError
    except HTTPException as exc:
        assert exc.status_code == 503
        assert exc.detail["code"] == (
            "resource_busy" if mode == "busy" else "security_store_unavailable"
        )
    except asyncio.CancelledError:
        assert mode == "cancelled"
    assert entered == (mode in {"success", "cancelled"})
    assert asyncio.get_running_loop().time() - started < 0.5
    if mode != "outage":
        transaction.rollback.assert_awaited_once()
        connection.close.assert_awaited_once()
    # Both immediate process slots are reusable after every path.
    async with limits.auth_work_slot("logout"), limits.auth_work_slot("logout"):
        pass


async def test_demo_session_network_budget_refuses_the_31st_request(client, memory_auth_policy):
    """The demo entry spends a verified-network budget of 30 per 300 s before any
    lookup, so the 31st request is refused even where no demo is available."""
    from app.config import get_settings

    policy = limiter_registry(get_settings())["auth.demo.network"]
    assert (policy.ceiling, policy.window_seconds) == (30, 300)
    opaque = limits.network_bucket(limits.ClientIdentity("127.0.0.1", "direct", True))
    bucket = f"auth:v1:network:demo:{opaque}"
    for _ in range(30):
        assert (await client.post("/auth/demo-session")).status_code in {200, 404}
    assert memory_auth_policy.counters[bucket] == (30, 300_000)
    limited = await client.post("/auth/demo-session")
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "300"
    assert memory_auth_policy.counters[bucket] == (30, 300_000)
    memory_auth_policy.advance(300)
    assert (await client.post("/auth/demo-session")).status_code in {200, 404}
