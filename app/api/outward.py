"""Device-sealed outward sharing: prepare, upload and activate (ADR-0061).

A ``tno_v3`` family's doctor and document links are built during the member's own request,
sealed on the member's device, and uploaded as ciphertext. Each prepare route runs the
same checks as today's one-shot mint (policy, review, privacy, scan state, the sharing
proof), returns what the device seals, and reserves a leased blob with its source manifest.
The upload checks the envelope header against the reservation; the activate call mints the
link's one raw token. The server never receives the link key or the password.

Scheduled runs and emergency snapshots are prepared here too. They are
authorised exactly like minting a report link for their subject, without the recent-auth
step-up, because a device prepares them in the background. Their keys are set
on the schedule and grant routes (``app/api/reports.py``, ``app/api/breakglass.py``).
"""

from __future__ import annotations

import datetime
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
    require_family_admin,
    require_family_member,
)
from app.models.audit import AuditAction
from app.models.document import Document, DocumentShareLink
from app.models.outward import OutwardBlob, ReportScheduleRun
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.schemas import (
    EmergencySnapshotActivate,
    OutwardPendingOut,
    OutwardPrepared,
    ReportLinkPrepare,
    SealedDocumentLinkPrepare,
    SealedLinkActivate,
    SealedLinkCreated,
)
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security import outward_seal as seal
from app.services import outward
from app.services.email import capability_link
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.outward_manifest import Manifest, collect_manifest
from app.services.private_egress import (
    SourceRef,
    lock_source_egress_families,
    require_public_sources,
)
from app.services.recent_auth import require_sharing_auth
from app.services.report_sections import (
    REVIEW_REQUIRED_STATUS,
    ReviewedReport,
)
from app.services.report_share import (
    REPORT_UNAVAILABLE,
    ReportUnavailableError,
    assemble_egress_report,
)
from app.services.scan_gate import SERVABLE, require_collection_servable, require_servable
from app.services.share_link import collection_slices, create_link, hash_token
from app.tasks import commit_and_run_followups

router = APIRouter(prefix="/families/{family_id}", tags=["outward"])

_PREPARE_RESPONSES: dict[int | str, dict[str, Any]] = {
    **SHARING_RESPONSES,
    400: {"description": "grant_scope_too_wide: send only the standard key with a prepare."},
    404: {"description": "Not found, or the report is unavailable (fixed copy)."},
    409: {
        "description": (
            "sealing_not_available (a server-custody family), a private source or policy "
            "refusal, a review refusal (report_review_required / report_changed), or "
            "sealed_hub_unavailable (a condition hub cannot be sealed yet)."
        )
    },
    413: {"description": "report_too_large: the copy names too many sources."},
    428: {"description": "vault_locked: the request carries no family key grant."},
    429: {"description": "Too many prepares; see Retry-After."},
}


async def _mint_policy(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID, feature: str, dataset: str
) -> None:
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            feature,
            PolicyAction("mint", dataset),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise


async def _audit_prepare(
    session: AsyncSession,
    current: CurrentUser,
    family_id: uuid.UUID,
    owner_id: uuid.UUID,
    blob_ids: list[uuid.UUID],
) -> None:
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.outward_prepare,
        family_id=family_id,
        resource=str(owner_id),
        details=AuditDetails(related_ids=tuple(blob_ids[:8]), count=len(blob_ids)),
    )


# --- doctor report link -------------------------------------------------------------------


@router.post(
    "/members/{member_id}/report-links/prepare",
    response_model=OutwardPrepared,
    status_code=status.HTTP_201_CREATED,
    responses=_PREPARE_RESPONSES,
)
async def prepare_report_link(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: ReportLinkPrepare,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPrepared:
    """Reserve a device-sealed doctor link and return the reviewed report to seal. Needs a
    current review receipt for exactly this scope and the sharing proof, as a mint does."""
    from app.services.cost_admission import admit_outward_link_prepare, admit_report_work
    from app.services.members import get_member
    from app.services.report_review import (
        create_reviewed_report_link,
        request_format_preferences,
        require_review,
        resolve_report_scope,
        review_identity,
        review_now,
    )

    await _mint_policy(session, current, family_id, "reports", "report")
    await outward.require_sealing_family(session, family_id)
    if req.hub_ref is not None:
        # A hub's tiles resolve sources the copy's manifest does not yet record, so a sealed
        # hub copy could never go stale. Refused until the manifest covers them (tracked as an
        # issue).
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "sealed_hub_unavailable"})
    outward.require_grant_scope(family_id, private=False)
    review_identity(current)
    format_preferences = request_format_preferences(
        current,
        request.headers.get("X-Display-Locale"),
        request.headers.get("X-Display-Timezone"),
    )
    await session.rollback()
    await admit_outward_link_prepare(redis, current.user_id)
    await admit_report_work(redis, family_id)

    async def authorize() -> ReviewedReport:
        await lock_source_egress_families(session, family_id=family_id, sources=())
        await refresh_current_user(session, current)
        await _mint_policy(session, current, family_id, "reports", "report")
        if req.hub_ref is not None:
            await _mint_policy(session, current, family_id, "condition_hubs", "hub")
        scope = await resolve_report_scope(
            session, current=current, family_id=family_id, member_id=member_id, request=req
        )
        await get_member(session, family_id, member_id)
        return await require_review(
            session,
            current=current,
            family_id=family_id,
            member_id=member_id,
            scope=scope,
            review_token=req.review_token,
            format_preferences=format_preferences,
            now=review_now(),
        )

    from app.services.share_link import preflight_then_prepare

    reviewed, _, _ = await preflight_then_prepare(
        session,
        family_id,
        protect=False,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    try:
        link = await create_reviewed_report_link(
            session,
            reviewed,
            created_by_user_id=current.user.id,
            principal=current.principal,
            label=req.label,
        )
        link.sealing = outward.SEALING_V1
        await session.flush()
        # The one assembly the device seals, at the reviewed instant; its sources are the
        # copy's manifest.
        with collect_manifest() as manifest:
            report = await assemble_egress_report(
                session,
                family_id=family_id,
                member_id=member_id,
                scope=reviewed.scope,
                principal=current.principal,
                reason="sealed report prepare",
                as_of=reviewed.as_of,
                created_by_user_id=current.user.id,
                expires_at=link.expires_at,
            )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    blob = await outward.reserve_blob(
        session,
        family_id=family_id,
        purpose=outward.PURPOSE_REPORT,
        subject_member_id=member_id,
        flags=outward.flags_for(outward.PURPOSE_REPORT, password=req.password),
        as_of=reviewed.as_of,
        expires_at=link.expires_at,
        built_by_user_id=current.user.id,
        owner_id=link.id,
        manifest=manifest,
    )
    link.blob_id = blob.id
    await _audit_prepare(session, current, family_id, link.id, [blob.id])
    out = OutwardPrepared(
        purpose=outward.PURPOSE_REPORT,
        member_id=member_id,
        link_id=link.id,
        blob_id=blob.id,
        blob_ids=[blob.id],
        as_of=reviewed.as_of,
        expires_at=link.expires_at,
        report=report,
    )
    await commit_and_run_followups(session)
    return out


# --- upload ---------------------------------------------------------------------------------


@router.put(
    "/outward-blobs/{blob_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
    responses={
        400: {"description": "envelope_invalid or envelope_mismatch (header vs reservation)."},
        404: {"description": "No such reserved copy for this caller."},
        409: {
            "description": (
                "blob_not_reserved (already uploaded), lease_expired, or "
                "emergency_rekey_required (the snapshot's key epoch was released)."
            )
        },
        413: {"description": "envelope_too_large or sealed_storage_full."},
        429: {"description": "Too many uploads; see Retry-After."},
    },
)
async def upload_outward_blob(
    family_id: uuid.UUID,
    blob_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """Store the sealed envelope for a reserved copy."""
    from app.services.cost_admission import admit_outward_upload

    await admit_outward_upload(redis, current.user_id)
    # Every check that needs no body runs first: the reservation (this caller's, reserved,
    # leased, not a released epoch) and its purpose's size cap, against Content-Length too.
    await outward.refuse_released_epoch(session, family_id=family_id, blob_id=blob_id)
    blob = await outward.lock_reserved_blob(
        session, family_id=family_id, blob_id=blob_id, user_id=current.user_id, lock=False
    )
    cap = outward.max_envelope_bytes(blob.purpose)
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > cap):
        raise outward.envelope_too_large()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:
            raise outward.envelope_too_large()
        chunks.append(chunk)
    # No lock was held while the body streamed. Now the documented order: the family lock
    # (crypto advisory, then the family row), then the blob row, rechecked.
    from app.services.quota import lock_family

    await lock_family(session, family_id)
    await outward.refuse_released_epoch(session, family_id=family_id, blob_id=blob_id)
    blob = await outward.lock_reserved_blob(
        session, family_id=family_id, blob_id=blob_id, user_id=current.user_id
    )
    await outward.store_upload(session, blob=blob, body=b"".join(chunks))
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- activate ------------------------------------------------------------------------------


def _apply_auth(
    link: ProfileShareLink | DocumentShareLink, blob: OutwardBlob, req: SealedLinkActivate
) -> None:
    """A password layer in the envelope needs its verifier, and only then."""
    protected = bool(blob.flags & seal.FLAG_PASSWORD)
    if protected != (req.auth_verifier is not None):
        raise outward.outward_error(
            status.HTTP_400_BAD_REQUEST,
            "auth_mismatch",
            "Send the password verifier exactly when the copy has a password.",
        )
    link.auth_salt = req.auth_salt
    link.auth_verifier = req.auth_verifier


async def _activate(
    session: AsyncSession,
    current: CurrentUser,
    link: ProfileShareLink | DocumentShareLink | None,
    req: SealedLinkActivate,
    *,
    purpose: str,
    family_id: uuid.UUID,
) -> SealedLinkCreated:
    if (
        link is None
        or link.family_id != family_id
        or link.sealing is None
        or link.created_by_user_id != current.user_id
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    if link.activated_at is not None or link.revoked_at is not None:
        raise outward.outward_error(
            status.HTTP_409_CONFLICT, "link_not_pending", "This link was already activated."
        )
    blob_ids = list(
        await session.scalars(
            select(OutwardBlob.id)
            .where(OutwardBlob.family_id == family_id, OutwardBlob.owner_id == link.id)
            .order_by(OutwardBlob.position.asc())
        )
    )
    if not blob_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    blobs = [
        await outward.claim_blob(
            session, family_id=family_id, blob_id=bid, user_id=current.user_id, purpose=purpose
        )
        for bid in blob_ids
    ]
    if len({b.flags for b in blobs}) != 1:
        raise outward.outward_error(
            status.HTTP_400_BAD_REQUEST, "envelope_mismatch", "The copies do not match."
        )
    _apply_auth(link, blobs[0], req)
    raw_token = secrets.token_urlsafe(32)
    link.token = hash_token(raw_token)
    link.activated_at = datetime.datetime.now(datetime.UTC)
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.outward_activate,
        family_id=family_id,
        resource=str(link.id),
        details=AuditDetails(count=len(blobs)),
    )
    out = SealedLinkCreated(
        link_id=link.id,
        token=raw_token,
        url=capability_link(
            "report" if purpose == outward.PURPOSE_REPORT else "document", raw_token
        ),
        expires_at=link.expires_at,
        as_of=blobs[0].as_of,
    )
    await session.commit()
    return out


@router.post(
    "/report-links/{link_id}/activate",
    response_model=SealedLinkCreated,
    responses={
        400: {"description": "auth_mismatch: the verifier must match the copy's password flag."},
        404: {"description": "No such sealed link for this caller."},
        409: {"description": "blob_not_uploaded, lease_expired or link_not_pending."},
    },
)
async def activate_report_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    req: SealedLinkActivate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SealedLinkCreated:
    """Turn an uploaded sealed report into a link; the raw token is returned once."""
    from app.services.cost_admission import admit_outward_link_activate

    await _mint_policy(session, current, family_id, "reports", "report")
    await admit_outward_link_activate(redis, current.user_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    link = await session.scalar(
        select(ProfileShareLink)
        .where(ProfileShareLink.id == link_id, ProfileShareLink.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await _activate(
        session, current, link, req, purpose=outward.PURPOSE_REPORT, family_id=family_id
    )


@router.post(
    "/share-links/{link_id}/activate",
    response_model=SealedLinkCreated,
    responses={
        400: {"description": "auth_mismatch: the verifier must match the copy's password flag."},
        404: {"description": "No such sealed link for this caller."},
        409: {"description": "blob_not_uploaded, lease_expired or link_not_pending."},
    },
)
async def activate_share_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    req: SealedLinkActivate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SealedLinkCreated:
    """Turn an uploaded sealed document (or every file of a collection) into a link."""
    from app.services.cost_admission import admit_outward_link_activate

    await _mint_policy(session, current, family_id, "documents", "document")
    await admit_outward_link_activate(redis, current.user_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    link = await session.scalar(
        select(DocumentShareLink)
        .where(DocumentShareLink.id == link_id, DocumentShareLink.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await _activate(
        session, current, link, req, purpose=outward.PURPOSE_DOCUMENT, family_id=family_id
    )


# --- document and collection links ------------------------------------------------------------


async def _prepare_document_link(
    session: AsyncSession,
    redis: Any,
    request: Request,
    current: CurrentUser,
    family_id: uuid.UUID,
    req: SealedDocumentLinkPrepare,
    *,
    document_id: uuid.UUID | None = None,
    collection_id: uuid.UUID | None = None,
) -> OutwardPrepared:
    from app.api.documents import _get_collection, _get_document
    from app.services.cost_admission import admit_outward_link_prepare
    from app.services.share_link import preflight_then_prepare

    await _mint_policy(session, current, family_id, "documents", "document")
    await outward.require_sealing_family(session, family_id)
    outward.require_grant_scope(family_id, private=False)
    await session.rollback()
    await admit_outward_link_prepare(redis, current.user_id)

    async def authorize() -> Any:
        await lock_source_egress_families(session, family_id=family_id, sources=())
        await refresh_current_user(session, current)
        await _mint_policy(session, current, family_id, "documents", "document")
        if document_id is not None:
            document = await _get_document(session, family_id, document_id)
            require_servable(document.scan_status, file_available=document.file_available)
            await require_public_sources(
                session,
                family_id=family_id,
                sources=(SourceRef("documents", document.id, document.member_id),),
                member_ids=frozenset({document.member_id}),
            )
            return document
        if collection_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "collection not found")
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

    target, _, _ = await preflight_then_prepare(
        session,
        family_id,
        protect=False,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    if document_id is not None:
        link, _unused = await create_link(
            session,
            document=target,
            expires_in_days=req.expires_in_days,
            created_by_user_id=current.user.id,
            principal=current.principal,
        )
        files: list[tuple[uuid.UUID, uuid.UUID | None]] = [(target.id, target.member_id)]
        container: SourceRef | None = None
    else:
        link, _unused = await create_link(
            session,
            collection=target,
            expires_in_days=req.expires_in_days,
            created_by_user_id=current.user.id,
            principal=current.principal,
        )
        slices = await collection_slices(session, target.id, family_id=family_id)
        files = [(doc_id, target.member_id) for doc_id, _, scan in slices if scan in SERVABLE]
        if files:
            members = dict(
                (
                    await session.execute(
                        select(Document.id, Document.member_id).where(
                            Document.id.in_([doc_id for doc_id, _ in files]),
                            Document.family_id == family_id,
                        )
                    )
                ).all()
            )
            files = [(doc_id, members.get(doc_id)) for doc_id, _ in files]
        container = SourceRef("document_collections", target.id, target.member_id)
    link.sealing = outward.SEALING_V1
    await session.flush()
    as_of = datetime.datetime.now(datetime.UTC)
    flags = outward.flags_for(outward.PURPOSE_DOCUMENT, password=req.password)
    blobs: list[OutwardBlob] = []
    for position, (doc_id, member_id) in enumerate(files):
        manifest = Manifest(refs={SourceRef("documents", doc_id, member_id)})
        if container is not None:
            manifest.refs.add(container)
        blobs.append(
            await outward.reserve_blob(
                session,
                family_id=family_id,
                purpose=outward.PURPOSE_DOCUMENT,
                subject_member_id=member_id,
                flags=flags,
                as_of=as_of,
                expires_at=link.expires_at,
                built_by_user_id=current.user.id,
                owner_id=link.id,
                manifest=manifest,
                position=position,
            )
        )
    if not blobs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "nothing in this collection can be shared")
    if document_id is not None:
        link.blob_id = blobs[0].id
    await _audit_prepare(session, current, family_id, link.id, [b.id for b in blobs])
    out = OutwardPrepared(
        purpose=outward.PURPOSE_DOCUMENT,
        member_id=target.member_id,
        link_id=link.id,
        blob_id=blobs[0].id,
        blob_ids=[b.id for b in blobs],
        document_ids=[doc_id for doc_id, _ in files],
        as_of=as_of,
        expires_at=link.expires_at,
    )
    await session.commit()
    return out


@router.post(
    "/documents/{document_id}/share-links/prepare",
    response_model=OutwardPrepared,
    status_code=status.HTTP_201_CREATED,
    responses=_PREPARE_RESPONSES,
)
async def prepare_document_link(
    family_id: uuid.UUID,
    document_id: uuid.UUID,
    req: SealedDocumentLinkPrepare,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPrepared:
    """Reserve a device-sealed link to one document. The device reads the file through its
    own download, seals it, uploads it and activates the link."""
    return await _prepare_document_link(
        session, redis, request, current, family_id, req, document_id=document_id
    )


@router.post(
    "/collections/{collection_id}/share-links/prepare",
    response_model=OutwardPrepared,
    status_code=status.HTTP_201_CREATED,
    responses=_PREPARE_RESPONSES,
)
async def prepare_collection_link(
    family_id: uuid.UUID,
    collection_id: uuid.UUID,
    req: SealedDocumentLinkPrepare,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPrepared:
    """Reserve a device-sealed link to a collection: one blob per servable file, in
    ``document_ids`` order. A blocked file is left out, as the live ZIP leaves it out."""
    return await _prepare_document_link(
        session, redis, request, current, family_id, req, collection_id=collection_id
    )


# --- pending work ----------------------------------------------------------------------------


@router.get("/outward/pending", response_model=OutwardPendingOut)
async def outward_pending(
    family_id: uuid.UUID,
    private_keys: bool = False,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPendingOut:
    """Schedules and emergency snapshots this caller could prepare now:
    only items whose subject the caller may mint a report for, and a private snapshot only
    when the device says it holds the private key."""
    from app.services.cost_admission import admit_outward_pending

    await admit_outward_pending(redis, current.user_id)
    pending: OutwardPendingOut = await outward.pending_work(
        session, family_id=family_id, user_id=current.user_id, private_keys=private_keys
    )
    return pending


# --- scheduled runs -------------------------------------------------------------------------


def _run_conflict(code: str, message: str) -> HTTPException:
    return outward.outward_error(status.HTTP_409_CONFLICT, code, message)


@router.post(
    "/report-schedules/{schedule_id}/runs/prepare",
    response_model=OutwardPrepared,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_PREPARE_RESPONSES,
        409: {
            "description": (
                "sealing_not_available, schedule_not_ready (paused or no device password), "
                "run_leased (another device is preparing it), run_current (a fresh run is "
                "already prepared) or report_review_required."
            )
        },
    },
)
async def prepare_schedule_run(
    family_id: uuid.UUID,
    schedule_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPrepared:
    """Reserve the next run of a sealed schedule and return the report to seal under the
    schedule key (``wrapped_key``: pw_root sealed under DK_Standard). Authorised like a
    report mint for the subject, minus the step-up: devices prepare runs in the background."""
    from app.services.cost_admission import admit_outward_schedule, admit_report_work
    from app.services.erasure.guard import subject_erasure_pending
    from app.services.members import get_member
    from app.services.report_schedule import (
        LINK_LIFETIME_DAYS,
        NOT_PREPARED_RETRY,
        template_sections,
    )
    from app.services.report_sections import (
        ReportScope,
        effective_report_sections,
        template_schedulable,
    )

    await _mint_policy(session, current, family_id, "reports", "report")
    await outward.require_sealing_family(session, family_id)
    outward.require_grant_scope(family_id, private=False)
    await session.rollback()
    await admit_outward_schedule(redis, current.user_id)
    await admit_report_work(redis, family_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await refresh_current_user(session, current)
    await _mint_policy(session, current, family_id, "reports", "report")
    schedule = await session.scalar(
        select(ReportSchedule)
        .where(ReportSchedule.id == schedule_id, ReportSchedule.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if schedule is None or schedule.sealing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "schedule not found")
    if not schedule.active or schedule.wrapped_schedule_key is None:
        raise _run_conflict("schedule_not_ready", "This schedule is paused or has no password.")
    template = await session.get(ReportTemplate, schedule.template_id, populate_existing=True)
    if template is None or template.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "schedule not found")
    sections = template_sections(template)
    if not sections or not template_schedulable(template, manual=False):
        raise _run_conflict("report_review_required", REVIEW_REQUIRED_STATUS)
    await get_member(session, family_id, template.member_id)
    if await subject_erasure_pending(session, family_id=family_id, member_id=template.member_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE)
    now = datetime.datetime.now(datetime.UTC)
    for run in await session.scalars(
        select(ReportScheduleRun).where(
            ReportScheduleRun.schedule_id == schedule.id,
            ReportScheduleRun.state.in_(("reserved", "prepared")),
        )
    ):
        blob = await session.get(OutwardBlob, run.blob_id) if run.blob_id else None
        if (
            run.state == "reserved"
            and blob is not None
            and blob.lease_expires_at is not None
            and outward._aware(blob.lease_expires_at) > now
        ):
            raise _run_conflict("run_leased", "Another device is preparing this report.")
        if (
            run.state == "prepared"
            and outward.blob_servable(blob, family_id)
            and blob is not None
            and outward._aware(blob.as_of) > now - outward.FRESH
            and outward._aware(run.run_for) == outward._aware(schedule.next_run_at)
        ):
            raise _run_conflict("run_current", "This report is already prepared.")
    await outward.retire_schedule_runs(session, schedule, reason="run replaced")
    run = ReportScheduleRun(
        schedule_id=schedule.id,
        family_id=family_id,
        run_for=schedule.next_run_at,
        state="reserved",
    )
    session.add(run)
    await session.flush()
    lifetime = datetime.timedelta(days=LINK_LIFETIME_DAYS.get(schedule.cadence, 14))
    run_for = outward._aware(schedule.next_run_at)
    scope = ReportScope(
        tuple(sections),
        tuple(effective_report_sections(sections, condition_scoped=False)),
        frozenset(),
        None,
        template.window_days,
        lifetime.days,
    )
    try:
        with collect_manifest() as manifest:
            report = await assemble_egress_report(
                session,
                family_id=family_id,
                member_id=template.member_id,
                scope=scope,
                principal=current.principal,
                reason="sealed schedule prepare",
                as_of=now,
                created_by_user_id=schedule.created_by_user_id,
                expires_at=run_for + lifetime,
            )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    expires_at = run_for + NOT_PREPARED_RETRY + lifetime
    blob = await outward.reserve_blob(
        session,
        family_id=family_id,
        purpose=outward.PURPOSE_SCHEDULE,
        subject_member_id=template.member_id,
        flags=outward.flags_for(outward.PURPOSE_SCHEDULE, password=True),
        as_of=now,
        expires_at=expires_at,
        built_by_user_id=current.user.id,
        owner_id=run.id,
        manifest=manifest,
    )
    run.blob_id = blob.id
    await _audit_prepare(session, current, family_id, run.id, [blob.id])
    out = OutwardPrepared(
        purpose=outward.PURPOSE_SCHEDULE,
        member_id=template.member_id,
        schedule_id=schedule.id,
        run_id=run.id,
        blob_id=blob.id,
        blob_ids=[blob.id],
        as_of=now,
        expires_at=expires_at,
        report=report,
        wrapped_key=seal.b64u(bytes(schedule.wrapped_schedule_key)),
    )
    await commit_and_run_followups(session)
    return out


@router.post(
    "/report-schedules/{schedule_id}/runs/{run_id}/activate",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={
        404: {"description": "No such run for this caller."},
        409: {"description": "run_not_pending, blob_not_uploaded or lease_expired."},
    },
)
async def activate_schedule_run(
    family_id: uuid.UUID,
    schedule_id: uuid.UUID,
    run_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """Mark an uploaded run prepared; the worker sends it at its slot."""
    from app.services.cost_admission import admit_outward_schedule

    await _mint_policy(session, current, family_id, "reports", "report")
    await admit_outward_schedule(redis, current.user_id)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    schedule = await session.scalar(
        select(ReportSchedule)
        .where(ReportSchedule.id == schedule_id, ReportSchedule.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    run = await session.scalar(
        select(ReportScheduleRun)
        .where(
            ReportScheduleRun.id == run_id,
            ReportScheduleRun.schedule_id == schedule_id,
            ReportScheduleRun.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if schedule is None or schedule.sealing is None or run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    if run.state != "reserved" or run.blob_id is None:
        raise _run_conflict("run_not_pending", "This run was already activated or replaced.")
    blob = await outward.claim_blob(
        session,
        family_id=family_id,
        blob_id=run.blob_id,
        user_id=current.user_id,
        purpose=outward.PURPOSE_SCHEDULE,
    )
    run.state = "prepared"
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.outward_activate,
        family_id=family_id,
        resource=str(run.id),
        details=AuditDetails(related_ids=(blob.id,), count=1),
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- emergency snapshot ---------------------------------------------------------------------


async def _may_manage_snapshot(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID, grant: Any
) -> bool:
    """An owner/admin of the grant's family, and for a private grant only its creator. Run
    before anything that depends on the grant's scope, so a refusal reads as "not found" and
    never says whether the grant is private."""
    from app.deps import user_is_admin

    return (
        grant.family_id == family_id
        and await user_is_admin(session, current.user_id, family_id)
        and not (grant.include_private and grant.created_by_user_id != current.user_id)
    )


async def _snapshot_grant(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID, grant_id: uuid.UUID
) -> Any:
    """The grant a snapshot belongs to, under the cut's lock order, for a caller allowed to
    manage it: an owner/admin (who could create the grant), and for a private grant only its
    creator, whose device holds the private key."""
    from app.models.connection import ConnectionStatus
    from app.services.breakglass import break_glass_enabled, is_sealed_grant, lock_grant

    grant, conn = await lock_grant(session, grant_id)
    if (
        grant is None
        or conn is None
        or not await _may_manage_snapshot(session, current, family_id, grant)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    if grant.include_private:
        from app.api.breakglass import PRIVATE_SUBJECT_ONLY, _private_needs_subject

        # The subject-only rule a grant edit applies, rechecked here: a person who has since
        # claimed their login is the only one whose device may seal their private records.
        if await _private_needs_subject(session, grant.member_id, current.user_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_SUBJECT_ONLY)
    if (
        not grant.active
        or conn.status != ConnectionStatus.accepted
        or not await break_glass_enabled(session, current.user_id, family_id)
    ):
        raise _run_conflict("grant_not_active", "This emergency access is switched off.")
    if not is_sealed_grant(grant) or grant.epoch_released:
        raise outward.rekey_required()
    return grant


@router.post(
    "/breakglass/grants/{grant_id}/snapshot/prepare",
    response_model=OutwardPrepared,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_PREPARE_RESPONSES,
        409: {
            "description": (
                "sealing_not_available, grant_not_active or emergency_rekey_required (no "
                "open key epoch)."
            )
        },
        428: {
            "description": (
                "vault_locked: the request carries no family key grant; "
                "vault_private_key_required: a private snapshot needs the private slot "
                "(re-send once with it)."
            )
        },
    },
)
async def prepare_emergency_snapshot(
    family_id: uuid.UUID,
    grant_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OutwardPrepared:
    """Reserve a fresh emergency snapshot and return the report to seal under K_emergency
    (``wrapped_key``: K_emergency sealed under DK_Standard, or DK_Private for a private
    grant). Authorised like a report mint, minus the step-up; the request's grant carries
    the private key only for a private grant."""
    from app.models.breakglass import BreakGlassGrant
    from app.models.user import User
    from app.services.breakglass import SNAPSHOT_LIFETIME, grant_sections
    from app.services.cost_admission import admit_outward_snapshot, admit_report_work
    from app.services.members import get_member
    from app.services.report_share import assemble_report, require_report_subject

    await _mint_policy(session, current, family_id, "reports", "report")
    await outward.require_sealing_family(session, family_id)
    peek = await session.get(BreakGlassGrant, grant_id)
    # Who may manage it first: the scope check below would otherwise tell any member whether
    # the grant is private.
    if peek is None or not await _may_manage_snapshot(session, current, family_id, peek):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "grant not found")
    outward.require_grant_scope(family_id, private=peek.include_private)
    await session.rollback()
    await admit_outward_snapshot(redis, current.user_id)
    await admit_report_work(redis, family_id)
    await refresh_current_user(session, current)
    grant = await _snapshot_grant(session, current, family_id, grant_id)
    await _mint_policy(session, current, family_id, "reports", "report")
    # The grant may have changed scope between the unlocked look and the lock.
    outward.require_grant_scope(family_id, private=grant.include_private)
    await get_member(session, family_id, grant.member_id)
    now = datetime.datetime.now(datetime.UTC)
    reserved = await session.scalar(
        select(OutwardBlob)
        .where(
            OutwardBlob.family_id == family_id,
            OutwardBlob.purpose == outward.PURPOSE_EMERGENCY,
            OutwardBlob.owner_id == grant.id,
            OutwardBlob.state == "reserved",
        )
        .order_by(OutwardBlob.created_at.desc())
        .limit(1)
    )
    if outward._leased(reserved, now):
        raise _run_conflict("snapshot_leased", "Another device is preparing this copy.")
    creator = (
        await session.get(User, grant.created_by_user_id) if grant.created_by_user_id else None
    )
    try:
        await require_report_subject(session, family_id=family_id, member_id=grant.member_id)
        with collect_manifest() as manifest:
            report = await assemble_report(
                session,
                family_id=family_id,
                member_id=grant.member_id,
                sections=grant_sections(grant),
                principal=current.principal,
                reason="sealed emergency prepare",
                include_tier2=grant.include_private,
                as_of=now,
                measurement_tz=creator.timezone if creator and creator.timezone else None,
            )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    # The current snapshot stays until this one is activated: a device that fails midway
    # never leaves the grant without a copy. An abandoned reservation lapses in the sweep.
    expires_at = now + SNAPSHOT_LIFETIME
    blob = await outward.reserve_blob(
        session,
        family_id=family_id,
        purpose=outward.PURPOSE_EMERGENCY,
        subject_member_id=grant.member_id,
        flags=outward.flags_for(outward.PURPOSE_EMERGENCY, password=False),
        as_of=now,
        expires_at=expires_at,
        built_by_user_id=current.user.id,
        owner_id=grant.id,
        manifest=manifest,
        include_private=grant.include_private,
    )
    await _audit_prepare(session, current, family_id, grant.id, [blob.id])
    wrapped_key = bytes(grant.wrapped_emergency_key or b"")  # set: _snapshot_grant checked
    out = OutwardPrepared(
        purpose=outward.PURPOSE_EMERGENCY,
        member_id=grant.member_id,
        grant_id=grant.id,
        blob_id=blob.id,
        blob_ids=[blob.id],
        as_of=now,
        expires_at=expires_at,
        report=report,
        epoch=grant.key_epoch,
        wrapped_key=seal.b64u(wrapped_key),
    )
    await commit_and_run_followups(session)
    return out


@router.post(
    "/breakglass/grants/{grant_id}/snapshot/activate",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={
        404: {"description": "No such grant or copy for this caller."},
        409: {
            "description": (
                "emergency_rekey_required (the epoch was released or replaced), "
                "grant_not_active, blob_not_uploaded or lease_expired."
            )
        },
    },
)
async def activate_emergency_snapshot(
    family_id: uuid.UUID,
    grant_id: uuid.UUID,
    req: EmergencySnapshotActivate,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """Make an uploaded snapshot the grant's current emergency copy, replacing
    the previous one. Refused once the epoch it was sealed under is no longer open."""
    from app.models.outward import EmergencySnapshot
    from app.services.breakglass import retire_grant_snapshot
    from app.services.cost_admission import admit_outward_snapshot

    await _mint_policy(session, current, family_id, "reports", "report")
    await admit_outward_snapshot(redis, current.user_id)
    grant = await _snapshot_grant(session, current, family_id, grant_id)
    if req.epoch != grant.key_epoch:
        raise outward.rekey_required()
    owned = await session.scalar(
        select(OutwardBlob.owner_id).where(
            OutwardBlob.id == req.blob_id, OutwardBlob.family_id == family_id
        )
    )
    if owned != grant.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sealed copy not found")
    blob = await outward.claim_blob(
        session,
        family_id=family_id,
        blob_id=req.blob_id,
        user_id=current.user_id,
        purpose=outward.PURPOSE_EMERGENCY,
    )
    previous = await session.get(EmergencySnapshot, grant.id, populate_existing=True)
    if previous is not None:
        await session.delete(previous)
        await session.flush()
    # Every other unreleased copy of this grant goes; this one becomes the snapshot.
    await retire_grant_snapshot(session, grant, reason="snapshot replaced", keep=blob.id)
    session.add(
        EmergencySnapshot(
            grant_id=grant.id,
            family_id=family_id,
            blob_id=blob.id,
            epoch=grant.key_epoch,
            as_of=blob.as_of,
        )
    )
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.outward_activate,
        family_id=family_id,
        resource=str(grant.id),
        details=AuditDetails(related_ids=(blob.id,), count=1),
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
