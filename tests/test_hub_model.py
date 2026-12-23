"""Hub model and registry placement."""

from __future__ import annotations

import uuid

import pytest
from cryptography.exceptions import InvalidTag

import app.db as db
from app.backup.archive import BACKUP_TABLES
from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
from app.models.hub import Hub
from app.models.report import ProfileShareLink
from app.security.principal import Principal
from app.security.rotation import ENCRYPTED_MODELS
from app.services.erasure.sweep import purge_tables
from tests.device_transport import open_family_cipher
from tests.hub_helpers import ctx

_P = Principal.worker("test")


@pytest.mark.asyncio
async def test_hub_payload_is_bound_to_its_row(client):
    _token, fid, member_id = await ctx(client, "hub-model@example.com")
    async with db.SessionLocal() as s:
        a = Hub(id=uuid.uuid4(), family_id=fid, member_id=member_id, payload_ciphertext=b"")
        b = Hub(id=uuid.uuid4(), family_id=fid, member_id=member_id, payload_ciphertext=b"")
        async with open_family_cipher(s, fid, _P, reason="test") as cipher:
            a.payload_ciphertext = cipher.encrypt_str(
                '{"title":"x"}', context=a.aad_context("payload_ciphertext")
            )
            b.payload_ciphertext = cipher.encrypt_str(
                '{"title":"y"}', context=b.aad_context("payload_ciphertext")
            )
            s.add_all([a, b])
            assert (
                cipher.decrypt_str(
                    a.payload_ciphertext, context=a.aad_context("payload_ciphertext")
                )
                == '{"title":"x"}'
            )
            # AAD binds the blob to its row: a payload moved to another hub must not decrypt.
            with pytest.raises(InvalidTag):
                cipher.decrypt_str(
                    a.payload_ciphertext, context=b.aad_context("payload_ciphertext")
                )
        # A lease cannot be reused after its root transaction commits.
        await s.commit()
    assert a.aad_context("payload_ciphertext") == f"hub:{a.id}|payload_ciphertext".encode()


def test_hub_is_in_every_registry():
    encrypted = {
        (spec.model.__tablename__, f.attr) for spec in ENCRYPTED_MODELS for f in spec.fields
    }
    assert ("hubs", "payload_ciphertext") in encrypted
    entry = [e for e in BACKUP_TABLES if e[0] is Hub]
    assert entry and entry[0][1] == frozenset({"created_by_user_id"})
    assert "hubs" in ARCHIVE_TABLES or "hubs" in ARCHIVE_EXCLUDED_TABLES
    assert "hubs" in {t.name for t in purge_tables()}
    assert "hub_ref" in ProfileShareLink.__table__.c
