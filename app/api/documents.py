"""Document endpoints: upload, list (filter/sort), download, and link to records.

Raw files are encrypted at rest (see app/services/documents.py). Listing uses
Tier-0 metadata only; downloading and parsing go through the audited crypto
boundary. Conditions ↔ documents links form the traceable web the UI renders.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass, replace
from typing import Any, cast

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, extract, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    OFFSET_MAX,
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
    require_family_member,
    require_flag,
)
from app.models.audit import ActorType, AuditAction
from app.models.document import (
    Document,
    DocumentCollection,
    DocumentShareLink,
    DocumentType,
    ParseStatus,
    RecordDocumentLink,
    ScanStatus,
)
from app.models.embedding import DocumentChunk
from app.models.lab import ResultFlag
from app.models.measurement import MetricType
from app.models.record import MedicalRecord
from app.realtime import publish_change
from app.schemas import (
    CollectionDetailOut,
    CollectionOut,
    DocumentExtractOut,
    DocumentLabExtractOut,
    DocumentLinkCreate,
    DocumentOut,
    DocumentUpdate,
    ExtractedLabResult,
    ExtractedMeasurement,
    ExtractionNotReadyOut,
    ParserErrorOut,
    RecordDocumentsOut,
    ShareLinkCreate,
    ShareLinkOut,
)
from app.schemas.foreground import FOREGROUND_KDF_RESPONSES, FOREGROUND_ZIP_RESPONSES
from app.schemas.quota import QuotaRefusalOut
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.tno_metadata import (
    REDACTED_FILENAME,
    hydrate_document_names,
    is_tno_v3_family,
    open_tno_grant_cipher,
    persist_and_mask_document_names,
)
from app.services.cost_admission import admit_record_document_links
from app.services.document_preparation import (
    enqueue_document_parse,
    extraction_not_ready,
    stored_extraction_missing,
    wake_document_queue,
)
from app.services.documents import (
    MAX_UPLOAD_FILES,
    UploadedFile,
    load_llm_candidates,
    prepare_upload_isolated,
    prepared_upload_files,
    store_documents,
    upload_file_id,
)
from app.services.documents import (
    delete_document as delete_source_document,
)
from app.services.email import (
    EMAIL_WAIT_S,
    OUTWARD_SHARE_SUBJECT,
    capability_link,
    outward_share_intro,
    send_link_email,
)
from app.services.extract import CandidateResult
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.link_revoke import link_revoke_rights, may_revoke_link, require_link_revoker
from app.services.malware import MalwareScanner, get_scanner
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.outward import (
    retire_link_blobs,
    retire_sealed_for_sources,
    sealed_mint_required,
)
from app.services.parser_algorithms import review_candidates_isolated
from app.services.parser_client import preparation_reservation
from app.services.private_egress import (
    SourceRef,
    creation_private,
    lock_source_egress_families,
    require_processing_sources,
    require_public_sources,
    retire_source_egress,
    source_inherits_private,
    source_predicate,
)
from app.services.recent_auth import require_sharing_auth
from app.services.records import get_record_resource
from app.services.scan_gate import (
    effective_scan_status,
    require_collection_servable,
    require_servable,
)
from app.services.scan_state import initial_scan_status
from app.services.share_link import (
    collection_slices,
    create_link,
    iter_spooled,
    preflight_then_prepare,
    require_capability_release,
    zip_documents,
)
from app.services.upload_authority import (
    UploadAuthority as UploadAuthority,
)
from app.services.upload_authority import (
    recheck_upload_authority,
    release_upload_authority,
)
from app.tasks import TaskDispatcher, commit_and_run_followups, dispatch_document_parse
from parser_runner.contract import ParserCode, ParserFailure, UploadPart

router = APIRouter(prefix="/families/{family_id}", tags=["documents"])


async def _get_document(
    session: AsyncSession, family_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    document = await session.get(Document, document_id, populate_existing=True)
    if document is None or document.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    if document.filename_ciphertext and not await hydrate_document_names(
        session, family_id, [document]
    ):
        # One file, not a list that leaves it out: never answer with its stand-in name.
        raise PrivateSlotUnavailableError("this private file's name can't be opened")
    return document


async def _links_by_document(
    session: AsyncSession, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    if not document_ids:
        return {}
    rows = (
        await session.execute(
            select(RecordDocumentLink.document_id, RecordDocumentLink.record_id)
            .join(Document, Document.id == RecordDocumentLink.document_id)
            .where(
                RecordDocumentLink.document_id.in_(document_ids),
                # A link row only counts inside its target's own family.
                RecordDocumentLink.family_id == Document.family_id,
            )
        )
    ).all()
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    for doc_id, rec_id in rows:
        out.setdefault(doc_id, []).append(rec_id)
    return out


def _to_out(document: Document, linked: list[uuid.UUID]) -> DocumentOut:
    return DocumentOut(
        id=document.id,
        member_id=document.member_id,
        collection_id=document.collection_id,
        filename=document.filename,
        display_name=document.display_name,
        content_type=document.content_type,
        size_bytes=document.size_bytes,
        document_type=document.document_type,
        document_date=document.document_date,
        exclude_from_processing=document.exclude_from_processing,
        parse_status=document.parse_status,
        # A missing original is never "pending" to a client (nothing will scan it).
        scan_status=cast(
            ScanStatus, effective_scan_status(document.scan_status, document.file_available)
        ),
        file_available=document.file_available,
        extracted_count=document.extracted_count,
        extraction_reviewed_at=document.extraction_reviewed_at,
        extraction_review_method=(
            (document.extraction_review_method or "legacy_unknown")
            if document.extraction_reviewed_at is not None
            else None
        ),
        extraction_review_version=document.content_version,
        created_at=document.created_at,
        linked_record_ids=linked,
        tags=document.tags or [],
    )


# Upload-size guards live in one place now (reused by every import endpoint).
from app.api.uploads import read_capped as _read_capped  # noqa: E402
from app.api.uploads import reject_oversized_body as _reject_oversized_body  # noqa: E402


async def _ensure_parse_ticket_key(family_id: uuid.UUID, exclude_from_processing: bool) -> None:
    """Before ``store_documents`` seals a deferred-parse worker ticket (only when this request
    unlocked the family and the upload is not private): make sure a worker epoch key exists to
    seal to, re-syncing a stale one. Without it the ticket could be sealed to an expired epoch
    no worker opens, and the parse would later fail as ``ticket_unusable``; with it the upload
    fails now (``WorkerEpochUnavailable``), as every other ticket producer does."""
    if exclude_from_processing:
        return
    from app.security.grant_context import peek_vault_bundle_for_family
    from app.security.worker_ticket import ensure_sealing_key

    bundle = peek_vault_bundle_for_family(family_id)
    if bundle is None:
        return
    bundle.zeroize()
    await ensure_sealing_key()


@router.post(
    "/documents",
    response_description="Original create result or previously committed acknowledgement",
    response_model=list[DocumentOut],
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {
            "model": ParserErrorOut,
            "description": (
                "File or archive could not be read safely; includes zip_password_invalid."
            ),
        },
        413: {
            "model": ParserErrorOut | QuotaRefusalOut,
            "description": (
                "Aggregate upload or decoded size limit exceeded, or the family storage limit "
                "(storage_limit_reached)."
            ),
        },
        422: {
            "model": ParserErrorOut,
            "description": "Password required, incorrect non-ZIP password, or invalid form.",
        },
        503: {"model": ParserErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def upload_document(
    family_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    member_id: uuid.UUID = Form(...),
    document_type: DocumentType = Form(DocumentType.other),
    document_date: datetime.date | None = Form(None),
    exclude_from_processing: bool | None = Form(
        None, description="Keep private. Omitted: the family's 'Private by default' setting."
    ),
    password: str | None = Form(None),
    display_name: str | None = Form(
        None,
        max_length=400,  # documents.display_name is String(400)
        description="Optional friendly name; used only when the upload stores a single document.",
    ),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> list[DocumentOut]:
    """Store an uploaded file.

    If the file is password-protected (PDF / Office / encrypted zip) and no
    ``password`` is supplied, responds 422 ``"password_required"`` so the client
    can prompt. A wrong non-ZIP password returns 422 ``"password_incorrect"``;
    a wrong ZIP password returns 400 ``zip_password_invalid``. The password
    decrypts the file once and is NOT stored — only the decrypted content is kept
    (encrypted at rest under the family key). A ``.zip`` is unpacked into one
    document per file.
    """
    # A blank field means "no custom name"; a bad one is refused before the file is read.
    custom_name: str | None = None
    if display_name is not None and display_name.strip():
        try:
            custom_name = DocumentUpdate.validate_display_name(display_name)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
        if len(custom_name) > 400:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Use a name of 400 characters or fewer.",
            )
    with session.no_autoflush:
        await get_member(session, family_id, member_id)

    authority = await release_upload_authority(
        session, request, current, family_id=family_id, member_id=member_id
    )
    settings = get_settings()
    async with preparation_reservation(family_id, 1) as parser_reservation:
        cap = parser_reservation.header.limits.input_file_bytes
        try:
            _reject_oversized_body(request, cap)
            data = await _read_capped(file, cap)
        except HTTPException as exc:
            if exc.status_code == 413:
                raise ParserFailure(ParserCode.input_limit_exceeded) from None
            raise
        if not data:
            raise HTTPException(400, "empty file")
        sources = (
            UploadPart(
                data,
                file.content_type or "application/octet-stream",
                file.filename or "document",
                password or None,
            ),
        )
        prepared = await prepare_upload_isolated(
            sources, family_id=family_id, reservation=parser_reservation
        )
        files = prepared_upload_files(prepared, sources)

    # The receipt INSERT takes a user FK lock. Take the family lock first.
    await lock_source_egress_families(session, family_id=family_id, sources=())
    current = await recheck_upload_authority(session, request, authority)
    # A form's retry after a lost response answers with what the first attempt
    # stored, instead of a second encrypted copy, a second parse and a second scan job.
    # Nothing above commits (the scan runs after the store now), so a refused attempt rolls
    # its reservation back. Still before the storage quota, which the first attempt's own
    # bytes may now fill.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("document", family_id),
        # The receipt names only the first file: with several, the others may still be stored.
        resource=Document if len(files) == 1 else None,
        subject={Document.member_id: member_id},
    )
    if isinstance(reservation, Replayed):
        return await _replayed_upload(session, family_id, reservation.resource_id, files)

    # Storage admission (actual bytes) happens inside store_documents.
    # An upload that doesn't say starts as the family's "Private by default" says, as
    # records and supplements do; the phone apps send no flag.
    private = await creation_private(session, family_id=family_id, explicit=exclude_from_processing)
    scan_status = initial_scan_status(settings)
    await _ensure_parse_ticket_key(family_id, private)
    documents = await store_documents(
        session,
        family_id=family_id,
        member_id=member_id,
        files=files,
        document_type=document_type,
        document_date=document_date,
        exclude_from_processing=private,
        principal=current.principal,
        scan_status=scan_status,
    )
    if reservation is not None:
        reservation.resource_id = documents[0].id
    if custom_name and len(documents) == 1:
        if documents[0].filename_ciphertext:
            tc = await open_tno_grant_cipher(session, family_id)
            try:
                await persist_and_mask_document_names(
                    session,
                    tc,
                    documents[0],
                    filename=documents[0].filename,
                    display_name=custom_name,
                )
            finally:
                tc.close()
        else:
            documents[0].display_name = custom_name
    await _dispatch_stored(session, dispatcher, scanner, documents, scan_status, private)
    # Commit before announcing, so any client that refetches sees the new rows.
    await commit_and_run_followups(session)
    await publish_change(redis, family_id, "documents")
    return [_to_out(d, []) for d in documents]


async def _dispatch_stored(
    session: AsyncSession,
    dispatcher: TaskDispatcher,
    scanner: MalwareScanner,
    documents: list[Document],
    scan_status: ScanStatus,
    exclude_from_processing: bool,
) -> None:
    """A pending file goes to the background scan, which hands a clean one to the parser;
    with no scanner configured it is parsed at once, as before."""
    for document in documents:
        if scan_status is ScanStatus.pending:
            await dispatcher.scan_file(session, "document", document.id, scanner=scanner)
        elif not exclude_from_processing:
            await dispatch_document_parse(dispatcher, session, document)


UPLOAD_CHANGED = (
    "This upload was already saved, and its files are not the same now. Check your documents "
    "before you upload again."
)


async def _replayed_upload(
    session: AsyncSession, family_id: uuid.UUID, first_id: uuid.UUID, files: list[UploadedFile]
) -> list[DocumentOut]:
    """Every document one keyed upload stored. A .zip is N of them, and the receipt holds only
    the first one's id, which gives the others (``upload_file_id``).

    ``files`` is what the retry sent. When the stored documents are not exactly those files, by
    name and size, the answer is 409: a changed or added file is never reported as saved. A
    file deleted since cannot be told from an added one, so it is refused too."""
    await _get_document(session, family_id, first_id)
    ids = [upload_file_id(first_id, i) for i in range(MAX_UPLOAD_FILES)]
    documents = list(
        (
            await session.execute(
                select(Document).where(Document.family_id == family_id, Document.id.in_(ids))
            )
        ).scalars()
    )
    await hydrate_document_names(session, family_id, documents)
    sent = dict(zip(ids, files, strict=False))
    if {d.id for d in documents} != sent.keys() or any(
        # A name this device can't open (a private file) keeps its stand-in.
        d.filename not in (sent[d.id].filename, REDACTED_FILENAME)
        # A blocked file's bytes are deleted and its size set to 0.
        or (d.scan_status is not ScanStatus.blocked and d.size_bytes != len(sent[d.id].data))
        for d in documents
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, UPLOAD_CHANGED)
    documents.sort(key=lambda d: (d.filename, d.id))
    links = await _links_by_document(session, [d.id for d in documents])
    return [_to_out(d, links.get(d.id, [])) for d in documents]


@router.post(
    "/collections",
    response_description="Original create result or previously committed acknowledgement",
    response_model=CollectionDetailOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {
            "model": ParserErrorOut,
            "description": (
                "File or archive could not be read safely; includes zip_password_invalid."
            ),
        },
        413: {
            "model": ParserErrorOut | QuotaRefusalOut,
            "description": (
                "Aggregate upload or decoded size limit exceeded, or the family storage limit "
                "(storage_limit_reached)."
            ),
        },
        422: {
            "model": ParserErrorOut,
            "description": "Password required, incorrect non-ZIP password, or invalid form.",
        },
        503: {"model": ParserErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def upload_collection(
    family_id: uuid.UUID,
    request: Request,
    files: list[UploadFile] = File(...),
    member_id: uuid.UUID = Form(...),
    name: str = Form(..., max_length=400),  # collections.name is String(400)
    document_type: DocumentType = Form(DocumentType.imaging),
    collection_date: datetime.date | None = Form(None),
    exclude_from_processing: bool | None = Form(
        None, description="Keep private. Omitted: the family's 'Private by default' setting."
    ),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> CollectionDetailOut:
    """Upload a *group* of files as one collection — e.g. a folder or zip of DICOM
    slices from a single scan ("study").

    Accepts either many files (a folder picker sends each file) or a single
    ``.zip`` (unpacked into the collection). Each file is encrypted at rest like
    any document; they're tied together by ``collection_id`` so they list and view
    as one study. Password-protected archives aren't supported here — use the
    single-document upload for those.
    """
    with session.no_autoflush:
        await get_member(session, family_id, member_id)

    authority = await release_upload_authority(
        session, request, current, family_id=family_id, member_id=member_id
    )
    settings = get_settings()
    nonempty = [file for file in files if file.size != 0]
    if not nonempty:
        raise HTTPException(400, "no files to store")
    if len(nonempty) > min(settings.max_zip_files, 200):
        raise ParserFailure(ParserCode.input_limit_exceeded)
    async with preparation_reservation(family_id, len(nonempty)) as parser_reservation:
        limits = parser_reservation.header.limits
        try:
            _reject_oversized_body(request, limits.input_total_bytes)
        except HTTPException as exc:
            if exc.status_code == 413:
                raise ParserFailure(ParserCode.input_limit_exceeded) from None
            raise
        source_parts: list[UploadPart] = []
        used = 0
        for file in nonempty:
            try:
                data = await _read_capped(
                    file, min(limits.input_file_bytes, limits.input_total_bytes - used)
                )
            except HTTPException as exc:
                if exc.status_code == 413:
                    raise ParserFailure(ParserCode.input_limit_exceeded) from None
                raise
            if not data:
                raise HTTPException(400, "empty file")
            used += len(data)
            source_parts.append(
                UploadPart(
                    data, file.content_type or "application/octet-stream", file.filename or "file"
                )
            )
        sources = tuple(source_parts)
        prepared = await prepare_upload_isolated(
            sources, family_id=family_id, reservation=parser_reservation
        )
        uploaded = prepared_upload_files(prepared, sources)
    # Drop non-image index files that ride along in scan folders/CDs (notably the
    # DICOMDIR index — it has no pixel data, so it's not a viewable slice).
    uploaded = [f for f in uploaded if not _is_non_image_sidecar(f.filename)]
    if not uploaded:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "no files to store")

    await lock_source_egress_families(session, family_id=family_id, sources=())
    current = await recheck_upload_authority(session, request, authority)
    # A retry after a lost answer replays the stored collection — never a
    # second set of encrypted slices, scan jobs or quota charge. After the family lock (the
    # receipt INSERT takes a user FK lock), before the quota the first attempt may now fill.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("collection", family_id),
        subject={DocumentCollection.member_id: member_id},
    )
    if isinstance(reservation, Replayed):
        result = await _collection_detail(session, family_id, reservation.resource_id)
        await session.commit()
        return result
    # Storage admission (actual bytes) happens inside store_documents; refusing
    # there rolls the collection row back with everything else.

    collection = DocumentCollection(
        family_id=family_id,
        member_id=member_id,
        name=name.strip() or "Untitled collection",
        document_type=document_type,
        collection_date=collection_date,
    )
    session.add(collection)
    await session.flush()  # assign collection.id

    # An upload that doesn't say starts as the family's "Private by default" says, as
    # records and supplements do; the phone apps send no flag.
    private = await creation_private(session, family_id=family_id, explicit=exclude_from_processing)
    scan_status = initial_scan_status(settings)
    await _ensure_parse_ticket_key(family_id, private)
    documents = await store_documents(
        session,
        family_id=family_id,
        member_id=member_id,
        files=uploaded,
        document_type=document_type,
        document_date=collection_date,
        exclude_from_processing=private,
        principal=current.principal,
        scan_status=scan_status,
        collection_id=collection.id,
    )
    if reservation is not None:
        reservation.resource_id = collection.id
    await _dispatch_stored(session, dispatcher, scanner, documents, scan_status, private)
    await commit_and_run_followups(session)
    await publish_change(redis, family_id, "documents")
    return _collection_out(collection, len(documents), [_to_out(d, []) for d in documents])


# Index/sidecar files bundled in DICOM folders/CDs that aren't viewable images.
_NON_IMAGE_SIDECARS = {"dicomdir", "lockfile", "readme", "readme.txt", "version", "index.htm"}


def _is_non_image_sidecar(filename: str) -> bool:
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base.lower() in _NON_IMAGE_SIDECARS


async def _links_by_collection(
    session: AsyncSession, collection_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """collection_id -> linked record ids (collection-level RecordDocumentLink)."""
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    if not collection_ids:
        return out
    rows = (
        await session.execute(
            select(RecordDocumentLink.collection_id, RecordDocumentLink.record_id)
            .join(DocumentCollection, DocumentCollection.id == RecordDocumentLink.collection_id)
            .where(
                RecordDocumentLink.collection_id.in_(collection_ids),
                # A link row only counts inside its target's own family.
                RecordDocumentLink.family_id == DocumentCollection.family_id,
            )
        )
    ).all()
    for cid, rid in rows:
        out.setdefault(cid, []).append(rid)
    return out


def _collection_out(
    collection: DocumentCollection,
    count: int,
    documents: list[DocumentOut] | None = None,
    linked: list[uuid.UUID] | None = None,
) -> CollectionDetailOut:
    return CollectionDetailOut(
        id=collection.id,
        member_id=collection.member_id,
        name=collection.name,
        document_type=collection.document_type,
        collection_date=collection.collection_date,
        document_count=count,
        size_bytes=sum(d.size_bytes for d in (documents or [])),
        created_at=collection.created_at,
        documents=documents or [],
        linked_record_ids=linked or [],
    )


@router.get("/collections", response_model=list[CollectionOut])
async def list_collections(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[CollectionOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(DocumentCollection).where(DocumentCollection.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(DocumentCollection.member_id == member_id)
    stmt = stmt.order_by(
        DocumentCollection.collection_date.desc().nullslast(),
        DocumentCollection.created_at.desc(),
    )
    return await _collection_summaries(session, list((await session.execute(stmt)).scalars()))


async def _collection_summaries(
    session: AsyncSession, collections: list[DocumentCollection]
) -> list[CollectionOut]:
    """List rows for these collections: grouped file counts/sizes and record links."""
    counts: dict[uuid.UUID, int] = {}
    sizes: dict[uuid.UUID, int] = {}
    if collections:
        rows = (
            await session.execute(
                select(
                    Document.collection_id,
                    func.count(),
                    func.coalesce(func.sum(Document.size_bytes), 0),
                )
                .where(Document.collection_id.in_([c.id for c in collections]))
                .group_by(Document.collection_id)
            )
        ).all()
        counts = {cid: int(n) for cid, n, _ in rows if cid is not None}
        sizes = {cid: int(total) for cid, _, total in rows if cid is not None}
    clinks = await _links_by_collection(session, [c.id for c in collections])
    return [
        CollectionOut(
            id=c.id,
            member_id=c.member_id,
            name=c.name,
            document_type=c.document_type,
            collection_date=c.collection_date,
            document_count=int(counts.get(c.id, 0)),
            size_bytes=int(sizes.get(c.id, 0)),
            created_at=c.created_at,
            linked_record_ids=clinks.get(c.id, []),
        )
        for c in collections
    ]


@router.get("/collections/{collection_id}", response_model=CollectionDetailOut)
async def get_collection(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> CollectionDetailOut:
    return await _collection_detail(session, family_id, collection_id)


async def _collection_detail(
    session: AsyncSession, family_id: uuid.UUID, collection_id: uuid.UUID
) -> CollectionDetailOut:
    """The full collection read, family-scoped: GET and a keyed upload's replay share it."""
    collection = await session.get(DocumentCollection, collection_id, populate_existing=True)
    if collection is None or collection.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "collection not found")
    docs = list(
        (
            await session.execute(
                select(Document)
                .where(Document.collection_id == collection_id)
                .order_by(Document.filename.asc(), Document.created_at.asc())
            )
        ).scalars()
    )
    if docs:
        docs = await hydrate_document_names(session, family_id, docs)
        docs.sort(key=lambda d: (d.filename, d.created_at))
    links = await _links_by_document(session, [d.id for d in docs])
    clinks = await _links_by_collection(session, [collection_id])
    return _collection_out(
        collection,
        len(docs),
        [_to_out(d, links.get(d.id, [])) for d in docs],
        clinks.get(collection_id, []),
    )


@router.get("/collections/{collection_id}/download", responses=FOREGROUND_ZIP_RESPONSES)
async def download_collection(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Download the whole collection as a .zip of its (decrypted) files. Opens the
    crypto boundary once and decrypts every file under it (one audited unwrap)."""
    collection = await session.get(DocumentCollection, collection_id)
    if collection is None or collection.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "collection not found")
    # Metadata only — the encrypted blobs are fetched one slice at a time inside
    # zip_documents, so peak memory is ~one slice, not the whole study.
    rows = await collection_slices(session, collection_id, family_id=family_id)
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "collection is empty")
    # The whole study or nothing while a slice awaits its scan; blocked slices are
    # left out (zip_documents skips them).
    require_collection_servable(scan for _, _, scan in rows)
    docs = [(doc_id, filename) for doc_id, filename, _ in rows]

    spool = await zip_documents(session, family_id, current.principal, docs)

    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.document_read,
        family_id=family_id,
        resource=str(collection_id),
    )
    await commit_and_run_followups(session)
    from app.services.file_safety import ZIP_SAFETY, file_response_headers

    return StreamingResponse(
        iter_spooled(spool),
        media_type="application/zip",
        headers=file_response_headers(collection_id, ZIP_SAFETY, download=True),
        background=BackgroundTask(spool.close),
    )


@router.delete("/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_collection(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    delete_documents: bool = Query(
        default=True, description="Also delete the files (default); false just ungroups them."
    ),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys stored documents are never deleted (428 ``vault_locked``);
    # only ungrouping them (Tier-0) stays possible.
    if delete_documents:
        await require_keys_to_replace(session, family_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    collection = await session.get(DocumentCollection, collection_id)
    if collection is None or collection.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "collection not found")
    await _retain_private_documents(session, family_id, collection_id=collection_id)
    docs = list(
        (
            await session.execute(select(Document).where(Document.collection_id == collection_id))
        ).scalars()
    )
    for d in docs:
        if delete_documents:
            await delete_source_document(session, d)
        else:
            d.collection_id = None
    await retire_sealed_for_sources(
        session,
        family_id=family_id,
        refs=[SourceRef("document_collections", collection.id, collection.member_id)],
    )
    await session.delete(collection)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.document_delete,
        family_id=family_id,
        resource=str(collection_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "documents")


@router.get("/documents", response_model=list[DocumentOut])
async def list_documents(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    document_type: DocumentType | None = Query(default=None),
    year: int | None = Query(default=None),
    record_id: uuid.UUID | None = Query(
        default=None, description="Only docs linked to this record."
    ),
    collection_id: uuid.UUID | None = Query(
        default=None, description="Only docs in this collection."
    ),
    ungrouped: bool = Query(default=False, description="Only loose docs (not in any collection)."),
    sort: str = Query(default="newest", pattern="^(newest|oldest)$"),
    sort_by: str = Query(
        default="document_date",
        pattern="^(document_date|uploaded)$",
        description="Sort dimension: the document's own date, or when it was uploaded.",
    ),
    limit: int = Query(
        # Safety cap so a decades-long / imaging-heavy family (DICOM = one doc per slice) can't
        # serialize an unbounded metadata list. 2000 covers the overwhelming majority; a caller
        # that needs more paginates via offset. Proper list virtualization is a follow-up.
        default=2000,
        ge=1,
        le=100000,
        description="Cap rows returned (use with offset to page).",
    ),
    offset: int | None = Query(
        default=None, ge=0, le=OFFSET_MAX, description="Skip rows (use with limit)."
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[DocumentOut]:
    return await read_documents(
        family_id=family_id,
        member_id=member_id,
        document_type=document_type,
        year=year,
        record_id=record_id,
        collection_id=collection_id,
        ungrouped=ungrouped,
        sort=sort,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        session=session,
    )


async def read_documents(
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    document_type: DocumentType | None,
    year: int | None,
    record_id: uuid.UUID | None,
    collection_id: uuid.UUID | None,
    ungrouped: bool,
    sort: str,
    sort_by: str,
    limit: int,
    offset: int | None,
    session: AsyncSession,
    exclude_private: bool = False,
    document_id: uuid.UUID | None = None,
) -> list[DocumentOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(Document).where(Document.family_id == family_id)
    if exclude_private:
        # Egress readers (the PAT API, the MCP connector): a file the malware scan removed is a
        # tombstone, not one of the patient's documents. A pending file keeps its metadata row.
        stmt = stmt.where(
            source_predicate("documents", family_id=family_id, check_scan=False),
            Document.scan_status != ScanStatus.blocked,
        )
    if document_id is not None:
        stmt = stmt.where(Document.id == document_id)
    if member_id is not None:
        stmt = stmt.where(Document.member_id == member_id)
    if document_type is not None:
        stmt = stmt.where(Document.document_type == document_type)
    if year is not None:
        # Undated docs have no year to match; excluding them would hide freshly-uploaded
        # documents (the "date on the document" field is optional at upload), so they'd
        # silently vanish under the default year filter. Keep them visible alongside the
        # selected year — they're "unfiled" and need a date, not to disappear.
        stmt = stmt.where(
            or_(
                extract("year", Document.document_date) == year,
                Document.document_date.is_(None),
            )
        )
    if collection_id is not None:
        stmt = stmt.where(Document.collection_id == collection_id)
    if ungrouped:
        stmt = stmt.where(Document.collection_id.is_(None))
    if record_id is not None:
        linked_docs = select(RecordDocumentLink.document_id).where(
            RecordDocumentLink.record_id == record_id,
            RecordDocumentLink.document_id.isnot(None),
        )
        stmt = stmt.where(Document.id.in_(linked_docs))

    if sort_by == "uploaded":
        order = Document.created_at.desc() if sort == "newest" else Document.created_at.asc()
        stmt = stmt.order_by(order)
    else:
        # Undated docs sort last (nullslast) instead of floating to the top.
        col = Document.document_date
        order = col.desc().nullslast() if sort == "newest" else col.asc().nullslast()
        stmt = stmt.order_by(order, Document.created_at.desc())

    # Stable secondary key so offset paging can't skip/repeat rows sharing a date.
    stmt = stmt.order_by(Document.id)
    if offset is not None:
        stmt = stmt.offset(offset)
    stmt = stmt.limit(limit)

    documents = list((await session.execute(stmt)).scalars())
    if documents:
        documents = await hydrate_document_names(session, family_id, documents)
    links = await _links_by_document(session, [d.id for d in documents])
    return [_to_out(d, links.get(d.id, [])) for d in documents]


@router.get("/documents/{document_id}", response_model=DocumentOut)
async def get_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> DocumentOut:
    document = await _get_document(session, family_id, document_id)
    links = await _links_by_document(session, [document.id])
    return _to_out(document, links.get(document.id, []))


@router.patch(
    "/documents/{document_id}",
    response_model=DocumentOut,
    responses={
        409: {"description": "Review requires an upgraded client or a refreshed document version"},
        422: {
            "description": "Invalid document metadata or review version",
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
            },
        },
    },
)
async def update_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    req: DocumentUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> DocumentOut:
    """Edit a document's Tier-0 metadata; only provided fields change."""
    await lock_source_egress_families(session, family_id=family_id, sources=())
    document = await _get_document(session, family_id, document_id)
    with session.no_autoflush:
        await session.refresh(document)
    if document.filename_ciphertext:
        await hydrate_document_names(session, family_id, [document])
    if req.extraction_reviewed is True:
        if req.review_version is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail={
                    "code": "review_upgrade_required",
                    "message": "Update the app, then mark review complete.",
                },
            )
        if (
            document.parse_status not in (ParseStatus.parsed, ParseStatus.skipped)
            or document.content_version != req.review_version
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail={
                    "code": "document_review_changed",
                    "message": "This document changed. Refresh suggestions and review it again.",
                },
            )
        if (
            document.extraction_reviewed_at is None
            or document.extraction_review_method != "explicit"
        ):
            document.extraction_reviewed_at = datetime.datetime.now(datetime.UTC)
        document.extraction_review_method = "explicit"
    elif req.extraction_reviewed is False:
        document.extraction_reviewed_at = None
        document.extraction_review_method = None
    data = req.model_dump(exclude_unset=True)
    orig_fname = document.filename
    orig_display = document.display_name
    prev_private = bool(document.exclude_from_processing)
    privacy_toggled = False
    if "exclude_from_processing" in data and data["exclude_from_processing"] is not None:
        new_priv = bool(data["exclude_from_processing"])
        if prev_private and not new_priv:
            new_priv = True
            privacy_toggled = False
        else:
            privacy_toggled = new_priv != prev_private
        document.exclude_from_processing = new_priv
    for field in ("document_date", "document_type", "display_name"):
        if field in data:
            setattr(document, field, data[field])
    target_display = data["display_name"] if "display_name" in data else orig_display
    if privacy_toggled:
        new_priv = bool(document.exclude_from_processing)
        if (
            document.wrapped_file_dek
            or document.filename_ciphertext
            or await is_tno_v3_family(session, family_id)
        ):
            with session.no_autoflush:
                await session.refresh(
                    document,
                    [
                        "text_ciphertext",
                        "extraction_metadata_ciphertext",
                        "llm_candidates_ciphertext",
                    ],
                )
            tc = await open_tno_grant_cipher(session, family_id)
            try:
                if document.wrapped_file_dek:
                    document.wrapped_file_dek = tc.rewrap_file_dek(
                        document.wrapped_file_dek, doc_id=document.id, private=new_priv
                    )
                await persist_and_mask_document_names(
                    session, tc, document, filename=orig_fname, display_name=target_display
                )
                if document.text_ciphertext is not None:
                    pt_text = tc.decrypt(
                        document.text_ciphertext, context=document.aad_context("text_ciphertext")
                    )
                    document.text_ciphertext = tc.encrypt(
                        pt_text, context=document.aad_context("text_ciphertext"), private=new_priv
                    )
                if document.extraction_metadata_ciphertext is not None:
                    pt_meta = tc.decrypt(
                        document.extraction_metadata_ciphertext,
                        context=document.aad_context("extraction_metadata_ciphertext"),
                    )
                    document.extraction_metadata_ciphertext = tc.encrypt(
                        pt_meta,
                        context=document.aad_context("extraction_metadata_ciphertext"),
                        private=new_priv,
                    )
                if document.llm_candidates_ciphertext is not None:
                    pt_llm = tc.decrypt(
                        document.llm_candidates_ciphertext,
                        context=document.aad_context("llm_candidates_ciphertext"),
                    )
                    document.llm_candidates_ciphertext = tc.encrypt(
                        pt_llm,
                        context=document.aad_context("llm_candidates_ciphertext"),
                        private=new_priv,
                    )
            finally:
                tc.close()
        if new_priv:
            await session.flush()
            await retire_source_egress(
                session,
                family_id=family_id,
                source=SourceRef("documents", document.id, document.member_id),
            )
            await session.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document.id)
            )
    elif "display_name" in data and document.filename_ciphertext:
        tc = await open_tno_grant_cipher(session, family_id)
        try:
            await persist_and_mask_document_names(
                session, tc, document, filename=orig_fname, display_name=data["display_name"]
            )
        finally:
            tc.close()
    if data.get("tags") is not None:
        # Normalise: trim, drop empties, dedupe (case-insensitive, keep first casing), cap.
        seen: dict[str, str] = {}
        for raw in data["tags"]:
            t = str(raw).strip()[:40]
            if t and t.lower() not in seen:
                seen[t.lower()] = t
        document.tags = list(seen.values())[:20]
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.document_update,
        family_id=family_id,
        resource=str(document.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "documents")
    links = await _links_by_document(session, [document.id])
    return _to_out(document, links.get(document.id, []))


@router.get(
    "/documents/{document_id}/content",
    responses={
        409: {
            "description": (
                "image_metadata_unremovable: with for_sharing, a photo whose location and "
                "camera details could not be removed."
            )
        }
    },
)
async def download_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    for_sharing: bool = Query(
        default=False,
        description=(
            "The bytes a sealed share link may carry: a photo without its location and camera "
            "details. The device asks for these before it seals a file for someone else."
        ),
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> Response:
    document = await _get_document(session, family_id, document_id)
    from app.services.file_safety import file_response_headers
    from app.services.file_snapshot import capture_servable_file, decrypt_file_snapshot

    # Reading a sealed file name added its audit row; the capture takes no pending state.
    await session.flush()
    snapshot = await capture_servable_file(
        session, family_id=document.family_id, file_id=document.id, kind="document"
    )
    served = await decrypt_file_snapshot(session, snapshot, current.principal)
    await commit_and_run_followups(session)
    if for_sharing:
        from app.services.image_sanitize import (
            IMAGE_METADATA_UNREMOVABLE,
            ImageNotCleanable,
            clean_image_for_egress,
        )

        # After the commit, so the sandbox never decodes under a lock. A photo that cannot be
        # cleaned is refused, never handed over with its metadata. A device reads a collection
        # file by file, so one busy moment waits instead of failing the whole link.
        try:
            served = replace(
                served,
                data=await clean_image_for_egress(served.data, family_id=family_id, wait=True),
            )
        except ImageNotCleanable as exc:
            if exc.failure is not None:
                raise exc.failure from None
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": IMAGE_METADATA_UNREMOVABLE,
                    "message": (
                        "This photo can't be shared by link, because its location and camera "
                        "details couldn't be removed."
                    ),
                },
            ) from None
    return Response(
        content=served.data,
        media_type=served.safety.content_type,
        headers=file_response_headers(document_id, served.safety, download=True),
    )


#: A stored second-reader candidate outlives the enum it was written against (a reparse is not
#: forced when MetricType changes), so filter before constructing MetricType — an unknown value
#: must drop that one row, never 500 the whole review.
_VALID_METRICS = {m.value for m in MetricType}


@dataclass(frozen=True)
class _ReviewSnapshot:
    document_id: uuid.UUID
    member_id: uuid.UUID
    revision: Any
    review_version: int
    private: bool
    text: str
    llm_payload: bytes | None
    document_date: datetime.date | None


async def _require_document_processing(
    session: AsyncSession,
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    current: CurrentUser,
) -> Document:
    from app.deps import require_locked_family_access

    await lock_source_egress_families(session, family_id=family_id, sources=())
    await require_locked_family_access(family_id, current, session)
    document = await _get_document(session, family_id, document_id)
    with session.no_autoflush:
        await session.refresh(document)
    require_servable(document.scan_status, file_available=document.file_available)
    await require_processing_sources(
        session,
        family_id=family_id,
        sources=(SourceRef("documents", document_id, document.member_id),),
        member_ids=frozenset({document.member_id}),
    )
    return document


async def _read_review_snapshot(
    session: AsyncSession,
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    current: CurrentUser,
) -> _ReviewSnapshot:
    """Stored extraction only: never the original file, a parser, OCR or a queue.
    Scan, privacy and processing authority are decided first; missing text then refuses
    with ``extraction_not_ready`` before the family cipher opens."""
    from app.services.file_scan import _scan_revision

    document = await _require_document_processing(session, family_id, document_id, current)
    revision = await _scan_revision(session, "document", document_id)
    review_version = document.content_version
    text = ""
    llm_payload: bytes | None = None
    if not document.exclude_from_processing:
        stored, llm_blob, review_version, parse_status, metadata = (
            await session.execute(
                select(
                    Document.text_ciphertext,
                    Document.llm_candidates_ciphertext,
                    Document.content_version,
                    Document.parse_status,
                    Document.extraction_metadata_ciphertext,
                ).where(Document.id == document_id, Document.family_id == family_id)
            )
        ).one()
        if stored_extraction_missing(stored, parse_status, metadata):
            raise extraction_not_ready()
        if stored is not None:
            async with open_family_cipher(
                session,
                family_id,
                current.principal,
                reason="review extracted document",
                for_write=False,
            ) as cipher:
                text = cipher.decrypt_str(stored, context=document.aad_context("text_ciphertext"))
                llm_payload = load_llm_candidates(
                    llm_blob, cipher, document.aad_context("llm_candidates_ciphertext")
                )
            # Opening the review reads the document's extracted content: audited again, as it
            # was before the review moved to stored text. Identity only.
            await record_audit(
                session,
                actor_type=current.principal.actor_type,
                actor_id=current.principal.actor_id,
                action=AuditAction.document_read,
                family_id=family_id,
                resource=str(document_id),
            )
    snapshot = _ReviewSnapshot(
        document_id,
        document.member_id,
        revision,
        review_version,
        document.exclude_from_processing,
        text,
        llm_payload,
        document.document_date,
    )
    await session.commit()
    return snapshot


#: An available but empty stored extraction has no candidates; the runner is not asked.
_NO_CANDIDATES = CandidateResult((), (), None)


async def _recheck_review_snapshot(
    session: AsyncSession,
    family_id: uuid.UUID,
    snapshot: _ReviewSnapshot,
    current: CurrentUser,
) -> None:
    from app.services.file_scan import _scan_revision

    await _require_document_processing(session, family_id, snapshot.document_id, current)
    if await _scan_revision(session, "document", snapshot.document_id) != snapshot.revision:
        raise HTTPException(409, "The document changed. Please open it again.")


@router.post(
    "/documents/{document_id}/extract",
    response_model=DocumentExtractOut,
    responses={
        404: {"description": "Document or source unavailable."},
        409: {
            "model": ExtractionNotReadyOut | ParserErrorOut,
            "description": "Stored extraction is not ready, private source or changed review.",
        },
        400: {"model": ParserErrorOut, "description": "Document processing request refused."},
        413: {"model": ParserErrorOut, "description": "Document processing limit exceeded."},
        422: {"description": "Request validation failed."},
        503: {"model": ParserErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def extract_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    # The caller's date-format preference, so ambiguous dates (05/06) parse the user's way.
    date_format: str | None = None,
    # require_family_access is deliberate: a decrypt-and-preview POST that creates
    # nothing — viewer-reachable, like the document download itself.
    _flag: CurrentUser = Depends(require_flag("lab_extraction", action=PolicyAction("read"))),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> DocumentExtractOut:
    """Pull text + candidate measurements out of a document for review. Reads nothing
    that excludes processing; creates nothing — the client confirms what to save.

    Reads only the text the parser already stored (`text_ciphertext`, incl. OCR): opening
    the review never re-OCRs. A document with no stored text answers 409
    ``extraction_not_ready``; the client prepares it explicitly through ``/reparse``."""
    snapshot = await _read_review_snapshot(session, family_id, document_id, current)
    text = snapshot.text
    day_first = (date_format or "").lower() != "mdy"
    # The regexes run fresh on every open (cheap, deterministic); the second reader's half was
    # computed once during the async parse. Merging here — rather than storing the merged
    # result — means a regex improvement takes effect on already-parsed documents immediately.
    result = (
        await review_candidates_isolated(
            text, snapshot.llm_payload, family_id=family_id, day_first=day_first
        )
        if text or snapshot.llm_payload is not None
        else _NO_CANDIDATES
    )
    await _recheck_review_snapshot(session, family_id, snapshot, current)
    merged = result.measurements
    candidates = [
        ExtractedMeasurement(
            metric_type=MetricType(c.metric_type),
            value=c.value,
            value2=c.value2,
            unit=c.unit,
            label=c.label,
            context=c.context,
            measured_at=c.measured_at,
            qualifier=c.qualifier,
            source=c.source,
            confidence=c.confidence,
            conflict=c.conflict,
        )
        for c in merged
        if c.metric_type in _VALID_METRICS
    ]
    return DocumentExtractOut(
        member_id=snapshot.member_id,
        text_preview=text[:4000],
        candidates=candidates,
        extraction_review_version=snapshot.review_version,
    )


@router.post(
    "/documents/{document_id}/lab-extract",
    response_model=DocumentLabExtractOut,
    responses={
        404: {"description": "Document or source unavailable."},
        409: {
            "model": ExtractionNotReadyOut | ParserErrorOut,
            "description": "Stored extraction is not ready, private source or changed review.",
        },
        400: {"model": ParserErrorOut, "description": "Document processing request refused."},
        413: {"model": ParserErrorOut, "description": "Document processing limit exceeded."},
        422: {"description": "Request validation failed."},
        503: {"model": ParserErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def lab_extract_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    date_format: str | None = None,
    # Same viewer-reachable, creates-nothing preview as the measurement extractor: the
    # confirmed panel is created via POST .../lab-panels (require_family_member).
    _flag: CurrentUser = Depends(require_flag("lab_extraction", action=PolicyAction("read"))),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> DocumentLabExtractOut:
    """Pull candidate LAB ANALYTES out of a lab report for review (analyte + value + the
    lab's printed reference range), for saving as ONE lab panel. Reuses the already-extracted
    text (no re-OCR); creates nothing. Import via ``POST .../lab-panels`` with ``document_id``
    set (links the panel to its source report). Private sources refuse before extraction;
    a document with no stored text answers 409 ``extraction_not_ready``."""
    from app.services import lab_catalog

    snapshot = await _read_review_snapshot(session, family_id, document_id, current)
    text = snapshot.text
    day_first = (date_format or "").lower() != "mdy"
    # Merge for the PROVENANCE (agreement + conflict annotations on the regex rows), then drop
    # rows only the second reader saw. The measurement reviewer can default an LLM-only row to
    # excluded per-row; the lab dialog seeds a panel with no per-row include control, so such a
    # row would arrive pre-filled and be saved by default — an unconfirmed AI reading written
    # without anyone opting in. Until that dialog grows the same opt-in, they stay out.
    # (Tracked as an issue.)
    result = (
        await review_candidates_isolated(
            text, snapshot.llm_payload, family_id=family_id, day_first=day_first
        )
        if text or snapshot.llm_payload is not None
        else _NO_CANDIDATES
    )
    await _recheck_review_snapshot(session, family_id, snapshot, current)
    found = [c for c in result.labs if c.source != "llm"]
    candidates = [
        ExtractedLabResult(
            analyte=c.analyte,
            analyte_label=c.analyte_label,
            value=c.value,
            value_text=c.value_text,
            unit=c.unit,
            ref_low=c.ref_low,
            ref_high=c.ref_high,
            ref_text=c.ref_text,
            report_flag=ResultFlag(c.report_flag) if c.report_flag else None,
            range_unread=c.range_unread,
            label=c.label,
            context=c.context,
            source=c.source,
            confidence=c.confidence,
            conflict=c.conflict,
        )
        for c in found
    ]
    # A single collection date for the whole panel: the first one read from the text, else the
    # document's own stored date, else unknown (the review form then asks for it).
    stored = snapshot.document_date.isoformat() if snapshot.document_date else None
    collected = next((c.collected_on for c in found if c.collected_on), stored)
    return DocumentLabExtractOut(
        member_id=snapshot.member_id,
        text_preview=text[:4000],
        panel_type_guess=lab_catalog.guess_panel_type([c.analyte for c in found]),
        collected_on=collected,
        candidates=candidates,
        extraction_review_version=snapshot.review_version,
    )


@router.post("/documents/{document_id}/reparse", response_model=DocumentOut)
async def reparse_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis=Depends(get_redis),
) -> DocumentOut:
    """Prepare a document: queue text extraction (incl. OCR) — e.g. a scan uploaded before
    OCR existed, or one whose review preview answered ``extraction_not_ready``. A Tier-2
    (excluded) document stays excluded.

    This only persists ONE durable job per document content version and wakes the
    worker after commit; it never parses in the request, with or without Redis. A repeat
    while that job is queued/running/done returns the document unchanged; a failed job is
    retried on its own row."""
    # Lock before loading the row; the queue transition is serialised under it.
    await lock_source_egress_families(session, family_id=family_id, sources=())
    document = await _get_document(session, family_id, document_id)
    with session.no_autoflush:
        await session.refresh(document)
    # Never re-parse a file without a verdict.
    require_servable(document.scan_status, file_available=document.file_available)
    if document.exclude_from_processing:
        raise HTTPException(status.HTTP_409_CONFLICT, "document is excluded from processing")
    _job, queued = await enqueue_document_parse(session, document)
    if queued:
        document.parse_status = ParseStatus.pending
        document.extracted_count = 0
        document.extraction_reviewed_at = None  # a re-parse can find new readings to review
        document.extraction_review_method = None
    await commit_and_run_followups(session)
    if queued:
        await wake_document_queue(getattr(dispatcher, "_pool", None))
    await publish_change(redis, family_id, "documents")
    linked = (await _links_by_document(session, [document.id])).get(document.id, [])
    with session.no_autoflush:
        await session.refresh(document)
    if document.filename_ciphertext:
        await hydrate_document_names(session, family_id, [document])
    return _to_out(document, linked)


def _share_link_url(token: str) -> str:
    # Point at the SPA viewer page (which prompts for the password, then POSTs for the file
    # with its handle) — not the raw API endpoint. The token rides the fragment.
    return capability_link("document", token)


def _link_out(
    link: DocumentShareLink, raw_token: str | None = None, *, can_revoke: bool = True
) -> ShareLinkOut:
    # The raw token only exists at creation time (we store its hash). For listed
    # links the URL/token can't be reconstructed — copy it when you create it.
    return ShareLinkOut(
        id=link.id,
        token=raw_token,
        url=_share_link_url(raw_token) if raw_token else None,
        password_protected=link.password_hash is not None or link.auth_verifier is not None,
        expires_at=link.expires_at,
        created_at=link.created_at,
        last_accessed_at=link.last_accessed_at,
        access_count=link.access_count,
        can_revoke=can_revoke,
    )


async def _listed_links(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, rows: list[DocumentShareLink]
) -> list[ShareLinkOut]:
    can_write, is_admin = await link_revoke_rights(session, family_id, user_id)
    return [
        _link_out(
            link,
            can_revoke=may_revoke_link(
                link.created_by_user_id, user_id, can_write=can_write, is_admin=is_admin
            ),
        )
        for link in rows
    ]


@router.post(
    "/documents/{document_id}/share-links",
    responses={
        **FOREGROUND_KDF_RESPONSES,
        **SHARING_RESPONSES,
        409: {
            "description": (
                "Private source or current sharing policy refusal; "
                "private_source includes a fixed message."
            )
        },
    },
    response_model=ShareLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_share_link(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    request: Request,
    req: ShareLinkCreate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ShareLinkOut:
    """Create a temporary public link to view this document (e.g. for a physician).
    Anyone with the link can view it until it expires; revoke anytime."""

    async def authorize() -> Document:
        await lock_source_egress_families(session, family_id=family_id, sources=())
        await refresh_current_user(session, current)
        try:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                "documents",
                PolicyAction("mint", "document"),
            )
        except HTTPException:
            await note_foreign_refusal(session, current.user_id, family_id)
            raise
        if await is_tno_v3_family(session, family_id):
            # ADR-0061: a device-held family shares a sealed copy (…/share-links/prepare).
            raise sealed_mint_required()
        document = await _get_document(session, family_id, document_id)
        require_servable(document.scan_status, file_available=document.file_available)
        await require_public_sources(
            session,
            family_id=family_id,
            sources=(SourceRef("documents", document.id, document.member_id),),
            member_ids=frozenset({document.member_id}),
        )
        return document

    # Every check, then (protected) the admitted hash with no lock, then every check
    # again under fresh locks before the mint.
    document, password, password_hash = await preflight_then_prepare(
        session,
        family_id,
        protect=req.password_protect,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    link, raw_token = await create_link(
        session,
        document=document,
        expires_in_days=req.expires_in_days,
        created_by_user_id=current.user.id,
        principal=current.principal,
        password_hash=password_hash,
    )
    await session.commit()
    await require_capability_release(session, link)
    out = _link_out(link, raw_token)
    out.password = password
    if req.recipient_email:
        from app.services.private_egress import capability_egress_guard

        guard = capability_egress_guard(
            kind="document",
            link_id=link.id,
            family_id=family_id,
            creator_id=current.user.id,
        )
        # The release preflight owns locks; end it before admission/spawning a fresh send.
        await session.commit()
        # Bounded: an awaited send held this response for as long as SMTP took, past
        # every client deadline, and the retry minted a second live link to the document. The
        # send carries on in the background; `emailed` stays true only if the relay took it.
        out.emailed = await send_link_email(
            to=req.recipient_email,
            subject=OUTWARD_SHARE_SUBJECT,
            intro=outward_share_intro(
                current.user.display_name, link.expires_at, password=bool(password)
            ),
            url=out.url or "",
            user_id=current.user_id,
            family_id=family_id,
            dedupe_id=str(link.id),
            password_protected=bool(password),
            wait_s=EMAIL_WAIT_S,
            egress_guard=guard,
            raise_on_policy_denial=True,
        )
    return out


@router.get("/documents/{document_id}/share-links", response_model=list[ShareLinkOut])
async def list_share_links(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ShareLinkOut]:
    """Active (un-revoked, un-expired) share links for this document."""
    await _get_document(session, family_id, document_id)
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = list(
        (
            await session.execute(
                select(DocumentShareLink)
                .where(
                    DocumentShareLink.document_id == document_id,
                    DocumentShareLink.revoked_at.is_(None),
                    DocumentShareLink.expires_at > now,
                    # A sealed link still waiting for its upload is not listed.
                    or_(
                        DocumentShareLink.sealing.is_(None),
                        DocumentShareLink.activated_at.is_not(None),
                    ),
                )
                .order_by(DocumentShareLink.created_at.desc())
            )
        ).scalars()
    )
    return await _listed_links(session, family_id, current.user_id, rows)


@router.delete("/document-share-links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_share_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> None:
    link = await session.get(DocumentShareLink, link_id)
    if link is None or link.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    # Only the link's creator or an owner/admin may cut off its recipient.
    await require_link_revoker(session, family_id, current.user_id, link.created_by_user_id)
    if link.revoked_at is None:
        link.revoked_at = datetime.datetime.now(tz=datetime.UTC)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.share_link_revoke,
            family_id=family_id,
            resource=str(link.document_id or link.collection_id),
        )
        # A sealed copy goes with its link (ADR-0061).
        await retire_link_blobs(session, link, reason="revoke")
    await session.commit()


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    document = await _get_document(session, family_id, document_id)
    await delete_source_document(session, document)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.document_delete,
        family_id=family_id,
        resource=str(document_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "documents")


async def _locked_link_source(
    session: AsyncSession,
    current: CurrentUser,
    family_id: uuid.UUID,
    record_id: uuid.UUID,
) -> MedicalRecord:
    """Family lock first, then a fresh write-authority check, then the active source record.

    Link mutations resolve everything under the lock, so an erasure, a role change or a
    concurrent link/unlink that wins the lock is seen before this one decides."""
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await refresh_current_user(session, current)
    await require_family_member(family_id, current, session)
    return await get_record_resource(session, family_id, record_id)


async def _active_document(
    session: AsyncSession, family_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    document = await _get_document(session, family_id, document_id)
    await get_member(session, family_id, document.member_id, detail="document not found")
    return document


async def _active_collection(
    session: AsyncSession, family_id: uuid.UUID, collection_id: uuid.UUID
) -> DocumentCollection:
    collection = await _get_collection(session, family_id, collection_id)
    await get_member(session, family_id, collection.member_id, detail="collection not found")
    return collection


@router.post(
    "/documents/{document_id}/links",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def link_record(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    req: DocumentLinkCreate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> DocumentOut:
    record = await _locked_link_source(session, current, family_id, req.record_id)
    document = await _active_document(session, family_id, document_id)
    # A document can only link to records about the same person it belongs to.
    if record.member_id != document.member_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "document and record belong to different people"
        )

    existing = (
        await session.execute(
            select(RecordDocumentLink.id).where(
                RecordDocumentLink.family_id == family_id,
                RecordDocumentLink.document_id == document_id,
                RecordDocumentLink.record_id == record.id,
            )
        )
    ).first()
    if existing is None:
        session.add(
            RecordDocumentLink(family_id=family_id, record_id=record.id, document_id=document_id)
        )
        await session.flush()
        await _retain_private_documents(session, family_id, document_id=document_id)

    links = await _links_by_document(session, [document_id])
    out = _to_out(document, links.get(document_id, []))
    await session.commit()
    await publish_change(redis, family_id, "documents")
    return out


@router.delete("/documents/{document_id}/links/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_record(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    record = await _locked_link_source(session, current, family_id, record_id)
    await _active_document(session, family_id, document_id)
    link = (
        await session.execute(
            select(RecordDocumentLink).where(
                RecordDocumentLink.family_id == family_id,
                RecordDocumentLink.document_id == document_id,
                RecordDocumentLink.record_id == record.id,
            )
        )
    ).scalar_one_or_none()
    if link is not None:
        await _retain_private_documents(session, family_id, document_id=document_id)
        await session.delete(link)
    await session.commit()
    await publish_change(redis, family_id, "documents")


async def _retain_private_documents(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    document_id: uuid.UUID | None = None,
    collection_id: uuid.UUID | None = None,
) -> None:
    stmt = select(Document.id, Document.member_id).where(Document.family_id == family_id)
    stmt = (
        stmt.where(Document.id == document_id)
        if document_id is not None
        else stmt.where(Document.collection_id == collection_id)
    )
    for did, mid in (await session.execute(stmt)).all():
        source = SourceRef("documents", did, mid)
        if await source_inherits_private(session, family_id=family_id, source=source):
            await retire_source_egress(session, family_id=family_id, source=source)


async def _get_collection(
    session: AsyncSession, family_id: uuid.UUID, collection_id: uuid.UUID
) -> DocumentCollection:
    collection = await session.get(DocumentCollection, collection_id)
    if collection is None or collection.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "collection not found")
    return collection


@router.post(
    "/collections/{collection_id}/share-links",
    responses={
        **FOREGROUND_KDF_RESPONSES,
        **SHARING_RESPONSES,
        409: {
            "description": (
                "Private source or current sharing policy refusal; "
                "private_source includes a fixed message."
            )
        },
    },
    response_model=ShareLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_collection_share_link(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    request: Request,
    req: ShareLinkCreate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ShareLinkOut:
    """Temporary public link to view a whole collection (served as a .zip)."""

    async def authorize() -> DocumentCollection:
        await lock_source_egress_families(session, family_id=family_id, sources=())
        await refresh_current_user(session, current)
        try:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                "documents",
                PolicyAction("mint", "document"),
            )
        except HTTPException:
            await note_foreign_refusal(session, current.user_id, family_id)
            raise
        if await is_tno_v3_family(session, family_id):
            # ADR-0061: a device-held family shares a sealed copy (…/share-links/prepare).
            raise sealed_mint_required()
        collection = await _get_collection(session, family_id, collection_id)
        require_collection_servable(
            scan
            for _, _, scan in await collection_slices(session, collection_id, family_id=family_id)
        )
        await require_public_sources(
            session,
            family_id=family_id,
            sources=(SourceRef("document_collections", collection.id, collection.member_id),),
            member_ids=frozenset({collection.member_id}),
        )
        return collection

    # See create_share_link.
    collection, password, password_hash = await preflight_then_prepare(
        session,
        family_id,
        protect=req.password_protect,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    link, raw_token = await create_link(
        session,
        collection=collection,
        expires_in_days=req.expires_in_days,
        created_by_user_id=current.user.id,
        principal=current.principal,
        password_hash=password_hash,
    )
    await session.commit()
    await require_capability_release(session, link)
    out = _link_out(link, raw_token)
    out.password = password
    if req.recipient_email:
        from app.services.private_egress import capability_egress_guard

        guard = capability_egress_guard(
            kind="document",
            link_id=link.id,
            family_id=family_id,
            creator_id=current.user.id,
        )
        # The release preflight owns locks; end it before admission/spawning a fresh send.
        await session.commit()
        # Bounded, as for a single document's link above.
        out.emailed = await send_link_email(
            to=req.recipient_email,
            subject=OUTWARD_SHARE_SUBJECT,
            intro=outward_share_intro(
                current.user.display_name, link.expires_at, password=bool(password)
            ),
            url=out.url or "",
            user_id=current.user_id,
            family_id=family_id,
            dedupe_id=str(link.id),
            password_protected=bool(password),
            wait_s=EMAIL_WAIT_S,
            egress_guard=guard,
            raise_on_policy_denial=True,
        )
    return out


@router.get("/collections/{collection_id}/share-links", response_model=list[ShareLinkOut])
async def list_collection_share_links(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ShareLinkOut]:
    await _get_collection(session, family_id, collection_id)
    now = datetime.datetime.now(tz=datetime.UTC)
    rows = list(
        (
            await session.execute(
                select(DocumentShareLink)
                .where(
                    DocumentShareLink.collection_id == collection_id,
                    DocumentShareLink.revoked_at.is_(None),
                    DocumentShareLink.expires_at > now,
                    # A sealed link still waiting for its upload is not listed.
                    or_(
                        DocumentShareLink.sealing.is_(None),
                        DocumentShareLink.activated_at.is_not(None),
                    ),
                )
                .order_by(DocumentShareLink.created_at.desc())
            )
        ).scalars()
    )
    return await _listed_links(session, family_id, current.user_id, rows)


@router.post(
    "/collections/{collection_id}/links",
    response_model=CollectionDetailOut,
    status_code=status.HTTP_201_CREATED,
)
async def link_collection_record(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    req: DocumentLinkCreate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> CollectionDetailOut:
    """Link a whole collection to a record (condition) — evidences it with the
    whole study. Only records about the same person the collection belongs to."""
    record = await _locked_link_source(session, current, family_id, req.record_id)
    collection = await _active_collection(session, family_id, collection_id)
    if record.member_id != collection.member_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "collection and record belong to different people"
        )
    existing = (
        await session.execute(
            select(RecordDocumentLink.id).where(
                RecordDocumentLink.family_id == family_id,
                RecordDocumentLink.collection_id == collection_id,
                RecordDocumentLink.record_id == record.id,
            )
        )
    ).first()
    if existing is None:
        session.add(
            RecordDocumentLink(
                family_id=family_id, record_id=record.id, collection_id=collection_id
            )
        )
        await session.flush()
        await _retain_private_documents(session, family_id, collection_id=collection_id)
    docs = list(
        (
            await session.execute(
                select(Document)
                .where(Document.collection_id == collection_id, Document.family_id == family_id)
                .order_by(Document.filename.asc(), Document.created_at.asc())
            )
        ).scalars()
    )
    if docs:
        docs = await hydrate_document_names(session, family_id, docs)
        docs.sort(key=lambda d: (d.filename, d.created_at))
    dlinks = await _links_by_document(session, [d.id for d in docs])
    clinks = await _links_by_collection(session, [collection_id])
    out = _collection_out(
        collection,
        len(docs),
        [_to_out(d, dlinks.get(d.id, [])) for d in docs],
        clinks.get(collection_id, []),
    )
    await session.commit()
    await publish_change(redis, family_id, "documents")
    return out


@router.delete(
    "/collections/{collection_id}/links/{record_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def unlink_collection_record(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    record = await _locked_link_source(session, current, family_id, record_id)
    await _active_collection(session, family_id, collection_id)
    link = (
        await session.execute(
            select(RecordDocumentLink).where(
                RecordDocumentLink.family_id == family_id,
                RecordDocumentLink.collection_id == collection_id,
                RecordDocumentLink.record_id == record.id,
            )
        )
    ).scalar_one_or_none()
    if link is not None:
        await _retain_private_documents(session, family_id, collection_id=collection_id)
        await session.delete(link)
    await session.commit()
    await publish_change(redis, family_id, "documents")


def _linked_to(record: MedicalRecord) -> Any:
    """This record's link rows, constrained to the record's own family."""
    return (RecordDocumentLink.record_id == record.id) & (
        RecordDocumentLink.family_id == record.family_id
    )


async def _record_documents(session: AsyncSession, record: MedicalRecord) -> list[DocumentOut]:
    # The link, the record and the document must share the family AND the person, so a
    # legacy or corrupt link row can never surface another person's file.
    documents = list(
        (
            await session.execute(
                select(Document)
                .join(RecordDocumentLink, RecordDocumentLink.document_id == Document.id)
                .where(
                    _linked_to(record),
                    Document.family_id == record.family_id,
                    Document.member_id == record.member_id,
                )
                .order_by(Document.document_date.desc().nullslast(), Document.id.asc())
            )
        ).scalars()
    )
    if documents:
        documents = await hydrate_document_names(session, record.family_id, documents)
    links = await _links_by_document(session, [d.id for d in documents])
    return [_to_out(d, links.get(d.id, [])) for d in documents]


async def _record_document_links(
    session: AsyncSession, family_id: uuid.UUID, record_id: uuid.UUID
) -> RecordDocumentsOut:
    """Metadata only: never opens the family cipher, reads bytes or calls the parser."""
    record = await get_record_resource(session, family_id, record_id)
    collections = list(
        (
            await session.execute(
                select(DocumentCollection)
                .join(
                    RecordDocumentLink,
                    RecordDocumentLink.collection_id == DocumentCollection.id,
                )
                .where(
                    _linked_to(record),
                    DocumentCollection.family_id == record.family_id,
                    DocumentCollection.member_id == record.member_id,
                )
                .order_by(
                    DocumentCollection.collection_date.desc().nullslast(),
                    DocumentCollection.id.asc(),
                )
            )
        ).scalars()
    )
    return RecordDocumentsOut(
        documents=await _record_documents(session, record),
        collections=await _collection_summaries(session, collections),
    )


@router.get(
    "/records/{record_id}/document-links",
    response_model=RecordDocumentsOut,
    responses={
        404: {"description": "Record not found"},
        429: {"description": "Too many linked-document reads for this family"},
        503: {"description": "Linked-document admission is temporarily unavailable"},
    },
)
async def record_document_links(
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RecordDocumentsOut:
    """Documents and whole collections linked to one record (metadata only)."""
    await admit_record_document_links(redis, family_id)
    return await _record_document_links(session, family_id, record_id)
