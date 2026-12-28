"""Real lock probes while erasure's recovery derivation is parked."""

import asyncio
import os
import threading
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.user import User
from app.security import recovery
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.xwing import xwing_keygen_derand
from app.services.erasure.cut import MembershipChangedError, cut_family, cut_person
from app.services.units import detach_login
from tests.crypto_write_cases import assert_cells_current, seed_crypto_family, write_record
from tests.key_change_helpers import change_family_keys


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("operation", ["family", "person", "detach"])
@pytest.mark.parametrize("change", ["rotation", "membership"])
async def test_erasure_kdf_releases_crypto_and_target_rows_and_fences_candidates(
    pg_race, monkeypatch, operation, change
):
    async with pg_race.observer() as session:
        seed = await seed_crypto_family(session)
        cells = await write_record(session, seed)
        user = User(
            email=f"{uuid.uuid4()}@example.com",
            password_hash="unused",
            display_name="Synthetic",
            pub_user_kem=xwing_keygen_derand(os.urandom(32)).public_key,
        )
        session.add(user)
        await session.flush()
        uid = user.id
        (await session.get(FamilyMember, seed.member_id)).user_id = uid
        session.add(Membership(user_id=uid, family_id=seed.family_id, role=Role.owner))
        await session.commit()
    competing = await recovery.prepare_recovery_wrap(seed.family_id, family_engine=pg_race.engine)
    entered, release = threading.Event(), threading.Event()
    real_derive, real_prepare = recovery.derive_recovery_key, recovery.prepare_recovery_wrap
    materials, destinations = [], []

    def parked_derive(*args):
        entered.set()
        if not release.wait(10):
            raise RuntimeError("test checkpoint was not released")
        return real_derive(*args)

    async def capture(*args, **kwargs):
        destinations.append(args[0])
        material = await real_prepare(*args, **kwargs)
        materials.append(material)
        return material

    monkeypatch.setattr(recovery, "derive_recovery_key", parked_derive)
    monkeypatch.setattr(recovery, "prepare_recovery_wrap", capture)
    async with AsyncSession(pg_race.engine, expire_on_commit=False) as session:

        async def erase():
            try:
                if operation == "family":
                    await cut_family(
                        session, seed.family_id, requested_by=uid, via="self", actor_id=str(uid)
                    )
                elif operation == "person":
                    await cut_person(
                        session,
                        seed.family_id,
                        member_id=seed.member_id,
                        stays="nothing",
                        new_owner_user_id=None,
                        via="self",
                        actor_id=str(uid),
                    )
                else:
                    await detach_login(
                        session,
                        seed.family_id,
                        uid,
                        actor_id=str(uid),
                        reason="orphan",
                        reprovision=True,
                    )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

        task = asyncio.create_task(erase())
        try:
            async with asyncio.timeout(10):
                while not entered.is_set():
                    await asyncio.sleep(0)
            async with pg_race.observer() as probe:
                for family_id in sorted([seed.family_id, *destinations]):
                    assert await acquire_family_crypto_lock(probe, family_id)
                for model, row_id in (
                    (Family, seed.family_id),
                    (FamilyMember, seed.member_id),
                    (User, uid),
                ):
                    assert (
                        await probe.scalar(
                            select(model.id).where(model.id == row_id).with_for_update(nowait=True)
                        )
                        is not None
                    )
                assert not await probe.scalar(select(Family.id).where(Family.id.in_(destinations)))
                assert not await probe.scalar(
                    select(ErasureRequest.id).where(
                        ErasureRequest.target_family_id == seed.family_id
                    )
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
                else:
                    await acquire_family_crypto_lock(competitor, seed.family_id, blocking=True)
                    other = User(
                        email=f"{uuid.uuid4()}@example.com",
                        password_hash="unused",
                        display_name="Synthetic co-member",
                    )
                    competitor.add(other)
                    await competitor.flush()
                    competitor.add(
                        Membership(user_id=other.id, family_id=seed.family_id, role=Role.member)
                    )
                await competitor.commit()
            release.set()
            if change == "membership":
                with pytest.raises(MembershipChangedError):
                    await asyncio.wait_for(task, 10)
            else:
                await asyncio.wait_for(task, 10)
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            competing.close()
    assert materials and all(
        material._closed and not any(material.derived_key) for material in materials
    )
    async with pg_race.observer() as observer:
        family_id = await observer.scalar(
            select(Membership.family_id).where(Membership.user_id == uid)
        )
        assert (
            family_id == seed.family_id if change == "membership" else family_id != seed.family_id
        )
        assert await observer.scalar(select(FamilyKey.id).where(FamilyKey.family_id == family_id))
        if operation != "family" or change == "membership":
            await assert_cells_current(observer, seed.family_id, cells)
