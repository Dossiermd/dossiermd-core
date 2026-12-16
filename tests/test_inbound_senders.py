# tests/test_inbound_senders.py
"""Email in: trusted senders and the confirmation link."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import re
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text, update

import app.db as _db
from app.api import inbound_senders as inbound_senders_api
from app.config import get_settings
from app.db import get_session
from app.deps import get_redis
from app.main import app as fastapi_app
from app.models.audit import AuditAction, AuditLog
from app.models.inbound_mail import InboundAddress, TrustedSender, TrustedSenderOrigin
from app.models.user import User
from app.security.principal import Principal
from app.services.email import ConsoleEmailSender, EmailSender, drain_spawned_emails
from app.services.inbound_mail import senders
from app.services.share_link import hash_token
from tests.capability_client import confirm_sender, handle_headers
from tests.capability_helpers import HandleStore
from tests.test_inbound_foundation import (
    FakeRedis,
    auth_header,
    consent_body,
    enable_email_in,
    register,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address", ["x" * 330 + "@example.com", "not-an-address"], ids=["oversized", "invalid"]
)
async def test_accepted_sender_validates_before_any_database_access(client, address):
    ctx = await register(client, "sender-validation@example.com")
    async with _db.SessionLocal() as session:
        statements = []
        from sqlalchemy import event

        def observe(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(session.bind.sync_engine, "before_cursor_execute", observe)
        try:
            with pytest.raises(HTTPException) as caught:
                await senders.add_accepted_sender(
                    session,
                    user_id=uuid.UUID(ctx["user_id"]),
                    address=address,
                    principal=Principal.user(ctx["user_id"]),
                )
            assert caught.value.status_code == 422
            assert address not in str(caught.value.detail)
            assert statements == []
            assert not session.new and not session.dirty
        finally:
            event.remove(session.bind.sync_engine, "before_cursor_execute", observe)


class CaptureSender(EmailSender):
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append((to, subject, text))


@pytest.fixture
def outbox(monkeypatch) -> CaptureSender:
    sender = CaptureSender()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: sender)
    return sender


UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


def _token(text: str) -> str:
    match = re.search(r"confirm-sender#token=([A-Za-z0-9_-]+)", text)
    assert match, text
    return match.group(1)


async def _setup_sender_binding(client, token):
    """Explicitly accept policy via the service; isolate sender tests from login seeding."""
    from app.schemas.inbound_mail import InboundProcessorConsent
    from app.security.tokens import decode_token
    from app.services.inbound_mail.addresses import enable_address, get_active_address

    uid = uuid.UUID(decode_token(token, expected_type="access")["sub"])
    body = await consent_body(client, token)
    async with _db.SessionLocal() as session:
        if await get_active_address(session, uid) is None:
            await enable_address(
                session,
                user=await session.get(User, uid),
                principal=Principal.user(str(uid)),
                processor_consent=InboundProcessorConsent(**body["processor_consent"]),
            )
            await session.commit()


async def _add(client, token: str, address: str):
    await _setup_sender_binding(client, token)
    response = await client.post(
        "/me/trusted-senders", json={"address": address}, headers=auth_header(token)
    )
    await drain_spawned_emails()
    return response


@pytest.mark.asyncio
async def test_sender_list_available_when_feature_off(client) -> None:
    ctx = await register(client, "off2@example.com")
    assert (
        await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))
    ).status_code == 200


@pytest.mark.asyncio
async def test_add_own_sender_sends_confirmation_and_link_confirms(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "own@example.com")
    await enable_email_in(monkeypatch)
    resp = await _add(client, ctx["token"], " Maya.Work@Example.ORG ")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["address"] == "maya.work@example.org"
    assert body["origin"] == "own" and body["confirmed"] is False
    [(to, subject, text)] = outbox.sent
    assert to == "maya.work@example.org"
    assert subject == "Confirm your address for DossierMD email in"
    token = _token(text)
    confirmed = await confirm_sender(client, token)
    assert confirmed.status_code == 200 and confirmed.json() == {"confirmed": True}
    listing = (await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))).json()
    assert [(s["address"], s["confirmed"]) for s in listing] == [("maya.work@example.org", True)]


@pytest.mark.asyncio
async def test_confirmation_link_is_single_use(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "once@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "a@example.org")
    token = _token(outbox.sent[0][2])
    assert (await confirm_sender(client, token)).status_code == 200
    again = await confirm_sender(client, token)
    assert again.status_code == 404
    assert again.json() == UNAVAILABLE


@pytest.mark.asyncio
async def test_expired_confirmation_link_is_refused(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "expired@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "late@example.org")
    token = _token(outbox.sent[0][2])
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(TrustedSender).where(TrustedSender.address == "late@example.org")
            )
        ).scalar_one()
        row.confirm_expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()
    assert (await confirm_sender(client, token)).status_code == 404


@pytest.mark.asyncio
async def test_public_confirm_404s_when_unconfigured(client) -> None:
    resp = await confirm_sender(client, "x" * 32)
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_and_limit(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "limits@example.com")
    await enable_email_in(monkeypatch)
    assert (await _add(client, ctx["token"], "a@example.org")).status_code == 201
    assert (await _add(client, ctx["token"], "A@example.org")).status_code == 409
    monkeypatch.setattr(senders, "MAX_TRUSTED_SENDERS", 2)
    monkeypatch.setattr(inbound_senders_api, "MAX_TRUSTED_SENDERS", 2)
    assert (await _add(client, ctx["token"], "b@example.org")).status_code == 201
    over = await _add(client, ctx["token"], "c@example.org")
    assert over.status_code == 422
    assert over.json()["detail"] == "You can add up to 2 trusted senders."


@pytest.mark.asyncio
async def test_confirmation_emails_are_rate_limited(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "flood@example.com")
    await enable_email_in(monkeypatch)
    monkeypatch.setattr(fastapi_app.state, "redis", FakeRedis(), raising=False)
    monkeypatch.setattr(senders, "CONFIRM_EMAILS_PER_DAY", 2)
    assert (await _add(client, ctx["token"], "one@example.org")).status_code == 201
    assert (await _add(client, ctx["token"], "two@example.org")).status_code == 201
    assert (await _add(client, ctx["token"], "three@example.org")).status_code == 429
    assert len(outbox.sent) == 2
    listing = (await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))).json()
    assert len(listing) == 2  # the refused add wrote nothing


@pytest.mark.asyncio
async def test_remove_sender_and_other_logins_sender_is_404(client, monkeypatch, outbox) -> None:
    a = await register(client, "remover@example.com")
    b = await register(client, "stranger@example.com")
    await enable_email_in(monkeypatch)
    sid = (await _add(client, a["token"], "x@example.org")).json()["id"]
    assert (
        await client.delete(f"/me/trusted-senders/{sid}", headers=auth_header(b["token"]))
    ).status_code == 404
    assert (
        await client.delete(f"/me/trusted-senders/{sid}", headers=auth_header(a["token"]))
    ).status_code == 204
    assert (await client.get("/me/trusted-senders", headers=auth_header(a["token"]))).json() == []


@pytest.mark.asyncio
async def test_enabling_the_address_seeds_the_login_email_pending(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "seed@example.com")
    await enable_email_in(monkeypatch)
    resp = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    await drain_spawned_emails()
    assert resp.status_code == 200
    listing = (await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))).json()
    assert [(s["address"], s["origin"], s["confirmed"]) for s in listing] == [
        ("seed@example.com", "own", False)
    ]
    assert [to for to, _s, _t in outbox.sent] == ["seed@example.com"]
    # Enabling again (idempotent) never re-sends.
    await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    assert len(outbox.sent) == 1


async def _verify_login_email(user_id: str) -> None:
    async with _db.SessionLocal() as session:
        await session.execute(
            update(User)
            .where(User.id == uuid.UUID(user_id))
            .values(email_verified_at=datetime.datetime.now(datetime.UTC))
        )
        await session.commit()


@pytest.mark.asyncio
async def test_a_verified_login_email_is_trusted_on_enable_without_a_link(
    client, monkeypatch, outbox
) -> None:
    # Verifying the account email already proved the inbox; a second link was a redundant step.
    ctx = await register(client, "verified-seed@example.com")
    await _verify_login_email(ctx["user_id"])
    await enable_email_in(monkeypatch)
    resp = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    await drain_spawned_emails()
    assert resp.status_code == 200
    listing = (await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))).json()
    assert [(s["address"], s["origin"], s["confirmed"]) for s in listing] == [
        ("verified-seed@example.com", "own", True)
    ]
    assert outbox.sent == []
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(TrustedSender).where(TrustedSender.user_id == uuid.UUID(ctx["user_id"]))
            )
        ).scalar_one()
        assert row.confirm_token_hash is None and row.confirm_expires_at is None
        audits = (
            (await session.execute(select(AuditLog).where(AuditLog.resource == str(row.id))))
            .scalars()
            .all()
        )
    confirmed = [a for a in audits if a.action == AuditAction.trusted_sender_confirmed]
    assert len(confirmed) == 1 and confirmed[0].reason == "verified_login_email"
    assert confirmed[0].evidence_ids == [str(row.id)] and confirmed[0].format_version == 1


@pytest.mark.asyncio
async def test_adding_the_verified_login_email_spends_no_confirmation_email(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "verified-add@example.com")
    await _verify_login_email(ctx["user_id"])
    await enable_email_in(monkeypatch)
    monkeypatch.setattr(fastapi_app.state, "redis", FakeRedis(), raising=False)
    monkeypatch.setattr(senders, "CONFIRM_EMAILS_PER_DAY", 0)  # any confirmation email is a 429
    resp = await _add(client, ctx["token"], " Verified-Add@Example.COM ")
    assert resp.status_code == 201, resp.text
    assert (resp.json()["address"], resp.json()["confirmed"]) == ("verified-add@example.com", True)
    assert outbox.sent == []
    # Any other address still has to prove itself with a link.
    assert (await _add(client, ctx["token"], "work@example.org")).status_code == 429


@pytest.mark.asyncio
async def test_accepted_sender_is_confirmed_and_upgrades_a_pending_one(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "accept@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "pending@example.org")
    uid = uuid.UUID(ctx["user_id"])
    principal = Principal.user(ctx["user_id"])
    async with _db.SessionLocal() as session:
        lab = await senders.add_accepted_sender(
            session, user_id=uid, address="Results@Lab.Example", principal=principal
        )
        upgraded = await senders.add_accepted_sender(
            session, user_id=uid, address="pending@example.org", principal=principal
        )
        await session.commit()
        assert lab.origin is TrustedSenderOrigin.accepted and lab.confirmed_at is not None
        assert upgraded.confirmed_at is not None and upgraded.confirm_token_hash is None
        assert await senders.confirmed_addresses(session, uid) == {
            "results@lab.example",
            "pending@example.org",
        }


def test_confirmation_email_copy_is_verbatim(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.eu.example.com")
    link = senders.confirm_link("tok123")
    assert link == "https://app.eu.example.com/confirm-sender#token=tok123"
    assert senders.confirm_email_text(link) == (
        "Someone (hopefully you) asked DossierMD to accept forwarded email from this address.\n\n"
        "Confirm it here — the link works for 24 hours:\n"
        "https://app.eu.example.com/confirm-sender#token=tok123\n\n"
        "If this wasn't you, ignore this email and nothing will change."
    )


@pytest.mark.asyncio
async def test_confirmation_token_is_hashed_has_24h_expiry_and_is_cleared(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "token-storage@example.com")
    await enable_email_in(monkeypatch)
    now = datetime.datetime(2026, 10, 1, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(senders, "_now", lambda: now)
    # The handle's lifetime is bounded by the confirmation's own expiry on the same clock.
    monkeypatch.setattr("app.services.capabilities._now", lambda: now)
    sid = (await _add(client, ctx["token"], "stored@example.org")).json()["id"]
    token = _token(outbox.sent[0][2])
    async with _db.SessionLocal() as session:
        row = await session.get(TrustedSender, uuid.UUID(sid))
        assert row.confirm_token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert row.confirm_token_hash != token
        assert row.confirm_expires_at.replace(tzinfo=datetime.UTC) == now + datetime.timedelta(
            days=1
        )
    response = await confirm_sender(client, token)
    assert response.status_code == 200
    async with _db.SessionLocal() as session:
        row = await session.get(TrustedSender, uuid.UUID(sid))
        assert row.confirmed_at.replace(tzinfo=datetime.UTC) == now
        assert row.confirm_token_hash is None and row.confirm_expires_at is None
        audit = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.trusted_sender_confirmed,
                    AuditLog.resource == sid,
                )
            )
        ).scalar_one()
        assert audit.actor_id == "confirm-link" and audit.reason == "own"
        assert audit.evidence_ids == [sid] and audit.format_version == 1


@pytest.mark.asyncio
async def test_invalid_expired_and_used_links_have_same_uncacheable_response(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "uniform@example.com")
    await enable_email_in(monkeypatch)
    sid = (await _add(client, ctx["token"], "uniform@example.org")).json()["id"]
    token = _token(outbox.sent[0][2])
    invalid = await confirm_sender(client, "x" * 32)
    now = datetime.datetime(2026, 10, 1, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(senders, "_now", lambda: now)
    # The handle's lifetime is bounded by the confirmation's own expiry on the same clock.
    monkeypatch.setattr("app.services.capabilities._now", lambda: now)
    async with _db.SessionLocal() as session:
        row = await session.get(TrustedSender, uuid.UUID(sid))
        row.confirm_expires_at = now
        await session.commit()
    expired = await confirm_sender(client, token)
    async with _db.SessionLocal() as session:
        row = await session.get(TrustedSender, uuid.UUID(sid))
        assert row.confirmed_at is None
        row.confirm_expires_at = now + datetime.timedelta(seconds=1)
        await session.commit()
    success = await confirm_sender(client, token)
    used = await confirm_sender(client, token)
    assert success.status_code == 200
    for response in (invalid, expired, used):
        assert response.status_code == 404
        assert response.json() == UNAVAILABLE
    for response in (invalid, expired, used, success):
        assert "no-store" in response.headers["cache-control"]


@pytest.mark.asyncio
async def test_overlapping_confirmation_attempts_consume_token_once(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "overlap@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "overlap@example.org")
    token = _token(outbox.sent[0][2])
    async with _db.SessionLocal() as first, _db.SessionLocal() as second:
        assert await senders.confirm_sender_by_hash(first, hash_token(token)) is True
        # Before first commits, another transaction must not consume the same capability.
        assert await senders.confirm_sender_by_hash(second, hash_token(token)) is False
        await first.commit()


@pytest.mark.asyncio
async def test_public_confirmation_is_rate_limited_and_does_not_consume_on_429(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "confirm-limit@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "confirm-limit@example.org")
    token = _token(outbox.sent[0][2])
    # A second pending sender's handle spends the network budget: an unknown token never
    # reaches the confirmation route (the open refuses it), so only live handles count.
    await _add(client, ctx["token"], "decoy-limit@example.org")
    handles = HandleStore()
    fastapi_app.dependency_overrides[get_redis] = lambda: handles
    decoy = await handle_headers(client, "sender_confirmation", _token(outbox.sent[-1][2]))
    statuses = [
        (
            await client.post("/capabilities/sender_confirmation/confirm", json={}, headers=decoy)
        ).status_code
        for _ in range(20)
    ]
    assert statuses == [200] + [404] * 19
    blocked = await confirm_sender(client, token)
    assert blocked.status_code == 429
    assert "no-store" in blocked.headers["cache-control"]
    assert int(blocked.headers["retry-after"]) > 0
    fresh = HandleStore()
    fastapi_app.dependency_overrides[get_redis] = lambda: fresh
    assert (await confirm_sender(client, token)).status_code == 200


@pytest.mark.asyncio
async def test_twenty_sender_cap_has_verbatim_copy(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "twenty@example.com")
    await enable_email_in(monkeypatch)
    async with _db.SessionLocal() as session:
        for index in range(20):
            await senders.add_accepted_sender(
                session,
                user_id=uuid.UUID(ctx["user_id"]),
                address=f"sender{index}@example.org",
                principal=Principal.user(ctx["user_id"]),
            )
        await session.commit()
        with pytest.raises(senders.SenderLimit):
            await senders.add_accepted_sender(
                session,
                user_id=uuid.UUID(ctx["user_id"]),
                address="over@example.org",
                principal=Principal.user(ctx["user_id"]),
            )
    response = await _add(client, ctx["token"], "over@example.org")
    assert response.status_code == 422
    assert response.json()["detail"] == "You can add up to 20 trusted senders."
    assert outbox.sent == []
    # A full list must not stop the personal address from being enabled.
    enabled = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True


@pytest.mark.asyncio
async def test_seed_daily_cap_never_fails_address_enable(client, monkeypatch, outbox) -> None:
    ctx = await register(client, "seed-limit@example.com")
    await enable_email_in(monkeypatch)
    monkeypatch.setattr(fastapi_app.state, "redis", FakeRedis(), raising=False)
    monkeypatch.setattr(senders, "CONFIRM_EMAILS_PER_DAY", 1)
    await _add(client, ctx["token"], "first@example.org")
    # Retire the fixture binding so this enable really mints and attempts login seeding.
    assert (
        await client.post(
            "/me/inbound-address", json={"action": "disable"}, headers=auth_header(ctx["token"])
        )
    ).status_code == 200
    response = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    assert response.status_code == 200
    listing = (await client.get("/me/trusted-senders", headers=auth_header(ctx["token"]))).json()
    assert len(listing) == 1 and len(outbox.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "expected_status"),
    [
        pytest.param("/me/trusted-senders", {"address": "slow@example.org"}, 201, id="add-sender"),
        pytest.param("/me/inbound-address", {"action": "enable"}, 200, id="enable-seed"),
    ],
)
async def test_slow_delivery_does_not_hold_request_or_precede_commit(
    client, monkeypatch, outbox, path, body, expected_status
) -> None:
    ctx = await register(client, "slow@example.com")
    await enable_email_in(monkeypatch)
    if path == "/me/inbound-address":
        body = await consent_body(client, ctx["token"])
    else:
        await _setup_sender_binding(client, ctx["token"])
    release = asyncio.Event()
    started = asyncio.Event()
    committed = False
    real_commit = _db.AsyncSession.commit

    async def commit(session):
        nonlocal committed
        await real_commit(session)
        committed = True

    async def slow_send(*, to, subject, text):
        assert committed
        started.set()
        await release.wait()

    monkeypatch.setattr(_db.AsyncSession, "commit", commit)
    monkeypatch.setattr(outbox, "send", slow_send)
    try:
        response = await asyncio.wait_for(
            client.post(
                path,
                json=body,
                headers=auth_header(ctx["token"]),
            ),
            timeout=2,
        )
        assert response.status_code == expected_status
        await asyncio.wait_for(started.wait(), timeout=2)
    finally:
        release.set()
        await drain_spawned_emails()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        pytest.param("/me/trusted-senders", {"address": "rollback@example.org"}, id="add-sender"),
        pytest.param("/me/inbound-address", {"action": "enable"}, id="enable-seed"),
    ],
)
async def test_commit_failure_never_sends_confirmation(
    client, monkeypatch, outbox, path, body
) -> None:
    ctx = await register(client, "rollback@example.com")
    await enable_email_in(monkeypatch)

    if path == "/me/inbound-address":
        body = await consent_body(client, ctx["token"])
    else:
        await _setup_sender_binding(client, ctx["token"])

    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        binding_ids_before = (
            await session.execute(select(InboundAddress.id).where(InboundAddress.user_id == uid))
        ).all()

    async def transactional_session():
        async with _db.SessionLocal() as session:
            # SQLite's legacy mode does not BEGIN for SELECT; releasing the savepoint
            # would commit it. Start the real outer transaction PostgreSQL already has.
            await session.execute(text("BEGIN"))
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    monkeypatch.setitem(fastapi_app.dependency_overrides, get_session, transactional_session)

    async def failed_commit(session):
        raise RuntimeError("synthetic commit failure")

    monkeypatch.setattr(_db.AsyncSession, "commit", failed_commit)
    try:
        response = await client.post(path, json=body, headers=auth_header(ctx["token"]))
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal Server Error"}
    finally:
        await drain_spawned_emails()
    assert outbox.sent == []
    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        assert (
            await session.execute(select(InboundAddress.id).where(InboundAddress.user_id == uid))
        ).all() == binding_ids_before
        assert (
            await session.execute(select(TrustedSender.id).where(TrustedSender.user_id == uid))
        ).all() == []


@pytest.mark.asyncio
async def test_delivery_failure_logs_no_address_token_or_body(
    client, monkeypatch, outbox, caplog
) -> None:
    ctx = await register(client, "failure@example.com")
    await enable_email_in(monkeypatch)

    async def failed_send(*, to, subject, text):
        raise RuntimeError(f"{to} {subject} {text}")

    monkeypatch.setattr(outbox, "send", failed_send)
    response = await _add(client, ctx["token"], "secret@example.org")
    assert response.status_code == 201 and response.json()["confirmed"] is False
    # The fake transport raises after the body marker, so the outcome is unknown, never resent.
    assert "outcome=uncertain error=RuntimeError" in caplog.text
    assert "secret@example.org" not in caplog.text
    assert "confirm-sender#token=" not in caplog.text
    assert senders.CONFIRM_SUBJECT not in caplog.text
    assert all(
        record.exc_info is None for record in caplog.records if record.name == "app.services.email"
    )


@pytest.mark.asyncio
async def test_console_backend_delivers_usable_confirmation_link(
    client, monkeypatch, capsys
) -> None:
    ctx = await register(client, "console@example.com")
    await enable_email_in(monkeypatch)
    monkeypatch.setattr("app.services.email.get_email_sender", ConsoleEmailSender)
    capsys.readouterr()
    response = await _add(client, ctx["token"], "console-secret@example.org")
    assert response.status_code == 201 and response.json()["confirmed"] is False
    captured = capsys.readouterr().out
    match = re.search(r"confirm-sender#token=([A-Za-z0-9_-]+)", captured)
    if not match:
        pytest.fail("configured console sender did not deliver a confirmation link")
    if "To: console-secret@example.org" not in captured or senders.CONFIRM_SUBJECT not in captured:
        pytest.fail("configured console sender did not receive the confirmation email")
    confirmed = await confirm_sender(client, match.group(1))
    assert confirmed.status_code == 200 and confirmed.json() == {"confirmed": True}


@pytest.mark.asyncio
async def test_pending_sender_is_not_trusted_and_accept_invalidates_link(
    client, monkeypatch, outbox
) -> None:
    ctx = await register(client, "pending-trust@example.com")
    await enable_email_in(monkeypatch)
    await _add(client, ctx["token"], "pending-trust@example.org")
    token = _token(outbox.sent[0][2])
    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        assert await senders.confirmed_addresses(session, uid) == set()
        first = await senders.add_accepted_sender(
            session,
            user_id=uid,
            address="pending-trust@example.org",
            principal=Principal.user(str(uid)),
        )
        second = await senders.add_accepted_sender(
            session,
            user_id=uid,
            address="pending-trust@example.org",
            principal=Principal.user(str(uid)),
        )
        assert first.id == second.id
        await session.commit()
        assert len(await senders.list_senders(session, uid)) == 1
    assert (await confirm_sender(client, token)).status_code == 404
    assert len(outbox.sent) == 1
