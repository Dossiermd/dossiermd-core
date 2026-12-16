"""Retention for the secops tables. Nightly, in short transactions, and time-budgeted."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, literal, or_, select, tuple_, update
from sqlalchemy.orm import InstrumentedAttribute

from app import db
from app.extensions import operator_agents
from app.models.secops import (
    SecopsAlert,
    SecopsBlock,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.services.secops.constants import (
    ALERT_ENTITY_CLEAR_DAYS,
    ALERT_RETENTION_DAYS,
    CONTROL_RETENTION_DAYS,
    EVENT_RETENTION_LONG_DAYS,
    EVENT_RETENTION_SHORT_DAYS,
    PRUNE_BATCH,
    PRUNE_TIME_BUDGET_S,
    UNWRAP_RETENTION_DAYS,
)
from app.services.secops.signals import SIGNALS

Key = tuple[InstrumentedAttribute[Any], ...]

_EVENT_KEY: Key = (SecopsEvent.bucket, SecopsEvent.dedupe_key)
# Named from the catalog, never read from a row: a retired kind has no spec and waits the long term.
_SHORT_KINDS = tuple(
    spec.kind.value
    for spec in SIGNALS.values()
    if spec.retention_days == EVENT_RETENTION_SHORT_DAYS
)


def _monotonic() -> float:
    return time.monotonic()


def _older_than(now: datetime, days: int) -> datetime:
    return now - timedelta(days=days)


async def _clear_entities(now: datetime, deadline: float) -> int:
    closed_before = _older_than(now, ALERT_ENTITY_CLEAR_DAYS)
    closed = and_(
        SecopsAlert.state == "resolved",
        SecopsAlert.resolved_at < closed_before,
        SecopsAlert.entity_cleared_at.is_(None),
    )
    cleared = 0
    while _monotonic() < deadline:
        due = (
            select(SecopsAlert.id)
            .where(closed)
            .order_by(SecopsAlert.resolved_at, SecopsAlert.id)
            .limit(PRUNE_BATCH)
        )
        async with db.SessionLocal() as session:
            result = await session.execute(
                update(SecopsAlert)
                # Repeated, or a reopen this waits on would be overwritten: see `_delete_batch`.
                .where(SecopsAlert.id.in_(due), closed)
                .values(entity_key="cleared", entity_cleared_at=now)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        cleared += result.rowcount  # type: ignore[attr-defined]
        if result.rowcount < PRUNE_BATCH:  # type: ignore[attr-defined]
            break
    return cleared


async def _delete_batch(
    model: Any, key: Key, expired: ColumnElement[bool], after: tuple[Any, ...] | None
) -> list[tuple[Any, ...]]:
    batch = select(*key).where(expired).order_by(*key).limit(PRUNE_BATCH)
    if after is not None:
        position = tuple_(
            *(literal(value, column.type) for value, column in zip(after, key, strict=True))
        )
        batch = batch.where(tuple_(*key) > position)
    async with db.SessionLocal() as session:
        result = await session.execute(
            delete(model)
            # After a row-lock wait Postgres rechecks only this WHERE, never the subquery's.
            .where(tuple_(*key).in_(batch), expired)
            .returning(*key)
            .execution_options(synchronize_session=False)
        )
        rows = [tuple(row) for row in result]
        await session.commit()
    return rows


async def _delete_expired(
    model: Any, key: Key, expired: ColumnElement[bool], deadline: float
) -> int:
    # A key cursor: a filtered batch would otherwise re-walk every row it kept, from the start.
    deleted = 0
    after = None
    while _monotonic() < deadline:
        rows = await _delete_batch(model, key, expired, after)
        deleted += len(rows)
        if len(rows) < PRUNE_BATCH:
            break
        after = max(rows)
    return deleted


def _expired_events(now: datetime) -> ColumnElement[bool]:
    return and_(
        SecopsEvent.bucket < _older_than(now, EVENT_RETENTION_SHORT_DAYS),
        or_(
            SecopsEvent.bucket < _older_than(now, EVENT_RETENTION_LONG_DAYS),
            SecopsEvent.kind.in_(_SHORT_KINDS),
        ),
    )


async def run_prune(*, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    deadline = _monotonic() + PRUNE_TIME_BUDGET_S
    counts = {"alerts_cleared": await _clear_entities(now, deadline)}
    counts["alerts"] = await _delete_expired(
        SecopsAlert,
        (SecopsAlert.id,),
        and_(
            SecopsAlert.state == "resolved",
            SecopsAlert.resolved_at < _older_than(now, ALERT_RETENTION_DAYS),
        ),
        deadline,
    )
    controls_before = _older_than(now, CONTROL_RETENTION_DAYS)
    counts["mutes"] = await _delete_expired(
        SecopsMute, (SecopsMute.id,), SecopsMute.expires_at < controls_before, deadline
    )
    counts["blocks"] = await _delete_expired(
        SecopsBlock, (SecopsBlock.id,), SecopsBlock.expires_at < controls_before, deadline
    )
    counts["unwrap"] = await _delete_expired(
        SecopsUnwrapHourly,
        (
            SecopsUnwrapHourly.hour,
            SecopsUnwrapHourly.actor_type,
            SecopsUnwrapHourly.actor_id,
            SecopsUnwrapHourly.scope_ref,
        ),
        SecopsUnwrapHourly.hour < _older_than(now, UNWRAP_RETENTION_DAYS),
        deadline,
    )
    # Agent proposals hold the one free-text column in secops; the
    # extension that files them prunes them.
    for agent in operator_agents():
        counts["agent_proposals"] = counts.get("agent_proposals", 0) + await agent.prune_proposals(
            now, deadline
        )
    # Last: the largest table, and its backlog must not starve the clearing of identifiers.
    counts["events"] = await _delete_expired(
        SecopsEvent, _EVENT_KEY, _expired_events(now), deadline
    )
    return counts
