"""Read budgets proven on real PostgreSQL (``pg_race``: own backends, real locks)."""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.pg_race


async def _timeout(session) -> str:
    return str(await session.scalar(text("SHOW statement_timeout")))


async def test_catalogue_statement_timeout_releases_savepoint_and_pool(pg_race):
    from app.services.catalogue_budget import CatalogueBusy
    from app.services.nutrition import search_catalog

    family_id = uuid.uuid4()
    async with pg_race.participant("holder") as a, pg_race.participant("searcher") as b:
        await a.session.execute(text("LOCK TABLE food_catalog_items IN ACCESS EXCLUSIVE MODE"))
        prior = await _timeout(b.session)
        started = time.monotonic()

        async def search():
            with pytest.raises(CatalogueBusy):
                await search_catalog(b.session, family_id, "milk")
            return time.monotonic() - started

        async def watch():
            await pg_race.assert_blocked(b.pid, a.pid)

        elapsed, _ = await pg_race.run(search, watch)
        assert 1.5 <= elapsed < 5
        # The pooled transaction is still usable and its timeout is the caller's again.
        assert await b.session.scalar(text("SELECT 1")) == 1
        assert await _timeout(b.session) == prior
        await a.session.rollback()
        # Success restores it too.
        await search_catalog(b.session, family_id, "milk")
        assert await _timeout(b.session) == prior


async def test_catalogue_short_query_uses_only_bounded_candidates(pg_race):
    from app.services.nutrition import search_catalog

    async with pg_race.participant("searcher") as b:
        prior = await _timeout(b.session)
        rows = await search_catalog(b.session, uuid.uuid4(), "mi")
        assert all(item.source == "seed" for item, _ in rows)
        assert await _timeout(b.session) == prior


async def test_catalogue_cancellation_leaves_the_pool_usable(pg_race):
    from app.services.nutrition import search_catalog

    async with pg_race.participant("holder") as a:
        await a.session.execute(text("LOCK TABLE food_catalog_items IN ACCESS EXCLUSIVE MODE"))
        async with pg_race.participant("searcher") as b:
            task = asyncio.create_task(search_catalog(b.session, uuid.uuid4(), "milk"))
            await pg_race.assert_blocked(b.pid, a.pid)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        await a.session.rollback()
    async with pg_race.participant("after") as c:
        assert await c.session.scalar(text("SELECT 1")) == 1


async def test_exercise_search_ranks_the_best_match_first(pg_race):
    from tests.exercise_search_cases import assert_exercise_search_ranking

    async with pg_race.participant("searcher") as a:
        await assert_exercise_search_ranking(a.session)
        await a.session.rollback()


async def _family_with_member(session):
    from app.models.family import Family, FamilyMember

    family = Family(id=uuid.uuid4(), name="D2")
    member = FamilyMember(id=uuid.uuid4(), family_id=family.id, display_name="Kid")
    session.add(family)
    await session.flush()
    session.add(member)
    await session.flush()
    return family.id, member.id


def _log(family_id, member_id, at, log_id=None):
    from app.models.newborn import NewbornLog

    return NewbornLog(
        id=log_id or uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        kind="feed",
        started_at=at,
        payload_ciphertext=b"opaque",
    )


async def test_history_keyset_concurrent_inserts(pg_race):
    """B walks a tied-date history while A commits rows above and below B's cursor: every
    pre-existing row appears exactly once, nothing repeats and order stays strict."""
    import datetime

    from app.models.newborn import NewbornLog
    from app.services.history_pages import history_scope, read_history_page

    at = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    async with pg_race.observer() as seed:
        family_id, member_id = await _family_with_member(seed)
        existing = [_log(family_id, member_id, at) for _ in range(30)]
        seed.add_all(existing)
        await seed.commit()
    scope = history_scope("newborn-logs", family_id, member=None, start=None, end=None)

    async def page(session, cursor):
        return await read_history_page(
            session,
            model=NewbornLog,
            where=[NewbornLog.family_id == family_id],
            date_key=NewbornLog.started_at,
            date_kind="datetime",
            scope=scope,
            limit=10,
            cursor=cursor,
        )

    async with pg_race.participant("reader") as b, pg_race.participant("writer") as a:
        first = await page(b.session, None)
        seen = [row.id for row in first.items]
        keys = [(row.started_at, row.id) for row in first.items]
        await b.session.rollback()  # each page is its own read transaction
        boundary = seen[-1]
        above = uuid.UUID(int=boundary.int + 1) if boundary.int < 2**128 - 1 else uuid.uuid4()
        below = uuid.UUID(int=boundary.int - 1)
        a.session.add_all(
            [
                _log(family_id, member_id, at, above),
                _log(family_id, member_id, at, below),
                _log(family_id, member_id, at + datetime.timedelta(hours=1)),
                _log(family_id, member_id, at - datetime.timedelta(hours=1)),
            ]
        )
        await a.session.commit()
        async with pg_race.observer() as third:
            from sqlalchemy import func, select

            count = await third.scalar(
                select(func.count()).where(NewbornLog.family_id == family_id)
            )
            assert count == 34
        cursor = first.next_cursor
        while cursor:
            nxt = await page(b.session, cursor)
            seen.extend(row.id for row in nxt.items)
            keys.extend((row.started_at, row.id) for row in nxt.items)
            cursor = nxt.next_cursor
            await b.session.rollback()
    assert len(seen) == len(set(seen))
    assert {row.id for row in existing} <= set(seen)
    assert above not in seen  # above the cursor: appears on a fresh first page instead
    assert keys == sorted(keys, reverse=True)


async def test_history_query_uses_the_history_index(pg_race):
    from sqlalchemy import text as sql

    async with pg_race.observer() as session:
        await session.execute(sql("SET LOCAL enable_seqscan = off"))
        await session.execute(sql("SET LOCAL enable_sort = off"))
        plan = "\n".join(
            row[0]
            for row in await session.execute(
                sql(
                    "EXPLAIN SELECT id, started_at FROM newborn_logs "
                    "WHERE family_id = :f ORDER BY started_at DESC, id DESC LIMIT 101"
                ),
                {"f": uuid.uuid4()},
            )
        )
    assert "ix_newborn_logs_history" in plan
    assert "OFFSET" not in plan.upper()


async def _seed_reminders(pg_race, n: int):
    from tests.read_budget_cases import reminder_event, reminder_family

    async with pg_race.observer() as seed:
        family_id, living, _ = await reminder_family(seed)
        events = [reminder_event(family_id, living) for _ in range(n)]
        seed.add_all(events)
        await seed.commit()
    return family_id, {e.id for e in events}


async def _notified(pg_race, family_id):
    from sqlalchemy import select

    from app.models.schedule import Notification

    async with pg_race.observer() as third:
        return list(
            (
                await third.execute(
                    select(Notification.event_id).where(Notification.family_id == family_id)
                )
            ).scalars()
        )


async def _batch(session, family_id, phase="generate"):
    from app.security.principal import Principal
    from app.services.schedule import process_reminder_batch
    from tests.read_budget_cases import D2_NOW, D2_TODAY

    return await process_reminder_batch(
        session, family_id, D2_TODAY, Principal.worker("reminders"), now=D2_NOW, phase=phase
    )


async def test_reminder_checkpoint_rollback_then_restart(pg_race):
    from app.models.schedule import ReminderWorkCursor

    family_id, expected = await _seed_reminders(pg_race, 1_201)
    async with pg_race.participant("worker") as w:
        first = await _batch(w.session, family_id)
        assert first.processed == 500 and first.generated_ids
        await w.session.rollback()  # the crash before commit
        assert await _notified(pg_race, family_id) == []
        async with pg_race.observer() as third:
            assert await third.get(ReminderWorkCursor, (family_id, "generate")) is None
        for _ in range(5):  # restart: the production batch function, committed per batch
            batch = await _batch(w.session, family_id)
            await w.session.commit()
            if not batch.may_have_more and not batch.generated_ids:
                break
    notified = await _notified(pg_race, family_id)
    assert len(notified) == len(set(notified)) == 1_201
    assert set(notified) == expected


async def test_two_reminder_workers_do_not_duplicate(pg_race):
    family_id, expected = await _seed_reminders(pg_race, 1_201)
    async with pg_race.participant("a") as a, pg_race.participant("b") as b:

        async def drain(p):
            for _ in range(8):
                batch = await _batch(p.session, family_id)
                await p.session.commit()
                if not batch.may_have_more and not batch.generated_ids:
                    return

        await pg_race.run(lambda: drain(a), lambda: drain(b))
    notified = await _notified(pg_race, family_id)
    assert len(notified) == len(set(notified)) == 1_201
    assert set(notified) == expected


async def test_concurrent_cursor_creation_makes_one_row(pg_race):
    from sqlalchemy import func, select

    from app.models.schedule import ReminderWorkCursor

    family_id, _ = await _seed_reminders(pg_race, 3)
    async with pg_race.participant("a") as a, pg_race.participant("b") as b:
        await _batch(a.session, family_id)  # A holds the new cursor row, uncommitted

        async def second():
            batch = await _batch(b.session, family_id)
            await b.session.commit()
            return batch

        async def release():
            await pg_race.assert_blocked(b.pid, a.pid)
            await a.session.commit()

        await pg_race.run(second, release)
    async with pg_race.observer() as third:
        rows = await third.scalar(
            select(func.count()).where(ReminderWorkCursor.family_id == family_id)
        )
    assert rows == 1
    assert len(await _notified(pg_race, family_id)) == 3


async def test_busy_family_does_not_starve_another(pg_race, monkeypatch):
    """Family A's crypto lock is held elsewhere; the tick still finishes family B."""
    from app.security.locks import acquire_family_crypto_lock
    from app.worker import main as worker
    from tests.read_budget_cases import D2_NOW, D2_TODAY

    busy, _ = await _seed_reminders(pg_race, 2)
    other, other_expected = await _seed_reminders(pg_race, 2)
    from sqlalchemy.ext.asyncio import async_sessionmaker

    monkeypatch.setattr(
        worker, "SessionLocal", async_sessionmaker(pg_race.engine, expire_on_commit=False)
    )
    async with pg_race.participant("holder") as h:
        await acquire_family_crypto_lock(h.session, busy, blocking=True)
        deferred = await worker._reminder_family_tick({}, busy, D2_TODAY, D2_NOW, False)
        assert deferred is None  # contended: retried after the rest of the batch
        created = await worker._reminder_family_tick({}, other, D2_TODAY, D2_NOW, False)
        assert created == 2
        await h.session.rollback()
    assert set(await _notified(pg_race, other)) == other_expected
    assert await _notified(pg_race, busy) == []


async def test_reminder_discovery_session_is_not_idle_in_transaction(pg_race, monkeypatch):
    """The tick's discovery session ends its read transaction before working each batch."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.worker import main as worker
    from tests.read_budget_cases import D2_NOW

    family_id, _ = await _seed_reminders(pg_race, 2)
    monkeypatch.setattr(
        worker, "SessionLocal", async_sessionmaker(pg_race.engine, expire_on_commit=False)
    )
    monkeypatch.setattr(worker, "_now", lambda: D2_NOW)
    seen: list[int] = []
    real = worker._reminder_family_tick

    async def spy(ctx, fid, today, now, retry):
        async with pg_race.observer() as probe:
            seen.append(
                int(
                    await probe.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE datname = "
                            "current_database() AND pid <> pg_backend_pid() "
                            "AND state = 'idle in transaction'"
                        )
                    )
                )
            )
        return await real(ctx, fid, today, now, retry)

    monkeypatch.setattr(worker, "_reminder_family_tick", spy)
    assert await worker.tick_reminders({}) >= 2
    assert seen and max(seen) == 0
    assert len(await _notified(pg_race, family_id)) == 2
