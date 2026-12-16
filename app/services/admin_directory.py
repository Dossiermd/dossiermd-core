"""Operator directory guards shared by the HTTP routes and the race schedules.

The bootstrap marker row is the directory guard: taken first, it serializes concurrent
demotions, deactivations and deletions around the last-active-super-admin check. Both
operators are then locked in UUID order before any recheck (sorted two-account locks).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_user import AdminRole, AdminUser
from app.services.admin_bootstrap import lock_bootstrap_marker
from app.services.admin_factors import lock_operators_sorted


async def lock_directory(session: AsyncSession, ids: list[UUID]) -> dict[UUID, AdminUser]:
    """Directory guard, then the named operators in UUID order (fresh, locked)."""
    await lock_bootstrap_marker(session)
    return await lock_operators_sorted(session, ids)


async def refuse_last_super_admin_locked(
    session: AsyncSession, *, target: AdminUser, removing: bool
) -> None:
    """Under the directory guard: refuse to demote, deactivate or delete the last ACTIVE
    super_admin (the console is never orphaned)."""
    if not removing or target.role != AdminRole.super_admin or not target.is_active:
        return
    others = await session.scalar(
        select(func.count())
        .select_from(AdminUser)
        .where(
            AdminUser.role == AdminRole.super_admin,
            AdminUser.is_active.is_(True),
            AdminUser.id != target.id,
        )
    )
    if not others:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "can't remove the last super-admin")
