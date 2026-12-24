"""Regression controls for second factors and managed credentials."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as db
from app.api import auth as auth_api
from app.config import get_settings
from app.deps import get_current_user, get_redis
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditLog
from app.models.passkey import WebauthnCredential
from app.models.schedule import Notification
from app.models.user import User
from app.security.principal import Principal
from app.security.tokens import create_token, decode_token
from app.security.totp import hash_recovery_code
from app.services import api_key, passkeys, ratelimit
from app.services.email import drain_spawned_emails
from tests.capability_client import reset_password
from tests.test_api_keys import _add_co_member
from tests.test_auth_step_up import MemoryRedis, _factor
from tests.test_devices import PASSWORD, _auth, _register
from tests.test_main_resilience import _until
from tests.test_main_resilience import boot as boot
from tests.test_reset_enforcement import _release
from tests.test_twofa import _code
from tests.window_counter import CountsInWindow

pytestmark = pytest.mark.asyncio
# Five attempts before the first wait; the open sign-in of `_enrolled` still holds one of them.
FACTOR_TRIES = 4
# On a form each wrong code counts twice: its password proof stays charged as well.
FORM_FACTOR_TRIES = 2


@pytest.fixture
def redis(client):
    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    return store


async def _enrolled(client):
    email = "credential-security@example.com"
    reg = await _register(client, email)
    secret, reset = await _factor(email, "totp")
    login = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
    return reg, secret, reset, login.json()["challenge"]


async def _audit_actions():
    async with db.SessionLocal() as session:
        return list((await session.execute(select(AuditLog))).scalars())


async def test_twofa_user_limit_holds_across_ips(client, redis, monkeypatch):
    _, _, _, challenge = await _enrolled(client)
    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["127.0.0.1"])
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    for n in range(FACTOR_TRIES):
        # Different challenges and addresses still share the user's budget.
        fresh = create_token(
            decode_token(challenge, expected_type="twofa")["sub"], "twofa", token_version=0
        )
        response = await client.post(
            "/auth/2fa/verify",
            json={"challenge": fresh, "code": "wrong-code"},
            headers={"X-Forwarded-For": f"192.0.2.{n + 1}"},
        )
        assert response.status_code == 400, response.text
    response = await client.post(
        "/auth/2fa/verify",
        json={"challenge": challenge, "code": "wrong-code"},
        headers={"X-Forwarded-For": "192.0.2.99"},
    )
    assert response.status_code == 429, response.text
    assert response.headers["Retry-After"]


async def test_twofa_challenge_dies_and_sends_one_alert(
    client, redis, mail, monkeypatch, memory_auth_policy
):
    _, secret, _, challenge = await _enrolled(client)
    payload = decode_token(challenge, expected_type="twofa")
    assert payload.get("jti")
    for _ in range(5):
        response = await client.post(
            "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
        )
        assert response.status_code == 400, response.text
        memory_auth_policy.advance(2)
    # Waiting must not revive this still-unexpired challenge.
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": _code(secret)}
    )
    assert response.status_code == 429, response.text
    assert response.headers["Retry-After"]
    await mail.flush()
    alerts = [m for m in mail.sent if "Two-factor" in m["subject"]]
    assert len(alerts) == 1
    assert "wrong two-factor codes" in alerts[0]["text"]


async def test_twofa_concurrent_checks_cannot_overrun_failure_budget():
    store = MemoryRedis()
    for _ in range(4):
        await ratelimit.check_twofa_challenge(store, "concurrent")
        await ratelimit.finish_twofa_challenge(store, "concurrent", failed=True)
    release = asyncio.Event()
    code_checks = 0

    async def attempt():
        nonlocal code_checks
        try:
            await ratelimit.check_twofa_challenge(store, "concurrent")
        except HTTPException as exc:
            return exc.status_code
        code_checks += 1
        await release.wait()
        await ratelimit.finish_twofa_challenge(store, "concurrent", failed=True)
        return 401

    tasks = [asyncio.create_task(attempt()) for _ in range(5)]
    try:
        await asyncio.sleep(0)  # all five tasks reach admission before any completes
        assert code_checks == 1
    finally:
        release.set()
        await asyncio.gather(*tasks)
    with pytest.raises(HTTPException) as exc:
        await ratelimit.check_twofa_challenge(store, "concurrent")
    assert exc.value.status_code == 401


async def test_twofa_finishing_expired_challenge_does_not_recreate_key():
    store = MemoryRedis()
    await ratelimit.check_twofa_challenge(store, "expired")
    await store.delete("2fa:failures:expired")
    assert not await ratelimit.finish_twofa_challenge(store, "expired", failed=True)
    assert "2fa:failures:expired" not in store.values


async def test_twofa_ip_throttle_does_not_write_verification_audit(
    client, redis, monkeypatch, memory_auth_policy
):
    _, _, _, challenge = await _enrolled(client)
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    bucket = ratelimit.network_bucket(ratelimit.ClientIdentity("127.0.0.1", "direct", True))
    memory_auth_policy.counters[f"auth:v1:network:factor:{bucket}"] = (60, 60000)
    before = len(await _audit_actions())
    checked = Mock(side_effect=AssertionError("factor checked before admission"))
    monkeypatch.setattr(auth_api, "check_factor", checked)
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
    )
    assert response.status_code == 429, response.text
    checked.assert_not_called()
    assert len(await _audit_actions()) == before


@pytest.mark.parametrize("endpoint", ["verify", "disable", "passkey-add", "passkey-delete", "pat"])
async def test_startup_redis_outage_refuses_factors_until_rearmed(
    client, boot, monkeypatch, endpoint
):

    reg, secret, _, challenge = await _enrolled(client)
    headers = _auth(reg["access_token"])
    body = {"current_password": PASSWORD, "totp_code": _code(secret)}
    method = "POST"
    if endpoint == "verify":
        path, body, expected = (
            "/auth/2fa/verify",
            {"challenge": challenge, "code": _code(secret)},
            200,
        )
    elif endpoint == "disable":
        path, expected = "/auth/2fa/disable", 200
        body = {"code": _code(secret), "current_password": PASSWORD}
    elif endpoint == "passkey-add":
        path, expected = "/auth/passkeys/register/begin", 200
    elif endpoint == "passkey-delete":
        await _factor("credential-security@example.com", "passkey")
        key = (await client.get("/auth/passkeys", headers=headers)).json()[0]
        path, expected = f"/auth/passkeys/{key['id']}", 204
        method = "DELETE"
    else:
        path, expected = "/me/api-tokens", 201
        body["name"] = "integration"

    checked = Mock(wraps=auth_api.check_factor)
    # All authenticated consumers verify through the shared read-only preflight.
    monkeypatch.setattr(auth_api, "check_factor", checked)
    pool = MemoryRedis()
    pool.aclose = AsyncMock()
    reconnect = asyncio.Event()
    attempts = 0

    async def open_redis(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("Redis unavailable at startup")
        await reconnect.wait()
        return pool

    monkeypatch.setattr(boot, "open_redis", open_redis)
    monkeypatch.setattr(boot, "_snapshot_loop", AsyncMock())
    monkeypatch.setattr(app.state, "redis", None, raising=False)
    monkeypatch.setattr(app.state, "redis_degraded", False, raising=False)
    async with boot.lifespan(app):
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "5"
        checked.assert_not_called()
        reconnect.set()
        await asyncio.wait_for(_until(lambda: app.state.redis is pool), timeout=2)
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code == expected, response.text
        checked.assert_called_once()


@pytest.mark.parametrize("operation", ["create", "revoke-pats", "revoke-passkeys"])
async def test_credential_locks_allow_postgres_foreign_key_writers(client, monkeypatch, operation):
    await _register(client, "credential-lock-mode@example.com")
    statements = []
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        execute = session.execute

        async def capture(statement, *args, **kwargs):
            statements.append(str(statement.compile(dialect=postgresql.dialect())))
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", capture)
        if operation == "create":
            await api_key.lock_credential_user(session, user.id, token_version=user.token_version)
        elif operation == "revoke-pats":
            await api_key.revoke_all_for_user(
                session, user.id, principal=Principal.user(str(user.id)), reason="security event"
            )
        else:
            await passkeys.revoke_all_passkeys(session, user.id)
    assert statements[0].endswith("FOR NO KEY UPDATE")


@pytest.mark.parametrize("failure", ["error", "stall"])
async def test_twofa_redis_failure_checks_no_code(client, monkeypatch, failure):
    _, _, _, challenge = await _enrolled(client)

    async def unavailable(*args):
        if failure == "stall":
            await asyncio.Event().wait()
        raise ConnectionError("unavailable")

    monkeypatch.setattr(ratelimit, "_auth_eval", unavailable)
    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.02)
    checked = Mock(side_effect=AssertionError("must not check a code"))
    monkeypatch.setattr(auth_api, "check_factor", checked)
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
    )
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"]
    checked.assert_not_called()


@pytest.mark.parametrize("failure", ["error", "stall"])
async def test_twofa_challenge_store_unavailable_checks_no_code(
    client, redis, monkeypatch, failure
):
    _, _, _, challenge = await _enrolled(client)
    evaluate = ratelimit._auth_eval

    async def unavailable(store, script, keys, args):
        if script == ratelimit._AUTH_RESERVE and json.loads(args[0])["ceremony"]:
            if failure == "stall":
                await asyncio.Event().wait()
            raise ConnectionError("unavailable")
        return await evaluate(store, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", unavailable)
    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.02)
    monkeypatch.setattr(
        auth_api, "check_factor", Mock(side_effect=AssertionError("must not check a code"))
    )
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
    )
    assert response.status_code == 503, response.text
    assert any(r.action.value == "twofa_verify_failed" for r in await _audit_actions())


@pytest.mark.parametrize("code", ["wrong-code", "recovery-code"])
async def test_twofa_failed_counter_outage_still_audits(client, redis, monkeypatch, code):
    _, _, _, challenge = await _enrolled(client)
    if code == "recovery-code":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            user.totp_recovery = json.dumps([hash_recovery_code(code)])
            await session.commit()
    increment = ratelimit._auth_eval

    async def failing_counter(store, script, keys, args):
        if script == ratelimit._AUTH_FINISH:
            raise ConnectionError("unavailable")
        return await increment(store, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", failing_counter)
    response = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": code})
    assert response.status_code == 503, response.text
    assert len([r for r in await _audit_actions() if r.action.value == "twofa_verify_failed"]) == 1
    if code == "recovery-code":
        async with db.SessionLocal() as session:
            user = (await session.execute(select(User))).scalar_one()
            assert hash_recovery_code(code) in json.loads(user.totp_recovery)


async def test_invalid_twofa_challenge_is_audited(client):
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": "invalid-token", "code": "wrong-code"}
    )
    assert response.status_code == 400
    (audit,) = [r for r in await _audit_actions() if r.action.value == "twofa_verify_failed"]
    assert audit.actor_id == "unauthenticated" and audit.retention_class == "security"


async def test_general_rate_limit_keeps_fail_open_behavior():
    class UnavailableRedis(CountsInWindow):
        async def incr(self, *args):
            raise ConnectionError("unavailable")

    await ratelimit.rate_limit(UnavailableRedis(), "ordinary", limit=1, window_seconds=300)
    await ratelimit.rate_limit(None, "ordinary", limit=1, window_seconds=300)


class _CountingRedis(CountsInWindow):
    """INCR works; EXPIRE behaves per ``expire_mode``: "fail" raises, "no_nx" rejects the
    NX option the way a pre-7.0 server does, "ok" records the TTL."""

    def __init__(self, expire_mode: str) -> None:
        self.expire_mode = expire_mode
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, seconds, *, nx=False):
        if self.expire_mode == "fail" or (self.expire_mode == "no_nx" and nx):
            raise ConnectionError("EXPIRE refused")
        self.ttls[key] = seconds
        return True


async def test_over_limit_charge_is_refused_even_when_expire_fails():
    redis = _CountingRedis("fail")
    await ratelimit.rate_limit(redis, "expire-fails", limit=1, window_seconds=300)
    with pytest.raises(HTTPException) as refused:
        await ratelimit.rate_limit(redis, "expire-fails", limit=1, window_seconds=300)
    assert refused.value.status_code == 429


async def test_first_charge_sets_ttl_without_the_nx_option():
    redis = _CountingRedis("no_nx")
    bucket = await ratelimit.rate_limit(redis, "old-server", limit=2, window_seconds=300)
    assert redis.ttls == {bucket: 300}
    assert await ratelimit.rate_limit(redis, "old-server", limit=2, window_seconds=300) == bucket
    with pytest.raises(HTTPException):
        await ratelimit.rate_limit(redis, "old-server", limit=2, window_seconds=300)


async def test_explicit_test_policy_does_not_disable_factor_limits(client):
    _, _, _, challenge = await _enrolled(client)
    for _ in range(FACTOR_TRIES):
        response = await client.post(
            "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
        )
        assert response.status_code == 400
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
    )
    assert response.status_code == 429, response.text
    failed = [r for r in await _audit_actions() if r.action.value == "twofa_verify_failed"]
    assert len(failed) == FACTOR_TRIES + 1
    assert all("wrong-code" not in (r.reason or "") for r in failed)


async def test_twofa_disable_uses_user_budget(client, redis):
    reg, secret, _, _ = await _enrolled(client)
    for _ in range(FORM_FACTOR_TRIES):
        response = await client.post(
            "/auth/2fa/disable",
            json={"code": "wrong-code", "current_password": PASSWORD},
            headers=_auth(reg["access_token"]),
        )
        assert response.status_code == 400
    response = await client.post(
        "/auth/2fa/disable",
        json={"code": _code(secret), "current_password": PASSWORD},
        headers=_auth(reg["access_token"]),
    )
    assert response.status_code == 429


async def test_passkey_delete_requires_stepup(client, mail):
    """On a passkey-only account the password alone no longer removes
    a passkey; the passkey itself must be presented (tests/test_passkey_reauth.py covers the
    accepted proof and its alert)."""
    reg = await _register(client, "pk-delete@example.com")
    await _factor("pk-delete@example.com", "passkey")
    headers = _auth(reg["access_token"])
    key = (await client.get("/auth/passkeys", headers=headers)).json()[0]
    path = f"/auth/passkeys/{key['id']}"
    assert (await client.delete(path, headers=headers)).status_code == 422
    bad = await client.request("DELETE", path, headers=headers, json={"current_password": "wrong"})
    assert bad.status_code == 400
    alone = await client.request(
        "DELETE", path, headers=headers, json={"current_password": PASSWORD}
    )
    assert alone.status_code == 400, alone.text
    assert alone.json()["detail"]["code"] == "passkey_required"
    assert len((await client.get("/auth/passkeys", headers=headers)).json()) == 1


async def test_passkey_delete_requires_enrolled_factor(client):
    reg, secret, _, _ = await _enrolled(client)
    await _factor("credential-security@example.com", "passkey")
    headers = _auth(reg["access_token"])
    key = (await client.get("/auth/passkeys", headers=headers)).json()[0]
    path = f"/auth/passkeys/{key['id']}"
    for factor in [None, "wrong-code"]:
        response = await client.request(
            "DELETE",
            path,
            headers=headers,
            json={"current_password": PASSWORD, "totp_code": factor},
        )
        assert response.status_code == 400
    ok = await client.request(
        "DELETE",
        path,
        headers=headers,
        json={"current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert ok.status_code == 204, ok.text


async def test_passkey_add_is_audited_and_alerted_after_commit(client, redis, mail, monkeypatch):
    reg = await _register(client, "pk-add@example.com")
    headers = _auth(reg["access_token"])
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"test",
                credential_public_key=b"public-key",
                sign_count=0,
            )
        ),
    )
    begin = await client.post(
        "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
    )
    assert begin.status_code == 200, begin.text
    complete = await client.post(
        "/auth/passkeys/register/complete",
        headers=headers,
        json={"credential": {}, "name": "Test key"},
    )
    assert complete.status_code == 201, complete.text
    assert any(r.action.value == "passkey_create" for r in await _audit_actions())
    await mail.flush()
    assert any("passkey was added" in m["text"] for m in mail.sent)


@pytest.mark.parametrize("event", ["change-password", "revoke-all"])
async def test_managed_passkeys_survive_password_change_and_signout(client, event):
    reg = await _register(client, "pk-managed@example.com")
    await _factor("pk-managed@example.com", "passkey")
    headers = _auth(reg["access_token"])
    if event == "change-password":
        secret, _ = await _factor("pk-managed@example.com", "totp")
        response = await client.post(
            "/auth/change-password",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "new_password": "another strong password 1",
                "totp_code": _code(secret),
            },
        )
        assert response.status_code == 200
    else:
        response = await client.post("/me/devices/revoke-all", headers=headers)
        assert response.status_code == 204
    async with db.SessionLocal() as session:
        assert len(list((await session.execute(select(WebauthnCredential))).scalars())) == 1


@pytest.mark.parametrize("endpoint", ["reset-password", "recover-account"])
async def test_reset_revokes_all_passkeys_and_old_credential_cannot_login(client, redis, endpoint):
    email = "pk-reset@example.com"
    reg = await _register(client, email)
    _, reset_token = await _factor(email, "passkey")
    if endpoint == "reset-password":
        response = await reset_password(client, reset_token, "another strong password 1")
        assert response.json()["held"] is True
        assert await _release() == 1  # its 72 hours pass
    else:
        response = await client.post(
            "/auth/recover-account",
            json={
                "new_password": "another strong password 1",
                "email": email,
                "recovery_code": reg["recovery_code"],
            },
        )
        assert response.status_code == 204, response.text
    async with db.SessionLocal() as session:
        assert list((await session.execute(select(WebauthnCredential))).scalars()) == []
        handle, _ = await passkeys.begin_authentication(
            session, redis, email, identity=ratelimit.ClientIdentity(None, "unavailable", False)
        )
    response = await client.post(
        "/auth/passkeys/login/complete", json={"handle": handle, "credential": {"id": "dGVzdA"}}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Could not sign in with that passkey. Try again."


async def test_pat_mint_requires_stepup_defaults_expiry_and_alerts(client, mail):
    reg = await _register(client, "pat-mint@example.com")
    headers = _auth(reg["access_token"])
    missing = await client.post("/me/api-tokens", json={"name": "integration"}, headers=headers)
    assert missing.status_code == 422
    wrong = await client.post(
        "/me/api-tokens", json={"name": "integration", "current_password": "wrong"}, headers=headers
    )
    assert wrong.status_code == 400
    created = await client.post(
        "/me/api-tokens",
        json={"name": "integration", "current_password": PASSWORD},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    expiry = datetime.fromisoformat(created.json()["expires_at"])
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    assert abs((expiry - datetime.now(UTC) - timedelta(days=90)).total_seconds()) < 10
    never = await client.post(
        "/me/api-tokens",
        json={"name": "long-lived integration", "current_password": PASSWORD, "expires_in": None},
        headers=headers,
    )
    assert never.status_code == 201 and never.json()["expires_at"] is None
    notices = await client.get(
        f"/families/{created.json()['family_id']}/notifications", headers=headers
    )
    assert notices.status_code == 200, notices.text
    assert len([n for n in notices.json() if n["kind"] == "security_api_token"]) == 2
    await mail.flush()
    assert len([m for m in mail.sent if "API token" in m["subject"]]) == 2
    async with db.SessionLocal() as session:
        notices = list(
            (
                await session.execute(
                    select(Notification).where(Notification.kind == "security_api_token")
                )
            ).scalars()
        )
        assert len(notices) == 2
        assert all(
            n.user_id and str(n.source_record_id) in {created.json()["id"], never.json()["id"]}
            for n in notices
        )


async def test_pat_bell_notice_is_hidden_from_co_members(client, *, mail):
    owner = await _register(client, "pat-notice-owner@example.com")
    created = await client.post(
        "/me/api-tokens",
        headers=_auth(owner["access_token"]),
        json={"name": "integration", "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    family_id = created.json()["family_id"]
    co_token = await _add_co_member(
        client,
        owner["access_token"],
        family_id,
        "pat-notice-member@example.com",
        "member",
        mail=mail,
    )
    path = f"/families/{family_id}/notifications"
    own_notices = (await client.get(path, headers=_auth(owner["access_token"]))).json()
    assert len([n for n in own_notices if n["kind"] == "security_api_token"]) == 1
    co_notices = (await client.get(path, headers=_auth(co_token))).json()
    assert not any(n["kind"] == "security_api_token" for n in co_notices)


async def test_pat_mint_requires_totp_and_is_rate_limited(client, redis):
    reg, secret, _, _ = await _enrolled(client)
    headers = _auth(reg["access_token"])
    body = {"name": "integration", "current_password": PASSWORD}
    missing = await client.post("/me/api-tokens", json=body, headers=headers)
    assert missing.status_code == 400
    for _ in range(FORM_FACTOR_TRIES):
        wrong = await client.post(
            "/me/api-tokens", json={**body, "totp_code": "wrong-code"}, headers=headers
        )
        assert wrong.status_code == 400
    capped = await client.post(
        "/me/api-tokens", json={**body, "totp_code": _code(secret)}, headers=headers
    )
    assert capped.status_code == 429


async def test_pat_mint_with_totp_succeeds(client):
    reg, secret, _, _ = await _enrolled(client)
    created = await client.post(
        "/me/api-tokens",
        headers=_auth(reg["access_token"]),
        json={"name": "integration", "current_password": PASSWORD, "totp_code": _code(secret)},
    )
    assert created.status_code == 201, created.text


@pytest.mark.parametrize("credential", ["pat", "passkey"])
async def test_credential_creation_rechecks_revoked_session_before_write(
    client, redis, monkeypatch, credential
):
    reg = await _register(client, "stale-credential@example.com")
    headers = _auth(reg["access_token"])
    if credential == "passkey":
        begin = await client.post(
            "/auth/passkeys/register/begin", headers=headers, json={"current_password": PASSWORD}
        )
        assert begin.status_code == 200
        monkeypatch.setattr(
            passkeys,
            "verify_registration_response",
            Mock(
                return_value=SimpleNamespace(
                    credential_id=b"test", credential_public_key=b"key", sign_count=0
                )
            ),
        )

    revoked = []

    async def revoked_current(
        request: Request,
        authorization: str = Header(default=""),
        session: AsyncSession = Depends(db.get_session),
    ):
        current = await get_current_user(request, authorization, session)
        if request.url.path != path:
            return current  # the password proof comes before the request under test
        async with db.SessionLocal() as other:
            user = await other.get(User, current.user.id)
            user.token_version += 1  # another request signed out / reset / changed email
            await other.commit()
        revoked.append(path)
        return current

    app.dependency_overrides[get_current_user] = revoked_current
    if credential == "pat":
        path, body = "/me/api-tokens", {"name": "integration", "current_password": PASSWORD}
    else:
        path, body = "/auth/passkeys/register/complete", {"credential": {}, "name": "Test key"}
    response = await client.post(path, headers=headers, json=body)
    assert response.status_code == 401, response.text
    assert revoked == [path]


async def test_pat_revoke_all_is_user_scoped_and_audits_empty_request(client):
    first = await _register(client, "pat-first@example.com")
    second = await _register(client, "pat-second@example.com")
    other = await client.post(
        "/me/api-tokens",
        headers=_auth(second["access_token"]),
        json={"name": "integration", "current_password": PASSWORD},
    )
    assert other.status_code == 201
    assert (
        await client.delete("/me/api-tokens", headers=_auth(first["access_token"]))
    ).status_code == 204
    assert (
        await client.get("/api/v1/whoami", headers=_auth(other.json()["token"]))
    ).status_code == 200
    assert any(
        r.action.value == "api_token_revoke"
        and r.reason == "revoked all 0 API tokens"
        and r.format_version == 1
        for r in await _audit_actions()
    )


async def test_pat_survives_sign_out_everywhere(client):
    reg = await _register(client, "pat-signout@example.com")
    headers = _auth(reg["access_token"])
    created = await client.post(
        "/me/api-tokens",
        headers=headers,
        json={"name": "integration", "current_password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    raw = created.json()["token"]
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 200
    assert (await client.get("/me", headers=headers)).status_code == 200

    response = await client.post("/me/devices/revoke-all", headers=headers)
    assert response.status_code == 204, response.text
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 200
    assert (await client.get("/me", headers=headers)).status_code == 401
    assert not any(r.action.value == "api_token_revoke" for r in await _audit_actions())
    async with db.SessionLocal() as session:
        token = (await session.execute(select(PersonalAccessToken))).scalar_one()
        assert str(token.id) == created.json()["id"]
        assert token.revoked_at is None


@pytest.mark.parametrize("endpoint", ["reset-password", "recover-account"])
async def test_password_reset_and_account_recovery_revoke_all_pats(client, endpoint):
    email = "pat-reset@example.com"
    reg = await _register(client, email)
    headers = _auth(reg["access_token"])
    tokens = []
    for n in range(2):
        created = await client.post(
            "/me/api-tokens",
            headers=headers,
            json={"name": f"integration {n}", "current_password": PASSWORD},
        )
        assert created.status_code == 201, created.text
        tokens.append(created.json())
        assert (
            await client.get("/api/v1/whoami", headers=_auth(tokens[-1]["token"]))
        ).status_code == 200

    if endpoint == "reset-password":
        _, reset_token = await _factor(email, "none")
        response = await reset_password(client, reset_token, "another strong password 1")
        assert response.json()["held"] is True
        assert await _release() == 1  # its 72 hours pass
    else:
        response = await client.post(
            "/auth/recover-account",
            json={
                "new_password": "another strong password 1",
                "email": email,
                "recovery_code": reg["recovery_code"],
            },
        )
        assert response.status_code == 204, response.text
    for token in tokens:
        assert (
            await client.get("/api/v1/whoami", headers=_auth(token["token"]))
        ).status_code == 401
    async with db.SessionLocal() as session:
        rows = list((await session.execute(select(PersonalAccessToken))).scalars())
        assert {str(row.id) for row in rows} == {token["id"] for token in tokens}
        assert all(row.revoked_at is not None for row in rows)
    assert any(
        row.action.value == "api_token_revoke"
        and row.reason == "revoked all 2 API tokens"
        and row.format_version == 1
        for row in await _audit_actions()
    )


@pytest.mark.parametrize("event", ["delete", "email", "verified_email"])
async def test_pat_revocation_events(client, mail, monkeypatch, event):
    email = "pat-revoke@example.com"
    reg = await _register(client, email)
    headers = _auth(reg["access_token"])
    tokens = []
    for n in range(2):
        response = await client.post(
            "/me/api-tokens",
            json={"name": f"integration {n}", "current_password": PASSWORD},
            headers=headers,
        )
        assert response.status_code == 201, response.text
        tokens.append(response.json()["token"])
    if event == "delete":
        response = await client.delete("/me/api-tokens", headers=headers)
    else:
        if event == "verified_email":
            monkeypatch.setattr(get_settings(), "email_verification", True)
        response = await client.post(
            "/auth/change-email",
            headers=headers,
            json={"new_email": "changed@example.com", "current_password": PASSWORD},
        )
        if event == "verified_email":
            assert response.status_code == 202, response.text
            await mail.flush()
            response = await client.post(
                "/auth/email/confirm",
                headers=headers,
                json={"code": mail.last_code("changed@example.com")},
            )
    assert response.status_code == 204, response.text
    for raw in tokens:
        assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 401
    assert any(
        r.action.value == "api_token_revoke"
        and r.reason == "revoked all 2 API tokens"
        and r.format_version == 1
        for r in await _audit_actions()
    )


@pytest.mark.parametrize("user_state", ["current", "revoked", "disabled", "inactive", "missing"])
async def test_twofa_missing_jti_is_expired_before_any_factor_check(
    client, redis, monkeypatch, user_state
):
    import jwt

    _, _, _, challenge = await _enrolled(client)
    payload = decode_token(challenge, expected_type="twofa")
    del payload["jti"]  # create_token always supplies one; build a genuine old signed fixture.
    if user_state == "missing":
        payload["sub"] = str(uuid.uuid4())
    elif user_state != "current":
        async with db.SessionLocal() as session:
            user = await session.get(User, uuid.UUID(payload["sub"]))
            if user_state == "revoked":
                user.token_version += 1
            elif user_state == "disabled":
                user.totp_enabled = False
            else:
                user.is_active = False
            await session.commit()
    settings = get_settings()
    legacy = jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm="HS256")
    checked = Mock()
    monkeypatch.setattr(auth_api, "check_factor", checked)
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": legacy, "code": "wrong-code"}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "challenge expired, sign in again"
    checked.assert_not_called()
    assert not any("2fa:failures:" in key for key in redis.values)


@pytest.mark.parametrize("failure", ["error", "stall"])
async def test_successful_factor_replay_store_outage_preserves_recovery_code(
    client, redis, monkeypatch, failure
):
    _, _, _, challenge = await _enrolled(client)
    recovery_code = "claim-outage-recovery"
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_recovery = json.dumps([hash_recovery_code(recovery_code)])
        await session.commit()
    evaluate = ratelimit._auth_eval

    async def fail_claim(store, script, keys, args):
        if script == ratelimit._AUTH_FINISH:
            if failure == "stall":
                await asyncio.Event().wait()
            raise ConnectionError("security storage unavailable")
        return await evaluate(store, script, keys, args)

    monkeypatch.setattr(ratelimit, "_auth_eval", fail_claim)
    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.02)
    response = await client.post(
        "/auth/2fa/verify", json={"challenge": challenge, "code": recovery_code}
    )
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert hash_recovery_code(recovery_code) in json.loads(user.totp_recovery)
    assert len([r for r in await _audit_actions() if r.action.value == "twofa_verify_failed"]) == 1


async def test_refreshed_orm_object_cannot_replace_authenticated_credential_version(
    client, monkeypatch
):
    from app.deps import CurrentUser

    await _register(client, "immutable-credential-version@example.com")
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        current = CurrentUser(user, Principal.user(str(user.id)))
        async with db.SessionLocal() as other:
            newer = await other.get(User, user.id)
            newer.token_version += 1
            await other.commit()
        await session.refresh(user)  # overwrites the ORM row, never CurrentUser's snapshot
        assert current.token_version != user.token_version
        with pytest.raises(HTTPException) as refused:
            await api_key.lock_credential_user(
                session, current.user_id, token_version=current.token_version
            )
        assert refused.value.status_code == 401


@pytest.mark.parametrize("mode,peers", [("unverified_proxy", []), ("caddy", ["127.0.0.2"])])
async def test_unavailable_network_keeps_login_account_budget(
    client, redis, monkeypatch, mode, peers, memory_auth_policy
):
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", peers)
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(peers), raising=False)
    for n in range(5):
        response = await client.post(
            "/auth/login",
            json={"email": "absent@example.com", "password": "wrong"},
            headers={"X-Forwarded-For": f"203.0.113.{n + 1}"},
        )
        assert response.status_code == 401
    response = await client.post(
        "/auth/login",
        json={"email": "absent@example.com", "password": "wrong"},
        headers={"X-Forwarded-For": "203.0.113.99"},
    )
    assert response.status_code == 429
    assert response.headers["Retry-After"]
    assert not memory_auth_policy.counters


@pytest.mark.parametrize(
    "source,ip,expected",
    [("unavailable", None, "IP unavailable"), ("caddy", "203.0.113.7", "IP 203.0.113.7")],
)
async def test_patient_and_operator_signin_mail_uses_the_whole_identity_line(
    monkeypatch, source, ip, expected
):
    from starlette.requests import Request

    from app.api import admin_auth

    identity = ratelimit.ClientIdentity(ip, source, ip is not None)
    monkeypatch.setattr(admin_auth, "client_identity", lambda request: identity)

    async def patient():
        await auth_api._send_signin_email(
            "owner@example.com",
            when="now",
            ip_line=ratelimit.identity_ip_line(identity),
            label="test device",
            secure_url="https://example.test/secure-account#token=t",
        )

    async def operator():
        admin_auth._spawn_security_email(
            Request({"type": "http", "headers": []}),
            "owner@example.com",
            subject="Sign-in",
            event="Someone signed in.",
        )
        await drain_spawned_emails(timeout=5)

    for module, send in ((auth_api, patient), (admin_auth, operator)):
        mailer = AsyncMock()
        monkeypatch.setattr(module, "send_email", mailer)
        await send()
        text = mailer.call_args.kwargs["text"]
        assert f"\n{expected}\n" in text
        assert "IP: None" not in text and "IP: IP unavailable" not in text


async def test_spawned_alert_captures_the_memoized_observation_before_request_ends(monkeypatch):
    from starlette.requests import Request

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    request = Request({"type": "http", "client": ("203.0.113.7", 1234), "headers": []})
    identity = ratelimit.client_identity(request)
    send = AsyncMock()
    monkeypatch.setattr(auth_api, "_send_signin_email", send)
    auth_api._spawn_signin_email(
        SimpleNamespace(email="owner@example.com", id="owner"), request, None, "rescue-token"
    )
    request.scope["client"] = ("198.51.100.99", 1234)
    await drain_spawned_emails(timeout=5)
    assert ratelimit.client_identity(request) is identity
    assert send.call_args.kwargs["ip_line"] == "IP 203.0.113.7"
