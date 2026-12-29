"""A sync that holds the family lock while a graduation link is made leaves nothing the link
can't open: the link waits for the sync, then opens what it stored."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text

from app import db
from app.models.family_key import VaultBatch
from app.security.boundary import open_public_family_cipher
from tests.test_creator_access_pg import WAIT_S, _tasks
from tests.test_tno_account_invitations import _person
from tests.test_tno_v3_sealed_names import _vault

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


async def test_a_link_made_during_a_sync_leaves_no_entry_waiting(pg_race, pg_client):
    v = await _vault(pg_client, f"grad-race-{uuid.uuid4().hex}@example.com")
    person = await _person(v, "Grown Kid")
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    async with db.SessionLocal() as sync:
        async with open_public_family_cipher(sync, v.fid, member_id=uuid.UUID(person)):
            pass
        holder = await sync.scalar(text("SELECT pg_backend_pid()"))
        inviting = pg_client.post(
            path, headers=v.headers("POST", path), json={"email": "grad-race-kid@example.com"}
        )
        async with _tasks(inviting) as made:
            await _until_blocked_by(holder)
            await sync.commit()
            answer = await asyncio.wait_for(made[0], WAIT_S)
    assert answer.status_code == 201, answer.text

    async with db.SessionLocal() as sync:
        async with open_public_family_cipher(sync, v.fid, member_id=uuid.UUID(person)):
            pass
        await sync.commit()
        [wrap] = await sync.scalars(
            select(VaultBatch.graduation_wrap).where(VaultBatch.family_id == v.fid)
        )
    assert wrap is not None


@pytest.mark.foundation_redis
async def test_graduation_invite_admission(pg_race, pg_client, monkeypatch):
    await _assert_admission(pg_client, monkeypatch, resend=False)


@pytest.mark.foundation_redis
async def test_graduation_resend_admission(pg_race, pg_client, monkeypatch):
    await _assert_admission(pg_client, monkeypatch, resend=True)


async def _assert_admission(pg_client, monkeypatch, *, resend: bool) -> None:
    """The reviewed row's evidence: the real admission script on real Redis, through the real
    route. A refusal comes before the sharing proof is spent and before anything is unsealed."""
    import os

    from redis.asyncio import Redis

    from app.api import units as units_api
    from app.deps import get_redis
    from app.main import app
    from app.services.cost_admission import GRADUATION_INVITE_FAMILY_LIMIT

    if not os.environ.get("DM_TEST_REDIS_URL"):
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    v = await _vault(pg_client, f"grad-admission-{uuid.uuid4().hex}@example.com")
    person = await _person(v, "Grown Kid")
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    body = {"email": "grad-admission-kid@example.com"}
    key = f"rl:graduation-invite:family:{v.fid}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            made = await pg_client.post(path, headers=v.headers("POST", path), json=body)
            assert made.status_code == 201, made.text
            assert await redis.hget(key, "count") == b"1"
            await redis.hset(key, "count", GRADUATION_INVITE_FAMILY_LIMIT)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            if resend:
                path = f"/units/{v.fid}/invitations/{made.json()['id']}/resend"
            monkeypatch.setattr(units_api, "_prove_sharing_then_lock", forbidden)
            monkeypatch.setattr(units_api, "fold_pending_batches_for_read", forbidden)
            refused = await pg_client.post(
                path, headers=v.headers("POST", path), json=None if resend else body
            )
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous
