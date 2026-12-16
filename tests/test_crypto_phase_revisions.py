"""Fresh authorization and source rows after an unlocked preparation phase."""

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app import db
from app.api.assistant import _load_thread
from app.deps import CurrentUser, refresh_current_user
from app.models.assistant import AssistantThread
from app.models.device import UserDevice
from app.models.family import Membership
from app.models.user import User
from app.security.principal import Principal
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.security_foundation


async def test_refresh_rejects_a_device_revoked_while_preparation_was_unlocked(client):
    _, family_id, _ = await _ctx(client, "phase-device@example.com")
    async with db.SessionLocal() as session:
        user_id = await session.scalar(
            select(Membership.user_id).where(
                Membership.family_id == uuid.UUID(family_id),
            )
        )
        user = await session.get(User, user_id)
        device = UserDevice(
            user_id=user_id,
            client_device_id="phase_device_001",
            last_seen_at=datetime.datetime.now(datetime.UTC),
        )
        session.add(device)
        await session.commit()
        current = CurrentUser(user, Principal.user(str(user_id)), device_id=device.id)
        async with db.SessionLocal() as competing:
            await competing.execute(
                update(UserDevice)
                .where(UserDevice.id == device.id)
                .values(
                    revoked_at=datetime.datetime.now(datetime.UTC),
                )
            )
            await competing.commit()
        with pytest.raises(HTTPException) as refused:
            await refresh_current_user(session, current)
        assert refused.value.status_code == 401
        assert refused.value.detail["code"] == "device_revoked"


async def test_thread_reload_rejects_a_cached_thread_deleted_during_generation(client):
    token, family_id, member_id = await _ctx(client, "phase-thread@example.com")
    created = await client.post(
        f"/families/{family_id}/assistant/threads",
        headers=_auth(token),
        json={"member_id": member_id},
    )
    assert created.status_code == 201, created.text
    thread_id = uuid.UUID(created.json()["id"])
    family_id = uuid.UUID(family_id)
    async with db.SessionLocal() as session:
        user_id = await session.scalar(
            select(Membership.user_id).where(
                Membership.family_id == family_id,
            )
        )
        user = await session.get(User, user_id)
        current = CurrentUser(user, Principal.user(str(user_id)))
        thread = await session.get(AssistantThread, thread_id)
        assert await _load_thread(session, family_id, thread.id, current) is thread
        await session.commit()
        async with db.SessionLocal() as competing:
            await competing.execute(delete(AssistantThread).where(AssistantThread.id == thread.id))
            await competing.commit()
        with pytest.raises(HTTPException) as refused:
            await _load_thread(session, family_id, thread.id, current)
        assert refused.value.status_code == 404
