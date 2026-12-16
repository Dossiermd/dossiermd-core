"""Platform detectors."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.secops import SecopsEvent
from app.services.secops.alerts import Fire
from app.services.secops.detectors import Detector, TickContext, Window
from app.services.secops.detectors.common import in_window
from app.services.secops.mutes import as_utc
from app.services.secops.rules import Rule

_CRITICAL_ROWS = 3
_CRITICAL_FAMILIES = 2
# `unsupported` too: a database keeps its dialect at run time, so a live sensor that reads it
# has lost a view, a grant or the decoy table.
_BLIND_STATES = ("blind", "degraded", "stale", "unsupported")


async def key_integrity(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    rows = list(
        await session.execute(
            select(
                SecopsEvent.target_hash,
                func.count(),
                func.sum(SecopsEvent.count),
                func.max(SecopsEvent.last_seen_at),
            )
            .where(*in_window(window, rule.kinds))
            .group_by(SecopsEvent.target_hash)
        )
    )
    if not rows:
        return []
    observed = sum(int(count) for _, _, count, _ in rows)
    # Rows, not reads: repeated reads of one bad value coalesce into one family-minute row.
    stored_rows = sum(int(held) for _, held, _, _ in rows)
    # The collector drops the family on a `/shared/*` route and on its degrade ladder, so those
    # rows reach the count and never the family total.
    families = sum(target is not None for target, _, _, _ in rows)
    return [
        Fire(
            rule_id=rule.id,
            entity_type="instance",
            entity_key="instance",
            observed=observed,
            evidence_until=max(as_utc(latest) for _, _, _, latest in rows),
            severity="critical"
            if stored_rows >= _CRITICAL_ROWS or families >= _CRITICAL_FAMILIES
            else None,
        )
    ]


async def sensor_blind(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    # Only a stored `live` counts, so the very first tick, which reads tick-fed sensors stale on
    # purpose, has nothing to move from.
    moved = [
        sensor_id
        for sensor_id, reading in context.sensors.items()
        if reading.state in _BLIND_STATES
        and (earlier := context.previous_sensors.get(sensor_id)) is not None
        and earlier.state == "live"
    ]
    if not moved:
        return []
    return [
        Fire(
            rule_id=rule.id,
            entity_type="instance",
            entity_key="instance",
            observed=len(moved),
            evidence_until=context.now,
        )
    ]


DETECTORS: dict[str, Detector] = {
    "platform.key_integrity": key_integrity,
    "platform.sensor_blind": sensor_blind,
}
