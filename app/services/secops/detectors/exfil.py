"""Exfiltration detectors."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.secops.alerts import Fire
from app.services.secops.detectors import Detector, TickContext, Window
from app.services.secops.rules import Rule


async def family_key_request(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    requests = 0 if context.kms is None else sum(context.kms.family_key.values())
    if not requests:
        return []
    return [
        Fire(
            rule_id=rule.id,
            entity_type="instance",
            entity_key="instance",
            observed=requests,
            evidence_until=context.now,
        )
    ]


DETECTORS: dict[str, Detector] = {
    "exfil.family_key_request": family_key_request,
}
