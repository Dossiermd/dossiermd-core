"""Site administration — the operator console (``admin_users`` realm).

Instance-wide stats, a patient-user directory (activate/deactivate), an
admin-account directory (super_admin manages other operators), the feature-flag
registry, external-catalog ingestion controls, and the **global** audit log (all
families + system events the per-family view can't show). All actions are audited
and gated by the separate admin realm (``require_admin`` / ``require_admin_role``),
NOT by patient ``is_superuser``. This is the self-hoster's control panel, distinct
from the per-family owner/admin role and served by the standalone ``admin/`` app.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Any, Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_auth import _STEP_UP_REFUSAL, StepUpReceipt, account_out
from app.audit.log import audit_entry_fields, record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    OFFSET_MAX,
    CurrentAdmin,
    get_dispatcher,
    get_redis,
    require_admin,
    require_admin_role,
)
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.api_key import ApiUsageDaily, PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.document import Document, DocumentCollection
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import FamilyMember, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.lab import LabPanel
from app.models.measurement import Measurement, MeasurementChunk
from app.models.medical_code import CodeSourceStatus, MedicalCode
from app.models.nutrition import FoodCatalogItem, FoodSourceStatus
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.share import SharedRecord, ShareStatus
from app.models.supplement import SupplementCatalogItem, SupplementSourceStatus
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.schemas import (
    AdminAccountCreate,
    AdminAccountOut,
    AdminAccountUpdate,
    AdminApiUsageOut,
    AdminApiUsagePoint,
    AdminStats,
    AdminUserOut,
    AdminUserUpdate,
    AuditEntryOut,
    AuditErrorOut,
    AuditValidationErrorOut,
    CodeImportRequest,
    CodeSourceStatusOut,
    FeatureFlagCreate,
    FeatureFlagOut,
    FeatureFlagRules,
    FeatureFlagUpdate,
    FoodImportRequest,
    FoodSourceStatusOut,
    IntegrationAdminOut,
    IntegrationAdminUpdate,
    SupplementImportRequest,
    SupplementSourceStatusOut,
)
from app.security.passwords import hash_password_async
from app.services import admin_factors, family_owner
from app.services.admin_bootstrap import lock_bootstrap_marker
from app.services.admin_directory import lock_directory, refuse_last_super_admin_locked
from app.services.admin_sessions import (
    record_operator_notice_locked,
    revoke_operator_sessions_locked,
)
from app.services.ai_egress import EgressVerdict, ai_service_client
from app.services.audit_retention import (
    AuditPruneError,
    AuditRetentionFloorError,
    AuditRetentionPolicyError,
    OperatorPruneRequest,
    get_audit_retention,
    prune_audit_log,
    set_audit_retention_locked,
)
from app.services.catalog_releases import refreshed_on, update_available
from app.services.cost_admission import admit_operator_privileged
from app.services.email import spawn_email
from app.services.erasure.cut import MembershipChangedError
from app.services.erasure.guard import pending_login_erasure
from app.services.erasure.login import LoginErasurePendingError, erase_login
from app.services.erasure.outbox import STUCK_AFTER_ATTEMPTS
from app.services.feature_flags import ensure_known_flags
from app.services.instance_settings import (
    AI_CHAT_KEY,
    get_ai_chat_config,
    set_setting,
)
from app.services.integration_registry import (
    INTEGRATIONS,
    IntegrationDef,
    ensure_integration_flags,
    flag_key,
    get_integration,
    integration_configured,
    is_available,
    is_switched_off,
)
from app.services.password_screening import check_new_password
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.response import RESPONSE_SIDE_ACTIONS
from app.tasks import TaskDispatcher, wake_erasure_safely

# Food sources whose status the admin panel surfaces, with how they're refreshed.
_FOOD_SOURCES = {
    "off": "Open Food Facts — bulk import (CLI) + daily delta auto-update",
    "usda": "USDA FoodData Central — bulk import (CLI); re-import to refresh",
}

# Medical code systems for the coded-condition picker, with how they're sourced.
_CODE_SOURCES = {
    "icd10": "ICD-10-CM — CMS codes file (public domain); import the codes .txt",
    "snomed": "SNOMED CT — your licensed RF2 release (sct2_Description); import that file",
    "loinc": "LOINC — Regenstrief release zip (Loinc.csv); requires accepting the LOINC licence",
}
_SUPPLEMENT_SOURCES = {
    "dsld": "NIH DSLD — dietary supplement labels (ingredients + UNIIs); import the dump from ODS",
}
_SECOPS_AUDIT_ACTIONS = tuple(a for a in AuditAction if a.value.startswith("secops_"))

router = APIRouter(prefix="/admin", tags=["admin"])
logger = logging.getLogger("dossiermd.admin")


async def _count(session: AsyncSession, model: type[Any], *where: Any) -> int:
    stmt = select(func.count()).select_from(model)
    for w in where:
        stmt = stmt.where(w)
    return int((await session.execute(stmt)).scalar_one())


# The fresh operator step-up every privileged mutation consumes.


async def _consume_step_up(
    session: AsyncSession,
    current: CurrentAdmin,
    receipt: str | None,
    purpose: str,
    target: uuid.UUID | str,
    *,
    admin_id: uuid.UUID | None = None,
) -> AdminUser:
    # ``admin_id`` is for a caller that runs after a rollback (an erasure's family-set retry
    # expires ``current.admin``, and reading it then lazy-loads outside the async greenlet).
    return await admin_factors.consume_operator_step_up_locked(
        session,
        admin_id=admin_id or current.admin.id,
        session_id=current.session_id,
        receipt=receipt,
        purpose=purpose,
        target=target,
        now=datetime.datetime.now(datetime.UTC),
    )


@router.get("/stats", response_model=AdminStats)
async def admin_stats(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> AdminStats:
    """Instance-wide totals."""
    storage = (
        await session.execute(select(func.coalesce(func.sum(Document.size_bytes), 0)))
    ).scalar_one()
    return AdminStats(
        users=await _count(session, User),
        active_users=await _count(session, User, User.is_active.is_(True)),
        superusers=await _count(session, User, User.is_superuser.is_(True)),
        admins=await _count(session, AdminUser),
        feature_flags=await _count(session, FeatureFlag),
        members=await _count(session, FamilyMember),
        records=await _count(session, MedicalRecord),
        # A scan series counts as one document, not one per slice: loose files
        # (no collection) + the number of collections.
        documents=(
            await _count(session, Document, Document.collection_id.is_(None))
            + await _count(session, DocumentCollection)
        ),
        storage_bytes=int(storage),
        # Rows + readings packed into chunks (Tier-0 counts — no decrypt), so the
        # instance figure doesn't collapse ~100x after measurement compaction.
        measurements=(
            await _count(session, Measurement)
            + int(
                (
                    await session.execute(
                        select(func.coalesce(func.sum(MeasurementChunk.count), 0))
                    )
                ).scalar()
                or 0
            )
        ),
        lab_panels=await _count(session, LabPanel),
        events=await _count(session, CalendarEvent),
        connections=await _count(
            session, UnitConnection, UnitConnection.status == ConnectionStatus.accepted
        ),
        shares=await _count(session, SharedRecord, SharedRecord.status == ShareStatus.active),
        audit_events=await _count(session, AuditLog),
    )


@router.get("/api-usage", response_model=AdminApiUsageOut)
async def admin_api_usage(
    days: int = 30,
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> AdminApiUsageOut:
    """Instance-wide public-API usage — active token count +
    a requests/errors series summed across every token, from the durable rollup
    table (fed nightly by ``api_usage_rollup_job``; today's traffic isn't reflected
    until the next rollup). Backend hook for the operator console's API panel."""
    days = max(1, min(days, 90))
    since = datetime.date.today() - datetime.timedelta(days=days)
    active_tokens = await _count(
        session, PersonalAccessToken, PersonalAccessToken.revoked_at.is_(None)
    )
    rows = (
        await session.execute(
            select(
                ApiUsageDaily.day,
                func.sum(ApiUsageDaily.requests),
                func.sum(ApiUsageDaily.errors),
            )
            .where(ApiUsageDaily.day >= since)
            .group_by(ApiUsageDaily.day)
            .order_by(ApiUsageDaily.day.asc())
        )
    ).all()
    return AdminApiUsageOut(
        active_tokens=active_tokens,
        points=[
            AdminApiUsagePoint(day=day, requests=int(req or 0), errors=int(err or 0))
            for day, req, err in rows
        ],
    )


def mask_email(email: str) -> str:
    """``a•••@example.com``: enough to tell two logins apart, not enough to contact one."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"


@router.get("/users", response_model=list[AdminUserOut])
async def admin_users(
    q: str | None = Query(default=None, description="Filter by email/name substring."),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=OFFSET_MAX),
    current: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[AdminUserOut]:
    """Patient logins, newest first. The support role sees each address masked, as SecOps
    shows it; every listing is audited, never with the search text."""
    stmt = select(User, pending_login_erasure(User.id))
    if q:
        # Literal search text: `%` and `_` match themselves, not any run or character.
        escaped = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        stmt = stmt.where(
            func.lower(User.email).like(like, escape="\\")
            | func.lower(User.display_name).like(like, escape="\\")
        )
    stmt = stmt.order_by(User.created_at.desc()).limit(limit).offset(offset)
    users = (await session.execute(stmt)).all()
    reveal = current.admin.role != AdminRole.support
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_user_list,
        family_id=None,
    )
    await session.commit()
    return [
        AdminUserOut(
            id=u.id,
            email=u.email if reveal else mask_email(u.email),
            display_name=u.display_name,
            is_active=u.is_active,
            erasure_pending=pending,
            email_verified=u.email_verified_at is not None,
            is_superuser=u.is_superuser,
            created_at=u.created_at,
        )
        for u, pending in users
    ]


ErasureStatus = Literal["accepted", "running", "retrying", "completed", "stuck"]


class AdminErasureOut(BaseModel):
    id: uuid.UUID
    request_id: uuid.UUID
    scope: Literal["family", "person", "login"]
    kind: str | None = None
    status: str
    attempts: int
    last_error: str | None
    accepted_at: datetime.datetime


class AdminEraseRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def nonblank_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason is required")
        return value.strip()


class AdminEraseOut(BaseModel):
    request_id: uuid.UUID
    ownerless_families: list[uuid.UUID] = Field(default_factory=list)


def _admin_erasure_out(req: ErasureRequest) -> AdminErasureOut:
    return AdminErasureOut(
        id=req.id,
        request_id=req.id,
        scope=req.scope,
        status=req.status,
        attempts=req.attempts,
        last_error=req.last_error,
        accepted_at=req.accepted_at,
    )


def _admin_effect_out(effect: ErasureSideEffect, req: ErasureRequest) -> AdminErasureOut:
    return AdminErasureOut(
        id=effect.id,
        request_id=req.id,
        scope=req.scope,
        kind=effect.kind,
        status="completed"
        if effect.completed_at is not None
        else ("stuck" if effect.attempts >= STUCK_AFTER_ATTEMPTS else "retrying"),
        attempts=effect.attempts,
        last_error=effect.last_error,
        accepted_at=req.accepted_at,
    )


@router.get("/erasure-requests", response_model=list[AdminErasureOut])
async def admin_erasure_requests(
    status: ErasureStatus = "stuck",
    _: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
) -> list[AdminErasureOut]:
    requests = (
        await session.execute(select(ErasureRequest).where(ErasureRequest.status == status))
    ).scalars()
    rows = [_admin_erasure_out(req) for req in requests]
    # Side effects have no status column; unfinished effects below the failure cap
    # remain eligible for retry even when their parent request has completed.
    effect_status = case(
        (ErasureSideEffect.completed_at.is_not(None), "completed"),
        (ErasureSideEffect.attempts >= STUCK_AFTER_ATTEMPTS, "stuck"),
        else_="retrying",
    )
    effects = (
        await session.execute(
            select(ErasureSideEffect, ErasureRequest)
            .join(ErasureRequest, ErasureRequest.id == ErasureSideEffect.request_id)
            .where(effect_status == status)
        )
    ).all()
    rows.extend(_admin_effect_out(effect, req) for effect, req in effects)
    return sorted(rows, key=lambda row: (row.accepted_at, row.id))


@router.post(
    "/erasure-requests/{request_id}/retry",
    response_model=AdminErasureOut,
    responses={403: {"model": AuditErrorOut, "description": "Fresh operator step-up required"}},
)
async def admin_erasure_retry(
    request_id: uuid.UUID,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AdminErasureOut:
    await _consume_step_up(session, current, receipt, "destructive", request_id)
    req = (
        await session.execute(
            select(ErasureRequest).where(ErasureRequest.id == request_id).with_for_update()
        )
    ).scalar_one_or_none()
    effect = None
    if req is not None:
        if req.status != "stuck" or req.completed_at is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "erasure is not stuck")
        req.status, req.attempts = "retrying", 0
        req.next_attempt_at = datetime.datetime.now(datetime.UTC)
        req.heartbeat_at, req.last_error = None, None
        result = _admin_erasure_out(req)
    else:
        effect = (
            await session.execute(
                select(ErasureSideEffect)
                .where(ErasureSideEffect.id == request_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if effect is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "erasure not found")
        if effect.completed_at is not None or effect.attempts < STUCK_AFTER_ATTEMPTS:
            raise HTTPException(status.HTTP_409_CONFLICT, "side effect is not stuck")
        effect.attempts, effect.last_error = 0, None
        effect.next_attempt_at = datetime.datetime.now(datetime.UTC)
        req = await session.get(ErasureRequest, effect.request_id)
        assert req is not None  # noqa: S101 — side effect's parent FK
        result = _admin_effect_out(effect, req)
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_erasure_retry,
        resource=f"erasure{'-side-effect' if effect else ''}:{request_id}",
    )
    await session.commit()
    return result


@router.post(
    "/users/{user_id}/erase",
    response_model=AdminEraseOut,
    status_code=202,
    responses={403: {"model": AuditErrorOut, "description": "Fresh operator step-up required"}},
)
async def admin_erase_user(
    user_id: uuid.UUID,
    req: AdminEraseRequest,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    receipt: str | None = StepUpReceipt,
) -> AdminEraseOut:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    admin_id, version = current.admin.id, current.admin.token_version

    async def prepare(_memberships: dict[uuid.UUID, list[Membership]]) -> str:
        # Under the erasure locks, before any write: the fresh receipt, the live session and
        # the role are rechecked on the locked operator row.
        # Irreversible erasure has its own purpose, so a receipt
        # minted to (de)activate this login can never erase it.
        admin = await _consume_step_up(
            session, current, receipt, "patient_erase", user_id, admin_id=admin_id
        )
        if admin.token_version != version:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "session expired, please sign in again"
            )
        if admin.role != AdminRole.super_admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "requires super_admin role or higher")
        return req.reason

    try:
        parent, _, _ = await erase_login(
            session,
            user,
            via="operator",
            actor_id=str(admin_id),
            reason=req.reason,
            prepare=prepare,
        )
    except LoginErasurePendingError:
        raise HTTPException(status.HTTP_409_CONFLICT, "erasure already requested") from None
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "erasure target not found") from exc
    except MembershipChangedError:
        raise HTTPException(status.HTTP_409_CONFLICT, "membership_changed") from None
    await session.commit()
    await wake_erasure_safely(dispatcher)
    return AdminEraseOut(
        request_id=parent.id, ownerless_families=parent.options.get("ownerless_families", [])
    )


class AdminOwnerCandidateOut(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    email: str
    role: Role
    # Why this member can't be made the owner; null when they can.
    blocker: family_owner.MemberBlocker | None


class AdminOwnerlessFamilyOut(BaseModel):
    family_id: uuid.UUID
    members: list[AdminOwnerCandidateOut]


class AdminOwnerAssignedOut(BaseModel):
    family_id: uuid.UUID
    user_id: uuid.UUID


@router.get("/ownerless-families", response_model=list[AdminOwnerlessFamilyOut])
async def admin_ownerless_families(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=OFFSET_MAX),
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> list[AdminOwnerlessFamilyOut]:
    """Families whose logins have no owner among them, with who could become it. Shows logins
    only: never the family's name, its people or its records."""
    await admit_operator_privileged(redis, current.admin.id)
    family_ids = await family_owner.ownerless_family_ids(session, limit=limit, offset=offset)
    rosters = await family_owner.rosters(session, family_ids)
    out = [
        AdminOwnerlessFamilyOut(
            family_id=family_id,
            members=[
                AdminOwnerCandidateOut(
                    membership_id=entry.membership.id,
                    user_id=entry.user.id,
                    display_name=entry.user.display_name,
                    email=entry.user.email,
                    role=entry.membership.role,
                    blocker=entry.blocker,
                )
                for entry in rosters.get(family_id, [])
            ],
        )
        for family_id in family_ids
    ]
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_user_list,
        family_id=None,
    )
    await session.commit()
    return out


@router.post(
    "/families/{family_id}/memberships/{membership_id}/owner",
    response_model=AdminOwnerAssignedOut,
    responses=_STEP_UP_REFUSAL,
)
async def admin_assign_family_owner(
    family_id: uuid.UUID,
    membership_id: uuid.UUID,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> AdminOwnerAssignedOut:
    """Make an existing member the owner of a family that has none (fresh step-up for that
    membership). Gives the operator no access to the family's records; its logins are told."""
    await admit_operator_privileged(redis, current.admin.id)

    async def authorize() -> None:
        # The membership id names both the family and the member, so a receipt confirmed for
        # one choice never makes another. The role is rechecked on the locked operator row.
        admin = await _consume_step_up(session, current, receipt, "destructive", membership_id)
        if admin.role != AdminRole.super_admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "requires super_admin role or higher")

    try:
        assignment = await family_owner.assign_owner(
            session,
            family_id=family_id,
            membership_id=membership_id,
            actor_id=str(current.admin.id),
            authorize=authorize,
        )
    except family_owner.OwnerRefused as exc:
        missing = exc.code in ("family_not_found", "membership_not_found")
        raise HTTPException(
            status.HTTP_404_NOT_FOUND if missing else status.HTTP_409_CONFLICT,
            {"code": exc.code, "message": str(exc)},
        ) from None
    await session.commit()
    for notice in family_owner.owner_notices(assignment):
        spawn_email(notice, label="family owner assigned")
    await publish_change(redis, assignment.family_id, "memberships")
    await publish_user_change(redis, assignment.user_id, "profile")
    return AdminOwnerAssignedOut(family_id=assignment.family_id, user_id=assignment.user_id)


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserOut,
    responses={403: {"model": AuditErrorOut, "description": "Fresh operator step-up required"}},
)
async def admin_update_user(
    user_id: uuid.UUID,
    req: AdminUserUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AdminUserOut:
    """Activate or deactivate a patient login. (Site-admin is now its own realm —
    ``is_superuser`` is no longer granted from the console; manage operators under
    /admin/admins instead.) Deactivating bumps token_version to kill live sessions."""
    user = (
        await session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    pending = bool(await session.scalar(select(pending_login_erasure(user_id))))
    if req.is_active is True and pending:
        raise HTTPException(status.HTTP_409_CONFLICT, "erasure_pending")

    if req.is_active is not None and req.is_active != user.is_active:
        # Changing activation revokes (or restores) patient access: fresh step-up.
        await _consume_step_up(session, current, receipt, "destructive", user_id)
        user.is_active = req.is_active
        if not req.is_active:
            user.token_version += 1  # revoke the deactivated user's live tokens
        await record_audit(
            session,
            actor_type=ActorType.admin,
            actor_id=str(current.admin.id),
            action=AuditAction.admin_user_activate
            if req.is_active
            else AuditAction.admin_user_deactivate,
            resource=str(user.id),
        )
    await session.commit()
    return AdminUserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        is_active=user.is_active,
        erasure_pending=pending,
        email_verified=user.email_verified_at is not None,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
    )


@router.get(
    "/audit",
    response_model=list[AuditEntryOut],
    responses={
        200: {
            "model": list[AuditEntryOut],
            "description": "Bounded global audit evidence with generic actor labels.",
        },
        401: {"model": AuditErrorOut, "description": "An active operator session is required."},
        403: {"model": AuditErrorOut, "description": "Operator access is denied."},
        422: {"model": AuditValidationErrorOut, "description": "Invalid audit query parameters."},
    },
)
async def admin_audit(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=OFFSET_MAX),
    action: str | None = Query(default=None, description="Filter to a single AuditAction value"),
    current: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[AuditEntryOut]:
    """The **global** audit log — every family plus system/worker events. Optional `action`
    filter (e.g. `rag_query` to review AI-assistant usage)."""
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc())
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if ADMIN_ROLE_RANK[current.admin.role] < ADMIN_ROLE_RANK[AdminRole.admin]:
        # They name the account looked up or secured, and why, behind a queue support can't open.
        stmt = stmt.where(AuditLog.action.not_in(_SECOPS_AUDIT_ACTIONS))
        # What a response ended on the way (links, grants, tokens) names the same account.
        stmt = stmt.where(
            not_(
                and_(
                    AuditLog.action.in_(RESPONSE_SIDE_ACTIONS),
                    or_(
                        AuditLog.actor_type == ActorType.admin,
                        and_(
                            AuditLog.actor_type == ActorType.worker,
                            AuditLog.actor_id == CLI_ACTOR.actor_id,
                        ),
                    ),
                )
            )
        )
    rows = list((await session.execute(stmt.limit(limit).offset(offset))).scalars())
    labels = {
        ActorType.user: "Patient account",
        ActorType.admin: "Operator",
        ActorType.worker: "Worker",
        ActorType.system: "System",
    }
    result = []
    for row in rows:
        fields = audit_entry_fields(row)
        result.append(
            AuditEntryOut(
                id=row.id,
                created_at=row.created_at,
                actor_type=row.actor_type.value,
                actor_label=labels[row.actor_type],
                action=row.action.value,
                resource=fields.resource,
                reason=fields.reason,
            )
        )
    return result


# --- food databases (Open Food Facts / USDA ingestion) -----------------------


@router.get("/food-sources", response_model=list[FoodSourceStatusOut])
async def admin_food_sources(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[FoodSourceStatusOut]:
    """Ingestion status of the external food databases: live counts, last bulk import
    + last daily-delta run, progress, schedule, and any error."""
    rows = {s.source: s for s in (await session.execute(select(FoodSourceStatus))).scalars()}
    counts = dict(
        (
            await session.execute(
                select(FoodCatalogItem.source, func.count())
                .where(FoodCatalogItem.source.in_(list(_FOOD_SOURCES)))
                .group_by(FoodCatalogItem.source)
            )
        ).all()
    )
    out: list[FoodSourceStatusOut] = []
    for source, default_schedule in _FOOD_SOURCES.items():
        row = rows.get(source)
        o = (
            FoodSourceStatusOut.model_validate(row)
            if row is not None
            else FoodSourceStatusOut(source=source, status="idle")
        )
        o.total_items = int(counts.get(source, 0))
        o.schedule = row.schedule if row and row.schedule else default_schedule
        if row is not None:
            o.update_available = update_available(
                source, row.imported_release, row.latest_release, refreshed_on=refreshed_on(row)
            )
        out.append(o)
    return out


@router.post("/food-sources/{source}/sync", status_code=status.HTTP_202_ACCEPTED)
async def admin_food_sync(
    source: str,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, str]:
    """Trigger a daily-delta sync now (Open Food Facts only — USDA refreshes via a
    bulk re-import). Enqueues the worker job; watch progress on this page."""
    if source != "off":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "only 'off' supports delta sync; re-import USDA bulk to refresh it",
        )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_food_sync,
        family_id=None,
        resource=source,
    )
    await session.commit()
    if redis is not None:
        await redis.enqueue_job("off_delta_sync")
        return {"status": "enqueued"}
    return {"status": "unavailable"}


@router.post(
    "/food-sources/{source}/import",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_STEP_UP_REFUSAL,
)
async def admin_food_import(
    source: str,
    req: FoodImportRequest,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> dict[str, str]:
    """Kick off a full (or capped) bulk import of a food database in the background.
    With no URL, OFF loads its public export and USDA its Foundation + SR Legacy release
    zips; a URL may also be any USDA release .zip. Watch progress on this page."""
    if source not in _FOOD_SOURCES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown food source")
    ref = (req.ref or "").strip()
    # A catalog import replaces what every patient picks from, from an address the operator
    # names: a fresh passkey confirmation, like any other instance-wide change.
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_food_import,
        family_id=None,
    )
    await session.commit()
    if redis is None:
        return {"status": "unavailable"}
    await redis.enqueue_job(
        "bulk_food_import_job",
        source,
        ref,
        req.max_items,
        req.require_nutrition,
    )
    return {"status": "enqueued"}


@router.get("/code-sources", response_model=list[CodeSourceStatusOut])
async def admin_code_sources(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[CodeSourceStatusOut]:
    """Ingestion status of the medical-code catalogs (ICD-10-CM / SNOMED CT): live
    counts, last bulk import, progress, and any error — for the coded-condition picker."""
    rows = {s.source: s for s in (await session.execute(select(CodeSourceStatus))).scalars()}
    counts = dict(
        (
            await session.execute(
                select(MedicalCode.system, func.count())
                .where(MedicalCode.system.in_(list(_CODE_SOURCES)))
                .group_by(MedicalCode.system)
            )
        ).all()
    )
    out: list[CodeSourceStatusOut] = []
    for source, default_schedule in _CODE_SOURCES.items():
        row = rows.get(source)
        o = (
            CodeSourceStatusOut.model_validate(row)
            if row is not None
            else CodeSourceStatusOut(source=source, status="idle")
        )
        o.total_items = int(counts.get(source, 0))
        o.schedule = row.schedule if row and row.schedule else default_schedule
        if row is not None:
            o.update_available = update_available(
                source, row.imported_release, row.latest_release, refreshed_on=refreshed_on(row)
            )
        out.append(o)
    return out


@router.post(
    "/code-sources/{source}/import",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_STEP_UP_REFUSAL,
)
async def admin_code_import(
    source: str,
    req: CodeImportRequest,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> dict[str, str]:
    """Kick off a bulk import of a medical code system in the background. ICD-10-CM:
    point at the CMS *codes* .txt (a .txt/.txt.gz URL), or set the configured
    default URL. SNOMED CT: point at your licensed RF2 ``sct2_Description`` .txt.
    Watch progress on this page."""
    if source not in _CODE_SOURCES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown code system")
    ref = (req.ref or "").strip()
    if source == "snomed" and not ref:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "SNOMED CT is licensed — provide a URL to your RF2 Description file "
            "(sct2_Description_*.txt).",
        )
    if source == "loinc" and not ref:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "LOINC is licensed — provide a URL to the LOINC release zip (containing "
            "Loinc.csv) after accepting the LOINC licence.",
        )
    # A catalog import replaces what every patient picks from, from an address the operator
    # names: a fresh passkey confirmation, like any other instance-wide change.
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_code_import,
        family_id=None,
    )
    await session.commit()
    if redis is None:
        return {"status": "unavailable"}
    await redis.enqueue_job("bulk_code_import_job", source, ref, req.max_items)
    return {"status": "enqueued"}


@router.get("/supplement-sources", response_model=list[SupplementSourceStatusOut])
async def admin_supplement_sources(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[SupplementSourceStatusOut]:
    """Ingestion status of the bulk supplement database (NIH DSLD): live count, last
    import, progress, and any error — for the add-supplement coded picker."""
    rows = {s.source: s for s in (await session.execute(select(SupplementSourceStatus))).scalars()}
    counts = dict(
        (
            await session.execute(
                select(SupplementCatalogItem.source, func.count())
                .where(SupplementCatalogItem.source.in_(list(_SUPPLEMENT_SOURCES)))
                .group_by(SupplementCatalogItem.source)
            )
        ).all()
    )
    out: list[SupplementSourceStatusOut] = []
    for source, default_schedule in _SUPPLEMENT_SOURCES.items():
        row = rows.get(source)
        o = (
            SupplementSourceStatusOut.model_validate(row)
            if row is not None
            else SupplementSourceStatusOut(source=source, status="idle")
        )
        o.total_items = int(counts.get(source, 0))
        o.schedule = row.schedule if row and row.schedule else default_schedule
        out.append(o)
    return out


@router.post(
    "/supplement-sources/{source}/import",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_STEP_UP_REFUSAL,
)
async def admin_supplement_import(
    source: str,
    req: SupplementImportRequest,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> dict[str, str]:
    """Kick off a bulk import of the NIH DSLD supplement database in the background. DSLD
    is operator-provided (licence not clearly posted) — point at the dump obtained from
    ODS (.json/.jsonl[.gz]/.zip, by URL). Watch progress on this page."""
    if source not in _SUPPLEMENT_SOURCES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown supplement source")
    ref = (req.ref or "").strip()
    if not ref:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "DSLD is operator-provided — give a URL to the DSLD dump obtained from ODS.",
        )
    # A catalog import replaces what every patient picks from, from an address the operator
    # names: a fresh passkey confirmation, like any other instance-wide change.
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_supplement_import,
        family_id=None,
    )
    await session.commit()
    if redis is None:
        return {"status": "unavailable"}
    await redis.enqueue_job("bulk_supplement_import_job", ref, req.max_items)
    return {"status": "enqueued"}


# --- RAG reindex (operator-forced rebuild, e.g. after an embedder-model change) ---


# family_id is a QUERY param, not a path param: this is an admin-realm endpoint, and a
# ``/families/{family_id}`` path would be walked by the patient viewer/demo permission
# sweeps (which expect a patient-realm 403, not the admin-realm 401 this correctly returns).
@router.post("/reindex", status_code=status.HTTP_202_ACCEPTED)
async def admin_reindex_family(
    family_id: uuid.UUID = Query(description="The family/unit whose RAG store to rebuild."),
    full: bool = Query(
        default=False, description="Force a full rebuild (re-embed every item, not just changed)."
    ),
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, str | int]:
    """Rebuild a family's RAG vector store. Incremental by default; ``full=true`` re-embeds
    every processable record/document — run it after changing the embedding model. Both run
    on the worker when a queue is available, never inside an API request; only a deployment
    with no queue runs it inline."""
    from app.services.quota import get_family

    family = await get_family(session, family_id)  # 404 if the unit doesn't exist
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.rag_index,
        family_id=family.id,
        resource=str(family.id),
        reason=f"operator reindex (full={full})",
    )
    if redis is not None:
        await session.commit()
        await redis.enqueue_job("reindex_family_job", str(family.id), full)
        return {"status": "enqueued"}
    from app.rag.indexer import reindex_family

    count = await reindex_family(session, family.id, full=full)
    await session.commit()
    return {"status": "reindexed", "chunks": count}


@router.post("/measurement-compaction/run", status_code=status.HTTP_202_ACCEPTED)
async def admin_run_compaction(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, str]:
    """Pack device/health_app readings older than the watermark into encrypted day-chunks
    now, instead of waiting for the 03:30 cron — so an operator can pace historical
    backfill on an existing deployment. Runs on the
    worker; self-gates on DM_MEASUREMENT_COMPACTION (no-op when off)."""
    mode = get_settings().measurement_compaction
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_measurement_compaction,
        family_id=None,
        reason=f"mode={mode}",
    )
    await session.commit()
    if mode not in ("shadow", "on"):
        # Surface the no-op explicitly rather than silently enqueuing a job that returns 0.
        return {"status": "disabled"}
    if redis is None:
        return {"status": "unavailable"}
    # Fixed _job_id (distinct from the cron's): a double-click coalesces into one run.
    await redis.enqueue_job("compact_measurements", _job_id="compact_measurements_manual")
    return {"status": "enqueued"}


# --- admin accounts (the operator directory; super_admin only) -----------------
# Every directory read is super_admin-only, and every directory mutation
# consumes ONE fresh purpose/target-bound operator step-up receipt (X-Operator-Step-Up) in
# the same transaction as its effect. The bootstrap marker row is the directory guard:
# taken first, it serializes concurrent demotions/deletions around the last-super-admin
# check. Then both operators are locked in UUID order before any recheck.


@router.get(
    "/admins",
    response_model=list[AdminAccountOut],
    responses={403: {"description": "Operator directory is super_admin only"}},
)
async def list_admins(
    _: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
) -> list[AdminAccountOut]:
    """All site-operator accounts. Super-admin only (support/admin see only their own /me)."""
    rows = list(
        (await session.execute(select(AdminUser).order_by(AdminUser.created_at.desc()))).scalars()
    )
    return [account_out(a) for a in rows]


@router.post(
    "/admins",
    response_model=AdminAccountOut,
    status_code=status.HTTP_201_CREATED,
    responses=_STEP_UP_REFUSAL,
)
async def create_admin(
    req: AdminAccountCreate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AdminAccountOut:
    """Provision a new operator. Super-admin + fresh step-up. The new operator has no
    passkey: they enroll only with a deliberate CLI capability (never emailed here)."""
    # The same password policy as the CLI and every patient path.
    check_new_password(
        req.password, email=req.email, display_name=req.display_name, field="password"
    )
    password_hash = await hash_password_async(req.password)
    await lock_bootstrap_marker(session)
    await _consume_step_up(session, current, receipt, "operator_manage", "instance")
    exists = (
        await session.execute(select(AdminUser).where(AdminUser.email == req.email))
    ).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "an admin with that email already exists")
    admin = AdminUser(
        email=req.email,
        password_hash=password_hash,
        display_name=req.display_name,
        role=req.role,
    )
    session.add(admin)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_account_create,
        resource=str(admin.id),
    )
    await session.commit()
    return account_out(admin)


@router.patch("/admins/{admin_id}", response_model=AdminAccountOut, responses=_STEP_UP_REFUSAL)
async def update_admin(
    admin_id: uuid.UUID,
    req: AdminAccountUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AdminAccountOut:
    """Edit an operator (name/role/active/password). Super-admin + fresh step-up. You can't
    deactivate or demote your own account (no self-lockout). A role, activation or password
    change revokes every chain, pending proof and capability of that operator. Your own
    password changes only through ``POST /admin/auth/password``, which asks for the current one."""
    if req.password is not None and admin_id == current.admin.id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "change your own password on the Your account page"
        )
    if req.password is not None:
        # Screened against the target's own email and (new or stored) name.
        named = (
            await session.execute(
                select(AdminUser.email, AdminUser.display_name).where(AdminUser.id == admin_id)
            )
        ).first()
        if named is not None:
            check_new_password(
                req.password,
                email=named.email,
                display_name=req.display_name or named.display_name,
                field="password",
            )
    password_hash = await hash_password_async(req.password) if req.password is not None else None
    rows = await lock_directory(session, [current.admin.id, admin_id])
    await _consume_step_up(session, current, receipt, "operator_manage", admin_id)
    admin = rows.get(admin_id)
    if admin is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "admin not found")
    if admin.id == current.admin.id and (
        req.is_active is False or (req.role is not None and req.role != AdminRole.super_admin)
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "you can't lock yourself out")
    demotes = req.role is not None and req.role != AdminRole.super_admin
    await refuse_last_super_admin_locked(
        session, target=admin, removing=demotes or req.is_active is False
    )
    if req.display_name is not None:
        admin.display_name = req.display_name
    role_changed = req.role is not None and req.role != admin.role
    active_changed = req.is_active is not None and req.is_active != admin.is_active
    if req.role is not None:
        admin.role = req.role
    if req.is_active is not None:
        admin.is_active = req.is_active
    if password_hash is not None:
        admin.password_hash = password_hash
    now = datetime.datetime.now(datetime.UTC)
    if role_changed or active_changed or password_hash is not None:
        await revoke_operator_sessions_locked(
            session, admin=admin, now=now, reason="operator_changed", bump_version=True
        )
    if role_changed:
        await record_operator_notice_locked(
            session,
            admin_id=admin.id,
            session_id=None,
            kind="role_change",
            event_key=f"role_change:{uuid4()}",
            now=now,
        )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_account_update,
        resource=str(admin.id),
    )
    await session.commit()
    return account_out(admin)


@router.delete(
    "/admins/{admin_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_STEP_UP_REFUSAL
)
async def delete_admin(
    admin_id: uuid.UUID,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> None:
    """Remove an operator account. Super-admin + fresh step-up; you can't delete yourself,
    and the last active super_admin can't be removed (the console is never orphaned)."""
    rows = await lock_directory(session, [current.admin.id, admin_id])
    await _consume_step_up(session, current, receipt, "operator_manage", admin_id)
    admin = rows.get(admin_id)
    if admin is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "admin not found")
    if admin.id == current.admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "you can't delete your own account")
    await refuse_last_super_admin_locked(session, target=admin, removing=True)
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.admin_account_delete,
        resource=str(admin.id),
    )
    await session.delete(admin)
    await session.commit()


@router.post(
    "/admins/{admin_id}/factor-reset",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_STEP_UP_REFUSAL,
)
async def reset_admin_factor(
    admin_id: uuid.UUID,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> None:
    """ANOTHER super_admin resets an operator's passkey (fresh step-up for that target).
    The target is signed out everywhere and re-enrolls only with a CLI capability; there is
    no self-reset and no email path."""
    await admit_operator_privileged(redis, current.admin.id)
    if admin_id == current.admin.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "operator_step_up_required")
    rows = await admin_factors.lock_operators_sorted(session, [current.admin.id, admin_id])
    await _consume_step_up(session, current, receipt, "operator_factor_reset", admin_id)
    target = rows.get(admin_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "admin not found")
    await admin_factors.reset_operator_factor_online_locked(
        session, actor_id=current.admin.id, target=target, now=datetime.datetime.now(datetime.UTC)
    )
    await session.commit()


# --- feature flags -------------------------------------------------------------


def _flag_out(f: FeatureFlag) -> FeatureFlagOut:
    return FeatureFlagOut(
        id=f.id,
        key=f.key,
        description=f.description,
        default_enabled=f.default_enabled,
        rules=FeatureFlagRules.model_validate(f.rules or {}),
        updated_by=f.updated_by,
        created_at=f.created_at,
        updated_at=f.updated_at,
    )


@router.get("/feature-flags", response_model=list[FeatureFlagOut])
async def list_feature_flags(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[FeatureFlagOut]:
    """Every flag. Ensures the curated KNOWN_FLAGS exist first, so the console always
    shows the standard product switches even on a fresh install."""
    await ensure_known_flags(session)
    await session.commit()
    rows = list((await session.execute(select(FeatureFlag).order_by(FeatureFlag.key))).scalars())
    return [_flag_out(f) for f in rows]


@router.post(
    "/feature-flags",
    response_model=FeatureFlagOut,
    status_code=status.HTTP_201_CREATED,
    responses=_STEP_UP_REFUSAL,
)
async def create_feature_flag(
    req: FeatureFlagCreate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> FeatureFlagOut:
    """Create a flag. It switches a feature on or off instance-wide like a delete does, so
    it takes the same fresh step-up."""
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    exists = (
        await session.execute(select(FeatureFlag).where(FeatureFlag.key == req.key))
    ).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a flag with that key already exists")
    flag = FeatureFlag(
        key=req.key,
        description=req.description,
        default_enabled=req.default_enabled,
        rules=req.rules.model_dump(mode="json"),
        updated_by=str(current.admin.id),
    )
    session.add(flag)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.feature_flag_create,
        resource=flag.key,
    )
    await session.commit()
    return _flag_out(flag)


@router.patch("/feature-flags/{flag_id}", response_model=FeatureFlagOut, responses=_STEP_UP_REFUSAL)
async def update_feature_flag(
    flag_id: uuid.UUID,
    req: FeatureFlagUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> FeatureFlagOut:
    """Edit a flag. Changing who gets it (``default_enabled`` or ``rules``) has the same
    instance-wide reach as a delete, so it takes the same fresh step-up; a
    description-only edit does not."""
    if req.default_enabled is not None or req.rules is not None:
        await _consume_step_up(session, current, receipt, "destructive", flag_id)
    flag = await session.get(FeatureFlag, flag_id)
    if flag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "flag not found")
    if req.description is not None:
        flag.description = req.description
    if req.default_enabled is not None:
        flag.default_enabled = req.default_enabled
    if req.rules is not None:
        flag.rules = req.rules.model_dump(mode="json")
    flag.updated_by = str(current.admin.id)
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.feature_flag_update,
        resource=flag.key,
    )
    await session.commit()
    # `updated_at` is refreshed server-side (onupdate=now()) on UPDATE, so it's expired after
    # commit — reload in the async context before serializing, or reading it raises MissingGreenlet.
    await session.refresh(flag)
    return _flag_out(flag)


@router.delete(
    "/feature-flags/{flag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={403: {"model": AuditErrorOut, "description": "Fresh operator step-up required"}},
)
async def delete_feature_flag(
    flag_id: uuid.UUID,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> None:
    """Delete a flag. A removed flag means the feature is no longer gated (treated as
    enabled by clients), so deleting re-enables a feature everywhere. Fresh step-up."""
    await _consume_step_up(session, current, receipt, "destructive", flag_id)
    flag = await session.get(FeatureFlag, flag_id)
    if flag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "flag not found")
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.feature_flag_delete,
        resource=flag.key,
    )
    await session.delete(flag)
    await session.commit()


# --- integrations (feature-flag-backed enable/disable + targeting) ------------------------


def _integration_out(defn: IntegrationDef, flag: FeatureFlag | None) -> IntegrationAdminOut:
    return IntegrationAdminOut(
        key=defn.key,
        label=defn.label,
        category=defn.category,
        description=defn.description,
        platforms=list(defn.platforms),
        provider=defn.provider,
        beta=defn.beta,
        available=is_available(defn),
        switched_off=is_switched_off(defn.key),
        configured=integration_configured(defn),
        flag_key=flag_key(defn.key),
        # A shipped connector can remain rollout-gated, independently of availability.
        default_enabled=flag.default_enabled if flag else defn.offer_default,
        rules=FeatureFlagRules.model_validate((flag.rules if flag else None) or {}),
        updated_by=flag.updated_by if flag else None,
        updated_at=flag.updated_at if flag else None,
    )


@router.get("/integrations", response_model=list[IntegrationAdminOut])
async def list_admin_integrations(
    _: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[IntegrationAdminOut]:
    """Every integration in the registry joined with its ``integration_<key>`` flag. Seeds the
    flag rows first so the console always shows the full set (any admin may read)."""
    await ensure_integration_flags(session)
    await session.commit()
    rows = {f.key: f for f in (await session.execute(select(FeatureFlag))).scalars() if f.key}
    result = [_integration_out(d, rows.get(flag_key(d.key))) for d in INTEGRATIONS]
    return result


@router.put("/integrations/{key}", response_model=IntegrationAdminOut, responses=_STEP_UP_REFUSAL)
async def set_admin_integration(
    key: str,
    req: IntegrationAdminUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> IntegrationAdminOut:
    """Enable/disable an integration + set its targeting (all/subset/country) by writing the
    underlying feature flag — creating the flag row on first write. Changing either takes a
    fresh step-up, like a flag change."""
    defn = get_integration(key)
    if defn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown integration")
    if is_switched_off(defn.key):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "integration_switched_off",
                "message": "This connector is switched off in code and cannot be enabled here.",
            },
        )
    if req.default_enabled is not None or req.rules is not None:
        await _consume_step_up(session, current, receipt, "destructive", "instance")
    fk = flag_key(key)
    flag = (
        await session.execute(select(FeatureFlag).where(FeatureFlag.key == fk))
    ).scalar_one_or_none()
    if flag is None:
        flag = FeatureFlag(
            key=fk,
            description=f"Integration: {defn.label}",
            default_enabled=defn.offer_default,
            rules={},
        )
        session.add(flag)
        await session.flush()
    if req.default_enabled is not None:
        flag.default_enabled = req.default_enabled
    if req.rules is not None:
        flag.rules = req.rules.model_dump(mode="json")
    flag.updated_by = str(current.admin.id)
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.integration_set,
        resource=fk,
    )
    await session.commit()
    await session.refresh(flag)
    result = _integration_out(defn, flag)
    return result


# --- Assistant (AI) settings -------------------------------------------------------------
# Operator-tunable chat provider/model for the AI assistant, without restarting the ai/
# container. The API key stays in the ai/ service env (never stored/sent here).
class AISettingsOut(BaseModel):
    provider: str
    base_url: str
    model: str
    configured: bool  # an AI service URL is wired
    reachable: bool  # the ai/ service answered /health
    embed_model: str | None = None


class AISettingsUpdate(BaseModel):
    provider: str = Field(pattern="^(extractive|openai)$")
    base_url: str = ""
    model: str = ""


def _validate_ai_url(base_url: str) -> str:
    from app.services.ai_egress import validate_ai_base_url

    try:
        return validate_ai_base_url(base_url)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


async def _ai_provider_verdict(base_url: str) -> EgressVerdict:
    """Classify a provider URL once. A host that does not resolve, or with any answer that is
    never an AI provider (cloud metadata, link-local, reserved, their IPv4-mapped forms), is
    refused, so the sidecar is never sent there."""
    from app.services.ai_egress import egress_verdict

    verdict = await egress_verdict(base_url)
    if verdict.blocked:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "That address cannot be an AI provider."
        )
    return verdict


async def _ai_health() -> tuple[bool, str | None]:
    settings = get_settings()
    if not settings.ai_service_url:
        return False, None
    client = await ai_service_client(5)
    if client is None:
        return False, None
    try:
        async with client:
            resp = await client.get(f"{settings.ai_service_url.rstrip('/')}/health")
            resp.raise_for_status()
            return True, resp.json().get("embed_model")
    except Exception:  # noqa: BLE001
        return False, None


async def _ai_settings_out(session: AsyncSession) -> AISettingsOut:
    cfg = await get_ai_chat_config(session)
    reachable, embed_model = await _ai_health()
    return AISettingsOut(
        provider=cfg.get("provider") or "extractive",
        base_url=cfg.get("base_url") or "",
        model=cfg.get("model") or "",
        configured=bool(get_settings().ai_service_url),
        reachable=reachable,
        embed_model=embed_model,
    )


@router.get("/ai-settings", response_model=AISettingsOut)
async def get_ai_settings(
    current: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> AISettingsOut:
    return await _ai_settings_out(session)


class AITestRequest(BaseModel):
    # Test the in-form values without saving them first (fall back to the ai/ env defaults).
    provider: str | None = None
    base_url: str = ""
    model: str = ""


AITestCode = Literal["not_configured", "timeout", "http_error", "unreachable"]

#: The only words a failed test ever reports, one per code.
_AI_TEST_ERRORS: dict[str, str] = {
    "not_configured": "No AI service URL configured (DM_AI_SERVICE_URL).",
    "timeout": "The AI service did not answer in time.",
    "http_error": "The AI service answered with an error.",
    "unreachable": "Could not reach the AI service, or its answer could not be read.",
}


class AITestResult(BaseModel):
    ok: bool
    answer: str = ""
    code: AITestCode | None = None
    error: str = ""
    latency_ms: int = 0


@router.post("/ai-settings/test", response_model=AITestResult, responses=_STEP_UP_REFUSAL)
async def test_ai_settings(
    body: AITestRequest,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AITestResult:
    """Round-trip a canned prompt through the configured provider. Uses synthetic context only
    (no real PHI), so it's safe to run against an external LLM while checking connectivity.

    It points the sidecar at any URL, so it takes the same role, the same fresh step-up and
    the same address checks as saving one: an external provider needs external AI enabled,
    and the call is pinned to the addresses checked here. Failures are reported as one of a
    closed set of codes with fixed words, never the error or the answer of whatever was
    reached."""
    import time

    base_url = _validate_ai_url(body.base_url)
    pinned: tuple[str, ...] = ()
    if base_url:
        verdict = await _ai_provider_verdict(base_url)
        if verdict.external and not get_settings().ai_external_enabled:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Enable external AI before testing an external AI provider URL.",
            )
        pinned = verdict.addresses
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    await session.commit()
    settings = get_settings()
    if not settings.ai_service_url:
        return AITestResult(
            ok=False,
            code="not_configured",
            error="No AI service URL configured (DM_AI_SERVICE_URL).",
        )
    payload = {
        "question": "Reply with one short sentence confirming you can read the context.",
        "context": [
            {
                "text": "Connection test — the example resting heart rate is 60 bpm.",
                "source": "[1] Connection test",
            }
        ],
        "history": [],
        "provider": body.provider,
        "base_url": base_url or None,
        "model": body.model.strip() or None,
        "pinned_addresses": list(pinned) or None,
    }
    t0 = time.perf_counter()
    code: AITestCode | None = None
    answer = ""
    # The sidecar itself is reached like every other caller reaches it: egress-checked,
    # pinned, and with its service token.
    client = await ai_service_client(30)
    try:
        if client is None:
            raise RuntimeError("ai service refused by the egress check")
        async with client:
            resp = await client.post(f"{settings.ai_service_url.rstrip('/')}/chat", json=payload)
            resp.raise_for_status()
            answer = resp.json().get("answer", "")
            if not isinstance(answer, str):
                answer = ""
    except httpx.TimeoutException:
        code = "timeout"
    except httpx.HTTPStatusError:
        code = "http_error"
    except Exception:  # noqa: BLE001 — a fixed message, never the raw error
        code = "unreachable"
    latency_ms = int((time.perf_counter() - t0) * 1000)
    if code is not None:
        return AITestResult(ok=False, code=code, error=_AI_TEST_ERRORS[code], latency_ms=latency_ms)
    return AITestResult(ok=True, answer=answer[:500], latency_ms=latency_ms)


@router.put("/ai-settings", response_model=AISettingsOut, responses=_STEP_UP_REFUSAL)
async def put_ai_settings(
    body: AISettingsUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AISettingsOut:
    """Where the assistant sends decrypted PHI. Super-admin + fresh ``destructive``
    step-up for ``instance``, consumed with the saved setting."""
    from app.services.ai_egress import reset_egress_cache

    base_url = _validate_ai_url(body.base_url)
    if (
        base_url
        and (await _ai_provider_verdict(base_url)).external
        and not (get_settings().ai_external_enabled)
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Enable external AI before saving an external AI provider URL.",
        )
    await _consume_step_up(session, current, receipt, "destructive", "instance")
    await set_setting(
        session,
        AI_CHAT_KEY,
        {"provider": body.provider, "base_url": base_url, "model": body.model.strip()},
        updated_by=str(current.admin.id),
    )
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(current.admin.id),
        action=AuditAction.instance_setting_set,
    )
    await session.commit()
    # Chat and photo estimation share the bounded DNS-verdict cache.
    reset_egress_cache()
    return await _ai_settings_out(session)


# --- Audit-log retention -----------------------------------------------------------------
class AuditRetentionOut(BaseModel):
    routine_days: int = 90
    days: int  # 0 = keep standard rows forever
    exempt_security: bool
    security_days: int | None = None


class AuditRetentionUpdate(BaseModel):
    routine_days: int | None = Field(default=None, ge=0, le=3650)
    days: int = Field(ge=0, le=3650)
    exempt_security: bool = False
    security_days: int | None = Field(default=None, ge=0, le=3650)


class PruneResult(BaseModel):
    deleted: int
    # Always False for the operator prune: the sole deletion service runs this bounded
    # operation synchronously on its own session and reports its committed count.
    enqueued: bool = False


@router.get(
    "/audit-retention",
    response_model=AuditRetentionOut,
    response_description="Effective audit retention windows",
)
async def get_audit_retention_settings(
    current: CurrentAdmin = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> AuditRetentionOut:
    cfg = await get_audit_retention(session)
    return AuditRetentionOut.model_validate(cfg)


@router.put(
    "/audit-retention",
    response_model=AuditRetentionOut,
    response_description="Effective audit retention windows",
    responses={
        403: {"model": AuditErrorOut, "description": "Verified operator step-up required"},
        422: {"model": AuditErrorOut, "description": "A window is below its minimum"},
    },
)
async def put_audit_retention(
    body: AuditRetentionUpdate,
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> AuditRetentionOut:
    """Super-admin + fresh ``retention_change`` step-up. With ``DM_DEPLOYMENT_KIND=hosted``,
    positive windows keep their 90/365/730-day floors (zero = keep indefinitely); policy and its
    security audit row commit together."""
    await _consume_step_up(session, current, receipt, "retention_change", "instance")
    try:
        cfg = await set_audit_retention_locked(
            session, update=body.model_dump(), actor_id=str(current.admin.id)
        )
    except AuditRetentionFloorError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "retention_below_floor") from None
    await session.commit()
    return AuditRetentionOut.model_validate(cfg)


@router.post(
    "/audit-retention/prune",
    response_model=PruneResult,
    response_description="Audit prune result",
    responses={
        403: {"model": AuditErrorOut, "description": "Verified operator step-up required"},
        503: {"model": AuditErrorOut, "description": "Prune unavailable; retry later"},
    },
)
async def prune_audit_now(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> PruneResult:
    """Super-admin + fresh ``audit_prune`` step-up. The sole deletion service runs on its
    own clean session: it consumes the receipt with its request evidence, then owns the
    bounded batches. It runs synchronously here (``enqueued`` is always false)."""
    import app.db as appdb

    if not isinstance(receipt, str) or not receipt:
        # Fail fast: no receipt never reaches the deletion service (which rechecks a
        # present one under the operator lock with its request evidence).
        raise admin_factors.step_up_required()
    request = OperatorPruneRequest(
        admin_id=current.admin.id, session_id=current.session_id, receipt=receipt
    )
    await session.rollback()  # end the authentication read; the service owns its session
    async with appdb.SessionLocal() as dedicated:
        try:
            deleted = await prune_audit_log(dedicated, operator_request=request)
        except AuditRetentionPolicyError:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "audit_retention_policy_unavailable"
            ) from None
        except AuditPruneError:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "audit_prune_retryable"
            ) from None
    return PruneResult(deleted=deleted, enqueued=False)
