"""ARQ job bodies. They are registered unconditionally, so each stops at the flag, except the
audit rules, which always run, and the prune: it only closes, deletes and clears, and retention
must hold after a rollback."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from app import db
from app.config import get_settings
from app.services.secops import alerts, audit_rules, deadman, engine, feeds, notify, prune

logger = logging.getLogger(__name__)


async def secops_audit_rules(ctx: dict[str, Any]) -> int:
    # Apart from the tick, so a slow rule here cannot spend the tick's time, nor the reverse.
    return await audit_rules.run_audit_rules(db.SessionLocal, ctx.get("redis"))


async def secops_tick(ctx: dict[str, Any]) -> int:
    if not get_settings().secops_enabled:
        return 0
    result = await engine.run_tick(redis=ctx["redis"], heartbeat=deadman.ping_heartbeat)
    return result.fires


async def secops_notify(ctx: dict[str, Any]) -> int:
    if not get_settings().secops_enabled:
        return 0
    return (await notify.run_notify()).alerts


async def secops_prune(ctx: dict[str, Any]) -> dict[str, int]:
    if not get_settings().secops_enabled:
        # The tick that normally closes these is stopped, and an open row keeps its identifier.
        try:
            async with db.SessionLocal() as session:
                await alerts.auto_resolve(session, datetime.now(UTC))
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - a failed close must not cost the night's deletes
            # The class name only: a driver error's text carries the statement's bound parameters.
            logger.warning("secops rollback close failed: %s", type(exc).__name__)
    return await prune.run_prune()


async def secops_feeds(ctx: dict[str, Any]) -> dict[str, int]:
    """Counts per fetched feed. A feed missing from the result failed, which is not zero."""
    if not get_settings().secops_enabled:
        return {}
    counts = await feeds.refresh_feeds(now=datetime.now(UTC))
    await feeds.reload_ranges()
    return counts
