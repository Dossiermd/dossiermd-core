"""RAG indexing: turn medical records into encrypted, searchable chunks.

This is the canonical example of audited agentic processing. The indexer runs as
a *worker* principal, opens the crypto boundary for a family (which is audited),
decrypts Tier-1 content, embeds it locally, and stores the embedding next to the
re-encrypted chunk. Tier-2 / ``exclude_from_processing`` records are skipped and
never enter the vector store.

Reindexing is **incremental**: an item whose existing chunks were built from the
same ``content_version`` *and* after the item's last update is skipped outright —
no delete, no decrypt, no re-embed — so a run does work proportional to what
changed, not to the family's whole history. ``full=True`` forces the old
rebuild-everything behaviour.

A family's keys reach the server only with a request or a job's ticket, so the assistant also
calls :func:`refresh_records` inside each question: a record added or edited since the last
index is indexed before the question is answered.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import uuid
from collections import deque
from collections.abc import Sequence
from itertools import batched
from typing import Any, cast

from cryptography.exceptions import InvalidTag
from sqlalchemy import CursorResult, case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.document import Document
from app.models.embedding import DocumentChunk, RecordChunk, vector_context
from app.models.record import MedicalRecord
from app.rag.embeddings import EmbeddingUnavailable, get_embedder
from app.rag.vecmath import pack_vector
from app.security.boundary import open_family_cipher
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services.private_egress import (
    SourceRef,
    eligible_processing_sources,
    lock_source_egress_families,
    source_predicate,
)

logger = logging.getLogger(__name__)

WORKER_NAME = "rag-indexer"

#: What one question indexes itself (:func:`refresh_records`): this many records within this many
#: seconds. The Android app gives up on a question that has not started to answer in 10 s, web in
#: 30 s. Each step is saved on its own and the newest record is the first, so a slow embedding
#: service still gets that one in.
REFRESH_LIMIT = 64
REFRESH_STEP = 8
REFRESH_SECONDS = 4.0
#: The records of a refused step are tried one by one. When this many are refused too and nothing
#: was embedded for the question, the service counts as down.
REFRESH_REFUSED = 4


def _chunk(text: str, size: int = 800) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def _utc(dt: datetime.datetime | None) -> datetime.datetime | None:
    """Normalise for comparison: SQLite drops tzinfo (values are UTC), Postgres keeps it."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.UTC)
    return dt


# Per-parent summary of the chunks already in the store: (min_version, max_version,
# earliest chunk build time, all-built-by-active-embedder). One row per record/document.
_ChunkState = dict[uuid.UUID, tuple[int, int, datetime.datetime | None, bool]]


async def _chunk_state(
    session: AsyncSession,
    chunk_model: type[RecordChunk] | type[DocumentChunk],
    parent_col: InstrumentedAttribute[uuid.UUID],
    family_id: uuid.UUID,
    active_embedder_id: str,
) -> _ChunkState:
    # matched = count of this parent's chunks stamped with the ACTIVE embedder id; if it's
    # < the total, some chunk came from a different (or legacy-NULL) embedder → stale.
    matched = func.sum(case((chunk_model.embedder_id == active_embedder_id, 1), else_=0))
    rows = (
        await session.execute(
            select(
                parent_col,
                func.min(chunk_model.content_version),
                func.max(chunk_model.content_version),
                func.min(chunk_model.created_at),
                func.count(),
                matched,
            )
            .where(chunk_model.family_id == family_id)
            .group_by(parent_col)
        )
    ).all()
    return {
        pid: (int(vmin), int(vmax), built, int(total) == int(match or 0))
        for pid, vmin, vmax, built, total, match in rows
    }


def _is_current(
    state: tuple[int, int, datetime.datetime | None, bool] | None,
    content_version: int,
    updated_at: datetime.datetime | None,
) -> bool:
    """True if the existing chunks can be kept as-is: all built from the item's current
    ``content_version``, by the ACTIVE embedder, AND built no earlier than its last update
    (edits don't reliably bump ``content_version``, so the timestamp check is what catches
    them). An embedder mismatch means the vectors live in an incomparable space and MUST be
    rebuilt — this is how switching models re-embeds automatically on the next reindex."""
    if state is None:
        return False
    vmin, vmax, built, embedder_current = state
    if not embedder_current:
        return False
    if vmin != content_version or vmax != content_version:
        return False
    up, bt = _utc(updated_at), _utc(built)
    if up is not None and bt is not None and up > bt:
        return False
    return True


async def _purge_excluded_chunks(session: AsyncSession, family_id: uuid.UUID) -> int:
    """Drop a family's chunks whose record or document may not be processed (any more).

    They can linger from before the item was made private (a flag flip doesn't reindex), and
    Tier-2 must never remain in the index. Retrieval also filters these out, and chunks of a
    deleted item go with it (FK ON DELETE CASCADE). Needs no key."""
    dropped = 0
    for chunk, parent_id, parent in (
        (RecordChunk, RecordChunk.record_id, MedicalRecord),
        (DocumentChunk, DocumentChunk.document_id, Document),
    ):
        result = await session.execute(
            delete(chunk).where(
                chunk.family_id == family_id,
                parent_id.not_in(
                    select(parent.id).where(
                        parent.family_id == family_id,
                        source_predicate(parent.__tablename__, family_id=family_id),
                    )
                ),
            )
        )
        dropped += int(cast(CursorResult[Any], result).rowcount or 0)
    return dropped


async def families_with_chunks(session: AsyncSession) -> list[uuid.UUID]:
    families: set[uuid.UUID] = set()
    for chunk in (RecordChunk, DocumentChunk):
        families.update(await session.scalars(select(chunk.family_id).distinct()))
    return sorted(families)


async def purge_excluded_chunks(session: AsyncSession, family_id: uuid.UUID) -> int:
    """The nightly backstop of the purge above, for one family. The caller commits."""
    await lock_source_egress_families(session, family_id=family_id, sources=())
    return await _purge_excluded_chunks(session, family_id)


def _record_text(cipher: FamilyCipher, record: MedicalRecord) -> str:
    title = cipher.decrypt_str(
        record.title_ciphertext, context=record.aad_context("title_ciphertext")
    )
    body = (
        cipher.decrypt_str(record.body_ciphertext, context=record.aad_context("body_ciphertext"))
        if record.body_ciphertext
        else ""
    )
    details = ""
    if record.details_ciphertext:
        try:
            parsed = json.loads(
                cipher.decrypt_str(
                    record.details_ciphertext, context=record.aad_context("details_ciphertext")
                )
            )
            details = "; ".join(
                f"{k.replace('_', ' ')}: {v}" for k, v in parsed.items() if v not in (None, "")
            )
        except (ValueError, TypeError):
            pass
    type_label = record.record_type.value.replace("_", " ")
    return "\n".join(
        p for p in (f"{type_label}: {title}".strip(), body.strip(), details.strip()) if p
    )


def _readable_record_text(cipher: FamilyCipher, record: MedicalRecord) -> str | None:
    """The text to index, or None for a record these keys can't open: it is left out, and the
    family's other records are still indexed."""
    try:
        return _record_text(cipher, record)
    except (*PRIVATE_UNREADABLE, InvalidTag) as exc:
        logger.warning("record not indexed record=%s error=%s", record.id, type(exc).__name__)
        return None


async def refresh_records(session: AsyncSession, family_id: uuid.UUID) -> bool:
    """Index the newest records added or edited since the family was last indexed. True when
    there was more than one question can index, for the caller to queue as a job.

    Runs inside the assistant's request, which carries the family's keys, so it is bounded: a
    whole family (after an import or a key change) would outlast the request. Every content
    edit bumps ``content_version``. Commits; the caller holds no lock and has nothing pending.
    A record the embedding service refuses is left out, as retrieval does when that service is
    down, and the next question tries it again."""
    current = select(RecordChunk.id).where(
        RecordChunk.record_id == MedicalRecord.id,
        RecordChunk.content_version == MedicalRecord.content_version,
        RecordChunk.embedder_id == get_embedder().identifier,
    )
    stale = list(
        await session.scalars(
            select(MedicalRecord.id)
            .where(source_predicate("medical_records", family_id=family_id), ~current.exists())
            .order_by(MedicalRecord.updated_at.desc())
            .limit(REFRESH_LIMIT + 1)
        )
    )
    await session.commit()
    embed_by = asyncio.get_running_loop().time() + REFRESH_SECONDS
    steps = deque([stale[:1], *batched(stale[1:REFRESH_LIMIT], REFRESH_STEP)] if stale else [])
    embedded, refused = False, 0
    while steps and (embedded or refused < REFRESH_REFUSED):
        step = steps.popleft()
        if asyncio.get_running_loop().time() >= embed_by:
            return True
        try:
            await reindex_family(session, family_id, record_ids=step, embed_by=embed_by)
            await session.commit()
            embedded = True
        except TimeoutError:
            await session.rollback()
            return True
        except EmbeddingUnavailable:
            logger.warning("records not refreshed for a question: embedding failed")
            await session.rollback()
            if len(step) == 1:
                refused += 1
            else:  # perhaps one text only: each record on its own, after the other steps
                steps.extend([record_id] for record_id in step)
    return len(stale) > REFRESH_LIMIT


async def reindex_family(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    full: bool = False,
    record_ids: Sequence[uuid.UUID] | None = None,
    embed_by: float | None = None,
) -> int:
    """(Re)build chunks for all processable records in a family. Returns count of
    chunks written. Incremental unless ``full=True`` (unchanged items are skipped).
    ``record_ids`` narrows the run to those records and leaves documents alone. Embedding past
    ``embed_by`` (event loop time) raises ``TimeoutError``."""
    principal = Principal.worker(WORKER_NAME)
    embedder = get_embedder()
    trigger = "scheduled" if record_ids is None else "assistant question:"

    await lock_source_egress_families(session, family_id=family_id, sources=())
    sources: list[SourceRef] = []
    for model in (MedicalRecord, Document) if record_ids is None else (MedicalRecord,):
        roots = select(model.id, model.member_id).where(
            source_predicate(model.__tablename__, family_id=family_id)
        )
        if record_ids is not None:
            roots = roots.where(model.id.in_(record_ids))
        rows = (await session.execute(roots)).all()
        sources.extend(
            await eligible_processing_sources(
                session,
                family_id=family_id,
                sources=tuple(SourceRef(model.__tablename__, sid, mid) for sid, mid in rows),
                member_ids=frozenset(mid for _, mid in rows),
            )
        )
    allowed_records = [ref.source_id for ref in sources if ref.kind == "medical_records"]
    allowed_documents = [ref.source_id for ref in sources if ref.kind == "documents"]
    records = list(
        (
            await session.execute(
                select(MedicalRecord)
                .where(
                    MedicalRecord.id.in_(allowed_records),
                    MedicalRecord.family_id == family_id,
                    source_predicate("medical_records", family_id=family_id),
                )
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    # Documents whose extracted text the parser stored (incl. OCR'd scans). Tier-2 /
    # excluded docs never have stored text, so they never enter the vector store.
    # Metadata-only first pass — the (deferred) text is loaded later, per changed doc.
    doc_meta = (
        await session.execute(
            select(Document.id, Document.content_version, Document.updated_at).where(
                Document.id.in_(allowed_documents),
                Document.family_id == family_id,
                source_predicate("documents", family_id=family_id),
                Document.text_ciphertext.is_not(None),
            )
        )
    ).all()

    # Compare each item against its existing chunks; unchanged items are skipped whole.
    active_embedder_id = embedder.identifier
    rec_state = await _chunk_state(
        session, RecordChunk, RecordChunk.record_id, family_id, active_embedder_id
    )
    doc_state = await _chunk_state(
        session, DocumentChunk, DocumentChunk.document_id, family_id, active_embedder_id
    )
    changed_records = [
        r
        for r in records
        if full or not _is_current(rec_state.get(r.id), r.content_version, r.updated_at)
    ]
    changed_doc_ids = [
        doc_id
        for doc_id, version, updated_at in doc_meta
        if full or not _is_current(doc_state.get(doc_id), version, updated_at)
    ]
    # Load the (deferred) extracted text only for the documents actually re-embedding.
    doc_rows = (
        (
            await session.execute(
                select(Document.id, Document.content_version, Document.text_ciphertext).where(
                    Document.id.in_(changed_doc_ids),
                    source_predicate("documents", family_id=family_id),
                )
            )
        ).all()
        if changed_doc_ids
        else []
    )

    # Capture only bounded plaintext/revisions; embedding never sees an ORM lease.
    prepared_sources = []
    record_count, changed_count, doc_count = len(records), len(changed_records), len(doc_rows)
    if changed_records or doc_rows:
        async with open_family_cipher(
            session, family_id, principal, reason=f"{trigger} RAG source snapshot", for_write=False
        ) as cipher:
            for record in changed_records:
                record_text = _readable_record_text(cipher, record)
                if record_text is not None:
                    prepared_sources.append(
                        ("record", record.id, record.content_version, record_text)
                    )
            for doc_id, version, text_ct in doc_rows:
                if text_ct is not None:
                    prepared_sources.append(
                        (
                            "document",
                            doc_id,
                            version,
                            cipher.decrypt_str(
                                text_ct, context=field_aad("document", doc_id, "text_ciphertext")
                            ),
                        )
                    )
    await session.commit()
    source_refs = {
        ("record" if ref.kind == "medical_records" else "document", ref.source_id): ref
        for ref in sources
    }
    prepared = []
    for batch in batched(prepared_sources, 100):
        refs = tuple(source_refs[kind, sid] for kind, sid, _, _ in batch)
        await lock_source_egress_families(session, family_id=family_id, sources=refs)
        allowed = await eligible_processing_sources(
            session,
            family_id=family_id,
            sources=refs,
            member_ids=frozenset(ref.member_id for ref in refs if ref.member_id is not None),
        )
        await session.commit()  # No connection, source lock or cipher spans the provider await.
        admitted = [item for item in batch if source_refs[item[0], item[1]] in allowed]
        if not admitted:
            continue
        pieces_by_source = [_chunk(item[3]) for item in admitted]
        pieces_flat = [piece for pieces in pieces_by_source for piece in pieces]
        async with asyncio.timeout_at(embed_by):
            vectors = await embedder.aembed_many(pieces_flat)
        if len(vectors) != len(pieces_flat):
            raise EmbeddingUnavailable("embedding batch size mismatch")
        offset = 0
        for (kind, source_id, version, text), pieces in zip(
            admitted, pieces_by_source, strict=True
        ):
            prepared.append(
                (kind, source_id, version, text, pieces, vectors[offset : offset + len(pieces)])
            )
            offset += len(pieces)

    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _purge_excluded_chunks(session, family_id)

    chunks_written = 0
    refs = tuple(source_refs[kind, sid] for kind, sid, *_ in prepared)
    allowed = await eligible_processing_sources(
        session,
        family_id=family_id,
        sources=refs,
        member_ids=frozenset(ref.member_id for ref in refs if ref.member_id is not None),
    )
    current_prepared = [item for item in prepared if source_refs[item[0], item[1]] in allowed]
    current_sources: dict[tuple[str, uuid.UUID], MedicalRecord | Document] = {}
    for model, kind in ((MedicalRecord, "record"), (Document, "document")):
        ids = [item[1] for item in current_prepared if item[0] == kind]
        if ids:
            for row in await session.scalars(
                select(model)
                .where(
                    model.id.in_(ids), source_predicate(model.__tablename__, family_id=family_id)
                )
                .execution_options(populate_existing=True)
            ):
                current_source = cast(MedicalRecord | Document, row)
                current_sources[kind, current_source.id] = current_source
    document_texts = (
        dict(
            (
                await session.execute(
                    select(Document.id, Document.text_ciphertext).where(
                        Document.id.in_(
                            [item[1] for item in current_prepared if item[0] == "document"]
                        ),
                        source_predicate("documents", family_id=family_id),
                    )
                )
            ).all()
        )
        if any(item[0] == "document" for item in current_prepared)
        else {}
    )
    if current_prepared and get_embedder().identifier == active_embedder_id:
        async with open_family_cipher(
            session, family_id, principal, reason=f"{trigger} RAG reindex"
        ) as cipher:
            for kind, source_id, version, text, pieces, vectors in current_prepared:
                source = current_sources.get((kind, source_id))
                if (
                    source is None
                    or source.exclude_from_processing
                    or source.content_version != version
                ):
                    continue
                if isinstance(source, MedicalRecord):
                    current_text = _readable_record_text(cipher, source)
                else:
                    text_ct = document_texts.get(source_id)
                    if text_ct is None:
                        continue
                    current_text = cipher.decrypt_str(
                        text_ct, context=source.aad_context("text_ciphertext")
                    )
                if current_text != text:
                    continue
                chunk_model = RecordChunk if kind == "record" else DocumentChunk
                parent_col = (
                    RecordChunk.record_id if kind == "record" else DocumentChunk.document_id
                )
                await session.execute(delete(chunk_model).where(parent_col == source_id))
                for idx, (piece, vector) in enumerate(zip(pieces, vectors, strict=True)):
                    identity = {"record_id" if kind == "record" else "document_id": source_id}
                    session.add(
                        chunk_model(
                            **identity,
                            family_id=family_id,
                            chunk_index=idx,
                            content_version=version,
                            embedder_id=active_embedder_id,
                            embedding_ciphertext=cipher.encrypt(
                                pack_vector(vector), context=vector_context(source_id, idx)
                            ),
                            chunk_ciphertext=cipher.encrypt_str(
                                piece, context=source.aad_context("chunk_ciphertext")
                            ),
                        )
                    )
                    chunks_written += 1

    await record_audit(
        session,
        actor_type=ActorType.worker,
        actor_id=WORKER_NAME,
        action=AuditAction.rag_index,
        family_id=family_id,
        reason=(
            f"reindexed {changed_count}/{record_count} records + "
            f"{doc_count}/{len(doc_meta)} documents / {chunks_written} chunks"
        ),
    )
    return chunks_written
