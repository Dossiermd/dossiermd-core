"""Passkey endpoint wiring — the parts testable without a virtual authenticator.

The full register/login ceremonies need a WebAuthn authenticator (browser/device), so here we
cover auth-gating, the empty list, and delete-404. Ceremony correctness is delegated to
py_webauthn.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as db
from app.deps import get_redis
from app.main import app
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.services import passkeys
from tests.account_acceptance import valid_acceptance
from tests.test_auth_step_up import MemoryRedis

pytestmark = pytest.mark.asyncio


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "PK",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def test_list_passkeys_requires_auth(client):
    assert (await client.get("/auth/passkeys")).status_code == 401


async def test_list_passkeys_empty(client):
    token = await _register(client, "pk1@example.com")
    resp = await client.get("/auth/passkeys", headers=_auth(token))
    assert resp.status_code == 200
    assert resp.json() == []


async def test_client_keeps_auth_data_after_connection_invalidation(client):
    """A cancelled SQL read must not discard the fixture's schema or committed user."""
    token = await _register(client, "pk-invalidation@example.com")
    async with db.SessionLocal() as session:
        await session.connection()
        await session.invalidate()
    response = await client.get("/auth/passkeys", headers=_auth(token))
    assert response.status_code == 200, response.text
    assert response.json() == []


async def test_delete_missing_passkey_404(client):
    token = await _register(client, "pk2@example.com")
    resp = await client.request(
        "DELETE",
        "/auth/passkeys/00000000-0000-0000-0000-000000000000",
        headers=_auth(token),
        json={"current_password": "correct horse battery staple"},
    )
    assert resp.status_code == 404


@pytest.fixture
def redis(client):
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


def _passkey_warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.name in {"app.api.passkeys", "app.services.passkeys"}
        and record.levelno >= logging.WARNING
    ]


def _assert_private_warning(caplog):
    records = _passkey_warnings(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert records[0].exc_info[2] is not None
    for marker in (
        "private-credential-marker",
        "private-sql-parameter-marker",
        "private-request-marker",
    ):
        assert marker not in caplog.text
    assert records[0].exc_info[1].__context__ is None
    assert records[0].exc_info[1].__cause__ is None


@pytest.mark.parametrize("endpoint", ["begin", "complete"])
@pytest.mark.parametrize("source", ["service", "commit"])
async def test_unexpected_registration_failure_logs_a_private_warning(
    client, redis, monkeypatch, caplog, endpoint, source
):
    token = await _register(client, "passkey-logging@example.com")
    body = {"current_password": "correct horse battery staple"}
    error = SQLAlchemyError(
        "private-credential-marker private-sql-parameter-marker private-request-marker"
    )
    error.__cause__ = ValueError("private-request-marker")
    error.__context__ = ValueError("private-sql-parameter-marker")
    if endpoint == "complete":
        assert (
            await client.post("/auth/passkeys/register/begin", headers=_auth(token), json=body)
        ).status_code == 200
        body = {"credential": {"id": "dGVzdA", "private_note": "private-request-marker"}}
        verification = Mock(
            return_value=SimpleNamespace(
                credential_id=b"test", credential_public_key=b"key", sign_count=0
            )
        )
        if source == "service":
            verification.side_effect = error
        monkeypatch.setattr(passkeys, "verify_registration_response", verification)
    elif source == "service":
        monkeypatch.setattr(passkeys, "generate_registration_options", Mock(side_effect=error))
    if source == "commit":
        monkeypatch.setattr(AsyncSession, "commit", AsyncMock(side_effect=error))
    response = await client.post(
        f"/auth/passkeys/register/{endpoint}", headers=_auth(token), json=body
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Could not add the passkey. Try again."
    _assert_private_warning(caplog)


async def _authentication_setup(client, redis):
    await _register(client, "passkey-authentication@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    redis.auth_handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]


@pytest.mark.parametrize("failure", ["verifier", "json", "database"])
async def test_passkey_signin_never_exposes_internal_errors(
    client, redis, monkeypatch, caplog, failure
):
    await _authentication_setup(client, redis)
    private = "private-credential-marker private-sql-parameter-marker private-request-marker"
    if failure == "verifier":
        monkeypatch.setattr(
            passkeys, "verify_authentication_response", Mock(side_effect=ValueError(private))
        )
    elif failure == "json":
        monkeypatch.setattr(
            passkeys,
            "json",
            SimpleNamespace(
                dumps=json.dumps, loads=Mock(side_effect=json.JSONDecodeError(private, private, 1))
            ),
        )
    else:
        monkeypatch.setattr(passkeys, "select", Mock(side_effect=SQLAlchemyError(private)))
    response = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": getattr(redis, "auth_handle", "0" * 32), "credential": {"id": "dGVzdA"}},
    )
    if failure == "json":
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_credential"
        assert private not in response.text
        assert not _passkey_warnings(caplog)
    else:
        assert response.status_code == 401
        assert response.json()["detail"] == "Could not sign in with that passkey. Try again."
        _assert_private_warning(caplog)


@pytest.mark.parametrize("method", ["claim", "consume"])
@pytest.mark.parametrize("failure", ["stall", "error"])
async def test_passkey_signin_redis_failure_is_bounded_and_plain(
    client, redis, monkeypatch, caplog, method, failure
):
    from app.services import ratelimit

    await _authentication_setup(client, redis)
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    evaluate = ratelimit._auth_eval
    reached_failure = False

    async def unavailable(store, script, keys, args):
        nonlocal reached_failure
        if script == passkeys._PASSKEY_STATE and json.loads(args[0])["mode"] == method:
            reached_failure = True
            if failure == "stall":
                await asyncio.Event().wait()
            raise ConnectionError("private-credential-marker")
        return await evaluate(store, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", unavailable)
    response = await asyncio.wait_for(
        client.post(
            "/auth/passkeys/login/complete",
            json={
                "handle": redis.auth_handle,
                "credential": {"id": "dGVzdA"},
            },
        ),
        timeout=2,
    )
    assert reached_failure  # A timeout during SQL lookup is not the injected Redis failure.
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "private-credential-marker" not in response.text
    assert _passkey_warnings(caplog) == []


async def test_passkey_signin_begin_redis_call_is_bounded(client, redis, monkeypatch):
    from fastapi import HTTPException

    from app.services import ratelimit

    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.01)
    evaluate = ratelimit._auth_eval

    async def stalled(store, script, keys, args):
        if script == passkeys._PASSKEY_STATE:
            await asyncio.Event().wait()
        return await evaluate(store, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", stalled)
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await asyncio.wait_for(
                passkeys.begin_authentication(
                    session,
                    redis,
                    None,
                    identity=ratelimit.ClientIdentity(None, "unavailable", False),
                ),
                timeout=1,
            )
    assert refused.value.status_code == 503


@pytest.mark.parametrize("failure", ["expired", "unknown", "unavailable"])
async def test_expected_passkey_signin_refusals_use_fixed_copy_without_tracebacks(
    client, redis, monkeypatch, caplog, failure
):
    if failure == "unavailable":
        await _authentication_setup(client, redis)
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            user.is_active = False
            await session.commit()
        monkeypatch.setattr(
            passkeys,
            "verify_authentication_response",
            Mock(return_value=SimpleNamespace(new_sign_count=1)),
        )
    elif failure == "unknown":
        redis.auth_handle = (await client.post("/auth/passkeys/login/begin", json={})).json()[
            "handle"
        ]
    response = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": getattr(redis, "auth_handle", "0" * 32), "credential": {"id": "dGVzdA"}},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Could not sign in with that passkey. Try again."
    assert _passkey_warnings(caplog) == []
