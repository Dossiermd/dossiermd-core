"""Shared test fixtures for quota/family-creation cases."""

from __future__ import annotations

import uuid


async def _second_family(user_id: uuid.UUID, name: str, *, with_self: bool) -> tuple[str, str]:
    """A second family for one login, made through the internal creator (key + one-time phrase +
    owner membership), its keys held by a device of the test. Returns its id and phrase."""
    from app import db
    from app.models.family import FamilyMember
    from app.models.user import User
    from app.security.recovery import prepare_recovery_wrap
    from app.services.units import UnitCreationPurpose, create_unit
    from tests.device_transport import family_key_on_a_device

    prepared = await prepare_recovery_wrap(uuid.uuid4())
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        family, phrase = await create_unit(
            session,
            owner=user,
            name=name,
            is_personal=False,
            self_member_name=None,
            purpose=UnitCreationPurpose.move_out,
            prepared=prepared,
            prepared_key=await family_key_on_a_device(prepared, user_id),
        )
        family_id = str(family.id)
        if with_self:
            session.add(
                FamilyMember(
                    family_id=family.id,
                    user_id=user_id,
                    is_self=True,
                    display_name=user.display_name,
                )
            )
        await session.commit()
        return family_id, phrase


async def legacy_second_family(client, token: str, name: str, *, with_self: bool = True) -> str:
    """A trusted fixture for a login holding two families. The quota core made the patient
    POST /units create only an account's first family; tests that need the old shape build
    it through the internal creator, optionally with the owner's self-person."""
    me = (await client.get("/me", headers={"Authorization": f"Bearer {token}"})).json()
    family_id, _phrase = await _second_family(uuid.UUID(me["id"]), name, with_self=with_self)
    return family_id


async def family_owner(family_id) -> uuid.UUID:
    """The family's owner login: the initiating actor a test passes to a person-producing
    portable import run under a worker principal (the quota core refuses an unattributed one)."""
    from sqlalchemy import select

    from app import db
    from app.models.family import Membership, Role

    async with db.SessionLocal() as session:
        owner = await session.scalar(
            select(Membership.user_id)
            .where(Membership.family_id == uuid.UUID(str(family_id)), Membership.role == Role.owner)
            .order_by(Membership.created_at)
            .limit(1)
        )
    # A bare fixture family with no login: attribute to a fresh actor (the counter row is
    # FK-free abuse metadata, so this only gives the test its own daily allowance).
    return owner if owner is not None else uuid.uuid4()


class _LegacyUnitResponse:
    """The shape a test read from the old POST /units 201 (UnitCreated)."""

    status_code = 201

    def __init__(self, body: dict) -> None:
        self._body = body
        self.text = str(body)

    def json(self) -> dict:
        return self._body


async def legacy_create_unit(
    client, path: str, *, json: dict, headers: dict
) -> _LegacyUnitResponse:
    """Stand-in for the former ``POST /units`` an EXISTING member could call to make an
    extra family (now refused with 409 ``family_already_exists``). Tests of multi-family
    accounts (profile mirroring, cross-family scoping) build the same shape through
    the internal creator: owner membership, a key with a one-time phrase and the owner's
    self-person, as the old endpoint did. Never a production path."""
    assert path == "/units"
    me = (await client.get("/me", headers=headers)).json()
    family_id, phrase = await _second_family(uuid.UUID(me["id"]), json["name"], with_self=True)
    return _LegacyUnitResponse(
        {
            "id": family_id,
            "name": json["name"],
            "is_personal": False,
            "role": "owner",
            "pending_role": None,
            "recovery_code": phrase,
        }
    )
