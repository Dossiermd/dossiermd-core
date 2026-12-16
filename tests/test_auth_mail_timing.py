"""Account existence must not change awaited work before a mail request returns."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.api import auth
from app.models.user import User
from app.schemas import RequestResetRequest, SigninLinkRequest
from app.services import auth_links


@pytest.mark.parametrize("kind", ["reset", "signin"])
async def test_known_and_unknown_mail_requests_await_the_same_operations(monkeypatch, kind):
    module = auth if kind == "reset" else auth_links
    operations = []
    pending = []
    user = User(
        id=uuid4(),
        email="known@example.com",
        password_hash="synthetic",
        token_version=0,
        is_active=True,
        is_demo=False,
        totp_enabled=False,
    )

    def operation(name, result=None):
        async def run(*args, **kwargs):
            operations.append(name)
            return result

        return run

    session = AsyncMock()
    session.commit.side_effect = operation("commit")
    reservation = SimpleNamespace(intent=object())
    monkeypatch.setattr(auth, "admit_request", operation("admission"))
    monkeypatch.setattr(
        module,
        "reserve_auth_email" if kind == "reset" else "reserve_email",
        operation("mail-budget", reservation),
    )
    monkeypatch.setattr(auth_links, "record_reset_mail", operation("reset-reference", object()))
    monkeypatch.setattr(auth_links, "store_signin_authority", operation("signin-authority", "id"))
    monkeypatch.setattr(auth, "lock_credential_user", operation("credential-lock", user))
    monkeypatch.setattr(auth, "spawn_email", lambda coro, **kwargs: pending.append(coro))
    sequences = []
    try:
        for result in (user, None):
            operations.clear()
            session.scalar.side_effect = operation("account-lookup", result)
            if kind == "reset":
                await auth.request_password_reset(
                    RequestResetRequest(email="known@example.com"),
                    Request({"type": "http", "headers": []}),
                    session,
                    None,
                )
            else:
                await auth.signin_link_request(
                    SigninLinkRequest(email="known@example.com"),
                    Request({"type": "http", "headers": []}),
                    session,
                    None,
                )
            sequences.append(list(operations))
        assert sequences[0] == sequences[1]
        # A reset request also commits its one ``password_reset_requested`` audit row (spec
        # 2026-11-06 section 4), on the known and unknown paths alike.
        audit = ["commit"] if kind == "reset" else []
        assert sequences[0] == ["admission"] + ["mail-budget", "account-lookup"] + audit
        assert len(pending) == 1
    finally:
        for coro in pending:
            coro.close()


async def test_signin_mail_starts_with_a_fresh_store_deadline(monkeypatch):
    import asyncio

    from app.schemas import SigninLinkRequest
    from app.services import ratelimit

    user = User(
        id=uuid4(),
        email="known@example.com",
        password_hash="synthetic",
        token_version=0,
        is_active=True,
        is_demo=False,
        totp_enabled=False,
    )
    session = AsyncMock()
    session.scalar.return_value = user
    monkeypatch.setattr(auth, "admit_request", AsyncMock())
    monkeypatch.setattr(
        auth_links, "reserve_email", AsyncMock(return_value=SimpleNamespace(intent=object()))
    )
    store = AsyncMock(return_value="authority")
    send = AsyncMock()
    monkeypatch.setattr(auth_links, "store_signin_authority", store)
    monkeypatch.setattr(auth_links, "send_email", send)
    tasks = []

    def spawn(coro, **kwargs):
        async def run_after_response():
            # Deterministically model a queued task starting after its inherited deadline.
            if ratelimit._AUTH_DEADLINE.get() is not None:
                ratelimit._AUTH_DEADLINE.set(asyncio.get_running_loop().time() - 1)
            await coro

        tasks.append(asyncio.create_task(run_after_response()))

    monkeypatch.setattr(auth, "spawn_email", spawn)
    await auth.signin_link_request(
        SigninLinkRequest(email=user.email),
        Request({"type": "http", "headers": []}),
        session,
        None,
    )
    await asyncio.gather(*tasks)
    store.assert_awaited_once()
    send.assert_awaited_once()
