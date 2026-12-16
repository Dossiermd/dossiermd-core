"""Sign-in and credential hooks: real routes, real rows, and silence where a hook must not fire."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker
from webauthn.helpers.exceptions import InvalidAuthenticationResponse

import app.api.auth as auth_api
from app import db
from app.config import get_settings
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction
from app.models.restore_replay import RestoreReplay
from app.models.secops import SecopsEvent
from app.models.user import User
from app.security.browser_transport import session_error
from app.services import admin_factors, passkeys, password_reset_hold
from app.services.erasure import restore
from app.services.secops import SignalKind, collector, pseudonym
from app.services.secops.flusher import flush_now
from tests.account_acceptance import valid_acceptance
from tests.operator_cases import (
    HOSTED,
    ConsoleBrowser,
    authenticator_for,
    operator_settings,
)
from tests.secops_helpers import alerts, events, tick_now
from tests.test_admin_issuer import EMAIL as OPERATOR_EMAIL
from tests.test_admin_issuer import PASSWORD as OPERATOR_PASSWORD
from tests.test_admin_issuer import _capability, _seed
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_auth_step_up import MemoryRedis
from tests.test_invitation_proof import _start, _verify, invite_case  # noqa: F401
from tests.test_passkeys import _authentication_setup
from tests.test_reset_enforcement import _request_reset, _reset
from tests.test_secops_response import _secure
from tests.test_session_enforcement_http import (  # noqa: F401
    NEW_PASSWORD,
    _claims,
    _legacy_config,
    enforced_mode,
)
from tests.test_twofa import _code

K = SignalKind
DEVICE = "secops-device-a"
OTHER_DEVICE = "secops-device-b"
WRONG = "not the right password at all"  # noqa: S105 - fixture value
OPERATOR_WRONG = "not the operator password"  # noqa: S105 - fixture value

pytestmark = pytest.mark.usefixtures("secops_on")


@pytest.fixture(params=["prepare", "enforce"])
def session_mode(request):
    if request.param == "enforce":
        request.getfixturevalue("enforced_mode")
    return request.param


@pytest.fixture
def memory_redis(client):
    cache = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


async def _rows(kind: SignalKind | None = None) -> list[SecopsEvent]:
    await flush_now()
    async with db.SessionLocal() as session:
        return await events(session, kind)


def _total(rows: list[SecopsEvent]) -> int:
    return sum(row.count for row in rows)


async def _user_id(email: str) -> UUID:
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def _set_account(email: str, **values) -> None:
    async with db.SessionLocal() as session:
        await session.execute(update(User).where(User.email == email).values(**values))
        await session.commit()


async def _login(client, email: str, password: str = PASSWORD, device: str = DEVICE):
    return await client.post(
        "/auth/login",
        json={"email": email, "password": password},
        headers={"X-Device-Id": device},
    )


def _break_commit_after(monkeypatch, module, action: AuditAction) -> list[bool]:
    """Fail the commit that would have carried `action`, so a hook placed before it shows up."""
    real = module.record_audit
    broken: list[bool] = []

    async def audit_then_break(session, **kwargs):
        await real(session, **kwargs)
        if kwargs.get("action") is action and not broken:
            broken.append(True)
            failure = OperationalError("COMMIT", {}, Exception("connection lost"))
            monkeypatch.setattr(session, "commit", AsyncMock(side_effect=failure))

    monkeypatch.setattr(module, "record_audit", audit_then_break)
    return broken


async def _enable_totp(client, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    secret = (await client.post("/auth/2fa/setup", headers=headers)).json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": PASSWORD},
        headers=headers,
    )
    assert enabled.status_code == 200, enabled.text


async def _totp_challenge(client, email: str) -> str:
    reply = await _login(client, email)
    assert reply.status_code == 200, reply.text
    return reply.json()["challenge"]


# --- login() -------------------------------------------------------------------------------


async def test_failed_password_on_a_real_account_stores_user_not_subject(client):
    email = "failed-real@example.com"
    await _register(client, email, DEVICE)
    assert (await _login(client, email, WRONG)).status_code == 401
    [row] = await _rows(K.LOGIN_FAILED)
    assert row.user_id == await _user_id(email)
    assert row.subject_hash is None
    assert row.network_hash is not None and row.coarse_hash is not None


async def test_failed_password_on_no_account_stores_subject_not_user(client):
    email = "nobody-here@example.com"
    assert (await _login(client, email, WRONG)).status_code == 401
    [row] = await _rows(K.LOGIN_FAILED)
    assert row.user_id is None
    assert row.subject_hash == pseudonym.subject_hash(email)
    assert row.network_hash is not None


async def test_inactive_account_still_counts_as_the_account(client):
    email = "inactive@example.com"
    await _register(client, email, DEVICE)
    await _set_account(email, is_active=False)
    assert (await _login(client, email)).status_code == 401
    [row] = await _rows(K.LOGIN_FAILED)
    assert row.user_id == await _user_id(email)
    assert row.subject_hash is None


async def test_demo_emits_nothing(client, mail):
    email = "demo-visitor@example.com"
    await _register(client, email, DEVICE)
    await _set_account(email, is_demo=True)
    collector.reset()
    assert (await _login(client, email)).status_code == 401
    assert (await _login(client, email, WRONG)).status_code == 401
    assert (await client.post("/auth/request-reset", json={"email": email})).status_code == 204
    assert await _rows() == []


async def test_success_marks_new_device(client, session_mode):
    email = "new-device@example.com"
    await _register(client, email, DEVICE)
    assert (await _login(client, email, device=DEVICE)).status_code == 200
    assert (await _login(client, email, device=OTHER_DEVICE)).status_code == 200
    rows = await _rows(K.LOGIN_SUCCESS)
    assert sorted(row.attrs["new_device"] for row in rows) == [0, 1]
    assert {row.user_id for row in rows} == {await _user_id(email)}
    assert all(row.subject_hash is None and row.network_hash is not None for row in rows)
    assert await _rows(K.LOGIN_FAILED) == []


async def _new_device_counts(email: str) -> dict[int, int]:
    """Stored sign-ins of this account by their `new_device` flag, summed over merged rows."""
    user_id = await _user_id(email)
    counts: dict[int, int] = {}
    for row in await _rows(K.LOGIN_SUCCESS):
        if row.user_id == user_id:
            counts[row.attrs["new_device"]] = counts.get(row.attrs["new_device"], 0) + row.count
    return counts


async def _sign_out(client, pair: dict, form: str):
    if form == "refresh":
        return await client.post("/auth/logout", json={"refresh_token": pair["refresh_token"]})
    return await client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {pair['access_token']}"}
    )


@pytest.mark.parametrize(
    ("mode", "form"),
    [("prepare", "bearer"), ("enforce", "bearer"), ("enforce", "refresh")],
)
async def test_signing_in_again_after_signing_out_on_the_same_install_is_no_new_device(
    client, request, mode, form
):
    if mode == "enforce":
        request.getfixturevalue("enforced_mode")
    email = f"back-again-{mode}-{form}@example.com"
    pair = await _register(client, email, DEVICE)
    assert (await _sign_out(client, pair, form)).status_code == 204

    assert (await _login(client, email)).status_code == 200

    assert await _new_device_counts(email) == {0: 2}


async def test_a_historical_credential_signing_out_its_install_is_no_new_device(
    client,
    enforced_mode,  # noqa: F811
    monkeypatch,
):
    settings = enforced_mode.settings
    _legacy_config(settings, monkeypatch)
    monkeypatch.setattr(settings, "session_mode", "prepare")
    email = "back-again-historical@example.com"
    pair = await _register(client, email, DEVICE)
    monkeypatch.setattr(settings, "session_mode", "enforce")
    assert (await _sign_out(client, pair, "refresh")).status_code == 204

    assert (await _login(client, email)).status_code == 200

    assert await _new_device_counts(email) == {0: 2}


@pytest.mark.parametrize("cut", ["device_revoke", "revoke_all"])
async def test_an_install_signed_out_from_another_device_is_a_new_device(client, session_mode, cut):
    email = f"signed-out-remotely-{session_mode}-{cut}@example.com"
    pair = await _register(client, email, DEVICE)
    other = (await _login(client, email, device=OTHER_DEVICE)).json()
    url = {
        "device_revoke": f"/me/devices/{_claims(pair['access_token'])['did']}/revoke",
        "revoke_all": "/me/devices/revoke-all",
    }[cut]
    headers = {"Authorization": f"Bearer {other['access_token']}"}
    assert (await client.post(url, headers=headers)).status_code == 204

    assert (await _login(client, email)).status_code == 200

    assert await _new_device_counts(email) == {0: 1, 1: 2}


@pytest.mark.parametrize(
    ("mode", "cut"),
    [
        *(("prepare", cut) for cut in ("device_revoke", "revoke_all", "secure")),
        # Only enforce mode's reset ends devices; prepare's bumps the account version alone.
        *(("enforce", cut) for cut in ("device_revoke", "revoke_all", "secure", "password_reset")),
    ],
)
async def test_a_cut_after_the_installs_own_sign_out_makes_it_a_new_device(
    client, request, mail, mode, cut
):
    """An attacker who signs their own install out cannot keep it familiar past a containment."""
    if mode == "enforce":
        request.getfixturevalue("enforced_mode")
    email = f"cut-after-sign-out-{mode}-{cut}@example.com"
    pair = await _register(client, email, DEVICE)
    other = (await _login(client, email, device=OTHER_DEVICE)).json()
    assert (await _sign_out(client, pair, "bearer")).status_code == 204
    password = PASSWORD
    if cut in ("device_revoke", "revoke_all"):
        url = {
            "device_revoke": f"/me/devices/{_claims(pair['access_token'])['did']}/revoke",
            "revoke_all": "/me/devices/revoke-all",
        }[cut]
        headers = {"Authorization": f"Bearer {other['access_token']}"}
        assert (await client.post(url, headers=headers)).status_code == 204
    else:
        if cut == "secure":
            await _secure(await _user_id(email))
        assert (await _reset(client, await _request_reset(client, mail, email))).status_code == 204
        password = NEW_PASSWORD

    assert (await _login(client, email, password)).status_code == 200

    assert await _new_device_counts(email) == {0: 1, 1: 2}


async def test_rolled_back_signin_emits_nothing(client, session_mode, monkeypatch):
    email = "rolled-back@example.com"
    await _register(client, email, DEVICE)
    collector.reset()
    broken = _break_commit_after(monkeypatch, auth_api, AuditAction.login)
    reply = await _login(client, email)
    assert reply.status_code == (500 if session_mode == "prepare" else 503), reply.text
    assert broken, "the sign-in never reached its commit"
    assert await _rows(K.LOGIN_SUCCESS) == []


async def test_register_writes_the_first_session(client, session_mode):
    email = "first-session@example.com"
    await _register(client, email, DEVICE)

    [row] = await _rows(K.LOGIN_SUCCESS)

    assert (row.user_id, row.attrs) == (await _user_id(email), {"new_device": 0})
    assert row.network_hash is not None


@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
async def test_an_invitation_writes_the_first_session(
    client,
    mail,
    invite_case,  # noqa: F811
):
    collector.reset()
    proof = await _start(client, mail, invite_case)

    reply = await _verify(client, invite_case, proof)

    assert reply.is_success, reply.text
    [row] = await _rows(K.LOGIN_SUCCESS)
    assert (row.user_id, row.attrs) == (await _user_id(invite_case["email"]), {"new_device": 0})


async def test_a_refused_invitation_writes_no_first_session(
    client,
    mail,
    invite_case,  # noqa: F811
):
    collector.reset()
    proof = await _start(client, mail, invite_case)

    reply = await _verify(client, invite_case, {**proof, "code": "000000"})

    assert reply.status_code == 400, reply.text
    assert await _rows(K.LOGIN_SUCCESS) == []


async def test_a_rolled_back_registration_writes_no_first_session(client, monkeypatch):
    failure = OperationalError("COMMIT", {}, Exception("connection lost"))

    real = auth_api.security_alerts.resolve_device

    async def then_break(session, *args, **kwargs):
        resolved = await real(session, *args, **kwargs)
        monkeypatch.setattr(session, "commit", AsyncMock(side_effect=failure))
        return resolved

    monkeypatch.setattr(auth_api.security_alerts, "resolve_device", then_break)

    reply = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "never-made@example.com",
            "password": PASSWORD,
            "display_name": "T",
            "family_name": "U",
            "country": "GB",
        },
    )

    assert reply.status_code == 500, reply.text
    assert await _rows(K.LOGIN_SUCCESS) == []


async def test_a_first_session_fires_no_rule(client, session_mode):
    await _register(client, f"quiet-start-{session_mode}@example.com", DEVICE)

    assert (await tick_now()).failed_rules == ()

    async with db.SessionLocal() as session:
        assert await alerts(session) == []


# --- passkeys ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "status", "emits"),
    [
        ("authentication_error", 401, True),
        ("verifier_error", 401, True),
        ("database_fault", 401, False),
        ("socket_fault", 401, False),
        ("http_refusal", 400, False),
    ],
)
async def test_passkey_failure_network_only(
    client, memory_redis, monkeypatch, failure, status, emits
):
    await _authentication_setup(client, memory_redis)
    handle = memory_redis.auth_handle
    if failure == "authentication_error":
        handle = "0" * 32
    elif failure == "verifier_error":
        verifier = Mock(side_effect=InvalidAuthenticationResponse("bad assertion"))
        monkeypatch.setattr(passkeys, "verify_authentication_response", verifier)
    elif failure == "database_fault":
        monkeypatch.setattr(passkeys, "select", Mock(side_effect=SQLAlchemyError("store")))
    elif failure == "socket_fault":
        monkeypatch.setattr(passkeys, "select", Mock(side_effect=OSError("socket")))
    else:
        loads = Mock(side_effect=passkeys.json.JSONDecodeError("bad", "bad", 1))
        monkeypatch.setattr(
            passkeys, "json", SimpleNamespace(dumps=passkeys.json.dumps, loads=loads)
        )
    reply = await client.post(
        "/auth/passkeys/login/complete",
        json={"handle": handle, "credential": {"id": "dGVzdA"}},
    )
    assert reply.status_code == status, reply.text
    if status == 401:
        assert reply.json()["detail"] == "Could not sign in with that passkey. Try again."
    rows = await _rows(K.PASSKEY_FAILED)
    if not emits:
        assert rows == []
        return
    [row] = rows
    assert row.user_id is None and row.subject_hash is None
    assert row.network_hash is not None


@pytest.mark.parametrize(
    "refusal", [restore.RestoreReplayPendingError, restore.RestoreGateBusyError]
)
async def test_a_restore_refusal_is_the_gates_503_and_no_passkey_failure(
    client, memory_redis, monkeypatch, refusal
):
    await _authentication_setup(client, memory_redis)
    # The guarded session refuses while a replay is pending, and so would the flush below.
    observer = async_sessionmaker(db.SessionLocal.kw["bind"], expire_on_commit=False)
    if refusal is restore.RestoreReplayPendingError:
        async with observer() as session:
            session.add(
                RestoreReplay(
                    target_family_id=uuid4(),
                    generation=uuid4(),
                    state="pending",
                    checkpoint="restored",
                )
            )
            await session.commit()
    with monkeypatch.context() as patched:
        if refusal is restore.RestoreGateBusyError:
            patched.setattr(restore, "check_serving_gate", Mock(side_effect=refusal()))
        reply = await client.post(
            "/auth/passkeys/login/complete",
            json={"handle": memory_redis.auth_handle, "credential": {"id": "dGVzdA"}},
        )
    async with observer() as session:
        await session.execute(delete(RestoreReplay))
        await session.commit()

    assert reply.status_code == 503, reply.text
    assert reply.json()["detail"]["code"] == refusal.code
    assert reply.headers["retry-after"] == str(refusal.retry_after_seconds)
    assert await _rows(K.PASSKEY_FAILED) == []


# --- second factor -------------------------------------------------------------------------


async def test_twofa_wrong_code_emits_and_store_outage_does_not(client, monkeypatch):
    email = "second-factor@example.com"
    token = (await _register(client, email, DEVICE))["access_token"]
    await _enable_totp(client, token)

    wrong = await client.post(
        "/auth/2fa/verify",
        json={"challenge": await _totp_challenge(client, email), "code": "000000"},
    )
    assert wrong.status_code == 400 and wrong.json()["detail"] == "invalid code"
    [row] = await _rows(K.TWOFA_FAILED)
    assert row.user_id == await _user_id(email)
    assert row.network_hash is not None and row.count == 1

    stale = await client.post("/auth/2fa/verify", json={"challenge": "junk", "code": "000000"})
    assert stale.status_code == 400 and stale.json()["detail"] != "invalid code"

    challenge = await _totp_challenge(client, email)
    monkeypatch.setattr(auth_api, "auth_finish", AsyncMock(return_value=False))
    outage = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert outage.status_code == 503, outage.text
    assert _total(await _rows(K.TWOFA_FAILED)) == 1


# --- password reset ------------------------------------------------------------------------


async def test_reset_request_uses_the_same_user_or_hash_rule(client, mail):
    known, unknown = "reset-known@example.com", "reset-unknown@example.com"
    await _register(client, known, DEVICE)
    for email in (known, unknown):
        assert (await client.post("/auth/request-reset", json={"email": email})).status_code == 204
    rows = await _rows(K.RESET_REQUESTED)
    assert len(rows) == 2
    by_user = next(row for row in rows if row.user_id is not None)
    by_subject = next(row for row in rows if row.user_id is None)
    assert by_user.user_id == await _user_id(known) and by_user.subject_hash is None
    assert by_subject.subject_hash == pseudonym.subject_hash(unknown)


async def test_reset_request_answer_stays_uniform(client, mail):
    active, closed = "uniform-active@example.com", "uniform-closed@example.com"
    await _register(client, active, DEVICE)
    await _register(client, closed, OTHER_DEVICE)
    await _set_account(closed, is_active=False)
    replies = [
        await client.post("/auth/request-reset", json={"email": email})
        for email in (active, closed, "uniform-unknown@example.com")
    ]
    assert [(reply.status_code, reply.content) for reply in replies] == [(204, b"")] * 3
    assert _total(await _rows(K.RESET_REQUESTED)) == 3


async def test_reset_completed_in_prepare_and_in_enforce(client, mail, memory_redis, session_mode):
    email = f"reset-done-{session_mode}@example.com"
    await _register(client, email, DEVICE)
    token = await _request_reset(client, mail, email)
    # In enforce a reset link is opened into a handle, so a dead link is the open's
    # uniform 404 ``capability_unavailable``; prepare keeps the body-token route's 400.
    dead = (400, None) if session_mode == "prepare" else (404, "capability_unavailable")

    def refused(reply):  # type: ignore[no-untyped-def]
        code = None if session_mode == "prepare" else reply.json()["detail"]["code"]
        return (reply.status_code, code) == dead

    assert refused(await _reset(client, "not-a-reset-token"))
    assert await _rows(K.RESET_COMPLETED) == []
    reply = await _reset(client, token)
    assert reply.status_code == 204, reply.text
    [row] = await _rows(K.RESET_COMPLETED)
    assert row.user_id == await _user_id(email)
    assert row.subject_hash is None and row.network_hash is not None
    assert refused(await _reset(client, token))
    assert _total(await _rows(K.RESET_COMPLETED)) == 1


async def test_rolled_back_reset_emits_nothing(
    client, mail, memory_redis, session_mode, monkeypatch
):
    email = f"reset-rollback-{session_mode}@example.com"
    await _register(client, email, DEVICE)
    token = await _request_reset(client, mail, email)
    # Enforce mode writes the reset's password_change row in password_reset_hold.apply_reset_locked.
    module = auth_api if session_mode == "prepare" else password_reset_hold
    broken = _break_commit_after(monkeypatch, module, AuditAction.password_change)
    assert (await _reset(client, token)).status_code == 500
    assert broken, "the reset never reached its commit"
    assert await _rows(K.RESET_COMPLETED) == []


# --- account recovery ----------------------------------------------------------------------


async def test_recovery_used_after_commit(client, mail, session_mode, monkeypatch):
    email = f"recovery-{session_mode}@example.com"
    phrase = (await _register(client, email, DEVICE))["recovery_code"]
    body = {"email": email, "recovery_code": phrase, "new_password": NEW_PASSWORD}

    wrong = await client.post(
        "/auth/recover-account", json={**body, "recovery_code": "abandon " * 23 + "art"}
    )
    assert wrong.status_code == 400
    assert await _rows(K.RECOVERY_USED) == []

    with monkeypatch.context() as patch:
        broken = _break_commit_after(patch, auth_api, AuditAction.password_change)
        failed = await client.post("/auth/recover-account", json=body)
        assert failed.status_code == 500
        assert broken, "the recovery never reached its commit"
    assert await _rows(K.RECOVERY_USED) == []

    reply = await client.post("/auth/recover-account", json=body)
    assert reply.status_code == 204, reply.text
    [row] = await _rows(K.RECOVERY_USED)
    assert row.user_id == await _user_id(email)
    assert row.subject_hash is None and row.network_hash is not None


# --- the operator realm --------------------------------------------------------------------


async def test_operator_password_failure(client):
    await _seed()
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            reply = await browser.post(
                "/admin/auth/login", {"email": OPERATOR_EMAIL, "password": OPERATOR_WRONG}
            )
    assert reply.status_code == 401
    [row] = await _rows(K.ADMIN_LOGIN_FAILED)
    assert row.attrs == {"stage": "password"}
    assert row.category == "operator"
    assert row.user_id is None and row.subject_hash is None
    assert row.network_hash is not None and row.coarse_hash is not None


async def test_operator_factor_failure(client, monkeypatch):
    admin_id = await _seed()
    key = authenticator_for(admin_id)
    capability = await _capability(admin_id)
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.begin_signin()
            await browser.enroll(
                email=OPERATOR_EMAIL, password=OPERATOR_PASSWORD, capability=capability, key=key
            )
            await browser.begin_signin()
            stale = await browser.post(
                "/admin/auth/login", {"email": OPERATOR_EMAIL, "password": OPERATOR_PASSWORD}
            )
            assert stale.status_code == 200 and stale.json()["next"] == "factor"
            await browser.begin_signin()
            superseded = await browser.post(
                "/admin/auth/factor/complete",
                {
                    "challenge_id": stale.json()["challenge_id"],
                    "credential": key.assertion(stale.json()["options"], origin=HOSTED[1]),
                },
            )
            assert superseded.status_code == 409, superseded.text
            step = await browser.post(
                "/admin/auth/login", {"email": OPERATOR_EMAIL, "password": OPERATOR_PASSWORD}
            )
            assert step.status_code == 200 and step.json()["next"] == "factor"
            assert await _rows(K.ADMIN_LOGIN_FAILED) == []
            body = step.json()
            refused = await browser.post(
                "/admin/auth/factor/complete",
                {
                    "challenge_id": body["challenge_id"],
                    "credential": key.assertion(body["options"], origin=HOSTED[1], uv=False),
                },
            )
            assert refused.status_code == 400
            [row] = await _rows(K.ADMIN_LOGIN_FAILED)
            assert row.attrs == {"stage": "factor"}
            assert row.count == 1
            assert row.network_hash is not None and row.coarse_hash is not None
            with monkeypatch.context() as patch:
                outage = session_error(503, "session_unavailable", 5)
                patch.setattr(
                    admin_factors, "verify_operator_factor", AsyncMock(side_effect=outage)
                )
                down = await browser.post(
                    "/admin/auth/factor/complete",
                    {
                        "challenge_id": body["challenge_id"],
                        "credential": key.assertion(body["options"], origin=HOSTED[1], count=1),
                    },
                )
            assert down.status_code == 503, down.text
            assert _total(await _rows(K.ADMIN_LOGIN_FAILED)) == 1
            issued = await browser.post(
                "/admin/auth/factor/complete",
                {
                    "challenge_id": body["challenge_id"],
                    "credential": key.assertion(body["options"], origin=HOSTED[1], count=1),
                },
            )
            assert issued.status_code == 200, issued.text
    assert _total(await _rows(K.ADMIN_LOGIN_FAILED)) == 1


# --- off means off -------------------------------------------------------------------------


async def _journey(client, prefix: str) -> list[tuple[int, object]]:
    email = f"{prefix}@example.com"
    await _register(client, email, DEVICE)
    failed = await _login(client, email, WRONG)
    missing = await _login(client, f"{prefix}-missing@example.com", WRONG)
    signed_in = await _login(client, email)
    known = await client.post("/auth/request-reset", json={"email": email})
    unknown = await client.post(
        "/auth/request-reset", json={"email": f"{prefix}-missing@example.com"}
    )
    return [
        (failed.status_code, failed.json()),
        (missing.status_code, missing.json()),
        (signed_in.status_code, sorted(signed_in.json())),
        (known.status_code, known.content),
        (unknown.status_code, unknown.content),
    ]


async def test_disabled_changes_nothing(client, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    switched_off = await _journey(client, "switched-off")
    assert collector.health().buffered == 0
    assert await _rows() == []

    monkeypatch.setattr(get_settings(), "secops_enabled", True)
    switched_on = await _journey(client, "switched-on")
    assert switched_on == switched_off
    assert await _rows(K.LOGIN_FAILED) != []
