"""Insider detectors. Each fire names the operator it can, so that operator cannot close it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Row, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsEvent, SecopsMute, SecopsUnwrapHourly
from app.services import audit_retention
from app.services.secops import blocks, mutes, state
from app.services.secops.alerts import Fire
from app.services.secops.detectors import Detector, TickContext, Window
from app.services.secops.detectors.common import in_window
from app.services.secops.mutes import as_utc
from app.services.secops.rediscovery import WORKER_NAMES, uuid_or_none
from app.services.secops.rules import RULE_BY_ID, Rule, Severity
from app.services.secops.signals import audit_kind

_CLI_WORKER = "cli"
_NO_FAMILY = "none"
_CLI_CRITICAL_FAMILIES = 3
_ALARMING_SEVERITIES = ("high", "critical")
_RETENTION_KIND = audit_kind(AuditAction.audit_retention_change)
_RETENTION_KEYS = ("routine_days", "days", "security_days")
_NO_END = datetime.max.replace(tzinfo=UTC)

# Per operator, and None for a change that names none: (observed, latest evidence).
_Tally = dict[UUID | None, tuple[int, datetime]]
_UnwrapRow = Row[str, str, int, datetime]


def _count(tally: _Tally, operator: UUID | None, observed: int, seen: datetime) -> None:
    held, latest = tally.get(operator, (0, seen))
    tally[operator] = (held + observed, max(latest, seen))


def _fires(rule: Rule, tally: _Tally) -> list[Fire]:
    return [
        Fire(
            rule_id=rule.id,
            entity_type="instance" if operator is None else "operator",
            entity_key="instance" if operator is None else str(operator),
            observed=observed,
            evidence_until=latest,
        )
        for operator, (observed, latest) in tally.items()
    ]


def _shrank(before: object, after: object) -> bool:
    if type(before) is not int or type(after) is not int:
        return False
    # Zero keeps rows forever, so any positive window that follows it is shorter.
    return after > 0 and (before == 0 or after < before)


def retention_windows(policy: Mapping[str, object]) -> dict[str, object]:
    """The windows a policy really applies: an exempt security class is kept forever."""
    windows = {key: policy[key] for key in _RETENTION_KEYS}
    if policy["exempt_security"]:
        windows["security_days"] = 0
    return windows


async def _retention_lowered(session: AsyncSession, *, changed: bool) -> bool:
    stored = (await state.read_tick(session)).get("retention_windows")
    if not stored:
        return False
    try:
        policy = await audit_retention.get_audit_retention(session)
    except audit_retention.AuditRetentionPolicyError:
        # After a change it no longer reads, and raising would blind this rule's other sources.
        # With no change a passing read fault looks the same, and a bad policy prunes nothing.
        return changed
    windows = retention_windows(policy)
    return any(_shrank(stored.get(key), windows[key]) for key in _RETENTION_KEYS)


async def _unread_changes(session: AsyncSession, since: datetime) -> list[Row[str, datetime]]:
    # Rediscovery ran before this rule and can stop at its batch. A policy and its audit row commit
    # together, so a lowering read here has its row, with or without an event. Dropping the row
    # would be final: this tick moves the baseline, and the event then lands on an equal policy.
    rows = await session.execute(
        select(AuditLog.actor_id, AuditLog.created_at).where(
            AuditLog.action == AuditAction.audit_retention_change,
            AuditLog.created_at >= since,
            ~exists().where(SecopsEvent.source_audit_id == AuditLog.id),
        )
    )
    return list(rows)


async def audit_tamper(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    # This tick ends by storing the policy, so a change left behind the lag would compare equal by
    # the time it reached the window. Rediscovery has already run: read all it found.
    rows = list(
        await session.execute(
            select(
                SecopsEvent.kind,
                SecopsEvent.admin_id,
                func.sum(SecopsEvent.count),
                func.max(SecopsEvent.last_seen_at),
            )
            .where(*in_window(Window(window.start, _NO_END), rule.kinds))
            .group_by(SecopsEvent.kind, SecopsEvent.admin_id)
        )
    )
    changed = any(row[0] == _RETENTION_KIND for row in rows)
    lowered = await _retention_lowered(session, changed=changed)
    unread = await _unread_changes(session, window.start) if lowered else []

    tally: _Tally = {}
    for kind, admin_id, count, latest in rows:
        # A prune with no operator on it is the nightly job.
        counts = lowered if kind == _RETENTION_KIND else admin_id is not None
        if counts:
            _count(tally, admin_id, int(count), as_utc(latest))
    for actor_id, created_at in unread:
        _count(tally, uuid_or_none(actor_id), 1, as_utc(created_at))
    if lowered and not changed and not unread:
        # The service always audits, so this write went round it.
        _count(tally, None, 1, context.now)

    unexplained = context.db.unexplained_deletes if context.db is not None else 0
    # A bad row stays bad until someone repairs it, so a closure does not hold while it stands.
    standing = await mutes.bad_macs(session) + await blocks.bad_macs(session)
    if unexplained + standing > 0:
        _count(tally, None, unexplained + standing, context.now)
    return _fires(rule, tally)


async def _worker_unwraps(session: AsyncSession, window: Window) -> list[_UnwrapRow]:
    # The rollup moves `updated_at` only when a count moves, so it dates the evidence. The hour
    # cannot: it would reopen a closed alert until the hour left, or hide a later unwrap inside it.
    rows = await session.execute(
        select(
            SecopsUnwrapHourly.actor_id,
            SecopsUnwrapHourly.scope_ref,
            SecopsUnwrapHourly.requests,
            SecopsUnwrapHourly.updated_at,
        ).where(
            SecopsUnwrapHourly.actor_type == ActorType.worker.value,
            SecopsUnwrapHourly.hour >= window.start.replace(minute=0, second=0, microsecond=0),
            SecopsUnwrapHourly.hour < window.end,
            SecopsUnwrapHourly.updated_at >= window.start,
        )
    )
    return list(rows)


def _unwrap_fire(rule: Rule, rows: list[_UnwrapRow], severity: Severity | None = None) -> Fire:
    return Fire(
        rule_id=rule.id,
        entity_type="instance",
        entity_key="instance",
        observed=sum(row.requests for row in rows),
        evidence_until=max(as_utc(row.updated_at) for row in rows),
        severity=severity,
    )


async def cli_unwrap(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    rows = [row for row in await _worker_unwraps(session, window) if row.actor_id == _CLI_WORKER]
    if not rows:
        return []
    families = {row.scope_ref for row in rows} - {_NO_FAMILY}
    return [
        _unwrap_fire(rule, rows, "critical" if len(families) >= _CLI_CRITICAL_FAMILIES else None)
    ]


async def unknown_worker(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    rows = [
        row for row in await _worker_unwraps(session, window) if row.actor_id not in WORKER_NAMES
    ]
    return [_unwrap_fire(rule, rows)] if rows else []


async def privileged_change(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    rows = await session.execute(
        select(
            SecopsEvent.admin_id,
            SecopsEvent.user_id,
            func.sum(SecopsEvent.count),
            func.max(SecopsEvent.last_seen_at),
        )
        .where(*in_window(window, rule.kinds))
        .group_by(SecopsEvent.admin_id, SecopsEvent.user_id)
    )
    tally: _Tally = {}
    for admin_id, user_id, count, latest in rows:
        # A shell change acts as `system`, which has no id: that is the row with neither.
        if admin_id is not None or user_id is None:
            _count(tally, admin_id, int(count), as_utc(latest))
    return _fires(rule, tally)


async def detection_muted(
    session: AsyncSession, rule: Rule, window: Window, context: TickContext
) -> list[Fire]:
    rows = await session.execute(
        select(SecopsMute.rule_id, SecopsMute.created_by_admin_id, SecopsMute.created_at).where(
            SecopsMute.created_at >= window.start, SecopsMute.created_at < window.end
        )
    )
    tally: _Tally = {}
    for rule_id, admin_id, created_at in rows:
        muted = RULE_BY_ID.get(rule_id)
        if muted is not None and muted.severity in _ALARMING_SEVERITIES:
            _count(tally, admin_id, 1, as_utc(created_at))
    return _fires(rule, tally)


DETECTORS: dict[str, Detector] = {
    "insider.audit_tamper": audit_tamper,
    "insider.cli_unwrap": cli_unwrap,
    "insider.unknown_worker": unknown_worker,
    "insider.privileged_change": privileged_change,
    "insider.detection_muted": detection_muted,
}
