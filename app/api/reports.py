"""Reports builder API: authenticated report assembly (print/preview), saved report
templates, and scheduled report emails.

The share-link surface stays in ``members.py`` (mint/list/revoke) and the public
viewer in ``public.py`` — this module is the BUILDER's API: assemble a report for the
signed-in user (no link needed just to print), save a definition for one-click
reprinting, and manage the email schedules that re-send a saved definition as a fresh
password-protected link (``app/services/report_schedule.py``).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import CursorResult, or_, select, update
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
    require_family_member,
    require_locked_family_member,
)
from app.localization import is_valid_timezone
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.outward import BLOB_READY, OutwardBlob, ReportScheduleRun
from app.models.report import ReportSchedule, ReportTemplate
from app.realtime import publish_change
from app.schemas import (
    ReportOut,
    ReportPreviewOut,
    ReportPreviewRequest,
    ReportReviewErrorResponse,
    ReportScheduleCreate,
    ReportScheduleCreated,
    ReportScheduleOut,
    ReportSchedulePasswordOut,
    ReportScheduleUpdate,
    ReportSelectionErrorResponse,
    ReportTemplateCreate,
    ReportTemplateOut,
    ReportTemplateUpdate,
    SealedScheduleKeys,
)
from app.schemas.foreground import FOREGROUND_KDF_RESPONSES
from app.schemas.measurement_summary import MeasurementSummaryRefusalResponse
from app.schemas.measurement_window import MeasurementWindowErrorOut, MeasurementWindowErrorResponse
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.locks import acquire_family_crypto_lock
from app.services.cost_admission import family_kdf_engine
from app.services.feature_flags import (
    POLICY_DENIED,
    PolicyAction,
    PolicyActor,
    require_target_policy,
)
from app.services.idempotency import Replayed, form_endpoint, receipt_exists, reserve
from app.services.measurement_window import MeasurementWindowInvalid, parse_measurement_window
from app.services.members import get_member
from app.services.outward import SEALING_V1, retire_schedule_runs
from app.services.private_egress import lock_source_egress_families
from app.services.recent_auth import recent_auth_required, require_sharing_auth
from app.services.report_schedule import (
    PASSWORD_REQUIRED_STATUS,
    RECIPIENT_CHANGED_STATUS,
    RESEAL_REQUIRED_STATUS,
    TEMPLATE_MISSING_STATUS,
    first_run_at,
    next_run_after,
    template_sections,
)
from app.services.report_sections import (
    DOCTOR_SELECTION_POLICY,
    REVIEW_REQUIRED_STATUS,
    ReportScope,
    ReportSelectionError,
    require_available_sections,
    selection_error_detail,
    stored_report_sections,
    template_schedulable,
)
from app.services.report_share import (
    REPORT_UNAVAILABLE,
    ReportUnavailableError,
    assemble_report,
    require_report_subject,
)
from app.services.share_link import generate_share_password, hash_share_password_async
from app.services.units import ACCESS_PAUSED_STATUS

router = APIRouter(prefix="/families/{family_id}", tags=["reports"])


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _get_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id)
    return member


def _template_out(t: ReportTemplate) -> ReportTemplateOut:
    return ReportTemplateOut(
        id=t.id,
        member_id=t.member_id,
        name=t.name,
        # The scope the worker would actually send: known keys only, never re-defaulted.
        sections=stored_report_sections(
            t.sections, legacy=t.selection_policy_version is None, hub_ref=None
        ),
        window_days=t.window_days,
        created_at=t.created_at,
        selection_policy_version=t.selection_policy_version,
    )


def _schedule_out(
    s: ReportSchedule,
    template: ReportTemplate,
    prepared_as_of: datetime.datetime | None = None,
) -> ReportScheduleOut:
    last_status = s.last_status or ""
    password_set = bool(s.password_hash) or s.auth_verifier is not None
    if not password_set and last_status not in (
        PASSWORD_REQUIRED_STATUS,
        POLICY_DENIED,
        RECIPIENT_CHANGED_STATUS,
        TEMPLATE_MISSING_STATUS,
        ACCESS_PAUSED_STATUS,
        "Paused: the person is being deleted.",
        REVIEW_REQUIRED_STATUS,
        RESEAL_REQUIRED_STATUS,
    ):
        last_status = PASSWORD_REQUIRED_STATUS
    return ReportScheduleOut(
        id=s.id,
        template_id=s.template_id,
        member_id=template.member_id,
        template_name=template.name,
        recipient_email=s.recipient_email,
        cadence=s.cadence,
        active=s.active,
        password_set=password_set,
        next_run_at=s.next_run_at,
        last_run_at=s.last_run_at,
        last_status=last_status,
        created_at=s.created_at,
        sealed=s.sealing is not None,
        prepared_as_of=prepared_as_of,
    )


async def _prepared_as_of(
    session: AsyncSession, family_id: uuid.UUID, schedule_ids: list[uuid.UUID]
) -> dict[uuid.UUID, datetime.datetime]:
    """The "as of" time of each sealed schedule's prepared (unsent) run, if any."""
    if not schedule_ids:
        return {}
    rows = (
        await session.execute(
            select(ReportScheduleRun.schedule_id, OutwardBlob.as_of)
            .join(OutwardBlob, OutwardBlob.id == ReportScheduleRun.blob_id)
            .where(
                ReportScheduleRun.family_id == family_id,
                ReportScheduleRun.schedule_id.in_(schedule_ids),
                ReportScheduleRun.state == "prepared",
                OutwardBlob.state == BLOB_READY,
            )
        )
    ).all()
    out: dict[uuid.UUID, datetime.datetime] = {}
    for schedule_id, as_of in rows:
        if schedule_id not in out or as_of > out[schedule_id]:
            out[schedule_id] = as_of
    return out


async def _retire_template_runs(
    session: AsyncSession, family_id: uuid.UUID, template_id: uuid.UUID, *, reason: str
) -> None:
    """A template's scope changed or it is going: its sealed schedules' prepared copies were
    built from the old definition, so they go too."""
    schedules = list(
        await session.scalars(
            select(ReportSchedule).where(
                ReportSchedule.family_id == family_id,
                ReportSchedule.template_id == template_id,
                ReportSchedule.sealing.is_not(None),
            )
        )
    )
    for schedule in schedules:
        await retire_schedule_runs(session, schedule, reason=reason)


def _sealed_conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"code": code, "message": message})


SEALED_KEYS_REQUIRED = (
    "sealed_keys_required",
    "Update the app to set this schedule's password on your device.",
)
SEALING_NOT_AVAILABLE = (
    "sealing_not_available",
    "This family's scheduled reports use a server-made password.",
)


def _apply_sealed_keys(schedule: ReportSchedule, keys: SealedScheduleKeys) -> None:
    """A device-made password: the server keeps the salt, parameters, verifier
    and pw_root sealed under DK_Standard, never the password. The sealed pw_root must be
    exactly one standard-slot sealed value: a private-slot or malformed one is refused (422)."""
    from app.security import outward_seal as seal
    from app.services.breakglass import EMERGENCY_KEY_WRAPPED_LEN

    wrapped = keys.wrapped_schedule_key
    if (
        len(wrapped) != EMERGENCY_KEY_WRAPPED_LEN
        or seal.wrapped_value_slot(wrapped) != seal.SLOT_STANDARD
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "schedule_key_invalid", "message": "This schedule's password is invalid."},
        )
    schedule.sealing = SEALING_V1
    schedule.kdf_salt = keys.kdf_salt
    schedule.kdf_params = keys.kdf_params
    schedule.auth_verifier = keys.auth_verifier
    schedule.wrapped_schedule_key = keys.wrapped_schedule_key
    schedule.password_hash = None
    schedule.not_prepared_since = None


def _clear_sealed_keys(schedule: ReportSchedule) -> None:
    schedule.kdf_salt = None
    schedule.kdf_params = None
    schedule.auth_verifier = None
    schedule.wrapped_schedule_key = None


# --- authenticated report assembly ------------------------------------------------


@router.get(
    "/members/{member_id}/report",
    response_model=ReportOut,
    responses={
        404: {
            "description": (
                "The person's report is unavailable (fixed copy; never an identity or "
                "erasure explanation)."
            )
        },
        422: {
            "model": MeasurementWindowErrorResponse
            | MeasurementSummaryRefusalResponse
            | ReportSelectionErrorResponse,
            "description": (
                "Invalid measurement window, summary window too large, or a refused "
                "section selection."
            ),
        },
    },
)
async def get_member_report(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    sections: str | None = Query(
        default=None,
        description=(
            "CSV of section keys. Omitted = the safe default sections; an empty or "
            "unknown selection is refused."
        ),
    ),
    window_days: int | None = Query(default=None, ge=7, le=365),
    tz: str | None = Query(
        default=None, description="IANA time zone; defaults to the account zone, then UTC"
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> ReportOut:
    """Assemble the physician report for the signed-in user — the print/preview path
    (no share link is minted). Same assembler, same Tier-2 exclusion, as a share link."""
    from app.services.private_egress import lock_source_egress_families

    await lock_source_egress_families(session, family_id=family_id, sources=())
    # An explicit `tz` is validated (422); a stored zone that is not a valid IANA name falls
    # back to UTC like a blank one (report_share / hubs zones): the owner gets the report.
    stored_tz = current.user.timezone
    measurement_tz = (
        tz if tz is not None else stored_tz if stored_tz and is_valid_timezone(stored_tz) else None
    )
    try:
        await require_report_subject(session, family_id=family_id, member_id=member_id)
        await _get_member(session, family_id, member_id)
        requested = (
            None if sections is None else [s.strip() for s in sections.split(",") if s.strip()]
        )
        chosen = await require_available_sections(
            session, user_id=current.user.id, family_id=family_id, sections=requested
        )
        parse_measurement_window(None, None, measurement_tz)
        report = await assemble_report(
            session,
            family_id=family_id,
            member_id=member_id,
            sections=chosen,
            principal=current.principal,
            reason="report print/preview",
            window_days=window_days,
            measurement_tz=measurement_tz,
        )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    except ReportSelectionError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, selection_error_detail(exc)
        ) from None
    except MeasurementWindowInvalid:
        raise HTTPException(422, MeasurementWindowErrorOut().model_dump()) from None
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_view,
        family_id=family_id,
        resource=str(member_id),
        reason=f"[{','.join(report.sections)}]"
        + (f" window {window_days}d" if window_days else ""),
    )
    await session.commit()
    return report


@router.post(
    "/members/{member_id}/report-preview",
    response_model=ReportPreviewOut,
    responses={
        404: {
            "description": (
                "Feature not available, the person, condition or hub is not in this family, or "
                "the person's report is unavailable (fixed copy)."
            )
        },
        409: {
            "model": ReportReviewErrorResponse,
            "description": (
                "This session cannot hold a review (report_review_required), a private source "
                "or the current sharing policy refuses."
            ),
        },
        422: {
            "description": (
                "Invalid request, display hints, or a report selection refusal "
                "(report_sections_empty, report_section_unknown, report_sections_null, "
                "report_sections_hub_only)."
            ),
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                            {"$ref": "#/components/schemas/ReportSelectionErrorResponse"},
                        ]
                    }
                }
            },
        },
        429: {"description": "The family's report-work budget is spent; see Retry-After."},
        503: {"description": "Report review is temporarily unavailable; see Retry-After."},
    },
)
async def create_report_preview(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: ReportPreviewRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ReportPreviewOut:
    """Assemble exactly what the doctor will see for this scope and return a
    ten-minute review receipt. Creates no link, password, email or schedule and counts no
    access; the same authority, scope checks and report-work budget as a link mint."""
    from app.services.cost_admission import admit_report_work
    from app.services.private_egress import lock_source_egress_families
    from app.services.report_review import (
        preview_report,
        request_format_preferences,
        resolve_report_scope,
        review_identity,
        review_now,
    )

    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("mint", "report"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    review_identity(current)  # after authority: a stranger or viewer is refused as such
    format_preferences = request_format_preferences(
        current,
        request.headers.get("X-Display-Locale"),
        request.headers.get("X-Display-Timezone"),
    )
    await admit_report_work(redis, family_id)
    now = review_now()
    await session.rollback()
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "reports", PolicyAction("mint", "report")
    )
    if req.hub_ref is not None:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "condition_hubs",
            PolicyAction("mint", "hub"),
        )
    scope = await resolve_report_scope(
        session, current=current, family_id=family_id, member_id=member_id, request=req
    )
    out = await preview_report(
        session,
        current=current,
        family_id=family_id,
        member_id=member_id,
        scope=scope,
        format_preferences=format_preferences,
        now=now,
    )
    await session.commit()  # the boundary's key_unwrap audit; nothing else was written
    return out


# --- saved report templates ---------------------------------------------------------


@router.get("/report-templates", response_model=list[ReportTemplateOut])
async def list_report_templates(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ReportTemplateOut]:
    rows = (
        await session.execute(
            select(ReportTemplate)
            .where(ReportTemplate.family_id == family_id)
            .order_by(ReportTemplate.created_at.desc())
        )
    ).scalars()
    return [_template_out(t) for t in rows]


@router.post(
    "/report-templates",
    responses={
        409: {
            "model": ReportReviewErrorResponse,
            "description": (
                "The supplied review receipt is missing its session, expired or for another "
                "scope (report_review_required / report_changed). Nothing was saved."
            ),
        },
        429: {"description": "The family's report-work budget is spent; see Retry-After."},
    },
    response_description="Original create result or previously committed acknowledgement",
    response_model=ReportTemplateOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_report_template(
    family_id: uuid.UUID,
    request: Request,
    req: ReportTemplateCreate,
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
) -> ReportTemplateOut:
    # A review is a report assembly, admitted before any lock or lookup. A keyed
    # replay assembles nothing (reserve() answers it below), so it spends no report-work budget
    # and cannot meet a 429 in place of its original 201.
    endpoint = form_endpoint("report_template", family_id)
    if req.review_token is not None and not await receipt_exists(
        session, request, current.user_id, endpoint, resource=ReportTemplate
    ):
        await _admit_review(session, current, family_id, redis)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await refresh_current_user(session, current)
    await require_family_member(family_id, current, session)
    # A keyed retry replays the original create, never a second review of a receipt that may
    # have expired since (the refusals below roll the reservation back with everything else).
    reservation = await reserve(
        session, request, current.user_id, endpoint, resource=ReportTemplate
    )
    if isinstance(reservation, Replayed):
        row = await session.get(ReportTemplate, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "report template not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        result = _template_out(row)
        await session.commit()
        return result
    await _get_member(session, family_id, req.member_id)
    # Omitted = the available safe defaults, stored explicitly (never blank).
    chosen = await require_available_sections(
        session, user_id=current.user.id, family_id=family_id, sections=req.sections
    )
    policy = None
    if req.review_token is not None:
        policy = await _review_template(
            session,
            request,
            current,
            family_id,
            req.member_id,
            chosen,
            req.window_days,
            req.review_token,
        )
    template = ReportTemplate(
        family_id=family_id,
        member_id=req.member_id,
        name=req.name.strip(),
        sections=",".join(chosen),
        window_days=req.window_days,
        selection_policy_version=policy,
        created_by_user_id=current.user.id,
    )
    session.add(template)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_template_create,
        family_id=family_id,
        resource=str(template.id),
        details=AuditDetails(related_ids=(req.member_id,)),
    )
    if reservation is not None:
        reservation.resource_id = template.id
    await session.commit()
    await publish_change(redis, family_id, "report-templates")
    return _template_out(template)


async def _admit_review(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID, redis: Any
) -> None:
    """A template review needs the review identity and mint authority, then the family's
    report-work budget, all before any family lock (Redis is never awaited under one)."""
    from app.services.cost_admission import admit_report_work
    from app.services.report_review import review_identity

    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "reports", PolicyAction("mint", "report")
    )
    review_identity(current)
    await admit_report_work(redis, family_id)
    await session.rollback()


async def _review_template(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    sections: list[str],
    window_days: int | None,
    review_token: str,
) -> str:
    """Under the caller's family freeze: the receipt must review exactly this person, sections
    and window, with no condition or hub scope (which cannot bless a broader definition)."""
    from app.services.report_review import (
        request_format_preferences,
        require_review,
        review_now,
    )

    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "reports", PolicyAction("mint", "report")
    )
    await require_review(
        session,
        current=current,
        family_id=family_id,
        member_id=member_id,
        scope=ReportScope(tuple(sections), tuple(sections), frozenset(), None, window_days, 0),
        review_token=review_token,
        format_preferences=request_format_preferences(
            current,
            request.headers.get("X-Display-Locale"),
            request.headers.get("X-Display-Timezone"),
        ),
        now=review_now(),
        template=True,
    )
    return DOCTOR_SELECTION_POLICY


def _scope_widens(template: ReportTemplate, data: dict[str, Any]) -> bool:
    """Would this edit send a scheduled recipient more than before? Another
    person's report, a section the template lacked, or a window that is not strictly shorter
    (null means each section's own default, which can be longer than any fixed window)."""
    if "member_id" in data and data["member_id"] != template.member_id:
        return True
    if "sections" in data and set(data["sections"]) - set(template_sections(template)):
        return True
    if "window_days" not in data or data["window_days"] == template.window_days:
        return False
    old, new = template.window_days, data["window_days"]
    return old is None or new is None or new > old


async def _live_schedules(
    session: AsyncSession, family_id: uuid.UUID, template_id: uuid.UUID
) -> list[ReportSchedule]:
    return list(
        await session.scalars(
            select(ReportSchedule)
            .where(
                ReportSchedule.family_id == family_id,
                ReportSchedule.template_id == template_id,
                ReportSchedule.active.is_(True),
            )
            .execution_options(populate_existing=True)
        )
    )


async def _template_schedules(
    session: AsyncSession, family_id: uuid.UUID, template_id: uuid.UUID, user_id: uuid.UUID
) -> list[ReportSchedule]:
    """Every schedule on the template, live or paused, that ``user_id`` did not set up."""
    return list(
        await session.scalars(
            select(ReportSchedule)
            .where(
                ReportSchedule.family_id == family_id,
                ReportSchedule.template_id == template_id,
                or_(
                    ReportSchedule.created_by_user_id.is_(None),
                    ReportSchedule.created_by_user_id != user_id,
                ),
            )
            .execution_options(populate_existing=True)
        )
    )


def _set_status(schedule: ReportSchedule, last_status: str) -> None:
    """A pause for its creator's review keeps its status until the creator
    resumes it: the status is what makes resuming creator-only."""
    if schedule.active or schedule.last_status != REVIEW_REQUIRED_STATUS:
        schedule.last_status = last_status


@router.patch(
    "/report-templates/{template_id}",
    response_model=ReportTemplateOut,
    responses={
        **SHARING_RESPONSES,
        409: {
            "model": ReportReviewErrorResponse,
            "description": (
                "The supplied review receipt is missing its session, expired or for another "
                "scope (report_review_required / report_changed). Nothing was changed."
            ),
        },
        429: {"description": "The family's report-work budget is spent; see Retry-After."},
    },
)
async def update_report_template(
    family_id: uuid.UUID,
    template_id: uuid.UUID,
    req: ReportTemplateUpdate,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ReportTemplateOut:
    data = req.model_dump(exclude_unset=True)
    review_token = data.pop("review_token", None)
    # A live schedule mails this template's scope on every run, so widening it is a new outward
    # share: the same proof as creating the schedule. Waits on Redis, so it
    # precedes the lock.
    sharing_proved = False
    unlocked = await session.get(ReportTemplate, template_id)
    if (
        unlocked is not None
        and unlocked.family_id == family_id
        and _scope_widens(unlocked, data)
        and await _live_schedules(session, family_id, template_id)
    ):
        await require_sharing_auth(request, current, session, redis, family_id)
        sharing_proved = True
    if review_token is not None:
        await _admit_review(session, current, family_id, redis)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await refresh_current_user(session, current)
    await require_family_member(family_id, current, session)
    template = await session.get(ReportTemplate, template_id, populate_existing=True)
    if template is None or template.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "template not found")
    widened = _scope_widens(template, data)
    live = await _live_schedules(session, family_id, template_id) if widened else []
    # Someone else's schedule waits for its creator to review the wider scope and resume it;
    # a paused one too, or it would send the wider scope the moment anyone resumed it.
    paused = (
        await _template_schedules(session, family_id, template_id, current.user_id)
        if widened
        else []
    )
    if live and not sharing_proved:
        raise recent_auth_required("sharing")  # changed since the unlocked look
    # Compare the concrete old and new definition before any mutation.
    member_id = data.get("member_id", template.member_id)
    if member_id != template.member_id:
        # Re-pointing a saved report is a new person's report: mint authority, a live person.
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("mint", "report"),
        )
        await _get_member(session, family_id, member_id)
    sections = (
        await require_available_sections(
            session, user_id=current.user.id, family_id=family_id, sections=data["sections"]
        )
        if "sections" in data  # the schema refuses null, [] and unknown keys
        else template_sections(template)
    )
    window_days = data["window_days"] if "window_days" in data else template.window_days
    scope_changed = (member_id, sections, window_days) != (
        template.member_id,
        template_sections(template),
        template.window_days,
    )
    # A receipt reviews the definition AS EDITED; a stale or narrower one refuses, atomically.
    policy = template.selection_policy_version
    if review_token is not None:
        policy = await _review_template(
            session,
            request,
            current,
            family_id,
            member_id,
            sections,
            window_days,
            review_token,
        )
    elif scope_changed:
        policy = None
    if "name" in data and data["name"]:
        template.name = data["name"].strip()
    template.member_id = member_id
    if "sections" in data:
        template.sections = ",".join(sections)
    template.window_days = window_days
    template.selection_policy_version = policy
    for sched in paused:
        if not sched.active:
            sched.last_status = REVIEW_REQUIRED_STATUS
    pause_count = 0
    if scope_changed:
        # Every actual scope change pauses every live schedule on it, reviewed or not; a
        # review never resumes one. Earlier pauses keep their own status.
        paused_rows = cast(
            CursorResult[Any],
            await session.execute(
                update(ReportSchedule)
                .where(
                    ReportSchedule.family_id == family_id,
                    ReportSchedule.template_id == template_id,
                    ReportSchedule.active.is_(True),
                )
                .values(active=False, last_status=REVIEW_REQUIRED_STATUS)
                .execution_options(synchronize_session="fetch")
            ),
        )
        pause_count = paused_rows.rowcount
        await _retire_template_runs(session, family_id, template_id, reason="template edited")
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_template_update,
        family_id=family_id,
        resource=str(template.id),
        details=AuditDetails(related_ids=(template.member_id,)),
    )
    await session.commit()
    await publish_change(redis, family_id, "report-templates")
    if paused or pause_count:
        await publish_change(redis, family_id, "report-schedules")
    return _template_out(template)


@router.delete("/report-templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_report_template(
    family_id: uuid.UUID,
    template_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    template = await session.get(ReportTemplate, template_id, populate_existing=True)
    if template is None or template.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "template not found")
    await _retire_template_runs(session, family_id, template_id, reason="template deleted")
    await session.delete(template)  # FK cascades this template's schedules
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_template_delete,
        family_id=family_id,
        resource=str(template.id),
        details=AuditDetails(related_ids=(template.member_id,)),
    )
    await session.commit()
    await publish_change(redis, family_id, "report-templates")
    await publish_change(redis, family_id, "report-schedules")


# --- scheduled report emails ---------------------------------------------------------


@router.get("/report-schedules", response_model=list[ReportScheduleOut])
async def list_report_schedules(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ReportScheduleOut]:
    rows = (
        await session.execute(
            select(ReportSchedule, ReportTemplate)
            .join(ReportTemplate, ReportSchedule.template_id == ReportTemplate.id)
            .where(ReportSchedule.family_id == family_id)
            .order_by(ReportSchedule.created_at.desc())
        )
    ).all()
    prepared = await _prepared_as_of(
        session, family_id, [s.id for (s, _) in rows if s.sealing is not None]
    )
    return [_schedule_out(s, t, prepared.get(s.id)) for (s, t) in rows]


@router.post(
    "/report-schedules",
    responses={**FOREGROUND_KDF_RESPONSES, **SHARING_RESPONSES},
    response_description="Original create result or previously committed acknowledgement",
    response_model=ReportScheduleCreated,
    status_code=status.HTTP_201_CREATED,
)
async def create_report_schedule(
    family_id: uuid.UUID,
    req: ReportScheduleCreate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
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
) -> ReportScheduleCreated:
    """Schedule a saved report to be re-sent by email. Each run mints a fresh
    password-protected report LINK — the report itself never rides the email."""
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("mint", "report"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    user_id = current.user_id
    await require_sharing_auth(request, current, session, redis, family_id)
    from app.security.tno_metadata import is_tno_v3_family

    # A device-held family's schedule is sealed on a device; the server neither
    # makes nor sees its password. A server-custody family keeps today's server password.
    # Its keys are bound to the schedule id, so a create carries none: the schedule starts
    # password-required (it sends nothing) until the device's update sets them.
    sealed_family = bool(await is_tno_v3_family(session, family_id))
    # A retry can need a replacement even if its new body unchecked the box.
    prepare_password = not sealed_family and (
        req.shows_password or bool(request.headers.get("Idempotency-Key"))
    )
    await session.rollback()
    password = generate_share_password() if prepare_password else None
    password_hash = (
        await hash_share_password_async(
            password, family_id=family_id, family_engine=family_kdf_engine(session)
        )
        if password
        else None
    )
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    from app.models.family_key import FamilyKey

    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    # Strict mode refuses only a server-password schedule; a sealed one needs no server key.
    if fk is not None and fk.strict_tno and not sealed_family:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "strict_tno_schedules_disabled",
                "message": (
                    "This scheduled report can't run while 72-hour recovery is turned off."
                ),
            },
        )
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(user_id), family_id, "reports", PolicyAction("mint", "report")
    )
    reservation = await reserve(
        session,
        request,
        user_id,
        form_endpoint("report_schedule", family_id),
        subject={ReportSchedule.template_id: req.template_id},
    )
    if isinstance(reservation, Replayed):
        schedule = await _locked_schedule(session, family_id, reservation.resource_id)
        template = await session.get(ReportTemplate, schedule.template_id, populate_existing=True)
        if template is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "template not found")
        # Body-free receipts cannot recover the first password. Reissue it for the same
        # schedule; a paused create stays paused even if the retry changes the opt-in.
        if schedule.sealing is not None:
            # A sealed schedule's password is set by its device's update, never by a retry.
            password = None
        elif schedule.password_hash:
            schedule.password_hash = password_hash
            _set_status(schedule, "Password set. Future links use the new password.")
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(user_id),
                action=AuditAction.report_schedule_update,
                family_id=family_id,
                resource=str(schedule.id),
                reason="schedule password re-issued on create retry",
            )
        else:
            password = None
        await session.commit()
        await publish_change(redis, family_id, "report-schedules")
        return ReportScheduleCreated(
            **_schedule_out(schedule, template).model_dump(), password=password
        )

    template = await session.get(ReportTemplate, req.template_id, populate_existing=True)
    if template is None or template.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "template not found")
    if not template_schedulable(template, manual=True):
        # Only a reviewed definition starts sending (after reserve, so this
        # definite refusal also unlocks a frozen outcome-unknown create draft).
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "report_review_required", "message": REVIEW_REQUIRED_STATUS},
        )
    if not req.shows_password or sealed_family:
        password, password_hash = None, None
    schedule = ReportSchedule(
        family_id=family_id,
        template_id=template.id,
        password_hash=password_hash,
        last_status="" if password else PASSWORD_REQUIRED_STATUS,
        recipient_email=req.recipient_email,
        cadence=req.cadence,
        active=True,
        next_run_at=first_run_at(req.cadence),
        created_by_user_id=user_id,
    )
    if sealed_family:
        # Sealed, with no password yet: the cron skips it and nothing is mailed.
        schedule.sealing = SEALING_V1
    session.add(schedule)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user_id),
        action=AuditAction.report_schedule_create,
        family_id=family_id,
        resource=str(schedule.id),
        details=AuditDetails(related_ids=(template.id, template.member_id)),
    )
    await session.flush()
    if reservation is not None:
        reservation.resource_id = schedule.id
    await session.commit()
    await publish_change(redis, family_id, "report-schedules")
    return ReportScheduleCreated(
        **_schedule_out(schedule, template).model_dump(), password=password
    )


async def _locked_schedule(
    session: AsyncSession, family_id: uuid.UUID, schedule_id: uuid.UUID
) -> ReportSchedule:
    # The caller holds the family advisory lock first, as does the cron. Refresh
    # any instance in the identity map so a concurrent replacement cannot be lost.
    schedule = (
        await session.execute(
            select(ReportSchedule)
            .where(ReportSchedule.id == schedule_id, ReportSchedule.family_id == family_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "schedule not found")
    return schedule


@router.post(
    "/report-schedules/{schedule_id}/password",
    responses=FOREGROUND_KDF_RESPONSES,
    response_model=ReportSchedulePasswordOut,
)
async def replace_report_schedule_password(
    family_id: uuid.UUID,
    schedule_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ReportSchedulePasswordOut:
    """Replace the password for future sends, returning it only in this response. A
    device-held family sets a new password on a device instead (PATCH ``sealed_keys``)."""
    from app.security.tno_metadata import is_tno_v3_family

    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("write", "report"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    if await is_tno_v3_family(session, family_id):
        raise _sealed_conflict(*SEALED_KEYS_REQUIRED)
    user_id = current.user_id
    await session.rollback()
    password = generate_share_password()
    password_hash = await hash_share_password_async(
        password, family_id=family_id, family_engine=family_kdf_engine(session)
    )
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    from app.models.family_key import FamilyKey

    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    if fk is not None and fk.strict_tno:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "strict_tno_schedules_disabled",
                "message": (
                    "This scheduled report can't run while 72-hour recovery is turned off."
                ),
            },
        )
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(user_id), family_id, "reports", PolicyAction("write", "report")
    )
    schedule = await _locked_schedule(session, family_id, schedule_id)
    schedule.password_hash = password_hash
    schedule.delivery_failures = 0
    _set_status(schedule, "Password set. Future links use the new password.")
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_schedule_update,
        family_id=family_id,
        resource=str(schedule.id),
        reason="schedule password replaced",
    )
    await session.commit()
    await publish_change(redis, family_id, "report-schedules")
    return ReportSchedulePasswordOut(password=password)


CREATOR_REVIEW_MESSAGE = (
    "The saved report's sections changed. Only the person who set up this schedule can resume it."
)


def _recipient_changes(schedule: ReportSchedule, recipient: str) -> bool:
    return recipient != schedule.recipient_email.strip().lower()


@router.patch(
    "/report-schedules/{schedule_id}",
    response_model=ReportScheduleOut,
    responses={
        **SHARING_RESPONSES,
        409: {
            "description": (
                "Resume refused: the saved report holds sections that need review "
                "(detail.code report_review_required)."
            )
        },
    },
)
async def update_report_schedule(
    family_id: uuid.UUID,
    schedule_id: uuid.UUID,
    req: ReportScheduleUpdate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ReportScheduleOut:
    data = req.model_dump(exclude_unset=True)
    # A new recipient is a new outward share of the same report: creating one needs the sharing
    # proof, so re-pointing one does too. Waits on Redis, so it precedes the lock.
    sharing_proved = False
    if data.get("recipient_email"):
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("write", "report"),
        )
        unlocked = await session.get(ReportSchedule, schedule_id)
        if (
            unlocked is not None
            and unlocked.family_id == family_id
            and _recipient_changes(unlocked, data["recipient_email"])
        ):
            await require_sharing_auth(request, current, session, redis, family_id)
            sharing_proved = True
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    from app.models.family_key import FamilyKey

    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    await refresh_current_user(session, current)
    # Pausing is access-reducing cleanup; other edits may enable future delivery.
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("revoke" if data == {"active": False} else "write", "report"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    schedule = await _locked_schedule(session, family_id, schedule_id)
    from app.security.boundary import CUSTODY_TNO_V3

    sealed_family = fk is not None and fk.custody_mode == CUSTODY_TNO_V3
    if req.sealed_keys is not None and not sealed_family:
        raise _sealed_conflict(*SEALING_NOT_AVAILABLE)
    unsealed = schedule.sealing is None and req.sealed_keys is None
    if unsealed and data != {"active": False}:
        if fk is not None and fk.strict_tno:
            # Strict mode refuses only a schedule with a server-made password.
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "strict_tno_schedules_disabled",
                    "message": (
                        "This scheduled report can't run while 72-hour recovery is turned off."
                    ),
                },
            )
        if sealed_family:
            raise _sealed_conflict(*SEALED_KEYS_REQUIRED)
    if data.get("active"):
        await require_target_policy(
            session,
            PolicyActor(schedule.created_by_user_id),
            family_id,
            "reports",
            PolicyAction("execute", "report"),
        )
    template = await session.get(ReportTemplate, schedule.template_id, populate_existing=True)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "template not found")
    if (
        data.get("active")
        and not schedule.active
        and schedule.last_status == REVIEW_REQUIRED_STATUS
        and schedule.created_by_user_id != current.user_id
    ):
        # Paused because someone widened its saved report: its creator decides.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "report_review_required", "message": CREATOR_REVIEW_MESSAGE},
        )
    if (
        data.get("active")
        and not schedule.active
        and not template_schedulable(template, manual=True)
    ):
        # Only a reviewed (doctor-v1) definition may be resumed by hand; Resume never
        # revives a migration or scope-edit pause, and legacy-safe cannot be newly started.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "report_review_required", "message": REVIEW_REQUIRED_STATUS},
        )
    recipient_changed = False
    schedule.delivery_failures = 0  # any edit gives the email a fresh set of attempts
    if data.get("recipient_email"):
        recipient_changed = _recipient_changes(schedule, data["recipient_email"])
        if recipient_changed and not sharing_proved:  # changed since the unlocked look
            raise recent_auth_required("sharing")
        schedule.recipient_email = data["recipient_email"]
        if recipient_changed:
            schedule.password_hash = None
            _clear_sealed_keys(schedule)
            _set_status(schedule, RECIPIENT_CHANGED_STATUS)
    if req.sealed_keys is not None:
        _apply_sealed_keys(schedule, req.sealed_keys)
        _set_status(schedule, "Password set. Future links use the new password.")
    if data.get("cadence"):
        schedule.cadence = data["cadence"]
        schedule.next_run_at = next_run_after(_now(), data["cadence"])
    if "active" in data and data["active"] is not None:
        schedule.active = data["active"]
        # Reactivating a long-paused schedule must not fire instantly off a stale
        # next_run_at — it resumes one full cadence period from now. (SQLite returns
        # naive datetimes; pin to UTC before comparing.)
        next_at = schedule.next_run_at
        if next_at.tzinfo is None:
            next_at = next_at.replace(tzinfo=datetime.UTC)
        if schedule.active and next_at <= _now():
            schedule.next_run_at = next_run_after(_now(), schedule.cadence)
    if schedule.sealing is not None:
        # Any edit, pause or new password makes the prepared copy stale: a device rebuilds it.
        await retire_schedule_runs(session, schedule, reason="schedule edited")
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_schedule_update,
        family_id=family_id,
        resource=str(schedule.id),
        details=AuditDetails(related_ids=(template.id, template.member_id)),
    )
    await session.commit()
    await publish_change(redis, family_id, "report-schedules")
    return _schedule_out(schedule, template)


@router.delete("/report-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_report_schedule(
    family_id: uuid.UUID,
    schedule_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    schedule = await session.get(ReportSchedule, schedule_id, populate_existing=True)
    if schedule is None or schedule.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "schedule not found")
    template = await session.get(ReportTemplate, schedule.template_id, populate_existing=True)
    await retire_schedule_runs(session, schedule, reason="schedule deleted")
    await session.delete(schedule)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.report_schedule_delete,
        family_id=family_id,
        resource=str(schedule.id),
        details=AuditDetails(related_ids=(template.id, template.member_id) if template else ()),
    )
    await session.commit()
    await publish_change(redis, family_id, "report-schedules")
