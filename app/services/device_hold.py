"""New-device hold on sensitive changes.

A stolen password should not be able to change the account's way back in during the hour after
the new-device alert goes out. Each held route calls ``require_settled_device`` straight after
authentication, before any state change, secret or KDF. A refusal is not a session end: it is a
403 with a typed ``detail``, and the session keeps working.
"""

from __future__ import annotations

import datetime
import math

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.deps import CurrentUser
from app.models.audit import AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.user import User

DEVICE_HOLD_MINUTES = 60
_HOLD = datetime.timedelta(minutes=DEVICE_HOLD_MINUTES)
_REFUSAL_ROW_EVERY = datetime.timedelta(minutes=1)


def _utc(value: datetime.datetime) -> datetime.datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)


async def _refusal_row_due(session: AsyncSession, actor_id: str, now: datetime.datetime) -> bool:
    if session.get_bind().dialect.name == "postgresql" and not await session.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"security-hold-refused:{actor_id}"},
    ):
        return False  # a refusal at the same moment is writing the row
    recorded = await session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == AuditAction.security_hold_refused,
            AuditLog.actor_id == actor_id,
            AuditLog.created_at > now - _REFUSAL_ROW_EVERY,
        )
        .limit(1)
    )
    return recorded is None


async def require_settled_device(session: AsyncSession, current: CurrentUser) -> None:
    """Refuse a session on a device first seen under an hour ago, unless the account is that
    young too (the registering install). No ``device_id`` (a legacy token) means no hold."""
    if current.device_id is None:
        return
    row = (
        await session.execute(
            select(UserDevice.created_at, UserDevice.reactivated_at, User.created_at)
            .join(User, User.id == UserDevice.user_id)
            .where(UserDevice.id == current.device_id, UserDevice.user_id == current.user_id)
        )
    ).one_or_none()
    if row is None:
        return
    device_at, account_at = _utc(row[1] or row[0]), _utc(row[2])
    now = datetime.datetime.now(datetime.UTC)
    remaining = device_at + _HOLD - now
    if remaining <= datetime.timedelta(0) or abs(device_at - account_at) <= _HOLD:
        return
    seconds = math.ceil(remaining.total_seconds())
    minutes = math.ceil(seconds / 60)
    device_id = current.device_id
    actor_id = current.principal.actor_id
    await session.rollback()
    # The hold runs before any rate limit, so one row a minute bounds what a stolen session
    # can write here. The refusal itself still answers every time.
    if await _refusal_row_due(session, actor_id, now):
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=actor_id,
            action=AuditAction.security_hold_refused,
            resource=f"device:{device_id}",
        )
    await session.commit()
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        {
            "code": "security_hold",
            "message": (
                f"For your safety, this change is available {minutes} "
                f"minute{'' if minutes == 1 else 's'} after signing in on a new device."
            ),
            "retry_after_seconds": seconds,
        },
    )
