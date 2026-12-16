"""RAG vector store rows.

A chunk stores its embedding **encrypted at rest**, right beside the encrypted source
text. Both ``chunk_ciphertext`` (the text) and ``embedding_ciphertext`` (the vector) are
AES-256-GCM under the family DEK, so a DB dump yields neither the text nor a vector that
could be inverted / dictionary-matched back to it. There is intentionally NO plaintext
vector column and NO ANN index — retrieval decrypts vectors inside the crypto boundary and
ranks them in memory (see ``app/rag/vecmath.py`` / ``app/rag/retrieval.py``). Tier-2 /
excluded records never produce rows in these tables.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


def vector_context(parent_id: uuid.UUID, chunk_index: int) -> bytes:
    """AAD binding a chunk's encrypted embedding to its exact chunk slot — distinct from the
    chunk-text AAD (the parent's ``record:``/``document:`` context) so a vector can't be
    swapped for the text blob, and including ``chunk_index`` so vectors can't be reordered
    within a parent. Used identically by the indexer (write) and retrieval (read)."""
    return f"chunk_vector:{parent_id}:{chunk_index}".encode()


class RecordChunk(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "record_chunks"

    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("medical_records.id", ondelete="CASCADE"), index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    # Snapshot of the source record's content_version this embedding was built
    # from; lets the indexer detect and replace stale chunks.
    content_version: Mapped[int] = mapped_column(Integer, default=1)
    # Tier-0: stable identifier of the model+dimension that produced this vector
    # (e.g. "stub-v1", "remote:<model>@<dim>"). Vectors from different embedders live
    # in incomparable spaces; the indexer treats a mismatch as stale (re-embeds) and
    # retrieval filters to the active embedder's id. NULL = legacy (pre-versioning) rows.
    embedder_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None)

    # Tier-1: the embedding vector, packed (float32) + AES-256-GCM-encrypted under the
    # family DEK, AAD-bound via vector_context(record_id, chunk_index).
    embedding_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    chunk_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def vector_aad(self) -> bytes:
        return vector_context(self.record_id, self.chunk_index)


class DocumentChunk(UUIDPrimaryKey, Timestamps, Base):
    """RAG chunks built from a document's extracted text (incl. OCR'd scans). Same shape
    and guarantees as ``RecordChunk``: both the text and the embedding are family-DEK-
    encrypted, and Tier-2 / excluded documents never produce rows here."""

    __tablename__ = "document_chunks"

    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    # Snapshot of the source document's content_version, to detect/replace stale chunks.
    content_version: Mapped[int] = mapped_column(Integer, default=1)
    # Tier-0: stable identifier of the model+dimension that produced this vector — see
    # RecordChunk.embedder_id. NULL = legacy (pre-versioning) rows.
    embedder_id: Mapped[str | None] = mapped_column(String, nullable=True, default=None)

    embedding_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    chunk_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def vector_aad(self) -> bytes:
        return vector_context(self.document_id, self.chunk_index)
