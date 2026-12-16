"""Fictional browser adapters over committed core rows; no production bypass route."""

import os
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.config import Settings
from app.db import get_session
from app.deps import get_redis
from app.models import (
    AdminUser,
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    RefreshCredential,
    User,
    UserDevice,
)
from app.services import browser_sessions as contexts
from app.services import sessions as core
from tests.session_cases import AUDIENCES, ISSUERS, detached, request_id, session_case


class BrowserCase:
    operation_id = staticmethod(request_id)

    async def authority_rows(self):
        """Snapshot persisted authority through an independent observer, without reprs."""
        principal = User if self.core.realm == "user" else AdminUser
        chains = select(AuthSession.id).where(
            (AuthSession.user_id == self.core.user_id)
            | (AuthSession.admin_user_id == self.core.user_id)
        )
        queries = (
            (principal, principal.id == self.core.user_id),
            (UserDevice, UserDevice.user_id == self.core.user_id),
            (BrowserAuthContext, BrowserAuthContext.id == self.context_id),
            (AuthSession, AuthSession.id.in_(chains)),
            (RefreshCredential, RefreshCredential.session_id.in_(chains)),
            (LegacyRefreshExchange, LegacyRefreshExchange.browser_context_id == self.context_id),
        )
        async with self.core.harness.observer() as session:
            return [
                (
                    await session.execute(
                        select(*model.__table__.columns).where(where).order_by(model.id)
                    )
                ).all()
                for model, where in queries
            ]

    async def post(self, suffix, body, *, epoch="current", headers=None):
        __tracebackhide__ = True
        h = {"Origin": self.origin, "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1"}
        if epoch == "current":
            epoch = self.epoch
        if epoch is not None:
            h["X-Auth-Context-Epoch"] = str(epoch)
        h.update(headers or {})
        response = await self.client.post(self.prefix + suffix, json=body, headers=h)
        if suffix == "/browser-context" and response.status_code == 200:
            from uuid import UUID

            self.context_ids.add(UUID(response.json()["context_id"]))
        return response

    async def read_context(self):
        async with self.core.harness.observer() as session:
            return detached(session, await session.get(BrowserAuthContext, self.context_id))

    async def reserve(self, operation=5):
        r = await self.post(
            "/browser-context",
            {
                "action": "begin_signin",
                "expected_epoch": self.epoch,
                "operation_id": request_id(operation),
            },
        )
        assert r.status_code == 200, "fixture reservation failed"
        self.epoch = r.json()["epoch"]
        self.core.browser = replace(self.core.browser, epoch=self.epoch)
        return r.json()

    async def complete_reserved(self):
        __tracebackhide__ = True
        outcome = await self.core.create()
        assert outcome.failure is None, "fixture completion failed"
        self.core.initial = outcome.result
        self.core.initial_device_epoch = (await self.core.read_session()).device_epoch
        self.client.cookies.set(
            self.refresh_cookie_name,
            outcome.result.refresh_token,
            domain=self.cookie_host,
            path="/",
        )
        return outcome

    @contextmanager
    def at(self, instant):
        old = contexts._now
        contexts._now = lambda: instant
        try:
            yield
        finally:
            contexts._now = old

    async def legacy_pair(
        self, *, issued_at=None, expires_at=None, device=True, omit=(), **overrides
    ):
        __tracebackhide__ = True
        payload = dict(
            sub=str(self.core.user_id),
            type="refresh",
            realm="user",
            tv=0,
            iat=int((issued_at or self.core.now - timedelta(days=1)).timestamp()),
            exp=int((expires_at or self.core.now + timedelta(days=4)).timestamp()),
        )
        if device:
            payload["did"] = str(self.core.device_id)
        payload.update(overrides)
        for claim in omit:  # older historical shapes lack these claims
            payload.pop(claim, None)
        return core._SecretString(
            jwt.encode(payload, self.settings.jwt_secret.get_secret_value(), algorithm="HS256")
        )

    async def exchange(self, legacy, operation, epoch=None):
        __tracebackhide__ = True
        reply = await self.post(
            "/legacy-exchange",
            {"legacy_refresh_token": legacy, "request_id": operation},
            epoch=self.epoch if epoch is None else epoch,
        )
        if reply.status_code == 200:
            from uuid import UUID

            self.core.initial = SimpleNamespace(session_id=UUID(reply.json()["session_id"]))
            row = await self.core.read_session()
            self.core.device_id = row.device_id
        return reply


async def _assure_operator_chain(harness, c):
    """An admin chain carries authority only with its UV assurance row, the operator's
    current credential and token version (refusal is the fixed 401 ``revoked``). The fixture
    chain stands for a real passkey sign-in, so it gets the rows that sign-in writes.

    The credential is a REAL P-256 key pair: the COSE public key is stored, and the private
    half is returned (fictional, scratch-only) so a browser case can load it into a Chromium
    virtual authenticator and answer the console's step-up prompt for real."""
    from base64 import b64encode
    from uuid import uuid4

    import cbor2
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from webauthn.helpers import bytes_to_base64url

    from app.config import get_settings
    from app.models.admin_security import AdminSessionAssurance, AdminWebauthnCredential

    key = ec.generate_private_key(ec.SECP256R1())
    numbers = key.public_key().public_numbers()
    cose = cbor2.dumps(
        {
            1: 2,
            3: -7,
            -1: 1,
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        }
    )
    raw_id = uuid4().bytes
    async with harness.observer() as session:
        credential = AdminWebauthnCredential(
            admin_user_id=c.user_id, credential_id=bytes_to_base64url(raw_id), public_key=cose
        )
        session.add(credential)
        await session.flush()
        session.add(
            AdminSessionAssurance(
                session_id=c.initial.session_id,
                admin_user_id=c.user_id,
                credential_id=credential.id,
                token_version=await session.scalar(
                    select(AdminUser.token_version).where(AdminUser.id == c.user_id)
                ),
                uv_verified_at=c.now,
            )
        )
        await session.commit()
    return {
        "credentialId": b64encode(raw_id).decode(),
        "privateKey": b64encode(
            key.private_bytes(
                serialization.Encoding.DER,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        ).decode(),
        "rpId": get_settings().operator_console().rp_id,
        "userHandle": b64encode(c.user_id.bytes).decode(),
    }


@asynccontextmanager
async def browser_case(harness, *, realm="user", legacy=False):
    __tracebackhide__ = True
    from uuid import uuid4

    from redis.asyncio import Redis

    from app import config, main
    from app.api import browser_sessions as api
    from app.security import browser_transport, tokens
    from app.services import cost_admission, ratelimit
    from tests.pg_races import validate_redis_url
    from tests.test_cost_admission import ScriptClient
    from tests.test_sessions_core import LocalHarness

    monkeypatch = pytest.MonkeyPatch()
    redis = None
    async with session_case(harness, transport="browser", realm=realm, legacy=legacy) as c:
        try:
            if realm == "admin" and c.initial is not None:
                await _assure_operator_chain(harness, c)
            b = BrowserCase()
            b.core, b.context_id, b.epoch = c, c.browser.context_id, c.browser.epoch
            b.context_ids = {c.browser.context_id}
            b.origin = (
                "https://admin.eu.example.org" if realm == "admin" else "https://app.eu.example.org"
            )
            b.prefix = "/admin/auth" if realm == "admin" else "/auth"
            # API is a same-site host in the fixture; realm Origin stays separate.
            b.cookie_host = "app.eu.example.org"
            settings = Settings(
                _env_file=None,
                session_mode="enforce",
                auth_region=c.policy.region,
                auth_deployment_epoch=c.policy.deployment_epoch,
                auth_user_issuer=ISSUERS["user"],
                auth_admin_issuer=ISSUERS["admin"],
                auth_user_audience=AUDIENCES["user"],
                auth_admin_audience=AUDIENCES["admin"],
                browser_user_origins=["https://app.eu.example.org"],
                browser_admin_origins=["https://admin.eu.example.org"],
                legacy_issuance_cutoff=c.now if legacy else None,
                legacy_refresh_until=c.now + timedelta(days=30) if legacy else None,
                legacy_regional_keys_attested=legacy,
            )
            b.settings = settings
            b.network_key = f"s02-test:{uuid4().hex}:network"
            global_key = f"s02-test:{uuid4().hex}:global"
            monkeypatch.setattr(
                ratelimit, "browser_network_key", lambda request, realm: b.network_key
            )
            monkeypatch.setattr(cost_admission, "ANONYMOUS_KEY", global_key)
            modules = [config, main, api, browser_transport, tokens, core, ratelimit]
            # Imported after the tests' RED phase has proved the isolated validator absent.
            from app.services import legacy_sessions

            modules.append(legacy_sessions)
            for module in modules:
                if hasattr(module, "get_settings"):
                    monkeypatch.setattr(module, "get_settings", lambda: settings)
            monkeypatch.setattr(contexts, "_now", lambda: c.now)
            monkeypatch.setattr(tokens, "_now", lambda: contexts._now())
            app = main.create_app()

            async def db():
                async with harness.observer() as session:
                    yield session

            app.dependency_overrides[get_session] = db
            if isinstance(harness, LocalHarness):
                # Sequential feedback only. Strict store evidence always uses real Redis.
                store = ScriptClient()
            else:
                url = os.environ.get("DM_TEST_REDIS_URL")
                if not url:
                    pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
                redis = Redis.from_url(validate_redis_url(url))
                await redis.ping()
                store = redis
            b.store, b.app = store, app
            app.dependency_overrides[get_redis] = lambda: store
            b.refresh_cookie_name, b.context_cookie_name = browser_transport.cookie_names(
                settings, realm
            )
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="https://app.eu.example.org"
            ) as client:
                b.client = client
                client.cookies.set(
                    b.context_cookie_name, c.browser.secret, domain=b.cookie_host, path="/"
                )
                if c.initial:
                    client.cookies.set(
                        b.refresh_cookie_name,
                        c.initial.refresh_token,
                        domain=b.cookie_host,
                        path="/",
                    )
                yield b
        finally:
            if redis:
                await redis.delete(b.network_key, global_key)
                await redis.aclose()
            monkeypatch.undo()
            async with harness.observer() as session:
                from sqlalchemy import select

                from app.models import AuthSession

                principal_column = (
                    AuthSession.user_id if realm == "user" else AuthSession.admin_user_id
                )
                b.context_ids.update(
                    (
                        await session.scalars(
                            select(AuthSession.browser_context_id).where(
                                principal_column == c.user_id
                            )
                        )
                    ).all()
                )
                await session.execute(
                    delete(LegacyRefreshExchange).where(
                        LegacyRefreshExchange.browser_context_id == c.browser.context_id
                    )
                )
                await session.execute(
                    delete(BrowserAuthContext).where(
                        BrowserAuthContext.id.in_(
                            [
                                identifier
                                for identifier in b.context_ids
                                if identifier and identifier != c.browser.context_id
                            ]
                        )
                    )
                )
                await session.commit()


@pytest.fixture
async def browser_redis():
    """Only explicit disposable Redis; callers clean their own namespaced keys."""
    from redis.asyncio import Redis

    from tests.pg_races import validate_redis_url

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    store = Redis.from_url(validate_redis_url(url))
    await store.ping()
    try:
        yield store
    finally:
        await store.aclose()


@pytest.fixture
async def exhausted_browser_network(browser_redis):
    async def exhaust(case):
        # The case already binds this real client and a unique realm/network key.
        clock = await browser_redis.time()
        await browser_redis.hset(
            case.network_key, mapping={"started": clock[0] * 1000 + clock[1] // 1000, "count": 60}
        )
        await browser_redis.pexpire(case.network_key, 60000)

    return exhaust
