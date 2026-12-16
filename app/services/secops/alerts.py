"""The alert lifecycle: one row per (rule, entity), from its first fire to its closure."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
from itertools import batched
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.secops import SEVERITIES, SecopsAlert
from app.schemas.secops import ActionTaken, BreachAssessment, CheckPerformed, Disposition
from app.services.secops import pseudonym
from app.services.secops.constants import (
    ALERT_ACTIVE_ROWS_PER_RULE,
    ALERTS_PER_RULE_PER_TICK,
    AUTO_RESOLVE_QUIET_S,
    CLOCK_SKEW_S,
    COOLDOWN_S,
    RENOTIFY_QUIET_S,
    TICK_WINDOW_LAG_S,
)
from app.services.secops.mutes import SYSTEM_ACTOR, RuleMutes, as_utc, rule_mutes
from app.services.secops.rules import RULE_BY_ID, RULES, Rule, Severity

Action = Literal["acknowledge", "assign", "resolve", "reopen", "annotate"]
_Outcome = Literal["inserted", "refired", "swallowed", "over_cap"]
_Key = tuple[str, str]

ACTIVE_STATES = ("open", "acknowledged", "suppressed")
_FROM_STATES: dict[str, tuple[str, ...]] = {
    "acknowledge": ("open",),
    "assign": ACTIVE_STATES,
    "resolve": ACTIVE_STATES,
    "reopen": ("resolved",),
    # Records checks on an active alert and changes nothing else.
    "annotate": ACTIVE_STATES,
}
_REASONS: dict[str, str] = {
    "acknowledge": "acknowledged",
    "assign": "assigned",
    "resolve": "resolved",
    "reopen": "reopened",
    "annotate": "annotated",
}
_MAILED_SEVERITIES = ("high", "critical")
_QUIET_CLOSING_SEVERITIES = ("low", "medium")
_BREACH_CATEGORIES = ("exfil", "database")
_KEYS_PER_READ = 1000
_LONGEST_REACH_S = max(rule.window_seconds for rule in RULES) + TICK_WINDOW_LAG_S


@dataclass(frozen=True)
class Fire:
    rule_id: str
    entity_type: str
    entity_key: str
    observed: int
    evidence_until: datetime
    severity: Severity | None = None


@dataclass(frozen=True)
class TransitionFields:
    assignee_admin_id: UUID | None = None
    disposition: Disposition | None = None
    actions_taken: list[ActionTaken] = field(default_factory=list)
    checks_performed: list[CheckPerformed] = field(default_factory=list)
    external_ref: str | None = None
    breach_assessment: BreachAssessment | None = None


def _rank(severity: str) -> int:
    return SEVERITIES.index(severity)


def _notifies(rule: Rule, severity: str) -> bool:
    return rule.mode == "live" and severity in _MAILED_SEVERITIES


def _evidence(rule: Rule, fire: Fire) -> dict[str, int]:
    return {
        "observed": fire.observed,
        "threshold": rule.threshold,
        "window_seconds": rule.window_seconds,
    }


async def _system_audit(session: AsyncSession, alert: SecopsAlert, reason: str) -> None:
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id=SYSTEM_ACTOR,
        action=AuditAction.secops_alert_transition,
        resource=str(alert.id),
        reason=reason,
    )


def _key(fire: Fire) -> _Key:
    return fire.entity_type, fire.entity_key


def _key_reads(rule_id: str, keys: Collection[_Key]) -> Iterator[Select[SecopsAlert]]:
    entity_types = {entity_type for entity_type, _ in keys}
    for chunk in batched(sorted({entity_key for _, entity_key in keys}), _KEYS_PER_READ):
        yield (
            select(SecopsAlert)
            .where(
                SecopsAlert.rule_id == rule_id,
                SecopsAlert.entity_type.in_(entity_types),
                SecopsAlert.entity_key.in_(chunk),
            )
            .execution_options(populate_existing=True)
        )


async def _active_rows(
    session: AsyncSession, rule_id: str, keys: Collection[_Key]
) -> dict[_Key, SecopsAlert]:
    rows: dict[_Key, SecopsAlert] = {}
    for read in _key_reads(rule_id, keys):
        found = await session.scalars(
            read.where(SecopsAlert.state.in_(ACTIVE_STATES)).with_for_update()
        )
        rows.update({(row.entity_type, row.entity_key): row for row in found})
    return rows


async def _operator_closures(
    session: AsyncSession, rule_id: str, keys: Collection[_Key], now: datetime
) -> dict[_Key, SecopsAlert]:
    """The latest closure per key that a person made: an auto-close judged nothing.

    A closure dated ahead of the clock judged nothing either, and sorting last it would hide a
    real one from the fire it should swallow.
    """
    latest: dict[_Key, SecopsAlert] = {}
    for read in _key_reads(rule_id, keys):
        found = await session.scalars(
            read.where(
                SecopsAlert.state == "resolved",
                SecopsAlert.resolved_by_admin_id.is_not(None),
                SecopsAlert.resolved_at <= now + timedelta(seconds=CLOCK_SKEW_S),
            ).order_by(SecopsAlert.resolved_at)
        )
        latest.update({(row.entity_type, row.entity_key): row for row in found})
    return latest


@dataclass(frozen=True)
class _Known:
    """What one rule's fires need to know, read once so a fire that folds costs no statement."""

    muted: RuleMutes
    active: dict[_Key, SecopsAlert]
    closures: dict[_Key, SecopsAlert]


async def _read_known(
    session: AsyncSession, rule: Rule, fires: list[Fire], now: datetime
) -> _Known:
    keys = {_key(fire) for fire in fires}
    active = await _active_rows(session, rule.id, keys)
    return _Known(
        muted=await rule_mutes(session, rule, now),
        active=active,
        closures=await _operator_closures(session, rule.id, keys - active.keys(), now),
    )


def _swallowed_by_closure(
    rule: Rule, fire: Fire, severity: str, closure: SecopsAlert | None, now: datetime
) -> bool:
    if closure is None or closure.resolved_at is None:
        return False
    resolved_at = as_utc(closure.resolved_at)
    # An operator already judged this evidence, so only something newer may open a row.
    if resolved_at >= as_utc(fire.evidence_until):
        return True
    return (
        # A one-shot rule's event leaves its window before the cooldown ends, so it would be lost.
        rule.threshold > 1
        and closure.severity in _QUIET_CLOSING_SEVERITIES
        and severity in _QUIET_CLOSING_SEVERITIES
        and now - resolved_at < timedelta(seconds=COOLDOWN_S)
    )


async def _insert(
    session: AsyncSession, rule: Rule, fire: Fire, severity: str, *, muted: bool
) -> SecopsAlert:
    seen = as_utc(fire.evidence_until)
    row = SecopsAlert(
        rule_id=rule.id,
        category=rule.category,
        severity=severity,
        mode=rule.mode,
        state="suppressed" if muted else "open",
        entity_type=fire.entity_type,
        entity_key=fire.entity_key,
        occurrences=1,
        first_seen_at=seen.replace(microsecond=0),
        last_seen_at=seen,
        evidence=_evidence(rule, fire),
        notify_state="pending" if not muted and _notifies(rule, severity) else "none",
        key_id=pseudonym.key_id(),
    )
    async with session.begin_nested():
        session.add(row)
    if muted:
        await _system_audit(session, row, "suppressed")
    return row


async def _promote(session: AsyncSession, row: SecopsAlert, rule: Rule) -> None:
    row.state = "open"
    if _notifies(rule, row.severity):
        row.notify_state = "pending"
    await _system_audit(session, row, "promoted")


async def _refire(
    session: AsyncSession, row: SecopsAlert, rule: Rule, fire: Fire, severity: str, *, muted: bool
) -> None:
    seen = as_utc(fire.evidence_until)
    last_seen = as_utc(row.last_seen_at)
    rose = _rank(severity) > _rank(row.severity)
    # Evidence time, not the tick's: a day-long window rescans one event all day.
    quiet_gap = seen - last_seen >= timedelta(seconds=RENOTIFY_QUIET_S)
    suppressed = row.state == "suppressed"

    # A rescan of evidence the row already holds is no new fire.
    if seen > last_seen:
        row.occurrences += 1
    row.last_seen_at = max(seen, last_seen)
    row.evidence = _evidence(rule, fire)
    row.mode = rule.mode
    # A mute leaves an open alert alone, so its rise stays a rise for the first unmuted fire.
    if rose and (suppressed or not muted):
        row.severity = severity

    if muted:
        return
    if suppressed:
        # The fire itself proves this, however old its evidence: a tick gap hands one-shot rules
        # evidence past the promotion sweep's reach.
        await _promote(session, row, rule)
    elif rose or quiet_gap:
        if row.state == "acknowledged":
            await _system_audit(session, row, "reopened")
        row.state = "open"
        if _notifies(rule, row.severity):
            row.notify_state = "pending"


async def _record(
    session: AsyncSession, rule: Rule, fire: Fire, known: _Known, now: datetime, *, room: bool
) -> _Outcome:
    severity = fire.severity or rule.severity
    key = _key(fire)
    muted = known.muted.covers(*key)
    row = known.active.get(key)
    if row is None:
        if _swallowed_by_closure(rule, fire, severity, known.closures.get(key), now):
            return "swallowed"
        if not room:
            # Folding would announce a muted entity through the summary, which no mute matches.
            return "swallowed" if muted else "over_cap"
        try:
            known.active[key] = await _insert(session, rule, fire, severity, muted=muted)
            return "inserted"
        except IntegrityError:
            # Another session committed this key first, and its row takes the fire. With no such
            # row the table refused the fire itself: a detector fault the tick must record.
            row = (await _active_rows(session, rule.id, [key])).get(key)
            if row is None:
                raise
            known.active[key] = row
    await _refire(session, row, rule, fire, severity, muted=muted)
    return "refired"


def _summary_of(rule: Rule, folded: list[Fire]) -> Fire:
    highest: Severity = max((fire.severity or rule.severity for fire in folded), key=_rank)
    return Fire(
        rule_id=rule.id,
        entity_type="instance",
        entity_key="summary",
        observed=len(folded),
        evidence_until=max(as_utc(fire.evidence_until) for fire in folded),
        severity=highest,
    )


async def _active_row_count(session: AsyncSession, rule_id: str) -> int:
    held = await session.scalar(
        select(func.count())
        .select_from(SecopsAlert)
        .where(SecopsAlert.rule_id == rule_id, SecopsAlert.state.in_(ACTIVE_STATES))
    )
    return held or 0


async def record_fires(session: AsyncSession, rule: Rule, fires: list[Fire], now: datetime) -> int:
    """Lands each fire on its alert and answers how many landed."""
    if not fires:
        return 0
    known = await _read_known(session, rule, fires, now)
    held = await _active_row_count(session, rule.id)
    recorded = inserted = 0
    folded: list[Fire] = []
    for fire in fires:
        # A rotating attacker mints a new key every tick, so the per-tick cap alone bounds no table.
        room = inserted < ALERTS_PER_RULE_PER_TICK and held + inserted < ALERT_ACTIVE_ROWS_PER_RULE
        outcome = await _record(session, rule, fire, known, now, room=room)
        if outcome == "over_cap":
            folded.append(fire)
        elif outcome != "swallowed":
            recorded += 1
            inserted += outcome == "inserted"
    if folded:
        summary = _summary_of(rule, folded)
        known = await _read_known(session, rule, [summary], now)
        if await _record(session, rule, summary, known, now, room=True) != "swallowed":
            recorded += len(folded)
    return recorded


def _refuse_invalid(alert: SecopsAlert, action: Action, fields: TransitionFields) -> None:
    if alert.state not in _FROM_STATES[action]:
        raise HTTPException(HTTPStatus.CONFLICT, "invalid_transition")
    if action == "annotate" and (
        not fields.checks_performed
        or fields != TransitionFields(checks_performed=fields.checks_performed)
    ):
        # The agent records what it checked, never containment it did not perform.
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "annotate_fields")
    if action != "resolve":
        return
    if alert.severity in _MAILED_SEVERITIES and fields.disposition is None:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "disposition_required")
    if (
        alert.severity == "critical"
        and alert.category in _BREACH_CATEGORIES
        and fields.breach_assessment is None
    ):
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "breach_assessment_required")


def _resolve(
    alert: SecopsAlert, actor_admin_id: UUID, fields: TransitionFields, now: datetime
) -> None:
    alert.state = "resolved"
    alert.disposition = fields.disposition
    alert.resolved_at = now
    alert.resolved_by_admin_id = actor_admin_id
    if fields.breach_assessment is not None:
        alert.breach_assessment = fields.breach_assessment
    if fields.breach_assessment in ("suspected", "confirmed"):
        # Art. 33 runs from first awareness, which no reopen or later assessment moves.
        alert.breach_aware_at = alert.breach_aware_at or now


async def _reopen(session: AsyncSession, alert: SecopsAlert, now: datetime) -> None:
    try:
        async with session.begin_nested():
            alert.state = "open"
            alert.disposition = None
            alert.resolved_at = None
            alert.resolved_by_admin_id = None
            # The quiet clock restarts, or the next tick auto-closes what was just reopened.
            alert.last_seen_at = now
    except IntegrityError as exc:
        # A newer fire already holds this key's one active row.
        raise HTTPException(HTTPStatus.CONFLICT, "invalid_transition") from exc


async def transition(
    session: AsyncSession,
    alert: SecopsAlert,
    *,
    action: Action,
    actor_admin_id: UUID,
    fields: TransitionFields,
    now: datetime,
) -> SecopsAlert:
    await session.flush()  # refresh would otherwise discard a pending write to this row
    await session.refresh(alert, with_for_update=True)
    if alert.entity_type == "operator" and alert.entity_key in (
        str(actor_admin_id),
        str(fields.assignee_admin_id),
    ):
        raise HTTPException(HTTPStatus.FORBIDDEN, "own_alert_refused")
    _refuse_invalid(alert, action, fields)

    # Merged under the row lock: a drawer loaded before another operator's write would erase it.
    if fields.actions_taken:
        alert.actions_taken = sorted({*alert.actions_taken, *fields.actions_taken})
    if fields.checks_performed:
        alert.checks_performed = sorted({*alert.checks_performed, *fields.checks_performed})
    if fields.external_ref is not None:
        alert.external_ref = fields.external_ref

    if action == "acknowledge":
        alert.state = "acknowledged"
    elif action == "assign":
        alert.assignee_admin_id = fields.assignee_admin_id
    elif action == "resolve":
        _resolve(alert, actor_admin_id, fields, now)
    elif action == "reopen":
        await _reopen(session, alert, now)

    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(actor_admin_id),
        action=AuditAction.secops_alert_transition,
        resource=str(alert.id),
        reason=_REASONS[action],
    )
    return alert


async def auto_resolve(session: AsyncSession, now: datetime) -> int:
    rows = list(
        await session.scalars(
            select(SecopsAlert)
            .where(
                SecopsAlert.state.in_(ACTIVE_STATES),
                # A suppressed row of any severity: no person is looking, and it would stay forever.
                or_(
                    SecopsAlert.severity.in_(_QUIET_CLOSING_SEVERITIES),
                    SecopsAlert.state == "suppressed",
                ),
                SecopsAlert.last_seen_at <= now - timedelta(seconds=AUTO_RESOLVE_QUIET_S),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for row in rows:
        row.state = "resolved"
        row.disposition = "no_action"
        row.resolved_at = now
        await _system_audit(session, row, "auto_resolved")
    return len(rows)


async def _rules_within_reach(session: AsyncSession, now: datetime) -> list[Rule]:
    rule_ids = await session.scalars(
        select(SecopsAlert.rule_id)
        .where(
            SecopsAlert.state == "suppressed",
            SecopsAlert.last_seen_at >= now - timedelta(seconds=_LONGEST_REACH_S),
        )
        .distinct()
    )
    return [RULE_BY_ID[rule_id] for rule_id in rule_ids if rule_id in RULE_BY_ID]


async def promote_unmuted(session: AsyncSession, now: datetime) -> int:
    promoted = 0
    for rule in await _rules_within_reach(session, now):
        muted = await rule_mutes(session, rule, now)
        if muted.whole_rule:
            continue
        reach = timedelta(seconds=rule.window_seconds + TICK_WINDOW_LAG_S)
        rows = await session.scalars(
            select(SecopsAlert)
            .where(
                SecopsAlert.rule_id == rule.id,
                SecopsAlert.state == "suppressed",
                SecopsAlert.last_seen_at >= now - reach,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for row in rows:
            if muted.covers(row.entity_type, row.entity_key):
                continue
            await _promote(session, row, rule)
            promoted += 1
    return promoted
