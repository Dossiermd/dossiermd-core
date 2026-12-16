"""Test-only SSE ticket fixtures over ``tests.session_cases``. No production bypass.

``sse_case(harness, monkeypatch)`` works on the SQLite ``LocalHarness`` (host feedback)
and on ``pg_race`` (the accepted proof). It points the session policy at the case's
namespace and pins the common UTC clock (``sessions.utc_now``) to ``.now``; ``.at()``
moves it. Every helper uses its own fresh session unless a participant is passed.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from app.models import AuthSession, SseTicket
from app.services import sessions as core
from app.services import sse_tickets as tickets
from tests.session_cases import SessionCase, detached, point_policy_at_case, session_case

# Fixed ticket clock (plan: Test conventions). Inside the case session's 30-day idle window.
TICKET_NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)


@dataclass
class SseCase:
    core: SessionCase
    harness: object
    monkeypatch: object
    now: datetime

    def at(self, instant: datetime) -> None:
        self.now = instant
        self.monkeypatch.setattr(core, "utc_now", lambda: instant)

    async def authority(self) -> core.SessionAuthority:
        async with self.harness.observer() as session:
            row = await session.get(AuthSession, self.core.initial.session_id)
            return core.session_authority(row)

    async def issue(self, *, session=None) -> tickets.IssuedTicket:
        __tracebackhide__ = True
        authority = await self.authority()
        if session is not None:
            issued = await tickets.issue_ticket(session, authority=authority)
            await session.commit()
            return issued
        async with self.harness.observer() as own:
            issued = await tickets.issue_ticket(own, authority=authority)
            await own.commit()
            return issued

    async def consume(self, raw, *, session=None, device_header=None) -> tickets.StreamGrant:
        """Commit on success, roll back on any failure."""
        __tracebackhide__ = True

        async def run(target):
            try:
                grant = await tickets.consume_ticket(
                    target, presented=raw, device_header=device_header
                )
                await target.commit()
                return grant
            except BaseException:
                await target.rollback()
                raise

        if session is not None:
            return await run(session)
        async with self.harness.observer() as own:
            return await run(own)

    async def scope(self, grant) -> tickets.StreamState:
        async with self.harness.observer() as session:
            return await tickets.current_stream_scope(session, grant=grant)

    async def row(self, raw) -> SseTicket | None:
        __tracebackhide__ = True
        digest = tickets.hash_ticket(raw)
        async with self.harness.observer() as session:
            row = await session.scalar(select(SseTicket).where(SseTicket.secret_hash == digest))
            return detached(session, row)

    async def rows(self) -> list[SseTicket]:
        async with self.harness.observer() as session:
            found = (
                await session.scalars(
                    select(SseTicket)
                    .where(SseTicket.user_id == self.core.user_id)
                    .order_by(SseTicket.issued_at, SseTicket.id)
                )
            ).all()
            return [detached(session, row) for row in found]


@asynccontextmanager
async def sse_case(harness, monkeypatch, *, transport="native"):
    __tracebackhide__ = True
    point_policy_at_case(monkeypatch)
    async with session_case(harness, transport=transport) as c:
        case = SseCase(c, harness, monkeypatch, TICKET_NOW)
        case.at(TICKET_NOW)
        # Tickets cascade with the case's login, session and device on teardown.
        yield case
