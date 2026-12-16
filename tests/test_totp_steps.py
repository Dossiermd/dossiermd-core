"""TOTP step identity and transactional, cross-purpose replay prevention."""

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import delete, event, select, text, update

from app.config import get_settings
from app.models import TotpUsedStep, User
from app.security import totp
from app.security.passwords import hash_password
from app.services.sessions import consume_totp_step
from tests.pg_races import is_account_row_lock

SECRET = "JBSWY3DPEHPK3PXP"
STEP = 60_000_000
NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)


@pytest.fixture
def totp_settings(monkeypatch):
    settings = get_settings().model_copy(
        update={
            "jwt_secret": SecretStr("fictional-signing-key-for-totp-tests"),
        }
    )
    monkeypatch.setattr(totp, "get_settings", lambda: settings, raising=False)
    return settings


@pytest.mark.parametrize("drift", [-1, 0, 1])
def test_matching_step_returns_the_actual_counter(drift):
    assert (
        totp.matching_step(SECRET, totp._hotp(SECRET, STEP + drift), at=STEP * 30) == STEP + drift
    )


@pytest.mark.parametrize("code", ["wrong", "", "12345", "1234567", "１２３４５６"])
def test_matching_step_rejects_invalid_codes(code):
    assert totp.matching_step(SECRET, code, at=STEP * 30) is None


def test_matching_step_preserves_normalization_and_window(monkeypatch):
    code = totp._hotp(SECRET, STEP)
    assert totp.matching_step(SECRET, f" {code[:3]} {code[3:]} ", at=STEP * 30) == STEP
    assert totp.matching_step(SECRET, totp._hotp(SECRET, STEP + 2), at=STEP * 30) is None
    assert (
        totp.matching_step(SECRET, totp._hotp(SECRET, STEP + 2), at=STEP * 30, window=2) == STEP + 2
    )
    assert totp.matching_step(SECRET, totp._hotp(SECRET, STEP + 1), at=STEP * 30, window=0) is None
    assert totp.matching_step(SECRET, code, at=STEP * 60, period=60) == STEP
    # Counter zero must remain a successful boolean verification result.
    monkeypatch.setattr(totp.time, "time", lambda: 0)
    assert totp.verify(SECRET, totp._hotp(SECRET, 0), window=0) is True
    assert totp.matching_step(SECRET, totp._hotp(SECRET, 0), at=0) == 0
    monkeypatch.setattr(totp.time, "time", lambda: STEP * 30)
    assert totp.verify(SECRET, f" {code[:3]} {code[3:]} ") is True
    assert totp.verify(SECRET, "wrong") is False


def test_factor_digest_is_canonical_and_keyed(totp_settings):
    digest = totp.factor_id(SECRET)
    assert digest == "dd7c09ce56cf0bd16b1c29559758d1bff33cb562049ad14d4d251f2007869700"
    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")
    assert digest == totp.factor_id(SECRET.lower())
    padded = base64.b32encode(b"fictional-factor").decode()
    assert totp.factor_id(padded) == totp.factor_id(padded.rstrip("=").lower())
    assert digest != totp.factor_id("KRUGS4ZANFZSAYJA")
    totp_settings.jwt_secret = SecretStr("another-fictional-signing-key")
    assert totp.factor_id(SECRET) != digest


@dataclass(frozen=True)
class TotpUser:
    id: UUID
    test_now: datetime = NOW


@pytest_asyncio.fixture
async def totp_user(db_session):
    user = User(
        email="totp-step@example.test",
        password_hash=hash_password("fictional-password"),
        display_name="Test",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.commit()
    return TotpUser(user.id)


def step_args(user):
    return dict(user_id=user.id, factor_id=totp.factor_id(SECRET), timestep=STEP, now=user.test_now)


async def test_one_step_authorizes_one_operation(db_session, totp_user):
    args = step_args(totp_user)
    assert await consume_totp_step(db_session, **args) is True
    await db_session.commit()
    assert await consume_totp_step(db_session, **args) is False
    # A conflict must not poison the caller's protected-operation transaction.
    await db_session.execute(
        update(User).where(User.id == totp_user.id).values(display_name="Updated")
    )
    assert await consume_totp_step(db_session, **{**args, "timestep": STEP + 1}) is True
    await db_session.commit()
    assert (
        await db_session.scalar(select(User.display_name).where(User.id == totp_user.id))
        == "Updated"
    )


async def test_rollback_does_not_burn_the_step(db_session, totp_user):
    args = step_args(totp_user)
    assert await consume_totp_step(db_session, **args) is True
    await db_session.rollback()
    assert await consume_totp_step(db_session, **args) is True


async def test_new_factor_can_use_the_same_step(db_session, totp_user):
    args = step_args(totp_user)
    assert await consume_totp_step(db_session, **args) is True
    assert (
        await consume_totp_step(
            db_session,
            **{
                **args,
                "factor_id": totp.factor_id("KRUGS4ZANFZSAYJA"),
            },
        )
        is True
    )
    assert "purpose" not in TotpUsedStep.__table__.columns


async def test_step_row_and_logs_contain_no_secret_or_otp(db_session, totp_user, caplog):
    args = step_args(totp_user)
    assert await consume_totp_step(db_session, **args) is True
    row = (await db_session.execute(select(TotpUsedStep.__table__))).mappings().one()
    serialized = json.dumps(dict(row), default=str)
    for forbidden in (SECRET, totp._hotp(SECRET, STEP)):
        assert forbidden not in serialized
        assert forbidden not in caplog.text


async def test_consumption_does_not_autoflush_pending_operation(db_session, totp_user):
    user = await db_session.get(User, totp_user.id)
    user.display_name = "Pending operation"
    statements = []

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert await consume_totp_step(db_session, **step_args(totp_user)) is True
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert not any(s.lstrip().upper().startswith("UPDATE") for s in statements)
    await db_session.rollback()


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["password_change", "factor_change"])
async def test_same_totp_step_serializes_different_operations(pg_race, first):
    await assert_totp_operations_serialize(pg_race, first, distinct_steps=False)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("first", ["password_change", "factor_change"])
async def test_distinct_totp_steps_wait_for_the_account_row(pg_race, first):
    await assert_totp_operations_serialize(pg_race, first, distinct_steps=True)


async def assert_totp_operations_serialize(pg_race, first, *, distinct_steps):
    user_id = uuid4()
    async with pg_race.observer() as session:
        session.add(
            User(
                id=user_id,
                email=f"totp-{uuid4().hex}@example.test",
                password_hash=hash_password("fictional-password"),
                display_name="Test",
            )
        )
        await session.commit()
    args = step_args(TotpUser(user_id))
    pids = {}
    second = "factor_change" if first == "password_change" else "password_change"
    held, waiting = (pg_race.checkpoint(n) for n in ("totp-held", "totp-waiting"))
    held.start.set()
    waiting.start.set()

    async def operation(label):
        async with pg_race.participant(label) as participant:
            pids[label] = participant.pid
            if label == second:
                await waiting.pause()
            timestep = STEP + 1 if distinct_steps and label == second else STEP
            inserted = await consume_totp_step(
                participant.session, **{**args, "timestep": timestep}
            )
            if label == first:
                await held.pause()
            await participant.session.commit()
            return inserted

    async def waiter():
        await held.arrived.wait()
        return await operation(second)

    async def coordinate():
        await waiting.arrived.wait()
        waiting.release.set()
        await pg_race.assert_blocked(pids[second], pids[first])
        async with pg_race.observer() as session:
            activity = (
                await session.execute(
                    text("SELECT query, wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pids[second]},
                )
            ).one()
            assert activity.wait_event_type == "Lock"
            assert is_account_row_lock(activity.query)
        held.release.set()

    try:
        results = await pg_race.run(lambda: operation(first), waiter, coordinate)
        assert results[:2] == ((True, True) if distinct_steps else (True, False))
        assert len(set(pids.values())) == 2
        async with pg_race.observer() as session:
            steps = (
                await session.scalars(
                    select(TotpUsedStep.timestep)
                    .where(TotpUsedStep.user_id == user_id)
                    .order_by(TotpUsedStep.timestep)
                )
            ).all()
            assert steps == ([STEP, STEP + 1] if distinct_steps else [STEP])
    finally:
        async with pg_race.observer() as session:
            await session.execute(delete(User).where(User.id == user_id))
            await session.commit()
