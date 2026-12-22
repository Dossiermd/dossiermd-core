"""Stored documents (PDF letters, sleep-study reports, scans, …).

The raw file is kept **encrypted at rest** under the family DEK, exactly like
record content — only Tier-0 metadata (filename, type, date, size, MIME) is
plaintext so documents can be listed, filtered, and sorted without unwrapping the
key. ``RecordDocumentLink`` ties documents to medical records (e.g. a condition →
its supporting reports), forming a traceable web.

``parse_status`` anticipates the async pipeline: a background job will later
decrypt a document, extract structured metrics, and store them — without
changing this storage shape. Tier-2 (`exclude_from_processing`) documents are
never parsed.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class DocumentType(str, enum.Enum):
    letter = "letter"
    lab_report = "lab_report"
    imaging = "imaging"
    sleep_study = "sleep_study"
    discharge_summary = "discharge_summary"
    prescription = "prescription"
    vaccination_record = "vaccination_record"
    insurance = "insurance"
    other = "other"
    email = "email"  # a forwarded email filed from the Inbox (app/services/inbound_mail)


class ParseStatus(str, enum.Enum):
    pending = "pending"  # queued for the (future) structured-metric parser
    processing = "processing"
    parsed = "parsed"
    failed = "failed"
    skipped = "skipped"  # excluded from processing, or parser not yet available


class ScanStatus(str, enum.Enum):
    """Malware-scan state of a stored file. Servable: clean, not_scanned."""

    pending = "pending"
    clean = "clean"
    not_scanned = "not_scanned"  # no scanner, pre-dates scanning, or a fail-open limit hit
    blocked = "blocked"  # bytes deleted; the row is a tombstone


class DocumentCollection(UUIDPrimaryKey, Timestamps, Base):
    """A named group of documents uploaded together — e.g. a folder or zip of
    DICOM slices from one scan (a "study"). Purely organisational: deleting a
    collection ungroups its documents (the FK is ``SET NULL``), it does not
    delete the files. Tier-0 metadata only (name/type/date), like ``Document``,
    so collections list/filter without unwrapping the key.
    """

    __tablename__ = "document_collections"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(400))
    # Stored as varchar (native_enum=False) so the column matches the migration
    # and new DocumentType values never need an enum-type migration.
    document_type: Mapped[DocumentType] = mapped_column(
        Enum(DocumentType, native_enum=False, length=40),
        default=DocumentType.imaging,
        index=True,
    )
    # The date the study/collection is about (e.g. the scan date).
    collection_date: Mapped[datetime.date | None] = mapped_column(Date, default=None, index=True)
    # Imported without one of its private files, so what is left looks fully open: it is treated as
    # private, and no public link, sealed copy or doctor report carries its name.
    files_left_out: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class Document(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "extraction_review_method IS NULL OR "
            "extraction_review_method IN ('explicit', 'legacy_unknown')",
            name="ck_documents_review_method",
        ),
        # Quota meters logical bytes; a size can never be credit.
        CheckConstraint("size_bytes >= 0", name="ck_documents_size_nonnegative"),
        # The malware-scan sweep reads only pending rows.
        Index(
            "ix_documents_scan_pending",
            "updated_at",
            sqlite_where=text("scan_status = 'pending'"),
            postgresql_where=text("scan_status = 'pending'"),
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # Optional group this file belongs to (e.g. one scan study). SET NULL on
    # collection delete so removing the group never destroys the files.
    collection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document_collections.id", ondelete="SET NULL"), default=None, index=True
    )

    # --- Tier 0: operational metadata (plaintext, indexable) ----------------
    filename: Mapped[str] = mapped_column(String(400))
    # A friendly label; the original filename still determines format and slice ordering.
    display_name: Mapped[str | None] = mapped_column(String(400), default=None)
    # TNO v3 encrypted JSON {"filename": ..., "display_name": ...} (SQL filename is "redacted.bin").
    filename_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    content_type: Mapped[str] = mapped_column(String(160))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    document_type: Mapped[DocumentType] = mapped_column(Enum(DocumentType), index=True)
    # The date the document is *about* (e.g. report date), for year/period sorting.
    document_date: Mapped[datetime.date | None] = mapped_column(Date, default=None, index=True)
    # User-applied folder tags ("insurance", "MRI", …) — Tier-0 metadata like the filename,
    # so the Documents folder view groups without a key.
    tags: Mapped[list] = mapped_column(JSON, default=list)

    # --- Tier 1/2: the raw file, AES-256-GCM encrypted under the family DEK ---
    # `deferred` so list/metadata queries never drag megabytes of ciphertext off the DB;
    # the few byte-reading paths (download, parse, share-link serve, zip) fetch the column
    # explicitly (async sessions raise MissingGreenlet on implicit deferred loads).
    # When the pluggable blob store (app/services/blobstore.py) is on the `fs` backend the
    # ciphertext lives in a file (see `storage_ref`) and this column stays empty (b"") — a
    # legacy `db` row keeps its bytes here and reads unchanged.
    content_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    # TNO per-document 32-byte File_DEK wrapped under FamilyCipher (SLOT_STANDARD or SLOT_PRIVATE),
    # enabling <1 ms privacy toggles on 500 MB DICOMs and single-file malware-scan worker tickets.
    wrapped_file_dek: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # Where the (already-encrypted) file bytes live: "db" (default, in the column above) or
    # "fs" (external blob store). `storage_ref` is the store key (family-scoped uuid path)
    # when backend != "db". Tier-0 (a location, not content). Nullable/absent = legacy "db".
    storage_backend: Mapped[str] = mapped_column(String(20), default="db", server_default="db")
    storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    # The document's extracted text layer (incl. OCR for scans), encrypted under the
    # family DEK (Tier-1, AAD-bound to the document). Populated by the parser so the
    # text is searchable + available for RAG without re-extracting; never set for a
    # Tier-2 (exclude_from_processing) document. `deferred` so normal queries don't load it.
    text_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)
    # Parser provenance is sensitive and travels with its canonical stored text.
    # NULL on legacy rows means unknown coverage; never infer a successful full read.
    extraction_metadata_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, default=None, deferred=True
    )
    # The LLM SECOND READER's candidate readings for this document, as encrypted JSON
    # (Tier-1, same DEK + AAD as the text). Written by the async parse job — the model pass
    # is far too slow to run inside the interactive /extract review request, and the review
    # already re-runs the fast regexes over the stored text on every open. Absent (NULL) when
    # no AI service is configured, which is the default and must stay a no-op.
    # `_ciphertext` suffix is essential: the DEK-rotation drift guards find fields by name.
    llm_candidates_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, default=None, deferred=True
    )

    exclude_from_processing: Mapped[bool] = mapped_column(Boolean, default=False)
    parse_status: Mapped[ParseStatus] = mapped_column(
        Enum(ParseStatus), default=ParseStatus.pending, index=True
    )
    scan_status: Mapped[ScanStatus] = mapped_column(
        Enum(ScanStatus, native_enum=False, length=16),
        default=ScanStatus.not_scanned,
        server_default=ScanStatus.not_scanned.value,
    )
    # False only for a metadata-only import: the archive carried this row without its
    # original bytes (pending or removed at export). Tier-0. Nothing may read, scan, parse or
    # copy the bytes of such a row; it keeps its source scan state.
    file_available: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    # How many candidate readings the background parser found in this document's text
    # (Tier-0 — just a count; the extracted values themselves are never stored, only
    # surfaced on-demand via /extract for review). Drives the "N readings found" prompt.
    extracted_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Explicit acknowledgement of the opened parse generation (Tier-0). Historical stamps
    # have unknown intent; saving results never completes review. Reparse clears both fields.
    extraction_reviewed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    extraction_review_method: Mapped[str | None] = mapped_column(String(16), default=None)
    content_version: Mapped[int] = mapped_column(Integer, default=1)

    def aad_context(self, column: str) -> bytes:
        """Bind ciphertext to this specific document (defends against blob swap)."""
        return field_aad("document", self.id, column)


class RecordDocumentLink(UUIDPrimaryKey, Timestamps, Base):
    """Links a medical record (e.g. a condition) to a supporting document *or* a
    whole collection (exactly one of ``document_id``/``collection_id`` is set; the
    DB enforces this with a CHECK — see the baseline migration). A collection-level link
    means "this condition is evidenced by this whole scan study."
    """

    __tablename__ = "record_document_links"
    __table_args__ = (
        UniqueConstraint("record_id", "document_id", name="uq_record_document"),
        # Mirrors the baseline migration (num_nonnulls(...) = 1 there; this XOR is portable).
        CheckConstraint(
            "(document_id IS NULL) <> (collection_id IS NULL)",
            name="ck_record_document_links_one_target",
        ),
        Index(
            "uq_record_collection",
            "record_id",
            "collection_id",
            unique=True,
            postgresql_where=text("collection_id IS NOT NULL"),
            sqlite_where=text("collection_id IS NOT NULL"),
        ),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("medical_records.id", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), default=None, index=True
    )
    collection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document_collections.id", ondelete="CASCADE"), default=None, index=True
    )


class DocumentShareLink(UUIDPrimaryKey, Timestamps, Base):
    """A time-boxed, unauthenticated capability to view one document *or* a whole
    collection — e.g. a link you hand a physician (a collection link serves the
    study as a .zip). Exactly one of ``document_id``/``collection_id`` is set (DB
    CHECK). The unguessable ``token`` is the credential; the link
    is inert once ``expires_at`` passes or it's revoked. Every access is audited.
    """

    __tablename__ = "document_share_links"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), default=None, index=True
    )
    collection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document_collections.id", ondelete="CASCADE"), default=None, index=True
    )
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Optional second factor: Argon2id hash of a short password (on by default). When set,
    # the public viewer requires the password in addition to the token. Hashed at rest.
    # 255 fits the ~97-char Argon2 encoding (was 64 for SHA-256 hex).
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    # SET NULL (not CASCADE): closing/erasing the creator never destroys a live link; it
    # just loses provenance. Guards against a dangling user id on a future hard-delete path.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_accessed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    # Device-sealed links (ADR-0061), as on ``ProfileShareLink``. A collection link's blobs
    # are found by ``OutwardBlob.owner_id`` in ``position`` order; ``blob_id`` is the first.
    sealing: Mapped[str | None] = mapped_column(String(8), default=None)
    blob_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    auth_salt: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    auth_verifier: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    activated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
