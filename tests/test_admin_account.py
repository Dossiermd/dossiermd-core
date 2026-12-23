"""An operator's own password and passkeys, over the real routes, cookies and verifiers.

Receipts come only from ``tests.operator_cases.step_up_receipt``; no receipt, session or
passkey row is seeded and no verifier is patched.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

import app.api.admin_auth as admin_auth_api
from app.models.admin_security import (
    AdminSecurityNotice,
    AdminSessionAssurance,
    AdminStepUpReceipt,
    AdminWebauthnChallenge,
    AdminWebauthnCredential,
)
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditAction, AuditLog
from app.models.auth_session import AuthSession
from app.services import admin_account, admin_factors, admin_phones
from tests.operator_cases import (
    _SIGNED_IN,
    HOSTED,
    ConsoleBrowser,
    VirtualOperatorAuthenticator,
    browser_headers,
    operator_bearer,
    operator_settings,
    step_up_headers,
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
    _with_store,
)

NEW_PASSWORD = "a fresh operator password"  # noqa: S105 - fixture value
PASSWORD_PATH = "/admin/auth/password"  # noqa: S105 - a route
CHANGE = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}


@pytest.fixture
def mail(monkeypatch):
    """Subjects and recipients of the security mail each change hands to the sender."""
    sent: list[tuple[str, str]] = []

    async def capture(to, *, subject, text, user_id=None):
        sent.append((to, subject))

    monkeypatch.setattr(admin_auth_api, "_send_security_email", capture)
    return sent


async def _browser(client, token, method, path, *, json=None, receipt=None):
    """One request from the console browser that signed ``token`` in."""
    state = _SIGNED_IN[token]
    headers = {**browser_headers(state.origin, state.epoch), **_auth(token)}
    if receipt is not None:
        headers["X-Operator-Step-Up"] = receipt
    with operator_settings(console_origin=state.origin, admin_private=state.admin_private):
        async with AsyncClient(
            transport=client._transport, base_url=state.origin, cookies=state.cookies
        ) as http:
            return await http.request(method, path, json=json, headers=headers)


async def _receipt(client, token, purpose, target, key=None) -> str:
    return (await step_up_headers(client, token, purpose, target, key))["X-Operator-Step-Up"]


async def _options(client, token, admin_id):
    receipt = await _receipt(client, token, "own_passkey_add", admin_id)
    return await _browser(client, token, "POST", "/admin/auth/passkeys/options", receipt=receipt)


async def _complete(client, token, options, key, label="Backup key"):
    return await _browser(
        client,
        token,
        "POST",
        "/admin/auth/passkeys/complete",
        json={
            "challenge_id": options["challenge_id"],
            "credential": key.registration(options["options"], origin=HOSTED[1]),
            "label": label,
        },
    )


async def _add(client, token, admin_id, seed=901, label="Backup key"):
    key = VirtualOperatorAuthenticator(seed)
    options = await _options(client, token, admin_id)
    assert options.status_code == 200, options.text
    added = await _complete(client, token, options.json(), key, label)
    assert added.status_code == 201, added.text
    return key, added.json()


async def _passkeys(client, token):
    listed = await client.get("/admin/auth/passkeys", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    return listed.json()


async def _hash(admin_id):
    return await _scalar(select(AdminUser.password_hash).where(AdminUser.id == admin_id))


async def _kinds(client, token):
    return [
        row["kind"]
        for row in (await client.get("/admin/auth/security-notices", headers=_auth(token))).json()
    ]


def _live_sessions(admin_id):
    return _count(
        AuthSession, AuthSession.admin_user_id == admin_id, AuthSession.revoked_at.is_(None)
    )


def _audited(admin_id, reason):
    return _count(
        AuditLog,
        AuditLog.action == AuditAction.admin_account_update,
        AuditLog.actor_id == str(admin_id),
        AuditLog.resource == str(admin_id),
        AuditLog.reason == reason,
    )


# --- password --------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.super_admin])
async def test_password_change_signs_out_every_session(client, mail, role):
    admin_id, elsewhere = await _signed_in(client, SUPPORT, role)
    token = await operator_bearer(client, email=SUPPORT, password=PASSWORD)
    headers = await step_up_headers(client, token, "own_password", admin_id)
    changed = await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)
    assert changed.status_code == 204, changed.text
    for bearer in (token, elsewhere):
        assert (await client.get("/admin/auth/me", headers=_auth(bearer))).status_code == 401
    assert await _scalar(_live_sessions(admin_id)) == 0
    assert await _scalar(_audited(admin_id, "own_password_change")) == 1
    assert mail[-1] == (SUPPORT, "Your DossierMD operator password was changed")
    with pytest.raises(AssertionError, match="invalid credentials"):
        await operator_bearer(client, email=SUPPORT, password=PASSWORD)
    again = await operator_bearer(client, email=SUPPORT, password=NEW_PASSWORD)
    assert (await _kinds(client, again))[:2] == ["signin", "password_change"]


@pytest.mark.asyncio
async def test_password_change_without_a_fresh_receipt_never_reaches_the_kdf(client, monkeypatch):
    admin_id, token = await _signed_in(client, ROOT)
    other_id, _ = await _signed_in(client, OTHER)

    async def forbidden(*args, **kwargs):
        raise AssertionError("password work without a passkey confirmation")

    wrong = await _receipt(client, token, "own_passkey_add", admin_id)
    monkeypatch.setattr(admin_factors, "prove_operator_password", forbidden)
    monkeypatch.setattr(admin_account, "hash_password_async", forbidden)
    before = await _hash(admin_id)
    for extra in ({}, {"X-Operator-Step-Up": "A" * 43}, {"X-Operator-Step-Up": wrong}):
        refused = await client.post(PASSWORD_PATH, json=CHANGE, headers={**_auth(token), **extra})
        assert refused.status_code == 403
        assert refused.json()["detail"] == "operator_step_up_required"
    assert await _hash(admin_id) == before
    # Nor can a receipt for this be minted against anyone else's account.
    for target in (other_id, uuid.uuid4(), "instance"):
        with pytest.raises(AssertionError, match="operator_step_up_required"):
            await step_up_headers(client, token, "own_password", target)


@pytest.mark.asyncio
async def test_wrong_current_password_spends_the_receipt_and_keeps_the_session(client, mail):
    admin_id, token = await _signed_in(client, ROOT)
    mail.clear()
    before = await _hash(admin_id)
    headers = await step_up_headers(client, token, "own_password", admin_id)
    wrong = await client.post(
        PASSWORD_PATH, json={**CHANGE, "current_password": "not the password"}, headers=headers
    )
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "current_password_invalid"
    # One confirmation buys one guess, and the session goes on.
    assert (await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)).status_code == 403
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 200
    assert await _hash(admin_id) == before
    assert mail == []


@pytest.mark.asyncio
async def test_a_refused_new_password_keeps_the_receipt(client):
    admin_id, token = await _signed_in(client, ROOT)
    headers = await step_up_headers(client, token, "own_password", admin_id)
    for new, code in (
        ("short", "password_length"),
        ("root root root", None),
        (PASSWORD, "password_unchanged"),
    ):
        refused = await client.post(
            PASSWORD_PATH, json={**CHANGE, "new_password": new}, headers=headers
        )
        assert refused.status_code == 422, (new, refused.text)
        assert refused.json()["detail"]["field"] == "new_password"
        assert code is None or refused.json()["detail"]["code"] == code
    assert (await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)).status_code == 204


@pytest.mark.asyncio
async def test_a_password_that_changed_during_the_check_wins(client, monkeypatch):
    import app.db as appdb

    admin_id, token = await _signed_in(client, ROOT)
    headers = await step_up_headers(client, token, "own_password", admin_id)
    real = admin_account.hash_password_async

    async def concurrent(password):
        async with appdb.SessionLocal() as session:
            admin = await session.get(AdminUser, admin_id)
            admin.password_hash = "set meanwhile"
            await session.commit()
        return await real(password)

    monkeypatch.setattr(admin_account, "hash_password_async", concurrent)
    refused = await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)
    assert refused.status_code == 409
    assert await _hash(admin_id) == "set meanwhile"
    assert await _scalar(_live_sessions(admin_id)) == 1


@pytest.mark.asyncio
async def test_the_directory_does_not_change_the_own_password(client):
    """The operator list never asks for the current password, so it can't set your own."""
    admin_id, token = await _signed_in(client, ROOT)
    before = await _hash(admin_id)
    refused = await client.patch(
        f"/admin/admins/{admin_id}",
        json={"password": NEW_PASSWORD},
        headers=await step_up_headers(client, token, "operator_manage", admin_id),
    )
    assert refused.status_code == 400
    assert await _hash(admin_id) == before
    other_id, _ = await _signed_in(client, OTHER)
    allowed = await client.patch(
        f"/admin/admins/{other_id}",
        json={"password": NEW_PASSWORD},
        headers=await step_up_headers(client, token, "operator_manage", other_id),
    )
    assert allowed.status_code == 200, allowed.text


# --- passkeys: list and add ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_backup_passkey_signs_in_and_keeps_existing_sessions(client, mail):
    admin_id, token = await _signed_in(client, SUPPORT, AdminRole.support)
    [first] = await _passkeys(client, token)
    assert set(first) == {"id", "kind", "label", "created_at", "last_used_at"}
    assert first["kind"] == "passkey"
    assert first["label"] == "Passkey" and first["last_used_at"]

    key, added = await _add(client, token, admin_id, label="  Blue\u00a0key 👩\u200d⚕️  ")
    assert added["label"] == "Blue\u00a0key 👩\u200d⚕️" and added["last_used_at"] is None
    assert mail[-1] == (SUPPORT, "A passkey was added to your DossierMD operator account")
    assert await _scalar(_audited(admin_id, "own_passkey_add")) == 1
    # The session that added it is still signed in, and shows the notice.
    assert [row["id"] for row in await _passkeys(client, token)] == [first["id"], added["id"]]
    assert "passkey_added" in await _kinds(client, token)

    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.signin(email=SUPPORT, password=PASSWORD, key=key, count=1)
    # The first passkey still works too.
    assert await operator_bearer(client, email=SUPPORT, password=PASSWORD)


@pytest.mark.asyncio
async def test_passkey_options_exclude_existing_keys_and_spend_the_receipt(client):
    admin_id, token = await _signed_in(client, ROOT)
    receipt = await _receipt(client, token, "own_passkey_add", admin_id)
    path = "/admin/auth/passkeys/options"
    assert (await _browser(client, token, "POST", path)).status_code == 403
    first = await _browser(client, token, "POST", path, receipt=receipt)
    assert first.status_code == 200, first.text
    options = first.json()["options"]
    held = _SIGNED_IN[token].key.credential_id
    assert [row["id"] for row in options["excludeCredentials"]] == [held]
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert (await _browser(client, token, "POST", path, receipt=receipt)).status_code == 403
    # The challenge ends with the confirmation that bought it.
    expiry = await _scalar(
        select(AdminWebauthnChallenge.expires_at).where(
            AdminWebauthnChallenge.purpose == "passkey_add"
        )
    )
    assert expiry == await _scalar(select(AdminStepUpReceipt.expires_at))


@pytest.mark.asyncio
async def test_a_passkey_challenge_is_bound_to_its_session_and_used_once(client):
    admin_id, token = await _signed_in(client, ROOT)
    second_browser = await operator_bearer(client, email=ROOT, password=PASSWORD)
    _, stranger = await _signed_in(client, OTHER)
    options = (await _options(client, token, admin_id)).json()
    key = VirtualOperatorAuthenticator(902)
    for bearer in (second_browser, stranger):
        assert (await _complete(client, bearer, options, key)).status_code in (400, 409)
    # A step-up challenge can't register a key either.
    assert (
        await _browser(
            client,
            token,
            "POST",
            "/admin/auth/step-up/complete",
            json={
                "challenge_id": options["challenge_id"],
                "credential": key.registration(options["options"], origin=HOSTED[1]),
            },
        )
    ).status_code == 400
    assert (await _complete(client, token, options, key)).status_code == 201
    replay = await _complete(client, token, options, VirtualOperatorAuthenticator(903))
    assert replay.status_code == 400
    assert len(await _passkeys(client, token)) == 2


@pytest.mark.asyncio
async def test_a_passkey_registration_needs_user_verification_and_time(client, monkeypatch):
    admin_id, token = await _signed_in(client, ROOT)
    options = (await _options(client, token, admin_id)).json()
    key = VirtualOperatorAuthenticator(904)
    unverified = await _browser(
        client,
        token,
        "POST",
        "/admin/auth/passkeys/complete",
        json={
            "challenge_id": options["challenge_id"],
            "credential": key.registration(options["options"], origin=HOSTED[1], uv=False),
            "label": "Backup",
        },
    )
    assert unverified.status_code == 400
    later = admin_auth_api._now() + timedelta(seconds=301)
    monkeypatch.setattr(admin_auth_api, "_now", lambda: later)
    assert (await _complete(client, token, options, key)).status_code == 400
    assert len(await _passkeys(client, token)) == 1


@pytest.mark.asyncio
async def test_a_passkey_already_registered_is_refused(client):
    admin_id, token = await _signed_in(client, ROOT)
    _, theirs = await _signed_in(client, OTHER)
    options = (await _options(client, token, admin_id)).json()
    taken = await _complete(client, token, options, _SIGNED_IN[theirs].key)
    assert taken.status_code == 400
    assert len(await _passkeys(client, token)) == 1


@pytest.mark.asyncio
async def test_passkeys_are_capped(client, monkeypatch):
    admin_id, token = await _signed_in(client, ROOT)
    monkeypatch.setattr(admin_account, "MAX_PASSKEYS", 2)
    pending = (await _options(client, token, admin_id)).json()
    monkeypatch.setattr(admin_account, "MAX_PASSKEYS", 1)
    # Checked when the challenge is issued and again when the passkey is stored.
    late = await _complete(client, token, pending, VirtualOperatorAuthenticator(905))
    early = await _options(client, token, admin_id)
    for refused in (late, early):
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "operator_passkey_limit"


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["", "   ", "two\nlines", "two\u2028lines", "bell\x07", "x" * 65])
async def test_passkey_names_are_short_plain_text(client, label):
    _, token = await _signed_in(client, ROOT)
    refused = await client.post(
        "/admin/auth/passkeys/complete",
        json={"challenge_id": str(uuid.uuid4()), "credential": {}, "label": label},
        headers=_auth(token),
    )
    assert refused.status_code == 422


# --- passkeys: remove ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_removing_a_passkey_needs_another_one_and_signs_out(client, mail):
    admin_id, token = await _signed_in(client, ROOT)
    key, added = await _add(client, token, admin_id)
    first = next(row for row in await _passkeys(client, token) if row["id"] != added["id"])
    path = f"/admin/auth/passkeys/{first['id']}"
    # The passkey being removed can't confirm its own removal.
    with pytest.raises(AssertionError, match="operator_factor_invalid"):
        await step_up_headers(client, token, "own_passkey_remove", first["id"])
    # A receipt for one passkey doesn't remove another.
    other = await step_up_headers(client, token, "own_passkey_remove", added["id"])
    assert (await client.delete(path, headers=other)).status_code == 403
    headers = await step_up_headers(client, token, "own_passkey_remove", first["id"], key)
    removed = await client.delete(path, headers=headers)
    assert removed.status_code == 204, removed.text
    assert (await client.get("/admin/auth/me", headers=_auth(token))).status_code == 401
    assert await _scalar(_live_sessions(admin_id)) == 0
    assert await _scalar(_count(AdminSessionAssurance)) == 0
    assert await _scalar(_audited(admin_id, "own_passkey_remove")) == 1
    assert mail[-1] == (ROOT, "A passkey was removed from your DossierMD operator account")
    kinds = _count(AdminSecurityNotice, AdminSecurityNotice.kind == "passkey_removed")
    assert await _scalar(kinds) == 1
    with operator_settings():
        async with ConsoleBrowser(client, HOSTED[1]) as browser:
            await browser.signin(email=ROOT, password=PASSWORD, key=key, count=2)


@pytest.mark.asyncio
async def test_the_last_passkey_and_other_operators_passkeys_stay(client):
    admin_id, token = await _signed_in(client, ROOT)
    _, theirs = await _signed_in(client, OTHER)
    [mine] = await _passkeys(client, token)
    [other] = await _passkeys(client, theirs)
    with pytest.raises(AssertionError, match="operator_step_up_required"):
        await step_up_headers(client, token, "own_passkey_remove", mine["id"])
    await _add(client, token, admin_id)
    with pytest.raises(AssertionError, match="operator_step_up_required"):
        await step_up_headers(client, token, "own_passkey_remove", other["id"])
    for target in (mine["id"], other["id"]):
        path = f"/admin/auth/passkeys/{target}"
        assert (await client.delete(path, headers=_auth(token))).status_code == 403
    assert await _scalar(_count(AdminWebauthnCredential)) == 3


@pytest.mark.asyncio
async def test_two_removals_never_leave_an_operator_without_a_passkey(client):
    """Each of two passkeys confirms the other's removal; the first removal voids the second."""
    admin_id, token = await _signed_in(client, ROOT)
    key, added = await _add(client, token, admin_id)
    first = next(row for row in await _passkeys(client, token) if row["id"] != added["id"])
    remove_added = await step_up_headers(client, token, "own_passkey_remove", added["id"])
    remove_first = await step_up_headers(client, token, "own_passkey_remove", first["id"], key)
    done = await client.delete(f"/admin/auth/passkeys/{added['id']}", headers=remove_added)
    assert done.status_code == 204
    late = await client.delete(f"/admin/auth/passkeys/{first['id']}", headers=remove_first)
    assert late.status_code == 401
    owned = _count(AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == admin_id)
    assert await _scalar(owned) == 1


@pytest.mark.asyncio
async def test_a_factor_reset_removes_every_passkey(client):
    _, token = await _signed_in(client, ROOT)
    other_id, theirs = await _signed_in(client, OTHER)
    await _add(client, theirs, other_id)
    reset = await client.post(
        f"/admin/admins/{other_id}/factor-reset",
        headers=await step_up_headers(client, token, "operator_factor_reset", other_id),
    )
    assert reset.status_code == 204
    owned = _count(AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == other_id)
    assert await _scalar(owned) == 0


# --- closed budgets (route-policy regression nodes) ------------------------------------------


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_password_change_budget_denies_before_effects(client):
    from tests.test_cost_admission import ScriptClient

    admin_id, token = await _signed_in(client, ROOT)
    headers = await step_up_headers(client, token, "own_password", admin_id)

    async def change():
        return await client.post(PASSWORD_PATH, json=CHANGE, headers=headers)

    before = await _hash(admin_id)
    for store, status in ((ScriptClient(result=0), 429), (None, 503)):
        assert (await _with_store(store, change)).status_code == status
    assert await _hash(admin_id) == before
    # The receipt was not spent.
    assert (await change()).status_code == 204


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_passkey_budget_denies_before_effects(client, monkeypatch):
    from tests.test_cost_admission import ScriptClient

    _, token = await _signed_in(client, ROOT)

    async def forbidden(*args, **kwargs):
        raise AssertionError("passkey work preceded admission")

    for name in ("list_passkeys", "begin_passkey_add", "complete_passkey_add", "remove_passkey"):
        monkeypatch.setattr(admin_account, name, forbidden)
    monkeypatch.setattr(admin_factors, "verify_operator_factor", forbidden)
    monkeypatch.setattr(admin_phones, "issue_phone_code", forbidden)
    body = {"challenge_id": str(uuid.uuid4()), "credential": {}, "label": "Backup"}
    for method, path, json in (
        ("GET", "/admin/auth/passkeys", None),
        ("POST", "/admin/auth/passkeys/options", None),
        ("POST", "/admin/auth/passkeys/complete", body),
        ("DELETE", f"/admin/auth/passkeys/{uuid.uuid4()}", None),
        ("POST", "/admin/auth/phone/code", None),
    ):
        for store, status in ((ScriptClient(result=0), 429), (None, 503)):

            async def call(method=method, path=path, json=json):
                return await _browser(client, token, method, path, json=json)

            assert (await _with_store(store, call)).status_code == status, path
