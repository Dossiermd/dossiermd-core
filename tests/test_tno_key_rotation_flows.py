"""Regression tests for TNO key rotation (incident window CLI, multi-member
wrapping, canonical Ed25519 signatures, enforce-mode family creation) and the server side
of the diary rules (diary 0x04 enforcement, credential rebind wrapped_vk_journal guard, scoped teen graduation)."""

from __future__ import annotations

import datetime
import os
import secrets
import time
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import select

import app.db as _appdb
from app.cli import _parse_utc_timestamp
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant
from app.models.connection import UnitConnection
from app.models.family import Family, FamilyMember, Invitation, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.mcp_connector import McpGrant, McpToken
from app.models.record import MedicalRecord, RecordType
from app.models.user import User
from app.security.boundary import CUSTODY_TNO_V3, open_family_cipher
from app.security.capability_wrap import (
    open_graduation_bundle,
    wrap_dk_for_pat,
)
from app.security.envelope import (
    ENVELOPE_V2_1,
    SLOT_PRIVATE,
    SLOT_STANDARD,
    encrypt_journal_prose,
    unwrap_key_from_xwing,
    wrap_key_to_xwing,
)
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.key_commitment import commit_private, commit_standard
from app.security.opaque import (
    b64u_decode,
    b64u_encode,
    opaque_client_finish_login,
    opaque_client_finish_registration,
    opaque_client_start_login,
    oprf_blind,
    wrap_user_private_bundle,
    wrap_vk_journal,
)
from app.security.principal import Principal
from app.security.rotation import (
    flag_active_tno_window_for_rotation,
    purge_rotation_blobs,
    rotate_tno_family_keys,
)
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.security.xwing import xwing_keygen_derand
from app.services.erasure.cut import cut_family
from app.services.moveout import scope_graduation_bundle
from tests.account_acceptance import valid_acceptance
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper

pytestmark = pytest.mark.asyncio


def _bundle(reg: dict, *, key_epoch: int = 1, include_private: bool = True) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],
        key_epoch=key_epoch,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]) if include_private else None,
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]) if include_private else None,
    )


def _grant_headers(token: str, method: str, path: str, bundle: VaultKeyBundle) -> dict[str, str]:
    epoch = EPOCH_STORE.current_epoch()
    grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=token,
        method=method,
        path=path,
        timestamp=int(time.time()),
    )
    return {"Authorization": f"Bearer {token}", "X-Vault-Grant": grant}


async def test_rotate_tno_family_keys_epoch_reencrypt_invalidates_wraps_and_excludes_removed_member(
    client,
):
    alice = await _opaque_register_helper(
        client, email="rot-alice@example.com", password="Rotate-Alice-Pass-1!"
    )
    bob = await _opaque_register_helper(
        client, email="rot-bob@example.com", password="Rotate-Bob-Pass-2!"
    )
    fid: uuid.UUID = alice["family_id"]
    alice_uid: uuid.UUID = alice["user_id"]
    bob_uid: uuid.UUID = bob["user_id"]
    alice_token: str = alice["tokens"]["access_token"]
    bob_token: str = bob["tokens"]["access_token"]

    # Add Bob as a co-member in Alice's family, then wrap the epoch-1 family key to Bob.
    async with _appdb.SessionLocal() as db:
        db.add(Membership(user_id=bob_uid, family_id=fid, role=Role.member))
        await db.commit()

    pub_resp = await client.get(
        f"/units/{fid}/member-keys/public",
        headers={"Authorization": f"Bearer {alice_token}"},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    bob_pub = next(row for row in pub_resp.json() if row["user_id"] == str(bob_uid))
    assert bob_pub["pub_user_kem"] is not None
    assert bob_pub["has_family_key"] is False

    bob_kem_pk = b64u_decode(bob_pub["pub_user_kem"])
    vk_aad_bob = f"fmk:v3:{fid}:{bob_uid}:1".encode("ascii")
    vk_bundle_1 = alice["dk_std"] + alice["pv_seed"] + alice["dk_priv"] + alice["pvp_seed"]
    wrapped_vk_bob = wrap_key_to_xwing(bob_kem_pk, vk_bundle_1, aad=vk_aad_bob)
    alice_ed_sk = Ed25519PrivateKey.from_private_bytes(alice["user_ed_seed"])

    # Legacy dual-format signature is REJECTED with 422.
    legacy_sig = alice_ed_sk.sign(
        f"dm-fmk-sig-v3|{fid}|{bob_uid}|1|".encode("ascii") + wrapped_vk_bob
    )
    bad_wrap = await client.post(
        f"/units/{fid}/member-keys",
        headers={"Authorization": f"Bearer {alice_token}"},
        json={
            "user_id": str(bob_uid),
            "key_epoch": 1,
            "wrapped_vk": b64u_encode(wrapped_vk_bob),
            "signature": b64u_encode(legacy_sig),
        },
    )
    assert bad_wrap.status_code == 422

    # Canonical raw-64B Ed25519 signature succeeds and Bob can unwrap via /auth/vault-keys.
    canonical_sig = alice_ed_sk.sign(b"dm-fmk-sig-v3|" + vk_aad_bob + b"|" + wrapped_vk_bob)
    ok_wrap = await client.post(
        f"/units/{fid}/member-keys",
        headers={"Authorization": f"Bearer {alice_token}"},
        json={
            "user_id": str(bob_uid),
            "key_epoch": 1,
            "wrapped_vk": b64u_encode(wrapped_vk_bob),
            "signature": b64u_encode(canonical_sig),
        },
    )
    assert ok_wrap.status_code == 201, ok_wrap.text
    assert ok_wrap.json()["signer_user_id"] == str(alice_uid)

    bob_vk_resp = await client.get(
        "/auth/vault-keys", headers={"Authorization": f"Bearer {bob_token}"}
    )
    assert bob_vk_resp.status_code == 200
    bob_fk_entry = next(k for k in bob_vk_resp.json()["family_keys"] if k["family_id"] == str(fid))
    assert bob_fk_entry["signer_user_id"] == str(alice_uid)
    bob_kp = xwing_keygen_derand(bob["user_xwing_seed"])
    unwrapped_bob = unwrap_key_from_xwing(
        bob_kp, b64u_decode(bob_fk_entry["wrapped_vk"]), aad=vk_aad_bob
    )
    assert unwrapped_bob == vk_bundle_1

    # Seed standard & private records, PAT, MCP token, BreakGlassGrant, and recovery escrow.
    async with _appdb.SessionLocal() as db:
        alice_member = await db.scalar(
            select(FamilyMember).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == alice_uid
            )
        )
        assert alice_member is not None
        with with_vault_bundle(_bundle(alice, key_epoch=1)):
            async with open_family_cipher(
                db, fid, Principal.user(str(alice_uid)), reason="seed rotation records"
            ) as c1:
                std_rec = MedicalRecord(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=alice_member.id,
                    record_type=RecordType.condition,
                    exclude_from_processing=False,
                    title_ciphertext=b"",
                    body_ciphertext=b"",
                )
                std_rec.title_ciphertext = c1.encrypt_str(
                    "Standard Asthma",
                    context=std_rec.aad_context("title_ciphertext"),
                    private=False,
                )
                std_rec.body_ciphertext = c1.encrypt_str(
                    "Mild intermittent",
                    context=std_rec.aad_context("body_ciphertext"),
                    private=False,
                )
                priv_rec = MedicalRecord(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=alice_member.id,
                    record_type=RecordType.note,
                    exclude_from_processing=True,
                    title_ciphertext=b"",
                    body_ciphertext=b"",
                )
                priv_rec.title_ciphertext = c1.encrypt_str(
                    "Private Note", context=priv_rec.aad_context("title_ciphertext"), private=True
                )
                priv_rec.body_ciphertext = c1.encrypt_str(
                    "Tier-2 confidential",
                    context=priv_rec.aad_context("body_ciphertext"),
                    private=True,
                )
                db.add_all([std_rec, priv_rec])

        pat_revoked = PersonalAccessToken(
            user_id=alice_uid,
            family_id=fid,
            name="Old PAT",
            token_hash=secrets.token_hex(32),
            last_four="1111",
            scopes=["records:read"],
            wrapped_dk_standard=wrap_dk_for_pat(
                "dmk_old_pat", family_id=fid, dk_standard=alice["dk_std"]
            ),
        )
        pat_kept = PersonalAccessToken(
            user_id=alice_uid,
            family_id=fid,
            name="Rewrapped PAT",
            token_hash=secrets.token_hex(32),
            last_four="2222",
            scopes=["records:read"],
            wrapped_dk_standard=wrap_dk_for_pat(
                "dmk_keep_pat", family_id=fid, dk_standard=alice["dk_std"]
            ),
        )
        db.add_all([pat_revoked, pat_kept])

        mcp_grant = McpGrant(user_id=alice_uid, family_id=fid, name="Assistant", scope="read")
        db.add(mcp_grant)
        await db.flush()
        mcp_tok = McpToken(
            grant_id=mcp_grant.id,
            family_id=fid,
            kind="connector",
            token_hash=secrets.token_hex(32),
            last_four="3333",
            expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=30),
            wrapped_dk_standard=b"\x01" * 60,
        )
        db.add(mcp_tok)

        conn = UnitConnection(
            requester_family_id=fid,
            addressee_family_id=bob["family_id"],
            status="accepted",
        )
        db.add(conn)
        await db.flush()
        bg = BreakGlassGrant(
            family_id=fid,
            member_id=alice_member.id,
            connection_id=conn.id,
            active=True,
            wrapped_share_a=b"share-a",
            wrapped_share_b=b"share-b",
            wrapped_vault_bundle=b"bg-bundle",
        )
        db.add(bg)

        fk = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk is not None
        fk.recovery_hsm_wrapped = b"\x04" + b"\xab" * 100
        await db.commit()
        std_rec_id, priv_rec_id = std_rec.id, priv_rec.id
        pat_revoked_id, pat_kept_id, mcp_tok_id, bg_id = (
            pat_revoked.id,
            pat_kept.id,
            mcp_tok.id,
            bg.id,
        )

    # Rotate keys to epoch 2 (Bob is excluded from member_wraps).
    new_dk_std = os.urandom(32)
    new_dk_priv = os.urandom(32)
    new_pv_seed = os.urandom(32)
    new_pvp_seed = os.urandom(32)
    new_pv_kp = xwing_keygen_derand(new_pv_seed)
    new_pvp_kp = xwing_keygen_derand(new_pvp_seed)
    new_pv_sig = alice_ed_sk.sign(f"dm-pv-sig-v3|{fid}|2|1|".encode("ascii") + new_pv_kp.public_key)
    new_pvp_sig = alice_ed_sk.sign(
        f"dm-pv-sig-v3|{fid}|2|2|".encode("ascii") + new_pvp_kp.public_key
    )
    alice_kp = xwing_keygen_derand(alice["user_xwing_seed"])
    vk_aad_alice_2 = f"fmk:v3:{fid}:{alice_uid}:2".encode("ascii")
    new_wrapped_vk_alice = wrap_key_to_xwing(
        alice_kp.public_key,
        new_dk_std + new_pv_seed + new_dk_priv + new_pvp_seed,
        aad=vk_aad_alice_2,
    )
    new_wrapped_vk_alice_sig = alice_ed_sk.sign(
        b"dm-fmk-sig-v3|" + vk_aad_alice_2 + b"|" + new_wrapped_vk_alice
    )
    new_pat_wrap = wrap_dk_for_pat("dmk_keep_pat", family_id=fid, dk_standard=new_dk_std)

    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(_bundle(alice, key_epoch=1)):
            new_epoch = await rotate_tno_family_keys(
                db,
                fid,
                new_dk_standard=new_dk_std,
                new_dk_private=new_dk_priv,
                new_pub_vault=new_pv_kp.public_key,
                new_pub_vault_sig=new_pv_sig,
                new_pub_vault_private=new_pvp_kp.public_key,
                new_pub_vault_private_sig=new_pvp_sig,
                member_wraps=[
                    {
                        "user_id": alice_uid,
                        "wrapped_vk": new_wrapped_vk_alice,
                        "signer_user_id": alice_uid,
                        "signature": new_wrapped_vk_alice_sig,
                    }
                ],
                actor_id=str(alice_uid),
                pat_rewraps={pat_kept_id: new_pat_wrap},
            )
            await db.commit()
            await purge_rotation_blobs(db)
    assert new_epoch == 2

    # Verify DB state after rotation.
    new_bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=2,
        dk_standard=bytearray(new_dk_std),
        dk_private=bytearray(new_dk_priv),
        priv_vault_seed=bytearray(new_pv_seed),
        priv_vault_private_seed=bytearray(new_pvp_seed),
    )
    async with _appdb.SessionLocal() as db:
        fk = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk is not None
        assert fk.key_epoch == 2
        assert fk.recovery_hsm_wrapped is None
        # The rotation holds the new keys, so it records their commitments.
        assert fk.kc_std == commit_standard(new_dk_std, fid, 2)
        assert fk.kc_priv == commit_private(new_dk_priv, fid, 2)

        bg_row = await db.get(BreakGlassGrant, bg_id)
        assert bg_row is not None
        assert bg_row.active is False
        assert bg_row.wrapped_share_a is None
        assert bg_row.wrapped_share_b is None
        assert bg_row.wrapped_vault_bundle is None

        pat_rev_row = await db.get(PersonalAccessToken, pat_revoked_id)
        assert pat_rev_row is not None
        assert pat_rev_row.revoked_at is not None
        assert pat_rev_row.wrapped_dk_standard is None

        pat_kept_row = await db.get(PersonalAccessToken, pat_kept_id)
        assert pat_kept_row is not None
        assert pat_kept_row.revoked_at is None
        assert pat_kept_row.wrapped_dk_standard == new_pat_wrap

        mcp_row = await db.get(McpToken, mcp_tok_id)
        assert mcp_row is not None
        assert mcp_row.revoked_at is not None
        assert mcp_row.wrapped_dk_standard is None

        fmks = list(
            (await db.execute(select(FamilyMemberKey).where(FamilyMemberKey.family_id == fid)))
            .scalars()
            .all()
        )
        assert len(fmks) == 1
        assert fmks[0].user_id == alice_uid
        assert fmks[0].key_epoch == 2

        # Existing records decrypt under new epoch-2 keys and preserve their slots!
        std_row = await db.get(MedicalRecord, std_rec_id)
        priv_row = await db.get(MedicalRecord, priv_rec_id)
        assert std_row is not None and priv_row is not None
        assert std_row.title_ciphertext[0] == ENVELOPE_V2_1
        assert std_row.title_ciphertext[1] == SLOT_STANDARD
        assert priv_row.title_ciphertext[0] == ENVELOPE_V2_1
        assert priv_row.title_ciphertext[1] == SLOT_PRIVATE

        with with_vault_bundle(new_bundle):
            async with open_family_cipher(
                db, fid, Principal.user(str(alice_uid)), reason="verify epoch 2"
            ) as c2:
                assert c2.decrypt_str(
                    std_row.title_ciphertext, context=std_row.aad_context("title_ciphertext")
                ) == ("Standard Asthma")
                assert (
                    c2.decrypt_str(
                        priv_row.title_ciphertext, context=priv_row.aad_context("title_ciphertext")
                    )
                    == "Private Note"
                )
                # Write a new row at epoch 2.
                post_rec = MedicalRecord(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=std_row.member_id,
                    record_type=RecordType.note,
                    title_ciphertext=b"",
                    body_ciphertext=b"",
                )
                post_rec.title_ciphertext = c2.encrypt_str(
                    "Post-rotation secret", context=post_rec.aad_context("title_ciphertext")
                )
                db.add(post_rec)
                await db.flush()

        # Removed member Bob's old epoch-1 keys CANNOT decrypt the rotated or newly written rows!
        from app.security.envelope import FamilyCipher

        bob_old_cipher = FamilyCipher(
            family_id=str(fid),
            _dek=bytearray(alice["dk_std"]),
            _dk_private=bytearray(alice["dk_priv"]),
            key_epoch=1,
            strict_versioned=True,
        )
        try:
            with pytest.raises(InvalidTag):
                bob_old_cipher.decrypt_str(
                    std_row.title_ciphertext, context=std_row.aad_context("title_ciphertext")
                )
            with pytest.raises(InvalidTag):
                bob_old_cipher.decrypt_str(
                    post_rec.title_ciphertext, context=post_rec.aad_context("title_ciphertext")
                )
        finally:
            bob_old_cipher.close()


async def test_revoke_active_tno_window_flags_only_active_tno_families(client):
    fam_a = await _opaque_register_helper(
        client, email="win-a@example.com", password="Window-Alpha-Pass-1!"
    )
    fam_b = await _opaque_register_helper(
        client, email="win-b@example.com", password="Window-Beta-Pass-2!"
    )
    fid_a, fid_b = fam_a["family_id"], fam_b["family_id"]
    uid_a, uid_b = fam_a["user_id"], fam_b["user_id"]

    now = datetime.datetime.now(datetime.UTC)
    since = now - datetime.timedelta(minutes=5)
    until = now + datetime.timedelta(minutes=5)
    assert _parse_utc_timestamp(since.isoformat().replace("+00:00", "Z")) == since

    async with _appdb.SessionLocal() as db:
        # Family A has a key_unwrap in the window + active PAT + recovery escrow.
        db.add(
            AuditLog(
                actor_type=ActorType.user,
                actor_id=str(uid_a),
                action=AuditAction.key_unwrap,
                family_id=fid_a,
                resource=str(fid_a),
            )
        )
        pat_a = PersonalAccessToken(
            user_id=uid_a,
            family_id=fid_a,
            name="A PAT",
            token_hash=secrets.token_hex(32),
            last_four="aaaa",
            scopes=["records:read"],
            wrapped_dk_standard=b"\x01" * 60,
        )
        pat_b = PersonalAccessToken(
            user_id=uid_b,
            family_id=fid_b,
            name="B PAT",
            token_hash=secrets.token_hex(32),
            last_four="bbbb",
            scopes=["records:read"],
            wrapped_dk_standard=b"\x02" * 60,
        )
        db.add_all([pat_a, pat_b])
        fk_a = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid_a))
        fk_b = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid_b))
        assert fk_a is not None and fk_b is not None
        fk_a.recovery_hsm_wrapped = b"\x04" + b"\x11" * 60
        fk_b.recovery_hsm_wrapped = b"\x04" + b"\x22" * 60
        await db.commit()
        pat_a_id, pat_b_id = pat_a.id, pat_b.id

    async with _appdb.SessionLocal() as db:
        flagged = await flag_active_tno_window_for_rotation(db, since=since, until=until)
        await db.commit()

    assert flagged == [fid_a]
    async with _appdb.SessionLocal() as db:
        pa = await db.get(PersonalAccessToken, pat_a_id)
        pb = await db.get(PersonalAccessToken, pat_b_id)
        assert pa is not None and pa.revoked_at is not None and pa.wrapped_dk_standard is None
        assert pb is not None and pb.revoked_at is None and pb.wrapped_dk_standard is not None
        fka = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid_a))
        fkb = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == fid_b))
        assert fka is not None and fka.recovery_hsm_wrapped is None
        assert fkb is not None and fkb.recovery_hsm_wrapped is not None
        alert = await db.scalar(
            select(AuditLog).where(
                AuditLog.family_id == fid_a, AuditLog.action == AuditAction.security_alert
            )
        )
        assert alert is not None


async def test_opaque_register_rejects_legacy_dual_format_ed25519_signature(client):
    email = "canon-sig@example.com"
    password = "Canonical-Ed25519-Pass-1!"
    blind_scalar, blinded = oprf_blind(password)
    r1 = await client.post(
        "/auth/opaque/register/start",
        json={
            "email": email,
            "blinded_element": b64u_encode(blinded),
            "display_name": "Canon User",
            "family_name": "Canon Unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert r1.status_code == 200, r1.text
    start_data = r1.json()
    uid = uuid.UUID(start_data["user_id"])
    fid = uuid.UUID(start_data["family_id"])
    rec, muk = opaque_client_finish_registration(
        password,
        blind_scalar,
        b64u_decode(start_data["evaluated_element"]),
        b64u_decode(start_data["server_public_key"]),
        user_identity=email,
    )
    xw_seed, ed_seed = os.urandom(32), os.urandom(32)
    xw_kp = xwing_keygen_derand(xw_seed)
    ed_sk = Ed25519PrivateKey.from_private_bytes(ed_seed)
    ed_pub = ed_sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    wrapped_user = wrap_user_private_bundle(
        muk, xwing_seed=xw_seed, ed25519_seed=ed_seed, user_id_str=str(uid)
    )
    dk_std, dk_priv, pv_seed, pvp_seed = (os.urandom(32) for _ in range(4))
    pv_kp, pvp_kp = xwing_keygen_derand(pv_seed), xwing_keygen_derand(pvp_seed)
    vk_aad = f"fmk:v3:{fid}:{uid}:1".encode("ascii")
    wrapped_vk = wrap_key_to_xwing(
        xw_kp.public_key, dk_std + pv_seed + dk_priv + pvp_seed, aad=vk_aad
    )
    # Sign pub_vault with the REMOVED legacy "|std|" format -> must be rejected with 422!
    legacy_pv_sig = ed_sk.sign(f"dm-pv-sig-v3|{fid}|1|std|".encode("ascii") + pv_kp.public_key)
    pvp_sig = ed_sk.sign(f"dm-pv-sig-v3|{fid}|1|2|".encode("ascii") + pvp_kp.public_key)
    w_vk_sig = ed_sk.sign(b"dm-fmk-sig-v3|" + vk_aad + b"|" + wrapped_vk)
    r2 = await client.post(
        "/auth/opaque/register/finish",
        json={
            "ceremony_id": start_data["ceremony_id"],
            "opaque_record": b64u_encode(rec.to_bytes()),
            "has_secret_key": False,
            "pub_user_kem": b64u_encode(xw_kp.public_key),
            "pub_user_sign": b64u_encode(ed_pub),
            "wrapped_user_keys": b64u_encode(wrapped_user),
            "pub_vault": b64u_encode(pv_kp.public_key),
            "pub_vault_owner_sig": b64u_encode(legacy_pv_sig),
            "kc_std": b64u_encode(commit_standard(dk_std, uuid.UUID(str(fid)), 1)),
            "kc_priv": b64u_encode(commit_private(dk_priv, uuid.UUID(str(fid)), 1)),
            "pub_vault_private": b64u_encode(pvp_kp.public_key),
            "pub_vault_private_owner_sig": b64u_encode(pvp_sig),
            "wrapped_vk": b64u_encode(wrapped_vk),
            "wrapped_vk_sig": b64u_encode(w_vk_sig),
            "recovery_wrapped": b64u_encode(b"\x04" + os.urandom(16 + 12 + 144)),
            "strict_tno": True,
        },
    )
    assert r2.status_code == 422


async def test_tno_journal_refuses_plaintext_with_422_and_accepts_0x04(client):
    reg = await _opaque_register_helper(
        client, email="diary-enforce@example.com", password="Diary-Enforce-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    token: str = reg["tokens"]["access_token"]

    async with _appdb.SessionLocal() as db:
        self_member_id = await db.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
        assert self_member_id is not None

    today_iso = datetime.date.today().isoformat()
    put_path = f"/families/{fid}/journal-entries"

    # Plaintext diary prose on a TNO v3 family MUST be refused with 422.
    r_plain = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(self_member_id),
            "entry_date": today_iso,
            "text": "Unencrypted diary text must be refused!",
            "mood": 3,
        },
    )
    assert r_plain.status_code == 422, r_plain.text
    assert "0x04" in r_plain.json()["detail"]

    # Valid 0x04 client-encrypted prose succeeds.
    vk_journal = os.urandom(32)
    enc = encrypt_journal_prose(
        vk_journal, "Client sealed diary prose", author_user_id=uid, entry_date_iso=today_iso
    )
    r_ok = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(self_member_id),
            "entry_date": today_iso,
            "text": "",
            "encrypted_text": enc,
            "mood": 4,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["text"] == ""
    assert r_ok.json()["encrypted_text"] == enc


async def test_credential_rebind_requires_wrapped_vk_journal_when_already_set(client):
    email = "rebind-diary@example.com"
    old_pw = "Rebind-Old-Password-1!"
    new_pw = "Rebind-New-Password-2!"
    reg = await _opaque_register_helper(client, email=email, password=old_pw, strict_tno=True)
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    code, login_out, old_muk = await _opaque_login_helper(client, email=email, password=old_pw)
    assert code == 200 and old_muk is not None
    access = login_out["access_token"]

    # Persist an existing wrapped_vk_journal on the user.
    vk_journal = os.urandom(32)
    old_wrapped_vk_j = wrap_vk_journal(old_muk, vk_journal=vk_journal, user_id_str=str(uid))
    async with _appdb.SessionLocal() as db:
        u = await db.get(User, uid)
        assert u is not None
        u.wrapped_vk_journal = old_wrapped_vk_j
        await db.commit()

    async def _start_rebind() -> tuple[dict, bytes, bytes, bytes]:
        c_state = opaque_client_start_login(old_pw, user_identity=email)
        new_blind, new_blinded = oprf_blind(new_pw)
        r_step1 = await client.post(
            "/auth/strict-tno",
            headers={"Authorization": f"Bearer {access}"},
            json={
                "family_id": str(fid),
                "rebind_blinded_element": b64u_encode(new_blinded),
                "rebind_ke1": b64u_encode(c_state.ke1),
            },
        )
        assert r_step1.status_code == 200, r_step1.text
        d1 = r_step1.json()
        ke3, _, _ = opaque_client_finish_login(c_state, b64u_decode(d1["rebind_ke2"]))
        new_rec, new_muk = opaque_client_finish_registration(
            new_pw,
            new_blind,
            b64u_decode(d1["rebind_evaluated_element"]),
            b64u_decode(d1["rebind_server_public_key"]),
            user_identity=email,
        )
        new_w_keys = wrap_user_private_bundle(
            new_muk,
            xwing_seed=reg["user_xwing_seed"],
            ed25519_seed=reg["user_ed_seed"],
            user_id_str=str(uid),
        )
        return d1, ke3, new_rec.to_bytes(), new_w_keys

    # Attempt 1: omit wrapped_vk_journal -> MUST fail with 422!
    d1, ke3, new_rec_bytes, new_w_keys = await _start_rebind()
    r_missing = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "rebind_ceremony_id": d1["rebind_ceremony_id"],
            "rebind_ke3": b64u_encode(ke3),
            "cred_version": d1["rebind_cred_version"],
            "opaque_record": b64u_encode(new_rec_bytes),
            "wrapped_user_keys": b64u_encode(new_w_keys),
            "has_secret_key": False,
        },
    )
    assert r_missing.status_code == 422, r_missing.text
    assert "wrapped_vk_journal" in r_missing.json()["detail"]

    # Attempt 2: supply fresh re-wrapped wrapped_vk_journal -> succeeds (200)!
    d1_b, ke3_b, new_rec_bytes_b, new_w_keys_b = await _start_rebind()
    fresh_wrapped_vk_j = b"\x04" + os.urandom(60)
    r_ok = await client.post(
        "/auth/strict-tno",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "family_id": str(fid),
            "rebind_ceremony_id": d1_b["rebind_ceremony_id"],
            "rebind_ke3": b64u_encode(ke3_b),
            "cred_version": d1_b["rebind_cred_version"],
            "opaque_record": b64u_encode(new_rec_bytes_b),
            "wrapped_user_keys": b64u_encode(new_w_keys_b),
            "wrapped_vk_journal": b64u_encode(fresh_wrapped_vk_j),
            "has_secret_key": False,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    async with _appdb.SessionLocal() as db:
        u = await db.get(User, uid)
        assert u is not None
        assert u.wrapped_vk_journal == fresh_wrapped_vk_j


async def test_teen_graduation_bundle_excludes_dk_private_and_email_has_no_gk(client, mail):
    reg = await _opaque_register_helper(
        client, email="grad-parent@example.com", password="Grad-Parent-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    token: str = reg["tokens"]["access_token"]

    # Add a managed 19-year-old teen profile in the family.
    async with _appdb.SessionLocal() as db:
        teen = FamilyMember(
            family_id=fid,
            display_name="Teen Member",
            is_self=False,
            birth_date=datetime.date.today() - datetime.timedelta(days=19 * 365 + 10),
        )
        db.add(teen)
        await db.commit()
        teen_id = teen.id

    # Verify scope_graduation_bundle directly strips dk_private & priv_vault_private_seed.
    full_b = _bundle(reg, include_private=True)
    scoped_b = scope_graduation_bundle(full_b)
    assert bytes(scoped_b.dk_standard) == reg["dk_std"]
    assert scoped_b.dk_private is None
    assert scoped_b.priv_vault_private_seed is None
    scoped_b.zeroize()
    full_b.zeroize()

    # Mint graduation invite via API (with full parent bundle in X-Vault-Grant).
    grad_path = f"/families/{fid}/members/{teen_id}/graduation-invite"
    r_grad = await client.post(
        grad_path,
        headers=_grant_headers(token, "POST", grad_path, _bundle(reg, include_private=True)),
        json={
            "email": "teen-grad@example.com",
            "retention": "full_copy",
            "create_connection": False,
        },
    )
    assert r_grad.status_code == 201, r_grad.text
    out = r_grad.json()
    raw_token_with_gk: str = out["token"]
    assert "&gk=" in raw_token_with_gk
    _, gk = raw_token_with_gk.split("&gk=", 1)

    # Stored wrapped_graduation_bundle MUST exclude parent dk_private & priv_vault_private_seed!
    async with _appdb.SessionLocal() as db:
        inv = await db.get(Invitation, uuid.UUID(out["id"]))
        assert inv is not None and inv.wrapped_graduation_bundle is not None
        unwrapped = open_graduation_bundle(
            gk,
            invitation_id=inv.id,
            expected_family_id=fid,
            wrapped=inv.wrapped_graduation_bundle,
        )
        try:
            assert bytes(unwrapped.dk_standard) == reg["dk_std"]
            assert unwrapped.dk_private is None
            assert unwrapped.priv_vault_private_seed is None
        finally:
            unwrapped.zeroize()

    # Server-sent graduation email MUST NOT contain `gk=` or the graduation key!
    await mail.flush()
    sent = mail.to("teen-grad@example.com")
    assert len(sent) == 1
    assert "gk=" not in sent[0]["text"]
    assert gk not in sent[0]["text"]


async def test_erasure_survivor_provisioning_handles_tno_enforce_mode_cleanly(client, monkeypatch):
    alice = await _opaque_register_helper(
        client, email="surv-alice@example.com", password="Surv-Alice-Pass-1!"
    )
    bob = await _opaque_register_helper(
        client, email="surv-bob@example.com", password="Surv-Bob-Pass-2!"
    )
    fid_a: uuid.UUID = alice["family_id"]
    fid_b: uuid.UUID = bob["family_id"]
    bob_uid: uuid.UUID = bob["user_id"]

    # Move Bob so his ONLY membership is in Alice's family, then erase Alice's family
    # under tno_mode == "enforce" -> Bob must be reprovisioned with a tno_v3 personal unit!
    async with _appdb.SessionLocal() as db:
        old_bob_m = await db.scalar(
            select(Membership).where(Membership.user_id == bob_uid, Membership.family_id == fid_b)
        )
        assert old_bob_m is not None
        await db.delete(old_bob_m)
        db.add(Membership(user_id=bob_uid, family_id=fid_a, role=Role.member))
        await db.commit()

    import app.config as _cfg

    monkeypatch.setattr(_cfg.get_settings(), "tno_mode", "enforce")

    async with _appdb.SessionLocal() as db:
        cut = await cut_family(
            db,
            fid_a,
            requested_by=alice["user_id"],
            via="owner",
            actor_id=str(alice["user_id"]),
        )
        await db.commit()

    surv_bob = next((r for r in cut.reprovisioned if r.user_id == bob_uid), None)
    assert surv_bob is not None
    async with _appdb.SessionLocal() as db:
        new_fam = await db.get(Family, surv_bob.new_family_id)
        new_fk = await db.scalar(
            select(FamilyKey).where(FamilyKey.family_id == surv_bob.new_family_id)
        )
        new_fmk = await db.scalar(
            select(FamilyMemberKey).where(
                FamilyMemberKey.family_id == surv_bob.new_family_id,
                FamilyMemberKey.user_id == bob_uid,
            )
        )
        assert new_fam is not None
        assert new_fk is not None
        assert new_fk.custody_mode == CUSTODY_TNO_V3
        assert new_fk.wrapped_dek == b""
        assert new_fmk is not None and new_fmk.key_epoch == 1
