"""Pack all of a family's old readings at once, where the app packs a second's worth per read."""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import measurement_compaction as compaction


async def compact_family(
    session: AsyncSession, family_id: uuid.UUID, *, now: datetime.datetime
) -> compaction.CompactionStats:
    stats = compaction.CompactionStats()
    watermark, settle = compaction._cutoffs(now)
    groups = await compaction._candidate_groups(session, family_id, watermark, settle, stats=stats)
    if not groups:
        return stats
    await session.commit()
    try:
        await compaction._pack_groups(
            session, family_id, groups, watermark=watermark, settle=settle, stats=stats
        )
    except compaction.FamilyBusy:
        await session.rollback()
    await compaction._record_run(session, family_id, stats)
    return stats
