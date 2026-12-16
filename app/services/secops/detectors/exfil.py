"""Exfiltration detectors."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.secops.alerts import Fire
from app.services.secops.detectors import Detector, TickContext, Window
from app.services.secops.rules import Rule


async def key_canary(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    unwraps = {} if context.kms is None else context.kms.canary
    callers = {caller for caller, count in unwraps.items() if count > 0}
    if not callers:
        return []
    return [
        Fire(
            rule_id=rule.id,
            entity_type="instance",
            entity_key="instance",
            observed=sum(unwraps.values()),
            evidence_until=context.now,
            # Taken from the key service alone: the audit log is what this attacker can write.
            severity="high" if callers == {"worker"} else None,
        )
    ]


DETECTORS: dict[str, Detector] = {
    "exfil.key_canary": key_canary,
}
