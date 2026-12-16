"""One-use, session-bound SSE admission tickets.

The ticket store behind ``/events``.

A ticket is ``secrets.token_urlsafe(32)``: 43 canonical, unpadded base64url characters.
Only its purpose hash is stored, with the patient session authority captured at issue.
Admission consumes a row at most once, within 60 seconds of issue, under the shared
context → account → device → session locks, and only while that session is still
current. The issue-time family set is a ceiling: admission and every open-stream check
intersect it with the CURRENT memberships, and a new family needs a fresh ticket.

No function here commits. Callers commit before they expose a raw ticket or open a
stream. A refusal is the argument-free ``TicketRefused`` (or ``StreamEnded`` for an open
stream); the session validator's own refusal code never reaches a stream client. Store
failures propagate unchanged for the caller's fixed 503.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import UserDevice
from app.models.family import Membership
from app.models.sse_ticket import TICKET_SCOPE, TICKET_TTL_SECONDS, SseTicket
from app.services import sessions as _sessions
from app.services.sessions import SessionAuthority, SessionRefusal, validate_session_authority

TICKET_TTL = timedelta(seconds=TICKET_TTL_SECONDS)
# Rows (consumed or not) are deleted once their expiry is at least this old.
PRUNE_AFTER = timedelta(minutes=5)
# The minute job deletes full batches until one comes back short: up to 10,000 rows a minute.
PRUNE_BATCH = 1000
PRUNE_MAX_BATCHES = 10
TICKET_LENGTH = 43
_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


class TicketRefused(Exception):
    """Fixed, argument-free admission refusal: never carries or renders the ticket."""

    def __init__(self) -> None:
        super().__init__()

    def __repr__(self) -> str:
        return "TicketRefused()"


class StreamEnded(Exception):
    """An admitted stream's session authority has ended; argument-free."""

    def __init__(self) -> None:
        super().__init__()

    def __repr__(self) -> str:
        return "StreamEnded()"


@dataclass(frozen=True)
class IssuedTicket:
    ticket: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class StreamGrant:
    authority: SessionAuthority
    family_ids: frozenset[UUID]


@dataclass(frozen=True)
class StreamState:
    """``family_ids``: the grant ∩ current memberships. ``added``: a current family lies
    outside the grant, so the stream must close and the client mint a fresh ticket."""

    family_ids: frozenset[UUID]
    added: bool


def _canonical(raw: object) -> bool:
    __tracebackhide__ = True
    if not isinstance(raw, str) or len(raw) != TICKET_LENGTH or not _ALPHABET.issuperset(raw):
        return False
    try:
        decoded = base64.urlsafe_b64decode(raw + "=")
    except (binascii.Error, ValueError):  # pragma: no cover - alphabet checked above
        return False
    # 43 characters carry 258 bits: the last two must be zero for 32 canonical bytes.
    return len(decoded) == 32 and base64.urlsafe_b64encode(decoded).decode() == raw + "="


def hash_ticket(raw: str) -> str:
    """Strictly parse, then purpose-hash. Anything non-canonical is a fixed refusal."""
    __tracebackhide__ = True
    if not _canonical(raw):
        raise TicketRefused
    return hashlib.sha256(b"dossiermd/sse-ticket/v1\x00" + raw.encode("ascii")).hexdigest()


def _mint() -> str:
    return secrets.token_urlsafe(32)


async def _memberships(session: AsyncSession, user_id: UUID) -> frozenset[UUID]:
    return frozenset(
        (
            await session.execute(select(Membership.family_id).where(Membership.user_id == user_id))
        ).scalars()
    )


async def _authorize(
    session: AsyncSession, authority: SessionAuthority, *, lock: bool, now: datetime | None = None
) -> None:
    __tracebackhide__ = True
    try:
        await validate_session_authority(session, authority=authority, now=now, lock=lock)
    except SessionRefusal:
        raise TicketRefused from None


async def issue_ticket(session: AsyncSession, *, authority: SessionAuthority) -> IssuedTicket:
    """Shared locked authority check, current memberships, then insert one hash row.

    Flush only: the caller commits BEFORE it returns the raw ticket. A lost response is
    not recoverable; the client mints again and the unused row simply expires.
    """
    __tracebackhide__ = True
    await _authorize(session, authority, lock=True)
    families = await _memberships(session, authority.user_id)
    raw = _mint()
    now = _sessions.utc_now().astimezone(UTC)
    expires = now + TICKET_TTL
    session.add(
        SseTicket(
            secret_hash=hash_ticket(raw),
            session_id=authority.session_id,
            user_id=authority.user_id,
            device_id=authority.device_id,
            device_epoch=authority.device_epoch,
            token_version=authority.token_version,
            realm=authority.realm,
            region=authority.region,
            issuer=authority.issuer,
            audience=authority.audience,
            deployment_epoch=authority.deployment_epoch,
            browser_context_id=authority.browser_context_id,
            browser_epoch=authority.browser_epoch,
            scope=TICKET_SCOPE,
            family_ids=sorted(str(family_id) for family_id in families),
            issued_at=now,
            expires_at=expires,
        )
    )
    await session.flush()
    return IssuedTicket(raw, expires)


async def consume_ticket(
    session: AsyncSession, *, presented: str, device_header: str | None
) -> StreamGrant:
    """Atomically spend one ticket and return the stream grant it admits.

    Reads the hash-bound scalars, takes the shared authority locks, samples the clock once
    after any wait, validates the session at that instant, intersects the family
    ceiling with current memberships, then spends the row with a conditional UPDATE. No
    commit here: the caller commits before it starts streaming, and any failure rolls
    back with nothing consumed. ``device_header``, when a client sends one, must be the
    bound device's install id (``UserDevice.client_device_id``, never its UUID key).
    """
    __tracebackhide__ = True
    digest = hash_ticket(presented)
    row = (
        await session.execute(
            select(
                SseTicket.id,
                SseTicket.session_id,
                SseTicket.user_id,
                SseTicket.device_id,
                SseTicket.device_epoch,
                SseTicket.token_version,
                SseTicket.realm,
                SseTicket.region,
                SseTicket.issuer,
                SseTicket.audience,
                SseTicket.deployment_epoch,
                SseTicket.browser_context_id,
                SseTicket.browser_epoch,
                SseTicket.scope,
                SseTicket.family_ids,
            ).where(SseTicket.secret_hash == digest)
        )
    ).one_or_none()
    if row is None or row.realm != "user" or row.scope != TICKET_SCOPE:
        raise TicketRefused
    authority = SessionAuthority(
        session_id=row.session_id,
        user_id=row.user_id,
        device_id=row.device_id,
        device_epoch=row.device_epoch,
        token_version=row.token_version,
        realm="user",
        region=row.region,
        issuer=row.issuer,
        audience=row.audience,
        deployment_epoch=row.deployment_epoch,
        browser_context_id=row.browser_context_id,
        browser_epoch=row.browser_epoch,
    )
    try:
        with session.no_autoflush:
            await _sessions.lock_session_authority(session, authority)
    except SessionRefusal:
        raise TicketRefused from None
    # One instant, sampled after any lock wait, judges both the session and the ticket.
    now = _sessions.utc_now().astimezone(UTC)
    await _authorize(session, authority, lock=False, now=now)
    if device_header is not None:
        installed = await session.scalar(
            select(UserDevice.client_device_id).where(UserDevice.id == authority.device_id)
        )
        if installed is None or not hmac.compare_digest(
            installed.encode(), device_header.encode("utf-8", "replace")
        ):
            raise TicketRefused
    families = frozenset(UUID(value) for value in row.family_ids) & await _memberships(
        session, authority.user_id
    )
    winner = (
        await session.execute(
            update(SseTicket)
            .where(
                SseTicket.id == row.id,
                SseTicket.secret_hash == digest,
                SseTicket.scope == TICKET_SCOPE,
                SseTicket.consumed_at.is_(None),
                SseTicket.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(SseTicket.id)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    if winner is None:
        raise TicketRefused
    return StreamGrant(authority, families)


async def current_stream_scope(session: AsyncSession, *, grant: StreamGrant) -> StreamState:
    """Fresh shared authority and one membership read for an open stream; never enlarges
    the grant. Raises ``StreamEnded`` once the session is no longer current."""
    __tracebackhide__ = True
    try:
        await validate_session_authority(session, authority=grant.authority)
    except SessionRefusal:
        raise StreamEnded from None
    current = await _memberships(session, grant.authority.user_id)
    return StreamState(grant.family_ids & current, bool(current - grant.family_ids))


async def prune_sse_tickets(
    session: AsyncSession, *, now: datetime, limit: int = PRUNE_BATCH
) -> int:
    """Delete one bounded batch of tickets whose expiry is at least five minutes old.

    Consumed and unused rows are treated alike; validity never depends on this running.
    PostgreSQL skips rows another transaction holds. The caller commits.
    """
    batch = (
        select(SseTicket.id)
        .where(SseTicket.expires_at <= now - PRUNE_AFTER)
        .order_by(SseTicket.expires_at, SseTicket.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(
        delete(SseTicket)
        .where(SseTicket.id.in_(batch.scalar_subquery()))
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount) if isinstance(result, CursorResult) else 0
