"""What only real Postgres can prove about rediscovery: its plan, native enums and rowcounts."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsEvent, SecopsUnwrapHourly
from app.models.user import User
from app.services.secops.constants import REDISCOVERY_LOOKBACK_S
from app.services.secops.rediscovery import (
    _rediscovery_stmt,
    rediscover_audit,
    roll_up_unwraps,
    sweep_erased,
)

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean")]
# A year past the real clock: rediscovery reads every audit row from its cutoff on, with no upper
# bound, and other tests on a shared lane commit rows at the real time. A fixed past date put
# those inside the window once the calendar passed it (CI counted 32 rows where 2 were seeded).
NOW = (datetime.now(UTC) + timedelta(days=365)).replace(minute=30, second=0, microsecond=0)


@pytest_asyncio.fixture
async def session():
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")
    engine = create_async_engine(url)
    # One transaction, rolled back: `audit_logs` is additive, and a row left behind would be
    # rediscovered by the next run of this file.
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        ) as held:
            yield held
        await transaction.rollback()
    await engine.dispose()


def _audit(action=AuditAction.session_reuse, *, age_seconds=60, actor_id=None, family_id=None):
    return AuditLog(
        action=action,
        actor_type=ActorType.user,
        actor_id=str(uuid.uuid4()) if actor_id is None else actor_id,
        family_id=family_id,
        reason="Action recorded.",
        created_at=NOW - timedelta(seconds=age_seconds),
    )


async def _seed_audit(session, *, action, rows, spread_seconds, age_seconds=0):
    await session.execute(
        text(
            "INSERT INTO audit_logs (id, actor_type, actor_id, action, created_at, updated_at) "
            "SELECT gen_random_uuid(), 'user'::actortype, gen_random_uuid()::text, :action, "
            "CAST(:at AS timestamptz) - make_interval(secs => n * :step), "
            "CAST(:at AS timestamptz) "
            "FROM generate_series(1, :rows) AS n"
        ),
        {
            "action": action,
            "rows": rows,
            "step": spread_seconds / rows,
            "at": NOW - timedelta(seconds=age_seconds),
        },
    )


def _demo_user():
    return User(
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="unused",
        display_name="Demo",
        is_demo=True,
    )


async def test_plan_uses_the_action_index(session):
    # A month of history, as production holds, so the lookback is a thin slice of each action.
    month = 30 * 86400
    await _seed_audit(session, action="record_read", rows=60_000, spread_seconds=month)
    await _seed_audit(session, action="session_reuse", rows=6000, spread_seconds=month)
    await session.execute(text("ANALYZE audit_logs"))

    statement = _rediscovery_stmt(
        NOW - timedelta(seconds=REDISCOVERY_LOOKBACK_S), [str(uuid.uuid4())]
    ).compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    plan = (await session.execute(text(f"EXPLAIN {statement}"))).scalars().all()

    assert "ix_audit_logs_action_created" in "\n".join(plan)


async def test_round_trip_with_native_enums(session):
    family_id = uuid.uuid4()
    demo = _demo_user()
    session.add(demo)
    await session.flush()
    real = _audit(family_id=family_id)
    session.add_all([real, _audit(), _audit(actor_id=str(demo.id))])
    await session.flush()

    assert await rediscover_audit(session, NOW) == 2
    assert await rediscover_audit(session, NOW) == 0

    event = await session.scalar(select(SecopsEvent).where(SecopsEvent.source_audit_id == real.id))
    assert event.kind == "audit.session_reuse"
    assert event.user_id == uuid.UUID(real.actor_id)
    assert event.target_hash is not None


async def test_rollup_and_sweep_on_postgres(session):
    live = User(
        email=f"{uuid.uuid4().hex}@example.com", password_hash="unused", display_name="Live"
    )
    session.add(live)
    await session.flush()
    gone = str(uuid.uuid4())
    session.add_all(
        [
            _audit(AuditAction.key_unwrap, actor_id=gone),
            _audit(AuditAction.key_unwrap, actor_id=str(live.id)),
            _audit(AuditAction.key_unwrap, actor_id=str(live.id)),
            _audit(actor_id=gone),
        ]
    )
    await session.flush()
    await rediscover_audit(session, NOW)

    assert await roll_up_unwraps(session, NOW) == 2
    assert await roll_up_unwraps(session, NOW) == 0
    assert await sweep_erased(session, NOW) == 2

    rows = (await session.execute(select(SecopsUnwrapHourly))).scalars().all()
    assert [(row.actor_id, row.requests) for row in rows] == [(str(live.id), 2)]
    stored = await session.scalar(
        select(func.count()).select_from(SecopsEvent).where(SecopsEvent.user_id.is_not(None))
    )
    assert stored == 0


async def test_a_rollup_wider_than_one_statement_can_bind(session):
    # Six columns a row: unchunked, this passes the protocol's 32,767 parameters.
    rows = 6000
    await _seed_audit(session, action="key_unwrap", rows=rows, spread_seconds=60, age_seconds=60)

    assert await roll_up_unwraps(session, NOW) >= rows
