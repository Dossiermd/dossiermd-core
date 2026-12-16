"""What a rule is handed, and the one way a rule runs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import extension_secops_detectors
from app.services.secops.alerts import Fire
from app.services.secops.db_sensors import DbDeltas
from app.services.secops.kms_tripwires import KmsDeltas
from app.services.secops.rules import Rule
from app.services.secops.sensors import SensorReading


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class TickContext:
    db: DbDeltas | None
    sensors: dict[str, SensorReading]
    previous_sensors: dict[str, SensorReading]
    now: datetime
    kms: KmsDeltas | None = None


Detector = Callable[[AsyncSession, Rule, Window, TickContext], Awaitable[list[Fire]]]

# Below the definitions, because each of these modules imports them from this package.
from app.services.secops.detectors import exfil, insider, platform  # noqa: E402
from app.services.secops.detectors.threshold import evaluate_threshold  # noqa: E402

CORE_DETECTORS: dict[str, Detector] = {
    **exfil.DETECTORS,
    **insider.DETECTORS,
    **platform.DETECTORS,
}
# The core's detectors, then each loaded extension's (`Extension.secops_detectors`).
CUSTOM: dict[str, Detector] = {
    **CORE_DETECTORS,
    **extension_secops_detectors(CORE_DETECTORS),
}


async def detect(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    if rule.shape == "threshold":
        return await evaluate_threshold(session, rule, window)
    detector = CUSTOM.get(rule.id)
    return [] if detector is None else await detector(session, rule, window, context)
