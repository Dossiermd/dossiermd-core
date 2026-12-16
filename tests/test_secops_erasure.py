"""Erasure reaches secops: nothing here may let an erased person be found again."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.family import Family
from app.models.secops import SecopsAlert, SecopsBlock, SecopsEvent, SecopsMute, SecopsUnwrapHourly
from app.models.user import User
from app.services.erasure.cut import new_request
from app.services.erasure.login import execute_login
from app.services.secops import SignalKind, collector, pseudonym
from app.services.secops.erasure import scrub_login
from app.services.secops.rules import RULE_BY_ID
from tests.secops_helpers import tick_now
from tests.test_auth_session_end import _register

EMAIL = "erased@example.com"
SURVIVOR = "survivor@example.com"
BURST = RULE_BY_ID["ato.second_factor_burst"]
ACCOUNT_RULE = "ato.second_factor_burst"
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


def _event(session, **fields) -> SecopsEvent:
    row = SecopsEvent(
        bucket=NOW.replace(second=0),
        dedupe_key=secrets.token_bytes(32),
        kind=SignalKind.LOGIN_FAILED.value,
        category="account",
        attrs={},
        count=1,
        first_seen_at=NOW,
        last_seen_at=NOW,
        key_id=pseudonym.key_id(),
        **fields,
    )
    session.add(row)
    return row


def _alert(session, entity_type: str, entity_key: str, **fields) -> SecopsAlert:
    rule = RULE_BY_ID[fields.pop("rule_id", ACCOUNT_RULE)]
    row = SecopsAlert(
        id=uuid4(),
        rule_id=rule.id,
        category=rule.category,
        severity=rule.severity,
        mode=rule.mode,
        entity_type=entity_type,
        entity_key=entity_key,
        first_seen_at=NOW,
        last_seen_at=NOW,
        evidence={"observed": 1, "threshold": 1, "window_seconds": 60},
        key_id=pseudonym.key_id(),
        **fields,
    )
    session.add(row)
    return row


def _mute(session, entity_type: str | None, entity_key: str | None) -> SecopsMute:
    row = SecopsMute(
        id=uuid4(),
        rule_id=ACCOUNT_RULE,
        entity_type=entity_type,
        entity_key=entity_key,
        reason="known_test",
        created_by_admin_id=uuid4(),
        created_at=NOW,
        expires_at=NOW + timedelta(days=1),
        mac=b"x" * 32,
        key_id=pseudonym.key_id(),
    )
    session.add(row)
    return row


def _unwrap(session, actor_id: str, actor_type: str = "user") -> SecopsUnwrapHourly:
    row = SecopsUnwrapHourly(
        hour=NOW.replace(minute=0, second=0),
        actor_type=actor_type,
        actor_id=actor_id,
        scope_ref="none",
        requests=5,
    )
    session.add(row)
    return row


async def test_login_sweep_nulls_user_id_on_events(db_session):
    user_id, other = uuid4(), uuid4()
    mine = _event(db_session, user_id=user_id)
    theirs = _event(db_session, user_id=other)
    await db_session.flush()

    counts = await scrub_login(db_session, user_id=user_id, email=None)

    assert counts["events"] == 1
    await db_session.refresh(mine)
    await db_session.refresh(theirs)
    assert mine.user_id is None and theirs.user_id == other


async def test_alert_entity_becomes_tombstone_keeping_rule_time_disposition(db_session):
    user_id = uuid4()
    key = str(user_id)
    alert = _alert(
        db_session,
        "account",
        key,
        state="resolved",
        disposition="contained",
        resolved_at=NOW,
    )
    other = _alert(db_session, "account", str(uuid4()))
    network = _alert(db_session, "network", secrets.token_hex(32), rule_id=ACCOUNT_RULE)
    await db_session.flush()
    untouched = (other.entity_key, network.entity_key)

    counts = await scrub_login(db_session, user_id=user_id, email=None)

    assert counts["alerts"] == 1
    for row in (alert, other, network):
        await db_session.refresh(row)
    assert alert.entity_key == pseudonym.tombstone(key)
    assert alert.entity_key.startswith("erased:") and key not in alert.entity_key
    assert (alert.rule_id, alert.disposition, alert.state) == (
        ACCOUNT_RULE,
        "contained",
        "resolved",
    )
    assert alert.first_seen_at.replace(tzinfo=UTC) == NOW
    assert (other.entity_key, network.entity_key) == untouched


async def test_subject_hashes_recomputed_and_nulled(db_session):
    subject = pseudonym.subject_hash(EMAIL)
    mine = _event(db_session, subject_hash=subject)
    theirs = _event(db_session, subject_hash=pseudonym.subject_hash("other@example.com"))
    alert = _alert(db_session, "subject", subject.hex())
    muted = _mute(db_session, "subject", subject.hex())
    await db_session.flush()
    muted_id = muted.id

    counts = await scrub_login(db_session, user_id=uuid4(), email="  Erased@Example.com ")

    assert counts["subject_events"] == 1
    await db_session.refresh(mine)
    await db_session.refresh(theirs)
    await db_session.refresh(alert)
    assert mine.subject_hash is None and theirs.subject_hash is not None
    assert alert.entity_key == pseudonym.tombstone(subject.hex())
    assert await db_session.get(SecopsMute, muted_id, populate_existing=True) is None


async def test_unwrap_rows_and_account_mutes_removed(db_session):
    user_id = uuid4()
    # One flush per row: SQLite's bulk insert cannot match an aware key back from its result.
    _unwrap(db_session, str(user_id))
    await db_session.flush()
    kept_unwrap = _unwrap(db_session, str(uuid4()))
    await db_session.flush()
    worker = _unwrap(db_session, "rag-indexer", "worker")
    await db_session.flush()
    mute = _mute(db_session, "account", str(user_id))
    kept_mute = _mute(db_session, "account", str(uuid4()))
    rule_mute = _mute(db_session, None, None)
    await db_session.flush()
    gone = mute.id

    counts = await scrub_login(db_session, user_id=user_id, email=None)

    assert (counts["unwrap_rows"], counts["mutes"]) == (1, 1)
    actors = set(await db_session.scalars(select(SecopsUnwrapHourly.actor_id)))
    assert actors == {kept_unwrap.actor_id, worker.actor_id}
    assert await db_session.get(SecopsMute, gone, populate_existing=True) is None
    assert await db_session.get(SecopsMute, kept_mute.id) is not None
    assert await db_session.get(SecopsMute, rule_mute.id) is not None


async def test_a_second_scrub_meets_its_own_tombstone(db_session):
    # A fire that raced an erasure can leave a live row for a key already tombstoned once.
    user_id = uuid4()
    key = str(user_id)
    earlier = _alert(db_session, "account", pseudonym.tombstone(key))
    _alert(db_session, "account", key)
    resolved = _alert(db_session, "account", key, state="resolved", resolved_at=NOW)
    await db_session.flush()

    await scrub_login(db_session, user_id=user_id, email=None)
    await db_session.flush()

    keys = list(
        await db_session.scalars(
            select(SecopsAlert.entity_key).where(SecopsAlert.state != "resolved")
        )
    )
    assert keys == [pseudonym.tombstone(key)]
    await db_session.refresh(earlier)
    await db_session.refresh(resolved)
    assert resolved.entity_key == pseudonym.tombstone(key)


async def test_scrub_of_a_stranger_changes_nothing(db_session):
    _event(db_session, user_id=uuid4())
    await db_session.flush()
    counts = await scrub_login(db_session, user_id=uuid4(), email=None)
    assert set(counts.values()) == {0}


async def test_block_mac_rows_untouched(db_session):
    network, _ = pseudonym.network_keys("203.0.113.9")
    block = SecopsBlock(
        id=uuid4(),
        level="network",
        network_hash=network,
        created_via="console",
        created_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        mac=b"m" * 32,
        key_id=pseudonym.key_id(),
    )
    db_session.add(block)
    await db_session.flush()
    await scrub_login(db_session, user_id=uuid4(), email=EMAIL)
    await db_session.refresh(block)
    assert (block.network_hash, block.mac, block.lifted_at) == (network, b"m" * 32, None)


async def _login_request(session, user_id):
    return await new_request(
        session, scope="login", via="operator", requested_by=None, target_user_id=user_id
    )


async def test_erased_account_stays_erased_after_the_next_tick(client, secops_on):
    await _register(client, EMAIL, "erased-device")
    await _register(client, SURVIVOR, "survivor-device")
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == EMAIL))
        survivor_id = await session.scalar(select(User.id).where(User.email == SURVIVOR))
        family_id = await session.scalar(select(Family.id).order_by(Family.created_at.desc()))
        # The same history on both: the survivor's alert and rollup prove the tick did look.
        for actor in (user_id, survivor_id):
            session.add(
                AuditLog(
                    actor_type=ActorType.user,
                    actor_id=str(actor),
                    action=AuditAction.key_unwrap,
                    family_id=family_id,
                    reason="Action recorded.",
                    created_at=now,
                )
            )
        await session.commit()

        for actor in (user_id, survivor_id):  # buffered across the erasure
            for _ in range(BURST.threshold):
                collector.emit(SignalKind.TWOFA_FAILED, user_id=actor)
        request = await _login_request(session, user_id)
        await scrub_erasing(session, request)

    result = await tick_now(now)

    assert result.ran and not result.failed_rules
    key, survivor = str(user_id), str(survivor_id)
    async with db.SessionLocal() as session:

        async def unwraps(actor: str) -> int:
            return await session.scalar(
                select(func.count())
                .select_from(SecopsUnwrapHourly)
                .where(SecopsUnwrapHourly.actor_id == actor)
            )

        async def alerts(entity_key: str) -> int:
            return await session.scalar(
                select(func.count())
                .select_from(SecopsAlert)
                .where(SecopsAlert.entity_key == entity_key)
            )

        assert await unwraps(survivor) > 0 and await alerts(survivor) > 0
        assert await unwraps(key) == 0 and await alerts(key) == 0
        assert not await session.scalar(
            select(func.count()).select_from(SecopsEvent).where(SecopsEvent.user_id == user_id)
        )
        # The buffered row did land, so this proves the sweep rather than an empty flush.
        assert await session.scalar(
            select(func.count())
            .select_from(SecopsEvent)
            .where(SecopsEvent.kind == SignalKind.TWOFA_FAILED.value)
        )


async def scrub_erasing(session, request) -> None:
    assert await execute_login(session, request) is True
    await session.commit()


async def test_replay_path_runs_it(client):
    await _register(client, EMAIL, "erased-device")
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user_id = user.id
        request = await _login_request(session, user_id)
        await session.commit()

    # The restored login: the row is back with its history, and the sweep has work to do.
    async with db.SessionLocal() as session:
        event = _event(session, user_id=user_id)
        subject = _event(session, subject_hash=pseudonym.subject_hash(EMAIL))
        alert = _alert(session, "account", str(user_id))
        await session.flush()
        await scrub_erasing(session, await session.get(type(request), request.id))
        for row in (event, subject, alert):
            await session.refresh(row)
        assert event.user_id is None and subject.subject_hash is None
        assert alert.entity_key == pseudonym.tombstone(str(user_id))
        assert await session.get(User, user_id) is None

    # The row is gone this time: a replay still scrubs by id, and cannot recompute the subject.
    async with db.SessionLocal() as session:
        late = _event(session, user_id=user_id)
        later_subject = _event(session, subject_hash=pseudonym.subject_hash(EMAIL))
        _unwrap(session, str(user_id))
        await session.flush()
        await scrub_erasing(session, await session.get(type(request), request.id))
        await session.refresh(late)
        await session.refresh(later_subject)
        assert late.user_id is None
        assert later_subject.subject_hash is not None
        assert not await session.scalar(
            select(func.count())
            .select_from(SecopsUnwrapHourly)
            .where(SecopsUnwrapHourly.actor_id == str(user_id))
        )


async def test_open_children_leave_the_scrub_for_the_final_pass(client):
    await _register(client, EMAIL, "erased-device")
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == EMAIL))
        parent = await _login_request(session, user_id)
        await session.flush()
        child = await new_request(
            session,
            scope="login",
            via="operator",
            requested_by=None,
            target_user_id=user_id,
            parent_id=parent.id,
        )
        event = _event(session, user_id=user_id)
        await session.flush()
        assert await execute_login(session, parent) is False
        await session.refresh(event)
        assert event.user_id == user_id
        assert child.parent_id == parent.id


@pytest.mark.parametrize("email", [None, EMAIL])
async def test_counts_are_whole_numbers(db_session, email):
    counts = await scrub_login(db_session, user_id=uuid4(), email=email)
    assert set(counts) == {
        "events",
        "subject_events",
        "alerts",
        "unwrap_rows",
        "mutes",
        "proposals",
    }
    assert all(isinstance(value, int) for value in counts.values())
