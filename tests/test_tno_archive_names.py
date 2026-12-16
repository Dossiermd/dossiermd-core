"""A tno_v3 family's portable archive keeps its people's and documents' names.

The archive decrypts each name into the loaded row, then captures the member photo and the
document file. The capture re-read the row from the database (``populate_existing``), which put
back the stored name, blank or redacted on a tno_v3 vault, so every archive of a default-install
family had unnamed people, in ``members.json``, the FHIR bundle, the viewer and a re-import.
"""

from __future__ import annotations

import json
import time
import zipfile

import pytest

import app.db as _db
from app.export.portable import build_portable_archive
from app.models.document import Document, DocumentType
from app.security.boundary import open_family_cipher
from app.security.grant_context import (
    EPOCH_STORE,
    GrantRequestContext,
    _grant_ctx,
    with_vault_bundle,
)
from app.security.principal import Principal
from app.security.tno_metadata import persist_and_mask_document_names
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


@pytest.mark.asyncio
async def test_a_tno_v3_archive_keeps_member_and_document_names(client):
    uid, fid, mid, tv, dk_std, dk_priv, vault_kp, vault_priv_kp = await _seed_tno_family(
        email="archive-names@example.com", mask_member_name=True
    )

    def bundle() -> VaultKeyBundle:
        return VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
            priv_vault_seed=bytearray(vault_kp.seed),
            priv_vault_private_seed=bytearray(vault_priv_kp.seed),
        )

    async with _db.SessionLocal() as s:
        with with_vault_bundle(bundle()):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed") as c:
                doc = Document(
                    family_id=fid,
                    member_id=mid,
                    filename="",
                    content_type="text/plain",
                    size_bytes=0,
                    document_type=DocumentType.other,
                    content_ciphertext=b"",
                )
                s.add(doc)
                await persist_and_mask_document_names(
                    s, c, doc, filename="bloods.txt", display_name="Spring bloods"
                )
        await s.commit()

    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/archive"
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=bundle(),
        bearer_token=token,
        method="GET",
        path=path,
        timestamp=int(time.time()),
    )
    ctx = GrantRequestContext(
        bearer_token=token,
        grant_header=grant,
        method="GET",
        path=path,
        received_at=int(time.time()),
    )
    tok = _grant_ctx.set(ctx)
    try:
        async with _db.SessionLocal() as s:
            spool, _name = await build_portable_archive(s, fid, Principal.user(str(uid)))
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)
    with spool, zipfile.ZipFile(spool) as z:
        members = json.loads(z.read("data/members.json"))
        documents = json.loads(z.read("data/documents.json"))
    assert [m["display_name"] for m in members] == ["Owner"]
    assert [(d["filename"], d["display_name"]) for d in documents] == [
        ("bloods.txt", "Spring bloods")
    ]
