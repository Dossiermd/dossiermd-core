"""Capability transport: open a mailed link once, then act with a header handle.

``POST /capabilities/open`` exchanges (never consumes) a token the browser captured from a
URL fragment for a ten-minute handle; every other route here is a POST that carries that
handle in ``X-Capability-Handle`` and calls the SAME domain action as its legacy token-URL
adapter (``app/api/public.py`` and friends), so password, inbox-proof, current-authority and
final-consumption rules cannot diverge. Each action spends the fixed global admission before
reading the handle store, then rechecks the stored row's current authority. Unavailable
authority answers one 404 ``capability_unavailable``; existing domain errors (a wrong share
password, a closed thread, a wrong code) keep their meaning. Nothing here redirects.

Registered before ``public.router`` (``app/api/__init__.py``); the ordering is asserted.
"""

from __future__ import annotations

import datetime
import json
import uuid
from collections.abc import Awaitable
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import admit_request, held_reset_response, signin_owner_context
from app.api.auth_email import _require_enabled, verify_email_link_action
from app.api.legacy_capabilities import (
    RETIRED_RESPONSES,
    is_retired_open_envelope,
    legacy_link_retired_error,
    reject_legacy_body_authority,
)
from app.api.public import (
    _INTAKE_MAX_BYTES,
    _read_body_capped,
    document_content_action,
    document_meta_action,
    intake_catalog_action,
    intake_meta_action,
    intake_submit_action,
    report_content_action,
    report_meta_action,
)
from app.api.units import INVITE_RESPONSES, accept_invitation_action, invitation_preview
from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.audit import AuditAction
from app.models.email_challenge import EmailChallenge
from app.models.family import Invitation
from app.models.outward import OutwardBlob
from app.models.user import User
from app.schemas import (
    AttemptGrantOut,
    CapabilityDocumentContentRequest,
    CapabilityEmptyRequest,
    CapabilityInvitationAcceptRequest,
    CapabilityOpenOut,
    CapabilityOpenRequest,
    CapabilityPurpose,
    CapabilityResetConfirmRequest,
    CapabilityResetTransportOut,
    CapabilitySealedDocumentRequest,
    CapabilitySigninExchangeRequest,
    CapabilityUnavailableOut,
    CapabilityVerifyEmailRequest,
    EmailLinkResult,
    IntakeCatalogOut,
    IntakePublicSubmitResult,
    IntakeShareMeta,
    InvitationLookup,
    PasswordPolicyErrorOut,
    PasswordResetHeldOut,
    ReportOut,
    ReportShareMeta,
    ShareLinkMeta,
    UnitOut,
)
from app.schemas.inbound_mail import ConfirmSenderOut
from app.schemas.intake_admission import INTAKE_PENDING_LIMIT_RESPONSES
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    BrowserSignupLinkOut,
    EmailNonIssuingOut,
    NativeSignupLinkOut,
)
from app.security.browser_transport import patient_issuer_guard
from app.security.locks import FamilyAccessChanged, FamilyBusy
from app.services import auth_links, outward
from app.services import capabilities as caps
from app.services import email_verification as ev
from app.services import invitation_proof as ip
from app.services.capabilities import CapabilityReference
from app.services.cost_admission import capability_work, work_busy
from app.services.idempotency import has_idempotency_key
from app.services.inbound_mail.gate import email_in_configured
from app.services.inbound_mail.senders import confirm_sender_by_hash
from app.services.intake import resolve_active_intake_by_reference
from app.services.invitations import get_valid_invitation_by_hash
from app.services.ratelimit import (
    StoreBudget,
    auth_store_transaction,
    network_rate_limit,
    rate_limit,
)
from app.services.report_share import (
    peek_active_report_by_reference,
    resolve_active_report_by_reference,
)
from app.services.retry_errors import AUTH_RESPONSES
from app.services.share_link import (
    LINK_PRINCIPAL,
    peek_active_by_reference,
    resolve_active_by_reference,
    uniform_link_refusal,
)

router = APIRouter(prefix="/capabilities", tags=["capabilities"])

CapabilityHandle = Annotated[
    str | None,
    Header(
        alias="X-Capability-Handle",
        description="The handle from POST /capabilities/open; memory-only on the client.",
    ),
]
SharePassword = Annotated[str | None, Header(alias="X-Share-Password")]
ShareAuth = Annotated[
    str | None,
    Header(
        alias="X-Share-Auth",
        description="A sealed copy's password proof: base64url of the derived auth value.",
    ),
]

CAPABILITY_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {
        "model": CapabilityUnavailableOut,
        "description": (
            "Unknown, expired, revoked, consumed, wrong-purpose, erased or private capability."
        ),
    },
    422: {"description": "The request could not be accepted."},
    413: AUTH_RESPONSES[413],
    429: AUTH_RESPONSES[429],
    503: AUTH_RESPONSES[503],
}


async def _reference(
    redis: Any, handle: str | None, purpose: CapabilityPurpose
) -> CapabilityReference:
    """Global admission, then the handle store: no SQL before either."""
    await caps.admit_capability_request(redis)
    return await caps.resolve_capability(redis, handle=handle, purpose=purpose)


async def _uniform[T](work: Awaitable[T]) -> T:
    """A domain "not found/unavailable" (404) becomes the one capability refusal."""
    try:
        return await work
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise caps.capability_unavailable() from None
        raise


def _record_id(reference: CapabilityReference) -> uuid.UUID:
    return uuid.UUID(reference.record_id)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


# --- open --------------------------------------------------------------------------------


@router.post(
    "/open",
    response_model=CapabilityOpenOut,
    responses={
        **CAPABILITY_RESPONSES,
        **RETIRED_RESPONSES,
        409: {
            "model": CapabilityResetTransportOut,
            "description": (
                "Prepare mode: a reset link keeps its existing transport "
                "(POST /auth/reset-password)."
            ),
        },
    },
    response_description="A fresh handle; the original authority is unchanged.",
)
async def open_capability(
    req: CapabilityOpenRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> CapabilityOpenOut:
    """Validate a mailed capability without consuming it and return a handle bounded by
    min(10 minutes, the original expiry). Repeated opens mint independent handles."""
    try:
        json.loads(await request.body(), object_pairs_hook=_reject_duplicate_keys)
    except ValueError:
        raise HTTPException(
            422,
            {"code": "invalid_request", "message": "The request could not be accepted."},
        ) from None
    if is_retired_open_envelope(req.token):
        # The former compound invitation envelope (a still-open older tab's
        # retry). Recognised by shape alone, before admission or any lookup.
        raise legacy_link_retired_error()
    return await caps.open_capability(session, redis, request, purpose=req.purpose, token=req.token)


# --- invitation --------------------------------------------------------------------------


async def _invitation_admission(request: Request, redis: Any) -> None:
    # The shared auth purposes report store loss as sign-in checks; here it is a link check.
    with caps.link_store():
        async with auth_store_transaction():
            await network_rate_limit(
                redis, request, "invitation", limit=60, window_seconds=60, fail_closed=True
            )
            await caps.capacity_as_retry(admit_request(redis, request, "invitation_lookup"))


@router.post(
    "/invite/preview",
    response_model=InvitationLookup,
    responses=CAPABILITY_RESPONSES,
    response_description="Safe invitation preview",
)
async def invite_preview(
    body: CapabilityEmptyRequest,
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> InvitationLookup:
    """The accept page's preview for an opened offer or proof link; no account hints."""
    await _invitation_admission(request, redis)
    reference = await caps.resolve_capability(redis, handle=x_capability_handle, purpose="invite")
    offer = caps.offer_reference(reference)
    invitation = await _uniform(
        get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, lock=False
        )
    )
    return await invitation_preview(session, invitation)


@router.post(
    "/invite/accept",
    response_model=UnitOut,
    responses={**INVITE_RESPONSES, **CAPABILITY_RESPONSES, **RETIRED_RESPONSES},
    response_description="Invitation accepted",
    dependencies=[Depends(reject_legacy_body_authority)],
)
async def invite_accept(
    req: CapabilityInvitationAcceptRequest,
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> UnitOut:
    """Accept as the signed-in, bound account. An offer handle still needs the mailed code
    or link proof; a proof handle supplies its own bound proof. Never a substitute session."""
    with caps.link_store():
        budget = StoreBudget()
        async with auth_store_transaction(budget=budget):
            await caps.capacity_as_retry(
                admit_request(redis, request, "email_confirm", current=current)
            )
    reference = await caps.resolve_capability(redis, handle=x_capability_handle, purpose="invite")
    offer = caps.offer_reference(reference)
    challenge_id = req.challenge_id
    proof_hash: str | None = None
    if reference.kind == "invite_proof":
        if req.code is not None:
            raise HTTPException(400, _CONFLICT)
        bound = uuid.UUID(cast(str, reference.challenge_id))
        if (challenge_id is not None and challenge_id != bound) or reference.mode != "existing":
            raise HTTPException(400, ev.CODE_INVALID)
        challenge_id, proof_hash = bound, reference.proof_hash

    def check(ch: EmailChallenge, invitation: Invitation, user: User) -> bool:
        if proof_hash is not None:
            return ip.check_invite_proof_reference(
                ch, invitation, password=None, user=user, code=None, proof_hash=proof_hash
            )
        return ip.check_invite_proof(
            ch, invitation, password=None, user=user, code=req.code, proof_token=None
        )

    async def resolve(user_id: uuid.UUID | None, lock: bool) -> Invitation:
        return await get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, user_id=user_id, lock=lock
        )

    try:
        return await accept_invitation_action(
            session,
            redis,
            current,
            budget=budget,
            challenge_id=challenge_id,
            resolve=resolve,
            check=check,
        )
    except FamilyAccessChanged:
        # The signed-in member's "access changed, retry" 409 is not shown for an invite link:
        # it reads as the link's one refusal.
        raise caps.capability_unavailable() from None
    except HTTPException as exc:
        if exc.status_code == 400 and isinstance(exc.detail, dict):
            if exc.detail.get("code") == "invitation_unavailable":
                raise caps.capability_unavailable() from None
        raise


_CONFLICT = {
    "code": "capability_conflict",
    "message": "This link already carries its proof; don't send another.",
}


# --- email verification ------------------------------------------------------------------


@router.post(
    "/verify_email/confirm",
    response_model=EmailLinkResult
    | Annotated[NativeSignupLinkOut | BrowserSignupLinkOut, Field(discriminator="transport")]
    | EmailNonIssuingOut,
    responses={
        **SESSION_ERROR_RESPONSES,
        **CAPABILITY_RESPONSES,
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
    },
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def verify_email_confirm(
    req: CapabilityVerifyEmailRequest,
    request: Request,
    response: Response,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> EmailLinkResult | NativeSignupLinkOut | BrowserSignupLinkOut | EmailNonIssuingOut:
    """An explicit confirmation click; opening the link changed nothing. A signup link
    still needs the password chosen at signup."""
    try:
        _require_enabled()
    except HTTPException:
        raise caps.capability_unavailable() from None
    with caps.link_store():
        await caps.capacity_as_retry(admit_request(redis, request, "email_confirm"))
    reference = await caps.resolve_capability(
        redis, handle=x_capability_handle, purpose="verify_email"
    )
    ch = await ev.challenge_for_link_hash(session, reference.authority_hash, lock=False)
    if ch is None or str(ch.id) != reference.record_id:
        raise caps.capability_unavailable()
    return await verify_email_link_action(
        session,
        request,
        response,
        redis,
        ch,
        link_hash=reference.authority_hash,
        password=req.password,
    )


# --- password reset ----------------------------------------------------------------------


@router.post(
    "/reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={
        **CAPABILITY_RESPONSES,
        202: {
            "model": PasswordResetHeldOut,
            "description": "Held: nothing has changed yet (a passkey and no authenticator app).",
        },
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
    },
    response_description="Password changed; sign in separately.",
)
async def reset_confirm(
    req: CapabilityResetConfirmRequest,
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """An explicit click: the same single-use reset transaction as the mailed link. Every
    session, refresh credential, API token and passkey is cut; nothing is signed in."""
    held = await caps.confirm_reset_capability(
        session, redis, request, handle=x_capability_handle, new_password=req.new_password
    )
    if held is not None:
        return held_reset_response(held)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})


# --- owner sign-in -----------------------------------------------------------------------


@router.post(
    "/signin/exchange",
    response_model=AttemptGrantOut,
    responses=CAPABILITY_RESPONSES,
    response_description="A five-minute attempt grant; never a session.",
)
async def signin_exchange(
    req: CapabilitySigninExchangeRequest,
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AttemptGrantOut:
    """The same one-use exchange as a pasted sign-in code; the password and any enrolled
    factor are still required by the sign-in that redeems the grant."""
    from app.services.ratelimit import client_identity

    reference = await _reference(redis, x_capability_handle, "signin")
    try:
        current, session_key = await signin_owner_context(request, session, req.stage)
        return await auth_links.exchange_signin_link(
            session,
            redis,
            auth_links.SigninReferenceExchange(
                account_key=cast(str, reference.account_key),
                reference_id=reference.record_id,
                credential_epoch=cast(str, reference.credential_epoch),
                preauth_nonce=req.preauth_nonce,
                stage=req.stage,
            ),
            identity=client_identity(request),
            current=current,
            session_key=session_key,
        )
    except HTTPException as exc:
        if exc.status_code == 400 and exc.detail == auth_links.unavailable().detail:
            raise caps.capability_unavailable() from None
        raise


# --- intake ------------------------------------------------------------------------------


async def _intake(  # type: ignore[no-untyped-def]
    session: AsyncSession,
    reference: CapabilityReference,
    for_update: bool = False,
    allow_exhausted: bool = False,
):
    return await resolve_active_intake_by_reference(
        session,
        link_id=_record_id(reference),
        token_hash=reference.authority_hash,
        for_update=for_update,
        allow_exhausted=allow_exhausted,
    )


@router.post("/intake/meta", response_model=IntakeShareMeta, responses=CAPABILITY_RESPONSES)
async def intake_meta(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    reference = await _reference(redis, x_capability_handle, "intake")
    link = await _intake(session, reference)
    if link is None:
        raise caps.capability_unavailable()
    return await _uniform(intake_meta_action(session, redis, link))


@router.post("/intake/catalog", response_model=IntakeCatalogOut, responses=CAPABILITY_RESPONSES)
async def intake_catalog(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_password: SharePassword = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    reference = await _reference(redis, x_capability_handle, "intake")
    link = await _intake(session, reference)
    if link is None:
        raise caps.capability_unavailable()
    return await _uniform(
        intake_catalog_action(
            session,
            redis,
            link,
            password=x_share_password,
            reload=lambda: _intake(session, reference),
        )
    )


@router.post(
    "/intake/submit",
    response_model=IntakePublicSubmitResult,
    responses={**CAPABILITY_RESPONSES, **INTAKE_PENDING_LIMIT_RESPONSES},
    response_description="Original create result or previously committed acknowledgement",
)
async def intake_submit(
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    x_share_password: SharePassword = None,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """An ``IntakeSubmissionCreate`` JSON body (capped before parsing). Creates a PENDING
    submission; repeatable while the link lives."""
    reference = await _reference(redis, x_capability_handle, "intake")
    keyed = has_idempotency_key(request)  # The exhausting submit's replay
    link = await _intake(session, reference, allow_exhausted=keyed)
    if link is None:
        raise caps.capability_unavailable()
    return await _uniform(
        intake_submit_action(
            session,
            redis,
            request,
            link,
            password=x_share_password,
            reload=lambda for_update: _intake(session, reference, for_update, keyed),
            read_body=lambda: _read_body_capped(request, _INTAKE_MAX_BYTES),
        )
    )


# --- report ------------------------------------------------------------------------------


async def _report(session: AsyncSession, reference: CapabilityReference):  # type: ignore[no-untyped-def]
    try:
        return await resolve_active_report_by_reference(
            session, link_id=_record_id(reference), token_hash=reference.authority_hash
        )
    except FamilyAccessChanged:
        # A public holder never sees the signed-in member's "access changed" 409.
        return None
    except FamilyBusy:
        raise work_busy() from None


@router.post("/report/meta", response_model=ReportShareMeta, responses=CAPABILITY_RESPONSES)
async def report_meta(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    reference = await _reference(redis, x_capability_handle, "report")
    link = await _report(session, reference)
    if link is None:
        raise caps.capability_unavailable()
    sealed = None
    if link.sealing is not None:
        blob = await session.get(OutwardBlob, link.blob_id) if link.blob_id else None
        if not outward.blob_servable(blob, link.family_id) or not await outward.manifest_eligible(
            session, blob
        ):
            raise caps.capability_unavailable()
        sealed = outward.sealed_meta_fields(
            auth_salt=link.auth_salt, blob=blob, family_id=link.family_id
        )
    return await report_meta_action(redis, link, sealed=sealed)


@router.post("/report/content", response_model=ReportOut, responses=CAPABILITY_RESPONSES)
async def report_content(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_password: SharePassword = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    reference = await _reference(redis, x_capability_handle, "report")
    # Before the lookup: a per-link budget keyed on the stored hash, never the raw token.
    await rate_limit(redis, f"reportgate:{reference.authority_hash}", limit=60, window_seconds=60)
    link = await peek_active_report_by_reference(
        session, link_id=_record_id(reference), token_hash=reference.authority_hash
    )
    if link is None or link.sealing is not None:
        # A sealed copy is ciphertext only: POST /capabilities/report/sealed.
        raise caps.capability_unavailable()
    return await _uniform(
        report_content_action(
            session,
            redis,
            link,
            password=x_share_password,
            reload=lambda: _report(session, reference),
        )
    )


_SEALED_RESPONSES: dict[int | str, dict[str, Any]] = {
    **CAPABILITY_RESPONSES,
    200: {
        "description": (
            "The sealed envelope (ADR-0061), opened in the recipient's browser; never inline."
        ),
        "content": {"application/octet-stream": {}},
    },
    401: {"description": "password_required or password_incorrect (x-share-auth)."},
}


async def _serve_sealed(
    session: AsyncSession,
    redis: Any,
    *,
    link_id: uuid.UUID,
    family_id: uuid.UUID,
    verifier: bytes | None,
    blob: OutwardBlob | None,
    presented: str | None,
) -> bytes:
    """The checks every sealed read makes, after the link's own live checks: the auth proof
    (counted), the copy's state, and the view-time manifest check (fails closed)."""
    await outward.sealed_auth_gate(redis, link_id=link_id, verifier=verifier, presented=presented)
    if blob is None or not outward.blob_servable(blob, family_id):
        raise caps.capability_unavailable()
    if not await outward.manifest_eligible(session, blob):
        raise caps.capability_unavailable()
    try:
        return await outward.read_blob_bytes(session, blob)
    except LookupError:
        raise caps.capability_unavailable() from None


@router.post("/report/sealed", response_class=Response, responses=_SEALED_RESPONSES)
async def report_sealed(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_auth: ShareAuth = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """A device-sealed report's envelope. Every live report-link check runs first, then the
    copy's manifest is checked against the sources' current state."""
    reference = await _reference(redis, x_capability_handle, "report")
    await rate_limit(redis, f"reportgate:{reference.authority_hash}", limit=60, window_seconds=60)
    peek = await peek_active_report_by_reference(
        session, link_id=_record_id(reference), token_hash=reference.authority_hash
    )
    if peek is None or peek.sealing is None:
        raise caps.capability_unavailable()
    async with capability_work(session, family_id=peek.family_id):
        link = await _report(session, reference)
        if link is None or link.sealing is None or link.blob_id is None:
            raise caps.capability_unavailable()
        await rate_limit(redis, f"reportview:{link.id}", limit=60, window_seconds=60)
        blob = await session.get(OutwardBlob, link.blob_id, populate_existing=True)
        data = await _serve_sealed(
            session,
            redis,
            link_id=link.id,
            family_id=link.family_id,
            verifier=link.auth_verifier,
            blob=blob,
            presented=x_share_auth,
        )
        link.access_count += 1
        link.last_accessed_at = datetime.datetime.now(datetime.UTC)
        await record_audit(
            session,
            actor_type=LINK_PRINCIPAL.actor_type,
            actor_id=LINK_PRINCIPAL.actor_id,
            action=AuditAction.report_link_access,
            family_id=link.family_id,
            resource=str(link.member_id),
            reason=str(link.id),
        )
        await session.commit()
    return Response(
        content=data, media_type="application/octet-stream", headers=outward.SEALED_HEADERS
    )


# --- document / collection ---------------------------------------------------------------


async def _document(session: AsyncSession, reference: CapabilityReference):  # type: ignore[no-untyped-def]
    try:
        async with uniform_link_refusal():
            return await resolve_active_by_reference(
                session, link_id=_record_id(reference), token_hash=reference.authority_hash
            )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return None
        raise


@router.post("/document/meta", response_model=ShareLinkMeta, responses=CAPABILITY_RESPONSES)
async def document_meta(
    body: CapabilityEmptyRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_password: SharePassword = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """Protected names stay hidden until the password is presented."""
    reference = await _reference(redis, x_capability_handle, "document")
    link = await _document(session, reference)
    if link is None:
        raise caps.capability_unavailable()
    if link.sealing is not None:
        return await _sealed_document_meta(session, redis, link)
    return await _uniform(
        document_meta_action(
            session,
            redis,
            link,
            password=x_share_password,
            reload=lambda: _document(session, reference),
        )
    )


@router.post(
    "/document/content",
    responses={
        **CAPABILITY_RESPONSES,
        200: {
            "description": "The file bytes (safe inline types) or a collection ZIP.",
            "content": {"application/octet-stream": {}},
        },
    },
    response_class=Response,
)
async def document_content(
    req: CapabilityDocumentContentRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_password: SharePassword = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """Bytes for a revocable blob URL; never a token-bearing src/href."""
    reference = await _reference(redis, x_capability_handle, "document")
    # Before the lookup: a per-link budget keyed on the stored hash, never the raw token.
    await rate_limit(redis, f"docgate:{reference.authority_hash}", limit=60, window_seconds=60)
    link = await peek_active_by_reference(
        session, link_id=_record_id(reference), token_hash=reference.authority_hash
    )
    if link is None or link.sealing is not None:
        # A sealed copy is ciphertext only: POST /capabilities/document/sealed.
        raise caps.capability_unavailable()
    return await _uniform(
        document_content_action(
            session,
            redis,
            link,
            password=x_share_password,
            download=req.download,
            reload=lambda: _document(session, reference),
        )
    )


async def _document_blobs(session: AsyncSession, link: Any) -> list[OutwardBlob]:
    return list(
        await session.scalars(
            select(OutwardBlob)
            .where(
                OutwardBlob.family_id == link.family_id,
                OutwardBlob.owner_id == link.id,
                OutwardBlob.purpose == outward.PURPOSE_DOCUMENT,
            )
            .order_by(OutwardBlob.position.asc())
            .execution_options(populate_existing=True)
        )
    )


async def _sealed_document_meta(session: AsyncSession, redis: Any, link: Any) -> Response:
    """A sealed document link's meta: never a file name (that rides inside the copy)."""
    await rate_limit(redis, f"docmeta:{link.id}", limit=60, window_seconds=60)
    blobs = await _document_blobs(session, link)
    live = [b for b in blobs if outward.blob_servable(b, link.family_id)]
    # The same view-time manifest check as the bytes route, so meta never describes a copy
    # the sealed route would refuse.
    live = [b for b in live if await outward.manifest_eligible(session, b)]
    if not live:
        raise caps.capability_unavailable()
    meta = ShareLinkMeta(
        kind="collection" if link.collection_id is not None else "document",
        requires_password=link.auth_verifier is not None,
        expires_at=link.expires_at,
        files=len(blobs) if link.collection_id is not None else None,
        **outward.sealed_meta_fields(
            auth_salt=link.auth_salt, blob=live[0], family_id=link.family_id
        ),
    )
    return JSONResponse(content=jsonable_encoder(meta), headers=dict(outward.NO_STORE))


@router.post("/document/sealed", response_class=Response, responses=_SEALED_RESPONSES)
async def document_sealed(
    req: CapabilitySealedDocumentRequest,
    x_capability_handle: CapabilityHandle = None,
    x_share_auth: ShareAuth = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    """A device-sealed document's envelope (``index`` picks a collection's file). The live
    link checks run first, including the source file's current scan state; then the copy's
    manifest, which re-reads that scan state too."""
    reference = await _reference(redis, x_capability_handle, "document")
    await rate_limit(redis, f"docgate:{reference.authority_hash}", limit=60, window_seconds=60)
    peek = await peek_active_by_reference(
        session, link_id=_record_id(reference), token_hash=reference.authority_hash
    )
    if peek is None or peek.sealing is None:
        raise caps.capability_unavailable()
    async with capability_work(session, family_id=peek.family_id):
        link = await _document(session, reference)
        if link is None or link.sealing is None:
            raise caps.capability_unavailable()
        await rate_limit(redis, f"docview:{link.id}", limit=60, window_seconds=60)
        blobs = await _document_blobs(session, link)
        blob = blobs[req.index] if req.index < len(blobs) else None
        data = await _serve_sealed(
            session,
            redis,
            link_id=link.id,
            family_id=link.family_id,
            verifier=link.auth_verifier,
            blob=blob,
            presented=x_share_auth,
        )
        link.access_count += 1
        link.last_accessed_at = datetime.datetime.now(datetime.UTC)
        await record_audit(
            session,
            actor_type=LINK_PRINCIPAL.actor_type,
            actor_id=LINK_PRINCIPAL.actor_id,
            action=AuditAction.share_link_access,
            family_id=link.family_id,
            resource=str(link.document_id or link.collection_id),
            reason=str(link.id),
        )
        await session.commit()
    return Response(
        content=data, media_type="application/octet-stream", headers=outward.SEALED_HEADERS
    )


# --- trusted-sender confirmation ---------------------------------------------------------


@router.post(
    "/sender_confirmation/confirm",
    response_model=ConfirmSenderOut,
    responses=CAPABILITY_RESPONSES,
)
async def sender_confirmation(
    body: CapabilityEmptyRequest,
    request: Request,
    x_capability_handle: CapabilityHandle = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ConfirmSenderOut:
    """The explicit confirmation click; landing on the page confirms nothing. One atomic
    conditional UPDATE on the row id AND the opened hash; a replay refuses."""
    reference = await _reference(redis, x_capability_handle, "sender_confirmation")
    if not email_in_configured():
        raise caps.capability_unavailable()
    await network_rate_limit(
        redis, request, "inbound:confirm-sender", limit=20, window_seconds=3600
    )
    if not await confirm_sender_by_hash(
        session, reference.authority_hash, sender_id=_record_id(reference)
    ):
        raise caps.capability_unavailable()
    await session.commit()
    return ConfirmSenderOut(confirmed=True)
