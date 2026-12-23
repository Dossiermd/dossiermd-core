"""A login left without a family gets a unit of its own, with keys only its device can open.

Before the fix the paths that go through ``detach_login`` asked for the older key custody,
which ``DM_TNO_MODE=enforce`` refuses: leaving a family, or having one's person erased there,
answered 500 and nothing changed.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

import app.db as appdb
from app.config import get_settings
from app.models.family import FamilyMember, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.user import User
from app.security.boundary import CUSTODY_TNO_V3
from app.security.envelope import unwrap_key_from_xwing
from app.security.xwing import xwing_keygen_derand
from app.services.erasure.cut import cut_family, cut_person
from app.services.units import UnitCreationPurpose, create_unit, detach_login
from tests.test_tno_account_support import register

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"


@pytest.fixture(autouse=True)
def _enforced(monkeypatch):
    monkeypatch.setattr(get_settings(), "tno_mode", "enforce")


async def _member_of(client) -> tuple[dict, dict]:
    """``guest`` belongs to ``owner``'s family only, with a person record there."""
    owner = await register(client, email="stays@example.com", password=PASSWORD)
    guest = await register(client, email="leaves@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        membership = await db.scalar(
            select(Membership).where(Membership.user_id == guest["user_id"])
        )
        await db.delete(membership)
        for person in await db.scalars(
            select(FamilyMember).where(FamilyMember.user_id == guest["user_id"])
        ):
            person.user_id = None
        await db.flush()
        db.add(Membership(family_id=owner["family_id"], user_id=guest["user_id"], role=Role.member))
        db.add(
            FamilyMember(
                family_id=owner["family_id"],
                user_id=guest["user_id"],
                is_self=True,
                display_name="",
            )
        )
        await db.commit()
    return owner, guest


async def _assert_own_unit(guest: dict, old_family_id) -> None:
    async with appdb.SessionLocal() as db:
        membership = (
            await db.scalars(select(Membership).where(Membership.user_id == guest["user_id"]))
        ).one()
        assert membership.role is Role.owner and membership.family_id != old_family_id
        key = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == membership.family_id))
        assert key.custody_mode == CUSTODY_TNO_V3 and key.wrapped_dek == b""
        # Nobody saw the new unit's phrase, so nobody is recorded as holding it.
        assert key.recovery_holder_user_id is None
        wrap = (
            await db.scalars(
                select(FamilyMemberKey).where(FamilyMemberKey.family_id == membership.family_id)
            )
        ).one()
        assert wrap.user_id == guest["user_id"]
        pair = xwing_keygen_derand(guest["xwing_seed"])
        aad = f"fmk:v3:{membership.family_id}:{guest['user_id']}:1".encode()
        assert len(unwrap_key_from_xwing(pair, wrap.wrapped_vk, aad=aad)) == 128


async def test_a_detached_login_gets_a_unit_its_device_can_open(client):
    owner, guest = await _member_of(client)
    async with appdb.SessionLocal() as db:
        await detach_login(
            db,
            owner["family_id"],
            guest["user_id"],
            actor_id=str(guest["user_id"]),
            reason="orphan",
            reprovision=True,
        )
        await db.commit()
    await _assert_own_unit(guest, owner["family_id"])


async def test_erasing_a_logins_person_gives_the_login_a_unit_its_device_can_open(client):
    owner, guest = await _member_of(client)
    async with appdb.SessionLocal() as db:
        await cut_person(
            db,
            owner["family_id"],
            user_id=guest["user_id"],
            stays="nothing",
            new_owner_user_id=None,
            via="self",
            actor_id=str(guest["user_id"]),
        )
        await db.commit()
    await _assert_own_unit(guest, owner["family_id"])


@pytest.mark.parametrize("cut", ["login", "family"])
async def test_a_login_without_a_device_key_is_left_without_a_family(client, cut):
    """It could never open one, and nobody would have seen the recovery phrase."""
    owner, guest = await _member_of(client)
    async with appdb.SessionLocal() as db:
        (await db.get(User, guest["user_id"])).pub_user_kem = None
        await db.commit()
    async with appdb.SessionLocal() as db:
        if cut == "login":
            await detach_login(
                db,
                owner["family_id"],
                guest["user_id"],
                actor_id=str(owner["user_id"]),
                reason="orphan",
                reprovision=True,
            )
        else:
            await cut_family(
                db,
                owner["family_id"],
                requested_by=owner["user_id"],
                via="owner",
                actor_id=str(owner["user_id"]),
            )
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert not list(
            await db.scalars(select(Membership).where(Membership.user_id == guest["user_id"]))
        )


async def test_a_unit_is_refused_for_a_login_without_a_device_key(client):
    """A password sign-up finished after the switch to enforce must not leave an account
    whose family nobody can open."""
    _owner, guest = await _member_of(client)
    async with appdb.SessionLocal() as db:
        user = await db.get(User, guest["user_id"])
        user.pub_user_kem = None
        await db.commit()
        with pytest.raises(RuntimeError, match="without a device key"):
            await create_unit(
                db,
                owner=user,
                name="Unit",
                is_personal=False,
                self_member_name=None,
                purpose=UnitCreationPurpose.move_out,
            )
