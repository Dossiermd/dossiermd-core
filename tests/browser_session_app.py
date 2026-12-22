"""Private IPC fixture over real session routes/stores. Never mount a test HTTP issuer."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import traceback
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from urllib.parse import urlsplit

from tests.edition import extension_tests

ORIGINS = {
    "user": "https://app.eu.dossiermd.test:7441",
    "admin": "https://admin.eu.dossiermd.test:7442",
}
if os.environ.get("DM_SESSION_E2E_LOOPBACK") == "1":
    ORIGINS = {"user": "http://localhost:7444", "admin": "http://localhost:7445"}
NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


def validate_harness_environment():
    from tests.pg_races import validate_database_url, validate_redis_url

    if os.environ.get("DM_SESSION_E2E_DISPOSABLE") != "1":
        raise ValueError("Set DM_SESSION_E2E_DISPOSABLE=1 for explicit scratch-store consent")
    db = validate_database_url(os.environ.get("DM_TEST_DATABASE_URL"))
    redis = validate_redis_url(os.environ.get("DM_TEST_REDIS_URL"))
    for host in (db.host, urlsplit(redis).hostname):
        try:
            loopback = host == "localhost" or ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Browser harness stores must be loopback disposable instances")
    return db, redis


try:  # the private test cases name the extension
    _HOSTED_EXTENSION = extension_tests().EXTENSION
except ImportError:
    _HOSTED_EXTENSION = ""


def create_session_test_app():
    db_url, redis_url = validate_harness_environment()
    # Configure before app.db (and its cached settings) is first imported.
    os.environ.update(
        {
            "DM_ENVIRONMENT": "development",
            # The demo entrances under test are the hosted extension's.
            "DM_EXTENSIONS": _HOSTED_EXTENSION,
            "DM_KMS_BACKEND": "local",
            "DM_DATABASE_URL": db_url.render_as_string(hide_password=False),
            "DM_REDIS_URL": redis_url,
            "DM_SESSION_MODE": "enforce",
            "DM_AUTH_REGION": "eu",
            "DM_AUTH_DEPLOYMENT_EPOCH": "00000000-0000-0000-0000-0000000002bd",
            "DM_AUTH_USER_ISSUER": ORIGINS["user"],
            "DM_AUTH_ADMIN_ISSUER": ORIGINS["admin"],
            "DM_AUTH_USER_AUDIENCE": "dossiermd:eu:user",
            "DM_AUTH_ADMIN_AUDIENCE": "dossiermd:eu:admin",
            "DM_BROWSER_USER_ORIGINS": json.dumps([ORIGINS["user"]]),
            "DM_BROWSER_ADMIN_ORIGINS": json.dumps([ORIGINS["admin"]]),
            "DM_WEBAUTHN_RP_ID": "dossiermd.test",
            # The patient RP only. The operator console has its OWN RP ID (its exact host) and
            # origin, derived from DM_ADMIN_CONSOLE_ORIGIN, and never shares the patient list.
            "DM_WEBAUTHN_ORIGINS": ORIGINS["user"],
            "DM_ADMIN_CONSOLE_ORIGIN": ORIGINS["admin"],
            "DM_BROWSER_COOKIE_MODE": "loopback"
            if os.environ.get("DM_SESSION_E2E_LOOPBACK") == "1"
            else "secure",
            "DM_AUTO_CREATE_SCHEMA": "false",
            "DM_EMAIL_VERIFICATION": "false",
            "DM_EMBEDDING_BACKEND": "local-stub",
            "DM_MASTER_KEY": "DossierMDTestOnlyMasterKeyNotARealSecret000=",
            "DM_JWT_SECRET": secrets.token_urlsafe(48),
            "DM_LEGACY_ISSUANCE_CUTOFF": NOW.isoformat(),
            "DM_LEGACY_REFRESH_UNTIL": (NOW + timedelta(days=30)).isoformat(),
            "DM_LEGACY_REGIONAL_KEYS_ATTESTED": "true",
        }
    )
    from redis.asyncio import Redis
    from sqlalchemy import delete, func, select, update

    from app import db, realtime
    from app.config import get_settings
    from app.deps import get_redis
    from app.main import create_app
    from app.models import (
        AdminUser,
        AuthSession,
        BrowserAuthContext,
        FamilyMember,
        InstanceSetting,
        LegacyRefreshExchange,
        Notification,
        User,
    )
    from app.models.record import RecordType
    from app.security import tokens, totp
    from app.security.boundary import provision_family_key
    from app.security.principal import Principal
    from app.services import browser_sessions, cost_admission, email, ratelimit
    from app.services import sessions as core
    from app.services.records import create_record
    from tests.browser_session_cases import BrowserCase, _assure_operator_chain
    from tests.edition import hosted_cases
    from tests.pg_races import assert_migrated
    from tests.session_cases import session_case
    from tests.test_sessions_core import LocalHarness

    class FixtureMail:
        async def send(self, *, to, subject, text):
            # Real producers may send; no console/SMTP sink or credential-bearing log.
            return None

    email.get_email_sender = lambda: FixtureMail()
    get_settings.cache_clear()
    settings = get_settings()
    clock = [NOW]
    browser_sessions._now = tokens._now = lambda: clock[0]
    # Every request rereads its session chain at the process clock (deps._validated_session, which
    # imports this function per call). Operator chains last 30 minutes (validated on
    # each request), so against the fixed fixture dates only the fixture clock can answer.
    validate_access_session = core.validate_access_session

    async def at_fixture_clock(session, *, payload, realm, now):
        return await validate_access_session(session, payload=payload, realm=realm, now=clock[0])

    core.validate_access_session = at_fixture_clock
    # Live-update tickets (POST /events/ticket, GET /events) judge the session at
    # sessions.utc_now, the stream-authority clock "tests patch". Left on the wall clock, the
    # fixture chain (dated at NOW) reads as long expired, the mint answers 401, and the SPA
    # ends the very session that /me just accepted, taking its local drafts with it.
    from app.services import sessions as session_services

    session_services.utc_now = lambda: clock[0]
    # Operator step-up: the operator chain (30 minutes, dated at the fixture clock) is rechecked at
    # the process clock by the step-up routes and by the receipt-consuming mutation. Run both at
    # the fixture clock too, or the fictional chain reads as long expired ("revoked").
    from app.api import admin as admin_api
    from app.api import admin_auth
    from app.services import admin_factors

    admin_auth._now = lambda: clock[0]

    async def consume_at_fixture_clock(session, current, receipt, purpose, target):
        return await admin_factors.consume_operator_step_up_locked(
            session,
            admin_id=current.admin.id,
            session_id=current.session_id,
            receipt=receipt,
            purpose=purpose,
            target=target,
            now=clock[0],
        )

    admin_api._consume_step_up = consume_at_fixture_clock
    matching_step = totp.matching_step
    totp.matching_step = lambda secret, code, **kwargs: matching_step(
        secret, code, **({"at": clock[0].timestamp()} | kwargs)
    )
    namespace = "session-e2e:" + secrets.token_hex(16)
    cost_admission.ANONYMOUS_KEY = namespace + ":global"
    network_key = ratelimit.browser_network_key
    ratelimit.browser_network_key = lambda request, realm: (
        namespace + ":" + network_key(request, realm)
    )
    app = create_app()
    stack = AsyncExitStack()
    cases = []
    created_contexts = set()
    # The demo is the hosted extension's; on the core alone it is always off.
    demo_switch = hosted_cases("demo_switch")
    demo_on = demo_switch.demo_enabled() if demo_switch else False
    demo_override = {"changed": False, "prior": None, "enabled": demo_on}
    original_read_context = browser_sessions.read_context

    async def read_context(*args, **kwargs):
        result = await original_read_context(*args, **kwargs)
        created_contexts.add(result.context_id)
        return result

    browser_sessions.read_context = read_context
    store = Redis.from_url(redis_url)
    app.dependency_overrides[get_redis] = lambda: store
    # GET /events reads the app's own Redis, which only the real lifespan sets. Without it every
    # stream was refused, so a page kept asking for a new ticket and never settled: a request sent
    # as the page was left evicted it from the back/forward cache for the wrong reason.
    app.state.redis = store
    harness = LocalHarness(db.engine)

    async def command(message):
        action = message.get("action")
        if action == "advance":
            ms = message["ms"]
            if not isinstance(ms, int) or not 0 <= ms <= 86400000:
                raise ValueError("Invalid clock advance")
            clock[0] += timedelta(milliseconds=ms)
            return {"elapsedMs": int((clock[0] - NOW).total_seconds() * 1000)}
        if action == "seed":
            realm, legacy = message["realm"], message.get("legacy", False)
            if realm not in ORIGINS or realm == "admin" and legacy:
                raise ValueError("Invalid fixture realm")
            c = await stack.enter_async_context(
                session_case(harness, realm=realm, transport="browser", legacy=True)
            )
            created_contexts.add(c.browser.context_id)
            c.now = clock[0]
            c.policy = replace(c.policy, issuer=ORIGINS[realm])
            c.browser = replace(c.browser, secret=secrets.token_urlsafe(32))
            async with harness.observer() as session:
                principal = await session.get(User if realm == "user" else AdminUser, c.user_id)
                principal.display_name = "PHI-browser-sentinel"
                if realm == "user":
                    principal.disclaimer_acknowledged_at = clock[0]
                    principal.email_verified_at = clock[0]
                    await session.execute(
                        update(FamilyMember)
                        .where(FamilyMember.user_id == c.user_id)
                        .values(display_name="PHI-browser-sentinel")
                    )
                    await provision_family_key(
                        session, c.family_id, recovery_holder_user_id=c.user_id
                    )
                    await session.flush()
                    await create_record(
                        session,
                        family_id=c.family_id,
                        member_id=c.member_id,
                        record_type=RecordType.condition,
                        title="PHI-record-sentinel",
                        principal=Principal.user(str(c.user_id)),
                    )
                else:
                    from uuid import uuid4

                    patient_id = uuid4()
                    session.add(
                        User(
                            id=patient_id,
                            email=f"browser-{patient_id.hex}@example.com",
                            display_name="PHI-record-sentinel",
                            password_hash="fictional-unused-password",
                        )
                    )
                    c.extra_user_ids.append(patient_id)
                ctx = await session.get(BrowserAuthContext, c.browser.context_id)
                ctx.secret_hash = core.hash_browser_secret(c.browser.secret, realm)
                await session.commit()
            passkey = None
            if not legacy:
                outcome = await c.create()
                if outcome.failure:
                    raise ValueError("Fixture core session refused")
                c.initial = outcome.result
                if realm == "admin":
                    # The committed operator chain stands for a passkey sign-in, so it
                    # carries the UV assurance row refresh and every request now require.
                    passkey = await _assure_operator_chain(harness, c)
            cases.append(c)
            cookies = []
            if c.initial:
                refresh, context = __import__(
                    "app.security.browser_transport", fromlist=["cookie_names"]
                ).cookie_names(settings, realm)
                cookies = [
                    {
                        "name": name,
                        "value": value,
                        "url": ORIGINS[realm],
                        "httpOnly": True,
                        "secure": settings.browser_cookie_mode == "secure",
                        "sameSite": "Strict",
                    }
                    for name, value in (
                        (context, c.browser.secret),
                        (refresh, c.initial.refresh_token),
                    )
                ]
            b = BrowserCase()
            b.core, b.settings = c, settings
            # Values travel only over inherited pipes and the capability-protected control.
            return {
                "cookies": cookies,
                "legacy": await b.legacy_pair() if legacy else None,
                "legacyAccess": await b.legacy_pair(type="access") if legacy else None,
                "passkey": passkey,
                "recordPath": f"/families/{c.family_id}/records"
                if realm == "user"
                else "/admin/users",
                "mutationPath": "/me" if realm == "user" else f"/admin/users/{patient_id}",
            }
        if action == "enableDemoEntrance":
            if demo_switch is None:
                raise RuntimeError("enableDemoEntrance needs the hosted extension")
            c = next(case for case in cases if case.realm == "user")
            async with harness.observer() as session:
                state = await session.get(InstanceSetting, "demo")
                if not demo_override["changed"]:
                    demo_override["prior"] = dict(state.value) if state else None
                    demo_override["enabled"] = demo_switch.demo_enabled()
                    demo_override["changed"] = True
                if state:
                    state.value = {"user_id": str(c.user_id)}
                else:
                    session.add(InstanceSetting(key="demo", value={"user_id": str(c.user_id)}))
                user = await session.get(User, c.user_id)
                user.is_demo = True
                demo_switch.set_demo_enabled(True)
                await session.commit()
            return {}
        if action == "state":
            live = revoked = generation = notices = rotations = 0
            async with harness.observer() as session:
                for c in cases:
                    column = AuthSession.user_id if c.realm == "user" else AuthSession.admin_user_id
                    rows = (
                        await session.scalars(select(AuthSession).where(column == c.user_id))
                    ).all()
                    live += sum(row.revoked_at is None for row in rows)
                    revoked += sum(row.revoked_at is not None for row in rows)
                    generation = max([generation, *(row.current_generation for row in rows)])
                    rotations += sum(row.current_generation for row in rows)
                    if c.realm == "user":
                        notices += await session.scalar(
                            select(func.count())
                            .select_from(Notification)
                            .where(
                                Notification.user_id == c.user_id,
                                Notification.kind == "session_reuse",
                            )
                        )
            return {
                "liveSessionCount": live,
                "revokedSessionCount": revoked,
                "generation": generation,
                "rotationCount": rotations,
                "reuseNoticeCount": notices,
                "oldSessionRevoked": revoked > 0,
            }
        if action == "dispose":
            async with harness.observer() as session:
                if demo_override["changed"]:
                    state = await session.get(InstanceSetting, "demo")
                    if demo_override["prior"] is None:
                        await session.delete(state)
                    else:
                        state.value = demo_override["prior"]
                    demo_switch.set_demo_enabled(demo_override["enabled"])
                    demo_override["changed"] = False

                await session.execute(
                    delete(LegacyRefreshExchange).where(
                        LegacyRefreshExchange.browser_context_id.in_(created_contexts)
                    )
                )
                await session.commit()
            await stack.aclose()
            cases.clear()
            async with harness.observer() as session:
                await session.execute(
                    delete(BrowserAuthContext).where(BrowserAuthContext.id.in_(created_contexts))
                )
                await session.commit()
            created_contexts.clear()
            keys = [key async for key in store.scan_iter(match=namespace + ":*")]
            if keys:
                await store.delete(*keys)
            # Release enrollments survive cleanup, including consumed TOTP steps.
            # Keep their clock monotonic so the next case can use a fresh code.
            return {}
        raise ValueError("Unknown private fixture action")

    # In-process tests exercise the same private actions without opening IPC/sockets.
    app.state.fixture_command = command

    async def ipc():
        reader = os.fdopen(3, "r")
        writer = os.fdopen(4, "w")
        try:
            while line := await asyncio.to_thread(reader.readline):
                try:
                    value = json.loads(line)
                    result = await command(value)
                    response = {"id": value["id"], "result": result}
                except Exception as error:
                    # Throwaway local stack: the real cause goes to the runner's stderr and the reply.
                    traceback.print_exc()
                    response = {
                        "id": value.get("id"),
                        "error": f"Private fixture operation failed: {type(error).__name__}: {error}",
                    }
                writer.write(json.dumps(response) + "\n")
                writer.flush()
        finally:
            reader.close()
            writer.close()

    @asynccontextmanager
    async def lifespan(_):
        await assert_migrated(db.engine)
        await store.ping()
        task = asyncio.create_task(ipc())
        try:
            yield
        finally:
            task.cancel()
            await command({"action": "dispose"})
            await realtime.close_subscriber()
            await store.aclose()
            await db.engine.dispose()

    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    import uvicorn

    class FixtureServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                os.write(4, b'{"ready":true}\n')

    asyncio.run(
        FixtureServer(
            uvicorn.Config(
                create_session_test_app(),
                host="127.0.0.1",
                port=7440,
                access_log=False,
                log_level="warning",
                server_header=False,
            )
        ).serve()
    )
