"""Which other families an open screen must refresh for, after a change in one family.

Read the families BEFORE the commit and publish after it: a query after the commit could fail and
lose an answer that is shown only once, such as a recovery phrase, and a change that cuts a link
leaves nothing to follow afterwards.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import ACTIVE_CONNECTION_STATUSES, ConnectionStatus, UnitConnection
from app.models.member_link import LinkStatus, MemberLink
from app.realtime import publish_change
from app.services.family_tree import DEFAULT_MAX_UNITS


async def tree_families(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """The family and every other one whose connected tree can show its people. A family farther
    away shows blood relatives too, so this follows the same confirmed links, nearest first and
    within the same budget, as ``assemble_connected_tree``."""
    found = {family_id}
    level = [family_id]
    while level:
        rows = await session.execute(
            select(MemberLink.a_family_id, MemberLink.b_family_id)
            .join(UnitConnection, UnitConnection.id == MemberLink.connection_id)
            .where(
                MemberLink.status == LinkStatus.confirmed,
                UnitConnection.status == ConnectionStatus.accepted,
                or_(MemberLink.a_family_id.in_(level), MemberLink.b_family_id.in_(level)),
            )
        )
        discovered = {fid for sides in rows for fid in sides} - found
        level = sorted(discovered)[: DEFAULT_MAX_UNITS - len(found)]
        found.update(level)
    return found


async def connected_families(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """The families whose connection list names this one, linked or only asked."""
    rows = await session.execute(
        select(UnitConnection.requester_family_id, UnitConnection.addressee_family_id).where(
            and_(
                UnitConnection.status.in_(ACTIVE_CONNECTION_STATUSES),
                or_(
                    UnitConnection.requester_family_id == family_id,
                    UnitConnection.addressee_family_id == family_id,
                ),
            )
        )
    )
    return {fid for sides in rows for fid in sides} - {family_id}


async def publish_each(redis, family_ids: Collection[uuid.UUID], resource: str) -> None:
    """One hint per family, sent together: a Redis that hangs holds the answer for one timeout,
    not for one per family."""
    await asyncio.gather(*(publish_change(redis, fid, resource) for fid in family_ids))
