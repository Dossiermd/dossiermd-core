"""Whose clock a hub resolves on when there is no request zone: a share link
uses its CREATOR's account timezone, an archive its EXPORTER's; UTC when unknown."""

from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.localization import is_valid_timezone
from app.models.audit import ActorType
from app.models.user import User
from app.security.principal import Principal

UTC = ZoneInfo("UTC")


async def user_zone(session: AsyncSession, user_id: uuid.UUID | None) -> ZoneInfo:
    if user_id is None:
        return UTC
    user = await session.get(User, user_id)
    name = user.timezone if user is not None else None
    return ZoneInfo(name) if name and is_valid_timezone(name) else UTC


async def principal_zone(session: AsyncSession, principal: Principal) -> ZoneInfo:
    if principal.actor_type != ActorType.user:
        return UTC  # CLI / worker / move-out transports have no account zone
    try:
        return await user_zone(session, uuid.UUID(principal.actor_id))
    except ValueError:
        return UTC
