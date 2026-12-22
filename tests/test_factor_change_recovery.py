# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported fixtures.
"""A two-factor or login-key change whose answer is lost (ADR-0076): the same device fetches
its new session once more, as after a password change (tests/test_password_change_recovery.py)."""

from __future__ import annotations

import pytest

from tests.session_cases import request_id
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_factor_lifecycle import _code, _enabled_account, _factor_state, _setup, clock
from tests.test_password_change_recovery import CHANGE, _probe, _refused
from tests.test_session_enforcement_http import (
    _auth,
    _live,
    _login,
    _roomy_store_deadline,
    _user,
    enforced_mode,
    handle_store,
)

KINDS = ["enable", "reissue", "disable"]


async def _ready(client, clock, kind: str):
    """The caller's pair, another signed-in device where the account allows it, and the change."""
    email = f"{kind}-lost@example.com"
    if kind == "enable":
        pair = await _register(client, email, "recovery-device")
        other = (await _login(client, email, "other-device")).json()
        secret = await _setup(client, pair)
    else:
        pair, secret, _ = await _enabled_account(client, clock, email)
        clock.at_step(1)  # the enable spent the first step
        other = None

    async def change(change_id=CHANGE, holder=pair):
        return await client.post(
            "/auth/2fa/disable" if kind == "disable" else "/auth/2fa/enable",
            json={
                "current_password": PASSWORD,
                "code": _code(secret, clock),
                "change_id": change_id,
            },
            headers=_auth(holder["access_token"]),
        )

    return email, pair, other, change


@pytest.mark.parametrize("kind", KINDS)
async def test_the_same_device_gets_its_new_session_again(client, enforced_mode, clock, kind):
    email, pair, other, change = await _ready(client, clock, kind)
    answer = await change()
    assert answer.status_code == 200, answer.text
    state = await _factor_state(email)

    # Without the ID the old credential gets nothing.
    _refused(await _probe(client, pair["refresh_token"], None), "revoked")
    again = await _probe(client, pair["refresh_token"])
    assert again.status_code == 200, again.text
    new = answer.json()["session"]
    assert again.json()["session_id"] == new["session_id"]
    assert again.json()["refresh_token"] == new["refresh_token"]
    # One-time codes are never sent a second time, and recovery changes no factor.
    assert "recovery_codes" not in again.json()
    assert await _factor_state(email) == state
    assert (await client.get("/me", headers=_auth(again.json()["access_token"]))).status_code == 200
    user = await _user(email)
    assert [str(row.id) for row in await _live(user.id)] == [new["session_id"]]
    if other is not None:
        _refused(await _probe(client, other["refresh_token"]), "revoked")


@pytest.mark.parametrize("kind", KINDS)
async def test_a_change_the_client_gave_up_never_commits_late(client, enforced_mode, clock, kind):
    email, pair, _, change = await _ready(client, clock, kind)
    before = await _factor_state(email)
    probed = await _probe(client, pair["refresh_token"])
    assert probed.json()["session_id"] == pair["session_id"]
    late = await change()
    assert late.status_code == 409, late.text
    assert late.json()["detail"]["code"] == "change_superseded"
    # Nothing was spent either: the same code still works for a new attempt.
    assert await _factor_state(email) == before
    assert (await change(request_id(802), probed.json())).status_code == 200


async def _new_login_key(client, account, change_id: str | None = CHANGE):
    """The Secret Key step of the strict-mode route: it replaces the login record."""
    from app.security.opaque import b64u_encode, oprf_blind
    from tests.test_tno_account_support import bearer, new_credential, proof_finish, proof_start

    state = proof_start(PASSWORD, account["email"])
    blind, blinded = oprf_blind(PASSWORD)
    family = {"family_id": str(account["family_id"])}
    started = await client.post(
        "/auth/strict-tno",
        headers=bearer(account["tokens"]),
        json={
            **family,
            "rebind_blinded_element": b64u_encode(blinded),
            "rebind_ke1": b64u_encode(state.ke1),
        },
    )
    assert started.status_code == 200, started.text
    step = started.json()
    made = new_credential(
        PASSWORD,
        email=account["email"],
        user_id=account["user_id"],
        blind_scalar=blind,
        evaluated_element=step["rebind_evaluated_element"],
        server_public_key=step["rebind_server_public_key"],
        user_seeds=(account["xwing_seed"], account["ed_seed"]),
    )["body"]
    return {
        **family,
        "rebind_ceremony_id": step["rebind_ceremony_id"],
        "rebind_ke3": proof_finish(state, step["rebind_ke2"]),
        "cred_version": step["rebind_cred_version"],
        "opaque_record": made["opaque_record"],
        "wrapped_user_keys": made["wrapped_user_keys"],
        "has_secret_key": False,
        "change_id": change_id,
    }


@pytest.fixture
async def account(client, enforced_mode, monkeypatch):
    from tests.test_tno_account_support import register

    monkeypatch.setattr(enforced_mode.settings, "tno_mode", "enforce")
    return await register(client, email="login-key-lost@example.com", password=PASSWORD)


async def test_a_new_login_key_recovers_too(client, account):
    from tests.test_tno_account_support import bearer

    body = await _new_login_key(client, account)
    changed = await client.post("/auth/strict-tno", headers=bearer(account["tokens"]), json=body)
    assert changed.status_code == 200, changed.text
    again = await _probe(client, account["tokens"]["refresh_token"])
    assert again.status_code == 200, again.text
    assert again.json()["refresh_token"] == changed.json()["tokens"]["refresh_token"]


async def test_a_login_key_change_the_client_gave_up_never_commits_late(client, account):
    from tests.test_tno_account_support import bearer

    body = await _new_login_key(client, account)
    before = await _user(account["email"])
    assert (await _probe(client, account["tokens"]["refresh_token"])).status_code == 200
    late = await client.post("/auth/strict-tno", headers=bearer(account["tokens"]), json=body)
    assert late.status_code == 409, late.text
    assert late.json()["detail"]["code"] == "change_superseded"
    after = await _user(account["email"])
    assert (after.opaque_cred_version, after.opaque_record, after.token_version) == (
        before.opaque_cred_version,
        before.opaque_record,
        before.token_version,
    )


async def test_a_strict_mode_switch_that_keeps_the_session_refuses_the_id(client, account):
    """A refresh could not tell whether it was saved, so it must not carry an ID at all."""
    from tests.test_tno_account_support import bearer

    reply = await client.post(
        "/auth/strict-tno",
        headers=bearer(account["tokens"]),
        json={"family_id": str(account["family_id"]), "strict_tno": True, "change_id": CHANGE},
    )
    assert reply.status_code == 422, reply.text
