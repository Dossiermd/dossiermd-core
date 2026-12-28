"""Processing batches keep eligible roots without per-row policy round trips."""

import uuid

import pytest
from sqlalchemy import update

from app import db
from app.models.document import RecordDocumentLink
from app.models.record import MedicalRecord
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services import private_egress
from app.services.private_egress import SourceRef
from tests.private_egress_helpers import source_row
from tests.test_private_search_batching import observed_queries, seeded_records

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


async def test_processing_batch_splits_private_missing_and_rebound_roots(client):
    _, fid, mid, ids = await seeded_records(client)
    async with db.SessionLocal() as session:
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == ids[0])
            .values(exclude_from_processing=True)
        )
        public_doc = await source_row(session, "documents", fid, mid)
        private_doc = await source_row(session, "documents", fid, mid)
        session.add(RecordDocumentLink(family_id=fid, document_id=private_doc, record_id=ids[0]))
        await session.commit()
        roots = tuple(SourceRef("medical_records", sid, mid) for sid in ids)
        public = SourceRef("documents", public_doc, mid)
        denied = SourceRef("documents", private_doc, mid)
        missing = SourceRef("medical_records", uuid.uuid4(), mid)
        rebound = SourceRef("medical_records", ids[1], uuid.uuid4())
        with observed_queries() as queries:
            allowed = await private_egress.eligible_processing_sources(
                session,
                family_id=fid,
                sources=(*roots, public, denied, missing, rebound),
                member_ids=frozenset({mid}),
            )
        assert allowed == frozenset((*roots[1:], public))
        assert len(queries) <= 16


async def test_structured_snapshot_queries_do_not_grow_per_record(client, record_property):
    _, fid, mid, ids = await seeded_records(client, count=20)
    from app.models.family import FamilyMember
    from app.rag.structured import gather_structured_context

    async with db.SessionLocal() as session:
        user_id = (await session.get(FamilyMember, mid)).user_id
        with observed_queries() as queries:
            chunks = await gather_structured_context(
                session, fid, Principal.worker("test"), user_id=user_id, member_id=mid
            )
        assert any("Needle" in chunk.text for chunk in chunks)
        record_property("select_queries", len(queries))
        assert len(queries) <= 100


async def test_reindex_queries_are_batched_and_provider_has_no_locks(
    client, monkeypatch, record_property
):
    _, fid, _, ids = await seeded_records(client)
    from app.rag import indexer
    from app.rag.embeddings import get_embedder

    embedder = get_embedder()
    original = embedder.aembed_many
    calls = []
    async with db.SessionLocal() as session:

        async def embed(texts):
            assert not session.in_transaction()
            assert not session.info.get("family_crypto_locks")
            calls.append(len(texts))
            return await original(texts)

        monkeypatch.setattr(embedder, "aembed_many", embed)
        monkeypatch.setattr(indexer, "get_embedder", lambda: embedder)
        with observed_queries() as queries:
            written = await indexer.reindex_family(session, fid, full=True)
        assert written == len(ids)
        assert calls
        record_property("select_queries", len(queries))
        # Three of them ask whether the keys are changing: PostgreSQL asks with the lock itself.
        # One reads the family's key row, to check the keys the request holds.
        assert len(queries) <= 54


async def test_retrieval_eligibility_is_batched(client, record_property):
    _, fid, _, ids = await seeded_records(client)
    from app.rag.indexer import reindex_family
    from app.rag.retrieval import prepare_retrieval_query, retrieve_prepared

    async with db.SessionLocal() as session:
        assert await reindex_family(session, fid, full=True) == len(ids)
        await session.commit()
        query = await prepare_retrieval_query("Needle")
        with observed_queries() as queries:
            chunks = await retrieve_prepared(session, fid, query, Principal.worker("test"))
        assert len(chunks) == 6
        record_property("select_queries", len(queries))
        assert len(queries) <= 25


async def test_supplement_processing_list_batches_eligibility(client, record_property):
    import datetime
    import json

    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.services.supplement import list_supplements

    _, fid, mid, _ = await seeded_records(client, count=0)
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="synthetic regimen fixture"
        ) as cipher:
            for n in range(24):
                sid = uuid.uuid4()
                session.add(
                    Supplement(
                        id=sid,
                        family_id=fid,
                        member_id=mid,
                        frequency="daily",
                        exclude_from_processing=n == 0,
                        payload_ciphertext=cipher.encrypt_str(
                            json.dumps({"name": f"Regimen {n}"}),
                            context=field_aad("supplement", sid, "payload_ciphertext"),
                        ),
                    )
                )
        await session.commit()
        with observed_queries() as queries:
            items = await list_supplements(
                session,
                fid,
                mid,
                True,
                Principal.worker("test"),
                datetime.date(2026, 10, 1),
                exclude_private=True,
                now=datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC),
            )
        assert len(items) == 23
        assert all(item.name != "Regimen 0" for item in items)
        record_property("select_queries", len(queries))
        assert len(queries) <= 20


async def test_reindex_keeps_other_public_results_after_one_source_turns_private(
    client, monkeypatch
):
    _, fid, _, ids = await seeded_records(client, count=3)
    from sqlalchemy import select

    from app.models.embedding import RecordChunk
    from app.rag import indexer
    from app.rag.embeddings import get_embedder

    embedder = get_embedder()
    original = embedder.aembed_many

    async def embed(texts):
        async with db.SessionLocal() as other:
            await other.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ids[0])
                .values(exclude_from_processing=True)
            )
            await other.commit()
        return await original(texts)

    monkeypatch.setattr(embedder, "aembed_many", embed)
    monkeypatch.setattr(indexer, "get_embedder", lambda: embedder)
    async with db.SessionLocal() as session:
        assert await indexer.reindex_family(session, fid, full=True) == 2
        assert set(await session.scalars(select(RecordChunk.record_id))) == set(ids[1:])
