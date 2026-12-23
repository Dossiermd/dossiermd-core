"""The 72-hour recovery escrow as the clients see it (web ``lib/recoveryEscrow.ts`` and its
Android/iOS twins).

* Every refusal a client shows carries ``detail.code`` (the clients never parse words).
* The start answers with the login's id: the grant a release returns is bound to it, so the
  device that started the hold needs it to open the grant.
* ``/auth/opaque/reset/start`` says per family whether its key can come back this way.
* ``/me`` says what is waiting (``reset_hold_kind``), so the signed-in banner names it.
* ``tests/fixtures/recovery_escrow_v1.json`` holds a grant sealed by the server code; it opens
  with the server's own unseal, so the clients' vector is the server's format.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, update

import app.db as appdb
from app.models.family_key import FamilyKey
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.opaque import b64u_decode, b64u_encode
from app.security.xwing import xwing_keygen_derand
from app.services import password_reset_hold as holds
from app.services.password_reset_hold import unseal_recovery_grant
from app.services.recovery_hsm_client import get_recovery_hsm_client
from tests.test_tno_account_reset import _own_keys, _reset, _reset_token
from tests.test_tno_account_support import register
from tests.test_tno_escrow_release import escrow  # noqa: F401  (fixture)
from tests.test_tno_escrow_reset_hold import _start_body

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


FIXTURE = Path(__file__).parent / "fixtures" / "recovery_escrow_v1.json"


def _auth(account: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {account['tokens']['access_token']}"}


async def _kind(client, account) -> tuple[str | None, str | None]:
    me = (await client.get("/me", headers=_auth(account))).json()
    return me["reset_hold_kind"], me["reset_hold_release_at"]


async def test_a_server_without_the_recovery_service_refuses_with_a_code(client, mail):
    started = await client.post(
        "/auth/recovery-escrow/start",
        json={
            "email": "nobody@example.com",
            "pub_client_rec": b64u_encode(b"\x00" * 1216),
            "reset_token": "x",
        },
    )
    assert started.status_code == 404, started.text
    assert started.json()["detail"]["code"] == "recovery_escrow_disabled"
    released = await client.post(
        "/auth/recovery-escrow/release",
        json={"email": "nobody@example.com", "hold_id": str(uuid.uuid4())},
    )
    assert released.status_code == 404, released.text
    assert released.json()["detail"]["code"] == "recovery_escrow_disabled"


async def test_the_start_names_the_login_and_the_grant_opens_with_it(
    client,
    mail,
    escrow,  # noqa: F811
):
    from app.security.xwing import xwing_keygen

    account = await escrow.make_account("contract-start@example.com")
    device = xwing_keygen()
    token = await _reset_token(client, mail, account["email"])
    started = await client.post(
        "/auth/recovery-escrow/start", json=_start_body(account, token, device)
    )
    assert started.status_code == 201, started.text
    body = started.json()
    assert uuid.UUID(body["user_id"]) == account["user_id"]

    early = await escrow.release(account, body["hold_id"])
    assert early.status_code == 425, early.text
    assert early.json()["detail"]["code"] == "recovery_hold_pending"
    assert early.json()["detail"]["release_at"] == body["release_at"]

    escrow.clock[0] += 73 * 3600
    released = await escrow.release(account, body["hold_id"])
    assert released.status_code == 200, released.text
    grant = unseal_recovery_grant(
        b64u_decode(released.json()["sealed_recovery_grant"]),
        device,
        user_id=uuid.UUID(body["user_id"]),
        hold_id=uuid.UUID(body["hold_id"]),
    )
    assert len(grant) == 43


async def test_every_release_refusal_carries_a_code(
    client,
    mail,
    escrow,  # noqa: F811
    monkeypatch,
):
    account = await escrow.make_account("contract-release@example.com")
    _, hold_id = await escrow.start(account)

    unknown = await escrow.release(account, str(uuid.uuid4()))
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["detail"]["code"] == "recovery_hold_not_found"
    stranger = await escrow.release({"email": "stranger@example.com"}, hold_id)
    assert stranger.status_code == 404, stranger.text
    assert stranger.json() == unknown.json()

    async def down(**kwargs):
        raise httpx.ConnectError("down")

    hsm = get_recovery_hsm_client()
    real_release = hsm.release_hold
    monkeypatch.setattr(hsm, "release_hold", down)
    unavailable = await escrow.release(account, hold_id)
    assert unavailable.status_code == 503, unavailable.text
    assert unavailable.json()["detail"]["code"] == "recovery_escrow_unavailable"
    monkeypatch.setattr(hsm, "release_hold", real_release)

    # The password changed since the hold began: the request was replaced.
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(User).where(User.id == account["user_id"]).values(password_hash="changed")
        )
        await db.commit()
    superseded = await escrow.release(account, hold_id)
    assert superseded.status_code == 409, superseded.text
    assert superseded.json()["detail"]["code"] == "recovery_hold_superseded"


async def test_a_refused_start_is_one_coded_answer(
    client,
    mail,
    escrow,  # noqa: F811
):
    refused = await client.post(
        "/auth/recovery-escrow/start",
        json={
            "email": "nobody-here@example.com",
            "pub_client_rec": b64u_encode(xwing_keygen_derand(b"\x01" * 32).public_key),
            "reset_token": "not-a-token",
        },
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "recovery_escrow_refused"


async def test_reset_start_says_which_families_the_recovery_covers(
    client,
    mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account("contract-families@example.com")
    token = await _reset_token(client, mail, account["email"])
    _, _, start = await _reset(client, account, {"reset_token": token})
    assert [f["recovery_escrow"] for f in start["families"]] == [True]

    async with appdb.SessionLocal() as db:
        await db.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == account["family_id"])
            .values(recovery_hsm_wrapped=None)
        )
        await db.commit()
    _, _, start = await _reset(client, account, {"reset_token": token})
    assert [f["recovery_escrow"] for f in start["families"]] == [False]


async def test_me_names_what_is_waiting(
    client,
    mail,
    escrow,  # noqa: F811
):
    account = await escrow.make_account("contract-me@example.com")
    assert await _kind(client, account) == (None, None)

    _, hold_id = await escrow.start(account)
    kind, release_at = await _kind(client, account)
    assert kind == "recovery" and release_at is not None

    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200
    assert await _kind(client, account) == ("recovery_ready", None)

    async with appdb.SessionLocal() as db:
        locked = await db.scalar(
            select(User).where(User.id == account["user_id"]).with_for_update()
        )
        assert await holds.cancel_hold(db, locked.id, reason=holds.CANCELLED_BY_OWNER)
        await db.commit()
    assert await _kind(client, account) == (None, None)


async def test_a_live_released_grant_outranks_a_waiting_reset_link_hold(
    client,
    mail,
    escrow,  # noqa: F811
):
    """A released recovery grant can set a new password now; a reset-link hold placed beside it
    (the hold row is the reset's) must not turn the banner back into "a reset is waiting"."""
    account = await escrow.make_account("contract-ready-reset@example.com")
    _, hold_id = await escrow.start(account)
    escrow.clock[0] += 73 * 3600
    assert (await escrow.release(account, hold_id)).status_code == 200

    now = datetime.now(UTC)
    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.id == account["user_id"]))
        db.add(
            PasswordResetHold(
                user_id=user.id,
                password_hash="held-hash",
                password_fingerprint=holds.password_fingerprint(user),
                email_fingerprint=holds.email_fingerprint(user.email),
                created_at=now,
                release_at=now + timedelta(hours=holds.RESET_HOLD_HOURS),
                hsm_hold_id=None,
            )
        )
        await db.commit()

    kind, _ = await _kind(client, account)
    assert kind == "recovery_ready"

    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.id == account["user_id"]))
        # Once the grant has run out, the reset-link hold is what is waiting.
        assert await holds.hold_kind(db, user, now=now + timedelta(days=30)) == "reset"


async def test_me_names_a_reset_link_hold_as_a_reset(client, mail):
    from tests.test_tno_account_reset import PASSWORD

    account = await register(client, email="contract-reset@example.com", password=PASSWORD)
    account["email"] = "contract-reset@example.com"
    token = await _reset_token(client, mail, account["email"])
    staged, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert staged.status_code == 200, staged.text
    kind, release_at = await _kind(client, account)
    assert kind == "reset" and release_at is not None


async def test_the_fixture_grant_opens_with_the_server_unseal():
    vector = json.loads(FIXTURE.read_text())["grant_unseal"]
    for case in vector:
        keypair = xwing_keygen_derand(b64u_decode(case["device_seed"]))
        assert (
            unseal_recovery_grant(
                b64u_decode(case["sealed_grant"]),
                keypair,
                user_id=uuid.UUID(case["user_id"]),
                hold_id=uuid.UUID(case["hold_id"]),
            )
            == case["grant"]
        )


async def test_the_fixture_bundle_opens_with_the_reference_unseal():
    from recovery_hsm.main import unseal_tier1_from_recovery_release

    for case in json.loads(FIXTURE.read_text())["bundle_unseal"]:
        dk, seed = unseal_tier1_from_recovery_release(
            xwing_keygen_derand(b64u_decode(case["device_seed"])),
            family_id=uuid.UUID(case["family_id"]),
            hold_id=case["hold_id"],
            sealed_bundle=b64u_decode(case["sealed_bundle"]),
        )
        assert (b64u_encode(dk), b64u_encode(seed)) == (
            case["dk_standard"],
            case["priv_vault_seed"],
        )


async def test_every_code_the_server_sends_is_in_the_client_table():
    from app.api import opaque_auth
    from app.services import recovery_hsm_client

    coded = {
        (row["status"], row["detail"]["code"])
        for row in json.loads(FIXTURE.read_text())["refusals"]
        if row["copy"] is not None
    }
    sent = {
        (404, opaque_auth.RECOVERY_ESCROW_DISABLED["code"]),
        (400, opaque_auth.RECOVERY_ESCROW_REFUSED["code"]),
        (503, opaque_auth.RECOVERY_ESCROW_SERVICE_DOWN["code"]),
        (503, recovery_hsm_client.recovery_escrow_unavailable_error().detail["code"]),
        (404, opaque_auth._RECOVERY_HOLD_NOT_FOUND["code"]),
        (409, opaque_auth._RECOVERY_HOLD_CLOSED["code"]),
        (409, opaque_auth._RECOVERY_HOLD_SUPERSEDED["code"]),
        (400, opaque_auth.RESET_UNAVAILABLE["code"]),
        (409, opaque_auth.RECOVERY_KEY_REQUIRED["code"]),
        (409, opaque_auth.STALE_CREDENTIAL_VERSION["code"]),
        (400, opaque_auth.POSSESSION_PROOF_INVALID["code"]),
        (425, "recovery_hold_pending"),
    }
    assert sent <= coded


async def test_a_login_without_an_opaque_record_gets_the_uniform_start_refusal(
    client,
    mail,
    escrow,  # noqa: F811
):
    """No zero-knowledge credential for a release to replace, and a hold the password-era
    release cron must never see: refused like an unknown address, and no hold is opened."""
    account = await escrow.make_account("contract-no-opaque@example.com")
    token = await _reset_token(client, mail, account["email"])
    async with appdb.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == account["user_id"]).values(opaque_record=None)
        )
        await session.commit()
    refused = await client.post("/auth/recovery-escrow/start", json=_start_body(account, token))
    unknown = await client.post(
        "/auth/recovery-escrow/start",
        json=_start_body({"email": "contract-nobody@example.com"}, token),
    )
    assert refused.status_code == 400, refused.text
    assert refused.json() == unknown.json()
    assert refused.json()["detail"]["code"] == "recovery_escrow_refused"
    async with appdb.SessionLocal() as session:
        hold = await session.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == account["user_id"])
        )
    assert hold is None


async def test_the_bell_row_of_a_recovery_hold_names_a_recovery(
    client,
    mail,
    escrow,  # noqa: F811
):
    """The phones post this row as a system notification without reading ``/me``: it must say
    "An account recovery is waiting", not that a password reset is."""
    account = await escrow.make_account("contract-bell@example.com")
    await escrow.start(account)
    await mail.flush()
    fid = account["family_id"]
    bell = (await client.get(f"/families/{fid}/notifications", headers=_auth(account))).json()
    rows = [n for n in bell if n["kind"] == "security_reset_hold"]
    assert [n["reset_hold_kind"] for n in rows] == ["recovery"]
