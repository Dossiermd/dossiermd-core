"""End-to-end tests for TNO v3 OPAQUE auth, VaultGrant custody, Strict TNO, and 72h recovery-hsm."""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import time
import uuid

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import Request
from sqlalchemy import select

import app.db as _appdb
from app.api.opaque_auth import opaque_dummy_seed
from app.models.family_key import FamilyKey
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.security.envelope import wrap_key_to_xwing
from app.security.key_commitment import commit_private, commit_standard
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    generate_client_secret_key,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    oprf_blind,
    unwrap_user_private_bundle,
    wrap_user_private_bundle,
)
from app.security.vault_grant import (
    SignedGrantEpoch,
    VaultKeyBundle,
    seal_vault_grant,
    verify_grant_epoch,
)
from app.security.xwing import xwing_keygen, xwing_keygen_derand
from app.services.recovery_hsm_client import RecoveryHsmClient, set_recovery_hsm_client_for_tests
from recovery_hsm.main import (
    RecoveryHsmState,
    create_recovery_hsm_app,
    seal_tier1_to_recovery,
    unseal_tier1_from_recovery_release,
)
from tests.account_acceptance import valid_acceptance

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


async def _mint_reset_token(client: httpx.AsyncClient, mail, email: str) -> str:
    """Mint a genuine reset token through ``/auth/request-reset`` and the mailed link."""
    reply = await client.post("/auth/request-reset", json={"email": email})
    assert reply.status_code == 204, reply.text
    await mail.flush()
    for message in reversed(mail.to(email)):
        hit = re.search(r"/reset[?#]token=([^\s&]+)", message["text"])
        if hit:
            return hit.group(1)
    raise AssertionError(f"no reset link was mailed to {email}")


async def _opaque_register_helper(
    client: httpx.AsyncClient,
    *,
    email: str,
    password: str,
    secret_key: str | None = None,
    strict_tno: bool = False,
) -> dict:
    """Sign up through OPAQUE as a device would, sending the family's key commitments."""
    blind_scalar, blinded = oprf_blind(password, secret_key=secret_key)
    r1 = await client.post(
        "/auth/opaque/register/start",
        json={
            "email": email,
            "blinded_element": b64u_encode(blinded),
            "display_name": "Alice Patient",
            "family_name": "Alice Unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert r1.status_code == 200, r1.text
    start_data = r1.json()
    user_id = uuid.UUID(start_data["user_id"])
    family_id = uuid.UUID(start_data["family_id"])

    rec, muk = opaque_client_finish_registration(
        password,
        blind_scalar,
        b64u_decode(start_data["evaluated_element"]),
        b64u_decode(start_data["server_public_key"]),
        user_identity=email.lower(),
        secret_key=secret_key,
    )

    user_xwing_seed = os.urandom(32)
    user_ed_seed = os.urandom(32)
    user_xwing_kp = xwing_keygen_derand(user_xwing_seed)
    user_ed_sk = Ed25519PrivateKey.from_private_bytes(user_ed_seed)
    user_ed_pub = user_ed_sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    wrapped_user = wrap_user_private_bundle(
        muk, xwing_seed=user_xwing_seed, ed25519_seed=user_ed_seed, user_id_str=str(user_id)
    )

    dk_std = os.urandom(32)
    dk_priv = os.urandom(32)
    pv_seed = os.urandom(32)
    pvp_seed = os.urandom(32)
    pv_kp = xwing_keygen_derand(pv_seed)
    pvp_kp = xwing_keygen_derand(pvp_seed)

    vk_aad = f"fmk:v3:{family_id}:{user_id}:1".encode("ascii")
    vk_bundle = dk_std + pv_seed + dk_priv + pvp_seed
    wrapped_vk = wrap_key_to_xwing(user_xwing_kp.public_key, vk_bundle, aad=vk_aad)
    wrapped_vk_sig = user_ed_sk.sign(b"dm-fmk-sig-v3|" + vk_aad + b"|" + wrapped_vk)
    pv_sig = user_ed_sk.sign(f"dm-pv-sig-v3|{family_id}|1|1|".encode("ascii") + pv_kp.public_key)
    pvp_sig = user_ed_sk.sign(f"dm-pv-sig-v3|{family_id}|1|2|".encode("ascii") + pvp_kp.public_key)

    escrow_b64 = None
    if not strict_tno and start_data.get("pub_recovery"):
        pub_rec = b64u_decode(start_data["pub_recovery"])
        escrow_b64 = b64u_encode(
            seal_tier1_to_recovery(
                pub_rec,
                family_id=family_id,
                owner_user_id=user_id,
                email=email,
                dk_standard=dk_std,
                priv_vault_seed=pv_seed,
            )
        )

    r2 = await client.post(
        "/auth/opaque/register/finish",
        json={
            "ceremony_id": start_data["ceremony_id"],
            "opaque_record": b64u_encode(rec.to_bytes()),
            "has_secret_key": bool(secret_key),
            "pub_user_kem": b64u_encode(user_xwing_kp.public_key),
            "pub_user_sign": b64u_encode(user_ed_pub),
            "wrapped_user_keys": b64u_encode(wrapped_user),
            "pub_vault": b64u_encode(pv_kp.public_key),
            "pub_vault_owner_sig": b64u_encode(pv_sig),
            "pub_vault_private": b64u_encode(pvp_kp.public_key),
            "pub_vault_private_owner_sig": b64u_encode(pvp_sig),
            "wrapped_vk": b64u_encode(wrapped_vk),
            "wrapped_vk_sig": b64u_encode(wrapped_vk_sig),
            # Shape-faithful to 0x04 Argon2id recovery wrap: 0x04 || salt(16) || nonce(12) || ct(144).
            "recovery_wrapped": b64u_encode(b"\x04" + os.urandom(16 + 12 + 144)),
            "strict_tno": strict_tno,
            "recovery_hsm_wrapped": escrow_b64,
            "kc_std": b64u_encode(commit_standard(dk_std, family_id, 1)),
            "kc_priv": b64u_encode(commit_private(dk_priv, family_id, 1)),
        },
    )
    assert r2.status_code == 201, r2.text
    return {
        "user_id": user_id,
        "family_id": family_id,
        "tokens": r2.json(),
        "dk_std": dk_std,
        "dk_priv": dk_priv,
        "pv_seed": pv_seed,
        "pvp_seed": pvp_seed,
        "user_xwing_seed": user_xwing_seed,
        "user_ed_seed": user_ed_seed,
    }


async def _opaque_login_helper(
    client: httpx.AsyncClient,
    *,
    email: str,
    password: str,
    secret_key: str | None = None,
) -> tuple[int, dict, bytes | None]:
    c_state = opaque_client_start_login(
        password, user_identity=email.lower(), secret_key=secret_key
    )
    r1 = await client.post(
        "/auth/opaque/login/start",
        json={"email": email, "ke1": b64u_encode(c_state.ke1)},
    )
    assert r1.status_code == 200, r1.text
    ke2 = b64u_decode(r1.json()["ke2"])
    cid = r1.json()["ceremony_id"]
    try:
        ke3, muk, _ = opaque_client_finish_login(c_state, ke2)
    except Exception:
        # Wrong password fails client-side envelope unwrap or server MAC; send synthetic bad KE3
        # to exercise server-side KE3 rejection too.
        ke3, muk = os.urandom(32), None
    r2 = await client.post(
        "/auth/opaque/login/finish",
        json={"ceremony_id": cid, "ke3": b64u_encode(ke3)},
    )
    return r2.status_code, r2.json(), muk


async def test_opaque_signup_login_and_vault_grant_roundtrip(client):
    epoch_resp = await client.get("/auth/vault-epoch")
    assert epoch_resp.status_code == 200
    epoch = SignedGrantEpoch.from_header_dict(epoch_resp.json()["epoch"])
    verify_grant_epoch(epoch)

    reg = await _opaque_register_helper(
        client, email="tno-alice@example.com", password="Correct-Horse-Battery-99!"
    )
    fid = reg["family_id"]
    uid = reg["user_id"]

    # Verify zero standing family DEK or password hash in SQL
    async with _appdb.SessionLocal() as db:
        u_row = await db.get(User, uid)
        fk_row = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        from app.security.passwords import verify_password

        assert u_row is not None
        assert u_row.password_hash.startswith("$argon2id$")
        assert not verify_password("Correct-Horse-Battery-99!", u_row.password_hash)
        assert u_row.opaque_record is not None and len(u_row.opaque_record) == 130
        assert fk_row is not None
        assert fk_row.custody_mode == "tno_v3"
        assert fk_row.wrapped_dek == b""

    # Login via OPAQUE and unwrap vault keys from GET /auth/vault-keys
    code, login_out, muk = await _opaque_login_helper(
        client, email="tno-alice@example.com", password="Correct-Horse-Battery-99!"
    )
    assert code == 200
    assert muk is not None
    access = login_out["access_token"]

    vk_resp = await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {access}"})
    assert vk_resp.status_code == 200
    vk_data = vk_resp.json()
    xw_seed, _ = unwrap_user_private_bundle(
        muk, b64u_decode(vk_data["wrapped_user_keys"]), user_id_str=str(uid)
    )
    assert xw_seed == reg["user_xwing_seed"]

    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )

    # Accessing TNO v3 members WITHOUT X-Vault-Grant -> HTTP 428 vault_locked (display_name encrypted!)
    members_locked = await client.get(
        f"/families/{fid}/members", headers={"Authorization": f"Bearer {access}"}
    )
    assert members_locked.status_code == 428
    assert members_locked.json()["detail"]["code"] == "vault_locked"

    members_path = f"/families/{fid}/members"
    members_grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=access,
        method="GET",
        path=members_path,
        timestamp=int(time.time()),
    )
    members_resp = await client.get(
        members_path, headers={"Authorization": f"Bearer {access}", "X-Vault-Grant": members_grant}
    )
    assert members_resp.status_code == 200
    assert members_resp.json()[0]["display_name"] == "Alice Patient"
    member_id = members_resp.json()[0]["id"]

    locked_write = await client.post(
        f"/families/{fid}/records",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Hypertension Stage 1",
            "data": {"status": "active"},
        },
    )
    assert locked_write.status_code == 428
    assert locked_write.json()["detail"]["code"] == "vault_locked"

    # Valid X-Vault-Grant -> creates encrypted medical record end-to-end!
    post_path = f"/families/{fid}/records"
    post_grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=access,
        method="POST",
        path=post_path,
        timestamp=int(time.time()),
    )
    created = await client.post(
        post_path,
        headers={"Authorization": f"Bearer {access}", "X-Vault-Grant": post_grant},
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Hypertension Stage 1",
            "data": {"status": "active"},
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["title"] == "Hypertension Stage 1"

    # Reading existing encrypted rows WITHOUT X-Vault-Grant -> HTTP 428 vault_locked
    locked_resp = await client.get(post_path, headers={"Authorization": f"Bearer {access}"})
    assert locked_resp.status_code == 428
    assert locked_resp.json()["detail"]["code"] == "vault_locked"

    # Stale kid -> HTTP 428 vault_grant_stale (NEVER 401/403!)
    from app.security.khs_client import get_khs_client

    stale_epoch = get_khs_client().sign_local_epoch(
        kid="deadbeefdeadbeef",
        issued_at=epoch.issued_at,
        expires_at=epoch.expires_at,
        epoch_public_key=epoch.public_key,
    )
    stale_grant = seal_vault_grant(
        epoch=stale_epoch,
        bundle=bundle,
        bearer_token=access,
        method="GET",
        path=post_path,
        timestamp=int(time.time()),
    )
    stale_resp = await client.get(
        post_path,
        headers={"Authorization": f"Bearer {access}", "X-Vault-Grant": stale_grant},
    )
    assert stale_resp.status_code == 428
    assert stale_resp.json()["detail"]["code"] == "vault_grant_stale"

    # Valid X-Vault-Grant -> decrypts and returns the record!
    get_grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=access,
        method="GET",
        path=post_path,
        timestamp=int(time.time()),
    )
    listed = await client.get(
        post_path,
        headers={"Authorization": f"Bearer {access}", "X-Vault-Grant": get_grant},
    )
    assert listed.status_code == 200
    assert [r["title"] for r in listed.json()] == ["Hypertension Stage 1"]


async def _opaque_rebind_proof_helper(
    client: httpx.AsyncClient,
    *,
    access: str,
    family_id: uuid.UUID,
    email: str,
    password: str,
    secret_key: str | None = None,
) -> tuple[str, str]:
    c_state = opaque_client_start_login(
        password, user_identity=email.lower(), secret_key=secret_key
    )
    r1 = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={"family_id": str(family_id), "rebind_ke1": b64u_encode(c_state.ke1)},
    )
    assert r1.status_code == 200, r1.text
    s1 = r1.json()
    ke3, _, _ = opaque_client_finish_login(c_state, b64u_decode(s1["rebind_ke2"]))
    return str(s1["rebind_ceremony_id"]), b64u_encode(ke3)


def _unmasks_as_dummy(ke2: bytes, seed: bytes, email: str) -> bool:
    """Unmask KE2 the way an attacker holding ``seed`` would, and compare the envelope."""
    import hashlib
    import hmac

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

    masking_nonce, masked = ke2[33:65], ke2[65:162]
    mask_key = hmac.new(seed, b"dummy-mask|" + email.encode(), hashlib.sha256).digest()
    pad = HKDFExpand(
        algorithm=hashes.SHA256(), length=len(masked), info=masking_nonce + b"CredentialResponsePad"
    ).derive(mask_key)
    clear = bytes(a ^ b for a, b in zip(masked, pad, strict=True))
    envelope = hmac.new(seed, b"dummy-env|" + email.encode(), hashlib.sha512).digest()
    return clear[33:] == envelope


async def test_opaque_dummy_seed_follows_the_server_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import SecretStr

    from app.config import get_settings
    from app.security.opaque import opaque_server_respond_login

    first = opaque_dummy_seed()
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("another-" + "x" * 40))
    assert opaque_dummy_seed() != first
    ke1 = opaque_client_start_login("pw", user_identity="nobody@example.com").ke1
    with pytest.raises(ValueError):
        opaque_server_respond_login(
            ke1,
            oprf_scalar=5,
            server_static_priv=7,
            server_static_pub=b"\x02" + b"\x00" * 32,
            record=None,
            user_identity="nobody@example.com",
        )


async def test_a_sign_in_that_expired_is_refused_not_an_error(client):
    """The ceremony lasts two minutes: a finish after that names no account at all."""
    late = await client.post(
        "/auth/opaque/login/finish",
        json={"ceremony_id": "x" * 22, "ke3": b64u_encode(b"\x00" * 32)},
    )
    assert late.status_code == 401, late.text
    assert late.json()["detail"] == "invalid credentials"


async def test_opaque_anti_enumeration_and_ke3_only_failure_ledger(client):
    await _opaque_register_helper(
        client, email="victim@example.com", password="Victim-Strong-Password-12!"
    )

    # Unknown email returns structurally identical 259-byte KE2
    unknown_state = opaque_client_start_login(
        "Any-Password-Here-1!", user_identity="nobody@example.com"
    )
    r_unknown = await client.post(
        "/auth/opaque/login/start",
        json={"email": "nobody@example.com", "ke1": b64u_encode(unknown_state.ke1)},
    )
    assert r_unknown.status_code == 200
    ke2_unknown = b64u_decode(r_unknown.json()["ke2"])
    assert len(ke2_unknown) == 259

    # The dummy record is keyed by a server secret: the seed the source used to ship as a
    # default cannot unmask it, so the KE2 says nothing about whether the address exists.
    assert not _unmasks_as_dummy(
        ke2_unknown, b"dummy-seed-default-32-bytes-0000", "nobody@example.com"
    )
    assert _unmasks_as_dummy(ke2_unknown, opaque_dummy_seed(), "nobody@example.com")

    # Start -> valid finish refunds the start charge and never exhausts the account budget
    for _ in range(8):
        good_code, _, _ = await _opaque_login_helper(
            client, email="victim@example.com", password="Victim-Strong-Password-12!"
        )
        assert good_code == 200

    # Wrong password on real account fails KE3 with 401
    bad_code, _, _ = await _opaque_login_helper(
        client, email="victim@example.com", password="Wrong-Password-Attempt-99!"
    )
    assert bad_code == 401

    # Repeated /opaque/login/start without finish exhausts the per-account attempt budget -> 429
    statuses = []
    for _ in range(10):
        spam = opaque_client_start_login("Spam-Guess!", user_identity="victim@example.com")
        sr = await client.post(
            "/auth/opaque/login/start",
            json={"email": "victim@example.com", "ke1": b64u_encode(spam.ke1)},
        )
        statuses.append(sr.status_code)
    assert 429 in statuses, f"expected 429 from repeated unfinished login starts, got {statuses}"


async def test_opaque_secret_key_and_strict_tno_toggle(client):
    sk = generate_client_secret_key()
    reg = await _opaque_register_helper(
        client,
        email="strict-owner@example.com",
        password="Strict-Vault-Password-88!",
        secret_key=sk,
        strict_tno=False,
    )
    access = reg["tokens"]["access_token"]
    fid = reg["family_id"]

    # Password WITHOUT the 31-char Secret Key is rejected
    no_sk_code, _, _ = await _opaque_login_helper(
        client, email="strict-owner@example.com", password="Strict-Vault-Password-88!"
    )
    assert no_sk_code == 401

    # Password WITH the 31-char Secret Key succeeds
    with_sk_code, _, _ = await _opaque_login_helper(
        client,
        email="strict-owner@example.com",
        password="Strict-Vault-Password-88!",
        secret_key=sk,
    )
    assert with_sk_code == 200

    # Toggle Strict TNO ON without credential proof -> refused (400)
    toggle_no_proof = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={"family_id": str(fid), "strict_tno": True},
    )
    assert toggle_no_proof.status_code == 400

    # Toggle Strict TNO ON with verified KE1/KE3 proof -> wipes any recovery_hsm_wrapped blob
    rcid, rke3 = await _opaque_rebind_proof_helper(
        client,
        access=access,
        family_id=fid,
        email="strict-owner@example.com",
        password="Strict-Vault-Password-88!",
        secret_key=sk,
    )
    toggle = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "strict_tno": True,
            "rebind_ceremony_id": rcid,
            "rebind_ke3": rke3,
        },
    )
    assert toggle.status_code == 200, toggle.text
    assert toggle.json()["strict_tno"] is True
    assert toggle.json()["recovery_escrow_active"] is False


async def test_recovery_hsm_72h_hold_early_425_cancel_and_sealed_release(client, mail, monkeypatch):
    fake_now = [1_750_000_000]
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(
        seed=os.urandom(32),
        service_token=hsm_token,
        db_path=":memory:",
        clock=lambda: fake_now[0],
    )
    hsm_app = create_recovery_hsm_app(hsm_state)
    hsm_transport = httpx.ASGITransport(app=hsm_app)

    from pydantic import SecretStr

    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(hsm_token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)

    prev_client = RecoveryHsmClient()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=hsm_transport))
    try:
        reg = await _opaque_register_helper(
            client,
            email="escrow-user@example.com",
            password="Initial-Password-77!",
            strict_tno=False,
        )
        fid = reg["family_id"]
        uid = reg["user_id"]

        client_rec_kp = xwing_keygen()
        # The escrow start is gated on a genuine emailed reset proof — no token, no hold.
        no_proof = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "escrow-user@example.com",
                "pub_client_rec": b64u_encode(client_rec_kp.public_key),
            },
        )
        assert no_proof.status_code == 400, no_proof.text
        reset_token = await _mint_reset_token(client, mail, "escrow-user@example.com")
        start_resp = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "escrow-user@example.com",
                "pub_client_rec": b64u_encode(client_rec_kp.public_key),
                "reset_token": reset_token,
            },
        )
        assert start_resp.status_code == 201, start_resp.text
        hold_id = start_resp.json()["hold_id"]

        # Simulate full Postgres compromise backdating PasswordResetHold.release_at!
        async with _appdb.SessionLocal() as db:
            hold_row = await db.scalar(
                select(PasswordResetHold).where(PasswordResetHold.user_id == uid)
            )
            assert hold_row is not None
            from datetime import UTC, datetime, timedelta

            hold_row.release_at = datetime.now(UTC) - timedelta(days=10)
            await db.commit()

        # Even with Postgres backdated, recovery-hsm's independent clock refuses at +71h!
        fake_now[0] += 71 * 3600
        early = await client.post(
            "/auth/recovery-escrow/release",
            json={"email": "escrow-user@example.com", "hold_id": hold_id},
        )
        assert early.status_code == 425

        # Advance past 72 hours -> recovery-hsm releases Tier-1 sealed to client_rec_kp
        fake_now[0] += 2 * 3600
        rel = await client.post(
            "/auth/recovery-escrow/release",
            json={"email": "escrow-user@example.com", "hold_id": hold_id},
        )
        assert rel.status_code == 200, rel.text
        bundles = rel.json()["families"]
        assert len(bundles) == 1
        rec_dk_std, rec_pv_seed = unseal_tier1_from_recovery_release(
            client_rec_kp,
            family_id=fid,
            hold_id=hold_id,
            sealed_bundle=b64u_decode(bundles[0]["sealed_bundle"]),
        )
        assert rec_dk_std == reg["dk_std"]
        assert rec_pv_seed == reg["pv_seed"]
    finally:
        set_recovery_hsm_client_for_tests(prev_client)


# Executed only against real stores: the anonymous global script needs Redis, and the family
# leases are PostgreSQL advisory locks (``family_kdf_engine`` returns no engine for SQLite).
_REAL_STORE_ONLY = frozenset(
    {"anonymous.global", "kdf.family", "auth.work.family", "invitation.graduation.family"}
)
# Every operation this node is the reviewed admission regression for.
_TNO_ADMISSION_OPERATIONS = (
    ("GET", "/auth/vault-epoch"),
    ("GET", "/auth/vault-keys"),
    ("POST", "/auth/opaque/register/start"),
    ("POST", "/auth/opaque/register/finish"),
    ("POST", "/auth/opaque/login/start"),
    ("POST", "/auth/opaque/login/finish"),
    ("POST", "/auth/strict-tno"),
    ("POST", "/auth/recovery-escrow/start"),
    ("POST", "/auth/recovery-escrow/release"),
    ("POST", "/auth/opaque/reauth/start"),
    ("POST", "/auth/opaque/reauth/finish"),
    ("POST", "/auth/opaque/change-password/start"),
    ("POST", "/auth/opaque/change-password/finish"),
    ("POST", "/auth/opaque/invitations/start"),
    ("POST", "/auth/opaque/invitations/finish"),
    ("POST", "/auth/opaque/reset/start"),
    ("POST", "/auth/opaque/reset/finish"),
    ("GET", "/units/{family_id}/member-keys/public"),
    ("POST", "/units/{family_id}/member-keys"),
    ("POST", "/family-claims/start"),
    ("GET", "/units/{family_id}/recovery-phrase/wrap"),
    ("GET", "/families/{family_id}/key-change"),
)


@contextlib.contextmanager
def _admission_evidence(monkeypatch, node: str):
    """The recorder of this node's executed admission: the strict lane's own when it is
    installed, else one installed for this test with ``node`` as the regression."""
    from app.services import admission_observer
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    held = getattr(admission_observer.recorder, "__self__", None)
    if isinstance(held, AdmissionEvidence):
        yield held, regression_node.get()
        return
    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    token = regression_node.set(node)
    try:
        yield evidence, node
    finally:
        regression_node.reset(token)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.security_foundation
async def test_tno_route_admission_enforcement(
    pg_client, mail, monkeypatch, real_auth_redis, request
):
    """Regression evidence node executing closed admission across every TNO auth route, and
    asserting that each reviewed limiter and payload bound of each route really ran: the real
    Redis scripts (the anonymous global budget among them) and the PostgreSQL family leases,
    in the strict lane."""
    await _tno_admission_flow(
        pg_client, mail, monkeypatch, real_auth_redis, request.node.nodeid, real_stores=True
    )


async def test_tno_route_admission_enforcement_in_memory(client, mail, monkeypatch, request):
    """The same flow on SQLite against the in-memory store, in every ordinary run: every
    control except the four only real stores can execute."""
    from tests.test_auth_step_up import MemoryRedis

    await _tno_admission_flow(
        client, mail, monkeypatch, MemoryRedis(), request.node.nodeid, real_stores=False
    )


async def _tno_admission_flow(
    client, mail, monkeypatch, admission_store, node_id: str, *, real_stores: bool
) -> None:
    from app.deps import get_redis
    from app.main import app
    from tests.conftest import _INVITATION_PATHS

    # The PostgreSQL database is additive: every account this flow makes is new to it.
    tag = uuid.uuid4().hex[:8]
    tno_email, owner_email = f"admit-tno-{tag}@example.com", f"admit-owner-{tag}@example.com"
    join_email, parent_email = f"admit-join-{tag}@example.com", f"admit-parent-{tag}@example.com"
    kid_email = f"admit-kid-{tag}@example.com"
    prev = app.dependency_overrides.get(get_redis)

    def store(request: Request):
        # Invitation handles live in the functional client's handle store.
        path = request.url.path
        if prev is not None and (path.startswith("/capabilities/") or path in _INVITATION_PATHS):
            return prev(request)
        return admission_store

    app.dependency_overrides[get_redis] = store
    recording = contextlib.ExitStack()
    evidence, node = recording.enter_context(_admission_evidence(monkeypatch, node_id))
    try:
        ep = await client.get("/auth/vault-epoch")
        assert ep.status_code == 200

        reg = await _opaque_register_helper(
            client, email=tno_email, password="Admission-Password-123!"
        )
        access = reg["tokens"]["access_token"]
        fid = reg["family_id"]

        code, _, _ = await _opaque_login_helper(
            client, email=tno_email, password="Admission-Password-123!"
        )
        assert code == 200

        vk = await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {access}"})
        assert vk.status_code == 200

        wrap = await client.get(
            f"/units/{fid}/recovery-phrase/wrap", headers={"Authorization": f"Bearer {access}"}
        )
        assert wrap.status_code == 200, wrap.text

        change = await client.get(
            f"/families/{fid}/key-change", headers={"Authorization": f"Bearer {access}"}
        )
        assert change.status_code == 200, change.text

        rcid, rke3 = await _opaque_rebind_proof_helper(
            client,
            access=access,
            family_id=fid,
            email=tno_email,
            password="Admission-Password-123!",
        )
        st = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": True,
                "rebind_ceremony_id": rcid,
                "rebind_ke3": rke3,
            },
        )
        assert st.status_code == 200

        # The member-key routes: the public-key read and a signed wrap. The owner already
        # holds the family key, so the wrap is refused after its admission ran.
        from tests.test_tno_member_key_overwrite import _wrap

        wrapped, _ = await _wrap(client, signer=reg, fid=fid, target=reg, bundle=os.urandom(96))
        assert wrapped.status_code in (201, 409), wrapped.text

        # The restored-family claim start: no link was issued, so it is refused after its
        # admission ran.
        started = await client.post(
            "/family-claims/start",
            headers={"Authorization": f"Bearer {access}"},
            json={"family_id": str(uuid.uuid4()), "token": "x" * 43},
        )
        assert started.status_code == 400, started.text

        reset_token = await _mint_reset_token(client, mail, tno_email)
        esc_start = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": tno_email,
                "pub_client_rec": b64u_encode(os.urandom(1216)),
                "reset_token": reset_token,
            },
        )
        assert esc_start.status_code in (400, 404)

        esc_rel = await client.post(
            "/auth/recovery-escrow/release",
            json={
                "email": tno_email,
                "hold_id": "00000000-0000-0000-0000-000000000000",
            },
        )
        assert esc_rel.status_code in (400, 404)

        # The zero-knowledge account flows added beside them: each runs its closed admission
        # before any lookup, whatever it then refuses.
        bearer = {"Authorization": f"Bearer {access}"}
        proof_state = opaque_client_start_login("Admission-Password-123!", user_identity=tno_email)
        _, blinded = oprf_blind("Admission-Next-Password-456!")
        reauth = await client.post(
            "/auth/opaque/reauth/start", headers=bearer, json={"ke1": b64u_encode(proof_state.ke1)}
        )
        assert reauth.status_code == 200, reauth.text
        settled = await client.post(
            "/auth/opaque/reauth/finish",
            headers=bearer,
            json={
                "ceremony_id": reauth.json()["ceremony_id"],
                "ke3": b64u_encode(
                    opaque_client_finish_login(proof_state, b64u_decode(reauth.json()["ke2"]))[0]
                ),
            },
        )
        assert settled.status_code == 204, settled.text
        change = await client.post(
            "/auth/opaque/change-password/start",
            headers=bearer,
            json={"ke1": b64u_encode(proof_state.ke1), "blinded_element": b64u_encode(blinded)},
        )
        assert change.status_code == 200, change.text
        change_done = await client.post(
            "/auth/opaque/change-password/finish",
            headers=bearer,
            json={
                "ceremony_id": change.json()["ceremony_id"],
                "ke3": b64u_encode(os.urandom(32)),
                "cred_version": change.json()["cred_version"],
                "opaque_record": b64u_encode(b"\x02" + os.urandom(129)),
                "wrapped_user_keys": b64u_encode(os.urandom(93)),
            },
        )
        assert change_done.status_code == 400  # a KE3 that proves nothing
        # The invitation and reset twins run whole: a refused or malformed request stops
        # before the per-invitation, inbox-mail, graduation and move-out budgets.
        from tests.capability_client import handle_headers
        from tests.test_tno_account_invitations import _finish_body, _invite, _start
        from tests.test_tno_account_reset import _own_keys, _reset, _reset_token
        from tests.test_tno_account_support import ceremony_secret, register, sent_code

        invitee_password = "A-Different-Invitee-Phrase-9!"

        async def accept(invitation_token: str, email: str, *, kind: str, name: str | None):
            handle = await handle_headers(client, "invite", invitation_token)
            secret = ceremony_secret()
            started, blind = await _start(
                client, handle, password=invitee_password, secret=secret, kind=kind, name=name
            )
            assert started.status_code == 202, started.text
            await mail.flush()
            body, _ = _finish_body(
                started.json(),
                blind,
                email=email,
                password=invitee_password,
                secret=secret,
                code=sent_code(mail, email),
            )
            finished = await client.post(
                "/auth/opaque/invitations/finish", headers=handle, json=body
            )
            assert finished.status_code == 201, finished.text
            return finished.json()

        owner = await register(client, email=owner_email, password="Admission-Password-123!")
        joined = await _invite(client, owner, join_email)
        assert (await accept(joined["token"], join_email, kind="join", name="Sam"))[
            "kind"
        ] == "accepted"

        staged, _, _ = await _reset(
            client,
            owner,
            {"reset_token": await _reset_token(client, mail, owner["email"])},
            keys=_own_keys(owner),
        )
        assert staged.status_code == 200, staged.text

        # A graduation spends the handover budgets too. The inviting family is a password-era
        # one, which only compat custody can create: pinned for the rest of this node.
        from app.config import get_settings

        monkeypatch.setattr(get_settings(), "tno_mode", "compat")
        parent = await client.post(
            "/auth/register",
            json={
                "email": parent_email,
                "password": "parent correct horse battery",
                "display_name": "Parent",
                "family_name": "Parent Unit",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
        assert parent.status_code == 201, parent.text
        parent_auth = {"Authorization": f"Bearer {parent.json()['access_token']}"}
        unit = (await client.get("/me", headers=parent_auth)).json()["units"][0]["id"]
        kid = await client.post(
            f"/families/{unit}/members",
            headers=parent_auth,
            json={"display_name": "Grown Kid", "relationship_label": "Son"},
        )
        assert kid.status_code == 201, kid.text
        handover = await client.post(
            f"/families/{unit}/members/{kid.json()['id']}/graduation-invite",
            headers=parent_auth,
            json={"email": kid_email},
        )
        assert handover.status_code == 201, handover.text
        graduated = await accept(handover.json()["token"], kid_email, kind="graduation", name=None)
        assert graduated["kind"] == "graduated"
    finally:
        recording.close()
        if prev is not None:
            app.dependency_overrides[get_redis] = prev
        else:
            app.dependency_overrides.pop(get_redis, None)

    # Every limiter and payload bound the review claims for these routes was executed on the
    # route itself, by this node.
    from scripts.generate_route_policy import reviewed_policies
    from scripts.route_policy import OperationKey

    observed = evidence.observations[node]
    missing = []
    for method, path in _TNO_ADMISSION_OPERATIONS:
        key = OperationKey(method, path)
        policy = reviewed_policies()[key]
        expected = set(policy.limiter_ids) - (set() if real_stores else _REAL_STORE_ONLY)
        expected |= {bound.requirement for bound in policy.payload_bounds}
        missing += sorted(
            (method, path, control) for control in expected if ("api", control, key) not in observed
        )
    assert not missing, missing
    assert not evidence.violations


async def test_strict_tno_needs_the_enrolled_second_factor(client):
    """The rebind KE3 proves the password only: on an account with an authenticator app,
    turning strict mode on (wiping escrow and break-glass) also needs the code."""
    from app.security import totp

    email, password = "strict-factor@example.com", "Strict-Factor-Password-41!"
    reg = await _opaque_register_helper(client, email=email, password=password)
    access, fid = reg["tokens"]["access_token"], reg["family_id"]
    secret = totp.generate_secret()
    async with _appdb.SessionLocal() as session:
        row = await session.get(User, reg["user_id"])
        row.totp_enabled, row.totp_secret = True, secret
        await session.commit()

    async def toggle(**extra):
        rcid, rke3 = await _opaque_rebind_proof_helper(
            client, access=access, family_id=fid, email=email, password=password
        )
        return await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": True,
                "rebind_ceremony_id": rcid,
                "rebind_ke3": rke3,
                **extra,
            },
        )

    refused = await toggle()
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "two-factor code is required"
    async with _appdb.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk.strict_tno is False

    done = await toggle(totp_code=totp._hotp(secret, int(time.time()) // 30))
    assert done.status_code == 200, done.text
    assert done.json()["strict_tno"] is True


@pytest.mark.parametrize("email", ["abc", "   ", "a@b", "x y@example.com", "Ann <ann@example.com>"])
async def test_an_address_that_is_not_an_email_is_a_bad_request_not_a_crash(client, email):
    ke1 = b64u_encode(opaque_client_start_login("Any-Password-1!", user_identity="a").ke1)
    login = await client.post("/auth/opaque/login/start", json={"email": email, "ke1": ke1})
    register = await client.post(
        "/auth/opaque/register/start",
        json={
            "email": email,
            "blinded_element": ke1[:44],
            "display_name": "A",
            "family_name": "B",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert (login.status_code, register.status_code) == (422, 422)


async def test_a_punycode_address_keeps_its_spelling_through_sign_up_and_sign_in(client):
    email, password = "ann@xn--bcher-kva.com", "Punycode-Password-1!"
    await _opaque_register_helper(client, email=email, password=password)
    code, _, _ = await _opaque_login_helper(client, email=email, password=password)
    assert code == 200
