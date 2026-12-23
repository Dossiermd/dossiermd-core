"""Document metadata, download, and upload.

List/download exclude Tier-2 (exclude_from_processing) documents — lists filter
in SQL before pagination and never decrypt their Tier-0 metadata; download is
blocked outright for a private document (this surface is treated as an egress/agent
path, like records.py/supplements.py).
Upload delegates directly to app.api.documents.upload_document (malware scan,
quota check, zip unpacking, password-protected-file handling — one definition).
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import replace

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import documents as documents_api
from app.api.v1.state import get_v1_dispatcher, get_v1_redis
from app.db import get_session
from app.deps import OFFSET_MAX, ApiCaller, require_scope
from app.models.document import Document, DocumentType
from app.schemas import DocumentOut, ParserApiErrorOut
from app.security.envelope import PrivateSlotUnavailableError
from app.services.malware import get_scanner

router = APIRouter(tags=["v1-documents"])

PRIVATE_UPLOAD_REFUSED = (
    "This API key can't save private documents. Send exclude_from_processing=false to upload "
    "one that isn't private."
)


@router.get("/documents", response_model=list[DocumentOut])
async def list_documents(
    member_id: uuid.UUID | None = Query(default=None),
    document_type: DocumentType | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=10000),
    offset: int | None = Query(default=None, ge=0, le=OFFSET_MAX),
    caller: ApiCaller = Depends(require_scope("documents:read")),
    session: AsyncSession = Depends(get_session),
) -> list[DocumentOut]:
    return await documents_api._list_documents(
        family_id=caller.family_id,
        member_id=member_id,
        document_type=document_type,
        year=None,
        record_id=None,
        collection_id=None,
        ungrouped=False,
        sort="newest",
        sort_by="document_date",
        limit=limit,
        offset=offset,
        session=session,
        exclude_private=True,
    )


@router.get("/documents/{document_id}/content")
async def download_document(
    document_id: uuid.UUID,
    caller: ApiCaller = Depends(require_scope("documents:read")),
    session: AsyncSession = Depends(get_session),
) -> Response:
    from app.services.file_safety import FILE_SECURITY_HEADERS, file_response_headers
    from app.services.file_snapshot import capture_servable_file, decrypt_file_snapshot
    from app.services.image_sanitize import (
        IMAGE_METADATA_UNREMOVABLE,
        ImageNotCleanable,
        clean_image_for_egress,
    )
    from app.services.private_egress import (
        EgressPurpose,
        SourceRef,
        lock_source_egress_families,
        sources_eligible,
    )

    # Freeze the sorted family set before parent/source rows and the file snapshot.
    await lock_source_egress_families(session, family_id=caller.family_id, sources=())
    document = await session.get(Document, document_id, populate_existing=True)
    if document is None or document.family_id != caller.family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    if not await sources_eligible(
        session,
        family_id=caller.family_id,
        sources=(SourceRef("documents", document.id, document.member_id),),
        member_ids=frozenset({document.member_id}),
        purpose=EgressPurpose.PUBLIC_SHARE,
        check_scan=False,
    ):
        raise HTTPException(404, "document not found")
    snapshot = await capture_servable_file(
        session, family_id=document.family_id, file_id=document.id, kind="document"
    )
    served = await decrypt_file_snapshot(session, snapshot, caller.principal)
    await session.commit()
    # Third-party egress (API keys, the AI-assistant connector): a photo leaves without its
    # location/device metadata, cleaned after the commit so the sandbox never decodes
    # under a lock. A busy or unavailable sandbox is the parser's own 503; an image that
    # cannot be cleaned is a 409 and is never sent with its metadata.
    try:
        served = replace(
            served, data=await clean_image_for_egress(served.data, family_id=snapshot.family_id)
        )
    except ImageNotCleanable as exc:
        if exc.failure is not None:
            raise exc.failure from None
        raise HTTPException(
            status.HTTP_409_CONFLICT, IMAGE_METADATA_UNREMOVABLE, headers=FILE_SECURITY_HEADERS
        ) from None
    return Response(
        content=served.data,
        media_type=served.safety.content_type,
        headers=file_response_headers(document_id, served.safety, download=True),
    )


@router.post(
    "/documents",
    response_model=list[DocumentOut],
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {
            "model": ParserApiErrorOut,
            "description": (
                "File or archive could not be read safely; includes zip_password_invalid."
            ),
        },
        413: {
            "model": ParserApiErrorOut,
            "description": "Aggregate upload or decoded size limit exceeded.",
        },
        422: {
            "model": ParserApiErrorOut,
            "description": "Password required, incorrect non-ZIP password, or invalid form.",
        },
        503: {"model": ParserApiErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    member_id: uuid.UUID = Form(...),
    document_type: DocumentType = Form(DocumentType.other),
    document_date: datetime.date | None = Form(None),
    exclude_from_processing: bool | None = Form(
        None,
        description=(
            "Keep private. Omitted: the family's 'Private by default' setting. In a family that "
            "holds its own keys an API key can't save a private document: the answer is 409."
        ),
    ),
    password: str | None = Form(None),
    caller: ApiCaller = Depends(require_scope("documents:write")),
    session: AsyncSession = Depends(get_session),
) -> list[DocumentOut]:
    try:
        docs = await documents_api.upload_document(
            family_id=caller.family_id,
            request=request,
            file=file,
            member_id=member_id,
            document_type=document_type,
            document_date=document_date,
            exclude_from_processing=exclude_from_processing,
            password=password,
            # Not in the v1 contract; the handler's Form default is not None when called directly.
            display_name=None,
            current=caller.as_current_user(),
            session=session,
            dispatcher=get_v1_dispatcher(),
            scanner=get_scanner(),
            redis=get_v1_redis(),
        )
    except PrivateSlotUnavailableError:
        # An API key never carries the family's private key.
        raise HTTPException(status.HTTP_409_CONFLICT, PRIVATE_UPLOAD_REFUSED) from None
    return docs
