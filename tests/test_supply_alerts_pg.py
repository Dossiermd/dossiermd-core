"""PostgreSQL proof that regimen reads raise a refill alert once and in step with other reads.

SQLite has no advisory lock, so two readers at once are proven here, on the real route:

    DM_TEST_DATABASE_URL=... python -m pytest tests/test_supply_alerts_pg.py
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app import db
from app.security.locks import acquire_family_crypto_read_lock
from app.services import supply
from tests.test_supply_alerts import _kinds, _read, _set_stock
from tests.test_supply_api import _tracked


@pytest.mark.pg_race
async def test_two_reads_at_once_raise_one_alert(pg_client, monkeypatch):
    token, unit_id, _, sid = await _tracked(
        pg_client, f"supply-race-{uuid.uuid4().hex[:12]}@example.com"
    )
    await _set_stock(pg_client, token, unit_id, sid, 0)
    real = supply.find_supply_alerts
    checks = 0
    checking, finish = asyncio.Event(), asyncio.Event()

    async def held(session, family_id, now, principal):
        nonlocal checks
        checks += 1
        created = await real(session, family_id, now, principal)
        checking.set()
        await finish.wait()
        return created

    monkeypatch.setattr(supply, "find_supply_alerts", held)
    # Another member's read holds the family's shared lock throughout, as a phone opening the app
    # sends many reads together. The check must not give way to it.
    async with db.SessionLocal() as reader:
        await acquire_family_crypto_read_lock(reader, uuid.UUID(unit_id))
        first = asyncio.create_task(_read(pg_client, token, unit_id))
        try:
            await asyncio.wait_for(checking.wait(), 20)
            # A second server process remembers nothing of the first one's check.
            supply._recheck_at.clear()
            [row] = await asyncio.wait_for(_read(pg_client, token, unit_id), 20)
            assert row["supply"]["status"] == "out"
            assert (checks, await _kinds(unit_id)) == (1, [])
        finally:
            finish.set()
            await first
    assert await _kinds(unit_id) == [(sid, "supply_out")]
