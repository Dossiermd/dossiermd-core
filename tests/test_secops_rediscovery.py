"""Audit rows become events one to one, and an erased account stays erased."""

import ast
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsEvent, SecopsUnwrapHourly
from app.models.user import User
from app.services.secops import pseudonym, rediscovery
from app.services.secops.constants import REDISCOVERY_BATCH, REDISCOVERY_LOOKBACK_S
from app.services.secops.rediscovery import (
    REDISCOVERY_SKIP_REASONS,
    WORKER_NAMES,
    rediscover_audit,
    roll_up_unwraps,
    sweep_erased,
)
from tests.edition import hosted
from tests.secops_helpers import events
from tests.source_roots import python_sources

NOW = datetime(2026, 11, 6, 12, 30, tzinfo=UTC)
APP_ROOT = Path(__file__).parents[1] / "app"
SESSION_REUSE = "audit.session_reuse"
DISCLOSURE = "external_ai_disclosure"


def _audit(
    action=AuditAction.session_reuse,
    *,
    age_seconds=60,
    actor_type=ActorType.user,
    actor_id=None,
    family_id=None,
    reason="Action recorded.",
):
    return AuditLog(
        action=action,
        actor_type=actor_type,
        actor_id=str(uuid.uuid4()) if actor_id is None else actor_id,
        family_id=family_id,
        reason=reason,
        created_at=NOW - timedelta(seconds=age_seconds),
    )


def _user(*, is_demo=False):
    return User(
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="unused",
        display_name="Test",
        is_demo=is_demo,
    )


def _event(*, user_id=None, age_seconds=60):
    at = NOW - timedelta(seconds=age_seconds)
    return SecopsEvent(
        bucket=at.replace(second=0, microsecond=0),
        dedupe_key=uuid.uuid4().bytes * 2,
        kind="login.success",
        category="account",
        user_id=user_id,
        attrs={},
        count=1,
        first_seen_at=at.replace(microsecond=0),
        last_seen_at=at,
        key_id=pseudonym.key_id(),
    )


def _unwrap_row(actor_type, actor_id, *, hour=None, requests=4):
    return SecopsUnwrapHourly(
        hour=NOW.replace(minute=0) if hour is None else hour,
        actor_type=actor_type,
        actor_id=actor_id,
        scope_ref="none",
        requests=requests,
        updated_at=NOW,
    )


async def _add(session, *rows):
    session.add_all(rows)
    await session.commit()
    return rows[0] if len(rows) == 1 else rows


async def _sources(session):
    return set(await session.scalars(select(SecopsEvent.source_audit_id)))


async def _unwraps(session):
    rows = (await session.scalars(select(SecopsUnwrapHourly))).all()
    return {
        (row.hour.replace(tzinfo=UTC), row.actor_id, row.scope_ref): row.requests for row in rows
    }


# Rediscovery


async def test_three_identical_rows_count_three_and_rereading_stays_three(db_session):
    actor_id = str(uuid.uuid4())
    await _add(db_session, *(_audit(actor_id=actor_id) for _ in range(3)))

    assert await rediscover_audit(db_session, NOW) == 3
    await db_session.commit()
    assert await rediscover_audit(db_session, NOW) == 0
    await db_session.commit()

    rows = await events(db_session, SESSION_REUSE)
    assert [row.count for row in rows] == [1, 1, 1]
    assert len({row.source_audit_id for row in rows}) == 3


async def test_only_derived_actions_are_read(db_session):
    await _add(
        db_session,
        _audit(AuditAction.key_unwrap, reason="5 key unwraps"),
        _audit(AuditAction.record_read),
    )

    assert await rediscover_audit(db_session, NOW) == 0
    assert await events(db_session) == []


async def test_restore_invalidation_row_is_skipped(db_session):
    await _add(
        db_session,
        _audit(
            AuditAction.admin_account_update,
            actor_type=ActorType.system,
            actor_id="operator-cli",
            reason="restored_operator_auth_invalidated",
        ),
    )

    assert "restored_operator_auth_invalidated" in REDISCOVERY_SKIP_REASONS
    assert await rediscover_audit(db_session, NOW) == 0


async def test_another_reason_on_the_same_action_is_read(db_session):
    row = await _add(
        db_session,
        _audit(
            AuditAction.admin_account_update,
            actor_type=ActorType.admin,
            reason="online_factor_reset",
        ),
    )

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {row.id}


async def test_a_row_with_no_reason_is_not_lost_to_the_skip_list(db_session):
    # `reason NOT IN (...)` is NULL for a NULL reason, which would drop the row in silence.
    row = await _add(db_session, _audit(reason=None))

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {row.id}


async def test_reads_only_three_hours(db_session):
    inside = await _add(db_session, _audit(age_seconds=REDISCOVERY_LOOKBACK_S - 60))
    await _add(db_session, _audit(age_seconds=4 * 3600))

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {inside.id}


async def test_cap_per_tick_oldest_first(db_session):
    rows = [_audit(age_seconds=7200 - index) for index in range(REDISCOVERY_BATCH + 5)]
    await _add(db_session, *rows)

    assert await rediscover_audit(db_session, NOW) == REDISCOVERY_BATCH
    await db_session.commit()
    assert await _sources(db_session) == {row.id for row in rows[:REDISCOVERY_BATCH]}

    assert await rediscover_audit(db_session, NOW) == 5
    await db_session.commit()
    assert await _sources(db_session) == {row.id for row in rows}


async def test_skipped_rows_never_fill_the_batch(db_session, monkeypatch):
    # They never get an event, so a filter applied after the LIMIT would reread them every tick.
    monkeypatch.setattr(rediscovery, "REDISCOVERY_BATCH", 3)
    demo = await _add(db_session, _user(is_demo=True))
    await _add(
        db_session,
        *(_audit(age_seconds=3600, actor_id=str(demo.id)) for _ in range(3)),
        *(
            _audit(AuditAction.admin_account_update, age_seconds=3600, reason=reason)
            for reason in REDISCOVERY_SKIP_REASONS
            for _ in range(3)
        ),
        *(_audit(AuditAction.rag_query, age_seconds=3600, reason=DISCLOSURE) for _ in range(3)),
    )
    real = await _add(db_session, _audit(age_seconds=60))

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {real.id}


async def test_late_commit_inside_the_window_is_found(db_session):
    processed = await _add(db_session, _audit(age_seconds=60))
    assert await rediscover_audit(db_session, NOW) == 1
    await db_session.commit()

    late = await _add(db_session, _audit(age_seconds=1800))

    assert await rediscover_audit(db_session, NOW) == 1
    await db_session.commit()
    assert await _sources(db_session) == {processed.id, late.id}


async def test_actor_mapping(db_session):
    user_id, admin_id = uuid.uuid4(), uuid.uuid4()
    await _add(
        db_session,
        _audit(age_seconds=50, actor_type=ActorType.user, actor_id=str(user_id)),
        _audit(age_seconds=40, actor_type=ActorType.admin, actor_id=str(admin_id)),
        _audit(age_seconds=30, actor_type=ActorType.system, actor_id="operator-cli"),
        _audit(age_seconds=20, actor_type=ActorType.worker, actor_id="cli"),
        _audit(age_seconds=10, actor_type=ActorType.user, actor_id="unauthenticated"),
        _audit(age_seconds=5, actor_type=ActorType.admin, actor_id="unauthenticated"),
    )

    await rediscover_audit(db_session, NOW)
    await db_session.commit()

    assert [(row.user_id, row.admin_id) for row in await events(db_session)] == [
        (user_id, None),
        (None, admin_id),
        (None, None),
        (None, None),
        (None, None),
        (None, None),
    ]


async def test_family_becomes_target_hash(db_session):
    family_id = uuid.uuid4()
    await _add(
        db_session,
        _audit(age_seconds=50, family_id=family_id),
        _audit(age_seconds=40),
    )

    await rediscover_audit(db_session, NOW)
    await db_session.commit()

    with_family, without = await events(db_session)
    assert with_family.target_hash == pseudonym.target_hash(str(family_id))
    assert without.target_hash is None


async def test_dedupe_key_is_hash_of_audit_id(db_session):
    actor_id = str(uuid.uuid4())
    first, second = await _add(db_session, _audit(actor_id=actor_id), _audit(actor_id=actor_id))

    await rediscover_audit(db_session, NOW)
    await db_session.commit()

    keys = {row.source_audit_id: row.dedupe_key for row in await events(db_session)}
    assert keys == {
        first.id: pseudonym.mac(b"event-key\0audit\0" + str(first.id).encode()),
        second.id: pseudonym.mac(b"event-key\0audit\0" + str(second.id).encode()),
    }


async def test_event_shape(db_session):
    row = await _add(
        db_session,
        AuditLog(
            action=AuditAction.session_reuse,
            actor_type=ActorType.user,
            actor_id=str(uuid.uuid4()),
            resource="never-copied",
            reason="Refresh token replayed.",
            created_at=datetime(2026, 11, 6, 12, 10, 42, 123456, tzinfo=UTC),
        ),
    )

    await rediscover_audit(db_session, NOW)
    await db_session.commit()

    event = (await events(db_session))[0]
    assert event.kind == "audit.session_reuse"
    assert event.category == "account"
    assert event.count == 1
    assert event.attrs == {}
    assert event.source_audit_id == row.id
    assert event.key_id == pseudonym.key_id()
    assert event.bucket.replace(tzinfo=UTC) == datetime(2026, 11, 6, 12, 10, tzinfo=UTC)
    assert event.first_seen_at.replace(tzinfo=UTC) == datetime(2026, 11, 6, 12, 10, 42, tzinfo=UTC)
    assert event.last_seen_at.replace(tzinfo=UTC) == row.created_at.replace(tzinfo=UTC)
    for column in ("network_hash", "coarse_hash", "subject_hash", "token_hash", "route_class"):
        assert getattr(event, column) is None


async def test_demo_session_reuse_stays_quiet(db_session):
    demo = await _add(db_session, _user(is_demo=True))
    real = await _add(db_session, _user())
    row = await _add(
        db_session,
        _audit(actor_id=str(demo.id)),
        _audit(actor_id=str(real.id)),
    )

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {row[1].id}


async def test_a_demo_worker_row_is_not_a_demo_user(db_session):
    row = await _add(db_session, _audit(actor_type=ActorType.worker, actor_id="demo"))

    assert await rediscover_audit(db_session, NOW) == 1
    assert await _sources(db_session) == {row.id}


async def test_a_disclosure_row_is_skipped(db_session):
    await _add(db_session, _audit(AuditAction.rag_query, reason=DISCLOSURE))

    assert await rediscover_audit(db_session, NOW) == 0


# Unwrap rollup


def _key_unwrap(
    *, actor_id, age_seconds=60, family_id=None, actor_type=ActorType.user, reason=None
):
    return _audit(
        AuditAction.key_unwrap,
        age_seconds=age_seconds,
        actor_type=actor_type,
        actor_id=actor_id,
        family_id=family_id,
        reason=reason,
    )


async def test_unwrap_rollup_is_idempotent(db_session):
    family_id, actor_id = uuid.uuid4(), str(uuid.uuid4())
    await _add(
        db_session,
        *(_key_unwrap(actor_id=actor_id, family_id=family_id) for _ in range(2)),
        _key_unwrap(actor_id=actor_id),
    )

    assert await roll_up_unwraps(db_session, NOW) == 2
    await db_session.commit()
    first = await _unwraps(db_session)
    assert await roll_up_unwraps(db_session, NOW) == 0
    await db_session.commit()

    hour = NOW.replace(minute=0)
    assert await _unwraps(db_session) == first
    assert first == {(hour, actor_id, str(family_id)): 2, (hour, actor_id, "none"): 1}


async def test_unwrap_rollup_is_absolute(db_session):
    actor_id = str(uuid.uuid4())
    await _add(db_session, _key_unwrap(actor_id=actor_id))
    await roll_up_unwraps(db_session, NOW)
    await db_session.commit()

    await _add(db_session, _key_unwrap(actor_id=actor_id))
    assert await roll_up_unwraps(db_session, NOW) == 1
    await db_session.commit()

    assert await _unwraps(db_session) == {(NOW.replace(minute=0), actor_id, "none"): 2}


async def test_unwrap_counts_rows_not_unwraps(db_session):
    actor_id = str(uuid.uuid4())
    await _add(db_session, _key_unwrap(actor_id=actor_id, reason="5 key unwraps"))

    await roll_up_unwraps(db_session, NOW)
    await db_session.commit()

    assert await _unwraps(db_session) == {(NOW.replace(minute=0), actor_id, "none"): 1}


async def test_every_hour_of_the_lookback_is_recomputed(db_session):
    hour = NOW.replace(minute=0)
    await _add(
        db_session,
        *(
            _key_unwrap(actor_id="cli", actor_type=ActorType.worker, age_seconds=age)
            for age in (1800, 1801, 5400, 5401, 12540, 12600, 12601)
        ),
    )

    await roll_up_unwraps(db_session, NOW)
    await db_session.commit()

    assert await _unwraps(db_session) == {
        (hour, "cli", "none"): 1,
        (hour - timedelta(hours=1), "cli", "none"): 2,
        (hour - timedelta(hours=2), "cli", "none"): 1,
        (hour - timedelta(hours=3), "cli", "none"): 2,
    }


async def test_an_unwrap_inside_a_tick_gap_reaches_the_table(db_session):
    # The worker comes back at 12:30. insider.cli_unwrap reads only the rollup, so a row left
    # out here is evidence lost for good, though the same-age audit row is rediscovered.
    await _add(
        db_session,
        _key_unwrap(actor_id="cli", actor_type=ActorType.worker, age_seconds=140 * 60),
    )

    assert await roll_up_unwraps(db_session, NOW) == 1
    await db_session.commit()

    assert await _unwraps(db_session) == {(NOW.replace(hour=10, minute=0), "cli", "none"): 1}


async def test_only_key_unwrap_is_rolled_up(db_session):
    await _add(db_session, _audit(AuditAction.record_read))

    assert await roll_up_unwraps(db_session, NOW) == 0
    assert await _unwraps(db_session) == {}


async def test_demo_unwraps_are_not_rolled_up(db_session):
    # The shared demo login would otherwise trip exfil.read_volume_anomaly on public traffic.
    demo = await _add(db_session, _user(is_demo=True))
    await _add(db_session, _key_unwrap(actor_id=str(demo.id)))

    assert await roll_up_unwraps(db_session, NOW) == 0
    assert await _unwraps(db_session) == {}


# Erased sweep


async def test_sweep_nulls_events_of_a_missing_user(db_session):
    live_id = (await _add(db_session, _user())).id
    gone = uuid.uuid4()
    swept = _event(user_id=gone, age_seconds=REDISCOVERY_LOOKBACK_S - 60)
    kept = _event(user_id=live_id)
    old = _event(user_id=gone, age_seconds=REDISCOVERY_LOOKBACK_S + 3 * 3600)
    swept_key, kept_key, old_key = swept.dedupe_key, kept.dedupe_key, old.dedupe_key
    await _add(db_session, swept, kept, old)

    assert await sweep_erased(db_session, NOW) == 1
    await db_session.commit()

    db_session.expire_all()
    rows = {row.dedupe_key: row.user_id for row in await events(db_session)}
    assert rows == {swept_key: None, kept_key: live_id, old_key: gone}


async def test_sweep_reaches_an_hourly_bucket_seen_inside_the_lookback(db_session):
    # pat.used buckets by the hour, so its bucket can start before the lookback does.
    row = _event(user_id=uuid.uuid4(), age_seconds=REDISCOVERY_LOOKBACK_S - 60)
    row.bucket = (NOW - timedelta(seconds=REDISCOVERY_LOOKBACK_S)).replace(minute=0)
    await _add(db_session, row)

    assert await sweep_erased(db_session, NOW) == 1


async def test_sweep_catches_a_late_rediscovered_row(db_session):
    gone = uuid.uuid4()
    # Its minute bucket starts before the lookback, though the audit row itself is inside it.
    await _add(
        db_session,
        _audit(age_seconds=REDISCOVERY_LOOKBACK_S - 10, actor_id=str(gone)),
    )
    await rediscover_audit(db_session, NOW)
    await db_session.commit()

    assert await sweep_erased(db_session, NOW) == 1
    await db_session.commit()

    db_session.expire_all()
    assert [row.user_id for row in await events(db_session)] == [None]
    assert await rediscover_audit(db_session, NOW) == 0


async def test_sweep_removes_rolled_up_rows_of_a_missing_user(db_session):
    live = await _add(db_session, _user())
    gone, admin = str(uuid.uuid4()), str(uuid.uuid4())
    first_recomputed = NOW.replace(hour=9, minute=0)
    older = NOW.replace(hour=8, minute=0)
    await _add(
        db_session,
        _unwrap_row("user", gone),
        _unwrap_row("user", gone, hour=NOW.replace(hour=11, minute=0)),
        _unwrap_row("user", gone, hour=first_recomputed),
        _unwrap_row("user", gone, hour=older),
        _unwrap_row("user", str(live.id)),
        _unwrap_row("admin", admin),
        _unwrap_row("worker", "cli"),
    )

    assert await sweep_erased(db_session, NOW) == 3
    await db_session.commit()

    assert set(await _unwraps(db_session)) == {
        (older, gone, "none"),
        (NOW.replace(minute=0), str(live.id), "none"),
        (NOW.replace(minute=0), admin, "none"),
        (NOW.replace(minute=0), "cli", "none"),
    }


async def test_sweep_leaves_a_user_actor_that_is_not_an_account_id(db_session):
    await _add(db_session, _unwrap_row("user", "unauthenticated"))

    assert await sweep_erased(db_session, NOW) == 0
    assert len(await _unwraps(db_session)) == 1


async def test_sweep_after_rollup_clears_what_the_rollup_restored(db_session):
    gone = str(uuid.uuid4())
    await _add(db_session, _key_unwrap(actor_id=gone))
    await roll_up_unwraps(db_session, NOW)
    await db_session.commit()

    assert await sweep_erased(db_session, NOW) == 1
    await db_session.commit()

    assert await _unwraps(db_session) == {}


async def test_sweep_clears_a_tick_gap_row_the_rollup_restored(db_session):
    await _add(db_session, _key_unwrap(actor_id=str(uuid.uuid4()), age_seconds=140 * 60))
    await roll_up_unwraps(db_session, NOW)
    await db_session.commit()

    assert await sweep_erased(db_session, NOW) == 1
    await db_session.commit()

    assert await _unwraps(db_session) == {}


async def test_sweep_with_nothing_in_scope_is_a_no_op(db_session):
    assert await sweep_erased(db_session, NOW) == 0


# Worker registry


def _is_worker_principal(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute):
        return (
            func.attr == "worker"
            and isinstance(func.value, ast.Name)
            and func.value.id == "Principal"
        )
    return (
        isinstance(func, ast.Name)
        and func.id == "Principal"
        and bool(node.args)
        and isinstance(node.args[0], ast.Attribute)
        and node.args[0].attr == "worker"
    )


def _worker_names_in_code() -> set[str]:
    names: set[str] = set()
    # The extension's workers too: their names stay in the core's list as inert names.
    for path, _ in python_sources(APP_ROOT.parent):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == "WORKER_NAME" for t in node.targets):
                    names.add(ast.literal_eval(node.value))
            elif isinstance(node, ast.Call) and _is_worker_principal(node):
                name = node.args[-1]
                if isinstance(name, ast.Constant):
                    names.add(name.value)
                else:
                    where = f"{path}:{node.lineno}"
                    assert isinstance(name, ast.Name) and name.id == "WORKER_NAME", where
    return names


def test_worker_names_match_the_code():
    # The demo's worker ships with the hosted extension; its name stays inert in the core list.
    inert = set() if hosted() else {"demo"}
    assert _worker_names_in_code() == WORKER_NAMES - inert


@pytest.mark.parametrize("name", ["cli", "rag-indexer", "rag-retriever"])
def test_the_walk_sees_both_shapes(name):
    assert name in _worker_names_in_code()
