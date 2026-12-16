"""Recovery refusals stay uniform under real PostgreSQL family-lock contention."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text

import app.db as db
from app.db import get_session
from app.main import app
from app.security import recovery
from app.security.locks import acquire_family_crypto_lock
from tests.test_closure import _register
from tests.test_journal_visibility import PASSWORD, _auth


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("correct_phrase", [False, True])
async def test_recovery_remains_400_under_postgres_lock_timeout(pg_client, correct_phrase):
    email = f"holder-contention-{uuid.uuid4().hex}@example.com"
    holder = await _register(pg_client, email)
    me = (await pg_client.get("/me", headers=_auth(holder["access_token"]))).json()
    family_id = uuid.UUID(me["units"][0]["id"])

    async def limited_session():
        async with db.SessionLocal() as session:
            # Recovery preparation commits its read before the final lock phase.
            # Reapply the limit to every transaction, including that final phase.
            def limit_transaction(_session, _transaction, connection):
                connection.execute(text("SET LOCAL lock_timeout = '100ms'"))

            event.listen(session.sync_session, "after_begin", limit_transaction)
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = limited_session
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with db.SessionLocal() as competing:
        await acquire_family_crypto_lock(competing, family_id, blocking=True)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            for target in ("unknown-contention@example.com", email):
                phrase = (
                    holder["recovery_code"] if correct_phrase else recovery.generate_recovery_code()
                )
                response = await client.post(
                    "/auth/recover-account",
                    json={
                        "email": target,
                        "recovery_code": phrase,
                        "new_password": PASSWORD,
                    },
                )
                assert response.status_code == 400, response.text
                assert (
                    response.json()["detail"] == "email and recovery phrase don't match an account"
                )
        await competing.rollback()
    # A candidate timeout must not reset the password or revoke the holder's session.
    assert (await pg_client.get("/me", headers=_auth(holder["access_token"]))).status_code == 200
