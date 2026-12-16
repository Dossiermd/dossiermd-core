"""One-shot operator bootstrap: a durable consumed marker committed with the first operator.

``operator_bootstrap`` in ``instance_settings`` is ``{"consumed": false|true}``. The first
deliberate creation inserts/locks that row and commits ``{"consumed": true}`` in the same
transaction as the operator, so exactly one concurrent creator wins and deleting every
operator never re-opens first-operator creation. A malformed marker refuses; absence is
never inferred from an unreadable row (``get_setting`` is deliberately not used).

Lock order: settings row -> operator. Never a browser context. Dormant until the operator
factor work wires the CLI and removes the env bootstrap.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.instance_setting import InstanceSetting

BOOTSTRAP_KEY = "operator_bootstrap"
_UPDATED_BY = "operator-bootstrap"


def _consumed(value: Any) -> bool:
    if (
        not isinstance(value, dict)
        or set(value) != {"consumed"}
        or type(value["consumed"]) is not bool
    ):
        raise ValueError("bootstrap_marker_invalid")
    return value["consumed"]


async def lock_bootstrap_marker(session: AsyncSession) -> InstanceSetting:
    """Seed (if absent) then row-lock the marker; backfill when any operator exists."""
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    await session.execute(
        insert(InstanceSetting)
        .values(key=BOOTSTRAP_KEY, value={"consumed": False}, updated_by=_UPDATED_BY)
        .on_conflict_do_nothing(index_elements=[InstanceSetting.key])
    )
    marker = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == BOOTSTRAP_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    any_operator = await session.scalar(select(AdminUser.id).limit(1))
    if not _consumed(marker.value) and any_operator is not None:
        marker.value = {"consumed": True}
        marker.updated_by = _UPDATED_BY
        await session.flush()
    return marker


async def provision_admin_locked(
    session: AsyncSession,
    *,
    email: str,
    password_hash: str,
    display_name: str,
    role: AdminRole,
    now: datetime,
    require_first: bool,
) -> AdminUser:
    """Create one operator in the caller's transaction; the caller commits.

    ``require_first=True`` is the first-operator path and refuses a consumed marker with
    ``ValueError("bootstrap_consumed")``. ``False`` is deliberate, audited offline
    provisioning/recovery. Hash the password before calling: no KDF runs under the lock.
    """
    if require_first and role is not AdminRole.super_admin:
        raise ValueError("first_operator_role")
    marker = await lock_bootstrap_marker(session)
    if require_first and _consumed(marker.value):
        raise ValueError("bootstrap_consumed")
    email = email.strip().lower()
    if await session.scalar(select(AdminUser.id).where(AdminUser.email == email)) is not None:
        raise ValueError("operator_exists")
    admin = AdminUser(
        email=email,
        password_hash=password_hash,
        display_name=display_name,
        role=role,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    session.add(admin)
    await session.flush()
    marker.value = {"consumed": True}
    marker.updated_by = _UPDATED_BY
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id="operator-cli",
        action=AuditAction.admin_account_create,
        resource=str(admin.id),
        reason="first_operator_bootstrap" if require_first else "offline_operator_recovery",
    )
    await session.flush()
    return admin
