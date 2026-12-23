# ruff: noqa: F811 -- pytest discovers the explicitly imported fixtures.
"""The new-device hold on sensitive changes. Real routes, both session modes."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db
from app.api.auth import _issue_tokens
from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.user import User
from app.services.device_hold import DEVICE_HOLD_MINUTES, _refusal_row_due
from tests.account_takeover_support import (
    PASSWORD,
    _auth,
    _register,
    account,
    add_passkey,
    enable_totp,
    enforced_mode,  # noqa: F401
    password_login,
    session_mode,  # noqa: F401
)

EMAIL = "held@example.com"
HOME = "home-device-001"
NEW = "new-device-0001"
PASS = {"current_password": PASSWORD}


async def _age_account(email: str = EMAIL) -> None:
    user = await account(email)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(created_at=datetime.now(UTC) - timedelta(days=30))
        )
        await session.commit()


async def _age_device(device: str, *, minutes: float) -> None:
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(UserDevice)
            .where(UserDevice.user_id == user.id, UserDevice.client_device_id == device)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=minutes))
        )
        await session.commit()


async def _sign_in(client, device: str = NEW) -> str:
    reply = await password_login(client, EMAIL, device=device)
    assert reply.status_code == 200, reply.text
    return reply.json()["access_token"]


async def _new_device_session(client) -> str:
    """A month-old account, signing in on a device first seen just now."""
    await _register(client, EMAIL, HOME)
    await _age_account()
    return await _sign_in(client)


async def _refusals() -> list[AuditLog]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.security_hold_refused)
            )
        )


async def _call(client, token: str, method: str, path: str, body: dict):
    return await client.request(
        method, path, json=body, headers={**_auth(token), "X-Device-Id": NEW}
    )


def _assert_held(reply) -> None:
    assert reply.status_code == 403, reply.text
    detail = reply.json()["detail"]
    assert detail.keys() == {"code", "message", "retry_after_seconds"}
    assert detail["code"] == "security_hold"
    assert detail["message"].startswith("For your safety, this change is available ")
    assert detail["message"].endswith(" minutes after signing in on a new device.")
    assert 0 < detail["retry_after_seconds"] <= DEVICE_HOLD_MINUTES * 60


def _held_routes(family_id: str, passkey_id: str) -> list[tuple[str, str, dict]]:
    return [
        ("POST", "/auth/change-email", {"new_email": "moved@example.com", **PASS}),
        ("POST", "/auth/2fa/setup", PASS),
        ("POST", "/auth/2fa/disable", {"code": "000000", **PASS}),
        ("POST", "/auth/2fa/enable", {"code": "000000", **PASS}),
        ("POST", "/auth/passkeys/register/begin", PASS),
        ("DELETE", f"/auth/passkeys/{passkey_id}", PASS),
        ("POST", "/me/api-tokens", {"name": "held", **PASS}),
        ("POST", f"/units/{family_id}/recovery-phrase", {"password": PASSWORD}),
        ("POST", "/auth/strict-tno", {"family_id": family_id, "strict_tno": True}),
        ("POST", f"/me/devices/{uuid.uuid4()}/revoke", {}),
        ("POST", "/me/devices/revoke-all", {}),
    ]


async def test_every_listed_route_refuses_a_new_device(client, session_mode):
    token = await _new_device_session(client)
    await enable_totp(EMAIL, age_hours=48)  # makes /2fa/enable the recovery-code reissue
    me = (await client.get("/me", headers=_auth(token))).json()
    routes = _held_routes(me["units"][0]["id"], str(uuid.uuid4()))

    for method, path, body in routes:
        _assert_held(await _call(client, token, method, path, body))

    refusals = await _refusals()
    assert len(refusals) == 1  # one row a minute however many routes were tried
    user = await account(EMAIL)
    assert {row.actor_id for row in refusals} == {str(user.id)}
    assert {row.actor_type for row in refusals} == {ActorType.user}
    assert all(row.retention_class == "security" and row.ip == "127.0.0.1" for row in refusals)


async def test_a_refusal_changes_nothing_and_keeps_the_session(client, session_mode):
    token = await _new_device_session(client)
    before = await account(EMAIL)
    _assert_held(
        await _call(
            client, token, "POST", "/auth/change-email", {"new_email": "m@example.com", **PASS}
        )
    )
    after = await account(EMAIL)
    assert after.email == before.email and after.token_version == before.token_version
    reply = await client.get("/me", headers={**_auth(token), "X-Device-Id": NEW})
    assert reply.status_code == 200
    assert "www-authenticate" not in {key.lower() for key in reply.headers}


async def test_a_settled_device_is_not_held(client, session_mode):
    token = await _new_device_session(client)
    await _age_device(NEW, minutes=DEVICE_HOLD_MINUTES + 1)
    reply = await _call(client, token, "POST", "/auth/2fa/setup", PASS)
    assert reply.status_code == 200, reply.text
    assert await _refusals() == []


async def test_the_registering_install_is_not_held(client, session_mode):
    await _register(client, EMAIL, HOME)
    token = await _sign_in(client, HOME)
    reply = await _call(client, token, "POST", "/auth/2fa/setup", PASS)
    assert reply.status_code == 200, reply.text


async def test_a_second_device_inside_the_accounts_first_hour_is_not_held(client, session_mode):
    await _register(client, EMAIL, HOME)
    token = await _sign_in(client)
    reply = await _call(client, token, "POST", "/auth/2fa/setup", PASS)
    assert reply.status_code == 200, reply.text


async def test_a_legacy_token_with_no_device_is_not_held(client):
    await _register(client, EMAIL, HOME)
    await _age_account()
    token = _issue_tokens(await account(EMAIL)).access_token  # as minted before devices existed
    reply = await client.post("/auth/2fa/setup", json=PASS, headers=_auth(token))
    assert reply.status_code == 200, reply.text
    assert await _refusals() == []


async def test_dropping_the_device_header_does_not_dodge_the_hold(client, session_mode):
    await _register(client, EMAIL, HOME)
    await _age_account()
    reply = await client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    token = reply.json()["access_token"]
    _assert_held(await client.post("/auth/2fa/setup", json=PASS, headers=_auth(token)))


async def test_a_refused_session_writes_one_row_a_minute(client):
    token = await _new_device_session(client)
    for _ in range(5):
        _assert_held(await _call(client, token, "POST", "/auth/2fa/setup", PASS))
    assert len(await _refusals()) == 1

    async with db.SessionLocal() as session:
        await session.execute(
            update(AuditLog)
            .where(AuditLog.action == AuditAction.security_hold_refused)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=2))
        )
        await session.commit()
    _assert_held(await _call(client, token, "POST", "/auth/2fa/setup", PASS))
    assert len(await _refusals()) == 2


@pytest.mark.parametrize(
    "age_minutes,minutes",
    [(0, 60), (29.5, 31), (30.5, 30), (59.5, 1)],
)
async def test_the_message_rounds_minutes_up(client, age_minutes, minutes):
    token = await _new_device_session(client)
    await _age_device(NEW, minutes=age_minutes)
    reply = await _call(client, token, "POST", "/auth/2fa/setup", PASS)
    detail = reply.json()["detail"]
    noun = "minute" if minutes == 1 else "minutes"
    assert detail["message"] == (
        f"For your safety, this change is available {minutes} {noun} after "
        "signing in on a new device."
    )
    assert (minutes - 1) * 60 < detail["retry_after_seconds"] <= minutes * 60


async def test_change_password_is_not_held(client, session_mode):
    token = await _new_device_session(client)
    reply = await _call(
        client,
        token,
        "POST",
        "/auth/change-password",
        {"current_password": PASSWORD, "new_password": "a brand new passphrase 123"},
    )
    assert reply.status_code in (200, 204), reply.text
    assert await _refusals() == []


async def test_first_enrolment_is_held_at_setup_not_at_enable(client):
    token = await _new_device_session(client)
    reply = await _call(client, token, "POST", "/auth/2fa/enable", {"code": "000000", **PASS})
    assert reply.status_code != 403, reply.text
    assert await _refusals() == []


async def test_the_refusal_comes_before_the_password_check(client, monkeypatch):
    token = await _new_device_session(client)

    async def must_not_run(*_, **__):
        raise AssertionError("the KDF ran before the hold")

    monkeypatch.setattr("app.api.auth.prepare_reauth", must_not_run)
    _assert_held(await _call(client, token, "POST", "/auth/2fa/setup", PASS))


async def test_a_wrong_password_on_a_new_device_learns_nothing(client):
    token = await _new_device_session(client)
    _assert_held(
        await _call(client, token, "POST", "/auth/2fa/setup", {"current_password": "wrong"})
    )


async def test_a_revoked_device_signing_in_again_is_new(client, session_mode):
    await _register(client, EMAIL, HOME)
    await _age_account()
    await _sign_in(client)
    await _age_device(NEW, minutes=60 * 24)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(UserDevice)
            .where(UserDevice.user_id == user.id, UserDevice.client_device_id == NEW)
            .values(revoked_at=datetime.now(UTC))
        )
        await session.commit()
    token = await _sign_in(client)
    _assert_held(await _call(client, token, "POST", "/auth/2fa/setup", PASS))


async def test_the_registering_install_is_held_once_revoked_and_back(client, session_mode):
    await _register(client, EMAIL, HOME)
    await _age_account()
    await _age_device(HOME, minutes=60 * 24 * 30)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(
            update(UserDevice)
            .where(UserDevice.user_id == user.id, UserDevice.client_device_id == HOME)
            .values(revoked_at=datetime.now(UTC))
        )
        await session.commit()
    token = await _sign_in(client, HOME)
    _assert_held(await _call(client, token, "POST", "/auth/2fa/setup", PASS))


async def test_a_real_passkey_delete_is_held_on_the_real_route(client, session_mode):
    token = await _new_device_session(client)
    await add_passkey(EMAIL, age_hours=48)
    async with db.SessionLocal() as session:
        from app.models.passkey import WebauthnCredential

        passkey_id = await session.scalar(select(WebauthnCredential.id))
        total = await session.scalar(select(func.count()).select_from(WebauthnCredential))
    _assert_held(await _call(client, token, "DELETE", f"/auth/passkeys/{passkey_id}", PASS))
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(WebauthnCredential)) == total


def test_every_held_route_documents_the_refusal():
    from app.main import app
    from app.services.retry_errors import SecurityHoldError

    held = {
        ("POST", "/auth/change-email"),
        ("POST", "/auth/2fa/setup"),
        ("POST", "/auth/2fa/disable"),
        ("POST", "/auth/2fa/enable"),
        ("POST", "/auth/passkeys/register/begin"),
        ("DELETE", "/auth/passkeys/{passkey_id}"),
        ("POST", "/me/api-tokens"),
        ("POST", "/units/{family_id}/recovery-phrase"),
        ("POST", "/auth/strict-tno"),
    }
    schema = app.openapi()
    for method, path in held:
        documented = str(schema["paths"][path][method.lower()]["responses"]["403"])
        assert SecurityHoldError.__name__ in documented, path


async def test_the_demo_account_stays_denied_by_its_own_rule(client, monkeypatch):
    await _register(client, EMAIL, HOME)
    token = await _sign_in(client, HOME)
    user = await account(EMAIL)
    async with db.SessionLocal() as session:
        await session.execute(update(User).where(User.id == user.id).values(is_demo=True))
        await session.commit()
    reply = await _call(client, token, "POST", "/auth/2fa/setup", PASS)
    assert reply.status_code == 403
    assert reply.json()["detail"] == "the demo account is read-only"


async def test_a_new_device_cannot_sign_out_the_owner_but_can_sign_itself_out(client, session_mode):
    token = await _new_device_session(client)
    headers = {**_auth(token), "X-Device-Id": NEW}
    devices = (await client.get("/me/devices", headers=headers)).json()
    home = next(d["id"] for d in devices if not d["current"])
    mine = next(d["id"] for d in devices if d["current"])

    _assert_held(await client.post(f"/me/devices/{home}/revoke", headers=headers))
    _assert_held(await client.post("/me/devices/revoke-all", headers=headers))
    async with db.SessionLocal() as session:
        live = await session.scalar(
            select(func.count()).select_from(UserDevice).where(UserDevice.revoked_at.is_(None))
        )
    assert live == 2  # the owner's device was never touched

    signed_out = await client.post(f"/me/devices/{mine}/revoke", headers=headers)
    assert signed_out.status_code == 204, signed_out.text


@pytest.mark.pg
async def test_refusals_at_the_same_moment_write_one_row():
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("DM_TEST_DATABASE_URL not supplied")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    actor, now = str(uuid.uuid4()), datetime.now(UTC)
    try:
        async with sessions() as first, sessions() as second:
            assert await _refusal_row_due(first, actor, now)
            assert not await _refusal_row_due(second, actor, now)  # the first is still writing
            assert await _refusal_row_due(second, str(uuid.uuid4()), now)  # another account
            await second.rollback()
            await record_audit(
                first,
                actor_type=ActorType.user,
                actor_id=actor,
                action=AuditAction.security_hold_refused,
            )
            await first.commit()
            assert not await _refusal_row_due(second, actor, now)  # recorded
    finally:
        async with sessions() as session:
            await session.execute(delete(AuditLog).where(AuditLog.actor_id == actor))
            await session.commit()
        await engine.dispose()
