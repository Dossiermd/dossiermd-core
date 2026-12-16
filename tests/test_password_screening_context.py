"""Password policy checks the current profile when credential preparation finishes."""

import uuid

import pytest
from sqlalchemy import update

from app import db
from app.api import auth
from app.models.user import User
from app.security.passwords import hash_password_async
from app.security.tokens import create_token


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["reset", "change"])
async def test_password_rechecks_profile_context_after_preparation(client, monkeypatch, operation):
    email = f"reset-context-{uuid.uuid4().hex}@example.com"
    old_hash = await hash_password_async("independent initial password")
    async with db.SessionLocal() as session:
        user = User(email=email, display_name="OriginalName", password_hash=old_hash)
        session.add(user)
        await session.commit()
        user_id = user.id
    token = create_token(
        str(user_id),
        "reset",
        token_version=0,
        pwf=auth._pw_fingerprint(old_hash),
        em=auth._email_fingerprint(email),
    )
    original = auth.lock_credential_user

    async def changed_context(session, *args, **kwargs):
        # Deterministically model a profile commit between screening and the
        # credential refresh; the PostgreSQL twin proves real row contention.
        await session.execute(
            update(User).where(User.id == user_id).values(display_name="UpdatedName"),
            execution_options={"synchronize_session": False},
        )
        await session.commit()
        return await original(session, *args, **kwargs)

    monkeypatch.setattr(auth, "lock_credential_user", changed_context)
    if operation == "reset":
        response = await client.post(
            "/auth/reset-password", json={"token": token, "new_password": "UpdatedName2026!!"}
        )
    else:
        response = await client.post(
            "/auth/change-password",
            headers={
                "Authorization": "Bearer " + create_token(str(user_id), "access", token_version=0)
            },
            json={
                "current_password": "independent initial password",
                "new_password": "UpdatedName2026!!",
            },
        )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "password_contains_context"
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.password_hash == old_hash
        assert user.token_version == 0
        assert user.email_verified_at is None
