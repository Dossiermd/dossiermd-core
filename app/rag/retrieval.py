"""Semantic retrieval over a family's encrypted RAG chunks.

The query is embedded with the same model used at index time. Because chunk vectors are
**encrypted at rest** (no plaintext vector column, no ANN index — see
``app/models/embedding.py``), the family's candidate vectors are decrypted **inside the
crypto boundary** and ranked by cosine distance IN MEMORY (audited as ``rag_query``); the
winning chunks' text is decrypted in the same boundary. Tier-2 / ``exclude_from_processing``
content is filtered out at retrieval time (below) — indexing skips it, but a record flipped
to Tier-2 *after* being indexed can leave stale chunks, so retrieval re-checks the parent's
flag and never surfaces them. Returns citation-bearing snippets the assistant grounds its
answer in.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document
from app.models.embedding import DocumentChunk, RecordChunk
from app.models.record import MedicalRecord
from app.rag.embeddings import STUB_IDENTIFIER, get_embedder
from app.rag.vecmath import cosine_distance, unpack_vector
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_document_names_with_cipher
from app.services.private_egress import (
    SourceRef,
    eligible_processing_sources,
    lock_source_egress_families,
    source_predicate,
)

WORKER_NAME = "rag-retriever"


@dataclass(frozen=True)
class Fact:
    """One line of a list, such as one lab result."""

    text: str
    in_range: bool | None = None  # a lab result against its own range; None = nothing to judge


@dataclass
class RetrievedChunk:
    text: str  # what a model reads
    source: str  # human label, e.g. "Condition: Asthma"
    kind: str  # "record" | "document"
    source_id: uuid.UUID
    distance: float
    subject_member_ids: tuple[uuid.UUID, ...] = ()
    sources: tuple[SourceRef, ...] = ()
    facts: tuple[Fact, ...] = ()  # the same content line by line, for an answer without a model


@dataclass(frozen=True)
class PreparedRetrievalQuery:
    vector: tuple[float, ...]
    embedder_id: str
    include_legacy: bool


async def prepare_retrieval_query(query: str) -> PreparedRetrievalQuery | None:
    if not query.strip():
        return None
    embedder = get_embedder()
    vector = await embedder.aembed(query)
    return PreparedRetrievalQuery(
        tuple(vector), embedder.identifier, embedder.identifier == STUB_IDENTIFIER
    )


async def retrieve(
    session: AsyncSession,
    family_id: uuid.UUID,
    query: str,
    principal: Principal,
    *,
    limit: int = 6,
    member_id: uuid.UUID | None = None,
    authorize: Callable[[], Awaitable[None]] | None = None,
) -> list[RetrievedChunk]:
    if (
        session.info.get("family_crypto_locks")
        or session.info.get("family_crypto_read_locks")
        or session.info.get("crypto_target_locked")
        or session.new
        or session.dirty
        or session.deleted
    ):
        raise RuntimeError("prepare retrieval before locks or mutations")
    await session.rollback()
    prepared = await prepare_retrieval_query(query)
    if authorize is not None:
        await authorize()
    return await retrieve_prepared(
        session, family_id, prepared, principal, limit=limit, member_id=member_id
    )


async def retrieve_prepared(
    session: AsyncSession,
    family_id: uuid.UUID,
    query: PreparedRetrievalQuery | None,
    principal: Principal,
    *,
    limit: int = 6,
    member_id: uuid.UUID | None = None,
) -> list[RetrievedChunk]:
    """Top-`limit` chunks most similar to `query` across record + document chunks.

    When ``member_id`` is given, retrieval is scoped to that person's records/documents
    (the chunk's parent's ``member_id``), so a conversation about one family member only
    grounds in their data.
    """
    if query is None:
        return []
    await lock_source_egress_families(session, family_id=family_id, sources=())
    qvec = list(query.vector)
    active_embedder_id = query.embedder_id
    include_legacy = query.include_legacy

    def _embedder_filter(
        chunk_model: type[RecordChunk] | type[DocumentChunk],
    ) -> ColumnElement[bool]:
        if include_legacy:
            return or_(
                chunk_model.embedder_id == active_embedder_id,
                chunk_model.embedder_id.is_(None),
            )
        return chunk_model.embedder_id == active_embedder_id

    # Tier-2 (exclude_from_processing) must NEVER surface to the agent — even if a stale chunk
    # lingers from before a record/document was walled off (a flag flip doesn't reindex). This
    # retrieval-time filter is the essential guarantee for invariant #1 on the vector path;
    # reindex additionally purges such chunks.
    # Subqueries are scoped to the family being queried (chunk.family_id already
    # constrains the outer query, so semantics are unchanged) — otherwise the planner
    # scans the instance-wide records/documents tables on every retrieval.
    #
    # Similarity is computed IN MEMORY (not via a database ANN scan) because vectors are
    # encrypted at rest — there is no plaintext vector column to index. We fetch the family's
    # candidate chunks (already narrowed by embedder id + Tier-2 exclusion + optional member
    # scope), then decrypt + score each inside the crypto boundary below. At family scale
    # (thousands of chunks) an exhaustive cosine scan is a few ms; the win is that the vector
    # geometry never exists outside the boundary. (An encrypted-ANN index is the scale path —
    # tracked as an issue.)
    rec_q = select(RecordChunk).where(
        RecordChunk.family_id == family_id,
        _embedder_filter(RecordChunk),
        RecordChunk.record_id.in_(
            select(MedicalRecord.id)
            .where(
                MedicalRecord.family_id == family_id,
                source_predicate("medical_records", family_id=family_id),
                # A chunk older than its record is never quoted: the record was edited since.
                MedicalRecord.content_version == RecordChunk.content_version,
            )
            .correlate(RecordChunk)
        ),
    )
    doc_q = select(DocumentChunk).where(
        DocumentChunk.family_id == family_id,
        _embedder_filter(DocumentChunk),
        DocumentChunk.document_id.in_(
            select(Document.id).where(
                Document.family_id == family_id,
                source_predicate("documents", family_id=family_id),
            )
        ),
    )
    if member_id is not None:
        rec_q = rec_q.where(
            RecordChunk.record_id.in_(
                select(MedicalRecord.id).where(
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == member_id,
                )
            )
        )
        doc_q = doc_q.where(
            DocumentChunk.document_id.in_(
                select(Document.id).where(
                    Document.family_id == family_id,
                    Document.member_id == member_id,
                )
            )
        )
    record_metadata = {
        row.id: row
        for row in (
            await session.execute(
                select(MedicalRecord.id, MedicalRecord.member_id).where(
                    MedicalRecord.id.in_(rec_q.with_only_columns(RecordChunk.record_id))
                )
            )
        ).all()
    }
    document_metadata = {
        row.id: row
        for row in (
            await session.execute(
                select(Document.id, Document.member_id).where(
                    Document.id.in_(doc_q.with_only_columns(DocumentChunk.document_id))
                )
            )
        ).all()
    }
    sources = tuple(
        SourceRef(kind, parent.id, parent.member_id)
        for parents, kind in (
            (record_metadata, "medical_records"),
            (document_metadata, "documents"),
        )
        for parent in parents.values()
    )
    allowed = await eligible_processing_sources(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=frozenset(ref.member_id for ref in sources if ref.member_id is not None),
    )
    allowed_records = {ref.source_id for ref in allowed if ref.kind == "medical_records"}
    allowed_documents = {ref.source_id for ref in allowed if ref.kind == "documents"}
    rec_candidates = list(
        await session.scalars(
            rec_q.where(RecordChunk.record_id.in_(allowed_records)).execution_options(
                populate_existing=True
            )
        )
    )
    doc_candidates = list(
        await session.scalars(
            doc_q.where(DocumentChunk.document_id.in_(allowed_documents)).execution_options(
                populate_existing=True
            )
        )
    )
    if not rec_candidates and not doc_candidates:
        return []

    out: list[RetrievedChunk] = []
    async with open_family_cipher(
        session, family_id, principal, reason="assistant retrieval", for_write=False
    ) as cipher:
        # Decrypt each candidate's vector and score it against the query. (kind, chunk, dist)
        scored: list[tuple[str, RecordChunk | DocumentChunk, float]] = []
        for kind, candidates in (("record", rec_candidates), ("document", doc_candidates)):
            for chunk in candidates:
                raw = cipher.decrypt(chunk.embedding_ciphertext, context=chunk.vector_aad())
                scored.append((kind, chunk, cosine_distance(qvec, unpack_vector(raw))))
        scored.sort(key=lambda t: t[2])
        winners = scored[:limit]

        # Parent rows (for citation labels + the chunk-text AAD) — only for the winners.
        record_ids = {c.record_id for _, c, _ in winners if isinstance(c, RecordChunk)}
        document_ids = {c.document_id for _, c, _ in winners if isinstance(c, DocumentChunk)}
        records = {
            r.id: r
            for r in (
                await session.execute(
                    select(MedicalRecord)
                    .where(MedicalRecord.id.in_(record_ids))
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        }
        documents = {
            d.id: d
            for d in (
                await session.execute(
                    select(Document)
                    .where(Document.id.in_(document_ids))
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        }
        for _kind, chunk, dist in winners:
            if isinstance(chunk, RecordChunk):
                rec = records.get(chunk.record_id)
                if rec is None:
                    continue
                # Chunks were bound to the parent's AAD at index time (see rag/indexer.py).
                text = cipher.decrypt_str(
                    chunk.chunk_ciphertext, context=rec.aad_context("chunk_ciphertext")
                )
                title = cipher.decrypt_str(
                    rec.title_ciphertext, context=rec.aad_context("title_ciphertext")
                )
                label = f"{rec.record_type.value.replace('_', ' ').capitalize()}: {title}"
                if rec.occurred_on:
                    label += f" ({rec.occurred_on})"
                out.append(
                    RetrievedChunk(
                        text,
                        label,
                        "record",
                        rec.id,
                        dist,
                        (rec.member_id,),
                        (SourceRef("medical_records", rec.id, rec.member_id),),
                    )
                )
            else:
                doc = documents.get(chunk.document_id)
                if doc is None:
                    continue
                text = cipher.decrypt_str(
                    chunk.chunk_ciphertext, context=doc.aad_context("chunk_ciphertext")
                )
                # A self-keyed family's columns hold only a redacted placeholder.
                hydrate_document_names_with_cipher(cipher, doc)
                label = f"Document: {doc.display_name or doc.filename}"
                if doc.document_date:
                    label += f" ({doc.document_date})"
                out.append(
                    RetrievedChunk(
                        text,
                        label,
                        "document",
                        doc.id,
                        dist,
                        (doc.member_id,),
                        (SourceRef("documents", doc.id, doc.member_id),),
                    )
                )

    out.sort(key=lambda c: c.distance)
    out = out[:limit]

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.rag_query,
        family_id=family_id,
        reason=f"assistant retrieval: {len(out)} chunks",
    )
    return out
