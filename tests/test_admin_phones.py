"""The operator app's phones, over the real routes, cookies and verifiers (ADR-0084).

The phone is a software key that signs what the app signs. No session, receipt, code or phone
row is seeded and no verifier is patched; only the clock of a password proof is moved back.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import delete, select, update
from webauthn.helpers import base64url_to_bytes

import app.db as appdb
from app.models.admin_security import (
    AdminEnrollmentCapability,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole
from app.models.auth_session import AuthSession
from app.services import admin_factors, admin_phones
from tests.operator_cases import (
    HOSTED,
    ConsoleBrowser,
    VirtualOperatorAuthenticator,
    authenticator_for,
    operator_bearer,
    operator_settings,
    step_up_headers,
)
from tests.test_admin_account import (
    CHANGE,
    NEW_PASSWORD,
    PASSWORD_PATH,
    _audited,
    _kinds,
    _live_sessions,
    _passkeys,
    _receipt,
    mail,  # noqa: F401 - fixture
)
from tests.test_admin_step_up import (
    OTHER,
    PASSWORD,
    ROOT,
    SUPPORT,
    _auth,
    _count,
    _scalar,
    _signed_in,
)

ORIGIN = HOSTED[1]


@pytest.fixture(autouse=True)
def _console():
    with operator_settings():
        yield


async def _execute(statement) -> None:
    async with appdb.SessionLocal() as session:
        await session.execute(statement)
        await session.commit()


async def _code(client, token, admin_id) -> str:
    headers = await step_up_headers(client, token, "own_phone_add", admin_id)
    issued = await client.post("/admin/auth/phone/code", headers=headers)
    assert issued.status_code == 200, issued.text
    assert "no-store" in issued.headers["cache-control"]
    return issued.json()["code"]


async def _pair_options(browser, code, *, email=ROOT, password=PASSWORD):
    return await browser.post(
        "/admin/auth/phone/pair/options", {"email": email, "password": password, "code": code}
    )


async def _pair_complete(browser, options, key, label="Test phone"):
    return await browser.post(
        "/admin/auth/phone/pair/complete",
        {
            "challenge_id": options["challenge_id"],
            "credential": key.registration(options["options"], origin=ORIGIN),
            "label": label,
        },
    )


async def _pair(client, token, admin_id, *, email=ROOT, seed=501):
    """Pair one phone; returns its key and its row as the API shows it."""
    key = VirtualOperatorAuthenticator(seed)
    code = await _code(client, token, admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        options = await _pair_options(browser, code, email=email)
        assert options.status_code == 200, options.text
        paired = await _pair_complete(browser, options.json(), key)
        assert paired.status_code == 201, paired.text
    return key, paired.json()


async def _answer(browser, path, challenge, key, password=None, headers=None):
    body = {
        "challenge_id": challenge["challenge_id"],
        "credential": key.assertion(challenge["options"], origin=ORIGIN, count=0),
    }
    if password is not None:
        body["password"] = password
    if headers is None:
        return await browser.post(path, body)
    from tests.operator_cases import browser_headers

    return await browser.http.post(
        path, json=body, headers={**browser_headers(ORIGIN, browser.epoch), **headers}
    )


async def _challenge(browser, key):
    await browser.begin_signin()
    return await browser.post("/admin/auth/phone/options", {"credential_id": key.credential_id})


async def _unlock(browser, key, password=None):
    challenge = await _challenge(browser, key)
    assert challenge.status_code == 200, challenge.text
    return await _answer(
        browser, "/admin/auth/factor/complete", challenge.json(), key, password=password
    )


async def _step_up(browser, token, key, purpose, target, password=None):
    from tests.operator_cases import browser_headers

    options = await browser.http.post(
        "/admin/auth/step-up/options",
        json={"purpose": purpose, "target": str(target)},
        headers={**browser_headers(ORIGIN, browser.epoch), **_auth(token)},
    )
    if options.status_code != 200:
        return options, None
    done = await _answer(
        browser,
        "/admin/auth/step-up/complete",
        options.json(),
        key,
        password=password,
        headers=_auth(token),
    )
    return done, options.json()["password_required"]


# --- pairing ---------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.super_admin])
async def test_a_paired_phone_signs_in_with_its_key_alone(client, mail, role):  # noqa: F811
    admin_id, token = await _signed_in(client, ROOT, role)
    before = await _scalar(_live_sessions(admin_id))
    key, phone = await _pair(client, token, admin_id)
    assert (phone["kind"], phone["label"]) == ("phone", "Test phone")
    # Pairing creates no session and ends none.
    assert await _scalar(_live_sessions(admin_id)) == before
    assert [row["kind"] for row in await _passkeys(client, token)] == ["passkey", "phone"]
    assert "phone_added" in await _kinds(client, token)
    assert await _scalar(_audited(admin_id, "own_phone_add")) == 1
    assert mail[-1] == (ROOT, "A phone was added to your DossierMD operator account")

    mail.clear()
    notices = len(await _kinds(client, token))
    async with ConsoleBrowser(client, ORIGIN) as browser:
        challenge = (await _challenge(browser, key)).json()
        assert challenge["password_required"] is False
        issued = await _answer(browser, "/admin/auth/factor/complete", challenge, key)
        assert issued.status_code == 200, issued.text
        again = await _answer(browser, "/admin/auth/factor/complete", challenge, key)
        assert again.status_code in (400, 409)
    me = await client.get("/admin/auth/me", headers=_auth(issued.json()["access_token"]))
    assert me.status_code == 200 and me.json()["email"] == ROOT
    # Opening the app is not worth a mail or a notice each time.
    assert mail == [] and len(await _kinds(client, token)) == notices
    assert (
        await _scalar(
            _count(
                AdminSessionAssurance, AdminSessionAssurance.credential_id == uuid.UUID(phone["id"])
            )
        )
        == 1
    )


@pytest.mark.asyncio
async def test_a_pairing_code_works_once_and_only_with_its_own_password(client):
    admin_id, token = await _signed_in(client, ROOT)
    await _signed_in(client, OTHER)
    code = await _code(client, token, admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _pair_options(browser, code, password="not it")).status_code == 401  # noqa: S106
        assert (await _pair_options(browser, code, email=OTHER)).status_code == 400
        assert (await _pair_options(browser, "A" * 43)).status_code == 400
        # It isn't an enrollment code for a passkey either.
        enroll = await browser.post(
            "/admin/auth/enrollment/options",
            {"email": ROOT, "password": PASSWORD, "enrollment_capability": code},
        )
        assert enroll.status_code == 400
        options = (await _pair_options(browser, code)).json()
        assert (
            await _pair_complete(browser, options, VirtualOperatorAuthenticator(601))
        ).status_code == 201
        assert (await _pair_options(browser, code)).status_code == 400
        assert (
            await _pair_complete(browser, options, VirtualOperatorAuthenticator(602))
        ).status_code == 400


@pytest.mark.asyncio
async def test_a_newer_code_replaces_the_last_and_codes_expire(client):
    admin_id, token = await _signed_in(client, ROOT)
    old = await _code(client, token, admin_id)
    new = await _code(client, token, admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _pair_options(browser, old)).status_code == 400
        options = (await _pair_options(browser, new)).json()
        await _execute(
            update(AdminEnrollmentCapability)
            .where(AdminEnrollmentCapability.revoked_at.is_(None))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        assert (await _pair_options(browser, new)).status_code == 400
        late = await _pair_complete(browser, options, VirtualOperatorAuthenticator(603))
        assert late.status_code == 400
    assert [row["kind"] for row in await _passkeys(client, token)] == ["passkey"]


@pytest.mark.asyncio
async def test_a_code_needs_its_own_passkey_confirmation(client):
    admin_id, token = await _signed_in(client, ROOT)
    path = "/admin/auth/phone/code"
    assert (await client.post(path, headers=_auth(token))).status_code == 403
    wrong = await step_up_headers(client, token, "own_passkey_add", admin_id)
    assert (await client.post(path, headers=wrong)).status_code == 403
    right = await step_up_headers(client, token, "own_phone_add", admin_id)
    assert (await client.post(path, headers=right)).status_code == 200
    assert (await client.post(path, headers=right)).status_code == 403


@pytest.mark.asyncio
async def test_phones_are_limited_and_do_not_count_as_passkeys(client, monkeypatch):
    monkeypatch.setattr(admin_phones, "MAX_PHONES", 1)
    admin_id, token = await _signed_in(client, ROOT)
    await _pair(client, token, admin_id)
    headers = await step_up_headers(client, token, "own_phone_add", admin_id)
    full = await client.post("/admin/auth/phone/code", headers=headers)
    assert full.status_code == 409
    assert full.json()["detail"]["code"] == "operator_phone_limit"


# --- signing in ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_password_is_asked_for_again_after_thirty_days(client, mail):  # noqa: F811
    admin_id, token = await _signed_in(client, ROOT)
    key, phone = await _pair(client, token, admin_id)
    row = AdminWebauthnCredential.id == uuid.UUID(phone["id"])
    await _execute(
        update(AdminWebauthnCredential)
        .where(row)
        .values(
            password_proved_at=admin_phones.core._utc(
                await _scalar(select(AdminWebauthnCredential.password_proved_at).where(row))
            )
            - admin_factors.PHONE_PASSWORD_AGE
        )
    )
    mail.clear()
    async with ConsoleBrowser(client, ORIGIN) as browser:
        challenge = (await _challenge(browser, key)).json()
        assert challenge["password_required"] is True
        path = "/admin/auth/factor/complete"
        missing = await _answer(browser, path, challenge, key)
        assert missing.status_code == 400
        assert missing.json()["detail"]["code"] == admin_factors.PHONE_PASSWORD_REQUIRED
        wrong = await _answer(browser, path, challenge, key, password="not it")  # noqa: S106
        assert wrong.status_code == 400
        assert wrong.json()["detail"]["code"] == "current_password_invalid"
        # The same challenge still takes the right one.
        right = await _answer(browser, path, challenge, key, password=PASSWORD)
        assert right.status_code == 200, right.text
    assert mail == [(ROOT, "New sign-in to the DossierMD operator console")]
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _unlock(browser, key)).status_code == 200


@pytest.mark.asyncio
async def test_a_password_change_asks_the_phone_for_the_new_password(client):
    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)
    headers = await step_up_headers(client, token, "own_password", admin_id)
    assert (await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)).status_code == 204
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _unlock(browser, key)).status_code == 400
        assert (await _unlock(browser, key, password=PASSWORD)).status_code == 400
        assert (await _unlock(browser, key, password=NEW_PASSWORD)).status_code == 200


@pytest.mark.asyncio
async def test_the_password_is_never_checked_without_the_phones_signature(client, monkeypatch):
    """Nobody without the phone can use its sign-in to guess the password."""
    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)

    async def forbidden(*args, **kwargs):
        raise AssertionError("password work before the signature")

    monkeypatch.setattr(admin_factors, "prove_operator_password", forbidden)
    stranger = VirtualOperatorAuthenticator(777)
    stranger.raw_id, stranger.credential_id = key.raw_id, key.credential_id
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _unlock(browser, stranger, password=PASSWORD)).status_code == 400


@pytest.mark.asyncio
async def test_an_unknown_phone_and_a_passkey_id_get_the_same_refusal(client):
    admin_id, _ = await _signed_in(client, ROOT)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        unknown = await _challenge(browser, VirtualOperatorAuthenticator(778))
        passkey = await _challenge(browser, authenticator_for(admin_id))
    assert unknown.status_code == passkey.status_code == 400
    assert unknown.json() == passkey.json()
    assert (
        await _scalar(
            _count(AdminWebauthnChallenge, AdminWebauthnChallenge.purpose == "phone_signin")
        )
        == 0
    )


@pytest.mark.asyncio
async def test_a_phone_never_answers_the_web_sign_in_nor_a_passkey_the_phones(client):
    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)
    path = "/admin/auth/factor/complete"
    async with ConsoleBrowser(client, ORIGIN) as browser:
        await browser.begin_signin()
        web = (
            await browser.post("/admin/auth/login", {"email": ROOT, "password": PASSWORD})
        ).json()
        assert key.credential_id not in str(web["options"])
        assert (await _answer(browser, path, web, key)).status_code == 400
    passkey = authenticator_for(admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        phone = (await _challenge(browser, key)).json()
        crossed = await browser.post(
            path,
            {
                "challenge_id": phone["challenge_id"],
                "credential": passkey.assertion(phone["options"], origin=ORIGIN, count=99),
            },
        )
        assert crossed.status_code == 400
        # Without the phone's own check of its owner, its key is refused as well.
        unverified = await browser.post(
            path,
            {
                "challenge_id": phone["challenge_id"],
                "credential": key.assertion(phone["options"], origin=ORIGIN, count=0, uv=False),
            },
        )
        assert unverified.status_code == 400


@pytest.mark.asyncio
async def test_two_phones_do_not_answer_for_each_other(client):
    admin_id, token = await _signed_in(client, ROOT)
    first, _ = await _pair(client, token, admin_id, seed=511)
    second, _ = await _pair(client, token, admin_id, seed=512)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        challenge = (await _challenge(browser, first)).json()
        crossed = await _answer(browser, "/admin/auth/factor/complete", challenge, second)
        assert crossed.status_code == 400


# --- confirming from a phone -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_what_a_phone_may_confirm(client):
    admin_id, token = await _signed_in(client, ROOT)
    key, phone = await _pair(client, token, admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        session = (await _unlock(browser, key)).json()["access_token"]
        for purpose, target in (
            ("security_response", "instance"),
            ("own_password", admin_id),
        ):
            done, asked = await _step_up(browser, session, key, purpose, target)
            assert (done.status_code, asked) == (200, False), (purpose, done.text)
        for purpose, target in (
            ("destructive", "instance"),
            ("operator_manage", "instance"),
            ("operator_factor_reset", uuid.uuid4()),
            ("retention_change", "instance"),
            ("audit_prune", "instance"),
            ("patient_erase", uuid.uuid4()),
        ):
            done, asked = await _step_up(browser, session, key, purpose, target)
            assert (done.status_code, asked) == (400, True), purpose
            assert done.json()["detail"]["code"] == admin_factors.PHONE_PASSWORD_REQUIRED
            wrong, _ = await _step_up(browser, session, key, purpose, target, "not it")
            assert wrong.json()["detail"]["code"] == "current_password_invalid"
            done, _ = await _step_up(browser, session, key, purpose, target, PASSWORD)
            assert done.status_code == 200, (purpose, done.text)
        for purpose, target in (
            ("own_passkey_add", admin_id),
            ("own_passkey_remove", phone["id"]),
            ("own_phone_add", admin_id),
        ):
            refused, _ = await _step_up(browser, session, key, purpose, target, PASSWORD)
            assert refused.status_code == 403, purpose
            assert refused.json()["detail"] == "operator_step_up_required"
        # A passkey can't confirm for the phone's session, nor another phone.
        options = await browser.http.post(
            "/admin/auth/step-up/options",
            json={"purpose": "destructive", "target": str(uuid.uuid4())},
            headers={**_browser_headers(browser), **_auth(session)},
        )
        crossed = await _answer(
            browser,
            "/admin/auth/step-up/complete",
            options.json(),
            authenticator_for(admin_id),
            headers=_auth(session),
        )
        assert crossed.status_code == 400


def _browser_headers(browser):
    from tests.operator_cases import browser_headers

    return browser_headers(ORIGIN, browser.epoch)


def test_every_purpose_has_a_rule_for_phones():
    """A new purpose asks for the password unless someone decides otherwise here."""
    known = admin_factors.PHONE_KEY_PURPOSES | admin_factors.PHONE_REFUSED_PURPOSES
    assert known <= set(admin_factors.STEP_UP_MIN_ROLE)
    assert not admin_factors.PHONE_KEY_PURPOSES & admin_factors.PHONE_REFUSED_PURPOSES
    assert admin_factors.phone_step_up_needs_password("a purpose nobody listed")


@pytest.mark.asyncio
async def test_a_phone_cannot_confirm_for_the_web_console(client):
    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)
    with pytest.raises(AssertionError, match="operator_factor_invalid"):
        await _receipt(client, token, "destructive", uuid.uuid4(), key)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_phone_password_budget_denies_before_the_kdf(client, monkeypatch):
    """One budget for sign-in and step-up together, spent before any password work."""
    from tests.conftest import _functional_stores

    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)
    store = _functional_stores["invitation"]
    admitted = store.eval
    asked = []
    spent = False

    async def counted(script, number, *args):
        if str(args[0]).startswith("rl:admin-phone-password:"):
            asked.append(args[0])
            if spent:
                return 0
        return await admitted(script, number, *args)

    monkeypatch.setattr(store, "eval", counted)

    async def forbidden(*args, **kwargs):
        raise AssertionError("password work preceded admission")

    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _unlock(browser, key, password=PASSWORD)).status_code == 200
        assert len(asked) == 1
        # Opening the app without a password does not touch that budget.
        session = (await _unlock(browser, key)).json()["access_token"]
        assert len(asked) == 1
        step_up, _ = await _step_up(browser, session, key, "audit_prune", "instance", PASSWORD)
        assert step_up.status_code == 200, step_up.text
        spent = True
        monkeypatch.setattr(admin_factors, "prove_operator_password", forbidden)
        denied, _ = await _step_up(browser, session, key, "audit_prune", "instance", PASSWORD)
        assert denied.status_code == 429
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _unlock(browser, key, password=PASSWORD)).status_code == 429
    assert asked == [f"rl:admin-phone-password:admin:{admin_id}"] * 4


# --- removing --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_removing_a_phone_ends_its_sessions_and_its_sign_in(client, mail):  # noqa: F811
    admin_id, token = await _signed_in(client, ROOT)
    key, phone = await _pair(client, token, admin_id)
    async with ConsoleBrowser(client, ORIGIN) as browser:
        session = (await _unlock(browser, key)).json()["access_token"]
    # The one passkey confirms it: a phone may go while a single passkey is left.
    headers = await step_up_headers(client, token, "own_passkey_remove", phone["id"])
    gone = await client.delete(f"/admin/auth/passkeys/{phone['id']}", headers=headers)
    assert gone.status_code == 204, gone.text
    assert mail[-1] == (ROOT, "A paired phone was removed from your DossierMD operator account")
    assert (await client.get("/admin/auth/me", headers=_auth(session))).status_code == 401
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _challenge(browser, key)).status_code == 400
    assert await operator_bearer(client, email=ROOT, password=PASSWORD)


@pytest.mark.asyncio
async def test_a_phone_is_not_the_passkey_that_is_left(client):
    admin_id, token = await _signed_in(client, SUPPORT, AdminRole.support)
    await _pair(client, token, admin_id, email=SUPPORT)
    [passkey, _] = await _passkeys(client, token)
    with pytest.raises(AssertionError, match="operator_step_up_required"):
        await step_up_headers(client, token, "own_passkey_remove", passkey["id"])


@pytest.mark.asyncio
async def test_a_database_restore_unpairs_every_phone(client):
    """A dump can bring back a lost phone that was removed since, even with no live session."""
    from app.services.admin_sessions import invalidate_restored_operator_auth_locked

    admin_id, token = await _signed_in(client, ROOT)
    key, _ = await _pair(client, token, admin_id)
    await _execute(update(AuthSession).values(revoked_at=datetime.now(UTC)))
    for spent in (AdminStepUpReceipt, AdminWebauthnChallenge, AdminEnrollmentCapability):
        await _execute(delete(spent))
    async with appdb.SessionLocal() as session:
        assert await invalidate_restored_operator_auth_locked(session, now=datetime.now(UTC)) == 1
    async with appdb.SessionLocal() as session:
        kinds = (await session.scalars(select(AdminWebauthnCredential.kind))).all()
        assert kinds == ["passkey"]
    async with appdb.SessionLocal() as session:
        assert await invalidate_restored_operator_auth_locked(session, now=datetime.now(UTC)) == 0
    async with ConsoleBrowser(client, ORIGIN) as browser:
        assert (await _challenge(browser, key)).status_code == 400


def test_the_app_and_this_suite_sign_the_same_messages() -> None:
    """The app's own tests build the bytes in this fixture; here they equal the suite's phone,
    whose registrations and signatures the real routes accept above."""
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/operator_phone_key_v1.json").read_text()
    )
    phone = VirtualOperatorAuthenticator(fixture["seed"])
    origin = fixture["origin"]
    assert fixture["registration"] == phone.registration(fixture["creation_options"], origin=origin)
    expected = phone.assertion(fixture["request_options"], origin=origin, count=0)
    pinned = fixture["assertion"]
    # ECDSA signatures differ each time, so this one is checked instead of compared.
    signature = pinned["response"].pop("signature")
    expected["response"].pop("signature")
    assert pinned == expected
    response = {key: base64url_to_bytes(value) for key, value in pinned["response"].items()}
    phone.private.public_key().verify(
        base64url_to_bytes(signature),
        response["authenticatorData"] + hashlib.sha256(response["clientDataJSON"]).digest(),
        ec.ECDSA(hashes.SHA256()),
    )
