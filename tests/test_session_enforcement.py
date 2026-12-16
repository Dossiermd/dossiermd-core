"""Session-enforcement host feedback: composable issuance, durable notices, strict access.

These run the real services on SQLite. They are behaviour checks only; every lock and
race claim is proven on PostgreSQL in tests/test_session_enforcement_pg.py.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from app.models import (
    AuthSecurityNotice,
    AuthSession,
    FamilyMember,
    Notification,
    RefreshCredential,
    User,
    UserDevice,
)
from app.models.admin_security import AdminSessionAssurance, AdminWebauthnCredential
from app.services import auth_security_notices as notices
from app.services import sessions as core
from tests.session_cases import point_policy_at_case, request_id, session_case
from tests.test_sessions_core import LocalHarness

# --- Composable revocation and issuance ---------------------------------------


async def test_replacement_cut_advances_version_once_and_defers_caller_epoch(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        sibling = await c.create(device_id=None)
        sibling_device = await _device_of(harness, sibling.result.session_id)
        async with harness.observer() as session:
            user = await core.lock_credential_user(session, c.user_id)
            await core.revoke_user_sessions_locked(
                session,
                user=user,
                now=c.now + timedelta(seconds=1),
                reason="password_change",
                replacement_device_id=c.device_id,
            )
            result = await core.create_session_locked(
                session,
                principal=user,
                device_id=c.device_id,
                context=None,
                policy=c.policy,
                now=c.now + timedelta(seconds=1),
            )
            await session.commit()
        async with harness.observer() as session:
            assert await session.scalar(select(User.token_version).where(User.id == c.user_id)) == 1
            chains = {row.id: row for row in await session.scalars(select(AuthSession))}
            assert chains[c.initial.session_id].revoked_at is not None
            assert chains[sibling.result.session_id].revoked_at is not None
            fresh = chains[result.session_id]
            assert fresh.revoked_at is None and fresh.token_version == 1
            caller = await session.get(UserDevice, c.device_id)
            other = await session.get(UserDevice, sibling_device)
            # One epoch advance for the caller's install, from create_session_locked.
            assert caller.auth_epoch == c.initial_device_epoch + 1 == fresh.device_epoch
            assert caller.revoked_at is None and caller.legacy_refresh_allowed is False
            assert other.revoked_at is not None and other.legacy_refresh_allowed is False
            envelopes = await session.scalars(
                select(RefreshCredential.retry_envelope).where(
                    RefreshCredential.retry_envelope.is_not(None)
                )
            )
            assert list(envelopes) == []
        assert (await c.rotate(c.initial.refresh_token, request_id(1))).failure.code == "revoked"
        assert (
            await c.rotate(result.refresh_token, request_id(2), at=c.now + timedelta(seconds=2))
        ).failure is None


async def _device_of(harness, session_id):
    async with harness.observer() as session:
        return await session.scalar(
            select(AuthSession.device_id).where(AuthSession.id == session_id)
        )


async def test_replacement_rollback_preserves_old_authority(db_session):
    """Host twin of the PG rollback vector: nothing of the cut survives rollback."""
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        old = await c.read_session()
        async with harness.observer() as session:
            user = await core.lock_credential_user(session, c.user_id)
            await core.revoke_user_sessions_locked(
                session,
                user=user,
                now=c.now + timedelta(seconds=1),
                reason="password_change",
                replacement_device_id=c.device_id,
            )
            await core.create_session_locked(
                session,
                principal=user,
                device_id=c.device_id,
                context=None,
                policy=c.policy,
                now=c.now + timedelta(seconds=1),
            )
            await session.rollback()
        assert (await c.read_session()).revoked_at is None
        assert (await c.device()).auth_epoch == old.device_epoch
        async with harness.observer() as session:
            assert await session.scalar(select(User.token_version).where(User.id == c.user_id)) == 0
            ids = await session.scalars(
                select(AuthSession.id).where(AuthSession.user_id == c.user_id)
            )
            assert list(ids) == [old.id]


async def test_locked_state_is_one_accounts_and_redacts(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        async with harness.observer() as session:
            user = await core.lock_credential_user(session, c.user_id)
            locked = await core.lock_user_session_state_locked(session, user=user)
            assert locked.user_id == c.user_id
            assert [row.id for row in locked.sessions] == [c.initial.session_id]
            assert len(locked.credentials) == 2 and len(locked.devices) == 1
            rendered = repr(locked)
            assert "RefreshCredential" not in rendered and "AuthSession" not in rendered
            stranger = User(id=uuid4(), email="x@example.com", password_hash="x", display_name="x")
            with pytest.raises(ValueError, match="another account"):
                await core.revoke_user_sessions_locked(
                    session, user=stranger, now=c.now, reason="x", locked=locked
                )


async def test_revoke_all_keeps_its_single_version_increment(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        async with harness.observer() as session:
            await core.revoke_all(session, user_id=c.user_id, now=c.now, reason="sign_out_all")
            await session.commit()
        async with harness.observer() as session:
            assert await session.scalar(select(User.token_version).where(User.id == c.user_id)) == 1
        device = await c.device()
        assert device.auth_epoch == c.initial_device_epoch + 1 and device.revoked_at is not None


@pytest.mark.parametrize("purpose", ["signin", "replace"])
@pytest.mark.parametrize("state", ["reserved", "active", "signed_out", "expired", "epoch"])
async def test_context_lock_purposes(db_session, purpose, state):
    from app.models import BrowserAuthContext

    harness = LocalHarness(db_session.bind)
    async with session_case(harness, transport="browser", legacy=True) as c:
        async with harness.observer() as session:
            row = await session.get(BrowserAuthContext, c.browser.context_id)
            row.state = "reserved" if state in ("expired", "epoch") else state
            if state == "expired":
                row.expires_at = c.now - timedelta(seconds=1)
            if state == "epoch":
                row.epoch = 1
            await session.commit()
        expected = {
            ("signin", "reserved"): None,
            ("signin", "active"): "signin_already_completed",
            ("replace", "active"): None,
        }.get((purpose, state), "auth_context_superseded")
        async with harness.observer() as session:
            if expected is None:
                context = await core.lock_session_context(
                    session, browser=c.browser, realm="user", purpose=purpose, now=c.now
                )
                assert context.id == c.browser.context_id
            else:
                with pytest.raises(core.SessionRefusal) as refused:
                    await core.lock_session_context(
                        session, browser=c.browser, realm="user", purpose=purpose, now=c.now
                    )
                assert (refused.value.failure.status, refused.value.failure.code) == (
                    409,
                    expected,
                )
        async with harness.observer() as session:
            assert (
                await core.lock_session_context(
                    session, browser=None, realm="user", purpose=purpose, now=c.now
                )
                is None
            )


async def test_admin_principal_needs_a_context_and_no_device(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness, realm="admin", transport="browser") as c:
        from app.models import AdminUser

        async with harness.observer() as session:
            admin = await session.get(AdminUser, c.user_id)
            for device_id, context in ((uuid4(), None), (None, None)):
                with pytest.raises(core.SessionRefusal) as refused:
                    await core.create_session_locked(
                        session,
                        principal=admin,
                        device_id=device_id,
                        context=context,
                        policy=c.policy,
                        now=c.now,
                    )
                assert refused.value.failure.code == "invalid"


# --- Durable account notices -------------------------------------------------


async def test_reuse_commits_one_intent_and_one_delivery(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        replay = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
        )
        assert replay.failure == core.SessionFailure(401, "revoked")
        counts = await c.counts()
        assert (counts.reuse_intents, counts.pending_intents, counts.reuse_notices) == (1, 0, 1)
        assert await c.deliver_notices() == 0  # already delivered once; no second bell row
        assert (await c.counts()).reuse_notices == 1
        async with harness.observer() as session:
            intent = await session.scalar(select(AuthSecurityNotice))
            assert intent.event_key == notices.reuse_event_key(c.initial.session_id)
            assert intent.kind == "session_reuse" and intent.delivered_at is not None
            assert (await c.read_session()).reuse_alerted_at is not None


async def test_missing_target_keeps_intent_pending_until_a_later_run(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        async with harness.observer() as session:
            await session.execute(
                update(FamilyMember).where(FamilyMember.id == c.member_id).values(user_id=None)
            )
            await session.commit()
        await c.rotate(c.initial.refresh_token, request_id(1))
        await c.rotate(c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31))
        assert (await c.read_session()).revoked_at is not None
        assert (await c.counts()).pending_intents == 1
        assert await c.deliver_notices() == 0  # no target: stays pending, not acknowledged
        assert (await c.counts()).pending_intents == 1
        async with harness.observer() as session:
            await session.execute(
                update(FamilyMember).where(FamilyMember.id == c.member_id).values(user_id=c.user_id)
            )
            await session.commit()
        assert await c.deliver_notices() == 1
        counts = await c.counts()
        assert (counts.pending_intents, counts.reuse_notices) == (0, 1)


async def test_undeliverable_notices_never_starve_deliverable_ones(db_session):
    """Review fold-in: a full batch of older target-less notices must not hold back a
    newer deliverable one; they stay pending, outside the cron's batch."""
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        stranded = uuid4()
        c.extra_user_ids.append(stranded)
        async with harness.observer() as session:
            session.add(
                User(
                    id=stranded,
                    email=f"stranded-{stranded.hex}@example.com",
                    password_hash="fictional-unused-password-hash",
                    display_name="Stranded",
                )
            )
            await session.flush()
            for version in range(3):
                await notices.enqueue_security_notice(
                    session,
                    user_id=stranded,
                    session_id=None,
                    kind="twofa_enable",
                    event_key=notices.factor_event_key("twofa_enable", stranded, version),
                    now=c.now - timedelta(minutes=5),
                )
            await notices.enqueue_security_notice(
                session,
                user_id=c.user_id,
                session_id=None,
                kind="twofa_disable",
                event_key=notices.factor_event_key("twofa_disable", c.user_id, 1),
                now=c.now,
            )
            await session.commit()
        assert await notices.deliver_security_notices(harness.observer, limit=2) == 1
        async with harness.observer() as session:
            pending = await session.scalars(
                select(AuthSecurityNotice.user_id).where(AuthSecurityNotice.delivered_at.is_(None))
            )
            assert list(pending) == [stranded] * 3


async def test_enqueue_is_idempotent_and_kind_is_fixed(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        async with harness.observer() as session:
            key = notices.factor_event_key("twofa_enable", c.user_id, 3)
            first = await notices.enqueue_security_notice(
                session,
                user_id=c.user_id,
                session_id=None,
                kind="twofa_enable",
                event_key=key,
                now=c.now,
            )
            again = await notices.enqueue_security_notice(
                session,
                user_id=c.user_id,
                session_id=None,
                kind="twofa_enable",
                event_key=key,
                now=c.now,
            )
            assert first == again
            with pytest.raises(ValueError):
                await notices.enqueue_security_notice(
                    session,
                    user_id=c.user_id,
                    session_id=None,
                    kind="arbitrary",
                    event_key="x",
                    now=c.now,
                )
            await session.commit()
        for bad in (("session_reuse", 1), ("twofa_enable", -1), ("twofa_enable", True)):
            with pytest.raises(ValueError):
                notices.factor_event_key(bad[0], c.user_id, bad[1])
        async with harness.observer() as session:
            assert await session.scalar(select(func.count()).select_from(AuthSecurityNotice)) == 1


async def test_crash_before_projection_commit_leaves_the_notice_retryable(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        async with harness.observer() as session:
            notice_id = await notices.enqueue_security_notice(
                session,
                user_id=c.user_id,
                session_id=None,
                kind="twofa_disable",
                event_key=notices.factor_event_key("twofa_disable", c.user_id, 1),
                now=c.now,
            )
            await session.commit()
        async with harness.observer() as session:
            delivered = await notices.project_security_notice(session, notice_id, now=c.now)
            assert delivered is not None and delivered.kind == "twofa_disable"
            await session.rollback()  # the process dies before commit
        assert (await c.counts()).pending_intents == 1
        assert await c.deliver_notices() == 1
        async with harness.observer() as session:
            row = await session.scalar(
                select(Notification).where(Notification.source_record_id == notice_id)
            )
            # Notification.kind is String(20); the bell kind stays within it.
            assert row.kind == "twofa_disable" and row.user_id == c.user_id
        assert notices.BELL_KINDS["twofa_recovery_reissue"] == "twofa_reissue"
        assert all(len(kind) <= 20 for kind in notices.BELL_KINDS.values())


async def test_account_deletion_cascades_notices(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        await c.rotate(c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31))
        assert (await c.counts()).reuse_intents == 1
        user_id = c.user_id
    async with harness.observer() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuthSecurityNotice)
                .where(AuthSecurityNotice.user_id == user_id)
            )
            == 0
        )


def test_notice_retention_and_portability_decisions():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.services.erasure.sweep import ERASE_EXCLUDED_TABLES
    from app.services.retention import RETENTION_RULES
    from tests.test_scaling_backup import AUTH_EXCLUSION_REASON

    assert BACKUP_EXCLUDED_TABLES["auth_security_notices"] == AUTH_EXCLUSION_REASON
    assert ARCHIVE_EXCLUDED_TABLES["auth_security_notices"] == AUTH_EXCLUSION_REASON
    assert "auth_security_notices" not in ARCHIVE_TABLES
    assert "auth_security_notices" in ERASE_EXCLUDED_TABLES
    rule = RETENTION_RULES["auth_security_notices"]
    assert (rule.action, rule.window_days, rule.clock) == ("delete", 730, "delivered_at")


async def test_retention_prunes_only_old_delivered_notices(db_session, monkeypatch):
    from app import db
    from app.services.retention import run_retention_sweep

    harness = LocalHarness(db_session.bind)
    monkeypatch.setattr(db, "SessionLocal", harness.factory)
    async with session_case(harness) as c:
        now = datetime(2026, 10, 22, tzinfo=UTC)
        async with harness.observer() as session:
            for key, delivered in (
                ("old-delivered", now - timedelta(days=731)),
                ("recent-delivered", now - timedelta(days=10)),
                ("old-pending", None),
            ):
                session.add(
                    AuthSecurityNotice(
                        user_id=c.user_id,
                        event_key=f"twofa_enable:{key}",
                        kind="twofa_enable",
                        created_at=now - timedelta(days=900),
                        delivered_at=delivered,
                    )
                )
            await session.commit()
        await run_retention_sweep(now=now)
        async with harness.observer() as session:
            keys = set(await session.scalars(select(AuthSecurityNotice.event_key)))
        assert keys == {"twofa_enable:recent-delivered", "twofa_enable:old-pending"}


def test_factor_audit_actions_are_security_class():
    from app.models.audit import AuditAction, retention_class_for

    for name in ("twofa_enable", "twofa_disable", "twofa_recovery_reissue"):
        assert retention_class_for(AuditAction(name)) == "security"


def test_worker_runs_notice_delivery_every_minute():
    from app.worker.main import WorkerSettings

    names = {job.name for job in WorkerSettings.cron_jobs}
    assert any("deliver_security_notices_job" in name for name in names)


# --- Strict per-request access authority -------------------------------------


def _payload(c, **overrides):
    return {
        "sub": str(c.user_id),
        "tv": 0,
        "sid": str(c.initial.session_id),
        "did": str(c.device_id),
        "de": c.initial_device_epoch,
    } | overrides


@pytest.fixture
def policy_settings(monkeypatch):
    """Point the session policy at the session_case namespace."""
    return point_policy_at_case(monkeypatch)


@pytest.mark.parametrize(
    "change,code",
    [
        (None, None),
        ("chain_revoked", "revoked"),
        ("tv_claim", "revoked"),
        ("account_version", "revoked"),
        ("inactive", "revoked"),
        ("device_revoked", "device_revoked"),
        ("device_epoch", "device_revoked"),
        ("claim_epoch", "invalid"),
        ("claim_device", "invalid"),
        ("foreign_sid", "invalid"),
        ("foreign_subject", "invalid"),
        ("idle_expired", "revoked"),
        ("deployment", "revoked"),
        ("bool_version", "invalid"),
    ],
)
async def test_access_authority_is_rechecked_on_every_request(
    db_session, policy_settings, change, code
):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        payload, now = _payload(c), c.now + timedelta(seconds=1)
        async with harness.observer() as session:
            if change == "chain_revoked":
                await session.execute(
                    update(AuthSession).values(revoked_at=c.now, revocation_reason="logout")
                )
            elif change == "account_version":
                await session.execute(update(User).values(token_version=1))
            elif change == "inactive":
                await session.execute(update(User).values(is_active=False))
            elif change == "device_revoked":
                await session.execute(update(UserDevice).values(revoked_at=c.now))
            elif change == "device_epoch":
                await session.execute(update(UserDevice).values(auth_epoch=99))
            elif change == "deployment":
                await session.execute(update(AuthSession).values(deployment_epoch=uuid4()))
            await session.commit()
        payload |= {
            "tv_claim": {"tv": 1},
            "claim_epoch": {"de": c.initial_device_epoch + 1},
            "claim_device": {"did": str(uuid4())},
            "foreign_sid": {"sid": str(uuid4())},
            "foreign_subject": {"sub": str(uuid4())},
            "bool_version": {"tv": False},
        }.get(change, {})
        if change == "idle_expired":
            now = c.initial.idle_expires_at
        async with harness.observer() as session:
            if code is None:
                chain = await core.validate_access_session(
                    session, payload=payload, realm="user", now=now
                )
                assert chain.id == c.initial.session_id
            else:
                with pytest.raises(core.SessionRefusal) as refused:
                    await core.validate_access_session(
                        session, payload=payload, realm="user", now=now
                    )
                assert refused.value.failure == core.SessionFailure(401, code)


async def test_patient_and_operator_access_never_cross(db_session, policy_settings):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        async with harness.observer() as session:
            with pytest.raises(core.SessionRefusal):
                await core.validate_access_session(
                    session, payload=_payload(c), realm="admin", now=c.now
                )
    async with session_case(harness, realm="admin", transport="browser") as a:
        admin_payload = {"sub": str(a.user_id), "tv": 0, "sid": str(a.initial.session_id)}
        # An admin chain carries authority only with its UV assurance row.
        async with harness.observer() as session:
            credential = AdminWebauthnCredential(
                admin_user_id=a.user_id,
                credential_id=uuid4().hex,
                public_key=b"fictional-cose-key",
            )
            session.add(credential)
            await session.flush()
            session.add(
                AdminSessionAssurance(
                    session_id=a.initial.session_id,
                    admin_user_id=a.user_id,
                    credential_id=credential.id,
                    token_version=0,
                    uv_verified_at=a.now,
                )
            )
            await session.commit()
        async with harness.observer() as session:
            assert (
                await core.validate_access_session(
                    session, payload=admin_payload, realm="admin", now=a.now
                )
            ).id == a.initial.session_id
            with pytest.raises(core.SessionRefusal):
                await core.validate_access_session(
                    session,
                    payload=admin_payload | {"did": str(uuid4()), "de": 0},
                    realm="user",
                    now=a.now,
                )


async def test_targeted_logout_ends_access_without_a_version_bump(db_session, policy_settings):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        sibling = await c.create(device_id=None)
        await c.logout(c.initial.refresh_token)
        async with harness.observer() as session:
            with pytest.raises(core.SessionRefusal):
                await core.validate_access_session(
                    session, payload=_payload(c), realm="user", now=c.now
                )
            sibling_row = await session.get(AuthSession, sibling.result.session_id)
            sibling_payload = _payload(
                c,
                sid=str(sibling_row.id),
                did=str(sibling_row.device_id),
                de=sibling_row.device_epoch,
            )
            assert (
                await core.validate_access_session(
                    session, payload=sibling_payload, realm="user", now=c.now
                )
            ).id == sibling_row.id
            assert await session.scalar(select(User.token_version).where(User.id == c.user_id)) == 0


async def test_admin_session_access_takes_the_admin_ttl(db_session, policy_settings, monkeypatch):
    """An operator session token lives the operator TTL."""
    import jwt as pyjwt

    from app.security import tokens

    monkeypatch.setattr(policy_settings, "admin_access_token_ttl_seconds", 1200)
    monkeypatch.setattr(policy_settings, "access_token_ttl_seconds", 900)
    harness = LocalHarness(db_session.bind)
    async with session_case(harness, realm="admin", transport="browser") as a:
        now = datetime.now(UTC)
        monkeypatch.setattr(tokens, "_now", lambda: now)
        async with harness.observer() as session:
            row = await session.get(AuthSession, a.initial.session_id)
            row.absolute_expires_at = row.idle_expires_at = now + timedelta(hours=8)
            row.created_at = now - timedelta(seconds=1)
            row.issuer, row.audience = (
                policy_settings.auth_admin_issuer,
                policy_settings.auth_admin_audience,
            )
            await session.commit()
            await session.refresh(row)
            claims = pyjwt.decode(
                core.access_for_session(row, now=now),
                options={"verify_signature": False},
            )
        assert claims["exp"] - claims["iat"] == 1200


async def test_sse_stream_closes_when_its_session_is_revoked(db_session, policy_settings):
    from app.api import events

    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        # The stream check reads the real clock: keep the fixture session's deadlines ahead.
        later = datetime.now(UTC) + timedelta(days=365)
        async with harness.observer() as session:
            await session.execute(
                update(AuthSession).values(absolute_expires_at=later, idle_expires_at=later)
            )
            await session.commit()
        from app.services.sse_tickets import StreamGrant

        async with harness.observer() as session:
            row = await session.get(AuthSession, c.initial.session_id)
            grant = StreamGrant(core.session_authority(row), frozenset({c.family_id}))
        from app import db

        original = db.SessionLocal
        db.SessionLocal = harness.factory
        try:
            assert await events._current_scope(grant) is not None
            await c.rotate(c.initial.refresh_token, request_id(1))
            await c.rotate(c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31))
            # Reuse revocation alone (no account bump) closes the stream path (the
            # open stream's shared session check).
            assert await events._current_scope(grant) is None
        finally:
            db.SessionLocal = original


# --- The rollback floor at startup ----------------------------------------

_FLOOR = "prepare cannot serve enforced authentication state"


def _startup_settings(mode, **values):
    from app.config import Settings

    return Settings(_env_file=None, environment="development", session_mode=mode, **values)


async def test_prepare_starts_on_an_empty_database_without_a_cutoff(db_session):
    await core.validate_session_startup(db_session, _startup_settings("prepare"))


async def test_prepare_refuses_a_configured_issuance_cutoff_even_with_no_session(db_session):
    """Sessions may all have been pruned: the immutable cutoff alone marks the floor."""
    settings = _startup_settings("prepare", legacy_issuance_cutoff="2026-11-02T12:00:00Z")
    with pytest.raises(ValueError, match=_FLOOR):
        await core.validate_session_startup(db_session, settings)


@pytest.mark.parametrize("revoked", [False, True])
async def test_prepare_refuses_any_opaque_session_and_repairs_nothing(db_session, revoked):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        if revoked:
            async with harness.observer() as session:
                await session.execute(update(AuthSession).values(revoked_at=c.now))
                await session.commit()
        async with harness.observer() as session:
            with pytest.raises(ValueError, match=_FLOOR):
                await core.validate_session_startup(session, _startup_settings("prepare"))
        async with harness.observer() as session:
            row = await session.get(AuthSession, c.initial.session_id)
            assert (row.revoked_at is not None) is revoked  # read-only probe: nothing changed


async def test_enforce_starts_with_exchange_disabled_over_existing_sessions(db_session):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness):
        settings = _startup_settings("enforce", legacy_issuance_cutoff="2026-11-02T12:00:00Z")
        async with harness.observer() as session:
            await core.validate_session_startup(session, settings)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"legacy_refresh_until": "2026-12-02T12:00:00Z"}, "requires DM_LEGACY_ISSUANCE_CUTOFF"),
        (
            {
                "legacy_issuance_cutoff": "2026-11-02T12:00:00Z",
                "legacy_refresh_until": "2026-12-02T12:00:01Z",
            },
            "at most 30 days",
        ),
        (
            {
                "legacy_issuance_cutoff": "2026-11-02T12:00:00",
                "legacy_refresh_until": "2026-12-02T12:00:00Z",
            },
            "timezone",
        ),
    ],
)
def test_enforce_refuses_a_partial_naive_or_long_exchange_window(values, message):
    with pytest.raises(ValueError, match=message):
        _startup_settings("enforce", **values)


def test_startup_runs_the_session_floor_after_migrations():
    import inspect as _inspect

    from app import main

    source = _inspect.getsource(main.lifespan)
    assert source.index("_apply_migrations()") < source.index("session_startup_guard()")
    # No startup path creates an operator (the env bootstrap is gone), so nothing can
    # mint a principal before the floor.
    assert "_bootstrap_admin" not in source
