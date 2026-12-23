"""Network blocks: short-lived, MACed, enforced from memory.

A refusal is a JSON 503, never a 401 or 403. Every client reads DossierMD's own JSON 401/403 on
refresh as the server ending the session, and on a phone that wipes the offline vault and the
unsent queue of every patient behind the network.

The MAC covers what a block enforces, so an edited row refuses nobody and reads as tamper. Lifting
a block re-MACs it over its lift time, so clearing `lifted_at` by SQL alone fails the MAC and reads
as tamper. That stops a write-only edit, not a replay of a `mac` read before the lift. A block ended
by SQL reads clean, as a DELETE or a `key_id` edit does: a row cannot show that it stopped refusing,
and the secops tables themselves are out of the MAC's reach.

A row whose MAC already failed keeps that MAC when lifted, because a new one would hide the tamper,
and a row under an older key is left as it is, since no current MAC can vouch for it. That row only
outlived a secret rotation: it is no longer enforced, and it is not tamper either. It still verifies
in its active form if the secret is rolled back, so a lifted row passes on either form.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import db
from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.secops import SecopsBlock
from app.services.ratelimit import client_identity
from app.services.secops import pseudonym
from app.services.secops.actors import Actor
from app.services.secops.constants import BLOCK_DURATIONS, BLOCK_RETRY_AFTER_MAX_S
from app.services.secops.mutes import as_utc

BLOCK_MESSAGE = "This network is temporarily blocked. Try again later."
_EXEMPT_PATHS = frozenset({"/health", "/healthz", "/health/ready", "/readyz", "/auth/logout"})
_EXEMPT_PREFIXES = ("/admin/", "/webhooks/")


class _Active(NamedTuple):
    network: dict[bytes, datetime]
    coarse: dict[bytes, datetime]


# A refresh publishes a whole new set, so readers need no lock.
_ACTIVE = _Active({}, {})


def _fields(row: SecopsBlock) -> tuple[str, ...]:
    return (
        str(row.id),
        row.level,
        row.network_hash.hex(),
        as_utc(row.created_at).isoformat(),
        as_utc(row.expires_at).isoformat(),
    )


def _payload(row: SecopsBlock) -> bytes:
    return b"block|" + "|".join(_fields(row)).encode()


def _lifted_payload(row: SecopsBlock, lifted_at: datetime) -> bytes:
    fields = (*_fields(row), as_utc(lifted_at).isoformat())
    return b"block-lifted|" + "|".join(fields).encode()


def is_enforced(row: SecopsBlock) -> bool:
    return row.key_id == pseudonym.key_id() and pseudonym.verify_mac(_payload(row), row.mac)


def _verifies(row: SecopsBlock) -> bool:
    if pseudonym.verify_mac(_payload(row), row.mac):
        return True
    return row.lifted_at is not None and pseudonym.verify_mac(
        _lifted_payload(row, row.lifted_at), row.mac
    )


async def bad_macs(session: AsyncSession) -> int:
    rows = await session.scalars(
        select(SecopsBlock)
        .where(SecopsBlock.key_id == pseudonym.key_id())
        .execution_options(populate_existing=True)
    )
    return sum(not _verifies(row) for row in rows)


async def _serialise_creates(session: AsyncSession, level: str, network_hash: bytes) -> None:
    """Two live rows would let a lift report success with the block still on. Liveness turns on the
    clock, which a partial unique index cannot read, so racing creates wait here until commit."""
    bind = session.bind
    if bind is not None and bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"dm_secops_block:{level}:{network_hash.hex()}"},
        )


async def create_block(
    session: AsyncSession,
    *,
    level: str,
    network_hash: bytes,
    duration: str,
    actor: Actor,
    alert_id: UUID | None,
    now: datetime,
) -> SecopsBlock:
    """`network_hash` must be a hash of this `level`: each level is keyed under its own context, so
    a key from the other level makes a live row that no request ever matches."""
    if duration not in BLOCK_DURATIONS:
        raise ValueError(f"unknown block duration: {duration}")

    await _serialise_creates(session, level, network_hash)
    live = await session.scalars(
        select(SecopsBlock)
        .where(
            SecopsBlock.level == level,
            SecopsBlock.network_hash == network_hash,
            SecopsBlock.lifted_at.is_(None),
            SecopsBlock.expires_at > now,
        )
        .execution_options(populate_existing=True)
    )
    # A row that fails its MAC refuses nobody, so it must not stop a real block replacing it.
    if any(is_enforced(row) for row in live):
        raise HTTPException(HTTPStatus.CONFLICT, "block_active")

    row = SecopsBlock(
        id=uuid4(),
        level=level,
        network_hash=network_hash,
        alert_id=alert_id,
        created_by_admin_id=actor.admin_id,
        created_at=now,
        expires_at=now + timedelta(seconds=BLOCK_DURATIONS[duration]),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(_payload(row))
    session.add(row)
    await record_audit(
        session,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        action=AuditAction.secops_block_create,
        resource=str(row.id),
        reason=f"{level}_{duration}",
    )
    return row


async def lift_block(
    session: AsyncSession, block_id: UUID, *, actor: Actor, now: datetime
) -> SecopsBlock:
    row = await session.scalar(
        select(SecopsBlock)
        .where(SecopsBlock.id == block_id, SecopsBlock.lifted_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "block_not_found")
    vouched = is_enforced(row)
    row.lifted_at = now
    if vouched:
        row.mac = pseudonym.mac(_lifted_payload(row, now))
    await record_audit(
        session,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        action=AuditAction.secops_block_lift,
        resource=str(row.id),
        reason="lifted",
    )
    return row


async def list_blocks(
    session: AsyncSession, *, now: datetime, limit: int = 200
) -> list[SecopsBlock]:
    """Live rows, enforced or not: the console has to show one a rotation stopped enforcing."""
    rows = await session.scalars(
        select(SecopsBlock)
        .where(SecopsBlock.lifted_at.is_(None), SecopsBlock.expires_at > now)
        .order_by(SecopsBlock.created_at.desc(), SecopsBlock.id)
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def refresh_active() -> int:
    """Replace this process's set. A failed read raises and leaves the last good set in place."""
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(SecopsBlock).where(
                SecopsBlock.lifted_at.is_(None), SecopsBlock.expires_at > datetime.now(UTC)
            )
        )
        enforced = [row for row in rows if is_enforced(row)]

    fresh = _Active({}, {})
    for row in enforced:
        held = fresh.network if row.level == "network" else fresh.coarse
        expires_at = as_utc(row.expires_at)
        held[row.network_hash] = max(held.get(row.network_hash, expires_at), expires_at)

    global _ACTIVE
    _ACTIVE = fresh
    return len(enforced)


def clear_active() -> None:
    global _ACTIVE
    _ACTIVE = _Active({}, {})


def is_blocked(network: bytes | None, coarse: bytes | None, now: datetime) -> int | None:
    """Seconds until every block on this address has ended, or None when none applies."""
    active = _ACTIVE
    ends = (active.network.get(network or b""), active.coarse.get(coarse or b""))
    latest = max((end for end in ends if end is not None and end > now), default=None)
    return None if latest is None else math.ceil((latest - now).total_seconds())


def block_refusal(path: str, retry_after: int) -> JSONResponse:
    code = {"code": "network_blocked", "message": BLOCK_MESSAGE}
    body: dict[str, Any] = {"error": code} if path.startswith("/api/v1/") else {"detail": code}
    headers = {"Cache-Control": "no-store", "Retry-After": str(retry_after)}
    return JSONResponse(body, status_code=503, headers=headers)


def _exempt(path: str) -> bool:
    return path in _EXEMPT_PATHS or path.startswith(_EXEMPT_PREFIXES)


class NetworkBlockMiddleware:
    """Refuses a blocked verified network. It sits outside SecurityHeadersMiddleware, so it
    stamps the same baseline headers itself. With no blocks it does no work at all."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        active = _ACTIVE
        if (
            scope["type"] != "http"
            or not (active.network or active.coarse)
            or _exempt(scope["path"])
        ):
            await self.app(scope, receive, send)
            return

        identity = client_identity(Request(scope))
        left = None
        if identity.verified:
            network, coarse = pseudonym.network_keys(identity.ip)
            left = is_blocked(network, coarse, datetime.now(UTC))
        if left is None:
            await self.app(scope, receive, send)
            return

        from app.main import _stamp_security_headers

        scope.setdefault("state", {})["blocked"] = True  # not one of the server's errors
        response = block_refusal(scope["path"], min(left, BLOCK_RETRY_AFTER_MAX_S))
        _stamp_security_headers(response.headers, scope["path"], status_code=response.status_code)
        await response(scope, receive, send)
