"""The secops step of a login erasure, run in the sweep's own transaction.

The tick's erased sweep covers what lands afterwards: `audit_logs` outlives the person, so a late
rediscovery or another process's buffered row would otherwise restore what this removed. Subject
hashes are recomputed from the address under the current key. The hashes protect only against a
database-only reader, and rows under an older key stay as they are.

Network blocks name no account and are left alone; so do proposals to block a network.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import operator_agents
from app.models.audit import ActorType
from app.models.secops import SecopsAlert, SecopsEvent, SecopsMute, SecopsUnwrapHourly
from app.schemas import normalize_email
from app.services.secops import pseudonym

_ACTIVE_STATES = ("open", "acknowledged", "suppressed")


def _rowcount(result: Any) -> int:
    return cast(CursorResult[Any], result).rowcount or 0


async def _tombstone_alerts(session: AsyncSession, entity_type: str, entity_key: str) -> int:
    marker = pseudonym.tombstone(entity_key)
    named = (SecopsAlert.entity_type == entity_type, SecopsAlert.entity_key == entity_key)
    # A fire that raced an earlier erasure can sit beside that erasure's tombstone. One key has one
    # active row per rule, and the tombstoned row already keeps the rule and its time.
    await session.execute(
        delete(SecopsAlert)
        .where(
            *named,
            SecopsAlert.state.in_(_ACTIVE_STATES),
            SecopsAlert.rule_id.in_(
                select(SecopsAlert.rule_id).where(
                    SecopsAlert.entity_type == entity_type,
                    SecopsAlert.entity_key == marker,
                    SecopsAlert.state.in_(_ACTIVE_STATES),
                )
            ),
        )
        .execution_options(synchronize_session=False)
    )
    result = await session.execute(
        update(SecopsAlert)
        .where(*named)
        .values(entity_key=marker)
        .execution_options(synchronize_session=False)
    )
    return _rowcount(result)


async def _delete_mutes(session: AsyncSession, entity_type: str, entity_key: str) -> int:
    result = await session.execute(
        delete(SecopsMute)
        .where(SecopsMute.entity_type == entity_type, SecopsMute.entity_key == entity_key)
        .execution_options(synchronize_session=False)
    )
    return _rowcount(result)


async def scrub_login(session: AsyncSession, *, user_id: UUID, email: str | None) -> dict[str, int]:
    """`email` is None when the user row is already gone: a replay can then scrub only by id."""
    account = str(user_id)
    events = await session.execute(
        update(SecopsEvent)
        .where(SecopsEvent.user_id == user_id)
        .values(user_id=None)
        .execution_options(synchronize_session=False)
    )
    unwraps = await session.execute(
        delete(SecopsUnwrapHourly)
        .where(
            SecopsUnwrapHourly.actor_type == ActorType.user.value,
            SecopsUnwrapHourly.actor_id == account,
        )
        .execution_options(synchronize_session=False)
    )
    alerts = await _tombstone_alerts(session, "account", account)
    mutes = await _delete_mutes(session, "account", account)
    # An agent's proposal holds the raw user id or one of the login's token hashes.
    # The extension that files proposals removes them here, before the login delete cascades
    # the tokens.
    proposals = 0
    for agent in operator_agents():
        proposals += await agent.on_login_scrub(session, user_id)

    subject_events = 0
    if email is not None:
        subject = pseudonym.subject_hash(normalize_email(email))
        nulled = await session.execute(
            update(SecopsEvent)
            .where(SecopsEvent.subject_hash == subject)
            .values(subject_hash=None)
            .execution_options(synchronize_session=False)
        )
        subject_events = _rowcount(nulled)
        alerts += await _tombstone_alerts(session, "subject", subject.hex())
        mutes += await _delete_mutes(session, "subject", subject.hex())

    return {
        "events": _rowcount(events),
        "subject_events": subject_events,
        "alerts": alerts,
        "unwrap_rows": _rowcount(unwraps),
        "mutes": mutes,
        "proposals": proposals,
    }
