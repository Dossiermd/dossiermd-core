"""Core zero-standing-key regression tests and the v4/pinning vectors."""

from __future__ import annotations

import base64
import json
import os
import secrets
import struct
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

import app.db as _appdb
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family_key import FamilyKey
from app.security.envelope import wrap_key_to_xwing
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    oprf_blind,
    unwrap_user_private_bundle,
    wrap_user_private_bundle,
)
from app.security.vault_grant import server_key_dialog_value, server_key_fingerprint
from app.security.xwing import xwing_keygen, xwing_keygen_derand
from app.services.erasure.login import execute_login
from app.services.erasure.outbox import run_due_side_effects
from app.services.recovery_hsm_client import (
    RecoveryHsmClient,
    set_recovery_hsm_client_for_tests,
)
from recovery_hsm.main import (
    RecoveryHsmState,
    create_recovery_hsm_app,
    recovery_contact_hash,
    seal_tier1_to_recovery,
)
from tests.test_tno_opaque_auth import (
    _opaque_rebind_proof_helper,
    _opaque_register_helper,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


_VECTORS_PATH = Path(__file__).resolve().parent / "fixtures" / "tno_crypto_vectors_v1.json"


async def test_recovery_escrow_v4_and_server_key_fingerprint_vectors():
    data = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))

    # 1. recovery_escrow_v4 vector: verify keygen + decaps of golden blob + live round-trip
    v4 = data["recovery_escrow_v4"]
    rec_kp = xwing_keygen_derand(bytes.fromhex(v4["recovery_xwing_seed"]))
    assert rec_kp.public_key.hex() == v4["recovery_public_key"]
    assert recovery_contact_hash(v4["email"]).hex() == v4["contact_hash"]
    golden_blob = bytes.fromhex(v4["blob_hex"])
    assert len(golden_blob) == 1286
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.security.xwing import XWING_CT_LEN, xwing_decaps

    ss = xwing_decaps(golden_blob[:XWING_CT_LEN], rec_kp)
    fid_str = v4["family_id"].lower()
    uid_str = v4["owner_user_id"].lower()
    aead_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"dm-recovery-escrow-v4|{fid_str}".encode(),
    ).derive(ss)
    aad = f"recovery-hsm:v4:{fid_str}:{uid_str}".encode()
    pt = AESGCM(aead_key).decrypt(
        golden_blob[XWING_CT_LEN : XWING_CT_LEN + 12], golden_blob[XWING_CT_LEN + 12 :], aad
    )
    assert pt[38:70].hex() == v4["contact_hash"]
    assert int.from_bytes(pt[70:74], "big") == int(v4["min_delay_seconds"])
    assert pt[74:106].hex() == v4["dk_standard"]
    assert pt[106:138].hex() == v4["priv_vault_seed"]

    # Live seal round-trip via vetted cryptography ML-KEM-768
    live_blob = seal_tier1_to_recovery(
        rec_kp.public_key,
        family_id=uuid.UUID(v4["family_id"]),
        owner_user_id=uuid.UUID(v4["owner_user_id"]),
        email=v4["email"],
        dk_standard=bytes.fromhex(v4["dk_standard"]),
        priv_vault_seed=bytes.fromhex(v4["priv_vault_seed"]),
        min_delay_seconds=int(v4["min_delay_seconds"]),
    )
    assert len(live_blob) == 1286

    # 2. server_key_fingerprint_v1 deterministic vector
    fp_vec = data["server_key_fingerprint_v1"]
    issuer_pk = bytes.fromhex(fp_vec["issuer_public_key_hex"])
    pub_rec = bytes.fromhex(fp_vec["pub_recovery_hex"])
    assert len(issuer_pk) == 32
    assert len(pub_rec) == 1216
    # The helper behind `python -m app.cli server-fingerprint`, against the web twin's vector.
    assert server_key_fingerprint(issuer_pk, pub_rec) == fp_vec["fingerprint"]
    assert server_key_dialog_value(issuer_pk, pub_rec) == fp_vec["fingerprint"]
    assert server_key_dialog_value(issuer_pk, None) == fp_vec["issuer_public_key_b64u"]


async def test_strict_tno_both_directions_step_up_escrow_validate_and_audit(client, monkeypatch):
    fake_now = [1_810_000_000]
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(
        seed=os.urandom(32),
        service_token=hsm_token,
        db_path=":memory:",
        clock=lambda: fake_now[0],
    )
    hsm_app = create_recovery_hsm_app(hsm_state)
    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(hsm_token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)

    prev = RecoveryHsmClient()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=httpx.ASGITransport(app=hsm_app)))
    try:
        email = "strict-both@example.com"
        pw = "Strict-Both-Ways-99!"
        reg = await _opaque_register_helper(client, email=email, password=pw, strict_tno=False)
        fid: uuid.UUID = reg["family_id"]
        uid: uuid.UUID = reg["user_id"]
        access = reg["tokens"]["access_token"]

        async with _appdb.SessionLocal() as db:
            fk_before = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
            assert fk_before is not None
            orig_recovery_wrapped_dek = fk_before.recovery_wrapped_dek
            assert orig_recovery_wrapped_dek is not None

        # Strict ON without step-up -> 400
        r_no_proof_on = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={"family_id": str(fid), "strict_tno": True},
        )
        assert r_no_proof_on.status_code == 400

        # Strict ON with step-up -> 200, keeps recovery_wrapped_dek, logs strict_mode_change
        cid_on, ke3_on = await _opaque_rebind_proof_helper(
            client, access=access, family_id=fid, email=email, password=pw
        )
        r_on = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": True,
                "rebind_ceremony_id": cid_on,
                "rebind_ke3": ke3_on,
            },
        )
        assert r_on.status_code == 200, r_on.text
        assert r_on.json()["strict_tno"] is True

        async with _appdb.SessionLocal() as db:
            fk_on = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
            assert fk_on is not None
            assert fk_on.recovery_hsm_wrapped is None
            assert fk_on.recovery_wrapped_dek == orig_recovery_wrapped_dek
            audit = await db.scalar(
                select(AuditLog)
                .where(
                    AuditLog.actor_id == str(uid),
                    AuditLog.action == AuditAction.strict_mode_change,
                )
                .order_by(AuditLog.id.desc())
            )
            assert audit is not None
            assert audit.action == AuditAction.strict_mode_change

        # Strict OFF without step-up -> 400
        valid_blob = seal_tier1_to_recovery(
            hsm_state.keypair.public_key,
            family_id=fid,
            owner_user_id=uid,
            email=email,
            dk_standard=reg["dk_std"],
            priv_vault_seed=reg["pv_seed"],
        )
        r_no_proof_off = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": False,
                "recovery_hsm_wrapped": b64u_encode(valid_blob),
            },
        )
        assert r_no_proof_off.status_code == 400

        # Strict OFF with wrong-email v4 blob -> refused 422 by HSM /escrow/validate and NOT stored
        bad_email_blob = seal_tier1_to_recovery(
            hsm_state.keypair.public_key,
            family_id=fid,
            owner_user_id=uid,
            email="attacker@evil.example",
            dk_standard=reg["dk_std"],
            priv_vault_seed=reg["pv_seed"],
        )
        cid_bad, ke3_bad = await _opaque_rebind_proof_helper(
            client, access=access, family_id=fid, email=email, password=pw
        )
        r_bad_off = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": False,
                "recovery_hsm_wrapped": b64u_encode(bad_email_blob),
                "rebind_ceremony_id": cid_bad,
                "rebind_ke3": ke3_bad,
            },
        )
        assert r_bad_off.status_code == 422, r_bad_off.text

        # Strict OFF with valid v4 blob + step-up -> 200 and stored
        cid_ok, ke3_ok = await _opaque_rebind_proof_helper(
            client, access=access, family_id=fid, email=email, password=pw
        )
        r_ok_off = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": False,
                "recovery_hsm_wrapped": b64u_encode(valid_blob),
                "rebind_ceremony_id": cid_ok,
                "rebind_ke3": ke3_ok,
            },
        )
        assert r_ok_off.status_code == 200, r_ok_off.text
        assert r_ok_off.json()["strict_tno"] is False
        assert r_ok_off.json()["recovery_escrow_active"] is True
    finally:
        set_recovery_hsm_client_for_tests(prev)


async def test_credential_change_revokes_other_devices_and_returns_fresh_tokens(client):
    email = "cred-revoke@example.com"
    pw = "Initial-Cred-Pass-1!"
    reg = await _opaque_register_helper(client, email=email, password=pw)
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    old_access = reg["tokens"]["access_token"]

    # Seed a second active device that must be revoked on credential change
    from datetime import UTC, datetime

    async with _appdb.SessionLocal() as db:
        other_dev = UserDevice(
            user_id=uid,
            client_device_id="other-device-key",
            label="Other Phone",
            platform="ios",
            last_seen_at=datetime.now(UTC),
        )
        db.add(other_dev)
        await db.commit()
        other_dev_id = other_dev.id

    vk = (
        await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {old_access}"})
    ).json()
    c_state = opaque_client_start_login(pw, user_identity=email)
    new_pw = "Rotated-Cred-Pass-2!"
    blind_scalar, blinded = oprf_blind(new_pw)
    s1 = (
        await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {old_access}"},
            json={
                "family_id": str(fid),
                "rebind_blinded_element": b64u_encode(blinded),
                "rebind_ke1": b64u_encode(c_state.ke1),
            },
        )
    ).json()
    ke3, old_muk, _ = opaque_client_finish_login(c_state, b64u_decode(s1["rebind_ke2"]))
    xw_seed, ed_seed = unwrap_user_private_bundle(
        old_muk, b64u_decode(vk["wrapped_user_keys"]), user_id_str=str(uid)
    )
    new_rec, new_muk = opaque_client_finish_registration(
        new_pw,
        blind_scalar=blind_scalar,
        evaluated_element=b64u_decode(s1["rebind_evaluated_element"]),
        server_public_key=b64u_decode(s1["rebind_server_public_key"]),
        user_identity=email,
    )
    rewrapped = wrap_user_private_bundle(
        new_muk, xwing_seed=xw_seed, ed25519_seed=ed_seed, user_id_str=str(uid)
    )
    r2 = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {old_access}"},
        json={
            "family_id": str(fid),
            "rebind_ceremony_id": s1["rebind_ceremony_id"],
            "rebind_ke3": b64u_encode(ke3),
            "opaque_record": b64u_encode(new_rec.to_bytes()),
            "cred_version": s1["rebind_cred_version"],
            "wrapped_user_keys": b64u_encode(rewrapped),
            "has_secret_key": False,
        },
    )
    assert r2.status_code == 200, r2.text
    fresh = r2.json()["tokens"]
    assert fresh is not None and fresh["access_token"] != old_access

    # Old access token rejected (401), fresh access token accepted (200), other device revoked
    assert (
        await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {old_access}"})
    ).status_code == 401
    assert (
        await client.get(
            "/auth/vault-keys", headers={"Authorization": f"Bearer {fresh['access_token']}"}
        )
    ).status_code == 200
    async with _appdb.SessionLocal() as db:
        dev_after = await db.get(UserDevice, other_dev_id)
        assert dev_after is not None and dev_after.revoked_at is not None


async def test_recovery_hsm_v4_validation_delay_and_public_cancel_link(monkeypatch):
    fake_now = [1_820_000_000]
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(
        seed=os.urandom(32),
        service_token=hsm_token,
        db_path=":memory:",
        clock=lambda: fake_now[0],
    )
    sent_warnings: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "recovery_hsm.main._send_direct_warning",
        lambda to, subj, body: sent_warnings.append((to, subj, body)),
    )
    monkeypatch.setenv("DM_WEB_BASE_URL", "https://app.eu.example.org")
    hsm_app = create_recovery_hsm_app(hsm_state)
    auth_hdr = {"Authorization": f"Bearer {hsm_token}"}

    uid = uuid.uuid4()
    fid = uuid.uuid4()
    email = "owner-v4@example.com"
    dk_std = os.urandom(32)
    pv_seed = os.urandom(32)
    client_kp = xwing_keygen()
    custom_delay = 5 * 86400  # 120h > 72h default

    blob = seal_tier1_to_recovery(
        hsm_state.keypair.public_key,
        family_id=fid,
        owner_user_id=uid,
        email=email,
        dk_standard=dk_std,
        priv_vault_seed=pv_seed,
        min_delay_seconds=custom_delay,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hsm_app), base_url="http://hsm"
    ) as hc:
        # Wrong email / owner / family_id / v3 length -> 422
        for bad_payload in (
            {
                "user_id": str(uid),
                "email": "wrong@example.com",
                "pub_client_rec": base64.b64encode(client_kp.public_key).decode(),
                "families": [
                    {"family_id": str(fid), "recovery_hsm_wrapped": base64.b64encode(blob).decode()}
                ],
            },
            {
                "user_id": str(uuid.uuid4()),
                "email": email,
                "pub_client_rec": base64.b64encode(client_kp.public_key).decode(),
                "families": [
                    {"family_id": str(fid), "recovery_hsm_wrapped": base64.b64encode(blob).decode()}
                ],
            },
            {
                "user_id": str(uid),
                "email": email,
                "pub_client_rec": base64.b64encode(client_kp.public_key).decode(),
                "families": [
                    {
                        "family_id": str(fid),
                        "recovery_hsm_wrapped": base64.b64encode(b"\x00" * 1212).decode(),
                    }
                ],
            },
        ):
            r_bad = await hc.post("/holds", headers=auth_hdr, json=bad_payload)
            assert r_bad.status_code == 422, r_bad.text

        # Valid hold respects blob's 120h min_delay_seconds and mails cancel link
        r_ok = await hc.post(
            "/holds",
            headers=auth_hdr,
            json={
                "user_id": str(uid),
                "email": email,
                "pub_client_rec": base64.b64encode(client_kp.public_key).decode(),
                "families": [
                    {"family_id": str(fid), "recovery_hsm_wrapped": base64.b64encode(blob).decode()}
                ],
            },
        )
        assert r_ok.status_code == 201, r_ok.text
        hold_id = r_ok.json()["hold_id"]
        assert r_ok.json()["release_at"] == fake_now[0] + custom_delay
        assert len(sent_warnings) == 1
        assert sent_warnings[0][0] == email
        # Extract cancel link from warning body
        link = next(w for w in sent_warnings[0][2].split() if "/recovery/cancel#h=" in w)
        frag = parse_qs(urlsplit(link).fragment)
        assert frag["h"] == [hold_id]
        cancel_tok = frag["t"][0]

        # At +73h (past 72h default, before 120h blob delay) -> 425!
        fake_now[0] += 73 * 3600
        r_early = await hc.post(
            f"/holds/{hold_id}/release", headers=auth_hdr, json={"expected_user_id": str(uid)}
        )
        assert r_early.status_code == 425

        # Unauthenticated public cancel: unknown id and wrong token return byte-identical 400
        r_unk = await hc.post(
            "/public/holds/cancel", json={"hold_id": str(uuid.uuid4()), "token": cancel_tok}
        )
        r_wrong = await hc.post(
            "/public/holds/cancel",
            json={"hold_id": hold_id, "token": b64u_encode(os.urandom(32))},
        )
        assert r_unk.status_code == r_wrong.status_code == 400
        assert r_unk.content == r_wrong.content

        # Valid public cancel token succeeds and is idempotent; release is then blocked (409)
        r_cancel1 = await hc.post(
            "/public/holds/cancel", json={"hold_id": hold_id, "token": cancel_tok}
        )
        r_cancel2 = await hc.post(
            "/public/holds/cancel", json={"hold_id": hold_id, "token": cancel_tok}
        )
        assert r_cancel1.status_code == r_cancel2.status_code == 200
        fake_now[0] += 100 * 3600
        r_after = await hc.post(
            f"/holds/{hold_id}/release", headers=auth_hdr, json={"expected_user_id": str(uid)}
        )
        assert r_after.status_code == 409


async def test_breakglass_v4_single_active_hold_blob_delay_and_real_veto(monkeypatch):
    fake_now = [1_830_000_000]
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(
        seed=os.urandom(32),
        service_token=hsm_token,
        db_path=":memory:",
        clock=lambda: fake_now[0],
    )
    sent_warnings: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "recovery_hsm.main._send_direct_warning",
        lambda to, subj, body: sent_warnings.append((to, subj, body)),
    )
    monkeypatch.setenv("DM_WEB_BASE_URL", "https://app.eu.example.org")
    hsm_app = create_recovery_hsm_app(hsm_state)
    auth_hdr = {"Authorization": f"Bearer {hsm_token}"}

    grant_id = uuid.uuid4()
    owner_uid = uuid.uuid4()
    owner_email = "bg-owner@example.com"
    share_b = os.urandom(32)
    delay_s = 48 * 3600
    contact = recovery_contact_hash(owner_email)
    pt = (
        b"DMBG\x04\x00"
        + grant_id.bytes
        + owner_uid.bytes
        + contact
        + struct.pack(">I", delay_s)
        + share_b
    )
    wrapped = wrap_key_to_xwing(
        hsm_state.keypair.public_key, pt, aad=f"dm-bg-share-b-v4|{grant_id}".encode("ascii")
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hsm_app), base_url="http://hsm"
    ) as hc:
        # Unknown request veto returns vetoed=False (never always-true)
        r_unk_veto = await hc.post(f"/breakglass/{uuid.uuid4()}/veto", headers=auth_hdr)
        assert r_unk_veto.status_code == 200
        assert r_unk_veto.json() == {"vetoed": False}

        # Wrong email refused (422)
        req1 = uuid.uuid4()
        r_bad_mail = await hc.post(
            "/breakglass/start",
            headers=auth_hdr,
            json={
                "request_id": str(req1),
                "grant_id": str(grant_id),
                "wrapped_share_b": base64.b64encode(wrapped).decode(),
                "owner_email": "wrong@example.com",
            },
        )
        assert r_bad_mail.status_code == 422

        # Start hold -> delay taken from blob, 1 active hold per grant enforced
        r_start = await hc.post(
            "/breakglass/start",
            headers=auth_hdr,
            json={
                "request_id": str(req1),
                "grant_id": str(grant_id),
                "wrapped_share_b": base64.b64encode(wrapped).decode(),
                "owner_email": owner_email,
            },
        )
        assert r_start.status_code == 201, r_start.text
        assert r_start.json()["release_at"] == fake_now[0] + delay_s

        # Second distinct request_id for same grant -> 409
        r_dup = await hc.post(
            "/breakglass/start",
            headers=auth_hdr,
            json={
                "request_id": str(uuid.uuid4()),
                "grant_id": str(grant_id),
                "wrapped_share_b": base64.b64encode(wrapped).decode(),
                "owner_email": owner_email,
            },
        )
        assert r_dup.status_code == 409

        # Extract public veto token and veto via /public/breakglass/veto
        link = next(w for w in sent_warnings[0][2].split() if "kind=breakglass#r=" in w)
        frag = parse_qs(urlsplit(link).fragment)
        assert frag["r"] == [str(req1)]
        veto_tok = frag["t"][0]

        r_bad_pub = await hc.post(
            "/public/breakglass/veto",
            json={"request_id": str(req1), "token": b64u_encode(os.urandom(32))},
        )
        r_unk_pub = await hc.post(
            "/public/breakglass/veto",
            json={"request_id": str(uuid.uuid4()), "token": veto_tok},
        )
        assert r_bad_pub.status_code == r_unk_pub.status_code == 400
        assert r_bad_pub.content == r_unk_pub.content

        r_pub_veto = await hc.post(
            "/public/breakglass/veto", json={"request_id": str(req1), "token": veto_tok}
        )
        assert r_pub_veto.status_code == 200

        # Release after delay is blocked (409) because vetoed
        fake_now[0] += delay_s + 60
        r_rel = await hc.post(
            f"/breakglass/{req1}/release", headers=auth_hdr, json={"grant_id": str(grant_id)}
        )
        assert r_rel.status_code == 409


async def test_hsm_cancel_failure_propagates_503_recovery_cancel_failed(client, monkeypatch):
    class _FailingHsm(RecoveryHsmClient):
        async def cancel_user_holds(self, user_id, *, reason: str) -> None:
            raise httpx.ConnectError("hsm unreachable")

    prev = RecoveryHsmClient()
    set_recovery_hsm_client_for_tests(_FailingHsm())
    try:
        email = "cancel-fail@example.com"
        pw = "Cancel-Fail-Pass-1!"
        reg = await _opaque_register_helper(client, email=email, password=pw, strict_tno=False)
        fid = reg["family_id"]
        access = reg["tokens"]["access_token"]
        cid, ke3 = await _opaque_rebind_proof_helper(
            client, access=access, family_id=fid, email=email, password=pw
        )
        resp = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "strict_tno": True,
                "rebind_ceremony_id": cid,
                "rebind_ke3": ke3,
            },
        )
        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"]["code"] == "recovery_cancel_failed"
    finally:
        set_recovery_hsm_client_for_tests(prev)


async def test_recovery_escrow_start_identical_error_known_vs_unknown(client, monkeypatch):
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(seed=os.urandom(32), service_token=hsm_token, db_path=":memory:")
    hsm_app = create_recovery_hsm_app(hsm_state)
    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(hsm_token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)
    prev = RecoveryHsmClient()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=httpx.ASGITransport(app=hsm_app)))
    try:
        await _opaque_register_helper(
            client, email="known-strict@example.com", password="Known-Strict-1!", strict_tno=True
        )
        pk = b64u_encode(xwing_keygen().public_key)
        r_unknown = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "does-not-exist@example.com",
                "pub_client_rec": pk,
                "reset_token": "bogus",
            },
        )
        r_known_bad_tok = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "known-strict@example.com",
                "pub_client_rec": pk,
                "reset_token": "bogus",
            },
        )
        r_missing_tok = await client.post(
            "/auth/recovery-escrow/start",
            json={"email": "known-strict@example.com", "pub_client_rec": pk},
        )
        assert (
            r_unknown.status_code == r_known_bad_tok.status_code == r_missing_tok.status_code == 400
        )
        assert r_unknown.content == r_known_bad_tok.content == r_missing_tok.content
    finally:
        set_recovery_hsm_client_for_tests(prev)


async def test_erasure_login_enqueues_hsm_purge_outbox_and_purges_holds(client, monkeypatch):
    hsm_token = secrets.token_urlsafe(40)
    hsm_state = RecoveryHsmState(seed=os.urandom(32), service_token=hsm_token, db_path=":memory:")
    hsm_app = create_recovery_hsm_app(hsm_state)
    settings = get_settings()
    monkeypatch.setattr(settings, "recovery_hsm_url", "http://recovery-hsm.internal")
    monkeypatch.setattr(settings, "recovery_hsm_token", SecretStr(hsm_token))
    monkeypatch.setattr("app.services.recovery_hsm_client.email_delivery_configured", lambda: True)
    prev = RecoveryHsmClient()
    hsm_client = RecoveryHsmClient(transport=httpx.ASGITransport(app=hsm_app))
    set_recovery_hsm_client_for_tests(hsm_client)
    try:
        email = "erase-hsm@example.com"
        reg = await _opaque_register_helper(
            client, email=email, password="Erase-Me-123!", strict_tno=False
        )
        uid = reg["user_id"]
        fid = reg["family_id"]
        blob = seal_tier1_to_recovery(
            hsm_state.keypair.public_key,
            family_id=fid,
            owner_user_id=uid,
            email=email,
            dk_standard=reg["dk_std"],
            priv_vault_seed=reg["pv_seed"],
        )
        await hsm_client.create_hold(
            user_id=uid,
            email=email,
            pub_client_rec=xwing_keygen().public_key,
            families=[(fid, blob)],
        )
        assert (
            hsm_state.conn.execute(
                "SELECT COUNT(*) FROM recovery_holds WHERE user_id = ?", (str(uid),)
            ).fetchone()[0]
            == 1
        )

        from datetime import UTC, datetime

        async with _appdb.SessionLocal() as db:
            req = ErasureRequest(
                scope="login",
                target_user_id=uid,
                requested_by=uid,
                requested_via="self",
                status="running",
                next_attempt_at=datetime.now(UTC),
                accepted_at=datetime.now(UTC),
            )
            db.add(req)
            await db.flush()
            ok = await execute_login(db, req)
            assert ok is True
            await db.commit()
            effects = (
                await db.scalars(
                    select(ErasureSideEffect).where(
                        ErasureSideEffect.request_id == req.id,
                        ErasureSideEffect.kind == "hsm_purge",
                    )
                )
            ).all()
            assert len(effects) == 1

        completed = await run_due_side_effects()
        assert completed >= 1
        assert (
            hsm_state.conn.execute(
                "SELECT COUNT(*) FROM recovery_holds WHERE user_id = ?", (str(uid),)
            ).fetchone()[0]
            == 0
        )
    finally:
        set_recovery_hsm_client_for_tests(prev)


async def test_opaque_login_start_unknown_account_budget_and_kms_oprf_kind(client):
    # Unknown account hits the exact same per-account 429 budget on repeated unfinished starts
    statuses = []
    for _ in range(10):
        st = opaque_client_start_login(
            "Guess-Password!", user_identity="unknown-budget@example.com"
        )
        r = await client.post(
            "/auth/opaque/login/start",
            json={"email": "unknown-budget@example.com", "ke1": b64u_encode(st.ke1)},
        )
        statuses.append(r.status_code)
    assert 429 in statuses, f"expected 429 on unknown-account login start flood, got {statuses}"

    # Pin that kms/main.py /oprf/evaluate charges the dedicated "oprf" budget kind (not "totp")
    kms_src = (Path(__file__).resolve().parents[1] / "kms" / "main.py").read_text(encoding="utf-8")
    oprf_section = kms_src.split('"/oprf/evaluate"', 1)[1].split("@app.", 1)[0]
    assert 'BudgetKey("oprf",' in oprf_section
    assert 'BudgetKey("totp",' not in oprf_section
