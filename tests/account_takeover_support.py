"""Shared moves for the account-takeover suites."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import db
from app.deps import get_redis
from app.main import app
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.services import account_rescue as rescue
from app.services import passkeys
from tests.capability_client import reset_password
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_auth_step_up import MemoryRedis
from tests.test_session_enforcement_http import (
    _auth,
    enforced_mode,  # noqa: F401
)

__all__ = ["PASSWORD", "_auth", "_register", "enforced_mode"]

NEW_PASSWORD = "a brand new passphrase 123"
RESCUE_LINK = re.compile(r"/secure-account#token=([A-Za-z0-9_\-]+)")
RESET_LINK = re.compile(r"/reset[?#]token=([^\s&]+)")


@pytest.fixture
def ceremony_store(client):
    """A store that holds passkey ceremonies, for the routes that need more than admission."""
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


def assertions_verify(monkeypatch, *, ok: bool = True) -> Mock:
    from webauthn.helpers.exceptions import InvalidAuthenticationResponse

    verifier = (
        Mock(return_value=SimpleNamespace(new_sign_count=7))
        if ok
        else Mock(side_effect=InvalidAuthenticationResponse("bad signature"))
    )
    monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    return verifier


async def account(email: str) -> User:
    async with db.SessionLocal() as session:
        return (await session.scalars(select(User).where(User.email == email))).one()


async def add_passkey(email: str, *, age_hours: float = 0, credential_id: str | None = None) -> str:
    """A stored credential, created ``age_hours`` ago. Returns its credential id."""
    user = await account(email)
    credential = credential_id or uuid4().hex
    async with db.SessionLocal() as session:
        session.add(
            WebauthnCredential(
                user_id=user.id,
                credential_id=credential,
                public_key=b"key",
                sign_count=0,
                created_at=datetime.now(UTC) - timedelta(hours=age_hours),
            )
        )
        await session.commit()
    return credential


async def passkey_ids(email: str) -> set[str]:
    user = await account(email)
    async with db.SessionLocal() as session:
        return set(
            await session.scalars(
                select(WebauthnCredential.credential_id).where(
                    WebauthnCredential.user_id == user.id
                )
            )
        )


async def enable_totp(email: str, *, age_hours: float | None = None) -> None:
    """TOTP on. ``age_hours`` None is an enrolment older than the column: no date."""
    user = await account(email)
    async with db.SessionLocal() as session:
        row = await session.get(User, user.id)
        row.totp_enabled = True
        row.totp_secret = "A" * 32  # noqa: S105 - a fixture, not a credential
        row.totp_enabled_at = (
            None if age_hours is None else datetime.now(UTC) - timedelta(hours=age_hours)
        )
        await session.commit()


async def rescue_token(session, user, purpose: str, **kwargs) -> str:
    """A live link as its mail would carry it. The caller commits."""
    link = await rescue.issue_rescue_link(session, user, purpose, **kwargs)
    return await rescue.renew_rescue_token(session, link.id)


async def rescue_token_for(mail, email: str) -> str:
    await mail.flush()
    for message in reversed(mail.to(email)):
        hit = RESCUE_LINK.search(message["text"])
        if hit:
            return hit.group(1)
    raise AssertionError("no rescue link was mailed")


async def reset_token_for(client, mail, email: str) -> str:
    reply = await client.post("/auth/request-reset", json={"email": email})
    assert reply.status_code == 204, reply.text
    await mail.flush()
    for message in reversed(mail.to(email)):
        hit = RESET_LINK.search(message["text"])
        if hit:
            return hit.group(1)
    raise AssertionError("no reset link was mailed")


async def reset(client, token: str, password: str = NEW_PASSWORD):
    return await reset_password(client, token, password)


async def password_login(client, email: str, password: str = PASSWORD, *, device: str = "dev-one1"):
    return await client.post(
        "/auth/login", json={"email": email, "password": password}, headers={"X-Device-Id": device}
    )
