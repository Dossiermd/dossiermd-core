"""Whole-family erasure (crypto-shred).

Distinct from ``auth.close_account`` (soft-deletes the LOGIN, keeps the unit's own
data): this deletes the family
itself, immediately, irreversibly. Owner-only, and other logins on the
family simply lose access (their own accounts survive) — see
``app/services/family_erase.py`` for the mechanics.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import prepare_reauth, reauth_passkey, recheck_owner_session, recheck_reauth
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    get_redis_degraded,
    note_foreign_refusal,
)
from app.models.document import Document
from app.models.family import FamilyMember, Membership, Role
from app.models.record import MedicalRecord
from app.models.share import SharedRecord
from app.schemas import FamilyEraseOut, FamilyErasePreviewOut, FamilyEraseRequest
from app.security.locks import acquire_family_crypto_lock
from app.services import auth_links
from app.services.api_key import lock_credential_user
from app.services.erasure.cut import MembershipChangedError, cut_family
from app.services.erasure.preparation import prepare_erasure
from app.services.family_live import (
    GOING,
    connected_families,
    publish_each,
    share_recipients,
    tree_families,
)
from app.services.retry_errors import AUTH_RESPONSES
from app.tasks import TaskDispatcher, wake_erasure_safely

router = APIRouter(prefix="/families/{family_id}", tags=["family-erase"], responses=AUTH_RESPONSES)


async def require_family_owner(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """A real FastAPI dependency (not an inline check) so it resolves — and can 403/404
    — before the request body is validated, like every other family guard in this
    codebase (`app/deps.py`). 404 if the caller isn't a member at all (anti-enumeration
    / IDOR — the path ``family_id`` is checked against membership, never trusted
    alone), 403 if they are a member but not the owner."""
    membership = (
        await session.execute(
            select(Membership)
            .where(Membership.family_id == family_id, Membership.user_id == current.user.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if membership is None:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family not found")
    if membership.role != Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "owner only")
    return current


@router.get("/erase-preview", response_model=FamilyErasePreviewOut)
async def erase_preview(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_owner),
    session: AsyncSession = Depends(get_session),
) -> FamilyErasePreviewOut:
    """Tier-0 counts of what a whole-family erase would remove. Owner only; never
    opens the crypto boundary (Tier-2 is irrelevant — everything is deleted)."""
    members = (
        await session.execute(
            select(func.count())
            .select_from(FamilyMember)
            .where(FamilyMember.family_id == family_id)
        )
    ).scalar_one()
    logins_affected = (
        await session.execute(
            select(func.count()).select_from(Membership).where(Membership.family_id == family_id)
        )
    ).scalar_one()
    records = (
        await session.execute(
            select(func.count())
            .select_from(MedicalRecord)
            .where(MedicalRecord.family_id == family_id)
        )
    ).scalar_one()
    documents = (
        await session.execute(
            select(func.count()).select_from(Document).where(Document.family_id == family_id)
        )
    ).scalar_one()
    shares_revoked = (
        await session.execute(
            select(func.count())
            .select_from(SharedRecord)
            .where(
                or_(
                    SharedRecord.owner_family_id == family_id,
                    SharedRecord.recipient_family_id == family_id,
                )
            )
        )
    ).scalar_one()
    return FamilyErasePreviewOut(
        members=members,
        logins_affected=logins_affected,
        records=records,
        documents=documents,
        shares_revoked=shares_revoked,
    )


@router.post("/erase", response_model=FamilyEraseOut, status_code=status.HTTP_202_ACCEPTED)
async def erase(
    request: Request,
    family_id: uuid.UUID,
    req: FamilyEraseRequest,
    current: CurrentUser = Depends(require_family_owner),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> FamilyEraseOut:
    """Immediate access cut with asynchronous erasure. Owner only, re-authenticated with
    the current password (+ TOTP when 2FA is on) — the same re-auth helper sign-in
    uses — and a typed ``confirm="DELETE"``. Demo/read-only accounts are refused at the
    shared ``get_current_user`` write-gate before this ever runs."""
    if req.confirm != "DELETE":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "type DELETE to confirm")
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "family_erase",
        req.totp_code,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )

    try:
        async with prepare_erasure(session, family_ids=[family_id]):
            # Family → user: consuming a 2FA recovery code dirties User, and erase's first
            # SQL statement may autoflush it before taking its own crypto lock.
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            current.user = await lock_credential_user(
                session, current.user_id, token_version=current.token_version
            )
            await require_family_owner(family_id, current, session)
            await recheck_owner_session(session, current, proof)
            link_epoch = auth_links.auth_credential_epoch(current.user)
            await recheck_reauth(session, current.user, proof)
            try:
                result = await cut_family(
                    session,
                    family_id,
                    requested_by=current.user.id,
                    via="self",
                    actor_id=str(current.user.id),
                )
            except LookupError as exc:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "family not found") from exc
    except MembershipChangedError:
        raise HTTPException(409, "Your family access changed. Please try again.") from None
    trees = await tree_families(session, family_id)
    connected = await connected_families(session, family_id)
    recipients = await share_recipients(session, family_id)
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    await wake_erasure_safely(dispatcher)
    await publish_each(redis, trees, *GOING)
    await publish_each(redis, connected, "connections")
    await publish_each(redis, recipients, "shares")
    new_family_id = next(
        (r.new_family_id for r in result.reprovisioned if r.user_id == current.user.id), None
    )
    return FamilyEraseOut(new_family_id=new_family_id, request_id=result.request.id)
