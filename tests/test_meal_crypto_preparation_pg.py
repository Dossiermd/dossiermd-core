"""Real-store lock and revision probes through the meal upload orchestrator."""

import asyncio
import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.nutrition import MealPhoto
from app.security import recovery
from app.security.locks import acquire_family_crypto_lock
from app.services import image_sanitize, meal_photo
from tests.key_change_helpers import change_family_keys
from tests.test_meal_crypto_preparation import ORIGINAL, PREPARED, run_upload, seed_upload

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("change", ["unchanged", "rotation", "member", "viewer", "quota"])
async def test_meal_photo_sanitize_finite_quota_keeps_locks_available(pg_race, monkeypatch, change):
    async with pg_race.observer() as session:
        seed, current = await seed_upload(session)
    material = await recovery.prepare_recovery_wrap(seed.family_id, family_engine=pg_race.engine)
    arrived, release = asyncio.Event(), asyncio.Event()
    preparation_unlocked = []
    async with AsyncSession(pg_race.engine, expire_on_commit=False) as operation:

        async def sanitize(data, *, family_id):
            assert data == ORIGINAL
            preparation_unlocked.append(not operation.in_transaction())
            arrived.set()
            await release.wait()
            return PREPARED

        monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", sanitize)
        task = asyncio.create_task(run_upload(operation, seed, current))
        try:
            async with asyncio.timeout(10):
                await arrived.wait()
                async with pg_race.observer() as probe:
                    assert await acquire_family_crypto_lock(probe, seed.family_id)
                    family = await probe.scalar(
                        select(Family)
                        .where(Family.id == seed.family_id)
                        .with_for_update(nowait=True)
                    )
                    # Unlimited units skip the quota row lock and cannot prove this seam.
                    assert family.storage_quota_bytes == 4096
                    assert (
                        await probe.scalar(
                            select(FamilyMember.id)
                            .where(FamilyMember.id == seed.member_id)
                            .with_for_update(nowait=True)
                        )
                        == seed.member_id
                    )
                    assert (
                        await probe.scalar(
                            select(func.count())
                            .select_from(MealPhoto)
                            .where(MealPhoto.family_id == seed.family_id)
                        )
                        == 0
                    )
                    await probe.rollback()
                assert preparation_unlocked == [True]
                async with pg_race.observer() as competitor:
                    assert await acquire_family_crypto_lock(competitor, seed.family_id)
                    if change == "rotation":
                        await change_family_keys(
                            competitor, seed.family_id, current.principal, prepared=material
                        )
                    elif change == "member":
                        await competitor.execute(
                            update(FamilyMember)
                            .where(FamilyMember.id == seed.member_id)
                            .values(erasure_requested_at=datetime.datetime(2026, 1, 15))
                        )
                    elif change == "viewer":
                        await competitor.execute(
                            update(Membership)
                            .where(Membership.family_id == seed.family_id)
                            .values(role=Role.viewer)
                        )
                    elif change == "quota":
                        await competitor.execute(
                            update(Family)
                            .where(Family.id == seed.family_id)
                            .values(storage_quota_bytes=0)
                        )
                    await competitor.commit()
                release.set()
                if change in {"member", "viewer", "quota"}:
                    with pytest.raises(HTTPException) as caught:
                        await task
                    assert (
                        caught.value.status_code
                        == {"member": 404, "viewer": 403, "quota": 413}[change]
                    )
                    await operation.rollback()
                else:
                    result = await task
                    async with pg_race.observer() as observer:
                        photo = await observer.get(MealPhoto, result.id)
                        assert (
                            await meal_photo.read_meal_photo(observer, photo, current.principal)
                            == PREPARED.jpeg
                        )
                        version = await observer.scalar(
                            select(FamilyKey.key_version).where(
                                FamilyKey.family_id == seed.family_id
                            )
                        )
                        assert version == (2 if change == "rotation" else 1)
                async with pg_race.observer() as observer:
                    count = await observer.scalar(
                        select(func.count())
                        .select_from(MealPhoto)
                        .where(MealPhoto.family_id == seed.family_id)
                    )
                    assert count == (1 if change in {"unchanged", "rotation"} else 0)
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            material.close()
