"""Admission and received-byte bounds for the real acknowledgement route."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

import app.db as db
from app.api import auth
from app.config import get_settings
from app.deps import get_redis
from app.main import app
from app.models.family import Membership, Role
from app.models.user import User
from app.security.tokens import create_token
from app.services import admission_observer
from app.services import ratelimit as limits
from scripts.limiter_policy import limiter_registry
from scripts.route_policy import OperationKey
from tests.route_policy_evidence import AdmissionEvidence
from tests.test_devices import _auth, _register
from tests.test_recovery_acknowledgement import (
    PATH,
    enrolled,
    fixed_authenticator_time,  # noqa: F401 -- shared fixed authenticator fixture
    snapshot,
)

_REAL_AUTH_EVAL = limits._auth_eval


def test_acknowledgement_has_exact_registry_binding():
    definition = limiter_registry(get_settings())["auth.recovery_acknowledge.user"]
    assert (definition.ceiling, definition.window_seconds) == (30, 60)
    assert any(
        binding.regression_node
        == "tests/test_recovery_acknowledgement_policy.py::test_real_redis_acknowledgement_enforcement"
        and binding.call_chain[:3]
        == (
            "app.api.auth.twofa_recovery_acknowledge",
            "app.api.auth.admit_request",
            "app.services.ratelimit.auth_admit",
        )
        for binding in definition.enforcement
    )


@pytest.mark.parametrize("failure", ["deny", "unavailable", "blackhole", "finish"])
async def test_refused_admission_never_takes_credential_lock(
    client, monkeypatch, memory_auth_policy, failure
):
    _, headers, _, first = await enrolled(client)
    before = await snapshot()
    lock = AsyncMock(side_effect=AssertionError("lock taken before completed admission"))
    monkeypatch.setattr(auth, "lock_credential_user", lock)
    if failure == "deny":
        key = limits.auth_account_key("ack@example.com")
        memory_auth_policy.counters[f"auth:v1:user:recovery_acknowledge:{key}"] = (30, 60000)
    elif failure == "finish":
        monkeypatch.setattr(auth, "auth_finish", AsyncMock(return_value=False))
    else:

        class UnavailableRedis:
            async def eval(self, *args):
                if failure == "blackhole":
                    await asyncio.sleep(60)
                raise ConnectionError("test store unavailable")

        # Exercise the actual timeout adapter, not the explicit memory evaluator, at the
        # production 1 s deadline (inside this test's own 3 s bound).
        monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 1)
        monkeypatch.setattr(limits, "_auth_eval", _REAL_AUTH_EVAL)
        monkeypatch.setattr(auth, "lock_credential_user", lock)
        app.dependency_overrides[get_redis] = lambda: UnavailableRedis()
    async with asyncio.timeout(3):
        response = await client.post(
            PATH,
            headers=headers,
            json={"recovery_generation": first["recovery_generation"], "saved": True},
        )
    assert response.status_code == (429 if failure == "deny" else 503), response.text
    assert int(response.headers["Retry-After"]) > 0
    assert "no-store" in response.headers["cache-control"]
    assert response.json()["detail"]["code"] == (
        "rate_limited" if failure == "deny" else "security_store_unavailable"
    )
    lock.assert_not_awaited()
    assert await snapshot() == before


@pytest.mark.parametrize("content_length", [False, True])
async def test_acknowledgement_caps_received_body_before_parsing(
    client, monkeypatch, content_length
):
    reg = await _register(client, "body-ack@example.com")
    lock = AsyncMock(side_effect=AssertionError("oversized body reached credential lock"))
    monkeypatch.setattr(auth, "lock_credential_user", lock)
    headers = {**_auth(reg["access_token"]), "Content-Type": "application/json"}
    body = b" " * 65537

    async def chunks():
        yield body[:32768]
        yield body[32768:]

    if content_length:
        headers["Content-Length"] = str(len(body))
    response = await client.post(PATH, headers=headers, content=chunks())
    assert response.status_code == 413
    assert "no-store" in response.headers["cache-control"]
    lock.assert_not_awaited()


@pytest.mark.parametrize("credential", ["missing", "pat", "operator", "demo"])
async def test_other_realms_and_demo_cannot_acknowledge(client, credential):
    reg, headers, _, first = await enrolled(client)
    before = await snapshot()
    if credential == "demo":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            user.is_demo = True
            await session.commit()
    elif credential == "pat":
        headers = _auth("dmk_" + "x" * 43)
    elif credential == "operator":
        from app.security.tokens import decode_token

        user_id = decode_token(reg["access_token"], expected_type="access")["sub"]
        headers = _auth(create_token(user_id, "access", token_version=0, realm="admin"))
    else:
        headers = {}
    response = await client.post(
        PATH,
        headers=headers,
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    assert response.status_code == (403 if credential == "demo" else 401)
    assert (await snapshot())[:3] == before[:3]


async def test_family_viewer_can_acknowledge_own_account(client):
    _, headers, _, first = await enrolled(client)
    async with db.SessionLocal() as session:
        membership = (await session.execute(select(Membership))).scalar_one()
        membership.role = Role.viewer
        await session.commit()
    response = await client.post(
        PATH,
        headers=headers,
        json={"recovery_generation": first["recovery_generation"], "saved": True},
    )
    assert response.status_code == 204


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
async def test_real_redis_acknowledgement_enforcement(
    client, real_auth_redis, monkeypatch, request
):
    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    _, headers, _, first = await enrolled(client, "real-ack-" + uuid4().hex + "@example.com")
    # Keep the strict session's collector so its final gate sees these decisions.
    evidence = getattr(admission_observer.recorder, "__self__", None)
    if not isinstance(evidence, AdmissionEvidence):
        evidence = AdmissionEvidence()
        evidence.install(monkeypatch)
    lock = AsyncMock(wraps=auth.lock_credential_user)
    monkeypatch.setattr(auth, "lock_credential_user", lock)
    body = {"recovery_generation": first["recovery_generation"], "saved": True}
    for _ in range(30):
        response = await client.post(PATH, headers=headers, json=body)
        assert response.status_code == 204, response.text
    saved = await snapshot()
    refused = await client.post(PATH, headers=headers, json=body)
    assert refused.status_code == 429, refused.text
    assert refused.json()["detail"]["code"] == "rate_limited"
    assert int(refused.headers["Retry-After"]) > 0
    assert lock.await_count == 30
    assert await snapshot() == saved
    operation = OperationKey("POST", PATH)
    observed = evidence.observations[request.node.nodeid]
    assert ("api", "auth.recovery_acknowledge.user", operation) in observed
    assert ("api", "body-limit", operation) in observed


async def test_acknowledgement_preserves_session_admission_evidence(client, monkeypatch, request):
    """Exercise recorder ownership with the client's explicit memory admission store."""
    session_evidence = AdmissionEvidence()
    session_evidence.install(monkeypatch)
    await test_real_redis_acknowledgement_enforcement(client, None, monkeypatch, request)
    operation = OperationKey("POST", PATH)
    observed = session_evidence.observations[request.node.nodeid]
    assert ("api", "auth.recovery_acknowledge.user", operation) in observed
    assert ("api", "body-limit", operation) in observed
