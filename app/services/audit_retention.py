"""Audit-log retention.

The audit log is append-only; a daily cron prunes it on three independent windows:
`routine_days` (default 90) for read-path actions and aggregated `key_unwrap` rows,
`days` (default 365) for standard rows, and `security_days` (default 730) for security
actions such as auth, sharing and key recovery. `key_unwrap` is deliberately routine.

Config lives in `instance_settings` under `audit_retention`: `{days, routine_days,
security_days, exempt_security}`, falling back to the corresponding env settings.
Zero and legacy negative windows retain indefinitely. Hosted positive windows clamp
to 90/365/730-day floors; explicit self-host deployment policy may use shorter windows.
Security exemption also retains security rows indefinitely (default false).

A row the off-database copy has not taken yet (`sink_pending`) outlives its window by up to
`SINK_PENDING_GRACE_DAYS`, so a sink outage cannot lose evidence and a dead sink cannot grow the
table forever. Past that the row goes, copied or not.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import and_, delete, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.config import get_settings
from app.models.audit import (
    RETENTION_ROUTINE,
    RETENTION_SECURITY,
    RETENTION_STANDARD,
    ActorType,
    AuditAction,
    AuditLog,
)
from app.models.instance_setting import InstanceSetting
from app.security.principal import Principal

AUDIT_RETENTION_KEY = "audit_retention"

HOSTED_RETENTION_FLOORS = {"routine_days": 90, "days": 365, "security_days": 730}


class AuditRetentionPolicyError(RuntimeError):
    """Deletion authority cannot be read or validated; no fallback is safe."""


def effective_retention_days(value: int, *, minimum: int) -> int:
    if type(value) is not int or type(minimum) is not int:
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
    if value <= 0:
        return 0
    if value > datetime.timedelta.max.days:
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
    return max(value, minimum)


def _effective_policy(raw: object) -> dict[str, object]:
    if type(raw) is not dict:
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
    settings = get_settings()
    if settings.deployment_kind not in ("hosted", "self_hosted"):
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
    result: dict[str, object] = {}
    for key, default in HOSTED_RETENTION_FLOORS.items():
        env_key = {
            "routine_days": "audit_retention_days_routine",
            "days": "audit_retention_days",
            "security_days": "audit_retention_days_security",
        }[key]
        value = raw.get(key)
        if value is None:
            value = getattr(settings, env_key, default)
        if type(value) is not int:
            raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
        result[key] = effective_retention_days(
            value, minimum=default if settings.deployment_kind == "hosted" else 0
        )
    exempt = raw.get("exempt_security", False)
    if type(exempt) is not bool:
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable")
    result["exempt_security"] = exempt
    return result


async def get_audit_retention(session: AsyncSession) -> dict[str, object]:
    try:
        row = (
            await session.execute(
                select(InstanceSetting.value).where(InstanceSetting.key == AUDIT_RETENTION_KEY)
            )
        ).one_or_none()
        return _effective_policy(row[0] if row is not None else {})
    except Exception:
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable") from None


def retention_cutoffs(
    cfg: Mapping[str, object], now: datetime.datetime
) -> tuple[datetime.datetime | None, datetime.datetime | None, datetime.datetime | None]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("audit_retention_reference_requires_timezone")
    ref = now.astimezone(datetime.UTC)
    try:
        cutoffs = []
        for key in ("routine_days", "days", "security_days"):
            days = cfg[key]
            if type(days) is not int:
                raise ValueError
            cutoffs.append(
                ref - datetime.timedelta(days=days)
                if days > 0 and not (key == "security_days" and cfg["exempt_security"])
                else None
            )
        return cutoffs[0], cutoffs[1], cutoffs[2]
    except (KeyError, TypeError, ValueError, OverflowError):
        raise AuditRetentionPolicyError("audit_retention_policy_unavailable") from None


# Bounded transactions and invocation budget; the next cron resumes remaining rows.
PRUNE_BATCH_SIZE = 10_000
PRUNE_MAX_BATCHES = 10
SINK_PENDING_GRACE_DAYS = 90
_SYSTEM_PRINCIPAL = Principal(ActorType.system, "audit-retention")
_WORKER_PRINCIPAL = Principal.worker("audit-retention")


class AuditPruneError(RuntimeError):
    """A batch did not finish; callers may retry without exposing database errors."""


@dataclass(frozen=True)
class OperatorPruneRequest:
    """A super_admin's manual prune, built from the actual request. The
    dedicated prune session consumes its one-use step-up receipt under the operator's lock
    in the same transaction as the request evidence; a forged Principal alone is refused."""

    admin_id: uuid.UUID
    session_id: uuid.UUID | None
    receipt: str | None = field(repr=False)


class AuditRetentionFloorError(ValueError):
    """A hosted positive window below its 90/365/730-day floor."""


async def set_audit_retention_locked(
    session: AsyncSession, *, update: Mapping[str, object], actor_id: str
) -> dict[str, object]:
    """Write the policy under the policy-row lock with a fixed security audit row, in the
    caller's transaction (the caller commits). Hosted positive windows must meet the
    floors; zero keeps rows indefinitely. Returns the new effective policy."""
    await _locked_policy(session)
    hosted = get_settings().deployment_kind == "hosted"
    value: dict[str, object] = {}
    for key, floor in HOSTED_RETENTION_FLOORS.items():
        days = update.get(key)
        if days is None:
            continue
        if type(days) is not int or days < 0:
            raise AuditRetentionFloorError(key)
        if hosted and 0 < days < floor:
            raise AuditRetentionFloorError(key)
        value[key] = days
    exempt = update.get("exempt_security", False)
    if type(exempt) is not bool:
        raise AuditRetentionFloorError("exempt_security")
    value["exempt_security"] = exempt
    row = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == AUDIT_RETENTION_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    row.value = value
    row.updated_by = actor_id
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=actor_id,
        action=AuditAction.audit_retention_change,
        resource=AUDIT_RETENTION_KEY,
    )
    await session.flush()
    return _effective_policy(value)


async def _maintenance_timeouts(session: AsyncSession) -> None:
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SET LOCAL lock_timeout = '1s'"))
        await session.execute(text("SET LOCAL statement_timeout = '5s'"))


async def _locked_policy(session: AsyncSession) -> dict[str, object]:
    await _maintenance_timeouts(session)
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    await session.execute(
        insert(InstanceSetting)
        .values(key=AUDIT_RETENTION_KEY, value={})
        .on_conflict_do_nothing(index_elements=[InstanceSetting.key])
    )
    row = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == AUDIT_RETENTION_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return _effective_policy(row.value)


async def _record_prune(
    session: AsyncSession,
    principal: Principal,
    operation_id: uuid.UUID,
    ref: datetime.datetime,
    details: AuditDetails,
) -> uuid.UUID:
    row = await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=(
            AuditAction.audit_prune_request
            if details.phase == "request"
            else AuditAction.audit_prune_result
        ),
        resource=str(operation_id),
        details=details,
    )
    # Know the evidence identity before COMMIT; its acknowledgement can be lost.
    row.id = uuid.uuid4()
    row.created_at = ref
    row.updated_at = ref
    return row.id


async def _stop_prune(
    session: AsyncSession,
    principal: Principal,
    operation_id: uuid.UUID,
    ref: datetime.datetime,
    details: AuditDetails,
    *,
    request_id: uuid.UUID | None,
    pending_batch: tuple[uuid.UUID, int] | None,
    completion_id: uuid.UUID | None,
) -> None:
    # Roll back an unfinished batch, then establish the actual committed prefix
    # with primary-key reads. If the store is unavailable, omit the terminal row.
    try:
        await session.rollback()
        if request_id is None:
            return
        await _maintenance_timeouts(session)
        if await session.scalar(select(AuditLog.id).where(AuditLog.id == request_id)) is None:
            return
        if (
            completion_id is not None
            and await session.scalar(select(AuditLog.id).where(AuditLog.id == completion_id))
            is not None
        ):
            return
        count = details.count or 0
        if (
            pending_batch is not None
            and await session.scalar(select(AuditLog.id).where(AuditLog.id == pending_batch[0]))
            is not None
        ):
            count += pending_batch[1]
        await _record_prune(
            session,
            principal,
            operation_id,
            ref,
            AuditDetails(phase="failed", count=count, cutoffs=details.cutoffs),
        )
        await session.commit()
    except (Exception, asyncio.CancelledError):
        return
    finally:
        with suppress(Exception, asyncio.CancelledError):
            await session.rollback()


async def prune_audit_log(
    session: AsyncSession,
    now: datetime.datetime | None = None,
    *,
    batch_size: int = PRUNE_BATCH_SIZE,
    principal: Principal | None = None,
    operator_request: OperatorPruneRequest | None = None,
) -> int:
    """Service-owned bounded pruning; every committed delete retains its result.

    No crypto boundary is opened. Lock order is the operator (manual prune only: its fresh
    step-up receipt is consumed with the request evidence), then the policy row, then audit
    UUIDs. The system/worker paths are unchanged.
    """
    if operator_request is not None:
        if principal is not None:
            raise PermissionError("audit_prune_authority_unavailable")
        principal = Principal(ActorType.admin, str(operator_request.admin_id))
    else:
        principal = principal if principal is not None else _SYSTEM_PRINCIPAL
        if principal not in (_SYSTEM_PRINCIPAL, _WORKER_PRINCIPAL):
            raise PermissionError("audit_prune_authority_unavailable")
    if type(batch_size) is not int or not 1 <= batch_size <= PRUNE_BATCH_SIZE:
        raise ValueError("invalid_audit_prune_batch_size")
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError("audit_prune_requires_dedicated_session")
    ref = now if now is not None else datetime.datetime.now(datetime.UTC)
    if ref.tzinfo is None or ref.utcoffset() is None:
        raise ValueError("audit_retention_reference_requires_timezone")
    ref = ref.astimezone(datetime.UTC)
    operation_id = uuid.uuid4()
    deleted = 0
    request_id: uuid.UUID | None = None
    pending_batch: tuple[uuid.UUID, int] | None = None
    completion_id: uuid.UUID | None = None
    cutoffs: tuple[datetime.datetime | None, datetime.datetime | None, datetime.datetime | None] = (
        None,
        None,
        None,
    )
    try:
        if operator_request is not None:
            from app.services.admin_factors import consume_operator_step_up_locked

            await consume_operator_step_up_locked(
                session,
                admin_id=operator_request.admin_id,
                session_id=operator_request.session_id,
                receipt=operator_request.receipt,
                purpose="audit_prune",
                target="instance",
                now=ref,
            )
        cutoffs = retention_cutoffs(await _locked_policy(session), ref)
        request_id = await _record_prune(
            session,
            principal,
            operation_id,
            ref,
            AuditDetails(phase="request", count=0, cutoffs=cutoffs),
        )
        await session.commit()
        for _ in range(PRUNE_MAX_BATCHES):
            # Re-read under lock even though expire_on_commit is disabled by callers.
            cutoffs = retention_cutoffs(await _locked_policy(session), ref)
            conditions = [
                and_(
                    AuditLog.retention_class == retention_class,
                    AuditLog.created_at < cutoff,
                    or_(
                        ~AuditLog.sink_pending,
                        AuditLog.created_at
                        < cutoff - datetime.timedelta(days=SINK_PENDING_GRACE_DAYS),
                    ),
                )
                for retention_class, cutoff in zip(
                    (RETENTION_ROUTINE, RETENTION_STANDARD, RETENTION_SECURITY),
                    cutoffs,
                    strict=True,
                )
                if cutoff is not None
            ]
            ids = []
            if conditions:
                ids = list(
                    (
                        await session.execute(
                            select(AuditLog.id)
                            .where(
                                or_(*conditions),
                                or_(
                                    AuditLog.resource.is_(None),
                                    AuditLog.resource != str(operation_id),
                                ),
                            )
                            .order_by(AuditLog.id)
                            .limit(batch_size)
                            .with_for_update()
                        )
                    ).scalars()
                )
            if not ids:
                completion_id = await _record_prune(
                    session,
                    principal,
                    operation_id,
                    ref,
                    AuditDetails(phase="complete", count=deleted, cutoffs=cutoffs),
                )
                await session.commit()
                return deleted
            result = await session.execute(
                delete(AuditLog)
                .where(AuditLog.id.in_(ids))
                .returning(AuditLog.id)
                .execution_options(synchronize_session=False)
            )
            count = len(list(result.scalars()))
            batch_id = await _record_prune(
                session,
                principal,
                operation_id,
                ref,
                AuditDetails(phase="batch", count=count, cutoffs=cutoffs),
            )
            pending_batch = (batch_id, count)
            await session.commit()
            deleted += count
            pending_batch = None
        completion_id = await _record_prune(
            session,
            principal,
            operation_id,
            ref,
            AuditDetails(phase="complete", count=deleted, cutoffs=cutoffs),
        )
        await session.commit()
        return deleted
    except HTTPException:
        # The operator's step-up/session refusal precedes any evidence or deletion.
        with suppress(Exception):
            await session.rollback()
        raise
    except (Exception, asyncio.CancelledError) as exc:
        await _stop_prune(
            session,
            principal,
            operation_id,
            ref,
            AuditDetails(phase="failed", count=deleted, cutoffs=cutoffs),
            request_id=request_id,
            pending_batch=pending_batch,
            completion_id=completion_id,
        )
        if isinstance(exc, asyncio.CancelledError):
            raise asyncio.CancelledError from None
        if isinstance(exc, AuditRetentionPolicyError):
            raise AuditRetentionPolicyError("audit_retention_policy_unavailable") from None
        raise AuditPruneError("audit_prune_retryable") from None
