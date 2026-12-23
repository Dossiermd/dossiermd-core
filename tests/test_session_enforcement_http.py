"""Enforce HTTP issuers, native refresh and logout, step-up refusals.

Real routes on SQLite (host feedback). Lock and race claims are proven on PostgreSQL in
tests/test_session_enforcement_pg.py; nothing here stands in for them.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import jwt as pyjwt
import pytest
from sqlalchemy import func, select, update

from app import db
from app.config import get_settings
from app.models import AuthSession, RefreshCredential, User, UserDevice
from app.models.audit import AuditAction, AuditLog
from app.security import totp
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.session_cases import request_id
from tests.test_auth_session_end import PASSWORD, _register


async def _verify_link(client, token, body=None, headers=None):  # type: ignore[no-untyped-def]
    """Open the mailed /verify-email#token= link, then confirm with its handle."""
    opened = await client.post(
        "/capabilities/open", json={"purpose": "verify_email", "token": token}
    )
    if opened.status_code != 200:
        return opened
    return await client.post(
        "/capabilities/verify_email/confirm",
        json=body or {},
        headers={**(headers or {}), "X-Capability-Handle": opened.json()["handle"]},
    )


NEW_PASSWORD = "a brand new passphrase 123"
ISSUER = "https://app.eu.example.org"
AUDIENCE = "dossiermd:eu:user"


@pytest.fixture(autouse=True)
def _roomy_store_deadline(monkeypatch):
    """No test here is about the auth store's 1 s deadline (none stalls the store), but every
    one registers accounts through it: a loaded CI runner stalled the event loop ~2 s inside
    /auth/register's admission window and the route answered 503."""
    from app.services import ratelimit

    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 5)


@pytest.fixture
def enforced_mode(monkeypatch):
    """Enforce with a trusted fixture namespace/epoch; monkeypatch restores prepare."""
    return enforce_session_mode(monkeypatch)


def enforce_session_mode(monkeypatch):
    """The ``enforced_mode`` fixture's body, for a helper that needs it for one case only."""
    settings = get_settings()
    for name, value in (
        ("session_mode", "enforce"),
        ("email_verification", False),
        ("auth_region", "eu"),
        ("auth_user_issuer", ISSUER),
        ("auth_user_audience", AUDIENCE),
        ("auth_admin_issuer", "https://admin.eu.example.org"),
        ("auth_admin_audience", "dossiermd:eu:admin"),
        ("auth_deployment_epoch", UUID(int=701)),
    ):
        monkeypatch.setattr(settings, name, value)
    return SimpleNamespace(settings=settings, request_id=request_id)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _claims(token: str) -> dict:
    return pyjwt.decode(token, options={"verify_signature": False})


def _native(body: dict) -> dict:
    """One committed opaque session: no refresh JWT, audience-bound session access."""
    assert body["transport"] == "native", body
    assert body["refresh_token"].startswith("dmr1.eu.user.")
    assert body["refresh_token"].count(".") == 3  # opaque, never a JWT
    claims = _claims(body["access_token"])
    assert (claims["aud"], claims["iss"], claims["realm"]) == (AUDIENCE, ISSUER, "user")
    assert claims["sid"] == body["session_id"] and {"did", "de", "tv"} <= set(claims)
    return claims


async def _rows(model, *conditions) -> list:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(model).where(*conditions)))


async def _live(user_id) -> list[AuthSession]:
    return await _rows(
        AuthSession, AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
    )


async def _user(email: str) -> User:
    async with db.SessionLocal() as session:
        return (await session.scalars(select(User).where(User.email == email))).one()


async def _login(client, email: str, device: str, password: str = PASSWORD):
    return await client.post(
        "/auth/login", json={"email": email, "password": password}, headers={"X-Device-Id": device}
    )


def _code(secret: str, step: int = 0) -> str:
    """The TOTP for the current step plus ``step``; enrolment spends its code (replay guard),
    so a later sign-in uses a later step than the enable did. It reads the TOTP module's own
    clock, so a test that pins that clock gets codes for the pinned step."""
    return totp._hotp(secret, int(totp.time.time()) // 30 + step)


# --- Every patient issuer in enforce ------------------------------------------


async def test_instant_signup_and_password_login_issue_opaque_sessions(client, enforced_mode):
    first = await _register(client, "issuer-a@example.com", "issuer-device-a")
    claims = _native(first)
    assert first["recovery_code"]
    assert (await client.get("/me", headers=_auth(first["access_token"]))).status_code == 200
    user = await _user("issuer-a@example.com")
    assert user.token_version == 0 and claims["tv"] == 0
    [chain] = await _live(user.id)
    assert str(chain.id) == first["session_id"]
    assert len(await _rows(RefreshCredential, RefreshCredential.session_id == chain.id)) == 1

    other = await _login(client, "issuer-a@example.com", "issuer-device-b")
    assert other.status_code == 200, other.text
    _native(other.json())
    same = await _login(client, "issuer-a@example.com", "issuer-device-a")
    assert same.status_code == 200, same.text
    _native(same.json())
    # A fresh sign-in on the same install retires its chain and advances its epoch once.
    assert (await client.get("/me", headers=_auth(first["access_token"]))).status_code == 401
    live = await _live(user.id)
    assert {str(row.id) for row in live} == {other.json()["session_id"], same.json()["session_id"]}
    assert (await _user("issuer-a@example.com")).token_version == 0


async def test_missing_install_id_gets_a_revocable_device_and_unknown_device_audit(
    client, enforced_mode
):
    await _register(client, "no-install@example.com", "issuer-device-c")
    reply = await client.post(
        "/auth/login", json={"email": "no-install@example.com", "password": PASSWORD}
    )
    assert reply.status_code == 200, reply.text
    claims = _native(reply.json())
    [device] = await _rows(UserDevice, UserDevice.id == UUID(claims["did"]))
    assert device.revoked_at is None
    actions = {row.action for row in await _rows(AuditLog, AuditLog.actor_id == claims["sub"])}
    assert AuditAction.login_unknown_device in actions


async def test_second_factor_challenge_issues_nothing_then_completion_one_session(
    client, enforced_mode, monkeypatch
):
    # Pin the authenticator clock mid-step: on the real clock the enable's code (a step back,
    # so the sign-in's step differs from it) went out of the ±1 window whenever the request
    # crossed a 30-second boundary.
    pinned = (int(time.time()) // 30) * 30 + 15
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: pinned))
    signup = await _register(client, "factor@example.com", "factor-device-a")
    headers = _auth(signup["access_token"])
    secret = (
        await client.post("/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD})
    ).json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": PASSWORD},
        headers=headers,
    )
    assert enabled.status_code == 200, enabled.text
    user = await _user("factor@example.com")
    before = len(await _rows(AuthSession, AuthSession.user_id == user.id))
    login = await _login(client, "factor@example.com", "factor-device-b")
    assert login.status_code == 200, login.text
    assert set(login.json()) == {"totp_required", "challenge"}
    assert not login.headers.get_list("set-cookie")
    assert len(await _rows(AuthSession, AuthSession.user_id == user.id)) == before
    done = await client.post(
        "/auth/2fa/verify",
        # Enabling spent this step (replay protection); the next one is inside the window.
        json={
            "challenge": login.json()["challenge"],
            "code": _code(secret, 1),
        },
        headers={"X-Device-Id": "factor-device-b"},
    )
    assert done.status_code == 200, done.text
    _native(done.json())
    assert len(await _rows(AuthSession, AuthSession.user_id == user.id)) == before + 1


@pytest.mark.parametrize("factor", [False, True], ids=["passkey", "passkey_then_totp"])
async def test_passkey_signin_issues_a_session_or_only_a_factor_challenge(
    client, enforced_mode, monkeypatch, factor
):
    from unittest.mock import Mock

    from app.deps import get_redis
    from app.main import app
    from app.models import WebauthnCredential
    from app.services import passkeys
    from tests.test_auth_step_up import MemoryRedis

    email = f"passkey-{int(factor)}@example.com"
    signup = await _register(client, email, "passkey-device-a")
    if factor:
        headers = _auth(signup["access_token"])
        secret = (
            await client.post(
                "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
            )
        ).json()["secret"]
        enabled = await client.post(
            "/auth/2fa/enable",
            json={"code": _code(secret), "current_password": PASSWORD},
            headers=headers,
        )
        assert enabled.status_code == 200, enabled.text
    user = await _user(email)
    async with db.SessionLocal() as session:
        session.add(
            WebauthnCredential(
                user_id=user.id, credential_id="dGVzdA", public_key=b"key", sign_count=0
            )
        )
        await session.commit()
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    monkeypatch.setattr(
        passkeys,
        "verify_authentication_response",
        Mock(return_value=SimpleNamespace(new_sign_count=1)),
    )
    handle = (await client.post("/auth/passkeys/login/begin", json={})).json()["handle"]
    before = len(await _rows(AuthSession, AuthSession.user_id == user.id))
    reply = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": handle, "credential": {"id": "dGVzdA"}},
        headers={"X-Device-Id": "passkey-device-b"},
    )
    assert reply.status_code == 200, reply.text
    after = len(await _rows(AuthSession, AuthSession.user_id == user.id))
    if factor:
        assert set(reply.json()) == {"totp_required", "challenge"}
        assert after == before  # before the second factor: a challenge only, zero sessions
    else:
        _native(reply.json())
        assert after == before + 1


async def test_verify_first_signup_by_code_and_by_link(client, enforced_mode, mail, monkeypatch):
    monkeypatch.setattr(enforced_mode.settings, "email_verification", True)

    def body(email):
        return {
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        }

    started = await client.post("/auth/register", json=body("by-code@example.com"))
    assert started.status_code == 202, started.text
    await mail.flush()
    coded = await client.post(
        "/auth/register/verify",
        json={
            "email": "by-code@example.com",
            "code": mail.last_code("by-code@example.com"),
            "password": PASSWORD,
        },
    )
    assert coded.status_code == 201, coded.text
    _native(coded.json())
    assert coded.json()["recovery_code"]

    assert (
        await client.post("/auth/register", json=body("by-link@example.com"))
    ).status_code == 202
    await mail.flush()
    linked = await _verify_link(
        client, mail.last_link_token("by-link@example.com"), {"password": PASSWORD}
    )
    assert linked.status_code == 200, linked.text
    _native(linked.json())
    assert linked.json()["purpose"] == "signup"
    assert linked.json()["email"] == "by-link@example.com"
    assert linked.json()["recovery_code"]
    for email in ("by-code@example.com", "by-link@example.com"):
        assert len(await _live((await _user(email)).id)) == 1


@pytest.fixture
def handle_store():
    """Capability handle keys in memory (the same double tests/test_capability_actions.py uses)."""
    from app.deps import get_redis
    from app.main import app
    from tests.capability_helpers import HandleStore

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


async def _browser_signin(client, origin: str) -> dict[str, str]:
    """The web client's context handshake: read the tab's context, reserve a sign-in epoch.
    The fixture is plain http, so the Secure context cookie is carried by hand."""
    browser = {"Origin": origin, "X-DossierMD-CSRF": "1", "X-Session-Transport": "browser"}
    read = await client.post("/auth/browser-context", json={"action": "read"}, headers=browser)
    assert read.status_code == 200, read.text
    (cookie,) = [
        c.split(";", 1)[0]
        for c in read.headers.get_list("set-cookie")
        if c.startswith("__Host-dossier-context=")
    ]
    browser |= {"Cookie": cookie}
    epoch = read.json()["epoch"]
    begun = await client.post(
        "/auth/browser-context",
        json={"action": "begin_signin", "expected_epoch": epoch, "operation_id": request_id(91)},
        headers=browser | {"X-Auth-Context-Epoch": str(epoch)},
    )
    assert begun.status_code == 200, begun.text
    return browser | {"X-Auth-Context-Epoch": str(begun.json()["epoch"])}


@pytest.mark.parametrize("transport", ["native", "browser"])
async def test_verify_email_handle_signup_issues_one_session(
    client, enforced_mode, mail, monkeypatch, handle_store, transport
):
    """The capability handle is the same issuer as /auth/email/verify-link (enforce mode)."""
    from tests.capability_helpers import open_handle

    monkeypatch.setattr(enforced_mode.settings, "email_verification", True)
    origin = "https://app.eu.example.org"
    monkeypatch.setattr(enforced_mode.settings, "browser_user_origins", [origin])
    email = f"by-handle-{transport}@example.com"
    started = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    handle = await open_handle(client, "verify_email", mail.last_link_token(email))
    headers = {"X-Capability-Handle": handle, "X-Device-Id": f"handle-device-{transport}"}
    if transport == "browser":
        headers |= await _browser_signin(client, origin)
    done = await client.post(
        "/capabilities/verify_email/confirm", json={"password": PASSWORD}, headers=headers
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["purpose"], body["email"]) == ("signup", email) and body["recovery_code"]
    user = await _user(email)
    live = await _live(user.id)
    assert len(live) == 1
    if transport == "native":
        claims = _native(body)
        assert claims["sid"] == str(live[0].id)
        assert not done.headers.get_list("set-cookie")
    else:
        assert body["transport"] == "browser" and "refresh_token" not in body
        assert body["session_id"] == str(live[0].id)
        assert any(
            c.startswith("__Host-dossier-refresh=") for c in done.headers.get_list("set-cookie")
        )
        credentials = await _rows(RefreshCredential, RefreshCredential.session_id == live[0].id)
        assert len(credentials) == 1
        assert live[0].device_id is not None
        assert [d.id for d in await _rows(UserDevice, UserDevice.user_id == user.id)] == [
            live[0].device_id
        ]


async def _owner_family(client, email: str) -> tuple[dict, str]:
    owner = await _register(client, email, "owner-device-a")
    me = await client.get("/me", headers=_auth(owner["access_token"]))
    return owner, me.json()["units"][0]["id"]


async def test_invitation_join_and_graduation_issue_sessions_and_keep_inbox_proof(
    client, enforced_mode, mail
):
    owner, family_id = await _owner_family(client, "inviter@example.com")
    headers = _auth(owner["access_token"])
    invite = await client.post(
        f"/units/{family_id}/invitations",
        json={"email": "joiner@example.com", "role": "member"},
        headers=headers,
    )
    assert invite.status_code == 201, invite.text
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "display_name": "Joiner",
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text
    assert joined.json()["kind"] == "accepted"
    _native(joined.json())
    joiner = await _user("joiner@example.com")
    assert joiner.email_verified_at is not None and len(await _live(joiner.id)) == 1

    person = await client.post(
        f"/families/{family_id}/members",
        headers=headers,
        json={"display_name": "Grown up", "relationship_label": "Child"},
    )
    assert person.status_code == 201, person.text
    handover = await client.post(
        f"/families/{family_id}/members/{person.json()['id']}/graduation-invite",
        headers=headers,
        json={"email": "graduate@example.com"},
    )
    assert handover.status_code == 201, handover.text
    graduated = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": handover.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert graduated.status_code == 201, graduated.text
    assert graduated.json()["kind"] == "graduated" and graduated.json()["recovery_code"]
    _native(graduated.json())
    graduate = await _user("graduate@example.com")
    assert len(await _live(graduate.id)) == 1


async def test_password_replacement_cuts_every_chain_once_and_keeps_the_caller(
    client, enforced_mode
):
    mine = await _register(client, "replace@example.com", "replace-device-a")
    theirs = (await _login(client, "replace@example.com", "replace-device-b")).json()
    user = await _user("replace@example.com")
    [device_a] = await _rows(
        UserDevice, UserDevice.id == UUID(_claims(mine["access_token"])["did"])
    )

    wrong = await client.post(
        "/auth/change-password",
        json={"current_password": "not the password at all", "new_password": NEW_PASSWORD},
        headers={**_auth(mine["access_token"]), "X-Device-Id": "replace-device-a"},
    )
    # A wrong step-up is a form error, never a 401/403 the clients read as session end.
    assert wrong.status_code == 400, wrong.text
    assert wrong.json()["detail"] == "current password is incorrect"
    assert (await client.get("/me", headers=_auth(mine["access_token"]))).status_code == 200

    replaced = await client.post(
        "/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_auth(mine["access_token"]),
    )
    assert replaced.status_code == 200, replaced.text
    claims = _native(replaced.json())
    assert claims["tv"] == 1 and claims["did"] == str(device_a.id)
    assert (await _user("replace@example.com")).token_version == 1
    for old in (mine, theirs):
        assert (await client.get("/me", headers=_auth(old["access_token"]))).status_code == 401
    assert (
        await client.get("/me", headers=_auth(replaced.json()["access_token"]))
    ).status_code == 200
    [live] = await _live(user.id)
    assert str(live.id) == replaced.json()["session_id"]
    [device_a_after] = await _rows(UserDevice, UserDevice.id == device_a.id)
    assert device_a_after.auth_epoch == device_a.auth_epoch + 1
    retired = await _rows(
        AuthSession, AuthSession.user_id == user.id, AuthSession.revoked_at.is_not(None)
    )
    assert len(retired) == 2  # signup on A and sign-in on B; A gets the replacement
    for credential in await _rows(
        RefreshCredential, RefreshCredential.session_id.in_([row.id for row in retired])
    ):
        assert credential.retry_envelope is None
    assert (
        await _login(client, "replace@example.com", "replace-device-c", NEW_PASSWORD)
    ).status_code == 200


DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


async def test_failed_issuance_commit_returns_no_credential_and_leaves_no_rows(
    client, enforced_mode, monkeypatch
):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession

    original = AsyncSession.commit

    async def failing_commit(self):
        if self.info.pop("fail", False):
            raise OperationalError("COMMIT", {}, Exception("fictional outage"))
        return await original(self)

    from app.services import sessions as core

    created = core.create_session_locked

    async def marked(session, **kwargs):
        session.info["fail"] = True
        return await created(session, **kwargs)

    monkeypatch.setattr(core, "create_session_locked", marked)
    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    reply = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "outage@example.com",
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
        headers={"X-Device-Id": "outage-device-a"},
    )
    monkeypatch.setattr(AsyncSession, "commit", original)
    assert reply.status_code == 503, reply.text
    assert reply.json()["detail"]["code"] == "session_unavailable"
    assert reply.headers["Retry-After"] == "5"
    assert "access_token" not in reply.text and "refresh_token" not in reply.text
    async with db.SessionLocal() as session:
        for model in (User, AuthSession, RefreshCredential, UserDevice):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


# --- Native /auth/refresh in enforce ----------------------------------------


async def _refresh(client, refresh_token: str, operation: str | None):
    body = {"refresh_token": refresh_token}
    if operation is not None:
        body["request_id"] = operation
    return await client.post("/auth/refresh", json=body)


async def _expire_grace(session_id: str) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(RefreshCredential)
            .where(RefreshCredential.session_id == UUID(session_id))
            .where(RefreshCredential.consumed_at.is_not(None))
            .values(grace_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_native_refresh_rotates_and_accepted_retries_get_one_successor(client, enforced_mode):
    first = await _register(client, "rotate@example.com", "rotate-device-a")
    rotated = await _refresh(client, first["refresh_token"], request_id(1))
    assert rotated.status_code == 200, rotated.text
    claims = _native(rotated.json())
    assert rotated.json()["session_id"] == first["session_id"]
    assert rotated.json()["refresh_generation"] == 1
    assert rotated.json()["refresh_token"] != first["refresh_token"]
    # The same and a different request ID inside grace both recover the one successor.
    for operation in (request_id(1), request_id(2)):
        again = await _refresh(client, first["refresh_token"], operation)
        assert again.status_code == 200, again.text
        assert again.json()["refresh_token"] == rotated.json()["refresh_token"]
    [current] = await _rows(
        RefreshCredential,
        RefreshCredential.session_id == UUID(first["session_id"]),
        RefreshCredential.generation == 0,
    )
    assert len(current.accepted_request_id_hashes) == 2
    assert len(await _rows(RefreshCredential)) == 2  # one successor, never a second
    me = await client.get("/me", headers=_auth(rotated.json()["access_token"]))
    assert me.status_code == 200 and claims["tv"] == 0


async def test_native_reuse_after_grace_revokes_the_whole_chain_but_not_a_sibling(
    client, enforced_mode
):
    from app.models import AuthSecurityNotice

    first = await _register(client, "reuse@example.com", "reuse-device-a")
    sibling = (await _login(client, "reuse@example.com", "reuse-device-b")).json()
    successor = (await _refresh(client, first["refresh_token"], request_id(1))).json()
    await _expire_grace(first["session_id"])
    reused = await _refresh(client, first["refresh_token"], request_id(2))
    assert reused.status_code == 401 and reused.json()["detail"]["code"] == "revoked"
    refused = await _refresh(client, successor["refresh_token"], request_id(3))
    assert refused.status_code == 401 and refused.json()["detail"]["code"] == "revoked"
    assert (await client.get("/me", headers=_auth(successor["access_token"]))).status_code == 401
    assert (await client.get("/me", headers=_auth(sibling["access_token"]))).status_code == 200
    assert (await _refresh(client, sibling["refresh_token"], request_id(4))).status_code == 200
    user = await _user("reuse@example.com")
    assert user.token_version == 0  # targeted reuse never cuts the account
    [notice] = await _rows(AuthSecurityNotice, AuthSecurityNotice.user_id == user.id)
    assert notice.event_key == f"refresh_reuse:{first['session_id']}"
    assert len(await _rows(AuditLog, AuditLog.action == AuditAction.session_reuse)) == 1
    for credential in await _rows(
        RefreshCredential, RefreshCredential.session_id == UUID(first["session_id"])
    ):
        assert credential.retry_envelope is None


async def test_refresh_admission_refuses_without_spending_the_credential(
    client, enforced_mode, memory_auth_policy
):
    token = (await _register(client, "budget@example.com", "budget-device-a"))["refresh_token"]
    for step in range(10):
        reply = await _refresh(client, token, request_id(10 + step))
        assert reply.status_code == 200, (step, reply.text)
        token = reply.json()["refresh_token"]
    limited = await _refresh(client, token, request_id(30))
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    # The refused presentation consumed nothing: after the window it still rotates.
    memory_auth_policy.advance(61)
    assert (await _refresh(client, token, request_id(31))).status_code == 200


async def test_explicit_malformed_request_id_never_enters_compatibility(client, enforced_mode):
    first = await _register(client, "malformed@example.com", "malformed-device-a")
    for operation in ("short", "A" * 44, request_id(1) + "="):
        refused = await _refresh(client, first["refresh_token"], operation)
        assert refused.status_code == 422, refused.text
    assert (await _refresh(client, first["refresh_token"], request_id(1))).status_code == 200


async def test_a_native_refresh_without_a_request_id_asks_for_an_upgrade(client, enforced_mode):
    first = await _register(client, "old-build@example.com", "old-build-device-a")
    reply = await _refresh(client, first["refresh_token"], None)
    assert reply.status_code == 426, reply.text
    assert reply.json()["detail"]["code"] == "client_upgrade_required"
    # Nonterminal and nothing consumed: an upgraded client continues the same chain.
    assert (await _refresh(client, first["refresh_token"], request_id(1))).status_code == 200


@pytest.mark.parametrize("operation", [None, request_id(73)], ids=["no_request_id", "request_id"])
async def test_a_prepare_jwt_at_enforce_answers_refresh_expired_and_changes_nothing(
    client, enforced_mode, monkeypatch, operation
):
    """It means sign in again and keep native data, never a wipe; no session comes from it."""
    settings = enforced_mode.settings
    monkeypatch.setattr(settings, "session_mode", "prepare")
    pair = await _register(client, "prepare-jwt@example.com", "prepare-jwt-a")
    monkeypatch.setattr(settings, "session_mode", "enforce")
    assert pair["refresh_token"].count(".") == 2  # a JWT, not an opaque credential
    reply = await _refresh(client, pair["refresh_token"], operation)
    assert reply.status_code == 401
    # Exactly what Android SessionEnd.kt / iOS SessionEnd.swift read: detail.code.
    assert reply.json() == {
        "detail": {"code": "refresh_expired", "message": "Sign in again to continue."}
    }
    signed_out = await client.post("/auth/logout", json={"refresh_token": pair["refresh_token"]})
    assert signed_out.status_code == 204
    user = await _user("prepare-jwt@example.com")
    assert user.token_version == 0
    assert await _rows(AuthSession, AuthSession.user_id == user.id) == []
    [device] = await _rows(UserDevice, UserDevice.user_id == user.id)
    assert device.revoked_at is None and device.auth_epoch == 0


async def test_the_sign_in_handover_route_is_gone(client, enforced_mode):
    assert (await client.post("/auth/legacy-exchange", json={})).status_code == 404


async def test_refresh_store_outage_and_corrupt_retry_are_retryable_503s(
    client, enforced_mode, monkeypatch
):
    from sqlalchemy.exc import OperationalError

    from app.services import sessions as core

    first = await _register(client, "outage-refresh@example.com", "outage-refresh-a")
    successor = await _refresh(client, first["refresh_token"], request_id(1))
    assert successor.status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(
            update(RefreshCredential)
            .where(RefreshCredential.generation == 0)
            .values(retry_envelope=b"\x01" + b"\x00" * 60)
        )
        await session.commit()
    corrupt = await _refresh(client, first["refresh_token"], request_id(1))
    assert corrupt.status_code == 503
    assert corrupt.json()["detail"]["code"] == "session_retry_unavailable"
    assert corrupt.headers["Retry-After"] == "5"

    async def outage(*args, **kwargs):
        raise OperationalError("SELECT", {}, Exception("fictional outage"))

    monkeypatch.setattr(core, "_locate", outage)
    down = await _refresh(client, successor.json()["refresh_token"], request_id(2))
    assert down.status_code == 503
    assert down.json()["detail"]["code"] == "session_unavailable"
    assert down.headers["Retry-After"] == "5"
    assert "refresh_token" not in down.text


async def test_a_session_that_ends_before_rendering_answers_refresh_expired(
    client, enforced_mode, monkeypatch
):
    from app.api import auth as auth_api

    pair = await _register(client, "render-expired@example.com", "render-expired-a")
    real_rotate = auth_api.core.rotate

    async def rotate_then_lapse(session, **kwargs):
        outcome = await real_rotate(session, **kwargs)
        async with db.SessionLocal() as other:
            await other.execute(
                update(AuthSession)
                .where(AuthSession.id == UUID(pair["session_id"]))
                .values(idle_expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            await other.commit()
        return outcome

    monkeypatch.setattr(auth_api.core, "rotate", rotate_then_lapse)
    reply = await _refresh(client, pair["refresh_token"], request_id(74))
    assert reply.status_code == 401
    assert reply.json()["detail"]["code"] == "refresh_expired"


async def test_access_validation_outage_is_a_retryable_503(client, enforced_mode, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.services import sessions as core

    signup = await _register(client, "validate-outage@example.com", "validate-outage-a")

    async def outage(*args, **kwargs):
        raise OperationalError("SELECT", {}, Exception("fictional outage"))

    monkeypatch.setattr(core, "validate_access_session", outage)
    reply = await client.get("/me", headers=_auth(signup["access_token"]))
    assert reply.status_code == 503, reply.text
    assert reply.json()["detail"]["code"] == "session_unavailable"
    assert reply.headers["Retry-After"] == "5"


# --- Native logout in enforce --------------------------------------------------


async def test_logout_accepts_refresh_without_access(client, enforced_mode):
    pair = await _register(client, "logout-enforce@example.com", "logout-enforce-device")
    reply = await client.post("/auth/logout", json={"refresh_token": pair["refresh_token"]})
    assert reply.status_code == 204
    refused = await client.post(
        "/auth/refresh",
        json={"refresh_token": pair["refresh_token"], "request_id": enforced_mode.request_id(1)},
    )
    assert refused.status_code == 401
    assert refused.json()["detail"]["code"] == "device_revoked"


@pytest.mark.parametrize("credential", ["current", "consumed_ancestor"])
@pytest.mark.parametrize("access", ["none", "expired", "valid"])
async def test_native_logout_by_refresh_revokes_only_the_install(
    client, enforced_mode, credential, access
):
    from tests.test_auth_session_end import _expire

    email = f"logout-{credential}-{access}@example.com".replace("_", "-")
    first = await _register(client, email, "logout-device-a")
    sibling = (await _login(client, email, "logout-device-b")).json()
    successor = (await _refresh(client, first["refresh_token"], request_id(1))).json()
    presented = (
        first["refresh_token"] if credential == "consumed_ancestor" else successor["refresh_token"]
    )
    headers = {}
    if access != "none":
        token = successor["access_token"]
        headers = _auth(_expire(token, "access") if access == "expired" else token)
    [device] = await _rows(UserDevice, UserDevice.id == UUID(_claims(first["access_token"])["did"]))
    reply = await client.post("/auth/logout", json={"refresh_token": presented}, headers=headers)
    assert reply.status_code == 204, reply.text
    # Revocation only: no generation advance, no new credential, the whole install burnt.
    [chain] = await _rows(AuthSession, AuthSession.id == UUID(first["session_id"]))
    assert chain.revoked_at is not None and chain.current_generation == 1
    assert len(await _rows(RefreshCredential, RefreshCredential.session_id == chain.id)) == 2
    [after] = await _rows(UserDevice, UserDevice.id == device.id)
    assert after.revoked_at is not None and after.auth_epoch == device.auth_epoch + 1
    for row in await _rows(RefreshCredential, RefreshCredential.session_id == chain.id):
        assert row.retry_envelope is None
    assert (await client.get("/me", headers=_auth(successor["access_token"]))).status_code == 401
    # Targeted: no account cut, the sibling install keeps reading.
    assert (await _user(email)).token_version == 0
    assert (await client.get("/me", headers=_auth(sibling["access_token"]))).status_code == 200
    audits = await _rows(AuditLog, AuditLog.action == AuditAction.logout)
    assert [row.resource for row in audits] == [str(device.id)]  # one logout audit


async def test_logout_inputs_never_disclose_and_mixed_identities_refuse_first(
    client, enforced_mode
):
    import secrets as std_secrets

    first = await _register(client, "logout-mixed@example.com", "logout-mixed-a")
    other = (await _login(client, "logout-mixed@example.com", "logout-mixed-b")).json()
    for unknown in (f"dmr1.eu.user.{std_secrets.token_urlsafe(32)}", "garbage", "a.b.c"):
        reply = await client.post("/auth/logout", json={"refresh_token": unknown})
        assert reply.status_code == 204 and reply.content == b""
    mixed = await client.post(
        "/auth/logout",
        json={"refresh_token": first["refresh_token"]},
        headers=_auth(other["access_token"]),
    )
    assert mixed.status_code == 400 and mixed.json()["detail"]["code"] == "ambiguous_credentials"
    # Refused before any mutation: both installs still live.
    for pair in (first, other):
        assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 200
    assert await _rows(AuditLog, AuditLog.action == AuditAction.logout) == []


@pytest.mark.parametrize("credential", ["opaque", "prepare_jwt"])
@pytest.mark.parametrize("after", ["relogin", "revoke_all"])
async def test_a_dead_refresh_cannot_sign_out_a_newer_session(
    client, enforced_mode, monkeypatch, after, credential
):
    settings = enforced_mode.settings
    email = f"logout-dead-{after}-{credential}@example.com".replace("_", "-")
    if credential != "opaque":
        # A JWT minted while the installation was still in prepare.
        monkeypatch.setattr(settings, "session_mode", "prepare")
    first = await _register(client, email, "logout-dead-a")
    monkeypatch.setattr(settings, "session_mode", "enforce")
    stale = first["refresh_token"]
    if after == "relogin":
        newer = (await _login(client, email, "logout-dead-a")).json()
    else:
        # Cut from an enforce session (a prepare access token has no session to carry).
        cutter = (await _login(client, email, "logout-dead-b")).json()
        cut = await client.post("/me/devices/revoke-all", headers=_auth(cutter["access_token"]))
        assert cut.status_code == 204, cut.text
        newer = (await _login(client, email, "logout-dead-a")).json()
    before = await _user(email)
    reply = await client.post("/auth/logout", json={"refresh_token": stale})
    assert reply.status_code == 204
    assert (await client.get("/me", headers=_auth(newer["access_token"]))).status_code == 200
    assert (await _user(email)).token_version == before.token_version
    [device] = await _rows(
        UserDevice, UserDevice.user_id == before.id, UserDevice.client_device_id == "logout-dead-a"
    )
    assert device.revoked_at is None


async def test_access_only_logout_still_signs_out_the_install(client, enforced_mode):
    pair = await _register(client, "logout-access@example.com", "logout-access-a")
    reply = await client.post("/auth/logout", headers=_auth(pair["access_token"]))
    assert reply.status_code == 204
    assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 401
    refused = await _refresh(client, pair["refresh_token"], request_id(1))
    assert refused.status_code == 401 and refused.json()["detail"]["code"] == "device_revoked"


# --- Email change retires sessions; wrong step-up is a form error ----------------


async def _assert_all_retired(email: str, *pairs: dict) -> User:
    user = await _user(email)
    assert user.token_version == 1  # exactly one bump
    assert await _live(user.id) == []
    chains = await _rows(AuthSession, AuthSession.user_id == user.id)
    for credential in await _rows(
        RefreshCredential, RefreshCredential.session_id.in_([c.id for c in chains])
    ):
        assert credential.retry_envelope is None
    return user


async def test_immediate_email_change_retires_every_session_once(client, enforced_mode):
    mine = await _register(client, "change-now@example.com", "change-now-a")
    theirs = (await _login(client, "change-now@example.com", "change-now-b")).json()
    (await _refresh(client, mine["refresh_token"], request_id(1))).json()
    wrong = await client.post(
        "/auth/change-email",
        json={"new_email": "changed-now@example.com", "current_password": "not the password"},
        headers=_auth(theirs["access_token"]),
    )
    assert wrong.status_code == 400 and wrong.json()["detail"] == "current password is incorrect"
    assert (await client.get("/me", headers=_auth(theirs["access_token"]))).status_code == 200
    changed = await client.post(
        "/auth/change-email",
        json={"new_email": "changed-now@example.com", "current_password": PASSWORD},
        headers=_auth(theirs["access_token"]),
    )
    assert changed.status_code == 204, changed.text
    await _assert_all_retired("changed-now@example.com", mine, theirs)
    for pair in (mine, theirs):
        assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 401
    assert (await _login(client, "changed-now@example.com", "change-now-c")).status_code == 200


@pytest.mark.parametrize("proof", ["code", "link", "handle"])
async def test_confirmed_email_change_retires_every_session_once(
    client, enforced_mode, mail, monkeypatch, proof, request
):
    monkeypatch.setattr(enforced_mode.settings, "email_verification", True)
    start = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": f"confirm-{proof}@example.com",
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert start.status_code == 202
    await mail.flush()
    mine = await client.post(
        "/auth/register/verify",
        json={
            "email": f"confirm-{proof}@example.com",
            "code": mail.last_code(f"confirm-{proof}@example.com"),
            "password": PASSWORD,
        },
        headers={"X-Device-Id": "confirm-device-a"},
    )
    assert mine.status_code == 201, mine.text
    mine = mine.json()
    target = f"confirmed-{proof}@example.com"
    requested = await client.post(
        "/auth/change-email",
        json={"new_email": target, "current_password": PASSWORD},
        headers=_auth(mine["access_token"]),
    )
    assert requested.status_code == 202, requested.text
    # The request alone keeps the session; only the confirmation retires it.
    assert (await client.get("/me", headers=_auth(mine["access_token"]))).status_code == 200
    await mail.flush()
    if proof == "code":
        done = await client.post(
            "/auth/email/confirm",
            json={"code": mail.last_code(target)},
            headers=_auth(mine["access_token"]),
        )
        assert done.status_code == 204, done.text
    elif proof == "link":
        done = await _verify_link(client, mail.last_link_token(target), None)
        assert done.status_code == 200, done.text
        # Enforce answers the non-issuing shape: no session fields at all.
        assert done.json() == {"purpose": "change", "email": target}
    else:
        from tests.capability_helpers import open_handle

        request.getfixturevalue("handle_store")
        handle = await open_handle(client, "verify_email", mail.last_link_token(target))
        done = await client.post(
            "/capabilities/verify_email/confirm", json={}, headers={"X-Capability-Handle": handle}
        )
        assert done.status_code == 200, done.text
        # Enforce answers the non-issuing shape: no session fields at all.
        assert done.json() == {"purpose": "change", "email": target}
    await _assert_all_retired(target, mine)
    assert (await client.get("/me", headers=_auth(mine["access_token"]))).status_code == 401
