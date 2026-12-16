"""The off-host alarm: the key service's counts reach the webhook by a path with no stores in it.

An RCE in the api holds the database URL, the Redis URL and the secret behind every MAC, so it can
silence the console path. This path keeps its cursor in process memory and posts straight out, so
it ignores `DM_SECOPS_ENABLED` and touches neither store while it runs. It lives in the worker,
which needs both to start and exits if Redis goes, so it stops with the worker. Its payload holds
counts, fixed names and the configured `DM_AUTH_REGION`, so regions sharing one receiver can be
told apart. A worker restart replays nonzero counts once.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.config import get_settings
from app.services.secops import kms_tripwires, notify, sensors
from app.services.secops.constants import KMS_ALARM_INTERVAL_S

logger = logging.getLogger(__name__)


@dataclass
class Cursor:
    boot_id: str | None = None
    canary: dict[str, int] = field(default_factory=dict)
    spread: dict[str, int] = field(default_factory=dict)
    spread_limit: dict[str, int] = field(default_factory=dict)


def _gained(seen: Mapping[str, int], reported: Mapping[str, int]) -> dict[str, int]:
    return {
        key: count - seen.get(key, 0) for key, count in reported.items() if count > seen.get(key, 0)
    }


async def check(cursor: Cursor) -> None:
    """One pass. The cursor moves only on a delivered post, so a failed one retries."""
    report = await kms_tripwires.read_report()
    if report.state != "ok":
        return
    if report.boot_id != cursor.boot_id:
        cursor.boot_id = report.boot_id
        cursor.canary, cursor.spread, cursor.spread_limit = {}, {}, {}
    spread = report.spread or {}
    limit = report.spread_limit or {}
    gained = {
        "canary": _gained(cursor.canary, report.canary),
        "spread": _gained(cursor.spread, spread),
        "spread_limit": _gained(cursor.spread_limit, limit),
    }
    if not any(gained.values()):
        return
    payload = {
        "source": "dossiermd-kms",
        "region": get_settings().auth_region,
        "boot_id": report.boot_id,
        **gained,
    }
    if await notify.post_webhook(payload):
        cursor.canary, cursor.spread, cursor.spread_limit = dict(report.canary), spread, limit


async def run_loop() -> None:
    cursor = Cursor()
    while True:
        try:
            await check(cursor)
        except Exception as exc:  # noqa: BLE001 - the alarm outlives any one pass
            logger.warning("kms alarm pass failed: %s", type(exc).__name__)
        await asyncio.sleep(KMS_ALARM_INTERVAL_S)


def start(role: str) -> asyncio.Task[None] | None:
    if get_settings().kms_backend != "service" or not sensors.webhook_usable():
        return None
    return asyncio.create_task(run_loop(), name=f"secops-kms-alarm-{role}")


async def stop(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
