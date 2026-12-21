"""Zero-knowledge accounts change their sign-in address.

The OPAQUE record proves the address together with the password, so a change rebuilds the
record on the device under the new address (``ChangeEmailRequest.opaque_rebind``). Before the
fix the route refused every such account with 409 ``opaque_rebind_required``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app.models.audit import AuditAction, AuditLog
from app.models.email_challenge import EmailChallenge
from app.models.user import User
from app.security.opaque import b64u_encode, oprf_blind, unwrap_user_private_bundle
from app.services import password_reset_hold as holds
from tests.test_tno_account_support import (
    bearer,
    login,
    new_credential,
    proof_finish,
    proof_start,
    reauth_proof,
    register,
    sent_code,
)

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"
OLD = "before@example.com"
NEW = "after@example.com"


async def _rebind_body(
    client, account: dict[str, Any], new_email: str, *, password: str = PASSWORD
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The change-email body a device sends: a proof of the current password, and the record
    rebuilt under the new address from the next-version OPRF evaluation."""
    state = proof_start(password, account["email"])
    blind_scalar, blinded = oprf_blind(PASSWORD)
    started = await client.post(
        "/auth/opaque/reauth/start",
        headers=bearer(account["tokens"]),
        json={"ke1": b64u_encode(state.ke1), "blinded_element": b64u_encode(blinded)},
    )
    assert started.status_code == 200, started.text
    start = started.json()
    credential = new_credential(
        PASSWORD,
        email=new_email,
        user_id=account["user_id"],
        blind_scalar=blind_scalar,
        evaluated_element=start["evaluated_element"],
        server_public_key=start["server_public_key"],
        user_seeds=(account["xwing_seed"], account["ed_seed"]),
    )
    body = {
        "new_email": new_email,
        "current_password": "",
        "opaque_ceremony_id": start["ceremony_id"],
        "opaque_ke3": proof_finish(state, start["ke2"]),
        "opaque_rebind": {
            "cred_version": start["cred_version"],
            "opaque_record": credential["body"]["opaque_record"],
            "wrapped_user_keys": credential["body"]["wrapped_user_keys"],
        },
    }
    return body, credential


async def _assert_signs_in_only_with(client, account, email: str, old: str) -> None:
    signed_in, muk = await login(client, email=email, password=PASSWORD)
    assert signed_in.status_code == 200, signed_in.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        assert user.email == email and user.opaque_cred_version == 2
        # The same key pair, now wrapped under the key the new record derives.
        xwing_seed, ed_seed = unwrap_user_private_bundle(
            muk, bytes(user.wrapped_user_keys), user_id_str=str(account["user_id"])
        )
    assert (xwing_seed, ed_seed) == (account["xwing_seed"], account["ed_seed"])
    refused = await client.post(
        "/auth/opaque/login/start",
        json={"email": old, "ke1": b64u_encode(proof_start(PASSWORD, old).ke1)},
    )
    # The old address no longer names an account (a dummy ceremony, which can never finish).
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(User).where(User.email == old)) is None
    assert refused.status_code == 200


async def test_an_account_changes_its_email_and_signs_in_with_the_new_one(client, mail):
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, NEW)
    changed = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert changed.status_code == 204, changed.text
    await _assert_signs_in_only_with(client, account, NEW, OLD)


async def test_an_email_change_ends_a_released_recovery_grant_through_the_hold(client, mail):
    # The rebind leaves the stage to cancel_hold, which ends the grant's recovery-service hold
    # and audits it, as a password change does.
    account = await register(client, email=OLD, password=PASSWORD)
    hold_id = str(uuid.uuid4())
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.staged_credential = {"kind": holds.STAGED_GRANT, "hsm_hold_id": hold_id}
        await db.commit()
    body, _ = await _rebind_body(client, account, NEW)
    changed = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert changed.status_code == 204, changed.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        assert user.staged_credential is None
        cancelled = await db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == AuditAction.password_reset_hold_cancelled,
                AuditLog.reason == holds.CANCELLED_BY_EMAIL_CHANGE,
            )
        )
        assert cancelled == 1


async def test_a_confirmed_change_switches_the_record_with_the_address(client, mail, monkeypatch):
    from app.config import get_settings

    account = await register(client, email=OLD, password=PASSWORD)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    body, _ = await _rebind_body(client, account, NEW)
    headers = bearer(account["tokens"])
    started = await client.post("/auth/change-email", headers=headers, json=body)
    assert started.status_code == 202, started.text
    async with appdb.SessionLocal() as db:  # nothing changes until the new address is proved
        user = await db.get(User, account["user_id"])
        assert user.email == OLD and user.opaque_cred_version == 1
    await mail.flush()
    confirmed = await client.post(
        "/auth/email/confirm", headers=headers, json={"code": sent_code(mail, NEW)}
    )
    assert confirmed.status_code == 204, confirmed.text
    await _assert_signs_in_only_with(client, account, NEW, OLD)


async def test_a_password_change_before_the_confirmation_voids_the_rebind(
    client, mail, monkeypatch
):
    """The stored record was built for version 2; after the change it is stale, so the code
    no longer applies (else it would put back a record for the old password)."""
    from app.config import get_settings

    account = await register(client, email=OLD, password=PASSWORD)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    body, _ = await _rebind_body(client, account, NEW)
    started = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert started.status_code == 202, started.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.opaque_cred_version = 2  # as a password change elsewhere would
        await db.commit()
        challenge = await db.scalar(select(EmailChallenge))
        assert challenge.payload["opaque_rebind"]["cred_version"] == 2
    await mail.flush()
    confirmed = await client.post(
        "/auth/email/confirm",
        headers=bearer(account["tokens"]),
        json={"code": sent_code(mail, NEW)},
    )
    assert confirmed.status_code in (400, 401), confirmed.text
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).email == OLD


async def test_without_a_rebind_the_change_is_refused_and_names_the_way(client):
    account = await register(client, email=OLD, password=PASSWORD)
    refused = await client.post(
        "/auth/change-email",
        headers=bearer(account["tokens"]),
        json={"new_email": NEW, "current_password": "", **await reauth_proof(client, account)},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "opaque_rebind_required"


async def test_a_rebind_needs_the_password_proof(client):
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, NEW)
    del body["opaque_ceremony_id"], body["opaque_ke3"]
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "opaque_proof_required"


async def test_a_ceremony_without_its_ke3_is_refused(client):
    # A second factor never stands in for the password the new record replaces.
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, NEW)
    del body["opaque_ke3"]
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 422, refused.text


async def test_a_rebind_for_an_address_the_server_would_respell_is_refused(client):
    # "josé" with a combining accent is stored in NFC: a record built for the decomposed
    # spelling could never sign in with the stored address.
    decomposed = "jose\u0301@example.com"
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, decomposed)
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 422, refused.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        assert user.email == OLD and user.opaque_cred_version == 1


async def test_the_refusal_names_the_address_as_it_would_be_saved(client):
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, "user@xn--bcher-kva.de")
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 422, refused.text
    assert "user@bücher.de" in refused.text


async def test_a_wrong_password_changes_nothing(client):
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, NEW, password="Not-The-Password-11!")
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 400, refused.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        assert user.email == OLD and user.opaque_cred_version == 1


async def test_a_stale_rebind_is_refused(client):
    account = await register(client, email=OLD, password=PASSWORD)
    body, _ = await _rebind_body(client, account, NEW)
    body["opaque_rebind"]["cred_version"] = 3
    refused = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "stale_credential_version"
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).email == OLD
