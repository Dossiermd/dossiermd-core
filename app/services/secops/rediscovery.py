"""Reads what the audit log already knows, and keeps erased accounts out of what that restores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, Select, and_, delete, exists, not_, or_, select
from sqlalchemy import func as sql_func
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsEvent, SecopsUnwrapHourly
from app.models.user import User
from app.services.secops import pseudonym
from app.services.secops.constants import (
    FLUSH_CHUNK_ROWS,
    REDISCOVERY_BATCH,
    REDISCOVERY_LOOKBACK_S,
)
from app.services.secops.rules import rediscovery_actions
from app.services.secops.signals import SIGNALS, audit_kind, category_of

WORKER_NAMES: frozenset[str] = frozenset(
    {
        "audit-retention",
        "authority-repair",
        "break-glass",
        "cli",
        "condition-catalog-repair",
        "demo",
        "document-parser",
        "export",
        "graduation",
        "inbound-mail",
        "intake-link",
        "integrations",
        "malware-scan",
        "measurement-canonical-backfill",
        "measurement-compaction",
        "moveout",
        "private-reminder-title-backfill",
        "propagation",
        "record-explanations",
        "reminders",
        "report-link",
        "report-schedule",
        "rollup-backfill",
        "rag-indexer",
        "rag-retriever",
        "share-link",
        "sleep-semantics-backfill",
        "supply-alerts",
    }
)
# A restore rewrites operator rows by design. Detectors cannot read a reason, so the row stops here.
REDISCOVERY_SKIP_REASONS: frozenset[str] = frozenset({"restored_operator_auth_invalidated"})
# One row per external host, beside the chat's retrieval row: reading both double-counts a chat.
RAG_DISCLOSURE_REASON = "external_ai_disclosure"

_HOUR = timedelta(hours=1)
_LONGEST_BUCKET = timedelta(seconds=max(spec.bucket_seconds for spec in SIGNALS.values()))


def uuid_or_none(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _hour_of(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _first_recomputed_hour(now: datetime) -> datetime:
    return _hour_of(now - timedelta(seconds=REDISCOVERY_LOOKBACK_S))


def _rowcount(result: Result[Any]) -> int:
    return int(cast(CursorResult[Any], result).rowcount or 0)


def _insert(session: AsyncSession, model: type[Any]) -> Any:
    sqlite = session.get_bind().dialect.name == "sqlite"
    return (sqlite_insert if sqlite else pg_insert)(model)


async def _demo_actor_ids(session: AsyncSession) -> list[str]:
    return [str(user_id) for user_id in await session.scalars(select(User.id).where(User.is_demo))]


def _not_demo(demo_ids: list[str]) -> ColumnElement[bool]:
    return or_(AuditLog.actor_type != ActorType.user, AuditLog.actor_id.not_in(demo_ids))


def _rediscovery_stmt(
    cutoff: datetime, demo_ids: list[str]
) -> Select[uuid.UUID, ActorType, str, AuditAction, uuid.UUID | None, datetime]:
    # Every skip is in SQL: a skipped row never gets an event, so one applied after the LIMIT
    # would see the same rows each tick and starve everything newer.
    return (
        select(
            AuditLog.id,
            AuditLog.actor_type,
            AuditLog.actor_id,
            AuditLog.action,
            AuditLog.family_id,
            AuditLog.created_at,
        )
        .where(
            AuditLog.action.in_(rediscovery_actions()),
            AuditLog.created_at >= cutoff,
            or_(AuditLog.reason.is_(None), AuditLog.reason.not_in(REDISCOVERY_SKIP_REASONS)),
            not_(
                and_(
                    AuditLog.action == AuditAction.rag_query,
                    AuditLog.reason == RAG_DISCLOSURE_REASON,
                )
            ),
            _not_demo(demo_ids),
            ~exists().where(SecopsEvent.source_audit_id == AuditLog.id),
        )
        .order_by(AuditLog.created_at)
        .limit(REDISCOVERY_BATCH)
    )


def _event_values(row: Any, key_id: str) -> dict[str, Any]:
    created = row.created_at.replace(tzinfo=row.created_at.tzinfo or UTC)
    actor = uuid_or_none(row.actor_id)
    kind = audit_kind(row.action)
    return {
        "bucket": created.replace(second=0, microsecond=0),
        "dedupe_key": pseudonym.mac(b"event-key\0audit\0" + str(row.id).encode()),
        "kind": kind,
        "category": category_of(kind),
        "user_id": actor if row.actor_type is ActorType.user else None,
        "admin_id": actor if row.actor_type is ActorType.admin else None,
        "target_hash": None if row.family_id is None else pseudonym.target_hash(str(row.family_id)),
        "attrs": {},
        "count": 1,
        "first_seen_at": created.replace(microsecond=0),
        "last_seen_at": created,
        "key_id": key_id,
        "source_audit_id": row.id,
    }


async def rediscover_audit(session: AsyncSession, now: datetime) -> int:
    cutoff = now - timedelta(seconds=REDISCOVERY_LOOKBACK_S)
    statement = _rediscovery_stmt(cutoff, await _demo_actor_ids(session))
    key_id = pseudonym.key_id()
    values = [_event_values(row, key_id) for row in await session.execute(statement)]
    written = 0
    for chunk in batched(values, FLUSH_CHUNK_ROWS):
        insert = _insert(session, SecopsEvent).values(list(chunk)).on_conflict_do_nothing()
        written += _rowcount(await session.execute(insert))
    return written


async def _roll_up_hour(
    session: AsyncSession, start: datetime, now: datetime, demo_ids: list[str]
) -> int:
    grouped = await session.execute(
        select(AuditLog.actor_type, AuditLog.actor_id, AuditLog.family_id, sql_func.count())
        .where(
            AuditLog.action == AuditAction.key_unwrap,
            AuditLog.created_at >= start,
            AuditLog.created_at < start + _HOUR,
            _not_demo(demo_ids),
        )
        .group_by(AuditLog.actor_type, AuditLog.actor_id, AuditLog.family_id)
    )
    values = [
        {
            "hour": start,
            "actor_type": actor_type.value,
            "actor_id": actor_id,
            "scope_ref": "none" if family_id is None else str(family_id),
            "requests": requests,
            "updated_at": now,
        }
        for actor_type, actor_id, family_id, requests in grouped
    ]
    written = 0
    for chunk in batched(values, FLUSH_CHUNK_ROWS):
        insert = _insert(session, SecopsUnwrapHourly).values(list(chunk))
        upsert = insert.on_conflict_do_update(
            index_elements=[
                SecopsUnwrapHourly.hour,
                SecopsUnwrapHourly.actor_type,
                SecopsUnwrapHourly.actor_id,
                SecopsUnwrapHourly.scope_ref,
            ],
            set_={"requests": insert.excluded.requests, "updated_at": insert.excluded.updated_at},
            # Each tick recomputes the whole lookback, and an unchanged row is not worth a
            # dead tuple.
            where=SecopsUnwrapHourly.requests != insert.excluded.requests,
        )
        written += _rowcount(await session.execute(upsert))
    return written


async def roll_up_unwraps(session: AsyncSession, now: datetime) -> int:
    # As far back as rediscovery reads: a one-shot unwrap rule widens over a tick gap, and only
    # this table can show it what happened there.
    start, current = _first_recomputed_hour(now), _hour_of(now)
    demo_ids = await _demo_actor_ids(session)
    written = 0
    while start <= current:
        written += await _roll_up_hour(session, start, now, demo_ids)
        start += _HOUR
    return written


async def missing_users(session: AsyncSession, candidates: set[uuid.UUID]) -> set[uuid.UUID]:
    present: set[uuid.UUID] = set()
    for chunk in batched(candidates, FLUSH_CHUNK_ROWS):
        present.update(await session.scalars(select(User.id).where(User.id.in_(chunk))))
    return candidates - present


async def sweep_erased(session: AsyncSession, now: datetime) -> int:
    cutoff = now - timedelta(seconds=REDISCOVERY_LOOKBACK_S)
    # `last_seen_at` is the real bound. A row's bucket can start earlier than the reading in it,
    # by a minute for a rediscovered row and by an hour for `pat.used`.
    events_in_scope = (
        SecopsEvent.bucket >= cutoff - _LONGEST_BUCKET,
        SecopsEvent.last_seen_at >= cutoff,
    )
    unwraps_in_scope = (
        SecopsUnwrapHourly.hour >= _first_recomputed_hour(now),
        SecopsUnwrapHourly.actor_type == ActorType.user.value,
    )
    # Users are read last, so a row that landed for an account just created finds that account.
    event_users = await session.scalars(
        select(SecopsEvent.user_id)
        .where(*events_in_scope, SecopsEvent.user_id.is_not(None))
        .distinct()
    )
    candidates = {user_id for user_id in event_users if user_id is not None}
    unwrap_actors = {
        actor_id: parsed
        for actor_id in await session.scalars(
            select(SecopsUnwrapHourly.actor_id).where(*unwraps_in_scope).distinct()
        )
        if (parsed := uuid_or_none(actor_id)) is not None
    }
    missing = await missing_users(session, candidates | set(unwrap_actors.values()))

    changed = 0
    for chunk in batched(missing, FLUSH_CHUNK_ROWS):
        nulled = await session.execute(
            sql_update(SecopsEvent)
            .where(*events_in_scope, SecopsEvent.user_id.in_(chunk))
            .values(user_id=None)
            .execution_options(synchronize_session=False)
        )
        changed += _rowcount(nulled)
    missing_actors = [actor for actor, parsed in unwrap_actors.items() if parsed in missing]
    for actors in batched(missing_actors, FLUSH_CHUNK_ROWS):
        removed = await session.execute(
            delete(SecopsUnwrapHourly)
            .where(*unwraps_in_scope, SecopsUnwrapHourly.actor_id.in_(actors))
            .execution_options(synchronize_session=False)
        )
        changed += _rowcount(removed)
    return changed
