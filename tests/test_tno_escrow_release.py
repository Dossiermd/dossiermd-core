"""The 72-hour recovery escrow and the OPAQUE proof ceremonies.

* A released grant is sealed to the device that started the hold, and a release can be
  repeated (a lost answer) until the reset completes or the hold is cancelled.
* Strict mode, a demotion or a removal ends an escrow hold; release re-checks.
* A stage (reset or grant) is bound to the credential version it was made under.
* A stored ceremony holds only the SHA-256 of the expected client MAC, no session key.
* the mails say what happens and when, with a working cancel link; in production a
  hold whose "24 hours left" warning was not delivered does not release.
* A valid strict-mode rebind KE3 clears its start charge whatever happens next.
* Lows: the release is bound to the api row's recovery-service hold id; the start calls the
  recovery service before any row lock; the public recovery key gives a JSON 503 when the
  service is down; a limited valid invitation answers like an unavailable one.
"""

from __future__ import annotations

import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, update

import app.db as appdb
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.family_key import FamilyKey
from app.models.family_key_change import FamilyKeyChange
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    opaque_client_finish_login,
    opaque_client_start_login,
)
from app.security.xwing import xwing_keygen
from app.services import password_reset_hold as holds
from app.services.password_reset_hold import HeldReset, hold_placed_mail, unseal_recovery_grant
from app.services.recovery_hsm_client import (
    RecoveryHsmClient,
    get_recovery_hsm_client,
    set_recovery_hsm_client_for_tests,
)
from recovery_hsm.main import (
    RecoveryHsmState,
    create_recovery_hsm_app,
    seal_tier1_to_recovery,
    unseal_tier1_from_recovery_release,
)
from tests.test_tno_account_reset import NEW_PASSWORD, PASSWORD, _reset, _reset_token
from tests.test_tno_account_support import (
    bearer,
    login,
    reauth_proof,
    register,
    register_finish_body,
    register_start,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


@pytest.fixture
async def escrow(client, mail, monkeypatch):
    """A zero-knowledge owner with a recovery-escrow wrap, wired to an in-process recovery
    service on a controllable clock. ``start()`` opens a hold from a fresh device key."""
    clock = [1_750_000_000]
    token = secrets.token_urlsafe(40)
    # As the development stack wherever the fixture is imported (see the autouse fixture).
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)
    state = RecoveryHsmState(
        seed=os.urandom(32), service_token=token, db_path=":memory:", clock=lambda: clock[0]
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(
        RecoveryHsmClient(transport=httpx.ASGITransport(app=create_recovery_hsm_app(state)))
    )

    class Stack:
        pass

    stack = Stack()
    stack.clock, stack.state = clock, state

    async def make_account(email: str) -> dict:
        started, blind = await register_start(client, email=email, password=PASSWORD)
        start = started.json()
        body, kept = register_finish_body(start, blind, email=email, password=PASSWORD)
        body["recovery_hsm_wrapped"] = b64u_encode(
            seal_tier1_to_recovery(
                b64u_decode(start["pub_recovery"]),
                family_id=uuid.UUID(start["family_id"]),
                owner_user_id=uuid.UUID(start["user_id"]),
                email=email,
                dk_standard=kept["vk"][:32],
                priv_vault_seed=kept["pv_seed"],
            )
        )
        created = await client.post("/auth/opaque/register/finish", json=body)
        assert created.status_code == 201, created.text
        return {
            **kept,
            "email": email,
            "password": PASSWORD,
            "tokens": created.json().get("tokens") or created.json(),
            "user_id": uuid.UUID(start["user_id"]),
            "family_id": uuid.UUID(start["family_id"]),
        }

    async def start(account: dict):
        device = xwing_keygen()
        reset_token = await _reset_token(client, mail, account["email"])
        held = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": account["email"],
                "pub_client_rec": b64u_encode(device.public_key),
                "reset_token": reset_token,
            },
        )
        assert held.status_code == 201, held.text
        return device, held.json()["hold_id"]

    async def release(account: dict, hold_id: str):
        return await client.post(
            "/auth/recovery-escrow/release",
            json={"email": account["email"], "hold_id": hold_id},
        )

    stack.make_account, stack.start, stack.release = make_account, start, release
    try:
        yield stack
    finally:
        set_recovery_hsm_client_for_tests(previous)


def _hsm_hold(state: RecoveryHsmState, hold_id: str):
    return state.conn.execute(
        "SELECT cancelled_at, released_at FROM recovery_holds WHERE hold_id = ?", (hold_id,)
    ).fetchone()


# ---------------------------------------------------------------- H2


async def test_a_release_hands_only_sealed_data_and_repeats_until_the_reset(client, escrow):
    account = await escrow.make_account("tno-sealed@example.com")
    device, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600

    # Anyone who knows the address and the hold id may call this. All they get is sealed.
    first = await escrow.release(account, hold_id)
    assert first.status_code == 200, first.text
    body = first.json()
    assert set(body) == {"hold_id", "families", "sealed_recovery_grant"}
    sealed = b64u_decode(body["sealed_recovery_grant"])
    with pytest.raises(Exception):  # noqa: B017 - any other key fails the AEAD
        unseal_recovery_grant(
            sealed, xwing_keygen(), user_id=account["user_id"], hold_id=uuid.UUID(hold_id)
        )
    grant = unseal_recovery_grant(
        sealed, device, user_id=account["user_id"], hold_id=uuid.UUID(hold_id)
    )
    async with appdb.SessionLocal() as db:
        staged = (await db.get(User, account["user_id"])).staged_credential
    assert grant not in str(staged)  # stored hashed (and sealed), never in the clear

    # A lost answer: the same hold releases again, with the SAME sealed grant.
    again = await escrow.release(account, hold_id)
    assert again.status_code == 200, again.text
    assert again.json()["sealed_recovery_grant"] == body["sealed_recovery_grant"]
    dk, pv_seed = unseal_tier1_from_recovery_release(
        device,
        family_id=account["family_id"],
        hold_id=hold_id,
        sealed_bundle=b64u_decode(again.json()["families"][0]["sealed_bundle"]),
    )
    tier1 = dk + pv_seed

    finished, _, _ = await _reset(
        client,
        account,
        {"recovery_grant": grant},
        keys={str(account["family_id"]): (pv_seed, tier1)},
    )
    assert finished.status_code == 200, finished.text
    signed_in, _ = await login(client, email=account["email"], password=NEW_PASSWORD)
    assert signed_in.status_code == 200
    # Whoever finished it, a device has the keys. This login has no private keys to change them with.
    assert await _told(client, signed_in.json()) == [(str(account["family_id"]), False)]
    # Done: the recovery-service hold is deleted outright and the release answers no more.
    assert _hsm_hold(escrow.state, hold_id) is None
    assert (await escrow.release(account, hold_id)).status_code in (404, 409)


async def test_a_signed_in_cancel_says_when_the_keys_were_already_released(client, escrow):
    async def cancel(account: dict) -> bool:
        reply = await client.request(
            "DELETE",
            "/auth/reset-hold",
            headers=bearer(account["tokens"]),
            json=await reauth_proof(client, account),
        )
        assert reply.status_code == 200, reply.text
        return reply.json()["keys_released"]

    waiting = await escrow.make_account("tno-early-cancel@example.com")
    await escrow.start(waiting)
    assert await cancel(waiting) is False

    released = await escrow.make_account("tno-late-cancel@example.com")
    _, hold_id = await escrow.start(released)
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(released, hold_id)).status_code == 200
    # A page opened before the release still shows the wait: only this answer can tell it.
    assert await cancel(released) is True


async def test_a_grant_dies_when_the_owner_cancels_from_the_emailed_link(client, escrow):
    account = await escrow.make_account("tno-public-cancel@example.com")
    device, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, hold_id)
    assert released.status_code == 200
    grant = unseal_recovery_grant(
        b64u_decode(released.json()["sealed_recovery_grant"]),
        device,
        user_id=account["user_id"],
        hold_id=uuid.UUID(hold_id),
    )
    # The recovery service's own cancel (what its public link does), after the release.
    await get_recovery_hsm_client().cancel_hold(hold_id, reason="public_cancel_link")
    refused, _, _ = await _reset(client, account, {"recovery_grant": grant})
    assert refused.status_code == 400, refused.text
    assert (await escrow.release(account, hold_id)).status_code == 409


# ---------------------------------------------------------------- release bound to its hold


async def test_the_release_must_name_the_hold_the_api_row_was_opened_for(client, escrow):
    account = await escrow.make_account("tno-bound@example.com")
    _, hold_id = await escrow.start(account)
    async with appdb.SessionLocal() as db:
        row = await db.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
        )
    assert row is not None and row.hsm_hold_id == uuid.UUID(hold_id)
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, str(uuid.uuid4()))).status_code == 404
    # The api row now belongs to another recovery-service hold (another ceremony): the
    # release of this one finds no row of its own, and leaves the other row alone.
    other = uuid.uuid4()
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == account["user_id"])
            .values(hsm_hold_id=other)
        )
        await db.commit()
    stale = await escrow.release(account, hold_id)
    assert stale.status_code == 404, stale.text
    assert _hsm_hold(escrow.state, hold_id)[1] is None  # never released
    async with appdb.SessionLocal() as db:
        row = await db.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
        )
        assert row is not None and row.hsm_hold_id == other
        assert (await db.get(User, account["user_id"])).staged_credential is None


# ---------------------------------------------------------------- H3


@pytest.mark.parametrize("change", ["strict", "demoted"])
async def test_release_rechecks_the_owner_still_may_recover(client, escrow, change):
    account = await escrow.make_account(f"tno-recheck-{change}@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    async with appdb.SessionLocal() as db:
        if change == "strict":
            await db.execute(
                update(FamilyKey)
                .where(FamilyKey.family_id == account["family_id"])
                .values(strict_tno=True)
            )
        else:
            await db.execute(
                update(Membership)
                .where(Membership.user_id == account["user_id"])
                .values(role=Role.admin)
            )
        await db.commit()
    refused = await escrow.release(account, hold_id)
    assert refused.status_code == 409, refused.text
    assert "sealed_bundle" not in refused.text
    async with appdb.SessionLocal() as db:
        assert (
            await db.scalar(
                select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
            )
            is None
        )
    assert _hsm_hold(escrow.state, hold_id)[0] is not None


async def test_switching_strict_mode_on_cancels_a_waiting_escrow_hold(client, escrow):
    from tests.test_tno_opaque_auth import _opaque_rebind_proof_helper

    account = await escrow.make_account("tno-strict-on@example.com")
    _, hold_id = await escrow.start(account)
    signed_in, _ = await login(client, email=account["email"], password=PASSWORD)
    access = signed_in.json()["access_token"]
    cid, ke3 = await _opaque_rebind_proof_helper(
        client,
        access=access,
        family_id=account["family_id"],
        email=account["email"],
        password=PASSWORD,
    )
    on = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(account["family_id"]),
            "strict_tno": True,
            "rebind_ceremony_id": cid,
            "rebind_ke3": ke3,
        },
    )
    assert on.status_code == 200, on.text
    async with appdb.SessionLocal() as db:
        assert (
            await db.scalar(
                select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
            )
            is None
        )
    assert _hsm_hold(escrow.state, hold_id)[0] is not None


# ---------------------------------------------------------------- M1


async def test_a_stage_from_an_earlier_credential_version_never_applies():
    user = User(email="x@example.com", opaque_cred_version=3)
    user.staged_credential = {"kind": holds.STAGED_GRANT, "staged_cred_version": 3}
    assert holds.staged_for_current_credential(user) is not None
    user.opaque_cred_version = 4
    assert holds.staged_for_current_credential(user) is None
    user.staged_credential = {"kind": holds.STAGED_GRANT}  # unbound legacy stage
    assert holds.staged_for_current_credential(user) is None


async def test_a_credential_change_kills_a_released_grant(client, escrow):
    account = await escrow.make_account("tno-pwchange@example.com")
    device, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, hold_id)
    grant = unseal_recovery_grant(
        b64u_decode(released.json()["sealed_recovery_grant"]),
        device,
        user_id=account["user_id"],
        hold_id=uuid.UUID(hold_id),
    )
    # The credential moves on under the grant (a change that left the stage in place): the
    # grant was bound to the old version and no longer authorizes anything.
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.opaque_cred_version += 1
        await db.commit()
    refused, _, _ = await _reset(client, account, {"recovery_grant": grant})
    assert refused.status_code == 400, refused.text
    assert (await escrow.release(account, hold_id)).status_code == 404

    # And every credential change clears it outright (the shared ``cancel_hold``).
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.staged_credential = {"kind": holds.STAGED_GRANT, "staged_cred_version": 0}
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert await holds.cancel_hold(
            db, account["user_id"], reason=holds.CANCELLED_BY_PASSWORD_CHANGE
        )
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).staged_credential is None


# ---------------------------------------------------------------- M2


async def test_a_stored_ceremony_keeps_no_mac_and_no_session_key(client, monkeypatch):
    from app.api import opaque_auth

    saved: list[dict] = []
    real = opaque_auth._save_ceremony

    async def spy(redis, prefix, payload, **kw):
        saved.append(payload)
        return await real(redis, prefix, payload, **kw)

    monkeypatch.setattr(opaque_auth, "_save_ceremony", spy)
    await register(client, email="tno-ceremony@example.com", password=PASSWORD)
    state = opaque_client_start_login(PASSWORD, user_identity="tno-ceremony@example.com")
    started = await client.post(
        "/auth/opaque/login/start",
        json={"email": "tno-ceremony@example.com", "ke1": b64u_encode(state.ke1)},
    )
    assert started.status_code == 200
    ke3, _, _ = opaque_client_finish_login(state, b64u_decode(started.json()["ke2"]))
    ceremony = saved[-1]
    assert not {"expected_client_mac", "session_key", "state"} & set(ceremony)
    assert b64u_encode(ke3) not in str(ceremony)  # the MAC IS the KE3
    finished = await client.post(
        "/auth/opaque/login/finish",
        json={"ceremony_id": started.json()["ceremony_id"], "ke3": b64u_encode(ke3)},
    )
    assert finished.status_code == 200, finished.text


# ---------------------------------------------------------------- mails


async def test_the_hold_mails_say_what_happens_when_and_how_to_cancel():
    held = HeldReset(datetime(2027, 1, 4, 9, 30, tzinfo=UTC), "rescue-token-abc")
    escrow_mail = hold_placed_mail(held, escrow=True)
    assert "72-hour account recovery" in escrow_mail["subject"]
    assert "2027-01-04 09:30 UTC" in escrow_mail["text"]
    assert "encryption keys" in escrow_mail["text"]
    assert "/secure-account#token=rescue-token-abc" in escrow_mail["text"]
    reset_mail = hold_placed_mail(held)
    assert "reset is waiting" in reset_mail["subject"]
    assert "signed out" in reset_mail["text"] and "passkeys are removed" in reset_mail["text"]
    assert "/secure-account#token=rescue-token-abc" in reset_mail["text"]


async def test_the_escrow_start_mail_names_the_recovery_service_release_time(client, mail, escrow):
    account = await escrow.make_account("tno-mail@example.com")
    _, hold_id = await escrow.start(account)
    await mail.flush()
    texts = [m for m in mail.to(account["email"]) if "72-hour account recovery" in m["subject"]]
    assert texts, [m["subject"] for m in mail.to(account["email"])]
    release_at = escrow.state.conn.execute(
        "SELECT release_at FROM recovery_holds WHERE hold_id = ?", (hold_id,)
    ).fetchone()[0]
    when = datetime.fromtimestamp(int(release_at), UTC).strftime("%Y-%m-%d %H:%M UTC")
    assert when in texts[-1]["text"]
    assert "/secure-account#token=" in texts[-1]["text"]


async def test_in_production_a_hold_waits_for_its_last_warning(client, escrow, monkeypatch):
    import recovery_hsm.main as hsm_main

    account = await escrow.make_account("tno-warned@example.com")
    monkeypatch.setenv("DM_ENVIRONMENT", "production")
    delivering = [True]

    def send(to_email, subject, body):
        if not delivering[0]:
            raise hsm_main.WarningUndelivered("smtp_send_failed")

    monkeypatch.setattr(hsm_main, "_send_direct_warning", send)
    _, hold_id = await escrow.start(account)
    delivering[0] = False
    escrow.clock[0] += 73 * 3600
    hsm_main._run_tick_warnings(escrow.state)  # the "24 hours left" mail fails
    pending = await escrow.release(account, hold_id)
    assert pending.status_code == 425, pending.text
    delivering[0] = True
    assert hsm_main._run_tick_warnings(escrow.state) == 1
    assert (await escrow.release(account, hold_id)).status_code == 200


# ---------------------------------------------------------------- M7


async def test_a_valid_rebind_proof_clears_its_charge_even_when_the_request_fails(
    client, monkeypatch
):
    from app.api import opaque_auth
    from tests.test_tno_opaque_auth import _opaque_rebind_proof_helper

    account = await register(client, email="tno-m7@example.com", password=PASSWORD)
    outcomes: list[str] = []
    real = opaque_auth.auth_finish

    async def spy(redis, reservation, *, outcome):
        outcomes.append(outcome)
        return await real(redis, reservation, outcome=outcome)

    monkeypatch.setattr(opaque_auth, "auth_finish", spy)
    access = account["tokens"]["access_token"]
    cid, ke3 = await _opaque_rebind_proof_helper(
        client,
        access=access,
        family_id=account["family_id"],
        email=account["email"],
        password=PASSWORD,
    )
    # A valid KE3, then a body the handler refuses (record without its keys): 422.
    refused = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(account["family_id"]),
            "rebind_ceremony_id": cid,
            "rebind_ke3": ke3,
            "opaque_record": b64u_encode(b"\x02" + os.urandom(129)),
        },
    )
    assert refused.status_code == 422, refused.text
    assert outcomes == ["failed", "complete"]


# ---------------------------------------------------------------- lows


async def test_the_start_calls_the_recovery_service_before_any_row_lock(
    client, escrow, monkeypatch
):
    from app.api import opaque_auth

    order: list[str] = []
    real_lock = opaque_auth.lock_credential_user
    hsm = get_recovery_hsm_client()
    real_create = hsm.create_hold

    async def lock(*args, **kwargs):
        order.append("lock")
        return await real_lock(*args, **kwargs)

    async def create(**kwargs):
        order.append("hsm")
        return await real_create(**kwargs)

    monkeypatch.setattr(opaque_auth, "lock_credential_user", lock)
    monkeypatch.setattr(hsm, "create_hold", create)
    account = await escrow.make_account("tno-order@example.com")
    order.clear()
    await escrow.start(account)
    assert order == ["hsm", "lock"]


async def test_a_refused_locked_step_cancels_the_hold_it_opened(client, mail, escrow, monkeypatch):
    account = await escrow.make_account("tno-undo@example.com")

    async def refuse(*args, **kwargs):
        raise HTTPException(400, "recovery escrow unavailable")

    monkeypatch.setattr(holds, "place_hold_locked", refuse)
    reset_token = await _reset_token(client, mail, account["email"])
    failed = await client.post(
        "/auth/recovery-escrow/start",
        json={
            "email": account["email"],
            "pub_client_rec": b64u_encode(xwing_keygen().public_key),
            "reset_token": reset_token,
        },
    )
    assert failed.status_code == 400
    rows = escrow.state.conn.execute("SELECT cancelled_at FROM recovery_holds").fetchall()
    assert rows and all(row[0] is not None for row in rows)


async def test_the_public_recovery_key_is_a_json_503_when_the_service_is_down():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    settings = get_settings()
    hsm = RecoveryHsmClient(transport=httpx.MockTransport(down))
    old = settings.recovery_hsm_url, settings.recovery_hsm_token
    settings.recovery_hsm_url = "http://recovery-hsm.internal"
    settings.recovery_hsm_token = SecretStr(secrets.token_urlsafe(40))
    try:
        with pytest.raises(HTTPException) as caught:
            await hsm.get_pub_recovery()
    finally:
        settings.recovery_hsm_url, settings.recovery_hsm_token = old
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "recovery_escrow_unavailable"


async def test_a_limited_valid_invitation_answers_like_an_unavailable_one(client, monkeypatch):
    from app.api import opaque_auth
    from tests.capability_client import handle_headers
    from tests.test_tno_account_invitations import _invite, _start
    from tests.test_tno_account_support import ceremony_secret

    owner = await register(client, email="tno-inv-owner@example.com", password=PASSWORD)
    invitation = await _invite(client, owner, "tno-inv-sam@example.com", role="member")
    handle = await handle_headers(client, "invite", invitation["token"])

    async def limited(*args, **kwargs):
        raise HTTPException(429, {"code": "rate_limited"})

    monkeypatch.setattr(opaque_auth, "auth_recipient_admit", limited)
    started, _ = await _start(client, handle, password=NEW_PASSWORD, secret=ceremony_secret())
    assert started.status_code == 202, started.text
    assert set(started.json()) == {
        "status",
        "challenge_id",
        "user_id",
        "evaluated_element",
        "server_public_key",
    }


async def test_escrow_holds_expire_with_the_grant_ttl(client, escrow):
    """A grant left past its hour is refused, and the release does not hand out a stale one."""
    account = await escrow.make_account("tno-ttl@example.com")
    device, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, hold_id)
    grant = unseal_recovery_grant(
        b64u_decode(released.json()["sealed_recovery_grant"]),
        device,
        user_id=account["user_id"],
        hold_id=uuid.UUID(hold_id),
    )
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.staged_credential = {
            **user.staged_credential,
            "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        }
        await db.commit()
    refused, _, _ = await _reset(client, account, {"recovery_grant": grant})
    assert refused.status_code == 400
    assert (await escrow.release(account, hold_id)).status_code == 404


# ---------------------------------------------------------------- the lasting notice


async def _told(client, tokens: dict) -> list[tuple[str, bool]]:
    me = await client.get("/me", headers=bearer(tokens))
    assert me.status_code == 200, me.text
    return [(row["family_id"], row["can_change"]) for row in me.json()["keys_released"]]


async def _stamp(family_id) -> datetime | None:
    async with appdb.SessionLocal() as db:
        return await db.scalar(
            select(FamilyKey.recovery_released_at).where(FamilyKey.family_id == family_id)
        )


async def _set_role(account: dict, role: Role) -> None:
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(Membership)
            .where(
                Membership.user_id == account["user_id"],
                Membership.family_id == account["family_id"],
            )
            .values(role=role)
        )
        await db.commit()


async def test_the_owner_is_told_of_released_keys_through_a_cancel(client, escrow, monkeypatch):
    told: list[tuple] = []

    async def publish(_redis, user_id, resource):
        told.append((user_id, resource))

    monkeypatch.setattr("app.services.key_change.publish_user_change", publish)
    account = await escrow.make_account("tno-told@example.com")
    other = await escrow.make_account("tno-told-other@example.com")
    _, hold_id = await escrow.start(account)
    assert await _told(client, account["tokens"]) == []
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200
    first = await _stamp(account["family_id"])
    assert first is not None
    assert told == [(account["user_id"], "profile")]  # an open app reads /me again
    async with appdb.SessionLocal() as db:
        rows = await db.scalars(
            select(AuditLog.family_id).where(AuditLog.action == AuditAction.recovery_keys_released)
        )
        assert list(rows) == [account["family_id"]]

    # A repeated release (a lost answer) is the same release.
    assert (await escrow.release(account, hold_id)).status_code == 200
    assert await _stamp(account["family_id"]) == first

    for released in (True, False):  # the cancel ends the reset, not the copy
        reply = await client.request(
            "DELETE",
            "/auth/reset-hold",
            headers=bearer(account["tokens"]),
            json=await reauth_proof(client, account),
        )
        assert reply.json() == {"keys_released": released}
        assert await _told(client, account["tokens"]) == [(str(account["family_id"]), True)]
    assert await _told(client, other["tokens"]) == []

    await _set_role(account, Role.member)
    assert await _told(client, account["tokens"]) == []


async def test_keys_changed_during_the_release_are_not_reported(client, escrow, monkeypatch):
    account = await escrow.make_account("tno-told-race@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    hsm = get_recovery_hsm_client()
    real = hsm.release_hold

    async def release(**kwargs):
        out = await real(**kwargs)
        async with appdb.SessionLocal() as db:
            await db.execute(
                update(FamilyKey)
                .where(FamilyKey.family_id == account["family_id"])
                .values(key_epoch=FamilyKey.key_epoch + 1)
            )
            await db.commit()
        return out

    monkeypatch.setattr(hsm, "release_hold", release)
    assert (await escrow.release(account, hold_id)).status_code == 200
    assert await _stamp(account["family_id"]) is None


async def test_a_repeated_release_returns_only_what_was_recorded(client, escrow):
    account = await escrow.make_account("tno-told-repeat@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200
    async with appdb.SessionLocal() as db:  # as after a key change, or for a family added since
        await db.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == account["family_id"])
            .values(recovery_released_at=None)
        )
        await db.commit()
    assert (await escrow.release(account, hold_id)).status_code == 409


@pytest.mark.parametrize(
    ("status", "to_purge", "answer"), [("running", False, 503), ("done", True, 409)]
)
async def test_a_release_during_or_right_after_a_key_change_gives_nothing(
    client, escrow, status, to_purge, answer
):
    account = await escrow.make_account(f"tno-told-{status}@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    async with appdb.SessionLocal() as db:
        db.add(
            FamilyKeyChange(
                family_id=account["family_id"],
                attempt_id=uuid.uuid4(),
                requested_by=account["user_id"],
                requested_token_version=0,
                status=status,
                holds_to_purge=to_purge,
                status_at=datetime.now(UTC),
                target_epoch=2,
            )
        )
        await db.commit()
    assert (await escrow.release(account, hold_id)).status_code == answer
    assert _hsm_hold(escrow.state, hold_id)[1] is None  # nothing counts as released
