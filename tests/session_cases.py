"""Fictional, independently observed session fixtures; no implicit database selection."""

import base64
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, update

from app.models import (
    AdminUser,
    AuditLog,
    AuthSecurityNotice,
    AuthSession,
    BrowserAuthContext,
    Family,
    FamilyMember,
    Membership,
    Notification,
    RefreshCredential,
    TotpUsedStep,
    User,
    UserDevice,
)
from app.models.audit import ActorType, AuditAction
from app.security.xwing import xwing_keygen_derand
from app.services import sessions as core

# The harness's fictional installation namespace. Patient and operator tokens are separate
# realms with their own issuer and audience, as in every deployment: production and staging
# refuse equal issuers (Settings.validate_for_production), so the harness never shares one.
REGION = "eu"
DEPLOYMENT_EPOCH = UUID(int=701)
ISSUERS = {"user": "https://app.eu.example.org", "admin": "https://admin.eu.example.org"}
AUDIENCES = {"user": "dossiermd:eu:user", "admin": "dossiermd:eu:admin"}
POLICY_SETTINGS = {
    "auth_region": REGION,
    "auth_deployment_epoch": DEPLOYMENT_EPOCH,
    "auth_user_issuer": ISSUERS["user"],
    "auth_admin_issuer": ISSUERS["admin"],
    "auth_user_audience": AUDIENCES["user"],
    "auth_admin_audience": AUDIENCES["admin"],
}


def point_policy_at_case(monkeypatch):
    """Point the process settings' session policy at the harness namespace; returns them."""
    from app.config import get_settings

    settings = get_settings()
    for name, value in POLICY_SETTINGS.items():
        monkeypatch.setattr(settings, name, value)
    return settings


def harness_policy(realm="user"):
    """The session policy ``session_case`` issues under for ``realm``."""
    return core.SessionPolicy(
        region=REGION,
        issuer=ISSUERS[realm],
        audience=AUDIENCES[realm],
        deployment_epoch=DEPLOYMENT_EPOCH,
        access_seconds=900 if realm == "user" else 300,
        idle_seconds=30 * 86400 if realm == "user" else 1800,
        absolute_seconds=90 * 86400 if realm == "user" else 8 * 3600,
    )


def request_id(n):
    return core._SecretString(base64.urlsafe_b64encode(n.to_bytes(32, "big")).decode().rstrip("="))


def fresh_request_id():
    return request_id(int.from_bytes(uuid4().bytes))


async def refresh(client, refresh_token, **kwargs):
    """One native refresh of ``refresh_token``, as a phone sends it."""
    return await client.post(
        "/auth/refresh",
        json={"refresh_token": refresh_token, "request_id": fresh_request_id()},
        **kwargs,
    )


async def issue_session(user_id, sessions=None):
    """A new session's (access, refresh) tokens for a committed user, made without signing in."""
    from app import db
    from app.config import get_settings

    async with (sessions or db.SessionLocal)() as session:
        now = datetime.now(UTC)
        outcome = await core.create_session(
            session,
            realm="user",
            principal_id=user_id,
            device_id=None,
            transport="native",
            browser=None,
            policy=core.session_policy(get_settings(), "user"),
            now=now,
        )
        assert outcome.result is not None, outcome.failure
        row = await session.get(AuthSession, outcome.result.session_id)
        access = core.access_for_session(row, now=now)
        return access, outcome.result.refresh_token


async def issue_access(user_id, sessions=None):
    return (await issue_session(user_id, sessions))[0]


async def forget_used_codes():
    """Let a test use the current authenticator code again, as if the next one had come."""
    from app.db import SessionLocal

    async with SessionLocal() as session:
        await session.execute(delete(TotpUsedStep))
        await session.commit()


async def expire_session(session_id):
    """Age a session past its idle limit, as a phone kept offline for a month finds it."""
    from app.db import SessionLocal

    async with SessionLocal() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == UUID(str(session_id)))
            .values(idle_expires_at=datetime.now(UTC) - timedelta(days=1))
        )
        await session.commit()


def detached(session, row):
    if row is None:
        return None
    session.expunge(row)
    # SQLite host feedback uses the same UTC instants as PostgreSQL.
    for name, value in list(vars(row).items()):
        if isinstance(value, datetime) and value.tzinfo is None:
            setattr(row, name, value.replace(tzinfo=UTC))
    return row


@dataclass
class SessionCase:
    harness: object
    policy: object
    user_id: UUID
    device_id: UUID | None
    browser: object
    now: datetime
    initial: object
    initial_device_epoch: int
    realm: str
    transport: str
    family_id: UUID
    member_id: UUID
    extra_user_ids: list[UUID] = field(default_factory=list)

    async def notice(self, session, chain, now):
        if self.realm == "admin":
            session.add(
                AuditLog(
                    actor_type=ActorType.admin,
                    actor_id=str(self.user_id),
                    action=AuditAction.admin_login,
                    reason="fixture_reuse_notice",
                )
            )
        else:
            from app.services.security_alerts import notify_refresh_reuse

            await notify_refresh_reuse(session, chain, now)
        await session.flush()

    async def counts(self):
        from types import SimpleNamespace

        async with self.harness.observer() as session:
            return SimpleNamespace(
                credentials=await session.scalar(
                    select(func.count())
                    .select_from(RefreshCredential)
                    .where(RefreshCredential.session_id == self.initial.session_id)
                ),
                reuse_audits=await session.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(
                        AuditLog.actor_id == str(self.user_id),
                        AuditLog.action == AuditAction.session_reuse,
                    )
                ),
                reuse_notices=await session.scalar(
                    select(func.count())
                    .select_from(Notification)
                    .where(
                        Notification.user_id == self.user_id, Notification.kind == "session_reuse"
                    )
                ),
                # The durable account intent, committed with the revocation.
                reuse_intents=await session.scalar(
                    select(func.count())
                    .select_from(AuthSecurityNotice)
                    .where(
                        AuthSecurityNotice.user_id == self.user_id,
                        AuthSecurityNotice.kind == "session_reuse",
                    )
                ),
                pending_intents=await session.scalar(
                    select(func.count())
                    .select_from(AuthSecurityNotice)
                    .where(
                        AuthSecurityNotice.user_id == self.user_id,
                        AuthSecurityNotice.delivered_at.is_(None),
                    )
                ),
            )

    async def deliver_notices(self):
        """Run the minute cron's projector against this harness's database."""
        from app.services.auth_security_notices import deliver_security_notices

        return await deliver_security_notices(self.harness.observer)

    async def logout(self, raw, *, at=None):
        __tracebackhide__ = True
        async with self.harness.observer() as session:
            await core.logout_from_refresh(
                session,
                presented=raw,
                realm=self.realm,
                transport=self.transport,
                browser=self.browser,
                policy=self.policy,
                now=at or self.now,
            )

    async def new_login(self):
        return await self.create()

    async def prune(self, *, at, batch=500, policy=None, drain=False):
        """One prune pass, or with ``drain`` passes until one changes nothing: ``prune`` is global,
        so a policy that makes earlier tests' retained chains eligible (a new deployment epoch)
        can fill a pass's budget before it reaches this case's rows."""
        total = 0
        for _ in range(100 if drain else 1):
            async with self.harness.observer() as session:
                count = await core.prune(session, policy=policy or self.policy, now=at, batch=batch)
                await session.commit()
            total += count
            if not count:
                break
        return total

    async def advance_account_version(self):
        async with self.harness.observer() as session:
            await core.lock_credential_user(session, self.user_id)
            await session.execute(
                update(User)
                .where(User.id == self.user_id)
                .values(token_version=User.token_version + 1)
            )
            await session.commit()

    async def advance_device_epoch(self):
        async with self.harness.observer() as session:
            await core.revoke_device_chains(
                session,
                user_id=self.user_id,
                device_id=self.device_id,
                now=self.now,
                reason="fixture_revoke",
            )
            await session.commit()

    def create_args(self, **overrides):
        __tracebackhide__ = True
        return (
            dict(
                realm=self.realm,
                principal_id=self.user_id,
                device_id=self.device_id,
                transport=self.transport,
                browser=self.browser,
                policy=self.policy,
                now=self.now,
            )
            | overrides
        )

    def rotate_args(self, raw, operation, *, at=None, **overrides):
        __tracebackhide__ = True
        return (
            dict(
                presented=raw,
                request_id=operation,
                realm=self.realm,
                transport=self.transport,
                browser=self.browser,
                policy=self.policy,
                now=at or self.now,
                write_reuse_notice=self.notice,
            )
            | overrides
        )

    async def create(self, **overrides):
        __tracebackhide__ = True
        async with self.harness.observer() as session:
            return await core.create_session(session, **self.create_args(**overrides))

    async def rotate(self, raw, operation, **overrides):
        __tracebackhide__ = True
        async with self.harness.observer() as session:
            return await core.rotate(session, **self.rotate_args(raw, operation, **overrides))

    async def read_session(self):
        async with self.harness.observer() as session:
            return detached(session, await session.get(AuthSession, self.initial.session_id))

    async def credentials(self):
        async with self.harness.observer() as session:
            rows = list(
                (
                    await session.scalars(
                        select(RefreshCredential)
                        .where(RefreshCredential.session_id == self.initial.session_id)
                        .order_by(RefreshCredential.generation)
                    )
                ).all()
            )
            return [detached(session, row) for row in rows]

    async def device(self):
        async with self.harness.observer() as session:
            return detached(session, await session.get(UserDevice, self.device_id))


async def assure_operator_chain(harness, c):
    """An admin chain carries authority only with its UV assurance row, the operator's
    current credential and token version (refusal is the fixed 401 ``revoked``). The fixture
    chain stands for a real passkey sign-in, so it gets the rows that sign-in writes."""
    from app.models.admin_security import AdminSessionAssurance, AdminWebauthnCredential

    async with harness.observer() as session:
        if await session.get(AdminSessionAssurance, c.initial.session_id) is not None:
            return  # idempotent: the browser fixtures call it again for the same chain
        credential = AdminWebauthnCredential(
            admin_user_id=c.user_id, credential_id=uuid4().hex, public_key=b"fictional-cose-key"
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


@asynccontextmanager
async def session_case(
    harness,
    *,
    transport="native",
    realm="user",
    absent_device=False,
    context_seconds=90 * 86400,
    signed_in=True,
):
    __tracebackhide__ = True
    now = datetime(2026, 10, 18, 12, tzinfo=UTC)
    principal_id, device_id, family_id, member_id, context_id = (uuid4() for _ in range(5))
    policy = harness_policy(realm)
    secret = request_id(700)
    # Prune counts in these cases are global, so start from a database with nothing to prune,
    # whatever earlier tests left. The sharded PG lane runs a different set of earlier tests
    # than the single run did, and test_rotation_waits_for_pruner_account_lock pruned 47, not 1.
    async with harness.observer() as session:
        for _ in range(100):
            if not await core.prune(session, policy=policy, now=now + timedelta(days=36500)):
                break
        await session.commit()
    browser = core.BrowserBinding(context_id, 0, secret) if transport == "browser" else None
    case = SessionCase(
        harness,
        policy,
        principal_id,
        device_id if realm == "user" and not absent_device else None,
        browser,
        now,
        None,
        0,
        realm,
        transport,
        family_id,
        member_id,
    )
    try:
        async with harness.observer() as session:
            principal = (User if realm == "user" else AdminUser)(
                id=principal_id,
                email=f"session-{principal_id.hex}@example.com",
                password_hash="fictional-unused-password-hash",
                display_name="Test",
            )
            if realm == "user":
                principal.pub_user_kem = xwing_keygen_derand(os.urandom(32)).public_key
            session.add(principal)
            await session.flush()
            if realm == "user":
                session.add(Family(id=family_id, name="Synthetic session test"))
                await session.flush()
                session.add_all(
                    [
                        Membership(user_id=principal_id, family_id=family_id),
                        FamilyMember(
                            id=member_id,
                            family_id=family_id,
                            user_id=principal_id,
                            is_self=True,
                            display_name="Test",
                        ),
                    ]
                )
                if not absent_device:
                    session.add(
                        UserDevice(
                            id=device_id,
                            user_id=principal_id,
                            client_device_id=uuid4().hex,
                            last_seen_at=now,
                        )
                    )
            if browser:
                session.add(
                    BrowserAuthContext(
                        id=context_id,
                        secret_hash=core.hash_browser_secret(secret, realm),
                        epoch=0,
                        state="reserved",
                        created_at=now,
                        expires_at=now + timedelta(seconds=context_seconds),
                    )
                )
            await session.commit()
        if signed_in:
            answer = await case.create()
            assert answer.failure is None, "fixture session creation failed"
            case.initial = answer.result
            row = await case.read_session()
            case.device_id = row.device_id
            case.initial_device_epoch = row.device_epoch
        yield case
    finally:
        async with harness.observer() as session:
            # The context first, as the app does: a request still finishing would deadlock with us.
            await session.execute(
                select(BrowserAuthContext.id)
                .where(BrowserAuthContext.id == context_id)
                .with_for_update()
            )
            # Auth FKs cascade; audit IDs are not FKs and must be explicitly removed.
            await session.execute(delete(AuditLog).where(AuditLog.actor_id == str(principal_id)))
            if realm == "user":
                await session.execute(delete(Family).where(Family.id == family_id))
            cls = User if realm == "user" else AdminUser
            await session.execute(delete(cls).where(cls.id == principal_id))
            if case.extra_user_ids:
                await session.execute(delete(User).where(User.id.in_(case.extra_user_ids)))
            await session.execute(
                delete(BrowserAuthContext).where(BrowserAuthContext.id == context_id)
            )
            await session.commit()
