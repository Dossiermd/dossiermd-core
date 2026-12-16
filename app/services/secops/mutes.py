"""Time-limited mutes.

Each row is MACed, so one edited in the database silences nothing and reads as tamper. Ending a
mute re-MACs it over its end time and reason, so clearing `ended_at` by SQL alone fails the MAC and
reads as tamper. That stops a write-only edit, not a replay: a `mac` read before the lift, from a
replica or a snapshot, restores the active row and verifies, and that row is live and clean until
its original `expires_at`. Catching a replay needs state outside the row.

A row whose MAC already failed keeps that MAC when it ends, because a new one would hide the tamper,
and a row under an older key is left as it is, since no current MAC can vouch for it. That row
still verifies in its active form if the secret is rolled back, so an ended row passes on either
form: it silences nothing, a rollback is not tamper, and a mute ended by SQL reads clean too.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.secops import SecopsMute
from app.services.secops import pseudonym
from app.services.secops.constants import MUTE_MAX_DAYS
from app.services.secops.rules import RULE_BY_ID, Rule

SYSTEM_ACTOR = "secops"


@dataclass(frozen=True)
class RuleMutes:
    """Every enforced mute on one rule, so a tick's worth of keys costs one read."""

    whole_rule: bool
    entities: frozenset[tuple[str, str]]

    def covers(self, entity_type: str, entity_key: str) -> bool:
        return self.whole_rule or (entity_type, entity_key) in self.entities


def as_utc(value: datetime) -> datetime:
    """SQLite hands stored times back naive, and every stored time here is UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _fields(row: SecopsMute) -> tuple[str, ...]:
    return (
        str(row.id),
        row.rule_id,
        row.entity_type or "",
        row.entity_key or "",
        str(row.created_by_admin_id),
        as_utc(row.created_at).isoformat(),
        as_utc(row.expires_at).isoformat(),
    )


def _payload(row: SecopsMute) -> bytes:
    return b"mute|" + "|".join(_fields(row)).encode()


def _ended_payload(row: SecopsMute, ended_at: datetime) -> bytes:
    fields = (*_fields(row), as_utc(ended_at).isoformat(), row.end_reason or "")
    return b"mute-ended|" + "|".join(fields).encode()


def is_enforced(row: SecopsMute) -> bool:
    return row.key_id == pseudonym.key_id() and pseudonym.verify_mac(_payload(row), row.mac)


def _verifies(row: SecopsMute) -> bool:
    if pseudonym.verify_mac(_payload(row), row.mac):
        return True
    return row.ended_at is not None and pseudonym.verify_mac(
        _ended_payload(row, row.ended_at), row.mac
    )


def _refusal(rule: Rule, entity_type: str | None, entity_key: str | None) -> str | None:
    if rule.unmutable and entity_key is None:
        return "rule_unmutable"
    if rule.entity_unmutable and entity_key is not None:
        return "entity_unmutable"
    if rule.unmutable and entity_type == "instance":
        return "rule_unmutable"
    return None


async def bad_macs(session: AsyncSession) -> int:
    # A row under an older key_id only outlived a secret rotation: not enforced, never tampered.
    rows = await session.scalars(
        select(SecopsMute)
        .where(SecopsMute.key_id == pseudonym.key_id())
        .execution_options(populate_existing=True)
    )
    return sum(not _verifies(row) for row in rows)


async def create_mute(
    session: AsyncSession,
    *,
    mute_id: UUID,
    rule_id: str,
    entity_type: str | None,
    entity_key: str | None,
    days: int,
    reason: str,
    admin_id: UUID,
    now: datetime,
) -> SecopsMute:
    rule = RULE_BY_ID.get(rule_id)
    if rule is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "rule_not_found")
    refusal = _refusal(rule, entity_type, entity_key)
    if refusal is not None:
        raise HTTPException(HTTPStatus.CONFLICT, refusal)
    if not 1 <= days <= MUTE_MAX_DAYS:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "mute_too_long")

    # The id is the step-up target, so a retry after a lost response arrives with the same one.
    existing = await session.get(SecopsMute, mute_id)
    if existing is not None:
        return existing

    row = SecopsMute(
        id=mute_id,
        rule_id=rule_id,
        entity_type=entity_type,
        entity_key=entity_key,
        reason=reason,
        created_by_admin_id=admin_id,
        created_at=now,
        expires_at=now + timedelta(days=days),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(_payload(row))
    session.add(row)
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=str(admin_id),
        action=AuditAction.secops_mute_create,
        resource=str(mute_id),
        reason="rule" if entity_key is None else "entity",
    )
    return row


async def _end(
    session: AsyncSession, row: SecopsMute, reason: str, now: datetime, admin_id: UUID | None
) -> None:
    vouched = is_enforced(row)
    row.ended_at = now
    row.end_reason = reason
    if vouched:
        row.mac = pseudonym.mac(_ended_payload(row, now))
    await record_audit(
        session,
        actor_type=ActorType.system if admin_id is None else ActorType.admin,
        actor_id=SYSTEM_ACTOR if admin_id is None else str(admin_id),
        action=AuditAction.secops_mute_end,
        resource=str(row.id),
        reason=reason,
    )


async def end_mute(
    session: AsyncSession,
    mute_id: UUID,
    *,
    reason: str,
    now: datetime,
    admin_id: UUID | None = None,
) -> SecopsMute:
    row = await session.scalar(
        select(SecopsMute)
        .where(SecopsMute.id == mute_id, SecopsMute.ended_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "mute_not_found")
    await _end(session, row, reason, now, admin_id)
    return row


def _live(rule_id: str, now: datetime) -> Select[SecopsMute]:
    return (
        select(SecopsMute)
        .where(
            SecopsMute.rule_id == rule_id,
            SecopsMute.ended_at.is_(None),
            SecopsMute.expires_at > now,
        )
        .order_by(SecopsMute.created_at, SecopsMute.id)
        .execution_options(populate_existing=True)
    )


async def active_for(
    session: AsyncSession, rule_id: str, entity_type: str, entity_key: str, now: datetime
) -> SecopsMute | None:
    rows = await session.scalars(
        _live(rule_id, now).where(
            or_(
                SecopsMute.entity_key.is_(None),
                (SecopsMute.entity_type == entity_type) & (SecopsMute.entity_key == entity_key),
            )
        )
    )
    return next((row for row in rows if is_enforced(row)), None)


async def rule_mutes(session: AsyncSession, rule: Rule, now: datetime) -> RuleMutes:
    # A row can verify and still be one `create_mute` refuses: the MAC key sits beside every
    # other secret an api compromise holds, so an unmutable rule holds here too.
    rows = [
        row
        for row in await session.scalars(_live(rule.id, now))
        if is_enforced(row) and _refusal(rule, row.entity_type, row.entity_key) is None
    ]
    return RuleMutes(
        whole_rule=any(row.entity_key is None for row in rows),
        entities=frozenset(
            (row.entity_type, row.entity_key)
            for row in rows
            if row.entity_type is not None and row.entity_key is not None
        ),
    )


async def expire_due(session: AsyncSession, now: datetime) -> int:
    rows = list(
        await session.scalars(
            select(SecopsMute)
            .where(SecopsMute.ended_at.is_(None))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not rows:
        return 0
    active_creators = set(
        await session.scalars(
            select(AdminUser.id).where(
                AdminUser.id.in_({row.created_by_admin_id for row in rows}),
                AdminUser.is_active.is_(True),
                AdminUser.role == AdminRole.super_admin,
            )
        )
    )
    ended = 0
    for row in rows:
        if as_utc(row.expires_at) <= now:
            await _end(session, row, "expired", now, None)
        elif row.created_by_admin_id not in active_creators:
            await _end(session, row, "creator_removed", now, None)
        else:
            continue
        ended += 1
    return ended
