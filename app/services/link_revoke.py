"""Who may revoke an outward document/collection or report link.

A member-role login used to be able to revoke ANY link of the family, cutting off a doctor's
access to someone else's share. The rule now: the link's creator (while they can still write
to the family), or an owner/admin. A link whose creator is gone (``created_by_user_id`` is
``ON DELETE SET NULL``) is owner/admin only. Listings carry the same answer per caller as
``can_revoke`` so clients offer Revoke only where it will be accepted.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import user_can_write, user_is_admin

#: The stable refusal for revoking a link someone else made.
LINK_REVOKE_FORBIDDEN = {
    "code": "link_revoke_forbidden",
    "message": "Only the person who created this link, or a family owner or admin, can revoke it.",
}


def may_revoke_link(
    created_by_user_id: uuid.UUID | None, user_id: uuid.UUID, *, can_write: bool, is_admin: bool
) -> bool:
    """The one revoke rule: a writer who created the link, or an owner/admin."""
    return can_write and (is_admin or created_by_user_id == user_id)


async def link_revoke_rights(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[bool, bool]:
    """(can_write, is_admin) for the caller in this family, read once per request."""
    return (
        await user_can_write(session, user_id, family_id),
        await user_is_admin(session, user_id, family_id),
    )


async def require_link_revoker(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, created_by: uuid.UUID | None
) -> None:
    """403 ``link_revoke_forbidden`` unless the caller may revoke this in-family link. Callers
    404 a foreign-family id FIRST, so this tells a member nothing they could not already list."""
    can_write, is_admin = await link_revoke_rights(session, family_id, user_id)
    if not may_revoke_link(created_by, user_id, can_write=can_write, is_admin=is_admin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, LINK_REVOKE_FORBIDDEN)
