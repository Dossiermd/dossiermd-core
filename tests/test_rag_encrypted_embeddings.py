"""RAG embeddings are encrypted at rest (security review — the plaintext-vector leak).

Before the fix, each chunk's embedding was a plaintext pgvector column beside the encrypted
text; with the default hash-stub embedder it was a dictionary-exact function of the Tier-1
text, so a DB dump recovered record titles with no key. Now the vector is AES-256-GCM under
the family DEK (AAD-bound to the chunk) and retrieval ranks in memory inside the boundary.

These run on the SQLite harness (the chunk tables no longer carry a pgvector-only type), so
the full encrypted round-trip — index → encrypted-at-rest → in-memory retrieval → Tier-2
exclusion — is now a real executing assertion, not a source grep.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.config import get_settings
from app.models.embedding import RecordChunk
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord, RecordType
from app.rag.indexer import reindex_family
from app.rag.retrieval import retrieve
from app.rag.vecmath import pack_vector, unpack_vector
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.kms import get_kms
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance

PW = "correct horse battery staple"
_P = Principal.worker("rag-test")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _family_aad(fid: uuid.UUID) -> bytes:
    return f"family:{fid}".encode()


async def _register(client, email: str) -> str:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PW,
            "display_name": "x",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


async def _unit(client, token: str) -> uuid.UUID:
    me = (await client.get("/me", headers=_auth(token))).json()
    return uuid.UUID(me["units"][0]["id"])


async def _make_condition(fid: uuid.UUID, member_id: uuid.UUID, title: str) -> uuid.UUID:
    async with db.SessionLocal() as s:
        rec = MedicalRecord(
            family_id=fid,
            member_id=member_id,
            record_type=RecordType.condition,
            title_ciphertext=b"",
        )
        s.add(rec)
        await s.flush()
        async with open_family_cipher(s, fid, _P, reason="test write") as c:
            rec.title_ciphertext = c.encrypt_str(title, context=rec.aad_context("title_ciphertext"))
        await s.commit()
        return rec.id


async def test_index_snapshot_refreshes_a_record_cached_before_rotation(client):
    from tests.key_change_helpers import change_family_keys

    token = await _register(client, "rag-cached-rotation@example.com")
    fid = await _unit(client, token)
    async with db.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
    record_id = await _make_condition(fid, member_id, "Synthetic rotation control")
    async with db.SessionLocal() as indexing:
        cached = await indexing.get(MedicalRecord, record_id)
        await indexing.commit()
        async with db.SessionLocal() as rotating:
            await change_family_keys(rotating, fid, principal=_P)
            await rotating.commit()
        assert await reindex_family(indexing, fid, full=True) == 1
        assert cached is await indexing.get(MedicalRecord, record_id)


@pytest.mark.asyncio
async def test_rag_embeddings_encrypted_at_rest_and_retrieval_ranks(client):
    token = await _register(client, "rag-enc@example.com")
    fid = await _unit(client, token)
    async with db.SessionLocal() as s:
        member_id = (
            (await s.execute(select(FamilyMember.id).where(FamilyMember.family_id == fid)))
            .scalars()
            .first()
        )

    penicillin = await _make_condition(fid, member_id, "Penicillin allergy")
    await _make_condition(fid, member_id, "Broken left arm")

    async with db.SessionLocal() as s:
        written = await reindex_family(s, fid, full=True)
        await s.commit()
    assert written >= 2

    dim = get_settings().embedding_dim
    async with db.SessionLocal() as s:
        key = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()
        dek = get_kms().unwrap(key.wrapped_dek, aad=_family_aad(fid))
        cipher = FamilyCipher(family_id=str(fid), _dek=bytearray(dek))
        chunk = (
            (await s.execute(select(RecordChunk).where(RecordChunk.family_id == fid)))
            .scalars()
            .first()
        )

    # (1) Encrypted at rest: the stored blob is NOT a plaintext packed vector — it carries the
    # envelope's version+nonce+tag overhead, and decrypts (only with the DEK + the chunk's AAD)
    # to a correctly-sized vector.
    vec = unpack_vector(cipher.decrypt(chunk.embedding_ciphertext, context=chunk.vector_aad()))
    assert len(vec) == dim
    assert len(chunk.embedding_ciphertext) != dim * 4  # not a raw float32 vector
    assert chunk.embedding_ciphertext != pack_vector(vec)  # genuinely ciphertext
    # The AAD is chunk-bound: decrypting with the wrong context fails.
    from cryptography.exceptions import InvalidTag

    with pytest.raises(InvalidTag):
        cipher.decrypt(chunk.embedding_ciphertext, context=b"chunk_vector:wrong:0")

    # (2) Retrieval ranks in memory: querying a chunk's exact text puts its record on top
    # (the stub embeds identical text to an identical vector → cosine distance 0).
    async with db.SessionLocal() as s:
        hits = await retrieve(s, fid, "condition: Penicillin allergy", _P)
        await s.commit()
    assert hits, "encrypted-at-rest retrieval returned nothing"
    assert hits[0].source_id == penicillin

    # (3) Tier-2 exclusion still holds on the in-memory path: wall off the record (no reindex,
    # a stale chunk lingers) — it must not surface.
    async with db.SessionLocal() as s:
        await s.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == penicillin)
            .values(exclude_from_processing=True)
        )
        await s.commit()
    async with db.SessionLocal() as s:
        hits_after = await retrieve(s, fid, "condition: Penicillin allergy", _P)
        await s.commit()
    assert all(h.source_id != penicillin for h in hits_after), "Tier-2 record leaked via retrieval"


async def test_reindex_prepares_unlocked_and_drops_a_newly_private_source(client, monkeypatch):
    from app.models.embedding import RecordChunk
    from app.rag.embeddings import StubEmbedder

    token = await _register(client, "rag-preparation@example.com")
    fid = await _unit(client, token)
    async with db.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
    record_id = await _make_condition(fid, member_id, "Synthetic allergy")
    real_embed = StubEmbedder.aembed_many
    async with db.SessionLocal() as indexing:

        async def prepare(self, pieces):
            assert not indexing.in_transaction()
            async with db.SessionLocal() as other:
                row = await other.get(MedicalRecord, record_id)
                row.exclude_from_processing = True
                await other.commit()
            return await real_embed(self, pieces)

        monkeypatch.setattr(StubEmbedder, "aembed_many", prepare)
        assert await reindex_family(indexing, fid, full=True) == 0
        await indexing.commit()
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(select(RecordChunk).where(RecordChunk.family_id == fid))
        )
