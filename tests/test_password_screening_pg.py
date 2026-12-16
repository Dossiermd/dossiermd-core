"""Reset proof and context are re-read under a real PostgreSQL credential lock."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select

import app.db as db
from app.api import auth as auth_api
from app.models.user import User
from app.security import password_policy
from app.security.passwords import hash_password_async
from app.security.tokens import create_token

pytestmark = pytest.mark.pg


@pytest.mark.parametrize("change_hash", [True, False], ids=["stale-proof", "fresh-context"])
async def test_reset_waits_for_current_credential_and_context(pg_client, monkeypatch, change_hash):
    monkeypatch.setattr(password_policy, "common_password_hashes", lambda: frozenset())
    email = f"reset-lock-{uuid4().hex}@fiction.example"
    old_hash = await hash_password_async("initial independent phrase")
    new_hash = (
        await hash_password_async("different independent phrase") if change_hash else old_hash
    )
    async with db.SessionLocal() as setup:
        user = User(email=email, display_name="OriginalName", password_hash=old_hash)
        setup.add(user)
        await setup.commit()
        user_id = user.id
    token = create_token(
        str(user_id),
        "reset",
        token_version=0,
        pwf=auth_api._pw_fingerprint(old_hash),
        em=auth_api._email_fingerprint(email),
    )
    task = None
    try:
        async with db.SessionLocal() as holder:
            user = await holder.scalar(
                select(User).where(User.id == user_id).with_for_update(key_share=True)
            )
            user.email = f"updated-{uuid4().hex}@fiction.example"
            user.display_name = "UpdatedName"
            user.password_hash = new_hash
            await holder.flush()
            # Observe the request reaching SQL while the holder retains the row lock.
            attempting = asyncio.Event()
            engine = holder.bind.sync_engine

            def before_execute(conn, cursor, statement, parameters, context, executemany):
                if "users" in statement and statement.lstrip().upper().startswith("SELECT"):
                    attempting.set()

            event.listen(engine, "before_cursor_execute", before_execute)
            try:
                task = asyncio.create_task(
                    pg_client.post(
                        "/auth/reset-password",
                        json={"token": token, "new_password": "UpdatedName2026!!"},
                    )
                )
                await asyncio.wait_for(attempting.wait(), timeout=5)
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=0.3)
                await holder.commit()
                response = await asyncio.wait_for(task, timeout=10)
            finally:
                event.remove(engine, "before_cursor_execute", before_execute)
        assert response.status_code == (400 if change_hash else 422), response.text
        if not change_hash:
            assert response.json()["detail"]["code"] == "password_contains_context"
        async with db.SessionLocal() as check:
            current = await check.scalar(
                select(User).where(User.id == user_id).execution_options(populate_existing=True)
            )
            assert current.password_hash == new_hash and current.token_version == 0
            assert current.email_verified_at is None
        if not change_hash:
            retry = await pg_client.post(
                "/auth/reset-password",
                json={"token": token, "new_password": "velvet kites over seven islands"},
            )
            assert retry.status_code == 204, retry.text
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        async with db.SessionLocal() as cleanup:
            await cleanup.execute(delete(User).where(User.id == user_id))
            await cleanup.commit()
