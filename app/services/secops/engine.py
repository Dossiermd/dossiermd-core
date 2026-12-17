"""One detection pass, from the buffered signals to the heartbeat.

Notification is a separate job, so a stalled mail relay cannot stop detection.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import get_settings
from app.extensions import decoys as extension_decoys
from app.services import audit_retention
from app.services.secops import (
    alerts,
    db_sensors,
    detectors,
    flusher,
    kms_tripwires,
    mutes,
    rediscovery,
    sensors,
    state,
)
from app.services.secops.alerts import Fire
from app.services.secops.constants import (
    REDISCOVERY_BATCH,
    REDISCOVERY_LOOKBACK_S,
    RULE_STATEMENT_TIMEOUT_MS,
    TICK_LOCK_KEY,
    TICK_LOCK_TTL_S,
    TICK_WINDOW_LAG_S,
)
from app.services.secops.db_sensors import DbDeltas
from app.services.secops.detectors import TickContext, Window
from app.services.secops.detectors.insider import retention_windows
from app.services.secops.kms_tripwires import KmsDeltas
from app.services.secops.rules import RULES, Rule
from app.services.secops.sensors import SensorReading

logger = logging.getLogger(__name__)

Heartbeat = Callable[[], Awaitable[bool]]

# nosemgrep: avoid-sqlalchemy-text -- an integer constant; SET cannot take a bound parameter
_RULE_TIMEOUT = text(f"SET LOCAL statement_timeout = {RULE_STATEMENT_TIMEOUT_MS}")
_ACCOUNT = "account"
_AUDIT_TAMPER = "insider.audit_tamper"
_SENSOR_BLIND = "platform.sensor_blind"


@dataclass(frozen=True)
class TickResult:
    ran: bool
    fires: int
    failed_rules: tuple[str, ...]


def _log_failure(what: str, exc: Exception) -> None:
    # The class name only: a driver error's text carries the statement's bound parameters.
    logger.warning("secops %s failed: %s", what, type(exc).__name__)


async def _flush(redis: Any) -> None:
    try:
        await flusher.flush_now(redis=redis)
    except Exception as exc:  # noqa: BLE001 - requeued, and the rules still read what landed
        _log_failure("tick flush", exc)


async def _read_the_audit_log(now: datetime) -> bool:
    """True when rediscovery stopped at its batch, so audit rows are still unread."""
    async with db.SessionLocal() as session:
        rediscovered = await rediscovery.rediscover_audit(session, now)
        await session.commit()
        await rediscovery.roll_up_unwraps(session, now)
        await session.commit()
        await rediscovery.sweep_erased(session, now)
        await session.commit()
    return rediscovered >= REDISCOVERY_BATCH


async def _read_the_database(now: datetime) -> DbDeltas | None:
    async with db.SessionLocal() as session:
        readings = await db_sensors.read_catalogs(session, now)
        if readings.unsupported:
            await db_sensors.record_unsupported(session, now)
            await session.commit()
            return None
        decoys = extension_decoys()
        if decoys is not None:
            await decoys.seed_if_empty(session, readings)
        deltas = await db_sensors.apply_baseline(session, readings, now)
        owed = await db_sensors.with_owed(session, deltas)
        await session.commit()
        return owed


async def _read_the_key_service(now: datetime) -> KmsDeltas | None:
    # First, because a stalled key service must not hold a pooled connection for its timeout.
    report = await kms_tripwires.read_report()
    try:
        async with db.SessionLocal() as session:
            if report.state == "ok":
                deltas = await kms_tripwires.apply_report(session, report, now)
            else:
                await kms_tripwires.note_unread(session, report)
                deltas = await kms_tripwires.owed(session)
            await session.commit()
            return deltas
    except Exception as exc:  # noqa: BLE001 - held in the row, so a later tick still delivers it
        _log_failure("key service stage", exc)
        return None


async def _read_the_sensors(now: datetime, redis: Any) -> dict[str, SensorReading]:
    async with db.SessionLocal() as session:
        return await sensors.evaluate(session, now, redis=redis)


def _window_end(now: datetime) -> datetime:
    return now - timedelta(seconds=TICK_WINDOW_LAG_S)


def _window(rule: Rule, now: datetime, last_end: datetime | None) -> Window:
    end = _window_end(now)
    start = end - timedelta(seconds=rule.window_seconds)
    # A one-shot event leaves a fixed window during an outage. A counted rule keeps its window:
    # a burst wholly inside an outage is not reconstructed, and `platform.sensor_blind` reports it.
    if rule.threshold == 1 and last_end is not None:
        floor = end - timedelta(seconds=REDISCOVERY_LOOKBACK_S)
        start = min(start, max(last_end, floor))
    return Window(start=start, end=end)


async def _without_erased(session: AsyncSession, fires: list[Fire]) -> list[Fire]:
    # A buffered row can land after this tick's sweep. The next sweep clears the row, but an alert
    # keyed on the raw id would outlive the erasure.
    accounts = {
        user_id
        for fire in fires
        if fire.entity_type == _ACCOUNT
        and (user_id := rediscovery.uuid_or_none(fire.entity_key)) is not None
    }
    if not accounts:
        return fires
    erased = {str(user_id) for user_id in await rediscovery.missing_users(session, accounts)}
    return [fire for fire in fires if fire.entity_type != _ACCOUNT or fire.entity_key not in erased]


async def _run_rule(rule: Rule, window: Window, context: TickContext) -> tuple[int, bool]:
    """How many fires landed, and whether a fire on this tick's own evidence did not."""
    async with db.SessionLocal() as session:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(_RULE_TIMEOUT)
        fires = await detectors.detect(session, rule, window, context)
        fires = await _without_erased(session, fires)
        # Counted apart: a sibling swallowed on evidence an operator judged says nothing about a
        # delta's fire, and holding that delta would refire it, and reopen it once closed.
        fresh = [fire for fire in fires if mutes.as_utc(fire.evidence_until) >= context.now]
        older = [fire for fire in fires if mutes.as_utc(fire.evidence_until) < context.now]
        landed = await alerts.record_fires(session, rule, fresh, context.now)
        recorded = landed + await alerts.record_fires(session, rule, older, context.now)
        await session.commit()
        return recorded, landed < len(fresh)


async def _run_rules(
    context: TickContext, last_end: datetime | None, holds: dict[str, datetime]
) -> tuple[int, list[str], dict[str, str], list[str]]:
    prepare = get_settings().session_mode == "prepare"
    fires = 0
    failed: list[str] = []
    held: dict[str, str] = {}
    swallowed: list[str] = []
    for rule in RULES:
        if rule.requires_enforce and prepare:
            continue
        window = _window(rule, context.now, holds.get(rule.id, last_end))
        try:
            landed, lost = await _run_rule(rule, window, context)
            fires += landed
            if lost:
                swallowed.append(rule.id)
        except Exception as exc:  # noqa: BLE001 - one rule's fault must not blind the others
            logger.warning("secops rule %s failed: %s", rule.id, type(exc).__name__)
            failed.append(rule.id)
            # A failed run read nothing, so the rule owes this window once it recovers.
            if rule.threshold == 1:
                held[rule.id] = window.start.isoformat()
    return fires, failed, held, swallowed


async def _settle_the_database(failed: list[str]) -> None:
    async with db.SessionLocal() as session:
        await db_sensors.mark_delivered(session, failed)
        await session.commit()


async def _settle_the_key_service(failed: list[str]) -> None:
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set(failed))
        await session.commit()


async def _close_out(now: datetime) -> None:
    async with db.SessionLocal() as session:
        await mutes.expire_due(session, now)
        await alerts.promote_unmuted(session, now)
        await alerts.auto_resolve(session, now)
        await session.commit()


async def _beat(heartbeat: Heartbeat | None) -> bool | None:
    # An install with no URL has nothing to fail, and `ping_heartbeat` answers False for it.
    if heartbeat is None or not get_settings().secops_heartbeat_url.get_secret_value():
        return None
    try:
        return await heartbeat()
    except Exception as exc:  # noqa: BLE001 - a ping is a report, and never costs the tick's state
        _log_failure("heartbeat", exc)
        return False


def _reading_state(readings: dict[str, SensorReading]) -> dict[str, dict[str, str | None]]:
    return {
        sensor_id: {
            "state": reading.state,
            "since": reading.since.isoformat() if reading.since is not None else None,
        }
        for sensor_id, reading in readings.items()
    }


async def _retention_windows() -> dict[str, object] | None:
    async with db.SessionLocal() as session:
        try:
            return retention_windows(await audit_retention.get_audit_retention(session))
        except audit_retention.AuditRetentionPolicyError as exc:
            # `insider.audit_tamper` compares against these, so a bad read must not blank them.
            _log_failure("retention read", exc)
            return None


async def _write_state(
    stored: dict[str, Any],
    *,
    now: datetime,
    readings: dict[str, SensorReading],
    failed: list[str],
    held: dict[str, str],
    audit_backlog: bool,
    beat: bool | None,
    windows: dict[str, object] | None,
) -> None:
    stamp = now.isoformat()
    window_end = _window_end(now).isoformat()
    value: dict[str, Any] = {
        **stored,
        "first_tick_at": stored.get("first_tick_at", stamp),
        "last_tick_at": stamp,
        # Rows rediscovery has not reached yet land behind this window, so it must not pass them.
        "last_window_end": stored.get("last_window_end", window_end)
        if audit_backlog
        else window_end,
        "sensors": _reading_state(readings),
        "rule_failures": {**stored.get("rule_failures", {}), **dict.fromkeys(failed, stamp)},
        "rule_window_holds": held,
    }
    if beat is not None:
        value["last_heartbeat_ok_at" if beat else "last_heartbeat_failed_at"] = stamp
    # These two rules compare against what is stored here, so a failed run keeps it.
    if windows is not None and _AUDIT_TAMPER not in failed:
        value["retention_windows"] = windows
    base = value.pop("sensor_blind_base", stored.get("sensors"))
    if _SENSOR_BLIND in failed and base is not None:
        value["sensor_blind_base"] = base
    async with db.SessionLocal() as session:
        await state.write_tick(session, value)
        await session.commit()


def _stored_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def _tick(now: datetime, redis: Any, heartbeat: Heartbeat | None) -> TickResult:
    # Before rediscovery: a lowering committed after this read is this tick's to find or the
    # next's, and storing a later read would hide it from both.
    windows = await _retention_windows()
    await _flush(redis)
    audit_backlog = await _read_the_audit_log(now)
    deltas = await _read_the_database(now)
    kms = await _read_the_key_service(now)
    # Before this tick's own stamp, so the first tick after an outage reads the outage.
    readings = await _read_the_sensors(now, redis)
    async with db.SessionLocal() as session:
        stored = await state.read_tick(session)

    context = TickContext(
        db=deltas,
        sensors=readings,
        previous_sensors=sensors.load_readings(
            stored.get("sensor_blind_base", stored.get("sensors"))
        ),
        now=now,
        kms=kms,
    )
    holds = {
        rule_id: datetime.fromisoformat(start)
        for rule_id, start in stored.get("rule_window_holds", {}).items()
    }
    fires, failed, held, swallowed = await _run_rules(
        context, _stored_time(stored.get("last_window_end")), holds
    )
    # A delta rule's evidence is this tick's start, so a closure made while it ran swallows a
    # delta no person judged. The next tick's evidence is newer.
    owed = [*failed, *swallowed]
    if deltas is not None:
        await _settle_the_database(owed)
    # Not nested in the check above: SQLite and an unsupported database have no deltas.
    if kms is not None:
        await _settle_the_key_service(owed)
    await _close_out(now)
    beat = await _beat(heartbeat)
    await _write_state(
        stored,
        now=now,
        readings=readings,
        failed=failed,
        held=held,
        audit_backlog=audit_backlog,
        beat=beat,
        windows=windows,
    )
    return TickResult(ran=True, fires=fires, failed_rules=tuple(failed))


async def _release(redis: Any) -> None:
    # Left held, the lock outlives the next minute's cron and every other tick would be skipped.
    try:
        await redis.delete(TICK_LOCK_KEY)
    except Exception as exc:  # noqa: BLE001 - the lock's TTL frees it anyway
        _log_failure("tick lock release", exc)


async def run_tick(
    *,
    now: datetime | None = None,
    redis: Any = None,
    heartbeat: Heartbeat | None = None,
) -> TickResult:
    now = now or datetime.now(UTC)
    if redis is None:
        return await _tick(now, redis, heartbeat)
    if not await redis.set(TICK_LOCK_KEY, "1", nx=True, ex=TICK_LOCK_TTL_S):
        return TickResult(ran=False, fires=0, failed_rules=())
    try:
        return await _tick(now, redis, heartbeat)
    finally:
        await _release(redis)
