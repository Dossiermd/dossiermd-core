"""Which other families an open screen must refresh for, after a change in one family.

Read the families BEFORE the commit and publish after it: a query after the commit could fail and
lose an answer that is shown only once, such as a recovery phrase, and a change that cuts a link
leaves nothing to follow afterwards.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import ACTIVE_CONNECTION_STATUSES, ConnectionStatus, UnitConnection
from app.models.member_link import LinkStatus, MemberLink
from app.models.share import SharedRecord, ShareStatus
from app.realtime import publish_change

logger = logging.getLogger(__name__)

# Far above the connected tree's own budget: each family spends that budget from its own side, so
# in a large network a family can show people of one that would not show it.
_MAX_FAMILIES = 500
_PUBLISH_TIMEOUT_S = 2.0
_AT_ONCE = 20  # families told at the same time; well under the Redis pool's own size

#: Who is related to whom, or who is shown at all, has changed. Family history lists conditions by
#: kinship. A corrected name or date sends ``tree`` alone: reading family history is costly (it
#: locks every sharing family and records each read).
KINSHIP = ("tree", "family-history")


async def tree_families(session: AsyncSession, family_id: uuid.UUID) -> list[uuid.UUID]:
    """The family first, then every other one whose connected tree can show its people. A family
    farther away shows blood relatives too, so this follows the same confirmed links as
    ``assemble_connected_tree``, nearest first."""
    found = [family_id]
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
        discovered = {fid for sides in rows for fid in sides}.difference(found)
        level = sorted(discovered)[: _MAX_FAMILIES - len(found)]
        found += level
    return found


async def _connected_families(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """The families whose connection list names this one, linked or only asked."""
    rows = await session.execute(
        select(UnitConnection.requester_family_id, UnitConnection.addressee_family_id).where(
            UnitConnection.status.in_(ACTIVE_CONNECTION_STATUSES),
            or_(
                UnitConnection.requester_family_id == family_id,
                UnitConnection.addressee_family_id == family_id,
            ),
        )
    )
    return {fid for sides in rows for fid in sides} - {family_id}


async def _sharing_families(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """The families that share a record with this one, in either direction, connected or not."""
    rows = await session.execute(
        select(SharedRecord.owner_family_id, SharedRecord.recipient_family_id).where(
            SharedRecord.status == ShareStatus.active,
            or_(
                SharedRecord.owner_family_id == family_id,
                SharedRecord.recipient_family_id == family_id,
            ),
        )
    )
    return {fid for sides in rows for fid in sides} - {family_id}


async def publish_each(redis: Any, family_ids: Iterable[uuid.UUID], *resources: str) -> None:
    """One hint per family and resource, the first families first. A Redis that hangs holds the
    answer for one timeout, not for one per hint."""

    async def tell(family_id: uuid.UUID) -> None:
        for resource in resources:
            await publish_change(redis, family_id, resource)

    try:
        async with asyncio.timeout(_PUBLISH_TIMEOUT_S):
            for batch in itertools.batched(dict.fromkeys(family_ids), _AT_ONCE, strict=False):
                await asyncio.gather(*(tell(family_id) for family_id in batch))
    except TimeoutError:
        logger.warning("live refresh ran out of time; some open screens stay as they were")


@dataclass(frozen=True)
class Going:
    """Who must hear that a person or a whole family is going, read before the commit. The server
    stops naming them, and refuses their shared records and emergency access, from that commit."""

    trees: list[uuid.UUID]
    connected: set[uuid.UUID]
    sharing: set[uuid.UUID]


async def going_from(session: AsyncSession, *family_ids: uuid.UUID) -> Going:
    going = Going([], set(), set())
    for family_id in family_ids:
        going.trees.extend(await tree_families(session, family_id))
        going.connected.update(await _connected_families(session, family_id))
        going.sharing.update(await _sharing_families(session, family_id))
    return going


async def publish_going(redis: Any, going: Going) -> None:
    await publish_each(redis, going.trees, "members", "links", *KINSHIP)
    await publish_each(redis, going.connected, "connections", "break-glass")
    await publish_each(redis, going.sharing, "shares")


async def publish_swept(redis: Any, going: Going) -> None:
    """The worker's part is done: the person's place is shown again without their name and with a
    hereditary condition that stays, or the links, shares and emergency requests are gone."""
    await publish_each(redis, going.trees, "members", "links", "tree")
    await publish_each(redis, going.connected, "break-glass", "notifications")
    await publish_each(redis, going.sharing, "shares")
