"""Threshold rules: a count, or a distinct count, of kinds by entity inside a window."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.secops import SecopsEvent
from app.services.secops.alerts import Fire
from app.services.secops.detectors import Window
from app.services.secops.detectors.common import in_window
from app.services.secops.mutes import as_utc
from app.services.secops.rules import ENTITY_FOR_GROUP, GroupField, Rule

_INSTANCE_KEY = "instance"
# (entity value, or None for the whole instance; observed; latest reading)
_Total = tuple[bytes | UUID | None, int, datetime]


def _filters(rule: Rule, window: Window) -> list[ColumnElement[bool]]:
    filters = list(in_window(window, rule.kinds))
    if rule.threat_tags:
        filters.append(SecopsEvent.threat_tag.in_(rule.threat_tags))
    filters += [SecopsEvent.attrs[name].as_string() == value for name, value in rule.attr_filter]
    return filters


async def _aggregated(
    session: AsyncSession,
    columns: list[Any],
    observed: Any,
    filters: list[ColumnElement[bool]],
) -> list[_Total]:
    rows = await session.execute(
        select(*columns, observed, func.max(SecopsEvent.last_seen_at))
        .where(*filters)
        .group_by(*columns)
    )
    # A whole-instance total always answers one row, NULL when nothing matched.
    return [
        (entity[0] if entity else None, int(total or 0), latest) for *entity, total, latest in rows
    ]


async def _distinct_principals(
    session: AsyncSession, columns: list[Any], filters: list[ColumnElement[bool]]
) -> list[_Total]:
    rows = await session.execute(
        select(
            *columns,
            SecopsEvent.user_id,
            SecopsEvent.subject_hash,
            func.max(SecopsEvent.last_seen_at),
        )
        .where(
            *filters,
            # The collector's last degrade step leaves a row that names nobody.
            or_(SecopsEvent.user_id.is_not(None), SecopsEvent.subject_hash.is_not(None)),
        )
        .group_by(*columns, SecopsEvent.user_id, SecopsEvent.subject_hash)
    )
    principals: dict[bytes | UUID | None, set[tuple[UUID | None, bytes | None]]] = {}
    latest: dict[bytes | UUID | None, datetime] = {}
    for *entity, user_id, subject_hash, seen in rows:
        key = entity[0] if entity else None
        principals.setdefault(key, set()).add((user_id, subject_hash))
        latest[key] = max(latest.get(key, seen), seen)
    return [(key, len(found), latest[key]) for key, found in principals.items()]


async def _totals(
    session: AsyncSession, rule: Rule, field: GroupField | None, window: Window
) -> list[_Total]:
    columns: list[Any] = [] if field is None else [getattr(SecopsEvent, field)]
    filters = _filters(rule, window) + [column.is_not(None) for column in columns]
    if rule.metric == "distinct_principal":
        return await _distinct_principals(session, columns, filters)
    if rule.metric == "distinct_target":
        filters.append(SecopsEvent.target_hash.is_not(None))
        return await _aggregated(
            session, columns, func.count(distinct(SecopsEvent.target_hash)), filters
        )
    return await _aggregated(session, columns, func.sum(SecopsEvent.count), filters)


def _entity_key(value: bytes | UUID | None) -> str:
    if value is None:
        return _INSTANCE_KEY
    return value.hex() if isinstance(value, bytes) else str(value)


async def evaluate_threshold(session: AsyncSession, rule: Rule, window: Window) -> list[Fire]:
    fires: list[Fire] = []
    for field in rule.group_by or (None,):
        for value, observed, latest in await _totals(session, rule, field, window):
            if observed >= rule.threshold:
                fires.append(
                    Fire(
                        rule_id=rule.id,
                        entity_type=rule.entity_type if field is None else ENTITY_FOR_GROUP[field],
                        entity_key=_entity_key(value),
                        observed=observed,
                        evidence_until=as_utc(latest),
                    )
                )
    return fires
