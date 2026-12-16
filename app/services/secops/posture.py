"""Whether this deployment is set up so that detection works and an alert can reach someone.

A posture check answers from configuration and stored state, in fixed text. A URL is a bearer
capability and an address names an operator, so no value read here reaches a detail.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import _is_usable_https_url, get_settings
from app.extensions import decoys
from app.models.admin_security import AdminWebauthnCredential
from app.models.admin_user import AdminUser
from app.schemas.secops import (
    PostureStatus,
    SecopsPostureCheckOut,
    SecopsPostureOut,
    SensorState,
)
from app.services.net_guard import validate_public_url
from app.services.secops import db_sensors, deadman, notify, sensors, state
from app.services.secops.constants import EVENTS_SIZE_BUDGET_BYTES, TICK_STALE_S
from app.services.secops.db_sensors import DbReadings
from app.services.secops.signals import SignalKind

type _Verdict = tuple[PostureStatus, str]

_RESOLVE_TIMEOUT_S = 5.0
_HOST_VERDICT_TTL_S = 60.0
_EVENTS_SIZE_SQL = "SELECT pg_total_relation_size('secops_events')"

# URL to (monotonic expiry, verdict). A timeout abandons the resolver's thread without stopping
# it, so every poll of a stalled resolver would strand one more thread of the default executor.
_host_verdicts: dict[str, tuple[float, PostureStatus]] = {}


async def _host_status(url: str) -> PostureStatus | None:
    """What the send-time SSRF guard would say. None when the URL itself already rules it out."""
    if not _is_usable_https_url(url):
        return None
    held = _host_verdicts.get(url)
    if held is not None and time.monotonic() < held[0]:
        return held[1]
    # Claimed before the wait, so polls arriving during it read this and start no thread.
    _host_verdicts[url] = (time.monotonic() + _HOST_VERDICT_TTL_S, "unknown")
    verdict: PostureStatus
    try:
        async with asyncio.timeout(_RESOLVE_TIMEOUT_S):
            await asyncio.to_thread(validate_public_url, url)
    except ValueError:
        verdict = "fail"
    except TimeoutError:
        verdict = "unknown"
    else:
        verdict = "ok"
    _host_verdicts[url] = (time.monotonic() + _HOST_VERDICT_TTL_S, verdict)
    return verdict


def _client_identity(*, mode: str, reported_blind: bool) -> _Verdict:
    if mode == "unverified_proxy" or reported_blind:
        return (
            "fail",
            "Client addresses are not verified, so network fields stay empty, network rules "
            "cannot fire and a network block refuses nobody. Set DM_CLIENT_IP_MODE.",
        )
    if mode == "app_platform":
        return (
            "warn",
            "Client addresses rely on the platform overwriting its headers, which needs the "
            "deployment's own attestation that it does so on every route.",
        )
    return "ok", "Client addresses are verified."


def _session_mode(mode: str) -> _Verdict:
    if mode == "prepare":
        return "warn", "Refresh tokens do not rotate in prepare mode, so replay cannot be seen."
    return "ok", "Refresh tokens rotate, so replay is detected."


def _mail_delivery(notified: Mapping[str, Any], now: datetime) -> _Verdict:
    reading = sensors._mail_state(notified, now)
    if reading == "off":
        return "fail", "Mail goes to the console, so no alert reaches anyone. Configure SMTP."
    if reading == "degraded":
        return "fail", "The last digest was denied or did not reach every recipient."
    return "ok", "A mail relay is configured and the last digest did not fail."


def _recipients(addresses: list[str]) -> _Verdict:
    if not addresses:
        return (
            "fail",
            "No active admin and no DM_SECOPS_ALERT_EMAILS address, so mail reaches no one.",
        )
    return "ok", "At least one alert recipient is configured."


def _off_host(
    reading: SensorState, host: PostureStatus | None, *, unset: str, unusable: str
) -> _Verdict:
    if reading == "off":
        return "warn", unset
    if reading == "blind":
        return "fail", unusable
    if host == "fail":
        return "fail", "Set, but its host does not resolve to a public address, so nothing is sent."
    if host == "unknown":
        return "unknown", "Set, but its host did not resolve in time."
    if reading == "stale":
        return "unknown", "No recent tick, so its last result says nothing."
    if reading == "degraded":
        return "fail", "Set, but the last delivery failed."
    return "ok", "Set, and the last delivery did not fail."


def _redis(*, configured: bool, answers: bool) -> _Verdict:
    if not configured:
        return "fail", "No Redis client, so the tick has no lock and alert mail cannot be admitted."
    if not answers:
        return "fail", "Redis did not answer, so alert mail cannot be admitted until it returns."
    return "ok", "Redis answers."


def _tick(*, enabled: bool, stale: bool, tick_at: datetime | None) -> _Verdict:
    if not enabled:
        return "unknown", "Security monitoring is switched off."
    if stale:
        return "fail", "The tick is not running, so nothing is being detected. Check the worker."
    if tick_at is None:
        return "unknown", "No tick has run yet."
    return "ok", "The tick is running."


def _feeds(reading: SensorState) -> _Verdict:
    if reading == "off":
        return "ok", "No threat feeds are configured, so no event gets a threat tag."
    if reading == "stale":
        return "warn", "A configured feed has not been fetched recently, or ever."
    return "ok", "Every configured feed is current."


def _decoy(readings: DbReadings) -> _Verdict:
    if decoys() is None:
        return "ok", "No decoy table is registered on this server."
    if readings.decoy_live is None:
        if not readings.unsupported and readings.audit_live is not None:
            return "fail", "The decoy table is missing."
        return "unknown", "The decoy cannot be read here. It needs Postgres table statistics."
    if readings.decoy_live == 0:
        return "warn", "The decoy table reads empty. The next tick seeds it."
    return "ok", "The decoy table is in place."


def _db_role_visibility(readings: DbReadings) -> _Verdict:
    if readings.stats_visible is None:
        return "unknown", "Role privileges cannot be read here. It needs Postgres."
    if not readings.stats_visible:
        return "warn", "No stats privilege, so a COPY by another database role cannot be seen."
    return "ok", "This role can see other roles' database activity."


def _key_custody(backend: str) -> _Verdict:
    if backend == "local":
        return (
            "warn",
            "The master key sits in this process, so an api compromise reads it. Use the key "
            "service.",
        )
    return "ok", "The master key sits outside the app processes."


def _key_tripwires(
    backend: str, stored: Mapping[str, Any], now: datetime, *, webhook_host: PostureStatus | None
) -> _Verdict:
    if backend != "service":
        return "unknown", "The tripwires run in the key service, which this install does not use."
    block = stored.get("posture")
    taken_at = sensors.parse_time(stored.get("taken_at"))
    if not isinstance(block, Mapping) or not sensors.is_fresh(taken_at, now, TICK_STALE_S):
        return "unknown", "No recent reading from the key service."
    if block.get("split_tokens") is not True:
        return (
            "fail",
            "The api and the worker share one key-service token, so the key service cannot tell "
            "them apart and sweep alarms are off. Set DM_KMS_WORKER_TOKEN.",
        )
    if block.get("canaries_configured") is not True:
        return "fail", "No canary unit is configured, so a key sweep has nothing to trip over."
    if block.get("spread_alert_on") is not True:
        return "fail", "The spread alert is off, so a key sweep raises no alarm."
    if not sensors.webhook_usable() or webhook_host == "fail":
        return "fail", "No usable webhook, so the off-host alarm stays a log line."
    return "ok", "Tokens are split, canaries and the spread alert are on, and a webhook is set."


def _operator_passkeys(missing: int) -> _Verdict:
    if missing:
        return "warn", "An active operator has no passkey."
    return "ok", "Every active operator has a passkey."


def _table_size(size: int | None) -> _Verdict:
    if size is None:
        return "unknown", "The table size cannot be read here. It needs Postgres."
    if size > EVENTS_SIZE_BUDGET_BYTES:
        return "warn", "The event table is over its size budget. Check that the prune job runs."
    return "ok", "The event table is within its size budget."


async def _operators_without_passkey(session: AsyncSession) -> int:
    missing = await session.scalar(
        select(func.count(AdminUser.id))
        .outerjoin(AdminWebauthnCredential, AdminWebauthnCredential.admin_user_id == AdminUser.id)
        .where(AdminUser.is_active.is_(True), AdminWebauthnCredential.id.is_(None))
    )
    return missing or 0


async def _events_size_bytes(session: AsyncSession) -> int | None:
    if not sensors._on_postgres(session):
        return None
    rows = await db_sensors._attempt(session, _EVENTS_SIZE_SQL)
    return rows[0][0] if rows else None


def _check(check_id: str, label: str, verdict: _Verdict) -> SecopsPostureCheckOut:
    status, detail = verdict
    return SecopsPostureCheckOut.model_validate(
        {"id": check_id, "label": label, "status": status, "detail": detail}
    )


async def posture(session: AsyncSession, *, redis: Any, now: datetime) -> SecopsPostureOut:
    settings = get_settings()

    # The auth reads left a transaction open, and a stalled probe must not hold its connection.
    await session.commit()
    webhook_host, heartbeat_host, redis_answers = await asyncio.gather(
        _host_status(settings.secops_webhook_url.get_secret_value()),
        _host_status(settings.secops_heartbeat_url.get_secret_value()),
        sensors._redis_answers(redis),
    )

    tick = await state.read_tick(session)
    notified = await state.read_notify(session)
    status = await deadman.tick_status(session, now, process_started=deadman.PROCESS_STARTED)
    # Read directly: the flushers outlive the tick, and a dead tick reads every sensor stale.
    signals = await sensors._recent_signals(session, now)
    catalogs = await db_sensors.read_catalogs(session, now)
    tick_fresh = sensors.is_fresh(status.tick_at, now, TICK_STALE_S)
    key_service = await state.read_kms(session)

    return SecopsPostureOut(
        checks=[
            _check(
                "client_identity",
                "Client identity",
                _client_identity(
                    mode=settings.effective_client_ip_mode,
                    reported_blind=SignalKind.SENSOR_IDENTITY_BLIND.value in signals,
                ),
            ),
            _check("session_mode", "Session mode", _session_mode(settings.session_mode)),
            _check("mail_delivery", "Mail delivery", _mail_delivery(notified, now)),
            _check("recipients", "Alert recipients", _recipients(await notify.recipients(session))),
            _check(
                "webhook",
                "Alert webhook",
                _off_host(
                    sensors._webhook_state(notified, now),
                    webhook_host,
                    unset="Not set. Mail alone stops if an attacker holds this host.",
                    unusable="Set but unusable: it needs an https URL and a 32-byte secret.",
                ),
            ),
            _check(
                "heartbeat",
                "Off-host heartbeat",
                _off_host(
                    sensors._heartbeat_state(tick, now, tick_fresh=tick_fresh),
                    heartbeat_host,
                    unset="Not set. Nothing off-host notices if the worker dies.",
                    unusable="Set but unusable: it needs an https URL.",
                ),
            ),
            _check(
                "redis",
                "Redis",
                _redis(configured=redis is not None, answers=redis_answers),
            ),
            _check(
                "tick_fresh",
                "Detection tick",
                _tick(enabled=settings.secops_enabled, stale=status.stale, tick_at=status.tick_at),
            ),
            _check("feeds", "Threat feeds", _feeds(await sensors._feeds_state(session, now))),
            _check("decoy", "Decoy table", _decoy(catalogs)),
            _check("db_role_visibility", "Database role visibility", _db_role_visibility(catalogs)),
            _check(
                "operator_passkeys",
                "Operator passkeys",
                _operator_passkeys(await _operators_without_passkey(session)),
            ),
            _check(
                "table_size", "Event table size", _table_size(await _events_size_bytes(session))
            ),
            _check("key_custody", "Key custody", _key_custody(settings.kms_backend)),
            _check(
                "key_tripwires",
                "Key service tripwires",
                _key_tripwires(settings.kms_backend, key_service, now, webhook_host=webhook_host),
            ),
        ],
        generated_at=now,
    )
