"""Real DEK rotation cannot resurrect a retired connector's wiped credentials."""

import asyncio

import pytest
from sqlalchemy import text

import app.db as db
from app.models.integration import Integration
from app.security import locks, rotation
from app.security.principal import Principal
from app.services import oauth_health
from app.worker import main as worker
from tests.key_change_helpers import change_family_keys
from tests.test_oauth_sync import _make_integration
from tests.test_profile_sync_permissions import mirror_case

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]


@pytest.mark.parametrize("rotation_first", [False, True])
async def test_retirement_serializes_with_dek_rotation(
    pg_race, pg_client, monkeypatch, frozen_app_clock, rotation_first
):
    _, fid, mid, _, uid = await mirror_case(pg_client)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    # The sweep retires EVERY switched-off connector, and this lane's database keeps earlier
    # tests' rows: drain them first so the counts below are this connector's alone.
    await worker.retire_switched_off_integrations({})
    iid = await _make_integration(
        str(fid),
        str(mid),
        {"access_token": "synthetic", "refresh_token": "synthetic"},
        "strava",
        connected_by_user_id=uid,
    )
    gate = pg_race.checkpoint("first-crypto-lock")
    gate.start.set()
    attempting = asyncio.Event()
    pids = {}
    worker_lock, rotation_lock = (
        locks.acquire_family_crypto_lock,
        rotation.acquire_family_crypto_lock,
    )

    def tracked(original, name):
        async def acquire(session, family_id, **kwargs):
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            if name == "retire":
                attempting.set()
            result = await original(session, family_id, **kwargs)
            if result and ((name == "rotate") == rotation_first) and not gate.arrived.is_set():
                await gate.pause()
            return result

        return acquire

    monkeypatch.setattr(
        "app.security.locks.acquire_family_crypto_lock", tracked(worker_lock, "retire")
    )
    monkeypatch.setattr(rotation, "acquire_family_crypto_lock", tracked(rotation_lock, "rotate"))

    async def rotate(lock_timeout_ms=None):
        async with pg_race.participant("rotate-connector") as participant:
            if lock_timeout_ms is not None:
                # The app engine bounds lock waits (db_lock_timeout_ms); a race participant
                # needs the same bound to see rotation refuse as "busy".
                await participant.session.execute(
                    text(f"SET LOCAL lock_timeout = '{int(lock_timeout_ms)}ms'")
                )
            await change_family_keys(participant.session, fid, Principal.worker("test"))
            await participant.session.commit()

    if rotation_first:

        async def retire():
            await gate.arrived.wait()
            task = asyncio.create_task(worker.retire_switched_off_integrations({}))
            try:
                await attempting.wait()
                await pg_race.assert_blocked(pids["retire"], pids["rotate"])
                gate.release.set()
                assert await task == 1
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        await pg_race.run(rotate, retire)
    else:

        async def retire():
            assert await worker.retire_switched_off_integrations({}) == 1

        async def busy_rotation():
            await gate.arrived.wait()
            # Rotation's bounded lock wait expires as "busy" before any credential read,
            # then the operator can retry after retirement commits.
            try:
                with pytest.raises(RuntimeError, match="busy"):
                    await rotate(lock_timeout_ms=300)
                async with pg_race.observer() as observer:
                    assert (await observer.get(Integration, iid)).status == "active"
            finally:
                gate.release.set()

        await pg_race.run(retire, busy_rotation)
        await rotate()

    async with pg_race.observer() as observer:
        row = await observer.get(Integration, iid)
        assert row.status == oauth_health.STATUS_DISCONTINUED
        assert await oauth_health._load_bundle(observer, row, Principal.worker("test")) == {}
    assert await worker.retire_switched_off_integrations({}) == 0
