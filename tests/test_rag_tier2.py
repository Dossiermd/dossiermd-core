"""Regression guard for the Tier-2 RAG leak.

A record/document flipped to ``exclude_from_processing`` after being indexed must NEVER surface
through the vector store into the AI assistant (CLAUDE.md invariant #1). The fix filters Tier-2
parents at retrieval time and purges lingering chunks on reindex / on the flag flip.

The pgvector ``record_chunks``/``document_chunks`` tables are skipped on the SQLite test DB
(see conftest — SQLite has no vector type), so the retrieval path can't be exercised end-to-end
here. These source-level assertions guard the exact fix from silent regression; the behavioural
proof lives in the crypto/boundary review + a pgvector integration environment.
"""

from __future__ import annotations

from pathlib import Path

_APP = Path(__file__).resolve().parent.parent / "app"


def test_retrieval_filters_tier2_for_records_and_documents():
    src = (_APP / "rag" / "retrieval.py").read_text()
    # Both the record-chunk and document-chunk queries must exclude Tier-2 parents.
    assert all(
        f'source_predicate("{kind}", family_id=family_id)' in src
        for kind in ("medical_records", "documents")
    ), "retrieve() must delegate current privacy/parent closure for BOTH chunk types"


def test_reindex_purges_lingering_tier2_chunks():
    src = (_APP / "rag" / "indexer.py").read_text()
    assert (
        "(RecordChunk, RecordChunk.record_id, MedicalRecord)" in src
        and "(DocumentChunk, DocumentChunk.document_id, Document)" in src
        and "source_predicate(parent.__tablename__, family_id=family_id)" in src
        and all(
            f'source_predicate("{kind}", family_id=family_id)' in src
            for kind in ("medical_records", "documents")
        )
    ), "reindex_family must delete chunks whose parent is now Tier-2"


async def test_update_record_evicts_chunks_when_walled_off(client):
    """Behavioural: flipping a record to Tier-2 through the real writer path (the API PATCH,
    which delegates to ``app.services.records.update_record``) deletes its RAG chunks and
    leaves another record's chunks alone. ``record_chunks`` stores an encrypted blob, so the
    SQLite test DB carries it."""
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.embedding import RecordChunk
    from tests.test_records_tree import _auth, _ctx

    token, family, member = await _ctx(client, "rag-tier2-evict@example.com")
    ids = []
    for title in ("Asthma", "Eczema"):
        created = await client.post(
            f"/families/{family}/records",
            json={"member_id": member, "record_type": "condition", "title": title},
            headers=_auth(token),
        )
        assert created.status_code == 201, created.text
        ids.append(uuid.UUID(created.json()["id"]))
    walled, kept = ids
    async with db.SessionLocal() as session, session.begin():
        for rid in ids:
            session.add(
                RecordChunk(
                    family_id=uuid.UUID(family),
                    record_id=rid,
                    content_version=1,
                    embedding_ciphertext=b"old",
                    chunk_ciphertext=b"old",
                )
            )

    patched = await client.patch(
        f"/families/{family}/records/{walled}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["exclude_from_processing"] is True

    async with db.SessionLocal() as session:
        remaining = set(await session.scalars(select(RecordChunk.record_id)))
    assert walled not in remaining, (
        "update_record must evict RAG chunks when a record is flipped to Tier-2"
    )
    assert kept in remaining, "eviction must be scoped to the walled-off record"


async def test_the_nightly_purge_drops_private_chunks_of_every_family_without_a_key(
    client, monkeypatch
):
    """The backstop for an item that was made private while its chunks stayed behind."""
    import uuid

    from sqlalchemy import select, update

    from app import db
    from app.models.embedding import RecordChunk
    from app.models.record import MedicalRecord
    from app.rag import indexer
    from app.worker import main as worker
    from tests.test_records_tree import _auth, _ctx

    private, kept = set(), set()
    for name in ("one", "two"):
        token, family, member = await _ctx(client, f"rag-purge-{name}@example.com")
        for title, ids in (("Asthma", private), ("Eczema", kept)):
            created = await client.post(
                f"/families/{family}/records",
                json={"member_id": member, "record_type": "condition", "title": title},
                headers=_auth(token),
            )
            assert created.status_code == 201, created.text
            ids.add(uuid.UUID(created.json()["id"]))
            async with db.SessionLocal() as session:
                session.add(
                    RecordChunk(
                        family_id=uuid.UUID(family),
                        record_id=uuid.UUID(created.json()["id"]),
                        content_version=1,
                        embedding_ciphertext=b"old",
                        chunk_ciphertext=b"old",
                    )
                )
                await session.commit()
    async with db.SessionLocal() as session:
        # Not through the writer path, which drops the chunks itself.
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id.in_(private))
            .values(exclude_from_processing=True)
        )
        await session.commit()

    def no_key(*args, **kwargs):
        raise AssertionError("the purge opened a family's key")

    monkeypatch.setattr(indexer, "open_family_cipher", no_key)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.purge_search_index({}) == 2
    async with db.SessionLocal() as session:
        assert set(await session.scalars(select(RecordChunk.record_id))) == kept


async def test_the_nightly_purge_goes_on_after_a_family_it_cannot_lock(client, monkeypatch, caplog):
    import uuid

    from app.security.locks import FamilyBusy
    from app.worker import main as worker

    families = [uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)]
    purged = []

    async def listed(session):
        return families

    async def purge(session, family_id):
        if family_id == families[0]:
            raise FamilyBusy()
        purged.append(family_id)
        return 1

    monkeypatch.setattr(worker, "families_with_chunks", listed)
    monkeypatch.setattr(worker, "purge_excluded_chunks", purge)
    assert await worker.purge_search_index({}) == 2
    assert purged == families[1:]
    assert str(families[0]) in caplog.text
