"""What only real Postgres can prove about alerts: the partial unique index under a race."""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import RestoreGuardedSession
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditAction, AuditLog
from app.models.secops import SecopsAlert, SecopsMute
from app.services.secops.alerts import (
    Fire,
    TransitionFields,
    auto_resolve,
    promote_unmuted,
    record_fires,
    transition,
)
from app.services.secops.mutes import (
    bad_macs,
    create_mute,
    end_mute,
    expire_due,
    is_enforced,
)
from app.services.secops.rules import RULE_BY_ID

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean")]
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
RULE = RULE_BY_ID["ato.second_factor_burst"]


@pytest.fixture
def pg_url():
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")
    return url


@pytest_asyncio.fixture
async def engine(pg_url):
    built = create_async_engine(pg_url, pool_size=4)
    yield built
    await built.dispose()


@pytest.fixture
def factory(engine):
    return async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )


async def _blocked_on_a_lock(factory, statement="INSERT INTO secops_alerts%") -> bool:
    async with factory() as probe:
        waiting = await probe.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                "AND query ILIKE :statement"
            ),
            {"statement": statement},
        )
    return bool(waiting)


async def test_partial_unique_index_serialises_concurrent_fires(factory):
    fire = Fire(
        rule_id=RULE.id,
        entity_type=RULE.entity_type,
        entity_key=str(uuid4()),
        observed=5,
        evidence_until=NOW,
    )

    async with factory() as first, factory() as second:
        assert await record_fires(first, RULE, [fire], NOW) == 1

        # The second session cannot see the uncommitted row, so it must reach the INSERT and wait.
        newer = replace(fire, evidence_until=NOW + timedelta(seconds=1))
        racer = asyncio.create_task(record_fires(second, RULE, [newer], NOW))
        async with asyncio.timeout(10):
            while not await _blocked_on_a_lock(factory):
                await asyncio.sleep(0.02)

        await first.commit()
        assert await racer == 1
        await second.commit()

    async with factory() as reader:
        total = await reader.scalar(select(func.count()).select_from(SecopsAlert))
        row = await reader.scalar(select(SecopsAlert))

    assert total == 1
    assert row.occurrences == 2


async def test_a_mute_mac_survives_timestamptz(factory):
    """Asyncpg hands back its own UTC, so a MAC over a non-canonical time would stop verifying."""
    async with factory() as session:
        row = await create_mute(
            session,
            mute_id=uuid4(),
            rule_id=RULE.id,
            entity_type=None,
            entity_key=None,
            days=1,
            reason="known_test",
            admin_id=uuid4(),
            now=NOW.replace(microsecond=123456),
        )
        await session.commit()
        mute_id = row.id

    async with factory() as reader:
        stored = await reader.get(SecopsMute, mute_id)
        assert stored is not None and is_enforced(stored)
        assert await bad_macs(reader) == 0


async def test_a_lifted_mute_mac_survives_timestamptz(factory):
    async with factory() as session:
        row = await create_mute(
            session,
            mute_id=uuid4(),
            rule_id=RULE.id,
            entity_type=None,
            entity_key=None,
            days=1,
            reason="known_test",
            admin_id=uuid4(),
            now=NOW,
        )
        await end_mute(session, row.id, reason="lifted", now=NOW.replace(microsecond=123456))
        await session.commit()

    async with factory() as reader:
        assert await bad_macs(reader) == 0
        await reader.execute(text("UPDATE secops_mutes SET ended_at = NULL, end_reason = NULL"))
        assert await bad_macs(reader) == 1


async def test_a_reopen_beside_a_newer_fire_answers_409_on_postgres(factory):
    """The partial unique index refuses the reopen inside its savepoint, and the session lives on
    to run the sweeps. One session: this proves no lock."""
    fire = Fire(
        rule_id=RULE.id,
        entity_type=RULE.entity_type,
        entity_key=str(uuid4()),
        observed=5,
        evidence_until=NOW,
    )
    later = NOW + timedelta(minutes=1)

    async with factory() as session:
        await record_fires(session, RULE, [fire], NOW)
        await session.commit()
        closed = await session.scalar(select(SecopsAlert))
        await transition(
            session,
            closed,
            action="resolve",
            actor_admin_id=uuid4(),
            fields=TransitionFields(disposition="benign"),
            now=NOW,
        )
        await session.commit()

        await record_fires(session, RULE, [replace(fire, evidence_until=later)], later)
        await session.commit()

        with pytest.raises(HTTPException) as caught:
            await transition(
                session,
                closed,
                action="reopen",
                actor_admin_id=uuid4(),
                fields=TransitionFields(),
                now=later,
            )
        assert caught.value.detail == "invalid_transition"
        await session.rollback()

        assert await auto_resolve(session, later) == 0
        assert await promote_unmuted(session, later) == 0
        assert await expire_due(session, later) == 0
        await session.commit()

    async with factory() as reader:
        states = sorted((await reader.scalars(select(SecopsAlert.state))).all())

    assert states == ["open", "resolved"]


async def test_racing_mute_ends_land_once(factory):
    """The second end waits on the first's row lock, then finds no live mute to end."""
    async with factory() as session:
        mute_id = (
            await create_mute(
                session,
                mute_id=uuid4(),
                rule_id=RULE.id,
                entity_type=None,
                entity_key=None,
                days=1,
                reason="known_test",
                admin_id=uuid4(),
                now=NOW,
            )
        ).id
        await session.commit()

    async def end(session) -> None:
        await end_mute(session, mute_id, reason="lifted", now=NOW, admin_id=uuid4())
        await session.commit()

    async with factory() as first, factory() as second:
        await end_mute(first, mute_id, reason="lifted", now=NOW, admin_id=uuid4())
        await first.flush()
        racing = asyncio.create_task(end(second))
        async with asyncio.timeout(10):
            while not await _blocked_on_a_lock(factory, "%secops_mutes%"):
                assert not racing.done(), "the second end finished instead of waiting"
                await asyncio.sleep(0.02)
            await first.commit()
            with pytest.raises(HTTPException) as refused:
                await racing

    assert (refused.value.status_code, refused.value.detail) == (404, "mute_not_found")
    async with factory() as reader:
        ends = await reader.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == AuditAction.secops_mute_end, AuditLog.resource == str(mute_id)
            )
        )
    assert ends == 1


async def test_mute_sweeps_and_promotion_run_on_postgres(factory):
    """Every branch that only a row can reach: the creator lookup, the mute read, the promotion."""
    creator = AdminUser(
        email=f"{uuid4()}@example.invalid",
        password_hash="x",
        display_name="Operator",
        role=AdminRole.super_admin,
    )
    fire = Fire(
        rule_id=RULE.id,
        entity_type=RULE.entity_type,
        entity_key=str(uuid4()),
        observed=5,
        evidence_until=NOW,
    )

    async with factory() as session:
        session.add(creator)
        await session.flush()

        async def mute(days, *, admin_id=creator.id, entity_key=None):
            return await create_mute(
                session,
                mute_id=uuid4(),
                rule_id=RULE.id,
                entity_type=RULE.entity_type if entity_key else None,
                entity_key=entity_key,
                days=days,
                reason="known_test",
                admin_id=admin_id,
                now=NOW,
            )

        await mute(1)
        kept = await mute(7, entity_key=str(uuid4()))
        orphaned = await mute(7, entity_key=str(uuid4()), admin_id=uuid4())
        await session.commit()

        assert await record_fires(session, RULE, [fire], NOW) == 1
        assert await promote_unmuted(session, NOW) == 0
        await session.commit()

        after = NOW + timedelta(days=1)
        last_muted = after - timedelta(minutes=1)
        await record_fires(session, RULE, [replace(fire, evidence_until=last_muted)], last_muted)
        assert await expire_due(session, after) == 2
        assert await promote_unmuted(session, after) == 1
        await session.commit()

    async with factory() as reader:
        row = await reader.scalar(select(SecopsAlert))
        ended = dict((await reader.execute(select(SecopsMute.id, SecopsMute.end_reason))).all())

    assert (row.state, row.notify_state, row.occurrences) == ("open", "pending", 2)
    assert ended.pop(kept.id) is None
    assert ended.pop(orphaned.id) == "creator_removed"
    assert list(ended.values()) == ["expired"]


async def test_many_racing_sessions_leave_one_row(factory):
    fire = Fire(
        rule_id=RULE.id,
        entity_type=RULE.entity_type,
        entity_key=str(uuid4()),
        observed=5,
        evidence_until=NOW,
    )

    async def fires_once() -> int:
        async with factory() as session:
            landed = await record_fires(session, RULE, [fire], NOW)
            await session.commit()
            return landed

    assert await asyncio.gather(*(fires_once() for _ in range(4))) == [1, 1, 1, 1]

    async with factory() as reader:
        rows = (await reader.scalars(select(SecopsAlert))).all()

    assert len(rows) == 1
    # Four replicas rescanning one event saw one fire, so fires_30d reads one.
    assert rows[0].occurrences == 1


async def test_two_stale_drawers_merge_their_recorded_lists(factory):
    """Both loaded the alert before either wrote; the second write must keep the first's record."""
    fire = Fire(
        rule_id=RULE.id,
        entity_type=RULE.entity_type,
        entity_key=str(uuid4()),
        observed=5,
        evidence_until=NOW,
    )
    async with factory() as session:
        await record_fires(session, RULE, [fire], NOW)
        await session.commit()

    async with factory() as first, factory() as second:
        mine = await first.scalar(select(SecopsAlert))
        theirs = await second.scalar(select(SecopsAlert))
        await transition(
            first,
            mine,
            action="acknowledge",
            actor_admin_id=uuid4(),
            fields=TransitionFields(
                actions_taken=["blocked_network"], checks_performed=["reviewed_signins"]
            ),
            now=NOW,
        )

        closing = asyncio.create_task(
            transition(
                second,
                theirs,
                action="resolve",
                actor_admin_id=uuid4(),
                fields=TransitionFields(
                    disposition="contained",
                    actions_taken=["contacted_user"],
                    checks_performed=["reviewed_audit"],
                ),
                now=NOW,
            )
        )
        async with asyncio.timeout(10):
            while not await _blocked_on_a_lock(factory, "SELECT%secops_alerts%FOR UPDATE%"):
                await asyncio.sleep(0.02)
        await first.commit()
        await closing
        await second.commit()

    async with factory() as reader:
        row = await reader.scalar(select(SecopsAlert))

    assert row.state == "resolved"
    assert row.actions_taken == ["blocked_network", "contacted_user"]
    assert row.checks_performed == ["reviewed_audit", "reviewed_signins"]
