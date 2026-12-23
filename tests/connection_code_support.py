"""Fictional connection-code cases shared by HTTP and real-store tests."""

from dataclasses import dataclass

import pytest_asyncio

from tests.session_cases import issue_access
from tests.test_connections import _auth, _register, _unit_id


async def mint_for(client, family_id: str, headers: dict[str, str]) -> str:
    response = await client.post(f"/units/{family_id}/connection-code", headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["code"]


@dataclass
class CodeCase:
    client: object
    source_id: str
    target_id: str
    source_headers: dict[str, str]
    target_headers: dict[str, str]

    async def mint(self):
        response = await self.client.post(
            f"/units/{self.target_id}/connection-code", headers=self.target_headers
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def request(self, raw, **extra):
        return await self.client.post(
            f"/units/{self.source_id}/connections",
            json={"connection_code": raw, **extra},
            headers=self.source_headers,
        )

    async def status(self):
        return await self.client.get(
            f"/units/{self.target_id}/connection-code", headers=self.target_headers
        )

    async def stop(self):
        return await self.client.delete(
            f"/units/{self.target_id}/connection-code", headers=self.target_headers
        )


async def make_code_case(client):
    source = await _register(client, "code-source@example.com")
    target = await _register(client, "code-target@example.com")
    return CodeCase(
        client,
        await _unit_id(client, source["access_token"]),
        await _unit_id(client, target["access_token"]),
        _auth(source["access_token"]),
        _auth(target["access_token"]),
    )


@pytest_asyncio.fixture
async def codes(client):
    return await make_code_case(client)


@pytest_asyncio.fixture
async def real_codes(client, real_auth_redis):
    from app.deps import get_redis
    from app.main import app

    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    return await make_code_case(client)


async def seed_owner(session, *, family_id=None):
    """Seed a fictional owner without spending public registration admission."""
    from uuid import uuid4

    from app.models.family import Family, FamilyMember, Membership, Role
    from app.models.user import User

    user_id = uuid4()
    if family_id is None:
        family_id = uuid4()
        session.add(Family(id=family_id, name="Fictional code household"))
    session.add(
        User(
            id=user_id,
            email=f"code-{user_id.hex}@example.com",
            display_name="Code test",
            password_hash="unused-no-password-login",
        )
    )
    await session.flush()
    session.add(Membership(user_id=user_id, family_id=family_id, role=Role.owner))
    session.add(
        FamilyMember(family_id=family_id, user_id=user_id, display_name="Code test", is_self=True)
    )
    await session.flush()
    return family_id, user_id


async def seed_admin(session, *, family_id=None):
    """A seeded owner and the headers of a session they are signed in to."""
    family_id, user_id = await seed_owner(session, family_id=family_id)
    return family_id, user_id, _auth(await issue_access(user_id))


@dataclass
class CodePair:
    source_id: object
    target_id: object
    source_user_id: object
    target_user_id: object
    raw: str


async def current_for(session, user_id):
    from app.deps import CurrentUser
    from app.models.user import User
    from app.security.principal import Principal

    return CurrentUser(await session.get(User, user_id), Principal.user(str(user_id)))


@pytest_asyncio.fixture
async def code_pair(pg_race, source_first):
    from uuid import uuid4

    from sqlalchemy import delete, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models.audit import AuditLog
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.models.family import Family
    from app.models.user import User
    from app.services.connection_codes import mint_connection_code

    ids = sorted([uuid4(), uuid4()])
    source_id, target_id = ids if source_first else reversed(ids)
    sessions = async_sessionmaker(pg_race.engine, expire_on_commit=False)
    async with sessions() as session:
        session.add_all(
            [Family(id=source_id, name="Race source"), Family(id=target_id, name="Race target")]
        )
        await session.flush()
        _, source_user = await seed_owner(session, family_id=source_id)
        _, target_user = await seed_owner(session, family_id=target_id)
        issued = await mint_connection_code(
            session, family_id=target_id, current=await current_for(session, target_user)
        )
        await session.commit()
    try:
        yield CodePair(source_id, target_id, source_user, target_user, issued.code)
    finally:
        async with sessions() as session:
            requests = (
                await session.scalars(
                    select(ErasureRequest.id).where(
                        ErasureRequest.target_family_id.in_([source_id, target_id])
                    )
                )
            ).all()
            if requests:
                await session.execute(
                    delete(ErasureSideEffect).where(ErasureSideEffect.request_id.in_(requests))
                )
                await session.execute(delete(ErasureRequest).where(ErasureRequest.id.in_(requests)))
            await session.execute(
                delete(AuditLog).where(AuditLog.family_id.in_([source_id, target_id]))
            )
            await session.execute(delete(Family).where(Family.id.in_([source_id, target_id])))
            await session.execute(delete(User).where(User.id.in_([source_user, target_user])))
            await session.commit()
