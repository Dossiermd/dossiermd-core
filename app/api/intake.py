"""Health-history intake — authenticated surface.

The intake question set (Tier-0 reference content) is served for the clients to render
generically. The owner's own **local wizard** applies immediately (they're trusted);
submissions arriving from a **capability link** (see ``app/api/public.py``) land
PENDING and are applied only after an owner/admin reviews them. ``apply_intake``
(``app/services/intake.py``) is the one place answers become structured chart data.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.audit.log import record_audit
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
    user_is_admin,
    user_is_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.intake import IntakeLink, IntakeSubmission
from app.realtime import publish_change
from app.schemas import (
    IntakeCatalogOut,
    IntakeLinkCreate,
    IntakeLinkOut,
    IntakeRegimenConflictResponse,
    IntakeRegimenValidationResponse,
    IntakeSubmissionCreate,
    IntakeSubmissionOut,
    IntakeSubmissionSummaryOut,
)
from app.schemas.foreground import FOREGROUND_KDF_RESPONSES
from app.schemas.intake_admission import (
    INTAKE_UNPROCESSABLE_RESPONSES,
)
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.services import intake_catalog
from app.services.cost_admission import admit_intake_detail
from app.services.email import EMAIL_WAIT_S, intake_link, send_link_email, web_base_url
from app.services.family_live import KINSHIP, publish_each, tree_families
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.history_pages import (
    history_scope,
    page_too_large,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.intake import (
    IntakeAdmissionRefusal,
    apply_submission,
    create_and_apply_submission,
    decrypt_answers,
    list_intake_links,
    live_intake_members,
    load_reviewable_submission,
    mint_intake_link,
    summarize_answers,
)
from app.services.members import get_member
from app.services.read_budgets import (
    HISTORY_DEFAULT_LIMIT,
    HISTORY_MAX_LIMIT,
    HISTORY_PAGE_BYTE_CAP,
)
from app.services.recent_auth import require_sharing_auth
from app.services.share_link import preflight_then_prepare, require_capability_release
from app.services.supplement import RegimenDoseInvalid, RegimenDuplicateReviewRequired

router = APIRouter(prefix="/families/{family_id}", tags=["intake"])

# Resources apply_intake can touch — published so other devices/reviews refresh live.
_APPLY_RESOURCES = ("members", "records", "supplements", "assessments")

_REGIMEN_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {
        "model": IntakeRegimenConflictResponse,
        "description": "Intake medication requires review or submission already processed",
    },
    422: {
        "model": IntakeRegimenValidationResponse,
        "description": "Invalid intake medication dose or request",
    },
}

# Apply can also refuse a saved questionnaire that cannot be applied without losing data.
_APPLY_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: _REGIMEN_RESPONSES[409],
    **INTAKE_UNPROCESSABLE_RESPONSES,
}


def _admission_error(exc: IntakeAdmissionRefusal) -> HTTPException:
    return HTTPException(exc.status_code, exc.detail.model_dump())


def _medication_review(member_id: uuid.UUID, code: str) -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {
            "code": code,
            "message": "A medication needs review. Open Medications to review it.",
            "member_id": str(member_id),
            "kind": "medication",
            "candidates": [],
            "review_version": None,
        },
    )


async def _member_in_family(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    """Resolve a member, enforcing it belongs to the PATH family_id (never trust a
    caller-supplied member id alone — IDOR guard)."""
    member = await get_member(session, family_id, member_id)
    return member


def _link_out(link: IntakeLink, raw_token: str | None = None) -> IntakeLinkOut:
    return IntakeLinkOut(
        id=link.id,
        member_id=link.member_id,
        token=raw_token,
        url=intake_link(raw_token) if raw_token else None,
        password_protected=link.password_hash is not None,
        expires_at=link.expires_at,
        created_at=link.created_at,
        revoked_at=link.revoked_at,
        last_used_at=link.last_used_at,
        use_count=link.use_count,
        max_uses=link.max_uses,
    )


def _submission_out(sub: IntakeSubmission, answers: dict | None) -> IntakeSubmissionOut:
    return IntakeSubmissionOut(
        id=sub.id,
        member_id=sub.member_id,
        status=sub.status,
        source=sub.source,
        created_at=sub.created_at,
        applied_at=sub.applied_at,
        summary=summarize_answers(answers or {}),
        answers=answers,
    )


# --- catalog ----------------------------------------------------------------------


@router.get("/intake-catalog", response_model=IntakeCatalogOut)
async def get_intake_catalog(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
) -> dict:
    """The curated intake question set the clients render (Tier-0 reference content)."""
    return intake_catalog.catalog_payload()


# --- local wizard (owner-filled, applies immediately) -----------------------------


@router.post(
    "/members/{member_id}/intake-submissions",
    response_description="Original create result or previously committed acknowledgement",
    response_model=IntakeSubmissionOut,
    status_code=status.HTTP_201_CREATED,
    responses=_REGIMEN_RESPONSES,
)
async def create_local_submission(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: IntakeSubmissionCreate,
    request: Request,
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
    redis=Depends(get_redis),
) -> IntakeSubmissionOut:
    """The owner filling in a health history in-app: record the submission and apply it
    immediately (the owner is trusted). ``member_id`` must belong to ``family_id``."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_family_member(family_id, current, session)
    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        None,
        PolicyAction("read", "intake_submissions"),
    )
    await _member_in_family(session, family_id, member_id)
    # A form's retry after a lost response answers with the submission the first
    # attempt made. Applying it again would write every condition, medication and allergy
    # in the history a second time.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("intake_local", family_id),
        subject={IntakeSubmission.member_id: member_id},
    )
    if isinstance(reservation, Replayed):
        # A receipt is family-scoped, so it cannot authorize another person's URL
        # or bypass the same current erasure filter used by list/archive reads.
        replayed = await session.scalar(
            select(IntakeSubmission).where(
                IntakeSubmission.id == reservation.resource_id,
                IntakeSubmission.family_id == family_id,
                IntakeSubmission.member_id == member_id,
                IntakeSubmission.member_id.in_(live_intake_members(family_id)),
            )
        )
        if replayed is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
        async with open_family_cipher(
            session, family_id, current.principal, reason="review intake submissions"
        ) as cipher:
            return _submission_out(replayed, decrypt_answers(cipher, replayed))
    answers = req.answers.model_dump(mode="json")
    try:
        sub = await create_and_apply_submission(
            session,
            family_id=family_id,
            member_id=member_id,
            answers=answers,
            principal=current.principal,
        )
    except IntakeAdmissionRefusal as exc:
        raise _admission_error(exc) from None
    except RegimenDoseInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except RegimenDuplicateReviewRequired as exc:
        raise _medication_review(member_id, exc.detail["code"]) from None
    if reservation is not None:
        reservation.resource_id = sub.id
    trees = await tree_families(session, family_id)
    await session.commit()
    for resource in _APPLY_RESOURCES:
        await publish_change(redis, family_id, resource)
    await publish_each(redis, trees, *KINSHIP)
    return _submission_out(sub, answers)


# --- review queue (link-sourced submissions) --------------------------------------


async def _require_answer_reader(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> None:
    """Current member+ read authority over intake answers, under the family lock, before
    any submission row is read. A viewer/foreign caller gets the generic 404.

    A login with no membership at all is refused by a cheap pre-check BEFORE the family lock: an
    outsider never queues behind the family's writers. The answer is the
    same 404 the locked policy check gives it; members are still rechecked under the lock."""
    if not await user_is_member(session, current.user_id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    await acquire_family_crypto_read_lock(session, family_id)
    await refresh_current_user(session, current)
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user_id),
            family_id,
            None,
            PolicyAction("read", "intake_submissions"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise


async def _require_reviewer(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> None:
    """Owner/admin only. Anyone else gets the generic 404 a missing submission gets (never a
    403, which a native client treats as the end of its session)."""
    if not await user_is_admin(session, current.user_id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")


def _summary_out(sub: IntakeSubmission) -> IntakeSubmissionSummaryOut:
    return IntakeSubmissionSummaryOut(
        id=sub.id,
        member_id=sub.member_id,
        status=sub.status,
        source=sub.source,
        created_at=sub.created_at,
        applied_at=sub.applied_at,
    )


@router.get(
    "/intake-submissions",
    response_model=list[IntakeSubmissionSummaryOut],
    responses=HISTORY_RESPONSES,
)
async def list_submissions(
    family_id: uuid.UUID,
    response: Response,
    status_filter: str | None = Query(default=None, alias="status", max_length=20),
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=1024),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[IntakeSubmissionSummaryOut]:
    """One page of the review list, newest first — METADATA ONLY: no answers, no
    answer-derived counts, no decryption. ``?status=pending`` for the queue, ``member_id``
    for one person. Open a row's answers with ``GET .../intake-submissions/{id}``."""
    await _require_answer_reader(session, family_id, current)
    if member_id is not None:
        # A pending person reads as absent (404); an unknown/foreign id keeps the empty list.
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [
        IntakeSubmission.family_id == family_id,
        IntakeSubmission.member_id.in_(live_intake_members(family_id)),
    ]
    if status_filter is not None:
        where.append(IntakeSubmission.status == status_filter)
    if member_id is not None:
        where.append(IntakeSubmission.member_id == member_id)
    page = await read_history_page(
        session,
        model=IntakeSubmission,
        where=where,
        date_key=IntakeSubmission.created_at,
        date_kind="datetime",
        scope=history_scope(
            "intake-submissions", family_id, member=member_id, status=status_filter
        ),
        limit=limit,
        cursor=cursor,
        options=[defer(IntakeSubmission.answers_ciphertext, raiseload=True)],
    )
    set_next_cursor(response, page)
    return [_summary_out(sub) for sub in page.items]


async def _load_answers(session: AsyncSession, sub: IntakeSubmission) -> None:
    """Select ONE submission's answer ciphertext, after a length preflight against the page
    budget: a single questionnaire above 8 MiB answers ``history_page_too_large`` before its
    ciphertext is ever read (the complete copy stays available through export)."""
    size = await session.scalar(
        select(func.length(IntakeSubmission.answers_ciphertext)).where(
            IntakeSubmission.id == sub.id
        )
    )
    if int(size or 0) > HISTORY_PAGE_BYTE_CAP:
        raise page_too_large()
    await session.refresh(sub, attribute_names=["answers_ciphertext"])


async def _answers_or_refuse(
    session: AsyncSession, current: CurrentUser, sub: IntakeSubmission
) -> dict[str, Any]:
    await _load_answers(session, sub)
    async with open_family_cipher(
        session,
        sub.family_id,
        current.principal,
        reason="review intake submissions",
        for_write=False,
    ) as cipher:
        return decrypt_answers(cipher, sub)


@router.get(
    "/intake-submissions/{submission_id}",
    response_model=IntakeSubmissionOut,
    responses={
        404: {"description": "No such submission in this family, or you can't read it"},
        **HISTORY_RESPONSES,
    },
)
async def get_submission(
    family_id: uuid.UUID,
    submission_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> IntakeSubmissionOut:
    """One submission with its answers, for a member+ of the family. Authority, the closed
    per-family budget and the scoped metadata are checked before the answers are selected
    or decrypted."""
    await _require_answer_reader(session, family_id, current)
    await admit_intake_detail(redis, family_id)
    sub = await session.scalar(
        select(IntakeSubmission)
        .where(
            IntakeSubmission.id == submission_id,
            IntakeSubmission.family_id == family_id,
            IntakeSubmission.member_id.in_(live_intake_members(family_id)),
        )
        .options(defer(IntakeSubmission.answers_ciphertext))
        .execution_options(populate_existing=True)
    )
    if sub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
    answers = await _answers_or_refuse(session, current, sub)
    await session.commit()  # persist the key_unwrap audit row
    return _submission_out(sub, answers)


@router.post(
    "/intake-submissions/{submission_id}/apply",
    response_model=IntakeSubmissionOut,
    responses=_APPLY_RESPONSES,
)
async def apply_pending_submission(
    family_id: uuid.UUID,
    submission_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> IntakeSubmissionOut:
    """Review-approve a pending submission: turn its answers into structured records/
    meds/allergies/etc. and mark it applied. Idempotent (a second apply → 409)."""
    await _require_reviewer(session, family_id, current)  # cheap pre-check, before the lock
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await _require_reviewer(session, family_id, current)
    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        None,
        PolicyAction("read", "intake_submissions"),
    )
    sub = await load_reviewable_submission(session, family_id, submission_id)
    if sub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
    await _member_in_family(session, family_id, sub.member_id)
    if sub.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "submission already processed")
    await _load_answers(session, sub)
    try:
        await apply_submission(session, submission=sub, principal=current.principal)
    except IntakeAdmissionRefusal as exc:
        raise _admission_error(exc) from None
    except RegimenDoseInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except RegimenDuplicateReviewRequired as exc:
        raise _medication_review(sub.member_id, exc.detail["code"]) from None
    except ValueError as exc:  # not pending (already applied/rejected)
        raise HTTPException(status.HTTP_409_CONFLICT, "submission already processed") from exc
    except LookupError as exc:  # the person was deleted after submission
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family member not found") from exc
    # Re-read the answers for the response through one boundary open.
    async with open_family_cipher(
        session, family_id, current.principal, reason="review intake submissions"
    ) as cipher:
        answers = decrypt_answers(cipher, sub)
    trees = await tree_families(session, family_id)
    await session.commit()
    for resource in _APPLY_RESOURCES:
        await publish_change(redis, family_id, resource)
    await publish_each(redis, trees, *KINSHIP)
    await publish_change(redis, family_id, "intake")
    return _submission_out(sub, answers)


@router.post("/intake-submissions/{submission_id}/reject", response_model=IntakeSubmissionOut)
async def reject_pending_submission(
    family_id: uuid.UUID,
    submission_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> IntakeSubmissionOut:
    """Reject a pending submission — nothing is written to the chart."""
    await _require_reviewer(session, family_id, current)  # cheap pre-check, before the lock
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await _require_reviewer(session, family_id, current)
    # The same feature-policy check as apply: an operator who switched intake off has
    # closed the review queue for both outcomes.
    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        None,
        PolicyAction("read", "intake_submissions"),
    )
    sub = await load_reviewable_submission(session, family_id, submission_id)
    if sub is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
    if sub.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "submission already processed")
    sub.status = "rejected"
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.intake_submission_reject,
        family_id=family_id,
        resource=str(sub.id),
        reason=str(sub.member_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "intake")
    return _submission_out(sub, None)


# --- capability links (mint / list / revoke) --------------------------------------


@router.post(
    "/members/{member_id}/intake-links",
    responses={**FOREGROUND_KDF_RESPONSES, **SHARING_RESPONSES},
    response_model=IntakeLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_intake_link(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: IntakeLinkCreate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> IntakeLinkOut:
    """Mint a link a relative (no account) can open to submit a health history for this
    person. Password-protected by default; the raw token + password are returned ONCE."""

    async def authorize() -> Any:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        await refresh_current_user(session, current)
        try:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                None,
                PolicyAction("mint", "intake_link"),
            )
        except HTTPException:
            await note_foreign_refusal(session, current.user_id, family_id)
            raise
        return await _member_in_family(session, family_id, member_id)

    # Every check, then (protected) the admitted hash with no lock held, then every
    # check again under the fresh lock before the mint.
    member, password, password_hash = await preflight_then_prepare(
        session,
        family_id,
        protect=req.password_protect,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    link, raw_token = await mint_intake_link(
        session,
        family_id=family_id,
        member_id=member_id,
        expires_in_days=req.expires_in_days,
        created_by_user_id=current.user.id,
        principal=current.principal,
        password_hash=password_hash,
        max_uses=req.max_uses,
    )
    await session.commit()
    await require_capability_release(session, link)
    out = _link_out(link, raw_token)
    out.password = password
    if req.recipient_email:
        # Bounded: an awaited send held this response for as long as SMTP took, past
        # every client deadline, and the retry minted a second live link to fill in this
        # person's history. The send carries on in the background; `emailed` stays true only
        # if the relay took it.
        out.emailed = await send_link_email(
            to=req.recipient_email,
            subject=f"{current.user.display_name} asked you to share a health history",
            intro=(
                f"{current.user.display_name} would like you to fill in a health history "
                f"for {member.display_name}. Open this secure link to complete it:"
            ),
            url=out.url or web_base_url(),
            user_id=current.user_id,
            family_id=family_id,
            dedupe_id=str(link.id),
            password_protected=bool(password),
            wait_s=EMAIL_WAIT_S,
        )
    return out


@router.get("/members/{member_id}/intake-links", response_model=list[IntakeLinkOut])
async def list_member_intake_links(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> list[IntakeLinkOut]:
    await _member_in_family(session, family_id, member_id)
    links = await list_intake_links(session, family_id, member_id)
    return [_link_out(link) for link in links]


@router.delete("/intake-links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_intake_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    # Family lock, then the fresh link row: the same order as admission.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    link = await session.scalar(
        select(IntakeLink)
        .where(IntakeLink.id == link_id, IntakeLink.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    if link.revoked_at is None:
        link.revoked_at = datetime.datetime.now(tz=datetime.UTC)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.intake_link_revoke,
            family_id=family_id,
            resource=str(link.member_id),
            reason=str(link.id),
        )
        await session.commit()
