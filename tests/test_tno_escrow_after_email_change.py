"""The 72-hour recovery keeps working after an email change.

The recovery service binds each family's escrow copy to its owner's sign-in address at sealing
time and refuses a hold for any other address. Before the fix, an email change left the copy
naming the old address, so a recovery started with the new one was refused with no sign of
why. Now the change marks the copy out of date (``recovery_escrow_stale`` on the vault keys),
a recovery start skips it without spending the reset link, and the owner's device seals it
again under the new address through ``POST /auth/strict-tno``.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, update

import app.db as appdb
from app.api.opaque_auth import mark_owner_escrow_stale
from app.config import get_settings
from app.models.family_key import FamilyKey
from app.models.user import User
from app.security.opaque import b64u_encode
from recovery_hsm.main import seal_tier1_to_recovery
from tests.test_tno_account_email import _rebind_body
from tests.test_tno_account_reset import PASSWORD, _reset, _reset_token
from tests.test_tno_account_support import bearer, login, sent_code
from tests.test_tno_escrow_release import escrow  # noqa: F401  (fixture)
from tests.test_tno_escrow_reset_hold import _rows, _start_body

pytestmark = pytest.mark.asyncio

OLD = "escrow-before@example.com"
NEW = "escrow-after@example.com"


async def _family_key(client, tokens, family_id) -> dict:
    keys = await client.get("/auth/vault-keys", headers=bearer(tokens))
    assert keys.status_code == 200, keys.text
    return next(fk for fk in keys.json()["family_keys"] if fk["family_id"] == str(family_id))


async def _sign_in(client, email: str) -> dict:
    signed_in, _ = await login(client, email=email, password=PASSWORD)
    assert signed_in.status_code == 200, signed_in.text
    body = signed_in.json()
    return body.get("tokens") or body


def _seal(account: dict, pub_recovery: bytes, email: str) -> str:
    return b64u_encode(
        seal_tier1_to_recovery(
            pub_recovery,
            family_id=account["family_id"],
            owner_user_id=account["user_id"],
            email=email,
            dk_standard=account["vk"][:32],
            priv_vault_seed=account["pv_seed"],
        )
    )


async def _reseal(client, escrow, tokens, account: dict, email: str):  # noqa: F811
    pub_recovery = escrow.state.keypair.public_key
    return await client.post(
        "/auth/strict-tno",
        headers=bearer(tokens),
        json={
            "family_id": str(account["family_id"]),
            "recovery_hsm_wrapped": _seal(account, pub_recovery, email),
        },
    )


async def test_recovery_with_the_new_address_works_once_the_device_reseals(
    client,
    mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account(OLD)
    assert (await _family_key(client, account["tokens"], account["family_id"]))[
        "recovery_escrow_stale"
    ] is False

    body, _ = await _rebind_body(client, account, NEW)
    changed = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert changed.status_code == 204, changed.text
    account = {**account, "email": NEW}

    tokens = await _sign_in(client, NEW)
    fk = await _family_key(client, tokens, account["family_id"])
    assert fk["recovery_escrow_active"] is True
    assert fk["recovery_escrow_stale"] is True

    # Out of date: refused before the link is spent, so the ordinary reset can still use it.
    token = await _reset_token(client, mail, NEW)
    refused = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "recovery_escrow_refused"
    assert _rows(escrow.state, account["user_id"]) == []

    # A copy sealed under the old address is not accepted as the refresh.
    stale_copy = await _reseal(client, escrow, tokens, account, OLD)
    assert stale_copy.status_code == 422, stale_copy.text

    # Out of date: the reset screen does not offer the 72-hour recovery yet.
    _, _, ceremony = await _reset(client, account, {"reset_token": token})
    assert [f["recovery_escrow"] for f in ceremony["families"]] == [False]

    resealed = await _reseal(client, escrow, tokens, account, NEW)
    assert resealed.status_code == 200, resealed.text
    assert resealed.json()["recovery_escrow_stale"] is False
    assert (await _family_key(client, tokens, account["family_id"]))[
        "recovery_escrow_stale"
    ] is False

    _, hold_id = await escrow.start(account)
    assert [row["hold_id"] for row in _rows(escrow.state, account["user_id"])] == [hold_id]


async def test_a_confirmed_email_change_marks_the_copy_out_of_date(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    account = await escrow.make_account(OLD)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    body, _ = await _rebind_body(client, account, NEW)
    started = await client.post("/auth/change-email", headers=bearer(account["tokens"]), json=body)
    assert started.status_code == 202, started.text
    # Not yet: until the code is confirmed the account still signs in with the old address.
    assert (await _family_key(client, account["tokens"], account["family_id"]))[
        "recovery_escrow_stale"
    ] is False

    await mail.flush()
    confirmed = await client.post(
        "/auth/email/confirm",
        headers=bearer(account["tokens"]),
        json={"code": sent_code(mail, NEW)},
    )
    assert confirmed.status_code == 204, confirmed.text
    tokens = await _sign_in(client, NEW)
    assert (await _family_key(client, tokens, account["family_id"]))[
        "recovery_escrow_stale"
    ] is True


async def test_a_copy_another_owner_sealed_is_left_alone(
    client,
    escrow,  # noqa: F811
):
    """An owner's email change says nothing about a copy a co-owner sealed: it names the
    co-owner and their address, so it stays usable and is not offered to this owner to reseal."""
    account = await escrow.make_account(OLD)
    other_owner = uuid.uuid4()
    async with appdb.SessionLocal() as db:
        db.add(User(id=other_owner, email="other-owner@example.com", display_name="Other"))
        await db.flush()
        await db.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == account["family_id"])
            .values(recovery_escrow_owner_id=other_owner)
        )
        await mark_owner_escrow_stale(db, account["user_id"])
        await db.commit()
        stale = await db.scalar(
            select(FamilyKey.recovery_escrow_stale).where(
                FamilyKey.family_id == account["family_id"]
            )
        )
    assert stale is False
