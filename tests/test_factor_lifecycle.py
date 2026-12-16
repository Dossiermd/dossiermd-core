# ruff: noqa: F811 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""One factor proof, pending setup and atomic factor replacement.

Real routes on SQLite (host feedback). Lock order and races are proven on PostgreSQL in
tests/test_factor_lifecycle_pg.py; nothing here stands in for them.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from app import db
from app.config import get_settings
from app.models import AuthSecurityNotice, AuthSession, TotpUsedStep, User
from app.models.audit import AuditAction, AuditLog
from app.models.family import FamilyMember as FamilyMemberModel
from app.models.family import Membership
from app.models.schedule import Notification
from app.security import totp
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_session_enforcement_http import (
    _auth,
    _login,
    _native,
    enforced_mode,  # noqa: F401
)

START = 1_793_620_800  # 2026-11-02T12:00:00Z, a step boundary
TOTP_USED = {
    "code": "totp_used",
    "message": "That code was already used. Wait for a new code and try again.",
}


@pytest.fixture
def clock(monkeypatch):
    """The authenticator clock, frozen and steppable (one step = 30 s)."""
    state = SimpleNamespace(now=float(START))
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: state.now))

    def at_step(offset: int) -> int:
        state.now = float(START + 30 * offset)
        return int(state.now) // 30

    state.at_step = at_step
    return state


def _code(secret: str, clock) -> str:
    return totp._hotp(secret, int(clock.now) // 30)


async def _user(email: str) -> User:
    async with db.SessionLocal() as s:
        return (await s.scalars(select(User).where(User.email == email))).one()


async def _count(model, *where) -> int:
    async with db.SessionLocal() as s:
        return await s.scalar(select(func.count()).select_from(model).where(*where))


def _digest(value: str | None) -> str | None:
    return None if value is None else hashlib.sha256(value.encode()).hexdigest()


async def _factor_state(email: str) -> tuple:
    """Redacted committed factor authority: digests, versions and counts only."""
    user = await _user(email)
    return (
        user.totp_enabled,
        _digest(user.totp_secret),
        _digest(user.totp_pending_secret),
        _digest(user.totp_recovery),
        user.totp_recovery_generation,
        user.totp_recovery_acknowledged_at,
        user.token_version,
        await _count(AuthSession, AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)),
        await _count(TotpUsedStep, TotpUsedStep.user_id == user.id),
        await _count(AuthSecurityNotice, AuthSecurityNotice.user_id == user.id),
    )


async def _setup(client, pair: dict) -> str:
    reply = await client.post(
        "/auth/2fa/setup", json={"current_password": PASSWORD}, headers=_auth(pair["access_token"])
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["secret"]


async def _enable(client, pair: dict, code: str, password: str = PASSWORD):
    return await client.post(
        "/auth/2fa/enable",
        json={"current_password": password, "code": code},
        headers=_auth(pair["access_token"]),
    )


async def _disable(client, pair: dict, code: str, password: str | None = PASSWORD):
    body = {"code": code} | ({"current_password": password} if password is not None else {})
    return await client.post("/auth/2fa/disable", json=body, headers=_auth(pair["access_token"]))


async def _enabled_account(client, clock, email: str) -> tuple[dict, str, dict]:
    pair = await _register(client, email, f"{email}-device")
    secret = await _setup(client, pair)
    reply = await _enable(client, pair, _code(secret, clock))
    assert reply.status_code == 200, reply.text
    body = reply.json()
    _native(body["session"])
    return body["session"], secret, body


# --- setup writes only a pending secret -------------------------------------------------


@pytest.mark.security_foundation
async def test_enforced_setup_requires_the_password_and_writes_only_pending(
    client, enforced_mode, clock
):
    pair = await _register(client, "setup@example.com", "setup-device")
    headers = _auth(pair["access_token"])
    before = await _factor_state("setup@example.com")
    missing = await client.post("/auth/2fa/setup", headers=headers)
    assert missing.status_code == 400 and missing.json()["detail"] == "current password is required"
    wrong = await client.post(
        "/auth/2fa/setup", json={"current_password": "not it at all"}, headers=headers
    )
    assert wrong.status_code == 400 and wrong.json()["detail"] == "current password is incorrect"
    assert await _factor_state("setup@example.com") == before
    secret = await _setup(client, pair)
    user = await _user("setup@example.com")
    assert user.totp_secret is None and not user.totp_enabled
    assert user.totp_pending_secret is not None and secret not in user.totp_pending_secret
    assert user.totp_pending_created_at is not None
    assert user.token_version == before[6]  # setup is not a session boundary
    assert (await client.get("/me", headers=headers)).status_code == 200


async def test_prepare_setup_keeps_the_old_bodyless_call(client, clock):
    pair = await _register(client, "setup-prepare@example.com", "setup-prepare-device")
    reply = await client.post("/auth/2fa/setup", headers=_auth(pair["access_token"]))
    assert reply.status_code == 200, reply.text
    user = await _user("setup-prepare@example.com")
    assert user.totp_secret is None and user.totp_pending_secret is not None


async def test_setup_never_touches_an_enabled_factor(client, enforced_mode, clock):
    session, _, _ = await _enabled_account(client, clock, "setup-enabled@example.com")
    before = await _factor_state("setup-enabled@example.com")
    reply = await client.post(
        "/auth/2fa/setup",
        json={"current_password": PASSWORD},
        headers=_auth(session["access_token"]),
    )
    assert (
        reply.status_code == 400 and reply.json()["detail"] == "two-factor auth is already enabled"
    )
    assert await _factor_state("setup-enabled@example.com") == before


async def test_an_expired_pending_setup_cannot_enable(client, enforced_mode, clock):
    pair = await _register(client, "setup-expired@example.com", "setup-expired-device")
    secret = await _setup(client, pair)
    async with db.SessionLocal() as s:
        await s.execute(
            update(User)
            .where(User.email == "setup-expired@example.com")
            .values(totp_pending_created_at=datetime.now(UTC) - timedelta(minutes=11))
        )
        await s.commit()
    before = await _factor_state("setup-expired@example.com")
    reply = await _enable(client, pair, _code(secret, clock))
    assert reply.status_code == 400 and reply.json()["detail"] == "start setup first"
    assert await _factor_state("setup-expired@example.com") == before


# --- initial enable, reissue and disable replace the session ----------------------------


async def test_initial_enable_is_one_replacement_with_one_notice(client, enforced_mode, clock):
    email = "enable@example.com"
    pair = await _register(client, email, "enable-device")
    other = (await _login(client, email, "enable-other")).json()
    secret = await _setup(client, pair)
    before = await _user(email)
    reply = await _enable(client, pair, _code(secret, clock))
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert len(body["recovery_codes"]) == 10 and UUID(body["recovery_generation"])
    claims = _native(body["session"])
    user = await _user(email)
    assert user.totp_enabled and user.totp_pending_secret is None
    assert user.totp_secret == before.totp_pending_secret  # promoted unchanged
    assert user.totp_recovery_acknowledged_at is None
    assert user.token_version == before.token_version + 1 == claims["tv"]
    for old in (pair, other):
        assert (await client.get("/me", headers=_auth(old["access_token"]))).status_code == 401
    me = await client.get("/me", headers=_auth(body["session"]["access_token"]))
    assert me.status_code == 200
    assert await _count(TotpUsedStep, TotpUsedStep.user_id == user.id) == 1
    notices = await _count(
        AuthSecurityNotice,
        AuthSecurityNotice.user_id == user.id,
        AuthSecurityNotice.kind == "twofa_enable",
    )
    audits = await _count(
        AuditLog, AuditLog.action == AuditAction.twofa_enable, AuditLog.actor_id == str(user.id)
    )
    assert (notices, audits) == (1, 1)
    # The projected bell row reaches its owner (and only its owner) under its bell kind.
    async with db.SessionLocal() as s:
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
    bell = await client.get(
        f"/families/{family_id}/notifications", headers=_auth(body["session"]["access_token"])
    )
    assert bell.status_code == 200, bell.text
    assert "twofa_enable" in {n["kind"] for n in bell.json()}


async def test_one_step_cannot_authorize_two_changes(client, enforced_mode, clock):
    email = "step-once@example.com"
    session, secret, _ = await _enabled_account(client, clock, email)
    before = await _factor_state(email)
    replay = await _disable(client, session, _code(secret, clock))  # the enable's own step
    assert replay.status_code == 400 and replay.json()["detail"] == TOTP_USED
    assert await _factor_state(email) == before
    clock.at_step(1)
    off = await _disable(client, session, _code(secret, clock))
    assert off.status_code == 200, off.text
    _native(off.json()["session"])
    user = await _user(email)
    assert not user.totp_enabled and user.totp_secret is None and user.totp_recovery is None
    assert user.totp_recovery_generation is None and user.totp_recovery_acknowledged_at is None
    assert user.token_version == before[6] + 1
    assert (await client.get("/me", headers=_auth(session["access_token"]))).status_code == 401
    kinds = set(
        await _scalars(select(AuthSecurityNotice.kind).where(AuthSecurityNotice.user_id == user.id))
    )
    assert kinds == {"twofa_enable", "twofa_disable"}


async def _scalars(statement) -> list:
    async with db.SessionLocal() as s:
        return list(await s.scalars(statement))


async def test_reissue_replaces_codes_keeps_the_secret_and_says_so(client, enforced_mode, clock):
    email = "reissue@example.com"
    session, secret, first = await _enabled_account(client, clock, email)
    enabled_secret = (await _user(email)).totp_secret
    clock.at_step(1)
    reply = await _enable(client, session, _code(secret, clock))
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["recovery_generation"] != first["recovery_generation"]
    assert set(body["recovery_codes"]).isdisjoint(first["recovery_codes"])
    user = await _user(email)
    assert user.totp_secret == enabled_secret and user.totp_enabled
    assert user.totp_recovery_acknowledged_at is None
    kinds = sorted(
        await _scalars(select(AuthSecurityNotice.kind).where(AuthSecurityNotice.user_id == user.id))
    )
    assert kinds == ["twofa_enable", "twofa_recovery_reissue"]
    hashes = json.loads(user.totp_recovery)
    assert totp.hash_recovery_code(first["recovery_codes"][0]) not in hashes
    assert totp.hash_recovery_code(body["recovery_codes"][0]) in hashes


async def test_a_recovery_code_reissues_once(client, enforced_mode, clock):
    email = "reissue-recovery@example.com"
    session, _, first = await _enabled_account(client, clock, email)
    code = first["recovery_codes"][0]
    reply = await _enable(client, session, code)
    assert reply.status_code == 200, reply.text
    again = await _enable(client, reply.json()["session"], code)
    assert again.status_code == 400 and again.json()["detail"] == "invalid two-factor code"


async def test_disable_when_off_and_without_password_is_form_guidance(client, enforced_mode, clock):
    pair = await _register(client, "off@example.com", "off-device")
    off = await _disable(client, pair, "123456")
    assert off.status_code == 400 and off.json()["detail"] == "two-factor auth is not turned on"
    session, secret, _ = await _enabled_account(client, clock, "nopw@example.com")
    clock.at_step(1)
    before = await _factor_state("nopw@example.com")
    missing = await _disable(client, session, _code(secret, clock), password=None)
    assert missing.status_code == 400
    assert missing.json()["detail"] == "current password is required"
    wrong = await _disable(client, session, _code(secret, clock), password="not it at all")
    assert wrong.status_code == 400
    assert await _factor_state("nopw@example.com") == before


async def test_a_failed_replacement_rolls_everything_back(
    client, enforced_mode, clock, monkeypatch
):
    from app.services import sessions as core

    email = "rollback-factor@example.com"
    pair = await _register(client, email, "rollback-factor-device")
    secret = await _setup(client, pair)
    before = await _factor_state(email)

    async def broken(*args, **kwargs):
        raise RuntimeError("injected")

    real = core.create_session_locked
    monkeypatch.setattr(core, "create_session_locked", broken)
    reply = await _enable(client, pair, _code(secret, clock))
    assert reply.status_code == 500  # the step, codes, notice and cut all rolled back
    monkeypatch.setattr(core, "create_session_locked", real)
    assert await _factor_state(email) == before
    # Nothing was spent: the same code enables on an explicit retry.
    assert (await _enable(client, pair, _code(secret, clock))).status_code == 200


# --- one step across purposes ------------------------------------------------------------


async def test_a_signin_step_cannot_also_mint_a_pat(client, enforced_mode, clock):
    email = "step-pat@example.com"
    _, secret, _ = await _enabled_account(client, clock, email)
    clock.at_step(1)
    code = _code(secret, clock)
    login = (await _login(client, email, "step-pat-b")).json()
    assert login["totp_required"] is True
    verified = await client.post(
        "/auth/2fa/verify",
        json={"challenge": login["challenge"], "code": code},
        headers={"X-Device-Id": "step-pat-b"},
    )
    assert verified.status_code == 200, verified.text
    pat = await client.post(
        "/me/api-tokens",
        json={"name": "integration", "current_password": PASSWORD, "totp_code": code},
        headers=_auth(verified.json()["access_token"]),
    )
    assert pat.status_code == 400 and pat.json()["detail"] == TOTP_USED
    second = (await _login(client, email, "step-pat-c")).json()
    again = await client.post(
        "/auth/2fa/verify",
        json={"challenge": second["challenge"], "code": code},
        headers={"X-Device-Id": "step-pat-c"},
    )
    assert again.status_code == 400 and again.json()["detail"] == TOTP_USED


async def test_prepare_consumes_no_step(client, clock):
    pair = await _register(client, "prepare-step@example.com", "prepare-step-device")
    headers = _auth(pair["access_token"])
    secret = (await client.post("/auth/2fa/setup", headers=headers)).json()["secret"]
    code = _code(secret, clock)
    enabled = await client.post(
        "/auth/2fa/enable", json={"current_password": PASSWORD, "code": code}, headers=headers
    )
    assert enabled.status_code == 200, enabled.text
    # The prepare first enable ends every session and returns the caller's fresh JWT
    # pair, not an enforce session envelope.
    session = enabled.json()["session"]
    assert "transport" not in session and "session_id" not in session
    headers = _auth(session["access_token"])
    off = await client.post("/auth/2fa/disable", json={"code": code}, headers=headers)
    assert off.status_code == 204, off.text
    assert await _count(TotpUsedStep) == 0


# --- passkeys require user verification -------------------------------------------------


@pytest.mark.parametrize(("mode", "expected"), [("prepare", "preferred"), ("enforce", "required")])
async def test_passkey_options_require_user_verification(client, clock, request, mode, expected):
    from tests.test_passkeys import redis as _redis_fixture

    _redis_fixture.__wrapped__(client)
    if mode == "enforce":
        request.getfixturevalue("enforced_mode")
    pair = await _register(client, f"uv-{mode}@example.com", "uv-device")
    begin = await client.post(
        "/auth/passkeys/register/begin",
        json={"current_password": PASSWORD},
        headers=_auth(pair["access_token"]),
    )
    assert begin.status_code == 200, begin.text
    assert begin.json()["authenticatorSelection"]["userVerification"] == expected
    login = await client.post("/auth/passkeys/login/begin", json={})
    assert login.status_code == 200, login.text
    assert login.json()["options"]["userVerification"] == expected


async def test_passkey_verifiers_demand_user_verification(monkeypatch):
    """Every verifier passes an explicit require_user_verification: True at step-up, and
    the enforce gate for sign-in and enrolment (RP, origin and
    sign-count checks are unchanged)."""
    import ast
    import inspect

    from app.services import passkeys

    calls = [
        node
        for node in ast.walk(ast.parse(inspect.getsource(passkeys)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("verify_registration_response", "verify_authentication_response")
    ]
    assert {c.func.id for c in calls} == {
        "verify_registration_response",
        "verify_authentication_response",
    }
    for call in calls:
        flag = {k.arg: k.value for k in call.keywords}.get("require_user_verification")
        assert flag is not None, call.func.id
        assert (isinstance(flag, ast.Constant) and flag.value is True) or (
            isinstance(flag, ast.Call) and getattr(flag.func, "id", "") == "_uv_required"
        ), call.func.id
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    assert passkeys._uv_required() is False
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    assert passkeys._uv_required() is True


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
async def test_a_signed_uv0_passkey_assertion_is_refused_only_in_enforce(
    client, clock, monkeypatch, mode
):
    """The plan's validly signed UV=0 fixture: prepare keeps today's sign-in for a no-PIN
    key; enforce refuses it and issues nothing."""
    from tests.recent_auth_cases import add_passkey, assertion
    from tests.test_passkeys import redis as _redis_fixture

    _redis_fixture.__wrapped__(client)
    email = f"uv0-{mode}@example.com"
    await _register(client, email, f"uv0-{mode}-device")
    if mode == "enforce":
        for name, value in (
            ("session_mode", "enforce"),
            ("auth_region", "eu"),
            ("auth_user_issuer", "https://app.eu.example.org"),
            ("auth_user_audience", "dossiermd:eu:user"),
            ("auth_admin_issuer", "https://admin.eu.example.org"),
            ("auth_admin_audience", "dossiermd:eu:admin"),
            ("auth_deployment_epoch", UUID(int=701)),
        ):
            monkeypatch.setattr(get_settings(), name, value)
    user = await _user(email)
    credential = await add_passkey(SimpleNamespace(user_id=user.id))
    begin = await client.post("/auth/passkeys/login/begin", json={})
    assert begin.status_code == 200, begin.text
    sessions_before = await _count(AuthSession)
    reply = await client.post(
        "/auth/passkeys/login/complete",
        json={
            "handle": begin.json()["handle"],
            "credential": assertion(credential, begin.json()["options"], uv=False),
        },
        headers={"X-Device-Id": f"uv0-{mode}-device"},
    )
    if mode == "prepare":
        assert reply.status_code == 200, reply.text
        assert reply.json()["access_token"]
    else:
        assert reply.status_code in (400, 401), reply.text
        assert await _count(AuthSession) == sessions_before


async def test_a_pending_setup_that_expires_before_the_lock_changes_nothing(
    client, enforced_mode, clock, monkeypatch
):
    """The preflight saw a live pending setup; ten minutes passed before the account lock.
    The locked recheck refuses with the setup copy and nothing is spent or enabled."""
    import app.api.auth as auth_api
    from app.services import api_key

    email = "pending-ttl@example.com"
    pair = await _register(client, email, "pending-ttl-device")
    secret = await _setup(client, pair)
    before = await _factor_state(email)
    real_lock = auth_api.lock_credential_user

    async def expire_then_lock(session, user_id, **kwargs):
        async with db.SessionLocal() as other:
            await other.execute(
                update(User)
                .where(User.id == user_id)
                .values(totp_pending_created_at=datetime.now(UTC) - timedelta(minutes=11))
            )
            await other.commit()
        return await real_lock(session, user_id, **kwargs)

    monkeypatch.setattr(auth_api, "lock_credential_user", expire_then_lock)
    reply = await _enable(client, pair, _code(secret, clock))
    monkeypatch.setattr(auth_api, "lock_credential_user", real_lock)
    assert reply.status_code == 400 and reply.json()["detail"] == "start setup first", reply.text
    after = await _factor_state(email)
    assert after == before  # pending digest unchanged, no step, no tv, no notice
    assert api_key.lock_credential_user is not None


async def test_a_co_member_never_sees_another_users_security_notices(client, enforced_mode, clock):
    from app.models.family import Role

    owner = await _register(client, "notice-owner@example.com", "notice-owner-device")
    other = await _register(client, "notice-other@example.com", "notice-other-device")
    owner_user, other_user = (
        await _user("notice-owner@example.com"),
        await _user("notice-other@example.com"),
    )
    async with db.SessionLocal() as s:
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == owner_user.id)
        )
        member_id = await s.scalar(
            select(FamilyMemberModel.id).where(
                FamilyMemberModel.family_id == family_id,
                FamilyMemberModel.user_id == owner_user.id,
            )
        )
        s.add(Membership(user_id=other_user.id, family_id=family_id, role=Role.member))
        for kind in ("session_reuse", "twofa_enable", "twofa_disable", "twofa_reissue"):
            s.add(
                Notification(
                    family_id=family_id,
                    member_id=member_id,
                    user_id=owner_user.id,
                    kind=kind,
                    due_on=datetime.now(UTC).date(),
                )
            )
        await s.commit()
    kinds = {"session_reuse", "twofa_enable", "twofa_disable", "twofa_reissue"}
    mine = await client.get(
        f"/families/{family_id}/notifications", headers=_auth(owner["access_token"])
    )
    theirs = await client.get(
        f"/families/{family_id}/notifications", headers=_auth(other["access_token"])
    )
    assert mine.status_code == theirs.status_code == 200, (mine.text, theirs.text)
    assert kinds <= {n["kind"] for n in mine.json()}
    assert not kinds & {n["kind"] for n in theirs.json()}


# --- notice kinds, migration, rewrap ----------------------------------------------------


def test_bell_kinds_are_listed_and_allowed_through_private_egress():
    from app.api.schedule import _SECURITY_KINDS
    from app.services.auth_security_notices import BELL_KINDS
    from app.services.private_egress import _OPERATIONAL_NOTICES

    assert set(BELL_KINDS.values()) <= set(_SECURITY_KINDS)
    assert set(BELL_KINDS.values()) <= set(_OPERATIONAL_NOTICES)
    assert all(len(kind) <= Notification.kind.type.length for kind in BELL_KINDS.values())


async def test_master_key_rewrap_covers_pending_setups(client, enforced_mode, clock):
    import base64
    import os

    from app.security.kms import LocalKMS, get_kms
    from app.security.rotation import rewrap_all_totp_secrets

    pair = await _register(client, "rewrap@example.com", "rewrap-device")
    secret = await _setup(client, pair)
    new_kms = LocalKMS(os.urandom(32))
    async with db.SessionLocal() as s:
        done, skipped = await rewrap_all_totp_secrets(s, get_kms(), new_kms)
        await s.commit()
    assert (done, skipped) == (1, 0)
    user = await _user("rewrap@example.com")
    wrapped = base64.b64decode(user.totp_pending_secret)
    plain = await new_kms.unwrap_async(wrapped, aad=f"totp:{user.id}".encode())
    assert plain.decode() == secret


def test_factor_and_notice_copy_is_the_shared_fixture():
    from pathlib import Path

    from app.services.auth_security_notices import NOTICE_COPY
    from app.services.factors import TOTP_USED as SERVER_TOTP_USED

    fixture = json.loads(
        (Path(__file__).parent / "fixtures/auth_messages_v1.json").read_text(encoding="utf-8")
    )["constants"]
    assert fixture["TOTP_USED"] == SERVER_TOTP_USED == TOTP_USED["message"]
    for kind, (title, body) in {
        "session_reuse": ("SESSION_REUSE_TITLE", "SESSION_REUSE_NOTICE"),
        "twofa_enable": ("TWOFA_ENABLED_TITLE", "TWOFA_ENABLED_NOTICE"),
        "twofa_disable": ("TWOFA_DISABLED_TITLE", "TWOFA_DISABLED_NOTICE"),
        "twofa_recovery_reissue": ("TWOFA_REISSUE_TITLE", "TWOFA_RECOVERY_REISSUE"),
    }.items():
        assert NOTICE_COPY[kind] == (fixture[title], fixture[body]), kind


async def test_step_up_keeps_the_typed_totp_used_refusal(client, enforced_mode, clock):
    """A spent step at step-up answers 400 `totp_used`, not the generic reauth refusal."""
    from tests.test_passkeys import redis as _redis_fixture

    _redis_fixture.__wrapped__(client)
    email = "step-up-used@example.com"
    session, secret, _ = await _enabled_account(client, clock, email)
    user = await _user(email)
    async with db.SessionLocal() as s:
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
    reply = await client.post(
        "/auth/step-up",
        headers=_auth(session["access_token"]),
        json={
            "purpose": "bulk_egress",
            "family_id": str(family_id),
            "current_password": PASSWORD,
            "totp_code": _code(secret, clock),  # the step the enable already spent
        },
    )
    assert reply.status_code == 400, reply.text
    assert reply.json()["detail"] == TOTP_USED


async def test_passkey_completion_spends_the_exact_begin_step(
    client, enforced_mode, clock, monkeypatch
):
    """Begin stores the proven step, never the code; completion spends that step, so the same
    code cannot then mint a PAT (400 totp_used)."""
    from unittest.mock import Mock

    from app.services import passkeys
    from tests.test_passkeys import redis as _redis_fixture

    _redis_fixture.__wrapped__(client)
    email = "passkey-step@example.com"
    session, secret, _ = await _enabled_account(client, clock, email)
    clock.at_step(1)
    code = _code(secret, clock)
    headers = _auth(session["access_token"])
    begin = await client.post(
        "/auth/passkeys/register/begin",
        json={"current_password": PASSWORD, "totp_code": code},
        headers=headers,
    )
    assert begin.status_code == 200, begin.text
    assert await _count(TotpUsedStep) == 1  # begin spends nothing (the enable's step only)
    monkeypatch.setattr(
        passkeys,
        "verify_registration_response",
        Mock(
            return_value=SimpleNamespace(
                credential_id=b"k1", credential_public_key=b"key", sign_count=0
            )
        ),
    )
    complete = await client.post(
        "/auth/passkeys/register/complete", json={"credential": {}, "name": "Key"}, headers=headers
    )
    assert complete.status_code == 201, complete.text
    assert await _count(TotpUsedStep) == 2
    pat = await client.post(
        "/me/api-tokens",
        json={"name": "integration", "current_password": PASSWORD, "totp_code": code},
        headers=headers,
    )
    assert pat.status_code == 400 and pat.json()["detail"] == TOTP_USED
