"""What the key service reports, turned into what is owed to the tick's rules.

The key service counts alarms in its own process, out of an api compromise's reach. A rule decides
from the report, never from a `secops_events` row: database write is the attacker this exists for,
so those rows serve the console alone. A key-service process starts from a known zero, unlike
`pg_stat`, so a missing or malformed row re-alerts and never rebaselines.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

import httpx
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.secops import SecopsEvent
from app.security.kms import ServiceKMS, get_kms
from app.services.secops import pseudonym, sensors, state
from app.services.secops.signals import SIGNALS, SignalKind

logger = logging.getLogger(__name__)

ReportState = Literal["ok", "absent", "failed", "unsupported"]

CANARY_RULE = "exfil.key_canary"
SWEEP_RULE = "exfil.key_sweep"
_CALLERS = cast(frozenset[str], SIGNALS[SignalKind.KMS_CANARY_UNWRAP].attrs["caller"])
_NAMESPACES = cast(frozenset[str], SIGNALS[SignalKind.KMS_KEY_SWEEP].attrs["namespace"])
_BOOT_ID = re.compile(r"[0-9a-f]{32}")
_CONFIG_KEYS = frozenset(
    {"split_tokens", "canaries_configured", "spread_alert_on", "spread_limit_on"}
)
_FULL_KEYS = frozenset({"boot_id", "canary", "spread", "spread_limit", "config"})
_SHARED_KEYS = frozenset({"boot_id", "canary", "config"})
_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('secops:kms-baseline', 0))")


@dataclass(frozen=True)
class Report:
    state: ReportState
    boot_id: str | None = None
    canary: dict[str, int] = field(default_factory=dict)
    # None on a shared token, which has no spread to report.
    spread: dict[str, int] | None = None
    spread_limit: dict[str, int] | None = None
    config: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class KmsDeltas:
    canary: dict[str, int]
    sweep: dict[str, int]
    limit_hit: frozenset[str]


def _nothing() -> KmsDeltas:
    return KmsDeltas(canary={}, sweep={}, limit_hit=frozenset())


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_namespace(value: object) -> bool:
    return isinstance(value, str) and value in _NAMESPACES


def _counts(value: object, keys: frozenset[str]) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    if not all(key in keys and _is_count(count) for key, count in value.items()):
        return None
    return dict(value)


def _config(value: object, *, split: bool) -> dict[str, bool] | None:
    if not isinstance(value, Mapping) or value.get("split_tokens") is not split:
        return None
    wanted = _CONFIG_KEYS if split else frozenset({"split_tokens"})
    if value.keys() != wanted or not all(isinstance(flag, bool) for flag in value.values()):
        return None
    return dict(value)


def parse_report(raw: object) -> Report:
    """Closed keys only: what is stored from here reaches a database reader."""
    report = _parse(raw)
    if report.state == "failed":
        logger.warning("secops kms report malformed")
    return report


def _parse(raw: object) -> Report:
    failed = Report("failed")
    if not isinstance(raw, Mapping) or raw.keys() not in (_FULL_KEYS, _SHARED_KEYS):
        return failed
    boot_id = raw["boot_id"]
    if not isinstance(boot_id, str) or _BOOT_ID.fullmatch(boot_id) is None:
        return failed
    canary = _counts(raw["canary"], _CALLERS)
    split = raw.keys() == _FULL_KEYS
    config = _config(raw["config"], split=split)
    spread = _counts(raw.get("spread"), _NAMESPACES)
    limit = _counts(raw.get("spread_limit"), _NAMESPACES)
    if canary is None or config is None or (split and (spread is None or limit is None)):
        return failed
    return Report("ok", boot_id, canary, spread, limit, config)


async def read_report() -> Report:
    """Never raises, opens no session, and logs only an error's class."""
    if get_settings().kms_backend != "service":
        return Report("unsupported")
    try:
        kms = cast(ServiceKMS, get_kms())
        raw = await asyncio.wait_for(kms.tripwires_async(), sensors.PROBE_TIMEOUT_S)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            logger.warning("secops kms report absent")
            return Report("absent")
        logger.warning("secops kms report refused: %s", exc.response.status_code)
        return Report("failed")
    except Exception as exc:  # noqa: BLE001 - an unread report is this reader's answer
        logger.warning("secops kms report failed: %s", type(exc).__name__)
        return Report("failed")
    return parse_report(raw)


@dataclass(frozen=True)
class _Baseline:
    boot_id: str | None
    canary: dict[str, int]
    spread: dict[str, int]
    spread_limit: dict[str, int]


def _load_baseline(stored: Mapping[str, Any]) -> _Baseline:
    boot_id = stored.get("boot_id")
    canary = _counts(stored.get("canary"), _CALLERS)
    spread = _counts(stored.get("spread"), _NAMESPACES)
    limit = _counts(stored.get("spread_limit"), _NAMESPACES)
    if not isinstance(boot_id, str) or canary is None or spread is None or limit is None:
        return _Baseline(None, {}, {}, {})
    return _Baseline(boot_id, canary, spread, limit)


def _load_pending(stored: Mapping[str, Any]) -> KmsDeltas:
    raw = stored.get("pending")
    if not isinstance(raw, Mapping):
        return _nothing()

    def kept(value: object, keys: frozenset[str]) -> dict[str, int]:
        if not isinstance(value, Mapping):
            return {}
        return {key: count for key, count in value.items() if key in keys and _is_count(count)}

    hits = raw.get("limit_hit")
    return KmsDeltas(
        canary=kept(raw.get("canary"), _CALLERS),
        sweep=kept(raw.get("sweep"), _NAMESPACES),
        limit_hit=frozenset(
            hit for hit in (hits if isinstance(hits, list) else ()) if _is_namespace(hit)
        ),
    )


def _dump_pending(pending: KmsDeltas) -> dict[str, Any]:
    return {
        "canary": pending.canary,
        "sweep": pending.sweep,
        "limit_hit": sorted(pending.limit_hit),
    }


def _delta(stored: Mapping[str, int], reported: Mapping[str, int]) -> dict[str, int]:
    gained: dict[str, int] = {}
    for key, count in reported.items():
        before = stored.get(key, 0)
        # A counter never falls while its process lives, so the row was edited.
        owed = count if count < before else count - before
        if owed:
            gained[key] = owed
    return gained


def _added(first: Mapping[str, int], second: Mapping[str, int]) -> dict[str, int]:
    return {key: first.get(key, 0) + second.get(key, 0) for key in first.keys() | second.keys()}


def _event_row(
    kind: SignalKind,
    attrs: dict[str, Any],
    count: int,
    cumulative: str,
    now: datetime,
    boot_id: str,
) -> dict[str, Any]:
    spec = SIGNALS[kind]
    stamp = int(now.timestamp())
    message = "\0".join((boot_id, kind.value, json.dumps(attrs, sort_keys=True), cumulative))
    return {
        "bucket": datetime.fromtimestamp(stamp - stamp % spec.bucket_seconds, UTC),
        "dedupe_key": pseudonym.mac(b"event-key\0kms\0" + message.encode()),
        "kind": kind.value,
        "category": spec.category,
        "attrs": attrs,
        "count": count,
        "first_seen_at": now.replace(microsecond=0),
        "last_seen_at": now,
        "key_id": pseudonym.key_id(),
    }


def _event_rows(
    report: Report,
    canary: Mapping[str, int],
    sweep: Mapping[str, int],
    limit_hit: frozenset[str],
    now: datetime,
) -> list[dict[str, Any]]:
    boot_id = cast(str, report.boot_id)
    spread = report.spread or {}
    limits = report.spread_limit or {}
    rows = [
        _event_row(
            SignalKind.KMS_CANARY_UNWRAP,
            {"caller": caller},
            count,
            str(report.canary[caller]),
            now,
            boot_id,
        )
        for caller, count in sorted(canary.items())
    ]
    rows += [
        _event_row(
            SignalKind.KMS_KEY_SWEEP,
            {"namespace": namespace, "limit_hit": int(namespace in limit_hit)},
            max(sweep.get(namespace, 0), 1),
            f"{spread.get(namespace, 0)}:{limits.get(namespace, 0)}",
            now,
            boot_id,
        )
        for namespace in sorted(sweep.keys() | limit_hit)
    ]
    return rows


async def _insert_events(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    sqlite = session.get_bind().dialect.name == "sqlite"
    insert = (sqlite_insert if sqlite else pg_insert)(SecopsEvent)
    await session.execute(insert.values(rows).on_conflict_do_nothing())


async def _serialise(session: AsyncSession) -> None:
    # The row may not exist yet, so a row lock would not stop two replicas taking one delta twice.
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(_LOCK)


async def apply_report(session: AsyncSession, report: Report, now: datetime) -> KmsDeltas:
    """Moves the baseline to `report` and answers everything owed, this reading's and older."""
    await _serialise(session)
    stored = await state.read_kms(session)
    held = _load_baseline(stored)
    origin = held if held.boot_id == report.boot_id else _Baseline(None, {}, {}, {})

    canary = _delta(origin.canary, report.canary)
    sweep = _delta(origin.spread, report.spread or {})
    limit_hit = frozenset(_delta(origin.spread_limit, report.spread_limit or {}))
    pending = _load_pending(stored)
    owed = KmsDeltas(
        canary=_added(pending.canary, canary),
        sweep=_added(pending.sweep, sweep),
        limit_hit=pending.limit_hit | limit_hit,
    )
    await state.write_kms(
        session,
        {
            "boot_id": report.boot_id,
            "canary": report.canary,
            "spread": held.spread if report.spread is None else report.spread,
            "spread_limit": held.spread_limit
            if report.spread_limit is None
            else report.spread_limit,
            "pending": _dump_pending(owed),
            "read_state": report.state,
            "taken_at": now.isoformat(),
            "posture": report.config,
        },
    )
    await _insert_events(session, _event_rows(report, canary, sweep, limit_hit, now))
    return owed


async def note_unread(session: AsyncSession, report: Report) -> None:
    """Why this tick holds no reading, for the sensor. A repeat writes nothing."""
    if report.state == "unsupported":
        return
    await _serialise(session)
    stored = await state.read_kms(session)
    if stored.get("read_state") != report.state:
        await state.write_kms(session, {**stored, "read_state": report.state})


async def owed(session: AsyncSession) -> KmsDeltas:
    """What no rule has read yet, for a tick whose own read failed."""
    return _load_pending(await state.read_kms(session))


async def settle(session: AsyncSession, failed: set[str]) -> None:
    """Keeps a rule's delta only if that rule failed or its fire did not land. A crash before this
    fires again, onto the same alert."""
    await _serialise(session)
    stored = await state.read_kms(session)
    pending = _load_pending(stored)
    if pending == _nothing():
        return
    kept = KmsDeltas(
        canary=pending.canary if CANARY_RULE in failed else {},
        sweep=pending.sweep if SWEEP_RULE in failed else {},
        limit_hit=pending.limit_hit if SWEEP_RULE in failed else frozenset(),
    )
    await state.write_kms(session, {**stored, "pending": _dump_pending(kept)})
