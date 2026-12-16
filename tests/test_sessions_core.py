"""Host crypto/sequential feedback. PostgreSQL remains the lock authority."""

import base64
import hashlib
import json
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services import sessions as core
from tests import test_session_retention_pg as retention
from tests import test_sessions_pg as cases
from tests.session_cases import request_id, session_case


class LocalHarness:
    def __init__(self, bind):
        self.factory = async_sessionmaker(bind, expire_on_commit=False)

    @asynccontextmanager
    async def observer(self):
        async with self.factory() as session:
            try:
                yield session
            finally:
                await session.rollback()


def test_purpose_hashes_cover_the_whole_wire_and_redact_results():
    raw = "dmr1.eu.user." + request_id(1)
    assert (
        core.hash_refresh(raw)
        == hashlib.sha256(b"dossiermd/refresh-secret/v1\0" + raw.encode()).hexdigest()
    )
    assert (
        core.hash_request_id(request_id(2))
        == hashlib.sha256(b"dossiermd/refresh-request/v1\0" + request_id(2).encode()).hexdigest()
    )
    assert core.hash_refresh(raw) != core.hash_refresh(raw.replace("eu", "us"))
    browser = core.BrowserBinding(UUID(int=1), 0, raw)
    cases.secret_absent(raw, repr(browser))
    with pytest.raises(ValueError):
        core.SessionOutcome(None, None)
    with pytest.raises(ValueError):
        core.SessionOutcome(object(), core.SessionFailure(401, "invalid"))


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "dmr2.eu.user." + request_id(1),
        "dmr1.eu.other." + request_id(1),
        "dmr1.eu.user." + request_id(1) + "=",
        "dmr1.eu.user." + "!" * 43,
        "dmr1.eu.user." + "A" * 42,
        "dmr1.eu.user." + "A" * 42 + "B",
    ],
)
def test_malformed_refresh_is_rejected(raw):
    assert core._decode_refresh(raw) is None


@pytest.mark.parametrize(
    "tamper",
    [
        "version",
        "salt",
        "nonce",
        "ciphertext",
        "session",
        "generation",
        "realm",
        "region",
        "operation",
    ],
)
def test_retry_envelope_authenticates_every_component(tamper):
    secret = bytes(range(32))
    salt = bytes(range(16))
    fields = [str(UUID(int=1)), 0, "user", "eu", "a" * 64]
    aad = json.dumps(fields, separators=(",", ":")).encode()
    key = core._retry_key(secret, salt)
    raw = "dmr1.eu.user." + request_id(1)
    envelope = core._seal_retry(key, salt, raw, aad)
    cases.same_secret(core._open_retry(key, envelope, aad), raw)
    assert len(envelope[:29]) == 29 and envelope[0] == 1
    if tamper in ("version", "salt", "nonce", "ciphertext"):
        pos = {"version": 0, "salt": 1, "nonce": 17, "ciphertext": 29}[tamper]
        envelope = envelope[:pos] + bytes([envelope[pos] ^ 1]) + envelope[pos + 1 :]
        if tamper == "salt":
            key = core._retry_key(secret, envelope[1:17])
    else:
        pos = {"session": 0, "generation": 1, "realm": 2, "region": 3, "operation": 4}[tamper]
        fields[pos] = 1 if pos == 1 else "changed"
        aad = json.dumps(fields, separators=(",", ":")).encode()
    with pytest.raises((InvalidTag, ValueError)):
        core._open_retry(key, envelope, aad)


@pytest.mark.parametrize("field", [0, 1, 2, 3])
def test_envelopes_cannot_be_swapped_between_authorities(field):
    first = [str(UUID(int=1)), 0, "user", "eu", "a" * 64]
    second = first.copy()
    second[field] = [str(UUID(int=2)), 1, "admin", "us"][field]
    salts = [bytes(range(16)), bytes(range(16, 32))]
    keys = [core._retry_key(bytes(range(32)), salt) for salt in salts]
    aads = [json.dumps(fields, separators=(",", ":")).encode() for fields in (first, second)]
    raw = "dmr1.eu.user." + request_id(1)
    envelopes = [
        core._seal_retry(key, salt, raw, aad)
        for key, salt, aad in zip(keys, salts, aads, strict=True)
    ]
    for source, destination in ((0, 1), (1, 0)):
        with pytest.raises(InvalidTag):
            core._open_retry(keys[source], envelopes[source], aads[destination])


@pytest.mark.parametrize("case", cases.SEQUENTIAL_CASES, ids=lambda f: f.__name__)
async def test_sequential_service_on_host(db_session, case):
    await case(LocalHarness(db_session.bind))


@pytest.mark.parametrize(
    "realm,transport,absent",
    [
        ("user", "native", False),
        ("user", "native", True),
        ("user", "browser", False),
        ("admin", "browser", False),
    ],
)
async def test_create_on_host(db_session, realm, transport, absent):
    await cases.test_create_captures_authority_and_caps_context(
        LocalHarness(db_session.bind), realm, transport, absent
    )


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
async def test_authority_refusal_on_host(db_session, binding):
    await cases.test_rotation_refuses_foreign_authority_without_mutation(
        LocalHarness(db_session.bind), binding
    )


@pytest.mark.parametrize(
    "change", ["principal", "device", "realm", "transport", "context", "epoch", "context_expired"]
)
async def test_create_refusal_on_host(db_session, change):
    await cases.test_create_refusal_does_not_create_chain(LocalHarness(db_session.bind), change)


@pytest.mark.parametrize("offset,code", [(29.999, None), (30, "revoked")])
async def test_grace_boundary_on_host(db_session, offset, code):
    await cases.test_grace_boundary(LocalHarness(db_session.bind), offset, code)


@pytest.mark.parametrize("kind", ["secret", "request", "unknown"])
async def test_invalid_input_on_host(db_session, kind):
    await cases.test_invalid_input_never_mutates_known_chain(LocalHarness(db_session.bind), kind)


@pytest.mark.parametrize("operation", ["create", "rotate"])
@pytest.mark.parametrize("zone", ["Europe/London", "Asia/Kathmandu"])
async def test_deadline_timezones_on_host(db_session, operation, zone):
    await cases.test_deadlines_use_elapsed_seconds_across_timezone_offsets(
        LocalHarness(db_session.bind), operation, zone
    )


@pytest.mark.parametrize("part", ["framing", "salt", "nonce", "ciphertext", "aad"])
async def test_corrupt_retry_on_host(db_session, part, caplog):
    await cases.test_corrupt_retry_is_fixed_error_without_mutation(
        LocalHarness(db_session.bind), part, caplog
    )


@pytest.mark.parametrize("operation", ["create", "rotate"])
@pytest.mark.parametrize("stage", ["execute", "flush", "commit"])
async def test_database_failure_on_host(db_session, operation, stage, monkeypatch):
    await cases.test_database_failure_rolls_back_before_return(
        LocalHarness(db_session.bind), operation, stage, monkeypatch
    )


@pytest.mark.parametrize(
    "operation,stage",
    [("create", "credential"), ("create", "result"), ("rotate", "seal"), ("rotate", "result")],
)
async def test_escaping_exception_on_host(db_session, operation, stage, monkeypatch):
    await cases.test_escaping_exception_cannot_be_committed(
        LocalHarness(db_session.bind), operation, stage, monkeypatch
    )


async def test_programmer_errors_on_host(db_session, monkeypatch):
    await cases.test_dirty_session_and_programming_error_are_not_database_refusals(
        LocalHarness(db_session.bind), monkeypatch
    )


@pytest.mark.parametrize("work", ["flushed", "core"])
async def test_uncommitted_caller_work_on_host(db_session, work):
    await cases.test_uncommitted_caller_writes_are_never_committed_or_rolled_back(
        LocalHarness(db_session.bind), work
    )


@pytest.mark.parametrize("operation", ["create", "rotate"])
async def test_refusal_rollback_failure_on_host(db_session, operation, monkeypatch):
    await cases.test_database_failure_during_refusal_rollback_is_fixed(
        LocalHarness(db_session.bind), operation, monkeypatch
    )


async def test_kdf_precedes_authority_locks_and_secret_storage(db_session, monkeypatch, caplog):
    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as c:
        calls = []
        key_fn, lock_fn = core._retry_key, core.lock_credential_user

        def derive(*args):
            assert "locked" not in calls
            calls.append("derived")
            return key_fn(*args)

        async def lock(*args, **kwargs):
            calls.append("locked")
            return await lock_fn(*args, **kwargs)

        monkeypatch.setattr(core, "_retry_key", derive)
        monkeypatch.setattr(core, "lock_credential_user", lock)
        first = await c.rotate(c.initial.refresh_token, request_id(1))
        assert calls == ["derived", "locked"]
        calls.clear()
        retry = await c.rotate(c.initial.refresh_token, request_id(1))
        assert calls == ["derived", "locked"]
        cases.same_secret(first.result.refresh_token, retry.result.refresh_token)
        cases.secret_absent(first.result.refresh_token, repr(first))
        records = json.dumps(
            [
                dict(
                    secret_hash=r.secret_hash,
                    envelope=base64.b64encode(r.retry_envelope or b"").decode(),
                    operations=r.accepted_request_id_hashes,
                )
                for r in await c.credentials()
            ]
        )
        for raw in (c.initial.refresh_token, first.result.refresh_token, request_id(1)):
            cases.secret_absent(raw, records)
            cases.secret_absent(raw, caplog.text)


def test_assertion_failures_do_not_publish_secret_operands():
    sentinel = "fictional-" + secrets.token_hex(16)
    for assertion in (
        lambda: cases.same_secret(sentinel, "different"),
        lambda: cases.secret_absent(sentinel, sentinel),
    ):
        with pytest.raises(AssertionError) as failure:
            assertion()
        cases.secret_absent(sentinel, str(failure.value))
        # pytest's full traceback also renders function arguments unless the
        # sensitive helper frame explicitly opts out.
        cases.secret_absent(
            sentinel, str(failure.getrepr(style="long", showlocals=False, funcargs=True))
        )


@pytest.mark.parametrize("showlocals", [False, True])
async def test_service_exception_artifacts_redact_secrets(db_session, monkeypatch, showlocals):
    async with session_case(LocalHarness(db_session.bind)) as c:
        operation = request_id(911)
        candidates, keys = [], []

        def fail_seal(key, salt, raw, aad):
            __tracebackhide__ = True
            candidates.append(raw)
            keys.append(key)
            # Exercise exception text/repr as well as pytest's argument/locals
            # rendering, through the actual service and fixture call stack.
            raise RuntimeError(f"injected sealing defect: {key!r}, {raw!r}")

        with monkeypatch.context() as patch:
            patch.setattr(core, "_seal_retry", fail_seal)
            with pytest.raises(RuntimeError) as failure:
                await c.rotate(c.initial.refresh_token, operation)
        rendered = str(failure.getrepr(style="long", showlocals=showlocals, funcargs=True))
        artifacts = str(failure.value) + repr(failure.value) + rendered
        assert "injected sealing defect" in artifacts
        for secret in (c.initial.refresh_token, operation, candidates[0], repr(bytes(keys[0]))):
            cases.secret_absent(secret, artifacts)


def test_result_representation_redacts_session_identifier():
    at = datetime(2026, 10, 18, tzinfo=UTC)
    result = core.SessionResult(UUID(int=23), 0, "fictional-credential", at, at, at)
    cases.secret_absent(str(result.session_id), repr(result))


@pytest.mark.parametrize("case", cases.JOB_C_SEQUENTIAL_CASES, ids=lambda f: f.__name__)
async def test_job_c_on_host(db_session, case):
    await case(LocalHarness(db_session.bind))


@pytest.mark.parametrize("realm,transport", [("user", "native"), ("admin", "browser")])
async def test_bounded_reuse_audit_on_host(db_session, realm, transport):
    await cases.test_reuse_audit_is_bounded_and_readers_keep_detecting(
        LocalHarness(db_session.bind), realm, transport
    )


@pytest.mark.parametrize("failure", ["target", "insert", "commit"])
async def test_reuse_notice_failure_on_host(db_session, monkeypatch, failure):
    await cases.test_reuse_notice_failure_preserves_committed_revocation(
        LocalHarness(db_session.bind), monkeypatch, failure
    )


@pytest.mark.parametrize("binding", ["random", "region", "realm", "transport", "browser"])
async def test_logout_binding_on_host(db_session, binding):
    await cases.test_logout_foreign_or_unknown_binding_is_silent(
        LocalHarness(db_session.bind), binding
    )


@pytest.mark.parametrize("case", retention.RETENTION_CASES, ids=lambda f: f.__name__)
async def test_retention_on_host(db_session, case):
    await case(LocalHarness(db_session.bind))


@pytest.mark.parametrize("transport", ["native", "browser"])
@pytest.mark.parametrize("first", ["sessions", "devices"])
async def test_device_sweep_preserves_session_evidence_on_host(
    db_session, monkeypatch, transport, first
):
    from datetime import timedelta

    from app.models import AuthSession, UserDevice

    harness = LocalHarness(db_session.bind)
    async with session_case(harness) as unrelated:
        async with harness.observer() as session:
            device = await session.get(UserDevice, unrelated.device_id)
            device.revoked_at = unrelated.now - timedelta(days=90)
            await session.delete(await session.get(AuthSession, unrelated.initial.session_id))
            await session.commit()
        await retention.test_device_sweep_cannot_cascade_retained_session_evidence(
            harness, monkeypatch, transport, first
        )
        assert await unrelated.device() is None


@pytest.mark.parametrize(
    "realm,transport", [("user", "browser"), ("admin", "browser"), ("user", "native")]
)
async def test_ordinary_retention_on_host(db_session, realm, transport):
    await retention.test_ordinary_retention_and_context_dependencies(
        LocalHarness(db_session.bind), realm, transport
    )


@pytest.mark.parametrize(
    "change,code",
    [
        ("inactive", "revoked"),
        ("deleted", "invalid"),
        ("tv", "revoked"),
        ("device_revoked", "device_revoked"),
        ("device_missing", "invalid"),
        ("device_foreign", "device_revoked"),
        ("epoch", "device_revoked"),
        ("deployment", "revoked"),
        ("random", "invalid"),
    ],
)
async def test_expiry_authority_on_host(db_session, change, code):
    await retention.test_stronger_refusals_outrank_years_offline(
        LocalHarness(db_session.bind), change, code
    )


@pytest.mark.parametrize("deadline", ["idle", "absolute"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/London", "Asia/Kathmandu"])
async def test_exact_expiry_on_host(db_session, deadline, zone):
    await retention.test_expiry_exact_boundary_uses_utc(
        LocalHarness(db_session.bind), deadline, zone
    )


def test_reuse_audit_uses_security_retention():
    from app.models.audit import AuditAction, retention_class_for

    assert retention_class_for(AuditAction.session_reuse) == "security"


@pytest.mark.parametrize("revoked", [False, True])
async def test_prune_row_bound_on_host(db_session, revoked):
    await retention.test_prune_bounds_rows_including_chain_detail(
        LocalHarness(db_session.bind), revoked
    )


async def test_context_prune_row_bound_on_host(db_session):
    await retention.test_context_pruning_bounds_legacy_set_null_cascade(
        LocalHarness(db_session.bind)
    )
