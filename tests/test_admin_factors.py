"""Dormant operator UV ceremonies (direct services).

Real P-256 attestations/assertions go through the real py_webauthn verifiers; real
browser contexts and sign-in chains supply bindings. Verification is never patched to pass.
The HTTP/route/CLI cases (no token before UV over HTTP, console journeys, admission)
land with the issuer activation.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import UserVerificationRequirement

from app.config import get_settings
from app.models import (
    AuthSession,
    BrowserAuthContext,
    Notification,
    RefreshCredential,
    User,
    WebauthnCredential,
)
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminSecurityNotice,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditAction, AuditLog
from app.models.instance_setting import InstanceSetting
from app.services import admin_factors
from app.services import sessions as core
from app.services.admin_bootstrap import BOOTSTRAP_KEY
from app.services.admin_sessions import (
    lock_operator,
    record_operator_notice_locked,
    revoke_operator_sessions_locked,
    validate_operator_assurance_locked,
)
from tests.operator_cases import (
    CONSOLES,
    HOSTED,
    LOCAL,
    NOW,
    VirtualOperatorAuthenticator,
    admin_context,
    enroll,
    enrollment_options,
    password_hash,
    provision_with_capability,
    signin_options,
)

SPIED = (
    "generate_registration_options",
    "generate_authentication_options",
    "verify_registration_response",
    "verify_authentication_response",
)


def code(raised: pytest.ExceptionInfo[HTTPException]) -> tuple[int, str]:
    return raised.value.status_code, raised.value.detail["code"]


# Commit-owning services require a clean session, so every test read
# ends its transaction; db_session's expire_on_commit=False keeps the loaded rows usable.
async def count(session, model) -> int:
    value = await session.scalar(select(func.count()).select_from(model))
    await session.commit()
    return value


async def fresh(session, model, key):
    value = await session.get(model, key, populate_existing=True)
    await session.commit()
    return value


async def rows_of(session, statement) -> list:
    value = list((await session.scalars(statement)).all())
    await session.commit()
    return value


@pytest.fixture
def spies(monkeypatch):
    calls: dict[str, list[dict]] = {name: [] for name in SPIED}
    for name in SPIED:
        real = getattr(admin_factors, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls[_name].append(kwargs)
            return _real(*args, **kwargs)

        monkeypatch.setattr(admin_factors, name, spy)
    return calls


async def verify(session, challenge, credential, console, *, purpose="enrollment", at=NOW):
    rp_id, origin = console
    return await admin_factors.verify_operator_factor(
        session,
        challenge_id=challenge.challenge_id,
        credential=credential,
        purpose=purpose,
        rp_id=rp_id,
        origin=origin,
        now=at,
    )


async def operator_for(session, role: AdminRole):
    if role is not AdminRole.super_admin:
        await provision_with_capability(session, email="root@example.test")
    return await provision_with_capability(session, email=f"{role.value}@example.test", role=role)


async def admin_chain(session, admin_id, binding) -> AuthSession:
    """A real admin browser chain; assurance is added explicitly by the caller."""
    outcome = await core.create_session(
        session,
        realm="admin",
        principal_id=admin_id,
        device_id=None,
        transport="browser",
        browser=binding,
        policy=core.session_policy(get_settings(), "admin"),
        now=NOW,
    )
    assert outcome.failure is None
    return await fresh(session, AuthSession, outcome.result.session_id)


# --- enrollment: UV mandatory, no session, every role, every configured console ------------


@pytest.mark.asyncio
@pytest.mark.parametrize("console", sorted(CONSOLES))
@pytest.mark.parametrize("role", list(AdminRole))
async def test_enrollment_requires_uv_and_never_issues_a_session(db_session, console, role):
    pair = CONSOLES[console]
    operator = await operator_for(db_session, role)
    version = (await fresh(db_session, AdminUser, operator.admin_id)).token_version
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    challenge = await enrollment_options(db_session, operator, binding, pair)
    assert challenge.options["rp"]["id"] == pair[0]
    assert challenge.options["authenticatorSelection"]["userVerification"] == "required"
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session,
            challenge,
            key.registration(challenge.options, origin=pair[1], uv=False),
            pair,
        )
    assert code(refused) == (400, "operator_factor_invalid")
    assert await count(db_session, AdminWebauthnCredential) == 0
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).failed_attempts == 1

    proof = await enroll(db_session, operator, key, binding, pair)
    assert key.credential_id not in repr(proof)
    rows = (await db_session.scalars(select(AdminWebauthnCredential))).all()
    assert [(row.admin_user_id, row.credential_id, row.sign_count) for row in rows] == [
        (operator.admin_id, key.credential_id, 0)
    ]
    assert (await fresh(db_session, AdminUser, operator.admin_id)).token_version == version + 1
    assert await count(db_session, AuthSession) == 0
    assert await count(db_session, RefreshCredential) == 0
    assert await count(db_session, WebauthnCredential) == 0
    capability = (
        await db_session.scalars(
            select(AdminEnrollmentCapability).where(
                AdminEnrollmentCapability.admin_user_id == operator.admin_id
            )
        )
    ).one()
    assert capability.consumed_at is not None and capability.revoked_at is None
    audits = (
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action == AuditAction.admin_factor_enroll)
        )
    ).all()
    assert [(a.actor_id, a.resource, a.retention_class) for a in audits] == [
        (str(operator.admin_id), str(operator.admin_id), "security")
    ]


@pytest.mark.asyncio
async def test_operator_uv_registration_and_assertion_verifiers_require_uv(db_session, spies):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    await enroll(db_session, operator, key, binding, HOSTED)
    selection = spies["generate_registration_options"][-1]["authenticator_selection"]
    assert selection.user_verification == UserVerificationRequirement.REQUIRED
    assert spies["verify_registration_response"][-1]["require_user_verification"] is True

    challenge = await signin_options(db_session, operator.email, binding, HOSTED)
    assert (
        spies["generate_authentication_options"][-1]["user_verification"]
        == UserVerificationRequirement.REQUIRED
    )
    assert challenge.options["userVerification"] == "required"
    assert [item["id"] for item in challenge.options["allowCredentials"]] == [key.credential_id]
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session,
            challenge,
            key.assertion(challenge.options, origin=HOSTED[1], uv=False),
            HOSTED,
            purpose="signin",
        )
    assert code(refused) == (400, "operator_factor_invalid")
    assert spies["verify_authentication_response"][-1]["require_user_verification"] is True
    proof = await verify(
        db_session,
        challenge,
        key.assertion(challenge.options, origin=HOSTED[1], count=3),
        HOSTED,
        purpose="signin",
    )
    assert (proof.purpose, proof.source_sign_count, proof.resulting_sign_count) == ("signin", 0, 3)
    # Verification alone grants nothing: no counter, consumption or session effect.
    assert (await db_session.scalars(select(AdminWebauthnCredential))).one().sign_count == 0
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).consumed_at is None
    assert await count(db_session, AuthSession) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutate",
    ["foreign_origin", "patient_rp", "wrong_challenge", "wrong_type", "other_console"],
)
async def test_foreign_or_mismatched_registration_creates_no_authority(db_session, spies, mutate):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    origin, console = HOSTED[1], HOSTED
    kwargs = {}
    if mutate == "foreign_origin":
        origin = "https://foreign.example.test"
    elif mutate == "patient_rp":
        kwargs["rp_id"] = get_settings().webauthn_rp_id
    elif mutate == "wrong_challenge":
        kwargs["challenge"] = bytes_to_base64url(secrets.token_bytes(32))
    elif mutate == "wrong_type":
        kwargs["kind"] = "webauthn.get"
    else:
        console = LOCAL  # the challenge was captured for the hosted console
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session,
            challenge,
            key.registration(challenge.options, origin=origin, **kwargs),
            console,
        )
    assert code(refused) == (400, "operator_factor_invalid")
    assert len(spies["verify_registration_response"]) == (0 if mutate == "other_console" else 1)
    assert await count(db_session, AdminWebauthnCredential) == 0
    assert await count(db_session, AuthSession) == 0


@pytest.mark.asyncio
async def test_challenge_expires_at_exactly_300_seconds(db_session):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    credential = key.registration(challenge.options, origin=HOSTED[1])
    with pytest.raises(HTTPException) as refused:
        await verify(db_session, challenge, credential, HOSTED, at=NOW + timedelta(seconds=300))
    assert code(refused) == (400, "operator_factor_invalid")
    proof = await verify(db_session, challenge, credential, HOSTED, at=NOW + timedelta(seconds=299))
    with pytest.raises(HTTPException) as late:
        await admin_factors.complete_operator_enrollment_locked(
            db_session, binding=binding, proof=proof, now=NOW + timedelta(seconds=300)
        )
    assert code(late) == (400, "operator_factor_invalid")
    await db_session.rollback()
    assert await count(db_session, AdminWebauthnCredential) == 0


@pytest.mark.asyncio
async def test_capability_expires_at_exactly_600_seconds(db_session):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    with pytest.raises(HTTPException) as refused:
        await enrollment_options(
            db_session, operator, binding, HOSTED, now=NOW + timedelta(seconds=600)
        )
    assert code(refused) == (400, "operator_factor_invalid")
    challenge = await enrollment_options(
        db_session, operator, binding, HOSTED, now=NOW + timedelta(seconds=599)
    )
    assert challenge.expires_at == NOW + timedelta(seconds=899)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "malformed", "foreign_owner", "revoked_after_options"])
async def test_missing_or_spent_capability_never_reaches_the_verifier(db_session, spies, case):
    operator = await provision_with_capability(db_session)
    other = await provision_with_capability(db_session, email="other@example.test")
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    if case == "revoked_after_options":
        challenge = await enrollment_options(db_session, operator, binding, HOSTED)
        await db_session.execute(update(AdminEnrollmentCapability).values(revoked_at=NOW))
        await db_session.commit()
        with pytest.raises(HTTPException) as refused:
            await verify(
                db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
            )
    else:
        operator.capability = {
            "missing": "",
            "malformed": "not-a-capability",
            "foreign_owner": other.capability,
        }[case]
        with pytest.raises(HTTPException) as refused:
            await enrollment_options(db_session, operator, binding, HOSTED)
    assert code(refused) == (400, "operator_factor_invalid")
    assert spies["verify_registration_response"] == []
    assert await count(db_session, AdminWebauthnCredential) == 0


@pytest.mark.asyncio
async def test_reissue_revokes_the_prior_capability(db_session):
    operator = await provision_with_capability(db_session)
    first = operator.capability
    locked = await lock_operator(db_session, operator.admin_id)
    second = await admin_factors.issue_enrollment_locked(db_session, admin=locked, now=NOW)
    await db_session.commit()
    assert first != second
    rows = {
        row.secret_hash: row for row in await rows_of(db_session, select(AdminEnrollmentCapability))
    }
    assert rows[admin_factors.hash_enrollment_capability(first)].revoked_at is not None
    assert rows[admin_factors.hash_enrollment_capability(second)].revoked_at is None
    assert first not in str([vars(row) for row in rows.values()])
    binding = await admin_context(db_session)
    with pytest.raises(HTTPException):
        await enrollment_options(db_session, operator, binding, HOSTED)
    operator.capability = second
    await enroll(db_session, operator, VirtualOperatorAuthenticator(), binding, HOSTED)
    # An enrolled operator gets no further capability: reset is a separate, audited path.
    with pytest.raises(ValueError, match="operator_enrollment_unavailable"):
        await admin_factors.issue_enrollment_locked(
            db_session, admin=await lock_operator(db_session, operator.admin_id), now=NOW
        )
    await db_session.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    ["replay", "stale_version", "stale_context", "password_changed", "capability_revoked"],
)
async def test_completion_rechecks_authority_under_lock(db_session, change):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    proof = await verify(
        db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
    )
    if change == "replay":
        await admin_factors.complete_operator_enrollment_locked(
            db_session, binding=binding, proof=proof, now=NOW
        )
        await db_session.commit()
        expected_credentials = 1
    else:
        statement = {
            "stale_version": update(AdminUser).values(token_version=AdminUser.token_version + 1),
            "stale_context": update(BrowserAuthContext).values(epoch=BrowserAuthContext.epoch + 1),
            "password_changed": update(AdminUser).values(password_hash="rotated-fixture-hash"),
            "capability_revoked": update(AdminEnrollmentCapability).values(revoked_at=NOW),
        }[change]
        await db_session.execute(statement)
        await db_session.commit()
        expected_credentials = 0
    with pytest.raises(HTTPException) as refused:
        await admin_factors.complete_operator_enrollment_locked(
            db_session, binding=binding, proof=proof, now=NOW
        )
    expected = (
        (409, "auth_context_superseded")
        if change == "stale_context"
        else (400, "operator_factor_invalid")
    )
    assert code(refused) == expected
    await db_session.rollback()
    assert await count(db_session, AdminWebauthnCredential) == expected_credentials
    assert await count(db_session, AuthSession) == 0


@pytest.mark.asyncio
async def test_five_failed_attempts_retire_the_challenge(db_session):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    for _ in range(admin_factors.MAX_FAILED_ATTEMPTS):
        with pytest.raises(HTTPException):
            await verify(
                db_session,
                challenge,
                key.registration(challenge.options, origin=HOSTED[1], uv=False),
                HOSTED,
            )
    row = await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    assert (row.failed_attempts, row.consumed_at is not None) == (5, True)
    with pytest.raises(HTTPException):
        await verify(
            db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
        )
    assert await count(db_session, AdminWebauthnCredential) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential",
    [
        "not-an-object",
        {"id": "A" * 21848},
        {"id": "not base64!"},
        {"id": "AAH-_x=="},
        {f"k{index}": index for index in range(65)},
    ],
    ids=["string", "oversized-field", "alphabet", "padding", "members"],
)
async def test_unbounded_or_malformed_credentials_never_reach_the_verifier(
    db_session, spies, credential
):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    with pytest.raises(HTTPException) as refused:
        await verify(db_session, challenge, credential, HOSTED)
    assert code(refused) == (400, "operator_factor_invalid")
    assert spies["verify_registration_response"] == []
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).failed_attempts == 0


def test_credential_id_limit_is_the_stored_column_length():
    column = AdminWebauthnCredential.__table__.c.credential_id
    assert admin_factors.CREDENTIAL_ID_LIMIT == column.type.length == 512


@pytest.mark.asyncio
async def test_credential_id_longer_than_its_column_is_refused_before_the_verifier(
    db_session, spies
):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    key = VirtualOperatorAuthenticator()
    # 385 bytes -> 514 base64url characters: over VARCHAR(512), so the fixed refusal, not a
    # DataError at the completion flush (retryable 503). No verifier call, no failure counted.
    key.raw_id = bytes(range(256)) + bytes(range(129))
    key.credential_id = bytes_to_base64url(key.raw_id)
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
        )
    assert code(refused) == (400, "operator_factor_invalid")
    assert spies["verify_registration_response"] == []
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).failed_attempts == 0
    # 384 bytes -> exactly 512 characters: accepted and stored whole.
    key.raw_id = key.raw_id[:384]
    key.credential_id = bytes_to_base64url(key.raw_id)
    proof = await verify(
        db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
    )
    await admin_factors.complete_operator_enrollment_locked(
        db_session, binding=binding, proof=proof, now=NOW
    )
    await db_session.commit()
    assert await rows_of(db_session, select(AdminWebauthnCredential.credential_id)) == [
        key.credential_id
    ]
    assert len(key.credential_id) == admin_factors.CREDENTIAL_ID_LIMIT


@pytest.mark.asyncio
async def test_attested_credential_id_must_be_the_presented_id(db_session, spies):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    challenge = await enrollment_options(db_session, operator, binding, HOSTED)
    key = VirtualOperatorAuthenticator()
    # authData attests a 385-byte ID while id/rawId present the short bounded one; the
    # verifier only compares id with rawId, so the stored (attested) ID must be checked too.
    key.raw_id = bytes(range(256)) + bytes(range(129))
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session, challenge, key.registration(challenge.options, origin=HOSTED[1]), HOSTED
        )
    assert code(refused) == (400, "operator_factor_invalid")
    assert len(spies["verify_registration_response"]) == 1
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).failed_attempts == 1
    assert await count(db_session, AdminWebauthnCredential) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rp_id,origin",
    [
        ("ops-admin.private.example.test", "https://other.private.example.test"),
        ("example.test", "https://ops-admin.private.example.test"),
        ("admin.selfhost.example.test", "http://admin.selfhost.example.test"),
        ("localhost", "http://localhost:7402/console"),
        ("localhost", "http://user@localhost:7402"),
        ("", "https://ops-admin.private.example.test"),
        # Non-canonical origins: clientDataJSON always carries the browser's serialization.
        ("ops-admin.private.example.test", "HTTPS://ops-admin.private.example.test"),
        ("ops-admin.private.example.test", "https://Ops-Admin.private.example.test"),
        (
            "ops-admin.private.example.test",
            "https://ops-admin.private.example.test:443",
        ),
        ("localhost", "http://localhost:80"),
        ("localhost", "http://localhost:0"),
        ("localhost", "http://localhost:65536"),
        ("localhost", "http://localhost:07402"),
        ("localhost", "http://localhost:"),
        ("localhost", "http://localhost:port"),
    ],
    ids=[
        "host-mismatch",
        "suffix-rp",
        "plain-http",
        "path",
        "userinfo",
        "empty-rp",
        "uppercase-scheme",
        "uppercase-host",
        "default-https-port",
        "default-http-port",
        "port-zero",
        "port-out-of-range",
        "port-leading-zero",
        "empty-port",
        "port-not-numeric",
    ],
)
async def test_untrusted_ceremony_configuration_fails_closed(db_session, rp_id, origin):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    with pytest.raises(ValueError, match="configuration"):
        await enrollment_options(db_session, operator, binding, (rp_id, origin))
    assert await count(db_session, AdminWebauthnChallenge) == 0


@pytest.mark.parametrize(
    "rp_id,origin",
    [
        *CONSOLES.values(),
        ("localhost", "http://localhost:1"),
        ("localhost", "http://localhost:65535"),
        ("admin.selfhost.example.test", "https://admin.selfhost.example.test:8443"),
    ],
)
def test_canonical_ceremony_configuration_is_accepted(rp_id, origin):
    admin_factors._check_ceremony_config(rp_id, origin)


# --- sign-in needs the reserved context core.create_session will accept --------------------

NOT_RESERVED = {
    "active": (409, "signin_already_completed"),
    "signed_out": (409, "auth_context_superseded"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", sorted(NOT_RESERVED))
async def test_signin_begin_refuses_a_context_that_is_not_reserved(db_session, spies, state):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    await enroll(db_session, operator, VirtualOperatorAuthenticator(), binding, HOSTED)
    if state == "active":
        await admin_chain(db_session, operator.admin_id, binding)  # real sign-in
    else:
        # A real logout also bumps the epoch (already refused); this pins the state check.
        await db_session.execute(update(BrowserAuthContext).values(state=state))
        await db_session.commit()
    with pytest.raises(HTTPException) as refused:
        await signin_options(db_session, operator.email, binding, HOSTED)
    assert code(refused) == NOT_RESERVED[state]
    assert spies["generate_authentication_options"] == []
    signin = select(AdminWebauthnChallenge.id).where(AdminWebauthnChallenge.purpose == "signin")
    assert await rows_of(db_session, signin) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["active", "signed_out", "new_epoch"])
async def test_signin_verify_refuses_a_context_that_left_its_reservation(db_session, spies, change):
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    key = VirtualOperatorAuthenticator()
    await enroll(db_session, operator, key, binding, HOSTED)
    challenge = await signin_options(db_session, operator.email, binding, HOSTED)
    if change == "active":
        await admin_chain(db_session, operator.admin_id, binding)  # another tab completed
    else:
        values = {
            "signed_out": {"state": "signed_out"},
            "new_epoch": {"epoch": BrowserAuthContext.epoch + 1},
        }[change]
        await db_session.execute(update(BrowserAuthContext).values(**values))
        await db_session.commit()
    with pytest.raises(HTTPException) as refused:
        await verify(
            db_session,
            challenge,
            key.assertion(challenge.options, origin=HOSTED[1]),
            HOSTED,
            purpose="signin",
        )
    assert code(refused) == NOT_RESERVED.get(change, (409, "auth_context_superseded"))
    assert spies["verify_authentication_response"] == []
    assert (
        await fresh(db_session, AdminWebauthnChallenge, challenge.challenge_id)
    ).failed_attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("state", sorted(NOT_RESERVED))
async def test_enrollment_accepts_any_live_context_state(db_session, state):
    """Enrollment creates no session: it is bound by the captured context epoch (rechecked
    under lock) and the one-use capability, not by the reservation sign-in consumes."""
    operator = await provision_with_capability(db_session)
    binding = await admin_context(db_session)
    await db_session.execute(update(BrowserAuthContext).values(state=state))
    await db_session.commit()
    await enroll(db_session, operator, VirtualOperatorAuthenticator(), binding, HOSTED)
    assert await count(db_session, AdminWebauthnCredential) == 1
    assert await count(db_session, AuthSession) == 0


# --- realm isolation -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_identical_patient_factor_supplies_no_operator_authority(db_session):
    key = VirtualOperatorAuthenticator()
    patient = User(email="ops@example.test", password_hash=password_hash(), display_name="Patient")
    db_session.add(patient)
    await db_session.flush()
    db_session.add(
        WebauthnCredential(
            user_id=patient.id,
            credential_id=key.credential_id,
            public_key=key.cose_key,
            sign_count=0,
        )
    )
    await db_session.commit()
    patient_id, patient_version = patient.id, patient.token_version
    columns = WebauthnCredential.__table__.columns
    before = (await db_session.execute(select(*columns))).all()
    await db_session.commit()
    operator = await provision_with_capability(db_session, email="ops@example.test")
    binding = await admin_context(db_session)
    # Same email, password and credential bytes in the patient realm: no operator factor.
    with pytest.raises(HTTPException) as refused:
        await signin_options(db_session, operator.email, binding, LOCAL)
    assert code(refused) == (400, "operator_factor_invalid")
    await enroll(db_session, operator, key, binding, LOCAL)
    assert (await db_session.execute(select(*columns))).all() == before
    assert (await fresh(db_session, User, patient_id)).token_version == patient_version


# --- assurance, revocation and notices -----------------------------------------------------


@dataclass(frozen=True)
class Assured:
    admin_id: object
    email: str
    version: int
    chain_id: object
    credential_id: object
    binding: core.BrowserBinding


async def assured_operator(session) -> Assured:
    operator = await provision_with_capability(session)
    binding = await admin_context(session)
    await enroll(session, operator, VirtualOperatorAuthenticator(), binding, HOSTED)
    version = (await fresh(session, AdminUser, operator.admin_id)).token_version
    (credential_id,) = await rows_of(session, select(AdminWebauthnCredential.id))
    chain_id = (await admin_chain(session, operator.admin_id, binding)).id
    # Explicitly test-created assurance: the UV issuer creates it in production.
    session.add(
        AdminSessionAssurance(
            session_id=chain_id,
            admin_user_id=operator.admin_id,
            credential_id=credential_id,
            token_version=version,
            uv_verified_at=NOW,
        )
    )
    await session.commit()
    return Assured(operator.admin_id, operator.email, version, chain_id, credential_id, binding)


@pytest.mark.asyncio
async def test_assurance_validates_only_matching_live_rows(db_session):
    case = await assured_operator(db_session)
    admin = await lock_operator(db_session, case.admin_id)
    chain = await fresh(db_session, AuthSession, case.chain_id)
    row = await validate_operator_assurance_locked(db_session, chain=chain, admin=admin, now=NOW)
    assert row.uv_verified_at.replace(tzinfo=NOW.tzinfo) == NOW
    await db_session.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["missing", "version", "inactive", "revoked_chain", "future_uv"])
async def test_assurance_refuses_missing_or_stale_authority(db_session, change):
    case = await assured_operator(db_session)
    statement = {
        "missing": AdminSessionAssurance.__table__.delete(),
        "version": update(AdminUser).values(token_version=AdminUser.token_version + 1),
        "inactive": update(AdminUser).values(is_active=False),
        "revoked_chain": update(AuthSession).values(revoked_at=NOW),
        "future_uv": update(AdminSessionAssurance).values(
            uv_verified_at=NOW + timedelta(seconds=1)
        ),
    }[change]
    await db_session.execute(statement)
    await db_session.commit()
    admin = await fresh(db_session, AdminUser, case.admin_id)
    chain = await fresh(db_session, AuthSession, case.chain_id)
    with pytest.raises(HTTPException) as refused:
        await validate_operator_assurance_locked(db_session, chain=chain, admin=admin, now=NOW)
    assert code(refused) == (401, "revoked")
    await db_session.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("bump", [False, True])
async def test_revocation_retires_chains_and_pending_proofs(db_session, bump):
    case = await assured_operator(db_session)
    binding = case.binding
    # The assured chain made case.binding active; the pending sign-in is another browser's.
    pending = await signin_options(db_session, case.email, await admin_context(db_session), HOSTED)
    db_session.add(
        AdminStepUpReceipt(
            secret_hash="0" * 64,
            admin_user_id=case.admin_id,
            session_id=case.chain_id,
            browser_context_id=binding.context_id,
            context_epoch=binding.epoch,
            token_version=case.version,
            deployment_epoch=get_settings().auth_deployment_epoch,
            purpose="operator_manage",
            target="instance",
            verified_at=NOW,
            expires_at=NOW + timedelta(seconds=300),
        )
    )
    await db_session.commit()
    locked = await lock_operator(db_session, case.admin_id)
    await revoke_operator_sessions_locked(
        db_session, admin=locked, now=NOW, reason="factor_reset", bump_version=bump
    )
    await db_session.commit()
    row = await fresh(db_session, AuthSession, case.chain_id)
    assert (row.revoked_at is not None, row.revocation_reason) == (True, "factor_reset")
    assert all(
        credential.retry_envelope is None
        for credential in await db_session.scalars(select(RefreshCredential))
    )
    assert await count(db_session, AdminSessionAssurance) == 0
    assert await count(db_session, AdminStepUpReceipt) == 0
    assert await fresh(db_session, AdminWebauthnChallenge, pending.challenge_id) is None
    assert await count(db_session, AdminWebauthnCredential) == 1  # factors are not reset here
    assert (await fresh(db_session, AdminUser, case.admin_id)).token_version == case.version + int(
        bump
    )


@pytest.mark.asyncio
async def test_operator_notices_are_idempotent_and_fixed(db_session):
    case = await assured_operator(db_session)
    key = f"refresh_reuse:{case.chain_id}"
    for _ in range(2):
        await record_operator_notice_locked(
            db_session,
            admin_id=case.admin_id,
            session_id=case.chain_id,
            kind="refresh_reuse",
            event_key=key,
            now=NOW,
        )
    await db_session.commit()
    rows = (await db_session.scalars(select(AdminSecurityNotice))).all()
    assert [(row.kind, row.event_key, row.mail_attempted_at) for row in rows] == [
        ("refresh_reuse", key, None)
    ]
    for kind, event_key in (("custom", key), ("signin", "signin:ops@example.test")):
        with pytest.raises(ValueError):
            await record_operator_notice_locked(
                db_session,
                admin_id=case.admin_id,
                session_id=None,
                kind=kind,
                event_key=event_key,
                now=NOW,
            )
    assert await count(db_session, Notification) == 0


# --- bounded transient-state cleanup -------------------------------------------------------


@pytest.mark.asyncio
async def test_prune_deletes_only_proofs_expired_over_24_hours_in_capped_batches(db_session):
    case = await assured_operator(db_session)
    binding = case.binding
    cutoff = NOW - admin_factors.PRUNE_AFTER

    def capability(expires, live=False):
        return AdminEnrollmentCapability(
            admin_user_id=case.admin_id,
            secret_hash=secrets.token_hex(32),
            token_version=0,
            deployment_epoch=get_settings().auth_deployment_epoch,
            created_at=expires - timedelta(seconds=600),
            expires_at=expires,
            revoked_at=None if live else expires,
        )

    def challenge(expires):
        return AdminWebauthnChallenge(
            admin_user_id=case.admin_id,
            purpose="signin",
            challenge=secrets.token_bytes(32),
            token_version=0,
            deployment_epoch=get_settings().auth_deployment_epoch,
            browser_context_id=binding.context_id,
            context_epoch=0,
            rp_id=HOSTED[0],
            origin=HOSTED[1],
            password_fingerprint="0" * 64,
            created_at=expires - timedelta(seconds=300),
            expires_at=expires,
        )

    old = [capability(cutoff - timedelta(seconds=1)), challenge(cutoff - timedelta(hours=1))]
    kept = [
        capability(cutoff),
        capability(NOW + timedelta(seconds=60), live=True),
        challenge(cutoff),
        challenge(NOW + timedelta(seconds=60)),
    ]
    db_session.add_all([*old, *kept])
    await db_session.commit()
    kept_ids = {row.id for row in kept}
    audits = await count(db_session, AuditLog)
    assert await admin_factors.prune_operator_security_state(db_session, now=NOW, limit=1) == 1
    assert await admin_factors.prune_operator_security_state(db_session, now=NOW, limit=1) == 1
    assert await admin_factors.prune_operator_security_state(db_session, now=NOW, limit=1) == 0
    remaining = {
        *(await db_session.scalars(select(AdminEnrollmentCapability.id))),
        *(await db_session.scalars(select(AdminWebauthnChallenge.id))),
    }
    # The enrollment's own consumed capability also predates the cutoff only if old; it is not.
    assert kept_ids <= remaining
    assert not {row.id for row in old} & remaining
    assert await fresh(db_session, AdminWebauthnCredential, case.credential_id) is not None
    assert (await fresh(db_session, InstanceSetting, BOOTSTRAP_KEY)).value == {"consumed": True}
    assert await count(db_session, AuditLog) == audits


@pytest.mark.parametrize("display_name", ["", "x" * 201])
def test_operator_display_name_must_be_present_and_bounded(display_name):
    """The WebAuthn user display name an operator passkey is enrolled with: an empty one
    made the console codec refuse the registration options, so the operator could never
    enroll."""
    from pydantic import ValidationError

    from app.schemas import AdminAccountCreate, AdminAccountUpdate

    fields = dict(email="ops@example.com", password="fictional operator passphrase 7")
    assert AdminAccountCreate(**fields, display_name="Operator").display_name == "Operator"
    for model, values in ((AdminAccountCreate, fields), (AdminAccountUpdate, {})):
        with pytest.raises(ValidationError) as refused:
            model(**values, display_name=display_name)
        assert [error["loc"] for error in refused.value.errors()] == [("display_name",)]
    assert AdminAccountUpdate().display_name is None
