"""The one operator issuer, its admission, the CLI provisioning commands and
the removed environment bootstrap.

HTTP cases drive the real routes, cookies, browser contexts and py_webauthn verifiers through
``tests/operator_cases.py`` (software P-256 passkeys, never a patched verifier). Service
cases call ``complete_operator_signin`` directly to pin its context/epoch/replay fences.
SQLite only; the PostgreSQL race schedules live in test_admin_authority_pg.py.
"""

from __future__ import annotations

import argparse
import logging
import os
import stat
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update

from app.config import Settings, get_settings
from app.models import AuthSession, BrowserAuthContext
from app.models.admin_security import (
    AdminSecurityNotice,
    AdminSessionAssurance,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditLog
from app.security.passwords import hash_password
from app.services import admin_factors
from app.services import sessions as core
from tests.operator_cases import (
    CONSOLES,
    HOSTED,
    NOW,
    ConsoleBrowser,
    VirtualOperatorAuthenticator,
    admin_context,
    authenticator_for,
    enroll,
    operator_bearer,
    operator_settings,
    provision_with_capability,
    signin_options,
)
from tests.test_cost_admission import ScriptClient

EMAIL = "ops@example.com"
OTHER = "ops2@example.com"
PASSWORD = "supersecretpw123"  # noqa: S105 - fixture value
CLI_PASSWORD = "quiet harbour lantern 4812"  # noqa: S105 - fixture value


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed(email: str = EMAIL, role: AdminRole = AdminRole.super_admin) -> uuid.UUID:
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        admin = AdminUser(
            email=email,
            password_hash=hash_password(PASSWORD),
            display_name=email.split("@")[0],
            role=role,
        )
        session.add(admin)
        await session.commit()
        return admin.id


async def _scalar(statement):
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        return await session.scalar(statement)


async def _capability(admin_id: uuid.UUID) -> str:
    from datetime import UTC, datetime

    import app.db as appdb
    from app.services.admin_sessions import lock_operator

    async with appdb.SessionLocal() as session:
        locked = await lock_operator(session, admin_id)
        capability = await admin_factors.issue_enrollment_locked(
            session, admin=locked, now=datetime.now(UTC)
        )
        await session.commit()
        return capability


def _admin_sessions():
    return select(func.count()).select_from(AuthSession).where(AuthSession.realm == "admin")


# --- the one issuer over HTTP --------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_token_before_uv_and_one_issuer(client):
    """Password and enrollment never issue; only the UV assertion completion does."""
    admin_id = await _seed()
    key = authenticator_for(admin_id)
    capability = await _capability(admin_id)
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            step = await browser.post("/admin/auth/login", {"email": EMAIL, "password": PASSWORD})
            assert step.status_code == 200 and step.json()["next"] == "enrollment"
            await browser.enroll(email=EMAIL, password=PASSWORD, capability=capability, key=key)
            assert await _scalar(_admin_sessions()) == 0
            await browser.begin_signin()
            step = await browser.post("/admin/auth/login", {"email": EMAIL, "password": PASSWORD})
            body = step.json()
            assert step.status_code == 200 and body["next"] == "factor"
            assert set(body) == {"next", "challenge_id", "options", "expires_at"}
            assert not step.headers.get_list("set-cookie")
            assert await _scalar(_admin_sessions()) == 0
            # A non-UV assertion is refused and still issues nothing.
            refused = await browser.post(
                "/admin/auth/factor/complete",
                {
                    "challenge_id": body["challenge_id"],
                    "credential": key.assertion(body["options"], origin=HOSTED[1], uv=False),
                },
            )
            assert refused.status_code == 400 and "access_token" not in refused.text
            assert not refused.headers.get_list("set-cookie")
            assert await _scalar(_admin_sessions()) == 0
            issued = await browser.post(
                "/admin/auth/factor/complete",
                {
                    "challenge_id": body["challenge_id"],
                    "credential": key.assertion(body["options"], origin=HOSTED[1], count=1),
                },
            )
            assert issued.status_code == 200, issued.text
            assert issued.headers.get_list("set-cookie")
    token = issued.json()["access_token"]
    assert await _scalar(_admin_sessions()) == 1
    assurance = await _scalar(select(AdminSessionAssurance))
    assert assurance.admin_user_id == admin_id
    me = await client.get("/admin/auth/me", headers=_auth(token))
    assert me.status_code == 200 and me.json()["email"] == EMAIL


@pytest.mark.asyncio
async def test_enrollment_creates_no_session(client):
    admin_id = await _seed()
    capability = await _capability(admin_id)
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            await browser.enroll(
                email=EMAIL,
                password=PASSWORD,
                capability=capability,
                key=authenticator_for(admin_id),
            )
    assert await _scalar(select(func.count()).select_from(AdminWebauthnCredential)) == 1
    assert await _scalar(select(func.count()).select_from(AuthSession)) == 0
    assert await _scalar(select(func.count()).select_from(AdminSessionAssurance)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("console", "private"), [("hosted", True), ("local", False), ("self_hosted", False)]
)
async def test_enrollment_and_signin_on_every_console_profile(client, console, private):
    """A private-network console, a localhost console (loopback cookies) and a self-hosted https one."""
    await _seed()
    origin = CONSOLES[console][1]
    token = await operator_bearer(
        client, email=EMAIL, password=PASSWORD, console_origin=origin, admin_private=private
    )
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_private_mode_toggle_keeps_the_same_passkey(client):
    """admin_private false -> true -> false with an unchanged console origin keeps one RP: the
    enrolled passkey keeps signing in, with no new capability, reset or enrollment."""
    import app.db as appdb
    from app.models.admin_security import AdminEnrollmentCapability

    await _seed()
    await operator_bearer(client, email=EMAIL, password=PASSWORD, admin_private=False)
    async with appdb.SessionLocal() as session:
        issued = await session.scalar(select(func.count()).select_from(AdminEnrollmentCapability))
    for private in (True, False):
        token = await operator_bearer(client, email=EMAIL, password=PASSWORD, admin_private=private)
        assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    assert await _scalar(select(func.count()).select_from(AdminWebauthnCredential)) == 1
    assert await _scalar(select(func.count()).select_from(AdminEnrollmentCapability)) == issued


@pytest.mark.asyncio
async def test_stale_stateless_admin_jwt_is_refused(client):
    """No sid, no session, no assurance: an older operator access token is dead."""
    from app.security.tokens import create_token

    admin_id = await _seed()
    stale = create_token(str(admin_id), "access", token_version=0, realm="admin")
    assert (await client.get("/admin/auth/me", headers=_auth(stale))).status_code == 401
    with operator_settings():
        stale = create_token(str(admin_id), "access", token_version=0, realm="admin")
        assert (await client.get("/admin/auth/me", headers=_auth(stale))).status_code == 401


@pytest.mark.asyncio
async def test_session_without_assurance_is_refused(client):
    await _seed()
    token = await operator_bearer(client, email=EMAIL, password=PASSWORD)
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        await session.execute(delete(AdminSessionAssurance))
        await session.commit()
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 401


class OperatorClock:
    """A controlled application clock for the operator session paths: issuance, the token
    minter/decoder, the context/refresh binding and access-session validation."""

    def __init__(self, monkeypatch):
        from datetime import UTC, datetime

        import app.api.admin_auth as admin_auth_api
        import app.security.tokens as tokens
        import app.services.browser_sessions as contexts

        self.base = datetime.now(UTC).replace(microsecond=0)
        self.offset = 0
        for module in (admin_auth_api, tokens, contexts):
            monkeypatch.setattr(module, "_now", self.now)
        real = core.validate_access_session

        async def clocked(*args, now, **kwargs):
            return await real(*args, now=self.now(), **kwargs)

        monkeypatch.setattr(core, "validate_access_session", clocked)

    def now(self):
        return self.base + timedelta(seconds=self.offset)

    def at(self, seconds: int) -> None:
        self.offset = seconds


@pytest.fixture
def operator_clock(monkeypatch):
    return OperatorClock(monkeypatch)


class _Refresher:
    def __init__(self, browser):
        self.browser, self.n = browser, 0

    async def __call__(self):
        from tests.session_cases import request_id

        self.n += 1
        return await self.browser.post(
            "/admin/auth/refresh", {"request_id": str(request_id(9_000 + self.n))}
        )


async def _signed_in_browser(client, stack):
    """Enroll and sign in inside ONE console browser; it keeps the refresh cookie."""
    admin_id = await _seed()
    capability = await _capability(admin_id)
    key = authenticator_for(admin_id)
    browser = await stack.enter_async_context(ConsoleBrowser(client, HOSTED[1]))
    await browser.begin_signin()
    await browser.enroll(email=EMAIL, password=PASSWORD, capability=capability, key=key)
    issued = await browser.signin(email=EMAIL, password=PASSWORD, key=key, count=1)
    return browser, issued["access_token"]


async def _me(client, token):
    return (await client.get("/admin/auth/me", headers=_auth(token))).status_code


@pytest.mark.asyncio
async def test_operator_hard_expiry_policy(client, operator_clock):
    """Behaviour, not arithmetic: the operator access token stops working after 300 s."""
    import contextlib

    policy = core.session_policy(get_settings(), "admin")
    assert (policy.access_seconds, policy.idle_seconds, policy.absolute_seconds) == (
        300,
        1800,
        28800,
    )
    with operator_settings():
        async with contextlib.AsyncExitStack() as stack:
            _browser, token = await _signed_in_browser(client, stack)
            operator_clock.at(299)
            assert await _me(client, token) == 200
            operator_clock.at(301)
            assert await _me(client, token) == 401


@pytest.mark.asyncio
async def test_refresh_never_raises_assurance(client, operator_clock):
    """A real round trip in the same browser: refresh 200 -> /me 200, and the assurance row
    keeps its session, UV time and credential (rotation is not a new verification)."""
    import contextlib

    with operator_settings():
        async with contextlib.AsyncExitStack() as stack:
            browser, _token = await _signed_in_browser(client, stack)
            before = await _scalar(select(AdminSessionAssurance))
            operator_clock.at(60)
            reply = await _Refresher(browser)()
            assert reply.status_code == 200, reply.text
            assert await _me(client, reply.json()["access_token"]) == 200
    after = await _scalar(select(AdminSessionAssurance))
    assert (after.session_id, after.uv_verified_at, after.credential_id) == (
        before.session_id,
        before.uv_verified_at,
        before.credential_id,
    )
    assert await _scalar(select(func.count()).select_from(AdminSessionAssurance)) == 1
    assert await _scalar(_admin_sessions()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [1800, 1799])
async def test_idle_window_refuses_at_1800_and_refresh_extends_it(client, operator_clock, first):
    import contextlib

    with operator_settings():
        async with contextlib.AsyncExitStack() as stack:
            browser, _token = await _signed_in_browser(client, stack)
            refresh = _Refresher(browser)
            operator_clock.at(first)
            reply = await refresh()
            if first == 1800:
                assert reply.status_code == 401 and "access_token" not in reply.text
                return
            assert reply.status_code == 200, reply.text
            # Extended from 1799 s: 3598 s is past the original idle end but inside the new one.
            operator_clock.at(1799 + 1799)
            assert (await refresh()).status_code == 200
            operator_clock.at(1799 + 1799 + 1800)
            assert (await refresh()).status_code == 401


@pytest.mark.asyncio
async def test_absolute_lifetime_is_not_extended_by_refresh(client, operator_clock):
    import contextlib

    with operator_settings():
        async with contextlib.AsyncExitStack() as stack:
            browser, _token = await _signed_in_browser(client, stack)
            refresh = _Refresher(browser)
            absolute = (await _scalar(_admin_rows())).absolute_expires_at
            last = None
            for seconds in range(1700, 28800, 1700):
                operator_clock.at(seconds)
                reply = await refresh()
                assert reply.status_code == 200, (seconds, reply.text)
                last = reply.json()["access_token"]
            row = await _scalar(_admin_rows())
            assert row.absolute_expires_at == absolute  # never moved by any refresh
            operator_clock.at(28800)
            assert (await refresh()).status_code == 401
            assert await _me(client, last) == 401


@pytest.mark.asyncio
async def test_refresh_refused_after_the_credential_is_deleted(client, operator_clock):
    import contextlib

    import app.db as appdb

    with operator_settings():
        async with contextlib.AsyncExitStack() as stack:
            browser, token = await _signed_in_browser(client, stack)
            async with appdb.SessionLocal() as session:
                await session.execute(delete(AdminWebauthnCredential))
                await session.commit()
            operator_clock.at(60)
            reply = await _Refresher(browser)()
            assert reply.status_code == 401 and "access_token" not in reply.text
            assert await _me(client, token) == 401


def _admin_rows():
    return select(AuthSession).where(AuthSession.realm == "admin")


# --- admission (the limiter registry's regression nodes) -----------------------------------


class CeremonyExhausted:
    """Admits every budget except the operator ceremony counters (which answer 0)."""

    def __init__(self):
        self.keys = []

    async def eval(self, script, number, key, *args):
        self.keys.append(key)
        return 0 if key.startswith("rl:admin-ceremony:") else 1


class AccountExhausted:
    """Admits every budget except the per-account operator ceremony counter (which answers 0),
    so the per-network ceremony budget admits first and the account budget alone refuses."""

    def __init__(self):
        self.keys = []

    async def eval(self, script, number, key, *args):
        self.keys.append(key)
        return 0 if key.startswith("rl:admin-ceremony:") and ":account:" in key else 1


class AllAdmit:
    """Admits every budget: the request passes admission and reaches the password KDF."""

    async def eval(self, script, number, key, *args):
        return 1


def test_registered_ceremony_ceilings_are_the_enforced_ones():
    """The registry's admin.ceremony.* ceilings ARE the call-site limits (one constant)."""
    import inspect

    import app.api.admin_auth as admin_auth_api
    from app.config import get_settings
    from app.services import cost_admission
    from scripts.limiter_policy import limiter_registry

    registry = limiter_registry(get_settings())
    network, account = registry["admin.ceremony.network"], registry["admin.ceremony.account"]
    assert (
        (network.ceiling, network.window_seconds)
        == (
            cost_admission.OPERATOR_CEREMONY_NETWORK_LIMIT,
            cost_admission.OPERATOR_CEREMONY_WINDOW_SECONDS,
        )
        == (20, 300)
    )
    assert (
        (account.ceiling, account.window_seconds)
        == (
            cost_admission.OPERATOR_CEREMONY_ACCOUNT_LIMIT,
            cost_admission.OPERATOR_CEREMONY_WINDOW_SECONDS,
        )
        == (10, 300)
    )
    # No call site carries its own numbers any more.
    source = inspect.getsource(admin_auth_api)
    assert "network=" not in source.replace("network=network_bucket", "")
    assert "per_account" not in source


@pytest.mark.asyncio
async def test_ceremony_budget_keys_hold_no_identifier_and_fail_closed():
    from fastapi import HTTPException

    from app.services.cost_admission import admit_operator_ceremony

    store = CeremonyExhausted()
    with pytest.raises(HTTPException) as limited:
        await admit_operator_ceremony(
            store,
            purpose="adminlogin",
            network="net-1",
            account=f"email:{EMAIL}",
        )
    assert limited.value.status_code == 429
    assert all(EMAIL not in key for key in store.keys)
    with pytest.raises(HTTPException) as down:
        await admit_operator_ceremony(
            None,
            purpose="adminlogin",
            network=None,
            account="email:x",
        )
    assert down.value.status_code == 503 and down.value.headers["Retry-After"] == "5"


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "login",
        "factor",
        "enroll-options",
        "enroll-complete",
        "phone-options",
        "phone-pair-options",
        "phone-pair-complete",
    ],
)
async def test_ceremony_admission_precedes_lookup(client, monkeypatch, case):
    """Closed browser admission refuses (429/503) before any context, password or factor
    work: the exhausted and the missing store both stop the request first."""
    import app.api.admin_auth as admin_auth_api
    from app.deps import get_redis
    from app.main import app

    await _seed()
    path, body = {
        "login": ("/admin/auth/login", {"email": EMAIL, "password": PASSWORD}),
        "factor": ("/admin/auth/factor/complete", {"challenge_id": str(uuid.uuid4())}),
        "enroll-options": (
            "/admin/auth/enrollment/options",
            {"email": EMAIL, "password": PASSWORD, "enrollment_capability": "A" * 43},
        ),
        "enroll-complete": (
            "/admin/auth/enrollment/complete",
            {"challenge_id": str(uuid.uuid4())},
        ),
        "phone-options": ("/admin/auth/phone/options", {"credential_id": "A" * 43}),
        "phone-pair-options": (
            "/admin/auth/phone/pair/options",
            {"email": EMAIL, "password": PASSWORD, "code": "A" * 43},
        ),
        "phone-pair-complete": (
            "/admin/auth/phone/pair/complete",
            {"challenge_id": str(uuid.uuid4()), "label": "Phone"},
        ),
    }[case]
    if "challenge_id" in body:
        body["credential"] = {}

    async def forbidden(*args, **kwargs):
        raise AssertionError("lookup preceded admission")

    previous = app.dependency_overrides.get(get_redis)
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            with monkeypatch.context() as forbid:
                forbid.setattr(admin_auth_api, "_binding", forbidden)
                for name in ("prove_operator_password", "verify_operator_factor"):
                    forbid.setattr(admin_factors, name, forbidden)
                try:
                    app.dependency_overrides[get_redis] = lambda: ScriptClient(result=0)
                    denied = await browser.post(path, body)
                    assert denied.status_code in (429, 503), denied.text
                    assert int(denied.headers["Retry-After"]) >= 1
                    # The browser budget admits; the CLOSED ceremony budget alone refuses.
                    app.dependency_overrides[get_redis] = lambda: CeremonyExhausted()
                    ceremony = await browser.post(path, body)
                    assert ceremony.status_code == 429 and ceremony.headers["Retry-After"] == "300"
                    # The per-network ceremony budget admits; the per-ACCOUNT one alone refuses.
                    account_store = AccountExhausted()
                    app.dependency_overrides[get_redis] = lambda: account_store
                    account = await browser.post(path, body)
                    assert account.status_code == 429 and account.headers["Retry-After"] == "300"
                    assert any(":account:" in key for key in account_store.keys)
                    app.dependency_overrides[get_redis] = lambda: None
                    unavailable = await browser.post(path, body)
                    assert unavailable.status_code == 503
                    assert unavailable.headers["Retry-After"] == "5"
                finally:
                    if previous is None:
                        app.dependency_overrides.pop(get_redis, None)
                    else:
                        app.dependency_overrides[get_redis] = previous
            if case in ("login", "enroll-options", "phone-pair-options"):
                # Every admission admits: the request now reaches the password step, whose
                # KDF runs under the process slot (the kdf.process binding of these routes).
                try:
                    app.dependency_overrides[get_redis] = lambda: AllAdmit()
                    admitted = await browser.post(path, body)
                    assert admitted.status_code not in (429, 503), admitted.text
                finally:
                    if previous is None:
                        app.dependency_overrides.pop(get_redis, None)
                    else:
                        app.dependency_overrides[get_redis] = previous
    assert await _scalar(_admin_sessions()) == 0


@pytest.mark.asyncio
async def test_security_notices_are_self_only(client):
    await _seed()
    await _seed(OTHER)
    mine = await operator_bearer(client, email=EMAIL, password=PASSWORD)
    await operator_bearer(client, email=OTHER, password=PASSWORD)
    own = (await client.get("/admin/auth/security-notices", headers=_auth(mine))).json()
    import app.db as appdb

    async with appdb.SessionLocal() as session:
        rows = (await session.scalars(select(AdminSecurityNotice))).all()
    by_owner = {row.id: row.admin_user_id for row in rows}
    me = (await client.get("/admin/auth/me", headers=_auth(mine))).json()["id"]
    assert own and {by_owner[uuid.UUID(n["id"])] for n in own} == {uuid.UUID(me)}
    assert {n["kind"] for n in own} == {"signin"}
    assert set(own[0]) == {"id", "kind", "created_at"}
    foreign = next(rid for rid, owner in by_owner.items() if owner != uuid.UUID(me))
    paged = await client.get(
        "/admin/auth/security-notices", params={"before_id": str(foreign)}, headers=_auth(mine)
    )
    assert paged.status_code == 200 and paged.json() == []
    too_many = await client.get(
        "/admin/auth/security-notices", params={"limit": 51}, headers=_auth(mine)
    )
    assert too_many.status_code == 422


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_security_notice_budget_denies_before_query(client):
    from app.deps import get_redis
    from app.main import app

    await _seed()
    token = await operator_bearer(client, email=EMAIL, password=PASSWORD)
    previous = app.dependency_overrides.get(get_redis)
    try:
        app.dependency_overrides[get_redis] = lambda: ScriptClient(result=0)
        denied = await client.get("/admin/auth/security-notices", headers=_auth(token))
        assert denied.status_code == 429 and denied.headers["Retry-After"] == "60"
        app.dependency_overrides[get_redis] = lambda: None
        down = await client.get("/admin/auth/security-notices", headers=_auth(token))
        assert down.status_code == 503 and down.headers["Retry-After"] == "5"
        assert down.json()["detail"]["code"] == "security_store_unavailable"
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.asyncio
async def test_operator_auth_body_cap_is_32_kib(client):
    big = b'{"x":"' + b"a" * (32 * 1024) + b'"}'
    reply = await client.post(
        "/admin/auth/factor/complete", content=big, headers={"content-type": "application/json"}
    )
    assert reply.status_code == 413
    assert "32 KiB" in reply.text


# --- the finalizer's fences (service level) ------------------------------------------------


async def _signin_proof(session, operator, key, binding, *, count=1):
    challenge = await signin_options(session, operator.email, binding, HOSTED)
    proof = await admin_factors.verify_operator_factor(
        session,
        challenge_id=challenge.challenge_id,
        credential=key.assertion(challenge.options, origin=HOSTED[1], count=count),
        purpose="signin",
        rp_id=HOSTED[0],
        origin=HOSTED[1],
        now=NOW,
    )
    await session.commit()
    return challenge, proof


async def _enrolled(session):
    operator = await provision_with_capability(session)
    key = VirtualOperatorAuthenticator()
    await enroll(session, operator, key, await admin_context(session), HOSTED)
    return operator, key


async def _consumed(session, challenge_id) -> bool:
    row = await session.get(AdminWebauthnChallenge, challenge_id, populate_existing=True)
    await session.commit()
    return row.consumed_at is not None


@pytest.mark.asyncio
async def test_finalizer_issues_one_assured_session(db_session):
    operator, key = await _enrolled(db_session)
    binding = await admin_context(db_session)
    challenge, proof = await _signin_proof(db_session, operator, key, binding)
    outcome = await admin_factors.complete_operator_signin(
        db_session, binding=binding, proof=proof, now=NOW
    )
    assert outcome.failure is None and outcome.result is not None
    assert outcome.result.idle_expires_at - NOW == timedelta(minutes=30)
    assert outcome.result.absolute_expires_at - NOW == timedelta(hours=8)
    assurance = await db_session.get(AdminSessionAssurance, outcome.result.session_id)
    assert assurance.uv_verified_at.replace(tzinfo=None) == proof.verified_at.replace(tzinfo=None)
    assert await _consumed(db_session, challenge.challenge_id)
    notices = (await db_session.scalars(select(AdminSecurityNotice.kind))).all()
    assert notices == ["signin"]
    await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["other_context", "epoch_moved", "signed_out", "replay"])
async def test_finalizer_refuses_a_proof_off_its_own_reserved_context(db_session, change):
    operator, key = await _enrolled(db_session)
    binding = await admin_context(db_session)
    challenge, proof = await _signin_proof(db_session, operator, key, binding)
    target = binding
    if change == "other_context":
        target = await admin_context(db_session)
    elif change == "epoch_moved":
        await db_session.execute(
            update(BrowserAuthContext)
            .where(BrowserAuthContext.id == binding.context_id)
            .values(epoch=BrowserAuthContext.epoch + 1)
        )
        await db_session.commit()
        target = core.BrowserBinding(binding.context_id, binding.epoch + 1, binding.secret)
    elif change == "signed_out":
        await db_session.execute(update(BrowserAuthContext).values(state="signed_out"))
        await db_session.commit()
    else:
        first = await admin_factors.complete_operator_signin(
            db_session, binding=binding, proof=proof, now=NOW
        )
        assert first.result is not None
    outcome = await admin_factors.complete_operator_signin(
        db_session, binding=target, proof=proof, now=NOW
    )
    expected = (
        409,
        "signin_already_completed" if change == "replay" else "auth_context_superseded",
    )
    assert outcome.result is None
    assert (outcome.failure.status, outcome.failure.code) == expected
    sessions = await db_session.scalar(select(func.count()).select_from(AuthSession))
    await db_session.commit()
    assert sessions == (1 if change == "replay" else 0)
    # A refused proof leaves its challenge unconsumed (only the replay's first use consumed).
    assert await _consumed(db_session, challenge.challenge_id) is (change == "replay")


@pytest.mark.asyncio
async def test_finalizer_refuses_a_revoked_operator(db_session):
    operator, key = await _enrolled(db_session)
    binding = await admin_context(db_session)
    challenge, proof = await _signin_proof(db_session, operator, key, binding)
    await db_session.execute(
        update(AdminUser)
        .where(AdminUser.id == operator.admin_id)
        .values(token_version=AdminUser.token_version + 1)
    )
    await db_session.commit()
    outcome = await admin_factors.complete_operator_signin(
        db_session, binding=binding, proof=proof, now=NOW
    )
    assert outcome.failure is not None and outcome.failure.code == "revoked"
    assert not await _consumed(db_session, challenge.challenge_id)


# --- CLI provisioning ------------------------------------------------------------------------


def _private_dir(tmp_path):
    folder = tmp_path / "secrets"
    folder.mkdir(mode=0o700)
    os.chmod(folder, 0o700)
    return folder


def _password_file(folder, value: str = CLI_PASSWORD):
    path = folder / "pw"
    path.write_text(value + "\n")
    os.chmod(path, 0o600)
    return str(path)


def _create_args(folder, **kw) -> argparse.Namespace:
    values = {
        "email": EMAIL,
        "name": "Ops",
        "role": "super_admin",
        "password_file": _password_file(folder),
        "enrollment_file": str(folder / "enroll"),
        "offline_recovery": False,
        "reason_code": None,
    }
    values.update(kw)
    return argparse.Namespace(**values)


def _no_secrets(capsys, caplog, *secrets: str) -> None:
    out = capsys.readouterr()
    # The SQLite driver's own DEBUG trace echoes bind parameters (test harness only); every
    # application logger is checked at DEBUG.
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("aiosqlite", "sqlalchemy"))
    )
    text = out.out + out.err + logged
    for secret in secrets:
        assert secret not in text


@pytest.mark.asyncio
async def test_cli_create_admin_writes_a_private_one_use_capability(
    client, tmp_path, capsys, caplog
):
    from app import operator_cli

    caplog.set_level(logging.DEBUG)
    folder = _private_dir(tmp_path)
    await operator_cli.create_admin(_create_args(folder))
    enroll_file = folder / "enroll"
    assert stat.S_IMODE(enroll_file.stat().st_mode) == 0o600
    capability = enroll_file.read_text().strip()
    assert len(capability) == 43
    _no_secrets(capsys, caplog, capability, CLI_PASSWORD, EMAIL)
    admin = await _scalar(select(AdminUser).where(AdminUser.email == EMAIL))
    assert admin.role is AdminRole.super_admin
    # The capability enrolls a passkey through the real console, then UV sign-in works.
    key = authenticator_for(admin.id)
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            await browser.enroll(email=EMAIL, password=CLI_PASSWORD, capability=capability, key=key)
            issued = await browser.signin(email=EMAIL, password=CLI_PASSWORD, key=key, count=1)
    assert issued["access_token"]
    # The bootstrap is one-shot: a second operator needs the offline recovery path.
    second = _create_args(folder, email=OTHER, enrollment_file=str(folder / "enroll2"))
    with pytest.raises(operator_cli.OperatorCliError, match="already created"):
        await operator_cli.create_admin(second)
    assert not (folder / "enroll2").exists()
    assert await _scalar(select(func.count()).select_from(AdminUser)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["exists", "symlink", "shared_parent", "missing_parent"])
async def test_cli_enrollment_file_refusals(client, tmp_path, problem):
    from app import operator_cli

    folder = _private_dir(tmp_path)
    target = folder / "enroll"
    if problem == "exists":
        target.write_text("keep")
    elif problem == "symlink":
        (folder / "elsewhere").write_text("keep")
        target.symlink_to(folder / "elsewhere")
    elif problem == "shared_parent":
        os.chmod(folder, 0o777)  # noqa: S103 - the refusal under test
    else:
        target = folder / "absent" / "enroll"
    with pytest.raises(operator_cli.OperatorCliError):
        await operator_cli.create_admin(_create_args(folder, enrollment_file=str(target)))
    assert await _scalar(select(func.count()).select_from(AdminUser)) == 0
    if problem in ("exists", "symlink"):
        assert (folder / ("enroll" if problem == "exists" else "elsewhere")).read_text() == "keep"


@pytest.mark.asyncio
async def test_cli_password_file_must_be_private(client, tmp_path):
    from app import operator_cli

    folder = _private_dir(tmp_path)
    args = _create_args(folder)
    os.chmod(args.password_file, 0o644)
    with pytest.raises(operator_cli.OperatorCliError, match="private"):
        await operator_cli.create_admin(args)
    assert not (folder / "enroll").exists()


@pytest.mark.asyncio
async def test_cli_issue_admin_enrollment(client, tmp_path, capsys, caplog):
    from app import operator_cli

    caplog.set_level(logging.DEBUG)

    admin_id = await _seed()
    folder = _private_dir(tmp_path)
    args = argparse.Namespace(admin_id=str(admin_id), enrollment_file=str(folder / "a"))
    await operator_cli.issue_admin_enrollment(args)
    capability = (folder / "a").read_text().strip()
    _no_secrets(capsys, caplog, capability)
    await operator_bearer(client, email=EMAIL, password=PASSWORD)  # enroll + sign in
    again = argparse.Namespace(admin_id=str(admin_id), enrollment_file=str(folder / "b"))
    with pytest.raises(operator_cli.OperatorCliError, match="already has a passkey"):
        await operator_cli.issue_admin_enrollment(again)
    assert not (folder / "b").exists()
    unknown = argparse.Namespace(admin_id=str(uuid.uuid4()), enrollment_file=str(folder / "c"))
    with pytest.raises(operator_cli.OperatorCliError, match="no such operator"):
        await operator_cli.issue_admin_enrollment(unknown)
    assert not (folder / "c").exists()


@pytest.mark.asyncio
async def test_cli_reset_admin_factor_revokes_and_reissues(client, tmp_path, capsys, caplog):
    from app import operator_cli

    caplog.set_level(logging.DEBUG)

    admin_id = await _seed()
    token = await operator_bearer(client, email=EMAIL, password=PASSWORD)
    folder = _private_dir(tmp_path)
    args = argparse.Namespace(
        admin_id=str(admin_id), enrollment_file=str(folder / "r"), reason_code="lost_factor"
    )
    capsys.readouterr()
    caplog.clear()
    await operator_cli.reset_admin_factor(args)
    capability = (folder / "r").read_text().strip()
    _no_secrets(capsys, caplog, capability)
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 401
    assert await _scalar(select(func.count()).select_from(AdminWebauthnCredential)) == 0
    kinds = await _scalar(
        select(func.count())
        .select_from(AdminSecurityNotice)
        .where(AdminSecurityNotice.kind == "factor_reset")
    )
    assert kinds == 1
    assert await _scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.reason == "offline_factor_reset")
    )
    # The new capability enrolls a replacement passkey.
    assert await operator_bearer(client, email=EMAIL, password=PASSWORD)


@pytest.mark.asyncio
async def test_cli_offline_recovery_resets_password_and_revokes(client, tmp_path, capsys, caplog):
    from app import operator_cli

    caplog.set_level(logging.DEBUG)

    await _seed()
    token = await operator_bearer(client, email=EMAIL, password=PASSWORD)
    folder = _private_dir(tmp_path)
    args = _create_args(folder, offline_recovery=True, reason_code="operator_recovery")
    capsys.readouterr()  # the sign-in mail above legitimately names the operator
    caplog.clear()
    await operator_cli.create_admin(args)
    # Enrolled already: no capability is minted and the file is removed.
    assert not (folder / "enroll").exists()
    _no_secrets(capsys, caplog, CLI_PASSWORD, EMAIL)
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 401
    assert await operator_bearer(client, email=EMAIL, password=CLI_PASSWORD)
    assert await _scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.reason == "offline_operator_recovery")
    )
    with pytest.raises(operator_cli.OperatorCliError, match="operator_recovery"):
        await operator_cli.create_admin(
            _create_args(
                folder, offline_recovery=True, enrollment_file=str(folder / "x"), reason_code=None
            )
        )


@pytest.mark.asyncio
async def test_cli_offline_recovery_keeps_role_and_activation(client, tmp_path, capsys):
    """The documented password recovery passes no --role. It must
    keep a support operator's role and leave a deactivated operator deactivated, and write
    no role-change notice. Only an explicit --role/--activate changes them."""
    import app.db as appdb
    from app import operator_cli

    admin_id = await _seed(email=OTHER, role=AdminRole.support)
    async with appdb.SessionLocal() as session:
        await session.execute(
            update(AdminUser).where(AdminUser.id == admin_id).values(is_active=False)
        )
        await session.commit()
    folder = _private_dir(tmp_path)
    args = _create_args(
        folder,
        email=OTHER,
        role=None,
        name=None,
        offline_recovery=True,
        reason_code="operator_recovery",
    )
    capsys.readouterr()
    await operator_cli.create_admin(args)
    admin = await _scalar(select(AdminUser).where(AdminUser.id == admin_id))
    assert admin.role is AdminRole.support
    assert admin.is_active is False
    assert admin.display_name == OTHER.split("@")[0]  # no --name: the stored name stays
    err = capsys.readouterr().err
    assert "role is support" in err and "deactivated" in err
    assert not await _scalar(
        select(func.count())
        .select_from(AdminSecurityNotice)
        .where(AdminSecurityNotice.kind == "role_change")
    )

    # Explicit flags still change both, with a role-change notice and a distinct audit reason.
    explicit = _create_args(
        folder,
        email=OTHER,
        role="admin",
        offline_recovery=True,
        reason_code="operator_recovery",
        enrollment_file=str(folder / "enroll2"),
        activate=True,
    )
    await operator_cli.create_admin(explicit)
    admin = await _scalar(select(AdminUser).where(AdminUser.id == admin_id))
    assert admin.role is AdminRole.admin and admin.is_active is True
    assert (
        await _scalar(
            select(func.count())
            .select_from(AdminSecurityNotice)
            .where(AdminSecurityNotice.kind == "role_change")
        )
        == 1
    )
    assert await _scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.reason == "offline_operator_recovery_role_change")
    )


@pytest.mark.asyncio
async def test_cli_offline_recovery_new_operator_needs_a_role(client, tmp_path):
    from app import operator_cli

    await _seed()
    folder = _private_dir(tmp_path)
    args = _create_args(
        folder, email=OTHER, role=None, offline_recovery=True, reason_code="operator_recovery"
    )
    with pytest.raises(operator_cli.OperatorCliError, match="--role is required"):
        await operator_cli.create_admin(args)
    assert await _scalar(select(func.count()).select_from(AdminUser)) == 1


# --- steady state: no environment bootstrap, the prune cron ---------------------------------


def test_environment_bootstrap_is_gone(monkeypatch):
    import app.main as main

    monkeypatch.setenv("DM_ADMIN_BOOTSTRAP_EMAIL", "ops@example.com")
    monkeypatch.setenv("DM_ADMIN_BOOTSTRAP_PASSWORD", "supersecretpw123")
    settings = Settings()
    assert not hasattr(settings, "admin_bootstrap_email")
    assert not hasattr(settings, "admin_bootstrap_password")
    assert not hasattr(main, "_bootstrap_admin")


def test_operator_security_prune_is_scheduled_hourly():
    from app.worker.main import WorkerSettings

    jobs = [
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "prune_operator_security_state_job"
    ]
    assert len(jobs) == 1 and jobs[0].minute == 17


# --- deployment: no bootstrap credential, the console origin reaches API and worker ----------

_REPO = Path(__file__).resolve().parents[1]


# --- whole-DB restore: invalidate restored operator authority --------


@pytest.mark.asyncio
async def test_invalidate_operator_auth_after_db_restore(client, monkeypatch, capsys):
    """A restored database carries live operator chains; the explicit restore command
    revokes them (passkeys kept), in UUID batches, idempotently, printing counts only."""
    from app import operator_cli
    from app.services import admin_sessions

    monkeypatch.setattr(admin_sessions, "RESTORE_INVALIDATION_BATCH", 1)
    tokens = []
    for email in (EMAIL, OTHER):
        await _seed(email)
        tokens.append(await operator_bearer(client, email=email, password=PASSWORD))
    for token in tokens:
        assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    with pytest.raises(SystemExit):
        operator_cli_parser = argparse.ArgumentParser()
        operator_cli.add_parsers(operator_cli_parser.add_subparsers(dest="command"))
        operator_cli_parser.parse_args(["invalidate-operator-auth"])  # flag is mandatory
    capsys.readouterr()
    await operator_cli.invalidate_operator_auth(argparse.Namespace(after_db_restore=True))
    assert "for 2 operator(s)" in capsys.readouterr().err
    for token in tokens:
        assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 401
    assert await _scalar(select(func.count()).select_from(AdminWebauthnCredential)) == 2
    live = await _scalar(
        select(func.count())
        .select_from(AuthSession)
        .where(AuthSession.realm == "admin", AuthSession.revoked_at.is_(None))
    )
    assert live == 0
    # Idempotent: nothing live is left, so a rerun changes nothing.
    await operator_cli.invalidate_operator_auth(argparse.Namespace(after_db_restore=True))
    assert "for 0 operator(s)" in capsys.readouterr().err
    # The operators can sign in again with the same passkey (no re-enrollment).
    assert await operator_bearer(client, email=EMAIL, password=PASSWORD)


def test_local_dev_settings_open_the_operator_console(tmp_path):
    """The development-only .env.dev.example, appended to
    .env.example, is a usable local operator console (loopback cookies +
    development + one localhost origin/RP)."""
    example, dev = _REPO / ".env.example", _REPO / ".env.dev.example"
    settings = Settings(_env_file=(str(example), str(dev)))
    assert settings.browser_cookie_mode == "loopback"
    assert settings.environment == "development"
    console = settings.operator_console()
    assert (console.origin, console.rp_id) == ("http://localhost:7402", "localhost")
    compose = (_REPO / "docker-compose.yml").read_text()
    # Compose keeps safe defaults for installs that do not copy the dev file.
    assert "DM_BROWSER_COOKIE_MODE: ${DM_BROWSER_COOKIE_MODE:-secure}" in compose
