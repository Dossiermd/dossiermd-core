"""Containment on real routes: an action that locks someone out must also prove the way back."""

# ruff: noqa: F811 -- a fixture imported by name
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update

from app import db
from app.audit.log import AUDIT_FIXED_REASON
from app.config import get_settings
from app.deps import get_redis
from app.main import app
from app.models import AuthSession, UserDevice
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.base import Base
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.claim_grant import ClaimGrant
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.connection_code import ConnectionCode
from app.models.document import Document, DocumentShareLink, DocumentType
from app.models.family import Invitation, InvitationStatus, Membership, Role
from app.models.family_key_change import FamilyKeyChange
from app.models.intake import IntakeLink
from app.models.passkey import WebauthnCredential
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.schedule import Notification
from app.models.user import User
from app.security.passwords import needs_rehash, verify_password
from app.services import auth_links, passkeys, report_share, share_link
from app.services import email_verification as ev
from app.services.email import MailResult
from app.services.erasure.cut import new_request
from app.services.erasure.sweep import capability_tables
from app.services.secops import entities, response
from app.services.secops.actors import CLI_ACTOR, Actor, console_actor
from app.services.secops.response import (
    SECURED_PARTIAL_TEXT,
    SECURED_SUBJECT,
    SECURED_TEXT,
    TOKEN_REVOKED_SUBJECT,
    TOKEN_REVOKED_TEXT,
    after_secure,
    lock_user_for_response,
    revoke_token_locked,
    secure_account_locked,
    send_notice,
    unusable_password_hash,
)
from app.services.share_link import hash_token
from app.services.units import ACCESS_PAUSED_STATUS
from tests.capability_client import verify_email_link
from tests.edition import hosted_cases
from tests.session_cases import request_id
from tests.test_auth_session_end import PASSWORD, _refusal_code, _register
from tests.test_auth_step_up import MemoryRedis
from tests.test_passkeys import _authentication_setup
from tests.test_reset_enforcement import UNAVAILABLE, _release, _request_reset, _reset
from tests.test_session_enforcement_http import (
    NEW_PASSWORD,
    _login,
    _refresh,
    enforced_mode,  # noqa: F401
)

DEVICE = "secops-response-a"
OPERATOR = uuid4()
ACTOR = console_actor(OPERATOR)


@pytest.fixture
def memory_redis(client):
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


async def _user_id(email: str) -> UUID:
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def _secure(user_id: UUID, *, actor=ACTOR, alert_id: UUID | None = None):
    async with db.SessionLocal() as session:
        user = await lock_user_for_response(session, user_id)
        secured = await secure_account_locked(
            session, user, actor=actor, alert_id=alert_id, now=datetime.now(UTC)
        )
        await session.commit()
    return secured


async def _token(client, user_id: UUID, access: str, **fields) -> UUID:
    units = (await client.get("/me", headers={"Authorization": f"Bearer {access}"})).json()
    row = PersonalAccessToken(
        user_id=user_id,
        family_id=UUID(units["units"][0]["id"]),
        name="an attacker's token",
        token_hash=uuid4().hex + uuid4().hex,
        last_four="a1b2",
        scopes=["measurements:read"],
        **fields,
    )
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
    return row.id


async def _audits(action: AuditAction) -> list[AuditLog]:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(AuditLog).where(AuditLog.action == action)))


async def test_password_stops_working_and_mailbox_reset_restores_it(
    client, mail, memory_redis, enforced_mode
):
    email = "locked-out@example.com"
    await _register(client, email, DEVICE)
    await _secure(await _user_id(email))

    assert (await _login(client, email, DEVICE)).status_code == 401
    token = await _request_reset(client, mail, email)
    assert (await _reset(client, token)).status_code == 202
    assert await _release() == 1
    assert (await _login(client, email, DEVICE)).status_code == 401
    assert (await _login(client, email, DEVICE, NEW_PASSWORD)).status_code == 200


def _refused_only_after_the_kdf(stored: str) -> None:
    # `verify_password` reads False for an unparsable hash too, and that fast path is the oracle.
    with pytest.raises(VerifyMismatchError):
        PasswordHasher().verify(stored, "x")


def test_unusable_hash_is_valid_argon2():
    first, second = unusable_password_hash(), unusable_password_hash()
    assert first != second
    assert first.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert verify_password("x", first) is False
    assert verify_password(PASSWORD, first) is False
    assert needs_rehash(first) is False
    _refused_only_after_the_kdf(first)


async def test_outstanding_reset_link_dies(client, mail, memory_redis, enforced_mode):
    email = "stale-link@example.com"
    await _register(client, email, DEVICE)
    token = await _request_reset(client, mail, email)
    await _secure(await _user_id(email))
    reply = await _reset(client, token)
    # A reset link opens into a handle, and a dead link gets the open's one uniform
    # refusal (tests/test_reset_enforcement.py `_refused`).
    assert (reply.status_code, reply.json()) == (404, UNAVAILABLE), reply.text
    assert (await _login(client, email, DEVICE, NEW_PASSWORD)).status_code == 401


async def test_recovery_phrase_still_works(client, mail, enforced_mode):
    email = "phrase@example.com"
    phrase = (await _register(client, email, DEVICE))["recovery_code"]
    await _secure(await _user_id(email))
    reply = await client.post(
        "/auth/recover-account",
        json={"email": email, "recovery_code": phrase, "new_password": NEW_PASSWORD},
    )
    assert reply.status_code == 204, reply.text
    assert (await _login(client, email, DEVICE, NEW_PASSWORD)).status_code == 200


async def test_pending_email_change_dies(client, memory_redis, enforced_mode, monkeypatch):
    # The link needs no session, so a change started with a stolen password would outlive the
    # containment and turn the mailbox reset into the attacker's way back.
    email = "staying-put@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    async with db.SessionLocal() as session:
        issued = await ev.issue_challenge(
            session, purpose=ev.ChallengePurpose.change, email="thief@example.net", user_id=user_id
        )
        await session.commit()

    await _secure(user_id)

    # Containment discarded the challenge: the link no longer opens (the one refusal).
    reply = await verify_email_link(client, issued.link_token)
    assert reply.status_code == 404, reply.text
    assert reply.json() == {"detail": {"code": "capability_unavailable"}}
    async with db.SessionLocal() as session:
        assert (await session.get(User, user_id)).email == email


async def test_a_reissued_phrase_shows_on_the_account_panel(client, mail):
    email = "reissued@example.com"
    registered = await _register(client, email, DEVICE)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    reply = await client.post(
        f"/units/{family_id}/recovery-phrase", json={"password": PASSWORD}, headers=headers
    )
    assert reply.status_code == 200, reply.text

    async with db.SessionLocal() as session:
        panel = await entities.account_panel(
            session, await _user_id(email), reveal_email=False, now=datetime.now(UTC)
        )
    assert "key_rewrap_recovery" in [change.action for change in panel.credential_changes]


async def test_sessions_pats_and_passkeys_all_end(client, enforced_mode):
    email = "everything@example.com"
    registered = await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    access = registered["access_token"]
    await _token(client, user_id, access)
    await _token(client, user_id, access)
    async with db.SessionLocal() as session:
        session.add(
            WebauthnCredential(
                user_id=user_id, credential_id="attacker", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    alert_id = uuid4()
    async with db.SessionLocal() as session:
        before = await session.scalar(select(User.token_version).where(User.id == user_id))

    secured = await _secure(user_id, alert_id=alert_id)

    assert (secured.user_id, secured.email) == (user_id, email)
    assert (secured.tokens_revoked, secured.passkeys_removed) == (2, 1)
    async with db.SessionLocal() as session:
        _refused_only_after_the_kdf((await session.get(User, user_id)).password_hash)
    assert (await client.get("/me", headers={"Authorization": f"Bearer {access}"})).status_code == (
        401
    )
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User.token_version).where(User.id == user_id)) == (
            before + 1
        )
        assert not await session.scalar(
            select(func.count())
            .select_from(PersonalAccessToken)
            .where(PersonalAccessToken.user_id == user_id, PersonalAccessToken.revoked_at.is_(None))
        )
        assert not await session.scalar(
            select(func.count())
            .select_from(WebauthnCredential)
            .where(WebauthnCredential.user_id == user_id)
        )
        chains = list(
            await session.scalars(select(AuthSession).where(AuthSession.user_id == user_id))
        )
        assert chains and all(c.revocation_reason == "security_response" for c in chains)
        # The panel reads these.
        devices = list(
            await session.scalars(select(UserDevice).where(UserDevice.user_id == user_id))
        )
        assert devices and all(device.revoked_at is not None for device in devices)
    [row] = await _audits(AuditAction.secops_account_secured)
    assert (row.actor_type, row.actor_id) == (ActorType.admin, str(OPERATOR))
    assert (row.resource, row.reason) == (str(user_id), "console")
    assert str(alert_id) in row.evidence_ids
    [bulk] = await _audits(AuditAction.api_token_revoke)
    assert (bulk.actor_type, bulk.actor_id) == (ActorType.admin, str(OPERATOR))


async def test_securing_advances_the_token_version_once(client, enforced_mode):
    email = "one-bump@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    async with db.SessionLocal() as session:
        before = (await session.get(User, user_id)).token_version

    await _secure(user_id)

    async with db.SessionLocal() as session:
        assert (await session.get(User, user_id)).token_version == before + 1


async def test_cli_actor_is_recorded_as_the_worker(client):
    email = "cli-secured@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    await _secure(user_id, actor=CLI_ACTOR)
    [row] = await _audits(AuditAction.secops_account_secured)
    assert (row.actor_type, row.actor_id, row.reason) == (ActorType.worker, "cli", "cli")


async def test_attacker_passkey_cannot_sign_back_in(client, memory_redis, monkeypatch):
    await _authentication_setup(client, memory_redis)
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    complete = {"handle": memory_redis.auth_handle, "credential": {"id": "dGVzdA"}}
    assert (await client.post("/auth/passkeys/login/complete", json=complete)).status_code == 200

    await _secure(await _user_id("passkey-authentication@example.com"))

    begin = await client.post("/auth/passkeys/login/begin", json={})
    reply = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": begin.json()["handle"], "credential": {"id": "dGVzdA"}},
    )
    assert reply.status_code == 401, reply.text


async def test_totp_survives(client):
    email = "second-factor@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == user_id).values(totp_enabled=True, totp_secret="sealed")
        )
        await session.commit()
    await _secure(user_id)
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert (user.totp_enabled, user.totp_secret) == (True, "sealed")


async def test_refresh_answers_a_session_end(client, enforced_mode):
    email = "refresh@example.com"
    registered = await _register(client, email, DEVICE)
    await _secure(await _user_id(email))
    operation = request_id(1)
    reply = await _refresh(client, registered["refresh_token"], operation)
    # refresh_expired would hold a phone's vault as if nothing had happened.
    assert _refusal_code(reply) in ("revoked", "device_revoked")


async def test_demo_and_pending_erasure_refused(client):
    demo, pending = "demo-target@example.com", "leaving@example.com"
    await _register(client, demo, DEVICE)
    await _register(client, pending, DEVICE)
    demo_id, pending_id = await _user_id(demo), await _user_id(pending)
    async with db.SessionLocal() as session:
        await session.execute(update(User).where(User.id == demo_id).values(is_demo=True))
        await new_request(
            session, scope="login", via="operator", requested_by=None, target_user_id=pending_id
        )
        await session.commit()

    for user_id, code in ((demo_id, "demo_account"), (pending_id, "erasure_pending")):
        with pytest.raises(HTTPException) as refused:
            await _secure(user_id)
        assert (refused.value.status_code, refused.value.detail) == (409, code)
    assert await _audits(AuditAction.secops_account_secured) == []


async def test_notice_text_is_fixed_and_goes_to_the_current_address(client, mail, monkeypatch):
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    email = "was-old@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == user_id).values(email="now-current@example.com")
        )
        await session.commit()
    secured = await _secure(user_id)
    assert secured.email == "now-current@example.com"

    outcome = await send_notice("secured", secured.email, user_id=user_id, dedupe_id="alert-1")
    assert outcome == "sent"
    other = await send_notice("token_revoked", secured.email, user_id=user_id, dedupe_id="alert-2")
    assert other == "sent"
    await mail.flush()
    sent = [m for m in mail.to("now-current@example.com") if m["subject"] == SECURED_SUBJECT]
    assert [m["text"] for m in sent] == [SECURED_TEXT]
    assert [m["text"] for m in mail.to("now-current@example.com")][-1] == TOKEN_REVOKED_TEXT
    assert mail.to("now-current@example.com")[-1]["subject"] == TOKEN_REVOKED_SUBJECT
    assert mail.to(email) == []


def test_secured_account_never_prints_its_credentials():
    assert "@" not in repr(
        response.SecuredAccount(uuid4(), "person@example.com", "epoch-secret", 0, 0, ACTOR, None)
    )
    assert "epoch-secret" not in repr(
        response.SecuredAccount(uuid4(), "person@example.com", "epoch-secret", 0, 0, ACTOR, None)
    )


async def test_notice_failure_never_undoes_the_action(client, monkeypatch):
    email = "relay-down@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    await _secure(user_id)
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(response, "send_email", AsyncMock(side_effect=OSError("relay")))

    outcome = await send_notice("secured", email, user_id=user_id, dedupe_id="alert-1")

    assert outcome == "failed"
    assert (await _login(client, email, DEVICE)).status_code == 401
    assert len(await _audits(AuditAction.secops_account_secured)) == 1


@pytest.mark.parametrize(
    ("relay", "expected"),
    [
        ("sent", "sent"),
        ("failed", "failed"),
        ("suppressed", "failed"),
        ("uncertain", "uncertain"),
    ],
)
async def test_notice_reports_what_the_relay_said(monkeypatch, relay, expected):
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(response, "send_email", AsyncMock(return_value=MailResult(relay)))
    outcome = await send_notice("secured", "a@example.com", user_id=uuid4(), dedupe_id="d")
    assert outcome == expected


async def test_notice_on_a_console_backend_is_not_configured(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(response, "send_email", sender)
    outcome = await send_notice("secured", "a@example.com", user_id=uuid4(), dedupe_id="d")
    assert outcome == "not_configured"
    sender.assert_not_awaited()


async def test_a_stalled_relay_answers_pending_and_keeps_sending(monkeypatch):
    release, finished = asyncio.Event(), asyncio.Event()

    async def stalled(*_args, **_kwargs):
        await release.wait()
        finished.set()
        return MailResult("sent")

    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(response, "send_email", stalled)
    monkeypatch.setattr(response, "EMAIL_WAIT_S", 0.01)

    outcome = await send_notice("secured", "a@example.com", user_id=uuid4(), dedupe_id="d")

    assert outcome == "pending"
    release.set()
    await asyncio.wait_for(finished.wait(), 1)


async def test_after_secure_retires_links_against_the_prior_epoch(
    client, memory_redis, monkeypatch
):
    email = "epoch@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    async with db.SessionLocal() as session:
        prior = auth_links.auth_credential_epoch(await session.get(User, user_id))
    secured = await _secure(user_id)
    assert secured.link_epoch == prior

    invalidate = AsyncMock()
    monkeypatch.setattr(auth_links, "invalidate_auth_links", invalidate)
    await after_secure(memory_redis, secured)
    invalidate.assert_awaited_once_with(memory_redis, email=email, credential_epoch=prior)


async def test_lock_is_for_update_and_never_answers_401(client, monkeypatch):
    email = "inactive@example.com"
    await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    async with db.SessionLocal() as session:
        await session.execute(update(User).where(User.id == user_id).values(is_active=False))
        await session.commit()

    async with db.SessionLocal() as session:
        real = session.execute
        statements = []

        async def spy(statement, *args, **kwargs):
            statements.append(statement)
            return await real(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", spy)
        locked = await lock_user_for_response(session, user_id)
        assert locked.id == user_id and locked.is_active is False
        lock = statements[0]._for_update_arg
        assert lock is not None and lock.key_share is False and lock.read is False

        with pytest.raises(HTTPException) as refused:
            await lock_user_for_response(session, uuid4())
    assert (refused.value.status_code, refused.value.detail) == (404, "account_not_found")


async def test_revoke_token_uses_the_existing_audit_row(client):
    email = "one-token@example.com"
    registered = await _register(client, email, DEVICE)
    user_id = await _user_id(email)
    target = await _token(client, user_id, registered["access_token"])
    other = await _token(client, user_id, registered["access_token"])
    now = datetime.now(UTC)

    async with db.SessionLocal() as session:
        row = await revoke_token_locked(session, target, actor=ACTOR, now=now)
        await session.commit()

    assert row.id == target and row.user_id == user_id
    async with db.SessionLocal() as session:
        assert (await session.get(PersonalAccessToken, target)).revoked_at is not None
        assert (await session.get(PersonalAccessToken, other)).revoked_at is None
    [audit] = await _audits(AuditAction.api_token_revoke)
    assert (audit.actor_type, audit.actor_id) == (ActorType.admin, str(OPERATOR))
    assert audit.resource == str(target)
    assert audit.evidence_ids == [str(target)]
    async with db.SessionLocal() as session:
        secops_rows = await session.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action.like("secops_%"))  # type: ignore[attr-defined]
        )
    assert secops_rows == 0


async def test_revoke_keeps_the_alert_as_evidence(client):
    email = "alert-token@example.com"
    registered = await _register(client, email, DEVICE)
    target = await _token(client, await _user_id(email), registered["access_token"])
    alert_id = uuid4()

    async with db.SessionLocal() as session:
        await revoke_token_locked(
            session, target, actor=ACTOR, now=datetime.now(UTC), alert_id=alert_id
        )
        await session.commit()

    [audit] = await _audits(AuditAction.api_token_revoke)
    assert audit.resource == str(target)
    assert sorted(audit.evidence_ids) == sorted((str(target), str(alert_id)))
    assert audit.reason == AUDIT_FIXED_REASON


@pytest.mark.parametrize("left", [timedelta(0), timedelta(seconds=-1), timedelta(days=-3)])
async def test_expired_token_is_refused_with_no_write(client, left):
    email = f"expired-{uuid4().hex[:8]}@example.com"
    registered = await _register(client, email, DEVICE)
    now = datetime.now(UTC)
    target = await _token(
        client, await _user_id(email), registered["access_token"], expires_at=now + left
    )

    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await revoke_token_locked(session, target, actor=ACTOR, now=now)
        assert (refused.value.status_code, refused.value.detail) == (409, "token_expired")
        await session.commit()

    async with db.SessionLocal() as session:
        assert (await session.get(PersonalAccessToken, target)).revoked_at is None
    assert await _audits(AuditAction.api_token_revoke) == []


async def test_token_expiring_later_can_be_revoked(client):
    email = "expires-later@example.com"
    registered = await _register(client, email, DEVICE)
    now = datetime.now(UTC)
    target = await _token(
        client,
        await _user_id(email),
        registered["access_token"],
        expires_at=now + timedelta(seconds=1),
    )

    async with db.SessionLocal() as session:
        await revoke_token_locked(session, target, actor=ACTOR, now=now)
        await session.commit()

    assert len(await _audits(AuditAction.api_token_revoke)) == 1


async def test_a_revoked_expired_token_says_revoked(client):
    email = "revoked-expired@example.com"
    registered = await _register(client, email, DEVICE)
    now = datetime.now(UTC)
    target = await _token(
        client,
        await _user_id(email),
        registered["access_token"],
        expires_at=now - timedelta(days=1),
        revoked_at=now - timedelta(days=2),
    )

    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as refused:
            await revoke_token_locked(session, target, actor=ACTOR, now=now)
    assert refused.value.detail == "token_already_revoked"


async def test_revoked_token_twice_refused(client):
    email = "twice@example.com"
    registered = await _register(client, email, DEVICE)
    target = await _token(client, await _user_id(email), registered["access_token"])
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        await revoke_token_locked(session, target, actor=ACTOR, now=now)
        await session.commit()

    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as twice:
            await revoke_token_locked(session, target, actor=ACTOR, now=now)
        assert (twice.value.status_code, twice.value.detail) == (409, "token_already_revoked")
        with pytest.raises(HTTPException) as missing:
            await revoke_token_locked(session, uuid4(), actor=ACTOR, now=now)
        assert (missing.value.status_code, missing.value.detail) == (404, "token_not_found")
    assert len(await _audits(AuditAction.api_token_revoke)) == 1


async def _family(client, access: str) -> tuple[UUID, UUID]:
    headers = {"Authorization": f"Bearer {access}"}
    family_id = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    members = (await client.get(f"/families/{family_id}/members", headers=headers)).json()
    return UUID(family_id), UUID(next(m for m in members if m["is_self"])["id"])


def _raw() -> str:
    return uuid4().hex + uuid4().hex


async def _plant(
    family_id: UUID, member_id: UUID, creator: UUID, other: UUID, peer_family: UUID
) -> dict[str, UUID]:
    """One live row of each kind that works without a session, as a stolen session would leave,
    including standing emergency access for `peer_family` with a request waiting on it."""
    now = datetime.now(UTC)
    later = now + timedelta(days=1)
    async with db.SessionLocal() as session:
        connection = UnitConnection(
            requester_family_id=family_id,
            addressee_family_id=peer_family,
            status=ConnectionStatus.accepted,
        )
        document = Document(
            family_id=family_id,
            member_id=member_id,
            filename="doc.txt",
            content_type="text/plain",
            size_bytes=1,
            document_type=DocumentType.letter,
            content_ciphertext=b"",
        )
        template = ReportTemplate(
            family_id=family_id, member_id=member_id, name="Summary", created_by_user_id=creator
        )
        session.add_all([document, template, connection])
        await session.flush()
        grant = BreakGlassGrant(
            family_id=family_id,
            member_id=member_id,
            connection_id=connection.id,
            include_private=True,
            created_by_user_id=creator,
        )
        session.add(grant)
        await session.flush()
        rows = {
            "emergency_grant": grant,
            "emergency_request": BreakGlassRequest(
                grant_id=grant.id, family_id=family_id, veto_deadline=later
            ),
            "document_link": DocumentShareLink(
                family_id=family_id,
                document_id=document.id,
                token=hash_token(_raw()),
                expires_at=later,
                created_by_user_id=creator,
            ),
            "report_link": ProfileShareLink(
                family_id=family_id,
                member_id=member_id,
                token=hash_token(_raw()),
                expires_at=later,
                created_by_user_id=creator,
            ),
            "intake_link": IntakeLink(
                family_id=family_id,
                member_id=member_id,
                token_hash=hash_token(_raw()),
                expires_at=later,
                created_by_user_id=creator,
            ),
            "connection_code": ConnectionCode(
                family_id=family_id,
                token_hash=hash_token(_raw()),
                created_by_user_id=creator,
                created_at=now,
                expires_at=later,
            ),
            "claim_grant": ClaimGrant(
                family_id=family_id,
                member_id=member_id,
                issuer_user_id=creator,
                claimant_user_id=other,
                token_hash=hash_token(_raw()),
                expires_at=later,
            ),
            "invitation": Invitation(
                family_id=family_id,
                invited_by_user_id=creator,
                email="invited@example.com",
                role=Role.member,
                token=hash_token(_raw()),
                expires_at=later,
            ),
            "schedule": ReportSchedule(
                family_id=family_id,
                template_id=template.id,
                recipient_email="gp@example.com",
                cadence="weekly",
                next_run_at=later,
                created_by_user_id=creator,
            ),
        }
        session.add_all(rows.values())
        await session.commit()
        return {kind: row.id for kind, row in rows.items()}


_PLANTED_MODELS = {
    "document_link": DocumentShareLink,
    "report_link": ProfileShareLink,
    "intake_link": IntakeLink,
    "connection_code": ConnectionCode,
    "claim_grant": ClaimGrant,
    "invitation": Invitation,
    "schedule": ReportSchedule,
    "emergency_grant": BreakGlassGrant,
    "emergency_request": BreakGlassRequest,
}
_PLANTED_AUDITS = {
    "document_link": AuditAction.share_link_revoke,
    "report_link": AuditAction.report_link_revoke,
    "intake_link": AuditAction.intake_link_revoke,
    "connection_code": AuditAction.unit_update,
    "claim_grant": AuditAction.claim_grant_revoke,
    "invitation": AuditAction.invitation_cancel,
    "schedule": AuditAction.report_schedule_update,
    "emergency_grant": AuditAction.break_glass_grant_revoke,
}


async def _ended(kind: str, row_id: UUID) -> bool:
    async with db.SessionLocal() as session:
        row = await session.get(_PLANTED_MODELS[kind], row_id)
    if kind == "invitation":
        return row.status == InvitationStatus.revoked
    if kind == "emergency_grant":
        return not row.active
    if kind == "emergency_request":
        return row.status == "cancelled"
    if kind == "schedule":
        assert row.active or row.last_status == ACCESS_PAUSED_STATUS
        return not row.active
    return row.revoked_at is not None


async def _two_accounts(client, prefix: str) -> SimpleNamespace:
    """The account to secure and a bystander, each with their own family and a full planted set."""
    mine = await _register(client, f"{prefix}-mine@example.com", DEVICE)
    theirs = await _register(client, f"{prefix}-theirs@example.com", DEVICE)
    user_id = await _user_id(f"{prefix}-mine@example.com")
    other_id = await _user_id(f"{prefix}-theirs@example.com")
    family_id, member_id = await _family(client, mine["access_token"])
    other_family, other_member = await _family(client, theirs["access_token"])
    return SimpleNamespace(
        email=f"{prefix}-mine@example.com",
        user_id=user_id,
        family_id=family_id,
        other_family=other_family,
        other_member=other_member,
        planted=await _plant(family_id, member_id, user_id, other_id, other_family),
        kept=await _plant(other_family, other_member, other_id, user_id, family_id),
    )


async def test_securing_ends_what_the_account_planted(client, memory_redis):
    case = await _two_accounts(client, "planted")
    async with db.SessionLocal() as session:
        live = await session.get(DocumentShareLink, case.planted["document_link"])
        expired = DocumentShareLink(
            family_id=case.family_id,
            document_id=live.document_id,
            token=hash_token(_raw()),
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
            created_by_user_id=case.user_id,
        )
        session.add(expired)
        await session.commit()
    alert_id = uuid4()

    secured = await _secure(case.user_id, alert_id=alert_id)
    ended = await after_secure(memory_redis, secured)

    assert ended == response.PlantedEnded(
        document_links=1,
        report_links=1,
        intake_links=1,
        connection_codes=1,
        claim_grants=1,
        invitations=1,
        schedules_paused=1,
        emergency_grants=1,
        failed=False,
    )
    for kind, row_id in case.planted.items():
        assert await _ended(kind, row_id), kind
    for kind, row_id in case.kept.items():
        assert not await _ended(kind, row_id), kind
    async with db.SessionLocal() as session:
        assert (await session.get(DocumentShareLink, expired.id)).revoked_at is None
        doc = await session.get(DocumentShareLink, case.planted["document_link"])
        report = await session.get(ProfileShareLink, case.planted["report_link"])
        assert (
            await share_link.peek_active_by_reference(session, link_id=doc.id, token_hash=doc.token)
            is None
        )
        assert (
            await report_share.peek_active_report_by_reference(
                session, link_id=report.id, token_hash=report.token
            )
            is None
        )
    for kind, action in _PLANTED_AUDITS.items():
        rows = [row for row in await _audits(action) if row.resource == str(case.planted[kind])]
        assert len(rows) == 1, kind
        assert (rows[0].actor_type, rows[0].actor_id) == (ActorType.admin, str(OPERATOR)), kind
        assert str(alert_id) in rows[0].evidence_ids, kind
    # The secure itself writes one row, whatever the families held.
    assert len(await _audits(AuditAction.secops_account_secured)) == 1


@pytest.mark.parametrize("role", ["asked", "received", "rescued"])
async def test_securing_ends_an_emergency_link_released_to_the_account(client, memory_redis, role):
    """A released link is minted in the granting family under its grant's
    creator, so matching report links by creator alone left the requester's URL working, and so
    did matching by requester when another admin's poll received it."""
    case = await _two_accounts(client, "released")
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, case.kept["emergency_grant"])
        released = ProfileShareLink(
            family_id=case.other_family,
            member_id=case.other_member,
            token=hash_token(_raw()),
            expires_at=datetime.now(UTC) + timedelta(days=7),
            created_by_user_id=grant.created_by_user_id,
        )
        # The same person's report, released to somebody else.
        theirs = ProfileShareLink(
            family_id=case.other_family,
            member_id=case.other_member,
            token=hash_token(_raw()),
            expires_at=datetime.now(UTC) + timedelta(days=7),
            created_by_user_id=grant.created_by_user_id,
        )
        session.add_all([released, theirs])
        await session.flush()
        for link in (released, theirs):
            session.add(
                BreakGlassRequest(
                    grant_id=grant.id,
                    family_id=case.other_family,
                    requested_by_user_id=(
                        case.user_id if role == "asked" and link is released else None
                    ),
                    received_by_user_id=(
                        case.user_id if role != "asked" and link is released else None
                    ),
                    veto_deadline=datetime.now(UTC) - timedelta(hours=1),
                    status="released",
                    released_at=datetime.now(UTC) - timedelta(minutes=5),
                    released_link_id=link.id,
                )
            )
        await session.commit()

    if role == "rescued":
        ended = await response.end_planted(
            case.user_id,
            actor=Actor(ActorType.user, str(case.user_id), None, "rescue"),
            alert_id=None,
            now=datetime.now(UTC),
        )
        # The login acts itself, so the other family's log says it belongs to a connected one.
        outside = {
            row.resource: row.actor_family_id
            for row in await _audits(AuditAction.report_link_revoke)
        }
        assert outside[str(released.id)] not in (None, case.other_family)
        assert outside[str(case.planted["report_link"])] is None
    else:
        ended = await after_secure(memory_redis, await _secure(case.user_id))

    assert ended.report_links == 2
    assert not ended.failed
    async with db.SessionLocal() as session:
        assert (await session.get(ProfileShareLink, released.id)).revoked_at is not None
        assert (await session.get(ProfileShareLink, theirs.id)).revoked_at is None
    # The grant is the other family's, and the bystander's own report link stays live.
    assert not await _ended("emergency_grant", case.kept["emergency_grant"])
    assert not await _ended("report_link", case.kept["report_link"])


async def test_securing_cancels_the_emergency_requests_the_account_made(client, memory_redis):
    """Another admin of the asking family could still receive the report it asked for."""
    case = await _two_accounts(client, "asked-pending")
    old = datetime.now(UTC) - timedelta(days=2)
    async with db.SessionLocal() as session:
        first = await session.get(BreakGlassGrant, case.kept["emergency_grant"])
        waiting = await session.scalar(
            select(BreakGlassRequest).where(BreakGlassRequest.grant_id == first.id)
        )
        waiting.requested_by_user_id = case.user_id
        waiting.created_at = old
        bell = Notification(
            family_id=case.other_family,
            member_id=case.other_member,
            kind="break_glass",
            source_record_id=waiting.id,
            due_on=old.date(),
        )
        session.add(bell)
        await session.commit()

    async def end(**since) -> response.PlantedEnded:
        return await response.end_planted(
            case.user_id,
            actor=console_actor(OPERATOR),
            alert_id=None,
            now=datetime.now(UTC),
            **since,
        )

    async def status() -> str:
        async with db.SessionLocal() as session:
            return (await session.get(BreakGlassRequest, waiting.id)).status

    # The account rescue ends only what was made since its alert.
    await end(since=old + timedelta(days=1))
    assert await status() == "pending"

    # A family that is changing its keys refuses the family freeze, but never the cancel.
    async with db.SessionLocal() as session:
        session.add(
            FamilyKeyChange(
                family_id=case.other_family,
                attempt_id=uuid4(),
                requested_token_version=0,
                status="running",
                status_at=datetime.now(UTC),
                target_epoch=2,
            )
        )
        await session.commit()
    ended = await end()
    assert (ended.emergency_requests, ended.failed) == (1, False)
    assert await status() == "cancelled"
    async with db.SessionLocal() as session:
        assert await session.get(Notification, bell.id) is None
    [entry] = await _audits(AuditAction.break_glass_veto)
    assert (entry.family_id, entry.resource) == (case.other_family, str(waiting.id))
    # The other family's own grant stays.
    assert not await _ended("emergency_grant", case.kept["emergency_grant"])
    assert (await end()).emergency_requests == 0


async def test_a_second_secure_finds_nothing_left_to_end(client, memory_redis):
    case = await _two_accounts(client, "twice-planted")
    await after_secure(memory_redis, await _secure(case.user_id))

    again = await after_secure(memory_redis, await _secure(case.user_id))

    assert again == response.PlantedEnded()


async def test_one_failing_family_never_undoes_the_secure_or_another_family(
    client, memory_redis, monkeypatch
):
    case = await _two_accounts(client, "partial")
    # A link the account made in a family it is no longer in still works without it.
    async with db.SessionLocal() as session:
        elsewhere = ProfileShareLink(
            family_id=case.other_family,
            member_id=case.other_member,
            token=hash_token(_raw()),
            expires_at=datetime.now(UTC) + timedelta(days=1),
            created_by_user_id=case.user_id,
        )
        session.add(elsewhere)
        await session.commit()
    real_lock = response.acquire_family_crypto_lock

    async def failing(session, family_id, **kwargs):
        if family_id == case.family_id:
            raise OSError("lock")
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(response, "acquire_family_crypto_lock", failing)

    ended = await after_secure(memory_redis, await _secure(case.user_id))

    # Emergency access ends in its own transaction, under the grant's own lock order.
    assert ended == response.PlantedEnded(report_links=1, emergency_grants=1, failed=True)
    async with db.SessionLocal() as session:
        assert (await session.get(ProfileShareLink, elsewhere.id)).revoked_at is not None
    for kind, row_id in case.planted.items():
        assert await _ended(kind, row_id) is kind.startswith("emergency_"), kind
    assert (await _login(client, case.email, DEVICE)).status_code == 401
    assert len(await _audits(AuditAction.secops_account_secured)) == 1


async def test_a_failed_discovery_reports_failed_and_keeps_the_secure(
    client, memory_redis, monkeypatch
):
    case = await _two_accounts(client, "blind")
    monkeypatch.setattr(response, "_planted", Mock(side_effect=OSError("db")))

    ended = await after_secure(memory_redis, await _secure(case.user_id))

    assert ended == response.PlantedEnded(failed=True)
    assert not await _ended("invitation", case.planted["invitation"])
    assert not await _ended("emergency_grant", case.planted["emergency_grant"])
    assert (await _login(client, case.email, DEVICE)).status_code == 401


def test_every_capability_table_is_ended_or_left_on_purpose():
    ended = {kind.model.__tablename__ for kind in response._planted(uuid4(), datetime.now(UTC))}
    # PATs end inside the secure; the email-in address only takes mail in and reads nothing out.
    # AI assistant connector tokens end with the PATs' sweep.
    left = {"personal_access_tokens", "inbound_addresses", "mcp_tokens"}
    assert (ended - {"report_schedules"}) | left == {table.name for table in capability_tables()}
    assert "report_schedules" in ended


# Every table recording which login set a row up, beside why securing leaves it.
_SET_UP_AND_LEFT = {
    "archive_imports": "a job the account ran; it opens nothing to anyone",
    "assistant_threads": "a chat thread, read only by a signed-in member",
    "export_jobs": "a job the account ran; its download needs a session",
    "family_key_changes": "a key change an owner asked for; signing the account out ends one that "
    "waits, and a finished one opens nothing to anyone",
    "family_keys": "the recovery phrase holder; a reissued phrase needs a change of the family's keys",
    "family_member_keys": "a family-key wrap this login signed for a member; it opens the key "
    "only to that member's own login, and whether they stay a member is the owner's call (the "
    "notice asks them to check Users & access); ending it would lock a real member out",
    "hubs": "a dashboard layout, read only by a signed-in member",
    "import_runs": "a job the account ran; it opens nothing to anyone",
    "inbound_messages": "email in; it takes mail in and reads nothing out",
    "integrations": "a device or app connection; it brings readings in and reads nothing out",
    "meal_photos": "a food photo the account uploaded; it opens nothing to anyone",
    "outward_blobs": "a device-sealed copy; it is read only through a share link, a schedule "
    "run or an emergency release, which securing ends or pauses",
    "measurements": "written_by_user_id names who posted a reading with no keys, for the "
    "per-writer cap on unread batches; it opens nothing to anyone",
    "member_links": "a person link inside the family, read only by signed-in members",
    "record_explanations": "a job the account ran; it opens nothing to anyone",
    "report_templates": "what a schedule sends; the schedule itself is paused",
    "shared_records": "a copy already filed in the other family; recalling it is the owner's call",
    "unit_connections": "a bond the other family accepted; disconnecting is the owner's call",
}


# Tables securing ends only in part, beside why it leaves the rest.
_ENDED_IN_PART = {
    "invitations": "an accepted one already made a login a member; removing it is the owner's "
    "call, so the notice asks them to check Users & access",
}


def test_every_row_an_account_sets_up_is_ended_or_left_on_purpose():
    ended = {kind.model.__tablename__ for kind in response._planted(uuid4(), datetime.now(UTC))}
    ended |= {BreakGlassGrant.__tablename__, BreakGlassRequest.__tablename__}
    set_up = {
        table.name
        for table in Base.metadata.tables.values()
        for column in table.c
        if column.name != "user_id"
        and any(fk.column.table.name == "users" for fk in column.foreign_keys)
    }
    hosted = hosted_cases("secops_response_cases")
    reasons = {**_SET_UP_AND_LEFT, **(hosted.SET_UP_AND_LEFT if hosted else {})}
    left = {table for table in reasons if table in Base.metadata.tables}
    assert ended.isdisjoint(left)
    assert ended | left == set_up
    assert set(_ENDED_IN_PART) <= ended


async def test_a_login_that_joined_through_the_accounts_invitation_stays_and_is_named(
    client, memory_redis
):
    """Securing ends pending invitations only. One already accepted made a separate login a
    member, which may be the attacker's or a real relative's, so it stays and the notice says
    where to look."""
    mine = await _register(client, "joined-mine@example.com", DEVICE)
    await _register(client, "joined-theirs@example.com", DEVICE)
    user_id = await _user_id("joined-mine@example.com")
    joined_id = await _user_id("joined-theirs@example.com")
    family_id, _ = await _family(client, mine["access_token"])
    async with db.SessionLocal() as session:
        invitation = Invitation(
            family_id=family_id,
            invited_by_user_id=user_id,
            email="joined-theirs@example.com",
            role=Role.owner,
            token=hash_token(_raw()),
            expires_at=datetime.now(UTC) + timedelta(days=1),
            status=InvitationStatus.accepted,
        )
        joined = Membership(user_id=joined_id, family_id=family_id, role=Role.owner)
        session.add_all([invitation, joined])
        await session.commit()

    ended = await after_secure(memory_redis, await _secure(user_id))

    assert ended == response.PlantedEnded()
    async with db.SessionLocal() as session:
        assert (await session.get(Invitation, invitation.id)).status == InvitationStatus.accepted
        assert await session.get(Membership, joined.id) is not None
    for text in (SECURED_TEXT, SECURED_PARTIAL_TEXT):
        assert response.JOINED_CHECK in text
    assert "Users & access" in response.JOINED_CHECK
    assert "accepted an invitation" in response.JOINED_CHECK


_WHAT_ENDS = (
    "share links",
    "intake links",
    "connection codes",
    "claim permissions",
    "invitations",
    "emergency access",
    "scheduled reports",
)


def test_the_notice_names_what_ended():
    for phrase in _WHAT_ENDS:
        assert phrase in SECURED_TEXT, phrase
    assert response.PLANTED_ENDED in SECURED_TEXT


def test_a_partial_notice_never_claims_what_failed():
    """A failed step leaves some of them live, so the notice asks for a check instead."""
    assert response.PLANTED_ENDED not in SECURED_PARTIAL_TEXT
    assert "couldn't" in SECURED_PARTIAL_TEXT
    for phrase in _WHAT_ENDS:
        assert phrase in SECURED_PARTIAL_TEXT, phrase
    shared = SECURED_TEXT.split(response.PLANTED_ENDED)
    assert all(part in SECURED_PARTIAL_TEXT for part in shared)


async def test_the_partial_notice_goes_out_under_the_same_subject(client, mail, monkeypatch):
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)

    outcome = await send_notice(
        "secured_partial", "partial@example.com", user_id=uuid4(), dedupe_id="alert-1"
    )

    assert outcome == "sent"
    await mail.flush()
    assert [(m["subject"], m["text"]) for m in mail.to("partial@example.com")] == [
        (SECURED_SUBJECT, SECURED_PARTIAL_TEXT)
    ]


async def test_a_held_reset_never_lands_after_the_account_is_secured(client, memory_redis):
    """An attacker's reset held by the reset hold must not set their password once an
    operator has secured the account: the secure changes the password the hold was bound to."""
    from app.models.password_reset_hold import PasswordResetHold
    from app.security.passwords import hash_password
    from app.services import password_reset_hold

    case = await _two_accounts(client, "held-reset")
    attacker_hash = hash_password("an-attacker-chose-this-1")
    async with db.SessionLocal() as session:
        user = await session.get(User, case.user_id)
        await password_reset_hold.place_hold_locked(
            session, user, password_hash=attacker_hash, now=datetime.now(UTC)
        )
        await session.commit()

    await after_secure(memory_redis, await _secure(case.user_id))
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == case.user_id)
            .values(release_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.commit()
        assert await password_reset_hold.release_due_holds(session) == 0

    async with db.SessionLocal() as session:
        user = await session.get(User, case.user_id)
        assert user.password_hash != attacker_hash
        assert not verify_password("an-attacker-chose-this-1", user.password_hash)
        assert await session.get(PasswordResetHold, case.user_id) is None


async def _grant_of_another_admin(client, tag: str) -> tuple[UUID, dict[str, str], str, UUID]:
    """Emergency access in the account's family whose creator has gone, beside a second grant for
    the same person that the account never touched. Returns the user, headers, URL and grant."""
    from tests.test_breakglass import _setup
    from tests.test_breakglass_release import _auth, _grant

    token, family_id, member_id, _, peer_family, conn_id = await _setup(client, tag)
    grant_id = UUID(await _grant(client, token, family_id, member_id, conn_id))
    async with db.SessionLocal() as session:
        # The audit row of its creation goes too: only later edits are this account's.
        await session.execute(
            delete(AuditLog).where(AuditLog.action == AuditAction.break_glass_grant)
        )
        await session.execute(
            update(BreakGlassGrant)
            .where(BreakGlassGrant.id == grant_id)
            .values(created_by_user_id=None)
        )
        other = UnitConnection(
            requester_family_id=UUID(peer_family),
            addressee_family_id=UUID(family_id),
            status=ConnectionStatus.accepted,
        )
        session.add(other)
        await session.flush()
        session.add(
            BreakGlassGrant(
                family_id=UUID(family_id), member_id=UUID(member_id), connection_id=other.id
            )
        )
        await session.commit()
    url = f"/families/{family_id}/break-glass-grants/{grant_id}"
    return await _user_id(f"owner-{tag}@example.com"), _auth(token), url, grant_id


async def _bells(kind: str = "emergency_changed") -> list[Notification]:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(Notification).where(Notification.kind == kind)))


@pytest.mark.usefixtures("patient_hsm")
@pytest.mark.parametrize("state", ["on", "off", "deleted"])
async def test_changes_to_other_admins_emergency_access_stay_and_are_listed(
    client, memory_redis, state
):
    user_id, headers, url, grant_id = await _grant_of_another_admin(client, f"listed-{state}")
    admin_id = await _user_id(f"grantee-listed-{state}@example.com")
    await _register(client, "viewer@example.com", DEVICE)
    viewer_id = await _user_id("viewer@example.com")
    if state == "deleted":
        reply = await client.delete(url, headers=headers)
    else:
        body = {"link_expires_days": 3} if state == "on" else {"active": False}
        reply = await client.patch(url, json=body, headers=headers)
    assert reply.status_code in (200, 204), reply.text

    ended = await after_secure(memory_redis, await _secure(user_id))

    [change] = ended.emergency_changes
    assert (change.grant_id, change.state) == (grant_id, state)
    assert (ended.emergency_grants, ended.failed) == (0, False)
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, grant_id)
        assert (grant.active if grant else None) == {"on": True, "off": False}.get(state)
    # Each admin is told once, never a viewer, and nothing in the notice points at the account.
    [first] = await _bells()
    assert (first.family_id, first.user_id) == (change.family_id, user_id)
    assert first.source_record_id == change.family_id
    async with db.SessionLocal() as session:
        # A later time replaces an unread notice, which the bell hides once it is a month old.
        (await session.get(Notification, first.id)).due_on -= timedelta(days=40)
        session.add_all(
            Membership(user_id=other, family_id=change.family_id, role=role)
            for other, role in ((admin_id, Role.admin), (viewer_id, Role.viewer))
        )
        await session.commit()
    await after_secure(memory_redis, await _secure(user_id))
    bells = await _bells()
    assert {bell.user_id for bell in bells} == {user_id, admin_id}
    assert {bell.due_on for bell in bells} == {datetime.now(UTC).date()}


@pytest.mark.usefixtures("patient_hsm")
@pytest.mark.parametrize("person_first", [True, False])
async def test_a_change_is_found_whichever_id_the_log_holds_first(
    client, memory_redis, person_first
):
    """The log keeps the person's and the grant's ids sorted, so either can come first."""
    user_id, headers, url, grant_id = await _grant_of_another_admin(client, "sorted")
    await client.patch(url, json={"link_expires_days": 3}, headers=headers)
    async with db.SessionLocal() as session:
        [row] = await session.scalars(
            select(AuditLog).where(AuditLog.action == AuditAction.break_glass_grant)
        )
        assert set(row.evidence_ids) == {row.resource, str(grant_id)}
        ids = [row.resource, str(grant_id)]
        row.evidence_ids = ids if person_first else ids[::-1]
        await session.commit()

    ended = await after_secure(memory_redis, await _secure(user_id))

    assert [change.grant_id for change in ended.emergency_changes] == [grant_id]


@pytest.mark.usefixtures("patient_hsm")
async def test_the_accounts_own_and_cut_off_emergency_access_is_not_listed(client, memory_redis):
    user_id, headers, url, grant_id = await _grant_of_another_admin(client, "unlisted")
    await client.patch(url, json={"link_expires_days": 3}, headers=headers)
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, grant_id)
        connection = await session.get(UnitConnection, grant.connection_id)
        connection.status = ConnectionStatus.revoked
        await session.commit()
    assert (await after_secure(memory_redis, await _secure(user_id))).emergency_changes == ()

    async with db.SessionLocal() as session:
        (await session.get(UnitConnection, connection.id)).status = ConnectionStatus.accepted
        (await session.get(BreakGlassGrant, grant_id)).created_by_user_id = user_id
        await session.commit()
    ended = await after_secure(memory_redis, await _secure(user_id))
    assert (ended.emergency_changes, ended.emergency_grants) == ((), 1)
    assert await _bells() == []


@pytest.mark.usefixtures("patient_hsm")
async def test_deleting_ones_own_emergency_access_is_not_listed(client, memory_redis):
    from tests.test_breakglass import _setup
    from tests.test_breakglass_release import _auth, _grant

    token, family_id, member_id, _, _, conn_id = await _setup(client, "own-delete")
    grant_id = await _grant(client, token, family_id, member_id, conn_id)
    url = f"/families/{family_id}/break-glass-grants/{grant_id}"
    assert (await client.delete(url, headers=_auth(token))).status_code == 204

    ended = await after_secure(
        memory_redis, await _secure(await _user_id("owner-own-delete@example.com"))
    )

    assert ended.emergency_changes == ()


@pytest.mark.usefixtures("patient_hsm")
async def test_a_list_that_cannot_be_read_is_reported_and_claims_no_notice(
    client, memory_redis, monkeypatch
):
    user_id, headers, url, _ = await _grant_of_another_admin(client, "unread")
    await client.patch(url, json={"link_expires_days": 3}, headers=headers)
    monkeypatch.setattr(response, "_notify_admins", AsyncMock(side_effect=OSError("db")))

    ended = await after_secure(memory_redis, await _secure(user_id))

    # Everything else ended, so the person's own notice stays the complete one.
    assert (ended.emergency_changes, ended.failed) == (None, False)
    assert await _bells() == []


def test_the_notice_says_what_happens_to_emergency_access_of_others():
    for text in (SECURED_TEXT, SECURED_PARTIAL_TEXT):
        assert "emergency access that someone else set up, we left it as it was" in text
