"""Document storage: encrypt raw files at rest, decrypt to serve, parse async.

Bytes are encrypted under the family DEK through the audited crypto boundary
(same model as record content). Listing/sorting uses only Tier-0 metadata, so it
never unwraps a key. Parsing runs asynchronously in the sandboxed parser (text, OCR and,
where configured, the model extraction), tracked by the document's status field and audit trail.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.document import Document, DocumentType, ParseStatus, ScanStatus
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.blobstore import BACKEND_DB, BlobNotFound, blob_store_for, get_blob_store, new_ref
from app.services.file_safety import SIGNATURE_BYTES, classify_file
from app.services.private_egress import (
    EgressPurpose,
    SourceRef,
    lock_source_egress_families,
    processing_sources_eligible,
    source_predicate,
    sources_eligible,
)
from app.services.processing_names import processing_name
from app.services.sandbox import ExtractionCoverage, ParsedDocument
from app.services.scan_gate import is_servable, require_servable
from parser_runner.contract import (
    ParserCode,
    ParserFailure,
    PreparationResult,
    ProtectionResult,
    UploadPart,
)

if TYPE_CHECKING:
    from app.services.parser_client import ClientReservation

logger = logging.getLogger("mm.documents")

#: Pages one extraction renders for the vision model (the ``max_pages`` default).
_VISION_MAX_PAGES = 8

if TYPE_CHECKING:
    from app.services.ai_queue import AiJobClaim
    from app.services.file_scan import ScanRevision


@dataclass
class UploadedFile:
    filename: str
    content_type: str
    data: bytes
    # Retain the declaration across normalization: a conflicting MIME must not be
    # promoted on the final storage check simply because it became octet-stream.
    declared_type: str | None = None


def safe_header_filename(name: str | None) -> str:
    """Strip characters that would break (or inject into) a quoted Content-Disposition
    ``filename="…"`` parameter: double-quotes, backslashes, and control chars incl. CR/LF.
    Uploaded filenames are stored verbatim, so sanitize at every serving edge."""
    cleaned = "".join(c for c in (name or "") if c >= " " and c != "\x7f" and c not in {'"', "\\"})
    return cleaned or "file"


def is_zip_upload(filename: str | None, content_type: str | None) -> bool:
    """Only treat *explicit* .zip uploads as archives — NOT every zip-format file.

    Office documents (.docx/.xlsx/.pptx) are zip containers; we must not explode
    them into their XML parts, so we key off the user's intent (extension / type).
    """
    name = (filename or "").lower()
    return name.endswith(".zip") or (content_type or "") in {
        "application/zip",
        "application/x-zip-compressed",
        "multipart/x-zip",
    }


async def probe_protection_isolated(
    data: bytes, *, family_id: uuid.UUID, content_type: str, name_hint: str
) -> ProtectionResult:
    from app.services.parser_client import ParserClient, get_parser_client, preparation_header
    from parser_runner.contract import (
        JobHeader,
        Operation,
        ParserCode,
        ParserFailure,
        ProtectionResult,
        UploadPart,
    )

    limits = preparation_header(family_id, 1).limits
    header = JobHeader(family_id=family_id, operation=Operation.protection_probe, limits=limits)
    async with ParserClient.reserve(get_parser_client(), header) as reservation:
        result = await reservation.execute(
            (UploadPart(data, content_type, processing_name(name_hint, content_type)),)
        )
    if not isinstance(result, ProtectionResult):
        raise ParserFailure(ParserCode.parser_unavailable)
    return result


async def prepare_upload_isolated(
    parts: tuple[UploadPart, ...],
    *,
    family_id: uuid.UUID,
    reservation: ClientReservation | None = None,
    preserve_protected: bool = False,
) -> PreparationResult:
    from app.services.parser_client import ClientReservation, preparation_reservation
    from parser_runner.contract import (
        Operation,
        ParserCode,
        ParserFailure,
        PreparationResult,
        UploadPart,
    )

    if reservation is None:
        async with preparation_reservation(
            family_id, len(parts), preserve_protected=preserve_protected
        ) as owned:
            return await prepare_upload_isolated(
                parts, family_id=family_id, reservation=owned, preserve_protected=preserve_protected
            )
    if (
        reservation.header.family_id != family_id
        or reservation.header.operation != Operation.upload_prepare
        or reservation.header.preserve_protected != preserve_protected
    ):
        raise ParserFailure(ParserCode.invalid_request)
    opaque = tuple(
        UploadPart(p.data, p.content_type, processing_name(p.name_hint, p.content_type), p.password)
        for p in parts
    )
    result = await ClientReservation.execute(reservation, opaque)
    if not isinstance(result, PreparationResult):
        raise ParserFailure(ParserCode.parser_unavailable)
    return result


def prepared_upload_files(
    result: PreparationResult, sources: tuple[UploadPart, ...]
) -> list[UploadedFile]:
    return [
        UploadedFile(
            f.filename if f.filename is not None else sources[f.part_index].name_hint,
            classify_file(
                f.filename if f.filename is not None else sources[f.part_index].name_hint,
                f.content_type,
                f.data[:SIGNATURE_BYTES],
            ).content_type,
            f.data,
            f.content_type,
        )
        for f in result.files
    ]


# The most files one upload can hold, whatever ``max_zip_files`` says (parser_client).
MAX_UPLOAD_FILES = 200


def upload_file_id(first_id: uuid.UUID, index: int) -> uuid.UUID:
    """The id of an upload's file number ``index``, worked out from its first file's random id.

    A retried upload's receipt holds only that first id, so this is how the retry finds exactly
    the files its first attempt stored. An id opens nothing: every read checks the family."""
    return uuid.uuid5(first_id, str(index)) if index else first_id


async def store_documents(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    files: list[UploadedFile],
    document_type: DocumentType,
    document_date: datetime.date | None,
    exclude_from_processing: bool,
    principal: Principal,
    scan_status: ScanStatus,
    collection_id: uuid.UUID | None = None,
    cipher: FamilyCipher | None = None,
) -> list[Document]:
    """Store one or more files as encrypted documents, unwrapping the key once.

    Pass ``collection_id`` to group them (e.g. a scan study / uploaded folder).
    ``scan_status`` is required so no caller is silently left ``not_scanned``: an upload
    passes ``initial_scan_status(settings)`` and dispatches the scan when it is pending.
    ``cipher`` is the family's open cipher when the caller holds one (Inbox filing stores one
    file per call, and an unwrap failing after an earlier call's blob write would orphan it)."""
    from app.services.private_egress import lock_source_egress_families

    if collection_id is not None:
        await lock_source_egress_families(session, family_id=family_id, sources=())
    else:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    # The ONE storage admission for every document writer (upload, collection,
    # Inbox filing, demo): the actual bytes stored, before any row or blob is written.
    from app.services.quota import admit_quota

    await admit_quota(session, family_id, new_bytes=sum(len(f.data) for f in files))
    store = get_blob_store()
    pending: list[tuple[Document, bytes, str, str | None]] = []
    async with family_cipher_scope(
        session, family_id, principal, reason="store documents", cipher=cipher
    ) as cipher:
        import json

        from sqlalchemy.orm.attributes import set_committed_value

        from app.security.envelope import encrypt_with_file_dek, generate_dek
        from app.security.tno_metadata import REDACTED_FILENAME

        first_id = uuid.uuid4()
        for index, f in enumerate(files):
            doc_id = upload_file_id(first_id, index)
            document = Document(
                id=doc_id,
                family_id=family_id,
                member_id=member_id,
                collection_id=collection_id,
                filename=REDACTED_FILENAME if cipher.strict_versioned else f.filename,
                display_name=None,
                content_type=classify_file(
                    f.filename,
                    f.declared_type if f.declared_type is not None else f.content_type,
                    f.data[:SIGNATURE_BYTES],
                ).content_type,
                size_bytes=len(f.data),
                document_type=document_type,
                document_date=document_date,
                exclude_from_processing=exclude_from_processing,
                parse_status=ParseStatus.pending,
                scan_status=scan_status,
                content_ciphertext=b"",
                storage_backend=store.backend,
            )
            if cipher.strict_versioned:
                name_blob = json.dumps(
                    {"filename": f.filename, "display_name": None}, separators=(",", ":")
                )
                document.filename_ciphertext = cipher.encrypt_str(
                    name_blob,
                    context=document.aad_context("filename_ciphertext"),
                    private=bool(document.exclude_from_processing),
                )
                file_dek = generate_dek()
                document.wrapped_file_dek = cipher.wrap_file_dek(
                    file_dek,
                    doc_id=document.id,
                    private=bool(document.exclude_from_processing),
                )
                session.info.setdefault("pending_file_deks", {})[document.id] = (
                    family_id,
                    bytes(file_dek),
                )
                if not document.exclude_from_processing:
                    from app.security.grant_context import peek_vault_bundle_for_family
                    from app.security.worker_ticket import (
                        seal_vault_ticket,
                        stash_deferred_parse_ticket,
                    )

                    bundle = peek_vault_bundle_for_family(family_id)
                    if bundle is not None:
                        try:
                            pticket = seal_vault_ticket(
                                bundle,
                                purpose="parse_document",
                                resource_id=document.id,
                                allow_private=False,
                            )
                            await stash_deferred_parse_ticket(None, document.id, pticket)
                        finally:
                            bundle.zeroize()
                ciphertext = await asyncio.to_thread(
                    lambda d=f.data, doc=document, fdek=file_dek: encrypt_with_file_dek(
                        fdek,
                        compress_blob(d),
                        family_id=str(family_id),
                        doc_id=doc.id,
                    )
                )
            else:
                ciphertext = await asyncio.to_thread(
                    lambda d=f.data, doc=document: cipher.encrypt(
                        compress_blob(d), context=doc.aad_context("content_ciphertext")
                    )
                )
            if store.backend != BACKEND_DB:
                # Any external store (fs / s3) — bytes go to the store; the DB column stays b"".
                from app.services.blob_mutation import stage_blob

                ref = await stage_blob(
                    session,
                    store=store,
                    ref=new_ref(family_id),
                    data=ciphertext,
                )
                document.storage_ref = ref
                document.content_ciphertext = b""
            else:
                document.content_ciphertext = ciphertext
            session.add(document)
            pending.append((document, f.data, f.filename, None))
        await session.flush()  # persist already-masked rows in a single INSERT
        if cipher.strict_versioned:
            for document, _, orig_filename, orig_display_name in pending:
                set_committed_value(document, "filename", orig_filename)
                set_committed_value(document, "display_name", orig_display_name)

    if collection_id is not None:
        from app.services.private_egress import (
            SourceRef,
            retire_source_egress,
            source_inherits_private,
        )

        for document, _, _, _ in pending:
            source_ref = SourceRef("documents", document.id, member_id)
            if await source_inherits_private(session, family_id=family_id, source=source_ref):
                await retire_source_egress(session, family_id=family_id, source=source_ref)

    for document, _, _, _ in pending:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.document_create,
            family_id=family_id,
            resource=str(document.id),
        )
    return [document for document, _, _, _ in pending]


async def load_document_ciphertext(session: AsyncSession, document_id: uuid.UUID) -> bytes:
    """Fetch a document's (deferred) DB-column encrypted blob explicitly — the column never
    rides normal document queries, so byte-reading paths load it on demand.

    NOTE: this reads the *DB column* only. For a document that may live on the external blob
    store (``storage_backend == "fs"``), use :func:`load_document_blob`, which is backend-aware."""
    return (
        await session.execute(select(Document.content_ciphertext).where(Document.id == document_id))
    ).scalar_one()


async def load_document_blob(session: AsyncSession, document: Document) -> bytes:
    """Backend-aware fetch of a document's (already-encrypted) bytes: from the external blob
    store when ``storage_backend == "fs"`` (or a ``storage_ref`` is set), else from the DB
    column. A legacy row (backend "db"/NULL, bytes in the column) reads unchanged even when
    the active backend is "fs" — the row's own recorded backend/ref decides.

    A metadata-only import (``file_available`` false) has no original: refuse with its scan
    answer before any column or blob-store read. Present pending files stay readable here —
    the scanner and backup need them."""
    if not document.file_available:
        require_servable(document.scan_status, file_available=False)
    if getattr(document, "storage_backend", None) != BACKEND_DB or getattr(
        document, "storage_ref", None
    ):
        try:
            return await blob_store_for(document.storage_backend).get(document.storage_ref)
        except OSError:  # BlobNotFound included
            raise
        except Exception as exc:
            # An S3 client's own error types: one kind of failure for a disk and a bucket.
            raise OSError("blob store unavailable") from exc
    return await load_document_ciphertext(session, document.id)


def delete_document_blob(session: AsyncSession, document: Document) -> None:
    """Delete a document's external blob once the transaction deleting its row commits."""
    from app.services.blob_mutation import defer_blob_delete

    defer_blob_delete(session, backend=document.storage_backend, ref=document.storage_ref)


async def parse_document_isolated(
    content_type: str,
    filename: str,
    data: bytes,
    *,
    family_id: uuid.UUID,
    reservation=None,
    want_pages: bool = False,
    max_pages: int = 8,
) -> ParsedDocument:
    """Canonical extraction seam; unavailable/disabled always fails closed."""
    from app.services.sandbox import parse_document_sandboxed_async

    return await parse_document_sandboxed_async(
        content_type,
        processing_name(filename, content_type),
        data,
        family_id=family_id,
        reservation=reservation,
        want_pages=want_pages,
        max_pages=max_pages,
    )


async def extract_text_isolated(
    content_type: str, filename: str, data: bytes, *, family_id: uuid.UUID, reservation=None
) -> str:
    return (
        await parse_document_isolated(
            content_type, filename, data, family_id=family_id, reservation=reservation
        )
    ).text


def _parse_principal_predicate(family_id: uuid.UUID, principal: Principal) -> ColumnElement[bool]:
    from app.models.audit import ActorType
    from app.models.family import Membership, Role
    from app.models.user import User

    if principal.actor_type != ActorType.user:
        return true()
    return (
        select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.family_id == family_id,
            User.id == uuid.UUID(principal.actor_id),
            User.is_active.is_(True),
            Membership.role != Role.viewer,
        )
        .exists()
    )


async def _current_parse_document(
    session: AsyncSession,
    document_id: uuid.UUID,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
) -> Document | None:
    """Reload processing authority after admission or an expensive parser/model call."""
    from app.models.family import Family, FamilyMember

    ref = SourceRef("documents", document_id, member_id)
    await lock_source_egress_families(session, family_id=family_id, sources=(ref,))
    if not await processing_sources_eligible(
        session, family_id=family_id, sources=(ref,), member_ids=frozenset({member_id})
    ):
        return None
    query = (
        select(Document)
        .join(Family, Family.id == Document.family_id)
        .join(FamilyMember, FamilyMember.id == Document.member_id)
        .where(
            Document.id == document_id,
            Document.family_id == family_id,
            Document.member_id == member_id,
            _parse_principal_predicate(family_id, principal),
            FamilyMember.family_id == family_id,
            Family.erasure_requested_at.is_(None),
            FamilyMember.erasure_requested_at.is_(None),
            source_predicate("documents", family_id=family_id),
            Document.scan_status.in_((ScanStatus.clean, ScanStatus.not_scanned)),
        )
        .execution_options(populate_existing=True)
    )
    with session.no_autoflush:
        return await session.scalar(query)


@dataclass(frozen=True)
class DocumentParseRevision:
    file_revision: ScanRevision
    claim: AiJobClaim | None = None
    #: The content version a queued job was created for. A later extraction
    #: advanced it, so this job's output is stale and must never be applied.
    expected_version: int | None = None


def _version_current(document: Document, expected_version: int | None) -> bool:
    return expected_version is None or document.content_version == expected_version


@dataclass(frozen=True)
class DocumentParseSnapshot:
    revision: DocumentParseRevision
    compressed: bytes
    content_type: str
    filename: str


@dataclass(frozen=True)
class ParsedDocumentResult:
    text: str
    coverage: ExtractionCoverage
    candidates: int
    guessed_date: datetime.date | None
    second_reader: str | None


async def _document_parse_claim_current(session: AsyncSession, claim: AiJobClaim | None) -> bool:
    if claim is None:
        return True
    from app.models.ai_job import AiJob
    from app.services.ai_queue import STATUS_RUNNING

    job = await session.scalar(
        select(AiJob)
        .where(AiJob.id == claim.job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return job is not None and job.status == STATUS_RUNNING and job.attempts == claim.attempt


async def _read_document_parse(
    session: AsyncSession,
    document_id: uuid.UUID,
    principal: Principal,
    claim: AiJobClaim | None = None,
    *,
    private_only: bool = False,
    expected_version: int | None = None,
) -> DocumentParseSnapshot | None:
    from app.services.file_scan import _scan_revision

    if (
        session.new
        or session.dirty
        or session.deleted
        or session.info.get("family_crypto_locks")
        or session.info.get("family_crypto_read_locks")
    ):
        raise RuntimeError("parse must run after its producer commits")
    await session.rollback()
    family_id = await session.scalar(select(Document.family_id).where(Document.id == document_id))
    await session.rollback()
    if family_id is None:
        return None
    await lock_source_egress_families(session, family_id=family_id, sources=())
    document = await session.scalar(
        select(Document).where(Document.id == document_id).execution_options(populate_existing=True)
    )
    if document is None or not is_servable(
        document.scan_status, file_available=document.file_available
    ):
        await session.rollback()
        return None
    current = await _current_parse_document(
        session, document_id, family_id, document.member_id, principal
    )
    if not await _document_parse_claim_current(session, claim) or not _version_current(
        document, expected_version
    ):
        await session.rollback()
        return None
    if current is None:
        # Copy purpose classifies this refusal only; it never admits a content read.
        # Lost authority, erasure and unavailable ancestry leave prior state untouched.
        if not await sources_eligible(
            session,
            family_id=family_id,
            sources=(SourceRef("documents", document_id, document.member_id),),
            member_ids=frozenset({document.member_id}),
            purpose=EgressPurpose.COPY_OF_RECORD,
        ) or not await session.scalar(
            select(Document.id).where(
                Document.id == document_id,
                _parse_principal_predicate(family_id, principal),
                ~source_predicate("documents", family_id=family_id),
            )
        ):
            await session.rollback()
            return None
        document.parse_status = ParseStatus.skipped
        document.extraction_reviewed_at = None
        document.extraction_review_method = None
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.document_parse,
            family_id=family_id,
            resource=str(document_id),
            reason="policy_denied",
        )
        await session.commit()
        return None
    if private_only:
        await session.rollback()
        return None
    document = current
    file_revision = await _scan_revision(session, "document", document_id)
    assert file_revision is not None  # noqa: S101 - the document and key are locked
    revision = DocumentParseRevision(file_revision, claim, expected_version)
    blob = await load_document_blob(session, document)
    async with open_family_cipher(
        session, family_id, principal, reason="parse document", for_write=False
    ) as cipher:
        if document.filename_ciphertext:
            from app.security.tno_metadata import hydrate_document_names_with_cipher

            hydrate_document_names_with_cipher(cipher, document)
        if document.wrapped_file_dek is not None:
            from app.security.envelope import decrypt_with_file_dek

            fdek = cipher.unwrap_file_dek(document.wrapped_file_dek, doc_id=document.id)
            compressed = decrypt_with_file_dek(
                fdek, blob, family_id=str(family_id), doc_id=document.id
            )
        else:
            compressed = cipher.decrypt(blob, context=document.aad_context("content_ciphertext"))
    snapshot = DocumentParseSnapshot(
        revision,
        compressed,
        document.content_type,
        processing_name(document.filename, document.content_type),
    )
    await session.commit()
    return snapshot


async def prepare_document_parse(
    snapshot: DocumentParseSnapshot,
    *,
    redis: Any | None = None,
    reservation: ClientReservation | None = None,
    wait: bool = True,
) -> ParsedDocumentResult:
    from app.services.extract_llm import llm_second_read_enabled, second_read
    from app.services.parser_algorithms import extract_candidates_isolated

    data = await asyncio.to_thread(decompress_blob, snapshot.compressed)
    parsed = await parse_document_isolated(
        snapshot.content_type,
        snapshot.filename,
        data,
        want_pages=await asyncio.to_thread(vision_ocr_available),
        family_id=snapshot.revision.file_revision.family_id,
        reservation=reservation,
    )
    if reservation is not None:
        # The next algorithm needs the same family's slot, which the family's next document
        # may take first: a queued read then waits its turn. Close is idempotent;
        # the owning context still guarantees cleanup if preparation is cancelled.
        await reservation.close()
    text, coverage = parsed.text, parsed.coverage
    # Pages can be missing when their images passed the output budget. The vision text replaces
    # the whole text, so it is only used when every page it should cover was rendered, or when
    # there is next to no text to lose. A photo ("ocr" without a page count) is one page.
    if coverage.pages_total is None:
        whole = coverage.method == "ocr"
    else:
        whole = len(parsed.pages) >= min(coverage.pages_total, _VISION_MAX_PAGES)
    whole = whole or len(text.strip()) < 16  # the reader's own "has text" threshold
    vision_text = await vision_read(parsed.pages, redis) if whole else ""
    if vision_text.strip():
        text = vision_text
        coverage = ExtractionCoverage(
            method="vision_ocr",
            pages_total=coverage.pages_total,
            pages_read=len(parsed.pages),
            completeness=(
                "partial"
                if coverage.pages_total is not None and len(parsed.pages) < coverage.pages_total
                else "unknown"
            ),
        )
    if len(text) > 200_000:
        coverage = dataclasses.replace(coverage, text_truncated=True, completeness="partial")
    family_id = snapshot.revision.file_revision.family_id
    candidates = await extract_candidates_isolated(text, family_id=family_id, wait=wait)
    payload = None
    if text and llm_second_read_enabled():
        try:
            measurements, labs = await second_read(text, family_id=family_id, wait=wait)
            if measurements or labs:
                from app.services.parser_limits import CANDIDATE_MAX
                from parser_runner.algorithms import candidate_json

                if len(measurements) + len(labs) > CANDIDATE_MAX:
                    raise ValueError("candidate_limit")
                try:
                    payload = candidate_json(
                        {
                            "measurements": [dataclasses.asdict(c) for c in measurements],
                            "labs": [dataclasses.asdict(c) for c in labs],
                        }
                    ).decode("utf-8")
                except ParserFailure as exc:
                    if exc.code != ParserCode.input_limit_exceeded:
                        raise
                    # Optional provenance can exceed storage's byte budget.
                    payload = None
        except ParserFailure:
            raise
        except Exception:
            logger.debug("llm second read failed")
    return ParsedDocumentResult(
        text[:200_000],
        coverage,
        len(candidates.measurements) + len(candidates.labs),
        candidates.document_date,
        payload,
    )


async def apply_document_parse(
    session: AsyncSession,
    revision: DocumentParseRevision,
    result: ParsedDocumentResult | None,
    principal: Principal,
) -> ParseStatus | None:
    from app.services.file_scan import _scan_revision

    captured = revision.file_revision
    document_id = dict(captured.fields)["id"]
    await lock_source_egress_families(session, family_id=captured.family_id, sources=())
    document = await session.scalar(
        select(Document).where(Document.id == document_id).execution_options(populate_existing=True)
    )
    if document is None:
        await session.rollback()
        return None
    document = await _current_parse_document(
        session, document_id, captured.family_id, document.member_id, principal
    )
    if document is None or await _scan_revision(session, "document", document_id) != captured:
        await session.rollback()
        return None
    if not await _document_parse_claim_current(session, revision.claim) or not _version_current(
        document, revision.expected_version
    ):
        await session.rollback()
        return None
    async with open_family_cipher(
        session, captured.family_id, principal, reason="store extracted text"
    ) as cipher:
        if result is not None:
            document.text_ciphertext = (
                cipher.encrypt_str(result.text, context=document.aad_context("text_ciphertext"))
                if result.text
                else None
            )
            document.extraction_metadata_ciphertext = cipher.encrypt_str(
                json.dumps(dataclasses.asdict(result.coverage)),
                context=document.aad_context("extraction_metadata_ciphertext"),
            )
            document.llm_candidates_ciphertext = (
                cipher.encrypt_str(
                    result.second_reader, context=document.aad_context("llm_candidates_ciphertext")
                )
                if result.second_reader
                else None
            )
            document.extracted_count = result.candidates
            if document.document_date is None:
                document.document_date = result.guessed_date
            document.content_version = (document.content_version or 1) + 1
            document.extraction_reviewed_at = None
            document.extraction_review_method = None
            document.parse_status = ParseStatus.parsed if result.text else ParseStatus.skipped
            reason = (
                f"parsed: {result.candidates} candidate result(s)"
                if result.text
                else "skipped: no extractable text (e.g. image-only)"
            )
        else:
            document.parse_status = ParseStatus.failed
            document.extracted_count = 0
            reason = "parse error"
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.document_parse,
        family_id=captured.family_id,
        resource=str(document_id),
        reason=reason,
    )
    return document.parse_status


def _is_outage(exc: Exception) -> bool:
    """The parser, the key service or file storage did not answer: worth another try."""
    if isinstance(exc, ParserFailure):
        return exc.code in (ParserCode.parser_busy, ParserCode.parser_unavailable)
    if isinstance(exc, HTTPException):
        return exc.status_code == 503
    # A PermissionError is a refusal (a locked private key, blocked egress), not an outage.
    return isinstance(exc, (httpx.HTTPError, OSError)) and not isinstance(
        exc, (BlobNotFound, PermissionError)
    )


async def parse_document(
    session: AsyncSession,
    document_id: uuid.UUID,
    principal: Principal,
    redis: Any | None = None,
    *,
    claim: AiJobClaim | None = None,
    immediate: bool = False,
    retry_transient: bool = False,
    expected_version: int | None = None,
) -> ParseStatus:
    """Snapshot/audit, prepare unlocked, then apply only to the captured source revision.

    A queued job passes its ``expected_version``: the read and the apply both
    refuse once the document's content version moved on, so stale output — text, candidates
    or a failure status — never lands on a newer extraction."""
    from app.services.parser_client import extraction_reservation

    if (
        session.new
        or session.dirty
        or session.deleted
        or session.info.get("family_crypto_locks")
        or session.info.get("family_crypto_read_locks")
    ):
        raise RuntimeError("parse must run after its producer commits")
    for _attempt in range(2):
        identity = (
            await session.execute(
                select(
                    Document.family_id, Document.member_id, Document.exclude_from_processing
                ).where(Document.id == document_id)
            )
        ).first()
        if identity is not None:
            eligible = await session.scalar(
                select(Document.id).where(
                    Document.id == document_id,
                    source_predicate("documents", family_id=identity.family_id),
                )
            )
        await session.rollback()  # No connection or family lock survives queue admission.
        if identity is None:
            return ParseStatus.failed
        family_id, member_id, private = identity
        if eligible is None:
            await _read_document_parse(
                session,
                document_id,
                principal,
                claim,
                private_only=True,
                expected_version=expected_version,
            )
            eligible = await session.scalar(
                select(Document.id).where(
                    Document.id == document_id,
                    source_predicate("documents", family_id=family_id),
                )
            )
            if eligible is None:
                document = await session.get(Document, document_id, populate_existing=True)
                return document.parse_status if document is not None else ParseStatus.failed
            # Privacy may have cleared before the locked recheck. Retry through normal
            # admission and a fresh locked snapshot, without holding a lock in the queue.
            await session.rollback()
        snapshot = None
        try:
            async with extraction_reservation(
                family_id,
                want_pages=await asyncio.to_thread(vision_ocr_available),
                wait=not immediate,
            ) as reservation:
                snapshot = await _read_document_parse(
                    session, document_id, principal, claim, expected_version=expected_version
                )
                if snapshot is None:
                    document = await session.get(Document, document_id, populate_existing=True)
                    return document.parse_status if document is not None else ParseStatus.failed
                result = await prepare_document_parse(
                    snapshot, redis=redis, reservation=reservation, wait=not immediate
                )
        except Exception as exc:
            from app.security.kms import KMSBusy

            if isinstance(exc, KMSBusy):
                # A key-service refusal is never a failed parse of the document; the
                # durable job retries it within its existing bound.
                raise
            if retry_transient and not immediate and _is_outage(exc):
                raise
            result = None
            if snapshot is None:
                # Admission failed before opening the source. Revalidate authority
                # under the complete family lock set before recording a failed parse.
                from app.services.file_scan import _scan_revision

                await lock_source_egress_families(session, family_id=family_id, sources=())
                document = await _current_parse_document(
                    session, document_id, family_id, member_id, principal
                )
                revision = await _scan_revision(session, "document", document_id)
                if document is None or revision is None:
                    await session.rollback()
                    return ParseStatus.failed
                status = await apply_document_parse(
                    session,
                    DocumentParseRevision(revision, claim, expected_version),
                    None,
                    principal,
                )
                return status if status is not None else ParseStatus.failed
        status = await apply_document_parse(session, snapshot.revision, result, principal)
        if status is not None:
            return status
        # A changed source is never overwritten, even by a failed parse. A rotation
        # can be retried once, taking a new audited snapshot and a current lease.
        from app.models.family_key import FamilyKey

        version = await session.scalar(
            select(FamilyKey.key_version).where(
                FamilyKey.family_id == snapshot.revision.file_revision.family_id
            )
        )
        await session.rollback()
        if version == snapshot.revision.file_revision.key_version:
            document = await _current_parse_document(
                session, document_id, family_id, member_id, principal
            )
            return document.parse_status if document is not None else ParseStatus.failed
    raise RuntimeError("document changed during parsing; retry")


def load_llm_candidates(blob: bytes | None, cipher: Any, context: bytes) -> bytes | None:
    """Admit ciphertext then plaintext; only the child expands optional JSON."""
    from app.security.envelope import MAX_ENVELOPE_OVERHEAD
    from app.services.parser_limits import MAX_SECOND_READER_BYTES

    if not blob or len(blob) > MAX_SECOND_READER_BYTES + MAX_ENVELOPE_OVERHEAD:
        return None
    try:
        payload = cipher.decrypt(blob, context=context)
        return payload if len(payload) <= MAX_SECOND_READER_BYTES else None
    except Exception:  # noqa: BLE001 -- old/corrupt optional content never blocks review
        logger.debug("could not read stored second-reader candidates")
        return None


def vision_ocr_available() -> bool:
    """Whether a vision tier could read page rasters for us — either a configured VLM behind
    the ai sidecar, or an on-demand burst worker we are allowed to boot. Sync, and it resolves
    the sidecar's host, so async callers run it in a thread. It only decides whether the
    sandbox bothers to rasterise.

    Gated on the SAME PHI-egress rule as embeddings and the LLM second reader: page rasters are
    decrypted Tier-1 images, so they may only go to an in-deployment service unless the
    operator has explicitly enabled external AI.
    """
    from app.extensions import ocr_burst
    from app.services.ai_egress import _is_external_host

    settings = get_settings()
    if not settings.ai_service_url:
        return False
    if not (settings.ai_external_enabled or not _is_external_host(settings.ai_service_url)):
        return False
    burst = ocr_burst()
    return bool(settings.ai_ocr_model) or (burst is not None and burst.enabled())


async def vision_read(pages: tuple[bytes, ...], redis: Any | None = None) -> str:
    """Read page rasters with the document VLM. Returns "" whenever the tier isn't available,
    isn't ready yet, or fails — the caller keeps the local OCR engine's text.

    Boots the burst worker if one is configured and absent, but never WAITS for it: the first
    document of a burst is read locally while the worker comes up, and the rest of the queue
    gets the vision tier. Blocking here would stall the whole drain for a minute or more.
    """
    if not pages:
        return ""
    from app.extensions import ocr_burst

    settings = get_settings()
    # Same egress rule as the rasterise decision — re-checked here because this is the call
    # that actually ships the images.
    # Resolving the sidecar is blocking DNS: keep it off the event loop.
    if not await asyncio.to_thread(vision_ocr_available):
        return ""
    # Boot/refresh the burst worker when one is configured. Without Redis there is no safe
    # mutual exclusion for create/destroy, so ensure_worker declines rather than risking a
    # second worker — the sidecar tier (if configured) still applies.
    burst = ocr_burst()
    base_url = await burst.ensure_worker(redis) if burst is not None else None
    if base_url is None and not settings.ai_ocr_model:
        return ""

    import base64

    payload: dict[str, object] = {"pages": [base64.b64encode(p).decode() for p in pages]}
    # The model name always goes: the sidecar's /ocr is a router and returns empty without one,
    # so omitting it on the sidecar-only path would rasterise and ship pages for a guaranteed
    # empty result.
    if settings.ai_ocr_model:
        payload["model"] = settings.ai_ocr_model
    if base_url:
        from app.services.ai_egress import egress_verdict

        worker_url = f"{base_url.rstrip('/')}/v1"
        # The pages go to the worker, not to the sidecar: the same egress rule applies to it,
        # and the sidecar connects only to the addresses checked here.
        verdict = await egress_verdict(worker_url)
        if verdict.blocked or (verdict.external and not settings.ai_external_enabled):
            return ""
        payload["base_url"] = worker_url
        payload["pinned_addresses"] = list(verdict.addresses)
        payload.setdefault("model", "document-ocr")
    from app.services.ai_egress import ai_service_client

    client = await ai_service_client(settings.ai_ocr_timeout)
    if client is None:
        return ""
    try:
        async with client:
            resp = await client.post(f"{settings.ai_service_url.rstrip('/')}/ocr", json=payload)
            resp.raise_for_status()
            return str(resp.json().get("text") or "")
    except Exception:  # noqa: BLE001 — vision is an upgrade, never a requirement
        logger.debug("vision OCR unavailable", exc_info=True)
        return ""


async def delete_document(session: AsyncSession, row: Document) -> None:
    """Retain linked-event privacy and remove explanations in the delete transaction."""
    from app.schemas.record_explanations import SourceRef
    from app.services.event_privacy import preserve_linked_event_privacy
    from app.services.private_egress import SourceRef as EgressSource
    from app.services.private_egress import lock_source_egress_families, retire_source_egress
    from app.services.record_explanations.lifecycle import invalidate_source

    await lock_source_egress_families(session, family_id=row.family_id, sources=())
    await retire_source_egress(
        session, family_id=row.family_id, source=EgressSource("documents", row.id, row.member_id)
    )
    await preserve_linked_event_privacy(session, Document.__table__, Document.id == row.id)
    await invalidate_source(session, row.family_id, SourceRef(kind="document", id=row.id))
    delete_document_blob(session, row)
    await session.delete(row)
