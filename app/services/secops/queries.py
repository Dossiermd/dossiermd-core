"""What the console reads: aggregates and non-personal fields, never a principal.

Sensors come from the tick's stored readings, so a poll costs no KMS round trip. Rows outlive the
catalogs, so a stored kind or category is rendered as it stands and never passed through
`category_of`. Open means open or acknowledged in live mode: an acknowledged critical is still
unresolved, and a shadow rule is held apart by design, so it is counted, not raised.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, case, func, or_, select, text, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SEVERITIES, SecopsAlert, SecopsEvent, SecopsMute
from app.schemas.secops import (
    SecopsActivityOut,
    SecopsAlertDetailOut,
    SecopsAlertListOut,
    SecopsBlockListOut,
    SecopsEventListOut,
    SecopsEventOut,
    SecopsFeedOut,
    SecopsHealthOut,
    SecopsMuteOut,
    SecopsOverviewOut,
    SecopsResponseEventOut,
    SecopsRuleListOut,
    SecopsRuleOut,
    SecopsSensorListOut,
    SecopsSensorOut,
    SecopsSeverityCounts,
    SecopsTrendPoint,
    ShadowFireOut,
)
from app.services.secops import blocks, deadman, posture, sensors, state, views
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.constants import AUTO_RESOLVE_QUIET_S
from app.services.secops.detectors import Window
from app.services.secops.detectors.common import in_window
from app.services.secops.feeds import FEEDS
from app.services.secops.mutes import as_utc
from app.services.secops.rules import (
    ATTACK_VERSION,
    BOARD_AUDIT_KINDS,
    RULE_BY_ID,
    RULES,
    attack_url,
)
from app.services.secops.sensors import SENSORS, SensorReading, parse_time
from app.services.secops.signals import SignalKind, audit_kind

_ATTENTION_LIMIT = 20
_RECENT_EVENTS = 20
_RULE_FIRES_DAYS = 30
_SHADOW_FIRES_HOURS = 24
HISTORY_LIMIT = 100
# Seven-day aggregates scan secops_events on the API's own pool, so a slow one gives up.
_WIDE_READ_TIMEOUT = text("SET LOCAL statement_timeout = 5000")
_QUERY_CANCELED = "57014"
# Inclusive: a fire's evidence often ends at its last event's own time.
_INCLUSIVE = timedelta(microseconds=1)
# The transition reasons alerts.py audits. A reopen's row is stamped by the database at the start
# of its transaction, a moment before the route's clock sets last_seen_at.
_CLOSED_REASONS = ("resolved", "auto_resolved")
_AUTO_CLOSED = "auto_resolved"
_REOPENED = "reopened"
_REOPEN_SLACK = timedelta(seconds=10)

# The banner's failing states. `off` and `unsupported` are by design, except that a move from live
# to unsupported fires `platform.sensor_blind`, which the banner shows through the alert counts.
_UNHEALTHY_SENSORS = ("blind", "degraded", "stale")
_UNRESOLVED = ("open", "acknowledged")
_OTHER_ROUTE = "other"
_ALIVE = SignalKind.SENSOR_FLUSHER_ALIVE.value

_K = SignalKind
_ACTIVITY_COUNTS: Mapping[str, str] = {
    "logins_ok": _K.LOGIN_SUCCESS.value,
    "logins_failed": _K.LOGIN_FAILED.value,
    "passkey_failed": _K.PASSKEY_FAILED.value,
    "twofa_failed": _K.TWOFA_FAILED.value,
    "resets_requested": _K.RESET_REQUESTED.value,
    "resets_completed": _K.RESET_COMPLETED.value,
    "network_changes": _K.SESSION_NETWORK_CHANGE.value,
    "foreign_family_refusals": _K.ACCESS_FOREIGN_FAMILY.value,
    "link_probes": _K.LINK_PROBE.value,
    "bulk_downloads": audit_kind(AuditAction.bulk_egress_download),
    "pat_invalid": _K.PAT_INVALID.value,
    "pat_denied": _K.PAT_DENIED.value,
    "pat_limited": _K.PAT_LIMITED.value,
    "token_invalid": _K.TOKEN_INVALID.value,
    "webhook_forged": _K.WEBHOOK_FORGED.value,
    "tor_exit_seen": _K.FEED_TOR_SEEN.value,
}
BOARD_KINDS: frozenset[str] = frozenset(
    {
        *_ACTIVITY_COUNTS.values(),
        _K.RATE_LIMIT_TRIPPED.value,
        _K.PROBE_UNMATCHED.value,
        *BOARD_AUDIT_KINDS,
    }
)

_NEEDS_ATTENTION = (SecopsAlert.state.in_(_UNRESOLVED), SecopsAlert.mode == "live")
_SEVERITY_RANK = case(
    {severity: rank for rank, severity in enumerate(reversed(SEVERITIES))},
    value=SecopsAlert.severity,
)
_ALERT_ORDER = (_SEVERITY_RANK, SecopsAlert.last_seen_at.desc(), SecopsAlert.id)

# A principal's events reach the console only through the audited, closure-bound entity panel.
_PRINCIPAL_ENTITIES = frozenset({"account", "subject", "token", "operator"})
_ENTITY_HASHES = {
    "network": SecopsEvent.network_hash,
    "coarse": SecopsEvent.coarse_hash,
    "family": SecopsEvent.target_hash,
}

_HISTORY_ACTIONS = (
    AuditAction.secops_block_create,
    AuditAction.secops_block_lift,
    AuditAction.secops_mute_create,
    AuditAction.secops_mute_end,
    AuditAction.secops_account_secured,
    AuditAction.secops_after_restore,
)
# Every other resource here is a user or a token. A block or mute id names only itself.
_HISTORY_RESOURCES = frozenset(
    {
        AuditAction.secops_block_create,
        AuditAction.secops_block_lift,
        AuditAction.secops_mute_create,
        AuditAction.secops_mute_end,
    }
)
# A patient revoking their own token writes the same action, and is no response.
_RESPONSE_REVOKE = and_(
    AuditLog.action == AuditAction.api_token_revoke,
    or_(
        AuditLog.actor_type == ActorType.admin,
        and_(
            AuditLog.actor_type == CLI_ACTOR.actor_type,
            AuditLog.actor_id == CLI_ACTOR.actor_id,
        ),
    ),
)


def _fires_since(since: datetime) -> ColumnElement[int]:
    """Never above the truth. `occurrences` is one running total with no per-fire record, so a row
    born before the window vouches only for the fire that touched it."""
    return func.sum(case((SecopsAlert.first_seen_at >= since, SecopsAlert.occurrences), else_=1))


def _next_offset(found: int, limit: int, offset: int) -> int | None:
    return offset + limit if found > limit else None


@asynccontextmanager
async def _wide_read(session: AsyncSession) -> AsyncIterator[None]:
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(_WIDE_READ_TIMEOUT)
    try:
        yield
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _QUERY_CANCELED:
            raise
        raise HTTPException(
            HTTPStatus.SERVICE_UNAVAILABLE,
            {
                "code": "secops_read_timeout",
                "message": "This read took too long. Try a shorter window.",
            },
            headers={"Retry-After": "5"},
        ) from None


def _sensor_items(readings: Mapping[str, SensorReading]) -> list[SecopsSensorOut]:
    return [
        SecopsSensorOut(
            id=spec.id,
            label=spec.label,
            state=readings[spec.id].state,
            since=readings[spec.id].since,
            cannot_see=spec.cannot_see,
        )
        for spec in SENSORS
    ]


async def _open_counts(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(
        select(SecopsAlert.severity, func.count())
        .where(*_NEEDS_ATTENTION)
        .group_by(SecopsAlert.severity)
    )
    return {severity: total for severity, total in rows}


async def health(session: AsyncSession, *, now: datetime) -> SecopsHealthOut:
    enabled = get_settings().secops_enabled
    readings = await sensors.stored_readings(session, now)
    status = (
        await deadman.tick_status(session, now, process_started=deadman.PROCESS_STARTED)
        if enabled
        else None
    )
    counts = await _open_counts(session)
    return SecopsHealthOut(
        enabled=enabled,
        tick_at=status.tick_at if status else None,
        tick_age_seconds=status.age_seconds if status else None,
        tick_stale=status.stale if status else False,
        blind_sensors=[
            spec.id for spec in SENSORS if readings[spec.id].state in _UNHEALTHY_SENSORS
        ],
        open_critical=counts.get("critical", 0),
        open_high=counts.get("high", 0),
        generated_at=now,
    )


async def _trends(session: AsyncSession, hours: int, now: datetime) -> list[SecopsTrendPoint]:
    latest = now.replace(minute=0, second=0, microsecond=0)
    first = latest - timedelta(hours=hours - 1)
    # The hour is cut here and not in SQL, so both dialects agree on it.
    async with _wide_read(session):
        rows = list(
            await session.execute(
                select(SecopsEvent.bucket, SecopsEvent.category, func.sum(SecopsEvent.count))
                .where(SecopsEvent.bucket >= first, SecopsEvent.kind != _ALIVE)
                .group_by(SecopsEvent.bucket, SecopsEvent.category)
            )
        )
    totals: Counter[tuple[datetime, str]] = Counter()
    for bucket, category, total in rows:
        totals[as_utc(bucket).replace(minute=0, second=0, microsecond=0), category] += int(total)
    # An hour with no signal is a zero: leaving it out would draw a line straight across it.
    hours_shown = [first + timedelta(hours=offset) for offset in range(hours)]
    return [
        SecopsTrendPoint(
            bucket=hour,
            account=totals[hour, "account"],
            data=totals[hour, "data"],
            operator=totals[hour, "operator"],
            platform=totals[hour, "platform"],
        )
        for hour in hours_shown
    ]


async def overview(
    session: AsyncSession, hours: int, *, redis: Any, now: datetime
) -> SecopsOverviewOut:
    report = await posture.posture(session, redis=redis, now=now)
    counts = await _open_counts(session)
    attention = await session.scalars(
        select(SecopsAlert).where(*_NEEDS_ATTENTION).order_by(*_ALERT_ORDER).limit(_ATTENTION_LIMIT)
    )
    since = now - timedelta(hours=_SHADOW_FIRES_HOURS)
    shadow_fires = await session.scalar(
        select(_fires_since(since)).where(
            SecopsAlert.mode == "shadow", SecopsAlert.last_seen_at >= since
        )
    )
    return SecopsOverviewOut(
        generated_at=now,
        hours=hours,
        open_by_severity=SecopsSeverityCounts(
            critical=counts.get("critical", 0),
            high=counts.get("high", 0),
            medium=counts.get("medium", 0),
            low=counts.get("low", 0),
        ),
        attention=[views.alert_out(row) for row in attention],
        trends=await _trends(session, hours, now),
        sensors=_sensor_items(await sensors.stored_readings(session, now)),
        posture_failures=sum(check.status == "fail" for check in report.checks),
        shadow_fires_24h=int(shadow_fires or 0),
    )


def _by_label(rows: Iterable[Any]) -> dict[str, int]:
    labelled: Counter[str] = Counter()
    for label, total in rows:
        labelled[label or _OTHER_ROUTE] += int(total)
    return dict(labelled)


async def activity(session: AsyncSession, hours: int, *, now: datetime) -> SecopsActivityOut:
    async with _wide_read(session):
        return await _activity(session, hours, now)


async def _activity(session: AsyncSession, hours: int, now: datetime) -> SecopsActivityOut:
    recent = SecopsEvent.bucket >= now - timedelta(hours=hours)
    total = func.sum(SecopsEvent.count)
    by_kind = await session.execute(
        select(SecopsEvent.kind, total)
        .where(recent, SecopsEvent.kind.in_(_ACTIVITY_COUNTS.values()))
        .group_by(SecopsEvent.kind)
    )
    totals = {kind: int(value) for kind, value in by_kind}
    new_devices = await session.scalar(
        select(total).where(
            recent,
            SecopsEvent.kind == _K.LOGIN_SUCCESS.value,
            SecopsEvent.attrs["new_device"].as_integer() == 1,
        )
    )
    routes = await session.execute(
        select(SecopsEvent.route_class, total)
        .where(recent, SecopsEvent.kind == _K.RATE_LIMIT_TRIPPED.value)
        .group_by(SecopsEvent.route_class)
    )
    # Grouped on the label: Postgres cannot match two separately bound JSON paths.
    probe_class = SecopsEvent.attrs["probe_class"].as_string().label("probe_class")
    probes = await session.execute(
        select(probe_class, total)
        .where(recent, SecopsEvent.kind == _K.PROBE_UNMATCHED.value)
        .group_by(probe_class)
    )
    return SecopsActivityOut(
        generated_at=now,
        hours=hours,
        new_device_logins=int(new_devices or 0),
        rate_limited_by_route=_by_label(routes),
        probes_by_class=_by_label(probes),
        **{field: totals.get(kind, 0) for field, kind in _ACTIVITY_COUNTS.items()},
    )


async def list_alerts(
    session: AsyncSession,
    *,
    state: str | None,
    severity: str | None,
    category: str | None,
    assignee: UUID | None,
    limit: int,
    offset: int,
    since: datetime | None = None,
) -> SecopsAlertListOut:
    """`since` keeps alerts last seen at or after it (the agent's weekly review)."""
    query = select(SecopsAlert).order_by(*_ALERT_ORDER).limit(limit + 1).offset(offset)
    if since is not None:
        query = query.where(SecopsAlert.last_seen_at >= since)
    if state is not None:
        query = query.where(SecopsAlert.state == state)
    if severity is not None:
        query = query.where(SecopsAlert.severity == severity)
    if category is not None:
        query = query.where(SecopsAlert.category == category)
    if assignee is not None:
        query = query.where(SecopsAlert.assignee_admin_id == assignee)
    rows = list(await session.scalars(query))
    return SecopsAlertListOut(
        items=[views.alert_out(row) for row in rows[:limit]],
        next_offset=_next_offset(len(rows), limit, offset),
    )


def _event_out(row: SecopsEvent) -> SecopsEventOut:
    return SecopsEventOut(
        bucket=as_utc(row.bucket),
        kind=row.kind,
        category=row.category,
        route_class=row.route_class,
        threat_tag=row.threat_tag,
        attrs=row.attrs,
        count=row.count,
        first_seen_at=as_utc(row.first_seen_at),
        last_seen_at=as_utc(row.last_seen_at),
    )


def _entity_filter(entity_type: str, entity_key: str) -> ColumnElement[bool] | None:
    """None for a key that names nobody (erased, cleared, malformed) or names a principal."""
    if entity_type == "instance":
        if entity_key in views.NAMESPACES:
            namespace: ColumnElement[bool] = (
                SecopsEvent.attrs["namespace"].as_string() == entity_key
            )
            return namespace
        return true()
    if entity_type in _PRINCIPAL_ENTITIES:
        return None
    try:
        return _ENTITY_HASHES[entity_type] == bytes.fromhex(entity_key)
    except ValueError:
        return None


async def _evidence_window(
    session: AsyncSession, row: SecopsAlert, width: timedelta
) -> Window | None:
    """An operator's reopen moves last_seen_at to restart the quiet clock. Until the alert fires
    again, its evidence ends at the closure before that reopen and never reaches back past the
    reopen before it, so nothing from while it was closed is listed. Closures and operator reopens
    alternate, so the newest four transitions hold all three times."""
    last_seen = as_utc(row.last_seen_at)
    found = await session.execute(
        select(AuditLog.created_at, AuditLog.reason)
        .where(
            AuditLog.action == AuditAction.secops_alert_transition,
            AuditLog.resource == str(row.id),
            AuditLog.created_at >= row.first_seen_at,
            or_(
                AuditLog.reason.in_(_CLOSED_REASONS),
                and_(AuditLog.reason == _REOPENED, AuditLog.actor_type == ActorType.admin),
            ),
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
        .limit(4)
    )
    history = [(as_utc(at), reason) for at, reason in found]
    reopen = next((i for i, (_, reason) in enumerate(history) if reason == _REOPENED), None)
    if reopen is None or last_seen > history[reopen][0] + _REOPEN_SLACK:
        return Window(last_seen - width, last_seen + _INCLUSIVE)
    before = history[reopen + 1 :]
    if not before:
        return None
    closed_at, reason = before[0]
    # An automatic close comes only after the quiet spell, so the evidence ended before it.
    end = (
        closed_at - timedelta(seconds=AUTO_RESOLVE_QUIET_S) if reason == _AUTO_CLOSED else closed_at
    )
    start = max(end - width, before[1][0]) if len(before) > 1 else end - width
    return Window(start, end + _INCLUSIVE)


async def _recent_events(session: AsyncSession, row: SecopsAlert) -> list[SecopsEventOut]:
    """The alert's own evidence only: nothing that happened after it was last seen."""
    rule = RULE_BY_ID.get(row.rule_id)
    entity = _entity_filter(row.entity_type, row.entity_key)
    if rule is None or not rule.kinds or entity is None:
        return []
    window = await _evidence_window(session, row, timedelta(seconds=rule.window_seconds))
    if window is None:
        return []
    rows = await session.scalars(
        select(SecopsEvent)
        .where(*in_window(window, rule.kinds), entity)
        .order_by(SecopsEvent.bucket.desc(), SecopsEvent.dedupe_key)
        .limit(_RECENT_EVENTS)
    )
    return [_event_out(event) for event in rows]


async def alert_detail(
    session: AsyncSession, alert_id: UUID, *, now: datetime
) -> SecopsAlertDetailOut:
    row = await session.get(SecopsAlert, alert_id)
    if row is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "alert_not_found")
    return views.alert_detail_out(row, await _recent_events(session, row))


async def list_events(
    session: AsyncSession,
    *,
    hours: int,
    kind: str | None,
    category: str | None,
    route_class: str | None,
    limit: int,
    offset: int,
    now: datetime,
) -> SecopsEventListOut:
    query = (
        select(SecopsEvent)
        .where(SecopsEvent.bucket >= now - timedelta(hours=hours), SecopsEvent.kind != _ALIVE)
        .order_by(SecopsEvent.bucket.desc(), SecopsEvent.dedupe_key)
        .limit(limit + 1)
        .offset(offset)
    )
    if kind is not None:
        query = query.where(SecopsEvent.kind == kind)
    if category is not None:
        query = query.where(SecopsEvent.category == category)
    if route_class is not None:
        query = query.where(SecopsEvent.route_class == route_class)
    rows = list(await session.scalars(query))
    return SecopsEventListOut(
        items=[_event_out(row) for row in rows[:limit]],
        next_offset=_next_offset(len(rows), limit, offset),
    )


async def _fires_by_rule(session: AsyncSession, since: datetime) -> dict[str, int]:
    rows = await session.execute(
        select(SecopsAlert.rule_id, _fires_since(since))
        .where(SecopsAlert.last_seen_at >= since)
        .group_by(SecopsAlert.rule_id)
    )
    return {rule_id: int(total) for rule_id, total in rows}


async def rule_fires(session: AsyncSession, *, hours: int, now: datetime) -> dict[str, int]:
    """Fires per rule over the last `hours`, any mode; each figure is a lower bound."""
    return await _fires_by_rule(session, now - timedelta(hours=hours))


async def shadow_fires(session: AsyncSession, *, hours: int, now: datetime) -> list[ShadowFireOut]:
    """What each shadow rule would have raised over the window, most first. The figures are
    lower bounds, like `shadow_fires_24h` on the overview."""
    since = now - timedelta(hours=hours)
    rows = await session.execute(
        select(
            SecopsAlert.rule_id,
            _fires_since(since),
            func.count(),
            func.max(SecopsAlert.last_seen_at),
        )
        .where(SecopsAlert.mode == "shadow", SecopsAlert.last_seen_at >= since)
        .group_by(SecopsAlert.rule_id)
    )
    items = [
        ShadowFireOut(
            rule_id=rule_id,
            title=rule.title if (rule := RULE_BY_ID.get(rule_id)) else rule_id,
            fires=int(fires),
            alerts=int(alerts),
            last_seen_at=as_utc(last_seen),
        )
        for rule_id, fires, alerts, last_seen in rows
    ]
    return sorted(items, key=lambda item: (-item.fires, item.rule_id))


async def _live_mutes(session: AsyncSession, now: datetime) -> dict[str, list[SecopsMuteOut]]:
    """Enforced or not: the console has to show one a rotation stopped enforcing."""
    rows = await session.scalars(
        select(SecopsMute)
        .where(SecopsMute.ended_at.is_(None), SecopsMute.expires_at > now)
        .order_by(SecopsMute.created_at, SecopsMute.id)
        .execution_options(populate_existing=True)
    )
    by_rule: dict[str, list[SecopsMuteOut]] = {}
    for row in rows:
        by_rule.setdefault(row.rule_id, []).append(views.mute_out(row))
    return by_rule


async def list_rules(session: AsyncSession, *, now: datetime) -> SecopsRuleListOut:
    prepare = get_settings().session_mode == "prepare"
    fires = await _fires_by_rule(session, now - timedelta(days=_RULE_FIRES_DAYS))
    failures = (await state.read_tick(session)).get("rule_failures", {})
    mutes = await _live_mutes(session, now)
    return SecopsRuleListOut(
        items=[
            SecopsRuleOut(
                id=rule.id,
                title=rule.title,
                category=rule.category,
                severity=rule.severity,
                mode=rule.mode,
                shape=rule.shape,
                window_seconds=rule.window_seconds,
                threshold=rule.threshold,
                attack_id=rule.attack_id,
                attack_url=attack_url(rule.attack_id),
                unmutable=rule.unmutable,
                entity_unmutable=rule.entity_unmutable,
                reported_off=rule.requires_enforce and prepare,
                fires_30d=fires.get(rule.id, 0),
                last_failure_at=parse_time(failures.get(rule.id)),
                description=rule.description,
                runbook=rule.runbook,
                mutes=mutes.get(rule.id, []),
            )
            for rule in RULES
        ],
        attack_version=ATTACK_VERSION,
    )


async def _feed_items(session: AsyncSession) -> list[SecopsFeedOut]:
    configured = get_settings().secops_feeds
    items = []
    for name, spec in FEEDS.items():
        stored = await state.read_feed(session, name)
        items.append(
            SecopsFeedOut.model_validate(
                {
                    "id": name,
                    "enabled": name in configured,
                    "fetched_at": parse_time(stored.get("fetched_at")),
                    "count": stored.get("count", 0),
                    "licence": spec.licence,
                }
            )
        )
    return items


async def list_sensors(session: AsyncSession, *, now: datetime) -> SecopsSensorListOut:
    return SecopsSensorListOut(
        items=_sensor_items(await sensors.stored_readings(session, now)),
        feeds=await _feed_items(session),
    )


async def _response_history(session: AsyncSession) -> list[SecopsResponseEventOut]:
    rows = await session.execute(
        select(AuditLog.created_at, AuditLog.action, AuditLog.reason, AuditLog.resource)
        .where(or_(AuditLog.action.in_(_HISTORY_ACTIONS), _RESPONSE_REVOKE))
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
        .limit(HISTORY_LIMIT)
    )
    return [
        SecopsResponseEventOut(
            at=as_utc(created_at),
            action=action.value,
            reason=reason,
            resource=UUID(resource) if resource and action in _HISTORY_RESOURCES else None,
        )
        for created_at, action, reason, resource in rows
    ]


async def response_view(session: AsyncSession, *, now: datetime) -> SecopsBlockListOut:
    return SecopsBlockListOut(
        items=[
            views.block_out(row, now, enforcing=get_settings().secops_enabled)
            for row in await blocks.list_blocks(session, now=now)
        ],
        history=await _response_history(session),
    )
