"""Zero-knowledge password reset and recovery.

Before the fix a zero-knowledge account that forgot its password had no way back: the
password-era reset and recovery answer 409, and a released 72-hour recovery escrow handed
back keys that nothing could turn into a new credential.

The reset now STAGES the whole next credential behind the 72-hour hold: the current record,
keys and family-key wraps stay untouched until the hold releases, cancelling the hold
discards the stage, and an inbox reader alone can never replace the only copy of a family key.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

import app.db as appdb
from app.models.family_key import FamilyMemberKey
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.envelope import unwrap_key_from_xwing
from app.security.opaque import b64u_decode, b64u_encode, oprf_blind, unwrap_user_private_bundle
from app.security.xwing import xwing_decaps, xwing_keygen, xwing_keygen_derand
from app.services import password_reset_hold as holds
from app.services.password_reset_hold import unseal_recovery_grant
from tests.test_tno_account_support import (
    bearer,
    login,
    new_credential,
    reauth_proof,
    register,
    register_finish_body,
    register_start,
    wrap_family_key,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


PASSWORD = "Correct-Horse-Battery-77!"
NEW_PASSWORD = "Entirely-Different-Words-88!"


async def _reset_token(client, mail, email: str) -> str:
    """A genuine reset token, through ``/auth/request-reset`` and the mailed link."""
    reply = await client.post("/auth/request-reset", json={"email": email})
    assert reply.status_code == 204, reply.text
    await mail.flush()
    for message in reversed(mail.to(email)):
        hit = re.search(r"/reset[?#]token=([^\s&]+)", message["text"])
        if hit:
            return hit.group(1)
    raise AssertionError(f"no reset link was mailed to {email}")


def _possession_proof(shared: bytes, *, family_id, user_id, epoch: int, kem: bytes, wrapped: bytes):
    message = (
        b"dm-reset-pop-v1|"
        + f"{family_id}|{user_id}|{epoch}|".encode("ascii")
        + hashlib.sha256(kem + wrapped).digest()
    )
    return b64u_encode(hmac.new(shared, message, hashlib.sha256).digest())


async def _reset(
    client,
    account,
    authority: dict[str, str],
    *,
    new_password: str = NEW_PASSWORD,
    keys: dict[str, tuple[bytes, bytes]] | None = None,
    finish_authority: dict[str, str] | None = None,
    between=None,
):
    """Run start + finish. ``keys`` maps a family id to (vault private seed, the key bundle
    to wrap): what a device holding the recovery phrase or a released escrow can rebuild.
    The finish repeats a token or grant, never the phrase. ``finish_authority`` replaces what the
    finish sends; ``between`` runs before it."""
    email = account["email"]
    blind_scalar, blinded = oprf_blind(new_password)
    started = await client.post(
        "/auth/opaque/reset/start",
        json={"email": email, "blinded_element": b64u_encode(blinded), **authority},
    )
    if started.status_code != 200:
        return started, None, None
    start = started.json()
    credential = new_credential(
        new_password,
        email=email,
        user_id=start["user_id"],
        blind_scalar=blind_scalar,
        evaluated_element=start["evaluated_element"],
        server_public_key=start["server_public_key"],
    )
    family_keys = []
    for family in start["families"]:
        held = (keys or {}).get(family["family_id"])
        if held is None:
            continue
        pv_seed, vk = held
        shared = xwing_decaps(b64u_decode(family["possession_challenge"]), pv_seed)
        wrapped, signature = wrap_family_key(
            credential,
            family_id=family["family_id"],
            user_id=start["user_id"],
            vk=vk,
            key_epoch=family["key_epoch"],
        )
        family_keys.append(
            {
                "family_id": family["family_id"],
                "key_epoch": family["key_epoch"],
                "wrapped_vk": b64u_encode(wrapped),
                "signature": b64u_encode(signature),
                "possession_proof": _possession_proof(
                    shared,
                    family_id=family["family_id"],
                    user_id=start["user_id"],
                    epoch=family["key_epoch"],
                    kem=credential["kem_public"],
                    wrapped=wrapped,
                ),
            }
        )
    if between is not None:
        await between()
    finished = await client.post(
        "/auth/opaque/reset/finish",
        json={
            "ceremony_id": start["ceremony_id"],
            "email": email,
            "cred_version": start["cred_version"],
            "has_secret_key": False,
            **credential["body"],
            "family_keys": family_keys,
            **(
                finish_authority
                if finish_authority is not None
                else {k: v for k, v in authority.items() if k != "recovery_phrase"}
            ),
        },
    )
    return finished, credential, start


async def _snapshot(user_id: uuid.UUID) -> dict:
    async with appdb.SessionLocal() as db:
        user = await db.get(User, user_id)
        wraps = (
            await db.execute(
                select(FamilyMemberKey.family_id, FamilyMemberKey.wrapped_vk).where(
                    FamilyMemberKey.user_id == user_id
                )
            )
        ).all()
        return {
            "record": bytes(user.opaque_record),
            "version": user.opaque_cred_version,
            "kem": bytes(user.pub_user_kem),
            "sign": bytes(user.pub_user_sign),
            "wrapped_user_keys": bytes(user.wrapped_user_keys),
            "token_version": user.token_version,
            "wraps": {str(fid): bytes(w) for fid, w in wraps},
            "staged": user.staged_credential,
        }


async def _backdate_hold(user_id: uuid.UUID) -> None:
    async with appdb.SessionLocal() as db:
        hold = await db.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == user_id)
        )
        hold.release_at = datetime.now(UTC) - timedelta(minutes=1)
        await db.commit()


async def _release_due() -> int:
    async with appdb.SessionLocal() as db:
        return await holds.release_due_holds(db)


def _own_keys(account) -> dict[str, tuple[bytes, bytes]]:
    return {str(account["family_id"]): (account["pv_seed"], account["vk"])}


async def test_inbox_alone_cannot_replace_the_only_copy_of_a_family_key(client, mail):
    account = await register(client, email="reset-inbox@example.com", password=PASSWORD)
    before = await _snapshot(account["user_id"])
    token = await _reset_token(client, mail, account["email"])

    # No proof at all: the account is the only holder of its family's key.
    refused, _, start = await _reset(client, account, {"reset_token": token})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "recovery_key_required"
    assert start["families"][0]["sole_key_holder"] is True

    # A made-up key cannot answer the possession challenge.
    forged, _, _ = await _reset(
        client,
        account,
        {"reset_token": token},
        keys={str(account["family_id"]): (os.urandom(32), os.urandom(128))},
    )
    assert forged.status_code == 400, forged.text
    assert forged.json()["detail"]["code"] == "possession_proof_invalid"

    assert await _snapshot(account["user_id"]) == before
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(PasswordResetHold)) == 0
    still, _ = await login(client, email=account["email"], password=PASSWORD)
    assert still.status_code == 200


async def test_a_reset_is_staged_and_applies_only_when_the_hold_releases(client, mail):
    account = await register(client, email="reset-staged@example.com", password=PASSWORD)
    email, uid, fid = account["email"], account["user_id"], account["family_id"]
    before = await _snapshot(uid)
    token = await _reset_token(client, mail, email)

    finished, credential, _ = await _reset(
        client, account, {"reset_token": token}, keys=_own_keys(account)
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["held"] is True
    release_at = datetime.fromisoformat(finished.json()["release_at"])
    assert timedelta(hours=71) < release_at - datetime.now(UTC) <= timedelta(hours=72)

    # Nothing about the account changed: same record, keys, wraps and sessions.
    staged = await _snapshot(uid)
    assert {k: v for k, v in staged.items() if k != "staged"} == {
        k: v for k, v in before.items() if k != "staged"
    }
    assert staged["staged"]["kind"] == "reset"
    assert (await client.get("/me", headers=bearer(account["tokens"]))).status_code == 200
    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 200
    new, _ = await login(client, email=email, password=NEW_PASSWORD)
    assert new.status_code == 401
    # The owner is told at once, with the cancel link.
    await mail.flush()
    notice = [m for m in mail.to(email) if "reset is waiting" in m["subject"]]
    assert notice and "/secure-account#token=" in notice[-1]["text"]
    # The spent link cannot stage a second time.
    again, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert again.status_code == 400

    assert await _release_due() == 0  # not due
    assert (await _snapshot(uid))["record"] == before["record"]

    await _backdate_hold(uid)
    assert await _release_due() == 1
    after = await _snapshot(uid)
    assert after["version"] == 2 and after["record"] != before["record"]
    assert after["kem"] == credential["kem_public"] and after["staged"] is None
    assert after["token_version"] == before["token_version"] + 1
    assert (await client.get("/me", headers=bearer(account["tokens"]))).status_code == 401
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(PasswordResetHold)) == 0

    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 401
    new, muk = await login(client, email=email, password=NEW_PASSWORD)
    assert new.status_code == 200, new.text
    keys = (await client.get("/auth/vault-keys", headers=bearer(new.json()))).json()
    xwing_seed, _ = unwrap_user_private_bundle(
        muk, b64u_decode(keys["wrapped_user_keys"]), user_id_str=str(uid)
    )
    assert keys["pending_family_keys"] == []
    (family_key,) = keys["family_keys"]
    assert (
        unwrap_key_from_xwing(
            xwing_keygen_derand(xwing_seed),
            b64u_decode(family_key["wrapped_vk"]),
            aad=f"fmk:v3:{fid}:{uid}:1".encode("ascii"),
        )
        == account["vk"]
    )  # the data is still reachable: the family key came through the reset


async def test_cancelling_the_hold_leaves_the_credential_and_wraps_untouched(client, mail):
    account = await register(client, email="reset-cancel@example.com", password=PASSWORD)
    email, uid = account["email"], account["user_id"]
    before = await _snapshot(uid)
    token = await _reset_token(client, mail, email)
    finished, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert finished.status_code == 200 and finished.json()["held"] is True

    # The real owner still knows the password: prove it (never send it) and cancel.
    no_proof = await client.request("DELETE", "/auth/reset-hold", headers=bearer(account["tokens"]))
    assert no_proof.status_code == 400
    cancelled = await client.request(
        "DELETE",
        "/auth/reset-hold",
        headers=bearer(account["tokens"]),
        json=await reauth_proof(client, account),
    )
    assert cancelled.status_code == 204, cancelled.text

    after = await _snapshot(uid)
    assert after == before  # byte for byte, and the stage is gone
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(PasswordResetHold)) == 0
    assert await _release_due() == 0
    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 200
    new, _ = await login(client, email=email, password=NEW_PASSWORD)
    assert new.status_code == 401


async def test_the_mailed_cancel_link_discards_the_stage(client, mail):
    account = await register(client, email="reset-link@example.com", password=PASSWORD)
    email, uid = account["email"], account["user_id"]
    before = await _snapshot(uid)
    token = await _reset_token(client, mail, email)
    finished, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert finished.status_code == 200
    await mail.flush()
    link = re.search(
        r"/secure-account#token=([^\s&]+)",
        [m for m in mail.to(email) if "reset is waiting" in m["subject"]][-1]["text"],
    ).group(1)

    pressed = await client.post("/auth/rescue", json={"token": link})
    assert pressed.status_code == 200, pressed.text
    assert pressed.json()["outcome"] == "reset_cancelled"
    assert await _snapshot(uid) == before
    assert await _release_due() == 0
    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 200


async def test_a_stage_never_applies_to_a_different_hold(client, mail):
    account = await register(client, email="reset-stale@example.com", password=PASSWORD)
    uid = account["user_id"]
    token = await _reset_token(client, mail, account["email"])
    finished, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert finished.status_code == 200
    before = await _snapshot(uid)
    async with appdb.SessionLocal() as db:
        # A later ceremony replaced the hold row (as a recovery-escrow start does) but, say,
        # a restored database kept the old stage.
        old = await db.scalar(select(PasswordResetHold).where(PasswordResetHold.user_id == uid))
        fingerprints = (old.password_fingerprint, old.email_fingerprint)
        await db.delete(old)
        await db.flush()
        db.add(
            PasswordResetHold(
                user_id=uid,
                password_hash="",
                password_fingerprint=fingerprints[0],
                email_fingerprint=fingerprints[1],
                release_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        await db.commit()
    assert await _release_due() == 0
    after = await _snapshot(uid)
    assert (after["record"], after["version"], after["wraps"]) == (
        before["record"],
        before["version"],
        before["wraps"],
    )


async def test_reset_refusals_do_not_tell_accounts_apart(client, mail):
    account = await register(client, email="reset-enum@example.com", password=PASSWORD)
    _, blinded = oprf_blind(NEW_PASSWORD)
    body = {"blinded_element": b64u_encode(blinded), "reset_token": "not-a-token"}
    known = await client.post("/auth/opaque/reset/start", json={**body, "email": account["email"]})
    unknown = await client.post(
        "/auth/opaque/reset/start", json={**body, "email": "nobody@example.com"}
    )
    assert known.status_code == unknown.status_code == 400
    assert known.json() == unknown.json()
    assert known.json()["detail"]["code"] == "reset_unavailable"
    both = await client.post(
        "/auth/opaque/reset/start",
        json={**body, "email": account["email"], "recovery_grant": secrets.token_urlsafe(32)},
    )
    assert both.status_code == 422
    # Another account's genuine link is not authority here.
    other = await register(client, email="reset-enum-b@example.com", password=PASSWORD)
    token = await _reset_token(client, mail, other["email"])
    crossed = await client.post(
        "/auth/opaque/reset/start",
        json={**body, "email": account["email"], "reset_token": token},
    )
    assert crossed.status_code == 400 and crossed.json() == unknown.json()


async def test_the_password_era_reset_and_recovery_still_refuse(client, mail):
    account = await register(client, email="reset-legacy@example.com", password=PASSWORD)
    token = await _reset_token(client, mail, account["email"])
    reset = await client.post(
        "/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}
    )
    assert reset.status_code in (409, 410)
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, account["user_id"])).opaque_cred_version == 1


async def test_a_released_escrow_installs_a_new_credential_without_a_second_wait(
    client, mail, monkeypatch
):
    from pydantic import SecretStr

    from app.config import get_settings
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

    clock = [1_750_000_000]
    hsm_token = secrets.token_urlsafe(40)
    state = RecoveryHsmState(
        seed=os.urandom(32), service_token=hsm_token, db_path=":memory:", clock=lambda: clock[0]
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(hsm_token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(
        RecoveryHsmClient(transport=httpx.ASGITransport(app=create_recovery_hsm_app(state)))
    )
    try:
        email = "reset-escrow@example.com"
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
        account = {
            **kept,
            "email": email,
            "user_id": uuid.UUID(start["user_id"]),
            "family_id": uuid.UUID(start["family_id"]),
        }

        device = xwing_keygen()
        token = await _reset_token(client, mail, email)
        hold = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": email,
                "pub_client_rec": b64u_encode(device.public_key),
                "reset_token": token,
            },
        )
        assert hold.status_code == 201, hold.text
        hold_id = hold.json()["hold_id"]
        clock[0] += 71 * 3600
        early = await client.post(
            "/auth/recovery-escrow/release", json={"email": email, "hold_id": hold_id}
        )
        assert early.status_code == 425
        assert early.json()["detail"]["code"] == "recovery_hold_pending"
        assert isinstance(early.json()["detail"]["remaining_seconds"], int)

        clock[0] += 2 * 3600
        released = await client.post(
            "/auth/recovery-escrow/release", json={"email": email, "hold_id": hold_id}
        )
        assert released.status_code == 200, released.text
        assert "recovery_grant" not in released.json()  # never in the clear
        grant = unseal_recovery_grant(
            b64u_decode(released.json()["sealed_recovery_grant"]),
            device,
            user_id=account["user_id"],
            hold_id=uuid.UUID(hold_id),
        )
        async with appdb.SessionLocal() as db:
            staged = (await db.get(User, account["user_id"])).staged_credential
        assert staged["kind"] == "grant" and grant not in str(staged)  # stored hashed
        dk_standard, pv_seed = unseal_tier1_from_recovery_release(
            device,
            family_id=account["family_id"],
            hold_id=hold_id,
            sealed_bundle=b64u_decode(released.json()["families"][0]["sealed_bundle"]),
        )
        tier1 = dk_standard + pv_seed  # all the escrow ever held

        wrong, _, _ = await _reset(client, account, {"recovery_grant": secrets.token_urlsafe(32)})
        assert wrong.status_code == 400
        finished, credential, _ = await _reset(
            client,
            account,
            {"recovery_grant": grant},
            keys={str(account["family_id"]): (pv_seed, tier1)},
        )
        assert finished.status_code == 200, finished.text
        assert finished.json() == {"held": False, "release_at": None}

        signed_in, muk = await login(client, email=email, password=NEW_PASSWORD)
        assert signed_in.status_code == 200, signed_in.text
        keys = (await client.get("/auth/vault-keys", headers=bearer(signed_in.json()))).json()
        xwing_seed, _ = unwrap_user_private_bundle(
            muk, b64u_decode(keys["wrapped_user_keys"]), user_id_str=str(account["user_id"])
        )
        assert (
            unwrap_key_from_xwing(
                xwing_keygen_derand(xwing_seed),
                b64u_decode(keys["family_keys"][0]["wrapped_vk"]),
                aad=f"fmk:v3:{account['family_id']}:{account['user_id']}:1".encode("ascii"),
            )
            == tier1
        )
        old, _ = await login(client, email=email, password=PASSWORD)
        assert old.status_code == 401
        # Single use: the grant died with the reset it authorized.
        replay, _, _ = await _reset(client, account, {"recovery_grant": grant})
        assert replay.status_code == 400
    finally:
        set_recovery_hsm_client_for_tests(previous)


async def _rotate_family_key(family_id: uuid.UUID) -> dict[uuid.UUID, bytes]:
    """What a key rotation leaves in SQL: the family at the next epoch, and every member's
    wrap replaced by one of the NEW key (sealed to the public key that member had then)."""
    from app.models.family_key import FamilyKey

    async with appdb.SessionLocal() as db:
        fk = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
        fk.key_epoch += 1
        rows = list(
            await db.scalars(select(FamilyMemberKey).where(FamilyMemberKey.family_id == family_id))
        )
        fresh = {row.user_id: os.urandom(1276) for row in rows}
        for row in rows:
            await db.delete(row)
        await db.flush()
        for user_id, wrapped in fresh.items():
            db.add(
                FamilyMemberKey(
                    family_id=family_id,
                    user_id=user_id,
                    key_epoch=fk.key_epoch,
                    wrapped_vk=wrapped,
                    signer_user_id=user_id,
                    signature=b"",
                )
            )
        await db.commit()
        return fresh


async def test_a_key_rotated_after_staging_refuses_the_release_for_a_sole_holder(client, mail):
    """Up to 72 hours pass between stage and release. If the family key rotated meanwhile the
    staged wrap is for a dead epoch: applying the reset would leave the only holder of the
    current key with a wrap nobody can open. The release is refused and the hold cancelled;
    nothing is deleted or replaced."""
    from app.models.audit import AuditAction, AuditLog

    account = await register(client, email="reset-rotated@example.com", password=PASSWORD)
    email, uid, fid = account["email"], account["user_id"], account["family_id"]
    token = await _reset_token(client, mail, email)
    finished, _, _ = await _reset(client, account, {"reset_token": token}, keys=_own_keys(account))
    assert finished.status_code == 200 and finished.json()["held"] is True

    rotated = await _rotate_family_key(fid)  # the real owner is active: they rotated the key
    before = await _snapshot(uid)
    assert before["wraps"] == {str(fid): rotated[uid]}

    await _backdate_hold(uid)
    assert await _release_due() == 0  # refused
    after = await _snapshot(uid)
    assert {k: v for k, v in after.items() if k != "staged"} == {
        k: v for k, v in before.items() if k != "staged"
    }  # record, key pair, wrapped keys and the ONLY current wrap: all untouched
    assert after["staged"] is None
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(PasswordResetHold)) == 0
        assert (await db.get(User, uid)).rekeyed_family_wraps is None
        reason = await db.scalar(
            select(AuditLog.reason).where(
                AuditLog.action == AuditAction.password_reset_hold_cancelled,
                AuditLog.actor_id == str(uid),
            )
        )
    assert reason == holds.CANCELLED_AT_RELEASE
    await mail.flush()  # never silent: the owner was promised a new password
    told = [m for m in mail.to(email) if "was cancelled" in m["subject"]]
    assert len(told) == 1
    assert "a family's encryption key changed" in told[0]["text"]
    assert "request a new reset link" in told[0]["text"]
    assert await _release_due() == 0  # cancelled, not retried
    old, _ = await login(client, email=email, password=PASSWORD)
    assert old.status_code == 200
    new, _ = await login(client, email=email, password=NEW_PASSWORD)
    assert new.status_code == 401


async def test_applying_a_reset_never_deletes_a_wrap_it_does_not_replace(client, mail):
    """The service contract itself, for any caller: a credential that does not cover the
    only openable copy of a family key is refused before anything changes; one that covers
    the current epoch replaces exactly that wrap."""
    account = await register(client, email="reset-apply@example.com", password=PASSWORD)
    uid, fid = account["user_id"], account["family_id"]
    before = await _snapshot(uid)
    credential = {
        "cred_version": 2,
        "opaque_record": b64u_encode(b"\x02" + os.urandom(129)),
        "has_secret_key": False,
        "pub_user_kem": b64u_encode(xwing_keygen().public_key),
        "pub_user_sign": b64u_encode(os.urandom(32)),
        "wrapped_user_keys": b64u_encode(os.urandom(93)),
        "wrapped_vk_journal": None,
        "family_keys": [],
    }
    stale = {
        "family_id": str(fid),
        "key_epoch": 7,  # not the family's current epoch
        "wrapped_vk": b64u_encode(os.urandom(1276)),
        "signature": b64u_encode(os.urandom(64)),
    }
    for family_keys in ([], [stale]):
        async with appdb.SessionLocal() as db:
            user = await db.get(User, uid)
            assert await holds.unprotected_sole_families(
                db, uid, {**credential, "family_keys": family_keys}
            ) == [fid]
            with pytest.raises(holds.SoleKeyHolderError):
                await holds.apply_opaque_reset_locked(
                    db, user, {**credential, "family_keys": family_keys}, now=datetime.now(UTC)
                )
            await db.rollback()
        assert await _snapshot(uid) == before

    current = {**stale, "key_epoch": 1}
    async with appdb.SessionLocal() as db:
        user = await db.get(User, uid)
        await holds.apply_opaque_reset_locked(
            db, user, {**credential, "family_keys": [current]}, now=datetime.now(UTC)
        )
        await db.commit()
    after = await _snapshot(uid)
    assert after["wraps"] == {str(fid): b64u_decode(current["wrapped_vk"])}
    async with appdb.SessionLocal() as db:
        assert (await db.get(User, uid)).rekeyed_family_wraps is None
