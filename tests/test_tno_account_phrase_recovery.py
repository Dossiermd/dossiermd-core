"""Zero-knowledge accounts recover with only their recovery phrase.

Before the fix ``/auth/recover-account`` refused every account whose password is never sent
(409 ``opaque_required``) and the reset ceremony needed the mailed link or a released escrow,
so an owner who had lost both password and inbox had no way back. The phrase is now a third
authority of ``/auth/opaque/reset``: checked against the wrap of a family the login owns and
was issued the phrase for, and applied at once.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

import app.db as appdb
from app.models.family_key import FamilyKey
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security import recovery as recovery_lib
from app.security.opaque import b64u_encode, oprf_blind, wrap_recovery_v4
from tests.test_tno_account_reset import NEW_PASSWORD, PASSWORD, _reset, _snapshot
from tests.test_tno_account_support import login, register

pytestmark = pytest.mark.asyncio

EMAIL = "phrase@example.com"


async def _with_phrase(client, *, disclosed: bool = False, holder: bool = True) -> tuple[dict, str]:
    """An owner whose family key is wrapped under a real phrase (sign-up sends the device's
    wrap; the test helper's is random)."""
    account = await register(client, email=EMAIL, password=PASSWORD)
    phrase = recovery_lib.generate_recovery_code()
    _, wrapped = wrap_recovery_v4(account["family_id"], phrase, account["vk"])
    async with appdb.SessionLocal() as db:
        key = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == account["family_id"]))
        key.recovery_wrapped_dek = wrapped
        key.recovery_holder_user_id = account["user_id"] if holder else None
        key.recovery_phrase_disclosed = disclosed
        await db.commit()
    return account, phrase


def _keys(account: dict) -> dict:
    """What the device rebuilds from the phrase: the family's key bundle."""
    return {str(account["family_id"]): (account["pv_seed"], account["vk"])}


async def test_an_account_recovers_with_only_its_phrase(client, mail):
    account, phrase = await _with_phrase(client)
    finished, _, _ = await _reset(
        client, account, {"recovery_phrase": phrase.upper()}, keys=_keys(account)
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["held"] is False  # applied now: no inbox to wait on
    old, _ = await login(client, email=EMAIL, password=PASSWORD)
    assert old.status_code == 401
    new, _ = await login(client, email=EMAIL, password=NEW_PASSWORD)
    assert new.status_code == 200, new.text
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        assert user.opaque_cred_version == 2
        assert await db.scalar(select(PasswordResetHold)) is None
    await mail.flush()
    assert any("recovery phrase" in m["text"] for m in mail.to(EMAIL))


async def test_a_wrong_phrase_changes_nothing(client):
    account, _ = await _with_phrase(client)
    before = await _snapshot(account["user_id"])
    refused, _, _ = await _reset(
        client,
        account,
        {"recovery_phrase": recovery_lib.generate_recovery_code()},
        keys=_keys(account),
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reset_unavailable"
    assert await _snapshot(account["user_id"]) == before


async def test_an_unknown_address_gets_the_same_refusal(client):
    account, phrase = await _with_phrase(client)
    refused, _, _ = await _reset(
        client, {**account, "email": "nobody@example.com"}, {"recovery_phrase": phrase}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reset_unavailable"


@pytest.mark.parametrize("disclosed,holder", [(True, True), (False, False)])
async def test_a_phrase_shown_to_someone_else_or_not_issued_to_this_login_cannot_reset(
    client, disclosed, holder
):
    account, phrase = await _with_phrase(client, disclosed=disclosed, holder=holder)
    refused, _, _ = await _reset(client, account, {"recovery_phrase": phrase}, keys=_keys(account))
    assert refused.status_code == 400, refused.text


async def test_a_phrase_ceremony_cannot_be_finished_with_another_authority(client):
    account, phrase = await _with_phrase(client)
    finished, _, _ = await _reset(
        client,
        account,
        {"recovery_phrase": phrase},
        keys=_keys(account),
        finish_authority={"recovery_grant": "A" * 43},
    )
    assert finished.status_code == 400, finished.text
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).opaque_cred_version == 1


async def test_the_finish_never_carries_the_phrase(client):
    account, phrase = await _with_phrase(client)
    finished, _, _ = await _reset(
        client,
        account,
        {"recovery_phrase": phrase},
        keys=_keys(account),
        finish_authority={"recovery_phrase": phrase},
    )
    assert finished.status_code == 422, finished.text


async def test_a_malformed_address_gets_the_same_refusal(client):
    _, blinded = oprf_blind(NEW_PASSWORD)
    refused = await client.post(
        "/auth/opaque/reset/start",
        json={
            "email": "alex@localhost",
            "blinded_element": b64u_encode(blinded),
            "recovery_phrase": recovery_lib.generate_recovery_code(),
        },
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "reset_unavailable"


async def test_a_phrase_reissued_after_the_start_voids_the_ceremony(client):
    account, phrase = await _with_phrase(client)

    async def reissue() -> None:
        async with appdb.SessionLocal() as db:
            key = await db.scalar(
                select(FamilyKey).where(FamilyKey.family_id == account["family_id"])
            )
            _, key.recovery_wrapped_dek = wrap_recovery_v4(
                account["family_id"], recovery_lib.generate_recovery_code(), account["vk"]
            )
            await db.commit()

    finished, _, _ = await _reset(
        client, account, {"recovery_phrase": phrase}, keys=_keys(account), between=reissue
    )
    assert finished.status_code == 400, finished.text
