"""What only real Postgres can prove about the key-service reading."""

import asyncio
import contextvars
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app import db
from app.config import get_settings
from app.models.secops import SecopsAlert, SecopsEvent
from app.services.secops import kms_tripwires, sensors, state
from app.services.secops.engine import run_tick
from app.services.secops.kms_tripwires import Report
from tests.test_secops_response_pg import _until_blocked

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean", "secops_on")]

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
BOOT = "a" * 32
CONFIG = {
    "split_tokens": True,
    "canaries_configured": True,
    "spread_alert_on": True,
    "spread_limit_on": False,
}


def _report(api: int) -> Report:
    return Report(
        "ok",
        BOOT,
        {"api": api, "worker": 0, "app": 0},
        {"family": 0, "totp": 0, "inbound_address": 0, "other": 0},
        {"family": 0},
        CONFIG,
    )


async def _apply(report: Report):
    async with db.SessionLocal() as session:
        deltas = await kms_tripwires.apply_report(session, report, NOW)
        await session.commit()
        return deltas


async def _event_count() -> int:
    async with db.SessionLocal() as session:
        total = await session.scalar(
            select(func.coalesce(func.sum(SecopsEvent.count), 0)).where(
                SecopsEvent.kind == "kms.canary_unwrap"
            )
        )
        return int(total)


async def test_racing_replicas_on_no_row_take_a_delta_once(pg_client):
    """No row exists to lock, so only the advisory lock stops two inserts or a doubled delta."""
    results = await asyncio.gather(*(_apply(_report(3)) for _ in range(6)))

    assert all(deltas.canary == {"api": 3} for deltas in results)
    assert await _event_count() == 3
    async with db.SessionLocal() as session:
        stored = await state.read_kms(session)
    assert stored["pending"]["canary"] == {"api": 3}


async def test_a_settle_racing_an_overlapping_reading_keeps_its_delta(pg_client, monkeypatch):
    """A tick that outran the lock's TTL settles while the next tick reads. Unserialised, the settle
    writes back the pending it read first and drops the newer reading's delta, which a crash of
    that tick would then never redeliver."""
    await _apply(_report(3))
    settling: contextvars.ContextVar[bool] = contextvars.ContextVar("settling", default=False)
    read_its_pending, released = asyncio.Event(), asyncio.Event()
    real_read = state.read_kms

    # Paused right after its read, so a settle that reads before it serialises lets the reading in.
    async def read(session):
        stored = await real_read(session)
        if settling.get():
            read_its_pending.set()
            await released.wait()
        return stored

    monkeypatch.setattr(state, "read_kms", read)

    async def settle() -> None:
        settling.set(True)
        async with db.SessionLocal() as session:
            await kms_tripwires.settle(session, set())
            await session.commit()

    async with asyncio.timeout(30):
        settled = asyncio.create_task(settle())
        await read_its_pending.wait()
        reading = asyncio.create_task(_apply(_report(5)))
        await _until_blocked(reading)
        released.set()
        await settled
        deltas = await reading

    assert deltas.canary == {"api": 2}
    async with db.SessionLocal() as session:
        stored = await state.read_kms(session)
    assert stored["pending"]["canary"] == {"api": 2}
    assert await _event_count() == 5


async def test_a_repeat_landing_in_the_same_bucket_conflicts_on_postgres(pg_client):
    await _apply(_report(2))
    async with db.SessionLocal() as session:
        stored = await state.read_kms(session)
        await state.write_kms(session, {**stored, "canary": {"api": 0, "worker": 0, "app": 0}})
        await session.commit()

    await _apply(_report(2))

    assert await _event_count() == 2


async def test_a_killed_tick_redelivers_onto_one_alert_on_postgres(pg_client, monkeypatch):
    class KeyService:
        async def tripwires_async(self):
            return {
                "boot_id": BOOT,
                "canary": {"api": 1, "worker": 0, "app": 0},
                "spread": {"family": 0, "totp": 0, "inbound_address": 0, "other": 0},
                "spread_limit": {"family": 0},
                "config": CONFIG,
            }

        async def wrap_async(self, dek, *, aad, owner_id=None):
            return dek

        async def unwrap_async(self, wrapped, *, aad, owner_id=None):
            return wrapped

    service = KeyService()
    monkeypatch.setattr(get_settings(), "kms_backend", "service")
    monkeypatch.setattr(kms_tripwires, "get_kms", lambda: service)
    monkeypatch.setattr(sensors, "get_kms", lambda: service)

    async def killed(_session, _failed):
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(kms_tripwires, "settle", killed)
        with pytest.raises(asyncio.CancelledError):
            await run_tick(now=NOW)

    assert (await run_tick(now=NOW.replace(minute=1))).failed_rules == ()

    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(SecopsAlert).where(SecopsAlert.rule_id == "exfil.key_canary")
            )
        )
    assert [(row.occurrences, row.severity) for row in rows] == [(2, "critical")]
