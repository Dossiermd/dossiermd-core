"""The 72-hour recovery escrow and the reset hold.

1. One reset link starts escrow at most once, in every session mode (and two concurrent
   starts with one link open one recovery-service hold); the recovery service never lets a new
   hold silently replace a RELEASED one.
2. A start that replaces an earlier waiting request says so in both mails.
3. ``/auth/recovery-escrow/release`` answers an unknown address exactly like a known one.
4. The recovery service purges finished holds on a clock, deletes a hold when the reset it
   released for completes, and family erasure removes that family's bundle from every hold.
5. The grant's liveness check is a status read that touches no key material.
6. That status read is the last await before the reset's locks.
7. Account rescue calls the recovery service before taking the account lock.
8. A stage from before the version stamp applies when the credential provably did not change,
   and is otherwise cancelled with a mail (never silently).
9. Strict mode verifies the rebind proof before taking any lock.
10. Strict mode cancels only escrow state, never a reset-link hold.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update

import app.db as appdb
from app.config import get_settings
from app.models.erasure import ErasureSideEffect
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.opaque import b64u_decode, b64u_encode
from app.security.xwing import xwing_keygen
from app.services import password_reset_hold as holds
from app.services.password_reset_hold import unseal_recovery_grant
from app.services.recovery_hsm_client import get_recovery_hsm_client
from app.services.security_mail import hold_placed_mail
from recovery_hsm import main as hsm_main
from recovery_hsm.main import seal_tier1_to_recovery, unseal_tier1_from_recovery_release
from tests.test_tno_account_reset import (
    NEW_PASSWORD,
    PASSWORD,
    _backdate_hold,
    _own_keys,
    _release_due,
    _reset,
    _reset_token,
)
from tests.test_tno_account_support import login, register
from tests.test_tno_escrow_release import _hsm_hold, escrow  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


@pytest.fixture
def roomy_mail(monkeypatch, memory_auth_policy):
    """Lets a second reset mail go to one address (the access-mail coalescing window and the
    one-link-a-minute rule): a test that needs a second, distinct link would otherwise be
    handed the last (spent) one again by the mailbox helper."""
    import app.api.auth as auth_api
    from app.services import email_budgets

    reserve = auth_api.reserve_auth_email

    async def uncoalesced(intent, **kwargs):
        store = email_budgets._console_store
        store.values = {k: v for k, v in store.values.items() if not k.endswith(":coalesce")}
        memory_auth_policy.advance(61)
        return await reserve(intent, **kwargs)

    monkeypatch.setattr(auth_api, "reserve_auth_email", uncoalesced)


def _start_body(account: dict, token: str, device=None) -> dict:
    return {
        "email": account["email"],
        "pub_client_rec": b64u_encode((device or xwing_keygen()).public_key),
        "reset_token": token,
    }


def _rows(state, user_id) -> list:
    return state.conn.execute(
        "SELECT hold_id, cancelled_at, released_at FROM recovery_holds WHERE user_id = ?",
        (str(user_id),),
    ).fetchall()


async def _released_grant(client, escrow, account) -> tuple[str, str, object]:  # noqa: F811
    device, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, hold_id)
    assert released.status_code == 200, released.text
    grant = unseal_recovery_grant(
        b64u_decode(released.json()["sealed_recovery_grant"]),
        device,
        user_id=account["user_id"],
        hold_id=uuid.UUID(hold_id),
    )
    return hold_id, grant, (device, released.json())


# ---------------------------------------------------------------- 1


async def test_reset_link_starts_escrow_only_once(client, mail, escrow):  # noqa: F811
    """The reviewed PoC: a replayed link (the attacker's own device key) is refused."""
    account = await escrow.make_account("poc-reuse@example.com")
    token = await _reset_token(client, mail, account["email"])

    async def start(dev):
        return await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": account["email"],
                "pub_client_rec": b64u_encode(dev.public_key),
                "reset_token": token,
            },
        )

    first = await start(xwing_keygen())
    assert first.status_code == 201, first.text
    second = await start(xwing_keygen())  # attacker replays the same link, own device key
    assert second.status_code == 400, (
        f"reused reset link started a second escrow hold: {second.status_code} {second.text}"
    )
    # Only the owner's hold exists, and it is still open.
    rows = _rows(escrow.state, account["user_id"])
    assert len(rows) == 1 and rows[0]["cancelled_at"] is None


async def test_a_link_spent_on_escrow_cannot_then_start_a_reset(
    client,
    mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account("tno-cross@example.com")
    token = await _reset_token(client, mail, account["email"])
    assert (
        await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    ).status_code == 201
    refused, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert refused.status_code == 400, refused.text


async def test_a_link_spent_on_a_reset_cannot_then_start_escrow(
    client,
    mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account("tno-cross2@example.com")
    token = await _reset_token(client, mail, account["email"])
    staged, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert staged.status_code == 200, staged.text
    again = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert again.status_code == 400, again.text
    assert _rows(escrow.state, account["user_id"]) == []


async def test_two_concurrent_starts_with_one_link_open_one_hold(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    account = await escrow.make_account("tno-concurrent@example.com")
    token = await _reset_token(client, mail, account["email"])
    hsm = get_recovery_hsm_client()
    real_create, created = hsm.create_hold, []

    async def counting(**kwargs):
        created.append(1)
        return await real_create(**kwargs)

    monkeypatch.setattr(hsm, "create_hold", counting)
    a, b = await asyncio.gather(
        client.post("/auth/recovery-escrow/start", json=_start_body(account, token)),
        client.post("/auth/recovery-escrow/start", json=_start_body(account, token)),
    )
    assert sorted([a.status_code, b.status_code]) == [201, 400], (a.text, b.text)
    assert len(created) == 1  # the loser never reached the recovery service
    assert len(_rows(escrow.state, account["user_id"])) == 1


async def test_the_recovery_service_keeps_a_released_hold_unless_told(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-released-kept@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200
    hsm = get_recovery_hsm_client()
    families = [
        (
            account["family_id"],
            seal_tier1_to_recovery(
                escrow.state.keypair.public_key,
                family_id=account["family_id"],
                owner_user_id=account["user_id"],
                email=account["email"],
                dk_standard=account["vk"][:32],
                priv_vault_seed=account["pv_seed"],
            ),
        )
    ]
    kwargs = {
        "user_id": account["user_id"],
        "email": account["email"],
        "pub_client_rec": xwing_keygen().public_key,
        "families": families,
    }
    with pytest.raises(httpx.HTTPStatusError) as refused:
        await hsm.create_hold(**kwargs)
    assert refused.value.response.status_code == 409
    assert _hsm_hold(escrow.state, hold_id)[0] is None  # the released hold stays open
    assert len(_rows(escrow.state, account["user_id"])) == 1
    # Naming another hold does not unlock it either.
    with pytest.raises(httpx.HTTPStatusError) as other:
        await hsm.create_hold(**kwargs, supersede_released_hold_id=uuid.uuid4())
    assert other.value.response.status_code == 409
    assert _hsm_hold(escrow.state, hold_id)[0] is None
    await hsm.create_hold(**kwargs, supersede_released_hold_id=uuid.UUID(hold_id))
    assert _hsm_hold(escrow.state, hold_id)[0] is not None


async def test_a_hold_released_between_the_api_read_and_the_create_is_kept(
    client,
    mail,
    roomy_mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    """Finding B: the api read no grant, so it names no released hold; the earlier hold
    releases before the recovery service is asked. The recovery service refuses under its
    own lock and the release it just made stays usable."""
    account = await escrow.make_account("tno-release-race@example.com")
    _, hold_id = await escrow.start(account)
    token = await _reset_token(client, mail, account["email"])
    hsm = get_recovery_hsm_client()
    real_create = hsm.create_hold
    seen: list[object] = []

    async def released_meanwhile(**kwargs):
        seen.append(kwargs.get("supersede_released_hold_id"))
        escrow.clock[0] += 73 * 3600
        assert (await escrow.release(account, hold_id)).status_code == 200
        return await real_create(**kwargs)

    monkeypatch.setattr(hsm, "create_hold", released_meanwhile)
    raced = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert raced.status_code == 400, raced.text
    assert seen == [None]
    assert _hsm_hold(escrow.state, hold_id)[0] is None  # the release stands
    assert len(_rows(escrow.state, account["user_id"])) == 1
    async with appdb.SessionLocal() as db:
        staged = (await db.get(User, account["user_id"])).staged_credential
    assert staged["kind"] == holds.STAGED_GRANT and staged["hsm_hold_id"] == hold_id


async def test_a_live_grant_refuses_a_new_start_before_spending_the_link(
    client,
    mail,
    roomy_mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account("tno-live-grant@example.com")
    hold_id, _, _ = await _released_grant(client, escrow, account)
    token = await _reset_token(client, mail, account["email"])
    refused = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert refused.status_code == 400, refused.text
    assert _hsm_hold(escrow.state, hold_id)[0] is None  # that recovery may still finish
    # Once the grant has lapsed the same, unspent link starts a new hold.
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.staged_credential = {
            **user.staged_credential,
            "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        }
        await db.commit()
    again = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    assert again.status_code == 201, again.text
    assert _hsm_hold(escrow.state, hold_id)[0] is not None  # superseded on the api's say-so


# ---------------------------------------------------------------- 2


async def test_a_replacing_start_says_an_earlier_request_was_replaced(
    client,
    mail,
    roomy_mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        hsm_main, "_send_direct_warning", lambda to, subject, body: sent.append((subject, body))
    )
    account = await escrow.make_account("tno-replaced@example.com")
    await escrow.start(account)
    await escrow.start(account)  # a second link, another device
    await mail.flush()
    api = [m for m in mail.to(account["email"]) if "72-hour account recovery" in m["subject"]]
    assert len(api) == 2
    assert "replaced" not in api[0]["subject"] and "EARLIER" not in api[0]["text"]
    assert "replaced an earlier request" in api[1]["subject"]
    assert "REPLACES the earlier" in api[1]["text"]
    assert "If you did not make this new request, cancel it now" in api[1]["text"]
    assert "/secure-account#token=" in api[1]["text"]
    assert "replaced" not in sent[0][0]
    assert "replaced an earlier one" in sent[1][0] and "EARLIER recovery request" in sent[1][1]
    assert "/recovery/cancel#h=" in sent[1][1]


async def test_the_replaced_mail_names_no_family_or_person():
    at = datetime(2027, 1, 4, 9, 30, tzinfo=UTC).isoformat()
    _, text = hold_placed_mail("https://example.test/x", release_at=at, escrow=True, replaced=True)
    assert "2027-01-04 09:30 UTC" in text and "https://example.test/x" in text


# ---------------------------------------------------------------- 3


async def test_release_does_not_tell_accounts_apart(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-oracle@example.com")
    hold_id = str(uuid.uuid4())
    answers = []
    for email in ("nobody-tno@example.com", account["email"]):
        reply = await client.post(
            "/auth/recovery-escrow/release", json={"email": email, "hold_id": hold_id}
        )
        answers.append((reply.status_code, reply.json()))
    _, real_hold = await escrow.start(account)
    reply = await client.post(
        "/auth/recovery-escrow/release", json={"email": account["email"], "hold_id": hold_id}
    )
    answers.append((reply.status_code, reply.json()))
    assert answers[0] == answers[1] == answers[2], answers
    assert answers[0][0] == 404


# ---------------------------------------------------------------- 4


async def test_finished_holds_are_purged_on_a_clock(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-purge@example.com")
    _, cancelled = await escrow.start(account)
    await get_recovery_hsm_client().cancel_hold(cancelled, reason="owner_cancelled")
    other = await escrow.make_account("tno-purge-open@example.com")
    _, waiting = await escrow.start(other)
    escrow.clock[0] += 23 * 3600
    assert hsm_main._purge_finished_holds(escrow.state) == 0  # a late cancel link still answers
    escrow.clock[0] += 2 * 3600
    assert hsm_main._purge_finished_holds(escrow.state) == 1
    assert _hsm_hold(escrow.state, cancelled) is None
    assert _hsm_hold(escrow.state, waiting) is not None
    escrow.clock[0] += (72 + 7 * 24) * 3600  # nobody finished it: seven days past release
    assert hsm_main._purge_finished_holds(escrow.state) == 1
    assert _hsm_hold(escrow.state, waiting) is None


async def test_a_released_hold_is_purged_a_day_after_release(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-purge-released@example.com")
    hold_id, _, _ = await _released_grant(client, escrow, account)
    escrow.clock[0] += 25 * 3600
    assert hsm_main._purge_finished_holds(escrow.state) == 1
    assert _hsm_hold(escrow.state, hold_id) is None


async def test_completing_the_reset_deletes_the_recovery_service_row(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-complete@example.com")
    hold_id, grant, (device, released) = await _released_grant(client, escrow, account)
    dk, pv_seed = unseal_tier1_from_recovery_release(
        device,
        family_id=account["family_id"],
        hold_id=hold_id,
        sealed_bundle=b64u_decode(released["families"][0]["sealed_bundle"]),
    )
    finished, _, _ = await _reset(
        client,
        account,
        {"recovery_grant": grant},
        keys={str(account["family_id"]): (pv_seed, dk + pv_seed)},
    )
    assert finished.status_code == 200, finished.text
    assert _hsm_hold(escrow.state, hold_id) is None


async def test_family_erasure_removes_its_bundle_from_every_hold(
    client,
    escrow,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    from app.services.erasure.cut import cut_family
    from app.services.erasure.outbox import run_due_side_effects

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    account = await escrow.make_account("tno-family-erase@example.com")
    await escrow.start(account)
    assert len(_rows(escrow.state, account["user_id"])) == 1
    async with appdb.SessionLocal() as db:
        cut = await cut_family(
            db,
            account["family_id"],
            requested_by=account["user_id"],
            via="self",
            actor_id=str(account["user_id"]),
        )
        await db.commit()
        effects = (
            await db.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == cut.request.id,
                    ErasureSideEffect.kind == "hsm_purge",
                )
            )
        ).all()
    assert [e.payload for e in effects] == [{"family_id": str(account["family_id"])}]
    await run_due_side_effects()
    assert _rows(escrow.state, account["user_id"]) == []  # its only family: the hold is gone


async def test_the_family_purge_keeps_a_hold_s_other_families(escrow):  # noqa: F811
    keep, drop = uuid.uuid4(), uuid.uuid4()
    blobs = [{"family_id": str(keep), "recovery_hsm_wrapped": "a"}]
    blobs.append({"family_id": str(drop), "recovery_hsm_wrapped": "b"})
    import json

    escrow.state.conn.execute(
        "INSERT INTO recovery_holds (hold_id, user_id, email, pub_client_rec, blobs_json, "
        "cancel_token_hash, requested_at, release_at) VALUES (?,?,?,?,?,?,?,?)",
        ("h1", str(uuid.uuid4()), "x@example.com", b"k", json.dumps(blobs), b"t", 1, 2),
    )
    escrow.state.conn.commit()
    assert await get_recovery_hsm_client().purge_family_holds(drop) == 1
    (left,) = escrow.state.conn.execute("SELECT blobs_json FROM recovery_holds").fetchall()
    assert [b["family_id"] for b in json.loads(left[0])] == [str(keep)]


# ---------------------------------------------------------------- 5 + 6


async def test_the_grant_check_reads_status_last_and_never_releases(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    from app.api import opaque_auth

    account = await escrow.make_account("tno-status@example.com")
    hold_id, grant, (device, released) = await _released_grant(client, escrow, account)
    dk, pv_seed = unseal_tier1_from_recovery_release(
        device,
        family_id=account["family_id"],
        hold_id=hold_id,
        sealed_bundle=b64u_decode(released["families"][0]["sealed_bundle"]),
    )
    hsm = get_recovery_hsm_client()
    order: list[str] = []

    async def no_release(**kwargs):
        raise AssertionError("a liveness check must not release (unseal and re-seal) the keys")

    real_status, real_locks = hsm.hold_status, opaque_auth.acquire_family_crypto_locks
    real_ids = opaque_auth.password_reset_hold.reset_family_ids

    async def status(**kwargs):
        order.append("status")
        return await real_status(**kwargs)

    async def locks(*args, **kwargs):
        order.append("locks")
        return await real_locks(*args, **kwargs)

    async def ids(*args, **kwargs):
        order.append("reads")
        return await real_ids(*args, **kwargs)

    monkeypatch.setattr(hsm, "release_hold", no_release)
    monkeypatch.setattr(hsm, "hold_status", status)
    monkeypatch.setattr(opaque_auth, "acquire_family_crypto_locks", locks)
    monkeypatch.setattr(opaque_auth.password_reset_hold, "reset_family_ids", ids)
    finished, _, _ = await _reset(
        client,
        account,
        {"recovery_grant": grant},
        keys={str(account["family_id"]): (pv_seed, dk + pv_seed)},
    )
    assert finished.status_code == 200, finished.text
    first_lock = order.index("locks")
    assert order[first_lock - 1] == "status", order  # the last await before the locks


async def test_a_cancel_before_the_final_status_read_stops_the_reset(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    from app.api import opaque_auth

    account = await escrow.make_account("tno-late-cancel@example.com")
    hold_id, grant, (device, released) = await _released_grant(client, escrow, account)
    dk, pv_seed = unseal_tier1_from_recovery_release(
        device,
        family_id=account["family_id"],
        hold_id=hold_id,
        sealed_bundle=b64u_decode(released["families"][0]["sealed_bundle"]),
    )
    real_ids = opaque_auth.password_reset_hold.reset_family_ids
    calls = []

    async def ids_then_cancel(*args, **kwargs):
        out = await real_ids(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:  # finish's own reads, after reset/start's status check
            escrow.state.conn.execute(
                "UPDATE recovery_holds SET cancelled_at = 1 WHERE hold_id = ?", (hold_id,)
            )
            escrow.state.conn.commit()
        return out

    monkeypatch.setattr(opaque_auth.password_reset_hold, "reset_family_ids", ids_then_cancel)
    refused, _, _ = await _reset(
        client,
        account,
        {"recovery_grant": grant},
        keys={str(account["family_id"]): (pv_seed, dk + pv_seed)},
    )
    assert refused.status_code == 400, refused.text
    signed_in, _ = await login(client, email=account["email"], password=NEW_PASSWORD)
    assert signed_in.status_code == 401


# ---------------------------------------------------------------- 7


async def _rescue_link(mail, email: str) -> str:
    await mail.flush()
    return re.search(
        r"/secure-account#token=([^\s&]+)",
        [m for m in mail.to(email) if "72-hour" in m["subject"]][-1]["text"],
    ).group(1)


async def test_rescue_spends_the_link_under_the_lock_then_cancels_only_the_bound_hold(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    from app.models.account_rescue import AccountRescueLink
    from app.services import account_rescue

    account = await escrow.make_account("tno-rescue@example.com")
    _, hold_id = await escrow.start(account)
    link = await _rescue_link(mail, account["email"])
    # Another login's hold on the same recovery service: never touched by this rescue.
    other = await escrow.make_account("tno-rescue-other@example.com")
    _, other_hold = await escrow.start(other)
    order: list[str] = []
    hsm = get_recovery_hsm_client()
    real_cancel, real_lock = hsm.cancel_hold, account_rescue.lock_credential_user

    async def cancel(hold, *, reason):
        async with appdb.SessionLocal() as db:  # the link is already spent when it runs
            spent = await db.scalar(
                select(AccountRescueLink.consumed_at).where(
                    AccountRescueLink.user_id == account["user_id"]
                )
            )
        order.append(f"hsm:{hold}:{'spent' if spent else 'live'}")
        return await real_cancel(hold, reason=reason)

    async def lock(*args, **kwargs):
        order.append("lock")
        return await real_lock(*args, **kwargs)

    monkeypatch.setattr(hsm, "cancel_hold", cancel)
    monkeypatch.setattr(account_rescue, "lock_credential_user", lock)
    pressed = await client.post("/auth/rescue", json={"token": link})
    assert pressed.status_code == 200, pressed.text
    assert pressed.json()["outcome"] == "reset_cancelled"
    assert order == ["lock", f"hsm:{hold_id}:spent"]
    assert _hsm_hold(escrow.state, hold_id)[0] is not None
    assert _hsm_hold(escrow.state, other_hold)[0] is None
    replay = await client.post("/auth/rescue", json={"token": link})
    assert replay.status_code != 200 or replay.json()["outcome"] != "reset_cancelled"
    assert [o for o in order if o.startswith("hsm")] == [f"hsm:{hold_id}:spent"]  # replay: none


async def test_a_rescue_link_says_when_the_keys_were_already_released(client, mail, escrow):  # noqa: F811
    account = await escrow.make_account("tno-rescue-late@example.com")
    _, hold_id = await escrow.start(account)
    link = await _rescue_link(mail, account["email"])
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200
    pressed = await client.post("/auth/rescue", json={"token": link})
    assert pressed.status_code == 200, pressed.text
    assert pressed.json() == {"outcome": "keys_released"}


async def test_a_failed_recovery_service_cancel_leaves_the_rescue_link_spent(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    account = await escrow.make_account("tno-rescue-down@example.com")
    _, hold_id = await escrow.start(account)
    link = await _rescue_link(mail, account["email"])
    hsm = get_recovery_hsm_client()

    async def down(*_args, **_kwargs):
        raise httpx.ConnectError("recovery service down")

    monkeypatch.setattr(hsm, "cancel_hold", down)
    pressed = await client.post("/auth/rescue", json={"token": link})
    assert pressed.status_code == 200, pressed.text
    assert pressed.json()["outcome"] == "reset_cancelled"
    # The api side ended the hold: nothing left for the recovery-service row to release to.
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(PasswordResetHold.id)) is None
        assert (await db.get(User, account["user_id"])).staged_credential is None
    replay = await client.post("/auth/rescue", json={"token": link})
    assert replay.status_code != 200 or replay.json()["outcome"] != "reset_cancelled"
    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, hold_id)
    assert released.status_code in (400, 404), released.text


# ---------------------------------------------------------------- 8


async def _unstamp(user_id, *, fingerprint: str | None = None) -> None:
    async with appdb.SessionLocal() as db:
        user = await db.get(User, user_id)
        staged = dict(user.staged_credential)
        staged.pop("staged_cred_version")
        user.staged_credential = staged
        if fingerprint is not None:
            await db.execute(
                update(PasswordResetHold)
                .where(PasswordResetHold.user_id == user_id)
                .values(password_fingerprint=fingerprint)
            )
        await db.commit()


async def test_an_unstamped_stage_applies_when_the_credential_provably_did_not_change(client, mail):
    account = await register(client, email="tno-unstamped@example.com", password=PASSWORD)
    token = await _reset_token(client, mail, account["email"])
    staged, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert staged.status_code == 200 and staged.json()["held"] is True
    await _unstamp(account["user_id"])
    await _backdate_hold(account["user_id"])
    assert await _release_due() == 1
    signed_in, _ = await login(client, email=account["email"], password=NEW_PASSWORD)
    assert signed_in.status_code == 200


async def test_an_unprovable_unstamped_stage_is_cancelled_with_a_mail(client, mail):
    account = await register(client, email="tno-unstamped-gone@example.com", password=PASSWORD)
    token = await _reset_token(client, mail, account["email"])
    staged, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert staged.status_code == 200
    await _unstamp(account["user_id"], fingerprint="0" * 16)
    await _backdate_hold(account["user_id"])
    assert await _release_due() == 0
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).staged_credential is None
        assert await db.scalar(select(PasswordResetHold.id)) is None
    await mail.flush()
    cancelled = [m for m in mail.to(account["email"]) if "was cancelled" in m["subject"]]
    assert cancelled and "request a new reset link" in cancelled[-1]["text"]
    still, _ = await login(client, email=account["email"], password=PASSWORD)
    assert still.status_code == 200


# ---------------------------------------------------------------- 9 + 10


async def _strict_on(client, account, *, before_lock=None, monkeypatch=None):
    from app.api import opaque_auth
    from tests.test_tno_opaque_auth import _opaque_rebind_proof_helper

    signed_in, _ = await login(client, email=account["email"], password=PASSWORD)
    access = signed_in.json()["access_token"]
    cid, ke3 = await _opaque_rebind_proof_helper(
        client,
        access=access,
        family_id=account["family_id"],
        email=account["email"],
        password=PASSWORD,
    )
    if before_lock is not None:
        real = opaque_auth.acquire_family_crypto_lock

        async def wrapped(*args, **kwargs):
            await before_lock()
            return await real(*args, **kwargs)

        monkeypatch.setattr(opaque_auth, "acquire_family_crypto_lock", wrapped)
    return await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(account["family_id"]),
            "strict_tno": True,
            "rebind_ceremony_id": cid,
            "rebind_ke3": ke3,
        },
    )


async def test_strict_mode_checks_the_proof_before_any_lock(client, escrow, monkeypatch):  # noqa: F811
    from app.api import opaque_auth

    account = await escrow.make_account("tno-strict-order@example.com")
    order: list[str] = []
    real_check = opaque_auth.check_credential_proof
    real_finish = opaque_auth.auth_finish

    async def check(*args, **kwargs):
        order.append("proof")
        return await real_check(*args, **kwargs)

    async def finish(redis, reservation, *, outcome):
        order.append(f"finish:{outcome}")
        return await real_finish(redis, reservation, outcome=outcome)

    async def mark():
        order.append("lock")

    monkeypatch.setattr(opaque_auth, "check_credential_proof", check)
    monkeypatch.setattr(opaque_auth, "auth_finish", finish)
    on = await _strict_on(client, account, before_lock=mark, monkeypatch=monkeypatch)
    assert on.status_code == 200, on.text
    # Login and the rebind helper record their own outcomes first; the strict-mode call's
    # own proof, its completion and only then the lock.
    assert order[order.index("proof") :] == ["proof", "finish:complete", "lock"], order


async def test_strict_mode_refuses_when_the_credential_changed_after_the_proof(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    account = await escrow.make_account("tno-strict-race@example.com")

    async def bump():
        async with appdb.SessionLocal() as db:
            await db.execute(
                update(User)
                .where(User.id == account["user_id"])
                .values(opaque_cred_version=User.opaque_cred_version + 1)
            )
            await db.commit()

    on = await _strict_on(client, account, before_lock=bump, monkeypatch=monkeypatch)
    assert on.status_code in (401, 409), on.text


async def test_strict_mode_leaves_a_reset_link_hold_alone(client, escrow):  # noqa: F811
    account = await escrow.make_account("tno-strict-reset-hold@example.com")
    now = datetime.now(UTC)
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        db.add(
            PasswordResetHold(
                user_id=user.id,
                password_hash=user.password_hash or "",
                password_fingerprint=holds.password_fingerprint(user),
                email_fingerprint=holds.email_fingerprint(user.email),
                created_at=now,
                release_at=now + timedelta(hours=72),
                hsm_hold_id=None,
            )
        )
        await db.commit()
    on = await _strict_on(client, account)
    assert on.status_code == 200, on.text
    async with appdb.SessionLocal() as db:
        kept = await db.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
        )
        assert kept is not None and kept.hsm_hold_id is None


async def test_cancel_hold_discards_a_lone_grant_and_returns_true(client):
    account = await register(client, email="tno-lone-grant@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        user = await db.get(User, account["user_id"])
        user.staged_credential = {
            "kind": holds.STAGED_GRANT,
            "staged_cred_version": user.opaque_cred_version,
        }
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert await holds.cancel_hold(db, account["user_id"], reason=holds.CANCELLED_BY_OWNER)
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).staged_credential is None
        assert not await holds.cancel_hold(db, account["user_id"], reason=holds.CANCELLED_BY_OWNER)
