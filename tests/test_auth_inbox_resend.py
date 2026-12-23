"""Seven-day inbox evidence can send fresh mail, never revive expired authority."""

import re
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

import app.db as db
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.user import User
from app.services import email_budgets, ratelimit
from tests.capability_client import reset_password
from tests.test_auth_owner_lane import EMAIL, exchanged, issued, link_exchange
from tests.test_devices import PASSWORD, _register

pytestmark = pytest.mark.asyncio


def clear_mail_coalescing():
    store = email_budgets._console_store
    store.values = {k: v for k, v in store.values.items() if not k.endswith(":coalesce")}


@pytest.mark.parametrize("alias", ["signin_token", "signin_code", "reset_token"])
async def test_expired_mail_sends_fresh_reset_without_reviving_old_authority(
    client, mail, memory_auth_policy, monkeypatch, alias
):
    await _register(client, EMAIL)
    if alias == "reset_token":
        response = await client.post("/auth/request-reset", json={"email": EMAIL})
        assert response.status_code == 204
        await mail.flush()
        old = re.search(r"/reset[?#]token=([^\s&]+)", mail.sent[-1]["text"])[1]
        evidence = {"prior_mail_token": old}
    else:
        token, code = await issued(client, mail)
        evidence = (
            {"prior_mail_token": token} if alias == "signin_token" else {"prior_signin_code": code}
        )
    memory_auth_policy.advance(1801)
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetAuthority).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
        )
        await session.commit()
    clear_mail_coalescing()
    mail.sent.clear()
    with monkeypatch.context() as patch:
        patch.setattr(
            ratelimit,
            "network_guess_admit",
            AsyncMock(side_effect=AssertionError("inbox used guesses")),
        )
        response = await client.post("/auth/request-reset", json={"email": EMAIL, **evidence})
    assert response.status_code == 204, response.text
    await mail.flush()
    assert any("Reset your" in m["subject"] for m in mail.sent)
    if alias != "reset_token":
        # The superseded mailed link no longer opens.
        expired = await link_exchange(client, token)
        assert expired.status_code == 404
        assert expired.json() == {"detail": {"code": "capability_unavailable"}}
    if alias == "reset_token":
        expired = await reset_password(client, old, PASSWORD)
        assert expired.status_code == 404
    fresh = re.search(
        r"/reset[?#]token=([^\s&]+)",
        next(m["text"] for m in mail.sent if "Reset your" in m["subject"]),
    )[1]
    done = await reset_password(client, fresh, "a replacement password safe for testing")
    assert done.status_code == 204, done.text
    if alias == "reset_token":
        assert old != fresh
        expired = await reset_password(client, old, PASSWORD)
        assert expired.status_code == 404


@pytest.mark.parametrize(
    "change", ["address", "epoch", "expiry", "unknown", "demo", "inactive", "wrong-purpose"]
)
async def test_invalid_evidence_never_spends_protected_mail(
    client, mail, memory_auth_policy, change
):
    await _register(client, EMAIL)
    token, _ = await issued(client, mail)
    email = EMAIL
    if change == "address":
        email = "wrong-inbox@example.com"
    elif change == "unknown":
        token = secrets.token_urlsafe(32)
    elif change == "expiry":
        memory_auth_policy.advance(604801)
    elif change == "wrong-purpose":
        from app.security.tokens import create_token

        token = create_token(str(__import__("uuid").uuid4()), "reset", token_version=0)
    else:
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == EMAIL))
            if change == "epoch":
                user.token_version += 1
            elif change == "demo":
                user.is_demo = True
            else:
                user.is_active = False
            await session.commit()
    clear_mail_coalescing()
    mail.sent.clear()
    response = await client.post(
        "/auth/request-reset", json={"email": email, "prior_mail_token": token}
    )
    assert response.status_code == 204, response.text
    await mail.flush()
    assert not mail.sent
    assert not any(":inbox_reset:" in key for key in email_budgets._console_store.values)


async def test_reset_resend_does_not_consume_grant_or_replace_live_links(
    client, mail, memory_auth_policy
):
    await _register(client, EMAIL)
    token, code = await issued(client, mail)
    proof = await exchanged(client, token)
    memory_auth_policy.advance(61)
    clear_mail_coalescing()
    response = await client.post(
        "/auth/request-reset", json={"email": EMAIL, "prior_signin_code": code}
    )
    assert response.status_code == 204, response.text
    login = await client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD, **proof})
    assert login.status_code == 200, login.text


async def test_reset_evidence_fields_are_exclusive_and_bounded(client):
    for fields in (
        {"prior_mail_token": "x", "prior_signin_code": "x"},
        {"prior_mail_token": "x" * 4097},
        {"prior_signin_code": "x" * 65},
    ):
        response = await client.post("/auth/request-reset", json={"email": EMAIL, **fields})
        assert response.status_code == 422, response.text


async def test_a_signed_reset_token_without_its_stored_row_opens_nothing(client, mail):
    from app.api.auth import _pw_fingerprint
    from app.security.tokens import create_token

    await _register(client, EMAIL)
    response = await client.post("/auth/request-reset", json={"email": EMAIL})
    assert response.status_code == 204
    await mail.flush()
    token = re.search(r"/reset[?#]token=([^\s&]+)", mail.sent[-1]["text"])[1]
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        unrecorded = create_token(
            str(user.id), "reset", token_version=0, pwf=_pw_fingerprint(user.password_hash)
        )
        await session.commit()
    refused = await reset_password(client, unrecorded, "replacement password phrase in tests")
    assert refused.status_code == 404, refused.text
    done = await reset_password(client, token, "replacement password phrase in tests")
    assert done.status_code == 204, done.text


async def test_reset_and_signin_share_coalescing_but_inbox_has_its_own_pool(
    client, mail, memory_auth_policy
):
    await _register(client, EMAIL)
    token, _ = await issued(client, mail)
    before = len(mail.sent)
    response = await client.post(
        "/auth/request-reset", json={"email": EMAIL, "prior_mail_token": token}
    )
    assert response.status_code == 204
    await mail.flush()
    assert len(mail.sent) == before
    clear_mail_coalescing()
    memory_auth_policy.advance(61)
    # The six anonymous allocations have all been spent. Protected mail still sends.
    for key, (_, expiry) in list(email_budgets._console_store.values.items()):
        if ":partition:" in key and ":access:" in key:
            email_budgets._console_store.values[key] = (6, expiry)
    response = await client.post(
        "/auth/request-reset", json={"email": EMAIL, "prior_mail_token": token}
    )
    assert response.status_code == 204
    await mail.flush()
    assert len(mail.sent) == before + 1


async def test_random_resend_evidence_pays_network_before_account_lookup(
    memory_auth_policy, monkeypatch
):
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.api import auth
    from app.schemas import RequestResetRequest

    session = AsyncMock()
    session.scalar.side_effect = AssertionError("random evidence reached account lookup")
    monkeypatch.setattr(
        ratelimit,
        "network_guess_admit",
        AsyncMock(side_effect=HTTPException(429, "paced", headers={"Retry-After": "60"})),
    )
    with pytest.raises(HTTPException) as caught:
        await auth.request_password_reset(
            RequestResetRequest(email=EMAIL, prior_mail_token=secrets.token_urlsafe(32)),
            Request({"type": "http", "headers": []}),
            session,
            None,
        )
    assert caught.value.status_code == 429
    session.scalar.assert_not_called()


@pytest.mark.foundation_redis
async def test_real_redis_reserved_inbox_pool_survives_other_partition_exhaustion(
    real_auth_redis, monkeypatch
):
    import asyncio
    import uuid

    from fastapi import HTTPException

    from app.services import auth_links
    from app.services import email_budgets as budgets

    email = f"inbox-{uuid.uuid4().hex}@example.com"
    user = User(
        id=uuid.uuid4(),
        email=email,
        password_hash="synthetic",
        token_version=0,
        is_active=True,
        is_demo=False,
        totp_enabled=False,
    )
    now = int((await real_auth_redis.time())[0])
    token = secrets.token_urlsafe(32)
    await auth_links.record_reset_mail(
        real_auth_redis, user=user, token=token, auth_expires_at=now - 1
    )
    evidence = await auth_links.verify_resend_evidence(
        real_auth_redis,
        email=email,
        credential_epoch=auth_links.auth_credential_epoch(user),
        email_epoch=auth_links.auth_email_epoch(email),
        prior_mail_token=token,
    )
    assert evidence is not None
    recipient = budgets.opaque_id(email)
    # Saturate exactly the three other isolated daily partitions in the real store.
    for partition, count in (("ordinary", 54), ("access", 6), ("security", 30)):
        await real_auth_redis.set(
            f"mail:{{outbound}}:partition:{recipient}:{partition}:86400:{now // 86400}",
            count,
            ex=86400,
        )

    async def budget_eval(keys, args):
        state, wait = await real_auth_redis.eval(budgets._EVENT, len(keys), *keys, *args)
        return state.decode(), int(wait)

    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(budgets, "_eval", budget_eval)

    async def reserve():
        try:
            return await auth_links.reserve_inbox_reset(evidence, dedupe_id=uuid.uuid4().hex)
        except HTTPException as exc:
            assert exc.status_code == 429
            return None

    reservations = await asyncio.gather(*(reserve() for _ in range(8)))
    assert sum(r is not None for r in reservations) == 1  # Same-inbox 60s coalescing is atomic.
    assert (
        await real_auth_redis.get(
            f"mail:{{outbound}}:partition:{recipient}:inbox_reset:86400:{now // 86400}"
        )
        == b"1"
    )
    assert (
        await auth_links._lookup(real_auth_redis, token=token, live=True, purpose="reset") is None
    )


async def test_reset_request_remains_uniform_when_account_closes_before_final_fence(
    client, mail, monkeypatch
):
    from app.services import auth_links

    await _register(client, EMAIL)
    record = auth_links.record_reset_mail

    async def close_after_record(*args, **kwargs):
        result = await record(*args, **kwargs)
        async with db.SessionLocal() as session:
            user = await session.scalar(select(User).where(User.email == EMAIL))
            user.is_active = False
            await session.commit()
        return result

    monkeypatch.setattr(auth_links, "record_reset_mail", close_after_record)
    response = await client.post("/auth/request-reset", json={"email": EMAIL})
    assert response.status_code == 204, response.text
    await mail.flush()
    assert not any("Reset your" in message["subject"] for message in mail.sent)
