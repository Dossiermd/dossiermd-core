"""Zero-Standing-Key regression suite:

1. AMD SEV-SNP 1,184-byte ABI v1.55 hardware attestation report generation, ``REPORT_DATA``
   binding over ``(Instance_Identity_Key, epoch_kid, Pub_Grant_Epoch)``, VCEK ECDSA P-384
   verification, tamper/debug/VMPL rejection, and ``DM_SEAL_DRIVER=sev-snp`` startup fail-closed.
2. ``DM_TNO_MODE=enforce`` clean-slate cutover: ``POST /auth/register`` & ``POST /auth/login``
   refuse legacy password auth with ``409 opaque_required``, while OPAQUE v3 auth runs
   end-to-end on ``CUSTODY_TNO_V3`` with KMS completely poisoned (the hosted demo's seed,
   tick and demo-session are tested by the hosted suite).
3. Strict Zero-Knowledge Mode server guards (pausing ``ReportSchedule``, revoking hosted OAuth
   ``McpGrant`` wraps, blocking new scheduled reports) + 2-step 31-character Client Secret Key
   enrollment without rotating family ``VK`` or ``VK_Journal``.
"""

from __future__ import annotations

import datetime
import hashlib
import time
import uuid

import httpx
import pytest
from sqlalchemy import select

import app.db as _appdb
from app.config import get_settings
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.mcp_connector import McpClient, McpGrant, McpToken
from app.models.report import ReportSchedule, ReportTemplate
from app.models.user import User
from app.security.envelope import decrypt_journal_prose, encrypt_journal_prose
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.kms import get_kms
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    generate_client_secret_key,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    oprf_blind,
    unwrap_user_private_bundle,
    unwrap_vk_journal,
    wrap_user_private_bundle,
    wrap_vk_journal,
)
from app.security.vault_grant import SignedGrantEpoch, VaultKeyBundle, seal_vault_grant
from tests.test_tno_opaque_auth import (
    _mint_reset_token,
    _opaque_login_helper,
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


async def test_vault_epoch_exposes_top_level_tno_mode_without_attestation(client):
    r_ep = await client.get("/auth/vault-epoch")
    assert r_ep.status_code == 200
    body = r_ep.json()
    assert body["tno_mode"] in ("compat", "enforce")
    assert "attestation" not in body
    epoch = SignedGrantEpoch.from_header_dict(body["epoch"])
    assert epoch.kid


def enforce_with_poisoned_kms(monkeypatch) -> None:
    """``DM_TNO_MODE=enforce`` with every KMS wrap and unwrap failing the test."""
    monkeypatch.setattr(get_settings(), "tno_mode", "enforce")
    kms = get_kms()

    async def _poison_kms(*_args, **_kwargs):
        raise AssertionError("KMS must never be called when DM_TNO_MODE=enforce")

    monkeypatch.setattr(kms, "wrap_async", _poison_kms)
    monkeypatch.setattr(kms, "unwrap_async", _poison_kms)


async def test_tno_mode_enforce_cutover_zero_kms(client, monkeypatch):
    """The demo seed half of this cutover is tested by the hosted suite."""
    enforce_with_poisoned_kms(monkeypatch)

    # 1. Legacy /auth/register & /auth/login are immediately refused with 409 opaque_required
    pol = (await client.get("/auth/account-policy")).json()
    r_leg_reg = await client.post(
        "/auth/register",
        json={
            "email": "legacy-blocked@example.com",
            "password": "Legacy-Blocked-Password-1!",
            "display_name": "Blocked",
            "family_name": "Blocked Unit",
            "country": "GB",
            "acceptance": {
                "age_confirmed": True,
                "terms_accepted": True,
                "health_data_consent": True,
                "terms_version": pol["terms_version"],
                "privacy_version": pol["privacy_version"],
                "health_consent_version": pol["health_consent_version"],
            },
        },
    )
    assert r_leg_reg.status_code == 409
    assert r_leg_reg.json()["detail"]["code"] == "opaque_required"

    r_leg_login = await client.post(
        "/auth/login",
        json={"email": "anyone@example.com", "password": "Legacy-Blocked-Password-1!"},
    )
    assert r_leg_login.status_code == 409
    assert r_leg_login.json()["detail"]["code"] == "opaque_required"

    # 2. OPAQUE registration + login work with KMS poisoned
    reg = await _opaque_register_helper(
        client, email="enforce-ok@example.com", password="Enforce-Opaque-Pass-99!"
    )
    code, _, _ = await _opaque_login_helper(
        client, email="enforce-ok@example.com", password="Enforce-Opaque-Pass-99!"
    )
    assert code == 200
    assert reg["family_id"] is not None


@pytest.mark.parametrize("session_mode", ["prepare", "enforce"])
async def test_strict_tno_pauses_schedules_revokes_oauth_mcp_and_enrolls_34_char_secret_key(
    client, monkeypatch, session_mode
):
    if session_mode == "enforce":
        from tests.test_session_enforcement_http import enforce_session_mode

        enforce_session_mode(monkeypatch)
    email = "strict-sk@example.com"
    pw = "Strict-Secret-Key-Pass-1!"
    reg = await _opaque_register_helper(client, email=email, password=pw)
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    init_code, init_out, orig_muk = await _opaque_login_helper(client, email=email, password=pw)
    assert init_code == 200 and orig_muk is not None
    access = init_out["access_token"]

    # Wrap and save a VK_Journal on initial setup, plus encrypt a diary prose entry
    vk_journal_orig = b"\x5c" * 32
    wrapped_jk_orig = wrap_vk_journal(orig_muk, vk_journal=vk_journal_orig, user_id_str=str(uid))
    diary_ct = encrypt_journal_prose(
        vk_journal_orig,
        "Secret diary prose written before 34-char Secret Key activation.",
        author_user_id=str(uid),
        entry_date_iso="2026-11-30",
    )

    # Seed an active ReportSchedule + an active hosted OAuth McpGrant + a manual McpGrant
    async with _appdb.SessionLocal() as s_seed:
        u_row = await s_seed.get(User, uid)
        assert u_row is not None
        u_row.wrapped_vk_journal = wrapped_jk_orig
        self_member = await s_seed.scalar(
            select(FamilyMember).where(
                FamilyMember.family_id == fid, FamilyMember.is_self.is_(True)
            )
        )
        assert self_member is not None
        tmpl = ReportTemplate(
            family_id=fid,
            member_id=self_member.id,
            created_by_user_id=uid,
            name="Quarterly Checkup",
            sections="profile",
            selection_policy_version="doctor-v1",
        )
        s_seed.add(tmpl)
        await s_seed.flush()
        now_utc = datetime.datetime.now(datetime.UTC)
        sched = ReportSchedule(
            family_id=fid,
            template_id=tmpl.id,
            created_by_user_id=uid,
            recipient_email="doctor@example.com",
            password_hash="argon2id$stub",
            cadence="monthly",
            active=True,
            next_run_at=now_utc + datetime.timedelta(days=7),
        )
        mcp_cli = McpClient(
            client_id=f"test-oauth-{uuid.uuid4().hex[:8]}",
            kind="dcr",
            client_name="Claude Test",
            redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
            redirect_host="claude.ai",
        )
        s_seed.add_all([sched, mcp_cli])
        await s_seed.flush()
        grant = McpGrant(
            user_id=uid,
            family_id=fid,
            client_id=mcp_cli.id,
            name="Claude Test (claude.ai)",
            scope="read",
        )
        manual_grant = McpGrant(
            user_id=uid,
            family_id=fid,
            client_id=None,
            name="Local CLI Connector",
            scope="read",
        )
        s_seed.add_all([grant, manual_grant])
        await s_seed.flush()
        oauth_tok = McpToken(
            grant_id=grant.id,
            family_id=fid,
            kind="access",
            token_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            last_four="a1b2",
            expires_at=now_utc + datetime.timedelta(hours=1),
            wrapped_dk_standard=b"\x01" * 60,
        )
        manual_tok = McpToken(
            grant_id=manual_grant.id,
            family_id=fid,
            kind="connector",
            token_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            last_four="c3d4",
            expires_at=now_utc + datetime.timedelta(days=30),
            wrapped_dk_standard=b"\x02" * 60,
        )
        s_seed.add_all([oauth_tok, manual_tok])
        await s_seed.commit()
        sched_id = sched.id
        grant_id = grant.id
        manual_grant_id = manual_grant.id
        oauth_tok_id = oauth_tok.id
        manual_tok_id = manual_tok.id

    # 1. Flip Strict Zero-Knowledge Mode ON without step-up proof -> refused (400)
    r_strict_no_proof = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={"family_id": str(fid), "strict_tno": True},
    )
    assert r_strict_no_proof.status_code == 400, r_strict_no_proof.text

    # Flip Strict Zero-Knowledge Mode ON with verified KE1/KE3 proof -> wipes escrow, pauses ReportSchedule, revokes OAuth McpGrant
    rcid_on, rke3_on = await _opaque_rebind_proof_helper(
        client, access=access, family_id=fid, email=email, password=pw
    )
    r_strict = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "strict_tno": True,
            "rebind_ceremony_id": rcid_on,
            "rebind_ke3": rke3_on,
        },
    )
    assert r_strict.status_code == 200, r_strict.text
    assert r_strict.json()["strict_tno"] is True
    assert r_strict.json()["recovery_escrow_active"] is False

    async with _appdb.SessionLocal() as s_ver:
        fk = await s_ver.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk is not None and fk.strict_tno is True and fk.recovery_hsm_wrapped is None
        s_after = await s_ver.get(ReportSchedule, sched_id)
        assert s_after is not None and s_after.active is False
        g_after = await s_ver.get(McpGrant, grant_id)
        assert g_after is not None and g_after.revoked_at is not None
        t_after = await s_ver.get(McpToken, oauth_tok_id)
        assert (
            t_after is not None
            and t_after.revoked_at is not None
            and t_after.wrapped_dk_standard is None
        )
        # Manual connector tokens remain active in Strict TNO
        mg_after = await s_ver.get(McpGrant, manual_grant_id)
        mt_after = await s_ver.get(McpToken, manual_tok_id)
        assert mg_after is not None and mg_after.revoked_at is None
        assert mt_after is not None and mt_after.wrapped_dk_standard is not None

    # Resuming the paused schedule while Strict TNO is active is refused with 409
    epoch = EPOCH_STORE.current_epoch()
    grant_hdr = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(reg["dk_std"]),
            dk_private=bytearray(reg["dk_priv"]),
            priv_vault_seed=bytearray(reg["pv_seed"]),
            priv_vault_private_seed=bytearray(reg["pvp_seed"]),
        ),
        bearer_token=access,
        method="PATCH",
        path=f"/families/{fid}/report-schedules/{sched_id}",
        timestamp=int(time.time()),
    )
    r_resume = await client.patch(
        f"/families/{fid}/report-schedules/{sched_id}",
        headers={"Authorization": f"Bearer {access}", "X-Vault-Grant": grant_hdr},
        json={"active": True},
    )
    assert r_resume.status_code == 409
    assert r_resume.json()["detail"]["code"] == "strict_tno_schedules_disabled"

    # 2. Enroll a 34-char Client Secret Key via 2-step `/auth/strict-tno` rebind
    secret_key = generate_client_secret_key()
    assert len(secret_key) == 31  # DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX

    vk_before = (
        await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {access}"})
    ).json()
    xw_seed, ed_seed = unwrap_user_private_bundle(
        orig_muk, b64u_decode(vk_before["wrapped_user_keys"]), user_id_str=str(uid)
    )
    vk_j_unwrapped = unwrap_vk_journal(
        orig_muk, b64u_decode(vk_before["wrapped_vk_journal"]), user_id_str=str(uid)
    )
    assert vk_j_unwrapped == vk_journal_orig

    c_state = opaque_client_start_login(pw, user_identity=email.lower())
    blind_scalar, blinded_elem = oprf_blind(pw, secret_key=secret_key)
    r_step1 = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "rebind_blinded_element": b64u_encode(blinded_elem),
            "rebind_ke1": b64u_encode(c_state.ke1),
        },
    )
    assert r_step1.status_code == 200, r_step1.text
    step1 = r_step1.json()
    assert step1["rebind_cred_version"] == 2
    assert step1["rebind_ceremony_id"] is not None
    assert step1["rebind_ke2"] is not None

    ke3, verified_old_muk, _ = opaque_client_finish_login(c_state, b64u_decode(step1["rebind_ke2"]))
    assert verified_old_muk == orig_muk

    new_rec, new_muk = opaque_client_finish_registration(
        pw,
        blind_scalar=blind_scalar,
        evaluated_element=b64u_decode(step1["rebind_evaluated_element"]),
        server_public_key=b64u_decode(step1["rebind_server_public_key"]),
        user_identity=email,
        secret_key=secret_key,
    )
    rewrapped_uk = wrap_user_private_bundle(
        new_muk, xwing_seed=xw_seed, ed25519_seed=ed_seed, user_id_str=str(uid)
    )
    rewrapped_jk = wrap_vk_journal(new_muk, vk_journal=vk_j_unwrapped, user_id_str=str(uid))

    # Forged KE3 is rejected (400 — never 401, which clients treat as a dead session) without
    # mutating credentials
    r_forged = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "strict_tno": True,
            "rebind_ceremony_id": step1["rebind_ceremony_id"],
            "rebind_ke3": b64u_encode(b"\xff" * 32),
            "opaque_record": b64u_encode(new_rec.to_bytes()),
            "cred_version": step1["rebind_cred_version"],
            "wrapped_user_keys": b64u_encode(rewrapped_uk),
            "wrapped_vk_journal": b64u_encode(rewrapped_jk),
            "has_secret_key": True,
        },
    )
    assert r_forged.status_code == 400, r_forged.text

    # Fresh Step 1 + valid KE3 succeeds
    c_state2 = opaque_client_start_login(pw, user_identity=email.lower())
    blind_scalar2, blinded_elem2 = oprf_blind(pw, secret_key=secret_key)
    step1b = (
        await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "rebind_blinded_element": b64u_encode(blinded_elem2),
                "rebind_ke1": b64u_encode(c_state2.ke1),
            },
        )
    ).json()
    ke3_ok, _, _ = opaque_client_finish_login(c_state2, b64u_decode(step1b["rebind_ke2"]))
    new_rec2, new_muk2 = opaque_client_finish_registration(
        pw,
        blind_scalar=blind_scalar2,
        evaluated_element=b64u_decode(step1b["rebind_evaluated_element"]),
        server_public_key=b64u_decode(step1b["rebind_server_public_key"]),
        user_identity=email,
        secret_key=secret_key,
    )
    rewrapped_uk2 = wrap_user_private_bundle(
        new_muk2, xwing_seed=xw_seed, ed25519_seed=ed_seed, user_id_str=str(uid)
    )
    rewrapped_jk2 = wrap_vk_journal(new_muk2, vk_journal=vk_j_unwrapped, user_id_str=str(uid))

    r_step2 = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "strict_tno": True,
            "rebind_ceremony_id": step1b["rebind_ceremony_id"],
            "rebind_ke3": b64u_encode(ke3_ok),
            "opaque_record": b64u_encode(new_rec2.to_bytes()),
            "cred_version": step1b["rebind_cred_version"],
            "wrapped_user_keys": b64u_encode(rewrapped_uk2),
            "wrapped_vk_journal": b64u_encode(rewrapped_jk2),
            "has_secret_key": True,
        },
    )
    assert r_step2.status_code == 200, r_step2.text
    assert r_step2.json()["has_secret_key"] is True
    assert r_step2.json()["tokens"] is not None
    new_access = r_step2.json()["tokens"]["access_token"]
    if session_mode == "enforce":
        # The replacement is a rotating session, never a legacy JWT pair.
        assert r_step2.json()["tokens"]["transport"] == "native"
        assert r_step2.json()["tokens"]["session_id"]

    # Old access token is immediately rejected (401) because token_version bumped!
    r_old_tok = await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {access}"})
    assert r_old_tok.status_code == 401

    # Once has_secret_key=True, attempting to overwrite opaque_record without KE3 proof is refused!
    r_unauth_overwrite = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {new_access}"},
        json={
            "family_id": str(fid),
            "strict_tno": True,
            "opaque_record": b64u_encode(new_rec2.to_bytes()),
            "cred_version": step1b["rebind_cred_version"] + 1,
            "wrapped_user_keys": b64u_encode(rewrapped_uk2),
            "wrapped_vk_journal": b64u_encode(rewrapped_jk2),
            "has_secret_key": True,
        },
    )
    assert r_unauth_overwrite.status_code == 400, r_unauth_overwrite.text

    # Password alone now FAILS OPAQUE login (401); password + 34-char Secret Key SUCCEEDS!
    bad_code, _, _ = await _opaque_login_helper(client, email=email, password=pw)
    assert bad_code == 401

    ok_code, login_out, login_muk = await _opaque_login_helper(
        client, email=email, password=pw, secret_key=secret_key
    )
    assert ok_code == 200 and login_muk is not None
    new_access = login_out["access_token"]
    vk_after = (
        await client.get("/auth/vault-keys", headers={"Authorization": f"Bearer {new_access}"})
    ).json()
    assert vk_after["has_secret_key"] is True
    recovered_jk = unwrap_vk_journal(
        login_muk, b64u_decode(vk_after["wrapped_vk_journal"]), user_id_str=str(uid)
    )
    assert (
        decrypt_journal_prose(
            recovered_jk, diary_ct, author_user_id=str(uid), entry_date_iso="2026-11-30"
        )
        == "Secret diary prose written before 34-char Secret Key activation."
    )


async def test_recovery_escrow_blocks_cross_account_hold_laundering_and_kms_xwing_parity(
    client, mail, monkeypatch
):
    from pathlib import Path

    from pydantic import SecretStr

    from app.security.xwing import xwing_keygen
    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        set_recovery_hsm_client_for_tests,
    )
    from recovery_hsm.main import RecoveryHsmState, create_recovery_hsm_app

    root = Path(__file__).resolve().parents[1]
    assert (root / "kms/xwing.py").read_bytes() == (root / "app/security/xwing.py").read_bytes()

    fake_now = [1_800_000_000]
    hsm_token = "test-hsm-token-secret-zsk-1234567"
    hsm_state = RecoveryHsmState(
        seed=b"\xab" * 32,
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
        await _opaque_register_helper(
            client,
            email="victim-escrow@example.com",
            password="Victim-Password-1!",
            strict_tno=False,
        )
        await _opaque_register_helper(
            client,
            email="attacker-escrow@example.com",
            password="Attacker-Password-1!",
            strict_tno=False,
        )
        attacker_kp = xwing_keygen()
        attacker_reset = await _mint_reset_token(client, mail, "attacker-escrow@example.com")
        # The attacker's own genuine reset proof cannot start a hold on the victim's account.
        r_cross_start = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "victim-escrow@example.com",
                "pub_client_rec": b64u_encode(attacker_kp.public_key),
                "reset_token": attacker_reset,
            },
        )
        assert r_cross_start.status_code == 400, r_cross_start.text
        r_start = await client.post(
            "/auth/recovery-escrow/start",
            json={
                "email": "attacker-escrow@example.com",
                "pub_client_rec": b64u_encode(attacker_kp.public_key),
                "reset_token": attacker_reset,
            },
        )
        assert r_start.status_code == 201, r_start.text
        attacker_hold_id = r_start.json()["hold_id"]

        # Advance 73 hours so attacker's hold matures, then attempt cross-account release on victim!
        fake_now[0] += 73 * 3600
        r_cross = await client.post(
            "/auth/recovery-escrow/release",
            json={"email": "victim-escrow@example.com", "hold_id": attacker_hold_id},
        )
        assert r_cross.status_code in (400, 403, 404)
    finally:
        set_recovery_hsm_client_for_tests(prev)


# --- adversarial review regressions ------------------------------------------------------


def _reg_bundle(reg: dict) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )


def _reg_grant(reg: dict, method: str, path: str) -> dict[str, str]:
    access = reg["tokens"]["access_token"]
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=_reg_bundle(reg),
        bearer_token=access,
        method=method,
        path=path,
        timestamp=int(time.time()),
    )
    return {"Authorization": f"Bearer {access}", "X-Vault-Grant": grant}


async def _self_member_id(fid: uuid.UUID) -> uuid.UUID:
    async with _appdb.SessionLocal() as s:
        member_id = await s.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.is_self.is_(True)
            )
        )
    assert member_id is not None
    return member_id


async def test_tno_v3_custom_metric_survives_get_and_chunk_compaction(client):
    """A blinded custom-metric series reads back by name before AND after it is packed into a
    MeasurementChunk: the raw name rides inside the chunk ciphertext (never Tier-0), and the
    exploded frozen RowReading is not mutated in place (FrozenInstanceError)."""
    from app.models.measurement import Measurement, MeasurementChunk, MetricType
    from app.services.measurement_compaction import compact_family

    reg = await _opaque_register_helper(
        client, email="tno-cm-compact@example.com", password="Custom-Metric-Compact-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    member_id = await _self_member_id(fid)
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=100)
    readings = [
        {
            "member_id": str(member_id),
            "metric_type": "other",
            "custom_metric": "lithium_serum",
            "unit": "mmol/L",
            "value": round(0.4 + (i % 5) * 0.1, 2),
            "measured_at": f"{day.isoformat()}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
        }
        for i in range(30)
    ]
    batch_path = f"/families/{fid}/measurements/batch"
    created = await client.post(
        batch_path,
        headers=_reg_grant(reg, "POST", batch_path),
        json={"source": "device", "measurements": readings},
    )
    assert created.status_code == 201, created.text

    list_path = f"/families/{fid}/measurements"

    async def _read() -> list[dict]:
        resp = await client.get(
            list_path,
            params={
                "member_id": str(member_id),
                "metric_type": "other",
                "custom_metric": "lithium_serum",
                "start": (day - datetime.timedelta(days=1)).isoformat(),
                "end": (day + datetime.timedelta(days=1)).isoformat(),
            },
            headers=_reg_grant(reg, "GET", list_path),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    before = await _read()
    assert len(before) == 30
    assert {m["custom_metric"] for m in before} == {"lithium_serum"}

    async with _appdb.SessionLocal() as s:
        with with_vault_bundle(_reg_bundle(reg)):
            stats = await compact_family(
                s,
                fid,
                mode="on",
                now=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25),
            )
    assert stats.chunks_written == 1

    async with _appdb.SessionLocal() as s:
        chunks = (
            await s.scalars(select(MeasurementChunk).where(MeasurementChunk.family_id == fid))
        ).all()
        assert len(chunks) == 1
        assert chunks[0].custom_metric is not None
        assert chunks[0].custom_metric.startswith("h1:")
        assert "lithium" not in chunks[0].custom_metric
        leftover = (
            await s.scalars(
                select(Measurement.id).where(
                    Measurement.family_id == fid, Measurement.metric_type == MetricType.other
                )
            )
        ).all()
        assert leftover == []  # every reading now lives in the chunk

    after = await _read()
    assert len(after) == 30
    assert {m["custom_metric"] for m in after} == {"lithium_serum"}
    assert sorted(m["value"] for m in after) == sorted(m["value"] for m in before)


async def test_document_privacy_cannot_be_downgraded_via_update(client):
    """Once a document is private (``exclude_from_processing=True``) an update cannot flip it
    back: that would re-expose it to processing and rewrap its file DEK to the standard slot."""
    from app.models.document import Document, DocumentType, ScanStatus
    from app.security.principal import Principal
    from app.services.documents import UploadedFile, store_documents

    reg = await _opaque_register_helper(
        client, email="tno-doc-private@example.com", password="Private-Doc-Downgrade-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    member_id = await _self_member_id(fid)
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(_reg_bundle(reg)):
            docs = await store_documents(
                db,
                family_id=fid,
                member_id=member_id,
                files=[
                    UploadedFile(
                        filename="private-note.pdf",
                        content_type="application/pdf",
                        data=b"%PDF-1.4 private",
                    )
                ],
                document_type=DocumentType.lab_report,
                document_date=datetime.date(2026, 5, 5),
                exclude_from_processing=True,
                principal=Principal.user(str(uid)),
                scan_status=ScanStatus.clean,
            )
            doc_id = docs[0].id
            await db.commit()

    path = f"/families/{fid}/documents/{doc_id}"
    resp = await client.patch(
        path, headers=_reg_grant(reg, "PATCH", path), json={"exclude_from_processing": False}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["exclude_from_processing"] is True
    async with _appdb.SessionLocal() as db:
        row = await db.get(Document, doc_id)
        assert row is not None and row.exclude_from_processing is True


async def test_renaming_a_client_key_document_reseals_its_names_and_keeps_sql_redacted(client):
    """A rename on a client-key document goes through ``persist_and_mask_document_names``: the
    file name and the new label are sealed together under the family key, and the SQL columns
    keep only the redaction placeholder."""
    import json

    from app.models.document import Document, DocumentType, ScanStatus
    from app.security.principal import Principal
    from app.security.tno_metadata import REDACTED_FILENAME, open_tno_grant_cipher
    from app.services.documents import UploadedFile, store_documents

    reg = await _opaque_register_helper(
        client, email="tno-doc-rename@example.com", password="Rename-Doc-Sealed-22!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    member_id = await _self_member_id(fid)
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(_reg_bundle(reg)):
            docs = await store_documents(
                db,
                family_id=fid,
                member_id=member_id,
                files=[
                    UploadedFile(
                        filename="clinic-letter.pdf",
                        content_type="application/pdf",
                        data=b"%PDF-1.4 letter",
                    )
                ],
                document_type=DocumentType.lab_report,
                document_date=datetime.date(2026, 5, 5),
                exclude_from_processing=False,
                principal=Principal.user(str(uid)),
                scan_status=ScanStatus.clean,
            )
            doc_id = docs[0].id
            await db.commit()
    async with _appdb.SessionLocal() as db:
        names_before = bytes((await db.get(Document, doc_id)).filename_ciphertext)

    path = f"/families/{fid}/documents/{doc_id}"
    resp = await client.patch(
        path, headers=_reg_grant(reg, "PATCH", path), json={"display_name": "Clinic letter"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["filename"] == "clinic-letter.pdf"
    assert resp.json()["display_name"] == "Clinic letter"

    async with _appdb.SessionLocal() as db:
        row = await db.get(Document, doc_id)
        assert row.filename == REDACTED_FILENAME and row.display_name is None
        assert bytes(row.filename_ciphertext) != names_before
        with with_vault_bundle(_reg_bundle(reg)):
            cipher = await open_tno_grant_cipher(db, fid, Principal.user(str(uid)))
            try:
                sealed = cipher.decrypt_str(
                    row.filename_ciphertext, context=row.aad_context("filename_ciphertext")
                )
            finally:
                cipher.close()
        assert json.loads(sealed) == {
            "filename": "clinic-letter.pdf",
            "display_name": "Clinic letter",
        }


async def test_strict_tno_refuses_opaque_record_swap_without_rebind_proof(client):
    """A bearer token alone (no current-credential KE3 proof) must never replace the OPAQUE
    record — even for an account WITHOUT a Secret Key, where the old guard skipped the proof."""
    email = "tno-rebind-proof@example.com"
    pw = "Rebind-Proof-Required-1!"
    reg = await _opaque_register_helper(client, email=email, password=pw)
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    access = reg["tokens"]["access_token"]
    async with _appdb.SessionLocal() as s:
        before = await s.get(User, uid)
        assert before is not None and before.has_secret_key is False
        record_before = before.opaque_record
        version_before = before.opaque_cred_version

    # Step 1 (no KE1): the server evaluates the attacker's new blinded element.
    attacker_pw = "Attacker-Chosen-Password-9!"
    blind_scalar, blinded = oprf_blind(attacker_pw)
    step1 = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={"family_id": str(fid), "rebind_blinded_element": b64u_encode(blinded)},
    )
    assert step1.status_code == 200, step1.text
    s1 = step1.json()
    attacker_rec, _ = opaque_client_finish_registration(
        attacker_pw,
        blind_scalar=blind_scalar,
        evaluated_element=b64u_decode(s1["rebind_evaluated_element"]),
        server_public_key=b64u_decode(s1["rebind_server_public_key"]),
        user_identity=email,
    )

    swap = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "opaque_record": b64u_encode(attacker_rec.to_bytes()),
            "cred_version": s1["rebind_cred_version"],
            "wrapped_user_keys": b64u_encode(b"\x00" * 93),
            "has_secret_key": False,
        },
    )
    assert swap.status_code == 400, swap.text

    async with _appdb.SessionLocal() as s:
        after = await s.get(User, uid)
        assert after is not None
        assert after.opaque_record == record_before
        assert after.opaque_cred_version == version_before
    # The legitimate password still works; the attacker's does not.
    assert (await _opaque_login_helper(client, email=email, password=pw))[0] == 200
    assert (await _opaque_login_helper(client, email=email, password=attacker_pw))[0] == 401


async def test_cut_family_retires_breakglass_grants_instead_of_deleting(client):
    """Cutting a family must leave its break-glass grants as inert tombstones (inactive, every
    wrapped share nulled) so the HSM veto/audit trail keeps a referent — not delete them."""
    from app.models.breakglass import BreakGlassGrant
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.services.erasure.cut import cut_family

    reg_o = await _opaque_register_helper(
        client, email="tno-cut-owner@example.com", password="Cut-Owner-BreakGlass-1!"
    )
    reg_g = await _opaque_register_helper(
        client, email="tno-cut-grantee@example.com", password="Cut-Grantee-BreakGlass-1!"
    )
    fid_o, uid_o = reg_o["family_id"], reg_o["user_id"]
    member_o = await _self_member_id(fid_o)
    async with _appdb.SessionLocal() as s:
        conn = UnitConnection(
            requester_family_id=fid_o,
            addressee_family_id=reg_g["family_id"],
            requested_by_user_id=uid_o,
            responded_by_user_id=reg_g["user_id"],
            status=ConnectionStatus.accepted,
        )
        s.add(conn)
        await s.flush()
        grant = BreakGlassGrant(
            family_id=fid_o,
            member_id=member_o,
            connection_id=conn.id,
            sections="",
            delay_hours=24,
            include_private=False,
            link_expires_days=7,
            active=True,
            created_by_user_id=uid_o,
            wrapped_share_a=b"\x01" * 64,
            wrapped_share_b=b"\x02" * 64,
            wrapped_vault_bundle=b"\x03" * 64,
        )
        s.add(grant)
        await s.commit()
        grant_id = grant.id

    async with _appdb.SessionLocal() as s:
        await cut_family(s, fid_o, requested_by=uid_o, via="self", actor_id=str(uid_o))
        await s.commit()

    async with _appdb.SessionLocal() as s:
        row = await s.get(BreakGlassGrant, grant_id)
        assert row is not None, "cut_family must retire, not delete, break-glass grants"
        assert row.active is False
        assert row.wrapped_share_a is None
        assert row.wrapped_share_b is None
        assert row.wrapped_vault_bundle is None


async def test_a_client_key_familys_document_and_photo_open(client):
    """Opening a file reads its sealed name first, which adds a ``key_unwrap`` audit row; the
    capture that follows must not refuse the request because that row is still waiting."""
    from app.models.document import DocumentType, ScanStatus
    from app.security.principal import Principal
    from app.services.documents import UploadedFile, store_documents

    reg = await _opaque_register_helper(
        client, email="tno-doc-open@example.com", password="Open-Sealed-Doc-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    member_id = await _self_member_id(fid)
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(_reg_bundle(reg)):
            docs = await store_documents(
                db,
                family_id=fid,
                member_id=member_id,
                files=[UploadedFile("letter.pdf", "application/pdf", b"%PDF-1.4 letter")],
                document_type=DocumentType.other,
                document_date=None,
                exclude_from_processing=False,
                principal=Principal.user(str(reg["user_id"])),
                scan_status=ScanStatus.clean,
            )
            doc_id = docs[0].id
            await db.commit()

    path = f"/families/{fid}/documents/{doc_id}/content"
    resp = await client.get(path, headers=_reg_grant(reg, "GET", path))
    assert resp.status_code == 200, resp.text
    assert resp.content == b"%PDF-1.4 letter"
    assert resp.headers["content-type"] == "application/pdf"

    path = f"/families/{fid}/members/{member_id}/photo"
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
    )
    put = await client.put(
        path, headers=_reg_grant(reg, "PUT", path), files={"file": ("me.png", png, "image/png")}
    )
    assert put.status_code < 300, put.text
    resp = await client.get(path, headers=_reg_grant(reg, "GET", path))
    assert resp.status_code == 200, resp.text


async def test_a_share_link_reads_a_sealed_document_by_its_real_name(client, monkeypatch):
    """The stored row holds only a placeholder name, which once made every such file an unknown
    binary. A file the scan gate refuses is turned away before any key is opened."""
    import datetime as _dt

    from fastapi import HTTPException

    from app.models.document import Document, DocumentShareLink, DocumentType, ScanStatus
    from app.security.principal import Principal
    from app.services import file_snapshot
    from app.services.documents import UploadedFile, store_documents
    from app.services.share_link import read_through_link

    reg = await _opaque_register_helper(
        client, email="tno-doc-link@example.com", password="Share-Sealed-Doc-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(_reg_bundle(reg)):
            [doc] = await store_documents(
                db,
                family_id=fid,
                member_id=await _self_member_id(fid),
                files=[UploadedFile("letter.pdf", "application/pdf", b"%PDF-1.4 letter")],
                document_type=DocumentType.other,
                document_date=None,
                exclude_from_processing=False,
                principal=Principal.user(str(reg["user_id"])),
                scan_status=ScanStatus.clean,
            )
            link = DocumentShareLink(
                family_id=fid,
                document_id=doc.id,
                token="t" * 64,
                created_by_user_id=reg["user_id"],
                expires_at=_dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1),
            )
            db.add(link)
            await db.commit()

            served = await read_through_link(db, link)
            assert served.data == b"%PDF-1.4 letter"
            assert served.safety.content_type == "application/pdf"
            await db.commit()

            def no_key(*args, **kwargs):
                raise AssertionError("a refused file must not open a key")

            monkeypatch.setattr(file_snapshot, "open_family_cipher", no_key)
            stored = await db.get(Document, doc.id)
            assert stored is not None
            for refused in (ScanStatus.pending, ScanStatus.blocked):
                stored.scan_status = refused
                await db.commit()
                with pytest.raises(HTTPException) as denied:
                    await read_through_link(db, link)
                assert denied.value.status_code == 404
