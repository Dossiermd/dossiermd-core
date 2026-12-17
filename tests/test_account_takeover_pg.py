# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported fixtures.
"""PostgreSQL proof for rescue links, reset holds and the passkey factor.

SQLite can't take a row lock, so two concurrent actors and the lock statements themselves are
proven here, on real routes against a migrated database:

    DM_TEST_DATABASE_URL=... python -m pytest -p no:cacheprovider -W ignore \
      tests/test_account_takeover_pg.py
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app import db
from app.deps import get_redis
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.password_reset_hold import PasswordResetHold
from app.models.user import User
from app.services import account_rescue as rescue
from app.services import password_reset_hold as holds
from tests.account_takeover_support import (
    NEW_PASSWORD,
    _auth,
    _register,
    account,
    add_passkey,
    assertions_verify,
    enforced_mode,
    passkey_ids,
    password_login,
    rescue_token_for,
    reset,
    reset_token_for,
    session_mode,
)
from tests.test_auth_step_up import MemoryRedis


def _email() -> str:
    return f"takeover-{uuid4().hex[:12]}@example.com"


async def _due(user_id) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(PasswordResetHold)
            .where(PasswordResetHold.user_id == user_id)
            .values(release_at=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.commit()


async def _held(pg_client, mail, email: str) -> None:
    await _register(pg_client, email, f"dev-{uuid4().hex[:10]}")
    await add_passkey(email, age_hours=48)
    token = await reset_token_for(pg_client, mail, email)
    reply = await reset(pg_client, token)
    assert reply.status_code == 202, reply.text


@pytest.mark.pg_race
async def test_undo_runs_end_to_end(pg_client, pg_race, mail, session_mode, monkeypatch):
    email, moved = _email(), _email()
    registered = await _register(pg_client, email, f"dev-{uuid4().hex[:10]}")
    credential = await add_passkey(email, age_hours=48)
    # An account with a passkey confirms a credential change with it too.
    headers = _auth(registered["access_token"])
    family_id = (await pg_client.get("/me", headers=headers)).json()["units"][0]["id"]
    begin = await pg_client.post(
        "/auth/step-up/passkey/begin",
        headers=headers,
        json={"purpose": "reauth", "family_id": family_id},
    )
    assert begin.status_code == 200, begin.text
    assertions_verify(monkeypatch)
    changed = await pg_client.post(
        "/auth/change-email",
        headers=headers,
        json={
            "new_email": moved,
            "current_password": "correct horse battery staple",
            "passkey_handle": begin.json()["handle"],
            "passkey_assertion": {"id": credential},
        },
    )
    assert changed.status_code == 204, changed.text
    await add_passkey(moved)  # after the undo link was mailed: the rescue removes it
    token = await rescue_token_for(mail, email)
    async with db.SessionLocal() as session:
        assert await rescue.email_reserved(session, email)
    redeemed = await pg_client.post("/auth/rescue", json={"token": token})
    assert redeemed.status_code == 200, redeemed.text
    assert redeemed.json()["outcome"] == "email_restored"
    assert len(await passkey_ids(email)) == 1
    assert (
        await pg_client.get("/me", headers=_auth(registered["access_token"]))
    ).status_code == 401
    async with db.SessionLocal() as session:
        assert not await rescue.email_reserved(session, email)


@pytest.mark.pg_race
async def test_one_link_has_exactly_one_winner(pg_client, pg_race, mail, enforced_mode):
    email = _email()
    await _register(pg_client, email, f"dev-{uuid4().hex[:10]}")
    user = await account(email)
    async with db.SessionLocal() as session:
        row = await session.get(User, user.id)
        raw = await rescue.issue_rescue_link(session, row, "new_device")
        await session.commit()
    replies = await asyncio.gather(
        pg_client.post("/auth/rescue", json={"token": raw}),
        pg_client.post("/auth/rescue", json={"token": raw}),
    )
    assert sorted(reply.status_code for reply in replies) == [200, 400]
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.account_rescued, AuditLog.actor_id == str(user.id)
            )
        )
        assert len(rows.all()) == 1


@pytest.mark.pg_race
async def test_a_hold_places_cancels_and_releases(pg_client, pg_race, mail, session_mode):
    email = _email()
    await _held(pg_client, mail, email)
    user = await account(email)
    link = await rescue_token_for(mail, email)
    assert (await pg_client.post("/auth/rescue", json={"token": link})).json() == {
        "outcome": "reset_cancelled"
    }
    assert (await pg_client.post("/auth/rescue", json={"token": link})).status_code == 400
    await add_passkey(email, age_hours=48)
    async with db.SessionLocal() as session:
        row = await session.get(User, user.id)
        await holds.place_hold_locked(
            session, row, password_hash=row.password_hash, now=datetime.now(UTC)
        )
        await session.commit()
    await _due(user.id)
    async with db.SessionLocal() as session:
        assert await holds.release_due_holds(session) >= 1
    assert await passkey_ids(email) == set()


@pytest.mark.pg_race
async def test_two_cron_runs_release_a_hold_once(pg_client, pg_race, mail, session_mode):
    email = _email()
    await _held(pg_client, mail, email)
    user = await account(email)
    await _due(user.id)

    async def run() -> int:
        async with db.SessionLocal() as session:
            return await holds.release_due_holds(session)

    await asyncio.gather(run(), run())
    async with db.SessionLocal() as session:
        released = await session.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.password_reset_hold_released,
                AuditLog.actor_id == str(user.id),
            )
        )
        assert len(released.all()) == 1
        changes = await session.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.password_change, AuditLog.actor_id == str(user.id)
            )
        )
        assert len(changes.all()) == 1
    fresh = await password_login(pg_client, email, NEW_PASSWORD, device="dev-release")
    assert fresh.status_code == 200, fresh.text


@pytest.mark.pg_race
async def test_the_passkey_factor_signs_in(pg_client, pg_race, session_mode, monkeypatch):
    app.dependency_overrides[get_redis] = lambda: store
    store = MemoryRedis()
    email, device = _email(), f"dev-{uuid4().hex[:10]}"
    await _register(pg_client, email, device)
    credential = await add_passkey(email, age_hours=48)
    challenge = (await password_login(pg_client, email, device=device)).json()["challenge"]
    begin = await pg_client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assert begin.status_code == 200, begin.text
    assertions_verify(monkeypatch)
    done = await pg_client.post(
        "/auth/passkey-factor/complete",
        json={
            "challenge": challenge,
            "handle": begin.json()["handle"],
            "credential": {"id": credential},
        },
        headers={"X-Device-Id": device},
    )
    assert done.status_code == 200, done.text
    assert done.json()["access_token"]
