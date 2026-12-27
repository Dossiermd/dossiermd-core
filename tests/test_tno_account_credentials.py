"""Zero-knowledge accounts: the failure ledger, password change and re-authentication.

Before the fix a failed sign-in was charged twice (at ``/start`` and again at ``/finish``),
a correct password cleared the ledger before a pending second factor, there was no password
change outside the strict-mode endpoint, and no sensitive form could ever pass because the
account has no password hash to check.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select

import app.db as appdb
from app.models.api_key import PersonalAccessToken
from app.models.family import Family
from app.models.family_key import FamilyMemberKey
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.opaque import b64u_encode, oprf_blind, unwrap_user_private_bundle
from app.services import ratelimit
from app.services.ratelimit import auth_account_key
from tests.test_tno_account_support import (
    bearer,
    login,
    new_credential,
    password_era_custody,
    proof_finish,
    proof_start,
    reauth_proof,
    register,
    vault_grant,
)

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"
NEW_PASSWORD = "Entirely-Different-Words-88!"


def _failures(policy, email: str) -> int:
    return policy.failures.get(auth_account_key(email), {}).get("count", 0)


# --- G: one charge per sign-in attempt --------------------------------------------------------


async def test_a_wrong_password_is_charged_once_not_twice(client, memory_auth_policy):
    email = "ledger@example.com"
    await register(client, email=email, password=PASSWORD)
    assert _failures(memory_auth_policy, email) == 0

    refused, _ = await login(client, email=email, password="Not-The-Password-11!")
    assert refused.status_code == 401
    assert _failures(memory_auth_policy, email) == 1  # was 2: /start and /finish both charged

    refused, _ = await login(client, email=email, password="Still-Not-The-Password-2!")
    assert refused.status_code == 401
    assert _failures(memory_auth_policy, email) == 2

    ok, _ = await login(client, email=email, password=PASSWORD)
    assert ok.status_code == 200, ok.text
    assert _failures(memory_auth_policy, email) == 0  # a completed sign-in clears the ledger


async def test_a_start_that_is_never_finished_stays_charged(client, memory_auth_policy):
    """The start charge is what stops guessing: KE2 alone lets a guess be checked offline."""
    email = "unfinished@example.com"
    await register(client, email=email, password=PASSWORD)
    state = proof_start("A-Guess-Never-Finished-1!", email)
    started = await client.post(
        "/auth/opaque/login/start", json={"email": email, "ke1": b64u_encode(state.ke1)}
    )
    assert started.status_code == 200
    assert _failures(memory_auth_policy, email) == 1


async def test_a_correct_password_after_five_failures_is_not_refused_at_finish(
    client, memory_auth_policy
):
    """The finish stage is not gated by the delay its own start charge sets."""
    email = "delayed@example.com"
    await register(client, email=email, password=PASSWORD)
    for _ in range(4):
        refused, _ = await login(client, email=email, password="Wrong-Every-Single-Time-3!")
        assert refused.status_code == 401
    ok, _ = await login(client, email=email, password=PASSWORD)  # its start is failure five
    assert ok.status_code == 200, ok.text
    assert _failures(memory_auth_policy, email) == 0


async def test_the_ledger_survives_until_a_pending_second_factor_completes(
    client, memory_auth_policy
):
    email = "factor@example.com"
    account = await register(client, email=email, password=PASSWORD)
    await login(client, email=email, password="Wrong-Before-The-Factor-4!")
    assert _failures(memory_auth_policy, email) == 1
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.totp_enabled, user.totp_secret = True, "JBSWY3DPEHPK3PXP"
        await db.commit()

    challenged, _ = await login(client, email=email, password=PASSWORD)
    assert challenged.status_code == 200, challenged.text
    assert "access_token" not in challenged.json() or not challenged.json().get("access_token")
    # The password was right, but the factor is still owed: nothing was cleared (was 0).
    assert _failures(memory_auth_policy, email) >= 1


async def test_the_right_password_is_accepted_on_a_form_after_four_wrong_ones(
    client, memory_auth_policy
):
    """A form's request carries the KE3 of a start that already waited: the delay which that
    start's own charge set must not refuse it, or the right password never works again."""
    email = "delayed-form@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])

    async def mint(password: str):
        proof = await reauth_proof(client, account, password=password)
        return await client.post(
            "/me/api-tokens",
            headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
            json={"name": "After waiting", "current_password": "", **proof},
        )

    for _ in range(4):
        refused = await mint("Wrong-Every-Single-Time-3!")
        assert refused.status_code == 400, refused.text
    made = await mint(PASSWORD)  # its start is failure five
    assert made.status_code == 201, made.text
    assert _failures(memory_auth_policy, email) == 0

    # The same for a proof used only on the device.
    memory_auth_policy.now += 61_000  # past the per-session cap on form requests
    for _ in range(4):
        assert (await mint("Wrong-Every-Single-Time-3!")).status_code == 400
    proof = await reauth_proof(client, account)
    settled = await client.post(
        "/auth/opaque/reauth/finish",
        headers=headers,
        json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
    )
    assert settled.status_code == 204, settled.text


async def test_a_wrong_password_on_a_form_still_makes_the_next_one_wait(client, memory_auth_policy):
    email = "guessing-form@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])
    for _ in range(5):
        proof = await reauth_proof(client, account, password="Wrong-Every-Single-Time-3!")
        refused = await client.post(
            "/me/api-tokens",
            headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
            json={"name": "Guess", "current_password": "", **proof},
        )
        assert refused.status_code == 400, refused.text
    state = proof_start(PASSWORD, email)
    waiting = await client.post(
        "/auth/opaque/reauth/start", headers=headers, json={"ke1": b64u_encode(state.ke1)}
    )
    assert waiting.status_code == 429
    assert waiting.headers["Retry-After"] == "2"


# --- password change --------------------------------------------------------------------------


async def _change_password(client, account, *, current: str, new: str, tamper=None):
    email, headers = account["email"], bearer(account["tokens"])
    state = proof_start(current, email)
    blind_scalar, blinded = oprf_blind(new)
    started = await client.post(
        "/auth/opaque/change-password/start",
        headers=headers,
        json={"ke1": b64u_encode(state.ke1), "blinded_element": b64u_encode(blinded)},
    )
    assert started.status_code == 200, started.text
    start = started.json()
    credential = new_credential(
        new,
        email=email,
        user_id=account["user_id"],
        blind_scalar=blind_scalar,
        evaluated_element=start["evaluated_element"],
        server_public_key=start["server_public_key"],
        user_seeds=(account["xwing_seed"], account["ed_seed"]),
    )
    body = {
        "ceremony_id": start["ceremony_id"],
        "ke3": proof_finish(state, start["ke2"]),
        "cred_version": start["cred_version"],
        "opaque_record": credential["body"]["opaque_record"],
        "wrapped_user_keys": credential["body"]["wrapped_user_keys"],
    }
    if tamper:
        tamper(body)
    return await client.post(
        "/auth/opaque/change-password/finish", headers=headers, json=body
    ), credential


async def test_password_change_replaces_the_record_and_wraps_together(client, memory_auth_policy):
    email = "change@example.com"
    account = await register(client, email=email, password=PASSWORD)
    other, _ = await login(client, email=email, password=PASSWORD)  # a second session
    minted = await client.post(
        "/me/api-tokens",
        headers={**bearer(account["tokens"]), **vault_grant(account, "POST", "/me/api-tokens")},
        json={
            "name": "automation",
            "scopes": ["read"],
            "current_password": "",
            **await reauth_proof(client, account),
        },
    )
    assert minted.status_code == 201, minted.text
    async with appdb.SessionLocal() as db:
        before = await db.get(User, account["user_id"])
        wrap_before = bytes(
            await db.scalar(
                select(FamilyMemberKey.wrapped_vk).where(
                    FamilyMemberKey.user_id == account["user_id"]
                )
            )
        )
        version_before, kem_before = before.token_version, bytes(before.pub_user_kem)

    changed, _ = await _change_password(client, account, current=PASSWORD, new=NEW_PASSWORD)
    assert changed.status_code == 200, changed.text
    fresh = changed.json()

    async with appdb.SessionLocal() as db:
        after = await db.get(User, account["user_id"])
        assert after.opaque_cred_version == 2 and after.token_version == version_before + 1
        assert bytes(after.pub_user_kem) == kem_before  # the key pair never changes
        wrap_after = await db.scalar(
            select(FamilyMemberKey.wrapped_vk).where(FamilyMemberKey.user_id == account["user_id"])
        )
        assert bytes(wrap_after) == wrap_before  # nor does any family-key wrap
        token = await db.scalar(select(PersonalAccessToken))
        assert token.revoked_at is not None
    # Every other session ended; the caller keeps a fresh one.
    for stale in (account["tokens"], other.json()):
        assert (await client.get("/me", headers=bearer(stale))).status_code == 401
    assert (await client.get("/me", headers=bearer(fresh))).status_code == 200

    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 401
    new, muk = await login(client, email=email, password=NEW_PASSWORD)
    assert new.status_code == 200, new.text
    keys = (await client.get("/auth/vault-keys", headers=bearer(new.json()))).json()
    from app.security.opaque import b64u_decode

    xwing_seed, ed_seed = unwrap_user_private_bundle(
        muk, b64u_decode(keys["wrapped_user_keys"]), user_id_str=str(account["user_id"])
    )
    assert (xwing_seed, ed_seed) == (account["xwing_seed"], account["ed_seed"])


async def test_password_change_needs_the_current_password(client, memory_auth_policy):
    email = "change-wrong@example.com"
    account = await register(client, email=email, password=PASSWORD)
    refused, _ = await _change_password(
        client, account, current="Not-My-Current-Password-5!", new=NEW_PASSWORD
    )
    assert (
        refused.status_code == 400 and refused.json()["detail"] == "current password is incorrect"
    )
    assert _failures(memory_auth_policy, email) == 1  # once, at /start
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).opaque_cred_version == 1
    still, _ = await login(client, email=email, password=PASSWORD)
    assert still.status_code == 200


async def test_password_change_proof_is_single_use_and_version_bound(client):
    account = await register(client, email="change-replay@example.com", password=PASSWORD)

    def stale(body):
        body["cred_version"] = 3

    refused, _ = await _change_password(
        client, account, current=PASSWORD, new=NEW_PASSWORD, tamper=stale
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "stale_credential_version"
    captured = {}
    done, _ = await _change_password(
        client, account, current=PASSWORD, new=NEW_PASSWORD, tamper=captured.update
    )
    assert done.status_code == 200, done.text
    replay = await client.post(
        "/auth/opaque/change-password/finish", headers=bearer(done.json()), json=captured
    )
    assert replay.status_code == 400  # the ceremony was spent


async def test_password_change_cancels_a_waiting_reset(client, mail):
    from datetime import UTC, datetime, timedelta

    account = await register(client, email="change-hold@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        from app.services import password_reset_hold as holds

        await holds.stage_opaque_reset_locked(
            db, user, credential={"cred_version": 2}, now=datetime.now(UTC) - timedelta(hours=1)
        )
        await db.commit()
    done, _ = await _change_password(client, account, current=PASSWORD, new=NEW_PASSWORD)
    assert done.status_code == 200, done.text
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(PasswordResetHold)) is None
        assert (await db.get(User, account["user_id"])).staged_credential is None


async def test_the_legacy_change_still_refuses_and_names_the_way(client):
    account = await register(client, email="legacy-change@example.com", password=PASSWORD)
    refused = await client.post(
        "/auth/change-password",
        headers=bearer(account["tokens"]),
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "opaque_required"


# --- D: re-authentication on sensitive forms --------------------------------------------------


async def test_a_sensitive_form_passes_with_the_proof_and_not_with_a_password(
    client, memory_auth_policy
):
    email = "reauth@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])
    body = {"name": "automation", "scopes": ["read"], "current_password": PASSWORD}

    # The password itself can never pass (there is no hash): a clear code, and no charge.
    refused = await client.post(
        "/me/api-tokens",
        headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
        json=body,
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "opaque_proof_required"
    assert _failures(memory_auth_policy, email) == 0

    proof = await reauth_proof(client, account)
    assert _failures(memory_auth_policy, email) == 1  # the start is charged...
    minted = await client.post(
        "/me/api-tokens",
        headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
        json={**body, "current_password": "", **proof},
    )
    assert minted.status_code == 201, minted.text
    assert _failures(memory_auth_policy, email) == 0  # ...and a valid proof clears it

    replay = await client.post(
        "/me/api-tokens",
        headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
        json={**body, "current_password": "", **proof},
    )
    assert replay.status_code == 400  # one ceremony, one request


async def test_step_up_takes_the_proof_in_place_of_the_password(client):
    """``POST /auth/step-up`` (the recent-auth receipt for downloads and sharing) used to need
    a non-empty placeholder in ``current_password``. A zero-knowledge account now sends only
    its OPAQUE pair, once."""
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    account = await register(client, email="step-up-proof@example.com", password=PASSWORD)
    headers = bearer(account["tokens"])
    body = {"purpose": "bulk_egress", "family_id": str(account["family_id"])}

    # No credential proof at all is still a malformed request.
    assert (await client.post("/auth/step-up", headers=headers, json=body)).status_code == 422
    # Half a pair is refused by the shared owner-proof rule.
    half = await client.post(
        "/auth/step-up", headers=headers, json={**body, "opaque_ceremony_id": "a" * 32}
    )
    assert half.status_code == 422

    proof = await reauth_proof(client, account)
    granted = await client.post("/auth/step-up", headers=headers, json={**body, **proof})
    assert granted.status_code == 200, granted.text
    assert granted.json()["step_up_token"] and granted.json()["expires_at"]

    replay = await client.post("/auth/step-up", headers=headers, json={**body, **proof})
    assert replay.status_code == 400  # one ceremony, one request
    assert replay.json()["detail"]["code"] == "reauth_failed"

    wrong = await reauth_proof(client, account, password="Not-The-Password-00!")
    refused = await client.post("/auth/step-up", headers=headers, json={**body, **wrong})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reauth_failed"

    # The password itself still proves nothing on a zero-knowledge account.
    typed = await client.post(
        "/auth/step-up", headers=headers, json={**body, "current_password": PASSWORD}
    )
    assert typed.status_code == 400, typed.text


async def test_a_wrong_password_proof_is_refused_and_charged_once(client, memory_auth_policy):
    email = "reauth-wrong@example.com"
    account = await register(client, email=email, password=PASSWORD)
    proof = await reauth_proof(client, account, password="Not-The-Password-6!")
    refused = await client.post(
        "/me/api-tokens",
        headers={**bearer(account["tokens"]), **vault_grant(account, "POST", "/me/api-tokens")},
        json={"name": "x", "scopes": ["read"], "current_password": "", **proof},
    )
    assert refused.status_code == 400
    assert refused.json()["detail"] == "current password is incorrect"
    assert _failures(memory_auth_policy, email) == 1
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(PersonalAccessToken.id)) is None


async def test_another_accounts_ceremony_proves_nothing(client):
    alice = await register(client, email="reauth-a@example.com", password=PASSWORD)
    bob = await register(client, email="reauth-b@example.com", password=PASSWORD)
    proof = await reauth_proof(client, bob)  # Bob's own, valid proof
    refused = await client.post(
        "/me/api-tokens",
        headers={**bearer(alice["tokens"]), **vault_grant(alice, "POST", "/me/api-tokens")},
        json={"name": "x", "scopes": ["read"], "current_password": "", **proof},
    )
    assert refused.status_code == 400


async def test_erasing_the_family_and_closing_the_account_accept_the_proof(client):
    erase = await register(client, email="reauth-erase@example.com", password=PASSWORD)
    path = f"/families/{erase['family_id']}/erase"
    by_password = await client.post(
        path, headers=bearer(erase["tokens"]), json={"password": PASSWORD, "confirm": "DELETE"}
    )
    assert by_password.status_code == 400
    assert by_password.json()["detail"]["code"] == "opaque_proof_required"
    async with appdb.SessionLocal() as db:
        assert (await db.get(Family, erase["family_id"])).erasure_requested_at is None
    erased = await client.post(
        path,
        headers=bearer(erase["tokens"]),
        json={"password": "", "confirm": "DELETE", **await reauth_proof(client, erase)},
    )
    assert erased.status_code == 202, erased.text

    close = await register(client, email="reauth-close@example.com", password=PASSWORD)
    no_proof = await client.post(
        "/auth/close-account", headers=bearer(close["tokens"]), json={"confirm": True}
    )
    assert no_proof.status_code == 400
    closed = await client.post(
        "/auth/close-account",
        headers=bearer(close["tokens"]),
        json={"confirm": True, **await reauth_proof(client, close)},
    )
    assert closed.status_code < 300, closed.text


async def test_reauth_start_is_refused_for_a_password_account(client, monkeypatch):
    from tests.account_acceptance import valid_acceptance

    password_era_custody(monkeypatch)
    created = await client.post(
        "/auth/register",
        json={
            "email": "legacy-reauth@example.com",
            "password": "legacy correct horse battery",
            "display_name": "Legacy",
            "family_name": "Legacy Unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert created.status_code == 201, created.text
    state = proof_start("legacy correct horse battery", "legacy-reauth@example.com")
    refused = await client.post(
        "/auth/opaque/reauth/start",
        headers=bearer(created.json()),
        json={"ke1": b64u_encode(state.ke1)},
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "opaque_not_enrolled"


# --- E, F and the recovery-service path segment -----------------------------------------------


async def test_vault_epoch_has_its_own_budget(client, memory_auth_policy, monkeypatch):
    seen = []
    real = ratelimit.auth_admit

    async def spy(redis, *, purpose, **kwargs):
        seen.append(purpose)
        return await real(redis, purpose=purpose, **kwargs)

    monkeypatch.setattr("app.api.auth.auth_admit", spy)
    assert (await client.get("/auth/vault-epoch")).status_code == 200
    assert seen == ["vault_epoch"]  # was the country check's bucket
    assert ratelimit.AUTH_POLICIES["vault_epoch"].network == (120, 3600)


async def test_vault_epoch_calls_the_real_sync_and_validator_directly():
    import inspect

    from app.api import opaque_auth

    source = inspect.getsource(opaque_auth)
    assert 'getattr(EPOCH_STORE, "sync_from_khs_if_needed"' not in source
    assert 'getattr(xwing_mod, "validate_xwing_public_key"' not in source
    assert "EPOCH_STORE._keyring" not in source
    with pytest.raises(Exception) as refused:
        opaque_auth._validate_xwing_pk(b"\xff" * 1216, "pub_user_kem")
    assert getattr(refused.value, "status_code", None) == 422


async def test_a_non_uuid_hold_id_never_reaches_the_recovery_service(client, monkeypatch):
    from pydantic import SecretStr

    from app.config import get_settings
    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        get_recovery_hsm_client,
        set_recovery_hsm_client_for_tests,
    )

    calls: list[str] = []

    class Spy(RecoveryHsmClient):
        async def release_hold(self, **kwargs):
            calls.append(str(kwargs))
            raise AssertionError("the recovery service must not be called")

    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr("t" * 40))
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(Spy())
    try:
        await register(client, email="hold-id@example.com", password=PASSWORD)
        for bad in ("../../admin/keys", "not-a-uuid", "1234567890", "a" * 64):
            refused = await client.post(
                "/auth/recovery-escrow/release",
                json={"email": "hold-id@example.com", "hold_id": bad},
            )
            assert refused.status_code == 422, (bad, refused.text)
        well_formed = await client.post(
            "/auth/recovery-escrow/release",
            json={"email": "hold-id@example.com", "hold_id": str(uuid.uuid4())},
        )
        assert well_formed.status_code == 404  # no waiting hold: refused before the service
    finally:
        set_recovery_hsm_client_for_tests(previous)
    assert calls == []


async def test_a_recovery_service_refusal_is_never_echoed():
    """The live mapping (the recovery client's ``_hold_refusal``): fixed codes only."""
    import httpx

    from app.services.recovery_hsm_client import _hold_refusal

    hostile = httpx.Response(
        425,
        json={
            "detail": {
                "message": "<script>internal</script>",
                "release_at": 1_750_000_000,
                "remaining_seconds": "soon",
                "internal_host": "recovery-hsm.internal",
            }
        },
    )
    too_early = _hold_refusal(hostile)
    assert too_early is not None and too_early.status_code == 425
    assert too_early.detail == {
        "code": "recovery_hold_pending",
        "release_at": 1_750_000_000,
        "remaining_seconds": None,
    }
    garbled = _hold_refusal(httpx.Response(425, content=os.urandom(8)))
    assert garbled is not None and garbled.detail == {
        "code": "recovery_hold_pending",
        "release_at": None,
        "remaining_seconds": None,
    }
    mapped = {
        code: _hold_refusal(httpx.Response(code, json={"detail": "<b>internal</b>"}))
        for code in (403, 404, 409)
    }
    assert {exc.status_code for exc in mapped.values() if exc is not None} == {404, 409}
    assert {exc.detail["code"] for exc in mapped.values() if exc is not None} == {
        "recovery_hold_not_found",
        "recovery_hold_closed",
    }
    assert all("internal" not in str(exc.detail) for exc in mapped.values())


async def _enable_totp(user_id) -> str:
    """An enrolled authenticator app; returns a valid code for it now."""
    import time

    from app.security import totp

    secret = totp.generate_secret()
    async with appdb.SessionLocal() as db:
        row = await db.get(User, user_id)
        row.totp_enabled, row.totp_secret = True, secret
        await db.commit()
    return totp._hotp(secret, int(time.time()) // 30)


async def test_password_change_needs_the_enrolled_second_factor(client):
    """The KE3 proves the current password only: an account with an authenticator app must
    also send its code, or a stolen password (or session plus password) replaces the
    credential and the password-wrapped keys."""
    account = await register(client, email="change-factor@example.com", password=PASSWORD)
    code = await _enable_totp(account["user_id"])

    refused, _ = await _change_password(client, account, current=PASSWORD, new=NEW_PASSWORD)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "two-factor code is required"

    def wrong(body):
        body["totp_code"] = "000000" if code != "000000" else "111111"

    refused, _ = await _change_password(
        client, account, current=PASSWORD, new=NEW_PASSWORD, tamper=wrong
    )
    assert refused.status_code == 400, refused.text
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).opaque_cred_version == 1

    def right(body):
        body["totp_code"] = code

    done, _ = await _change_password(
        client, account, current=PASSWORD, new=NEW_PASSWORD, tamper=right
    )
    assert done.status_code == 200, done.text
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).opaque_cred_version == 2


async def test_password_change_after_four_failures_checks_one_factor_per_start(
    client, memory_auth_policy
):
    """The finish does not wait for its own start, and the factor is only checked once that
    start's KE3 is spent and valid: a start allows one guess of the code, never more."""
    email = "delayed-change@example.com"
    account = await register(client, email=email, password=PASSWORD)
    code = await _enable_totp(account["user_id"])
    wrong_code = "000000" if code != "000000" else "111111"
    sent: list[dict] = []

    def with_code(value):
        def tamper(body):
            body["totp_code"] = value
            sent.append(dict(body))

        return tamper

    async def change(current: str, value: str):
        return (
            await _change_password(
                client, account, current=current, new=NEW_PASSWORD, tamper=with_code(value)
            )
        )[0]

    refused = await change(PASSWORD, wrong_code)
    assert refused.json()["detail"] == "invalid two-factor code"
    assert _failures(memory_auth_policy, email) == 2  # the start and the wrong code
    # The spent ceremony cannot carry a second guess, even of the right code.
    again = await client.post(
        "/auth/opaque/change-password/finish",
        headers=bearer(account["tokens"]),
        json={**sent[-1], "totp_code": code},
    )
    assert again.status_code == 400
    assert again.json()["detail"] == "current password is incorrect"

    for _ in range(2):
        assert (await change("Wrong-Every-Single-Time-3!", code)).status_code == 400
    done = await change(PASSWORD, code)  # its start is failure five
    assert done.status_code == 200, done.text
    assert _failures(memory_auth_policy, email) == 0


async def test_the_password_alone_does_not_reset_the_count_of_wrong_codes(
    client, memory_auth_policy
):
    """With an authenticator app, a proof of the password takes back its own charge and no
    more: otherwise whoever knows the password could guess codes without ever waiting."""
    email = "half-proof@example.com"
    account = await register(client, email=email, password=PASSWORD)
    code = await _enable_totp(account["user_id"])
    headers = bearer(account["tokens"])

    def wrong(body):
        body["totp_code"] = "000000" if code != "000000" else "111111"

    refused, _ = await _change_password(
        client, account, current=PASSWORD, new=NEW_PASSWORD, tamper=wrong
    )
    assert refused.json()["detail"] == "invalid two-factor code"
    assert _failures(memory_auth_policy, email) == 2

    proof = await reauth_proof(client, account)
    settled = await client.post(
        "/auth/opaque/reauth/finish",
        headers=headers,
        json={"ceremony_id": proof["opaque_ceremony_id"], "ke3": proof["opaque_ke3"]},
    )
    assert settled.status_code == 204, settled.text
    assert _failures(memory_auth_policy, email) == 2
    # A form that asks only for the password behaves the same, even one that then refuses.
    setup = await client.post(
        "/auth/2fa/setup",
        headers=headers,
        json={"current_password": "", **await reauth_proof(client, account)},
    )
    assert setup.json()["detail"] == "two-factor auth is already enabled"
    assert _failures(memory_auth_policy, email) == 2


async def test_a_request_with_a_made_up_proof_adds_no_failure(client, memory_auth_policy):
    """It skips the wait, so it must not lengthen it: a stolen session could otherwise keep
    the owner from signing in."""
    email = "junk-proof@example.com"
    account = await register(client, email=email, password=PASSWORD)
    headers = bearer(account["tokens"])
    junk = {
        "opaque_ceremony_id": "a" * 32,
        "opaque_ke3": b64u_encode(os.urandom(32)),
    }
    refused = [
        await client.post(
            "/auth/strict-tno",
            headers=headers,
            json={
                "family_id": str(account["family_id"]),
                "strict_tno": True,
                "rebind_ceremony_id": junk["opaque_ceremony_id"],
                "rebind_ke3": junk["opaque_ke3"],
            },
        ),
        await client.post(
            "/me/api-tokens",
            headers={**headers, **vault_grant(account, "POST", "/me/api-tokens")},
            json={
                "name": "Junk",
                "current_password": "",
                "passkey_handle": "b" * 32,
                "passkey_assertion": {"id": "junk"},
                **junk,
            },
        ),
        await client.post(
            "/auth/close-account",
            headers=headers,
            json={
                "confirm": True,
                "passkey_handle": "b" * 32,
                "passkey_assertion": {"id": "junk"},
                **junk,
            },
        ),
    ]
    assert [r.status_code for r in refused] == [400, 400, 400], [r.text for r in refused]
    assert _failures(memory_auth_policy, email) == 0
