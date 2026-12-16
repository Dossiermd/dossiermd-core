"""Integration tests for Zero-Standing-Key boundary, VaultBatch pre-loading, and HTTP 428."""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey, VaultBatch
from app.models.record import MedicalRecord, RecordType
from app.models.user import User
from app.security.boundary import (
    CUSTODY_TNO_V3,
    open_family_cipher,
    open_public_family_cipher,
    provision_tno_family_key,
)
from app.security.envelope import generate_dek
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.principal import Principal
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.security.xwing import xwing_keygen


@pytest.mark.asyncio
async def test_tno_v3_vault_zero_standing_keys_http_428_and_public_batch_ingest(client):
    """Proves a tno_v3 vault stores zero KMS DEKs, returns HTTP 428 when locked or skewed,
    accepts headless Envelope v3 writes with zero read keys, and reads them synchronously
    via X-Vault-Grant."""
    EPOCH_STORE.reset_for_tests()
    dk_std = generate_dek()
    dk_priv = generate_dek()
    vault_kp = xwing_keygen()
    vault_priv_kp = xwing_keygen()

    async with _db.SessionLocal() as s:
        user = User(email="tno-owner@example.com", display_name="Owner", is_active=True)
        fam = Family(name="TNO Unit")
        s.add_all([user, fam])
        await s.flush()
        member = FamilyMember(family_id=fam.id, user_id=user.id, display_name="Owner", is_self=True)
        s.add_all([member, Membership(user_id=user.id, family_id=fam.id, role=Role.owner)])
        await s.flush()

        fk = await provision_tno_family_key(
            s,
            fam.id,
            owner_user_id=user.id,
            wrapped_vk=b"client-wrapped-vk-placeholder",
            pub_vault=vault_kp.public_key,
            pub_vault_private=vault_priv_kp.public_key,
        )
        assert fk.custody_mode == CUSTODY_TNO_V3
        assert fk.wrapped_dek == b""  # ZERO standing DEKs at rest

        # Headless 3:00 AM background writer seals a record via PublicFamilyCipher (0 read keys!)
        rec = MedicalRecord(
            family_id=fam.id,
            member_id=member.id,
            record_type=RecordType.condition,
            title_ciphertext=b"",
        )
        s.add(rec)
        await s.flush()
        async with open_public_family_cipher(s, fam.id, member_id=member.id) as pub_cipher:
            rec.title_ciphertext = pub_cipher.encrypt_str(
                "Nocturnal Arrhythmia Alert", context=rec.aad_context("title_ciphertext")
            )
        await s.commit()
        uid, fid, mid, tv = user.id, fam.id, member.id, user.token_version

    # Verify a VaultBatch row was stored
    async with _db.SessionLocal() as s:
        batches = list(
            (await s.execute(select(VaultBatch).where(VaultBatch.family_id == fid))).scalars()
        )
        assert len(batches) == 1

    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/records"

    # 1. Request WITH Bearer token but WITHOUT X-Vault-Grant -> HTTP 428 vault_locked (never 401!)
    locked_res = await client.get(path, headers={"Authorization": f"Bearer {token}"})
    assert locked_res.status_code == 428, locked_res.text
    assert locked_res.json()["detail"]["code"] == "vault_locked"
    assert "x-vault-epoch" in {k.lower() for k in locked_res.headers}

    # 2. Request with clock-skewed X-Vault-Grant -> HTTP 428 vault_grant_stale
    epoch = EPOCH_STORE.current_epoch()
    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
        priv_vault_seed=bytearray(vault_kp.seed),
        priv_vault_private_seed=bytearray(vault_priv_kp.seed),
    )
    stale_grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()) - 180,
    )
    stale_res = await client.get(
        path,
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": stale_grant},
    )
    assert stale_res.status_code == 428, stale_res.text
    assert stale_res.json()["detail"]["code"] == "vault_grant_stale"

    # 3. Request with valid request-bound X-Vault-Grant -> pre-loads VaultBatch & returns 200!
    valid_grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    ok_res = await client.get(
        path,
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": valid_grant},
    )
    assert ok_res.status_code == 200, ok_res.text
    titles = [r["title"] for r in ok_res.json()]
    assert titles == ["Nocturnal Arrhythmia Alert"]

    # 4. Tampering with pub_vault in SQL is caught by Server_Seal_Key MAC before encapsulating!
    async with _db.SessionLocal() as s:
        fk_row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()
        attacker_kp = xwing_keygen()
        fk_row.pub_vault = attacker_kp.public_key
        await s.commit()

    async with _db.SessionLocal() as s:
        with pytest.raises(PermissionError, match="authenticity MAC"):
            async with open_public_family_cipher(s, fid, member_id=mid):
                pass

    # 5. Scoped worker/PAT bundle via with_vault_bundle works without HTTP context
    worker_bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        priv_vault_seed=bytearray(vault_kp.seed),
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(worker_bundle):
            async with open_family_cipher(
                s, fid, Principal.worker("test"), reason="worker read", for_write=False
            ) as c:
                assert not c.has_private_key
                rec_row = (
                    await s.execute(select(MedicalRecord).where(MedicalRecord.family_id == fid))
                ).scalar_one()
                assert (
                    c.decrypt_str(
                        rec_row.title_ciphertext, context=rec_row.aad_context("title_ciphertext")
                    )
                    == "Nocturnal Arrhythmia Alert"
                )
