"""A keyed quick log takes the family lock before its receipt.

The receipt's INSERT takes FOR KEY SHARE on the caller's ``users`` row. A family cut locks that
row FOR UPDATE to make the caller the new owner, while it holds the family lock. A quick log that
held its receipt while it waited for the family lock would deadlock with that cut."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text

from app import db
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from tests.test_creator_access_pg import WAIT_S, _tasks
from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_idempotency_subject import QUICK_LOGS, _quick_log

pytestmark = [pytest.mark.pg_race, pytest.mark.asyncio]


async def _until_blocked_by(holder: int) -> None:
    async with db.SessionLocal() as observer:
        async with asyncio.timeout(WAIT_S):
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder},
            ):
                await observer.commit()
                await asyncio.sleep(0.02)


@pytest.mark.parametrize("kind", QUICK_LOGS)
async def test_a_quick_log_waits_for_a_cut_without_a_deadlock(pg_race, pg_client, kind):
    token, family, member = await _ctx(pg_client, f"quick-log-lock-{uuid.uuid4().hex}@example.com")
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    method, url, body = await _quick_log(pg_client, token, family, kind, member)

    async with db.SessionLocal() as cut:
        await acquire_family_crypto_lock(cut, uuid.UUID(family), blocking=True)
        holder = await cut.scalar(text("SELECT pg_backend_pid()"))
        headers = _idem(token, "quick-log-lock-0001")
        async with _tasks(pg_client.request(method, url, json=body, headers=headers)) as logging:
            await _until_blocked_by(holder)
            # What ``validate_successor`` and ``auto_promote_owner`` do for a co-member.
            async with asyncio.timeout(WAIT_S):
                await cut.execute(select(User.id).where(User.id == user_id).with_for_update())
            await cut.commit()
            answer = await asyncio.wait_for(logging[0], WAIT_S)
    assert answer.status_code in (200, 201), answer.text
