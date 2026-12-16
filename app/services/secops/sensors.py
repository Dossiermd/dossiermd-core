"""The sensor registry, and each sensor's state as the server can actually prove it.

A sensor fed by the tick is `stale` until a tick has been seen, and a malformed or far-future
stored time counts as no time at all. The collector and client identity sensors read rows,
because the worker cannot see another process's memory: a fault reported there, and for the
collector and HTTP sensors the keepalive each flusher loop lands, so a role with no live flusher
never reads live. A keepalive names only the role, so one dead process behind a live sibling of
its role stays unseen, and those two sensors say so.
"""

from __future__ import annotations

import asyncio
import datetime
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, get_args

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import _is_usable_https_url, get_settings
from app.extensions import decoys
from app.models.secops import SecopsEvent
from app.schemas.secops import SensorState
from app.security.kms import get_kms
from app.services.email import email_delivery_configured
from app.services.secops import state
from app.services.secops.constants import CLOCK_SKEW_S, TICK_STALE_S
from app.services.secops.signals import SIGNALS, SignalKind

# The same five minutes `platform.sensor_blind` looks back over.
_SIGNAL_WINDOW_S = 300
# Three missed runs of the 6-hourly job: one failed fetch is not a dead sensor.
_FEED_STALE_S = 18 * 3600
PROBE_TIMEOUT_S = 5.0
_PROBE_AAD = b"secops:sensor-probe"
WEBHOOK_SECRET_MIN_BYTES = 32
_DB_SENSORS = ("db_activity", "db_copy", "db_roles", "db_stats", "audit_deletes", "decoy")
_TICK_FED = frozenset({"audit_tail", "unwrap_rollup", "session_reuse", "heartbeat", *_DB_SENSORS})
_STATES = frozenset(get_args(SensorState))


@dataclass(frozen=True)
class SensorSpec:
    id: str
    label: str
    cannot_see: str


@dataclass(frozen=True)
class SensorReading:
    state: SensorState
    since: datetime.datetime | None


SENSORS: tuple[SensorSpec, ...] = (
    SensorSpec(
        "collector",
        "Signal collector",
        "Signals lost if a process dies between flushes, and one dead process while a sibling "
        "of the same role still reports",
    ),
    SensorSpec(
        "client_identity",
        "Client network",
        "Anything behind an unverified proxy: network fields stay empty. It reads what the API "
        "records, such as sign-ins, token use and probes, not its settings: stale until the "
        "first of those, then its last reading while none arrive",
    ),
    SensorSpec(
        "http",
        "HTTP sensor",
        "Requests stopped at the edge before they reach the app, and one dead API process while "
        "a sibling still reports",
    ),
    SensorSpec(
        "audit_tail", "Audit rediscovery", "Audit rows older than three hours at first enablement"
    ),
    SensorSpec(
        "unwrap_rollup",
        "Decrypting requests",
        "One request can decrypt years of data, so this is a weak proxy for volume",
    ),
    SensorSpec(
        "session_reuse",
        "Refresh replay",
        "Nothing in prepare mode: tokens do not rotate, so reuse cannot be seen",
    ),
    SensorSpec(
        "db_activity",
        "Database clients",
        "Application names are chosen by the client, and another role's client with an empty "
        "name is hidden, so this is best effort",
    ),
    SensorSpec(
        "db_copy",
        "Database COPY",
        "Other roles' copies without stats privilege, and copies shorter than the 60-second sample",
    ),
    SensorSpec("db_roles", "Database roles", "Password changes on an existing role"),
    SensorSpec(
        "db_stats",
        "Decoy and audit counters",
        "SELECT-based exfiltration by the app role, unless it scans the decoy",
    ),
    SensorSpec(
        "audit_deletes",
        "Audit deletes",
        "In-place edits to audit rows, a truncate refilled before the next reading, "
        "and anything on SQLite",
    ),
    SensorSpec("decoy", "Decoy table", "A reader who knows which table it is and avoids it"),
    SensorSpec(
        "feeds", "Threat feeds", "Addresses that are not on a list. Tor is counted, never tagged"
    ),
    SensorSpec("kms", "Key service", "Whether a specific family's key is intact"),
    SensorSpec(
        "kms_tripwires",
        "Key service tripwires",
        "A sweep that picks units by their members or data, which skips every canary, when it "
        "stays below the threshold or runs under the worker's key access, including work a "
        "compromised API queues for it, and alarms in the seconds before a kms restart",
    ),
    SensorSpec("mail", "Alert mail", "Mail lost after the relay accepted it"),
    SensorSpec("webhook", "Alert webhook", "Delivery after the receiver answered"),
    SensorSpec(
        "heartbeat", "Off-host heartbeat", "Nothing on-host. Pair it with an external alarm"
    ),
)


def parse_time(value: object) -> datetime.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime.UTC)


def is_fresh(at: datetime.datetime | None, now: datetime.datetime, limit_s: int) -> bool:
    return at is not None and -CLOCK_SKEW_S <= (now - at).total_seconds() <= limit_s


def _tick_stale_since(
    last_tick: datetime.datetime | None, now: datetime.datetime
) -> datetime.datetime | None:
    # Nothing persists a change once the tick has died, so `now` would move on every read.
    if last_tick is None or last_tick > now:
        return None
    return last_tick + datetime.timedelta(seconds=TICK_STALE_S)


def load_readings(raw: object) -> dict[str, SensorReading]:
    """The `sensors` map of the `secops_tick` row, as readings."""
    if not isinstance(raw, Mapping):
        return {}
    readings: dict[str, SensorReading] = {}
    for sensor_id, entry in raw.items():
        stored = entry.get("state") if isinstance(entry, Mapping) else None
        if isinstance(stored, str) and stored in _STATES:
            readings[sensor_id] = SensorReading(entry["state"], parse_time(entry.get("since")))
    return readings


def _on_postgres(session: AsyncSession) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _is_newer(candidate: object, reference: object, now: datetime.datetime) -> bool:
    latest = now + datetime.timedelta(seconds=CLOCK_SKEW_S)
    newer = parse_time(candidate)
    older = parse_time(reference)
    if older is not None and older > latest:
        older = None
    return newer is not None and newer <= latest and (older is None or newer > older)


async def _kms_answers() -> bool:
    probe = secrets.token_bytes(32)

    async def round_trip() -> bytes:
        kms = get_kms()
        wrapped = await kms.wrap_async(probe, aad=_PROBE_AAD)
        return await kms.unwrap_async(wrapped, aad=_PROBE_AAD)

    try:
        return await asyncio.wait_for(round_trip(), PROBE_TIMEOUT_S) == probe
    except Exception:  # noqa: BLE001 - an outage is this sensor's state, never a raised error
        return False


async def _redis_answers(redis: Any) -> bool:
    if redis is None:
        return True
    try:
        await asyncio.wait_for(redis.ping(), PROBE_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - an outage is this sensor's state, never a raised error
        return False
    return True


async def _recent_signals(session: AsyncSession, now: datetime.datetime) -> set[str]:
    rows = await session.execute(
        select(SecopsEvent.kind)
        .where(
            SecopsEvent.kind.in_(
                (
                    SignalKind.SENSOR_COLLECTOR_DEGRADED.value,
                    SignalKind.SENSOR_IDENTITY_BLIND.value,
                )
            ),
            SecopsEvent.bucket >= now - datetime.timedelta(seconds=_SIGNAL_WINDOW_S),
        )
        .distinct()
    )
    return set(rows.scalars())


# The widest bucket a row that stores a network can have, for the index bound below.
_NETWORK_BUCKET_S = max(spec.bucket_seconds for spec in SIGNALS.values() if spec.stores_network)


async def _verified_network_seen(session: AsyncSession, now: datetime.datetime) -> bool:
    """Whether the API recorded a request with a verified address: only those get a hash."""
    row = await session.execute(
        select(SecopsEvent.bucket)
        .where(
            SecopsEvent.network_hash.is_not(None),
            SecopsEvent.bucket
            >= now - datetime.timedelta(seconds=_NETWORK_BUCKET_S + _SIGNAL_WINDOW_S),
            SecopsEvent.last_seen_at >= now - datetime.timedelta(seconds=_SIGNAL_WINDOW_S),
            SecopsEvent.last_seen_at <= now + datetime.timedelta(seconds=CLOCK_SKEW_S),
        )
        .limit(1)
    )
    return row.first() is not None


def _identity_state(*, blind: bool, verified: bool, held: SensorReading | None) -> SensorState:
    if blind:
        return "blind"
    if verified:
        return "live"
    # Five quiet minutes prove nothing either way, and an API unverified by design reports
    # blind only when a request arrives: a live reading between two would fire on each.
    if held is not None and held.state in ("live", "blind"):
        return held.state
    return "stale"


async def _alive_flushers(session: AsyncSession, now: datetime.datetime) -> set[str]:
    kind = SignalKind.SENSOR_FLUSHER_ALIVE
    # The row's bucket can be a whole bucket older than its last_seen_at: this bound only uses
    # the index. The upper bound stops a process with a wrong clock reading live after it dies.
    oldest_bucket = now - datetime.timedelta(
        seconds=SIGNALS[kind].bucket_seconds + _SIGNAL_WINDOW_S
    )
    rows = await session.execute(
        select(SecopsEvent.attrs).where(
            SecopsEvent.kind == kind.value,
            SecopsEvent.bucket >= oldest_bucket,
            SecopsEvent.last_seen_at >= now - datetime.timedelta(seconds=_SIGNAL_WINDOW_S),
            SecopsEvent.last_seen_at <= now + datetime.timedelta(seconds=CLOCK_SKEW_S),
        )
    )
    return {attrs.get("role") for attrs in rows.scalars()}


async def _feeds_state(session: AsyncSession, now: datetime.datetime) -> SensorState:
    configured = get_settings().secops_feeds
    if not configured:
        return "off"
    for name in configured:
        fetched_at = parse_time((await state.read_feed(session, name)).get("fetched_at"))
        if not is_fresh(fetched_at, now, _FEED_STALE_S):
            return "stale"
    return "live"


def _database_states(
    baseline: Mapping[str, Any], now: datetime.datetime, *, tick_fresh: bool
) -> dict[str, SensorState]:
    if baseline.get("unsupported"):
        return dict.fromkeys(_DB_SENSORS, "unsupported")
    if not tick_fresh or not is_fresh(parse_time(baseline.get("taken_at")), now, TICK_STALE_S):
        return dict.fromkeys(_DB_SENSORS, "stale")
    views = baseline.get("views")
    visible = views if isinstance(views, Mapping) else {}
    role = baseline.get("role_hash") is not None
    # Only an extension registers a decoy table; without one the decoy sensor is off.
    registered = decoys() is not None
    decoy = baseline.get("decoy_scans") is not None
    audit = baseline.get("audit_deletes") is not None
    return {
        "db_activity": "live" if visible.get("activity") is True else "unsupported",
        "db_copy": "live" if visible.get("copy") is True else "unsupported",
        "db_roles": "live" if role else "unsupported",
        "db_stats": "live" if (decoy or not registered) and audit else "unsupported",
        "audit_deletes": "live" if audit else "unsupported",
        "decoy": ("live" if decoy else "unsupported") if registered else "off",
    }


def _mail_state(notify: Mapping[str, Any], now: datetime.datetime) -> SensorState:
    if not email_delivery_configured():
        return "off"
    delivered = notify.get("last_digest_at")
    if _is_newer(notify.get("last_denied_at"), delivered, now) or _is_newer(
        notify.get("last_digest_failed_at"), delivered, now
    ):
        return "degraded"
    return "live"


def webhook_usable() -> bool:
    """`validate_for_production` skips a self-hosted install, and the sender refuses these."""
    settings = get_settings()
    secret = settings.secops_webhook_secret.get_secret_value().strip().encode()
    return (
        _is_usable_https_url(settings.secops_webhook_url.get_secret_value())
        and len(secret) >= WEBHOOK_SECRET_MIN_BYTES
    )


def _webhook_state(notify: Mapping[str, Any], now: datetime.datetime) -> SensorState:
    if not get_settings().secops_webhook_url.get_secret_value():
        return "off"
    if not webhook_usable():
        return "blind"
    if _is_newer(notify.get("last_webhook_failed_at"), notify.get("last_webhook_ok_at"), now):
        return "degraded"
    return "live"


def _heartbeat_state(
    tick: Mapping[str, Any], now: datetime.datetime, *, tick_fresh: bool
) -> SensorState:
    url = get_settings().secops_heartbeat_url.get_secret_value()
    if not url:
        return "off"
    if not _is_usable_https_url(url):
        return "blind"
    if not tick_fresh:
        return "stale"
    if _is_newer(tick.get("last_heartbeat_failed_at"), tick.get("last_heartbeat_ok_at"), now):
        return "degraded"
    return "live"


def _tripwires_state(
    backend: str, baseline: Mapping[str, Any], now: datetime.datetime
) -> SensorState:
    """Read from the row the tick's key service stage just wrote, so one tick asks once."""
    if backend != "service":
        return "unsupported"
    read = baseline.get("read_state")
    if read == "absent" and not baseline.get("boot_id"):
        return "unsupported"
    posture = baseline.get("posture")
    # The first three of the `key_tripwires` posture check's conditions (it also needs a usable
    # webhook): without any one of these, no sweep alarm can fire.
    armed = isinstance(posture, Mapping) and all(
        posture.get(name) is True
        for name in ("split_tokens", "canaries_configured", "spread_alert_on")
    )
    fresh = is_fresh(parse_time(baseline.get("taken_at")), now, TICK_STALE_S)
    return "live" if read == "ok" and armed and fresh else "degraded"


async def evaluate(
    session: AsyncSession, now: datetime.datetime, *, redis: Any
) -> dict[str, SensorReading]:
    """Every sensor's state. Stored-state read errors propagate; a dependency outage is a state."""
    settings = get_settings()
    if not settings.secops_enabled:
        return {spec.id: SensorReading("off", None) for spec in SENSORS}

    # Probes first: a slow dependency must not hold a pooled connection for its timeout.
    kms_ok = await _kms_answers()
    redis_ok = await _redis_answers(redis)

    tick = await state.read_tick(session)
    notify = await state.read_notify(session)
    signals = await _recent_signals(session, now)
    alive = await _alive_flushers(session, now)
    last_tick = parse_time(tick.get("last_tick_at"))
    tick_fresh = is_fresh(last_tick, now, TICK_STALE_S)
    tick_state: SensorState = "live" if tick_fresh else "stale"
    collector_degraded = SignalKind.SENSOR_COLLECTOR_DEGRADED.value in signals
    previous = load_readings(tick.get("sensors"))
    # Never this process's own mode: the worker has no request peers, so it runs unverified.
    identity = _identity_state(
        blind=SignalKind.SENSOR_IDENTITY_BLIND.value in signals,
        verified=await _verified_network_seen(session, now),
        held=previous.get("client_identity"),
    )

    pipe_broken = collector_degraded or "api" not in alive
    states: dict[str, SensorState] = {
        "collector": "degraded" if pipe_broken or "worker" not in alive or not redis_ok else "live",
        "client_identity": identity,
        "http": "degraded" if pipe_broken else "live",
        "audit_tail": tick_state,
        "unwrap_rollup": tick_state,
        "session_reuse": tick_state if settings.session_mode == "enforce" else "off",
        "feeds": await _feeds_state(session, now),
        "kms": "live" if kms_ok else "blind",
        "kms_tripwires": _tripwires_state(settings.kms_backend, await state.read_kms(session), now),
        "mail": _mail_state(notify, now),
        "webhook": _webhook_state(notify, now),
        "heartbeat": _heartbeat_state(tick, now, tick_fresh=tick_fresh),
    }
    if _on_postgres(session):
        baseline = await state.read_baseline(session)
        states.update(_database_states(baseline, now, tick_fresh=tick_fresh))
    else:
        states.update(dict.fromkeys(_DB_SENSORS, "unsupported"))

    tick_stale_since = None if tick_fresh else _tick_stale_since(last_tick, now)
    readings: dict[str, SensorReading] = {}
    for spec in SENSORS:
        held = previous.get(spec.id)
        since = held.since if held is not None and held.state == states[spec.id] else None
        if since is None and states[spec.id] == "stale" and spec.id in _TICK_FED:
            since = tick_stale_since
        readings[spec.id] = SensorReading(states[spec.id], since or now)
    return readings


async def stored_readings(
    session: AsyncSession, now: datetime.datetime
) -> dict[str, SensorReading]:
    """What the last tick saw, so a poll costs no KMS round trip. A dead tick saw nothing."""
    if not get_settings().secops_enabled:
        return {spec.id: SensorReading("off", None) for spec in SENSORS}

    tick = await state.read_tick(session)
    last_tick = parse_time(tick.get("last_tick_at"))
    if not is_fresh(last_tick, now, TICK_STALE_S):
        dead = SensorReading("stale", _tick_stale_since(last_tick, now))
        return {spec.id: dead for spec in SENSORS}

    stored = load_readings(tick.get("sensors"))
    return {spec.id: stored.get(spec.id, SensorReading("stale", None)) for spec in SENSORS}
