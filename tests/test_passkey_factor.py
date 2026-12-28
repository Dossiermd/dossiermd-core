"""A passkey is the second factor at password login.

Real routes on SQLite. Every way to mint a session from a password or a
mailed proof must honour the gate, so the owner lane (attempt grant) is covered here too.
"""

from __future__ import annotations

import secrets

import jwt
import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.passkey import WebauthnCredential
from app.security.tokens import create_token, decode_token
from app.services import ratelimit as limits
from tests.account_takeover_support import (
    PASSWORD,
    _register,
    account,
    add_passkey,
    assertions_verify,
    ceremony_store,  # noqa: F401
    enable_totp,
    enforced_mode,  # noqa: F401
    password_login,
)

EMAIL = "factor@example.com"
DEVICE = "factor-dev-0001"


async def _gated(client, mail=None) -> str:
    await _register(client, EMAIL, DEVICE)
    credential = await add_passkey(EMAIL, age_hours=48)
    reply = await password_login(client, EMAIL, device=DEVICE)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["passkey_required"] is True
    return credential, body["challenge"]


async def _complete(client, challenge: str, credential: str, *, handle: str | None = None):
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assert begin.status_code == 200, begin.text
    return await client.post(
        "/auth/passkey-factor/complete",
        json={
            "challenge": challenge,
            "handle": handle or begin.json()["handle"],
            "credential": {"id": credential},
        },
        headers={"X-Device-Id": DEVICE},
    )


@pytest.mark.foundation_redis
async def test_real_redis_passkey_factor_enforcement(client, real_auth_redis, monkeypatch):
    """The executed admission evidence for both routes (the reviewed regression node)."""
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import app

    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setattr(
        client._transport, "client", (f"2001:db8:{secrets.randbits(16):x}::7", 1234)
    )
    email = f"factor-{secrets.token_hex(8)}@example.com"
    await _register(client, email, DEVICE)
    credential = await add_passkey(email, age_hours=48)
    challenge = (await password_login(client, email, device=DEVICE)).json()["challenge"]
    assertions_verify(monkeypatch)
    done = await _complete(client, challenge, credential)
    assert done.status_code == 200, done.text
    identity = limits.ClientIdentity(client._transport.client[0], "direct", True)
    bucket = limits.network_bucket(identity)
    for purpose, path, body in (
        ("passkey_begin", "/auth/passkey-factor/begin", {"challenge": challenge}),
        (
            "factor",
            "/auth/passkey-factor/complete",
            {"challenge": challenge, "handle": "0" * 32, "credential": {"id": credential}},
        ),
    ):
        key = f"auth:v1:network:{purpose}:{bucket}"
        await real_auth_redis.set(key, limits.AUTH_POLICIES[purpose].network[0], ex=60)
        refused = await client.post(path, json=body)
        assert refused.status_code == 429, refused.text


async def test_a_correct_password_alone_mints_no_session(
    client,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
):
    _, challenge = await _gated(client)
    assert decode_token(challenge, expected_type="passkey_factor")["jti"]
    reply = await password_login(client, EMAIL, device=DEVICE)
    assert "access_token" not in reply.json() and "refresh_token" not in reply.json()
    assert not reply.headers.get_list("set-cookie")


async def test_a_wrong_password_learns_nothing_new(
    client,
    ceremony_store,  # noqa: F811
):
    await _gated(client)
    reply = await password_login(client, EMAIL, "not the password at all", device=DEVICE)
    assert reply.status_code == 401
    assert "passkey_required" not in reply.text


async def test_totp_account_is_unchanged(
    client,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
):
    await _register(client, EMAIL, DEVICE)
    await add_passkey(EMAIL, age_hours=48)
    await enable_totp(EMAIL, age_hours=48)
    body = (await password_login(client, EMAIL, device=DEVICE)).json()
    assert body["totp_required"] is True and "passkey_required" not in body
    assert decode_token(body["challenge"], expected_type="twofa")


async def test_passkey_sign_in_is_unchanged(
    client,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
    monkeypatch,
):
    await _register(client, EMAIL, DEVICE)
    credential = await add_passkey(EMAIL, age_hours=48)
    assertions_verify(monkeypatch)
    handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    reply = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": handle, "credential": {"id": credential}},
        headers={"X-Device-Id": DEVICE},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["access_token"]


async def test_the_assertion_finishes_the_shared_sign_in_tail(
    client,
    mail,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch)
    reply = await _complete(client, challenge, credential)
    assert reply.status_code == 200, reply.text
    token = reply.json()["access_token"]
    assert (await client.get("/me", headers={"Authorization": f"Bearer {token}"})).is_success
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(WebauthnCredential).where(WebauthnCredential.credential_id == credential)
        )
        logins = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == AuditAction.login, AuditLog.actor_id == str(user.id))
        )
        device = await session.scalar(select(UserDevice).where(UserDevice.user_id == user.id))
    assert stored.sign_count == 7 and stored.last_used_at is not None
    assert logins == 1 and device.client_device_id == DEVICE


async def test_options_list_only_this_account(
    client,
    ceremony_store,  # noqa: F811
):
    credential, challenge = await _gated(client)
    await _register(client, "other@example.com", "factor-dev-0002")
    await add_passkey("other@example.com", credential_id="b3RoZXI")
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assert begin.status_code == 200, begin.text
    listed = begin.json()["options"]["allowCredentials"]
    assert [item["id"] for item in listed] == [credential]


async def test_a_credential_of_another_account_is_a_failed_proof(
    client,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    _, challenge = await _gated(client)
    await _register(client, "other@example.com", "factor-dev-0002")
    foreign = await add_passkey("other@example.com")
    assertions_verify(monkeypatch)
    reply = await _complete(client, challenge, foreign)
    assert reply.status_code == 400


async def test_a_failure_counts_like_a_wrong_totp_code(
    client,
    memory_auth_policy,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch, ok=False)
    reply = await _complete(client, challenge, credential)
    assert reply.status_code == 400
    assert not reply.headers.get_list("set-cookie")
    jti = decode_token(challenge, expected_type="passkey_factor")["jti"]
    # The password step before it counted one attempt too.
    assert memory_auth_policy.failures[limits.auth_account_key(EMAIL)]["count"] == 2
    ceremony = memory_auth_policy.ceremonies[limits.auth_key("factor-jti", jti)]
    assert ceremony["misses"] == 1
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        audited = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == AuditAction.twofa_verify_failed,
                AuditLog.actor_id == str(user.id),
            )
        )
    assert audited == 1


async def test_the_fifth_miss_ends_the_challenge_and_alerts(
    client,
    mail,
    ceremony_store,  # noqa: F811
    memory_auth_policy,
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch, ok=False)
    for _ in range(5):
        memory_auth_policy.failures.clear()  # the waits between them have passed
        assert (await _complete(client, challenge, credential)).status_code == 400
    await mail.flush()
    assert any("wrong two-factor" in m["text"] for m in mail.to(EMAIL))
    assertions_verify(monkeypatch)
    late = await client.post(
        "/auth/passkey-factor/complete",
        json={"challenge": challenge, "handle": "0" * 32, "credential": {"id": credential}},
    )
    assert late.status_code == 429


async def test_a_challenge_is_single_use(
    client,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch)
    assert (await _complete(client, challenge, credential)).status_code == 200
    again = await client.post(
        "/auth/passkey-factor/complete",
        json={"challenge": challenge, "handle": "0" * 32, "credential": {"id": credential}},
    )
    assert again.status_code in (400, 429)
    assert "access_token" not in again.text


async def test_a_handle_is_bound_to_its_ceremony(
    client,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch)
    reply = await _complete(client, challenge, credential, handle=secrets.token_hex(16))
    assert reply.status_code == 400


async def test_a_login_ceremony_cannot_finish_a_factor_or_the_reverse(
    client,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    assertions_verify(monkeypatch)
    login = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    assert (await _complete(client, challenge, credential, handle=login)).status_code == 400
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    crossed = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": begin.json()["handle"], "credential": {"id": credential}},
    )
    assert crossed.status_code == 401


async def test_token_types_never_cross(
    client,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    user = await account(EMAIL)
    twofa = create_token(
        str(user.id), "twofa", token_version=user.token_version, jti=secrets.token_hex(16)
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(twofa, expected_type="passkey_factor")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(challenge, expected_type="twofa")
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": twofa})
    assert begin.status_code == 400
    complete = await client.post(
        "/auth/passkey-factor/complete",
        json={"challenge": twofa, "handle": "0" * 32, "credential": {"id": credential}},
    )
    assert complete.status_code == 400
    await enable_totp(EMAIL, age_hours=48)
    verify = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert verify.status_code == 400


async def test_a_challenge_dies_with_the_token_version(
    client,
    ceremony_store,  # noqa: F811
):
    _, challenge = await _gated(client)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        row = await session.get(type(user), user.id)
        row.token_version += 1
        await session.commit()
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assert begin.status_code == 400


async def test_an_account_that_gained_totp_cannot_use_the_challenge(
    client,
    ceremony_store,  # noqa: F811
    monkeypatch,
):
    credential, challenge = await _gated(client)
    await enable_totp(EMAIL, age_hours=0)
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assert begin.status_code == 400


async def test_the_attempt_grant_lane_honours_the_gate(
    client,
    mail,
    ceremony_store,  # noqa: F811
    enforced_mode,  # noqa: F811
    monkeypatch,
):
    """A mailed sign-in link admits a password attempt. It must not skip the passkey."""
    credential = None
    await _register(client, EMAIL, DEVICE)
    credential = await add_passkey(EMAIL, age_hours=48)
    assert (
        await client.post("/auth/signin-link/request", json={"email": EMAIL})
    ).status_code == 202
    await mail.flush()
    code = next(
        line.split(": ")[1] for line in mail.to(EMAIL)[-1]["text"].splitlines() if "code:" in line
    )
    nonce = secrets.token_urlsafe(32)
    exchanged = await client.post(
        "/auth/signin-link/exchange",
        json={"email": EMAIL, "code": code, "preauth_nonce": nonce, "stage": "primary"},
    )
    assert exchanged.status_code == 200, exchanged.text
    reply = await client.post(
        "/auth/login",
        json={
            "email": EMAIL,
            "password": PASSWORD,
            "attempt_grant": exchanged.json()["attempt_grant"],
            "preauth_nonce": nonce,
        },
        headers={"X-Device-Id": DEVICE},
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["passkey_required"] is True and "access_token" not in body
    assert decode_token(body["challenge"], expected_type="passkey_factor")["owner_attempt"] is True
    assertions_verify(monkeypatch)
    done = await _complete(client, body["challenge"], credential)
    assert done.status_code == 200, done.text
    assert done.json()["access_token"]
