"""Dormant session service: real-store authority and deterministic lock/commit races."""

from dataclasses import replace
from datetime import UTC, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import InvalidRequestError, OperationalError

from app.models import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    Notification,
    RefreshCredential,
    User,
    UserDevice,
)
from app.services import sessions as core
from tests.pg_races import is_account_row_lock
from tests.session_cases import assure_operator_chain, request_id, session_case

pytestmark = pytest.mark.pg


async def assert_bounded_session_audit(session, audit, resource_id):
    from app.api.admin import admin_audit
    from app.audit.log import (
        AUDIT_FIXED_REASON,
        AUDIT_FORMAT_VERSION,
        MAX_AUDIT_EVIDENCE_IDS,
        audit_entry_fields,
    )
    from app.models.admin_user import AdminRole
    from app.models.audit import retention_class_for

    assert audit.reason == AUDIT_FIXED_REASON
    assert audit.format_version == AUDIT_FORMAT_VERSION
    assert audit.resource == str(resource_id)
    assert audit.evidence_ids == [str(resource_id)]
    assert len(audit.evidence_ids) <= MAX_AUDIT_EVIDENCE_IDS
    assert all(str(UUID(value)) == value for value in audit.evidence_ids)
    assert audit.family_id is None
    assert audit.retention_class == "security"
    assert retention_class_for(audit.action) == "security"
    projected = audit_entry_fields(audit)
    assert projected.reason == AUDIT_FIXED_REASON
    assert projected.resource == str(resource_id)
    reader = SimpleNamespace(admin=SimpleNamespace(role=AdminRole.admin))
    entries = await admin_audit(
        session=session, action=audit.action.value, limit=500, offset=0, current=reader
    )
    entry = next(item for item in entries if item.id == audit.id)
    assert entry.action == audit.action.value
    assert entry.reason == AUDIT_FIXED_REASON
    assert entry.resource == str(resource_id)
    assert entry.actor_label == (
        "Patient account" if audit.actor_type.value == "user" else "Operator"
    )


def same_secret(a, b):
    # Evaluate outside the assert: pytest would otherwise render its operands.
    __tracebackhide__ = True
    matches = a == b
    assert matches, "credential equality failed"


def secret_absent(secret, text):
    __tracebackhide__ = True
    absent = secret not in text
    assert absent, "credential appeared in test artifacts"


async def test_lost_reply_recovers_after_grace(pg_race):
    async with session_case(pg_race) as c:
        first = await c.rotate(
            c.initial.refresh_token, request_id(1), at=c.now + timedelta(seconds=1)
        )
        retry = await c.rotate(
            c.initial.refresh_token, request_id(1), at=c.now + timedelta(seconds=31)
        )
        assert first.failure is retry.failure is None
        same_secret(retry.result.refresh_token, first.result.refresh_token)
        assert retry.result.generation == first.result.generation == 1
        assert retry.result.idle_expires_at == first.result.idle_expires_at
        assert retry.result.created_at == c.initial.created_at
        assert (await c.device()).last_seen_at == (await c.read_session()).last_refreshed_at
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(Notification)
                    .where(Notification.user_id == c.user_id, Notification.kind == "session_reuse")
                )
                == 0
            )


async def test_request_hash_budget_and_acknowledged_supersession(pg_race):
    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        for n in range(2, 33):
            answer = await c.rotate(c.initial.refresh_token, request_id(n))
            same_secret(answer.result.refresh_token, first.result.refresh_token)
        for n in range(1, 33):
            answer = await c.rotate(
                c.initial.refresh_token, request_id(n), at=c.now + timedelta(seconds=31)
            )
            same_secret(answer.result.refresh_token, first.result.refresh_token)
        assert len((await c.credentials())[0].accepted_request_id_hashes) == 32
        limited = await c.rotate(c.initial.refresh_token, request_id(33))
        assert (limited.failure.status, limited.failure.code) == (429, "refresh_retry_limit")
        assert limited.failure.retry_after >= 1
        advanced = await c.rotate(first.result.refresh_token, request_id(40))
        old = await c.rotate(c.initial.refresh_token, request_id(2))
        assert old.result is None
        assert (old.failure.status, old.failure.code) == (409, "refresh_superseded")
        assert advanced.result.generation == 2
        assert (await c.read_session()).revoked_at is None
        assert (await c.credentials())[0].retry_envelope is None


async def test_published_successor_acknowledges_without_rotation(pg_race):
    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        answer = await c.rotate(
            first.result.refresh_token, request_id(1), at=c.now + timedelta(seconds=31)
        )
        same_secret(answer.result.refresh_token, first.result.refresh_token)
        assert answer.result == first.result
        assert len(await c.credentials()) == 2
        assert (await c.read_session()).last_refreshed_at == c.now


async def test_rotation_never_extends_login_age_or_stamps_clock_expiry(pg_race):
    async with session_case(pg_race) as c:
        raw = c.initial.refresh_token
        for day in (29, 58, 87):
            answer = await c.rotate(raw, request_id(day), at=c.now + timedelta(days=day))
            assert answer.failure is None
            assert answer.result.created_at == c.now
            assert answer.result.absolute_expires_at == c.now + timedelta(days=90)
            raw = answer.result.refresh_token
        before = await c.read_session()
        device_before = await c.device()
        expired = await c.rotate(raw, request_id(100), at=c.now + timedelta(days=90))
        assert expired.result is None and expired.failure.code == "refresh_expired"
        after = await c.read_session()
        assert after.current_generation == 3
        assert after.last_refreshed_at == before.last_refreshed_at
        assert after.idle_expires_at == before.idle_expires_at
        assert (await c.device()).last_seen_at == device_before.last_seen_at


@pytest.mark.parametrize("operation", ["create", "rotate"])
@pytest.mark.parametrize("zone", ["Europe/London", "Asia/Kathmandu"])
async def test_deadlines_use_elapsed_seconds_across_timezone_offsets(pg_race, operation, zone):
    async with session_case(pg_race) as c:
        # October's London offset changes during both configured lifetimes.
        at = c.now.astimezone(ZoneInfo(zone))
        if operation == "create":
            answer = await c.create(now=at)
        else:
            answer = await c.rotate(c.initial.refresh_token, request_id(1), at=at)
        assert answer.failure is None
        assert answer.result.created_at == c.now
        assert answer.result.absolute_expires_at == c.now + timedelta(days=90)
        assert answer.result.idle_expires_at == c.now + timedelta(days=30)


@pytest.mark.parametrize("kind", ["secret", "request", "unknown"])
async def test_invalid_input_never_mutates_known_chain(pg_race, kind):
    async with session_case(pg_race) as c:
        raw, operation = c.initial.refresh_token, request_id(1)
        if kind == "secret":
            raw += "="
        if kind == "request":
            operation += "="
        if kind == "unknown":
            raw = "dmr1.eu.user." + request_id(900)
        answer = await c.rotate(raw, operation)
        assert answer.failure == core.SessionFailure(401, "invalid")
        assert (await c.read_session()).current_generation == 0
        assert (await c.read_session()).revoked_at is None
        assert len(await c.credentials()) == 1


@pytest.mark.parametrize("offset,code", [(29.999, None), (30, "revoked")])
async def test_grace_boundary(pg_race, offset, code):
    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        answer = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=offset)
        )
        if code is None:
            same_secret(answer.result.refresh_token, first.result.refresh_token)
        else:
            assert answer.result is None
            assert answer.failure.code == code  # Durable reuse revocation is tested elsewhere.


@pytest.mark.parametrize(
    "realm,transport,absent",
    [
        ("user", "native", False),
        ("user", "native", True),
        ("user", "browser", False),
        ("admin", "browser", False),
    ],
)
async def test_create_captures_authority_and_caps_context(pg_race, realm, transport, absent):
    async with session_case(
        pg_race, realm=realm, transport=transport, absent_device=absent, context_seconds=3600
    ) as c:
        if realm == "admin":
            # The committed operator chain stands for a passkey sign-in; refresh needs it.
            await assure_operator_chain(pg_race, c)
        row = await c.read_session()
        assert row.realm == realm and row.transport == transport
        assert row.token_version == 0 and row.current_generation == 0
        assert row.created_at == c.now
        if realm == "user":
            device = await c.device()
            assert device.auth_epoch == row.device_epoch == 1
            assert device.legacy_refresh_allowed is False
            assert row.admin_user_id is row.admin_install_hash is None
            if absent:
                from app.models.audit import AuditAction, AuditLog

                async with pg_race.observer() as session:
                    audit = (
                        await session.scalars(
                            select(AuditLog).where(
                                AuditLog.actor_id == str(c.user_id),
                                AuditLog.action.in_((AuditAction.login, "login_unknown_device")),
                            )
                        )
                    ).one()
                    await assert_bounded_session_audit(session, audit, device.id)
                    assert audit.action.value == "login_unknown_device"
                    assert audit.actor_type.value == "user"
        else:
            assert row.user_id is row.device_id is row.device_epoch is None
            assert row.admin_install_hash == core.hash_browser_secret(c.browser.secret, realm)
        if transport == "browser":
            assert row.absolute_expires_at == c.now + timedelta(hours=1)
            async with pg_race.observer() as session:
                ctx = await session.get(BrowserAuthContext, c.browser.context_id)
                assert ctx.state == "active"
                assert ctx.expires_at.replace(tzinfo=UTC) == row.absolute_expires_at
            second = await c.create()
            assert (second.failure.status, second.failure.code) == (409, "signin_already_completed")
        answer = await c.rotate(c.initial.refresh_token, request_id(1))
        assert answer.failure is None
        if transport == "browser":
            async with pg_race.observer() as session:
                ctx = await session.get(BrowserAuthContext, c.browser.context_id)
                assert ctx.expires_at.replace(tzinfo=UTC) == row.absolute_expires_at


async def test_new_login_retires_old_chain_and_envelopes(pg_race):
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        # A legacy retry envelope must also be retired by a fresh login.
        await c.seed_legacy()
        second = await c.create(now=c.now + timedelta(seconds=10))
        assert second.failure is None
        distinct_chain = second.result.session_id != c.initial.session_id
        assert distinct_chain
        old = await c.read_session()
        assert old.revoked_at is not None and old.device_epoch == 1
        assert (await c.device()).auth_epoch == 2
        assert all(row.retry_envelope is None for row in await c.credentials())
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(LegacyRefreshExchange.retry_envelope).where(
                        LegacyRefreshExchange.session_id == old.id
                    )
                )
                is None
            )
        assert (
            await c.rotate(c.initial.refresh_token, request_id(1))
        ).failure.code == "device_revoked"


async def test_fixture_cleanup_is_repeatable(pg_race):
    for _ in range(2):
        async with session_case(pg_race) as c:
            owned_id = await c.seed_legacy()
        async with pg_race.observer() as session:
            cleaned = await session.get(LegacyRefreshExchange, owned_id) is None
            assert cleaned, "fixture-owned tombstone survived cleanup"


@pytest.mark.parametrize(
    "change", ["principal", "device", "realm", "transport", "context", "epoch", "context_expired"]
)
async def test_create_refusal_does_not_create_chain(pg_race, change):
    async with session_case(pg_race, transport="browser") as c:
        args = {}
        if change == "principal":
            args["principal_id"] = uuid4()
        if change == "device":
            args["device_id"] = uuid4()
        if change == "realm":
            args["realm"] = "other"
        if change == "transport":
            args["transport"] = "other"
        if change == "context":
            args["browser"] = replace(c.browser, secret=request_id(800))
        if change == "epoch":
            args["browser"] = replace(c.browser, epoch=99)
        if change == "context_expired":
            args["now"] = c.now + timedelta(days=91)
        # Reserve another valid completion, except for the authority being tested.
        async with pg_race.observer() as session:
            await session.execute(
                update(BrowserAuthContext)
                .where(BrowserAuthContext.id == c.browser.context_id)
                .values(state="reserved")
            )
            await session.commit()
        answer = await c.create(**args)
        assert answer.result is None
        if change in ("epoch", "context_expired"):
            assert (answer.failure.status, answer.failure.code) == (409, "auth_context_superseded")
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AuthSession)
                    .where(AuthSession.user_id == c.user_id)
                )
                == 1
            )
        assert (await c.device()).auth_epoch == 1


@pytest.mark.parametrize(
    "binding",
    [
        "issuer",
        "audience",
        "deployment_epoch",
        "region",
        "realm",
        "transport",
        "device",
        "tv",
        "inactive",
        "browser_secret",
        "browser_epoch",
        "browser_state",
    ],
)
async def test_rotation_refuses_foreign_authority_without_mutation(pg_race, binding):
    async with session_case(pg_race, transport="browser") as c:
        args = {}
        if binding in ("issuer", "audience", "region", "deployment_epoch"):
            args["policy"] = replace(
                c.policy, **{binding: uuid4() if binding == "deployment_epoch" else "foreign"}
            )
        if binding == "realm":
            args["realm"] = "admin"
        if binding == "transport":
            args["transport"] = "native"
            args["browser"] = None
        if binding == "browser_secret":
            args["browser"] = replace(c.browser, secret=request_id(801))
        if binding == "browser_epoch":
            args["browser"] = replace(c.browser, epoch=99)
        async with pg_race.observer() as session:
            if binding == "device":
                await session.execute(
                    update(UserDevice).where(UserDevice.id == c.device_id).values(auth_epoch=2)
                )
            if binding == "tv":
                await session.execute(
                    update(User).where(User.id == c.user_id).values(token_version=1)
                )
            if binding == "inactive":
                await session.execute(
                    update(User).where(User.id == c.user_id).values(is_active=False)
                )
            if binding == "browser_state":
                await session.execute(
                    update(BrowserAuthContext)
                    .where(BrowserAuthContext.id == c.browser.context_id)
                    .values(state="signed_out")
                )
            await session.commit()
        answer = await c.rotate(c.initial.refresh_token, request_id(1), **args)
        assert answer.result is None
        assert (await c.read_session()).current_generation == 0
        assert len(await c.credentials()) == 1


async def _assert_refusal_preserves_rows(c, *, at, code):
    __tracebackhide__ = True

    async def snapshot():
        rows = [await c.read_session(), await c.device(), *await c.credentials()]
        return [{k: v for k, v in vars(row).items() if k != "_sa_instance_state"} for row in rows]

    before = await snapshot()
    answer = await c.rotate(c.initial.refresh_token, request_id(1), at=at)
    assert answer.result is None
    assert answer.failure == core.SessionFailure(401, code)
    unchanged = before == await snapshot()
    assert unchanged, "refused refresh mutated stored rows"


async def test_revoked_device_alone_refuses_rotation_without_mutation(pg_race):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            await session.execute(
                update(UserDevice).where(UserDevice.id == c.device_id).values(revoked_at=c.now)
            )
            await session.commit()
        # Epoch still matches: the revocation timestamp is the only invalid authority.
        assert (await c.device()).auth_epoch == (await c.read_session()).device_epoch
        await _assert_refusal_preserves_rows(
            c, at=c.now + timedelta(seconds=1), code="device_revoked"
        )


async def test_revoked_session_alone_refuses_rotation_without_mutation(pg_race):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            await session.execute(
                update(AuthSession)
                .where(AuthSession.id == c.initial.session_id)
                .values(revoked_at=c.now)
            )
            await session.commit()
        assert (await c.device()).revoked_at is None
        await _assert_refusal_preserves_rows(c, at=c.now + timedelta(seconds=1), code="revoked")


async def test_idle_expiry_alone_refuses_rotation_without_mutation(pg_race):
    async with session_case(pg_race) as c:
        assert c.initial.idle_expires_at < c.initial.absolute_expires_at
        await _assert_refusal_preserves_rows(
            c, at=c.initial.idle_expires_at, code="refresh_expired"
        )


@pytest.mark.parametrize("part", ["framing", "salt", "nonce", "ciphertext", "aad"])
async def test_corrupt_retry_is_fixed_error_without_mutation(pg_race, part, caplog):
    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        row = (await c.credentials())[0]
        envelope = row.retry_envelope
        if part == "framing":
            envelope = b"bad"
        elif part != "aad":
            pos = {"salt": 1, "nonce": 17, "ciphertext": 29}[part]
            envelope = envelope[:pos] + bytes([envelope[pos] ^ 1]) + envelope[pos + 1 :]
        async with pg_race.observer() as session:
            values = {"retry_envelope": envelope}
            if part == "aad":
                values["request_id_hash"] = "b" * 64
            await session.execute(
                update(RefreshCredential).where(RefreshCredential.id == row.id).values(**values)
            )
            await session.commit()
        answer = await c.rotate(c.initial.refresh_token, request_id(2))
        # The public retryable boundary, never an internal 500.
        assert answer.failure == core.SessionFailure(503, "session_retry_unavailable", 5)
        assert len((await c.credentials())[0].accepted_request_id_hashes) == 1
        assert (await c.read_session()).current_generation == 1
        assert (await c.read_session()).idle_expires_at == first.result.idle_expires_at
        secret_absent(c.initial.refresh_token, caplog.text)
        secret_absent(first.result.refresh_token, caplog.text)


@pytest.mark.parametrize("operation", ["create", "rotate"])
@pytest.mark.parametrize("stage", ["execute", "flush", "commit"])
async def test_database_failure_rolls_back_before_return(pg_race, operation, stage, monkeypatch):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:

            async def fail(*args, **kwargs):
                raise OperationalError("fixture", {}, Exception("unavailable"))

            with monkeypatch.context() as patch:
                patch.setattr(session, stage, fail)
                if operation == "create":
                    answer = await core.create_session(session, **c.create_args())
                else:
                    answer = await core.rotate(
                        session, **c.rotate_args(c.initial.refresh_token, request_id(1))
                    )
            assert answer.result is None
            assert answer.failure == core.SessionFailure(503, "session_unavailable", 5)
        assert (await c.read_session()).current_generation == 0
        assert (await c.read_session()).revoked_at is None
        assert (await c.device()).auth_epoch == 1
        assert len(await c.credentials()) == 1


@pytest.mark.parametrize(
    "operation,stage",
    [("create", "credential"), ("create", "result"), ("rotate", "seal"), ("rotate", "result")],
)
async def test_escaping_exception_cannot_be_committed(pg_race, operation, stage, monkeypatch):
    async with session_case(pg_race) as c:
        legacy_id = await c.seed_legacy()
        before, device_before = await c.read_session(), await c.device()
        defect = RuntimeError("injected programming defect after mutation")

        def fail(*args, **kwargs):
            raise defect

        async with pg_race.observer() as session:
            with monkeypatch.context() as patch:
                patch.setattr(
                    core,
                    {"credential": "hash_refresh", "seal": "_seal_retry", "result": "_result"}[
                        stage
                    ],
                    fail,
                )
                with pytest.raises(RuntimeError) as failure:
                    if operation == "create":
                        await core.create_session(session, **c.create_args())
                    else:
                        await core.rotate(
                            session,
                            **c.rotate_args(
                                c.initial.refresh_token,
                                request_id(1),
                                at=c.now + timedelta(seconds=1),
                            ),
                        )
            assert failure.value is defect
            assert session.in_transaction() and not session.in_nested_transaction()
            # A caller may catch a programmer error and still commit. Only its
            # subsequent write may survive, never the failed operation's writes.
            await session.execute(
                update(User).where(User.id == c.user_id).values(display_name="Caller after failure")
            )
            await session.commit()
        after, device_after = await c.read_session(), await c.device()
        assert after.current_generation == 0
        assert after.revoked_at is None
        assert after.last_refreshed_at == before.last_refreshed_at
        assert after.idle_expires_at == before.idle_expires_at
        assert device_after.auth_epoch == device_before.auth_epoch
        assert device_after.last_seen_at == device_before.last_seen_at
        credentials = await c.credentials()
        assert len(credentials) == 1
        predecessor = credentials[0]
        assert predecessor.consumed_at is None
        assert predecessor.successor_id is None
        assert predecessor.request_id_hash is None
        assert predecessor.accepted_request_id_hashes == []
        assert predecessor.grace_until is None
        assert predecessor.retry_envelope is None
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AuthSession)
                    .where(AuthSession.user_id == c.user_id)
                )
                == 1
            )
            assert (
                await session.scalar(select(User.display_name).where(User.id == c.user_id))
                == "Caller after failure"
            )
            legacy = await session.get(LegacyRefreshExchange, legacy_id)
            assert legacy.retry_envelope == b"fixture-ciphertext"


async def test_dirty_session_and_programming_error_are_not_database_refusals(pg_race, monkeypatch):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            user = await session.get(User, c.user_id)
            user.display_name = "Pending caller mutation"
            with pytest.raises(ValueError, match="clean session"):
                await core.rotate(session, **c.rotate_args(c.initial.refresh_token, request_id(1)))
            assert user in session.dirty
            await session.rollback()

            for error_type in (RuntimeError, InvalidRequestError):

                async def fail(*args, error_type=error_type, **kwargs):
                    raise error_type("programming defect")

                monkeypatch.setattr(session, "execute", fail)
                with pytest.raises(error_type, match="programming defect"):
                    await core.rotate(
                        session, **c.rotate_args(c.initial.refresh_token, request_id(1))
                    )
                # The failed savepoint leaves its outer transaction to the caller.
                await session.rollback()


@pytest.mark.parametrize("work", ["flushed", "core"])
async def test_uncommitted_caller_writes_are_never_committed_or_rolled_back(pg_race, work):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            if work == "flushed":
                user = await session.get(User, c.user_id)
                user.display_name = "Uncommitted caller mutation"
                await session.flush()
            else:
                await session.execute(
                    update(User)
                    .where(User.id == c.user_id)
                    .values(display_name="Uncommitted caller mutation")
                )
            with pytest.raises(ValueError, match="clean session"):
                await core.rotate(session, **c.rotate_args(c.initial.refresh_token, request_id(1)))
            assert (
                await session.scalar(select(User.display_name).where(User.id == c.user_id))
                == "Uncommitted caller mutation"
            )
            await session.rollback()
        async with pg_race.observer() as session:
            assert (
                await session.scalar(select(User.display_name).where(User.id == c.user_id))
                == "Test"
            )


@pytest.mark.parametrize("operation", ["create", "rotate"])
async def test_database_failure_during_refusal_rollback_is_fixed(pg_race, operation, monkeypatch):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            real_rollback = session.rollback
            attempts = 0

            async def fail_once():
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise OperationalError("fixture", {}, Exception("unavailable"))
                await real_rollback()

            with monkeypatch.context() as patch:
                patch.setattr(session, "rollback", fail_once)
                if operation == "create":
                    answer = await core.create_session(
                        session, **c.create_args(principal_id=uuid4())
                    )
                else:
                    answer = await core.rotate(
                        session,
                        **c.rotate_args(
                            c.initial.refresh_token,
                            request_id(1),
                            policy=replace(c.policy, issuer="foreign"),
                        ),
                    )
            assert answer.result is None
            assert answer.failure == core.SessionFailure(503, "session_unavailable", 5)
        assert (await c.read_session()).current_generation == 0
        assert (await c.device()).auth_epoch == 1


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["a", "b"])
@pytest.mark.parametrize("same_id", [False, True])
async def test_two_tabs_block_on_account_and_recover_new_envelope(
    pg_race, monkeypatch, first, same_id
):
    async with session_case(pg_race) as c:
        second = "b" if first == "a" else "a"
        held, waiting = (pg_race.checkpoint(name) for name in ("rotation-held", "rotation-waiting"))
        held.start.set()
        waiting.start.set()
        from contextvars import ContextVar

        tab_label = ContextVar("rotation_tab")
        pids, outcomes, derivations, locks_held = {}, {}, [], {}
        original_key = core._retry_key

        def derive(*args):
            assert not locks_held[tab_label.get()], "HKDF ran with authority locks held"
            derivations.append(1)
            return original_key(*args)

        monkeypatch.setattr(core, "_retry_key", derive)

        async def run_tab(label):
            async with pg_race.participant(label) as participant:
                tab_label.set(label)
                locks_held[label] = False
                pids[label] = participant.pid
                session = participant.session
                # Discard the harness's read-only PID transaction. The explicit
                # checkout keeps this participant on the same PostgreSQL backend.
                await session.rollback()
                real_commit = session.commit
                real_execute = session.execute
                real_rollback = session.rollback

                async def rollback():
                    await real_rollback()
                    locks_held[label] = False

                async def commit():
                    if label == first:
                        await held.pause()
                    await real_commit()
                    locks_held[label] = False

                async def execute(statement, *args, **kwargs):
                    # Pause the waiter AFTER its immutable envelope pre-read, before
                    # its account lock: it must discover a different salt under lock.
                    compiled = str(statement.compile(dialect=pg_race.engine.dialect))
                    if (
                        label == second
                        and "FROM users" in compiled
                        and "FOR NO KEY UPDATE" in compiled
                    ):
                        await waiting.pause()
                    result = await real_execute(statement, *args, **kwargs)
                    if "FOR NO KEY UPDATE" in compiled:
                        locks_held[label] = True
                    return result

                monkeypatch.setattr(session, "commit", commit)
                monkeypatch.setattr(session, "execute", execute)
                monkeypatch.setattr(session, "rollback", rollback)
                op = request_id(1 if same_id or label == "a" else 2)
                outcomes[label] = await core.rotate(
                    session,
                    **c.rotate_args(c.initial.refresh_token, op, at=c.now + timedelta(seconds=1)),
                )

        async def waiter():
            await held.arrived.wait()
            await run_tab(second)

        async def coordinate():
            await waiting.arrived.wait()
            waiting.release.set()
            await pg_race.assert_blocked(pids[second], pids[first])
            async with pg_race.observer() as session:
                observer_pid = await session.scalar(text("SELECT pg_backend_pid()"))
                query, wait_type = (
                    await session.execute(
                        text(
                            "SELECT query, wait_event_type FROM pg_stat_activity WHERE pid = :pid"
                        ),
                        {"pid": pids[second]},
                    )
                ).one()
                assert observer_pid not in pids.values() and len(set(pids.values())) == 2
                assert is_account_row_lock(query) and wait_type == "Lock"
                # Both KDFs are precomputed; no HKDF was done while holding locks.
                assert len(derivations) == 2
                assert (
                    await session.scalar(
                        select(AuthSession.current_generation).where(
                            AuthSession.id == c.initial.session_id
                        )
                    )
                    == 0
                )
            held.release.set()

        activity_updates = []

        def capture(_conn, _cursor, statement, _params, _ctx, _many):
            if statement.startswith("UPDATE user_devices") and "last_seen_at" in statement:
                activity_updates.append(1)

        event.listen(pg_race.engine.sync_engine, "before_cursor_execute", capture)
        try:
            await pg_race.run(lambda: run_tab(first), waiter, coordinate)
        finally:
            event.remove(pg_race.engine.sync_engine, "before_cursor_execute", capture)
        assert all(outcome.failure is None for outcome in outcomes.values())
        assert outcomes[first].result == outcomes[second].result
        assert len(await c.credentials()) == 2 and len(activity_updates) == 1
        assert len(derivations) == 3  # Waiter's clean restart derived the winning salt.
        hashes = (await c.credentials())[0].accepted_request_id_hashes
        assert len(hashes) == (1 if same_id else 2)
        expected_first = core.hash_request_id(request_id(1 if same_id or first == "a" else 2))
        first_hash_matches = (await c.credentials())[0].request_id_hash == expected_first
        assert first_hash_matches


# Deterministic cases are also run on SQLite as host feedback, never lock evidence.
SEQUENTIAL_CASES = [
    test_lost_reply_recovers_after_grace,
    test_request_hash_budget_and_acknowledged_supersession,
    test_published_successor_acknowledges_without_rotation,
    test_new_login_retires_old_chain_and_envelopes,
    test_rotation_never_extends_login_age_or_stamps_clock_expiry,
    test_fixture_cleanup_is_repeatable,
    test_revoked_device_alone_refuses_rotation_without_mutation,
    test_revoked_session_alone_refuses_rotation_without_mutation,
    test_idle_expiry_alone_refuses_rotation_without_mutation,
]


async def test_reuse_error_is_durable_before_http_refusal(pg_race):
    from unittest.mock import patch

    from fastapi import HTTPException

    from app.db import get_session
    from app.deps import session_refused

    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        await c.seed_legacy()
        with patch("app.db.SessionLocal", c.harness.observer):
            dependency = get_session()
            session = await anext(dependency)
            answer = await core.rotate(
                session,
                **c.rotate_args(
                    c.initial.refresh_token, request_id(2), at=c.now + timedelta(days=3650)
                ),
            )
            assert answer.result is None
            assert answer.failure == core.SessionFailure(401, "revoked")
            with pytest.raises(HTTPException):
                await dependency.athrow(session_refused(answer.failure.code, "session revoked"))
        chain = await c.read_session()
        assert chain.revoked_at is not None and chain.revocation_reason == "refresh_reuse"
        assert chain.reuse_alerted_at is not None
        assert (await c.counts()).reuse_audits == (await c.counts()).reuse_notices == 1
        assert all(row.retry_envelope is None for row in await c.credentials())
        async with pg_race.observer() as session:
            assert (
                await session.scalar(
                    select(LegacyRefreshExchange.retry_envelope).where(
                        LegacyRefreshExchange.id == c.legacy_ids[0]
                    )
                )
                is None
            )
        refused = await c.rotate(first.result.refresh_token, request_id(3))
        assert refused.failure.code == "revoked"
        # The same dependency rollback after a post-commit mail/realtime error.
        for _label in ("mail", "realtime"):
            with patch("app.db.SessionLocal", c.harness.observer):
                dependency = get_session()
                await anext(dependency)
                with pytest.raises(OSError, match="fictional delivery failure"):
                    await dependency.athrow(OSError("fictional delivery failure"))
        assert (await c.counts()).reuse_notices == 1


@pytest.mark.parametrize("failure", ["target", "insert", "commit"])
async def test_reuse_notice_failure_preserves_committed_revocation(pg_race, monkeypatch, failure):
    from app.models import FamilyMember

    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        await c.seed_legacy()
        if failure == "target":
            async with pg_race.observer() as session:
                await session.execute(
                    update(FamilyMember).where(FamilyMember.id == c.member_id).values(user_id=None)
                )
                await session.commit()
        async with pg_race.observer() as session:
            real_flush, real_commit = session.flush, session.commit
            notice_attempted = False

            async def flush(*args, **kwargs):
                nonlocal notice_attempted
                if any(isinstance(row, Notification) for row in session.new):
                    notice_attempted = True
                    if failure == "insert":
                        raise OperationalError("fixture notice insert", {}, Exception())
                return await real_flush(*args, **kwargs)

            async def commit():
                if failure == "commit" and notice_attempted:
                    raise OperationalError("fixture notice commit", {}, Exception())
                await real_commit()

            monkeypatch.setattr(session, "flush", flush)
            monkeypatch.setattr(session, "commit", commit)
            answer = await core.rotate(
                session,
                **c.rotate_args(
                    c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
                ),
            )
        assert answer.failure == core.SessionFailure(401, "revoked")
        assert (await c.read_session()).revocation_reason == "refresh_reuse"
        assert (await c.read_session()).revoked_at is not None
        # The marker is set with the durable intent, which committed with the
        # revocation; only its bell delivery failed and stays pending for the cron.
        assert (await c.read_session()).reuse_alerted_at is not None
        assert (await c.counts()).reuse_audits == 1
        assert (await c.counts()).reuse_notices == 0
        assert (await c.counts()).reuse_intents == (await c.counts()).pending_intents == 1
        assert all(row.retry_envelope is None for row in await c.credentials())
        async with pg_race.observer() as session:
            assert (
                await session.get(LegacyRefreshExchange, c.legacy_ids[0])
            ).retry_envelope is None
        if failure == "target":
            async with pg_race.observer() as session:
                await session.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == c.member_id)
                    .values(user_id=c.user_id)
                )
                await session.commit()
        retry = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
        )
        assert retry.failure.code == "revoked"
        assert (await c.rotate(first.result.refresh_token, request_id(3))).failure.code == "revoked"
        assert (await c.counts()).reuse_audits == 1
        assert (await c.counts()).reuse_notices == 0
        # A later projector run (a restarted worker) delivers the surviving intent once.
        assert await c.deliver_notices() == 1
        assert await c.deliver_notices() == 0
        counts = await c.counts()
        assert (counts.reuse_notices, counts.reuse_intents, counts.pending_intents) == (1, 1, 0)


@pytest.mark.pg_race
async def test_cli_family_erasure_cannot_deadlock_reuse_revocation(pg_race):
    from app.models import ErasureRequest, ErasureSideEffect, Family, Membership
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure.cut import cut_family
    from app.services.erasure.preparation import prepare_erasure

    async with session_case(pg_race) as c:
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        notice = pg_race.checkpoint("reuse-before-notice")
        family = pg_race.checkpoint("erase-family-held")
        notice.start.set()
        family.start.set()
        pids, answers = {}, {}

        async def reuse():
            async with pg_race.participant("reuse") as participant:
                pids["reuse"] = participant.pid
                await participant.session.rollback()

                async def write_notice(session, chain, now):
                    await notice.pause()
                    await c.notice(session, chain, now)

                answers["reuse"] = await core.rotate(
                    participant.session,
                    **c.rotate_args(
                        c.initial.refresh_token,
                        request_id(2),
                        at=c.now + timedelta(seconds=31),
                        write_reuse_notice=write_notice,
                    ),
                )

        async def erase():
            await notice.arrived.wait()
            async with pg_race.participant("erase") as participant:
                pids["erase"] = participant.pid
                session = participant.session
                # The exact CLI prefix, followed by its real cut/reprovision core.
                async with prepare_erasure(session, family_ids=[c.family_id]):
                    await acquire_family_crypto_lock(session, c.family_id, blocking=True)
                    await session.execute(
                        select(Family).where(Family.id == c.family_id).with_for_update()
                    )
                    await family.pause()
                    answers["erase"] = await cut_family(
                        session,
                        c.family_id,
                        requested_by=None,
                        via="operator",
                        actor_id=str(c.user_id),
                    )
                    await session.commit()

        async def observe():
            await family.arrived.wait()
            notice.release.set()
            await pg_race.assert_blocked(pids["reuse"], pids["erase"])
            async with pg_race.observer() as session:
                observer_pid = await session.scalar(text("SELECT pg_backend_pid()"))
                assert observer_pid not in pids.values() and len(set(pids.values())) == 2
                answers["committed_before_notice"] = (
                    await session.get(AuthSession, c.initial.session_id)
                ).revoked_at is not None
            # On the old code this closes family → user → family and deadlocks.
            family.release.set()

        try:
            await pg_race.run(reuse, erase, observe)
            assert answers["committed_before_notice"]
            assert answers["reuse"].failure == core.SessionFailure(401, "revoked")
            assert answers["erase"].reprovisioned
            assert (await c.read_session()).revocation_reason == "refresh_reuse"
            assert (await c.counts()).reuse_audits == 1
            assert (
                await c.rotate(first.result.refresh_token, request_id(3))
            ).failure.code == "revoked"
        finally:
            from sqlalchemy import delete

            async with pg_race.observer() as session:
                replacement_families = select(Membership.family_id).where(
                    Membership.user_id == c.user_id, Membership.family_id != c.family_id
                )
                await session.execute(delete(Family).where(Family.id.in_(replacement_families)))
                await session.execute(
                    delete(ErasureSideEffect).where(
                        ErasureSideEffect.request_id.in_(
                            select(ErasureRequest.id).where(
                                ErasureRequest.target_family_id == c.family_id
                            )
                        )
                    )
                )
                await session.execute(
                    delete(ErasureRequest).where(ErasureRequest.target_family_id == c.family_id)
                )
                await session.commit()


async def test_logout_does_not_need_valid_access_or_rotation(pg_race):
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        await c.logout(c.initial.refresh_token, at=c.now + timedelta(days=3650))
        assert (await c.read_session()).revoked_at is not None
        device = await c.device()
        assert device.auth_epoch == c.initial_device_epoch + 1
        assert device.legacy_refresh_allowed is False
        assert (await c.counts()).credentials == 2
        await c.logout(c.initial.refresh_token)
        assert (await c.device()).auth_epoch == device.auth_epoch


@pytest.mark.parametrize("binding", ["random", "region", "realm", "transport", "browser"])
async def test_logout_foreign_or_unknown_binding_is_silent(pg_race, binding):
    async with session_case(pg_race, transport="browser") as c:
        raw, original = c.initial.refresh_token, c.browser
        if binding == "random":
            raw = "dmr1.eu.user." + request_id(900)
        elif binding == "region":
            raw = raw.replace(".eu.", ".us.")
        elif binding == "realm":
            raw = raw.replace(".user.", ".admin.")
        elif binding == "transport":
            c.transport, c.browser = "native", None
        elif binding == "browser":
            c.browser = replace(c.browser, secret=request_id(901))
        await c.logout(raw)
        c.browser = original
        assert (await c.read_session()).revoked_at is None
        assert (await c.device()).auth_epoch == c.initial_device_epoch


async def test_chain_revoke_scopes_principal_and_preserves_sibling(pg_race):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as session:
            await core.revoke_chain(
                session,
                session_id=c.initial.session_id,
                realm="user",
                principal_id=uuid4(),
                reason="logout",
                now=c.now,
            )
        assert (await c.read_session()).revoked_at is None
        sibling = await c.create(device_id=None)
        async with pg_race.observer() as session:
            await core.revoke_chain(
                session,
                session_id=c.initial.session_id,
                realm="user",
                principal_id=c.user_id,
                reason="logout",
                now=c.now,
            )
        assert (await c.read_session()).revoked_at is not None
        alive = await c.rotate(sibling.result.refresh_token, request_id(3))
        assert alive.failure is None
        assert (await c.device()).auth_epoch == c.initial_device_epoch


async def test_stale_account_device_and_no_autoflush_on_bulk_revoke(pg_race):
    async with session_case(pg_race) as c:
        async with pg_race.observer() as stale:
            user = await stale.get(User, c.user_id)
            device = await stale.get(UserDevice, c.device_id)
            await c.advance_account_version()
            await c.advance_device_epoch()
            user.token_version = 0
            device.auth_epoch, device.legacy_refresh_allowed = 0, True
            await core.revoke_all(stale, user_id=c.user_id, reason="sign_out_all", now=c.now)
            await stale.commit()
        async with pg_race.observer() as session:
            assert (await session.get(User, c.user_id)).token_version == 2
        assert (await c.device()).auth_epoch == c.initial_device_epoch + 2
        assert (await c.device()).legacy_refresh_allowed is False


JOB_C_SEQUENTIAL_CASES = [
    test_reuse_error_is_durable_before_http_refusal,
    test_logout_does_not_need_valid_access_or_rotation,
    test_chain_revoke_scopes_principal_and_preserves_sibling,
    test_stale_account_device_and_no_autoflush_on_bulk_revoke,
]


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["rotate", "revoke"])
@pytest.mark.parametrize("action", ["device", "all", "reuse"])
async def test_revocation_and_rotation_block_on_account(pg_race, monkeypatch, first, action):
    async with session_case(pg_race) as c:
        raw = c.initial.refresh_token
        if action == "reuse":
            raw = (await c.rotate(raw, request_id(1))).result.refresh_token
        held, waiting = (pg_race.checkpoint(n) for n in ("revoke-held", "revoke-waiting"))
        held.start.set()
        waiting.start.set()
        pids, outcomes = {}, {}
        second = "revoke" if first == "rotate" else "rotate"

        async def operation(label):
            __tracebackhide__ = True
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                commit, execute = session.commit, session.execute

                async def gated_commit():
                    await session.flush()
                    if label == first:
                        await held.pause()
                    await commit()

                async def gated_execute(statement, *args, **kwargs):
                    sql = str(statement.compile(dialect=pg_race.engine.dialect))
                    if label == second and "FROM users" in sql and "FOR NO KEY UPDATE" in sql:
                        await waiting.pause()
                    return await execute(statement, *args, **kwargs)

                monkeypatch.setattr(session, "commit", gated_commit)
                monkeypatch.setattr(session, "execute", gated_execute)
                if label == "rotate":
                    outcomes[label] = await core.rotate(
                        session, **c.rotate_args(raw, request_id(3))
                    )
                elif action == "reuse":
                    outcomes[label] = await core.rotate(
                        session,
                        **c.rotate_args(
                            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
                        ),
                    )
                else:
                    if action == "device":
                        await core.revoke_device_chains(
                            session,
                            user_id=c.user_id,
                            device_id=c.device_id,
                            now=c.now,
                            reason="device_revoke",
                        )
                    else:
                        await core.revoke_all(
                            session, user_id=c.user_id, now=c.now, reason="sign_out_all"
                        )
                    await session.commit()

        async def waiter():
            await held.arrived.wait()
            await operation(second)

        async def observe():
            await waiting.arrived.wait()
            waiting.release.set()
            await pg_race.assert_blocked(pids[second], pids[first])
            async with pg_race.observer() as session:
                observer = await session.scalar(text("SELECT pg_backend_pid()"))
                query, wait = (
                    await session.execute(
                        text("SELECT query, wait_event_type FROM pg_stat_activity WHERE pid=:pid"),
                        {"pid": pids[second]},
                    )
                ).one()
                assert observer not in pids.values() and len(set(pids.values())) == 2
                assert is_account_row_lock(query) and wait == "Lock"
                assert (await session.get(AuthSession, c.initial.session_id)).revoked_at is None
            held.release.set()

        await pg_race.run(lambda: operation(first), waiter, observe)
        assert (await c.read_session()).revoked_at is not None
        if first == "rotate":
            assert outcomes["rotate"].failure is None
        else:
            assert outcomes["rotate"].failure.code in ("revoked", "device_revoked")
        if action == "reuse":
            assert (await c.counts()).reuse_audits == (await c.counts()).reuse_notices == 1


@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["a", "b"])
async def test_parallel_reuses_commit_one_notice(pg_race, monkeypatch, first):
    # Both callers replay the same consumed credential, outside grace.
    async with session_case(pg_race) as c:
        await c.rotate(c.initial.refresh_token, request_id(1))
        held = pg_race.checkpoint("parallel-reuse-held")
        held.start.set()
        pids, answers = {}, {}
        second = "b" if first == "a" else "a"

        async def replay(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                session = participant.session
                await session.rollback()
                original = session.commit

                async def commit():
                    await session.flush()
                    if label == first:
                        await held.pause()
                    await original()

                monkeypatch.setattr(session, "commit", commit)
                answers[label] = await core.rotate(
                    session,
                    **c.rotate_args(
                        c.initial.refresh_token,
                        request_id(2 if label == "a" else 3),
                        at=c.now + timedelta(seconds=31),
                    ),
                )

        async def waiter():
            await held.arrived.wait()
            await replay(second)

        async def observer():
            await held.arrived.wait()
            # Yield until the second participant checked out its distinct connection.
            import asyncio

            while second not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids[second], pids[first])
            async with pg_race.observer() as session:
                pid = await session.scalar(text("SELECT pg_backend_pid()"))
                query = await session.scalar(
                    text("SELECT query FROM pg_stat_activity WHERE pid=:pid"), {"pid": pids[second]}
                )
                assert pid not in pids.values() and len(set(pids.values())) == 2
                assert is_account_row_lock(query)
            held.release.set()

        await pg_race.run(lambda: replay(first), waiter, observer)
        assert all(answer.failure.code == "revoked" for answer in answers.values())
        assert (await c.counts()).reuse_notices == (await c.counts()).reuse_audits == 1


async def test_reuse_leaves_sibling_device_chain_usable(pg_race):
    async with session_case(pg_race) as c:
        sibling = await c.create(device_id=None)
        await c.rotate(c.initial.refresh_token, request_id(1))
        replay = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
        )
        assert replay.failure.code == "revoked"
        alive = await c.rotate(sibling.result.refresh_token, request_id(3))
        assert alive.failure is None
        assert (await c.counts()).reuse_notices == 1


async def test_admin_reuse_uses_its_transactional_operator_sink(pg_race):
    from app.models import AuditLog
    from app.models.audit import AuditAction

    async with session_case(pg_race, realm="admin", transport="browser") as c:
        await assure_operator_chain(pg_race, c)
        await c.rotate(c.initial.refresh_token, request_id(1))
        answer = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
        )
        assert answer.failure.code == "revoked"
        assert (await c.counts()).reuse_audits == 1
        assert (await c.counts()).reuse_notices == 0
        async with pg_race.observer() as session:
            notices = (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.actor_id == str(c.user_id),
                        AuditLog.action == AuditAction.admin_login,
                        AuditLog.reason == "fixture_reuse_notice",
                    )
                )
            ).all()
            assert len(notices) == 1
            audit = (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.actor_id == str(c.user_id),
                        AuditLog.action == AuditAction.session_reuse,
                    )
                )
            ).one()
            await assert_bounded_session_audit(session, audit, c.initial.session_id)
            assert audit.actor_type.value == "admin"


@pytest.mark.parametrize("realm,transport", [("user", "native"), ("admin", "browser")])
async def test_reuse_audit_is_bounded_and_readers_keep_detecting(pg_race, realm, transport):
    from app.models.audit import AuditAction, AuditLog

    async with session_case(pg_race, realm=realm, transport=transport) as c:
        if realm == "admin":
            await assure_operator_chain(pg_race, c)
        await c.rotate(c.initial.refresh_token, request_id(1))
        answer = await c.rotate(
            c.initial.refresh_token, request_id(2), at=c.now + timedelta(seconds=31)
        )
        assert answer.failure == core.SessionFailure(401, "revoked")
        chain = await c.read_session()
        assert chain.revoked_at is not None and chain.revocation_reason == "refresh_reuse"
        assert chain.reuse_alerted_at is not None
        assert all(row.retry_envelope is None for row in await c.credentials())
        # This reader selects the event by action; notice delivery reads chain state.
        counts = await c.counts()
        assert counts.reuse_audits == 1
        assert counts.reuse_notices == (1 if realm == "user" else 0)
        async with pg_race.observer() as session:
            audit = (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.actor_id == str(c.user_id),
                        AuditLog.action == AuditAction.session_reuse,
                    )
                )
            ).one()
            await assert_bounded_session_audit(session, audit, c.initial.session_id)
            assert audit.actor_type.value == realm
            if realm == "user":
                from app.models import AuthSecurityNotice

                notice = (
                    await session.scalars(
                        select(Notification).where(
                            Notification.user_id == c.user_id,
                            Notification.kind == "session_reuse",
                        )
                    )
                ).one()
                intent = (
                    await session.scalars(
                        select(AuthSecurityNotice).where(AuthSecurityNotice.user_id == c.user_id)
                    )
                ).one()
                # The bell row references the durable account notice for this chain.
                assert notice.source_record_id == intent.id
                assert intent.session_id == c.initial.session_id
                assert intent.event_key == f"refresh_reuse:{c.initial.session_id}"
                assert intent.delivered_at is not None


JOB_C_SEQUENTIAL_CASES += [
    test_reuse_leaves_sibling_device_chain_usable,
    test_admin_reuse_uses_its_transactional_operator_sink,
]
