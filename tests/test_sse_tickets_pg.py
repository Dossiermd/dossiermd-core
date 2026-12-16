"""Real-PostgreSQL ticket consumption, revocation and cleanup races.

Requires an explicit disposable ``DM_TEST_DATABASE_URL`` migrated to the worktree head:

    DM_TEST_DATABASE_URL=... python -m pytest -p no:cacheprovider -W ignore \
      tests/test_sse_tickets_pg.py

No time-based sleeps: participants pause on ``Checkpoint``s around their real commit, and
``pg_race.assert_blocked`` observes the real lock wait.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, text, update

from app.models import Family, Membership, SseTicket
from app.services import sessions as core
from app.services import sse_tickets as tickets
from tests.pg_races import is_account_row_lock
from tests.session_cases import request_id
from tests.sse_cases import TICKET_NOW, sse_case

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


def _hold_commit(monkeypatch, session, checkpoint):
    """Pause this participant's REAL commit (after its real UPDATE/locks) at a checkpoint."""
    real_commit = session.commit

    async def commit():
        await checkpoint.pause()
        await real_commit()

    monkeypatch.setattr(session, "commit", commit)


async def _lock_wait(pg_race, pid):
    async with pg_race.observer() as session:
        return (
            await session.execute(
                text("SELECT query, wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            )
        ).one()


async def test_ticket_consumes_once_and_never_extends_session(pg_race, monkeypatch):
    async with sse_case(pg_race, monkeypatch) as c:
        before = await c.core.read_session()
        issued = await c.issue()
        row = await c.row(issued.ticket)
        assert row.expires_at - row.issued_at == timedelta(seconds=60)
        assert row.consumed_at is None
        grant = await c.consume(issued.ticket)
        assert grant.authority.session_id == c.core.initial.session_id
        assert grant.family_ids == frozenset({c.core.family_id})
        with pytest.raises(tickets.TicketRefused):
            await c.consume(issued.ticket)
        after = await c.core.read_session()
        assert after.idle_expires_at == before.idle_expires_at
        assert after.absolute_expires_at == before.absolute_expires_at
        assert after.current_generation == before.current_generation


async def test_pg_window_is_exact_to_the_microsecond(pg_race, monkeypatch):
    async with sse_case(pg_race, monkeypatch) as c:
        fresh, stale = await c.issue(), await c.issue()
        c.at(TICKET_NOW + timedelta(seconds=59, microseconds=999999))
        await c.consume(fresh.ticket)
        c.at(TICKET_NOW + timedelta(seconds=60))
        with pytest.raises(tickets.TicketRefused):
            await c.consume(stale.ticket)
        assert (await c.row(stale.ticket)).consumed_at is None


@pytest.mark.parametrize("first", ["a", "b"])
async def test_two_consumers_have_one_committed_winner(pg_race, monkeypatch, first):
    async with sse_case(pg_race, monkeypatch) as c:
        issued = await c.issue()
        before = await c.core.read_session()
        second = "b" if first == "a" else "a"
        held = pg_race.checkpoint("consume-held")
        held.start.set()
        pids, outcomes = {}, {}

        async def contender(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                await participant.session.rollback()  # discard the PID lookup transaction
                if label == first:
                    _hold_commit(monkeypatch, participant.session, held)
                try:
                    outcomes[label] = await c.consume(issued.ticket, session=participant.session)
                except tickets.TicketRefused as refused:
                    outcomes[label] = refused

        async def waiter():
            await held.arrived.wait()
            await contender(second)

        async def coordinate():
            await held.arrived.wait()
            while second not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids[second], pids[first])
            query, wait_type = await _lock_wait(pg_race, pids[second])
            assert wait_type == "Lock" and is_account_row_lock(query)
            # The holder's UPDATE has run but is not committed: no observer sees it spent.
            assert (await c.row(issued.ticket)).consumed_at is None
            held.release.set()

        await pg_race.run(lambda: contender(first), waiter, coordinate)
        assert isinstance(outcomes[first], tickets.StreamGrant)
        assert isinstance(outcomes[second], tickets.TicketRefused)
        assert [row.consumed_at is not None for row in await c.rows()] == [True]
        after = await c.core.read_session()
        assert after.current_generation == before.current_generation
        assert after.idle_expires_at == before.idle_expires_at


async def test_conditional_update_alone_admits_one_winner(pg_race, monkeypatch):
    """The predicate itself is atomic: no account lock is hiding a racy UPDATE."""
    async with sse_case(pg_race, monkeypatch) as c:
        issued = await c.issue()
        digest = tickets.hash_ticket(issued.ticket)
        row = await c.row(issued.ticket)
        now = TICKET_NOW + timedelta(seconds=1)

        def statement():
            return (
                update(SseTicket)
                .where(
                    SseTicket.id == row.id,
                    SseTicket.secret_hash == digest,
                    SseTicket.scope == "events:read",
                    SseTicket.consumed_at.is_(None),
                    SseTicket.expires_at > now,
                )
                .values(consumed_at=now)
                .returning(SseTicket.id)
            )

        held = pg_race.checkpoint("update-held")
        held.start.set()
        pids, winners = {}, {}

        async def holder():
            async with pg_race.participant("holder") as p:
                pids["holder"] = p.pid
                await p.session.rollback()
                winners["holder"] = (await p.session.execute(statement())).scalar_one_or_none()
                await held.pause()
                await p.session.commit()

        async def waiter():
            await held.arrived.wait()
            async with pg_race.participant("waiter") as p:
                pids["waiter"] = p.pid
                await p.session.rollback()
                winners["waiter"] = (await p.session.execute(statement())).scalar_one_or_none()
                await p.session.commit()

        async def coordinate():
            await held.arrived.wait()
            while "waiter" not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["waiter"], pids["holder"])
            held.release.set()

        await pg_race.run(holder, waiter, coordinate)
        assert winners["holder"] == row.id and winners["waiter"] is None


async def _revoke(c, session, mechanism):
    if mechanism == "session":
        await core.revoke_chain(
            session,
            session_id=c.core.initial.session_id,
            realm="user",
            principal_id=c.core.user_id,
            reason="logout",
            now=TICKET_NOW,
        )
    elif mechanism == "device":
        await core.revoke_device_chains(
            session,
            user_id=c.core.user_id,
            device_id=c.core.device_id,
            now=TICKET_NOW,
            reason="fixture_revoke",
        )
        await session.commit()
    elif mechanism == "account":
        await core.revoke_all(session, user_id=c.core.user_id, now=TICKET_NOW, reason="reset")
        await session.commit()
    else:
        from app.services.browser_sessions import logout_context

        await logout_context(
            session,
            secret=c.core.browser.secret,
            realm="user",
            context_id=c.core.browser.context_id,
            target_epoch=0,
            operation_id=request_id(9),
            now=TICKET_NOW,
        )


@pytest.mark.parametrize("mechanism", ["session", "device", "account", "context"])
@pytest.mark.parametrize("order", ["revoke_first", "consume_first"])
async def test_consume_and_revoke_serialize_on_shared_authority(
    pg_race, monkeypatch, mechanism, order
):
    transport = "browser" if mechanism == "context" else "native"
    async with sse_case(pg_race, monkeypatch, transport=transport) as c:
        issued = await c.issue()
        first, second = ("revoke", "consume") if order == "revoke_first" else ("consume", "revoke")
        held = pg_race.checkpoint("authority-held")
        held.start.set()
        pids, outcome = {}, {}

        async def run(label):
            async with pg_race.participant(label) as participant:
                pids[label] = participant.pid
                await participant.session.rollback()
                if label == first:
                    _hold_commit(monkeypatch, participant.session, held)
                if label == "revoke":
                    await _revoke(c, participant.session, mechanism)
                else:
                    try:
                        outcome["grant"] = await c.consume(
                            issued.ticket, session=participant.session
                        )
                    except tickets.TicketRefused as refused:
                        outcome["grant"] = refused

        async def waiter():
            await held.arrived.wait()
            await run(second)

        async def coordinate():
            await held.arrived.wait()
            while second not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids[second], pids[first])
            held.release.set()

        await pg_race.run(lambda: run(first), waiter, coordinate)
        if order == "revoke_first":
            assert isinstance(outcome["grant"], tickets.TicketRefused)
            assert (await c.row(issued.ticket)).consumed_at is None
        else:
            # Admitted before the revocation committed: the next shared check ends it.
            assert isinstance(outcome["grant"], tickets.StreamGrant)
            with pytest.raises(tickets.StreamEnded):
                await c.scope(outcome["grant"])


async def test_blocked_consumer_is_judged_after_its_wait(pg_race, monkeypatch):
    """A waiter whose 60 seconds elapse while it waits for the account lock is refused."""
    async with sse_case(pg_race, monkeypatch) as c:
        blocker, late = await c.issue(), await c.issue()
        held = pg_race.checkpoint("blocker-held")
        held.start.set()
        pids, outcome = {}, {}

        async def holder():
            async with pg_race.participant("holder") as participant:
                pids["holder"] = participant.pid
                await participant.session.rollback()
                _hold_commit(monkeypatch, participant.session, held)
                await c.consume(blocker.ticket, session=participant.session)

        async def waiter():
            await held.arrived.wait()
            async with pg_race.participant("waiter") as participant:
                pids["waiter"] = participant.pid
                await participant.session.rollback()
                try:
                    outcome["late"] = await c.consume(late.ticket, session=participant.session)
                except tickets.TicketRefused as refused:
                    outcome["late"] = refused

        async def coordinate():
            await held.arrived.wait()
            while "waiter" not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["waiter"], pids["holder"])
            c.at(TICKET_NOW + timedelta(seconds=60))  # the waiter's ticket expires mid-wait
            held.release.set()

        await pg_race.run(holder, waiter, coordinate)
        assert isinstance(outcome["late"], tickets.TicketRefused)
        assert (await c.row(late.ticket)).consumed_at is None
        assert (await c.row(blocker.ticket)).consumed_at is not None


async def test_membership_changes_narrow_but_never_widen(pg_race, monkeypatch):
    async with sse_case(pg_race, monkeypatch) as c:
        second = uuid4()
        async with pg_race.observer() as session:
            session.add(Family(id=second, name="Synthetic second family"))
            await session.flush()
            session.add(Membership(user_id=c.core.user_id, family_id=second))
            await session.commit()
        try:
            issued = await c.issue()

            async def remove(family_id):
                async with pg_race.observer() as session:
                    await session.execute(
                        delete(Membership).where(
                            Membership.user_id == c.core.user_id,
                            Membership.family_id == family_id,
                        )
                    )
                    await session.commit()

            await remove(second)  # between issue and consume
            grant = await c.consume(issued.ticket)
            assert grant.family_ids == frozenset({c.core.family_id})
            assert await c.scope(grant) == tickets.StreamState(frozenset({c.core.family_id}), False)
            async with pg_race.observer() as session:
                session.add(Membership(user_id=c.core.user_id, family_id=second))
                await session.commit()
            state = await c.scope(grant)
            assert state.family_ids == frozenset({c.core.family_id}) and state.added
            await remove(c.core.family_id)  # between two scope checks
            assert (await c.scope(grant)).family_ids == frozenset()
        finally:
            async with pg_race.observer() as session:
                await session.execute(delete(Family).where(Family.id == second))
                await session.commit()


async def test_prune_skips_a_ticket_being_consumed_without_deadlock(pg_race, monkeypatch):
    async with sse_case(pg_race, monkeypatch) as c:
        busy, idle = await c.issue(), await c.issue()
        expired_at = TICKET_NOW + timedelta(seconds=60, minutes=5)
        held = pg_race.checkpoint("consume-held")
        held.start.set()
        pruned = {}

        async def consumer():
            async with pg_race.participant("consume") as participant:
                await participant.session.rollback()
                _hold_commit(monkeypatch, participant.session, held)
                await c.consume(busy.ticket, session=participant.session)

        async def pruner():
            await held.arrived.wait()
            async with pg_race.participant("prune") as participant:
                await participant.session.rollback()
                pruned["count"] = await tickets.prune_sse_tickets(
                    participant.session, now=expired_at
                )
                await participant.session.commit()
            held.release.set()

        await pg_race.run(consumer, pruner)
        # The row the consumer held was skipped, not waited on; the other was deleted.
        assert pruned["count"] == 1
        assert await c.row(idle.ticket) is None
        assert (await c.row(busy.ticket)).consumed_at is not None
        async with pg_race.observer() as session:
            assert await tickets.prune_sse_tickets(session, now=expired_at) == 1
            await session.commit()
        assert await c.rows() == []


async def test_raw_ticket_never_reaches_rendered_sql(pg_race, monkeypatch):
    from sqlalchemy import event

    statements = []

    def capture(_conn, _cursor, statement, parameters, _ctx, _many):
        statements.append(f"{statement} {parameters!r}")

    event.listen(pg_race.engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with sse_case(pg_race, monkeypatch) as c:
            issued = await c.issue()
            await c.consume(issued.ticket)
    finally:
        event.remove(pg_race.engine.sync_engine, "before_cursor_execute", capture)
    leaked = any(issued.ticket in line for line in statements)
    assert not leaked, "raw SSE ticket reached a database statement"
    assert any(tickets.hash_ticket(issued.ticket) in line for line in statements)
