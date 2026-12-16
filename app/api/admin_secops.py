"""The security operations console API, in the admin realm.

Containment, a mute, closing a high or critical alert and reopening one with a panel take a fresh
step-up receipt, consumed in the transaction that carries the effect, so a refused action rolls its
receipt back with it. Acknowledge, assign and closing a low or medium alert take none. The services
are shared with `python -m app.cli secops`, because the console depends on what an attack exhausts.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import _STEP_UP_REFUSAL, StepUpReceipt, _consume_step_up
from app.config import get_settings
from app.db import get_session
from app.deps import CurrentAdmin, get_redis, require_admin, require_admin_role
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.api_key import PersonalAccessToken
from app.models.secops import SecopsAlert
from app.models.user import User
from app.schemas import OperatorAssigneeOut
from app.schemas.secops import (
    AlertState,
    BlockLevel,
    EntityType,
    NetworkKey,
    RuleCategory,
    SecopsActivityOut,
    SecopsAlertDetailOut,
    SecopsAlertListOut,
    SecopsAlertTransitionRequest,
    SecopsBlockListOut,
    SecopsBlockOut,
    SecopsBlockPreviewOut,
    SecopsBlockRequest,
    SecopsEntityLookupRequest,
    SecopsEntityOut,
    SecopsEventListOut,
    SecopsHealthOut,
    SecopsMuteOut,
    SecopsMuteRequest,
    SecopsOverviewOut,
    SecopsPlantedEndedOut,
    SecopsPostureOut,
    SecopsRevokeTokenOut,
    SecopsRevokeTokenRequest,
    SecopsRuleListOut,
    SecopsSecureAccountOut,
    SecopsSecureAccountRequest,
    SecopsSensorListOut,
    Severity,
)
from app.services.cost_admission import admit_secops_read, admit_secops_respond
from app.services.secops import (
    alerts,
    blocks,
    entities,
    mutes,
    posture,
    pseudonym,
    queries,
    response,
    views,
)
from app.services.secops.actors import console_actor

router = APIRouter(prefix="/admin/secops", tags=["admin"])

_PURPOSE = "security_response"
_STEP_UP_SEVERITIES = ("high", "critical")
_MAX_HOURS = 168
_MAX_OFFSET = 1_000_000_000  # Past this an offset overflows the driver and answers 500.


def _require_enabled() -> None:
    if not get_settings().secops_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "secops_disabled")


async def secops_health_gate(
    current: CurrentAdmin = Depends(require_admin), redis: Any = Depends(get_redis)
) -> CurrentAdmin:
    await admit_secops_read(redis, current.admin.id)
    return current


async def secops_read_gate(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    redis: Any = Depends(get_redis),
) -> CurrentAdmin:
    await admit_secops_read(redis, current.admin.id)
    return current


async def secops_respond_gate(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    redis: Any = Depends(get_redis),
) -> CurrentAdmin:
    await admit_secops_respond(redis, current.admin.id)
    _require_enabled()
    return current


async def secops_transition_gate(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.admin)),
    redis: Any = Depends(get_redis),
) -> CurrentAdmin:
    """Leaves the switch to the route: a close must work after a rollback, or the alert keeps its
    identifier forever. Only a closed alert reaches the 90-day clear, and nothing else can close
    one while the tick is off."""
    await admit_secops_respond(redis, current.admin.id)
    return current


async def secops_mute_gate(
    current: CurrentAdmin = Depends(require_admin_role(AdminRole.super_admin)),
    redis: Any = Depends(get_redis),
) -> CurrentAdmin:
    await admit_secops_respond(redis, current.admin.id)
    _require_enabled()
    return current


async def _require_alert(
    session: AsyncSession, alert_id: UUID | None, *names: tuple[str, str]
) -> None:
    """A named alert must exist: each response action keeps it as evidence on its record. With
    `names`, it must name one of those entities, or the record cites an unrelated alert."""
    if alert_id is None:
        return
    alert = await session.get(SecopsAlert, alert_id)
    if alert is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert_not_found")
    if names and (alert.entity_type, alert.entity_key) not in names:
        raise HTTPException(status.HTTP_409_CONFLICT, "alert_entity_mismatch")


def _require_target(target: UUID, object_id: UUID) -> None:
    """The receipt pays for one object, so a receipt earned for anything else buys nothing."""
    if target != object_id:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "target_mismatch")


def _can_hold_alerts(admin: AdminUser) -> bool:
    """`support` cannot open the queue that would name it."""
    return admin.is_active and ADMIN_ROLE_RANK[admin.role] >= ADMIN_ROLE_RANK[AdminRole.admin]


async def _require_assignee(session: AsyncSession, admin_id: UUID) -> None:
    """The column has no foreign key."""
    admin = await session.get(AdminUser, admin_id)
    if admin is None or not _can_hold_alerts(admin):
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_assignee")


@router.get("/health", response_model=SecopsHealthOut)
async def secops_health(
    _: CurrentAdmin = Depends(secops_health_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsHealthOut:
    return await queries.health(session, now=datetime.now(UTC))


@router.get("/overview", response_model=SecopsOverviewOut)
async def secops_overview(
    hours: int = Query(default=24, ge=1, le=_MAX_HOURS),
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SecopsOverviewOut:
    return await queries.overview(session, hours, redis=redis, now=datetime.now(UTC))


@router.get("/posture", response_model=SecopsPostureOut)
async def secops_posture(
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SecopsPostureOut:
    return await posture.posture(session, redis=redis, now=datetime.now(UTC))


@router.get("/activity", response_model=SecopsActivityOut)
async def secops_activity(
    hours: int = Query(default=24, ge=1, le=_MAX_HOURS),
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsActivityOut:
    return await queries.activity(session, hours, now=datetime.now(UTC))


@router.get("/alerts", response_model=SecopsAlertListOut)
async def secops_alerts(
    state: AlertState | None = Query(default=None),
    severity: Severity | None = Query(default=None),
    category: RuleCategory | None = Query(default=None),
    assignee: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=_MAX_OFFSET),
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsAlertListOut:
    return await queries.list_alerts(
        session,
        state=state,
        severity=severity,
        category=category,
        assignee=assignee,
        limit=limit,
        offset=offset,
    )


@router.get("/alerts/{alert_id}", response_model=SecopsAlertDetailOut)
async def secops_alert(
    alert_id: UUID,
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsAlertDetailOut:
    return await queries.alert_detail(session, alert_id, now=datetime.now(UTC))


@router.post(
    "/alerts/{alert_id}/transition",
    response_model=SecopsAlertDetailOut,
    responses=_STEP_UP_REFUSAL,
)
async def secops_alert_transition(
    alert_id: UUID,
    req: SecopsAlertTransitionRequest,
    current: CurrentAdmin = Depends(secops_transition_gate),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> SecopsAlertDetailOut:
    if req.action != "resolve":
        _require_enabled()
    admin_id = current.admin.id
    alert = await session.scalar(
        select(SecopsAlert)
        .where(SecopsAlert.id == alert_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if alert is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert_not_found")
    # A reopened alert reaches its entity again, so that costs what a lookup costs.
    if (req.action == "resolve" and alert.severity in _STEP_UP_SEVERITIES) or (
        req.action == "reopen" and alert.entity_type in entities.PANEL_ENTITY_TYPES
    ):
        await _consume_step_up(session, current, receipt, _PURPOSE, alert_id)
    # Unchanged is no new assignment: a demoted assignee stays until someone reassigns.
    if (
        req.action == "assign"
        and req.assignee_admin_id is not None
        and req.assignee_admin_id != alert.assignee_admin_id
    ):
        await _require_assignee(session, req.assignee_admin_id)
    now = datetime.now(UTC)
    await alerts.transition(
        session,
        alert,
        action=req.action,
        actor_admin_id=admin_id,
        fields=alerts.TransitionFields(
            assignee_admin_id=req.assignee_admin_id,
            disposition=req.disposition,
            actions_taken=req.actions_taken,
            checks_performed=req.checks_performed,
            external_ref=req.external_ref,
            breach_assessment=req.breach_assessment,
        ),
        now=now,
    )
    await session.commit()
    return await queries.alert_detail(session, alert_id, now=now)


@router.get("/events", response_model=SecopsEventListOut)
async def secops_events(
    hours: int = Query(default=24, ge=1, le=_MAX_HOURS),
    kind: str | None = Query(default=None, max_length=64),
    category: str | None = Query(default=None, max_length=16),
    route_class: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=_MAX_OFFSET),
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsEventListOut:
    return await queries.list_events(
        session,
        hours=hours,
        kind=kind,
        category=category,
        route_class=route_class,
        limit=limit,
        offset=offset,
        now=datetime.now(UTC),
    )


@router.post("/entities/lookup", response_model=SecopsEntityOut, responses=_STEP_UP_REFUSAL)
async def secops_entity_lookup(
    req: SecopsEntityLookupRequest,
    current: CurrentAdmin = Depends(secops_respond_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> SecopsEntityOut:
    admin_id = current.admin.id
    await _consume_step_up(session, current, receipt, _PURPOSE, req.target)
    entity = await entities.lookup(
        session,
        kind=req.kind,
        value=req.value,
        reason=req.reason,
        admin_id=admin_id,
        redis=redis,
        now=datetime.now(UTC),
    )
    await session.commit()
    return entity


@router.get("/entities/{entity_type}/{entity_key}", response_model=SecopsEntityOut)
async def secops_entity(
    entity_type: EntityType,
    entity_key: str = Path(max_length=80),
    alert_id: UUID = Query(),
    reveal_email: bool = Query(default=False),
    current: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SecopsEntityOut:
    _require_enabled()
    entity = await entities.open_entity(
        session,
        entity_type=entity_type,
        entity_key=entity_key,
        alert_id=alert_id,
        reveal_email=reveal_email,
        admin_id=current.admin.id,
        redis=redis,
        now=datetime.now(UTC),
    )
    # The audit row lands before the panel leaves: a view nobody recorded must not happen.
    await session.commit()
    return entity


@router.get("/assignees", response_model=list[OperatorAssigneeOut])
async def secops_assignees(
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> list[OperatorAssigneeOut]:
    admins = await session.scalars(select(AdminUser).order_by(AdminUser.display_name.asc()))
    return [
        OperatorAssigneeOut(id=admin.id, display_name=admin.display_name)
        for admin in admins
        if _can_hold_alerts(admin)
    ]


@router.get("/rules", response_model=SecopsRuleListOut)
async def secops_rules(
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsRuleListOut:
    return await queries.list_rules(session, now=datetime.now(UTC))


@router.post("/mutes", response_model=SecopsMuteOut, responses=_STEP_UP_REFUSAL)
async def secops_mute_create(
    req: SecopsMuteRequest,
    current: CurrentAdmin = Depends(secops_mute_gate),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> SecopsMuteOut:
    admin_id = current.admin.id
    await _consume_step_up(session, current, receipt, _PURPOSE, req.target)
    row = await mutes.create_mute(
        session,
        mute_id=req.target,
        rule_id=req.rule_id,
        entity_type=req.entity_type,
        entity_key=req.entity_key,
        days=req.days,
        reason=req.reason,
        admin_id=admin_id,
        now=datetime.now(UTC),
    )
    out = views.mute_out(row)
    await session.commit()
    return out


@router.delete(
    "/mutes/{mute_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_STEP_UP_REFUSAL
)
async def secops_mute_end(
    mute_id: UUID,
    current: CurrentAdmin = Depends(secops_mute_gate),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> None:
    admin_id = current.admin.id
    await _consume_step_up(session, current, receipt, _PURPOSE, mute_id)
    await mutes.end_mute(
        session, mute_id, reason="lifted", now=datetime.now(UTC), admin_id=admin_id
    )
    await session.commit()


@router.get("/sensors", response_model=SecopsSensorListOut)
async def secops_sensors(
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsSensorListOut:
    return await queries.list_sensors(session, now=datetime.now(UTC))


@router.get("/blocks", response_model=SecopsBlockListOut)
async def secops_blocks(
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
) -> SecopsBlockListOut:
    return await queries.response_view(session, now=datetime.now(UTC))


@router.get("/blocks/preview", response_model=SecopsBlockPreviewOut)
async def secops_block_preview(
    level: BlockLevel,
    network_key: NetworkKey,
    _: CurrentAdmin = Depends(secops_read_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SecopsBlockPreviewOut:
    return await entities.block_preview(
        session, level, network_key, redis=redis, now=datetime.now(UTC)
    )


@router.post("/blocks", response_model=SecopsBlockOut, responses=_STEP_UP_REFUSAL)
async def secops_block_create(
    req: SecopsBlockRequest,
    current: CurrentAdmin = Depends(secops_respond_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> SecopsBlockOut:
    admin_id = current.admin.id
    await _consume_step_up(session, current, receipt, _PURPOSE, req.target)
    await _require_alert(session, req.alert_id)
    now = datetime.now(UTC)
    preview = await entities.block_preview(
        session, req.level, req.network_key, redis=redis, now=now
    )
    if preview.confirmation_phrase is not None and req.confirmation != preview.confirmation_phrase:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "coverage_confirmation_required")
    row = await blocks.create_block(
        session,
        level=req.level,
        network_hash=bytes.fromhex(req.network_key),
        duration=req.duration,
        actor=console_actor(admin_id),
        alert_id=req.alert_id,
        now=now,
    )
    out = views.block_out(row, now)
    await session.commit()
    return out


@router.delete(
    "/blocks/{block_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_STEP_UP_REFUSAL
)
async def secops_block_lift(
    block_id: UUID,
    current: CurrentAdmin = Depends(secops_respond_gate),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> None:
    admin_id = current.admin.id
    await _consume_step_up(session, current, receipt, _PURPOSE, block_id)
    await blocks.lift_block(session, block_id, actor=console_actor(admin_id), now=datetime.now(UTC))
    await session.commit()


@router.post(
    "/respond/secure-account", response_model=SecopsSecureAccountOut, responses=_STEP_UP_REFUSAL
)
async def secops_secure_account(
    req: SecopsSecureAccountRequest,
    current: CurrentAdmin = Depends(secops_respond_gate),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    receipt: str | None = StepUpReceipt,
) -> SecopsSecureAccountOut:
    admin_id = current.admin.id
    _require_target(req.target, req.user_id)
    user = await response.lock_user_for_response(session, req.user_id)
    await _consume_step_up(session, current, receipt, _PURPOSE, req.user_id)
    await _require_alert(session, req.alert_id, ("account", str(req.user_id)))
    secured = await response.secure_account_locked(
        session,
        user,
        actor=console_actor(admin_id),
        alert_id=req.alert_id,
        now=datetime.now(UTC),
    )
    await session.commit()
    planted = await response.after_secure(redis, secured)
    notice = await response.send_notice(
        "secured_partial" if planted.failed else "secured",
        secured.email,
        user_id=secured.user_id,
        dedupe_id=str(uuid4()),
    )
    return SecopsSecureAccountOut(
        user_id=secured.user_id,
        sessions_revoked=True,
        tokens_revoked=secured.tokens_revoked,
        passkeys_removed=secured.passkeys_removed,
        password_invalidated=True,
        notice=notice,
        planted=SecopsPlantedEndedOut(**asdict(planted)),
    )


@router.post(
    "/respond/revoke-token", response_model=SecopsRevokeTokenOut, responses=_STEP_UP_REFUSAL
)
async def secops_revoke_token(
    req: SecopsRevokeTokenRequest,
    current: CurrentAdmin = Depends(secops_respond_gate),
    session: AsyncSession = Depends(get_session),
    receipt: str | None = StepUpReceipt,
) -> SecopsRevokeTokenOut:
    admin_id = current.admin.id
    _require_target(req.target, req.token_id)
    await _consume_step_up(session, current, receipt, _PURPOSE, req.token_id)
    owner = await session.scalar(
        select(PersonalAccessToken.user_id).where(PersonalAccessToken.id == req.token_id)
    )
    if owner is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token_not_found")
    await _require_alert(
        session,
        req.alert_id,
        ("token", pseudonym.token_hash(str(req.token_id)).hex()),
        ("account", str(owner)),
    )
    now = datetime.now(UTC)
    row = await response.revoke_token_locked(
        session, req.token_id, actor=console_actor(admin_id), now=now, alert_id=req.alert_id
    )
    user_id = row.user_id
    email = (await session.execute(select(User.email).where(User.id == user_id))).scalar_one()
    await session.commit()
    notice = await response.send_notice(
        "token_revoked", email, user_id=user_id, dedupe_id=str(uuid4())
    )
    return SecopsRevokeTokenOut(token_id=req.token_id, revoked_at=now, notice=notice)
