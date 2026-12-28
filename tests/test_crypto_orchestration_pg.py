"""The implemented recovery preparation probes use real KDF and database locks."""

import asyncio
import threading
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family_key import FamilyKey
from app.security import recovery
from app.security.boundary import reissue_recovery_phrase
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from tests.crypto_write_cases import assert_cells_current, seed_crypto_family, write_record
from tests.key_change_helpers import change_family_keys


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("change", ["unchanged", "rotation", "reissue"])
async def test_reissue_kdf_keeps_crypto_and_target_locks_available(pg_race, monkeypatch, change):
    async with pg_race.observer() as session:
        seed = await seed_crypto_family(session)
        cells = await write_record(session, seed)
        await session.commit()
    # Admission is real: prepare the competitor before parking the operation's KDF.
    competing = await recovery.prepare_recovery_wrap(seed.family_id, family_engine=pg_race.engine)
    entered, release = threading.Event(), threading.Event()
    real_derive = recovery.derive_recovery_key
    result_material = []
    real_prepare = recovery.prepare_recovery_wrap

    def parked_derive(*args):
        entered.set()
        if not release.wait(10):
            raise RuntimeError("test checkpoint was not released")
        return real_derive(*args)

    async def capture(*args, **kwargs):
        prepared = await real_prepare(*args, **kwargs)
        result_material.append(prepared)
        return prepared

    monkeypatch.setattr(recovery, "derive_recovery_key", parked_derive)
    monkeypatch.setattr(recovery, "prepare_recovery_wrap", capture)
    async with AsyncSession(pg_race.engine, expire_on_commit=False) as operation:

        async def reissue():
            await reissue_recovery_phrase(operation, seed.family_id, actor_id=str(uuid.uuid4()))
            await operation.commit()

        task = asyncio.create_task(reissue())
        try:
            async with asyncio.timeout(10):
                while not entered.is_set():
                    await asyncio.sleep(0)
            async with pg_race.observer() as probe:
                assert await acquire_family_crypto_lock(probe, seed.family_id)
                assert (
                    await probe.scalar(
                        select(FamilyKey.id)
                        .where(FamilyKey.family_id == seed.family_id)
                        .with_for_update(nowait=True)
                    )
                    is not None
                )
                await probe.rollback()
            async with pg_race.observer() as competitor:
                if change == "rotation":
                    await change_family_keys(
                        competitor,
                        seed.family_id,
                        Principal.worker("crypto-write-test"),
                        prepared=competing,
                    )
                elif change == "reissue":
                    await reissue_recovery_phrase(
                        competitor, seed.family_id, actor_id=str(uuid.uuid4()), prepared=competing
                    )
                await competitor.commit()
            release.set()
            await asyncio.wait_for(task, 10)
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            competing.close()
    assert result_material and all(not any(material.derived_key) for material in result_material)
    async with pg_race.observer() as observer:
        await assert_cells_current(observer, seed.family_id, cells)
