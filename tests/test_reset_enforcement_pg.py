# ruff: noqa: F811, F401 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""PostgreSQL proof: one reset link stages one password, and applying it issues no session.

Real routes on distinct backends, the first actor paused at its authority commit with the
account lock held and the second proven blocked behind it. Needs PostgreSQL and Redis:

    DM_TEST_DATABASE_URL=... DM_TEST_REDIS_URL=... DM_TEST_MIGRATION_DATABASE_URL=... \\
      python -m pytest -p no:cacheprovider -W ignore tests/test_reset_enforcement_pg.py
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from sqlalchemy import update

from app.api import opaque_auth
from app.models import User
from app.services import password_reset, password_reset_hold
from tests.enforcement_cases import reset_case, run_reset_race
from tests.test_session_enforcement_http import NEW_PASSWORD, _auth, enforced_mode


def _unavailable(reply) -> None:
    assert (reply.status_code, reply.json()["detail"]) == (400, opaque_auth.RESET_UNAVAILABLE)


@pytest.mark.pg_race
async def test_reset_link_has_exactly_one_committed_winner(pg_client, pg_race, mail, enforced_mode):
    """Two devices finish one link together. The link's mail record is spent first, so the
    loser never reaches the account lock."""
    async with reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        passwords = (NEW_PASSWORD, "another reset passphrase 333")
        replies = await asyncio.gather(*(c.post(token, password) for password in passwords))
        won, lost = sorted(replies, key=lambda reply: reply.status_code)
        assert won.status_code == 202, won.text
        _unavailable(lost)
        assert await c.consumed_reset_count() == 1
        assert (await c.snapshot()).token_version == c.original_version  # it waits
        assert await c.release() == 1
        snap = await c.snapshot()
        assert snap.token_version == c.original_version + 1
        assert await c.session_count() == c.seeded_sessions  # nothing issued
        assert all(row[1] != "None" for row in snap.sessions)  # every chain revoked
        assert all(row[1] != "None" for row in snap.pats)
        await c.sign_in(passwords[replies.index(won)])


@pytest.mark.pg_race
@pytest.mark.parametrize("change", ["password_change", "email_change"])
@pytest.mark.parametrize("reset_first", [True, False])
async def test_reset_and_credential_change_in_either_order(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, change, reset_first
):
    """The signed-in change always wins: a reset behind it is refused, and one that was
    already waiting is never applied. Either way the version moves once."""
    async with reset_case(pg_client, pg_race, mail) as c:
        order = ("reset", change) if reset_first else (change, "reset")
        replies = dict(
            zip(
                order,
                await run_reset_race(c, monkeypatch, first=order[0], second=order[1]),
                strict=True,
            )
        )
        assert replies[change].status_code == (200 if change == "password_change" else 204)
        if reset_first:
            assert replies["reset"].status_code == 202, replies["reset"].text
        else:
            _unavailable(replies["reset"])
        assert await c.consumed_reset_count() == int(reset_first)
        before = await c.snapshot()
        assert before.token_version == c.original_version + 1
        await c.release()
        assert await c.snapshot() == before


@pytest.mark.pg_race
async def test_old_mailbox_link_changes_nothing(pg_client, pg_race, mail, enforced_mode):
    async with reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        assert (await c.change_email(f"new-{c.email}")).status_code == 204
        before = await c.snapshot()
        assert (await c.post(token)).status_code == 404  # the page can't even open it
        assert await c.snapshot() == before


@pytest.mark.pg_race
async def test_stale_preloaded_identity_loses_to_a_committed_change(
    pg_client, pg_race, mail, enforced_mode, monkeypatch
):
    """The unlocked reads see a live link. The competitor commits only after them, just
    before the account lock, so the refusal comes from the locked ``populate_existing``
    recheck, not from the earlier lookup."""
    async with reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        before = await c.snapshot()
        real_lock, reached = opaque_auth.lock_credential_user, []

        async def competitor_then_lock(session, user_id, **kwargs):
            reached.append(1)
            async with pg_race.participant("competitor") as p:
                await p.session.execute(
                    update(User)
                    .where(User.id == user_id)
                    .values(token_version=User.token_version + 1)
                )
                await p.session.commit()
            return await real_lock(session, user_id, **kwargs)

        monkeypatch.setattr(opaque_auth, "lock_credential_user", competitor_then_lock)
        _unavailable(await c.post(token))
        assert reached == [1]  # the unlocked checks passed and the locked phase ran
        after = await c.snapshot()
        assert after.token_version == before.token_version + 1  # the competitor's bump only
        after.token_version = before.token_version
        assert after == before  # password, sessions, PATs, row unconsumed


@pytest.mark.pg_race
async def test_a_failure_while_applying_leaves_the_reset_waiting(
    pg_client, pg_race, mail, enforced_mode, monkeypatch
):
    async with reset_case(pg_client, pg_race, mail) as c:
        assert (await c.post(await c.request_reset())).status_code == 202
        before = await c.snapshot()

        async def broken(*args, **kwargs):
            raise RuntimeError("injected")

        with monkeypatch.context() as failing:
            failing.setattr(password_reset_hold, "revoke_all_passkeys", broken)
            assert await c.release() == 0
        assert await c.snapshot() == before
        assert await c.release() == 1


@pytest.mark.pg_race
async def test_reset_then_fresh_sign_in_then_change_revokes_it(
    pg_client, pg_race, mail, enforced_mode
):
    async with reset_case(pg_client, pg_race, mail) as c:
        assert (await c.post(await c.request_reset())).status_code == 202
        assert await c.release() == 1
        fresh = await c.sign_in(NEW_PASSWORD)
        changed = await c.client.post(
            "/auth/change-password",
            json={"current_password": NEW_PASSWORD, "new_password": "next passphrase 555"},
            headers=_auth(fresh["access_token"]),
        )
        assert changed.status_code == 200, changed.text
        assert (await c.client.get("/me", headers=_auth(fresh["access_token"]))).status_code == 401
        assert (await c.snapshot()).token_version == c.original_version + 2


# --- real Redis admission ------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _redis_for_routes(redis):
    """Route requests to ``redis``; restore (or pop) the previous override on exit."""
    from app.deps import get_redis
    from app.main import app

    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
async def test_guessing_saturates_without_a_change(
    pg_client, pg_race, mail, enforced_mode, real_auth_redis
):
    """Made-up links run into the network limit and never touch the account."""
    async with _redis_for_routes(real_auth_redis), reset_case(pg_client, pg_race, mail) as c:
        await c.request_reset()
        for _ in range(64):  # well past the 20/hour network ceiling
            reply = await c.guess()
            if reply.status_code == 429:
                break
            _unavailable(reply)
        else:
            raise AssertionError("ordinary reset guessing never saturated")
        before = await c.snapshot()
        assert (await c.guess()).status_code == 429
        assert await c.snapshot() == before
        assert await c.consumed_reset_count() == 0


@pytest.mark.foundation_redis
@pytest.mark.security_foundation
async def test_global_admission_failure_precedes_sql(
    pg_client, pg_race, mail, enforced_mode, monkeypatch, real_auth_redis
):
    from redis.asyncio import Redis

    async with _redis_for_routes(real_auth_redis), reset_case(pg_client, pg_race, mail) as c:
        token = await c.request_reset()
        before = await c.snapshot()
        dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
        calls = []

        async def tracked(*args, **kwargs):
            calls.append(1)

        monkeypatch.setattr(password_reset, "lookup_reset_authority", tracked)
        monkeypatch.setattr(opaque_auth, "_reset_subject", tracked)
        try:
            async with _redis_for_routes(dead):
                reply = await c.post(token)
        finally:
            await dead.aclose()
        assert (reply.status_code, reply.headers.get("retry-after")) == (503, "5")
        assert calls == []
        assert await c.snapshot() == before
