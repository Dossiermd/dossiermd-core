"""Regression tests for TNO grants, lazy batches, full-table folding, and blind ingest.

Covers:
- Grants: default dk_standard-only bundle (flags=0x00), 428 vault_private_key_required retry,
  428 vault_key_epoch_mismatch enforcement, and 428 vault_pending_batches retry.
- Batches: lazy VaultBatch decapsulation (200+ batches do not trigger 200 X-Wing decaps),
  per-batch error logging/counting, PublicFamilyCipher per-session VaultBatch reuse, and
  full-table SQL-filtered fold_vault_batches that deletes only unreferenced batches.
- Blind ingest: ordinary authenticated user sessions posting to POST /measurements and
  POST /measurements/batch without X-Vault-Grant succeed via one-way blind ingest.
"""

from __future__ import annotations

import datetime
import logging
import time
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _db
import app.security.boundary as _boundary
from app.models.document import Document, DocumentType
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey, VaultBatch
from app.models.intake import IntakeSubmission
from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType
from app.models.record import MedicalRecord, RecordType
from app.models.share import SharedRecord
from app.models.user import User
from app.security.boundary import (
    _fold_vault_batches_with_cipher,
    open_family_cipher,
    open_public_family_cipher,
    provision_tno_family_key,
)
from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
    SLOT_STANDARD,
    envelope_version,
    generate_dek,
)
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.key_commitment import commit_private, commit_standard
from app.security.principal import Principal
from app.security.tno_metadata import open_tno_grant_cipher
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.security.xwing import XWingKeyPair, xwing_keygen


async def fold_vault_batches(session, family_id, principal) -> int:
    """Drive the production fold (it runs inline on a keyed write lease) under a test bundle."""
    async with open_family_cipher(
        session, family_id, principal, reason="fold public vault batches"
    ) as cipher:
        return await _fold_vault_batches_with_cipher(session, family_id, cipher)


async def _seed_tno_family(
    *,
    email: str = "tno-grants@example.com",
    mask_member_name: bool = False,
    commitments: bool = True,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, int, bytes, bytes, XWingKeyPair, XWingKeyPair]:
    EPOCH_STORE.reset_for_tests()
    dk_std = generate_dek()
    dk_priv = generate_dek()
    vault_kp = xwing_keygen()
    vault_priv_kp = xwing_keygen()

    async with _db.SessionLocal() as s:
        user = User(email=email, display_name="Owner", is_active=True)
        fam = Family(name="Grant Test Unit")
        s.add_all([user, fam])
        await s.flush()
        member = FamilyMember(
            family_id=fam.id,
            user_id=user.id,
            display_name="" if mask_member_name else "Owner",
            is_self=True,
        )
        s.add_all([member, Membership(user_id=user.id, family_id=fam.id, role=Role.owner)])
        await s.flush()
        key = await provision_tno_family_key(
            s,
            fam.id,
            owner_user_id=user.id,
            wrapped_vk=b"client-wrapped-vk-placeholder",
            pub_vault=vault_kp.public_key,
            pub_vault_private=vault_priv_kp.public_key,
        )
        if commitments:
            # As if the owner had already unlocked once: the keys may write.
            key.kc_std = commit_standard(dk_std, fam.id, 1)
            key.kc_priv = commit_private(dk_priv, fam.id, 1)
            await s.flush()  # before any re-read of the key row with populate_existing
        if mask_member_name:
            async with open_public_family_cipher(s, fam.id, member_id=member.id) as pub_c:
                member.display_name_ciphertext = pub_c.encrypt_str(
                    "Owner", context=member.aad_context("display_name_ciphertext")
                )
        await s.commit()
        return (
            user.id,
            fam.id,
            member.id,
            user.token_version,
            dk_std,
            dk_priv,
            vault_kp,
            vault_priv_kp,
        )


@pytest.mark.asyncio
async def test_standard_only_bundle_reads_standard_and_428s_on_private_row(client):
    uid, fid, mid, tv, dk_std, dk_priv, vault_kp, vault_priv_kp = await _seed_tno_family(
        email="grant-priv@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/records"

    # Seed one standard v2.1 record
    async with _db.SessionLocal() as s:
        full_bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
            priv_vault_seed=bytearray(vault_kp.seed),
            priv_vault_private_seed=bytearray(vault_priv_kp.seed),
        )
        with with_vault_bundle(full_bundle):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed std") as c:
                std_rec = MedicalRecord(
                    family_id=fid,
                    member_id=mid,
                    record_type=RecordType.condition,
                    title_ciphertext=b"",
                )
                s.add(std_rec)
                await s.flush()
                std_rec.title_ciphertext = c.encrypt_str(
                    "Standard Asthma",
                    context=std_rec.aad_context("title_ciphertext"),
                    private=False,
                )
        await s.commit()

    # 1. Default dk_standard-only bundle (flags=0x00) reads standard rows cleanly
    epoch = EPOCH_STORE.current_epoch()
    std_only_bundle = VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))
    std_grant = seal_vault_grant(
        epoch=epoch,
        bundle=std_only_bundle,
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r_std = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": std_grant}
    )
    assert r_std.status_code == 200, r_std.text
    assert [r["title"] for r in r_std.json()] == ["Standard Asthma"]

    # 2. Add a private (SLOT_PRIVATE) record
    async with _db.SessionLocal() as s:
        full_bundle2 = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
        )
        with with_vault_bundle(full_bundle2):
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="seed priv"
            ) as c:
                priv_rec = MedicalRecord(
                    family_id=fid,
                    member_id=mid,
                    record_type=RecordType.note,
                    exclude_from_processing=True,
                    title_ciphertext=b"",
                )
                s.add(priv_rec)
                await s.flush()
                priv_rec.title_ciphertext = c.encrypt_str(
                    "Private Therapy Note",
                    context=priv_rec.aad_context("title_ciphertext"),
                    private=True,
                )
        await s.commit()

    # 3. Same dk_standard-only bundle hitting the private row raises HTTP 428 vault_private_key_required
    r_need_priv = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": std_grant}
    )
    assert r_need_priv.status_code == 428, r_need_priv.text
    detail = r_need_priv.json()["detail"]
    assert detail["code"] == "vault_private_key_required"
    assert detail["family_id"] == str(fid)
    assert "vault_epoch" in detail

    # 4. Single retry attaching dk_private succeeds and returns both rows
    with_priv_bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv),
    )
    priv_grant = seal_vault_grant(
        epoch=epoch,
        bundle=with_priv_bundle,
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r_ok = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": priv_grant}
    )
    assert r_ok.status_code == 200, r_ok.text
    assert sorted(r["title"] for r in r_ok.json()) == ["Private Therapy Note", "Standard Asthma"]

    # 5. Explicit require_private=True on open_family_cipher raises 428 vault_private_key_required
    async with _db.SessionLocal() as s:
        with with_vault_bundle(
            VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))
        ):
            with pytest.raises(HTTPException) as exc_info:
                async with open_family_cipher(
                    s,
                    fid,
                    Principal.user(str(uid)),
                    reason="explicit private",
                    for_write=False,
                    require_private=True,
                ):
                    pass
            assert exc_info.value.status_code == 428
            assert exc_info.value.detail["code"] == "vault_private_key_required"


@pytest.mark.asyncio
async def test_key_epoch_mismatch_refused_with_428(client):
    uid, fid, mid, tv, dk_std, dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email="grant-epoch@example.com"
    )
    # Advance FamilyKey.key_epoch to 2 and seed one record so GET /records opens the cipher
    async with _db.SessionLocal() as s:
        fk = await s.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk is not None
        fk.key_epoch = 2
        fk.kc_std = commit_standard(dk_std, fid, 2)
        fk.kc_priv = commit_private(dk_priv, fid, 2)
        await s.flush()
        with with_vault_bundle(
            VaultKeyBundle(family_id=fid, key_epoch=2, dk_standard=bytearray(dk_std))
        ):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed e2") as c:
                rec = MedicalRecord(
                    family_id=fid,
                    member_id=mid,
                    record_type=RecordType.condition,
                    title_ciphertext=b"",
                )
                s.add(rec)
                await s.flush()
                rec.title_ciphertext = c.encrypt_str(
                    "Epoch 2 Condition", context=rec.aad_context("title_ciphertext")
                )
        await s.commit()

    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/records"
    epoch = EPOCH_STORE.current_epoch()

    # Grant claiming key_epoch=1 is refused with 428 vault_key_epoch_mismatch
    stale_epoch_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std)),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    res = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": stale_epoch_grant}
    )
    assert res.status_code == 428, res.text
    detail = res.json()["detail"]
    assert detail["code"] == "vault_key_epoch_mismatch"
    assert detail["family_id"] == str(fid)
    assert detail["expected_key_epoch"] == 2
    assert detail["actual_key_epoch"] == 1
    assert "vault_epoch" in detail

    # open_tno_grant_cipher enforces key_epoch identically
    async with _db.SessionLocal() as s:
        with with_vault_bundle(
            VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))
        ):
            with pytest.raises(HTTPException) as exc_info:
                await open_tno_grant_cipher(s, fid)
            assert exc_info.value.status_code == 428
            assert exc_info.value.detail["code"] == "vault_key_epoch_mismatch"

    # Matching key_epoch=2 succeeds
    ok_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(family_id=fid, key_epoch=2, dk_standard=bytearray(dk_std)),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    ok_res = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": ok_grant}
    )
    assert ok_res.status_code == 200, ok_res.text


@pytest.mark.asyncio
async def test_pending_batches_returns_428_without_seed_and_succeeds_on_retry(client):
    uid, fid, mid, tv, dk_std, _dk_priv, vault_kp, _vpkp = await _seed_tno_family(
        email="grant-batches@example.com"
    )
    async with _db.SessionLocal() as s:
        rec = MedicalRecord(
            family_id=fid,
            member_id=mid,
            record_type=RecordType.condition,
            title_ciphertext=b"",
        )
        s.add(rec)
        await s.flush()
        async with open_public_family_cipher(s, fid, member_id=mid) as pub_c:
            rec.title_ciphertext = pub_c.encrypt_str(
                "Pending Batch Finding", context=rec.aad_context("title_ciphertext")
            )
        await s.commit()

    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/records"
    epoch = EPOCH_STORE.current_epoch()

    # Without priv_vault_seed -> 428 vault_pending_batches
    no_seed_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std)),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r_pending = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": no_seed_grant}
    )
    assert r_pending.status_code == 428, r_pending.text
    detail = r_pending.json()["detail"]
    assert detail["code"] == "vault_pending_batches"
    assert detail["family_id"] == str(fid)
    assert "vault_epoch" in detail

    # Retry with priv_vault_seed -> 200
    with_seed_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        ),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    r_ok = await client.get(
        path, headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": with_seed_grant}
    )
    assert r_ok.status_code == 200, r_ok.text
    assert [r["title"] for r in r_ok.json()] == ["Pending Batch Finding"]


@pytest.mark.asyncio
async def test_lazy_batch_loading_avoids_200_decaps_and_counts_corrupt_batch(
    client, monkeypatch, caplog
):
    uid, fid, mid, _tv, dk_std, _dk_priv, vault_kp, _vpkp = await _seed_tno_family(
        email="lazy-batches@example.com"
    )
    # Create 1 real v3 record + 205 additional unreferenced VaultBatch rows + 1 corrupt batch
    async with _db.SessionLocal() as s:
        rec = MedicalRecord(
            family_id=fid,
            member_id=mid,
            record_type=RecordType.condition,
            title_ciphertext=b"",
        )
        s.add(rec)
        await s.flush()
        async with open_public_family_cipher(s, fid, member_id=mid) as pub_c:
            rec.title_ciphertext = pub_c.encrypt_str(
                "Single Target Row", context=rec.aad_context("title_ciphertext")
            )
            target_batch_id = pub_c.batch_id

        dummy_batches = [
            VaultBatch(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                slot=SLOT_STANDARD,
                kem_capsule=b"\x00" * 1120,
                commit_tag=b"\x00" * 32,
            )
            for _ in range(205)
        ]
        corrupt_batch_id = uuid.uuid4()
        corrupt_batch = VaultBatch(
            id=corrupt_batch_id,
            family_id=fid,
            member_id=mid,
            slot=SLOT_STANDARD,
            kem_capsule=b"\xff" * 1120,
            commit_tag=b"\xaa" * 32,
        )
        s.add_all(dummy_batches + [corrupt_batch])
        await s.commit()
        rec_id = rec.id

    real_decaps = _boundary.decapsulate_batch_dek
    decaps_calls: list[uuid.UUID] = []

    def _counting_decaps(**kwargs):
        decaps_calls.append(kwargs["batch_id"])
        return real_decaps(**kwargs)

    monkeypatch.setattr(_boundary, "decapsulate_batch_dek", _counting_decaps)
    before_errors = _boundary.BATCH_UNWRAP_ERROR_COUNT

    async with _db.SessionLocal() as s:
        bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        )
        with with_vault_bundle(bundle):
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="lazy read", for_write=False
            ) as c:
                # Opening the cipher performs ZERO eager X-Wing decapsulations!
                assert decaps_calls == []
                rec_row = await s.get(MedicalRecord, rec_id)
                assert rec_row is not None
                assert (
                    c.decrypt_str(
                        rec_row.title_ciphertext, context=rec_row.aad_context("title_ciphertext")
                    )
                    == "Single Target Row"
                )
                # Decrypted ONLY the single referenced batch!
                assert decaps_calls == [target_batch_id]
                # Second decrypt of the same batch hits the in-cipher cache (still 1 decap!)
                assert (
                    c.decrypt_str(
                        rec_row.title_ciphertext, context=rec_row.aad_context("title_ciphertext")
                    )
                    == "Single Target Row"
                )
                assert decaps_calls == [target_batch_id]

                # Reading a row pointing to a corrupt batch logs + increments error counter
                corrupt_blob = (
                    bytes([ENVELOPE_V3, SLOT_STANDARD]) + corrupt_batch_id.bytes + b"\x00" * 32
                )
                with caplog.at_level(logging.WARNING, logger="app.security.boundary"):
                    with pytest.raises(InvalidTag):
                        c.decrypt(corrupt_blob, context=b"corrupt")
                assert c.batch_unwrap_errors == 1
                assert _boundary.BATCH_UNWRAP_ERROR_COUNT == before_errors + 1
                assert any("vault_batch unwrap failed" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_public_cipher_reuses_one_vault_batch_per_session(client):
    _uid, fid, mid, _tv, _dk_std, _dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email="lazy-reuse@example.com"
    )
    async with _db.SessionLocal() as s:
        async with open_public_family_cipher(s, fid, member_id=mid) as c1:
            b1 = c1.batch_id
        async with open_public_family_cipher(s, fid, member_id=mid) as c2:
            b2 = c2.batch_id
        async with open_public_family_cipher(s, fid, member_id=mid) as c3:
            b3 = c3.batch_id
        assert b1 == b2 == b3

        # Different slot opens a distinct batch
        async with open_public_family_cipher(s, fid, member_id=mid, private=True) as c_priv:
            b_priv = c_priv.batch_id
        assert b_priv != b1
        await s.commit()

        batches = list(
            (await s.execute(select(VaultBatch).where(VaultBatch.family_id == fid))).scalars()
        )
        assert len(batches) == 2


@pytest.mark.asyncio
async def test_fold_vault_batches_full_table_and_deletes_only_unreferenced_batches(client):
    uid, fid, mid, _tv, dk_std, dk_priv, vault_kp, vault_priv_kp = await _seed_tno_family(
        email="lazy-fold@example.com", mask_member_name=True
    )
    # Seed v3 rows across Measurement, IntakeSubmission, MedicalRecord, Document,
    # Integration, SharedRecord, plus a SLOT_PRIVATE MedicalRecord in its own batch.
    async with _db.SessionLocal() as s:
        async with open_public_family_cipher(s, fid, member_id=mid) as pub_std:
            std_batch_id = pub_std.batch_id
            from typing import cast

            from app.security.envelope import FamilyCipher
            from app.services.measurement import MeasurementValue, write_measurement_value

            meas = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.heart_rate,
                unit="bpm",
                measured_at=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=datetime.UTC),
                value_ciphertext=b"",
            )
            write_measurement_value(
                cast(FamilyCipher, pub_std),
                meas,
                reading=MeasurementValue(72.0, None, None),
                mode="ingest",
            )
            s.add(meas)

            intake = IntakeSubmission(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                source="link",
                answers_ciphertext=b"",
            )
            intake.answers_ciphertext = pub_std.encrypt_str(
                '{"allergy":"peanuts"}', context=intake.aad_context("answers_ciphertext")
            )
            s.add(intake)

            rec_std = MedicalRecord(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                record_type=RecordType.condition,
                title_ciphertext=b"",
            )
            rec_std.title_ciphertext = pub_std.encrypt_str(
                "Foldable Condition", context=rec_std.aad_context("title_ciphertext")
            )
            s.add(rec_std)

            doc = Document(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                filename="redacted.bin",
                content_type="application/pdf",
                document_type=DocumentType.lab_report,
                size_bytes=4,
                content_ciphertext=b"",
            )
            doc.filename_ciphertext = pub_std.encrypt_str(
                '{"filename":"labs.pdf","display_name":"Labs"}',
                context=doc.aad_context("filename_ciphertext"),
            )
            doc.content_ciphertext = pub_std.encrypt(
                b"%PDF", context=doc.aad_context("content_ciphertext")
            )
            s.add(doc)

            integ = Integration(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                provider="oura",
                status="disabled",
                credentials_ciphertext=b"",
            )
            integ.credentials_ciphertext = pub_std.encrypt_str(
                "{}", context=integ.aad_context("credentials_ciphertext")
            )
            s.add(integ)

            shared = SharedRecord(
                id=uuid.uuid4(),
                source_record_id=rec_std.id,
                owner_family_id=fid,
                recipient_family_id=fid,
                source_member_id=mid,
                shared_by_user_id=uid,
                payload_ciphertext=b"opaque",
                cek_wrapped_owner=b"owner-wrap",
                cek_wrapped_recipient=b"",
            )
            shared.cek_wrapped_recipient = pub_std.encrypt(
                b"k" * 32, context=shared.cek_context("cek_wrapped_recipient")
            )
            s.add(shared)

        async with open_public_family_cipher(s, fid, member_id=mid, private=True) as pub_priv:
            priv_batch_id = pub_priv.batch_id
            rec_priv = MedicalRecord(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=mid,
                record_type=RecordType.note,
                exclude_from_processing=True,
                title_ciphertext=b"",
            )
            rec_priv.title_ciphertext = pub_priv.encrypt_str(
                "Private Blind Note", context=rec_priv.aad_context("title_ciphertext")
            )
            s.add(rec_priv)

        await s.commit()
        ids = (meas.id, intake.id, rec_std.id, doc.id, integ.id, shared.id, rec_priv.id)

    # 1. Fold with ONLY dk_standard + priv_vault_seed (no dk_private / no priv_vault_private_seed)
    async with _db.SessionLocal() as s:
        std_only_seed = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        )
        with with_vault_bundle(std_only_seed):
            folded_std = await fold_vault_batches(s, fid, Principal.user(str(uid)))
            await s.commit()
        # Measurement + FamilyMember + IntakeSubmission + MedicalRecord + Document + Integration + SharedRecord
        assert folded_std >= 7

        remaining = list(
            (await s.execute(select(VaultBatch).where(VaultBatch.family_id == fid))).scalars()
        )
        remaining_ids = {b.id for b in remaining}
        # Standard batch deleted; private batch PRESERVED because private row is still v3!
        assert std_batch_id not in remaining_ids
        assert priv_batch_id in remaining_ids

    # 2. Fold again with dk_private + priv_vault_private_seed -> private row folds & priv batch deleted!
    async with _db.SessionLocal() as s:
        full_bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
            priv_vault_seed=bytearray(vault_kp.seed),
            priv_vault_private_seed=bytearray(vault_priv_kp.seed),
        )
        with with_vault_bundle(full_bundle):
            folded_priv = await fold_vault_batches(s, fid, Principal.user(str(uid)))
            await s.commit()
        assert folded_priv == 1

        remaining_after = list(
            (await s.execute(select(VaultBatch).where(VaultBatch.family_id == fid))).scalars()
        )
        assert remaining_after == []

    # 3. Verify every row across every table is Envelope v2.1 and decrypts cleanly with NO seeds
    meas_id, intake_id, rec_std_id, doc_id, integ_id, shared_id, rec_priv_id = ids
    async with _db.SessionLocal() as s:
        no_seed_bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
        )
        with with_vault_bundle(no_seed_bundle):
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="verify all folded", for_write=False
            ) as c:
                m_row = await s.get(Measurement, meas_id)
                assert (
                    m_row is not None and envelope_version(m_row.value_ciphertext) == ENVELOPE_V2_1
                )
                in_row = await s.get(IntakeSubmission, intake_id)
                assert (
                    in_row is not None
                    and envelope_version(in_row.answers_ciphertext) == ENVELOPE_V2_1
                )
                assert (
                    c.decrypt_str(
                        in_row.answers_ciphertext, context=in_row.aad_context("answers_ciphertext")
                    )
                    == '{"allergy":"peanuts"}'
                )
                rs_row = await s.get(MedicalRecord, rec_std_id)
                assert (
                    rs_row is not None
                    and envelope_version(rs_row.title_ciphertext) == ENVELOPE_V2_1
                )
                assert (
                    c.decrypt_str(
                        rs_row.title_ciphertext, context=rs_row.aad_context("title_ciphertext")
                    )
                    == "Foldable Condition"
                )
                d_row = await s.get(Document, doc_id)
                assert d_row is not None and d_row.filename_ciphertext is not None
                assert envelope_version(d_row.filename_ciphertext) == ENVELOPE_V2_1
                assert (
                    c.decrypt_str(
                        d_row.filename_ciphertext, context=d_row.aad_context("filename_ciphertext")
                    )
                    == '{"filename":"labs.pdf","display_name":"Labs"}'
                )
                ig_row = await s.get(Integration, integ_id)
                assert (
                    ig_row is not None
                    and envelope_version(ig_row.credentials_ciphertext) == ENVELOPE_V2_1
                )
                assert (
                    c.decrypt_str(
                        ig_row.credentials_ciphertext,
                        context=ig_row.aad_context("credentials_ciphertext"),
                    )
                    == "{}"
                )
                sh_row = await s.get(SharedRecord, shared_id)
                assert sh_row is not None and sh_row.cek_wrapped_recipient is not None
                assert envelope_version(sh_row.cek_wrapped_recipient) == ENVELOPE_V2_1
                assert (
                    c.decrypt(
                        sh_row.cek_wrapped_recipient,
                        context=sh_row.cek_context("cek_wrapped_recipient"),
                    )
                    == b"k" * 32
                )
                rp_row = await s.get(MedicalRecord, rec_priv_id)
                assert (
                    rp_row is not None
                    and envelope_version(rp_row.title_ciphertext) == ENVELOPE_V2_1
                )
                assert (
                    c.decrypt_str(
                        rp_row.title_ciphertext, context=rp_row.aad_context("title_ciphertext")
                    )
                    == "Private Blind Note"
                )


@pytest.mark.asyncio
async def test_background_write_session_blind_ingest_without_vault_grant(client):
    uid, fid, mid, tv, dk_std, _dk_priv, vault_kp, _vpkp = await _seed_tno_family(
        email="blind-ingest@example.com", mask_member_name=True
    )
    token = create_token(str(uid), "access", token_version=tv)
    # A keyless session write is taken only from a request that says so. The
    # unmarked request's 428 is pinned in tests/test_tno_one_way_measurements.py.
    background = {"Authorization": f"Bearer {token}", "X-DossierMD-Background-Write": "1"}

    # 1. A marked background POST /measurements with NO X-Vault-Grant succeeds via blind ingest!
    r_post = await client.post(
        f"/families/{fid}/measurements",
        headers=background,
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "value": 68.0,
            "unit": "bpm",
            "measured_at": "2026-06-01T10:00:00Z",
        },
    )
    assert r_post.status_code == 201, r_post.text
    assert r_post.json()["value"] == 68.0

    # 2. A marked background POST /measurements/batch with NO X-Vault-Grant succeeds the same way!
    r_batch = await client.post(
        f"/families/{fid}/measurements/batch",
        headers=background,
        json={
            "measurements": [
                {
                    "member_id": str(mid),
                    "metric_type": "heart_rate",
                    "value": 71.0,
                    "unit": "bpm",
                    "measured_at": "2026-06-01T11:00:00Z",
                },
                {
                    "member_id": str(mid),
                    "metric_type": "heart_rate",
                    "value": 74.0,
                    "unit": "bpm",
                    "measured_at": "2026-06-01T12:00:00Z",
                },
            ]
        },
    )
    assert r_batch.status_code == 201, r_batch.text

    # Verify stored rows are Envelope v3
    async with _db.SessionLocal() as s:
        rows = list(
            (await s.execute(select(Measurement).where(Measurement.family_id == fid))).scalars()
        )
        assert len(rows) == 3
        assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V3 for m in rows)

    # 3. Reading them back with X-Vault-Grant (+ priv_vault_seed) returns all 3 values!
    get_path = f"/families/{fid}/measurements"
    epoch = EPOCH_STORE.current_epoch()
    read_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        ),
        bearer_token=token,
        method="GET",
        path=get_path,
        timestamp=int(time.time()),
    )
    r_get = await client.get(
        f"{get_path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": read_grant},
    )
    assert r_get.status_code == 200, r_get.text
    assert sorted(item["value"] for item in r_get.json()) == [68.0, 71.0, 74.0]

    # 4. Explicit STALE X-Vault-Grant on POST /measurements still returns 428 vault_grant_stale
    stale_post_grant = seal_vault_grant(
        epoch=epoch,
        bundle=VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std)),
        bearer_token=token,
        method="POST",
        path=f"/families/{fid}/measurements",
        timestamp=int(time.time()) - 180,
    )
    r_stale = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": stale_post_grant},
        json={
            "member_id": str(mid),
            "metric_type": "heart_rate",
            "value": 75.0,
            "unit": "bpm",
            "measured_at": "2026-06-01T13:00:00Z",
        },
    )
    assert r_stale.status_code == 428, r_stale.text
    assert r_stale.json()["detail"]["code"] == "vault_grant_stale"
