"""A login with nothing to escrow keeps its reset link.

``/auth/recovery-escrow/start`` spent the reset link's mail record before it checked that the
login owns a family with an escrow wrap, so a login with nothing to escrow lost its link for
nothing (the ordinary reset then refused it). The checks that need no spend now come first.
The single-use guarantee is unchanged (``tests/test_tno_escrow_reset_hold.py``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import update

import app.db as appdb
from app.config import get_settings
from app.models.family_key import FamilyKey
from app.services.recovery_hsm_client import get_recovery_hsm_client
from tests.test_tno_account_reset import _own_keys, _reset, _reset_token
from tests.test_tno_escrow_release import escrow  # noqa: F401  (fixture)
from tests.test_tno_escrow_reset_hold import _rows, _start_body

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
async def test_nothing_to_escrow_does_not_spend_the_reset_link(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
    mode,
):
    monkeypatch.setattr(get_settings(), "session_mode", mode)
    account = await escrow.make_account(f"tno-noescrow-{mode}@example.com")
    async with appdb.SessionLocal() as s:
        await s.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == account["family_id"])
            .values(recovery_hsm_wrapped=None)
        )
        await s.commit()
    token = await _reset_token(client, mail, account["email"])

    refused = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "recovery_escrow_refused"
    assert _rows(escrow.state, account["user_id"]) == []

    # The link was not spent: the ordinary reset still takes it.
    staged, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert staged.status_code == 200, staged.text


async def test_a_hold_with_keys_that_were_just_replaced_is_ended(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    """A key change commits, and purges the family's holds, while this one is being made: it
    would carry the replaced keys for 72 hours and open nothing."""
    account = await escrow.make_account("tno-escrow-replaced@example.com")
    token = await _reset_token(client, mail, account["email"])
    recovery = get_recovery_hsm_client()
    create_hold = recovery.create_hold

    async def create_after_a_key_change(**kwargs):  # type: ignore[no-untyped-def]
        async with appdb.SessionLocal() as s:
            await s.execute(
                update(FamilyKey)
                .where(FamilyKey.family_id == account["family_id"])
                .values(recovery_hsm_wrapped=b"the copy of the new keys")
            )
            await s.commit()
        return await create_hold(**kwargs)

    monkeypatch.setattr(recovery, "create_hold", create_after_a_key_change)
    refused = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "recovery_escrow_refused"
    [hold] = _rows(escrow.state, account["user_id"])
    assert hold[1] is not None  # cancelled
