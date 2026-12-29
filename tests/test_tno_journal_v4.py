"""Regression tests for client-only Slot 0x04 `VK_Journal` personal diary prose,
Slot 0x02 `DK_Private` journal metadata/unclaimed child journals, and verbatim portable/moveout
preservation without server knowledge of `VK_Journal`."""

from __future__ import annotations

import datetime
import io
import json
import time
import uuid
import zipfile

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.export.portable import (
    apply_portable_import,
    build_portable_archive,
    prepare_portable_import,
)
from app.models.family import FamilyMember
from app.models.journal import JournalEntry
from app.security.boundary import open_family_cipher
from app.security.envelope import (
    ENVELOPE_V2_1,
    SLOT_PRIVATE,
    PrivateSlotUnavailableError,
    decrypt_journal_prose,
    encrypt_journal_prose,
    envelope_version,
)
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.opaque import wrap_vk_journal
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services.feature_flags import PolicyActor
from app.services.journal import decrypt_journal
from app.services.malware import get_scanner
from app.tasks import InlineDispatcher
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper

pytestmark = pytest.mark.asyncio


def _bundle(reg: dict[str, object], *, include_private: bool = True) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],  # type: ignore[arg-type]
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),  # type: ignore[arg-type]
        dk_private=bytearray(reg["dk_priv"]) if include_private else None,  # type: ignore[arg-type]
        priv_vault_seed=bytearray(reg["pv_seed"]),  # type: ignore[arg-type]
        priv_vault_private_seed=(
            bytearray(reg["pvp_seed"]) if include_private else None  # type: ignore[arg-type]
        ),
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
    return {
        "Authorization": f"Bearer {token}",
        "X-Vault-Grant": grant,
    }


async def test_claimed_journal_prose_stays_client_only_0x04_and_survives_archive_moveout(client):
    reg = await _opaque_register_helper(
        client, email="diary-tno@example.com", password="Client-Only-Diary-V4-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    code, login_out, muk = await _opaque_login_helper(
        client, email="diary-tno@example.com", password="Client-Only-Diary-V4-Pass-1!"
    )
    assert code == 200 and muk is not None
    token: str = login_out["access_token"]

    # Client generates 32B VK_Journal (never sent in X-Vault-Grant!)
    vk_journal = b"\x94" * 32
    wrapped_vk_j = wrap_vk_journal(muk, vk_journal=vk_journal, user_id_str=str(uid))
    assert len(wrapped_vk_j) == 61

    async with _appdb.SessionLocal() as s0:
        self_member_id = await s0.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
        assert self_member_id is not None

        # Also add an unclaimed child member in the same family
        child = FamilyMember(
            family_id=fid,
            display_name="Child Profile",
            is_self=False,
        )
        s0.add(child)
        await s0.commit()
        child_id = child.id

    today_iso = datetime.date.today().isoformat()
    secret_prose = "Deeply personal therapy reflection — server must NEVER see these words."
    enc_prose = encrypt_journal_prose(
        vk_journal,
        secret_prose,
        author_user_id=uid,
        entry_date_iso=today_iso,
        place=(fid, self_member_id),
    )

    # 1. Claimed user PUTs 0x04 encrypted_text (even if client accidentally passed text, server blanks text!)
    put_path = f"/families/{fid}/journal-entries"
    r_put = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(self_member_id),
            "entry_date": today_iso,
            "text": "",
            "encrypted_text": enc_prose,
            "mood": 4,
            "tags": ["therapy", "good sleep"],
        },
    )
    assert r_put.status_code == 200, r_put.text
    out = r_put.json()
    assert out["text"] == ""
    assert out["encrypted_text"] == enc_prose
    assert out["author_user_id"] == str(uid)
    assert out["mood"] == 4
    assert out["tags"] == ["therapy", "good sleep"]

    # The author edits the entry. The new text is sealed for the author and day again, as the apps do.
    secret_prose += " Slept better."
    enc_prose = encrypt_journal_prose(
        vk_journal,
        secret_prose,
        author_user_id=uid,
        entry_date_iso=today_iso,
        place=(fid, self_member_id),
    )
    r_edit = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(self_member_id),
            "entry_date": today_iso,
            "text": "",
            "encrypted_text": enc_prose,
            "mood": 4,
            "tags": ["therapy", "good sleep"],
            "expected_updated_at": out["updated_at"],
        },
    )
    assert r_edit.status_code == 200, r_edit.text
    assert r_edit.json()["id"] == out["id"]

    # 2. Verify SQL row: Envelope v2.1 SLOT_PRIVATE (0x02), zero plaintext prose even after server decrypt!
    async with _appdb.SessionLocal() as s1:
        je = await s1.scalar(
            select(JournalEntry).where(
                JournalEntry.family_id == fid, JournalEntry.member_id == self_member_id
            )
        )
        assert je is not None
        assert envelope_version(je.payload_ciphertext) == ENVELOPE_V2_1
        assert je.payload_ciphertext[1] == SLOT_PRIVATE
        assert b"Deeply personal" not in je.payload_ciphertext

        # Tier-1-only bundle (PAT / MCP / recovery-hsm) CANNOT decrypt even mood/tags!
        with with_vault_bundle(_bundle(reg, include_private=False)):
            async with open_family_cipher(
                s1, fid, Principal.user(str(uid)), reason="tier1 check", for_write=False
            ) as c_tier1:
                with pytest.raises(PrivateSlotUnavailableError):
                    decrypt_journal(c_tier1, je)

        # Full family bundle (DK_Standard + DK_Private) sees mood/tags ONLY — prose stays 0x04 ciphertext!
        with with_vault_bundle(_bundle(reg, include_private=True)):
            async with open_family_cipher(
                s1, fid, Principal.user(str(uid)), reason="full check", for_write=False
            ) as c_full:
                raw_payload = json.loads(
                    c_full.decrypt_str(
                        je.payload_ciphertext, context=je.aad_context("payload_ciphertext")
                    )
                )
                assert raw_payload["text"] == ""
                assert raw_payload["encrypted_text"] == enc_prose
                assert raw_payload["mood"] == 4

    # 3. Client decrypts encrypted_text locally with VK_Journal!
    get_path = f"/families/{fid}/journal-entries"
    r_get = await client.get(
        f"{get_path}?member_id={self_member_id}",
        headers=_grant_headers(token, "GET", get_path, _bundle(reg)),
    )
    assert r_get.status_code == 200, r_get.text
    fetched = r_get.json()[0]
    assert (
        decrypt_journal_prose(
            vk_journal,
            fetched["encrypted_text"],
            author_user_id=fetched["author_user_id"],
            entry_date_iso=fetched["entry_date"],
        )
        == secret_prose
    )

    # 4. Unclaimed child journal rejects 0x04 encrypted_text (422) and stores caregiver prose on DK_Private (0x02)
    r_child_bad = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(child_id),
            "entry_date": today_iso,
            "encrypted_text": enc_prose,
            "mood": 5,
        },
    )
    assert r_child_bad.status_code == 422

    r_child_ok = await client.put(
        put_path,
        headers=_grant_headers(token, "PUT", put_path, _bundle(reg)),
        json={
            "member_id": str(child_id),
            "entry_date": today_iso,
            "text": "Child slept well after vaccination.",
            "mood": 5,
        },
    )
    assert r_child_ok.status_code == 200, r_child_ok.text
    assert r_child_ok.json()["text"] == "Child slept well after vaccination."
    assert r_child_ok.json()["encrypted_text"] is None

    # 5. Portable archive / moveout round-trip into a brand-new TNO v3 family preserves 0x04 prose verbatim!
    reg_dest = await _opaque_register_helper(
        client, email="dest-unit@example.com", password="Dest-Unit-Moveout-Pass-2!"
    )
    fid_dest: uuid.UUID = reg_dest["family_id"]

    async with _appdb.SessionLocal() as exp_session:
        with with_vault_bundle(_bundle(reg, include_private=True)):
            archive_fh, _ = await build_portable_archive(
                exp_session,
                fid,
                Principal.worker("moveout"),
                member_ids={self_member_id},
                include_pending=True,
                export_actor=PolicyActor(
                    None,
                    export_mode="transport",
                    member_ids=frozenset({self_member_id}),
                ),
            )
            await exp_session.commit()
            try:
                zip_bytes = archive_fh.read()
            finally:
                archive_fh.close()

    # The author's device puts the words into the two journal files itself (TWINS.md, "Journal
    # words"). It needs them uncompressed, with the entry's own id, in a ZIP without a comment.
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        rows = json.loads(z.read("data/journal_entries.json"))
        shard = z.read("viewer/data/journal_entries-000.js").decode()
        for name in ("data/journal_entries.json", "viewer/data/journal_entries-000.js"):
            info = z.getinfo(name)
            assert (info.compress_type, info.flag_bits, info.extra) == (zipfile.ZIP_STORED, 0, b"")
        assert z.getinfo("viewer/data/boot.js").compress_type == zipfile.ZIP_DEFLATED
    assert zip_bytes[-22:-18] == b"PK\x05\x06"
    assert secret_prose.encode() not in zip_bytes
    [sealed_row] = [row for row in rows if row.get("encrypted_text")]
    assert sealed_row["id"] == fetched["id"]
    assert (sealed_row["text"], sealed_row["author_user_id"]) == ("", str(uid))
    prefix = 'window.__DMD_DELIVER__.push(["journal_entries",0,'
    payload = json.loads(shard[shard.index(prefix) + len(prefix) : -len("]);")])
    assert fetched["id"] in {row["id"] for row in payload["rows"]}

    with await prepare_portable_import(zip_bytes, get_scanner(), family_id=fid_dest) as prepared:
        async with _appdb.SessionLocal() as imp_session:
            with with_vault_bundle(_bundle(reg_dest, include_private=True)):
                outcome = await apply_portable_import(
                    imp_session,
                    fid_dest,
                    prepared,
                    Principal.user(str(reg_dest["user_id"])),
                    dispatcher=InlineDispatcher(),
                    actor_user_id=reg_dest["user_id"],
                )
                await imp_session.commit()
                assert outcome.counts["journal_entries"] == 1

                moved_je = await imp_session.scalar(
                    select(JournalEntry).where(JournalEntry.family_id == fid_dest)
                )
                assert moved_je is not None
                assert moved_je.id != uuid.UUID(fetched["id"])
                assert moved_je.member_id != self_member_id
                assert moved_je.payload_ciphertext[1] == SLOT_PRIVATE

                async with open_family_cipher(
                    imp_session,
                    fid_dest,
                    Principal.user(str(reg_dest["user_id"])),
                    reason="verify moved journal",
                    for_write=False,
                ) as c_dest:
                    moved_payload = decrypt_journal(c_dest, moved_je)
                    assert moved_payload["text"] == ""
                    assert moved_payload["encrypted_text"] == enc_prose
                    assert moved_payload["author_user_id"] == str(uid)
                    # Original author's VK_Journal STILL decrypts after moveout into new family/member/entry ID!
                    assert (
                        decrypt_journal_prose(
                            vk_journal,
                            moved_payload["encrypted_text"],
                            author_user_id=moved_payload["author_user_id"],
                            entry_date_iso=moved_je.entry_date.isoformat(),
                        )
                        == secret_prose
                    )
